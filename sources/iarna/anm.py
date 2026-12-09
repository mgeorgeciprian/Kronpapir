"""Administrația Națională de Meteorologie (meteoromania.ro): avertizări pentru județul Brașov și stratul de zăpadă.

Surse (fluxuri publicate de ANM, robots.txt fără restricții):
- https://www.meteoromania.ro/avertizari-xml.php: avertizările și informările generale. Fiecare
  avertizare are lista județelor (`<judet cod="BV" culoare="1">`) și a zonelor (`<zona cod="BV_1400">`)
  cu codul de culoare: 1 galben, 2 portocaliu, 3 roșu (0 = județul nu e vizat, doar zonele lui).
  Informările nu au hartă pe județe.
- https://www.meteoromania.ro/avertizari-nowcasting-xml.php: avertizările de foarte scurtă durată;
  zona e text („Județul Brașov: …”), culoarea vine ca nume.
- https://www.meteoromania.ro/wp-json/meteoapi/v2/starea-vremii: datele stațiilor meteo
  (folosim doar stratul de zăpadă și temperatura stațiilor din județ).

Termenii ANM (https://www.meteoromania.ro/link-uri/conditii-de-utilizare/) interzic reproducerea
textelor fără acord scris. De aceea nu copiem mesajele: păstrăm doar faptele (tipul, codul, zona din
județ, intervalul, fenomenele numite prin cuvinte-cheie, rafala maximă) și linkul la ANM.
"""
import hashlib
import html
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime

WARNINGS_URL = "https://www.meteoromania.ro/avertizari-xml.php"
NOWCASTING_URL = "https://www.meteoromania.ro/avertizari-nowcasting-xml.php"
STATIONS_URL = "https://www.meteoromania.ro/wp-json/meteoapi/v2/starea-vremii"
WARNINGS_PAGE = "https://www.meteoromania.ro/avertizari/"
NOWCASTING_PAGE = "https://www.meteoromania.ro/avertizari-nowcasting/"
STATIONS_PAGE = "https://www.meteoromania.ro/"
SOURCE = "Administrația Națională de Meteorologie (ANM)"

COLORS = {1: "galben", 2: "portocaliu", 3: "roșu"}
COLOR_RANK = {"galben": 1, "portocaliu": 2, "roșu": 3}

# Stațiile ANM din județul Brașov (Vârful Omu e pe creasta Bucegilor, la granița județului).
STATIONS = {
    "BRASOV GHIMBAV": "Brașov-Ghimbav",
    "PREDEAL": "Predeal",
    "FAGARAS": "Făgăraș",
    "VARFUL OMU": "Vârful Omu (Bucegi)",
}

# Fenomene numite în textele ANM → eticheta noastră (în ordinea în care le afișăm).
PHENOMENA = [
    (r"viscol puternic", "viscol puternic"),
    (r"viscol", "viscol"),
    (r"(?:intensific\w* (?:puternice )?ale v[aâ]ntului|v[aâ]ntul va avea intensific|rafal)", "vânt puternic"),
    (r"ninsori|ninsoare|va ninge|ninge ", "ninsori"),
    (r"strat de z[aă]pad", "strat de zăpadă"),
    (r"precipita[tț]ii mixte|lapovi[tț]", "precipitații mixte"),
    (r"polei", "polei"),
    (r"\bger\b|temperaturi (?:foarte )?sc[aă]zute|minimele termice", "ger"),
    (r"cea[tț][aă]", "ceață"),
    (r"\bploi|averse", "ploi"),
    (r"canicul|disconfort termic", "caniculă"),
    (r"grindin", "grindină"),
    (r"desc[aă]rc[aă]ri electrice|instabilitate atmosferic", "instabilitate atmosferică"),
]


def fold(text):
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def ro(text):
    """Diacriticele cu virgulă (ANM amestecă ş/ţ cu sedilă)."""
    return (text or "").translate(str.maketrans("şţŞŢ", "șțȘȚ"))


def clean(text):
    text = ro(html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip(" ;\n\t")


def html_to_text(markup):
    text = re.sub(r"<(?:br|/p|/div|/li)[^>]*>", "\n", markup or "", flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = ro(html.unescape(text)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def phenomena_in(text):
    folded = fold(text)
    found = []
    for pattern, label in PHENOMENA:
        if re.search(fold(pattern), folded) and label not in found:
            if label == "viscol" and "viscol puternic" in found:
                continue
            found.append(label)
    return found


def max_gust(text):
    """Cea mai mare viteză la rafală pomenită („70...90 km/h”, „120-140 km/h”) sau None."""
    best = None
    for m in re.finditer(r"(\d{2,3})\s*(?:\.{2,3}|-|–)?\s*(\d{2,3})?\s*km/h", text or ""):
        v = int(m.group(2) or m.group(1))
        best = v if best is None or v > best else best
    return best


def sections_by_color(message):
    """{"galben": text, "portocaliu": text, ...} din mesajul HTML al unei avertizări."""
    text = html_to_text(message)
    parts = re.split(r"\bCOD (GALBEN|PORTOCALIU|RO[ȘS]U)\b", text)
    out = {}
    for i in range(1, len(parts) - 1, 2):
        color = {"GALBEN": "galben", "PORTOCALIU": "portocaliu"}.get(parts[i], "roșu")
        out[color] = out.get(color, "") + "\n" + parts[i + 1]
    return out


def section_field(section, label):
    m = re.search(label + r"[^:\n]*:\s*(.+?)\s*(?=Fenomene vizate|Zone afectate|Interval de valabilitate|\n|$)",
                  section or "")
    return clean(m.group(1)) if m else None


def zone_label(code):
    """BV_1400 → „zona de munte de peste 1400 m”; BV_munte → „zona de munte”."""
    rest = code.split("_", 1)[1] if "_" in code else ""
    m = re.match(r"(\d{3,4})", rest)
    if m:
        return f"zona de munte de peste {m.group(1)} m"
    if rest.startswith("munte"):
        return "zona de munte"
    return "o parte a județului"


def _iso(value):
    try:
        return datetime.fromisoformat(value).isoformat(timespec="minutes")
    except (TypeError, ValueError):
        return None


def _id(*parts):
    return hashlib.sha1("|".join(str(p) for p in parts).encode()).hexdigest()[:12]


def parse_warnings(raw, fetched_at, county="BV"):
    """Avertizările care vizează județul (sau zone din el) și informările naționale."""
    root = ET.fromstring(raw)
    items = []
    for av in root.iter("avertizare"):
        a = av.attrib
        kind = "informare" if a.get("tipMesaj") == "2" else "avertizare"
        issued, expires = _iso(a.get("dataAparitiei")), _iso(a.get("dataExpirarii"))
        message = a.get("mesaj") or ""
        base = {
            "kind": kind,
            "type_name": clean(a.get("numeTipMesaj")) or None,
            "issued": issued,
            "expires": expires,
            "source": SOURCE,
            "source_url": WARNINGS_URL,
            "link": WARNINGS_PAGE,
            "fetched_at": fetched_at,
        }
        if kind == "informare":
            text = html_to_text(message)
            declared = clean(a.get("fenomeneVizate"))
            items.append(dict(
                base, id=_id("inf", issued, expires), code=None, scope="național",
                areas=[], interval=clean(a.get("intervalul")) or None,
                phenomena=[declared] if declared and not declared.lower().startswith("conform")
                else phenomena_in(text) or None,
                max_gust_kmh=None,
                mentions_brasov="brasov" in fold(text),
            ))
            continue
        areas = {}
        for el in list(av.iter("judet")) + list(av.iter("zona")):
            code = el.attrib.get("cod") or ""
            if code != county and not code.startswith(county + "_"):
                continue
            try:
                color = COLORS.get(int(el.attrib.get("culoare") or 0))
            except ValueError:
                color = None
            if not color:
                continue
            label = "tot județul" if el.tag == "judet" else zone_label(code)
            if label not in areas.setdefault(color, []):
                areas[color].append(label)
        if not areas:
            continue
        sections = sections_by_color(message)
        for color, labels in areas.items():
            sec = sections.get(color, "")
            interval = section_field(sec, r"Interval de valabilitate") or clean(a.get("intervalul")) or None
            body = sec or html_to_text(message)
            items.append(dict(
                base, id=_id("av", issued, expires, color), code=color, scope="județ",
                areas=labels, interval=interval,
                phenomena=phenomena_in(body) or None,
                max_gust_kmh=max_gust(body),
            ))
    return items


def parse_nowcasting(raw, fetched_at, county_name="brasov"):
    root = ET.fromstring(raw)
    items = []
    for av in root.iter("avertizare"):
        a = av.attrib
        zone = clean(re.sub(r"<[^>]+>", " ", html.unescape(a.get("zona") or "")))
        if county_name not in fold(zone):
            continue
        color = fold(a.get("numeCuloare")).strip()
        color = {"galben": "galben", "portocaliu": "portocaliu", "rosu": "roșu"}.get(color)
        text = a.get("semnalare") or ""
        start, end = _iso(a.get("dataInceput")), _iso(a.get("dataSfarsit"))
        items.append({
            "id": _id("now", a.get("creat"), start, end, zone),
            "kind": "nowcasting",
            "type_name": "Avertizare nowcasting",
            "code": color,
            "scope": "județ",
            "areas": [zone],
            "issued": _iso((a.get("creat") or "").replace(" ", "T")) or start,
            "start": start,
            "expires": end,
            "interval": None,
            "phenomena": phenomena_in(text) or None,
            "max_gust_kmh": max_gust(text),
            "source": SOURCE,
            "source_url": NOWCASTING_URL,
            "link": NOWCASTING_PAGE,
            "fetched_at": fetched_at,
        })
    return items


def _num(text):
    m = re.search(r"-?\d+(?:\.\d+)?", text or "")
    return float(m.group(0)) if m else None


def parse_stations(raw, fetched_at):
    data = json.loads(raw)
    out = []
    for feat in data.get("features") or []:
        p = feat.get("properties", feat)
        name = STATIONS.get((p.get("nume") or "").strip().upper())
        if not name:
            continue
        snow = p.get("zapada") or ""
        m = re.match(r"\s*(\d+)\s*cm(?:\s*la ora\s*(\d{1,2}))?", snow)
        updated = clean(p.get("actualizat"))
        um = re.match(r"(\d{2})-(\d{2})-(\d{4}) ora (\d{2}):(\d{2})", updated)
        observed = f"{um.group(3)}-{um.group(2)}-{um.group(1)}T{um.group(4)}:{um.group(5)}" if um else None
        temp = p.get("tempe")
        out.append({
            "station": name,
            "snow_cm": int(m.group(1)) if m else None,
            "snow_hour": int(m.group(2)) if m and m.group(2) else None,
            "temp_c": _num(temp) if temp and "indisponibil" not in str(temp) else None,
            "observed_at": observed,
            "source": SOURCE,
            "source_url": STATIONS_URL,
            "link": STATIONS_PAGE,
            "fetched_at": fetched_at,
        })
    order = list(STATIONS.values())
    out.sort(key=lambda s: order.index(s["station"]))
    return out
