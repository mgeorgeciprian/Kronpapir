"""Autobuzul 20 spre Poiana Brașov: orarul RAT Brașov de la cele două capete ale liniei.

Sursa: afișajele RAT Brașov (https://www.ratbv.ro/afisaje/20-dus.html și 20-intors.html), pagini HTML
statice cu orele de plecare din fiecare stație, separat „LUNI-VINERI” și „SÂMBĂTĂ - DUMINICĂ”, plus
data de la care e valabil orarul. robots.txt nu există pe ratbv.ro (404), deci nu restricționează nimic.
Luăm doar plecările din capete: Livada Poștei (spre Poiana) și Poiana Brașov (spre oraș).

Orarul se schimbă rar, așa că îl citim de câteva ori pe zi; pe pagină arătăm data „valabil din” a RAT
și ora la care l-am citit. Pagina RAT nu spune nimic despre sărbătorile legale: nu presupunem nimic.

Rulare: python -m sources.iarna.autobuz [--dry-run] [--data-dir DIR]  →  data/iarna/autobuz.json
"""
import argparse
import html
import json
import logging
import os
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.iarna.client import IarnaClient

log = logging.getLogger("iarna.autobuz")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent.parent
AFISAJE = "https://www.ratbv.ro/afisaje"
LINE = "20"
SOURCE = "RAT Brașov, afișajul liniei 20"
LINE_URL = f"{AFISAJE}/20-dus.html"
# direcția → pagina cu cadre (pentru link) și pagina cu orele din stația de capăt
DIRECTIONS = {
    "spre_poiana": {"from": "Livada Poștei", "to": "Poiana Brașov",
                    "page": f"{AFISAJE}/20-dus.html", "frame": f"{AFISAJE}/20-dus/line_20_1_cl2_ro.html"},
    "spre_oras": {"from": "Poiana Brașov", "to": "Livada Poștei",
                  "page": f"{AFISAJE}/20-intors.html", "frame": f"{AFISAJE}/20-intors/line_20_1_cl1_ro.html"},
}
STOPS_URL = f"{AFISAJE}/20-dus/div_list_ro.html"
# RAT scrie numele stațiilor fără diacritice; le refacem pe cele cunoscute, restul rămân cum sunt
STOP_NAMES = {"Livada Postei": "Livada Poștei", "Dupa Iniste": "După Iniște", "Braniste": "Braniște",
              "Poiana Mica": "Poiana Mică", "Poiana Brasov": "Poiana Brașov"}
DAY_TYPES = {"LUNI-VINERI": "lucru", "SAMBATA - DUMINICA": "weekend"}


def enabled():
    return os.environ.get("IARNA_AUTOBUZ", "on").strip().lower() not in ("off", "0", "false", "nu")


def _plain(s):
    """Fără diacritice și entități, majuscule: „SÂMBĂTĂ - DUMINICĂ” → „SAMBATA - DUMINICA”."""
    # RAT scrie „Ă” ca &#195; („Ã”, din Latin-1), deci scoatem orice semn diacritic, nu doar pe cele românești
    s = unicodedata.normalize("NFKD", html.unescape(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().upper()


def parse(raw):
    """{valid_from, pdf_url, note, days: {lucru: ["06:00", ...], weekend: [...]}} din pagina unei stații."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    # „S&#194MB&#195T&#195” – entități fără „;”, pe care html.unescape le recunoaște doar uneori
    text = re.sub(r"&#(\d+)(?!\d|;)", r"&#\1;", text)
    valid = re.search(r"Valabil din\s*<b>\s*(\d{2})\.(\d{2})\.(\d{4})", text)
    pdf = re.search(r'href="\.\./(20-pdf/[^"]+\.pdf)"', text)
    note = re.search(r"Nota\s*:\s*([^<]+)", text)
    days = {}
    parts = re.split(r'<div id="web_class_title"[^>]*>', text)[1:]
    for part in parts:
        title, _, body = part.partition("</div>")
        kind = DAY_TYPES.get(_plain(title))
        if not kind:
            continue
        times, hour = [], None
        # ora, apoi minutele ei, în ordinea din pagină („Ora” din antet nu e număr, deci nu se potrivește)
        for h, m in re.findall(r'<div id="web_class_hours"\s*>\s*(\d{1,2})\s*</div>|<div id="web_min"\s*>\s*(\d{1,2})\s*</div>',
                               body):
            if h:
                hour = int(h)
            elif hour is not None:
                times.append(f"{hour:02d}:{int(m):02d}")
        days[kind] = sorted(set(times))
    if not days.get("lucru") and not days.get("weekend"):
        raise ValueError("nu am găsit orele de plecare în pagina RAT")
    return {
        "valid_from": f"{valid.group(3)}-{valid.group(2)}-{valid.group(1)}" if valid else None,
        "pdf_url": f"{AFISAJE}/{pdf.group(1)}" if pdf else None,
        "note": html.unescape(note.group(1)).strip() if note else None,
        "days": days,
    }


def parse_stops(raw):
    """Stațiile liniei, în ordine, din lista RAT (direcția Livada Poștei → Poiana Brașov).
    Capătul de linie nu are orar propriu: linkul lui duce la cursa inversă (../20-intors.html)."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    names = [html.unescape(re.sub(r"\s+", " ", n)).strip()
             for n in re.findall(r'<a href="(?:line_20_\d+_cl\d_ro\.html|\.\./20-intors\.html)"[^>]*>\s*<b>(.*?)</b>', text, re.S)]
    return [STOP_NAMES.get(n, n) for n in names if n]


def data_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "iarna" / "autobuz.json"


def load(data_dir=None):
    try:
        return json.loads(data_path(data_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def run(data_dir=None, dry_run=False, now=None, client=None):
    """Citește cele două capete. Dacă una eșuează, păstrăm orarul vechi și marcăm eroarea (fără fetched_at nou)."""
    now = now or datetime.now(TZ)
    stamp = now.isoformat(timespec="seconds")
    client = client or IarnaClient(cache_dir=None, retries=2, backoff=10.0, timeout=40)
    state = load(data_dir)
    src = state.setdefault("source", {})
    src.update(name=SOURCE, url=LINE_URL, last_attempt=stamp)
    try:
        directions = {}
        for key, d in DIRECTIONS.items():
            parsed = parse(client.get(d["frame"]))
            directions[key] = {"from": d["from"], "to": d["to"], "source_url": d["page"], **parsed}
        try:
            stops = parse_stops(client.get(STOPS_URL))
        except Exception as e:  # lista stațiilor e un bonus: fără ea păstrăm ce aveam
            log.warning("Lista stațiilor liniei 20: %s", e)
            stops = state.get("stops") or []
        if stops:
            state["stops"] = stops
    except Exception as e:
        log.error("Orarul liniei 20 a eșuat: %s", e)
        src.update(ok=False, error=str(e)[:300], failed_at=stamp)
        if not dry_run:
            _write(data_path(data_dir), state)
        return {"error": str(e)}
    state.update(line=LINE, directions=directions, updated=stamp)
    src.update(ok=True, error=None, fetched_at=stamp)
    if not dry_run:
        _write(data_path(data_dir), state)
    report = {k: {t: len(v) for t, v in d["days"].items()} for k, d in directions.items()}
    log.info("Linia 20: %s", json.dumps(report, ensure_ascii=False))
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--data-dir")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not enabled():
        log.info("Orarul liniei 20 oprit (IARNA_AUTOBUZ=off)")
        return 0
    report = run(a.data_dir, dry_run=a.dry_run)
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
