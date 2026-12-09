"""Distribuție Energie Electrică România (DEER), zona Transilvania Sud: întreruperi de curent.

Datele vin din API-ul public pe care îl folosește harta de pe
https://www.distributie-energie.ro/intreruperi-deer/ (outages.distributie-energie.ro, fără robots.txt):
- /api/scheduled/TS/0/15: întreruperile programate în următoarele 15 zile;
- /api/scheduled/TS/0/azi: cele de azi (de obicei incluse și în lista de 15 zile);
- /api/incidents/TS/0: întreruperile accidentale în curs.
Păstrăm doar rândurile din județul Brașov. Un rând = o stradă; le grupăm pe lucrare și localitate.
"""
import re

from .common import dmy_hm, norm_ws

SOURCE = "deer"
SOURCE_NAME = "Distribuție Energie Electrică România (Transilvania Sud)"
PAGE_URL = "https://www.distributie-energie.ro/intreruperi-deer/"
API = "https://outages.distributie-energie.ro/api"
SCHEDULED_URLS = (f"{API}/scheduled/TS/0/15", f"{API}/scheduled/TS/0/azi")
INCIDENTS_URL = f"{API}/incidents/TS/0"


def is_brasov(row):
    county = (row.get("judet") or row.get("sucursala") or "").upper()
    return county.replace("SDEE ", "").strip() in ("BRASOV", "BRAȘOV")


def split_address(text):
    """„DUMBRAVITA, VLADENI, Strada  MARE” -> („DUMBRAVITA”, „VLADENI”, „Strada MARE”)."""
    parts = [norm_ws(p) for p in (text or "").split(",")]
    place = parts[0] if parts else None
    street_at = next((i for i, p in enumerate(parts[1:], 1)
                      if re.match(r"^(strada|str\.|cale|calea|alee|aleea|bulevardul|bd\.|b-dul|piata|piața|"
                                  r"drum|soseaua|șoseaua|intrarea|fundatura|fundătura|splai|pasaj|loc:)", p, re.I)), None)
    if street_at is None:
        village = ", ".join(parts[1:]) or None
        return place, village, None
    village = ", ".join(parts[1:street_at]) or None
    return place, village, ", ".join(parts[street_at:]) or None


def scheduled_items(rows, places):
    groups = {}
    for row in rows:
        if not is_brasov(row) or not row.get("id"):
            continue
        place, village, street = split_address(row.get("ansambluFunctional") or row.get("adresa"))
        uat = places.resolve(place) if place else None
        key = (str(row["id"]), uat or (place or "").lower())
        it = groups.get(key)
        if not it:
            it = groups[key] = {
                "id": f"curent-{row['id']}-{uat or re.sub(r'[^a-z0-9]+', '-', (place or 'x').lower())}",
                "tip": "curent", "fel": "programata", "localitate": place, "uat": uat, "sate": [],
                "strazi": [], "start": dmy_hm(row.get("dataProgramareStart")),
                "end": dmy_hm(row.get("dataProgramareStop")), "motiv": None,
                "durata": norm_ws(row.get("durataProgramare")) or None,
                "retea": {"MT": "medie tensiune", "JT": "joasă tensiune", "IT": "înaltă tensiune"}.get(row.get("nivel")),
                "source": SOURCE, "source_name": SOURCE_NAME, "source_url": PAGE_URL,
                "data_url": SCHEDULED_URLS[0],
            }
        if village and village not in it["sate"]:
            it["sate"].append(village)
        if street and street not in it["strazi"]:
            it["strazi"].append(street)
    return list(groups.values())


def incident_items(rows, places):
    out = []
    for row in rows:
        if not is_brasov(row) or not row.get("id"):
            continue
        place = norm_ws(row.get("localitate")) or None
        addr = norm_ws(row.get("adresa"))
        if not place:
            m = re.match(r"^loc(?:alitate)?\s*:\s*([^,;]+)", addr, re.I)
            place = norm_ws(m.group(1)) if m else None
        uat = places.resolve(place) if place else None
        out.append({
            "id": f"curent-acc-{row['id']}", "tip": "curent", "fel": "accidentala",
            "localitate": place, "uat": uat, "sate": [norm_ws(row["sat"])] if row.get("sat") else [],
            "strazi": [addr] if addr else [], "start": dmy_hm(row.get("dataStart")),
            "end": dmy_hm(row.get("dataStop")), "motiv": None,
            "source": SOURCE, "source_name": SOURCE_NAME, "source_url": PAGE_URL, "data_url": INCIDENTS_URL,
        })
    return out


def fetch(client, places):
    rows = []
    for url in SCHEDULED_URLS:
        data = client.request_json(url)
        if not isinstance(data, list):
            raise ValueError(f"{url} nu a întors o listă")
        rows += data
    seen, unique = set(), []
    for r in rows:  # lista „azi” se repetă în cea de 15 zile
        k = (r.get("id"), r.get("ansambluFunctional"))
        if k not in seen:
            seen.add(k)
            unique.append(r)
    incidents = client.request_json(INCIDENTS_URL)
    if not isinstance(incidents, list):
        raise ValueError(f"{INCIDENTS_URL} nu a întors o listă")
    return scheduled_items(unique, places) + incident_items(incidents, places)
