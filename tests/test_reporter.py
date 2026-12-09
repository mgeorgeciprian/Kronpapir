"""Reporterul de serviciu (apă, curent, gaz, trafic): selecție, grupare, scriere, decizie. Fără apeluri reale."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import ai.reporter as r
from editorial import dedup, store

NOW = datetime(2026, 12, 9, 15, 0)
BOILER = " Articolul a apărut prima dată pe Monitorul Expres Știri."


def raw(title, content, source, url, hours_ago=2):
    return {"title": title, "content": content, "source": source, "url": url,
            "date": (NOW - timedelta(hours=hours_ago)).isoformat()}


def write_raw(tmp_path, items):
    d = tmp_path / "articles" / "x"
    d.mkdir(parents=True)
    for i, it in enumerate(items):
        (d / f"{i}.json").write_text(json.dumps(it, ensure_ascii=False))
    return tmp_path / "articles"


def test_topics_from_title_only():
    assert r.topic_of({"title": "Apa va fi oprită joi în cartierul Tractorul", "content": ""}) == "apa"
    assert r.topic_of({"title": "Accident grav pe DN1, între Perșani și Vlădeni", "content": ""}) == "accident"
    assert r.topic_of({"title": "Circulație alternativă pe DN 13, la Rupea", "content": ""}) == "trafic"
    assert r.topic_of({"title": "Frigul și efortul pot suprasolicita inima", "content": "după deszăpezirea curții"}) is None
    assert r.topic_of({"title": "Accident domestic la Codlea", "content": "un bărbat a căzut de pe scară"}) is None


def test_load_raw_keeps_recent_local_topic_stories(tmp_path, monkeypatch):
    items = [
        raw("Apa va fi oprită joi în Brașov, pe strada Lungă", "Compania Apa Brașov anunță lucrări.", "News BV", "u1"),
        raw("Apa va fi oprită joi în Cluj", "Compania de apă din Cluj anunță lucrări.", "Digi24", "u2"),
        raw("Apa va fi oprită în Săcele", "Lucrări în Săcele.", "News BV", "u3", hours_ago=60),
        raw("Concert la Brașov", "Filarmonica Brașov.", "News BV", "u4"),
    ]
    monkeypatch.setattr(r, "RAW_DIR", write_raw(tmp_path, items))
    assert [a["url"] for a in r.load_raw(18, NOW)] == ["u1"]


def test_cluster_same_event_from_several_sources_but_not_same_source_boilerplate():
    a = dict(raw("Accident grav pe DN1, între Perșani și Vlădeni. Traficul este blocat",
                 "Un TIR și o autoutilitară s-au ciocnit pe DN1 la Perșani; șase persoane implicate." + BOILER,
                 "Monitorul Expres", "a"), _topic="accident")
    b = dict(raw("DN1, blocat în zona Dealul Perșani după un accident între un TIR și o autoutilitară",
                 "Șase persoane implicate în accidentul de pe DN1, Perșani, TIR și autoutilitară.", "News BV", "b"),
             _topic="accident")
    c = dict(raw("Deszăpezirea a continuat noaptea pe străzile din Brașov",
                 "Utilaje pe străzi." + BOILER, "Monitorul Expres", "c"), _topic="trafic")
    groups = r.cluster([a, b, c])
    assert sorted(len(g["items"]) for g in groups) == [1, 2]


class FakeClient:
    def __init__(self, article):
        self.article = article
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        assert "SURSELE" in kw["messages"][0]["content"]
        return SimpleNamespace(stop_reason="end_turn", usage=None,
                               content=[SimpleNamespace(type="text", text=json.dumps(self.article))])


class FakeChecker:
    def __init__(self, result):
        self.result = result

    def check(self, *a, **k):
        return self.result


ARTICLE = {"title": "Apa se oprește joi pe strada Lungă din Brașov",
           "meta_description": "x" * 150, "excerpt": "Potrivit Companiei Apa Brașov, apa se oprește joi.",
           "content_html": "<p>Potrivit Companiei Apa Brașov, apa se oprește joi pe strada Lungă.</p>",
           "slug": "apa-oprita-strada-lunga", "keywords": ["apă oprită Brașov"], "category": "local"}


def _group():
    it = dict(raw("Apa va fi oprită joi pe strada Lungă din Brașov",
                  "Compania Apa Brașov anunță că apa se oprește joi pe strada Lungă.", "News BV", "https://x/u1"),
              _topic="apa")
    return r.cluster([it])[0]


def _reporter(monkeypatch, check):
    monkeypatch.setattr("ai.rewriter._budget_ok", lambda *a: True)
    monkeypatch.setattr("ai.rewriter._record_cost", lambda *a: None)
    return r.Reporter(client=FakeClient(ARTICLE), checker=FakeChecker(check))


def test_good_article_is_published_with_sources(monkeypatch):
    rep = _reporter(monkeypatch, {"scor": 9, "erori_blocante": [], "subiect_sensibil": False, "recomandari": []})
    art, decision, _ = rep.report(_group())
    assert decision == "published"
    assert art["source_type"] == "redactie" and art["reviewed_by"] == ""
    assert 'href="https://x/u1"' in art["content"] and "Surse:" in art["content"]
    assert art["slug"].startswith("apa-oprita-strada-lunga-")


def test_sensitive_story_goes_to_draft(monkeypatch):
    rep = _reporter(monkeypatch, {"scor": 9, "erori_blocante": [], "subiect_sensibil": True,
                                  "motiv_sensibil": "accident cu victime", "recomandari": []})
    assert rep.report(_group())[1] == "draft"


def test_run_writes_once_and_remembers_sources(tmp_path, monkeypatch):
    items = [raw("Apa va fi oprită joi pe strada Lungă din Brașov",
                 "Compania Apa Brașov anunță că apa se oprește joi pe strada Lungă.", "News BV", "https://x/u1")]
    monkeypatch.setattr(r, "RAW_DIR", write_raw(tmp_path, items))
    monkeypatch.setattr(r, "SEEN_FILE", tmp_path / "seen.json")
    monkeypatch.setattr(r, "AVARII_STORE", tmp_path / "nu-exista.json")
    monkeypatch.setattr(store, "PROCESSED_DIR", tmp_path / "processed")
    monkeypatch.setattr(store, "DRAFTS_DIR", tmp_path / "drafts")
    monkeypatch.setattr(r, "published_index", lambda: dedup.Index([]))
    monkeypatch.setattr("utils.seo.notify_search_engines", lambda urls: None)
    rep = _reporter(monkeypatch, {"scor": 9, "erori_blocante": [], "subiect_sensibil": False, "recomandari": []})
    assert r.run(18, 4, reporter=rep, now=NOW)["written"] == 1
    assert len(list((tmp_path / "processed").glob("*.json"))) == 1
    assert r.run(18, 4, reporter=rep, now=NOW)["written"] == 0


def test_official_water_and_gas_items_become_sources(tmp_path, monkeypatch):
    store_file = tmp_path / "store.json"
    base = {"localitate": "Brașov", "strazi": ["Str. Lungă"], "start": "2026-12-10T08:00", "end": "2026-12-10T16:00",
            "motiv": "Lucrări", "status": "Programată", "source_name": "Compania Apa Brașov",
            "first_seen": (NOW - timedelta(hours=1)).isoformat()}
    store_file.write_text(json.dumps({"items": {
        "a": dict(base, tip="apa", source_url="https://apa/1"),
        "b": dict(base, tip="apa", interventii=True, source_url="https://apa/2"),
        "c": dict(base, tip="curent", source_url="https://deer/3"),
        "d": dict(base, tip="apa", status="Rezolvat", source_url="https://apa/4"),
    }}, ensure_ascii=False))
    monkeypatch.setattr(r, "AVARII_STORE", store_file)
    got = r.load_official(18, NOW)
    assert [g["url"] for g in got] == ["https://apa/1"]
    assert got[0]["_official"] and "Str. Lungă" in got[0]["content"]
