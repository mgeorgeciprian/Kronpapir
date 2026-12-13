"""Șomajul înregistrat în județul Brașov, lună de lună, din statisticile publice ANOFM.

Sursa: https://www.anofm.ro/categorie/statistica-somaj/ — pentru fiecare lună, ANOFM publică
o pagină „Situația statistică a șomajului la <data>” cu PDF-uri:
  - „someri-localitati-<luna>-<an>.pdf”: numărul de șomeri pe fiecare localitate;
  - „tabele-somaj-<luna>-<an>…pdf”: pe județe, rata șomajului, indemnizați și neindemnizați.
Textul îl scoatem cu pdftotext (poppler-utils). Fără LLM: date structurate.

Fiecare lună se salvează o singură dată în data/jobs/somaj/AAAA-LL.json. Rularea completează
lunile lipsă din anul curent și din anul trecut, ca raportul să poată compara cu luna anterioară
și cu aceeași lună de anul trecut.

Rulare: python -m sources.anofm_somaj [--dry-run] [--data-dir data]
"""
import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.ajofm import LOCALITIES
from sources.http import FetchError, PoliteClient

log = logging.getLogger("sources.anofm_somaj")

SITE = "https://www.anofm.ro"
CATEGORY_URL = f"{SITE}/categorie/statistica-somaj/?anselectat={{year}}"
SOURCE_NAME = "ANOFM"
COUNTY = "BRASOV"
TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
MAX_NEW_MONTHS = 14   # la o rulare: cel mult atâtea luni noi (prima rulare umple istoricul)

MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]

# Localitățile din PDF care nu sunt în lista AJOFM (acolo sunt doar cele cu oferte de muncă).
EXTRA_LOCALITIES = {"HARSENI": "Hârseni", "HOLBAV": "Holbav", "TICUSU": "Ticușu"}

_POST_RE = re.compile(r'href="(https://www\.anofm\.ro/situatia-statistica-a-somajului-la-(\d{1,2})-([a-z]+)-(\d{4})/?)"')
_PDF_RE = re.compile(r'href="(https?://[^"]+\.pdf)"', re.I)
_NUM = r"(-|\d{1,3}(?:\.\d{3})+|\d+)"
_RATE = r"(\d+,\d+)"


# ---------- descoperire ----------

def month_posts(html):
    """{'2026-10': url} din pagina categoriei (o lună apare o singură dată)."""
    out = {}
    for url, _day, month, year in _POST_RE.findall(html):
        if month in MONTHS:
            out.setdefault(f"{year}-{MONTHS.index(month) + 1:02d}", url)
    return out


def month_pdfs(html):
    """PDF-urile care ne trebuie de pe pagina unei luni: localități și tabele pe județe."""
    found = {}
    for url in _PDF_RE.findall(html):
        name = url.rsplit("/", 1)[-1].lower()
        if "localit" in name:
            found.setdefault("localitati", url)
        elif name.startswith("tabele"):
            found.setdefault("tabele", url)
    return found


def pdf_to_text(raw, timeout=60):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        out = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", f.name, "-"],
                             capture_output=True, timeout=timeout, check=True)
    return out.stdout.decode("utf-8", "replace")


# ---------- citirea tabelelor ----------

def _int(token):
    return 0 if token == "-" else int(token.replace(".", ""))


def _rate(token):
    return float(token.replace(",", "."))


def nice_locality(raw):
    """„MUNICIPIUL FAGARAS” -> „Făgăraș”; un nume necunoscut rămâne cum e (nu ghicim diacritice)."""
    kind = None
    name = re.sub(r"\s+", " ", raw.strip().upper())
    for prefix, k in (("MUNICIPIUL ", "municipiu"), ("ORAS ", "oraș")):
        if name.startswith(prefix):
            name, kind = name[len(prefix):], k
    nice = LOCALITIES.get(name) or EXTRA_LOCALITIES.get(name) or name.title()
    return nice, kind or "comună"


def parse_localities(text, county=COUNTY):
    """Șomerii din județ (total) și pe fiecare localitate, din PDF-ul „someri-localitati”."""
    total, places = None, []
    row = re.compile(rf"^{county}\s+(judet|URBAN|RURAL)\s+(.+?)\s+\d+\s+(\d+)\s+{_NUM}\s+{_NUM}\s*$")
    for line in text.splitlines():
        m = row.match(line.strip())
        if not m:
            continue
        level, raw, siruta, n, women = m.groups()
        if level == "judet":
            total = {"total": _int(n), "women": _int(women)}
            continue
        name, kind = nice_locality(raw)
        places.append({"name": name, "kind": kind, "siruta": siruta, "total": _int(n), "women": _int(women)})
    if not total or not places:
        raise ValueError(f"Nu găsesc județul {county} în PDF-ul pe localități.")
    return total, places


def county_key(name):
    """„CARAȘ-SEVERIN” / „CARAŞ-SEVERIN” -> „CARAS-SEVERIN” (cheie fără diacritice)."""
    return name.strip().upper().translate(str.maketrans("ȘŞȚŢĂÂÎ", "SSTTAAI"))


def parse_counties(text):
    """Primul tabel din „tabele-somaj”: pe județe, totaluri și rata șomajului; plus totalul pe țară.

    Rând: JUDEȚ  total  femei  indemnizați  neindemnizați  rata  rata_femei  rata_bărbați
    """
    counties, national = {}, None
    row = re.compile(rf"^([^\d\s][^\d]*?)?\s*{_NUM}\s+{_NUM}\s+{_NUM}\s+{_NUM}\s+{_RATE}\s+{_RATE}\s+{_RATE}\s*$")
    for line in text.splitlines():
        m = row.match(line.strip())
        if not m:
            if counties and "*" in line:   # nota de sub primul tabel: am terminat
                break
            continue
        name, *nums = m.groups()
        rec = {"total": _int(nums[0]), "women": _int(nums[1]), "paid": _int(nums[2]), "unpaid": _int(nums[3]),
               "rate": _rate(nums[4]), "rate_women": _rate(nums[5]), "rate_men": _rate(nums[6])}
        if name:
            counties.setdefault(county_key(name), rec)
        elif counties and national is None:
            national = rec
            break
    if COUNTY not in counties:
        raise ValueError("Nu găsesc Brașovul în tabelul pe județe.")
    return counties, national


def parse_paid(text, county=COUNTY):
    """Al doilea tabel: indemnizații cu 100% (din activitate) și cu 50% (absolvenți)."""
    row = re.compile(rf"^{county}\s+" + r"\s+".join([_NUM] * 10) + rf"\s+{_RATE}\s*$")
    for line in text.splitlines():
        m = row.match(line.strip())
        if m:
            n = [_int(x) for x in m.groups()[:10]]
            return {"paid_from_work": n[4], "paid_graduates": n[6]}
    return {}


def build_month(key, post_url, pdfs, loc_text, tab_text):
    total, places = parse_localities(loc_text)
    counties, national = parse_counties(tab_text) if tab_text else ({}, None)
    bv = dict(counties.get(COUNTY) or {})
    if bv and bv["total"] != total["total"]:
        raise ValueError(f"PDF-urile nu se potrivesc: {bv['total']} vs {total['total']} șomeri în Brașov.")
    bv.update(total)
    if tab_text:
        bv.update(parse_paid(tab_text))
    return {
        "month": key,
        "source": SOURCE_NAME,
        "page_url": post_url,
        "pdfs": pdfs,
        "brasov": bv,
        "national": national,
        "county_rates": {k: v["rate"] for k, v in counties.items()},
        "localities": places,
    }


# ---------- stocare ----------

def store_dir(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "jobs" / "somaj"


def load_month(data_dir, key):
    try:
        return json.loads((store_dir(data_dir) / f"{key}.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def saved_months(data_dir=None):
    folder = store_dir(data_dir)
    return sorted(p.stem for p in folder.glob("????-??.json")) if folder.exists() else []


def write_month(data_dir, payload):
    folder = store_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{payload['month']}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ---------- rulare ----------

def run(data_dir=None, client=None, dry_run=False, now=None):
    now = now or datetime.now(TZ)
    data_root = Path(data_dir or BASE_DIR / "data")
    client = client or PoliteClient(cache_dir=data_root / "cache" / "http", cache_ttl=6 * 3600)
    have = set(saved_months(data_root))
    posts = {}
    for year in (now.year - 1, now.year):
        html = client.request_bytes(CATEGORY_URL.format(year=year), accept="text/html").decode("utf-8", "replace")
        posts.update(month_posts(html))
    if not posts:
        raise FetchError("Nu găsesc nicio lună pe pagina de statistici ANOFM.")
    todo = sorted(k for k in posts if k not in have)[-MAX_NEW_MONTHS:]
    added = []
    for key in todo:
        html = client.request_bytes(posts[key], accept="text/html").decode("utf-8", "replace")
        pdfs = month_pdfs(html)
        if "localitati" not in pdfs:
            log.warning("%s: lipsește PDF-ul pe localități; sar luna.", key)
            continue
        loc_text = pdf_to_text(client.request_bytes(pdfs["localitati"], max_bytes=20_000_000))
        tab_text = pdf_to_text(client.request_bytes(pdfs["tabele"], max_bytes=20_000_000)) if "tabele" in pdfs else ""
        try:
            payload = build_month(key, posts[key], pdfs, loc_text, tab_text)
        except ValueError as e:
            log.warning("%s: %s", key, e)
            continue
        if not dry_run:
            write_month(data_root, payload)
        added.append(key)
        log.info("%s: %d șomeri în județul Brașov", key, payload["brasov"]["total"])
    return added, {"months_online": len(posts), "added": len(added), "requests": client.requests_made}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Șomajul lunar în județul Brașov, din statisticile ANOFM")
    parser.add_argument("--dry-run", action="store_true", help="nu scrie nimic pe disc")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        added, stats = run(data_dir=args.data_dir, dry_run=args.dry_run)
    except (FetchError, subprocess.SubprocessError) as e:
        log.error("Colectarea ANOFM a eșuat: %s", e)
        return 1
    log.info("ANOFM șomaj: %(months_online)d luni online, %(added)d noi, %(requests)d cereri", stats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
