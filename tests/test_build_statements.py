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
        {"name": "Kanton Bern", "category": "Kantone", "overall": {"1": "Zustimmung"}},
        {"name": "Kanton Uri", "category": "Kantone", "overall": {"1": "Ablehnung"}},
        {"name": "SVP", "category": "Parteien"}]
    assert (out["sources"], out["pages"], out["version"]) == (["u"], 12, bs.VERSION)


def test_build_skips_current_summaries_prunes_and_indexes(tmp_path, monkeypatch):
    monkeypatch.setattr(bs, "OUT", tmp_path)
    (tmp_path / "proj_2020_9_cons_1.json").write_text("{}")  # no longer on the site
    reads = []

    def read(cid, url, work):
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

    # --only builds one consultation and keeps the others
    reads.clear()
    todo["proj/2025/2/cons_1"] = ["a", "b2"]
    bs.build(todo, 3600, read=read, only="proj/2025/1/cons_1")
    assert reads == []
    assert (tmp_path / "proj_2025_2_cons_1.json").exists()
    assert "proj/2025/2/cons_1" not in json.loads((tmp_path / "index.json").read_text())["consultations"]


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
