import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import parse_statements as ps  # noqa: E402

# Raw (content-order) text as pdftotext -raw gives it; two generator versions differ in where the
# act number of "Erlass Nr." sits and in the footer.
AARGAU_1 = """3 / 9
Kanton Aargau
Rückmeldung zum 1.Erlass: Verordnung über die Vermeidung und die Entsorgung von Abfällen
(Abfallverordnung, VVEA)
Erlass Nr. Generelle Stellungnahme
1
Rückmeldung zur Gesamtvorlage Eher Zustimmung
Begründung: Wir begrüssen die Vorlage,
mit Vorbehalten.
Erlass Nr. Detaillierte Stellungnahme
1
Titel Art. 12 Allgemeine Verwertungspflicht
Akzeptanz Zustimmung mit Anpassung
Gegenvorschlag Abs. 2 streichen
Begründung Zu weit gehend.
Titel und Inhalt des Artikels sind unklar.
Titel Art. 34 Betrieb
Akzeptanz Zustimmung
Gegenvorschlag --
Begründung --
"""
AARGAU_2 = """4 / 9
Erstellungsdatum 25.03.2026, 10:30
Rückmeldung zum 2.Erlass: Verordnung über Verpackungen (Verpackungsverordnung, VerpV)
Erlass Nr.2 Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage Keine Rückmeldung
Begründung: --
Erlass Nr.2 Detaillierte Stellungnahme
Titel Art. 4 Subsidiäre Rücknahmepflicht
Akzeptanz Ablehnung
Gegenvorschlag
1 Neuer Text
Begründung
Siehe Carbotech-Bericht.
Begründung der Ablehnung folgt.
Anhang: Kt. AG_Stellung
nahme.pdf
"""
IMAGE = "5 / 9\n"
SENDER = [AARGAU_1, AARGAU_2, IMAGE]


def test_senders_from_outline_takes_the_deepest_bookmarks():
    outline = [(0, 1, "Verordnungspaket"), (1, 1, "Titelseite"), (1, 2, "Inhaltsverzeichnis"),
               (1, 3, "1. Kantone"), (2, 3, "Kanton Aargau"), (2, 6, "Kanton Bern"),
               (1, 8, "2. Parteien"), (2, 8, "SVP")]
    assert ps.senders_from_outline(outline, 9) == [
        {"name": "Kanton Aargau", "category": "1. Kantone", "first_page": 3, "last_page": 5},
        {"name": "Kanton Bern", "category": "1. Kantone", "first_page": 6, "last_page": 7},
        {"name": "SVP", "category": "2. Parteien", "first_page": 8, "last_page": 9},
    ]
    assert ps.senders_from_outline([], 3) == []


def test_parse_statement_reads_overall_and_article_answers():
    st = ps.parse_statement(SENDER)
    vvea, verpv = st["acts"]["1"], st["acts"]["2"]
    assert vvea["title"].endswith("Abfällen (Abfallverordnung, VVEA)")
    assert (vvea["overall"], vvea["reason"]) == ("Eher Zustimmung", "Wir begrüssen die Vorlage,\nmit Vorbehalten.")
    assert vvea["articles"] == [
        {"title": "Art. 12 Allgemeine Verwertungspflicht", "stance": "Zustimmung mit Anpassung",
         "counter_proposal": "Abs. 2 streichen",
         "reason": "Zu weit gehend.\nTitel und Inhalt des Artikels sind unklar."},  # prose, not a label
        {"title": "Art. 34 Betrieb", "stance": "Zustimmung", "counter_proposal": None, "reason": None},
    ]
    assert verpv["title"] == "Verordnung über Verpackungen (Verpackungsverordnung, VerpV)"
    assert (verpv["overall"], verpv["reason"]) == ("Keine Rückmeldung", None)
    assert verpv["articles"] == [
        {"title": "Art. 4 Subsidiäre Rücknahmepflicht", "stance": "Ablehnung", "counter_proposal": "1 Neuer Text",
         "reason": "Siehe Carbotech-Bericht.\nBegründung der Ablehnung folgt."},
    ]
    assert st["attachments"] == ["Kt. AG_Stellungnahme.pdf"]
    assert st["image_pages"] == 1


def test_search_finds_terms_in_reasons():
    data = {"senders": [{"name": "Kanton Aargau", **ps.parse_statement(SENDER)}]}
    assert [h[:2] for h in ps.search(data, "carbotech")] == [("Kanton Aargau", "act 2, Art. 4 Subsidiäre Rücknahmepflicht")]


def test_check_complete_rejects_cut_off_downloads(tmp_path):
    pdf = tmp_path / "s.pdf"
    pdf.write_bytes(b"%PDF-1.4\n...\n%%EOF\n")
    ps.check_complete(pdf, pdf.stat().st_size)
    with pytest.raises(OSError):
        ps.check_complete(pdf, 999)
    pdf.write_bytes(b"%PDF-1.4\n" + b"2" * 2000)
    with pytest.raises(OSError):
        ps.check_complete(pdf)


def test_parse_statement_handles_wrapped_titles_and_page_split_cells():
    pages = ["""Rückmeldung zum 1.Erlass: Gesetz
Erlass Nr. Generelle Stellungnahme
1
Rückmeldung zur Gesamtvorlage Zustimmung
Der Ansatz ist fair,
55 / 60
Erstellungsdatum 25.03.2026, 10:30
Begründung:
aber ein Präzedenzfall.
Erlass Nr. Detaillierte Stellungnahme
1
Titel Art. 4 Subsidiäre Rücknahmepflicht bei Getränkekartons und Einwegverpackungen au
s Kunststoff
Akzeptanz Ablehnung
Gegenvorschlag --
Begründung --
"""]
    act = ps.parse_statement(pages)["acts"]["1"]
    assert (act["overall"], act["reason"]) == ("Zustimmung", "Der Ansatz ist fair,\naber ein Präzedenzfall.")
    assert [(a["title"], a["stance"]) for a in act["articles"]] == [
        ("Art. 4 Subsidiäre Rücknahmepflicht bei Getränkekartons und Einwegverpackungen au s Kunststoff", "Ablehnung")]


def test_parse_statement_reads_the_single_act_form():
    pages = ["""Chancellerie d'Etat du Canton de Vaud
Rückmeldung zu: Totalrevision der Verordnung des EDI über den Risikoausgleich in der
Krankenversicherung (VORA-EDI)
Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage Zustimmung
Begründung:
Le Conseil d'Etat soutient les modifications.
Detaillierte Stellungnahme
Titel
Art. 3 Mindestanzahl Arzneimittelpackungen und standardisierte
Tagesdosen von Arzneimitteln
Akzeptanz Enthaltung
Gegenvorschlag --
Begründung --
Anhang: Lt CE VD - DFI
"""]
    st = ps.parse_statement(pages)
    act = st["acts"]["1"]
    assert act["title"].endswith("Krankenversicherung (VORA-EDI)")
    assert (act["overall"], act["reason"]) == ("Zustimmung", "Le Conseil d'Etat soutient les modifications.")
    assert [(a["title"], a["stance"]) for a in act["articles"]] == [
        ("Art. 3 Mindestanzahl Arzneimittelpackungen und standardisierte Tagesdosen von Arzneimitteln", "Enthaltung")]
    assert st["attachments"] == ["Lt CE VD - DFI"]


def test_parse_statement_reads_the_2024_labels():
    st = ps.parse_statement(["""Eingereicht am 02.12.24, 14:42
Erlass Nr. Detaillierte Stellungnahme
1
Titel
Art. 19 Bürgschaften, Abs. 2
Akzeptanz Ablehnung
Anpassungen / Gegenvorschlag Ersatz durch neuen Vorschlag in Abs. 1.
Begründung Siehe generelle Bemerkungen.
Anhang
"""])
    assert st["acts"]["1"]["articles"] == [
        {"title": "Art. 19 Bürgschaften, Abs. 2", "stance": "Ablehnung",
         "counter_proposal": "Ersatz durch neuen Vorschlag in Abs. 1.", "reason": "Siehe generelle Bemerkungen."}]
    assert st["attachments"] == [] and st["image_pages"] == 0


def test_parse_statement_keeps_fields_after_an_attachment_line():
    st = ps.parse_statement(["""Rückmeldung zu: Gesetz
Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage Ablehnung
Anhang
Begründung: Zu teuer.
"""])
    assert (st["acts"]["1"]["overall"], st["acts"]["1"]["reason"]) == ("Ablehnung", "Zu teuer.")
