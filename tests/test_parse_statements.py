import io
import threading
import time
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
    # the list of senders before the first one is no sender
    assert [(s["name"], s["first_page"], s["last_page"]) for s in ps.senders_from_outline(outline, 11)] == [
        ("02 ZH", 3, 3), ("03 BE", 4, 4), ("04 LU", 5, 5),
        ("05 VSKT", 6, 8), ("06 ZG", 9, 9), ("07 FR", 10, 11)]


def _senders(outline, n_pages=20):
    return [(s["name"], s["category"], s["first_page"], s["last_page"])
            for s in ps.senders_from_outline(outline, n_pages)]


def test_bookmark_kind_tells_names_from_other_bookmarks():
    kinds = {t: ps.bookmark_kind(t) for t in [
        "Kanton Aargau", "02 ZH", "1. AG", "STN Kt. ZH", "Datenschutzguide.ch GmbH", "48Position_Genève",
        "1 Kantone", "02_Politische Parteien", "STN Organisationen", "Organisationen (8)", "Weitere",
        "4 Verzichte VNL Revision KESR", "Interessierte Kreise I", "A-B", "M-Q",
        "1 Allgemeine Bemerkungen", "2.\u200bDetaillierte Bemerkungen zu den Änderungen", "Art. 7", "Gesamtwürdigung",
        "Page 2", "Page 1", "Stellungnahme von", "img465", "a.pdf", "Mesdames, Messieurs,", "An:",
        "01 Auflistung der Stellungnahmen", "Inhaltsverzeichnis", "Kontaktangaben zur Stellungnahme"]}
    assert kinds == {
        "Kanton Aargau": "sender", "02 ZH": "sender", "1. AG": "sender", "STN Kt. ZH": "sender",
        "Datenschutzguide.ch GmbH": "sender", "48Position_Genève": "sender",
        "1 Kantone": "category", "02_Politische Parteien": "category", "STN Organisationen": "category",
        "Organisationen (8)": "category", "Weitere": "category", "4 Verzichte VNL Revision KESR": "category",
        "Interessierte Kreise I": "category", "A-B": "range", "M-Q": "range",
        "1 Allgemeine Bemerkungen": "heading", "2.\u200bDetaillierte Bemerkungen zu den Änderungen": "heading",
        "Art. 7": "heading", "Gesamtwürdigung": "heading", "Page 2": "page",
        "Page 1": "generic", "Stellungnahme von": "generic", "img465": "generic", "a.pdf": "generic",
        "Mesdames, Messieurs,": "generic", "An:": "generic",
        "01 Auflistung der Stellungnahmen": "front", "Inhaltsverzeichnis": "front",
        "Kontaktangaben zur Stellungnahme": "section"}


def test_senders_from_outline_keeps_category_leaves_unnamed():
    # a bundle whose only bookmarks are its categories: each one's pages, without a name
    outline = [(0, 1, "1 Kantone"), (0, 27, "2 Parteien"), (0, 40, "3 Verbände"), (0, 48, "4 Wirtschaft")]
    assert _senders(outline, 60) == [(None, "1 Kantone", 1, 26), (None, "2 Parteien", 27, 39),
                                     (None, "3 Verbände", 40, 47), (None, "4 Wirtschaft", 48, 60)]
    # a range of senders' names is no category either
    assert _senders([(0, 1, "A-B")], 9) == [(None, None, 1, 9)]


def test_senders_from_outline_reads_each_category_at_its_own_depth():
    # cantons as top-level leaves, the organisations one level down under their category
    outline = [(0, 1, "ZH"), (0, 3, "BE"), (0, 5, "LU"), (0, 7, "STN Organisationen"),
               (1, 7, "chemsuisse"), (1, 9, "SVP"), (1, 11, "SP")]
    assert _senders(outline, 12) == [("ZH", None, 1, 2), ("BE", None, 3, 4), ("LU", None, 5, 6),
                                     ("chemsuisse", "STN Organisationen", 7, 8),
                                     ("SVP", "STN Organisationen", 9, 10), ("SP", "STN Organisationen", 11, 12)]
    # senders filed one level too deep, under the last sender: their titles read like their siblings'
    outline = [(0, 1, "STN Kt. AG"), (0, 3, "STN Kt. BE"), (0, 5, "STN Kt. ZH"),
               (1, 6, "STN AFG"), (1, 8, "STN HEV Schweiz"), (1, 10, "STN KKJPD")]
    assert [s[0] for s in _senders(outline, 12)] == [
        "STN Kt. AG", "STN Kt. BE", "STN Kt. ZH", "STN AFG", "STN HEV Schweiz", "STN KKJPD"]
    # the headings a letter keeps below its sender stay part of it
    outline = [(0, 1, "STN Kt. AG"), (0, 3, "STN Kt. BE"), (0, 5, "STN Kt. ZH"),
               (1, 6, "Datenschutz"), (1, 8, "Fazit"), (1, 10, "STN Kt. ZH Beilage")]
    assert [s[0] for s in _senders(outline, 12)] == ["STN Kt. AG", "STN Kt. BE", "STN Kt. ZH"]


def test_senders_from_outline_folds_letter_headings_into_their_sender():
    outline = [(0, 1, "Kanton Bern"), (0, 2, "1. Allgemeine Bemerkungen"), (0, 3, "Art. 7"),
               (0, 5, "Kanton Zug"), (0, 6, "Gesamtwürdigung"), (0, 7, "Kanton Uri")]
    assert _senders(outline, 8) == [("Kanton Bern", None, 1, 4), ("Kanton Zug", None, 5, 6),
                                    ("Kanton Uri", None, 7, 8)]
    # a letter's first page bookmark starts a document whose sender it does not name; its later
    # pages add to it
    outline = [(0, 1, "Page 1"), (0, 2, "Page 2"), (0, 3, "Page 1"), (0, 5, "Kanton Uri")]
    assert _senders(outline, 6) == [(None, None, 1, 2), (None, None, 3, 4), ("Kanton Uri", None, 5, 6)]
    # where the bookmarks are mostly the letters' own, none of them is taken for a name
    outline = [(0, 1, "Page 1"), (0, 2, "Page 2"), (0, 3, "Page 3"), (0, 4, "Familie"),
               (0, 5, "Datenschutz"), (0, 6, "Tonaufnahme")]
    assert _senders(outline, 7) == [(None, None, 1, 3), (None, None, 4, 5), (None, None, 6, 7)]
    # a heading every letter repeats names none of them
    outline = [(0, 1, "Weinverordnung"), (0, 3, "BE"), (0, 4, "Weinverordnung"), (0, 6, "Weinverordnung")]
    assert _senders(outline, 7) == [(None, None, 1, 2), ("BE", None, 3, 3), (None, None, 4, 5), (None, None, 6, 7)]


def test_senders_from_outline_keeps_enclosures_with_their_sender():
    outline = [(0, 1, "Kanton GE"), (0, 3, "Kanton GE Annexe"), (0, 4, "Kanton NE Fragebogen"),
               (0, 6, "1AG_Vernehmlassung des Regierungsrats des Kantons Aarau"),
               (0, 7, "2AG_Beilage zur Vernehmlassung des Regierungsrats des Kantons Aargau"),
               (0, 9, "Huawei AG"), (0, 10, "Huawei AG"),
               (0, 11, "Conseil d'Etat de Genève Begleitschreiben"), (0, 12, "Conseil d'Etat de Genève Stellungnahme"),
               (0, 13, "Conseil d'Etat vaudois Stellungnahme"), (0, 14, "Kanton Basel-Stadt Fragebogen"),
               (0, 15, "Kanton Basel-Landschaft Brief")]
    assert [(s[0], s[2], s[3]) for s in _senders(outline, 16)] == [
        ("Kanton GE", 1, 3), ("Kanton NE Fragebogen", 4, 5),
        ("1AG_Vernehmlassung des Regierungsrats des Kantons Aarau", 6, 8), ("Huawei AG", 9, 10),
        ("Conseil d'Etat de Genève Begleitschreiben", 11, 12), ("Conseil d'Etat vaudois Stellungnahme", 13, 13),
        ("Kanton Basel-Stadt Fragebogen", 14, 14), ("Kanton Basel-Landschaft Brief", 15, 16)]


def test_senders_from_outline_marks_waivers():
    outline = [(0, 1, "1 Kantone"), (1, 1, "Kt. AG"), (0, 3, "4 Verzichte VNL Revision KESR"),
               (1, 3, "Verzicht auf STN AGV 05.04.2023"), (1, 4, "Verzicht (1)")]
    assert ps.senders_from_outline(outline, 5) == [
        {"name": "Kt. AG", "category": "1 Kantone", "first_page": 1, "last_page": 2},
        {"name": "Verzicht auf STN AGV 05.04.2023", "category": "4 Verzichte VNL Revision KESR", "first_page": 3,
         "waiver": True, "last_page": 3},
        {"name": None, "category": "4 Verzichte VNL Revision KESR", "first_page": 4, "waiver": True, "last_page": 5}]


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

    real_staged, opens = ps._staged, []

    def staged(tmp, mode):
        if mode == "wb":
            opens.append(tmp)
            if len(opens) == 2:  # replacing the old bytes fails once, leaving them in place
                raise OSError("no space left on device")
        return real_staged(tmp, mode)

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps, "_staged", staged)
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


def test_download_stops_a_transfer_that_runs_past_its_deadline(tmp_path, monkeypatch):
    clock = iter(range(1000, 2000, 10))

    def urlopen(req, timeout):  # a slow server that keeps sending
        return _Resp(b"%PDF-1.4\n" + b"x" * (5 << 20), 200, {"Content-Length": str((5 << 20) + 9)})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    monkeypatch.setattr(ps.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=1015)


def test_download_stops_a_trickling_transfer_and_bounds_each_wait(tmp_path, monkeypatch):
    now = [1000.0]
    waits = []

    class Trickle(_Resp):
        def read1(self, n=-1):  # a server that sends a few bytes every 20 seconds
            now[0] += 20
            return super().read1(min(n, 8))

    def urlopen(req, timeout):
        waits.append(timeout)
        return Trickle(b"%PDF-1.4\n" + b"x" * 10000, 200, {"Content-Length": "10009"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(ps.time, "sleep", lambda s: None)
    monkeypatch.setattr(ps.time, "monotonic", lambda: now[0])
    with pytest.raises(TimeoutError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=1100)
    assert now[0] <= 1120 and waits[0] == 100  # stopped within one read; no wait past the deadline
    assert not list(tmp_path.iterdir())  # the staging file is gone


def test_download_gives_up_on_a_server_that_never_answers(tmp_path, monkeypatch):
    release = threading.Event()

    def urlopen(req, timeout):  # headers that never finish arriving
        release.wait(10)
        raise OSError("closed")

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=start + 0.3)
    assert time.monotonic() - start < 2
    release.set()
    assert not list(tmp_path.iterdir())  # the staging file is gone


def test_download_leaves_no_file_when_an_answer_comes_after_the_deadline(tmp_path, monkeypatch):
    release = threading.Event()

    def urlopen(req, timeout):  # answers, but only once the caller has given up
        release.wait(10)
        return _Resp(b"%PDF-1.4\n" + b"x" * 1000 + b"\n%%EOF\n", 200, {"Content-Length": "1016"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    with pytest.raises(TimeoutError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=time.monotonic() + 0.2)
    release.set()
    for t in threading.enumerate():
        if t is not threading.current_thread() and t.daemon:
            t.join(5)
    assert not list(tmp_path.iterdir())


def test_download_gives_up_on_a_body_read_that_stalls_near_the_deadline(tmp_path, monkeypatch):
    release = threading.Event()

    class Stall(_Resp):
        def read1(self, n=-1):  # the first bytes come at once, then the server goes quiet
            if self.tell():
                release.wait(10)
            return super().read1(min(n, 100))

    def urlopen(req, timeout):
        return Stall(b"%PDF-1.4\n" + b"x" * 1000 + b"\n%%EOF\n", 200, {"Content-Length": "1016"})

    monkeypatch.setattr(ps.urllib.request, "urlopen", urlopen)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        ps.download("https://example.org/s.pdf", tmp_path / "s.pdf", deadline=start + 0.3)
    assert time.monotonic() - start < 2  # not the 10 s the read would have blocked
    release.set()
    for t in threading.enumerate():
        if t is not threading.current_thread() and t.daemon:
            t.join(5)
    assert not list(tmp_path.iterdir())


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


def test_parse_statement_keeps_two_unnumbered_acts_apart():
    page = """Rückmeldung zu: Verordnung über das Inverkehrbringen von Holz
Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage Eher Zustimmung
Rückmeldung zu: Erläuternder Bericht zur Eröffnung des Vernehmlassungsverfahrens
Generelle Stellungnahme
Rückmeldung zur Gesamtvorlage Keine Rückmeldung
"""
    acts = ps.parse_statement([page])["acts"]
    assert {n: (a["title"][:20], a["overall"]) for n, a in acts.items()} == {
        "1": ("Verordnung über das ", "Eher Zustimmung"), "2": ("Erläuternder Bericht", "Keine Rückmeldung")}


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


ANSWER_FORM = """Bundesamt für Lebensmittelsicherheit und Veterinärwesen BLV
Vernehmlassung zur Totalrevision der Pflanzenschutzmittelverordnung
Stellungnahme von
Name / Firma / Organisation / Amt / Kanton: Standeskommission des
Kantons Appenzell I.Rh.
Abkürzung: Kt. AI
Adresse: Marktgasse 2, 9050 Appenzell
"""


def test_find_senders_reads_the_answer_form():
    blank = ANSWER_FORM.replace("Standeskommission des\nKantons Appenzell I.Rh.", "")
    pages = ["Brief", ANSWER_FORM, "", ANSWER_FORM.replace("Standeskommission des\nKantons", "Bauernverband"), blank]
    # without bookmarks, and in the pages of a bookmark that names no sender
    for outline in ([], [(0, 1, "Stellungnahme von")]):
        assert [(s["name"], s["first_page"], s["last_page"]) for s in ps.find_senders(outline, pages)][-3:] == [
            ("Standeskommission des Kantons Appenzell I.Rh.", 2, 3), ("Bauernverband Appenzell I.Rh.", 4, 4),
            (None, 5, 5)]
    # in a bookmarked sender's pages it is that sender's form; on its first page it names nobody new
    assert [(s["name"], s["first_page"]) for s in ps.find_senders([(0, 1, "Kanton AI"), (0, 4, "SBV")], pages)] == [
        ("Kanton AI", 1), ("SBV", 4)]


def test_find_senders_names_no_sender_for_an_empty_contact_field():
    assert ps.find_senders([], [CONTACT_2026.replace("Swissgrid AG", "--")]) == [
        {"name": None, "category": None, "first_page": 1, "last_page": 1}]


def test_senders_from_outline_opens_groups_of_senders():
    cantons = [(1, 1 + 2 * k, f"Kanton {c}") for k, c in enumerate(["BE", "UR", "ZG", "VS", "TI", "JU"])]
    energy = [(2, 13 + 2 * k, f"Energie {k}") for k in range(5)]
    transport = [(2, 23 + 2 * k, f"Verkehr {k}") for k in range(5)]
    # sector groups of five or more under a category: their members are the senders, filed under that category
    outline = [(0, 1, "1 Kantone"), *cantons, (0, 13, "2 Verbände"), (1, 13, "Energie"), *energy,
               (1, 23, "Verkehr"), *transport]
    out = [(s[0], s[1]) for s in _senders(outline, 32)]
    assert out[:6] == [(f"Kanton {c}", "1 Kantone") for c in ["BE", "UR", "ZG", "VS", "TI", "JU"]]
    assert out[6:] == [(f"Energie {k}", "2 Verbände") for k in range(5)] + [(f"Verkehr {k}", "2 Verbände") for k in range(5)]
    # a bundle named as one, and a file merged in without a name
    outline = [(0, 1 + 2 * k, f"Kanton {c}") for k, c in enumerate(["BE", "UR", "ZG", "VS"])]
    outline += [(0, 9, "Sammelmappe Parteien"), (1, 9, "FDP"), (1, 11, "SP"), (0, 13, ".pdf"), (1, 13, "SVP"), (1, 15, "Grüne")]
    assert [s[0] for s in _senders(outline, 16)] == ["Kanton BE", "Kanton UR", "Kanton ZG", "Kanton VS", "FDP", "SP", "SVP", "Grüne"]
    # a file without a name whose bookmarks are its headings is one unnamed submission
    outline = [(0, 1 + 2 * k, f"Kanton {c}") for k, c in enumerate(["BE", "UR", "ZG", "VS"])]
    outline += [(0, 9, ".pdf"), (1, 10, "Einleitung"), (1, 11, "Fazit"), (0, 13, "Kanton TI")]
    assert [(s[0], s[2]) for s in _senders(outline, 14)][-2:] == [(None, 9), ("Kanton TI", 13)]
    # nor is one whose first bookmark starts after its own first page
    outline = [(0, 1 + 2 * k, f"Kanton {c}") for k, c in enumerate(["BE", "UR", "ZG", "VS"])]
    outline += [(0, 9, ".pdf"), (1, 10, "FDP"), (1, 11, "SP"), (0, 13, "Kanton TI")]
    assert [s[2] for s in _senders(outline, 14)][4] == 9


def test_senders_from_outline_keeps_a_letters_parts_together():
    top = [(0, 1 + 2 * k, f"Kanton {c}") for k, c in enumerate(["BE", "UR", "ZG", "VS", "TI", "JU", "GE", "NE"])]
    # a letter's documents, slides, sections or papers are no group of senders
    for kids in (["Brief", "Fragebogen"], ["Folie 1", "Folie 2", "Folie 3", "Folie 4", "Folie 5"],
                 ["3.4.1 Ziele", "3.4.2 Mittel", "3.4.3 Fristen", "3.4.4 Kosten", "3.4.5 Fazit"],
                 ["Kurzfassung", "Studie Verkehr", "Analyse Kosten", "Bericht", "Synopse"]):
        outline = top + [(0, 17, "Verband XY")] + [(1, 17 + k, t) for k, t in enumerate(kids)]
        assert [s[0] for s in _senders(outline, 24)][-1] == "Verband XY", kids
        assert len(_senders(outline, 24)) == 9, kids
    # nor are the parts of a submission named with its date
    outline = top + [(0, 17, "01_Kanton Graubünden_Stn_2024.10.16")] + [
        (1, 17 + k, f"Teil {t}") for k, t in enumerate("ABCDE")]
    assert [s[0] for s in _senders(outline, 24)][-1] == "01_Kanton Graubünden_Stn_2024.10.16"


def test_sender_level_skips_a_thin_top_level():
    # a cover, a contents page and one bundle over three categories of thirty senders: the senders are deepest
    outline = [(0, 1, "Deckblatt"), (0, 2, "Inhaltsverzeichnis"), (0, 3, "Stellungnahmen zur Vernehmlassung")]
    for b, title in enumerate(["1. Kantone", "2. Parteien", "3. Organisationen"]):
        outline.append((1, 3 + 20 * b, title))
        outline += [(2, 3 + 20 * b + 2 * k, f"Verband {b}-{k}") for k in range(10)]
    assert ps._sender_level(outline) == 2
    # letters beside the bundle at the thin level stay senders
    outline = [(0, 1, "Kanton BE"), (0, 2, "Kanton UR"), (0, 3, "Stellungnahmen zur Vernehmlassung")] + [
        (1, 3 + k, f"Verband {k}") for k in range(30)]
    assert [s[0] for s in _senders(outline, 40)][:3] == ["Kanton BE", "Kanton UR", "Verband 0"]


def test_parse_statement_gives_a_page_split_title_its_first_line_back():
    pages = ["""Rückmeldung zu: Gesetz
Erlass Nr. Detaillierte Stellungnahme
1
2.5 Befürworten Sie eine
""", """Titel Abgabe?
Akzeptanz JA
Gegenvorschlag --
Begründung --
2.6 Befürworten Sie, dass auch ausländische Elektrofahrzeuge der Abgabe
82 / 1134
Erstellungsdatum 23.03.2026, 09:44
""", """Titel unterliegen (Ziff. 2.1.4 / Art. 7 EFAG)?
Akzeptanz NEIN
Gegenvorschlag --
Begründung Weil.
Titel 2.7 Befürworten Sie das Verbot?
Akzeptanz JA
Gegenvorschlag --
Begründung Nur
120 Fr./t sind tragbar.
2.8 Befürworten Sie
""", """Titel
eine Pauschale?
Akzeptanz JA
Gegenvorschlag --
Begründung --
Titel 2.9 Befürworten Sie Art. 5?
Akzeptanz NEIN
Gegenvorschlag --
Begründung Wir lehnen ab.
Art. 5 ist abzulehnen.
""", """Titel Anhang 3 (Art. 37 Abs. 3)
Akzeptanz JA
Gegenvorschlag --
Begründung --
1. Zustimmung unter folgenden Bedingungen
""", """Titel Ziff. 2 Neue Pflichten
Akzeptanz JA
Gegenvorschlag --
Begründung --
""", """Titel ausser bei Kleinfahrzeugen?
Akzeptanz NEIN
"""]
    arts = ps.parse_statement(pages)["acts"]["1"]["articles"]
    assert [(a["title"], a["stance"], a["reason"]) for a in arts] == [
        ("2.5 Befürworten Sie eine Abgabe?", "JA", None),
        ("2.6 Befürworten Sie, dass auch ausländische Elektrofahrzeuge der Abgabe unterliegen (Ziff. 2.1.4 / Art. 7 EFAG)?",
         "NEIN", "Weil."),
        ("2.7 Befürworten Sie das Verbot?", "JA", "Nur\n120 Fr./t sind tragbar."),  # no question number: kept
        ("2.8 Befürworten Sie eine Pauschale?", "JA", None),
        ("2.9 Befürworten Sie Art. 5?", "NEIN", "Wir lehnen ab.\nArt. 5 ist abzulehnen."),  # a sentence: kept
        ("Anhang 3 (Art. 37 Abs. 3)", "JA", "--\n1. Zustimmung unter folgenden Bedingungen"),  # kept: a heading follows
        ("Ziff. 2 Neue Pflichten", "JA", None),
        ("ausser bei Kleinfahrzeugen?", "NEIN", None)]
