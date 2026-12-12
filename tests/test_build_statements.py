import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_statements as bs  # noqa: E402


@pytest.mark.parametrize("raw, name", [
    ("01_Kanton Aargau_Stn_2026.02.11", "Kanton Aargau"),
    ("022_220914_GL_Kanton Glarus_Vernehmlassungsantwort", "GL Kanton Glarus Vernehmlassungsantwort"),
    ("1010 ZH Staatskanzlei des Kantons Zürich 2022.04.28", "ZH Staatskanzlei des Kantons Zürich"),
    ("AG.pdf", "AG"),
    ("Kantonales Elektrizitätswerk Nidwalden (EWN)", "Kantonales Elektrizitätswerk Nidwalden (EWN)"),
    ("Page 1", None),
    (None, None),
])
def test_clean_name(raw, name):
    assert bs.clean_name(raw) == name


@pytest.mark.parametrize("raw, cat", [
    ("1. Kantone (21)", "Kantone"),
    ("1. Stellungnahmen Kantone / Cantons / Cantoni", "Kantone"),
    ("Stellungnahmen Gesamtschweizerische Dachverbände der Wirtschaft / associations faîtières de l'économie",
     "Gesamtschweizerische Dachverbände der Wirtschaft"),
    ("03 Gesamtschweizerische Dachverbände der Wirtschaft", "Gesamtschweizerische Dachverbände der Wirtschaft"),
    ("Bund / Kantone", "Bund / Kantone"),
    ("12_Weitere Vernehmlassungsteilnehmende_Privatpersonen", "Weitere Vernehmlassungsteilnehmende Privatpersonen"),
    (None, None),
])
def test_clean_category(raw, cat):
    assert bs.clean_category(raw) == cat


def _sender(name, cat, overall=None, articles=()):
    acts = {"1": {"title": "Verordnung", "overall": overall, "reason": None,
                  "articles": [{"title": t, "stance": s, "counter_proposal": None, "reason": None} for t, s in articles]}}
    return {"name": name, "category": cat, "acts": acts if overall or articles else {}}


def test_summarize_counts_stances_and_keeps_senders():
    senders = [
        _sender("01_Kanton Bern", "1. Kantone (2)", "Zustimmung", [("Art. 1", "Zustimmung"), ("Art. 2", "Ablehnung")]),
        _sender("Kanton Uri", "1. Kantone (2)", "Ablehnung", [("Art. 1", "Ablehnung")]),
        _sender("SVP", "2. Parteien"),
    ]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 12)
    assert out["acts"] == {"1": {"title": "Verordnung", "overall": {"Zustimmung": 1, "Ablehnung": 1}, "articles": [
        {"title": "Art. 1", "stances": {"Zustimmung": 1, "Ablehnung": 1}},
        {"title": "Art. 2", "stances": {"Ablehnung": 1}}]}}
    assert out["senders"] == [
        {"name": "Kanton Bern", "category": "Kantone", "form": True, "overall": {"1": "Zustimmung"}},
        {"name": "Kanton Uri", "category": "Kantone", "form": True, "overall": {"1": "Ablehnung"}},
        {"name": "SVP", "category": "Parteien"}]
    assert (out["sources"], out["pages"], out["version"]) == (["u"], 12, bs.VERSION)


def test_build_skips_current_summaries_prunes_and_indexes(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    (tmp_path / "proj_2020_9_cons_1.json").write_text("{}")  # no longer on the site
    reads = []

    def read(cid, url, work, deadline):
        reads.append(url)
        if url == "bad":
            raise OSError("cut off")
        return [_sender("Kanton Bern", "Kantone", "Zustimmung")], 3

    todo = {"proj/2025/2/cons_1": ["a", "b"], "proj/2025/1/cons_1": ["c"], "proj/2025/3/cons_1": ["bad"]}
    written, failed = bs.build(todo, 3600, read=read)
    assert (written, failed, reads) == (2, ["proj/2025/3/cons_1"], ["a", "b", "c", "bad"])
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "index.json", "proj_2025_1_cons_1.json", "proj_2025_2_cons_1.json"]
    two = json.loads((tmp_path / "proj_2025_2_cons_1.json").read_text())
    assert (len(two["senders"]), two["pages"]) == (2, 6)
    index = json.loads((tmp_path / "index.json").read_text())
    assert index["consultations"] == {"proj/2025/1/cons_1": {"senders": 1, "form": 1},
                                      "proj/2025/2/cons_1": {"senders": 2, "form": 2}}

    # a second run reads only what is missing or whose PDFs changed
    reads.clear()
    todo["proj/2025/1/cons_1"] = ["c2"]
    bs.build(todo, 3600, read=read)
    assert reads == ["c2", "bad"]

    # --only builds one consultation and keeps the others, but not one whose PDFs changed: what was
    # corrected or withdrawn is not served until it is read again
    reads.clear()
    todo["proj/2025/2/cons_1"] = ["a", "b2"]
    bs.build(todo, 3600, read=read, only="proj/2025/1/cons_1")
    assert reads == []
    assert (tmp_path / "proj_2025_1_cons_1.json").exists()
    assert not (tmp_path / "proj_2025_2_cons_1.json").exists()
    assert list(json.loads((tmp_path / "index.json").read_text())["consultations"]) == ["proj/2025/1/cons_1"]


def test_build_gives_each_read_a_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    monkeypatch.setattr(bs.time, "monotonic", lambda: 100.0)
    seen = []
    bs.build({"proj/2025/1/cons_1": ["a"]}, 60, read=lambda c, u, w, d: seen.append(d) or ([], 1), grace_s=30)
    assert seen == [190.0]


def test_main_keeps_the_summaries_when_fedlex_answers_with_almost_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    for n in range(4):
        (tmp_path / f"proj_2025_{n}_cons_1.json").write_text("{}")
    details = tmp_path / "details.json"
    details.write_text(json.dumps({"consultations": {"proj/2025/1/cons_1": {"start": "2025-01-01"}}}))
    monkeypatch.setattr(bs, "DETAILS", details)
    monkeypatch.setattr(bs, "statements_urls", lambda: {"proj/2025/1/cons_1": ["a"]})
    monkeypatch.setattr(sys, "argv", ["build_statements.py"])
    with pytest.raises(SystemExit, match="keeping them all"):
        bs.main()
    assert len(list(tmp_path.glob("proj_*.json"))) == 4


@pytest.mark.parametrize("raw, stance", [
    ("Zustimmung", "Zustimmung"), ("Rückmeldung eingeben", None), ("(Dropdown auswählen)", None),
    ("(Dropdown auswählen) Zustimmung", "Zustimmung"), ("x" * 61, None), (None, None),
])
def test_clean_stance(raw, stance):
    assert bs.clean_stance(raw) == stance


def test_summarize_drops_form_prompts_long_titles_annexes_and_refusals():
    senders = [
        _sender("Kanton Genf", "Kantone", "Rückmeldung eingeben", [("A" * 300, "Zustimmung"), ("Art. 2", "Rückmeldung eingeben")]),
        _sender("Kanton GE Annexe", "Kantone"),
        _sender("Kt. ZG Verzicht auf STN", "Kantone"),
        {**_sender(None, "Kantone"), "waiver": True},  # a refusal the parser marked
        _sender("Kanton Uri", "Kantone"),
        _sender("Inhaltsverzeichnis", None),
        _sender("Kanton Uri", "Kantone"),  # its second document
    ]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 12)
    assert out["acts"]["1"]["overall"] == {}
    assert out["acts"]["1"]["articles"] == [{"title": "A" * 199 + "…", "stances": {"Zustimmung": 1}}]
    assert [s["name"] for s in out["senders"]] == ["Kanton Genf", "Kanton Uri"]
    assert out["senders_checked"]


def test_summarize_counts_a_senders_documents_once():
    senders = [_sender(n, "Kantone") for n in
               ["Kanton NW Brief", "Kanton NW FB", "LU 01", "LU 02 FDK", "Kanton ZH Brief", "Kanton UR", "SO 01"]]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 20)
    assert [s["name"] for s in out["senders"]] == ["Kanton NW", "LU", "Kanton ZH Brief", "Kanton UR", "SO 01"]


@pytest.mark.parametrize("names, pages, ok", [
    (["Kanton Bern", "Kanton Uri", "SVP"], 30, True),
    (["Kantone", "Parteien", "Verbände"], 30, False),  # group headings
    (["STN Organisationen", "Kanton Bern", "Kanton Uri"], 30, False),
    (["A-B", "C-L", "M-Q", "R-Z"] + [f"Firma {n}" for n in range(30)], 300, False),  # 4 of 34: over a tenth
    (["Kanton Bern", "1. Grundsätzliche Bemerkungen", "Art. 7"] + [f"Firma {n}" for n in range(5)], 40, False),
    ([f"Firma {n}" for n in range(9)] + ["Datenschutz"], 40, True),  # one in ten is let through
    (["Kanton Bern", "Allgemein", "Allgemein", "Allgemein", "Kanton Uri"] + [f"F{n}" for n in range(30)], 40, False),
    (["Stellungnahme von"], 1944, False),  # 1,944 pages for one sender
    (["Kanton Bern", "Kanton Uri"], 95, False),  # rather two groups: 47 pages a sender
    (["Kanton Bern", None, None, None], 20, False),  # mostly unnamed
    ([], 100, False),
])
def test_senders_checked(names, pages, ok):
    assert bs.senders_checked([{"name": n, "category": None} for n in names], pages) is ok


def test_an_unchecked_list_keeps_only_the_form_submissions():
    senders = [_sender("Kantone", None), _sender("Parteien", None),
               _sender(None, None), _sender("Swissgrid AG", None, "Zustimmung")]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 40)
    assert not out["senders_checked"]
    assert out["senders"] == [{"name": "Swissgrid AG", "category": None, "form": True, "overall": {"1": "Zustimmung"}}]
    assert bs.index_entry(out) == {"senders": None, "form": 1}
    nothing = bs.summarize("proj/2025/1/cons_1", ["u"], [_sender("Kantone", None)], 40)
    assert bs.index_entry(nothing) is None  # nothing to show: not listed


def test_build_stops_starting_consultations_after_the_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    written, failed = bs.build({"proj/2025/1/cons_1": ["a"]}, -1, read=lambda *a: ([], 0))
    assert (written, failed) == (0, [])
    assert json.loads((tmp_path / "index.json").read_text())["consultations"] == {}


def test_wanted_keeps_the_sites_consultations_since_2021_newest_first():
    details = {"consultations": {"proj/2020/1/cons_1": {"start": "2020-05-01"},
                                 "proj/2021/1/cons_1": {"start": "2021-03-01"},
                                 "proj/2024/1/cons_1": {"start": "2024-03-01"},
                                 "proj/2024/2/cons_1": {"start": "2024-04-01"}}}
    urls = {"proj/2020/1/cons_1": ["x"], "proj/2021/1/cons_1": ["y"], "proj/2024/1/cons_1": ["z"], "proj/9/9/cons_1": ["q"]}
    assert list(bs.wanted(details, urls)) == ["proj/2024/1/cons_1", "proj/2021/1/cons_1"]


def test_summarize_leaves_out_waivers_and_non_answers():
    senders = [
        _sender("Kanton Bern", "Kantone", "Zustimmung"),
        _sender("Kanton Uri", "Kantone", "Verzicht auf Stellungnahme (durch VE)"),  # a waiver through the form
        _sender("Kanton Zug", "Kantone", "Keine Rückmeldung", [("Art. 1", "Ablehnung")]),  # answers an article
        _sender("Kanton Glarus", "Kantone", "Rückmeldung eingeben"),  # sent the form, answered in prose
        _sender("KKJPD", "Verzichte"), _sender("Kanton Bern (Verzicht)", "Kantone"), _sender("Begleitmail zu Stretto", None),
    ]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 12)
    assert [(s["name"], s.get("overall")) for s in out["senders"]] == [
        ("Kanton Bern", {"1": "Zustimmung"}), ("Kanton Zug", None), ("Kanton Glarus", None)]
    assert out["acts"]["1"]["overall"] == {"Zustimmung": 1}
    assert bs.index_entry(out) == {"senders": 3, "form": 3}
    # unchecked, the form submission without an overall answer is still listed and counted
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders + [_sender("Kantone", None)] * 3, 400)
    assert not out["senders_checked"] and bs.index_entry(out) == {"senders": None, "form": 3}


def test_summarize_counts_a_senders_documents_once_wherever_they_are():
    senders = [_sender(n, "Organisationen") for n in
               ["1a SGV", "Kanton Bern", "1b SGV", "A4a BPUK", "A4b BPUK", "SSK Brief FR", "SSK", "2Beilage", "Foulards Violets", "Foulards Violets"]]
    senders.append(_sender("Foulards Violets", "Weitere"))  # the same name in another category
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 20)
    assert [s["name"] for s in out["senders"]] == ["SGV", "Kanton Bern", "BPUK", "SSK", "Foulards Violets"]


def test_summarize_leaves_the_few_headings_out_of_a_checked_list():
    names = ["interessierte Kreise Zusammenfassung", "Sammelmappe3"] + [f"Firma {chr(65 + n // 26)}{chr(65 + n % 26)}" for n in range(30)]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], [_sender(n, None) for n in names], 60)
    assert out["senders_checked"] and len(out["senders"]) == 30


def test_summarize_keeps_articles_apart_whose_titles_are_cut_alike():
    senders = [_sender("A", None, None, [("T" * 199 + "01", "Zustimmung")]),
               _sender("B", None, None, [("T" * 199 + "02", "Ablehnung")])]
    arts = bs.summarize("proj/2025/1/cons_1", ["u"], senders, 4)["acts"]["1"]["articles"]
    assert [a["stances"] for a in arts] == [{"Zustimmung": 1}, {"Ablehnung": 1}]
    assert {a["title"] for a in arts} == {"T" * 199 + "…"}


def test_summarize_drops_acts_without_answers():
    senders = [_sender("Kanton Bern", None, "Keine Rückmeldung", [("Art. 1", "Rückmeldung eingeben")])]
    senders[0]["acts"]["1"]["articles"][0]["stance"] = "Rückmeldung eingeben"
    out = bs.summarize("proj/2025/1/cons_1", ["u"], senders + [_sender("Kantone", None)] * 3, 400)
    assert out["acts"] == {} and bs.index_entry(out) == {"senders": None, "form": 1}


def test_build_keeps_summaries_when_many_seem_to_have_left(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    for n in range(10):
        (tmp_path / f"proj_2020_{n}_cons_1.json").write_text("{}")
    bs.build({"proj/2025/1/cons_1": ["a"]}, 3600, read=lambda *a: ([], 1))
    assert len(list(tmp_path.glob("proj_2020_*.json"))) == 10


def test_group_bookmarks_are_headings_but_senders_named_sn_are_not():
    for name in ["SN Kantone", "SN Übrige", "SN politische Parteien, Dachverbände Wirtschaft und Gemeinden"]:
        assert bs.HEADING.match(name), name
    assert not bs.HEADING.match("SN Energie AG")


def test_summarize_counts_the_documents_of_one_submission_once():
    names = [("RRB-2025-0786-Missiv", "Zürich"), ("RRB-2025-0786 Fragebogen (002)", "Zürich"),
             ("RRB 2025 0454 250826 RRB Missiv Änderung der VRV", "Thurgau"), ("RRB 2025 0454 250826 Fragebogen", "Thurgau"),
             ("113Schreiben DEK an SBFI", None), ("113Antwortformular DEK Kanton TG", None), ("114Stellungnahme TG", None), ("14Seite 12 NZZ", None), ("27a Die Mitte", None), ("27b Grüne", None),
             ("SSK Brief", None), ("SSK", "Bern"),
             ("1. EWZ, 20220518 Stellungnahme ewz", "Bern"), ("2. EWZ, 20220518 Details", "Bern"),
             ("PastedGraphic-2", "Bern"), ("Scan0047", "Bern")]
    out = bs.summarize("proj/2025/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 20)
    assert [s["name"] for s in out["senders"]] == [
        "RRB-2025-0786-Missiv", "RRB 2025 0454 250826 RRB Missiv Änderung der VRV", "113Schreiben DEK an SBFI",
        "114Stellungnahme TG", "14Seite 12 NZZ", "27a Die Mitte", "27b Grüne", "SSK Brief", "SSK", "1. EWZ, 20220518 Stellungnahme ewz"]


def test_alphabetical_bundles_are_headings():
    for name in ["VCS AundB", "VCS CbisF", "M-Q"]:
        assert bs.HEADING.match(name), name
    assert not bs.HEADING.match("VCS Sektion Glarus")


def test_sender_base_drops_brackets_around_the_name():
    assert bs.sender_base("2a (BE)") == "BE"
    assert bs.sender_base("1a SGV") == "SGV"


def test_summarize_merges_a_bundles_enclosures_by_serial_number():
    names = [("15 OW-#1249197-v1-Vernehmlassung BAG", None), ("15b OW-#1248659-v1-Mitbericht LdU", None),
             ("01 Kanton AG", None), ("01 Kanton AI", None),
             ("27a Die Mitte", None), ("27b Grüne", None),
             ("2 Kanton BE", None), ("2a Kanton GE", None)]
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 20)
    assert [s["name"] for s in out["senders"]] == [
        "OW-#1249197-v1-Vernehmlassung BAG", "Kanton AG", "Kanton AI", "27a Die Mitte", "27b Grüne",
        "Kanton BE", "2a Kanton GE"]


def test_a_skipped_waiver_does_not_carry_its_serial():
    rows = [_sender("01 Kanton BE", "Kantone"), _sender("15 Partei Verzicht", "Parteien"), _sender("15b Kanton OW", "Kantone")]
    rows[1]["waiver"] = True
    out = bs.summarize("proj/2021/1/cons_1", ["u"], rows, 20)
    assert [s["name"] for s in out["senders"]] == ["Kanton BE", "15b Kanton OW"]


def test_a_skipped_row_with_another_serial_ends_the_serial_run():
    rows = [_sender("15 Kanton BE", "Kantone"), _sender("16 Kanton UR", "Kantone"), _sender("15b Verband X", "Kantone")]
    rows[1]["waiver"] = True
    out = bs.summarize("proj/2021/1/cons_1", ["u"], rows, 20)
    assert [s["name"] for s in out["senders"]] == ["Kanton BE", "15b Verband X"]


def test_summarize_merges_a_repeated_serial_only_where_each_sender_has_one():
    names = [(f"{n} {v}", None) for n, v in enumerate(["SGB", "SBV", "VCS", "WWF", "TCS", "SVP", "SP", "FDP", "GLP", "EVP", "BDP"], 1)] + [
        ("58 2021-07-06 Brief BAG Henkel", None), ("58 Henkel AG Vernehmlassung", None)]
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 40)
    assert [s["name"] for s in out["senders"]][-1] == "Brief BAG Henkel"
    assert len(out["senders"]) == 12
    # two senders that share a number by mistake stay two
    names = names[:11] + [("6 NW", None), ("6 Stellungnahme OW", None)]
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 40)
    assert [s["name"] for s in out["senders"]][-2:] == ["NW", "Stellungnahme OW"]
    names = names[:11] + [("19 Stellungnahme Staatskanzlei Thurgau", None), ("19 Stellungnahme Staatskanzlei TI", None)]
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 40)
    assert len(out["senders"]) == 13
    names = names[:11] + [("19 Alpha AG", None), ("19 Beta AG", None)]  # a legal form names no sender
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 40)
    assert len(out["senders"]) == 13
    names = [(f"01_Kanton {c}", "Kantone") for c in ["AG", "AI", "AR", "BE", "BL", "BS", "FR", "GE", "GL", "GR", "JU"]]
    out = bs.summarize("proj/2021/1/cons_1", ["u"], [_sender(n, c) for n, c in names], 40)
    assert len(out["senders"]) == 11
