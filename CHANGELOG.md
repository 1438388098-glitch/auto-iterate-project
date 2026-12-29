# Changelog

All notable changes to auto-iterate-project are documented here.

## 1.17.1 (2026-12-29)

Field-test hardening release driven by two live unattended audits (external
TS/React/Pixi game repo + clean isolated self-iteration subagent).

### Fixed

- **`miner.py` noise & nested-repo pollution**: `_iter_source_files` now uses
  `git ls-files --cached --others --exclude-standard -z` (honoring `.gitignore`
  and `.git/info/exclude`), skips nested git repositories, skips minified /
  hashed JS/CSS bundles, `android|ios/**/assets|public/**`, `preview/shots/`,
  and `docs/superpowers/reports/`, and excludes pure docs/images/json from
  churn `hotspot` rankings.
- **`dashboard_data.py` `project_map` noise**: skips `preview/shots/`,
  `docs/superpowers/`, `/assets/public/`, and minified files.
- **Cross-language JS/TS `test-gap`**: `scan_test_gap` now inspects exported
  symbols in `.ts`/`.tsx`/`.js`/`.jsx` files against `*.test.*`/`*.spec.*`/
  `__tests__/` instead of returning empty on Node/TS repos.
- **`agent.py` `detect_python()` & Antigravity detection**: passes the
  `shutil.which`-resolved executable path to `subprocess.run` (avoiding the
  Windows `CreateProcess` directory-shadow bug), prefers Python `>= 3.8` over
  EOL 3.6.x, and detects `antigravity` via environment signals before falling
  back to home markers.
- **`profiles.py` web game & real npm scripts**: detects `pixi.js`, `phaser`,
  `three`, `babylonjs`, `kaplay`, `kaboom`, and `excalibur` as `game-project`,
  and surfaces only scripts that actually exist in `package.json`.
- **Killed `spike` settlement accuracy**: `complete-round --outcome kill`
  stamps `resolution: "killed"` on attached candidates so type and origin
  settlements exclude falsified spikes from shipped completions; links to
  `--from-idea` when present (avoiding duplicate idea cards) and warns on
  `ideas.json` write errors instead of swallowing them.
- **Honest `origin` & `review_signal_health` accounting**: `backlog-add` now
  always writes `origin` explicitly (`observed` default), retrospectives report
  legacy missing origins as `untagged`, and `review_signal_health` deduplicates
  per round rather than inflating sample counts by batch width.
- **Stopped-state `check --brief`**: sets `selected_count: 0` and suppresses
  the "raise `candidates_per_round`" hint once `stop_reason` is reached.
- **Workflow friction & guardrails**: `begin-round` inherits `--title`/
  `--reason` from `--candidate-id` and warns on skipped `round-prep` or
  overridden `recommended` batches (using `.autopilot/last-prep.json`); warns
  on placeholder `user-walk` candidates, suppresses `[NEXT]` when insights were
  already captured during the round, adds `--unverified-visual` warning for
  unverified UI score `> 3`, adds `idea-resolve --notes` alias, and forwards
  `--candidate-id`/`--override-reason` on `round-start`.
- **Refactored atomic backups**: extracted shared `io.atomic_backup` used by
  `state.py`, `capabilities.py`, and `ideas.py` (net `-19` lines) and updated
  stale `3.6` comment in `io.py`.
- **`SKILL.md` rules**: forbids direct WIP commits straight to `main`, fake
  `docs` candidates for `user-walk`, skipping `round-prep`, meta-goals like
  "run 5 rounds", and unverified UI changes scored `4+`.

## 1.17.0 (2026-12-29)

Divergent & Leap Engine release plus confirmed bug fixes, cross-language mining,
doc-surface hygiene, and a 60%+ leaner CSO-compliant `SKILL.md`.

### Added (Divergent & Leap Engine)

- **Dual-track expansion**: 8 Generative Lenses (`GENERATIVE_LENSES` in
  `state.py`, mirrored in `references/generative-lenses.md`) rotate alongside
  the 16 Audit Lenses; `expansion-record` accepts both tracks and records
  separate cross-window unions (`lenses_used_all` /
  `generative_lenses_used_all`).
- **Four round modes** (`begin-round --mode` / `round-start --mode`):
  `implement` (default), `spike` (with `--hypothesis` / `--falsify-by`; closing
  with `--outcome kill` spares `blocked_streak` and logs the falsified idea to
  `.autopilot/ideas.json`), `simplify` (tracks `net_lines` and warns if net
  diff > 0), and `user-walk` (`--outcome findings`).
- **Creative idea pool & `A × B` recombination** (`scripts/autopilot/ideas.py`):
  `idea-add`, `idea-list`, `idea-resolve`, `idea-recombine`, and dormant
  `revisit_when` triggers (`completed>=N`, `rounds>=N`, `has_file:path`,
  `profile:name`) surfaced by `check`.
- **Capability graph & 8 expansion operators** (`scripts/autopilot/capabilities.py`):
  `capability-add`, `capability-list`, and `capability-gaps` checking `batch`,
  `resume`, `configurable`, `preview-undo`, `export-viz`, `error-recovery`,
  `observability`, and `compose`.
- **Domain profiles** (`scripts/autopilot/profiles.py`): 8 auto-detected
  profiles (`python-pkg`, `node-web`, `rust-cli`, `go-service`, `game-project`,
  `data-ml`, `docs-content`, `generic`) exposed via `profile` and
  `check.leap.profile`.
- **Pluggable hooks** (`scripts/autopilot/plugins.py`): `custom_scanners`
  (JSON/JSONL findings merged into `mine` as `kind: "plugin"`) and
  `custom_evaluators` (`eval-run` numeric metrics + deltas in
  `state.eval_metrics`), both parsed via `shlex.split` with `shell=False`.
- **Portfolio explore slots & non-goals**: opt-in `portfolio` weights
  (`exploit`/`growth`/`explore`) reserve explore-lane seats; `non_goals` keeps
  divergent expansion bounded.
- **Review-signal collapse guard**: `review_signal_health` detects
  zero-variance self-review rubber-stamping (>85% single score over >=10
  samples), resets `calibration` to `1.0`, and warns in `check` and
  retrospectives.
- **One-shot `round-start` & `backlog-archive`** (`auto_archive_completed`
  opt-in on `finish`), plus `SCHEMA_VERSION` 7 migration and automatic
  `commit_shas` binding inside open rounds.
- **New `commands_leap.py` module** keeping `commands.py` from growing further.
- **Anti-drift test guards**: AST duplicate-dict-key check across the package
  and doc-command/flag check against `CLI_SURFACE`.

### Changed

- **Generic, cross-language `miner.py`**: `scan_user_gap` only runs the
  `autopilot_state` surface check when the target repo ships
  `scripts/autopilot/surface.py`, adding generic `npm run` / `make` doc-vs-entry
  probes; `scan_swallowed` adds JS/TS empty `catch {}` and Go ignored errors;
  `scan_docs_drift` verifies relative markdown links; `scan_markers` parses
  explicit markdown task markers outside code fences; `scan_test_gap` and
  `scan_dead_export` use Python AST symbol references instead of raw substring
  matching; dead `pair` regex code removed from `filter_new_findings`.
- **`SKILL.md` & `agents/openai.yaml` streamlined**: CSO-compliant
  `Use when...` trigger description (no workflow shortcut), single-screen loop
  table, anti-rationalization red-flags table, and historical patch notes moved
  out of the operating contract (60%+ smaller).
- **`init` boolean symmetry**: added `--no-allow-uncommitted-changes`,
  `--no-track-state`, and `--no-push` flags; `CLI_SURFACE` regenerated (49 commands).
- **Retrospective** now reports `Experiments & simplification` (spikes,
  simplify net lines, user-walk count, review signal health, latest eval metrics).

### Fixed

- **`worktree_units` / `cancel-round` untracked blind spot**: untracked
  non-ignored files outside `.autopilot/` now count toward token estimation and
  zero-work abort checks.
- **`--commit-sha` validation**: rejects off-branch SHAs and SHAs already
  attributed to another completed round; supports `--commit-sha auto` and
  auto-fills from `commit` inside the same round.
- **`check_view.py` supply-gap gate**: counts only `status == "completed"`
  rounds instead of `len(history)`.
- **`state.py` duplicate `"aborted"` label keys**: split into `aborted` and
  `aborted_rounds` so English history tables no longer show `"aborted rounds"`.
- **`state.py` strict integer validation**: rejects `bool` for state integer
  fields and covers `billed_text`, `billed_binary`, and `expansion_wave_seq`.
- **`dashboard.py` `Host` header check**: returns 403 on non-localhost `Host`
  headers (DNS-rebinding hardening).
- **Docs drift**: removed the broken advice to set `allow_uncommitted_changes`
  via `config-set` from `SKILL.md` and `references/troubleshooting.md`.
- **Repo hygiene**: removed empty untracked `tests_patch.py`.

## 1.16.1 (2026-10-23)

Hardening and drift-fix batch on top of 1.16.0: push/stop/crash-recovery
behavior corrections from field findings, a pure-data command-surface module,
and the documentation brought back in sync with the code (scanner count,
init-flag list, example config, dashboard write contract). No decision-layer
change.

### Fixed

- **A `git push` timeout no longer hard-kills the round**: an overrunning push
  used to be killed and surfaced as exit 2 (a hard failure); it now degrades to
  the same WARN soft path as a plain non-zero exit — a push problem still never
  marks the run failed.
- **`dashboard --stop` no longer deletes the registration record when the kill
  fails**: the pid-file record is kept (with a loud audit warning) instead of
  being removed, so a half-dead server stays discoverable and stoppable.
- **`begin-round` self-heals the "terminal candidates + round not closed" crash
  state**: a crash inside `_close_round`'s double-write window used to leave
  candidates marked terminal with the round still open; `begin-round` now
  reconciles that state (and never reverts already-billed candidates).
- **`.autopilot/dashboard.json` gains a `hostname` field**: on a shared drive,
  a lifecycle file written by another host is refused (its pid is not
  signalable) instead of being killed blindly.
- **CJK computer names no longer crash the dashboard HTTP bind** (`getfqdn`
  returning non-ASCII crashed the bind on a non-UTF code page) — the root
  cause of the environment-sensitive failures in parallel test runs.
- Docs: the two P0 drifts — the Chinese README still counted seven scanners
  (the 8th, `user-gap`, shipped in 1.16.0), and config.md's init-flag list
  omitted `--predicted-ratchet`/`--no-predicted-ratchet` although the file's
  own `predicted_ratchet` section documented them.

### Added

- `scripts/autopilot/surface.py` — the command surface (subcommand → argument
  spec) as a pure-data module, removing the miner→cli layering inversion;
  `from_parser` cross-checks the declared surface against the real argparse
  parsers.
- Three private `check_view` helpers that had become load-bearing elsewhere are
  promoted to named functions.
- mine's command-surface degradation is now visible instead of silent (when
  argparse parsing is unavailable the scanner surface degrades — it now says
  so).
- Corrupt state/backlog errors now suggest restoring the kept `.bak`
  generation first, before reaching for re-init.
- **Test guards for the hardening above** (+32 cases, 377 → 409): `save_json`
  fault injection on the one atomic-write primitive every state file depends
  on; codegen-free schema backfill golden (drop fields → load → persisted,
  user data kept); the two previously undispatching CLI entries
  (`dashboard`/`detect-agent`); per-scanner miner boundaries (limit truncation,
  undecodable files, syntax line, dead export); `ConfigDocsTests` cross-checking
  `default_config` keys and the argparse-registered flags against
  `references/config.md` (the drift that kept recurring by hand); `SurfaceTests`
  pinning `CLI_SURFACE` to the live parser and banning a miner→cli import;
  locks for the soft push timeout, failed-kill record retention, foreign-host
  refusal, hostname liveness, and the unclosed-round reconciliation (including
  the two refusal cases).

### Changed

- **Python floor declared 3.8+** (was 3.6+), aligning the promise with what CI
  actually tests (3.8–3.13); 3.6 leaves it untested and EOL. The
  3.6-compatible shims in the production code are kept — this is a declaration
  alignment, not a code change.
- git subprocess invocations force `LC_ALL=C`, removing mojibake from
  localized git messages on Chinese Windows.
- Windows subprocess probes no longer flash a console window.
- The `log.jsonl` rotation cross-process race is documented as accepted
  (annotation) instead of left silently uncertain.
- **`state.py` stays one module by decision** (header note + section banners
  instead of a split): the review proposed extracting branch management and
  reporting, but every seam is a cycle — `ensure_branch` persists through
  `save_state`, and the report builders consume the scoring layer. Splitting
  would reintroduce exactly the lazy reverse import removed from miner→cli in
  this release. Revisit only together with a `scoring.py` extraction.

### Docs

- config.md: the config-set field list and the example JSON catch up with the
  1.16 fields (`predicted_ratchet`, `dashboard`); wave0-prediction's anti-noise
  section states how the ratchet escalation relates to the static
  `max_predicted_per_round`; overview.md states the dashboard's write
  exception (lifecycle file only).
- Both READMEs gain a 1.16 Highlights entry (the four forward-growth
  mechanisms); the smoke-suite timing claim corrected from "~1s" to ~1 minute
  (measured).
- The pre-release review/fix documents (六维度审查报告, 修复记录,
  README.legacy) move to `docs/history/` with point-in-time snapshot notes.
- troubleshooting gains a row for the legacy `.autopilot/state-finished-*.json`
  / `backlog-run1.json` archives: they are old-run leftovers, safe to delete.

### Deprecated

Rejected and closed proposals are now marked as such in place (anti-zombie
verdicts instead of open-ended deferrals):

- `supply_mix` payload key — rejected: the supply-mix warning plus the
  retrospective's origin settlement already cover its information; the key was
  never implemented.
- Making the ratchet thresholds configurable — rejected: module constants on
  purpose.
- A user-gap companion lens — rejected: duplicates the deterministic scanner's
  supply.
- The "note lens-level zero yields in the round summary" prose rule —
  withdrawn: no field carries it, so the rule was unenforceable.
- Remaining seed-list / explicit-command proposals — closed: superseded by the
  automatic seed write-back.

## 1.16.0 (2026-10-10)

"Forward growth" release (1.16 direction doc, dual-subagent audited before
implementation): four mechanisms — one deterministic new-direction supply
path (`user-gap`), two visibility instruments (supply-mix warning + origin
settlement, round type snapshots), one opt-in quota ratchet. The decision
layer is deliberately unchanged: an isolated A/B run (same seed backlog, same
10 rounds, 1.15.0 vs 1.16.0 engine) measured selection as bit-identical with
the ratchet off, and the end-to-end difference as supply-driven — on one
target repo, 0 → 5 feature candidates mined and 3 → 6 rounds of real work
before the deterministic supply ran out. Suite 349 → 377.

### Added

- **Supply-mix visibility (机制三)**: `_close_round` snapshots each round's
  candidate types onto the history entry (`candidate_types`) so post-hoc
  backlog edits cannot rewrite what a round completed; `check` warns when the
  last 8 completed rounds finished zero feature-type candidates ("patching,
  not growing" — suppressed while pending is 0 so the Deep Expansion warning
  stays alone, falling back to `candidate_ids` + backlog lookup for pre-1.16
  entries with removed candidates excluded); the retrospective gains a
  whole-run settlement section by origin (observed / expansion / predicted
  with shares — the 9%-feature reality is now on every retro).
- **`user-gap` scanner (机制一)**: mine's 8th scanner and the only one
  yielding `feature`-type supply from facts — claimed helper commands/flags
  that do not exist (parsed from docs backticks vs the real argparse surface)
  and roadmap/planned items with no implementation. Dedup identity is the
  normalized claim text, never the line number; the mirror branch shares the
  same parser, and a new reflective guard test pins the
  `_dedup_key` → `_candidate_dedup_keys` round-trip for every registered kind
  (the failure mode it catches: a new kind silently falling into the
  docs-drift else-branch re-records the same finding every mine run). Effort
  defaults to 3 — the scanner supplies facts; grading stays with judgment.
  `docs-drift` keeps file-path claims (user-gap yields to it); its mirror
  branch was missing the wave14 evidence dimension and is aligned now.
- **Prediction ratchet (机制二)**: `predicted_ratchet` (default false) lets
  the predicted-origin quota escalate with the prediction account's proven
  hit rate via a single outlet, `effective_predicted_quota`: done ≥ 3 with
  success ≥ 0.6 and calibration ≥ 1.0 → quota at least 2; done ≥ 8 with
  success ≥ 0.7 and calibration ≥ 1.0 → at least 3 (the calibration floor is
  shared by both tiers — see Fixed, it was tier-2-only at first cut).
  Ratchet-only: static `null` stays uncapped and
  static `0` stays an explicit ban; thresholds are module constants, not
  config. Default off is bit-identical to 1.15; the late-run valve stays
  orthogonal. Init flags `--predicted-ratchet/--no-predicted-ratchet`,
  runtime `config-set`.
- **External field-test ledger (机制四)**: `field-test-record --target-repo
  --verdict passed|failed|mixed [--rounds] [--types-completed] [--notes]`
  ledgers unattended runs against target repos in `state.field_test_runs`
  (bounded at 20). Deliberately not part of `expansion_waves` — lens
  validation, the `added` backfill (an external run never touches this
  backlog; folding it in would read as fake zero-yield evidence for
  `mining.exhausted`) and the subagent-spend wave cap are all wrong
  semantics for a post-hoc ledger. The routine form of the 1.12.x campaign.

### Fixed

- `mine` scanned README twice on Windows (case-insensitive `exists()` made
  `README.md` and `readme.md` the same file) — duplicate findings per doc.
- **The recommended batch was invisible past the ranking head** (found by an
  isolated 1.15-vs-1.16 A/B run: same seed backlog, same 10 rounds, engine
  swapped — the defect is pre-existing in both versions, not a 1.16
  regression): `round-prep` built `recommended` from the ranked head only
  (`pending[:top]`) and `backlog-rank --top N` truncated identically. Once
  origin quotas select entries ranking below the head — the normal case when
  predicted candidates hold the top positions via the calibration bonus — the
  batch came back partially reported (measured: 4 selected, 1–2 reported), so
  a loop opening its round from that view did a quarter to a half of the work
  the scheduler had picked. Both outlets now share one helper,
  `state.select_batch_view`: the head stays the context size, every `selected`
  entry is always kept, and `round-prep` reports `recommended_overflow` when
  it had to add batch members beyond `--top`.
- **Prediction-ratchet tier 3 accepted weaker evidence than tier 2** (same A/B
  run): the tier-3 gate checked samples and hit rate but not calibration, so an
  account with `done=8`, `success=0.8`, `calibration=0.5` earned the wider
  quota while failing the tier-2 gate — a non-monotone trust ladder in which the
  broader quota was unlocked by the weaker evidence. Calibration ≥ 1.0 is now a
  prerequisite of both tiers (`PREDICTED_RATCHET_TIER3_CALIBRATION`), and the
  monotonicity is pinned by a golden test over the (done × success ×
  calibration) grid. The ratchet is default off, so no existing run changes
  behavior.

### Tests

- `SupplyMixTests` (7), `UserGapScannerTests` (5), `PredictedRatchetTests`
  (5 + monotonicity golden), `FieldTestLedgerTests` (5),
  `BatchVisibilityTests` (3: the A/B repro through `round-prep` and
  `backlog-rank --top`, plus the helper's order/overflow contract); the
  corrupt-state clean-error table gains a `field_test_runs` row.
  Suite 349 → 377, all green.

## 1.15.0 (2026-10-10)

Leftover-fix batch closing out the 1.14 overnight run's preserved findings
(candidate-450 root cause, wave18 F2/F3, endgame v1/v2 polish). Suite 337 → 349.

### Fixed

- **`state.type_stats` snapshot drift (candidate-450 root cause)**: the
  overnight run's retrospective showed 358 completed candidates while the
  backlog held 363 — a stale snapshot from a missed-refresh era was trusted
  blindly by the report layer. Three layers now guard the ledger: the
  retrospective always computes fresh from the backlog (truth layer); `check`
  exposes a `type_stats_drift` payload key (empty object when in sync) plus a
  bilingual warning naming the per-type delta (detection surface, still
  read-only); `begin-round` recomputes the snapshot and logs a `warn` audit
  event `type-stats-drift reconciled` (heal point, persisted independently of
  the command's later refusal paths).
- **Report/retro "next likely improvement" contradicted the scheduler
  (wave18 F2)**: the section always took the top-ranked ready candidate even
  when `_mark_selection` had just cut it (`late_run`/`quota`/`type`), so the
  report recommended work the scheduler refused. It now prefers the top
  `selected` entry and, when the whole batch is refused, falls back to the
  top candidate annotated with `cut=<reason>`. Classic mode (no selection
  pass) keeps the old behavior verbatim.
- **`goal-met --no-auto-context` blanked context silently (wave18 F3)**:
  the success message now says `context blanked` and names the four emptied
  fields, so an empty `commit_shas`/`candidate_ids` list can't be misread as
  "the round had no products". config.md's flag description also caught up
  with the 1.14 semantics it predated (the event always lands now).
- **Dashboard server-death was silent**: poll failures kept the last frame
  with no signal. A fixed banner (default `hidden`, `role=alert`) lights up
  after two consecutive failed polls, names the frozen snapshot's
  `generated_at`, and hides on the first successful beat.

### Tests

- `TypeStatsDriftTests` (6): drift function (sync/signed delta/missing
  snapshot), check payload + warning + sync-shape key stability, begin-round
  reconciliation with warn audit, retro-computes-fresh pin.
- `NextImprovementSectionTests` (5): report/retro prefer the selected batch,
  `cut=` annotation when the batch is refused, classic mode unchanged.
- Dashboard banner contract test; `goal-met` message regression; the check
  `--brief` contract key set gains `type_stats_drift`.

### Docs

- Corrected the 1.13/1.14 intro paragraphs: both were mid-run snapshots
  ("16 rounds / 26 candidates", "rounds 26-41 / ~30 candidates") never
  reconciled with the archived state ledgers. Authoritative counts now:
  1.14 = 50 opened / 48 completed rounds, 80 candidates, 261 → 337;
  1.13 = 39 opened / 38 completed, 108 candidates, 190 → 261.

## 1.14.0 (2026-10-09)

Overnight self-iteration: 50 rounds opened, 48 completed (2 aborted zero-work
cancels), 21 subagent audit waves, 80 implemented candidates (376-455, all
landed), suite grown 261 → 337. Waves spanned cross-command invariant and
crash-atomicity audits, performance profiling, ranking-math correction,
doc-accuracy review, supply-side (miner/verify/agent) audits, and final
test-gap sweeps; two adversarial reviews caught the run's own regressions.
(The merge-commit title overcounted the rounds as 52; the archived state
ledger and the finish-time retrospective agree on 50 opened / 48 completed.
This intro originally said "16 rounds, waves 1-5, 26 candidates, 261 → 302"
— a mid-run snapshot that was never updated as the run continued.)

### Fixed

- Config validation is table-driven (`_CONFIG_FIELD_RULES`): 20 registry rows
  cover every `default_config` key, error texts byte-identical; a guard test
  locks "defaults == registry ∪ exemptions" and caught its first real drift
  the same day. `config-set` asks the same registry for int bounds
  (`field_int_rule`), retiring the duplicate range checks.
- `type_saturation_threshold: null` (validator-tolerated) degraded to a zero
  threshold — every type saturated, all scores discounted,
  `underused_types` permanently empty. New single outlet
  `effective_saturation_threshold` (null/absent/non-int → default 2).
- `max_same_type_per_round: null` re-enabled the diversity quota at 2 while
  the docs promised "disable" — null now means uncapped, matching the
  sibling quota fields.
- `candidates_per_round: null` passed validation and split into four
  different effective values (3/1/1/5) across selection, ranking, check and
  round-prep; the validator now rejects null (int_positive row).
- Duplicate backlog candidate ids are rejected on load, and both id minting
  sites (backlog-add, mine) go through `mint_candidate_id`, which skips past
  stale `next_id` values from merged/restored files — a collision used to
  re-book completed work against the wrong row.
- `begin-round` refuses already-resolved candidates (picked/completed/
  blocked) with the same bilingual ledger-guard copy backlog-pick uses.
- Conversely, `picked` candidates with no open round (crash residue from the
  two-write window) are reconciled back to `pending` at begin-round entry,
  with a `reconciled` audit event — the residue used to deadlock against the
  new guard.
- `detect-verify --apply` refreshes the config fingerprint (like config-set):
  a documented mid-run setup no longer plants a permanent config-drift false
  alarm. It also runs under `run_lock` now — it was the only unlocked state
  writer, able to erase `current_round`/counters in a lost-update race.
- `mining_runs`/`expansion_waves` with corrupted shapes crashed `mine` and
  `expansion-record` with raw AttributeErrors; both keys now fail cleanly
  through state validation.
- `mining_exhausted`'s expansion-wave term read a field documented as
  always-0; waves now get `added` backfilled per value-gated candidate, so
  the exhaustion verdict matches the SKILL contract.
- `check`'s `round_progress.remaining` used `round_seq` (aborted rounds
  included) as the denominator; it now matches the stop gate's four-counter
  sum. Same fix applied to the dashboard.
- `commit` shares one staged `--numstat` pass between the secret scan's
  binary detection and `max_round_scope` accounting.
- `check`/`round-prep` probe HEAD once (`io.head_sha`) and parse
  `analysis.json` once (`analysis_validity` returns the doc; commits_behind
  and round-prep's cached read reuse it) — two spawns and two parses saved
  per round on the hottest command.
- `_close_round` loads the backlog once: candidate status and type_stats
  share the in-memory dict (halved round-close I/O, no stale window).
- Dependency resolution takes a prebuilt id map (`candidates_by_id`) in
  rank/begin-round/check — O(n·d) instead of O(n·d·n) as dep-using backlogs
  grow.
- `finish --archive-reports --json` keeps its informational line on stderr:
  stdout is again a single parseable JSON object on the doc-sanctioned
  end-of-run invocation.
- `troubleshooting.md`/`SKILL.md` no longer recommend `init --force` for
  mid-run recovery (it resets the run and never fixed the dirty-tree
  refusal); the non-destructive `config-set` paths are documented instead.
- Dashboard dropped back to Python 3.6 compatibility (explicit PIPE, a
  `_unlink_info` helper); a static source guard locks the 3.6 floor. The
  info-file unlink also tolerates Windows handle-release races (OSError).
- `log.jsonl` rotation failure (reader holding the file on Windows) now
  defers rotation and still writes the entry — a persistent reader can no
  longer silently drop every audit event past 5MB.
- `goal-met --round` accepts any round up to the highest completed round, so
  the goals-based stop survives history trimming instead of bricking.
- Deferred-file memory moved to a run-level `state.deferred_paths` ledger:
  after 100 rounds the window union used to relabel the run's own deferred
  products as pre-existing user changes and hard-refuse committing them.
- Lens rotation memory (`state.lenses_used_all`) and monotonic wave
  numbering: after 20 waves `lenses_unused` re-reported used lenses and
  `wave_no` froze; check and expansion-record now read the cross-window
  ledger. Dashboard counters (completed rounds / waves / remaining) read the
  monotonic sources too, and the growth walk flags the trimmed-prefix chunk
  (`trimmed_prefix` row + `windowed` marker) instead of attributing all
  pre-window churn to the first surviving round.
- Seed promotion is idempotent across the backlog/state crash window: a
  re-run reuses the existing candidate row instead of minting a duplicate.
- `io.append_log` tests lock the four contracts (JSONL shape, unicode,
  3-generation rotation, soft-fail); `estimate_tokens_for_round` is directly
  tested for the first time (7 contracts); `candidates_per_round: null`
  split, saturation null, quota null, trim windows and the config-set flag
  surface all have regression pins.

- Refusal messages carry the fix: eight dead-end errors now name the next
  command (push refusal points at `config-set --push` instead of inviting a
  config.json hand-edit that trips the drift check; lock-acquisition,
  no-open-round and sha-resolution errors give recovery paths).
- JSON mode honors the documented `{ok, message}` contract: `secret-scan`
  gains `ok`/`message` (named in config.md), `mine --json` carries the same
  message as text mode, `analysis-save` reports machine-readable
  `invalidated_by` instead of a prose `valid_until`, and block/complete-round
  expose round/candidate/SHA fields instead of prose-only payloads.
- Help strings aligned with behavior: `--confidence` default is 0.9 with
  `--evidence`; `goal-met --round` states the monotonic bound (any round up
  to the highest completed survives history trimming); `config-set
  --max-rounds` accepts 0 and `--max-minutes` accepts fractions, matching
  init and the validator (one field, one domain per door).
- Ranking math fixes from the wave-13 audit: predicted calibration divides
  review average by average VALUE (not the completion count — the old form
  discounted the predicted pipeline harder the more it succeeded); the 40%
  cutoff now fires on all-below-floor batches (cutoff_base was never set);
  the late-run valve cuts predicted work while ANY observed candidate is
  ready, including below-floor ones; the goal-chain bonus normalizes goal
  text (NFC/zero-width/whitespace) like every other goal comparison; the
  rank sort key demotes below-floor entries at equal score
  (`_rank_sort_key` extracted).
- Cadence/safety tripwires: `next_verify_round`/`next_commit_round`/
  `next_checkpoint_round` anchor on round NUMBERS (max of counters and
  round_seq), so aborted rounds no longer point them at already-spent
  numbers; a checkpoint boundary now WARNS in check/round-prep — the human
  steering wheel was the only safety feature with no in-loop tripwire.
- Security & hardening tail: the `.autopilot/` run-state guard is
  case-insensitive (case games on case-insensitive filesystems can no longer
  bypass it); the dashboard's last raw innerHTML sink (candidate value/effort)
  is escaped; the secret scanner covers Slack incoming webhooks, GitLab PATs,
  Google OAuth client secrets and PyPI/npm publish tokens; `dashboard --stop`
  probes liveness before taskkill (a recycled PID is no longer force-killed).
- Observation dashboard: the snapshot cache key includes `log.jsonl` and a
  30s clock bucket (the run-events panel and the budget countdown used to
  freeze between round boundaries); replay filters events BEFORE taking the
  render window (replaying an early round no longer blanks the timeline).
- Report paths: phase-report trim and `finish --archive-reports` are scoped
  to the current run (a previous run's stale reports used to be archived as
  this run's record, and could push the fresh report out of the retention
  window); aborted rounds get a counts line so the report arithmetic
  reconciles with the history table; the predicted sub-account shows the
  review sample size.
- Loop-command correctness tail: `goal-met --no-auto-context` still records
  the verification event (the flag skips auto-context fields, not the event —
  the old form silently swallowed an anchored verification); the crash-reuse
  path of `backlog-add --from-seed` warns which caller fields were ignored;
  `*_test.py` pytest layouts are detected again (the tree-walk rewrite broke
  the stem check); the idempotent seed re-promotion no longer double-counts
  wave yield or burns an id per retry; `load_state` anchors `run_start_sha` to
  EMPTY_TREE only for genuinely unborn repos (transient git failures defer
  billing with a warning instead of writing a poisoned anchor); `report
  --lang en` no longer flips to Chinese labels after an aborted-round counts
  line; `read`/`check --brief` expose a derived `aborted_rounds` counter so
  machine consumers can reconcile round_seq without scanning history.
- Documentation: config.md example block gains `smoke_commands`/
  `max_expansion_waves`; the config-set settable-fields list gains the five
  missing flag groups (incl. `--clear-check-commands`, documented nowhere
  before); the `max_minutes` clock-reset list names all eleven refreshing
  commands; check/state key enumerations include the 1.14 additions
  (`deferred_paths`, `lenses_used_all`, `aborted_rounds`, `round_progress`);
  README highlights refreshed to the 1.14 view (bilingual).
- Regression pins from the final test-gap audit: the deferred-paths ledger's
  full lifecycle (defer → commit → exit → re-defer), classic-mode saturation
  honoring `effective_saturation_threshold`, the `detect_smoke_commands`
  python branch, and unicode log entries surviving rotation into archives.
- Supply-side audits (miner/verify/agent): `scan_swallowed` skips its own
  docstring (it minted two value-4 garbage candidates per mine run);
  `detect-verify` walks the whole tree for pytest layouts (a repo with its
  5000-line suite in scripts/ used to report "nothing detected" — live-verified
  on this repository); the smoke recommendation only suggests `npm run lint`
  when the lint script exists; `detect-agent` probes the canonical homes
  (`~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`) so real installs stop
  degrading to generic; docs-drift findings dedupe per missing reference
  instead of collapsing to the first per README.
- Supply hints: after `mining.exhausted` flips true, `check` stops steering
  the loop into注定-zero mine runs and points at Deep Expansion instead.
- `overview.md` (the agent-facing overview) now documents `mine` and
  `round-prep`; troubleshooting gains playbooks for push failures, the
  `diagnose` first move, merge-commit undo, ensure-branch dirty trees and
  batch-flush "nothing staged".
- SKILL.md: exhaustion stated once, as the helper's conjunction
  (`mining.exhausted`) with the ≥3-subagents bar marked agent-side; stop
  condition list reordered to the helper's report order; dashboard
  "never writes" narrowed to its true guarantee (own lifecycle file only);
  per-candidate isolation marked as agent-side discipline.

### Docs

- `config.md` deadline section: both entry points documented with
  config-set examples (the "resolved once at init" sentence contradicted
  the code); type_saturation_threshold null semantics documented.
- `expansion-record --findings/--applied` yield flags now appear in every
  doc example — waves recorded without them read as null yield.
- Bilingual copy: begin-round goals-met refusal and backlog-pick ledger
  guard anchors normalized.

## 1.13.0 (2026-10-08)

Overnight self-iteration: 39 rounds opened, 38 completed (1 cancelled),
8 expansion waves, 108 implemented candidates (268-375, all landed), suite
grown 190 → 261. Field-test follow-through on waves 3-8 findings plus
config-set completeness, decision-audit attribution, and bilingual copy
coverage. (Earlier copy said "rounds 26-41 / ~30 implemented candidates" —
a mid-run snapshot never reconciled with the archived state ledger; numbers
above are the authoritative final counts.)

### Fixed

- `validate_config` deadline guard crashed with NameError on hand-edited
  relative deadlines (referenced undefined `repo`); now emits the clean
  error and the message points at `config-set --deadline` as the lighter
  in-place fix.
- `goals` items are type-checked (array of strings enforced) — a [42] item
  used to become a permanently unsatisfiable dead goal.
- ReDoS probe no longer false-kills legitimate broad patterns (hex/base64
  classes match the adversarial sample by design; time-to-finish is the only
  criterion) and verdicts are memoized per pattern.
- Lock corrupt-branch stat() race guard (concurrent reclaim between read and
  stat no longer crashes with a raw FileNotFoundError) and unlink-failure
  backoff (0.3s, making "after retrying" honest).
- `_create_lock_exclusive` closes the fd on write failure — a leaked open fd
  blocked the stale-lock unlink on Windows, stranding a token-less lock.
- config-set gains `--max-blocked-in-a-row` / `--clear-max-blocked-in-a-row`
  (0 = run born stopped; negative rejected — aligned with init) and the
  positive-int gate exempts it; help and config.md now state the real 0
  semantics.
- `backlog-pick` refusal is bilingual with a reopen hint; the zh copy keeps
  the cross-language "already 'completed'" anchor.
- begin-round's generic stop refusal is bilingual like its goals-met sibling.

### Added

- `check`/`round-prep` decision-audit events carry a `via` field (real check
  vs round-prep) so replay can attribute decisions; documented in the audit
  log section.
- dashboard renders a "决策降级(loop-outlook)" badge when the decision
  section degrades instead of silently showing stale values.
- Tests: binary token billing, watermark never-lowers-on-shrink golden,
  rename-numstat golden, backlog_watch pure contract, rank_for_selection
  direct, lock token ownership / young grace / write-failure cleanup /
  stat-race retry, ReDoS fast-match acceptance, decision-audit via fields,
  en-branch coverage for the new bilingual pairs, config deadline/goals
  guards (suite 190 → 261).

### Docs

- SKILL.md: troubleshooting table fixed (three-cell row), archive-reports
  documented in Finish and the command list.
- config.md: max_blocked 0 semantics corrected and entry points documented;
  relative-deadline expansion attributed to both init and config-set;
  infeasible goals item-type guard documented.

## 1.12.5 (2026-10-07)

Docs-only pass from the fifth validation batch (branch_mode=current with
all-default cadences — zero defects found; two low-risk suggestions).

### Docs

- config.md: `expansion-record` documented as wave-granular with no
  per-lens notes field (field test: the missing `--notes` flag cost one
  failed invocation before the round-summary convention was recalled).
- troubleshooting: new row for the harmless "LF will be replaced by CRLF"
  noise every `git add` prints on Windows `core.autocrlf` setups.

## 1.12.4 (2026-10-07)

Cold-resume pass: the fourth validation batch interrupted a run on purpose
and had a fresh agent resume it from `state.json` with nothing but the
skill text. The resume itself worked end to end (no re-init, continued at
round 2, natural max_rounds stop, unattended merge + reclaim); this batch
fixes the three snags that resume surfaced.

### Fixed

- `ensure-branch` dead-ended the documented resume step: with HEAD already
  on the run branch and a deferred-dirty tree, the tracked-changes guard
  (meant for branch SWITCHES) refused — contradicting Setup's "calling
  again is safe". Already-on-branch is now an idempotent no-op success; a
  real switch with tracked changes still refuses.
- `check --brief`'s mid-run dirty warning still advised "Commit or stash
  before starting the run" — contradicting begin-round's batch-deferred
  wording from 1.12.3 in the same round (both sampled live in the field
  test). Synced to the deferred semantics; "dirty" stays a stable token.
- The retrospective's unmerged-branch line lacked the finish-time snapshot
  qualifier that 1.12.3 gave the finish notice — and the retrospective is
  generated exactly in the "after finish, before merge" window where the
  stale reading bites (disk evidence: field-test retrospective line 9).
  Both languages now carry "as of finish; later merges: check git log".

### Tests

- ensure-branch succeeds as a no-op on the run branch with deferred work;
  check warning uses the batch-deferred wording; retrospective carries the
  snapshot marker.

## 1.12.3 (2026-10-07)

Guidance-wording pass from the third validation batch (first goal-driven
stop: the run halted on "all goals met" with half its round and time budget
unused — the goal path, not a budget early stop). Three minor findings, no
criticals.

### Fixed

- Batch mode's dirty-tree warning told the agent to "commit or revert"
  the deferred work — the WRONG advice when `commit_every_rounds > 1`,
  where accumulating until the flush round is precisely the contract
  (field test: rounds 2 and 3 both got the misleading hint). Batch mode
  now explains the deferral; single-round mode keeps the old text.
- `finish`'s unmerged-branch notice read as current truth forever: an
  unattended run merges right after finish, and the retrospective/output
  gave no hint the statement was a snapshot. Both zh and en notices now
  say "as of finish; later merges: check git log".

### Docs

- config.md: the legacy scalar `candidate_id` is annotated as
  first-candidate-only — read `candidate_ids` for the batch.

### Tests

- Batch-mode dirty warning uses the deferred wording (no "commit them
  first").
- Finish notice carries the snapshot marker.

## 1.12.2 (2026-10-07)

Observability pass from the second validation batch (both the executor and
the post-hoc independent monitor converged on the same two findings; neither
was critical, both degraded replay/checkout fidelity).

### Fixed

- A multi-candidate round's history entry kept only the FIRST `candidate_id`
  — the round could not be replayed from history alone without
  cross-referencing the backlog. Every history entry now carries the full
  `candidate_ids` array (legacy scalar kept for older consumers).
- `check --brief` still emitted the feature-mode branch-drift warning for
  FINISHED runs — noise with recovery advice ("ensure-branch / checkout")
  that can point at a branch `branch-gc` already reclaimed. Finished runs
  are skipped; active runs warn as before (test covers both).

### Docs

- config.md State File: documented the history capture semantics — on a
  flush round where `commit` ran before `complete-round`, `touched_files`
  is empty by design (batch attribution lives in `batch_commit_sha` plus
  the deferred rounds' `deferred_dirty_files`).

### Tests

- Full candidate batch recorded in history (`candidate_ids` + legacy scalar).
- No drift warning after finish; active off-branch runs still warn.

## 1.12.1 (2026-10-07)

Validation-batch fixes: the 1.12.0 field-test repair pass was re-run on a
fresh project (5/5 rounds unattended, all four 1.12.0 fixes verified live
by both the executor and the independent monitor), and this batch fixes
what that validation run itself exposed.

### Fixed

- `branch-gc` kept the current run's branch forever whenever state.json
  existed — which it always does after a finish — dead-locking the
  documented recovery path ("merge the kept branch later, then run
  `branch-gc` to reclaim it") that three docs places promise and that
  1.12.0's unattended-finish guidance puts on every unattended run's
  closing path (field test: two `branch-gc` runs both reported the merged
  branch "kept", contradicting the command's own docstring). Only an
  UNFINISHED run's branch is protected now; a finished run's merged
  branch is reclaimable.
- `mine`'s hotspot scanner counted the run's own commits: files the run
  had just written surfaced as "Review hotspot <file>" candidates that
  the quality gate then had to reject (three such in the validation run).
  Hotspot now reads pre-run history only, bounded by `run_start_sha`.
- `analysis.cached` existed in `round-prep`'s analysis object but vanished
  from `check --brief`'s — same-named fields are now present in both
  payloads (None when the cache is not fresh).

### Docs

- §8: round-summary counts come from the on-disk log (the validation run
  mis-recorded test counts twice from memory).

### Tests

- branch-gc reclaims a finished run's merged branch (regression for the
  deadlock).
- hotspot ignores the run's own commits, still finds pre-run churn.
- `analysis.cached` key present in both `check --brief` and `round-prep`.

## 1.12.0 (2026-10-07)

Field-test pass: a fresh project was iterated unattended through the full
loop (executor + independent monitor subagents, 10/10 rounds, 0 blocked,
26 tests green), and every fix below traces to an observed failure or a
code-verified defect from that run.

### Fixed

- Schedule boundary fields (`next_verify_round` / `next_commit_round` /
  `next_checkpoint_round`) kept pointing at a boundary round AFTER it
  closed (round 4 completed still reported `next_verify_round: 4`, so the
  loop driver distrusted the field and re-derived the schedule by hand).
  The anchor is now always the next round that will CLOSE — one formula
  for the open and the closed state. The test that locked the stale
  expectation was corrected and an open-boundary-round case added.
- Batch flushes could silently miss round products: the run records each
  round's uncommitted files (`deferred_dirty_files`) but `commit` never
  reconciled against them — the field-test flush left a round-7 CI
  workflow uncommitted until a manual `git status` caught it and a
  supplementary commit repaired the batch. `commit` now warns (and audits)
  the named leftovers before committing.
- `detect-verify` ignored bare test directories: a fresh repo with
  `tests/` but no packaging config got "No test/build configuration
  detected" on the first probe and needed a manual `config-set`.
  `tests/`-dir or root-level `test_*.py`/`*_test.py` now recommends
  `pytest`, and `detect_smoke_commands` suggests `compileall` for the
  same shape.
- `detect-agent` reported `powershell` on every Windows host, including
  Git Bash sessions whose interpreter cannot run PowerShell syntax —
  "use the detected style" then produced dead commands.
  `MSYSTEM`/bash-`SHELL` signals now report `bash` (with the matching
  `command_style`).

### Docs

- Finish/Escalation: unattended-run guidance — after a normal finish,
  merge the run branch back yourself (regular merge, never force) and run
  `branch-gc` instead of stranding deliverables unmerged; escalation
  scenes without a user resolve by the most conservative choice, recorded
  ("verification cannot run" stays a hard stop).
- Environment: a detected `python_cmd` proves the launcher runs, not that
  the project's test tooling works under it — pin a working interpreter
  for the helper AND the check/smoke commands.
- `goal-met --seed-type/--seed-value/--seed-effort` apply to every seed
  of the same call (observed: a feature seed typed `test`).
- §7 Commit: commit inside the open round, `--round` flush after close,
  and the meaning of the new deferred-reconciliation warning.
- Checkpoints: disabling them unattended must be said in the finish
  summary.
- Deep Expansion: `expansion-record` is wave-granular — lens-level zero
  yields go into the round summary.
- `max_tokens`: monotonic water marks documented — a real-work round can
  legitimately close with 0 when earlier rounds billed (then rewrote
  smaller) the lines; end totals stay honest. Troubleshooting rows for
  the flush warning, the 0-token round, and the symlinked `skill_dir`.

### Tests

- Schedule boundary: corrected expectations + open-boundary-round case.
- Flush reconciliation warn (names the missed file; silent once staged).
- Bare test-dir discovery for `detect-verify`.
- Git Bash shell detection via `MSYSTEM`/`SHELL`.

## 1.11.0 (2026-09-27)

Observation-dashboard review pass (A–E): the panel is as honest and as
observable as the loop itself.

### Fixed

- `compute_round_stats` ignored `batch_commit_sha` while `compute_round_file_changes`
  accepted it — a flush --round backfill made the stats walk look unanchored and
  `build_snapshot` **discarded a healthy file walk** into the degraded ladder.
  Both views now share one anchor walk (`walk_round_anchors`); a stats-only
  failure can no longer wipe the tree.
- `info_alive` treated any living pid as a live server (pid-reuse false
  positive). It now also requires the recorded port to accept a 127.0.0.1
  connect; dead servers respawn instead of being mistaken for live.
- Snapshot cache key omitted git HEAD (design §2.3): a pure commit could serve
  a stale growth walk for up to the TTL.

### Added

- Budget observability in the snapshot, same rules as `check --brief`:
  `remaining_minutes`, `deadline_remaining_minutes`, `last_activity_at`,
  `max_tokens`, and `round_progress` (round_seq / max_rounds / remaining).
  The panel lights them only when they exist.
- Decision visibility: `status.stop_reason` (via `state.compute_stop_reason`)
  and a light `action_hint` (`stop` / `work` / `expand` / `mine`) so the panel
  answers “why is the run here”, not only “what happened”.
- `growth.totals` (files / insertions / deletions) — a static narrative when
  replay is unavailable (run-level or degraded growth).
- `project_map` staleness: `begin-round` rescans the framework when the live
  file set drifts ≥20 files or ≥10% (small churn does not force a rescan);
  archives carry `scanned_file_count`.
- Explicit-port bind conflicts fall back to a random free port (up to 3
  attempts) instead of failing the optional panel.
- `_recent_log_events` reads only the last 64KB of `log.jsonl` (the log can
  rotate to 5MB; full scans made the panel slower as the run grew).

### Tests

- `DashboardContractTests` (10): read-only guarantee, HTTP surface, ensure
  never raises, page/snapshot key contract, batch-anchor symmetry, snapshot
  shape + budget + outlook, degraded totals, project_map drift thresholds,
  log tail, pid+port liveness. Replaces the 43 fine-grained dashboard methods
  the 1.10.1 slim-down deleted, scoped to the safety boundaries.

## 1.10.1 (2026-09-27)

Test-suite slim-down: 599 methods (~200s full / ~63s smoke) → 199 methods
(~130s full / ~15s smoke), same critical contracts.

### Changed

- Consolidated the v1.3.2+ regression kitchen-sink classes
  (`PredictedHardeningTests`, `SecurityFixRegressionTests`,
  `LifecycleStateFixTests`, `OptimizationTests`, …) into table-driven methods
  that keep the safety locks (secrets, branch guard, finish gate, dry-run
  zero-mutation, version consistency) without one method per historical bug.
- Dropped overlapping pure-unit and optional-feature test classes (dashboard
  internals, predicted-origin/seed scoring, agent-detect matrix, miner scanner
  edge lattice) that duplicated integration coverage or protected only
  implementation details.
- `SLOW_TEST_CLASSES` regenerated against the surviving set.

### Fixed

- Restored the 1.9.1 project-framework contracts (`ProjectFrameworkTests` +
  the snapshot keep-alive case) that the first slim-down pass deleted along
  with the dashboard internals: init scan → `project_map`, begin-round
  backfill, domain/module merge overlay, and the tree staying alive when the
  growth overlay degrades.

### Removed

- ~400 individual test methods that asserted the same contracts through
  near-identical setups (each `RepoTest` method pays a full throwaway git
  init — that, not assertion CPU, was the runtime).

## 1.10.0 (2026-09-27)

Repeated feature-mode use piled up one dead `autopilot/<run_id>` branch per
run: `finish` never merged or deleted (by design, so unmerged work stays
recoverable), and nothing ever reclaimed the leftovers. This release adds a
branch lifecycle so the pile-up stops.

### Added

- `branch-gc` — delete local `autopilot/*` branches whose commits are fully
  merged into `--base` (default: current branch, then `main`/`master`).
  Works without a run (no `state.json` required). Never deletes the
  checked-out branch, the active run's branch, unmerged work, or names
  outside `autopilot/`. `--dry-run` / `--json` supported.
- `init` auto-prunes already-merged leftover `autopilot/*` branches before
  the new run's branch is kept (`--no-prune` opts out). Repeated use of the
  skill no longer stacks dead feature branches.
- `finish` reclaims the run's feature branch when it is already fully merged
  (empty run, or the user/agent merged it before finishing) and says so.
  Unmerged work is untouched; the message now points at `branch-gc` for
  after the merge.

### Fixed

- Version drift: `agents/openai.yaml` and `references/overview.md` lagged
  `__version__` at 1.9.0 while the consistency test already expected a match.

## 1.9.1 (2026-09-27)

Live user review of the observation dashboard, plus a two-agent debug sweep:
the panel got honest about tokens, adaptive about window sizes, and the
evolution tree now draws the whole project instead of only what a run touched.

### Added

- Project-framework scan: `init` walks the repo (`git ls-files`, noise and
  `.autopilot` excluded) into `state.project_map` — domain → module → file
  counts, classified by the same domain rules as the growth overlay so the
  two layers merge by name. The evolution tree now renders the full project
  skeleton (with per-module file counts) and overlays round activity on top;
  modules the scan predates are appended honestly, untouched framework stays
  visible. Old runs self-heal: `begin-round` backfills a missing map. The
  tree also stays alive when the growth overlay degrades (no commit anchors),
  with the degradation still flagged in `meta.degraded`.
- Replay-axis design language promoted: a run-progress axis in the stats row
  (visible when `max_rounds` is set, `r18 / r60` readout) and an accent fill
  down the timeline to the latest completed round.
- `?theme=light|dark` URL parameter for headless screenshots and shareable
  links.

### Fixed

- dashboard.html: `renderTrend` referenced an undefined `maxScore` — the
  ReferenceError silently killed every renderer after it — and a duplicated
  `id="directions"` rendered the section twice (second copy always empty).
  Card→domain highlight used indices into the truncated slice, so events
  past the 20-card limit highlighted the wrong rounds.
- Token accounting: the billed high-water marks could regress when a round
  closed with a shrinking worktree (stash push, revert, `reset --hard`),
  re-billing those lines when they returned. Both accounting branches now
  advance the marks monotonically (`TokenWaterMarkTests`, red→green).
- Layout: the story column's nowrap ellipsis lines blew up the grid's auto
  minimum and crushed the tree panel to ~240px (columns are now
  `minmax(0, …)`); the replay control moved into the tree panel so short
  windows no longer get floating controls over content; responsive steps
  re-graded (two columns >1000px, topbar/stats wrap ≤800px, phone ≤520px,
  viewport meta added); tree SVG text is measured and ellipsized to the
  panel width instead of overflowing.
- Token stat relabelled 变更当量 (change-equivalent) with a hover note: the
  number is a diff-line proxy (12/line + 100/binary + 500/round), not LLM
  usage.
- Replay playback smoothness: axis cursor/fill glide over 320ms instead of
  jumping cell by cell (transitions suppressed while scrubbing), and a
  playback step now re-renders only the replay-dependent sections instead of
  the whole page.

## 1.9.0 (2026-09-26)

Self-hosted night run #2: the loop iterated on itself with the 1.8
observation dashboard open the whole time — and the first thing the panel
exposed was that the loop's own batch-commit cadence kept the evolution tree
degraded. 1.9 fixes that, and pays down the runner's own friction.

### Added

- Evolution-tree run-level fallback: when history carries no per-round shas
  (the default batch-commit cadence), build_snapshot aggregates
  run_start_sha..HEAD into domains/modules and labels it
  `growth.granularity: "run"` instead of switching the tree off; the panel
  shows a coarse-grained banner and disables replay honestly. The dashboard
  is a live panel on this very repository now.
- Iteration-direction panel (the last of the original four sections): the
  snapshot exposes the top pending backlog candidates (value-ordered, lean
  fields) and the right column renders them as a board.
- Test layering: `scripts/test_autopilot_state.py --smoke` runs the fast
  classes in ~25s (14x faster than the full 343s suite) for between-round
  checks; `--time-report` re-measures per-class cost; smoke warns past the
  60s promise line so the slow-class list cannot silently drift.
- Full-suite parallelization: `--jobs N` runs test classes in a process pool
  (455s -> 153s at 6 workers); `--jobs 4 --smoke` parallelizes the
  between-round check too (25s -> 13s).
- `--time-report --update-slow` rewrites the SLOW_TEST_CLASSES block from a
  fresh per-class measurement (no more hand-copying the snapshot).
- `finish --archive-reports` copies phase reports and the retrospective into
  `docs/autopilot/` so the run's record survives the merge.
- Trend lines (self-review score / files changed per round) in the panel's
  review section; overview.md gains the dashboard feature entry.

### Fixed

- markers scanner self-reference: miner.py's own MARKER_RE pattern, comments
  and docstring matched the scanner (candidates 177/178/179 were phantoms);
  scan_markers now skips its own syntax-definition file.
- `serve()` started serving only after `webbrowser.open` returned — a slow
  browser spawn left the socket bound but deaf; serve first, open second.
- `analysis_validity` crashed on a corrupt analysis.json (io.load_json's
  SystemExit escaped); it now degrades to "stale".
- `docs/README.legacy.md` pointed its changelog link at a nonexistent path.

### Tests

- 532 → 576 (dashboard run-level fallback, touched-file per-round
  attribution, direction panel, scanner self-scan; report/view-layer direct
  tests; smoke/time-report entry points; parallel runner).

## 1.8.0 (2026-09-26)

The read-only observation dashboard: a self-hosted web panel that opens when
a run starts and shows how the project grew — a capability evolution tree
(domain → module → file) beside a per-round evolution card stream, with
replay. Pure stdlib; the loop never depends on it.

### Added

- `autopilot dashboard` subcommand: 127.0.0.1-only HTTP server (two GET
  endpoints: `/` page + `/api/snapshot`), mtime-keyed snapshot cache, idle
  self-exit after 30 minutes, `--stop` to shut it down.
- `dashboard` config section (`enabled`/`auto_open`/`port`/`domain_map`,
  deep-merged and validated) + `config-set --dashboard/--no-dashboard/
  --dashboard-port`; `init --dashboard` is NOT added — enable via config-set.
- begin-round ensure hook: spawns the detached server when enabled, reuses
  a live one, cleans stale pid files; failures log a warning and never
  block the round (hard rule: the loop must not depend on the panel).
- Data pipeline (dashboard_data.py, pure functions): per-round numstat diff
  anchored on history commit_shas, module aggregation (domain_map longest-
  prefix over builtin heuristics), event correlation (cancelled/aborted
  rounds honestly kept), round stats. Missing anchors degrade the growth
  view instead of fabricating it.
- Frontend (dashboard.html, zero dependencies): dual-theme design tokens
  (prefers-color-scheme + manual toggle), orthogonal-link evolution tree
  with expansion, evolution card stream with click-to-highlight linkage,
  replay with staggered growth animation (60ms/cap 1.2s) and cursor
  scrubbing, prefers-reduced-motion full degradation.

### Tests

- 526 → 528 (dashboard config/pipeline/lifecycle/server/page-contract suites,
  plus the two begin-round hook tests).

## 1.7.0 (2026-09-26)

Efficiency pass on top of 1.6.0, driven by measuring a real 30-round run
(BrainFog) instead of guessing: what costs tokens per round is the JSON the
agent reads, not the helper's runtime (0.58s per call).

### Added

- `smoke_commands`: a declared place for the cheap between-verification check.
  The loop verifies fully only every `verify_every_rounds` rounds and the
  skill told it to "run a cheap smoke check when one is available" — with
  nowhere to declare it, each round improvised, so the choice differed run to
  run and left no trace in the config. New field (init `--smoke-commands`,
  `config-set --smoke-commands`/`--clear-smoke-commands`), validated as an
  array of strings, and `detect-verify` now reports `smoke_recommended`
  (syntax-level checks per technology) as a suggestion only — it is never
  auto-applied, and a test pins that `--apply` still writes only
  `check_commands`.
- `max_expansion_waves`: a cap that covers what `max_tokens` cannot see.
  Token accounting is diff-based (`500 + 12 x changed lines`), so Deep
  Expansion subagent spend never entered the run's budget: a run could
  outspend every configured limit while `check` reported the budget healthy.
  New config field (init `--max-expansion-waves`, `config-set
  --max-expansion-waves N`/`--clear-max-expansion-waves`), counted on a new
  monotonic `state.expansion_wave_seq` (the 20-entry rolling window saturates,
  so it cannot count a run). `check` reports `expansion_budget`
  (`waves_used`/`max_waves`/`waves_left`) and warns at the cap;
  `expansion-record` refuses past it and names the escape hatch. Default
  `null` keeps existing runs uncapped.
- `round-prep`: the loop's round start in one call. The payload is check's
  loop-driving JSON plus the suggested candidates (brief form), the fresh
  cached analysis, the standing directives and the round number `begin-round`
  would open. The loop used to pay four script calls — and four tool
  round-trips for the agent — per round (check, analysis-load, backlog-rank,
  directive-list) before it started working; one call replaces them
  (measured 2783 bytes vs 3401 across the four). `cmd_check` now builds its
  payload through the shared `build_check_payload`, so the two can never
  drift.
- `backlog-rank --pending-only --top N --brief`: the loop read an 18KB
  ranking every round (16 candidates, 12 of them completed history, plus a
  ~1.1KB `score_breakdown` per entry) to pick a batch the helper had already
  marked. Measured on a real 30-round repo: 18165 -> 1252 bytes with no
  change to any score. Truncation is announced on stderr so a short list is
  never mistaken for the whole backlog.

### Docs

- The config-set guard-rail list no longer claims `check_commands` is
  un-settable: `config-set --check-commands` has written it since 1.6.0
  (verified against the CLI, not inferred from the flag table).
- `references/config.md`, `SKILL.md` and `references/troubleshooting.md`
  document the three view flags, `round-prep`, `smoke_commands` and the
  expansion budget, including why subagent spend is outside `max_tokens`.

### Fixed

- The lock-probe test now patches the probe the current platform actually
  uses. It patched `subprocess.run`, but `_pid_alive` probes with `os.kill`
  on POSIX, so on Linux the test asserted nothing and failed outright on a
  nonexistent PID (v1.6.0 shipped with one red test outside Windows). Added
  the counterpart guard that a genuinely missing PID still reads as dead, with
  both platforms driven through a stubbed probe so the test never depends on
  the host's real tasklist.

## 1.6.0 (2026-09-26)

Self-hosted overnight iteration: the skill ran its own loop against its own
repository for 14 verified rounds. Every fix below came from actually using
the tool (or a debug agent simulating a first-time user) and hitting the
friction for real. The release also carries the P0 anti-early-stop hardening
(an autonomous run once finished ~5 hours before its deadline with a "backlog
exhausted" reason and zero helper pushback — the helper now enforces honest
finishing in code instead of trusting the prompt) plus the ranking/batch and
QA-audit work previously stranded in a floating `## Unreleased` block.

### Added

- `config-set` accepts runtime field flags beyond `expand_after_goals`:
  cadence (`--candidates-per-round`, `--commit-every-rounds`,
  `--verify-every-rounds`, `--checkpoint-every`), budgets with `--clear-*`
  twins (`--max-rounds`, `--max-minutes`, `--max-tokens`),
  `--deadline EXPR`/`--clear-deadline` (init's expression parser),
  `--push`/`--no-push`, `--scan-secrets`/`--no-scan-secrets`,
  `--report-lang`. Every invocation refreshes the state config fingerprint.
  Guard-rail fields stay deliberately unsettable at runtime.
- CLI flag aliases matching natural agent phrasing: `directive-add --directive`
  (= `--text`), `backlog-remove --candidate-id` (= `--id`).
- Direct unit-test packs for the foundation layers: `io` (JSON atomic
  write/read, git state probes, identity), `agent` (detect_python probe
  chain, agent_profile, cmd_detect_agent payload), pure functions
  (`emit_result` contract, config paths/defaults, `validate_config(source)`,
  `any_ready_candidates`, `now_iso`, `git_dir_for`).

- Config/IO/scanner hardening from the QA audit (all reproduced on this repo
before fixing):
  - `max_blocked_in_a_row`/`retries_per_round` reject negatives at load time
    (a hand-edited `-1` used to produce `max_blocked_in_a_row reached (0/-1)`
    — a permanently stopped run); `0` stays legal and is now documented.
  - Budget knobs reject NaN/±inf: `init --max-minutes nan` used to succeed
    (rc 0, literal `NaN` written to config.json, every `check` continuing
    forever); a hand-edited `1e999` is rejected at load.
  - `init` validates the merged config with the same `validate_config` the
    next `load_config` applies, and `init --force` no longer inherits the
    existing config — it rebuilds from defaults + CLI flags, a real recovery
    exit for a config that could never be loaded again.
  - Staged BINARY files produce a `binary-staged` finding (content is not
    scannable), so committing one requires the same explicit
    `--allow-secrets`; the fail-closed promise of the scan now covers blobs.
  - `split_goals` no longer splits on decimal points ("升级到 v1.3.3" stayed
    one goal); the report's goal checkboxes use the same goal-text
    normalization as `all_goals_met` (no more `[ ]` contradicting a stopped
    run); `save_json` fsyncs before the atomic rename and refuses NaN/inf
    payloads; `_pid_alive` treats a PermissionError (EPERM, POSIX) as
    "alive", aligning the fail-closed behavior with the Windows branch.
- Budget & round accounting fixes from the QA/ES audit:
  - Zero-work cancels no longer consume the run: a cancel with no working-tree
    delta against the round's snapshot, no commit, and a life under 10 minutes
    records an `aborted` history entry (labels: 空转取消 / aborted), advances
    no round counter and burns no token base; round numbers stay unique via a
    new `round_seq` sequence (migrated from the old counters). A real-work
    cancel still counts as `cancelled`.
  - Tokens are billed monotonically per run: `run_start_sha` (anchored at
    init) plus the worktree/index delta are two disjoint measurements of the
    run's true total, and each round is charged only the delta above the
    persisted `billed_text`/`billed_binary` water marks. The QA-3 scenario
    (two staged rounds committed in a third) now bills [620, 620, 500] instead
    of double-counting the same 20 lines ([620, 620, 740]). A `--tokens`
    override still advances the water marks so overridden lines are not billed
    again later.
  - `check` reports `blocked_streak` (warning at 1..max-1: "one more blocked
    round stops the run"), a `budget` payload (`max_minutes`,
    `last_activity_at`, `remaining_minutes`, `deadline_remaining_minutes`),
    and boundary-correct schedule hints (round 5 with
    `commit_every_rounds: 5` reports `next_commit_round` 5, not 10).
  - `complete-round --below-threshold` records a quality-failed round as
    completed with its low score (calibration still learns from it) without
    counting blocked — the only in-run exit once `max_blocked_in_a_row` fires,
    since begin-round is refused after the stop. The max_blocked stop message
    and the SKILL.md troubleshooting row point at it.
- Expansion-wave protocol is now recorded in state instead of being an
  unenforceable prompt rule: `expansion-record --lens <lens> ...` writes
  bounded `{at, lenses, added}` records into `state.expansion_waves` (new
  state field, backfilled by migration, capped at 20 waves); an unknown lens
  exits 2, and repeating the previous wave's exact lens set warns (an
  `expansion-wave` warn event) without refusing. `check` reports `wave_no`,
  the `lenses_used` union, and the ordered `lenses_unused` remainder, so the
  16-lens rotation and the Wave 2/3/4 escalation ladder are finally auditable.
- `check` exposes the repository-analysis cache in an `analysis` payload
  (`status` missing/fresh/stale, `reason`, `commits_behind` — how many commits
  the cached analysis predates) and warns when an expansion is due while the
  cache is >=3 commits stale; staleness is a hint, never a stop.
- SKILL.md's Deep Expansion section now maps every lens to a probe command
  and the evidence a subagent must bring back, requires unevidenced proposals
  to be rejected (evidence goes into `backlog-add --evidence`), and defines
  the bar for ever claiming "expansion exhausted" (2 recorded waves x >=3
  subagents x >=3 unused lenses with zero value-gated candidates).
- `finish --force`: `finish` without it is refused (exit 2) while no stop
  condition is reached and value>=floor ready candidates remain (or the
  backlog needs expansion); the refusal mutates nothing, so an open round
  survives a refused finish. A forced finish logs a `finish-forced` event with
  the reason and ready count.
- `goal-met --round <n>` / `--evidence`: `--round` must match a completed
  round in history and marks the claim verified; without it the goal event is
  `unverified: true` and the "all goals met" stop is withheld.
  `unverified_goals()` backs `check`'s new `goals_unverified` payload, plus a
  warning naming the goal while valuable ready candidates remain.
- `config-set --expand-after-goals`: runtime config adjustment that reloads
  and re-validates the config, saves it, and refreshes state's
  `config_fingerprint` (no config-drift false alarm); reopens an "all goals
  met" stop for the expansion phase. `begin-round`'s all-goals-met refusal now
  points at it and reports the remaining ready candidates.
- Test-suite integrity guard: `unittest discover` count must equal the count
  of test methods defined in the source — a duplicate class name that silently
  shadows tests now fails the build.

### Changed

- Ranking/batch fixes from the real-data audit (ES/DX/TG findings, deduped):
  - `_mark_selection`: `expansion`-origin candidates are no longer capped by
    the predicted quota nor cut in the late run (they get their own
    `max_expansion_per_round`, default uncapped — expansion work already
    passed the main agent's value gate). The 40% cutoff now uses the FIRST
    SELECTED entry as its base (the top-ranked entry can be quota-cut, which
    used to raise the bar for everything else and empty the batch) and only
    prunes below-floor entries; above-floor candidates stay eligible until
    the batch is full. The below-floor quick-win fallback fills all remaining
    slots (still obeying origin quotas). Skipped ready entries carry
    `cut_reason` (`quota`/`late_run`/`type`/`cutoff`/`batch_full`).
  - Saturation decay is logarithmic with a 0.35 floor (28 completed over
    threshold now yields 0.417 instead of 4.6e-05), so the dominant type's
    value>=4 work is dented, not vetoed. Effort cost is free within one
    round's batch width and linear beyond it, replacing the unconditional
    log2(1+effort) that fought the batch-width default.
  - `check` runs one `rank_candidates` pass and reports `selected_count` /
    `selected_empty_reason`; `action_hint` is forced to `expand` when the
    batch is empty while ready candidates remain (contract: "work" implies a
    non-empty selection). New warnings: calibration never activated
    (`review_threshold` unset, 3+ completed rounds, zero review scores) and a
    capacity hint when pending >= 2x the batch width.
  - `compute_type_stats` calibration cold start: a type with <3 reviewed
    candidates borrows the run-wide review/value ratio (clamped 0.6-1.5).
  - `backlog-update`/`backlog-remove` refresh `state.type_stats`, so the
    expansion payload can no longer contradict what ranking computes fresh.
- Defaults & seeds: `candidates_per_round` 3 -> 4 (per-round overhead
  amortizes over more work); `begin-round`'s no-candidate refusal now splits
  above-floor from below-only pools ("Only below-floor candidates are ready
  (N). Run Deep Expansion first, or pass --candidate-id explicitly to accept
  a quick win."); `backlog-add --origin expansion --evidence ...` defaults to
  confidence 0.9 (predictions stay 0.75); goal-met seeds skip `bugfix` as the
  default type and default to `risk` 2.

### Fixed

- Miner false-positive root causes (a stocked backlog is only useful if its
  supply is clean):
  - `test-gap` now skips CLI dispatch handlers registered via
    `set_defaults(func=...)` — their coverage lives in CLI-level tests that
    static symbol matching cannot see (32 phantom candidates on this repo).
  - `dead-export` skips `unittest.TestCase` subclasses, resolved transitively
    through local intermediate base classes (20 phantom candidates); fixing
    this immediately surfaced 2 real dead symbols, now removed
    (`io.is_detached_head`, `state.update_candidate_status`).
  - `markers`/`swallowed` skip test files — fixture strings are sample data,
    not tech debt (13 phantom TODO candidates).
  - `hotspot` reads `--name-status` and skips deleted paths (no more
    "review" suggestions for files that no longer exist).
- Branch-drift guard gap in the report layer: `report`/retrospective fall
  back to the real current branch when state records none.
- `diagnose` on a non-git directory is a quiet probe (`is_git_repo: false`,
  exit 0) instead of leaking git_dir_for's `[ERROR]` prefix.
- `init` config-validation errors distinguish flag sources: the message
  points at the offending init flag instead of a config.json that does not
  exist yet.
- Lock acquisition grants a 100 ms grace retry before stealing a
  just-created (empty-looking) lock file, closing the create-vs-payload
  race window; retry budget widened so the grace attempt cannot exhaust the
  loop.
- `check` merges its duplicate `current_branch` probes (one fewer git
  subprocess on the loop's hottest command).
- A state file migrated from a pre-v1.4 version had no `run_start_sha` anchor,
  and token estimation silently fell back to `EMPTY_TREE`: the next
  complete/block/cancel-round billed the entire `EMPTY_TREE..HEAD` diff as one
  round (12 tokens/line) and could fake-trigger `max_tokens` — an early stop
  of exactly the kind this release set out to kill. `load_state` now anchors
  such a state at the current `HEAD` on first load (work committed before the
  upgrade stays unbilled on purpose; an existing `EMPTY_TREE` value is left
  alone so an unborn repo does not churn the file). Guard test:
  `test_migrated_state_anchors_tokens_at_load_not_empty_tree`.
- `references/config.md` still documented the removed `0.7 ** (completed -
  threshold)` saturation decay and the `÷ log2(1 + effort)` effort divisor;
  synced to the shipped formulas (logarithmic saturation with a 0.35 floor,
  batch-width-aware linear effort cost) and the calibration cold-start global
  fallback. `SKILL.md` default `candidates_per_round` 3 -> 4, and
  `--max-expansion-per-round` added to both flag lists.
- Two test classes shared the name `ImportUnitTests`; discovery collected only
  the second, so the first class's 14 cases (among them the sequential-id
  truncation test) never ran while the suite stayed green. Renamed to
  `SeedScoringHelperTests` / `PureHelperUnitTests` (280 -> 303 collected).
- `test_sequential_id_never_reuses_truncated_ids` asserted an unreachable
  scenario: `_next_sequential_id` numbers from the max surviving suffix + 1
  and the bounded lists truncate only from the head, so the maximum suffix
  always survives and no id is ever reused in the normal flow. The assertion,
  and the `_next_sequential_id` docstring that overclaimed a persistent
  "monotonic counter", now describe the actual (and still safe) mechanism.

### Docs

- `references/config.md` documents the full `config-set` field list;
  SKILL.md and troubleshooting.md sync, including using `config-set` to
  raise or clear a stop condition mid-run.
- Root **README.md reinstated** as the repository's GitHub face (owner
  decision, superseding the earlier "skill folders must not ship a root
  README" rule); the version-consistency tests now require it to carry the
  release version, and docs/README.legacy.md records the decision history.

### Tests

- 420 → 460 (36 new regression tests across the miner false-positive,
  config-set, alias, lock-race, and unit-pack areas, plus the P0 early-stop,
  QA-audit, and ranking/batch guards folded in from the previously stranded
  `## Unreleased` block).

## 1.5.0 (2026-07-18)

Mining supply side + early-stop gate hardening (user-reported: weak discovery, still early-stopping).

### Added

- `mine` command (`scripts/autopilot/miner.py`): deterministic scanners —
  `markers`, `swallowed`, `syntax`, `test-gap`, `hotspot`, `dead-export`,
  `docs-drift`. `--apply` writes deduped findings into the backlog
  (`from_mine`, evidence `kind | file:line`); `--dry-run` never mutates.
- `check.action_hint: "mine"` when the backlog is thin/empty and mining is
  stale or never ran — the loop always has a next command before lens expansion.
- `check.mining` payload (`runs` / `last_findings` / `last_applied` / `exhausted`)
  and `state.mining_runs` (bounded at 20) so "mining exhausted" is evidence-based.
- `mining_exhausted()`: only two consecutive zero-finding mine runs (plus empty
  expansion waves when present) count as exhaustion; never-mined is not exhausted.

### Fixed

- Finish gate no longer early-stops with below-floor ready work or a non-empty
  selected batch on the table (the old gate only counted `value >= floor`).
  Finish without `--force` now also requires mining exhaustion when no stop
  condition has been reached.
- `mine --dry-run` does not write `mining_runs` or backlog entries.

### Fixed (usage-review pass: 6 simulated-user debug agents, 32 issues)

Safety & guardrails:
- **Branch guard (P0)**: in feature mode `begin-round`/`commit`/`complete-round`
  now refuse when the repo left the autopilot branch or is on a detached HEAD
  (previously a manual `git checkout main` let commits — and pushes — land on
  the wrong branch silently); `check` warns on branch drift.
- Secret scan no longer skips added lines that start with `++` (they looked
  like diff file headers); commit refusals now name the matched pattern; staged
  `.autopilot/**` is refused when `track_state` is false even via `git add -f`;
  fail-closed paths for unreadable staged diffs got test coverage.
- Pre-existing user changes can no longer be absorbed into autopilot commits:
  rounds record their dirty-start snapshot (`start_dirty_files`) and `commit`
  refuses staged files from that set unless `allow_uncommitted_changes` is true
  (batch mode included). `commit --round <n>` validates the round exists in the
  completed history instead of acting as an unchecked escape hatch.

Miner:
- Dedup keys no longer embed line numbers or churn counts, so line drift and
  hotspot churn no longer duplicate candidates; hotspots require >=2 commits.
- `mining_runs` records the **new**-findings count and exhaustion means two
  consecutive zero-new runs — resident-finding repos no longer lock the finish
  gate behind `--force` forever.
- Test-file detection requires real test names/paths (`contest.py` no longer
  counts); swallowed-exception scan catches trailing-comment and one-line
  forms; non-ASCII paths print unescaped (`core.quotepath=false`); null-bytes
  files report as encoding problems, not `line 0` syntax errors; TODO/XXX in
  code files rank as `refactor`, not `docs`; `SKIP_DIRS` matching is
  case-insensitive; `--limit 0` means zero instead of falling back to 20.

Lifecycle & state:
- `begin-round` validates everything (dirty tree, branch, candidate
  availability) before any state mutation — refusals no longer leak candidates
  into `picked`.
- `init` validates the git repo before touching the filesystem and `--dry-run`
  is side-effect free everywhere; refusals on uninitialized repos no longer
  create `.autopilot/`.
- Future state schemas are refused instead of silently misread; a null
  `state.json` reports "not a valid JSON object" instead of "not found";
  duplicate `init` exits non-zero; `check`/`read` report "Not a git repository"
  instead of a misleading missing-state error.
- `finish` warns with the list of uncommitted files and, in feature mode, says
  explicitly that commits remain on the autopilot branch (output and
  retrospective, zh/en); reports fall back to the real current branch when the
  state records none.
- `goal-met` without `--round` now says the goal is unverified; check warnings
  no longer contradict each other on thin backlogs (single mine-first path) and
  the dirty-tree warning only appears when it applies.
- `detect-agent` derives `skill_dir` from its own location and probes the
  returned `python_cmd` before recommending it.

Batch cadence:
- `commit` on a non-flush round warns with the next flush round
  (`commit_every_rounds` contract is now observable instead of silent).

## 1.4.0 (2026-07-18)

Skill-packaging and correctness fixes from a full review pass.

### Fixed

- Skill folder no longer ships a root `README.md` (skill-creator ERROR); install/overview lives in `references/overview.md`.
- `SKILL.md` slimmed under the 5000-word guidance; expansion lenses, Wave 0, and the full troubleshooting table moved to `references/`.
- Deep Expansion lens names in docs now match `EXPANSION_LENSES` exactly (16 names; `docs` and `ux-copy` are separate — the old merged `docs / ux-copy` row was rejected by `expansion-record`).
- `config-set --no-expand-after-goals` can turn the expansion phase off again (previously only `--expand-after-goals` existed).
- `TOKEN_BASE` is only charged when a round introduces new text/binary units; verify-only / commit-only closes no longer drain `max_tokens`.
- `parse_time` only rewrites a trailing `Z` as UTC (mid-string `Z` is left alone).
- Secret scan: `api_key` pattern uses a scoped `(?i:...)` group (Python 3.11+ safe); `+++` path parsing handles quoted paths and `/dev/null`.
- Path guard: `dir/**` now matches the directory itself and its whole subtree (gitignore-like).
- `detect-verify` probes the installed `gitleaks` subcommand (`detect` vs `git`) instead of assuming `gitleaks git`.
- CLI honors the `[ERROR]+2` contract for `ValueError`/`KeyError`/`TypeError`, and UTF-8 stdio wrapping is idempotent with line buffering.
- Log rotation keeps 3 generations (`.1`–`.3`) instead of overwriting a single `.1`.

### Changed

- Audit notes and proposal archive moved under `docs/`; version authority and the consistency test now reference `references/overview.md`.
- `config-set` help and troubleshooting document both expand flags.


## 1.3.3 (2026-09-18)

Second autonomous iteration: fourth scout wave (CLI surface / test blind-spot
matrix / docs consistency) landed 10 more candidates.

### Fixed

- `init` numeric knobs reject negatives up front (a negative
  `max_blocked_in_a_row` silently stopped the loop at zero rounds; the other
  knobs faked a successful init then failed on every config load). Zero stays
  legal where it is meaningful (max_rounds 0, retries 0).
- `complete-round --review-score` is range-checked (1-5) even without a
  configured threshold — an out-of-band 99 pinned the learned calibration.
- `commit --round 0` no longer falls through the truthiness check into the
  open-round error; `--round`/`--tokens` reject non-positive values.
- `detect-verify --json` now carries `ok`/`message` in every mode (shape was
  drifting between --apply and plain).
- docs: `--goal`/`--goals-from-prompt` last-write-wins documented; the
  "skipped in batched mode" commit description corrected; the self-depending
  example fixed; README project layout lists all nine modules; the Windows
  junction example is free of stray control characters.

### Added

- Test blind-spot matrix round: merge-commit undo guidance, goal-met seed
  boundary values, push-without-remote JSON contract, a 15-command `--dry-run`
  zero-mutation scan, report `--output` relative-to-repo positive case,
  uninitialized-guard matrix, commit identity gate, push-failure warning
  branch, agent empty-env contract. The dry-run scan caught and fixed a real
  bug (`directive-remove --dry-run` actually removed the directive).
- `directive-list` entries now carry their 1-based `index`
  (`directive-remove --index` source of truth).
- `AUTOPILOT_AGENT` invalid values warn on stderr instead of silently
  degrading to generic.
- `depends_on`: unknown ids warn loudly (forward references stay legal);
  self-reference is rejected.

## 1.3.2 (2026-09-17)

Hardening release from a three-agent audit (robustness deep-review, functional
completeness, test quality). No protocol changes — the v1.3.0/v1.3.1 semantics
are unchanged; the edges stop biting.

### Fixed

- `--confidence nan` no longer bypasses the discount: the CLI uses a chained
  range check, the scorer falls back to the default for NaN/±inf/bool/strings,
  and NaN `review_score`s are dropped from both calibration ledgers (NaN used
  to clamp to the 1.0/1.5 ceilings).
- `_mark_selection`: the below-floor quick-win fallback now obeys the predicted
  quota and the late-run cut (a value-2 predicted quick-win used to sneak into
  every batch, even with `max_predicted_per_round: 0`).
- Seed state machine: terminal states (`verified`/`refuted`/`rejected`) are
  immutable — a cancelled round can no longer resurrect a verified seed; seed
  write-back checks ownership (`promoted_candidate_id` must belong to the
  closing round) and warns (instead of logging success) when the seed no longer
  exists; write-back is folded into the round-close state save (no crash window
  between backlog and seed ledger).
- Seed ids are monotonic after truncation — a truncated `seed-001` is never
  reused, so stale `from_seed` references can't point at a newer seed.
- Junk in hand-edited state degrades cleanly: seed `value`/`effort`/`risk`
  strings coerce or fall back; `±inf` values raise no OverflowError; corrupt
  `type_stats` values and a malformed `backlog.json` fail with a clear message
  and exit 2 (no traceback); `check`'s expansion payload skips non-dict entries.
- Windows console/pipe encoding: the CLI forces UTF-8 (errors replaced) on
  stdout/stderr — zh reports no longer crash on non-GBK characters.

### Added

- `seed-reject --id <id> --reason "<why>"`: the missing write path for the
  `rejected` state (evidence check refused the hypothesis). Rejected seeds
  leave the open-seeds list, making SKILL.md's Wave 0 exception reachable.
- `goal-met` dedupes repeated `--next-step` seeds per goal; goal events record
  the last completed round's commit SHA(s); seeds carry `source_event_id`.
- `report` / `retrospective` ranking now honors `completed_goals` (goal-chain
  bonus consistent with `backlog-rank`).
- Test suite: adversarial direct unit tests (state machine, confidence table,
  id monotonicity, selection quota edges), 10 subprocess regressions (corrupt
  data fail-clean, dedupe, write-back warn, field coercion), config validation
  matrix entries, wider `GIT_*` isolation, subprocess timeouts.

### Expansion waves (same release; two scout waves + hardening rounds)

- `goal-met` text mode now echoes the created seed ids (Wave 0's next step
  needs `--from-seed <id>`; agents used to guess `seed-00N`).
- Goal text is normalized (NFC + zero-width/BOM stripped + trimmed) before
  recording and inside `all_goals_met`: an invisible character could mark a
  goal "met" while the stop condition stayed false forever. A `--goal` that
  matches no configured goal records a warning.
- Report/retrospective hardening: markdown table cells (backlog, history,
  seeds) and suggestion lines sanitize newlines/tabs/pipes; `--output`
  relative paths resolve against `--repo`, not the process CWD.
- Audit trail: `state-migrate`, `config-drift`, `analysis-load`, and
  `integrity` (state/backlog validation failures) events in `log.jsonl`.
- `directive-remove --index N` (directives.json was add-only); malformed
  `directives.json` now fails cleanly like state/backlog.
- Fail-clean completeness: corrupt `current_round` (missing `round`) and
  junk `history` entries exit 2 with a message instead of KeyError/AttributeError
  (the old failure bricked the run — begin-round refused while every closer
  crashed); malformed `--repo` paths surface as `[ERROR]` + exit 2 via an
  OSError net in the entry point.
- Guidance: unknown seed/candidate ids list the open/pending ids; `undo-round`
  on a merge commit points at `git revert -m 1` instead of a phantom conflict.
- Consistency: `backlog-update`/`backlog-pick`/`backlog-remove` require init
  like their siblings; empty commit subjects no longer leak bare SHAs into
  `suggested_themes`.
- Performance: the test harness dispatches in-process (589 interpreter startups
  eliminated), setup writes repo-local git config directly, and hot commands
  merge redundant git calls — suite runtime 358s → ~193s.
- SKILL.md: init flag list completed (`--allow-uncommitted-changes`/`--force`),
  lens→helper-signal map for Deep Expansion subagents.
- Guards and scanners: `deny_paths`/`allow_paths` patterns are normalized to
  forward slashes (a Windows-style `secrets\\` deny rule silently never
  matched — fail-open) and `**/` collapses to zero directories
  (`src/**/*.py` now also matches `src/a.py`); the secret scanner catches
  PKCS#8 `ENCRYPTED PRIVATE KEY` blocks and `gho_/ghs_/ghu_/ghr_` GitHub
  tokens, and `sk-` requires a word boundary (long hyphenated words ending in
  "-sk-" no longer block commits); `--deadline` overflow durations fall to the
  friendly parse error; `git push` prefers `origin`/`upstream` over the
  alphabetically-first remote.
- Release hygiene: `scripts/autopilot/__init__.py` gains `__version__` (single
  authority) with a `--version` flag and a consistency test across SKILL.md /
  openai.yaml / README / CHANGELOG; CI adds a concurrency group, job timeouts,
  and package-wide syntax check; README documents the shipped-file surface and
  junction/symlink installs; `agents/openai.yaml` gains a description with the
  trigger phrases.

## 1.3.1 (2026-09-17)

刀 B — anti-noise guardrails for direction-seed predictions (proposal §6).
Predictions now carry belief, a quota, and their own ledger, so a run of wrong
hypotheses cannot crowd out real observed work.

### Added

- Candidates accept `origin` (`observed` | `predicted` | `expansion`, default
  `observed`; `--from-seed` defaults `predicted`), `confidence` (0.5-1.0,
  default 0.75 for predicted/expansion, observed always 1.0), `based_on` (the
  goal the prediction came from; from-seed defaults to the seed's source goal),
  and `evidence` (audit-only).
- Expected-mode scoring multipliers: `confidence_factor` (the candidate's
  confidence) and `goal_chain_factor` (`based_on` matches a met goal → 1.08,
  deliberately below the dependency-unlock 0.15). Both land in
  `score_breakdown` and are neutral (1.0) for observed work — legacy ranking
  order is unchanged.
- Predicted sub-account (`compute_predicted_account`): predicted-origin
  candidates keep their own completed/blocked/review ledger and are excluded
  from `type_stats`. With fewer than 3 resolved predictions, scoring uses a
  conservative prior (type success rate × 0.75); with enough samples the
  sub-account's own success rate and calibration take over, so consecutive
  failures sink future predictions without contaminating observed work.
- `max_predicted_per_round` (default 1): at most one predicted-origin candidate
  per recommended batch; `null` disables. Observed wins score ties. In the
  late run (progress > 0.7) predicted work is cut entirely while observed
  candidates remain ready.
- `report` gains a 「方向假设 / Direction seeds」 section: the seed table plus
  the predicted sub-account hit rate; predicted backlog rows are marked `[P]`.
- `init --max-predicted-per-round N`; `ranking_mode: classic` deliberately
  ignores every prediction factor (legacy ratio stays pure).

## 1.3.0 (2026-09-17)

Post-Goal Direction Prediction (Wave 0): completed goals become predicted
follow-up directions ("because we shipped A, B is next"), consumed before any
lens-scan expansion. Designed in `docs/post-goal-prediction-proposal.md`
(刀 A; the 刀 B anti-noise ranking factors ship separately in 1.3.1).

### Added

- `goal_events` / `goal_seeds` in `state.json` (schema v5 → v6, migrated
  idempotently on read; `completed_goals` stays a plain string array; lists are
  bounded at 20 events / 50 seeds with 500-char text caps).
- `goal-met --next-step <title>` (repeatable) — each occurrence creates one
  direction seed; `--unlocked-capability`, `--seed-type/--seed-value/--seed-effort`
  override the defaults (seed type defaults to the first non-saturated type);
  `--no-auto-context` skips the automatic snapshot. Every call also records a
  structured goal event (recent commit topics, saturated types, round candidates).
- `backlog-add --from-seed <id>` — promotes an open seed into a candidate
  (title/type/value/effort/risk default to the seed; explicit flags override;
  the candidate carries `from_seed` + `hypothesis`; the seed becomes `promoted`).
- Seed write-back on round close: `complete-round` → `verified`,
  `block-round` → `refuted` (block reason stored as notes — failed hypotheses
  never re-enter the pool to game the stats), `cancel-round` → `open` again.
- `check` in the expand phase reports an `expansion` context: open seeds,
  completed goals, recent/saturated/underused types, suggested themes. The key
  set is stable — `seeds` is `[]` rather than a missing key when no seeds exist;
  iterate-phase `check --brief` output is unchanged (no `expansion` key).
- Thin/empty-backlog warnings in the expand phase point at Wave 0 (seed
  verification) before lens-scan Deep Expansion.
- SKILL.md: Post-Goal Direction Prediction chapter (causal hypothesis classes,
  hypothesis loop, Wave 0 / Wave 1+ ordering with the all-seeds-dead exception),
  new Anti-Idle violations for prediction without verification.

## 1.2.1 (2026-09-11)

Audit hardening from multi-lens Deep Expansion: fail-closed guards, ready-aware
check signals, protocol fixes that remove remaining early-stop / idle paths.

### Fixed

- Secret scan and `max_round_scope` no longer **fail open** when `git diff` /
  `--numstat` fails — both refuse instead of treating the tree as clean/empty.
- `report` / `retrospective` honor `--json` (wrap markdown in a JSON object)
  instead of printing raw Markdown.
- `max_rounds` now counts cancelled + reverted rounds, matching the round-number
  counter (previously cancel churn could never hit the budget stop).
- Lock from **another hostname** is no longer deleted as stale (shared-disk
  safety); the run refuses until the lock is removed manually.
- `git checkout` of state-controlled branch names is validated
  (`_assert_safe_ref_name`) so a corrupted `state.json` cannot inject git options.
- `finish` retrospective write failures warn instead of being silently swallowed.
- `check` `needs_expansion` / `action_hint` treat **ready==0** (dependency-blocked
  pending pool) as expand, not work — no more check↔begin-round deadlock.
- `begin-round` refuses an empty round when the backlog has ready pending
  candidates (exploratory empty rounds still allowed when nothing is ready).
- `backlog-add` refreshes `last_activity_at` so expansion scouting does not burn
  `max_minutes` without any recorded activity.

### Docs / protocol

- Stop Conditions: goals stop only when `expand_after_goals` is false.
- Deep Expansion: expand **in parallel with** ready work (no expand-only deadlock);
  serial in-process lens fallback when the host has no subagent tool.
- Undo guidance unified on `undo-round` (no competing `git revert` advice).
- Config example, init flags, check --brief fields, ranking/secret-pattern docs
  brought in line with 1.1.0/1.2.0 behavior.

## 1.2.0 (2026-09-11)

Anti-early-stop and anti-idle protocol. Empty or thin backlog is no longer an
escalation/stop; it is a mandatory Deep Expansion trigger. The agent must keep
working (or spawn explore subagents) until a real budget stop, never wait out
the deadline.

### Added

- `min_pending_candidates` config (default 3) and `init --min-pending-candidates N`.
- `check` now reports `backlog` (`pending`, `ready`, `min_pending_candidates`,
  `needs_expansion`) and `action_hint` (`work` | `expand` | `stop`).
- When pending backlog is below the threshold (or empty), `check` warns to run
  Deep Expansion — spawn explore subagents, `backlog-add` value-gated
  candidates — instead of idling.
- SKILL.md: **Deep Expansion Protocol** (3-6 parallel explore subagents across a
  rotating 16-lens set: architecture, tests, security, perf, docs/DX, debt,
  API, concurrency, i18n/encoding, config, observability, packaging, data
  integrity, UX copy, deps, cross-cutting resilience) and **Anti-Idle
  Discipline** (every continue=true check must begin-round or expand; waiting
  out the deadline is a protocol violation).
- Failed expansion waves never escalate the conversation — they escalate
  effort (new lenses → lower value floor → deeper end-to-end reads → wider
  scope). Escalation is reserved for true external blockers and budget stops.

### Changed

- Quality gate: "no clear value" no longer means stop-and-ask on the first
  miss; it means Deep Expansion first. Empty/thin backlog never escalates —
  keep expanding while budgets remain.
- Expansion Phase is continuous (thin backlog / empty backlog / goals met),
  not only after `expand_after_goals`.
- Safety Rules: never idle until the deadline while `continue` is true.

## 1.1.0 (2026-09-11)

Ranking overhaul: the backlog now ranks by **expected value per round** instead of
a value/effort ratio, so cheap busywork no longer systematically outranks valuable
work.

### Added

- `ranking_mode` config (`expected` default / `classic`): expected-value scoring is
  `value × success rate (from the type's blocked history) × value calibration
  (learned from past self-review scores) × dependency-unlock bonus × budget-aware
  risk factor × saturation × prospective backlog-mix penalty ÷ log2(1+effort)`.
  Rounds — not effort — are the scarce resource, so effort only breaks ties.
- `min_candidate_value` (default 3): below-floor candidates are demoted
  (`below_floor: true`) and at most one quick-win fills a remaining round slot;
  `begin-round` warns when several below-floor candidates are picked together.
- `max_same_type_per_round` (default 2): diversity quota applied when marking the
  recommended round batch.
- Batch cutoff: recommended-round selection stops once the score drops below 40%
  of the best eligible candidate.
- `backlog-rank` entries now carry `selected`, `below_floor`, and `unlocks`, and
  `score_breakdown` exposes every factor (success_rate, calibration, unlock_bonus,
  risk_weight, mix_penalty, effort_cost).
- Value calibration: `complete-round --review-score` is written back to completed
  candidates; per-type calibration (clamped 0.6-1.5, needs ≥3 samples) discounts
  types the agent habitually over- or under-rates.
- Risk weight grows with the consumed round budget (0.05 → 0.15): early rounds
  take swings at risky work, late rounds play it safe.

### Changed

- Default ranking order for mixed backlogs: high-value/larger-effort candidates
  now outrank trivial low-value ones (previously the opposite). Set
  `ranking_mode: classic` to restore the old order.

## 1.0.0 (2026-09-11)

Audit-driven hardening release. No workflow contract changes; all existing
commands keep their CLI surface and JSON shapes (contract tests added).

### Security

- Secret-scan findings are masked before being written to `.autopilot/log.jsonl`
  or printed to stdout — the scan no longer leaks the very secrets it catches.
- `allow_paths`/`deny_paths`: staged paths are now read with
  `core.quotepath=false`, and matching is case-agnostic with directory-prefix
  support (`src/`, `src`), so deny rules can no longer be bypassed via
  quotePath escaping or case games and the documented directory form works.
- Built-in secret patterns extended: `github_pat_` tokens and JWTs are caught;
  `sk-` now matches `sk-proj-`/`sk-ant-` style keys.
- `--allow-secrets` bypasses are now recorded in the audit log
  (`secrets_bypassed: true`).
- `report --output`/`retrospective --output` refuse paths outside the target
  repository unless `--force` is passed.
- `check` warns when `.autopilot/config.json` changed since `init`
  (config fingerprint in state.json) — check_commands are executed by the loop,
  so silent config changes are surfaced.
- Invalid user regex in `secret_patterns` fails with a clean error, not a
  traceback.

### Fixes

- `git status` failures inside `_porcelain_entries` no longer silently report a
  clean working tree; they exit with a clear error.
- Non-ASCII (e.g. Chinese) file names are unquoted correctly (bytes → UTF-8,
  not `unicode_escape` mojibake) and no longer corrupt dirty-tree checks or
  path guards.
- `state.json` field corruption (e.g. string counters) now fails with a clean
  error instead of a traceback.
- Dead lock-file probe on Windows: unparseable `tasklist` output now keeps the
  lock (conservative) instead of deleting it.

### Performance / robustness

- `.autopilot/log.jsonl` rotates at 5 MB (`log.jsonl.1`) and warns to stderr
  when a log write fails instead of silently dropping audit entries.
- `state.json` history is trimmed to the last 100 rounds and long text fields
  are capped, so long-running loops do not grow state without bound.
- The lock file is created atomically (`O_CREAT|O_EXCL`), removing the
  check-then-write race; Windows stale-lock probing timeout dropped to 3 s.
- `check` runs fewer git subprocesses (identity check moved to `commit`/
  `diagnose`, where it is enforced); backlog updates during round close are
  batched into a single read/write.
- Secret patterns are precompiled; the staged diff is fetched with `-U0`.

### Refactoring

- `commands.py` split by concern: `secrets.py` (secret scanning), `guard.py`
  (path allow/deny matching), `verify.py` (verification command discovery).
  Token estimation now has a single implementation in `io.estimate_tokens_for_round`.
- Round-lifecycle bookkeeping (complete/block/cancel/finish) consolidated into
  one `_close_round` helper.
- `state.ensure_branch_impl` renamed to `state.ensure_branch`; `config`
  parameters renamed to `cfg` to stop shadowing the config module.
- CLI dispatch uses `set_defaults(func=...)` (single registration point per
  command); `state.default_state()` is the single authority for state defaults.

### Engineering

- Added GitHub Actions CI (ubuntu/windows × Python 3.8/3.13: syntax check +
  full test suite), a version in `SKILL.md`, and this changelog.
- `--dry-run` is now honored by all state-changing commands, including
  `backlog-add/update/remove/pick`, `directive-add`, `ensure-branch`, and
  `detect-verify --apply`, as SKILL.md always promised.
- Entry script works under `python -P`/`PYTHONSAFEPATH` (explicit sys.path
  bootstrap).
- Expanded test suite: backlog-pick coverage, parametrized secret-pattern
  tests, revert-conflict, corrupt lock/state/analysis failure paths, detached
  HEAD, push failure, JSON contract tests, git environment isolation.
