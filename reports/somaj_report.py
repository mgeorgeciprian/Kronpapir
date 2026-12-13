"""Știrea lunară: șomajul în județul Brașov, din statisticile ANOFM colectate de sources/anofm_somaj.py.

Fără LLM: cifrele se copiază din data/jobs/somaj/AAAA-LL.json, diferențele se calculează aici,
iar textul e un șablon. O verificare deterministă confirmă că fiecare număr din articol vine
din datele ANOFM sau e o diferență calculată din ele. Articolul se salvează ca ciornă pentru
George (data/drafts/); o lună deja salvată sau publicată nu se rescrie.

Comparăm numărul de șomeri de la o lună la alta, nu rata: ANOFM schimbă populația activă
folosită la calculul ratei (în octombrie 2026 a trecut la cea de la 1 ianuarie 2026).

Rulare: python -m reports.somaj_report [--dry-run] [--data-dir data] [--month AAAA-LL]
"""
import argparse
import logging
import re
import sys
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from editorial import store as editorial_store
from editorial.factcheck import _NUM, _norm_number
from sources import anofm_somaj as src
from web.business import fmt_int, fmt_pct, pct_change
from web.jobs import HUB_PATH, MONTHS

log = logging.getLogger("reports.somaj")

TZ = ZoneInfo("Europe/Bucharest")
BASE_DIR = Path(__file__).resolve().parent.parent
TOP = 8
MIN_MOVE = 10   # o localitate intră în tabel de la o variație de 10 șomeri în sus

# Județele vecine, pentru comparație (cheile din tabelul ANOFM, fără diacritice).
NEIGHBOURS = {"BRASOV": "Brașov", "COVASNA": "Covasna", "HARGHITA": "Harghita", "MURES": "Mureș",
              "SIBIU": "Sibiu", "ARGES": "Argeș", "DAMBOVITA": "Dâmbovița", "PRAHOVA": "Prahova",
              "BUZAU": "Buzău"}


def report_id(month):
    return f"somaj-brasov-{month}"


def month_name(key):
    year, m = key.split("-")
    return f"{MONTHS[int(m) - 1]} {year}"


def prev_key(key, years=0, months=0):
    year, m = (int(x) for x in key.split("-"))
    total = year * 12 + (m - 1) - years * 12 - months
    return f"{total // 12}-{total % 12 + 1:02d}"


def num(n, noun):
    """„785 de șomeri”, „114 șomeri”, „12 șomeri” (româna cere „de” de la 20 în sus, cu excepția 01–19)."""
    n = abs(int(n))
    rest = n % 100
    de = "de " if n and (rest == 0 or rest >= 20) else ""
    return f"{fmt_int(n)} {de}{noun}"


def _rate(r):
    return f"{r:.2f}".replace(".", ",") + "%"


def _table(head, rows):
    th = "".join(f"<th>{escape(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def _signed(n):
    return ("+" if n > 0 else "−" if n < 0 else "") + fmt_int(abs(n))


def _more_fewer(n):
    """„cu 761 mai mulți” / „cu 24 mai puțini” / „la fel de mulți”."""
    if not n:
        return "la fel de mulți"
    return f"cu {fmt_int(abs(n))} {'mai mulți' if n > 0 else 'mai puțini'}"


def county_rank(rates, key=src.COUNTY):
    """(locul, din câte) după rata șomajului, de la cea mai mică; fără București."""
    counties = {k: v for k, v in rates.items() if not k.startswith("MUN")}
    if key not in counties:
        return None, len(counties)
    ordered = sorted(counties.values())
    return ordered.index(counties[key]) + 1, len(counties)


def locality_moves(cur, prev):
    """Variația pe localități față de luna trecută, cele mai mari creșteri primele."""
    before = {p["siruta"]: p for p in prev["localities"]}
    out = []
    for p in cur["localities"]:
        b = before.get(p["siruta"])
        if b:
            out.append({"name": p["name"], "kind": p["kind"], "before": b["total"], "now": p["total"],
                        "diff": p["total"] - b["total"]})
    return sorted(out, key=lambda x: (-x["diff"], x["name"]))


def compute(cur, prev=None, year_ago=None):
    bv = cur["brasov"]
    s = {"month": cur["month"], "total": bv["total"], "women": bv.get("women"), "rate": bv.get("rate"),
         "paid": bv.get("paid"), "unpaid": bv.get("unpaid"), "paid_from_work": bv.get("paid_from_work"),
         "paid_graduates": bv.get("paid_graduates"),
         "national_rate": (cur.get("national") or {}).get("rate"),
         "rank": county_rank(cur.get("county_rates") or {})}
    if prev:
        pb = prev["brasov"]
        s["prev"] = {"month": prev["month"], "total": pb["total"], "diff": bv["total"] - pb["total"],
                     "pct": pct_change(bv["total"], pb["total"])}
        for k in ("paid", "unpaid", "paid_from_work"):
            if bv.get(k) is not None and pb.get(k) is not None:
                s["prev"][f"{k}_before"] = pb[k]
                s["prev"][f"{k}_diff"] = bv[k] - pb[k]
        moves = locality_moves(cur, prev)
        s["up"] = [m for m in moves if m["diff"] >= MIN_MOVE][:TOP]
        s["down"] = sorted([m for m in moves if m["diff"] <= -MIN_MOVE], key=lambda x: x["diff"])[:TOP]
    if year_ago:
        yb = year_ago["brasov"]
        s["year_ago"] = {"month": year_ago["month"], "total": yb["total"], "diff": bv["total"] - yb["total"],
                         "pct": pct_change(bv["total"], yb["total"])}
    rates = cur.get("county_rates") or {}
    s["neighbours"] = sorted(((NEIGHBOURS[k], rates[k]) for k in NEIGHBOURS if k in rates), key=lambda x: x[1])
    return s


def headline(s):
    m = month_name(s["month"])
    p = s.get("prev")
    if p and p["diff"] > 0:
        return f"Șomajul în județul Brașov, {m}: {num(p['diff'], 'șomeri')} în plus într-o lună"
    if p and p["diff"] < 0:
        return f"Șomajul în județul Brașov, {m}: cu {num(p['diff'], 'șomeri')} mai puțini într-o lună"
    return f"Șomajul în județul Brașov, {m}: {num(s['total'], 'șomeri')} înregistrați"


def render(s, page_url):
    m = month_name(s["month"])
    src_link = f'<a href="{escape(page_url)}" rel="noopener" target="_blank">statisticile ANOFM</a>'
    p = []

    lead = f"<p>La sfârșitul lunii {m}, în evidențele AJOFM Brașov erau {num(s['total'], 'șomeri')}"
    prev = s.get("prev")
    if prev and prev["diff"]:
        more = "mai mulți" if prev["diff"] > 0 else "mai puțini"
        lead += (f", cu {fmt_int(abs(prev['diff']))} {more} decât la sfârșitul lunii {month_name(prev['month'])} "
                 f"({fmt_pct(prev['pct'])})")
    lead += f", arată {src_link}."
    if s.get("rate") is not None and s.get("national_rate") is not None:
        side = "sub" if s["rate"] < s["national_rate"] else "peste" if s["rate"] > s["national_rate"] else "egală cu"
        lead += (f" Rata șomajului înregistrat în județ a fost de {_rate(s['rate'])}, {side} "
                 f"media națională de {_rate(s['national_rate'])}.")
    p.append(lead + "</p>")

    ya = s.get("year_ago")
    if ya and ya["diff"]:
        more = "mai mulți" if ya["diff"] > 0 else "mai puțini"
        p.append(f"<p>Față de {month_name(ya['month'])}, când erau {num(ya['total'], 'șomeri')}, "
                 f"sunt cu {fmt_int(abs(ya['diff']))} {more} ({fmt_pct(ya['pct'])}).</p>")

    if s.get("paid") is not None:
        p.append("<h2>Câți și-au pierdut locul de muncă</h2>")
        text = f"<p>Din cei {num(s['total'], 'șomeri')}, doar {fmt_int(s['paid'])} primesc indemnizație de șomaj."
        if s.get("paid_from_work") is not None:
            text += (f" Dintre ei, {fmt_int(s['paid_from_work'])} o primesc pentru că au lucrat și au plătit "
                     "contribuții, iar ceilalți sunt absolvenți fără loc de muncă.")
        text += (" Indemnizația se dă doar o perioadă limitată, în funcție de vechime, așa că acești oameni "
                 "sunt cei mai apropiați de numărul celor care și-au pierdut recent locul de muncă.")
        if prev and prev.get("paid_from_work_diff") is not None and s.get("paid_from_work") is not None:
            d = prev["paid_from_work_diff"]
            if d:
                text += (f" Numărul lor e cu {fmt_int(abs(d))} {'mai mare' if d > 0 else 'mai mic'} "
                         f"decât în {month_name(prev['month'])} ({fmt_int(prev['paid_from_work_before'])}).")
            else:
                text += f" Numărul lor e același ca în {month_name(prev['month'])}."
        p.append(text + "</p>")
        if s.get("unpaid") is not None:
            text = (f"<p>Ceilalți {num(s['unpaid'], 'șomeri')} nu primesc indemnizație. Sunt oameni care "
                    "caută de lucru prin AJOFM fără să aibă dreptul la bani, de exemplu pentru că nu au "
                    "destulă vechime sau pentru că indemnizația li s-a terminat.")
            if prev and prev.get("unpaid_diff") is not None and prev.get("paid_diff") is not None and prev["diff"]:
                u, d = prev["unpaid_diff"], prev["paid_diff"]
                text += (f" Față de {month_name(prev['month'])}, sunt {_more_fewer(u)} șomeri fără indemnizație "
                         f"și {_more_fewer(d)} cu indemnizație.")
                if prev["diff"] > 0 and u > 0 and u >= 0.8 * prev["diff"]:
                    text += " Creșterea din această lună vine deci aproape în întregime de la cei fără indemnizație."
            p.append(text + "</p>")

    if prev and (s.get("up") or s.get("down")):
        p.append("<h2>Unde s-a schimbat cel mai mult</h2>")
        p.append("<p>Șomerii sunt numărați după domiciliu, nu după locul unde au lucrat.</p>")
        head = ["Localitate", month_name(prev["month"]), m, "Diferență"]
        if s.get("up"):
            p.append(f"<p>Cele mai mari creșteri față de {month_name(prev['month'])}:</p>")
            p.append(_table(head, [[escape(x["name"]), fmt_int(x["before"]), fmt_int(x["now"]), _signed(x["diff"])]
                                   for x in s["up"]]))
        if s.get("down"):
            p.append("<p>Unde a scăzut numărul șomerilor:</p>")
            p.append(_table(head, [[escape(x["name"]), fmt_int(x["before"]), fmt_int(x["now"]), _signed(x["diff"])]
                                   for x in s["down"]]))

    rank, of = s["rank"]
    if rank or len(s["neighbours"]) > 1:
        p.append("<h2>Brașovul față de alte județe</h2>")
        if rank:
            p.append(f"<p>După rata șomajului, Brașovul e pe locul {rank} din {num(of, 'județe')}, de la cea mai "
                     "mică rată la cea mai mare, fără București.</p>")
        if len(s["neighbours"]) > 1:
            p.append(_table(["Județ", f"Rata șomajului, {m}"],
                            [[f"<strong>{n}</strong>" if n == "Brașov" else n, _rate(r)] for n, r in s["neighbours"]]))

    p.append("<h2>Ce firme concediază</h2>")
    p.append("<p>Statisticile ANOFM nu spun ce firme au concediat. Angajatorii care fac concedieri colective "
             "sunt obligați să anunțe AJOFM înainte, dar lista acestor anunțuri nu este publică. Cine caută de "
             f'lucru găsește ofertele actuale ale angajatorilor din județ pe pagina <a href="{HUB_PATH}">Locuri de '
             "muncă în Brașov</a>, actualizată de două ori pe zi.</p>")

    p.append("<h2>De unde sunt datele</h2>")
    p.append(f"<p>Toate cifrele sunt din {src_link}, publicate lunar de Agenția Națională pentru Ocuparea Forței "
             "de Muncă. Diferențele le-am calculat noi. Comparăm numărul de șomeri de la o lună la alta, nu "
             "rata șomajului, pentru că ANOFM schimbă din când în când populația activă folosită la calculul "
             f"ratei. Sunt numărați doar șomerii înregistrați la AJOFM, nu toți oamenii fără loc de muncă din județ.</p>")

    title = headline(s)
    excerpt = f"{num(s['total'], 'șomeri')} în județul Brașov la sfârșitul lunii {m}"
    if prev and prev["diff"]:
        excerpt += f", {_signed(prev['diff'])} într-o lună"
    excerpt += ". Câți primesc indemnizație, unde a crescut șomajul și cum stă Brașovul față de județele vecine."
    return {
        "id": report_id(s["month"]),
        "title": title,
        "slug": f"somaj-judetul-brasov-{s['month']}",
        "excerpt": excerpt,
        "meta_description": excerpt[:155],
        "content": "\n".join(p),
        "category": "economie",
        "type": "local",
        "source": "ANOFM",
        "source_url": page_url,
        "url": page_url,
        "source_type": "date_oficiale",
        "keywords": ["șomaj Brașov", "AJOFM Brașov", "rata șomajului Brașov", "locuri de muncă Brașov",
                     "concedieri Brașov"],
        "date": datetime.now(TZ).isoformat(timespec="seconds"),
        "report_month": s["month"],
    }


# ---------- verificare ----------

def allowed_numbers(s):
    vals = set()

    def add(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, float) and not float(x).is_integer():
            vals.add(_rate(x).rstrip("%"))
            vals.add(fmt_pct(x, sign=False).rstrip("%"))
            return
        if isinstance(x, (int, float)):
            vals.add(fmt_int(abs(int(x))))
            vals.add(str(abs(int(x))))

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
        elif isinstance(x, str) and re.fullmatch(r"\d{4}-\d{2}", x):
            vals.add(x[:4])
        else:
            add(x)
    walk(s)
    out = set()
    for v in vals:
        out |= _norm_number(v)
    return out


def verify(article, s):
    """Numerele din articol care nu vin din date (lista goală = trecut)."""
    allowed = allowed_numbers(s)
    text = " | ".join(re.sub(r"<[^>]+>", " | ", article.get(k) or "") for k in ("title", "excerpt", "content"))
    return [m.group(0) for m in _NUM.finditer(text) if not (_norm_number(m.group(0)) & allowed)]


# ---------- rulare ----------

def run(data_dir=None, month=None, dry_run=False):
    data_root = Path(data_dir or BASE_DIR / "data")
    months = src.saved_months(data_root)
    if not months:
        raise RuntimeError("Nu am nicio lună ANOFM salvată; rulează întâi python -m sources.anofm_somaj.")
    month = month or months[-1]
    cur = src.load_month(data_root, month)
    if not cur:
        raise RuntimeError(f"Lipsește luna {month} în datele ANOFM.")
    s = compute(cur, src.load_month(data_root, prev_key(month, months=1)),
                src.load_month(data_root, prev_key(month, years=1)))
    article = render(s, cur["page_url"])
    bad = verify(article, s)
    if bad:
        raise RuntimeError(f"Numere care nu vin din datele ANOFM: {bad[:10]}; nu salvez.")
    aid = article["id"]
    if (editorial_store.PROCESSED_DIR / f"{aid}.json").exists() or (editorial_store.DRAFTS_DIR / f"{aid}.json").exists():
        log.info("Știrea despre șomaj pe %s există deja; n-o rescriu.", month)
        return article, False
    if dry_run:
        return article, False
    article["fact_check"] = {"scor": 10, "erori_blocante": [], "recomandari": [],
                             "model": "verificare deterministă (fiecare număr provine din tabelele ANOFM)"}
    editorial_store.save_draft(article, reason="Știre lunară despre șomaj (cifre ANOFM, calculate automat)")
    return article, True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Știrea lunară despre șomajul din județul Brașov, ca ciornă")
    parser.add_argument("--dry-run", action="store_true", help="afișează articolul, nu scrie nimic")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--month", default=None, help="AAAA-LL; implicit ultima lună salvată")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        article, saved = run(data_dir=args.data_dir, month=args.month, dry_run=args.dry_run)
    except RuntimeError as e:
        log.error("%s", e)
        return 1
    if args.dry_run:
        print(article["title"])
        print(article["excerpt"])
        print(article["content"])
    log.info("Șomaj %s: %s", article["id"], "ciornă salvată" if saved else "nesalvat")
    return 0


if __name__ == "__main__":
    sys.exit(main())
