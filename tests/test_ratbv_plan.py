"""Autobuze Brașov: cursele pe stații (animația), coordonatele din OSM și căutarea „De la … până la …”.

Rețea mică, inventată: linia 1 A → B → C → D și linia 2 C → E → F; „Strada Lungă” lângă F și încă una în altă
localitate; o stație „B” omonimă, departe, ca să verificăm că alegem nodul OSM de lângă traseu.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import ratbv, ratbv_geo  # noqa: E402

MONDAY = datetime(2026, 12, 14, 7, 58)
# stațiile la ~1 km una de alta, ca mersul pe jos să nu bată autobuzul
PTS = {"A": (45.640, 25.580), "B": (45.648, 25.588), "C": (45.656, 25.596), "D": (45.664, 25.604),
       "E": (45.672, 25.612), "F": (45.680, 25.620)}


def shift(times, minutes):
    out = []
    for t in times:
        h, m = map(int, t.split(":"))
        x = (h * 60 + m + minutes) % 1440
        out.append(f"{x // 60:02d}:{x % 60:02d}")
    return sorted(out)


def direction(names, first, step, checked="2026-12-14T03:10:00"):
    stops = [{"name": n, "slug": ratbv.slug(n), "days": {"lucru": shift(first, i * step)}} for i, n in enumerate(names[:-1])]
    stops.append({"name": names[-1], "slug": ratbv.slug(names[-1]), "days": {}})
    return {"from": names[0], "to": names[-1], "stops": stops, "checked_at": checked, "fetched_at": checked,
            "source_url": "https://www.ratbv.ro/afisaje/x.html"}


def network():
    return {"updated": "2026-12-14T03:10:00", "order": ["1", "2", "N"], "lines": {
        "1": {"code": "1", "directions": {"dus": direction(["A", "B", "C", "D"], ["08:00", "08:20"], 5)}},
        "2": {"code": "2", "directions": {"dus": direction(["C", "E", "F"], ["08:15", "08:35"], 5)}},
        # cursa de la 23:55 ajunge în Y la 00:03: în lista stației Y, „00:03” e sortat primul
        "N": {"code": "N", "directions": {"dus": direction(["X", "Y", "Z"], ["06:00", "23:55"], 8)}},
    }}


def osm():
    els, nid = [], 1
    for name, (lat, lon) in PTS.items():
        els.append({"type": "node", "id": nid, "lat": lat, "lon": lon, "tags": {"highway": "bus_stop", "name": name}})
        nid += 1
    els.append({"type": "node", "id": nid, "lat": 45.60, "lon": 25.70, "tags": {"highway": "bus_stop", "name": "B"}})
    els.append({"type": "way", "id": 1, "center": {"lat": 45.6803, "lon": 25.6203}, "tags": {"name": "Strada Lungă"}})
    els.append({"type": "way", "id": 2, "center": {"lat": 45.61, "lon": 25.73}, "tags": {"name": "Strada Lungă"}})
    return {"elements": els}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name) / "ratbv"
        base.mkdir(parents=True)
        (base / "linii.json").write_text(json.dumps(network()), encoding="utf-8")
        (base / "osm.json").write_text(json.dumps(osm()), encoding="utf-8")
        cls.stats = ratbv_geo.run(cls.tmp.name, offline=True)
        cls.geo = json.loads((base / "geo.json").read_text(encoding="utf-8"))
        cls.patches = [mock.patch.object(ratbv, "data_path", lambda data_dir=None: base / "linii.json"),
                       mock.patch.object(ratbv_geo, "paths", lambda data_dir=None: (base / "osm.json", base / "geo.json"))]
        for p in cls.patches:
            p.start()
        from web import ratbv as web
        from web import ratbv_plan as plan
        cls.web, cls.plan = web, plan

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()
        cls.tmp.cleanup()

    def at(self, when):
        return mock.patch.object(self.web, "now_local", return_value=when)


class TripsTests(Base):
    def test_trips_follow_the_same_bus(self):
        d = network()["lines"]["1"]["directions"]["dus"]
        # A 08:00 → B 08:05 → C 08:10 → D estimat 08:15
        self.assertEqual(self.web.trips_today(d, MONDAY), [[480, 485, 490, 495], [500, 505, 510, 515]])

    def test_trip_past_midnight(self):
        d = network()["lines"]["N"]["directions"]["dus"]
        self.assertEqual(self.web.trips_today(d, MONDAY), [[360, 368, 376], [1435, 1443, 1451]])

    def test_unequal_lists_give_no_animation(self):
        d = network()["lines"]["1"]["directions"]["dus"]
        d["stops"][1]["days"]["lucru"] = ["08:05"]
        self.assertEqual(self.web.trips_today(d, MONDAY), [])

    def test_line_page_carries_trips_and_running_count(self):
        with self.at(datetime(2026, 12, 14, 8, 3)):
            v = self.web.line_view("1")
            hub = self.web.hub_view()
            html = self.client().get("/autobuze-brasov/linia-1").get_data(as_text=True)
        self.assertEqual(v["directions"][0]["trips"][0][0], 480)
        self.assertEqual(hub["running"], 1)
        self.assertIn('class="rb-trips"', html)

    def client(self):
        from web import app as webapp
        return webapp.app.test_client()


class GeoTests(Base):
    def test_homonym_stop_is_the_one_on_the_route(self):
        lat, lon, kind = self.geo["stops"]["1|dus|1"]
        self.assertEqual((round(lat, 3), round(lon, 3), kind), (45.648, 25.588, "osm"))

    def test_only_stops_missing_from_osm_unplaced(self):
        self.assertEqual(self.stats, {"osm": 7, "est": 0, "none": 3})   # X, Y, Z nu sunt în OSM

    def test_streets_indexed(self):
        self.assertEqual(len(self.geo["streets"]["strada lunga"]["pts"]), 2)


class PlanTests(Base):
    def setUp(self):
        data, _ = self.web.load()
        self.data = data
        self.g, self.routes, self.grid = self.plan.load_geo(data)

    def run_plan(self, de, la, start=7 * 60 + 58):
        src, _ = self.plan.resolve(de, self.data, self.g, self.routes)
        dst, _ = self.plan.resolve(la, self.data, self.g, self.routes)
        trips = lambda rk: self.web.trips_today(self.routes[rk]["direction"], MONDAY)
        return self.plan.plan(src, dst, self.routes, self.grid, trips, start)

    def test_resolve_street_prefers_brasov(self):
        place, _ = self.plan.resolve("lunga", self.data, self.g, self.routes)
        self.assertEqual((place["kind"], place["other_places"]), ("street", 1))
        self.assertEqual([tuple(p) for p in place["pts"]], [(45.6803, 25.6203)])

    def test_resolve_unknown_gives_suggestions(self):
        place, sug = self.plan.resolve("Str", self.data, self.g, self.routes)
        self.assertIsNone(place)

    def test_direct(self):
        opts = self.run_plan("A", "C")
        self.assertEqual([leg["code"] for leg in opts[0]["legs"]], ["1"])
        self.assertEqual((opts[0]["start_hm"], opts[0]["arrive_hm"]), ("08:00", "08:10"))

    def test_one_change_to_a_street(self):
        opts = self.run_plan("A", "Strada Lungă")
        best = opts[0]
        self.assertEqual([leg["code"] for leg in best["legs"]], ["1", "2"])
        self.assertEqual(best["legs"][1]["board"], "C")
        self.assertEqual(best["legs"][1]["dep_hm"], "08:15")      # cel puțin 2 minute după sosirea în C, la 08:10
        self.assertEqual(best["arrive_hm"], "08:26")             # F la 08:25 (estimat) + 1 min pe jos

    def test_nothing_after_last_bus(self):
        self.assertEqual(self.run_plan("A", "C", start=23 * 60), [])

    def test_page(self):
        from web import app as webapp
        with self.at(MONDAY):
            r = webapp.app.test_client().get("/autobuze-brasov/traseu?de=A&la=Strada+Lung%C4%83")
            empty = webapp.app.test_client().get("/autobuze-brasov/traseu")
            places = webapp.app.test_client().get("/autobuze-brasov/locuri.json").get_json()
        html = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn('content="noindex, follow"', html)
        self.assertIn("Urcă în", html)
        self.assertNotIn("noindex", empty.get_data(as_text=True).split("<body")[0])
        self.assertIn({"n": "Strada Lungă", "t": "r"}, places)


if __name__ == "__main__":
    unittest.main()
