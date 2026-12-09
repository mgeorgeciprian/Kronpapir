"""Piața imobiliară în Brașov: comunicatele lunare ANCPI (vânzări, ipoteci, bunuri viitoare).

Datele vin din data/business/ancpi/history.json, scris de `python -m sources.ancpi`.
ANCPI publică doar totalurile naționale și primele/ultimele trei județe și reședințe de județ;
cifra Brașovului lipsește în lunile în care nu e în aceste liste și rămâne lipsă (nu o estimăm).
"""
import json
import threading
from pathlib import Path

from flask import Blueprint, current_app, render_template

from editorial.presentation import SITE_URL
from web import charts
from web.business import HUB_PATH, MONTHS, fmt_int

PATH = HUB_PATH + "/imobiliare"
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "business" / "ancpi"
SOURCE_PAGE = "https://www.ancpi.ro/media/"
MIN_POINTS = 3  # sub atâtea luni cu date nu desenăm graficul

bp = Blueprint("imobiliare", __name__)
_cache = {"key": None, "data": {}}
_lock = threading.Lock()


def data_dir():
    return Path(current_app.config.get("ANCPI_DIR") or DEFAULT_DIR)


def load_history(folder=None):
    path = Path(folder or data_dir()) / "history.json"
    try:
        st = path.stat()
    except FileNotFoundError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                _cache.update(key=key, data=json.loads(path.read_text(encoding="utf-8")))
            except ValueError:
                _cache.update(key=key, data={})
        return _cache["data"]


def month_name(period):
    """'2026-11' -> 'noiembrie 2026'."""
    return f"{MONTHS[int(period[5:7]) - 1]} {period[:4]}"


def signed(n):
    if n is None:
        return "–"
    return ("+" if n > 0 else "−" if n < 0 else "") + fmt_int(abs(n))


def series(hist, getter):
    return [(p, getter(e)) for p, e in sorted(hist.items())]


def brasov_rows(hist):
    """Lunile, de la cea mai nouă, cu ce a publicat ANCPI despre Brașov (None = nepublicat)."""
    rows = []
    for period, e in sorted(hist.items(), reverse=True):
        b = e.get("brasov") or {}
        top = [n for n, _ in (e.get("lists") or {}).get("resedinte_top") or []]
        rows.append({"period": period, "label": month_name(period), "url": e.get("source_url"),
                     "municipiu": b.get("municipiu_vanzari"), "judet": b.get("judet_vanzari"),
                     "ipoteci": b.get("judet_ipoteci"),
                     "loc_resedinte": top.index("Brașov") + 1 if "Brașov" in top else None,
                     "national": (e.get("national") or {}).get("vanzari")})
    return rows


def build(hist):
    """Contextul paginii. Fără istoric întoarce doar {'latest': None}."""
    if not hist:
        return {"latest": None}
    period = max(hist)
    latest = hist[period]
    nat_sales = series(hist, lambda e: (e.get("national") or {}).get("vanzari"))
    nat_mortg = series(hist, lambda e: (e.get("national") or {}).get("ipoteci"))
    bv_city = series(hist, lambda e: (e.get("brasov") or {}).get("municipiu_vanzari"))
    ctx = {"latest": latest, "period": period, "period_label": month_name(period),
           "rows": brasov_rows(hist), "months": len(hist), "first_label": month_name(min(hist)),
           "chart_sales": None, "chart_mortg": None, "chart_bv": None}

    def chart(points, title, what):
        have = [(m, v) for m, v in points if v is not None]
        if len(have) < MIN_POINTS:
            return None
        best = max(have, key=lambda p: p[1])
        missing = len(charts.fill_months(have)) - len(have)
        desc = (f"{what}, {charts.month_label(have[0][0])} – {charts.month_label(have[-1][0])}. "
                f"Ultima lună: {fmt_int(have[-1][1])}; cea mai mare valoare: {fmt_int(best[1])} în "
                f"{charts.month_label(best[0])}." + (f" {missing} luni fără date publicate." if missing else ""))
        return {"svg": charts.monthly_bars(have, title, desc, keep_gaps=True), "desc": desc}

    ctx["chart_sales"] = chart(nat_sales, "Imobile vândute pe lună, România", "Imobile vândute lunar în România")
    ctx["chart_mortg"] = chart(nat_mortg, "Ipoteci pe lună, România", "Ipoteci înscrise lunar în România")
    ctx["chart_bv"] = chart(bv_city, "Imobile vândute pe lună, municipiul Brașov",
                            "Imobile vândute lunar în municipiul Brașov, în lunile în care ANCPI a publicat cifra")
    return ctx


def dataset_jsonld(hist):
    period = max(hist)
    return {
        "@context": "https://schema.org", "@type": "Dataset",
        "name": "Tranzacții imobiliare și ipoteci: România și Brașov, lunar (ANCPI)",
        "description": ("Imobilele vândute și ipotecile înscrise lunar, după comunicatele ANCPI, cu cifrele "
                        "Brașovului din lunile în care ANCPI le-a publicat."),
        "url": SITE_URL + PATH,
        "spatialCoverage": {"@type": "Place", "name": "România; județul Brașov"},
        "temporalCoverage": f"{min(hist)}/{period}",
        "isBasedOn": SOURCE_PAGE,
        "creator": {"@type": "Organization", "name": "Agenția Națională de Cadastru și Publicitate Imobiliară",
                    "url": "https://www.ancpi.ro"},
        "publisher": {"@type": "NewsMediaOrganization", "name": "KronPapir", "url": SITE_URL},
        "dateModified": hist[period].get("fetched_at"),
        "variableMeasured": ["Imobile vândute", "Ipoteci", "Bunuri viitoare înscrise"],
    }


def breadcrumbs():
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": "Acasă", "item": SITE_URL + "/"},
        {"@type": "ListItem", "position": 2, "name": "Afaceri în Brașov", "item": SITE_URL + HUB_PATH},
        {"@type": "ListItem", "position": 3, "name": "Piața imobiliară", "item": SITE_URL + PATH},
    ]}


@bp.route(PATH)
def imobiliare():
    hist = load_history()
    ctx = build(hist)
    reports = []
    loader = current_app.config.get("KP_LOAD_ARTICLES")
    if loader:
        try:
            reports = [a for a in loader(all_types=True) if str(a.get("id", "")).startswith("ancpi-raport-")][:6]
        except Exception:  # lista de rapoarte e un bonus; pagina merge și fără ea
            reports = []
    jsonld = [breadcrumbs()] + ([dataset_jsonld(hist)] if hist else [])
    return render_template("imobiliare.html", hub_path=HUB_PATH, page_path=PATH, fmt_int=fmt_int,
                           signed=signed, month_name=month_name, reports=reports, jsonld=jsonld,
                           source_page=SOURCE_PAGE, hide_ticker=True, article_href=article_href,
                           categories=current_app.config.get("KP_CATEGORIES", {}), **ctx)


def article_href(article):
    """Linkul articolului, cu filtrul site-ului dacă există (în teste nu există)."""
    f = current_app.jinja_env.filters.get("article_url")
    return f(article) if f else f"/articol/{article.get('id')}"


def sitemap_entry():
    hist = load_history()
    if not hist:
        return None
    return {"loc": SITE_URL + PATH, "lastmod": (hist[max(hist)].get("fetched_at") or "")[:10] or None}


def register(app, load_articles=None):
    if load_articles is not None:
        app.config.setdefault("KP_LOAD_ARTICLES", load_articles)
    app.register_blueprint(bp)
