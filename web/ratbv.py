"""Autobuze Brașov: orarul tuturor liniilor RAT, pe linii și pe stații (date: sources/ratbv.py, data/ratbv/linii.json).

Pagini: /autobuze-brasov (toate liniile și stațiile), /autobuze-brasov/linia-<cod> (ambele direcții, stațiile cu
următoarele plecări, orarul complet din prima stație) și /autobuze-brasov/statia-<slug> (toate liniile care opresc
acolo, ordonate după următoarea plecare). Următoarele plecări se calculează la cerere, după ora României.

Tipul zilei: luni–vineri „lucru”; sâmbăta „sambata”, altfel „weekend”; duminica „duminica”, altfel „weekend”.
Pentru sărbătorile legale afișajele RAT nu spun nimic: nu presupunem, doar avertizăm.
Dacă orarul unei direcții n-a mai fost verificat de STALE, nu mai dăm „următoarele plecări” (doar orarul, cu avertisment).
"""
import json
import logging
import re
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template

from editorial.presentation import SITE_NAME, SITE_URL
from sources import ratbv

log = logging.getLogger("web.ratbv")
TZ = ZoneInfo("Europe/Bucharest")
HUB_PATH = "/autobuze-brasov"
STALE = timedelta(days=3)
NEXT = 3
KIND_LABEL = {"lucru": "luni–vineri", "weekend": "sâmbătă și duminică", "sambata": "sâmbătă",
              "duminica": "duminică", "zilnic": "zilnic"}
ZILE = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]
LUNI = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august", "septembrie",
        "octombrie", "noiembrie", "decembrie"]

bp = Blueprint("ratbv", __name__)
_cache = {"key": None, "data": {}, "stops": {}}
_lock = threading.Lock()


# ---------- date ----------

def load(data_dir=None):
    """(starea, indexul stațiilor), citite o singură dată pe versiunea fișierului."""
    path = ratbv.data_path(data_dir)
    try:
        st = path.stat()
    except OSError:
        return {}, {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            data = ratbv.load(data_dir)
            _cache.update(key=key, data=data, stops=stop_index(data))
        return _cache["data"], _cache["stops"]


def stop_index(data):
    """{slug: {name, entries: [{code, dir, to, days, last}]}}: fiecare linie și direcție care oprește în stație."""
    index = {}
    for code in data.get("order") or []:
        line = (data.get("lines") or {}).get(code) or {}
        for d, direction in (line.get("directions") or {}).items():
            stops = direction.get("stops") or []
            for i, s in enumerate(stops):
                entry = index.setdefault(s["slug"], {"name": s["name"], "slug": s["slug"], "entries": []})
                entry["entries"].append({"code": code, "dir": d, "to": direction.get("to"), "from": direction.get("from"),
                                         "days": s.get("days") or {}, "last": i == len(stops) - 1})
    return index


def line_path(code):
    return f"{HUB_PATH}/linia-{code.lower()}"


def stop_path(slug):
    return f"{HUB_PATH}/statia-{slug}"


def group_of(code):
    if code.upper().startswith("A"):
        return "aeroport"
    num = re.match(r"\d+", code)
    return "metropolitane" if num and int(num.group()) >= 100 else "urbane"


GROUPS = [("urbane", "Linii urbane"), ("metropolitane", "Linii metropolitane"), ("aeroport", "Aeroportul Brașov")]


def now_local():
    return datetime.now(TZ).replace(tzinfo=None)


def day_kinds(d):
    wd = d.weekday()
    if wd < 5:
        return ["lucru", "zilnic"]
    return (["sambata"] if wd == 5 else ["duminica"]) + ["weekend", "zilnic"]


def times_for(days, d):
    for kind in day_kinds(d):
        if days.get(kind):
            return kind, days[kind]
    return None, []


def next_departures(days, now, n=NEXT):
    """Următoarele n plecări de azi; dacă nu mai e niciuna, prima de mâine."""
    _, times = times_for(days, now.date())
    hm = now.strftime("%H:%M")
    out = []
    for t in times:
        if t > hm:
            h, m = map(int, t.split(":"))
            out.append({"time": t, "in_min": h * 60 + m - now.hour * 60 - now.minute})
            if len(out) == n:
                break
    tomorrow = None
    if not out:
        _, t2 = times_for(days, (now + timedelta(days=1)).date())
        tomorrow = t2[0] if t2 else None
    return out, tomorrow


def by_hour(times):
    rows = {}
    for t in times:
        rows.setdefault(t[:2], []).append(t[3:])
    return sorted(rows.items())


def direction_fresh(direction, now):
    checked = direction.get("checked_at") or direction.get("fetched_at")
    try:
        return bool(checked) and now - datetime.fromisoformat(checked) <= STALE
    except ValueError:
        return False


def fmt_day(iso):
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return f"{d.day} {LUNI[d.month - 1]} {d.year}"


def line_name(line):
    dus = (line.get("directions") or {}).get("dus") or {}
    return f"{dus.get('from')} – {dus.get('to')}" if dus.get("from") else f"Linia {line.get('code')}"


# ---------- vederi ----------

def hub_view(now=None):
    now = now or now_local()
    data, stops = load()
    lines = [(data.get("lines") or {}).get(c) for c in data.get("order") or []]
    lines = [ln for ln in lines if ln and ln.get("directions")]
    groups = [{"key": k, "title": t, "lines": [{"code": ln["code"], "name": line_name(ln), "path": line_path(ln["code"])}
                                              for ln in lines if group_of(ln["code"]) == k]} for k, t in GROUPS]
    stop_list = sorted(({"name": s["name"], "path": stop_path(s["slug"]),
                         "codes": sorted({e["code"] for e in s["entries"] if not e["last"]}, key=_code_key)}
                        for s in stops.values() if any(not e["last"] for e in s["entries"])),
                       key=lambda s: ratbv.slug(s["name"]))
    return {"groups": [g for g in groups if g["lines"]], "stops": stop_list, "n_lines": len(lines),
            "updated": fmt_day(data.get("updated")), "day_label": ZILE[now.weekday()]}


def _code_key(code):
    m = re.match(r"([A-Za-z]*)(\d+)(.*)", code)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else (code, 0, "")


def line_view(code, now=None):
    now = now or now_local()
    data, _ = load()
    real = next((c for c in data.get("order") or [] if c.lower() == code.lower()), None)
    line = (data.get("lines") or {}).get(real) if real else None
    if not line or not line.get("directions"):
        return None
    dirs = []
    for d in ratbv.DIRS:
        direction = (line.get("directions") or {}).get(d)
        if not direction:
            continue
        fresh = direction_fresh(direction, now)
        stops = []
        for i, s in enumerate(direction.get("stops") or []):
            nxt, tomorrow = next_departures(s.get("days") or {}, now) if fresh and s.get("days") else ([], None)
            stops.append({"name": s["name"], "path": stop_path(s["slug"]), "next": nxt, "tomorrow": tomorrow,
                          "terminal": not s.get("days")})
        first = (direction.get("stops") or [{}])[0]
        tables = [{"kind": k, "label": KIND_LABEL.get(k, k), "rows": by_hour(t)}
                  for k, t in (first.get("days") or {}).items() if t]
        dirs.append({"key": d, "from": direction.get("from"), "to": direction.get("to"), "stops": stops,
                     "tables": tables, "first_stop": first.get("name"), "fresh": fresh,
                     "valid_from": fmt_day(direction.get("valid_from")), "pdf": direction.get("pdf"),
                     "note": direction.get("note"), "source_url": direction.get("source_url"),
                     "today_kind": KIND_LABEL.get(times_for(first.get("days") or {}, now.date())[0], "")})
    return {"code": real, "name": line_name(line), "group": group_of(real), "directions": dirs,
            "path": line_path(real), "day_label": ZILE[now.weekday()]}


def stop_view(slug, now=None):
    now = now or now_local()
    data, stops = load()
    stop = stops.get(slug)
    if not stop:
        return None
    rows, ends = [], []
    for e in stop["entries"]:
        direction = ((data.get("lines") or {}).get(e["code"]) or {}).get("directions", {}).get(e["dir"]) or {}
        if e["last"]:
            ends.append({"code": e["code"], "path": line_path(e["code"])})
            continue
        fresh = direction_fresh(direction, now)
        nxt, tomorrow = next_departures(e["days"], now) if fresh else ([], None)
        kind, today = times_for(e["days"], now.date())
        rows.append({"code": e["code"], "to": e["to"], "path": line_path(e["code"]), "next": nxt, "tomorrow": tomorrow,
                     "fresh": fresh, "today_label": KIND_LABEL.get(kind, ""), "rows": by_hour(today),
                     "tables": [{"label": KIND_LABEL.get(k, k), "rows": by_hour(t)} for k, t in e["days"].items()
                                if t and k != kind]})
    rows.sort(key=lambda r: (r["next"][0]["in_min"] if r["next"] else 10 ** 6, _code_key(r["code"])))
    codes = sorted({r["code"] for r in rows}, key=_code_key)
    return {"name": stop["name"], "slug": slug, "rows": rows, "ends": ends, "codes": codes,
            "path": stop_path(slug), "day_label": ZILE[now.weekday()], "time": now.strftime("%H:%M")}


# ---------- SEO ----------

def breadcrumbs(*items):
    crumbs = [("Acasă", "/"), ("Autobuze Brașov", HUB_PATH)] + list(items)
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": n, "item": SITE_URL + p}
                                for i, (n, p) in enumerate(crumbs)]}


def webpage(title, desc, path):
    return {"@context": "https://schema.org", "@type": "WebPage", "name": title, "description": desc,
            "url": SITE_URL + path, "inLanguage": "ro", "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": SITE_URL}}


def sitemap_entries():
    data, stops = load()
    lastmod = (data.get("updated") or "")[:10] or datetime.now(TZ).date().isoformat()
    if not data.get("lines"):
        return []
    entries = [{"loc": SITE_URL + HUB_PATH, "lastmod": lastmod, "changefreq": "daily", "priority": "0.8"}]
    for code in data.get("order") or []:
        if ((data.get("lines") or {}).get(code) or {}).get("directions"):
            entries.append({"loc": SITE_URL + line_path(code), "lastmod": lastmod, "changefreq": "weekly", "priority": "0.7"})
    for slug, s in sorted(stops.items()):
        if any(not e["last"] for e in s["entries"]):
            entries.append({"loc": SITE_URL + stop_path(slug), "lastmod": lastmod, "changefreq": "weekly", "priority": "0.6"})
    return entries


# ---------- rute ----------

def _render(template, **kw):
    return render_template(template, hub_path=HUB_PATH, categories=current_app.config.get("KP_CATEGORIES", {}),
                           source_url=ratbv.INDEX_URL, **kw)


@bp.route(HUB_PATH)
def hub():
    v = hub_view()
    title = "Autobuze Brașov: orarul tuturor liniilor RAT și stațiile"
    desc = (f"Orarul celor {v['n_lines']} de linii RAT Brașov, urbane și metropolitane, în fiecare stație, cu următoarele "
            "plecări de acum. Din afișajele oficiale ratbv.ro.")
    return _render("ratbv.html", kind="hub", v=v, meta={"title": title, "description": desc},
                   canonical=SITE_URL + HUB_PATH, jsonld=[webpage(title, desc, HUB_PATH), breadcrumbs()])


@bp.route(f"{HUB_PATH}/linia-<code>")
def line(code):
    v = line_view(code)
    if not v:
        abort(404)
    if code != v["code"].lower():
        return redirect(v["path"], 301)
    d0 = v["directions"][0]
    title = f"Linia {v['code']} RAT Brașov: {v['name']}, orar și stații"
    desc = (f"Autobuzul {v['code']} Brașov ({v['name']}): toate stațiile, următoarele plecări din fiecare stație și "
            f"orarul complet{', valabil din ' + d0['valid_from'] if d0.get('valid_from') else ''}.")
    return _render("ratbv.html", kind="line", v=v, meta={"title": title, "description": desc},
                   canonical=SITE_URL + v["path"],
                   jsonld=[webpage(title, desc, v["path"]), breadcrumbs((f"Linia {v['code']}", v["path"]))])


@bp.route(f"{HUB_PATH}/statia-<slug>")
def stop(slug):
    v = stop_view(slug)
    if not v or not v["rows"]:
        abort(404)
    codes = ", ".join(v["codes"])
    title = f"Stația {v['name']} Brașov: autobuze și orar RAT"
    desc = (f"Ce autobuze opresc în stația {v['name']} din Brașov ({'linia' if len(v['codes']) == 1 else 'liniile'} "
            f"{codes}) și când pleacă următoarele, după orarul oficial RAT Brașov.")
    return _render("ratbv.html", kind="stop", v=v, meta={"title": title, "description": desc},
                   canonical=SITE_URL + v["path"],
                   jsonld=[webpage(title, desc, v["path"]), breadcrumbs((f"Stația {v['name']}", v["path"]))])


def register(app, categories=None):
    if categories is not None:
        app.config.setdefault("KP_CATEGORIES", categories)
    app.register_blueprint(bp)
