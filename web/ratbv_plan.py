"""Căutarea de traseu „De la … până la …” pentru autobuzele RAT Brașov.

Locurile: o stație (după nume), o adresă cu număr („Strada Lungă 25”), o stradă (din OSM, sources/ratbv_geo.py),
un reper cunoscut („Gara”) sau poziția telefonului („@45.66,25.61”).

Mersul pe jos: pe rețeaua de străzi, trotuare și alei din OSM (data/ratbv/walk.json), cu Dijkstra de la loc până la
stațiile din jur, la 75 m pe minut; luăm stațiile până la MAX_WALK_M pe drumul real. Fără rețea (fișier lipsă),
revenim la distanța în linie dreaptă × WALK_FACTOR, pe cel mult MAX_WALK_KM.

Căutăm, pe orarul de azi (web.ratbv.trips_today): rutele directe și cele cu o schimbare (aceeași stație sau o stație
la cel mult TRANSFER_KM, cu cel puțin TRANSFER_MIN minute între autobuze). Ordonăm după ora sosirii, cu 5 minute
penalizare pentru fiecare schimbare. Totul e calculat din orar: nu știm întârzierile reale.
"""
import heapq
import math
import re
from array import array
from datetime import datetime

from sources import ratbv as src
from sources import ratbv_geo as geo_src
from sources.ratbv_geo import CENTER, STREET_TYPES, km, norm_number, plain, street_key

WALK_FACTOR = 1.3
WALK_KM_PER_MIN = 0.075
MAX_WALK_KM = 0.65
MAX_WALK_M = 1000          # pe rețeaua pietonală: cam 13 minute
SNAP_M = 250               # un punct mai departe de atât de orice alee/stradă nu se leagă de rețea
WALK_ONLY_M = 2500         # arătăm și varianta „doar pe jos” până la atât
TRANSFER_KM = 0.25
TRANSFER_MIN = 2
CHANGE_PENALTY = 5
MAX_OPTIONS = 4
# repere: ce scriu oamenii → stația RAT
ALIASES = {"gara": "Terminal Gara", "gara brasov": "Terminal Gara", "gara cfr": "Terminal Gara",
           "gara mare brasov": "Terminal Gara", "autogara 1": "Terminal Gara", "centru": "Livada Poștei",
           "centrul vechi": "Livada Poștei", "piata sfatului": "Livada Poștei", "aeroport": "Aeroportul Brașov",
           "aeroportul": "Aeroportul Brașov", "poiana": "Poiana Brașov", "spitalul judetean": "Spitalul Județean",
           "coresi": "Coresi", "afi": "Hidro A", "afi brasov": "Hidro A"}

_geo_cache = {"key": None, "geo": {}, "routes": {}, "grid": {}}
_walk_cache = {"key": None, "net": None}


def walk_min(dist_km):
    """Linie dreaptă: ocolim cu WALK_FACTOR."""
    return max(1, math.ceil(dist_km * WALK_FACTOR / WALK_KM_PER_MIN))


def walk_min_m(meters):
    """Distanță pe drumul real: fără factor de ocol."""
    return max(1, math.ceil(meters / 1000 / WALK_KM_PER_MIN))


# ---------- rețeaua pietonală ----------

class WalkNet:
    """Graful pietonal din walk.json, în array-uri compacte (CSR): câțiva MB în fiecare proces gunicorn."""
    CELL = (0.002, 0.003)  # ~220 m × ~230 m

    def __init__(self, raw):
        self.lat = array("d", (x / 1e6 for x in raw["lat"]))
        self.lon = array("d", (x / 1e6 for x in raw["lon"]))
        n = len(self.lat)
        if raw.get("off") and len(raw["off"]) == n + 1:  # CSR gata făcut de sources/ratbv_geo.py
            self.off, self.to, self.w = array("l", raw["off"]), array("l", raw["to"]), array("l", raw["w"])
            self._build_grid(n)
            return
        e = raw["edges"]
        deg = [0] * (n + 1)
        for k in range(0, len(e), 3):
            deg[e[k]] += 1
            deg[e[k + 1]] += 1
        self.off = array("l", [0]) * (n + 1)
        acc = 0
        for i in range(n):
            self.off[i] = acc
            acc += deg[i]
        self.off[n] = acc
        self.to = array("l", [0]) * acc
        self.w = array("l", [0]) * acc
        fill = array("l", self.off)
        for k in range(0, len(e), 3):
            a, b, d = e[k], e[k + 1], e[k + 2]
            self.to[fill[a]], self.w[fill[a]] = b, d
            fill[a] += 1
            self.to[fill[b]], self.w[fill[b]] = a, d
            fill[b] += 1
        self._build_grid(n)

    def _build_grid(self, n):
        self.grid = {}
        c0, c1, lat, lon = self.CELL[0], self.CELL[1], self.lat, self.lon
        for i in range(n):
            self.grid.setdefault((int(lat[i] / c0), int(lon[i] / c1)), []).append(i)

    def _cell(self, la, lo):
        return (int(la / self.CELL[0]), int(lo / self.CELL[1]))

    def snap(self, pt):
        """(nod, metri) cel mai apropiat de punct, sau None dacă nu e nicio stradă în SNAP_M."""
        c = self._cell(pt[0], pt[1])
        best = None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in self.grid.get((c[0] + dx, c[1] + dy), ()):
                    d = km(pt, (self.lat[i], self.lon[i])) * 1000
                    if best is None or d < best[1]:
                        best = (i, d)
        return best if best and best[1] <= SNAP_M else None

    def dists(self, sources, max_m):
        """Dijkstra din mai multe surse [(nod, metri de pornire)]: {nod: metri} până la max_m."""
        dist = {}
        heap = []
        for node, d0 in sources:
            if d0 <= max_m and d0 < dist.get(node, float("inf")):
                dist[node] = d0
                heapq.heappush(heap, (d0, node))
        done = set()
        off, to, w = self.off, self.to, self.w
        while heap:
            d, u = heapq.heappop(heap)
            if u in done:
                continue
            done.add(u)
            for k in range(off[u], off[u + 1]):
                v, nd = to[k], d + w[k]
                if nd <= max_m and nd < dist.get(v, float("inf")):
                    dist[v] = nd
                    heapq.heappush(heap, (nd, v))
        return dist

    def from_points(self, pts, max_m):
        """Distanțele pe jos de la oricare dintre puncte. None dacă niciun punct nu e lângă o stradă."""
        sources = [(sn[0], sn[1]) for sn in (self.snap(tuple(p)) for p in pts) if sn]
        return self.dists(sources, max_m) if sources else None

    def to_point(self, dist, pt):
        """Metri până la un punct (prin nodul cel mai apropiat de el), din rezultatul lui from_points."""
        sn = self.snap(tuple(pt))
        if not sn or sn[0] not in dist:
            return None
        return dist[sn[0]] + sn[1]


def load_walk(data_dir=None):
    """Rețeaua pietonală, încărcată o dată pe proces și reîncărcată când se schimbă fișierul. None dacă lipsește."""
    import json
    path = geo_src.walk_paths(data_dir)[1]
    try:
        key = path.stat().st_mtime_ns
    except OSError:
        return None
    if _walk_cache["key"] != key:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            _walk_cache.update(key=key, net=WalkNet(raw) if raw.get("lat") else None)
        except (OSError, ValueError, KeyError, IndexError):
            _walk_cache.update(key=key, net=None)
    return _walk_cache["net"]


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
    addr = _address_place(raw, geo)
    if addr:
        return addr, []
    pref = sorted({v for k, v in stop_names.items() if k.startswith(t)})
    spref = sorted({st["name"] for k, st in streets.items() if street_key(k).startswith(sk)}) if len(sk) >= 3 else []
    if len(pref) == 1 and not spref:
        return _stop_place(pref[0], routes), []
    if len(spref) == 1 and not pref:
        return _street_place(next(st for st in streets.values() if st["name"] == spref[0])), []
    contains = sorted({v for k, v in stop_names.items() if t in k}) + \
        sorted({st["name"] for k, st in streets.items() if sk and sk in street_key(k)})
    return None, (pref + spref + [c for c in contains if c not in pref and c not in spref])[:12]


ADDRESS_RE = re.compile(r"^(?P<street>.*?\D)[\s,]+(?:nr\.?\s*)?(?P<num>\d+\s*[a-zA-Z]?)\s*(?:,\s*(?P<city>[^,0-9]+))?\s*$")


def _address_place(raw, geo):
    """„Strada Lungă 25”, „Str. Lunga nr. 25A, Brașov” → punctul adresei din OSM.

    Număr lipsă din OSM: interpolăm între vecinii de aceeași paritate (pe aceeași parte a străzii); dacă e doar
    într-o parte, luăm cel mai apropiat număr. Fără niciun număr pe stradă: strada, ca înainte.
    """
    m = ADDRESS_RE.match(raw.strip())
    if not m:
        return None
    sk = street_key(m.group("street").strip(" ,"))
    num = norm_number(m.group("num"))
    if not sk or not num:
        return None
    addresses = geo.get("addresses") or {}
    entry = addresses.get(sk)
    if not entry:
        keys = [k for k in addresses if k.startswith(sk)] if len(sk) >= 4 else []
        entry = addresses[keys[0]] if len(keys) == 1 else None
    if not entry:
        st = (geo.get("streets") or {})
        same = [v for k, v in st.items() if street_key(k) == sk]
        if same:
            place = _street_place(same[0])
            place["number_missing"] = num
            return place
        return None
    nums = entry["nums"]
    city = plain(m.group("city") or "")
    if city:
        in_city = [x for x in nums if plain(x[3]) == city]
        nums = in_city or nums
    # aceeași stradă în mai multe localități: grupul cel mai apropiat de centrul Brașovului (ca la străzi)
    groups = _clusters([(x[1], x[2]) for x in nums], 1.5)
    best_group = set(min(groups, key=lambda g: min(km(CENTER, q) for q in g)))
    nums = [x for x in nums if (x[1], x[2]) in best_group]
    label = f"{entry['name']} {m.group('num').replace(' ', '').upper() if num[-1:].isalpha() else num}"
    exact = [x for x in nums if x[0] == num]
    if exact:
        return {"name": label, "kind": "address", "pts": [(exact[0][1], exact[0][2])], "slugs": set(), "label": label,
                "other_places": len(groups) - 1}
    n = int(re.match(r"\d+", num).group())
    same_side = [x for x in nums if int(re.match(r"\d+", x[0]).group()) % 2 == n % 2] or nums
    vals = [(int(re.match(r"\d+", x[0]).group()), (x[1], x[2])) for x in same_side]
    lower = max((v for v in vals if v[0] < n), default=None, key=lambda v: v[0])
    higher = min((v for v in vals if v[0] > n), default=None, key=lambda v: v[0])
    if lower and higher and higher[0] - lower[0] <= 40:
        f = (n - lower[0]) / (higher[0] - lower[0])
        pt = (lower[1][0] + (higher[1][0] - lower[1][0]) * f, lower[1][1] + (higher[1][1] - lower[1][1]) * f)
        approx = f"între nr. {lower[0]} și {higher[0]}"
    else:
        near_v = min(vals, key=lambda v: abs(v[0] - n))
        if abs(near_v[0] - n) > 20:  # pe partea asta a străzii nu e nimic aproape: oricare parte
            all_vals = [(int(re.match(r"\d+", x[0]).group()), (x[1], x[2])) for x in nums]
            near_v = min(all_vals, key=lambda v: abs(v[0] - n))
        pt, approx = near_v[1], f"lângă nr. {near_v[0]}"
    return {"name": label, "kind": "address", "pts": [pt], "slugs": set(), "label": label, "approx": approx,
            "other_places": len(groups) - 1}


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


def access(place, routes, grid, walk=None, meters=None):
    """{(traseu, index): minute pe jos} pentru stațiile de lângă loc; în `meters` (dacă e dat) și distanța în metri.

    Cu rețeaua pietonală: distanța pe drumul real până la stațiile din jur. Fără ea, sau dacă locul nu e lângă
    nicio stradă din rețea: linie dreaptă × WALK_FACTOR, ca înainte.
    """
    out = {}
    meters = meters if meters is not None else {}
    for rk, r in routes.items():
        for i, s in enumerate(r["stops"]):
            if s["slug"] in place["slugs"] and (not s["pt"] or not place["pts"] or
                                                 min(km(s["pt"], q) for q in place["pts"]) < 1.5):
                out[(rk, i)] = 0
                meters[(rk, i)] = 0
    dist = walk.from_points(place["pts"], MAX_WALK_M) if walk and place["pts"] else None
    if dist is not None:
        reach_km = MAX_WALK_M / 1000
        for p in place["pts"]:
            for rk, i, _d in near(grid, routes, p, reach_km):
                if out.get((rk, i)) == 0:
                    continue
                m = walk.to_point(dist, routes[rk]["stops"][i]["pt"])
                if m is None or m > MAX_WALK_M:
                    continue
                w = walk_min_m(m)
                if (rk, i) not in out or w < out[(rk, i)]:
                    out[(rk, i)], meters[(rk, i)] = w, round(m)
        if out:
            return out
    for p in place["pts"]:
        for rk, i, d in near(grid, routes, p, MAX_WALK_KM):
            w = 0 if (rk, i) in out and out[(rk, i)] == 0 else walk_min(d)
            if (rk, i) not in out or w < out[(rk, i)]:
                out[(rk, i)] = w
                meters[(rk, i)] = 0 if w == 0 else round(d * WALK_FACTOR * 1000)
    return out


def walk_only(src_place, dst_place, walk):
    """Tot drumul pe jos, dacă e sub WALK_ONLY_M: {"min", "m"} sau None."""
    if not walk or not src_place.get("pts") or not dst_place.get("pts"):
        return None
    # în linie dreaptă deja prea departe: nu mai căutăm pe străzi (Dijkstra pe 2,5 km costă ~0,25 s)
    if min(km(tuple(a), tuple(b)) for a in src_place["pts"] for b in dst_place["pts"]) * 1000 > WALK_ONLY_M / WALK_FACTOR:
        return None
    dist = walk.from_points(src_place["pts"], WALK_ONLY_M)
    if not dist:
        return None
    best = min((m for m in (walk.to_point(dist, p) for p in dst_place["pts"]) if m is not None), default=None)
    if best is None or best > WALK_ONLY_M:
        return None
    return {"min": walk_min_m(best), "m": int(round(best / 10.0) * 10)}


# ---------- căutare ----------

def plan(src_place, dst_place, routes, grid, trips_for, start_min, walk=None):
    """Opțiunile, cele mai bune primele. trips_for(cheie) → cursele de azi (minute pe stație)."""
    orig_m, dest_m = {}, {}
    orig, dest = access(src_place, routes, grid, walk, orig_m), access(dst_place, routes, grid, walk, dest_m)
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
                                "start": t1[i] - w0, "walk0_m": orig_m.get((rk, i), 0),
                                "walk1_m": dest_m.get((rk, j), 0)})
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
                                            "walk0_m": orig_m.get((rk, i), 0), "walk1_m": dest_m.get((rk2, l), 0),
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
