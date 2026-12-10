/* Herdr agent dependency explorer: the page's script (CONCEPT.md §3-§7).
 * Plain browser JS, no modules, no build step; tools/build_explorer.py inlines it into tools/template.html.
 * Text reaches the page only through textContent / createTextNode / setAttribute. Every name goes through
 * one accessor (nm, sb, af, fx, vd, snm, fnm, fileName, fileDir) so "Hide names" covers every surface.
 * Layout is deterministic: no random numbers, no clock, comparators with plain <, canonical tie-breaks. */
(function () {
  'use strict';

  /* ---------------------------------------------------------------- constants */
  const VERDICT_RE = /^[A-Z][A-Z_]{2,19}$/;
  const SVGNS = 'http://www.w3.org/2000/svg';
  const TABS = [['deps', 'Dependencies'], ['files', 'Files'], ['agents', 'Agents']];
  const TAB_IDS = new Set(TABS.map(t => t[0]));
  const TYPE_RANK = {main: 0, branch: 1, lane: 2, cluster: 3, run: 4, phase: 5, agent: 6};
  const TYPE_WORD = {main: 'main session', branch: 'external base branch', lane: 'lane', cluster: 'agent group', run: 'workflow run', phase: 'phase group', agent: 'agent'};
  const GLYPH = {done: '✓', running: '●', attention: '◐', fault: '✗', neutral: '○'};
  const ST_RANK = {running: 0, fault: 1, attention: 2, done: 3};
  // edge kind words: on an edge title (from → to), and in a drawer list for the node on the other side
  const EDGE_WORD = {spawn: 'spawned', contain: 'contains', round: 'next round', replaced: 'replaced by', stacked: 'is the base of', phase: 'next phase', message: 'messaged', started: 'started', file: 'edited'};
  const UP_WORD = {spawn: 'spawned this', contain: 'contains this', round: 'previous round', replaced: 'replaced by this', stacked: 'stacked on', phase: 'previous phase', message: 'messaged this', started: 'started this', file: 'edited this'};
  const DOWN_WORD = {spawn: 'spawned by this', contain: 'inside this', round: 'next round', replaced: 'replaces this', stacked: 'stacks this', phase: 'next phase', message: 'messaged by this', started: 'started by this', file: 'edited by this'};
  const MORE_ID = 'Fmore';
  const FILES_SHOWN = 20;
  const TABLE_CAP = 300;
  const FONT_BODY = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
  const FONT_MONO = 'ui-monospace, "Cascadia Code", "SF Mono", Consolas, monospace';
  const F1 = '500 13px ' + FONT_BODY;
  const F2 = '11px ' + FONT_MONO;
  const FERR = '600 11px ' + FONT_BODY;
  const FLBL = '600 11px ' + FONT_BODY;
  const DTF = new Intl.DateTimeFormat('de-DE', {timeZone: 'Europe/Berlin', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});
  const DTF_S = new Intl.DateTimeFormat('de-DE', {timeZone: 'Europe/Berlin', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'});
  const NF = new Intl.NumberFormat('en-US');

  /* ---------------------------------------------------------------- small helpers */
  const $ = id => document.getElementById(id);
  function str(v) { return v == null ? '' : String(v); }
  function num(v) { return typeof v === 'number' && Number.isFinite(v) ? v : null; }
  function push(map, k, v) { let a = map.get(k); if (!a) { a = []; map.set(k, a); } a.push(v); }
  function cmp(a, b) { return a < b ? -1 : (a > b ? 1 : 0); }
  function cmpKeys(fn) {
    return (a, b) => {
      const ka = fn(a), kb = fn(b);
      for (let i = 0; i < ka.length; i++) { const c = cmp(ka[i], kb[i]); if (c) return c; }
      return 0;
    };
  }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function setAttrs(e, attrs) {
    if (!attrs) return;
    for (const k of Object.keys(attrs)) {
      const v = attrs[k];
      if (v == null || v === false) continue;
      if (k.slice(0, 2) === 'on' && typeof v === 'function') e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? '' : String(v));
    }
  }
  function appendKids(e, kids) {
    for (const k of kids.flat(Infinity)) {
      if (k == null || k === false || k === '') continue;
      e.appendChild(k instanceof Node ? k : document.createTextNode(String(k)));
    }
  }
  function h(tag, attrs, ...kids) { const e = document.createElement(tag); setAttrs(e, attrs); appendKids(e, kids); return e; }
  function sv(tag, attrs, ...kids) { const e = document.createElementNS(SVGNS, tag); setAttrs(e, attrs); appendKids(e, kids); return e; }
  function fmtTime(ms, short) { return num(ms) == null ? '' : (short ? DTF_S : DTF).format(new Date(ms)); }
  function fmtDur(a, b) {
    if (num(a) == null || num(b) == null || b < a) return '';
    let s = Math.round((b - a) / 1000);
    const hh = Math.floor(s / 3600); s -= hh * 3600;
    const mm = Math.floor(s / 60); s -= mm * 60;
    if (hh) return hh + 'h ' + String(mm).padStart(2, '0') + 'm';
    if (mm) return mm + 'm ' + String(s).padStart(2, '0') + 's';
    return s + 's';
  }
  function fmtNum(v) { return num(v) == null ? '' : NF.format(v); }
  function baseName(p) { const s = str(p).replace(/\/+$/, ''); const i = s.lastIndexOf('/'); return i < 0 ? s : s.slice(i + 1); }
  function dirName(p) { const s = str(p).replace(/\/+$/, ''); const i = s.lastIndexOf('/'); return i <= 0 ? '' : s.slice(0, i); }
  function empty(msg, more) { return h('div', {class: 'empty'}, msg, more ? h('span', {class: 'muted'}, more) : null); }

  /* text measurement for truncation; the fonts match the SVG CSS */
  const MCTX = document.createElement('canvas').getContext('2d');
  const MCACHE = new Map();
  function measure(s, font) {
    const k = font + '\u0000' + s;
    let v = MCACHE.get(k);
    if (v === undefined) {
      if (MCTX) { MCTX.font = font; v = MCTX.measureText(s).width; } else v = s.length * 7;
      MCACHE.set(k, v);
    }
    return v;
  }
  function fitText(s, maxW, font) {
    s = str(s);
    if (maxW <= 0) return '';
    if (measure(s, font) <= maxW) return s;
    let lo = 0, hi = s.length;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (measure(s.slice(0, mid) + '…', font) <= maxW) lo = mid; else hi = mid - 1;
    }
    return lo > 0 ? s.slice(0, lo) + '…' : '';
  }

  /* ---------------------------------------------------------------- data */
  let DATA = null;
  let SESS = [];
  let COUNTS = {};
  let FLEET = {nodes: [], edges: []};
  let FLEET_BY_ID = new Map();
  let FILES_ALL = normFiles(null);
  let SESS_BY_ID = new Map();
  let NODE = new Map();
  let NODE_SESS = new Map();
  let FILE_SCOPES = new Map(); // file id -> [{f, scope: session|null}]
  let LIVE_API = '';
  let LIVE_RAW = '';
  let LIVE_TOKEN = '';
  let LIVE_BUSY = false;
  let AUTH_FAILED = false;

  function loadData(doc) {
    DATA = doc;
    SESS = Array.isArray(DATA.sessions) ? DATA.sessions.filter(s => s && typeof s === 'object') : [];
    COUNTS = DATA.counts || {};
    FLEET = DATA.fleet && typeof DATA.fleet === 'object' ? Object.assign({}, DATA.fleet) : {nodes: [], edges: []};
    FLEET.nodes = Array.isArray(FLEET.nodes) ? FLEET.nodes.filter(f => f && typeof f === 'object') : [];
    FLEET_BY_ID = new Map();
    for (const f of FLEET.nodes) if (!FLEET_BY_ID.has(f.id)) FLEET_BY_ID.set(f.id, f);
    FLEET.edges = Array.isArray(FLEET.edges) ? FLEET.edges.filter(e => e && FLEET_BY_ID.has(e.from) && FLEET_BY_ID.has(e.to)) : [];
    FILES_ALL = normFiles(DATA.files_all);
    SESS_BY_ID = new Map();
    NODE = new Map();
    NODE_SESS = new Map();
    FILE_SCOPES = new Map();
    for (const s of SESS) { if (!SESS_BY_ID.has(s.id)) { SESS_BY_ID.set(s.id, s); indexSession(s); } }
    for (const f of FILES_ALL.files) push(FILE_SCOPES, f.id, {f, scope: null});
    lastSide = '';
    lastMain = '';
    lastCard = '';
  }

  function normFiles(F) {
    F = F && typeof F === 'object' ? F : {};
    const files = Array.isArray(F.files) ? F.files.filter(f => f && typeof f === 'object').map(f => Object.assign({}, f, {units: Array.isArray(f.units) ? f.units : []})) : [];
    return {units: Array.isArray(F.units) ? F.units : [], files, total: num(F.total) == null ? files.length : F.total};
  }

  function indexSession(s) {
    s.nodes = Array.isArray(s.nodes) ? s.nodes.filter(n => n && typeof n === 'object' && n.id != null) : [];
    s.edges = Array.isArray(s.edges) ? s.edges.filter(e => e && typeof e === 'object') : [];
    s.counts = s.counts && typeof s.counts === 'object' ? s.counts : {};
    s.mrs = Array.isArray(s.mrs) ? s.mrs : [];
    s.files = normFiles(s.files);
    const byId = new Map();
    for (const n of s.nodes) {
      if (byId.has(n.id)) continue;
      byId.set(n.id, n);
      if (!NODE.has(n.id)) { NODE.set(n.id, n); NODE_SESS.set(n.id, s); }
    }
    const parent = new Map();
    const kids = new Map();
    const roots = [];
    for (const n of byId.values()) {
      const p = n.parent != null && n.parent !== n.id && byId.has(n.parent) ? n.parent : null;
      parent.set(n.id, p);
      if (p) push(kids, p, n); else roots.push(n);
    }
    roots.sort(cmpKeys(n => [TYPE_RANK[n.type] == null ? 9 : TYPE_RANK[n.type], num(n.order) == null ? 1e15 : n.order, str(n.id)]));
    for (const a of kids.values()) a.sort(cmpKeys(n => [num(n.order) == null ? 1e15 : n.order, TYPE_RANK[n.type] == null ? 9 : TYPE_RANK[n.type], str(n.id)]));
    // canonical rank: preorder over the hierarchy
    const rank = new Map();
    let i = 0;
    const visit = list => {
      const stack = list.slice().reverse();
      while (stack.length) {
        const n = stack.pop();
        if (rank.has(n.id)) continue;
        rank.set(n.id, i++);
        const k = kids.get(n.id);
        if (k) for (let j = k.length - 1; j >= 0; j--) stack.push(k[j]);
      }
    };
    visit(roots);
    // nodes caught in a parent cycle: treat them as roots
    for (const n of byId.values()) if (!rank.has(n.id)) { parent.set(n.id, null); roots.push(n); visit([n]); }
    const ordered = [...byId.values()].sort((a, b) => rank.get(a.id) - rank.get(b.id));
    const agentCount = new Map();
    for (let j = ordered.length - 1; j >= 0; j--) {
      const n = ordered[j];
      let c = 0;
      for (const k of kids.get(n.id) || []) if (rank.get(k.id) > rank.get(n.id)) c += (k.type === 'agent' ? 1 : 0) + (agentCount.get(k.id) || 0);
      agentCount.set(n.id, c);
    }
    const edges = s.edges.filter(e => byId.has(e.from) && byId.has(e.to));
    for (const f of s.files.files) push(FILE_SCOPES, f.id, {f, scope: s});
    s._ = {byId, parent, kids, roots, rank, ordered, agentCount, edges};
  }

  function ancestors(s, id) {
    const out = [];
    let p = s._.parent.get(id), guard = 0;
    while (p && guard++ < 64) { out.push(p); p = s._.parent.get(p); }
    return out;
  }
  function descendants(s, id) {
    const out = [];
    const stack = (s._.kids.get(id) || []).slice();
    const seen = new Set([id]);
    while (stack.length) {
      const n = stack.pop();
      if (seen.has(n.id)) continue;
      seen.add(n.id);
      out.push(n.id);
      for (const k of s._.kids.get(n.id) || []) stack.push(k);
    }
    return out;
  }
  function hasKids(s, id) { const k = s._.kids.get(id); return !!(k && k.length); }
  function byRank(s, ids) { return ids.slice().sort((a, b) => s._.rank.get(a) - s._.rank.get(b)); }

  /* ---------------------------------------------------------------- names: the only way a name reaches the page */
  let ANON = false;
  function fallbackName(n) {
    switch (n.type) {
      case 'agent': return str(n.agent_type) || str(n.id);
      case 'run': return n.round != null ? 'r' + n.round : str(n.id);
      case 'phase': return str(n.phase) || str(n.id);
      case 'cluster': return 'Other agents' + (num(n.members) != null ? ' (' + n.members + ')' : '');
      case 'main': return 'main';
      default: return str(n.id);
    }
  }
  /* display name of a graph node */
  function nm(n) {
    if (!n) return '';
    if (!ANON) return str(n.label) || fallbackName(n);
    switch (n.type) {
      case 'phase': return str(n.phase) || str(n.alias) || str(n.id); // phase titles are kept
      case 'cluster': return str(n.alias) || fallbackName(n);
      case 'agent': return str(n.alias_label) || str(n.alias) || str(n.id);
      case 'branch': return str(n.branch_alias) || str(n.alias) || str(n.id);
      case 'main': return str(n.alias) || 'main';
      default: return str(n.alias) || str(n.id);
    }
  }
  /* sub-label (lane: repo · branch, run: workflow, agent: description) */
  function sb(n) {
    if (!n) return '';
    if (!ANON) return str(n.sub);
    if (n.sub_alias != null) return str(n.sub_alias);
    if (n.type === 'agent') return [str(n.agent_type), n.alias_label ? str(n.alias) : ''].filter(Boolean).join(' · ');
    return '';
  }
  /* a field with an alias counterpart (workflow, branch, repo) */
  function af(n, field) { return n ? (ANON ? str(n[field + '_alias']) : str(n[field])) : ''; }
  /* sensitive free text without an alias (cwd, worktree, base, raw ids, URLs): hidden when names are hidden */
  function fx(v) { return ANON ? '' : str(v); }
  /* verdicts: only the CONFIRMED-style words survive "Hide names" */
  function vd(v) { const s = str(v); return ANON && !VERDICT_RE.test(s) ? '' : s; }
  function snm(s) { return s ? (ANON ? str(s.alias) || str(s.id) : str(s.name) || str(s.alias) || str(s.sid).slice(0, 8) || str(s.id)) : ''; }
  function fnm(f) { return f ? (ANON ? str(f.alias) || str(f.id) : str(f.name) || str(f.alias) || str(f.id)) : ''; }
  function fileName(f) { return ANON ? str(f.alias) || str(f.id) : baseName(f.path) || str(f.id); }
  function fileDir(f) { return ANON ? str(f.repo_alias) : [str(f.repo), dirName(f.path)].filter(Boolean).join(' · '); }
  function fileFull(f) { return ANON ? [str(f.repo_alias), str(f.alias)].filter(Boolean).join(' · ') : [str(f.repo), str(f.path)].filter(Boolean).join(' · '); }

  /* ---------------------------------------------------------------- status */
  function stc(status, running) {
    switch (status) {
      case 'running': case 'working': return 'running';
      case 'attention': case 'blocked': return 'attention';
      case 'killed': case 'failed': case 'fault': case 'error': return 'fault';
      case 'done': case 'completed': case 'idle': case 'saved': case 'ended': case 'unknown': return 'done';
      default: return running ? 'running' : 'done';
    }
  }
  function stWord(n) {
    const s = str(n && n.status);
    if (s === 'attention' && n && (n.type === 'agent' || n.type === 'run')) return 'ended without report';
    return s || 'unknown';
  }
  /* sessions and fleet nodes show the map state: working → running, blocked → attention, error → fault, else neutral */
  function stateCls(x) { const st = str(x && x.state); return st === 'working' ? 'running' : (st === 'blocked' ? 'attention' : (st === 'error' ? 'fault' : 'neutral')); }
  function stateWord(x) { return str(x && x.state) || 'unknown'; }
  function statusEl(cls, word) { return h('span', {class: 'sw'}, h('span', {class: 'g ' + cls, 'aria-hidden': 'true'}, GLYPH[cls]), word); }

  /* ---------------------------------------------------------------- hash state */
  let ST = null;
  function defaultSession() { const d = DATA.default_session; return d != null && SESS_BY_ID.has(d) ? d : 'all'; }
  function parseHash() {
    const p = new URLSearchParams(location.hash.replace(/^#/, ''));
    const st = {};
    st.t = TAB_IDS.has(p.get('t')) ? p.get('t') : 'deps';
    const s = p.get('s');
    st.s = s === 'all' ? 'all' : (s != null && SESS_BY_ID.has(s) ? s : defaultSession());
    st.dir = p.get('dir') === 'v' ? 'v' : '';
    st.anon = p.get('anon') === '1' ? '1' : '';
    st.x = [];
    const sess = st.s === 'all' ? null : SESS_BY_ID.get(st.s);
    if (sess && p.get('x')) {
      const seen = new Set();
      for (const id of p.get('x').split(',')) if (!seen.has(id) && sess._.byId.has(id) && hasKids(sess, id)) { seen.add(id); st.x.push(id); }
      st.x = byRank(sess, st.x);
    }
    const u = p.get('u');
    st.u = u && lookupIn(st, u) ? u : '';
    return st;
  }
  function hrefWith(ch) {
    const p = Object.assign({}, ST, ch || {});
    const parts = ['t=' + encodeURIComponent(p.t), 's=' + encodeURIComponent(p.s)];
    if (p.x && p.x.length) parts.push('x=' + p.x.map(encodeURIComponent).join(','));
    if (p.u) parts.push('u=' + encodeURIComponent(p.u));
    if (p.dir) parts.push('dir=' + encodeURIComponent(p.dir));
    if (p.anon) parts.push('anon=1');
    return '#' + parts.join('&');
  }
  function go(ch) {
    if (!ST) return;
    const href = hrefWith(ch);
    if (href === location.hash) { render(); return; }
    location.hash = href;
  }

  /* what a u= id names: a graph node, a fleet node, a session, a file or the "+N more" list */
  function lookupIn(st, id) {
    if (!id) return null;
    if (id === MORE_ID) return {kind: 'more'};
    const sel = st.s === 'all' ? null : SESS_BY_ID.get(st.s);
    if (st.s === 'all' && FLEET_BY_ID.has(id)) return {kind: 'fleet', f: FLEET_BY_ID.get(id)};
    if (sel && sel._.byId.has(id)) return {kind: 'node', n: sel._.byId.get(id), s: sel};
    if (NODE.has(id)) return {kind: 'node', n: NODE.get(id), s: NODE_SESS.get(id)};
    if (SESS_BY_ID.has(id)) return {kind: 'session', s: SESS_BY_ID.get(id)};
    if (FLEET_BY_ID.has(id)) return {kind: 'fleet', f: FLEET_BY_ID.get(id)};
    const fs = FILE_SCOPES.get(id);
    if (fs) {
      const hit = fs.find(x => (sel ? x.scope === sel : x.scope === null)) || fs[0];
      return {kind: 'file', f: hit.f, scope: hit.scope};
    }
    return null;
  }
  function curSession() { return ST.s === 'all' ? null : SESS_BY_ID.get(ST.s); }

  /* ---------------------------------------------------------------- render loop */
  let lastSide = '', lastMain = '', lastCard = '';
  let VIEW = {key: '', s: 1, tx: 0, ty: 0};
  let ANCHOR = null;
  let GRAPH = null; // {nodeEl: Map, svg}
  let ROWEL = new Map();
  let SELECTED = [];

  function render() {
    ST = parseHash();
    const wasAnon = ANON;
    ANON = ST.anon === '1';
    if (wasAnon !== ANON) { AG.q = ''; AG.all = false; }
    document.documentElement.classList.toggle('anon', ANON);
    renderHeader();
    const sideKey = [ST.s, ST.anon].join('|');
    if (sideKey !== lastSide) { lastSide = sideKey; renderSidebar(); }
    const mainKey = JSON.stringify([ST.t, ST.s, ST.x, ST.dir, ST.anon]);
    if (mainKey !== lastMain) { lastMain = mainKey; renderMain(); }
    const cardKey = JSON.stringify([ST.u, ST.anon, ST.t, ST.s, ST.x]);
    if (cardKey !== lastCard) { lastCard = cardKey; renderCard(); }
    markSelected();
    const tab = TABS.find(t => t[0] === ST.t);
    document.title = 'flakelab // agents — ' + scopeName() + ' · ' + tab[1];
    document.body.dataset.ready = '1';
    document.body.dataset.renders = String((parseInt(document.body.dataset.renders || '0', 10) || 0) + 1);
  }
  function scopeName() { const s = curSession(); return s ? snm(s) : 'All sessions'; }

  /* ---------------------------------------------------------------- header */
  const TAB_EL = new Map();
  function buildHeader() {
    const bar = $('tabs');
    for (const [id, label] of TABS) {
      const b = h('button', {type: 'button', class: 'tab', role: 'tab', id: 'tab-' + id, 'aria-controls': 'main', 'aria-selected': 'false', tabindex: '-1', 'data-tab': id,
        onclick: () => { if (ST && ST.t !== id) go({t: id}); }}, label, h('span', {class: 'cnt', hidden: true}));
      TAB_EL.set(id, b);
      bar.append(b);
    }
    bar.addEventListener('keydown', ev => {
      const ids = TABS.map(t => t[0]);
      const cur = ids.indexOf(document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.tab : '');
      if (cur < 0) return;
      let nx = -1;
      if (ev.key === 'ArrowRight') nx = (cur + 1) % ids.length;
      else if (ev.key === 'ArrowLeft') nx = (cur + ids.length - 1) % ids.length;
      else if (ev.key === 'Home') nx = 0;
      else if (ev.key === 'End') nx = ids.length - 1;
      if (nx < 0) return;
      ev.preventDefault();
      TAB_EL.get(ids[nx]).focus();
    });
    $('anon').addEventListener('click', () => go({anon: ANON ? '' : '1'}));
    const ref = $('refresh');
    if (ref && LIVE_API) { ref.hidden = false; ref.addEventListener('click', () => fetchLive(true)); }
    const dl = $('dashlink');
    if (dl && LIVE_API) dl.hidden = false;
  }
  function renderHeaderCounts() {
    const parts = [fmtNum(COUNTS.sessions || 0) + ' sessions', fmtNum(COUNTS.agents || 0) + ' agents', fmtNum(COUNTS.running_agents || 0) + ' running'];
    if (num(COUNTS.tokens) != null) parts.push(fmtNum(COUNTS.tokens) + ' tok');
    $('hcount').textContent = parts.join(' · ');
    const snap = fmtTime(DATA && DATA.generated_ms);
    $('hsnap').textContent = snap ? (LIVE_API ? 'Live ' : 'Snapshot ') + snap : '';
  }
  function renderHeader() {
    renderHeaderCounts();
    const s = curSession();
    const files = s ? s.files.total : FILES_ALL.total;
    const agents = s ? (num(s.counts.agents) == null ? countAgents(s) : s.counts.agents) : (COUNTS.agents || 0);
    for (const [id, b] of TAB_EL) {
      const on = id === ST.t;
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.setAttribute('tabindex', on ? '0' : '-1');
      const c = b.querySelector('.cnt');
      const v = id === 'files' ? files : (id === 'agents' ? agents : null);
      if (v == null) c.hidden = true; else { c.hidden = false; c.textContent = fmtNum(v); }
    }
    $('main').setAttribute('aria-labelledby', 'tab-' + ST.t);
    const btn = $('anon');
    btn.setAttribute('aria-pressed', ANON ? 'true' : 'false');
    btn.textContent = ANON ? 'Names hidden' : 'Hide names';
    btn.title = ANON ? 'Show the real names again' : 'Replace every name with a stable alias (session-01, lane-01, agent-001 ...)';
  }
  function countAgents(s) { let c = 0; for (const n of s._.byId.values()) if (n.type === 'agent') c++; return c; }

  /* ---------------------------------------------------------------- sidebar */
  function renderSidebar() {
    const side = $('side');
    const list = SESS.slice().sort(cmpKeys(s => [s.running ? 0 : 1, -(num(s.counts.agents) || 0), str(s.sid), str(s.id)]));
    const items = [h('div', {class: 'shead'}, 'Sessions')];
    const working = SESS.filter(s => str(s.state) === 'working').length;
    items.push(h('a', {class: 'sitem', href: hrefWith({s: 'all', x: [], u: ''}), 'aria-current': ST.s === 'all' ? 'page' : null},
      h('div', {class: 't'}, h('span', {class: 'dot' + (working ? ' running' : '')}), h('span', {class: 'nmx'}, 'All sessions')),
      h('div', {class: 'm'}, fmtNum(COUNTS.sessions || SESS.length) + ' sessions · ' + fmtNum(working) + ' working')));
    for (const s of list) {
      const c = s.counts;
      const faults = num(c.faults) || 0;
      const name = snm(s);
      items.push(h('a', {class: 'sitem', href: hrefWith({s: s.id, x: [], u: ''}), 'aria-current': ST.s === s.id ? 'page' : null, title: name},
        h('div', {class: 't'}, h('span', {class: 'dot ' + stateCls(s), title: stateWord(s)}), h('span', {class: 'nmx'}, name)),
        h('div', {class: 'm'}, stateWord(s) + ' · ' + fmtNum(num(c.agents) || 0) + ' agents · ' + fmtNum(num(c.running) || 0) + ' running',
          faults > 0 ? [' · ', h('span', {class: 'fc'}, fmtNum(faults) + ' faults')] : null)));
    }
    if (!list.length) items.push(h('div', {class: 'empty'}, 'No Claude or agy session with a transcript was found.'));
    side.replaceChildren(...items);
  }

  /* ---------------------------------------------------------------- main pane */
  function renderMain() {
    const main = $('main');
    main.replaceChildren();
    GRAPH = null;
    ROWEL = new Map();
    SELECTED = [];
    const s = curSession();
    if (ST.t === 'deps') { if (s) viewSession(main, s); else viewFleet(main); }
    else if (ST.t === 'files') viewFiles(main, s);
    else viewAgents(main, s);
  }

  function legendEl(kind) {
    const box = (cls, word) => h('span', {}, h('i', {class: 'lg-box ' + cls}), word);
    const line = (cls, word) => h('span', {}, h('i', {class: 'lg-line ' + cls}), word);
    const sep = () => h('i', {class: 'lg-sep'});
    const st = [box('', 'done'), box('running', 'running'), box('attention', 'attention'), box('fault', 'fault')];
    if (kind === 'session') return h('div', {class: 'legend'}, st, box('hdr', 'group'), sep(), line('k-spawn', 'spawn'), line('k-phase', 'phase/round'), line('k-replaced', 'replaced'), line('k-stacked', 'stacked'), line('k-message', 'message'), sep(), h('span', {}, '▸ expands'));
    if (kind === 'fleet') return h('div', {class: 'legend'}, box('running', 'working'), box('attention', 'blocked'), box('fault', 'error'), box('', 'idle, done, other'), sep(), line('k-spawn', 'started'), line('k-message', 'message'));
    return h('div', {class: 'legend'}, line('k-spawn', 'edited by'), sep(), h('span', {}, 'number on a file: units that edited it'));
  }

  function graphToolbar(title, onTitle, legendKind) {
    const ctl = {v: null};
    const pct = h('span', {class: 'pct'}, '100%');
    const b = (label, aria, fn) => h('button', {type: 'button', class: 'btn', 'aria-label': aria, title: aria, onclick: () => { if (ctl.v) fn(ctl.v); }}, label);
    const vert = ST.dir === 'v';
    const zoom = h('div', {class: 'zoom', role: 'group', 'aria-label': 'Zoom and direction'},
      b('−', 'Zoom out', v => v.zoomCenter(1 / 1.25)),
      b('+', 'Zoom in', v => v.zoomCenter(1.25)),
      b('Fit', 'Fit the graph into the view', v => v.fit()),
      b('100%', 'Actual size', v => v.actual()),
      h('button', {type: 'button', class: 'btn', 'aria-pressed': vert ? 'true' : 'false', title: vert ? 'Lay the graph out left to right' : 'Lay the graph out top to bottom', onclick: () => go({dir: vert ? '' : 'v'})}, 'Rotate ↕'),
      pct);
    const t = onTitle ? h('button', {type: 'button', class: 'gtitle', title: 'Session details', onclick: onTitle}, title) : h('span', {class: 'gtitle', title}, title);
    return {el: h('div', {class: 'toolbar'}, t, zoom, legendEl(legendKind)), ctl, pct};
  }

  /* ---------------------------------------------------------------- session graph model (CONCEPT §5) */
  /* the node that stands for id: its outermost collapsed ancestor, or id itself when every ancestor is expanded */
  function makeRep(s, X) {
    const cache = new Map();
    return id => {
      let r = cache.get(id);
      if (r !== undefined) return r;
      r = id;
      if (s._.byId.has(id)) {
        const path = [id, ...ancestors(s, id)].reverse();
        for (const a of path) { if (a === id) break; if (!X.has(a)) { r = a; break; } }
      }
      cache.set(id, r);
      return r;
    };
  }
  function sessionModel(s, X) {
    const {parent, kids, rank, agentCount} = s._;
    const rep = makeRep(s, X);
    const vis = s._.ordered.filter(n => rep(n.id) === n.id);
    const merged = new Map();
    for (const e of s._.edges) {
      const a = rep(e.from), b = rep(e.to);
      if (a === b) continue;
      const kind = str(e.kind) || 'spawn';
      const key = a + '>' + b + '>' + kind;
      let m = merged.get(key);
      if (!m) { m = {from: a, to: b, kind, count: 0, resumes: 0}; merged.set(key, m); }
      m.count += num(e.count) != null && e.count > 0 ? e.count : 1;
      m.resumes += num(e.resumes) || 0;
    }
    const pairs = new Set();
    const fromSibling = new Set();
    for (const m of merged.values()) {
      pairs.add(m.from + '>' + m.to);
      const pa = parent.get(m.from), pb = parent.get(m.to);
      if (pa && pa === pb) fromSibling.add(m.to);
    }
    for (const n of vis) {
      if (!X.has(n.id)) continue;
      for (const c of kids.get(n.id) || []) {
        if (fromSibling.has(c.id) || pairs.has(n.id + '>' + c.id)) continue;
        merged.set(n.id + '>' + c.id + '>contain', {from: n.id, to: c.id, kind: 'contain', count: 1, resumes: 0});
      }
    }
    const items = vis.map(n => nodeItem(s, n, X, rank, agentCount));
    const edges = [...merged.values()].sort(cmpKeys(e => [rank.get(e.from), rank.get(e.to), e.kind]));
    return {items, edges};
  }

  function runLine(s, n) {
    const head = n.round != null ? 'r' + n.round : nm(n);
    const cls = stc(n.status);
    if (cls === 'fault') return head + ' · ' + str(n.status);
    const a = s._.agentCount.get(n.id) || 0;
    return head + ' · ' + a + (a === 1 ? ' agent' : ' agents');
  }
  function phaseLine(s, n) {
    const m = num(n.members) != null ? n.members : (s._.agentCount.get(n.id) || 0);
    return (str(n.phase) || nm(n)) + ' ×' + m;
  }
  function verdictHist(s, n) {
    const hist = new Map();
    if (n.verdicts && typeof n.verdicts === 'object' && !Array.isArray(n.verdicts)) {
      for (const k of Object.keys(n.verdicts)) if (num(n.verdicts[k])) hist.set(k, n.verdicts[k]);
    } else {
      for (const id of descendants(s, n.id)) { const a = s._.byId.get(id); if (a && a.type === 'agent' && a.verdict != null) hist.set(str(a.verdict), (hist.get(str(a.verdict)) || 0) + 1); }
    }
    let other = 0;
    const out = [];
    for (const [k, v] of hist) { if (VERDICT_RE.test(k)) out.push([k, v]); else other += v; }
    out.sort((a, b) => cmp(b[1], a[1]) || cmp(a[0], b[0]));
    return {list: out, other};
  }
  function verdictLine(s, n) {
    const vh = verdictHist(s, n);
    const parts = vh.list.map(([k, v]) => v + ' ' + k);
    if (vh.other) parts.push(vh.other + ' other');
    return parts.join(' · ');
  }
  function laneChips(s, n) {
    const runs = (s._.kids.get(n.id) || []).filter(k => k.type === 'run');
    return runs.map(r => ({cls: stc(r.status), title: runLine(s, r)}));
  }

  function nodeItem(s, n, X, rank, agentCount) {
    const expandable = hasKids(s, n.id);
    const expanded = expandable && X.has(n.id);
    const cls = stc(n.status);
    const it = {id: n.id, rank: rank.get(n.id), grp: s._.parent.get(n.id) || null, w: 170, h: 38, cls, glyph: cls, hdr: expanded,
      expandable, expanded, l1: nm(n), l2: sb(n), chips: null, err: 0, badge: null, kind: 'node'};
    switch (n.type) {
      case 'lane': it.w = 260; it.h = 52; it.chips = laneChips(s, n); break;
      case 'run': it.l1 = runLine(s, n); it.l2 = sb(n) || af(n, 'workflow'); break;
      case 'phase': it.w = 200; it.l1 = phaseLine(s, n); it.l2 = verdictLine(s, n); break;
      case 'cluster': it.w = 200; it.l2 = (agentCount.get(n.id) || 0) + ' agents'; break;
      case 'branch': it.w = 200; it.l2 = 'external base branch'; break;
      case 'main': it.l2 = it.l2 || [str(n.model), s.kind === 'workflow' ? 'workflow session' : 'session'].filter(Boolean).join(' · '); break;
      case 'agent':
        it.err = num(n.errors) > 0 ? n.errors : 0;
        if (n.agent_type !== 'workflow-subagent') it.w = 210;
        if (!it.l2 || it.l2 === it.l1) it.l2 = [str(n.agent_type), str(n.model)].filter(Boolean).join(' · ');
        break;
      default: break;
    }
    it.title = [it.l1, it.l2, stWord(n) + (it.err ? ' · ' + it.err + ' tool errors' : '') + (expandable ? (expanded ? ' · click to collapse' : ' · click to expand') : '')].filter(Boolean).join('\n');
    it.aria = [it.l1, it.l2, stWord(n)].filter(Boolean).join(', ');
    return it;
  }

  function viewSession(main, s) {
    const tb = graphToolbar(snm(s) + ' · pipeline', () => go({u: s.id}), 'session');
    main.append(tb.el);
    const canvas = h('div', {class: 'canvas'});
    main.append(canvas);
    if (!s._.byId.size) { canvas.append(empty('This session has no agents yet.')); return; }
    const X = new Set(ST.x);
    const model = sessionModel(s, X);
    let focus = [];
    if (ST.u && s._.byId.has(ST.u)) focus = [ST.u, ...(X.has(ST.u) ? descendants(s, ST.u) : [])];
    else if (ST.x.length) {
      let f = null, fd = -1;
      for (const id of ST.x) { const d = ancestors(s, id).length; if (d >= fd) { f = id; fd = d; } }
      focus = [f, ...descendants(s, f)];
    }
    drawGraph(canvas, model, tb, {
      focus,
      repOf: makeRep(s, X),
      label: 'Dependency graph of ' + snm(s),
      onNode: (it, viaToggle) => {
        if (it.expandable) toggleExpand(s, it.id, !viaToggle);
        else go({u: it.id});
      },
    });
  }

  function toggleExpand(s, id, withCard) {
    const X = new Set(ST.x);
    if (X.has(id)) { X.delete(id); for (const d of descendants(s, id)) X.delete(d); } else X.add(id);
    anchorOn(id, false);
    const ch = {x: byRank(s, [...X])};
    if (withCard) ch.u = id;
    go(ch);
  }
  function reveal(s, id) {
    if (ST.s !== s.id) { go({u: id}); return; }
    const X = new Set(ST.x);
    for (const a of ancestors(s, id)) X.add(a);
    anchorOn(id, true);
    go({x: byRank(s, [...X]), u: id});
  }
  function anchorOn(id, center) {
    if (!GRAPH || !GRAPH.pos.has(id)) { ANCHOR = center ? {id, center: true} : null; return; }
    const p = GRAPH.pos.get(id), V = GRAPH.vp.V;
    ANCHOR = {id, center, sx: V.tx + p.x * V.s, sy: V.ty + p.y * V.s};
  }

  /* ---------------------------------------------------------------- fleet graph (All sessions) */
  function viewFleet(main) {
    const tb = graphToolbar('All sessions · session map', null, 'fleet');
    main.append(tb.el);
    const canvas = h('div', {class: 'canvas'});
    main.append(canvas);
    if (!FLEET.nodes.length) { canvas.append(empty('The session map is empty.')); return; }
    const items = FLEET.nodes.map((f, i) => {
      const cls = stateCls(f);
      const l2 = [str(f.tool), stateWord(f), num(f.helpers) ? f.helpers + ' helpers' : ''].filter(Boolean).join(' · ');
      return {id: f.id, rank: i, grp: null, w: 220, h: 40, cls, glyph: cls, hdr: false, expandable: false, expanded: false,
        l1: fnm(f), l2, chips: null, err: 0, badge: null, title: [fnm(f), l2, f.session ? 'click for details' : ''].filter(Boolean).join('\n'), aria: fnm(f) + ', ' + l2};
    });
    const merged = new Map();
    for (const e of FLEET.edges) {
      if (e.from === e.to) continue;
      const kind = e.kind === 'message' ? 'message' : 'started';
      const key = e.from + '>' + e.to + '>' + kind;
      let m = merged.get(key);
      if (!m) { m = {from: e.from, to: e.to, kind, count: 0, resumes: 0, steer: 0, last: null}; merged.set(key, m); }
      m.count += kind === 'message' ? (num(e.count) || 1) : 1;
      m.steer += num(e.steer) || 0;
      if (num(e.last_ms) != null && (m.last == null || e.last_ms > m.last)) m.last = e.last_ms;
    }
    drawGraph(canvas, {items, edges: [...merged.values()]}, tb, {label: 'Session map', focus: ST.u ? [ST.u] : [], onNode: it => go({u: it.id})});
  }

  /* ---------------------------------------------------------------- files graph */
  function unitItem(s, id, i) {
    if (!s) {
      const ss = SESS_BY_ID.get(id);
      const cls = ss ? stateCls(ss) : 'neutral';
      const l1 = ss ? snm(ss) : str(id);
      const l2 = ss ? stateWord(ss) + ' · ' + fmtNum(num(ss.counts.agents) || 0) + ' agents' : '';
      return {id, rank: i, grp: null, w: 220, h: 38, cls, glyph: cls, l1, l2, title: [l1, l2].filter(Boolean).join('\n'), aria: l1};
    }
    const n = s._.byId.get(id);
    const cls = n ? stc(n.status) : 'done';
    const l1 = n ? nm(n) : str(id);
    const l2 = n ? (n.type === 'lane' ? sb(n) : n.type === 'cluster' ? (s._.agentCount.get(n.id) || 0) + ' agents' : (n.type === 'agent' ? [str(n.agent_type), str(n.model)].filter(Boolean).join(' · ') : TYPE_WORD[n.type] || '')) : '';
    return {id, rank: i, grp: null, w: 220, h: 38, cls, glyph: cls, l1, l2, title: [l1, l2, n ? stWord(n) : ''].filter(Boolean).join('\n'), aria: l1};
  }
  function viewFiles(main, s) {
    const F = s ? s.files : FILES_ALL;
    const tb = graphToolbar((s ? snm(s) : 'All sessions') + ' · shared files', s ? () => go({u: s.id}) : null, 'files');
    main.append(tb.el);
    const shown = F.files.slice(0, FILES_SHOWN);
    const total = Math.max(F.total, F.files.length);
    main.append(h('div', {class: 'banner'}, 'Seen through Edit/Write/NotebookEdit only; Bash edits are not visible.',
      h('span', {class: 'muted'}, total ? (total + (total === 1 ? ' file' : ' files') + ' edited by two or more ' + (s ? 'units' : 'sessions') + (total > shown.length ? '; the ' + shown.length + ' most shared are drawn.' : '.')) : '')));
    const canvas = h('div', {class: 'canvas'});
    main.append(canvas);
    if (!shown.length) { canvas.append(empty('No file was edited by two or more ' + (s ? 'units (lanes, agents, main)' : 'sessions') + '.', s ? 'A unit is a lane in a workflow session, else an agent or the main session.' : '')); return; }
    const unitOrder = new Map();
    F.units.forEach((u, i) => { if (!unitOrder.has(u)) unitOrder.set(u, i); });
    const rep = s ? makeRep(s, new Set(ST.x)) : (id => id);
    const ord = u => (unitOrder.has(u) ? unitOrder.get(u) : 1e9);
    const repOrd = new Map();
    for (const f of shown) for (const u of f.units) { const r = rep(u); repOrd.set(r, Math.min(repOrd.has(r) ? repOrd.get(r) : 1e9, ord(u))); }
    const used = [...repOrd.keys()].sort((a, b) => cmp(repOrd.get(a), repOrd.get(b)) || cmp(a, b));
    // one column of units and one of files; when the taller one would not fit the canvas, nodes get compact
    const compact = Math.max(used.length, shown.length) * 50 + 48 > (canvas.clientHeight || 700);
    const NH = compact ? 30 : 38;
    const items = used.map((u, i) => Object.assign(unitItem(s, u, i), {hdr: false, expandable: false, expanded: false, chips: null, err: 0, badge: null, h: NH, compact}));
    const base = items.length;
    shown.forEach((f, i) => {
      const l1 = fileName(f), l2 = fileDir(f);
      items.push({id: f.id, rank: base + i, grp: null, w: 260, h: NH, compact, cls: 'done', glyph: null, hdr: false, expandable: false, expanded: false,
        l1, l2, chips: null, err: 0, badge: String(f.units.length), title: [fileFull(f), f.units.length + ' units · ' + fmtNum(num(f.edits) || 0) + ' edits'].join('\n'), aria: l1 + ', ' + f.units.length + ' units'});
    });
    if (total > shown.length) {
      const n = total - shown.length;
      items.push({id: MORE_ID, rank: base + shown.length, grp: null, w: 200, h: NH, compact, cls: 'done', glyph: null, hdr: false, expandable: false, expanded: false,
        l1: '+' + n + ' more', l2: 'click for the list', chips: null, err: 0, badge: null, title: n + ' more shared files', aria: '+' + n + ' more files'});
    }
    const merged = new Map();
    for (const f of shown) for (const u of f.units) {
      const r = rep(u), key = r + '>' + f.id;
      const m = merged.get(key);
      if (m) m.count++; else merged.set(key, {from: r, to: f.id, kind: 'file', count: 1, resumes: 0});
    }
    const edges = [...merged.values()];
    drawGraph(canvas, {items, edges}, tb, {label: 'Shared files', vg: compact ? 6 : 12, repOf: s ? rep : null, focus: ST.u ? [ST.u] : [], onNode: it => go({u: it.id})});
  }

  /* ---------------------------------------------------------------- layout (deterministic) */
  /* Layered layout: a long edge gets one waypoint per layer it crosses, so every edge runs through the gaps
     between layers and through space kept free inside a layer, never under a box. Left to right, layers
     never wrap; nodes without any edge are packed as a grid of single components. Rotated, a layer wider
     than the view wraps into sub-rows. */
  function layout(items, edges, o) {
    const byId = new Map();
    for (const it of items) if (!byId.has(it.id)) byId.set(it.id, it);
    const und = new Map(), out = new Map(), pairN = new Map();
    for (const id of byId.keys()) { und.set(id, []); out.set(id, []); }
    for (const e of edges) {
      if (!byId.has(e.from) || !byId.has(e.to) || e.from === e.to) continue;
      out.get(e.from).push(e.to);
      und.get(e.from).push(e.to);
      und.get(e.to).push(e.from);
      const pk = pairKey(e.from, e.to);
      pairN.set(pk, (pairN.get(pk) || 0) + 1);
    }
    const rk = id => byId.get(id).rank;
    for (const m of [und, out]) for (const a of m.values()) a.sort((p, q) => rk(p) - rk(q));
    const sorted = [...byId.values()].sort((a, b) => a.rank - b.rank);
    const compOf = new Map();
    const comps = [];
    for (const it of sorted) {
      if (compOf.has(it.id)) continue;
      const c = {ids: [], minRank: it.rank};
      comps.push(c);
      const q = [it.id];
      compOf.set(it.id, c);
      while (q.length) {
        const id = q.pop();
        c.ids.push(id);
        for (const m of und.get(id)) if (!compOf.has(m)) { compOf.set(m, c); q.push(m); }
      }
      c.ids.sort((p, q2) => rk(p) - rk(q2));
    }
    for (const c of comps) layoutComp(c, byId, out, pairN, o);
    const size = pack(comps, o);
    const PAD = 24;
    const routes = new Map();
    for (const c of comps) {
      const dx = PAD + c.ox, dy = PAD + c.oy;
      for (const id of c.ids) { const it = byId.get(id); it.x = dx + it._x; it.y = dy + it._y; it.ext = (o.vert ? dy : dx) + it._ext; }
      for (const d of c.dummies) { d.x = dx + d._x; d.y = dy + d._y; }
      for (const [pk, r] of c.chains) routes.set(pk, r);
    }
    return {byId, routes, W: size.W + PAD * 2, H: size.H + PAD * 2};
  }
  function pairKey(a, b) { return a < b ? a + '|' + b : b + '|' + a; }

  function layoutComp(c, byId, out, pairN, o) {
    const ids = c.ids;
    // 1. break cycles: depth-first in canonical order, edges back onto the stack do not count for layering
    const state = new Map();
    const back = new Set();
    for (const root of ids) {
      if (state.get(root)) continue;
      const stack = [[root, 0]];
      state.set(root, 1);
      while (stack.length) {
        const top = stack[stack.length - 1];
        const outs = out.get(top[0]);
        if (top[1] < outs.length) {
          const nx = outs[top[1]++];
          const st = state.get(nx) || 0;
          if (st === 1) back.add(top[0] + '>' + nx);
          else if (st === 0) { state.set(nx, 1); stack.push([nx, 0]); }
        } else { state.set(top[0], 2); stack.pop(); }
      }
    }
    // 2. longest-path layering over the remaining DAG (a back edge always points to a lower layer)
    const indeg = new Map(ids.map(id => [id, 0]));
    for (const a of ids) for (const b of out.get(a)) if (!back.has(a + '>' + b)) indeg.set(b, indeg.get(b) + 1);
    const layer = new Map(ids.map(id => [id, 0]));
    const ready = ids.filter(id => indeg.get(id) === 0);
    for (let qi = 0; qi < ready.length; qi++) {
      const a = ready[qi];
      for (const b of out.get(a)) {
        if (back.has(a + '>' + b)) continue;
        layer.set(b, Math.max(layer.get(b), layer.get(a) + 1));
        indeg.set(b, indeg.get(b) - 1);
        if (indeg.get(b) === 0) ready.push(b);
      }
    }
    let L = 1;
    for (const id of ids) L = Math.max(L, layer.get(id) + 1);
    const layers = Array.from({length: L}, () => []);
    for (const id of ids) layers[layer.get(id)].push(byId.get(id));
    // 3. one chain of waypoints per node pair whose edges span more than one layer
    const adj = new Map(ids.map(id => [id, []]));
    const link = (p, q) => { adj.get(p).push(q); adj.get(q).push(p); };
    c.chains = new Map();
    c.dummies = [];
    for (const a of ids) for (const b of out.get(a)) {
      const lo = layer.get(a) < layer.get(b) ? a : b, hi = lo === a ? b : a;
      const pk = pairKey(a, b);
      if (c.chains.has(pk)) continue;
      const r = {lo, hi, pts: []};
      c.chains.set(pk, r);
      let prev = lo;
      for (let l = layer.get(lo) + 1; l < layer.get(hi); l++) {
        const d = {id: '\u0000' + pk + '|' + l, dummy: true, rank: byId.get(lo).rank, grp: null, t: 4 + 8 * ((pairN.get(pk) || 1) - 1), w: 0, h: 0};
        d.w = d.h = d.t;
        layer.set(d.id, l);
        adj.set(d.id, []);
        layers[l].push(d);
        r.pts.push(d);
        c.dummies.push(d);
        link(prev, d.id);
        prev = d.id;
      }
      link(prev, hi);
    }
    // 4. order inside layers: 8 barycenter sweeps, canonical tie-breaks, nodes of one header together
    const pos = new Map();
    const place = l => { const a = layers[l]; const off = (a.length - 1) / 2; a.forEach((it, i) => pos.set(it.id, i - off)); };
    for (let l = 0; l < L; l++) place(l);
    if (L > 1) {
      for (let sweep = 0; sweep < 8; sweep++) {
        const down = sweep % 2 === 0;
        for (let k = 1; k < L; k++) {
          const l = down ? k : L - 1 - k;
          const bary = new Map();
          for (const it of layers[l]) {
            let sum = 0, cnt = 0;
            for (const m of adj.get(it.id)) { const lm = layer.get(m); if (down ? lm < l : lm > l) { sum += pos.get(m); cnt++; } }
            bary.set(it.id, cnt ? sum / cnt : pos.get(it.id));
          }
          sortLayer(layers[l], bary);
          place(l);
        }
      }
    }
    // 5. coordinates; _ext is the far side of a node's layer slot, where its outgoing edges leave the layer
    const gapOf = (p, q, g) => (p.dummy && q.dummy ? 4 : (p.dummy || q.dummy ? 6 : g));
    if (!o.vert) {
      const VG = o.vg || 12, HG = 76;
      let x = 0, compH = 0;
      const cols = [];
      for (let l = 0; l < L; l++) {
        const a = layers[l];
        let colW = 0, hh = 0;
        a.forEach((n, i) => { if (!n.dummy) colW = Math.max(colW, n.w); hh += n.h + (i ? gapOf(a[i - 1], n, VG) : 0); });
        cols.push({a, hh, x, colW});
        compH = Math.max(compH, hh);
        x += colW + HG;
      }
      for (const col of cols) {
        let y = (compH - col.hh) / 2;
        col.a.forEach((n, i) => {
          if (i) y += gapOf(col.a[i - 1], n, VG);
          n._x = col.x; n._y = Math.round(y); n._ext = col.x + col.colW;
          if (n.dummy) n.w = col.colW;
          y += n.h;
        });
      }
      c.w = x - HG;
      c.h = compH;
    } else {
      const HGAP = 16, RG = 18, LGAP = 64;
      let y = 0, compW = 0;
      const rows = [];
      for (let l = 0; l < L; l++) {
        const a = layers[l];
        let colW = 0, rowH = 0, real = 0, tot = 0;
        for (const n of a) if (!n.dummy) { colW = Math.max(colW, n.w); rowH = Math.max(rowH, n.h); real++; }
        const slot = n => (n.dummy ? n.t : colW);
        a.forEach((n, i) => { tot += slot(n) + (i ? gapOf(a[i - 1], n, HGAP) : 0); });
        const nsub = Math.max(1, Math.min(Math.ceil(tot / o.rowRoom), Math.ceil(real / 3)));
        const target = tot / nsub;
        const parts = [[]];
        let acc = 0;
        for (const n of a) {
          let cur = parts[parts.length - 1];
          const add = slot(n) + (cur.length ? gapOf(cur[cur.length - 1], n, HGAP) : 0);
          if (cur.length && acc + add > target + 0.5 && parts.length < nsub) { cur = []; parts.push(cur); acc = 0; }
          acc += slot(n) + (cur.length ? gapOf(cur[cur.length - 1], n, HGAP) : 0);
          cur.push(n);
        }
        parts.forEach((part, si) => {
          let ww = 0;
          part.forEach((n, i) => { ww += slot(n) + (i ? gapOf(part[i - 1], n, HGAP) : 0); });
          rows.push({part, y, ww, rowH, slot});
          compW = Math.max(compW, ww);
          y += rowH + (si < parts.length - 1 ? RG : LGAP);
        });
      }
      for (const r of rows) {
        let x = (compW - r.ww) / 2;
        r.part.forEach((n, i) => {
          if (i) x += gapOf(r.part[i - 1], n, HGAP);
          const sw = r.slot(n);
          n._y = r.y; n._ext = r.y + r.rowH;
          if (n.dummy) { n._x = Math.round(x); n.h = r.rowH; } else n._x = Math.round(x + (sw - n.w) / 2);
          x += sw;
        });
      }
      c.w = compW;
      c.h = y - LGAP;
    }
  }

  function sortLayer(arr, bary) {
    // a header shares a group with its children (header first); other nodes group by their header
    const gk = n => (n.hdr ? n.id : (n.grp || n.id));
    const g = new Map();
    for (const n of arr) {
      const k = gk(n);
      const a = g.get(k) || {sum: 0, cnt: 0, rank: Infinity};
      a.sum += bary.get(n.id);
      a.cnt++;
      a.rank = Math.min(a.rank, n.rank);
      g.set(k, a);
    }
    arr.sort((a, b) => {
      const ka = gk(a), kb = gk(b), ga = g.get(ka), gb = g.get(kb);
      return cmp(ga.sum / ga.cnt, gb.sum / gb.cnt) || cmp(ga.rank, gb.rank) ||
        cmp(a.id === ka ? 0 : 1, b.id === kb ? 0 : 1) || cmp(bary.get(a.id), bary.get(b.id)) || cmp(a.rank, b.rank);
    });
  }

  /* components on shelves, tallest first (single nodes after connected ones of the same height); the shelf
     width is the one of 25 candidates that lets the whole picture fit the canvas at the largest scale */
  function pack(comps, o) {
    comps.sort((a, b) => cmp(b.h, a.h) || cmp(a.ids.length === 1 ? 1 : 0, b.ids.length === 1 ? 1 : 0) || cmp(b.ids.length, a.ids.length) || cmp(a.minRank, b.minRank));
    const GAP = 40, SGAP = 16;
    const shelf = (target, write) => {
      let x = 0, y = 0, rowH = 0, W = 0, H = 0;
      for (const c of comps) {
        if (x > 0 && x + c.w > target) { y += rowH + GAP; x = 0; rowH = 0; }
        if (write) { c.ox = x; c.oy = y; }
        W = Math.max(W, x + c.w);
        H = Math.max(H, y + c.h);
        x += c.w + (c.ids.length === 1 ? SGAP : GAP);
        rowH = Math.max(rowH, c.h);
      }
      return {W, H};
    };
    let maxW = 0, sumW = 0;
    for (const c of comps) { maxW = Math.max(maxW, c.w); sumW += c.w + GAP; }
    let best = null;
    for (let k = 0; k <= 24; k++) {
      const target = maxW + (sumW - maxW) * k / 24;
      const r = shelf(target, false);
      const sc = Math.min(o.cw / (r.W + 48), o.ch / (r.H + 48));
      if (!best || sc > best.sc + 1e-9) best = {sc, target};
    }
    return shelf(best ? best.target : maxW, true);
  }

  /* an edge's path as cubic segments [x0,y0, x1,y1, x2,y2, x3,y3, hop]: out of the source's layer slot, through
     the gap to the next layer, straight across each waypoint, into the target; hop = 1 marks the gap curves */
  function routeSegs(r, byId, from, off, vert) {
    const lo = byId.get(r.lo), hi = byId.get(r.hi);
    const segs = [];
    const line = (p, q) => segs.push([p[0], p[1], p[0] + (q[0] - p[0]) / 3, p[1] + (q[1] - p[1]) / 3, p[0] + 2 * (q[0] - p[0]) / 3, p[1] + 2 * (q[1] - p[1]) / 3, q[0], q[1], 0]);
    const hop = (p, q) => {
      if (!vert) { const dx = (q[0] - p[0]) / 2; segs.push([p[0], p[1], p[0] + dx, p[1], q[0] - dx, q[1], q[0], q[1], 1]); }
      else { const dy = (q[1] - p[1]) / 2; segs.push([p[0], p[1], p[0], p[1] + dy, q[0], q[1] - dy, q[0], q[1], 1]); }
    };
    let cur;
    if (!vert) {
      const y0 = lo.y + lo.h / 2 + off;
      cur = [lo.x + lo.w, y0];
      if (lo.ext > cur[0] + 0.5) { const nx = [lo.ext, y0]; line(cur, nx); cur = nx; }
      for (const d of r.pts) { const yd = d.y + d.h / 2 + off; hop(cur, [d.x, yd]); cur = [d.x + d.w, yd]; line([d.x, yd], cur); }
      hop(cur, [hi.x, hi.y + hi.h / 2 + off]);
    } else {
      const x0 = lo.x + lo.w / 2 + off;
      cur = [x0, lo.y + lo.h];
      if (lo.ext > cur[1] + 0.5) { const nx = [x0, lo.ext]; line(cur, nx); cur = nx; }
      for (const d of r.pts) { const xd = d.x + d.w / 2 + off; hop(cur, [xd, d.y]); cur = [xd, d.y + d.h]; line([xd, d.y], cur); }
      hop(cur, [hi.x + hi.w / 2 + off, hi.y]);
    }
    if (from === r.lo) return segs;
    return segs.reverse().map(s => [s[6], s[7], s[4], s[5], s[2], s[3], s[0], s[1], s[8]]);
  }
  function segsD(segs) {
    const f = v => Math.round(v * 10) / 10;
    return 'M' + f(segs[0][0]) + ',' + f(segs[0][1]) + segs.map(s => ' C' + f(s[2]) + ',' + f(s[3]) + ' ' + f(s[4]) + ',' + f(s[5]) + ' ' + f(s[6]) + ',' + f(s[7])).join('');
  }
  function segAt(c, t) {
    const u = 1 - t, a = u * u * u, b = 3 * u * u * t, d = 3 * u * t * t, e = t * t * t;
    return [a * c[0] + b * c[2] + d * c[4] + e * c[6], a * c[1] + b * c[3] + d * c[5] + e * c[7]];
  }

  /* ---------------------------------------------------------------- drawing */
  function drawGraph(canvas, model, tb, opts) {
    const vert = ST.dir === 'v';
    const cw = canvas.clientWidth || 1100, ch = canvas.clientHeight || 700;
    const lay = layout(model.items, model.edges, {vert, rowRoom: cw / 0.78, cw, ch, vg: opts.vg});
    const byId = lay.byId;
    const edges = model.edges.filter(e => byId.has(e.from) && byId.has(e.to) && e.from !== e.to);
    // parallel edges of different kinds between one pair get a small offset each
    const pairN = new Map();
    for (const e of edges) { const k = pairKey(e.from, e.to); pairN.set(k, (pairN.get(k) || 0) + 1); }
    const pairI = new Map();
    const svg = sv('svg', {class: 'g', role: 'group', 'aria-label': opts.label});
    const defs = sv('defs');
    const kinds = [...new Set(edges.map(e => e.kind))].sort();
    for (const k of kinds) {
      defs.append(sv('marker', {id: 'mk-' + k, class: 'k-' + k, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 8, markerHeight: 8, markerUnits: 'userSpaceOnUse', orient: 'auto-start-reverse'},
        sv('path', {d: 'M0,0 L10,5 L0,10 z'})));
    }
    const vpG = sv('g', {class: 'vp'});
    const eg = sv('g', {class: 'edges'}), lg = sv('g', {class: 'elbls'}), ng = sv('g', {class: 'nodes'});
    vpG.append(eg, lg, ng);
    svg.append(defs, vpG);
    const edgeEl = [], lblEl = [], lblReq = [];
    const outE = new Map(), inE = new Map();
    edges.forEach((e, i) => {
      const a = byId.get(e.from), b = byId.get(e.to);
      const pk = pairKey(e.from, e.to);
      const n = pairN.get(pk), idx = pairI.get(pk) || 0;
      pairI.set(pk, idx + 1);
      const off = n > 1 ? (idx - (n - 1) / 2) * 8 : 0;
      const segs = routeSegs(lay.routes.get(pk), byId, e.from, off, vert);
      const tt = a.l1 + ' → ' + b.l1 + ' · ' + (EDGE_WORD[e.kind] || e.kind) + (e.count > 1 ? ' ×' + e.count : '') +
        (e.resumes ? ' · ' + e.resumes + ' resumes' : '') + (e.steer ? ' · ' + e.steer + ' steer' : '') + (e.last != null ? ' · last ' + fmtTime(e.last, true) : '');
      const p = sv('path', {class: 'e k-' + e.kind, d: segsD(segs), 'marker-end': 'url(#mk-' + e.kind + ')', 'data-from': e.from, 'data-to': e.to}, sv('title', {}, tt));
      eg.append(p);
      edgeEl.push(p);
      lblEl.push(null);
      if (e.count > 1) lblReq.push({i, text: String(e.count), segs});
      push(outE, e.from, i);
      push(inE, e.to, i);
    });
    placeLabels(lblReq, byId, lg, lblEl);
    const nodeEl = new Map();
    const pos = new Map();
    for (const it of byId.values()) {
      const g = drawNode(it);
      nodeEl.set(it.id, g);
      pos.set(it.id, {x: it.x, y: it.y, w: it.w, h: it.h});
      g.addEventListener('click', ev => { ev.stopPropagation(); opts.onNode(it, false); });
      g.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); opts.onNode(it, false); } });
      const tw = g.querySelector('.tw-hit');
      if (tw) tw.addEventListener('click', ev => { ev.stopPropagation(); opts.onNode(it, true); });
      ng.append(g);
    }
    canvas.append(svg);
    // hover: trace everything upstream and downstream (adjacency built once, traces cached per node)
    const traces = new Map();
    let lit = null;
    function trace(id) {
      let t = traces.get(id);
      if (t) return t;
      const ns = new Set([id]), es = new Set();
      for (const [adj, end] of [[inE, 'from'], [outE, 'to']]) {
        const seen = new Set([id]);
        const q = [id];
        while (q.length) {
          const cur = q.pop();
          for (const i of adj.get(cur) || []) {
            es.add(i);
            const nx = edges[i][end];
            if (!seen.has(nx)) { seen.add(nx); ns.add(nx); q.push(nx); }
          }
        }
      }
      t = {nodes: [...ns], edges: [...es]};
      traces.set(id, t);
      return t;
    }
    function unlight() {
      if (!lit) return;
      for (const id of lit.nodes) nodeEl.get(id).classList.remove('on');
      for (const i of lit.edges) { edgeEl[i].classList.remove('on'); if (lblEl[i]) lblEl[i].classList.remove('on'); }
      svg.classList.remove('tracing');
      lit = null;
    }
    for (const [id, g] of nodeEl) {
      g.addEventListener('mouseenter', () => {
        unlight();
        lit = trace(id);
        for (const n of lit.nodes) nodeEl.get(n).classList.add('on');
        for (const i of lit.edges) { edgeEl[i].classList.add('on'); if (lblEl[i]) lblEl[i].classList.add('on'); }
        svg.classList.add('tracing');
      });
      g.addEventListener('mouseleave', unlight);
    }
    const key = [ST.t, ST.s, ST.dir].join('|');
    const vp = viewport(canvas, svg, vpG, lay.W, lay.H, tb.pct, key);
    tb.ctl.v = vp;
    if (VIEW.key === key) {
      vp.V.s = VIEW.s; vp.V.tx = VIEW.tx; vp.V.ty = VIEW.ty;
      if (ANCHOR && pos.has(ANCHOR.id)) {
        const p = pos.get(ANCHOR.id);
        if (ANCHOR.center) { vp.V.tx = canvas.clientWidth / 2 - (p.x + p.w / 2) * vp.V.s; vp.V.ty = canvas.clientHeight / 2 - (p.y + p.h / 2) * vp.V.s; }
        else { vp.V.tx = ANCHOR.sx - p.x * vp.V.s; vp.V.ty = ANCHOR.sy - p.y * vp.V.s; }
      }
      vp.apply();
    } else {
      vp.fit();
      const fb = [...new Set((opts.focus || []).map(id => (pos.has(id) || !opts.repOf ? id : opts.repOf(id))))].filter(id => pos.has(id)).map(id => pos.get(id));
      if (fb.length) vp.focus(fb, ST.u ? 520 : 0);
    }
    ANCHOR = null;
    GRAPH = {nodeEl, pos, vp, svg, repOf: opts.repOf || null};
  }

  /* merged-edge counts: on a gap curve of their own edge, clear of node boxes and of each other */
  function placeLabels(reqs, byId, lg, lblEl) {
    const boxes = [...byId.values()];
    const placed = [];
    const hits = (x, y, w, hh) => {
      for (const r of placed) if (x < r[0] + r[2] && r[0] < x + w && y < r[1] + r[3] && r[1] < y + hh) return true;
      for (const b of boxes) if (x < b.x + b.w && b.x < x + w && y < b.y + b.h && b.y < y + hh) return true;
      return false;
    };
    for (const q of reqs) {
      const w = measure(q.text, FLBL) + 6, hh = 14;
      const hops = q.segs.map((sg, k) => k).filter(k => q.segs[k][8]);
      const mid = (hops.length - 1) / 2;
      hops.sort((p, r) => cmp(Math.abs(p - hops[Math.round(mid)]), Math.abs(r - hops[Math.round(mid)])) || cmp(p, r));
      let at = null, first = null;
      for (const k of hops) {
        for (const t of [0.5, 0.35, 0.65, 0.2, 0.8]) {
          const pt = segAt(q.segs[k], t);
          if (!first) first = pt;
          if (!hits(pt[0] - w / 2, pt[1] - hh / 2, w, hh)) { at = pt; break; }
        }
        if (at) break;
      }
      at = at || first;
      placed.push([at[0] - w / 2, at[1] - hh / 2, w, hh]);
      const lb = sv('text', {class: 'elbl', x: Math.round(at[0]), y: Math.round(at[1] + 4), 'text-anchor': 'middle'}, q.text);
      lg.append(lb);
      lblEl[q.i] = lb;
    }
  }

  function drawNode(it) {
    const g = sv('g', {class: 'n st-' + it.cls + (it.hdr ? ' hdr' : ''), transform: 'translate(' + it.x + ',' + it.y + ')', 'data-id': it.id, tabindex: '0', role: 'button', 'aria-label': it.aria || it.l1});
    g.append(sv('title', {}, it.title || it.l1));
    g.append(sv('rect', {class: 'ring', x: -4, y: -4, width: it.w + 8, height: it.h + 8, rx: 9}));
    g.append(sv('rect', {class: 'box', width: it.w, height: it.h, rx: 6}));
    let x0 = 10;
    const y1 = it.compact ? 13 : 17, y2 = it.compact ? 26 : 31;
    if (it.expandable) { g.append(sv('text', {class: 'tw', x: 8, y: y1}, it.expanded ? '▾' : '▸')); x0 = 22; }
    const right = it.glyph || it.badge ? 22 : 8;
    g.append(sv('text', {class: 'l1', x: x0, y: y1}, fitText(it.l1, it.w - x0 - right - 2, F1)));
    let r2 = it.w - 8;
    if (it.err) {
      const t = it.err + ' err';
      g.append(sv('text', {class: 'err', x: it.w - 8, y: y2, 'text-anchor': 'end'}, t));
      r2 -= measure(t, FERR) + 6;
    }
    if (it.l2) g.append(sv('text', {class: 'l2', x: x0, y: y2}, fitText(it.l2, r2 - x0 - 2, F2)));
    if (it.glyph) g.append(sv('text', {class: 'gl ' + it.glyph, x: it.w - 8, y: y1, 'text-anchor': 'end'}, GLYPH[it.glyph]));
    else if (it.badge) g.append(sv('text', {class: 'l2', x: it.w - 8, y: y1, 'text-anchor': 'end'}, '×' + it.badge));
    if (it.chips && it.chips.length) {
      const n = it.chips.length;
      const avail = it.w - x0 - 10;
      const cwid = Math.max(3, Math.min(16, Math.floor(avail / n) - 2));
      it.chips.forEach((c, i) => g.append(sv('rect', {class: 'chip st-' + c.cls, x: x0 + i * (cwid + 2), y: 40, width: cwid, height: 6, rx: 1.5}, sv('title', {}, c.title))));
    }
    if (it.expandable) g.append(sv('rect', {class: 'tw-hit', x: 0, y: 0, width: 22, height: it.h}));
    return g;
  }

  function viewport(canvas, svg, vpG, W, H, pct, key) {
    const V = {s: 1, tx: 0, ty: 0};
    function apply() {
      vpG.setAttribute('transform', 'translate(' + V.tx.toFixed(1) + ',' + V.ty.toFixed(1) + ') scale(' + V.s.toFixed(4) + ')');
      if (pct) pct.textContent = Math.round(V.s * 100) + '%';
      VIEW = {key, s: V.s, tx: V.tx, ty: V.ty};
    }
    function fit() {
      const cw = canvas.clientWidth, ch = canvas.clientHeight, pad = 16;
      V.s = clamp(Math.min(1, (cw - 2 * pad) / W, (ch - 2 * pad) / H), 0.05, 3);
      V.tx = (cw - W * V.s) / 2;
      V.ty = (ch - H * V.s) / 2;
      apply();
    }
    function zoomAt(px, py, f) {
      const ns = clamp(V.s * f, 0.05, 3);
      V.tx = px - (px - V.tx) * ns / V.s;
      V.ty = py - (py - V.ty) * ns / V.s;
      V.s = ns;
      apply();
    }
    function zoomCenter(f) { zoomAt(canvas.clientWidth / 2, canvas.clientHeight / 2, f); }
    /* show the boxes (graph coordinates) legibly in the part of the canvas the drawer leaves free */
    function focus(boxes, covered) {
      const pad = 24, cw = canvas.clientWidth, ch = canvas.clientHeight;
      const rw = cw - covered > 320 ? cw - covered : cw;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const b of boxes) { x0 = Math.min(x0, b.x); y0 = Math.min(y0, b.y); x1 = Math.max(x1, b.x + b.w); y1 = Math.max(y1, b.y + b.h); }
      const bw = x1 - x0, bh = y1 - y0;
      const boxFit = Math.min((rw - 2 * pad) / bw, (ch - 2 * pad) / bh);
      V.s = clamp(Math.max(V.s, Math.min(1, Math.max(0.65, boxFit))), 0.05, 3);
      V.tx = bw * V.s <= rw - 2 * pad ? (rw - bw * V.s) / 2 - x0 * V.s : pad - x0 * V.s;
      V.ty = bh * V.s <= ch - 2 * pad ? (ch - bh * V.s) / 2 - y0 * V.s : pad - y0 * V.s;
      apply();
    }
    function actual() { zoomCenter(1 / V.s); }
    const ptrs = new Map();
    let drag = null, pinch = null, swallow = false;
    const dist = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
    svg.addEventListener('pointerdown', ev => {
      if (ev.pointerType === 'mouse' && ev.button !== 0) return;
      swallow = false;
      ptrs.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
      if (ptrs.size === 1) drag = {id: ev.pointerId, x: ev.clientX, y: ev.clientY, tx: V.tx, ty: V.ty, moved: false};
      else if (ptrs.size === 2) { const [p, q] = [...ptrs.values()]; pinch = {d: Math.max(1, dist(p, q)), s: V.s}; drag = null; }
    });
    svg.addEventListener('pointermove', ev => {
      if (!ptrs.has(ev.pointerId)) return;
      ptrs.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
      if (pinch && ptrs.size === 2) {
        const [p, q] = [...ptrs.values()];
        const r = svg.getBoundingClientRect();
        zoomAt((p.x + q.x) / 2 - r.left, (p.y + q.y) / 2 - r.top, (pinch.s * dist(p, q) / pinch.d) / V.s);
        swallow = true;
        return;
      }
      if (!drag || ev.pointerId !== drag.id) return;
      const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
      if (!drag.moved && dx * dx + dy * dy > 16) { drag.moved = true; svg.setPointerCapture(ev.pointerId); svg.classList.add('panning'); }
      if (drag.moved) { V.tx = drag.tx + dx; V.ty = drag.ty + dy; apply(); }
    });
    const up = ev => {
      if (!ptrs.has(ev.pointerId)) return;
      ptrs.delete(ev.pointerId);
      if (drag && drag.moved) swallow = true;
      if (ptrs.size < 2) pinch = null;
      if (!ptrs.size) { drag = null; svg.classList.remove('panning'); }
    };
    svg.addEventListener('pointerup', up);
    svg.addEventListener('pointercancel', up);
    svg.addEventListener('click', ev => { if (swallow) { ev.stopPropagation(); ev.preventDefault(); } swallow = false; }, true);
    svg.addEventListener('wheel', ev => {
      ev.preventDefault();
      const r = svg.getBoundingClientRect();
      const k = ev.deltaMode === 1 ? 16 : 1;
      zoomAt(ev.clientX - r.left, ev.clientY - r.top, Math.exp(-ev.deltaY * k * (ev.ctrlKey ? 0.01 : 0.0015)));
    }, {passive: false});
    return {V, apply, fit, focus, zoomCenter, actual};
  }

  /* ---------------------------------------------------------------- agents table */
  const AG = {q: '', f: 'all', key: 'canon', dir: 1, all: false, scope: null};
  function agentCtx(s, n) {
    const anc = ancestors(s, n.id).map(id => s._.byId.get(id));
    const lane = anc.find(a => a.type === 'lane');
    const run = anc.find(a => a.type === 'run');
    if (lane) return nm(lane) + (run && run.round != null ? ' · r' + run.round : '');
    const cl = anc.find(a => a.type === 'cluster');
    if (anc.length && anc[0] && anc[0].type === 'agent') return 'child of ' + nm(anc[0]);
    if (cl) return nm(cl);
    return '';
  }
  function viewAgents(main, s) {
    const scope = s ? s.id : 'all';
    if (AG.scope !== scope) { AG.scope = scope; AG.all = false; }
    const rows = [];
    const sessions = s ? [s] : SESS.slice().sort(cmpKeys(x => [x.running ? 0 : 1, -(num(x.counts.agents) || 0), str(x.sid)]));
    let ci = 0;
    for (const ss of sessions) {
      for (const n of ss._.ordered) {
        if (n.type !== 'agent') continue;
        const cls = stc(n.status);
        const r = {n, s: ss, canon: ci++, cls, name: nm(n), sess: snm(ss), ctx: agentCtx(ss, n), phase: str(n.phase), type: str(n.agent_type), model: str(n.model),
          status: stWord(n), start: num(n.start_ms), dur: num(n.start_ms) != null && num(n.end_ms) != null ? n.end_ms - n.start_ms : null,
          tools: num(n.tools), errors: num(n.errors), tokens: num(n.tokens)};
        r.hay = [r.name, r.sess, r.ctx, r.phase, r.type, r.model, r.status, sb(n)].join(' ').toLowerCase();
        rows.push(r);
      }
    }
    const cRun = rows.filter(r => r.cls === 'running').length, cFault = rows.filter(r => r.cls === 'fault').length;
    const input = h('input', {type: 'search', placeholder: 'Search agents', 'aria-label': 'Search agents', autocomplete: 'off', spellcheck: 'false', value: AG.q});
    const chip = (id, label, n) => h('button', {type: 'button', class: 'fchip', 'aria-pressed': AG.f === id ? 'true' : 'false', onclick: () => { AG.f = id; AG.all = false; for (const b of chips.children) b.setAttribute('aria-pressed', b.dataset.f === AG.f ? 'true' : 'false'); draw(); }, 'data-f': id}, label + ' ' + fmtNum(n));
    const chips = h('div', {class: 'chips', role: 'group', 'aria-label': 'Status filter'}, chip('all', 'All', rows.length), chip('running', 'Running', cRun), chip('faults', 'Faults', cFault));
    const count = h('span', {class: 'tcount'});
    main.append(h('div', {class: 'toolbar'}, h('span', {class: 'gtitle', title: scopeName()}, scopeName() + ' · agents'), h('div', {class: 'tools'}, input, chips, count)));
    // fixed table layout, so every column stays inside the pane: numbers get fixed widths and come before the wide
    // text columns, which share the rest by weight; long text ends in an ellipsis (full text in the cell title)
    const cols = [['name', 'Agent', 'nm', 0, 3], ['status', 'Status', '', 96], ['dur', 'Duration', 'num', 84], ['tools', 'Tools', 'num', 62],
      ['errors', 'Errors', 'num', 68], ['tokens', 'Tokens', 'num', 84], ['start', 'Started', '', 108], ...(s ? [] : [['sess', 'Session', 'ctx', 0, 1.6]]),
      ['ctx', 'Lane · run', 'ctx', 0, s ? 2 : 1.9], ['phase', 'Phase', '', 0, 0.9], ['type', 'Type', '', 0, 1.4], ['model', 'Model', '', 0, 1.3]];
    const colEls = cols.map(() => h('col'));
    const colgroup = h('colgroup', {}, colEls);
    const thead = h('thead', {}, h('tr', {}, cols.map(([k, label, c]) => h('th', {class: c === 'num' ? 'num' : null, 'data-k': k, 'aria-sort': AG.key === k ? (AG.dir > 0 ? 'ascending' : 'descending') : null},
      h('button', {type: 'button', onclick: () => { if (AG.key === k) AG.dir = -AG.dir; else { AG.key = k; AG.dir = k === 'start' || c === 'num' ? -1 : 1; } for (const th of thead.querySelectorAll('th')) th.setAttribute('aria-sort', th.dataset.k === AG.key ? (AG.dir > 0 ? 'ascending' : 'descending') : 'none'); draw(); }}, label)))));
    const tbody = h('tbody');
    const table = h('table', {class: 'grid'}, colgroup, thead, tbody);
    const more = h('div', {class: 'more'});
    const wrap = h('div', {class: 'tablewrap'}, table, more);
    main.append(wrap);
    const SR = {running: 0, fault: 1, attention: 2, done: 3};
    function sortKey(r) {
      const k = AG.key;
      if (k === 'canon') return [0, r.canon];
      if (k === 'status') return [0, SR[r.cls], r.status];
      const v = r[k];
      return v == null || v === '' ? [1, 0] : [0, v];
    }
    function draw() {
      const q = AG.q.trim().toLowerCase();
      let list = rows.filter(r => (AG.f === 'all' || (AG.f === 'running' && r.cls === 'running') || (AG.f === 'faults' && r.cls === 'fault')) && (!q || r.hay.includes(q)));
      list = list.slice().sort((a, b) => {
        const ka = sortKey(a), kb = sortKey(b);
        if (ka[0] !== kb[0]) return ka[0] - kb[0];
        for (let i = 1; i < ka.length; i++) { const c = cmp(ka[i], kb[i]); if (c) return c * AG.dir; }
        return a.canon - b.canon;
      });
      const shown = AG.all ? list : list.slice(0, TABLE_CAP);
      ROWEL = new Map();
      tbody.replaceChildren(...shown.map(r => {
        const tr = h('tr', {'data-id': r.n.id, tabindex: '0', title: sb(r.n) || null, 'aria-selected': ST.u === r.n.id ? 'true' : 'false',
          onclick: () => go({u: r.n.id}), onkeydown: ev => { if (ev.key === 'Enter') go({u: r.n.id}); }},
        h('td', {class: 'nm', title: r.name || null}, r.name), h('td', {title: r.status}, statusEl(r.cls, r.status)), h('td', {class: 'num'}, fmtDur(r.n.start_ms, r.n.end_ms)),
        h('td', {class: 'num'}, fmtNum(r.tools)), h('td', {class: 'num' + (r.errors ? ' bad' : '')}, fmtNum(r.errors)), h('td', {class: 'num'}, fmtNum(r.tokens)),
        h('td', {}, fmtTime(r.start, true)), s ? null : h('td', {class: 'ctx', title: r.sess || null}, r.sess), h('td', {class: 'ctx', title: r.ctx || null}, r.ctx),
        h('td', {title: r.phase || null}, r.phase), h('td', {title: r.type || null}, r.type), h('td', {title: r.model || null}, r.model));
        ROWEL.set(r.n.id, tr);
        return tr;
      }));
      count.textContent = list.length > shown.length ? 'Showing ' + fmtNum(shown.length) + ' of ' + fmtNum(list.length) : fmtNum(list.length) + (list.length === 1 ? ' agent' : ' agents');
      more.replaceChildren();
      if (!list.length) more.append(empty(rows.length ? 'No agent matches the search and filter.' : 'This scope has no agents.'));
      else if (list.length > shown.length) more.append(h('button', {type: 'button', class: 'btn', onclick: () => { AG.all = true; draw(); }}, 'Show all ' + fmtNum(list.length)));
      SELECTED = [];
      markSelected();
    }
    input.addEventListener('input', () => { AG.q = input.value; AG.all = false; draw(); });
    draw();
    // sized once the rows (and so any scrollbar) are in place
    const tw = table.clientWidth || 1170;
    const fixed = cols.reduce((t, c) => t + c[3], 0), weight = cols.reduce((t, c) => t + (c[4] || 0), 0);
    cols.forEach((c, i) => colEls[i].setAttribute('style', 'width:' + (c[3] ? c[3] + 'px' : (Math.max(40, tw - fixed - 2) * c[4] / weight / tw * 100).toFixed(2) + '%')));
  }

  function markSelected() {
    for (const el of SELECTED) { el.classList.remove('sel'); if (el.tagName === 'TR') el.setAttribute('aria-selected', 'false'); }
    SELECTED = [];
    if (!ST || !ST.u) return;
    let g = GRAPH && GRAPH.nodeEl.get(ST.u);
    if (!g && GRAPH && GRAPH.repOf) g = GRAPH.nodeEl.get(GRAPH.repOf(ST.u));
    if (g) { g.classList.add('sel'); SELECTED.push(g); }
    const tr = ROWEL.get(ST.u);
    if (tr) { tr.setAttribute('aria-selected', 'true'); SELECTED.push(tr); }
  }

  /* ---------------------------------------------------------------- drawer */
  function renderCard() {
    const card = $('card');
    const r = lookupIn(ST, ST.u);
    if (!r) { card.classList.remove('open'); card.setAttribute('aria-hidden', 'true'); card.replaceChildren(); return; }
    card.classList.add('open');
    card.removeAttribute('aria-hidden');
    let body;
    if (r.kind === 'node') body = nodeCard(r.n, r.s);
    else if (r.kind === 'fleet') body = fleetCard(r.f);
    else if (r.kind === 'session') body = sessionCard(r.s, true);
    else if (r.kind === 'file') body = fileCard(r.f, r.scope);
    else body = moreCard();
    card.replaceChildren(h('button', {type: 'button', class: 'btn close', 'aria-label': 'Close details', title: 'Close (Esc)', onclick: () => go({u: ''})}, '×'), body);
    card.scrollTop = 0;
  }
  function kv(rows) {
    const d = h('div', {class: 'kv'});
    for (const [k, v, mono] of rows) {
      if (v == null || v === '' || (Array.isArray(v) && !v.length)) continue;
      d.append(h('div', {}, k), h('div', {class: mono ? 'mono' : null}, v));
    }
    return d;
  }
  function section(title, body) { return body ? [h('h3', {}, title), body] : null; }
  function badge(text, cls) { return h('span', {class: 'badge' + (cls ? ' ' + cls : '')}, text); }
  function linkList(items, cap) {
    if (!items.length) return null;
    const ul = h('ul', {class: 'links'});
    for (const it of items.slice(0, cap)) ul.append(h('li', {}, it.pre ? h('span', {class: 'k'}, it.pre) : null, h('button', {type: 'button', class: 'lnk', title: it.label, onclick: it.go}, it.label), it.post ? h('span', {class: 'k'}, it.post) : null));
    if (items.length > cap) ul.append(h('li', {class: 'muted'}, '+' + (items.length - cap) + ' more'));
    return ul;
  }
  function neighbours(s, n, dir) {
    // edges that cross the border of n's subtree, grouped by the node on the other side
    const inside = new Set([n.id, ...descendants(s, n.id)]);
    const agg = new Map();
    for (const e of s._.edges) {
      const a = inside.has(e.from), b = inside.has(e.to);
      if (dir === 'up' ? (b && !a) : (a && !b)) {
        const other = dir === 'up' ? e.from : e.to;
        let x = agg.get(other);
        if (!x) { x = {id: other, kinds: new Map()}; agg.set(other, x); }
        x.kinds.set(str(e.kind), (x.kinds.get(str(e.kind)) || 0) + (num(e.count) > 0 ? e.count : 1));
      }
    }
    return [...agg.values()].sort((p, q) => s._.rank.get(p.id) - s._.rank.get(q.id)).map(x => {
      const o = s._.byId.get(x.id);
      const kinds = [...x.kinds].sort((p, q) => cmp(p[0], q[0])).map(([k, c]) => ((dir === 'up' ? UP_WORD : DOWN_WORD)[k] || k) + (c > 1 ? ' ×' + c : '')).join(', ');
      return {label: nodeLabel(s, o), pre: dir === 'up' ? '←' : '→', post: kinds, go: () => reveal(s, x.id)};
    });
  }
  function kidsWord(kids) {
    const t = new Set(kids.map(k => k.type));
    const W = {run: 'Runs', agent: 'Agents', phase: 'Phase groups', lane: 'Lanes', cluster: 'Agent groups'};
    return t.size === 1 && W[kids[0].type] ? W[kids[0].type] : 'Contents';
  }
  function nodeLabel(s, o, bare) {
    if (o.type === 'run') return runLine(s, o) + (bare ? '' : ' · ' + nm(s._.byId.get(s._.parent.get(o.id))));
    if (o.type === 'phase') return phaseLine(s, o);
    return nm(o);
  }
  function nodeCard(n, s) {
    const out = [];
    const cls = stc(n.status);
    const title = n.type === 'run' ? runLine(s, n) : (n.type === 'phase' ? phaseLine(s, n) : nm(n));
    out.push(h('h2', {}, title));
    const sub = n.type === 'phase' ? verdictLine(s, n) : sb(n);
    if (sub) out.push(h('div', {class: 'subt'}, sub));
    out.push(h('div', {class: 'badges'}, badge(TYPE_WORD[n.type] || str(n.type)), h('span', {class: 'badge'}, statusEl(cls, stWord(n))), badge(n.id, 'mono')));
    const acts = [];
    const inGraph = ST.t === 'deps' && ST.s === s.id;
    if (hasKids(s, n.id) && inGraph) acts.push(h('button', {type: 'button', class: 'btn', onclick: () => toggleExpand(s, n.id, false)}, ST.x.includes(n.id) ? 'Collapse' : 'Expand'));
    if (!inGraph) acts.push(h('button', {type: 'button', class: 'btn', onclick: () => { const X = new Set(ST.s === s.id ? ST.x : []); for (const a of ancestors(s, n.id)) X.add(a); ANCHOR = {id: n.id, center: true}; go({t: 'deps', s: s.id, x: byRank(s, [...X]), u: n.id}); }}, 'Show in graph'));
    if (acts.length) out.push(h('div', {class: 'acts'}, acts));
    const path = ancestors(s, n.id).reverse().map(id => s._.byId.get(id));
    out.push(kv([
      ['Session', snm(s)],
      ['Inside', path.length ? path.map((p, i) => [i ? ' › ' : '', h('button', {type: 'button', class: 'lnk', onclick: () => reveal(s, p.id)}, nodeLabel(s, p, true))]) : null],
      ['Started', fmtTime(n.start_ms)], ['Ended', fmtTime(n.end_ms)], ['Duration', fmtDur(n.start_ms, n.end_ms)],
      ['Agent type', str(n.agent_type)], ['Model', str(n.model)], ['Phase', str(n.phase)], ['Round', n.round != null ? str(n.round) : ''],
      ['Workflow', af(n, 'workflow')], ['Repo', af(n, 'repo')], ['Branch', af(n, 'branch')], ['Base', fx(n.base), true],
      ['Worktree', fx(n.worktree), true], ['Run id', fx(n.run_id), true], ['Agent id', fx(n.agent_id), true],
      ['Agents inside', hasKids(s, n.id) ? fmtNum(s._.agentCount.get(n.id) || 0) : ''],
      ['Tool calls', fmtNum(n.tools)], ['Tool errors', fmtNum(n.errors)], ['Tokens', fmtNum(n.tokens)], ['Verdict', vd(n.verdict)],
    ]));
    out.push(section('Upstream', linkList(neighbours(s, n, 'up'), 60) || h('div', {class: 'muted'}, 'Nothing points here.')));
    out.push(section('Downstream', linkList(neighbours(s, n, 'down'), 60) || h('div', {class: 'muted'}, 'Nothing follows from here.')));
    if (n.type === 'run' || n.type === 'phase' || n.type === 'lane') {
      const vh = verdictHist(s, n);
      if (vh.list.length || vh.other) out.push(section('Verdicts', h('div', {class: 'vh'}, vh.list.map(([k, v]) => h('span', {}, v + ' ' + k)), vh.other ? h('span', {}, vh.other + ' other') : null)));
    }
    const kids = s._.kids.get(n.id) || [];
    if (kids.length) out.push(section(kidsWord(kids) + ' (' + kids.length + ')', linkList(kids.map(k => ({label: nodeLabel(s, k, true), post: stWord(k), go: () => reveal(s, k.id)})), 80)));
    if (n.type === 'main') out.push(sessionCard(s, false));
    return h('div', {}, out);
  }
  function sessionCard(s, full) {
    const out = [];
    if (full) {
      out.push(h('h2', {}, snm(s)));
      out.push(h('div', {class: 'badges'}, badge(s.kind === 'workflow' ? 'workflow session' : 'agent session'), h('span', {class: 'badge'}, statusEl(stateCls(s), stateWord(s))), badge(s.id, 'mono')));
      if (ST.s !== s.id || ST.t !== 'deps') out.push(h('div', {class: 'acts'}, h('button', {type: 'button', class: 'btn', onclick: () => go({t: 'deps', s: s.id, x: [], u: ''})}, 'Open session')));
    } else out.push(h('h3', {}, 'Session'));
    const c = s.counts;
    out.push(kv([
      ['Name', full ? '' : snm(s)], ['Session id', fx(s.sid), true], ['State', stateWord(s)], ['Process', s.running ? 'running' : 'ended'], ['Model', str(s.model)],
      ['Started', fmtTime(s.started_ms)], ['Directory', fx(s.cwd), true],
      ['Agents', fmtNum(c.agents)], ['Running agents', fmtNum(c.running)], ['Faults', fmtNum(c.faults)], ['Runs', fmtNum(c.runs)], ['Lanes', fmtNum(c.lanes)], ['Tokens', fmtNum(c.tokens)],
    ]));
    if (!ANON && s.mrs.length) {
      out.push(h('h3', {}, 'Merge requests'));
      out.push(h('div', {}, s.mrs.map(m => {
        const label = str(m.repo) + ' !' + str(m.n);
        const url = str(m.url);
        return /^https:\/\//.test(url) ? h('a', {class: 'mr', href: url, target: '_blank', rel: 'noopener noreferrer', title: url}, label) : h('span', {class: 'mr'}, label);
      })));
    }
    return h('div', {}, out);
  }
  function fleetCard(f) {
    const out = [h('h2', {}, fnm(f))];
    out.push(h('div', {class: 'badges'}, badge(str(f.tool) || 'session'), h('span', {class: 'badge'}, statusEl(stateCls(f), stateWord(f))), badge(f.id, 'mono')));
    const s = f.session != null ? SESS_BY_ID.get(f.session) : null;
    if (s) out.push(h('div', {class: 'acts'}, h('button', {type: 'button', class: 'btn', onclick: () => go({t: 'deps', s: s.id, x: [], u: ''})}, 'Open session')));
    out.push(kv([['Tool', str(f.tool)], ['State', stateWord(f)], ['Process', f.running ? 'running' : 'ended'], ['Model', str(f.model)], ['Started', fmtTime(f.started_ms)],
      ['Directory', fx(f.cwd), true], ['Live helpers', fmtNum(f.helpers)]]));
    const lst = dir => FLEET.edges.filter(e => (dir === 'up' ? e.to : e.from) === f.id).map(e => {
      const o = FLEET_BY_ID.get(dir === 'up' ? e.from : e.to);
      const W = dir === 'up' ? UP_WORD : DOWN_WORD;
      const k = e.kind === 'message' ? W.message + (num(e.count) > 1 ? ' ×' + e.count : '') + (num(e.steer) ? ', ' + e.steer + ' steer' : '') : W.started;
      return {label: fnm(o), pre: dir === 'up' ? '←' : '→', post: k, go: () => go({u: o.id})};
    });
    out.push(section('Upstream', linkList(lst('up'), 60)));
    out.push(section('Downstream', linkList(lst('down'), 60)));
    if (s) out.push(sessionCard(s, false));
    return h('div', {}, out);
  }
  function unitLabel(scope, id) {
    if (!scope) { const s = SESS_BY_ID.get(id); return s ? snm(s) : str(id); }
    const n = scope._.byId.get(id);
    return n ? nm(n) : str(id);
  }
  function fileCard(f, scope) {
    const out = [h('h2', {}, fileName(f))];
    const d = fileDir(f);
    if (d) out.push(h('div', {class: 'subt'}, d));
    out.push(h('div', {class: 'badges'}, badge('file'), badge(f.id, 'mono')));
    out.push(kv([['Repo', ANON ? str(f.repo_alias) : str(f.repo)], ['Path', ANON ? str(f.alias) : str(f.path), true], ['Edits', fmtNum(f.edits)], ['Units', fmtNum(f.units.length)]]));
    out.push(section((scope ? 'Edited by' : 'Edited in sessions') + ' (' + f.units.length + ')', linkList(f.units.map(u => ({label: unitLabel(scope, u), go: () => (scope ? reveal(scope, u) : go({u}))})), 80)));
    out.push(h('p', {class: 'muted', style: 'margin-top:12px;font-size:12.5px'}, 'Seen through Edit/Write/NotebookEdit only; Bash edits are not visible.'));
    return h('div', {}, out);
  }
  function moreCard() {
    const s = curSession();
    const F = s ? s.files : FILES_ALL;
    const rest = F.files.slice(FILES_SHOWN);
    const total = Math.max(F.total, F.files.length);
    const out = [h('h2', {}, (total - FILES_SHOWN) + ' more shared files')];
    out.push(h('div', {class: 'subt'}, 'Files beyond the ' + FILES_SHOWN + ' drawn, most shared first' + (total > F.files.length ? '; the data holds the first ' + F.files.length + '.' : '.')));
    out.push(linkList(rest.map(f => ({label: fileFull(f), post: f.units.length + ' units', go: () => go({u: f.id})})), 300));
    return h('div', {}, out);
  }

  async function fetchLive(manual) {
    if (!LIVE_API || LIVE_BUSY) return;
    LIVE_BUSY = true;
    const ref = $('refresh');
    const auth = $('auth');
    const aerr = $('autherr');
    if (ref && manual) ref.textContent = 'Refreshing…';
    try {
      const r = await fetch(LIVE_API, {headers: {'Authorization': 'Bearer ' + LIVE_TOKEN}, cache: 'no-store'});
      if (r.status === 401) {
        AUTH_FAILED = true;
        if (auth) auth.hidden = false;
        if (aerr) aerr.textContent = LIVE_TOKEN ? 'Token rejected.' : '';
        if (!DATA) $('main').replaceChildren(empty('Bearer token required.', 'Enter the flakelab web token above to load live session data.'));
        return;
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const raw = await r.text();
      const doc = JSON.parse(raw);
      if (!doc || typeof doc !== 'object' || Array.isArray(doc)) throw new Error('invalid payload');
      AUTH_FAILED = false;
      if (auth) auth.hidden = true;
      if (aerr) aerr.textContent = '';
      if (raw !== LIVE_RAW) {
        LIVE_RAW = raw;
        loadData(doc);
        render();
      }
    } catch (err) {
      $('hsnap').textContent = 'Refresh failed: ' + err.message;
      if (!DATA) $('main').replaceChildren(empty('Could not load live agent data.', err.message));
    } finally {
      LIVE_BUSY = false;
      if (ref) ref.textContent = 'Refresh';
    }
  }

  /* ---------------------------------------------------------------- start */
  document.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || !ST || !ST.u) return;
    const t = ev.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    go({u: ''});
  });
  const dataEl = $('herdr-data');
  const rawEmbedded = dataEl ? dataEl.textContent.trim() : '';
  let embedded = null;
  if (rawEmbedded) { try { embedded = JSON.parse(rawEmbedded); } catch (err) { embedded = null; } }
  if (embedded && typeof embedded === 'object' && !Array.isArray(embedded)) {
    loadData(embedded);
    buildHeader();
    window.addEventListener('hashchange', render);
    render();
  } else if (dataEl && dataEl.dataset && dataEl.dataset.api) {
    LIVE_API = dataEl.dataset.api;
    try { LIVE_TOKEN = localStorage.getItem('flakelab.token') || ''; } catch (err) { LIVE_TOKEN = ''; }
    const auth = $('auth');
    if (auth) {
      auth.addEventListener('submit', ev => {
        ev.preventDefault();
        LIVE_TOKEN = ($('token').value || '').trim();
        AUTH_FAILED = false;
        try { localStorage.setItem('flakelab.token', LIVE_TOKEN); } catch (err) {}
        fetchLive(true);
      });
    }
    buildHeader();
    window.addEventListener('hashchange', () => { if (DATA) render(); });
    fetchLive(true);
    setInterval(() => { if (!document.hidden && !AUTH_FAILED && (DATA || LIVE_TOKEN)) fetchLive(false); }, 15000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden && !AUTH_FAILED && (DATA || LIVE_TOKEN)) fetchLive(false); });
  } else {
    $('main').append(empty('The embedded data could not be read.', 'Rebuild the page or open it via flakelab web.'));
  }
})();
