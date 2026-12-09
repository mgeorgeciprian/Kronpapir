"""Orarele RAT Brașov: sources/ratbv.py (parsare, verificare zilnică, erori) și web/ratbv.py (pagini, plecări).

Run: PYTHONDONTWRITEBYTECODE=1 python -m pytest tests/test_ratbv.py -q
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("FLASK_SECRET_KEY", "fake-test-secret")
os.environ.setdefault("ADMIN_PASSWORD", "fake-test-password")

from sources import ratbv  # noqa: E402
from sources.http import FetchError  # noqa: E402

A = ratbv.AFISAJE
INDEX = b'<a href="https://www.ratbv.ro/afisaje/5-dus.html">5</a> <a href="/afisaje/5m-dus.html">5m</a>' + \
    b"".join(f'<a href="/afisaje/{i}-dus.html">x</a>'.encode() for i in range(100, 110))


def frameset(code, d, a, b):
    return (f'<title>Linia {code} - directie {a} - {b} </title><frame name="MainFrame" '
            f'src="{code}-{d}/line_{code}_1_cl2_ro.html">').encode()


def stop_list(code, names, back):
    out = "".join(f'<a href="line_{code}_{i + 1}_cl2_ro.html" target="MainFrame" onclick="x">\n <b>{n}</b>'
                  for i, n in enumerate(names))
    return (out + f'<a href="../{code}-{back}.html" target="_top">\n <b>Capat</b>').encode()


def times_page(valid="07.09.2026", offset=0, saturday_sunday_split=False):
    def table(title, hours):
        body = "".join(f'<div id="web_class_hours">{h}</div><div id="web_min">{m + offset:02d}</div>' for h, m in hours)
        return f'<div id="web_class_title">{title}</div>{body}'
    weekend = (table("S&#194MB&#195T&#195", [(8, 0)]) + table("DUMINIC&#195", [(9, 0)])) if saturday_sunday_split \
        else table("S&#194MB&#195T&#195 - DUMINIC&#195", [(8, 0), (20, 30)])
    return (f'Valabil din <b>{valid}</b><a href="../5-pdf/linia_5.pdf">pdf</a>'
            + table("LUNI-VINERI", [(5, 30), (5, 48), (6, 0), (23, 10)]) + weekend).encode()


class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, accept="*/*"):
        self.calls.append(url)
        page = self.pages.get(url)
        if page is None:
            raise FetchError(f"HTTP 404 pentru {url}")
        return page


def site(valid="07.09.2026"):
    pages = {ratbv.INDEX_URL: INDEX,
             f"{A}/5-dus.html": frameset("5", "dus", "Stad. Municipal", "Roman"),
             f"{A}/5-dus/div_list_ro.html": stop_list("5", ["Stad. Municipal", "Livada Postei"], "intors"),
             f"{A}/5-dus/line_5_1_cl2_ro.html": times_page(valid),
             f"{A}/5-dus/line_5_2_cl2_ro.html": times_page(valid, offset=4),
             f"{A}/5-intors.html": frameset("5", "intors", "Roman", "Stad. Municipal"),
             f"{A}/5-intors/div_list_ro.html": stop_list("5", ["Roman"], "dus"),
             f"{A}/5-intors/line_5_1_cl2_ro.html": times_page(valid),
             f"{A}/5m-dus.html": frameset("5m", "dus", "Magurele", "Stad. Municipal"),
             f"{A}/5m-dus/div_list_ro.html": stop_list("5m", ["Magurele", "Livada Postei"], "intors"),
             f"{A}/5m-dus/line_5m_1_cl2_ro.html": times_page(saturday_sunday_split=True),
             f"{A}/5m-dus/line_5m_2_cl2_ro.html": times_page(offset=9, saturday_sunday_split=True)}
    return pages


class ParseTests(unittest.TestCase):
    def test_index(self):
        codes = ratbv.parse_index(INDEX + b'<a href="/afisaje/5-dus.html">5 iar</a>')
        self.assertEqual(codes[:2], ["5", "5m"])
        self.assertEqual(codes.count("5"), 1)

    def test_frameset(self):
        f = ratbv.parse_frameset(frameset("5", "dus", "Livada Postei", "Triaj"))
        self.assertEqual((f["from"], f["to"], f["first"]), ("Livada Poștei", "Triaj", "5-dus/line_5_1_cl2_ro.html"))

    def test_stops_last_is_terminal(self):
        s = ratbv.parse_stops(stop_list("5", ["Stad. Municipal", "Spitalul Judetean"], "intors"))
        self.assertEqual(s, [("Stad. Municipal", "line_5_1_cl2_ro.html"), ("Spitalul Județean", "line_5_2_cl2_ro.html"),
                             ("Capat", None)])

    def test_times_and_day_types(self):
        t = ratbv.parse_times(times_page())
        self.assertEqual(t["valid_from"], "2026-09-07")
        self.assertEqual(t["days"]["lucru"], ["05:30", "05:48", "06:00", "23:10"])
        self.assertEqual(t["days"]["weekend"], ["08:00", "20:30"])
        self.assertTrue(t["pdf"].endswith("/5-pdf/linia_5.pdf"))
        split = ratbv.parse_times(times_page(saturday_sunday_split=True))["days"]
        self.assertEqual((split["sambata"], split["duminica"]), (["08:00"], ["09:00"]))

    def test_page_without_times_is_an_error(self):
        with self.assertRaises(ValueError):
            ratbv.parse_times(b"<html>pagina in lucru</html>")

    def test_slug_and_names(self):
        self.assertEqual(ratbv.slug("Livada Poștei"), "livada-postei")
        self.assertEqual(ratbv.nice("Spitalul  Judetean"), "Spitalul Județean")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_job(self, pages, now=datetime(2026, 12, 10, 3, 0), **kw):
        client = FakeClient(pages)
        kw.setdefault("only", {"5", "5m"})   # liniile 100–109 din index sunt doar umplutură
        return client, ratbv.run(self.tmp.name, client=client, now=now, **kw)

    def test_full_first_run(self):
        _, report = self.run_job(site())
        self.assertEqual(sorted(report["updated"]), ["5-dus", "5-intors", "5m-dus"])
        self.assertEqual(report["errors"], {})            # 5m-intors: 404 = linie cu o singură direcție
        line = ratbv.load(self.tmp.name)["lines"]["5"]["directions"]["dus"]
        self.assertEqual([s["name"] for s in line["stops"]], ["Stad. Municipal", "Livada Poștei", "Capat"])
        self.assertEqual(line["stops"][1]["days"]["lucru"][0], "05:34")
        self.assertEqual(line["stops"][2]["days"], {})

    def test_daily_check_reads_only_first_stops(self):
        self.run_job(site())
        client, report = self.run_job(site(), now=datetime(2026, 12, 11, 3, 0))
        self.assertEqual(report["unchanged"], 3)
        self.assertNotIn(f"{A}/5-dus/line_5_2_cl2_ro.html", client.calls)
        d = ratbv.load(self.tmp.name)["lines"]["5"]["directions"]["dus"]
        self.assertEqual(d["checked_at"], "2026-12-11T03:00:00")
        self.assertEqual(d["fetched_at"], "2026-12-10T03:00:00")

    def test_new_timetable_rereads_all_stops(self):
        self.run_job(site())
        client, report = self.run_job(site(valid="01.01.2027"), now=datetime(2026, 12, 11, 3, 0))
        self.assertIn("5-dus", report["updated"])
        self.assertIn(f"{A}/5-dus/line_5_2_cl2_ro.html", client.calls)

    def test_failed_direction_keeps_old_data(self):
        self.run_job(site())
        pages = site()
        del pages[f"{A}/5-dus/div_list_ro.html"]
        _, report = self.run_job(pages, now=datetime(2026, 12, 11, 3, 0))
        self.assertIn("5-dus", report["errors"])
        d = ratbv.load(self.tmp.name)["lines"]["5"]["directions"]["dus"]
        self.assertEqual(len(d["stops"]), 3)
        self.assertIn("404", d["error"])

    def test_incomplete_index_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_job({ratbv.INDEX_URL: b'<a href="/afisaje/5-dus.html">5</a>'})


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        ratbv.run(cls.tmp.name, client=FakeClient(site()), now=datetime(2026, 12, 10, 3, 0), only={"5", "5m"})
        from web import app as webapp
        from web import ratbv as ratbv_web
        cls.web = ratbv_web
        cls.client = webapp.app.test_client()
        cls.patch = mock.patch.object(ratbv, "data_path", lambda data_dir=None: Path(cls.tmp.name) / "ratbv" / "linii.json")
        cls.patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.tmp.cleanup()

    def at(self, when):
        return mock.patch.object(self.web, "now_local", return_value=when)

    def test_next_departures_weekday(self):
        with self.at(datetime(2026, 12, 10, 5, 40)):   # joi
            v = self.web.stop_view("livada-postei")
        r5 = next(r for r in v["rows"] if r["code"] == "5")
        self.assertEqual([n["time"] for n in r5["next"]], ["05:52", "06:04", "23:14"])
        self.assertEqual(r5["next"][0]["in_min"], 12)
        self.assertEqual(v["rows"][0]["code"], "5")      # cea mai apropiată plecare prima
        self.assertEqual(v["codes"], ["5", "5m"])

    def test_saturday_uses_split_table(self):
        with self.at(datetime(2026, 12, 12, 7, 0)):    # sâmbătă
            v = self.web.stop_view("livada-postei")
        r5m = next(r for r in v["rows"] if r["code"] == "5m")
        self.assertEqual([n["time"] for n in r5m["next"]], ["08:09"])
        r5 = next(r for r in v["rows"] if r["code"] == "5")
        self.assertEqual(r5["next"][0]["time"], "08:04")

    def test_after_last_departure_shows_tomorrow(self):
        with self.at(datetime(2026, 12, 10, 23, 50)):
            nxt, tomorrow = self.web.next_departures({"lucru": ["05:30", "23:10"]}, self.web.now_local())
        self.assertEqual((nxt, tomorrow), ([], "05:30"))

    def test_stale_timetable_hides_next_departures(self):
        with self.at(datetime(2026, 12, 20, 8, 0)):
            v = self.web.line_view("5")
        self.assertFalse(v["directions"][0]["fresh"])
        self.assertEqual(v["directions"][0]["stops"][0]["next"], [])

    def test_pages(self):
        with self.at(datetime(2026, 12, 10, 5, 40)):
            hub = self.client.get("/autobuze-brasov").get_data(as_text=True)
            line = self.client.get("/autobuze-brasov/linia-5m")
            stop = self.client.get("/autobuze-brasov/statia-livada-postei").get_data(as_text=True)
            upper = self.client.get("/autobuze-brasov/linia-5M")
            missing = self.client.get("/autobuze-brasov/linia-77")
            terminal_only = self.client.get("/autobuze-brasov/statia-capat")
        self.assertIn("Linii urbane", hub)
        self.assertIn("Livada Poștei", hub)
        self.assertEqual(line.status_code, 200)
        self.assertIn("Linia 5m RAT Brașov: Măgurele – Stad. Municipal", line.get_data(as_text=True))
        self.assertIn("Stația Livada Poștei", stop)
        self.assertIn("în 12 min", stop)
        self.assertEqual((upper.status_code, upper.headers["Location"]), (301, "/autobuze-brasov/linia-5m"))
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(terminal_only.status_code, 404)

    def test_sitemap(self):
        locs = [e["loc"] for e in self.web.sitemap_entries()]
        self.assertIn("https://kronpapir.ro/autobuze-brasov/linia-5m", locs)
        self.assertIn("https://kronpapir.ro/autobuze-brasov/statia-livada-postei", locs)
        self.assertNotIn("https://kronpapir.ro/autobuze-brasov/statia-capat", locs)


if __name__ == "__main__":
    unittest.main()
