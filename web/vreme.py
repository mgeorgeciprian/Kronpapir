"""Caseta „Vremea în Brașov” din dreapta, pe toate paginile cu bară laterală, și temperatura din bara de sus.

Datele le scrie `python -m sources.vreme` (cron la 10 minute) în data/vreme/widget.json; aici doar le citim
(cu cache după mtime) și ascundem ce e prea vechi (`STALE`). Avertizarea ANM vine din MeteoAlarm, cu
aceleași reguli de prospețime ca pe /iarna-brasov. Nu aruncă niciodată: nicio pagină nu cade din cauza casetei.
"""
import json
import logging
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sources import vreme

log = logging.getLogger("web.vreme")
TZ = ZoneInfo("Europe/Bucharest")

STALE = {
    "anm": timedelta(hours=3),        # observația orară a stației
    "met": timedelta(hours=12),       # prognoza (ora curentă se alege din orele ei)
    "air": timedelta(minutes=60),     # ultima citire a senzorilor
}
ZILE = ["Lun", "Mar", "Mie", "Joi", "Vin", "Sâm", "Dum"]
ZILE_LUNGI = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]
LUNI = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august", "septembrie",
        "octombrie", "noiembrie", "decembrie"]
AIR_COLORS = ["#2e9e44", "#7cb342", "#e0a800", "#e8590c", "#d62828", "#7b1fa2"]

_cache = {"mtime": None, "data": {}}
_lock = threading.Lock()


def _load(data_dir=None):
    path = vreme.data_path(data_dir)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    with _lock:
        if _cache["mtime"] != (path, mtime):
            _cache["data"] = vreme.load(data_dir)
            _cache["mtime"] = (path, mtime)
        return _cache["data"]


def _iso(s):
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def _fresh(stamp, key, now):
    t = _iso(stamp)
    return bool(t and timedelta(minutes=-10) <= now - t <= STALE[key])


def _kmh(ms):
    return None if ms is None else round(ms * 3.6)


def build(state, now, warning=None, n_hours=4, step=3, n_days=3):
    """Datele casetei sau None dacă nu avem nimic proaspăt. `now`: ora României, fără tzinfo."""
    anm = (state.get("anm") or {}).get("data")
    met_src = state.get("met") or {}
    met = met_src.get("data") or {}
    air_src = state.get("air") or {}
    air = air_src.get("data")
    sources = []

    met_fresh = _fresh(met_src.get("fetched_at"), "met", now)
    hourly = [h for h in met.get("hourly") or [] if _iso(h.get("time"))] if met_fresh else []
    past = [h for h in hourly if _iso(h["time"]) <= now]
    met_now = past[-1] if past and now - _iso(past[-1]["time"]) < timedelta(hours=1) else {}
    met_desc, met_icon = vreme.symbol(met_now.get("symbol"))

    current = None
    if anm and anm.get("temp_c") is not None and _fresh(anm.get("observed_at"), "anm", now):
        current = {"temp": round(anm["temp_c"]), "desc": anm.get("phenomenon") or anm.get("sky") or met_desc,
                   "icon": met_icon or "🌡️", "wind_kmh": _kmh(anm.get("wind_ms")),
                   "humidity": round(anm["humidity"]) if anm.get("humidity") is not None else None,
                   "snow_cm": round(anm["snow_cm"]) if anm.get("snow_cm") else None,
                   "at": anm["observed_at"][11:16], "by": "anm"}
        sources.append(dict(state["anm"], label=f"observații ANM Brașov-Ghimbav, ora {current['at']}"))
    elif met_now.get("temp_c") is not None:
        current = {"temp": round(met_now["temp_c"]), "desc": met_desc, "icon": met_icon,
                   "wind_kmh": _kmh(met_now.get("wind_ms")),
                   "humidity": round(met_now["humidity"]) if met_now.get("humidity") is not None else None,
                   "snow_cm": None, "at": met_now["time"][11:16], "by": "met"}

    hours, days = [], []
    for h in hourly:
        t = _iso(h["time"])
        if t > now and t.hour % step == 0 and h.get("temp_c") is not None and len(hours) < n_hours:
            desc, icon = vreme.symbol(h.get("symbol"))
            hours.append({"time": h["time"][11:16], "temp": round(h["temp_c"]), "icon": icon, "desc": desc,
                          "precip": h.get("precip_mm") or 0, "wind_kmh": _kmh(h.get("wind_ms")),
                          "tomorrow": t.date() > now.date()})
    if met_fresh:
        for d in met.get("days") or []:
            day = _iso(d["date"])
            if day and day.date() > now.date():
                desc, icon = vreme.symbol(d.get("symbol"))
                days.append({"name": "Mâine" if day.date() == now.date() + timedelta(days=1) else ZILE[day.weekday()],
                             "max": round(d["max_c"]), "min": round(d["min_c"]), "icon": icon, "desc": desc,
                             "precip": d.get("precip_mm") or 0, "date": f"{day.day} {LUNI[day.month - 1]}",
                             "weekday": ZILE_LUNGI[day.weekday()]})
    if hours or days or (current and current["by"] == "met"):
        sources.append(dict(met_src, label="prognoza MET Norway (CC BY 4.0)"))

    air_out = None
    if air and _fresh(air.get("measured_at"), "air", now):
        air_out = dict(air, color=AIR_COLORS[air["level"]],
                       humid=bool(current and current.get("humidity") and current["humidity"] >= 90))
        sources.append(dict(air_src, label="senzori Sensor.Community (ODbL)"))

    if not (current or days or air_out):
        return None
    return {"now": current, "hours": hours, "days": days[:n_days], "air": air_out, "warning": warning,
            "sources": sources, "updated": state.get("updated_at")}


def widget(data_dir=None, now=None):
    try:
        now = now or datetime.now(TZ).replace(tzinfo=None)
        return build(_load(data_dir), now, warning=_warning())
    except Exception:
        log.exception("caseta Vremea în Brașov")
        return None


def _warning():
    """Codul cel mai mare al avertizărilor ANM active (MeteoAlarm), doar dacă datele sunt proaspete."""
    try:
        from web import iarna
        block = iarna.meteoalarm_block(iarna.load_meteoalarm(), iarna.now_local())
        if block["source"]["fresh"] and block["top"]:
            return {"code": block["top"], "path": f"{iarna.HUB_PATH}/avertizari-meteo"}
    except Exception:
        log.exception("avertizarea din caseta de vreme")
    return None


# ---------- pagina /vremea-brasov ----------

PAGE_PATH = "/vremea-brasov"
EAQI_TABLE = [(vreme.EAQI_LEVELS[i], AIR_COLORS[i],
               f"≤ {vreme.EAQI_PM25[i]}" if i < len(vreme.EAQI_PM25) else f"> {vreme.EAQI_PM25[-1]}",
               f"≤ {vreme.EAQI_PM10[i]}" if i < len(vreme.EAQI_PM10) else f"> {vreme.EAQI_PM10[-1]}")
              for i in range(len(vreme.EAQI_LEVELS))]


def page_data(now=None, data_dir=None):
    now = now or datetime.now(TZ).replace(tzinfo=None)
    try:
        return build(_load(data_dir), now, warning=_warning(), n_hours=24, step=1, n_days=7)
    except Exception:
        log.exception("pagina Vremea în Brașov")
        return None


def page_meta(w):
    title = "Vremea în Brașov acum și prognoza pe 7 zile"
    if w and w.get("now"):
        n = w["now"]
        desc = (f"Acum în Brașov: {n['temp']}°C, {(n['desc'] or '').lower()}. Prognoza pe ore pentru următoarele 24 de ore, "
                "prognoza pe 7 zile și calitatea aerului, actualizate la 10 minute.")
    else:
        desc = ("Vremea în Brașov: temperatura acum, prognoza pe ore și pe 7 zile și calitatea aerului, "
                "din observațiile ANM, prognoza MET Norway și senzorii din oraș.")
    return {"title": title, "description": desc}


def jsonld(meta, url):
    from editorial.presentation import SITE_NAME, SITE_URL
    return [
        {"@context": "https://schema.org", "@type": "WebPage", "name": meta["title"], "description": meta["description"],
         "url": url, "inLanguage": "ro", "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": SITE_URL},
         "about": {"@type": "City", "name": "Brașov"}},
        {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Acasă", "item": SITE_URL + "/"},
            {"@type": "ListItem", "position": 2, "name": "Vremea în Brașov", "item": url}]},
    ]


def sitemap_entries():
    from editorial.presentation import SITE_URL
    updated = (_load().get("updated_at") or "")[:10] or datetime.now(TZ).date().isoformat()
    return [{"loc": SITE_URL + PAGE_PATH, "lastmod": updated, "changefreq": "hourly", "priority": "0.8"}]


def register(app):
    from flask import Blueprint, render_template
    from editorial.presentation import SITE_URL
    bp = Blueprint("vreme", __name__)

    @bp.route(PAGE_PATH)
    def page():
        w = page_data()
        meta = page_meta(w)
        url = SITE_URL + PAGE_PATH
        return render_template("vreme.html", w=w, meta=meta, canonical=url, jsonld=jsonld(meta, url),
                               eaqi=EAQI_TABLE, categories=app.config.get("KP_CATEGORIES", {}))

    app.register_blueprint(bp)
