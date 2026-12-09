"""Compania Apa Brașov: avarii și lucrări la rețeaua de apă.

Două cereri pe rulare, amândouă publice și permise de robots.txt:
- pagina „Intervenții și opriri apă”, pentru secțiune (avarie sau lucrare programată), tipul
  incidentului și starea („În lucru”, „Rezolvat”);
- API-ul WordPress al site-ului (tipul „avarie”), pentru textul fiecărui anunț: localitatea,
  străzile, intervalul orar și motivul.
Termenii site-ului interzic reproducerea conținutului fără acord: nu copiem textul anunțurilor,
doar faptele (unde, când, de ce), cu link la anunțul oficial.
"""
import html
import re

from .common import dmy_hm, hm, html_text, norm_ws, ro_date

SOURCE = "apa_brasov"
SOURCE_NAME = "Compania Apa Brașov"
PAGE_URL = "https://www.apabrasov.ro/interventii-si-opriri-apa/"
API_URL = ("https://www.apabrasov.ro/wp-json/wp/v2/avarie?per_page=50&orderby=date&order=desc"
           "&_fields=id,date,modified,link,title,content")

ITEM_RE = re.compile(r'<div class="item_avarie">\s*<a href="([^"]+)">(.*?)</a>', re.S)
HEAD_RE = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)
STAMP_RE = re.compile(r"^\s*(?:luni|marți|marti|miercuri|joi|vineri|sâmbătă|sambata|duminică|duminica)?\s*,?\s*"
                      r"(\d{1,2}\s+\w+\s+\d{4})\s*,?\s*ora\s+(\d{1,2}\s*[:.]\s*\d{2})", re.I)
INTERVAL_RE = re.compile(r"(?:interval(?:ul)?(?:\s+orar)?(?:\s+estimat)?(?:\s+este)?|între\s+orele|intre\s+orele)"
                         r"\s*:?\s*(\d{1,2}\s*[:.]\s*\d{2})\s*(?:-|–|și|si|până la)\s*(\d{1,2}\s*[:.]\s*\d{2})", re.I)
PLACE_RE = re.compile(r"\b(?:în|in)\s+(?:localitatea|municipiul|orașul|orasul|comuna|cartierul)\s+"
                      r"([A-ZĂÂÎȘȚŞŢ][\wăâîșțşţĂÂÎȘȚŞŢ\-]+(?:\s+[A-ZĂÂÎȘȚŞŢ][\wăâîșțşţĂÂÎȘȚŞŢ\-]+)?)")
REASON_RE = re.compile(r"\bîntreruptă,?\s+pentru\s+(.+?)(?:\s+(?:în|in)\s+(?:localitatea|municipiul|orașul|comuna)\b|"
                       r"\s+pe\s+(?:următoarele|strada|str\.)|[.:]|$)", re.I)
RESUMED_RE = re.compile(r"furnizarea apei (?:a fost|este) reluat", re.I)


def _cell(block, cls):
    m = re.search(rf'<div class="{cls}[^"]*">(.*?)</div>', block, re.S)
    if not m:
        return None
    text = norm_ws(html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))))
    return re.sub(r"^(Prima Raportare|Tip Incident|Status)\s*", "", text) or None


def parse_listing(page):
    """{link: {kind, incident, status, reported}} din pagina „Intervenții și opriri apă”."""
    out = {}
    heads = list(HEAD_RE.finditer(page))
    for i, h in enumerate(heads):
        title = norm_ws(html.unescape(re.sub(r"<[^>]+>", " ", h.group(1)))).lower()
        if "avarii" in title:
            kind = "accidentala"
        elif "programat" in title:
            kind = "programata"
        else:
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(page)
        for m in ITEM_RE.finditer(page[h.end():end]):
            out[m.group(1)] = {"kind": kind, "incident": _cell(m.group(2), "problema_avarie"),
                               "status": _cell(m.group(2), "status_avarie"),
                               "reported": dmy_hm(_cell(m.group(2), "prima_raportare_avarie"))}
    return out


def _updates(content):
    """Actualizările unui anunț, cea mai veche prima: [(„2026-12-09T10:42”, text, html)]."""
    out = []
    for part in re.split(r"<hr\s*/?>", content or ""):
        text = html_text(part)
        if not text:
            continue
        first, _, rest = text.partition("\n")
        m = STAMP_RE.match(first)
        stamp = None
        if m and ro_date(m.group(1)) and hm(m.group(2)):
            stamp = f"{ro_date(m.group(1))}T{hm(m.group(2))}"
            text = rest
        out.append((stamp, text, part))
    return list(reversed(out))


def _streets(part_html, title):
    items = [norm_ws(html.unescape(re.sub(r"<[^>]+>", " ", li)))
             for li in re.findall(r"<li[^>]*>(.*?)</li>", part_html or "", re.S)]
    items = [i for i in items if i]
    if items:
        return items
    m = re.search(r"\bstr(?:ada|\.)\s*(.+)$", title or "", re.I)
    return [norm_ws(s) for s in m.group(1).split(",") if norm_ws(s)] if m else []


def _table(content):
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", content or "", re.S):
        cells = [norm_ws(html.unescape(re.sub(r"<[^>]+>", " ", c))) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        cells = [c for c in cells if c]
        if cells:
            rows.append(cells)
    return rows


def parse_post(post, info=None):
    """Un anunț din API -> element de avarie (fără câmpurile comune puse de merge)."""
    info = info or {}
    title = norm_ws(html.unescape((post.get("title") or {}).get("rendered") or ""))
    content = (post.get("content") or {}).get("rendered") or ""
    updates = _updates(content)
    full = "\n".join(t for _, t, _ in updates)
    item = {
        "id": f"apa-{post['id']}", "tip": "apa", "fel": info.get("kind"),
        "titlu_sursa": title, "localitate": None, "strazi": [], "lucrari": [],
        "start": None, "end": None, "motiv": info.get("incident"), "status": info.get("status"),
        "reported": info.get("reported") or (updates[0][0] if updates else None) or (post.get("date") or "")[:16] or None,
        "source": SOURCE, "source_name": SOURCE_NAME, "source_url": post.get("link") or PAGE_URL,
        "source_modified": (post.get("modified") or "")[:16] or None,
    }
    m = PLACE_RE.search(full)
    if m:
        item["localitate"] = m.group(1).strip()
    elif "-" in title and not re.match(r"^\s*(str|intervenții|interventii|lucrări|lucrari)", title, re.I):
        item["localitate"] = norm_ws(title.split("-", 1)[0]) or None

    rows = _table(content)
    if rows and all(len(r) >= 2 for r in rows):
        # Lista zilnică de intervenții: adresă | lucrare, pentru ziua din titlu.
        item["lucrari"] = [[r[0], r[1]] for r in rows]
        item["strazi"] = [r[0] for r in rows]
        item["fel"] = item["fel"] or "programata"
        item["interventii"] = True
        day = ro_date(title)
        if day:
            item["start"] = day
        return item

    # Intervalul anunțat: din cea mai nouă actualizare care îl dă, în ziua acelei actualizări.
    for stamp, text, _ in reversed(updates):
        m = INTERVAL_RE.search(text)
        if m and hm(m.group(1)) and hm(m.group(2)):
            day = ro_date(text) or (stamp or "")[:10] or None
            if day:
                item["start"] = f"{day}T{hm(m.group(1))}"
                item["end"] = f"{day}T{hm(m.group(2))}"
                if item["end"] < item["start"]:
                    item["end"] = None  # trece de miezul nopții: nu ghicim ziua
            break
    first_cut = next(((s, t, p) for s, t, p in updates if "întrerupt" in t.lower() or "oprit" in t.lower()),
                     updates[0] if updates else (None, "", ""))
    item["strazi"] = _streets(first_cut[2], title)
    if not item["motiv"]:
        m = REASON_RE.search(first_cut[1])
        item["motiv"] = norm_ws(m.group(1)) if m else None
    if any(RESUMED_RE.search(t) for _, t, _ in updates[1:]) and not item["status"]:
        item["status"] = "Rezolvat"
    return item


def fetch(client):
    """Toate anunțurile publicate acum pe apabrasov.ro."""
    page = client.request_bytes(PAGE_URL, accept="text/html").decode("utf-8", "replace")
    listing = parse_listing(page)
    posts = client.request_json(API_URL)
    if not isinstance(posts, list):
        raise ValueError("API-ul Apa Brașov nu a întors o listă")
    return [parse_post(p, listing.get(p.get("link"))) for p in posts]
