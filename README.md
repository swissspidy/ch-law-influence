# Who oversees this law?

For each Swiss federal act in force, this lists:
- the parliamentary businesses that enacted or amended it,
- the committees that pre-consulted those businesses,
- who sat on those committees while they debated it, and which of them are still in parliament,
- those committees' current members, with their declared mandates and the people they gave parliament access badges to,
- how each member voted in the final vote (*Schlussabstimmung*) on the act,
- and the public consultations (*Vernehmlassungen*) on changes to it, with links to who was invited and who answered.

**Site:** https://swissspidy.github.io/ch-law-influence/ (deployed from `docs/` by [`pages.yml`](.github/workflows/pages.yml))

The site has a page for each:
- **law**: public consultations on it, committees that prepared it, who sat on them at the time, their members today ranked by paid mandates in the sectors the committee oversees, and their final votes;
- **member of parliament**: committees, the laws they helped prepare as a committee member, the members they share an organisation with, mandates grouped by sector, access-badge guests, and every final vote on a linked act;
- **organisation**: members with a mandate there or a badge guest from there, the committees overseeing its sector, and the laws those committees handled;
- **committee**: members and the laws it pre-consulted.

The overview ranks committees by the share of members holding a paid mandate in the sectors they oversee, and lists the organisations with the most members of parliament (and their parties), the best-connected members, the members and organisations with the highest declared compensation, the largest parliamentary groups and the sectors with the most paid mandates.

**Network.** Two members are connected when they hold a mandate at the same organisation; parties and parliamentary groups are left out, since they connect their members by definition. The network score is eigenvector centrality on that graph, where an organisation with *k* members adds 1/(*k*−1) to each pair, so a tie through a small board weighs more than one through a large association. A score of 100 marks the most central member; the others are scaled to it. Because a member's score is proportional to the sum, over their organisations, of the organisation's weight times the scores of the other members there, each organisation's share of that sum is shown on the member page as where the score comes from. It is computed in the browser from the published mandates.

Lobbywatch files parliamentary groups (cross-party clubs of members of parliament, such as the group "Sport") as organisations named after their topic. The site labels them as groups and links the site Lobbywatch records for each, usually that of the interest group running its secretariat.

This grew out of [lean-ch-law](https://github.com/swissspidy/lean-ch-law), a formal verification of Swiss federal law. It is a separate project because its goal, data licence and update cadence are different.

## How the data is joined

[`tools/fetch_influence.py`](tools/fetch_influence.py) builds [`docs/data/influence.json`](docs/data/influence.json) and [`influence-details.json`](docs/data/influence-details.json) from public sources:

1. **[Fedlex SPARQL](https://fedlex.data.admin.ch/sparqlendpoint)**: acts in force in the Classified Compilation (SR). Each SR act (`eli/cc`) is traced back through the AS act (`eli/oc`) that enacted or amended it to the draft with `jolux:parliamentDraftId`, which is the Curia Vista business number (e.g. `21.063`).
   - This covers 826 acts from 755 businesses: about a quarter from 2019 on, most from 2000–2018, and some from the 1980s and 1990s.
   - Pre-1993 businesses have no Curia Vista record, so they are listed without a link.
   - Acts already published with a later date of entry into force (Fedlex: *noch nicht in Kraft*) are included too, marked with that date and listed on the overview. One that takes over the SR number of an act in force (such as the Verpackungsverordnung, which replaces the beverage packaging ordinance VGV at SR 814.621 on 1 January 2027) takes its place, and its page names the act it replaces. If nothing links the new act to parliament yet (no business, no basis in its preamble), the act in force keeps the page and names its successor instead. An act in force that directly replaced another under the same SR number names it too, so that consultations Fedlex links only to the old act stay on the page.
   - **Ordinances** never go through parliament. Each ordinance's preamble (*Ingress*, "gestützt auf Artikel 96 KVG") names the laws it rests on, so an ordinance inherits the committees of those laws. Only the start of each XML file is downloaded to read it. Procedural bases (Constitution, RVOG, VwVG, FHG, BPG) are ignored when a substantive law is cited too, and an ordinance resting on another ordinance follows it one step further (the page names that ordinance). Some acts with no linked business are laws older than the Fedlex links; they are handled the same way. This adds about 1,650 acts and covers 2,035 of the 2,163 domestic acts in force.
2. **[Parliament OData](https://ws.parlament.ch/odata.svc/)**:
   - `Preconsultation`: which committees pre-consulted each business (e.g. `SGK-N`, `SGK-S`), and when.
   - `MemberCommitteeHistory`: every committee membership with its start and end dates (substitutes excluded). Everyone who sat on the committee at some point between its first and last session on a business counts as a member at the time. The records start in the 1990s; older debates have no members listed.
3. **[Lobbywatch.ch](https://lobbywatch.ch/datenexport/) weekly export**:
   - the committees' current members,
   - their declared mandates, marked paid or unpaid, with the amount where it is known,
   - the people they gave access badges to, and those people's own mandates.

   A mandate is highlighted when Lobbywatch files the organisation under a sector that the committee oversees.
4. **[Fedlex SPARQL](https://fedlex.data.admin.ch/sparqlendpoint)** again: public consultations (`jolux:Consultation`) and the acts in force each would change (`foreseenImpactToLegalResource`), from 2000 on. Fedlex records only categories of participants (cantons, parties, the public); the names are in each consultation's PDFs, which the site links: the addressee list, the submissions and the result report.
5. **Final votes** per member on each business's bill(s) for the act:
   - National Council: Parliament OData (`Vote`/`Voting`).
   - Council of States: [OpenParlData.ch](https://openparldata.ch) (`votings`/`votes`), from 2010 on.

   A vote is counted against an act when the bill names the act, or when each council voted on a single bill with a known title. Other votes are shown, marked `*`, but not counted.

```bash
python3 tools/fetch_influence.py            # uses the cache in data/influence/
python3 tools/fetch_influence.py --refresh  # refetch everything
python3 -m pytest -q tests                  # offline tests
```

The data comes in two files. `influence.json` is what every page needs; `influence-details.json` holds the final votes (`final_votes`, keyed by business number) and `consultations`, which only law and member pages show, and the site loads it after the first page is drawn. Together they hold `acts`, `businesses`, `committees`, `persons` (every sitting member), `former_members` (members at the time of a debate who have since left parliament, keyed by parliament person number), `consultations` and `organisations` tables that refer to each other by key, so that each record appears once. Each organisation carries Lobbywatch's `legal_form`; parliamentary groups also carry a `homepage`. `businesses` lists only the final votes that some act refers to, and under `preconsultations` the members (parliament person numbers) of each committee while it handled the business.

### Experimental: reading the statements of a consultation

`tools/parse_statements.py` is a proof of concept that is not wired into the site yet. It turns the statements PDF of a consultation run through the federal online tool (one form per sender: overall stance per act, then stance, counter-proposal and reason per article) into records, and can search them. Senders and their categories come from the PDF's bookmarks: the first level from the top where most bookmarks have no children, so headings that some letters keep are not taken for senders. At that level each bookmark is judged by its title (`bookmark_kind`): a category ("Kantone", "STN Organisationen", "4 Wirtschaft" among other categories) holds the senders below it, or without any counts as one unnamed sender filed under it; an alphabetical range ("A-B") names nothing; a sender whose children read like its siblings ("STN Kt. ZH" holding "STN AFG", ...) holds senders filed one level too deep. A heading of a merged letter ("1. Allgemeine Bemerkungen", "Art. 7", a title citing an article), a later page ("Page 2"), an enclosure of the sender before ("Kanton GE Annexe", a "Fragebogen" or "Beilage" whose first distinctive words match) and a repeat of the sender before start no sender of their own; a list of senders or contents before the first sender is skipped. A bookmark that names no sender ("Page 1", "Stellungnahme von", "img465", a salutation, a cut-off paragraph, a title that recurs throughout the bundle) starts an unnamed sender, and where a category's bookmarks are mostly pages and headings, none of them is taken for a name: an unnamed sender is preferred to a wrong name. A bookmark that says its sender waived the statement ("Verzicht") marks that sender `waiver: true`. A form submission also starts at its contact page, named there, which covers bundles that bookmark only categories, the sections of each form, or nothing at all; in a bundle of section bookmarks, another document is kept as an unnamed sender only if it has a bookmark at the level taken for senders; otherwise its pages stay part of the sender before it. The first page of the federal offices' answer form for letters ("Stellungnahme von / Name / Firma / Organisation / Amt: ...") names its sender where no bookmark does (in bundles without bookmarks, or in an unnamed sender's pages). The forms are read from the text in content order (`pdftotext -raw`), which keeps each label before its value even where the layout centres the label or a page break splits the value. It needs `pdftotext` and `pdftohtml` (poppler-utils). Statements sent by email are in the PDF only as page images, so for those it records just the attachment's name, and per sender the number of pages without text (which can include blank pages).

```bash
python3 tools/parse_statements.py proj/2025/57/cons_1 --act 2 --search Carbotech
```

`--act` limits the summary to one act; `--search` looks through every act and labels each hit with its act.

`tools/build_statements.py` puts this on the site: for each consultation on it that opened since 2021, it writes a small summary to `docs/data/statements/<id>.json` (who sent a statement, by category, and for the online form the stances per act and article; no statement text). Bookmarks often head groups or the sections of a letter rather than name a sender, so a bundle's sender list is published only if it looks like one (no more than 30 pages a sender, hardly any names that read like headings, none repeated, most documents named); otherwise only the online-form submissions are listed, whose names come from their contact pages, and the page links the PDF. Annexes, refusals, a sender's second document and the bundle's own contents pages are not counted as senders, and answers left at the form's prompt are not counted as answers. Together they take about 2 MB. A law page loads one only when its consultation is opened. The PDFs are downloaded one at a time and deleted after parsing, and each summary keeps the URLs it was built from, so a consultation is read again only when they change. The *Statements* workflow runs it weekly, the day after the data refresh, within a time budget; what doesn't fit waits for the next run. The job that reads the PDFs cannot write to the repository; a second job commits its output. A summary whose PDFs changed is deleted until it is read again, and a run that finds fewer than half as many consultations as there are summaries stops without deleting any.

```bash
python3 tools/build_statements.py --budget-minutes 60          # missing or changed summaries
python3 tools/build_statements.py --only proj/2025/57/cons_1   # one consultation
```

Apart from that script, only the Python standard library is needed (pytest for the tests). A workflow regenerates the data every week, after Lobbywatch publishes its export, and commits it when something changed.

## Caveats

- Interests are the **current** ones: Lobbywatch publishes only current declarations under an open licence, so for a member at the time of a debate the site shows what they declare today, and nothing for members who have left parliament.
- A declared interest is a disclosed fact, not evidence of improper influence.
- Final votes are shown only for members still in office.
- Where a business has several bills, Council of States final votes are matched to bills by their order within the same day.

## Licence

- **Code:** Apache-2.0 (see [`LICENSE`](LICENSE)).
- **Data** (`docs/data/influence.json`): derived from Lobbywatch's *current* data and licensed **[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)**. Lobbywatch's historised records are copyrighted, so the script drops every row with an end date.
- Fedlex and Parliament data are public open government data.
