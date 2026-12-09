import json

import pytest

from data_pages_app import make_app
from sources import edu_rezultate as er
from web import educatie

BAC_TEXT = """Rezultate bacalaureat - SINTEZĂ SESIUNEA I (toţi candidaţii) 2026
     Judeţ       înscrişi    prezenţi
AB                 1.907        1.869             38               6           404             14                60        1.459         129         151         143         151         223         232         270         158           2       78,1%       82,1%
BV                 3.474        3.399             75               1           563             30               110        2.835         283         282         326         317         401         460         506         260           0       83,4%       82,5%            0,9% BV
Rezultate bacalaureat - SINTEZĂ SESIUNEA I (candidaţi din promoţia curentă) Filiera Teoretică 2026
BV                 1.832        1.825              7               0           118                  4            23           1.707          73          95         125         144         243         340         444         243           0       93,5%       93,9%
Rezultate bacalaureat - SINTEZĂ SESIUNEA I (candidaţi din promoţia curentă) 2026
BV                 3.118        3.090             28               1           364             12                63       2.725         212         255         321         312         400         459         506         999           0       88,2%       86,8%
"""

EN_TEXT = """Situația pe medii la evaluarea națională
     Judeţ   înscrişi   medii
BV                 4.579           4.446              875        228        263        329        349        403        414        483        514        460        128          0    19,7%     5,1%      5,9%      7,4%      7,8%      9,1%      9,3%     10,9%     11,6%     10,3%      2,9%    0,0%   80,3% BV
Rezultatele la limba română
BV                 4.579           4.465       753       239        230       299        338       387        476       480        486       509        261         7    16,9%
"""


def test_bac_dossier_keeps_only_rows_that_add_up():
    rows = er.parse_bac_dossier(BAC_TEXT)
    t = rows["toti"]
    assert (t["inscrisi"], t["prezenti"], t["promovati"], t["rata"], t["rata_an_anterior"]) == (3474, 3399, 2835, 83.4, 82.5)
    assert t["distributie"][-1] == ["10", 0] and sum(n for _, n in t["distributie"]) == 2835
    assert rows["curenta-teoretica"]["promovati"] == 1707
    assert "curenta" not in rows  # suma pe intervale nu dă numărul de promovați (999 în loc de 260)


def test_en_dossier():
    rows = er.parse_en_dossier(EN_TEXT)
    assert rows["media"]["evaluati"] == 4446 and rows["media"]["peste_5"] == 3571 and rows["media"]["rata"] == 80.3
    assert rows["romana"]["evaluati"] == 4465 and "matematica" not in rows


def _csv(tmp_path):
    lines = ["Cod candidat;Judet;Unitate (nume);Unitate (SIIIR);Localitate unitate;Medie;STATUS"]
    for i in range(6):
        lines.append(f"X{i};BRASOV;Colegiul Național „Andrei Şaguna”;0811;Brașov;{6 + i * 0.5:.2f};PROMOVAT")
    lines.append("X7;BRASOV;Colegiul Național „Andrei Şaguna”;0811;Brașov;;NEPREZENTAT")
    lines.append("X8;BRASOV;Colegiul Național „Andrei Şaguna”;0811;Brașov;4,50;RESPINS")
    for i in range(3):
        lines.append(f"Y{i};BRASOV;Liceul Mic;0899;Zărnești;7,00;PROMOVAT")
    lines.append("Z1;CLUJ;Liceul din Cluj;1200;Cluj-Napoca;9,00;PROMOVAT")
    p = tmp_path / "bac.csv"
    p.write_text("\n".join(lines), encoding="utf-8")
    return p


def test_csv_aggregates_per_school_and_suppresses_small_ones(tmp_path):
    data = er.run_csv("bac", 2026, _csv(tmp_path), source_url="https://data.gov.ro/x", data_dir=tmp_path)
    big, small = data["schools"]
    assert big["name"] == "Colegiul Național „Andrei Șaguna”" and big["slug"] == "colegiul-national-andrei-saguna"
    assert (big["inscrisi"], big["prezenti"], big["absenti"], big["promovati"], big["respinsi"]) == (8, 7, 1, 6, 1)
    assert big["rata"] == 85.7 and big["medie"] == 6.86 and not big["suppressed"]
    assert small["suppressed"] and small["prezenti"] is None and small["rata"] is None
    assert data["county"]["prezenti"] == 10 and data["suppressed"] == 1
    saved = (tmp_path / "educatie" / "bac" / "2026.json").read_text(encoding="utf-8")
    assert "X1" not in saved and "Cluj" not in saved  # nici coduri de candidat, nici alte județe


def test_csv_missing_columns(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("a;b\n1;2\n", encoding="utf-8")
    with pytest.raises(ValueError):
        er.run_csv("bac", 2026, p, data_dir=tmp_path)


def test_en_status_from_average():
    cols = {"status": None, "average": "m"}
    assert er._status("en", {"m": "4,99"}, cols)[0] == "respins"
    assert er._status("en", {"m": "5"}, cols)[0] == "promovat"
    assert er._status("en", {"m": ""}, cols)[0] == "absent"


def test_pages_404_without_data_and_render_with_data(tmp_path):
    app = make_app(educatie.register, EDU_DIR=str(tmp_path / "educatie"))
    client = app.test_client()
    assert client.get("/educatie-brasov/bac").status_code == 404
    assert client.get("/educatie-brasov/evaluare-nationala").status_code == 404
    er.run_csv("bac", 2026, _csv(tmp_path), data_dir=tmp_path)
    folder = tmp_path / "educatie" / "bac"
    (folder / "judet-2026.json").write_text(json.dumps(
        {"exam": "bac", "year": 2026, "source_url": "https://edu.ro/x.pdf", "tables": er.parse_bac_dossier(BAC_TEXT)},
        ensure_ascii=False), encoding="utf-8")
    html = client.get("/educatie-brasov/bac").get_data(as_text=True)
    assert "83,4%" in html and "Andrei Șaguna" in html and "sub 5 candidați" in html and '"@type": "Dataset"' in html
    school = client.get("/educatie-brasov/bac/colegiul-national-andrei-saguna")
    assert school.status_code == 200 and "85,7%" in school.get_data(as_text=True)
    assert client.get("/educatie-brasov/bac/liceul-mic").status_code == 404  # sub pragul de 5 candidați
    assert client.get("/educatie-brasov/evaluare-nationala").status_code == 404
