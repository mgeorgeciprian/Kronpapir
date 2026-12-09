"""Parsere pentru registrele de autorizații de construire publicate de primării.

Fiecare parser întoarce rânduri „brute”, cu textul din sursă:
{number, date (date|None), beneficiary, address, address_kind, object, value, url}
- address_kind = "lucrare" (adresa investiției) sau "solicitant" (adresa beneficiarului; Făgăraș);
- datele invalide din sursă („10/20.20.2026”) rămân None: nu ghicim.
Normalizarea și protecția datelor se fac în sources/autorizatii.py.
"""
import re
import subprocess
import tempfile
from datetime import date, timedelta
from urllib.parse import urljoin

from bs4 import BeautifulSoup

_NR_DATE = re.compile(r"^\s*(\d{1,4}[A-Za-z]?)\s*(?:/|-|din)\s*(\d{1,2})\s*[./]\s*(\d{1,2})\s*[./]\s*(\d{4,5})\s*$")


def _clean(text):
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def year_in(text):
    """Anul scris la finalul unui „nr/dată” chiar dacă data e greșită („10/20.20.2026” -> 2026)."""
    m = re.search(r"(20\d{2})\s*$", _clean(text)) or re.search(r"0(20\d{2})\s*$", _clean(text))
    return int(m.group(1)) if m else None


def safe_date(y, m, d):
    try:
        y, m, d = int(y), int(m), int(d)
        if not 2000 <= y <= 2100:
            return None
        return date(y, m, d)
    except (ValueError, TypeError):
        return None


def parse_nr_date(text):
    """„21/27.05.2026” -> („21”, date(2026, 5, 27)); „10/20.20.2026” -> („10”, None)."""
    t = _clean(text)
    m = _NR_DATE.match(t)
    if not m:
        n = re.match(r"^\s*(\d{1,4})", t)
        return (n.group(1) if n else None), None
    nr, d, mo, y = m.groups()
    if len(y) == 5 and y.startswith("0"):  # „03.03.02026”
        y = y[1:]
    return nr.lstrip("0") or "0", safe_date(y, mo, d)


def excel_date(value):
    """Celulă de dată din Excel: număr serial (46043) sau text „13.01.2026”."""
    v = _clean(str(value or ""))
    if re.fullmatch(r"\d{5}(\.\d+)?", v):
        n = int(float(v))
        if 36000 < n < 60000:
            return date(1899, 12, 30) + timedelta(days=n)
        return None
    m = re.search(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", v)
    return safe_date(m.group(3), m.group(2), m.group(1)) if m else None


# ---------- Făgăraș (listă HTML + pagină de detalii) ----------

def fagaras_list(html, base):
    """Rândurile din lista paginată: nr./data, solicitant, adresa (a solicitantului), link spre detalii."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.select("div.row"):
        cols = row.find_all("div", recursive=False)
        link = row.select_one("div.detalii a[href]")
        if len(cols) < 3 or not link:
            continue
        nr, d = parse_nr_date(cols[0].get_text(" ", strip=True))
        if not nr:
            continue
        out.append({"number": nr, "date": d, "year": year_in(cols[0].get_text(" ", strip=True)),
                    "beneficiary": _clean(cols[1].get_text(" ", strip=True)),
                    "address": _clean(cols[2].get_text(" ", strip=True)), "address_kind": "solicitant",
                    "object": None, "value": None, "url": urljoin(base, link["href"])})
    nxt = [urljoin(base, a["href"]) for a in soup.select("a[href]") if _clean(a.get_text()) in ("2", "3", "4", "5")
           and "/autorizatii/P" in a["href"]]
    return out, nxt


def fagaras_detail(html):
    """Câmpurile din pagina unei autorizații: obiectul construcției, valoarea, data din titlu."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {}
    for label in soup.select("div.autorizatii.col-3"):
        value = label.find_next_sibling("div")
        if value is not None:
            key = _clean(label.get_text(" ", strip=True)).rstrip(":").lower()
            val = _clean(value.get_text(" ", strip=True))
            fields[key] = None if val in ("", "-") else val
    title = _clean((soup.select_one(".titlu_pagina h3") or soup.new_tag("x")).get_text(" ", strip=True))
    m = re.search(r"nr\.?\s*(\S+)", title, re.I)
    nr, d = parse_nr_date(m.group(1)) if m else (None, None)
    return {"object": fields.get("obiectul construcţiei") or fields.get("obiectul construcției"),
            "value": parse_value(fields.get("valoarea autorizaţiei") or fields.get("valoarea autorizației")),
            "date": d, "number": nr}


def parse_value(text):
    """„924.587,00” -> 924587.0; „-” / gol -> None."""
    t = _clean(text).replace(" ", "")
    if not t or not re.search(r"\d", t):
        return None
    t = re.sub(r"[^\d,.]", "", t)
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    elif t.count(".") > 1 or re.search(r"\.\d{3}$", t):
        t = t.replace(".", "")
    try:
        v = float(t)
    except ValueError:
        return None
    return v if v > 0 else None


# ---------- Victoria (listă HTML cu toate câmpurile) ----------

def victoria_list(html, base):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.select("div.row"):
        cols = row.find_all("div", recursive=False)
        if len(cols) < 4:
            continue
        nr, d = parse_nr_date(cols[0].get_text(" ", strip=True))
        if not nr or not re.search(r"\d", cols[0].get_text()):
            continue
        out.append({"number": nr, "date": d, "year": year_in(cols[0].get_text(" ", strip=True)),
                    "object": _clean(cols[1].get_text(" ", strip=True)),
                    "beneficiary": _clean(cols[2].get_text(" ", strip=True)),
                    "address": _clean(cols[3].get_text(" ", strip=True)), "address_kind": "lucrare",
                    "value": None, "url": base})
    return out


# ---------- Predeal (XLSX pe ani) ----------

_HEAD = {
    "number": ("nr. aut", "nr aut", "numar", "nr."),
    "date": ("data",),
    "beneficiary": ("solicitant", "beneficiar"),
    "address": ("adresa lucrare", "adresa investitie", "amplasament"),
    "object": ("denumire lucrare", "obiect", "denumire"),
    "value": ("valoare",),
}


def _fold(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "")
    return "".join(c for c in t if not unicodedata.combining(c)).lower().strip()


def header_map(cells):
    """{câmp: index coloană} după textele din capul de tabel. Adresa solicitantului NU se mapează."""
    out = {}
    for idx, text in cells.items():
        f = _fold(text)
        if "adresa solicitant" in f or f.startswith("cf") or "topo" in f:
            continue
        for key, needles in _HEAD.items():
            if key not in out and any(f.startswith(n) or n in f for n in needles):
                out[key] = idx
                break
    return out


def xlsx_rows(sheets, url, year=None):
    """Rândurile din foile unui registru XLSX. `year`: păstrăm doar autorizațiile din anul ăsta."""
    out = []
    for _name, rows in sheets:
        cols = None
        for _r, cells in sorted(rows.items()):
            f0 = _fold(cells.get(0, ""))
            if f0.startswith("nr") and len(cells) >= 4:
                cols = header_map(cells)
                continue
            if not cols or "number" not in cols:
                continue
            nr = _clean(cells.get(cols["number"], ""))
            if not re.fullmatch(r"\d{1,4}[A-Za-z]?", nr):
                continue
            d = excel_date(cells.get(cols.get("date"), "")) if "date" in cols else None
            if year and (d is None or d.year != year):
                continue
            out.append({"number": nr, "date": d,
                        "beneficiary": _clean(cells.get(cols.get("beneficiary"), "")),
                        "address": _clean(cells.get(cols.get("address"), "")) or None, "address_kind": "lucrare",
                        "object": _clean(cells.get(cols.get("object"), "")) or None,
                        "value": parse_value(cells.get(cols.get("value"), "")) if "value" in cols else None,
                        "url": url})
    return out


# ---------- Zărnești (PDF lunar, tabel cu text) ----------

def pdf_blocks(raw, timeout=60):
    """Blocurile de text (≈ celulele tabelului) din fiecare pagină, cu coordonate, prin pdftotext -bbox-layout."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(raw)
        f.flush()
        try:
            res = subprocess.run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", f.name, "-"],
                                 capture_output=True, timeout=timeout, check=True)
        except (subprocess.SubprocessError, FileNotFoundError):
            return []
    soup = BeautifulSoup(res.stdout.decode("utf-8", "replace"), "html.parser")
    pages = []
    for page in soup.find_all("page"):
        blocks = []
        for b in page.find_all("block"):
            text = " ".join(" ".join(w.get_text() for w in line.find_all("word")) for line in b.find_all("line"))
            blocks.append({"x0": float(b["xmin"]), "x1": float(b["xmax"]), "y0": float(b["ymin"]),
                           "y1": float(b["ymax"]), "text": _clean(text)})
        pages.append(blocks)
    return pages


_COLS_PDF = [  # (câmp, cuvinte din capul de tabel)
    ("number", ("nr. autoriza", "autorizatie", "nr. autorizatie")),
    ("object", ("denumire", "obiect")),
    ("cf", ("c.f", "cf", "cad")),
    ("beneficiary", ("beneficiar", "solicitant")),
    ("address", ("adresa",)),
    ("term", ("valabilitate", "termen")),
]


def pdf_table_rows(pages, url):
    """Reconstruiește rândurile: coloana după centrul X al capului de tabel cel mai apropiat,
    rândul după ancora „nr/data” cea mai apropiată pe verticală (celulele sunt centrate pe rând)."""
    out = []
    centers = None
    for blocks in pages:
        heads, bottoms = {}, {}
        for b in sorted(blocks, key=lambda b: b["y0"]):
            f = _fold(b["text"])
            for key, needles in _COLS_PDF:
                if key not in heads and any(n in f for n in needles) and not _NR_DATE.match(b["text"]):
                    heads[key] = (b["x0"] + b["x1"]) / 2
                    bottoms[key] = b["y1"]
                    break
        head_bottom = 0
        if {"number", "object", "beneficiary", "address"} <= set(heads):
            centers = heads
            head_bottom = max(bottoms[k] for k in ("number", "object", "beneficiary", "address"))
        if not centers:
            continue
        anchors = [b for b in blocks if _NR_DATE.match(b["text"]) or re.fullmatch(r"\d{1,4}\s*/\s*[\d.]+", b["text"])]
        anchors = [a for a in anchors if abs((a["x0"] + a["x1"]) / 2 - centers["number"]) < 60]
        if not anchors:
            continue
        rows = {id(a): {"_a": a, "cells": {}} for a in anchors}
        for b in blocks:
            if b in anchors or b["y0"] <= head_bottom:
                continue
            cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
            col = min(centers, key=lambda k: abs(centers[k] - cx))
            anchor = min(anchors, key=lambda a: abs((a["y0"] + a["y1"]) / 2 - cy))
            if abs((anchor["y0"] + anchor["y1"]) / 2 - cy) > 60:
                continue
            rows[id(anchor)]["cells"].setdefault(col, []).append(b["text"])
        for a in anchors:
            cells = {k: _clean(" ".join(v)) for k, v in rows[id(a)]["cells"].items()}
            nr, d = parse_nr_date(a["text"])
            out.append({"number": nr, "date": d, "object": cells.get("object") or None,
                        "beneficiary": cells.get("beneficiary") or "", "address": cells.get("address") or None,
                        "address_kind": "lucrare", "value": None, "url": url})
    return out


def file_links(html, base, pattern):
    """Linkurile (text, url) dintr-o pagină al căror text sau adresă se potrivește cu `pattern`."""
    soup = BeautifulSoup(html, "html.parser")
    seen, out = set(), []
    for a in soup.select("a[href]"):
        text = _clean(a.get_text(" ", strip=True))
        url = urljoin(base, a["href"])
        if url in seen:
            continue
        if re.search(pattern, text, re.I) or re.search(pattern, url, re.I):
            seen.add(url)
            out.append((text, url))
    return out
