"""Ce publicăm din registrele de autorizații: beneficiarul doar dacă e firmă sau instituție.

Regula 6 din CLAUDE.md: fără date personale ale persoanelor private. Registrele primăriilor
amestecă des firma și omul („SC X SRL pentru Popescu Ion”, „Ionescu Dan - SC Y SRL”,
„Orașul Victoria prin primar …”). Împărțim textul la separatori și păstrăm doar bucățile care
sunt persoane juridice; restul dispare. Dacă nu rămâne nimic, beneficiarul e „persoană fizică”
și nu publicăm nici numărul casei din adresă.

Regula e conservatoare: în dubiu, numele nu se publică.
"""
import re
import unicodedata


def fold(text):
    """Fără diacritice, litere mari, spații simple (pentru comparații)."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t).strip().upper()


# Forme juridice (după nume) și prefixe de societate.
_SUFFIX = re.compile(r"(?<![A-Z0-9])(S\.?\s?R\.?\s?L\.?|S\.?\s?A\.?|S\.?\s?N\.?\s?C\.?|S\.?\s?C\.?\s?S\.?|R\.?\s?A\.?|"
                     r"S\.?\s?R\.?\s?L\.?\s?-?\s?D|GMBH|KFT|LTD|LLC|S\.?\s?P\.?\s?R\.?\s?L\.?)(?![A-Z0-9])")
_PREFIX = re.compile(r"^(S\.?\s?C\.?|SOCIETATEA|COMPANIA|C\.?\s?N\.?|REGIA)\s")
# Instituții, culte, asociații și operatori de rețele cunoscuți (cuvânt întreg, oriunde în text).
_BODY = re.compile(
    r"\b(MUNICIPIUL|ORASUL|ORAS|COMUNA|JUDETUL|U\.?A\.?T\.?|CONSILIUL|PRIMARIA|MINISTERUL|INSPECTORATUL|"
    r"DIRECTIA|AGENTIA|AUTORITATEA|ADMINISTRATIA|INSTITUTUL|UNIVERSITATEA|LICEUL|COLEGIUL|SCOALA|GRADINITA|"
    r"SPITALUL|PAROHIA|BISERICA|MANASTIREA|EPISCOPIA|MITROPOLIA|PROTOPOPIATUL|FUNDATIA|ASOCIATIA|"
    r"FEDERATIA|UNIUNEA|CLUBUL|COOPERATIVA|CENTRUL|SERVICIUL|POLITIA|JANDARMERIA|UNITATEA MILITARA|"
    r"ENGIE|DISTRIGAZ|DELGAZ|ELECTRICA|DISTRIBUTIE ENERGIE|TRANSELECTRICA|TRANSGAZ|ORANGE|VODAFONE|TELEKOM|"
    r"RCS|DIGI|COMPANIA APA|APA ?CANAL|CNAIR|CFR|ROMGAZ|HIDROELECTRICA|PREMIER ENERGY)\b")
# Forme care arată o persoană fizică, chiar dacă par firme.
_PERSONAL_FORM = re.compile(r"(?<![A-Z])(P\.?\s?F\.?\s?A\.?|I\.?\s?I\.?|I\.?\s?F\.?|PERSOANA FIZICA)(?![A-Z])")
# Rolul de reprezentant: „ORAȘUL X PRIN PRIMAR Y” -> tot ce urmează după „prin primar” e o persoană.
_REPRESENTATIVE = re.compile(r"\s+(PRIN|REPREZENTAT[AĂ]?\s+PRIN)\s+(PRIMAR|VICEPRIMAR|DIRECTOR|PRESEDINTE|ADMINISTRATOR|"
                             r"PAROH|DL\.?|DNA\.?|D-?NUL|D-?NA)\b.*$", re.I)
_SPLIT = re.compile(r"\s+(?:PENTRU|PT\.?|PRIN|SI|ȘI|CU|IN NUMELE)\s+|\s*[-–—/;,]\s*|\s+\+\s+", re.I)

PRIVATE = "persoană fizică"
COMPANY = "firmă sau instituție"


def is_entity(part):
    f = fold(part)
    if not re.search(r"[A-Z]", f) or _PERSONAL_FORM.search(f):
        return False
    return bool(_SUFFIX.search(f) or _PREFIX.search(f) or _BODY.search(f))


def _tidy(text):
    text = re.sub(r"\s+", " ", text or "").strip(" ,;-–")
    return text


def _fold_chars(text):
    """Ca fold(), dar caracter cu caracter (aceeași lungime ca originalul), ca să putem tăia originalul."""
    out = []
    for ch in text:
        base = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        out.append((base[:1] or ch).upper())
    return "".join(out)


def _trim_after_suffix(part):
    """„ENGIE ROMANIA SA Popescu Ion” -> „ENGIE ROMANIA SA”: după forma juridică nu mai păstrăm nimic."""
    f = _fold_chars(part)
    last = None
    for last in _SUFFIX.finditer(f):
        pass
    if last and f[last.end():].strip(" .,"):
        return _tidy(part[:last.end()])
    return part


def _known_operator_only(part):
    """Operatorii de rețele scriși fără formă juridică („Engie Romania Sasaiac Marius”):
    păstrăm doar numele operatorului, pentru că după el apare des numele unui om."""
    f = fold(part)
    if _SUFFIX.search(f) or _PREFIX.search(f):
        return part
    m = re.match(r"^(ENGIE|DISTRIGAZ SUD RETELE|DISTRIGAZ|DELGAZ GRID|DELGAZ|ELECTRICA|DISTRIBUTIE ENERGIE ELECTRICA|"
                 r"TRANSELECTRICA|TRANSGAZ|ORANGE|VODAFONE|TELEKOM|RCS ?& ?RDS|DIGI|PREMIER ENERGY|COMPANIA APA)"
                 r"(\s+ROMANIA)?(\s+(TRANSILVANIA\s+)?(SUD|NORD))?\b", f)
    if m and m.end() < len(f):
        words = part.split()
        return " ".join(words[:len(m.group(0).split())])
    return part


def split_beneficiary(raw):
    """(text public sau None, tip). Tip: „firmă sau instituție” sau „persoană fizică” (sau None dacă lipsește)."""
    raw = _tidy(raw)
    if not raw or raw in ("-", "—"):
        return None, None
    text = _REPRESENTATIVE.sub("", raw)
    parts = [_tidy(p) for p in _SPLIT.split(text) if _tidy(p)]
    entities = [p for p in parts if is_entity(p)]
    others = [p for p in parts if not is_entity(p)]
    # „SC Pelerini prin Făgăraș SRL”: toate bucățile sunt firme -> păstrăm textul întreg.
    if entities and not others and not _PERSONAL_FORM.search(fold(text)):
        whole = _known_operator_only(_trim_after_suffix(text)) if len(entities) == 1 else text
        return _tidy(whole), COMPANY
    # Bucăți fără formă juridică, dar doar cuvinte generice („LOCATARI BL 1”) nu le publicăm oricum.
    if entities:
        kept = []
        for p in entities:
            p = _known_operator_only(_trim_after_suffix(p))
            if p not in kept:
                kept.append(p)
        return " / ".join(kept), COMPANY
    return None, PRIVATE


_HOUSE = re.compile(r"(,?\s*\b(nr|numar|număr|bl|bloc|sc|scara|et|etaj|ap|apartament|cam|camera|birou)\b\.?\s*[\w/\-]+)+", re.I)
_NUMBER_AFTER_STREET = re.compile(r"(\b(str|strada|calea|bd|b-dul|bulevardul|aleea|soseaua|șoseaua|piata|piața)\b\.?\s+"
                                  r"[^\d,]+?)\s+\d+[A-Za-z]?\b", re.I)


def strip_house_number(address):
    """Adresa fără număr de casă, bloc, apartament: „str. Negoiu, nr. 113, Făgăraș” -> „str. Negoiu, Făgăraș”."""
    if not address:
        return address
    a = _HOUSE.sub("", address)
    a = _NUMBER_AFTER_STREET.sub(r"\1", a)
    a = re.sub(r"\s*,\s*(,\s*)+", ", ", a)
    a = re.sub(r"\b(fn|f\.n\.?|FN|F\.N\.?)\b", "", a)
    return _tidy(re.sub(r"\s{2,}", " ", a))


_CF = re.compile(r"\b(C\.?\s?F\.?|nr\.?\s*cad(astral)?\.?|topo)\s*[-:]?\s*\d[\d/,\s\-]*", re.I)


def scrub_text(text):
    """Scoate numerele de carte funciară / cadastrale (duc direct la proprietar)."""
    return _tidy(_CF.sub("", text or ""))
