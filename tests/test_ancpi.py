import json

import pytest

from data_pages_app import make_app
from reports import ancpi_report
from sources import ancpi
from web import charts, imobiliare

RELEASE = """<html><body><nav>Media</nav><main>
<span>Comunicat de presă</span><time>5 decembrie 2026</time>
<h1>Tranzacțiile imobiliare din noiembrie 2026</h1>
<p>În luna noiembrie 2026, la nivelul întregii țări, au fost vândute 45.268 de imobile, cu 10.419 mai puține față de luna octombrie. Numărul caselor, terenurilor și apartamentelor care au făcut obiectul tranzacțiilor în luna noiembrie este cu 4.791 mai mic față de perioada similară a anului 2025, când au fost vândute 50.059 de imobile.</p>
<p>Cele mai multe vânzări de imobile au fost înregistrate în București – 9.212, Ilfov – 2.694 și Timiș – 2.204. Județele cu cele mai puține imobile vândute sunt Teleorman – 55, Maramureş – 189 și Vrancea – 207.</p>
<p>În ceea ce privește reședințele de județ, cele mai multe tranzacții imobiliare au avut loc în Cluj-Napoca – 808, Timișoara – 788 și Brașov – 695, iar cele mai puține, în Alexandria – 10, Sfântu Gheorghe – 43 și Călărași – 44.</p>
<p>În luna noiembrie, au fost înregistrate 635 de operațiuni de înscriere și recepție a bunurilor viitoare. Cele mai multe cereri de înscriere și recepție a bunurilor viitoare au fost înregistrate în București – 108, Ilfov – 97 și Timiș – 75.</p>
<p>Numărul ipotecilor, la nivel național, a fost de 27.790, cu 6.043 mai mic față de noiembrie 2025. Cele mai multe operațiuni de acest gen au fost înregistrate în București – 5.376, Dolj – 4.409 și Timiș – 1.748. La polul opus se află județele Covasna – 57, Gorj – 72 și Sălaj – 88.</p>
<p>Județele în care au fost vândute cele mai multe terenuri agricole, în noiembrie 2026, sunt Dolj – 647, Timiș – 493 și Buzău – 455.</p>
<h2>Relații cu presa</h2><p>comunicare@ancpi.ro</p></main></body></html>"""


def test_parse_release_copies_published_numbers():
    d = ancpi.parse_release(RELEASE, "https://www.ancpi.ro/media/tranzactii-imobiliare-noiembrie-2026/")
    assert d["period"] == "2026-11" and d["published"] == "2026-12-05"
    assert d["national"] == {"vanzari": 45268, "vanzari_diff_luna": -10419, "vanzari_diff_an": -4791,
                             "vanzari_an_anterior": 50059, "ipoteci": 27790, "ipoteci_diff_an": -6043,
                             "bunuri_viitoare": 635, "vanzari_an_total": None}
    assert d["lists"]["resedinte_top"] == [["Cluj-Napoca", 808], ["Timișoara", 788], ["Brașov", 695]]
    assert d["lists"]["resedinte_bottom"][1] == ["Sfântu Gheorghe", 43]
    assert d["lists"]["vanzari_bottom"][1] == ["Maramureș", 189]  # sedila -> virgulă
    assert d["lists"]["ipoteci_bottom"] == [["Covasna", 57], ["Gorj", 72], ["Sălaj", 88]]
    assert d["lists"]["agricol_top"][0] == ["Dolj", 647]
    # Brașovul e doar în lista reședințelor: județul rămâne necunoscut, nu zero
    assert d["brasov"] == {"judet_vanzari": None, "municipiu_vanzari": 695, "judet_ipoteci": None,
                           "judet_agricol": None, "judet_bunuri_viitoare": None}


def test_parse_release_rejects_other_pages():
    with pytest.raises(ValueError):
        ancpi.parse_release("<html><p>Altceva</p></html>")


def test_release_urls_from_sitemap():
    xml = ("<urlset><url><loc>https://www.ancpi.ro/media/tranzactii-imobiliare-mai-2026/</loc></url>"
           "<url><loc>https://www.ancpi.ro/media/tranzactii-imobiliare-decembrie-2025/</loc></url>"
           "<url><loc>https://www.ancpi.ro/media/alt-comunicat/</loc></url></urlset>")
    assert [p for p, _ in ancpi.release_urls(xml)] == ["2025-12", "2026-05"]


def _hist():
    nov = ancpi.parse_release(RELEASE, "https://www.ancpi.ro/media/tranzactii-imobiliare-noiembrie-2026/")
    may = json.loads(json.dumps(nov))
    may.update(period="2026-05", source_url="https://www.ancpi.ro/media/tranzactii-imobiliare-mai-2026/")
    may["national"]["vanzari"] = 50314
    may["brasov"]["municipiu_vanzari"] = 902
    apr = json.loads(json.dumps(may))
    apr.update(period="2026-04")
    apr["brasov"]["municipiu_vanzari"] = 1024
    return {"2026-04": apr, "2026-05": may, "2026-11": nov}


def test_report_numbers_all_come_from_ancpi():
    hist = _hist()
    art = ancpi_report.render(hist)
    assert ancpi_report.verify(art, hist) == []
    assert "695 de imobile" in art["title"] and art["source_type"] == "date_oficiale"
    assert "1.024" in art["content"]
    art["content"] += "<p>Prețul mediu a fost de 2.345 de euro.</p>"
    assert ancpi_report.verify(art, hist) == ["2.345"]


def test_report_skipped_without_brasov_figure():
    hist = _hist()
    for k in hist["2026-11"]["brasov"]:
        hist["2026-11"]["brasov"][k] = None
    with pytest.raises(ancpi_report.NoLocalData):
        ancpi_report.render(hist)


def test_fill_months_and_gaps_in_chart():
    pts = charts.fill_months([("2026-04", 5), ("2026-07", 7)])
    assert pts == [("2026-04", 5), ("2026-05", None), ("2026-06", None), ("2026-07", 7)]
    svg = str(charts.monthly_bars([("2026-04", 5), ("2026-07", 7)], "t", "d", keep_gaps=True))
    assert svg.count("n/d") == 2 and svg.count("<rect") == 2


def test_page_renders_and_shows_missing_as_dash(tmp_path):
    (tmp_path / "history.json").write_text(json.dumps(_hist(), ensure_ascii=False), encoding="utf-8")
    app = make_app(imobiliare.register, ANCPI_DIR=str(tmp_path))
    html = app.test_client().get(imobiliare.PATH).get_data(as_text=True)
    assert "695" in html and "noiembrie 2026" in html and '"@type": "Dataset"' in html
    assert "Vânzări, județul Brașov" in html and "<td class=\"n\">–</td>" in html


def test_page_without_data(tmp_path):
    app = make_app(imobiliare.register, ANCPI_DIR=str(tmp_path))
    r = app.test_client().get(imobiliare.PATH)
    assert r.status_code == 200 and "nu sunt încă disponibile" in r.get_data(as_text=True)
