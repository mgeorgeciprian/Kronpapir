"""Iarna în Brașov: hub-ul /iarna-brasov și cele trei pagini (pârtii, avertizări ANM, drumuri).

Datele vin din data/iarna/status.json și data/iarna/arhiva.json, scrise de `python -m sources.iarna`.
Regula paginii: nu arătăm date vechi ca și cum ar fi actuale. Fiecare bloc are pragul lui
(`STALE`); peste prag blocul spune că nu avem date proaspete și trimite la sursa oficială.
În afara sezonului (16 aprilie – 14 noiembrie) blocul de pârtii spune că sezonul s-a încheiat.
Cu IARNA_ANM=off (implicit) nu afișăm nimic de la ANM: nici avertizări, nici strat de zăpadă; pagina
de avertizări dă 404 și iese din sitemap, iar hub-ul trimite la meteoromania.ro într-un singur rând.
"""
import json
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, render_template

from editorial.presentation import SITE_NAME, SITE_URL
from sources.iarna import anm_enabled
from sources.iarna import autobuz
from sources.iarna import meteoalarm

TZ = ZoneInfo("Europe/Bucharest")
HUB_PATH = "/iarna-brasov"
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "iarna"

# Cât timp e „proaspătă” fiecare sursă (scraperul rulează la 3 ore; o rulare ratată e tolerată).
STALE = {
    "anm": timedelta(hours=6),
    "anm_nowcasting": timedelta(hours=6),
    "trafic": timedelta(hours=6),
    "poiana": timedelta(hours=12),
    "anm_statii": timedelta(hours=12),
    # MeteoAlarm cere întârziere sub 10 minute; cronul rulează la 3 minute, deci tolerăm o rulare ratată
    "meteoalarm": timedelta(minutes=8),
    # orarul RAT se schimbă rar; îl citim de câteva ori pe zi și îl arătăm până la 3 zile de la ultima citire
    "autobuz": timedelta(days=3),
}
BUS_NEXT = 4                            # câte plecări arătăm la „următoarele”
ROAD_ACTIVE_FOR = timedelta(hours=24)   # „Activ” la Poliție, dar mai vechi de 24 h: nu-l mai dăm ca actual
RECENT_ARCHIVE_DAYS = 7
SEASON_START = (11, 15)                 # sezonul de iarnă: 15 noiembrie – 15 aprilie
SEASON_END = (4, 15)

MONTHS = ["ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie", "august",
          "septembrie", "octombrie", "noiembrie", "decembrie"]

PAGES = {
    "partii": {
        "slug": "partii-poiana-brasov",
        "h1": "Pârtii și instalații deschise în Poiana Brașov",
        "title": "Pârtii deschise Poiana Brașov azi: instalații și zăpadă",
        "description": "Ce instalații de schi funcționează azi în Poiana Brașov (telecabine, telescaune, teleschiuri), cu orar, după operator, și stratul de zăpadă măsurat de ANM la Predeal, Brașov și Vârful Omu.",
    },
    "avertizari": {
        "slug": "avertizari-meteo",
        "h1": "Avertizări meteo ANM pentru județul Brașov",
        "title": "Cod galben, portocaliu sau roșu în Brașov: avertizări ANM",
        "description": "Avertizările meteorologice ANM valabile acum pentru județul Brașov, cu textul oficial întreg, ora emiterii, codul și intervalul, prin MeteoAlarm. Actualizat la câteva minute.",
    },
    "drumuri": {
        "slug": "drumuri",
        "h1": "Drumuri închise și trafic îngreunat în județul Brașov",
        "title": "Drumuri închise în Brașov: DN1, DN1A, DN73, Transfăgărășan",
        "description": "Drumurile din județul Brașov cu circulație oprită sau îngreunată, după Centrul INFOTRAFIC al Poliției Române, cu ora anunțului și link la fiecare comunicat.",
    },
    "autobuz": {
        "slug": "autobuz-20-poiana-brasov",
        "h1": "Autobuzul 20 spre Poiana Brașov: program și următoarele plecări",
        "title": "Autobuz 20 Poiana Brașov: program RAT de la Livada Poștei",
        "description": "Programul autobuzului 20 RAT Brașov între Livada Poștei și Poiana Brașov, în zilele lucrătoare și în weekend, cu următoarele plecări din ambele capete. După afișajul oficial RAT.",
    },
}

# Fără ANM (IARNA_ANM=off): textele nu mai promit avertizări sau strat de zăpadă.
PARTII_OFF = {
    "title": "Pârtii deschise Poiana Brașov azi: instalații și orar",
    "description": "Ce instalații de schi funcționează azi în Poiana Brașov (telecabine, telescaune, teleschiuri), cu orar și altitudine, după site-ul operatorului. Actualizat de mai multe ori pe zi.",
}
HUB_DESCRIPTION_OFF = ("Iarna în județul Brașov: ce instalații de schi funcționează în Poiana Brașov, ce drumuri "
                       "sunt închise sau îngreunate și când pleacă autobuzul 20 spre Poiana, din surse oficiale, cu ora actualizării.")
HUB_TITLE = {True: "Iarna în Brașov: pârtii, avertizări meteo, drumuri",
             False: "Iarna în Brașov: pârtii Poiana Brașov și drumuri închise"}


def warnings_on():
    """Avertizările vin prin MeteoAlarm (implicit pornit) sau direct de la ANM (IARNA_ANM=on)."""
    return meteoalarm.enabled() or anm_enabled()


def pages():
    """Paginile active: fără nicio sursă de avertizări nu există pagina lor; fără ANM pagina de pârtii
    nu promite stratul de zăpadă (el vine doar de la stațiile ANM)."""
    out = {k: dict(p) for k, p in PAGES.items()
           if (k != "avertizari" or warnings_on()) and (k != "autobuz" or autobuz.enabled())}
    if not anm_enabled():
        out["partii"].update(PARTII_OFF)
    return out


def hub_description():
    return HUB_DESCRIPTION if warnings_on() else HUB_DESCRIPTION_OFF


bp = Blueprint("iarna", __name__)
_cache = {}
_lock = threading.Lock()


# ---------- date ----------

def data_dir():
    return Path(current_app.config.get("IARNA_DATA_DIR") or DEFAULT_DIR)


def _read(path, default):
    """Citește fișierul o singură dată pe versiune (cheie: mtime + mărime)."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return default
    key = (st.st_mtime_ns, st.st_size)
    with _lock:
        hit = _cache.get(str(path))
        if hit and hit[0] == key:
            return hit[1]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            current_app.logger.error("%s nu e JSON valid", path)
            data = default
        _cache[str(path)] = (key, data)
        return data


def load_status():
    return _read(data_dir() / "status.json", {})


def load_archive():
    return _read(data_dir() / "arhiva.json", {})


def now_local():
    return datetime.now(TZ)


def _local(iso):
    """Ora României, fără fus, ca să comparăm cu orele din surse."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return dt.astimezone(TZ).replace(tzinfo=None) if dt.tzinfo else dt


def in_season(day):
    md = (day.month, day.day)
    return md >= SEASON_START or md <= SEASON_END


def fmt_dt(iso):
    """„9 decembrie 2026, 19:06”."""
    dt = _local(iso)
    if not dt:
        return None
    return f"{dt.day} {MONTHS[dt.month - 1]} {dt.year}, {dt:%H:%M}"


def fmt_day(iso):
    dt = _local(iso)
    return f"{dt.day} {MONTHS[dt.month - 1]}" if dt else None


def source_state(status, key, now):
    """{name, url, fetched_at, updated (text), fresh, error} pentru o sursă."""
    src = dict((status.get("sources") or {}).get(key) or {})
    fetched = _local(src.get("fetched_at"))
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    src["fresh"] = bool(fetched and local_now - fetched <= STALE[key])
    src["updated"] = fmt_dt(src.get("fetched_at"))
    return src


# ---------- blocuri ----------

def load_meteoalarm():
    return _read(data_dir() / "meteoalarm.json", {})


def meteoalarm_block(state, now):
    """Avertizările MeteoAlarm: doar dacă ultima citire reușită e mai nouă de STALE (termenii cer <10 min)."""
    src = source_state({"sources": {"meteoalarm": state.get("source") or {}}}, "meteoalarm", now)
    src.setdefault("name", meteoalarm.SOURCE)
    src.setdefault("url", meteoalarm.METEOALARM_URL)
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    items = []
    if src["fresh"]:
        for w in state.get("warnings") or []:
            end = _local(w.get("expires"))
            if not (end and end <= local_now):
                items.append(w)
    ended = sorted((state.get("ended") or {}).values(), key=lambda w: w.get("expires") or "", reverse=True)
    top = max((w.get("code") for w in items), key=lambda c: {"galben": 1, "portocaliu": 2, "roșu": 3}.get(c, 0),
              default=None)
    return {"via": "meteoalarm", "source": src, "items": items, "national": [], "ended": ended[:20], "top": top,
            "disclaimer_en": meteoalarm.DISCLAIMER_EN, "disclaimer_ro": meteoalarm.DISCLAIMER_RO,
            "meteoalarm_url": meteoalarm.METEOALARM_URL}


def warnings_block(status, archive, now):
    src = source_state(status, "anm", now)
    nowc = source_state(status, "anm_nowcasting", now)
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    items, national = [], []
    if src["fresh"]:
        for w in status.get("warnings") or []:
            if w.get("source_url", "").endswith("nowcasting-xml.php") and not nowc["fresh"]:
                continue
            end = _local(w.get("expires"))
            if end and end <= local_now:
                continue
            (national if w.get("scope") == "național" else items).append(w)
    cutoff = (now.date() - timedelta(days=RECENT_ARCHIVE_DAYS)).isoformat()
    ended = [w for w in (archive.get("warnings") or {}).values()
             if w.get("scope") != "național" and (w.get("archived_at") or "") >= cutoff]
    ended.sort(key=lambda w: w.get("expires") or "", reverse=True)
    top = max((w.get("code") for w in items), key=lambda c: {"galben": 1, "portocaliu": 2, "roșu": 3}.get(c, 0),
              default=None)
    return {"source": src, "items": items, "national": national, "ended": ended[:20], "top": top}


def roads_block(status, archive, now):
    src = source_state(status, "trafic", now)
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    active, recent = [], []
    if src["fresh"]:
        for r in status.get("roads") or []:
            pub = _local(r.get("published"))
            if r.get("status") == "activ" and pub and local_now - pub <= ROAD_ACTIVE_FOR:
                active.append(r)
            else:
                recent.append(r)
    cutoff = (now.date() - timedelta(days=RECENT_ARCHIVE_DAYS)).isoformat()
    older = [r for r in (archive.get("roads") or {}).values() if (r.get("published") or "")[:10] >= cutoff]
    older.sort(key=lambda r: r.get("published") or "", reverse=True)
    return {"source": src, "active": active, "recent": recent, "older": older[:20]}


def ski_block(status, now):
    season = in_season(now.date())
    lifts_src = source_state(status, "poiana", now)
    snow_src = source_state(status, "anm_statii", now)
    lifts = (status.get("lifts") or []) if season and lifts_src["fresh"] else []
    snow = [s for s in (status.get("snow") or []) if s.get("snow_cm") is not None] \
        if season and snow_src["fresh"] else []
    return {
        "season": season,
        "source": lifts_src,
        "snow_source": snow_src,
        "lifts": lifts,
        "open": [l for l in lifts if l.get("status") == "deschis"],
        "snow": snow,
    }


def load_bus():
    return _read(data_dir() / "autobuz.json", {})


def _day_type(day):
    return "weekend" if day.weekday() >= 5 else "lucru"


def bus_block(state, now):
    """Orarul liniei 20 din cele două capete și următoarele plecări (ora României).
    Orarul vechi de peste STALE nu îl mai dăm ca valabil: trimitem la ratbv.ro."""
    src = source_state({"sources": {"autobuz": state.get("source") or {}}}, "autobuz", now)
    src.setdefault("name", autobuz.SOURCE)
    src.setdefault("url", autobuz.LINE_URL)
    local_now = now.astimezone(TZ).replace(tzinfo=None)
    today = _day_type(local_now.date())
    tomorrow = _day_type(local_now.date() + timedelta(days=1))
    hm = local_now.strftime("%H:%M")
    dirs = []
    if src["fresh"]:
        for key in ("spre_poiana", "spre_oras"):
            d = (state.get("directions") or {}).get(key)
            if not d:
                continue
            times = (d.get("days") or {}).get(today) or []
            upcoming = []
            for t in times:
                if t > hm:
                    h, m = map(int, t.split(":"))
                    mins = h * 60 + m - (local_now.hour * 60 + local_now.minute)
                    upcoming.append({"time": t, "in_min": mins})
                if len(upcoming) == BUS_NEXT:
                    break
            first_tomorrow = ((d.get("days") or {}).get(tomorrow) or [None])[0]
            by_hour = {}
            for kind in ("lucru", "weekend"):
                for t in (d.get("days") or {}).get(kind) or []:
                    by_hour.setdefault(t[:2], {"lucru": [], "weekend": []})[kind].append(t[3:])
            dirs.append(dict(d, key=key, next=upcoming, first_tomorrow=first_tomorrow,
                             hours=sorted(by_hour.items())))
    valid = next((d.get("valid_from") for d in dirs if d.get("valid_from")), None)
    return {"source": src, "directions": dirs, "today": today, "stops": state.get("stops") or [],
            "today_label": "zi lucrătoare" if today == "lucru" else "weekend",
            "valid_from": fmt_day(valid) + " " + valid[:4] if valid else None,
            "pdf_url": next((d.get("pdf_url") for d in dirs if d.get("pdf_url")), None),
            "note": next((d.get("note") for d in dirs if d.get("note")), None),
            "line_url": autobuz.LINE_URL}


def view(now=None):
    now = now or now_local()
    status, archive = load_status(), load_archive()
    anm_on = anm_enabled()
    ski = ski_block(status, now)
    if not anm_on:
        ski.update(snow=[], snow_source=None)
    if meteoalarm.enabled():
        warnings = meteoalarm_block(load_meteoalarm(), now)
    else:
        warnings = warnings_block(status, archive, now) if anm_on else None
    bus_state = load_bus() if autobuz.enabled() else {}
    # fără nicio citire a orarului (sursa încă nerulată) blocul lipsește, ca atunci când e oprit
    bus = bus_block(bus_state, now) if bus_state.get("directions") else None
    return {
        "anm_on": anm_on,
        "warnings": warnings,
        "roads": roads_block(status, archive, now),
        "ski": ski,
        "bus": bus,
        "updated": fmt_dt(status.get("updated")),
        "updated_iso": status.get("updated"),
        "has_data": bool(status) or bool(warnings and warnings["source"].get("fetched_at"))
                    or bool(bus and bus["source"].get("fetched_at")),
        "today": f"{now.day} {MONTHS[now.month - 1]} {now.year}",
    }


# ---------- SEO ----------

def page_url(kind=None):
    return SITE_URL + HUB_PATH + (f"/{PAGES[kind]['slug']}" if kind else "")


def breadcrumbs(kind=None):
    items = [{"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE_URL + "/"},
             {"@type": "ListItem", "position": 2, "name": "Iarna în Brașov", "item": page_url()}]
    if kind:
        items.append({"@type": "ListItem", "position": 3, "name": pages()[kind]["h1"], "item": page_url(kind)})
    return {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": items}


def _iso_tz(value):
    dt = _local(value)
    return dt.replace(tzinfo=TZ).isoformat() if dt else None


def jsonld(v, kind=None):
    """WebPage + BreadcrumbList; avertizările și drumurile ca SpecialAnnouncement; Poiana ca SkiResort."""
    meta = pages()[kind] if kind else {"title": "Iarna în Brașov", "description": hub_description()}
    page = {"@context": "https://schema.org", "@type": "WebPage", "name": meta["title"],
            "description": meta["description"], "url": page_url(kind), "inLanguage": "ro",
            "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": SITE_URL}}
    if v["updated_iso"]:
        page["dateModified"] = v["updated_iso"]
    out = [page, breadcrumbs(kind)]
    area = {"@type": "AdministrativeArea", "name": "Județul Brașov"}
    if kind in (None, "avertizari") and v.get("warnings"):
        for w in v["warnings"]["items"]:
            name = f"{w.get('type_name') or 'Avertizare'}" + (f": cod {w['code']}" if w.get("code") else "")
            if w.get("original_text"):
                name += f" ({w.get('sender') or 'ANM'})"
            ann = {"@context": "https://schema.org", "@type": "SpecialAnnouncement", "name": name,
                   "url": w.get("link"),
                   "spatialCoverage": area, "datePosted": _iso_tz(w.get("issued")),
                   "expires": _iso_tz(w.get("expires"))}
            if w.get("original_text"):
                ann["text"] = w["original_text"]
            elif w.get("phenomena"):
                ann["text"] = ", ".join(w["phenomena"]) + (f"; {', '.join(w['areas'])}" if w.get("areas") else "")
            out.append({k: val for k, val in ann.items() if val})
    if kind in (None, "drumuri"):
        for r in v["roads"]["active"]:
            out.append({k: val for k, val in {
                "@context": "https://schema.org", "@type": "SpecialAnnouncement", "name": r["title"],
                "url": r["source_url"], "datePosted": _iso_tz(r.get("published")),
                "spatialCoverage": area, "text": r.get("summary")}.items() if val})
    if kind in (None, "partii"):
        resort = {"@context": "https://schema.org", "@type": "SkiResort", "name": "Poiana Brașov",
                  "address": {"@type": "PostalAddress", "addressLocality": "Brașov",
                              "addressRegion": "Județul Brașov", "addressCountry": "RO"},
                  "containedInPlace": area}
        if v["ski"]["lifts"]:
            resort["amenityFeature"] = [{"@type": "LocationFeatureSpecification", "name": l["name"],
                                         "value": l.get("status") == "deschis"} for l in v["ski"]["lifts"]]
        out.append(resort)
    return out


HUB_DESCRIPTION = ("Iarna în județul Brașov, într-o singură pagină: instalațiile deschise în Poiana Brașov, "
                   "avertizările ANM (cod galben, portocaliu, roșu), drumurile închise sau îngreunate "
                   "și programul autobuzului 20 spre Poiana, "
                   "din surse oficiale, cu ora actualizării.")


def sitemap_entries():
    """Pentru sitemap.xml: hub-ul și cele trei pagini."""
    try:
        updated = (load_status().get("updated") or "")[:10]
    except Exception:
        updated = ""
    lastmod = updated or date.today().isoformat()
    entries = [{"loc": page_url(), "lastmod": lastmod, "changefreq": "hourly", "priority": "0.8"}]
    for kind in pages():
        entries.append({"loc": page_url(kind), "lastmod": lastmod, "changefreq": "hourly", "priority": "0.7"})
    return entries


# ---------- rute ----------

def home_box(now=None):
    """Caseta de pe prima pagină, doar în sezon: autobuzul 20, instalațiile și avertizarea cea mai mare.
    Nu aruncă niciodată: prima pagină nu trebuie să cadă din cauza ei."""
    try:
        now = now or now_local()
        if not in_season(now.date()):
            return None
        v = view(now)
        return {"bus": v["bus"], "ski": v["ski"], "warnings": v["warnings"],
                "roads_active": len(v["roads"]["active"]) if v["roads"]["source"]["fresh"] else None,
                "hub_path": HUB_PATH, "bus_path": f"{HUB_PATH}/{PAGES['autobuz']['slug']}"}
    except Exception:
        current_app.logger.exception("caseta Iarna în Brașov de pe prima pagină")
        return None


def _render(kind=None):
    v = view()
    if kind == "autobuz" and v["bus"] is None:   # orarul încă necitit: pagina trimite la RAT
        v["bus"] = bus_block({}, now_local())
    meta = pages().get(kind) or {"title": HUB_TITLE[bool(v["warnings"])], "h1": "Iarna în Brașov",
                                 "description": hub_description()}
    return render_template(
        "iarna.html", v=v, kind=kind, meta=meta, pages=pages(), hub_path=HUB_PATH,
        canonical=page_url(kind), jsonld=jsonld(v, kind),
        categories=current_app.config.get("KP_CATEGORIES", {}),
    )


@bp.route(HUB_PATH)
def hub():
    return _render()


@bp.route(f"{HUB_PATH}/<slug>")
def section(slug):
    kind = next((k for k, p in pages().items() if p["slug"] == slug), None)
    if not kind:
        abort(404)
    return _render(kind)


def register(app, categories):
    app.config.setdefault("KP_CATEGORIES", categories)
    app.register_blueprint(bp)
    app.add_template_global(fmt_dt, "iarna_dt")
    app.add_template_global(fmt_day, "iarna_day")
