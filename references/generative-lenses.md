# Generative Lenses & Divergent Expansion (1.17)

Single authority for generative lens names is `GENERATIVE_LENSES` in
`scripts/autopilot/state.py`. `expansion-record --lens <name>` accepts names
from both `EXPANSION_LENSES` (audit track) and `GENERATIVE_LENSES` (generative
track). Keep this table and the constant in the same order and spelling.

## Generative lens catalog (8)

| Lens | Core question (beyond bug/lint audits) | Required evidence |
|---|---|---|
| user-journey | Run one core user task end-to-end from scratch; where did you hesitate, repeat steps, or recover manually? | real command/UI transcript + exact friction step |
| composition | Pair two existing modules or capabilities (`idea-recombine`): what new workflow emerges from `A × B`? | two existing entry points + one user task only possible together |
| inversion-deletion | Which mechanism is bloated? What single primitive deletes 3 existing code paths? | list of N redundant locations + target unified abstraction |
| friction-to-default | Which repeated flag, troubleshooting step, or manual ritual should become a smart default or one-shot command? | frequency evidence in docs, troubleshooting, or `log.jsonl` |
| boundary-push | Push scale, heterogeneity, concurrency, or offline conditions 10×: where does the system break first? | probe command + actual failing output or timing |
| benchmark-gap | Compared to domain best practices (or local reference repos/specs), what high-leverage capability is missing? | explicit comparison item + measurable gap |
| failure-ux | Inject bad inputs, missing deps, interrupted runs, or permission errors: does failure output give a copy-paste fix? | fault-injection command + actual error text |
| adjacent-possible | What recently shipped primitive unlocked a new capability that is only one wiring step away? | shipped commit/entry point + unwired caller or scenario |

## 8 Orthogonal Expansion Operators (`capability-gaps`)

Every tracked capability in `.autopilot/capabilities.json` can be checked
against 8 reusable operators (`capability-add` / `capability-gaps`):

1. `batch` — handle multiple items in one invocation.
2. `resume` — checkpoint/resume or idempotent re-run after interruption.
3. `configurable` — replace hardcoded assumptions with validated config/flags.
4. `preview-undo` — dry-run preview or reversible undo before risky writes.
5. `export-viz` — emit structured JSON/Markdown/report or concise visual output.
6. `error-recovery` — explain failure causes with a concrete recovery command.
7. `observability` — emit counters, deltas, timings, or structured audit events.
8. `compose` — connect this capability to another workflow or entry point.

## Falsifiable Hypothesis Card (required for `explore` / `spike`)

Every `explore`-lane proposal or `spike` round must answer four questions before
entering work:

1. **Who / Friction**: one user sentence naming who benefits and what gets easier.
2. **Why now**: concrete repo evidence, metric, or analogy (`A × B`).
3. **Minimal falsification criterion (`--falsify-by`)**: the cheapest signal that proves the idea is NOT worth building.
4. **Rollback / deletion cost**: low / medium / high — what stays behind if killed.

Write proposals lacking a falsification criterion into `idea-add --status dormant`
instead of forcing them into `implement` rounds.

## Four-Role Separation (anti-tunnel-vision)

When the runtime supports subagents (otherwise run sequentially with a fresh
focus pass), isolate divergent thinking from implementation:

- **Explorer**: ignores effort/risk; uses Generative Lenses, `idea-recombine`, and
  `capability-gaps` to pitch 5–8 concrete proposals (at least 2 deletions/simplifications).
- **Simulated User**: reads only README + public CLI/UI (not internals); performs
  one real task and logs friction (`round-start --mode user-walk`).
- **Adversarial Critic**: rejects fake needs, checks `non_goals`, demands a
  1/5-cost alternative, and checks rollback safety.
- **Maker**: executes only approved slices via `implement`, `spike`, or `simplify`.

## Delegating to Specialist Skills

When a detected `profile` matches an installed specialist skill, delegate the
exploration/audit pass instead of re-inventing domain expertise; keep
`auto-iterate-project` as the meta-loop (state, backlog, verification, commit,
stop budgets):

- `node-web`: frontend design, accessibility (`a11y-debugging`), performance (`debug-optimize-lcp`).
- `game-project`: balance simulation (`game-balance-lab`), UX audit (`game-ux-audit`), level design.
- `python-pkg` / `rust-cli` / `go-service`: adversarial review (`requesting-code-review`), TDD.
- Complex ambiguous ideas before coding: `brainstorming` / `writing-plans`.

## Dual-Track Rotation Rules

1. Alternate Audit Lenses (`check.lenses_unused`) and Generative Lenses
   (`check.leap.generative_lenses_unused`) across waves.
2. Record every wave via `expansion-record --lens ... --findings N --applied M`.
3. Every few expansion rounds, run one `user-walk` or `simplify` round (net diff
   `<= 0` lines) so growth stays lean and grounded in real use.
4. Treat `spike` kills (`complete-round --outcome kill`) as **successful learning**,
   not failures: they leave `blocked_streak` untouched and record the killed
   hypothesis in `.autopilot/ideas.json` so later waves do not reinvent it.
