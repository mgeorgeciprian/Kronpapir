"""Posturi la stat în județul Brașov: concursurile din instituțiile publice (posturi.gov.ro).

Datele vin din data/jobs/posturi_gov_brasov.json, scris de `python -m sources.posturi_gov`.
Pagina principală e un tab al secțiunii de locuri de muncă; fiecare concurs are pagina lui cu
JobPosting (schema.org) construit doar din câmpurile pe care le avem. Ce lipsește nu apare.
"""
import json
import math
import threading
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for

from editorial.presentation import SITE_URL
from web.jobs import HUB_PATH, MONTHS, freshness, ro_count

TZ = ZoneInfo("Europe/Bucharest")
PATH = HUB_PATH + "/posturi-la-stat"
DEFAULT_STORE = Path(__file__).resolve().parent.parent / "data" / "jobs" / "posturi_gov_brasov.json"
PER_PAGE = 30
SOURCE_NAME = "posturi.gov.ro"

bp = Blueprint("posturi", __name__)
_cache = {"key": None, "data": None}
_lock = threading.Lock()


def store_file():
    return Path(current_app.config.get("POSTURI_STORE") or DEFAULT_STORE)


def load_store(path=None):
    path = Path(path or store_file())
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"jobs": {}, "fetched_at": None}
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _lock:
        if _cache["key"] != key:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                data = {"jobs": {}, "fetched_at": None}
            _cache.update(key=key, data=data)
        return _cache["data"]


def today_iso():
    return datetime.now(TZ).date().isoformat()


def end_date(job):
    """Până când e util anunțul: termenul de depunere; fără el, termenul afișat de portal."""
    return job.get("deadline") or job.get("portal_deadline")


def is_open(job, today=None):
    """Înscrieri deschise: anunțul e încă pe portal și termenul de depunere nu a trecut."""
    today = today or today_iso()
    return bool(job.get("active")) and bool(end_date(job)) and end_date(job) >= today


def in_progress(job, today=None):
    """Înscrierile s-au încheiat, dar concursul nu (termenul portalului nu a trecut)."""
    today = today or today_iso()
    return (bool(job.get("active")) and not is_open(job, today) and bool(job.get("portal_deadline"))
            and job["portal_deadline"] >= today)


def groups(store, today=None):
    today = today or today_iso()
    jobs = list((store.get("jobs") or {}).values())
    opened = sorted([j for j in jobs if is_open(j, today)], key=lambda j: (end_date(j), j.get("title") or ""))
    running = sorted([j for j in jobs if in_progress(j, today)], key=lambda j: j.get("exam_date") or j.get("portal_deadline") or "")
    return opened, running


def fmt_date(iso):
    if not iso:
        return None
    try:
        d = date.fromisoformat(iso[:10])
    except ValueError:
        return None
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def days_left(iso, today=None):
    if not iso:
        return None
    today = date.fromisoformat(today or today_iso())
    return (date.fromisoformat(iso[:10]) - today).days


def job_path(job):
    return f"{PATH}/{job['slug']}"


def job_url(job):
    return SITE_URL + job_path(job)


def place(job):
    return job.get("locality") or "județul Brașov"


def details(job):
    rows = [
        ("Instituția", job.get("institution")),
        ("Localitatea", job.get("locality")),
        ("Tipul funcției", job.get("category")),
        ("Nivelul", job.get("level")),
        ("Durata", job.get("job_type")),
        ("Posturi", ro_count(job["positions"], "post", "posturi") if job.get("positions") else None),
        ("Termen de depunere a dosarelor", fmt_date(job.get("deadline"))),
        (f"Data probei ({job['exam_kind']})" if job.get("exam_kind") else "Data primei probe", fmt_date(job.get("exam_date"))),
        ("Publicat pe posturi.gov.ro", fmt_date(job.get("date_posted"))),
        ("Termenul anunțului pe portal", fmt_date(job.get("portal_deadline"))),
    ]
    return [(k, v) for k, v in rows if v]


def lead(job):
    who = job.get("institution") or "O instituție publică din județul Brașov"
    title = job.get("title") or "un post"
    s = f"{who} organizează concurs pentru {title[0].lower() + title[1:] if title else 'un post'}"
    if job.get("locality"):
        s += f", în {job['locality']}"
    if job.get("positions"):
        s += f" ({ro_count(job['positions'], 'post', 'posturi')})"
    s += "."
    if job.get("deadline"):
        s += f" Dosarele se depun până pe {fmt_date(job['deadline'])}."
    if job.get("exam_date"):
        s += f" {(job.get('exam_kind') or 'Prima probă').capitalize()} e programat{'ă' if (job.get('exam_kind') or '').startswith('proba') else ''} pe {fmt_date(job['exam_date'])}."
    return s


def jobposting_jsonld(job):
    """JobPosting doar cu ce avem din sursă. Fără salariu (nu îl avem structurat)."""
    address = {"@type": "PostalAddress", "addressRegion": "Brașov", "addressCountry": "RO"}
    if job.get("locality"):
        address["addressLocality"] = job["locality"]
    desc = [f"<p>{escape(lead(job))}</p>", "<ul>"]
    desc += [f"<li>{escape(k)}: {escape(str(v))}</li>" for k, v in details(job)]
    desc.append(f"</ul><p>Anunțul oficial: {escape(job.get('source_url') or '')}</p>")
    data = {
        "@context": "https://schema.org", "@type": "JobPosting",
        "title": job["title"], "description": "".join(desc),
        "identifier": {"@type": "PropertyValue", "name": SOURCE_NAME, "value": str(job["id"])},
        "datePosted": job.get("date_posted") or (job.get("first_seen") or "")[:10],
        "hiringOrganization": {"@type": "Organization", "name": job.get("institution") or "Instituție publică"},
        "jobLocation": {"@type": "Place", "address": address},
        "directApply": False, "url": job_url(job), "inLanguage": "ro-RO",
    }
    if end_date(job):
        d = date.fromisoformat(end_date(job))
        data["validThrough"] = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=TZ).isoformat()
    if job.get("job_type") and job["job_type"].lower().startswith("temporar"):
        data["employmentType"] = "TEMPORARY"
    if job.get("positions"):
        data["totalJobOpenings"] = job["positions"]
    return data


def breadcrumbs(job=None):
    items = [{"@type": "ListItem", "position": 1, "name": "Acasă", "item": f"{SITE_URL}/"},
             {"@type": "ListItem", "position": 2, "name": "Locuri de muncă Brașov", "item": SITE_URL + HUB_PATH},
             {"@type": "ListItem", "position": 3, "name": "Posturi la stat", "item": SITE_URL + PATH}]
    if job:
        items.append({"@type": "ListItem", "position": 4, "name": job["title"], "item": job_url(job)})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}


def facet(jobs, field):
    out = {}
    for j in jobs:
        if j.get(field):
            out[j[field]] = out.get(j[field], 0) + 1
    return sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))


def _ctx():
    return {"categories": current_app.config.get("KP_CATEGORIES", {}), "hub_path": HUB_PATH, "page_path": PATH}


@bp.route(PATH)
def landing():
    store = load_store()
    opened, running = groups(store)
    loc = (request.args.get("loc") or "").strip()
    cat = (request.args.get("tip") or "").strip()
    q = (request.args.get("q") or "").strip()

    def keep(j):
        if loc and j.get("locality") != loc:
            return False
        if cat and j.get("category") != cat:
            return False
        if q and q.lower() not in " ".join(str(j.get(k) or "") for k in ("title", "institution", "locality")).lower():
            return False
        return True
    shown = [j for j in opened if keep(j)]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    total_pages = max(1, math.ceil(len(shown) / PER_PAGE))
    page = min(page, total_pages)
    filtered = bool(loc or cat or q)
    updated, stale = freshness(store)
    now = datetime.now(TZ)
    itemlist = {"@context": "https://schema.org", "@type": "ItemList", "name": "Posturi la stat în județul Brașov",
                "numberOfItems": len(opened),
                "itemListElement": [{"@type": "ListItem", "position": i + 1, "url": job_url(j)}
                                    for i, j in enumerate(opened[:PER_PAGE])]}

    def page_url(p):
        args = {k: v for k, v in request.args.items() if k != "page"}
        if p > 1:
            args["page"] = p
        return url_for("posturi.landing", **args)
    return render_template(
        "posturi_stat.html", jobs=shown[(page - 1) * PER_PAGE: page * PER_PAGE], total=len(shown),
        total_open=len(opened), running=running[:30], n_running=len(running),
        positions=sum(j.get("positions") or 0 for j in opened),
        localities=facet(opened, "locality"), cats=facet(opened, "category"),
        loc=loc, cat=cat, q=q, filtered=filtered, page=page, total_pages=total_pages, page_url=page_url,
        updated=updated, stale=stale, month=f"{MONTHS[now.month - 1]} {now.year}",
        indexable=not filtered and page == 1 and bool(opened), canonical=SITE_URL + PATH,
        source_url=store.get("source_url") or "https://posturi.gov.ro/judet/brasov/",
        jsonld=[breadcrumbs(), itemlist], fmt_date=fmt_date, days_left=days_left, job_path=job_path, place=place,
        **_ctx())


@bp.route(PATH + "/<slug>")
def detail(slug):
    head = slug.split("-", 1)[0]
    job = (load_store().get("jobs") or {}).get(head)
    if not head.isdigit() or not job:
        abort(404)
    if slug != job["slug"]:
        return redirect(job_path(job), code=301)
    active = is_open(job) or in_progress(job)
    opened, _ = groups(load_store())
    related = [j for j in opened if j["id"] != job["id"] and (
        (job.get("institution") and j.get("institution") == job.get("institution")) or
        (job.get("locality") and j.get("locality") == job.get("locality")))][:6]
    html = render_template(
        "posturi_detail.html", job=job, active=active, open_now=is_open(job), rows=details(job), lead=lead(job),
        canonical=job_url(job), related=related, fmt_date=fmt_date, job_path=job_path, place=place,
        jsonld=[jobposting_jsonld(job), breadcrumbs(job)] if is_open(job) else [breadcrumbs(job)],
        **_ctx())
    return (html, 200) if active else (html, 410)


def sitemap_entries():
    store = load_store()
    opened, _ = groups(store)
    if not opened:
        return []
    lastmod = (store.get("fetched_at") or today_iso())[:10]
    out = [{"loc": SITE_URL + PATH, "lastmod": lastmod}]
    out += [{"loc": job_url(j), "lastmod": (j.get("date_posted") or lastmod)[:10]} for j in opened]
    return out


def register(app, categories=None):
    app.config.setdefault("KP_CATEGORIES", categories or {})
    app.register_blueprint(bp)
