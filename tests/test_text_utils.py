"""utils/text.py: rezumate tăiate curat și „de” după numerale (greșelile găsite pe 12.12.2026 în articolele publicate)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.text import excerpt, fix_de  # noqa: E402


class ExcerptTests(unittest.TestCase):
    def test_not_cut_after_nr(self):
        text = ("<p>Primăria anunță extinderea Grădiniței nr. 26 din Astra cu un etaj, pentru 120 de copii. "
                "Lucrările încep în 2027 și durează doi ani, cu bani din bugetul local și din fonduri europene, "
                "iar copiii vor fi mutați temporar la Grădinița nr. 12, pe strada vecină, cât timp se lucrează.</p>")
        self.assertEqual(excerpt(text), "Primăria anunță extinderea Grădiniței nr. 26 din Astra cu un etaj, pentru 120 de copii.")

    def test_not_cut_inside_number(self):
        text = "Valoarea contractului este de 11.705.000 de lei fără TVA, potrivit anunțului publicat de primărie. " * 3
        self.assertTrue(excerpt(text).endswith("primărie."))

    def test_never_mid_word(self):
        text = "<p>" + "Compania recomandă să nu aruncați uleiul și șervețelele umede în chiuvetă sau în toaletă " * 4 + "</p>"
        out = excerpt(text)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(len(out), 201)
        self.assertIn(out[:-1].split()[-1], text.split())

    def test_short_text_unchanged(self):
        self.assertEqual(excerpt("<h2>X</h2><p>Scurt.</p>"), "Scurt.")


class FixDeTests(unittest.TestCase):
    def test_adds_de(self):
        self.assertEqual(fix_de("peste 11,7 milioane lei"), "peste 11,7 milioane de lei")
        self.assertEqual(fix_de("este de 11.705.000 lei fără TVA"), "este de 11.705.000 de lei fără TVA")
        self.assertEqual(fix_de("70 lei și 300 persoane"), "70 de lei și 300 de persoane")

    def test_leaves_correct_forms(self):
        for t in ["2,5 lei", "101 lei", "19 lei", "25 de oameni", "În 2026 au fost 8 ani.", "1 leu"]:
            self.assertEqual(fix_de(t), t)


if __name__ == "__main__":
    unittest.main()
