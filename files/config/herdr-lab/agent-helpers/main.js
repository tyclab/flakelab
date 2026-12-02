// Each lead with the helpers it runs inside its own conversation (Claude subagents, Codex
// sub-agents) as child rows. Herdr's tree shows only hc terminals; these helpers are none.
//
// Sources, all read-only:
//   - live: the subagent records Claude Code reports to its own terminal (`records` in terminals());
//   - transcripts: `agents-graph inspect <session>` for leads whose terminal carries the
//     native session id flakelab sets (label flakelab.session), Claude and Codex alike.

import { View, div } from "gpui-kit";
import { v_flex, h_flex } from "gpui-base";
import { agents, terminals, panes, run, theme, window, checking, exec, settings, setWindowTitle, nextCommand } from "herdr";
import { helpersOf, nativeStatus, statusLabel, statusSummary } from "./parse.js";

// Set to the pinned agents-graph at build time; a plain command name for a hand install.
const GRAPH = "@agentsGraph@";
const POLL_MS = 5000;
// A lead is read again when its terminal reports something new, or after this long anyway:
// a helper's own progress does not always reach its lead's terminal.
const STALE_MS = 120000;
const GLYPH = { waiting: "!", working: "●", idle: "◌", done: "✓", failed: "×", unknown: "?" };
const COLOR = { waiting: "blocked", working: "working", idle: "idle", done: "done", failed: "blocked", unknown: "dim" };

export default class AgentHelpers extends View {
  init(_props, cx) {
    this.trees = new Map(); // session id -> { helpers, error, at, sig }
    this.open = new Set(); // leads whose finished helpers are shown
    this.busy = false;
    this.graphError = null;
    if (checking()) return;
    setWindowTitle("Herdr Lab");
    cx.spawn(async (cx) => {
      for (;;) {
        const command = await nextCommand();
        if (command === "show") globalThis.window.activate_window();
        cx.notify();
      }
    });
    cx.timer.every(POLL_MS, (cx) => this.refresh(cx));
    this.refresh(cx);
  }

  // The lead terminals: agents with a native session id, or with live helper records.
  leads() {
    const byAddress = new Map(terminals().map((t) => [t.address, t]));
    return agents()
      .map((a) => ({ a, t: byAddress.get(a.address) }))
      .filter(({ t }) => t && (t.labels?.["flakelab.session"] || Object.keys(t.records ?? {}).length));
  }

  refresh(cx) {
    if (this.busy || window()?.visible === false) return;
    const now = Date.now();
    const due = this.leads().flatMap(({ t }) => {
      const id = t.labels?.["flakelab.session"];
      if (!id) return [];
      const sig = `${t.status_ms ?? ""}/${t.turn ?? ""}/${Object.keys(t.records ?? {}).join(",")}`;
      const seen = this.trees.get(id);
      return !seen || seen.sig !== sig || now - seen.at > STALE_MS ? [{ id, sig }] : [];
    });
    if (!due.length) return;
    this.busy = true;
    cx.spawn(async (cx) => {
      for (const { id, sig } of due) {
        let helpers = null, error = null;
        try {
          const r = await exec(GRAPH, ["inspect", id], { timeout: 30000 });
          helpers = r.code === 0 ? helpersOf(r.stdout) : null;
          if (helpers === null) error = (r.stderr || r.stdout || "no agent tree").trim().split("\n")[0];
        } catch (e) {
          error = String(e?.message ?? e);
        }
        this.trees.set(id, { helpers, error, at: Date.now(), sig });
        cx.notify();
      }
      this.busy = false;
    });
  }

  // Transcript rows, with Claude's live record for the same helper taking its place.
  helpers(t) {
    const id = t.labels?.["flakelab.session"];
    const tree = id ? this.trees.get(id) : null;
    const records = t.records ?? {};
    const rows = (tree?.helpers ?? []).map((h) => {
      const live = records[h.id];
      return { ...h, status: live ? nativeStatus(live.state) : h.status, title: live?.title || h.desc || h.label, source: live ? "client report" : "recorded history" };
    });
    const known = new Set(rows.map((r) => r.id));
    for (const [rid, rec] of Object.entries(records)) {
      if (!known.has(rid)) rows.push({ id: rid, kind: "subagent", depth: 1, status: nativeStatus(rec.state), title: rec.title || rid, label: rec.app ?? "", source: "client report" });
    }
    return { rows, error: tree?.error ?? null };
  }

  graph(address, session, cx) {
    try {
      const existing = terminals().find((item) => item.argv?.[0] === GRAPH && item.argv[1] === session && item.argv.includes("--follow"));
      if (existing) {
        run("pane.focus", { terminal: existing.address });
        this.graphError = null;
        cx.notify();
        return;
      }
      const pane = panes().find((item) => item.terminal === address)?.pane;
      if (!pane) throw new Error("Open this conversation in a pane before opening its graph.");
      run("pane.split", { pane, direction: "right", argv: [GRAPH, session, "--follow"] });
      this.graphError = null;
    } catch (error) {
      this.graphError = String(error?.message ?? error);
    }
    cx.notify();
  }

  render() {
    const t = theme();
    const unit = Number(settings().ui_font_size) || 14;
    const leads = this.leads();
    const dot = (status) => div().w(unit).flex_none().text_center().text_color(t[COLOR[status]] ?? t.dim).child(GLYPH[status] ?? "?");
    const body = leads.flatMap(({ a, t: term }) => {
      const { rows, error } = this.helpers(term);
      const done = rows.filter((r) => r.status === "done" && r.kind !== "group");
      const shown = this.open.has(a.address) ? rows : rows.filter((r) => r.status !== "done");
      const lead = h_flex().id(`lead-${a.address}`).h(unit * 2).px(unit / 2).gap(unit / 2).items_center().rounded(unit / 2)
        .cursor_pointer().hover((s) => s.bg(t.hover))
        .on_click(() => run("agent.focus", { terminal: a.address }))
        .child(dot(nativeStatus(a.status)))
        .child(div().flex_1().min_w(0).truncate().text_color(t.foreground).child(term.labels?.where?.split(" / ").pop() || a.tab_name || a.title || a.address))
        .when(Boolean(term.labels?.["flakelab.session"]), (el) => el.child(div().id(`graph-${a.address}`).flex_none().text_size(unit * 0.8).text_color(t.accent).child("Graph")
          .tooltip("Open the graph beside this conversation")
          .on_click((_event, cx) => { cx.stop_propagation(); this.graph(a.address, term.labels["flakelab.session"], cx); })));
      const summary = statusSummary(rows.filter((r) => r.status !== "done"));
      const counts = summary ? [div().pl(unit * 2).text_size(unit * 0.8).text_color(t.dim).child(summary)] : [];
      const kids = shown.map((r) => h_flex().id(`helper-${a.address}-${r.id}`).h(unit * 1.8).pl(unit / 2 + unit * r.depth).pr(unit / 2).gap(unit / 2).items_center()
        .tooltip(`${statusLabel[r.status]} · ${r.source}`)
        .child(dot(r.status))
        .child(div().flex_1().min_w(0).truncate().text_color(r.status === "done" ? t.muted : t.foreground).child(r.title))
        .child(div().flex_none().text_size(unit * 0.8).text_color(t.dim).child(statusLabel[r.status])));
      const fold = done.length
        ? [h_flex().id(`done-${a.address}`).h(unit * 1.6).pl(unit * 2).gap(unit / 2).items_center().text_size(unit * 0.8).text_color(t.dim)
            .cursor_pointer().hover((s) => s.text_color(t.foreground))
            .on_click((_e, cx) => {
              this.open.has(a.address) ? this.open.delete(a.address) : this.open.add(a.address);
              cx.notify();
            })
            .child(this.open.has(a.address) ? `hide ${done.length} finished` : `${done.length} finished`)]
        : [];
      const err = error ? [div().pl(unit * 2).text_size(unit * 0.8).text_color(t.blocked).truncate().child(error)] : [];
      return [lead, ...counts, ...kids, ...fold, ...err];
    });
    return v_flex().id("agent-helpers").size_full().bg(t.surface).p(unit / 2).gap(unit / 7).text_size(unit).overflow_y_scrollbar()
      .child(div().font_semibold().text_color(t.muted).child("Conversation helpers"))
      .children(body.length ? body : [div().p(unit / 2).text_color(t.dim).child("Start a conversation to see its helpers.")])
      .when(Boolean(this.graphError), (el) => el.child(div().text_color(t.blocked).child(this.graphError)));
  }
}
