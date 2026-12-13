"""Șomajul lunar ANOFM: citirea PDF-urilor (sources/anofm_somaj.py) și știrea (reports/somaj_report.py).

Run: python -m pytest tests/test_somaj.py -q
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('FLASK_SECRET_KEY', 'fake-test-secret')

from editorial import store as editorial_store  # noqa: E402
from reports import somaj_report as rep  # noqa: E402
from sources import anofm_somaj as src  # noqa: E402

# Fragmente din PDF-urile ANOFM pentru octombrie 2026, cum le dă pdftotext -layout.
LOCALITIES_TXT = """\
                    Situatia somerilor inregistrati pe judete si localitati, la 31.10.2026
Tara                tara           tara                                        0             0    271.763       132.638
BOTOSANI            judet          BOTOSANI                                    7             0          9999          4000
BRASOV     judet   BRASOV               8       0   8020       3788
BRASOV     URBAN   MUNICIPIUL BRASOV    8   40198    856        507
BRASOV     URBAN   MUNICIPIUL FAGARAS   8   40278    416        199
BRASOV     URBAN   ORAS RASNOV          8   40367    154         80
BRASOV     RURAL   RACOS                8   41267    307        150
BRASOV     RURAL   TICUSU               8   42485     12          5
BRASOV     RURAL   NECUNOSCUT           8   99999     -          -
"""

TABLES_TXT = """\
                         Numărul total de şomeri înregistraţi şi rata şomajului pe ţară şi pe judeţe la data de
ALBA                         6.432            3.268             1.756            4.676         4,25           4,85            3,76
BRASOV                       8.020            3.788             1.255            6.765         3,10           3,34            2,92
CARAȘ-SEVERIN                3.395            1.584             1.199            2.196         3,81           4,21            3,51
COVASNA                      5.610            2.830               944            4.666         7,07           8,16            6,23
MUN. BUC.                    6.405            3.958             2.947            3.458         0,42           0,53            0,32
PRAHOVA                      6.603            3.612             2.797            3.806         2,52           3,28            1,96
                            271.763          132.638            62.222          209.541         3,41              3,69          3,18

* CALCULATA CU POPULATIA ACTIVA CIVILA
ALBA                         1.111            1.111             1.111            1.111         9,99           9,99            9,99
BRASOV                     8.020        3.788           1.255       763              1.141           704           114          59               6.765         3.025             3,10
"""


def month(key, total, places, paid=1000, unpaid=None, from_work=None, rates=None):
    return {"month": key, "page_url": f"https://www.anofm.ro/{key}/",
            "brasov": {"total": total, "women": total // 2, "rate": 3.1, "paid": paid,
                       "unpaid": total - paid if unpaid is None else unpaid, "paid_from_work": from_work},
            "national": {"total": 271763, "rate": 3.41},
            "county_rates": rates or {"BRASOV": 3.1, "PRAHOVA": 2.52, "COVASNA": 7.07, "MUN. BUC.": 0.42, "ALBA": 4.25},
            "localities": [{"name": n, "kind": "comună", "siruta": str(i), "total": t, "women": 0}
                           for i, (n, t) in enumerate(places)]}


class ParseTest(unittest.TestCase):
    def test_localities_and_county_total(self):
        total, places = src.parse_localities(LOCALITIES_TXT)
        self.assertEqual(total, {"total": 8020, "women": 3788})
        names = {p["name"]: p for p in places}
        self.assertEqual(names["Brașov"]["total"], 856)
        self.assertEqual(names["Brașov"]["kind"], "municipiu")
        self.assertEqual(names["Râșnov"]["kind"], "oraș")
        self.assertIn("Racoș", names)
        self.assertIn("Ticușu", names)            # din lista suplimentară
        self.assertEqual(names["Necunoscut"]["total"], 0)  # „-” = 0; nume fără diacritice ghicite

    def test_localities_without_brasov_fail(self):
        with self.assertRaises(ValueError):
            src.parse_localities("ALBA judet ALBA 1 0 6432 3268\n")

    def test_county_table_stops_after_first_table(self):
        counties, national = src.parse_counties(TABLES_TXT)
        self.assertEqual(counties["BRASOV"]["total"], 8020)
        self.assertEqual(counties["BRASOV"]["rate"], 3.10)
        self.assertEqual(counties["CARAS-SEVERIN"]["rate"], 3.81)
        self.assertEqual(counties["ALBA"]["rate"], 4.25)   # nu valoarea din tabelul de după notă
        self.assertEqual(national["total"], 271763)
        self.assertEqual(national["rate"], 3.41)

    def test_paid_breakdown(self):
        self.assertEqual(src.parse_paid(TABLES_TXT), {"paid_from_work": 1141, "paid_graduates": 114})

    def test_build_month_checks_both_pdfs_agree(self):
        m = src.build_month("2026-10", "u", {}, LOCALITIES_TXT, TABLES_TXT)
        self.assertEqual(m["brasov"]["paid"], 1255)
        self.assertEqual(m["brasov"]["paid_from_work"], 1141)
        with self.assertRaises(ValueError):
            src.build_month("2026-10", "u", {}, LOCALITIES_TXT.replace("8020", "8021"), TABLES_TXT)

    def test_discovery(self):
        html = ('<a href="https://www.anofm.ro/situatia-statistica-a-somajului-la-31-octombrie-2026/">x</a>'
                '<a href="https://www.anofm.ro/situatia-statistica-a-somajului-la-30-septembrie-2026/">x</a>')
        self.assertEqual(sorted(src.month_posts(html)), ["2026-09", "2026-10"])
        pdfs = src.month_pdfs('<a href="https://www.anofm.ro/wp-content/uploads/2026/11/someri-localitati-octombrie-2026.pdf">'
                              '<a href="https://www.anofm.ro/wp-content/uploads/2026/11/tabele-somaj-octombrie-2026.pdf">'
                              '<a href="https://www.anofm.ro/wp-content/uploads/2026/11/someri-pe-medii-octombrie-2026.pdf">')
        self.assertTrue(pdfs["localitati"].endswith("localitati-octombrie-2026.pdf"))
        self.assertTrue(pdfs["tabele"].endswith("tabele-somaj-octombrie-2026.pdf"))


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.cur = month("2026-10", 8020, [("Racoș", 307), ("Brașov", 856), ("Bod", 28)],
                         paid=1255, from_work=1141)
        self.prev = month("2026-09", 7235, [("Racoș", 210), ("Brașov", 780), ("Bod", 40)],
                          paid=1231, from_work=1100)
        self.year_ago = month("2025-10", 7126, [])

    def test_month_arithmetic(self):
        self.assertEqual(rep.prev_key("2026-01", months=1), "2025-12")
        self.assertEqual(rep.prev_key("2026-10", years=1), "2025-10")

    def test_rank_excludes_bucharest(self):
        self.assertEqual(rep.county_rank(self.cur["county_rates"]), (2, 4))

    def test_article_numbers_and_verification(self):
        s = rep.compute(self.cur, self.prev, self.year_ago)
        self.assertEqual(s["prev"]["diff"], 785)
        self.assertEqual([x["name"] for x in s["up"]], ["Racoș", "Brașov"])
        self.assertEqual([x["name"] for x in s["down"]], ["Bod"])
        a = rep.render(s, self.cur["page_url"])
        self.assertEqual(a["title"], "Șomajul în județul Brașov, octombrie 2026: 785 de șomeri în plus într-o lună")
        self.assertIn("8.020 de șomeri", a["content"])
        self.assertIn("+10,9%", a["content"])
        self.assertIn("sub media națională de 3,41%", a["content"])
        self.assertIn("cu 761 mai mulți șomeri fără indemnizație", a["content"])
        self.assertIn("aproape în întregime", a["content"])
        self.assertIn("cu 41 mai mare", a["content"])
        self.assertEqual(rep.verify(a, s), [])

    def test_invented_number_is_caught(self):
        s = rep.compute(self.cur, self.prev)
        a = rep.render(s, self.cur["page_url"])
        a["content"] += "<p>Au fost concediați 4.321 de oameni.</p>"
        self.assertEqual(rep.verify(a, s), ["4.321"])

    def test_decrease_and_no_previous_month(self):
        s = rep.compute(self.prev, self.cur)
        self.assertIn("mai puțini într-o lună", rep.render(s, "u")["title"])
        lone = rep.render(rep.compute(self.cur), "u")
        self.assertIn("8.020 de șomeri înregistrați", lone["title"])
        self.assertNotIn("Unde s-a schimbat", lone["content"])

    def test_run_saves_draft_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for m in (self.cur, self.prev, self.year_ago):
                src.write_month(root, m)
            drafts, processed = root / "drafts", root / "processed"
            with mock.patch.object(editorial_store, "DRAFTS_DIR", drafts), \
                    mock.patch.object(editorial_store, "PROCESSED_DIR", processed):
                article, saved = rep.run(data_dir=root)
                self.assertTrue(saved)
                stored = json.loads((drafts / "somaj-brasov-2026-10.json").read_text(encoding="utf-8"))
                self.assertEqual(stored["status"], "draft")
                self.assertEqual(stored["source_type"], "date_oficiale")
                _, again = rep.run(data_dir=root)
                self.assertFalse(again)


if __name__ == "__main__":
    unittest.main()
