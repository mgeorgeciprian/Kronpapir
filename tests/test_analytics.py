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


BROWSER = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/130", "Accept-Language": "ro-RO,ro;q=0.9"}


def test_beacon_counts_confirmed_visitors_separately(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    monkeypatch.setattr(webapp, "_analytics_day", lambda dt=None: "2026-12-13")
    c = webapp.app.test_client()
    other = {**BROWSER, "User-Agent": "Mozilla/5.0 (Macintosh) Safari/605.1.15 Version/18"}
    # trei pagini încărcate, dar doar doi oameni au rulat JavaScript (unul de două ori)
    for headers in (BROWSER, other, {**BROWSER, "CF-Connecting-IP": "203.0.113.9"}):
        c.get("/politica-editoriala", headers=headers)
    assert c.post("/api/v", data="/politica-editoriala", headers=BROWSER).status_code == 204
    c.post("/api/v", data="/local", headers=BROWSER)
    c.post("/api/v", data="/politica-editoriala", headers=other)
    # ignorate: bot declarat, fără Accept-Language, cale invalidă, cale de admin
    c.post("/api/v", data="/x", headers={"User-Agent": "Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com)"})
    c.post("/api/v", data="/x", headers={"User-Agent": BROWSER["User-Agent"]})
    c.post("/api/v", data="https://evil.example/", headers=BROWSER)
    c.post("/api/v", data="/admin", headers=BROWSER)
    data = json.loads((tmp_path / "2026-12-13.json").read_text())
    assert data["unique_visitors"] == 3          # brut: trei combinații IP + browser
    assert data["human_visitors"] == 2           # confirmați de browser
    assert data["human_views"] == 3
    assert "/api/v" not in data["pages"]


def test_client_ip_ignores_spoofed_forwarded_for():
    with webapp.app.test_request_context(headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.7"}):
        assert webapp._client_ip() == "198.51.100.7"
    with webapp.app.test_request_context(headers={"X-Forwarded-For": "1.2.3.4", "CF-Connecting-IP": "203.0.113.9"}):
        assert webapp._client_ip() == "203.0.113.9"


def test_analytics_day_uses_bucharest_time():
    from datetime import datetime, timezone
    # 23:30 UTC pe 12 decembrie = 01:30 pe 13 decembrie la București
    assert webapp._analytics_day(datetime(2026, 12, 12, 23, 30, tzinfo=timezone.utc)) == "2026-12-13"


def test_dashboard_shows_confirmed_visitors(tmp_path, monkeypatch):
    monkeypatch.setattr(webapp, "ANALYTICS_DIR", tmp_path)
    day = webapp._analytics_day()
    (tmp_path / f"{day}.json").write_text(json.dumps({
        "date": day, "total_views": 900, "unique_visitors": 770, "human_visitors": 41, "humans": [],
        "pages": {}, "referrers": {}, "utm_sources": {}, "utm_campaigns": {}, "views": []}))
    c = webapp.app.test_client()
    with c.session_transaction() as s:
        s["admin_logged_in"] = True
    html = c.get("/admin").get_data(as_text=True)
    assert ">41<" in html.replace(" ", "") and "770 brut" in html
