"""The shipped helper CLI surface as pure data (leaf module: zero internal imports).

miner's user-gap scanner needs to know which commands/flags the helper actually
ships, but cli imports miner at module level — a lazy reverse import used to be
required and degraded silently to an empty surface on any failure. The table
lives here instead so the dependency stays one-way (miner -> surface).

Anti-drift contract: ``surface_from_parser`` re-extracts the table from a live
argparse parser, so a test can compare ``CLI_SURFACE`` against
``cli.build_parser()`` output and fail loudly when they drift. When a command
or flag changes in cli.py, regenerate the matching entry here from
``surface_from_parser(cli.build_parser())``.
"""

# Command name -> sorted option strings, exactly the flags build_parser
# registers for that subcommand (argparse's automatic -h/--help included).
# This is the whole surface miner consumes: names and flags, no help text.
CLI_SURFACE = {
    'init': [
        '--allow-path', '--allow-uncommitted-changes',
        '--auto-archive-completed', '--branch-mode',
        '--candidates-per-round', '--check-commands', '--checkpoint-every',
        '--commit-every-rounds', '--commit-message-prefix',
        '--custom-evaluator', '--custom-scanner', '--deadline',
        '--deny-path', '--dry-run', '--expand-after-goals', '--force',
        '--goal', '--goals-from-prompt', '--help', '--json',
        '--max-blocked-in-a-row', '--max-expansion-per-round',
        '--max-expansion-waves', '--max-minutes',
        '--max-predicted-per-round', '--max-round-scope', '--max-rounds',
        '--max-same-type-per-round', '--max-tokens', '--min-candidate-value',
        '--min-pending-candidates', '--no-allow-uncommitted-changes',
        '--no-auto-archive-completed', '--no-expand-after-goals',
        '--no-predicted-ratchet', '--no-prune', '--no-push',
        '--no-scan-secrets', '--no-track-state', '--non-goal', '--portfolio',
        '--predicted-ratchet', '--profile', '--push', '--ranking-mode',
        '--repo', '--report-lang', '--retries-per-round',
        '--review-threshold', '--scan-secrets', '--secret-pattern',
        '--smoke-commands', '--track-state', '--type-saturation-threshold',
        '--verify-every-rounds', '-h'
    ],
    'read': [
        '--help', '--repo', '-h'
    ],
    'dashboard': [
        '--help', '--no-open', '--port', '--repo', '--serve', '--stop', '-h'
    ],
    'diagnose': [
        '--help', '--repo', '-h'
    ],
    'begin-round': [
        '--candidate-id', '--dry-run', '--falsify-by', '--help',
        '--hypothesis', '--json', '--mode', '--override-reason', '--reason',
        '--repo', '--title', '-h'
    ],
    'complete-round': [
        '--below-threshold', '--commit-sha', '--dry-run', '--help', '--json',
        '--outcome', '--repo', '--review-notes', '--review-score',
        '--summary', '--title', '--tokens', '--unverified-visual', '-h'
    ],
    'block-round': [
        '--dry-run', '--help', '--json', '--reason', '--repo', '--title',
        '--tokens', '-h'
    ],
    'cancel-round': [
        '--dry-run', '--help', '--json', '--reason', '--repo', '--title',
        '--tokens', '-h'
    ],
    'commit': [
        '--allow-secrets', '--dry-run', '--help', '--json', '--repo',
        '--round', '--summary', '-h'
    ],
    'undo-round': [
        '--dry-run', '--help', '--json', '--repo', '--sha', '--summary',
        '--title', '-h'
    ],
    'goal-met': [
        '--dry-run', '--evidence', '--goal', '--help', '--json',
        '--next-step', '--no-auto-context', '--repo', '--round',
        '--seed-effort', '--seed-type', '--seed-value',
        '--unlocked-capability', '-h'
    ],
    'seed-reject': [
        '--dry-run', '--help', '--id', '--json', '--reason', '--repo', '-h'
    ],
    'finish': [
        '--archive-reports', '--dry-run', '--force', '--help', '--json',
        '--reason', '--repo', '--stay', '-h'
    ],
    'report': [
        '--force', '--help', '--json', '--lang', '--output', '--repo', '-h'
    ],
    'retrospective': [
        '--force', '--help', '--json', '--lang', '--output', '--repo', '-h'
    ],
    'analysis-save': [
        '--content', '--dry-run', '--help', '--json', '--name', '--repo',
        '-h'
    ],
    'analysis-load': [
        '--help', '--repo', '-h'
    ],
    'directive-add': [
        '--directive', '--dry-run', '--help', '--json', '--repo', '--text',
        '-h'
    ],
    'directive-list': [
        '--help', '--repo', '-h'
    ],
    'directive-remove': [
        '--dry-run', '--help', '--index', '--json', '--repo', '-h'
    ],
    'secret-scan': [
        '--help', '--json', '--repo', '-h'
    ],
    'detect-verify': [
        '--apply', '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'mine': [
        '--apply', '--dry-run', '--help', '--json', '--kind', '--limit',
        '--repo', '-h'
    ],
    'config-set': [
        '--auto-archive-completed', '--candidates-per-round',
        '--check-commands', '--checkpoint-every', '--clear-check-commands',
        '--clear-custom-evaluators', '--clear-custom-scanners',
        '--clear-deadline', '--clear-max-blocked-in-a-row',
        '--clear-max-expansion-waves', '--clear-max-minutes',
        '--clear-max-rounds', '--clear-max-tokens', '--clear-non-goals',
        '--clear-portfolio', '--clear-smoke-commands',
        '--commit-every-rounds', '--custom-evaluator', '--custom-scanner',
        '--dashboard', '--dashboard-port', '--deadline', '--dry-run',
        '--expand-after-goals', '--help', '--json', '--max-blocked-in-a-row',
        '--max-expansion-waves', '--max-minutes', '--max-rounds',
        '--max-tokens', '--no-auto-archive-completed', '--no-dashboard',
        '--no-expand-after-goals', '--no-predicted-ratchet', '--no-push',
        '--no-scan-secrets', '--non-goal', '--portfolio',
        '--predicted-ratchet', '--profile', '--push', '--repo',
        '--report-lang', '--scan-secrets', '--smoke-commands',
        '--verify-every-rounds', '-h'
    ],
    'expansion-record': [
        '--applied', '--dry-run', '--findings', '--help', '--json', '--lens',
        '--repo', '-h'
    ],
    'field-test-record': [
        '--dry-run', '--help', '--json', '--notes', '--repo', '--rounds',
        '--target-repo', '--types-completed', '--verdict', '-h'
    ],
    'backlog-add': [
        '--based-on', '--confidence', '--depends-on', '--dry-run',
        '--effort', '--effort-level', '--evidence', '--from-idea',
        '--from-seed', '--help', '--impact', '--json', '--lane', '--origin',
        '--reason', '--repo', '--risk', '--title', '--type', '--value', '-h'
    ],
    'backlog-update': [
        '--depends-on', '--dry-run', '--effort', '--help', '--id', '--json',
        '--reason', '--repo', '--risk', '--status', '--title', '--type',
        '--value', '-h'
    ],
    'backlog-remove': [
        '--candidate-id', '--dry-run', '--help', '--id', '--json', '--repo',
        '-h'
    ],
    'backlog-list': [
        '--help', '--repo', '-h'
    ],
    'backlog-rank': [
        '--brief', '--help', '--pending-only', '--repo', '--top', '-h'
    ],
    'backlog-pick': [
        '--dry-run', '--help', '--id', '--json', '--repo', '-h'
    ],
    'ensure-branch': [
        '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'branch-gc': [
        '--base', '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'push': [
        '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'round-prep': [
        '--help', '--repo', '--top', '-h'
    ],
    'check': [
        '--brief', '--help', '--repo', '-h'
    ],
    'detect-agent': [
        '--help', '--home', '--repo', '-h'
    ],
    'profile': [
        '--help', '--repo', '-h'
    ],
    'idea-add': [
        '--dry-run', '--falsify-by', '--help', '--json', '--lane', '--repo',
        '--revisit-when', '--rollback-cost', '--source', '--status',
        '--tags', '--title', '--why', '-h'
    ],
    'idea-list': [
        '--help', '--repo', '--status', '-h'
    ],
    'idea-resolve': [
        '--dry-run', '--help', '--id', '--json', '--notes', '--reason',
        '--repo', '--revisit-when', '--status', '-h'
    ],
    'idea-recombine': [
        '--help', '--limit', '--repo', '-h'
    ],
    'capability-add': [
        '--connect', '--domain', '--dry-run', '--entry', '--help', '--json',
        '--maturity', '--name', '--operators', '--repo', '--tags', '-h'
    ],
    'capability-list': [
        '--help', '--repo', '-h'
    ],
    'capability-gaps': [
        '--help', '--limit', '--operator', '--repo', '-h'
    ],
    'eval-run': [
        '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'backlog-archive': [
        '--dry-run', '--help', '--json', '--repo', '-h'
    ],
    'round-start': [
        '--allow-empty', '--candidate-id', '--dry-run', '--falsify-by',
        '--help', '--hypothesis', '--json', '--mode', '--override-reason',
        '--reason', '--repo', '--title', '-h'
    ],
}

def surface_from_parser(parser):
    """Re-extract the {command: [option strings]} table from a live argparse
    parser. Reads only the add_subparsers branch (the same shape as
    CLI_SURFACE, sorted lists included) so the table can be compared against
    the real parser; a parser without subparsers yields an empty table. Pure
    function: reads parser state, mutates nothing."""
    import argparse
    surface = {}
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, sub in (getattr(action, "choices", None) or {}).items():
            opts = set()
            for sub_action in getattr(sub, "_actions", []):
                opts.update(sub_action.option_strings or [])
            surface[str(name)] = sorted(opts)
    return surface
