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
VERSION = 1  # bump when the summary layout or the parser changes, to rebuild every summary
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


def summarize(cid: str, urls: list[str], senders: list[dict], pages: int) -> dict:
    """The parsed senders of one consultation -> the summary the site shows."""
    acts: dict[str, dict] = {}
    for s in senders:
        for n, a in s.get("acts", {}).items():
            act = acts.setdefault(n, {"title": None, "overall": collections.Counter(), "articles": {}})
            act["title"] = act["title"] or a["title"]
            if a["overall"]:
                act["overall"][a["overall"]] += 1
            for art in a["articles"]:
                if art["stance"]:
                    key = art["title"] or "(no title)"
                    act["articles"].setdefault(key, collections.Counter())[art["stance"]] += 1
    out_senders = []
    for s in senders:
        row = {"name": clean_name(s["name"]), "category": clean_category(s["category"])}
        overall = {n: a["overall"] for n, a in s.get("acts", {}).items() if a["overall"]}
        if overall:
            row["overall"] = overall
        out_senders.append(row)
    return {
        "consultation": cid,
        "version": VERSION,
        "sources": urls,
        "pages": pages,
        "senders": out_senders,
        "acts": {n: {"title": a["title"], "overall": dict(a["overall"].most_common()),
                     "articles": [{"title": t, "stances": dict(c.most_common())} for t, c in a["articles"].items()]}
                 for n, a in sorted(acts.items(), key=lambda kv: int(kv[0]))},
    }


def read_pdf(cid: str, url: str, work: Path) -> tuple[list[dict], int]:
    """Download one statements PDF, parse it and delete it: (senders, pages)."""
    pdf = work / "statements.pdf"
    try:
        ps.download(url, pdf)
        pages, outline = ps.pdf_pages(pdf), ps.pdf_outline(pdf)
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


def index_entry(summary: dict) -> dict:
    """What the site needs before it loads a summary: enough for its one-line description."""
    return {"senders": len(summary["senders"]),
            "form": sum(1 for s in summary["senders"] if s.get("overall"))}


def wanted(details: dict, urls: dict[str, list[str]]) -> dict[str, list[str]]:
    """The site's consultations since SINCE that have statements PDFs, newest first."""
    cons = details["consultations"]
    ids = [cid for cid, c in cons.items() if (c.get("start") or "") >= SINCE and urls.get(cid)]
    ids.sort(key=lambda cid: cons[cid].get("start") or "", reverse=True)
    return {cid: urls[cid] for cid in ids}


def build(todo: dict[str, list[str]], budget_s: float, read=read_pdf, only: str | None = None) -> tuple[int, list[str]]:
    """Summaries for `todo` (or just `only`) that are missing or out of date, until the time budget
    runs out; then the index of every summary in `todo`. Returns (summaries written, consultations
    that failed)."""
    OUT.mkdir(parents=True, exist_ok=True)
    t0, written, failed = time.monotonic(), 0, []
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
                    s, n = read(cid, url, Path(work))
                    senders += s
                    pages += n
            except Exception as e:  # one unreadable PDF must not stop the others
                print(f"[statements] {cid}: {e!r}", file=sys.stderr)
                failed.append(cid)
                continue
            write_json(path, summarize(cid, urls, senders, pages))
            written += 1
    # Index only current summaries; drop files of consultations that left the site.
    index = {}
    for path in sorted(OUT.glob("proj_*.json")):
        cid = next((c for c in todo if file_name(c) == path.name), None)
        if cid is None:
            path.unlink()
        elif is_current(path, todo[cid]):
            index[cid] = index_entry(json.loads(path.read_text(encoding="utf-8")))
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
    if args.only and args.only not in todo:
        sys.exit(f"{args.only}: not on the site, or no statements PDF")
    written, failed = build(todo, args.budget_minutes * 60, only=args.only)
    print(f"[statements] {written} summaries written, {len(failed)} failed: {failed}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
