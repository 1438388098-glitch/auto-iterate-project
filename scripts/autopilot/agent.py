"""Runtime agent detection and adaptation (opencode / claude-code / codex / generic)."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import io

AGENT_OVERRIDE_ENV = "AUTOPILOT_AGENT"

# Env vars that uniquely identify a runtime. An empty value counts as unset
# (`VAR= cmd` in a shell exports the name with ""), keeping accidental exports
# from hijacking detection.
AGENT_ENV_SIGNALS = [
    ("antigravity", ("ANTIGRAVITY", "ANTIGRAVITY_AGENT", "AGY_SESSION", "AGY_ACCOUNT")),
    ("opencode", ("OPENCODE",)),
    # CLAUDECODE（无下划线）是 Claude Code 实际注入的环境变量名；
    # CLAUDE_CODE_ENTRYPOINT 是其官方文档列出的入口标记。
    ("claude-code", ("CLAUDE_CODE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")),
    ("codex", ("CODEX",)),
]

# Global/cwd config markers that identify a runtime when env vars are absent.
# Checked in the target repo first, then the agent home directory.
AGENT_MARKER_FILES = [
    ("opencode", ("opencode.json",)),
    ("claude-code", ("CLAUDE.md",)),
    ("codex", ("AGENTS.md",)),
]

AGENT_PROFILES = {
    "antigravity": {
        "label": "Antigravity",
        "default_shell": "powershell" if os.name == "nt" else "bash",
        "skill_dir": ".agents/skills",
        "project_marker": "AGENTS.md",
        "agent_config": "~/.gemini/antigravity",
    },
    "opencode": {
        "label": "OpenCode",
        "default_shell": "powershell" if os.name == "nt" else "bash",
        "skill_dir": ".config/opencode/skills",
        "project_marker": "opencode.json",
        "agent_config": "opencode.json",
    },
    "claude-code": {
        "label": "Claude Code",
        "default_shell": "bash",
        "skill_dir": ".claude/skills",
        "project_marker": "CLAUDE.md",
        "agent_config": ".claude/settings.json",
    },
    "codex": {
        "label": "Codex",
        "default_shell": "bash",
        "skill_dir": ".codex/skills",
        "project_marker": "AGENTS.md",
        "agent_config": "~/.codex/config.toml",  # AGENTS.md 只承载指令，配置在 config.toml
    },
    "generic": {
        "label": "Generic agent",
        "default_shell": "powershell" if os.name == "nt" else "bash",
        "skill_dir": ".agents/skills",
        "project_marker": "AGENTS.md",
        "agent_config": "AGENTS.md",
    },
}

KNOWN_AGENTS = ("antigravity", "opencode", "claude-code", "codex", "generic")


def _env_var_present(name):
    return name in os.environ and os.environ.get(name) != ""


def detect_agent(cwd=None, home=None):
    """Detect the runtime agent from env vars, then cwd markers, then home markers.
    Returns (agent, detected_by) where agent is one of KNOWN_AGENTS."""
    cwd = Path(cwd) if cwd else Path.cwd()
    home = Path(home) if home else io.home_dir()

    override = os.environ.get(AGENT_OVERRIDE_ENV, "")
    if override:
        if override not in KNOWN_AGENTS:
            print(
                "[WARN] {}='{}' is not one of {}; falling back to generic. "
                "Fix the value or unset the variable.".format(
                    AGENT_OVERRIDE_ENV, override, "|".join(sorted(KNOWN_AGENTS))
                ),
                file=sys.stderr,
            )
            override = "generic"
        return override, "override:{}".format(AGENT_OVERRIDE_ENV)

    for agent, vars_ in AGENT_ENV_SIGNALS:
        for name in vars_:
            if _env_var_present(name):
                return agent, "env:{}".format(name)

    # cwd project markers beat home markers (a project is usually configured for one agent)
    for agent, names in AGENT_MARKER_FILES:
        for name in names:
            if (cwd / name).exists():
                return agent, "cwd:{}".format(name)
            if (cwd / ".opencode" / name).exists() and agent == "opencode":
                return agent, "cwd:.opencode/{}".format(name)

    for agent, names in AGENT_MARKER_FILES:
        for name in names:
            marker = home / name
            if marker.exists() or (home / ("." + name)).exists():
                return agent, "home:{}".format(name)
            # 规范家目录（wave14 candidate-426）：真实安装写的是
            # ~/.claude/CLAUDE.md、~/.codex/AGENTS.md、~/.config/opencode/...
            # ——dot 前缀拼名（~/.CLAUDE.md）没有工具会写，实测致真装机
            # 降级 generic/fallback。
            canonical = {
                "claude-code": home / ".claude" / name,
                "codex": home / ".codex" / name,
                "opencode": home / ".config" / "opencode" / name,
            }.get(agent)
            if canonical and canonical.exists():
                return agent, "home:{}".format(canonical.name)

    return "generic", "fallback"


_PY_VERSION_RE = re.compile(rb"Python\s+(\d+)\.(\d+)")
MIN_PYTHON_VERSION = (3, 8)


def detect_python():
    """Return the first python launcher that actually runs (-V), trying the
    SKILL.md fallback order python -> python3 -> py. Prefers Python >= 3.8
    (matching CI/README support line), falling back to an older Python 3 only
    if no 3.8+ launcher is available. Falls back to "python" when nothing can
    be probed."""
    older_py3 = None
    for candidate in ("python", "python3", "py"):
        resolved = shutil.which(candidate)
        if not resolved:
            continue
        try:
            # Pass the resolved path: on Windows CreateProcess searches the
            # calling executable's directory before PATH, so a bare "python"
            # would probe sys.executable instead of the PATH launcher.
            probe = subprocess.run(
                [resolved, "-V"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode != 0:
            continue
        version_text = (probe.stdout or b"") + (probe.stderr or b"")
        match = _PY_VERSION_RE.search(version_text)
        if not match:
            continue
        version = (int(match.group(1)), int(match.group(2)))
        if version >= MIN_PYTHON_VERSION:
            return candidate
        if version[0] == 3 and older_py3 is None:
            older_py3 = candidate
    return older_py3 or "python"


def detect_shell(default):
    """The os.name-based profile guess misreports Git Bash sessions on Windows
    as powershell, and "use the detected style" then yields commands the
    running shell cannot execute. MSYSTEM (MINGW64/...) and a bash SHELL are
    unambiguous Git Bash signals; anything else keeps the profile default."""
    if os.name == "nt":
        if os.environ.get("MSYSTEM"):
            return "bash"
        if "bash" in os.environ.get("SHELL", "").lower():
            return "bash"
    return default


def agent_profile(agent):
    return AGENT_PROFILES.get(agent, AGENT_PROFILES["generic"])


def skill_root():
    """Directory of the installed skill (the one holding SKILL.md). This file
    lives at <skill_root>/scripts/autopilot/agent.py, so the root is exactly
    three levels up — a home-relative guess pointed at the skills PARENT
    directory, and paths built from it did not exist."""
    return Path(__file__).resolve().parents[2]


def cmd_detect_agent(args):
    agent, detected_by = detect_agent(cwd=Path(args.repo).resolve(), home=args.home)
    profile = agent_profile(agent)
    python_cmd = detect_python()
    shell = detect_shell(profile["default_shell"])
    payload = {
        "agent": agent,
        "label": profile["label"],
        "detected_by": detected_by,
        "shell": shell,
        "python_cmd": python_cmd,
        # SKILL_DIR stays an explicit override; otherwise report where this
        # skill is actually installed (derived from the package location),
        # regardless of the --home detection override.
        "skill_dir": os.environ.get("SKILL_DIR") or str(skill_root()),
        "project_marker": profile["project_marker"],
        "agent_config": profile["agent_config"],
        "adaptation": {
            "use_python": python_cmd,
            "shell_syntax": shell,
            "command_style": "powershell" if shell == "powershell" else "bash",
        },
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0
