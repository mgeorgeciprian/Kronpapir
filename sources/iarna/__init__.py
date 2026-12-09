"""Iarna în Brașov: starea instalațiilor de schi, avertizările ANM și drumurile cu probleme din județ.

Surse (KronPapirBot, robots.txt respectat, o cerere la 2 secunde, cache 15 minute):
- ANM (meteoromania.ro): avertizările generale și nowcasting pentru județul Brașov, informările
  naționale și stratul de zăpadă la stațiile Brașov-Ghimbav, Predeal, Făgăraș și Vârful Omu
  (`sources/iarna/anm.py`);
- Poliția Română, Centrul INFOTRAFIC: anunțurile despre drumurile din județul Brașov
  (`sources/iarna/infotrafic.py`);
- Ana Teleferic (discoverpoiana.ro): starea instalațiilor de transport pe cablu din Poiana Brașov
  (`sources/iarna/poiana.py`).

Rezultatul: data/iarna/status.json (ce e valabil acum, fiecare element cu sursa, linkul exact și
`fetched_at`) și data/iarna/arhiva.json (avertizările expirate și anunțurile de trafic mai vechi de
72 de ore, cu motivul și ziua arhivării). O sursă căzută nu le șterge pe celelalte și nici datele ei
vechi: pagina le arată ca „neactualizate” după pragurile din `web/iarna.py`.

Sursa ANM e oprită implicit; o pornește variabila de mediu IARNA_ANM=on (vezi `anm_enabled`).

Rulare: python -m sources.iarna [--only anm,trafic,poiana] [--dry-run] [--data-dir DIR]
"""
import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.iarna import anm, infotrafic, poiana
from sources.iarna.client import IarnaClient

log = logging.getLogger("sources.iarna")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent.parent
ROADS_KEEP = timedelta(hours=72)    # anunțurile de trafic rămân în status.json 72 de ore
ALL_SOURCES = ("anm", "trafic", "poiana")


def anm_enabled():
    """IARNA_ANM=on pornește sursa ANM; implicit e oprită (decizia lui George, 09.12.2026:
    până la acordul scris al ANM nu cerem și nu afișăm nimic de pe meteoromania.ro)."""
    return os.environ.get("IARNA_ANM", "off").strip().lower() in ("on", "1", "true", "da")

SOURCE_INFO = {
    "anm": {"name": anm.SOURCE, "url": anm.WARNINGS_PAGE},
    "anm_nowcasting": {"name": anm.SOURCE, "url": anm.NOWCASTING_PAGE},
    "anm_statii": {"name": anm.SOURCE, "url": anm.STATIONS_PAGE},
    "trafic": {"name": infotrafic.SOURCE, "url": infotrafic.LIST_URL},
    "poiana": {"name": poiana.SOURCE, "url": poiana.URL},
}


def data_root(data_dir=None):
    return Path(data_dir or BASE_DIR / "data")


def status_path(data_dir=None):
    return data_root(data_dir) / "iarna" / "status.json"


def archive_path(data_dir=None):
    return data_root(data_dir) / "iarna" / "arhiva.json"


def _load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def load_status(data_dir=None):
    return _load(status_path(data_dir), {"warnings": [], "roads": [], "lifts": [], "snow": [], "sources": {}})


def load_archive(data_dir=None):
    return _load(archive_path(data_dir), {"warnings": {}, "roads": {}})


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _naive(iso):
    """Ora locală fără fus (ANM și Poliția dau ora României fără fus)."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return dt.astimezone(TZ).replace(tzinfo=None) if dt.tzinfo else dt


def is_expired(warning, now):
    end = _naive(warning.get("expires"))
    return bool(end and end <= _naive(now.isoformat()))


def merge_warnings(status, archive, fresh, feed_urls, now):
    """Înlocuiește avertizările venite din `feed_urls` cu cele proaspete.

    Cele care nu mai sunt în flux sau au expirat trec în arhivă. Avertizările din fluxurile care nu
    au răspuns rămân cum erau. Întoarce numărul de avertizări noi.
    """
    today = now.date().isoformat()
    old = {w["id"]: w for w in status.get("warnings", [])}
    archived = archive.setdefault("warnings", {})
    kept = [w for w in status.get("warnings", []) if w.get("source_url") not in feed_urls]
    fresh_ids = set()
    new = 0
    for w in fresh:
        fresh_ids.add(w["id"])
        prev = old.get(w["id"])
        w = dict(w, first_seen=(prev or {}).get("first_seen") or now.isoformat(timespec="seconds"))
        new += 0 if prev else 1
        if is_expired(w, now):
            archived[w["id"]] = dict(w, archived_at=today, archive_reason="expirată")
            continue
        kept.append(w)
    for wid, w in old.items():
        if w.get("source_url") in feed_urls and wid not in fresh_ids:
            reason = "expirată" if is_expired(w, now) else "retrasă din fluxul ANM"
            archived[wid] = dict(w, archived_at=today, archive_reason=reason)
    for w in list(kept):  # avertizările vechi din fluxurile căzute expiră și ele
        if is_expired(w, now):
            kept.remove(w)
            archived[w["id"]] = dict(w, archived_at=today, archive_reason="expirată")
    kept.sort(key=lambda w: (-anm.COLOR_RANK.get(w.get("code") or "", 0), w.get("expires") or ""))
    status["warnings"] = kept
    return new


def merge_roads(status, archive, fresh, now, fetched=True):
    """Anunțurile de trafic din județ: se actualizează (starea se poate schimba) și se arhivează la 72 de ore."""
    today = now.date().isoformat()
    local_now = _naive(now.isoformat())
    archived = archive.setdefault("roads", {})
    current = {r["id"]: r for r in status.get("roads", [])}
    new = 0
    if fetched:
        for r in fresh:
            if not r.get("brasov") or r["id"] in archived:
                continue
            prev = current.get(r["id"])
            new += 0 if prev else 1
            current[r["id"]] = dict(r, first_seen=(prev or {}).get("first_seen") or now.isoformat(timespec="seconds"))
    for rid, r in list(current.items()):
        published = _naive(r.get("published"))
        if published and local_now - published > ROADS_KEEP:
            archived[rid] = dict(current.pop(rid), archived_at=today, archive_reason="mai vechi de 72 de ore")
    status["roads"] = sorted(current.values(), key=lambda r: r.get("published") or "", reverse=True)
    return new


def _record(status, key, ok, now, error=None, count=None):
    src = status.setdefault("sources", {}).setdefault(key, dict(SOURCE_INFO[key]))
    src.update(SOURCE_INFO[key])
    src["last_attempt"] = now.isoformat(timespec="seconds")
    if ok:
        src["fetched_at"] = now.isoformat(timespec="seconds")
        src["error"] = None
        src["count"] = count
    else:
        src["error"] = str(error)[:300]


def run(data_dir=None, only=ALL_SOURCES, dry_run=False, now=None, client=None):
    now = now or datetime.now(TZ)
    stamp = now.isoformat(timespec="seconds")
    client = client or IarnaClient(cache_dir=data_root(data_dir) / "cache" / "iarna", cache_ttl=900)
    status = load_status(data_dir)
    archive = load_archive(data_dir)
    report = {}

    def attempt(key, fn):
        try:
            result = fn()
        except Exception as e:  # o sursă căzută nu le oprește pe celelalte
            log.error("%s a eșuat: %s", key, e)
            _record(status, key, False, now, error=e)
            report[key] = {"error": str(e)}
            return None
        return result

    if "anm" in only and not anm_enabled():
        log.info("ANM oprit (IARNA_ANM=off): nu cerem avertizări, nowcasting sau stații")
        report["anm"] = {"skipped": "IARNA_ANM=off"}
    elif "anm" in only:
        fresh, feeds = [], set()
        general = attempt("anm", lambda: anm.parse_warnings(client.get(anm.WARNINGS_URL, accept="application/xml"), stamp))
        if general is not None:
            fresh += general
            feeds.add(anm.WARNINGS_URL)
            _record(status, "anm", True, now, count=len(general))
            report["anm"] = {"found": len(general)}
        nowc = attempt("anm_nowcasting", lambda: anm.parse_nowcasting(
            client.get(anm.NOWCASTING_URL, accept="application/xml"), stamp))
        if nowc is not None:
            fresh += nowc
            feeds.add(anm.NOWCASTING_URL)
            _record(status, "anm_nowcasting", True, now, count=len(nowc))
            report["anm_nowcasting"] = {"found": len(nowc)}
        report.setdefault("anm", {})["new"] = merge_warnings(status, archive, fresh, feeds, now)
        snow = attempt("anm_statii", lambda: anm.parse_stations(
            client.get(anm.STATIONS_URL, accept="application/json"), stamp))
        if snow is not None:
            status["snow"] = snow
            _record(status, "anm_statii", True, now, count=len(snow))
            report["anm_statii"] = {"found": len(snow)}

    if "trafic" in only:
        roads = attempt("trafic", lambda: infotrafic.fetch(client, stamp, now.date()))
        new = merge_roads(status, archive, roads or [], now, fetched=roads is not None)
        if roads is not None:
            local = [r for r in roads if r["brasov"]]
            _record(status, "trafic", True, now, count=len(local))
            report["trafic"] = {"found": len(roads), "brasov": len(local), "new": new}

    if "poiana" in only:
        lifts = attempt("poiana", lambda: poiana.fetch(client, stamp))
        if lifts is not None:
            if not lifts:  # pagina s-a schimbat: nu înlocuim datele bune cu o listă goală
                _record(status, "poiana", False, now, error="nicio instalație găsită în pagină")
                report["poiana"] = {"error": "nicio instalație găsită"}
            else:
                status["lifts"] = lifts
                _record(status, "poiana", True, now, count=len(lifts))
                report["poiana"] = {"found": len(lifts), "open": sum(l["status"] == "deschis" for l in lifts)}

    status["updated"] = stamp
    status["requests"] = client.requests_made
    if not dry_run:
        write_json(status_path(data_dir), status)
        archive["updated"] = stamp
        write_json(archive_path(data_dir), archive)
    log.info("raport: %s", json.dumps(report, ensure_ascii=False))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Iarna în Brașov: pârtii, avertizări ANM, drumuri")
    parser.add_argument("--only", default=",".join(ALL_SOURCES))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    report = run(data_dir=args.data_dir, only=tuple(args.only.split(",")), dry_run=args.dry_run)
    return 0 if any("error" not in r for r in report.values()) else 1
