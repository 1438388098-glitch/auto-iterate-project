"""Command handlers: init, rounds, backlog, commit, check, report, push, undo.

Orchestration only: secret scanning lives in ``secrets``, path guarding in
``guard``, verification discovery in ``verify``, and token estimation in
``io.estimate_tokens_for_round``."""

import json
import math
import sys
import uuid
from pathlib import Path

from . import config, ideas, io, plugins, state
from .guard import path_allowed
from .secrets import scan_staged_diff
from . import miner
from .verify import detect_smoke_commands, detect_verify_commands
from .check_view import (
    check_text,
    backlog_watch,
    brief_rank_entry,
    build_check_payload,
    mining_exhausted,
    rank_for_selection,
    ready_valuable_count,
)


def emit_result(args, ok, message, data=None):
    """Print a result and return the exit code. JSON mode emits a single machine-readable object."""
    if getattr(args, "json", False):
        payload = {"ok": ok, "message": message}
        if data:
            payload.update(data)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if ok else 2
    if message:
        if ok:
            print(message)
        else:
            print(message, file=sys.stderr)
    return 0 if ok else 2


def _require_initialized(args, repo, message="[ERROR] state.json not found. Run init first."):
    """Refuse an uninitialized repo BEFORE acquiring the run lock: the lock
    mkdirs .autopilot/, so a refused command must not leave the state directory
    behind in a repo that never opted in. The explicit guards pass their own
    "not initialized" text; the default mirrors state.load_state's wording so
    the two message families stay stable."""
    if not config.state_path_for(repo).exists():
        return emit_result(args, False, message)
    return None


def _feature_branch_guard(repo, st, cfg, action):
    """Refusal message when HEAD has drifted from the run's autopilot branch,
    or None when it is safe to proceed. feature branch_mode only: a manual
    checkout to another branch must not let round commands commit on it (a
    complete-round push would then publish the wrong branch), and a detached
    HEAD would orphan the commit. current mode records no branch and gets no
    guard; ensure-branch stays available as the repair path."""
    if cfg.get("branch_mode") != "feature" or not st.get("branch"):
        return None
    expected = st["branch"]
    current = io.current_branch(repo)
    if current == "HEAD":
        return (
            "[ERROR] Detached HEAD; refusing to {} because the commit would be orphaned. "
            "This run's branch is '{}': run 'ensure-branch' or 'git checkout {}' first.".format(
                action, expected, expected
            )
        )
    if current != expected:
        return (
            "[ERROR] Branch drift: HEAD is on '{}' but this run's branch is '{}'. Refusing to {} "
            "so the run's commits do not land on (and get pushed from) the wrong branch. "
            "Run 'ensure-branch' or 'git checkout {}' first.".format(
                current, expected, action, expected
            )
        )
    return None


def cmd_init(args):
    repo = Path(args.repo).resolve()
    # Validate the git repo BEFORE any filesystem side effect: acquiring the
    # lock mkdirs .autopilot/, so a mistyped --repo must be rejected first —
    # and --dry-run promises a run that changes no state (cli help), lock file
    # included. Everything up to the lock is read-only.
    git_dir = io.git_dir_for(repo)

    state_path = config.state_path_for(repo)
    if state_path.exists() and not args.force:
        # Answered before the dirty-tree gate: an existing run must get the
        # "resume" hint, not a dirty-tree complaint about an init that will
        # never happen. Non-zero exit: silently dropping the new flags behind
        # an exit 0 made re-inits look successful while doing nothing.
        return emit_result(
            args, False,
            "[WARN] state.json already exists. Resume with read/check instead of reinitializing.",
        )

    cfg = config.default_config(repo)
    # Inherit the existing config only WITHOUT --force: with --force the
    # defaults plus this command line are the single source of truth, so
    # `init --force` is a real recovery exit for a corrupt config (it used
    # to carry the broken values over and re-create the same dead state).
    if not args.force:
        existing_config = io.load_json(config.config_path_for(repo), None)
        if existing_config is not None:
            cfg.update(existing_config)
    cfg["repo"] = str(repo)

    if args.goal:
        cfg["goals"] = args.goal
    if args.goals_from_prompt:
        cfg["goals"] = state.split_goals(args.goals_from_prompt)
    # Only negatives are illegal here (zero is meaningful: max_rounds 0
    # stops immediately, retries 0 disables retrying). This mirrors the
    # non-negative policy in load_config — before this gate, a negative
    # knob faked a successful init and then failed on every load, and
    # max_blocked_in_a_row < 0 silently stopped the loop with zero rounds.
    for knob in ("--max-rounds", "--max-minutes", "--max-tokens",
                 "--max-round-scope", "--retries-per-round",
                 "--max-blocked-in-a-row", "--max-expansion-per-round"):
        value = getattr(args, knob.lstrip("-").replace("-", "_"), None)
        if value is None:
            continue
        # `--max-minutes nan` passes every comparison, fakes a successful
        # init, and writes a literal NaN into config.json.
        if isinstance(value, float) and not math.isfinite(value):
            return emit_result(
                args, False,
                "[ERROR] {} must be a finite number (NaN/inf budgets never trigger).".format(knob),
            )
        if value < 0:
            return emit_result(
                args, False,
                "[ERROR] {} must be a non-negative integer (negative values "
                "silently stop the loop or fail on first load).".format(knob),
            )
    if args.max_rounds is not None:
        cfg["max_rounds"] = args.max_rounds
    if args.max_minutes is not None:
        cfg["max_minutes"] = args.max_minutes
    if args.deadline is not None:
        resolved = io.parse_deadline(args.deadline)
        if resolved is None:
            return emit_result(
                args, False,
                "[ERROR] Could not parse --deadline '{}'. Use an ISO timestamp "
                "(2026-08-10T08:00:00), a relative duration (+8h / +30min / +1d), "
                "or a local HH:MM wall-clock time.".format(args.deadline),
            )
        cfg["deadline"] = resolved
    if args.max_tokens is not None:
        cfg["max_tokens"] = args.max_tokens
    if args.max_round_scope is not None:
        cfg["max_round_scope"] = args.max_round_scope
    if args.branch_mode is not None:
        cfg["branch_mode"] = args.branch_mode
    if args.allow_uncommitted_changes:
        cfg["allow_uncommitted_changes"] = True
    if args.track_state:
        cfg["track_state"] = True
    if args.check_commands:
        cfg["check_commands"] = args.check_commands
    if getattr(args, "smoke_commands", None):
        cfg["smoke_commands"] = args.smoke_commands
    if args.push:
        cfg["push"] = True
    if args.commit_message_prefix is not None:
        cfg["commit_message_prefix"] = args.commit_message_prefix
    if args.retries_per_round is not None:
        cfg["retries_per_round"] = args.retries_per_round
    if args.candidates_per_round is not None:
        if args.candidates_per_round < 1:
            return emit_result(args, False, "[ERROR] --candidates-per-round must be a positive integer.")
        cfg["candidates_per_round"] = args.candidates_per_round
    if args.max_blocked_in_a_row is not None:
        cfg["max_blocked_in_a_row"] = args.max_blocked_in_a_row
    if args.commit_every_rounds is not None:
        if args.commit_every_rounds < 1:
            return emit_result(args, False, "[ERROR] --commit-every-rounds must be a positive integer.")
        cfg["commit_every_rounds"] = args.commit_every_rounds
    if args.verify_every_rounds is not None:
        if args.verify_every_rounds < 1:
            return emit_result(args, False, "[ERROR] --verify-every-rounds must be a positive integer.")
        cfg["verify_every_rounds"] = args.verify_every_rounds
    if args.checkpoint_every is not None:
        if args.checkpoint_every < 1:
            return emit_result(args, False, "[ERROR] --checkpoint-every must be a positive integer.")
        cfg["checkpoint_every"] = args.checkpoint_every
    if args.expand_after_goals is not None:
        cfg["expand_after_goals"] = bool(args.expand_after_goals)
    if args.review_threshold is not None:
        if args.review_threshold < 1 or args.review_threshold > 5:
            return emit_result(args, False, "[ERROR] --review-threshold must be an integer 1-5.")
        cfg["review_threshold"] = args.review_threshold
    if args.scan_secrets is not None:
        cfg["scan_secrets"] = args.scan_secrets
    if args.secret_pattern:
        cfg["secret_patterns"] = list(args.secret_pattern)
    if args.type_saturation_threshold is not None:
        if args.type_saturation_threshold < 0:
            return emit_result(args, False, "[ERROR] --type-saturation-threshold must be a non-negative integer.")
        cfg["type_saturation_threshold"] = args.type_saturation_threshold
    if getattr(args, "ranking_mode", None) is not None:
        cfg["ranking_mode"] = args.ranking_mode
    if getattr(args, "predicted_ratchet", None) is not None:
        cfg["predicted_ratchet"] = bool(args.predicted_ratchet)
    if getattr(args, "profile", None) is not None:
        cfg["profile"] = args.profile
    if getattr(args, "non_goals", None):
        cfg["non_goals"] = list(args.non_goals)
    if getattr(args, "portfolio", None) is not None:
        parsed_portfolio = _parse_portfolio_arg(args.portfolio)
        if parsed_portfolio is None:
            return emit_result(
                args, False,
                "[ERROR] Invalid --portfolio value '{}'. Use JSON '{\"exploit\":0.7,\"growth\":0.2,\"explore\":0.1}' or '0.7,0.2,0.1'.".format(args.portfolio),
            )
        cfg["portfolio"] = parsed_portfolio
    if getattr(args, "custom_scanners", None):
        cfg["custom_scanners"] = list(args.custom_scanners)
    if getattr(args, "custom_evaluators", None):
        cfg["custom_evaluators"] = list(args.custom_evaluators)
    if getattr(args, "mine_exclude", None):
        cfg["mine_exclude"] = list(args.mine_exclude)
    if getattr(args, "auto_archive_completed", None) is not None:
        cfg["auto_archive_completed"] = bool(args.auto_archive_completed)
    if args.min_candidate_value is not None:
        if args.min_candidate_value < 1 or args.min_candidate_value > 5:
            return emit_result(args, False, "[ERROR] --min-candidate-value must be an integer 1-5.")
        cfg["min_candidate_value"] = args.min_candidate_value
    if args.max_same_type_per_round is not None:
        if args.max_same_type_per_round < 1:
            return emit_result(args, False, "[ERROR] --max-same-type-per-round must be a positive integer.")
        cfg["max_same_type_per_round"] = args.max_same_type_per_round
    if getattr(args, "min_pending_candidates", None) is not None:
        if args.min_pending_candidates < 0:
            return emit_result(args, False, "[ERROR] --min-pending-candidates must be a non-negative integer.")
        cfg["min_pending_candidates"] = args.min_pending_candidates
    if getattr(args, "max_predicted_per_round", None) is not None:
        if args.max_predicted_per_round < 0:
            return emit_result(args, False, "[ERROR] --max-predicted-per-round must be a non-negative integer.")
        cfg["max_predicted_per_round"] = args.max_predicted_per_round
    # Negative values are already rejected by the knob gate above.
    if getattr(args, "max_expansion_per_round", None) is not None:
        cfg["max_expansion_per_round"] = args.max_expansion_per_round
    if getattr(args, "max_expansion_waves", None) is not None:
        if args.max_expansion_waves < 0:
            return emit_result(args, False, "[ERROR] --max-expansion-waves must be a non-negative integer.")
        cfg["max_expansion_waves"] = args.max_expansion_waves
    if args.allow_path:
        cfg["allow_paths"] = list(args.allow_path)
    if args.deny_path:
        cfg["deny_paths"] = list(args.deny_path)
    if args.report_lang is not None:
        cfg["report_lang"] = args.report_lang

    if not cfg.get("allow_uncommitted_changes") and not args.force and io.working_tree_dirty(repo):
        return emit_result(
            args, False,
            "[ERROR] Working tree is dirty and allow_uncommitted_changes is false. "
            "Commit or stash user changes, or run init with --allow-uncommitted-changes "
            "(or --force to override).",
        )

    if getattr(args, "dry_run", False):
        # Dry-run honesty（轮 15 候选 296）：真实 init 会过的 validate_config
        # （如坏 --secret-pattern 正则）dry-run 也要同样过，预检才算预检。
        config.validate_config(cfg, source="values from init flags")
        print(
            "[DRY-RUN] Would initialize autopilot state in {} with run_id {}, {} rounds, goals={}.".format(
                repo, uuid.uuid4().hex[:io.RUN_ID_LENGTH], cfg.get("max_rounds"), cfg.get("goals")
            ),
            file=sys.stderr,
        )
        return 0

    # Rejections above all happen before this lock: the lock is the first
    # filesystem side effect and is only taken once init is committed to
    # writing, so a refused init never leaves a .autopilot/ behind.
    with io.run_lock(repo):
        # Re-check under the lock: another init may have won the race between
        # the pre-lock check and here.
        if state_path.exists() and not args.force:
            return emit_result(
                args, False,
                "[WARN] state.json already exists. Resume with read/check instead of reinitializing.",
            )
        # Same validation the next load_config would apply — an init that
        # writes a config it could never re-load is a bricked run. The source
        # label keeps the error pointing at the init flag, not at a config
        # file that does not exist yet.
        config.validate_config(cfg, source="values from init flags")
        config.save_config(repo, cfg)
        started_at = io.now_iso()
        run_id = uuid.uuid4().hex[:io.RUN_ID_LENGTH]
        st = state.default_state(repo, cfg["goals"], config_fingerprint=io.file_sha256(config.config_path_for(repo)))
        st["run_id"] = run_id
        st["created_at"] = started_at
        st["started_at"] = started_at
        st["last_activity_at"] = started_at
        # Anchor for run-level monotonic token accounting: everything this run
        # commits is measured from here (EMPTY_TREE on an unborn repo).
        init_head = io.run_git(repo, "rev-parse", "--verify", "-q", "HEAD")
        st["run_start_sha"] = init_head.stdout.strip() if init_head.returncode == 0 else io.EMPTY_TREE
        # 项目总框架：init 扫描存档，观察台生长树据此绘制完整骨架。
        # 扫描失败不阻塞 init——project_map 留空，树回退纯轮次叠加层。
        try:
            from . import dashboard_data
            st["project_map"] = dashboard_data.scan_project_framework(
                repo, (cfg.get("dashboard") or {}).get("domain_map"))
        except Exception as exc:
            # 扫描失败不阻塞 init，但不再静默（轮 13 吞异常治理漏网）：
            # 空树只能看到轮次叠加层，得留一句为什么。
            st["project_map"] = None
            io.append_log(repo, "project-map", "warn",
                          reason="init scan failed: {}".format(str(exc)[:200]))
        state.save_state(repo, st)
        io.ensure_git_exclude(git_dir, cfg.get("track_state", False), to_stderr=getattr(args, "json", False))
        state.ensure_branch(repo, st, cfg, to_stderr=getattr(args, "json", False))
        # Branch hygiene: feature-mode runs leave autopilot/<run_id> behind on
        # every finish (by design — work may be unmerged). Prune only the ones
        # already fully merged into the base so repeated use of this skill does
        # not pile up dead branches. Unmerged work is never touched.
        pruned = {"deleted": [], "kept": []}
        if not getattr(args, "no_prune", False):
            try:
                pruned = state.prune_merged_autopilot_branches(
                    repo, keep=[st.get("branch")] if st.get("branch") else None)
            except Exception as exc:
                # 该删的分支没删时不能再静默（轮 13 吞异常治理漏网）。
                pruned = {"deleted": [], "kept": []}
                io.append_log(repo, "init", "warn",
                              reason="leftover branch prune failed: {}".format(str(exc)[:200]))
        io.append_log(
            repo, "init", "success", run_id=run_id,
            branch_mode=cfg.get("branch_mode"),
            pruned_branches=pruned.get("deleted") or [],
        )
        message = "[OK] Initialized autopilot state."
        if pruned.get("deleted"):
            message += " Pruned merged autopilot branch(es): {}.".format(
                ", ".join(pruned["deleted"]))
        return emit_result(
            args, True, message,
            data={"run_id": run_id, "pruned_branches": pruned.get("deleted") or []},
        )
def cmd_read(args):
    repo = Path(args.repo).resolve()
    # Validate git first: a non-git path must fail as "Not a git repository",
    # not as the misleading "state.json not found" that load_state would print.
    io.git_dir_for(repo)
    # 锁内读取（轮 16 candidate-307）：load_state 可能触发迁移/回填写，
    # 与活跃 run 的写入互斥——锁外读会用旧快照覆盖新状态。
    with io.run_lock(repo):
        payload = state.load_state(repo)
    # 派生计数（wave20 candidate-451）：aborted 不进持久计数器，机读消费者
    # 需要 counters+aborted 与 round_seq 无缝对账，而不是扫 history。
    payload["aborted_rounds"] = sum(
        1 for entry in payload.get("history") or []
        if isinstance(entry, dict) and entry.get("status") == "aborted"
    )
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_dashboard(args):
    from . import dashboard as ap_dash
    repo = Path(args.repo).resolve()
    if args.stop:
        sys.exit(0 if ap_dash.stop_server(repo) else 2)
    # auto_open: config field is the default; --no-open forces it off.
    cfg = config.load_config(repo)
    auto_open = bool((cfg.get("dashboard") or {}).get("auto_open", True)) and args.auto_open
    try:
        ap_dash.serve(repo, port=args.port, auto_open=auto_open)
    except OSError as err:
        print(check_text(
            cfg,
            "[ERROR] dashboard: 端口 {} 无法绑定（可能被占用）——用 --port 0 换随机端口重试。（{}）".format(
                args.port, err),
            "[ERROR] dashboard: port {} could not bind (probably in use) — retry with --port 0 "
            "for a random port. ({})".format(args.port, err),
        ), file=sys.stderr)
        return 2


def cmd_begin_round(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        if st["current_round"] is not None:
            # Crash-window reconciliation (see _heal_unclosed_round): an
            # interrupted close leaves terminal candidates under an open round;
            # healing here keeps the user away from cancel-round, which would
            # reset already-billed work to pending. Dry-run defers it — the
            # refusal below keeps reporting the round as open.
            if getattr(args, "dry_run", False) or _heal_unclosed_round(repo, st) is None:
                io.append_log(repo, "begin-round", "error", reason="round already open")
                return emit_result(args, False, "[ERROR] A round is already open. Complete, block, or cancel it first.")

        cfg = config.load_config(repo)
        drift = _feature_branch_guard(repo, st, cfg, "begin a round")
        if drift is not None:
            io.append_log(repo, "begin-round", "error", reason="branch drift")
            return emit_result(args, False, drift)
        try:
            from . import dashboard_data as dd_scan
            # 缺失（旧 run 自愈）或文件集漂移（run 中结构大变）→ 重扫；
            # 小改动不强制，避免每轮白扫。失败保持原 map / None。
            if dd_scan.project_map_stale(st.get("project_map"), repo):
                st["project_map"] = dd_scan.scan_project_framework(
                    repo,
                    (cfg.get("dashboard") or {}).get("domain_map"),
                    exclude_patterns=cfg.get("mine_exclude"),
                )
        except Exception as exc:
            # 可选可观测路径：循环永不依赖 project map（软失败契约不变），
            # 但纯静默会藏住真实损坏——降级为审计事件。
            io.append_log(repo, "project-map", "warn", reason=str(exc)[:200])
        stop_reason = state.compute_stop_reason(st, cfg)
        if stop_reason is not None:
            io.append_log(repo, "begin-round", "error", reason=stop_reason)
            if stop_reason == "all goals met":
                # The stop-reason string itself stays untouched (priority tests
                # pin it); only the refusal message explains the way back in.
                n = ready_valuable_count(state.load_backlog(repo), cfg.get("min_candidate_value"))
                return emit_result(
                    args, False,
                    check_text(
                        cfg,
                        "[ERROR] Autopilot 已停止：目标已全部达成（all goals met，expand_after_goals=false）。"
                        "backlog 尚有 {} 条 value>=min_candidate_value 的 ready 候选；"
                        "要继续探索请运行 config-set --expand-after-goals 或修改 .autopilot/config.json。".format(n),
                        "[ERROR] Autopilot is stopped: all goals met (expand_after_goals=false). "
                        "{} ready candidates at value>=min_candidate_value remain; to keep exploring, "
                        "run config-set --expand-after-goals or edit .autopilot/config.json.".format(n),
                    ),
                )
            return emit_result(
                args, False,
                check_text(
                    cfg,
                    "[ERROR] Autopilot 已停止（stopped）：{}。请 finish 或调整 config 后再开新轮。".format(stop_reason),
                    "[ERROR] Autopilot is stopped: {}. Finish or adjust the config before opening a new round.".format(stop_reason),
                ),
            )

        # Round numbers come from a monotonic sequence, not from the round
        # counters: zero-work aborted rounds do not advance max_rounds's
        # denominator, yet their numbers are never reused.
        round_number = st.get("round_seq", 0) + 1
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would open round {}: {}.".format(round_number, getattr(args, "title", None) or "(from candidate)"),
                file=sys.stderr,
            )
            return 0
        candidate_ids = list(args.candidate_id) if args.candidate_id else []
        backlog = state.load_backlog(repo)
        # 1.17.1: inherit title/reason from the first --candidate-id when omitted
        # so agents stop hitting avoidable argparse failures.
        first_cand = state.find_candidate(backlog, candidate_ids[0]) if candidate_ids else None
        round_title = getattr(args, "title", None) or (first_cand or {}).get("title")
        round_reason = getattr(args, "reason", None) or (
            (first_cand or {}).get("reason") or ("Work {}".format(", ".join(candidate_ids)) if candidate_ids else None)
        )
        if not round_title or not round_reason:
            return emit_result(
                args, False,
                "[ERROR] begin-round requires --title and --reason (or a valid --candidate-id to inherit them from).",
            )
        # type_stats 快照自愈（candidate-450 根因守卫）：快照只随特定命令刷新，
        # 任何漏刷新路径或手改 backlog 都让它静默失真并污染饱和判定与复盘——
        # 每次开轮先对账，漂移非零即重算落盘 + warn 审计。独立先落盘：后续
        # 拒绝路径（无 --candidate-id 等）不回滚这次对账。
        stats_drift = state.type_stats_drift(st, backlog)
        if stats_drift:
            st["type_stats"] = state.compute_type_stats(backlog)
            state.save_state(repo, st)
            io.append_log(repo, "begin-round", "warn",
                          reason="type-stats-drift reconciled", drift=stats_drift)

        # picked-orphan 自愈（wave11 candidate-398）：backlog(picked) →
        # state(current_round) 两写窗口内崩溃会留下「picked 但无开轮」残留，
        # 反双拾守卫拒重拾、backlog-update 一次一 id——死账。此处已过开轮
        # 拒绝（无开轮才走到），picked 必为孤儿，复位 pending 让账本自愈；
        # 有开轮时 picked 属于该轮，不经过此路径。
        if st.get("current_round") is None:
            orphans = [c for c in backlog.get("candidates") or [] if c.get("status") == "picked"]
            if orphans:
                for orphan in orphans:
                    orphan["status"] = "pending"
                    orphan["updated_at"] = io.now_iso()
                state.save_backlog(repo, backlog)
                io.append_log(
                    repo, "begin-round", "reconciled",
                    reason="picked orphans from an interrupted round reset to pending",
                    ids=[c.get("id") for c in orphans],
                )
        floor = cfg.get("min_candidate_value")
        ready_above = []
        ready_below = []
        deps_by_id = state.candidates_by_id(backlog)  # 每 pending 一次 O(1) 依赖查（candidate-392）
        for candidate in backlog.get("candidates") or []:
            if candidate.get("status") != "pending":
                continue
            missing, is_ready = state.candidate_deps_status(backlog, candidate, by_id=deps_by_id)
            if not is_ready:
                continue
            below = floor is not None and state._resolved_value(candidate) < floor
            (ready_below if below else ready_above).append(candidate)
        mode = getattr(args, "mode", None) or "implement"
        if mode not in state.ROUND_MODES:
            return emit_result(
                args, False,
                "[ERROR] Invalid --mode '{}'. Must be one of {}.".format(mode, "|".join(state.ROUND_MODES)),
            )
        if mode == "user-walk" and candidate_ids:
            print(
                "[WARN] user-walk does not require a placeholder --candidate-id; avoid adding fake docs entries solely to open a walkthrough round.",
                file=sys.stderr,
            )
        # 1.17.1: advisory check against the latest round-prep snapshot (.autopilot/last-prep.json).
        prep_path = repo / io.AUTOPILOT_DIR / "last-prep.json"
        if prep_path.is_file() and mode == "implement" and candidate_ids:
            try:
                last_prep = io.load_json(prep_path, {}) or {}
            except SystemExit:
                last_prep = {}
            rec_ids = list(last_prep.get("recommended") or [])
            if last_prep.get("round_number") != round_number:
                print(
                    "[WARN] round-prep was not run for round {} (last prep was for round {}). "
                    "Run round-prep or round-start so portfolio/diversity quotas apply.".format(
                        round_number, last_prep.get("round_number")
                    ),
                    file=sys.stderr,
                )
                io.append_log(repo, "begin-round", "warn", reason="skipped-prep", round=round_number)
            elif rec_ids and not set(candidate_ids).intersection(rec_ids) and not getattr(args, "override_reason", None):
                print(
                    "[WARN] Selected {} ignores round-prep's recommended batch {}. "
                    "Pass --override-reason when deviating intentionally.".format(candidate_ids, rec_ids),
                    file=sys.stderr,
                )
                io.append_log(
                    repo, "begin-round", "warn", reason="recommended-override",
                    round=round_number, selected=candidate_ids, recommended=rec_ids,
                )
        if not candidate_ids and mode == "implement":
            if ready_above:
                io.append_log(repo, "begin-round", "error", reason="no candidate ids while ready backlog exists")
                return emit_result(
                    args, False,
                    "[ERROR] begin-round requires at least one --candidate-id when the backlog "
                    "has ready pending candidates (found {}). Pick with backlog-rank, or clear/"
                    "complete those candidates first. Empty rounds on a stocked backlog are refused "
                    "to prevent churn.".format(len(ready_above)),
                )
            if ready_below:
                io.append_log(
                    repo, "begin-round", "error",
                    reason="only below-floor candidates ready",
                    ready=len(ready_below),
                )
                return emit_result(
                    args, False,
                    "[ERROR] Only below-floor candidates are ready ({}). Run Deep Expansion first, "
                    "or pass --candidate-id explicitly to accept a quick win.".format(len(ready_below)),
                )
            print(
                "[WARN] begin-round without --candidate-id and no ready pending backlog items; "
                "this is an exploratory round. Prefer picking candidates via backlog-rank.",
                file=sys.stderr,
            )
        if candidate_ids:
            picked_by_id = state.candidates_by_id(backlog)
            for cid in candidate_ids:
                candidate = state.find_candidate(backlog, cid)
                if candidate is None:
                    io.append_log(repo, "begin-round", "error", reason="candidate not found")
                    pending_ids = [c.get("id") for c in backlog.get("candidates") or []
                                   if c.get("status") == "pending"]
                    hint = ", ".join(str(p) for p in pending_ids[:5]) if pending_ids else "none (run backlog-rank)"
                    return emit_result(
                        args, False,
                        "[ERROR] Candidate not found in backlog: {}. Pending: {}".format(cid, hint),
                    )
                status = candidate.get("status")
                if status in ("picked", "completed", "blocked"):
                    # 账本防护与 backlog-pick 同款（wave9 candidate-380）：已
                    # 完成/受阻候选零缺依赖、能通过 deps 检查，重复拾取会双
                    # 记账并漂移 state.type_stats。
                    io.append_log(repo, "begin-round", "error",
                                  reason="candidate already resolved", candidate_id=cid,
                                  candidate_status=status)
                    zh_status = {"picked": "已拾取", "completed": "已完成", "blocked": "受阻"}.get(status, status)
                    return emit_result(
                        args, False,
                        check_text(
                            cfg,
                            "[ERROR] Candidate {} is already '{}'（状态已是 {}）——begin-round 重复拾取会静默改写"
                            "完成/受阻账本并使 state.type_stats 漂移。如需重新开工，请先 backlog-update --status pending。".format(
                                cid, status, zh_status),
                            "[ERROR] Candidate {} is already '{}' — begin-round would silently rewrite "
                            "the completed/blocked ledger and drift state.type_stats. To reopen work, "
                            "run backlog-update --status pending first.".format(cid, status),
                        ),
                    )
                missing, ready = state.candidate_deps_status(backlog, candidate, by_id=picked_by_id)
                if not ready:
                    io.append_log(repo, "begin-round", "error", reason="candidate deps unresolved", deps=missing)
                    return emit_result(
                        args, False,
                        "[ERROR] Candidate {} depends on unfinished work and cannot be picked: {}".format(
                            cid, "; ".join(missing)
                        ),
                    )
        if floor is not None:
            low_value_ids = [
                cid for cid in candidate_ids
                if state._resolved_value(state.find_candidate(backlog, cid) or {}) < floor
            ]
            if len(low_value_ids) > 1:
                print(
                    "[WARN] {} picked candidates are below min_candidate_value ({}); "
                    "at most one quick-win per round is recommended — the rest will compete "
                    "with higher-value work for this round's budget.".format(len(low_value_ids), floor),
                    file=sys.stderr,
                )

        # 一次 porcelain 解析同时供 dirty 布尔与 start_dirty_files 使用
        # （轮 12 perf 候选：两者背靠背各 spawn 一次 status，输出必然相同）。
        uncommitted = io.uncommitted_paths(repo)
        dirty = bool(uncommitted)
        # Snapshot of what was already uncommitted when the round started (same
        # .autopilot/ filter as working_tree_dirty), EXCLUDING the leftovers the
        # run's own prior rounds deliberately left uncommitted (batch mode
        # defers commits; blocked/cancelled rounds leave work behind) — commit
        # uses what remains to refuse absorbing pre-existing user changes.
        prior_deferred = set(st.get("deferred_paths") or [])
        for entry in st.get("history") or []:
            if isinstance(entry, dict):
                prior_deferred.update(entry.get("deferred_dirty_files") or [])
        start_dirty_files = (
            [p for p in uncommitted if p not in prior_deferred] if dirty else []
        )
        allow_dirty = cfg.get("allow_uncommitted_changes", False)
        first_round = (
            st.get("completed_rounds", 0)
            + st.get("blocked_rounds", 0)
            + st.get("cancelled_rounds", 0)
            + st.get("reverted_rounds", 0)
        ) == 0
        if dirty and not allow_dirty:
            if first_round:
                io.append_log(repo, "begin-round", "error", reason="dirty working tree")
                return emit_result(
                    args, False,
                    "[ERROR] Working tree is dirty and allow_uncommitted_changes is false. "
                    "Commit or stash user changes, or set allow_uncommitted_changes: true.",
                )
            if (cfg.get("commit_every_rounds") or 1) > 1:
                # Batch mode defers commits on purpose: "commit them first"
                # would be the WRONG advice here (Batch 3 field test; wording
                # finalized 1.12.3/1.12.4 together with check's twin).
                print(
                    "[WARN] Working tree is dirty with deferred work from earlier rounds — expected in "
                    "batch mode (commit_every_rounds={}). Keep accumulating; the next flush round "
                    "commits the batch.".format(cfg.get("commit_every_rounds")),
                    file=sys.stderr,
                )
            else:
                print(
                    "[WARN] Working tree is dirty; uncommitted changes from earlier rounds will be "
                    "included if staged. Consider committing or reverting them first.",
                    file=sys.stderr,
                )
        elif dirty and allow_dirty:
            print(
                "[WARN] Working tree is dirty and allow_uncommitted_changes is true; pre-existing "
                "user changes may be committed as part of this round.",
                file=sys.stderr,
            )

        # Every validation passed — only now mutate. Marking candidates picked
        # before the dirty-tree refusal used to leak them out of the pending
        # backlog, and a later begin-round without --candidate-id no longer
        # hit the ready-backlog guard because nothing looked pending.
        if candidate_ids:
            state.update_candidates_status(repo, candidate_ids, "picked", round_number, backlog=backlog)

        # One rev-parse answers "has commits?" and yields the SHA together
        # (has_commits + rev-parse would be two identical-cost calls).
        head = io.run_git(repo, "rev-parse", "--verify", "-q", "HEAD")
        start_sha = head.stdout.strip() if head.returncode == 0 else None

        current = {
            "round": round_number,
            "title": round_title,
            "reason": round_reason,
            "mode": mode,
            "hypothesis": getattr(args, "hypothesis", None) or "",
            "falsify_by": getattr(args, "falsify_by", None) or "",
            "commit_shas": [],
            "candidate_id": candidate_ids[0] if candidate_ids else None,
            "candidate_ids": candidate_ids,
            "start_sha": start_sha,
            "worktree_baseline": io.worktree_change_lines(repo),
            "start_clean": not dirty,
            "start_dirty_files": start_dirty_files,
            "started_at": io.now_iso(),
        }
        st["round"] = round_number
        st["round_seq"] = round_number
        st["current_round"] = current
        st["last_activity_at"] = current["started_at"]
        state.save_state(repo, st)
        io.append_log(
            repo, "begin-round", "success",
            round=round_number, candidate_id=candidate_ids,
            title=round_title, start_sha=start_sha,
        )
    # Observation dashboard (1.8.0): fire-and-forget spawn AFTER the run lock
    # is released — first enable busy-waits up to 5s inside ensure (spawn
    # handshake) and must never extend the lock hold. Hard rule: the loop must
    # not depend on the panel — a failure only warns, never blocks the round.
    try:
        from . import dashboard as ap_dash
        ap_dash.ensure_dashboard(repo, cfg)
    except Exception as err:
        io.append_log(repo, "dashboard", "error", reason="ensure failed", detail=str(err))
        print("[WARN] dashboard ensure failed: {}".format(err), file=sys.stderr)
    if getattr(args, "json", False):
        return emit_result(args, True, "round opened", data={"round": current})
    print(json.dumps(current, indent=2, ensure_ascii=False))
    return 0


def _resolve_tokens(args, repo, st):
    """Thin wrapper over the single token-estimation authority
    (io.estimate_tokens_for_round). Run-level monotonic accounting: the round
    is charged the run-wide delta above the already-billed water marks read
    from state; the returned (billed_text, billed_binary) tuple must be
    persisted by _close_round. An explicit --tokens override skips estimation
    but still advances the water marks to the current totals, so the
    overridden round's real lines are never billed again by a later round.
    Both branches advance the water marks with max(existing, current): a
    round that OBSERVES a shrinking total (stash push, revert, reset --hard)
    must never lower the marks, or the returning lines are billed a second
    time.
    Negative overrides would silently refund the budget — refuse them.
    Returns (tokens, (billed_text, billed_binary))."""
    run_start_sha = st.get("run_start_sha")
    billed_text = st.get("billed_text") or 0
    billed_binary = st.get("billed_binary") or 0
    if getattr(args, "tokens", None) is not None:
        if args.tokens < 0:
            print("[ERROR] --tokens must be a non-negative integer.", file=sys.stderr)
            raise SystemExit(2)
        _, total_text, total_binary = io.estimate_tokens_for_round(
            repo, run_start_sha, billed_text, billed_binary
        )
        return args.tokens, (max(billed_text, total_text), max(billed_binary, total_binary))
    tokens, total_text, total_binary = io.estimate_tokens_for_round(
        repo, run_start_sha, billed_text, billed_binary
    )
    return tokens, (max(billed_text, total_text), max(billed_binary, total_binary))


def _refresh_type_stats(repo, st):
    st["type_stats"] = state.compute_type_stats(state.load_backlog(repo))


def _resolve_round_seeds_in_state(repo, st, current, outcome, notes=None):
    """Seed write-back for one closing round, mutated into the caller's state so
    the round close persists backlog + seed ledger without a crash window.
    Only seeds PROMOTED BY THIS ROUND's candidates are touched: a stale
    candidate from an earlier round completing must never verify/refute a seed
    that was since re-promoted elsewhere. completed -> verified, blocked ->
    refuted (+notes: failed hypotheses keep their evidence), cancelled -> open."""
    backlog = state.load_backlog(repo)
    round_ids = set(state.round_candidate_ids(current))
    seed_ids = []
    for candidate_id in round_ids:
        candidate = state.find_candidate(backlog, candidate_id)
        from_seed = (candidate or {}).get("from_seed")
        if from_seed and from_seed not in seed_ids:
            seed_ids.append(from_seed)
    for seed_id in seed_ids:
        seed = state.find_seed(st, seed_id)
        if seed is None:
            print(
                "[WARN] seed-writeback: seed {} no longer exists (truncated?); skipped.".format(seed_id),
                file=sys.stderr,
            )
            io.append_log(repo, "seed-writeback", "warn", seed=seed_id, reason="missing")
            continue
        owner = seed.get("promoted_candidate_id")
        if owner is not None and owner not in round_ids:
            print(
                "[WARN] seed-writeback: seed {} is owned by candidate {}, not this round; skipped.".format(
                    seed_id, owner
                ),
                file=sys.stderr,
            )
            io.append_log(repo, "seed-writeback", "warn", seed=seed_id, reason="not owned by this round", owner=owner)
            continue
        if outcome == "completed":
            state.resolve_seed(st, seed_id, "verified")
        elif outcome == "blocked":
            state.resolve_seed(st, seed_id, "refuted", notes=notes)
        else:
            state.resolve_seed(st, seed_id, "open")
        io.append_log(repo, "seed-writeback", "success", seed=seed_id, outcome=outcome)


def _close_round(repo, st, current, status, counter_key, tokens, history_entry,
                 candidate_status, candidate_round=None, candidate_extra=None,
                 seed_outcome=None, seed_notes=None, billed=None, uncommitted=None):
    """Shared round-closing bookkeeping: bump the round counter, append tokens,
    record bounded history, release the round, update candidates in one backlog
    pass, resolve this round's seeds into the SAME state save, refresh type
    stats, and persist state. `billed` is the run's advanced (text, binary)
    water-mark tuple from _resolve_tokens; run_start_sha is already on state
    and is persisted along with it. `uncommitted` lets a caller that already
    holds a fresh porcelain listing share it (complete-round's touched_files
    and the deferred capture below read the same snapshot)."""
    if counter_key:
        st[counter_key] = st.get(counter_key, 0) + 1
    if tokens:
        st["estimated_tokens_used"] += tokens
    if billed is not None:
        st["billed_text"], st["billed_binary"] = billed
    st["last_activity_at"] = io.now_iso()
    # Attribute the round's leftovers (uncommitted at close, minus what the
    # round inherited dirty) so the NEXT begin-round does not treat the run's
    # own deferred work as pre-existing user changes: batch mode defers commits
    # across rounds, and blocked/cancelled rounds leave their work behind.
    # Zero-work aborts leave exactly the inherited set, so they carve nothing.
    try:
        inherited = set(current.get("start_dirty_files") or [])
        if uncommitted is None:
            uncommitted = io.uncommitted_paths(repo)
        history_entry["deferred_dirty_files"] = [
            p for p in uncommitted if p not in inherited
        ]
    except SystemExit as exc:
        # git 抖动一次不该永久丢失该轮遗留清单（轮 13 吞异常治理漏网）：
        # 清空是原降级语义，但现在留审计——否则后续 flush 对账告警永不再
        # 触发且查不到原因。
        history_entry["deferred_dirty_files"] = []
        io.append_log(
            repo, "deferred-files", "warn",
            round=current.get("round"), reason=str(exc)[:200],
        )
    # Run 级 deferred 账本（wave11 candidate-402）：history 窗口（100 条）
    # 会遗忘老的 deferred 记录，修剪后并集把 run 自产遗留误标成 pre-existing
    # 用户改动、flush 硬拒提交。账本只收当前确实未提交的 deferred 路径
    # （提交/消失即出账），界自然收敛到在途集合；git 抖动轮不动账本。
    ledger = st.get("deferred_paths")
    if not isinstance(ledger, list):
        ledger = []
    if uncommitted is not None:
        live = set(uncommitted)
        ledger = [p for p in ledger if p in live]
        for deferred_path in history_entry["deferred_dirty_files"]:
            if deferred_path not in ledger:
                ledger.append(deferred_path)
        st["deferred_paths"] = ledger
    history_entry.setdefault("status", status)
    # Full candidate batch beside the legacy scalar (1.12 field test: a
    # multi-candidate round's history entry kept only the FIRST id, so the
    # round could not be replayed from history alone).
    history_entry.setdefault(
        "candidate_ids", list(current.get("candidate_ids") or []) if isinstance(current, dict) else []
    )
    # 单次 backlog 读（wave10 candidate-391）：候选状态更新与 type_stats 共用
    # 同一份内存 dict——此前 update_candidates_status 内部 load+save，紧接着
    # _refresh_type_stats 再 load 刚写回的同一文件，两 parse 一多余 .bak，
    # 还留有写后读的 type_stats 失效窗口。
    backlog = state.load_backlog(repo)
    # 供给配比告警的数据基座（1.16 机制三）：类型随轮快照——事后
    # backlog-update --type / backlog-remove 改写不了「当时完成的是什么」，
    # 告警口径才不被历史编辑操纵。查无此 id（收轮后候选被删的极端窗）直接
    # 不入快照，消费侧同款排除语义。
    if isinstance(current, dict):
        _close_by_id = {
            c.get("id"): c for c in reversed(backlog.get("candidates") or [])}
        history_entry["candidate_types"] = [
            (_close_by_id.get(cid) or {}).get("type") or "feature"
            for cid in state.round_candidate_ids(current) if cid in _close_by_id
        ]
    state.append_history(st, history_entry)
    st["current_round"] = None
    state.update_candidates_status(
        repo, state.round_candidate_ids(current), candidate_status, candidate_round,
        extra_fields=candidate_extra, backlog=backlog,
    )
    if seed_outcome is not None:
        _resolve_round_seeds_in_state(repo, st, current, seed_outcome, seed_notes)
    st["type_stats"] = state.compute_type_stats(backlog)
    state.save_state(repo, st)


def _heal_unclosed_round(repo, st):
    """Reconcile the crash window inside _close_round (backlog saved at
    update_candidates_status, state saved last): a crash between the two
    leaves the round's candidates already terminal while current_round stays
    open. begin-round used to refuse that state and push the user into
    cancel-round, which resets ALREADY-BILLED candidates to pending. When
    every attached candidate is terminal, replay the close through
    _close_round itself so the accounting stays single-sourced: counter,
    history, token water marks (idempotent by construction — max(existing,
    current) never double-bills lines the crashed close never persisted),
    seed write-backs and type_stats are all re-applied on the persisted
    (crashed) values, and candidate statuses are written back at the SAME
    terminal value they already carry, so nothing is rolled back. The
    original close's summary/commit_sha died with the crash; the rebuilt
    history entry is flagged reconciled. Returns the reconciled status
    string, or None when the round is not healable: no attached candidates,
    any candidate still non-terminal (pending/picked — the round is
    genuinely open), or mixed completed/blocked states no single
    _close_round call could have produced. Callers skip reconciliation on
    --dry-run: it mutates state, and the dry-run refusal keeps reporting the
    round as open."""
    current = st.get("current_round")
    if not isinstance(current, dict):
        return None
    round_ids = state.round_candidate_ids(current)
    if not round_ids:
        return None
    backlog = state.load_backlog(repo)
    # A candidate removed after the crash (backlog-remove) abstains: the
    # survivors still testify what the crashed close wrote.
    statuses = [
        (state.find_candidate(backlog, cid) or {}).get("status")
        for cid in round_ids
    ]
    live = [s for s in statuses if s is not None]
    if not live:
        return None
    if any(s not in ("completed", "blocked") for s in live):
        return None
    if "completed" in live and "blocked" in live:
        return None
    status = "completed" if live[0] == "completed" else "blocked"
    # Mirror _resolve_tokens' no-override branch: bill the delta above the
    # PERSISTED water marks — exactly the lines the crashed close failed to
    # persist, never more.
    billed_text = st.get("billed_text") or 0
    billed_binary = st.get("billed_binary") or 0
    tokens, total_text, total_binary = io.estimate_tokens_for_round(
        repo, st.get("run_start_sha"), billed_text, billed_binary
    )
    billed = (max(billed_text, total_text), max(billed_binary, total_binary))
    _close_round(
        repo, st, current,
        status=status,
        counter_key="completed_rounds" if status == "completed" else "blocked_rounds",
        tokens=tokens,
        history_entry={
            "round": current.get("round"),
            "status": status,
            "title": current.get("title"),
            "summary": "",
            "reason": "",
            "candidate_id": current.get("candidate_id"),
            # Marks the entry as reconstructed bookkeeping: the crashed
            # close's summary/commit_sha are unrecoverable.
            "reconciled_after_crash": True,
        },
        candidate_status=status,
        candidate_round=current.get("round"),
        seed_outcome=status,
        billed=billed,
    )
    io.append_log(
        repo, "begin-round", "reconciled",
        round=current.get("round"), round_status=status,
        reason="round candidates already terminal while the round stayed open; close replayed",
        candidate_ids=round_ids,
    )
    return status


def cmd_complete_round(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        current = st["current_round"]
        if current is None:
            io.append_log(repo, "complete-round", "error", reason="no open round")
            return emit_result(args, False,
                              "[ERROR] No open round to complete. Run begin-round first (round-prep shows the next round number).")

        cfg = config.load_config(repo)
        drift = _feature_branch_guard(repo, st, cfg, "complete the round")
        if drift is not None:
            io.append_log(repo, "complete-round", "error", reason="branch drift")
            return emit_result(args, False, drift)

        round_mode = current.get("mode") or "implement"
        outcome = getattr(args, "outcome", None) or (
            "findings" if round_mode == "user-walk" else "completed"
        )
        if outcome not in state.ROUND_OUTCOMES:
            io.append_log(repo, "complete-round", "error", reason="invalid outcome")
            return emit_result(
                args, False,
                "[ERROR] Invalid --outcome '{}'. Must be one of {}.".format(
                    outcome, "|".join(state.ROUND_OUTCOMES)
                ),
            )

        commit_sha = args.commit_sha
        round_shas = list(current.get("commit_shas") or [])
        if commit_sha == "auto" or (commit_sha is None and round_shas):
            commit_sha = round_shas[-1] if round_shas else None

        if commit_sha:
            verify = io.run_git(repo, "rev-parse", "--verify", "--quiet", commit_sha + "^{commit}")
            if verify.returncode != 0:
                io.append_log(repo, "complete-round", "error", reason="invalid commit sha")
                return emit_result(
                    args, False,
                    "[ERROR] --commit-sha does not resolve to a commit: {}. Use the exact SHA the "
                    "commit helper printed (git log -1 --format=%H to recover).".format(commit_sha),
                )
            resolved_sha = verify.stdout.strip()
            anc = io.run_git(repo, "merge-base", "--is-ancestor", resolved_sha, "HEAD")
            if anc.returncode != 0:
                io.append_log(repo, "complete-round", "error", reason="commit sha not in HEAD ancestry")
                return emit_result(
                    args, False,
                    "[ERROR] --commit-sha {} is not an ancestor of HEAD; refusing to bind an off-branch commit to round {}.".format(
                        commit_sha, current["round"]
                    ),
                )
            prior_used = next(
                (
                    h.get("round") for h in (st.get("history") or [])
                    if isinstance(h, dict)
                    and h.get("status") == "completed"
                    and h.get("commit_sha")
                    and (h.get("commit_sha") == resolved_sha or resolved_sha.startswith(h.get("commit_sha")))
                    and resolved_sha not in round_shas
                ),
                None,
            )
            if prior_used is not None:
                io.append_log(repo, "complete-round", "error", reason="duplicate commit sha", prior_round=prior_used)
                return emit_result(
                    args, False,
                    "[ERROR] --commit-sha {} is already recorded on completed round {}; refusing to double-attribute a commit.".format(
                        commit_sha, prior_used
                    ),
                )
            run_start = st.get("run_start_sha")
            if run_start and run_start != io.EMPTY_TREE:
                if resolved_sha == run_start:
                    print(
                        "[WARN] --commit-sha {} equals run_start_sha (baseline commit before this run).".format(commit_sha),
                        file=sys.stderr,
                    )
            commit_sha = args.commit_sha if (args.commit_sha and args.commit_sha != "auto") else resolved_sha

        tokens, billed = _resolve_tokens(args, repo, st)
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would record round {} as completed with {} estimated tokens.".format(
                    current["round"], tokens
                ),
                file=sys.stderr,
            )
            return 0

        # Range-check the score even without a configured threshold: an
        # out-of-band 99 would poison the learned value calibration (clamped,
        # but still pinned to the ceiling) for the whole run.
        if getattr(args, "review_score", None) is not None and (args.review_score < 1 or args.review_score > 5):
            io.append_log(repo, "complete-round", "error", reason="review score out of range")
            return emit_result(args, False, "[ERROR] --review-score must be between 1 and 5.")
        review_threshold = cfg.get("review_threshold")
        below_threshold = False
        if review_threshold is not None:
            if args.review_score is None:
                io.append_log(repo, "complete-round", "error", reason="review score required")
                return emit_result(
                    args, False,
                    check_text(
                        cfg,
                        "[ERROR] 已配置 review_threshold={} 但未提供 --review-score。请对本轮做 1-5 自评并传 --review-score。".format(review_threshold),
                        "[ERROR] review_threshold is {} but no --review-score was provided. "
                        "Self-review the round on a 1-5 scale and pass --review-score.".format(review_threshold),
                    ),
                )
            if args.review_score < review_threshold:
                if not getattr(args, "below_threshold", False):
                    io.append_log(repo, "complete-round", "error", reason="review score below threshold")
                    return emit_result(
                        args, False,
                        check_text(
                            cfg,
                            "[ERROR] 自评 {} 低于 review_threshold {}（below review_threshold）。"
                            "返工并重新验证、改用 block-round，或传 --below-threshold 以低分完成收口（不计受阻）。".format(
                                args.review_score, review_threshold),
                            "[ERROR] Self-review score {} is below review_threshold {}. "
                            "Rework the round and re-verify, run block-round, or pass "
                            "--below-threshold to record the low score without blocking the run.".format(
                                args.review_score, review_threshold
                            ),
                        ),
                    )
                # Explicit quality admit-down: the round stays completed (it
                # does NOT count blocked, so the blocked streak resets), and
                # the low score still feeds the calibration ledger.
                below_threshold = True

        # 一次 porcelain 解析供 touched_files 与 deferred_dirty_files 共用
        # （轮 12 perf 候选：两处背靠背各 spawn 一次 status）。
        uncommitted_now = io.uncommitted_paths(repo)
        net_lines = None
        if round_mode == "simplify":
            net_lines = io.net_diff_lines(repo, current.get("start_sha"))
            if net_lines is not None and net_lines > 0:
                print(
                    "[WARN] simplify-mode round {} grew the codebase by {:+d} net lines "
                    "(target <= 0). Consider trimming or switching mode.".format(current["round"], net_lines),
                    file=sys.stderr,
                )
        exp_stats = st.get("experiment_stats")
        if not isinstance(exp_stats, dict):
            exp_stats = state.default_experiment_stats()
            st["experiment_stats"] = exp_stats
        if round_mode == "spike":
            if outcome == "adopt":
                exp_stats["spikes_adopt"] = int(exp_stats.get("spikes_adopt") or 0) + 1
            elif outcome == "kill":
                exp_stats["spikes_kill"] = int(exp_stats.get("spikes_kill") or 0) + 1
                try:
                    resolved_existing = False
                    cur_cids = state.round_candidate_ids(current)
                    if cur_cids:
                        bl_for_idea = state.load_backlog(repo)
                        for cid in cur_cids:
                            cand_obj = state.find_candidate(bl_for_idea, cid) or {}
                            from_idea = cand_obj.get("from_idea")
                            if from_idea:
                                updated_idea = ideas.resolve_idea(
                                    repo, from_idea, "killed", reason=args.summary or ""
                                )
                                if updated_idea is not None:
                                    resolved_existing = True
                    if not resolved_existing:
                        ideas.add_idea(
                            repo,
                            title=args.title or current.get("title") or "Spike {}".format(current["round"]),
                            why=current.get("hypothesis") or current.get("reason") or "",
                            falsify_by=current.get("falsify_by") or "",
                            lane="explore",
                            status="killed",
                            source="spike-round-{}".format(current["round"]),
                            outcome_notes=args.summary or "",
                        )
                except (ValueError, OSError) as exc:
                    print(
                        "[WARN] Could not record killed spike in ideas.json: {}".format(exc),
                        file=sys.stderr,
                    )
            elif outcome == "pivot":
                exp_stats["spikes_pivot"] = int(exp_stats.get("spikes_pivot") or 0) + 1
        elif round_mode == "simplify":
            exp_stats["simplify_rounds"] = int(exp_stats.get("simplify_rounds") or 0) + 1
            if net_lines is not None:
                exp_stats["simplify_net_lines"] = int(exp_stats.get("simplify_net_lines") or 0) + int(net_lines)
        elif round_mode == "user-walk":
            exp_stats["user_walk_rounds"] = int(exp_stats.get("user_walk_rounds") or 0) + 1

        unverified_visual = bool(getattr(args, "unverified_visual", False))
        if unverified_visual and getattr(args, "review_score", None) is not None and args.review_score > 3:
            print(
                "[WARN] --unverified-visual set with --review-score {}; UI changes without live visual verification should normally score <= 3 and be flagged clearly in the summary.".format(
                    args.review_score
                ),
                file=sys.stderr,
            )
        candidate_extra = {}
        if getattr(args, "review_score", None) is not None:
            candidate_extra["review_score"] = args.review_score
        if round_mode == "spike" and outcome == "kill":
            # Mark falsified spikes so type/origin settlements exclude them as shipped work.
            candidate_extra["resolution"] = "killed"
        _close_round(
            repo, st, current,
            status="completed",
            counter_key="completed_rounds",
            tokens=tokens,
            history_entry={
                "round": current["round"],
                "status": "completed",
                "mode": round_mode,
                "outcome": outcome,
                "net_lines": net_lines,
                "unverified_visual": unverified_visual,
                "title": args.title or current.get("title"),
                "summary": args.summary or "",
                "commit_sha": commit_sha,
                "estimated_tokens": tokens,
                "candidate_id": current.get("candidate_id"),
                # commit --round reads this to refuse absorbing the round's
                # pre-existing user changes into a late batch flush.
                "start_dirty_files": current.get("start_dirty_files"),
                # seed-002: batch-commit rounds get no per-round sha; the
                # touched-file list (worktree minus pre-round dirty files)
                # still gives the dashboard per-round domain attribution.
                "touched_files": [
                    p for p in uncommitted_now
                    if p not in set(current.get("start_dirty_files") or [])
                ],
                "review_score": getattr(args, "review_score", None),
                "review_notes": getattr(args, "review_notes", None) or "",
                "below_threshold": below_threshold,
            },
            candidate_status="completed",
            candidate_round=current["round"],
            candidate_extra=candidate_extra or None,
            uncommitted=uncommitted_now,
            seed_outcome="completed",
            billed=billed,
        )
        if below_threshold:
            io.append_log(
                repo, "complete-round", "warn",
                round=current["round"], reason="below threshold accepted",
                review_score=args.review_score, threshold=review_threshold,
            )
        io.append_log(
            repo, "complete-round", "success",
            round=current["round"], commit_sha=commit_sha, estimated_tokens=tokens,
            mode=round_mode, outcome=outcome,
        )

        if st.get("completed_rounds", 0) % io.PHASE_REPORT_INTERVAL == 0:
            state.write_phase_report(repo, st, cfg)

        push_warning = None
        if cfg.get("push") and commit_sha:
            output, err = io.git_push(repo)
            if err:
                io.append_log(repo, "push", "error", error=err)
                push_warning = err
            else:
                io.append_log(repo, "push", "success")

        if round_mode == "user-walk":
            round_started = io.parse_time(current.get("started_at") or "")
            captured = False
            if round_started is not None:
                try:
                    bl_check = state.load_backlog(repo).get("candidates") or []
                    for c in bl_check:
                        cts = io.parse_time(c.get("created_at") or "")
                        if cts is not None and cts >= round_started:
                            captured = True
                            break
                except (SystemExit, OSError):
                    pass
            if not captured:
                print(
                    "[NEXT] Capture durable insights from this user-walk via `idea-add`, "
                    "`capability-add`, or `backlog-add --origin expansion --evidence ...` "
                    "(do not log a placeholder docs candidate).",
                    file=sys.stderr,
                )
        if push_warning:
            print("[WARN] Round completed but push failed: {}".format(push_warning), file=sys.stderr)
            return emit_result(args, True, "[OK] Round completed (push failed, see warning).",
                               data={"round": current["round"], "commit_sha": commit_sha, "mode": round_mode, "outcome": outcome})
        return emit_result(args, True, "[OK] Round completed.",
                           data={"round": current["round"], "commit_sha": commit_sha, "mode": round_mode, "outcome": outcome})


def cmd_block_round(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        current = st["current_round"]
        if current is None:
            io.append_log(repo, "block-round", "error", reason="no open round")
            return emit_result(args, False,
                            "[ERROR] No open round to block. Run begin-round first.")

        tokens, billed = _resolve_tokens(args, repo, st)
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would mark round {} as blocked: {}.".format(current["round"], args.reason),
                file=sys.stderr,
            )
            return 0
        blocked_ids = state.round_candidate_ids(current)
        _close_round(
            repo, st, current,
            status="blocked",
            counter_key="blocked_rounds",
            tokens=tokens,
            history_entry={
                "round": current["round"],
                "status": "blocked",
                "title": args.title or current.get("title"),
                "reason": args.reason or "",
                "candidate_id": current.get("candidate_id"),
            },
            candidate_status="blocked",
            candidate_round=current["round"],
            candidate_extra={"block_reason": args.reason or ""},
            seed_outcome="blocked",
            seed_notes=args.reason,
            billed=billed,
        )
        # Field test Batch 6: the event carried no title and the candidates
        # carried no block_reason — the block fact was smeared across
        # state/log/backlog and only reconstructible by cross-file joins.
        io.append_log(
            repo, "block-round", "success",
            round=current["round"], reason=args.reason,
            title=args.title or current.get("title"),
            candidate_ids=blocked_ids,
        )
        echo = ", ".join(blocked_ids) if blocked_ids else "no candidates attached"
        return emit_result(
            args, True,
            "[OK] Round {} blocked. Blocked candidates: {}".format(current["round"], echo),
            data={"round": current["round"], "candidate_ids": blocked_ids},
        )


def cmd_cancel_round(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        current = st["current_round"]
        if current is None:
            io.append_log(repo, "cancel-round", "error", reason="no open round")
            return emit_result(args, False,
                            "[ERROR] No open round to cancel. Run begin-round first.")

        # Zero-work probe retries (wrong flags, malformed refs, forgotten
        # --reason...) used to be billed as full cancelled rounds: a cancelled
        # round advanced max_rounds AND took the 500-token base each time.
        # A round with no working-tree delta against its begin-round snapshot,
        # no commit, and a short life is an aborted probe, not work.
        started = io.parse_time(current.get("started_at"))
        head = io.run_git(repo, "rev-parse", "--verify", "-q", "HEAD")
        head_sha = head.stdout.strip() if head.returncode == 0 else None
        elapsed = None
        if started is not None:
            elapsed = (io.parse_time(io.now_iso()) - started).total_seconds()
        zero_work = (
            io.worktree_change_lines(repo) == current.get("worktree_baseline")
            and head_sha == current.get("start_sha")
            and elapsed is not None and elapsed < 600
        )

        if zero_work:
            tokens, billed = 0, None
        else:
            tokens, billed = _resolve_tokens(args, repo, st)
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would cancel round {}{}: {}.".format(
                    current["round"],
                    " as aborted (zero work)" if zero_work else "",
                    args.reason or "",
                ),
                file=sys.stderr,
            )
            return 0
        if zero_work:
            _close_round(
                repo, st, current,
                status="aborted",
                counter_key=None,
                tokens=0,
                history_entry={
                    "round": current["round"],
                    "status": "aborted",
                    "title": args.title or current.get("title"),
                    "reason": args.reason or "",
                    "candidate_id": current.get("candidate_id"),
                },
                candidate_status="pending",
                seed_outcome="cancelled",
            )
            io.append_log(
                repo, "cancel-round", "success", round=current["round"],
                reason=args.reason, zero_work=True,
            )
            return emit_result(
                args, True,
                "[OK] Round aborted (zero work): no changes, no commit, under 10 minutes "
                "— no round budget or token base consumed.",
            )
        _close_round(
            repo, st, current,
            status="cancelled",
            counter_key="cancelled_rounds",
            tokens=tokens,
            history_entry={
                "round": current["round"],
                "status": "cancelled",
                "title": args.title or current.get("title"),
                "reason": args.reason or "",
                "candidate_id": current.get("candidate_id"),
            },
            candidate_status="pending",
            seed_outcome="cancelled",
            billed=billed,
        )
        io.append_log(repo, "cancel-round", "success", round=current["round"], reason=args.reason)
        return emit_result(args, True, "[OK] Round cancelled.")


def _recent_commit_topics(repo, limit=5):
    """Last N commit subjects (sha stripped), oldest last. Empty on unborn repos."""
    if not io.has_commits(repo):
        return []
    result = io.run_git(repo, "log", "--oneline", "-{}".format(limit))
    if result.returncode != 0:
        return []
    topics = []
    for line in result.stdout.splitlines():
        subject = line.strip()
        if " " in subject:
            subject = subject.split(" ", 1)[1]
        else:
            # No separator: a bare sha (empty commit subject) — not a topic.
            continue
        if subject:
            topics.append(subject)
    topics.reverse()
    return topics


def _last_completed_round_shas(st):
    """Commit SHA recorded by the most recent completed round that has one
    (deferred-commit rounds carry None and are skipped)."""
    for entry in reversed(st.get("history") or []):
        if entry.get("status") == "completed" and entry.get("commit_sha"):
            return [entry["commit_sha"]]
    return []


def _last_completed_candidate_ids(st):
    """Candidate ids recorded by the most recent completed round (bounded to the
    first recorded id for legacy single-candidate history entries)."""
    for entry in reversed(st.get("history") or []):
        if entry.get("status") == "completed":
            candidate_id = entry.get("candidate_id")
            return [candidate_id] if candidate_id else []
    return []


def _default_seed_type(saturated):
    """First candidate type that is not yet saturated (seed defaults avoid piling
    onto a saturated type), skipping bugfix: a passive repair is not a
    "because we shipped A, B is next" prediction shape. Falls back to feature."""
    for candidate_type in state.VALID_CANDIDATE_TYPES:
        if candidate_type != "bugfix" and candidate_type not in saturated:
            return candidate_type
    return "feature"


def cmd_goal_met(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        cfg = config.load_config(repo)
        goal = args.goal
        if not goal:
            io.append_log(repo, "goal-met", "error", reason="goal required")
            return emit_result(args, False, "[ERROR] --goal is required.")

        next_steps = list(args.next_step or [])
        unlocked = list(args.unlocked_capability or [])
        # Canonicalize the goal text: a zero-width character or trailing space
        # used to record a "met" goal that all_goals_met could never match,
        # so a goals-only run could never stop.
        normalized = state.normalize_goal_text(goal)
        cfg_goal_list = cfg.get("goals") or st.get("goals") or []
        for configured in cfg_goal_list:
            if state.normalize_goal_text(configured) == normalized:
                goal = configured  # record the configured spelling
                break
        else:
            if cfg_goal_list:
                print(
                    "[WARN] --goal {!r} does not match any configured goal "
                    "(compared normalized); recording as-is. Configured: {}".format(
                        goal, "; ".join(cfg_goal_list)
                    ),
                    file=sys.stderr,
                )
                io.append_log(repo, "goal-met", "warn", reason="goal not in configured goals", goal=goal)
        seed_type = getattr(args, "seed_type", None)
        if seed_type is not None and seed_type not in state.VALID_CANDIDATE_TYPES:
            io.append_log(repo, "goal-met", "error", reason="unknown seed type")
            return emit_result(
                args, False,
                "[ERROR] --seed-type must be one of {}.".format("|".join(state.VALID_CANDIDATE_TYPES)),
            )
        for name, value in (("--seed-value", args.seed_value), ("--seed-effort", args.seed_effort)):
            if value is not None and (value < 1 or value > 5):
                io.append_log(repo, "goal-met", "error", reason="{} out of range".format(name))
                return emit_result(args, False, "[ERROR] {} must be between 1 and 5.".format(name))

        goal_round = getattr(args, "round", None)
        if goal_round is not None:
            # Verification anchor: --round must point at a round that actually
            # completed. Without it the claim stays unverified and cannot stop
            # the run (state.unverified_goals).
            # 跨窗锚（wave11 candidate-404）：history 窗口只有 100 条，长 run
            # 里真交付轮会被裁掉——届时窗口成员测试会拒掉真实的完成轮（消息
            # 还谎称它没完成），把 goals 停止条件永久砖死。改用单调上界：
            # 接受任何 ≤ 最高已完成轮的锚（修剪后锚精度本来就已被窗口抹掉，
            # 两个错里取不砖机的那个）；超出上界仍拒绝。
            completed_rounds = {
                entry.get("round")
                for entry in st.get("history") or []
                if isinstance(entry, dict) and entry.get("status") == "completed"
            }
            highest_completed = max(
                (r for r in completed_rounds if isinstance(r, int)), default=None
            )
            anchor_known = goal_round in completed_rounds
            anchor_plausible = (
                highest_completed is not None and goal_round <= highest_completed
            )
            if not (anchor_known or anchor_plausible):
                io.append_log(repo, "goal-met", "error", reason="round not completed")
                return emit_result(
                    args, False,
                    "[ERROR] --round {} does not match a completed round in history "
                    "(highest completed: {}); a goal can only be verified against a round "
                    "that actually completed.".format(goal_round, highest_completed),
                )

        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would mark goal as met: {} ({} direction seeds).".format(goal, len(next_steps)), file=sys.stderr)
            return 0

        saturated = []
        recent_topics = []
        round_candidate_ids = []
        if not args.no_auto_context:
            saturated = state.saturated_types(st, state.effective_saturation_threshold(cfg))
            recent_topics = _recent_commit_topics(repo)
            round_candidate_ids = _last_completed_candidate_ids(st)

        seeds = []
        if next_steps:
            default_type = seed_type or _default_seed_type(saturated)
            # Replaying the same goal-met must not duplicate the same hypothesis:
            # every open/promoted seed with an identical (goal, title) is kept.
            existing_hypotheses = {
                (s.get("source_goal"), s.get("title"))
                for s in st.get("goal_seeds") or []
                if isinstance(s, dict) and s.get("status") in ("open", "promoted")
            }
            for title in next_steps:
                if (goal, title) in existing_hypotheses:
                    continue
                seed = state.append_seed(st, {
                    "source_goal": goal,
                    "title": title,
                    "hypothesis": "if completed, then: {}".format(title),
                    "from_capability": unlocked[0] if unlocked else "",
                    "type": default_type,
                    "value": args.seed_value if args.seed_value is not None else 4,
                    "effort": args.seed_effort if args.seed_effort is not None else 2,
                    # 2 not 1: a prediction is inherently less certain than
                    # observed work — an unearned low risk inflates its rank.
                    "risk": 2,
                    "status": "open",
                })
                seeds.append(seed)

        if not any(state.normalize_goal_text(existing) == state.normalize_goal_text(goal)
                   for existing in st["completed_goals"]):
            st["completed_goals"].append(goal)
        st["last_activity_at"] = io.now_iso()
        # 事件本体恒落（wave18 candidate-441）：--no-auto-context 的语义是跳
        # 过自动上下文（commit_shas/topics/saturated 置空），不是跳过验证事
        # 件——此前与 --round 组合时静默不落账，锚定验证被吞、目标沿用旧
        # unverified 事件永久阻止 all-goals-met 且无任何提示。
        goal_event = state.append_goal_event(st, {
            "goal": goal,
            "met_at": io.now_iso(),
            "round": goal_round if goal_round is not None else (st.get("round") or 0),
            "evidence": getattr(args, "evidence", None) or "",
            # No completed-round anchor -> the claim stays unverified and
            # compute_stop_reason withholds "all goals met" until a
            # goal-met --round <completed round> lands.
            "unverified": goal_round is None,
            "commit_shas": _last_completed_round_shas(st) if not args.no_auto_context else [],
            "candidate_ids": [] if args.no_auto_context else round_candidate_ids,
            "unlocked_capabilities": unlocked,
            "recent_commit_topics": [] if args.no_auto_context else recent_topics,
            "saturated_types": [] if args.no_auto_context else saturated,
            "seed_ids": [seed["id"] for seed in seeds],
        })
        for seed in seeds:
            seed["source_event_id"] = goal_event["id"]
        state.save_state(repo, st)
        io.append_log(repo, "goal-met", "success", goal=goal, seeds=[seed["id"] for seed in seeds])
        if state.all_goals_met(cfg, st) and cfg.get("expand_after_goals"):
            message = "[OK] Goal marked met. All goals are met; entering the expansion phase (expand_after_goals). Wave 0: verify and value-gate the direction seeds first."
        else:
            message = "[OK] Goal marked met."
        if not next_steps:
            print(
                "[WARN] goal-met recorded without --next-step; Wave 0 direction seeds remain empty. "
                "Add a causal follow-up hypothesis when expanding further.",
                file=sys.stderr,
            )
        if seeds:
            # Text-mode consumers need the ids: SKILL.md's Wave 0 next step is
            # `backlog-add --from-seed <id>` / `seed-reject --id <id>`.
            message += " Created direction seeds: {}.".format(", ".join(seed["id"] for seed in seeds))
        if goal_round is None:
            # An exit-0 with no anchor word used to read as verified evidence:
            # say plainly that the claim will withhold the all-goals-met stop.
            message += " unverified（未关联已完成轮次，将阻止 all-goals-met 停止）"
        if args.no_auto_context:
            # wave18 F3：置空是显式语义而非遗漏——exit-0 里不说，消费者无从
            # 知道事件里的空表是跳过采集的结果，会误读为「该轮确实无产物」。
            message += (
                " context blanked（--no-auto-context：commit_shas/candidate_ids/"
                "recent_commit_topics/saturated_types 未采集，事件本体照常落账）"
            )
        data = None
        if getattr(args, "json", False):
            data = {"goal_event": goal_event, "seeds": seeds}
        return emit_result(args, True, message, data=data)


def cmd_seed_reject(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        seed = state.find_seed(st, args.id)
        if seed is None:
            io.append_log(repo, "seed-reject", "error", reason="seed not found")
            open_ids = [s.get("id") for s in state.open_seeds(st) if s.get("id")]
            hint = ", ".join(open_ids[:5]) if open_ids else "none (see read / check --brief expansion)"
            return emit_result(
                args, False,
                "[ERROR] Direction seed not found in state: {}. Open seeds: {}".format(args.id, hint),
            )
        if seed.get("status") != "open":
            io.append_log(repo, "seed-reject", "error", reason="seed not open")
            return emit_result(
                args, False,
                "[ERROR] Seed {} is '{}' (only 'open' seeds can be rejected). "
                "Promoted seeds resolve through complete-round/block-round.".format(
                    args.id, seed.get("status")
                ),
            )
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would reject seed {}: {}.".format(args.id, args.reason), file=sys.stderr)
            return 0
        state.resolve_seed(st, args.id, "rejected", notes=args.reason)
        st["last_activity_at"] = io.now_iso()
        state.save_state(repo, st)
        io.append_log(repo, "seed-reject", "success", seed=args.id, reason=args.reason)
        return emit_result(args, True, "[OK] Seed rejected: {}".format(args.id), data={"seed": args.id})


def cmd_finish(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        cfg = config.load_config(repo)

        # P0 anti-early-stop gate: an honest finish needs a reached stop
        # condition or an explicit --force. Budgets remaining plus actionable
        # (or expansion-needing) backlog is exactly the premature stop this
        # skill exists to prevent — refuse before any state mutation, so a
        # refused finish leaves the run (and any open round) untouched.
        backlog = state.load_backlog(repo)
        watch = backlog_watch(backlog, cfg)
        ready_floor = ready_valuable_count(backlog, cfg.get("min_candidate_value"))
        ready_any = any_ready_candidates(backlog)
        _, selected_count = rank_for_selection(backlog, st, cfg)
        # P0 anti-early-stop gate: an honest finish needs a reached stop
        # condition or an explicit --force. Refuse while ANY of the following
        # remains true — including below-floor ready work (the old gate only
        # counted value>=floor and let a run finish with a full selected batch
        # of quick-wins still on the table):
        #   - thin/empty backlog that still needs expansion or mining
        #   - any ready candidate (above or below floor)
        #   - a non-empty recommended batch
        #   - mining has not been exhausted (never-mined is NOT exhausted)
        mining_ok = mining_exhausted(st)
        gate_blocks = (
            state.compute_stop_reason(st, cfg) is None
            and (
                watch["needs_expansion"]
                or ready_floor > 0
                or ready_any > 0
                or selected_count > 0
                or not mining_ok
            )
        )
        if getattr(args, "dry_run", False):
            # Dry-run honesty（轮 15 候选 296）：预检必须回答真实调用会发生
            # 什么——gate 会拒的 dry-run 也报拒，而不是谎报「会成功」。
            if gate_blocks and not getattr(args, "force", False):
                print(check_text(
                    cfg,
                    "[DRY-RUN] Would REFUSE to finish（预检：真实调用将被拒绝）：未达任何停止条件"
                    "且仍有工作（ready_any={}，ready_floor={}，selected={}，mining_exhausted={}）。".format(
                        ready_any, ready_floor, selected_count, mining_ok
                    ),
                    "[DRY-RUN] Would REFUSE to finish: no stop condition reached; work remains "
                    "(ready_any={}, ready_floor={}, selected={}, mining_exhausted={}).".format(
                        ready_any, ready_floor, selected_count, mining_ok
                    ),
                ), file=sys.stderr)
                return 2
            print(
                "[DRY-RUN] Would finish the run (reason={}, stay={}, open_round={}).".format(
                    args.reason, bool(getattr(args, "stay", False)), st.get("current_round") is not None
                ),
                file=sys.stderr,
            )
            return 0
        if gate_blocks:
            if not getattr(args, "force", False):
                io.append_log(
                    repo, "finish", "error",
                    reason="gate: work remains",
                    ready_any=ready_any,
                    ready_floor=ready_floor,
                    selected=selected_count,
                    mining_exhausted=mining_ok,
                )
                return emit_result(
                    args, False,
                    check_text(
                        cfg,
                        "[ERROR] Refusing to finish（拒绝收尾）：未达任何停止条件且仍有工作"
                        "（ready_any={}，ready_floor={}，selected={}，mining_exhausted={}）。"
                        "先跑 `mine --apply` / Deep Expansion 补供给，或用 --force 覆盖。".format(
                            ready_any, ready_floor, selected_count, mining_ok
                        ),
                        "[ERROR] Refusing to finish: no stop condition reached; work remains "
                        "(ready_any={}, ready_floor={}, selected={}, mining_exhausted={}). "
                        "Run `mine --apply` / Deep Expansion, or pass --force to override.".format(
                            ready_any, ready_floor, selected_count, mining_ok
                        ),
                    ),
                )
            io.append_log(repo, "finish-forced", "success", reason=args.reason, ready=ready_floor, ready_any=ready_any)

        # Uncommitted work must be surfaced, never silently folded into "the
        # run is finished": warn with the file list (same .autopilot/ ignore as
        # the rest of the dirty-tree logic) but do not refuse — --force and an
        # honest stop both stay valid.
        if io.working_tree_dirty(repo):
            dirty_paths = io.uncommitted_paths(repo)
            shown = dirty_paths[:10]
            more = "" if len(dirty_paths) <= 10 else " (+{} more)".format(len(dirty_paths) - 10)
            print(
                "[WARN] Finishing with uncommitted changes (not refused): {}{}".format(
                    ", ".join(shown), more
                ),
                file=sys.stderr,
            )

        open_round = st.get("current_round")
        if open_round is not None:
            print(
                "[WARN] finish called with round {} still open; auto-cancelling it.".format(open_round.get("round")),
                file=sys.stderr,
            )
            _close_round(
                repo, st, open_round,
                status="cancelled",
                counter_key="cancelled_rounds",
                tokens=0,
                history_entry={
                    "round": open_round["round"],
                    "status": "cancelled",
                    "title": open_round.get("title"),
                    "reason": "auto-cancelled at finish",
                    "candidate_id": open_round.get("candidate_id"),
                },
                candidate_status="pending",
                seed_outcome="cancelled",
            )
            io.append_log(repo, "cancel-round", "success", round=open_round.get("round"), reason="auto-cancelled at finish")

        st["finished_at"] = io.now_iso()
        st["stop_reason"] = args.reason or st.get("stop_reason") or "finished"
        state.save_state(repo, st)

        returned_to = None
        deleted_branch = None
        if not args.stay and cfg.get("branch_mode") == "feature":
            origin = st.get("origin_branch")
            if origin and origin != "HEAD" and io.branch_exists(repo, origin):
                try:
                    state._assert_safe_ref_name(origin, what="origin branch")
                except SystemExit:
                    origin = None
                if origin:
                    current = io.current_branch(repo)
                    if current != origin:
                        result = io.run_git(repo, "checkout", origin)
                        if result.returncode == 0:
                            returned_to = origin
                            if getattr(args, "json", False):
                                print("[OK] Returned to branch: {}".format(origin), file=sys.stderr)
                            else:
                                print("[OK] Returned to branch: {}".format(origin))
                        else:
                            print(
                                "[WARN] Could not return to branch {}: {}".format(
                                    origin, result.stderr.strip()
                                ),
                                file=sys.stderr,
                            )
            # Branch hygiene: if the run's feature branch is fully merged into
            # where we returned (or into origin when already on it), delete it
            # so repeated runs do not accumulate dead autopilot/* branches.
            # Unmerged work is kept — finish still reports where it lives.
            run_branch = st.get("branch")
            if run_branch and run_branch.startswith("autopilot/"):
                merge_target = returned_to or st.get("origin_branch") or io.current_branch(repo)
                if (
                    merge_target
                    and merge_target != "HEAD"
                    and io.branch_exists(repo, run_branch)
                    and io.current_branch(repo) != run_branch
                    and state.branch_fully_merged(repo, run_branch, merge_target)
                ):
                    del_result = io.run_git(repo, "branch", "-d", run_branch)
                    if del_result.returncode == 0:
                        deleted_branch = run_branch
                        io.append_log(
                            repo, "finish", "branch-pruned",
                            branch=run_branch, merged_into=merge_target,
                        )
        io.append_log(repo, "finish", "success", reason=args.reason, returned_to=returned_to)
        retrospective_path = None
        try:
            markdown = state.build_retrospective(repo, st, cfg, cfg.get("report_lang", "zh"))
            path = io.autopilot_file_for(repo, io.RETROSPECTIVE_FILENAME)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(markdown, encoding="utf-8")
            retrospective_path = str(path)
        except OSError as exc:
            print(
                "[WARN] Could not write retrospective to {}: {}".format(
                    io.RETROSPECTIVE_FILENAME, exc
                ),
                file=sys.stderr,
            )
        if getattr(args, "archive_reports", False):
            # --archive-reports: copy the run's user-facing reports into the
            # repo (docs/autopilot/) so collaborators see them after merge —
            # .autopilot/ itself stays excluded from version control.
            import shutil
            archive_dir = repo / "docs" / "autopilot"
            try:
                archive_dir.mkdir(parents=True, exist_ok=True)
                if retrospective_path:
                    shutil.copy2(retrospective_path, archive_dir / io.RETROSPECTIVE_FILENAME)
                # 只归档本 run 的报告（wave17 candidate-434）：跨 run 残留的
                # 旧报告曾会被当作本 run 的记录永久化进 docs/autopilot。
                run_start_ts = io.parse_time(st.get("started_at") or "")
                for report in sorted((repo / io.AUTOPILOT_DIR).glob("phase-report-round-*.md")):
                    if run_start_ts is not None:
                        try:
                            if report.stat().st_mtime < run_start_ts.timestamp():
                                continue
                        except OSError:
                            pass
                    shutil.copy2(report, archive_dir / report.name)
                if getattr(args, "json", False):
                    # JSON 模式信息行走 stderr（config.md 契约）：这是文档
                    # 钦点的 finish --archive-reports --json 收官调用，
                    # stdout 里混进 [OK] 行会炸掉循环 agent 的 json.loads。
                    print("[OK] Reports archived to docs/autopilot/.", file=sys.stderr)
                else:
                    print("[OK] Reports archived to docs/autopilot/.")
            except OSError as exc:
                print("[WARN] Report archiving failed: {}".format(exc), file=sys.stderr)
        if cfg.get("auto_archive_completed"):
            from . import commands_leap as _cl
            _cl.archive_completed_locked(repo, st, dry_run=False)
        message = "[OK] Autopilot run finished."
        if deleted_branch:
            zh_msg = (cfg.get("report_lang") or "zh") == "zh"
            if zh_msg:
                message += " 分支 `{}` 已合并，已自动删除。".format(deleted_branch)
            else:
                message += " Branch `{}` was merged and has been deleted.".format(deleted_branch)
        elif cfg.get("branch_mode") == "feature" and st.get("branch"):
            # The run's commits live on the autopilot branch and finish does
            # not merge (by design): say where the work landed, in the report
            # language, or the user discovers it only at merge time.
            zh_msg = (cfg.get("report_lang") or "zh") == "zh"
            origin = st.get("origin_branch")
            if origin and origin != "HEAD":
                origin_label = "`{}`".format(origin)
            else:
                origin_label = "原" if zh_msg else "the original"
            if zh_msg:
                message += " 提交保留在分支 `{}`，未合并到 {} 分支（finish 时点快照；其后的合并以 git log 为准）。合并后可运行 branch-gc 回收。".format(
                    st["branch"], origin_label
                )
            else:
                message += " Commits remain on branch `{}`; not merged into {} as of finish (later merges: check git log). Run branch-gc after merging.".format(
                    st["branch"], origin_label
                )
        data = {
            "returned_to": returned_to,
            "retrospective": retrospective_path,
            "deleted_branch": deleted_branch,
        }
        return emit_result(args, True, message, data=data)


def _seed_num(seed, name, default=None):
    """Coerce a seed's numeric field (value/effort/risk) to int; hand-edited
    state files may hold strings or junk — fall back instead of raising."""
    raw = (seed or {}).get(name)
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return default


def cmd_backlog_add(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        backlog = state.load_backlog(repo)
        seed = None
        if getattr(args, "from_seed", None):
            st = state.load_state(repo)
            seed = state.find_seed(st, args.from_seed)
            if seed is None:
                io.append_log(repo, "backlog-add", "error", reason="seed not found")
                open_ids = [s.get("id") for s in state.open_seeds(st) if s.get("id")]
                hint = ", ".join(open_ids[:5]) if open_ids else "none (see read / check --brief expansion)"
                return emit_result(
                    args, False,
                    "[ERROR] Direction seed not found in state: {}. Open seeds: {}".format(
                        args.from_seed, hint
                    ),
                )
            if seed.get("status") != "open":
                io.append_log(
                    repo, "backlog-add", "error", reason="seed not open",
                )
                return emit_result(
                    args, False,
                    "[ERROR] Seed {} is '{}' (only 'open' seeds can be promoted). "
                    "Check state.json goal_seeds for candidates that are still open.".format(
                        args.from_seed, seed.get("status")
                    ),
                )
        title = args.title or (seed or {}).get("title")
        if not title:
            return emit_result(args, False, "[ERROR] --title is required (unless --from-seed supplies it).")
        if getattr(args, "evidence", None) is None and seed is None:
            # Deep Expansion protocol requires one concrete evidence note per
            # candidate (field test Batch 3: five lens candidates all landed
            # evidence-less because nothing reminded the operator). A seed
            # promotion is exempt — the seed carries the hypothesis.
            print(
                "[WARN] No --evidence given: the protocol requires one concrete evidence note "
                "per candidate (file:line or probe output). Accepted anyway; the candidate will "
                "show as evidence-less in report/replay.",
                file=sys.stderr,
            )
        origin = getattr(args, "origin", None)
        if origin is not None and origin not in ("observed", "predicted", "expansion"):
            return emit_result(args, False, "[ERROR] --origin must be one of observed|predicted|expansion.")
        if seed is not None and origin is None:
            origin = "predicted"
        if origin is None:
            origin = "observed"
        confidence = getattr(args, "confidence", None)
        if origin == "observed":
            # Observed work is trusted by definition; an explicit confidence is ignored.
            confidence = 1.0
        else:
            if confidence is None:
                if origin == "expansion" and getattr(args, "evidence", None):
                    # Expansion work already survived the main agent's value gate,
                    # and a stated evidence trail justifies a milder discount than
                    # unproven predictions get.
                    confidence = 0.9
                else:
                    confidence = 0.75
            # Chained comparison: NaN fails it too (NaN < 0.5 is False, so a
            # naive `confidence < 0.5 or confidence > 1.0` would let NaN through).
            if not (0.5 <= confidence <= 1.0):
                io.append_log(repo, "backlog-add", "error", reason="confidence out of range")
                return emit_result(
                    args, False,
                    "[ERROR] --confidence for predicted/expansion work must be between 0.5 and 1.0 "
                    "(it discounts the score; observed work is always 1.0).",
                )
        candidate_id = state.mint_candidate_id(backlog)
        value = args.value
        if value is None and seed is not None:
            value = _seed_num(seed, "value")
        if value is None:
            value = config.LEGACY_IMPACT_SCORE.get(args.impact, 3)
        effort = args.effort
        if effort is None and seed is not None:
            effort = _seed_num(seed, "effort")
        if effort is None:
            effort = config.LEGACY_EFFORT_SCORE.get(args.effort_level, 3)
        if value < 1 or value > 5:
            io.append_log(repo, "backlog-add", "error", reason="value out of range")
            return emit_result(args, False, "[ERROR] --value must be between 1 and 5.")
        if effort < 1 or effort > 5:
            io.append_log(repo, "backlog-add", "error", reason="effort out of range")
            return emit_result(args, False, "[ERROR] --effort must be between 1 and 5.")
        if args.risk is not None and (args.risk < 1 or args.risk > 5):
            io.append_log(repo, "backlog-add", "error", reason="risk out of range")
            return emit_result(args, False, "[ERROR] --risk must be between 1 and 5.")
        if args.type and args.type not in state.VALID_CANDIDATE_TYPES:
            io.append_log(repo, "backlog-add", "error", reason="unknown type")
            return emit_result(
                args, False,
                "[ERROR] --type must be one of {}.".format("|".join(state.VALID_CANDIDATE_TYPES)),
            )
        if args.depends_on:
            for dep_id in args.depends_on:
                # Forward references are legal (add the dependency target in a
                # later backlog-add), so an unknown id only warns — loudly.
                if state.find_candidate(backlog, dep_id) is None:
                    print(
                        "[WARN] --depends-on references unknown candidate: {} (forward "
                        "reference?). It will block this candidate until the id exists "
                        "and completes — see backlog-list.".format(dep_id),
                        file=sys.stderr,
                    )
                    io.append_log(repo, "backlog-add", "warn", reason="unknown depends_on", dep=dep_id)
        candidate = {
            "id": candidate_id,
            "title": title,
            "reason": args.reason or "",
            "type": args.type or "feature",
            "risk": args.risk if args.risk is not None else 1,
            "depends_on": list(args.depends_on) if args.depends_on else [],
            "impact": args.impact or ("high" if value >= 4 else "medium" if value == 3 else "low"),
            "value": value,
            "effort": effort,
            "status": "pending",
            "round": None,
            "created_at": io.now_iso(),
            "updated_at": io.now_iso(),
        }
        if seed is not None:
            candidate["type"] = args.type or seed.get("type") or "feature"
            seed_risk = _seed_num(seed, "risk", default=1)
            candidate["risk"] = args.risk if args.risk is not None else (seed_risk or 1)
            candidate["from_seed"] = seed["id"]
            candidate["hypothesis"] = seed.get("hypothesis") or ""
        candidate["origin"] = origin
        if origin != "observed" or seed is not None:
            candidate["confidence"] = confidence
            based_on = getattr(args, "based_on", None)
            if based_on is None and seed is not None:
                based_on = seed.get("source_goal") or ""
            candidate["based_on"] = based_on or ""
            candidate["evidence"] = getattr(args, "evidence", None) or ""
        elif getattr(args, "evidence", None):
            candidate["evidence"] = args.evidence
        if getattr(args, "lane", None):
            candidate["lane"] = args.lane
        if getattr(args, "from_idea", None):
            candidate["from_idea"] = args.from_idea
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would add candidate {} ({}): {}.".format(
                    candidate_id, candidate["type"], title
                ),
                file=sys.stderr,
            )
            return 0
        prior_promotion = None
        if seed is not None:
            prior_promotion = next(
                (c for c in backlog.get("candidates") or [] if c.get("from_seed") == seed["id"]),
                None,
            )
        reused = prior_promotion is not None
        if reused:
            # 跨文件写序窗口自愈（wave11 candidate-401）：候选已落 backlog 而
            # 种子标记未及写 state 的崩溃残留——重跑晋升复用既有行，不铸重复
            # 候选；下方照常补完种子标记（幂等）。
            candidate_id = prior_promotion["id"]
            changed = [key for key in ("title", "value", "effort", "type")
                       if key in candidate and prior_promotion.get(key) != candidate[key]]
            if changed:
                # 幂等复用保留持久化行（wave18 candidate-443）：调用方的新字段
                # 被丢弃必须出声，否则操作者以为修正已生效。
                print(
                    "[WARN] Crash-recovery reuse: kept the persisted candidate's fields; "
                    "this call's {} were ignored (id {}).".format(
                        ", ".join(changed), candidate_id),
                    file=sys.stderr,
                )
        else:
            backlog["candidates"].append(candidate)
        state.save_backlog(repo, backlog)
        if origin in ("predicted", "expansion") and not reused:
            # 复用路径不回填（wave18 candidate-445）：added 数本波新产候选，
            # 崩溃重试的幂等复用不算新产量，否则枯竭判定被幻影产量推迟。
            # 波次产量回填（candidate-386）：added 数本波经价值门产出的候选，
            # mining_exhausted 的波次项据此与 SKILL 契约（连续两波零新增才许
            # 枯竭）对齐——expansion-record 在波首记录，waves[-1] 即本波。
            st = state.load_state(repo)
            waves = st.get("expansion_waves") or []
            if waves and isinstance(waves[-1], dict):
                waves[-1]["added"] = int(waves[-1].get("added") or 0) + 1
                state.save_state(repo, st)
        if seed is not None:
            st = state.load_state(repo)
            state.resolve_seed(st, seed["id"], "promoted", candidate_id=candidate_id)
            state.save_state(repo, st)
        # Expansion/backlog work counts as activity so max_minutes does not burn
        # out while the agent is scouting instead of sitting in begin-round.
        # state.json is verified to exist above; a corrupt state must fail
        # cleanly here (fail-closed), never be swallowed into a fake success.
        st = state.load_state(repo)
        st["last_activity_at"] = io.now_iso()
        state.save_state(repo, st)
        io.append_log(repo, "backlog-add", "success", candidate_id=candidate_id, title=title)
        if getattr(args, "json", False):
            return emit_result(args, True, "backlog candidate added", data={"id": candidate_id})
        print(candidate_id)
        return 0


def cmd_backlog_update(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        backlog = state.load_backlog(repo)
        candidate = state.find_candidate(backlog, args.id)
        if candidate is None:
            io.append_log(repo, "backlog-update", "error", reason="candidate not found")
            return emit_result(args, False, "[ERROR] Candidate not found in backlog: {}".format(args.id))
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would update candidate {}.".format(args.id), file=sys.stderr)
            return 0
        changed = []
        if args.title is not None:
            candidate["title"] = args.title
            changed.append("title")
        if args.reason is not None:
            candidate["reason"] = args.reason
            changed.append("reason")
        if args.value is not None:
            if args.value < 1 or args.value > 5:
                io.append_log(repo, "backlog-update", "error", reason="value out of range")
                return emit_result(args, False, "[ERROR] --value must be between 1 and 5.")
            candidate["value"] = args.value
            candidate["impact"] = "high" if args.value >= 4 else "medium" if args.value == 3 else "low"
            changed.append("value")
        if args.effort is not None:
            if args.effort < 1 or args.effort > 5:
                io.append_log(repo, "backlog-update", "error", reason="effort out of range")
                return emit_result(args, False, "[ERROR] --effort must be between 1 and 5.")
            candidate["effort"] = args.effort
            changed.append("effort")
        if args.type is not None:
            if args.type not in state.VALID_CANDIDATE_TYPES:
                io.append_log(repo, "backlog-update", "error", reason="unknown type")
                return emit_result(
                    args, False,
                    "[ERROR] --type must be one of {}.".format("|".join(state.VALID_CANDIDATE_TYPES)),
                )
            candidate["type"] = args.type
            changed.append("type")
        if args.risk is not None:
            if args.risk < 1 or args.risk > 5:
                io.append_log(repo, "backlog-update", "error", reason="risk out of range")
                return emit_result(args, False, "[ERROR] --risk must be between 1 and 5.")
            candidate["risk"] = args.risk
            changed.append("risk")
        if args.depends_on is not None:
            for dep_id in args.depends_on:
                # Self-reference is always a bug (permanent ready:false lock).
                if dep_id == args.id:
                    return emit_result(args, False, "[ERROR] A candidate cannot depend on itself ({}).".format(dep_id))
                if state.find_candidate(backlog, dep_id) is None:
                    print(
                        "[WARN] --depends-on references unknown candidate: {} (forward "
                        "reference?). See backlog-list.".format(dep_id),
                        file=sys.stderr,
                    )
            candidate["depends_on"] = list(args.depends_on)
            changed.append("depends_on")
        if args.status is not None:
            candidate["status"] = args.status
            changed.append("status")
        if not changed:
            io.append_log(repo, "backlog-update", "error", reason="nothing to update")
            return emit_result(
                args, False,
                "[ERROR] Nothing to update. Pass --title, --reason, --value, --effort, "
                "--type, --risk, --depends-on, or --status.",
            )
        candidate["updated_at"] = io.now_iso()
        state.save_backlog(repo, backlog)
        # Keep state.type_stats in sync with the backlog: check's expansion
        # payload reads the state snapshot, and a stale snapshot (e.g. after
        # hand-flipping a status to completed) would contradict what
        # rank_candidates computes fresh from the backlog on the same state.
        st = state.load_state(repo)
        _refresh_type_stats(repo, st)
        state.save_state(repo, st)
        io.append_log(repo, "backlog-update", "success", candidate_id=args.id, fields=changed)
        return emit_result(args, True, "[OK] Updated candidate {}: {}".format(args.id, ", ".join(changed)))


def cmd_backlog_remove(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        backlog = state.load_backlog(repo)
        candidates = backlog.get("candidates", [])
        updated = [c for c in candidates if c.get("id") != args.id]
        if len(updated) == len(candidates):
            io.append_log(repo, "backlog-remove", "error", reason="candidate not found")
            return emit_result(args, False, "[ERROR] Candidate not found in backlog: {}".format(args.id))
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would remove candidate {}.".format(args.id), file=sys.stderr)
            return 0
        backlog["candidates"] = updated
        state.save_backlog(repo, backlog)
        # Same sync as backlog-update: state.type_stats must not go stale.
        st = state.load_state(repo)
        _refresh_type_stats(repo, st)
        state.save_state(repo, st)
        io.append_log(repo, "backlog-remove", "success", candidate_id=args.id)
        return emit_result(args, True, "[OK] Removed candidate {}.".format(args.id))


def cmd_backlog_list(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    print(json.dumps(state.load_backlog(repo), indent=2, ensure_ascii=False))
    return 0


def cmd_backlog_rank(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    top = getattr(args, "top", None)
    if top is not None and top < 1:
        return emit_result(args, False, "[ERROR] --top must be a positive integer.")
    backlog = state.load_backlog(repo)
    cfg = config.load_config(repo)
    # 锁内读取（轮 16 candidate-307）：同 cmd_read——迁移写互斥。
    with io.run_lock(repo):
        st = state.load_state(repo)
    ranked = state.rank_candidates(
        backlog, cfg, progress=state.progress_from_state(st, cfg),
        completed_goals=list(st.get("completed_goals") or []),
    )
    total = len(ranked)
    if getattr(args, "pending_only", False):
        # The loop only ever picks pending work; the completed/blocked tail is
        # history that ranking keeps for its statistics, not for the reader.
        ranked = [entry for entry in ranked if entry.get("status") in ("pending", "picked")]
    overflow = 0
    if top is not None:
        # --top 是上下文头部，不是硬上限：批次成员（selected）必须留在视图里，
        # 否则读 selected 挑活的循环会漏掉整批被配额推到头部之外的成员
        # （单出口 state.select_batch_view，2026-10-11 实测修正）。
        ranked, overflow = state.select_batch_view(ranked, top)
    if getattr(args, "brief", False):
        ranked = [brief_rank_entry(entry) for entry in ranked]
    print(json.dumps(ranked, indent=2, ensure_ascii=False))
    if len(ranked) < total:
        # Say what was withheld: a silently truncated ranking reads as "this is
        # all there is" and hides the below-floor quick wins at the tail.
        kept = (" The full selected batch was kept ({} entry/entries beyond "
                "--top).".format(overflow) if overflow else "")
        print(
            "[INFO] backlog-rank: showing {} of {} candidates (--top/--pending-only).{} "
            "Drop the flags for the full ranking.".format(len(ranked), total, kept),
            file=sys.stderr,
        )
    return 0


def cmd_backlog_pick(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        backlog = state.load_backlog(repo)
        cfg = config.load_config(repo)
        candidate = state.find_candidate(backlog, args.id)
        if candidate is None:
            io.append_log(repo, "backlog-pick", "error", reason="candidate not found")
            return emit_result(args, False, "[ERROR] Candidate not found in backlog: {}".format(args.id))
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would mark candidate {} as picked.".format(args.id), file=sys.stderr)
            return 0
        if candidate.get("status") in ("completed", "blocked"):
            # 账本防护（轮 13 api-design 候选）：把已完成/受阻候选静默翻回
            # picked 会改写完成账本并让 state.type_stats 漂移。
            io.append_log(repo, "backlog-pick", "error",
                          reason="candidate already resolved", candidate_id=args.id,
                          candidate_status=candidate.get("status"))
            return emit_result(
                args, False,
                check_text(
                    cfg,
                    "[ERROR] Candidate {} is already '{}'（状态已是 {}）——重复 pick 会静默改写完成/受阻账本"
                    "并使 state.type_stats 漂移。如需重新开工，请用 backlog-update --status pending。".format(
                        args.id, candidate.get("status"),
                        "已完成" if candidate.get("status") == "completed" else "受阻"),
                    "[ERROR] Candidate {} is already '{}' — picking it again would silently rewrite "
                    "the completed/blocked ledger and drift state.type_stats. To reopen work, use "
                    "backlog-update --status pending.".format(args.id, candidate.get("status")),
                ),
            )
        candidate["status"] = "picked"
        candidate["updated_at"] = io.now_iso()
        state.save_backlog(repo, backlog)
        # 与 backlog-update/remove 同一契约：backlog 变更后 type_stats 快照
        # 必须重算，否则与 rank_candidates 的新鲜计算互相矛盾。
        st = state.load_state(repo)
        _refresh_type_stats(repo, st)
        state.save_state(repo, st)
        io.append_log(repo, "backlog-pick", "success", candidate_id=args.id)
        return emit_result(args, True, "[OK] Picked candidate: {}".format(args.id))


def cmd_ensure_branch(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        cfg = config.load_config(repo)
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would ensure the autopilot branch (branch_mode={}, current state branch={}).".format(
                    cfg.get("branch_mode"), st.get("branch")
                ),
                file=sys.stderr,
            )
            return 0
        branch = state.ensure_branch(repo, st, cfg, to_stderr=getattr(args, "json", False))
        io.append_log(repo, "ensure-branch", "success", branch=branch)
        return emit_result(args, True, "[OK] Autopilot branch ready: {}".format(branch or "current"), data={"branch": branch})


def cmd_branch_gc(args):
    """Garbage-collect local autopilot/* branches fully merged into --base.

    Works without a run (no state.json required): leftover branches from
    finished previous runs are exactly the pile this command exists for."""
    repo = Path(args.repo).resolve()
    io.git_dir_for(repo)
    dry_run = bool(getattr(args, "dry_run", False))
    base = getattr(args, "base", None)
    keep = []
    if config.state_path_for(repo).exists():
        try:
            st = state.load_state(repo)
            # Protect the ACTIVE run's branch only: a finished run keeps its
            # state.json around, and an unconditional keep dead-locked the
            # documented recovery path (merge the kept branch later, then
            # branch-gc to reclaim it — the field test showed the branch was
            # reported "kept" forever).
            if st.get("branch") and not st.get("finished_at"):
                keep.append(st["branch"])
        except (SystemExit, ValueError) as exc:
            # state.json 不可读时 fail-open（gc 的对象是遗留分支，不是本 run
            # 的活动分支），但不再静默——留一条审计事件。
            io.append_log(
                repo, "branch-gc", "warn",
                reason="state unreadable; run-branch keep skipped: {}".format(str(exc)[:120]),
            )
    if dry_run:
        planned = state.prune_merged_autopilot_branches(
            repo, base=base, keep=keep, dry_run=True)
        print(
            "[DRY-RUN] Would delete {} merged autopilot branch(es) into {}: {}.".format(
                len(planned["deleted"]), planned["base"] or "?",
                ", ".join(planned["deleted"]) or "(none)",
            ),
            file=sys.stderr,
        )
        return emit_result(args, True, "[DRY-RUN] branch-gc planned.", data=planned)

    result = state.prune_merged_autopilot_branches(repo, base=base, keep=keep)
    if result["base"] and result["deleted"]:
        io.append_log(
            repo, "branch-gc", "success",
            base=result["base"], deleted=result["deleted"],
        )
        message = "[OK] Deleted {} merged autopilot branch(es) into `{}`.".format(
            len(result["deleted"]), result["base"])
    elif result["base"] is None:
        message = "[OK] No base branch found; nothing to prune."
    else:
        message = "[OK] No merged autopilot branches to prune ({} kept).".format(
            len(result["kept"]))
    return emit_result(args, True, message, data=result)


def cmd_push(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        state.load_state(repo)
        cfg = config.load_config(repo)
        if not cfg.get("push"):
            io.append_log(repo, "push", "error", reason="push disabled in config")
            return emit_result(
                args, False,
                "[ERROR] push is disabled in .autopilot/config.json (push: false). Enable it at "
                "runtime with `config-set --push` (hand-editing the file trips the "
                "config-drift check on every later check).",
            )
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would push the current branch to its remote.", file=sys.stderr)
            return 0
        output, err = io.git_push(repo)
        if err:
            io.append_log(repo, "push", "error", error=err)
            return emit_result(args, False, "[ERROR] git push failed: {}".format(err))
        io.append_log(repo, "push", "success")
        return emit_result(args, True, "[OK] Pushed to remote.")


def _commit_refuse(args, repo, reason, message, **log_fields):
    """Audit-and-refuse primitive for cmd_commit's guard chain: write the
    error event, then return the emitted failure. Extra keyword arguments are
    forwarded to the audit log (paths, round, findings...)."""
    io.append_log(repo, "commit", "error", reason=reason, **log_fields)
    return emit_result(args, False, message)


def cmd_commit(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        cfg = config.load_config(repo)

        drift = _feature_branch_guard(repo, st, cfg, "commit")
        if drift is not None:
            return _commit_refuse(args, repo, "branch drift", drift)

        identity_ok, _, _ = io.git_identity_ok(repo)
        if not identity_ok:
            return _commit_refuse(
                args, repo, "identity not configured",
                "[ERROR] Git identity is not configured. Run 'git config user.name ...' "
                "and 'git config user.email ...' first.",
            )

        staged = io.run_git(repo, "diff", "--cached", "--quiet")
        if staged.returncode == 0:
            return _commit_refuse(
                args, repo, "nothing staged",
                "[ERROR] Nothing is staged. Run 'git add <files>' for the current round first.",
            )

        bypassed_secrets = bool(cfg.get("scan_secrets", True) and getattr(args, "allow_secrets", False))

        # Staged paths feed three independent guards (the .autopilot/ exclusion,
        # allow/deny_paths, the pre-existing-changes interception) — fetch once.
        # -z + core.quotepath=false: literal NUL-separated paths, immune to
        # quotePath escaping — deny_paths cannot be bypassed by odd file names.
        names = io.run_git(repo, "-c", "core.quotepath=false", "diff", "--cached", "--name-only", "-z")
        staged_paths = [p for p in names.stdout.split("\0") if p.strip()]

        # .autopilot/ is run state, not product code: with track_state: false it
        # is hidden via .git/info/exclude, so only `git add -f` can stage it.
        # This guard runs unconditionally — the allow/deny checks below are
        # config-gated and would miss it.
        if not cfg.get("track_state"):
            forced_state = [p for p in staged_paths if io._is_autopilot_path(p)]
            if forced_state:
                return _commit_refuse(
                    args, repo, "autopilot state staged",
                    "[ERROR] Staged files under .autopilot/ are run state, not product code "
                    "(track_state is false): {}. Unstage them ('git reset -q HEAD -- .autopilot/') "
                    "or set track_state: true if the state should be versioned.".format(
                        ", ".join(forced_state)
                    ),
                    paths=forced_state,
                )

        if cfg.get("allow_paths") or cfg.get("deny_paths"):
            blocked = [
                path for path in staged_paths
                if not path_allowed(path, cfg.get("allow_paths"), cfg.get("deny_paths"))
            ]
            if blocked:
                return _commit_refuse(
                    args, repo, "path whitelist violated",
                    "[ERROR] Staged files violate allow_paths/deny_paths: {}".format(", ".join(blocked)),
                    paths=blocked,
                )

        # 一次共享的 staged numstat：secrets 的二进制探测与 max_round_scope 的
        # 行数统计曾各 spawn 一次同一查询（wave10 candidate-389）。quotepath=
        # false 是两者要求的并集（secrets 要字面文件名，计数不受影响）。
        shared_numstat = io.run_git(repo, "-c", "core.quotepath=false", "diff", "--cached", "--numstat")

        if cfg.get("scan_secrets", True) and not getattr(args, "allow_secrets", False):
            findings = scan_staged_diff(repo, cfg.get("secret_patterns"), staged_numstat=shared_numstat)
            if findings:
                # Findings are masked (secrets.mask_secret_text) so the audit log
                # never stores secret material.
                detail = "; ".join(
                    "{}: {} (matched {})".format(f.get("file") or "?", f.get("text"), f.get("pattern"))
                    for f in findings[:5]
                )
                return _commit_refuse(
                    args, repo, "secrets detected",
                    "[ERROR] Secret-like content detected in the staged diff: {}. "
                    "Remove it, or commit with --allow-secrets / set scan_secrets: false.".format(detail),
                    findings=findings,
                )

        stat = io.run_git(repo, "diff", "--cached", "--stat")
        if stat.returncode == 0 and not getattr(args, "json", False):
            print(stat.stdout.rstrip())

        max_scope = cfg.get("max_round_scope")
        if max_scope is not None:
            changed_lines = _staged_numstat_lines(repo, numstat=shared_numstat)
            if changed_lines > max_scope:
                return _commit_refuse(
                    args, repo, "max_round_scope exceeded",
                    "[ERROR] Staged diff exceeds max_round_scope ({} lines > {}). "
                    "Split the change into smaller rounds.".format(changed_lines, max_scope),
                )

        prefix = cfg.get("commit_message_prefix", "autopilot")
        open_round = st.get("current_round")
        warn_unverifiable = False
        start_dirty = None
        if args.round is not None:
            if args.round < 1:
                return _commit_refuse(
                    args, repo, "round out of range",
                    "[ERROR] --round must be a positive integer (got {}).".format(args.round),
                )
            # --round is a batch flush for changes belonging to an
            # ALREADY-completed round, not an arbitrary-commit escape hatch:
            # the number must exist in the run's completed history.
            completed_history = [
                h for h in (st.get("history") or [])
                if isinstance(h, dict) and h.get("status") == "completed"
            ]
            round_entry = next(
                (h for h in completed_history if h.get("round") == args.round), None
            )
            if round_entry is None:
                known = ", ".join(
                    str(h.get("round")) for h in completed_history if isinstance(h.get("round"), int)
                )
                return _commit_refuse(
                    args, repo, "round not in completed history",
                    "[ERROR] --round {}: no completed round with that number (completed rounds: {}). "
                    "--round is only for flushing staged changes that belong to already-completed "
                    "rounds; open a round with begin-round instead.".format(
                        args.round, known or "none"
                    ),
                    round=args.round,
                )
            round_no = args.round
            start_dirty = round_entry.get("start_dirty_files")
        elif open_round is not None:
            round_no = open_round.get("round")
            start_dirty = open_round.get("start_dirty_files")
        else:
            return _commit_refuse(
                args, repo, "no open round",
                "[ERROR] No round is open. Use begin-round first, or pass --round <N> to flush "
                "staged changes for an already-completed round (batch flush only; <N> must exist "
                "in the run's completed history).",
            )

        # Batch-mode cadence helper: with commit_every_rounds > 1 the loop is
        # expected to commit on flush rounds only; committing earlier is legal
        # but the agent must know the cadence slipped.
        if open_round is not None:
            commit_every = cfg.get("commit_every_rounds") or 1
            if commit_every > 1 and round_no % commit_every != 0:
                next_flush = ((round_no - 1) // commit_every + 1) * commit_every
                print(
                    "[WARN] Batch mode (commit_every_rounds={}): round {} is not a flush round; "
                    "the next flush round is {}. Committing now is fine — later rounds must not "
                    "assume this batch was already flushed.".format(commit_every, round_no, next_flush),
                    file=sys.stderr,
                )

        # Never absorb pre-existing user changes into an autopilot commit unless
        # allow_uncommitted_changes said so. This holds in batch mode too, where
        # the old round-start dirty check never ran (commit_every_rounds > 1
        # made batch_mode always true). A record without start_dirty_files
        # (state written by an older version) fails open with a warning.
        preexisting = []
        if not cfg.get("allow_uncommitted_changes") and isinstance(start_dirty, list):
            start_dirty_set = set(start_dirty)
            preexisting = sorted(p for p in staged_paths if p in start_dirty_set)
        if preexisting:
            return _commit_refuse(
                args, repo, "pre-existing user changes staged",
                "[ERROR] Staged files were already uncommitted when round {} started (pre-existing "
                "user changes, allow_uncommitted_changes is false): {}. Unstage them ('git reset "
                "HEAD -- <file>'), or set allow_uncommitted_changes: true.".format(
                    round_no, ", ".join(preexisting)
                ),
                paths=preexisting,
            )
        if not isinstance(start_dirty, list):
            warn_unverifiable = True

        # Flush reconciliation: history records which files the run's own
        # rounds left uncommitted (deferred_dirty_files). A batch flush that
        # stages everything EXCEPT some of them is how round products get
        # silently left behind — name them here instead of letting the agent
        # rediscover them via git status after the fact (1.11 实测事故：
        # 轮 7 的 ci.yml 轮 9 冲刷漏 stage，靠人工 git status 才发现).
        try:
            uncommitted_now = set(io.uncommitted_paths(repo))
        except SystemExit:
            uncommitted_now = set()
        prior_deferred = set(st.get("deferred_paths") or [])
        for entry in st.get("history") or []:
            if isinstance(entry, dict):
                prior_deferred.update(entry.get("deferred_dirty_files") or [])
        deferred_not_staged = sorted(
            p for p in (prior_deferred & uncommitted_now) if p not in set(staged_paths)
        )
        if deferred_not_staged:
            print(
                "[WARN] Run-deferred files are still uncommitted and not staged: {}. "
                "This flush may be missing round products — stage and commit them "
                "(same --round), or leave them knowingly for a later flush.".format(
                    ", ".join(deferred_not_staged)
                ),
                file=sys.stderr,
            )
            io.append_log(
                repo, "commit", "warn",
                reason="deferred files not staged", paths=deferred_not_staged,
            )

        message = "{}(round-{}): {}".format(prefix, round_no, args.summary)

        if warn_unverifiable:
            print(
                "[WARN] Cannot verify pre-existing changes for round {}: its record predates "
                "start_dirty_files tracking, so the staged set was not checked against the "
                "round's starting tree.".format(round_no),
                file=sys.stderr,
            )

        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would commit staged changes with message: {}".format(message),
                file=sys.stderr,
            )
            return 0

        result = io.run_git(repo, "commit", "-m", message)
        if result.returncode != 0:
            print(result.stderr.strip(), file=sys.stderr)
            return _commit_refuse(
                args, repo, "git commit failed",
                "[ERROR] git commit failed. Check pre-commit hooks or staged files.",
            )
        # Post-commit window（轮 15 候选 299）：commit 已落盘后 rev-parse/
        # state 回填若失败，这次冲刷不能在 state/log 里「从未发生」——
        # sha 尽力从 git commit 输出兜底，审计事件必然落一条。
        sha = ""
        try:
            sha = io.run_git(repo, "rev-parse", "HEAD").stdout.strip()
            if round_no is not None:
                # 1.17 Auto-bind committed SHA onto the open round so
                # complete-round never relies on copy-pasted SHAs.
                open_cur = st.get("current_round")
                if args.round is None and isinstance(open_cur, dict) and open_cur.get("round") == round_no:
                    shas = open_cur.setdefault("commit_shas", [])
                    if sha and sha not in shas:
                        shas.append(sha)
                # seed-002 延伸（1.9）：批量 flush 时把批次 sha 记入本批各轮
                # （无独立 sha 的 completed 轮），观察台时间轴据此获得准逐轮锚点。
                for entry in st.get("history") or []:
                    if (entry.get("status") == "completed"
                            and not entry.get("commit_sha")
                            and entry.get("round") is not None
                            and entry["round"] <= round_no):
                        entry.setdefault("batch_commit_sha", sha)
                state.save_state(repo, st)
        except SystemExit as exc:
            for token in (result.stdout or "").replace("]", " ").split():
                if len(token) >= 7 and all(c in "0123456789abcdef" for c in token.lower()):
                    sha = sha or token
                    break
            io.append_log(repo, "commit", "warn",
                          reason="post-commit bookkeeping failed: {}".format(str(exc)[:150]),
                          sha=sha or None)
            print(
                "[WARN] The commit {} IS on disk, but post-commit bookkeeping failed ({}): "
                "batch_commit_sha backfill skipped — reconcile per-round anchors via git log.".format(
                    (sha or "?")[:10], str(exc)[:120]),
                file=sys.stderr,
            )
        if bypassed_secrets:
            # Audit trail for the --allow-secrets bypass (U: SEC-03).
            io.append_log(repo, "commit", "success", commit_sha=sha, message=message, round=round_no, secrets_bypassed=True)
        else:
            io.append_log(repo, "commit", "success", commit_sha=sha, message=message, round=round_no)
        message = "[OK] Committed {}: {}".format(sha, message)
        if getattr(args, "json", False):
            return emit_result(args, True, message, data={"commit_sha": sha, "commit_message": message})
        print(message)
        return 0


def cmd_secret_scan(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    cfg = config.load_config(repo)
    findings = scan_staged_diff(repo, cfg.get("secret_patterns"))
    # {ok, message} 契约（config.md 点名 secret-scan 在内，wave12 candidate-408）；
    # findings/clean 保留为兼容字段。
    payload = {
        "ok": not findings,
        "message": (
            "[OK] No secret-like content found in the staged diff." if not findings
            else "[ERROR] {} secret-like finding(s) in the staged diff.".format(len(findings))
        ),
        "findings": findings,
        "clean": not findings,
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if not findings else 2
    if findings:
        # Machine-relevant findings go to stderr so stdout stays clean for
        # text consumers; text is masked by the scanner.
        for f in findings:
            print("{}: {} (matched {})".format(f.get("file"), f.get("text"), f.get("pattern")), file=sys.stderr)
        return 2
    print("[OK] No secret-like content found in the staged diff.")
    return 0


def _staged_numstat_lines(repo, numstat=None):
    """Total changed units (text lines + binary files) in the staged diff.
    Fail-closed: a failed numstat must not look like a zero-line diff, or
    max_round_scope would silently stop applying. `numstat` accepts the shared
    staged-diff pass from cmd_commit (wave10 candidate-389) instead of
    spawning the identical query again."""
    if numstat is None:
        numstat = io.run_git(repo, "diff", "--cached", "--numstat")
    if numstat.returncode != 0:
        # Fail-closed: a failed numstat must not look like a zero-line diff,
        # or max_round_scope would silently stop applying.
        print(
            "[ERROR] Could not read staged numstat ({}); refusing to treat the diff as empty.".format(
                (numstat.stderr or numstat.stdout or "git diff --numstat failed").strip()
            ),
            file=sys.stderr,
        )
        raise SystemExit(2)
    text, binary = io._parse_numstat(numstat.stdout)
    return text + binary


def _write_report_output(args, repo, markdown, kind):
    """Shared --output handling: refuse to write outside the target repository
    unless --force is passed (guards against agent-directed arbitrary writes).
    Relative paths resolve against --repo, not the process CWD — agents invoke
    the helper from arbitrary working directories."""
    if not args.output:
        return None
    candidate = Path(args.output)
    if not candidate.is_absolute():
        candidate = repo / candidate
    output = candidate.resolve()
    rel_output = None
    try:
        rel_output = output.relative_to(repo)
    except ValueError:
        if not getattr(args, "force", False):
            return emit_result(
                args, False,
                "[ERROR] --output {} is outside the target repository. Pass --force "
                "to write there anyway.".format(output),
            )
    # 运行态保护（轮 16 candidate-309）：仓库内的 .autopilot/ 是 run 的命根
    # ——被误导的 agent 一条 `report --output .autopilot/state.json` 就能把它
    # 覆写成 markdown。relative_to 只防外写，防不了这个内洞。
    if rel_output is not None and not getattr(args, "force", False) \
            and io._is_autopilot_path(rel_output.as_posix()):
        return emit_result(
            args, False,
            "[ERROR] --output {} points into .autopilot/ (run state). Pick a path outside "
            "it, or pass --force to overwrite anyway.".format(output),
        )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(markdown, encoding="utf-8")
    return emit_result(args, True, "[OK] {} written to {}".format(kind, output), data={"path": str(output)})


def cmd_report(args):
    repo = Path(args.repo).resolve()
    if not config.state_path_for(repo).exists():
        # 与 retrospective 同族守卫（轮 13 api-design 候选）：JSON 模式的
        # 契约是单个可解析对象——未初始化时 load_state 的纯文本报错会把
        # 循环 agent 的解析器炸掉。
        return emit_result(args, False, "[ERROR] Autopilot not initialized. Run init first.")
    # 锁内读取（轮 16 candidate-307）：迁移写与活跃 run 互斥。
    with io.run_lock(repo):
        st = state.load_state(repo)
    cfg = config.load_config(repo)
    lang = args.lang or cfg.get("report_lang", "zh")
    markdown = state.build_report(repo, st, cfg, lang)
    result = _write_report_output(args, repo, markdown, "Report")
    if result is not None:
        return result
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "message": "report", "markdown": markdown}, indent=2, ensure_ascii=False))
        return 0
    print(markdown)
    return 0


def cmd_retrospective(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    # 锁内读取（轮 16 candidate-307）：迁移写与活跃 run 互斥。
    with io.run_lock(repo):
        st = state.load_state(repo)
    cfg = config.load_config(repo)
    lang = args.lang or cfg.get("report_lang", "zh")
    markdown = state.build_retrospective(repo, st, cfg, lang)
    result = _write_report_output(args, repo, markdown, "Retrospective")
    if result is not None:
        return result
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "message": "retrospective", "markdown": markdown}, indent=2, ensure_ascii=False))
        return 0
    print(markdown)
    return 0


def cmd_analysis_save(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        if not args.content:
            return emit_result(args, False, "[ERROR] --content is required.")
        try:
            content = json.loads(args.content)
        except ValueError:
            return emit_result(args, False, "[ERROR] --content must be a JSON value.")
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would cache the analysis snapshot (name={}).".format(args.name or "unnamed"),
                file=sys.stderr,
            )
            return 0
        git_head = None
        if io.has_commits(repo):
            git_head = io.run_git(repo, "rev-parse", "HEAD").stdout.strip()
        data = {
            "saved_at": io.now_iso(),
            "git_head": git_head,
            "config_mtime": state.config_mtime(repo),
            "analysis": content,
        }
        state.save_analysis(repo, data)
        io.append_log(repo, "analysis-save", "success", name=args.name)
        return emit_result(
            args, True, "[OK] Analysis cached.",
            data={
                "git_head": git_head,
                # 机器可读失效条件（candidate-408）：散文式 valid_until 无法判定
                "invalidated_by": ["HEAD", "config"],
            },
        )


def cmd_analysis_load(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    validity, reason, doc = state.analysis_validity(repo)
    data = doc
    io.append_log(repo, "analysis-load", "success" if validity == "fresh" else "warn", validity=validity)
    payload = {
        "valid": validity == "fresh",
        "status": validity,
        "reason": reason,
        "analysis": (data or {}).get("analysis") if isinstance(data, dict) else None,
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_config_set(args):
    """Runtime config adjustment. Rewrites .autopilot/config.json and refreshes
    state's config_fingerprint, so the deliberate change is not flagged as
    config-drift. Numeric budgets accept a --clear-* twin that stores null;
    --deadline resolves relative expressions (same parser as init) into an
    absolute timestamp. Guard-rail fields (branch_mode, allow_uncommitted_changes,
    path whitelists) are deliberately not settable at runtime. The expansion
    wave cap IS settable on purpose: hitting a cap mid-run must leave an escape
    hatch that is not "stop the whole run"."""
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused

    positive_int_fields = (
        ("candidates_per_round", args.candidates_per_round),
        ("commit_every_rounds", args.commit_every_rounds),
        ("verify_every_rounds", args.verify_every_rounds),
        ("checkpoint_every", args.checkpoint_every),
        ("max_rounds", args.max_rounds),
        ("max_minutes", args.max_minutes),
        ("max_tokens", args.max_tokens),
    )
    # max_blocked_in_a_row 允许 0（=run 立即停机，0/0 即满足停止条件），
    # 不走 positive_int 门——与 init 的非负校验对齐（轮 34 candidate-351）。
    requested = {name: value for name, value in positive_int_fields if value is not None}
    if args.max_blocked_in_a_row is not None:
        if args.max_blocked_in_a_row < 0:
            io.append_log(repo, "config-set", "error", reason="negative value",
                          field="max_blocked_in_a_row", value=args.max_blocked_in_a_row)
            return emit_result(
                args, False,
                "[ERROR] --max-blocked-in-a-row must be a non-negative integer (got {}).".format(args.max_blocked_in_a_row),
            )
        requested["max_blocked_in_a_row"] = args.max_blocked_in_a_row
    # 数值边界问注册表（config.field_int_rule，candidate-314）：config-set 与
    # validate_config 共享同一份下界，两套机制不再各自漂移。config-set 只暴露
    # 正整数旗标；预算四键不在 int_range 行，回落 1 保持原行为。
    for name, value in requested.items():
        bounds = config.field_int_rule(name)
        min_value = bounds[0] if bounds else 1
        if name in ("max_rounds", "max_minutes"):
            # init 同款：max_rounds 0 立即停机、max_minutes 仅拒负数（float
            # 合法）——config-set 曾一概拒 0，同一字段两扇门两种域（candidate-409）。
            min_value = 0
        if value < min_value and name != "max_blocked_in_a_row":
            if name == "max_rounds":
                expected = "a non-negative integer"
            elif name == "max_minutes":
                expected = "a non-negative number"
            else:
                expected = "a positive integer"
            io.append_log(repo, "config-set", "error", reason="non-positive value", field=name, value=value)
            return emit_result(
                args, False,
                "[ERROR] --{} must be {} (got {}).".format(name.replace("_", "-"), expected, value),
            )
    for value_name, clear_name in (
        ("max_rounds", "clear_max_rounds"),
        ("max_minutes", "clear_max_minutes"),
        ("max_tokens", "clear_max_tokens"),
        ("deadline", "clear_deadline"),
        ("max_blocked_in_a_row", "clear_max_blocked_in_a_row"),
    ):
        if getattr(args, clear_name):
            if value_name in requested:
                return emit_result(
                    args, False,
                    "[ERROR] --{} and --{} are mutually exclusive.".format(
                        value_name.replace("_", "-"), clear_name.replace("_", "-")
                    ),
                )
            requested[value_name] = None
    if args.deadline is not None:
        resolved = io.parse_deadline(args.deadline)
        if resolved is None:
            io.append_log(repo, "config-set", "error", reason="unparsable deadline", value=args.deadline)
            return emit_result(
                args, False,
                "[ERROR] Could not parse --deadline '{}'. Use an ISO timestamp "
                "(2026-08-10T08:00:00), a relative duration (+8h / +30min / +1d), "
                "or a local HH:MM wall-clock time.".format(args.deadline),
            )
        requested["deadline"] = resolved
    for name in ("push", "scan_secrets", "report_lang"):
        value = getattr(args, name)
        if value is not None:
            requested[name] = value
    if args.expand_after_goals is not None:
        requested["expand_after_goals"] = bool(args.expand_after_goals)
    if getattr(args, "predicted_ratchet", None) is not None:
        requested["predicted_ratchet"] = bool(args.predicted_ratchet)
    if getattr(args, "clear_max_expansion_waves", False):
        if getattr(args, "max_expansion_waves", None) is not None:
            return emit_result(
                args, False,
                "[ERROR] --max-expansion-waves and --clear-max-expansion-waves are mutually exclusive.",
            )
        requested["max_expansion_waves"] = None
    elif getattr(args, "max_expansion_waves", None) is not None:
        if args.max_expansion_waves < 0:
            return emit_result(args, False, "[ERROR] --max-expansion-waves must be a non-negative integer.")
        requested["max_expansion_waves"] = args.max_expansion_waves
    if getattr(args, "clear_smoke_commands", False):
        if getattr(args, "smoke_commands", None):
            return emit_result(
                args, False,
                "[ERROR] --smoke-commands and --clear-smoke-commands are mutually exclusive.",
            )
        requested["smoke_commands"] = []
    elif getattr(args, "smoke_commands", None):
        requested["smoke_commands"] = list(args.smoke_commands)
    if getattr(args, "clear_check_commands", False):
        if args.check_commands:
            return emit_result(
                args, False,
                "[ERROR] --check-commands and --clear-check-commands are mutually exclusive.",
            )
        requested["check_commands"] = []
    elif args.check_commands:
        requested["check_commands"] = list(args.check_commands)
    if getattr(args, "profile", None) is not None:
        requested["profile"] = args.profile
    if getattr(args, "clear_portfolio", False):
        requested["portfolio"] = None
    elif getattr(args, "portfolio", None) is not None:
        parsed_portfolio = _parse_portfolio_arg(args.portfolio)
        if parsed_portfolio is None:
            return emit_result(
                args, False,
                "[ERROR] Invalid --portfolio value '{}'. Use JSON or 'exploit,growth,explore'.".format(args.portfolio),
            )
        requested["portfolio"] = parsed_portfolio
    if getattr(args, "clear_non_goals", False):
        requested["non_goals"] = []
    elif getattr(args, "non_goals", None):
        requested["non_goals"] = list(args.non_goals)
    if getattr(args, "clear_custom_scanners", False):
        requested["custom_scanners"] = []
    elif getattr(args, "custom_scanners", None):
        requested["custom_scanners"] = list(args.custom_scanners)
    if getattr(args, "clear_custom_evaluators", False):
        requested["custom_evaluators"] = []
    elif getattr(args, "custom_evaluators", None):
        requested["custom_evaluators"] = list(args.custom_evaluators)
    if getattr(args, "clear_mine_exclude", False):
        requested["mine_exclude"] = []
    elif getattr(args, "mine_exclude", None):
        requested["mine_exclude"] = list(args.mine_exclude)
    if getattr(args, "auto_archive_completed", None) is not None:
        requested["auto_archive_completed"] = bool(args.auto_archive_completed)
    # Dashboard fields are nested under "dashboard" in config.json, so they
    # collect into a partial dict instead of `requested` (whose keys are
    # top-level) and are merged into cfg["dashboard"] right before the save
    # below. load_config deep-merges a partial user dashboard over the
    # defaults, so the reload underneath revalidates the merged result.
    dashboard_update = {}
    if getattr(args, "dashboard_enabled", None) is not None:
        dashboard_update["enabled"] = bool(args.dashboard_enabled)
    if getattr(args, "dashboard_port", None) is not None:
        if not 0 <= args.dashboard_port <= 65535:
            io.append_log(repo, "config-set", "error", reason="out-of-range value",
                          field="dashboard.port", value=args.dashboard_port)
            return emit_result(
                args, False,
                "[ERROR] --dashboard-port must be an integer in 0..65535 (got {}).".format(
                    args.dashboard_port
                ),
            )
        dashboard_update["port"] = args.dashboard_port

    if not requested and not dashboard_update:
        io.append_log(repo, "config-set", "error", reason="nothing to set")
        return emit_result(
            args, False,
            "[ERROR] config-set requires at least one field to set "
            "(--expand-after-goals/--no-expand-after-goals, --candidates-per-round, "
            "--commit-every-rounds, --verify-every-rounds, --checkpoint-every, "
            "--max-rounds/--clear-max-rounds, --max-minutes/--clear-max-minutes, "
            "--max-tokens/--clear-max-tokens, --deadline/--clear-deadline, "
            "--push/--no-push, --scan-secrets/--no-scan-secrets, --report-lang, "
            "--check-commands/--clear-check-commands, --smoke-commands/--clear-smoke-commands, "
            "--max-expansion-waves/--clear-max-expansion-waves, "
            "--max-blocked-in-a-row/--clear-max-blocked-in-a-row, "
            "--predicted-ratchet/--no-predicted-ratchet, "
            "--profile, --portfolio/--clear-portfolio, "
            "--non-goal/--clear-non-goals, "
            "--custom-scanner/--clear-custom-scanners, "
            "--custom-evaluator/--clear-custom-evaluators, "
            "--mine-exclude/--clear-mine-exclude, "
            "--auto-archive-completed/--no-auto-archive-completed, "
            "--dashboard/--no-dashboard, --dashboard-port).",
        )

    # One rendering serves both the dry-run preview and the success summary;
    # dashboard fields appear under dotted nested names.
    named_items = sorted(requested.items()) + sorted(
        ("dashboard." + name, value) for name, value in dashboard_update.items()
    )
    named_summary = ", ".join(
        "{}={}".format(name, str(value).lower() if isinstance(value, bool) else value)
        for name, value in named_items
    )

    with io.run_lock(repo):
        # load_config validates the on-disk file; values above were parsed and
        # range-checked already, and the reload below re-runs the full
        # validator over what we actually wrote.
        cfg = config.load_config(repo)
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would set {} in .autopilot/config.json and refresh the "
                "state config fingerprint.".format(named_summary),
                file=sys.stderr,
            )
            return 0
        cfg.update(requested)
        if dashboard_update:
            dash = cfg.get("dashboard")
            if not isinstance(dash, dict):
                # validate_config sanctions "dashboard": null and load_config
                # passes it through as None; normalize to an object like the
                # deep-merge would, or the update below crashes on None.
                dash = {}
                cfg["dashboard"] = dash
            dash.update(dashboard_update)
        config.save_config(repo, cfg)
        reloaded = config.load_config(repo)
        mismatched = [
            name for name, value in requested.items()
            if reloaded.get(name) != value
        ]
        if dashboard_update:
            merged_dashboard = reloaded.get("dashboard")
            if not isinstance(merged_dashboard, dict) or any(
                merged_dashboard.get(name) != value
                for name, value in dashboard_update.items()
            ):
                mismatched.append("dashboard")
        if mismatched:
            io.append_log(repo, "config-set", "error", reason="reload mismatch", fields=mismatched)
            return emit_result(
                args, False,
                "[ERROR] config-set could not persist: {}.".format(", ".join(mismatched)),
            )
        st = state.load_state(repo)
        st["config_fingerprint"] = io.file_sha256(config.config_path_for(repo))
        state.save_state(repo, st)
        log_fields = dict(requested)
        if dashboard_update:
            log_fields["dashboard"] = dashboard_update
        io.append_log(repo, "config-set", "success", fields=log_fields)
        return emit_result(
            args, True,
            "[OK] Config updated: {}; config fingerprint refreshed (no config-drift warning).".format(named_summary),
        )


def _parse_portfolio_arg(raw):
    """Parse --portfolio JSON object or 'exploit,growth,explore' weights."""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            return None
        return None
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 3:
        return None
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        return None
    if any(not math.isfinite(v) or v < 0 for v in vals) or sum(vals) <= 0:
        return None
    return {"exploit": vals[0], "growth": vals[1], "explore": vals[2]}


def cmd_expansion_record(args):
    """Record one Deep Expansion wave's lens set into state.expansion_waves.
    Makes the lens-rotation rule auditable across both tracks (audit
    EXPANSION_LENSES and generative GENERATIVE_LENSES)."""
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        lenses = list(args.lens or [])
        unknown = [lens for lens in lenses if lens not in state.ALL_LENSES]
        if unknown:
            io.append_log(repo, "expansion-wave", "error", reason="unknown lens", lenses=unknown)
            return emit_result(
                args, False,
                "[ERROR] Unknown expansion lens: {}. Must be one of: {}.".format(
                    ", ".join(unknown), ", ".join(state.ALL_LENSES)
                ),
            )
        # Checked only when a cap is configured, so uncapped runs pay no extra
        # load. A capped run must not be able to open wave N+1 silently: the
        # cap is the only bound on spend that does not depend on the diff-based
        # token estimate (subagent tokens never enter it).
        cap = config.load_config(repo).get("max_expansion_waves")
        if cap is not None:
            waves_used = state.expansion_wave_count(state.load_state(repo))
            if waves_used >= cap:
                io.append_log(repo, "expansion-wave", "error", reason="wave cap reached", waves_used=waves_used)
                return emit_result(
                    args, False,
                    "[ERROR] Expansion wave cap reached ({}/{}): not recording another wave. Work the "
                    "remaining backlog to a stop condition, or raise the cap with "
                    "`config-set --max-expansion-waves N`.".format(waves_used, cap),
                )
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would record expansion wave with lenses: {}.".format(
                    ", ".join(sorted(set(lenses)))
                ),
                file=sys.stderr,
            )
            return 0
        st = state.load_state(repo)
        previous = st.get("expansion_waves") or []
        previous_set = set(previous[-1].get("lenses") or []) if previous else None
        wave = state.append_expansion_wave(st, lenses)
        # Per-wave yield (candidate-272): mine runs record findings/applied,
        # lens waves recorded nothing — the two supply channels were not
        # comparable. Optional flags; absent stays None (old records clean).
        wave["findings"] = getattr(args, "findings", None)
        wave["applied"] = getattr(args, "applied", None)
        st["last_activity_at"] = io.now_iso()
        state.save_state(repo, st)
        repeated = previous_set is not None and set(wave["lenses"]) == previous_set
        if repeated:
            print(
                "[WARN] This wave used the same lens set as the previous one; rotate lenses "
                "(see check expansion.lenses_unused).",
                file=sys.stderr,
            )
            io.append_log(
                repo, "expansion-wave", "warn",
                reason="same lens set as previous wave", lenses=wave["lenses"],
            )
        wave_no = state.expansion_wave_count(st)  # 单调序号：窗口裁剪后不再重复报 20（candidate-403）
        io.append_log(
            repo, "expansion-wave", "success",
            lenses=wave["lenses"], wave_no=wave_no,
            findings=wave["findings"], applied=wave["applied"],
        )
        message = "[OK] Expansion wave {} recorded (lenses: {}).".format(
            wave_no, ", ".join(wave["lenses"])
        )
        if repeated:
            message += " Warning: same lens set as the previous wave."
        return emit_result(args, True, message, data={"wave": wave})


def cmd_field_test_record(args):
    """External field-test ledger (1.16 机制四): record an unattended skill
    run against a TARGET repo and its outcome. Post-hoc bookkeeping — no
    subagent-spend cap (unlike expansion-record, whose cap gates the record
    BEFORE the spend); the list is bounded for size only. Not folded into
    expansion_waves: lens validation, the `added` backfill and the wave cap
    are all wrong semantics for an external run (see append_field_test_run)."""
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    if not getattr(args, "target_repo", None):
        io.append_log(repo, "field-test-record", "error", reason="target repo missing")
        return emit_result(args, False, "[ERROR] --target-repo is required (the repo the skill ran against).")
    with io.run_lock(repo):
        st = state.load_state(repo)
        types = [t.strip() for t in (args.types_completed or "").split(",") if t.strip()]
        record = {
            "target_repo": args.target_repo,
            "rounds": args.rounds or 0,
            "types_completed": types,
            "verdict": args.verdict,
            "notes": args.notes or "",
        }
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would record field test: {} ({} rounds, verdict: {}).".format(
                args.target_repo, record["rounds"], args.verdict), file=sys.stderr)
            return 0
        try:
            entry = state.append_field_test_run(st, record)
        except ValueError as exc:
            io.append_log(repo, "field-test-record", "error", reason=str(exc))
            return emit_result(args, False, "[ERROR] {}".format(exc))
        state.save_state(repo, st)
        io.append_log(
            repo, "field-test-record", "success",
            target=entry["target_repo"], rounds=entry["rounds"],
            verdict=entry["verdict"], types=entry["types_completed"],
        )
        return emit_result(
            args, True,
            "[OK] Field test recorded: {} ({} rounds, verdict: {}). Total on ledger: {}.".format(
                entry["target_repo"], entry["rounds"], entry["verdict"],
                len(st.get("field_test_runs") or [])),
            data={"field_test_run": entry},
        )


def cmd_directive_add(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        if not args.text:
            return emit_result(args, False, "[ERROR] --text is required.")
        if getattr(args, "dry_run", False):
            print("[DRY-RUN] Would add directive: {}.".format(args.text), file=sys.stderr)
            return 0
        count = state.add_directive(repo, args.text)
        io.append_log(repo, "directive-add", "success", text=args.text)
        return emit_result(args, True, "[OK] Directive added ({} active).".format(count), data={"count": count})


def cmd_directive_list(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    directives = state.load_directives(repo)
    # Each entry carries its 1-based index so directive-remove --index has an
    # unambiguous source (the error message points here).
    payload = {
        "directives": [
            dict({"index": position + 1}, **entry)
            for position, entry in enumerate(directives.get("directives") or [])
        ]
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_directive_remove(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        directives = state.load_directives(repo)
        entries = directives.get("directives") or []
        index = args.index
        if index < 1 or index > len(entries):
            return emit_result(
                args, False,
                "[ERROR] --index must be between 1 and {} (as shown by directive-list).".format(len(entries)),
            )
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would remove directive: {}.".format((entries[index - 1].get("text") or "")[:80]),
                file=sys.stderr,
            )
            return 0
        removed = entries.pop(index - 1)
        state.save_directives(repo, directives)
        io.append_log(repo, "directive-remove", "success", text=removed.get("text"), index=index)
        return emit_result(
            args, True,
            "[OK] Directive removed: {}".format((removed.get("text") or "")[:80]),
            data={"count": len(entries)},
        )


def cmd_undo_round(args):
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        config.load_config(repo)
        if st.get("current_round") is not None:
            io.append_log(repo, "undo-round", "error", reason="round already open")
            return emit_result(
                args, False,
                "[ERROR] A round is open. Complete, block, or cancel it before undoing a commit.",
            )
        verify = io.run_git(repo, "rev-parse", "--verify", "--quiet", args.sha + "^{commit}")
        if verify.returncode != 0:
            io.append_log(repo, "undo-round", "error", reason="invalid sha")
            return emit_result(
                args, False,
                "[ERROR] --sha does not resolve to a commit: {}. List candidates with "
                "`git log --oneline -10`.".format(args.sha))
        full_sha = verify.stdout.strip()
        parents = io.run_git(repo, "rev-list", "--parents", "-n", "1", full_sha)
        is_merge = len(parents.stdout.split()) > 2
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would git revert commit {} into a new commit.".format(full_sha),
                file=sys.stderr,
            )
            return 0
        result = io.run_git(repo, "revert", "--no-edit", full_sha)
        if result.returncode != 0:
            print(result.stderr.strip(), file=sys.stderr)
            io.append_log(repo, "undo-round", "error", reason="revert failed", sha=full_sha)
            if is_merge:
                return emit_result(
                    args, False,
                    "[ERROR] git revert failed: {} is a merge commit (revert needs a "
                    "mainline decision). Resolve manually — e.g. `git revert -m 1 {}` — "
                    "commit, then record the round with commit/complete-round.".format(
                        full_sha[:12], full_sha[:12]
                    ),
                )
            return emit_result(
                args, False,
                "[ERROR] git revert failed (likely a conflict). Resolve the conflict and commit "
                "manually, then record the round with commit/complete-round.",
            )
        revert_sha = io.run_git(repo, "rev-parse", "HEAD").stdout.strip()
        # Round numbers come from the same monotonic sequence as begin-round.
        round_number = st.get("round_seq", 0) + 1
        st["reverted_rounds"] = st.get("reverted_rounds", 0) + 1
        st["last_activity_at"] = io.now_iso()
        state.append_history(
            st,
            {
                "round": round_number,
                "status": "revert",
                "title": args.title or "Undo commit {}".format(full_sha[:7]),
                "summary": args.summary or "Reverted {}".format(full_sha[:7]),
                "commit_sha": revert_sha,
                "reverted_sha": full_sha,
                "candidate_id": None,
            },
        )
        st["round"] = round_number
        st["round_seq"] = round_number
        state.save_state(repo, st)
        io.append_log(repo, "undo-round", "success", round=round_number, commit_sha=revert_sha, reverted_sha=full_sha)
        return emit_result(
            args, True,
            "[OK] Reverted {} -> {}".format(full_sha[:12], revert_sha[:12]),
            data={"round": round_number, "revert_sha": revert_sha, "reverted_sha": full_sha},
        )


def cmd_detect_verify(args):
    repo = Path(args.repo).resolve()
    signals = detect_verify_commands(repo)
    commands = [cmd for _, cmd in signals]
    smoke = detect_smoke_commands(repo)
    payload = {
        "detected": [{"tech": tech, "command": cmd} for tech, cmd in signals],
        "commands": commands,
        # Report-only: recorded by the operator via config-set --smoke-commands,
        # never applied behind their back (a wrong smoke command in config is
        # worse than none, because the loop will trust it every round).
        "smoke_recommended": [{"tech": tech, "command": cmd} for tech, cmd in smoke],
    }
    payload["ok"] = bool(commands)
    payload["message"] = (
        "[OK] Detected {} verification command(s).".format(len(commands))
        if commands else
        "[ERROR] No verification commands detected; nothing to apply. Set check_commands "
                "manually with `config-set --check-commands <cmd>` (repeatable), or pass "
                "--check-commands on init."
    )
    if commands and args.apply:
        if getattr(args, "dry_run", False):
            print(
                "[DRY-RUN] Would set check_commands to {}.".format(commands),
                file=sys.stderr,
            )
            return 0
        # 与其余状态写者同一把锁（wave11 candidate-400）：无锁的 config+state
        # 双写与开轮的 load→save 交错时，陈旧副本后落会蒸发 current_round/
        # 轮计数/水位线。
        with io.run_lock(repo):
            cfg = config.load_config(repo)
            cfg["check_commands"] = commands
            config.save_config(repo, cfg)
            # 这次改动同样是故意的：刷新指纹与 config-set 同一契约（wave9
            # candidate-382）——否则之后每次 check 都报永久 config-drift 假阳性。
            st = state.load_state(repo)
            st["config_fingerprint"] = io.file_sha256(config.config_path_for(repo))
            state.save_state(repo, st)
            io.append_log(repo, "detect-verify", "success", commands=commands)
            return emit_result(args, True, "[OK] check_commands set to {}".format(commands), data=payload)
    if not commands and args.apply:
        io.append_log(repo, "detect-verify", "error", reason="nothing detected")
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 2
        return emit_result(args, False, payload["message"])
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    if not commands:
        print("[INFO] No test/build configuration detected. Set check_commands manually or use --check-commands on init.")
        return 0
    print("Detected verification commands:")
    for tech, cmd in signals:
        print("  [{}] {}".format(tech, cmd))
    if smoke:
        print("Suggested cheap smoke commands (record one with config-set --smoke-commands):")
        for tech, cmd in smoke:
            print("  [{}] {}".format(tech, cmd))
    return 0


def _append_mining_run(st, findings_count, new_count, applied_count, kinds, apply_mode=False):
    """Record one mine attempt (bounded). Used by the finish gate to tell
    'mining exhausted' from 'mining never tried'. Exhaustion counts NEW
    findings: the raw count never reaches zero on repos with resident ones.
    Read-only probes (no --apply) never touch the backlog, so their new-count
    degenerates to the raw count and they are excluded from the exhaustion
    sequence via the `apply` flag."""
    runs = st.setdefault("mining_runs", [])
    runs.append(
        {
            "at": io.now_iso(),
            "findings": int(findings_count or 0),
            "new": int(new_count or 0),
            "applied": int(applied_count or 0),
            "apply": bool(apply_mode),
            "kinds": list(kinds or []),
        }
    )
    if len(runs) > 20:
        del runs[: len(runs) - 20]


def any_ready_candidates(backlog):
    """Dependency-ready pending candidates regardless of value floor."""
    count = 0
    for candidate in backlog.get("candidates") or []:
        if candidate.get("status") != "pending":
            continue
        _, is_ready = state.candidate_deps_status(backlog, candidate)
        if is_ready:
            count += 1
    return count


def cmd_mine(args):
    """Run deterministic scanners and optionally promote findings to backlog."""
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        kinds = list(args.kind) if getattr(args, "kind", None) else None
        limit = getattr(args, "limit", None)
        try:
            # None takes the default; an explicit 0 is honored as 0, not as the default.
            # before_sha bounds hotspot to pre-run history: the run's own fresh
            # commits are work in progress, not pre-existing hotspots.
            per_kind = 20 if limit is None else limit
            cfg = config.load_config(repo)
            result = miner.mine_repo(
                repo, kinds=kinds, per_kind_limit=per_kind,
                before_sha=st.get("run_start_sha"),
                exclude_patterns=cfg.get("mine_exclude"),
            )
            custom_scanners = cfg.get("custom_scanners") or []
            if custom_scanners and (not kinds or "plugin" in kinds):
                p_findings, p_warnings = plugins.run_custom_scanners(repo, custom_scanners, limit=per_kind)
                for w in p_warnings:
                    print("[WARN] {}".format(w), file=sys.stderr)
                if p_findings:
                    result["findings"].extend(p_findings)
                    result["by_kind"]["plugin"] = len(p_findings)
                    result["count"] = len(result["findings"])
        except ValueError as exc:
            return emit_result(args, False, "[ERROR] {}".format(exc))
        backlog = state.load_backlog(repo)
        new_findings = miner.filter_new_findings(result["findings"], backlog.get("candidates"))
        applied = []
        if getattr(args, "dry_run", False):
            payload = {
                "ok": True,
                "kinds": result["kinds"],
                "by_kind": result["by_kind"],
                "found": result["count"],
                "new": len(new_findings),
                "applied": 0,
                "candidate_ids": [],
                "findings": new_findings[:50],
            }
            print(
                "[DRY-RUN] Would record mining run: {} findings, {} new, apply={}".format(
                    result["count"], len(new_findings), bool(getattr(args, "apply", False))
                ),
                file=sys.stderr,
            )
            if getattr(args, "json", False):
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                for finding in new_findings[:10]:
                    print("  [{}] {}".format(finding.get("kind"), finding.get("title")))
            return 0
        if getattr(args, "apply", False):
            now = io.now_iso()
            for finding in new_findings:
                fields = miner.finding_to_candidate_fields(finding)
                candidate_id = state.mint_candidate_id(backlog)
                candidate = {
                    "id": candidate_id,
                    "title": fields["title"],
                    "reason": fields["reason"],
                    "type": fields["type"] if fields["type"] in state.VALID_CANDIDATE_TYPES else "bugfix",
                    "risk": fields.get("risk", 1),
                    "depends_on": [],
                    "impact": "high" if fields["value"] >= 4 else "medium" if fields["value"] == 3 else "low",
                    "value": fields["value"],
                    "effort": fields["effort"],
                    "status": "pending",
                    "round": None,
                    "created_at": now,
                    "updated_at": now,
                    "origin": "observed",
                    "confidence": 1.0,
                    "based_on": "",
                    "evidence": fields["evidence"],
                    "from_mine": finding.get("kind"),
                    "file": finding.get("file"),
                    "line": finding.get("line"),
                }
                backlog["candidates"].append(candidate)
                applied.append(candidate_id)
                io.append_log(
                    repo, "backlog-add", "success",
                    candidate_id=candidate_id, title=candidate["title"], via="mine",
                )
            state.save_backlog(repo, backlog)
            st["last_activity_at"] = io.now_iso()
            _append_mining_run(st, result["count"], len(new_findings), len(applied), result["kinds"], apply_mode=True)
            state.save_state(repo, st)
        else:
            st = state.load_state(repo)
            _append_mining_run(st, result["count"], len(new_findings), 0, result["kinds"], apply_mode=False)
            state.save_state(repo, st)
        # Audit event for the mining RUN itself (field test Batch 4: the
        # per-candidate backlog-add events were logged, but "when did mine
        # run and what did it yield" was invisible in replay).
        io.append_log(
            repo, "mine", "success",
            findings=result["count"], new=len(new_findings),
            applied=len(applied), apply=bool(getattr(args, "apply", False)),
            kinds=result["kinds"],
        )

        message = "[OK] Mine: {} findings ({} new, {} applied).".format(
            result["count"], len(new_findings), len(applied)
        )
        payload = {
            "ok": True,
            "message": message,  # {ok,message} 契约：JSON 模式同款（candidate-408）
            "kinds": result["kinds"],
            "by_kind": result["by_kind"],
            "found": result["count"],
            "new": len(new_findings),
            "applied": len(applied),
            "candidate_ids": applied,
            "findings": new_findings[:50],
            "exhausted": mining_exhausted(state.load_state(repo)),
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0
        return emit_result(args, True, message, data=payload)


def _audit_loop_decision(repo, payload, source):
    """循环决策审计（轮 12 observability 候选）：check/round-prep 每轮算出的
    action_hint/stop_reason 此前只进 stdout 即蒸发——回放能看到每轮做了什么，
    却看不到为什么选 work/expand/mine/stop。每次调用一行，log 轮转兜住量。
    source 区分真实 check 与 round-prep 的决策（轮 36 candidate-365）。"""
    backlog = payload.get("backlog") or {}
    io.append_log(
        repo, "check", "success",
        via=source,
        action_hint=payload.get("action_hint"),
        stop_reason=payload.get("stop_reason"),
        pending=backlog.get("pending"),
        ready=backlog.get("ready"),
        selected_count=payload.get("selected_count"),
        phase=payload.get("phase"),
    )


def cmd_check(args):
    repo = Path(args.repo).resolve()
    payload = build_check_payload(repo, full=not getattr(args, "brief", False))
    payload.pop("_ctx", None)
    _audit_loop_decision(repo, payload, "check")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_round_prep(args):
    """One call that returns everything the loop needs to open the next round:
    check's loop-driving payload, the recommended candidates in brief form,
    the cached analysis when it is still fresh, the standing directives, and
    the round number `begin-round` would open.

    The loop otherwise spends four script calls per round (check,
    analysis-load, backlog-rank, directive-list) before it even starts
    working; every one of those is a separate tool round-trip for the agent
    reading it. round-prep is one call and one JSON.
    """
    repo = Path(args.repo).resolve()
    refused = _require_initialized(args, repo, message="[ERROR] Autopilot not initialized. Run init first.")
    if refused is not None:
        return refused
    top = getattr(args, "top", None)
    if top is not None and top < 1:
        return emit_result(args, False, "[ERROR] --top must be a positive integer.")
    payload = build_check_payload(repo)
    # ctx 复用（轮 12 perf 候选）：ranked/cfg/state/backlog 在 build_check_payload
    # 里已经算过——此前这里全部重载并重跑 rank_candidates，再跑一遍 analysis 有效性。
    ctx = payload.pop("_ctx", None) or {}
    if ctx:
        cfg = ctx["cfg"]
        st = ctx["st"]
        backlog = ctx["backlog"]
        ranked = ctx["ranked"]
    else:
        cfg = config.load_config(repo)
        st = state.load_state(repo)
        backlog = state.load_backlog(repo)
        ranked, _ = rank_for_selection(backlog, st, cfg)
    if top is None:
        # The recommended batch plus one backup: enough to open a round and
        # absorb one candidate going stale between prep and begin-round,
        # without dragging the whole backlog into the round's context.
        top = int(cfg.get("candidates_per_round") or 4) + 1
    pending = [entry for entry in ranked if entry.get("status") in ("pending", "picked")]
    # 批次必须完整落在 candidates 里（单出口 state.select_batch_view）：
    # `top` 只是上下文头部，origin/类型配额会把批次成员推到头部之外，
    # 截断视图会静默少报——实测默认配置下每轮选中 4 条而头部口径只报 1 条。
    visible, overflow = state.select_batch_view(pending, top)
    payload["candidates"] = [brief_rank_entry(entry) for entry in visible]
    payload["recommended"] = [entry["id"] for entry in visible if entry.get("selected")]
    payload["recommended_overflow"] = overflow
    payload["withheld"] = max(0, len(pending) - len(visible))

    # 有效性与缓存内容：状态已在 payload["analysis"] 里（含 commits_behind），
    # 只有 fresh 才需要读缓存文件本体——ctx 带出的已解析文档优先，无 ctx
    # 路径才落盘重读（wave10 candidate-390）。
    if payload["analysis"].get("status") == "fresh":
        cached = ctx.get("analysis_doc") if ctx else None
        if cached is None:
            cached = state.load_analysis(repo)
        payload["analysis"]["cached"] = (cached or {}).get("analysis") if isinstance(cached, dict) else None
    else:
        payload["analysis"]["cached"] = None
    payload["directives"] = state.load_directives(repo).get("directives") or []
    if cfg.get("non_goals"):
        payload["non_goals"] = list(cfg.get("non_goals") or [])

    open_round = st.get("current_round")
    # Round numbers come from the monotonic `round_seq` (begin-round does
    # `round_seq + 1`), NOT from the completed counters — a cancelled or
    # reverted round advances the counter without matching the sequence. Read
    # the same source begin-round reads, or this field lies.
    payload["next_round_number"] = st.get("round_seq", 0) + 1
    payload["open_round"] = (
        {
            "number": st.get("round_seq"),
            "title": (open_round or {}).get("title"),
            "candidate_ids": (open_round or {}).get("candidate_ids") or [],
        }
        if open_round
        else None
    )
    payload.pop("_ctx", None)
    # 1.17.1: persist last-prep snapshot outside state.json (zero schema drift)
    # so begin-round can warn when prep is skipped or recommended is overridden.
    try:
        io.save_json(
            repo / io.AUTOPILOT_DIR / "last-prep.json",
            {
                "at": io.now_iso(),
                "round_number": payload.get("next_round_number"),
                "recommended": list(payload.get("recommended") or []),
            },
        )
    except OSError:
        pass
    _audit_loop_decision(repo, payload, "round-prep")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def cmd_diagnose(args):
    repo = Path(args.repo).resolve()
    # Quiet probe: git_dir_for would print "[ERROR] Not a git repository" and
    # exit 2, but diagnose is a health report — non-git is a *finding* here,
    # reported as data with exit 0, not an error.
    if io.run_git(repo, "rev-parse", "--is-inside-work-tree").returncode != 0:
        print(json.dumps({"is_git_repo": False, "repo": str(repo)}, indent=2, ensure_ascii=False))
        return 0
    git_dir = io.git_dir_for(repo)

    identity_ok, name, email = io.git_identity_ok(repo)
    has_commits = io.has_commits(repo)
    branch = io.current_branch(repo)
    info = {
        "is_git_repo": True,
        "repo": str(repo),
        "has_commits": has_commits,
        "current_branch": branch,
        "detached_head": bool(has_commits and branch == "HEAD"),
        "dirty": io.working_tree_dirty(repo),
        "user_name": name,
        "user_email": email,
        "identity_ok": identity_ok,
        "has_pre_commit_hook": (git_dir / "hooks" / "pre-commit").exists(),
    }
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0
