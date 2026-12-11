"""Offline tests for the pure parts of tools/fetch_influence.py (no network)."""
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import fetch_influence as fi  # noqa: E402


@pytest.mark.parametrize("raw, want", [
    ("21.063", "21.063"), ("1991.071", "91.071"), ("zu99.467", "99.467"), ("Zu01.401", "01.401"),
    ("zu 08.473", "08.473"), ("00.073-1", "00.073"), ("13..045", "13.045"), ("00.000", None),
    ("abc", None), ("", None),
])
def test_norm_business(raw, want):
    assert fi.norm_business(raw) == want


@pytest.mark.parametrize("subject, want", [
    ("Schlussabstimmung", True), ("Vote final", True), ("Votazione finale", True),
    ("Gesamtabstimmung", False), ("Ordnungsantrag vor der Schlussabstimmung", False), (None, False),
])
def test_is_final_vote(subject, want):
    assert fi.is_final_vote(subject) is want


@pytest.mark.parametrize("text, want", [
    ("Ja", "yes"), ("Nein", "no"), ("Enthaltung", "abstain"), ("Hat nicht teilgenommen", "absent"),
    ("Entschuldigt gem. Art. 57 Abs. 4", "excused"), ("Die Präsidentin stimmt nicht", "president"),
    ("Demissioniert", "resigned"),
])
def test_nr_decision(text, want):
    assert fi._nr_decision(text) == want


def _vote(council, bill):
    return {"council": council, "bill": bill}


KVG = "Bundesgesetz vom 18. März 1994 über die Krankenversicherung (KVG)"


def test_votes_for_act_matches_by_abbreviation_or_short_title():
    votes = [_vote("NR", "Bundesgesetz über die Krankenversicherung (KVG) (Änderung)"),
             _vote("NR", "Bundesgesetz über das Verwaltungsverfahren")]
    got = fi.votes_for_act("KVG", KVG, votes)
    assert [v["bill"] for v in got] == [votes[0]["bill"]] and got[0]["attributed"]
    got = fi.votes_for_act(None, KVG, [_vote("SR", "Bundesgesetz über die Krankenversicherung. Änderung")])
    assert got[0]["attributed"]


def test_votes_for_act_single_bill_fallback():
    # Amended through another act's annex: one bill per council, titles known -> attributed.
    votes = [_vote("NR", "Bundesbeschluss über X"), _vote("SR", "Bundesbeschluss über X")]
    assert all(v["attributed"] for v in fi.votes_for_act("KVG", KVG, votes))
    # Several bills in a council -> shown, not attributed.
    votes = [_vote("NR", "Bundesgesetz A"), _vote("NR", "Bundesgesetz B")]
    assert not any(v["attributed"] for v in fi.votes_for_act("KVG", KVG, votes))
    # Unknown bill title -> shown, not attributed.
    assert not fi.votes_for_act("KVG", KVG, [_vote("SR", None)])[0]["attributed"]
    # Popular-initiative decrees never change statute law and are dropped.
    votes = [_vote("NR", "Bundesbeschluss über die Volksinitiative «Y»"), _vote("NR", "Bundesgesetz A")]
    got = fi.votes_for_act("KVG", KVG, votes)
    assert [v["bill"] for v in got] == ["Bundesgesetz A"] and got[0]["attributed"]


def test_odata_all_follows_paging():
    pages = {
        "u1": {"d": {"results": [{"a": 1}], "__next": "u2"}},
        "u2": {"d": {"results": [{"a": 2}]}},
        "plain": {"d": [{"a": 3}]},
    }
    with mock.patch.object(fi, "http_get", side_effect=lambda u: json.dumps(pages[u]).encode()):
        assert fi._odata_all("u1") == [{"a": 1}, {"a": 2}]
        assert fi._odata_all("plain") == [{"a": 3}]


def test_fetch_active_acts_status_and_dates(tmp_path):
    E = "https://fedlex.data.admin.ch/eli/cc/"
    s0 = "https://fedlex.data.admin.ch/vocabulary/enforcement-status/0"
    s4 = "https://fedlex.data.admin.ch/vocabulary/enforcement-status/4"
    rows = [
        # explicit in-force status
        {"act": E + "1", "sr": "101", "status": s0, "entry": "", "end": "", "title": "BV", "abbr": "BV"},
        # no status, dates say in force
        {"act": E + "2", "sr": "0.1", "status": "", "entry": "2000-01-01", "end": "", "title": "T", "abbr": ""},
        # no status, ended
        {"act": E + "3", "sr": "0.2", "status": "", "entry": "2000-01-01", "end": "2001-01-01", "title": "X", "abbr": ""},
        # no status, not yet in force
        {"act": E + "4", "sr": "0.3", "status": "", "entry": "2999-01-01", "end": "", "title": "Y", "abbr": ""},
        # duplicate SR: explicit status wins over date-derived
        {"act": E + "5", "sr": "0.1", "status": s0, "entry": "1990-01-01", "end": "", "title": "T2", "abbr": ""},
        # in force today, replaced at the same SR number by an act marked not yet in force
        {"act": E + "6", "sr": "814.621", "status": s0, "entry": "2000-01-01", "end": "", "title": "VGV", "abbr": "VGV"},
        {"act": E + "7", "sr": "814.621", "status": s4, "entry": "2998-01-01", "end": "", "title": "VerpV", "abbr": "VerpV"},
        {"act": E + "8", "sr": "814.621", "status": s4, "entry": "2999-01-01", "end": "", "title": "Later", "abbr": ""},
        # not yet in force, but no date set
        {"act": E + "9", "sr": "0.4", "status": s4, "entry": "", "end": "", "title": "Z", "abbr": ""},
        # in force since 2022, after an act that ended the day before
        {"act": E + "10", "sr": "412.1", "status": s0, "entry": "2022-01-01", "end": "", "title": "New", "abbr": ""},
    ]
    ended = [
        {"act": E + "11", "sr": "412.1", "entry": "2010-01-01", "end": "2021-12-31", "title": "Old", "abbr": "O"},
        # ... which itself replaced an act that ended the day it began
        {"act": E + "14", "sr": "412.1", "entry": "", "end": "2010-01-01", "title": "Oldest", "abbr": ""},
        # ended long before the act in force began: not its direct predecessor
        {"act": E + "12", "sr": "101", "end": "1999-12-31", "title": "aBV", "abbr": "aBV"},
        # the act a not-yet-in-force act replaces keeps that link
        {"act": E + "13", "sr": "814.621", "end": "2000-01-01", "title": "Older", "abbr": ""},
    ]
    with mock.patch.object(fi, "sparql_csv", side_effect=[rows, ended]):
        got = fi.fetch_active_acts(tmp_path)
    assert set(got) == {"101", "0.1", "0.3", "814.621", "412.1"}
    assert got["412.1"]["in_force_from"] == "2022-01-01"
    assert got["412.1"]["replaces"] == {"eli": E + "11", "title": "Old", "abbr": "O", "in_force_from": "2010-01-01",
                                        "replaces": {"eli": E + "14", "title": "Oldest", "abbr": None}}
    assert not fi.is_upcoming(got["412.1"]) and fi.is_upcoming(got["814.621"])
    # marked as fetched before its date, so that a cached catalogue keeps treating it so
    assert got["814.621"]["pending"] and "pending" not in got["412.1"] and "pending" not in got["814.621"]["replaces"]
    assert got["0.1"]["eli"] == E + "5" and got["0.1"]["abbr"] is None
    assert "in_force_from" not in got["101"]
    assert got["0.3"]["in_force_from"] == "2999-01-01" and "replaces" not in got["0.3"]
    # the next act to enter into force takes the SR number, and names the act it replaces
    assert got["814.621"]["eli"] == E + "7" and got["814.621"]["in_force_from"] == "2998-01-01"
    # ... keeping the replaced act's own predecessor, so consultations on either still reach the SR number
    assert got["814.621"]["replaces"]["eli"] == E + "6" and got["814.621"]["replaces"]["abbr"] == "VGV"
    assert got["814.621"]["replaces"]["replaces"]["eli"] == E + "13"
    assert json.loads((tmp_path / fi.CATALOGUE).read_text(encoding="utf-8")) == got


def test_web_url():
    assert fi.web_url("HTTP://SG.CH") == "http://sg.ch"
    assert fi.web_url(" https://Example.ch/Pfad?x=1 ") == "https://example.ch/Pfad?x=1"
    assert fi.web_url("javascript:alert(1)") is None and fi.web_url("https://[broken") is None
    assert fi.web_url("www.example.ch") is None and fi.web_url(None) is None
    assert fi.web_url("https://:443") is None  # a port but no host


def test_consultation_links():
    base, iri = "https://www.fedlex.admin.ch/de/consultation-procedures", "https://fedlex.data.admin.ch/eli/dl/proj/"
    # Listed under the year it opened, not the year in its id.
    assert fi.consultation_page("proj/2021/113/cons_1", "2022-12-21", "2023-04-04", "2026-12-10") == \
        f"{base}/ended/2022#{iri}2021/113/cons_1"
    assert fi.consultation_page("proj/2026/65/cons_1", "2026-09-09", "2026-12-11", "2026-12-10") == \
        f"{base}/ongoing/2026#{iri}2026/65/cons_1"
    assert fi.consultation_page("proj/2026/104/cons_1", None, None, "2026-12-10") == f"{base}/foreseen#{iri}2026/104/cons_1"
    assert fi.consultation_page("proj/2023/84/cons_1", None, None, "2026-12-10") is None  # announced, never opened
    assert fi.filestore_pdf("https://fedlex.data.admin.ch/eli/dl/proj/2022/51/cons_1/doc_7") == (
        "https://www.fedlex.admin.ch/filestore/fedlex.data.admin.ch/eli/dl/proj/2022/51/cons_1/doc_7/de/pdf-a/"
        "fedlex-data-admin-ch-eli-dl-proj-2022-51-cons_1-doc_7-de-pdf-a.pdf")


def test_members_between():
    h = [
        {"person": "1", "committee": "9", "function": "Präsident/in", "from": "2019-12-02", "to": "2021-11-28"},
        {"person": "1", "committee": "9", "function": "Mitglied", "from": "2021-11-29", "to": None},
        {"person": "2", "committee": "9", "function": "Mitglied", "from": "2015-11-30", "to": "2020-01-31"},
        {"person": "3", "committee": "9", "function": "Stellvertreter/in", "from": "2020-01-01", "to": None},
        {"person": "4", "committee": "10", "function": "Mitglied", "from": "2000-01-01", "to": None},
        {"person": "5", "committee": "9", "function": "Mitglied", "from": "2022-06-01", "to": None},
        {"person": "6", "committee": "9", "function": "Mitglied", "from": None, "to": None},
    ]
    # Overlap with the window counts; substitutes, other committees and undated rows do not.
    assert fi.members_between(h, "9", "2020-01-15", "2021-03-01") == {"members": ["1", "2"], "chairs": ["1"]}
    assert fi.members_between(h, "9", "2022-01-01", "2022-06-01") == {"members": ["1", "5"], "chairs": []}
    assert fi.members_between(h, "9", "1990-01-01", "1990-12-31") == {"members": [], "chairs": []}


def test_committed_data_shape():
    core = json.loads((ROOT / "docs" / "data" / "influence.json").read_text(encoding="utf-8"))
    details = json.loads((ROOT / "docs" / "data" / "influence-details.json").read_text(encoding="utf-8"))
    assert details["generated_at"] == core["generated_at"]  # written together
    assert "consultations" not in core and not any("final_votes" in b for b in core["businesses"].values())
    data = fi.merge_output(core, details)
    assert data["license"].startswith("CC BY-SA 4.0")
    acts, biz, comms = data["acts"], data["businesses"], data["committees"]
    persons, orgs = data["persons"], data["organisations"]
    vote_ids = {v["id"] for b in biz.values() for v in b["final_votes"]}
    # No final vote is published that no act refers to.
    assert vote_ids == {v["id"] for a in acts.values() for b in a["businesses"] for v in b["votes"]}
    for act in acts.values():
        assert act["fedlex_url"].startswith("https://www.fedlex.admin.ch/eli/")
        assert "replaces" not in act or "in_force_from" in act
        # An act kept in force may itself have replaced an earlier act: predecessor and successor are independent.
        assert "replaced_by" not in act or (act["replaced_by"]["in_force_from"] and not fi.is_upcoming(act))
        assert fi.PREV not in act["sr"]
        if "cites" in act:
            assert act["sr"] not in act["cites"] and act["cites"] != act["based_on"]
        for parent in act.get("based_on", []):
            assert parent in acts and "based_on" not in acts[parent]
            assert not act["businesses"]
        for b in act["businesses"]:
            assert b["number"] in biz
            assert all(v["id"] in vote_ids and isinstance(v["attributed"], bool) for v in b["votes"])
        for c in act["committees"]:
            assert c["number"] in comms and (c.get("via") is None or c["via"] in act["based_on"])
    # Only businesses some act refers to are published.
    assert set(biz) == {b["number"] for a in acts.values() for b in a["businesses"]}
    for b in biz.values():
        assert b["url"] is None or b["url"].startswith("https://www.parlament.ch/")
        for v in b["final_votes"]:
            assert v["council"] in ("NR", "SR")
            assert set(v["decisions"]) <= set(persons)
            assert set(v["decisions"].values()) <= {
                "yes", "no", "abstain", "absent", "excused", "resigned", "president"}
    for c in comms.values():
        assert set(c["members"]) <= set(persons)
    # Members at the time of a pre-consultation resolve to a sitting member or a former one, never both.
    former = data["former_members"]
    sitting = {p["person_number"] for p in persons.values() if p.get("person_number")}
    assert not sitting & set(former)
    seen = set()
    for b in biz.values():
        for n, pc in b["preconsultations"].items():
            assert n in comms and pc["first"] <= pc["last"]
            assert set(pc["chairs"]) <= set(pc["members"])
            seen |= set(pc["members"])
    assert seen <= sitting | set(former) and set(former) <= seen
    assert data["stats"]["former_members"] == len(former)
    cons = data["consultations"]
    used = {c for a in acts.values() for c in a.get("consultations", [])}
    assert used == set(cons) and data["stats"]["consultations"] == len(cons)
    for c in cons.values():
        assert c["url"] is None or c["url"].startswith("https://www.fedlex.admin.ch/de/consultation-procedures/")
        assert set(c.get("docs", {})) <= {"addressees", "submissions", "result"}
        assert all(u.startswith("https://www.fedlex.admin.ch/filestore/") for u in c.get("docs", {}).values())
    # Every organisation a mandate or badge refers to is in the table, and nothing else.
    refs = {i["org_id"] for p in persons.values() for i in p["interests"]} | {
        m["org_id"] for p in persons.values() for b in p["badges"] for m in b["mandates"]}
    assert refs == set(orgs)
    assert all("legal_form" in o for o in orgs.values())
    assert all(o["legal_form"] in ("Parlamentarische Gruppe", "Parlamentarische Freundschaftsgruppe")
               and o["homepage"].startswith(("http://", "https://")) for o in orgs.values() if "homepage" in o)
    assert data["stats"]["organisations"] == len(orgs) and data["stats"]["persons"] == len(persons)


KVV_PREAMBLE = (
    '<preamble><p>Der Schweizerische Bundesrat,</p><p>gestützt auf Artikel 81 des Bundesgesetzes'
    '<authorialNote><p><ref fedlex:rs="830.1" href="x">SR <b>830.1</b></ref></p></authorialNote> (ATSG),'
    ' auf Artikel 96 des KVG<authorialNote><p><ref fedlex:rs="832.10">SR <b>832.10</b></ref></p></authorialNote>'
    ' und auf Artikel 46a RVOG<authorialNote><p><ref fedlex:rs="172.010">SR <b>172.010</b></ref></p></authorialNote>,'
    '</p></preamble>'
)
BEHIV_PREAMBLE = (
    '<preamble><p>in Ausführung des Behindertengleichstellungsgesetzes vom 13. Dezember 2002'
    '<authorialNote><p><ref href="https://fedlex.data.admin.ch/eli/cc/2003/667">SR 151.3</ref></p>'
    '</authorialNote> (BehiG), verordnet:</p></preamble>'
)


def test_preamble_bases_both_markup_styles():
    assert fi.preamble_bases(KVV_PREAMBLE) == ["830.1", "832.10", "172.010"]
    assert fi.preamble_bases(BEHIV_PREAMBLE) == ["151.3"]
    assert fi.preamble_bases("<preamble><p>verordnet:</p></preamble>") == []


def test_extract_preamble():
    assert fi.extract_preamble("<akn><preamble>x</preamble><body/>") == "<preamble>x</preamble>"
    assert fi.extract_preamble("<akn><preamble>x ...") is None  # cut off: fetch more
    assert fi.extract_preamble("<akn><body>no preamble") == ""
    assert fi.extract_preamble("<akn><meta>") is None


def test_ordinance_parents():
    bases = {
        "832.102": ["830.1", "832.10", "172.010"],  # KVV: generic RVOG dropped
        "832.112.31": ["832.102"],                   # KLV rests on KVV (an ordinance)
        "172.211.21": ["172.010"],                   # only a generic basis: kept
        "999.1": ["999.0"],                          # basis without a parliamentary business
    }
    linked = {"830.1", "832.10", "172.010"}
    assert fi.ordinance_parents("832.102", bases, linked) == ["830.1", "832.10"]
    assert fi.ordinance_parents("832.112.31", bases, linked) == ["830.1", "832.10"]
    assert fi.ordinance_parents("832.112.31", bases, linked, depth=1) == []
    assert fi.ordinance_parents("172.211.21", bases, linked) == ["172.010"]
    assert fi.ordinance_parents("999.1", bases, linked) == []
    assert fi.cited_bases("832.112.31", bases) == ["832.102"]
    assert fi.cited_bases("832.102", bases) == ["830.1", "832.10"]
    assert fi.cited_bases("172.211.21", bases) == ["172.010"]


def test_fetch_preambles_retries_truncated_range(tmp_path, monkeypatch):
    url = fi.FEDLEX_FILESTORE + "x.xml"
    full = ("<akn>" + "ü" * 1000 + "<preamble>p</preamble><body>" + "x" * 70000).encode()[:65536]
    calls = []

    class Resp:
        def __init__(self, body, length, total=None):
            self.status = 206
            self.body, self.headers = body, {"Content-Length": str(length),
                                             "Content-Range": f"bytes 0-{length - 1}/{total or len(full)}"}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n):
            return self.body[:n]

    def urlopen(req, timeout):
        calls.append(req.get_header("Range"))
        # First answer is cut off mid-transfer; the retry delivers the whole range.
        return Resp(full[:20] if len(calls) == 1 else full, len(full))

    monkeypatch.setattr(fi._filestore, "open", urlopen)
    monkeypatch.setattr(fi.time, "sleep", lambda s: None)
    assert fi.fetch_preambles({"1.0": url}, tmp_path) == {"1.0": "<preamble>p</preamble>"}
    assert calls == ["bytes=0-65535", "bytes=0-65535"]
    # Multibyte text filling the whole range is not mistaken for the end of the file.
    no_pre = ("<akn>" + "ü" * 40000).encode()[:65536]
    def short_file(req, timeout):
        body = no_pre if req.get_header("Range") == "bytes=0-65535" else no_pre + b"<body/>"
        return Resp(body, len(body), total=len(no_pre) + 7)
    monkeypatch.setattr(fi._filestore, "open", short_file)
    assert fi.fetch_preambles({"2.0": fi.FEDLEX_FILESTORE + "y.xml"}, tmp_path)["2.0"] == ""
    # The cache is keyed by XML URL: a new consolidation of an act is fetched again.
    assert fi.fetch_preambles({"1.0": url}, tmp_path) == {"1.0": "<preamble>p</preamble>"}
    assert set(json.loads((tmp_path / "fedlex_preambles_by_url.json").read_text(encoding="utf-8"))) == {
        url, fi.FEDLEX_FILESTORE + "y.xml"}


def test_filestore_redirects_stay_on_fedlex():
    h = fi._FilestoreRedirects()
    req = fi.urllib.request.Request(fi.FEDLEX_FILESTORE + "a.xml")
    assert h.redirect_request(req, None, 302, "", {}, fi.FEDLEX_FILESTORE + "b.xml").full_url.endswith("b.xml")
    with pytest.raises(fi.urllib.error.HTTPError):
        h.redirect_request(req, None, 302, "", {}, "https://example.org/b.xml")


def test_file_size():
    assert fi.file_size(206, {"Content-Range": "bytes 0-65535/123456"}) == 123456
    assert fi.file_size(206, {"Content-Range": "bytes 0-65535/*"}) is None
    assert fi.file_size(200, {"Content-Length": "500"}) == 500
    assert fi.file_size(200, {}) is None


def test_short_partial_response_is_not_cached_as_no_preamble(tmp_path, monkeypatch):
    class Resp:
        status = 206
        headers = {"Content-Length": "100", "Content-Range": "bytes 0-99/1000000"}
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n):
            return b"<akn>" + b"x" * 95  # complete as advertised, but only part of the file

    monkeypatch.setattr(fi._filestore, "open", lambda req, timeout: Resp())
    with pytest.raises(SystemExit):
        fi.fetch_preambles({"3.0": fi.FEDLEX_FILESTORE + "z.xml"}, tmp_path)
    assert json.loads((tmp_path / "fedlex_preambles_by_url.json").read_text(encoding="utf-8")) == {}


def test_keep_in_force():
    P = fi.PREV
    # Upcoming X, Y, Z each cite the next, Z cites Q, which has a business; the acts in force at X, Y and Z
    # have businesses of their own. Two steps reach Q from Y and Z, but X needs three: X keeps its act in force.
    fallbacks = {"X": "X" + P, "Y": "Y" + P, "Z": "Z" + P}
    direct = {"Q", "X" + P, "Y" + P, "Z" + P}
    bases = {"X": ["Y"], "Y": ["Z"], "Z": ["Q"]}
    assert fi.keep_in_force(fallbacks, direct, {"X", "Y", "Z"}, bases) == {"X"}
    # Without Q, none of them can be linked, so all three keep their act in force. (Keeping only Z would
    # let Y and X reach its business; erring towards the act in force still leaves every SR number a page.)
    assert fi.keep_in_force(fallbacks, direct - {"Q"}, {"X", "Y", "Z"}, bases) == {"X", "Y", "Z"}
    # An upcoming act with a business of its own always stands.
    assert fi.keep_in_force({"A": "A" + P}, {"A", "A" + P}, set(), {}) == set()
    # Keeping the act in force at B gives B other bases, which cuts C's path through B: C is kept too.
    fallbacks = {"B": "B" + P, "C": "C" + P}
    ordinances = {"B", "B" + P, "C", "C" + P}
    bases = {"B": ["Q"], "B" + P: ["R"], "C": ["B"], "C" + P: []}
    assert fi.keep_in_force(fallbacks, {"Q"}, ordinances, bases) == set()
    assert fi.keep_in_force(fallbacks, set(), ordinances, bases) == {"B", "C"}
    # A, in force, cites B, whose act in force has a business. The upcoming act at B has none and reaches Q
    # only through C, so A would need three steps: B keeps its act in force, through which A reaches one.
    fallbacks = {"B": "B" + P}
    ordinances = {"A", "B", "C"}
    bases = {"A": ["B"], "B": ["C"], "C": ["Q"]}
    assert fi.keep_in_force(fallbacks, {"Q", "B" + P}, ordinances, bases) == {"B"}
    # With a business of its own, the upcoming act at B stands, and A reaches it directly.
    assert fi.keep_in_force(fallbacks, {"Q", "B", "B" + P}, ordinances, bases) == set()
    # Where the act in force at B has no business either, keeping it would not help A.
    assert fi.keep_in_force(fallbacks, {"Q"}, ordinances | {"B" + P}, bases) == set()
    # Two steps: A cites D, which cites B. The upcoming act at B has no business and reaches Q in one step, so
    # D reaches Q in two, but A would need three: B keeps its act in force, which A reaches in two.
    bases = {"A": ["D"], "D": ["B"], "B": ["Q"]}
    assert fi.keep_in_force(fallbacks, {"Q", "B" + P}, {"A", "D", "B"}, bases) == {"B"}
    # The act in force at B may itself reach a business only through what it cites: A still reaches it.
    bases = {"A": ["B"], "B": ["C"], "C": ["Q"], "B" + P: ["R"]}
    assert fi.keep_in_force(fallbacks, {"Q", "R"}, {"A", "B", "C", "B" + P}, bases) == {"B"}
    # Two SR numbers on A's old path, both replaced: A cites B, whose act in force cites R, whose act in force
    # has a business. The upcoming acts at B (through C) and R reach Q, but A only through both old acts.
    fallbacks = {"B": "B" + P, "R": "R" + P}
    bases = {"A": ["B"], "B": ["C"], "C": ["Q"], "B" + P: ["R"], "R": ["Q"]}
    assert fi.keep_in_force(fallbacks, {"Q", "R" + P}, {"A", "B", "C", "R", "B" + P}, bases) == {"B", "R"}
    assert fi.basis_paths("A", {"A": ["B", "Q"], "B": ["R", "S"]}, {"Q", "R"}) == [["B", "R"], ["Q"]]


def test_act_record_names_replacements_shallowly():
    old = {"eli": "e/1", "title": "Old", "abbr": "O", "in_force_from": "2000-01-01", "replaces": {"eli": "e/0", "title": "Older", "abbr": None}}
    new = {"eli": "e/2", "title": "New", "abbr": "N", "in_force_from": "2999-01-01", "replaces": old}
    rec = fi.act_record("1.1", new)
    assert rec["in_force_from"] == "2999-01-01"
    assert rec["replaces"] == {"abbr": "O", "title": "Old", "eli": "e/1", "fedlex_url": fi.reader_url("e/1")}
    assert "in_force_from" not in fi.act_record("1.1", {"eli": "e/3", "title": "T", "abbr": None})


def test_split_output_round_trips():
    out = {"generated_at": "t", "stats": {}, "consultations": {"c": {"title": "x"}},
           "businesses": {"1": {"title": "a", "final_votes": [{"id": "v"}]}, "2": {"title": "b", "final_votes": []}}}
    core, details = fi.split_output(out)
    assert core["businesses"] == {"1": {"title": "a"}, "2": {"title": "b"}} and "consultations" not in core
    assert details["final_votes"] == {"1": [{"id": "v"}]}
    assert fi.merge_output(core, details) == out
    assert fi.details_path(Path("docs/data/influence.json")) == Path("docs/data/influence-details.json")
