"""Vremea și aerul în Brașov: sources/vreme.py (parsare, intervale, surse căzute) și web/vreme.py (caseta).

Run: PYTHONDONTWRITEBYTECODE=1 python -m pytest tests/test_vreme.py -q
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sources import vreme  # noqa: E402
from web import vreme as vreme_web  # noqa: E402

NOW_UTC = datetime(2026, 12, 9, 21, 32, tzinfo=timezone.utc)   # 23:32 ora României
NOW = datetime(2026, 12, 9, 23, 32)


def anm_raw(updated="09-12-2026&nbsp;ora&nbsp;23:00", temp="-4.0"):
    return json.dumps({"features": [
        {"properties": {"nume": "PREDEAL", "tempe": "-8.0", "actualizat": updated}},
        {"properties": {"nume": "BRASOV GHIMBAV", "tempe": temp, "nebulozitate": "cer partial noros",
                        "fenomen_e": "indisponibil", "vant": "2.0 m/s, directia : V", "umezeala": 78,
                        "zapada": "2 cm la ora 20", "actualizat": updated}},
    ]}).encode()


def met_raw(start="2026-12-09T21:00:00Z", hours=60):
    t0 = datetime.fromisoformat(start.replace("Z", "+00:00"))
    series = []
    for i in range(hours):
        t = t0 + timedelta(hours=i)
        item = {"time": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "data": {
            "instant": {"details": {"air_temperature": -8.0 + i * 0.25, "wind_speed": 1.5, "relative_humidity": 70}},
            "next_1_hours": {"summary": {"symbol_code": "cloudy"}, "details": {"precipitation_amount": 0.0}}}}
        if t.hour % 6 == 0:
            item["data"]["next_6_hours"] = {"summary": {"symbol_code": "lightsnow" if t.hour == 6 else "cloudy"},
                                            "details": {"precipitation_amount": 0.4}}
        series.append(item)
    return json.dumps({"properties": {"timeseries": series}}).encode()


def air_reading(sid, minutes_ago, pm10, pm25, indoor=0):
    ts = (NOW_UTC - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return {"timestamp": ts, "sensor": {"id": sid}, "location": {"indoor": indoor},
            "sensordatavalues": [{"value_type": "P1", "value": str(pm10)}, {"value_type": "P2", "value": str(pm25)}]}


AIR = json.dumps([
    air_reading(1, 2, 9.9, 5.5), air_reading(1, 6, 30, 30),        # ultima citire a senzorului 1 contează
    air_reading(2, 3, 6.0, 3.0),
    air_reading(3, 1, 120, 90, indoor=1),                           # interior: ignorat
    air_reading(4, 50, 200, 150),                                   # prea veche: ignorată
    {"timestamp": NOW_UTC.strftime("%Y-%m-%d %H:%M:%S"), "sensor": {"id": 5}, "location": {"indoor": 0},
     "sensordatavalues": [{"value_type": "temperature", "value": "-4"}]},   # fără PM
]).encode()


class FakeClient:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def get(self, url, accept="*/*"):
        self.calls.append(url)
        a = self.answers[url]
        if isinstance(a, Exception):
            raise a
        return a


class ParseTests(unittest.TestCase):
    def test_anm_station(self):
        d = vreme.parse_anm(anm_raw())
        self.assertEqual(d["temp_c"], -4.0)
        self.assertEqual(d["sky"], "Cer parțial noros")
        self.assertIsNone(d["phenomenon"])
        self.assertEqual((d["wind_ms"], d["humidity"], d["snow_cm"]), (2.0, 78.0, 2.0))
        self.assertEqual(d["observed_at"], "2026-12-09T23:00")

    def test_anm_unavailable_temperature(self):
        self.assertIsNone(vreme.parse_anm(anm_raw(temp="indisponibil"))["temp_c"])

    def test_anm_missing_station(self):
        self.assertIsNone(vreme.parse_anm(b'{"features": []}'))

    def test_met(self):
        d = vreme.parse_met(met_raw())
        self.assertEqual(d["hourly"][0]["time"], "2026-12-09T23:00")
        self.assertEqual(len(d["hourly"]), 30)
        self.assertEqual([x["date"] for x in d["days"]], ["2026-12-10", "2026-12-11"])   # 12: incompletă
        day = d["days"][0]
        self.assertEqual(day["symbol"], "lightsnow")      # intervalul 06–12 UTC
        self.assertEqual(day["precip_mm"], 1.6)           # 4 intervale de 6 ore × 0.4
        self.assertLess(day["min_c"], day["max_c"])

    def test_symbols(self):
        self.assertEqual(vreme.symbol("lightsnowshowers_night"), ("Ninsoare slabă", "🌨️"))
        self.assertEqual(vreme.symbol("rainandthunder")[1], "⛈️")
        self.assertEqual(vreme.symbol(None), (None, None))

    def test_air_median_of_fresh_outdoor_sensors(self):
        d = vreme.parse_air(AIR, NOW_UTC)
        self.assertEqual(d["sensors"], 2)
        self.assertEqual((d["pm25"], d["pm10"]), (4.2, 8.0))
        self.assertEqual(d["label"], "Bună")
        self.assertEqual(d["measured_at"], "2026-12-09T23:30")

    def test_air_level_is_the_worse_pollutant(self):
        raw = json.dumps([air_reading(1, 1, 45, 8)]).encode()   # PM2.5 bun, PM10 moderat
        self.assertEqual(vreme.parse_air(raw, NOW_UTC)["label"], "Moderată")

    def test_air_without_sensors(self):
        self.assertIsNone(vreme.parse_air(b"[]", NOW_UTC))


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.answers = {vreme.ANM_URL: anm_raw(), vreme.MET_URL: met_raw(), vreme.AIR_URL: AIR}

    def run_job(self, now=NOW_UTC, anm="on", **kw):
        client = FakeClient(self.answers)
        with mock.patch.dict(os.environ, {"IARNA_ANM": anm}):
            report, state = vreme.run(client=client, data_dir=self.tmp.name, now=now, **kw)
        return client, report, state

    def test_all_sources_written(self):
        _, report, state = self.run_job()
        self.assertEqual(report, {"anm": {"ok": True}, "met": {"ok": True}, "air": {"ok": True}})
        self.assertEqual(vreme.load(self.tmp.name)["anm"]["data"]["temp_c"], -4.0)

    def test_intervals_limit_requests(self):
        self.run_job()
        client, report, _ = self.run_job(now=NOW_UTC + timedelta(minutes=10))
        self.assertEqual(client.calls, [vreme.AIR_URL])     # ANM la 20 min, MET la 30 min
        client, _, _ = self.run_job(now=NOW_UTC + timedelta(minutes=31))
        self.assertEqual(set(client.calls), {vreme.ANM_URL, vreme.MET_URL, vreme.AIR_URL})

    def test_failed_source_keeps_old_data(self):
        self.run_job()
        self.answers[vreme.MET_URL] = OSError("timeout")
        _, report, state = self.run_job(now=NOW_UTC + timedelta(hours=1))
        self.assertIn("error", report["met"])
        self.assertEqual(state["met"]["fetched_at"], "2026-12-09T23:32")
        self.assertIn("timeout", state["met"]["error"])
        self.assertEqual(report["air"], {"empty": True})    # citirile din fixture au deja o oră
        self.assertEqual(state["air"]["data"]["sensors"], 2)

    def test_anm_off_is_not_requested_and_old_anm_data_dropped(self):
        self.run_job()
        client, report, state = self.run_job(now=NOW_UTC + timedelta(hours=1), anm="off")
        self.assertNotIn(vreme.ANM_URL, client.calls)
        self.assertNotIn("anm", state)

    def test_dry_run_writes_nothing(self):
        self.run_job(dry_run=True)
        self.assertEqual(vreme.load(self.tmp.name), {})


class WidgetTests(unittest.TestCase):
    def state(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"IARNA_ANM": "on"}):
            vreme.run(client=FakeClient({vreme.ANM_URL: anm_raw(), vreme.MET_URL: met_raw(), vreme.AIR_URL: AIR}),
                      data_dir=tmp.name, now=NOW_UTC)
        return vreme.load(tmp.name)

    def test_fresh_widget_uses_anm_observation(self):
        w = vreme_web.build(self.state(), NOW)
        self.assertEqual((w["now"]["temp"], w["now"]["by"], w["now"]["at"]), (-4, "anm", "23:00"))
        self.assertEqual((w["now"]["wind_kmh"], w["now"]["snow_cm"]), (7, 2))
        self.assertEqual([h["time"] for h in w["hours"]], ["00:00", "03:00", "06:00", "09:00"])
        self.assertEqual(w["days"][0]["name"], "Mâine")
        self.assertEqual(w["air"]["label"], "Bună")
        self.assertEqual(len(w["sources"]), 3)

    def test_old_anm_falls_back_to_met(self):
        w = vreme_web.build(self.state(), NOW + timedelta(hours=3, minutes=10))   # 02:42, ANM de la 23:00
        self.assertEqual((w["now"]["by"], w["now"]["at"]), ("met", "02:00"))
        self.assertEqual(w["hours"][0]["time"], "03:00")
        self.assertIsNone(w["air"])                        # senzorii: peste 60 de minute

    def test_everything_stale_hides_widget(self):
        self.assertIsNone(vreme_web.build(self.state(), NOW + timedelta(days=2)))
        self.assertIsNone(vreme_web.build({}, NOW))

    def test_partial_renders_on_every_sidebar_page(self):
        os.environ.setdefault("FLASK_SECRET_KEY", "fake-test-secret")
        os.environ.setdefault("ADMIN_PASSWORD", "fake-test-password")
        from web import app as webapp
        fake = vreme_web.build(self.state(), NOW)
        with mock.patch.object(vreme_web, "widget", return_value=fake):
            html = webapp.app.test_client().get("/contact").get_data(as_text=True)
        self.assertIn("Vremea în Brașov", html)
        self.assertIn("-4°C", html)
        self.assertIn("Aer: Bună", html)
        self.assertIn("MET Norway", html)

    def test_page_renders_without_widget(self):
        os.environ.setdefault("FLASK_SECRET_KEY", "fake-test-secret")
        os.environ.setdefault("ADMIN_PASSWORD", "fake-test-password")
        from web import app as webapp
        with mock.patch.object(vreme_web, "widget", return_value=None):
            r = webapp.app.test_client().get("/contact")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Vremea în Brașov", r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
