"""Autobuzul 20 spre Poiana Brașov: parserul afișajului RAT, rularea, pagina și caseta de pe prima pagină (fără rețea)."""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from flask import Flask, render_template

from sources.http import FetchError
from sources.iarna import autobuz as ab
from web import iarna as iarna_web

TZ = ZoneInfo("Europe/Bucharest")
ROOT = Path(__file__).resolve().parent.parent
WED = datetime(2026, 12, 9, 21, 48, tzinfo=TZ)        # miercuri seara
SAT = datetime(2026, 12, 12, 6, 10, tzinfo=TZ)        # sâmbătă dimineața


def _hours(rows):
    out = []
    for h, mins in rows:
        out.append(f'<div id="web_class_hours" > {h:02d} </div>\n<div id="web_class_minutes" > &nbsp;\n')
        out += [f'   <div id="web_min" > {m:02d} </div>\n' for m in mins]
        if not mins:
            out.append(" -- ")
        out.append("</div>\n")
    return "".join(out)


def station(weekday, weekend, valid="05.06.2026"):
    """Ca pagina RAT: titlul de weekend cu entități fără „;” și „Ă” scris ca &#195; (Ã)."""
    return f"""<html><body>
<div id="web_pdf_icon"> <a href="../20-pdf/linia_20_Livada_Postei_Poiana_Brasov_Livada_Postei.pdf" target="_top"> PDF </a></div>
<div id="web_valabil"> Valabil din <b>{valid} </b></div>
<div id="tabele"><div id="tabel2">
<div id="web_class_title" style="border-top-left-radius:5px;"> LUNI-VINERI
</div>
<div id="web_class_hours"> Ora </div><div id="web_class_minutes" style="text-align: center;"> Minutul </div>
<div id="web_class_hours" > 05</div><div id="web_class_minutes" > &nbsp; -- </div>
{_hours(weekday)}
</div><div id="tabel2">
<div id="web_class_title" style="border-top-right-radius:5px;"> S&#194MB&#195T&#195 - DUMINIC&#195
</div>
<div id="web_class_hours"> Ora </div><div id="web_class_minutes"> Minutul </div>
{_hours(weekend)}
</div></div>
Nota : Numarul de curse se suplimenteaza in functie de fluxul de calatori.
</body></html>""".encode()


STOPS = b"""<div class="list_sus"><a href="line_20_1_cl2_ro.html" target="MainFrame"><b>Livada Postei</b></a></div>
<div class="list_statie"><a href="line_20_2_cl2_ro.html" target="MainFrame"><b>Warte</b></a></div>
<div class="list_statie"><a href="line_20_3_cl2_ro.html" target="MainFrame"><b>Dupa Iniste</b></a></div>
<div class="list_jos"><a href="../20-intors.html" target="_top"><b>Poiana Brasov</b></a></div>"""

DUS = station([(6, [0, 30]), (21, [0, 30]), (22, [0, 30]), (23, [0])], [(6, [30]), (7, [0, 20, 40]), (23, [0])])
INTORS = station([(6, [30, 55]), (22, [30]), (23, [59])], [(6, [55]), (7, [30, 50])])


class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls, self.requests_made = pages, [], 0

    def get(self, url, accept="*/*", max_bytes=5_000_000):
        self.calls.append(url)
        self.requests_made += 1
        page = self.pages.get(url)
        if isinstance(page, Exception):
            raise page
        if page is None:
            raise FetchError(f"404 {url}")
        return page


def pages(dus=DUS, intors=INTORS, stops=STOPS):
    return {ab.DIRECTIONS["spre_poiana"]["frame"]: dus, ab.DIRECTIONS["spre_oras"]["frame"]: intors, ab.STOPS_URL: stops}


def test_parse_weekday_and_weekend_with_rat_entities():
    p = ab.parse(DUS)
    assert p["days"]["lucru"] == ["06:00", "06:30", "21:00", "21:30", "22:00", "22:30", "23:00"]
    assert p["days"]["weekend"] == ["06:30", "07:00", "07:20", "07:40", "23:00"]
    assert p["valid_from"] == "2026-06-05"
    assert p["pdf_url"].endswith("/20-pdf/linia_20_Livada_Postei_Poiana_Brasov_Livada_Postei.pdf")
    assert p["note"].startswith("Numarul de curse")


def test_parse_without_times_fails():
    with pytest.raises(ValueError):
        ab.parse(b"<html>pagina RAT in mentenanta</html>")


def test_stops_include_terminal_and_diacritics():
    assert ab.parse_stops(STOPS) == ["Livada Poștei", "Warte", "După Iniște", "Poiana Brașov"]


def test_failed_fetch_keeps_last_good_timetable(tmp_path):
    ab.run(tmp_path, now=WED, client=FakeClient(pages()))
    report = ab.run(tmp_path, now=WED + timedelta(hours=8), client=FakeClient(pages(intors=FetchError("500"))))
    state = ab.load(tmp_path)
    assert "error" in report and state["source"]["ok"] is False
    assert state["source"]["fetched_at"] == WED.isoformat(timespec="seconds")
    assert state["directions"]["spre_oras"]["days"]["lucru"][0] == "06:30"


def _app(data_dir):
    app = Flask("test_bus", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_template_filter(lambda a: "#", "article_url")
    app.config["IARNA_DATA_DIR"] = str(data_dir)
    iarna_web.register(app, {})
    return app


@pytest.fixture
def at(tmp_path, monkeypatch):
    monkeypatch.delenv("IARNA_AUTOBUZ", raising=False)
    monkeypatch.setenv("IARNA_METEOALARM", "off")
    monkeypatch.setenv("IARNA_ANM", "off")
    ab.run(tmp_path, now=WED, client=FakeClient(pages()))
    iarna_web._cache.clear()
    app = _app(tmp_path / "iarna")

    def get(when, path="/iarna-brasov/autobuz-20-poiana-brasov"):
        monkeypatch.setattr(iarna_web, "now_local", lambda: when)
        return app, app.test_client().get(path)
    return get


def test_next_departures_weekday_evening(at):
    _, resp = at(WED)
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "<b>22:00</b><span>în 12 min</span>" in html and "<b>21:30</b>" not in html.split("data-bus-next")[1][:200]
    assert "Program RAT valabil din 5 iunie 2026" in html and "zi lucrătoare" in html
    assert "Livada Poștei" in html and "După Iniște" in html                     # traseul
    assert 'href="https://www.ratbv.ro/afisaje/20-dus.html"' in html


def test_weekend_uses_weekend_table(at):
    v = None
    app, _ = at(SAT)
    with app.test_request_context():
        v = iarna_web.view(SAT)
    nxt = v["bus"]["directions"][0]["next"]
    assert [n["time"] for n in nxt] == ["06:30", "07:00", "07:20", "07:40"] and v["bus"]["today"] == "weekend"


def test_after_last_bus_shows_first_of_tomorrow(at):
    app, _ = at(WED.replace(hour=23, minute=30))
    with app.test_request_context():
        d = iarna_web.view(WED.replace(hour=23, minute=30))["bus"]["directions"][0]
    assert d["next"] == [] and d["first_tomorrow"] == "06:00"
    # vineri seara: mâine e sâmbătă, deci prima cursă e din tabelul de weekend
    fri = WED.replace(day=11, hour=23, minute=30)
    with app.test_request_context():
        d = iarna_web.view(fri)["bus"]["directions"][0]
    assert d["first_tomorrow"] == "06:30"


def test_old_timetable_is_not_shown(at):
    _, resp = at(WED + timedelta(days=4))
    html = resp.get_data(as_text=True)
    assert "Nu avem date proaspete despre programul autobuzului 20" in html and "data-bus-next" not in html


def test_hub_has_bus_tile_and_block(at):
    _, resp = at(WED, "/iarna-brasov")
    html = resp.get_data(as_text=True)
    assert "Autobuzul 20 spre Poiana" in html and 'href="#autobuz"' in html and 'id="autobuz"' in html


def test_bus_page_can_be_switched_off(at, monkeypatch):
    monkeypatch.setenv("IARNA_AUTOBUZ", "off")
    assert at(WED)[1].status_code == 404
    assert "autobuz" not in at(WED, "/iarna-brasov")[1].get_data(as_text=True).split('class="ia-nav"')[1][:600]


def test_home_box_only_in_season(at):
    app, _ = at(WED)
    with app.test_request_context():
        box = iarna_web.home_box(WED)
        assert box and box["bus"]["directions"][0]["next"][0]["time"] == "22:00"
        html = render_template("_iarna_home.html", winter=box, iw_where="mobile")
        assert "iw-mobile" in html and "din Livada Poștei" in html
        assert iarna_web.home_box(WED.replace(month=7)) is None


def test_home_box_never_raises(at, monkeypatch):
    app, _ = at(WED)
    monkeypatch.setattr(iarna_web, "view", lambda now=None: 1 / 0)
    with app.test_request_context():
        assert iarna_web.home_box(WED) is None


def test_never_fetched_timetable_hides_block(tmp_path, monkeypatch):
    monkeypatch.setenv("IARNA_METEOALARM", "off")
    iarna_web._cache.clear()
    monkeypatch.setattr(iarna_web, "now_local", lambda: WED)
    app = _app(tmp_path / "iarna")
    with app.test_request_context():
        assert iarna_web.view(WED)["bus"] is None
