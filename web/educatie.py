"""Educație Brașov: rezultatele la Bacalaureat și Evaluarea Națională, pe județ și pe licee/școli.

Datele vin de la `python -m sources.edu_rezultate` (data/educatie/<bac|en>/). Doar totaluri; nicio
pagină nu arată candidați. O pagină există doar când avem date pentru ea (altfel 404), iar școlile
cu prea puțini candidați nu au pagină.
"""
import json
import re
from pathlib import Path

from flask import Blueprint, abort, current_app, render_template

from editorial.presentation import SITE_URL
from web import charts
from web.business_reports import de

ROOT = "/educatie-brasov"
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "educatie"
EXAMS = {  # slug în URL -> (cheie în date, nume)
    "bac": ("bac", "Bacalaureat"),
    "evaluare-nationala": ("en", "Evaluarea Națională"),
}
BAC_CATEGORIES = [("toti", "Toți candidații"), ("curenta", "Promoția curentă"),
                  ("curenta-teoretica", "Promoția curentă, filiera teoretică"),
                  ("curenta-tehnologica", "Promoția curentă, filiera tehnologică"),
                  ("curenta-vocationala", "Promoția curentă, filiera vocațională")]
EN_SECTIONS = [("media", "Media generală"), ("romana", "Limba română"), ("matematica", "Matematică")]

bp = Blueprint("educatie", __name__)


def data_dir():
    return Path(current_app.config.get("EDU_DIR") or DEFAULT_DIR)


def _load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def years(folder, prefix=""):
    pat = re.compile(rf"^{prefix}(\d{{4}})\.json$")
    return sorted((int(m.group(1)) for p in Path(folder).glob("*.json") if (m := pat.match(p.name))), reverse=True)


def load_exam(key, folder=None):
    """{'county': date pe județ (ultimul an), 'county_prev': anul dinainte, 'schools': ultimul an pe școli}."""
    folder = Path(folder or data_dir()) / key
    cy, sy = years(folder, "judet-"), years(folder)
    return {"county": _load(folder / f"judet-{cy[0]}.json") if cy else None,
            "county_prev": _load(folder / f"judet-{cy[1]}.json") if len(cy) > 1 else None,
            "schools": _load(folder / f"{sy[0]}.json") if sy else None}


def pct(v):
    return "–" if v is None else f"{v:.1f}".replace(".", ",") + "%"


def num(v):
    return "–" if v is None else f"{v:,}".replace(",", ".")


def dist_chart(rows, title, desc):
    items = [(label, n, False) for label, n in rows]
    return charts.hbars(items, title, desc, label_w=110, fmt=num)


def _crumbs(*items):
    out = [{"@type": "ListItem", "position": 1, "name": "Acasă", "item": SITE_URL + "/"}]
    for i, (name, path) in enumerate(items, 2):
        out.append({"@type": "ListItem", "position": i, "name": name, "item": SITE_URL + path})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": out}


def _dataset(name, path, year, source):
    return {"@context": "https://schema.org", "@type": "Dataset", "name": name, "url": SITE_URL + path,
            "description": f"{name}: candidați, promovați și rata de promovare, doar totaluri (fără date despre candidați).",
            "spatialCoverage": {"@type": "Place", "name": "Județul Brașov, România"},
            "temporalCoverage": str(year), "isBasedOn": source,
            "creator": {"@type": "Organization", "name": "Ministerul Educației", "url": "https://www.edu.ro"},
            "publisher": {"@type": "NewsMediaOrganization", "name": "KronPapir", "url": SITE_URL}}


def _ctx():
    return {"pct": pct, "num": num, "de": de, "root": ROOT, "hide_ticker": True,
            "categories": current_app.config.get("KP_CATEGORIES", {})}


@bp.route(ROOT + "/<exam_slug>")
def exam_page(exam_slug):
    if exam_slug not in EXAMS:
        abort(404)
    key, name = EXAMS[exam_slug]
    d = load_exam(key)
    if not d["county"] and not d["schools"]:
        abort(404)
    path = f"{ROOT}/{exam_slug}"
    c = d["county"]
    rows, chart = [], None
    if c:
        if key == "bac":
            prev = (d["county_prev"] or {}).get("tables") or {}
            for k, label in BAC_CATEGORIES:
                t = c["tables"].get(k)
                if t:
                    rows.append({"label": label, "inscrisi": t["inscrisi"], "prezenti": t["prezenti"],
                                 "promovati": t["promovati"], "rata": t["rata"], "rata_prev": t.get("rata_an_anterior"),
                                 "prev_year": c["year"] - 1})
            main = c["tables"].get("toti")
            if main:
                chart = dist_chart(main["distributie"], f"Candidații promovați după medie, Bacalaureat {c['year']}, județul Brașov",
                                   "; ".join(f"{b}: {num(n)}" for b, n in main["distributie"]))
        else:
            for k, label in EN_SECTIONS:
                t = c["tables"].get(k)
                if t:
                    rows.append({"label": label, "inscrisi": t["inscrisi"], "prezenti": t["evaluati"],
                                 "promovati": t["peste_5"], "rata": t["rata"]})
            main = c["tables"].get("media")
            if main:
                chart = dist_chart(main["distributie"], f"Elevii după media la Evaluarea Națională {c['year']}, județul Brașov",
                                   "; ".join(f"{b}: {num(n)}" for b, n in main["distributie"]))
    year = (c or d["schools"])["year"]
    source = (c or d["schools"]).get("source_url") or "https://www.edu.ro"
    jsonld = [_crumbs(("Educație Brașov", path), (name, path)),
              _dataset(f"Rezultatele la {name} {year} în județul Brașov", path, year, source)]
    return render_template("educatie_exam.html", exam_slug=exam_slug, exam_key=key, exam_name=name, d=d, rows=rows,
                           chart=chart, year=year, page_path=path, jsonld=jsonld, **_ctx())


@bp.route(ROOT + "/<exam_slug>/<school_slug>")
def school_page(exam_slug, school_slug):
    if exam_slug not in EXAMS:
        abort(404)
    key, name = EXAMS[exam_slug]
    data = load_exam(key)["schools"]
    if not data:
        abort(404)
    school = next((s for s in data["schools"] if s["slug"] == school_slug and not s.get("suppressed")), None)
    if not school:
        abort(404)
    path = f"{ROOT}/{exam_slug}/{school_slug}"
    county = data["county"]
    chart = dist_chart(school["distributie"], f"Candidații după medie, {school['name']}, {name} {data['year']}",
                       "; ".join(f"{b}: {num(n)}" for b, n in school["distributie"]))
    jsonld = [_crumbs(("Educație Brașov", f"{ROOT}/{exam_slug}"), (name, f"{ROOT}/{exam_slug}"), (school["name"], path)),
              _dataset(f"{school['name']}: rezultatele la {name} {data['year']}", path, data["year"],
                       data.get("source_url") or "https://data.gov.ro")]
    return render_template("educatie_school.html", exam_slug=exam_slug, exam_name=name, s=school, data=data,
                           county=county, chart=chart, page_path=path, jsonld=jsonld, **_ctx())


def sitemap_entries():
    """Paginile cu date (examene și școli cu cifre)."""
    out = []
    folder = data_dir()
    for slug, (key, _) in EXAMS.items():
        d = load_exam(key, folder)
        if not d["county"] and not d["schools"]:
            continue
        out.append({"loc": f"{SITE_URL}{ROOT}/{slug}", "lastmod": None})
        for s in (d["schools"] or {}).get("schools", []):
            if not s.get("suppressed"):
                out.append({"loc": f"{SITE_URL}{ROOT}/{slug}/{s['slug']}", "lastmod": None})
    return out


def register(app):
    app.register_blueprint(bp)
