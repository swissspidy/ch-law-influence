#!/usr/bin/env python3
"""Link Swiss federal acts to the parliamentary committees that handle them, and
to the declared interests and access-badge holders of those committees' members.

Join chain (all public sources):

  Fedlex SR act (eli/cc/...), in force                     Fedlex SPARQL
    <- AS/RO/RU act (eli/oc/...) amending or enacting it      Fedlex SPARQL
    <- draft with jolux:parliamentDraftId ("21.063")          Fedlex SPARQL
    -> pre-consulting committees (SGK-N, WAK-S, ...)          Parliament OData (Preconsultation)
    -> current committee members                              Lobbywatch export (in_kommission)
    -> their current mandates & badge holders (+ badge
       holders' own mandates), tagged with the Lobbywatch
       sector ("Branche") each organisation belongs to         Lobbywatch export
    -> final votes ("Schlussabstimmung") per member:
       National Council                                       Parliament OData (Vote, Voting)
       Council of States                                      OpenParlData.ch (votings, votes)

A mandate is flagged `sector_match` when Lobbywatch assigns the organisation to a
sector that the committee is responsible for (branche.kommission_id/kommission2_id).

Licensing: Lobbywatch data is CC BY-SA 4.0 for *current* records only; historised
records are copyrighted and must not be redistributed. This script therefore keeps
only rows without an end date (`bis`), and the output inherits CC BY-SA 4.0.
See https://lobbywatch.ch/datenexport/.

Output: docs/data/influence.json (served by GitHub Pages with docs/index.html)
"""

import argparse
import concurrent.futures
import csv
import datetime
import http.client
import io
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEDLEX = "https://fedlex.data.admin.ch/sparqlendpoint"
ODATA = "https://ws.parlament.ch/odata.svc"
OPD = "https://api.openparldata.ch/v1"
PARLIAMENTARY_GROUPS = ("Parlamentarische Gruppe", "Parlamentarische Freundschaftsgruppe")
LW_EXPORT = "https://cms.lobbywatch.ch/sites/lobbywatch.ch/files/exports/lobbywatch_export_flat.json.zip"
UA = "ch-law-influence/0.1 (+https://github.com/swissspidy/ch-law-influence)"
ELI = "https://fedlex.data.admin.ch/eli/"
IN_FORCE = "https://fedlex.data.admin.ch/vocabulary/enforcement-status/0"
NOT_YET_IN_FORCE = "https://fedlex.data.admin.ch/vocabulary/enforcement-status/4"
PREV = "#in-force"  # suffix of the catalogue key under which the act an upcoming act replaces is kept

LW_TABLES = [
    "parlamentarier", "partei", "kommission", "in_kommission", "interessenbindung",
    "interessenbindung_jahr", "organisation", "interessengruppe", "branche",
    "zutrittsberechtigung", "person", "mandat",
]


def http_get(url: str, accept: str = "application/json", timeout: int = 180) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("unreachable")


def sparql_csv(query: str) -> list[dict]:
    url = FEDLEX + "?" + urllib.parse.urlencode({"query": query})
    raw = http_get(url, accept="text/csv", timeout=300).decode("utf-8")
    return list(csv.DictReader(io.StringIO(raw)))


def norm_business(pid: str) -> str | None:
    """Fedlex parliamentDraftId -> Curia Vista short number ("21.063")."""
    # Seen in Fedlex: "21.063", "1991.071", "zu99.467", "Zu01.401", "zu 08.473", "00.073-1", "13..045".
    pid = re.sub(r"^zu\s*", "", pid.strip(), flags=re.I)
    pid = re.sub(r"\.{2,}", ".", pid)
    m = re.fullmatch(r"(\d{2}|\d{4})\.(\d{3,4})(?:-\d+)?", pid)
    if not m:
        return None
    yy, seq = m.group(1)[-2:], m.group(2)
    if yy == "00" and int(seq) == 0:
        return None  # "00.000" placeholder
    return f"{yy}.{seq}"


# ---------------------------------------------------------------- 1. Fedlex

# Versioned whenever what the catalogue holds, or which caches are dropped with it, changes, so that a catalogue
# cached before is not reused and the caches built with it are dropped (v4: also the current-XML cache).
CATALOGUE = "fedlex_active_acts_v4.json"
# Caches that must match the catalogue: links of the acts it selects, and XML of its acts.
CATALOGUE_DEPENDENT = ("fedlex_act_business.json", "fedlex_first_xml_urls.json", "fedlex_xml_urls.json")


def fetch_active_acts(cache: Path) -> dict[str, dict]:
    """SR number -> {eli, title, abbr} for every act of the Classified Compilation in force today, and for
    every act already published with a date on which it will enter into force.

    An act counts as in force when Fedlex marks it so, or, where it gives no status, when today lies
    between its entry into force and its end date. Where several acts share an SR number, the one
    with an explicit status and the latest entry into force wins.

    An act that Fedlex marks as not yet in force, or that has no status and enters into force after today,
    is listed with `in_force_from`. When it takes over the SR number of an act in force today (a total
    revision, or a new ordinance that replaces an old one), it takes that act's place, which is kept under
    `replaces`.

    An act in force that directly replaced another under the same SR number (the old one ended the day the
    new one began, or the day before) names it under `replaces` too, with its own `in_force_from`, so that
    consultations Fedlex links only to the old act still reach the SR number after the change.
    """
    path = cache / CATALOGUE
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    q = """PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
PREFIX skos:<http://www.w3.org/2004/02/skos/core#>
SELECT DISTINCT ?act ?sr ?status ?entry ?end ?title ?abbr WHERE {
  ?act a jolux:ConsolidationAbstract ;
       jolux:classifiedByTaxonomyEntry/skos:notation ?sr ;
       jolux:isRealizedBy ?e .
  OPTIONAL { ?act jolux:inForceStatus ?status }
  FILTER(!BOUND(?status) || ?status IN (<%s>, <%s>))
  OPTIONAL { ?act jolux:dateEntryInForce ?entry }
  OPTIONAL { ?act jolux:dateNoLongerInForce ?end }
  ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> .
  OPTIONAL { ?e jolux:title ?title }
  OPTIONAL { ?e jolux:titleShort ?abbr }
}""" % (IN_FORCE, NOT_YET_IN_FORCE)
    today = datetime.date.today().isoformat()
    best: dict[str, tuple] = {}
    upcoming: dict[str, tuple] = {}
    print("[fedlex] acts in force or about to be ...")
    for r in sparql_csv(q):
        entry, end = r["entry"][:10], r["end"][:10]
        sr = r["sr"].strip()
        info = {"eli": r["act"], "title": (r["title"] or "").strip() or None,
                "abbr": (r["abbr"] or "").strip() or None}
        if r["status"] == NOT_YET_IN_FORCE or (not r["status"] and entry > today):
            # Only once its date is set, and not when it would already be out of force by then.
            if entry > today and not (end and end <= entry):
                key = (entry, r["act"])  # the next to enter into force
                if sr not in upcoming or key < upcoming[sr][0]:
                    # `pending`: not yet in force when fetched, which a cached catalogue keeps after the date.
                    upcoming[sr] = (key, info | {"in_force_from": entry, "pending": True})
            continue
        if not r["status"] and (not entry or (end and end < today)):
            continue
        key = (bool(r["status"]), entry, r["act"])
        if sr not in best or key > best[sr][0]:
            best[sr] = (key, info)
    out = {sr: v for sr, (_, v) in best.items()}
    entries = {sr: key[1] for sr, (key, _) in best.items()}
    q_ended = """PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
PREFIX skos:<http://www.w3.org/2004/02/skos/core#>
SELECT DISTINCT ?act ?sr ?entry ?end ?title ?abbr WHERE {
  ?act a jolux:ConsolidationAbstract ;
       jolux:classifiedByTaxonomyEntry/skos:notation ?sr ;
       jolux:dateNoLongerInForce ?end ;
       jolux:isRealizedBy ?e .
  OPTIONAL { ?act jolux:dateEntryInForce ?entry }
  ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> .
  OPTIONAL { ?e jolux:title ?title }
  OPTIONAL { ?e jolux:titleShort ?abbr }
}"""
    print("[fedlex] acts replaced under the same SR number ...")
    ended: dict[str, list[tuple[str, str, dict]]] = {}
    for r in sparql_csv(q_ended):
        sr, end = r["sr"].strip(), r["end"][:10]
        if sr in out and end:
            ended.setdefault(sr, []).append((end, (r.get("entry") or "")[:10], {
                "eli": r["act"], "title": (r["title"] or "").strip() or None, "abbr": (r["abbr"] or "").strip() or None}))

    def chain(sr: str, act: dict, entry: str, seen: frozenset) -> dict:
        """`act` naming the act that ended as it began, and that act its own predecessor, and so on."""
        if not entry:
            return act
        day_before = (datetime.date.fromisoformat(entry) - datetime.timedelta(days=1)).isoformat()
        for end, prev_entry, prev in sorted(ended.get(sr, []), key=lambda t: t[2]["eli"]):
            if end in (entry, day_before) and prev["eli"] not in seen:
                return act | {"in_force_from": entry,
                              "replaces": chain(sr, prev, prev_entry, seen | {prev["eli"]})}
        return act

    out = {sr: chain(sr, v, entries[sr], frozenset({v["eli"]})) for sr, v in out.items()}
    for sr, (_, v) in upcoming.items():
        if sr in out and out[sr]["eli"] != v["eli"]:
            v["replaces"] = out[sr]  # with its own predecessor, if any, so that consultations follow both
        out[sr] = v
    out = dict(sorted(out.items()))
    path.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    return out


def doc_number(doc: str) -> int:
    return int((re.search(r"/doc_(\d+)$", doc) or [0, 0])[1])


def filestore_pdf(doc: str) -> str:
    """German PDF of a Fedlex document, e.g. .../eli/dl/proj/2022/51/cons_1/doc_7."""
    path = doc.removeprefix("https://fedlex.data.admin.ch/")
    return (f"https://www.fedlex.admin.ch/filestore/fedlex.data.admin.ch/{path}/de/pdf-a/"
            f"fedlex-data-admin-ch-{path.replace('/', '-')}-de-pdf-a.pdf")


def consultation_page(cid: str, start: str | None, end: str | None, today: str) -> str | None:
    """Fedlex lists consultations by phase (and opening year); the fragment names the one meant.

    Announced consultations that never opened drop off the planned list after a while: no page then."""
    base, iri = "https://www.fedlex.admin.ch/de/consultation-procedures", f"https://fedlex.data.admin.ch/eli/dl/{cid}"
    if not start or start > today:
        return f"{base}/foreseen#{iri}" if int(cid.split("/")[1]) >= int(today[:4]) - 1 else None
    # Listed under the year the consultation opened, which can differ from the year in its id.
    return f"{base}/{'ongoing' if end and end >= today else 'ended'}/{start[:4]}#{iri}"


def fetch_consultations(cache: Path, refresh: bool) -> dict[str, dict]:
    """Public consultations (Vernehmlassungen) by id, with the acts in force each would change (eli/cc/...)."""
    path = cache / "fedlex_consultations.json"
    stale = path.exists() and (time.time() - path.stat().st_mtime) > LW_MAX_AGE_DAYS * 86400
    if path.exists() and not (refresh or stale):
        return json.loads(path.read_text(encoding="utf-8"))
    q = """PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
PREFIX skos:<http://www.w3.org/2004/02/skos/core#>
SELECT ?c ?id ?title ?imp ?start ?end ?by WHERE {
  ?c a jolux:Consultation ; jolux:eventId ?id ; jolux:foreseenImpactToLegalResource ?imp .
  OPTIONAL { ?c jolux:eventTitle ?title FILTER(LANG(?title) = "de") }
  OPTIONAL { ?c jolux:hasSubTask ?ph . ?ph a jolux:ConsultationPhase ; jolux:eventStartDate ?start ; jolux:eventEndDate ?end .
             OPTIONAL { ?ph jolux:institutionInChargeOfTheEvent/skos:prefLabel ?by FILTER(LANG(?by) = "de") } }
}"""
    print("[fedlex] consultations ...")
    out: dict[str, dict] = {}
    for r in sparql_csv(q):
        c = out.setdefault(r["id"], {"title": r.get("title") or None, "start": (r.get("start") or "")[:10] or None,
                                     "end": (r.get("end") or "")[:10] or None, "by": r.get("by") or None,
                                     "acts": []})
        if r["imp"] not in c["acts"]:
            c["acts"].append(r["imp"])
    # The documents that say who took part: the addressee list (who was invited), the submissions and the
    # result report (which lists who answered). Older result reports are titled just "Bericht".
    q = """PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
SELECT ?id ?type ?doc ?title WHERE {
  ?c a jolux:Consultation ; jolux:eventId ?id ; jolux:hasSubTask ?t .
  ?t a ?type ; jolux:opinionHasDraftRelatedDocument ?doc .
  ?doc jolux:isRealizedBy ?e .
  ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> ; jolux:title ?title .
  FILTER(?type IN (jolux:ConsultationPhase, jolux:PositionStatementPublication, jolux:ResultOfAConsultationPublication))
}"""
    kinds = {"ConsultationPhase": "addressees", "PositionStatementPublication": "submissions",
             "ResultOfAConsultationPublication": "result"}
    for r in sorted(sparql_csv(q), key=lambda r: doc_number(r["doc"])):
        c, kind = out.get(r["id"]), kinds[r["type"].rsplit("#", 1)[1]]
        if c is None or (kind == "addressees" and r["title"] != "Adressatenliste"):
            continue
        if kind == "result" and not (re.match(r"(ZSV )?(Ergebniss?|Anh[oö]rungs)?[Bb]ericht", r["title"])
                                       or r["title"].endswith(("Auswertung", "Ergebnis"))):
            continue
        c.setdefault("docs", {}).setdefault(kind, filestore_pdf(r["doc"]))
    path.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"[fedlex] consultations: {len(out)} with an act they would change")
    return out


def fetch_xml_urls(cache: Path) -> dict[str, str]:
    """eli/cc/... -> URL of the German XML of the consolidation that applies today (domestic acts)."""
    path = cache / "fedlex_xml_urls.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    today = datetime.date.today().isoformat()
    q = f"""PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
PREFIX skos:<http://www.w3.org/2004/02/skos/core#>
PREFIX xsd:<http://www.w3.org/2001/XMLSchema#>
SELECT DISTINCT ?act ?dateApp ?url WHERE {{
  ?act a jolux:ConsolidationAbstract ;
       jolux:classifiedByTaxonomyEntry/skos:notation ?sr .
  FILTER(!STRSTARTS(STR(?sr), "0."))
  ?cons jolux:isMemberOf ?act ; jolux:dateApplicability ?dateApp ; jolux:isRealizedBy ?e .
  FILTER(?dateApp <= "{today}"^^xsd:date)
  OPTIONAL {{ ?cons jolux:dateEndApplicability ?dateEnd }}
  FILTER(!BOUND(?dateEnd) || ?dateEnd >= "{today}"^^xsd:date)
  ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> ; jolux:isEmbodiedBy ?m .
  ?m jolux:userFormat <https://fedlex.data.admin.ch/vocabulary/user-format/xml> ; jolux:isExemplifiedBy ?url .
}}"""
    print("[fedlex] current XML manifestations ...")
    best: dict[str, tuple[str, str]] = {}
    for r in sparql_csv(q):
        # Latest applicable consolidation; among re-issued files of one date, the highest revision ("-xml-2.xml").
        key = (r["dateApp"][:10], int((re.search(r"-xml-(\d+)\.xml$", r["url"]) or [0, 0])[1]))
        if r["act"] not in best or key > best[r["act"]][0]:
            best[r["act"]] = (key, r["url"])
    out = {act: url for act, (_, url) in sorted(best.items())}
    path.write_text(json.dumps(out, indent=0), encoding="utf-8")
    return out


def fetch_first_xml_urls(elis: list[str], cache: Path) -> dict[str, str]:
    """eli/cc/... -> URL of the German XML of the first consolidation, for acts not yet in force."""
    path = cache / "fedlex_first_xml_urls.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    best: dict[str, tuple[tuple[str, int], str]] = {}
    if elis:
        values = " ".join(f"<{e}>" for e in sorted(elis))
        q = f"""PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>
SELECT DISTINCT ?act ?dateApp ?url WHERE {{
  VALUES ?act {{ {values} }}
  ?cons jolux:isMemberOf ?act ; jolux:dateApplicability ?dateApp ; jolux:isRealizedBy ?e .
  ?e jolux:language <http://publications.europa.eu/resource/authority/language/DEU> ; jolux:isEmbodiedBy ?m .
  ?m jolux:userFormat <https://fedlex.data.admin.ch/vocabulary/user-format/xml> ; jolux:isExemplifiedBy ?url .
}}"""
        print("[fedlex] XML of acts not yet in force ...")
        for r in sparql_csv(q):
            # Earliest consolidation; among re-issued files of one date, the highest revision.
            key = (r["dateApp"][:10], -int((re.search(r"-xml-(\d+)\.xml$", r["url"]) or [0, 0])[1]))
            if r["act"] not in best or key < best[r["act"]][0]:
                best[r["act"]] = (key, r["url"])
    out = {act: url for act, (_, url) in sorted(best.items())}
    path.write_text(json.dumps(out, indent=0), encoding="utf-8")
    return out


# Fedlex marks cited acts either with a fedlex:rs attribute or as "SR <b>832.10</b>" in a footnote.
PREAMBLE_SR = re.compile(r'fedlex:rs="([^"]+)"|\bSR\s*(?:<[^>]+>\s*)*(\d[\d.]*\d|\d)')


def extract_preamble(xml_head: str) -> str | None:
    """The act's preamble (Ingress) markup; "" if it has none; None if `xml_head` stops before its end."""
    i = xml_head.find("<preamble")
    if i < 0:
        return "" if "<body" in xml_head else None
    j = xml_head.find("</preamble>", i)
    return None if j < 0 else xml_head[i:j + len("</preamble>")]


def preamble_bases(preamble: str) -> list[str]:
    """SR numbers a preamble cites, in order of first mention."""
    out: list[str] = []
    for a, b in PREAMBLE_SR.findall(preamble):
        sr = (a or b).strip().rstrip(".")
        if sr and sr not in out:
            out.append(sr)
    return out


FEDLEX_FILESTORE = "https://fedlex.data.admin.ch/filestore/"


class _FilestoreRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only within the Fedlex filestore."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith(FEDLEX_FILESTORE):
            raise urllib.error.HTTPError(newurl, code, f"redirect outside the Fedlex filestore: {newurl}", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_filestore = urllib.request.build_opener(_FilestoreRedirects)


def file_size(status: int, headers) -> int | None:
    """Size of the whole file behind a (possibly partial) response, if the server says."""
    m = re.fullmatch(r"bytes \d+-\d+/(\d+)", headers.get("Content-Range") or "")
    if status == 206:
        return int(m.group(1)) if m else None
    length = headers.get("Content-Length")
    return int(length) if status == 200 and length else None


def fetch_preambles(acts: dict[str, str], cache: Path, workers: int = 8) -> dict[str, str]:
    """SR -> preamble markup, for acts given as SR -> XML URL.

    Only the start of each file is downloaded (HTTP range requests): the preamble precedes the body.
    """
    # Keyed by XML URL, which names one consolidation, so a newer version of an act is always refetched.
    path = cache / "fedlex_preambles_by_url.json"
    have: dict[str, str] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = sorted(sr for sr in acts if acts[sr] not in have)
    print(f"[fedlex] preambles: {len(have)} cached, {len(todo)} to fetch")

    def one(sr: str) -> tuple[str, str]:
        url = acts[sr]
        if not url.startswith(FEDLEX_FILESTORE):
            raise ValueError(f"{sr}: unexpected XML location {url}")
        for size in (65536, 524288, 4194304):
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": f"bytes=0-{size - 1}"})
            for attempt in range(4):
                try:
                    with _filestore.open(req, timeout=120) as r:
                        expected = int(r.headers.get("Content-Length") or -1)
                        total = file_size(r.status, r.headers)
                        # Read no more than asked for, in case the server ignores the range.
                        raw = r.read(size)
                    if 0 <= len(raw) < min(expected, size):  # connection closed early: retry, don't cache
                        raise http.client.IncompleteRead(raw, min(expected, size) - len(raw))
                    break
                except Exception:
                    if attempt == 3:
                        raise
                    time.sleep(2 ** attempt)
            pre = extract_preamble(raw.decode("utf-8", errors="replace"))
            if pre is not None:
                return sr, pre
            if total is not None and len(raw) >= total:  # the whole file was read: it has no preamble
                return sr, ""
        # Still no end of preamble or start of body after the largest range: don't cache that as "none".
        raise ValueError(f"{sr}: preamble not found within {size} bytes")

    failed: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        futs = [ex.submit(one, sr) for sr in todo]
        for n, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            try:
                sr, pre = fut.result()
                have[acts[sr]] = pre
            except Exception as e:  # noqa: BLE001
                failed.append(str(e))
            if n % 200 == 0:
                path.write_text(json.dumps(have, ensure_ascii=False, indent=0), encoding="utf-8")
    path.write_text(json.dumps(have, ensure_ascii=False, indent=0), encoding="utf-8")
    if failed:
        raise SystemExit(f"[fedlex] {len(failed)} preamble downloads failed, e.g. {failed[0]}; rerun to retry")
    return {sr: have[url] for sr, url in acts.items()}


# Laws many ordinances cite for procedure or organisation only. They are ignored as a basis when an act
# cites another, substantive law too.
GENERIC_BASES = {"101", "172.010", "172.021", "611.0", "172.220.1"}


def ordinance_parents(sr: str, bases: dict[str, list[str]], linked: set[str], depth: int = 2) -> list[str]:
    """The acts with parliamentary businesses that an act rests on, following ordinances that themselves
    rest on ordinances up to `depth` steps. Generic bases count only when nothing else is cited."""
    cited = [b for b in bases.get(sr, []) if b != sr]
    specific = [b for b in cited if b not in GENERIC_BASES]
    out: list[str] = []
    for b in specific or cited:
        if b in linked:
            found = [b]
        elif depth > 1:
            found = ordinance_parents(b, bases, linked, depth - 1)
        else:
            found = []
        for f in found:
            if f not in out:
                out.append(f)
    return out


def keep_in_force(fallbacks: dict[str, str], direct: set[str], ordinances: set[str],
                  bases: dict[str, list[str]]) -> set[str]:
    """The SR numbers where the act in force keeps its place because the act replacing it cannot be linked.

    `fallbacks` maps an SR number whose upcoming act replaces an act in force to the key the latter is
    linked under. `direct` holds the keys of acts with a business of their own, `ordinances` the keys of
    the others with a known preamble, `bases` what each cites. An upcoming act stands when it has a
    business, or when it reaches one through its preamble just as the inheritance pass will find. Keeping
    an act in force changes what its SR number links to, which can cut another upcoming act's path, so this
    repeats until nothing changes; the set only grows, so it ends. It errs towards the act in force: every
    upcoming act that cannot be linked in a round keeps its predecessor, even if keeping one would have let
    another through.

    The same goes for ordinances that the upcoming acts cut off: where one no longer reaches a business but
    did with every act in force in place, the SR numbers along those paths whose upcoming act has no
    business of its own keep their act in force, which restores the paths as they were.
    """
    def state(keep: set[str]) -> tuple[set[str], dict[str, list[str]]]:
        # For each SR number, the act not shown there: the upcoming one where the act in force is kept, and
        # the other way round.
        hidden = {sr if sr in keep else key for sr, key in fallbacks.items()}
        linked = {k.removesuffix(PREV) for k in direct if k not in hidden}
        return linked, {k.removesuffix(PREV): bases.get(k, []) for k in ordinances if k not in hidden}

    old_linked, old_view = state(set(fallbacks))  # every act in force in place, as before any replacement
    keep: set[str] = set()
    while True:
        linked, view = state(keep)
        reached = {sr for sr in view if sr not in linked and ordinance_parents(sr, view, linked)}
        lost = {sr for sr in fallbacks if sr not in keep and sr not in linked and sr not in reached}
        if not lost:
            # Ordinances shown that reach no business. (Upcoming acts that cannot be linked are dealt with
            # above, by keeping their own predecessor.) One that reached a business with every act in force
            # in place keeps the acts in force along those paths, where the upcoming act has no business.
            for sr in view:
                if sr in linked or sr in reached or (sr in fallbacks and sr not in keep):
                    continue
                for path in basis_paths(sr, old_view, old_linked):
                    lost |= {b for b in path if b in fallbacks and b not in keep and b not in linked}
        if not lost:
            return keep
        keep |= lost


def basis_paths(sr: str, bases: dict[str, list[str]], linked: set[str]) -> list[list[str]]:
    """The paths of at most two steps along which ordinance_parents() finds the acts with businesses."""
    out = []
    for b in cited_bases(sr, bases):
        if b in linked:
            out.append([b])
        else:
            out += [[b, c] for c in cited_bases(b, bases) if c in linked]
    return out


def cited_bases(sr: str, bases: dict[str, list[str]]) -> list[str]:
    """The bases ordinance_parents() starts from: those the preamble cites, generic ones only if alone."""
    cited = [b for b in bases.get(sr, []) if b != sr]
    return [b for b in cited if b not in GENERIC_BASES] or cited


def fetch_act_businesses(cache: Path) -> dict[str, set[str]]:
    """eli/cc/... -> {business numbers} via amending and enacting AS acts."""
    path = cache / "fedlex_act_business.json"
    if path.exists():
        return {k: set(v) for k, v in json.loads(path.read_text(encoding="utf-8")).items()}
    prefix = "PREFIX jolux:<http://data.legilux.public.lu/resource/ontology/jolux#>\n"
    q_amend = prefix + """SELECT DISTINCT ?task ?pid WHERE {
      ?d jolux:parliamentDraftId ?pid ; jolux:hasResultingLegalResource ?oc .
      ?task jolux:actToTakeIntoAccount ?oc . }"""
    q_basic = prefix + """SELECT DISTINCT ?cc ?pid WHERE {
      ?d jolux:parliamentDraftId ?pid ; jolux:hasResultingLegalResource ?oc .
      ?cc jolux:basicAct ?oc . }"""
    out: dict[str, set[str]] = {}
    print("[fedlex] amending acts -> consolidation tasks ...")
    for r in sparql_csv(q_amend):
        m = re.match(re.escape(ELI) + r"pudocc/(cc/.+?)/\d{8}/\d+/task$", r["task"])
        b = norm_business(r["pid"])
        if m and b:
            out.setdefault(ELI + m.group(1), set()).add(b)
    print("[fedlex] enacting acts ...")
    for r in sparql_csv(q_basic):
        b = norm_business(r["pid"])
        if b:
            out.setdefault(r["cc"], set()).add(b)
    path.write_text(json.dumps({k: sorted(v) for k, v in out.items()}, indent=0), encoding="utf-8")
    return out


# ------------------------------------------------------- 2. Parliament OData

def fetch_preconsultations(numbers: set[str], cache: Path) -> dict[str, dict]:
    path = cache / "odata_preconsultation.json"
    have: dict[str, dict] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    # Entries cached before "last" was recorded are fetched again.
    todo = sorted(n for n in numbers if n not in have
                  or any("last" not in c for c in have[n]["committees"].values()))
    print(f"[odata] preconsultations: {len(have)} cached, {len(todo)} to fetch")
    for i in range(0, len(todo), 15):
        chunk = todo[i:i + 15]
        flt = "Language eq 'DE' and (" + " or ".join(
            f"BusinessShortNumber eq '{n}'" for n in chunk) + ")"
        url = f"{ODATA}/Preconsultation?" + urllib.parse.urlencode({
            "$filter": flt, "$format": "json",
            "$select": "BusinessShortNumber,BusinessTitle,BusinessTypeAbbreviation,"
                       "CommitteeNumber,Abbreviation1,CommitteeName,PreconsultationDate",
        })
        rows = _odata_all(url)
        for n in chunk:
            have[n] = {"title": None, "type": None, "committees": {}}
        for r in rows:
            b = have[r["BusinessShortNumber"]]
            b["title"] = r["BusinessTitle"]
            b["type"] = r["BusinessTypeAbbreviation"]
            ms = re.search(r"\d+", r["PreconsultationDate"] or "")
            date = (datetime.datetime.fromtimestamp(int(ms.group()) / 1000, datetime.timezone.utc)
                    .date().isoformat() if ms else None)
            c = b["committees"].setdefault(str(r["CommitteeNumber"]), {
                "abbr": r["Abbreviation1"], "name": r["CommitteeName"], "first": date, "last": date})
            if date and (not c["first"] or date < c["first"]):
                c["first"] = date
            if date and (not c["last"] or date > c["last"]):
                c["last"] = date
        path.write_text(json.dumps(have, ensure_ascii=False, indent=0), encoding="utf-8")
    return have


def _odata_day(value: str | None) -> str | None:
    """ISO date of an OData "/Date(ms)/" value; dates before 1970 are negative."""
    ms = re.search(r"-?\d+", value or "")
    return (datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
            + datetime.timedelta(milliseconds=int(ms.group()))).date().isoformat() if ms else None


# Parliament's history gives party names in full; use the short forms Lobbywatch uses for sitting members.
PARTY_SHORT = {
    "Sozialdemokratische Partei der Schweiz": "SP", "Schweizerische Volkspartei": "SVP",
    "Christlichdemokratische Volkspartei der Schweiz": "CVP", "Freisinnig-Demokratische Partei der Schweiz": "FDP",
    "FDP.Die Liberalen": "FDP", "Grüne Partei der Schweiz": "Grüne", "GRÜNE Schweiz": "Grüne",
    "Grünliberale Partei": "GLP", "Liberale Partei der Schweiz": "LPS",
    "Bürgerlich-Demokratische Partei Schweiz": "BDP", "Evangelische Volkspartei der Schweiz": "EVP",
    "Landesring der Unabhängigen": "LdU", "Partei der Arbeit der Schweiz": "PdA", "Lega dei Ticinesi": "Lega",
    "Eidgenössisch-Demokratische Union": "EDU", "Christlich-soziale Partei": "CSP", "Schweizer Demokraten": "SD",
    "Die Mitte": "M", "parteilos": "parteilos",
}

# Substitutes stand in for single meetings; they are not members of the committee.
NOT_MEMBERS = {"Stellvertreter/in"}


def fetch_committee_history(cache: Path, refresh: bool) -> list[dict]:
    """Every committee membership on record, with its dates (MemberCommitteeHistory, about 11k rows)."""
    path = cache / "odata_committee_history.json"
    stale = path.exists() and (time.time() - path.stat().st_mtime) > LW_MAX_AGE_DAYS * 86400
    if path.exists() and not (refresh or stale):
        rows = json.loads(path.read_text(encoding="utf-8"))
        print(f"[odata] committee history: {len(rows)} memberships cached")
        return rows
    rows, skip, page = [], 0, 1000
    while True:
        url = f"{ODATA}/MemberCommitteeHistory?" + urllib.parse.urlencode({
            "$filter": "Language eq 'DE'", "$format": "json", "$top": page, "$skip": skip,
            "$orderby": "ID",
            "$select": "PersonNumber,FirstName,LastName,CommitteeNumber,CommitteeFunctionName,DateJoining,"
                       "DateLeaving,PartyAbbreviation,CantonAbbreviation,CouncilAbbreviation",
        })
        d = json.loads(http_get(url))["d"]
        batch = d if isinstance(d, list) else d["results"]
        rows += [{
            "person": str(r["PersonNumber"]), "name": f"{r['FirstName']} {r['LastName']}",
            "committee": str(r["CommitteeNumber"]), "function": r["CommitteeFunctionName"],
            "from": _odata_day(r["DateJoining"]), "to": _odata_day(r["DateLeaving"]),
            "party": r["PartyAbbreviation"], "canton": r["CantonAbbreviation"], "council": r["CouncilAbbreviation"],
        } for r in batch]
        if len(batch) < page:
            break
        skip += page
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"[odata] committee history: {len(rows)} memberships fetched")
    return rows


def members_between(history: list[dict], committee: str, first: str, last: str) -> dict:
    """Who was on a committee at some point in [first, last]: {"members": [...], "chairs": [...]}."""
    members, chairs = set(), set()
    for r in history:
        if (r["committee"] == committee and r["function"] not in NOT_MEMBERS and r["from"]
                and r["from"] <= last and (r["to"] is None or r["to"] >= first)):
            members.add(r["person"])
            if (r["function"] or "").startswith("Präsident"):
                chairs.add(r["person"])
    return {"members": sorted(members, key=int), "chairs": sorted(chairs, key=int)}


def fetch_business_ids(numbers: set[str], cache: Path) -> dict[str, dict]:
    """Curia Vista business id and title per short number; absent when Curia Vista has no record."""
    path = cache / "odata_business.json"
    have: dict[str, dict | None] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = sorted(n for n in numbers if n not in have)
    print(f"[odata] businesses: {len(have)} cached, {len(todo)} to fetch")
    for i in range(0, len(todo), 15):
        chunk = todo[i:i + 15]
        flt = "Language eq 'DE' and (" + " or ".join(f"BusinessShortNumber eq '{n}'" for n in chunk) + ")"
        rows = _odata_all(f"{ODATA}/Business?" + urllib.parse.urlencode(
            {"$filter": flt, "$format": "json", "$select": "ID,BusinessShortNumber,Title"}))
        for n in chunk:
            have[n] = None
        for r in rows:
            have[r["BusinessShortNumber"]] = {"id": r["ID"], "title": r["Title"]}
        path.write_text(json.dumps(have, ensure_ascii=False), encoding="utf-8")
    return {k: v for k, v in have.items() if v}


# ------------------------------------------------------- 2b. Final votes

# National Council decisions (OData DecisionText) and Council of States decisions (OpenParlData `vote`).
NR_DECISION = {"Ja": "yes", "Nein": "no", "Enthaltung": "abstain", "Hat nicht teilgenommen": "absent",
               "Demissioniert": "resigned"}
SR_DECISION = {"yes": "yes", "no": "no", "abstention": "abstain", "abstention_president": "president",
               "absent": "absent", "excused": "excused", "absent_excused": "excused"}


def _odata_all(url: str) -> list[dict]:
    rows = []
    while url:
        d = json.loads(http_get(url))["d"]
        if isinstance(d, list):
            return rows + d
        rows += d["results"]
        url = d.get("__next")
    return rows


def _odata_date(value: str | None) -> str | None:
    ms = re.search(r"\d+", value or "")
    return (datetime.datetime.fromtimestamp(int(ms.group()) / 1000, datetime.timezone.utc).isoformat(timespec="seconds")
            if ms else None)


def _nr_decision(text: str) -> str:
    if text.startswith("Entschuldigt"):
        return "excused"
    if "Präsident" in text:
        return "president"
    return NR_DECISION.get(text, text)


def is_final_vote(subject: str | None) -> bool:
    """The DE dataset labels some final votes in French or Italian, sometimes with a prefix/suffix."""
    s = (subject or "").strip()
    return bool(re.search(r"Schlussabstimmung|Vote final|Votazione finale", s)) and not s.startswith("Ordnungsantrag")


def _final_votes_for(number: str) -> list[dict]:
    """All final votes (both councils) on one business, with each member's decision by PersonNumber."""
    flt = f"Language eq 'DE' and BusinessShortNumber eq '{number}'"
    nr = [v for v in _odata_all(f"{ODATA}/Vote?" + urllib.parse.urlencode({
              "$filter": flt, "$format": "json",
              "$select": "ID,Subject,BillTitle,SessionName,MeaningYes,VoteEnd"}))
          if is_final_vote(v.get("Subject"))]
    out = []
    for v in sorted(nr, key=lambda v: _odata_date(v["VoteEnd"]) or ""):
        rows = _odata_all(f"{ODATA}/Voting?" + urllib.parse.urlencode({
            "$filter": f"Language eq 'DE' and IdVote eq {v['ID']}", "$format": "json",
            "$select": "PersonNumber,DecisionText"}))
        dec = {str(r["PersonNumber"]): _nr_decision(r["DecisionText"]) for r in rows}
        out.append({"council": "NR", "id": str(v["ID"]), "date": _odata_date(v["VoteEnd"]),
                    "session": v.get("SessionName"), "bill": v.get("BillTitle") or None,
                    "meaning_yes": v.get("MeaningYes"), "decisions": dec})

    # Council of States: OpenParlData. Its votings carry no bill title, so pair them with the National
    # Council's final votes on the same business in chronological order (both councils hold final votes
    # on the same day, bill by bill). If the counts differ, the bill stays unknown.
    year = int(number[:2]) + (2000 if int(number[:2]) < 50 else 1900)
    if year < 2010:  # Council of States per-member electronic votes are published from 2014 on
        return out
    aff = json.loads(http_get(f"{OPD}/affairs?" + urllib.parse.urlencode(
        {"body_key": "CHE", "number": number, "limit": 1})))["data"]
    if aff:
        vts = json.loads(http_get(f"{OPD}/affairs/{aff[0]['id']}/votings?limit=500"))["data"]
        sr = sorted((v for v in vts if str(v.get("external_id", "")).startswith("Council_2_")
                     and is_final_vote((v.get("title") or {}).get("de"))),
                    key=lambda v: v["date"])
        # Pair within each day only: both councils hold their final votes on a bill the same day.
        nr_by_day: dict[str, list] = {}
        for o in out:
            nr_by_day.setdefault((o["date"] or "")[:10], []).append(o["bill"])
        sr_by_day: dict[str, list] = {}
        for v in sr:
            sr_by_day.setdefault(v["date"][:10], []).append(v)
        for v in sr:
            day = v["date"][:10]
            same_day, nr_bills = sr_by_day[day], nr_by_day.get(day, [])
            bill = nr_bills[same_day.index(v)] if len(same_day) == len(nr_bills) else None
            votes = json.loads(http_get(f"{OPD}/votes?" + urllib.parse.urlencode(
                {"voting_id": v["id"], "limit": 100})))["data"]
            dec = {str(x["external_id"]).rsplit("_", 1)[-1]: SR_DECISION.get(x["vote"], x["vote"]) for x in votes}
            out.append({"council": "SR", "id": v["external_id"], "date": v["date"][:19],
                        "session": None, "bill": bill,
                        "meaning_yes": (v.get("meaning_of_yes") or {}).get("de"), "decisions": dec})
    return out


def fetch_final_votes(numbers: set[str], cache: Path, workers: int = 12) -> dict[str, list[dict]]:
    path = cache / "final_votes.json"
    have: dict[str, list[dict]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = sorted(n for n in numbers if n not in have)
    print(f"[votes] final votes: {len(have)} businesses cached, {len(todo)} to fetch")
    failed: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(_final_votes_for, n): n for n in todo}
        for i, f in enumerate(concurrent.futures.as_completed(futs), 1):
            try:
                have[futs[f]] = f.result()
            except Exception as e:  # keep going; a failed business is retried on the next run
                print(f"  ! {futs[f]}: {e}", file=sys.stderr)
                failed.append(futs[f])
            if i % 50 == 0:
                print(f"  {i}/{len(todo)}")
                path.write_text(json.dumps(have, ensure_ascii=False), encoding="utf-8")
    path.write_text(json.dumps(have, ensure_ascii=False), encoding="utf-8")
    if failed:
        # Don't publish "no votes" for a business whose lookup failed; successes stay cached for the rerun.
        raise SystemExit(f"[votes] {len(failed)} lookups failed (e.g. {', '.join(sorted(failed)[:5])}); rerun to retry")
    return have


def votes_for_act(abbr: str | None, title: str, votes: list[dict]) -> list[dict]:
    """Keep the final votes on the bill(s) of a business that concern this act."""
    def concerns(bill: str | None) -> bool:
        if not bill:
            return False
        if abbr and re.search(r"\b" + re.escape(abbr) + r"\b", bill):
            return True
        # "Bundesgesetz vom 18. März 1994 über die Krankenversicherung (KVG)" -> "Bundesgesetz über die Krankenversicherung"
        short = re.sub(r"\s+vom\s+\d{1,2}\.\s*\S+\s+\d{4}", "", title)
        short = re.sub(r"\s*\([^)]*\)\s*$", "", short).strip()
        return len(short.split()) > 2 and short.lower() in bill.lower()
    hit = [v for v in votes if concerns(v["bill"])]
    if hit:
        return [v | {"attributed": True} for v in hit]
    # Otherwise the act was amended via another bill's annex: keep every final vote except on decrees
    # about popular initiatives, which don't change statute law. That is only unambiguous when each
    # council voted on a single bill whose title is known; with several bills, or a bill title the source
    # doesn't publish, the votes are shown but not counted as votes on this act.
    rest = [v for v in votes if not (v["bill"] or "").startswith("Bundesbeschluss über die Volksinitiative")]
    per_council: dict[str, int] = {}
    for v in rest:
        per_council[v["council"]] = per_council.get(v["council"], 0) + 1
    single = all(n == 1 for n in per_council.values()) and all(v["bill"] for v in rest)
    return [v | {"attributed": single} for v in rest]


# ----------------------------------------------------------- 3. Lobbywatch

LW_MAX_AGE_DAYS = 7  # Lobbywatch publishes weekly; never present an older export as current.


def web_url(url: str | None) -> str | None:
    """An http(s) URL with its scheme and host in lower case (the export has "HTTP://SG.CH"), else None."""
    try:
        u = urllib.parse.urlsplit((url or "").strip())
    except ValueError:  # e.g. "https://[broken"
        return None
    if u.scheme.lower() not in ("http", "https") or not u.hostname:
        return None
    return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), u.path, u.query, u.fragment))


def load_lobbywatch(cache: Path, refresh: bool) -> tuple[dict[str, list[dict]], str]:
    """Returns the tables and the export's date (newest file timestamp in the archive)."""
    zpath = cache / "lobbywatch_export_flat.json.zip"
    stale = zpath.exists() and (time.time() - zpath.stat().st_mtime) > LW_MAX_AGE_DAYS * 86400
    if refresh or stale or not zpath.exists():
        print("[lobbywatch] downloading weekly export ...")
        zpath.write_bytes(http_get(LW_EXPORT, accept="application/zip", timeout=600))
    tables = {}
    with zipfile.ZipFile(zpath) as z:
        names = {Path(n).name: n for n in z.namelist()}
        export_date = max(datetime.datetime(*i.date_time).date() for i in z.infolist()
                          if Path(i.filename).name.startswith("flat_")).isoformat()
        for t in LW_TABLES:
            rows = json.loads(z.read(names[f"flat_{t}.json"]))
            # Normalise numeric ids/foreign keys to strings so joins don't depend on JSON typing.
            tables[t] = [{k: (str(v) if isinstance(v, int) and not isinstance(v, bool) else v)
                          for k, v in r.items()} for r in rows]
    return tables, export_date


def is_current(row: dict) -> bool:
    return not row.get("bis")


def build_people(lw: dict[str, list[dict]]) -> tuple[dict, dict, dict, dict]:
    """Returns (persons, committees_by_parl_number, members_by_lw_committee, organisations).

    Mandates refer to organisations by Lobbywatch id; the organisations table holds their name and sector.
    """
    by_id = lambda t: {r["id"]: r for r in lw[t]}  # noqa: E731
    org, grp, br = by_id("organisation"), by_id("interessengruppe"), by_id("branche")
    kom, partei, person = by_id("kommission"), by_id("partei"), by_id("person")

    # Most recent compensation figure per current mandate (as shown on lobbywatch.ch).
    pay: dict[str, tuple[str, str]] = {}
    for r in lw["interessenbindung_jahr"]:
        cur = pay.get(r["interessenbindung_id"])
        if r.get("verguetung") is not None and (cur is None or r["jahr"] > cur[0]):
            pay[r["interessenbindung_id"]] = (r["jahr"], r["verguetung"])

    orgs: dict[str, dict] = {}

    def org_info(oid: str) -> dict:
        if oid not in orgs:
            o = org.get(oid) or {}
            g = grp.get(o.get("interessengruppe_id") or "") or {}
            b = br.get(g.get("branche_id") or "") or {}
            orgs[oid] = {
                "name": o.get("anzeige_name_de") or o.get("name_de") or o.get("name"),
                "uid": o.get("uid"),
                # Lobbywatch's legal form; "Parlamentarische Gruppe" entries are cross-party groups of
                # members of parliament named after their topic (e.g. "Sport"), not companies or clubs.
                "legal_form": o.get("rechtsform"),
                "lobby_group": g.get("name_de"),
                "sector": b.get("name_de"),
                # Lobbywatch committee ids of the committees that oversee this sector.
                "sector_committees": sorted({k for k in (b.get("kommission_id"), b.get("kommission2_id")) if k}),
            }
            home = web_url(o.get("homepage")) if o.get("rechtsform") in PARLIAMENTARY_GROUPS else None
            if home:
                # A group's homepage is usually that of the interest group running its secretariat.
                orgs[oid]["homepage"] = home
        return {"org_id": oid}

    committees = {}
    for k in kom.values():
        if k.get("parlament_committee_number") and is_current(k):
            committees[k["parlament_committee_number"]] = {
                "lw_id": k["id"], "abbr": k["abkuerzung_de"] or k["abkuerzung"],
                "name": k["name_de"] or k["name"]}

    sitting = {p["id"]: p for p in lw["parlamentarier"] if not p.get("im_rat_bis")}
    persons: dict[str, dict] = {}
    for p in sitting.values():
        persons[p["id"]] = {
            "name": f'{p["vorname"]} {p["nachname"]}',
            "party": (partei.get(p.get("partei_id") or "") or {}).get("abkuerzung_de") or p.get("partei"),
            "canton": p.get("kanton"), "council": p.get("rat_de"),
            "lobbywatch_id": p["id"], "parlament_number": p.get("parlament_number"),
            "person_number": p.get("parlament_biografie_id"),
            "interests": [], "badges": [],
        }
    for r in lw["interessenbindung"]:
        if r["parlamentarier_id"] in persons and is_current(r):
            item = {"art": r["art"], "function": r["funktion_im_gremium"], "since": r["von"],
                    **org_info(r["organisation_id"])}
            if r["id"] in pay:
                year, chf = pay[r["id"]]
                item["compensation_year"] = year
                # Lobbywatch stores the 2022+ legal minimum (paid / unpaid) as sentinel values.
                # Interpretation of 0/1/-1 inferred from the value distribution; confirm with Lobbywatch.
                item["compensation"] = {"0": "unpaid", "1": "paid", "-1": "unknown"}.get(chf, "amount")
                if item["compensation"] == "amount":
                    item["compensation_chf"] = int(chf)
            persons[r["parlamentarier_id"]]["interests"].append(item)

    mandates: dict[str, list[dict]] = {}
    for m in lw["mandat"]:
        if is_current(m):
            mandates.setdefault(m["person_id"], []).append(
                {"art": m["art"], "function": m["funktion_im_gremium"], **org_info(m["organisation_id"])})
    for z in lw["zutrittsberechtigung"]:
        if z["parlamentarier_id"] in persons and is_current(z):
            pe = person.get(z["person_id"]) or {}
            persons[z["parlamentarier_id"]]["badges"].append({
                "holder": f'{pe.get("vorname", "")} {pe.get("nachname", "")}'.strip(),
                "function": z.get("funktion"), "occupation": pe.get("beruf"),
                "mandates": mandates.get(z["person_id"], []),
            })

    members: dict[str, list[str]] = {}
    for r in lw["in_kommission"]:
        if is_current(r) and r["parlamentarier_id"] in persons:
            members.setdefault(r["kommission_id"], []).append(r["parlamentarier_id"])
    return persons, committees, members, orgs


# ------------------------------------------------------------------ main


def details_path(out: Path) -> Path:
    """influence.json -> influence-details.json, next to it."""
    return out.with_name(out.stem + "-details" + out.suffix)


def is_upcoming(act: dict) -> bool:
    """Whether a catalogue entry enters into force after today."""
    return (act.get("in_force_from") or "") > datetime.date.today().isoformat()


def reader_url(eli: str) -> str:
    """Human-facing Fedlex page; the fedlex.data.admin.ch ELI URI is an RDF identifier, not a reader page."""
    return eli.replace("https://fedlex.data.admin.ch/eli/", "https://www.fedlex.admin.ch/eli/") + "/de"


def act_record(sr: str, c: dict) -> dict:
    """The descriptive part of an act's output record, from its catalogue entry."""
    out = {"sr": sr, "abbr": c["abbr"], "title": c["title"], "eli": c["eli"], "fedlex_url": reader_url(c["eli"])}
    if c.get("in_force_from"):
        out["in_force_from"] = c["in_force_from"]
        if r := c.get("replaces"):
            out["replaces"] = {"abbr": r["abbr"], "title": r["title"], "eli": r["eli"], "fedlex_url": reader_url(r["eli"])}
    return out


def split_output(out: dict) -> tuple[dict, dict]:
    """Move what only law and member pages need (final votes, consultations) into a second file that the
    site loads after its first render, so the overview and search come up sooner."""
    core = {k: v for k, v in out.items() if k != "consultations"}
    core["businesses"] = {n: {k: v for k, v in b.items() if k != "final_votes"} for n, b in out["businesses"].items()}
    details = {"generated_at": out["generated_at"],
               "final_votes": {n: b["final_votes"] for n, b in out["businesses"].items() if b.get("final_votes")},
               "consultations": out["consultations"]}
    return core, details


def merge_output(core: dict, details: dict) -> dict:
    """Inverse of split_output."""
    out = dict(core, consultations=details["consultations"])
    out["businesses"] = {n: dict(b, final_votes=details["final_votes"].get(n, [])) for n, b in core["businesses"].items()}
    return out

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--refresh", action="store_true", help="ignore caches and refetch everything")
    ap.add_argument("--out", default=str(ROOT / "docs" / "data" / "influence.json"))
    args = ap.parse_args()

    cache = ROOT / "data" / "influence"
    cache.mkdir(parents=True, exist_ok=True)
    if args.refresh:
        for f in cache.glob("*.json"):
            f.unlink()
    elif not (cache / CATALOGUE).exists():
        # A new catalogue may select acts that caches built with an older one know nothing of.
        for name in CATALOGUE_DEPENDENT:
            (cache / name).unlink(missing_ok=True)

    catalog = fetch_active_acts(cache)
    # The act in force today that an upcoming act replaces is linked too, under a key of its own, so that
    # its page stays if the upcoming act turns out to have no business and no basis to inherit from.
    # `pending` rather than the date, so that a catalogue cached across the date keeps the fallback too.
    fallbacks = {sr: sr + PREV for sr, v in catalog.items() if v.get("pending") and v.get("replaces")}
    catalog |= {key: catalog[sr]["replaces"] for sr, key in fallbacks.items()}
    eli2sr = {v["eli"]: sr for sr, v in catalog.items()}

    act_biz = fetch_act_businesses(cache)
    sr_biz = {eli2sr[cc]: sorted(b) for cc, b in act_biz.items() if cc in eli2sr}
    numbers = {b for bs in sr_biz.values() for b in bs}
    print(f"[join] {len(sr_biz)} active acts <- {len(numbers)} parliamentary businesses")

    pre = fetch_preconsultations(numbers, cache)
    finals = fetch_final_votes(numbers, cache)
    biz_ids = fetch_business_ids(numbers, cache)
    lw, lw_date = load_lobbywatch(cache, args.refresh)
    persons, committees, members, orgs = build_people(lw)
    pnum2lw = {p["person_number"]: pid for pid, p in persons.items() if p.get("person_number")}
    history = fetch_committee_history(cache, args.refresh)

    acts, biz_out = {}, {}
    for sr, bs in sorted(sr_biz.items()):
        businesses, comm_nums, comm_count = [], {}, {}
        for b in bs:
            info = pre.get(b) or {}
            cs = info.get("committees", {})
            if b not in biz_out:
                fv = []
                for v in finals.get(b, []):
                    counts: dict[str, int] = {}
                    decisions = {n: (SR_DECISION if v["council"] == "SR" else NR_DECISION).get(d, d)
                                 for n, d in v["decisions"].items()}
                    for d in decisions.values():
                        counts[d] = counts.get(d, 0) + 1
                    fv.append({k: v[k] for k in ("council", "id", "date", "bill", "meaning_yes")} | {
                        "counts": counts,
                        # Only sitting members tracked by Lobbywatch, keyed by Lobbywatch id.
                        "decisions": {pnum2lw[n]: d for n, d in decisions.items() if n in pnum2lw},
                    })
                known = biz_ids.get(b)
                biz_out[b] = {
                    "title": info.get("title") or (known or {}).get("title"), "type": info.get("type"),
                    "committees": sorted(c["abbr"] for c in cs.values() if c["abbr"]),
                    # Who sat on each committee while it pre-consulted this business (parliament person numbers).
                    "preconsultations": {n: {"first": c["first"], "last": c["last"],
                                             **members_between(history, n, c["first"], c["last"])}
                                         for n, c in sorted(cs.items()) if n in committees and c.get("first")},
                    "final_votes": fv,
                    # Link only businesses Curia Vista knows; older ones (roughly pre-1993) have no record and
                    # the page would render empty.
                    "url": (f"https://www.parlament.ch/de/ratsbetrieb/suche-curia-vista/geschaeft?AffairId={known['id']}"
                            if known else None),
                }
            # Which of the business's final votes concern this act, and whether that is certain.
            businesses.append({"number": b, "votes": [
                {"id": v["id"], "attributed": v["attributed"]}
                for v in votes_for_act(catalog[sr]["abbr"], catalog[sr]["title"] or "", finals.get(b, []))]})
            for n, c in cs.items():
                comm_nums[n] = max(comm_nums.get(n, ""), c.get("last") or "")
                comm_count[n] = comm_count.get(n, 0) + 1
        comms = []
        # Lead committees first: those that pre-consulted most of this act's businesses, then most recent.
        for n, last in sorted(comm_nums.items(), key=lambda kv: (comm_count[kv[0]], kv[1]), reverse=True):
            c = committees.get(n)
            if not c:
                continue  # subcommittees, joint/ad-hoc committees not tracked by Lobbywatch
            comms.append({"number": n, "businesses": comm_count[n], "last_preconsultation": last or None})
        acts[sr] = act_record(sr, catalog[sr]) | {"businesses": businesses, "committees": comms}

    # Acts without a parliamentary business of their own (mostly Federal Council ordinances) inherit the
    # committees of the laws their preamble cites as their basis.
    eli2url = fetch_first_xml_urls(
        [v["eli"] for v in catalog.values() if v.get("pending")], cache) | fetch_xml_urls(cache)
    unlinked = {sr: eli2url[v["eli"]] for sr, v in catalog.items()
                if sr not in acts and not sr.startswith("0.") and v["eli"] in eli2url}
    bases = {sr: preamble_bases(pre) for sr, pre in fetch_preambles(unlinked, cache).items()}
    # Decide each fallback before ordinances look up their bases, so that they find the act at its SR number.
    keep = keep_in_force(fallbacks, set(acts), set(unlinked), bases)
    restored = {}
    for sr, key in fallbacks.items():
        if sr not in keep:
            acts.pop(key, None), unlinked.pop(key, None), bases.pop(key, None), catalog.pop(key)
            continue
        restored[sr], catalog[sr] = catalog[sr], catalog.pop(key)
        unlinked.pop(sr, None), bases.pop(sr, None)  # the upcoming act's; the kept act's replace them if known
        if key in acts:
            acts[sr] = acts.pop(key) | {"sr": sr}
        if key in unlinked:
            unlinked[sr], bases[sr] = unlinked.pop(key), bases.pop(key, [])
        print(f"[join] {sr}: nothing links the act replacing it yet; keeping the act in force")
    # Only the businesses of the acts kept.
    biz_out = {n: b for n, b in biz_out.items() if n in {ab["number"] for a in acts.values() for ab in a["businesses"]}}
    linked = set(acts)
    for sr in sorted(unlinked):
        parents = ordinance_parents(sr, bases, linked)
        if not parents:
            continue
        comms, seen = [], set()
        for p in parents:
            for c in acts[p]["committees"]:
                if c["number"] not in seen:
                    seen.add(c["number"])
                    comms.append({**c, "via": p})
        acts[sr] = act_record(sr, catalog[sr]) | {"businesses": [], "committees": comms, "based_on": parents}
        if (cites := cited_bases(sr, bases)) != parents:
            # Reached partly through other ordinances (or some cited acts have no committees): say both.
            acts[sr]["cites"] = cites
    for sr, succ in restored.items():
        if sr in acts:
            r = act_record(sr, succ)
            acts[sr]["replaced_by"] = {k: r[k] for k in ("abbr", "title", "eli", "fedlex_url", "in_force_from")}
    inherited = sum(1 for a in acts.values() if "based_on" in a)
    print(f"[join] {inherited} more acts linked through the laws they are based on")

    # Public consultations on changes to each act: who was asked, and who answered, is in the documents
    # on each consultation's Fedlex page (addressee list, submissions, result report).
    eli2act = {a["eli"]: sr for sr, a in acts.items()}
    # Consultations on the acts an act replaced, or on the act about to replace it, concern the act at that SR
    # number too (they are often the consultation on the replacement itself).
    for sr in acts:
        for entry in (catalog[sr], restored.get(sr)):
            while entry:
                eli2act.setdefault(entry["eli"], sr)
                entry = entry.get("replaces")
    cons_out = {}
    for cid, c in sorted(fetch_consultations(cache, args.refresh).items(), key=lambda kv: kv[1]["start"] or ""):
        hits = sorted({eli2act[e] for e in c["acts"] if e in eli2act})
        if hits:
            cons_out[cid] = {k: c[k] for k in ("title", "start", "end", "by")} | {
                "url": consultation_page(cid, c["start"], c["end"], datetime.date.today().isoformat()),
                **({"docs": c["docs"]} if c.get("docs") else {})}
            for sr in hits:
                acts[sr].setdefault("consultations", []).append(cid)
    print(f"[join] {len(cons_out)} consultations on {sum(1 for a in acts.values() if 'consultations' in a)} acts")

    # Publish only the final votes some act points to; the rest concern bills outside this dataset.
    used_votes = {v["id"] for a in acts.values() for b in a["businesses"] for v in b["votes"]}
    for b in biz_out.values():
        b["final_votes"] = [v for v in b["final_votes"] if v["id"] in used_votes]

    # Committees once, rather than copied into every act they handled.
    comm_out = {}
    for n in sorted({c["number"] for a in acts.values() for c in a["committees"]}):
        c, mem = committees[n], members.get(committees[n]["lw_id"], [])
        comm_out[n] = {**c, "members": mem, "sector_matched_interests": sum(
            1 for pid in mem for i in persons[pid]["interests"]
            if c["lw_id"] in orgs[i["org_id"]]["sector_committees"])}
    on_committees = {pid for c in comm_out.values() for pid in c["members"]}
    # Members who sat on those committees then but are no longer in parliament: Lobbywatch has no record of
    # them, so keep what parliament's history says (their latest membership row).
    then = {m for b in biz_out.values() for pc in b["preconsultations"].values() for m in pc["members"]}
    former = {}
    for r in sorted(history, key=lambda r: r["from"] or ""):
        if r["person"] in then and r["person"] not in pnum2lw:
            former[r["person"]] = {"name": r["name"], "party": PARTY_SHORT.get(r["party"], r["party"]), "canton": r["canton"], "council": r["council"]}
    used_orgs = {i["org_id"] for p in persons.values() for i in p["interests"]} | {
        m["org_id"] for p in persons.values() for b in p["badges"] for m in b["mandates"]}
    out = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "license": "CC BY-SA 4.0 (derived from Lobbywatch.ch current data; see https://lobbywatch.ch/datenexport/)",
        "lobbywatch_export_date": lw_date,
        "sources": {
            "fedlex": FEDLEX, "parliament_odata": ODATA + "/Preconsultation, /Vote, /Voting",
            "openparldata": OPD + "/votings, /votes (Council of States)",
            "lobbywatch": LW_EXPORT,
        },
        "caveats": [
            "Committee members are shown both as they were while a business was pre-consulted (parliament's"
            " membership history, from the 1990s) and as they are today. Interests are always TODAY's: Lobbywatch"
            " publishes current declarations only, so former members have none here.",
            "Acts are linked through the parliamentary businesses that Fedlex ties to them. Ordinances, which"
            " parliament doesn't vote on, inherit the committees of the laws their preamble cites as their basis.",
            "Acts already published with a later date of entry into force are included and marked with that date;"
            " one that replaces an act in force under the same SR number takes its place, unless nothing links it"
            " to parliament yet. Consultations on an act that another replaced under the same SR number stay with"
            " that SR number.",
            "A declared interest is a disclosed fact, not evidence of improper influence.",
            "Final votes are shown only for members still in office. Council of States final votes are matched"
            " to bills by order when a business has several bills.",
        ],
        "stats": {"acts": len(acts), "acts_via_basis": inherited,
                  "acts_upcoming": sum(1 for a in acts.values() if is_upcoming(a)), "businesses": len(biz_out),
                  "persons": len(persons), "persons_on_committees": len(on_committees),
                  "former_members": len(former), "consultations": len(cons_out),
                  "organisations": len(used_orgs)},
        "acts": acts,
        "businesses": biz_out,
        "committees": comm_out,
        # Every sitting member, so that each has a page, not only those on a committee linked to an act.
        "persons": {pid: persons[pid] for pid in sorted(persons, key=int)},
        "organisations": {oid: orgs[oid] for oid in sorted(used_orgs, key=int)},
        # Keyed by parliament person number, like the members in businesses[*].preconsultations.
        "former_members": {k: former[k] for k in sorted(former, key=int)},
        "consultations": cons_out,
    }
    core, details = split_output(out)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    for path, part in ((out_path, core), (details_path(out_path), details)):
        path.write_text(json.dumps(part, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"[done] {args.out} (+ {details_path(out_path).name}): {out['stats']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
