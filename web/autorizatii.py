"""„Ce se construiește în județul Brașov”: autorizațiile de construire emise de primării.

Datele vin din data/business/autorizatii/store.json, scris de `python -m sources.autorizatii`.
Pe pagină apar doar câmpurile din registrele oficiale, cu link la sursă; beneficiarii persoane
fizice nu sunt numiți (sources/constructii/privacy.py).
"""
import json
import math
import threading
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from flask import Blueprint, abort, current_app, redirect, render_template, request

from editorial.presentation import SITE_URL
from web import charts

HUB_PATH = "/afaceri-brasov"
PATH = HUB_PATH + "/autorizatii-construire"
DEFAULT_STORE = Path(__file__).resolve().parent.parent / "data" / "business" / "autorizatii" / "store.json"
PER_PAGE = 40
INDEX_MIN = 5  # o pagină de localitate intră în Google doar cu atâtea autorizații
MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]

bp = Blueprint("autorizatii", __name__)
_cache = {"key": None, "data": None}
_lock = threading.Lock()


def store_file():
    return Path(current_app.config.get("AUTORIZATII_STORE") or DEFAULT_STORE)


def load_store(path=None):
    path = Path(path or store_file())
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"items": {}, "sources": {}}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                data = {"items": {}, "sources": {}}
            _cache.update(key=key, data=data)
        return _cache["data"]


def sorted_items(store):
    """Cele mai noi întâi; autorizațiile fără dată validă la final, după număr."""
    items = list((store.get("items") or {}).values())

    def key(it):
        nr = it.get("number") or "0"
        return (it.get("date") or "", int(nr) if str(nr).isdigit() else 0)
    return sorted(items, key=key, reverse=True)


def fmt_date(iso):
    if not iso:
        return None
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def fmt_lei(v):
    return None if not v else f"{int(round(v)):,}".replace(",", ".") + " lei"


def monthly_counts(items, months=12, today=None):
    """[(„AAAA-LL”, n)] pentru ultimele `months` luni (inclusiv luna curentă), doar autorizațiile cu dată."""
    today = today or date.today()
    keys = []
    y, m = today.year, today.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    keys.reverse()
    counts = dict.fromkeys(keys, 0)
    for it in items:
        k = (it.get("date") or "")[:7]
        if k in counts:
            counts[k] += 1
    return list(counts.items())


def facet(items, field):
    out = {}
    for it in items:
        if it.get(field):
            out[it[field]] = out.get(it[field], 0) + 1
    return sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))


def breadcrumbs(place=None, slug=None):
    items = [{"@type": "ListItem", "position": 1, "name": "Acasă", "item": f"{SITE_URL}/"},
             {"@type": "ListItem", "position": 2, "name": "Afaceri în Brașov", "item": SITE_URL + HUB_PATH},
             {"@type": "ListItem", "position": 3, "name": "Autorizații de construire", "item": SITE_URL + PATH}]
    if place:
        items.append({"@type": "ListItem", "position": 4, "name": place, "item": f"{SITE_URL}{PATH}/{slug}"})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}


def dataset_jsonld(store, url, n):
    srcs = [s for s in (store.get("sources") or {}).values() if s.get("url")]
    return {"@context": "https://schema.org", "@type": "Dataset", "url": url,
            "name": "Autorizații de construire emise de primăriile din județul Brașov",
            "description": ("Autorizațiile de construire și desființare publicate de primăriile din județul Brașov "
                            "(număr, dată, lucrare, adresă, beneficiar dacă e firmă sau instituție), cu link la registrul oficial."),
            "dateModified": store.get("updated"), "inLanguage": "ro-RO",
            "spatialCoverage": {"@type": "Place", "name": "Județul Brașov, România"},
            "isBasedOn": [s["url"] for s in srcs], "size": f"{n} autorizații",
            "creator": {"@type": "Organization", "name": "KronPapir", "url": SITE_URL}}


def _page(slug=None):
    store = load_store()
    every = sorted_items(store)
    sources = store.get("sources") or {}
    place = None
    if slug:
        place = next((s.get("place") for k, s in sources.items() if k == slug), None)
        if not place:
            abort(404)
    items = [it for it in every if not slug or it["uat"] == slug]
    strada = (request.args.get("strada") or "").strip()
    tip = (request.args.get("tip") or "").strip()
    benef = request.args.get("beneficiar", "")
    q = (request.args.get("q") or "").strip()
    shown = items
    if strada:
        shown = [it for it in shown if it.get("street") == strada]
    if tip:
        shown = [it for it in shown if it.get("work_kind") == tip]
    if benef == "firme":
        shown = [it for it in shown if it.get("beneficiary")]
    if q:
        needle = q.lower()
        shown = [it for it in shown if needle in " ".join(str(it.get(k) or "") for k in
                                                         ("object", "address", "beneficiary", "place")).lower()]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    total_pages = max(1, math.ceil(len(shown) / PER_PAGE))
    page = min(page, total_pages)
    filtered = bool(strada or tip or benef or q)
    url = SITE_URL + PATH + (f"/{slug}" if slug else "")
    months = monthly_counts(items)
    n_months = sum(n for _, n in months)
    chart = charts.monthly_bars(
        months, f"Autorizații de construire emise pe lună{' în ' + place if place else ''}",
        "; ".join(f"{charts.month_label(m)}: {n}" for m, n in months)) if n_months else ""
    per_place = [((sources.get(uat) or {}).get("place") or uat, n, uat) for uat, n in facet(items, "uat")] if not slug else []

    indexable = (not filtered and page == 1 and (len(items) >= INDEX_MIN if slug else bool(items)))

    def page_url(p):
        args = {k: v for k, v in request.args.items() if k != "page"}
        if p > 1:
            args["page"] = p
        qs = urlencode(args)
        return (PATH + (f"/{slug}" if slug else "")) + (f"?{qs}" if qs else "")
    return render_template(
        "autorizatii.html",
        items=shown[(page - 1) * PER_PAGE: page * PER_PAGE], total=len(shown), total_all=len(items),
        n_companies=sum(1 for it in items if it.get("beneficiary")),
        value_total=sum(it.get("value_lei") or 0 for it in items), n_value=sum(1 for it in items if it.get("value_lei")),
        streets=facet(items, "street"), kinds=facet(items, "work_kind"), per_place=per_place,
        months=months, chart=chart, strada=strada, tip=tip, benef=benef, q=q, filtered=filtered,
        page=page, total_pages=total_pages, page_url=page_url,
        place=place, slug=slug, sources=sources, skipped=store.get("skipped") or {},
        updated=fmt_date((store.get("updated") or "")[:10]) if store.get("updated") else None,
        indexable=indexable, page_path=PATH, hub_path=HUB_PATH, canonical=url,
        jsonld=[breadcrumbs(place, slug), dataset_jsonld(store, url, len(items))],
        fmt_date=fmt_date, fmt_lei=fmt_lei,
        categories=current_app.config.get("KP_CATEGORIES", {}),
    )


@bp.route(PATH)
def index():
    return _page()


@bp.route(PATH + "/<slug>")
def locality(slug):
    if slug != slug.lower():
        return redirect(f"{PATH}/{slug.lower()}", code=301)
    return _page(slug)


def sitemap_entries():
    """Pagina principală și paginile de localitate cu destule autorizații."""
    store = load_store()
    day = (store.get("updated") or "")[:10] or date.today().isoformat()
    items = sorted_items(store)
    if not items:
        return []
    out = [{"loc": SITE_URL + PATH, "lastmod": day}]
    for uat, n in facet(items, "uat"):
        if n >= INDEX_MIN:
            out.append({"loc": f"{SITE_URL}{PATH}/{uat}", "lastmod": day})
    return out


def register(app, categories=None):
    app.config.setdefault("KP_CATEGORIES", categories or {})
    app.register_blueprint(bp)
