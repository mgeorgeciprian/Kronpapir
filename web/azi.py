"""Banda „Azi în Brașov” din capul primei pagini: câteva date utile ale zilei, fiecare cu link spre pagina ei.

Fiecare casetă vine din datele pe care site-ul le are deja (vremea, avertizările ANM, avariile, autobuzul 20,
agenda, locurile de muncă) și apare doar dacă datele sunt proaspete; o sursă stricată scoate doar caseta ei.
Nu aruncă niciodată: prima pagină nu cade din cauza benzii.
"""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("web.azi")
TZ = ZoneInfo("Europe/Bucharest")


def _ro(n, one, many):
    """1 eveniment, 2 evenimente, 20 de evenimente."""
    if n == 1:
        return f"1 {one}"
    return f"{n} {'de ' if n % 100 >= 20 or n % 100 == 0 else ''}{many}"


def weather_tiles(meteo):
    tiles = []
    if not meteo:
        return tiles
    if meteo.get("warning"):
        w = meteo["warning"]
        tiles.append({"key": "cod", "icon": "⚠️", "label": "Avertizare ANM", "value": f"Cod {w['code']}",
                      "sub": "textul oficial pentru județ", "href": w["path"], "tone": f"c-{w['code']}"})
    n = meteo.get("now")
    if n:
        sub = n.get("desc") or ""
        if meteo.get("days"):
            d = meteo["days"][0]
            sub = f"{sub} · mâine {d['max']}°/{d['min']}°" if sub else f"mâine {d['max']}°/{d['min']}°"
        tiles.append({"key": "vreme", "icon": n.get("icon") or "🌡️", "label": "Vremea acum",
                      "value": f"{n['temp']}°C", "sub": sub, "href": "/vremea-brasov", "tone": ""})
    a = meteo.get("air")
    if a:
        tiles.append({"key": "aer", "icon": "🌿", "label": "Calitatea aerului", "value": a["label"],
                      "sub": f"PM2.5 {a['pm25']} µg/m³", "href": "/vremea-brasov#aer",
                      "tone": "t-ok" if a["level"] <= 1 else "t-warn"})
    return tiles


def outages_tile(now):
    from web import avarii
    store = avarii.load_store()
    _, stale = avarii.freshness(store, now)
    if stale:
        return None
    counts = avarii.summary(avarii.active_items(now), now)
    total = sum(counts.values())
    if total:
        parts = [f"{avarii.TYPE_LABEL.get(k, k).lower()} {v}" for k, v in counts.items() if v]
        return {"key": "avarii", "icon": "🔧", "label": "Avarii azi", "value": _ro(total, "întrerupere", "întreruperi"),
                "sub": " · ".join(parts), "href": avarii.HUB_PATH, "tone": "t-warn"}
    return {"key": "avarii", "icon": "🔧", "label": "Avarii azi", "value": "Nicio întrerupere",
            "sub": "anunțată pentru azi", "href": avarii.HUB_PATH, "tone": "t-ok"}


def bus_tile(winter):
    if not winter or not winter.get("bus"):
        return None
    for d in winter["bus"].get("directions") or []:
        if d.get("key") != "spre_poiana":
            continue
        if d.get("next"):
            nxt = d["next"][0]
            sub = f"în {nxt['in_min']} min" if nxt["in_min"] < 60 else "spre Poiana Brașov"
            return {"key": "bus", "icon": "🚌", "label": "Autobuzul 20", "value": nxt["time"], "sub": sub,
                    "href": winter["bus_path"], "tone": ""}
        if d.get("first_tomorrow"):
            return {"key": "bus", "icon": "🚌", "label": "Autobuzul 20", "value": d["first_tomorrow"],
                    "sub": "prima cursă de mâine", "href": winter["bus_path"], "tone": ""}
    return None


def agenda_tile(now):
    from web import agenda
    store = agenda.load_store()
    _, stale = agenda.freshness(store)
    if stale:
        return None
    today = now.date()
    events = [e for e in agenda.upcoming(store, now) if agenda.first_day(e) <= today <= agenda.last_day(e)
              and not agenda.is_long(e)]
    if not events:
        return None
    return {"key": "agenda", "icon": "🎭", "label": "Agenda de azi", "value": _ro(len(events), "eveniment", "evenimente"),
            "sub": events[0]["title"][:48], "href": agenda.HUB_PATH, "tone": ""}


def jobs_tile():
    from web import jobs
    n = len(jobs.active_jobs())
    if not n:
        return None
    return {"key": "joburi", "icon": "💼", "label": "Locuri de muncă", "value": _ro(n, "anunț", "anunțuri"),
            "sub": "în județul Brașov", "href": jobs.HUB_PATH, "tone": ""}


def strip(meteo=None, winter=None, now=None, limit=6):
    """Casetele benzii, în ordinea importanței; [] dacă nu avem nimic proaspăt."""
    now = now or datetime.now(TZ)
    tiles = []
    try:
        tiles += weather_tiles(meteo)
    except Exception:
        log.exception("banda Azi: vremea")
    for name, fn in (("avarii", lambda: outages_tile(now)), ("autobuz", lambda: bus_tile(winter)),
                     ("agenda", lambda: agenda_tile(now)), ("joburi", jobs_tile)):
        try:
            tile = fn()
        except Exception:
            log.exception("banda Azi: %s", name)
            continue
        if tile:
            tiles.append(tile)
    return tiles[:limit]
