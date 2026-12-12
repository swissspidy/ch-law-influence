#!/usr/bin/env python3
"""Proof of concept: the statements (Stellungnahmen) of a federal consultation as structured records.

Fedlex publishes the statements of a consultation only as one PDF per language, which can run to
thousands of pages. Consultations run through the federal online tool (consultations.admin.ch) print
every statement in the same form, so the PDF can be read back into records:

    sender (from the PDF's bookmarks, with its category: cantons, parties, ...)
      act ("Rückmeldung zum 2.Erlass: Verordnung über Verpackungen ...")
        overall stance and reason ("Rückmeldung zur Gesamtvorlage", "Begründung")
        per article: title, stance ("Akzeptanz"), counter-proposal, reason

Statements sent by email are appended as attachments, which the PDF holds as page images: for those
only the sender, the attachment's name and its number of pages are known (no OCR here).

Usage: python tools/parse_statements.py proj/2025/57/cons_1 [--search Carbotech] [--act 2]
Needs pdftotext and pdftohtml (poppler-utils). The PDF and the parsed records are cached under data/influence/statements/.
"""
import argparse
import collections
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_influence as fi  # noqa: E402

CACHE = fi.ROOT / "data" / "influence" / "statements"
DL = "https://fedlex.data.admin.ch/eli/dl/"

FOOTER = re.compile(r"^\s*(\d+ / \d+|(?:Erstellungsdatum|Eingereicht am) \d\d\.\d\d\.\d{2,4}, \d\d:\d\d)\s*$")
ACT = re.compile(r"^Rückmeldung (?:zum (\d+)\.Erlass|zu):\s*(.*)$")  # "zu:" when there is one act
SECTION = re.compile(r"^(?:Erlass Nr\.\s*(\d*)\s*)?(Generelle|Detaillierte) Stellungnahme$")
FIELD = re.compile(r"^(Rückmeldung zur Gesamtvorlage|Begründung:|Begründung|Titel|Akzeptanz|(?:Anpassungen / )?Gegenvorschlag|Anhang:?)(?: (.*))?$")
LABEL_ALIAS = {"Anpassungen / Gegenvorschlag": "Gegenvorschlag", "Anhang": "Anhang:"}  # 2024 tool
OUTLINE = re.compile(r'<(outline)>|</(outline)>|<item page="(\d+)">(.*?)</item>', re.S)


def statements_pdf_urls(cid: str, lang: str = "DEU") -> list[str]:
    """URLs of the PDFs with the statements of consultation `cid` (e.g. proj/2025/57/cons_1); a few
    consultations split them over several files."""
    q = f"""PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
SELECT ?url WHERE {{
  <{DL}{cid}/cons-pos> jolux:opinionHasDraftRelatedDocument ?d .
  ?d jolux:isRealizedBy ?e . ?e jolux:language <http://publications.europa.eu/resource/authority/language/{lang}> ;
     jolux:isEmbodiedBy/jolux:isExemplifiedBy ?url .
}}"""
    return sorted({r["url"] for r in fi.sparql_csv(q) if r["url"].endswith(".pdf")})


MAX_ATTEMPTS = 50  # per download, however far each one gets: a 500 MB file arrives in a few


def download(url: str, path: Path, deadline: float | None = None) -> None:
    """Stream `url` to `path` (statement PDFs reach 500 MB), via a temporary file so a cut-off
    download is never taken for a complete one. A connection that drops part way is resumed
    with a range request rather than started over: the largest files rarely arrive in one go. No
    retry starts after `deadline` (time.monotonic())."""
    # a staging file of its own, so concurrent runs never write into the file being checked
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".part")
    os.close(fd)
    tmp = Path(name)
    state = {"validator": None, "best": 0}
    try:
        failures = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                expected = _before(deadline, _fetch_into, url, tmp, state, deadline)
                check_complete(tmp, expected)
                tmp.replace(path)
                return
            except Exception:
                # an attempt that got further than any before is progress, not another failure
                size = tmp.stat().st_size
                if size > state["best"]:
                    state["best"], failures = size, 0
                else:
                    failures += 1
                if failures == 4 or attempt == MAX_ATTEMPTS or (
                        deadline is not None and time.monotonic() + 5 * failures >= deadline):
                    raise
                time.sleep(5 * failures)
    finally:
        tmp.unlink(missing_ok=True)


def _before(deadline: float | None, fn, *args):
    """fn(*args), given up at `deadline`: a request runs in a thread of its own, so a server that
    sends its headers or body a byte at a time cannot hold the caller past the deadline. The thread
    is a daemon: one left waiting on a socket ends with its socket timeout or with the process."""
    if deadline is None:
        return fn(*args)
    out: dict = {}

    def run():
        try:
            out["value"] = fn(*args)
        except BaseException as e:  # noqa: BLE001 -- handed to the caller
            out["error"] = e

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive():
        raise TimeoutError("download deadline passed")
    if "error" in out:
        raise out["error"]
    return out["value"]


def _staged(tmp: Path, mode: str):
    """The staging file opened to write ("wb") or append ("ab"), never created: once `download` has
    removed it, a request still running past its deadline fails instead of leaving a new one."""
    f = tmp.open("r+b")  # raises FileNotFoundError when the file is gone
    if mode == "wb":
        f.truncate()
    else:
        f.seek(0, os.SEEK_END)
    return f


def _fetch_into(url: str, tmp: Path, state: dict, deadline: float | None = None) -> int:
    """Append the rest of `url` to the bytes `tmp` holds, or fetch it whole; return its full size
    (0 if the server does not say). A resume names the file it continues (If-Range), so a file
    replaced meanwhile comes whole instead of being spliced onto the old one's start."""
    have = tmp.stat().st_size
    headers = {"User-Agent": fi.UA}
    if have and state["validator"]:
        headers["Range"] = f"bytes={have}-"
        headers["If-Range"] = state["validator"]
    try:
        # the socket timeout bounds each wait for data: never longer than the time left
        wait = 600 if deadline is None else max(1.0, min(600.0, deadline - time.monotonic()))
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=wait)
    except urllib.error.HTTPError as e:
        if e.code == 416:  # the saved bytes do not fit the file any more: start again (the
            _staged(tmp, "wb").close()  # largest size so far stays, so this cannot repeat forever)
            state["validator"] = None
        raise
    with resp:
        if resp.status == 206:
            m = re.match(r"bytes (\d+)-\d+/(\d+)", resp.headers.get("Content-Range", ""))
            if not m or int(m.group(1)) != have:
                raise OSError("unexpected range in the response")
            mode, total = "ab", int(m.group(2))
        else:  # the whole file: the first request, a server that ignores ranges, or a changed file
            mode, total = "wb", int(resp.headers.get("Content-Length") or 0)
        with _staged(tmp, mode) as f:
            if mode == "wb":  # only once the old bytes are gone: a resume must name the file it continues
                state["validator"] = resp.headers.get("ETag") or resp.headers.get("Last-Modified")
            # read1 returns what has arrived instead of waiting for a full chunk, so a server that
            # trickles bytes is checked against the deadline between every few bytes
            while chunk := resp.read1(1 << 16):
                f.write(chunk)
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError("download deadline passed")
    return total


def check_complete(path: Path, expected: int = 0) -> None:
    """Raise unless `path` holds a whole PDF: a connection that closes early can end a download
    without an error."""
    size = path.stat().st_size
    if expected and size != expected:
        raise OSError(f"download cut off: {size} of {expected} bytes")
    with path.open("rb") as f:
        f.seek(max(0, size - 1024))
        if b"%%EOF" not in f.read():
            raise OSError("download cut off: no end-of-file marker")


def pdf_pages(path: Path, timeout: float | None = None) -> list[str]:
    """The text of each page in content order (-raw): the forms put each label before its whole
    value, even where the layout centres the label beside a long value."""
    out = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", str(path), "-"],
                         check=True, capture_output=True, timeout=timeout).stdout.decode("utf-8")
    return out.split("\f")[:-1] if out.endswith("\f") else out.split("\f")


def pdf_outline(path: Path, timeout: float | None = None) -> list[tuple[int, int, str]]:
    """The PDF's bookmarks as (depth, page, title), via pdftohtml (poppler-utils, like pdftotext)."""
    run = subprocess.run(["pdftohtml", "-xml", "-i", "-stdout", "-f", "1", "-l", "1", str(path)],
                         capture_output=True, timeout=timeout)
    if run.returncode:  # e.g. a PDF that forbids copying text: treat it as having no bookmarks
        print(f"[pdftohtml] no bookmarks read: {run.stderr.decode('utf-8', 'replace').strip()[:200]}",
              file=sys.stderr)
        return []
    xml = run.stdout.decode("utf-8", "replace")
    out, depth = [], 0
    for m in OUTLINE.finditer(xml):
        if m.group(1):
            depth += 1
        elif m.group(2):
            depth -= 1
        else:
            out.append((depth, int(m.group(3)), html.unescape(re.sub(r"<[^>]+>", "", m.group(4))).strip()))
    return out


def _sender_level(outline: list[tuple[int, int, str]]) -> int:
    return _sender_levels(outline)[0]


def _sender_levels(outline: list[tuple[int, int, str]]) -> tuple[int, set[int]]:
    """The first bookmark depth, from the top, where most bookmarks have no children; a top level of
    a few bookmarks (the bundle's title, a blank page) over ten times as many, at most three levels
    deeper, is no sender level, though the senders among its leaves stay (the thin levels). Deeper
    outlines are a PDF's structure tree, not senders."""
    count, parents_of_kids = collections.Counter(), collections.Counter()
    for i, (depth, _, _) in enumerate(outline):
        count[depth] += 1
        parents_of_kids[depth] += i + 1 < len(outline) and outline[i + 1][0] > depth
    level, thin = min(count, default=0), set()
    while level < max(count, default=0):
        if parents_of_kids[level] < count[level] / 2:
            if not (parents_of_kids[level] and max(count) - level <= 3
                    and count[level] * 10 <= sum(n for d, n in count.items() if d > level)):
                break
            thin.add(level)
        level = min(d for d in count if d > level)
    return level, thin


# What a bookmark at the sender level can be besides a sender's name. Bundles merge each letter
# with its own bookmarks and file their senders under category bookmarks at varying depths, so a
# title is judged by what it says. Underscores count as spaces; numbering ("02_", "1.", "5.1") and
# a bundle's prefixes ("STN", "PDF", "Alle") are ignored.
_NUMBERING = r"(?:(?:\d+(?:\.\d+)*|[A-Z]|[IVX]+)(?:[.)][\s-]*|[\s-]+)|\d+(?=[^\W\d_]))?"
CATEGORY_BOOKMARK = re.compile(
    rf"^{_NUMBERING}(?:(?:STN|PDF|Alle|Stellungnahmen?)\s+)*"
    r"(?:Kantone(?: inkl\. Konferenzen)?|Cantons|Cantoni|"
    r"(?:In der Bundesversammlung vertretenen? |Ständige )?(?:politische )?Parteien|Partis(?: politiques)?|Partiti(?: politici)?|"
    r"(?:Gesamtschweizerische |Weitere |Übrige |Andere )?(?:Dach|Spitzen|Wirtschafts|Fach)?verbände\b[^/]*|"
    r"(?:Weitere |Übrige |Andere |Sonstige |Nicht offiziell angeschriebene )?(?:interessierte )?"
    r"(?:Kreise|Organisationen|Teilnehmende|Vernehmlassungsteilnehmende|Vernehmlassungsteilnehmer|Stellungnahmen)"
    r"(?: (?:und|\+) Private| [IVX]+)?|"
    r"Interkantonale Organisationen|Kommissionen(?: und Konferenzen)?|(?:Kantonale )?Konferenzen|"
    r"Übrige|Andere|Weitere|Private|Privatpersonen|Einzelpersonen|(?:Eidgenössische )?Gerichte|Behörden|"
    r"Gemeinden|Städte|Wirtschaft|Unternehmen|Firmen|Vereine|Milieux intéressés|Autres(?: milieux)?|Associations|Organisations|"
    r"Frei eingegangene Stellungnahmen\b.*|Verzichte\b.*)"
    r"(?:\s*\([^)]*\))?(?:\s+(?:VNL|Vernehmlassung|Publikation|Zusammenstellung)\b.*|\s+-\s+VNL\b.*)?"
    r"(?:\s*/.*)?(?:\.pdf)?$", re.I)
RANGE_BOOKMARK = re.compile(r"^[A-ZÄÖÜ]\s*[-–]\s*[A-ZÄÖÜ](?:\.pdf)?$")  # "A-B", "M-Q": senders by name
# a heading of the letter a sender's bookmark opens: it starts no sender of its own
HEADING_BOOKMARK = re.compile(
    rf"^{_NUMBERING}(?:Kapitel:?\s*)?(?:"
    r"(?:Allgemeine|Grundsätzliche|Generelle|Einleitende|Einzelne|Weitere|Ihre übrigen|Abschliessende|Detaillierte)\s+"
    r"(?:Bemerkungen|Anmerkungen|Betrachtungen|Erwägungen)|Bemerkungen\b|Anmerkungen\b|Remarques\b|Osservazioni\b|"
    r"Considerazioni\b|Einleitung|Vorbemerkung|Ausgangslage|Fazit|Gesamtwürdigung|Würdigung|Schlussbemerkung|"
    r"Schlussfolgerung|Zusammenfassung|Conclusions?\b|Conclusioni|Grundsätzliches|Grundsatz\b|Anträge?\b|Begründung|"
    r"Art\.?\s*\d|Artikel\s+\d|Zu Art|Abs\.\s*\d|Abschnitt|Section\b|Sezione\b|Erläuternde[rn]? Bericht|"
    r"Rapport explicatif|Rapporto esplicativo|Datenschutz\b|Das Wichtigste|Handlungsbedarf|Introduction|Généralités|Absender\b)", re.I)
# front matter of the bundle: a list of the senders, a table of contents, a cover page
FRONT_BOOKMARK = re.compile(
    rf"^{_NUMBERING}(?:Inhaltsverzeichnis|Inhalt|Table des matières|Deckblatt|Titelblatt|Auflistung der Stellungnahmen|"
    r"Liste der\b|Teilnehmerliste|Übersicht|Liste des participants|file:)", re.I)
# a bookmark that opens a document without naming its sender
GENERIC_BOOKMARK = re.compile(
    r"^(?:(?:Page|Seite) 1|-+|\d+|Document|NewDocument|Dokument|Figure|img\d*|.?\.pdf|Stellungnahme(?: von)?:?|"
    r"Vernehmlassung(?:santwort)?|Consultation|Prise de position|Mesdames,? Messieurs,?|Sehr geehrte.*|Madame(?:,? Monsieur)?,?|"
    r"Untitled|Unbenannt|Page vierge|Leerseite|Leere Seite|Blank page|(?:An|Von|Cc|Betreff|Gesendet):.*|.*:)$", re.I)
# a bookmark gathering several senders' documents under the name of the file they were merged into
BUNDLE_BOOKMARK = re.compile(r"Sammelmappe|Zusammenfassung|Zusammenstellung|(?:^|[\W_])Alle$", re.I)
PAGE_BOOKMARK = re.compile(r"^(?:Page|Seite) \d+$", re.I)  # a page of the document before
ANNEX_WORD = re.compile(r"(?<![^\W_])(?:Anhang|Annexe?|Beilagen?|Anlage|Allegato|Fragebogen|Questionnaire|"
                        r"Antwortformular|Antwortenblatt|Formular|Begleitschreiben|Brief)(?![^\W_])", re.I)
WAIVER = re.compile(r"Verzicht|verzichte|\brenonce|\brinuncia|keine Stellungnahme|keine Bemerkungen", re.I)
_STOP = {"kanton", "kantons", "canton", "cantone", "kt", "stn", "der", "die", "das", "des", "zur", "zum", "zu", "und",
         "de", "du", "la", "le", "les", "et", "di", "von", "vernehmlassung", "stellungnahme", "regierungsrat",
         "regierungsrats", "pdf", "rrb", "consultation", "prise", "position"}


def _norm(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\u200b-\u200d\ufeff]", "", title).replace("_", " ")).strip()


def bookmark_kind(title: str) -> str:
    """What a bookmark at the sender level stands for: "sender", "category", "range" (an
    alphabetical range of senders), "front" (list of senders, contents), "heading" (a heading inside
    a letter), "page" (a later page of the document before), "generic" (a document whose
    bookmark names no sender) or "section" (of a form submission: find_senders decides)."""
    t = _norm(title)
    if SECTION_BOOKMARK.match(t):
        return "section"
    if PAGE_BOOKMARK.match(t) and not re.match(r"^(?:Page|Seite) 1$", t, re.I):
        return "page"
    if GENERIC_BOOKMARK.match(t):
        return "generic"
    if RANGE_BOOKMARK.match(t):
        return "range"
    if CATEGORY_BOOKMARK.match(t):
        return "category"
    if FRONT_BOOKMARK.match(t):
        return "front"
    if HEADING_BOOKMARK.match(t) or re.search(r"\((?:Art|Artikel|art)\.?\s*\d", t):
        return "heading"  # also a title that cites an article: "Kantonswechsel (Art. 75a VE-AsylG)"
    if len(t) >= 200 and " / " not in t:
        return "generic"  # a paragraph of text (cut off at 250 characters), not a name
    return "sender"


def _key(title: str) -> list[str]:
    """The distinctive words of a title, to tell whether an enclosure belongs to the sender before."""
    t = ANNEX_WORD.sub(" ", title)
    words = re.findall(r"[^\W\d_]+", t.lower())
    return [w for w in words if w not in _STOP and (len(w) > 1)]


def _same_sender(a: list[str], b: list[str]) -> bool:
    """Whether two titles' distinctive words name the same sender: their first three alike, as far
    as both have them, the last up to a misspelt ending ("Aarau" / "Aargau")."""
    n = min(3, len(a), len(b))
    return n > 0 and a[:n - 1] == b[:n - 1] and a[n - 1][:3] == b[n - 1][:3]


def _outline_entries(outline: list[tuple[int, int, str]]) -> tuple[list[dict], dict[int, str]]:
    """Bookmarks taken for senders, in page order, before their titles are judged, and the category
    bookmarks by page. The sender level is the first from the top where most bookmarks have no
    children; a bookmark at that level whose title names a category is one, and its children are
    the senders; a bookmark whose children read like its siblings (same leading word as many of
    them) holds senders filed one level too deep."""
    level, thin = _sender_levels(outline)
    lead = lambda t: (re.findall(r"[^\W\d_]+", t.lower()) or [""])[0]  # noqa: E731
    sibling_lead = collections.Counter(lead(t) for d, _, t in outline if d == level)
    at_level = {_norm(t).lower() for d, _, t in outline if d == level}
    kids: dict[int, list[int]] = collections.defaultdict(list)
    stack: list[int] = []
    for i, (depth, _, _) in enumerate(outline):
        while stack and outline[stack[-1]][0] >= depth:
            stack.pop()
        if stack:
            kids[stack[-1]].append(i)
        stack.append(i)
    parent_of = {k: i for i, ks in kids.items() for k in ks if outline[k][0] == outline[i][0] + 1}
    numbered = re.compile(r"^\d+[\s_.-]")

    def is_group(i: int) -> bool:
        """A bookmark that only gathers senders: no pages of its own before its first child, children
        that are mostly senders, each on a page of its own, and the bookmark either named like a
        bundle ("Sammelmappe3", "interessierte Kreise_Zusammenfassung"), numbered like category
        bookmarks beside it ("07_Elektrizitätswirtschaft" next to "02_Politische_Parteien"), or
        holding many ("Alters- und Pflegeheime"). A letter whose bookmark holds its few documents
        ("EKF_DE", "EKF_FR") is no group."""
        depth, page, title = outline[i]
        direct = [k for k in kids[i] if outline[k][0] == depth + 1]
        if len(direct) < 2 or outline[direct[0]][1] != page:
            return False
        named = [k for k in direct if bookmark_kind(outline[k][2]) == "sender" and not ANNEX_WORD.search(outline[k][2])]
        pages = [outline[k][1] for k in direct]
        if len(named) * 3 < len(direct) * 2 or len(set(pages)) != len(pages):
            return False
        parts = [k for k in direct if re.match(r"(?:\d+\.\d+|Folie\b|Slide\b|IMG[_ ]|DSC|Scan|Seite\b)", outline[k][2], re.I)]
        if len(parts) * 2 >= len(direct):
            return False  # the sections, slides or scanned pages of one document
        papers = [k for k in direct if re.search(r"Kurzfassung|Studie|Analyse|Nachtrag|Weisung|Bericht|Synopse|"
                                                 r"Präsentation|Auszug|^[A-Z0-9_-]{10,}$", outline[k][2])]
        if len(papers) * 3 >= len(direct):
            return False  # one sender's studies and papers
        if re.search(r"\d{4}[._-]\d{2}|\d{1,2}\.\d{1,2}\.\d{2,4}|\b(?:Stn|Stellungnahme)\b", title):
            return False  # one submission, dated or called a statement: its documents
        if BUNDLE_BOOKMARK.search(_norm(title)) or len(direct) >= 5:
            return True
        siblings = [k for k, p in parent_of.items() if p == parent_of.get(i)] if i in parent_of else \
            [k for k, (d, _, _) in enumerate(outline) if d == depth and k not in parent_of]
        return bool(numbered.match(title)) and any(
            k != i and numbered.match(outline[k][2]) and bookmark_kind(outline[k][2]) == "category" for k in siblings)

    def nameless(i: int) -> bool:
        """A file merged in without a name (".pdf") whose bookmarks name senders, not its headings."""
        if not re.fullmatch(r"\.?pdf|", _norm(outline[i][2]), re.I):
            return False
        direct = [k for k in kids[i] if outline[k][0] == outline[i][0] + 1]
        if not direct or outline[direct[0]][1] != outline[i][1]:
            return False  # its first page is its own: one submission, or the end of the one before would take it
        named = [k for k in direct if bookmark_kind(outline[k][2]) in ("sender", "category", "range") or nameless(k)]
        return bool(named) and len(named) * 2 >= len(direct)  # files without names can nest: ".pdf" > ".pdf" > "A-G.pdf"

    entries, groups, parents = [], {}, {}
    promote: dict[int, str | None] = {}  # child index -> its category, for senders one level too deep
    for i, (depth, page, title) in enumerate(outline):
        parents[depth] = title
        for d in [d for d in parents if d > depth]:
            del parents[d]
        parent = parents.get(max((d for d in parents if d < depth), default=-1))
        if depth < level:
            leaf = not (i + 1 < len(outline) and outline[i + 1][0] > depth)
            if depth in thin and leaf and bookmark_kind(title) == "sender" and re.search(r"[^\W\d_]{3}", title):  # not "K1"
                entries.append({"title": title, "category": parent, "page": page})  # a letter beside the bundle
            else:
                groups[page] = title
            continue
        inner = [k for k in kids[i] if outline[k][0] == depth + 1]
        if i in promote and inner and (nameless(i) or bookmark_kind(title) in ("category", "range") or is_group(i)):
            for k in inner:  # a group inside a category: its children are the senders
                promote[k] = title if bookmark_kind(title) == "category" else promote[i]
            continue
        if i in promote:
            entries.append({"title": title, "category": promote[i], "page": page, "promoted": True})
            continue
        if depth != level:
            continue
        direct = [k for k in kids[i] if outline[k][0] == depth + 1]
        kind = bookmark_kind(title)
        if direct and nameless(i):
            for k in direct:
                promote[k] = parent
            continue
        if direct and (kind == "category" or (kind == "sender" and is_group(i))):
            outer = parent if kind == "sender" and parent and (bookmark_kind(parent) == "category" or (
                numbered.match(parent) and not BUNDLE_BOOKMARK.search(_norm(parent)))) else title
            groups[page] = outer  # contact pages in the group take the same category
            for k in direct:  # a named group keeps the category it is filed under ("Insieme" in "07-Andere")
                promote[k] = outer
            continue
        own = _key(title)[:2]
        alike = [k for k in direct if lead(outline[k][2]) and sibling_lead[lead(outline[k][2])] >= 3
                 and _key(outline[k][2])[:2] != own and not ANNEX_WORD.search(outline[k][2])
                 and bookmark_kind(outline[k][2]) == "sender" and _norm(outline[k][2]).lower() not in at_level]
        if kind == "sender" and len(direct) >= 3 and len(alike) * 2 >= len(direct) and sibling_lead[lead(title)] >= 3:
            for k in alike:
                promote[k] = parent
        entries.append({"title": title, "category": parent, "page": page})
    entries.sort(key=lambda e: e["page"])
    return entries, groups


def senders_from_outline(outline: list[tuple[int, int, str]], n_pages: int) -> list[dict]:
    """Senders are the bookmarks of the first level, from the top, where most bookmarks have no
    children: the levels above group them into categories, and a sender's own bookmarks below it
    are headings of its letter (which only some letters keep). Each sender is filed under its
    parent bookmark and runs to the page before the next sender's.

    At that level a bookmark is judged by its title (see bookmark_kind): a category ("Kantone",
    "STN Organisationen", "A-B") holds the senders below it, or, without any, its pages as one
    unnamed sender; a heading of a letter ("1. Allgemeine Bemerkungen", "Art. 7"), a later page
    ("Page 2"), or an enclosure of the sender before ("Kanton GE Annexe" after "Kanton GE") starts
    no sender, and a repeat of the sender before adds to its pages; a bookmark that names no sender
    ("Page 1", "Stellungnahme von") or recurs throughout the bundle starts an unnamed one. A list
    of senders or contents before the first sender is skipped. A sender whose bookmark says it
    waived its statement ("Verzicht") is marked waiver=True."""
    entries, _ = _outline_entries(outline)
    seen = collections.Counter(_norm(e["title"]).lower() for e in entries)
    # where a category's bookmarks are mostly the letters' own (their pages and headings), none of
    # its bookmarks is taken to name a sender
    kinds: dict = collections.defaultdict(collections.Counter)
    for e in entries:
        kinds[e["category"]][bookmark_kind(e["title"])] += 1
    trusted = {c: k["sender"] + k["section"] >= k["heading"] + k["page"] for c, k in kinds.items()}
    # where most of them are categories ("1 Kantone", "2 Parteien"), so are the others ("4 Wirtschaft")
    total = collections.Counter(bookmark_kind(e["title"]) for e in entries if not e.get("promoted"))
    all_categories = total["category"] + total["range"] > (sum(total.values()) - total["front"]) / 2
    out: list[dict] = []
    for e in entries:
        title, kind = e["title"], bookmark_kind(e["title"])
        prev = out[-1] if out else None
        name, category = title, e["category"]
        if kind in ("heading", "page", "front") and prev is not None:
            continue  # part of the letter before
        if kind == "front":
            continue  # before the first sender
        if kind == "sender" and all_categories and not e.get("promoted"):
            kind = "category"
        if kind == "section":
            pass  # find_senders tells a bundle of section bookmarks by their titles
        elif kind in ("category", "range"):
            name, category = None, (title if kind == "category" else category)
        elif kind in ("heading", "page", "generic") or not trusted[e["category"]]:
            name = None
        elif prev is not None and prev["_title"] is not None and (
                _norm(title).lower() == prev["_title"]
                or ((ANNEX_WORD.search(title) or ANNEX_WORD.search(prev["_title"]))
                    and _same_sender(_key(title), _key(prev["_title"])))):
            continue  # another document of the sender before: its enclosure, or a repeat
        elif seen[_norm(title).lower()] >= 3:
            name = None  # a heading every letter repeats
        snd = {"name": name, "category": category, "first_page": e["page"],
               "_title": _norm(title).lower() if name else None}
        if name and WAIVER.search(name):
            snd["waiver"] = True
            if re.match(r"(?:Alle )?Verzichte\b", name) or not _key(re.sub(r"Verzichte?|auf|STN|\(\d+\)", " ", name)):
                snd["name"] = None  # "Verzicht (1)", "Alle Verzichte"
        if prev is not None and prev["first_page"] == snd["first_page"]:
            prev["name"] = prev["name"] or snd["name"]  # two bookmarks on one page: one sender
            prev["category"] = prev["category"] or snd["category"]
            prev["_title"] = prev["_title"] or snd["_title"]
            if snd.get("waiver"):
                prev["waiver"] = True
            continue
        out.append(snd)
    for i, s in enumerate(out):
        del s["_title"]
        s["last_page"] = max(s["first_page"], (out[i + 1]["first_page"] - 1) if i + 1 < len(out) else n_pages)
    return out


# Bookmarks some form bundles carry for the sections of each submission rather than its sender
SECTION_BOOKMARK = re.compile(r"^(?:Zusammenfassung der eingereichten|Kontakt(?: Information|angaben)|Rückmeldung zu)")
# the sender on the first page of an online-form submission, right under the contact heading (2024
# and 2026 wording); the same lines quoted elsewhere, e.g. in a letter, do not start a submission
CONTACT = re.compile(r"^(?:Kontakt Information der einreichenden Stelle|Kontaktangaben zur Stellungnahme)[ \t]*\n"
                     r"(?:Name \(Firma/Organisation\)|Name der Person oder Organisation) (.+)$", re.M)
# the federal offices' answer form for letters (Antwortformular): its first page names the sender
ANSWER_FORM = re.compile(r"^Stellungnahme von[ \t]*\nName / Firma / Organisation / Amt(?: / Kanton)?[ \t]*:[ \t]*"
                         r"(.*(?:\n(?!(?:Abkürzung|Adresse|Kontaktperson|Telefon|E-Mail|Datum)\b)[^:\n]*){0,3})", re.M)


def _sender_name(value: str) -> str | None:
    """The name a contact page or answer form gives, wrapped lines joined; None where it gives none."""
    value = re.sub(r"\s+", " ", value).strip()
    return None if not re.search(r"[^\W\d_]{2}", value) or value.startswith("Abkürzung") else value


def find_senders(outline: list[tuple[int, int, str]], pages: list[str]) -> list[dict]:
    """Senders from the bookmarks and from the contact page that opens each online-form submission.

    Bookmarks name the senders in most bundles. Some bundles bookmark only categories, mix form
    submissions into a sender's or category's pages, bookmark the sections of each submission, or
    have no bookmarks: there a contact page starts a sender of its own, named on that page and
    filed under the bookmark it sits in. A bookmark in a bundle of section bookmarks names no
    sender (it is a heading of some other document), so its pages count as an unnamed sender;
    elsewhere a sender bookmark is kept whatever its title, so its pages stay its own. The first
    page of the federal answer form for letters ("Stellungnahme von / Name / Firma / Organisation /
    Amt: ...") names its sender too, where no bookmark names one for that page."""
    marks = senders_from_outline(outline, len(pages))
    # a bundle of section bookmarks has one on a form's contact page; a title that merely reads like
    # a section, in a bundle of named senders, does not switch the whole bundle
    contact_pages = {n for n, page in enumerate(pages, 1) if CONTACT.search(page)}
    structural = any(m["name"] and SECTION_BOOKMARK.match(m["name"]) and m["first_page"] in contact_pages
                     for m in marks)
    starts: dict[int, dict] = {}
    for m in marks:
        if not structural:
            starts[m["first_page"]] = {k: v for k, v in m.items() if k not in ("first_page", "last_page")}
        elif not (m["name"] and SECTION_BOOKMARK.match(m["name"])):
            starts[m["first_page"]] = {"name": None, "category": None}
    # the category a contact page falls in: the last category bookmark before it, or the bookmarked
    # sender whose pages it splits; none in a bundle of section bookmarks, whose upper bookmarks are
    # other documents' headings
    groups = {} if structural else _outline_entries(outline)[1]
    group = None
    named = False  # whether the page lies in a sender that a bookmark names
    for n, page in enumerate(pages, 1):
        if n in groups:
            group = groups[n]
        if n in starts:
            group = starts[n]["category"] or starts[n]["name"] or group
            named = bool(starts[n]["name"])
        if c := CONTACT.search(page):
            starts[n] = {"name": _sender_name(c.group(1)), "category": group}
        elif (f := ANSWER_FORM.search(page)) and (n in starts or not named):
            if n in starts:
                starts[n]["name"] = starts[n]["name"] or _sender_name(f.group(1))
            else:
                starts[n] = {"name": _sender_name(f.group(1)), "category": group}
    out = [{**v, "first_page": n} for n, v in sorted(starts.items())]
    for i, snd in enumerate(out):
        snd["last_page"] = out[i + 1]["first_page"] - 1 if i + 1 < len(out) else len(pages)
    return out


TITLE_LINES = 10  # how far below "Titel" its "Akzeptanz" may be
SENTENCE_END = (".", "!", ";", ":")  # a question cut by a page break ends mid-sentence, or with "?" when whole
TITLE_START = re.compile(r"^(?:(?:Anhang|Annexe?|Allegato|Artikel|Abschnitt|Kapitel|Chapitre|Capitolo|Titel)\b|(?:Art|Ziff|Abs|Bst|lit)\.)")
QUESTION_START = re.compile(r"^(?:\d+(?:\.\d+)+\.?|\d+\.|Art\.|§)\s")  # "2.6 Befürworten ...", "1. Allgemein", "Art. 5 ..."


def _value(v: str | None) -> str | None:
    v = re.sub(r"[ \t]+", " ", v or "").strip()
    return None if v in ("", "--") else v


def parse_statement(pages: list[str]) -> dict:
    """One sender's pages (raw text) -> its acts (overall stance and reason, articles), attachments
    and the number of pages without text (statements sent by email, printed as images).

    A label counts only where the form puts one, so prose that starts with "Titel" or "Begründung"
    stays part of the value: Gesamtvorlage -> Begründung:, and Titel -> Akzeptanz -> Gegenvorschlag
    -> Begründung, where Titel must be followed by Akzeptanz. A value cell that a page break splits
    can print its first lines before its label; after the one-line overall stance and Akzeptanz,
    such lines are kept for the next field."""
    lines: list[str] = []
    page_starts: set[int] = set()
    image_pages = 0
    for page in pages:
        body = [ln.strip() for ln in page.splitlines() if ln.strip() and not FOOTER.match(ln)]
        image_pages += not body
        page_starts.add(len(lines))
        lines += body
    acts: dict[int, dict] = {}
    attachments: list[str] = []
    act = target = field = None
    expect: set[str] = set()
    pending: list[str] = []
    stray: list[str] = []  # lines outside any field, e.g. a title's first line before a page break
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if m := ACT.match(line):
            if m.group(1):
                n = int(m.group(1))
            else:  # "Rückmeldung zu:" names the act but not its number: the draft, then e.g. the report
                n = next((k for k, a in acts.items() if a["title"].startswith(m.group(2).strip())), len(acts) + 1)
            act = acts.setdefault(n, _act(m.group(2)))
            while i < len(lines) and not SECTION.match(lines[i]) and not ACT.match(lines[i]):
                act["title"] = f"{act['title']} {lines[i]}".strip()  # wrapped act title
                i += 1
            target = field = None
            pending = []
            expect = set()
            continue
        if m := SECTION.match(line):
            n = m.group(1)
            if m.group(1) is not None and not n and i < len(lines) and lines[i].isdigit():
                n = lines[i]  # "Erlass Nr. Generelle Stellungnahme" + "2" on its own line
                i += 1
            if n or act is None:
                act = acts.setdefault(int(n or 1), _act(""))
            target = field = None
            pending, stray = [], []
            expect = {"Rückmeldung zur Gesamtvorlage"} if m.group(2) == "Generelle" else {"Titel"}
            continue
        m = FIELD.match(line)
        label = LABEL_ALIAS.get(m.group(1), m.group(1)) if m else None
        if label == "Titel" and not _akzeptanz_follows(lines[i:i + TITLE_LINES]):
            label = None
        if field == "title" and label != "Akzeptanz":
            label = None  # a title such as "Anhang 3 (Art. 37 Abs. 3) ..." runs on to Akzeptanz
        if act is not None and label == "Anhang:":
            field = "attachment"  # keeps target: a label can still follow
            attachments.append(m.group(2) or "")
            continue
        if act is not None and label in expect | ({"Titel"} if expect else set()):
            value = m.group(2) or ""
            if pending and label in ("Begründung:", "Gegenvorschlag"):
                value = "\n".join(pending + [value] if value else pending)  # its cell started before a page break
            pending = []
            if label == "Rückmeldung zur Gesamtvorlage":
                target, field, expect = act, "overall", {"Begründung:"}
            elif label == "Begründung:":
                target, field, expect = act, "reason", set()
            elif label == "Titel":
                first = value or (lines[i] if i < len(lines) else "")  # "Titel" can stand alone on its line
                if i - 1 in page_starts and first and not QUESTION_START.match(first) and not TITLE_START.match(first):
                    if field and target is not None:
                        value = _reclaim_title(target, field, value)
                    elif stray and QUESTION_START.match(stray[-1]) and not stray[-1].endswith(SENTENCE_END):
                        value = f"{stray[-1]} {value}".strip()
                target = {"title": "", "stance": None, "counter_proposal": None, "reason": None}
                act["articles"].append(target)
                field, expect = "title", {"Akzeptanz"}
            elif label == "Akzeptanz":
                field, expect = "stance", {"Gegenvorschlag"}
            elif label == "Gegenvorschlag":
                field, expect = "counter_proposal", {"Begründung"}
            elif label == "Begründung":
                field, expect = "reason", {"Titel"}
            target[field] = value
            stray = []
            continue
        if field in ("overall", "stance"):
            pending.append(line)  # one-line values: the rest belongs to the next field
        elif field == "attachment" and attachments:
            attachments[-1] += line  # a wrapped file name
        elif target is not None and field:
            sep = " " if field == "title" else "\n"  # titles wrap; other values keep their lines
            target[field] = f"{target[field] or ''}{sep}{line}"
        else:
            stray.append(line)
    for a in acts.values():
        a["title"] = _value(a["title"])
        for k in ("overall", "reason"):
            a[k] = _value(a[k])
        for art in a["articles"]:
            for k in art:
                art[k] = _value(art[k])
    return {"acts": {str(k): v for k, v in sorted(acts.items())},
            "attachments": [a for a in attachments if _value(a)], "image_pages": image_pages}


def _reclaim_title(target: dict, field: str, value: str) -> str:
    """A title cut by a page break prints its first lines before the "Titel" label, so they end
    the previous field: move them back from the last line that starts a question, unless they end a
    sentence ("Art. 5 ist abzulehnen."): a question cut off mid-line does not."""
    lines = (target.get(field) or "").split("\n")
    for k in range(len(lines) - 1, max(len(lines) - 4, 0) - 1, -1):
        if QUESTION_START.match(lines[k]) and not lines[-1].endswith(SENTENCE_END):
            target[field] = "\n".join(lines[:k]) or None
            return " ".join(lines[k:] + [value]).strip()
    return value


def _akzeptanz_follows(lines: list[str]) -> bool:
    """Whether Akzeptanz is the next label: a wrapped article title (questions can take five lines)
    pushes it down. A title line may start like the attachment label ("Anhang 3 ...")."""
    for ln in lines:
        if ln.startswith("Akzeptanz "):
            return True
        m = FIELD.match(ln)
        if (m and not m.group(1).startswith("Anhang")) or ACT.match(ln) or SECTION.match(ln):
            return False
    return False


def _act(title: str) -> dict:
    return {"title": title, "overall": None, "reason": None, "articles": []}


def parse(cid: str, refresh: bool = False) -> dict:
    CACHE.mkdir(parents=True, exist_ok=True)
    stem = cid.replace("/", "_")
    out_path = CACHE / f"{stem}.json"
    if out_path.exists() and not refresh:
        return json.loads(out_path.read_text(encoding="utf-8"))
    urls = statements_pdf_urls(cid)
    if not urls:
        raise SystemExit(f"no statements PDF for {cid}")
    senders, n_pages = [], 0
    for i, url in enumerate(urls):
        # named after its URL, so a cached PDF can only stand for the URL it came from
        pdf = CACHE / f"{stem}-{hashlib.sha256(url.encode()).hexdigest()[:16]}.pdf"
        if not pdf.exists():
            print(f"[fedlex] downloading {url} ...", file=sys.stderr)
            download(url, pdf)
        snapshot = Path(tempfile.mkdtemp(dir=CACHE)) / pdf.name
        os.link(pdf, snapshot)  # text and bookmarks from the same file, even if pdf is replaced meanwhile
        try:
            pages, outline = pdf_pages(snapshot), pdf_outline(snapshot)
        finally:
            snapshot.unlink()
            snapshot.parent.rmdir()
        n_pages += len(pages)
        for s in find_senders(outline, pages):
            s.update(parse_statement(pages[s["first_page"] - 1:s["last_page"]]), source=url)
            senders.append(s)
    out = {"consultation": cid, "sources": urls, "pages": n_pages, "senders": senders}
    # keep the last complete result until this one is; a staging file per run
    fd, name = tempfile.mkstemp(dir=CACHE, prefix=out_path.name, suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(name, out_path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return out


def search(data: dict, term: str) -> list[tuple[str, str, str]]:
    """(sender, where, excerpt) for every value that mentions `term`, case ignored."""
    rx = re.compile(re.escape(term), re.I)
    hits = []
    for s in data["senders"]:
        for n, a in s["acts"].items():
            for where, text in [(f"act {n}", a["reason"])] + [
                    (f"act {n}, {art['title']}", f"{art['counter_proposal'] or ''} {art['reason'] or ''}")
                    for art in a["articles"]]:
                if text and (m := rx.search(text)):
                    hits.append((s["name"] or "(unnamed)", where, text[max(0, m.start() - 80):m.end() + 80]))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("consultation", help="Fedlex id, e.g. proj/2025/57/cons_1")
    ap.add_argument("--act", help="summarise this act (Erlass number) only")
    ap.add_argument("--search", help="list statements that mention this term")
    ap.add_argument("--refresh", action="store_true",
                    help="parse again; downloads only PDFs whose URL is not cached yet")
    args = ap.parse_args()
    t0 = time.time()
    data = parse(args.consultation, args.refresh)
    senders = data["senders"]
    form = [s for s in senders if s["acts"]]
    print(f"{data['pages']} pages, {len(senders)} senders ({len(form)} with form answers, "
          f"{sum(1 for s in senders if s['attachments'])} with attachments) in {time.time() - t0:.1f}s")
    print("by category:", dict(collections.Counter((s["category"] or "?").split(" / ")[0] for s in senders)))
    titles: dict[str, str | None] = {}
    for s in form:
        for n, a in s["acts"].items():  # some layouts print no act title
            titles[n] = titles.get(n) or a["title"]
    for n, title in sorted(titles.items(), key=lambda kv: int(kv[0])):
        title = title or "(no title in the PDF)"
        if args.act and n != args.act:
            continue
        acts = [s["acts"][n] for s in form if n in s["acts"]]
        print(f"\nAct {n}: {title}")
        print("  overall:", dict(collections.Counter(a["overall"] or "(none)" for a in acts).most_common()))
        arts = collections.defaultdict(collections.Counter)
        for a in acts:
            for art in a["articles"]:
                arts[art["title"]][art["stance"] or "(none)"] += 1
        print(f"  {sum(map(sum, (c.values() for c in arts.values())))} article answers on {len(arts)} articles; "
              "most rejected:")
        for t, c in sorted(arts.items(), key=lambda kv: -kv[1]["Ablehnung"])[:5]:
            print(f"    {c['Ablehnung']:3} rejections, {c['Zustimmung mit Anpassung']:3} with changes: {t[:80]}")
    if args.search:
        hits = search(data, args.search)
        print(f"\n{len(hits)} mentions of {args.search!r} by {len({h[0] for h in hits})} senders:")
        for name, where, excerpt in hits:
            print(f"  {name} ({where}): …{re.sub(chr(10), ' ', excerpt)}…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
