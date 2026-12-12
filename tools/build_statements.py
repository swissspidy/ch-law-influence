#!/usr/bin/env python3
"""Small summaries of the statements of public consultations, for the site.

For each consultation on the site that opened since SINCE and whose statements Fedlex publishes as
PDF, writes docs/data/statements/<id>.json: who sent a statement (by category) and, where they used
the federal online form, how many agreed or disagreed with each act and article. The PDFs (up to
500 MB each, 20 GB in all) are read with tools/parse_statements.py and deleted again; a summary
keeps the URLs it was built from, so a consultation is read again only when they change.
docs/data/statements/index.json lists the summaries, so the site asks only for those that exist.

    python tools/build_statements.py --budget-minutes 60
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_influence as fi  # noqa: E402
import parse_statements as ps  # noqa: E402

SINCE = "2021-01-01"  # older bundles rarely have bookmarks that name the senders
VERSION = 4  # bump when the summary layout or the parser changes, to rebuild every summary
OUT = fi.ROOT / "docs/data/statements"
DETAILS = fi.ROOT / "docs/data/influence-details.json"


def statements_urls() -> dict[str, list[str]]:
    """Consultation id -> URLs of its German statements PDFs, in one query."""
    q = """PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
SELECT ?id ?url WHERE {
  ?c a jolux:Consultation ; jolux:eventId ?id ; jolux:hasSubTask ?t .
  ?t a jolux:PositionStatementPublication ; jolux:opinionHasDraftRelatedDocument ?d .
  ?d jolux:isRealizedBy ?e . ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> ;
     jolux:isEmbodiedBy/jolux:isExemplifiedBy ?url .
}"""
    out: dict[str, set[str]] = collections.defaultdict(set)
    for r in fi.sparql_csv(q):
        if r["url"].endswith(".pdf"):
            out[r["id"]].add(r["url"])
    return {cid: sorted(urls) for cid, urls in out.items()}


def file_name(cid: str) -> str:
    return cid.replace("/", "_") + ".json"


# File names that bundles use as bookmarks: "01_Kanton Aargau_Stn_2026.02.11.pdf", "022_220914_GL_..."
DATE = r"(?:\d{4}[.-]\d\d[.-]\d\d|\d\d?\.\d\d?\.\d{2,4}|\d{6,8})"


def clean_name(name: str | None) -> str | None:
    """A sender's bookmark without file-name clutter: extension, underscores, leading serial numbers,
    trailing dates. None for a bookmark that names no sender ("Page 1")."""
    if not name:
        return None
    s = re.sub(r"\.(pdf|docx?|msg|txt)$", "", name.strip(), flags=re.I).replace("_", " ")
    s = re.sub(rf"^(?:(?:\d+|{DATE})\s+)+", "", s)  # "022 220914 GL Kanton Glarus" -> "GL Kanton Glarus"
    s = re.sub(rf"(?:\s+(?:Stn|{DATE}))+$", "", s)  # "Kanton Aargau Stn 2026.02.11" -> "Kanton Aargau"
    s = re.sub(r"\s+", " ", s).strip(" -")
    return None if not s or re.fullmatch(r"(?:Page|Seite) \d+", s) else s


def clean_category(cat: str | None) -> str | None:
    """A category bookmark without numbering, counts and translations: "1. Kantone (21)" -> "Kantone",
    "1. Stellungnahmen Kantone / Cantons / Cantoni" -> "Kantone"."""
    if not cat:
        return None
    s = re.sub(r"^\s*\d+[.)]?\s+", "", cat.replace("_", " ").strip())
    s = re.sub(r"\s*\(\d+\)$", "", s)
    s = re.sub(r"^Stellungnahmen\s+(?=\S)", "", s)
    parts = s.split(" / ")
    if len(parts) >= 3 or (len(parts) == 2 and parts[1][:1].islower()):  # German / French (/ Italian)
        s = parts[0]
    return s.strip() or None


def clean_stance(stance: str | None) -> str | None:
    """A form's answer, or None for a field left as the form's prompt ("Rückmeldung eingeben") or
    text that is no answer at all."""
    s = re.sub(r"^\(Dropdown auswählen\)\s*", "", stance or "").strip()
    return None if not s or s == "Rückmeldung eingeben" or NON_ANSWER.match(s) or len(s) > 60 else s


# Answers that say the sender gives none: not counted as a stance, and a submission with nothing else
# is a waiver, not a statement
NON_ANSWER = re.compile(r"^(?:Keine Rückmeldung|Keine Angabe|Verzicht auf Stellungnahme)(?: \(durch VE\))?$")


def clean_title(title: str | None, limit: int = 200) -> str | None:
    """An act's or article's title, cut short where the parser ran on into the text that follows."""
    if not title or len(title) <= limit:
        return title
    return title[:limit - 1].rstrip() + "…"


# Bookmarks that are part of another sender's statement, or no statement: "Kanton GE Annexe", "Kt. ZG Verzicht auf STN"
NOT_A_SENDER = re.compile(r"(?<![^\W\d_])(?:Annexe?s?|Anh[aä]nge?|Beilagen?)\b|\bVerzicht|\bBegleitmail", re.I)
# A file name a scanner or a mail program gave, which names no sender: an attachment of the one before
NO_NAME = re.compile(r"^(?:PastedGraphic|Scan|IMG|DSC|Dokument|Document|Unbenannt|Untitled)[-_ ]?\d*$", re.I)
# Bookmarks of a bundle's own pages: its contents, cover, list of senders
OWN_PAGES = re.compile(r"^(?:Inhalt.*|Deckblatt|Titelblatt|Übersicht.*|Auflistung.*|Verzeichnis.*|Liste\b.*"
                       r"|(?:Vernehmlassungs)?[Tt]eilnehmende.*|Teilnehmer.*|Zusammenstellung.*|\d+)$", re.I)
# What tells one sender's documents apart: "Kanton NW Brief" / "Kanton NW FB", "LU 01" / "LU 02 FDK"
DOCUMENT = re.compile(r"\s+(?:0?\d\b.*|Brief|Begleitbrief|Begleitschreiben|FB|Fragebogen|Formular|Antwortformular"
                      r"|Stellungnahme|Synopse|Vernehmlassungsantwort|\(?(?:DE|FR|IT|d|f|i)\)?)$", re.I)


def sender_base(name: str) -> str:
    """A sender's name without the labels of one of its documents: "1a SGV" or "A4a SGV" -> "SGV", "SGV Brief FR" -> "SGV"."""
    base = re.sub(r"^[A-Z]{0,2}\d+[a-z]\s+", "", name)  # "1a SGV", "A4a BPUK"
    while (shorter := DOCUMENT.sub("", base).strip()) and shorter != base:
        base = shorter
    if m := re.fullmatch(r"\((.+)\)", base):
        base = m.group(1)  # "2a (BE)" -> "BE", not "(BE)"
    return base or name


# the document part of a file name: "RRB-2025-0786-Missiv", "RRB 2025 0454 Fragebogen", "113Schreiben DEK"
DOCUMENT_TAIL = re.compile(r"[\s_-]*(?:\b|(?<=\d))(?:RRB[\s_-]+)?(?:Missiv|Schreiben|Begleitschreiben|Begleitbrief|Brief"
                           r"|Fragebogen|Antwortformular|Antwortenblatt|Formular)\b.*$", re.I)


def _words(name: str) -> set[str]:
    """The words of a name that can tell its sender ("henkel", "vdk", "lu"), without the generic ones."""
    return {w for w in re.findall(r"[^\W\d_]{2,}", name.lower()) if w not in GENERIC_WORDS}


CANTON_CODE = re.compile(r"\b(ZH|BE|LU|UR|SZ|OW|NW|GL|ZG|FR|SO|BS|BL|SH|AR|AI|SG|GR|AG|TG|TI|VD|VS|NE|GE|JU)\b")


def _other_canton(a: str, b: str) -> bool:
    """Whether two names name different cantons ("2 Kanton AG", "2a Kanton BE"): two senders, whatever
    their serials say. An enclosure need not repeat its sender ("57b … Stellungnahme ChemV")."""
    ca, cb = set(CANTON_CODE.findall(a)), set(CANTON_CODE.findall(b))
    return bool(ca and cb and not ca & cb)


GENERIC_WORDS = {"stellungnahme", "vernehmlassung", "vernehmlassungsantwort", "brief", "schreiben", "begleitschreiben",
                 "formular", "fragebogen", "antwortformular", "mail", "kanton", "kantons", "canton", "cantone", "kt",
                 "bag", "bundesamt", "der", "die", "das", "des", "zur", "zum", "und", "de", "fr", "it", "du", "la",
                 "le", "et", "von", "an", "lettre", "annexe", "beilage", "anhang", "rrb", "stn", "consultation",
                 "staatskanzlei", "standeskanzlei", "kantonskanzlei", "landeskanzlei", "ratskanzlei", "chancellerie",
                 "cancelleria", "regierungsrat", "regierungsrates", "conseil", "état", "etat", "consiglio", "stato",
                 # legal forms and words many organisations share
                 "ag", "sa", "gmbh", "sàrl", "sarl", "kg", "kgaa", "co", "inc", "ltd", "eg", "verein", "verband",
                 "genossenschaft", "stiftung", "association", "fondation", "schweiz", "schweizer", "schweizerische",
                 "schweizerischer", "suisse", "svizzera", "swiss"}


# a bundle's serial number: "15 OW-…" then "15b OW-…" (its enclosure) are one submission (not "2 Kanton AG"
# and "2a Kanton BE", which name two cantons), and so are
# two documents numbered "58" that share a name ("Henkel") where (nearly) every sender has a number of
# its own; "27a Die Mitte" and
# "27b Grüne" are two, and so are "01_Kanton AG" and "01_Kanton AI" (a category's number)
SERIAL = re.compile(r"^(\d{1,3})([a-z]?)\s")  # not a date: "2025 05 08 …"


def same_submission(prev: str, name: str) -> bool:
    """Whether two bookmarks in a row are documents of one submission: the same glued number
    ("3Stellungnahme …", "3Antwortformular") or the same name before a document label."""
    lead = re.compile(r"^(\d+)(?=[^\W\d_]{3})")  # not "27a Die Mitte"
    if (a := lead.match(prev)) and (b := lead.match(name)):
        return a.group(1) == b.group(1)
    numbered = re.compile(r"^\d+[.)]\s*([^,]{3,}),")  # "1. EWZ, 20220518 Stellungnahme", "2. EWZ, … Details"
    if (a := numbered.match(prev)) and (b := numbered.match(name)):
        return a.group(1).strip() == b.group(1).strip()
    a, b = DOCUMENT_TAIL.sub("", prev).strip(), DOCUMENT_TAIL.sub("", name).strip()
    return a == b and len(a) >= 3 and (a != prev or b != name)


# Bookmarks that head a group or a section rather than name a sender
HEADING = re.compile(r"""^(?:(?:STN|SN|Stellungnahmen?)\s+)?(?:
    (?:der\s+)?(?:Kantone?|(?:politische\s+)?Parteien\b.*|(?:Dach)?verbände|Organisationen|Weitere\b.*|Übrige\b.*
     |Interessierte\s+Kreise.*|Gesamtschweizerische\b.*|In\s+der\s+Bundesversammlung\b.*|Privatpersonen|Einzelpersonen)
  | (?:.*\s)?[A-ZÄÖÜ]\s*(?:[-–]|bis|und)\s*[A-ZÄÖÜ]     # an alphabetical range: "M-Q", "VCS CbisF"
  | \d+(?:\.\d+)*\.?(?:\s.*)?                         # a number, or a numbered heading: "1. Grundsätzliche Bemerkungen"
  | (?:Art\.?|Artikel)\s*\d.*
  | Stellungnahmen?(?:\s+von)? | Allgemeine?\s+Bemerkungen.* | Grundsätzliche\s+Bemerkungen.* | Gesamtwürdigung
  | .*\bZusammenfassung.* | Sammelmappe\s*\d* | Begleitmail.* | Einleitung | Ausgangslage | Fazit | Schlussbemerkungen? | Inhalt.* | Auflistung.*
  | Begleitschreiben.* | Antwortformular.* | Fragebogen.* | Mesdames.* | Sehr\s+geehrte.* | img\d*.* | Datenschutz
)$""", re.X | re.I)


def senders_checked(rows: list[dict], pages: int) -> bool:
    """Whether a bundle's sender list looks like one: bookmarks often head groups or the sections of a
    letter instead of naming its sender, and such a list is not published. A form submission's name
    comes from its contact page and needs no check."""
    if not rows or pages / len(rows) > 30:
        return False
    names = [r["name"] for r in rows if not r.get("form")]
    named = [n for n in names if n]
    if len(names) - len(named) > len(names) / 2:  # mostly documents without a name
        return False
    if sum(1 for n in named if HEADING.match(n)) > len(named) / 10:
        return False
    return all(k < 3 for k in collections.Counter(named).values())  # a heading that every letter repeats


def summarize(cid: str, urls: list[str], senders: list[dict], pages: int) -> dict:
    """The parsed senders of one consultation -> the summary the site shows."""
    acts: dict[str, dict] = {}
    for s in senders:
        for n, a in s.get("acts", {}).items():
            act = acts.setdefault(n, {"title": None, "overall": collections.Counter(), "articles": {}})
            act["title"] = act["title"] or clean_title(a["title"])
            if stance := clean_stance(a["overall"]):
                act["overall"][stance] += 1
            for art in a["articles"]:
                if stance := clean_stance(art["stance"]):  # counted by the whole title, shown shortened
                    act["articles"].setdefault(art["title"] or "(no title)", collections.Counter())[stance] += 1
    rows: list[dict] = []
    row_serial = None  # the serial of the last row kept, not of a waiver skipped since
    serials = [m.group(1) for x in senders if (m := SERIAL.match((x["name"] or "").replace("_", " ").strip()))]
    numbered_each = len(serials) >= 10 and len(set(serials)) >= 0.8 * len(serials)  # not "01_" for a whole category
    for s in senders:
        row = {"name": clean_name(s["name"]), "category": clean_category(s["category"])}
        serial = SERIAL.match((s["name"] or "").replace("_", " ").strip())
        if s.get("acts"):  # an online-form submission: named on its contact page
            row["form"] = True
            overall = {n: v for n, a in s["acts"].items() if (v := clean_stance(a["overall"]))}
            if overall:
                row["overall"] = overall
            elif s.get("waiver") or any(re.search(r"\bVerzicht", a["overall"] or "") for a in s["acts"].values()):
                continue  # it waives its statement
            rows.append(row)
            row_serial = serial
            continue
        name = row["name"]
        if s.get("waiver") or re.search(r"\bVerzicht", row["category"] or "") or name and (
                NOT_A_SENDER.search(name) or OWN_PAGES.match(name) or NO_NAME.match(name)):
            if serial and row_serial and serial.group(1) != row_serial.group(1):
                row_serial = None  # "15 A", a skipped "16 …", "15b B": not adjacent any more
            continue
        if name and rows and (last := rows[-1]) and not last.get("form") and last["name"] and \
                last["category"] == row["category"] and (same_submission(last["name"], name) or (
                    row_serial and serial and serial.group(1) == row_serial.group(1) and not row_serial.group(2)
                    and (serial.group(2) or numbered_each and _words(last["name"]) & _words(name))
                    and not _other_canton(last["name"], name))):
            if sender_base(last["name"]) == sender_base(name):
                last["name"] = sender_base(name)  # "LU 01" and "LU 02 FDK" -> "LU"
            if name == DOCUMENT_TAIL.sub("", last["name"]).strip():
                last["name"] = name  # the bookmark that names the sender alone
            continue  # the next document of the submission just listed
        if name and (same := next((r for r in rows if not r.get("form") and r["name"] and (
                r["name"] == name or (r["category"] == row["category"]
                                      and sender_base(r["name"]) == sender_base(name)))), None)):
            if same["name"] != name:
                same["name"] = sender_base(name)  # another document of a sender listed already
            continue
        rows.append(row)
        row_serial = serial
    checked = senders_checked(rows, pages)
    if checked:  # a list with hardly any headings: leave those few out
        rows = [r for r in rows if r.get("form") or not (r["name"] and HEADING.match(r["name"])
                                                         and not r["name"][0].isdigit())]
    return {
        "consultation": cid,
        "version": VERSION,
        "sources": urls,
        "pages": pages,
        # unchecked: only the form submissions, whose names come from their contact pages
        "senders_checked": checked,
        "senders": rows if checked else [r for r in rows if r.get("form")],
        "acts": {n: {"title": a["title"], "overall": dict(a["overall"].most_common()),
                     "articles": [{"title": clean_title(t), "stances": dict(c.most_common())}
                                  for t, c in a["articles"].items()]}
                 for n, a in sorted(acts.items(), key=lambda kv: int(kv[0])) if a["overall"] or a["articles"]},
    }


def read_pdf(cid: str, url: str, work: Path, deadline: float | None = None) -> tuple[list[dict], int]:
    """Download one statements PDF, parse it and delete it: (senders, pages). Gives up at `deadline`
    (time.monotonic()), so a slow file cannot keep a run from committing what it has done."""
    pdf = work / "statements.pdf"
    left = lambda: None if deadline is None else max(1.0, deadline - time.monotonic())  # noqa: E731
    try:
        ps.download(url, pdf, deadline=deadline)
        pages, outline = ps.pdf_pages(pdf, timeout=left()), ps.pdf_outline(pdf, timeout=left())
    finally:
        pdf.unlink(missing_ok=True)
    senders = ps.find_senders(outline, pages)
    for s in senders:
        s.update(ps.parse_statement(pages[s["first_page"] - 1:s["last_page"]]))
    return senders, len(pages)


def write_json(path: Path, data: dict) -> None:
    """Compact, and atomic, so the site never serves a half-written file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".part")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def is_current(path: Path, urls: list[str]) -> bool:
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return old.get("version") == VERSION and old.get("sources") == urls


def index_entry(summary: dict) -> dict | None:
    """What the site needs before it loads a summary: enough for its one-line description. senders is
    None where the bundle's list did not pass the checks; no entry where nothing else was read either."""
    form = sum(1 for s in summary["senders"] if s.get("form"))
    if not summary["senders_checked"] and not form and not summary["acts"]:
        return None
    return {"senders": len(summary["senders"]) if summary["senders_checked"] else None, "form": form}


def wanted(details: dict, urls: dict[str, list[str]]) -> dict[str, list[str]]:
    """The site's consultations since SINCE that have statements PDFs, newest first."""
    cons = details["consultations"]
    ids = [cid for cid, c in cons.items() if (c.get("start") or "") >= SINCE and urls.get(cid)]
    ids.sort(key=lambda cid: cons[cid].get("start") or "", reverse=True)
    return {cid: urls[cid] for cid in ids}


def build(todo: dict[str, list[str]], budget_s: float, read=read_pdf, only: str | None = None,
          grace_s: float = 1800) -> tuple[int, list[str]]:
    """Summaries for `todo` (or just `only`) that are missing or out of date, until the time budget
    runs out (a consultation already started gets `grace_s` more); then the index of every summary
    in `todo`. Returns (summaries written, consultations that failed)."""
    OUT.mkdir(parents=True, exist_ok=True)
    t0, written, failed = time.monotonic(), 0, []
    deadline = t0 + budget_s + grace_s
    with tempfile.TemporaryDirectory() as work:
        for cid, urls in todo.items():
            path = OUT / file_name(cid)
            if (only and cid != only) or is_current(path, urls):
                continue
            if time.monotonic() - t0 > budget_s:
                print("[statements] time budget used; the rest waits for the next run", file=sys.stderr)
                break
            print(f"[statements] {cid}: {len(urls)} PDF(s)", file=sys.stderr)
            try:
                senders, pages = [], 0
                for url in urls:
                    s, n = read(cid, url, Path(work), deadline)
                    senders += s
                    pages += n
            except Exception as e:  # one unreadable PDF must not stop the others
                print(f"[statements] {cid}: {e!r}", file=sys.stderr)
                failed.append(cid)
                continue
            write_json(path, summarize(cid, urls, senders, pages))
            written += 1
    # Index only current summaries. Drop the files of consultations that left the site, and of those
    # whose PDFs changed and were not read again (yet): what was corrected or withdrawn stays not served.
    # Fedlex can answer with less than it holds: if many consultations seem to have left, keep them.
    index = {}
    names = {file_name(c): c for c in todo}
    files = sorted(OUT.glob("proj_*.json"))
    gone = [p for p in files if p.name not in names]
    keep_gone = len(gone) > max(5, len(files) // 10)
    if keep_gone:
        print(f"[statements] {len(gone)} summaries no longer wanted: kept, check the Fedlex answer", file=sys.stderr)
    for path in files:
        cid = names.get(path.name)
        if cid is None and keep_gone:
            continue
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        if cid is None or old.get("sources") != todo[cid]:
            path.unlink()
        elif old.get("version") == VERSION and (entry := index_entry(old)):
            index[cid] = entry
    write_json(OUT / "index.json", {"version": VERSION, "since": SINCE, "consultations": index})
    return written, failed


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--budget-minutes", type=float, default=60,
                    help="stop starting new consultations after this long (default 60)")
    ap.add_argument("--only", help="build this consultation only, e.g. proj/2025/57/cons_1")
    args = ap.parse_args()
    details = json.loads(DETAILS.read_text(encoding="utf-8"))
    todo = wanted(details, statements_urls())
    have = len(list(OUT.glob("proj_*.json")))
    if len(todo) < have / 2:  # e.g. an empty answer from Fedlex: not a reason to delete the summaries
        sys.exit(f"[statements] only {len(todo)} consultations to summarise, against {have} summaries: "
                 "keeping them all; check the Fedlex query")
    if args.only and args.only not in todo:
        sys.exit(f"{args.only}: not on the site, or no statements PDF")
    written, failed = build(todo, args.budget_minutes * 60, only=args.only)
    print(f"[statements] {written} summaries written, {len(failed)} failed: {failed}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
