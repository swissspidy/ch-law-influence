// Who oversees this law? Client for docs/data/influence.json (see tools/fetch_influence.py).
// Routes: #/ (overview), #/law/<SR>, #/person/<id>, #/org/<id>, #/committee/<number>. A bare #<SR> still works.
(async () => {
  const $ = (s) => document.querySelector(s);
  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null) continue;
      if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v; else e.setAttribute(k, v);
    }
    for (const k of kids.flat(Infinity)) if (k != null && k !== false) e.append(k);
    return e;
  };
  const view = $('#view');
  // Optional sections are written as `cond ? node : null`; leave those out rather than print "null".
  // Screen readers hear changes that come without a page change (and so without a focus move) through #status.
  const announce = (msg) => { $('#status').textContent = msg; };
  const show = (...nodes) => view.replaceChildren(...nodes.flat(Infinity).filter(x => x != null && x !== false));
  const V = 7;                        // bump with the data layout; index.html preloads the same URLs
  const getJson = (f) => fetch(`data/${f}?v=${V}`).then(r => { if (!r.ok) throw new Error(`${f}: HTTP ${r.status}`); return r.json(); });
  // Final votes and consultations come in a second file, needed only on law and member pages. It is
  // requested once the first page is drawn, so the two downloads do not share the bandwidth.
  let data, details = null, detailsError = null;
  try {
    data = await getJson('influence.json');
  } catch (e) {
    show(el('p', { text: `Could not load the data (${e.message}).` }));
    announce(`Could not load the data (${e.message}).`);
    return;
  }
  const { acts: A, persons: P, organisations: O, committees: C, businesses: B } = data;
  const finalVotes = (n) => details?.final_votes[n] || [];
  // Shown in place of the votes and consultations until the second file arrives.
  const pending = (what) => el('p', { class: 'muted', text: detailsError ? `Could not load the ${what} (${detailsError}).` : `Loading the ${what}…` });
  // later(fn): the nodes fn() returns, drawn now and again once the second file has arrived (or failed),
  // so only the parts that need it change and the rest of the page keeps its state.
  const refills = [];
  const settled = () => details || detailsError;
  const later = (fn) => {
    const box = el('div', { class: 'later' });
    const fill = () => box.replaceChildren(...[fn()].flat(Infinity).filter(x => x != null && x !== false));
    fill();
    if (!settled()) refills.push(() => box.isConnected && fill());
    return box;
  };

  // ------------------------------------------------------------ indexes
  const lw2comm = {};                 // Lobbywatch committee id -> parliament committee number
  const personComms = {};             // person id -> [committee number]
  for (const [n, c] of Object.entries(C)) {
    lw2comm[c.lw_id] = n;
    for (const pid of c.members) (personComms[pid] ||= []).push(n);
  }
  const commActs = {};                // committee number -> [{sr, direct}]
  for (const a of Object.values(A)) {
    for (const c of a.committees) (commActs[c.number] ||= []).push({ sr: a.sr, direct: !c.via, businesses: c.businesses });
  }
  const orgMandates = {}, orgBadges = {};  // org id -> [{pid, interest}] / [{pid, badge}]
  for (const [pid, p] of Object.entries(P)) {
    for (const i of p.interests) (orgMandates[i.org_id] ||= []).push({ pid, i });
    for (const b of p.badges) for (const m of b.mandates) (orgBadges[m.org_id] ||= []).push({ pid, b, m });
  }
  const voteActs = {};                // final vote id -> [{sr, attributed}]
  for (const a of Object.values(A)) {
    for (const b of a.businesses) for (const v of b.votes) (voteActs[v.id] ||= []).push({ sr: a.sr, attributed: v.attributed });
  }
  // Committee members at the time a business was pre-consulted, keyed by parliament person number.
  const F = data.former_members || {};
  const pnum2pid = {};                // parliament person number -> Lobbywatch id (sitting members)
  for (const [pid, p] of Object.entries(P)) if (p.person_number) pnum2pid[p.person_number] = pid;
  // person number -> Map(sr -> {sr, ns: Set of committees, last}): laws debated while they sat on one of its committees
  const thenActs = {};
  for (const a of Object.values(A)) for (const ab of a.businesses) {
    for (const [n, pc] of Object.entries(B[ab.number].preconsultations || {})) for (const m of pc.members) {
      const byLaw = (thenActs[m] ||= new Map());
      if (!byLaw.has(a.sr)) byLaw.set(a.sr, { sr: a.sr, ns: new Set(), last: pc.last });
      const x = byLaw.get(a.sr);
      x.ns.add(n);
      if (pc.last > x.last) x.last = pc.last;
    }
  }
  // Who sat on committee n while it pre-consulted any of these businesses, and over which dates.
  const debate = (numbers, n) => {
    let first = null, last = null;
    const members = new Set(), chairs = new Set(), years = new Set(), uncovered = new Set();
    for (const num of numbers) {
      const pc = B[num]?.preconsultations?.[n];
      if (!pc) continue;
      // Debates older than parliament's membership records have no members; report their years apart.
      for (let y = +pc.first.slice(0, 4); y <= +pc.last.slice(0, 4); y++) (pc.members.length ? years : uncovered).add(y);
      if (!first || pc.first < first) first = pc.first;
      if (!last || pc.last > last) last = pc.last;
      pc.members.forEach(m => members.add(m));
      pc.chairs.forEach(m => chairs.add(m));
    }
    const sorted = (xs) => [...xs].sort((x, y) => x - y);
    return { first, last, members: [...members], chairs, years: sorted(years), uncovered: sorted(uncovered) };
  };
  // ---- network: members are linked when they hold a mandate at the same organisation.
  // Parties and parliamentary groups are left out: they link their members by definition.
  const linksMembers = (oid) => O[oid].name && !['Parlamentarische Gruppe', 'Parlamentarische Freundschaftsgruppe'].includes(O[oid].legal_form)
    && O[oid].lobby_group !== 'Parteien';
  const shared = {};                  // pid -> Map(other pid -> [org ids])
  const orgMembers = {};              // org id -> Set(pid), linking organisations only
  for (const [pid, p] of Object.entries(P)) for (const i of p.interests) {
    if (linksMembers(i.org_id)) (orgMembers[i.org_id] ||= new Set()).add(pid);
  }
  for (const [oid, ms] of Object.entries(orgMembers)) {
    const list = [...ms];
    for (const a of list) for (const b of list) if (a !== b) {
      const m = (shared[a] ||= new Map());
      if (!m.has(b)) m.set(b, []);
      m.get(b).push(oid);
    }
  }
  // Eigenvector centrality: high when a member shares organisations with other well-connected members.
  // Each organisation with k members adds 1/(k-1) to each pair, so a large association counts less per tie.
  const network = (() => {
    const ids = Object.keys(P), w = (oid) => 1 / (orgMembers[oid].size - 1);
    let x = Object.fromEntries(ids.map(id => [id, 1]));
    for (let it = 0; it < 100; it++) {
      const y = {};
      let norm = 0;
      for (const a of ids) {
        let v = 0;
        for (const [b, oids] of shared[a] || []) v += x[b] * oids.reduce((s, o) => s + w(o), 0);
        y[a] = v; norm = Math.max(norm, v);
      }
      x = Object.fromEntries(ids.map(id => [id, norm ? y[id] / norm : 0]));
    }
    const order = ids.filter(id => x[id] > 0).sort((a, b) => x[b] - x[a]);
    const rank = Object.fromEntries(order.map((id, k) => [id, k + 1]));
    // A member's score is proportional to the sum over their organisations of w(o) × the scores of the other members there,
    // so each organisation's share of that sum says where the score comes from.
    const drivers = (id) => {
      const parts = (P[id].interests || []).map(i => i.org_id).filter((o, k, a) => orgMembers[o]?.size > 1 && a.indexOf(o) === k)
        .map(o => ({ oid: o, v: w(o) * [...orgMembers[o]].reduce((s, b) => s + (b === id ? 0 : x[b]), 0) }));
      const total = parts.reduce((s, d) => s + d.v, 0);
      return parts.filter(d => d.v > 0).map(d => ({ oid: d.oid, share: d.v / total })).sort((a, b) => b.share - a.share);
    };
    const tie = (a, b) => x[b] * (shared[a]?.get(b) || []).reduce((s, o) => s + w(o), 0);  // b's contribution to a's score
    return { score: (id) => Math.round(100 * x[id]), rank: (id) => rank[id], order, drivers, tie };
  })();
  const share = (f) => f >= 0.995 ? '100%' : f < 0.01 ? '<1%' : `${Math.round(100 * f)}%`;
  const contacts = (pid) => [...(shared[pid] || [])].map(([q, oids]) => ({ pid: q, oids }));
  const crossParty = (pid) => contacts(pid).filter(c => P[c.pid].party && P[pid].party && P[c.pid].party !== P[pid].party).length;  // unknown party is not "other"
  const dependents = {};              // law SR -> acts whose preamble leads to it
  for (const a of Object.values(A)) for (const s of a.based_on || []) (dependents[s] ||= []).push(a.sr);

  const own = (o, k) => (Object.hasOwn(o, k) ? o[k] : undefined);  // ignore inherited keys like "toString"
  const isPaid = (i) => i.compensation === 'paid' || i.compensation === 'amount';
  const overseenBy = (i, n) => O[i.org_id].sector_committees.includes(C[n].lw_id);
  const inSector = (p, n) => p.interests.filter(i => overseenBy(i, n));
  // Lobbywatch names parliamentary groups after their topic ("Sport", "Pflege"), which reads like a sector.
  const ORG_KINDS = {
    'Parlamentarische Gruppe': 'Parliamentary group',
    'Parlamentarische Freundschaftsgruppe': 'Parliamentary friendship group',
    'Ausserparlamentarische Kommission': 'Extra-parliamentary commission',
  };
  const LEGAL_FORMS = {
    Verein: 'association (Verein)', Stiftung: 'foundation (Stiftung)', Genossenschaft: 'cooperative (Genossenschaft)',
    Staatlich: 'state body', 'Oeffentlich-rechtlich': 'public-law body', 'Informelle Gruppe': 'informal group',
    Einzelunternehmen: 'sole proprietorship', 'Einfache Gesellschaft': 'simple partnership', KG: 'limited partnership (KG)',
    AG: 'company limited by shares (AG)', GmbH: 'limited liability company (GmbH)',
    'Ausserparlamentarische Kommission': 'extra-parliamentary commission of the Federal Council',
  };
  const orgKind = (id) => ORG_KINDS[O[id]?.legal_form] || null;
  const orgName = (id) => {
    const name = O[id]?.name || '(organisation not yet published by Lobbywatch)';
    const kind = orgKind(id);
    // Prefix bare topic names ("Sport"), not names that already say what they are ("Parlamentarische Gruppe Ostschweiz").
    return kind && kind !== ORG_KINDS['Ausserparlamentarische Kommission'] && !/parl\w*ment|gruppe|groupe|freundschaft|amiti/i.test(name)
      ? `${kind} “${name}”` : name;
  };
  const actLabel = (sr) => { const a = A[sr]; return a ? `${a.abbr ? a.abbr + ' · ' : ''}SR ${sr}` : `SR ${sr}`; };
  const fedlexUrl = (a) => a.fedlex_url;
  // Acts published with a later date of entry into force carry it; the data is refreshed weekly, so compare with today here.
  // Today is read on every call, so a page left open past midnight shows the new state on its next render.
  const todayISO = () => new Date().toLocaleDateString('sv-SE');  // YYYY-MM-DD, local time
  const isUpcoming = (a) => !!a.in_force_from && a.in_force_from > todayISO();
  const longDate = (iso) => new Date(iso + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
  const plural = (n, one, many = one + 's') => `${n.toLocaleString('de-CH')} ${n === 1 ? one : many}`;

  // ------------------------------------------------------------ links & bits
  const lawLink = (sr, text) => el('a', { href: `#/law/${sr}`, text: text || actLabel(sr) });
  const personLink = (pid) => el('a', { href: `#/person/${pid}`, text: P[pid] ? P[pid].name : pid });
  // Link only web addresses from the export, never another scheme (javascript:, data:, …).
  const webUrl = (u) => { try { const x = new URL(u); return /^https?:$/.test(x.protocol) ? x.href : null; } catch { return null; } };
  const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch { return u; } };
  const bioUrl = (pnum) => `https://www.parlament.ch/de/biografie?CouncillorId=${pnum}`;
  // A member then: their page here if still in parliament, else parliament's biography.
  const mpLink = (pnum) => pnum2pid[pnum] ? personLink(pnum2pid[pnum])
    : el('a', { href: bioUrl(pnum), text: F[pnum]?.name || `Member ${pnum}`, title: 'No longer in parliament: biography on parlament.ch' });
  const mpWho = (pnum) => pnum2pid[pnum] ? who(P[pnum2pid[pnum]]) : F[pnum] ? who(F[pnum]) : '';
  // [1991, 2003, 2010, 2011, 2023] -> "1991, 2003, 2010–2011, 2023"
  const yearList = (ys) => {
    const out = [];
    for (const y of ys) {
      const last = out[out.length - 1];
      if (last && y === last[1] + 1) last[1] = y; else out.push([y, y]);
    }
    return out.map(([a, b]) => a === b ? String(a) : `${a}–${b}`).join(', ');
  };
  const orgLink = (id) => el('a', { href: `#/org/${id}`, text: orgName(id) });
  const commLink = (n, long) => el('a', { href: `#/committee/${n}`, text: long ? `${C[n].abbr} — ${C[n].name}` : C[n].abbr, title: C[n].name });
  const bizLink = (number) => {
    const b = B[number];
    return b && b.url ? el('a', { href: b.url, text: number }) : el('span', { text: number, title: 'No Curia Vista record' });
  };
  const pill = (text, cls, title) => el('span', { class: 'pill' + (cls ? ' ' + cls : ''), text, title });
  const who = (p) => [p.party, p.canton, p.council].filter(Boolean).join(' · ');
  const comp = (i) => i.compensation === 'amount' ? `CHF ${i.compensation_chf.toLocaleString('de-CH')} (${i.compensation_year})`
    : i.compensation ? `${i.compensation} (${i.compensation_year})` : 'not declared';
  const role = (x) => [x.art, x.function].filter(Boolean).join(' / ');
  const COUNCIL = { NR: 'National Council', SR: 'Council of States' };
  const DECISION = { yes: 'Yes', no: 'No', abstain: 'Abstained', absent: 'Did not vote', excused: 'Excused', resigned: 'Resigned', president: 'Presiding (no vote)' };
  const tally = (c) => `${c.yes || 0} yes · ${c.no || 0} no · ${c.abstain || 0} abstain`;
  const voteCell = (d) => el('td', { class: d === 'yes' ? 'v-yes' : d === 'no' ? 'v-no' : '', text: DECISION[d] || d });
  // A number with a small bar beside it. The bar has a fixed-length track, filled in proportion to `fraction` (0–1).
  const barCell = (fraction, label) => el('td', { class: 'num' }, el('span', { class: 'meter' },
    el('span', { class: 'bar', style: `--w:${Math.round(100 * Math.min(1, Math.max(0, fraction)))}%`, 'aria-hidden': 'true' }), el('span', { text: label })));
  const table = (heads, rows) => el('div', { class: 'table-wrap' }, el('table', {},
    el('thead', {}, el('tr', {}, ...heads.map(h => el('th', { scope: 'col', text: h })))),
    el('tbody', {}, ...rows)));
  const tr = (...cells) => el('tr', {}, ...cells.map(c => c instanceof Node && c.tagName === 'TD' ? c : el('td', {}, c)));
  const stat = (n, label, sub) => el('div', { class: 'stat' }, el('strong', { text: typeof n === 'number' ? n.toLocaleString('de-CH') : n }), el('span', { text: label }), sub ? el('small', { text: sub }) : null);
  // Shows the first `n` items, with a button for the rest.
  // A list keeps the rest in the page as hidden="until-found", so the browser's find-in-page still finds them
  // (and opens the list). Table rows can't be hidden that way, so tables, and browsers without it, add
  // the rest only when the button is pressed.
  const findable = 'onbeforematch' in HTMLElement.prototype;
  const list = (xs) => el('ul', { class: 'plain' }, ...xs);
  const more = (items, n, render, wrap = list) => {
    const box = el('div');
    if (findable && wrap === list && items.length > n) {
      const lis = items.map(render);
      for (const li of lis.slice(n)) li.setAttribute('hidden', 'until-found');
      const b = el('button', { type: 'button', class: 'more', text: `Show all ${items.length}` });
      const showAll = () => { for (const li of lis) li.removeAttribute('hidden'); b.remove(); };
      b.addEventListener('click', showAll);
      box.addEventListener('beforematch', showAll);
      box.append(list(lis), b);
      return box;
    }
    const draw = (all) => {
      box.replaceChildren(wrap((all ? items : items.slice(0, n)).map(render)));
      if (!all && items.length > n) {
        const b = el('button', { type: 'button', class: 'more', text: `Show all ${items.length}` });
        b.addEventListener('click', () => draw(true));
        box.append(b);
      }
    };
    draw(false);
    return box;
  };

  // ------------------------------------------------------------ consultation statements
  // Summaries of who sent a statement and, for the online form, how they answered (docs/data/statements,
  // see tools/build_statements.py). The index is asked for once a law page lists consultations, and a
  // summary only when its consultation is opened.
  let statementsIndex = null;
  const getStatementsIndex = () => statementsIndex ||= getJson('statements/index.json')
    .then(d => d.consultations).catch(() => ({}));  // without the index, the consultations show as before
  const stanceClass = (s) => /^(eher )?(zustimmung|ja\b)/i.test(s) ? 'v-yes' : /^(eher )?(ablehnung|nein\b)/i.test(s) ? 'v-no' : null;
  const stanceList = (counts) => Object.entries(counts).flatMap(([s, n], i) =>
    [i ? ' · ' : '', el('span', { class: stanceClass(s), text: s }), ` ${n.toLocaleString('de-CH')}`]);
  const statementsView = (st) => {
    const out = [];
    const acts = Object.entries(st.acts);
    for (const [n, a] of acts) {
      const total = Object.values(a.overall).reduce((x, y) => x + y, 0);
      const name = a.title || (acts.length > 1 ? `Act ${n}` : 'The draft');
      out.push(el('h4', { text: name }));
      if (total) out.push(table(['Overall stance', 'Senders'],
        Object.entries(a.overall).map(([s, k]) => tr(el('span', { class: stanceClass(s), text: s }), barCell(k / total, k.toLocaleString('de-CH'))))));
      if (a.articles.length) out.push(more(a.articles, 8, (art) => tr(art.title, el('span', {}, stanceList(art.stances))),
        (rows) => table(['Article or question', 'Answers'], rows)));
    }
    const groups = new Map();
    for (const s of st.senders) {
      const k = s.category || 'Not grouped in the PDF';
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(s);
    }
    const stanceOf = (s) => {
      const o = Object.entries(s.overall || {});
      return o.flatMap(([n, v], i) => [i ? '; ' : ' — ', acts.length > 1 ? `act ${n}: ` : '', el('span', { class: stanceClass(v), text: v })]);
    };
    const pdfs = st.sources.flatMap((u, i) => [i ? ', ' : '', el('a', { href: u, text: st.sources.length > 1 ? `PDF ${i + 1}` : 'the statements PDF' })]);
    if (!st.senders_checked) {
      out.push(el('p', { class: 'muted' }, 'The bookmarks of this bundle do not reliably name its senders, so letters are not listed here; see ', ...pdfs, '.'));
      if (!st.senders.length) {
        out.push(el('p', { class: 'muted', text: `Read from the statements PDF (${plural(st.pages, 'page')}).` }));
        return out;
      }
    }
    out.push(el('h4', { text: st.senders_checked ? 'Who sent a statement' : 'Who answered through the online form' }),
      ...[...groups].map(([cat, xs]) => {
        const named = xs.filter(s => s.name), unnamed = xs.length - named.length;
        return el('details', { class: 'group' }, el('summary', { text: `${cat} (${xs.length})` }),
          el('div', {}, more(named, 25, (s) => el('li', {}, s.name, stanceOf(s))),
            unnamed ? el('p', { class: 'muted', text: `${plural(unnamed, 'document')} without a sender's name.` }) : null));
      }),
      el('p', { class: 'muted' }, `Read from `, ...pdfs, ` (${plural(st.pages, 'page')}): senders as its bookmarks or the online form name them. Letters are not read for a stance; statements sent as scans are counted, not read.`));
    return out;
  };
  const statementsBox = (cid) => {
    const box = el('div');
    getStatementsIndex().then((ix) => {
      const e = ix[cid];
      if (!e) return;
      const body = el('div', {}, el('p', { class: 'muted', text: 'Loading the statements…' }));
      const d = el('details', { class: 'statements' },
        el('summary', { text: e.senders == null
          ? `Statements: ${e.form ? `${e.form.toLocaleString('de-CH')} through the online form; letters not listed` : 'online-form answers'}`
          : `Statements: ${plural(e.senders, 'sender')}${e.form ? `, ${e.form.toLocaleString('de-CH')} through the online form` : ''}` }), body);
      let asked = false;
      d.addEventListener('toggle', () => {
        if (!d.open || asked) return;
        asked = true;
        getJson(`statements/${cid.replaceAll('/', '_')}.json`)
          .then((st) => body.replaceChildren(...statementsView(st)))
          .catch((err) => { asked = false; body.replaceChildren(el('p', { class: 'muted', text: `Could not load the statements (${err.message}).` })); });
      });
      box.replaceChildren(d);
    });
    return box;
  };

  // Members of the committees, how many hold a paid mandate in a sector the committee oversees.
  const commStats = (n) => {
    const c = C[n];
    const members = c.members.filter(pid => P[pid]);
    const withPaid = members.filter(pid => inSector(P[pid], n).some(isPaid));
    return { members, withPaid, share: members.length ? withPaid.length / members.length : 0 };
  };
  const pct = (x) => `${Math.round(x * 100)}%`;

  // ------------------------------------------------------------ search
  const index = [
    // An act that replaces another under the same SR number, or is about to be replaced, is found by the other name too.
    ...Object.values(A).map(a => ({ kind: 'Law', key: [a.sr, a.abbr || '', a.replaces?.abbr || '', a.replaced_by?.abbr || ''], text: [a.title, a.replaces?.title, a.replaced_by?.title].filter(Boolean).join(' '), label: `SR ${a.sr} — ${a.abbr ? a.abbr + ': ' : ''}${a.title}`, href: `#/law/${a.sr}`, weight: a.based_on ? 0.2 : 0 })),
    ...Object.entries(P).map(([pid, p]) => ({ kind: 'Member', key: [p.name], text: p.name, label: `${p.name} (${who(p)})`, href: `#/person/${pid}`, weight: 0 })),
    ...Object.entries(C).map(([n, c]) => ({ kind: 'Committee', key: [c.abbr], text: c.name, label: `${c.abbr} — ${c.name}`, href: `#/committee/${n}`, weight: 0 })),
    ...Object.entries(O).map(([id, o]) => ({ kind: orgKind(id) ? 'Group' : 'Organisation', key: [o.name || ''], text: [orgName(id), o.lobby_group].filter(Boolean).join(' '), label: `${orgName(id)}${o.sector ? ' (' + o.sector + ')' : ''}`, href: `#/org/${id}`, weight: 0.1 + 0.9 / (1 + (orgMandates[id] || []).length + (orgBadges[id] || []).length) })),
  ];
  for (const it of index) { it.keyL = it.key.map(k => k.toLowerCase()); it.textL = it.text.toLowerCase(); }
  const q = $('#q'), sug = $('#suggest');
  const search = (s) => {
    s = s.trim().toLowerCase();
    if (s.length < 2) return [];
    const words = s.split(/\s+/);
    const rank = (it) => {
      if (it.keyL.includes(s)) return 0;
      if (it.keyL.some(k => k.startsWith(s))) return 1;
      if (words.every(w => it.textL.includes(w) || it.keyL.some(k => k.includes(w)))) return 2 + it.weight;  // weight in [0, 1)
      return -1;
    };
    return index.map(it => [rank(it), it]).filter(([r]) => r >= 0).sort((x, y) => x[0] - y[0]).slice(0, 40).map(([, it]) => it);
  };
  q.addEventListener('input', () => {
    sug.replaceChildren(...search(q.value).map(it => el('li', {},
      el('a', { href: it.href }, pill(it.kind, 'kind'), ' ', it.label))));
  });
  q.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { const first = sug.querySelector('a'); if (first) location.hash = first.getAttribute('href'); }
    if (e.key === 'Escape') sug.replaceChildren();
  });

  // ------------------------------------------------------------ overview
  function home() {
    document.title = 'Who oversees this law?';
    const comms = Object.keys(C).map(n => ({ n, ...commStats(n), laws: (commActs[n] || []).length }))
      .sort((x, y) => y.share - x.share);
    const ranked = Object.keys(O).map(id => ({
      id, mps: new Set((orgMandates[id] || []).map(x => x.pid)),
      badges: new Set((orgBadges[id] || []).map(x => x.pid)),
    })).map(o => ({ ...o, reach: new Set([...o.mps, ...o.badges]).size }))
      .sort((x, y) => y.reach - x.reach || y.mps.size - x.mps.size);
    // Parliamentary groups are clubs of members of parliament, so they would crowd out every organisation.
    // Parties are left out too: every member of a party holds a mandate there.
    const orgs = ranked.filter(o => !orgKind(o.id) && O[o.id].name && O[o.id].lobby_group !== 'Parteien').slice(0, 15);
    const parties = (pids) => [...new Set([...pids].map(pid => P[pid].party).filter(Boolean))].sort();
    const hubs = network.order.slice(0, 15);
    const groups = ranked.filter(o => orgKind(o.id) === 'Parliamentary group').slice(0, 10);
    const sectors = {};
    for (const p of Object.values(P)) for (const i of p.interests) {
      const s = O[i.org_id].sector || 'Unclassified';
      sectors[s] ||= { all: 0, paid: 0 };
      sectors[s].all++;
      if (isPaid(i)) sectors[s].paid++;
    }
    const sectorRows = Object.entries(sectors).sort((x, y) => y[1].paid - x[1].paid);
    const maxPaid = sectorRows[0][1].paid;
    // Upcoming acts, and those the site shows only as the successor named on the page of the act in force.
    const soon = Object.values(A).flatMap(a => isUpcoming(a) ? [{ sr: a.sr, act: a, replaces: a.replaces }]
      : a.replaced_by && isUpcoming(a.replaced_by) ? [{ sr: a.sr, act: a.replaced_by, replaces: a }] : [])
      .sort((x, y) => x.act.in_force_from.localeCompare(y.act.in_force_from) || x.sr.localeCompare(y.sr, 'de', { numeric: true }));
    // Only mandates with a declared amount in francs; "paid" without an amount cannot be summed.
    const pay = {}, payOrg = {};
    let withAmount = 0, paidNoAmount = 0;
    for (const [pid, p] of Object.entries(P)) for (const i of p.interests) {
      if (i.compensation === 'paid') paidNoAmount++;
      if (i.compensation !== 'amount') continue;
      withAmount++;
      const m = (pay[pid] ||= { chf: 0, n: 0, top: null });
      m.chf += i.compensation_chf; m.n++;
      if (!m.top || i.compensation_chf > m.top.compensation_chf) m.top = i;
      const o = (payOrg[i.org_id] ||= { chf: 0, pids: new Set() });
      o.chf += i.compensation_chf; o.pids.add(pid);
    }
    const topPaid = Object.entries(pay).sort((x, y) => y[1].chf - x[1].chf).slice(0, 15);
    const topPayers = Object.entries(payOrg).sort((x, y) => y[1].chf - x[1].chf).slice(0, 15);
    const chf = (n) => `CHF ${n.toLocaleString('de-CH')}`;
    const lwLink = (kind, id) => el('a', { href: `https://daten.lobbywatch.ch/de/${kind}/${id}`, rel: 'noopener', text: 'Lobbywatch' });
    const amended = Object.values(A).filter(a => !a.based_on).sort((x, y) => y.businesses.length - x.businesses.length).slice(0, 10);

    show(
      el('section', { class: 'how' },
        el('h2', { text: 'How to use this' }),
        el('ol', {},
          el('li', {}, 'Search for a law (e.g. ', lawLink('832.10', 'KVG'), ', ', lawLink('220', 'OR'), '), a member of parliament, a committee or an organisation.'),
          el('li', {}, 'A law page shows the parliamentary committees that prepared it, who sat on them at the time, and their members today. ',
            el('mark', { text: 'Highlighted' }), ' mandates are in a sector that committee oversees.'),
          el('li', {}, 'Click a member to see all their mandates, badge guests and final votes; click an organisation to see which members it is tied to and which laws their committees handle.'))),
      el('div', { class: 'stats' },
        stat(data.stats.acts, 'laws and ordinances', `${data.stats.acts_via_basis.toLocaleString('de-CH')} through the laws they rest on`),
        stat(data.stats.persons, 'members of parliament'),
        stat(Object.keys(C).length, 'committees'),
        stat(data.stats.organisations, 'organisations', 'with a mandate or badge link')),
      soon.length ? [
        el('h2', { text: 'Entering into force soon' }),
        el('p', { class: 'muted', text: 'Acts already published in Fedlex with a later date of entry into force. Where one replaces an act under the same SR number, its page says so.' }),
        more(soon, 10, ({ sr, act: a, replaces: r }) => el('li', {}, lawLink(sr, `${a.abbr ? a.abbr + ' · ' : ''}SR ${sr}`), ` ${a.title} `, pill(`from ${longDate(a.in_force_from)}`),
          r ? el('span', { class: 'muted', text: r.abbr && r.abbr === a.abbr ? ' replaces the current version' : ` replaces ${r.abbr || r.title}` }) : null)),
      ] : null,
      el('h2', { text: 'Committees: how many members hold a paid mandate in the sectors they oversee' }),
      el('p', { class: 'muted', text: 'Share of each committee\'s members with at least one paid mandate at an organisation that Lobbywatch files under a sector the committee oversees. That is a sector overlap, not a finding that a particular law affects the organisation. Economic committees score high partly because their sector (Wirtschaft) is broad.' }),
      table(['Committee', 'Members', 'Paid in-sector', 'Share', 'Laws handled'], comms.map(c => tr(
        commLink(c.n, true), String(c.members.length), String(c.withPaid.length),
        barCell(c.share, pct(c.share)),
        String(c.laws)))),
      el('h2', { text: 'Organisations with the most members of parliament' }),
      el('p', { class: 'muted', text: 'Members of parliament with a mandate there, or who gave an access badge to someone with a mandate there.' }),
      table(['Organisation', 'Sector', 'Members with a mandate', 'Their parties', 'Via a badge guest'], orgs.map(o => tr(
        orgLink(o.id), O[o.id].sector || '', String(o.mps.size), el('td', {}, ...parties(o.mps).map(x => pill(x))), String(o.badges.size)))),
      el('p', { class: 'muted', text: 'Parties are left out; parliamentary groups are listed separately below.' }),
      el('h2', { text: 'Best-connected members' }),
      el('p', { class: 'muted', text: 'Two members are connected when they hold a mandate at the same organisation (parties and parliamentary groups aside). The network score is high for members whose contacts are well connected themselves; ties through a large association count less than ties through a small board. 100 = most central.' }),
      table(['Member', 'Party · canton · council', 'Network score', 'Shares an organisation with', 'Of whom other parties', 'Mostly through'], hubs.map(pid => {
        const top = network.drivers(pid)[0];
        return tr(personLink(pid), who(P[pid]), barCell(network.score(pid) / 100, String(network.score(pid))),
          plural(contacts(pid).length, 'member'), P[pid].party ? String(crossParty(pid)) : '–',
          top ? el('td', {}, orgLink(top.oid), ` (${share(top.share)})`) : '');
      })),
      el('h2', { text: 'Highest declared compensation' }),
      el('p', { class: 'muted', text: `Sum of the amounts members declare for their mandates. Only ${withAmount.toLocaleString('de-CH')} mandates give an amount; another ${paidNoAmount.toLocaleString('de-CH')} are declared as paid without one and are not counted, so members who disclose less rank lower. Salaries from a member's own company count as mandates too. A declared income is a disclosed fact, not evidence of influence.` }),
      topPaid.length ? table(['Member', 'Party · canton · council', 'Declared', 'Mandates with an amount', 'Largest from', 'Source'], topPaid.map(([pid, m]) => tr(
        personLink(pid), who(P[pid]), barCell(m.chf / topPaid[0][1].chf, chf(m.chf)), String(m.n),
        el('td', {}, orgLink(m.top.org_id), ` (${chf(m.top.compensation_chf)})`),
        P[pid].lobbywatch_id ? lwLink('parlamentarier', P[pid].lobbywatch_id) : ''))) : null,
      el('h3', { text: 'Organisations paying the most' }),
      el('p', { class: 'muted', text: 'Sum of the amounts members of parliament declare for their mandates at each organisation.' }),
      topPayers.length ? table(['Organisation', 'Sector', 'Declared', 'Paid to', 'Source'], topPayers.map(([id, o]) => tr(
        orgLink(id), O[id].sector || '', barCell(o.chf / topPayers[0][1].chf, chf(o.chf)),
        el('td', {}, ...[...o.pids].flatMap((pid, k) => [k ? ', ' : '', personLink(pid)])),
        lwLink('organisation', id)))) : null,
      el('h2', { text: 'Largest parliamentary groups' }),
      el('p', { class: 'muted', text: 'Cross-party clubs of members of parliament on one topic. Membership is usually unpaid, but an interest group often runs the secretariat; the linked site is the one Lobbywatch records for the group.' }),
      table(['Group', 'Sector', 'Members', 'Linked site'], groups.map(o => tr(
        orgLink(o.id), O[o.id].sector || '', String(o.mps.size),
        webUrl(O[o.id].homepage) ? el('a', { href: webUrl(O[o.id].homepage), rel: 'noopener', text: hostOf(O[o.id].homepage) }) : ''))),
      el('h2', { text: 'Sectors by number of paid mandates' }),
      table(['Sector', 'Paid mandates', 'All mandates'], sectorRows.map(([s, v]) => tr(
        s, barCell(v.paid / maxPaid, String(v.paid)), String(v.all)))),
      el('h2', { text: 'Laws with the most parliamentary businesses' }),
      el('p', { class: 'muted', text: 'Businesses that enacted or amended each law, as linked in Fedlex.' }),
      el('ul', { class: 'plain' }, ...amended.map(a => el('li', {}, lawLink(a.sr), ` ${a.title} `, pill(plural(a.businesses.length, 'business', 'businesses'))))),
    );
  }

  // ------------------------------------------------------------ law
  function law(sr) {
    const a = own(A, sr);
    if (!a) return notFound(`No act with SR number ${sr} in the data.`);
    document.title = `${actLabel(sr)} — Who oversees this law?`;
    const comms = a.committees.filter(c => C[c.number]);
    const members = new Set(comms.flatMap(c => C[c.number].members).filter(pid => P[pid]));
    const paidIn = [...members].filter(pid => comms.some(c => C[c.number].members.includes(pid) && inSector(P[pid], c.number).some(isPaid)));
    const sectorCount = {};
    for (const c of comms) for (const pid of C[c.number].members) if (P[pid]) {
      for (const i of inSector(P[pid], c.number)) { const s = O[i.org_id].lobby_group || O[i.org_id].sector; sectorCount[s] = (sectorCount[s] || 0) + 1; }
    }
    const topGroups = Object.entries(sectorCount).sort((x, y) => y[1] - x[1]).slice(0, 5);
    const debates = comms.map(c => ({ n: c.number, ...debate((c.via ? A[c.via] : a).businesses.map(b => b.number), c.number) }));
    const thenAll = new Set(debates.flatMap(d => d.members));
    const stillAll = [...thenAll].filter(m => pnum2pid[m]);
    const finals = () => a.businesses.flatMap(b => b.votes.map(v => ({ ...finalVotes(b.number).find(f => f.id === v.id), attributed: v.attributed, number: b.number })));

    const out = [
      el('h2', { class: 'title', text: actLabel(sr) }),
      el('p', {}, el('a', { href: fedlexUrl(a), text: a.title }), el('span', { class: 'muted', text: ' (Fedlex)' })),
      a.in_force_from ? el('p', { class: 'note' },
        isUpcoming(a) ? ['Not yet in force: it ', el('strong', { text: `enters into force on ${longDate(a.in_force_from)}` }), '.']
          : `In force since ${longDate(a.in_force_from)}.`,
        a.replaces ? [` It ${isUpcoming(a) ? 'replaces' : 'replaced'} `,
          el('a', { href: a.replaces.fedlex_url, text: a.replaces.title || a.replaces.abbr || 'the act' }),
          isUpcoming(a) ? ', which applies until then under the same SR number.' : ' under the same SR number.'] : null) : null,
      // The act in force, kept because nothing links the act that replaces it yet.
      a.replaced_by ? el('p', { class: 'note' },
        isUpcoming(a.replaced_by) ? 'It will be replaced on ' : 'It was replaced on ', el('strong', { text: longDate(a.replaced_by.in_force_from) }), ' by ',
        el('a', { href: a.replaced_by.fedlex_url, text: a.replaced_by.title || a.replaced_by.abbr || 'a new act' }),
        ' under the same SR number. Nothing links that act to parliament yet, so this page shows the act it replaces.') : null,
      el('div', { class: 'stats' },
        stat(comms.length, comms.length === 1 ? 'committee' : 'committees', a.based_on ? 'handled the laws it rests on' : 'pre-consulted it'),
        thenAll.size ? stat(thenAll.size, 'members when debated', `${stillAll.length} still in parliament`) : null,
        stat(members.size, 'members on them today'),
        stat(paidIn.length, 'with a paid mandate', 'in a sector their committee oversees'),
        stat(a.businesses.length || '—', a.based_on ? 'no business linked directly' : 'parliamentary businesses'),
        (a.consultations || []).length ? stat(a.consultations.length, 'public consultations', 'on changes to it') : null),
      topGroups.length ? el('p', {}, 'Interest groups most often behind these in-sector mandates: ', ...topGroups.flatMap(([g, n], i) => [i ? ', ' : '', el('strong', { text: g }), ` (${n})`])) : null,
    ];
    if (a.based_on) {
      // No business is linked to this act (mostly ordinances); its committees come from the law(s) its preamble cites.
      const list = (xs) => xs.flatMap((s, i) => [i ? (i === xs.length - 1 ? ' and ' : ', ') : '', A[s] ? lawLink(s) : `SR ${s}`]);
      const p = el('p', { class: 'note' }, 'No parliamentary business is linked to this act directly. ',
        // When some cited acts are ordinances themselves, name what the preamble cites, then the laws reached.
        a.cites ? ['Its preamble cites ', list(a.cites), '. Following those back, it rests on '] : 'Its preamble names it as based on ',
        list(a.based_on));
      p.append(`. The committees below are the ones that handled ${a.based_on.length > 1 ? 'those laws' : 'that law'}.`);
      out.push(p);
    }
    const deps = (dependents[sr] || []).sort((x, y) => x.localeCompare(y, 'de', { numeric: true }));
    if (deps.length) {
      out.push(el('details', {}, el('summary', {}, el('strong', { text: `${plural(deps.length, 'act')} based on this one` }),
        el('span', { class: 'muted', text: ' (acts whose preamble leads here; they share the committees below)' })),
        el('div', {}, more(deps, 30, (d) => el('li', {}, lawLink(d), ` ${A[d].title}`)))));
    }
    if (a.businesses.length) {
      out.push(el('h2', { text: 'Parliamentary businesses' }),
        a.businesses.some(ab => ab.votes.length) ? later(() => details ? null : pending('final votes')) : null,
        more(a.businesses, 8, (ab) => {
          const b = B[ab.number];
          return el('li', {}, bizLink(ab.number), ` ${b.title || '(no title)'} `, ...b.committees.map(c => pill(c)), later(() => {
            const fv = ab.votes.map(v => finalVotes(ab.number).find(f => f.id === v.id)).filter(Boolean);
            return fv.length ? el('ul', { class: 'plain muted' }, ...fv.map((v, k) => el('li', { text:
              `Final vote ${COUNCIL[v.council]} ${(v.date || '').slice(0, 10)}: ${tally(v.counts)} — ${v.bill || 'bill title not published'}` +
              (ab.votes[k].attributed ? '' : ' (one of several bills in this business; may not concern this act)') }))) : null;
          }));
        }));
    }
    if ((a.consultations || []).length) out.push(el('h2', { text: 'Public consultations' }), later(() => {
      if (!details) return pending('consultations');
      const cons = a.consultations.map(id => ({ id, ...details.consultations[id] }))
        // Newest first; announced ones that have not opened go last.
        .sort((x, y) => (y.start || '').localeCompare(x.start || ''));
      const DOCS = [['addressees', 'who was invited'], ['submissions', 'submissions'], ['result', 'result report (lists who answered)']];
      return [
        el('p', { class: 'muted', text: 'Before a change goes to parliament, the government or a committee asks cantons, parties and interest groups for their views (Vernehmlassung). Who was invited and who answered is in each consultation\'s documents (PDF). For consultations since 2021, the statements are summarised here where their PDF could be read.' }),
        more(cons, 6, (c) => el('li', {},
          c.url ? el('a', { href: c.url, text: c.title || c.id }) : el('span', { text: c.title || c.id }),
          el('div', { class: 'muted' }, c.start ? `${c.start} – ${c.end || '?'}` : 'announced, not opened', c.by ? ` · ${c.by}` : '',
            ...DOCS.filter(([k]) => c.docs?.[k] && webUrl(c.docs[k])).flatMap(([k, label]) => [' · ', el('a', { href: webUrl(c.docs[k]), text: label })])),
          statementsBox(c.id)))];
    }));
    for (const ac of comms) {
      const n = ac.number, c = C[n];
      const onlyMatch = el('input', { type: 'checkbox', id: `m-${n}`, checked: '' });
      const box = el('div');
      const d = debates.find(x => x.n === n);
      out.push(el('h2', {}, commLink(n, true)),
        el('p', { class: 'muted', text: `Pre-consulted ${plural(ac.businesses, 'business', 'businesses')} on ${ac.via ? actLabel(ac.via) : 'this act'}, last ${ac.last_preconsultation || 'n/a'}.` }),
        thenSection(d, n),
        el('h3', { text: `Members today (${c.members.length})` }),
        el('p', { class: 'muted', text: `${c.sector_matched_interests} of their mandates are in sectors this committee oversees.` }),
        el('label', { for: `m-${n}` }, onlyMatch, ' only show mandates in this committee\'s sectors'), box);
      const draw = () => {
        // Keep what the reader opened, and keyboard focus on the same member.
        const open = new Set([...box.querySelectorAll(':scope > details[open]')].map(d => d.dataset.pid));
        // Remember which member row, and which control in it, has keyboard focus, to put it back after redrawing.
        const active = box.contains(document.activeElement) ? document.activeElement : null;
        const focused = active?.closest('details[data-pid]')?.dataset.pid;
        const same = (e) => e.tagName === active.tagName && e.getAttribute('href') === active.getAttribute('href') && e.textContent === active.textContent;
        const fin = finals();
        const ranked = c.members.filter(pid => P[pid]).map(pid => ({ pid, p: P[pid], m: inSector(P[pid], n) }))
          .sort((x, y) => y.m.filter(isPaid).length - x.m.filter(isPaid).length || y.m.length - x.m.length);
        box.replaceChildren(...ranked.map(({ pid, p, m }) => {
          const ints = onlyMatch.checked ? m : [...m, ...p.interests.filter(i => !m.includes(i))];
          const mine = fin.filter(v => v.decisions && v.decisions[pid]);
          const sure = mine.filter(v => v.attributed);
          const nYes = sure.filter(v => v.decisions[pid] === 'yes').length, nNo = sure.filter(v => v.decisions[pid] === 'no').length;
          const paid = m.filter(isPaid).length;
          return el('details', { 'data-pid': pid, open: open.has(pid) ? '' : null },
            el('summary', {}, el('strong', { text: p.name }), ` ${who(p)} `,
              pill(`${m.length} in-sector`, m.length ? 'match' : ''), paid ? pill(`${paid} paid`, 'match') : null,
              pill(`${p.interests.length} mandates`), p.badges.length ? pill(`${p.badges.length} badges`) : null,
              sure.length ? pill(`final votes: ${nYes} yes · ${nNo} no · ${sure.length - nYes - nNo} other`) : null),
            el('div', {},
              ints.length ? table(['Organisation', 'Role', 'Sector', 'Compensation'], ints.map(i => el('tr', { class: overseenBy(i, n) ? 'match' : '' },
                el('td', {}, orgLink(i.org_id)), el('td', { text: role(i) }),
                el('td', { text: [O[i.org_id].sector, O[i.org_id].lobby_group].filter(Boolean).join(' › ') }), el('td', { text: comp(i) }))))
                : el('p', { class: 'muted', text: onlyMatch.checked ? 'No mandate in this committee\'s sectors.' : 'No mandates declared.' }),
              mine.length ? el('div', {}, el('h3', { text: 'Final votes on this act' }),
                table(['Business', 'Bill', 'Council', 'Date', 'Vote'], mine.map(v => tr(bizLink(v.number), (v.bill || '(title not published)') + (v.attributed ? '' : ' *'),
                  COUNCIL[v.council], (v.date || '').slice(0, 10), voteCell(v.decisions[pid])))),
                mine.some(v => !v.attributed) ? el('p', { class: 'muted', text: '* One of several bills in this business; it may not be the one that changed this act. Not counted in the summary.' }) : null) : null,
              el('p', {}, el('a', { href: `#/person/${pid}`, text: `All about ${p.name} →` }))));
        }));
        if (focused) {
          const row = box.querySelector(`details[data-pid="${focused}"]`);
          ([...(row?.querySelectorAll('a[href]') || [])].find(same) || row?.querySelector(':scope > summary'))?.focus({ preventScroll: true });
        }
      };
      onlyMatch.addEventListener('change', draw);
      draw();
      if (!settled()) refills.push(() => box.isConnected && draw());  // add their final votes once loaded
    }
    show(...out);
  }

  // Members of committee n while it debated: who they were, and whether they are still in parliament.
  function thenSection(d, n) {
    if (!d.members.length) {
      return el('p', { class: 'muted', text: d.uncovered.length
        ? `Parliament's membership records do not reach back to ${yearList(d.uncovered)}, when this was pre-consulted.`
        : 'No pre-consultation date on record.' });
    }
    const rows = d.members.map(m => {
      const pid = pnum2pid[m], ins = pid ? inSector(P[pid], n) : [];
      return { m, pid, ins, paid: ins.filter(isPaid).length };
    }).sort((x, y) => (!!y.pid - !!x.pid) || y.paid - x.paid || y.ins.length - x.ins.length
      || (F[x.m]?.name || P[x.pid]?.name || '').localeCompare(F[y.m]?.name || P[y.pid]?.name || '', 'de'));
    const still = rows.filter(r => r.pid);
    return el('div', {},
      el('h3', { text: `Members while it was debated (${yearList(d.years)})` }),
      el('p', {}, `${plural(rows.length, 'member')} sat on the committee while it pre-consulted ${d.years.length > 1 ? 'these businesses' : 'it'}. `,
        el('strong', { text: `${still.length} are still in parliament` }),
        still.length ? `, and ${still.filter(r => r.paid).length} of them hold a paid mandate today in a sector this committee oversees.` : '.',
        el('span', { class: 'muted', text: ' Mandates are today\'s: Lobbywatch does not publish past declarations, so it cannot show what members held at the time.' }),
        d.uncovered.length ? el('span', { class: 'muted', text: ` Earlier debates (${yearList(d.uncovered)}) predate parliament's membership records.` }) : null),
      more(rows, 12, (r) => tr(
        el('td', {}, mpLink(r.m), d.chairs.has(r.m) ? [' ', pill('chair')] : null),
        mpWho(r.m),
        r.pid ? 'In parliament' : el('td', { class: 'muted', text: 'Left parliament' }),
        r.pid ? el('td', {}, pill(`${r.ins.length} in-sector`, r.ins.length ? 'match' : ''), r.paid ? [' ', pill(`${r.paid} paid`, 'match')] : null) : el('td', { class: 'muted', text: '—' })),
        (trs) => table(['Member', 'Party · canton · council', 'Today', 'Mandates in its sectors today'], trs)));
  }

  // ------------------------------------------------------------ person
  const actList = (xs, prefix) => {
    if (!xs.length) return null;
    const links = xs.map(x => lawLink(x.sr));
    const join = (ls) => ls.flatMap((l, k) => [k ? ', ' : '', l]);
    return el('div', { class: 'muted' }, prefix, join(links.slice(0, 6)), links.length > 6
      ? el('details', { class: 'inline' }, el('summary', { text: `+${links.length - 6} more` }), join(links.slice(6))) : null);
  };
  function person(pid) {
    const p = own(P, pid);
    if (!p) return notFound('No such member of parliament in the data.');
    document.title = `${p.name} — Who oversees this law?`;
    const comms = personComms[pid] || [];
    const overseen = (i) => comms.some(n => overseenBy(i, n));
    const bySector = {};
    for (const i of p.interests) (bySector[O[i.org_id].sector || 'Unclassified'] ||= []).push(i);
    // Final votes this member cast, with the acts each concerns (once the second file is loaded).
    const castVotes = () => {
      const votes = [];
      for (const [number, b] of Object.entries(B)) for (const v of finalVotes(number)) {
        // Only votes tied to an act in the data; a business can also hold votes on unrelated bills.
        if (v.decisions[pid] && voteActs[v.id]) votes.push({ ...v, number, title: b.title, acts: voteActs[v.id] });
      }
      return votes.sort((x, y) => (y.date || '').localeCompare(x.date || ''));
    };
    // Ties that add most to the network score first: a well-connected contact on a small board.
    const ties = contacts(pid).sort((a, b) => network.tie(pid, b.pid) - network.tie(pid, a.pid));
    const drivers = network.drivers(pid);
    const prepared = [...(thenActs[p.person_number]?.values() || [])].sort((x, y) => (y.last || '').localeCompare(x.last || ''));

    show(
      el('h2', { class: 'title', text: p.name }),
      el('p', {}, `${who(p)} · `, el('a', { href: `https://daten.lobbywatch.ch/de/parlamentarier/${p.lobbywatch_id}`, text: 'Lobbywatch' }),
        p.person_number ? [' · ', el('a', { href: `https://www.parlament.ch/de/biografie?CouncillorId=${p.person_number}`, text: 'parlament.ch' })] : null),
      el('div', { class: 'stats' },
        stat(p.interests.length, 'declared mandates', `${p.interests.filter(isPaid).length} paid`),
        stat(p.interests.filter(overseen).length, 'in sectors their committees oversee'),
        stat(p.badges.length, 'access badges given'),
        stat(prepared.length, 'laws they helped prepare', 'on the committee at the time'),
        stat(network.score(pid), 'network score', network.rank(pid) ? `rank ${network.rank(pid)} of ${Object.keys(P).length}` : 'no shared organisation'),
        later(() => {
          if (!details) return null;
          const votes = castVotes(), count = (d) => votes.filter(v => v.decisions[pid] === d).length;
          return stat(votes.length, 'final votes on record', `${count('yes')} yes · ${count('no')} no`);
        })),
      el('h2', { text: 'Committees' }),
      comms.length ? el('ul', { class: 'plain' }, ...comms.map(n => el('li', {}, commLink(n, true),
        ` — ${plural((commActs[n] || []).filter(x => x.direct).length, 'law')} it pre-consulted; ${inSector(p, n).length} of these mandates are in its sectors`)))
        : el('p', { class: 'muted', text: 'Not on a committee linked to an act in force.' }),
      el('h2', { text: 'Laws they helped prepare' }),
      prepared.length ? [el('p', { class: 'muted', text: `Laws whose business their committee pre-consulted while they sat on it (parliament's membership records, from the 1990s). Highlighted: they hold a mandate today in a sector one of those committees oversees.` }),
        more(prepared, 12, (x) => el('tr', { class: [...x.ns].some(n => C[n] && inSector(p, n).length) ? 'match' : '' },
          el('td', {}, lawLink(x.sr)), el('td', { text: A[x.sr].title || '' }),
          el('td', {}, ...[...x.ns].flatMap((n, k) => [k ? ' ' : '', C[n] ? commLink(n) : n])), el('td', { text: (x.last || '').slice(0, 4) })),
          (trs) => table(['Law', 'Title', 'Committee', 'Last debated'], trs))]
        : el('p', { class: 'muted', text: 'None on record.' }),
      el('h2', { text: 'Network' }),
      ties.length ? [el('p', {}, `Shares at least one organisation with ${plural(ties.length, 'other member')}${P[pid].party ? `, ${crossParty(pid)} of them from other parties` : ''}. `,
        `Network score ${network.score(pid)} (rank ${network.rank(pid)} of ${Object.keys(P).length}).`,
        el('span', { class: 'muted', text: ' Parties and parliamentary groups are not counted.' })),
        el('h3', { text: 'Where the score comes from' }),
        el('p', { class: 'muted', text: 'Share of the score each organisation contributes: more for a small organisation and for well-connected fellow members.' }),
        more(drivers, 5, (d) => tr(orgLink(d.oid), plural(orgMembers[d.oid].size - 1, 'other member'),
          barCell(d.share, share(d.share))),
          (trs) => table(['Organisation', 'Shared with', 'Share of score'], trs)),
        el('h3', { text: 'Closest ties' }),
        more(ties, 10, (c) => tr(personLink(c.pid), who(P[c.pid]), el('td', {}, ...c.oids.flatMap((o, k) => [k ? '; ' : '', orgLink(o)]))),
          (trs) => table(['Member', 'Party · canton · council', 'Shared organisations'], trs))]
        : el('p', { class: 'muted', text: 'Shares no organisation with another member (parties and parliamentary groups aside).' }),
      el('h2', { text: 'Mandates by sector' }),
      p.interests.length ? el('div', {}, ...Object.entries(bySector).sort((x, y) => y[1].length - x[1].length).map(([s, is]) =>
        el('details', { open: is.some(overseen) ? '' : null },
          el('summary', {}, el('strong', { text: s }), ' ', pill(String(is.length)), is.some(overseen) ? pill('oversees', 'match', 'One of their committees oversees this sector') : null),
          el('div', {}, table(['Organisation', 'Role', 'Interest group', 'Compensation', 'Since'], is.map(i => el('tr', { class: overseen(i) ? 'match' : '' },
            el('td', {}, orgLink(i.org_id)), el('td', { text: role(i) }), el('td', { text: O[i.org_id].lobby_group || '' }),
            el('td', { text: comp(i) }), el('td', { text: (i.since || '').slice(0, 4) })))))))) : el('p', { class: 'muted', text: 'No mandates declared.' }),
      el('h2', { text: 'Access badges' }),
      p.badges.length ? el('ul', { class: 'plain' }, ...p.badges.map(b => el('li', {},
        el('strong', { text: b.holder }), `${b.function ? ' (' + b.function + ')' : ''}${b.occupation ? ', ' + b.occupation : ''}`,
        b.mandates.length ? el('div', { class: 'muted' }, 'Mandates: ', ...b.mandates.flatMap((m, k) => [k ? '; ' : '', orgLink(m.org_id)])) : null)))
        : el('p', { class: 'muted', text: 'None declared.' }),
      el('h2', { text: 'Final votes' }),
      later(() => {
        if (!details) return pending('final votes');
        const votes = castVotes();
        return votes.length ? more(votes, 15, (v) => tr(bizLink(v.number), el('td', {}, v.bill || v.title || '(title not published)',
          actList(v.acts.filter(x => x.attributed), ''), actList(v.acts.filter(x => !x.attributed), 'Possibly (one of several bills in this business): ')),
        COUNCIL[v.council], (v.date || '').slice(0, 10), voteCell(v.decisions[pid])),
        (rows) => table(['Business', 'Bill and the acts it concerns', 'Council', 'Date', 'Vote'], rows))
          : el('p', { class: 'muted', text: 'No final vote on a linked act while in office.' });
      }),
    );
  }

  // ------------------------------------------------------------ organisation
  function org(id) {
    const o = own(O, id);
    if (!o) return notFound('No such organisation in the data (only those tied to a sitting member are included).');
    document.title = `${orgName(id)} — Who oversees this law?`;
    const ms = orgMandates[id] || [], bs = orgBadges[id] || [];
    const comms = o.sector_committees.map(k => lw2comm[k]).filter(Boolean);
    const ties = new Set([...ms.map(x => x.pid), ...bs.map(x => x.pid)]);
    const laws = [...new Map(comms.flatMap(n => (commActs[n] || []).filter(x => x.direct)).map(x => [x.sr, x])).values()]
      .sort((x, y) => A[y.sr].businesses.length - A[x.sr].businesses.length);
    show(
      el('h2', { class: 'title', text: orgName(id) }),
      el('p', {}, [o.sector, o.lobby_group].filter(Boolean).join(' › ') || 'No sector assigned', ' · ',
        el('a', { href: `https://daten.lobbywatch.ch/de/organisation/${id}`, text: 'Lobbywatch' }),
        o.uid ? ` · UID ${o.uid}` : null),
      o.legal_form === 'Parlamentarische Gruppe' || o.legal_form === 'Parlamentarische Freundschaftsgruppe'
        ? el('p', { class: 'how' }, o.legal_form === 'Parlamentarische Gruppe'
          ? 'A parliamentary group: a cross-party club of members of parliament on one topic. It is not a company or association. Its secretariat is often run by an interest group'
          : 'A parliamentary friendship group: members of parliament who keep ties with another country. Its secretariat is often run by an embassy or an interest group',
          webUrl(o.homepage) ? [', here linked to ', el('a', { href: webUrl(o.homepage), rel: 'noopener', text: hostOf(o.homepage) }), '.'] : '.')
        : o.legal_form ? el('p', { class: 'muted', text: `Legal form: ${LEGAL_FORMS[o.legal_form] || o.legal_form}` }) : null,
      el('div', { class: 'stats' },
        stat(new Set(ms.map(x => x.pid)).size, 'members with a mandate', `${ms.filter(x => isPaid(x.i)).length} paid`),
        stat(new Set(bs.map(x => x.pid)).size, 'members via a badge guest'),
        stat(comms.length, 'committees oversee its sector'),
        stat(laws.length, 'laws those committees pre-consulted')),
      el('h2', { text: 'Members of parliament with a mandate' }),
      ms.length ? el('p', { class: 'muted' }, el('mark', { text: 'Highlighted' }), ' committees oversee this organisation\'s sector.') : null,
      ms.length ? table(['Member', 'Role', 'Compensation', 'Committees'], ms.map(({ pid, i }) => tr(
        personLink(pid), role(i), comp(i),
        el('td', {}, ...(personComms[pid] || []).flatMap((n, k) => [k ? ' ' : '', comms.includes(n) ? el('mark', {}, commLink(n)) : commLink(n)]))))) : el('p', { class: 'muted', text: 'None.' }),
      el('h2', { text: 'Through access badges' }),
      bs.length ? table(['Member', 'Badge holder', 'Holder\'s role here'], bs.map(({ pid, b, m }) => tr(
        personLink(pid), `${b.holder}${b.function ? ' (' + b.function + ')' : ''}`, role(m)))) : el('p', { class: 'muted', text: 'None.' }),
      el('h2', { text: 'Committees that oversee its sector' }),
      comms.length ? el('ul', { class: 'plain' }, ...comms.map(n => {
        const tied = C[n].members.filter(pid => ties.has(pid));
        return el('li', {}, commLink(n, true), tied.length ? [' — tied members on it: ', ...tied.flatMap((pid, k) => [k ? ', ' : '', personLink(pid)])] : el('span', { class: 'muted', text: ' — no tied member on it' }));
      })) : el('p', { class: 'muted', text: 'Lobbywatch assigns no committee to this organisation\'s sector.' }),
      laws.length ? el('div', {}, el('h2', { text: 'Laws those committees pre-consulted' }),
        el('p', { class: 'muted', text: 'Sorted by number of linked parliamentary businesses. Each law\'s page lists the ordinances based on it.' }),
        more(laws, 20, (x) => el('li', {}, lawLink(x.sr), ` ${A[x.sr].title}`))) : null,
    );
  }

  // ------------------------------------------------------------ committee
  function committee(n) {
    const c = own(C, n);
    if (!c) return notFound('No such committee in the data.');
    document.title = `${c.abbr} — Who oversees this law?`;
    const s = commStats(n);
    const laws = (commActs[n] || []).filter(x => x.direct).sort((x, y) => y.businesses - x.businesses);
    const ranked = s.members.map(pid => ({ pid, m: inSector(P[pid], n) }))
      .sort((x, y) => y.m.filter(isPaid).length - x.m.filter(isPaid).length || y.m.length - x.m.length);
    show(
      el('h2', { class: 'title', text: `${c.abbr} — ${c.name}` }),
      el('div', { class: 'stats' },
        stat(s.members.length, 'members'), stat(s.withPaid.length, 'with a paid in-sector mandate', pct(s.share)),
        stat(laws.length, 'laws pre-consulted'), stat((commActs[n] || []).length - laws.length, 'acts based on those')),
      el('h2', { text: 'Members' }),
      table(['Member', 'Party', 'Mandates in sectors this committee oversees'], ranked.map(({ pid, m }) => tr(
        personLink(pid), P[pid].party || '',
        el('td', {}, ...m.flatMap((i, k) => [k ? '; ' : '', orgLink(i.org_id), isPaid(i) ? ' (paid)' : '']))))),
      el('h2', { text: 'Laws it pre-consulted' }),
      more(laws, 25, (x) => el('li', {}, lawLink(x.sr), ` ${A[x.sr].title} `, pill(plural(x.businesses, 'business', 'businesses')))),
    );
  }

  function notFound(msg) {
    show(el('p', { text: msg }), el('p', {}, el('a', { href: '#/', text: 'Back to the overview' })));
  }

  // ------------------------------------------------------------ routing
  const routes = { law, person, org, committee };
  // After following a link, move focus to the new page's heading, so screen readers announce the page and
  // keyboard users continue from its top. (Not on the first load: focus starts at the top of the document.)
  let firstRoute = true;
  function route() {
    sug.replaceChildren();
    q.value = '';
    render();
    window.scrollTo(0, 0);
    const h = view.querySelector('h2');
    if (h && !firstRoute) { h.tabIndex = -1; h.focus({ preventScroll: true }); }
    firstRoute = false;
  }
  function render() {
    const h = decodeURIComponent(location.hash.replace(/^#\/?/, ''));
    const [kind, ...rest] = h.split('/');
    if (!h) home();
    else if (Object.hasOwn(routes, kind)) routes[kind](rest.join('/'));
    else if (own(A, h)) law(h);  // legacy #832.10 links
    else notFound('Page not found.');
  }
  // A table wider than the page scrolls sideways inside its box. Such a box becomes a named, focusable region,
  // so keyboard users can scroll it too; it takes its name from the nearest heading before it. Boxes that
  // fit are left alone, so they add no tab stops.
  let headingIds = 0;
  const heading = (w) => {
    for (let n = w; n && n !== view; n = n.parentElement)
      for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.matches('h2, h3')) return s;
    return null;
  };
  const scrollable = new ResizeObserver((entries) => {
    for (const { target: w } of entries) {
      if (w.scrollWidth > w.clientWidth) {
        if (w.getAttribute('role')) continue;
        const h = heading(w);
        if (h && !h.id) h.id = `h-${++headingIds}`;
        w.tabIndex = 0; w.setAttribute('role', 'region');
        if (h) w.setAttribute('aria-labelledby', h.id); else w.setAttribute('aria-label', 'Table');
      } else if (w.getAttribute('role')) {
        w.removeAttribute('tabindex'); w.removeAttribute('role'); w.removeAttribute('aria-labelledby'); w.removeAttribute('aria-label');
      }
    }
  });
  new MutationObserver((records) => {
    for (const r of records) for (const n of r.addedNodes) if (n.nodeType === 1)
      for (const w of n.matches('.table-wrap') ? [n] : n.querySelectorAll('.table-wrap')) scrollable.observe(w);
  }).observe(view, { childList: true, subtree: true });
  $('#gen').textContent = `Generated ${data.generated_at.slice(0, 10)} from the Lobbywatch export of ${data.lobbywatch_export_date || 'unknown date'}.`;
  window.addEventListener('hashchange', route);
  route();
  // Fill in the votes and consultations when they arrive. Both files are written together; if a refresh
  // was deployed between the two requests, they do not match, and mixing them could drop rows.
  getJson('influence-details.json').then(d => {
    if (d.generated_at !== data.generated_at) throw new Error('the data was updated meanwhile; reload the page');
    details = d;
  }).catch(e => { detailsError = e.message; }).then(() => {
    const waiting = /Loading the /.test(view.textContent);  // this page shows placeholders for them
    for (const f of refills.splice(0)) f();
    if (waiting) announce(detailsError ? `Could not load the final votes and consultations (${detailsError}).` : 'Final votes and consultations loaded.');
  });
})();
