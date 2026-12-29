---
name: auto-iterate-project
version: 1.17.2
description: Use when the user asks to autonomously and continuously iterate, improve, verify, and commit a git repository over multiple rounds without per-step approval (e.g., auto-iterate, continuous self-improvement, keep improving this project, 全自动迭代这个项目, 自动改进并提交这个仓库, 连续自动开发). Do NOT use for one-off bugfixes, single-file edits, doc-only changes, or step-by-step approval workflows.
---

# Auto Iterate Project

Self-owned autonomous iteration loop for git repositories with deterministic
state, supply mining, dual-track (audit + generative) expansion, experiment
rounds, safety rails, and pluggable scanners/evaluators.

## Red Lines (never violate)

1. Never rewrite git history (`reset --hard`, `commit --amend`, `rebase`, force push).
2. Never push unless `push: true` in `.autopilot/config.json`.
3. Never commit without passing verification or via raw `git commit` (always use `commit`).
4. Never run without a stop condition (goals, `max_rounds`, `max_minutes`, `deadline`, `max_tokens`, or `max_blocked_in_a_row`).
5. Never idle while `check` reports `continue: true`.
6. When modifying this skill's own scripts, pass `test_autopilot_state.py --smoke` between rounds and the full suite before commit/finish.
7. Respect `non_goals` in config; never expand into explicitly excluded scope.

## Quick Loop (Single-Screen State Machine)

Resolve `<skill>` to this file's parent directory (prefer `$SKILL_DIR`), then:

| Step | Command (translate syntax if `detect-agent` reports `bash`) | Key rule |
|---|---|---|
| 0. Detect | `python <skill>/scripts/autopilot_state.py detect-agent --repo <repo>` | Use returned `python_cmd` & `command_style` (probe e.g. `py -3.13` if default python lacks test deps) |
| 1. Health | `diagnose --repo <repo>` + `init` (if uninitialized) | Dirty tree: propose a checkpoint branch or isolated worktree — NEVER commit large WIP directly onto `main` without explicit per-item confirmation |
| 2. Prep | `round-prep --repo <repo>` (or `check --brief` for stop-only check) | Run EVERY round (never skip); stop if `continue: false`; honor `action_hint`: `mine` → `expand` → `work` → `stop` |
| 3. Supply | `mine --apply` / `capability-gaps` / `idea-recombine` / dual-track expansion | Deterministic supply first; rotate Audit (`lenses_unused`) + Generative (`leap.generative_lenses_unused`); consider `profile.skill_hints` |
| 4. Open | `round-start --repo <repo>` (or `begin-round --candidate-id <id> --mode ...`) | `begin-round` inherits `--title`/`--reason` from `--candidate-id`; never fake a `docs` candidate for `user-walk`; pass `--override-reason` when bypassing `recommended` |
| 5. Do work | Smallest unit per candidate; read `directive-list` first; self-review diff | For `spike`, attach `--hypothesis` + `--falsify-by` (≤200 lines target); for `simplify`, target net diff ≤ 0 |
| 6. Verify | Full `check_commands` every `verify_every_rounds` (3) & before commit/stop | Never pipe through `tail`/`head`/`grep` without `set -o pipefail`; run `eval-run` if `custom_evaluators` set |
| 7. Commit | `git add <files>` → `commit --repo <repo> --summary "<msg>"` | Batched every `commit_every_rounds` (5); secret scan & `allow_paths`/`deny_paths` enforced; SHA auto-bound |
| 8. Close | `complete-round --summary "<msg>" --review-score <1-5> [--outcome ...]` | `--commit-sha` auto-fills from `commit`; `spike --outcome kill` logs idea as killed & spares `blocked_streak` |
| 9. Goals | `goal-met --goal "<exact>" --round <n> [--next-step "<follow-up>"]` | Without `--round`, goal is unverified and withholds stop |
| 10. Finish | Flush deferred batch (`commit --round <n>`) → `finish --reason "<why>"` | Unattended feature-mode: merge branch (no force), run `branch-gc`, pass `--archive-reports` |

All helper commands below mean `python <skill>/scripts/autopilot_state.py <cmd> --repo <repo>`.

## Anti-Rationalization Red Flags

| Thought / shortcut | Reality & required action |
|---|---|
| "Small edit, skip `begin-round` / `round-start`" | Open the round first; `round-start` handles prep + selection + open in one call. |
| "Just run `git commit` directly" | Bypasses secret scan, path guard, scope limit, and SHA binding. Use `commit`. |
| "Backlog is empty, let's finish early" | Run `mine --apply` first; if still thin, run dual-track Deep Expansion. `finish` refuses while budgets remain. |
| "Just stamp `--review-score 4`" | Zero-variance scoring triggers `review_health.collapsed`, resets calibration to 1.0, and disables honest ranking. Score critically or delegate review. |
| "Pipe test output through `tail` / `grep`" | Last pipe command exits 0 even when tests fail. Log to file and check real exit code. |
| "Spike failed, call `block-round`" | A falsified spike is learning, not failure. Close via `complete-round --outcome kill` (auto-recorded in `ideas.json`). |
| "Wait out the deadline" | Forbidden. Every `continue: true` check must trigger `mine`, expansion, a round, or a checkpoint. |
| "Set `allow_uncommitted_changes` via `config-set`" | Guard-rail field — not settable via `config-set`. Commit/stash user changes or edit `config.json` intentionally (triggers drift warning). |
| "Dirty tree: commit all WIP straight to `main`" | High risk. Propose a temporary checkpoint branch or isolated worktree first unless the user explicitly approves committing specific files to `main`. |
| "Create a fake `docs` candidate to open `user-walk`" | Forbidden. `user-walk` opens cleanly with zero `--candidate-id` and must not inflate `docs` stats. |
| "Skip `round-prep` and ignore `recommended`" | Run `round-prep` (or `round-start`) every round so `portfolio` and diversity quotas stay honest; pass `--override-reason` if deviating intentionally. |
| "Write a meta-goal like 'complete 5 rounds'" | Empty tautology. Leave `goals` empty (let `max_rounds` stop the run) or write a verifiable product criterion. |
| "Ship new UI without visual check as score 4+" | If live browser/runtime verification was skipped or canceled, pass `--unverified-visual`, score ≤ 3, and tell the user explicitly. |

## Setup & Environment

1. Verify git repo: `git rev-parse --is-inside-work-tree`. Stop if false.
2. Run `detect-agent` and `diagnose`; inspect detected domain profile with `profile --repo <repo>`.
3. Initialize when `.autopilot/state.json` is absent:
   `init --repo <repo> [--branch-mode feature] [--max-rounds N] [--max-minutes N] [--deadline "<ISO|+8h|HH:MM>"] [--max-tokens N] [--max-expansion-waves N] [--goal "<goal>"] [--goals-from-prompt "<req>"] [--profile auto|<name>] [--portfolio 0.7,0.2,0.1] [--non-goal "<text>"] [--mine-exclude "<glob>"] [--check-commands "<cmd>"] [--smoke-commands "<cmd>"] [--custom-scanner "<cmd>"] [--custom-evaluator "<cmd>"]`
   - Run `detect-verify` when unsure of test/smoke commands (`--apply` writes `check_commands`).
   - `branch_mode: feature` runs `ensure-branch` on resume.
4. Resume unfinished runs from `.autopilot/state.json` (`read` + `check --brief`).

## Divergent & Leap Engine

### Dual-Track Supply Order
1. **Deterministic mining** (`mine --apply`): 8 scanners (`markers`, `swallowed`, `syntax`, `test-gap`, `hotspot`, `dead-export`, `docs-drift`, `user-gap`) plus any configured `custom_scanners` (`shell=False`, JSON/JSONL findings).
2. **Wave 0 direction seeds** (mandatory right after `goal-met`): verify open seeds (`seed-reject` dead ones), promote via `backlog-add --from-seed <id>`, work 1–2 before lens scanning. Full protocol: [references/wave0-prediction.md](references/wave0-prediction.md).
3. **Dual-track Deep Expansion** (when `action_hint: "expand"`): alternate **Audit Lenses** (16, [references/expansion-lenses.md](references/expansion-lenses.md)) and **Generative Lenses** (8, [references/generative-lenses.md](references/generative-lenses.md)). Record every wave with `expansion-record --lens <name> ... --findings N --applied M`. Check `max_expansion_waves` first (`max_tokens` estimates diffs only and cannot see subagent spend).
4. **Structured ideation helpers**:
   - `capability-add` / `capability-gaps`: track user-visible capabilities and surface gaps across 8 operators (`batch`, `resume`, `configurable`, `preview-undo`, `export-viz`, `error-recovery`, `observability`, `compose`).
   - `idea-add` / `idea-list` / `idea-resolve` / `idea-recombine`: persist falsified hypotheses (`killed`), dormant triggers (`revisit_when`: `completed>=N`, `rounds>=N`, `has_file:path`, `profile:name`), and `A × B` cross-domain prompts.

### Round Modes (`--mode`)
- `implement` (default): smallest verified change per candidate; batch width `candidates_per_round` (default 4).
- `spike`: time-boxed hypothesis probe (`--hypothesis`, `--falsify-by`); close with `--outcome adopt|kill|pivot`. `kill` never increments `blocked_streak` and logs to `ideas.json`.
- `simplify`: forced subtraction pass; helper reports `net_lines` and warns if net diff > 0.
- `user-walk`: end-to-end run as a fresh user without editing code; logs friction as backlog/idea entries (`--outcome findings`).

### Portfolio Allocation & Anti-Bias
- Opt-in via `portfolio` (`0.7,0.2,0.1` for `exploit,growth,explore`) reserves `explore`-lane seats so high-upside work is not starved by risk/confidence discounts.
- Tag candidates with `--lane exploit|growth|explore` when overriding defaults.
- **Review-signal collapse guard**: if >85% of the latest scored window shares one score (n ≥ 10), `calibration` auto-resets to `1.0` and `check` warns. Use an independent read-only reviewer subagent or `custom_evaluators` (`eval-run`) whenever possible.
- **No-subagent fallback**: execute Audit/Generative lenses and Explorer/Critic passes serially in-process; never claim expansion is impossible.

## Verification, Commit & Reporting Rules

- **Verify harness integrity**: confirm `check_commands` returns non-zero when a test fails; parse counts from an on-disk log file rather than tool output filters.
- **Scope & secrets**: `commit` refuses `.autopilot/` (unless `track_state: true`), secrets (AWS, private keys, GitHub/Slack/Google/GitLab/PyPI/npm/`sk-*`/JWT, binary files, unreadable diffs), `allow_paths`/`deny_paths` violations, and diffs over `max_round_scope`. Bypass false positives only via `--allow-secrets` after inspection.
- **Batch flush & handover**: flush uncommitted work before `finish` via `commit --round <n>`. Use `backlog-archive` (or `auto_archive_completed: true`) on long-lived repos to keep `backlog.json` lean.
- **Reports & metrics**: phase reports auto-write every 10 completed rounds; `finish` writes `.autopilot/retrospective.md` (includes type stats, origin settlement with `untagged` separated, spike/simplify/user-walk summary, review health, and latest eval metrics). Note: `estimated_tokens` is a diff-line proxy, NOT actual LLM token consumption.
- **Undo**: only via `undo-round --sha <sha> --summary "<why>"` (creates a revert commit).
- **Checkpoints & escalation**: pause at `next_checkpoint_round` (if `checkpoint_every` set), when verification cannot run, when `goals` is empty with all budgets unset, or when scope cannot be split. On unattended runs, "verification cannot run" remains a hard stop; otherwise choose the conservative path and document it.
- **Dashboard (optional)**: `config-set --dashboard` enables the read-only `127.0.0.1` panel (`dashboard --stop` to stop); never block on it.

## References (load on demand)

- [references/config.md](references/config.md) — every config field, flag, and JSON contract.
- [references/expansion-lenses.md](references/expansion-lenses.md) — 16 Audit Lenses catalog.
- [references/generative-lenses.md](references/generative-lenses.md) — 8 Generative Lenses, 8 operators, hypothesis cards, four-role separation, and skill delegation.
- [references/wave0-prediction.md](references/wave0-prediction.md) — post-goal direction prediction protocol.
- [references/troubleshooting.md](references/troubleshooting.md) — symptom → cause → fix table.
- [references/overview.md](references/overview.md) — install, layout, and feature summary.
