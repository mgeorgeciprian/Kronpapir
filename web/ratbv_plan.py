"""Căutarea de traseu „De la … până la …” pentru autobuzele RAT Brașov.

Locurile: o stație (după nume), o stradă (din OSM, sources/ratbv_geo.py), un reper cunoscut („Gara”) sau
poziția telefonului („@45.66,25.61”). Pentru fiecare loc luăm stațiile de pe trasee aflate la cel mult
MAX_WALK_KM în linie dreaptă, cu timpul de mers pe jos estimat (distanța × WALK_FACTOR, 75 m pe minut).

Căutăm, pe orarul de azi (web.ratbv.trips_today): rutele directe și cele cu o schimbare (aceeași stație sau o stație
la cel mult TRANSFER_KM, cu cel puțin TRANSFER_MIN minute între autobuze). Ordonăm după ora sosirii, cu 5 minute
penalizare pentru fiecare schimbare. Totul e calculat din orar: nu știm întârzierile reale.
"""
import math
import re
from datetime import datetime

from sources import ratbv as src
from sources import ratbv_geo as geo_src
from sources.ratbv_geo import CENTER, km, plain

WALK_FACTOR = 1.3
WALK_KM_PER_MIN = 0.075
MAX_WALK_KM = 0.65
TRANSFER_KM = 0.25
TRANSFER_MIN = 2
CHANGE_PENALTY = 5
MAX_OPTIONS = 4
STREET_TYPES = r"^(strada|str|bulevardul|bdul|bd|calea|aleea|al|piata|soseaua|sos|drumul|intrarea|splaiul|pasajul)\b\s*"
# repere: ce scriu oamenii → stația RAT
ALIASES = {"gara": "Terminal Gara", "gara brasov": "Terminal Gara", "gara cfr": "Terminal Gara",
           "gara mare brasov": "Terminal Gara", "autogara 1": "Terminal Gara", "centru": "Livada Poștei",
           "centrul vechi": "Livada Poștei", "piata sfatului": "Livada Poștei", "aeroport": "Aeroportul Brașov",
           "aeroportul": "Aeroportul Brașov", "poiana": "Poiana Brașov", "spitalul judetean": "Spitalul Județean",
           "coresi": "Coresi", "afi": "Hidro A", "afi brasov": "Hidro A"}

_geo_cache = {"key": None, "geo": {}, "routes": {}, "grid": {}}


def walk_min(dist_km):
    return max(1, math.ceil(dist_km * WALK_FACTOR / WALK_KM_PER_MIN))


def street_key(s):
    return re.sub(STREET_TYPES, "", plain(s)).strip()


def hm(m):
    m = int(round(m)) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


# ---------- date ----------

def load_geo(data, data_dir=None):
    """geo.json + trasee: {cheie: {code, dir, to, from, stops: [{name, slug, pt}]}} și o grilă pentru vecinătăți."""
    path = geo_src.paths(data_dir)[1]
    try:
        st = path.stat()
        key = (st.st_mtime_ns, id(data))
    except OSError:
        return {}, {}, {}
    if _geo_cache["key"] != key:
        geo = geo_src.load(data_dir)
        routes, grid = {}, {}
        for code in data.get("order") or []:
            for d, direction in ((data.get("lines") or {}).get(code) or {}).get("directions", {}).items():
                rk = f"{code}|{d}"
                stops = []
                for i, s in enumerate(direction.get("stops") or []):
                    p = (geo.get("stops") or {}).get(f"{rk}|{i}")
                    pt = (p[0], p[1]) if p else None
                    stops.append({"name": s["name"], "slug": s["slug"], "pt": pt})
                    if pt:
                        grid.setdefault(_cell(pt), []).append((rk, i))
                routes[rk] = {"code": code, "dir": d, "to": direction.get("to"), "from": direction.get("from"),
                              "direction": direction, "stops": stops}
        _geo_cache.update(key=key, geo=geo, routes=routes, grid=grid)
    return _geo_cache["geo"], _geo_cache["routes"], _geo_cache["grid"]


def _cell(pt):
    return (int(pt[0] / 0.004), int(pt[1] / 0.006))  # ~450 m × ~470 m


def near(grid, routes, pt, radius_km):
    c = _cell(pt)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for rk, i in grid.get((c[0] + dx, c[1] + dy), ()):
                p = routes[rk]["stops"][i]["pt"]
                d = km(pt, p)
                if d <= radius_km:
                    yield rk, i, d


# ---------- locuri ----------

def places_index(data, geo):
    """Lista pentru sugestii: stațiile și străzile, fără dubluri."""
    names = {}
    for code in data.get("order") or []:
        for direction in ((data.get("lines") or {}).get(code) or {}).get("directions", {}).values():
            for s in direction.get("stops") or []:
                names.setdefault(plain(s["name"]), {"n": s["name"], "t": "s"})
    for k, st in (geo.get("streets") or {}).items():
        names.setdefault(k, {"n": st["name"], "t": "r"})
    return sorted(names.values(), key=lambda x: plain(x["n"]))


def _clusters(pts, link_km=1.2):
    groups = []
    for p in pts:
        hit = [g for g in groups if any(km(p, q) <= link_km for q in g)]
        merged = [p] + [q for g in hit for q in g]
        groups = [g for g in groups if g not in hit] + [merged]
    return groups


def resolve(text, data, geo, routes):
    """(loc, sugestii). Locul: {name, kind, pts, slugs}. Fără potrivire sigură: (None, [nume posibile])."""
    raw = (text or "").strip()
    if not raw:
        return None, []
    m = re.match(r"^@\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$", raw)
    if m:
        pt = (float(m.group(1)), float(m.group(2)))
        return {"name": "locația ta", "kind": "gps", "pts": [pt], "slugs": set()}, []
    t = plain(raw)
    t = plain(ALIASES.get(t, raw)) if t in ALIASES else t
    stop_names = {}
    for r in routes.values():
        for s in r["stops"]:
            stop_names.setdefault(plain(s["name"]), s["name"])
    if t in stop_names:
        return _stop_place(stop_names[t], routes), []
    streets = geo.get("streets") or {}
    sk = street_key(t)
    exact = [st for k, st in streets.items() if street_key(k) == sk]
    if exact:
        return _street_place(exact[0]), []
    pref = sorted({v for k, v in stop_names.items() if k.startswith(t)})
    spref = sorted({st["name"] for k, st in streets.items() if street_key(k).startswith(sk)}) if len(sk) >= 3 else []
    if len(pref) == 1 and not spref:
        return _stop_place(pref[0], routes), []
    if len(spref) == 1 and not pref:
        return _street_place(next(st for st in streets.values() if st["name"] == spref[0])), []
    contains = sorted({v for k, v in stop_names.items() if t in k}) + \
        sorted({st["name"] for k, st in streets.items() if sk and sk in street_key(k)})
    return None, (pref + spref + [c for c in contains if c not in pref and c not in spref])[:12]


def _stop_place(name, routes):
    slug = src.slug(name)
    pts = []
    for r in routes.values():
        for s in r["stops"]:
            if s["slug"] == slug and s["pt"] and all(km(s["pt"], q) > 0.1 for q in pts):
                pts.append(s["pt"])
    if pts:  # același nume în mai multe localități: păstrăm grupul cel mai apropiat de centrul Brașovului
        pts = min(_clusters(pts, 1.5), key=lambda g: min(km(CENTER, q) for q in g))
    return {"name": f"stația {name}", "kind": "stop", "pts": pts, "slugs": {slug}, "label": name}


def _street_place(st):
    groups = _clusters([tuple(p) for p in st["pts"]])
    best = min(groups, key=lambda g: min(km(CENTER, q) for q in g))
    return {"name": st["name"], "kind": "street", "pts": best, "slugs": set(), "label": st["name"],
            "other_places": len(groups) - 1}


def access(place, routes, grid):
    """{(traseu, index): minute pe jos} pentru stațiile de lângă loc."""
    out = {}
    for rk, r in routes.items():
        for i, s in enumerate(r["stops"]):
            if s["slug"] in place["slugs"] and (not s["pt"] or not place["pts"] or
                                                 min(km(s["pt"], q) for q in place["pts"]) < 1.5):
                out[(rk, i)] = 0
    for p in place["pts"]:
        for rk, i, d in near(grid, routes, p, MAX_WALK_KM):
            w = 0 if (rk, i) in out and out[(rk, i)] == 0 else walk_min(d)
            if (rk, i) not in out or w < out[(rk, i)]:
                out[(rk, i)] = w
    return out


# ---------- căutare ----------

def plan(src_place, dst_place, routes, grid, trips_for, start_min):
    """Opțiunile, cele mai bune primele. trips_for(cheie) → cursele de azi (minute pe stație)."""
    orig, dest = access(src_place, routes, grid), access(dst_place, routes, grid)
    if not orig or not dest:
        return []
    dest_by_route = {}
    for (rk, j), w in dest.items():
        dest_by_route.setdefault(rk, []).append((j, w))
    # grila doar cu stațiile traseelor care ajung la destinație: unde putem schimba
    dgrid = {}
    for rk in dest_by_route:
        for k, s in enumerate(routes[rk]["stops"]):
            if s["pt"]:
                dgrid.setdefault(_cell(s["pt"]), []).append((rk, k))
    options = []

    def first_trip(rk, i, after):
        best = None
        for t in trips_for(rk):
            if i < len(t) and t[i] >= after and (best is None or t[i] < best[i]):
                best = t
        return best

    for (rk, i), w0 in orig.items():
        trips = trips_for(rk)
        if not trips:
            continue
        t1 = first_trip(rk, i, start_min + w0)
        if not t1:
            continue
        r1 = routes[rk]
        leg1 = lambda j: {"code": r1["code"], "to": r1["to"], "board": r1["stops"][i]["name"], "dep": t1[i],
                          "alight": r1["stops"][j]["name"], "arr": t1[j], "n": j - i}
        # directe
        for j, w1 in dest_by_route.get(rk, ()):
            if j > i and j < len(t1):
                options.append({"walk0": w0, "legs": [leg1(j)], "walk1": w1, "arrive": t1[j] + w1, "changes": 0,
                                "start": t1[i] - w0})
        # cu o schimbare
        for j in range(i + 1, len(t1)):
            s = r1["stops"][j]
            if not s["pt"]:
                continue
            c = _cell(s["pt"])
            seen = set()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for rk2, k in dgrid.get((c[0] + dx, c[1] + dy), ()):
                        if routes[rk2]["code"] == r1["code"] or (rk2, k) in seen:
                            continue
                        seen.add((rk2, k))
                        s2 = routes[rk2]["stops"][k]
                        d = 0 if s2["slug"] == s["slug"] else km(s["pt"], s2["pt"])
                        if d > TRANSFER_KM:
                            continue
                        wt = 0 if d == 0 else walk_min(d)
                        ends = [(l, w1) for l, w1 in dest_by_route[rk2] if l > k]
                        if not ends:
                            continue
                        if (rk, j) in dest or (rk, j) in orig:
                            # primul autobuz te lasă deja la destinație, sau înapoi de unde ai plecat: nu e o variantă
                            continue
                        t2 = first_trip(rk2, k, t1[j] + wt + TRANSFER_MIN)
                        if not t2:
                            continue
                        r2 = routes[rk2]
                        for l, w1 in ends:
                            if l >= len(t2):
                                continue
                            options.append({"walk0": w0, "walk_change": wt, "walk1": w1, "changes": 1,
                                            "arrive": t2[l] + w1, "start": t1[i] - w0,
                                            "legs": [leg1(j), {"code": r2["code"], "to": r2["to"], "board": s2["name"],
                                                               "dep": t2[k], "alight": r2["stops"][l]["name"],
                                                               "arr": t2[l], "n": l - k}]})
    if not options:
        return []
    options.sort(key=lambda o: (o["arrive"] + CHANGE_PENALTY * o["changes"], o["walk0"] + o["walk1"], -o["start"]))
    best = options[0]["arrive"] + CHANGE_PENALTY * options[0]["changes"]
    # întâi cea mai bună variantă pentru fiecare combinație de linii și stație de urcare, ca filtrul de mai jos să fie scurt
    by_sig = {}
    for o in options:
        sig = (tuple(leg["code"] for leg in o["legs"]), o["legs"][0]["board"])
        if sig not in by_sig or (o["arrive"], -o["start"]) < (by_sig[sig]["arrive"], -by_sig[sig]["start"]):
            by_sig[sig] = o
    options = sorted(by_sig.values(), key=lambda o: (o["arrive"] + CHANGE_PENALTY * o["changes"], o["walk0"] + o["walk1"]))[:60]
    # o variantă cu mai puține schimbări, care pleacă cel puțin la fel de târziu și ajunge cel puțin la fel de devreme, e mai bună
    options = [o for o in options if not any(
        p is not o and p["changes"] <= o["changes"] and p["arrive"] <= o["arrive"] and p["start"] >= o["start"] and
        (p["changes"], p["arrive"], -p["start"]) != (o["changes"], o["arrive"], -o["start"]) for p in options)]
    out, seen = [], set()
    for o in options:
        sig = tuple(leg["code"] for leg in o["legs"])
        if sig in seen or o["arrive"] + CHANGE_PENALTY * o["changes"] > best + 30:
            continue
        seen.add(sig)
        o["start_hm"], o["arrive_hm"] = hm(o["start"]), hm(o["arrive"])
        o["total"] = round(o["arrive"] - o["start"])
        for leg in o["legs"]:
            leg["dep_hm"], leg["arr_hm"], leg["ride"] = hm(leg["dep"]), hm(leg["arr"]), round(leg["arr"] - leg["dep"])
            leg["board"], leg["alight"] = leg["board"].replace("_", " "), leg["alight"].replace("_", " ")
        out.append(o)
        if len(out) == MAX_OPTIONS:
            break
    return out


def parse_time(s, now):
    m = re.match(r"^(\d{1,2})[:.](\d{2})$", (s or "").strip())
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)) * 60 + int(m.group(2))
    return now.hour * 60 + now.minute + now.second / 60
