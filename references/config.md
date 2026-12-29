# Configuration Reference

> Single source of truth for field defaults: `scripts/autopilot/config.py::default_config`.
> The tables below mirror it; when in doubt, the code wins. Update both together.

## Config File

`.autopilot/config.json` lives at the target repository root. The state helper creates it during `init`; edit it before a run to set limits and goals. Every field has a default, so a minimal file works.

The helper validates field types on every read: a non-object config, a string `max_rounds`, a bad `branch_mode`, or a non-list `check_commands` produces a clear error instead of a traceback. Invalid regex in `secret_patterns` is also rejected with a clean error. Delete the file and run `init` again to reset.

> Security note: `check_commands` are executed by the loop as configured here, and `init`
> records a fingerprint of this file in `state.json`. `check` warns when the config
> changes after `init` — treat such a warning as a prompt to verify the change was
> intentional before continuing an autonomous run.

## Fields

### goals

Array of explicit goals. Empty means open-ended improvement. Use the exact goal text when calling `goal-met`. `init --goals-from-prompt "<request>"` splits a natural-language request (Chinese or English) into `goals` automatically. `--goal` and `--goals-from-prompt` are last-write-wins: passing both keeps only the `--goals-from-prompt` result, so pass one of them.

```json
{
  "goals": [
    "Make the test suite pass",
    "Add documentation for the public API"
  ]
}
```

### max_rounds

Hard stop after this many completed or blocked rounds. Default is `10`.

### max_minutes

Hard stop based on wall-clock time elapsed since the most recent round activity (`init`, `begin-round`, `complete-round`, `block-round`, `cancel-round`, `goal-met`, `backlog-add`, `expansion-record`, `mine --apply`, `undo-round`, or `seed-reject` — recording/supply work refreshes the clock too, so a run doing only mining and wave bookkeeping burns no idle budget). Pausing the run does not pause the clock: a pause longer than the remaining budget stops the resumed run on the first `check`. `null` means unlimited.

### deadline

Timer (定时器) stop: a hard stop at an **absolute** point in time, independent of how many rounds have run or how much time has passed since the last activity. This complements the `max_minutes` countdown (倒计时): countdown measures duration since the last round; the deadline stops the run at a fixed wall-clock moment, so "iterate until tomorrow morning" is expressed as a deadline instead of a guessable minute count.

The value stored in `config.json` is a normalized **ISO-8601 timestamp** (for example `"2026-08-10T08:00:00+08:00"`). Set it on `init` with `--deadline <expr>`, or at runtime via `config-set --deadline <expr>` — both accept:

| Expression | Meaning |
|---|---|
| `2026-08-10T08:00:00` | Absolute time (naive timestamps are treated as UTC) |
| `2026-08-10T08:00:00+08:00` | Absolute time with a timezone offset |
| `+8h` / `+30min` / `+1d` / `+2w` | Relative duration from **now** (also `+8hours`, `+1day`, `+2weeks`) |
| `08:00` | Local wall-clock time **today** at 08:00; if that time is already past, **tomorrow** at 08:00 |

```powershell
python <this-skill>/scripts/autopilot_state.py init --repo <repo> --deadline "+12h"
python <this-skill>/scripts/autopilot_state.py init --repo <repo> --deadline "08:00"
python <this-skill>/scripts/autopilot_state.py init --repo <repo> --deadline "2026-08-10T08:00:00+08:00"
```

The expression is resolved to an absolute UTC timestamp **once, at the moment it is set** — by `init --deadline` or by `config-set --deadline` (both call the same parser) — so re-reading the config never shifts the timer. Because the stored value must be absolute, hand-editing `config.json` requires a full ISO timestamp; the relative `+8h`/`HH:MM` forms are only accepted through the two commands. A deadline in the past stops the run on the first `check`; remove it (set `"deadline": null`, or `config-set --clear-deadline`) to disable. `null` means no deadline.

```powershell
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --deadline "+8h"
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --deadline "07:00"
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --clear-deadline
```

### max_tokens

Soft stop based on `estimated_tokens_used` accumulated by `complete-round`, `block-round`, and `cancel-round`. `null` means unlimited.

The helper auto-estimates tokens per round when `--tokens` is omitted, using the heuristic `500 + 12 * changed lines + 100 * binary files`. Accounting is run-level monotonic: the run's total changed units are the committed diff from `run_start_sha` (anchored at `init`) to `HEAD` plus the current working-tree/index delta against `HEAD` — two disjoint measurements whose sum is the run's true total, so each line is billed exactly once no matter how many rounds it sat uncommitted before being committed. Each round is charged only the delta above the persisted high-water marks (`billed_text`/`billed_binary` in state); the 500-token base applies to every round closed with real work (a zero-work cancel is `aborted` and burns nothing). For a tighter estimate, pass `--tokens` with your own value from the session — the override still advances the water marks so the real lines are not billed again later.

Water marks never move backward (`max` of observed totals): lines billed while uncommitted and later rewritten smaller keep their originally observed size in the marks, so a later round whose net additions fall under the marks legitimately closes with **0** — a 0 on a work round means earlier observations already covered those lines, not that nothing changed (1.11 实测：mdnote 轮 9 记 0；终局 marks 与 HEAD 实际行数一致). Per-round attribution shifts; the run's end total stays honest.

### max_round_scope

Integer, default `null`. Maximum number of changed lines (added + removed) a single round's staged diff may contain; each binary file in the staged diff counts as one unit. The `commit` helper refuses to commit when exceeded, forcing the agent to split the round. `null` means no limit.

### allow_uncommitted_changes

Boolean. Default `false`. When false, the skill refuses to start if the working tree is not clean, so it never commits user-owned changes by accident. This is **enforced in code**: `init` refuses to run and `begin-round` refuses to open the first round on a dirty tree (changes under `.autopilot/` are ignored). Set true only when the user explicitly authorizes continuing from a dirty tree.

### push

Boolean. Default `false`. The skill commits locally and does not push. When `true`, `complete-round` automatically runs `git push` for the current branch after recording a successful round, using an explicit non-force `branch:branch` refspec (it never pushes unrelated branches, matching-mode refs, or hidden refs), and the `push` command is available for explicit pushes. The `push` command itself refuses to run while `push: false`. Pushes are always non-force, and a push failure never rewrites the round as failed (a warning is emitted instead).

### branch_mode

String. Default `"current"`. When set to `"feature"`, the skill creates or checks out an `autopilot/<run-id>` branch so autonomous commits do not pollute the user's current branch. On `finish` it returns to the branch active at init unless `--stay` is passed.

Branch lifecycle (1.10.0): `finish` deletes the run's `autopilot/<run-id>` branch when it is already fully merged into the origin branch (empty run, or you merged it first). Unmerged work is kept. `init` auto-prunes already-merged leftover `autopilot/*` branches (`--no-prune` opts out) so repeated runs do not stack dead branches. After merging a kept branch later, run `branch-gc` to reclaim it.

### commit_message_prefix

String. Default `"autopilot"`. The `commit` helper builds messages as `<prefix>(round-<N>): <summary>` and enforces git identity and `max_round_scope` at commit time.

### retries_per_round

Integer. Default `3`. Maximum fix-and-retry attempts within one round before the round is marked blocked. `0` disables retrying entirely (block on the first failure); a negative value is rejected by validation. This is an **agent-side convention**: the helper does not count retries, so the agent enforces the budget itself and switches to `block-round` when exhausted.

### candidates_per_round

Integer, default `4`. How many backlog candidates one round works on. Each candidate is still implemented and reviewed as its own unit inside the round, so one round batches several independent changes and amortizes the per-round overhead. Set it to `1` for the original one-change-per-round contract. `begin-round --candidate-id` is repeated once per candidate; the helper accepts any number and updates every attached candidate's status when the round closes.

```json
{
  "candidates_per_round": 4
}
```

### commit_every_rounds

Integer, default `5`. How often accumulated changes are committed. Rounds before the boundary (`round % commit_every_rounds == 0`) implement, verify, and record work via `complete-round` **without** a commit SHA; their changes stay in the working tree/index. The boundary round stages everything and flushes it as one batch commit. If the run stops mid-batch, flush pending changes as a final commit before `finish`. Set to `1` to commit every round (the original contract). `check` reports the next commit round in `next_commit_round`. Batched commits skip the "round started with a dirty tree" refusal because accumulated changes are expected; `max_round_scope` still applies per commit, so a batch larger than the scope limit must be committed in subsets.

### verify_every_rounds

Integer, default `3`. How often the full verification set (`check_commands`, tests, build, lint) runs. Between verification rounds the agent runs only a cheap smoke check when one exists (`python -m py_compile`, `node --check`, `cargo check`) or states a lightweight verification method. A commit round is always a verification round, and a failing verification is never ignored to make a commit. Set to `1` to run full verification every round. `check` reports the next verification round in `next_verify_round`.

### checkpoint_every

Integer, default `null`. When set to `N`, the loop pauses after every Nth round and consults the user before continuing (progress summary, top ranked candidates, standing directives, budgets). This gives a human a steering wheel on long autonomous runs. `check` reports the next pause in `next_checkpoint_round`. `null` disables checkpoints.

### expand_after_goals

Boolean, default `false`. When `true`, reaching all configured goals does **not** stop the loop: `check` reports `"phase": "expand"` and `begin-round` keeps working on new, value-gated candidates instead of stopping. Modeled on the "goal-met -> expand" pattern: after the core goal is real, the agent scouts fresh candidates with a detached perspective and lets `backlog-rank` (expected value per round, risk, type saturation) act as a value gate — no random feature bloat. Expansion remains bounded by the normal budgets (`max_rounds`, `max_minutes`, `deadline`, `max_tokens`, `max_blocked_in_a_row`); because goals no longer stop the loop in this mode, `check` warns when no other stop condition is configured.

Independent of this flag, a thin backlog (`pending` < `min_pending_candidates`) is always an expansion trigger while the run continues — see Deep Expansion Protocol in `SKILL.md`.

Toggle at runtime without a config-drift warning:

```powershell
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --expand-after-goals
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --smoke-commands 'python -m compileall -q .'
python <this-skill>/scripts/autopilot_state.py config-set --repo <repo> --no-expand-after-goals
```

`config-set` accepts several field flags in one call; every invocation rewrites
`.autopilot/config.json` and refreshes the state config fingerprint (no
config-drift warning). Settable fields: `--expand-after-goals`/`--no-expand-after-goals`,
`--candidates-per-round N`, `--commit-every-rounds N`, `--verify-every-rounds N`,
`--checkpoint-every N`, `--max-rounds N`/`--clear-max-rounds`,
`--max-minutes N`/`--clear-max-minutes`, `--max-tokens N`/`--clear-max-tokens`,
`--deadline EXPR`/`--clear-deadline` (same expression parser as init),
`--push`/`--no-push`, `--scan-secrets`/`--no-scan-secrets`, `--predicted-ratchet`/`--no-predicted-ratchet`, `--report-lang zh|en`,
`--max-blocked-in-a-row N`/`--clear-max-blocked-in-a-row`,
`--max-expansion-waves N`/`--clear-max-expansion-waves`,
`--dashboard`/`--no-dashboard`/`--dashboard-port N`,
`--check-commands CMD`/`--clear-check-commands`,
`--smoke-commands CMD`/`--clear-smoke-commands`,
`--profile NAME`, `--portfolio SPEC`/`--clear-portfolio`,
`--non-goal TEXT`/`--clear-non-goals`,
`--custom-scanner CMD`/`--clear-custom-scanners`,
`--custom-evaluator CMD`/`--clear-custom-evaluators`,
`--mine-exclude GLOB`/`--clear-mine-exclude`,
`--auto-archive-completed`/`--no-auto-archive-completed`.
Guard-rail fields (`branch_mode`, `allow_uncommitted_changes`, `allow_paths`/
`deny_paths`, `secret_patterns`, `track_state`) are deliberately
not settable at runtime — changing those mid-run requires editing the file by
hand, which surfaces the config-drift warning on the next `check`. The
verification commands are settable on purpose (`--check-commands` /
`--smoke-commands`) so a run whose verification is wrong can be corrected
without hand-editing; treat them as configuration, not as a guard-rail.

### review_threshold

Integer 1-5, default `null`. When set, `complete-round` requires a `--review-score` (self-assessment on the same 1-5 scale) at least as high, and records the score plus optional `--review-notes` in the round history. A score below the threshold is refused with an error — the round must be reworked or blocked. This turns the pre-commit self-review into a hard quality red line. `null` disables the gate.

### scan_secrets

Boolean, default `true`. When true, `commit` scans the **added lines** of the staged diff for secret-like content before committing and refuses on a match. Built-in patterns cover AWS access keys (`AKIA...`), private-key blocks, GitHub tokens (`ghp_`/`gho_`/`ghs_`/`ghu_`/`ghr_` and `github_pat_`), Slack tokens (`xox...`), Google API keys (`AIza...`), OpenAI-style `sk-...` keys (including `sk-proj-`/`sk-ant-`), JWTs (`eyJ...`), and `api_key = ...` assignments. The scan is line-based plaintext matching: secrets split across lines or wrapped in Base64 stay outside its reach. If `git diff` fails during the scan, the helper **fails closed** (treats the scan as dirty) instead of allowing the commit. Bypass a false positive with `commit --allow-secrets`, or disable entirely by setting this to `false` (`check` then surfaces a standing warning). Run `secret-scan` at any time to check the staged diff without committing. Use `secret_patterns` to add repository-specific regexes.

### secret_patterns

Array of regex strings, default `[]`. Extra patterns appended to the built-in secret scan. Each pattern is matched against every added line of the staged diff; the commit helper reports the file and matched text when refusing. Patterns are treated as regular expressions, so escape literal dots.

### type_saturation_threshold

Integer, default `2`. After this many candidates of the same `type` have been completed, `backlog-rank` downweights further same-type pending candidates by logarithmic decay with a hard floor (`max(0.35, 1.0 - 0.12 * log2(1 + max(0, completed - threshold)))` in the default `ranking_mode: expected`; `0.85` power decay in `classic`). Saturation dents the diversity signal but must never veto a genuinely valuable candidate of the dominant type. This stops the loop from grinding out the same low-hanging-fruit category forever. Set to a large number to disable. An explicit `null` falls back to the default `2` — the validator tolerates it, and it must not degrade to a zero threshold (which would saturate every type).

### ranking_mode

String, default `"expected"`. How `backlog-rank` scores candidates:

- `expected` (default): expected **value per round** — the scarce resource in a run is rounds, not effort. Score = `value × success_rate (1 − blocked_rate of the type) × calibration (review_avg / value_avg of the type, clamped 0.6-1.5; a type with fewer than 3 resolved samples borrows the run-wide global review/value ratio once that has ≥3 samples) × unlock_bonus (1 + 0.15 × pending candidates that depend on this one) × risk_factor × saturation × mix_penalty (1 − 0.3 × pending share of the type) ÷ effort_cost (free within the round's batch width, then `1 + 0.15 × (effort − width)` beyond it — a candidate that still fits this round's batch must not lose to a lighter one that would leave the batch idle)`. The risk factor tightens as the round budget is consumed (`risk_weight` 0.05 → 0.15), so early rounds take swings and late rounds play it safe.
- `classic`: the legacy `value / effort` ratio with fixed risk/saturation/blocked discounts.

Every `backlog-rank` entry carries a `score_breakdown` exposing each factor, plus `selected` (the recommended round batch), `below_floor`, `unlocks`, and `ready`/`blocked_by`. Three view flags keep the loop's per-round read small without changing any score: `--pending-only` (drop completed/blocked history), `--top N` (keep the ranked head to N as context; entries the scheduler `selected` are always included even when quotas push them past position N — the batch must never be invisible to the loop — and any truncation is announced on stderr), `--brief` (drop `score_breakdown`, free text and timestamps, keep the fields the loop acts on).

### min_candidate_value

Integer 1-5, default `3`. Pending candidates whose (resolved) value is below this are demoted: `below_floor: true`, ranked after same-score above-floor candidates, and such quick-wins only fill slots the main pool left open in the recommended batch (subject to the same origin quotas and the 40% cutoff). `begin-round` prints a warning when several below-floor candidates are picked in one round, and refuses an empty `--candidate-id` round while only below-floor candidates are ready. Set to `null` to disable the floor.

### max_same_type_per_round

Positive integer, default `2`. Diversity quota used when marking the recommended round batch (`selected: true`): at most this many candidates of the same type are included per round. The batch cutoff uses 40% of the FIRST SELECTED entry's score as its base and only prunes below-floor entries — above-floor candidates stay eligible until the batch is full. Ready above-floor entries skipped by a constraint carry `cut_reason` (`quota`/`late_run`/`type`/`cutoff`, or `batch_full`), which `check` surfaces as `selected_empty_reason` (the `cut_reason` values plus `floor`) when the batch comes back empty. Set to `null` to disable the quota.

### min_pending_candidates

Non-negative integer, default `3`. When the backlog has fewer than this many `pending` candidates, `check` sets `action_hint: "expand"` and warns the agent to run Deep Expansion (spawn explore subagents, `backlog-add`) instead of idling or treating the thin backlog as a stop. Pending count of `0` always triggers the expansion warning while the run continues. Set to `0` to disable the thin-backlog trigger (empty backlog still warns). Init flag: `--min-pending-candidates N`.

### max_predicted_per_round

Non-negative integer or `null`, default `1`. Anti-noise quota for direction-seed predictions (刀 B): at most this many `predicted`-origin candidates may enter one recommended round batch (`selected`). The `expansion` origin has its own separate quota (`max_expansion_per_round`) — expansion work already passed the main agent's value gate, while a prediction is still an unproven hypothesis. Predicted candidates also carry a `confidence` (0.5-1.0, default 0.75; expansion with evidence defaults to 0.9) that discounts their score, observed work wins score ties, and in the late run (progress > 0.7) predicted work is cut entirely while observed candidates remain ready (expansion is not cut). Predicted candidates keep their own blocked/review sub-account, so consecutive failures sink future predictions without contaminating the observed work's per-type statistics; with fewer than 3 resolved predictions the score uses a conservative prior (type success rate × 0.75). `ranking_mode: classic` ignores every prediction factor. Set to `null` to disable the quota. Init flag: `--max-predicted-per-round N`. Tune this (or the confidence defaults) only from the predicted sub-account's hit-rate samples in `report` — not from intuition.

### predicted_ratchet

Boolean, default `false`. The prediction ratchet (1.16 机制二): when `true`, the effective predicted quota escalates with the prediction account's proven hit rate — the single outlet is `effective_predicted_quota`. Escalation is **ratchet-only**: static `null` (uncapped) stays `null` and static `0` (explicit ban) stays `0`, only a static quota of ≥1 participates. Tiers (module constants, not configurable): done ≥ 3 predictions with success rate ≥ 0.6 and calibration ≥ 1.0 → quota at least 2; done ≥ 8 with success rate ≥ 0.7 and calibration ≥ 1.0 → at least 3. Calibration ≥ 1.0 is a prerequisite of BOTH tiers (the ladder is monotone: qualifying for 3 implies qualifying for 2) — predictions reviewed below their claimed value are systematically over-optimistic and earn no escalation, however many samples they have. With fewer resolved predictions (a fresh run) the static value applies. The late-run valve is orthogonal and unaffected. Init flag: `--predicted-ratchet` / `--no-predicted-ratchet`; runtime: `config-set --predicted-ratchet`.

### max_expansion_per_round

Non-negative integer or `null`, default `null` (uncapped). Quota for `expansion`-origin candidates per recommended round batch, kept separate from `max_predicted_per_round`: expansion candidates were judged valuable by the main agent before entering the backlog, so they are not discounted by default and are not cut in the late run. Set an integer to cap how many expansion candidates join one batch. Init flag: `--max-expansion-per-round N`.

### max_expansion_waves

Non-negative integer, default `null` (unlimited). Caps how many Deep Expansion waves a run may record. It exists because `max_tokens` cannot see subagent spend: that estimate is derived from the run's diff (`500 + 12 x changed lines + ...`), and a wave's tokens are spent inside subagents, never in a diff. Without a wave cap, an `expand_after_goals` run or a thin-backlog run can spend arbitrarily more than its configured budget while every `check` reports the budget as healthy. Counting is monotonic (`state.expansion_wave_seq`), independent of the 20-entry rolling window in `state.expansion_waves`. `check` reports `expansion_budget` (`waves_used`/`max_waves`/`waves_left`) and warns once the cap is reached; `expansion-record` refuses to record past it and points at `config-set --max-expansion-waves N`. Unlike the other guard-rail fields this one is settable at runtime on purpose: hitting a cap mid-run needs an escape hatch that is not "stop the run". Init flag: `--max-expansion-waves N`.

### max_blocked_in_a_row

Integer. Default `2`. Hard stop after this many consecutive blocked rounds, checked by the state helper rather than only by agent judgment. `0` means the run is born stopped — the 0/0 streak satisfies the condition before the first round can open (a legal but harsh choice — the configurator owns that); a negative value is rejected by validation. Settable at runtime: `init --max-blocked-in-a-row N` and `config-set --max-blocked-in-a-row N` / `--clear-max-blocked-in-a-row`.

### check_commands

Array of strings, default `[]`. Exact verification commands to run on each verification round (for example `["pytest", "python -m py_compile ."]`). When set, the agent prefers these over re-discovering test/build/lint commands, making rounds deterministic and reproducible. Full verification runs every `verify_every_rounds` rounds and always on a commit round. The agent runs them; the helper does not execute them itself. If a command in this list does not exist, treat that as a stop-and-ask condition rather than fixing a nonexistent command.

### smoke_commands

Array of strings, default `[]`. Cheap checks to run between verification rounds (for example `["python -m compileall -q ."]`). They exist because the loop verifies fully only every `verify_every_rounds` rounds, and an improvised smoke check differs per round and leaves no trace in the config — declare one once and every round runs the same thing. A smoke command must stay syntax/type-level (`python -m compileall`, `node --check`, `cargo check`, `go vet`): anything that runs the test suite is the full verification wearing a cheaper name. A passing smoke run is never proof of correctness and never excuses skipping the full set on a verify/commit round. `detect-verify` prints `smoke_recommended` for the repo's technology; record it with `config-set --smoke-commands '<cmd>'` or `--clear-smoke-commands`. Init flag: `--smoke-commands CMD` (repeatable).

### track_state

Boolean. Default `false`. When `false`, `.autopilot/` is added to `.git/info/exclude` and never committed. Set `true` to version the autopilot state, backlog, and config (useful for sharing a run in a PR). The skill will still not stage `.autopilot/` files on its own.

### allow_paths / deny_paths

Arrays of fnmatch globs, default `[]`. When either is non-empty, `commit` refuses to stage any file that violates them. A path is denied when `deny_paths` matches it, and (when `allow_paths` is non-empty) only paths matching `allow_paths` may be committed. Patterns match against the full path and the basename, so `*.secret`, `config/`, and `**/keys/*` all work. This is the trust gate for fully autonomous runs: seed it with `init --allow-path <glob>` / `--deny-path <glob>` (repeatable).

### report_lang

String, default `"zh"`. Language for generated reports and the automatic 10-round phase report: `"zh"` (Chinese) or `"en"`. Override per call with `report --lang`.

### profile

String, default `"auto"`. Domain profile controlling tailored audit/generative lens hints, verify/smoke hints, capability hints, and specialist-skill delegation guidance. Valid values: `auto`, `python-pkg`, `node-web`, `rust-cli`, `go-service`, `game-project`, `data-ml`, `docs-content`, `generic`. Inspect with `profile --repo <repo>`.

### non_goals

Array of strings, default `[]`. Explicit scope exclusions surfaced in `round-prep` to keep divergent expansion anchored and prevent feature bloat. Set via `init --non-goal` (repeatable) or `config-set --non-goal` / `--clear-non-goals`.

### portfolio

Object or `null`, default `null`. Optional lane-allocation weights `{"exploit": float, "growth": float, "explore": float}` (all non-negative finite numbers summing > 0). When set, `_mark_selection` reserves `explore`-lane seats in each recommended batch so high-upside experiments are not starved by risk/confidence discounts. Pass via `--portfolio 0.7,0.2,0.1` or JSON. `null` preserves standard ranking selection.

### custom_scanners

Array of strings, default `[]`. Local scanner commands executed safely (`shlex.split`, `shell=False`) during `mine`. Stdout may be a JSON array or JSON Lines of finding objects (`title`, `reason`, `evidence`, `type`, `value`, `effort`, `risk`, `file`, `line`), ingested as `kind: "plugin"` candidates through standard deduplication.

### custom_evaluators

Array of strings, default `[]`. Local evaluator commands executed safely (`shlex.split`, `shell=False`) by `eval-run`. Stdout emits a JSON object mapping metric names to finite numbers (e.g. `{"coverage": 82.4, "p95_ms": 14.2}`); results and round-over-round deltas persist in `state.eval_metrics` and surface in retrospectives.

### mine_exclude

Array of fnmatch/directory globs, default `[]`. Project-specific paths excluded from deterministic mining (`markers`, `swallowed`, `syntax`, `test-gap`, `dead-export`, `hotspot`) and the dashboard `project_map` scan, reusing `guard.path_allowed` semantics (e.g. `"preview/"`, `"generated/**"`, `"*.pb.go"`). Universal generated/minified patterns and nested git repos are skipped automatically without needing entries here. Set via `init --mine-exclude` (repeatable) or `config-set --mine-exclude` / `--clear-mine-exclude`.

### auto_archive_completed

Boolean, default `false`. When `true`, `finish` automatically runs `backlog-archive`, moving `completed`/`blocked` items to `.autopilot/archive/backlog-<run_id>-<ts>.json` so long-lived repos keep `backlog.json` lean.

### dashboard

Object, default `{"enabled": false, "auto_open": true, "port": 0, "domain_map": null}`. Configuration for the read-only observation dashboard — the local web panel that opens when a run starts (see the observation-deck section in [SKILL.md](../SKILL.md)). Fields:

- `enabled` (boolean, default `false`) — spawn the dashboard server when `begin-round` opens a round. The loop never depends on the panel: a dashboard failure only warns in `log.jsonl` and on stderr, never blocks the round.
- `auto_open` (boolean, default `true`) — open a browser tab once when the server spawns.
- `port` (integer 0-65535, default `0`) — TCP port for the 127.0.0.1-only HTTP server; `0` picks a random free port. A port already in use makes the spawn fail (harmless warning); prefer `0` unless you need a stable URL.
- `domain_map` (object or `null`, default `null`) — map file paths to panel domains as `"<path prefix>": {"name": "<domain>", "meaning": "<what this domain is for>"}` (`meaning` optional). Longest matching prefix wins and takes priority over the builtin heuristics (which know only generic `test`/`docs`/`scripts` prefixes). Use it to name the real capability domains of *your* project so the evolution tree means something.

Runtime flags: `config-set --dashboard` / `--no-dashboard` toggle `enabled`; `config-set --dashboard-port N` sets the port. There is no `init --dashboard` on purpose — enable the panel via config-set once you actually want to watch a run.

Dogfooding example (the mapping this repository uses for itself — `scripts/autopilot/` implied in every prefix):

```json
{
  "dashboard": {
    "enabled": true,
    "auto_open": true,
    "port": 0,
    "domain_map": {
      "scripts/autopilot/miner.py": {"name": "供给与探矿", "meaning": "把仓库事实变成有证据的候选"},
      "scripts/autopilot/state.py": {"name": "核心循环", "meaning": "状态机：轮的开关与停止条件"},
      "scripts/autopilot/commands.py": {"name": "核心循环", "meaning": "全部 CLI 命令实现"},
      "scripts/autopilot/config.py": {"name": "核心循环", "meaning": "配置 schema 与校验"},
      "scripts/autopilot/io.py": {"name": "核心循环", "meaning": "时间/JSON/git/锁底层"},
      "scripts/autopilot/cli.py": {"name": "核心循环", "meaning": "参数解析与分发"},
      "scripts/autopilot/guard.py": {"name": "核心循环", "meaning": "提交路径白名单闸门"},
      "scripts/autopilot/agent.py": {"name": "核心循环", "meaning": "运行时 agent 探测"},
      "scripts/autopilot/verify.py": {"name": "核心循环", "meaning": "验证命令发现"},
      "scripts/autopilot/dashboard.py": {"name": "观察台", "meaning": "生命周期/HTTP 服务/快照缓存"},
      "scripts/autopilot/dashboard_data.py": {"name": "观察台", "meaning": "纯函数快照管道"},
      "scripts/autopilot/dashboard.html": {"name": "观察台", "meaning": "零依赖前端页面"},
      "scripts/test_": {"name": "质量防护", "meaning": "回归防护网：改坏了立即知道"},
      "references/": {"name": "文档与知识", "meaning": "agent 与人共同的知识面"},
      "SKILL.md": {"name": "文档与知识", "meaning": "技能契约"},
      "README.md": {"name": "文档与知识", "meaning": "项目门面"},
      "CHANGELOG.md": {"name": "文档与知识", "meaning": "发布史"},
      "docs/": {"name": "文档与知识", "meaning": "设计文档"}
    }
  }
}
```

## Example

```json
{
  "goals": [],
  "max_rounds": 5,
  "max_minutes": 30,
  "deadline": "2026-08-10T08:00:00+08:00",
  "max_tokens": 80000,
  "max_round_scope": 400,
  "allow_uncommitted_changes": false,
  "push": false,
  "branch_mode": "feature",
  "commit_message_prefix": "autopilot",
  "retries_per_round": 3,
  "candidates_per_round": 4,
  "commit_every_rounds": 5,
  "verify_every_rounds": 3,
  "checkpoint_every": 6,
  "expand_after_goals": true,
  "review_threshold": 3,
  "max_blocked_in_a_row": 2,
  "check_commands": ["pytest", "npm run lint"],
  "smoke_commands": ["py -3.13 scripts/test_autopilot_state.py --smoke"],
  "max_expansion_waves": null,
  "track_state": false,
  "allow_paths": ["src/", "tests/"],
  "deny_paths": ["*.secret", "**/keys/**"],
  "scan_secrets": true,
  "secret_patterns": [],
  "type_saturation_threshold": 2,
  "report_lang": "zh",
  "ranking_mode": "expected",
  "min_candidate_value": 3,
  "max_same_type_per_round": 2,
  "min_pending_candidates": 3,
  "max_predicted_per_round": 1,
  "predicted_ratchet": false,
  "max_expansion_per_round": null,
  "dashboard": {"enabled": false, "auto_open": true, "port": 0, "domain_map": null}
}
```

## Backlog File

`.autopilot/backlog.json` stores improvement candidates and is managed by the state helper.

Useful commands:

```powershell
python <this-skill>/scripts/autopilot_state.py backlog-add --repo <repo> --title "<title>" --reason "<reason>" --value 4 --effort 2 --type refactor --risk 2 --depends-on candidate-002
python <this-skill>/scripts/autopilot_state.py backlog-list --repo <repo>
python <this-skill>/scripts/autopilot_state.py backlog-rank --repo <repo> --pending-only --top 5 --brief
```

Each candidate tracks:

- `id`, `title`, `reason`
- `type` (`bugfix|feature|refactor|perf|test|docs`, default `feature`)
- `risk` (1-5, default 1) and `depends_on` (ids that must be completed first)
- `value` (1-5) and `effort` (1-5) used for the base value/effort score
- `status`: `pending`, `picked`, `completed`, or `blocked`
- `round` and timestamps
- when promoted from a direction seed: `from_seed` (the seed id) and `hypothesis`

`backlog-rank` sorts pending, dependency-**ready** candidates by score and marks the recommended round batch (`selected`). In the default `ranking_mode: expected` the score is expected value per round (see the `ranking_mode` section above); `ranking_mode: classic` uses the legacy `value / effort` ratio discounted for `risk` (`max(0.5, 1.0 - 0.08 * (risk - 1))`), type saturation (`0.85 ** max(0, completed_of_type - type_saturation_threshold)`), and blocked history (`0.9 ** blocked_of_type`). Candidates whose `depends_on` is not yet satisfied are marked `"ready": false` with a `blocked_by` reason and ranked after ready candidates. Every entry carries a `score_breakdown` so the ranking is transparent. The per-type counts (including the learned value calibration) come from the backlog and are also persisted to `state.type_stats`; the retrospective ignores that snapshot and computes fresh from the backlog, `check` surfaces any snapshot drift as `type_stats_drift`, and the next `begin-round` reconciles it with a `warn` audit event. `begin-round` refuses to pick a candidate whose deps are unresolved.

`begin-round` marks the chosen candidate(s) `picked` (`--candidate-id` is repeatable for multi-candidate rounds); the helper updates each one to `completed` or `blocked` when the round closes, and back to `pending` on `cancel-round`. Legacy string flags `--impact` and `--effort-level` are still accepted and mapped to numeric scores.

Candidates can be rescored or re-queued with `backlog-update` (update `--title`, `--reason`, `--value`, `--effort`, `--type`, `--risk`, `--depends-on`, or `--status`) and removed with `backlog-remove`:

```powershell
python <this-skill>/scripts/autopilot_state.py backlog-update --repo <repo> --id candidate-001 --value 5 --effort 1 --type bugfix
python <this-skill>/scripts/autopilot_state.py backlog-remove --repo <repo> --id candidate-001
```

## Direction Seeds (Post-Goal Prediction)

`goal-met` can record *direction seeds* — predicted follow-up work ("because we shipped A, B is next") — alongside the completed goal. Seeds live in `state.json` under `goal_seeds` (bounded at 50, text capped at 500 chars); each completed goal also gets a structured snapshot in `goal_events` (bounded at 20): recent commit topics, saturated types, the round's candidates, unlocked capabilities, and the ids of the seeds it spawned. `completed_goals` remains a plain string array, and state files written by schema v5 are migrated on read.

```powershell
python <this-skill>/scripts/autopilot_state.py goal-met --repo <repo> --goal "<goal>" --round <n> --next-step "<follow-up>" --next-step "<follow-up 2>" --unlocked-capability "<capability>"
```

- `--round <n>` — the round that completed this goal; must not exceed the highest completed round (anchors pointing at rounds pruned from the 100-entry history window still count). Without it the goal event is recorded `unverified: true` and the "all goals met" stop is withheld (`check` lists the goals under `goals_unverified`)
- `--evidence` — audit-only note on how you know the goal is met (recorded on the goal event, not scored)
- `--next-step` (repeatable) — one direction seed per occurrence; `type` defaults to the first non-saturated type, `value` to 4, `effort` to 2, `risk` to 1
- `--seed-type` / `--seed-value` / `--seed-effort` — override the defaults; the three flags apply to EVERY seed produced by the same `goal-met` call, so per-seed values need separate calls (or `backlog-update` after promotion)
- `--no-auto-context` — the verification event ALWAYS lands (since 1.14); this flag only blanks the automatic context fields (`commit_shas`/`candidate_ids`/`recent_commit_topics`/`saturated_types`), and the success message says so explicitly (`context blanked`). Combine with `--round <completed>` to anchor verification without the context snapshot.
- Repeating a `goal-met` with the same goal and the same `--next-step` titles does not duplicate seeds; each seed carries `source_event_id`, and the event records the last completed round's commit SHA(s) in `commit_shas`
- `seed-reject --id <id> --reason "<why>"` — an open seed whose evidence died in the check is marked `rejected` (terminal) and leaves the open-seeds list, so the Wave 0 exception in `SKILL.md` can fire

A seed moves through `open → promoted → verified` or `open → promoted → refuted`:

- `backlog-add --from-seed <id>` promotes it into a candidate (title/type/value/effort/risk default to the seed; explicit flags override). Only `open` seeds can be promoted.
- `complete-round` on the promoted candidate's round marks the seed `verified`; `block-round` marks it `refuted` with the block reason stored as `outcome` notes (failed hypotheses never re-enter the pool to game the statistics); `cancel-round` returns it to `open`.

In the expand phase (`check` reports `"phase": "expand"`), the `--brief` payload carries an `expansion` object with a stable key set — `seeds` (open seeds with `id`/`title`/`type`/`from_capability`/`source_goal`/`status`; `[]` when none), `completed_goals`, `recent_types`, `saturated_types`, `underused_types`, `suggested_themes`, `min_pending_candidates`. In the iterate phase the key is absent and the `check --brief` output shape is unchanged. See the Post-Goal Direction Prediction chapter in `SKILL.md` for the Wave 0 protocol.

Anti-noise scoring (刀 B): a promoted candidate carries `origin: "predicted"`, `confidence` (default 0.75, clamp 0.5-1.0 — explicit `--confidence` overrides), `based_on` (the seed's source goal; a met goal gives a ≤1.08 goal-chain bonus), and `evidence` (audit only, not scored). `backlog-add --origin predicted --confidence 0.8 --based-on "<goal>" --evidence "<note>"` tags any candidate manually; `expansion` origin marks lens-scouted work. The run `report` lists the seeds and the predicted sub-account hit rate (「方向假设」section).

## State File

`.autopilot/state.json` tracks:

- `schema`, `run_id`, `repo`, `branch`, `origin_branch`
- `started_at`, `last_activity_at` (rolling window for `max_minutes`)
- `deadline` (config): absolute ISO-8601 timer stop; see the `deadline` field above
- `round`, `round_seq`, `completed_rounds`, `blocked_rounds`, `cancelled_rounds`, `reverted_rounds` (cancelled and reverted rounds advance the round-number counter so numbers are never reused; aborted zero-work rounds consume a number but appear only in `history`/`aborted_rounds`)
- `deferred_paths` (run-level deferred-file ledger), `lenses_used_all` (cross-window lens union), `mining_runs`, `expansion_waves`, `expansion_wave_seq`, `field_test_runs` (external field-test ledger, bounded at 20)
- `current_round`, `history`, `completed_goals`, `goal_events`, `goal_seeds` (direction seeds — see the section above; migrated into older state files automatically)
- `estimated_tokens_used`
- `type_stats` (per-type completed/blocked/blocked-rate/avg-effort/avg-value, refreshed on every round close; a snapshot that drifts from the backlog ledger is reported by `check` as `type_stats_drift` and recomputed on the next `begin-round`)
- `stop_reason` and `finished_at`

`repo` is refreshed to the path used on each invocation, so a moved or re-cloned repository resumes correctly. Older state files are migrated automatically on read. Do not hand-edit `state.json` while a run is active; use the helper commands.

`history` entry capture semantics: `touched_files`/`deferred_dirty_files` reflect what was still uncommitted at round close. On a flush round where `commit` ran before `complete-round`, `touched_files` is empty by design — batch attribution lives in `batch_commit_sha` (backfilled onto the deferred rounds by the flush) plus each deferred round's own `deferred_dirty_files`; `candidate_ids` (since 1.12.2) carries the round's full candidate batch so a round replays from history alone, and the legacy scalar `candidate_id` keeps only the FIRST id for older consumers — read `candidate_ids` for the batch.

## State Helper Commands

- `init` — create config + state (+ optional feature branch). Flags cover every config field: `--goal`, `--goals-from-prompt`, `--max-rounds`, `--max-minutes`, `--deadline`, `--max-tokens`, `--max-round-scope`, `--branch-mode`, `--allow-uncommitted-changes`/`--no-allow-uncommitted-changes`, `--track-state`/`--no-track-state`, `--check-commands`, `--smoke-commands`, `--push`/`--no-push`, `--commit-message-prefix`, `--retries-per-round`, `--candidates-per-round`, `--commit-every-rounds`, `--verify-every-rounds`, `--checkpoint-every`, `--expand-after-goals`, `--review-threshold`, `--scan-secrets`/`--no-scan-secrets`, `--secret-pattern`, `--type-saturation-threshold`, `--ranking-mode`, `--min-candidate-value`, `--max-same-type-per-round`, `--min-pending-candidates`, `--max-predicted-per-round`, `--predicted-ratchet`/`--no-predicted-ratchet`, `--max-expansion-per-round`, `--max-expansion-waves`, `--max-blocked-in-a-row`, `--profile`, `--non-goal`, `--portfolio`, `--custom-scanner`, `--custom-evaluator`, `--mine-exclude`, `--auto-archive-completed`/`--no-auto-archive-completed`, `--allow-path`, `--deny-path`, `--report-lang`, `--force`.
- `read`, `check`, `diagnose` — inspect state, stop conditions, and repository/git health. `check --brief` returns loop-driving fields only: `continue`/`stop_reason`/`warnings`/`goals_met`/`phase`/`backlog` (`pending`/`ready`/`min_pending_candidates`/`needs_expansion`)/`type_stats_drift` ({} when in sync)/`action_hint` (`work`|`mine`|`expand`|`stop`)/`next_verify_round`/`next_commit_round`/`next_checkpoint_round`/`blocked_streak`/`aborted_rounds`/`round_progress`/`selected_count`/`selected_empty_reason`/`goals_unverified`/`expansion_budget`/`wave_no`/`lenses_used`/`lenses_unused`/`leap` (`profile`/`generative_lenses_used`/`generative_lenses_unused`/`review_health`/`ideas_due`/`experiments`)/`analysis`/`mining`/`budget` (`remaining_minutes`/`deadline_remaining_minutes`) (saves tokens in the loop). In the expand phase an `expansion` object with open seeds and type context is appended (see Direction Seeds above).
- `detect-agent` — detect the runtime agent (opencode / claude-code / codex / generic) and print adaptation context. Honors a `SKILL_DIR` environment variable for the reported skill directory.
- `begin-round`, `complete-round`, `block-round`, `cancel-round` — round lifecycle. `begin-round` enforces the clean-tree rule, refuses to pick candidates with unresolved `depends_on`, and refuses to reuse round numbers; `--candidate-id` is repeatable so one round can pick multiple backlog candidates (`candidates_per_round`). `complete-round` accepts an optional `--commit-sha` (omit it on deferred commit rounds when `commit_every_rounds > 1`), an optional `--review-score`/`--review-notes` (pass a score every round — it feeds the value calibration; enforced only when `review_threshold` is set) and `--below-threshold` (records a below-threshold round as completed with its low score, without counting blocked — the only in-run exit once `max_blocked_in_a_row` fires), auto-writes a phase report (`.autopilot/phase-report-round-<N>.md`, in the configured `report_lang` — Chinese by default) every 10 completed rounds, and refreshes `state.type_stats`. A `cancel-round` with zero work (no tree delta, no commit, under 10 minutes) records an `aborted` round that consumes no round budget and no token base.
- `commit` — staged-change check, git identity check, path whitelist check (`allow_paths`/`deny_paths`), secret scan (`scan_secrets`, bypassable with `--allow-secrets`), scope guard (including binary files), open-round requirement (always enforced unless `--round <n>` is passed explicitly; what batched mode skips is only the dirty-start check), and prefix message building.
- `undo-round` — `git revert` a bad commit (never rewriting history), record a `revert` history entry, and advance the round counter.
- `goal-met`, `finish` — goals and run closure. `goal-met` accepts `--round`/`--evidence` (verification anchor; omitting `--round` marks the goal unverified) and `--next-step`/`--unlocked-capability`/`--seed-*` to record direction seeds (see Direction Seeds above). `finish` auto-cancels any still-open round, writes `.autopilot/retrospective.md`, and returns to the origin branch in feature mode; while no stop condition is reached and value>=floor ready candidates remain it is refused unless `--force` is passed (a forced finish logs `finish-forced`). `finish` also accepts `--archive-reports`: copies the phase reports and the retrospective into `docs/autopilot/` so the run's record survives the merge (`.autopilot/` itself stays out of version control). `config-set` rewrites any settable config field (cadence, budgets with `--clear-*` twins, deadline, push, secret scan, report language, `check_commands`, `smoke_commands` — see the config-set example above) and refreshes the state config fingerprint.
- `report` — print (or write with `--output`) a deterministic markdown run report; `--lang zh|en` overrides `report_lang`.
- `retrospective` — print (or write with `--output`) the run-level retrospective: per-type stats, blocked rounds, verification commands, and the next ready candidate.
- `detect-verify` — scan repo entry points and recommend `check_commands` (including `gitleaks`/`detect-secrets` when installed); `--apply` writes them into the config. It also reports `smoke_recommended` (syntax-level checks per detected technology) as a suggestion only — record one with `config-set --smoke-commands`, never by promoting it into `check_commands`.
- `round-prep` — the loop's round start in one call: the `check` payload plus `candidates` (brief form, `candidates_per_round + 1` as the context head, with `recommended` ids, `recommended_overflow` and `withheld`), the cached analysis when fresh, the standing `directives`, `open_round` and `next_round_number` (from `round_seq`, the sequence `begin-round` uses). `candidates` always contains the whole `recommended` batch: origin/type quotas can select entries that rank below the head, and hiding them made the loop open rounds with a fraction of the batch (`recommended_overflow` counts the members added back beyond the head). Replaces check + analysis-load + backlog-rank + directive-list for a round-opening agent; `check --brief` alone is still the cheapest stop-condition probe.
- `mine` — deterministic repo mining into backlog candidates via eight scanners (`markers`/`swallowed`/`syntax`/`test-gap`/`hotspot`/`dead-export`/`docs-drift`/`user-gap`; user-gap yields feature-type supply from documented-but-missing commands/flags and roadmap items; hotspot reads pre-run history only — the run's own commits are work in progress, not pre-existing churn); `--apply` writes deduped, evidence-backed candidates (`from_mine`, evidence `kind | file:line`), `--kind K` filters one scanner, `--limit N` caps per-kind results (explicit `0` returns nothing). Every non-dry-run invocation appends to `state.mining_runs` (bounded at 20; records `findings`/`applied`/`new`/`apply`); `check` surfaces the `mining` payload (`runs`/`last_findings`/`last_applied`/`exhausted`) and sets `action_hint: "mine"` when the backlog is thin and mining is stale or never ran. Exhaustion means two consecutive runs with zero **new** findings — a repo with resident findings is never exhausted, and never-mined is not exhausted. Read-only probes (no `--apply`) that found nothing still count as zero-new evidence, but probes that found something do not: without `--apply` nothing enters the backlog, so their new-count would misread as churn forever.
- `analysis-save` / `analysis-load` — persist and read the repository-analysis cache in `.autopilot/analysis.json`; the cache auto-invalidates when HEAD or `.autopilot/config.json` changes. `check` surfaces the cache state in its `analysis` payload (`status`: missing/fresh/stale, `reason`, `commits_behind`) and warns when an expansion is due while the cache is >=3 commits stale.
- `expansion-record` — record one Deep Expansion wave's lens set into `state.expansion_waves` (bounded at 20, oldest trimmed) and bump the monotonic `state.expansion_wave_seq`. Refused once `max_expansion_waves` is reached. Lenses may come from the 16 Audit Lenses (`EXPANSION_LENSES`) or 8 Generative Lenses (`GENERATIVE_LENSES`); each track keeps its own union (`lenses_used_all` / `generative_lenses_used_all`). An unknown lens exits 2. Pass `--findings N --applied M` so lens waves are comparable with `mine` runs.
- `profile` — inspect the resolved domain profile (`auto` or configured) and its tailored audit/generative lenses, verify hints, capability hints, and specialist-skill delegation hints.
- `idea-add` / `idea-list` / `idea-resolve` / `idea-recombine` — manage `.autopilot/ideas.json` (falsifiable hypotheses, `killed` cemetery preventing reinvention, `dormant` trigger expressions `completed>=N`/`rounds>=N`/`has_file:path`/`profile:name`, and `A × B` cross-domain recombination prompts).
- `capability-add` / `capability-list` / `capability-gaps` — manage `.autopilot/capabilities.json` and surface uncovered dimensions across the 8 orthogonal expansion operators (`batch`, `resume`, `configurable`, `preview-undo`, `export-viz`, `error-recovery`, `observability`, `compose`).
- `eval-run` — run configured `custom_evaluators` (`shell=False`) and record numeric metrics with round-over-round deltas in `state.eval_metrics`.
- `backlog-archive` — move `completed`/`blocked` items out of `backlog.json` into `.autopilot/archive/`.
- `round-start` — one-shot `round-prep` + automatic selection + `begin-round` (supports `--mode implement|spike|simplify|user-walk`, `--hypothesis`, `--falsify-by`, `--allow-empty`).
- `field-test-record` — ledger one external field-test run (the skill run unattended against a TARGET repo) into `state.field_test_runs` (bounded at 20, oldest trimmed): `--target-repo` (required), `--rounds N`, `--types-completed bugfix,feature`, `--verdict passed|failed|mixed` (required; free-text outcomes cannot be reconciled), `--notes`. Post-hoc bookkeeping — no subagent-spend cap. Deliberately NOT part of `expansion_waves`: lens validation, the `added` backfill (an external run never touches this backlog — folding it in would read as fake zero-yield evidence for `mining.exhausted`) and the wave cap are all the wrong semantics for an external run. This is the routine form of the 1.12.x validation campaign: every few runs, run the skill on a fresh repo and ledger the verdict so the external fitness signal accumulates.
- `directive-add` / `directive-list` / `directive-remove` — manage standing directives in `.autopilot/directives.json`; the loop must honor them in every round. `directive-list` prints each entry with its 1-based `index`; `directive-remove --index <n>` retires it (audit-logged).
- `secret-scan` — scan the staged diff for secret-like content and report findings (exit non-zero on a match).
- `backlog-add`, `backlog-update`, `backlog-remove`, `backlog-list`, `backlog-rank`, `backlog-pick` — backlog management (candidates carry `type`, `risk`, and `depends_on`; ranking defaults to expected value per round — see `ranking_mode`). `backlog-add --from-seed <id>` promotes a direction seed (see Direction Seeds above). `backlog-add` also refreshes `last_activity_at` so expansion scouting does not burn `max_minutes` without progress.
- `ensure-branch` — create or check out the autopilot feature branch
- `branch-gc` — delete local `autopilot/*` branches fully merged into `--base` (default: current branch, then `main`/`master`). Never deletes the checked-out branch, the active run's branch, unmerged work, or non-`autopilot/` names. Works without `state.json`. `init` also auto-prunes merged leftovers (`--no-prune` opts out).
- `push` — push the current branch to its remote using an explicit non-force refspec; refuses to run when `push: false`
- `dashboard` — the read-only observation panel's local server: `--serve` runs it in the foreground (the default; `--port N`, `--no-open` skips the browser tab) and `--stop` shuts a running server down. Bound to 127.0.0.1 only; it exits itself after 30 idle minutes. `begin-round` spawns it automatically (detached, reusing a live server, cleaning stale pid files) when `dashboard.enabled` is set — the loop never depends on it, a failed spawn is only a warning.

Every state-changing command accepts `--dry-run` to rehearse the action without touching `.autopilot/` or git.

## Runtime Agent Detection

`detect-agent` identifies which agent runtime is driving the session so the skill can adapt command syntax, the Python launcher, and path references:

```powershell
python <this-skill>/scripts/autopilot_state.py detect-agent --repo <repo> [--home <dir>]
```

Detection precedence:

1. `AUTOPILOT_AGENT` environment variable (`opencode`, `claude-code`, `codex`, or `generic`).
2. Runtime environment variables: `OPENCODE` → opencode, `CLAUDE_CODE` → claude-code, `CODEX` → codex.
3. Project marker file in the working directory: `opencode.json`, `CLAUDE.md`, or `AGENTS.md`.
4. Home-directory marker file.
5. `generic` fallback.

Output includes `agent`, `detected_by`, `shell`/`command_style` (`powershell` or `bash`), `python_cmd` (`python`/`python3`/`py`), `skill_dir`, and `agent_config`. The `--home` flag overrides the home directory used for marker detection, which is also useful for tests.

## Stop-Condition Enforcement

`begin-round` refuses to open a new round when any stop condition is already reached (all goals met without `expand_after_goals`, `max_rounds` counting completed+blocked+cancelled+reverted, `max_minutes`, `deadline`, `max_tokens`, `max_blocked_in_a_row`, or a finished run), so the loop cannot overrun its own limits. When the backlog has ready pending candidates, `begin-round` requires at least one `--candidate-id`.

`commit` requires an open round. It refuses to commit when no round is open unless `--round <n>` is passed explicitly, which prevents orphan commits after `cancel-round` or `block-round` from being committed with a misleading round number.

## JSON Output

State-changing commands accept `--json` and emit a single machine-readable result object `{ "ok": true, "message": "...", ...data }` on stdout instead of human text. This includes `init`, `commit`, `ensure-branch`, `finish`, `analysis-save`, `secret-scan`, and `report`/`retrospective` (JSON wraps the markdown as `markdown`). Informational lines are routed to stderr in JSON mode. Error cases emit `"ok": false` and exit with a non-zero code, so automation can branch on the code and the payload. `check`/`analysis-load`/`backlog-rank`/`backlog-list`/`read`/`diagnose`/`directive-list` always emit JSON.

## Audit Log

Every state-changing action is appended as a newline-delimited JSON line to `.autopilot/log.jsonl` (inside the excluded `.autopilot/` directory). Each entry records a timestamp, an `event`, a `status`, and event-specific fields, giving a replayable trail of init, rounds, commits, pushes, and backlog changes.

## Testing the Skill

Run `python <this-skill>/scripts/test_autopilot_state.py` to execute the unit + integration suite (it creates throwaway git repos in a temp directory). Also run `python -m py_compile <this-skill>/scripts/autopilot_state.py` as a syntax smoke check.
