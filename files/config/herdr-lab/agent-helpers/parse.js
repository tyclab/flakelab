// Reads the agent tree `agents-graph inspect <session>` prints (src/state/render.rs at v0.4.0):
//   "  ◌ [main] codex  (idle) — id=main"
//   "    ✓ [subagent] explore  (done) — id=01a0…"
//   "        Darwin"                 <- description, printed only when the agent has a type
//   "        model: …" / "tools: …" / "↳ prompt: …"
// Two spaces per depth, starting at one for the main agent. Upstream golden-tests this text.

const AGENT = /^((?:  )+)\S \[(main|subagent|group)\] (.*)  \(([a-z_-]+)\) — id=(\S+)$/;
const DETAIL = /^(?:model|tools): |^↳ /;

const STATUS = {
  active: "working",
  running: "working",
  working: "working",
  idle: "idle",
  done: "done",
  failed: "failed",
  error: "failed",
  blocked: "waiting",
  waiting: "waiting",
};

export const statusLabel = {
  working: "working",
  waiting: "waiting",
  idle: "idle",
  done: "finished",
  failed: "failed",
  unknown: "unknown",
};

export function nativeStatus(status) {
  return STATUS[status] ?? "unknown";
}

export function statusSummary(rows) {
  const counts = Object.fromEntries(Object.keys(statusLabel).map((status) => [status, 0]));
  for (const row of rows) {
    if (row.kind !== "group") counts[row.status in counts ? row.status : "unknown"] += 1;
  }
  return Object.entries(counts)
    .filter(([, count]) => count > 0)
    .map(([status, count]) => `${count} ${statusLabel[status]}`)
    .join(" · ");
}

export function parseInspect(text) {
  const rows = [];
  const parents = [];
  // Only the line right after an agent can be its description; a thought may span lines.
  let last = null;
  for (const line of String(text).split("\n")) {
    const m = AGENT.exec(line);
    if (m) {
      const depth = m[1].length / 2 - 1;
      parents.length = depth;
      last = { id: m[5], kind: m[2], label: m[3], desc: null, status: nativeStatus(m[4]), depth, parent: depth > 0 ? (parents[depth - 1] ?? null) : null };
      parents[depth] = last.id;
      rows.push(last);
      continue;
    }
    if (last) {
      const indent = "  ".repeat(last.depth + 1) + "    ";
      const rest = line.startsWith(indent) ? line.slice(indent.length) : "";
      if (rest && !rest.startsWith(" ") && !DETAIL.test(rest)) last.desc = rest;
    }
    last = null;
  }
  return rows;
}

// The helpers under a session's main agent, in spawn order; null when the text has no tree.
export function helpersOf(text) {
  const rows = parseInspect(text);
  if (!rows.length) return null;
  return rows.filter((r) => r.depth > 0);
}
