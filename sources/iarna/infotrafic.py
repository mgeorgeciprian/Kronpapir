"""Centrul INFOTRAFIC al Poliției Române (politiaromana.ro/ro/info-trafic): drumuri închise sau îngreunate.

Lista publică are, pentru fiecare anunț: ziua și ora, categoria („Alertă trafic”, „Știre”,
„Alertă meteo”), starea („Activ”/„Inactiv”, doar la alerte), titlul („JUDEȚUL BRAȘOV: CIRCULAȚIE
OPRITĂ PE DN 1…”) și primele rânduri. robots.txt permite /ro/info-trafic. Citim primele pagini ale
listei (nu și anunțurile întregi) și păstrăm doar ce privește județul Brașov:
- titlul numește județul Brașov („JUDEȚUL BRAȘOV:”, „JUDEȚELE BRAȘOV ȘI PRAHOVA:”), sau
- titlul nu numește niciun județ, iar titlul ori rezumatul pomenesc o localitate din județ.
Un anunț care numește alt județ în titlu nu intră, chiar dacă drumul duce spre Brașov
(„JUDEȚUL ARGEȘ: … DN 73 Pitești – Brașov”).
"""
import hashlib
import html
import re
from datetime import date, datetime

from editorial.geo_scope import BRASOV_PLACES, OTHER_REGIONS
from sources.iarna.anm import fold, ro

LIST_URL = "https://politiaromana.ro/ro/info-trafic"
PAGE_URL = "https://politiaromana.ro/ro/info-trafic&page={n}"
SOURCE = "Poliția Română, Centrul INFOTRAFIC"

MONTHS = {"ian": 1, "feb": 2, "mar": 3, "apr": 4, "mai": 5, "iun": 6, "iul": 7, "aug": 8,
          "sep": 9, "oct": 10, "noi": 11, "nov": 11, "dec": 12}

_PLACES_RE = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(sorted({re.escape(fold(p)) for p in BRASOV_PLACES}, key=len, reverse=True))
    + r")(?:ul|ului)?(?![a-z0-9])")
_COUNTY_PREFIX = re.compile(r"^\s*jude(?:tul|tele)\s+([^:]+):")
_ROAD_RE = re.compile(r"\b(DN|DJ|DC|A)\s?(\d{1,3}[A-Z]?)\b")


def _text(markup):
    return re.sub(r"\s+", " ", ro(html.unescape(re.sub(r"<[^>]+>", " ", markup or "")))).strip()


def concerns_brasov(title, summary=""):
    m = _COUNTY_PREFIX.match(fold(title))
    if m:
        return "brasov" in m.group(1)
    return bool(_PLACES_RE.search(fold(f"{title} {summary}")))


def road_label(kind, num):
    """DN 1, DN 73A, DJ 112; autostrăzile fără spațiu: A1, A3."""
    kind, num = kind.upper(), num.upper()
    return f"A{num}" if kind == "A" else f"{kind} {num}"


def roads_in(text):
    """[„DN 1”, „DN 73A”, „A 3”] în ordinea apariției."""
    out = []
    for kind, num in _ROAD_RE.findall(text or ""):
        label = road_label(kind, num)
        if label not in out:
            out.append(label)
    return out


def _date(day, mon, hhmm, today):
    try:
        month = MONTHS[fold(mon)[:3]]
        d = date(today.year, month, int(day))
    except (KeyError, ValueError):
        return None
    if d > today:  # „30 dec” citit pe 2 ianuarie
        d = d.replace(year=d.year - 1)
    hh = hhmm if re.fullmatch(r"\d{1,2}:\d{2}", hhmm or "") else "00:00"
    return f"{d.isoformat()}T{int(hh.split(':')[0]):02d}:{hh.split(':')[1]}"


def title_case(title):
    """„JUDEȚUL BRAȘOV: CIRCULAȚIE OPRITĂ PE DN 1” → „Județul Brașov: circulație oprită pe DN 1”."""
    t = title.lower()
    t = re.sub(r"\b(dn|dj|dc|a)\s?(\d{1,3}[a-z]?)\b", lambda m: road_label(m.group(1), m.group(2)), t)
    for place in BRASOV_PLACES + OTHER_REGIONS + ["Covasna", "Județul", "Județele", "Infotrafic"]:
        t = re.sub(rf"(?<![\w]){re.escape(place.lower())}", place, t)
    t = t[:1].upper() + t[1:]
    return re.sub(r":\s+(\w)", lambda m: ": " + m.group(1), t)


def parse_list(raw, fetched_at, today, page_url=LIST_URL):
    """Toate anunțurile de pe o pagină a listei, cu `brasov` = True/False."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    items = []
    for block in re.split(r'<div class="boxInfotrafic">', text)[1:]:
        d = re.search(r"<b>\s*(\d{1,2})\s*</b>\s*<span class=\"cDate\">\s*([^<\s]+)", block)
        info = re.search(r'class="infoLocatie">(.*?)</span>', block, re.S)
        link = re.search(r'<a href="([^"]+)"[^>]*title="([^"]*)"', block)
        if not (d and link):
            continue
        info_text = _text(info.group(1)) if info else ""
        hour = re.search(r"Ora\s*(\d{1,2}:\d{2})", info_text)
        cat = re.search(r"Categorie\s*(.+?)(?:,\s*Status|$)", info_text)
        status = re.search(r"Status\s*(\w+)", info_text)
        summary_m = re.search(r"<p>(.*?)</p>", block, re.S)
        summary = _text(summary_m.group(1)) if summary_m else ""
        summary = re.sub(r"\s*\[\.\.\.\]\s*$", "…", summary)
        title_raw = _text(link.group(2))
        url = html.unescape(link.group(1))
        items.append({
            "id": hashlib.sha1(url.encode()).hexdigest()[:12],
            "title": title_case(title_raw),
            "title_raw": title_raw,
            "summary": summary or None,
            "roads": roads_in(f"{title_raw} {summary}"),
            "published": _date(d.group(1), d.group(2), hour.group(1) if hour else None, today),
            "category": cat.group(1).strip() if cat else None,
            "status": status.group(1).strip().lower() if status else None,
            "brasov": concerns_brasov(title_raw, summary),
            "source": SOURCE,
            "source_url": url,
            "list_url": page_url,
            "fetched_at": fetched_at,
        })
    return items


def fetch(client, fetched_at, today, pages=3):
    """Primele `pages` pagini ale listei (aprox. două-trei zile de anunțuri)."""
    out = []
    for n in range(1, pages + 1):
        url = LIST_URL if n == 1 else PAGE_URL.format(n=n)
        out += parse_list(client.get(url, accept="text/html"), fetched_at, today, url)
    seen, unique = set(), []
    for it in out:
        if it["id"] not in seen:
            seen.add(it["id"])
            unique.append(it)
    return unique
