import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import parse_statements as ps  # noqa: E402

COVER = "Verordnungspaket Umwelt\n\n                                                   1 / 9\n"
TOC = """Inhaltsverzeichnis
1. Stellungnahmen Kantone ............................................................ 3
         Kanton Aargau ................................................................. 3
2. Stellungnahmen In der Bundesversammlung vertretene politische Parteien / partis
politiques représentés à l'Assemblée fédérale ..................................... 5
         Schweizerische Volkspartei SVP / Union Démocratique du Centre UDC / Unione Democratica di Centro UDC ...
         5
         Verein mit einem
         langen Namen ......................................................................... 7

                                                   2 / 9
"""
AARGAU_1 = """1. Stellungnahmen Kantone
Kanton Aargau
Rückmeldung zum 1.Erlass: Verordnung über die Vermeidung und die Entsorgung von Abfällen
(Abfallverordnung, VVEA)
Erlass Nr.1 Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage    Eher Zustimmung
Begründung:                      Wir begrüssen die Vorlage,
                                 mit Vorbehalten.
Erlass Nr.1 Detaillierte Stellungnahme
Titel                            Art. 12 Allgemeine Verwertungspflicht
Akzeptanz                        Zustimmung mit Anpassung
Gegenvorschlag                   Abs. 2 streichen
Begründung                       Zu weit gehend.
Titel                            Art. 34 Betrieb
Akzeptanz                        Zustimmung
Gegenvorschlag                   --
Begründung                       --

                                                   3 / 9
"""
AARGAU_2 = """Rückmeldung zum 2.Erlass: Verordnung über Verpackungen (Verpackungsverordnung, VerpV)
Erlass Nr.2 Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage    Keine Rückmeldung
Begründung:                      --
Erlass Nr.2 Detaillierte Stellungnahme
Titel                            Art. 4 Subsidiäre Rücknahmepflicht
Akzeptanz                        Ablehnung
Gegenvorschlag                   --
Begründung                       Siehe Carbotech-Bericht.
Anhang: Stellungnahme_AG.pdf

                                                   4 / 9
"""
IMAGE = "\n                                                   5 / 9\n"
PAGES = [COVER, TOC, AARGAU_1, AARGAU_2, IMAGE, "x", "x", "x", "x"]


def test_table_of_contents_joins_wrapped_entries_and_page_numbers():
    toc = ps.table_of_contents(PAGES)
    assert [(s["name"], s["first_page"], s["last_page"]) for s in toc] == [
        ("Kanton Aargau", 3, 4),
        ("Schweizerische Volkspartei SVP / Union Démocratique du Centre UDC / Unione Democratica di Centro UDC", 5, 6),
        ("Verein mit einem langen Namen", 7, 9),
    ]
    assert toc[0]["category"] == "1. Stellungnahmen Kantone"
    assert toc[1]["category"].startswith("2. Stellungnahmen In der Bundesversammlung vertretene politische Parteien / partis politiques")


def test_parse_statement_reads_overall_and_article_answers():
    st = ps.parse_statement(PAGES[2:5])
    vvea, verpv = st["acts"]["1"], st["acts"]["2"]
    assert vvea["title"].endswith("Abfällen (Abfallverordnung, VVEA)")
    assert vvea["overall"] == "Eher Zustimmung"
    assert vvea["reason"] == "Wir begrüssen die Vorlage, mit Vorbehalten."
    assert vvea["articles"] == [
        {"title": "Art. 12 Allgemeine Verwertungspflicht", "stance": "Zustimmung mit Anpassung",
         "counter_proposal": "Abs. 2 streichen", "reason": "Zu weit gehend."},
        {"title": "Art. 34 Betrieb", "stance": "Zustimmung", "counter_proposal": None, "reason": None},
    ]
    assert verpv["title"] == "Verordnung über Verpackungen (Verpackungsverordnung, VerpV)"
    assert (verpv["overall"], verpv["reason"]) == ("Keine Rückmeldung", None)
    assert verpv["articles"][0]["stance"] == "Ablehnung"
    assert st["attachments"] == ["Stellungnahme_AG.pdf"]
    assert st["image_pages"] == 1


def test_search_finds_terms_in_reasons():
    data = {"senders": [{"name": "Kanton Aargau", **ps.parse_statement(PAGES[2:5])}]}
    hits = ps.search(data, "carbotech")
    assert [(h[0], h[1]) for h in hits] == [("Kanton Aargau", "act 2, Art. 4 Subsidiäre Rücknahmepflicht")]


def test_check_complete_rejects_cut_off_downloads(tmp_path):
    import pytest
    pdf = tmp_path / "s.pdf"
    pdf.write_bytes(b"%PDF-1.4\n...\n%%EOF\n")
    ps.check_complete(pdf, pdf.stat().st_size)
    with pytest.raises(OSError):
        ps.check_complete(pdf, 999)
    pdf.write_bytes(b"%PDF-1.4\n" + b"2" * 2000)
    with pytest.raises(OSError):
        ps.check_complete(pdf)
