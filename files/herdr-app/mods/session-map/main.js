// Session Map: every agent session on this box (Claude Code, Codex, agy), in Herdr or not, and
// who started which. One board per lead with the lanes it started as a tree under it, also when
// the lead runs outside Herdr (Windows Terminal, tmux); sessions nobody started share one board.
// A lane's row counts the messages its starter sent it (flakelab sessions --send/--steer), and
// its in-process helpers hang under it as pills.
//
// Data: `flakelab sessions --map --json` (read-only: the Herdr save, the core's terminals, tmux
// window marks and /proc), every 10 s while the window shows, run through exec (in the Windows
// app's WSL mode it runs in WSL; no paths are passed). Herdr terminals take their live status
// from terminals() between reads. No network.
//
// Built on Agent Map by jenthous (MIT, see LICENSE.agent-map): its tree lines, status marks,
// rows and pills, screen peek and keyboard navigation. Its update check, computer boards,
// drag layout and translations are left out.
import { View, div, svg } from "gpui-kit";
import { v_flex, h_flex, InputState, Input } from "gpui-base";
import { exec, hc, theme, props, closeOverlay, terminals, panes, run, settings, focused, checking, window as hostWindow } from "herdr";

const POLL_MS = 10000;
const PEEK_MS = 15000;
const ICONS = "mods/session-map/icons";
const RANK = { blocked: 5, error: 5, working: 4, done: 3, idle: 2, unknown: 1, saved: 1, ended: 0 };
const LINES = ["#5e6ad2", "#3d7ea6", "#2f8a80", "#5f8a5b", "#b0873e", "#b0634b", "#b05a78", "#7d62a8", "#64748b"];
const KEYS = [["↑↓", "move"], ["←→", "board"], ["⏎", "go"], ["/", "find"], ["r", "read again"], ["esc", "close"]];

const stop = (_e, cx) => cx.stop_propagation();
const alpha = (c, a) => String(c).slice(0, 7) + a;
const lower = (s) => String(s ?? "").toLowerCase();
const ago = (s) => {
  if (!s) return "";
  const m = Math.max(0, Math.floor((Date.now() / 1000 - s) / 60));
  return m < 1 ? "<1m" : m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`;
};
const hostLabel = (h) => !h ? "" : h.kind === "herdr" ? h.terminal : h.kind === "tmux" ? `tmux ${h.window ?? ""}`.trim()
  : h.kind === "windows" ? "Windows" : "terminal";
const hostLong = (h) => !h ? "not running" : h.kind === "herdr" ? `Herdr ${h.terminal}${h.where ? ` · ${h.where}` : ""}`
  : h.kind === "tmux" ? `tmux ${h.session ?? ""} · ${h.window ?? ""}` : h.kind === "windows"
    ? "outside Herdr: a WSL shell opened from Windows (Windows Terminal)" : "outside Herdr and tmux";
const statusWord = (s) => ({ blocked: "needs you", error: "error", working: "working", done: "done", idle: "idle",
  saved: "saved, no terminal", ended: "not running", unknown: "running" })[s] ?? s ?? "";

// The last lines of a screen worth reading: an agent's input box and status lines (under a
// ──── rule near the bottom) and blank lines left out (Agent Map's lastLines).
function lastLines(text, n = 8) {
  let lines = String(text ?? "").split("\n").map((l) => l.replace(/\s+$/, ""));
  const tail = Math.max(0, lines.length - 14);
  const rule = lines.findIndex((l, i) => i >= tail && /^\s*[─━]{10,}/.test(l));
  if (rule > 0) lines = lines.slice(0, rule);
  return lines.filter((l) => l.trim()).slice(-n).map((l) => l.replace(/^\s{8,}/, "  "))
    .map((l) => (l.length > 110 ? l.slice(0, 109) + "…" : l)).join("\n");
}

export default class SessionMap extends View {
  init(_props, cx) {
    this.data = null; // the last answer of flakelab sessions --map --json
    this.error = null; // why there is none
    this.readAt = 0;
    this.query = "";
    this.hereAddr = focused()?.terminal ?? null;
    this.sel = null; // id of the selected node; the panel shows it
    this.hover = null; // id under the pointer; the panel shows it first
    this.kb = false; // the arrows were used: the selection is marked
    this.nav = []; // rows in reading order, rebuilt by render: { key, board, node }
    this.peeks = new Map(); // terminal -> { at, text, busy }
    this.width = 0;
    this.search = InputState.new({});
    this.search.on("change", (_e, cx) => { this.query = this.search.value(); cx.notify(); });
    this.search.on("submit", (_e, cx) => { this.go(this.current()?.node); cx.notify(); });
    this.handle = cx.focus_handle();
    this.handle.focus();
    this.load(cx);
    // Statuses of Herdr terminals are live; who started which and the outside sessions are read.
    cx.timer.every(POLL_MS, (cx) => { if (hostWindow()?.visible !== false) this.load(cx); });
  }

  load(cx) {
    if (this.loading || checking()) return;
    this.loading = true;
    cx.spawn(async (cx) => {
      try {
        const r = await exec("flakelab", ["sessions", "--map", "--json"], { timeout: 20000 });
        if (r.code !== 0) throw new Error((r.stderr || r.stdout || `exit ${r.code}`).trim().split("\n").pop());
        const value = JSON.parse(r.stdout);
        if (!Array.isArray(value?.nodes) || !Array.isArray(value?.edges)) throw new Error("unexpected answer");
        this.data = value;
        this.error = null;
      } catch (e) {
        this.error = String(e?.message ?? e);
      }
      this.readAt = Date.now();
      this.loading = false;
      cx.notify();
    });
  }

  // ---------- the model ----------

  // id -> node with its starter, the sessions it started, the messages it got and its helpers.
  model() {
    const nodes = new Map();
    if (!this.data) return nodes;
    const live = new Map(terminals().map((k) => [k.address, k]));
    const shown = new Set(panes().map((p) => p.terminal).filter(Boolean));
    for (const n of this.data.nodes) {
      const addr = n.host?.kind === "herdr" ? n.host.terminal : null;
      const k = addr ? live.get(addr) : null;
      const status = !k ? n.status : k.state && k.state !== "live" ? "ended" : (k.status || n.status);
      const helpers = k?.records && typeof k.records === "object"
        ? Object.entries(k.records).map(([id, r]) => ({ id, title: r?.title, status: r?.state }))
        : n.helpers ?? [];
      nodes.set(n.id, { ...n, addr, status, helpers, inPane: Boolean(addr && shown.has(addr)), kids: [], msgs: [], starter: null });
    }
    for (const e of this.data.edges) {
      const a = nodes.get(e.from), b = nodes.get(e.to);
      if (!a || !b || a === b) continue;
      if (e.kind === "started" && !b.starter) { b.starter = a; a.kids.push(b); }
      else if (e.kind === "message") b.msgs.push({ from: a, count: e.count ?? 0, steer: e.steer ?? 0, last: e.last });
    }
    return nodes;
  }

  // Most urgent status in a node's tree; the boards sort by it.
  rank(n, seen = new Set()) {
    if (seen.has(n)) return 0;
    seen.add(n);
    return Math.max(RANK[n.status] ?? 1, ...n.kids.map((k) => this.rank(k, seen)));
  }

  matches(n, q) {
    return [n.name, n.tool, n.session, n.cwd, hostLabel(n.host), n.host?.where, ...(n.helpers ?? []).map((h) => h.title)]
      .some((v) => lower(v).includes(q));
  }

  // With a search: a node shows when it or something under it matches.
  visible(n, q, memo) {
    if (!q) return true;
    if (memo.has(n.id)) return memo.get(n.id);
    memo.set(n.id, false);
    const v = this.matches(n, q) || n.kids.some((k) => this.visible(k, q, memo));
    memo.set(n.id, v);
    return v;
  }

  boards(nodes, q) {
    const memo = new Map();
    const roots = [...nodes.values()].filter((n) => !n.starter);
    // Starters that name each other in a ring have no root: the first of a ring heads its board.
    const reached = new Set(roots.flatMap((n) => this.tree(n)));
    for (const n of nodes.values()) {
      if (reached.has(n)) continue;
      roots.push(n);
      for (const x of this.tree(n)) reached.add(x);
    }
    const order = (a, b) => this.rank(b) - this.rank(a) || lower(a.name).localeCompare(lower(b.name));
    const leads = roots.filter((n) => n.kids.length && this.visible(n, q, memo)).sort(order);
    const alone = roots.filter((n) => !n.kids.length && this.visible(n, q, memo)).sort(order);
    return { leads, alone, memo };
  }

  // ---------- going there ----------

  go(n) {
    if (!n?.addr) return; // outside Herdr: nothing to show here; the panel says where it runs
    run(n.inPane ? "agent.focus" : "terminal.peek", { terminal: n.addr });
    if (props()?.overlay) closeOverlay(props().overlay);
  }

  current() { return this.nav.find((r) => r.key === this.sel) ?? null; }

  peek(addr, cx) {
    const p = this.peeks.get(addr);
    if (!addr || (p && Date.now() - p.at < PEEK_MS) || p?.busy || checking()) return;
    this.peeks.set(addr, { ...(p ?? { text: "" }), busy: true, at: p?.at ?? 0 });
    cx.spawn(async (cx) => {
      let text = p?.text ?? "";
      try { const r = await hc(["read", addr, "--json"]); if (r.code === 0) text = lastLines(JSON.parse(r.stdout).text); } catch {}
      this.peeks.set(addr, { at: Date.now(), text, busy: false });
      cx.notify();
    });
  }

  key(e, cx) {
    const typing = !this.handle.is_focused();
    const k = e.key;
    if (k === "escape") {
      if (this.query) { this.search.set_value(""); this.query = ""; this.handle.focus(); }
      else if (typing) this.handle.focus();
      else if (props()?.overlay) closeOverlay(props().overlay);
    } else if (k === "up" || k === "down") {
      const n = this.nav.length;
      if (!n) return;
      const i = this.nav.findIndex((r) => r.key === this.sel);
      this.kb = true;
      this.sel = this.nav[i < 0 ? 0 : (i + (k === "down" ? 1 : -1) + n) % n].key;
      this.hover = null;
      this.peek(this.current()?.node.addr, cx);
    } else if (k === "left" || k === "right") {
      if (typing) return;
      const boards = [...new Set(this.nav.map((r) => r.board))];
      if (!boards.length) return;
      const bi = boards.indexOf(this.current()?.board);
      const next = boards[(bi + (k === "right" ? 1 : -1) + boards.length) % boards.length];
      this.kb = true;
      this.sel = this.nav.find((r) => r.board === next)?.key ?? this.sel;
      this.hover = null;
      this.peek(this.current()?.node.addr, cx);
    } else if (k === "enter") {
      if (typing) return;
      this.go(this.current()?.node);
    } else if (typing || e.modifiers?.platform || e.modifiers?.control) {
      return;
    } else if (k === "/") {
      this.search.focus();
    } else if (k === "r") {
      this.load(cx);
    } else return;
    cx.stop_propagation();
    cx.notify();
  }

  // ---------- drawing ----------

  render() {
    const t = theme();
    const nodes = this.model();
    const q = lower(this.query.trim());
    const { leads, alone, memo } = this.boards(nodes, q);
    this.nav = [];
    const drawn = leads.map((n, bi) => this.board(t, n, bi, q, memo));
    if (alone.length) drawn.push(this.aloneBoard(t, alone, drawn.length));
    if (this.sel && !this.nav.some((r) => r.key === this.sel)) this.sel = null;
    // Columns from the width the window gives the boards (about three quarters of it).
    const zoom = Number(settings().zoom) || 1;
    const cols = Math.max(1, Math.min(4, Math.floor((this.width / zoom) * 0.75 / 400) || 1));
    const placed = Array.from({ length: cols }, () => ({ weight: 0, items: [] }));
    for (const d of drawn) {
      const c = placed.reduce((a, b) => (b.weight < a.weight ? b : a));
      c.items.push(d.el);
      c.weight += d.weight;
    }
    const all = [...nodes.values()];
    const count = (pred) => all.filter(pred).length;
    const summary = `${count((n) => n.status !== "ended")} sessions · ${count((n) => n.status === "working")} working · `
      + `${count((n) => n.status === "blocked" || n.status === "error")} waiting · `
      + `${count((n) => n.host && n.host.kind !== "herdr")} outside Herdr`;
    let body;
    if (!this.data) {
      body = this.empty(t, this.error
        ? `The map comes from flakelab sessions --map --json, which did not answer here: ${this.error}`
        : "Reading the sessions…");
    } else if (!all.length) body = this.empty(t, "No agent sessions are running.");
    else if (!drawn.length) body = this.empty(t, "Nothing matches.");
    else {
      body = h_flex().items_start().gap(12).p(14)
        .children(placed.map((c) => v_flex().flex_1().min_w(0).gap(12).children(c.items)));
    }
    const shownId = this.hover ?? this.sel ?? (this.hereAddr ? all.find((n) => n.addr === this.hereAddr)?.id : null);
    return v_flex().id("session-map").size_full().min_h(0).track_focus(this.handle)
      .on_size_change((size, cx) => { if (Math.abs(size.width - this.width) > 1) { this.width = size.width; cx.notify(); } })
      .bg(t.popover).text_color(t.foreground).text_size(12.5)
      .on_key_down((e, cx) => this.key(e, cx))
      .child(this.header(t, summary))
      .child(h_flex().flex_1().min_h(0)
        .child(div().id("sm-scroll").flex_1().flex_grow(3).min_w(0).overflow_y_scrollbar().child(body))
        .child(this.panel(t, shownId ? nodes.get(shownId) : null)))
      .child(h_flex().h(30).flex_none().px(16).gap(14).items_center().border_t(1).border_color(t.border).text_size(11).text_color(t.dim)
        .children(KEYS.map(([k, v]) => h_flex().gap(5).items_center().child(this.kbd(t, k)).child(v)))
        .child(div().flex_1())
        .child(this.error && this.data ? div().text_color(t.blocked).truncate().child(`last read failed: ${this.error}`)
          : div().child(this.loading ? "reading…" : this.readAt ? `read ${ago(this.readAt / 1000)} ago` : "")));
  }

  empty(t, text) { return div().p(16).text_color(t.dim).child(text); }

  kbd(t, k) { return div().px(4).rounded(4).border_1().border_color(t.border).text_size(10.5).text_color(t.muted).child(k); }

  header(t, summary) {
    const overlay = props()?.overlay;
    return h_flex().h(46).flex_none().px(16).gap(10).items_center().border_b(1).border_color(t.border)
      .child(div().flex_none().text_size(14).font_semibold().child("Session map"))
      .child(div().min_w(0).truncate().text_size(11.5).text_color(t.dim).child(summary))
      .child(div().flex_1())
      .child(h_flex().id("sm-find").flex_1().max_w(320).h(26).px(8).gap(6).items_center().rounded(7).border_1()
        .border_color(this.query ? t.accent : t.border).bg(t.background).on_mouse_down("left", stop)
        .child(div().relative().flex_1().min_w(0)
          .child(Input.new(this.search).w_full().h(22).items_center().text_size(12))
          .when(!this.query, (el) => el.child(div().absolute().left(0).top(3).w_full().truncate().text_size(12).text_color(t.dim).child("Find a session"))))
        .child(this.kbd(t, "/")))
      .child(div().id("sm-reload").px(8).h(22).flex().items_center().rounded(6).border_1().border_color(t.border)
        .text_size(11.5).text_color(t.muted).cursor_pointer().hover((s) => s.bg(t.hover))
        .on_mouse_down("left", stop).on_click((_e, cx) => { this.load(cx); cx.notify(); }).child("Read again"))
      .when(Boolean(overlay), (el) => el.child(div().id("sm-close").size(26).flex().items_center().justify_center().rounded(6)
        .text_color(t.dim).cursor_pointer().hover((s) => s.bg(t.hover).text_color(t.foreground)).on_mouse_down("left", stop)
        .on_click(() => closeOverlay(overlay)).child("×")));
  }

  statusColor(t, s) {
    return s === "blocked" || s === "error" ? t.blocked : s === "working" ? t.working : s === "done" ? t.done : null;
  }

  // As Herdr marks them: working spins, waiting a red dot, done a check, idle an empty ring;
  // running without a status a small dot, ended or only saved a dashed ring.
  dot(t, s, size = 14) {
    const slot = div().size(size).flex_none().flex().items_center().justify_center();
    if (s === "working") return slot.child(svg(`${ICONS}/spinner.svg`).size(size - 3).text_color(t.working).spin(900));
    if (s === "blocked" || s === "error") return slot.child(div().size(7).rounded(4).bg(t.blocked));
    if (s === "done") return slot.child(svg(`${ICONS}/check.svg`).size(size - 2).text_color(t.done));
    if (s === "unknown") return slot.child(div().size(6).rounded(3).bg(t.muted));
    if (s === "ended" || s === "saved") return slot.child(div().size(7).rounded(4).border_1().border_dashed().border_color(t.dim));
    return slot.child(div().size(7).rounded(4).border(1.5).border_color(t.idle ?? t.dim));
  }

  counts(t, list) {
    const n = { blocked: 0, working: 0, done: 0, idle: 0 };
    for (const x of list) {
      const s = x.status === "error" ? "blocked" : x.status;
      if (n[s] != null) n[s]++;
    }
    const one = (s, v) => h_flex().gap(2).items_center().child(this.dot(t, s, 12)).child(String(v));
    return h_flex().gap(6).items_center().text_size(10.5).text_color(t.dim)
      .when(n.blocked > 0, (el) => el.child(one("blocked", n.blocked)))
      .when(n.working > 0, (el) => el.child(one("working", n.working)))
      .when(n.done > 0, (el) => el.child(one("done", n.done)))
      .when(n.idle > 0, (el) => el.child(one("idle", n.idle)));
  }

  tree(n, seen = new Set()) {
    if (seen.has(n)) return [];
    seen.add(n);
    return [n, ...n.kids.flatMap((k) => this.tree(k, seen))];
  }

  // A lead: its row as the board's head, then the helpers it runs in its own process and the
  // sessions it started, as a tree.
  board(t, root, bi, q, memo) {
    const color = LINES[bi % LINES.length];
    this.lineColor = color;
    const all = this.tree(root);
    const kids = root.kids.filter((k) => this.visible(k, q, memo));
    const el = v_flex().rounded(10).border_1().bg(t.background)
      .border_color(all.some((x) => x.status === "blocked" || x.status === "error") ? alpha(t.blocked, "99") : t.border)
      .child(h_flex().h(40).px(8).gap(8).items_center().border_b(1).border_color(t.border)
        .child(div().size(10).flex_none().rounded(3).bg(color))
        .child(div().flex_1().min_w(0).child(this.leaf(t, root, bi, { head: true })))
        .child(this.counts(t, all.slice(1))))
      .when(root.helpers.length > 0, (el) => el.child(div().pl(20).pt(6).child(this.helperPills(t, root))))
      .child(v_flex().mt(8).mb(8).ml(16).mr(10).pl(12).gap(3)
        .children(kids.map((k, i) => this.limb(color, this.branch(t, k, bi, q, memo, new Set([root])), i === 0, i === kids.length - 1))));
    return { el, weight: 2 + all.length };
  }

  // Sessions nobody on this box started (a person's own shells), one row each.
  aloneBoard(t, list, bi) {
    this.lineColor = t.border;
    const el = v_flex().rounded(10).border_1().border_color(t.border).bg(t.background)
      .child(h_flex().h(36).px(12).gap(8).items_center().border_b(1).border_color(t.border)
        .child(div().font_semibold().child("Started by a person"))
        .child(div().text_size(11).text_color(t.dim).child(String(list.length)))
        .child(div().flex_1()).child(this.counts(t, list)))
      .child(v_flex().p(8).gap(3).children(list.map((n) => v_flex().child(this.leaf(t, n, bi))
        .when(n.helpers.length > 0, (el) => el.child(div().pl(20).child(this.helperPills(t, n)))))));
    return { el, weight: 2 + list.length };
  }

  // One session and, under it, what it started (any depth; a loop stops at the first repeat).
  branch(t, n, bi, q, memo, seen) {
    const row = this.leaf(t, n, bi);
    if (seen.has(n)) return row;
    const next = new Set(seen).add(n);
    const kids = n.kids.filter((k) => this.visible(k, q, memo) && !next.has(k));
    const pills = n.helpers.length ? [{ el: this.helperPills(t, n), mid: 11 }] : [];
    if (!kids.length && !pills.length) return row;
    return v_flex().child(row).child(this.fork(t, [...pills,
      ...kids.map((k) => ({ el: this.branch(t, k, bi, q, memo, next), mid: 12, into: 5 }))]));
  }

  helperPills(t, n) {
    const list = n.helpers.slice(0, 8);
    return h_flex().flex_wrap().gap(4)
      .children(list.map((h) => h_flex().h(20).px(7).gap(4).items_center().rounded(10).bg(t.raised).text_size(10.5)
        .child(this.dot(t, h.status ?? "idle", 12)).child(div().max_w(220).truncate().child(h.title || h.id))))
      .when(n.helpers.length > list.length, (el) => el.child(div().text_size(10.5).text_color(t.dim).child(`+${n.helpers.length - list.length}`)));
  }

  row(n, bi) {
    this.nav.push({ key: n.id, board: bi, node: n });
    return n.id === this.sel;
  }

  // A session's line: status mark, name, tool, where it runs, messages from its starter, age.
  leaf(t, n, bi, { head = false } = {}) {
    const on = this.row(n, bi);
    const sc = this.statusColor(t, n.status);
    const dim = n.status === "ended" || n.status === "saved";
    const blocked = n.status === "blocked" || n.status === "error";
    const here = Boolean(this.hereAddr) && n.addr === this.hereAddr;
    const msgs = n.msgs.reduce((a, m) => a + m.count, 0);
    const tag = (text, dashed = false) => div().flex_none().px(4).rounded(4).border_1().border_color(t.border)
      .when(dashed, (el) => el.border_dashed()).text_size(10).text_color(t.dim).child(text);
    return h_flex().id(`sm-${n.id}`).h(head ? 26 : 24).px(8).gap(6).items_center().rounded(6).min_w(0)
      .cursor_pointer().border_1()
      .border_color(blocked ? alpha(t.blocked, "88") : here ? alpha(t.accent, "aa") : t.background)
      .when(blocked, (el) => el.bg(alpha(t.blocked, "1a")))
      .when(on && this.kb, (el) => el.border_color(t.accent).bg(t.hover))
      .hover((s) => s.bg(t.hover))
      .on_mouse_down("left", stop)
      .on_click((_e, cx) => { this.sel = n.id; this.go(n); cx.notify(); })
      .on_hover((h, cx) => {
        if (h) { this.hover = n.id; this.peek(n.addr, cx); cx.notify(); }
        else if (this.hover === n.id) { this.hover = null; cx.notify(); }
      })
      .child(this.dot(t, n.status))
      .child(div().flex_1().min_w(0).truncate().when(head, (el) => el.font_semibold()).when(!head, (el) => el.font_medium())
        .text_color(dim ? t.dim : n.status === "working" ? t.working : n.status === "done" ? t.done : t.foreground)
        .child(n.name || n.id))
      .child(tag(n.tool ?? "agent"))
      .when(Boolean(n.host), (el) => el.child(tag(hostLabel(n.host), n.host.kind !== "herdr")))
      .when(msgs > 0, (el) => el.child(div().flex_none().text_size(10.5).text_color(t.accent).child(`✉ ${msgs}`)))
      .when(here, (el) => el.child(svg(`${ICONS}/eye.svg`).size(13).flex_none().text_color(t.accent)
        .loop("opacity", { from: 1, to: 0.2, period: 1600 })))
      .when(!here && Boolean(n.started), (el) => el.child(div().flex_none().text_size(10.5).text_color(sc ?? t.dim).child(ago(n.started))));
  }

  // What the panel beside the boards shows: the session under the pointer, else the selected
  // one, else the terminal you were in.
  panel(t, n) {
    const mono = settings().font_family ?? "JetBrains Mono";
    const box = v_flex().id("sm-panel").flex_1().min_w(240).p(12).gap(8).border_l(1).border_color(t.border).bg(t.background)
      .overflow_y_scrollbar();
    if (!n) return box.child(div().text_color(t.dim).text_size(11.5).child("Point at a session to see where it runs, who started it and what it shows."));
    const line = (label, value, isMono = false) => value ? h_flex().gap(8).items_start().text_size(11.5)
      .child(div().w(76).flex_none().text_color(t.dim).child(label))
      .child(div().flex_1().min_w(0).text_color(t.muted).when(isMono, (el) => el.font_family(mono)).child(String(value))) : null;
    const peek = n.addr ? this.peeks.get(n.addr) : null;
    const text = peek?.text || (peek && !peek.busy ? "" : n.addr ? "Reading…" : "");
    const rows = [
      line("status", statusWord(n.status)),
      line("tool", [n.tool, n.model, n.effort].filter(Boolean).join(" · ")),
      line("runs in", hostLong(n.host)),
      line("started by", n.starter ? `${n.starter.name || n.starter.id}${n.starter.host ? ` (${hostLabel(n.starter.host)})` : ""}` : null),
      line("started", n.started ? `${ago(n.started)} ago` : null),
      line("lanes", n.kids.length ? `started ${n.kids.length} session${n.kids.length === 1 ? "" : "s"}` : null),
      ...n.msgs.map((m) => line("messages", `${m.count} from ${m.from.name || m.from.id}${m.steer ? ` (${m.steer} steering)` : ""}${m.last ? `, last ${ago(m.last)} ago` : ""}`)),
      line("helpers", n.helpers.length ? `${n.helpers.length} in its own process` : null),
      line("session", n.session, true),
      line("process", n.pid, true),
      line("folder", n.cwd, true),
      line("message", n.message),
    ].filter(Boolean);
    return box
      .child(h_flex().gap(6).items_center().child(this.dot(t, n.status)).child(div().min_w(0).truncate().font_semibold().child(n.name || n.id)))
      .children(rows)
      .when(Boolean(n.addr), (el) => el.child(div().id("sm-go").mt(4).px(8).h(24).flex().items_center().justify_center().rounded(6)
        .border_1().border_color(t.border).text_size(11.5).cursor_pointer().hover((s) => s.bg(t.hover))
        .on_mouse_down("left", stop).on_click((_e, cx) => { this.go(n); cx.notify(); })
        .child(n.inPane ? "Show it" : "Peek at it")))
      .when(Boolean(text), (el) => el.child(v_flex().mt(4).p(8).rounded(6).bg(t.raised).text_size(11).font_family(mono).text_color(t.muted)
        .children(text.split("\n").map((l) => div().truncate().child(l || " ")))));
  }

  // Tree lines (Agent Map): a piece of line belongs to the item it leads to, so a line stops
  // at the last item and turns into it with a rounded corner (├ … └), never running past it.
  lines(c, { left, top, mid, last, into = 0, bold = false }) {
    const k = bold ? 2 : 1, w = -left + into, m = mid - Math.floor(k / 2);
    if (last) return [
      div().absolute().left(left).top(top).w(6).h(m - top + k)
        .when(bold, (el) => el.border_l_2().border_b_2()).when(!bold, (el) => el.border_l_1().border_b_1())
        .border_color(c).rounded_bl(bold ? 6 : 5),
      div().absolute().left(left + 6).top(m).w(w - 6).h(k).bg(c),
    ];
    return [
      div().absolute().left(left).top(top).bottom(0).w(k).bg(c),
      div().absolute().left(left).top(m).w(w).h(k).bg(c),
    ];
  }

  // A lane on its lead's spine (12 px left of the rows, 3 px between them).
  limb(color, child, first, last) {
    return div().relative().min_w(0)
      .child(child)
      .children(this.lines(alpha(color, "aa"), { left: -12, top: first ? 0 : -3, mid: 12, last, into: 5, bold: true }));
  }

  // Branches under a row: from under its status mark to each kid's middle. kids: [{ el, mid, into }].
  fork(t, kids, { x = 15, from = -11 } = {}) {
    const pad = 28, c = alpha(this.lineColor ?? t.border, "66");
    return v_flex().pl(pad).pt(3).gap(3)
      .children(kids.map((k, i) => div().relative().min_w(0)
        .child(k.el)
        .children(this.lines(c, { left: x - pad, top: i === 0 ? from : -3, mid: k.mid, last: i === kids.length - 1, into: k.into ?? 0 }))));
  }
}
