"""Avertizările ANM prin MeteoAlarm: parserul, rularea și pagina (fără rețea).

Termenii MeteoAlarm cer: textul original lângă rezumat, numele ANM, ora emiterii, link la
www.meteoalarm.org, date de cel mult 10 minute și disclaimerul despre întârzieri.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from flask import Flask

from sources.http import FetchError
from sources.iarna import meteoalarm as ma
from web import iarna as iarna_web

TZ = ZoneInfo("Europe/Bucharest")
ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 9, 17, 0, tzinfo=TZ)
CAP1 = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-romania/aaa"
CAP2 = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-romania/bbb"


def _entry(ident, nuts, level, cap, onset, expires, typ=1, msg="Alert"):
    return f"""<entry>
    <cap:geocode><valueName>NUTS3</valueName><value>{nuts}</value></cap:geocode>
    <link title="Brașov" href="https://meteoalarm.org?geocode=EMMA_ID:RO034" hreflang="en"/>
    <cap:areaDesc>Brașov</cap:areaDesc>
    <cap:event>awareness_type={typ}, awareness_level={level}</cap:event>
    <cap:sent>2026-12-08T08:16:57+00:00</cap:sent>
    <cap:expires>{expires}</cap:expires>
    <cap:onset>{onset}</cap:onset>
    <cap:message_type>{msg}</cap:message_type>
    <cap:identifier>{ident}</cap:identifier>
    <link type="application/cap+xml" href="{cap}"/>
    <title>Warning</title>
  </entry>"""


def feed(*entries):
    return ("""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2">"""
            + "".join(entries) + "</feed>").encode()


FEED = feed(
    _entry("RO.1", "RO122", 3, CAP1, "2026-12-09T12:00:00+00:00", "2026-12-09T20:00:00+00:00"),
    _entry("RO.1", "RO122", 3, CAP1, "2026-12-09T12:00:00+00:00", "2026-12-09T20:00:00+00:00"),  # dublură
    _entry("RO.2", "RO123", 2, CAP2, "2026-12-09T12:00:00+00:00", "2026-12-09T20:00:00+00:00"),  # Covasna
    _entry("RO.3", "RO122", 1, CAP2, "2026-12-09T12:00:00+00:00", "2026-12-09T20:00:00+00:00"),  # verde
)
TEXT = "În zona de munte vântul va avea intensificări, cu rafale de 90-110 km/h, și va fi viscol."
CAP_XML = f"""<?xml version="1.0" encoding="utf-8"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
  <identifier>RO.1</identifier><sent>2026-12-08T10:16:57+02:00</sent><msgType>Alert</msgType>
  <info><language>ro-RO</language><event>awareness_type=1, awareness_level=3</event>
    <onset>2026-12-09T14:00:00+02:00</onset><expires>2026-12-09T22:00:00+02:00</expires>
    <senderName>Administrația Națională de Meteorologie</senderName>
    <headline>{TEXT}</headline><description>{TEXT}</description></info>
  <info><language>en-GB</language><description>In the mountain area wind gusts...</description></info>
</alert>""".encode()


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


def test_parse_feed_keeps_brasov_yellow_and_up_once():
    entries = ma.parse_feed(FEED)
    assert [(e["identifier"], e["level"]) for e in entries] == [("RO.1", 3)]
    assert entries[0]["cap_url"] == CAP1


def test_cancel_messages_are_skipped():
    raw = feed(_entry("RO.9", "RO122", 2, CAP1, "x", "y", msg="Cancel"))
    assert ma.parse_feed(raw) == []


def test_build_keeps_original_text_issue_time_and_sender():
    w = ma.build(ma.parse_feed(FEED)[0], ma.parse_cap(CAP_XML), "t")
    assert w["original_text"] == TEXT                       # textul ANM nemodificat, în română
    assert w["issued"] == "2026-12-08T10:16"                # ora emiterii
    assert w["sender"] == "Administrația Națională de Meteorologie"
    assert (w["code"], w["type_name"], w["max_gust_kmh"]) == ("portocaliu", "Vânt", 110)
    assert (w["start"], w["expires"]) == ("2026-12-09T14:00", "2026-12-09T22:00")


def test_run_fetches_cap_once_and_archives_withdrawn(tmp_path):
    client = FakeClient({ma.FEED_URL: FEED, CAP1: CAP_XML})
    assert ma.run(tmp_path, now=NOW, client=client)["active"] == 1
    client2 = FakeClient({ma.FEED_URL: FEED})               # al doilea ciclu: fără cererea CAP
    ma.run(tmp_path, now=NOW + timedelta(minutes=3), client=client2)
    assert client2.calls == [ma.FEED_URL]
    ma.run(tmp_path, now=NOW + timedelta(minutes=6), client=FakeClient({ma.FEED_URL: feed()}))
    state = ma.load(tmp_path)
    assert state["warnings"] == [] and list(state["ended"].values())[0]["archive_reason"] == "retrasă de ANM"


def test_failed_fetch_keeps_last_good_time(tmp_path):
    ma.run(tmp_path, now=NOW, client=FakeClient({ma.FEED_URL: FEED, CAP1: CAP_XML}))
    report = ma.run(tmp_path, now=NOW + timedelta(minutes=3), client=FakeClient({ma.FEED_URL: FetchError("500")}))
    state = ma.load(tmp_path)
    assert "error" in report and state["source"]["ok"] is False
    assert state["source"]["fetched_at"] == NOW.isoformat(timespec="seconds")


def _app(data_dir):
    app = Flask("test_ma", template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_template_filter(lambda a: "#", "article_url")
    app.config["IARNA_DATA_DIR"] = str(data_dir)
    iarna_web.register(app, {})
    return app


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("IARNA_ANM", "off")
    monkeypatch.delenv("IARNA_METEOALARM", raising=False)    # implicit pornit
    ma.run(tmp_path, now=NOW, client=FakeClient({ma.FEED_URL: FEED, CAP1: CAP_XML}))
    iarna_web._cache.clear()

    def at(when, path="/iarna-brasov/avertizari-meteo"):
        monkeypatch.setattr(iarna_web, "now_local", lambda: when)
        return _app(tmp_path / "iarna").test_client().get(path)
    return at


def test_page_meets_meteoalarm_terms(page):
    resp = page(NOW + timedelta(minutes=4))
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Cod portocaliu" in html and TEXT.replace("ă", "ă") in html          # rezumat + original
    assert "Emisă de Administrația Națională de Meteorologie la 8 decembrie 2026, 10:16" in html
    assert 'href="https://meteoalarm.org/en/live/"' in html
    assert "Time delays between this website and the" in html                  # disclaimerul cerut
    assert "Între acest site și www.meteoalarm.org pot exista întârzieri" in html


def test_page_hides_warnings_when_data_older_than_limit(page):
    html = page(NOW + timedelta(minutes=9)).get_data(as_text=True)
    assert "Cod portocaliu" not in html and "Nu avem date proaspete" in html
    assert "meteoalarm.org/en/live/region/RO" in html


def test_hub_shows_warnings_with_anm_off(page):
    html = page(NOW + timedelta(minutes=2), "/iarna-brasov").get_data(as_text=True)
    assert "Cod portocaliu" in html and "Stratul de zăpadă" not in html


def test_expired_warnings_still_in_feed_are_not_refetched(tmp_path):
    late = NOW + timedelta(hours=8)                          # după expirare, dar încă în flux
    ma.run(tmp_path, now=late, client=FakeClient({ma.FEED_URL: FEED, CAP1: CAP_XML}))
    client = FakeClient({ma.FEED_URL: FEED})
    ma.run(tmp_path, now=late + timedelta(minutes=3), client=client)
    assert client.calls == [ma.FEED_URL]
    assert ma.load(tmp_path)["warnings"] == []
