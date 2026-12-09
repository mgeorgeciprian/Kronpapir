"""Versiunea Markdown a articolelor și fișierul /llms.txt, pentru asistenții AI și crawlerii lor.

- /stiri/<slug>.md (sau cererea cu `Accept: text/markdown`) întoarce articolul ca Markdown.
- /llms.txt descrie site-ul după propunerea https://llmstxt.org: titlu, rezumat, secțiuni cu linkuri.

Conversia HTML -> Markdown e făcută cu biblioteca standard: conținutul nostru are doar
paragrafe, titluri, liste, citate, linkuri, bold/italic și tabele simple.
"""
import re
from html import unescape
from html.parser import HTMLParser

from editorial import presentation as pres

SITE_DESCRIPTION = (
    "Ziarul online local al Brașovului: știri din municipiu și din județ, locuri de muncă, "
    "licitații, decizii ale Primăriei și Consiliului Local, avarii și evenimente. "
    "Scris de Redacția AI KronPapir, cu verificarea faptelor și link la sursă."
)


class _MD(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "figure", "figcaption", "table", "tr"}
    SKIP = {"script", "style", "noscript", "iframe", "svg", "form", "button"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.lists = []      # pentru fiecare listă deschisă: [tip, contor]
        self.href = []
        self.skip = 0
        self.quote = 0
        self.cell = 0

    def _nl(self, n=2):
        text = "".join(self.out).rstrip(" ")
        self.out = [text + "\n" * max(0, n - (len(text) - len(text.rstrip("\n"))))] if text else []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in self.BLOCK:
            self._nl()
            if tag == "tr":
                self.out.append("|")
                self.cell = 0
        elif re.fullmatch(r"h[1-6]", tag):
            self._nl()
            self.out.append("#" * max(2, int(tag[1])) + " ")  # # e titlul articolului
        elif tag == "br":
            self.out.append("  \n")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("_")
        elif tag == "a":
            self.href.append(a.get("href") or "")
            self.out.append("[")
        elif tag in ("ul", "ol"):
            self._nl(1 if self.lists else 2)
            self.lists.append([tag, 0])
        elif tag == "li":
            self._nl(1)
            depth = "  " * (len(self.lists) - 1)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append(f"{depth}{self.lists[-1][1]}. ")
            else:
                self.out.append(f"{depth}- ")
        elif tag == "blockquote":
            self._nl()
            self.quote += 1
            self.out.append("> ")
        elif tag in ("td", "th"):
            self.out.append(" ")
        elif tag == "img" and a.get("src"):
            self.out.append(f"![{a.get('alt', '')}]({pres.absolute_url(a['src'])})")
        elif tag == "hr":
            self._nl()
            self.out.append("---")
            self._nl()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in self.BLOCK or re.fullmatch(r"h[1-6]", tag):
            self._nl()
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag in ("em", "i"):
            self.out.append("_")
        elif tag == "a":
            href = self.href.pop() if self.href else ""
            if href and not href.startswith(("javascript:", "#")):
                self.out.append(f"]({pres.absolute_url(href)})")
            else:
                self.out.append("]")
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._nl()
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1)
            self._nl()
        elif tag in ("td", "th"):
            self.out.append(" |")
            self.cell += 1

    def handle_data(self, data):
        if self.skip:
            return
        text = re.sub(r"\s+", " ", data)
        if not "".join(self.out[-1:]).strip() and (not self.out or self.out[-1].endswith(("\n", "- ", ". ", "> ", "# "))):
            text = text.lstrip()
        if self.quote:
            text = text.replace("\n", "\n> ")
        self.out.append(text)


def html_to_markdown(html: str) -> str:
    if not html:
        return ""
    if "<" not in html:  # text simplu: paragrafele sunt separate de rânduri goale
        return unescape(html).strip()
    p = _MD()
    p.feed(html)
    p.close()
    text = "".join(p.out)
    text = re.sub(r"\*\*\s*\*\*|__", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def markdown_url(article: dict) -> str:
    return pres.article_url(article) + ".md"


def article_markdown(article: dict, category_label: str = "") -> str:
    """Articolul complet ca Markdown, cu datele de identificare și sursa."""
    title = (article.get("title") or "").strip()
    lines = [f"# {title}", ""]
    meta = [f"- URL: {pres.article_url(article)}"]
    if article.get("date"):
        meta.append(f"- Publicat: {pres.ro_datetime(article['date'])}")
    if article.get("updated") and str(article["updated"])[:16] != str(article.get("date", ""))[:16]:
        meta.append(f"- Actualizat: {pres.ro_datetime(article['updated'])}")
    if category_label or article.get("category"):
        meta.append(f"- Categoria: {category_label or article.get('category')}")
    by = pres.byline(article)
    sig = by["text"]
    if by.get("source_name"):
        sig += f" [{by['source_name']}]({by['source_url']})" if by.get("source_url") else f" {by['source_name']}"
    meta.append(f"- Semnătura: {sig}")
    lines += meta + [""]
    summary = pres._plain(article.get("excerpt") or article.get("meta_description") or "").rstrip(". ")
    body = html_to_markdown(pres.clean_content(article.get("content") or article.get("text") or ""))
    if summary and not pres._plain(body).startswith(summary[:60]):  # rezumatul care repetă începutul textului se omite
        lines += [f"> {summary}", ""]
    if body:
        lines += [body, ""]
    source_url = article.get("source_url") or (article.get("url") if pres.is_external_url(article.get("url", "")) else "")
    if source_url:
        lines += ["## Sursa", "", f"[{article.get('source') or source_url}]({source_url})", ""]
    lines += ["---", "", f"KronPapir, ziarul online al Brașovului: {pres.SITE_URL}/ · "
              f"Politica editorială: {pres.SITE_URL}/politica-editoriala", ""]
    return "\n".join(lines)


SECTIONS = [
    ("Știri locale", "/local", "știrile din municipiul și județul Brașov"),
    ("Știri naționale", "/national", "rezumate scurte ale știrilor naționale, cu link la sursă"),
    ("Editoriale", "/editoriale", "comentariile zilnice ale redacției"),
    ("Locuri de muncă Brașov", "/locuri-de-munca-brasov", "locurile de muncă vacante de la AJOFM Brașov"),
    ("Afaceri Brașov", "/afaceri-brasov", "statistici ONRC despre firmele din județ, rapoarte lunare"),
    ("Primăria Brașov", "/afaceri-brasov/primaria-brasov",
     "proiecte de hotărâre în dezbatere, hotărâri ale Consiliului Local, licitații, explicate pe înțeles"),
    ("Licitații în județul Brașov", "/afaceri-brasov/licitatii",
     "anunțurile de achiziții și vânzări ale primăriilor din județ și bunurile ANAF"),
]


def llms_txt(articles: list, limit: int = 40) -> str:
    """Conținutul /llms.txt: doar articolele care se indexează, cele mai noi primele."""
    out = ["# KronPapir", "", f"> {SITE_DESCRIPTION}", "",
           "Toate textele sunt în limba română. Fiecare articol are și o versiune Markdown: "
           "adaugă `.md` la adresa lui sau trimite cererea cu antetul `Accept: text/markdown`.", "",
           "## Secțiuni", ""]
    out += [f"- [{name}]({pres.SITE_URL}{path}): {desc}" for name, path, desc in SECTIONS]
    out += ["", "## Ultimele articole", ""]
    n = 0
    for art in articles:
        if n >= limit:
            break
        if pres.should_noindex(art) or not art.get("title"):
            continue
        desc = pres._plain(art.get("excerpt") or art.get("meta_description") or "", 160)
        out.append(f"- [{art['title'].strip()}]({markdown_url(art)})" + (f": {desc}" if desc else ""))
        n += 1
    out += ["", "## Despre", "",
            f"- [Politica editorială]({pres.SITE_URL}/politica-editoriala): cum folosim AI-ul, "
            "verificarea faptelor, corecturile",
            f"- [Despre KronPapir]({pres.SITE_URL}/despre)",
            f"- [Surse]({pres.SITE_URL}/surse)",
            f"- [Flux RSS]({pres.SITE_URL}/feed)",
            f"- [Sitemap]({pres.SITE_URL}/sitemap.xml)", ""]
    return "\n".join(out)
