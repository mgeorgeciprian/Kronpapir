"""Piața imobiliară: comunicatele lunare ANCPI despre tranzacții, ipoteci și bunuri viitoare.

Sursa: https://www.ancpi.ro/media/ (comunicatele „Tranzacțiile imobiliare din <lună> <an>”).
Din decembrie 2025 (site-ul nou ANCPI) nu mai există fișierele XLS/PDF cu toate județele; comunicatul
dă doar totalurile naționale și primele/ultimele trei județe și reședințe de județ. Le copiem exact.
Cifrele Brașovului (județ sau municipiu) există doar în lunile în care Brașovul e în aceste liste;
altfel rămân `null` (CLAUDE.md, regula 1). Nu calculăm și nu estimăm nimic aici.

robots.txt ANCPI: `User-agent: *` are `Allow: /`, cu „Content-Signal: search=yes, ai-train=no,
use=reference”; folosim cifrele ca referință, cu link la comunicat, și nu antrenăm nimic pe ele.

Rezultatul: data/business/ancpi/history.json ({„AAAA-LL”: lună}) și latest.json (ultima lună).
Rulare: python -m sources.ancpi [--dry-run] [--backfill] [--data-dir data]
"""
import argparse
import html
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import FetchError, PoliteClient

log = logging.getLogger("sources.ancpi")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
SITE = "https://www.ancpi.ro"
SITEMAP = SITE + "/sitemap-0.xml"
MEDIA = SITE + "/media/"
COUNTY = "Brașov"
MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]
_RELEASE = re.compile(r"/media/tranzactii-imobiliare-(" + "|".join(MONTHS) + r")-(\d{4})/")
_COMMA = str.maketrans({"ş": "ș", "ţ": "ț", "Ş": "Ș", "Ţ": "Ț"})
_NUM = r"(\d{1,3}(?:\.\d{3})+|\d+)"
# „București – 9.212”: numele începe cu majusculă; cuvintele mici dinainte („înregistrate în”) nu intră
_PAIR = re.compile(r"([A-ZĂÂÎȘȚŞŢ][\w.\-]*(?:[ \-][A-ZĂÂÎȘȚŞŢ][\w.\-]*)*)\s*[–—-]\s*" + _NUM)


def to_int(text):
    return int(text.replace(".", "")) if text else None


def norm_name(name):
    return " ".join(name.translate(_COMMA).split())


def release_urls(sitemap_xml):
    """[(„AAAA-LL”, url)] cronologic, din sitemap."""
    out = {}
    for loc in re.findall(r"<loc>([^<]+)</loc>", sitemap_xml):
        m = _RELEASE.search(loc)
        if m:
            out[f"{m.group(2)}-{MONTHS.index(m.group(1)) + 1:02d}"] = loc.strip()
    return sorted(out.items())


def page_text(raw_html):
    """Textul comunicatului: de la „Comunicat de presă” până la „Relații cu presa”."""
    t = re.sub(r"(?s)<(script|style|noscript)\b.*?</\1>", " ", raw_html)
    t = re.sub(r"(?s)<!--.*?-->", " ", t)
    t = re.sub(r"<[^>]+>", "\n", t)
    lines = [" ".join(l.split()) for l in html.unescape(t).splitlines()]
    lines = [l for l in lines if l]
    start = next((i for i, l in enumerate(lines) if l == "Comunicat de presă"), None)
    if start is None:
        raise ValueError("Nu găsesc „Comunicat de presă” în pagină")
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("Relații cu presa")), len(lines))
    return [l.translate(_COMMA) for l in lines[start + 1:end]]


def _sentences(paragraphs):
    out = []
    for p in paragraphs:
        # punctul de mii („45.268”) nu e urmat de spațiu, deci nu taie propoziția
        out += [s.strip() for s in re.split(r"\.\s+(?=[A-ZĂÂÎȘȚ])", p) if s.strip()]
    return out


def pairs(text):
    return [[norm_name(n), to_int(v)] for n, v in _PAIR.findall(text)]


def _signed(sentence, after):
    """„cu 10.419 mai puține/mai multe/mai mic/mai mare” după `after` -> număr cu semn."""
    m = re.search(after + r".*?cu (?P<n>\d{1,3}(?:\.\d{3})+|\d+) mai (?P<w>multe|mulți|mare|puține|puțini|mic)", sentence)
    if not m:
        return None
    n = to_int(m.group("n"))
    return n if m.group("w") in ("multe", "mulți", "mare") else -n


def parse_release(raw_html, url=None):
    """Comunicatul -> dict cu cifrele publicate. Ce nu apare în comunicat rămâne None sau listă goală."""
    lines = page_text(raw_html)
    published, title = None, None
    for i, l in enumerate(lines[:4]):
        m = re.fullmatch(r"(\d{1,2}) (" + "|".join(MONTHS) + r") (\d{4})", l)
        if m:
            published = f"{m.group(3)}-{MONTHS.index(m.group(2)) + 1:02d}-{int(m.group(1)):02d}"
            title = lines[i + 1] if i + 1 < len(lines) else None
            break
    tm = re.search(r"din (" + "|".join(MONTHS) + r") (\d{4})", title or "")
    if not tm:
        raise ValueError("Nu găsesc luna în titlul comunicatului")
    period = f"{tm.group(2)}-{MONTHS.index(tm.group(1)) + 1:02d}"
    body = lines[lines.index(title) + 1:]
    nat = {"vanzari": None, "vanzari_diff_luna": None, "vanzari_diff_an": None, "vanzari_an_anterior": None,
           "ipoteci": None, "ipoteci_diff_an": None, "bunuri_viitoare": None, "vanzari_an_total": None}
    lists = {k: [] for k in ("vanzari_top", "vanzari_bottom", "resedinte_top", "resedinte_bottom",
                             "ipoteci_top", "ipoteci_bottom", "agricol_top", "bunuri_viitoare_top")}
    for s in _sentences(body):
        low = s.lower()
        if "întregii țări" in low and "vândute" in low and nat["vanzari"] is None:
            m = re.search(_NUM + r" (?:de )?imobile", s)
            nat["vanzari"] = to_int(m.group(1)) if m else None
            nat["vanzari_diff_luna"] = _signed(s, r"imobile")
        elif "perioada similară" in low and nat["vanzari_diff_an"] is None:
            nat["vanzari_diff_an"] = _signed(s, r"")
            m = re.search(r"când au fost vândute " + _NUM, s)
            nat["vanzari_an_anterior"] = to_int(m.group(1)) if m else None
        elif low.startswith("cele mai multe vânzări de imobile"):
            lists["vanzari_top"] = pairs(s)
        elif low.startswith("județele cu cele mai puține imobile vândute"):
            lists["vanzari_bottom"] = pairs(s)
        elif "reședințele de județ" in low:
            top, _, bottom = s.partition("iar cele mai puține")
            lists["resedinte_top"], lists["resedinte_bottom"] = pairs(top), pairs(bottom)
        elif "bunurilor viitoare" in low and "au fost înregistrate" in low and "cele mai multe" not in low:
            m = re.search(r"înregistrate " + _NUM + r" (?:de )?operațiuni", s)
            nat["bunuri_viitoare"] = to_int(m.group(1)) if m else None
        elif low.startswith("cele mai multe cereri de înscriere"):
            lists["bunuri_viitoare_top"] = pairs(s)
        elif low.startswith("numărul ipotecilor"):
            m = re.search(r"a fost de " + _NUM, s)
            nat["ipoteci"] = to_int(m.group(1)) if m else None
            nat["ipoteci_diff_an"] = _signed(s, r"a fost de")
        elif low.startswith("cele mai multe operațiuni de acest gen") and nat["ipoteci"] is not None:
            lists["ipoteci_top"] = pairs(s)
        elif low.startswith("la polul opus") and lists["ipoteci_top"] and not lists["ipoteci_bottom"]:
            lists["ipoteci_bottom"] = pairs(s)
        elif "terenuri agricole" in low and "cele mai multe" in low:
            lists["agricol_top"] = pairs(re.sub(r"^.*?\bsunt\b", "", s))
        elif re.match(r"în \d{4}, au fost tranzacționate în total", low):
            m = re.search(r"total " + _NUM, s)
            nat["vanzari_an_total"] = to_int(m.group(1)) if m else None
    if nat["vanzari"] is None:
        raise ValueError(f"Nu găsesc numărul de imobile vândute în comunicatul pentru {period}")

    def find(key):
        return next((v for n, v in lists[key] if n == COUNTY), None)

    brasov = {
        "judet_vanzari": find("vanzari_top") or find("vanzari_bottom"),
        "municipiu_vanzari": find("resedinte_top") or find("resedinte_bottom"),
        "judet_ipoteci": find("ipoteci_top") or find("ipoteci_bottom"),
        "judet_agricol": find("agricol_top"),
        "judet_bunuri_viitoare": find("bunuri_viitoare_top"),
    }
    return {"period": period, "published": published, "title": title, "source_url": url,
            "national": nat, "lists": lists, "brasov": brasov}


def out_dir(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "business" / "ancpi"


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def load_history(folder):
    try:
        return json.loads((Path(folder) / "history.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def run(data_dir=None, client=None, dry_run=False, backfill=False, now=None):
    """Citește comunicatele noi (sau toate, cu backfill) și actualizează istoricul."""
    now = now or datetime.now(TZ)
    data_root = Path(data_dir or BASE_DIR / "data")
    client = client or PoliteClient(cache_dir=data_root / "cache" / "http", cache_ttl=6 * 3600)
    folder = out_dir(data_root)
    hist = load_history(folder)
    sitemap = client.request_bytes(SITEMAP, accept="application/xml").decode("utf-8", "replace")
    releases = release_urls(sitemap)
    if not releases:
        raise FetchError("Nu găsesc comunicatele „Tranzacțiile imobiliare” în sitemap-ul ANCPI")
    todo = releases if backfill else [r for r in releases if r[0] not in hist][-3:]
    errors = 0
    for period, url in todo:
        try:
            entry = parse_release(client.request_bytes(url, accept="text/html").decode("utf-8", "replace"), url)
        except (FetchError, ValueError) as e:
            log.warning("ANCPI %s: %s", period, e)
            errors += 1
            continue
        if entry["period"] != period:
            log.warning("ANCPI %s: titlul spune %s; păstrez titlul", url, entry["period"])
        entry["fetched_at"] = now.isoformat(timespec="seconds")
        hist[entry["period"]] = entry
        log.info("ANCPI %s: %s imobile vândute în țară; Brașov %s", entry["period"],
                 entry["national"]["vanzari"], json.dumps(entry["brasov"], ensure_ascii=False))
    if not hist:
        raise FetchError("Niciun comunicat ANCPI nu s-a putut citi")
    latest = hist[max(hist)]
    if not dry_run:
        _write(folder / "history.json", dict(sorted(hist.items())))
        _write(folder / "latest.json", latest)
    log.info("ANCPI: %d comunicate citite, %d erori, %d luni în istoric, %d cereri",
             len(todo) - errors, errors, len(hist), client.requests_made)
    return latest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tranzacții imobiliare ANCPI (comunicatele lunare)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--backfill", action="store_true", help="recitește toate comunicatele din sitemap")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        run(data_dir=args.data_dir, dry_run=args.dry_run, backfill=args.backfill)
    except FetchError as e:
        log.error("ANCPI a eșuat: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
