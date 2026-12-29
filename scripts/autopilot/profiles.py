"""Domain profiles for cross-project extensibility (1.17 leaf module).

Zero sibling imports: maps repository signals onto a domain profile carrying
tailored audit lenses, generative lenses, verify/smoke hints, and capability
operators so auto-iterate-project adapts cleanly beyond Python CLI repos.
"""

import json
from pathlib import Path

WEB_GAME_DEPS = ("pixi.js", "phaser", "three", "@babylonjs/core", "babylonjs", "kaplay", "kaboom", "excalibur")

PROFILE_NAMES = (
    "auto",
    "python-pkg",
    "node-web",
    "rust-cli",
    "go-service",
    "game-project",
    "data-ml",
    "docs-content",
    "generic",
)

PROFILES = {
    "python-pkg": {
        "label": "Python Package / CLI",
        "audit_lenses": ("tests", "api-design", "packaging", "config", "observability", "dead-code"),
        "generative_lenses": ("user-journey", "composition", "friction-to-default", "failure-ux", "inversion-deletion", "adjacent-possible"),
        "verify_hints": ("pytest", "python -m compileall -q ."),
        "capability_hints": ("batch", "configurable", "preview-undo", "error-recovery", "export-viz"),
        "skill_hints": ("requesting-code-review", "test-driven-development"),
    },
    "node-web": {
        "label": "Node / Web Frontend & App",
        "audit_lenses": ("tests", "security", "performance", "ux-copy", "i18n", "api-design"),
        "generative_lenses": ("user-journey", "friction-to-default", "failure-ux", "boundary-push", "benchmark-gap", "composition"),
        "verify_hints": ("npm test", "npm run lint"),
        "capability_hints": ("preview-undo", "error-recovery", "export-viz", "observability", "configurable"),
        "skill_hints": ("frontend-design", "a11y-debugging", "debug-optimize-lcp"),
    },
    "rust-cli": {
        "label": "Rust CLI / Library",
        "audit_lenses": ("tests", "performance", "concurrency", "api-design", "packaging", "security"),
        "generative_lenses": ("user-journey", "boundary-push", "failure-ux", "friction-to-default", "inversion-deletion", "adjacent-possible"),
        "verify_hints": ("cargo test", "cargo check"),
        "capability_hints": ("batch", "resume", "configurable", "error-recovery", "observability"),
        "skill_hints": ("requesting-code-review",),
    },
    "go-service": {
        "label": "Go Service / Tool",
        "audit_lenses": ("tests", "concurrency", "observability", "security", "performance", "cross-cutting"),
        "generative_lenses": ("failure-ux", "boundary-push", "composition", "friction-to-default", "adjacent-possible", "inversion-deletion"),
        "verify_hints": ("go test ./...", "go vet ./..."),
        "capability_hints": ("resume", "observability", "error-recovery", "configurable", "batch"),
        "skill_hints": ("requesting-code-review",),
    },
    "game-project": {
        "label": "Game Project (Godot / Unity / Web Game)",
        "audit_lenses": ("performance", "architecture", "ux-copy", "data-integrity", "tests", "packaging"),
        "generative_lenses": ("user-journey", "boundary-push", "benchmark-gap", "composition", "failure-ux", "adjacent-possible"),
        "verify_hints": (),
        "capability_hints": ("preview-undo", "configurable", "observability", "export-viz", "compose"),
        "skill_hints": ("game-balance-lab", "game-ux-audit", "level-design-master"),
    },
    "data-ml": {
        "label": "Data Pipeline / ML Experiment",
        "audit_lenses": ("data-integrity", "performance", "observability", "tests", "config", "dependency-graph"),
        "generative_lenses": ("boundary-push", "composition", "friction-to-default", "failure-ux", "benchmark-gap", "inversion-deletion"),
        "verify_hints": ("pytest",),
        "capability_hints": ("resume", "batch", "export-viz", "observability", "configurable"),
        "skill_hints": ("systematic-debugging",),
    },
    "docs-content": {
        "label": "Documentation / Knowledge Base",
        "audit_lenses": ("docs", "ux-copy", "i18n", "config", "dead-code", "cross-cutting"),
        "generative_lenses": ("user-journey", "friction-to-default", "inversion-deletion", "composition", "benchmark-gap", "adjacent-possible"),
        "verify_hints": (),
        "capability_hints": ("export-viz", "compose", "configurable", "error-recovery"),
        "skill_hints": (),
    },
    "generic": {
        "label": "Generic Git Repository",
        "audit_lenses": ("architecture", "tests", "docs", "dead-code", "security", "observability"),
        "generative_lenses": ("user-journey", "composition", "inversion-deletion", "friction-to-default", "boundary-push", "failure-ux"),
        "verify_hints": (),
        "capability_hints": ("batch", "resume", "configurable", "preview-undo", "export-viz", "error-recovery", "observability", "compose"),
        "skill_hints": (),
    },
}


def _has_ml_signal(root):
    for name in ("pyproject.toml", "requirements.txt", "environment.yml"):
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if any(tok in text for tok in ("torch", "tensorflow", "scikit-learn", "sklearn", "xgboost", "transformers", "mlflow", "duckdb")):
            return True
    if any(root.glob("*.ipynb")) or (root / "notebooks").is_dir():
        return True
    return False


def _read_package_json(root):
    pkg = root / "package.json"
    if not pkg.is_file():
        return None
    try:
        data = json.loads(pkg.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except (ValueError, OSError):
        return None


def _real_npm_verify_hints(pkg):
    scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
    if not isinstance(scripts, dict):
        return []
    hints = []
    for name in ("verify", "test", "typecheck", "lint", "build"):
        if name in scripts:
            hints.append("npm run {}".format(name) if name != "test" else "npm test")
    return hints[:3]


def detect_profile(repo):
    """Return (profile_name, reason) from lightweight repo-root signals."""
    root = Path(repo)
    if (root / "project.godot").exists() or (root / "Assets").is_dir() and (root / "ProjectSettings").is_dir():
        return "game-project", "game engine project descriptor detected"
    if (root / "Cargo.toml").exists():
        return "rust-cli", "Cargo.toml detected"
    if (root / "go.mod").exists():
        return "go-service", "go.mod detected"
    pkg = _read_package_json(root)
    if pkg is not None:
        deps = {}
        for section in ("dependencies", "devDependencies"):
            block = pkg.get(section)
            if isinstance(block, dict):
                deps.update(block)
        matched_game = sorted(dep for dep in WEB_GAME_DEPS if dep in deps)
        if matched_game:
            return "game-project", "web game engine dependency detected ({})".format(", ".join(matched_game))
        return "node-web", "package.json detected"
    if _has_ml_signal(root):
        return "data-ml", "ML/notebook signals detected"
    has_py = any(
        (root / name).exists()
        for name in ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini")
    )
    if has_py:
        return "python-pkg", "Python packaging/config file detected"
    try:
        py_files = list(root.glob("*.py")) + list((root / "scripts").glob("*.py") if (root / "scripts").is_dir() else [])
    except OSError:
        py_files = []
    if py_files:
        return "python-pkg", "Python source files detected"
    try:
        md_files = list(root.glob("*.md")) + (list((root / "docs").glob("*.md")) if (root / "docs").is_dir() else [])
    except OSError:
        md_files = []
    if md_files:
        return "docs-content", "markdown documentation without code manifests"
    return "generic", "no specialized repository manifest detected"


def resolve_profile(repo, configured="auto"):
    """Resolve configured profile ('auto' or explicit name) into full dict."""
    if not configured or configured == "auto":
        name, reason = detect_profile(repo)
    elif configured in PROFILES:
        name, reason = configured, "configured explicitly"
    else:
        name, reason = detect_profile(repo)
        reason = "unknown configured profile {!r}; fallback: {}".format(configured, reason)
    spec = dict(PROFILES[name])
    spec["name"] = name
    spec["reason"] = reason
    spec["audit_lenses"] = list(spec["audit_lenses"])
    spec["generative_lenses"] = list(spec["generative_lenses"])
    pkg = _read_package_json(Path(repo))
    npm_hints = _real_npm_verify_hints(pkg) if pkg is not None else []
    spec["verify_hints"] = npm_hints if npm_hints else list(spec["verify_hints"])
    spec["capability_hints"] = list(spec["capability_hints"])
    spec["skill_hints"] = list(spec["skill_hints"])
    return spec
