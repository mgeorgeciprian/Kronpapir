"""Text pentru articole: rezumatul (excerpt) tăiat curat și corecturi sigure de limbă română.

- excerpt(): taie la sfârșitul unei propoziții reale, nu după „nr.”, „str.”, „dr.” sau într-un număr („337.000”);
  dacă nu găsește una, taie la ultimul cuvânt întreg și pune „…”. Înainte, rezumatele erau tăiate la 200 de caractere
  fix, în mijlocul cuvântului („…cum poate f”).
- fix_de(): „de” lipsă după numeralele de la 20 în sus („11.705.000 lei” → „11.705.000 de lei”,
  „11,7 milioane lei” → „11,7 milioane de lei”). Numeralele care se termină în 01–19 nu primesc „de” („101 lei”),
  iar zecimalele simple nici atât („2,5 lei”).
"""
import html
import re

ABBREVIATIONS = {"nr", "str", "dr", "prof", "ing", "art", "alin", "lit", "pct", "bd", "bdul", "sos", "av", "gen",
                 "col", "lt", "mr", "cpt", "sf", "sc", "jud", "mun", "com", "ec", "dl", "dna", "dnei", "ex",
                 "vs", "aprox", "tel", "cca", "pag", "nb", "ian", "feb", "mart", "apr", "aug", "sept", "oct",
                 "nov", "dec", "p-ța", "pța", "cart", "fam", "univ", "conf", "lect", "asist"}
MONEY_WORDS = r"(?:lei|euro|dolari|locuri|oameni|persoane|elevi|copii|angajați|salariați|metri|kilometri|km|hectare|zile|ani|luni|săptămâni|ore|minute|apartamente|case|mașini|autobuze|stații|școli|grădinițe|cazuri|pacienți|paturi|posturi|firme|companii|turiști)"


def plain_text(text):
    """HTML → text: paragrafele lipite cu spațiu, fără titluri și etichete."""
    text = text or ""
    paragraphs = re.findall(r"<p[^>]*>(.*?)</p>", text, re.S)
    if paragraphs:
        text = " ".join(paragraphs)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _sentence_end(clean, pos):
    """True dacă punctul/semnul de la pos încheie o propoziție."""
    ch = clean[pos]
    if ch in "!?":
        return True
    before = clean[:pos]
    if before and before[-1].isdigit() and pos + 1 < len(clean) and clean[pos + 1].isdigit():
        return False  # 337.000
    word = re.search(r"([\w-]+)$", before)
    if word and (word.group(1).lower() in ABBREVIATIONS or len(word.group(1)) == 1):
        return False  # nr., str., inițiale („C. Negri”)
    nxt = clean[pos + 1:pos + 3].strip()
    return not nxt or nxt[0].isupper() or nxt[0] in "„\"«(" or nxt[0].isdigit()


def excerpt(text, max_len=200, min_len=40):
    clean = plain_text(text)
    if len(clean) <= max_len:
        return clean
    best = None
    for m in re.finditer(r"[.!?](?=\s|$)", clean):
        pos = m.start()
        if pos + 1 > max_len:
            break
        if pos >= min_len and _sentence_end(clean, pos):
            best = pos
            break  # prima propoziție completă: rezumatul rămâne scurt și închis
    if best is not None:
        return clean[:best + 1]
    cut = clean[:max_len]
    space = cut.rfind(" ")
    if space > min_len:
        cut = cut[:space]
    return cut.rstrip(" ,;:–-") + "…"


def _needs_de(number):
    """„25” → da, „101” → nu, „1.500” → da, „2,5” → nu (zecimal)."""
    if "," in number:
        return False
    n = int(number.replace(".", ""))
    return n >= 20 and (n % 100 == 0 or n % 100 >= 20)


def fix_de(text):
    if not text:
        return text
    # „11,7 milioane lei”, „3 mii euro” → cu „de”
    text = re.sub(r"\b(mii|milioane|miliarde)\s+(?=" + MONEY_WORDS + r"\b)", r"\1 de ", text)

    def repl(m):
        return f"{m.group(1)} de {m.group(2)}" if _needs_de(m.group(1)) else m.group(0)

    # cifrele lipite de unitate, fără „de” între ele; nu atingem anii („în 2026 lei” nu apare) și codurile
    return re.sub(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d{2,9}|\d+,\d+)\s+(?=" + MONEY_WORDS + r"\b)(" + MONEY_WORDS + r")\b",
                  repl, text)
