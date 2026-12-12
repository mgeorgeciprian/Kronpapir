"""Avarii în Brașov: apă, curent și gaz oprite, azi și în zilele următoare.

Datele vin din `data/avarii/store.json`, scris de `python -m sources.avarii` de mai multe ori pe zi.
Pagini: hub-ul `/avarii-brasov` și câte o pagină pentru fiecare dintre cele 58 de UAT-uri,
`/avarii-brasov/<slug>`, indexată doar cât are întreruperi active sau anunțate.
Afișăm doar ce publică sursele, cu link la anunțul oficial; ce lipsește nu apare.
"""
import json
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template

from editorial.presentation import SITE_URL
from sources.avarii import SOURCE_INFO, ended

TZ = ZoneInfo("Europe/Bucharest")
HUB_PATH = "/avarii-brasov"
BASE = Path(__file__).resolve().parent.parent
DEFAULT_STORE = BASE / "data" / "avarii" / "store.json"
STALE_AFTER = timedelta(hours=12)
RECENT_ENDED_DAYS = 3
TYPES = [("curent", "Curent electric", "Întreruperi de curent"), ("apa", "Apă", "Apă oprită"),
         ("gaz", "Gaze naturale", "Gaz oprit")]
TYPE_LABEL = {k: short for k, short, _ in TYPES}
FEL = {"programata": "programată", "accidentala": "avarie"}
DAYS = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]
MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]

bp = Blueprint("avarii", __name__)
_cache = {}
_lock = threading.Lock()


# ---------- date ----------

def _read(path, default):
    try:
        st = path.stat()
    except FileNotFoundError:
        return default
    key = (st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get(str(path))
        if not hit or hit[0] != key:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                current_app.logger.error("Fișierul de avarii %s nu e JSON valid", path)
                data = default
            hit = _cache[str(path)] = (key, data)
        return hit[1]


def store_file():
    return Path(current_app.config.get("AVARII_STORE") or DEFAULT_STORE)


def load_store():
    return _read(store_file(), {"items": {}, "sources": {}})


def load_archive():
    return _read(store_file().with_name("arhiva.json"), {"items": {}})


def now_local():
    return datetime.now(TZ)


def uats():
    """Cele 58 de UAT-uri, cu numele cu diacritice (aceeași hartă ca la licitații)."""
    from web.business import load_map
    return {u["slug"]: u["title"] for u in load_map()["uat"]}


def active_items(now=None):
    now = now or now_local()
    items = [i for i in (load_store().get("items") or {}).values() if not ended(i, now)]
    items.sort(key=lambda i: (_start_key(i), i["id"]))
    return items


def recently_ended(slug, now=None, limit=10):
    now = now or now_local()
    since = (now - timedelta(days=RECENT_ENDED_DAYS)).strftime("%Y-%m-%dT%H:%M")
    rows = [i for i in (load_archive().get("items") or {}).values()
            if i.get("uat") == slug and str(i.get("archived_at") or "") >= since]
    rows.sort(key=lambda i: str(i.get("archived_at") or ""), reverse=True)
    return rows[:limit]


# ---------- prezentare ----------

def _start_key(item):
    return str(item.get("start") or item.get("reported") or item.get("published") or item.get("first_seen") or "")


def _parse(value):
    value = str(value or "")
    try:
        if "T" in value:
            return datetime.fromisoformat(value[:16])
        return datetime.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


def day_text(d, today):
    """„azi”, „mâine”, „joi, 17 decembrie” (anul doar dacă nu e cel curent)."""
    if d == today:
        return "azi"
    if d == today + timedelta(days=1):
        return "mâine"
    if d == today - timedelta(days=1):
        return "ieri"
    text = f"{DAYS[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"
    return text if d.year == today.year else f"{text} {d.year}"


def when_text(item, now=None):
    """Intervalul, așa cum îl dă sursa: „azi, 09:00–13:00”, „joi, 11 decembrie, de la 09:00”."""
    now = now or now_local()
    today = now.date()
    start, end = _parse(item.get("start")), _parse(item.get("end"))
    has_t = lambda v: "T" in str(v or "")  # noqa: E731
    if not start:
        rep = _parse(item.get("reported") or item.get("published"))
        if rep and has_t(item.get("reported") or item.get("published")):
            return f"anunțată {day_text(rep.date(), today)}, la {rep:%H:%M}; ora de început nu e precizată"
        return None
    text = day_text(start.date(), today)
    if has_t(item.get("start")):
        if end and has_t(item.get("end")):
            if end.date() == start.date():
                return f"{text}, {start:%H:%M}–{end:%H:%M}"
            return f"{text}, {start:%H:%M} – {day_text(end.date(), today)}, {end:%H:%M}"
        return f"{text}, de la {start:%H:%M}; ora de final nu e anunțată"
    return text


def is_now(item, now=None):
    now = now or now_local()
    start = _parse(item.get("start") or item.get("reported"))
    return bool(start) and start <= now.replace(tzinfo=None) and not ended(item, now)


def place_title(item, names=None):
    names = names if names is not None else uats()
    if item.get("uat") and item["uat"] in names:
        return names[item["uat"]]
    loc = (item.get("localitate") or "").strip()
    return (loc.title() if loc.isupper() else loc) or None


_STREET_TYPES = {"ALEEA": "Aleea", "BULEVARDUL": "Bulevardul", "CALEA": "Calea", "PIATA": "Piața",
                 "PIAȚA": "Piața", "PIAŢA": "Piața", "SOSEAUA": "Șoseaua", "ȘOSEAUA": "Șoseaua",
                 "ŞOSEAUA": "Șoseaua"}
_DOUBLE_TYPE = re.compile(r"\b(?:Strada|Str\.)\s*:?\s+(" + "|".join(_STREET_TYPES) + r")\b\s*", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]+")
_ROMAN = re.compile(r"^[IVX]{1,4}$")
_SMALL = {"de", "lui", "din", "la", "cu", "sub", "și", "si", "cel", "cea"}


def street_name(text):
    """Numele străzii pentru afișare: Title Case cu diacriticele păstrate, fără tipul dublat.

    „Strada ARGINTULUI 1-13" -> „Strada Argintului 1-13"; „Strada ALEEA CORNISEI" -> „Aleea Cornisei".
    Schimbă doar cuvintele scrise integral cu majuscule (cifrele romane rămân); datele salvate nu se ating.
    """
    text = _DOUBLE_TYPE.sub(lambda m: _STREET_TYPES[m.group(1).upper()] + " ", text or "")
    first = [True]

    def word(m):
        w = m.group(0)
        is_first, first[0] = first[0], False
        if not (len(w) > 1 and w.isupper()) or _ROMAN.match(w):
            return w
        low = w.lower()
        return low if not is_first and low in _SMALL else w[0] + w[1:].lower()

    return _WORD.sub(word, text)


def lines(item):
    """Străzile sau adresele, cum le publică sursa (formatate pentru afișare); la lista Apa Brașov, și lucrarea."""
    if item.get("lucrari"):
        return [f"{street_name(a)}: {w[:1].lower() + w[1:]}" for a, w in item["lucrari"]]
    return [street_name(s) for s in item.get("strazi") or []]


def fmt_ts(raw):
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return None
    ts = (ts if ts.tzinfo else ts.replace(tzinfo=TZ)).astimezone(TZ)
    return f"{ts.day} {MONTHS[ts.month - 1]} {ts.year}, ora {ts:%H:%M}"


def freshness(store, now=None):
    now = now or now_local()
    raw = store.get("updated")
    if not raw:
        return None, True
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        return None, True
    ts = ts if ts.tzinfo else ts.replace(tzinfo=TZ)
    return fmt_ts(raw), now - ts > STALE_AFTER


def sources_status(store):
    out = []
    for name in ("curent", "apa", "gaz"):
        info = SOURCE_INFO[name]
        st = (store.get("sources") or {}).get(info["key"]) or {}
        out.append({"tip": name, "name": info["name"], "url": info["url"], "ok": st.get("ok"),
                    "checked": fmt_ts(st.get("checked")), "last_ok": fmt_ts(st.get("last_ok"))})
    return out


def group(items, names):
    """[(tip, eticheta, titlu, [(localitate, slug, [întreruperi])])], în ordinea curent, apă, gaz."""
    out = []
    for key, label, heading in TYPES:
        places = {}
        for it in items:
            if it.get("tip") != key:
                continue
            title = place_title(it, names) or "Localitate nepublicată în anunț"
            places.setdefault((title, it.get("uat")), []).append(it)
        ordered = sorted(places.items(), key=lambda kv: (kv[0][1] != "brasov", kv[0][1] is None, kv[0][0]))
        out.append((key, label, heading, [(t, s, rows) for (t, s), rows in ordered]))
    return out


def counts_by_uat(items):
    out = {}
    for it in items:
        if it.get("uat"):
            out[it["uat"]] = out.get(it["uat"], 0) + 1
    return out


def summary(items, now):
    today = now.date().isoformat()
    n_today = {k: 0 for k, _, _ in TYPES}
    for it in items:
        if it.get("interventii"):
            continue  # lista zilnică de intervenții Apa Brașov nu înseamnă neapărat apă oprită
        start = str(it.get("start") or it.get("reported") or "")[:10]
        if is_now(it, now) or start == today:
            n_today[it["tip"]] = n_today.get(it["tip"], 0) + 1
    return n_today


def ro_count(n, one, many):
    n = int(n or 0)
    if n == 1:
        return f"1 {one}"
    rest = n % 100
    return f"{n} {'de ' if n and (rest == 0 or rest >= 20) else ''}{many}"


def announcement(item, names):
    """SpecialAnnouncement (schema.org): anunț local, datat, cu linkul sursei."""
    place = place_title(item, names)
    what = {"apa": "Întrerupere apă", "curent": "Întrerupere curent electric", "gaz": "Întrerupere gaze naturale"}
    data = {
        "@type": "SpecialAnnouncement",
        "name": f"{what.get(item['tip'], 'Întrerupere')}{' ' + place if place else ''}",
        "datePosted": str(item.get("reported") or item.get("published") or item.get("first_seen") or "")[:16] or None,
        "url": item.get("source_url"),
    }
    if item.get("end"):
        data["expires"] = str(item["end"])
    txt = "; ".join(lines(item)[:20])
    if txt:
        data["text"] = txt
    if place:
        data["spatialCoverage"] = {"@type": "Place", "name": place, "address": {
            "@type": "PostalAddress", "addressLocality": place, "addressRegion": "Brașov", "addressCountry": "RO"}}
    return {k: v for k, v in data.items() if v}


def jsonld(items, names, title, url, crumbs):
    page = {"@context": "https://schema.org", "@type": "CollectionPage", "name": title, "url": url,
            "inLanguage": "ro", "isPartOf": {"@type": "WebSite", "name": "KronPapir", "url": SITE_URL + "/"}}
    if items:
        page["mainEntity"] = {"@type": "ItemList", "numberOfItems": len(items),
                              "itemListElement": [dict(announcement(it, names), position=i + 1)
                                                  for i, it in enumerate(items[:50])]}
    bc = {"@context": "https://schema.org", "@type": "BreadcrumbList",
          "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": u}
                              for i, (n, u) in enumerate(crumbs)]}
    return [page, bc]


def sitemap_entries():
    """Hub-ul și paginile de localitate care au acum întreruperi (doar ele sunt indexate)."""
    store = load_store()
    day = (store.get("updated") or "")[:10] or date.today().isoformat()
    entries = [{"loc": SITE_URL + HUB_PATH, "lastmod": day, "changefreq": "hourly", "priority": "0.8"}]
    for slug in sorted(counts_by_uat(active_items())):
        entries.append({"loc": f"{SITE_URL}{HUB_PATH}/{slug}", "lastmod": day, "changefreq": "hourly",
                        "priority": "0.6"})
    return entries


# ---------- rute ----------

def _render(items, names, slug=None):
    now = now_local()
    store = load_store()
    updated, stale = freshness(store, now)
    place = names.get(slug) if slug else None
    url = SITE_URL + HUB_PATH + (f"/{slug}" if slug else "")
    title = f"Avarii {place}: apă, curent și gaz oprite" if place else "Avarii Brașov: apă, curent și gaz oprite"
    crumbs = [("Acasă", SITE_URL + "/"), ("Avarii Brașov", SITE_URL + HUB_PATH)]
    if slug:
        crumbs.append((place, url))
    counts = counts_by_uat(active_items(now)) if slug else counts_by_uat(items)
    return render_template(
        "avarii.html", items=items, groups=group(items, names), place=place, slug=slug,
        n_today=summary(items, now), total=len(items), counts=counts,
        places_with=[(s, names[s], n) for s, n in sorted(counts.items(), key=lambda kv: names.get(kv[0], kv[0]))
                     if s in names and s != slug],
        ended=recently_ended(slug, now) if slug else [],
        indexable=bool(items) or not slug, canonical=url, updated=updated, stale=stale,
        sources=sources_status(store), hub_path=HUB_PATH, title=title,
        when=lambda it: when_text(it, now), now_flag=lambda it: is_now(it, now),
        jsonld=jsonld(items, names, title, url, crumbs),
        categories=current_app.config.get("KP_CATEGORIES", {}),
    )


@bp.route(HUB_PATH)
def hub():
    return _render(active_items(), uats())


@bp.route(f"{HUB_PATH}/<slug>")
def locality(slug):
    if slug != slug.lower():
        return redirect(f"{HUB_PATH}/{slug.lower()}", code=301)
    names = uats()
    if slug not in names:
        abort(404)
    return _render([i for i in active_items() if i.get("uat") == slug], names, slug)


def register(app, categories):
    app.config.setdefault("KP_CATEGORIES", categories)
    app.register_blueprint(bp)
    app.add_template_global(place_title, "avarie_place")
    app.add_template_global(lines, "avarie_lines")
    app.add_template_global(ro_count, "avarii_count")
    app.add_template_global(TYPE_LABEL, "avarie_types")
    app.add_template_global(FEL, "avarie_fel")
