"""Coordonatele stațiilor RAT Brașov și străzile din zona metropolitană, din OpenStreetMap (ODbL).

Le folosește căutarea de traseu „De la … până la …” din /autobuze-brasov/traseu (web/ratbv.py):
cineva scrie „Gara” și „Strada Lungă”, iar noi găsim stațiile de lângă fiecare și autobuzele dintre ele.

- Afișajele RAT (sources/ratbv.py) dau doar numele stațiilor. Poziția o luăm din OSM: nodurile highway=bus_stop
  și platformele de autobuz. Același nume apare în mai multe localități („Biserica”, „Centru”), așa că alegem,
  dintre nodurile cu același nume, pe cel mai apropiat de stațiile vecine de pe traseu. Stațiile fără pereche
  în OSM primesc o poziție estimată între vecinii de pe traseu (marcată "est").
- Străzile: drumurile OSM cu nume, câte un punct (centrul) pe fiecare segment.

O singură cerere la Overpass pe rulare (săptămânal), cu User-Agent identificabil și retry cu pauze crescătoare.
Date: data/ratbv/osm.json (răspunsul brut) și data/ratbv/geo.json. Atribuire: © contribuitorii OpenStreetMap, ODbL.

    python -m sources.ratbv_geo            # descarcă și reconstruiește
    python -m sources.ratbv_geo --offline  # doar reconstruiește din data/ratbv/osm.json
"""
import argparse
import json
import logging
import math
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from sources import ratbv

log = logging.getLogger("sources.ratbv_geo")
BASE_DIR = Path(__file__).resolve().parent.parent
BBOX = (45.55, 25.45, 45.78, 25.75)  # Brașov, Săcele, Ghimbav, Cristian, Râșnov, Predeal, Hărman, Sânpetru, Bod…
ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter")
UA = "KronPapir/1.0 (+https://kronpapir.ro; ziar local Brasov)"
ATTRIBUTION = "© contribuitorii OpenStreetMap (ODbL)"
CENTER = (45.6427, 25.5887)  # Piața Sfatului
HIGHWAYS = "primary|secondary|tertiary|residential|unclassified|living_street|pedestrian|trunk|service"
MAX_NEIGHBOUR_KM = 4.0  # o stație potrivită mai departe de atât de ambii vecini e probabil omonimă: o estimăm

# „Sc. Gen. 4” → „scoala generala 4”: abrevierile din afișajele RAT
ABBR = [(r"\bsc\.?\s*gen\.?", "scoala generala"), (r"\bsc\.?\s*gimn\.?", "scoala gimnaziala"), (r"\blic\.?", "liceul"),
        (r"\bliceu\b", "liceul"), (r"\bstr\.?", ""), (r"\bstrada\b", ""), (r"\bbd\.?", "bulevardul"),
        (r"\bstad\.?", "stadionul"), (r"\bc\.?l\.?", "consiliul local"), (r"\buniv\.?", "universitatea"),
        (r"\bint\.?", "intrare"), (r"\bing\.?", "inginer"), (r"\bec\.?", "ecaterina"), (r"\bn\.", "nicolae"),
        (r"\bparc ind\.?", "parc industrial")]


def plain(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def norm_stop(s):
    s = (s or "").lower().replace("_", " ")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    for pat, rep in ABBR:
        s = re.sub(pat, rep, s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


# ---------- descărcare ----------

def query():
    s, w, n, e = BBOX
    box = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:180];(node["highway"="bus_stop"]{box};node["public_transport"="platform"]["bus"="yes"]{box};);'
            f'out body;way["highway"~"^({HIGHWAYS})$"]["name"]{box};out tags center;')


def fetch(tries=6, wait=20):
    body = urllib.parse.urlencode({"data": query()}).encode()
    last = None
    for i in range(tries):
        for url in ENDPOINTS:
            try:
                req = urllib.request.Request(url, data=body, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=240) as r:
                    data = json.loads(r.read())
                if data.get("elements"):
                    return data
            except Exception as exc:  # serverele Overpass dau des 429/504 când sunt încărcate
                last = exc
                log.warning("Overpass %s: %s", url, exc)
        time.sleep(wait * 2 ** i)
    raise RuntimeError(f"Overpass indisponibil: {last}")


# ---------- potrivire ----------

def osm_index(osm):
    """{nume normalizat: [(lat, lon), ...]} pentru stații; {nume stradă normalizat: {name, pts}} pentru străzi."""
    stops, streets = {}, {}
    for el in osm.get("elements") or []:
        tags = el.get("tags") or {}
        name = tags.get("name")
        if not name:
            continue
        if el["type"] == "node":
            pt = (el["lat"], el["lon"])
            for key in {norm_stop(name), norm_stop(tags.get("official_name") or ""), norm_stop(tags.get("alt_name") or "")} - {""}:
                lst = stops.setdefault(key, [])
                if all(km(pt, q) > 0.05 for q in lst):
                    lst.append(pt)
        elif el["type"] == "way" and el.get("center"):
            pt = (round(el["center"]["lat"], 5), round(el["center"]["lon"], 5))
            st = streets.setdefault(plain(name), {"name": name, "pts": []})
            if all(km(pt, q) > 0.08 for q in st["pts"]):
                st["pts"].append(pt)
    return stops, streets


def candidates(name, stops):
    key = norm_stop(name)
    if key in stops:
        return stops[key]
    toks = set(key.split())
    if not toks:
        return []
    # „Liceul Informatică” ↔ „Liceul de Informatică”, „Primăria Vulcan” ↔ „Primăria Vulcan (stație)”
    best = []
    for k, pts in stops.items():
        kt = set(k.split())
        if toks <= kt or (kt <= toks and len(kt) >= 2):
            best.extend(pts)
    return best


def build(osm, linii):
    """geo.json: poziția fiecărei stații de pe fiecare traseu (cod|direcție|index) + străzile."""
    stops_idx, streets = osm_index(osm)
    routes = []  # [(key, [names])]
    for code in linii.get("order") or []:
        for d, direction in ((linii.get("lines") or {}).get(code) or {}).get("directions", {}).items():
            routes.append((f"{code}|{d}", [s["name"] for s in direction.get("stops") or []]))
    cand = {name: candidates(name, stops_idx) for _, names in routes for name in names}
    pos = {}
    # 1) stațiile cu un singur candidat sunt ancore
    for key, names in routes:
        for i, n in enumerate(names):
            if len(cand[n]) == 1:
                pos[(key, i)] = cand[n][0]
    # 2) omonimele: candidatul cel mai apropiat de vecinii deja așezați; de trei ori, ca să se propage pe traseu
    for _ in range(3):
        for key, names in routes:
            for i, n in enumerate(names):
                if (key, i) in pos or len(cand[n]) < 2:
                    continue
                neigh = [pos[(key, j)] for j in (i - 1, i + 1, i - 2, i + 2) if (key, j) in pos]
                if neigh:
                    pos[(key, i)] = min(cand[n], key=lambda p: min(km(p, q) for q in neigh))
    # 3) verificare: o stație departe de ambii vecini e un omonim greșit
    for key, names in routes:
        for i in range(len(names)):
            p = pos.get((key, i))
            neigh = [pos[(key, j)] for j in (i - 1, i + 1) if (key, j) in pos]
            if p and neigh and min(km(p, q) for q in neigh) > MAX_NEIGHBOUR_KM:
                del pos[(key, i)]
    out, n_osm, n_est, n_none = {}, 0, 0, 0
    for key, names in routes:
        known = [i for i in range(len(names)) if (key, i) in pos]
        for i in range(len(names)):
            if (key, i) in pos:
                lat, lon = pos[(key, i)]
                out[f"{key}|{i}"] = [round(lat, 6), round(lon, 6), "osm"]
                n_osm += 1
                continue
            before = [j for j in known if j < i]
            after = [j for j in known if j > i]
            if before and after:
                a, b = before[-1], after[0]
                f = (i - a) / (b - a)
                pa, pb = pos[(key, a)], pos[(key, b)]
                out[f"{key}|{i}"] = [round(pa[0] + (pb[0] - pa[0]) * f, 6), round(pa[1] + (pb[1] - pa[1]) * f, 6), "est"]
                n_est += 1
            else:
                n_none += 1
    log.info("stații pe trasee: %d din OSM, %d estimate, %d fără poziție", n_osm, n_est, n_none)
    return {"updated": datetime.now().isoformat(timespec="seconds"), "attribution": ATTRIBUTION,
            "stops": out, "streets": {k: {"name": v["name"], "pts": v["pts"]} for k, v in sorted(streets.items())},
            "stats": {"osm": n_osm, "est": n_est, "none": n_none}}


# ---------- fișiere ----------

def paths(data_dir=None):
    base = Path(data_dir or BASE_DIR / "data") / "ratbv"
    return base / "osm.json", base / "geo.json"


def load(data_dir=None):
    try:
        return json.loads(paths(data_dir)[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def run(data_dir=None, offline=False):
    osm_path, geo_path = paths(data_dir)
    if offline:
        osm = json.loads(osm_path.read_text(encoding="utf-8"))
    else:
        osm = fetch()
        _write(osm_path, osm)
    linii = ratbv.load(data_dir)
    if not linii.get("lines"):
        raise RuntimeError("data/ratbv/linii.json lipsește: rulează întâi python -m sources.ratbv")
    geo = build(osm, linii)
    _write(geo_path, geo)
    return geo["stats"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true", help="nu descărca, folosește data/ratbv/osm.json")
    ap.add_argument("--data-dir")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run(a.data_dir, a.offline))


if __name__ == "__main__":
    sys.exit(main())
