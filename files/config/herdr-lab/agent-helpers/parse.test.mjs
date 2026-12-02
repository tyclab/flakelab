// node parse.test.mjs <claude inspect output> <codex inspect output>
// The workspace build runs this on the pinned agents-graph's own output for its upstream
// fixture sessions, so a viewer bump that changes the tree's text fails the build.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { parseInspect, helpersOf, nativeStatus, statusSummary } from "./parse.js";

const [claudeFile, codexFile] = process.argv.slice(2);

// Codex: four sub-agents spawned by the root, each with a nickname as its description.
if (claudeFile && codexFile) {
const codex = parseInspect(readFileSync(codexFile, "utf8"));
assert.deepEqual(codex.map((r) => [r.kind, r.label, r.status, r.depth]), [
  ["main", "codex", "idle", 0],
  ["subagent", "explore", "done", 1],
  ["subagent", "implement", "done", 1],
  ["subagent", "tests", "done", 1],
  ["subagent", "a11y_review", "done", 1],
]);
assert.deepEqual(codex.slice(1).map((r) => [r.id, r.desc, r.parent]), [
  ["01a07c0b-7aaf-7d43-bca3-9b01faca045d", "Darwin", "main"],
  ["01a07c0b-8d0c-7022-a0df-f7d14290e076", "Halley", "main"],
  ["01a07c0b-9e34-7d32-84fa-8a9f69d02e51", "Hubble", "main"],
  ["01a07c0b-ff44-7180-adb2-c56ac1b7693d", "Nietzsche", "main"],
]);

// Claude: every agent the fixture's model holds, none of the detail lines read as one.
const claudeText = readFileSync(claudeFile, "utf8");
const claude = parseInspect(claudeText);
const agentLines = claudeText.split("\n").filter((l) => / — id=\S+$/.test(l));
assert.equal(claude.length, agentLines.length);
assert.equal(claude[0].kind, "main");
assert.ok(claude.length > 1, "the Claude fixture has subagents");
assert.ok(claude.slice(1).every((r) => r.depth >= 1 && r.parent), "every helper has a parent");
assert.ok(claude.every((r) => ["working", "idle", "done", "failed", "waiting", "unknown"].includes(r.status)));
assert.ok(claude.every((r) => r.desc === null || !/^(model|tools): |^↳ /.test(r.desc)));
}

// Nesting, failure and a description that is only a thought's continuation.
const nested = [
  "session x — t",
  "",
  "  ● [main] claude  (running) — id=main",
  "      tools: 1 (1✓ 0✗ 0⏳)   tokens: 1",
  "      ↳ thought: first line",
  "    second line of the thought",
  "    ✗ [subagent] general-purpose  (failed) — id=a1",
  "        Review the thing",
  "      ● [group] team  (running) — id=g1",
  "          tools: 0 (0✓ 0✗ 0⏳)   tokens: 0",
  "        ● [subagent] explore  (running) — id=a2",
  "            Look around",
  "    ◌ [subagent] Plan the work  (idle) — id=a3",
  "        model: m",
].join("\n");
assert.deepEqual(parseInspect(nested).map((r) => [r.id, r.status, r.depth, r.parent, r.desc]), [
  ["main", "working", 0, null, null],
  ["a1", "failed", 1, "main", "Review the thing"],
  ["g1", "working", 2, "a1", null],
  ["a2", "working", 3, "g1", "Look around"],
  ["a3", "idle", 1, "main", null],
]);
assert.equal(helpersOf("agents-graph: no session matches x\n"), null);
assert.deepEqual(helpersOf("  ◌ [main] codex  (idle) — id=main\n"), []);

// Current Codex output uses active for the root and running for a child.
const active = [
  "  ● [main] codex  (active) — id=main",
  "    ● [subagent] implementation  (running) — id=child",
].join("\n");
assert.deepEqual(parseInspect(active).map(({ status, parent }) => ({ status, parent })), [
  { status: "working", parent: null },
  { status: "working", parent: "main" },
]);
assert.deepEqual(helpersOf(active.split("\n")[0]), []);
assert.equal(nativeStatus("error"), "failed");
assert.equal(nativeStatus("blocked"), "waiting");
assert.equal(nativeStatus("unrecognized"), "unknown");
assert.equal(statusSummary([
  { kind: "group", status: "working" },
  { kind: "subagent", status: "working" },
  { kind: "subagent", status: "idle" },
  { kind: "subagent", status: "waiting" },
  { kind: "subagent", status: "failed" },
  { kind: "subagent", status: "done" },
]), "1 working · 1 waiting · 1 idle · 1 finished · 1 failed");
console.log("agent-helpers parse: ok");
