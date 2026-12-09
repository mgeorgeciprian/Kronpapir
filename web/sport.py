"""Sport Brașov: programul, rezultatele și clasamentul CSM Corona Brașov la hochei (data/sport/hochei.json).

Datele vin de la `python -m sources.sport_brasov` (icehockey.ro, sistemul FRHG). Doar fapte: data,
adversarul, scorul, competiția, clasamentul, cu link la sursă. Fiecare meci are JSON-LD SportsEvent.
"""
import json
import threading
from datetime import date
from pathlib import Path

from flask import Blueprint, current_app, render_template

from editorial.presentation import SITE_URL
from web.business import MONTHS
from web.business_reports import de
from sources.sport_brasov import NAMES

PATH = "/sport-brasov"
DEFAULT_FILE = Path(__file__).resolve().parent.parent / "data" / "sport" / "hochei.json"
WEEKDAYS = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]
SITE_NAMES = NAMES  # numele echipelor și patinoarelor cu diacritice

bp = Blueprint("sport", __name__)
_cache = {"key": None, "data": None}
_lock = threading.Lock()


def load(path=None):
    path = Path(path or current_app.config.get("SPORT_HOCHEI_FILE") or DEFAULT_FILE)
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                _cache.update(key=key, data=json.loads(path.read_text(encoding="utf-8")))
            except ValueError:
                _cache.update(key=key, data=None)
        return _cache["data"]


def day_label(iso):
    d = date.fromisoformat(iso)
    return f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]} {d.year}"


def split(matches, today=None):
    today = (today or date.today()).isoformat()
    played = [m for m in matches if m.get("finished")]
    upcoming = [m for m in matches if not m.get("finished") and m["date"] >= today]
    return list(reversed(played)), upcoming


def event_jsonld(m, data):
    """SportsEvent pentru un meci: doar ce știm (ora lipsă -> doar data; scorul doar după meci)."""
    home, away = SITE_NAMES.get(m["home"], m["home"]), SITE_NAMES.get(m["away"], m["away"])
    ev = {
        "@context": "https://schema.org", "@type": "SportsEvent",
        "name": f"{home} – {away}",
        "sport": "Hochei pe gheață",
        "startDate": m.get("start") or m["date"],
        "eventStatus": "https://schema.org/EventScheduled",
        "homeTeam": {"@type": "SportsTeam", "name": home},
        "awayTeam": {"@type": "SportsTeam", "name": away},
        "superEvent": {"@type": "SportsEvent", "name": data.get("competition")},
        "url": m.get("url") or data.get("source_url"),
    }
    if m.get("venue"):
        ev["location"] = {"@type": "Place", "name": SITE_NAMES.get(m["venue"], m["venue"])}
    if m.get("finished"):
        ev["description"] = f"Scor final: {home} {m['home_score']} – {m['away_score']} {away}"
    return ev


def breadcrumbs():
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Acasă", "item": SITE_URL + "/"},
        {"@type": "ListItem", "position": 2, "name": "Sport Brașov", "item": SITE_URL + PATH},
    ]}


@bp.route(PATH)
def sport():
    data = load()
    ctx = {"data": data, "played": [], "upcoming": [], "standings": [], "record": None}
    jsonld = [breadcrumbs()]
    if data:
        played, upcoming = split(data.get("matches") or [])
        ctx.update(played=played, upcoming=upcoming, standings=data.get("standings") or [])
        ctx["record"] = {k: sum(1 for m in played if m.get("result") == k) for k in ("V", "I", "E")}
        jsonld += [event_jsonld(m, data) for m in upcoming[:10] + played[:10]]
    return render_template("sport_brasov.html", jsonld=jsonld, page_path=PATH, day_label=day_label,
                           site_names=SITE_NAMES, hide_ticker=True, de=de,
                           categories=current_app.config.get("KP_CATEGORIES", {}), **ctx)


def sitemap_entry():
    data = load()
    return {"loc": SITE_URL + PATH, "lastmod": (data or {}).get("updated", "")[:10] or None} if data else None


def register(app):
    app.register_blueprint(bp)
