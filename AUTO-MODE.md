# Auto mode and the permission tiers

## Order of evaluation

`permissions` is consulted first, the auto-mode classifier second. Inside
`permissions` the binary's precedence constant is `{deny: 3, ask: 2, allow: 1}`;
a `deny` match short-circuits everything after it.

| #   | Layer                                  | Written by                                                           | Operator can clear it           |
| --- | -------------------------------------- | -------------------------------------------------------------------- | ------------------------------- |
| 1   | `permissions.deny`                     | flakelab `claudeDeny` (asserted whole)                               | **No. No prompt is raised.**    |
| 2   | `permissions.ask`                      | claude-plugins `permissions/recommended-ask.json` (asserted, empty)  | **No. It prompts anyway.**      |
| 3   | `permissions.allow`                    | claude-plugins `permissions/recommended-permissions.json` (asserted) | pre-approved                    |
| 4   | `autoMode.{allow,soft_deny,hard_deny}` | flakelab `claudeAutoMode` (asserted whole)                           | `soft_deny` yes, `hard_deny` no |

`autoMode.classifyAllShell = true`, which only an overlay's `claudeAutoMode`
sets, puts every shell command through layer 4,
which is what suspends layer 3 in auto mode — the basis of the 2026-09-01
ruling that allowlists `git push`, `glab ci run` and `gitcleaner`. That
suspension does not reach layers 1 and 2.

Layer 2 is not an operator checkpoint. An ask rule prompts even when the
operator's own message names the action, which is the one thing `soft_deny`
exists to honour. So `glab mr merge` and every mutating Home Assistant
tool are layer-4 calls, cleared by naming the target and the change,
and the marketplace ships the ask file empty (2026-09-10).

## Why the floor is almost empty

Layer 1 is unreachable from every direction: the classifier never sees the call,
and no operator instruction clears it. It is strictly harder than
`autoMode.hard_deny`, so the invariant above `claudeAutoMode` in `nix/options.nix`
binds here first — destructive-but-legitimate work belongs in `soft_deny`.

Force-push is **not** in the floor. The forge already refuses it: `main` on both
GitHub and GitLab carries `allow_force_pushes: false` with admin enforcement, for
every clone, machine and token. A client-side glob in one `settings.json` adds no
protection the server does not already give, and costs the operator the ability
to authorise a rebase on a feature branch.

Between 2026-08-26 and 2026-09-09 that floor denied 62 commands. 56 were
`--force-with-lease` — the spelling that refuses to clobber a moved ref. Three
were plain `--force`.

The argument holds only while the protection does. Forge project
administration — deleting, transferring or archiving a project or group,
removing or weakening branch protection, protected tags, rulesets or push
rules, changing members, deploy keys or project, group and personal access
tokens, through the CLI or the raw API — removes it, so `claudeAutoMode` lists
it in `soft_deny`: it clears only when the operator names the project or group
and the operation. An overlay that sets `claudeAutoMode` replaces the whole
attrset, so the default reaches no box built from it; the private
`flakelab-config` overlay carries the same entry, right after its force-push
rule
([Tyc0rc/flakelab-config!153](https://gitlab.com/Tyc0rc/flakelab-config/-/merge_requests/153)).

## Globs match raw text

`*` matches inside the command string, including across `&&` and `|` and into
quoted arguments. A trailing `*` also matches empty, so `--force*` catches
`--force-with-lease`. Verified case: `Bash(git push * -f*)` denied

```
git push -u origin feat/… | tail -3 && gh pr create … --body '… `clean -f` …'
```

on the `-f` inside the PR body. Scoping a glob to a branch name does not make it
precise; it only moves which text triggers it. Prefer `soft_deny` prose.

## Live state

```sh
jq '.permissions | {allow:(.allow|length), ask:(.ask|length), deny, defaultMode}' ~/.claude/settings.json
jq '.autoMode | {classifyAllShell, allow, soft_deny, hard_deny}' ~/.claude/settings.json
claude auto-mode config   # from a plain shell, not inside a session
```

All four layers are asserted whole on every `flakelab update`, so a hand edit
to the file is undone. Fix rules in the flake or the marketplace, never in the
file.

Layers 2 and 3 come from the first declared marketplace that ships them, found
by name: `recommended-ask.json` and `recommended-permissions.json`, written by
`flakelab update` after every switch. A hand-added marketplace is never read,
and a malformed file or a whole-tool allow rule leaves the tier as it was. A union could only grow: the 72 rules the
marketplace withdrew on 2026-09-10 would have stayed in `permissions.ask`, and
251 withdrawn allow rules sat in one box's `permissions.allow` on 2026-09-13.
