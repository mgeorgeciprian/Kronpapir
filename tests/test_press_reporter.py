"""Reporterul de comunicate (ai/press_reporter.py): descoperire, date, prima rulare, ciorne. Fără rețea și fără API."""
import json
from datetime import datetime, timedelta

import pytest
from bs4 import BeautifulSoup

from ai import press_reporter as pr
from editorial import store as editorial_store


def test_parse_date_formats():
    assert pr._parse_date("Mon, 10 Feb 2025 19:18:19 +0200").date().isoformat() == "2025-02-10"
    assert pr._parse_date("2026-12-10T08:30:00+02:00").date().isoformat() == "2026-12-10"
    assert pr._parse_date("Publicat la 09.12.2026").date().isoformat() == "2026-12-09"
    assert pr._parse_date("") is None
    assert pr._parse_date("fără dată") is None


def test_page_date_from_meta_and_time():
    soup = BeautifulSoup('<meta property="article:published_time" content="2026-12-11T10:00:00+02:00">', "html.parser")
    assert pr._page_date(soup).startswith("2026-12-11")
    soup = BeautifulSoup('<time datetime="2026-12-01">1 dec</time>', "html.parser")
    assert pr._page_date(soup) == "2026-12-01"
    assert pr._page_date(BeautifulSoup("<p>nimic</p>", "html.parser")) == ""


def _fetcher(tmp_path, sources, pages):
    (tmp_path / "config").mkdir(exist_ok=True)
    cfg = tmp_path / "config" / "primary_sources.yaml"
    cfg.write_text(json.dumps({"sources": sources}), encoding="utf-8")  # JSON e YAML valid
    f = pr.PrimarySourceFetcher(cfg, tmp_path / "data" / "seen.json")
    f._get = lambda url, verify=True: pages.get(url)
    return f


def test_link_selector_picks_only_posts(tmp_path):
    page = """<a href="/despre-noi/conducere/">Conducere și organizare instituție</a>
    <h2><a rel="bookmark" href="https://p.ro/eroii-aviatiei-omagiati-la-conferinta/">Eroii aviației omagiați la conferință</a></h2>"""
    src = {"id": "pref", "name": "Prefectura", "list_url": "https://p.ro/media/presa/",
           "link_selector": "a[rel=bookmark]", "autodiscovery": False}
    items = _fetcher(tmp_path, [src], {src["list_url"]: page}).discover(src)
    assert [i["url"] for i in items] == ["https://p.ro/eroii-aviatiei-omagiati-la-conferinta/"]
    assert items[0]["source_id"] == "pref"


def test_sort_by_id_puts_newest_first(tmp_path):
    page = "".join(f'<a href="/index.php/82-noutati/{n}-stire-{n}">Titlu suficient de lung pentru știrea {n}</a>'
                   for n in (6133, 7291, 6492, 7246))
    src = {"id": "isj", "name": "ISJ", "list_url": "https://isj.ro/?view=featured",
           "link_pattern": r"^/index.php/82-noutati/\d+-", "sort_by_id": True, "autodiscovery": False}
    items = _fetcher(tmp_path, [src], {src["list_url"]: page}).discover(src, limit=2)
    assert [i["url"].rsplit("/", 1)[1].split("-")[0] for i in items] == ["7291", "7246"]


def test_ca_extra_builds_bundle_with_certifi(tmp_path):
    import certifi
    (tmp_path / "config" / "certs").mkdir(parents=True)
    (tmp_path / "config" / "certs" / "inter.pem").write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    src = {"id": "ipj", "name": "IPJ", "list_url": "https://x.ro/", "ca_extra": "config/certs/inter.pem"}
    bundle = _fetcher(tmp_path, [src], {})._verify_for(src)
    text = open(bundle).read()
    assert text.startswith(open(certifi.where()).read()[:200]) and text.rstrip().endswith("END CERTIFICATE-----")
    assert _fetcher(tmp_path, [{"id": "a"}], {})._verify_for({"id": "a"}) is True


class FakeAgent:
    calls = []

    def __init__(self, *a, **k):
        pass

    def write_from_document(self, doc, source):
        FakeAgent.calls.append(doc["url"])
        return {"status": "published", "article": {
            "id": f"id-{len(FakeAgent.calls)}", "title": f"Titlu {doc['url']}", "slug": f"s{len(FakeAgent.calls)}",
            "category": "cultura", "content": "<p>x</p>", "url": doc["url"]}}  # modelul își alege categoria


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "data" / "processed").mkdir(parents=True)
    monkeypatch.setattr(pr, "ReporterAgent", FakeAgent)
    monkeypatch.setattr(editorial_store, "DRAFTS_DIR", tmp_path / "data" / "drafts")
    FakeAgent.calls = []
    docs = {}

    def setup(sources, items, dates):
        (tmp_path / "config" / "primary_sources.yaml").write_text(json.dumps({"sources": sources}), encoding="utf-8")
        monkeypatch.setattr(pr.PrimarySourceFetcher, "discover",
                            lambda self, s, limit=10: [dict(i, source_id=s["id"]) for i in items[s["id"]]])
        monkeypatch.setattr(pr.PrimarySourceFetcher, "fetch_document",
                            lambda self, item: {"url": item["url"], "title": item["title"], "date": dates.get(item["url"], ""),
                                                "text": "t" * 400, "image": ""})
        return tmp_path
    return setup


def _run(base):
    return pr.run_reporter(base, "k", model="m", max_articles=5, include_weather=False)


def test_first_run_without_dates_only_remembers(env):
    src = {"id": "ipj", "name": "IPJ", "list_url": "u", "category": "local"}
    items = {"ipj": [{"url": "https://a/1", "title": "unu"}, {"url": "https://a/2", "title": "doi"}]}
    base = env([src], items, {})
    stats = _run(base)
    assert FakeAgent.calls == [] and stats["baseline"] == 2
    # a doua rulare: un document nou apare în listă și se scrie
    items["ipj"].insert(0, {"url": "https://a/3", "title": "trei"})
    _run(base)
    assert FakeAgent.calls == ["https://a/3"]


def test_old_documents_are_skipped_and_dated_ones_written_on_first_run(env):
    src = {"id": "s", "name": "Săcele", "list_url": "u", "category": "local"}
    now = datetime.now()
    items = {"s": [{"url": "https://s/new", "title": "nou"}, {"url": "https://s/old", "title": "vechi"}]}
    dates = {"https://s/new": (now - timedelta(days=1)).isoformat(), "https://s/old": (now - timedelta(days=40)).isoformat()}
    stats = _run(env([src], items, dates))
    assert FakeAgent.calls == ["https://s/new"] and stats["old"] == 1


def test_already_covered_url_is_not_rewritten(env):
    src = {"id": "pb", "name": "Primăria", "list_url": "u", "category": "local"}
    base = env([src], {"pb": [{"url": "https://b/x", "title": "x"}]}, {"https://b/x": datetime.now().isoformat()})
    (base / "data" / "processed" / "old.json").write_text(json.dumps({"url": "https://b/x"}), encoding="utf-8")
    _run(base)
    assert FakeAgent.calls == []


def test_sensitive_sources_go_to_drafts(env):
    today = datetime.now().isoformat()
    sources = [{"id": "ipj", "name": "IPJ", "list_url": "u", "category": "social", "drafts": True},
               {"id": "pref", "name": "Prefectura", "list_url": "u", "category": "politica"},
               {"id": "s", "name": "Săcele", "list_url": "u", "category": "local"}]
    items = {"ipj": [{"url": "https://i/1", "title": "i"}], "pref": [{"url": "https://p/1", "title": "p"}],
             "s": [{"url": "https://s/1", "title": "s"}]}
    base = env(sources, items, {u: today for u in ("https://i/1", "https://p/1", "https://s/1")})
    stats = _run(base)
    assert stats["drafts"] == 2
    assert [json.loads(f.read_text())["url"] for f in (base / "data" / "processed").glob("*.json")] == ["https://s/1"]
    assert len(list((base / "data" / "drafts").glob("*.json"))) == 2


def test_accept_error_status_reads_404_with_content(tmp_path):
    class Resp:
        status_code, text, encoding, apparent_encoding = 404, "<div class='c'>conținut</div>", None, "utf-8"

        def raise_for_status(self):
            raise RuntimeError("404")

    f = _fetcher(tmp_path, [], {})
    del f._get  # folosim metoda reală, cu sesiune falsă
    f.session.get = lambda url, timeout=None, verify=True: Resp()
    assert f._get("https://b/x", accept_status=(404,)) == Resp.text
    assert f._get("https://b/x") is None
