"""Statisticile interne: scriere sigură între procese și recuperarea fișierelor stricate."""
import json
from multiprocessing import Process

from web import app as webapp


def _view(path="/local"):
    return {"path": path, "referrer": "direct", "utm_source": "", "utm_medium": "",
            "utm_campaign": "", "timestamp": "2026-12-09T10:00:00"}


def _worker(d, n):
    webapp.ANALYTICS_DIR = d
    for _ in range(n):
        webapp.record_view(_view(), today="2026-12-09")


def test_parallel_processes_do_not_corrupt(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    procs = [Process(target=_worker, args=(tmp_path, 40)) for _ in range(4)]
    [p.start() for p in procs]
    [p.join() for p in procs]
    data = json.loads((tmp_path / "2026-12-09.json").read_text())
    assert data["total_views"] == 160 and data["pages"]["/local"] == 160


def test_corrupt_file_is_kept_aside_and_counting_continues(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    (tmp_path / "2026-12-09.json").write_text('{"date": "2026-12-09", "total_views": 5, "pages": {"/x')
    webapp.record_view(_view(), today="2026-12-09")
    data = json.loads((tmp_path / "2026-12-09.json").read_text())
    assert data["total_views"] == 1
    assert list(tmp_path.glob("2026-12-09.corrupt-*"))


def test_only_existing_pages_from_people_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    seen = []
    monkeypatch.setattr(webapp, "record_view", lambda v, today=None: seen.append(v["path"]))
    bots = []
    monkeypatch.setattr(webapp, "record_bot_view", lambda today=None: bots.append(1))
    c = webapp.app.test_client()
    browser = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/130", "Accept-Language": "ro-RO,ro;q=0.9"}
    c.get("/.env", headers=browser)
    c.get("/robots.txt", headers=browser)
    c.get("/politica-editoriala", headers={"User-Agent": "GPTBot/1.2"})
    # fără Accept-Language: script, nu browser
    c.get("/politica-editoriala", headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/130"})
    c.get("/politica-editoriala", headers={**browser, "Sec-Purpose": "prefetch"})
    c.get("/politica-editoriala", headers=browser)
    assert seen == ["/politica-editoriala"]
    assert len(bots) == 2


def test_unique_visitors_and_bot_views(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    c = webapp.app.test_client()
    a = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/130", "Accept-Language": "ro"}
    b = {"User-Agent": "Mozilla/5.0 (Macintosh) Safari/605.1.15 Version/18", "Accept-Language": "ro"}
    for h in (a, a, b):
        c.get("/politica-editoriala", headers=h)
    c.get("/politica-editoriala", headers={"User-Agent": "GPTBot/1.2"})
    day = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert day["total_views"] == 3
    assert day["unique_visitors"] == 2
    assert day["bot_views"] == 1
    assert "visitor" not in day["views"][-1]  # id-ul anonim nu intră în jurnalul de vizite


def test_ads_txt_only_with_real_publisher_id(monkeypatch):
    c = webapp.app.test_client()
    monkeypatch.setattr(webapp, "ADSENSE_CLIENT_ID", "ca-pub-XXXXXXXXXXXXXXXX")
    assert c.get("/ads.txt").status_code == 404
    monkeypatch.setattr(webapp, "ADSENSE_CLIENT_ID", "ca-pub-1234567890123456")
    r = c.get("/ads.txt")
    assert r.data.decode() == "google.com, pub-1234567890123456, DIRECT, f08c47fec0942fa0\n"


def test_pages_render_without_adsense_or_fake_ga():
    html = webapp.app.test_client().get("/politica-editoriala").data.decode()
    assert "adsbygoogle.js" not in html and "G-XXXXXXXXXX" not in html
    assert "cookie-accept" in html


def test_snowflake_on_banner_only_in_winter(monkeypatch):
    from datetime import datetime as real_dt

    class FakeDT(real_dt):
        month_value = 12

        @classmethod
        def now(cls, tz=None):
            return real_dt(2026, cls.month_value, 15, 12, 0, tzinfo=tz)
    monkeypatch.setattr(webapp, "datetime", FakeDT)
    c = webapp.app.test_client()
    assert 'class="header-snowflake"' in c.get("/politica-editoriala").data.decode()
    FakeDT.month_value = 7
    assert 'class="header-snowflake"' not in c.get("/politica-editoriala").data.decode()
