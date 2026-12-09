"""Autorizații de construire: parsare, protecția datelor personale, colectare, pagini.

Run: python -m pytest tests/test_autorizatii.py -q
Fără rețea: sursele sunt înlocuite cu un client fals; numele persoanelor din teste sunt inventate.
"""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from flask import Flask  # noqa: E402

from sources import autorizatii as A  # noqa: E402
from sources.constructii import parsers as P  # noqa: E402
from sources.constructii.privacy import (COMPANY, PRIVATE, scrub_text, split_beneficiary,  # noqa: E402
                                         strip_house_number)
from sources.http import FetchError  # noqa: E402
from web import autorizatii as web_ac  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 9, 6, 0)

FAGARAS_LIST = """
<div class="col-12"><div class="row"><div class="col-2">Nr./Data</div><div class="col-3">Solicitant</div><div class="col-5">Adresa</div><div class="col-1"></div></div></div>
<div class="col-12"><div class="row">
  <div class="col-2">21/27.05.2026</div><div class="col-3">SC Exemplu Construct SRL</div>
  <div class="col-5">str. Negoiu nr. 2 birou 2, Făgăraș<br /></div>
  <div class="col-1 detalii"><a href="https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9538">Detalii </a></div>
</div></div>
<div class="col-12"><div class="row">
  <div class="col-2">20/04.05.2026</div><div class="col-3">Testescu Ionel si Maria</div>
  <div class="col-5">str. Florilor, nr. 113, Făgăraș</div>
  <div class="col-1 detalii"><a href="https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9482">Detalii </a></div>
</div></div>
<div class="col-12"><div class="row">
  <div class="col-2">10/20.20.2026</div><div class="col-3">Probă Vasile</div>
  <div class="col-5">Șoseaua Combinatului nr. 6C, Făgăraș</div>
  <div class="col-1 detalii"><a href="https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9038">Detalii </a></div>
</div></div>
"""

FAGARAS_DETAIL = """
<div class="titlu_pagina "><h3>Autorizaţia de construcţie nr. {nr}</h3></div>
<div class="row">
<div class="autorizatii col-3"><strong>Solicitant:</strong></div><div class="col-9 autorizatii"><strong>X</strong></div><hr>
<div class="autorizatii col-3"><strong>Obiectul construcţiei:</strong></div><div class="col-9 autorizatii">{obj}<br /></div><hr>
<div class="autorizatii col-3"><strong>Valoarea autorizaţiei:</strong></div><div class="col-9 autorizatii"> {val}</div><hr>
<div class="autorizatii col-3"><strong>Regim de înălțime:</strong></div><div class="col-9 autorizatii"> -</div>
</div>
"""

VICTORIA_LIST = """
<div class="col-md-12"><div class="row"><div class="col-md-2">Nr./Data</div><div class="col-md-3">Scopul</div>
<div class="col-md-3">Benificiar</div><div class="col-md-3">Adresa lucrării</div><div class="col-md-1 ">Nr. CF</div></div></div>
<div class="col-md-12"><div class="row">
  <div class="col-md-2">05/28.05.2026</div><div class="col-md-3">CONSTRUIRE SPAȚIU COMERCIAL + DEPOZIT + BIROURI</div>
  <div class="col-md-3">SC EXEMPLU SON SRL-INVENTATU FLORIAN</div>
  <div class="col-md-3">judetul Brasov, orasul Victoria, strada Oltului, nr. 42 A</div><div class="col-md-1">CF-101363</div>
</div></div>
<div class="col-md-12"><div class="row">
  <div class="col-md-2">02/20.02.2026</div><div class="col-md-3">CONSTRUIRE LOCUINȚĂ PARTICULARĂ ȘI ÎMPREJMUIRE</div>
  <div class="col-md-3">FICTIV IRINEL</div>
  <div class="col-md-3">judetul Brasov, orasul Victoria, strada Octavian Paler, nr. 5</div><div class="col-md-1">CF-101163</div>
</div></div>
<div class="col-md-12"><div class="row">
  <div class="col-md-2">06/02.06.2026</div><div class="col-md-3">Reabilitare termică, Bloc nr.26, str. Viitorului</div>
  <div class="col-md-3">ORASUL VICTORIA PRIN PRIMAR NUMEINVENTAT ANA</div>
  <div class="col-md-3">judetul Brasov, orasul Victoria, strada Viitorului, nr. 26</div><div class="col-md-1">CF-100275</div>
</div></div>
"""

PREDEAL_PAGE = """<a href="https://primaria-predeal.ro/wp-content/uploads/URBANISM/AUTORIZATII-CONSTRUCTIE/ACE2026b.xlsx">Autorizatii de constructie eliberate 2026</a>
<a href="https://primaria-predeal.ro/wp-content/uploads/URBANISM/AUTORIZATII-CONSTRUCTIE/ACE2024C.ods">Autorizatii de constructie eliberate 2024</a>"""

ZARNESTI_PAGE = """<a href="https://www.primaria-zarnesti.ro/wp-content/uploads/2026/09/AUTORIZATII-DE-CONSTRUIRE-IULIE-2026-1.pdf">AUTORIZATII DE CONSTRUIRE- IULIE-2026</a>
<a href="https://www.primaria-zarnesti.ro/wp-content/uploads/2020/01/AUTORIZATII-2019.pdf">AUTORIZATII DE CONSTRUIRE 2019</a>"""


def make_xlsx(rows):
    """Un XLSX minim (doar biblioteca standard), cu șiruri inline."""
    import io
    import zipfile
    def cell(ref, v):
        return f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'
    sheet = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
    for i, r in enumerate(rows, 1):
        sheet.append(f'<row r="{i}">' + "".join(cell(f"{chr(65 + j)}{i}", v) for j, v in enumerate(r) if v != "") + "</row>")
    sheet.append("</sheetData></worksheet>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", "".join(sheet))
    return buf.getvalue()


PREDEAL_XLSX = make_xlsx([
    ["Nr. Aut", "Data aut.", "Solicitant", "CF/topo", "adresa lucrare", "denumire lucrare", "durata de valabilitate", "durata de executie", "valoare lucrare"],
    ["1", "46043", "Inventatu Adrian Nicolae", "102512", "Cartierul Tineretului, nr.39", "locuinta , O.S, imprejmuire,", "12", "24", ""],
    ["2", "46062", "SC Exemplu Distribution SRL", "104101", "str.N.Balcescu, nr.17", "desfintare gard existent, construire gard nou", "12", "24", "15000"],
    ["3", "13.01.2020", "Vechi Ion", "", "Predeal", "locuinta veche", "12", "12", ""],
])


def zarnesti_blocks():
    """Blocurile de text ale unei pagini PDF (cum le dă pdftotext -bbox-layout)."""
    def b(x0, y0, x1, y1, text):
        return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "text": text}
    return [[
        b(244, 87, 491, 101, "AUTORIZAȚII DE CONSTRUIRE - IULIE 2026"),
        b(56, 139, 116, 183, "Nr. autorizație de construire/Data eliberării"),
        b(186, 173, 260, 183, "Denumire investiție"), b(333, 173, 400, 183, "Nr. C.F / Nr. cad."),
        b(464, 173, 508, 184, "Beneficiar"), b(574, 162, 611, 183, "Adresa investiției"),
        b(637, 165, 686, 183, "Valabilitate/ termen de execuție"),
        b(60, 207, 113, 217, "83/01.07.2026"), b(184, 207, 262, 217, "Deviere conductă gaz"),
        b(336, 207, 397, 217, "Domeniul public"), b(424, 200, 546, 224, "S.C. Exemplu Com SRL pentru Inventat Dorel"),
        b(568, 201, 617, 223, "Zărnești, str. Mare, nr. 341"), b(637, 207, 686, 217, "12 luni/2 luni"),
        b(60, 261, 113, 271, "84/10.07.2026"), b(169, 261, 277, 271, "Locuință P+M și împrejmuire"),
        b(329, 255, 402, 277, "Nr. CF 1189232/Nr. Cad 118923"), b(423, 260, 549, 271, "Fictiv Daniel, Fictiv Andreea"),
        b(567, 255, 619, 277, "Zărnești, str. Râului. Nr. 81"), b(634, 261, 688, 271, "12 luni/24 luni"),
    ]]


class PrivacyTest(unittest.TestCase):
    def test_companies_and_institutions_kept(self):
        self.assertEqual(split_beneficiary("SC Exemplu prin Făgăraș SRL"), ("SC Exemplu prin Făgăraș SRL", COMPANY))
        self.assertEqual(split_beneficiary("Orasul Predeal"), ("Orasul Predeal", COMPANY))
        self.assertEqual(split_beneficiary("Parohia Ortodoxă Sânpetru")[1], COMPANY)

    def test_private_persons_dropped(self):
        for raw in ("Testescu Ionel si Maria", "FICTIV IRINEL", "Inventat Ion PFA", "LOCATARI BL 1 STR G COSBUC",
                    "Fictiv Silviu și Fictiv-Lupu Teodora-Ioana"):
            self.assertEqual(split_beneficiary(raw), (None, PRIVATE), raw)

    def test_mixed_entries_keep_only_the_company(self):
        cases = {
            "SC EXEMPLU SON SRL-INVENTATU FLORIAN": "SC EXEMPLU SON SRL",
            "INVENTATU MARIUS - SC EXEMPLU SRL": "SC EXEMPLU SRL",
            "ORASUL VICTORIA PRIN PRIMAR NUMEINVENTAT ANA": "ORASUL VICTORIA",
            "S.C. Exemplu Com SRL pentru Inventat Dorel": "S.C. Exemplu Com SRL",
            "Fictiva Cristina pentru Exemplu Energy Two SRL": "Exemplu Energy Two SRL",
            "Engie Romania Inventatu Marius": "Engie Romania",
            "Exemplu SRL Popescu": "Exemplu SRL",
        }
        for raw, expected in cases.items():
            self.assertEqual(split_beneficiary(raw), (expected, COMPANY), raw)

    def test_house_numbers_and_land_registry_removed(self):
        self.assertEqual(strip_house_number("str. Florilor, nr. 113, Făgăraș"), "str. Florilor, Făgăraș")
        self.assertEqual(strip_house_number("Cartierul Tineretului, nr.39"), "Cartierul Tineretului")
        self.assertEqual(strip_house_number("str. Avram Iancu 66"), "str. Avram Iancu")
        self.assertNotIn("100046", scrub_text("Acces bloc, CF-100046"))


class ParserTest(unittest.TestCase):
    def test_nr_date(self):
        self.assertEqual(P.parse_nr_date("21/27.05.2026"), ("21", date(2026, 5, 27)))
        self.assertEqual(P.parse_nr_date("13 / 03.03.02026"), ("13", date(2026, 3, 3)))
        self.assertEqual(P.parse_nr_date("10/20.20.2026"), ("10", None))  # dată invalidă -> null
        self.assertEqual(P.parse_nr_date("17-26.11.2025"), ("17", date(2025, 11, 26)))
        self.assertEqual(P.year_in("10/20.20.2026"), 2026)

    def test_excel_dates_and_values(self):
        self.assertEqual(P.excel_date("46043"), date(2026, 1, 21))
        self.assertEqual(P.excel_date("13.01.2026"), date(2026, 1, 13))
        self.assertEqual(P.parse_value("924.587,00"), 924587.0)
        self.assertEqual(P.parse_value("47998"), 47998.0)
        self.assertIsNone(P.parse_value("-"))

    def test_fagaras(self):
        rows, _ = P.fagaras_list(FAGARAS_LIST, "https://www.primaria-fagaras.ro/")
        self.assertEqual([r["number"] for r in rows], ["21", "20", "10"])
        self.assertEqual(rows[0]["address_kind"], "solicitant")
        det = P.fagaras_detail(FAGARAS_DETAIL.format(nr="21/27.05.2026", obj="extindere locuință Sp+P", val="924.587,00"))
        self.assertEqual(det["object"], "extindere locuință Sp+P")
        self.assertEqual(det["value"], 924587.0)

    def test_victoria(self):
        rows = P.victoria_list(VICTORIA_LIST, "https://primariavictoria.ro/x")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["object"], "CONSTRUIRE SPAȚIU COMERCIAL + DEPOZIT + BIROURI")

    def test_xlsx_skips_applicant_address_and_other_years(self):
        from sources.xlsx import read_sheets
        rows = P.xlsx_rows(read_sheets(PREDEAL_XLSX), "u", year=2026)
        self.assertEqual([r["number"] for r in rows], ["1", "2"])
        self.assertEqual(rows[0]["address"], "Cartierul Tineretului, nr.39")
        self.assertEqual(rows[1]["value"], 15000.0)
        self.assertTrue(all("102512" not in json.dumps(r, default=str) for r in rows))  # CF/topo nu se citește

    def test_pdf_table(self):
        rows = P.pdf_table_rows(zarnesti_blocks(), "u")
        self.assertEqual([r["number"] for r in rows], ["83", "84"])
        self.assertEqual(rows[0]["object"], "Deviere conductă gaz")
        self.assertEqual(rows[1]["beneficiary"], "Fictiv Daniel, Fictiv Andreea")
        self.assertEqual(rows[1]["address"], "Zărnești, str. Râului. Nr. 81")


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.requests_made = 0
        self.urls = []

    def request_bytes(self, url, **_kw):
        self.requests_made += 1
        self.urls.append(url)
        if url not in self.pages:
            raise FetchError(f"HTTP 404 pentru {url}")
        v = self.pages[url]
        return v if isinstance(v, bytes) else v.encode("utf-8")


def fake_pages():
    f = A.SOURCES["fagaras"]["url"]
    pages = {
        f: FAGARAS_LIST, f + "/P20": "", f + "/P40": "",
        "https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9538":
            FAGARAS_DETAIL.format(nr="21/27.05.2026", obj="construire hală depozitare P+1", val="924.587,00"),
        "https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9482":
            FAGARAS_DETAIL.format(nr="20/04.05.2026", obj="construire locuință P+1, beneficiar Testescu Ionel", val="-"),
        "https://www.primaria-fagaras.ro/index.php/primaria/autorizatie/9038":
            FAGARAS_DETAIL.format(nr="10/20.20.2026", obj="extindere locuință", val="-"),
        A.SOURCES["victoria"]["url"]: VICTORIA_LIST, A.SOURCES["victoria"]["url"] + "/P12": "",
        A.SOURCES["predeal"]["url"]: PREDEAL_PAGE,
        "https://primaria-predeal.ro/wp-content/uploads/URBANISM/AUTORIZATII-CONSTRUCTIE/ACE2026b.xlsx": PREDEAL_XLSX,
        A.SOURCES["zarnesti"]["url"]: ZARNESTI_PAGE,
        "https://www.primaria-zarnesti.ro/wp-content/uploads/2026/09/AUTORIZATII-DE-CONSTRUIRE-IULIE-2026-1.pdf": b"%PDF",
    }
    return pages


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self._orig = P.pdf_blocks
        A.P.pdf_blocks = lambda raw, timeout=60: zarnesti_blocks()

    def tearDown(self):
        A.P.pdf_blocks = self._orig
        self.tmp.cleanup()

    def test_collects_all_sources_without_personal_data(self):
        client = FakeClient(fake_pages())
        stats = A.run(data_dir=self.data, client=client, now=NOW)
        self.assertEqual(stats["fagaras"]["total"], 3)
        self.assertEqual(stats["victoria"]["total"], 3)
        self.assertEqual(stats["predeal"]["total"], 2)
        self.assertEqual(stats["zarnesti"]["total"], 2)
        raw = A.store_path(self.data).read_text(encoding="utf-8")
        for secret in ("Testescu", "FICTIV", "Fictiv", "INVENTATU", "Inventat", "NUMEINVENTAT", "Probă Vasile",
                       "101363", "1189232", "102512", "nr. 113", "nr. 5", "Râului. Nr. 81"):
            self.assertNotIn(secret, raw, secret)
        items = json.loads(raw)["items"]
        hala = items["fagaras-9538"]
        self.assertEqual(hala["beneficiary"], "SC Exemplu Construct SRL")
        self.assertEqual(hala["value_lei"], 924587.0)
        self.assertEqual(hala["work_kind"], "Comercial, industrial, birouri")
        house = items["fagaras-9482"]
        self.assertIsNone(house["beneficiary"])
        self.assertEqual(house["beneficiary_type"], "persoană fizică")
        self.assertIsNone(house["address"])  # adresa solicitantului (domiciliul) unei persoane fizice
        self.assertIsNone(items["fagaras-9038"]["date"])  # dată invalidă în registru
        self.assertEqual(items["fagaras-9038"]["year"], 2026)
        vic = items["victoria-2026-2"]
        self.assertEqual(vic["address"], "strada Octavian Paler")
        self.assertEqual(vic["street"], "Octavian Paler")
        self.assertEqual(items["victoria-2026-6"]["beneficiary"], "ORASUL VICTORIA")
        self.assertNotIn("old", [i["number"] for i in items.values()])
        self.assertNotIn("predeal-2020-3", items)  # anii vechi din același fișier nu intră
        self.assertTrue(all(i["source_url"].startswith("http") for i in items.values()))

    def test_second_run_reuses_details_and_pdfs(self):
        A.run(data_dir=self.data, client=FakeClient(fake_pages()), now=NOW)
        client = FakeClient(fake_pages())
        A.run(data_dir=self.data, client=client, now=NOW)
        self.assertFalse([u for u in client.urls if "/autorizatie/" in u or u.endswith(".pdf")])
        store = json.loads(A.store_path(self.data).read_text(encoding="utf-8"))
        self.assertEqual(len(store["items"]), 10)

    def test_future_date_is_dropped(self):
        rec = A.normalize({"number": "76", "date": date(2026, 12, 29), "beneficiary": "", "url": "u"}, "fagaras", NOW)
        self.assertIsNone(rec["date"])
        self.assertEqual(rec["year"], 2026)

    def test_source_failure_keeps_other_sources(self):
        pages = fake_pages()
        del pages[A.SOURCES["victoria"]["url"]]
        stats = A.run(data_dir=self.data, client=FakeClient(pages), now=NOW)
        self.assertIn("eroare", stats["victoria"])
        self.assertEqual(stats["predeal"]["total"], 2)

    def test_classify_and_street(self):
        self.assertEqual(A.classify("Bransament gaze naturale"), "Rețele și branșamente")
        self.assertEqual(A.classify("Construire bloc P+4"), "Locuințe colective")
        self.assertEqual(A.classify("desfiintare locuinta"), "Desființare")
        self.assertEqual(A.street_of("Zărnești, str. Tohănița, fn"), "Tohănița")
        self.assertEqual(A.street_of("Cartierul Tineretului"), "Cartierul Tineretului")


class PagesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        orig = P.pdf_blocks
        A.P.pdf_blocks = lambda raw, timeout=60: zarnesti_blocks()
        try:
            A.run(data_dir=data, client=FakeClient(fake_pages()), now=NOW)
        finally:
            A.P.pdf_blocks = orig
        app = Flask(__name__, template_folder=str(ROOT / "templates"), static_folder=str(ROOT / "static"))
        app.add_template_filter(lambda a: "#", "article_url")
        app.config["AUTORIZATII_STORE"] = str(A.store_path(data))
        web_ac.register(app, {})
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_main_page(self):
        r = self.client.get("/afaceri-brasov/autorizatii-construire")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Ce se construiește în județul Brașov", html)
        self.assertIn("SC Exemplu Construct SRL", html)
        self.assertIn("persoană fizică", html)
        self.assertIn("924.587 lei", html)
        self.assertIn('"@type": "Dataset"', html.replace('"@type":"Dataset"', '"@type": "Dataset"'))
        self.assertIn("kp-chart", html)
        self.assertIn("captcha", html)  # explicăm de ce lipsește Brașovul
        self.assertNotIn("Testescu", html)
        self.assertIn("index, follow", html)
        # cele mai noi întâi
        self.assertLess(html.index("Deviere conductă gaz"), html.index("Construire spațiu comercial"))

    def test_filters(self):
        html = self.client.get("/afaceri-brasov/autorizatii-construire?strada=Octavian+Paler").get_data(as_text=True)
        self.assertIn("1 din 10 autorizații", html)
        self.assertIn("noindex", html)
        html = self.client.get("/afaceri-brasov/autorizatii-construire?beneficiar=firme&tip=Desființare").get_data(as_text=True)
        self.assertIn("Desfintare gard existent", html)
        self.assertNotIn("Locuinta", html)

    def test_locality_pages(self):
        r = self.client.get("/afaceri-brasov/autorizatii-construire/victoria")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Ce se construiește în Victoria", r.get_data(as_text=True))
        self.assertEqual(self.client.get("/afaceri-brasov/autorizatii-construire/nicaieri").status_code, 404)
        self.assertEqual(self.client.get("/afaceri-brasov/autorizatii-construire/Victoria").status_code, 301)

    def test_sitemap_entries(self):
        with self.client.application.app_context():
            locs = [e["loc"] for e in web_ac.sitemap_entries()]
        self.assertIn("https://kronpapir.ro/afaceri-brasov/autorizatii-construire", locs)
        self.assertNotIn("https://kronpapir.ro/afaceri-brasov/autorizatii-construire/victoria", locs)  # sub 5

    def test_monthly_counts(self):
        items = [{"date": "2026-11-03"}, {"date": "2026-11-20"}, {"date": "2025-01-01"}, {"date": None}]
        months = web_ac.monthly_counts(items, months=3, today=date(2026, 12, 9))
        self.assertEqual(months, [("2026-10", 0), ("2026-11", 2), ("2026-12", 0)])


if __name__ == "__main__":
    unittest.main()
