"""Versiunea Markdown a articolelor, /llms.txt și robots.txt."""
from editorial import markdown_export as mx


def test_html_to_markdown_basic_blocks():
    html = ('<p>Primul <strong>paragraf</strong> cu <a href="/stiri/x">link</a>.</p>'
            '<h2>Ce faci</h2><ul><li>unu</li><li>doi</li></ul><ol><li>a</li><li>b</li></ol>'
            '<script>alert(1)</script><blockquote>citat</blockquote>')
    md = mx.html_to_markdown(html)
    assert "Primul **paragraf** cu [link](https://kronpapir.ro/stiri/x)." in md
    assert "## Ce faci" in md
    assert "- unu\n- doi" in md and "1. a\n2. b" in md
    assert "> citat" in md
    assert "alert" not in md


def test_plain_text_content_is_kept():
    assert mx.html_to_markdown("Rândul unu.\n\nRândul doi.") == "Rândul unu.\n\nRândul doi."


def _art(**kw):
    base = {"id": "a1", "slug": "stire-test", "title": "Știre test", "date": "2026-12-09T10:00:00",
            "category": "local", "content": "<p>Corpul știrii.</p>", "excerpt": "Rezumat diferit",
            "source_type": "date_oficiale", "source": "Primăria Brașov",
            "source_url": "https://www.brasovcity.ro/x"}
    base.update(kw)
    return base


def test_article_markdown_has_title_url_source():
    md = mx.article_markdown(_art(), "Știri Locale")
    assert md.startswith("# Știre test\n")
    assert "- URL: https://kronpapir.ro/stiri/stire-test" in md
    assert "- Categoria: Știri Locale" in md
    assert "> Rezumat diferit" in md
    assert "Corpul știrii." in md
    assert "[Primăria Brașov](https://www.brasovcity.ro/x)" in md
    assert mx.markdown_url(_art()) == "https://kronpapir.ro/stiri/stire-test.md"


def test_summary_repeating_body_is_skipped():
    md = mx.article_markdown(_art(excerpt="Corpul știrii."))
    assert "> Corpul" not in md


def test_llms_txt_lists_only_indexable_articles():
    good = _art()
    hidden = _art(id="e1", slug="editorial-neverificat", title="Editorial", source_type="editorial",
                  reviewed_by="", reviewed_at="")
    txt = mx.llms_txt([hidden, good])
    assert txt.startswith("# KronPapir\n\n> ")
    assert "## Secțiuni" in txt and "/afaceri-brasov/licitatii" in txt
    assert "stire-test.md" in txt
    assert "editorial-neverificat" not in txt


def test_routes_markdown_negotiation_and_robots(monkeypatch):
    from web import app as webapp
    monkeypatch.setattr(webapp, "load_articles", lambda *a, **k: [_art()])
    c = webapp.app.test_client()
    r = c.get("/stiri/stire-test.md")
    assert r.status_code == 200 and r.headers["Content-Type"].startswith("text/markdown")
    assert r.headers["Link"] == '<https://kronpapir.ro/stiri/stire-test>; rel="canonical"'
    r = c.get("/stiri/stire-test", headers={"Accept": "text/markdown"})
    assert r.headers["Content-Type"].startswith("text/markdown") and r.headers["Vary"].startswith("Accept")
    browser = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    assert not webapp.app.test_request_context(headers={"Accept": browser}).request.accept_mimetypes is None
    with webapp.app.test_request_context(headers={"Accept": browser}):
        assert not webapp.wants_markdown()
    with webapp.app.test_request_context(headers={"Accept": "*/*"}):
        assert not webapp.wants_markdown()
    assert c.get("/llms.txt").headers["Content-Type"].startswith("text/markdown")
    robots = c.get("/robots.txt").data.decode()
    assert "User-agent: GPTBot" in robots and "User-agent: ClaudeBot" in robots
    assert "Disallow: /admin" in robots and "Sitemap: https://kronpapir.ro/sitemap.xml" in robots
