"""Pluggable custom scanners and numeric evaluators (1.17 leaf module).

Contract:
- Commands are parsed via shlex.split and executed with shell=False (no shell
  injection surface).
- Custom scanners print either a JSON array of finding objects or JSON Lines
  (one finding object per line): {"title": ..., "reason": ..., "evidence": ...,
  "type": ..., "value": 1-5, "effort": 1-5, "risk": 1-5, "file": ..., "line": ...}.
- Custom evaluators print one JSON object mapping metric names to finite numbers:
  {"coverage": 82.4, "p95_ms": 14.2}.
"""

import json
import math
import shlex
import subprocess
import sys

from . import io

SCANNER_TIMEOUT = 30
EVALUATOR_TIMEOUT = 60
VALID_TYPES = ("bugfix", "feature", "refactor", "perf", "test", "docs")


def _split_cmd(command):
    try:
        tokens = shlex.split(str(command or ""), posix=(io.os.name != "nt"))
    except ValueError:
        return []
    return [t.strip('"') if io.os.name == "nt" and len(t) >= 2 and t[0] == '"' and t[-1] == '"' else t for t in tokens]


def _clamp_int(value, default, lo=1, hi=5):
    try:
        if isinstance(value, bool):
            return default
        num = int(value)
        return max(lo, min(hi, num))
    except (TypeError, ValueError):
        return default


def _normalize_plugin_finding(raw, source_cmd):
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()
    if not title:
        return None
    ftype = str(raw.get("type") or raw.get("suggested_type") or "feature").strip().lower()
    if ftype not in VALID_TYPES:
        ftype = "feature"
    evidence = str(raw.get("evidence") or source_cmd).strip()
    file_ = raw.get("file")
    line = raw.get("line")
    if isinstance(line, bool) or not isinstance(line, int):
        line = None
    return {
        "kind": "plugin",
        "title": title[:200],
        "reason": str(raw.get("reason") or "Reported by custom scanner.").strip()[:500],
        "evidence": evidence[:500],
        "file": str(file_) if file_ else None,
        "line": line,
        "suggested_type": ftype,
        "value": _clamp_int(raw.get("value"), 3),
        "effort": _clamp_int(raw.get("effort"), 3),
        "risk": _clamp_int(raw.get("risk"), 1),
    }


def _parse_findings_output(stdout, source_cmd):
    text = (stdout or "").strip()
    if not text:
        return []
    items = []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict):
            items = [parsed]
    except ValueError:
        for line in text.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
            except ValueError:
                continue
    out = []
    for raw in items:
        normalized = _normalize_plugin_finding(raw, source_cmd)
        if normalized is not None:
            out.append(normalized)
    return out


def run_custom_scanners(repo, commands, limit=20, timeout=SCANNER_TIMEOUT):
    """Run configured custom scanner commands safely (shell=False). Returns
    (findings, warnings)."""
    findings = []
    warnings = []
    for cmd in commands or []:
        argv = _split_cmd(cmd)
        if not argv:
            warnings.append("skipped empty/unparseable custom scanner: {}".format(cmd))
            continue
        try:
            proc = subprocess.run(
                argv,
                cwd=str(repo),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=io.no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            warnings.append("custom scanner failed ({}): {}".format(cmd, exc))
            continue
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:120]
            warnings.append("custom scanner exited {} ({}): {}".format(proc.returncode, cmd, detail))
            continue
        got = _parse_findings_output(proc.stdout, cmd)
        if limit and limit > 0:
            got = got[:limit]
        findings.extend(got)
    return findings, warnings


def run_custom_evaluators(repo, commands, timeout=EVALUATOR_TIMEOUT):
    """Run configured numeric evaluator commands safely (shell=False). Returns
    (metrics_dict, warnings). Only finite numeric values are accepted."""
    metrics = {}
    warnings = []
    for cmd in commands or []:
        argv = _split_cmd(cmd)
        if not argv:
            warnings.append("skipped empty/unparseable evaluator: {}".format(cmd))
            continue
        try:
            proc = subprocess.run(
                argv,
                cwd=str(repo),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=io.no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            warnings.append("evaluator failed ({}): {}".format(cmd, exc))
            continue
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:120]
            warnings.append("evaluator exited {} ({}): {}".format(proc.returncode, cmd, detail))
            continue
        text = (proc.stdout or "").strip()
        parsed = None
        try:
            parsed = json.loads(text)
        except ValueError:
            # Fallback: try last JSON line (evaluators may emit diagnostic lines).
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        parsed = json.loads(line)
                        break
                    except ValueError:
                        continue
        if not isinstance(parsed, dict):
            warnings.append("evaluator did not emit a JSON object: {}".format(cmd))
            continue
        for key, value in parsed.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            if not math.isfinite(float(value)):
                continue
            metrics[str(key)] = round(float(value), 4)
    return metrics, warnings
