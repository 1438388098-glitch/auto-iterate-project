"""Capability graph and 8 orthogonal expansion operators (1.17 leaf module).

Tracks what a project *can do* for a user (rather than only which files exist)
and mechanically highlights missing capability dimensions: batch, resume,
configurable, preview-undo, export-viz, error-recovery, observability, compose.
"""

import os
import sys
from pathlib import Path

from . import io

EXPANSION_OPERATORS = (
    ("batch", "Support multiple items/inputs in one invocation instead of one-by-one."),
    ("resume", "Support checkpoint/resume or idempotent re-run after interruption."),
    ("configurable", "Expose hardcoded assumptions as validated config/flags with sane defaults."),
    ("preview-undo", "Add dry-run/preview or safe rollback/undo before irreversible changes."),
    ("export-viz", "Export structured output (JSON/Markdown/report) or concise visualization."),
    ("error-recovery", "Explain failure causes with a concrete copy-paste recovery command."),
    ("observability", "Emit counters, delta stats, timings, or structured audit events."),
    ("compose", "Wire this capability to another entry point or downstream workflow."),
)

OPERATOR_KEYS = tuple(k for k, _ in EXPANSION_OPERATORS)


def capabilities_path_for(repo):
    return Path(repo) / io.AUTOPILOT_DIR / io.CAPABILITIES_FILENAME


def default_capabilities():
    return {"next_id": 1, "capabilities": []}


def load_capabilities(repo):
    data = io.load_json(capabilities_path_for(repo), default_capabilities())
    if not isinstance(data, dict) or not isinstance(data.get("capabilities"), list):
        print(
            "[ERROR] Invalid .autopilot/capabilities.json: must be an object with a 'capabilities' array.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return data


def save_capabilities(repo, data):
    path = capabilities_path_for(repo)
    if path.exists():
        tmp = path.with_name(path.name + ".tmp-bak")
        backup = path.with_suffix(path.suffix + ".bak")
        try:
            tmp.write_bytes(path.read_bytes())
            os.replace(str(tmp), str(backup))
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
    io.save_json(path, data)


def mint_capability_id(data):
    used = {c.get("id") for c in data.get("capabilities") or [] if isinstance(c, dict)}
    next_id = data.get("next_id")
    if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
        next_id = 1
    while "cap-{:03d}".format(next_id) in used:
        next_id += 1
    data["next_id"] = next_id + 1
    return "cap-{:03d}".format(next_id)


def add_capability(repo, name, entry="", domain="core", maturity=2,
                   operators_covered=None, tags=None, connected_to=None):
    maturity = int(maturity)
    if maturity < 1 or maturity > 4:
        raise ValueError("maturity must be 1-4")
    covered = [op.strip() for op in (operators_covered or []) if op.strip()]
    unknown = [op for op in covered if op not in OPERATOR_KEYS]
    if unknown:
        raise ValueError("unknown operators: {} (valid: {})".format(
            ", ".join(unknown), ", ".join(OPERATOR_KEYS)
        ))
    data = load_capabilities(repo)
    norm = str(name).strip().lower()
    for existing in data["capabilities"]:
        if isinstance(existing, dict) and str(existing.get("name") or "").strip().lower() == norm:
            # Update in place when re-declared to keep the graph clean.
            if entry:
                existing["entry"] = str(entry).strip()[:200]
            if domain:
                existing["domain"] = str(domain).strip()[:80]
            existing["maturity"] = maturity
            if covered:
                existing["operators_covered"] = sorted(set((existing.get("operators_covered") or []) + covered))
            if tags:
                existing["tags"] = sorted(set((existing.get("tags") or []) + [t.strip() for t in tags if t.strip()]))
            if connected_to:
                existing["connected_to"] = sorted(set((existing.get("connected_to") or []) + [c.strip() for c in connected_to if c.strip()]))
            existing["updated_at"] = io.now_iso()
            save_capabilities(repo, data)
            return existing, False
    item = {
        "id": mint_capability_id(data),
        "name": str(name).strip()[:160],
        "entry": str(entry or "").strip()[:200],
        "domain": str(domain or "core").strip()[:80],
        "maturity": maturity,
        "operators_covered": sorted(set(covered)),
        "tags": sorted(set(t.strip() for t in (tags or []) if t.strip())),
        "connected_to": sorted(set(c.strip() for c in (connected_to or []) if c.strip())),
        "created_at": io.now_iso(),
        "updated_at": io.now_iso(),
    }
    data["capabilities"].append(item)
    save_capabilities(repo, data)
    return item, True


def capability_gaps(repo, only_operators=None, limit=20):
    """Mechanically list uncovered expansion operators for each capability."""
    data = load_capabilities(repo)
    operators = [
        (key, desc) for key, desc in EXPANSION_OPERATORS
        if not only_operators or key in only_operators
    ]
    gaps = []
    for cap in data.get("capabilities") or []:
        if not isinstance(cap, dict):
            continue
        covered = set(cap.get("operators_covered") or [])
        for op_key, op_desc in operators:
            if op_key in covered:
                continue
            gaps.append({
                "capability_id": cap.get("id"),
                "capability": cap.get("name"),
                "domain": cap.get("domain") or "core",
                "maturity": cap.get("maturity") or 1,
                "operator": op_key,
                "question": "For `{}` ({}): {}".format(cap.get("name"), cap.get("entry") or cap.get("domain") or "core", op_desc),
            })
            if len(gaps) >= limit:
                return gaps
    return gaps
