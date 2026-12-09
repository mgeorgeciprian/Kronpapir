"""Iarna în Brașov: parserele (ANM, INFOTRAFIC, Poiana), arhivarea, rularea și paginile.

Fără rețea: clientul HTTP e înlocuit cu unul fals, datele stau într-un folder temporar.
Run: python -m pytest tests/test_iarna.py -q
"""
import json
from datetime import date, datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from flask import Flask

import sources.iarna as iarna_src
from sources.http import FetchError
from sources.iarna import anm, infotrafic, poiana
from sources.iarna.client import IarnaClient, ssl_context
from web import iarna as iarna_web

TZ = ZoneInfo("Europe/Bucharest")


@pytest.fixture(autouse=True)
def anm_on(monkeypatch):
    """Testele vechi descriu modul cu ANM pornit și fără MeteoAlarm; cele noi îl schimbă."""
    monkeypatch.setenv("IARNA_ANM", "on")
    monkeypatch.setenv("IARNA_METEOALARM", "off")
NOW = datetime(2026, 12, 9, 17, 0, tzinfo=TZ)
ROOT = Path(__file__).resolve().parent.parent

MESAJ = escape(
    "<p>AVERTIZARE METEOROLOGICĂ</p><p><img src='galben.gif'/><strong>COD GALBEN</strong></p>"
    "<p><strong>Interval de valabilitate: 9 decembrie, ora 10 &ndash; 9 decembrie, ora 20<br/></strong>"
    "<strong>Fenomene vizate și zone afectate: conform textului și hărții</strong></p>"
    "<p>&Icirc;n estul Transilvaniei v&acirc;ntul va avea intensificări, cu viteze la rafală de 50...70 km/h.</p>"
    "<p><strong>COD PORTOCALIU</strong></p><p><strong>Interval de valabilitate: 9 decembrie, ora 12 &ndash; 9 decembrie, ora 20</strong>"
    "<strong>Fenomene vizate și zone afectate: viscol puternic în Carpații de Curbură</strong></p>"
    "<p>Va fi viscol puternic, cu rafale de 100...120 km/h, şi va ninge.</p>", quote=True)

WARNINGS_XML = f"""<?xml version="1.0"?>
<avertizari>
<avertizare tipMesaj="0" numeTipMesaj="Avertizare meteorologic&#x103;" dataAparitiei="2026-12-09T10:00"
  dataExpirarii="2026-12-09T20:00" culoare="1" fenomeneVizate="conform textelor;"
  intervalul="9 decembrie, ora 10 &#x2013; 9  decembrie, ora 20;" mesaj="{MESAJ}">
  <judet cod="CV" culoare="2" coordGis="x"/><judet cod="BV" culoare="1" coordGis="x"/>
  <zona cod="BV_1400" culoare="2" coordGis="x"/><zona cod="PH_munte" culoare="2" coordGis="x"/>
</avertizare>
<avertizare tipMesaj="0" numeTipMesaj="Avertizare meteorologic&#x103;" dataAparitiei="2026-12-09T10:00"
  dataExpirarii="2026-12-10T10:00" culoare="1" mesaj="{MESAJ}">
  <judet cod="SV" culoare="1" coordGis="x"/><judet cod="BV" culoare="0" coordGis="x"/>
</avertizare>
<avertizare tipMesaj="2" numeTipMesaj="Informare meteorologic&#x103;" dataAparitiei="2026-12-09T10:00"
  dataExpirarii="2026-12-11T10:00" culoare="" fenomeneVizate="ninsori, strat de z&#x103;pad&#x103; &#x219;i depuneri de polei;"
  intervalul="9 decembrie, ora 20 &#x2013; 11 decembrie, ora 10;" mesaj="&lt;p&gt;text&lt;/p&gt;"/>
</avertizari>""".encode()

NOWCASTING_XML = """<?xml version="1.0"?>
<avertizariNowcasting>
<avertizare tipMesaj="1" numeTipMesaj="Avertizare nowcasting" dataInceput="2026-12-09T16:45" dataSfarsit="2026-12-09T18:00"
  zona="Jude&#x21B;ul Bra&#x219;ov: Predeal, R&#xE2;&#x219;nov;&lt;br&gt;" semnalare="Ninsoare viscolită, rafale de 70-80 km/h."
  culoare="0" numeCuloare="galben" creat="2026-12-09 16:40:00"/>
<avertizare tipMesaj="1" numeTipMesaj="Avertizare nowcasting" dataInceput="2026-12-09T17:45" dataSfarsit="2026-12-09T20:00"
  zona="Jude&#x21B;ul Suceava , zona de munte;" semnalare="Vânt." culoare="1" numeCuloare="portocaliu" creat="2026-12-09 17:36:01"/>
</avertizariNowcasting>""".encode()

STATIONS_JSON = json.dumps({"success": True, "features": [
    {"properties": {"nume": "PREDEAL", "zapada": "3 cm la ora 14", "tempe": "-8.2",
                    "actualizat": "09-12-2026&nbsp;ora&nbsp;18:00"}},
    {"properties": {"nume": "FAGARAS", "zapada": "indisponibil", "tempe": "-1.8",
                    "actualizat": "09-12-2026&nbsp;ora&nbsp;18:00"}},
    {"properties": {"nume": "SUCEAVA", "zapada": "10 cm la ora 14", "tempe": "-3"}},
]}).encode()


def _box(day, mon, hour, cat, status, url, title, summary):
    st = f", <b>Status</b>{status}" if status else ""
    return f"""<div class="boxInfotrafic"><div class="boxInfoLeft"><b>{day}</b><span class="cDate">{mon}</span></div>
<div class="boxInfoRight"><h3><span class="infoLocatie"><b>Sursa:</b>INFOTRAFIC, <b>Ora</b>{hour}, <b>Categorie</b>{cat}{st}</span>
<a href="{url}" title="{title}">{title}</a></h3><p>{summary} [...]</p></div></div>"""


TRAFIC_HTML = ("<html><body>" + "".join([
    _box("09", "dec", "14:50", "Alerta trafic", "Activ", "https://politiaromana.ro/ro/info-trafic/bv-dn1",
         "JUDEȚUL BRAȘOV: CIRCULAȚIE OPRITĂ PE DN 1, DIN CAUZA UNUI ACCIDENT",
         "Traficul este oprit pe DN 1 Brașov &ndash; Făgăraș, &icirc;n afara"),
    _box("09", "dec", "12:00", "Alerta trafic", "Activ", "https://politiaromana.ro/ro/info-trafic/ag-dn73",
         "JUDEȚUL ARGEȘ: TRAFIC OPRIT PE DN 73", "Pe DN 73 Pitești &ndash; Brașov, la Dâmbovicioara"),
    _box("08", "dec", "06:30", "Stire", None, "https://politiaromana.ro/ro/info-trafic/sit",
         "SITUAȚIA TRAFICULUI LA ORA 06:30", "Se circulă în condiții de iarnă pe DN 1 la Predeal"),
    _box("09", "dec", "08:00", "Alerta trafic", "Inactiv", "https://politiaromana.ro/ro/info-trafic/sb",
         "JUDEȚUL SIBIU: TRAFIC ÎNGREUNAT PE DN 1", "Pe DN 1 la Avrig"),
]) + "</body></html>").encode()

POIANA_HTML = """<div class="installations-boxes"><div
class="installation-box"><div class="box-image"></div><h3>Capra Neagră Telecabină</h3><div
class="content-elements"><p><span>Lungime:</span> 2809m</p><p><span>Diferența de nivel:</span> 737m</p>
<p><span>Altitudine stație superioară:</span> 1775m</p><p><span>Stare teleferic:</span>&nbsp;INCHIS</p>
<p><span>Orar de funcționare:</span>&nbsp;&nbsp;09:00 - 16:00&nbsp;</p></div></div><div
class="installation-box"><div class="box-image"></div><h3>Teleski Bradul</h3><div
class="content-elements"><p><span>Lungime:</span> 455m</p><p><span>Stare teleferic: DESCHIS</span></p>
<p><span>Orar de funcționare: 08:30 - 15:30</span></p></div></div><div
class="installation-box"><div class="box-image"></div><h3>Stadion Teleski</h3><div
class="content-elements"><p><span>Stare teleferic:</span>DESCHIS</p><p><span>Orar de funcționare:&nbsp;</span></p></div></div>
</div><div class="section--after-content"></div><footer>Orar de funcționare: 10:00 - 11:00</footer>""".encode()


# ---------- ANM ----------

def test_anm_warnings_keep_only_brasov_with_code_per_area():
    items = anm.parse_warnings(WARNINGS_XML, "T")
    county = [w for w in items if w["scope"] == "județ"]
    assert {w["code"]: w["areas"] for w in county} == {
        "galben": ["tot județul"], "portocaliu": ["zona de munte de peste 1400 m"]}
    orange = next(w for w in county if w["code"] == "portocaliu")
    assert orange["interval"] == "9 decembrie, ora 12 – 9 decembrie, ora 20"   # intervalul codului, nu al mesajului
    assert orange["phenomena"][0] == "viscol puternic" and "ninsori" in orange["phenomena"]
    assert orange["max_gust_kmh"] == 120
    yellow = next(w for w in county if w["code"] == "galben")
    assert yellow["phenomena"] == ["vânt puternic"] and yellow["max_gust_kmh"] == 70
    assert all(w["source_url"] == anm.WARNINGS_URL and w["link"] == anm.WARNINGS_PAGE for w in items)
    assert all(w["expires"] == "2026-12-09T20:00" for w in county)   # a doua avertizare (BV culoare 0) nu intră
    info = [w for w in items if w["scope"] == "național"]
    assert len(info) == 1 and info[0]["code"] is None
    assert info[0]["phenomena"] == ["ninsori, strat de zăpadă și depuneri de polei"]
    assert info[0]["interval"] == "9 decembrie, ora 20 – 11 decembrie, ora 10"


def test_anm_text_is_not_copied():
    raw = json.dumps(anm.parse_warnings(WARNINGS_XML, "T"), ensure_ascii=False)
    assert "Carpații de Curbură" not in raw and "estul Transilvaniei" not in raw


def test_anm_nowcasting_only_brasov():
    items = anm.parse_nowcasting(NOWCASTING_XML, "T")
    assert len(items) == 1
    w = items[0]
    assert w["code"] == "galben" and w["areas"] == ["Județul Brașov: Predeal, Râșnov"]
    assert w["start"] == "2026-12-09T16:45" and w["expires"] == "2026-12-09T18:00"
    assert w["phenomena"] == ["viscol", "vânt puternic", "ninsori"] and w["max_gust_kmh"] == 80
    assert w["source_url"] == anm.NOWCASTING_URL


def test_anm_stations_missing_snow_stays_null():
    snow = anm.parse_stations(STATIONS_JSON, "T")
    assert [s["station"] for s in snow] == ["Predeal", "Făgăraș"]
    assert snow[0]["snow_cm"] == 3 and snow[0]["snow_hour"] == 14 and snow[0]["temp_c"] == -8.2
    assert snow[0]["observed_at"] == "2026-12-09T18:00"
    assert snow[1]["snow_cm"] is None


# ---------- INFOTRAFIC ----------

def test_infotrafic_parse_and_brasov_filter():
    items = infotrafic.parse_list(TRAFIC_HTML, "T", date(2026, 12, 9))
    by = {i["source_url"].rsplit("/", 1)[1]: i for i in items}
    assert by["bv-dn1"]["brasov"] is True
    assert by["bv-dn1"]["title"] == "Județul Brașov: circulație oprită pe DN 1, din cauza unui accident"
    assert by["bv-dn1"]["published"] == "2026-12-09T14:50" and by["bv-dn1"]["status"] == "activ"
    assert by["bv-dn1"]["roads"] == ["DN 1"]
    assert by["bv-dn1"]["summary"].endswith("în afara…")
    assert by["ag-dn73"]["brasov"] is False          # alt județ în titlu, chiar dacă drumul duce la Brașov
    assert by["sit"]["brasov"] is True and by["sit"]["status"] is None   # fără județ în titlu, dar Predeal
    assert by["sb"]["brasov"] is False


def test_infotrafic_year_rollover():
    assert infotrafic._date("30", "dec", "10:00", date(2027, 1, 2)) == "2026-12-30T10:00"
    assert infotrafic._date("02", "ian", "08:05", date(2027, 1, 2)) == "2027-01-02T08:05"


def test_road_labels():
    assert infotrafic.roads_in("pe DN 73A, A3 și DN1") == ["DN 73A", "A3", "DN 1"]
    assert infotrafic.concerns_brasov("JUDEȚELE BRAȘOV ȘI PRAHOVA: TRAFIC ÎNGREUNAT")


# ---------- Poiana ----------

def test_poiana_lifts():
    lifts = poiana.parse(POIANA_HTML, "T")
    assert [l["name"] for l in lifts] == ["Capra Neagră Telecabină", "Teleski Bradul", "Stadion Teleski"]
    capra, bradul, stadion = lifts
    assert capra["status"] == "închis" and capra["hours"] == "09:00–16:00" and capra["kind"] == "telecabină"
    assert capra["length_m"] == 2809 and capra["vertical_m"] == 737 and capra["top_altitude_m"] == 1775
    assert bradul["status"] == "deschis" and bradul["hours"] == "08:30–15:30" and bradul["vertical_m"] is None
    assert stadion["status"] == "deschis" and stadion["hours"] is None   # orarul din subsol nu se lipește
    assert all(l["source_url"] == poiana.URL for l in lifts)


# ---------- arhivare ----------

def _w(i, expires, url=anm.WARNINGS_URL, code="galben"):
    return {"id": i, "expires": expires, "source_url": url, "code": code, "scope": "județ"}


def test_merge_warnings_archives_expired_and_withdrawn_keeps_failed_feed():
    status = {"warnings": [_w("a", "2026-12-09T20:00"), _w("b", "2026-12-10T10:00"),
                           _w("n", "2026-12-09T18:00", url=anm.NOWCASTING_URL),
                           _w("old", "2026-12-09T12:00", url=anm.NOWCASTING_URL)]}
    archive = {}
    new = iarna_src.merge_warnings(status, archive, [_w("a", "2026-12-09T20:00"), _w("c", "2026-12-09T16:00")],
                                   {anm.WARNINGS_URL}, NOW)
    assert new == 1
    assert sorted(w["id"] for w in status["warnings"]) == ["a", "n"]     # n: fluxul nowcasting n-a răspuns
    assert archive["warnings"]["b"]["archive_reason"] == "retrasă din fluxul ANM"
    assert archive["warnings"]["c"]["archive_reason"] == "expirată"
    assert archive["warnings"]["old"]["archive_reason"] == "expirată"


def test_merge_roads_updates_status_and_archives_after_72h():
    old = {"id": "x", "published": "2026-12-05T10:00", "brasov": True}
    status = {"roads": [old, {"id": "y", "published": "2026-12-09T10:00", "status": "activ", "brasov": True}]}
    archive = {}
    fresh = [{"id": "y", "published": "2026-12-09T10:00", "status": "inactiv", "brasov": True},
             {"id": "z", "published": "2026-12-09T11:00", "status": "activ", "brasov": False}]
    assert iarna_src.merge_roads(status, archive, fresh, NOW) == 0
    assert [r["id"] for r in status["roads"]] == ["y"] and status["roads"][0]["status"] == "inactiv"
    assert archive["roads"]["x"]["archive_reason"] == "mai vechi de 72 de ore"


# ---------- rularea ----------

class FakeClient:
    def __init__(self, pages, fail=()):
        self.pages, self.fail, self.calls, self.requests_made = pages, set(fail), [], 0

    def get(self, url, accept="*/*", max_bytes=0):
        self.calls.append(url)
        if url in self.fail:
            raise FetchError(f"{url}: HTTP 503")
        return self.pages.get(url, b"<html></html>")


def _pages():
    return {anm.WARNINGS_URL: WARNINGS_XML, anm.NOWCASTING_URL: NOWCASTING_XML, anm.STATIONS_URL: STATIONS_JSON,
            infotrafic.LIST_URL: TRAFIC_HTML, poiana.URL: POIANA_HTML}


def test_run_writes_status_and_archive(tmp_path):
    report = iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(_pages()))
    status = json.loads((tmp_path / "iarna" / "status.json").read_text(encoding="utf-8"))
    assert (tmp_path / "iarna" / "arhiva.json").exists()
    assert report["poiana"] == {"found": 3, "open": 2}
    assert report["trafic"]["brasov"] == 2
    assert {w["kind"] for w in status["warnings"]} == {"avertizare", "informare", "nowcasting"}
    for block in ("warnings", "roads", "lifts", "snow"):
        assert status[block], block
        for item in status[block]:
            assert item["source"] and item["source_url"].startswith("https://") and item["fetched_at"]
    assert status["sources"]["poiana"]["fetched_at"] == NOW.isoformat(timespec="seconds")


def test_run_failed_source_keeps_old_data_and_records_error(tmp_path):
    iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(_pages()))
    later = NOW.replace(hour=18)
    report = iarna_src.run(data_dir=tmp_path, now=later, client=FakeClient(_pages(), fail={poiana.URL}))
    status = json.loads((tmp_path / "iarna" / "status.json").read_text(encoding="utf-8"))
    assert "error" in report["poiana"] and len(status["lifts"]) == 3
    assert status["sources"]["poiana"]["fetched_at"] == NOW.isoformat(timespec="seconds")
    assert "503" in status["sources"]["poiana"]["error"]
    assert status["sources"]["trafic"]["fetched_at"] == later.isoformat(timespec="seconds")


def test_run_empty_poiana_page_does_not_wipe_lifts(tmp_path):
    iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(_pages()))
    pages = dict(_pages(), **{poiana.URL: b"<html>pagina noua</html>"})
    iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(pages))
    status = json.loads((tmp_path / "iarna" / "status.json").read_text(encoding="utf-8"))
    assert len(status["lifts"]) == 3 and status["sources"]["poiana"]["error"]


def test_dry_run_writes_nothing(tmp_path):
    iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(_pages()), dry_run=True)
    assert not (tmp_path / "iarna" / "status.json").exists()


# ---------- clientul ----------

def test_client_caches_and_respects_interval(tmp_path):
    sleeps = []
    client = IarnaClient(cache_dir=tmp_path, sleep=sleeps.append, clock=lambda: 0.0)
    sent = []

    def fake_send(req):
        sent.append(req.full_url)
        if req.full_url.endswith("robots.txt"):
            return 200, b"User-agent: *\nDisallow: /privat\n"
        return 200, b"<xml/>"
    client._send = fake_send
    assert client.get("https://example.ro/a") == b"<xml/>"
    assert client.get("https://example.ro/a") == b"<xml/>"
    assert sent == ["https://example.ro/robots.txt", "https://example.ro/a"]
    assert sleeps and all(s <= 2.0 for s in sleeps)
    with pytest.raises(FetchError):
        client.get("https://example.ro/privat/x")


def test_ssl_context_loads_bundled_intermediate():
    ctx = ssl_context()
    subjects = [dict(x[0] for x in c["subject"]).get("commonName") for c in ctx.get_ca_certs()]
    assert "Sectigo Public Server Authentication CA DV R36" in subjects


# ---------- paginile ----------

def _app(data_dir):
    app = Flask("test_iarna", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_template_filter(lambda a: "#", "article_url")   # folosit de base.html; aici nu contează
    app.config["IARNA_DATA_DIR"] = str(data_dir)
    iarna_web.register(app, {})
    return app


@pytest.fixture
def site(tmp_path, monkeypatch):
    iarna_src.run(data_dir=tmp_path, now=NOW, client=FakeClient(_pages()))
    iarna_web._cache.clear()

    def at(when):
        monkeypatch.setattr(iarna_web, "now_local", lambda: when)
        return _app(tmp_path / "iarna").test_client()
    return at


def _text(resp):
    return resp.get_data(as_text=True)


def test_hub_shows_three_blocks_with_sources(site):
    html = _text(site(NOW.replace(hour=17, minute=30)).get("/iarna-brasov"))
    assert "Cod portocaliu" in html and "zona de munte de peste 1400 m" in html
    assert "Județul Brașov: circulație oprită pe DN 1" in html and "Județul Argeș" not in html
    assert "Teleski Bradul" in html and "2 din 3 instalații" in html
    assert "Actualizat la 9 decembrie 2026, 17:00" in html
    assert "https://politiaromana.ro/ro/info-trafic/bv-dn1" in html
    assert "Predeal" in html and "3 cm" in html
    assert '<link rel="canonical" href="https://kronpapir.ro/iarna-brasov">' in html
    types = [json.loads(s.split(">", 1)[1].split("</script>")[0])["@type"]
             for s in html.split('<script type="application/ld+json"')[1:]]
    assert {"WebPage", "BreadcrumbList", "SpecialAnnouncement", "SkiResort"} <= set(types)


def test_expired_warning_hidden_at_render_time(site):
    html = _text(site(NOW.replace(hour=20, minute=30)).get("/iarna-brasov/avertizari-meteo"))
    assert "Cod portocaliu" not in html.split("încheiate în ultimele")[0]
    assert "nicio avertizare" in html


def test_stale_data_is_not_shown(site):
    later = datetime(2026, 12, 10, 9, 0, tzinfo=TZ)   # 16 ore fără rulare
    html = _text(site(later).get("/iarna-brasov"))
    assert html.count("Nu avem date proaspete") == 4      # avertizări, drumuri, instalații, zăpadă
    assert "Teleski Bradul" not in html and "circulație oprită pe DN 1" not in html
    assert "ultima citire reușită: 9 decembrie 2026, 17:00" in html


def test_old_active_road_not_shown_as_current():
    status = {"sources": {"trafic": {"fetched_at": NOW.isoformat()}},
              "roads": [{"id": "a", "status": "activ", "published": "2026-12-09T15:00"},
                        {"id": "b", "status": "activ", "published": "2026-12-08T10:00"},
                        {"id": "c", "status": "inactiv", "published": "2026-12-09T16:00"}]}
    block = iarna_web.roads_block(status, {}, NOW)
    assert [r["id"] for r in block["active"]] == ["a"]
    assert [r["id"] for r in block["recent"]] == ["b", "c"]


def test_out_of_season(tmp_path, monkeypatch):
    summer = datetime(2027, 6, 1, 12, 0, tzinfo=TZ)
    iarna_src.run(data_dir=tmp_path, now=summer, client=FakeClient(_pages()))
    iarna_web._cache.clear()
    monkeypatch.setattr(iarna_web, "now_local", lambda: summer)
    html = _text(_app(tmp_path / "iarna").test_client().get("/iarna-brasov/partii-poiana-brasov"))
    assert "Sezonul de schi nu e în desfășurare" in html and "Teleski Bradul" not in html


def test_no_data_yet(tmp_path):
    iarna_web._cache.clear()
    client = _app(tmp_path / "nimic").test_client()
    resp = client.get("/iarna-brasov")
    assert resp.status_code == 200 and "Încă nu avem date" in _text(resp)
    assert client.get("/iarna-brasov/nu-exista").status_code == 404


def test_subpages_and_sitemap(site):
    client = site(NOW.replace(hour=17, minute=30))
    for kind, page in iarna_web.PAGES.items():
        resp = client.get(f"/iarna-brasov/{page['slug']}")
        assert resp.status_code == 200, kind
        assert page["h1"] in _text(resp)
    with _app(Path("/nonexistent")).app_context():
        entries = iarna_web.sitemap_entries()
    assert [e["loc"] for e in entries] == ["https://kronpapir.ro/iarna-brasov"] + [
        f"https://kronpapir.ro/iarna-brasov/{p['slug']}" for p in iarna_web.PAGES.values()]


def test_season_bounds():
    assert iarna_web.in_season(date(2026, 11, 15)) and iarna_web.in_season(date(2027, 4, 15))
    assert not iarna_web.in_season(date(2027, 4, 16)) and not iarna_web.in_season(date(2026, 11, 14))


# ---------- IARNA_ANM=off (implicit, până la acordul scris al ANM) ----------

def test_anm_switch_defaults_to_off(monkeypatch):
    monkeypatch.delenv("IARNA_ANM", raising=False)
    assert iarna_src.anm_enabled() is False
    monkeypatch.setenv("IARNA_ANM", "on")
    assert iarna_src.anm_enabled() is True


def test_run_off_makes_no_anm_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("IARNA_ANM", "off")
    client = FakeClient(_pages())
    report = iarna_src.run(data_dir=tmp_path, now=NOW, client=client, only=("anm", "trafic", "poiana"))
    assert not any("meteoromania" in u for u in client.calls)
    assert report["anm"] == {"skipped": "IARNA_ANM=off"}
    status = json.loads((tmp_path / "iarna" / "status.json").read_text(encoding="utf-8"))
    assert not status["warnings"] and not status["snow"] and status["lifts"] and status["roads"]
    assert not any(k.startswith("anm") for k in status["sources"])


def test_pages_off_hide_anm_even_with_old_anm_data(site, monkeypatch):
    client = site(NOW.replace(hour=17, minute=30))      # datele au fost colectate cu ANM pornit
    monkeypatch.setenv("IARNA_ANM", "off")
    html = _text(client.get("/iarna-brasov"))
    assert "Cod portocaliu" not in html and "Informare" not in html
    assert "Stratul de zăpadă" not in html and "3 cm" not in html
    assert 'href="https://www.meteoromania.ro/avertizari/"' in html
    assert "Nu avem date proaspete" not in html
    assert "Teleski Bradul" in html and "circulație oprită pe DN 1" in html
    head = html.split("</head>")[0]
    assert "ANM" not in head and "avertiz" not in head.lower() and "zăpad" not in head
    assert "avertizari-meteo" not in html
    assert client.get("/iarna-brasov/avertizari-meteo").status_code == 404
    partii = _text(client.get("/iarna-brasov/partii-poiana-brasov"))
    assert "ANM" not in partii.split("</head>")[0] and "zăpad" not in partii.split("</head>")[0]
    assert "Stratul de zăpadă" not in partii and "stațiile ANM" not in partii
    with _app(Path("/nonexistent")).app_context():
        locs = [e["loc"] for e in iarna_web.sitemap_entries()]
    assert "https://kronpapir.ro/iarna-brasov/avertizari-meteo" not in locs and len(locs) == 4
    assert "https://kronpapir.ro/iarna-brasov/autobuz-20-poiana-brasov" in locs


def test_stale_off_only_roads_and_lifts(site, monkeypatch):
    client = site(datetime(2026, 12, 10, 9, 0, tzinfo=TZ))
    monkeypatch.setenv("IARNA_ANM", "off")
    html = _text(client.get("/iarna-brasov"))
    assert html.count("Nu avem date proaspete") == 2      # drumuri, instalații; nimic despre ANM


def test_pages_on_keep_anm(site):
    client = site(NOW.replace(hour=17, minute=30))
    assert client.get("/iarna-brasov/avertizari-meteo").status_code == 200
    head = _text(client.get("/iarna-brasov")).split("</head>")[0]
    assert "avertizările ANM" in head
