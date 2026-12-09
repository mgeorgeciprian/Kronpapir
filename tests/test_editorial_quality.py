import run_pipeline
from ai.editorial import EditorialAgent, TRUTH_RULES
from ai.rewriter import editorial_text


def _art(n, chars):
    return {"title": f"Știrea {n}", "source": "Digi24", "url": f"https://x/{n}", "content": "<p>" + "a " * (chars // 2) + "</p>"}


def test_editorial_text_strips_html():
    assert editorial_text({"content": "<p>Unu</p>\n<p>doi</p>"}) == "Unu doi"


def test_short_stories_are_not_used_and_no_call_is_made():
    agent = EditorialAgent.__new__(EditorialAgent)
    agent._call_claude = lambda *a, **k: (_ for _ in ()).throw(AssertionError("nu trebuia apelat"))
    assert agent.write_national([_art(1, 1000), _art(2, 100), _art(3, 50)]) is None


def test_usable_keeps_long_stories():
    assert [a["title"] for a in EditorialAgent._usable([_art(1, 1000), _art(2, 100), _art(3, 900)], 5)] == ["Știrea 1", "Știrea 3"]


def test_prompts_carry_truth_rules():
    assert "Nu adăuga nimic din memorie" in TRUTH_RULES


def test_draft_gets_fact_check_and_drops_inputs(monkeypatch):
    saved = {}
    monkeypatch.setattr(run_pipeline, "fact_check_editorial",
                        lambda ed, inputs: {"scor": 4, "erori_blocante": [{"tip": "x"}], "recomandari": [], "model": "m"} if inputs else None)
    import editorial.store as store
    monkeypatch.setattr(store, "save_draft", lambda art, reason="": saved.update(art=art, reason=reason) or art)
    run_pipeline.save_editorial_draft({"title": "T", "content": "C", "_inputs": [_art(1, 1000)]})
    assert "_inputs" not in saved["art"]
    assert saved["art"]["fact_check"]["scor"] == 4
    assert "scor 4/10, 1 eroare" in saved["reason"]


def test_good_editorial_is_published_automatically(monkeypatch):
    import editorial.store as store
    import utils.seo
    monkeypatch.setattr(utils.seo, "notify_search_engines", lambda urls: None)
    published = {}
    monkeypatch.setattr(run_pipeline, "fact_check_editorial",
                        lambda ed, inputs: {"scor": 8, "erori_blocante": [], "recomandari": [], "model": "m"})
    monkeypatch.setattr(store, "_write_json_atomic", lambda path, data: published.update(path=path, art=data))
    monkeypatch.setattr(store, "save_draft", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ciornă")))
    art = run_pipeline.save_editorial_draft({"title": "T", "content": "C", "_inputs": [_art(1, 1000)]})
    assert art["status"] == "published" and art["auto_published"] is True
    assert art["reviewed_by"] == "" and published["path"].parent == store.PROCESSED_DIR
    from editorial import presentation as pres
    assert art["index_approved_by"] and not pres.should_noindex(art)


def test_editorial_with_errors_or_low_score_stays_draft(monkeypatch):
    import editorial.store as store
    for result in ({"scor": 9, "erori_blocante": [{"tip": "x"}]}, {"scor": 7, "erori_blocante": []}, None):
        saved = {}
        monkeypatch.setattr(run_pipeline, "fact_check_editorial", lambda ed, inputs, r=result: r)
        monkeypatch.setattr(store, "save_draft", lambda art, reason="": saved.update(art=art) or art)
        monkeypatch.setattr(store, "publish_editorial_automatic",
                            lambda *a: (_ for _ in ()).throw(AssertionError("publicat")))
        run_pipeline.save_editorial_draft({"title": "T", "content": "C", "_inputs": [_art(1, 1000)]})
        assert saved["art"]["title"] == "T"


def test_facebook_skips_unreviewed_editorials():
    from social.facebook_poster import select_articles

    class H:
        def is_posted(self, _id):
            return False
    arts = [{"id": "e1", "is_editorial": True, "date": "2026-12-09", "reviewed_by": ""},
            {"id": "l1", "type": "local", "date": "2026-12-09"}]
    assert "editorial" not in select_articles(arts, H(), "editorial")
    arts[0]["reviewed_by"] = "George"
    assert select_articles(arts, H(), "editorial")["editorial"]["id"] == "e1"


def test_index_approval_lifts_noindex_but_not_byline():
    from editorial import presentation as pres
    art = {"source_type": "editorial", "reviewed_by": "", "reviewed_at": "", "title": "E"}
    assert pres.should_noindex(art)
    art["index_approved_by"] = "George"
    assert not pres.should_noindex(art)
    assert "verificare umană" not in pres.byline(art)["text"]
