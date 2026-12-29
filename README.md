English · [简体中文](./README.zh-CN.md)

# Auto Iterate Project

Version 1.17.2 — see [CHANGELOG.md](CHANGELOG.md) for release history.

Automatically iterate any git project inside an agent session: analyze the repository, pick the next high-value improvement, implement small changes, verify, commit, and loop until a goal is met or a configured budget (rounds / minutes / tokens / absolute deadline) runs out.

Works with opencode, Claude Code, Codex, and other agent runtimes (auto-detected). Git is the only external dependency.

## Why

"Keep improving this project" usually fails one of two ways: the agent idles ("nothing obvious to do"), or it churns without verification. This skill owns the loop deterministically — a visible backlog, per-candidate verification, batched commits, hard early-stop gates, and an anti-idle contract — so a multi-hour autonomous run stays honest without per-step approval. It has been running against its own repository: the 1.6.0 release is the product of a 20-round self-hosted overnight iteration. 1.7.0 is a measured efficiency pass on top of it — the per-round cost of an agent run is the JSON it reads and the number of helper calls it makes, not the helper's runtime.

## Quick start

Tell your agent, in any supported runtime:

```text
Use the $auto-iterate-project skill to autonomously improve this git project.
迭代到明天早上 8 点 / iterate until 8 AM (deadline), or set --max-rounds / --max-minutes / --max-tokens.
```

The skill's entry point is [SKILL.md](SKILL.md) — the agent reads it, runs `detect-agent`, initializes `.autopilot/` state in your repo, and starts the round loop. You stay in control through human checkpoints (`checkpoint_every`), standing rules (`directive-add`), and budgets you can change mid-run (`config-set --clear-max-rounds` and friends).

## How a round works

1. **check** — deterministic stop conditions, budget, and `action_hint` (work / mine / expand / stop).
2. **mine** — eight scanners turn repository facts (markers, swallowed exceptions, syntax errors, test gaps, hotspots, dead exports, docs drift, user gaps) into evidence-backed backlog candidates; judgment-based Deep Expansion across a rotating 16-lens set is the second wave, never the first.
3. **rank** — candidates scored by expected value per round with diversity quotas, a value floor, dependency unlocks, and a transparent `score_breakdown`.
4. **implement → verify → commit** — each candidate is its own unit; full verification every N rounds and always before a commit; secret-scan on every staged diff.
5. **record** — round history, token accounting, phase reports every 10 rounds, a retrospective at `finish`.

## Highlights

- **Self-owned state**: `.autopilot/` (config, state, backlog, directives, logs) — resumable, migratable, corruption fails clean, and every state write keeps a one-generation `.bak`.
- **Honest accounting**: unverified goals withhold the "all goals met" stop; zero-work cancels consume no budget; `finish` is refused while real work remains unless a stop condition (or you) says otherwise.
- **Safety rails**: never rewrites git history, never pushes unless configured, refuses to absorb pre-existing user changes into autopilot commits, `allow_paths`/`deny_paths` whitelists, secret patterns (AWS / private keys / GitHub / Slack / Google / `sk-*` / JWT).
- **Field-test hardened (1.12.x → 1.14.x)**: boundary-proof schedule fields, batch-flush reconciliation that names missed round products, branch-gc that reclaims finished runs, Git Bash adaptation, per-wave expansion yield stats, and a pending-handover section in the run report — every fix traced to an observed unattended-run failure. 1.14 adds a table-driven config validator with a coverage guard, backlog-ledger protections (duplicate ids, double-picks, picked-orphan self-heal), ranking-math corrections (predicted calibration, 40% cutoff, late-run valve), and an audit cadence where each overnight run's own diff is adversarially re-reviewed by fresh subagents — two of those reviews caught regressions in the run's own fixes.
- **Branch lifecycle**: feature-mode runs reclaim dead `autopilot/*` branches — `init` prunes merged leftovers, `finish` deletes the run branch when already merged, `branch-gc` cleans up after a later merge. Unmerged work is never deleted.
- **Deterministic helper**: all of the above runs through `scripts/autopilot_state.py` (Python 3.8+, stdlib only), covered by a lean test suite on 3.8–3.13 across Linux and Windows (`--smoke` for a ~1-minute, machine-dependent fast-class round-loop check).
- **Observation dashboard (optional)**: a 127.0.0.1-only read-only web panel that opens when a run starts — an evolution tree (domain → module → file) beside a per-round card stream, with replay. The tree is seeded at init by a full project scan (state.project_map: the whole skeleton, per-module file counts) and rounds overlay activity on it; the token stat is a change-equivalent proxy, not LLM usage. Pure stdlib; the loop never depends on it (`dashboard --stop` shuts it down).
- **Divergent & Leap Engine (1.17)**: dual-track expansion (16 Audit + 8 Generative lenses), `implement`/`spike`/`simplify`/`user-walk` round modes (`kill` spares `blocked_streak` and persists to `ideas.json`), dormant idea triggers & `A × B` recombination, capability graph with 8 orthogonal expansion operators, 8 domain profiles, pluggable `custom_scanners` (JSON/JSONL) and `custom_evaluators` (numeric metrics + deltas, `shell=False`), opt-in portfolio explore slots, review-signal collapse guard (auto-resets rubber-stamped calibration), `round-start`, `backlog-archive`, cross-language `mine` (AST Python checks, JS/TS/Go swallowed errors, generic README gaps), and a 60%+ leaner CSO-compliant `SKILL.md`.

## Install

Copy (or link) the folder into your agent's skills directory — for example `~/.claude/skills/auto-iterate-project/`, `~/.config/opencode/skills/auto-iterate-project/`, or `~/.agents/skills/auto-iterate-project/`. A git junction/symlink keeps the installed skill upgradable via `git pull`. The agent-facing overview lives at [references/overview.md](references/overview.md).

## Documentation

- [SKILL.md](SKILL.md) — the operating contract the agent follows (setup, round loop, stop conditions, escalation).
- [references/config.md](references/config.md) — every config field, default, and command flag.
- [references/troubleshooting.md](references/troubleshooting.md) — symptom → cause → fix.
- [references/expansion-lenses.md](references/expansion-lenses.md) / [references/generative-lenses.md](references/generative-lenses.md) / [references/wave0-prediction.md](references/wave0-prediction.md) — Audit & Generative Deep Expansion, operators, four-role separation, and post-goal direction prediction.
- [CHANGELOG.md](CHANGELOG.md) — release history.

## Development

```bash
# full suite (Windows example; use python3/python consistently elsewhere)
py -3.13 scripts/test_autopilot_state.py
# layered verification (1.9+): between-round fast check (~1 min, machine-dependent; fast classes)
py -3.13 scripts/test_autopilot_state.py --smoke
# parallel variants (full / smoke subset)
py -3.13 scripts/test_autopilot_state.py --jobs 4
py -3.13 scripts/test_autopilot_state.py --jobs 4 --smoke
```

CI runs the suite on Python 3.8 and 3.13, Ubuntu and Windows. The helper targets Python 3.8+ with a stdlib-only dependency policy.
