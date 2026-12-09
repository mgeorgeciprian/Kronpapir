"""Posturi la stat (posturi.gov.ro): extragerea termenelor, colectarea fără rețea și paginile.

Run: python -m pytest tests/test_posturi_gov.py -q
"""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sources import posturi_gov as G  # noqa: E402
from web import jobs as jobs_web  # noqa: E402
from web import posturi as W  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 9, 6, 0)

DESC = """<div>Colegiul Exemplu Brașov organizează concurs.</div>
<div>DENUMIREA POSTULUI: Informatician</div>
<div><strong>NUMĂRUL POSTURILOR:</strong> <strong>2 posturi vacante</strong></div>
<div>1. Publicarea anunțului 09.12.2026</div>
<div>2. Data limită pentru depunerea dosarelor: 10.12.2026 – 23.12.2026, ora 14.00</div>
<div>5. Depunerea contestaţiilor privind rezultatele selecţiei dosarelor 30.12.2026</div>
<div>7. Susţinerea probei scrise 12.01.2027, ora 10.00</div>
<div>8. Afişarea rezultatului probei scrise 12.01.2027</div>
<div>Persoană de contact: Ionescu Maria, telefon 0268.000.000</div>"""

TABLE = """<table><tr><td>2.</td><td>Depunerea dosarelor de participare</td><td>Termen-limită: 21.12.2026, ora 14.00</td></tr>
<tr><td>7.</td><td>Proba scrisă</td><td>13 ianuarie 2027, ora 10</td></tr></table>"""


def page_html(desc, org="Colegiul Exemplu Brașov", posted="2026-12-09", term="2027-01-19"):
    ld = {"@context": "https://schema.org/", "@type": "JobPosting", "title": "Informatician", "description": desc,
          "datePosted": posted, "hiringOrganization": {"@type": "Organization", "name": org},
          "validThrough": term + "T23:59:59+03:00"}
    return (f'<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>'
            f'<a class="pg-btn-pill" href="https://posturi.gov.ro/wp-content/uploads/a.docx">Deschide</a>'
            f'<div class="pg-meta-line">Termen <strong class="pg-meta-deadline">{term}</strong></div>')


def test_extract_from_list_and_table():
    p = G.parse_job_page(page_html(DESC))
    assert p["institution"] == "Colegiul Exemplu Brașov" and p["portal_deadline"] == "2027-01-19"
    dl = G.extract_deadline(p["lines"], date(2026, 12, 9))
    assert dl == date(2026, 12, 23)
    assert G.extract_exam(p["lines"], after=dl) == (date(2027, 1, 12), "proba scrisă")
    assert G.extract_positions(p["lines"]) == 2
    t = G.parse_job_page(page_html(TABLE))
    assert G.extract_deadline(t["lines"]) == date(2026, 12, 21)
    assert G.extract_exam(t["lines"]) == (date(2027, 1, 13), "proba scrisă")
    assert G.extract_deadline(["Nimic despre termene aici."]) is None


def test_titles_and_places():
    assert G.tidy_title("ANUNT CONCURS INGINER II") == "Inginer II"
    assert G.tidy_title("REFERENT DE SPECIALITATE I") == "Referent de specialitate I"
    assert G.nice_place("BRAŞOV") == "Brașov"


class FakeClient:
    def __init__(self, items, pages):
        self.items, self.pages = items, pages
        self.requests_made = 0
        self.fetched = []

    def request_json(self, url, **kw):
        self.requests_made += 1
        if "pg_job_judet" in url and "/pg_job?" not in url:
            return [{"id": 442, "slug": "brasov", "name": "Brașov"}]
        if "/pg_job?" in url:
            return self.items if "page=1" in url else []
        if "/pg_job_oras?" in url:
            return [{"id": 441, "name": "BRAŞOV"}]
        if "/pg_job_categorie?" in url:
            return [{"id": 57, "name": "Funcție contractuală"}]
        if "/pg_job_tip?" in url:
            return [{"id": 62, "name": "Permanent"}]
        return []

    def request_bytes(self, url, **kw):
        self.requests_made += 1
        self.fetched.append(url)
        return self.pages[url].encode("utf-8")


ITEM = {"id": 63054, "date": "2026-12-09T00:00:00", "modified": "2026-12-09T07:00:00",
        "link": "https://posturi.gov.ro/joburi/informatician-28/", "title": {"rendered": "INFORMATICIAN"},
        "pg_job_oras": [441], "pg_job_tip": [62], "pg_job_categorie": [57], "pg_job_nivel": []}


def test_run_and_store(tmp_path):
    client = FakeClient([ITEM], {ITEM["link"]: page_html(DESC)})
    stats = G.run(data_dir=tmp_path, client=client, now=NOW)
    assert stats["noi"] == 1
    store = json.loads(G.store_path(tmp_path).read_text(encoding="utf-8"))
    job = store["jobs"]["63054"]
    assert job["slug"] == "63054-informatician" and job["locality"] == "Brașov"
    assert job["deadline"] == "2026-12-23" and job["exam_date"] == "2027-01-12" and job["positions"] == 2
    assert "Ionescu" not in json.dumps(store, ensure_ascii=False)  # persoana de contact nu se păstrează
    # nemodificat: nu se mai citește pagina
    client2 = FakeClient([ITEM], {})
    G.run(data_dir=tmp_path, client=client2, now=NOW + timedelta(hours=8))
    assert client2.fetched == []
    # dispărut din listă: inactiv
    G.run(data_dir=tmp_path, client=FakeClient([], {}), now=NOW + timedelta(days=1))
    assert json.loads(G.store_path(tmp_path).read_text(encoding="utf-8"))["jobs"]["63054"]["active"] is False


def job(**kw):
    base = {"id": "1", "slug": "1-informatician", "title": "Informatician", "institution": "Colegiul Exemplu Brașov",
            "locality": "Brașov", "category": "Funcție contractuală", "job_type": "Temporar", "positions": 2,
            "date_posted": "2026-12-09", "deadline": "2026-12-23", "exam_date": "2027-01-12", "exam_kind": "proba scrisă",
            "portal_deadline": "2027-01-19", "source_url": "https://posturi.gov.ro/joburi/x/", "active": True,
            "last_seen": "2026-12-09"}
    base.update(kw)
    return base


def test_groups_and_jsonld():
    opened, running = W.groups({"jobs": {"1": job(), "2": job(id="2", slug="2-x", deadline="2026-12-01"),
                                         "3": job(id="3", slug="3-y", active=False)}}, today="2026-12-09")
    assert [j["id"] for j in opened] == ["1"] and [j["id"] for j in running] == ["2"]
    ld = W.jobposting_jsonld(job())
    assert ld["validThrough"].startswith("2026-12-23T23:59:59") and ld["employmentType"] == "TEMPORARY"
    assert ld["totalJobOpenings"] == 2 and "baseSalary" not in ld
    assert ld["jobLocation"]["address"]["addressLocality"] == "Brașov"
    ld2 = W.jobposting_jsonld(job(locality=None, positions=None, job_type="Permanent"))
    assert "addressLocality" not in ld2["jobLocation"]["address"] and "employmentType" not in ld2 and "totalJobOpenings" not in ld2


@pytest.fixture
def client(tmp_path):
    today = datetime.now(W.TZ).date()
    d = lambda n: (today + timedelta(days=n)).isoformat()  # noqa: E731
    store = {"fetched_at": datetime.now(W.TZ).isoformat(), "jobs": {
        "1": job(deadline=d(5), exam_date=d(20), portal_deadline=d(30)),
        "2": job(id="2", slug="2-asistent-medical", title="Asistent medical", deadline=d(-3), portal_deadline=d(10)),
        "3": job(id="3", slug="3-vechi", title="Vechi", deadline=d(-40), portal_deadline=d(-30), active=False)}}
    path = tmp_path / "posturi.json"
    path.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
    app.add_template_filter(lambda a: "#", "article_url")
    app.config.update(POSTURI_STORE=str(path), JOBS_STORE=str(tmp_path / "nu-exista.json"), TESTING=True)
    jobs_web.register(app, {})  # ca în producție: ruta /locuri-de-munca-brasov/<slug> există și ea
    W.register(app, {})
    return app.test_client()


def test_pages(client):
    r = client.get("/locuri-de-munca-brasov/posturi-la-stat")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Informatician" in html and "Colegiul Exemplu Brașov" in html
    assert "Înscrieri încheiate" in html and "Asistent medical" in html and "Vechi" not in html
    r = client.get("/locuri-de-munca-brasov/posturi-la-stat/1-informatician")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and '"JobPosting"' in html.replace(" ", "")
    r = client.get("/locuri-de-munca-brasov/posturi-la-stat/2-asistent-medical")
    assert r.status_code == 200 and "JobPosting" not in r.get_data(as_text=True)
    assert client.get("/locuri-de-munca-brasov/posturi-la-stat/3-vechi").status_code == 410
    assert client.get("/locuri-de-munca-brasov/posturi-la-stat/1-alt-slug").status_code == 301
    assert client.get("/locuri-de-munca-brasov/posturi-la-stat/999-x").status_code == 404
    with client.application.test_request_context():
        locs = [e["loc"] for e in W.sitemap_entries()]
    assert locs[0].endswith("/posturi-la-stat") and any(l.endswith("/1-informatician") for l in locs)
    assert not any("3-vechi" in l for l in locs)
