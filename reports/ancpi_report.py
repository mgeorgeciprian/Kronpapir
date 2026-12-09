"""Raport lunar: tranzacțiile imobiliare din Brașov, din comunicatele ANCPI colectate de sources/ancpi.py.

Fără LLM: cifrele se copiază din data/business/ancpi/history.json, textul e un șablon. Înainte de
publicare, o verificare deterministă confirmă că fiecare număr din articol vine din comunicatele ANCPI.
Articol de date oficiale: se publică automat (CLAUDE.md, regula 3), cu semnătura „Generat automat …
din date oficiale”. Un raport deja publicat pentru aceeași lună nu se suprascrie.

ANCPI dă cifra Brașovului doar când e printre primele/ultimele trei județe sau reședințe de județ.
În lunile fără nicio cifră pentru Brașov nu scriem articol (ar fi o știre națională, nu una locală).

Rulare: python -m reports.ancpi_report [--dry-run] [--data-dir data]
"""
import argparse
import json
import logging
import re
import sys
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from editorial import store as editorial_store
from editorial.factcheck import _NUM, _norm_number
from reports.onrc_report import num
from web.business import MONTHS, fmt_int
from web.imobiliare import PATH as HUB_PATH, month_name

log = logging.getLogger("reports.ancpi")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
SOURCE_NAME = "ANCPI"


class NoLocalData(RuntimeError):
    """Luna nu are nicio cifră pentru Brașov; nu se scrie raport."""


def report_id(period):
    return f"ancpi-raport-{period}"


def _prev_month(period):
    y, m = int(period[:4]), int(period[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _diff(n, what_more="mai multe", what_less="mai puține"):
    if n is None:
        return None
    if n == 0:
        return "la fel ca"
    return f"cu {fmt_int(abs(n))} {what_more if n > 0 else what_less} decât"


def _names(items, skip="Brașov"):
    return [f"{escape(n)} ({fmt_int(v)})" for n, v in items if n != skip]


def _join(parts):
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " și " + parts[-1]


def render(hist):
    period = max(hist)
    e = hist[period]
    b, nat, lists = e["brasov"], e["national"], e["lists"]
    if b.get("municipiu_vanzari") is None and b.get("judet_vanzari") is None and b.get("judet_ipoteci") is None:
        raise NoLocalData(f"Comunicatul ANCPI pentru {period} nu are cifre pentru Brașov; nu scriu raportul.")
    label = month_name(period)
    month = MONTHS[int(period[5:7]) - 1]
    src = f'<a href="{escape(e["source_url"])}" rel="noopener" target="_blank">comunicatul ANCPI</a>'
    hub = f'<a href="{HUB_PATH}">Piața imobiliară în Brașov</a>'
    p = []

    city, county = b.get("municipiu_vanzari"), b.get("judet_vanzari")
    lead = []
    if city is not None:
        top = [n for n, _ in lists["resedinte_top"]]
        lead.append(f"În {label}, în municipiul Brașov s-au vândut {num(city, 'imobile')} (case, apartamente și terenuri), arată {src}.")
        if "Brașov" in top:
            pos = top.index("Brașov") + 1
            others = _names(lists["resedinte_top"])
            lead.append(f"Brașovul e pe locul {pos} între reședințele de județ" + (f", alături de {_join(others)}." if others else "."))
    if county is not None:
        lead.append(f"În tot județul Brașov s-au vândut {num(county, 'imobile')}" + ("." if city is not None else f", arată {src}."))
    p.append("<p>" + " ".join(lead) + "</p>")

    p.append("<h2>Cât s-a vândut în țară</h2>")
    text = f"<p>În toată România s-au vândut {num(nat['vanzari'], 'imobile')} în {month}"
    d = _diff(nat.get("vanzari_diff_luna"))
    if d:
        text += f", {d} în {month_name(_prev_month(period)).split()[0]}"
    text += "."
    d = _diff(nat.get("vanzari_diff_an"))
    if d:
        text += f" Față de {month} {int(period[:4]) - 1}, sunt {d.replace(' decât', '')}"
        if nat.get("vanzari_an_anterior") is not None:
            text += f" (atunci s-au vândut {fmt_int(nat['vanzari_an_anterior'])})"
        text += "."
    if lists["vanzari_top"]:
        text += f" Cele mai multe vânzări au fost în {_join(_names(lists['vanzari_top'], skip=None))}."
    p.append(text + "</p>")

    if nat.get("ipoteci") is not None:
        p.append("<h2>Ipotecile</h2>")
        text = f"<p>ANCPI a înregistrat {num(nat['ipoteci'], 'ipoteci')} în toată țara"
        d = _diff(nat.get("ipoteci_diff_an"))
        if d:
            text += f", {d} în {month} {int(period[:4]) - 1}"
        text += "."
        if b.get("judet_ipoteci") is not None:
            text += f" În județul Brașov au fost {num(b['judet_ipoteci'], 'ipoteci')}."
        text += (" Cifra include și ipotecile din refinanțări; ANCPI nu le numără separat, deci nu e numărul "
                 "creditelor noi pentru locuințe.</p>")
        p.append(text)

    past = [(m, hist[m]["brasov"].get("municipiu_vanzari")) for m in sorted(hist, reverse=True)[1:]]
    past = [(m, v) for m, v in past if v is not None][:6]
    if city is not None and past:
        p.append("<h2>Brașovul în lunile trecute</h2>")
        rows = "".join(f"<tr><td>{month_name(m)}</td><td>{fmt_int(v)}</td></tr>" for m, v in [(period, city)] + past)
        p.append("<table><thead><tr><th>Luna</th><th>Imobile vândute, municipiul Brașov</th></tr></thead>"
                 f"<tbody>{rows}</tbody></table>")
        p.append("<p>Lipsesc lunile fără comunicat ANCPI și cele în care Brașovul nu a fost printre primele sau "
                 "ultimele trei reședințe de județ: ANCPI nu publică atunci cifra, iar noi nu o estimăm.</p>")

    p.append("<h2>De unde sunt datele</h2>")
    p.append(f"<p>Cifrele pentru {label} sunt din {src} despre tranzacțiile imobiliare, publicat de Agenția Națională "
             "de Cadastru și Publicitate Imobiliară; cele din lunile trecute, din comunicatele lunilor respective. ANCPI dă în comunicat doar totalurile naționale și primele trei "
             f"județe și reședințe de județ. Seria lunară e pe pagina {hub}.</p>")

    main = city if city is not None else county
    where = "municipiul Brașov" if city is not None else "județul Brașov"
    title = f"Tranzacții imobiliare, {label}: {num(main, 'imobile')} vândute în {where}"
    excerpt = (f"{num(main, 'imobile')} vândute în {where} și {num(nat['vanzari'], 'imobile')} în toată țara în {label}, "
               "după comunicatul ANCPI.")
    return {
        "id": report_id(period),
        "title": title,
        "slug": f"tranzactii-imobiliare-brasov-ancpi-{period}",
        "excerpt": excerpt,
        "meta_description": excerpt[:155],
        "content": "\n".join(p),
        "category": "economie",
        "type": "local",
        "source": SOURCE_NAME,
        "source_url": e["source_url"],
        "url": e["source_url"],
        "source_type": "date_oficiale",
        "keywords": ["tranzacții imobiliare Brașov", "ANCPI Brașov", "piața imobiliară Brașov", "ipoteci"],
        "date": datetime.now(TZ).isoformat(timespec="seconds"),
        "report_period": period,
    }


# ---------- verificare ----------

def allowed_numbers(hist):
    period = max(hist)
    vals = set()

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, int) and not isinstance(x, bool):
            vals.update({fmt_int(abs(x)), str(abs(x))})
    for m in hist:
        walk(hist[m].get("national"))
        walk(hist[m].get("lists"))
        walk(hist[m].get("brasov"))
    y = int(period[:4])
    vals |= {str(y), str(y - 1), "1", "2", "3"}  # anii și locul între reședințe (ANCPI dă primele trei)
    out = set()
    for v in vals:
        out |= _norm_number(v)
    return out


def verify(article, hist):
    allowed = allowed_numbers(hist)
    text = " | ".join(re.sub(r"<[^>]+>", " | ", article.get(k) or "") for k in ("title", "excerpt", "content"))
    return [m.group(0) for m in _NUM.finditer(text) if not (_norm_number(m.group(0)) & allowed)]


# ---------- rulare ----------

def run(data_dir=None, dry_run=False):
    data_root = Path(data_dir or BASE_DIR / "data")
    hist = json.loads((data_root / "business" / "ancpi" / "history.json").read_text(encoding="utf-8"))
    if not hist:
        raise FileNotFoundError("Istoric ANCPI gol")
    article = render(hist)
    bad = verify(article, hist)
    if bad:
        raise RuntimeError(f"Numere care nu vin din comunicatele ANCPI: {bad[:10]}; nu public.")
    target = editorial_store.PROCESSED_DIR / f"{article['id']}.json"
    if target.exists() or (editorial_store.DRAFTS_DIR / f"{article['id']}.json").exists():
        log.info("Raportul ANCPI pentru %s există deja; nu-l suprascriu.", max(hist))
        return article, False
    if dry_run:
        return article, False
    article["fact_check"] = {"scor": 10, "erori_blocante": [], "recomandari": [],
                             "model": "verificare deterministă (fiecare număr provine din comunicatele ANCPI)"}
    editorial_store.publish_automatic(article)
    return article, True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Raportul lunar ANCPI pentru Brașov")
    parser.add_argument("--dry-run", action="store_true", help="afișează articolul, nu publică")
    parser.add_argument("--data-dir", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        article, saved = run(data_dir=args.data_dir, dry_run=args.dry_run)
    except NoLocalData as e:
        log.info("%s", e)
        return 0
    except (RuntimeError, FileNotFoundError, ValueError) as e:
        log.error("%s", e)
        return 1
    if args.dry_run:
        print(article["title"])
        print(article["content"])
    log.info("Raport ANCPI %s: %s", article["id"], "publicat" if saved else "nepublicat")
    return 0


if __name__ == "__main__":
    sys.exit(main())
