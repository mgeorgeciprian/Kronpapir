"""Coordonatele stațiilor RAT Brașov și străzile din zona metropolitană, din OpenStreetMap (ODbL).

Le folosește căutarea de traseu „De la … până la …” din /autobuze-brasov/traseu (web/ratbv.py):
cineva scrie „Gara” și „Strada Lungă”, iar noi găsim stațiile de lângă fiecare și autobuzele dintre ele.

- Afișajele RAT (sources/ratbv.py) dau doar numele stațiilor. Poziția o luăm din OSM: nodurile highway=bus_stop
  și platformele de autobuz. Același nume apare în mai multe localități („Biserica”, „Centru”), așa că alegem,
  dintre nodurile cu același nume, pe cel mai apropiat de stațiile vecine de pe traseu. Stațiile fără pereche
  în OSM primesc o poziție estimată între vecinii de pe traseu (marcată "est").
- Străzile: drumurile OSM cu nume, câte un punct (centrul) pe fiecare segment.
- Adresele cu număr (addr:street + addr:housenumber), ca „Strada Lungă 25” să fie un punct exact.
- Rețeaua pe care se merge pe jos (străzi, trotuare, alei, scări), ca timpul de mers să fie pe drumul real,
  nu în linie dreaptă: data/ratbv/walk.json, un graf compact (noduri + muchii cu lungimea în metri).

Două cereri la Overpass pe rulare (săptămânal), cu User-Agent identificabil și retry cu pauze crescătoare.
Date: data/ratbv/osm.json și osm_walk.json (răspunsurile brute), geo.json și walk.json.
Atribuire: © contribuitorii OpenStreetMap, ODbL.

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
# pe unde poate merge un pieton (autostrăzile și drumurile expres lipsesc intenționat)
WALKWAYS = ("primary|primary_link|secondary|secondary_link|tertiary|tertiary_link|residential|unclassified|"
            "living_street|pedestrian|trunk|trunk_link|service|footway|path|steps|track|cycleway|corridor|road")
MIN_COMPONENT = 200  # bucățile de rețea mai mici (curți, parcări închise) nu duc nicăieri: le lăsăm deoparte
STREET_TYPES = r"^(strada|str|bulevardul|bdul|bd|calea|aleea|al|piata|soseaua|sos|drumul|intrarea|splaiul|pasajul)\b\s*"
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


def street_key(s):
    """„Str. Lungă” și „Strada Lunga” → „lunga”: cheia după care căutăm străzile și adresele."""
    return re.sub(STREET_TYPES, "", plain(s)).strip()


def norm_number(s):
    """„25 A”, „25a”, „nr. 25A” → „25a”; „25-27” → „25”."""
    m = re.match(r"\s*(?:nr\.?\s*)?(\d+)\s*([a-z])?\b", plain(s))
    return (m.group(1) + (m.group(2) or "")) if m else ""


def km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


# ---------- descărcare ----------

def query():
    s, w, n, e = BBOX
    box = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:180];(node["highway"="bus_stop"]{box};node["public_transport"="platform"]["bus"="yes"]{box};);'
            f'out body;way["highway"~"^({HIGHWAYS})$"]["name"]{box};out tags center;'
            f'nwr["addr:housenumber"]["addr:street"]{box};out tags center;')


def walk_query():
    s, w, n, e = BBOX
    box = f"({s},{w},{n},{e})"
    return (f'[out:json][timeout:300];way["highway"~"^({WALKWAYS})$"]["foot"!~"^(no|private)$"]'
            f'["access"!~"^(no|private)$"]["area"!="yes"]{box};out skel geom qt;')


def fetch(q=None, tries=6, wait=20):
    body = urllib.parse.urlencode({"data": q or query()}).encode()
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
        if tags.get("addr:housenumber") and tags.get("addr:street") and not tags.get("highway"):
            continue  # adresele le citește address_index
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


def address_index(osm):
    """{cheie stradă: {"name", "nums": [[număr, lat, lon, localitate], ...]}} din nodurile și clădirile cu adresă."""
    out = {}
    for el in osm.get("elements") or []:
        tags = el.get("tags") or {}
        street, number = tags.get("addr:street"), tags.get("addr:housenumber")
        if not street or not number or tags.get("highway"):
            continue
        if el["type"] == "node":
            lat, lon = el.get("lat"), el.get("lon")
        else:
            c = el.get("center") or {}
            lat, lon = c.get("lat"), c.get("lon")
        if lat is None or lon is None:
            continue
        city = tags.get("addr:city") or ""
        entry = out.setdefault(street_key(street), {"name": street, "nums": []})
        for part in re.split(r"[;,]", number):  # „12;14” sau „12, 14”: o clădire cu două numere
            num = norm_number(part)
            if num and not any(x[0] == num and x[3] == city and km((lat, lon), (x[1], x[2])) < 0.05 for x in entry["nums"]):
                entry["nums"].append([num, round(lat, 6), round(lon, 6), city])
    for entry in out.values():
        entry["nums"].sort(key=lambda x: (int(re.match(r"\d+", x[0]).group()), x[0]))
    return dict(sorted(out.items()))


def build_walk(osm_walk):
    """Graful pietonal: noduri unice (coordonate rotunjite la ~10 cm) și muchii cu lungimea în metri.

    Păstrăm doar componentele conexe de cel puțin MIN_COMPONENT noduri, ca un punct să nu fie „lipit” de o alee
    închisă de unde nu se poate ajunge la nicio stație. Format compact: lat/lon în micrograde, muchiile ca listă plată.
    """
    ids, lat, lon, edges = {}, [], [], {}

    def node(p):
        k = (round(p["lat"], 6), round(p["lon"], 6))
        if k not in ids:
            ids[k] = len(lat)
            lat.append(int(round(k[0] * 1e6)))
            lon.append(int(round(k[1] * 1e6)))
        return ids[k]

    for el in osm_walk.get("elements") or []:
        geom = el.get("geometry") or []
        prev = None
        for p in geom:
            if not p:
                prev = None
                continue
            cur = node(p)
            if prev is not None and prev != cur:
                a, b = (prev, cur) if prev < cur else (cur, prev)
                if (a, b) not in edges:
                    d = km((lat[a] / 1e6, lon[a] / 1e6), (lat[b] / 1e6, lon[b] / 1e6)) * 1000
                    edges[(a, b)] = max(1, int(round(d)))
            prev = cur
    # componente conexe (union-find)
    parent = list(range(len(lat)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    size = {}
    for i in range(len(lat)):
        r = find(i)
        size[r] = size.get(r, 0) + 1
    keep = [i for i in range(len(lat)) if size[find(i)] >= MIN_COMPONENT]
    new_id = {old: new for new, old in enumerate(keep)}
    flat = []
    for (a, b), d in edges.items():
        if a in new_id and b in new_id:
            flat += [new_id[a], new_id[b], d]
    # lista de vecini gata făcută (CSR): site-ul doar o încarcă, nu o construiește la fiecare pornire
    n = len(keep)
    nbrs = [[] for _ in range(n)]
    for k in range(0, len(flat), 3):
        a, b, d = flat[k], flat[k + 1], flat[k + 2]
        nbrs[a].append((b, d))
        nbrs[b].append((a, d))
    off, to, w = [0], [], []
    for lst in nbrs:
        for b, d in lst:
            to.append(b)
            w.append(d)
        off.append(len(to))
    return {"updated": datetime.now().isoformat(timespec="seconds"), "attribution": ATTRIBUTION,
            "lat": [lat[i] for i in keep], "lon": [lon[i] for i in keep], "edges": flat,
            "off": off, "to": to, "w": w,
            "stats": {"nodes": n, "edges": len(flat) // 3, "dropped_nodes": len(lat) - len(keep)}}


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
    addresses = address_index(osm)
    log.info("adrese cu număr: %d, pe %d străzi", sum(len(a["nums"]) for a in addresses.values()), len(addresses))
    return {"updated": datetime.now().isoformat(timespec="seconds"), "attribution": ATTRIBUTION,
            "stops": out, "streets": {k: {"name": v["name"], "pts": v["pts"]} for k, v in sorted(streets.items())},
            "addresses": addresses,
            "stats": {"osm": n_osm, "est": n_est, "none": n_none}}


# ---------- fișiere ----------

def paths(data_dir=None):
    base = Path(data_dir or BASE_DIR / "data") / "ratbv"
    return base / "osm.json", base / "geo.json"


def walk_paths(data_dir=None):
    base = Path(data_dir or BASE_DIR / "data") / "ratbv"
    return base / "osm_walk.json", base / "walk.json"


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
    stats = dict(geo["stats"])
    # rețeaua pietonală: dacă descărcarea ei eșuează, căutarea merge mai departe cu distanța în linie dreaptă
    walk_raw_path, walk_path = walk_paths(data_dir)
    try:
        if offline:
            osm_walk = json.loads(walk_raw_path.read_text(encoding="utf-8"))
        else:
            osm_walk = fetch(walk_query())
            _write(walk_raw_path, osm_walk)
        walk = build_walk(osm_walk)
        _write(walk_path, walk)
        stats["walk_nodes"] = walk["stats"]["nodes"]
        log.info("rețea pietonală: %(nodes)d noduri, %(edges)d muchii, %(dropped_nodes)d noduri izolate lăsate deoparte",
                 walk["stats"])
    except (OSError, ValueError, RuntimeError) as exc:
        log.warning("rețeaua pietonală nu s-a actualizat: %s", exc)
    stats["addresses"] = sum(len(a["nums"]) for a in geo["addresses"].values())
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true", help="nu descărca, folosește data/ratbv/osm.json")
    ap.add_argument("--data-dir")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    print(run(a.data_dir, a.offline))


if __name__ == "__main__":
    sys.exit(main())
