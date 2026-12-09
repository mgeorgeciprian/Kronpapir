"""Agenda Brașov: „Ce faci în weekend în Brașov”, pe zile și pe categorii, cu schema.org Event.

Datele vin din `data/agenda/events.json`, scris zilnic de `python -m sources.agenda`.
Fiecare eveniment trimite la pagina lui de pe site-ul instituției; nu avem pagini proprii
de eveniment (n-am avea ce adăuga) și nu folosim imaginile instituțiilor (CLAUDE.md, regula 5).
În JSON-LD intră doar câmpurile pe care le avem.

`weekend_summary()` întoarce lista weekendului pentru o postare viitoare pe Facebook; nu postează nimic.
"""
import json
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, render_template

from editorial.presentation import SITE_URL
from sources.agenda import SOURCES, fold, is_over

TZ = ZoneInfo("Europe/Bucharest")
HUB_PATH = "/agenda-brasov"
DAYS_AHEAD = 14
MIN_CATEGORY = 5          # o pagină de categorie se indexează (și apare în meniu și sitemap) de la 5 evenimente
STALE_AFTER = timedelta(hours=36)
JSONLD_MAX = 60
DEFAULT_STORE = Path(__file__).resolve().parent.parent / "data" / "agenda" / "events.json"

MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]
WEEKDAYS = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]

# slug → (eticheta scurtă, titlul paginii)
CATEGORIES = {
    "concerte": ("Concerte", "Concerte în Brașov"),
    "teatru": ("Teatru", "Spectacole de teatru în Brașov"),
    "opera-si-balet": ("Operă, operetă și balet", "Operă, operetă și balet în Brașov"),
    "expozitii": ("Expoziții", "Expoziții în Brașov"),
    "copii": ("Pentru copii", "Evenimente pentru copii în Brașov"),
    "targuri-si-festivaluri": ("Târguri și festivaluri", "Târguri și festivaluri în Brașov"),
    "ateliere-si-conferinte": ("Ateliere și conferințe", "Ateliere și conferințe în Brașov"),
}

bp = Blueprint("agenda", __name__)

_cache = {"key": None, "data": None}
_lock = threading.Lock()


# ---------- date ----------

def store_file():
    try:
        return Path(current_app.config.get("AGENDA_STORE") or DEFAULT_STORE)
    except RuntimeError:  # în afara aplicației (ex. scriptul de Facebook)
        return DEFAULT_STORE


def load_store(path=None):
    """Citește fișierul o singură dată pe versiune (cheie: mtime + mărime)."""
    path = Path(path or store_file())
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"events": {}, "updated": None}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                data = {"events": {}, "updated": None}
            _cache.update(key=key, data=data)
        return _cache["data"]


def start_dt(ev):
    s = ev["start"]
    if "T" in s:
        return datetime.fromisoformat(s).replace(tzinfo=TZ)
    return datetime.combine(date.fromisoformat(s), time(0, 0), tzinfo=TZ)


def has_time(ev):
    return "T" in ev["start"]


def first_day(ev):
    return date.fromisoformat(ev["start"][:10])


def last_day(ev):
    return date.fromisoformat((ev.get("end") or ev["start"])[:10])


def is_long(ev):
    """Expoziții, târguri: durează mai multe zile; le arătăm o dată, nu în fiecare zi."""
    return (last_day(ev) - first_day(ev)).days >= 1


def upcoming(store, now):
    events = [e for e in (store.get("events") or {}).values() if not is_over(e, now)]
    events.sort(key=lambda e: (e["start"], e["title"]))
    return events


# ---------- weekend și zile ----------

def weekend_window(now):
    """(început, sfârșit) pentru „weekendul acesta”: vineri de la 17:00 până duminică seara.

    De luni până joi e weekendul care urmează; vineri, sâmbătă și duminică e cel în curs
    (doar ce n-a trecut). Duminică după ora 20 trecem la weekendul următor.
    """
    today = now.date()
    wd = today.weekday()
    if wd == 6 and now.hour >= 20:
        friday = today + timedelta(days=5)
    elif wd <= 3:
        friday = today + timedelta(days=4 - wd)
    else:
        friday = today - timedelta(days=wd - 4)
    start = max(datetime.combine(friday, time(17, 0), tzinfo=TZ), now)
    end = datetime.combine(friday + timedelta(days=2), time(23, 59, 59), tzinfo=TZ)
    return start, end


def in_weekend(ev, start, end):
    if is_long(ev):
        return first_day(ev) <= end.date() and last_day(ev) >= start.date()
    if has_time(ev):
        return start <= start_dt(ev) <= end
    return start.date() <= first_day(ev) <= end.date()


def weekend_label(start, end):
    a, b = start.date(), end.date()
    if a.month == b.month:
        return f"{a.day}–{b.day} {MONTHS[b.month - 1]}"
    return f"{a.day} {MONTHS[a.month - 1]} – {b.day} {MONTHS[b.month - 1]}"


def day_label(d, today):
    base = f"{WEEKDAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"
    if d == today:
        return "Azi, " + base
    if d == today + timedelta(days=1):
        return "Mâine, " + base
    return base[0].upper() + base[1:]


def fmt_date(d, year=False):
    return f"{d.day} {MONTHS[d.month - 1]}" + (f" {d.year}" if year else "")


def when_text(ev, with_day=True):
    """„sâmbătă, 12 decembrie, ora 18:30”, „9 decembrie 2026 – 9 ianuarie 2027”. Doar ce știm."""
    if ev.get("dates_approx") and ev.get("date_text"):
        return ev["date_text"]
    if is_long(ev):
        a, b = first_day(ev), last_day(ev)
        return f"{fmt_date(a, a.year != b.year)} – {fmt_date(b, True)}"
    d = first_day(ev)
    out = f"{WEEKDAYS[d.weekday()]}, {fmt_date(d)}" if with_day else ""
    if has_time(ev):
        out += (", " if out else "") + "ora " + ev["start"][11:16]
        if ev.get("end") and "T" in ev["end"]:
            out += "–" + ev["end"][11:16]
    return out


_COMMON = {"teatrul", "muzeul", "centrul", "cultural", "brasov", "pentru", "copii", "municipiului"}


def place_text(ev):
    """Locul și, dacă nu reiese din loc, instituția care organizează."""
    venue, inst = ev.get("venue"), ev.get("institution")
    if not venue:
        return inst
    words = lambda s: {w for w in fold(s).split() if len(w) >= 5 and w not in _COMMON}
    if not inst or words(inst) & words(venue) or fold(inst) in fold(venue):
        return venue
    return f"{venue} · {inst}"


def group_showings(events):
    """Aceeași piesă, în aceeași zi și sală, la mai multe ore → un singur rând („orele 10:30 și 12:00”)."""
    groups, index = [], {}
    for ev in events:
        key = (ev["source"], ev["title"], ev["start"][:10], ev.get("venue"), ev.get("cancelled"))
        if has_time(ev) and not is_long(ev) and key in index:
            index[key]["events"].append(ev)
            continue
        g = {"ev": ev, "events": [ev]}
        groups.append(g)
        if has_time(ev) and not is_long(ev):
            index[key] = g
    for g in groups:
        times = [e["start"][11:16] for e in g["events"] if has_time(e)]
        if len(times) > 1:
            g["times"] = "orele " + ", ".join(times[:-1]) + " și " + times[-1]
        elif times:
            g["times"] = "ora " + times[0] + (("–" + g["ev"]["end"][11:16]) if (g["ev"].get("end") or "").find("T") > 0 else "")
        else:
            g["times"] = None
        g["when"] = when_text(g["ev"])
        g["place"] = place_text(g["ev"])
    return groups


def build_agenda(events, now, days=DAYS_AHEAD):
    """Weekendul întâi, apoi următoarele `days` zile pe rând; expozițiile și târgurile o singură dată."""
    today = now.date()
    w_start, w_end = weekend_window(now)
    horizon = today + timedelta(days=days - 1)
    weekend = [e for e in events if not is_long(e) and in_weekend(e, w_start, w_end)]
    weekend_ids = {e["id"] for e in weekend}
    ongoing = [e for e in events if is_long(e) and first_day(e) <= horizon]
    ongoing.sort(key=lambda e: (last_day(e), e["title"]))
    by_day = {}
    for e in events:
        if is_long(e) or e["id"] in weekend_ids or first_day(e) > horizon:
            continue
        by_day.setdefault(first_day(e), []).append(e)
    w_days = sorted({first_day(e) for e in weekend})
    return {
        "weekend": {
            "label": weekend_label(w_start, w_end),
            "start": w_start, "end": w_end,
            "days": [{"date": d, "label": day_label(d, today),
                      "groups": group_showings([e for e in weekend if first_day(e) == d])} for d in w_days],
            "ongoing": group_showings([e for e in ongoing if in_weekend(e, w_start, w_end)]),
            "count": len(weekend),
        },
        "days": [{"date": d, "label": day_label(d, today), "groups": group_showings(by_day[d])}
                 for d in sorted(by_day)],
        "ongoing": group_showings(ongoing),
        "horizon": horizon,
    }


def category_counts(events):
    counts = {}
    for e in events:
        for c in e.get("categories") or []:
            if c in CATEGORIES:
                counts[c] = counts.get(c, 0) + 1
    return counts


# ---------- JSON-LD ----------

def _iso_with_offset(value):
    if "T" not in value:
        return value
    return datetime.fromisoformat(value).replace(tzinfo=TZ).isoformat()


def event_jsonld(ev):
    """schema.org Event doar cu ce avem. Fără imagine (nu folosim pozele instituțiilor)."""
    if ev.get("dates_approx"):
        return None
    src = SOURCES.get(ev["source"], {})
    data = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": ev["title"],
        "startDate": _iso_with_offset(ev["start"]),
        "location": {"@type": "Place", "name": ev.get("venue") or ev["institution"],
                     "address": {"@type": "PostalAddress", "addressLocality": "Brașov", "addressCountry": "RO"}},
        "organizer": {"@type": "Organization", "name": ev["institution"], "url": src.get("site")},
        "url": ev.get("url") or ev.get("source_url"),
    }
    if ev.get("end"):
        data["endDate"] = _iso_with_offset(ev["end"])
    if ev.get("ticket_url"):
        data["offers"] = {"@type": "Offer", "url": ev["ticket_url"]}
    if ev.get("cancelled"):
        data["eventStatus"] = "https://schema.org/EventCancelled"
    return data


def breadcrumbs(cat=None):
    items = [
        {"@type": "ListItem", "position": 1, "name": "Acasă", "item": f"{SITE_URL}/"},
        {"@type": "ListItem", "position": 2, "name": "Agenda Brașov", "item": SITE_URL + HUB_PATH},
    ]
    if cat:
        items.append({"@type": "ListItem", "position": 3, "name": CATEGORIES[cat][0],
                      "item": f"{SITE_URL}{HUB_PATH}/{cat}"})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}


def jsonld_for(agenda):
    """Evenimentele afișate (weekend, zile, expoziții), în ordinea paginii, fără dubluri."""
    out, seen = [], set()
    sections = [d["groups"] for d in agenda["weekend"]["days"]] + [d["groups"] for d in agenda["days"]]
    sections.append(agenda["ongoing"])
    for groups in sections:
        for g in groups:
            for ev in g["events"]:
                if ev["id"] in seen:
                    continue
                seen.add(ev["id"])
                item = event_jsonld(ev)
                if item:
                    out.append(item)
    return out[:JSONLD_MAX]


# ---------- rezumatul de weekend (pentru Facebook, mai târziu) ----------

def weekend_summary(now=None, store=None, limit=15):
    """Lista weekendului, gata de folosit într-o postare. Nu postează nimic.

    Întoarce {"label", "start", "end", "url", "events": [...], "ongoing": [...], "text"};
    fiecare eveniment are titlul, momentul, locul, instituția și linkurile din sursă.
    """
    now = now or datetime.now(TZ)
    store = store if store is not None else load_store(DEFAULT_STORE)
    agenda = build_agenda(upcoming(store, now), now)
    wk = agenda["weekend"]

    def item(g):
        ev = g["ev"]
        return {"title": ev["title"], "when": g["when"] if is_long(ev) else
                f"{WEEKDAYS[first_day(ev).weekday()]}" + (f", {g['times']}" if g["times"] else ""),
                "venue": ev.get("venue"), "institution": ev["institution"],
                "url": ev.get("url") or ev.get("source_url"), "ticket_url": ev.get("ticket_url"),
                "categories": ev.get("categories") or [], "cancelled": bool(ev.get("cancelled"))}

    events = [item(g) for d in wk["days"] for g in d["groups"] if not g["ev"].get("cancelled")]
    ongoing = [item(g) for g in wk["ongoing"]]
    lines = [f"Ce faci în weekend în Brașov ({wk['label']})", ""]
    for e in events[:limit]:
        lines.append(f"• {e['when'][0].upper() + e['when'][1:]}: {e['title']} ({e['venue'] or e['institution']})")
    if len(events) > limit:
        lines.append(f"… și încă {len(events) - limit}")
    if ongoing:
        lines += ["", "Expoziții și târguri deschise: " + "; ".join(o["title"] for o in ongoing[:6])]
    lines += ["", f"Toată agenda, cu linkuri la bilete: {SITE_URL}{HUB_PATH}"]
    return {"label": wk["label"], "start": wk["start"].isoformat(), "end": wk["end"].isoformat(),
            "url": SITE_URL + HUB_PATH, "events": events, "ongoing": ongoing,
            "text": "\n".join(lines) if events or ongoing else None}


# ---------- prezentare ----------

def freshness(store):
    raw = store.get("updated")
    if not raw:
        return None, True
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return None, True
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=TZ)
    ts = ts.astimezone(TZ)
    return f"{fmt_date(ts.date(), True)}, ora {ts:%H:%M}", datetime.now(TZ) - ts > STALE_AFTER


def sources_used(store):
    """Instituțiile din care am citit cu succes la ultima rulare, cu link la lista lor."""
    status = store.get("sources") or {}
    return [{"name": cfg["institution"], "url": cfg["list"]} for key, cfg in SOURCES.items()
            if (status.get(key) or {}).get("ok")]


def sitemap_entries():
    """Pentru sitemap.xml: agenda și categoriile cu cel puțin MIN_CATEGORY evenimente."""
    store = load_store()
    lastmod = (store.get("updated") or datetime.now(TZ).isoformat())[:10]
    entries = [{"loc": SITE_URL + HUB_PATH, "lastmod": lastmod, "changefreq": "daily", "priority": "0.8"}]
    counts = category_counts(upcoming(store, datetime.now(TZ)))
    for slug in CATEGORIES:
        if counts.get(slug, 0) >= MIN_CATEGORY:
            entries.append({"loc": f"{SITE_URL}{HUB_PATH}/{slug}", "lastmod": lastmod,
                            "changefreq": "daily", "priority": "0.6"})
    return entries


def _render(cat=None):
    store = load_store()
    now = datetime.now(TZ)
    events = upcoming(store, now)
    counts = category_counts(events)
    if cat:
        events = [e for e in events if cat in (e.get("categories") or [])]
    agenda = build_agenda(events, now)
    updated, stale = freshness(store)
    chips = [(slug, CATEGORIES[slug][0], counts[slug]) for slug in CATEGORIES if counts.get(slug, 0) >= MIN_CATEGORY]
    return render_template(
        "agenda.html",
        cat=cat, cat_label=CATEGORIES[cat][0] if cat else None, cat_h1=CATEGORIES[cat][1] if cat else None,
        agenda=agenda, total=len(events), chips=chips,
        indexable=(not cat) or counts.get(cat, 0) >= MIN_CATEGORY,
        canonical=SITE_URL + HUB_PATH + (f"/{cat}" if cat else ""),
        updated=updated, stale=stale, sources=sources_used(store), hub_path=HUB_PATH,
        jsonld=[breadcrumbs(cat)] + jsonld_for(agenda),
        categories=current_app.config.get("KP_CATEGORIES", {}),
    )


@bp.route(HUB_PATH)
def hub():
    return _render()


@bp.route(f"{HUB_PATH}/<categorie>")
def category(categorie):
    if categorie not in CATEGORIES:
        abort(404)
    now = datetime.now(TZ)
    if not category_counts(upcoming(load_store(), now)).get(categorie):
        abort(404)
    return _render(categorie)


def register(app, categories):
    app.config.setdefault("KP_CATEGORIES", categories)
    app.register_blueprint(bp)
