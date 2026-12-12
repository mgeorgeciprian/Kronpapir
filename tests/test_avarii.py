"""Avarii (apă, curent, gaz) în județul Brașov: parsere, expirare, store, pagini și sitemap.

Run: python -m pytest tests/test_avarii.py -q
Fără rețea: clientul HTTP e înlocuit cu unul fals; datele stau într-un folder temporar.
"""
import io
import json
import re
import sys
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import sources.avarii as av  # noqa: E402
from sources.avarii import apa, curent, gaz  # noqa: E402
from sources.avarii.common import Places, dmy_hm, ro_date  # noqa: E402
from sources.http import FetchError  # noqa: E402

TZ = ZoneInfo("Europe/Bucharest")
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
PLACES = Places()

# ---------- mostre din surse (scurtate) ----------

APA_PAGE = """
<div class="avarii-item-wrapper"><h2 style="padding-left:10px;">Avarii / Lucrări Neprogramate</h2>
<div class="item_avarie"><a href="https://www.apabrasov.ro/avarie/bod-str-tudor/">
 <div class="title_avarie">Bod - str. Tudor Vladimirescu</div>
 <div class="prima_raportare_avarie"><span>Prima Raportare</span> 09/12/2026 10:42</div>
 <div class="problema_avarie"><span>Tip Incident</span><span class="customicon"></span> Spărtură conductă</div>
 <div class="status_avarie În lucru"><span>Status</span><i class="fas fa-tint"></i> În lucru</div>
</a></div></div>
<div class="avarii-item-wrapper"><h2 style="padding-left:10px;">Lucrări Programate</h2>
<div class="item_avarie"><a href="https://www.apabrasov.ro/avarie/interventii-09-decembrie-2026/">
 <div class="title_avarie">Intervenții -09 decembrie 2026</div>
 <div class="prima_raportare_avarie"><span>Prima Raportare</span> 09/12/2026 07:27</div>
 <div class="problema_avarie"><span>Tip Incident</span> Lucrări programate</div>
 <div class="status_avarie În lucru"><span>Status</span> În lucru</div>
</a></div></div>
"""

APA_BOD = {
    "id": 373528, "date": "2026-12-09T10:45:45", "modified": "2026-12-09T10:59:25",
    "link": "https://www.apabrasov.ro/avarie/bod-str-tudor/",
    "title": {"rendered": "Bod- Str. Tudor Vladimirescu, Ariujdului, Școlii"},
    "content": {"rendered": (
        "<p><strong>MIERCURI, 9 DECEMBRIE 2026, ORA 10:42</strong></p>\n"
        "<p>Furnizarea apei este întreruptă, pentru reparații la o spărtură de conductă în localitatea BOD, "
        "pe următoarele străzi:</p>\n<ul>\n<li><strong>Tudor Vladimirescu</strong></li>\n"
        "<li><strong>Ariujdului</strong></li>\n<li><strong>Școlii</strong></li>\n</ul>\n"
        "<p>Intervalul orar estimat este 11<strong>:00- 15:30.</strong></p>")},
}
APA_BOD_RESOLVED = dict(APA_BOD, content={"rendered": (
    "<p><strong>MIERCURI, 9 DECEMBRIE 2026, ORA 12:40</strong></p>\n<p>Furnizarea apei a fost reluată în "
    "localitatea Bod, pe străzile menționate.</p>\n<hr />\n" + APA_BOD["content"]["rendered"])})
APA_INTERV = {
    "id": 361625, "date": "2026-12-09T07:50:27", "modified": "2026-12-09T08:06:00",
    "link": "https://www.apabrasov.ro/avarie/interventii-09-decembrie-2026/",
    "title": {"rendered": "Intervenții &#8211; 09 decembrie 2026"},
    "content": {"rendered": ('<table class="table-planificari"><tbody>'
                             "<tr><td>Str. Tablei nr. 23</td><td>Reparație spărtură conductă</td></tr>"
                             "<tr><td>Str. Aurel Vlaicu nr. 72, 78</td><td>Verificare lipsă presiune</td></tr>"
                             "</tbody></table>")},
}


def deer_row(id_, addr, start, stop, judet="Brasov", nivel="MT"):
    return {"id": id_, "nivel": nivel, "sucursala": "SDEE BRASOV", "judet": judet, "ansambluFunctional": addr,
            "dataProgramareStart": start, "dataProgramareStop": stop, "durataProgramare": "6h : 0'"}


DEER_15 = [
    deer_row("45885", "DUMBRAVITA, VLADENI, Strada  MARE", "11/12/2026 09:00", "11/12/2026 15:00"),
    deer_row("45885", "DUMBRAVITA, VLADENI, Strada  BISERICII", "11/12/2026 09:00", "11/12/2026 15:00"),
    deer_row("45854", "BRASOV, Strada  IOAN V. SOCEC 77-109,30-88", "09/12/2026 08:00", "09/12/2026 16:00", nivel="JT"),
    deer_row("45771", "GORNESTI, PERIS, Strada  PERIS", "09/12/2026 16:00", "09/12/2026 18:00", judet="Mures"),
]
DEER_AZI = [DEER_15[2]]
DEER_INC = [{"id": "75298", "judet": "COVASNA", "adresa": "Loc: SITA BUZAULUI", "dataStart": "09/12/2026 18:18", "dataStop": ""},
            {"id": "75300", "judet": "BRASOV", "localitate": None, "adresa": "Loc: SACELE", "dataStart": "09/12/2026 11:10",
             "dataStop": ""}]

GAZ_TEXT = """26 septembrie 2026
Comunicat de presă
Distrigaz Sud Rețele aduce următoarele precizări cu privire la întreruperea temporară a alimentării cu gaze naturale pe mai multe străzi, din localitatea Cristian, județul Brașov:
Ca urmare a unui defect înregistrat la un branșament al rețelei de distribuție a gazelor naturale amplasată pe strada Lungă, din localitatea Cristian, județul Brașov, pentru a pune consumatorii în siguranță, Distrigaz Sud Rețele a sistat alimentarea cu gaze naturale în zona respectivă ieri, 25 septembrie 2026, începând cu ora 23:25.
În urma acestei întreruperi neplanificate, sunt afectați 104 de clienți casnici și non casnici pe străzile 1 Decembrie 1918, Câmpului, Eroilor și Tudor Vladimirescu. din localitatea Cristian, județul Brașov.
Reluarea alimentării cu gaze naturale a clienților afectați se va face în cursul zilei de astăzi, 26 septembrie 2026, în jurul orei 12:00.
Biroul de Presă
Distrigaz Sud Rețele operează în 20 de județe: Argeș, Brăila, Brașov, Buzău."""

GAZ_IUGN = """27 noiembrie 2026
Comunicat de presă
Distrigaz Sud Rețele aduce următoarele precizări cu privire la întreruperea temporară a alimentării cu gaze naturale a instalației comune de utilizare ce alimentează imobilul situat pe strada 13 Decembrie nr. 129, bloc 1, scara C, din  municipiul Brașov, județul Brașov:
În urma unui incident produs la instalația de utilizare, Distrigaz Sud Rețele a fost nevoită să întrerupă temporar alimentarea cu gaze naturale în data de 27 noiembrie 2026, începând cu ora 04:33.
Ca urmare a acestei întreruperi neprevăzute, sunt afectați 106 clienți casnici și non-casnici alimentați prin intermediul acestei instalații comune de utilizare.
Biroul de Presă"""

GAZ_OTHER = """9 decembrie 2026
Comunicat de presă
Distrigaz Sud Rețele aduce următoarele precizări cu privire la întreruperea alimentării cu gaze naturale din localitatea Găești, județul Dâmbovița:
Biroul de Presă
Distrigaz Sud Rețele operează în: Argeș, Brăila, Brașov."""


def make_docx(text):
    paras = "".join(f"<w:p><w:r><w:t>{line[:5]}</w:t></w:r><w:r><w:t>{line[5:]}</w:t></w:r></w:p>"
                    for line in text.split("\n"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{paras}</w:body></w:document>')
    return buf.getvalue()


# ---------- unelte ----------

def test_dates():
    assert ro_date("MIERCURI, 9 DECEMBRIE 2026") == "2026-12-09"
    assert ro_date("ieri, 25 septembrie 2026") == "2026-09-25"
    assert ro_date("fără dată") is None
    assert dmy_hm("17/12/2026 09:00") == "2026-12-17T09:00"
    assert dmy_hm("") is None


def test_places_resolve_published_names():
    assert PLACES.resolve("BRASOV") == "brasov"
    assert PLACES.resolve("Municipiul Brașov") == "brasov"
    assert PLACES.resolve("Dumbrăvița") == "dumbravita"
    assert PLACES.resolve("Sfântu Gheorghe") is None


# ---------- Apa Brașov ----------

def test_apa_listing_sections_and_status():
    info = apa.parse_listing(APA_PAGE)
    bod = info["https://www.apabrasov.ro/avarie/bod-str-tudor/"]
    assert bod == {"kind": "accidentala", "incident": "Spărtură conductă", "status": "În lucru",
                   "reported": "2026-12-09T10:42"}
    assert info["https://www.apabrasov.ro/avarie/interventii-09-decembrie-2026/"]["kind"] == "programata"


def test_apa_post_outage():
    info = apa.parse_listing(APA_PAGE)
    it = apa.parse_post(APA_BOD, info[APA_BOD["link"]])
    assert it["localitate"] == "BOD"
    assert it["strazi"] == ["Tudor Vladimirescu", "Ariujdului", "Școlii"]
    assert (it["start"], it["end"]) == ("2026-12-09T11:00", "2026-12-09T15:30")
    assert it["motiv"] == "Spărtură conductă" and it["fel"] == "accidentala"
    assert it["source_url"] == APA_BOD["link"]
    # Fără informații din pagină: motivul vine din text, nu se inventează nimic.
    bare = apa.parse_post(APA_BOD)
    assert bare["motiv"] == "reparații la o spărtură de conductă"
    assert bare["status"] is None and bare["fel"] is None


def test_apa_post_resumed_is_resolved():
    it = apa.parse_post(APA_BOD_RESOLVED)
    assert it["status"] == "Rezolvat"
    assert it["strazi"] == ["Tudor Vladimirescu", "Ariujdului", "Școlii"]
    assert av.ended(it, NOW) == "rezolvată, potrivit sursei"


def test_apa_daily_interventions_table():
    it = apa.parse_post(APA_INTERV)
    assert it["interventii"] is True and it["localitate"] is None
    assert it["lucrari"] == [["Str. Tablei nr. 23", "Reparație spărtură conductă"],
                             ["Str. Aurel Vlaicu nr. 72, 78", "Verificare lipsă presiune"]]
    assert it["start"] == "2026-12-09" and it["end"] is None


# ---------- DEER (curent) ----------

def test_deer_address_split():
    assert curent.split_address("DUMBRAVITA, VLADENI, Strada  MARE") == ("DUMBRAVITA", "VLADENI", "Strada MARE")
    assert curent.split_address("GHIMBAV, Strada  AEROPORTULUI") == ("GHIMBAV", None, "Strada AEROPORTULUI")


def test_deer_scheduled_grouped_and_only_brasov():
    items = {i["id"]: i for i in curent.scheduled_items(DEER_15, PLACES)}
    assert set(items) == {"curent-45885-dumbravita", "curent-45854-brasov"}
    d = items["curent-45885-dumbravita"]
    assert d["strazi"] == ["Strada MARE", "Strada BISERICII"] and d["sate"] == ["VLADENI"]
    assert (d["start"], d["end"]) == ("2026-12-11T09:00", "2026-12-11T15:00")
    assert d["motiv"] is None and d["retea"] == "medie tensiune"
    assert d["source_url"] == curent.PAGE_URL


def test_deer_incidents():
    items = curent.incident_items(DEER_INC, PLACES)
    assert len(items) == 1
    assert items[0]["uat"] == "sacele" and items[0]["fel"] == "accidentala"
    assert items[0]["start"] == "2026-12-09T11:10" and items[0]["end"] is None


# ---------- Distrigaz (gaz) ----------

def test_gaz_notice_streets_and_times():
    it = gaz.parse_notice(GAZ_TEXT, {"id": 11506, "link": "https://dg/c/11506", "title": "t"}, PLACES)
    assert it["uat"] == "cristian" and it["fel"] == "accidentala"
    assert it["strazi"] == ["1 Decembrie 1918", "Câmpului", "Eroilor", "Tudor Vladimirescu"]
    assert (it["start"], it["end"]) == ("2026-09-25T23:25", "2026-09-26T12:00")
    assert it["clienti"] == 104 and it["motiv"] == "defect la rețeaua de distribuție"


def test_gaz_notice_building_without_end():
    it = gaz.parse_notice(GAZ_IUGN, {"id": 11871, "link": "x", "title": "t"}, PLACES)
    assert it["uat"] == "brasov" and it["strazi"] == ["strada 13 Decembrie nr. 129, bloc 1, scara C"]
    assert it["start"] == "2026-11-27T04:33" and it["end"] is None
    assert it["clienti"] == 106 and "instalația de utilizare" in it["motiv"]


def test_gaz_ignores_other_counties_even_if_boilerplate_mentions_brasov():
    assert gaz.parse_notice(GAZ_OTHER, {"id": 1, "link": "x", "title": "t"}, PLACES) is None


def test_docx_text_joins_split_runs():
    assert "localitatea Cristian, județul Brașov" in gaz.docx_text(make_docx(GAZ_TEXT))


# ---------- expirare și store ----------

def test_ended_rules():
    assert av.ended({"end": "2026-12-09T11:59"}, NOW) == "încheiată"
    assert av.ended({"end": "2026-12-09T12:30"}, NOW) is None
    assert av.ended({"start": "2026-12-09"}, NOW) is None          # zi întreagă, fără oră
    assert av.ended({"start": "2026-12-08"}, NOW) == "încheiată"
    assert av.ended({"tip": "gaz", "start": "2026-12-07T10:00"}, NOW).startswith("fără oră de reluare")
    assert av.ended({"tip": "gaz", "start": "2026-12-08T13:00"}, NOW) is None
    assert av.ended({"tip": "curent", "start": "2026-12-01T10:00"}, NOW).startswith("fără oră de final")
    assert av.ended({"tip": "curent", "start": "2026-12-08T10:00"}, NOW) is None


def _it(id_, **kw):
    return dict({"id": id_, "tip": "curent", "source": "deer", "start": "2026-12-10T09:00",
                 "end": "2026-12-10T15:00"}, **kw)


def test_merge_keeps_first_seen_updates_and_archives():
    store, archive = {"items": {}}, {"items": {}}
    assert av.merge(store, archive, [_it("a"), _it("b")], "deer", NOW) == 2
    later = NOW + timedelta(hours=3)
    assert av.merge(store, archive, [_it("a", end="2026-12-10T16:00")], "deer", later) == 0
    assert store["items"]["a"]["first_seen"] == NOW.strftime("%Y-%m-%dT%H:%M")
    assert store["items"]["a"]["end"] == "2026-12-10T16:00"
    assert archive["items"]["b"]["archive_reason"] == "nu mai apare în sursa oficială"
    # Reapare la sursă și nu s-a terminat: revine activă, cu first_seen-ul vechi.
    av.merge(store, archive, [_it("a", end="2026-12-10T16:00"), _it("b")], "deer", later)
    assert "b" in store["items"] and "b" not in archive["items"]
    assert store["items"]["b"]["first_seen"] == NOW.strftime("%Y-%m-%dT%H:%M")


def test_merge_without_drop_missing_keeps_items_of_other_runs():
    store, archive = {"items": {}}, {"items": {}}
    g = _it("gaz-1", tip="gaz", source="distrigaz", end=None, start="2026-12-09T08:00")
    av.merge(store, archive, [g], "distrigaz", NOW, drop_missing=False)
    av.merge(store, archive, [], "distrigaz", NOW + timedelta(hours=1), drop_missing=False)
    assert "gaz-1" in store["items"]
    av.expire_all(store, archive, NOW + timedelta(hours=49))
    assert "gaz-1" in archive["items"]


class FakeClient:
    def __init__(self, routes, fail=()):
        self.routes, self.fail, self.calls, self.requests_made = routes, fail, [], 0

    def _get(self, url):
        self.calls.append(url)
        self.requests_made += 1
        for prefix in self.fail:
            if url.startswith(prefix):
                raise FetchError(f"HTTP 503 pentru {url}")
        for prefix, value in self.routes.items():
            if url.startswith(prefix):
                return value
        raise AssertionError(f"URL neașteptat: {url}")

    def request_json(self, url, **kw):
        return self._get(url)

    def request_bytes(self, url, **kw):
        return self._get(url)


def routes():
    return {
        apa.PAGE_URL: APA_PAGE.encode(), "https://www.apabrasov.ro/wp-json/": [APA_BOD, APA_INTERV],
        curent.SCHEDULED_URLS[0]: DEER_15, curent.SCHEDULED_URLS[1]: DEER_AZI, curent.INCIDENTS_URL: DEER_INC,
        f"{gaz.API}/comunicat": [
            {"id": 11506, "date": "2026-12-08T10:00:00", "link": "https://dg/c/11506",
             "title": {"rendered": "Comunicat de presă sistare gaze naturale în jud Brașov, 8 decembrie 2026"}},
            {"id": 11507, "date": "2026-12-08T11:00:00", "link": "https://dg/c/11507",
             "title": {"rendered": "Comunicat de presă sistare gaze naturale în jud Prahova"}}],
        f"{gaz.API}/media?parent=11506": [{"source_url": "https://dg/up/c.docx"}],
        "https://dg/up/c.docx": make_docx(GAZ_TEXT.replace("25 septembrie", "8 decembrie")
                                          .replace("26 septembrie", "8 decembrie")),
    }


def test_run_writes_store_and_archive(tmp_path):
    client = FakeClient(routes())
    report = av.run(data_dir=tmp_path, now=NOW, client=client, places=PLACES)
    assert report == {"apa": {"found": 2, "new": 2}, "curent": {"found": 3, "new": 3}, "gaz": {"found": 1, "new": 1}}
    store = json.loads((tmp_path / "avarii" / "store.json").read_text(encoding="utf-8"))
    archive = json.loads((tmp_path / "avarii" / "arhiva.json").read_text(encoding="utf-8"))
    assert "curent-45885-dumbravita" in store["items"] and "apa-373528" in store["items"]
    assert store["items"]["apa-373528"]["uat"] == "bod"
    assert "curent-45854-brasov" in store["items"]  # 08:00–16:00, încă în desfășurare la 12:00
    assert "gaz-11506" in archive["items"]           # reluare 8 decembrie 12:00, deja trecută
    assert archive["items"]["gaz-11506"]["doc_url"] == "https://dg/up/c.docx"
    assert store["sources"]["deer"]["ok"] is True and store["gaz_read"] == ["gaz-11506"]
    assert not any("11507" in u for u in client.calls)  # alt județ: nu se descarcă
    # A doua rulare nu mai descarcă același comunicat.
    client2 = FakeClient(routes())
    av.run(data_dir=tmp_path, now=NOW + timedelta(hours=1), client=client2, places=PLACES)
    assert not any(u.endswith(".docx") for u in client2.calls)


def test_run_failed_source_keeps_its_items_and_others_continue(tmp_path):
    av.run(data_dir=tmp_path, now=NOW, client=FakeClient(routes()), places=PLACES)
    report = av.run(data_dir=tmp_path, now=NOW + timedelta(minutes=30), places=PLACES,
                    client=FakeClient(routes(), fail=(apa.PAGE_URL,)))
    assert "error" in report["apa"] and report["curent"]["found"] == 3
    store = json.loads((tmp_path / "avarii" / "store.json").read_text(encoding="utf-8"))
    assert "apa-373528" in store["items"]  # sursa n-a răspuns: nu ștergem ce știm
    assert store["sources"]["apa_brasov"]["ok"] is False
    assert store["sources"]["apa_brasov"]["last_ok"] == NOW.isoformat(timespec="seconds")


def test_deadline_client_stops_new_requests():
    client = av.DeadlineClient(time.monotonic() - 1)
    with pytest.raises(FetchError):
        client._wait_turn()


def test_dry_run_writes_nothing(tmp_path):
    av.run(data_dir=tmp_path, now=NOW, client=FakeClient(routes()), places=PLACES, dry_run=True)
    assert not (tmp_path / "avarii" / "store.json").exists()


# ---------- pagini ----------

def _fmt(dt):
    return dt.strftime("%Y-%m-%dT%H:%M")


@pytest.fixture
def client(tmp_path):
    from flask import Flask
    from web import avarii as web_av

    now = datetime.now(TZ).replace(second=0, microsecond=0)
    items = {
        "curent-1-sacele": {"id": "curent-1-sacele", "tip": "curent", "fel": "programata", "localitate": "SACELE",
                            "uat": "sacele", "sate": [], "strazi": ["Strada  CERNATULUI", "Strada OITUZ"],
                            "start": _fmt(now + timedelta(days=1)), "end": _fmt(now + timedelta(days=1, hours=4)),
                            "motiv": None, "source": "deer", "source_name": curent.SOURCE_NAME,
                            "source_url": curent.PAGE_URL, "first_seen": _fmt(now)},
        "apa-2": {"id": "apa-2", "tip": "apa", "fel": "accidentala", "localitate": "Bod", "uat": "bod",
                  "strazi": ["Școlii"], "start": _fmt(now - timedelta(hours=1)), "end": _fmt(now + timedelta(hours=2)),
                  "motiv": "Spărtură conductă", "status": "În lucru", "source": "apa_brasov",
                  "source_name": apa.SOURCE_NAME, "source_url": "https://www.apabrasov.ro/avarie/bod/",
                  "first_seen": _fmt(now)},
        "curent-3-ghimbav": {"id": "curent-3-ghimbav", "tip": "curent", "fel": "programata", "localitate": "GHIMBAV",
                             "uat": "ghimbav", "strazi": ["Strada AEROPORTULUI"],
                             "start": _fmt(now - timedelta(hours=5)), "end": _fmt(now - timedelta(hours=1)),
                             "source": "deer", "source_name": curent.SOURCE_NAME, "source_url": curent.PAGE_URL},
    }
    store = {"items": items, "updated": now.isoformat(timespec="seconds"),
             "sources": {"deer": {"ok": True, "checked": now.isoformat(timespec="seconds")}}}
    archive = {"items": {"apa-9": {"id": "apa-9", "tip": "apa", "uat": "ghimbav", "strazi": ["Lungă"],
                                   "start": _fmt(now - timedelta(hours=6)), "end": _fmt(now - timedelta(hours=3)),
                                   "source_url": "https://www.apabrasov.ro/avarie/x/", "source_name": apa.SOURCE_NAME,
                                   "archived_at": _fmt(now - timedelta(hours=2)), "archive_reason": "încheiată"}}}
    (tmp_path / "store.json").write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "arhiva.json").write_text(json.dumps(archive, ensure_ascii=False), encoding="utf-8")

    app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_template_filter(lambda a: "/", "article_url")  # filtru din web/app.py folosit de base.html
    web_av.register(app, {})
    app.config["AVARII_STORE"] = str(tmp_path / "store.json")
    with app.app_context():
        yield app.test_client(), web_av


def robots(html):
    return re.search(r'<meta name="robots" content="([^"]+)"', html).group(1)


def test_hub_lists_active_grouped_with_sources(client):
    c, _ = client
    r = c.get("/avarii-brasov")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and robots(html).startswith("index")
    assert "Săcele" in html and "Strada Oituz" in html and "mâine" in html
    assert "Bod" in html and "ACUM" in html and "Spărtură conductă".lower() in html
    assert "AEROPORTULUI" not in html  # s-a terminat acum o oră
    assert 'href="https://www.apabrasov.ro/avarie/bod/"' in html
    assert "Actualizat la" in html
    assert html.index('id="curent"') < html.index('id="apa"') < html.index('id="gaz"')
    ld = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    page = next(x for x in ld if x["@type"] == "CollectionPage")
    types = {e["@type"] for e in page["mainEntity"]["itemListElement"]}
    assert types == {"SpecialAnnouncement"} and page["mainEntity"]["numberOfItems"] == 2


def test_locality_pages_index_only_with_items(client):
    c, _ = client
    html = c.get("/avarii-brasov/sacele").get_data(as_text=True)
    assert robots(html).startswith("index") and "Avarii în Săcele" in html
    assert '<link rel="canonical" href="https://kronpapir.ro/avarii-brasov/sacele">' in html
    empty = c.get("/avarii-brasov/ghimbav")
    html = empty.get_data(as_text=True)
    assert empty.status_code == 200 and robots(html).startswith("noindex")
    assert "Încheiate recent în Ghimbav" in html and "Lungă" in html
    assert c.get("/avarii-brasov/Sacele").status_code == 301
    assert c.get("/avarii-brasov/sfantu-gheorghe").status_code == 404


def test_sitemap_entries_only_localities_with_items(client):
    _, web_av = client
    locs = [e["loc"] for e in web_av.sitemap_entries()]
    assert locs == ["https://kronpapir.ro/avarii-brasov", "https://kronpapir.ro/avarii-brasov/bod",
                    "https://kronpapir.ro/avarii-brasov/sacele"]


def test_when_text():
    from web import avarii as web_av
    now = datetime(2026, 12, 9, 12, 0, tzinfo=TZ)
    assert web_av.when_text({"start": "2026-12-11T09:00", "end": "2026-12-11T15:00"}, now) == "vineri, 11 decembrie, 09:00–15:00"
    assert web_av.when_text({"start": "2026-12-09T11:00"}, now) == "azi, de la 11:00; ora de final nu e anunțată"
    assert web_av.when_text({"start": None, "reported": "2026-12-09T10:42"}, now).startswith("anunțată azi, la 10:42")


# ---------- numele străzilor la afișare ----------

@pytest.mark.parametrize("raw, shown", [
    ("Strada ARGINTULUI 1-13", "Strada Argintului 1-13"),
    ("Strada ALEEA CORNISEI", "Aleea Cornisei"),
    ("Strada BULEVARDUL EROILOR 5", "Bulevardul Eroilor 5"),
    ("Strada CALEA FAGARASULUI", "Calea Fagarasului"),
    ("Strada PIAȚA SFATULUI", "Piața Sfatului"),
    ("Str. SOSEAUA CRISTIANULUI", "Șoseaua Cristianului"),
    ("Strada ȘTEFAN CEL MARE", "Strada Ștefan cel Mare"),
    ("Strada LUNCA LUI PAVEL", "Strada Lunca lui Pavel"),
    ("Strada CAROL I", "Strada Carol I"),
    ("Strada IOAN V. SOCEC 77-109, 30-88", "Strada Ioan V. Socec 77-109, 30-88"),
    ("Strada SAINT-EXUPERY", "Strada Saint-Exupery"),
    ("Loc: TARLUNGENI, Strada: HARMANULUI", "Loc: Tarlungeni, Strada: Harmanului"),
    ("Str. Aurel Vlaicu nr. 72", "Str. Aurel Vlaicu nr. 72"),   # deja scris corect: neatins
    ("Școlii", "Școlii"),
])
def test_street_name_for_display(raw, shown):
    from web.avarii import street_name
    assert street_name(raw) == shown


def test_lines_format_streets_but_leave_item_unchanged():
    from web.avarii import lines
    item = {"strazi": ["Strada ALEEA CORNISEI", "Strada ARGINTULUI 1-13"]}
    assert lines(item) == ["Aleea Cornisei", "Strada Argintului 1-13"]
    assert item["strazi"] == ["Strada ALEEA CORNISEI", "Strada ARGINTULUI 1-13"]
    work = {"lucrari": [["Strada NICOVALEI 3", "Remediere avarie conductă"]]}
    assert lines(work) == ["Strada Nicovalei 3: remediere avarie conductă"]
