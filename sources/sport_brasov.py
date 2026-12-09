"""Sport Brașov: meciurile, rezultatele și clasamentul CSM Corona Brașov (hochei pe gheață, seniori).

Sursa: https://icehockey.ro, sistemul de competiții al Federației Române de Hochei pe Gheață
(linkat de pe https://frhg.ro). robots.txt: `User-agent: *` fără restricții.
Site-ul ține campionatul ales în sesiune: întâi deschidem /championship/<id>/0 (setează cookie-ul),
apoi /schedule și /standing. Verificăm că fiecare meci și fiecare echipă din clasament au linkuri
cu /event/<id>/, ca să nu amestecăm competițiile.

Clasamentul se ordonează exact ca pe site (js/datatable.js): puncte, apoi meciurile directe
(puncte, golaveraj, goluri marcate, goluri primite), apoi golaveraj, goluri marcate, goluri primite.

Fotbal (FC Brașov / SR Brașov): nicio sursă oficială accesibilă automat (frfotbal.ro, sistemul FRF
pentru Liga 2/3, nu mai are DNS; AJF Brașov nu are site; site-urile cluburilor au doar articole).
Nu îl colectăm.

Rezultatul: data/sport/hochei.json. Rulare: python -m sources.sport_brasov [--dry-run] [--data-dir data]
"""
import argparse
import html
import json
import logging
import os
import re
import sys
import urllib.request
from datetime import datetime
from http.cookiejar import CookieJar
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import FetchError, PoliteClient

log = logging.getLogger("sources.sport_brasov")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
SITE = "https://icehockey.ro"
CHAMPIONSHIP = 49  # „Men's Senior Championship” = Campionatul Național de seniori
COMPETITION = "Campionatul Național de hochei pe gheață (seniori)"
TEAM = "CSM Corona Brasov"
TEAM_LABEL = "CSM Corona Brașov"
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
STANDING_COLS = ["gp", "w", "otw", "psw", "otl", "psl", "l", "gf", "ga", "gd", "p",
                 "h2h_p", "h2h_gf", "h2h_ga", "h2h_gd", "team_id"]
# Nume afișate cu diacritice (site-ul le scrie fără); cheile sunt exact cum apar pe icehockey.ro.
NAMES = {"CSM Corona Brasov": "CSM Corona Brașov", "CSA Steaua Bucuresti": "CSA Steaua București",
         "CSM Galati": "CSM Galați", "Sportul Studentesc": "Sportul Studențesc",
         "Pat. Olimpic Brasov": "Patinoarul Olimpic Brașov", "Pat. Doru Tureanu, Bucuresti": "Patinoarul Doru Tureanu, București",
         "Pat. Galati": "Patinoarul din Galați"}


class CookieClient(PoliteClient):
    """PoliteClient cu sesiune (cookie-uri); aceleași reguli: robots.txt, o cerere la 2 secunde, retry."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def _send(self, req):
        with self._opener.open(req, timeout=self.timeout) as resp:
            return resp.status, resp.read()


def _text(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _rows(page, table_id):
    i = page.find(f'id="{table_id}"')
    if i < 0:
        raise ValueError(f"Nu găsesc tabelul {table_id}")
    body = page[i:page.find("</table>", i)]
    return re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", body)


def _cells(row):
    return re.findall(r"(?s)<t[hd][^>]*>(.*?)</t[hd]>", row)


def _date(day, time_):
    d, mon, y = day.split()
    hh, mm = (int(x) for x in time_.split(":")) if time_ else (0, 0)
    dt = datetime(int(y), MONTHS_EN.index(mon[:3]) + 1, int(d), hh, mm, tzinfo=TZ)
    # 00:00 = ora nu e anunțată încă (așa apar toate meciurile din faza următoare)
    return dt.date().isoformat(), (None if (hh, mm) == (0, 0) else dt.isoformat(timespec="minutes"))


def parse_schedule(page, championship=CHAMPIONSHIP):
    """Tabelul cu toate meciurile campionatului -> listă de meciuri (toate echipele)."""
    out = []
    for row in _rows(page, "tablazat")[1:]:
        row = re.sub(r"(?s)<!--.*?-->", "", row)
        raw = _cells(row)
        if len(raw) < 10:
            continue
        c = [_text(x) for x in raw]
        events = {int(e) for e in re.findall(r"/event/(\d+)/", row)}
        if events != {championship}:
            raise ValueError(f"Meciul {c[1]} nu e din campionatul {championship}")
        season = re.search(r"/season/(\d+)", row)
        game = re.search(r"/game/(\d+)/event/(\d+)/season/(\d+)", row)
        score = re.fullmatch(r"(\d+)\s*-\s*(\d+)", c[7])
        day, start = _date(c[2], c[3])
        out.append({
            "game_no": c[1], "date": day, "start": start, "venue": c[4] or None,
            "home": c[5], "away": c[6],
            "home_score": int(score.group(1)) if score else None,
            "away_score": int(score.group(2)) if score else None,
            "phase": c[8] or None, "status": c[9] or None,
            "finished": bool(score) and (c[9] or "").lower().startswith("game completed"),
            "url": f"{SITE}/game/{game.group(1)}/event/{game.group(2)}/season/{game.group(3)}" if game else None,
            "season_id": int(season.group(1)) if season else None,
        })
    if not out:
        raise ValueError("Programul nu are niciun meci")
    return out


def _sort_key(r):
    return (-r["p"], -r["h2h_p"], -r["h2h_gd"], -r["h2h_gf"], r["h2h_ga"], -r["gd"], -r["gf"], r["ga"])


def parse_standings(page, championship=CHAMPIONSHIP):
    """Clasamentul, ordonat ca pe site. Fiecare echipă trebuie să aibă link spre /event/<championship>/."""
    rows = []
    for row in _rows(page, "standingsTableTeam")[1:]:
        raw = _cells(row)
        if len(raw) < 2 + len(STANDING_COLS):
            continue
        link = re.search(r"/team/(\d+)/event/(\d+)/", row)
        if not link or int(link.group(2)) != championship:
            raise ValueError("Clasamentul nu e din campionatul cerut")
        vals = [_text(x) for x in raw[2:2 + len(STANDING_COLS)]]
        r = {"team": _text(raw[1])}
        r.update({k: int(v) for k, v in zip(STANDING_COLS, vals)})
        rows.append(r)
    if not rows:
        raise ValueError("Clasament gol")
    rows.sort(key=_sort_key)
    for i, r in enumerate(rows, 1):
        r["pos"] = i
    return rows


def display(name):
    return NAMES.get(name, name)


def team_matches(matches, team=TEAM):
    out = []
    for m in matches:
        if team not in (m["home"], m["away"]):
            continue
        home = m["home"] == team
        res = None
        if m["finished"]:
            us, them = (m["home_score"], m["away_score"]) if home else (m["away_score"], m["home_score"])
            res = "V" if us > them else "I" if us < them else "E"
        out.append(dict(m, home_team=home, opponent=display(m["away"] if home else m["home"]), result=res))
    return out


def fetch(client, championship=CHAMPIONSHIP):
    client.request_bytes(f"{SITE}/championship/{championship}/0", accept="text/html")  # alege campionatul (sesiune)
    sched_url = f"{SITE}/schedule?sort1=game_date&sort2=game_time&order=asc&perPage=200&page=1"
    matches = parse_schedule(client.request_bytes(sched_url, accept="text/html").decode("utf-8", "replace"), championship)
    standings = parse_standings(client.request_bytes(f"{SITE}/standing", accept="text/html").decode("utf-8", "replace"),
                                championship)
    return matches, standings


def out_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "sport" / "hochei.json"


def run(data_dir=None, client=None, dry_run=False, now=None):
    now = now or datetime.now(TZ)
    data_root = Path(data_dir or BASE_DIR / "data")
    client = client or CookieClient(cache_dir=None)
    matches, standings = fetch(client)
    mine = team_matches(matches)
    payload = {
        "updated": now.isoformat(timespec="seconds"), "team": TEAM_LABEL, "sport": "Hochei pe gheață",
        "competition": COMPETITION, "season_id": matches[0]["season_id"],
        "source": "Federația Română de Hochei pe Gheață (icehockey.ro)",
        "source_url": f"{SITE}/championship/{CHAMPIONSHIP}/0",
        "matches": mine,
        "standings": [dict(r, team=display(r["team"]), is_team=r["team"] == TEAM) for r in standings],
        "skipped": [{"team": "FC Brașov / SR Brașov (fotbal)",
                     "reason": "nicio sursă oficială accesibilă automat pentru Liga 3 / Liga 4"}],
    }
    done = sum(1 for m in mine if m["finished"])
    log.info("Hochei: %d meciuri Corona (%d jucate), %d echipe în clasament, %d cereri",
             len(mine), done, len(standings), client.requests_made)
    if not dry_run:
        path = out_path(data_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description="Meciurile și clasamentul CSM Corona Brașov (hochei)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        run(data_dir=args.data_dir, dry_run=args.dry_run)
    except (FetchError, ValueError) as e:
        log.error("Sport Brașov a eșuat: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
