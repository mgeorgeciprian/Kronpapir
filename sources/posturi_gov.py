"""Concursuri pentru posturi în instituțiile publice din județul Brașov, de pe posturi.gov.ro.

Sursa: portalul guvernamental https://posturi.gov.ro (WordPress). robots.txt (verificat 09.12.2026)
interzice doar /wp-admin/; site-ul nu are termeni de utilizare care să interzică preluarea.
- lista: API-ul public WordPress (`/wp-json/wp/v2/pg_job?pg_job_judet=<Brașov>`), câte 100 pe pagină;
- pentru fiecare anunț nou sau modificat: pagina anunțului (JSON-LD JobPosting al portalului:
  instituția, data publicării, termenul) și textul anunțului, din care scoatem doar termenul de
  depunere a dosarelor, data primei probe și numărul de posturi. Ce nu găsim rămâne null.
Nu păstrăm textul anunțului și nici persoanele de contact.

Rezultatul: data/jobs/posturi_gov_brasov.json. Pagina: /locuri-de-munca-brasov/posturi-la-stat (web/posturi.py).
Rulare: python -m sources.posturi_gov [--dry-run] [--data-dir data] [--max-pages 40]
"""
import argparse
import html as htmlmod
import json
import logging
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from sources.http import FetchError, PoliteClient

log = logging.getLogger("sources.posturi_gov")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
SITE = "https://posturi.gov.ro"
API = SITE + "/wp-json/wp/v2"
COUNTY_SLUG = "brasov"
LIST_URL = SITE + "/judet/brasov/"
PER_PAGE = 100
MAX_PAGES = 60          # pagini de anunțuri citite pe rulare (restul la rularea următoare)
KEEP_DAYS = 60          # anunțurile ieșite din listă le păstrăm atât (pagina lor dă 410), apoi le ștergem
FIELDS = "id,date,modified,link,title,pg_job_oras,pg_job_tip,pg_job_categorie,pg_job_nivel"
MONTHS = {"ianuarie": 1, "februarie": 2, "martie": 3, "aprilie": 4, "mai": 5, "iunie": 6, "iulie": 7,
          "august": 8, "septembrie": 9, "octombrie": 10, "noiembrie": 11, "decembrie": 12}


def fold(text):
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def slugify(text, limit=80):
    s = re.sub(r"[^a-z0-9]+", "-", fold(text)).strip("-")
    return s[:limit].rstrip("-") or "post"


def clean(text):
    return re.sub(r"\s+", " ", htmlmod.unescape(text or "").replace("\xa0", " ")).strip()


_DATE_NUM = re.compile(r"(\d{1,2})\s*[./\-]\s*(\d{1,2})\s*[./\-]\s*(\d{4})")
_DATE_TXT = re.compile(r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(\d{4})")


def dates_in(text):
    """Toate datele dintr-un text, în ordine: „10.12.2026 – 23.12.2026”, „23 decembrie 2026”."""
    found = []
    f = fold(text)
    for m in _DATE_NUM.finditer(f):
        found.append((m.start(), m.group(3), m.group(2), m.group(1)))
    for m in _DATE_TXT.finditer(f):
        found.append((m.start(), m.group(3), MONTHS[m.group(2)], m.group(1)))
    out = []
    for _pos, y, mo, d in sorted(found):
        try:
            out.append(date(int(y), int(mo), int(d)))
        except ValueError:
            continue
    return out


_BLOCKS = ["p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"]


def text_lines(html):
    """Textul anunțului, câte un rând pe paragraf / rând de tabel („Proba scrisă | 12.01.2027”)."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tr in soup.find_all("tr"):
        cells = [clean(td.get_text("")) for td in tr.find_all(["td", "th"])]
        tr.replace_with(soup.new_string("\n" + " | ".join(c for c in cells if c) + "\n"))
    for tag in soup.find_all(_BLOCKS):
        tag.insert_after(soup.new_string("\n"))
    return [clean(l) for l in soup.get_text("").split("\n") if clean(l)]


_DEADLINE = re.compile(r"depunere[a]?\s+(a\s+)?dosare|dosarele\s+(de\s+(concurs|inscriere)\s+)?se\s+(pot\s+)?depun|"
                       r"data\s+limita|termen(ul)?\s+(limita\s+)?(de|pentru)\s+depunere|inscrieri(le)?\s+se\s+fac|"
                       r"perioada\s+de\s+depunere|depunerea\s+candidaturilor|termen(ul)?\s+de\s+inscriere")
_EXAMS = [("proba scrisă", re.compile(r"prob(a|ei)\s+scris|test(ul|ului)?\s+scris|examen(ul)?\s+scris|lucrar(ea|ii)\s+scris")),
          ("proba practică", re.compile(r"prob(a|ei)\s+practic|prob(a|ei)\s+clinic")),
          ("interviul", re.compile(r"interviu"))]
_NOT_EXAM = re.compile(r"contesta|rezultat|afisare|selectia\s+dosare|selectie\s+dosare")


def extract_deadline(lines, posted=None):
    """Ultima dată din rândul despre depunerea dosarelor (sau din rândul următor, la tabele)."""
    for i, line in enumerate(lines):
        f = fold(line)
        if not _DEADLINE.search(f) or "contesta" in f:
            continue
        ds = dates_in(line) or (dates_in(lines[i + 1]) if i + 1 < len(lines) else [])
        ds = [d for d in ds if not posted or d >= posted]
        if ds:
            return max(ds)
    return None


def extract_exam(lines, after=None):
    """(data, tipul) primei probe: scrisă, altfel practică, altfel interviul. Fără contestații și rezultate."""
    for label, pattern in _EXAMS:
        best = None
        for i, line in enumerate(lines):
            f = fold(line)
            if not pattern.search(f) or _NOT_EXAM.search(f):
                continue
            ds = dates_in(line) or (dates_in(lines[i + 1]) if i + 1 < len(lines) and not _NOT_EXAM.search(fold(lines[i + 1])) else [])
            ds = [d for d in ds if not after or d >= after]
            if ds and (best is None or min(ds) < best):
                best = min(ds)
        if best:
            return best, label
    return None, None


def extract_positions(lines, title=""):
    """Numărul de posturi scos la concurs, dacă anunțul îl spune clar."""
    for line in lines[:40]:
        f = fold(line)
        m = (re.search(r"numarul\s+(?:de\s+)?posturi(?:lor)?\s*:?\s*(\d{1,3})\b", f)
             or re.search(r"\b(\d{1,3})\s+posturi?\s+(?:vacant|temporar|contractual)", f))
        if m:
            n = int(m.group(1))
            return n if 0 < n < 500 else None
    m = re.match(r"^\s*(\d{1,3})\s+posturi\b", fold(title))
    return int(m.group(1)) if m else None


def parse_job_page(html):
    """Din pagina anunțului: JSON-LD JobPosting (instituție, date), linkul anunțului oficial, textul."""
    soup = BeautifulSoup(html, "html.parser")
    ld = {}
    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        for d in data if isinstance(data, list) else [data]:
            if isinstance(d, dict) and d.get("@type") == "JobPosting":
                ld = d
    deadline_el = soup.select_one(".pg-meta-deadline")
    doc = soup.select_one("a.pg-btn-pill[href]")
    prose = soup.select_one(".pg-prose")
    org = (ld.get("hiringOrganization") or {}).get("name") if isinstance(ld.get("hiringOrganization"), dict) else None
    return {
        "institution": clean(org) or None,
        "date_posted": (ld.get("datePosted") or "")[:10] or None,
        "portal_deadline": clean(deadline_el.get_text()) if deadline_el else ((ld.get("validThrough") or "")[:10] or None),
        "announcement_url": doc["href"] if doc and doc["href"].startswith("http") else None,
        "lines": text_lines(ld.get("description") or (str(prose) if prose else "")),
    }


def comma_diacritics(text):
    """ş/ţ cu sedilă -> ș/ț cu virgulă (regula de stil KronPapir)."""
    return (text or "").translate(str.maketrans("şţŞŢ", "șțȘȚ"))


def nice_place(name):
    """„BRAŞOV” -> „Brașov”, „SÂNPETRU” -> „Sânpetru”, „TÂRLUNGENI” -> „Târlungeni”."""
    if not name:
        return None
    t = comma_diacritics(clean(name))
    if t.upper() == t:
        t = "-".join(" ".join(w[:1].upper() + w[1:].lower() for w in part.split()) for part in t.split("-"))
    return t


_ROMAN = re.compile(r"\b(i{1,3}|iv|vi{0,3}|ia|ix|x)\b")


def tidy_title(title):
    t = comma_diacritics(clean(title))
    t = re.sub(r"^(anun[tț]\s+)?(concurs|selec[tț]ie)\s+(pentru\s+)?(ocuparea\s+)?(postului\s+(de\s+)?)?", "", t, flags=re.I)
    if t.upper() == t and len(t) > 6:
        t = _ROMAN.sub(lambda m: m.group(1).upper(), t.lower())
    t = re.sub(r"\bcod(ul)?\s+cor\b", lambda m: m.group(0)[:-3] + "COR", t, flags=re.I)
    t = _ROMAN.sub(lambda m: m.group(1).upper(), t) if re.search(r"\b(i{1,3}|ia)$", t) else t
    return (t[:1].upper() + t[1:]) if t else clean(title)


def iso(d):
    return d.isoformat() if isinstance(d, date) else d


def build_job(item, page, terms, now):
    lines = page["lines"]
    posted = page["date_posted"] or (item.get("date") or "")[:10] or None
    posted_d = date.fromisoformat(posted) if posted else None
    deadline = extract_deadline(lines, posted_d)
    exam, exam_kind = extract_exam(lines, after=deadline or posted_d)
    title = tidy_title((item.get("title") or {}).get("rendered") or "")
    loc_ids = item.get("pg_job_oras") or []
    locality = nice_place(next((terms["oras"].get(i) for i in loc_ids if terms["oras"].get(i)), None))
    return {
        "id": str(item["id"]),
        "slug": f"{item['id']}-{slugify(title)}",
        "title": title,
        "institution": comma_diacritics(page["institution"]) or None,
        "locality": locality,
        "job_type": next((terms["tip"].get(i) for i in item.get("pg_job_tip") or [] if terms["tip"].get(i)), None),
        "category": next((terms["categorie"].get(i) for i in item.get("pg_job_categorie") or [] if terms["categorie"].get(i)), None),
        "level": next((terms["nivel"].get(i) for i in item.get("pg_job_nivel") or [] if terms["nivel"].get(i)), None),
        "positions": extract_positions(lines, title),
        "date_posted": posted,
        "deadline": iso(deadline),
        "exam_date": iso(exam),
        "exam_kind": exam_kind,
        "portal_deadline": page["portal_deadline"],
        "source_url": item.get("link"),
        "announcement_url": page["announcement_url"],
        "modified": item.get("modified"),
    }


# ---------- colectare ----------

def _api(path, **params):
    return f"{API}/{path}?{urlencode(params)}"


def county_id(client):
    data = client.request_json(_api("pg_job_judet", slug=COUNTY_SLUG, _fields="id,slug,name"))
    if not data:
        raise FetchError("Județul Brașov nu există în taxonomia posturi.gov.ro")
    return data[0]["id"]


def load_terms(client, ids_by_tax):
    """Numele termenilor (localitate, tip, categorie, nivel) pentru id-urile întâlnite."""
    out = {}
    for key, tax in (("oras", "pg_job_oras"), ("tip", "pg_job_tip"), ("categorie", "pg_job_categorie"), ("nivel", "pg_job_nivel")):
        ids = sorted(ids_by_tax.get(key) or [])
        names = {}
        for i in range(0, len(ids), 100):
            chunk = ids[i:i + 100]
            for t in client.request_json(_api(tax, include=",".join(map(str, chunk)), per_page=100, _fields="id,name")):
                names[t["id"]] = clean(t["name"])
        out[key] = names
    return out


def list_jobs(client, cid):
    items, page = [], 1
    while True:
        try:
            batch = client.request_json(_api("pg_job", pg_job_judet=cid, per_page=PER_PAGE, page=page,
                                             _fields=FIELDS, orderby="date", order="desc"))
        except FetchError as e:
            if page > 1 and "400" in str(e):  # WordPress: pagina de după ultima
                break
            raise
        items += batch
        if len(batch) < PER_PAGE or page >= 20:
            break
        page += 1
    return items


def store_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "jobs" / "posturi_gov_brasov.json"


def load_store(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {"jobs": {}}


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def run(data_dir=None, client=None, dry_run=False, now=None, max_pages=MAX_PAGES):
    now = now or datetime.now(TZ).replace(tzinfo=None)
    path = store_path(data_dir)
    store = load_store(path)
    client = client or PoliteClient(cache_dir=path.parent.parent / "cache" / "http", cache_ttl=1800)
    cid = county_id(client)
    items = list_jobs(client, cid)
    ids = {"oras": set(), "tip": set(), "categorie": set(), "nivel": set()}
    for it in items:
        for key in ids:
            ids[key].update(it.get(f"pg_job_{key}") or [])
    terms = load_terms(client, ids)
    jobs = store.setdefault("jobs", {})
    today = now.date().isoformat()
    stats = {"in_lista": len(items), "noi": 0, "actualizate": 0, "pagini": 0, "erori": 0}
    seen = set()
    for it in items:
        jid = str(it["id"])
        seen.add(jid)
        old = jobs.get(jid)
        if old and old.get("modified") == it.get("modified"):
            old.update(active=True, last_seen=today, locality=nice_place(old.get("locality")))
            continue
        if stats["pagini"] >= max_pages:
            continue  # restul la rularea următoare
        try:
            page = parse_job_page(client.request_bytes(it["link"], accept="text/html").decode("utf-8", "replace"))
        except FetchError as e:
            log.warning("Anunțul %s nu s-a putut citi: %s", it.get("link"), e)
            stats["erori"] += 1
            continue
        stats["pagini"] += 1
        job = build_job(it, page, terms, now)
        if dry_run:
            log.info("%s | %s | %s | termen %s | probă %s (%s)", job["title"][:50], job["institution"], job["locality"],
                     job["deadline"], job["exam_date"], job["exam_kind"])
            continue
        job.update(first_seen=(old or {}).get("first_seen") or today, last_seen=today, active=True)
        stats["noi" if not old else "actualizate"] += 1
        jobs[jid] = job
    cutoff = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    for jid in list(jobs):
        if jid not in seen:
            jobs[jid]["active"] = False
            if (jobs[jid].get("last_seen") or "") < cutoff:
                del jobs[jid]
    if not dry_run:
        store.update(fetched_at=now.replace(tzinfo=TZ).isoformat(timespec="seconds"), source_url=LIST_URL,
                     county_term=cid)
        _write(path, store)
    stats["cereri"] = client.requests_made
    return stats


def main(argv=None):
    parser = argparse.ArgumentParser(description="Concursuri pentru posturi la stat în județul Brașov (posturi.gov.ro)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--max-pages", type=int, default=MAX_PAGES)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        stats = run(data_dir=args.data_dir, dry_run=args.dry_run, max_pages=args.max_pages)
    except FetchError as e:
        log.error("posturi.gov.ro nu a răspuns: %s", e)
        return 1
    log.info("posturi.gov.ro: %s", json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
