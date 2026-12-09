"""Autorizații de construire emise de primăriile din județul Brașov („Ce se construiește”).

Surse verificate pe 09.12.2026 (robots.txt permite, fără captcha, fără autentificare):
- Făgăraș: https://www.primaria-fagaras.ro/index.php/primaria/autorizatii (listă HTML, 20 pe pagină,
  pagina fiecărei autorizații are obiectul și valoarea lucrărilor; robots.txt cere Crawl-delay 3);
- Victoria: https://primariavictoria.ro/index.php/primaria/autorizatii (listă HTML, 12 pe pagină);
- Predeal: https://www.primaria-predeal.ro/autorizatii-de-constructie-eliberate/ (câte un XLSX pe an);
- Zărnești: https://www.primaria-zarnesti.ro/informatii-publice-si-anunturi/formulare-si-alte-acte-utile/urbanism/autorizatii-de-construire-desfiintare/
  (câte un PDF pe lună, cu text; tabelul se reconstruiește din pozițiile blocurilor de text).
Nu folosim (vezi SKIPPED): registrul Primăriei Brașov (formular cu captcha Cloudflare Turnstile),
Râșnov (fișiere pe SharePoint, robots.txt interzice), Codlea (arhive ZIP anuale, nimic pentru anul curent).

Date personale (regula 6 din CLAUDE.md): beneficiarul se publică doar dacă e firmă sau instituție;
la persoanele fizice nu publicăm numele, nici numărul casei; numerele de carte funciară nu se păstrează.

Rezultatul: data/business/autorizatii/store.json (toate autorizațiile din anul curent și din anul trecut).
Rulare: python -m sources.autorizatii [--only fagaras,victoria] [--pages 2] [--dry-run] [--data-dir data]
"""
import argparse
import json
import logging
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.brasovcity import redact_private
from sources.constructii import parsers as P
from sources.constructii.privacy import COMPANY, PRIVATE, fold, scrub_text, split_beneficiary, strip_house_number
from sources.http import FetchError, PoliteClient
from sources.xlsx import read_sheets

log = logging.getLogger("sources.autorizatii")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
MIN_INTERVAL = 3.0  # Făgăraș cere Crawl-delay: 3; îl aplicăm tuturor
MAX_DETAILS = 60    # pagini de detalii noi pe rulare (Făgăraș); restul la rularea următoare

SOURCES = {
    "fagaras": {"place": "Făgăraș", "name": "Primăria Municipiului Făgăraș", "kind": "fagaras", "pages": 3,
                "url": "https://www.primaria-fagaras.ro/index.php/primaria/autorizatii"},
    "victoria": {"place": "Victoria", "name": "Primăria Orașului Victoria", "kind": "victoria", "pages": 3,
                 "url": "https://primariavictoria.ro/index.php/primaria/autorizatii"},
    "predeal": {"place": "Predeal", "name": "Primăria Orașului Predeal", "kind": "xlsx",
                "url": "https://www.primaria-predeal.ro/autorizatii-de-constructie-eliberate/"},
    "zarnesti": {"place": "Zărnești", "name": "Primăria Orașului Zărnești", "kind": "pdf",
                 "url": "https://www.primaria-zarnesti.ro/informatii-publice-si-anunturi/formulare-si-alte-acte-utile/"
                        "urbanism/autorizatii-de-construire-desfiintare/"},
}

# Verificate și lăsate deoparte; apar și pe pagina publică, ca cititorul să știe de ce lipsesc.
SKIPPED = {
    "brasov": {"place": "Brașov", "url": "https://www.brasovcity.ro/urbanism-si-constructii",
               "reason": "Registrul autorizațiilor se consultă doar printr-un formular protejat cu captcha; nu îl ocolim."},
    "rasnov": {"place": "Râșnov", "url": "https://www.primariarasnov.ro/acte-de-urbanism-emise-cetateni",
               "reason": "Listele lunare sunt fișiere pe SharePoint, iar robots.txt al SharePoint interzice accesul automat."},
    "codlea": {"place": "Codlea", "url": "https://www.municipiulcodlea.ro/index.php/servicii-publice/urbanism-si-dezvoltare/autorizatii",
               "reason": "Publică o arhivă ZIP pe an; pentru anul curent nu există încă listă."},
    "sacele": {"place": "Săcele", "url": "https://www.municipiulsacele.ro/directia-urbanism-arhitect-sef/",
               "reason": "Nu am găsit pe site o listă a autorizațiilor emise."},
}

RO_MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
             "septembrie", "octombrie", "noiembrie", "decembrie"]


# ---------- normalizare ----------

_PREFIX = re.compile(r"^\s*(jud(e[tț]ul)?\.?\s+bra[sș]ov\s*,?\s*)?((ora[sș]ul|ora[sș]|or\.|municipiul|mun\.)\s+[^,]+,\s*)?", re.I)
_STREET = re.compile(r"\b(str(?:ada)?\.?|calea|b-?dul\.?|bulevardul|bd\.?|aleea|[sș]oseaua|[sș]os\.|pia[tț]a|cartierul|"
                     r"zona|drumul|DN\s?\d+[A-Z]?)\s*([^,;()]+)", re.I)
_WORK_KINDS = [  # (tip, cuvinte în descriere) — prima potrivire câștigă
    ("Desființare", r"desf[iî]{0,2}n[tț]|demol"),
    ("Rețele și branșamente", r"gaz|bran[sș]ament|re[tț]e(a|le)|conduct|alimentare cu (energie|ap)|apa[- ]canal|"
                              r"canaliz|fibr[aă]|electric[aă]|racord|LES\b|LEA\b|PTA?B?\b|post de transformare|iluminat"),
    ("Locuințe colective", r"colectiv|\bbloc\b|imobil de locuin|apartamente|\bP\+[3-9]|\bS\+P\+[3-9]|\bD\+P\+[3-9]"),
    ("Locuință individuală", r"locuin|\bcas[aăe]\b|vacan[tț]"),
    ("Comercial, industrial, birouri", r"hal[aăe]\b|comercial|depozit|birou|showroom|industrial|produc[tț]ie|magazin|"
                                       r"service|sta[tț]ie|hotel|pensiune|cazare|restaurant"),
    ("Anexe, împrejmuiri", r"anex|[iî]mprejmuir|gard|garaj|magazie|[sș]opron|piscin"),
]


def classify(obj):
    """Tipul lucrării, dedus din descriere (aproximativ; pe pagină spunem asta)."""
    text = obj or ""
    for label, pattern in _WORK_KINDS:
        if re.search(pattern, text, re.I):
            return label
    return "Altele" if text else None


def clean_address(address, place):
    a = _PREFIX.sub("", P._clean(address))
    a = re.sub(r",?\s*(jud(e[tț]ul)?\.?\s+)?bra[sș]ov\s*$", "", a, flags=re.I).strip(" ,.")
    return a or None


def street_of(address):
    """Numele străzii (pentru filtru), fără număr: „str. Negoiu, nr. 113” -> „Negoiu”."""
    m = _STREET.search(address or "")
    if not m:
        return None
    name = re.split(r"\s+(nr\.?|num[aă]r)\b|\s+\d", m.group(2), maxsplit=1, flags=re.I)[0]
    name = re.sub(r"\b(fn|f\.n\.?)\b", "", name, flags=re.I).strip(" .,-")
    if len(name) < 3 or not re.search(r"[A-Za-zĂÂÎȘȚăâîșț]{3}", name):
        return None
    kind = m.group(1).lower().rstrip(".")
    if kind.startswith(("cartier", "zona", "calea", "dn", "b", "aleea", "pia", "șos", "sos")) and not kind.startswith("bd"):
        prefix = {"cartierul": "Cartierul", "zona": "Zona", "calea": "Calea", "aleea": "Aleea", "piata": "Piața",
                  "piața": "Piața", "soseaua": "Șoseaua", "șoseaua": "Șoseaua", "sos": "Șoseaua", "șos": "Șoseaua"}.get(kind)
        if kind.startswith(("b-dul", "bdul", "bulevardul")):
            prefix = "Bulevardul"
        if kind.startswith("dn"):
            return m.group(1).upper().replace(" ", "")
        name = f"{prefix} {name}" if prefix else name
    return " ".join(w if w.isupper() and len(w) <= 3 else w[:1].upper() + w[1:].lower() for w in name.split())


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", fold(text).lower()).strip("-")


def sentence_case(text):
    t = P._clean(text)
    if t and t.upper() == t and len(t) > 12:  # TOT CU MAJUSCULE -> propoziție
        t = t.lower()
    return t[:1].upper() + t[1:] if t else t


def normalize(raw, uat, now):
    """Rândul brut din sursă -> înregistrarea publică (fără date personale)."""
    src = SOURCES[uat]
    beneficiary, btype = split_beneficiary(raw.get("beneficiary"))
    address = clean_address(raw.get("address"), src["place"]) if raw.get("address") else None
    address_kind = raw.get("address_kind") or "lucrare"
    if address and btype != COMPANY:
        # persoană fizică: în registrul Făgărașului adresa e a solicitantului (domiciliu) -> nu o publicăm deloc;
        # la celelalte e adresa lucrării -> doar strada, fără număr.
        address = None if address_kind == "solicitant" else strip_house_number(address)
    obj = raw.get("object")
    obj = sentence_case(scrub_text(redact_private(obj))) if obj else None
    d = raw.get("date")
    year = d.year if d else raw.get("year")
    if d and d > now.date():  # dată din viitor = greșeală de tastare în registru; nu o afișăm
        d = None
    nr = raw.get("number")
    ident = raw.get("id") or f"{uat}-{year or 'x'}-{nr}"
    return {
        "id": ident, "uat": uat, "place": src["place"], "number": nr,
        "date": d.isoformat() if d else None, "year": year,
        "object": obj or None, "work_kind": classify(obj),
        "beneficiary": beneficiary, "beneficiary_type": btype,
        "address": address or None, "address_kind": address_kind,
        "street": street_of(address) if address and address_kind == "lucrare" else None,
        "value_lei": raw.get("value"),
        "source_url": raw.get("url") or src["url"], "list_url": src["url"], "source_name": src["name"],
    }


# ---------- colectare pe surse ----------

def _html(client, url):
    return client.request_bytes(url, accept="text/html").decode("utf-8", "replace")


def collect_fagaras(client, known, pages, max_details=MAX_DETAILS):
    src = SOURCES["fagaras"]
    rows = []
    for i in range(pages):
        url = src["url"] + (f"/P{20 * i}" if i else "")
        page_rows, _ = P.fagaras_list(_html(client, url), url)
        if not page_rows:
            break
        rows += page_rows
    details = 0
    for r in rows:
        r["id"] = "fagaras-" + r["url"].rstrip("/").rsplit("/", 1)[-1]
        old = known.get(r["id"])
        if old and old.get("object"):
            r["object"], r["value"] = old["object"], old.get("value_lei")
            continue
        if details >= max_details:
            continue
        try:
            det = P.fagaras_detail(_html(client, r["url"]))
        except FetchError as e:
            log.warning("Făgăraș: detaliile %s nu s-au putut citi: %s", r["url"], e)
            continue
        details += 1
        r["object"], r["value"] = det["object"], det["value"]
        r["date"] = r["date"] or det["date"]
    return rows


def collect_victoria(client, known, pages):
    src = SOURCES["victoria"]
    rows = []
    for i in range(pages):
        url = src["url"] + (f"/P{12 * i}" if i else "")
        page_rows = P.victoria_list(_html(client, url), src["url"])
        if not page_rows:
            break
        rows += page_rows
    return rows


def collect_predeal(client, years):
    src = SOURCES["predeal"]
    links = P.file_links(_html(client, src["url"]), src["url"], r"\.(xlsx|ods)$")
    rows = []
    for text, url in links:
        m = re.search(r"(20\d{2})\s*$", text)
        if not m or int(m.group(1)) not in years or not url.lower().endswith(".xlsx"):
            continue  # .ods și PDF-urile vechi nu le citim
        year = int(m.group(1))
        rows += P.xlsx_rows(read_sheets(client.request_bytes(url, max_bytes=10_000_000)), url, year=year)
    return rows


def collect_zarnesti(client, years, files_done):
    src = SOURCES["zarnesti"]
    links = P.file_links(_html(client, src["url"]), src["url"], r"AUTORIZA\w*.*\.pdf$|autorizatii-de-construire.*\.pdf$")
    rows, new_files = [], {}
    for text, url in links:
        m = re.search(r"(20\d{2})", text + " " + url.rsplit("/", 1)[-1])
        if not m or int(m.group(1)) not in years:
            continue
        if url in files_done:
            continue  # un PDF lunar nu se mai schimbă; îl citim o singură dată
        try:
            raw = client.request_bytes(url, accept="application/pdf", max_bytes=15_000_000)
        except FetchError as e:
            log.warning("Zărnești: %s: %s", url, e)
            continue
        found = P.pdf_table_rows(P.pdf_blocks(raw), url)
        if not found:
            log.warning("Zărnești: %s nu are tabel cu text (poate e scanat); îl sar.", url)
        rows += found
        new_files[url] = len(found)
    return rows, new_files


# ---------- store ----------

def store_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "business" / "autorizatii" / "store.json"


def load_store(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {"items": {}, "sources": {}, "files_done": {}}


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def merge(store, uat, records, now):
    """Adaugă sau actualizează; păstrează `first_seen`. Nu șterge nimic (o autorizație emisă rămâne emisă)."""
    items = store.setdefault("items", {})
    added = 0
    today = now.date().isoformat()
    for rec in records:
        old = items.get(rec["id"])
        rec["first_seen"] = (old or {}).get("first_seen") or today
        rec["last_seen"] = today
        if not old:
            added += 1
        items[rec["id"]] = rec
    return added


def run(data_dir=None, client=None, only=None, pages=None, dry_run=False, now=None):
    now = now or datetime.now(TZ).replace(tzinfo=None)
    path = store_path(data_dir)
    store = load_store(path)
    client = client or PoliteClient(cache_dir=path.parent.parent.parent / "cache" / "http", min_interval=MIN_INTERVAL)
    years = {now.year, now.year - 1}
    stats = {}
    known_by_uat = {}
    for it in store.get("items", {}).values():
        known_by_uat.setdefault(it["uat"], {})[it["id"]] = it
    for uat, src in SOURCES.items():
        if only and uat not in only:
            continue
        known = known_by_uat.get(uat, {})
        try:
            if src["kind"] == "fagaras":
                raw = collect_fagaras(client, known, pages or src["pages"])
            elif src["kind"] == "victoria":
                raw = collect_victoria(client, known, pages or src["pages"])
            elif src["kind"] == "xlsx":
                raw = collect_predeal(client, years)
            else:
                raw, files = collect_zarnesti(client, years, store.setdefault("files_done", {}))
                if not dry_run:
                    store["files_done"].update(files)
        except FetchError as e:
            log.error("%s: sursa nu a răspuns: %s", src["place"], e)
            store.setdefault("sources", {})[uat] = dict(store.get("sources", {}).get(uat) or {},
                                                        error=str(e)[:200], checked=now.isoformat(timespec="seconds"))
            stats[uat] = {"eroare": str(e)[:120]}
            continue
        records = [normalize(r, uat, now) for r in raw]
        records = [r for r in records if r["number"] and (r["year"] in years or r["year"] is None)]
        if dry_run:
            for r in records[:5]:
                log.info("[%s] %s/%s | %s | %s | %s", uat, r["number"], r["date"], r["object"], r["beneficiary"] or r["beneficiary_type"], r["address"])
            stats[uat] = {"gasite": len(records)}
            continue
        added = merge(store, uat, records, now)
        n_total = sum(1 for it in store["items"].values() if it["uat"] == uat)
        store.setdefault("sources", {})[uat] = {"place": src["place"], "name": src["name"], "url": src["url"],
                                                 "checked": now.isoformat(timespec="seconds"), "error": None,
                                                 "count": n_total}
        stats[uat] = {"gasite": len(records), "noi": added, "total": n_total}
    if not dry_run:
        store["updated"] = now.isoformat(timespec="seconds")
        store["skipped"] = SKIPPED
        _write(path, store)
    stats["cereri"] = client.requests_made
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description="Autorizații de construire emise în județul Brașov")
    parser.add_argument("--only", default="", help="surse, separate prin virgulă: " + ",".join(SOURCES))
    parser.add_argument("--pages", type=int, default=None, help="câte pagini de listă (Făgăraș, Victoria)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    only = {s.strip() for s in args.only.split(",") if s.strip()} or None
    stats = run(data_dir=args.data_dir, only=only, pages=args.pages, dry_run=args.dry_run)
    log.info("Autorizații: %s", json.dumps(stats, ensure_ascii=False))
    failed = [k for k, v in stats.items() if isinstance(v, dict) and "eroare" in v]
    return 1 if failed and len(failed) == len([k for k in stats if k != "cereri"]) else 0


if __name__ == "__main__":
    sys.exit(main())
