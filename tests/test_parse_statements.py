import io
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


def test_senders_from_outline_skips_the_headings_some_letters_keep():
    outline = [(1, 1, "01 Auflistung der Stellungnahmen"), (2, 1, "1. Kantone (21)"),
               (1, 3, "02 ZH"), (1, 4, "03 BE"), (2, 4, "Page 1"), (1, 5, "04 LU"),
               (1, 6, "05 VSKT"), (2, 6, "1 Allgemeine Bemerkungen"), (3, 7, "1.1 Geltungsbereich"),
               (1, 9, "06 ZG"), (1, 10, "07 FR")]
    assert [(s["name"], s["first_page"], s["last_page"]) for s in ps.senders_from_outline(outline, 11)] == [
        ("01 Auflistung der Stellungnahmen", 1, 2), ("02 ZH", 3, 3), ("03 BE", 4, 4), ("04 LU", 5, 5),
        ("05 VSKT", 6, 8), ("06 ZG", 9, 9), ("07 FR", 10, 11)]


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


class _Resp(io.BytesIO):
    def __init__(self, body, status, headers):
        super().__init__(body)
        self.status, self.headers = status, headers

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


LM = "Thu, 13 Aug 2026 07:18:09 GMT"


def test_download_resumes_a_cut_off_transfer(tmp_path, monkeypatch):
    whole = b"%PDF-1.4\n" + b"x" * 5000 + b"\n%%EOF\n"
    ranges = []

    def urlopen(req, timeout):
        rng = req.get_header("Range")
        ranges.append(rng)
        assert rng is None or req.get_header("If-range") == LM  # resumes only the same file
        if rng is None:  # the first connection closes early, without an error
            return _Resp(whole[:3000], 200, {"Content-Length": str(len(whole)), "Last-Modified": LM})
        start = int(rng.split("=")[1].rstrip("-"))
        return _Resp(whole[start:], 206, {"Content-Range": f"bytes {start}-{len(whole) - 1}/{len(whole)}"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert (tmp_path / "s.pdf").read_bytes() == whole
    assert ranges == [None, "bytes=3000-"]
    assert list(tmp_path.iterdir()) == [tmp_path / "s.pdf"]


def test_download_keeps_the_old_validator_while_the_old_bytes_stay(tmp_path, monkeypatch):
    old, new = b"%PDF-1.4\n" + b"o" * 5000 + b"\n%%EOF\n", b"%PDF-1.4\n" + b"n" * 6000 + b"\n%%EOF\n"
    seen = []

    def urlopen(req, timeout):
        seen.append(req.get_header("If-range"))
        if len(seen) == 1:  # the old file, cut off
            return _Resp(old[:3000], 200, {"Content-Length": str(len(old)), "Last-Modified": LM})
        # the file was replaced: every request gets the new one whole, whatever range it asks for
        return _Resp(new, 200, {"Content-Length": str(len(new)), "ETag": '"new"'})

    real_open, opens = ps.Path.open, []

    def path_open(self, mode="r", *args, **kwargs):
        if mode == "wb":
            opens.append(self)
            if len(opens) == 2:  # replacing the old bytes fails once, leaving them in place
                raise OSError("no space left on device")
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.Path, "open", path_open)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert (tmp_path / "s.pdf").read_bytes() == new
    assert seen == [None, LM, LM]  # the old bytes are never resumed under the new file's validator


def test_download_gives_up_when_no_retry_gets_further(tmp_path, monkeypatch):
    def urlopen(req, timeout):
        return _Resp(b"%PDF-1.4\n", 200, {"Content-Length": "999"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert list(tmp_path.iterdir()) == []


def test_download_starts_over_when_the_saved_bytes_do_not_fit(tmp_path, monkeypatch):
    whole = b"%PDF-1.4\n" + b"y" * 3000 + b"\n%%EOF\n"
    calls = []

    def urlopen(req, timeout):
        rng = req.get_header("Range")
        calls.append(rng)
        if len(calls) == 1:
            return _Resp(b"%PDF-1.4\n" + b"x" * 4000, 200, {"Content-Length": "9000", "Last-Modified": LM})
        if rng:  # the file shrank meanwhile: the saved offset is past its end
            raise ps.urllib.error.HTTPError(req.full_url, 416, "Range Not Satisfiable", {}, None)
        return _Resp(whole, 200, {})  # whole again, this time without a length

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert (tmp_path / "s.pdf").read_bytes() == whole
    assert calls == [None, "bytes=4009-", None]


def test_download_gives_up_when_a_file_without_an_end_marker_keeps_refusing_its_range(tmp_path, monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(req.get_header("Range"))
        if req.get_header("Range"):
            raise ps.urllib.error.HTTPError(req.full_url, 416, "Range Not Satisfiable", {}, None)
        return _Resp(b"%PDF" + b"x" * 1000, 200, {"Content-Length": "1004", "Last-Modified": LM})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert len(calls) < 10


def test_download_gives_up_on_a_server_that_ignores_ranges_and_never_gets_further(tmp_path, monkeypatch):
    sizes = iter([1000, 2000, 1000, 2000, 1000, 2000, 1000, 2000, 1000, 2000])

    def urlopen(req, timeout):
        return _Resp(b"%PDF" + b"x" * next(sizes), 200, {"Content-Length": "10000", "Last-Modified": LM})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")


def test_download_starts_no_retry_after_its_deadline(tmp_path, monkeypatch):
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        return _Resp(b"%PDF-1.4\n" + b"x" * 100, 200, {"Content-Length": "5000"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    monkeypatch.setattr(ps.time, "monotonic", lambda: 1000.0)
    with pytest.raises(OSError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=1003.0)
    assert len(calls) == 2  # the first attempt got somewhere; the next retry would wait past the deadline


def test_download_stops_after_a_bounded_number_of_attempts(tmp_path, monkeypatch):
    sizes = iter(range(100, 100000, 100))  # every attempt gets a little further, none completes
    calls = []

    def urlopen(req, timeout):
        calls.append(1)
        return _Resp(b"%PDF" + b"x" * next(sizes), 200, {"Content-Length": "999999", "Last-Modified": LM})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf")
    assert len(calls) == ps.MAX_ATTEMPTS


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


def test_parse_statement_reads_long_titles_and_titles_starting_with_anhang():
    st = ps.parse_statement(["""Rückmeldung zu: Gesetz
Detaillierte Stellungnahme
Titel
2.7 Befürworten Sie, dass Halter von im Ausland immatrikulierten
Fahrzeugen der Abgabekategorien «Personenwagen» und «leichte
Nutzfahrzeuge» zwischen einer pauschalen Abgabe und einer
fahrleistungsabhängigen Erhebung wählen können (Ziff. 2.1.4, 2.1.6.8 / Art.
9 Abs. 2 EFAG)?
Akzeptanz JA
Gegenvorschlag --
Begründung --
Titel
Anhang 3 (Art. 37 Abs. 3) Pauschale Steuer anstelle der Ladestromsteuer
(Übergangsbestimmung)
Akzeptanz Ablehnung
Gegenvorschlag --
Begründung
Zu wenig Akzeptanz.
"""])
    arts = st["acts"]["1"]["articles"]
    assert [a["stance"] for a in arts] == ["JA", "Ablehnung"]
    assert arts[0]["title"].endswith("(Ziff. 2.1.4, 2.1.6.8 / Art. 9 Abs. 2 EFAG)?")
    assert arts[1]["title"] == "Anhang 3 (Art. 37 Abs. 3) Pauschale Steuer anstelle der Ladestromsteuer (Übergangsbestimmung)"
    assert arts[1]["reason"] == "Zu wenig Akzeptanz." and st["attachments"] == []


CONTACT_2024 = """Zusammenfassung der eingereichten Rückmeldung
Kontakt Information der einreichenden Stelle
Name (Firma/Organisation) Regierungsrat des Kantons Uri
Abkürzung --
"""
CONTACT_2026 = """Zusammenfassung der eingereichten Stellungnahme
Kontaktangaben zur Stellungnahme
Name der Person oder Organisation Swissgrid AG
Zuständige Stelle --
"""


def test_find_senders_replaces_section_bookmarks_with_contact_pages():
    outline = [(1, 1, "Page 1"), (2, 2, "Fragen"),
               (1, 4, "Zusammenfassung der eingereichten Rückmeldung"),
               (2, 4, "Kontakt Information der einreichenden Stelle"), (2, 5, "Rückmeldung zum 1.Erlass: Gesetz"),
               (1, 7, "Zusammenfassung der eingereichten Stellungnahme"),
               (2, 7, "Kontaktangaben zur Stellungnahme"), (2, 8, "Rückmeldung zu: Gesetz")]
    pages = ["Fragebogen", "Fragen", "", CONTACT_2024, "", "", CONTACT_2026, ""]
    assert ps.find_senders(outline, pages) == [
        {"name": None, "category": None, "first_page": 2, "last_page": 3},
        {"name": "Regierungsrat des Kantons Uri", "category": None, "first_page": 4, "last_page": 6},
        {"name": "Swissgrid AG", "category": None, "first_page": 7, "last_page": 8},
    ]


def test_find_senders_splits_bookmarks_at_contact_pages():
    outline = [(0, 1, "1. Kantone"), (1, 1, "LU"), (1, 4, "OW"), (0, 6, "09 Energie"), (1, 6, "Swissgrid")]
    pages = ["Brief LU", "", CONTACT_2024, CONTACT_2024.replace("Uri", "Obwalden"), "", CONTACT_2026, "Brief"]
    assert ps.find_senders(outline, pages) == [
        {"name": "LU", "category": "1. Kantone", "first_page": 1, "last_page": 2},
        {"name": "Regierungsrat des Kantons Uri", "category": "1. Kantone", "first_page": 3, "last_page": 3},
        {"name": "Regierungsrat des Kantons Obwalden", "category": "1. Kantone", "first_page": 4, "last_page": 5},
        {"name": "Swissgrid AG", "category": "09 Energie", "first_page": 6, "last_page": 7},
    ]
    # a category bookmark without sender bookmarks below it still names the category
    outline = [(0, 1, "1. Kantone"), (1, 1, "LU"), (1, 4, "OW"), (0, 6, "09 Energie")]
    assert ps.find_senders(outline, pages)[-1] == {
        "name": "Swissgrid AG", "category": "09 Energie", "first_page": 6, "last_page": 7}
    # a sender bookmark that merely reads like a section title keeps its pages and the others' names
    outline = [(0, 1, "1. Kantone"), (1, 1, "LU"), (1, 3, "Kontaktangaben zur Stellungnahme (Brief)"), (1, 5, "OW")]
    assert [(s["name"], s["first_page"], s["last_page"]) for s in ps.find_senders(outline, [""] * 6)] == [
        ("LU", 1, 2), ("Kontaktangaben zur Stellungnahme (Brief)", 3, 4), ("OW", 5, 6)]
    # the contact lines quoted inside a letter start no submission
    quoted = "Brief\nB. " + CONTACT_2026.split("\n", 1)[1]
    assert [s["name"] for s in ps.find_senders([(0, 1, "1. Kantone"), (1, 1, "LU")], ["Brief", quoted])] == ["LU"]
    assert ps.find_senders([], ["", CONTACT_2026]) == [
        {"name": "Swissgrid AG", "category": None, "first_page": 2, "last_page": 2}]
