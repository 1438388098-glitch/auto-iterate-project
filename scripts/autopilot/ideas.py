"""Creative idea pool, falsification cemetery, dormant triggers, and A x B recombination.

Lives in `.autopilot/ideas.json` (atomic writes with single-generation .bak) so
failed spikes and deferred wild ideas turn into reusable memory instead of
vanishing into terminal seeds or being reinvented ten rounds later.
"""

import re
import sys
from pathlib import Path

from . import io, profiles

IDEA_STATUSES = ("open", "dormant", "killed", "promoted")
IDEA_LANES = ("exploit", "growth", "explore")


def ideas_path_for(repo):
    return Path(repo) / io.AUTOPILOT_DIR / io.IDEAS_FILENAME


def default_ideas():
    return {"next_id": 1, "ideas": []}


def load_ideas(repo):
    data = io.load_json(ideas_path_for(repo), default_ideas())
    if not isinstance(data, dict) or not isinstance(data.get("ideas"), list):
        print(
            "[ERROR] Invalid .autopilot/ideas.json: must be an object with an 'ideas' array.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return data


def save_ideas(repo, data):
    path = ideas_path_for(repo)
    if path.exists():
        tmp = path.with_name(path.name + ".tmp-bak")
        backup = path.with_suffix(path.suffix + ".bak")
        try:
            tmp.write_bytes(path.read_bytes())
            import os
            os.replace(str(tmp), str(backup))
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
    io.save_json(path, data)


def mint_idea_id(data):
    used = {item.get("id") for item in data.get("ideas") or [] if isinstance(item, dict)}
    next_id = data.get("next_id")
    if not isinstance(next_id, int) or isinstance(next_id, bool) or next_id < 1:
        next_id = 1
    while "idea-{:03d}".format(next_id) in used:
        next_id += 1
    data["next_id"] = next_id + 1
    return "idea-{:03d}".format(next_id)


def _norm_title(title):
    return re.sub(r"\s+", " ", (title or "").strip()).lower()


def add_idea(repo, title, why="", falsify_by="", rollback_cost="low",
             lane="explore", status="open", revisit_when="", tags=None,
             source="manual", outcome_notes=""):
    """Append an idea card (deduped by normalized title when open/killed).
    Returns (entry, created_bool)."""
    if status not in IDEA_STATUSES:
        raise ValueError("status must be one of: {}".format(", ".join(IDEA_STATUSES)))
    if lane not in IDEA_LANES:
        raise ValueError("lane must be one of: {}".format(", ".join(IDEA_LANES)))
    data = load_ideas(repo)
    norm = _norm_title(title)
    for existing in data["ideas"]:
        if isinstance(existing, dict) and _norm_title(existing.get("title")) == norm:
            if existing.get("status") == status:
                return existing, False
    entry = {
        "id": mint_idea_id(data),
        "title": str(title).strip()[:200],
        "why": str(why or "").strip()[:500],
        "falsify_by": str(falsify_by or "").strip()[:300],
        "rollback_cost": str(rollback_cost or "low").strip()[:100],
        "lane": lane,
        "status": status,
        "revisit_when": str(revisit_when or "").strip()[:200],
        "tags": [str(t).strip() for t in (tags or []) if str(t).strip()][:10],
        "source": str(source or "manual")[:80],
        "outcome_notes": str(outcome_notes or "").strip()[:500],
        "created_at": io.now_iso(),
        "updated_at": io.now_iso(),
    }
    data["ideas"].append(entry)
    if len(data["ideas"]) > io.IDEAS_LIMIT:
        # Trim oldest killed/promoted entries first; keep open/dormant alive.
        keep = [i for i in data["ideas"] if i.get("status") in ("open", "dormant")]
        done = [i for i in data["ideas"] if i.get("status") not in ("open", "dormant")]
        overflow = len(data["ideas"]) - io.IDEAS_LIMIT
        if overflow > 0:
            done = done[overflow:]
        combined = keep + done
        if len(combined) > io.IDEAS_LIMIT:
            combined = combined[-io.IDEAS_LIMIT:]
        data["ideas"] = combined
    save_ideas(repo, data)
    return entry, True


def resolve_idea(repo, idea_id, status, reason="", revisit_when=None):
    if status not in IDEA_STATUSES:
        raise ValueError("status must be one of: {}".format(", ".join(IDEA_STATUSES)))
    data = load_ideas(repo)
    for item in data["ideas"]:
        if isinstance(item, dict) and item.get("id") == idea_id:
            item["status"] = status
            if reason:
                item["outcome_notes"] = str(reason).strip()[:500]
            if revisit_when is not None:
                item["revisit_when"] = str(revisit_when).strip()[:200]
            item["updated_at"] = io.now_iso()
            save_ideas(repo, data)
            return item
    return None


def _condition_met(expr, repo, st, cfg):
    """Evaluate lightweight dormant-idea trigger expressions:
      - completed>=N
      - pending<=N
      - has_file:<relative-path>
      - profile:<profile-name>
    Unknown free-text expressions never fire automatically (stay human/agent-checked)."""
    text = (expr or "").strip()
    if not text:
        return False
    m = re.match(r"^completed\s*>=\s*(\d+)$", text, re.I)
    if m:
        return int(st.get("completed_rounds") or 0) >= int(m.group(1))
    m = re.match(r"^rounds\s*>=\s*(\d+)$", text, re.I)
    if m:
        return int(st.get("round_seq") or 0) >= int(m.group(1))
    m = re.match(r"^has_file:(.+)$", text, re.I)
    if m:
        rel = m.group(1).strip()
        return bool(rel) and (Path(repo) / rel).exists()
    m = re.match(r"^profile:(.+)$", text, re.I)
    if m:
        target = m.group(1).strip().lower()
        active = profiles.resolve_profile(repo, (cfg or {}).get("profile", "auto"))["name"]
        return active.lower() == target
    return False


def due_dormant_ideas(repo, st, cfg):
    """Dormant ideas whose revisit_when trigger is now satisfied."""
    path = ideas_path_for(repo)
    if not path.exists():
        return []
    try:
        data = load_ideas(repo)
    except SystemExit:
        return []
    due = []
    for item in data.get("ideas") or []:
        if not isinstance(item, dict) or item.get("status") != "dormant":
            continue
        expr = item.get("revisit_when") or ""
        if expr and _condition_met(expr, repo, st, cfg):
            due.append({
                "id": item.get("id"),
                "title": item.get("title"),
                "revisit_when": expr,
            })
    return due


def ideas_summary(repo):
    path = ideas_path_for(repo)
    if not path.exists():
        return {"open": 0, "dormant": 0, "killed": 0, "promoted": 0, "total": 0}
    try:
        data = load_ideas(repo)
    except SystemExit:
        return {"open": 0, "dormant": 0, "killed": 0, "promoted": 0, "total": 0}
    counts = {"open": 0, "dormant": 0, "killed": 0, "promoted": 0}
    for item in data.get("ideas") or []:
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if status in counts:
            counts[status] += 1
    counts["total"] = sum(counts.values())
    return counts


def recombine_prompts(capabilities, backlog_candidates, limit=3):
    """Deterministic A x B recombination pairs from distinct domains/types.
    Returns structured prompt cards to seed Explorer rounds without inventing
    random noise."""
    items = []
    seen = set()
    for cap in capabilities or []:
        name = str(cap.get("name") or "").strip()
        domain = str(cap.get("domain") or "core").strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            items.append(("capability", domain, name))
    for cand in reversed(backlog_candidates or []):
        if cand.get("status") != "completed":
            continue
        ctype = str(cand.get("type") or "feature")
        if ctype not in ("feature", "perf", "refactor"):
            continue
        title = str(cand.get("title") or "").strip()
        if title and title.lower() not in seen:
            seen.add(title.lower())
            items.append(("completed", ctype, title[:60]))
        if len(items) >= 24:
            break
    if len(items) < 2:
        return []
    pairs = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            src_a, group_a, name_a = items[i]
            src_b, group_b, name_b = items[j]
            if group_a == group_b:
                continue
            pairs.append({
                "a": {"source": src_a, "group": group_a, "name": name_a},
                "b": {"source": src_b, "group": group_b, "name": name_b},
                "prompt": "What new workflow emerges if `{}` ({}) composes directly with `{}` ({})?".format(
                    name_a, group_a, name_b, group_b
                ),
                "falsify_hint": "Define one concrete user task that becomes shorter or possible only with this pairing.",
            })
            if len(pairs) >= max(1, int(limit or 3)):
                return pairs
    return pairs
