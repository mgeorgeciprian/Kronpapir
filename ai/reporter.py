"""Reporterul de serviciu: articole originale despre apă oprită, curent, gaz, trafic și drumuri din județ.

Cerut de George pe 09.12.2026: când se anunță că se oprește apa sau când sunt probleme în trafic,
redacția caută toate sursele (comunicatele instituțiilor și știrile publicațiilor locale), le citește
și scrie un articol propriu, ca un jurnalist: faptele atribuite („potrivit…”, „conform comunicatului…”),
fără fraze copiate, cu ce are cititorul de făcut și cu link la fiecare sursă.

Pași:
1. Știrile brute din ultimele ore (data/articles/), doar din județul Brașov, pe subiectele de mai sus,
   plus anunțurile oficiale noi din data/avarii/ și data/iarna/ (dacă există).
2. Aceeași întâmplare relatată de mai multe surse se grupează (editorial/dedup.py).
3. Jurnalistul (config/agents.yaml: jurnalist) scrie din toate sursele grupului.
4. Fact-check determinist + editor-fact-check față de textul tuturor surselor; o eroare -> o rescriere.
5. Decizia redactorului-șef (editorial/factcheck.decide): publicat la scor ≥ 8; subiectele sensibile
   (accidente cu victime, sănătate) rămân ciorne pentru George.
Grupurile deja scrise se țin minte în data/reporter/seen.json, ca să nu scriem de două ori.

Rulare: python -m ai.reporter [--hours 18] [--limit 4] [--dry-run]
"""
import argparse
import hashlib
import json
import logging
import re
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from editorial import dedup
from editorial import factcheck as fc
from editorial import geo_scope
from editorial import store as editorial_store

log = logging.getLogger("KronPapir.reporter")

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "data" / "articles"
STATE_DIR = BASE_DIR / "data" / "reporter"
SEEN_FILE = STATE_DIR / "seen.json"
AVARII_STORE = BASE_DIR / "data" / "avarii" / "store.json"
PROMPT_FILE = BASE_DIR / ".claude" / "agents" / "jurnalist.md"
AGENT = "jurnalist"
DEFAULT_MODEL = "claude-sonnet-5-5"
CLUSTER_MIN = 0.30          # asemănare de la care două știri sunt aceeași întâmplare
SOURCE_CHARS = 6000         # din fiecare sursă

TOPICS = [
    ("apa", re.compile(r"\b(apa (va fi )?oprit\w*|oprire\w* apei|fara apa|sist\w+ (a )?furnizarii apei|"
                       r"intrerupe\w* (a )?(furnizarii )?apei|furnizarea apei|avari\w* (la )?(conducta|retea)|"
                       r"compania apa)\b")),
    ("curent", re.compile(r"\b(fara curent|fara energie|intrerupe\w* (a )?(furnizarii )?(energiei|curentului)|"
                          r"intreruperi programate|deconectar\w*|pana de curent)\b")),
    ("gaz", re.compile(r"\b(fara gaz\w*|intrerupe\w* (a )?(furnizarii )?gaz\w*|scurgere de gaz\w*|"
                       r"miros de gaz|avarie la (o )?conducta de gaz)\b")),
    ("trafic", re.compile(r"\b(trafic\w* (este |a fost )?(blocat|oprit|restrictionat|ingreunat|deviat)|"
                          r"circulati\w* (este |a fost )?(blocata|oprita|restrictionata|ingreunata|deviata|alternativa)|"
                          r"inchis\w* (circulatiei|traficului)|drum\w* inchis\w*|infotrafic|coloana de masini|"
                          r"restrictii de circulatie|carosabil\w*|deszapezi\w*|polei|drumuri\w* (inzapezit|blocat)\w*)\b")),
    ("accident", re.compile(r"\baccident\w* (rutier\w*|grav\w*|pe dn ?\d+\w*|intre|la|in)\b")),
]
ROAD = re.compile(r"\b(dn ?\d+[a-z]?|dj ?\d+[a-z]?|a3|autostrad\w*|centura|varianta ocolitoare)\b")

ARTICLE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "meta_description": {"type": "string"},
        "excerpt": {"type": "string"},
        "content_html": {"type": "string"},
        "slug": {"type": "string"},
        "keywords": {"type": "array", "items": {"type": "string"}},
        "category": {"type": "string", "enum": ["local", "accidente", "social", "mediu"]},
    },
    "required": ["title", "meta_description", "excerpt", "content_html", "slug", "keywords", "category"],
    "additionalProperties": False,
}

TASK = """Scrii un articol ORIGINAL pentru KronPapir despre o problemă care îi afectează pe brașoveni:
apă, curent, gaz, trafic sau drumuri. Ai mai jos toate sursele găsite despre aceeași întâmplare.

Cum lucrezi:
- Citește toate sursele, apoi scrie cu cuvintele tale, ca un jurnalist local. Nu copia fraze și nici
  structura vreunei surse. Nu e o rescriere a unui articol: e articolul nostru, din mai multe surse.
- Fiecare fapt e atribuit: „potrivit Companiei Apa Brașov”, „conform comunicatului IPJ Brașov”,
  „scrie Monitorul Expres”. Comunicatele instituțiilor au prioritate; ce apare doar într-o publicație
  se atribuie publicației. Când sursele se contrazic, spui asta și dai ambele variante.
- Scrii numai ce e în surse. Nu adaugi cifre, ore, străzi, nume sau cauze. Ce nu se știe, spui că nu
  e precizat. Fără detalii despre victime dincolo de ce e în surse; fără numele persoanelor private.
- Primul paragraf: ce s-a întâmplat sau ce se oprește, unde (străzi, cartier, localitate, drum),
  de când și până când.
- Apoi ce înseamnă pentru cititor: ce zone sunt afectate, rute ocolitoare sau surse alternative DOAR
  dacă apar în surse, la cine poate suna (numai numere din surse), ce urmează.
- 200–500 de cuvinte, paragrafe scurte. Subtitluri <h2> doar dacă ajută. Fără concluzii generale,
  fără clișee, fără „în concluzie”. Română corectă, cu ș și ț cu virgulă.
- Nu pune lista de surse la final: o adăugăm noi, cu linkuri.
- title ≤ 70 de caractere, concret (loc + problemă + când); meta_description 140–155 de caractere;
  excerpt 1–2 fraze; slug fără diacritice; category „accidente” pentru accidente, altfel „local”.

SURSELE:
"""


def _fold(text):
    return geo_scope._fold(text or "")


def _plain(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def topic_of(article):
    """Subiectul după titlu (titlurile spun problema; în text apar prea des mențiuni în treacăt).
    Accidentele contează doar când e pomenit un drum (blochează sau îngreunează circulația)."""
    title = _fold(article.get("title") or "")
    head = title + " " + _fold(_plain(article.get("content") or article.get("text") or "")[:500])
    for name, pat in TOPICS:
        if pat.search(title):
            if name == "accident" and not ROAD.search(head):
                continue
            return name
    return None


def _date(a):
    raw = str(a.get("date") or a.get("published") or a.get("created_at") or "")[:19]
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def load_raw(hours, now=None):
    """Știrile brute recente, locale, pe subiectele reporterului."""
    now = now or datetime.now()
    out = []
    for f in RAW_DIR.glob("*/*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for a in data if isinstance(data, list) else [data]:
            if not isinstance(a, dict) or not a.get("title") or not a.get("url"):
                continue
            d = _date(a)
            if d is None or now - d.replace(tzinfo=None) > timedelta(hours=hours):
                continue
            if geo_scope.scope(a) != "local":
                continue
            t = topic_of(a)
            if t:
                out.append(dict(a, _topic=t))
    return out


def load_official(hours, now=None):
    """Anunțurile oficiale noi din data/avarii/store.json (python -m sources.avarii), ca surse.

    Doar apă și gaz: întreruperile de curent sunt multe și mici, stau pe /avarii-brasov.
    Lista zilnică de intervenții a Apa Brașov (fără oprire de apă anunțată) și cele rezolvate se sar.
    """
    now = now or datetime.now()
    try:
        store = json.loads(AVARII_STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = store.get("items", {}) if isinstance(store, dict) else store
    items = list(items.values()) if isinstance(items, dict) else list(items or [])
    out = []
    for it in items:
        if it.get("tip") not in ("apa", "gaz") or it.get("interventii"):
            continue
        if str(it.get("status") or "").lower().startswith("rezolvat"):
            continue
        seen = _date({"date": it.get("first_seen")})
        if seen is None or now - seen.replace(tzinfo=None) > timedelta(hours=hours):
            continue
        url = it.get("source_url")
        if not url:
            continue
        what = "Oprire apă" if it["tip"] == "apa" else "Întrerupere gaze"
        place = it.get("localitate") or ""
        streets = ", ".join(it.get("strazi") or [])
        lines = [f"{what}: {it.get('titlu_sursa') or ''}", f"Localitate: {place or 'nepublicată'}",
                 f"Străzi/zonă: {streets or 'nepublicate'}", f"De la: {it.get('start') or 'nepublicat'}",
                 f"Până la: {it.get('end') or 'nepublicat'}", f"Motiv: {it.get('motiv') or 'nepublicat'}",
                 f"Stare: {it.get('status') or 'nepublicată'}"]
        if it.get("clienti"):
            lines.append(f"Clienți afectați: {it['clienti']}")
        out.append({"title": f"{what} {place} {streets[:80]}".strip(), "content": "\n".join(lines),
                    "source": it.get("source_name") or "anunț oficial", "url": url,
                    "date": it.get("first_seen"), "_topic": it["tip"], "_official": True})
    return out


def cluster(items):
    """Grupează știrile despre aceeași întâmplare (titlu + început + cifre + nume)."""
    groups = []
    for it in sorted(items, key=lambda a: str(a.get("date") or ""), reverse=True):
        fp = dedup.fingerprint(it)
        best, best_s = None, 0.0
        for g in groups:
            # aceeași publicație are text standard comun (semnătură, „apărut prima dată pe…”):
            # două articole ale ei se unesc doar dacă au titluri aproape identice (UPDATE-ul aceleiași știri)
            sims = [dedup.similarity(fp, f) for f, other in zip(g["fps"], g["items"])
                    if other.get("source") != it.get("source")]
            sims += [s for s in (dedup._jaccard(fp["title"], f["title"]) for f, other in zip(g["fps"], g["items"])
                                 if other.get("source") == it.get("source")) if s >= 0.5]
            s = max(sims, default=0.0)
            if s > best_s:
                best, best_s = g, s
        road = {"trafic", "accident"}
        compatible = best is not None and (best["topic"] == it["_topic"] or {best["topic"], it["_topic"]} <= road)
        if best is not None and ((compatible and best_s >= CLUSTER_MIN) or best_s >= dedup.SURE):
            best["items"].append(it)
            best["fps"].append(fp)
        else:
            groups.append({"topic": it["_topic"], "items": [it], "fps": [fp]})
    for g in groups:
        g["key"] = hashlib.sha1("|".join(sorted(i["url"] for i in g["items"])).encode()).hexdigest()[:16]
    return groups


def _load_seen():
    try:
        return json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"urls": {}}


def _save_seen(seen):
    editorial_store._write_json_atomic(SEEN_FILE, seen)


def _source_kind(item):
    if item.get("_official"):
        return "oficial"
    try:
        import run_pipeline
        return run_pipeline.source_kind(item)
    except Exception:
        return "publicatie"


def sources_text(group):
    blocks = []
    for i, it in enumerate(group["items"], 1):
        kind = "COMUNICAT / ANUNȚ OFICIAL" if _source_kind(it) == "oficial" else "PUBLICAȚIE"
        body = _plain(it.get("content") or it.get("text") or "")[:SOURCE_CHARS]
        blocks.append(f"[{i}] {kind}: {it.get('source')} — {it.get('url')}\nData: {it.get('date')}\n"
                      f"Titlu: {it.get('title')}\n{body}")
    return "\n\n".join(blocks)


def sources_html(group):
    links = []
    seen = set()
    for it in group["items"]:
        if it["url"] in seen:
            continue
        seen.add(it["url"])
        links.append(f'<a href="{it["url"]}" rel="nofollow noopener" target="_blank">{it.get("source") or "sursa"}</a>')
    return f'<p class="surse"><strong>Surse:</strong> {", ".join(links)}.</p>'


class Reporter:
    def __init__(self, client=None, checker=None):
        from ai import costs
        self.cfg = costs.settings(AGENT, DEFAULT_MODEL)
        self.client = client
        self.checker = checker
        text = PROMPT_FILE.read_text(encoding="utf-8")
        self.system = text.split("---", 2)[2].strip() if text.startswith("---") else text

    def _client(self):
        if self.client is None:
            from anthropic import Anthropic
            self.client = Anthropic()
        return self.client

    def write(self, group, feedback=""):
        from ai.rewriter import _budget_ok, _record_cost
        if not _budget_ok(AGENT, self.cfg["model"]):
            return None
        prompt = TASK + sources_text(group)
        if feedback:
            prompt += f"\n\nCORECTEAZĂ față de varianta anterioară (fact-check): {feedback}"
        msg = self._client().messages.create(
            model=self.cfg["model"], max_tokens=16000, system=self.system,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": ARTICLE_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
        _record_cost(AGENT, self.cfg["model"], msg)
        if msg.stop_reason != "end_turn":
            log.warning("Răspuns neutilizabil (stop: %s)", msg.stop_reason)
            return None
        data = json.loads(next((b.text for b in msg.content if getattr(b, "type", "") == "text"), "{}"))
        return data

    def build(self, group, data):
        now = datetime.now().isoformat(timespec="seconds")
        official = [i for i in group["items"] if _source_kind(i) == "oficial"]
        slug = re.sub(r"[^a-z0-9-]+", "-", _fold(data.get("slug") or data["title"]).lower()).strip("-")[:80]
        return {
            "id": str(uuid.uuid4()),
            "title": data["title"].strip(),
            "slug": f"{slug}-{group['key'][:6]}",
            "excerpt": data["excerpt"].strip(),
            "meta_description": data["meta_description"].strip(),
            "content": data["content_html"].strip() + "\n" + sources_html(group),
            "keywords": data.get("keywords") or [],
            "category": data.get("category") or "local",
            "type": "local",
            "date": now,
            "updated": now,
            "source_type": "redactie",
            "source": (official[0] if official else group["items"][0]).get("source"),
            "source_url": (official[0] if official else group["items"][0]).get("url"),
            "sources": [{"name": i.get("source"), "url": i["url"], "oficial": _source_kind(i) == "oficial"}
                        for i in group["items"]],
            "reporter_topic": group["topic"],
            "reporter_key": group["key"],
            "author": "Redacția KronPapir",
            "reviewed_by": "",
            "reviewed_at": "",
        }

    def report(self, group):
        """Scrie, verifică și decide. Întoarce (articol, decizie, motiv)."""
        source_text = "\n".join((i.get("title") or "") + "\n" + _plain(i.get("content") or i.get("text") or "")
                                for i in group["items"])
        combined = {"title": group["items"][0].get("title"), "source": ", ".join(sorted({i.get("source") or "?" for i in group["items"]})),
                    "url": group["items"][0]["url"], "content": sources_text(group)}
        feedback = ""
        article = None
        for attempt in (1, 2):
            data = self.write(group, feedback)
            if not data:
                return None, "esuat", "jurnalistul nu a răspuns"
            article = self.build(group, data)
            fc.fix_sedilla(article)
            # contactele instituțiilor (dispecerat, telefon de urgență) sunt permise când grupul are un comunicat oficial
            official = any(_source_kind(i) == "oficial" for i in group["items"])
            det = fc.deterministic(source_text, article, official=official)
            det["erori"] = [e for e in det["erori"] if e.get("tip") != "rezumat_prea_lung"]  # nu e rezumat de presă
            llm = self.checker.check(combined, article, source_chars=SOURCE_CHARS * len(group["items"]),
                                     note="Articol original din mai multe surse (nu rezumat): fiecare fapt trebuie "
                                          "să apară în cel puțin una dintre surse și să fie atribuit corect.") \
                if (self.checker and not det["erori"]) else None
            decision, reason = fc.decide(article, det, llm)
            if decision == "rejected" and attempt == 1:
                feedback = fc.feedback(det, llm)
                continue
            break
        article["fact_check"] = {
            "scor": (llm or {}).get("scor"), "erori": det["erori"] + (llm or {}).get("erori_blocante", []),
            "avertismente": det["avertismente"], "subiect_sensibil": (llm or {}).get("subiect_sensibil"),
            "recomandari": (llm or {}).get("recomandari", []), "decizie": decision, "motiv": reason,
            "model": (llm or {}).get("model"), "incercari": attempt,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }
        return article, decision, reason


def route(article, decision, reason):
    if decision == "published":
        article["status"] = "published"
        editorial_store._write_json_atomic(editorial_store.PROCESSED_DIR / f"{article['id']}.json", article)
        try:
            from editorial.presentation import article_url
            from utils.seo import notify_search_engines
            notify_search_engines([article_url(article)])
        except Exception as e:
            log.warning("IndexNow eșuat: %s", e)
    else:
        editorial_store.save_draft(article, reason=f"Reporter: {reason}")
        if decision == "rejected":
            editorial_store.reject_draft(article["id"], reason=reason)


def supersede(old, new):
    """Rezumatul scurt al aceleiași întâmplări trimite (301) spre articolul complet al reporterului."""
    path = editorial_store.PROCESSED_DIR / f"{old.get('id')}.json"
    if not old.get("id") or not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    data["duplicate_of"] = {"id": new["id"], "slug": new["slug"], "reason": "înlocuit de articolul reporterului"}
    data["updated"] = datetime.now().isoformat(timespec="seconds")
    editorial_store._write_json_atomic(path, data)
    log.info("  rezumatul vechi trimite acum spre articolul nou: %s", data.get("title", "")[:60])


def published_index():
    import run_pipeline
    return run_pipeline.load_dedup_index()


def run(hours=18, limit=4, dry_run=False, reporter=None, now=None):
    now = now or datetime.now()
    seen = _load_seen()
    items = [i for i in load_official(hours, now) + load_raw(hours, now) if i["url"] not in seen["urls"]]
    groups = cluster(items)
    # grupurile cu mai multe surse și cele cu sursă oficială întâi
    groups.sort(key=lambda g: (any(_source_kind(i) == "oficial" for i in g["items"]), len(g["items"])), reverse=True)
    log.info("Reporter: %d știri noi pe subiectele urmărite, %d întâmplări", len(items), len(groups))
    if dry_run:
        for g in groups:
            log.info("  [%s] %s", g["topic"], " | ".join(f"{i.get('source')}: {i['title'][:60]}" for i in g["items"]))
        return {"groups": len(groups), "written": 0}
    reporter = reporter or Reporter(checker=_checker())
    index = published_index()
    written = 0
    for g in groups:
        if written >= limit:
            break
        verdict, existing, score, why = dedup.check({"title": g["items"][0]["title"],
                                                      "content": g["items"][0].get("content", "")}, index)
        if verdict == "duplicat" and existing and existing.get("reporter_key"):
            log.info("  deja scris: %s", existing.get("title", "")[:60])
            for i in g["items"]:
                seen["urls"][i["url"]] = existing.get("id")
            _save_seen(seen)
            continue
        try:
            article, decision, reason = reporter.report(g)
        except Exception as e:
            log.warning("  eșuat [%s]: %s", g["topic"], e)
            continue
        if article is None:
            continue
        route(article, decision, reason)
        if decision == "published" and verdict == "duplicat" and existing and existing.get("status") == "published":
            supersede(existing, article)
        index.add(article)
        for i in g["items"]:
            seen["urls"][i["url"]] = article["id"]
        _save_seen(seen)
        written += 1
        log.info("  %s (%s): %s", decision, reason, article["title"][:70])
    return {"groups": len(groups), "written": written}


def _checker():
    from ai.factcheck_llm import FactChecker
    return FactChecker()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hours", type=int, default=18)
    ap.add_argument("--limit", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    result = run(args.hours, args.limit, args.dry_run)
    log.info("Reporter: %s", result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
