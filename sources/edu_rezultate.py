"""Rezultatele la Bacalaureat și Evaluarea Națională în județul Brașov: pe județ și pe licee/școli.

Două surse, ambele oficiale, ambele fără date despre persoane:

1. Pe județ (automat): dosarul de presă PDF al Ministerului Educației cu rezultatele finale
   (edu.ro, pagina comunicatului „rezultate finale”). Citim rândul BV din tabelele pe județe și îl
   păstrăm doar dacă trece verificările aritmetice (înscriși = prezenți + absenți etc.).
       python -m sources.edu_rezultate dosar --exam bac --year 2026 [--url <pagina sau PDF>]

2. Pe școli (manual): setul de date anonimizat de pe data.gov.ro (un rând pe candidat, cu cod, fără
   nume). data.gov.ro nu răspunde de pe serverul nostru, așa că George descarcă CSV-ul și îl dă cu --file.
   Din fișier păstrăm DOAR totalurile pe școală; rândurile candidaților nu se scriu nicăieri.
   Școlile cu mai puțin de MIN_CELL candidați prezenți apar fără cifre (un grup atât de mic ar putea
   dezvălui rezultatul unei persoane).
       python -m sources.edu_rezultate csv --exam bac --year 2026 --file bac2026.csv --source-url <link data.gov.ro>

Rezultatul: data/educatie/<bac|en>/judet-<an>.json și data/educatie/<bac|en>/<an>.json.
"""
import argparse
import csv
import io
import json
import logging
import os
import re
import statistics
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import FetchError, PoliteClient

log = logging.getLogger("sources.edu_rezultate")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
EDU = "https://www.edu.ro"
COUNTY_CODE = "BV"
MIN_CELL = 5
EXAMS = {"bac": "Bacalaureat", "en": "Evaluarea Națională"}
_NUMTOK = re.compile(r"^-?\d{1,3}(?:\.\d{3})*(?:,\d+)?%?$")
# paginile comunicatelor cu rezultatele finale (numele variază de la an la an; le căutăm în sitemap)
PRESS_PATTERNS = {
    "bac": [r"press_rel_\d+_{yy}_rezultate_finale_bacalaureat_{yy}_prima_sesiune",
            r"rezultate_finale\w*bacalaureat\w*{yyyy}", r"{yyyy}\w*rezultate\w*prima_sesiune\w*bacalaureat\w*dc"],
    "en": [r"press_rel_\d+_{yy}_rezultate_finale_ENVIII_{yy}", r"rezultate_finale_en_?viii_{yyyy}"],
}


# ---------- utilitare ----------

def fold(text):
    t = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")[:90]


def _num(tok):
    tok = tok.rstrip("%")
    if "," in tok:
        return float(tok.replace(".", "").replace(",", "."))
    return int(tok.replace(".", ""))


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def out_dir(exam, data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "educatie" / exam


# ---------- 1. dosarul de presă (pe județ) ----------

def pdf_text(raw):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", f.name, "-"],
                             capture_output=True, timeout=120, check=True)
    return out.stdout.decode("utf-8", "replace")


def _row_tokens(line, code=COUNTY_CODE):
    parts = line.split()
    if not parts or parts[0] != code:
        return None
    toks = [p for p in parts[1:] if _NUMTOK.match(p)]
    return [_num(t) for t in toks]


def _sections(text, title_re):
    """[(titlu, liniile până la următorul titlu)] pentru titlurile care se potrivesc."""
    lines = text.splitlines()
    idx = [i for i, l in enumerate(lines) if re.search(title_re, l)]
    return [(lines[i].strip(), lines[i + 1:(idx[k + 1] if k + 1 < len(idx) else i + 120)]) for k, i in enumerate(idx)]


BAC_FIELDS = ["inscrisi", "prezenti", "neprezentati", "eliminati", "respinsi", "respinsi_5_549", "respinsi_55_599",
              "promovati", "m6", "m65", "m7", "m75", "m8", "m85", "m9", "m95", "m10", "rata", "rata_an_anterior"]
BAC_BUCKETS = ["6–6,49", "6,5–6,99", "7–7,49", "7,5–7,99", "8–8,49", "8,5–8,99", "9–9,49", "9,5–9,99", "10"]


def _bac_category(title):
    t = fold(title)
    who = "curenta" if "promotia curenta" in t else "toti"
    for f in ("teoretica", "tehnologica", "vocationala"):
        if f"filiera {f}" in t:
            return f"{who}-{f}"
    return who


def parse_bac_dossier(text, code=COUNTY_CODE):
    """Tabelele „SINTEZĂ SESIUNEA I” -> {categorie: rând}. Rândurile care nu trec verificările se aruncă."""
    out = {}
    for title, lines in _sections(text, r"SINTEZ[ĂA] SESIUNEA I\b"):
        row = next((r for r in map(lambda l: _row_tokens(l, code), lines) if r), None)
        if not row or len(row) < len(BAC_FIELDS):
            continue
        d = dict(zip(BAC_FIELDS, row[:len(BAC_FIELDS)]))
        ok = (d["inscrisi"] == d["prezenti"] + d["neprezentati"]
              and d["prezenti"] == d["eliminati"] + d["respinsi"] + d["promovati"]
              and d["promovati"] == sum(d[k] for k in BAC_FIELDS[8:17])
              and d["prezenti"] and abs(d["promovati"] * 100 / d["prezenti"] - d["rata"]) < 0.06)
        if not ok:
            log.warning("Rândul %s din „%s” nu trece verificările; îl ignor", code, title)
            continue
        d["distributie"] = [[b, d.pop(k)] for b, k in zip(BAC_BUCKETS, BAC_FIELDS[8:17])]
        d["titlu"] = title
        out.setdefault(_bac_category(title), d)
    return out


EN_BUCKETS = ["1–4,99", "5–5,49", "5,5–5,99", "6–6,49", "6,5–6,99", "7–7,49", "7,5–7,99", "8–8,49",
              "8,5–8,99", "9–9,49", "9,5–9,99", "10"]
EN_SECTIONS = {"media": r"^Situa[țţt]ia pe medii la evaluarea na", "romana": r"^Rezultatele la limba rom",
               "matematica": r"^Rezultatele la matematic"}


def parse_en_dossier(text, code=COUNTY_CODE):
    """Tabelele de distribuție (medie, română, matematică) -> {secțiune: rând verificat}."""
    out = {}
    for key, title_re in EN_SECTIONS.items():
        for title, lines in _sections(text, title_re):
            row = next((r for r in map(lambda l: _row_tokens(l, code), lines) if r), None)
            if not row or len(row) < 14:
                continue
            inscrisi, evaluati, buckets = row[0], row[1], row[2:14]
            if not all(isinstance(x, int) for x in [inscrisi, evaluati, *buckets]) or sum(buckets) != evaluati \
                    or evaluati > inscrisi:
                log.warning("Rândul %s din „%s” nu trece verificările; îl ignor", code, title)
                continue
            out[key] = {"inscrisi": inscrisi, "evaluati": evaluati, "peste_5": evaluati - buckets[0],
                        "rata": round((evaluati - buckets[0]) * 100 / evaluati, 1) if evaluati else None,
                        "distributie": [[b, n] for b, n in zip(EN_BUCKETS, buckets)], "titlu": title}
            break
    return out


def find_press_page(client, exam, year):
    """Pagina comunicatului cu rezultatele finale, din sitemap-ul edu.ro (3 pagini)."""
    pats = [re.compile(p.format(yy=str(year)[2:], yyyy=year), re.I) for p in PRESS_PATTERNS[exam]]
    for page in (1, 2, 3):
        xml = client.request_bytes(f"{EDU}/sitemap.xml?page={page}", accept="application/xml").decode("utf-8", "replace")
        locs = re.findall(r"<loc>([^<]+)</loc>", xml)
        for pat in pats:
            hit = next((l for l in locs if pat.search(l)), None)
            if hit:
                return hit.strip()
    return None


def find_pdf(page_html):
    links = re.findall(r'href="([^"]+\.pdf)"', page_html)
    links = [l for l in links if re.search(r"dosar|rezultat", l, re.I)]
    if not links:
        return None
    return links[0] if links[0].startswith("http") else "https://edu.ro" + links[0]


def run_dosar(exam, year, url=None, data_dir=None, client=None, dry_run=False):
    client = client or PoliteClient(cache_dir=None, timeout=90)
    page = None
    if not url:
        page = find_press_page(client, exam, year)
        if not page:
            raise FetchError(f"Nu găsesc pe edu.ro comunicatul cu rezultatele finale {EXAMS[exam]} {year}")
        url = page
    pdf_url = url
    if not url.lower().endswith(".pdf"):
        page = url
        pdf_url = find_pdf(client.request_bytes(url, accept="text/html").decode("utf-8", "replace"))
        if not pdf_url:
            raise FetchError(f"Comunicatul {url} nu are dosarul de presă PDF")
    text = pdf_text(client.request_bytes(pdf_url, accept="application/pdf", max_bytes=20_000_000))
    rows = parse_bac_dossier(text) if exam == "bac" else parse_en_dossier(text)
    main_key = "toti" if exam == "bac" else "media"
    if main_key not in rows:
        raise ValueError(f"Dosarul {pdf_url} nu are un rând {COUNTY_CODE} verificabil pentru {main_key}")
    payload = {"exam": exam, "year": year, "level": "judet", "county": "Brașov", "source_url": pdf_url,
               "page_url": page, "fetched_at": datetime.now(TZ).isoformat(timespec="seconds"), "tables": rows}
    log.info("%s %d, județul Brașov: %s", EXAMS[exam], year,
             {k: (v.get("rata"), v.get("prezenti") or v.get("evaluati")) for k, v in rows.items()})
    if not dry_run:
        _write(out_dir(exam, data_dir) / f"judet-{year}.json", payload)
    return payload


# ---------- 2. setul de date anonimizat (pe școli) ----------

def _key(h):
    return re.sub(r"[^a-z0-9]+", "_", fold(h)).strip("_")


def detect_columns(headers, exam):
    """Coloanele de care avem nevoie, după numele lor (diferă de la an la an). Lipsă -> ValueError."""
    keys = {_key(h): h for h in headers}

    def pick(*tests, required=True, what=""):
        for test in tests:
            for k, h in keys.items():
                if test(k):
                    return h
        if required:
            raise ValueError(f"Nu găsesc coloana pentru {what}; coloane: {list(headers)[:30]}")
        return None

    cols = {
        "county": pick(lambda k: k in ("judet", "judetul", "cod_judet"), lambda k: k.startswith("judet") or k.endswith("judet"),
                       what="județ"),
        "school": pick(lambda k: "unitate" in k and ("nume" in k or "denumire" in k),
                       lambda k: k in ("unitate", "unitatea", "unitate_de_invatamant", "liceu", "scoala", "unitatea_de_invatamant"),
                       lambda k: "scoala" in k and "cod" not in k, what="unitatea de învățământ"),
        "school_id": pick(lambda k: "siiir" in k, lambda k: "sirues" in k, required=False),
        "locality": pick(lambda k: "localitate" in k and "unitat" in k, lambda k: "localitate" in k, required=False),
        "average": pick(lambda k: k in ("medie", "media", "medie_generala", "media_generala", "media_finala",
                                        "medie_finala", "media_en", "media_evaluare"),
                        lambda k: k.startswith("medi") and "contest" not in k, what="media"),
        "status": pick(lambda k: k in ("status", "rezultat", "rezultat_final", "rezultatul", "stare"),
                       lambda k: "rezultat" in k, required=(exam == "bac"), what="rezultatul (promovat/respins)"),
    }
    return cols


def _average(value):
    v = str(value or "").strip().replace(",", ".")
    try:
        x = float(v)
    except ValueError:
        return None
    return x if 1 <= x <= 10 else None


def _status(exam, row, cols):
    """'promovat' | 'respins' | 'absent' | 'eliminat'."""
    raw = fold(row.get(cols["status"]) if cols.get("status") else "")
    avg = _average(row.get(cols["average"]))
    if "elimin" in raw:
        return "eliminat", None
    if "neprezent" in raw or "absent" in raw:
        return "absent", None
    if exam == "bac":
        if "promovat" in raw or "reusit" in raw or "admis" in raw:
            return "promovat", avg
        if "respins" in raw or "nepromovat" in raw:
            return "respins", avg
        return ("absent", None) if avg is None else ("respins", avg)
    if avg is None:
        return "absent", None
    return ("promovat" if avg >= 5 else "respins"), avg


def is_county(value):
    v = fold(value).strip()
    return v in ("bv", "brasov", "judetul brasov", "jud. brasov", "brasov county")


def read_csv(raw):
    for enc in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:20000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    return reader.fieldnames or [], reader


def school_name(name):
    """Numele unității ca în fișier, cu diacritice corecte (ş -> ș) și fără spații duble."""
    name = " ".join(str(name).split()).translate(str.maketrans({"ş": "ș", "ţ": "ț", "Ş": "Ș", "Ţ": "Ț"}))
    return name


def aggregate(rows, cols, exam, min_cell=MIN_CELL):
    """Totaluri pe școală pentru județul Brașov. Nu întoarce și nu păstrează rânduri de candidați."""
    acc = {}
    county = {"inscrisi": 0, "prezenti": 0, "absenti": 0, "eliminati": 0, "promovati": 0, "respinsi": 0, "_avgs": []}
    seen = 0
    for row in rows:
        seen += 1
        if not is_county(row.get(cols["county"])):
            continue
        name = school_name(row.get(cols["school"]) or "")
        if not name:
            continue
        sid = (row.get(cols["school_id"]) or "").strip() if cols.get("school_id") else ""
        key = sid or fold(name)
        s = acc.setdefault(key, {"name": name, "school_id": sid or None,
                                 "locality": (row.get(cols["locality"]) or "").strip() or None if cols.get("locality") else None,
                                 "inscrisi": 0, "prezenti": 0, "absenti": 0, "eliminati": 0, "promovati": 0,
                                 "respinsi": 0, "_avgs": []})
        st, avg = _status(exam, row, cols)
        for target in (s, county):
            target["inscrisi"] += 1
            if st == "absent":
                target["absenti"] += 1
                continue
            target["prezenti"] += 1
            target[{"eliminat": "eliminati", "promovat": "promovati", "respins": "respinsi"}[st]] += 1
            if avg is not None:
                target["_avgs"].append(avg)
    if not seen:
        raise ValueError("Fișierul nu are rânduri")

    def finish(s):
        avgs = s.pop("_avgs")
        s["rata"] = round(s["promovati"] * 100 / s["prezenti"], 1) if s["prezenti"] else None
        s["medie"] = round(statistics.mean(avgs), 2) if avgs else None
        s["cu_medie"] = len(avgs)
        s["distributie"] = [[label, sum(1 for a in avgs if lo <= a < hi)] for label, lo, hi in
                            (("sub 5", 0, 5), ("5–5,99", 5, 6), ("6–6,99", 6, 7), ("7–7,99", 7, 8),
                             ("8–8,99", 8, 9), ("9–9,99", 9, 10), ("10", 10, 11))]
        return s

    schools, suppressed = [], 0
    slugs = set()
    for s in acc.values():
        s = finish(s)
        s["suppressed"] = s["prezenti"] < min_cell
        if s["suppressed"]:
            suppressed += 1
            for k in ("prezenti", "absenti", "eliminati", "promovati", "respinsi", "rata", "medie", "cu_medie",
                      "distributie", "inscrisi"):
                s[k] = None
        slug = slugify(s["name"])
        if slug in slugs and s.get("locality"):
            slug = slugify(f"{s['name']} {s['locality']}")
        while slug in slugs:
            slug += "-2"
        slugs.add(slug)
        s["slug"] = slug
        schools.append(s)
    schools.sort(key=lambda s: (s["suppressed"], -(s["rata"] or 0), -(s["medie"] or 0), s["name"]))
    return {"county": finish(county), "schools": schools, "suppressed": suppressed, "min_cell": min_cell}


def run_csv(exam, year, path, source_url=None, data_dir=None, dry_run=False):
    raw = Path(path).read_bytes()
    headers, reader = read_csv(raw)
    cols = detect_columns(headers, exam)
    agg = aggregate(reader, cols, exam)
    if not agg["schools"]:
        raise ValueError("Fișierul nu are candidați din județul Brașov")
    payload = {"exam": exam, "year": year, "level": "scoli", "county": "Brașov", "source_url": source_url,
               "source_file": Path(path).name, "columns": {k: v for k, v in cols.items() if v},
               "ingested_at": datetime.now(TZ).isoformat(timespec="seconds"), **agg}
    log.info("%s %d: %d unități din județul Brașov (%d fără cifre, sub %d candidați), %d candidați prezenți",
             EXAMS[exam], year, len(agg["schools"]), agg["suppressed"], MIN_CELL, agg["county"]["prezenti"])
    if not dry_run:
        _write(out_dir(exam, data_dir) / f"{year}.json", payload)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description="Rezultatele BAC / Evaluare Națională, județul Brașov")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("dosar", help="rezultatele pe județ din dosarul de presă edu.ro")
    c = sub.add_parser("csv", help="rezultatele pe școli din setul anonimizat data.gov.ro (fișier descărcat)")
    for p in (d, c):
        p.add_argument("--exam", choices=sorted(EXAMS), required=True)
        p.add_argument("--year", type=int, default=datetime.now(TZ).year)
        p.add_argument("--data-dir", default=None)
        p.add_argument("--dry-run", action="store_true")
    d.add_argument("--url", help="pagina comunicatului sau PDF-ul dosarului de presă (altfel îl caut în sitemap)")
    c.add_argument("--file", required=True)
    c.add_argument("--source-url", help="linkul setului de date pe data.gov.ro (apare ca sursă pe pagină)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.cmd == "dosar":
            run_dosar(args.exam, args.year, url=args.url, data_dir=args.data_dir, dry_run=args.dry_run)
        else:
            run_csv(args.exam, args.year, args.file, source_url=args.source_url, data_dir=args.data_dir,
                    dry_run=args.dry_run)
    except (FetchError, ValueError, OSError, subprocess.SubprocessError) as e:
        log.error("Rezultate %s: %s", args.exam, e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
