"""Unelte comune pentru avarii: text din HTML, date în română, localitățile județului."""
import html
import json
import re
import unicodedata
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
MAP_FILE = BASE_DIR / "data" / "geo" / "harta_brasov.json"

MONTHS = {"ianuarie": 1, "februarie": 2, "martie": 3, "aprilie": 4, "mai": 5, "iunie": 6, "iulie": 7,
          "august": 8, "septembrie": 9, "octombrie": 10, "noiembrie": 11, "decembrie": 12}
MONTH_RE = "|".join(MONTHS)


def strip_accents(text):
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c))


def slugify(name):
    """„Dumbrăvița” / „DUMBRAVITA” -> „dumbravita” (aceeași cheie ca în harta_brasov.json)."""
    return re.sub(r"[^a-z0-9]+", "-", strip_accents(name).lower()).strip("-")


def norm_ws(text):
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def html_text(fragment):
    """Textul unui fragment HTML, cu un rând nou după paragrafe, rânduri de tabel și liste."""
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment or "", flags=re.S | re.I)
    t = re.sub(r"<br\s*/?>|</(p|li|tr|h\d|div)>", "\n", t, flags=re.I)
    t = re.sub(r"</td>", " | ", t, flags=re.I)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    lines = [norm_ws(line).strip(" |") for line in t.split("\n")]
    return "\n".join(line for line in lines if line)


def ro_date(text):
    """„9 DECEMBRIE 2026” / „25 septembrie 2026” -> „2026-12-09”; None dacă nu găsește."""
    m = re.search(rf"\b(\d{{1,2}})\s+({MONTH_RE})\s+(\d{{4}})\b", strip_accents(text or "").lower())
    if not m:
        return None
    return f"{int(m.group(3)):04d}-{MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"


def hm(text):
    """„11 :00” / „9:5” -> „11:00”; None pentru ore imposibile."""
    m = re.match(r"\s*(\d{1,2})\s*[:.]\s*(\d{2})", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def dmy_hm(text):
    """„17/12/2026 09:00” -> „2026-12-17T09:00”; „” sau format greșit -> None."""
    m = re.match(r"\s*(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?:\s+(\d{1,2}:\d{2}))?", text or "")
    if not m:
        return None
    day = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return f"{day}T{hm(m.group(4))}" if m.group(4) and hm(m.group(4)) else day


class Places:
    """Cele 58 de UAT-uri ale județului (din data/geo/harta_brasov.json), după slug."""

    def __init__(self, path=MAP_FILE):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.slugs = {u["slug"] for u in data.get("uat", [])}
        except (FileNotFoundError, ValueError):
            self.slugs = set()

    def resolve(self, name):
        """Slug-ul UAT-ului pentru un nume publicat („BRASOV”, „Municipiul Brașov”); altfel None."""
        s = slugify(re.sub(r"^(municipiul|orasul|oraşul|orașul|comuna|localitatea|mun\.?|or\.?|com\.?)\s+", "",
                           norm_ws(name), flags=re.I))
        return s if s in self.slugs else None
