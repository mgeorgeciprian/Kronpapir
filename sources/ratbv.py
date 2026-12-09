"""Orarele tuturor liniilor RAT Brașov, în fiecare stație, din afișajele oficiale de pe ratbv.ro.

Sursa: https://ratbv.ro/trasee-si-orare/ (lista liniilor) și afișajele https://www.ratbv.ro/afisaje/<linia>-dus.html /
-intors.html: pentru fiecare direcție, lista stațiilor (`<linia>-<dir>/div_list_ro.html`) și câte o pagină cu orele
de plecare din fiecare stație, separat pe tipuri de zi („LUNI-VINERI”, „SÂMBĂTĂ - DUMINICĂ” sau „SÂMBĂTĂ” și
„DUMINICĂ”), cu data „Valabil din”. Ultima stație din listă e capătul: nu are orar propriu (linkul ei duce la
direcția inversă). robots.txt nu există pe ratbv.ro (404). Alternativa GTFS (osm2gtfs, din OpenStreetMap) nu e a
RAT și nu are orarele oficiale, deci nu o folosim.

Cereri: o cerere la 2 secunde (PoliteClient). O citire completă înseamnă ~2.800 de pagini (~1,5 ore), așa că rularea
zilnică verifică doar prima stație a fiecărei direcții („Valabil din”) și recitește toate stațiile doar pentru
direcțiile la care s-a schimbat orarul, n-au date sau datele au peste FULL_EVERY zile.

Rezultatul: data/ratbv/linii.json. O direcție care eșuează își păstrează datele vechi, cu eroarea notată.

Rulare: python -m sources.ratbv [--dry-run] [--data-dir DIR] [--only 5,20] [--full]
"""
import argparse
import html
import json
import logging
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import FetchError
from sources.iarna.client import IarnaClient

log = logging.getLogger("sources.ratbv")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
INDEX_URL = "https://ratbv.ro/trasee-si-orare/"
AFISAJE = "https://www.ratbv.ro/afisaje"
SOURCE = "RAT Brașov (ratbv.ro), afișajele liniilor"
DIRS = ("dus", "intors")
FULL_EVERY = timedelta(days=7)

# Titlurile tabelelor de pe afișaje (fără diacritice, majuscule) → tipul de zi
DAY_TYPES = {"LUNI-VINERI": "lucru", "SAMBATA - DUMINICA": "weekend", "SAMBATA": "sambata", "DUMINICA": "duminica",
             "LUNI-DUMINICA": "zilnic", "ZILNIC": "zilnic"}

# RAT scrie fără diacritice; refacem cuvintele frecvente din numele stațiilor (restul rămân cum sunt)
WORDS = {"Postei": "Poștei", "Brasov": "Brașov", "Gara": "Gara", "Judetean": "Județean", "Informatica": "Informatică",
         "Romane": "Române", "Mica": "Mică", "Iniste": "Iniște", "Braniste": "Braniște", "Scoala": "Școala",
         "Scolii": "Școlii", "Biserica": "Biserica", "Bisericii": "Bisericii", "Piata": "Piața", "Statia": "Stația",
         "Strada": "Strada", "Fabrica": "Fabrica", "Sacele": "Săcele", "Ghimbav": "Ghimbav", "Cristian": "Cristian",
         "Rasnov": "Râșnov", "Codlea": "Codlea", "Harman": "Hărman", "Sanpetru": "Sânpetru", "Prejmer": "Prejmer",
         "Tarlungeni": "Tărlungeni", "Halchiu": "Hălchiu", "Bod": "Bod", "Feldioara": "Feldioara", "Vulcan": "Vulcan",
         "Darste": "Dârste", "Turnatoriei": "Turnătoriei", "Saturn": "Saturn", "Independentei": "Independenței",
         "Victoriei": "Victoriei", "Garii": "Gării", "Gemenii": "Gemenii", "Livada": "Livada", "Tractorul": "Tractorul",
         "Muncii": "Muncii", "Liceul": "Liceul", "Universitatii": "Universității", "Spitalul": "Spitalul",
         "Primaria": "Primăria", "Zizinului": "Zizinului", "Noua": "Nouă", "Lunca": "Lunca", "Carpatilor": "Carpaților",
         "Darstei": "Dârstei", "Carierei": "Carierei", "Aeroportul": "Aeroportul", "Cimitirul": "Cimitirul",
         "Marasesti": "Mărășești", "Stefan": "Ștefan", "Mihai": "Mihai", "Viteazu": "Viteazu", "Saguna": "Șaguna",
         "Dupa": "După", "Valea": "Valea", "Cetatii": "Cetății", "Timisu": "Timișu", "Timis": "Timiș", "Cartier": "Cartier",
         "Pietrele": "Pietrele", "Tampa": "Tâmpa", "Bartolomeu": "Bartolomeu", "Industriala": "Industrială",
         "Calea": "Calea", "Bucuresti": "București", "Fagaras": "Făgăraș", "Fagarasului": "Făgărașului",
         "Hipermarket": "Hipermarket", "Rulmentul": "Rulmentul", "Avantgarden": "Avantgarden", "Terminal": "Terminal",
         "Sanatoriu": "Sanatoriu", "Benzinaria": "Benzinăria", "Magurele": "Măgurele", "Tineretului": "Tineretului",
         "Coresi": "Coresi", "Triaj": "Triaj", "Barsei": "Bârsei", "Moraru": "Moraru", "Pastravarie": "Păstrăvărie"}


def _plain(s):
    """Fără diacritice și entități, majuscule: „SÂMBĂTĂ - DUMINICĂ” → „SAMBATA - DUMINICA”."""
    s = unicodedata.normalize("NFKD", html.unescape(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().upper()


def _text(raw):
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    # „S&#194MB&#195T&#195” – entități fără „;”
    return re.sub(r"&#(\d+)(?!\d|;)", r"&#\1;", text)


def nice(name):
    """Numele stației cu diacritice, unde le știm: „Livada Postei” → „Livada Poștei”."""
    name = re.sub(r"\s+", " ", html.unescape(name or "")).strip()
    return " ".join(WORDS.get(w, w) for w in name.split(" "))


def slug(name):
    s = unicodedata.normalize("NFKD", name.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def parse_index(raw):
    """Codurile liniilor, în ordinea din pagină, fără dubluri: ['1', '2', '2B', ...]."""
    codes = []
    for code in re.findall(r'afisaje/([A-Za-z0-9]+)-dus\.html', _text(raw)):
        if code not in codes:
            codes.append(code)
    return codes


def parse_frameset(raw):
    """Titlul („Linia 5 - directie Stad. Municipal - Roman”) → capetele; pagina primei stații."""
    text = _text(raw)
    title = re.search(r"<title>(.*?)</title>", text, re.S)
    title = re.sub(r"\s+", " ", html.unescape(title.group(1))).strip() if title else ""
    m = re.search(r"directie\s+(.+?)\s+-\s+(.+)$", title)
    frame = re.search(r'name="MainFrame"\s+src="([^"]+)"', text)
    return {"title": title, "from": nice(m.group(1)) if m else None, "to": nice(m.group(2)) if m else None,
            "first": frame.group(1) if frame else None}


def parse_stops(raw):
    """[(nume, pagina_relativă_sau_None)]: ultima stație (capătul) duce la direcția inversă, fără orar propriu."""
    out = []
    for href, name in re.findall(r'<a href="([^"]+)"[^>]*target="(?:MainFrame|_top)"[^>]*>\s*<b>(.*?)</b>', _text(raw), re.S):
        out.append((nice(re.sub(r"<[^>]+>", "", name)), href if href.startswith("line_") else None))
    return out


def parse_times(raw):
    """{valid_from, pdf, note, days: {lucru: [...], weekend: [...]}} din pagina unei stații."""
    text = _text(raw)
    valid = re.search(r"Valabil din\s*<b>\s*(\d{2})\.(\d{2})\.(\d{4})", text)
    pdf = re.search(r'href="\.\./([^"/]+-pdf/[^"]+\.pdf)"', text)
    note = re.search(r"Nota\s*:\s*([^<]+)", text)
    days = {}
    for part in re.split(r'<div id="web_class_title"[^>]*>', text)[1:]:
        title, _, body = part.partition("</div>")
        kind = DAY_TYPES.get(_plain(title))
        if not kind:
            continue
        times, hour = [], None
        for h, m in re.findall(r'<div id="web_class_hours"\s*>\s*(\d{1,2})\s*</div>|<div id="web_min"\s*>\s*(\d{1,2})\s*</div>',
                               body):
            if h:
                hour = int(h)
            elif hour is not None:
                times.append(f"{hour:02d}:{int(m):02d}")
        days[kind] = sorted(set(times))
    if not any(days.values()):
        raise ValueError("nu am găsit orele de plecare")
    return {"valid_from": f"{valid.group(3)}-{valid.group(2)}-{valid.group(1)}" if valid else None,
            "pdf": f"{AFISAJE}/{pdf.group(1)}" if pdf else None,
            "note": html.unescape(note.group(1)).strip() if note else None, "days": days}


def fetch_direction(client, code, d, old, now, full=False):
    """Citește o direcție. Fără schimbare de orar și cu date recente, se oprește după prima stație."""
    page = f"{AFISAJE}/{code}-{d}.html"
    fs = parse_frameset(client.get(page))
    if not fs["first"]:
        raise ValueError("pagina direcției nu are cadrul cu orarul")
    stops = parse_stops(client.get(f"{AFISAJE}/{code}-{d}/div_list_ro.html"))
    timed = [s for s in stops if s[1]]
    if not timed:
        raise ValueError("lista stațiilor e goală")
    first = parse_times(client.get(f"{AFISAJE}/{code}-{d}/{timed[0][1]}"))
    fetched = old.get("fetched_at")
    fresh = fetched and now - datetime.fromisoformat(fetched) < FULL_EVERY
    same = (old.get("valid_from") == first["valid_from"] and [s["name"] for s in old.get("stops") or []]
            == [n for n, _ in stops])
    if not full and fresh and same:
        return None   # nimic nou
    out_stops = []
    for i, (name, href) in enumerate(stops):
        stop = {"name": name, "slug": slug(name), "days": {}}
        if href:
            t = first if i == stops.index(timed[0]) else parse_times(client.get(f"{AFISAJE}/{code}-{d}/{href}"))
            stop["days"] = t["days"]
        out_stops.append(stop)
    return {"title": fs["title"], "from": fs["from"], "to": fs["to"], "source_url": page,
            "valid_from": first["valid_from"], "pdf": first["pdf"], "note": first["note"], "stops": out_stops,
            "fetched_at": now.isoformat(timespec="seconds"), "checked_at": now.isoformat(timespec="seconds")}


def data_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "ratbv" / "linii.json"


def load(data_dir=None):
    try:
        return json.loads(data_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def run(data_dir=None, dry_run=False, only=None, full=False, client=None, now=None):
    now = now or datetime.now(TZ).replace(tzinfo=None)
    client = client or IarnaClient(cache_dir=None, retries=2, backoff=10.0, timeout=40)
    state = load(data_dir)
    lines = state.setdefault("lines", {})
    codes = parse_index(client.get(INDEX_URL))
    if len(codes) < 10:
        raise ValueError(f"lista liniilor pare incompletă ({len(codes)})")
    state["order"] = codes
    report = {"lines": len(codes), "updated": [], "unchanged": 0, "errors": {}}
    for code in codes:
        if only and code not in only:
            continue
        line = lines.setdefault(code, {"code": code, "directions": {}})
        for d in DIRS:
            old = line["directions"].get(d) or {}
            try:
                fresh = fetch_direction(client, code, d, old, now, full=full)
            except (FetchError, ValueError, OSError) as e:
                if d == "intors" and "404" in str(e):
                    line["directions"].pop(d, None)   # linie circulară: o singură direcție
                    continue
                log.error("Linia %s %s: %s", code, d, e)
                report["errors"][f"{code}-{d}"] = str(e)[:200]
                if old:
                    old["error"] = f"{now:%Y-%m-%dT%H:%M}: {e}"[:300]
                continue
            if fresh is None:
                report["unchanged"] += 1
                old.pop("error", None)
                old["checked_at"] = now.isoformat(timespec="seconds")   # orarul e verificat, chiar dacă nu s-a schimbat
                continue
            line["directions"][d] = fresh
            report["updated"].append(f"{code}-{d}")
            if not dry_run:   # scriem după fiecare direcție: o rulare întreruptă nu pierde ce a citit
                state["updated"] = now.isoformat(timespec="seconds")
                _write(data_path(data_dir), state)
    for code in [c for c in lines if c not in codes]:   # linii desființate
        lines.pop(code)
    state["updated"] = now.isoformat(timespec="seconds")
    state["source"] = {"name": SOURCE, "url": INDEX_URL}
    if not dry_run:
        _write(data_path(data_dir), state)
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--full", action="store_true", help="recitește toate stațiile, chiar dacă orarul pare neschimbat")
    p.add_argument("--only", help="doar aceste linii, separate prin virgulă")
    p.add_argument("--data-dir")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if os.environ.get("RATBV", "on").strip().lower() in ("off", "0", "false", "nu"):
        log.info("Orarele RAT Brașov oprite (RATBV=off)")
        return 0
    report = run(a.data_dir, dry_run=a.dry_run, only=set(a.only.split(",")) if a.only else None, full=a.full)
    log.info("RAT Brașov: %d linii, %d direcții actualizate, %d neschimbate, %d erori",
             report["lines"], len(report["updated"]), report["unchanged"], len(report["errors"]))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
