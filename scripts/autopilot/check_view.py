"""check/loop 决策视图（candidate-316）：从 commands.py 抽出的纯读构造层。

build_check_payload 是循环最热的路径（check 与 round-prep 共用），这里集中
它的全部构件与措辞契约：backlog 健康看板、ready 价值计数、双语提示、逐候选
brief 化，以及 mining_exhausted 的供给枯竭判据。commands.py 保留命令编排与
审计写入（_audit_loop_decision 的 append_log 属命令侧），经由
`from .check_view import ...` 消费本模块。
"""

from datetime import datetime, timezone

from . import config, ideas, io, profiles, state

def _mining_run_new(run):
    """New-finding count of a mining run, with the pre-1.5.1 field fallback."""
    value = run.get("new")
    if value is None:
        value = run.get("findings")
    return int(value or 0)


def mining_exhausted(st):
    """True only after two consecutive mine runs added nothing new AND
    (when expansion waves exist) the last two waves added nothing either.
    Never-mined is NOT exhausted — the supply side has not been tried.
    Read-only probes (no --apply) don't mutate the backlog, so when findings
    exist their new-count degenerates to the raw count and misreads as churn;
    such runs are excluded. A zero-finding probe IS real zero-new evidence and
    still counts."""
    runs = [
        r for r in (st.get("mining_runs") or [])
        if isinstance(r, dict) and (r.get("apply", True) or not int(r.get("findings") or 0))
    ]
    if len(runs) < 2:
        return False
    if any(_mining_run_new(r) > 0 for r in runs[-2:]):
        return False
    waves = [w for w in (st.get("expansion_waves") or []) if isinstance(w, dict)]
    if waves and any((w.get("added") or 0) > 0 for w in waves[-2:]):
        return False
    return True


# 供给配比告警窗口（1.16 机制三）：滚动统计的 completed 轮数。口径故意与
# retro 的 origin 结算段不同——告警看近况，结算看全 run（候选永不从 backlog
# 剪除，全量账始终可得）。
SUPPLY_GAP_ROUNDS = 8


def _round_candidate_types(history_entry, by_id):
    """一轮完成时的候选类型列表：优先 _close_round 落盘的 candidate_types
    快照（事后 backlog 编辑不可篡改）；旧条目（1.16 前的 run）回退
    round_candidate_ids + backlog 现查，查无此 id 计 unknown、直接排除——
    排除而非计 0，被删候选不得伪造「该轮没有 feature」。"""
    types = history_entry.get("candidate_types")
    if isinstance(types, list):
        return [t for t in types if isinstance(t, str)]
    resolved = []
    for cid in state.round_candidate_ids(history_entry):
        candidate = by_id.get(cid)
        if candidate is not None:
            resolved.append(candidate.get("type") or "feature")
    return resolved


def _recent_rounds_completed_feature(st, backlog):
    """最近 SUPPLY_GAP_ROUNDS 个 completed 轮里是否完成了至少一个 feature
    候选。调用方已保证 history 条目数充足；类型以快照为准（见
    _round_candidate_types）。"""
    by_id = state.candidates_by_id(backlog)
    completed = [h for h in (st.get("history") or [])
                 if isinstance(h, dict) and h.get("status") == "completed"]
    for history_entry in completed[-SUPPLY_GAP_ROUNDS:]:
        if any((t or "feature") == "feature"
               for t in _round_candidate_types(history_entry, by_id)):
            return True
    return False


def brief_rank_entry(entry):
    """Compact one ranked backlog entry for the loop's per-round read. Ranking
    keeps score_breakdown and provenance because they explain a score to a
    human debugging the ranking; the loop only needs what it acts on, and the
    full form costs ~1.1KB per candidate per round (measured: 18KB for a
    16-candidate backlog)."""
    keep = (
        "id", "title", "type", "value", "effort", "status", "score",
        "ready", "blocked_by", "unlocks", "selected", "below_floor",
        "cut_reason", "origin", "confidence",
    )
    return {key: entry[key] for key in keep if key in entry}


def backlog_watch(backlog, cfg):
    """Summarize pending backlog health for check. Empty/thin/unready backlog is an
    expansion trigger, never an automatic stop."""
    candidates = backlog.get("candidates") or []
    pending = [c for c in candidates if c.get("status") == "pending"]
    ready = []
    by_id = state.candidates_by_id(backlog)
    for candidate in pending:
        missing, is_ready = state.candidate_deps_status(backlog, candidate, by_id=by_id)
        if is_ready:
            ready.append(candidate)
    min_pending = cfg.get("min_pending_candidates")
    if min_pending is None:
        min_pending = 3
    # Expand when there is nothing actionable (ready==0), even if pending is
    # "full" of dependency-blocked items — otherwise check says work while
    # begin-round rejects every candidate.
    needs_expansion = len(ready) == 0 or len(pending) < min_pending
    return {
        "pending": len(pending),
        "ready": len(ready),
        "min_pending_candidates": min_pending,
        "needs_expansion": needs_expansion,
    }


# 测试锚定旧名（test_backlog_watch_pure_contract 以 check_view._backlog_watch
# 调用）：保留一行别名，新代码一律用 backlog_watch。
_backlog_watch = backlog_watch


def ready_valuable_count(backlog, floor):
    """Pending candidates that are dependency-ready and at or above the value
    floor (``floor: null`` disables the filter). Shared by the finish gate,
    check's unverified-goal warning, and begin-round's goals-met refusal —
    "work remains" must mean the same thing in all three."""
    count = 0
    by_id = state.candidates_by_id(backlog)
    for candidate in backlog.get("candidates") or []:
        if candidate.get("status") != "pending":
            continue
        _, is_ready = state.candidate_deps_status(backlog, candidate, by_id=by_id)
        if is_ready and (floor is None or state._resolved_value(candidate) >= floor):
            count += 1
    return count


def check_text(cfg, zh_text, en_text):
    """check guidance follows the report language (report_lang) so zh runs read
    zh advice; anything non-zh falls back to en."""
    return zh_text if (cfg.get("report_lang") or "zh") == "zh" else en_text


def rank_for_selection(backlog, st, cfg):
    """rank_candidates + 选中批次提取的单一出处（轮 24 candidate-317）：
    check 的契约「check 与 rank_candidates 不许给出矛盾答案」由同一次计算
    保证，不再靠四处手写维持（classic 判断曾出现两种等价拼写）。
    classic 模式仍返回完整 ranked（classic 评分在 rank_candidates 内部），
    但 selected 概念不存在 → 计数 0。返回 (ranked, selected_count)。"""
    ranked = state.rank_candidates(
        backlog, cfg, progress=state.progress_from_state(st, cfg),
        completed_goals=list(st.get("completed_goals") or []),
    )
    if (cfg.get("ranking_mode", "expected") or "expected") == "classic":
        return ranked, 0
    return ranked, len([e for e in ranked if e.get("selected")])


def build_check_payload(repo, full=False):
    """Build the check payload without printing it. `check` and `round-prep`
    share this: round-prep is check's loop-driving fields plus the ranked
    candidates, directives and schedule, so the loop needs one call per round
    instead of four. `full` adds the state and config dump (the debugging
    view; 5x the payload — the loop's contract is the brief form)."""
    # Validate git first: a non-git path must fail as "Not a git repository",
    # not as the misleading "state.json not found" that load_state would print.
    io.git_dir_for(repo)
    st = state.load_state(repo)
    cfg = config.load_config(repo)
    stop_reason = state.compute_stop_reason(st, cfg)
    warnings = []

    if st.get("current_round") is not None:
        warnings.append("current_round is open; complete, block, or cancel it before starting a new round.")

    # Probed once and shared by the no-commits warning, the detached-HEAD
    # check, the feature-mode branch-drift warning, and the analysis-validity
    # helpers below: check is the loop's hottest command (wave10 candidate-390).
    head_sha = io.head_sha(repo)
    repo_has_commits = head_sha is not None
    head_branch = io.current_branch(repo) if repo_has_commits else None
    if not repo_has_commits:
        warnings.append("Repository has no commits yet; git log is unavailable and the first round creates the initial commit.")
    elif head_branch == "HEAD":
        warnings.append("Detached HEAD; consider checking out a branch before starting.")

    # Branch drift in feature mode: the round commands will refuse (commit/
    # begin-round/complete-round), so say so here — check is the pre-flight.
    # A FINISHED run no longer issues round commands; the recovery advice is
    # noise there and can point at a branch finish already reclaimed
    # (1.12 field test: finished runs warned about their deleted branch).
    if cfg.get("branch_mode") == "feature" and st.get("branch") and not st.get("finished_at"):
        expected = st["branch"]
        if head_branch == "HEAD":
            warnings.append(check_text(
                cfg,
                "HEAD 处于 detached 状态，而本轮运行分支是 `{b}`；commit/begin-round/complete-round "
                "将被拒绝（提交会悬空）。运行 ensure-branch 或 `git checkout {b}` 恢复。".format(b=expected),
                "Detached HEAD while the run's branch is `{b}`; commit/begin-round/complete-round "
                "will be refused (the commit would be orphaned). Run ensure-branch or "
                "`git checkout {b}` to recover.".format(b=expected),
            ))
        elif head_branch != expected:
            warnings.append(check_text(
                cfg,
                "分支漂移：当前在 `{c}`，而本轮运行分支是 `{b}`；commit/begin-round/complete-round 将被拒绝，"
                "防止把运行提交落到（并随 push 发布）错误分支。运行 ensure-branch 或 `git checkout {b}` 恢复。".format(
                    c=head_branch, b=expected
                ),
                "Branch drift: HEAD is on `{c}` but the run's branch is `{b}`; "
                "commit/begin-round/complete-round will be refused so the run's commits do not "
                "land on (and get pushed from) the wrong branch. Run ensure-branch or "
                "`git checkout {b}` to recover.".format(c=head_branch, b=expected),
            ))

    if st.get("config_fingerprint") and io.file_sha256(config.config_path_for(repo)) != st["config_fingerprint"]:
        io.append_log(repo, "config-drift", "warn")
        warnings.append(
            "autopilot config.json changed since init; verify the change was intentional "
            "(check_commands are executed and budgets are trusted by the loop)."
        )

    # Only the FIRST begin-round refuses a dirty tree; once a round is open
    # this warning contradicts reality (later rounds only WARN), so it is
    # emitted for the no-open-round case only.
    if st.get("current_round") is None and io.working_tree_dirty(repo):
        if not cfg.get("allow_uncommitted_changes"):
            if (cfg.get("commit_every_rounds") or 1) > 1:
                # Batch mode defers commits on purpose — same wording
                # contract as begin-round's warning (fixed 1.12.3 there,
                # synced here in 1.12.4): do NOT advise "commit or stash".
                # "dirty" stays a stable token for consumers grepping it.
                warnings.append(
                    "Working tree is dirty with deferred work from earlier rounds — expected in batch "
                    "mode (commit_every_rounds={}); the next flush round commits the batch.".format(
                        cfg.get("commit_every_rounds")
                    )
                )
            else:
                warnings.append(
                    "Working tree is dirty and allow_uncommitted_changes is false; only the first "
                    "begin-round refuses a dirty tree, later rounds only warn. Commit or stash before "
                    "starting the run, or set allow_uncommitted_changes: true."
                )
        else:
            warnings.append(
                "Working tree is dirty and allow_uncommitted_changes is true; pre-existing user "
                "changes may be committed as part of a round."
            )

    goals = cfg.get("goals") or []
    if not goals:
        warnings.append("goals is empty; the run is open-ended and will stop only on the configured budgets.")
    if (
        cfg.get("max_rounds") is None
        and cfg.get("max_minutes") is None
        and cfg.get("deadline") is None
        and cfg.get("max_tokens") is None
        and cfg.get("max_blocked_in_a_row") is None
        and not goals
    ):
        warnings.append("No stop condition is configured (goals and all max_* and deadline are unset); the loop has no automatic stopping point.")
    if goals and cfg.get("expand_after_goals") and (
        cfg.get("max_rounds") is None
        and cfg.get("max_minutes") is None
        and cfg.get("deadline") is None
        and cfg.get("max_tokens") is None
        and cfg.get("max_blocked_in_a_row") is None
    ):
        warnings.append("expand_after_goals is true but no other stop condition is configured; the expansion phase has no automatic stopping point.")
    if cfg.get("review_threshold") is not None:
        warnings.append(check_text(
            cfg,
            "review_threshold 已配置；complete-round 将要求 --review-score >= {}。".format(cfg["review_threshold"]),
            "review_threshold is set; complete-round will require --review-score >= {}.".format(cfg["review_threshold"]),
        ))

    if not cfg.get("scan_secrets", True):
        warnings.append(check_text(
            cfg,
            "secret 扫描已关闭（scan_secrets: false）：提交时不会拦截疑似密钥，请确认这是有意配置。",
            "Secret scanning is disabled (scan_secrets: false); secret-like content will not be "
            "blocked on commit. Confirm this is intentional.",
        ))

    if cfg.get("push"):
        remotes = io.run_git(repo, "remote")
        if remotes.returncode == 0 and not remotes.stdout.strip():
            warnings.append("push is true but no git remote is configured; complete-round will warn on every push attempt.")

    blocked_streak = state.count_consecutive_blocked(st)
    max_blocked = cfg.get("max_blocked_in_a_row")
    if max_blocked is not None and 1 <= blocked_streak < max_blocked:
        warnings.append(check_text(
            cfg,
            "受阻连击 blocked streak {}/{}：再有一次受阻即停止 run；质量未达标的一轮可用 complete-round "
            "--below-threshold 以完成态收口".format(blocked_streak, max_blocked),
            "blocked streak {}/{}: one more blocked round stops the run; a quality-failed "
            "round can complete instead via complete-round --below-threshold".format(
                blocked_streak, max_blocked
            ),
        ))

    if (
        cfg.get("review_threshold") is None
        and st.get("completed_rounds", 0) >= 3
        and all((entry.get("review_n") or 0) == 0 for entry in (st.get("type_stats") or {}).values())
    ):
        warnings.append(check_text(
            cfg,
            "价值校准未激活，候选 value 自评未经验证；每轮 complete-round 传 --review-score",
            "Value calibration is inactive: candidate value self-scores are unverified; pass "
            "--review-score on every complete-round",
        ))

    backlog = state.load_backlog(repo)
    watch = backlog_watch(backlog, cfg)
    # type_stats 快照漂移检测（candidate-450 历史病灶）：check 是每轮必看的
    # 状态面，漂移在此曝光；落盘自愈在 begin-round（check 保持只读契约）。
    # 键恒存在（同步时 {}），消费方的键存在性检查不会在两个版本间翻转。
    type_stats_drift = state.type_stats_drift(st, backlog)
    if type_stats_drift:
        detail = ", ".join(
            "{}(completed {:+d}, blocked {:+d})".format(candidate_type, d["completed"], d["blocked"])
            for candidate_type, d in sorted(type_stats_drift.items()))
        warnings.append(check_text(
            cfg,
            "type_stats 快照与 backlog 完成账本漂移：{}；下轮 begin-round 自动重算校准，"
            "也可 backlog-update 立即刷新".format(detail),
            "state.type_stats snapshot drifts from the backlog ledger: {}; the next "
            "begin-round recomputes it, or refresh now via backlog-update".format(detail),
        ))
    candidates_per_round = cfg.get("candidates_per_round") or 1
    # 供给配比告警（1.16 机制三）：滚动 M 个 completed 轮 feature 零产出 =
    # 循环在修补而非生长。类型以 _close_round 落盘的 candidate_types 快照为
    # 准（backlog-update --type / backlog-remove 事后改写不了历史）；旧条目
    # 回退 round_candidate_ids + backlog 现查，查无此 id 计 unknown 排除。
    # pending==0 时让位给既有的 Deep Expansion 告警，不双响。
    # 供给配比告警（1.16 机制三，1.17 修正门槛）：只数 status=="completed" 轮，
    # 不再把 aborted/cancelled/blocked/revert 计入门槛。
    completed_history_count = sum(
        1 for entry in (st.get("history") or [])
        if isinstance(entry, dict) and entry.get("status") == "completed"
    )
    if (
        completed_history_count >= SUPPLY_GAP_ROUNDS
        and not _recent_rounds_completed_feature(st, backlog)
        and watch["pending"] > 0
    ):
        warnings.append(check_text(
            cfg,
            "最近 {} 个完成轮中 feature 类型零产出——循环在修补而非生长。两条补救路："
            "mine 的 user-gap 扫描器（确定性能力差集）或 Deep Expansion（视角扫描）；"
            "不要硬磨既有类型。".format(SUPPLY_GAP_ROUNDS),
            "No feature-type candidate completed in the last {} completed rounds — the "
            "loop is patching, not growing. Two supply paths: mine's user-gap scanner "
            "(deterministic capability gaps) or Deep Expansion (lens scan); do not "
            "grind existing types.".format(SUPPLY_GAP_ROUNDS),
        ))
    if stop_reason is None and watch["pending"] >= 2 * candidates_per_round:
        warnings.append(
            "Backlog pending ({}) is at least twice the batch width ({}); consider raising "
            "candidates_per_round to amortize the per-round fixed cost (verify, commit) over "
            "more work.".format(watch["pending"], candidates_per_round)
        )
    goals_unverified = state.unverified_goals(st, cfg)
    ready_floor = ready_valuable_count(backlog, cfg.get("min_candidate_value"))
    if goals_unverified and ready_floor > 0:
        warnings.append(check_text(
            cfg,
            "goal {} 未关联到已完成轮次（--round）；尚有 {} 条 value>=floor 的 ready 候选，不得 finish".format(
                ", ".join(goals_unverified), ready_floor),
            "goal {} has no completed-round anchor (--round); {} ready candidates at value>=floor "
            "remain, so finishing is withheld".format(", ".join(goals_unverified), ready_floor),
        ))
    # Lens-rotation observability: Deep Expansion runs in BOTH phases (thin
    # backlog and post-goal expansion), so the rotation keys live at the top
    # level rather than inside the expand-only payload. lenses_used is the
    # order-preserving union across recorded waves; lenses_unused is what the
    # next wave should draw from.
    waves = [w for w in (st.get("expansion_waves") or []) if isinstance(w, dict)]
    # lenses_used 的出处是跨窗总账（candidate-403）：20 波窗口会裁掉早期
    # 波次记录，只并窗口会把已用镜头重报成 unused、误导轮换。总账缺失时
    # （旧 state）回退窗口并集，行为不劣于修复前。
    lenses_used = []
    for lens in st.get("lenses_used_all") or []:
        if lens in state.EXPANSION_LENSES and lens not in lenses_used:
            lenses_used.append(lens)
    for wave in waves:
        for lens in wave.get("lenses") or []:
            if lens in state.EXPANSION_LENSES and lens not in lenses_used:
                lenses_used.append(lens)
    analysis_status, analysis_reason, analysis_doc = state.analysis_validity(
        repo, current_head=head_sha)
    commits_behind = state.analysis_commits_behind(repo, analysis=analysis_doc)
    if watch["needs_expansion"] and analysis_status == "stale" and (commits_behind or 0) >= 3:
        warnings.append(check_text(
            cfg,
            "分析缓存落后 HEAD {n} 个提交：下一波扩展前先 analysis-load + 全新扫描 + analysis-save".format(n=commits_behind),
            "analysis cache is {} commits stale; run analysis-load + analysis-save with a "
            "fresh scan before the next expansion wave".format(commits_behind),
        ))
    ranked, selected_count = rank_for_selection(backlog, st, cfg)
    selected_entries = [e for e in ranked if e.get("selected")]
    selected_empty_reason = None
    if (cfg.get("ranking_mode", "expected") or "expected") != "classic":
        if not selected_entries:
            ready_pool = [e for e in ranked
                          if e.get("status") == "pending" and e.get("ready") and not e.get("below_floor")]
            ready_below = [e for e in ranked
                           if e.get("status") == "pending" and e.get("ready") and e.get("below_floor")]
            if ready_pool:
                selected_empty_reason = ready_pool[0].get("cut_reason") or "quota"
            elif ready_below:
                selected_empty_reason = "floor"
    open_seed_list = state.open_seeds(st)
    seed_hint = ""
    if open_seed_list:
        seed_hint = (
            " Wave 0 first: verify and value-gate the open direction seeds ({}) via "
            "'backlog-add --from-seed <id>'; lens-scan Deep Expansion is the second wave.".format(
                ", ".join(seed.get("id") or "" for seed in open_seed_list[:5])
            )
        )
    action_hint = "expand" if (stop_reason is None and watch["needs_expansion"]) else (
        "stop" if stop_reason is not None else "work"
    )
    if (
        action_hint == "work"
        and (cfg.get("ranking_mode", "expected") or "expected") != "classic"
        and not selected_entries
        and watch["ready"] > 0
    ):
        # Contract: action_hint=work must imply a non-empty recommended batch.
        # Quota/type/cutoff cuts emptied the batch while ready candidates sit
        # in the pool — expanding (new candidates or quota relief) is the
        # honest move, not grinding a pool rank refused to select.
        action_hint = "expand"

    # Deterministic mining comes BEFORE judgment expansion: when the supply
    # side is thin/empty and `mine` is stale, the next step is `mine --apply`.
    # A non-empty ready pool that was quota/type-cut is an expansion problem
    # (diversity / origin limits), not a mining problem — leave those as expand.
    mining_runs = [r for r in (st.get("mining_runs") or []) if isinstance(r, dict)]
    last_mine = mining_runs[-1] if mining_runs else None
    mine_stale = (
        last_mine is None
        or (last_mine.get("findings") or 0) > (last_mine.get("applied") or 0)
    )
    # mine 枯竭后提示让位（wave14 candidate-423）：mine_stale（去重后
    # findings>applied 永真）与 exhausted 无联动，枯竭后 check 仍教人跑注定
    # 零产的 mine——exhausted 时跳过降级，让位给 Deep Expansion 提示。
    exhausted_now = mining_exhausted(st)
    if stop_reason is None and mine_stale and not exhausted_now and action_hint in ("expand", "work"):
        min_pending = watch.get("min_pending_candidates")
        if min_pending is None:
            min_pending = 3
        supply_thin = (
            watch["pending"] == 0
            or watch["ready"] == 0
            or watch["pending"] < min_pending
        )
        quota_cut = bool(selected_empty_reason) and watch["ready"] > 0
        if supply_thin and not quota_cut:
            action_hint = "mine"

    if stop_reason is None and action_hint == "mine":
        # ONE actionable path replaces the formerly contradictory pair ("run
        # Deep Expansion now" vs "run deterministic mining first"): mine is the
        # first supply side, Deep Expansion only tops up what mining cannot.
        warnings.append(check_text(
            cfg,
            "Backlog 供给不足（pending={p}，ready={r}，min_pending_candidates={m}）："
            "先 `mine --apply`（再 backlog-rank）；mine 之后 backlog 仍薄才做 Deep Expansion 探索。"
            "Do not idle and do not finish — mining is the supply side.".format(
                p=watch["pending"], r=watch["ready"],
                m=watch["min_pending_candidates"],
            ),
            "Backlog supply is thin (pending={p}, ready={r}, min_pending_candidates={m}): "
            "run `mine --apply` first (then backlog-rank); run Deep Expansion only if the "
            "backlog is still thin after mining. "
            "Do not idle and do not finish — mining is the supply side.".format(
                p=watch["pending"], r=watch["ready"],
                m=watch["min_pending_candidates"],
            ),
        ) + seed_hint)
    elif stop_reason is None and watch["needs_expansion"]:
        if watch["pending"] == 0:
            warnings.append(check_text(
                cfg,
                "backlog 无 pending 候选且确定性挖掘已新鲜。禁止空转等 deadline：立即 Deep Expansion"
                "（派探索 subagent，用 backlog-add 补 3-5 条带证据候选）。空 backlog 是扩展触发器，"
                "不是停止理由。"
                + seed_hint,
                "Backlog has no pending candidates and deterministic mining is already fresh. "
                "Do NOT idle or wait for the deadline: run Deep Expansion now (spawn explore "
                "subagents, add 3-5 candidates with backlog-add). Empty backlog is an expansion "
                "trigger, not a reason to stop."
                + seed_hint,
            ))
        elif watch["ready"] == 0:
            warnings.append(check_text(
                cfg,
                "backlog 有 {} 条 pending 但 0 条依赖就绪。解开 depends-on 链，或对可独立开工的"
                "候选做 Deep Expansion；禁止空转。".format(watch["pending"]),
                "Backlog has {} pending candidates but 0 are dependency-ready. "
                "Unblock depends-on chains or Deep Expansion for independent work; "
                "do not idle.".format(watch["pending"]),
            ))
        else:
            warnings.append(check_text(
                cfg,
                "backlog pending（{}）低于 min_pending_candidates（{}）。下轮 begin 前先 Deep "
                "Expansion（subagent 侦察）补池；不要硬磨最后几条瘦候选或空转——可同时 begin "
                "既有 ready 候选并行扩展。".format(
                    watch["pending"], watch["min_pending_candidates"]),
                "Backlog pending candidates ({}) is below min_pending_candidates ({}). "
                "Top up via Deep Expansion (subagent scout) before the next begin-round; "
                "do not grind the last thin candidates or idle. You may still begin-round "
                "with existing ready candidates while expanding in parallel.".format(
                    watch["pending"], watch["min_pending_candidates"]
                ),
            ))

    # 与停止门（compute_stop_reason）同分母：四计数器之和。round_seq 含
    # aborted 零工作取消的轮号，用它作分母会在有 abort 的 run 里提前假归零
    # （candidate-385）。
    completed_total = (
        st.get("completed_rounds", 0)
        + st.get("blocked_rounds", 0)
        + st.get("cancelled_rounds", 0)
        + st.get("reverted_rounds", 0)
    )
    # 1.17 Dual-track generative lenses + review health + dormant ideas.
    gen_lenses_used = []
    for lens in st.get("generative_lenses_used_all") or []:
        if lens in state.GENERATIVE_LENSES and lens not in gen_lenses_used:
            gen_lenses_used.append(lens)
    for wave in waves:
        for lens in wave.get("lenses") or []:
            if lens in state.GENERATIVE_LENSES and lens not in gen_lenses_used:
                gen_lenses_used.append(lens)
    gen_lenses_unused = [lens for lens in state.GENERATIVE_LENSES if lens not in gen_lenses_used]
    review_health = state.review_signal_health(backlog)
    if review_health["collapsed"]:
        warnings.append(check_text(
            cfg,
            "自评信号已坍缩（近 {n} 次评分中 {s} 分占比 {p:.0%}）：calibration 已自动回落 1.0，"
            "请改用独立 reviewer subagent 或客观指标锚定评分。".format(
                n=review_health["samples"], s=review_health["dominant_score"],
                p=review_health["dominant_share"],
            ),
            "Review signal collapsed ({p:.0%} of last {n} scores are {s}): calibration reset "
            "to 1.0. Use an independent reviewer subagent or objective metrics instead of "
            "rubber-stamping self-scores.".format(
                n=review_health["samples"], s=review_health["dominant_score"],
                p=review_health["dominant_share"],
            ),
        ))
    ideas_due = ideas.due_dormant_ideas(repo, st, cfg)
    if ideas_due:
        warnings.append(check_text(
            cfg,
            "有 {} 条休眠想法触发唤醒条件：{}（运行 idea-list 查看）".format(
                len(ideas_due), ", ".join(item["id"] for item in ideas_due[:5])
            ),
            "{} dormant idea(s) now meet their revisit_when trigger: {} (run idea-list)".format(
                len(ideas_due), ", ".join(item["id"] for item in ideas_due[:5])
            ),
        ))
    active_profile = profiles.resolve_profile(repo, cfg.get("profile", "auto"))

    payload = {
        "continue": stop_reason is None,
        "stop_reason": stop_reason,
        "warnings": warnings,
        "backlog": watch,
        "type_stats_drift": type_stats_drift,
        "action_hint": action_hint,
        # 轮次进度（预算可见性）：max_rounds 为 null 时 remain 亦为 null
        "round_progress": {
            "round_seq": st.get("round_seq", 0),
            "max_rounds": cfg.get("max_rounds"),
            "remaining": (
                max(0, cfg["max_rounds"] - completed_total)
                if isinstance(cfg.get("max_rounds"), int) else None
            ),
        },
        "selected_count": 0 if stop_reason is not None else len(selected_entries),
        "selected_empty_reason": selected_empty_reason,
        "wave_no": state.expansion_wave_count(st),  # 单调序号，窗口裁剪不再冻结（candidate-403）
        "lenses_used": lenses_used,
        "lenses_unused": [lens for lens in state.EXPANSION_LENSES if lens not in lenses_used],
        "leap": {
            "profile": active_profile["name"],
            "generative_lenses_used": gen_lenses_used,
            "generative_lenses_unused": gen_lenses_unused,
            "review_health": review_health,
            "ideas_due": ideas_due,
            "experiments": dict(st.get("experiment_stats") or state.default_experiment_stats()),
        },
        "mining": {
            "runs": len(mining_runs),
            "last_findings": (last_mine or {}).get("findings"),
            "last_applied": (last_mine or {}).get("applied"),
            "exhausted": mining_exhausted(st),
        },
        "analysis": {
            "status": analysis_status,
            "reason": analysis_reason,
            "commits_behind": commits_behind,
            # Same key set as round-prep's analysis object (which overwrites
            # this when the cache is fresh) — same-named fields must not
            # exist in one payload and vanish from the other.
            "cached": None,
        },
    }
    goals_met = state.all_goals_met(cfg, st)
    payload["goals_met"] = goals_met
    payload["goals_unverified"] = goals_unverified
    payload["phase"] = "expand" if (goals_met and cfg.get("expand_after_goals")) else "iterate"
    if payload["phase"] == "expand":
        # Expansion context for Wave 0 (seed wave). Key set is stable even when
        # every list is empty — `seeds` is [] rather than a missing key so the
        # consumer's key-existence check never flips between runs.
        type_stats = st.get("type_stats") or {}
        recent_types = {}
        for candidate_type in sorted(type_stats):
            entry = type_stats.get(candidate_type)
            if not isinstance(entry, dict):
                continue
            try:
                recent_types[candidate_type] = int(entry.get("completed") or 0)
            except (TypeError, ValueError, OverflowError):
                recent_types[candidate_type] = 0
        saturated = state.saturated_types(st, state.effective_saturation_threshold(cfg))
        underused = [t for t in state.VALID_CANDIDATE_TYPES if t not in saturated]
        suggested_themes = []
        for event in reversed(st.get("goal_events") or []):
            if not isinstance(event, dict):
                continue
            if event.get("goal"):
                suggested_themes.append("follow up on goal: {}".format(event["goal"]))
            suggested_themes.extend((event.get("recent_commit_topics") or [])[:2])
            break
        payload["expansion"] = {
            "seeds": [
                {
                    "id": seed.get("id"),
                    "title": seed.get("title"),
                    "type": seed.get("type") or "feature",
                    "from_capability": seed.get("from_capability") or "",
                    "source_goal": seed.get("source_goal") or "",
                    "status": seed.get("status"),
                }
                for seed in state.open_seeds(st)
            ],
            "completed_goals": list(st.get("completed_goals") or []),
            "recent_types": recent_types,
            "saturated_types": saturated,
            "underused_types": underused,
            "suggested_themes": suggested_themes,
            "min_pending_candidates": cfg.get("min_pending_candidates") if cfg.get("min_pending_candidates") is not None else 3,
        }
    # Boundary math: the anchor is the NUMBER of the round that will close
    # next — the open round's own number, else round_seq + 1. Round numbers
    # come from the monotonic round_seq (aborted rounds consume numbers
    # without advancing the counters), so anchoring on completed_total made
    # the boundary fields point at already-spent numbers after any abort and
    # desync them from commit's own round-number WARN (wave13 candidate-419).
    # Round k is itself a boundary when k % every == 0.
    open_round_entry = st.get("current_round") or {}
    if open_round_entry:
        anchor = open_round_entry.get("round")
    else:
        # max() 兼容两种状态形态：真实 run 的 round_seq ≥ 计数器（aborted 耗
        # 号），测试/老 state 可能只推进 completed_rounds。
        anchor = max(completed_total, st.get("round_seq", 0) or 0) + 1
    verify_every = cfg.get("verify_every_rounds") or 1
    commit_every = cfg.get("commit_every_rounds") or 1
    payload["next_verify_round"] = ((anchor - 1) // verify_every + 1) * verify_every
    payload["next_commit_round"] = ((anchor - 1) // commit_every + 1) * commit_every
    checkpoint_every = cfg.get("checkpoint_every")
    payload["next_checkpoint_round"] = (
        ((anchor - 1) // checkpoint_every + 1) * checkpoint_every if checkpoint_every else None
    )
    if checkpoint_every and anchor == payload["next_checkpoint_round"]:
        # checkpoint 绊线（wave13 candidate-420）：人工方向盘是唯一没有在环
        # 强制的安全特性——姊妹节奏（commit WARN / 扩展上限 / review 阈值）
        # 都在边界时刻出声，checkpoint 曾只算数字不出声。
        open_now = st.get("current_round") is not None
        zh_msg = (
            ("当前开启的轮 {n} 是 checkpoint 轮（checkpoint_every={m}）：收轮前先汇总进度"
             "（backlog 头部、token、提交数）并向用户请示继续/换向/改预算/停止。"
             if open_now else
             "下一轮（轮 {n}）是 checkpoint 轮（checkpoint_every={m}）：先汇总进度"
             "（backlog 头部、token、提交数）并向用户请示继续/换向/改预算/停止。").format(
                n=anchor, m=checkpoint_every)
        )
        en_msg = (
            ("The OPEN round {n} is a checkpoint round (checkpoint_every={m}): summarize "
             "progress (backlog top, tokens, commits) and consult the user — continue / "
             "change goals / change budgets / stop — before closing it."
             if open_now else
             "The next round (round {n}) is a checkpoint round (checkpoint_every={m}): "
             "summarize progress (backlog top, tokens, commits) and consult the user — "
             "continue / change goals / change budgets / stop — before continuing.").format(
                n=anchor, m=checkpoint_every)
        )
        warnings.append(check_text(cfg, zh_msg, en_msg))
    payload["blocked_streak"] = blocked_streak
    payload["aborted_rounds"] = sum(
        1 for entry in (st.get("history") or [])
        if isinstance(entry, dict) and entry.get("status") == "aborted"
    )

    # Budget observability: max_minutes measures wall-clock since the last
    # round activity (pausing burns it), deadline is an absolute moment.
    max_minutes = cfg.get("max_minutes")
    remaining_minutes = None
    if max_minutes is not None:
        last_activity = io.parse_time(st.get("last_activity_at") or st.get("started_at"))
        if last_activity is not None:
            elapsed = (datetime.now(timezone.utc) - last_activity).total_seconds() / 60
            remaining_minutes = round(max(0.0, max_minutes - elapsed), 1)
    deadline_remaining = None
    deadline_at = io.parse_time(cfg.get("deadline"))
    if deadline_at is not None:
        deadline_remaining = round((deadline_at - datetime.now(timezone.utc)).total_seconds() / 60, 1)
    payload["budget"] = {
        "max_minutes": max_minutes,
        "last_activity_at": st.get("last_activity_at"),
        "remaining_minutes": remaining_minutes,
        "deadline_remaining_minutes": deadline_remaining,
    }
    # Subagent spend from an expansion wave is invisible to max_tokens (that
    # estimate counts diffs), so the wave cap is the bound that actually holds.
    max_waves = cfg.get("max_expansion_waves")
    waves_used = state.expansion_wave_count(st)
    payload["expansion_budget"] = {
        "waves_used": waves_used,
        "max_waves": max_waves,
        "waves_left": None if max_waves is None else max(0, max_waves - waves_used),
    }
    if max_waves is not None and waves_used >= max_waves and stop_reason is None:
        # `warnings` is the same list object already bound into payload.
        warnings.append(check_text(
            cfg,
            "扩展波上限已达（{}/{}）：停止扩展、把剩余 backlog 做到停止条件，或用 `config-set "
            "--max-expansion-waves N` 提额。注意 max_tokens 看不到 subagent 开销（按 diff 估算），"
            "此上限是扩展成本唯一的硬约束。".format(waves_used, max_waves),
            "Expansion wave cap reached ({}/{}): stop expanding and work the remaining backlog to a "
            "stop condition, or raise the cap with `config-set --max-expansion-waves N`. Note that "
            "max_tokens does not see subagent spend (it estimates from diffs), so this cap is the "
            "only hard bound on expansion cost.".format(waves_used, max_waves),
        ))
    if full:
        payload["state"] = st
        payload["config"] = cfg
    # Round-prep reuse channel (round 12 perf candidate): ranked/cfg/state/
    # backlog are already computed here — round-prep used to re-load all
    # three, re-rank, and re-run analysis validity (~4 extra git spawns and
    # a full re-rank per round). cmd_check strips this private key before
    # printing; the JSON contract does not change.
    payload["_ctx"] = {
        "st": st, "cfg": cfg, "backlog": backlog,
        "ranked": ranked, "selected_entries": selected_entries,
        # 已解析的 analysis 文档（fresh 时非 None）：round-prep 的 cached 字段
        # 直接复用，不再第三次解析同一文件（wave10 candidate-390）。
        "analysis_doc": analysis_doc,
    }
    return payload


