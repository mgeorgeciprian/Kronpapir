"""Avarii în județul Brașov: apă, curent și gaz oprite (programat sau accidental).

Surse (KronPapirBot, robots.txt respectat, o cerere la 2 secunde, cache scurt):
- apa:    Compania Apa Brașov, pagina „Intervenții și opriri apă” + API-ul WordPress (sources/avarii/apa.py);
- curent: Distribuție Energie Electrică România, Transilvania Sud, API-ul hărții de întreruperi
          (sources/avarii/curent.py);
- gaz:    Distrigaz Sud Rețele, comunicatele „sistare gaze naturale în jud Brașov” (tabelele lor au
          reCAPTCHA și nu le folosim; sources/avarii/gaz.py).
Rezultatul: data/avarii/store.json (întreruperile active și viitoare). O întrerupere trece în
data/avarii/arhiva.json când s-a terminat (ora de final a trecut sau sursa o dă „Rezolvat”), când
sursa nu o mai publică sau, fără oră de final, după 48 de ore (gaz) ori 7 zile (celelalte).
Nu inventăm nimic: câmpurile pe care sursa nu le dă rămân null.

Rulare: python -m sources.avarii [--only apa,curent,gaz] [--dry-run] [--max-seconds 240]
"""
import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import FetchError, PoliteClient

from . import apa, curent, gaz
from .common import BASE_DIR, Places

log = logging.getLogger("sources.avarii")

TZ = ZoneInfo("Europe/Bucharest")
SOURCES = ("apa", "curent", "gaz")
SOURCE_INFO = {
    "apa": {"key": apa.SOURCE, "name": apa.SOURCE_NAME, "url": apa.PAGE_URL},
    "curent": {"key": curent.SOURCE, "name": curent.SOURCE_NAME, "url": curent.PAGE_URL},
    "gaz": {"key": gaz.SOURCE, "name": gaz.SOURCE_NAME, "url": gaz.PAGE_URL},
}
NO_END_HOURS = {"gaz": 48}          # fără oră de reluare: cât rămâne pe pagină
NO_END_MAX_DAYS = 7                 # plasă de siguranță pentru celelalte surse
ARCHIVE_KEEP_DAYS = 400
GAZ_READ_KEEP = 300


def store_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "avarii" / "store.json"


def archive_path(data_dir=None):
    return store_path(data_dir).with_name("arhiva.json")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _end_key(value):
    """Ora de final comparabilă ca text: o zi fără oră ține până la 23:59."""
    value = str(value or "")
    return value if "T" in value else (f"{value}T23:59" if value else "")


def ended(item, now):
    """Motivul pentru care întreruperea nu mai e activă, sau None dacă e încă activă/viitoare."""
    now_s = now.strftime("%Y-%m-%dT%H:%M")
    if (item.get("status") or "").lower().startswith("rezolvat"):
        return "rezolvată, potrivit sursei"
    if item.get("end"):
        return "încheiată" if _end_key(item["end"]) < now_s else None
    start = item.get("start") or item.get("reported") or item.get("published") or item.get("first_seen")
    if not start:
        return None
    if "T" not in str(start):
        return "încheiată" if _end_key(start) < now_s else None
    try:
        began = datetime.fromisoformat(str(start)[:16]).replace(tzinfo=TZ)
    except ValueError:
        return None
    hours = NO_END_HOURS.get(item.get("tip"))
    if hours and now - began > timedelta(hours=hours):
        return f"fără oră de reluare anunțată, scoasă după {hours} de ore"
    if now - began > timedelta(days=NO_END_MAX_DAYS):
        return f"fără oră de final, mai veche de {NO_END_MAX_DAYS} zile"
    return None


def _archive(store, archive, key, reason, now_s):
    archive.setdefault("items", {})[key] = dict(store["items"].pop(key), archived_at=now_s, archive_reason=reason)


def merge(store, archive, fresh, source, now, drop_missing=True):
    """Pune în store întreruperile găsite acum la `source` (cheia din SOURCE_INFO).

    O întrerupere cunoscută se actualizează (sursele schimbă starea și orele), dar își păstrează
    first_seen. Cele care s-au terminat sau (cu drop_missing) nu mai apar la sursă trec în arhivă.
    Întoarce numărul de întreruperi noi.
    """
    now_s = now.strftime("%Y-%m-%dT%H:%M")
    items = store.setdefault("items", {})
    archived = archive.setdefault("items", {})
    fresh_ids, new = set(), 0
    for it in fresh:
        fresh_ids.add(it["id"])
        old = items.get(it["id"]) or archived.get(it["id"])
        if it["id"] in archived:
            if ended(it, now):
                continue
            archived.pop(it["id"])  # a reapărut la sursă și nu s-a terminat: din nou activă
        rec = dict(it, first_seen=(old or {}).get("first_seen") or now_s, last_seen=now_s)
        new += 0 if old else 1
        items[it["id"]] = rec
    for key in list(items):
        it = items[key]
        if it.get("source") != source:
            continue
        reason = ended(it, now)
        if not reason and drop_missing and key not in fresh_ids:
            reason = "nu mai apare în sursa oficială"
        if reason:
            _archive(store, archive, key, reason, now_s)
    return new


def expire_all(store, archive, now):
    """Mută în arhivă tot ce s-a terminat, inclusiv de la sursele care n-au răspuns acum."""
    now_s = now.strftime("%Y-%m-%dT%H:%M")
    for key in list(store.get("items", {})):
        reason = ended(store["items"][key], now)
        if reason:
            _archive(store, archive, key, reason, now_s)
    cutoff = (now - timedelta(days=ARCHIVE_KEEP_DAYS)).strftime("%Y-%m-%d")
    for key in [k for k, v in archive.get("items", {}).items() if str(v.get("archived_at") or "") < cutoff]:
        archive["items"].pop(key)


class DeadlineClient(PoliteClient):
    """PoliteClient care refuză cereri noi după termenul jobului (ca să încapă în timeout-ul din cron)."""

    def __init__(self, deadline, **kw):
        super().__init__(**kw)
        self.deadline = deadline

    def _wait_turn(self):
        if time.monotonic() > self.deadline:
            raise FetchError("timpul alocat rulării s-a terminat")
        super()._wait_turn()


def make_client(data_dir, deadline):
    cache = Path(data_dir or BASE_DIR / "data") / "cache" / "avarii"
    return DeadlineClient(deadline, cache_dir=cache, cache_ttl=600, timeout=20, retries=2, backoff=3.0)


def run(data_dir=None, only=SOURCES, dry_run=False, now=None, client=None, max_seconds=240, places=None):
    now = now or datetime.now(TZ)
    deadline = time.monotonic() + max_seconds
    client = client or make_client(data_dir, deadline)
    places = places or Places()
    spath, apath = store_path(data_dir), archive_path(data_dir)
    store = load_json(spath, {"items": {}})
    archive = load_json(apath, {"items": {}})
    store.setdefault("items", {})
    store.setdefault("sources", {})
    report = {}
    for name in SOURCES:
        if name not in only:
            continue
        info = SOURCE_INFO[name]
        status = {"name": info["name"], "url": info["url"], "checked": now.isoformat(timespec="seconds")}
        try:
            if time.monotonic() > deadline:
                raise FetchError("timpul alocat rulării s-a terminat")
            if name == "apa":
                fresh = apa.fetch(client)
                for it in fresh:
                    it["uat"] = places.resolve(it["localitate"]) if it.get("localitate") else None
                drop = True
            elif name == "curent":
                fresh = curent.fetch(client, places)
                drop = True
            else:
                read = store.setdefault("gaz_read", [])
                fresh, done = gaz.fetch(client, places, now, known=set(read))
                read.extend(i for i in done if i not in read)
                store["gaz_read"] = read[-GAZ_READ_KEEP:]
                drop = False
        except Exception as e:  # o sursă căzută nu le oprește pe celelalte
            log.error("%s a eșuat: %s", name, e)
            prev = store["sources"].get(info["key"]) or {}
            store["sources"][info["key"]] = dict(status, ok=False, error=str(e)[:300],
                                                 last_ok=prev.get("last_ok"))
            report[name] = {"error": str(e)}
            continue
        new = 0 if dry_run else merge(store, archive, fresh, info["key"], now, drop_missing=drop)
        store["sources"][info["key"]] = dict(status, ok=True, error=None, found=len(fresh),
                                             last_ok=status["checked"])
        report[name] = {"found": len(fresh), "new": new}
        log.info("%s: %d găsite, %d noi", name, len(fresh), new)
        if not dry_run:
            store["updated"] = now.isoformat(timespec="seconds")
            write_json(spath, store)  # după fiecare sursă: un timeout nu pierde ce s-a adunat
            write_json(apath, archive)
    if not dry_run:
        expire_all(store, archive, now)
        store["updated"] = now.isoformat(timespec="seconds")
        store["last_report"] = report
        archive["updated"] = store["updated"]
        write_json(spath, store)
        write_json(apath, archive)
        log.info("active: %d, arhivate: %d, cereri HTTP: %d", len(store["items"]), len(archive["items"]),
                 getattr(client, "requests_made", 0))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Avarii apă, curent și gaz în județul Brașov")
    parser.add_argument("--only", default=",".join(SOURCES))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--max-seconds", type=int, default=240,
                        help="după atâtea secunde nu mai pornește cereri noi (cron-ul are timeout 300)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    report = run(data_dir=args.data_dir, only=tuple(args.only.split(",")), dry_run=args.dry_run,
                 max_seconds=args.max_seconds)
    return 0 if report and any("error" not in r for r in report.values()) else 1
