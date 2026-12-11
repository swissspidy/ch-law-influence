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
import shutil
import subprocess
import sys
import tempfile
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
                expected = _fetch_into(url, tmp, state)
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


def _fetch_into(url: str, tmp: Path, state: dict) -> int:
    """Append the rest of `url` to the bytes `tmp` holds, or fetch it whole; return its full size
    (0 if the server does not say). A resume names the file it continues (If-Range), so a file
    replaced meanwhile comes whole instead of being spliced onto the old one's start."""
    have = tmp.stat().st_size
    headers = {"User-Agent": fi.UA}
    if have and state["validator"]:
        headers["Range"] = f"bytes={have}-"
        headers["If-Range"] = state["validator"]
    try:
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=600)
    except urllib.error.HTTPError as e:
        if e.code == 416:  # the saved bytes do not fit the file any more: start again (the
            tmp.write_bytes(b"")  # largest size so far stays, so this cannot repeat forever)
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
        with tmp.open(mode) as f:
            if mode == "wb":  # only once the old bytes are gone: a resume must name the file it continues
                state["validator"] = resp.headers.get("ETag") or resp.headers.get("Last-Modified")
            shutil.copyfileobj(resp, f, 1 << 20)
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
    """The first bookmark depth, from the top, where most bookmarks have no children."""
    count, parents_of_kids = collections.Counter(), collections.Counter()
    for i, (depth, _, _) in enumerate(outline):
        count[depth] += 1
        parents_of_kids[depth] += i + 1 < len(outline) and outline[i + 1][0] > depth
    level = min(count, default=0)
    while level < max(count, default=0) and parents_of_kids[level] >= count[level] / 2:
        level = min(d for d in count if d > level)
    return level


def senders_from_outline(outline: list[tuple[int, int, str]], n_pages: int) -> list[dict]:
    """Senders are the bookmarks of the first level, from the top, where most bookmarks have no
    children: the levels above group them into categories, and a sender's own bookmarks below it
    are headings of its letter (which only some letters keep). Each sender is filed under its
    parent bookmark and runs to the page before the next sender's. Shallower leaves (cover page,
    table of contents) are skipped."""
    level = _sender_level(outline)
    out, parents = [], {}
    for depth, page, title in outline:
        parents[depth] = title
        if depth == level:
            parent = max((d for d in parents if d < depth), default=None)
            out.append({"name": title, "category": parents.get(parent), "first_page": page})
        if depth < level:  # a new category: forget the deeper ones of the last
            for d in [d for d in parents if d > depth]:
                del parents[d]
    out.sort(key=lambda s: s["first_page"])
    for i, s in enumerate(out):
        s["last_page"] = max(s["first_page"], (out[i + 1]["first_page"] - 1) if i + 1 < len(out) else n_pages)
    return out


# Bookmarks some form bundles carry for the sections of each submission rather than its sender
SECTION_BOOKMARK = re.compile(r"^(?:Zusammenfassung der eingereichten|Kontakt(?: Information|angaben)|Rückmeldung zu)")
# the sender on the first page of an online-form submission, right under the contact heading (2024
# and 2026 wording); the same lines quoted elsewhere, e.g. in a letter, do not start a submission
CONTACT = re.compile(r"^(?:Kontakt Information der einreichenden Stelle|Kontaktangaben zur Stellungnahme)[ \t]*\n"
                     r"(?:Name \(Firma/Organisation\)|Name der Person oder Organisation) (.+)$", re.M)


def find_senders(outline: list[tuple[int, int, str]], pages: list[str]) -> list[dict]:
    """Senders from the bookmarks and from the contact page that opens each online-form submission.

    Bookmarks name the senders in most bundles. Some bundles bookmark only categories, mix form
    submissions into a sender's or category's pages, bookmark the sections of each submission, or
    have no bookmarks: there a contact page starts a sender of its own, named on that page and
    filed under the bookmark it sits in. A bookmark in a bundle of section bookmarks names no
    sender (it is a heading of some other document), so its pages count as an unnamed sender;
    elsewhere a sender bookmark is kept whatever its title, so its pages stay its own."""
    marks = senders_from_outline(outline, len(pages))
    # a bundle of section bookmarks has one on a form's contact page; a title that merely reads like
    # a section, in a bundle of named senders, does not switch the whole bundle
    contact_pages = {n for n, page in enumerate(pages, 1) if CONTACT.search(page)}
    structural = any(SECTION_BOOKMARK.match(m["name"]) and m["first_page"] in contact_pages for m in marks)
    starts: dict[int, dict] = {}
    for m in marks:
        if not structural:
            starts[m["first_page"]] = {"name": m["name"], "category": m["category"]}
        elif not SECTION_BOOKMARK.match(m["name"]):
            starts[m["first_page"]] = {"name": None, "category": None}
    # the category a contact page falls in: the last category bookmark (above the sender level)
    # before it, or the bookmarked sender whose pages it splits; none in a bundle of section
    # bookmarks, whose upper bookmarks are other documents' headings
    level = _sender_level(outline)
    groups: dict[int, str] = {}
    for depth, page, title in ([] if structural else outline):
        if depth < level:
            groups[page] = title
    group = None
    for n, page in enumerate(pages, 1):
        if n in groups:
            group = groups[n]
        if n in starts:
            group = starts[n]["category"] or starts[n]["name"] or group
        if c := CONTACT.search(page):
            starts[n] = {"name": c.group(1).strip(), "category": group}
    out = [{**v, "first_page": n} for n, v in sorted(starts.items())]
    for i, snd in enumerate(out):
        snd["last_page"] = out[i + 1]["first_page"] - 1 if i + 1 < len(out) else len(pages)
    return out


TITLE_LINES = 10  # how far below "Titel" its "Akzeptanz" may be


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
    image_pages = 0
    for page in pages:
        body = [ln.strip() for ln in page.splitlines() if ln.strip() and not FOOTER.match(ln)]
        image_pages += not body
        lines += body
    acts: dict[int, dict] = {}
    attachments: list[str] = []
    act = target = field = None
    expect: set[str] = set()
    pending: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if m := ACT.match(line):
            act = acts.setdefault(int(m.group(1) or 1), _act(m.group(2)))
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
            pending = []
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
            continue
        if field in ("overall", "stance"):
            pending.append(line)  # one-line values: the rest belongs to the next field
        elif field == "attachment" and attachments:
            attachments[-1] += line  # a wrapped file name
        elif target is not None and field:
            sep = " " if field == "title" else "\n"  # titles wrap; other values keep their lines
            target[field] = f"{target[field] or ''}{sep}{line}"
    for a in acts.values():
        a["title"] = _value(a["title"])
        for k in ("overall", "reason"):
            a[k] = _value(a[k])
        for art in a["articles"]:
            for k in art:
                art[k] = _value(art[k])
    return {"acts": {str(k): v for k, v in sorted(acts.items())},
            "attachments": [a for a in attachments if _value(a)], "image_pages": image_pages}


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
