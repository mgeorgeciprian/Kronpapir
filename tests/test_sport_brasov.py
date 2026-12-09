import json
from datetime import date

import pytest

from data_pages_app import make_app
from sources import sport_brasov as sb
from web import sport


def _game_row(no, day, time_, home, away, result, status, game_id=None, event=49):
    link = (f'<a href="https://icehockey.ro/game/{game_id}/event/{event}/season/4"><button>Game Center</button></a>'
            if game_id else '<button class="btn" disabled>Game Center</button>')
    return (f'<tr><th scope="row">{no}</th><td>CNM {no}</td><td>{day}</td><td>{time_}</td><td>Pat. Olimpic Brasov</td>'
            f'<td><a href="https://icehockey.ro/team/1/event/{event}/season/4"><img src="x.png"> {home}</a></td>'
            f'<td><a href="https://icehockey.ro/team/2/event/{event}/season/4"><img src="x.png"> {away}</a></td>'
            f'<td><h4><b>{result}</b></h4></td><!-- <td>Round Robin</td> comentariu --><td>Round Robin</td>'
            f'<td> {status} </td><td>{link}</td></tr>')


SCHEDULE = ('<table id="tablazat"><tr><th>#</th></tr>'
            + _game_row(1, "18 Sep 2026", "18:30", "CSM Corona Brasov", "ACSHC Fenestela 68", "3 - 4", "Game Completed", 2087)
            + _game_row(2, "02 Oct 2026", "18:30", "ACSHC Fenestela 68", "CSM Corona Brasov", "0 - 3", "Game Completed", 2090)
            + _game_row(3, "04 Jan 2027", "00:00", "SC Miercurea Ciuc", "CSM Corona Brasov", "", "Scheduled")
            + _game_row(4, "05 Jan 2027", "18:00", "CSM Galati", "Sportul Studentesc", "", "")
            + "</table>")


def _standing_row(team, tid, vals):
    cells = "".join(f"<td>{v}</td>" for v in vals)
    return f'<tr><td>1</td><td><a href="https://icehockey.ro/team/{tid}/event/49/season/4">{team}</a></td>{cells}</tr>'


STANDINGS = ('<table id="standingsTableTeam" class="table"><tr><th>#</th></tr>'
             # GP W OTW PSW OTL PSL L GF GA GD P h2h_p h2h_gf h2h_ga h2h_gd id
             + _standing_row("ACSH Gheorgheni", 319, [14, 9, 1, 1, 0, 0, 3, 81, 27, 54, 31, 2, 2, 4, -2, 319])
             + _standing_row("CSM Corona Brasov", 320, [14, 10, 1, 0, 2, 0, 1, 65, 22, 43, 34, 0, 0, 0, 0, 320])
             + _standing_row("SC Miercurea Ciuc", 380, [14, 9, 0, 1, 1, 1, 2, 82, 21, 61, 31, 4, 4, 2, 2, 380])
             + "</table>")


def test_parse_schedule_and_team_matches():
    ms = sb.parse_schedule(SCHEDULE)
    assert len(ms) == 4 and ms[0]["home_score"] == 3 and ms[0]["away_score"] == 4 and ms[0]["finished"]
    assert ms[0]["start"] == "2026-09-18T18:30+03:00" and ms[0]["phase"] == "Round Robin"
    assert ms[2]["start"] is None and ms[2]["date"] == "2027-01-04" and ms[2]["url"] is None  # ora neanunțată
    mine = sb.team_matches(ms)
    assert [m["result"] for m in mine] == ["I", "V", None]
    assert mine[1]["opponent"] == "ACSHC Fenestela 68" and mine[2]["opponent"] == "SC Miercurea Ciuc"


def test_parse_schedule_rejects_other_championship():
    bad = SCHEDULE.replace("/event/49/", "/event/50/", 1)
    with pytest.raises(ValueError):
        sb.parse_schedule(bad)


def test_standings_sorted_like_the_site():
    rows = sb.parse_standings(STANDINGS)
    # 34 p primul; la 31 p decid meciurile directe (4 față de 2), nu golaverajul general
    assert [r["team"] for r in rows] == ["CSM Corona Brasov", "SC Miercurea Ciuc", "ACSH Gheorgheni"]
    assert rows[0]["pos"] == 1 and rows[0]["p"] == 34 and rows[1]["h2h_p"] == 4


class FakeClient:
    requests_made = 0

    def request_bytes(self, url, accept="*/*", **kw):
        self.requests_made += 1
        if "schedule" in url:
            return SCHEDULE.encode()
        if "standing" in url:
            return STANDINGS.encode()
        return b"<html></html>"


def test_run_and_page(tmp_path):
    data = sb.run(data_dir=tmp_path, client=FakeClient())
    assert data["standings"][0]["team"] == "CSM Corona Brașov" and data["standings"][0]["is_team"]
    path = tmp_path / "sport" / "hochei.json"
    assert json.loads(path.read_text(encoding="utf-8"))["season_id"] == 4
    app = make_app(sport.register, SPORT_HOCHEI_FILE=str(path))
    html = app.test_client().get(sport.PATH).get_data(as_text=True)
    assert '"@type": "SportsEvent"' in html and "Locul 1" in html and "34 de puncte" in html
    assert "3–4" in html and "neanunțată" in html


def test_jsonld_has_no_score_before_match():
    m = {"home": "CSM Corona Brasov", "away": "CSM Galati", "date": "2027-01-04", "start": None,
         "finished": False, "venue": "Pat. Olimpic Brasov", "url": None}
    ev = sport.event_jsonld(m, {"competition": "CN", "source_url": "https://icehockey.ro/championship/49/0"})
    assert ev["startDate"] == "2027-01-04" and "description" not in ev and ev["homeTeam"]["name"] == "CSM Corona Brașov"


def test_split_upcoming_and_played():
    ms = [{"date": "2026-09-18", "finished": True}, {"date": "2026-12-01", "finished": False},
          {"date": "2027-01-04", "finished": False}]
    played, upcoming = sport.split(ms, today=date(2026, 12, 9))
    assert len(played) == 1 and [m["date"] for m in upcoming] == ["2027-01-04"]
