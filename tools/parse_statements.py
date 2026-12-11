#!/usr/bin/env python3
"""Proof of concept: the statements (Stellungnahmen) of a federal consultation as structured records.

Fedlex publishes the statements of a consultation only as one PDF per language, which can run to
thousands of pages. Consultations run through the federal online tool (consultations.admin.ch) print
every statement in the same form, so the PDF can be read back into records:

    sender (from the table of contents, with its category: cantons, parties, ...)
      act ("Rückmeldung zum 2.Erlass: Verordnung über Verpackungen ...")
        overall stance and reason ("Rückmeldung zur Gesamtvorlage", "Begründung")
        per article: title, stance ("Akzeptanz"), counter-proposal, reason

Statements sent by email are appended as attachments, which the PDF holds as page images: for those
only the sender, the attachment's name and its number of pages are known (no OCR here).

Usage: python tools/parse_statements.py proj/2025/57/cons_1 [--search Carbotech] [--act 2]
Needs pdftotext (poppler-utils). The PDF and the parsed records are cached under data/influence/statements/.
"""
import argparse
import collections
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_influence as fi  # noqa: E402

CACHE = fi.ROOT / "data" / "influence" / "statements"
DL = "https://fedlex.data.admin.ch/eli/dl/"

FOOTER = re.compile(r"^\s*\d+ / \d+\s*$")
LEADER = re.compile(r"^(.*?)\s*\.{3,}\s*(\d+)\s*$")  # "Name ........ 543"
CATEGORY = re.compile(r"^\d+\.\s+Stellungnahmen\b")
ACT = re.compile(r"^Rückmeldung zum (\d+)\.Erlass:\s*(.*)$")
SECTION = re.compile(r"^Erlass Nr\.(\d+) (Generelle|Detaillierte) Stellungnahme\s*$")
FIELD = re.compile(r"^(Rückmeldung zur Gesamtvorlage|Begründung:?|Titel|Akzeptanz|Gegenvorschlag)(?:\s{2,}(.*))?$")
ATTACHMENT = re.compile(r"^Anhang:\s*(.+?)\s*$")


def statements_pdf_url(cid: str, lang: str = "DEU") -> str | None:
    """URL of the PDF with all statements of consultation `cid` (e.g. proj/2025/57/cons_1)."""
    q = f"""PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
SELECT ?url WHERE {{
  <{DL}{cid}/cons-pos> jolux:opinionHasDraftRelatedDocument ?d .
  ?d jolux:isRealizedBy ?e . ?e jolux:language <http://publications.europa.eu/resource/authority/language/{lang}> ;
     jolux:isEmbodiedBy/jolux:isExemplifiedBy ?url .
}}"""
    urls = sorted(r["url"] for r in fi.sparql_csv(q) if r["url"].endswith(".pdf"))
    return urls[0] if urls else None


def download(url: str, path: Path) -> None:
    """Stream `url` to `path` (statement PDFs reach 150 MB), via a temporary file so a cut-off
    download is never taken for a complete one."""
    tmp = path.with_suffix(".part")
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": fi.UA})
            with urllib.request.urlopen(req, timeout=600) as resp, tmp.open("wb") as f:
                shutil.copyfileobj(resp, f, 1 << 20)
                expected = int(resp.headers.get("Content-Length") or 0)
            check_complete(tmp, expected)
            tmp.replace(path)
            return
        except Exception:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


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


def pdf_pages(path: Path) -> list[str]:
    """The text of each page, with the layout that keeps labels and values in their columns."""
    out = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                         check=True, capture_output=True).stdout.decode("utf-8")
    return out.split("\f")[:-1] if out.endswith("\f") else out.split("\f")


def table_of_contents(pages: list[str]) -> list[dict]:
    """Senders with their category and first page, from the table of contents after the cover page.

    Categories start at the left margin, senders are indented; either can wrap onto a second line,
    and the dotted leader and the page number end the entry (the number can wrap alone)."""
    out: list[dict] = []
    category = None
    buf: list[str] = []
    for page in pages[1:]:
        if not LEADER.match(next((ln.strip() for ln in page.splitlines() if "...." in ln), "")):
            if out:
                break  # past the table of contents
            continue
        for line in page.splitlines():
            text = line.strip()
            if not text or FOOTER.match(line) or text == "Inhaltsverzeichnis":
                continue
            buf.append(line)
            m = LEADER.match(" ".join(b.strip() for b in buf))  # the page number can wrap too
            if not m:
                continue
            name = m.group(1).strip()
            indented = buf[0][:1].isspace()
            buf = []
            if not indented and CATEGORY.match(name):
                category = name
            else:
                out.append({"name": name, "category": category, "first_page": int(m.group(2))})
    for i, s in enumerate(out):
        s["last_page"] = (out[i + 1]["first_page"] - 1) if i + 1 < len(out) else len(pages)
    return out


def _value(v: str) -> str | None:
    v = re.sub(r"\s+", " ", v).strip()
    return None if v in ("", "--") else v


def parse_statement(pages: list[str]) -> dict:
    """One sender's pages -> its acts (overall stance and reason, articles), attachments and the
    number of pages without text (attachments printed as images)."""
    acts: dict[int, dict] = {}
    attachments: list[str] = []
    act = None
    target = None  # the dict whose field is being filled
    field = None
    act_title_open = False
    image_pages = 0
    for page in pages:
        lines = [ln for ln in page.splitlines() if ln.strip() and not FOOTER.match(ln)]
        if not lines:
            image_pages += 1
            continue
        for line in lines:
            text = line.strip()
            if m := ACT.match(text):
                act = acts.setdefault(int(m.group(1)), {"title": m.group(2), "overall": None,
                                                        "reason": None, "articles": []})
                act_title_open, target, field = True, None, None
                continue
            if act_title_open and text.startswith("("):
                act["title"] += " " + text  # "(Abfallverordnung, VVEA)" on the next line
                continue
            act_title_open = False
            if m := ATTACHMENT.match(text):
                attachments.append(m.group(1))
                target, field = None, None
                continue
            if m := SECTION.match(text):
                act = acts.setdefault(int(m.group(1)), {"title": None, "overall": None,
                                                        "reason": None, "articles": []})
                target, field = None, None
                continue
            if act is not None and (m := FIELD.match(line)):
                label, value = m.group(1).rstrip(":"), m.group(2) or ""
                if label == "Titel":
                    target = {"title": "", "stance": None, "counter_proposal": None, "reason": None}
                    act["articles"].append(target)
                    field = "title"
                elif label == "Rückmeldung zur Gesamtvorlage":
                    target, field = act, "overall"
                elif label == "Begründung":
                    target = target if target is not None else act
                    field = "reason"
                elif label == "Akzeptanz" and target is not None and target is not act:
                    field = "stance"
                elif label == "Gegenvorschlag" and target is not None and target is not act:
                    field = "counter_proposal"
                else:
                    continue
                target[field] = value
                continue
            if target is not None and field and line[:1].isspace():
                target[field] = (target[field] or "") + "\n" + text  # continuation of a value
    for a in acts.values():
        for k in ("overall", "reason"):
            a[k] = _value(a[k] or "")
        for art in a["articles"]:
            for k in art:
                art[k] = _value(art[k] or "")
    return {"acts": {str(k): v for k, v in sorted(acts.items())}, "attachments": attachments,
            "image_pages": image_pages}


def parse(cid: str, refresh: bool = False) -> dict:
    CACHE.mkdir(parents=True, exist_ok=True)
    stem = cid.replace("/", "_")
    out_path = CACHE / f"{stem}.json"
    if out_path.exists() and not refresh:
        return json.loads(out_path.read_text(encoding="utf-8"))
    pdf = CACHE / f"{stem}.pdf"
    url = statements_pdf_url(cid)
    if not url:
        raise SystemExit(f"no statements PDF for {cid}")
    if not pdf.exists():  # --refresh re-parses; delete the PDF to fetch it again
        print(f"[fedlex] downloading {url} ...", file=sys.stderr)
        download(url, pdf)
    pages = pdf_pages(pdf)
    senders = table_of_contents(pages)
    for s in senders:
        s.update(parse_statement(pages[s["first_page"] - 1:s["last_page"]]))
    out = {"consultation": cid, "source": url, "pages": len(pages), "senders": senders}
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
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
                    hits.append((s["name"], where, text[max(0, m.start() - 80):m.end() + 80]))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("consultation", help="Fedlex id, e.g. proj/2025/57/cons_1")
    ap.add_argument("--act", help="summarise this act (Erlass number) only")
    ap.add_argument("--search", help="list statements that mention this term")
    ap.add_argument("--refresh", action="store_true", help="parse the cached PDF again")
    args = ap.parse_args()
    t0 = time.time()
    data = parse(args.consultation, args.refresh)
    senders = data["senders"]
    form = [s for s in senders if s["acts"]]
    print(f"{data['pages']} pages, {len(senders)} senders ({len(form)} with form answers, "
          f"{sum(1 for s in senders if s['attachments'])} with attachments) in {time.time() - t0:.1f}s")
    print("by category:", dict(collections.Counter((s["category"] or "?").split(" / ")[0] for s in senders)))
    titles = {n: a["title"] for s in form for n, a in s["acts"].items() if a["title"]}
    for n, title in sorted(titles.items()):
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
