"""Avertizările meteo ANM pentru județul Brașov, preluate prin MeteoAlarm (EUMETNET).

Sursa: fluxul Atom/CAP al României, https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-romania
(robots.txt fără restricții). Fluxul conține doar avertizările active: cele anulate de ANM dispar din el.
Pentru fiecare avertizare care privește Brașovul (NUTS3 RO122) citim o singură dată mesajul CAP complet,
de unde luăm textul în română, exact cum l-a scris ANM.

Termenii MeteoAlarm (https://meteoalarm.org/en/live/page/terms-and-conditions, actualizați la 15.03.2024,
citiți pe 09.12.2026) permit redistribuirea „under terms equivalent to CC BY 4.0”, cu condițiile:
- dacă modificăm informația, o publicăm împreună cu originalul nemodificat: afișăm textul ANM întreg,
  lângă rezumatul nostru (cod, tip, fenomene, rafală);
- pentru o singură țară afișăm numele serviciului național: Administrația Națională de Meteorologie;
- includem ora emiterii (`sent` din CAP);
- link la www.meteoalarm.org;
- întârziere față de meteoalarm.org de cel mult 5 minute în medie și niciodată peste 10 minute: cronul
  rulează la 3 minute, fără cache, iar pagina nu mai arată avertizările dacă ultima citire reușită e mai
  veche de `web/iarna.py: STALE["meteoalarm"]`;
- disclaimerul despre întârzieri (`DISCLAIMER_EN`), publicat pe pagină.

Rezultatul: data/iarna/meteoalarm.json, scris doar de acest job (nu atinge status.json al celorlalte
surse, ca să nu se calce rulările între ele).

Rulare: python -m sources.iarna.meteoalarm [--dry-run] [--data-dir DIR]
"""
import argparse
import hashlib
import json
import logging
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.iarna import anm
from sources.iarna.client import IarnaClient

log = logging.getLogger("sources.iarna.meteoalarm")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent.parent
FEED_URL = "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-romania"
METEOALARM_URL = "https://meteoalarm.org/en/live/"
REGION_URL = "https://meteoalarm.org/en/live/region/RO"
NUTS3 = "RO122"                       # județul Brașov
PARTICIPANT = "Administrația Națională de Meteorologie"
SOURCE = f"{PARTICIPANT} (ANM), prin MeteoAlarm"
ENDED_KEEP = timedelta(days=7)

DISCLAIMER_EN = ("Time delays between this website and the www.meteoalarm.org website are possible. "
                 "For the most up-to-date awareness information as published by the participating National "
                 "Meteorological and Hydrological Services, please refer to www.meteoalarm.org.")
DISCLAIMER_RO = ("Între acest site și www.meteoalarm.org pot exista întârzieri. Pentru cele mai noi avertizări, "
                 "așa cum le publică serviciile meteorologice naționale, consultă www.meteoalarm.org.")

ATOM = "{http://www.w3.org/2005/Atom}"
CAP_ATOM = "{urn:oasis:names:tc:emergency:cap:1.2}"   # prefixul cap: din flux
CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"

LEVELS = {2: "galben", 3: "portocaliu", 4: "roșu"}  # 1 = verde, fără avertizare
TYPES = {
    1: "Vânt", 2: "Ninsoare și polei", 3: "Furtuni", 4: "Ceață", 5: "Temperaturi ridicate",
    6: "Temperaturi scăzute", 7: "Fenomene costiere", 8: "Incendii de pădure", 9: "Avalanșe",
    10: "Ploi", 12: "Inundații", 13: "Ploi și inundații",
}


def enabled():
    """IARNA_METEOALARM=off oprește sursa; implicit e pornită (decizia lui George, 09.12.2026)."""
    return os.environ.get("IARNA_METEOALARM", "on").strip().lower() not in ("off", "0", "false", "nu")


def _awareness(event):
    """„awareness_type=1, awareness_level=2” → (1, 2)."""
    vals = {}
    for part in (event or "").split(","):
        k, _, v = part.strip().partition("=")
        try:
            vals[k.strip()] = int(v.strip().split(";")[0])
        except ValueError:
            pass
    return vals.get("awareness_type"), vals.get("awareness_level")


def _text(el, path, ns=CAP):
    found = el.find(path.replace("cap:", ns)) if el is not None else None
    return (found.text or "").strip() if found is not None and found.text else ""


def parse_feed(raw, nuts3=NUTS3):
    """Intrările din flux pentru județ: [{cap_url, identifier, type, level, sent, onset, expires, link}]."""
    root = ET.fromstring(raw)
    out, seen = [], set()
    for entry in root.iter(ATOM + "entry"):
        codes = [(c.text or "").strip() for g in entry.iter(CAP_ATOM + "geocode") for c in g
                 if c.tag.rsplit("}", 1)[-1] == "value"]
        if nuts3 not in codes:
            continue
        ident = _text(entry, "cap:identifier", CAP_ATOM)
        if not ident or ident in seen:
            continue
        msg_type = _text(entry, "cap:message_type", CAP_ATOM)
        if msg_type.lower() == "cancel":
            continue
        typ, level = _awareness(_text(entry, "cap:event", CAP_ATOM))
        if level not in LEVELS:
            continue
        cap_url = next((l.get("href") for l in entry.iter(ATOM + "link")
                        if l.get("type") == "application/cap+xml"), None)
        area_link = next((l.get("href") for l in entry.iter(ATOM + "link")
                          if l.get("title") and l.get("rel") in (None, "alternate")), None)
        seen.add(ident)
        out.append({
            "identifier": ident, "cap_url": cap_url, "type": typ, "level": level,
            "sent": _text(entry, "cap:sent", CAP_ATOM), "onset": _text(entry, "cap:onset", CAP_ATOM),
            "expires": _text(entry, "cap:expires", CAP_ATOM), "link": area_link or REGION_URL,
        })
    return out


def parse_cap(raw):
    """Textul românesc al avertizării: {headline, description, instruction, sender, sent, onset, expires}."""
    root = ET.fromstring(raw)
    infos = root.findall(CAP + "info")
    info = next((i for i in infos if _text(i, "cap:language").lower().startswith("ro")), infos[0] if infos else None)
    if info is None:
        raise ValueError("mesaj CAP fără <info>")
    return {
        "sent": _text(root, "cap:sent"),
        "sender": _text(info, "cap:senderName") or PARTICIPANT,
        "headline": _text(info, "cap:headline"),
        "description": _text(info, "cap:description"),
        "instruction": _text(info, "cap:instruction"),
        "onset": _text(info, "cap:onset"),
        "expires": _text(info, "cap:expires"),
        "language": _text(info, "cap:language"),
    }


def _local_iso(value):
    """Ora României, fără fus, ca restul datelor de iarnă."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt.astimezone(TZ) if dt.tzinfo else dt).replace(tzinfo=None).isoformat(timespec="minutes")


def build(entry, cap, fetched_at):
    """Avertizarea așa cum o afișăm: rezumatul nostru + textul ANM nemodificat + ora emiterii."""
    text = cap.get("description") or cap.get("headline") or ""
    return {
        "id": hashlib.sha1(entry["identifier"].encode()).hexdigest()[:12],
        "identifier": entry["identifier"],
        "kind": "avertizare",
        "code": LEVELS[entry["level"]],
        "type_name": TYPES.get(entry["type"], "Avertizare meteo"),
        "sender": cap.get("sender") or PARTICIPANT,
        "issued": _local_iso(cap.get("sent") or entry["sent"]),
        "start": _local_iso(cap.get("onset") or entry["onset"]),
        "expires": _local_iso(cap.get("expires") or entry["expires"]),
        "headline": cap.get("headline") or None,
        "original_text": text,
        "instruction": cap.get("instruction") or None,
        "phenomena": anm.phenomena_in(text) or None,
        "max_gust_kmh": anm.max_gust(text),
        "link": entry["link"],
        "cap_url": entry["cap_url"],
        "source": SOURCE,
        "fetched_at": fetched_at,
    }


def data_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "iarna" / "meteoalarm.json"


def load(data_dir=None):
    try:
        return json.loads(data_path(data_dir).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def merge(state, fresh, now):
    """Înlocuiește avertizările active; cele dispărute din flux trec la „încheiate” (7 zile)."""
    stamp = now.isoformat(timespec="seconds")
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    old = {w["id"]: w for w in state.get("warnings", [])}
    ended = state.setdefault("ended", {})
    seen_before = set(old) | set(ended)
    active = []
    for w in fresh:
        prev = old.get(w["id"])
        w["first_seen"] = (prev or {}).get("first_seen") or stamp
        end = datetime.fromisoformat(w["expires"]) if w.get("expires") else None
        if end and end <= local_now:
            ended[w["id"]] = dict(w, archived_at=now.date().isoformat(), archive_reason="expirată")
        else:
            active.append(w)
    ids = {w["id"] for w in fresh}
    for wid, w in old.items():
        if wid not in ids:
            end = datetime.fromisoformat(w["expires"]) if w.get("expires") else None
            reason = "expirată" if end and end <= local_now else "retrasă de ANM"
            ended[wid] = dict(w, archived_at=now.date().isoformat(), archive_reason=reason)
    cutoff = (now.date() - ENDED_KEEP).isoformat()
    state["ended"] = {k: v for k, v in ended.items() if (v.get("archived_at") or "") >= cutoff}
    active.sort(key=lambda w: (-anm.COLOR_RANK.get(w["code"], 0), w.get("start") or ""))
    state["warnings"] = active
    return len([w for w in fresh if w["id"] not in seen_before])


def run(data_dir=None, dry_run=False, now=None, client=None):
    """O citire a fluxului. Fără cache pe disc: termenii cer date la zi (sub 10 minute)."""
    now = now or datetime.now(TZ)
    stamp = now.isoformat(timespec="seconds")
    client = client or IarnaClient(cache_dir=None, retries=2, backoff=10.0, timeout=40)
    state = load(data_dir)
    src = state.setdefault("source", {"name": SOURCE, "url": METEOALARM_URL})
    src.update(name=SOURCE, url=METEOALARM_URL)
    try:
        entries = parse_feed(client.get(FEED_URL))
        known = {w["identifier"]: w for w in list((state.get("ended") or {}).values()) + state.get("warnings", [])}
        fresh = []
        for e in entries:
            prev = known.get(e["identifier"])
            if prev and prev.get("original_text") is not None:
                prev = {k: v for k, v in prev.items() if k not in ("archived_at", "archive_reason")}
                fresh.append(dict(prev, fetched_at=stamp))  # mesajul CAP nu se schimbă după emitere
                continue
            cap = parse_cap(client.get(e["cap_url"])) if e["cap_url"] else {}
            fresh.append(build(e, cap, stamp))
        new = merge(state, fresh, now)
    except Exception as e:
        log.error("MeteoAlarm a eșuat: %s", e)
        src.update(ok=False, error=str(e)[:300], failed_at=stamp)
        if not dry_run:
            _write(data_path(data_dir), state)
        return {"error": str(e)}
    src.update(ok=True, error=None, fetched_at=stamp, count=len(state["warnings"]))
    state["updated"] = stamp
    if not dry_run:
        _write(data_path(data_dir), state)
    report = {"active": len(state["warnings"]), "new": new, "requests": client.requests_made}
    log.info("MeteoAlarm: %s", json.dumps(report, ensure_ascii=False))
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--data-dir")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not enabled():
        log.info("MeteoAlarm oprit (IARNA_METEOALARM=off)")
        return 0
    report = run(a.data_dir, dry_run=a.dry_run)
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
