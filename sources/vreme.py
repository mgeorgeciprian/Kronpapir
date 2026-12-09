"""Vremea și calitatea aerului în Brașov pentru caseta din dreapta de pe toate paginile.

Surse gratuite, cu folosire comercială permisă cu atribuire (site-ul are reclame):
- ANM, observațiile de la stația Brașov-Ghimbav (temperatură, cer, vânt, umezeală, zăpadă), din
  https://www.meteoromania.ro/wp-json/meteoapi/v2/starea-vremii, doar cu IARNA_ANM=on (aceeași decizie
  ca la Iarna în Brașov). ANM actualizează orar, deci cerem cel mult o dată la ANM_EVERY.
- MET Norway (Institutul Meteorologic Norvegian), Locationforecast 2.0 compact: prognoza pe ore și pe
  zile. Licență CC BY 4.0 / NLOD; termenii (https://api.met.no/doc/TermsOfService) cer User-Agent cu
  site, coordonate cu cel mult 4 zecimale și fără cereri inutile: cerem cel mult o dată la MET_EVERY.
  robots.txt blochează /weatherapi/ doar pentru Googlebot.
  Când ANM e oprit sau observația e veche, „acum” vine din prima oră a prognozei MET.
- Sensor.Community (rețea civică de senzori), PM2.5 și PM10 de la senzorii de exterior pe o rază de
  AIR_RADIUS_KM în jurul centrului; date ODbL. Senzori ieftini: valorile sunt orientative și cresc la
  umezeală mare. Indicele e calculat de noi după pragurile orare ale indicelui european (EEA).
  Datele oficiale rămân pe calitateaer.ro (RNMCA), la care trimite caseta.

Fiecare sursă își păstrează ultimele date bune; caseta (web/vreme.py) nu arată ce e mai vechi de pragurile ei.
Rezultatul: data/vreme/widget.json.

Rulare: python -m sources.vreme [--dry-run] [--data-dir DIR] [--force]
"""
import argparse
import json
import logging
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.iarna import anm_enabled
from sources.iarna.client import IarnaClient

log = logging.getLogger("sources.vreme")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
LAT, LON, ALT = 45.6427, 25.5887, 600   # centrul Brașovului

ANM_URL = "https://www.meteoromania.ro/wp-json/meteoapi/v2/starea-vremii"
ANM_STATION = "BRASOV GHIMBAV"
MET_URL = f"https://api.met.no/weatherapi/locationforecast/2.0/compact?lat={LAT}&lon={LON}&altitude={ALT}"
AIR_RADIUS_KM = 6
AIR_URL = f"https://data.sensor.community/airrohr/v1/filter/area={LAT},{LON},{AIR_RADIUS_KM}"

ANM_EVERY = timedelta(minutes=20)
MET_EVERY = timedelta(minutes=30)

SOURCES = {
    "anm": {"name": "ANM, stația Brașov-Ghimbav", "link": "https://www.meteoromania.ro/"},
    "met": {"name": "MET Norway (CC BY 4.0)", "link": "https://www.met.no/en/free-meteorological-data"},
    "air": {"name": "Sensor.Community (ODbL)", "link": "https://maps.sensor.community/#12/45.6427/25.5887"},
}

# Pragurile orare ale indicelui european al calității aerului (EEA), µg/m³: limita de sus a fiecărei clase.
EAQI_LEVELS = ["Bună", "Acceptabilă", "Moderată", "Slabă", "Foarte slabă", "Extrem de slabă"]
EAQI_PM25 = [10, 20, 25, 50, 75]
EAQI_PM10 = [20, 40, 50, 100, 150]

# Codurile de simbol MET (fără sufixul _day/_night/_polartwilight) -> descriere și emoji.
SYMBOLS = {
    "clearsky": ("Senin", "☀️"), "fair": ("Predominant senin", "🌤️"), "partlycloudy": ("Parțial noros", "⛅"),
    "cloudy": ("Înnorat", "☁️"), "fog": ("Ceață", "🌫️"),
    "lightrain": ("Ploaie slabă", "🌦️"), "rain": ("Ploaie", "🌧️"), "heavyrain": ("Ploaie puternică", "🌧️"),
    "lightrainshowers": ("Averse slabe", "🌦️"), "rainshowers": ("Averse", "🌦️"),
    "heavyrainshowers": ("Averse puternice", "🌧️"),
    "lightsleet": ("Lapoviță slabă", "🌨️"), "sleet": ("Lapoviță", "🌨️"), "heavysleet": ("Lapoviță puternică", "🌨️"),
    "lightsleetshowers": ("Lapoviță slabă", "🌨️"), "sleetshowers": ("Lapoviță", "🌨️"),
    "heavysleetshowers": ("Lapoviță puternică", "🌨️"),
    "lightsnow": ("Ninsoare slabă", "🌨️"), "snow": ("Ninsoare", "❄️"), "heavysnow": ("Ninsoare abundentă", "❄️"),
    "lightsnowshowers": ("Ninsoare slabă", "🌨️"), "snowshowers": ("Ninsoare", "❄️"),
    "heavysnowshowers": ("Ninsoare abundentă", "❄️"),
}


def symbol(code):
    """'lightsnowshowers_night' -> ('Ninsoare slabă', '🌨️'); orajele (…andthunder) primesc ⛈️."""
    if not code:
        return None, None
    base = code.split("_")[0]
    thunder = base.endswith("andthunder")
    base = base.removesuffix("andthunder")
    desc, icon = SYMBOLS.get(base, (None, "🌡️"))
    if thunder:
        return (f"{desc} cu descărcări electrice" if desc else "Furtună"), "⛈️"
    return desc, icon


def eaqi_class(value, limits):
    for i, top in enumerate(limits):
        if value <= top:
            return i
    return len(limits)


def _num(v):
    try:
        return float(str(v).replace(",", ".").split()[0])
    except (ValueError, IndexError, TypeError):
        return None


def _clean(s):
    return " ".join(str(s or "").replace("&nbsp;", " ").split())


# ANM scrie fără diacritice; corectăm cuvintele care apar în nebulozitate și fenomene.
DIACRITICE = {"si": "și", "partial": "parțial", "ceata": "ceață", "lapovita": "lapoviță", "burnita": "burniță", "aversa": "aversă",
              "averse": "averse", "slaba": "slabă", "slabe": "slabe", "puternica": "puternică", "chiciura": "chiciură",
              "bruma": "brumă", "ninsoare": "ninsoare", "descarcari": "descărcări", "electrice": "electrice",
              "grindina": "grindină", "zapada": "zăpadă", "viscolita": "viscolită", "acoperit": "acoperit"}


def diacritice(text):
    return " ".join(DIACRITICE.get(w.lower(), w) if w.islower() else w for w in text.split()) if text else text


def parse_anm(raw, station=ANM_STATION):
    """Observația de la stația ANM; None dacă stația lipsește din răspuns."""
    for feat in json.loads(raw).get("features") or []:
        p = feat.get("properties", feat)
        if _clean(p.get("nume")).upper() != station:
            continue
        updated = _clean(p.get("actualizat"))
        observed = None
        try:
            observed = datetime.strptime(updated, "%d-%m-%Y ora %H:%M").isoformat(timespec="minutes")
        except ValueError:
            pass
        temp = p.get("tempe")
        wind = _clean(p.get("vant"))
        sky = _clean(p.get("nebulozitate"))
        phen = _clean(p.get("fenomen_e"))
        snow = _clean(p.get("zapada"))
        return {
            "temp_c": None if "indisponibil" in str(temp) else _num(temp),
            "sky": diacritice(sky.lower()).capitalize() if sky and "indisponibil" not in sky else None,
            "phenomenon": diacritice(phen.lower()).capitalize() if phen and "indisponibil" not in phen else None,
            "wind_ms": _num(wind) if wind and "indisponibil" not in wind else None,
            "humidity": _num(p.get("umezeala")),
            "snow_cm": _num(snow) if snow and "indisponibil" not in snow else None,
            "observed_at": observed,
        }
    return None


def parse_met(raw, days=8, keep_hours=30):
    """Prognoza MET: primele `keep_hours` ore (ora curentă și următoarele le alege caseta la afișare)
    și următoarele zile complete (min/max, simbolul dimineții, precipitațiile). Păstrăm 8 zile ca pagina să aibă 7
    și după miezul nopții, până la următoarea citire."""
    series = json.loads(raw)["properties"]["timeseries"]
    hours, daily = [], {}
    for item in series:
        t = datetime.fromisoformat(item["time"].replace("Z", "+00:00")).astimezone(TZ)
        utc_hour = item["time"][11:13]
        d = item["data"]
        details = d["instant"]["details"]
        temp = details.get("air_temperature")
        nxt = d.get("next_1_hours") or d.get("next_6_hours") or {}
        if len(hours) < keep_hours:
            hours.append({"time": t.replace(tzinfo=None).isoformat(timespec="minutes"), "temp_c": temp,
                          "symbol": (nxt.get("summary") or {}).get("symbol_code"),
                          "wind_ms": details.get("wind_speed"), "humidity": details.get("relative_humidity"),
                          "precip_mm": (nxt.get("details") or {}).get("precipitation_amount")})
        day = daily.setdefault(t.date().isoformat(), {"date": t.date().isoformat(), "min_c": None, "max_c": None,
                                                      "symbol": None, "precip_mm": 0.0, "complete": False})
        if temp is not None:
            day["min_c"] = temp if day["min_c"] is None else min(day["min_c"], temp)
            day["max_c"] = temp if day["max_c"] is None else max(day["max_c"], temp)
        # Precipitațiile pe zi: intervalele de 6 ore care încep la 00/06/12/18 UTC, fără suprapuneri.
        # Simbolul zilei: intervalul 06–12 UTC (08/09–14/15 ora României). Ziua e completă când are pasul de 18 UTC.
        six = d.get("next_6_hours")
        if six and utc_hour in ("00", "06", "12", "18"):
            day["precip_mm"] += (six.get("details") or {}).get("precipitation_amount") or 0.0
            if utc_hour == "06":
                day["symbol"] = (six.get("summary") or {}).get("symbol_code")
            if utc_hour == "18":
                day["complete"] = True
    if not hours:
        raise ValueError("prognoza MET fără ore")
    today = hours[0]["time"][:10]
    out_days = []
    for key, dd in sorted(daily.items()):
        if key > today and dd["complete"] and dd["symbol"] and dd["min_c"] is not None:
            out_days.append({k: (round(v, 1) if k == "precip_mm" else v) for k, v in dd.items() if k != "complete"})
    return {"hourly": hours, "days": out_days[:days]}


def parse_air(raw, now_utc):
    """Mediana PM2.5/PM10 de la senzorii de exterior, ultima citire a fiecăruia din ultimele 30 de minute."""
    latest = {}
    for r in json.loads(raw):
        if str((r.get("location") or {}).get("indoor")) not in ("0", "False", "false"):
            continue
        values = {v["value_type"]: _num(v["value"]) for v in r.get("sensordatavalues") or []}
        if values.get("P1") is None or values.get("P2") is None:
            continue
        ts = datetime.strptime(r["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        if now_utc - ts > timedelta(minutes=30):
            continue
        pm10, pm25 = values["P1"], values["P2"]
        if not (0 <= pm25 <= 500 and 0 <= pm10 <= 1000):
            continue
        sid = (r.get("sensor") or {}).get("id")
        if sid not in latest or ts > latest[sid]["ts"]:
            latest[sid] = {"ts": ts, "pm25": pm25, "pm10": pm10}
    if not latest:
        return None
    pm25 = round(statistics.median(v["pm25"] for v in latest.values()), 1)
    pm10 = round(statistics.median(v["pm10"] for v in latest.values()), 1)
    level = max(eaqi_class(pm25, EAQI_PM25), eaqi_class(pm10, EAQI_PM10))
    measured = max(v["ts"] for v in latest.values()).astimezone(TZ).replace(tzinfo=None)
    return {"pm25": pm25, "pm10": pm10, "sensors": len(latest), "level": level, "label": EAQI_LEVELS[level],
            "measured_at": measured.isoformat(timespec="minutes")}


def data_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "vreme" / "widget.json"


def load(data_dir=None):
    try:
        return json.loads(data_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _due(state, key, every, now, force):
    fetched = (state.get(key) or {}).get("fetched_at")
    return force or not fetched or now - datetime.fromisoformat(fetched) >= every


def run(client=None, data_dir=None, dry_run=False, force=False, now=None):
    now_utc = now or datetime.now(timezone.utc)
    now_local = now_utc.astimezone(TZ).replace(tzinfo=None)
    client = client or IarnaClient(timeout=20, retries=2, backoff=3.0)
    state = load(data_dir)
    report = {}
    stamp = now_local.isoformat(timespec="minutes")

    jobs = [("met", MET_URL, "application/json", MET_EVERY, lambda raw: parse_met(raw)),
            ("air", AIR_URL, "application/json", timedelta(0), lambda raw: parse_air(raw, now_utc))]
    if anm_enabled():
        jobs.insert(0, ("anm", ANM_URL, "application/json", ANM_EVERY, lambda raw: parse_anm(raw)))
    else:
        state.pop("anm", None)   # ANM oprit: nu păstrăm și nu afișăm date ANM
        report["anm"] = {"skipped": "IARNA_ANM=off"}

    for key, url, accept, every, parse in jobs:
        if not _due(state, key, every, now_local, force):
            report[key] = {"skipped": "proaspăt"}
            continue
        try:
            data = parse(client.get(url, accept=accept))
        except Exception as e:   # o sursă căzută nu le oprește pe celelalte și nu le șterge datele vechi
            log.error("%s a eșuat: %s", key, e)
            state.setdefault(key, {})["error"] = f"{stamp}: {e}"[:300]
            report[key] = {"error": str(e)[:200]}
            continue
        if data is None:
            report[key] = {"empty": True}
            state.setdefault(key, {})["error"] = f"{stamp}: fără date"
            continue
        state[key] = {"data": data, "fetched_at": stamp, **SOURCES[key]}
        report[key] = {"ok": True}

    state["updated_at"] = stamp
    if not dry_run:
        _write(data_path(data_dir), state)
    return report, state


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true", help="cere toate sursele, indiferent de intervale")
    p.add_argument("--data-dir")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    report, state = run(data_dir=args.data_dir, dry_run=args.dry_run, force=args.force)
    log.info("Vreme: %s", json.dumps(report, ensure_ascii=False))
    if args.dry_run:
        print(json.dumps(state, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
