"""CLI command handlers for the 1.17 Divergent & Leap Engine.

Kept in its own module so commands.py stops growing: hosts profile,
idea-{add,list,resolve,recombine}, capability-{add,list,gaps}, eval-run,
backlog-archive, and round-start.
"""

import json
import sys
from pathlib import Path

from . import capabilities, commands, config, ideas, io, plugins, profiles, state


def cmd_profile(args):
    repo = Path(args.repo).resolve()
    cfg = config.load_config(repo)
    resolved = profiles.resolve_profile(repo, cfg.get("profile", "auto"))
    print(json.dumps(resolved, indent=2, ensure_ascii=False))
    return 0


def cmd_idea_add(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    tags = [t.strip() for t in (getattr(args, "tags", "") or "").split(",") if t.strip()]
    if getattr(args, "dry_run", False):
        print("[DRY-RUN] Would add idea: {}".format(args.title), file=sys.stderr)
        return 0
    with io.run_lock(repo):
        try:
            entry, created = ideas.add_idea(
                repo,
                title=args.title,
                why=getattr(args, "why", "") or "",
                falsify_by=getattr(args, "falsify_by", "") or "",
                rollback_cost=getattr(args, "rollback_cost", "low") or "low",
                lane=getattr(args, "lane", "explore") or "explore",
                status=getattr(args, "status", "open") or "open",
                revisit_when=getattr(args, "revisit_when", "") or "",
                tags=tags,
                source=getattr(args, "source", "manual") or "manual",
            )
        except ValueError as exc:
            return commands.emit_result(args, False, "[ERROR] {}".format(exc))
        io.append_log(
            repo, "idea-add", "success" if created else "skip",
            idea_id=entry["id"], title=entry["title"], lane=entry["lane"], idea_status=entry["status"],
        )
    msg = "[OK] Idea {} {}: {}".format(entry["id"], "added" if created else "already exists", entry["title"])
    return commands.emit_result(args, True, msg, data={"idea": entry, "created": created})


def cmd_idea_list(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    data = ideas.load_ideas(repo)
    status_filter = getattr(args, "status", None)
    items = [
        item for item in data.get("ideas") or []
        if isinstance(item, dict) and (not status_filter or item.get("status") == status_filter)
    ]
    print(json.dumps({"ideas": items, "summary": ideas.ideas_summary(repo)}, indent=2, ensure_ascii=False))
    return 0


def cmd_idea_resolve(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    if getattr(args, "dry_run", False):
        print("[DRY-RUN] Would resolve idea {} -> {}".format(args.id, args.status), file=sys.stderr)
        return 0
    with io.run_lock(repo):
        try:
            updated = ideas.resolve_idea(
                repo, args.id, args.status,
                reason=getattr(args, "reason", "") or "",
                revisit_when=getattr(args, "revisit_when", None),
            )
        except ValueError as exc:
            return commands.emit_result(args, False, "[ERROR] {}".format(exc))
        if updated is None:
            return commands.emit_result(args, False, "[ERROR] Idea not found: {}".format(args.id))
        io.append_log(repo, "idea-resolve", "success", idea_id=args.id, idea_status=args.status)
    return commands.emit_result(args, True, "[OK] Idea {} -> {}.".format(args.id, args.status), data={"idea": updated})


def cmd_idea_recombine(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    caps = capabilities.load_capabilities(repo).get("capabilities") or []
    backlog = state.load_backlog(repo).get("candidates") or []
    pairs = ideas.recombine_prompts(caps, backlog, limit=getattr(args, "limit", 3) or 3)
    print(json.dumps({"pairs": pairs, "count": len(pairs)}, indent=2, ensure_ascii=False))
    return 0


def cmd_capability_add(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    operators = [x.strip() for x in (getattr(args, "operators", "") or "").split(",") if x.strip()]
    tags = [x.strip() for x in (getattr(args, "tags", "") or "").split(",") if x.strip()]
    connected = [x.strip() for x in (getattr(args, "connect", None) or []) if x.strip()]
    if getattr(args, "dry_run", False):
        print("[DRY-RUN] Would record capability: {}".format(args.name), file=sys.stderr)
        return 0
    with io.run_lock(repo):
        try:
            item, created = capabilities.add_capability(
                repo,
                name=args.name,
                entry=getattr(args, "entry", "") or "",
                domain=getattr(args, "domain", "core") or "core",
                maturity=getattr(args, "maturity", 2) or 2,
                operators_covered=operators,
                tags=tags,
                connected_to=connected,
            )
        except ValueError as exc:
            return commands.emit_result(args, False, "[ERROR] {}".format(exc))
        io.append_log(
            repo, "capability-add", "success",
            capability_id=item["id"], name=item["name"], created=created,
        )
    verb = "added" if created else "updated"
    return commands.emit_result(
        args, True,
        "[OK] Capability {} {}: {}".format(item["id"], verb, item["name"]),
        data={"capability": item, "created": created},
    )


def cmd_capability_list(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    data = capabilities.load_capabilities(repo)
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def cmd_capability_gaps(args):
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    only = list(getattr(args, "operator", None) or []) or None
    gaps = capabilities.capability_gaps(repo, only_operators=only, limit=getattr(args, "limit", 20) or 20)
    print(json.dumps({"gaps": gaps, "count": len(gaps)}, indent=2, ensure_ascii=False))
    return 0


def cmd_eval_run(args):
    """Run configured custom_evaluators and record numeric metrics + deltas."""
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    cfg = config.load_config(repo)
    evaluators = cfg.get("custom_evaluators") or []
    if not evaluators:
        return commands.emit_result(
            args, True,
            "[SKIP] No custom_evaluators configured in .autopilot/config.json.",
            data={"metrics": {}, "deltas": {}, "warnings": []},
        )
    metrics, warnings = plugins.run_custom_evaluators(repo, evaluators)
    for warn in warnings:
        print("[WARN] {}".format(warn), file=sys.stderr)
    deltas = {}
    if getattr(args, "dry_run", False):
        print("[DRY-RUN] Would record eval metrics: {}".format(metrics), file=sys.stderr)
        return 0
    with io.run_lock(repo):
        st = state.load_state(repo)
        history = st.setdefault("eval_metrics", [])
        prev = history[-1].get("metrics") if history and isinstance(history[-1], dict) else {}
        for key, value in metrics.items():
            if key in (prev or {}):
                deltas[key] = round(value - float(prev[key]), 4)
        entry = {
            "at": io.now_iso(),
            "round": st.get("round_seq", 0),
            "metrics": metrics,
            "deltas": deltas,
        }
        history.append(entry)
        if len(history) > io.EVAL_HISTORY_LIMIT:
            del history[: len(history) - io.EVAL_HISTORY_LIMIT]
        state.save_state(repo, st)
        io.append_log(repo, "eval-run", "success", metrics=metrics, deltas=deltas, warnings=len(warnings))
    return commands.emit_result(
        args, True,
        "[OK] Eval metrics recorded ({} metric(s)).".format(len(metrics)),
        data={"metrics": metrics, "deltas": deltas, "warnings": warnings},
    )


def archive_completed_locked(repo, st, dry_run=False):
    """Archive completed/blocked candidates assuming caller already holds run_lock."""
    backlog = state.load_backlog(repo)
    all_candidates = backlog.get("candidates") or []
    to_archive = [c for c in all_candidates if c.get("status") in ("completed", "blocked")]
    keep = [c for c in all_candidates if c.get("status") not in ("completed", "blocked")]
    if not to_archive:
        return 0, len(keep), None
    stamp = io.now_iso().replace(":", "-").replace(".", "-")
    archive_path = repo / io.AUTOPILOT_DIR / io.ARCHIVE_DIRNAME / "backlog-{}-{}.json".format(
        st.get("run_id") or "run", stamp
    )
    if dry_run:
        return len(to_archive), len(keep), str(archive_path)
    io.save_json(archive_path, {"run_id": st.get("run_id"), "archived_at": io.now_iso(), "candidates": to_archive})
    backlog["candidates"] = keep
    backlog["archived_count"] = int(backlog.get("archived_count") or 0) + len(to_archive)
    state.save_backlog(repo, backlog)
    io.append_log(
        repo, "backlog-archive", "success",
        archived=len(to_archive), remaining=len(keep), archive=str(archive_path.name),
    )
    return len(to_archive), len(keep), str(archive_path)


def cmd_backlog_archive(args):
    """Archive completed/blocked candidates out of backlog.json into
    .autopilot/archive/backlog-<run_id>-<ts>.json so long-lived repos stay fast
    while type stats remain preserved via an archived summary baseline."""
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    with io.run_lock(repo):
        st = state.load_state(repo)
        dry_run = bool(getattr(args, "dry_run", False))
        archived, remaining, archive_path = archive_completed_locked(repo, st, dry_run=dry_run)
        if archived == 0:
            return commands.emit_result(
                args, True, "[SKIP] No completed or blocked candidates to archive.",
                data={"archived": 0, "remaining": remaining},
            )
        if dry_run:
            print(
                "[DRY-RUN] Would archive {} candidate(s) to {} and keep {}.".format(
                    archived, archive_path, remaining
                ),
                file=sys.stderr,
            )
            return 0
    return commands.emit_result(
        args, True,
        "[OK] Archived {} candidate(s) to {}; {} active candidate(s) remain.".format(
            archived, archive_path, remaining
        ),
        data={"archived": archived, "remaining": remaining, "archive_path": archive_path},
    )


def cmd_round_start(args):
    """One-shot atomic round opener: runs round-prep checks, selects the
    scheduler's recommended batch automatically, and invokes begin-round so
    loops stop forgetting begin-round between prep and implementation."""
    repo = Path(args.repo).resolve()
    refused = commands._require_initialized(args, repo)
    if refused is not None:
        return refused
    from . import check_view
    payload = check_view.build_check_payload(repo)
    ctx = payload.pop("_ctx", None) or {}
    if not payload.get("continue"):
        return commands.emit_result(
            args, False,
            "[ERROR] Cannot start round: {}.".format(payload.get("stop_reason") or "stopped"),
            data={"stop_reason": payload.get("stop_reason"), "action_hint": payload.get("action_hint")},
        )
    st = ctx.get("st") or state.load_state(repo)
    if st.get("current_round") is not None:
        return commands.emit_result(
            args, False,
            "[ERROR] A round is already open (round {}). Complete, block, or cancel it first.".format(
                (st.get("current_round") or {}).get("round")
            ),
        )
    explicit_cids = list(getattr(args, "candidate_id", None) or [])
    if explicit_cids:
        candidate_ids = explicit_cids
    else:
        selected = ctx.get("selected_entries") or []
        candidate_ids = [e["id"] for e in selected if e.get("id")]
    mode = getattr(args, "mode", None) or "implement"
    if not candidate_ids and mode == "implement" and not getattr(args, "allow_empty", False):
        hint = payload.get("action_hint")
        return commands.emit_result(
            args, False,
            "[ERROR] No candidates selected (action_hint={}). Run `mine --apply` or Deep Expansion first, "
            "or pass --allow-empty / --mode user-walk|spike|simplify.".format(hint),
            data={"action_hint": hint, "selected_empty_reason": payload.get("selected_empty_reason")},
        )
    title = getattr(args, "title", None)
    if not title:
        if explicit_cids:
            title = None  # Let begin-round inherit from the first explicit candidate.
        elif ctx.get("selected_entries"):
            title = (ctx.get("selected_entries") or [{}])[0].get("title") or "Round batch"
        else:
            title = "{} round".format(mode)
    reason = getattr(args, "reason", None)
    if not reason and not explicit_cids:
        reason = "Auto-opened by round-start (mode={}).".format(mode)

    class _NS(object):
        pass

    ns = _NS()
    ns.repo = str(repo)
    ns.title = title
    ns.reason = reason
    ns.candidate_id = candidate_ids or None
    ns.override_reason = getattr(args, "override_reason", None)
    ns.mode = mode
    ns.hypothesis = getattr(args, "hypothesis", None)
    ns.falsify_by = getattr(args, "falsify_by", None)
    ns.json = getattr(args, "json", False)
    ns.dry_run = getattr(args, "dry_run", False)
    return commands.cmd_begin_round(ns)
