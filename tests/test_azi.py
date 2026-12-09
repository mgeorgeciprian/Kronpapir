"""Banda „Azi în Brașov” (web/azi.py) și pagina /vremea-brasov (web/vreme.py).

Run: PYTHONDONTWRITEBYTECODE=1 python -m pytest tests/test_azi.py -q
"""
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("FLASK_SECRET_KEY", "fake-test-secret")
os.environ.setdefault("ADMIN_PASSWORD", "fake-test-password")

from web import azi  # noqa: E402
from web import vreme as vreme_web  # noqa: E402

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=ZoneInfo("Europe/Bucharest"))
METEO = {"now": {"temp": -4, "desc": "Cer parțial noros", "icon": "⛅", "wind_kmh": 7, "humidity": 78, "snow_cm": 2,
                 "at": "14:00", "by": "anm"},
         "days": [{"name": "Mâine", "max": 1, "min": -8, "icon": "☁️", "desc": "Înnorat", "precip": 0.5,
                   "date": "10 decembrie", "weekday": "joi"}],
         "hours": [], "air": {"pm25": 4.9, "pm10": 10.3, "sensors": 2, "level": 0, "label": "Bună",
                              "measured_at": "2026-12-09T14:50", "color": "#2e9e44", "humid": False},
         "warning": None, "sources": [], "updated": "2026-12-09T15:00"}
WINTER = {"bus_path": "/iarna-brasov/autobuz-20-poiana-brasov",
          "bus": {"directions": [{"key": "spre_poiana", "next": [{"time": "15:20", "in_min": 20}], "first_tomorrow": "06:00"}]}}


class StripTests(unittest.TestCase):
    def tiles(self, **kw):
        with mock.patch.object(azi, "outages_tile", return_value=None), \
             mock.patch.object(azi, "agenda_tile", return_value=None), \
             mock.patch.object(azi, "jobs_tile", return_value=None):
            return azi.strip(now=NOW, **kw)

    def test_weather_air_and_bus(self):
        t = self.tiles(meteo=METEO, winter=WINTER)
        self.assertEqual([x["key"] for x in t], ["vreme", "aer", "bus"])
        self.assertEqual(t[0]["value"], "-4°C")
        self.assertIn("mâine 1°/-8°", t[0]["sub"])
        self.assertEqual((t[2]["value"], t[2]["sub"]), ("15:20", "în 20 min"))

    def test_warning_comes_first(self):
        m = dict(METEO, warning={"code": "portocaliu", "path": "/iarna-brasov/avertizari-meteo"})
        t = self.tiles(meteo=m)
        self.assertEqual((t[0]["key"], t[0]["value"], t[0]["tone"]), ("cod", "Cod portocaliu", "c-portocaliu"))

    def test_bus_after_last_departure_shows_tomorrow(self):
        w = {"bus_path": "/x", "bus": {"directions": [{"key": "spre_poiana", "next": [], "first_tomorrow": "06:00"}]}}
        self.assertEqual(azi.bus_tile(w)["sub"], "prima cursă de mâine")
        self.assertIsNone(azi.bus_tile(None))

    def test_nothing_fresh_means_no_strip(self):
        self.assertEqual(self.tiles(meteo=None, winter=None), [])

    def test_broken_source_drops_only_its_tile(self):
        with mock.patch.object(azi, "outages_tile", side_effect=RuntimeError("stricat")), \
             mock.patch.object(azi, "agenda_tile", return_value=None), \
             mock.patch.object(azi, "jobs_tile", return_value={"key": "joburi", "icon": "", "label": "", "value": "",
                                                               "sub": "", "href": "/", "tone": ""}):
            t = azi.strip(meteo=METEO, now=NOW)
        self.assertEqual([x["key"] for x in t], ["vreme", "aer", "joburi"])

    def test_romanian_counts(self):
        self.assertEqual(azi._ro(1, "anunț", "anunțuri"), "1 anunț")
        self.assertEqual(azi._ro(5, "anunț", "anunțuri"), "5 anunțuri")
        self.assertEqual(azi._ro(283, "anunț", "anunțuri"), "283 de anunțuri")
        self.assertEqual(azi._ro(105, "anunț", "anunțuri"), "105 anunțuri")


class PageTests(unittest.TestCase):
    def setUp(self):
        from web import app as webapp
        self.client = webapp.app.test_client()

    def test_page_with_data(self):
        page = dict(METEO, hours=[{"time": "16:00", "temp": -3, "icon": "☁️", "desc": "Înnorat", "precip": 0.2,
                                   "wind_kmh": 5, "tomorrow": False}])
        with mock.patch.object(vreme_web, "page_data", return_value=page):
            r = self.client.get("/vremea-brasov")
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        for text in ("<h1>Vremea în Brașov</h1>", "-4°C", "Brașov-Ghimbav, ora 14:00", "16:00", "0.2 mm",
                     "10 decembrie", 'id="aer"', '<link rel="canonical" href="https://kronpapir.ro/vremea-brasov">',
                     '"@type": "BreadcrumbList"', "Acum în Brașov: -4°C"):
            self.assertIn(text, html)

    def test_page_without_data_still_renders(self):
        with mock.patch.object(vreme_web, "page_data", return_value=None):
            r = self.client.get("/vremea-brasov")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Nu avem date proaspete", r.get_data(as_text=True))

    def test_in_sitemap(self):
        self.assertEqual(vreme_web.sitemap_entries()[0]["loc"], "https://kronpapir.ro/vremea-brasov")

    def test_homepage_shows_strip(self):
        tiles = [{"key": "vreme", "icon": "⛅", "label": "Vremea acum", "value": "-4°C", "sub": "x",
                  "href": "/vremea-brasov", "tone": ""}]
        with mock.patch.object(azi, "strip", return_value=tiles):
            html = self.client.get("/").get_data(as_text=True)
        self.assertIn('class="az-strip"', html)
        self.assertIn('data-az="vreme"', html)
        self.assertNotIn("Covasna", html.split("</head>")[0])
        self.assertEqual(html.split("</head>")[0].count('name="description"'), 1)
