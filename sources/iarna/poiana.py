"""Instalațiile de transport pe cablu din Poiana Brașov, de pe site-ul operatorului (Ana Teleferic).

Pagina https://www.discoverpoiana.ro/ro/instalatii-poiana-brasov („Discover Poiana Brașov”, Ana
Teleferic, operatorul telecabinelor, telescaunelor și teleschiurilor) afișează pentru fiecare
instalație lungimea, diferența de nivel, altitudinea stației de sus, starea („DESCHIS”/„INCHIS”) și
orarul. robots.txt nu restricționează nimic; site-ul nu are termeni care să interzică preluarea.
Pagina nu spune când a fost actualizată starea: arătăm ora la care am citit-o noi.
Starea pârtiilor (nu a instalațiilor) și grosimea stratului de zăpadă nu sunt publicate acolo.
"""
import html
import re

URL = "https://www.discoverpoiana.ro/ro/instalatii-poiana-brasov"
SOURCE = "Ana Teleferic (Discover Poiana Brașov), operatorul instalațiilor"
RESORT = "Poiana Brașov"

KINDS = [  # din numele instalației
    ("telegondol", "telegondolă"),
    ("telecabin", "telecabină"),
    ("telescaun", "telescaun"),
    ("teleski", "teleschi"),
    ("teleschi", "teleschi"),
]


def _text(markup):
    t = re.sub(r"<[^>]+>", " ", markup or "")
    return re.sub(r"\s+", " ", html.unescape(t).replace("\xa0", " ")).strip()


def _meters(label, text):
    m = re.search(label + r"\s*:?\s*(\d[\d.]*)\s*m\b", text)
    return int(m.group(1).replace(".", "")) if m else None


def parse(raw, fetched_at):
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    lifts = []
    for block in re.split(r'<div\s+class="installation-box">', text)[1:]:
        name_m = re.search(r"<h3>(.*?)</h3>", block, re.S)
        if not name_m:
            continue
        name = _text(name_m.group(1))
        body = _text(block[name_m.end():].split('class="section--after-content"', 1)[0])
        state = re.search(r"Stare[^:]*:\s*([A-ZĂÂÎȘȚa-zăâîșț]+)", body)
        state = state.group(1).upper() if state else None
        status = {"DESCHIS": "deschis", "INCHIS": "închis", "ÎNCHIS": "închis"}.get(state)
        hours = re.search(r"Orar de func[tț]ionare\s*:?\s*;?\s*(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})", body)
        kind = next((k for key, k in KINDS if key in name.lower()), None)
        lifts.append({
            "resort": RESORT,
            "name": name,
            "kind": kind,
            "status": status,
            "hours": f"{hours.group(1)}–{hours.group(2)}" if hours else None,
            "length_m": _meters("Lungime", body),
            "vertical_m": _meters(r"Diferen[tț]a de nivel", body),
            "top_altitude_m": _meters(r"Altitudine sta[tț]ie superioar[aă]", body),
            "source": SOURCE,
            "source_url": URL,
            "fetched_at": fetched_at,
        })
    return lifts


def fetch(client, fetched_at):
    return parse(client.get(URL, accept="text/html"), fetched_at)
