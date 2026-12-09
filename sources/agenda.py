"""Agenda Brașov: evenimentele instituțiilor culturale din Brașov, de pe site-urile lor oficiale.

Surse (KronPapirBot, robots.txt respectat, o cerere la 2 secunde, cache pentru JSON):
- Teatrul „Arlechino”: API-ul public The Events Calendar (wp-json/tribe/events/v1/events);
- Muzeul „Casa Mureșenilor”: același tip de API (azi publică puține evenimente acolo);
- Opera Brașov: calendarul de pe /spectacole/calendar-evenimente/ (lista JSON din pagină);
- Teatrul „Sică Alexandrescu”: pagina /program;
- Centrul Cultural Reduta: pagina /categorie/evenimente;
- Muzeul de Artă Brașov: „Evenimente curente” și „Expoziții temporare – În prezent”;
- Primăria Brașov: calendarul evenimentelor pe domeniul public (evenimente.brasovcity.ro).

Luăm doar fapte: titlul, data și ora, locul, instituția, linkul spre pagina evenimentului și
linkul de bilete. Fără descrieri (cel mult o linie factuală: autorul, dirijorul) și fără imagini
(CLAUDE.md, regula 5). Ce nu scrie în sursă rămâne null.

Rezultatul: data/agenda/events.json (evenimentele care nu s-au încheiat). Cele încheiate, și cele
viitoare care au dispărut de pe site-ul sursei două rulări la rând, se mută în
data/agenda/arhiva.json. Rulează zilnic.

Rulare: python -m sources.agenda [--only opera,sica,...] [--dry-run] [--data-dir data]
"""
import argparse
import calendar
import hashlib
import html
import json
import logging
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sources.http import USER_AGENT, FetchError, PoliteClient

log = logging.getLogger("sources.agenda")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
LOOKAHEAD_DAYS = 60       # cât de departe cerem evenimente din API-uri
MISSING_RUNS = 2          # un eveniment viitor dispărut din sursă de atâtea ori la rând se arhivează
ARCHIVE_KEEP_DAYS = 400   # arhiva nu crește la nesfârșit
NOTE_MAX = 140

MONTHS = {
    "ianuarie": 1, "februarie": 2, "martie": 3, "aprilie": 4, "mai": 5, "iunie": 6, "iulie": 7,
    "august": 8, "septembrie": 9, "octombrie": 10, "noiembrie": 11, "decembrie": 12,
}
MONTH_ABBR = {"ian": 1, "feb": 2, "mar": 3, "apr": 4, "mai": 5, "iun": 6, "iul": 7, "aug": 8,
              "sep": 9, "sept": 9, "oct": 10, "noi": 11, "nov": 11, "dec": 12}
WEEKDAYS = {"luni": 0, "marti": 1, "miercuri": 2, "joi": 3, "vineri": 4, "sambata": 5, "duminica": 6}

# Instituțiile: numele afișat, site-ul (organizer în JSON-LD) și pagina de unde luăm lista.
SOURCES = {
    "arlechino": {"institution": "Teatrul pentru Copii „Arlechino”", "site": "https://teatrularlechino.ro/",
                  "list": "https://teatrularlechino.ro/program/",
                  "api": "https://teatrularlechino.ro/wp-json/tribe/events/v1/events",
                  "venue": "Teatrul „Arlechino”", "categories": ["teatru", "copii"]},
    "muresenilor": {"institution": "Muzeul „Casa Mureșenilor”", "site": "https://muzeulmuresenilor.ro/",
                    "list": "https://muzeulmuresenilor.ro/evenimente/",
                    "api": "https://muzeulmuresenilor.ro/wp-json/tribe/events/v1/events",
                    "venue": "Muzeul „Casa Mureșenilor”, Piața Sfatului", "categories": []},
    "opera": {"institution": "Opera Brașov", "site": "https://www.opera-brasov.ro/",
              "list": "https://www.opera-brasov.ro/spectacole/calendar-evenimente/"},
    "sica": {"institution": "Teatrul „Sică Alexandrescu”", "site": "https://teatrulsicaalexandrescu.ro/",
             "list": "https://teatrulsicaalexandrescu.ro/program"},
    "reduta": {"institution": "Centrul Cultural Reduta", "site": "https://www.centrulculturalreduta.ro/",
               "list": "https://www.centrulculturalreduta.ro/categorie/evenimente"},
    "muzeul_arta": {"institution": "Muzeul de Artă Brașov", "site": "https://www.muzeulartabv.ro/",
                    "list": "https://www.muzeulartabv.ro/ro/activitati-muzeu/evenimente/evenimente-curente/",
                    "exhibitions": "https://www.muzeulartabv.ro/ro/activitati-muzeu/expozitii-temporare/%C3%AEn-prezent/"},
    "primaria": {"institution": "Primăria Municipiului Brașov", "site": "https://www.brasovcity.ro/",
                 "list": "https://evenimente.brasovcity.ro/calendar-evenimente/"},
}
# La duplicate (același titlu, aceeași oră) păstrăm varianta instituției, nu pe cea din calendarul primăriei.
PRIORITY = ["opera", "sica", "arlechino", "reduta", "muzeul_arta", "muresenilor", "primaria"]

# Calendarul primăriei scrie locurile fără diacritice; doar numele pe care le știm sigur.
VENUE_FIX = {
    "piata sfatului": "Piața Sfatului", "piata unirii": "Piața Unirii", "piata teatrului": "Piața Teatrului",
    "piata enescu": "Piața Enescu", "piata sf ioan": "Piața Sf. Ioan", "piata brassai": "Piața Brassai",
    "piata consiliul europei": "Piața Consiliul Europei", "piata apollonia hirscher": "Piața Apollonia Hirscher",
    "teatrul sica alexandrescu": "Teatrul „Sică Alexandrescu”", "teatrul arlechino": "Teatrul „Arlechino”",
    "cetatea brasovului": "Cetatea Brașovului", "parcul nicolae titulescu": "Parcul Nicolae Titulescu",
    "b dul eroilor": "Bulevardul Eroilor", "valea cetatii": "Valea Cetății", "bastionul postavarilor": "Bastionul Postăvarilor",
    "strada dupa ziduri": "Strada După Ziduri", "sala sporturilor": "Sala Sporturilor",
}


# ---------- utilitare ----------

def fold(text):
    """Minuscule, fără diacritice, spații simple: pentru comparații."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def clean(text):
    """HTML → text simplu, o singură linie."""
    text = re.sub(r"<br\s*/?>", " ", str(text or ""), flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip("  ")


def short_note(*parts):
    note = " · ".join(p for p in (clean(x) for x in parts) if p)
    if len(note) > NOTE_MAX:
        note = note[:NOTE_MAX - 1].rsplit(" ", 1)[0] + "…"
    return note or None


def fix_venue(name):
    name = clean(name)
    return VENUE_FIX.get(fold(name), name) or None


def event_id(source, title, start):
    raw = f"{source}|{fold(title)}|{start}"
    return f"{source}-{hashlib.sha1(raw.encode()).hexdigest()[:12]}"


def iso_dt(d, hh=None, mm=None):
    """'2026-12-12' sau '2026-12-12T18:30' (ora locală a Brașovului)."""
    if hh is None:
        return d.isoformat()
    return f"{d.isoformat()}T{int(hh):02d}:{int(mm or 0):02d}"


def make_event(source, title, start, end=None, venue=None, url=None, ticket_url=None, note=None,
               categories=None, date_text=None, dates_approx=False):
    """Un eveniment cu exact câmpurile pe care le avem; restul rămân null."""
    cfg = SOURCES[source]
    title = clean(title).strip(" –—-")
    cancelled = bool(re.search(r"\bANULAT\b", title))
    if cancelled:
        title = re.sub(r"\s*[–—-]*\s*ANULAT\s*$", "", title).strip(" –—-")
    if end == start:
        end = None
    cats = list(dict.fromkeys((categories or []) + list(cfg.get("categories") or [])
                              + classify(title, source, note)))
    return {
        "id": event_id(source, title, start),
        "source": source,
        "institution": cfg["institution"],
        "title": title,
        "start": start,
        "end": end,
        "venue": venue or cfg.get("venue"),
        "url": url,
        "ticket_url": ticket_url if ticket_url and ticket_url != url else None,
        "note": note,
        "categories": cats or ["altele"],
        "cancelled": cancelled,
        "date_text": date_text,
        "dates_approx": dates_approx,
        "source_url": cfg["list"],
    }


CATEGORY_WORDS = [
    ("expozitii", r"\bexpozit|\bvernisaj|\bfinisaj|\bsalonul\b"),
    ("concerte", r"\bconcert|\brecital|\bcolind|\borchestr|\bsimfonic|\bjazz\b|\bfolk\b|\bcandlelight\b|\bgala\b"
                 r"|\bcvintet|\bcvartet|\bcoral|\bfilarmonic"),
    ("teatru", r"\bteatru|\bspectacol de teatru|\bstand ?up|\bcomedie|\bpiesa\b|\bpapusi\b"),
    ("copii", r"\bcopii\b|\bcopil|\bpapusi\b|\bfamilie\b|\bpentru cei mici\b|\bmos craciun\b"),
    ("targuri-si-festivaluri", r"\btarg|\bfestival|\bzilele\b|\bcarnaval|\bparada\b"),
    ("ateliere-si-conferinte", r"\batelier|\bconferint|\blansare de carte|\bcurs\b|\bprelegere|\bdezbatere"),
]


def classify(title, source=None, note=None):
    text = fold(f"{title} {note or ''}")
    return [cat for cat, rx in CATEGORY_WORDS if re.search(rx, text)]


def month_last_day(y, m):
    return calendar.monthrange(y, m)[1]


# ---------- parsere (fără rețea; primesc textul sursei) ----------

def parse_tribe(source, data):
    """JSON-ul The Events Calendar (wp-json/tribe/events/v1/events)."""
    out = []
    for e in data.get("events") or []:
        try:
            s = datetime.strptime(e["start_date"], "%Y-%m-%d %H:%M:%S")
            en = datetime.strptime(e["end_date"], "%Y-%m-%d %H:%M:%S") if e.get("end_date") else None
        except (KeyError, ValueError):
            continue
        all_day = bool(e.get("all_day"))
        start = s.date().isoformat() if all_day else iso_dt(s.date(), s.hour, s.minute)
        end = None
        if en and (en.date() != s.date() or (not all_day and en > s)):
            end = en.date().isoformat() if all_day else iso_dt(en.date(), en.hour, en.minute)
        venue = e.get("venue")
        venue = fix_venue(venue.get("venue")) if isinstance(venue, dict) and venue.get("venue") else None
        cats = [fold(c.get("name")) for c in e.get("categories") or [] if isinstance(c, dict)]
        extra = []
        if any("copii" in c for c in cats):
            extra.append("copii")
        if any("expozit" in c for c in cats):
            extra.append("expozitii")
        out.append(make_event(source, e.get("title"), start, end, venue=venue,
                              url=e.get("url"), ticket_url=html.unescape(e.get("website") or "") or None,
                              categories=extra))
    return out


OPERA_TYPES = {"opera": ["opera-si-balet"], "opereta": ["opera-si-balet"], "balet": ["opera-si-balet"],
               "musical": ["opera-si-balet"], "concert": ["concerte"], "recitaluri": ["concerte"],
               "copii": ["copii"], "spectacole-pentru-copii": ["copii"]}


def parse_opera(page, today):
    """Lista `const events = [...]` din calendarul Operei Brașov."""
    m = re.search(r"const\s+events\s*=\s*(\[)", page)
    if not m:
        raise FetchError("Opera: nu găsesc lista de evenimente în pagină")
    events, _ = json.JSONDecoder().raw_decode(page[m.start(1):])
    out = []
    for e in events:
        ymd = e.get("dateYmd") or ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", ymd) or ymd < today.isoformat():
            continue
        tm = re.fullmatch(r"(\d{1,2}):(\d{2})", e.get("time") or "")
        start = iso_dt(date.fromisoformat(ymd), *tm.groups()) if tm else ymd
        ticket = e.get("ticket") or None
        if ticket and not ticket.startswith("http"):
            ticket = urllib.parse.urljoin(SOURCES["opera"]["site"], ticket)
        venue = clean(e.get("location"))
        title = clean(e.get("title"))
        info = clean(e.get("displayInfo"))
        if info and fold(info) in fold(title):  # „Recital” + „de flaut” = titlul, nu o informație nouă
            info = None
        out.append(make_event(
            "opera", title, start,
            venue=f"Opera Brașov, {venue}" if venue and "oper" in fold(venue) else (venue or "Opera Brașov"),
            url=e.get("permalink") or None, ticket_url=ticket,
            note=short_note(info, (e.get("artisticInfo") or "").replace(" · ", ", ")),
            categories=OPERA_TYPES.get(e.get("type") or "", [])))
    return out


def _year_for(day, month, weekday, today):
    """Anul unei date scrise fără an („Joi 10 DEC”): cel care se potrivește cu ziua săptămânii."""
    for y in (today.year, today.year + 1, today.year - 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if weekday is None or d.weekday() == weekday:
            if weekday is None and d < today - timedelta(days=60):
                continue
            return d
    return None


def parse_sica(page, today):
    """Programul Teatrului „Sică Alexandrescu” (cardurile event__item--program)."""
    out = []
    for block in page.split('class="event__item event__item--program')[1:]:
        title = re.search(r"<h5[^>]*>(.*?)</h5>", block, re.S)
        spans = [clean(s) for s in re.findall(r'<span class="_(?:thin|bold)[^"]*">([^<]*)</span>', block)]
        if not title or len(spans) < 2:
            continue
        wd = WEEKDAYS.get(fold(spans[0]))
        dm = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)", spans[1])
        abbr = fold(dm.group(2)) if dm else ""
        mon = MONTH_ABBR.get(abbr[:4]) or MONTH_ABBR.get(abbr[:3])
        if not mon:
            continue
        d = _year_for(int(dm.group(1)), mon, wd, today)
        if not d or d < today:
            continue
        tm = re.fullmatch(r"(\d{1,2})[:.](\d{2})", spans[2]) if len(spans) > 2 else None
        venue = re.search(r'class="_thin sala_in">([^<]*)<', block)
        author = re.search(r"</h5>\s*<h4>(.*?)</h4>", block, re.S)
        link = re.search(r'href="(https?://teatrulsicaalexandrescu\.ro/spectacol/[^"]+)"', block)
        ticket = re.search(r'class="date buyti">\s*<a href="([^"]+)"', block)
        hall = clean(venue.group(1)) if venue else None
        out.append(make_event(
            "sica", title.group(1), iso_dt(d, *tm.groups()) if tm else d.isoformat(),
            venue=f"Teatrul „Sică Alexandrescu”, {hall}" if hall else "Teatrul „Sică Alexandrescu”",
            url=link.group(1) if link else None, ticket_url=ticket.group(1) if ticket else None,
            note=short_note(author.group(1)) if author else None, categories=["teatru"]))
    return out


_MONTH_RX = "(" + "|".join(MONTHS) + ")"
_RANGE_RX = re.compile(rf"(\d{{1,2}})(?:\s+{_MONTH_RX})?(?:\s+(\d{{4}}))?\s*[-–]\s*(\d{{1,2}})\s+{_MONTH_RX}\s+(\d{{4}})")
_MONTH_RANGE_RX = re.compile(rf"^{_MONTH_RX}\s+(\d{{4}})\s*[-–]\s*{_MONTH_RX}\s+(\d{{4}})$")
_DAY_RX = re.compile(rf"(\d{{1,2}})\s+{_MONTH_RX}\s+(\d{{4}})")
_TIME_RX = re.compile(r"\b(\d{1,2})[.:,](\d{2})\b")


def parse_ro_dates(text):
    """Textul unei date în română → listă de (start, end, approx).

    „28 decembrie 2026, ora 19.00” → o reprezentație; „orele 10.00 și 12.00” → două;
    „14 decembrie 2026, orele 18.00 și 20.00 / 15 decembrie 2026, …” → câte una pe fiecare;
    „orele 13.00 - 16.00” → start și sfârșit; „1 - 8 decembrie 2026” și
    „9 decembrie 2026 - 9 ianuarie 2027” → interval de zile (expoziții, târguri);
    „decembrie 2026 - februarie 2027” → interval aproximativ (doar lunile).
    Ce nu se poate citi sigur întoarce listă goală.
    """
    raw = clean(text)
    low = raw.lower()
    m = _MONTH_RANGE_RX.match(low)
    if m:
        y1, m1, y2, m2 = int(m.group(2)), MONTHS[m.group(1)], int(m.group(4)), MONTHS[m.group(3)]
        return [(date(y1, m1, 1).isoformat(), date(y2, m2, month_last_day(y2, m2)).isoformat(), True)]
    out = []
    for seg in re.split(r"\s+/\s+", low):
        r = _RANGE_RX.search(seg)
        if r:
            d1, mon1, y1, d2, mon2, y2 = r.groups()
            y2, mon2 = int(y2), MONTHS[mon2]
            mon1 = MONTHS[mon1] if mon1 else mon2
            y1 = int(y1) if y1 else (y2 if mon1 <= mon2 else y2 - 1)
            try:
                a, b = date(y1, mon1, int(d1)), date(y2, mon2, int(d2))
            except ValueError:
                continue
            if b >= a:
                out.append((a.isoformat(), b.isoformat(), False))
            continue
        d = _DAY_RX.search(seg)
        if not d:
            continue
        try:
            day = date(int(d.group(3)), MONTHS[d.group(2)], int(d.group(1)))
        except ValueError:
            continue
        rest = seg[d.end():]
        times = _TIME_RX.findall(rest)
        times = [(h, mi) for h, mi in times if int(h) < 24 and int(mi) < 60]
        if len(times) == 2 and re.search(r"\d[.:,]\d{2}\s*[-–]\s*\d{1,2}[.:,]\d{2}", rest):
            out.append((iso_dt(day, *times[0]), iso_dt(day, *times[1]), False))
        elif times:
            out.extend((iso_dt(day, h, mi), None, False) for h, mi in times)
        else:
            out.append((day.isoformat(), None, False))
    return out


def parse_reduta(page, today):
    """Cardurile de pe centrulculturalreduta.ro/categorie/evenimente."""
    out = []
    for block in page.split('<div class="event-content-box">')[1:]:
        title = re.search(r'<div class="event-item-title">.*?<a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        when = re.search(r'<div class="event-date">\s*<span>(.*?)</span>', block, re.S)
        if not title or not when:
            continue
        desc = re.search(r'<div class="event-desc">\s*<span>(.*?)</span>', block, re.S)
        lines = [clean(x) for x in re.split(r"<br\s*/?>", desc.group(1))] if desc else []
        lines = [x for x in lines if x]
        venue = None
        # Primul rând e de obicei locul; dacă are date sau ore, e o mențiune (vernisaj, înscrieri).
        if lines and not re.search(r"\b" + _MONTH_RX + r"\b|\d[.:]\d{2}", lines[0].lower()):
            venue = fix_venue(lines.pop(0))
        ticket = re.search(r'<div class="event-btn useful-links">\s*<a href="([^"]+)"', block)
        date_text = clean(when.group(1))
        for start, end, approx in parse_ro_dates(date_text):
            if (end or start)[:10] < today.isoformat():
                continue
            out.append(make_event(
                "reduta", title.group(2), start, end, venue=venue or "Centrul Cultural Reduta",
                url=title.group(1), ticket_url=ticket.group(1) if ticket else None, note=short_note(*lines),
                date_text=date_text if end and end[:10] != start[:10] else None, dates_approx=approx))
    return out


def parse_muzeul_arta(page, today, exhibitions=False):
    """Casetele de pe muzeulartabv.ro (evenimente curente sau expoziții „În prezent”)."""
    out = []
    base = SOURCES["muzeul_arta"]["site"]
    for block in page.split('<div class="col-sm-6 caseta">')[1:]:
        title = re.search(r'<a href="([^"]+)"><h4[^>]*>(.*?)</h4></a>', block, re.S)
        when = re.search(r'<p class="text-warning"[^>]*>(.*?)</p>', block, re.S)
        if not title or not when:
            continue
        date_text = clean(when.group(1))
        for start, end, approx in parse_ro_dates(date_text):
            if (end or start)[:10] < today.isoformat():
                continue
            out.append(make_event(
                "muzeul_arta", title.group(2), start, end, venue="Muzeul de Artă Brașov",
                url=urllib.parse.urljoin(base, html.unescape(title.group(1))),
                categories=["expozitii"] if exhibitions else [],
                date_text=date_text if end else None, dates_approx=approx))
    return out


_ROW_RX = re.compile(
    r"<div class='row px-3 py-2 text-2'[^>]*>\s*<div[^>]*>([^<]*)</div>\s*<div[^>]*>([^<]*)</div>\s*"
    r"<div[^>]*>([^<]*)</div>\s*<div[^>]*>([^<]*)</div>")


def _primaria_dt(text):
    m = re.match(r"\s*(\d{2})\.(\d{2})\.(\d{4})\s*-\s*(?:(\d{1,2})[,.:](\d{2}))?", text or "")
    if not m:
        return None
    try:
        d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None
    return iso_dt(d, m.group(4), m.group(5)) if m.group(4) else d.isoformat()


def parse_primaria(page, today):
    """Calendarul evenimentelor pe domeniul public (o lună; fiecare zi repetă evenimentele lungi)."""
    out, seen = [], set()
    for start_t, venue, title, end_t in _ROW_RX.findall(page):
        start, end = _primaria_dt(start_t), _primaria_dt(end_t)
        title = clean(title)
        if not start or not title or (end or start)[:10] < today.isoformat():
            continue
        key = (start, fold(venue), fold(title))
        if key in seen:
            continue
        seen.add(key)
        out.append(make_event("primaria", title, start, end, venue=fix_venue(venue),
                              url=None))
    return out


# ---------- rețea ----------

class AgendaClient(PoliteClient):
    """PoliteClient + un POST de formular (calendarul primăriei alege luna printr-un formular)."""

    def post_form(self, url, fields, max_bytes=5_000_000):
        if not self.allowed(url):
            raise FetchError(f"robots.txt nu permite {url}")
        body = urllib.parse.urlencode(fields).encode()
        last_err = None
        for attempt in range(1, self.retries + 1):
            self._wait_turn()
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"})
            try:
                self.requests_made += 1
                status, raw = self._send(req)
                if status != 200:
                    raise FetchError(f"HTTP {status} pentru {url}")
                return raw[:max_bytes]
            except (urllib.error.URLError, TimeoutError, FetchError, OSError) as e:
                last_err = e
                if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code != 429:
                    break
            if attempt < self.retries:
                self._sleep(self.backoff * attempt)
        raise FetchError(f"{url}: {last_err}")


def _text(client, url):
    return client.request_bytes(url, accept="text/html,application/xhtml+xml").decode("utf-8", "replace")


def fetch_tribe(client, source, today, max_pages=5):
    api = SOURCES[source]["api"]
    params = {"per_page": 50, "start_date": today.isoformat(),
              "end_date": (today + timedelta(days=LOOKAHEAD_DAYS)).isoformat()}
    url = f"{api}?{urllib.parse.urlencode(params)}"
    out = []
    for _ in range(max_pages):
        data = client.request_json(url)
        out += parse_tribe(source, data)
        url = data.get("next_rest_url")
        if not url:
            break
    return out


def fetch_source(client, source, today):
    cfg = SOURCES[source]
    if source in ("arlechino", "muresenilor"):
        return fetch_tribe(client, source, today)
    if source == "opera":
        return parse_opera(_text(client, cfg["list"]), today)
    if source == "sica":
        return parse_sica(_text(client, cfg["list"]), today)
    if source == "reduta":
        return parse_reduta(_text(client, cfg["list"]), today)
    if source == "muzeul_arta":
        return (parse_muzeul_arta(_text(client, cfg["list"]), today)
                + parse_muzeul_arta(_text(client, cfg["exhibitions"]), today, exhibitions=True))
    if source == "primaria":
        events = parse_primaria(_text(client, cfg["list"]), today)
        nxt = today + timedelta(days=16)
        if nxt.month != today.month:  # agenda se uită 14 zile înainte: luăm și luna următoare
            raw = client.post_form(cfg["list"], {"why": nxt.year, "whm": f"{nxt.month:02d}", "whl": 0})
            events += parse_primaria(raw.decode("utf-8", "replace"), today)
        return events
    raise ValueError(source)


# ---------- depozitul ----------

def store_path(data_dir=None):
    return Path(data_dir or BASE_DIR / "data") / "agenda" / "events.json"


def archive_path(data_dir=None):
    return store_path(data_dir).with_name("arhiva.json")


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def is_over(ev, now):
    """S-a încheiat? Evenimentele cu oră: la 3 ore după început (sau la sfârșit); cele pe zile: după ultima zi."""
    end = ev.get("end") or ev["start"]
    if "T" in end:
        limit = datetime.fromisoformat(end).replace(tzinfo=TZ)
        if not ev.get("end"):
            limit += timedelta(hours=3)
        return now >= limit
    return end < now.date().isoformat()


def dedupe(events):
    """Același titlu la aceeași oră (sau în aceeași zi, fără oră) = același eveniment; câștigă instituția."""
    rank = {s: i for i, s in enumerate(PRIORITY)}
    best = {}
    for ev in sorted(events, key=lambda e: rank.get(e["source"], 99)):
        key = (fold(ev["title"]), ev["start"])
        if key not in best:
            best[key] = ev
    return list(best.values())


def merge(store, fresh, source, now, archive):
    """Pune în depozit evenimentele găsite acum la `source`; mută în arhivă ce s-a încheiat sau a dispărut.

    Se apelează doar dacă sursa a răspuns. Un eveniment viitor care lipsește din sursă de
    MISSING_RUNS ori la rând (anulat sau mutat) iese din agendă și intră în arhivă.
    Întoarce câte evenimente noi au apărut.
    """
    today = now.date().isoformat()
    events = store.setdefault("events", {})
    archived = archive.setdefault("events", {})
    seen = set()
    new = 0
    for ev in fresh:
        seen.add(ev["id"])
        old = events.get(ev["id"])
        if old:
            keep = {k: old[k] for k in ("first_seen",) if k in old}
            events[ev["id"]] = dict(ev, **keep, last_seen=today, missing_runs=0)
        elif not is_over(ev, now):
            back = archived.pop(ev["id"], None)  # revenit pe site după ce dispăruse
            events[ev["id"]] = dict(ev, first_seen=(back or {}).get("first_seen", today),
                                    last_seen=today, missing_runs=0)
            new += 0 if back else 1
    for key in list(events):
        ev = events[key]
        if ev.get("source") != source or key in seen:
            continue
        ev["missing_runs"] = ev.get("missing_runs", 0) + 1
        if ev["missing_runs"] >= MISSING_RUNS and not is_over(ev, now):
            archived[key] = dict(events.pop(key), archived_at=today, archive_reason="scos de pe site-ul sursei")
    return new


def sweep(store, archive, now):
    """Mută în arhivă tot ce s-a încheiat; taie arhiva veche."""
    today = now.date().isoformat()
    events = store.setdefault("events", {})
    archived = archive.setdefault("events", {})
    for key in list(events):
        if is_over(events[key], now):
            archived[key] = dict(events.pop(key), archived_at=today, archive_reason="încheiat")
    cutoff = (now.date() - timedelta(days=ARCHIVE_KEEP_DAYS)).isoformat()
    for key in [k for k, v in archived.items() if (v.get("archived_at") or "") < cutoff]:
        del archived[key]


def cross_source_duplicates(store):
    """Scoate dublurile între surse (ex. Târgul din calendarul primăriei și de pe site-ul instituției)."""
    events = store.get("events", {})
    keep = {e["id"] for e in dedupe(list(events.values()))}
    for key in [k for k in events if k not in keep]:
        del events[key]


def run(data_dir=None, only=None, dry_run=False, now=None, client=None):
    now = now or datetime.now(TZ)
    today = now.date()
    data_root = Path(data_dir or BASE_DIR / "data")
    client = client or AgendaClient(cache_dir=data_root / "cache" / "http", cache_ttl=3 * 3600)
    path, apath = store_path(data_root), archive_path(data_root)
    store = load_json(path, {"events": {}})
    archive = load_json(apath, {"events": {}})
    report = {}
    for source in SOURCES:
        if only and source not in only:
            continue
        try:
            fresh = dedupe(fetch_source(client, source, today))
        except Exception as e:  # o sursă căzută nu le oprește pe celelalte
            log.error("%s a eșuat: %s", source, e)
            report[source] = {"ok": False, "error": str(e)[:300], "at": now.isoformat(timespec="seconds")}
            continue
        new = 0 if dry_run else merge(store, fresh, source, now, archive)
        report[source] = {"ok": True, "found": len(fresh), "new": new, "at": now.isoformat(timespec="seconds")}
        log.info("%s: %d evenimente, %d noi", source, len(fresh), new)
    if not dry_run:
        sweep(store, archive, now)
        cross_source_duplicates(store)
        store["updated"] = now.isoformat(timespec="seconds")
        store["sources"] = dict(store.get("sources") or {}, **report)
        write_json(path, store)
        archive["updated"] = store["updated"]
        write_json(apath, archive)
        log.info("în agendă: %d, în arhivă: %d", len(store["events"]), len(archive["events"]))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agenda Brașov: evenimentele instituțiilor culturale")
    parser.add_argument("--only", default="", help="surse separate prin virgulă: " + ",".join(SOURCES))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    only = tuple(s for s in args.only.split(",") if s) or None
    report = run(data_dir=args.data_dir, only=only, dry_run=args.dry_run)
    return 0 if any(r.get("ok") for r in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
