"""Distrigaz Sud Rețele: întreruperi de gaze naturale în județul Brașov.

Tabelele de întreruperi de pe site sunt protejate cu reCAPTCHA: nu le accesăm automat.
Folosim comunicatele de presă „sistare gaze naturale în jud Brașov”, publicate prin API-ul
WordPress al site-ului (tipul „comunicat”, categoria „sistare-gaze”), cu textul într-un .docx
atașat. Citim doar comunicatele din ultimele zile, o singură dată fiecare (le ține minte store-ul).
"""
import html
import io
import re
import zipfile
from datetime import timedelta

from .common import hm, norm_ws, ro_date, strip_accents

SOURCE = "distrigaz"
SOURCE_NAME = "Distrigaz Sud Rețele"
PAGE_URL = "https://www.distrigazsud-retele.ro/clienti/utile-clienti/intreruperi-gaze-naturale/"
API = "https://www.distrigazsud-retele.ro/wp-json/wp/v2"
LOOKBACK_DAYS = 3
MAX_DOCS = 6  # comunicate noi citite pe rulare, ca jobul să rămână scurt

_N = r"[A-ZĂÂÎȘȚŞŢ][\wăâîșțşţĂÂÎȘȚŞŢ\-]*(?:\s+[A-ZĂÂÎȘȚŞŢ0-9][\wăâîșțşţĂÂÎȘȚŞŢ\-]*){0,3}"
PLACE_RE = re.compile(rf"\bdin\s+(?:localitatea|municipiul|orașul|orasul|comuna|satul)\s+({_N}),\s*jude[țţt]ul\s+Bra[șş]ov", re.I)
STREETS_RE = re.compile(r"sunt\s+afecta[țţ]i\s+(\d[\d.]*)\s+(?:de\s+)?clien[țţ]i[^.]*?\bpe\s+(str[ăa]zile|strada)\s+(.+?)[,.]?\s+din\s+"
                        r"(?:localitatea|municipiul|orașul|orasul|comuna|satul)", re.I | re.S)
CLIENTS_RE = re.compile(r"sunt\s+afecta[țţ]i\s+(\d[\d.]*)\s+(?:de\s+)?clien[țţ]i", re.I)
BUILDING_RE = re.compile(r"imobilul\s+situat\s+pe\s+(.+?),\s+din\s+(?:localitatea|municipiul|orașul|orasul|comuna|satul)", re.I | re.S)
START_RE = re.compile(r"(?:în\s+data\s+de|astăzi,|ieri,|azi,)\s*(\d{1,2}\s+\w+\s+\d{4}),?\s*(?:începând\s+)?cu\s+ora\s+(\d{1,2}\s*[:.]\s*\d{2})", re.I)
END_RE = re.compile(r"reluarea\s+aliment[ăa]rii[^.]*?(\d{1,2}\s+\w+\s+\d{4}),?\s*(?:în\s+jurul\s+orei|la\s+ora|până\s+la\s+ora)\s+(\d{1,2}\s*[:.]\s*\d{2})", re.I | re.S)

REASONS = [
    (re.compile(r"instala[țţ]i\w*\s+(?:comune\s+)?de\s+utilizare", re.I),
     "incident la instalația de utilizare a clienților; alimentarea se reia după remedierea ei de o firmă autorizată ANRE"),
    (re.compile(r"lucr[ăa]ri\s+de\s+(?:s[ăa]p[ăa]tur[ăa]|terasamente|excava)", re.I),
     "conductă avariată de lucrările unei alte firme"),
    (re.compile(r"agresiune", re.I), "conductă avariată de lucrările unei alte firme"),
    (re.compile(r"defect\s+înregistrat|defect\s+inregistrat", re.I), "defect la rețeaua de distribuție"),
    (re.compile(r"lucr[ăa]ri\s+(?:planificate|programate|de\s+mentenan|de\s+modernizare|de\s+înlocuire)", re.I),
     "lucrări programate la rețea"),
]


def docx_text(raw):
    """Textul unui .docx (doar word/document.xml), cu paragrafele pe rânduri separate."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    xml = re.sub(r"<w:(?:tab|br|cr)\b[^>]*/>", " ", xml)
    xml = re.sub(r"</w:p>", "\n", xml)
    text = html.unescape(re.sub(r"<[^>]+>", "", xml))  # fără spații: Word taie cuvintele în bucăți
    return "\n".join(norm_ws(line) for line in text.split("\n") if norm_ws(line))


def _when(day_text, time_text):
    day, t = ro_date(day_text), hm(time_text)
    return f"{day}T{t}" if day and t else None


def parse_notice(text, comunicat, places):
    """Textul comunicatului -> element; None dacă nu e despre județul Brașov."""
    head = text.split("Biroul de Pres")[0]
    m = PLACE_RE.search(head)
    if not m:
        return None
    place = norm_ws(m.group(1))
    flat = norm_ws(head)
    item = {
        "id": f"gaz-{comunicat['id']}", "tip": "gaz", "localitate": place, "uat": places.resolve(place),
        "strazi": [], "start": None, "end": None, "motiv": None, "clienti": None,
        "fel": "programata" if re.search(r"\b(?:planificat|programat)", strip_accents(flat), re.I)
        and not re.search(r"neplanificat|incident|avari", strip_accents(flat), re.I) else "accidentala",
        "source": SOURCE, "source_name": SOURCE_NAME, "source_url": comunicat.get("link") or PAGE_URL,
        "titlu_sursa": norm_ws(comunicat.get("title")),
    }
    s = STREETS_RE.search(flat)
    if s:
        streets = re.split(r",\s*|\s+și\s+|\s+si\s+", s.group(3))
        item["strazi"] = [norm_ws(x).rstrip(".") for x in streets if norm_ws(x)]
    else:
        b = BUILDING_RE.search(flat)
        if b:
            item["strazi"] = [norm_ws(b.group(1))]
    c = CLIENTS_RE.search(flat)
    if c:
        item["clienti"] = int(c.group(1).replace(".", ""))
    st = START_RE.search(flat)
    if st:
        item["start"] = _when(st.group(1), st.group(2))
    en = END_RE.search(flat)
    if en:
        item["end"] = _when(en.group(1), en.group(2))
    for rx, reason in REASONS:
        if rx.search(flat):
            item["motiv"] = reason
            break
    return item


def fetch(client, places, now, known=()):
    """Comunicatele din ultimele LOOKBACK_DAYS zile; cele deja citite (`known`) nu se mai descarcă.

    Întoarce (întreruperile găsite, id-urile comunicatelor citite acum)."""
    after = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%dT00:00:00")
    lst = client.request_json(f"{API}/comunicat?search=brasov&per_page=20&after={after}&_fields=id,date,link,title")
    if not isinstance(lst, list):
        raise ValueError("API-ul Distrigaz nu a întors o listă")
    items, done, read = [], [], 0
    for c in lst:
        title = norm_ws(re.sub(r"<[^>]+>", "", (c.get("title") or {}).get("rendered") or ""))
        if "brasov" not in strip_accents(title).lower() or not re.search(r"sistar|întrerup|intrerup", title, re.I):
            continue
        cid = f"gaz-{c['id']}"
        if cid in known or read >= MAX_DOCS:
            continue
        media = client.request_json(f"{API}/media?parent={c['id']}&_fields=source_url,mime_type")
        docs = [m["source_url"] for m in media or [] if str(m.get("source_url", "")).lower().endswith(".docx")]
        read += 1
        if not docs:
            done.append(cid)
            continue
        text = docx_text(client.request_bytes(docs[0], accept="application/vnd.openxmlformats-officedocument."
                                                             "wordprocessingml.document,*/*"))
        done.append(cid)
        item = parse_notice(text, dict(c, title=title), places)
        if item:
            item["published"] = (c.get("date") or "")[:16] or None
            item["doc_url"] = docs[0]  # textul oficial; pagina comunicatului e uneori goală pentru roboți
            items.append(item)
    return items, done
