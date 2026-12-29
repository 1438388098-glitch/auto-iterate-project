#!/usr/bin/env python3
"""Unit + integration tests for autopilot_state.py (uses throwaway git repos)."""

import ast
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "autopilot_state.py"

# Direct import for pure-function adversarial tests (resolve_seed, scoring,
# selection): the package lives next to this file.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import autopilot  # noqa: E402
from autopilot import state as ap_state  # noqa: E402
from autopilot import io as ap_io  # noqa: E402
from autopilot import commands as commands_module  # noqa: E402
from autopilot import config as config_module  # noqa: E402
from autopilot.cli import build_parser  # noqa: E402
from autopilot.guard import path_allowed  # noqa: E402
from autopilot.secrets import SECRET_PATTERNS  # noqa: E402

import re  # noqa: E402


def _secret_hit(text):
    return any(re.search(pattern, text) for pattern in SECRET_PATTERNS)


class RunResult(object):
    """Minimal subprocess.CompletedProcess stand-in for in-process runs."""

    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.args = []


class AutopilotTestBase(unittest.TestCase):
    script = SCRIPT

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="autopilot-test-")
        self.repo = Path(self.tmp) / "repo"
        self.repo.mkdir()
        self.env = dict(os.environ)
        # Isolate from the developer's git environment: repo-local config only,
        # no inherited GIT_* plumbing, no global gpgsign/hooks interference.
        for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NAMESPACE",
                    "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
                    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE",
                    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_COMMITTER_DATE",
                    "GIT_CONFIG_COUNT"):
            self.env.pop(var, None)
        self.global_config = Path(self.tmp) / "global-gitconfig"
        self.global_config.write_text("", encoding="utf-8")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.global_config)
        self.env["GIT_CONFIG_SYSTEM"] = str(self.global_config)
        self.env["PYTHONIOENCODING"] = "utf-8"
        self.env["LC_ALL"] = "C"
        self.env["GIT_CEILING_DIRECTORIES"] = str(Path(self.tmp).parent).replace("\\", "/")
        self.git("init", "-q")
        # Repo-local identity written straight into .git/config: 3 fewer git
        # subprocesses per test (~250 tests) without changing behavior.
        (self.repo / ".git" / "config").write_text(
            "[user]\n\tname = Test User\n\temail = test@example.com\n"
            "[commit]\n\tgpgsign = false\n",
            encoding="utf-8",
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.repo)] + list(args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
        )

    def run_state(self, command, *args):
        """In-process invocation of the CLI. ~589 subprocess calls at ~0.33s
        interpreter startup each dominated the suite runtime; dispatching
        through build_parser keeps every call site unchanged. Real-subprocess
        behavior (exit codes through the entry point, UTF-8 stdio) stays
        covered by the explicit subprocess contract tests. self.env is applied
        to os.environ for the duration — in-process code would otherwise
        inherit the developer's git identity/global config."""
        parser = build_parser()
        old_env = {key: os.environ.get(key) for key in self.env}
        for key, value in self.env.items():
            os.environ[key] = value
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = StringIO()
        sys.stderr = StringIO()
        try:
            try:
                ns = parser.parse_args([command, "--repo", str(self.repo)] + list(args))
                code = ns.func(ns)
            except SystemExit as exc:
                code = exc.code
        finally:
            out, err = sys.stdout.getvalue(), sys.stderr.getvalue()
            sys.stdout, sys.stderr = old_out, old_err
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        if not isinstance(code, int):
            code = 0
        return RunResult(code, out, err)

    def read_json(self, name):
        return json.loads((self.repo / ".autopilot" / name).read_text(encoding="utf-8"))


class RepoTest(AutopilotTestBase):
    """A committed git repo with a stable branch name."""

    def setUp(self):
        super().setUp()
        (self.repo / "README.md").write_text("# Test\n", encoding="utf-8")
        self.git("add", "README.md")
        self.git("commit", "-q", "-m", "initial")
        # Read HEAD directly (ref: refs/heads/<name>) — no subprocess, and
        # independent of the git version's default-branch name.
        head = (self.repo / ".git" / "HEAD").read_text(encoding="utf-8").strip()
        self.initial_branch = head.split("/")[-1] if "/" in head else head

    def add_file(self, name="feature.py", content="x = 1\n"):
        (self.repo / name).write_text(content, encoding="utf-8")
        self.git("add", name)


class ScriptSmokeTests(unittest.TestCase):
    def test_script_compiles(self):
        py_compile.compile(str(SCRIPT), doraise=True)

    def test_smoke_flag_order_independent(self):
        """--smoke 可以放在 --jobs 之前（轮 1 实测：旧 dispatch 只看
        --jobs 之后的参数，--smoke --jobs 4 静默跑成全量 218 项 78s）。
        进程内注入桩验证路径选择，不拉真实 multiprocessing（pytest 捕获
        管道 + spawn 会死锁，已实测）。"""
        import test_autopilot_state as runner
        calls = {}

        def fake_smoke(jobs, subset=None):
            calls["smoke"] = (jobs, subset)
            return 0, []

        def fake_parallel(names, jobs_count):
            calls["parallel"] = (list(names or []), jobs_count)
            return 1

        orig_smoke, orig_parallel = runner._run_parallel_smoke, runner._run_parallel
        runner._run_parallel_smoke, runner._run_parallel = fake_smoke, fake_parallel
        try:
            self.assertEqual(runner.main(["--smoke", "--jobs", "4"]), 0)
            self.assertEqual(calls["smoke"], (4, None))
            self.assertEqual(runner.main(["--jobs", "4", "--smoke"]), 0)
            self.assertEqual(calls["smoke"], (4, None))
            self.assertEqual(runner.main(["--jobs", "4", "SomeTests"]), 1)
            self.assertEqual(calls["parallel"], (["SomeTests"], 4))
        finally:
            runner._run_parallel_smoke, runner._run_parallel = orig_smoke, orig_parallel


class InitTests(RepoTest):
    def test_init_creates_state_and_config(self):
        result = self.run_state("init")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.repo / ".autopilot" / "state.json").exists())
        self.assertTrue((self.repo / ".autopilot" / "config.json").exists())
        config = self.read_json("config.json")
        self.assertEqual(config["max_rounds"], 10)
        self.assertFalse(config["track_state"])
        self.assertEqual(config["check_commands"], [])
        self.assertEqual(config["candidates_per_round"], 4)
        self.assertEqual(config["commit_every_rounds"], 5)
        self.assertEqual(config["verify_every_rounds"], 3)
        self.assertTrue(config["scan_secrets"])
        self.assertEqual(config["ranking_mode"], "expected")
        self.assertEqual(config["min_candidate_value"], 3)
        self.assertEqual(config["max_same_type_per_round"], 2)

    def test_init_adds_exclude(self):
        self.run_state("init")
        exclude = (self.repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertIn(".autopilot/", exclude)

    def test_track_state_skips_exclude(self):
        self.run_state("init", "--track-state")
        exclude = (self.repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        self.assertNotIn(".autopilot/", exclude)

    def test_goals_and_limits(self):
        self.run_state("init", "--goal", "Make tests pass", "--max-rounds", "2", "--max-minutes", "10")
        config = self.read_json("config.json")
        self.assertEqual(config["goals"], ["Make tests pass"])
        self.assertEqual(config["max_rounds"], 2)
        self.assertEqual(config["max_minutes"], 10)

    def test_check_commands_stored(self):
        self.run_state("init", "--check-commands", "pytest", "--check-commands", "python -m py_compile .")
        config = self.read_json("config.json")
        self.assertEqual(config["check_commands"], ["pytest", "python -m py_compile ."])

    def test_init_resume_warns(self):
        self.run_state("init")
        # Non-zero: an exit 0 used to silently drop the new init flags.
        result = self.run_state("init")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)

    def test_init_requires_git_repo(self):
        plain = Path(self.tmp) / "notgit"
        plain.mkdir()
        result = subprocess.run(
            [sys.executable, str(self.script), "init", "--repo", str(plain)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_no_leftover_tmp_files(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r")
        leftovers = list((self.repo / ".autopilot").glob("*.tmp*"))
        self.assertEqual(leftovers, [])


class RoundFlowTests(RepoTest):
    def test_full_round_flow(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "Add feature", "--reason", "useful", "--value", "4", "--effort", "2")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]

        result = self.run_state("begin-round", "--title", "Add feature", "--reason", "useful", "--candidate-id", cid)
        self.assertEqual(result.returncode, 0, result.stderr)

        self.add_file()
        result = self.run_state("commit", "--summary", "add feature")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[OK]", result.stdout)

        sha = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.run_state("complete-round", "--summary", "added feature", "--commit-sha", sha)
        self.assertEqual(result.returncode, 0, result.stderr)

        self.assertEqual(self.read_json("backlog.json")["candidates"][0]["status"], "completed")

        result = self.run_state("check")
        data = json.loads(result.stdout)
        self.assertTrue(data["continue"])

    def test_multi_candidate_round(self):
        self.run_state("init", "--candidates-per-round", "3")
        config = self.read_json("config.json")
        self.assertEqual(config["candidates_per_round"], 3)
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "5", "--effort", "1")
        self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "4", "--effort", "1")
        ids = [c["id"] for c in self.read_json("backlog.json")["candidates"]]

        result = self.run_state("begin-round", "--title", "A+B", "--reason", "batch",
                                "--candidate-id", ids[0], "--candidate-id", ids[1])
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["current_round"]["candidate_ids"], ids)
        self.assertEqual(state["current_round"]["candidate_id"], ids[0])

        self.add_file("a.py", "a = 1\n")
        result = self.run_state("commit", "--summary", "change a")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.add_file("b.py", "b = 2\n")
        result = self.run_state("commit", "--summary", "change b")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        log = self.git("log", "--pretty=%s", "-2").stdout.strip().splitlines()
        self.assertTrue(log[0].startswith("autopilot(round-1): change b"), log)
        self.assertTrue(log[1].startswith("autopilot(round-1): change a"), log)

        sha = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.run_state("complete-round", "--summary", "batched", "--commit-sha", sha)
        self.assertEqual(result.returncode, 0, result.stderr)

        statuses = [c["status"] for c in self.read_json("backlog.json")["candidates"]]
        self.assertEqual(statuses, ["completed", "completed"])
        self.assertEqual(self.read_json("state.json")["completed_rounds"], 1)

    def test_multi_candidate_missing_id_refused(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        result = self.run_state("begin-round", "--title", "t", "--reason", "x",
                                "--candidate-id", cid, "--candidate-id", "candidate-999")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not found", result.stderr.lower())
        self.assertIsNone(self.read_json("state.json")["current_round"])

    def test_multi_candidate_cancel_restores_all(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r")
        self.run_state("backlog-add", "--title", "B", "--reason", "r")
        ids = [c["id"] for c in self.read_json("backlog.json")["candidates"]]
        self.run_state("begin-round", "--title", "A+B", "--reason", "batch",
                       "--candidate-id", ids[0], "--candidate-id", ids[1])
        result = self.run_state("cancel-round", "--reason", "changed mind")
        self.assertEqual(result.returncode, 0, result.stderr)
        statuses = [c["status"] for c in self.read_json("backlog.json")["candidates"]]
        self.assertEqual(statuses, ["pending", "pending"])

    def test_candidates_per_round_validation(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["candidates_per_round"] = 0
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("candidates_per_round", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_commit_message_prefix(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["commit_message_prefix"] = "chore"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.run_state("begin-round", "--title", "prefix", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        log = self.git("log", "-1", "--pretty=%s").stdout.strip()
        self.assertTrue(log.startswith("chore(round-1):"), log)

    def test_max_round_scope_enforced(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["max_round_scope"] = 2
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.add_file("big.py", "a\nb\nc\nd\n")
        result = self.run_state("commit", "--summary", "too big")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("max_round_scope", result.stderr)

    def test_commit_requires_identity(self):
        self.run_state("init")
        self.git("config", "user.name", "")
        self.git("config", "user.email", "")
        self.add_file()
        result = self.run_state("commit", "--summary", "add feature")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("identity", result.stderr.lower())

    def test_commit_requires_staged_files(self):
        self.run_state("init")
        (self.repo / "unstaged.py").write_text("y = 2\n", encoding="utf-8")
        result = self.run_state("commit", "--summary", "nothing staged")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Nothing is staged", result.stderr)

    def test_max_rounds_stop(self):
        self.run_state("init", "--max-rounds", "1")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("check")
        data = json.loads(result.stdout)
        self.assertFalse(data["continue"])
        self.assertIn("max_rounds", data["stop_reason"])

    def test_goal_stop(self):
        self.run_state("init", "--goal", "Ship feature")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "Ship feature", "--round", "1")
        result = self.run_state("check")
        data = json.loads(result.stdout)
        self.assertFalse(data["continue"])
        self.assertEqual(data["stop_reason"], "all goals met")

    def test_max_blocked_in_a_row(self):
        self.run_state("init")
        for _ in range(2):
            self.run_state("begin-round", "--title", "b", "--reason", "x")
            result = self.run_state("block-round", "--reason", "could not do it")
            self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_state("check")
        data = json.loads(result.stdout)
        self.assertFalse(data["continue"])
        self.assertIn("max_blocked_in_a_row", data["stop_reason"])

    def test_block_round_echoes_candidates_and_audits_reason(self):
        """block 事实单文件可还原（轮 2 实测：事件无 title、候选无
        block_reason，输出不回显被 block 清单——跨三处拼合才能还原）。"""
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("begin-round", "--title", "r1", "--reason", "x", "--candidate-id", "candidate-001")
        result = self.run_state("block-round", "--title", "infeasible", "--reason", "network forbidden")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("candidate-001", result.stdout)
        events = [
            json.loads(line)
            for line in (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        block_event = [e for e in events if e.get("event") == "block-round" and e.get("status") == "success"][-1]
        self.assertEqual(block_event.get("title"), "infeasible")
        self.assertEqual(block_event.get("candidate_ids"), ["candidate-001"])
        candidate = self.read_json("backlog.json")["candidates"][0]
        self.assertEqual(candidate["status"], "blocked")
        self.assertEqual(candidate.get("block_reason"), "network forbidden")

    def test_cancel_round_restores_candidate(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        self.run_state("begin-round", "--title", "T", "--reason", "r", "--candidate-id", cid)
        result = self.run_state("cancel-round", "--reason", "changed mind")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertIsNone(state["current_round"])
        self.assertEqual(state["blocked_rounds"], 0)
        self.assertEqual(self.read_json("backlog.json")["candidates"][0]["status"], "pending")

    def test_tokens_auto_estimated(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        state = self.read_json("state.json")
        self.assertGreater(state["estimated_tokens_used"], 0)

    def test_schema_migration(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        old = json.loads(state_path.read_text(encoding="utf-8"))
        old["schema"] = 1
        state_path.write_text(json.dumps(old), encoding="utf-8")
        result = self.run_state("read")
        data = json.loads(result.stdout)
        self.assertEqual(data["schema"], 7)
        self.assertIn("origin_branch", data)


class BacklogRankTests(RepoTest):
    def test_backlog_rank(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "5", "--effort", "1")
        self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "1", "--effort", "5")
        result = self.run_state("backlog-rank")
        ranked = json.loads(result.stdout)
        self.assertEqual(ranked[0]["title"], "A")
        self.assertGreater(ranked[0]["score"], ranked[1]["score"])

    def test_legacy_impact_maps_to_value(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "L", "--reason", "r", "--impact", "high", "--effort-level", "small")
        result = self.run_state("backlog-rank")
        ranked = json.loads(result.stdout)
        self.assertEqual(ranked[0]["value"], 5)
        self.assertEqual(ranked[0]["effort"], 1)

    def test_value_range_validation(self):
        self.run_state("init")
        result = self.run_state("backlog-add", "--title", "X", "--reason", "r", "--value", "9", "--effort", "1")
        self.assertNotEqual(result.returncode, 0)


class BranchTests(RepoTest):
    def test_finish_returns_to_origin_branch(self):
        result = self.run_state("init", "--branch-mode", "feature")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["origin_branch"], self.initial_branch)
        current = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.assertNotEqual(current, self.initial_branch)
        self.run_state("finish", "--force")
        current = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.assertEqual(current, self.initial_branch)

    def test_finish_stay_keeps_branch(self):
        self.run_state("init", "--branch-mode", "feature")
        self.run_state("finish", "--force", "--stay")
        current = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        self.assertNotEqual(current, self.initial_branch)

    def test_finish_deletes_run_branch_when_empty(self):
        """A feature run with zero unique commits leaves an empty autopilot/*
        branch sitting on origin — finish now deletes it instead of piling it up."""
        self.run_state("init", "--branch-mode", "feature")
        run_branch = self.read_json("state.json")["branch"]
        result = self.run_state("finish", "--force", "--reason", "no work")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("已自动删除", result.stdout + result.stderr)
        self.assertFalse(self._branch_exists(run_branch))

    def test_finish_keeps_unmerged_run_branch(self):
        self.run_state("init", "--branch-mode", "feature")
        run_branch = self.read_json("state.json")["branch"]
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--force", "--reason", "done")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("提交保留在分支", result.stdout + result.stderr)
        self.assertTrue(self._branch_exists(run_branch))

    def test_finish_deletes_run_branch_after_manual_merge(self):
        """User (or agent) merged the run branch into origin before finish:
        finish must reclaim it so the next run does not stack another leftover."""
        self.run_state("init", "--branch-mode", "feature")
        run_branch = self.read_json("state.json")["branch"]
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.git("checkout", "-q", self.initial_branch)
        self.git("merge", "-q", "--no-edit", run_branch)
        result = self.run_state("finish", "--force", "--reason", "merged")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("已自动删除", result.stdout + result.stderr)
        self.assertFalse(self._branch_exists(run_branch))

    def _branch_exists(self, name):
        return self.git("rev-parse", "--verify", "--quiet", "refs/heads/" + name).returncode == 0


class BranchGcTests(RepoTest):
    """Lifecycle GC for leftover autopilot/* branches (repeated feature-mode
    runs). Only fully-merged branches are reclaimed; unmerged work is sacred."""

    def _seed_autopilot_branch(self, name, merge):
        self.git("checkout", "-q", "-b", name)
        path = "gc_{}.txt".format(name.replace("/", "_"))
        (self.repo / path).write_text("work\n", encoding="utf-8")
        self.git("add", path)
        self.git("commit", "-q", "-m", "work on " + name)
        self.git("checkout", "-q", self.initial_branch)
        if merge:
            self.git("merge", "-q", "--no-edit", name)

    def test_branch_gc_deletes_merged_keeps_unmerged(self):
        self._seed_autopilot_branch("autopilot/merged-run", merge=True)
        self._seed_autopilot_branch("autopilot/live-run", merge=False)
        result = self.run_state("branch-gc", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertIn("autopilot/merged-run", data["deleted"])
        kept_names = [k["branch"] for k in data["kept"]]
        self.assertIn("autopilot/live-run", kept_names)
        self.assertFalse(self.git("rev-parse", "--verify", "--quiet",
                                  "refs/heads/autopilot/merged-run").returncode == 0)
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/autopilot/live-run").returncode == 0)

    def test_branch_gc_keeps_checked_out_branch(self):
        self._seed_autopilot_branch("autopilot/checked-out", merge=True)
        self.git("checkout", "-q", "autopilot/checked-out")
        # Merged into main, but it is HEAD — never delete the live worktree ref.
        self.git("checkout", "-q", self.initial_branch)
        self.git("merge", "-q", "--no-edit", "autopilot/checked-out")
        self.git("checkout", "-q", "autopilot/checked-out")
        result = self.run_state("branch-gc", "--json")
        data = json.loads(result.stdout)
        self.assertNotIn("autopilot/checked-out", data["deleted"])
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/autopilot/checked-out").returncode == 0)

    def test_branch_gc_never_touches_non_autopilot_names(self):
        self.git("checkout", "-q", "-b", "feature/keep-me")
        (self.repo / "keep.txt").write_text("k\n", encoding="utf-8")
        self.git("add", "keep.txt")
        self.git("commit", "-q", "-m", "keep")
        self.git("checkout", "-q", self.initial_branch)
        self.git("merge", "-q", "--no-edit", "feature/keep-me")
        result = self.run_state("branch-gc", "--json")
        data = json.loads(result.stdout)
        self.assertEqual(data["deleted"], [])
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/feature/keep-me").returncode == 0)

    def test_branch_gc_dry_run_mutates_nothing(self):
        self._seed_autopilot_branch("autopilot/merged-run", merge=True)
        before = self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").stdout
        result = self.run_state("branch-gc", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[DRY-RUN]", result.stderr)
        after = self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").stdout
        self.assertEqual(before, after)

    def test_branch_gc_without_state(self):
        """Leftovers from finished previous runs must be reclaimable before
        the next init — no state.json required."""
        self._seed_autopilot_branch("autopilot/merged-run", merge=True)
        self.assertFalse((self.repo / ".autopilot" / "state.json").exists())
        result = self.run_state("branch-gc", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertIn("autopilot/merged-run", data["deleted"])

    def test_branch_gc_reclaims_finished_runs_branch(self):
        """A finished run keeps its state.json; the documented recovery path
        (merge the kept branch later, then branch-gc) must still reclaim it
        (1.12 field test: the state branch was reported "kept" forever)."""
        self.run_state("init", "--branch-mode", "feature", "--max-rounds", "1")
        run_branch = self.read_json("state.json")["branch"]
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("w.py", "w = 1\n")
        self.run_state("commit", "--summary", "work")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--reason", "max_rounds reached")
        self.assertEqual(result.returncode, 0, result.stderr)
        # The unmerged notice is a finish-time snapshot (1.12 field test:
        # unattended runs merge right after, and the notice read as stale).
        self.assertIn("finish", result.stdout)
        retrospective = (self.repo / ".autopilot" / "retrospective.md").read_text(encoding="utf-8")
        self.assertIn("时点快照", retrospective)
        self.assertTrue((self.repo / ".autopilot" / "state.json").exists())
        self.git("merge", "-q", "--no-edit", run_branch)
        data = json.loads(
            self.run_state("branch-gc", "--base", self.initial_branch, "--json").stdout
        )
        self.assertIn(run_branch, data["deleted"])

    def test_branch_gc_warns_on_unreadable_state(self):
        """state.json 损坏时 gc 仍 fail-open 回收遗留分支，但必须留审计
        事件（轮 4：吞异常治理——不再静默 pass）。"""
        self._seed_autopilot_branch("autopilot/merged-run", merge=True)
        (self.repo / ".autopilot").mkdir()
        (self.repo / ".autopilot" / "state.json").write_text("{corrupt", encoding="utf-8")
        result = self.run_state("branch-gc", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        data = json.loads(result.stdout)
        self.assertIn("autopilot/merged-run", data["deleted"])
        events = [
            json.loads(line)
            for line in (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        warns = [e for e in events if e.get("event") == "branch-gc" and e.get("status") == "warn"]
        self.assertTrue(warns)
        self.assertIn("state unreadable", warns[-1].get("reason", ""))

    def test_check_brief_no_drift_warning_after_finish(self):
        """A finished run no longer issues round commands; the drift warning's
        recovery advice is noise there and can point at an already-reclaimed
        branch (1.12 field test)."""
        self.run_state("init", "--branch-mode", "feature", "--max-rounds", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("w.py", "w = 1\n")
        self.run_state("commit", "--summary", "work")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--reason", "max_rounds reached")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("漂移" in w or "drift" in w.lower() for w in data["warnings"]))
        # An ACTIVE run still gets the warning when the repo leaves the branch.
        self.run_state("init", "--force", "--branch-mode", "feature")
        self.git("checkout", "-q", self.initial_branch)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("漂移" in w or "drift" in w.lower() for w in data["warnings"]))
        self.run_state("ensure-branch")

    def test_branch_gc_respects_explicit_base(self):
        # Fork other-base BEFORE the merge so it does not contain the work.
        self.git("checkout", "-q", "-b", "other-base")
        self.git("checkout", "-q", self.initial_branch)
        self._seed_autopilot_branch("autopilot/merged-run", merge=True)
        result = self.run_state("branch-gc", "--base", "other-base", "--json")
        data = json.loads(result.stdout)
        self.assertEqual(data["deleted"], [])
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/autopilot/merged-run").returncode == 0)

    def test_init_prunes_merged_leftovers(self):
        self._seed_autopilot_branch("autopilot/old-merged", merge=True)
        self._seed_autopilot_branch("autopilot/old-live", merge=False)
        result = self.run_state("init", "--branch-mode", "feature", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.git("rev-parse", "--verify", "--quiet",
                                  "refs/heads/autopilot/old-merged").returncode == 0)
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/autopilot/old-live").returncode == 0)
        # The new run's own branch must survive the prune.
        new_branch = self.read_json("state.json")["branch"]
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/" + new_branch).returncode == 0)

    def test_init_no_prune_keeps_leftovers(self):
        self._seed_autopilot_branch("autopilot/old-merged", merge=True)
        result = self.run_state("init", "--branch-mode", "feature", "--force", "--no-prune")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.git("rev-parse", "--verify", "--quiet",
                                 "refs/heads/autopilot/old-merged").returncode == 0)


class BeginRoundStopTests(RepoTest):
    def _complete_one_round(self, summary="done"):
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", summary, "--commit-sha", sha)

    def test_refuses_after_max_rounds(self):
        self.run_state("init", "--max-rounds", "1")
        self._complete_one_round()
        result = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("max_rounds reached", result.stderr.lower())

    def test_refuses_after_goals_met(self):
        self.run_state("init", "--goal", "Ship")
        self._complete_one_round()
        self.run_state("goal-met", "--goal", "Ship", "--round", "1")
        result = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("all goals met", result.stderr.lower())

    def test_refuses_after_max_blocked_in_a_row(self):
        self.run_state("init")
        for _ in range(2):
            self.run_state("begin-round", "--title", "b", "--reason", "x")
            self.run_state("block-round", "--reason", "nope")
        result = self.run_state("begin-round", "--title", "b3", "--reason", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("max_blocked_in_a_row reached", result.stderr.lower())

    def test_refuses_when_already_finished(self):
        self.run_state("init")
        self.run_state("finish", "--force", "--reason", "done")
        result = self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.assertNotEqual(result.returncode, 0)


class FinishGateTests(RepoTest):
    """P0 anti-early-stop gate: finish is refused while no stop condition is
    reached and work remains; --force overrides; a real stop still finishes."""

    def _add_candidate(self):
        result = self.run_state("backlog-add", "--title", "A", "--reason", "r",
                                "--value", "3", "--effort", "2")
        self.assertEqual(result.returncode, 0, result.stderr)

    def _log_events(self):
        log_path = self.repo / ".autopilot" / "log.jsonl"
        return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_finish_refuses_while_ready_work_and_no_stop_condition(self):
        self.run_state("init")
        self._add_candidate()
        result = self.run_state("finish", "--reason", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to finish", result.stderr)
        self.assertIn("Refusing to finish", result.stderr)
        self.assertIn("ready_floor=1", result.stderr)
        self.assertIn("--force", result.stderr)
        state = self.read_json("state.json")
        self.assertIsNone(state["finished_at"])
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(data["continue"])

    def test_finish_force_overrides_gate(self):
        self.run_state("init")
        self._add_candidate()
        result = self.run_state("finish", "--force", "--reason", "user asked to stop")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertIsNotNone(state["finished_at"])
        forced = [e for e in self._log_events() if e.get("event") == "finish-forced"]
        self.assertEqual(len(forced), 1)
        self.assertEqual(forced[-1].get("reason"), "user asked to stop")
        self.assertEqual(forced[-1].get("ready"), 1)

    def test_finish_allowed_after_stop_condition(self):
        self.run_state("init", "--max-rounds", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--reason", "max rounds reached")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertIsNotNone(state["finished_at"])
        self.assertEqual([e for e in self._log_events() if e.get("event") == "finish-forced"], [])


class RankingBatchTests(unittest.TestCase):
    """Direct tests of the rewritten batch selection and scoring factors
    (expansion quota split, late-run scope, cutoff base, calibration cold start)."""

    @staticmethod
    def _entry(entry_id, origin=None, below=False, score=5.0, ctype="refactor"):
        entry = {"id": entry_id, "title": entry_id, "type": ctype, "status": "pending",
                 "ready": True, "score": score, "below_floor": below}
        if origin:
            entry["origin"] = origin
        return entry

    @staticmethod
    def _cfg(**overrides):
        cfg = {"candidates_per_round": 3, "max_same_type_per_round": 2,
               "max_predicted_per_round": 1, "max_expansion_per_round": None}
        cfg.update(overrides)
        return cfg

    def test_expansion_origin_not_capped_by_predicted_quota(self):
        entries = [
            self._entry("p", origin="predicted", score=5.0, ctype="refactor"),
            self._entry("x", origin="expansion", score=4.0, ctype="bugfix"),
            self._entry("o", score=3.0, ctype="perf"),
        ]
        ap_state._mark_selection(entries, self._cfg(max_predicted_per_round=1))
        self.assertEqual([(e["id"], e["selected"]) for e in entries],
                         [("p", True), ("x", True), ("o", True)])

    def test_expansion_quota_zero_still_blocks_expansion(self):
        entries = [
            self._entry("x", origin="expansion", score=4.0, ctype="bugfix"),
            self._entry("o", score=3.0, ctype="perf"),
        ]
        ap_state._mark_selection(entries, self._cfg(max_predicted_per_round=1,
                                                    max_expansion_per_round=0))
        by_id = {e["id"]: e for e in entries}
        self.assertFalse(by_id["x"].get("selected"))
        self.assertEqual(by_id["x"].get("cut_reason"), "quota")
        self.assertTrue(by_id["o"].get("selected"))

    def test_late_run_cuts_predicted_not_expansion(self):
        entries = [
            self._entry("p1", origin="predicted", score=5.0, ctype="refactor"),
            self._entry("p2", origin="predicted", score=4.0, ctype="bugfix"),
            self._entry("o", score=3.0, ctype="perf"),
            self._entry("x", origin="expansion", score=2.0, ctype="docs"),
        ]
        ap_state._mark_selection(entries, self._cfg(), progress=0.8)
        by_id = {e["id"]: e for e in entries}
        self.assertEqual(by_id["p1"].get("cut_reason"), "late_run")
        self.assertEqual(by_id["p2"].get("cut_reason"), "late_run")
        self.assertFalse(by_id["p1"].get("selected"))
        self.assertFalse(by_id["p2"].get("selected"))
        self.assertTrue(by_id["o"].get("selected"))
        self.assertTrue(by_id["x"].get("selected"))

    def test_cutoff_only_prunes_below_floor(self):
        # ES-4 scenario, hardened: the top entry sets the cutoff base; an
        # above-floor entry below the 40% line stays eligible (only the batch
        # width can stop it), while a below-floor entry under the line is
        # pruned from the quick-win fallback.
        entries = [
            self._entry("top", score=4.25, ctype="refactor"),
            self._entry("above", score=1.5, ctype="bugfix"),
            self._entry("floorish", below=True, score=1.609, ctype="perf"),
        ]
        ap_state._mark_selection(entries, self._cfg())
        by_id = {e["id"]: e for e in entries}
        self.assertTrue(by_id["top"].get("selected"))
        self.assertTrue(by_id["above"].get("selected"))
        self.assertFalse(by_id["floorish"].get("selected"))

        # All-below-floor pool with the predicted quota at zero: the fallback
        # loop must still fill the batch from observed quick-wins.
        entries = [
            self._entry("bp", origin="predicted", below=True, score=2.0, ctype="refactor"),
            self._entry("bo1", below=True, score=1.5, ctype="bugfix"),
            self._entry("bo2", below=True, score=1.2, ctype="perf"),
        ]
        ap_state._mark_selection(entries, self._cfg(max_predicted_per_round=0))
        selected = [e["id"] for e in entries if e.get("selected")]
        self.assertEqual(selected, ["bo1", "bo2"])

    def test_saturation_factor_floor(self):
        score, breakdown = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 4, "effort": 2, "type": "feature"},
            type_stats={"feature": {"completed": 30, "blocked": 0, "blocked_rate": 0.0,
                                    "calibration": 1.0}},
            saturation_threshold=2,
        )
        # 1 - 0.12*log2(1+28) = 0.417 (the old 0.7**28 was 4.6e-05).
        self.assertEqual(breakdown["saturation_factor"], 0.417)

    def test_effort_cost_batch_width(self):
        for effort, expected in ((1, 1.0), (2, 1.0), (3, 1.0), (4, 1.0), (5, 1.15)):
            _, breakdown = ap_state._score_expected(
                {"id": "c", "title": "t", "value": 5, "effort": effort},
                type_stats={}, batch_width=4,
            )
            self.assertEqual(breakdown["effort_cost"], expected, effort)
        # rank_candidates feeds cfg's candidates_per_round as the batch width.
        backlog = {"candidates": [{"id": "c1", "title": "t", "status": "pending",
                                   "value": 5, "effort": 5}]}
        ranked = ap_state.rank_candidates(backlog, {"candidates_per_round": 4})
        self.assertEqual(ranked[0]["score_breakdown"]["effort_cost"], 1.15)
        ranked = ap_state.rank_candidates(backlog, {"candidates_per_round": 3})
        self.assertEqual(ranked[0]["score_breakdown"]["effort_cost"], 1.3)

    def test_score_breakdown_table(self):
        # mix_penalty: clamped to [0, 1] on the pending_mix input.
        for mix, expected in ((0.0, 1.0), (1.0, 0.7), (1.7, 0.7)):
            _, breakdown = ap_state._score_expected(
                {"id": "c", "title": "t", "value": 3, "effort": 1},
                type_stats={}, pending_mix=mix,
            )
            self.assertEqual(breakdown["mix_penalty"], expected, mix)
        # Predicted sub-account: below PREDICTED_SAMPLE_FLOOR the type rate is
        # discounted (x0.75); at/above it the sub-account value is used as-is.
        type_stats = {"perf": {"completed": 3, "blocked": 1, "blocked_rate": 0.25,
                               "calibration": 1.0}}
        _, warm = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 3, "effort": 1, "origin": "predicted",
             "type": "perf"},
            type_stats=type_stats,
            predicted_account={"done": 2, "success_rate": 0.9},
        )
        self.assertEqual(warm["success_rate"], round(0.75 * 0.75, 3))
        _, mature = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 3, "effort": 1, "origin": "predicted",
             "type": "perf"},
            type_stats=type_stats,
            predicted_account={"done": 3, "success_rate": 0.9},
        )
        self.assertEqual(mature["success_rate"], 0.9)
        # Risk weights: flat when progress is unknown, then 0.05 + 0.10*progress.
        for progress, expected in ((None, 0.08), (0.0, 0.05), (0.5, 0.10), (1.0, 0.15)):
            self.assertAlmostEqual(ap_state._risk_weight_for({}, progress), expected, places=3)
        # A late run punishes risk=5 harder than an early one.
        _, early = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 3, "effort": 1, "risk": 5},
            type_stats={}, risk_weight=0.05,
        )
        _, late = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 3, "effort": 1, "risk": 5},
            type_stats={}, risk_weight=0.15,
        )
        self.assertEqual(early["risk_factor"], 0.8)
        self.assertEqual(late["risk_factor"], 0.4)
        # The goal-chain bonus requires the based_on goal to actually be met.
        _, unmet = ap_state._score_expected(
            {"id": "c", "title": "t", "value": 3, "effort": 1, "based_on": "unmet goal"},
            type_stats={}, completed_goals=["met goal"],
        )
        self.assertEqual(unmet["goal_chain_factor"], 1.0)

    def test_calibration_falls_back_to_global(self):
        backlog = {"candidates": [
            {"type": "docs", "status": "completed", "value": 4, "review_score": 5},
            {"type": "docs", "status": "completed", "value": 4, "review_score": 5},
            {"type": "perf", "status": "completed", "value": 5, "review_score": 2},
            {"type": "perf", "status": "completed", "value": 5, "review_score": 2},
            {"type": "perf", "status": "completed", "value": 5, "review_score": 2},
        ]}
        stats = ap_state.compute_type_stats(backlog)
        # docs has only 2 reviews of its own, but the run-wide ratio exists:
        # global review avg 3.2 / global value avg 4.6 = 0.6957 -> 0.7.
        self.assertEqual(stats["docs"]["review_n"], 2)
        self.assertEqual(stats["docs"]["calibration"], 0.7)
        # perf has 3 reviews of its own and keeps its own (clamped) ratio.
        self.assertEqual(stats["perf"]["calibration"], 0.6)

    def test_stop_reason_precedence(self):
        base_state = {
            "finished_at": None, "stop_reason": None, "goals": [], "completed_goals": [],
            "goal_events": [], "completed_rounds": 0, "blocked_rounds": 0,
            "cancelled_rounds": 0, "reverted_rounds": 0, "history": [],
            "estimated_tokens_used": 0, "last_activity_at": None, "started_at": None,
        }
        base_cfg = {"goals": [], "max_rounds": None, "max_minutes": None, "max_tokens": None,
                    "max_blocked_in_a_row": None, "deadline": None, "expand_after_goals": False}
        # finished_at wins over everything.
        st = dict(base_state, finished_at="T", completed_goals=["A"], completed_rounds=5)
        cfg = dict(base_cfg, goals=["A"], max_rounds=1)
        self.assertEqual(ap_state.compute_stop_reason(st, cfg), "already finished")
        # Verified goals beat max_rounds and a blocked streak.
        st = dict(base_state, completed_goals=["A"], completed_rounds=5,
                  blocked_rounds=2, history=[{"round": 1, "status": "blocked"}])
        cfg = dict(base_cfg, goals=["A"], max_rounds=1, max_blocked_in_a_row=1)
        self.assertEqual(ap_state.compute_stop_reason(st, cfg), "all goals met")
        # max_rounds beats a blocked streak.
        st = dict(base_state, completed_rounds=5, blocked_rounds=2,
                  history=[{"round": 1, "status": "blocked"}])
        cfg = dict(base_cfg, max_rounds=1, max_blocked_in_a_row=1)
        self.assertEqual(ap_state.compute_stop_reason(st, cfg), "max_rounds reached")
        # A blocked streak beats max_minutes.
        st = dict(base_state, blocked_rounds=2,
                  history=[{"round": 1, "status": "blocked"},
                           {"round": 2, "status": "blocked"}],
                  last_activity_at="2020-01-01T00:00:00+00:00",
                  started_at="2020-01-01T00:00:00+00:00")
        cfg = dict(base_cfg, max_blocked_in_a_row=2, max_minutes=1)
        self.assertIn("max_blocked_in_a_row", ap_state.compute_stop_reason(st, cfg))
        # max_minutes beats deadline.
        st = dict(base_state, last_activity_at="2020-01-01T00:00:00+00:00",
                  started_at="2020-01-01T00:00:00+00:00")
        cfg = dict(base_cfg, max_minutes=1, deadline="2000-01-01T00:00:00+00:00")
        self.assertIn("max_minutes", ap_state.compute_stop_reason(st, cfg))


class BatchContractTests(RepoTest):
    """CLI-level contracts tying check's hints to what ranking actually picks."""

    def _configure(self, **overrides):
        cfg_path = self.repo / ".autopilot" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg.update(overrides)
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    def test_selected_empty_reason_surfaced(self):
        # TG-3 hardened: every ready above-floor candidate is predicted and the
        # predicted quota is 0 -> the batch is empty. min_pending_candidates=0
        # keeps needs_expansion false, so ONLY the batch contract can turn the
        # hint away from "work".
        self.run_state("init", "--min-pending-candidates", "0")
        self._configure(max_predicted_per_round=0)
        self.run_state("backlog-add", "--title", "pred-a", "--reason", "r", "--value", "5",
                       "--effort", "1", "--origin", "predicted", "--confidence", "0.9",
                       "--type", "refactor")
        self.run_state("backlog-add", "--title", "pred-b", "--reason", "r", "--value", "4",
                       "--effort", "2", "--origin", "predicted", "--confidence", "0.9",
                       "--type", "perf")
        data = json.loads(self.run_state("check", "--brief").stdout)
        # Quota-cut with a ready pool stays expand (not mine) — diversity problem.
        self.assertEqual(data["action_hint"], "expand")
        self.assertEqual(data["selected_count"], 0)
        self.assertEqual(data["selected_empty_reason"], "quota")
        self.assertEqual(data["backlog"]["ready"], 2)

        # TG-3's original shape, now fixed: a value>=floor observed candidate is
        # always eligible until the batch is full, quota or not.
        self._configure(max_predicted_per_round=0)
        self.run_state("backlog-add", "--title", "obs", "--reason", "r", "--value", "3",
                       "--effort", "5", "--type", "bugfix")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["selected_count"], 1)
        self.assertIsNone(data["selected_empty_reason"])

    def test_type_stats_consistent_after_backlog_update(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4",
                       "--effort", "2", "--type", "docs")
        self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "4",
                       "--effort", "2", "--type", "docs")
        ids = [c["id"] for c in self.read_json("backlog.json")["candidates"]]
        result = self.run_state("backlog-update", "--id", ids[0], "--status", "completed")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = ap_state.compute_type_stats(self.read_json("backlog.json"))
        self.assertEqual(self.read_json("state.json")["type_stats"], expected)
        result = self.run_state("backlog-remove", "--id", ids[1])
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = ap_state.compute_type_stats(self.read_json("backlog.json"))
        self.assertEqual(self.read_json("state.json")["type_stats"], expected)

    def test_expansion_brief_content(self):
        self.run_state("init", "--goal", "G", "--expand-after-goals",
                       "--type-saturation-threshold", "2")
        for i in range(3):
            self.run_state("backlog-add", "--title", "d{}".format(i), "--reason", "r",
                           "--value", "4", "--effort", "2", "--type", "docs")
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        for c in backlog["candidates"]:
            c["status"] = "completed"
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")
        # backlog-update refreshes state.type_stats from the backlog.
        ids = [c["id"] for c in self.read_json("backlog.json")["candidates"]]
        self.run_state("backlog-update", "--id", ids[0], "--title", "d0")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "G", "--round", "1")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["phase"], "expand")
        self.assertEqual(data["expansion"]["saturated_types"], ["docs"])

    def test_suggested_themes_content(self):
        self.run_state("init", "--goal", "G", "--expand-after-goals")
        self.add_file()
        self.git("add", "feature.py")
        self.git("commit", "-q", "-m", "add feature")
        self.run_state("goal-met", "--goal", "G")
        self.run_state("goal-met", "--goal", "G")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(
            data["expansion"]["suggested_themes"],
            ["follow up on goal: G", "initial", "add feature"],
        )

    def test_begin_round_error_names_below_floor_pool(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "Chore", "--reason", "r",
                       "--value", "2", "--effort", "1")
        result = self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("below-floor", result.stderr)
        self.assertIn("Deep Expansion", result.stderr)
        self.assertIn("--candidate-id", result.stderr)

    def test_default_seed_type_skips_bugfix(self):
        self.assertEqual(ap_state.VALID_CANDIDATE_TYPES[0], "bugfix")  # order sanity
        self.assertEqual(commands_module._default_seed_type([]), "feature")
        self.assertEqual(commands_module._default_seed_type(["bugfix"]), "feature")
        self.assertEqual(
            commands_module._default_seed_type(["bugfix", "feature", "refactor", "perf", "test"]),
            "docs",
        )
        # Everything saturated -> the feature fallback.
        self.assertEqual(
            commands_module._default_seed_type(list(ap_state.VALID_CANDIDATE_TYPES)),
            "feature",
        )

    def test_seed_defaults_risk_two(self):
        self.run_state("init", "--goal", "G")
        result = self.run_state("goal-met", "--goal", "G", "--next-step", "N")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["goal_seeds"][0]["risk"], 2)


class ExpansionWaveTests(RepoTest):
    """Deep Expansion waves are recorded and observable: lens rotation via
    expansion_waves + check's lenses_unused, cache staleness via analysis payload."""

    def _record(self, *lenses):
        args = ["expansion-record"]
        for lens in lenses:
            args.extend(["--lens", lens])
        return self.run_state(*args)

    def test_lens_catalog_matches_constant(self):
        """轮 21（candidate-324）：expansion-lenses.md 表与 EXPANSION_LENSES
        同序同名（文档明文契约）——漂移会让 expansion-record 在 wave 中途
        拒绝 agent 正在使用的 lens 名，打断自主运行。"""
        catalog = []
        doc = (Path(__file__).resolve().parent.parent / "references" / "expansion-lenses.md")
        for line in doc.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| ([a-z0-9-]+) \|", line.strip())
            if m:
                catalog.append(m.group(1))
        from autopilot import state as ap_state
        self.assertTrue(catalog)
        self.assertEqual(catalog, list(ap_state.EXPANSION_LENSES))

    def test_expansion_record_optional_yield_stats(self):
        """每波产出统计（candidate-272）：lens 波与 mine 通道可比的
        findings/applied 账；不带旗标时保持 None（旧记录干净）。
        注意旗标不能走 _record（它给每个参数都加 --lens 前缀）。"""
        self.run_state("init")
        self.run_state("expansion-record", "--lens", "docs", "--lens", "tests",
                       "--findings", "5", "--applied", "3")
        wave = self.read_json("state.json")["expansion_waves"][-1]
        self.assertEqual(wave["findings"], 5)
        self.assertEqual(wave["applied"], 3)
        self.run_state("expansion-record", "--lens", "config")
        wave = self.read_json("state.json")["expansion_waves"][-1]
        self.assertIsNone(wave["findings"])
        self.assertIsNone(wave["applied"])

    def _log_events(self):
        log_path = self.repo / ".autopilot" / "log.jsonl"
        return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def test_expansion_wave_recorded(self):
        self.run_state("init")
        result = self._record("tests", "performance")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self._record("security", "tests")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        waves = state["expansion_waves"]
        self.assertEqual(len(waves), 2)
        self.assertEqual(waves[0]["lenses"], ["performance", "tests"])
        self.assertEqual(waves[1]["lenses"], ["security", "tests"])
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["wave_no"], 2)
        # Union across waves, in wave order (each wave's lenses are stored as a
        # sorted set snapshot).
        self.assertEqual(data["lenses_used"], ["performance", "tests", "security"])
        expected_unused = [lens for lens in ap_state.EXPANSION_LENSES
                           if lens not in data["lenses_used"]]
        self.assertEqual(data["lenses_unused"], expected_unused)
        self.assertNotIn("tests", data["lenses_unused"])
        self.assertIn("architecture", data["lenses_unused"])

    def test_consecutive_same_lens_waves_warn(self):
        self.run_state("init")
        first = self._record("tests", "performance")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self._record("performance", "tests")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("[WARN]", second.stderr)
        self.assertIn("same lens set", second.stderr)
        warns = [e for e in self._log_events()
                 if e.get("event") == "expansion-wave" and e.get("status") == "warn"]
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[-1].get("reason"), "same lens set as previous wave")
        # A different set afterwards does not warn again.
        third = self._record("security")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertNotIn("[WARN]", third.stderr)
        self.assertEqual(len(warns), 1)

    def test_expansion_record_rejects_unknown_lens(self):
        self.run_state("init")
        result = self._record("tests", "vibes")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Unknown expansion lens", result.stderr)
        self.assertIn("vibes", result.stderr)
        self.assertEqual(self.read_json("state.json")["expansion_waves"], [])

    def test_check_surfaces_stale_analysis(self):
        self.run_state("init")
        result = self.run_state("analysis-save", "--content", '{"summary": "fresh scan"}')
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["analysis"]["status"], "fresh")
        # Three commits push the cache past the stale-warning threshold.
        for i in range(3):
            (self.repo / "file{}.py".format(i)).write_text("x = {}\n".format(i), encoding="utf-8")
            self.git("add", "file{}.py".format(i))
            self.git("commit", "-q", "-m", "commit {}".format(i))
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["analysis"]["status"], "stale")
        self.assertGreaterEqual(data["analysis"]["commits_behind"], 3)
        # 双语契约（candidate-449）：zh run 读中文提示（默认 report_lang=zh）
        self.assertTrue(any("分析缓存落后" in w and "个提交" in w
                            for w in data["warnings"]))
        # Cache staleness is a hint, never a stop.
        self.assertTrue(data["continue"])
        self.assertIsNone(data["stop_reason"])

    def test_check_works_without_analysis(self):
        self.run_state("init")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["analysis"]["status"], "missing")
        self.assertIsNone(data["analysis"]["commits_behind"])
        # A missing cache must not stop the loop; never-mined empty backlog → mine.
        self.assertEqual(data["action_hint"], "mine")
        self.assertTrue(data["continue"])

    def test_analysis_staleness_tracks_each_commit(self):
        self.run_state("init")
        self.run_state("analysis-save", "--content", '{"summary": "fresh scan"}')
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["analysis"]["status"], "fresh")
        self.assertEqual(data["analysis"]["commits_behind"], 0)
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "first")
        first = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(first["analysis"]["status"], "stale")
        self.assertEqual(first["analysis"]["commits_behind"], 1)
        (self.repo / "b.py").write_text("b = 2\n", encoding="utf-8")
        self.git("add", "b.py")
        self.git("commit", "-q", "-m", "second")
        second = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(second["analysis"]["status"], "stale")
        self.assertEqual(second["analysis"]["commits_behind"], 2)
        self.assertGreater(second["analysis"]["commits_behind"],
                           first["analysis"]["commits_behind"])


class ConfigSetTests(RepoTest):
    """config-set reopens an 'all goals met' stop and re-fingerprints state so
    the deliberate change is not flagged as config-drift."""

    def _complete_one_round(self):
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)

    def test_config_set_expands_after_goals(self):
        self.run_state("init", "--goal", "G")
        self._complete_one_round()
        self.run_state("goal-met", "--goal", "G", "--round", "1")
        refused = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("all goals met", refused.stderr)
        self.assertIn("config-set --expand-after-goals", refused.stderr)
        result = self.run_state("config-set", "--expand-after-goals")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = self.read_json("config.json")
        self.assertTrue(config["expand_after_goals"])
        opened = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertEqual(opened.returncode, 0, opened.stderr)

    def test_config_set_refreshes_fingerprint(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["min_pending_candidates"] = 5
        config_path.write_text(json.dumps(config), encoding="utf-8")
        drifted = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("config.json changed since init" in w for w in drifted["warnings"]))
        result = self.run_state("config-set", "--expand-after-goals")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(
            state["config_fingerprint"],
            ap_io.file_sha256(self.repo / ".autopilot" / "config.json"),
        )
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("config.json changed since init" in w for w in data["warnings"]))

    def test_config_set_multiple_fields_roundtrip(self):
        self.run_state("init")
        result = self.run_state(
            "config-set", "--candidates-per-round", "6", "--commit-every-rounds", "3",
            "--max-minutes", "90",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        config = self.read_json("config.json")
        self.assertEqual(config["candidates_per_round"], 6)
        self.assertEqual(config["commit_every_rounds"], 3)
        self.assertEqual(config["max_minutes"], 90)
        state = self.read_json("state.json")
        self.assertEqual(
            state["config_fingerprint"],
            ap_io.file_sha256(self.repo / ".autopilot" / "config.json"),
        )
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("config.json changed since init" in w for w in data["warnings"]))

    def test_config_set_clear_budget_stores_null(self):
        self.run_state("init", "--max-minutes", "45")
        result = self.run_state("config-set", "--clear-max-minutes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.read_json("config.json")["max_minutes"])

    def test_config_set_deadline_resolves_relative_expression(self):
        self.run_state("init")
        result = self.run_state("config-set", "--deadline", "+2h")
        self.assertEqual(result.returncode, 0, result.stderr)
        stored = self.read_json("config.json")["deadline"]
        self.assertIsNotNone(ap_io.parse_time(stored))

    def test_config_set_rejects_nonpositive_and_value_clear_conflicts(self):
        self.run_state("init")
        bad = self.run_state("config-set", "--candidates-per-round", "0")
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("positive integer", bad.stderr)
        conflict = self.run_state("config-set", "--max-rounds", "5", "--clear-max-rounds")
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("mutually exclusive", conflict.stderr)
        unparsable = self.run_state("config-set", "--deadline", "昨天")
        self.assertNotEqual(unparsable.returncode, 0)
        self.assertIn("Could not parse --deadline", unparsable.stderr)

    def test_nothing_to_set_message_lists_every_field_flag(self):
        # candidate-376 守卫：cmd_config_set 的 "nothing to set" 消息手工列举
        # 旗标，加旗标忘改消息（或反之）即漂移——消息集合必须与解析器实际
        # 字段旗标集合相等。
        self.run_state("init")
        refused = self.run_state("config-set")
        self.assertNotEqual(refused.returncode, 0)
        listed = set(re.findall(r"--[a-z0-9-]+", refused.stderr))
        parser = build_parser()
        sub = None
        for action in parser._actions:
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict) and "config-set" in choices:
                sub = choices["config-set"]
                break
        self.assertIsNotNone(sub)
        framework = {"--repo", "--json", "--dry-run", "-h", "--help"}
        field_flags = {f for f in sub._option_string_actions if f not in framework}
        self.assertEqual(listed, field_flags)

    def test_every_config_set_flag_actually_persists(self):
        # candidate-376 守卫（最危险漂移形态）：argparse 接受了旗标但
        # cmd_config_set 的收集逻辑漏了它 = 静默 no-op。每个字段旗标必须
        # 端到端落盘。
        self.run_state("init")
        cases = [
            (["--candidates-per-round", "6"], "candidates_per_round", 6),
            (["--commit-every-rounds", "3"], "commit_every_rounds", 3),
            (["--verify-every-rounds", "2"], "verify_every_rounds", 2),
            (["--checkpoint-every", "9"], "checkpoint_every", 9),
            (["--max-rounds", "7"], "max_rounds", 7),
            (["--max-minutes", "33"], "max_minutes", 33),
            (["--max-tokens", "1234"], "max_tokens", 1234),
            (["--max-expansion-waves", "3"], "max_expansion_waves", 3),
            (["--max-blocked-in-a-row", "1"], "max_blocked_in_a_row", 1),
            (["--report-lang", "en"], "report_lang", "en"),
            (["--push"], "push", True),
            (["--no-push"], "push", False),
            (["--scan-secrets"], "scan_secrets", True),
            (["--no-scan-secrets"], "scan_secrets", False),
            (["--expand-after-goals"], "expand_after_goals", True),
            (["--no-expand-after-goals"], "expand_after_goals", False),
            (["--dashboard"], "dashboard.enabled", True),
            (["--dashboard-port", "8080"], "dashboard.port", 8080),
            (["--check-commands", "echo verify"], "check_commands", ["echo verify"]),
            (["--smoke-commands", "echo smoke"], "smoke_commands", ["echo smoke"]),
        ]
        for argv, path, expected in cases:
            result = self.run_state("config-set", *argv)
            self.assertEqual(result.returncode, 0, "{}: {}".format(argv, result.stderr))
            node = self.read_json("config.json")
            for part in path.split("."):
                node = node[part]
            self.assertEqual(node, expected, "flag {} did not persist".format(argv[0]))
        # 开关对的另一侧与 clear 孪生：store_false 与置 null 也必须真实生效。
        for argv, path, expected in [
            (["--no-dashboard"], "dashboard.enabled", False),
            (["--deadline", "+2h"], "deadline", "SENTINEL_PARSE"),
            (["--clear-deadline"], "deadline", None),
            (["--clear-max-rounds"], "max_rounds", None),
            (["--clear-check-commands"], "check_commands", []),
            (["--clear-smoke-commands"], "smoke_commands", []),
        ]:
            result = self.run_state("config-set", *argv)
            self.assertEqual(result.returncode, 0, "{}: {}".format(argv, result.stderr))
            node = self.read_json("config.json")
            for part in path.split("."):
                node = node[part]
            if expected == "SENTINEL_PARSE":
                self.assertIsNotNone(ap_io.parse_time(node), argv)
            else:
                self.assertEqual(node, expected, "flag {} did not persist".format(argv[0]))


class ConfigFieldRegistryTests(unittest.TestCase):
    """candidate-314 守卫：default_config 的每个键必须被字段注册表覆盖或显式
    豁免；config-set 的正整数边界与校验器同源。防「加旋钮忘同步」漂移
    （1.12.x 连续三轮在付的税）。"""

    def test_registry_covers_every_default_field(self):
        defaults = config_module.default_config(Path("."))
        registered = set()
        for fields, _kind, _spec in config_module._CONFIG_FIELD_RULES:
            registered.update(fields)
        self.assertEqual(set(defaults), registered | set(config_module._REGISTRY_EXEMPT_FIELDS))

    def test_config_set_int_flags_share_registry_bounds(self):
        for name in ("candidates_per_round", "commit_every_rounds",
                     "verify_every_rounds", "checkpoint_every"):
            self.assertEqual(config_module.field_int_rule(name), (1, None))
        # 预算四键走 finite_number 谓词，不在 int_range 行——config-set 回落 lo=1
        self.assertIsNone(config_module.field_int_rule("max_rounds"))
        # max_blocked_in_a_row 注册下界是 0（=run 立即停机），不是正整数
        self.assertEqual(config_module.field_int_rule("max_blocked_in_a_row"), (0, None))

    def test_registry_defaults_pass_validation(self):
        # 全默认配置必须无告警通过整张注册表 walk（表本身的冒烟）
        config_module.validate_config(config_module.default_config(Path(".")))


class SaturationThresholdTests(RepoTest):
    """candidate-378 回归：type_saturation_threshold 显式 null（validator 容忍）
    曾退化成阈值 0 = 全类型饱和（评分全面打折、underused_types 恒空）。
    null/缺失/非 int 必须回落默认 2。"""

    def _init_goal_and_expand(self):
        self.run_state("init", "--expand-after-goals", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "G", "--round", "1")

    def test_effective_threshold_unit(self):
        self.assertEqual(ap_state.effective_saturation_threshold(None), 2)
        self.assertEqual(ap_state.effective_saturation_threshold({}), 2)
        self.assertEqual(
            ap_state.effective_saturation_threshold({"type_saturation_threshold": None}), 2)
        self.assertEqual(
            ap_state.effective_saturation_threshold({"type_saturation_threshold": 0}), 0)
        self.assertEqual(
            ap_state.effective_saturation_threshold({"type_saturation_threshold": 7}), 7)
        self.assertEqual(
            ap_state.effective_saturation_threshold({"type_saturation_threshold": "x"}), 2)

    def test_null_threshold_falls_back_to_default_not_zero(self):
        self._init_goal_and_expand()
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["type_saturation_threshold"] = None
        config_path.write_text(json.dumps(config), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        # null → 默认 2：零完成类型不饱和，underused 池保持可用
        self.assertEqual(data["expansion"]["saturated_types"], [])
        self.assertTrue(data["expansion"]["underused_types"])


class LedgerGuardTests(RepoTest):
    """wave9 三修复回归（candidate-379/380/384）：账本完整性——重复 id 干净
    失败、铸造跳过 stale next_id、begin-round 拒绝已完成候选、candidates_
    per_round 的 null 不再流入四个各说各话的读者。"""

    def _add_candidate(self):
        result = self.run_state(
            "backlog-add", "--title", "t", "--reason", "r",
            "--value", "3", "--effort", "1", "--type", "test")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def _write_backlog(self, backlog):
        path = self.repo / ".autopilot" / "backlog.json"
        path.write_text(json.dumps(backlog), encoding="utf-8")

    def _read_backlog(self):
        path = self.repo / ".autopilot" / "backlog.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_backlog_duplicate_id_fails_clean(self):
        self.run_state("init")
        self._add_candidate()
        backlog = self._read_backlog()
        backlog["candidates"].append(dict(backlog["candidates"][0]))
        self._write_backlog(backlog)
        refused = self.run_state("check", "--brief")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Invalid .autopilot/backlog.json", refused.stderr)
        self.assertIn("duplicate candidate id", refused.stderr)

    def test_mint_skips_stale_next_id(self):
        self.run_state("init")
        self._add_candidate()  # candidate-001，backlog.json 随首次写入落盘
        backlog = self._read_backlog()
        backlog["candidates"].append({
            "id": "candidate-003", "title": "restored", "reason": "merge artifact",
            "type": "test", "value": 3, "effort": 1, "risk": 1, "status": "completed",
        })
        backlog["next_id"] = 3  # 恢复/合并后典型的 stale：003 已在表
        self._write_backlog(backlog)
        result = self._add_candidate()
        self.assertIn("candidate-004", result.stdout)
        ids = [c["id"] for c in self._read_backlog()["candidates"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_begin_round_refuses_resolved_candidate(self):
        self.run_state("init")
        self._add_candidate()
        # picked-without-open-round 自轮13起被孤儿复位收编（candidate-398），
        # 守卫的拒绝面只剩 completed/blocked 两个真账本终态。
        for status, zh_word in (("completed", "已完成"), ("blocked", "受阻")):
            backlog = self._read_backlog()
            backlog["candidates"][0]["status"] = status
            self._write_backlog(backlog)
            refused = self.run_state(
                "begin-round", "--title", "r", "--reason", "x",
                "--candidate-id", "candidate-001")
            self.assertNotEqual(refused.returncode, 0, status)
            self.assertIn("状态已是 {}".format(zh_word), refused.stderr, status)
            self.assertIn("backlog-update --status pending", refused.stderr, status)
        # 复位 pending 后可正常拾取（守卫不误伤合法路径）
        backlog = self._read_backlog()
        backlog["candidates"][0]["status"] = "pending"
        self._write_backlog(backlog)
        opened = self.run_state(
            "begin-round", "--title", "r", "--reason", "x",
            "--candidate-id", "candidate-001")
        self.assertEqual(opened.returncode, 0, opened.stderr)

    def test_candidates_per_round_null_rejected(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["candidates_per_round"] = None
        config_path.write_text(json.dumps(config), encoding="utf-8")
        refused = self.run_state("check", "--brief")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("'candidates_per_round' must be a positive integer", refused.stderr)

    def test_max_same_type_null_disables_quota(self):
        self.run_state("init")
        for _ in range(5):
            self.run_state("backlog-add", "--title", "t", "--reason", "r",
                           "--value", "5", "--effort", "1", "--type", "test")
        config_path = self.repo / ".autopilot" / "config.json"

        def _rank_selected():
            out = self.run_state("backlog-rank", "--pending-only")
            entries = json.loads(out.stdout[out.stdout.find("["):])
            return [e for e in entries if e.get("selected")]

        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["max_same_type_per_round"] = None  # 文档口径：禁用配额
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(len(_rank_selected()), 4)  # 批宽 4 全满，无 type 截断
        config["max_same_type_per_round"] = 2
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.assertEqual(len(_rank_selected()), 2)  # 对照：默认配额生效

    def test_detect_verify_apply_refreshes_fingerprint(self):
        self.run_state("init")  # 先 init：脏树（pyproject）会被 init 拒绝
        (self.repo / "pyproject.toml").write_text(
            "[project]\nname = 't'\n", encoding="utf-8")
        result = self.run_state("detect-verify", "--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(
            (self.repo / ".autopilot" / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(config["check_commands"])
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(
            any("config.json changed since init" in w for w in data["warnings"]))

    def test_state_shape_validation_for_supply_keys(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["mining_runs"] = {}
        state_path.write_text(json.dumps(st), encoding="utf-8")
        refused = self.run_state("mine")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("Invalid .autopilot/state.json", refused.stderr)
        self.assertIn("'mining_runs' must be an array", refused.stderr)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["mining_runs"] = []
        st["expansion_waves"] = "oops"
        state_path.write_text(json.dumps(st), encoding="utf-8")
        refused2 = self.run_state("expansion-record", "--lens", "tests")
        self.assertNotEqual(refused2.returncode, 0)
        self.assertIn("'expansion_waves' must be an array", refused2.stderr)

    def test_deps_status_by_id_equivalent_to_rescan(self):
        backlog = {"candidates": [
            {"id": "a", "status": "completed", "depends_on": []},
            {"id": "b", "status": "pending", "depends_on": ["a"]},
            {"id": "c", "status": "pending", "depends_on": ["b", "ghost"]},
        ]}
        by_id = ap_state.candidates_by_id(backlog)
        for cid in ("a", "b", "c"):
            candidate = ap_state.find_candidate(backlog, cid)
            self.assertEqual(
                ap_state.candidate_deps_status(backlog, candidate),
                ap_state.candidate_deps_status(backlog, candidate, by_id=by_id), cid)
        # 语义锚：完成依赖就绪、未完成阻塞、缺失标记 missing
        self.assertEqual(ap_state.candidate_deps_status(backlog, by_id["b"]), ([], True))
        self.assertEqual(
            ap_state.candidate_deps_status(backlog, by_id["c"]),
            (["b (pending)", "ghost (missing)"], False))

    def test_finish_json_stdout_is_pure_json(self):
        self.run_state("init", "--max-rounds", "1")  # 一轮后停止条件即达，finish 过门
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--reason", "done", "--json", "--archive-reports")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)  # 信息行不得混入 stdout
        self.assertTrue(payload.get("ok", True))

    def test_picked_orphans_reconciled_at_begin(self):
        self.run_state("init")
        self._add_candidate()
        backlog = self._read_backlog()
        backlog["candidates"][0]["status"] = "picked"  # 崩溃残留：picked 但无开轮
        self._write_backlog(backlog)
        # 复位后成为 ready pending → 按有货 backlog 规则显式拾取，守卫放行
        opened = self.run_state(
            "begin-round", "--title", "r", "--reason", "x",
            "--candidate-id", "candidate-001")
        self.assertEqual(opened.returncode, 0, opened.stderr)  # 不再被反双拾守卫锁死
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        self.assertIsNotNone(st.get("current_round"))
        log_text = (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8")
        self.assertIn("picked orphans", log_text)  # 自愈留审计

    def test_deferred_paths_survive_history_trim(self):
        self.run_state("init")
        self.add_file("ci.yml", "on: push\n")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = []                  # 模拟百轮后窗口裁剪
        st["completed_rounds"] = 1          # 非首轮：脏树只 WARN 不拒
        st["deferred_paths"] = ["ci.yml"]   # 跨窗账本记得它是自产遗留
        state_path.write_text(json.dumps(st), encoding="utf-8")
        opened = self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.git("add", "ci.yml")
        committed = self.run_state("commit", "--summary", "flush own deferred product")
        self.assertEqual(committed.returncode, 0, committed.stderr)  # 不再误标硬拒
        self.assertNotIn("pre-existing", committed.stderr)

    def test_rotation_failure_degrades_to_append(self):
        # wave11 candidate-399：持久读者持有句柄时 Windows 的 os.replace 失败
        # ——本条审计必须照写（轮转推迟），取证链不断流。
        if sys.platform != "win32":
            self.skipTest("Windows handle-lock semantics")
        target = self.repo / ".autopilot" / "log.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("x" * 300, encoding="utf-8")
        with open(target, "r"):
            with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 200):
                with redirect_stderr(StringIO()):
                    ap_io.append_log(self.repo, "commit", "error", reason="must survive")
        self.assertIn("must survive", target.read_text(encoding="utf-8"))

    def test_goal_met_accepts_round_below_highest_after_trim(self):
        self.run_state("init", "--goal", "G", "--goal", "H")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = [{"round": 100, "status": "completed"}]  # 轮 30 已被裁剪
        st["completed_rounds"] = 100
        state_path.write_text(json.dumps(st), encoding="utf-8")
        ok = self.run_state("goal-met", "--goal", "G", "--round", "30")
        self.assertEqual(ok.returncode, 0, ok.stderr)  # ≤ 最高已完成轮：接受
        refused = self.run_state("goal-met", "--goal", "H", "--round", "101")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("highest completed: 100", refused.stderr)

    def test_secret_scan_json_carries_ok_and_message(self):
        # wave12 candidate-408：config.md 把 secret-scan 点名进 {ok,message}
        # 契约——JSON 消费者按文档取键不得 KeyError。
        self.run_state("init")
        clean = self.run_state("secret-scan", "--json")
        payload = json.loads(clean.stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("message", payload)
        # 假密钥运行时构造：整段 AKIA+16 位字面量会触发真实密钥扫描器拦提交
        # （实测），而拼接写法在写出的 leak.py 里必须仍是可匹配形态。
        fake_key = "AKIA" + "".join(chr(code) for code in range(66, 82))  # B..Q 共 16 位
        self.add_file("leak.py", content='KEY = "{}"\n'.format(fake_key))
        dirty = self.run_state("secret-scan", "--json")
        self.assertNotEqual(dirty.returncode, 0)
        payload2 = json.loads(dirty.stdout)
        self.assertFalse(payload2["ok"])
        self.assertEqual(len(payload2["findings"]), 1)

    def test_block_round_json_exposes_candidate_ids(self):
        self.run_state("init")
        self._add_candidate()
        self.run_state("begin-round", "--title", "r", "--reason", "x",
                       "--candidate-id", "candidate-001")
        result = self.run_state("block-round", "--reason", "blocked for test", "--json")
        payload = json.loads(result.stdout)
        # emit_result 将 data 平铺进顶层载荷
        self.assertEqual(payload["candidate_ids"], ["candidate-001"])
        self.assertEqual(payload["round"], 1)

    def test_mine_json_carries_message(self):
        self.run_state("init")
        result = self.run_state("mine", "--json")
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("message", payload)

    def test_lens_memory_and_wave_no_survive_window_trim(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["expansion_waves"] = [{"at": "2026-10-09T00:00:00+00:00", "lenses": ["tests"], "added": 0}]
        st["expansion_wave_seq"] = 25
        st["lenses_used_all"] = ["i18n", "tests"]  # i18n 属被裁剪的早期波
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["wave_no"], 25)  # 单调序号，不再冻结窗口尺寸
        self.assertIn("i18n", data["lenses_used"])
        self.assertNotIn("i18n", data["lenses_unused"])  # 不重报已用镜头

    def test_dashboard_counters_stay_monotonic(self):
        self.run_state("init", "--max-rounds", "200")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = [{"round": 150, "status": "completed"}]  # 窗口只剩 1 条
        st["completed_rounds"] = 150
        st["expansion_waves"] = [{"at": "2026-10-09T00:00:00+00:00", "lenses": ["tests"], "added": 0}]
        st["expansion_wave_seq"] = 25
        state_path.write_text(json.dumps(st), encoding="utf-8")
        from autopilot import dashboard_data as dd
        snapshot = dd.build_snapshot(self.repo)
        status = snapshot["status"]
        self.assertEqual(status["completed_rounds"], 150)  # 不再封顶窗口 1 条
        self.assertEqual(status["expansion_waves"], 25)    # 不再封顶窗口 20
        self.assertEqual(status["round_progress"]["remaining"], 50)  # 与停止门同分母

    def test_growth_walk_flags_trimmed_prefix(self):
        # wave11 candidate-406：窗口被裁剪时（首条 round>1），首块 stats 必须
        # 带 trimmed_prefix——前缀轮的 churn 不许伪装成首个窗口轮的产出。
        run_start = self.git("rev-parse", "HEAD").stdout.strip()
        (self.repo / "b.txt").write_text("one\n", encoding="utf-8")
        self.git("add", "b.txt")
        self.git("commit", "-q", "-m", "b")
        sha2 = self.git("rev-parse", "HEAD").stdout.strip()
        (self.repo / "c.txt").write_text("two\n", encoding="utf-8")
        self.git("add", "c.txt")
        self.git("commit", "-q", "-m", "c")
        sha3 = self.git("rev-parse", "HEAD").stdout.strip()
        from autopilot import dashboard_data as dd
        trimmed_history = [
            {"round": 2, "status": "completed", "commit_sha": sha2},
            {"round": 3, "status": "completed", "commit_sha": sha3},
        ]
        _, stats = dd.walk_round_anchors(self.repo, trimmed_history, run_start)
        self.assertTrue(stats[0]["trimmed_prefix"])
        self.assertFalse(stats[1]["trimmed_prefix"])
        whole_history = [
            {"round": 1, "status": "completed", "commit_sha": run_start},
            {"round": 2, "status": "completed", "commit_sha": sha2},
        ]
        _, stats2 = dd.walk_round_anchors(self.repo, whole_history, run_start)
        self.assertFalse(any(r.get("trimmed_prefix") for r in stats2))

    def test_seed_promotion_idempotent_after_crash(self):
        self.run_state("init", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "G", "--round", "1",
                       "--next-step", "follow up X")
        promoted = self.run_state(
            "backlog-add", "--from-seed", "seed-001",
            "--value", "3", "--effort", "1", "--type", "feature")
        self.assertEqual(promoted.returncode, 0, promoted.stderr)
        # 崩溃残留模拟：backlog 已落而 state 的种子标记写丢（回滚为 open）
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        for seed in st.get("goal_seeds") or []:
            if seed.get("id") == "seed-001":
                seed["status"] = "open"
        state_path.write_text(json.dumps(st), encoding="utf-8")
        # 开一波再触发崩溃重试：复用路径不得重复回填波次产量（candidate-445）
        self.run_state("expansion-record", "--lens", "tests")
        rerun = self.run_state(
            "backlog-add", "--from-seed", "seed-001",
            "--value", "3", "--effort", "1", "--type", "feature")
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertIn("candidate-001", rerun.stdout)  # 复用既有行，不铸新 id
        backlog = self._read_backlog()
        rows = [c for c in backlog["candidates"] if c.get("from_seed") == "seed-001"]
        self.assertEqual(len(rows), 1)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        # 幂等：复用路径不得回填 added（修复前此处置 1，幻影产量推迟枯竭判定）
        self.assertEqual(st["expansion_waves"][-1]["added"], 0)
        seed_status = next(s["status"] for s in st["goal_seeds"] if s["id"] == "seed-001")
        self.assertEqual(seed_status, "promoted")  # 种子标记补完

    def test_late_run_cut_sees_below_floor_observed(self):
        # wave13 candidate-416：尾期安全阀口径 = 有任何 observed 就绪（含
        # below-floor）——predicted 让位，选 below-floor 的 O1 而非预测 P1。
        entries = [
            {"id": "p1", "status": "pending", "ready": True, "below_floor": False,
             "score": 3.2, "origin": "predicted", "type": "feature"},
            {"id": "o1", "status": "pending", "ready": True, "below_floor": True,
             "score": 1.0, "origin": "observed", "type": "bugfix"},
        ]
        ap_state._mark_selection(entries, {"candidates_per_round": 2, "min_candidate_value": 3},
                                 progress=0.8)
        self.assertTrue(entries[1]["selected"])  # O1 入选
        self.assertEqual(entries[0].get("cut_reason"), "late_run")
        self.assertFalse(entries[0]["selected"])

    def test_sort_key_demotes_below_floor_at_equal_score(self):
        # wave13 candidate-418：同分时快赢排在主池之后（config.md 降位承诺）。
        backlog = {"candidates": [
            {"id": "candidate-001", "status": "pending", "ready": True,
             "title": "quick", "value": 2, "effort": 1, "risk": 1, "type": "bugfix"},
            {"id": "candidate-002", "status": "pending", "ready": True,
             "title": "main", "value": 4, "effort": 1, "risk": 1, "type": "bugfix"},
        ]}
        base = {"status": "pending", "ready": True, "origin": "observed", "id": "x"}
        equal_main = dict(base, score=1.5, below_floor=False, id="candidate-002")
        equal_quick = dict(base, score=1.5, below_floor=True, id="candidate-001")
        self.assertGreater(
            ap_state._rank_sort_key(equal_quick), ap_state._rank_sort_key(equal_main))
        # 分数仍主导：高分快赢压过低分主池（降位只在同分生效）
        high_quick = dict(base, score=2.8, below_floor=True, id="candidate-001")
        low_main = dict(base, score=0.1, below_floor=False, id="candidate-002")
        self.assertLess(
            ap_state._rank_sort_key(high_quick), ap_state._rank_sort_key(low_main))

    def test_boundary_fields_use_round_number_space(self):
        # wave13 candidate-419：轮 5 aborted（耗号不进计数器）后，边界字段必须
        # 站在轮号空间——next_commit_round=10（下一个将关闭的轮 6 之后的边界），
        # 修复前锚 completed_total+1=5，指向已发生的号。
        self.run_state("init", "--commit-every-rounds", "5", "--verify-every-rounds", "3")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = [{"round": i, "status": "completed"} for i in (1, 2, 3, 4)]
        st["history"].append({"round": 5, "status": "aborted"})
        st["completed_rounds"] = 4
        st["round_seq"] = 5
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["next_commit_round"], 10)
        self.assertEqual(data["next_verify_round"], 6)

    def test_checkpoint_boundary_warns(self):
        # wave13 candidate-420：下一轮撞上 checkpoint 界时必须出声（此前唯一
        # 无绊线的安全特性）。
        self.run_state("init", "--checkpoint-every", "3")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["round_seq"] = 2
        st["completed_rounds"] = 2
        st["history"] = [{"round": 1, "status": "completed"}, {"round": 2, "status": "completed"}]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("checkpoint" in w.lower() for w in data["warnings"]))

    def test_mine_hint_defers_to_expansion_when_exhausted(self):
        # wave14 candidate-423：连续两轮零新（exhausted=true）后 action_hint
        # 不再降到 mine——本 run 实况亲历的卡死提示。
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["mining_runs"] = [
            {"apply": True, "findings": 0, "new": 0},
            {"apply": True, "findings": 0, "new": 0},
        ]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["action_hint"], "expand")
        self.assertTrue(any("Deep Expansion" in w for w in data["warnings"]))
        self.assertFalse(any("mine --apply" in w for w in data["warnings"]))
        # 对照：单轮零新未 exhaustion 且 findings>applied（stale）时仍教 mine
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["mining_runs"] = [{"apply": True, "findings": 58, "new": 0}]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["action_hint"], "mine")

    def test_scan_swallowed_skips_own_docstring(self):
        # wave14 candidate-427：scan_swallowed 的 docstring 含两种示例形态，
        # 无自指守卫时每次 mine 铸两条垃圾候选。
        from autopilot import miner
        findings = miner.scan_swallowed(Path(autopilot.__file__).parent)
        self.assertFalse(
            any((f.get("file") or "").endswith("miner.py") for f in findings))

    def test_pytest_discovery_walks_nested_layouts(self):
        # wave14 candidate-428：scripts/test_*.py 与 tests/unit/ 深层布局
        # 曾返回「无测试」——实机即本仓库（detect-verify 曾返回空）。
        from autopilot.verify import _has_pytest_test_files
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts" / "test_tool.py").write_text(
            "def test_a():\n    pass\n", encoding="utf-8")
        self.assertTrue(_has_pytest_test_files(self.repo))
        # *_test.py 约定（candidate-444）：stem 判定，name 判定曾永假
        alt = Path(tempfile.mkdtemp(prefix="autopilot-verify-alt-"))
        self.addCleanup(shutil.rmtree, alt, ignore_errors=True)
        (alt / "auth_test.py").write_text("def test_b():\n    pass\n", encoding="utf-8")
        self.assertTrue(_has_pytest_test_files(alt))
        empty = Path(tempfile.mkdtemp(prefix="autopilot-verify-"))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        self.assertFalse(_has_pytest_test_files(empty))

    def test_detect_agent_canonical_homes(self):
        # wave14 candidate-426：真装机的规范家目录（~/.claude/CLAUDE.md 等）
        # 曾因探 ~/.CLAUDE.md 这种不存在的拼名而降级 generic。
        from autopilot.agent import detect_agent
        home = Path(tempfile.mkdtemp(prefix="autopilot-agent-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / ".claude").mkdir()
        (home / ".claude" / "CLAUDE.md").write_text("", encoding="utf-8")
        clean_env = dict(os.environ)
        for key in ("AUTOPILOT_AGENT", "ANTIGRAVITY", "ANTIGRAVITY_AGENT", "AGY_SESSION", "AGY_ACCOUNT",
                    "OPENCODE", "CLAUDE_CODE", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX"):
            clean_env.pop(key, None)
        with mock.patch.dict(os.environ, clean_env, clear=True):
            agent, by = detect_agent(str(self.repo), home=str(home))
        self.assertEqual(agent, "claude-code")
        self.assertTrue(by.startswith("home:"))

    def test_smoke_recommendation_requires_lint_script(self):
        # wave14 candidate-429：无 lint 键的 package.json 不再荐 npm run lint
        # （采纳后每轮冒烟都红）。
        from autopilot.verify import detect_smoke_commands
        (self.repo / "package.json").write_text(
            json.dumps({"name": "x", "scripts": {"test": "tape"}}), encoding="utf-8")
        signals = detect_smoke_commands(str(self.repo))
        self.assertNotIn(("node", "npm run lint"), signals)

    def test_docs_drift_dedup_keeps_per_reference(self):
        # wave14 candidate-430：docs-drift 去重键曾只按文件塌缩——同一 README
        # 的 N 条断链应各自存活（evidence 含缺失路径）。
        from autopilot.miner import filter_new_findings
        findings = [
            {"kind": "docs-drift", "file": "README.md",
             "evidence": "README.md: references scripts/a.py", "title": "t1",
             "reason": "r", "value": 3, "effort": 1, "type": "bugfix"},
            {"kind": "docs-drift", "file": "README.md",
             "evidence": "README.md: references scripts/b.py", "title": "t2",
             "reason": "r", "value": 3, "effort": 1, "type": "bugfix"},
        ]
        survivors = filter_new_findings(findings, [])
        self.assertEqual(len(survivors), 2)

    def test_phase_report_trim_and_archive_are_run_scoped(self):
        # wave17 candidate-434：上役遗留的 phase-report 不参与本 run 修剪
        # （不再挤删新报告），也不被 --archive-reports 归档成本 run 记录。
        import time as _time
        self.run_state("init")
        ap_dir = self.repo / ".autopilot"
        old_report = ap_dir / "phase-report-round-40.md"
        old_report.write_text("stale previous run", encoding="utf-8")
        old_mtime = _time.time() - 3600
        import os as _os
        _os.utime(old_report, (old_mtime, old_mtime))
        # 直接驱动报告写入（complete 每 10 轮才触发）：本 run 写 round-10，
        # 上役遗留 round-40 共存但互不挤删
        state = ap_state.load_state(self.repo)
        state["completed_rounds"] = 10
        config = config_module.load_config(self.repo)
        ap_state.write_phase_report(self.repo, state, config)
        self.assertTrue((ap_dir / "phase-report-round-10.md").exists())
        self.assertTrue(old_report.exists())
        result = self.run_state("finish", "--reason", "done", "--archive-reports", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        archived = self.repo / "docs" / "autopilot"
        self.assertFalse((archived / "phase-report-round-40.md").exists())
        self.assertTrue((archived / "phase-report-round-10.md").exists())

    def test_report_counts_include_aborted_rounds(self):
        # wave17 candidate-435：aborted 占历史一行但不进计数器——报告补一行
        # 使计数与历史表可对账。
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.run_state("cancel-round", "--reason", "probe")  # aborted
        report = self.run_state("report")
        self.assertIn("空转取消: 1", report.stdout)

    def test_stop_server_liveness_probe_before_kill(self):
        # wave16 candidate-433：记录已死（重启后 PID 重用场景）只清记录，
        # 不 taskkill 重用 PID 的无辜进程。
        from autopilot import dashboard as ap_dashboard
        self.assertFalse(ap_dashboard.stop_server(self.repo))  # 无记录
        info_path = ap_dashboard._info_path(self.repo)
        info_path.parent.mkdir(parents=True, exist_ok=True)
        info_path.write_text('{"pid": 4000000000, "port": 1}', encoding="utf-8")
        # 死 pid + 必拒端口：探活失败 → 只清记录不 kill（旧实现会 taskkill）
        self.assertTrue(ap_dashboard.stop_server(self.repo))
        self.assertFalse(info_path.exists())

    def test_report_predicted_subaccount_shows_sample_size(self):
        # wave17 candidate-436：调 max_predicted 的闭环需要 review 样本量。
        self.run_state("init", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "G", "--round", "1", "--next-step", "X")
        self.run_state("backlog-add", "--from-seed", "seed-001",
                       "--value", "3", "--effort", "1", "--type", "feature")
        # 补一条已完成预测候选，让预测子账段渲染
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        backlog["candidates"].append({
            "id": "candidate-090", "origin": "predicted", "status": "completed",
            "title": "done prediction", "value": 4, "effort": 1, "risk": 1,
            "type": "feature", "review_score": 5, "round": 1,
        })
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")
        report = self.run_state("report")
        # 样本量字段出现在预测子账行（[0-9] 避开转义层）
        self.assertRegex(report.stdout, "review 样本 [0-9]+/[0-9]+")

    def test_cache_key_clock_bucket_changes_every_30s(self):
        # wave18 candidate-439（轮 33 修复的二次审查）：时钟桶必须进键——
        # 同桶内命中缓存，跨桶触发重建（倒计时刷新的最小粒度）。
        from autopilot import dashboard as ap_dashboard
        with mock.patch.object(ap_dashboard.time, "time", return_value=1000.0):
            key_a = ap_dashboard._cache_key(self.repo)
        with mock.patch.object(ap_dashboard.time, "time", return_value=1010.0):
            key_b = ap_dashboard._cache_key(self.repo)
        with mock.patch.object(ap_dashboard.time, "time", return_value=1031.0):
            key_c = ap_dashboard._cache_key(self.repo)
        self.assertEqual(key_a, key_b)   # 同 30s 桶
        self.assertNotEqual(key_a, key_c)  # 跨桶

    def test_mint_skips_only_collisions_keeps_gap(self):
        # wave18 candidate-439（轮 4 修复的二次审查）：next_id 高于现有最大
        # id 的合法间隙必须保留——跳号只针对真实碰撞。
        self.run_state("init")
        self._add_candidate()  # 候选文件随首次写入落盘
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        backlog["candidates"].append({
            "id": "candidate-003", "title": "t", "type": "test", "value": 3,
            "effort": 1, "risk": 1, "status": "completed"})
        backlog["next_id"] = 10  # 10 与 3 之间的空号是有意的
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")
        result = self.run_state(
            "backlog-add", "--title", "t2", "--reason", "r",
            "--value", "3", "--effort", "1", "--type", "test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("candidate-010", result.stdout)  # 不回填间隙
        ids = [c["id"] for c in json.loads(
            backlog_path.read_text(encoding="utf-8"))["candidates"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_report_lang_override_not_polluted_by_aborted_block(self):
        # wave18 F1（candidate-440，轮35 引入的回归）：report --lang en 的
        # 英文报告在含 aborted 轮时不得后半反转成中文状态标签。
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.run_state("cancel-round", "--reason", "probe")  # aborted
        self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        report = self.run_state("report", "--lang", "en")
        self.assertIn("completed: 1", report.stdout)
        self.assertNotIn("已完成", report.stdout)
        self.assertIn("aborted", report.stdout)

    def test_report_lang_override_not_polluted_by_windowed_note(self):
        # #440 同款回归复活（round-45）：history≥HISTORY_LIMIT 时窗口注记
        # 位点曾用 cfg 重绑 zh，--lang en 报告自注记行起整体反转成中文。
        # zh 一律只认 lang 参数派生值；zh 缺省运行行为保持不变。
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        entry = (st.get("history") or [{}])[0]
        self.assertTrue(entry)  # 前置：真实轮已在历史中
        st["history"] = [dict(entry, round=i + 1, title="t{}".format(i + 1))
                         for i in range(ap_io.HISTORY_LIMIT)]
        state_path.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        en = self.run_state("report", "--lang", "en")
        self.assertIn("(windowed: showing the last", en.stdout)
        self.assertNotIn("窗口注记", en.stdout)
        self.assertNotIn("已完成", en.stdout)  # 注记后的历史表标签不得被连带污染
        zh = self.run_state("report")
        self.assertIn("窗口注记", zh.stdout)
        self.assertIn("已完成", zh.stdout)

    def test_report_repo_line_basename_only(self):
        # 报告/复盘随 run 归档进公开仓（docs/autopilot/），仓库行只落
        # basename——原样落 str(repo) 会把本机绝对路径带进公开仓。
        self.run_state("init")
        report = self.run_state("report")
        self.assertIn(self.repo.name, report.stdout)
        self.assertNotIn(str(self.repo), report.stdout)

    def test_goal_met_no_auto_context_still_records_event(self):
        # wave18 candidate-441：--no-auto-context 跳的是自动上下文不是验证
        # 事件——与 --round 组合曾静默不落账，目标永久 unverified。
        self.run_state("init", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state(
            "goal-met", "--goal", "G", "--round", "1", "--no-auto-context")
        self.assertEqual(result.returncode, 0, result.stderr)
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        events = [e for e in st.get("goal_events") or [] if e.get("goal") == "G"]
        self.assertEqual(len(events), 1)
        self.assertFalse(events[0].get("unverified"))  # 锚定验证真实落账
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(data["goals_met"])

    def test_goal_met_no_auto_context_message_names_blanked_context(self):
        # wave18 F3 遗留修复：--no-auto-context 把四个上下文字段置空是显式
        # 语义，成功消息必须说破，否则空表被误读为「该轮无产物」。
        self.run_state("init", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        blanked = self.run_state(
            "goal-met", "--goal", "G2", "--round", "1", "--no-auto-context")
        self.assertEqual(blanked.returncode, 0, blanked.stderr)
        self.assertIn("context blanked", blanked.stdout)
        self.assertIn("--no-auto-context", blanked.stdout)
        full = self.run_state("goal-met", "--goal", "G3", "--round", "1")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertNotIn("context blanked", full.stdout)

    def test_seed_reuse_warns_on_discarded_fields(self):
        # wave18 candidate-443：幂等复用丢弃调用方新字段必须出声。
        self.run_state("init", "--goal", "G")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "G", "--round", "1", "--next-step", "X")
        self.run_state("backlog-add", "--from-seed", "seed-001",
                       "--value", "3", "--effort", "1", "--type", "feature")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        for seed in st.get("goal_seeds") or []:
            if seed.get("id") == "seed-001":
                seed["status"] = "open"
        state_path.write_text(json.dumps(st), encoding="utf-8")
        rerun = self.run_state(
            "backlog-add", "--from-seed", "seed-001", "--title", " Brand new plan",
            "--value", "5", "--effort", "1", "--type", "feature")
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertIn("Crash-recovery reuse", rerun.stderr)

    def test_log_rotation_recovers_after_reader_releases(self):
        # wave18 对抗审查 A3：读者压持期间轮转推迟（candidate-399），释放后
        # 下一次超限 append 必须真正轮转——钉「推迟态可恢复」与条目不丢。
        if sys.platform != "win32":
            self.skipTest("Windows handle-lock semantics")
        target = self.repo / ".autopilot" / "log.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("x" * 300, encoding="utf-8")
        handle = open(target, "r")
        with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 200):
            with redirect_stderr(StringIO()):
                ap_io.append_log(self.repo, "event", "warn", note="deferred-1")
        handle.close()  # 读者释放
        with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 200):
            with redirect_stderr(StringIO()):
                ap_io.append_log(self.repo, "event", "warn", note="after-release")
        self.assertTrue(target.with_name(target.name + ".1").exists())  # 恢复轮转
        text = target.read_text(encoding="utf-8")
        self.assertIn("after-release", text)
        self.assertIn("deferred-1", target.with_name(
            target.name + ".1").read_text(encoding="utf-8"))  # 推迟期条目已归档

    def test_read_and_check_expose_aborted_rounds(self):
        # wave20 candidate-451：机读接口补 aborted 派生计数——counters+aborted
        # 与 round_seq 无缝对账。
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.run_state("cancel-round", "--reason", "probe")  # aborted
        read_payload = json.loads(self.run_state("read").stdout)
        self.assertEqual(read_payload["aborted_rounds"], 1)
        self.assertEqual(
            read_payload["aborted_rounds"]
            + read_payload["completed_rounds"]
            + read_payload["blocked_rounds"]
            + read_payload["cancelled_rounds"]
            + read_payload["reverted_rounds"],
            read_payload["round_seq"])
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["aborted_rounds"], 1)

    def test_deferred_paths_ledger_exit_and_reentry(self):
        # wave21 candidate-452：ledger 出账（提交后）/再入账（重新编辑）的
        # 完整生命周期——只进不出的回归会让真用户编辑被静默吸收进轮提交。
        self.run_state("init", "--commit-every-rounds", "2")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["completed_rounds"] = 1  # 非首轮
        state_path.write_text(json.dumps(st), encoding="utf-8")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        (self.repo / "a.py").write_text("v1" + chr(10), encoding="utf-8")
        self.run_state("complete-round", "--summary", "defer a.py")
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st["deferred_paths"], ["a.py"])  # 入账
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.git("add", "a.py")
        self.run_state("commit", "--summary", "flush")
        self.run_state("complete-round", "--summary", "close r2")
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st["deferred_paths"], [])  # 出账：已提交即出
        # 再入账：出账后对同一文件的再次遗留重新入账（生命周期闭环）
        self.run_state("begin-round", "--title", "r3", "--reason", "x")
        (self.repo / "a.py").write_text("v2" + chr(10), encoding="utf-8")
        self.run_state("complete-round", "--summary", "re-defer a.py")
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st["deferred_paths"], ["a.py"])

    def test_classic_ranking_honors_saturation_threshold(self):
        # wave21 candidate-453：candidate-438 的 null 修复在 classic 分支的
        # 防线——阈值经 effective_saturation_threshold 传入 0.85 幂衰减。
        backlog = {"candidates": [
            {"id": "done1", "origin": "observed", "status": "completed",
             "type": "bugfix", "value": 4, "effort": 1},
            {"id": "done2", "origin": "observed", "status": "completed",
             "type": "bugfix", "value": 4, "effort": 1},
            {"id": "pbug", "origin": "observed", "status": "pending",
             "type": "bugfix", "value": 4, "effort": 1, "risk": 1},
            {"id": "pfeat", "origin": "observed", "status": "pending",
             "type": "feature", "value": 4, "effort": 1, "risk": 1},
        ]}
        ranked = ap_state.rank_candidates(
            backlog, {"ranking_mode": "classic", "type_saturation_threshold": 1})
        by_id = {e["id"]: e for e in ranked}
        self.assertEqual(by_id["pfeat"]["score_breakdown"]["saturation_factor"], 1.0)
        self.assertAlmostEqual(
            by_id["pbug"]["score_breakdown"]["saturation_factor"], 0.85)
        self.assertLess(ranked.index(by_id["pbug"]), 10**9)  # 存在性
        self.assertGreater(
            ranked.index(by_id["pfeat"]), -1)

    def test_smoke_recommendation_python_branch(self):
        # wave21 candidate-454：pyproject.toml → compileall 冒烟建议。
        from autopilot.verify import detect_smoke_commands
        (self.repo / "pyproject.toml").write_text(
            "[project]" + chr(10) + "name = 't'" + chr(10), encoding="utf-8")
        signals = detect_smoke_commands(str(self.repo))
        self.assertIn(("python", "python -m compileall -q ."), signals)

    def test_unicode_entry_survives_rotation_archive(self):
        # wave21 candidate-455：unicode 经 os.replace 进 .1 归档后读回完好
        # （append 编码回归在 Windows 是 ValueError，不被软失败捕获即崩）。
        target = self.repo / ".autopilot" / "log.jsonl"
        target.parent.mkdir(parents=True)
        target.write_text("x" * 300, encoding="utf-8")
        with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 200):
            with redirect_stderr(StringIO()):
                ap_io.append_log(self.repo, "begin-round", "success", note="注册表轮")
        # 首次 append 即越过阈值：旧内容进 .1，unicode 落在新的 live 文件
        self.assertIn("注册表轮", target.read_text(encoding="utf-8"))
        self.assertIn("x", target.with_name(target.name + ".1").read_text(encoding="utf-8"))

    def test_config_set_budget_domains_match_init(self):
        # wave12 candidate-409：同一字段两扇门同域——max_rounds 收 0（立即
        # 停机）、max_minutes 收小数，与 init/validator 一致。
        self.run_state("init")
        zero = self.run_state("config-set", "--max-rounds", "0")
        self.assertEqual(zero.returncode, 0, zero.stderr)
        self.assertEqual(self.read_json("config.json")["max_rounds"], 0)
        frac = self.run_state("config-set", "--max-minutes", "0.5")
        self.assertEqual(frac.returncode, 0, frac.stderr)
        self.assertEqual(self.read_json("config.json")["max_minutes"], 0.5)
        negative = self.run_state("config-set", "--max-rounds", "-1")
        self.assertNotEqual(negative.returncode, 0)
        self.assertIn("non-negative integer", negative.stderr)

    def test_predicted_calibration_uses_avg_value_not_count(self):
        # wave13 candidate-414：校准 = review_avg / avg_value（与观测侧同式）。
        # 修复前除以完成次数：6 完成评 4 值 4 → 0.67（应 1.0），管线越长折扣越狠。
        backlog = {"candidates": [
            {"id": "p{}".format(i), "origin": "predicted", "status": "completed",
             "value": 4, "effort": 1, "review_score": 4} for i in range(6)
        ]}
        account = ap_state.compute_predicted_account(backlog)
        self.assertEqual(account["calibration"], 1.0)
        # 高分记录 → 加成上限 1.5；低分记录 → 折扣下限 0.6
        backlog_hi = {"candidates": [
            {"id": "q", "origin": "predicted", "status": "completed",
             "value": 2, "effort": 1, "review_score": 5} for _ in range(4)
        ]}
        self.assertEqual(
            ap_state.compute_predicted_account(backlog_hi)["calibration"], 1.5)
        backlog_lo = {"candidates": [
            {"id": "r", "origin": "predicted", "status": "completed",
             "value": 5, "effort": 1, "review_score": 2} for _ in range(4)
        ]}
        self.assertEqual(
            ap_state.compute_predicted_account(backlog_lo)["calibration"], 0.6)

    def test_mark_selection_cutoff_fires_all_below_floor(self):
        # wave13 candidate-415：收尾期只剩快赢时 40% 截断曾永不生效（base 恒
        # None），Q2/Q3 被当同侪全选——文档口径应截到 [Q1]。
        entries = [
            {"id": "q1", "status": "pending", "ready": True, "below_floor": True,
             "score": 1.2, "origin": "observed", "type": "bugfix"},
            {"id": "q2", "status": "pending", "ready": True, "below_floor": True,
             "score": 0.4, "origin": "observed", "type": "bugfix"},
            {"id": "q3", "status": "pending", "ready": True, "below_floor": True,
             "score": 0.3, "origin": "observed", "type": "bugfix"},
        ]
        ap_state._mark_selection(entries, {"candidates_per_round": 4, "min_candidate_value": 3})
        self.assertTrue(entries[0]["selected"])
        self.assertEqual(entries[1].get("cut_reason"), "cutoff")
        self.assertFalse(entries[1]["selected"])
        self.assertFalse(entries[2]["selected"])

    def test_goal_chain_bonus_normalizes_goal_text(self):
        # wave13 candidate-417：NFC/零宽/空白差异不得吞掉 ≤1.08 平局裁决加成。
        goal = "修复登录超时"
        zero_width = goal + "​"
        backlog = {"candidates": [
            {"id": "a", "origin": "observed", "status": "pending",
             "title": "t", "value": 4, "effort": 1, "risk": 1, "type": "bugfix",
             "based_on": zero_width},
        ]}
        ranked = ap_state.rank_candidates(
            backlog, {"goals": [goal]}, completed_goals=[goal + " "])
        breakdown = ranked[0]["score_breakdown"]
        self.assertEqual(breakdown.get("goal_chain_factor"), 1.08)

    def test_secret_patterns_cover_common_ci_credentials(self):
        # wave12 candidate-413：四种常见 CI/配置密钥形态必须命中
        from autopilot.secrets import SECRET_PATTERNS
        import re as _re
        # 样例运行时拼接：测试源码里的完整密钥形态会触发真扫描器拦提交
        # （round-18 同款教训），断形书写、成形匹配。
        filler = "AbCdEfGhIjKlMnOpQrStUv"
        samples = [
            "https://hooks.slack.com/services/" + "T0/B0/" + filler + filler,
            "password: glpat-" + filler + filler,
            'client_secret = "GOCSPX-' + filler + filler + '"',
            "PYPI_TOKEN: pypi-AgEIcHlwaS5vcmc" + filler + filler + filler,
            "NPM_TOKEN=npm_" + filler + filler + filler + "1234",
        ]
        for sample in samples:
            self.assertTrue(
                any(_re.search(p, sample) for p in SECRET_PATTERNS),
                "no pattern matched: {}".format(sample[:40]))

    def test_autopilot_path_match_is_case_insensitive(self):
        # wave12 candidate-411：大小写不敏感盘上 `.Autopilot` 即 `.autopilot`
        self.assertTrue(ap_io._is_autopilot_path(".Autopilot/state.json"))
        self.assertTrue(ap_io._is_autopilot_path(".AUTOPILOT"))
        self.assertTrue(ap_io._is_autopilot_path(".autopilot/state.json"))
        self.assertFalse(ap_io._is_autopilot_path("src/.autopilot_like.py"))

    def test_round_progress_remaining_matches_stop_gate(self):
        self.run_state("init", "--max-rounds", "5")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.run_state("cancel-round", "--reason", "probe")  # 零工作 → aborted
        data = json.loads(self.run_state("check", "--brief").stdout)
        rp = data["round_progress"]
        self.assertEqual(rp["round_seq"], 1)  # 序号推进
        self.assertEqual(rp["remaining"], 5)  # 停止门分母：aborted 不烧预算

    def test_expansion_wave_added_backfilled(self):
        self.run_state("init")
        self.run_state("expansion-record", "--lens", "tests")
        added = self.run_state(
            "backlog-add", "--title", "a", "--reason", "r", "--value", "3",
            "--effort", "1", "--type", "test", "--origin", "expansion",
            "--evidence", "file.py:1 probe")
        self.assertEqual(added.returncode, 0, added.stderr)
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st["expansion_waves"][-1]["added"], 1)
        st["mining_runs"] = [{"apply": True, "findings": 0, "new": 0},
                             {"apply": True, "findings": 0, "new": 0}]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(data["mining"]["exhausted"])  # 波次仍在产出 → 不算枯竭
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["expansion_waves"][-1]["added"] = 0
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(data["mining"]["exhausted"])  # 对照：零产出 + 零新增 mine


class NextImprovementSectionTests(RepoTest):
    """wave18 F2 遗留修复：report/retro 的「下一步建议」必须与调度器一致——
    优先取本批 selected 榜首；全部落选时回退榜首并标注 cut_reason。
    此前恒取 ready[0]，调度器刚以 late_run/quota 拒绝的候选仍被推荐。"""

    def _seed(self, origin_a="predicted", origin_b="observed", ranking_mode=None):
        argv = ["init", "--goal", "G"]
        if ranking_mode:
            argv += ["--ranking-mode", ranking_mode]
        self.run_state(*argv)
        added = self.run_state(
            "backlog-add", "--title", "Pred top", "--value", "5",
            "--effort", "1", "--type", "feature",
            "--origin", origin_a, "--evidence", "docs/spec.md:1")
        self.assertEqual(added.returncode, 0, added.stderr)
        added = self.run_state(
            "backlog-add", "--title", "Observed second", "--value", "3",
            "--effort", "2", "--type", "bugfix", "--origin", origin_b)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.run_state("config-set", "--max-rounds", "2")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["completed_rounds"] = 2  # progress = 1.0 → late_run 阀门生效
        state_path.write_text(json.dumps(st), encoding="utf-8")

    def _set_cfg(self, **kwargs):
        # config-set 未暴露的配额键（max_predicted_per_round）走配置直写：
        # 注册表 int_range(0, None) 允许 0，load_config 会走完整校验。
        path = self.repo / ".autopilot" / "config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg.update(kwargs)
        path.write_text(json.dumps(cfg), encoding="utf-8")

    @staticmethod
    def _section(text, header):
        out, grab = [], False
        for line in text.splitlines():
            if line.startswith("## "):
                grab = line.strip() == header
                continue
            if grab:
                out.append(line)
        return "\n".join(out)

    def test_report_next_prefers_scheduler_selection(self):
        # late_run 切 predicted：榜首 candidate-001 被 cut=late_run，
        # 观测候选 candidate-002 才是调度器本批 selected——报告须推荐后者。
        self._seed()
        report = self.run_state("report", "--lang", "en").stdout
        section = self._section(report, "## Next likely improvement")
        self.assertIn("candidate-002", section)
        self.assertNotIn("candidate-001", section)
        self.assertNotIn("cut=", section)

    def test_report_next_annotates_cut_when_batch_refused(self):
        # max_predicted=0：ready 池全是 predicted → 本批空选，回退榜首时
        # 必须把落选原因写在明面上，而不是装作调度器推荐了它。
        self._seed(origin_a="predicted", origin_b="predicted")
        self._set_cfg(max_predicted_per_round=0)
        report = self.run_state("report", "--lang", "en").stdout
        section = self._section(report, "## Next likely improvement")
        self.assertIn("cut=quota", section)
        self.assertIn("candidate-001", section)

    def test_retro_next_prefers_scheduler_selection(self):
        self._seed()
        retro = self.run_state("retrospective", "--lang", "zh").stdout
        section = self._section(retro, "## 下一步建议")
        self.assertIn("candidate-002", section)
        self.assertNotIn("candidate-001", section)

    def test_retro_next_annotates_cut_when_batch_refused(self):
        # max_predicted=0 且 ready 池全是 predicted：本批空选，retro 回退
        # 榜首时同样必须亮出落选原因。
        self._seed(origin_a="predicted", origin_b="predicted")
        self._set_cfg(max_predicted_per_round=0)
        retro = self.run_state("retrospective", "--lang", "zh").stdout
        self.assertIn("cut=quota", self._section(retro, "## 下一步建议"))

    def test_classic_mode_keeps_top_without_annotation(self):
        # classic 不跑 _mark_selection：无 selected/cut_reason 可言，
        # 行为必须原样（榜首、无标注）——修复不得泄漏进 classic。
        self._seed(origin_a="predicted", origin_b="observed", ranking_mode="classic")
        report = self.run_state("report", "--lang", "en").stdout
        section = self._section(report, "## Next likely improvement")
        self.assertIn("candidate-001", section)
        self.assertNotIn("cut=", section)


class TypeStatsDriftTests(RepoTest):
    """candidate-450 历史病灶的根因守卫：state.type_stats 快照与 backlog
    完成账本曾静默差 5（358 vs 363），复盘曾无条件优先采信快照。三层防线：
    retro 恒现算（真值层）、check 暴露 drift + 警告（检测面）、begin-round
    重算落盘 + warn 审计（自愈点，check 保持只读契约）。"""

    def _seed_drift(self):
        """2 条 bugfix 候选手翻 completed，快照留在 0 completed 的漂移态。"""
        self.run_state("init", "--goal", "G")
        for title in ("a", "b"):
            added = self.run_state(
                "backlog-add", "--title", title, "--value", "3", "--effort", "1",
                "--type", "bugfix", "--evidence", "docs/x.md:1")
            self.assertEqual(added.returncode, 0, added.stderr)
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        for candidate in backlog["candidates"]:
            candidate["status"] = "completed"
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")

    def test_drift_function_sync_reports_empty(self):
        self.run_state("init")
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        # backlog.json 惰性创建：init 后可能尚不存在，纯函数吃 dict
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = (
            json.loads(backlog_path.read_text(encoding="utf-8"))
            if backlog_path.exists() else {"candidates": []})
        self.assertEqual(ap_state.type_stats_drift(st, backlog), {})

    def test_drift_function_reports_signed_delta(self):
        self._seed_drift()
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        backlog = json.loads(
            (self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8"))
        self.assertEqual(
            ap_state.type_stats_drift(st, backlog),
            {"bugfix": {"completed": 2, "blocked": 0}})
        # 对照：快照缺失（旧 run）按全量漂移处理，让自愈路径补齐
        st.pop("type_stats", None)
        self.assertEqual(
            ap_state.type_stats_drift(st, backlog),
            {"bugfix": {"completed": 2, "blocked": 0}})

    def test_check_exposes_drift_and_warning(self):
        self._seed_drift()
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(
            data["type_stats_drift"], {"bugfix": {"completed": 2, "blocked": 0}})
        self.assertTrue(any("type_stats" in w for w in data["warnings"]))
        # 对照组：同步态键恒存在且为空（消费方键存在性检查不翻转）
        st_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(st_path.read_text(encoding="utf-8"))
        st["type_stats"] = ap_state.compute_type_stats(
            json.loads((self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8")))
        st_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["type_stats_drift"], {})

    def test_begin_round_reconciles_drift_with_warn_audit(self):
        self._seed_drift()
        result = self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.assertEqual(result.returncode, 0, result.stderr)
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(
            st["type_stats"],
            ap_state.compute_type_stats(json.loads(
                (self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8"))))
        self.assertEqual(st["type_stats"]["bugfix"]["completed"], 2)
        log = (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8")
        self.assertTrue(any(
            '"type-stats-drift reconciled"' in line and '"warn"' in line
            for line in log.splitlines()))

    def test_retro_computes_fresh_not_snapshot(self):
        # 病灶本体：快照 0 completed、backlog 2 completed——复盘表必须
        # 显示 2（真值），不再优先采信漂移快照。
        self._seed_drift()
        retro = self.run_state("retrospective", "--lang", "zh").stdout
        self.assertRegex(retro, r"\| bugfix \| 2 \| 0 \|")


class SupplyMixTests(RepoTest):
    """1.16 机制三：供给配比可见性。三件套——_close_round 的
    candidate_types 快照（事后 backlog 编辑不可篡改）、check 的滚动 8 轮
    feature 零产出告警、retro 的全 run origin 结算段。"""

    def _seed_completed_history(self, window_types, with_pending=True):
        """手写 history：window_types 是每条 completed 条目的候选类型快照
        （None=旧条目无快照，走 candidate_ids 回退）。"""
        self.run_state("init", "--goal", "G")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = [
            {"round": i + 1, "status": "completed", "title": "r{}".format(i + 1),
             "summary": "s", "candidate_types": types}
            if types is not None else
            {"round": i + 1, "status": "completed", "title": "r{}".format(i + 1),
             "summary": "s"}
            for i, types in enumerate(window_types)
        ]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        if with_pending:
            added = self.run_state(
                "backlog-add", "--title", "more patching", "--value", "3",
                "--effort", "1", "--type", "bugfix", "--evidence", "docs/x.md:1")
            self.assertEqual(added.returncode, 0, added.stderr)

    def test_close_round_snapshots_candidate_types(self):
        self.run_state("init", "--goal", "G")
        for title, ctype in (("fix a", "bugfix"), ("grow b", "feature")):
            added = self.run_state(
                "backlog-add", "--title", title, "--value", "3", "--effort", "1",
                "--type", ctype, "--evidence", "docs/x.md:1")
            self.assertEqual(added.returncode, 0, added.stderr)
        self.run_state("begin-round", "--title", "r", "--reason", "x",
                       "--candidate-id", "candidate-001", "--candidate-id", "candidate-002")
        self.add_file()
        self.run_state("commit", "--summary", "w")
        self.run_state("complete-round", "--summary", "done")
        st = json.loads(
            (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(
            set(st["history"][-1]["candidate_types"]), {"bugfix", "feature"})

    def test_supply_mix_warning_triggers_on_featureless_window(self):
        self._seed_completed_history([["bugfix"]] * 8)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("user-gap" in w for w in data["warnings"]))

    def test_supply_mix_warning_cleared_by_feature_in_window(self):
        self._seed_completed_history(
            [["bugfix"]] * 7 + [["bugfix", "feature"]])
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("user-gap" in w for w in data["warnings"]))

    def test_supply_mix_warning_needs_full_window(self):
        # 不足 8 个 completed 轮不告警——新 run 开局不挨骂。
        self._seed_completed_history([["bugfix"]] * 3)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("user-gap" in w for w in data["warnings"]))

    def test_supply_mix_warning_suppressed_when_no_pending(self):
        # pending==0 时让位给既有的 Deep Expansion 告警，不双响。
        self._seed_completed_history([["bugfix"]] * 8, with_pending=False)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("user-gap" in w for w in data["warnings"]))

    def test_supply_mix_fallback_resolves_old_entries_then_excludes_removed(self):
        # 旧条目（无 candidate_types）回退 candidate_ids + backlog 现查：
        # 候选在 → 解析出 feature，不告警；候选被删 → unknown 排除，告警。
        self.run_state("init", "--goal", "G")
        added = self.run_state(
            "backlog-add", "--title", "feature thing", "--value", "3",
            "--effort", "1", "--type", "feature", "--evidence", "docs/x.md:1")
        self.assertEqual(added.returncode, 0, added.stderr)
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["history"] = [{"round": i + 1, "status": "completed",
                          "title": "r{}".format(i + 1), "summary": "s",
                          "candidate_types": ["bugfix"]} for i in range(7)]
        st["history"].append({"round": 8, "status": "completed",
                              "title": "r8", "summary": "s",
                              "candidate_ids": ["candidate-001"]})
        state_path.write_text(json.dumps(st), encoding="utf-8")
        added = self.run_state(
            "backlog-add", "--title", "pending patch", "--value", "3",
            "--effort", "1", "--type", "bugfix", "--evidence", "docs/x.md:1")
        self.assertEqual(added.returncode, 0, added.stderr)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("user-gap" in w for w in data["warnings"]))
        # 对照：feature 候选被删后，旧条目解析不出 → 排除 → 窗口纯 bugfix
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        backlog["candidates"] = [
            c for c in backlog["candidates"] if c["id"] != "candidate-001"]
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("user-gap" in w for w in data["warnings"]))

    def test_retro_origin_settlement(self):
        # 三桶并报：2 observed + 1 expansion + 1 predicted，占比 50%/25%/25%。
        # predicted 被 type_stats 排除，必须在此段可见。
        self.run_state("init", "--goal", "G")
        seeds = [("observed thing", "bugfix", "--origin", "observed"),
                 ("observed two", "docs", "--origin", "observed"),
                 ("expansion thing", "feature", "--origin", "expansion"),
                 ("predicted thing", "feature", "--origin", "predicted")]
        for title, ctype, flag, origin in seeds:
            added = self.run_state(
                "backlog-add", "--title", title, "--value", "3", "--effort", "1",
                "--type", ctype, flag, origin, "--evidence", "docs/x.md:1")
            self.assertEqual(added.returncode, 0, added.stderr)
        backlog_path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(backlog_path.read_text(encoding="utf-8"))
        for candidate in backlog["candidates"]:
            candidate["status"] = "completed"
        backlog_path.write_text(json.dumps(backlog), encoding="utf-8")
        retro = self.run_state("retrospective", "--lang", "zh").stdout
        self.assertIn("按 origin 结算", retro)
        self.assertIn("观测（mine/日常）（observed）：2，占比 50%", retro)
        self.assertIn("扩展（视角扫描）（expansion）：1，占比 25%", retro)
        self.assertIn("预测（种子/前瞻）（predicted）：1，占比 25%", retro)


class UserGapScannerTests(RepoTest):
    """1.16 机制一：user-gap 扫描器（文档宣称 vs 实际入口的确定性差集，
    唯一产 feature 类型供给的扫描器）。核心风险是去重身份分叉导致的重复
    入账（镜像分支静默落错分支）——反射守卫测试钉死全部 kind 的
    _dedup_key → _candidate_dedup_keys round-trip。"""

    T = chr(96)  # backtick，避免源码里出现裸反引号

    def test_reflective_dedup_guard_all_kinds(self):
        # 每个注册 kind：finding 侧 _dedup_key 必须出现在存储候选侧的镜像
        # 集合中。docs-drift 的镜像曾缺 evidence 维度（wave14 只改了单侧），
        # user-gap 若忘写镜像分支会静默落进 docs-drift else——此守卫让
        # 「加第 9 个扫描器忘了镜像」直接变红。
        from autopilot import miner
        synth = {
            "markers": ("TODO: refactor this", "src/a.py:12: TODO: refactor this", "src/a.py", 12),
            "swallowed": ("swallowed in handler", "src/a.py:20: except: pass", "src/a.py", 20),
            "syntax": ("syntax error", "src/bad.py:3: SyntaxError", "src/bad.py", 3),
            "test-gap": ("no tests for " + self.T + "thing" + self.T,
                         "no test references " + self.T + "thing" + self.T, "src/thing.py", None),
            "hotspot": ("hot file", "git log --name-only: src/hot.py touched 30 of last 50 commits",
                        "src/hot.py", None),
            "dead-export": ("unused " + self.T + "legacy_fn" + self.T,
                            "defined once, never imported", "src/legacy.py", None),
            "docs-drift": ("missing file", "README.md: references scripts/gone.py", "README.md", None),
            "user-gap": ("docs promise missing command " + self.T + "frobnicate" + self.T,
                         "README.md:5: " + self.T + "autopilot_state.py frobnicate" + self.T,
                         "README.md", 5),
            "user-gap-roadmap": ("Support dark mode",
                                 "README.md:40: [Roadmap] Support dark mode", "README.md", 40),
        }
        for label, (title, evidence, file, line) in synth.items():
            kind = "user-gap" if label.startswith("user-gap") else label
            finding = miner._finding(kind, title, "reason", evidence,
                                     file=file, line=line)
            key = miner._dedup_key(finding)
            fields = miner.finding_to_candidate_fields(finding)
            fields["from_mine"] = kind
            fields["file"] = file  # cmd_mine apply 时另行附上
            fields["line"] = line
            self.assertIn(key, miner._candidate_dedup_keys(fields), label)

    def test_user_gap_detects_missing_command_and_flag(self):
        # 1.17: autopilot_state CLI surface probe runs ONLY on repos shipping
        # scripts/autopilot/surface.py so unrelated repos never get false alerts.
        surface_dir = self.repo / "scripts" / "autopilot"
        surface_dir.mkdir(parents=True, exist_ok=True)
        (surface_dir / "surface.py").write_text("# marker\n", encoding="utf-8")
        (self.repo / "README.md").write_text(
            "# Demo\n\n" + self.T + "py -3 scripts/autopilot_state.py frobnicate" + self.T
            + " and " + self.T + "autopilot_state.py mine --nope-flag" + self.T + "\n",
            encoding="utf-8")
        from autopilot import miner
        findings = miner.scan_user_gap(str(self.repo))
        titles = [f["title"] for f in findings]
        self.assertTrue(any("frobnicate" in t for t in titles), titles)
        self.assertTrue(any("--nope-flag" in t and "mine" in t for t in titles), titles)
        for f in findings:
            self.assertEqual(f["kind"], "user-gap")
            self.assertEqual(f["suggested_type"], "feature")
            self.assertEqual(f["effort"], 3)  # 设计 1-3：分级从紧
            self.assertNotIn("README.md:", f["title"])  # 标题不含行号

    def test_user_gap_roadmap_items_become_feature_findings(self):
        (self.repo / "README.md").write_text(
            "# Demo\n\n## Roadmap\n\n- Support dark mode everywhere\n"
            "1. Add plugin API\n\n## Usage\n\n- run the tool\n",
            encoding="utf-8")
        from autopilot import miner
        findings = miner.scan_user_gap(str(self.repo))
        claims = {f["title"] for f in findings}
        self.assertIn("Support dark mode everywhere", claims)
        self.assertIn("Add plugin API", claims)
        self.assertNotIn("run the tool", claims)  # Usage 小节不是路线图
        for f in findings:
            self.assertEqual(f["suggested_type"], "feature")

    def test_user_gap_mine_apply_dedup_survives_line_drift(self):
        # 端到端：apply 入库 → 重扫零新增 → 行号漂移后仍零新增
        #（身份=宣称文本，不锚行号）。注意 init 先行：init 拒绝脏树，
        # README 改写必须在 init 之后。
        self.run_state("init")
        readme = self.repo / "README.md"
        readme.write_text(
            "# Demo\n\n## Roadmap\n\n- Support dark mode everywhere\n",
            encoding="utf-8")
        first = self.run_state("mine", "--kind", "user-gap", "--apply", "--json")
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        backlog = json.loads(
            (self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8"))
        gaps = [c for c in backlog["candidates"] if c.get("from_mine") == "user-gap"]
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["type"], "feature")
        self.assertEqual(gaps[0]["origin"], "observed")
        self.assertEqual(gaps[0]["effort"], 3)
        # 行号漂移：往上插 5 行正文，同宣称换位置
        readme.write_text(
            "# Demo\n\nSome intro line.\n" * 5 + "\n## Roadmap\n\n"
            "- Support dark mode everywhere\n", encoding="utf-8")
        second = self.run_state("mine", "--kind", "user-gap", "--apply", "--json")
        self.assertEqual(second.returncode, 0, second.stderr)
        backlog = json.loads(
            (self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8"))
        gaps = [c for c in backlog["candidates"] if c.get("from_mine") == "user-gap"]
        self.assertEqual(len(gaps), 1, "line drift must not duplicate supply")

    def test_user_gap_yields_file_path_claims_to_docs_drift(self):
        # 设计 1-2 职责让位：缺失的 scripts/*.py 路径归 docs-drift，
        # user-gap 不对同一路径双计供给。
        (self.repo / "README.md").write_text(
            "# Demo\n\nRun " + self.T + "python scripts/gone.py" + self.T + " first.\n",
            encoding="utf-8")
        from autopilot import miner
        gaps = miner.scan_user_gap(str(self.repo))
        self.assertFalse(any("gone.py" in (f["title"] + f["reason"]) for f in gaps))
        drift = miner.scan_docs_drift(str(self.repo))
        self.assertTrue(any("gone.py" in f["title"] for f in drift))


class PredictedRatchetTests(RepoTest):
    """1.16 机制二：预测棘轮。兑现率驱动的 predicted 配额升级（1→2→3），
    只升不降（null/0 静态配额恒权威），默认关闭=与 1.15 行为逐位一致；
    late_run 安全阀正交不受影响。"""

    @staticmethod
    def _account(**overrides):
        account = {"done": 4, "success_rate": 0.75, "calibration": 1.1}
        account.update(overrides)
        return account

    def test_quota_default_off_matches_static(self):
        cfg = {"max_predicted_per_round": 1}
        self.assertEqual(
            ap_state.effective_predicted_quota(cfg, self._account()), 1)
        self.assertIsNone(
            ap_state.effective_predicted_quota(
                {"max_predicted_per_round": None}, self._account()))

    def test_quota_null_and_zero_stay_authoritative(self):
        # 棘轮只升不降：null（不封顶）不被降到任何档；0（显式禁）不被推翻。
        good = self._account(done=20, success_rate=0.95, calibration=1.4)
        self.assertIsNone(ap_state.effective_predicted_quota(
            {"max_predicted_per_round": None, "predicted_ratchet": True}, good))
        self.assertEqual(ap_state.effective_predicted_quota(
            {"max_predicted_per_round": 0, "predicted_ratchet": True}, good), 0)

    def test_quota_tiers(self):
        cfg = {"max_predicted_per_round": 1, "predicted_ratchet": True}
        # 冷启动：样本不足回落静态
        self.assertEqual(ap_state.effective_predicted_quota(
            cfg, self._account(done=0, success_rate=0.0)), 1)
        # 兑现差：维持静态（打分层已有折扣，不重复罚）
        self.assertEqual(ap_state.effective_predicted_quota(
            cfg, self._account(done=6, success_rate=0.3, calibration=0.8)), 1)
        # 二档：done≥3 + success≥0.6 + calibration≥1.0
        self.assertEqual(ap_state.effective_predicted_quota(
            cfg, self._account(done=3, success_rate=0.6, calibration=1.0)), 2)
        # 三档：done≥8 + success≥0.7 + calibration≥1.0（封顶档）
        self.assertEqual(ap_state.effective_predicted_quota(
            cfg, self._account(done=8, success_rate=0.7, calibration=1.0)), 3)
        # 校准是三档共同前提（2026-10-11 实测修正）：够三档但成色不足 → 回落
        # 静态，而不是「更宽的配额由更弱的证据解锁」。实测那一例就是
        # done=8、success=0.8、calibration=0.5 —— 旧判据给 3 档。
        self.assertEqual(ap_state.effective_predicted_quota(
            cfg, self._account(done=8, success_rate=0.8, calibration=0.5)), 1)
        # 静态更高时取 max（棘轮不降）
        self.assertEqual(ap_state.effective_predicted_quota(
            {"max_predicted_per_round": 2, "predicted_ratchet": True},
            self._account(done=3, success_rate=0.6, calibration=1.0)), 2)

    def test_tier3_implies_tier2_monotone_ladder(self):
        """阶梯单调性金样：信任越高的档位不能要求越弱的证据——凡判到 3 档的
        账本，二档判据必须同时成立（旧判据存在反例：done=8、success=0.8、
        calibration=0.5）。"""
        cfg = {"max_predicted_per_round": 1, "predicted_ratchet": True}
        for done in (0, 3, 8, 20):
            for success in (0.0, 0.6, 0.7, 0.9):
                for calib in (0.5, 1.0, 1.4):
                    account = self._account(done=done, success_rate=success, calibration=calib)
                    quota = ap_state.effective_predicted_quota(cfg, account)
                    if quota == 3:
                        self.assertTrue(
                            done >= ap_state.PREDICTED_RATCHET_TIER2_DONE
                            and success >= ap_state.PREDICTED_RATCHET_TIER2_SUCCESS
                            and calib >= ap_state.PREDICTED_RATCHET_TIER2_CALIBRATION,
                            "tier-3 without tier-2: done=%s success=%s calib=%s"
                            % (done, success, calib))

    def test_mark_selection_uses_ratcheted_quota(self):
        entries = [
            {"id": "p1", "title": "p1", "type": "feature", "status": "pending",
             "ready": True, "score": 5.0, "below_floor": False, "origin": "predicted"},
            {"id": "p2", "title": "p2", "type": "test", "status": "pending",
             "ready": True, "score": 4.0, "below_floor": False, "origin": "predicted"},
        ]
        cfg = {"candidates_per_round": 2, "max_same_type_per_round": 2,
               "max_predicted_per_round": 1, "predicted_ratchet": True}
        ap_state._mark_selection(entries, cfg, predicted_account=self._account())
        self.assertEqual([e["id"] for e in entries if e.get("selected")],
                         ["p1", "p2"])
        # 对照：默认关闭 → 静态 1，第二条 predicted 标 quota 落选
        cfg_off = dict(cfg, predicted_ratchet=False)
        for e in entries:
            e["selected"] = False
            e.pop("cut_reason", None)
        ap_state._mark_selection(entries, cfg_off)
        self.assertEqual([e["id"] for e in entries if e.get("selected")], ["p1"])
        self.assertEqual(
            [e.get("cut_reason") for e in entries if e["id"] == "p2"][0], "quota")

    def test_config_round_trip_init_and_config_set(self):
        self.run_state("init", "--goal", "G", "--predicted-ratchet")
        cfg = json.loads(
            (self.repo / ".autopilot" / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(cfg["predicted_ratchet"])
        result = self.run_state("config-set", "--no-predicted-ratchet")
        self.assertEqual(result.returncode, 0, result.stderr)
        cfg = json.loads(
            (self.repo / ".autopilot" / "config.json").read_text(encoding="utf-8"))
        self.assertFalse(cfg["predicted_ratchet"])
        # 注册表守卫的镜像断言：新键必须已注册（漏注册时 test_registry_
        # covers_every_default_field 直接红，此处再钉 bool 语义穿透）
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertIsNotNone(data)


class FieldTestLedgerTests(RepoTest):
    """1.16 机制四：外部实测台账。把 1.12.x 一次性战役验证过的外部适应度
    信号变成常规记账——独立于 expansion_waves（lens 校验/added 回填/wave cap
    三处语义均为外测错误语义），事后记账无 cap、仅 20 条窗口。"""

    def test_field_test_record_round_trip(self):
        self.run_state("init")
        result = self.run_state(
            "field-test-record", "--target-repo", "/tmp/some-project",
            "--rounds", "7", "--types-completed", "bugfix,feature",
            "--verdict", "mixed", "--notes", "two rounds blocked on secrets",
            "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        entry = payload["field_test_run"]
        self.assertEqual(entry["target_repo"], "/tmp/some-project")
        self.assertEqual(entry["rounds"], 7)
        self.assertEqual(entry["types_completed"], ["bugfix", "feature"])
        self.assertEqual(entry["verdict"], "mixed")
        st = self.read_json("state.json")
        self.assertEqual(len(st["field_test_runs"]), 1)
        self.assertEqual(st["field_test_runs"][0]["verdict"], "mixed")
        log = (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8")
        self.assertTrue(any(
            '"field-test-record"' in line and '"success"' in line
            for line in log.splitlines()))

    def test_field_test_record_requires_target_repo(self):
        self.run_state("init")
        result = self.run_state("field-test-record", "--verdict", "passed")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--target-repo", result.stdout + result.stderr)

    def test_field_test_record_rejects_bad_verdict(self):
        self.run_state("init")
        result = self.run_state(
            "field-test-record", "--target-repo", "x", "--verdict", "kind-of-ok")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid choice", result.stderr)
        # state 层防御（绕过 argparse 的直接调用方）
        with self.assertRaises(ValueError):
            ap_state.append_field_test_run(
                self.read_json("state.json"),
                {"target_repo": "x", "verdict": "kind-of-ok"})

    def test_field_test_ledger_bounded_at_20(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st["field_test_runs"] = [
            {"at": "2026-01-{:02d}T00:00:00+00:00".format(i + 1),
             "target_repo": "old-{}".format(i + 1), "rounds": i,
             "types_completed": [], "verdict": "passed", "notes": ""}
            for i in range(20)
        ]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        result = self.run_state(
            "field-test-record", "--target-repo", "newest", "--verdict", "failed")
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = self.read_json("state.json")["field_test_runs"]
        self.assertEqual(len(runs), 20)
        self.assertEqual(runs[0]["target_repo"], "old-2")   # 最老一条被裁
        self.assertEqual(runs[-1]["target_repo"], "newest")

    def test_field_test_migration_backfills_key(self):
        # 旧 state 无该键：load 时 migrate 回填，记账路径全程可用。
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        st.pop("field_test_runs", None)
        state_path.write_text(json.dumps(st), encoding="utf-8")
        result = self.run_state(
            "field-test-record", "--target-repo", "legacy", "--verdict", "passed")
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = self.read_json("state.json")["field_test_runs"]
        self.assertEqual([r["target_repo"] for r in runs], ["legacy"])


class BudgetAccountingTests(RepoTest):
    """P1 budget/round accounting: zero-work cancels do not consume a round,
    tokens are billed monotonically per run, blocked streaks and budgets are
    observable in check."""

    def _touch_staged(self, name, lines=10):
        (self.repo / name).write_text("x = 1\n" * lines, encoding="utf-8")
        self.git("add", name)

    def test_zero_work_cancel_does_not_consume_round(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "probe", "--reason", "x")
        result = self.run_state("cancel-round", "--reason", "wrong flag")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(
            (state["completed_rounds"], state["blocked_rounds"], state["cancelled_rounds"]),
            (0, 0, 0),
        )
        self.assertEqual(state["history"][-1]["status"], "aborted")
        self.assertEqual(state["estimated_tokens_used"], 0)
        # The next round gets a fresh number from round_seq (never reuses 1).
        self.run_state("begin-round", "--title", "real", "--reason", "x")
        state = self.read_json("state.json")
        self.assertEqual(state["current_round"]["round"], 2)
        self.assertEqual(state["round_seq"], 2)
        # aborted does not advance the max_rounds denominator: with
        # max_rounds 2 the one real completed round still allows round 3.
        self.run_state("complete-round", "--summary", "done")
        result = self.run_state("begin-round", "--title", "r3", "--reason", "x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("state.json")["current_round"]["round"], 3)

    def test_zero_work_cancel_thresholds(self):
        self.run_state("init")
        # Working-tree changes exist -> still a billed cancelled round.
        self.run_state("begin-round", "--title", "a", "--reason", "x")
        self.add_file()
        self.run_state("cancel-round", "--reason", "real work pending")
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["status"], "cancelled")
        self.assertEqual(state["cancelled_rounds"], 1)
        # A commit happened during the round -> cancelled.
        self.run_state("begin-round", "--title", "b", "--reason", "x")
        self.add_file("b.py")
        self.git("add", "b.py")
        self.git("commit", "-q", "-m", "work")
        self.run_state("cancel-round", "--reason", "after commit")
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["status"], "cancelled")
        self.assertEqual(state["cancelled_rounds"], 2)
        # Old probe (>10 minutes) with no changes -> cancelled again.
        self.run_state("begin-round", "--title", "c", "--reason", "x")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["current_round"]["started_at"] = "2020-01-01T00:00:00+00:00"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.run_state("cancel-round", "--reason", "stale probe")
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["status"], "cancelled")
        self.assertEqual(state["cancelled_rounds"], 3)

    def test_token_accounting_monotonic(self):
        # QA-3: two staged rounds committed in round 3 used to bill the same
        # 20 lines twice ([620, 620, 740] = 1980); the run-level water marks
        # bill them once. A commit-only batch flush with zero new units is free
        # (no TOKEN_BASE) so max_tokens is not drained by re-committing already
        # billed work ([620, 620, 0] = 1240).
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self._touch_staged("w1.py")
        self.run_state("complete-round", "--summary", "r1")
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self._touch_staged("w2.py")
        self.run_state("complete-round", "--summary", "r2")
        self.run_state("begin-round", "--title", "r3", "--reason", "x")
        self.git("commit", "-q", "-m", "batch")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "r3", "--commit-sha", sha)
        state = self.read_json("state.json")
        tokens = [entry["estimated_tokens"] for entry in state["history"]]
        self.assertEqual(tokens, [620, 620, 0])
        self.assertEqual(state["estimated_tokens_used"], 1240)

    def test_rank_for_selection_direct(self):
        """轮 25（candidate-338，mine 自挖）：rank_for_selection 直测——
        expected 返回完整 ranked 与 selected 计数；classic 计数 0 但 ranked
        仍完整（classic 评分在 rank_candidates 内部）。"""
        from autopilot import check_view
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "3", "--effort", "3")
        backlog = self.read_json("backlog.json")
        st = self.read_json("state.json")
        cfg = self.read_json("config.json")
        ranked, selected_count = check_view.rank_for_selection(backlog, st, cfg)
        self.assertEqual(len(ranked), 2)
        self.assertEqual(selected_count, len([e for e in ranked if e.get("selected")]))
        # classic：selected 概念不存在 → 计数 0，ranked 仍完整
        # （init --force 保留 backlog.json——旧候选仍在，属预期）
        self.run_state("init", "--force", "--ranking-mode", "classic")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4", "--effort", "2")
        backlog = self.read_json("backlog.json")
        st = self.read_json("state.json")
        cfg = self.read_json("config.json")
        ranked, selected_count = check_view.rank_for_selection(backlog, st, cfg)
        self.assertTrue(ranked)
        self.assertEqual(selected_count, 0)

    def test_token_staged_delete_double_count_documented(self):
        """轮 25（candidate-340）：staged-add 后 worktree-delete 同文件——
        --cached（+10）与 --diff（-10）两路各计一次，净零变更计 20 行。
        金样钉住现状：这是估算器的已知边缘（净零变更多计），若未来修复
        应同步更新本测试与 config.md 的 max_tokens 说明。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self._touch_staged("w.py")  # 10 行 staged
        (self.repo / "w.py").unlink()  # worktree 删除，index 仍持有
        self.run_state("complete-round", "--summary", "net-zero")
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["estimated_tokens"], 500 + 20 * 12)  # 740
        self.assertEqual(state["billed_text"], 20)

    def test_token_billing_counts_binary_files(self):
        """轮 26（candidate-332）：delta_binary * TOKENS_PER_BINARY_FILE(100)
        项此前零断言——回归丢失时预算对二进制改动静默少记。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        (self.repo / "asset.bin").write_bytes(b"\x00" * 64)
        self.git("add", "asset.bin")
        self.run_state("complete-round", "--summary", "binary")
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["estimated_tokens"], 600)  # 500 base + 100 binary
        self.assertEqual(state["billed_binary"], 1)

    def test_token_watermark_never_lowers_on_shrink(self):
        """轮 26（candidate-333）：内容回到曾观测状态 → 复观测零计费
        （max(billed, total) 水位线防的正是这种重复计费；若 max 被回归删掉，
        本测试的 r3 会再计一次 12 行）。SKILL.md/troubleshooting 承诺的金样。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self._touch_staged("w.py")
        self.run_state("complete-round", "--summary", "r1")
        after_r1 = self.read_json("state.json")["billed_text"]
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        (self.repo / "w.py").write_text("a\nb\n", encoding="utf-8")
        self.run_state("complete-round", "--summary", "shrink")
        self.run_state("begin-round", "--title", "r3", "--reason", "x")
        (self.repo / "w.py").write_text("x = 1\n" * 10, encoding="utf-8")
        self.run_state("complete-round", "--summary", "back to observed")
        state = self.read_json("state.json")
        tokens = [entry["estimated_tokens"] for entry in state["history"]]
        self.assertEqual(tokens[2], 0)
        self.assertGreaterEqual(state["billed_text"], after_r1)

    def test_backlog_watch_pure_contract(self):
        """轮 30（candidate-341）：backlog_watch 纯契约——needs_expansion
        驱动 action_hint，两条触发路径（ready==0 / pending<min）与默认值
        必须逐点锁定。"""
        from autopilot import check_view
        min3 = {"min_pending_candidates": 3}
        # 空池：pending 0 / ready 0 → 扩展
        watch = check_view._backlog_watch({"candidates": []}, min3)
        self.assertEqual((watch["pending"], watch["ready"], watch["min_pending_candidates"]), (0, 0, 3))
        self.assertTrue(watch["needs_expansion"])
        # ready>0 但 pending < min → 仍扩展（薄池）
        backlog = {"candidates": [
            {"id": "a", "status": "pending", "depends_on": []},
        ]}
        watch = check_view._backlog_watch(backlog, min3)
        self.assertEqual((watch["pending"], watch["ready"]), (1, 1))
        self.assertTrue(watch["needs_expansion"])
        # pending >= min 且 ready>0 → 不扩展
        backlog = {"candidates": [
            {"id": "a", "status": "pending", "depends_on": []},
            {"id": "b", "status": "pending", "depends_on": []},
            {"id": "c", "status": "pending", "depends_on": []},
        ]}
        watch = check_view._backlog_watch(backlog, min3)
        self.assertFalse(watch["needs_expansion"])
        # 全部被依赖卡住：ready==0 即扩展（即便 pending 充足）
        backlog = {"candidates": [
            {"id": "a", "status": "pending", "depends_on": ["ghost"]},
            {"id": "b", "status": "pending", "depends_on": ["ghost"]},
            {"id": "c", "status": "pending", "depends_on": ["ghost"]},
        ]}
        watch = check_view._backlog_watch(backlog, min3)
        self.assertEqual(watch["pending"], 3)
        self.assertEqual(watch["ready"], 0)
        self.assertTrue(watch["needs_expansion"])
        # min_pending 未配置 → 默认 3
        watch = check_view._backlog_watch({"candidates": []}, {})
        self.assertEqual(watch["min_pending_candidates"], 3)

    def test_parse_numstat_rename_forms(self):
        """轮 26（candidate-334）：diff.renames=on 的改名行归一到新路径——
        候选-302 后生长树走单遍 log numstat，解析错会把文件挂错模块。"""
        from autopilot import dashboard_data as dd
        raw = (
            "5\t2\tsrc/old_name.py\n"
            "3\t1\tsrc/{old_a.py => new_a.py}\n"
            "2\t0\told_b.py => new_b.py\n"
            "-\t-\tbin.dat\n"
        )
        rows = dd.parse_numstat(raw)
        self.assertEqual(
            [r["path"] for r in rows],
            ["src/old_name.py", "src/new_a.py", "new_b.py", "bin.dat"],
        )
        self.assertTrue(rows[1]["renamed"])
        self.assertFalse(rows[0]["renamed"])
        self.assertTrue(rows[3]["binary"])

    def test_check_reports_blocked_streak(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "a", "--reason", "x")
        self.run_state("block-round", "--reason", "b1")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["blocked_streak"], 1)
        self.assertTrue(any("blocked streak" in w for w in data["warnings"]))
        # Second blocked round fires max_blocked_in_a_row (default 2).
        self.run_state("begin-round", "--title", "b", "--reason", "x")
        self.run_state("block-round", "--reason", "b2")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["blocked_streak"], 2)
        self.assertTrue(data["stop_reason"].startswith("max_blocked_in_a_row"))

    def test_complete_round_below_threshold_records_score(self):
        self.run_state("init", "--review-threshold", "4", "--goal", "G")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4",
                       "--effort", "2", "--type", "docs")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        self.run_state("begin-round", "--title", "A", "--reason", "r", "--candidate-id", cid)
        self.add_file()
        self.git("add", "feature.py")
        self.git("commit", "-q", "-m", "work")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        # Without the flag the refusal stands (original behavior locked).
        refused = self.run_state("complete-round", "--summary", "s", "--commit-sha", sha,
                                 "--review-score", "3")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("below review_threshold", refused.stderr)
        result = self.run_state("complete-round", "--summary", "s", "--commit-sha", sha,
                                "--review-score", "3", "--below-threshold")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["history"][-1]["review_score"], 3)
        self.assertTrue(state["history"][-1]["below_threshold"])
        self.assertEqual(state["history"][-1]["status"], "completed")
        self.assertEqual(state["blocked_rounds"], 0)
        # The low score still lands in the calibration ledger.
        self.assertGreaterEqual(self.read_json("state.json")["type_stats"]["docs"]["review_n"], 1)

    def test_check_reports_budget_remaining(self):
        self.run_state("init", "--max-minutes", "60")
        state = self.read_json("state.json")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["budget"]["max_minutes"], 60)
        self.assertEqual(data["budget"]["last_activity_at"], state["last_activity_at"])
        self.assertIsNotNone(data["budget"]["remaining_minutes"])
        self.assertGreater(data["budget"]["remaining_minutes"], 0)
        self.assertLessEqual(data["budget"]["remaining_minutes"], 60)

    def test_resume_after_crash_mid_round(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        # Simulate a crash that killed the process holding the lock.
        lock = self.repo / ".autopilot" / "lock"
        if lock.exists():
            lock.unlink()
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("current_round is open" in w for w in data["warnings"]))
        self.assertTrue(data["continue"])
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["completed_rounds"], 1)
        self.assertEqual(state["history"][-1]["status"], "completed")

    def test_lock_token_ownership_and_young_grace(self):
        """轮 16（candidate-306）：释放只删自己的锁；年轻空锁获全宽限
        （不再 0.1s 后即被偷——互斥击穿实测复现）；age≥2s 的死锁自动收割。"""
        from autopilot import io as _io
        import time as _time
        lock = self.repo / ".autopilot" / "lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(json.dumps({"pid": 999999, "token": "theirs", "hostname": "x"}), encoding="utf-8")
        _io._release_lock(lock, "mine")
        self.assertTrue(lock.exists())
        _io._release_lock(lock, "theirs")
        self.assertFalse(lock.exists())
        lock.write_text("", encoding="utf-8")
        t0 = _time.time()
        path, token = _io._acquire_lock(self.repo)
        elapsed = _time.time() - t0
        # 年轻空锁必须吃满宽限（旧 bug：0.1s 后即被偷，互斥击穿）——
        # age≥2s 后按 stale 自动收割，最终成功获取。
        self.assertGreaterEqual(elapsed, 2.0)
        self.assertEqual(_io._read_lock_file(path).get("token"), token)
        _io._release_lock(path, token)
        self.assertFalse(lock.exists())

    def test_secret_pattern_redos_guard(self):
        """轮 16（candidate-308）：嵌套量词模式编译期限时探测拒绝——
        否则每次 commit 的逐行匹配会无限期挂起。"""
        self.run_state("init", "--secret-pattern", "(a+)+b")
        self.add_file("a.py", "x = 1\n")
        result = self.run_state("secret-scan")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("too dangerous", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_report_output_autopilot_path_refused(self):
        """轮 16（candidate-309）：--output 指向 .autopilot/ 运行态必须拒绝
        （relative_to 只防外写，防不了内洞覆写 state.json）。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        result = self.run_state("report", "--output", ".autopilot/state.json")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".autopilot", result.stdout + result.stderr)
        state_text = (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8")
        self.assertNotIn("#", state_text[:5])  # 未被 markdown 覆写

    def test_backlog_bak_created(self):
        """轮 16（candidate-310）：backlog 与 state 同款单代 .bak——账本
        损坏从「删除重来」变成「restore the backup」。首次落盘无前像可备，
        .bak 从第二次保存起出现。"""
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r", "--value", "4", "--effort", "2")
        bak = self.repo / ".autopilot" / "backlog.json.bak"
        self.assertFalse(bak.exists())
        self.run_state("backlog-update", "--id", "candidate-001", "--value", "5")
        self.assertTrue(bak.exists())
        self.assertEqual(json.loads(bak.read_text(encoding="utf-8"))["candidates"][0]["value"], 4)
        # 原子备份不留 tmp 残片（candidate-314）
        leftovers = [p.name for p in (self.repo / ".autopilot").iterdir() if p.name.endswith(".tmp-bak")]
        self.assertEqual(leftovers, [])

    def test_package_imports_are_relative(self):
        """轮 16（candidate-316）：包内一律相对导入——绝对导入依赖 sys.path
        恰好把包装叫 autopilot，vendored 场景会静默产生第二个模块实例
        （两份 _snapshot_cache，stop_server 杀不到对方起的服务）。"""
        package_dir = SCRIPT.parent / "autopilot"
        offenders = []
        for py in sorted(package_dir.glob("*.py")):
            for lineno, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"\s*(?:from|import)\s+autopilot\b", line):
                    offenders.append("{}:{}".format(py.name, lineno))
        self.assertEqual(offenders, [])

    def test_validate_config_deadline_and_goals_guards(self):
        """轮 32（candidate-342/343）：手改坏 deadline 得到干净错误而非
        NameError；goals 非字符串项被项级校验拦下（不再成为死目标）。"""
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config_path.write_text(
            json.dumps({"deadline": "tomorrow"}), encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("absolute ISO-8601", result.stderr)
        config_path.write_text(
            json.dumps({"goals": [42, None]}), encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("array of strings", result.stderr)

    def test_config_set_max_blocked_in_a_row_round_trip(self):
        """轮 33（candidate-344）：同族停机预算补齐 config-set 运行时旗标
        （set/clear 往返 + hint 清单提及）。"""
        self.run_state("init")
        result = self.run_state("config-set", "--max-blocked-in-a-row", "5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("config.json")["max_blocked_in_a_row"], 5)
        result = self.run_state("config-set", "--clear-max-blocked-in-a-row")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.read_json("config.json")["max_blocked_in_a_row"])
        result = self.run_state("config-set", "--max-blocked-in-a-row", "-1")
        self.assertNotEqual(result.returncode, 0)
        # 0 = run 立即停机（0/0 即满足条件），config-set 与 init 一致收 0
        result = self.run_state("config-set", "--max-blocked-in-a-row", "0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("config.json")["max_blocked_in_a_row"], 0)

    def test_check_decision_audit_event_logged(self):
        """轮 33（candidate-345）：check/round-prep 的循环决策审计事件——
        回放「每轮为什么选 work/expand/mine/stop」的唯一数据源。"""
        self.run_state("init", "--max-rounds", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("check", "--brief")
        self.run_state("round-prep")
        events = [
            json.loads(line)
            for line in (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        checks = [e for e in events if e.get("event") == "check" and e.get("status") == "success"]
        self.assertGreaterEqual(len(checks), 2)
        for event in checks:
            for key in ("via", "action_hint", "stop_reason", "pending", "ready", "selected_count", "phase"):
                self.assertIn(key, event)
        # via 区分真实 check 与 round-prep（candidate-365 契约）
        self.assertLessEqual({"check", "round-prep"} - {e.get("via") for e in checks}, set())
        # max_rounds 用满的 run：stop_reason 非 None 更硬
        self.assertTrue(any(e.get("stop_reason") for e in checks))

    def test_lock_create_write_failure_cleans_up(self):
        """轮 33（candidate-346）：O_EXCL 成功但 token 写失败 → 残骸清理后
        上抛——若吞异常返回成功，锁文件无 token，互斥归属证明失效。"""
        from autopilot import io as _io
        from unittest import mock
        lock = self.repo / ".autopilot" / "lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(_io.os, "fdopen", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                _io._create_lock_exclusive(lock, "tok-123")
        self.assertFalse(lock.exists())  # 残骸已清理：不会留无 token 空锁

    def test_redos_probe_accepts_fast_matching_pattern(self):
        """轮 39（candidate-373）：「命中但快」的合法宽模式必须被接受——
        修复前探针 assert not match 会把 a+ 类模式 SystemExit(2) 硬拒。"""
        self.run_state("init", "--secret-pattern", "a+")
        self.add_file("a.py", "aaa\n")
        result = self.run_state("secret-scan")
        self.assertNotIn("too dangerous", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_lock_corrupt_stat_race_retries(self):
        """轮 39（candidate-359 回归 pin）：corrupt 分支的 stat 竞态守卫——
        锁在 read 与 stat 之间被收割时重试获胜而非裸 FileNotFoundError。"""
        from autopilot import io as _io
        from unittest import mock
        lock = self.repo / ".autopilot" / "lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        original_read = _io._read_lock_file

        def _read_then_delete(p):
            original_read(p)
            try:
                p.unlink()
            except OSError:
                pass
            return None

        with mock.patch.object(_io, "_read_lock_file", side_effect=_read_then_delete), \
                mock.patch.object(_io, "_sleep"):
            path, token = _io._acquire_lock(self.repo)
        self.assertTrue(path.exists())
        self.assertEqual(_io._read_lock_file(path).get("token"), token)
        _io._release_lock(path, token)

    def test_en_report_lang_english_refusals(self):
        """轮 33（candidate-347）：report_lang=en 的关键拒绝走英文分支——
        zh/en 实参写反时现有 zh 测试全部照绿，en 用户静默拿中文。"""
        self.run_state("init", "--report-lang", "en", "--review-threshold", "3")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        result = self.run_state("complete-round", "--summary", "s", "--review-score", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Self-review score", result.stdout + result.stderr)
        self.run_state("block-round", "--title", "b", "--reason", "skip")
        result = self.run_state("finish", "--reason", "probe")
        self.assertNotEqual(result.returncode, 0)
        combined = result.stdout + result.stderr
        self.assertIn("Refusing to finish", combined)
        self.assertNotIn("拒绝收尾", combined)

    def test_en_report_lang_four_new_bilingual_pairs(self):
        """轮 40（candidate-364）：新增双语串的 en 分支守卫（确定性子集）——
        review_threshold 硬拒绝与 finish dry-run REFUSE 均走英文。"""
        self.run_state("init", "--report-lang", "en", "--review-threshold", "3")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        # review-score 必传拒绝（en 分支）
        result = self.run_state("complete-round", "--summary", "s", "--review-score", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Self-review score 1 is below review_threshold 3", result.stdout + result.stderr)
        # finish dry-run REFUSE（en 分支）
        result = self.run_state("finish", "--dry-run", "--reason", "probe")
        self.assertEqual(result.returncode, 2)
        combined = result.stdout + result.stderr
        self.assertIn("Would REFUSE to finish", combined)
        self.assertNotIn("拒绝收尾", combined)

    def test_paused_run_stops_on_first_check(self):
        self.run_state("init", "--max-minutes", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["last_activity_at"] = "2020-01-01T00:00:00+00:00"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(data["continue"])
        self.assertIn("max_minutes", data["stop_reason"])

    def test_resume_after_deadline_pass(self):
        self.run_state("init", "--deadline", "2020-01-01T00:00:00")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(data["continue"])
        self.assertIn("deadline", data["stop_reason"])

    def test_schedule_hints_include_boundary_round(self):
        self.run_state("init", "--commit-every-rounds", "5", "--verify-every-rounds", "3",
                       "--checkpoint-every", "2")
        state_path = self.repo / ".autopilot" / "state.json"
        for completed, expected_commit in ((4, 5), (5, 10), (6, 10)):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["completed_rounds"] = completed
            state_path.write_text(json.dumps(state), encoding="utf-8")
            data = json.loads(self.run_state("check", "--brief").stdout)
            self.assertEqual(data["next_commit_round"], expected_commit, completed)
            self.assertEqual(data["next_verify_round"], (completed // 3 + 1) * 3, completed)
            self.assertEqual(data["next_checkpoint_round"], (completed // 2 + 1) * 2, completed)
        # While the boundary round is still OPEN it remains the next boundary:
        # completed=4 with round 5 open → next_commit_round 5 (the open round
        # is the one that will close on the boundary).
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["completed_rounds"] = 4
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["next_commit_round"], 5)
        self.run_state("cancel-round")
        # A brand-new run (completed 0) still points at the first boundary.
        self.run_state("init", "--force", "--checkpoint-every", "2")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["next_checkpoint_round"], 2)


class RobustnessTests(RepoTest):
    """P2 hardening: config validation mirrors (QA-1/2/6), binary staged-diff
    findings (QA-5), goal-text normalization (QA-7/8), and IO fail-closed
    behaviors (QA-9/10)."""

    def _write_config(self, payload):
        config_path = self.repo / ".autopilot" / "config.json"
        config_path.parent.mkdir(exist_ok=True)
        config_path.write_text(json.dumps(payload), encoding="utf-8")

    def _assert_load_config_exits(self, repo, expected_fragment):
        from autopilot import config as config_module
        with self.assertRaises(SystemExit) as ctx:
            config_module.load_config(repo)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn(expected_fragment, ctx.exception.__class__.__name__ + str(ctx.exception))

    def test_negative_blocked_and_retries_rejected(self):
        self.run_state("init")
        self._write_config({"max_blocked_in_a_row": -1})
        from autopilot import config as config_module
        with self.assertRaises(SystemExit) as ctx:
            config_module.load_config(self.repo)
        self.assertEqual(ctx.exception.code, 2)
        # The error prints to stderr; capture the message via save of stderr.
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("'max_blocked_in_a_row'", result.stderr)
        self._write_config({"retries_per_round": -1})
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("'retries_per_round'", result.stderr)

    def test_nan_budget_rejected(self):
        result = self.run_state("init", "--force", "--max-minutes", "nan")
        self.assertEqual(result.returncode, 2)
        self.assertIn("finite", result.stderr)
        self.run_state("init", "--force")
        self._write_config({"max_minutes": 1e999})
        from autopilot import config as config_module
        with self.assertRaises(SystemExit) as ctx:
            config_module.load_config(self.repo)
        self.assertEqual(ctx.exception.code, 2)
        result = self.run_state("check")
        self.assertIn("finite", result.stderr)

    def test_binary_staged_produces_finding(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        # A real binary blob whose (unscannable) content carries a token shape.
        payload = b"\x00\x01\x02ghp_" + b"A" * 36 + b"\xff\xfe"
        (self.repo / "keystore.bin").write_bytes(payload)
        self.git("add", "keystore.bin")
        from autopilot import secrets as secrets_module
        findings = secrets_module.scan_staged_diff(self.repo)
        binary = [f for f in findings if f.get("pattern") == "binary-staged"]
        self.assertEqual(len(binary), 1)
        self.assertEqual(binary[0]["file"], "keystore.bin")
        self.assertIn("not scannable", binary[0]["text"])
        # The commit helper refuses without --allow-secrets.
        refused = self.run_state("commit", "--summary", "add keystore")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("secret", refused.stderr.lower())
        allowed = self.run_state("commit", "--summary", "add keystore", "--allow-secrets")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)

    def test_init_force_rebuilds_config_fresh(self):
        self.run_state("init")
        self._write_config({"ranking_mode": "bogus"})
        # init without --force still inherits and refuses to save; with --force
        # the defaults + CLI win and the config becomes loadable again.
        inherited = self.run_state("init", "--force")  # sanity: force is accepted
        self.assertEqual(inherited.returncode, 0, inherited.stderr)
        self._write_config({"ranking_mode": "bogus", "max_rounds": 3})
        result = self.run_state("init", "--force")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("config.json")["ranking_mode"], "expected")
        self.assertEqual(self.read_json("config.json")["max_rounds"], 10)
        self.assertEqual(self.run_state("check").returncode, 0)

    def test_split_goals_keeps_version_numbers(self):
        self.assertEqual(
            ap_state.split_goals("升级到 v1.3.3 并修复崩溃"),
            ["升级到 v1.3.3 并修复崩溃"],
        )
        self.assertEqual(ap_state.split_goals("支持 3.5 版本"), ["支持 3.5 版本"])
        # Sentence dots still split.
        self.assertEqual(ap_state.split_goals("修复崩溃.加测试"), ["修复崩溃", "加测试"])

    def test_report_goal_checkbox_normalizes(self):
        self.run_state("init", "--force", "--goal", "发布 v1.3.3")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["completed_goals"] = ["发布 v1.3.3"]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        cfg_path = self.repo / ".autopilot" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["goals"] = ["发布 v1.3.3\u200b"]
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        # all_goals_met normalizes; the report checkbox must agree with it.
        self.assertTrue(ap_state.all_goals_met(self.read_json("config.json"), state))
        report = self.run_state("report")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("- [x]", report.stdout)

    def test_pid_alive_permission_error_is_alive(self):
        import os as os_module
        import autopilot.io as ap_io_module

        # EPERM means the holder EXISTS: the lock must fail closed to "alive"
        # so a cross-user live lock is never deleted. _pid_alive probes with
        # os.kill on POSIX and with the tasklist subprocess on Windows, so the
        # test has to patch whichever probe the current platform actually
        # uses — patching subprocess.run on POSIX leaves os.kill in place and
        # asserts nothing (it used to fail outright on a nonexistent PID).
        if os_module.name == "nt":
            original_run = ap_io_module.subprocess.run

            def refuse_tasklist(*args, **kwargs):
                raise PermissionError("EPERM: operation not permitted")

            try:
                ap_io_module.subprocess.run = refuse_tasklist
                self.assertTrue(ap_io_module._pid_alive(12345))
            finally:
                ap_io_module.subprocess.run = original_run
        else:
            original_kill = ap_io_module.os.kill

            def refuse_kill(pid, sig):
                raise PermissionError("EPERM: operation not permitted")

            try:
                ap_io_module.os.kill = refuse_kill
                self.assertTrue(ap_io_module._pid_alive(12345))
            finally:
                ap_io_module.os.kill = original_kill

    def test_pid_alive_missing_process_is_dead(self):
        """The counterpart guard: a PID that is genuinely gone must read as
        dead, so a stale lock still gets cleaned up (the EPERM branch above
        must not swallow ProcessLookupError).

        Both platforms are driven through a stubbed probe rather than a real
        one: an empty tasklist result for Windows (no matching row) and
        ProcessLookupError for POSIX. Relying on the host's real tasklist
        would make this test depend on machine state, and CI cannot be
        trusted to catch that here (runs on this repo sit queued)."""
        import os as os_module
        import autopilot.io as ap_io_module

        if os_module.name == "nt":
            class _NoMatch:
                stdout = "INFO: No tasks are running which match the specified criteria.\r\n"

            original_run = ap_io_module.subprocess.run
            try:
                ap_io_module.subprocess.run = lambda *args, **kwargs: _NoMatch()
                self.assertFalse(ap_io_module._pid_alive(12345))
            finally:
                ap_io_module.subprocess.run = original_run
            return

        original_kill = ap_io_module.os.kill

        def missing(pid, sig):
            raise ProcessLookupError("ESRCH: no such process")

        try:
            ap_io_module.os.kill = missing
            self.assertFalse(ap_io_module._pid_alive(12345))
        finally:
            ap_io_module.os.kill = original_kill


class PredictedHardeningTests(RepoTest):
    """v1.3.2 hardening contracts, table-driven (was 46 one-off methods)."""

    def test_seed_lifecycle_and_writeback(self):
        self.run_state("init", "--goal", "G", "--expand-after-goals", "--max-rounds", "50")
        self.run_state("goal-met", "--goal", "G")
        result = self.run_state("goal-met", "--goal", "G2", "--next-step", "A", "--next-step", "B", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("seed-001, seed-002", result.stdout)  # text mode echo kept in another path
        for _ in range(1):
            self.run_state("goal-met", "--goal", "G", "--next-step", "A")  # dedupe
        self.assertEqual(len(self.read_json("state.json")["goal_seeds"]), 3)
        result = self.run_state("seed-reject", "--id", "seed-001", "--reason", "evidence gone")
        self.assertEqual(result.returncode, 0, result.stderr)
        seed = self.read_json("state.json")["goal_seeds"][0]
        self.assertEqual((seed["status"], seed["outcome"]), ("rejected", "evidence gone"))
        open_ids = [s["id"] for s in json.loads(self.run_state("check", "--brief").stdout)["expansion"]["seeds"]]
        self.assertNotIn("seed-001", open_ids)
        self.assertNotEqual(self.run_state("backlog-add", "--from-seed", "seed-001").returncode, 0)
        self.assertNotEqual(self.run_state("seed-reject", "--id", "seed-001", "--reason", "x").returncode, 0)
        # multi-candidate round verifies remaining seeds
        self.run_state("backlog-add", "--from-seed", "seed-002")
        self.run_state("backlog-add", "--from-seed", "seed-003")
        self.git("commit", "--allow-empty", "-q", "-m", "base")
        self.run_state("begin-round", "--title", "t", "--reason", "r",
                       "--candidate-id", "candidate-001", "--candidate-id", "candidate-002")
        self.run_state("complete-round", "--summary", "both")
        statuses = [s["status"] for s in self.read_json("state.json")["goal_seeds"]]
        self.assertEqual(statuses, ["rejected", "verified", "verified"])
        # vanished seed: no crash, writeback warning
        st = json.loads((self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        st["goal_seeds"] = [s for s in st["goal_seeds"] if s["status"] != "open"]
        st["goal_seeds"].append({"id": "seed-009", "status": "open", "title": "ghost"})
        (self.repo / ".autopilot" / "state.json").write_text(json.dumps(st), encoding="utf-8")
        self.run_state("backlog-add", "--from-seed", "seed-009")
        (self.repo / ".autopilot" / "state.json").write_text(
            json.dumps({**json.loads((self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8")),
                        "goal_seeds": []}), encoding="utf-8")
        self.git("commit", "--allow-empty", "-q", "-m", "base2")
        self.run_state("begin-round", "--title", "t2", "--reason", "r", "--candidate-id", "candidate-003")
        result = self.run_state("complete-round", "--summary", "s")
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8")
        self.assertIn("seed-writeback", log)

    def test_goal_events_and_seed_fields(self):
        self.run_state("init", "--goal", "G")
        self.git("commit", "--allow-empty", "-q", "-m", "base")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        self.run_state("complete-round", "--commit-sha", "HEAD", "--summary", "s")
        self.run_state("goal-met", "--goal", "G", "--next-step", "N", "--json")
        event = self.read_json("state.json")["goal_events"][0]
        self.assertEqual(len(event["commit_shas"]), 1)
        self.assertEqual(self.read_json("state.json")["goal_seeds"][0]["source_event_id"], event["id"])
        for bad in ("0", "6"):
            self.assertNotEqual(self.run_state("goal-met", "--goal", "G", "--next-step", "N",
                                               "--seed-value", bad).returncode, 0, bad)
        result = self.run_state("goal-met", "--goal", "G", "--next-step", "N2",
                                "--seed-value", "1", "--seed-effort", "5", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        seed = self.read_json("state.json")["goal_seeds"][-1]
        self.assertEqual((seed["value"], seed["effort"]), (1, 5))
        self.assertIn("bugfix|feature", self.run_state("goal-met", "--goal", "G", "--next-step", "N3",
                                                       "--seed-type", "bogus").stderr)
        # junk numeric fields fall back instead of exploding
        st = json.loads((self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"))
        st["goal_seeds"] = [{"id": "seed-090", "status": "open", "title": "junk",
                             "type": "refactor", "value": "4", "effort": "oops", "risk": "2"}]
        (self.repo / ".autopilot" / "state.json").write_text(json.dumps(st), encoding="utf-8")
        self.assertEqual(self.run_state("backlog-add", "--from-seed", "seed-090").returncode, 0)
        cand = self.read_json("backlog.json")["candidates"][-1]
        self.assertEqual((cand["value"], cand["effort"], cand["risk"]), (4, 3, 2))

    def test_corrupt_state_clean_errors_table(self):
        self.run_state("init")
        cases = [
            ("type_stats", {"type_stats": {"bugfix": "oops"}}, "check", ("--brief",), "type_stats"),
            ("history", {"history": ["junk"]}, "check", ("--brief",), "history"),
            ("current_round", {"current_round": {"title": "broken"}},
             "complete-round", ("--summary", "s"), "current_round.round"),
            ("field_test_runs", {"field_test_runs": "oops"}, "check", ("--brief",), "field_test_runs"),
        ]
        for label, patch, cmd, args, needle in cases:
            path = self.repo / ".autopilot" / "state.json"
            state = json.loads(path.read_text(encoding="utf-8"))
            state.update(patch)
            path.write_text(json.dumps(state), encoding="utf-8")
            result = self.run_state(cmd, *args)
            self.assertNotEqual(result.returncode, 0, label)
            self.assertNotIn("Traceback", result.stderr, label)
            self.assertIn(needle, result.stderr, label)
            # restore for next case
            state = json.loads(path.read_text(encoding="utf-8"))
            for key in patch:
                state.pop(key, None)
            if "type_stats" in patch:
                state["type_stats"] = {}
            if "history" in patch:
                state["history"] = []
            if "current_round" in patch:
                state["current_round"] = None
            path.write_text(json.dumps(state), encoding="utf-8")
        (self.repo / ".autopilot" / "backlog.json").write_text(
            json.dumps({"next_id": 2, "candidates": ["oops"]}), encoding="utf-8")
        for cmd in ("backlog-rank", "check"):
            result = self.run_state(cmd)
            self.assertNotEqual(result.returncode, 0, cmd)
            self.assertNotIn("Traceback", result.stderr, cmd)
        (self.repo / ".autopilot" / "directives.json").write_text("[]", encoding="utf-8")
        for cmd, args in (("directive-add", ("--text", "t")), ("directive-list", ()),
                          ("directive-remove", ("--index", "1"))):
            result = self.run_state(cmd, *args)
            self.assertNotEqual(result.returncode, 0, cmd)
            self.assertIn("directives.json", result.stderr)

    def test_validation_rejects_bad_knobs(self):
        for knob in ("--max-rounds", "--max-tokens", "--max-round-scope",
                     "--retries-per-round", "--max-blocked-in-a-row", "--max-minutes"):
            result = self.run_state("init", knob, "-5")
            self.assertNotEqual(result.returncode, 0, knob)
            self.assertIn("must be a non-negative integer", result.stderr)
        self.assertNotEqual(self.run_state("init", "--max-predicted-per-round", "-1").returncode, 0)
        self.assertEqual(self.run_state("init", "--max-predicted-per-round", "0").returncode, 0)
        self.assertEqual(self.read_json("config.json")["max_predicted_per_round"], 0)
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        result = self.run_state("complete-round", "--summary", "s", "--review-score", "99")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("between 1 and 5", result.stderr)
        self.assertNotEqual(self.run_state("complete-round", "--summary", "s", "--tokens", "-5").returncode, 0)
        self.run_state("complete-round", "--summary", "s")
        self.add_file("f.py")
        self.git("add", "-A")
        for bad in ("0", "-5"):
            self.assertIn("positive integer", self.run_state("commit", "--round", bad, "--summary", "s").stderr)
        self.assertIn("no completed round", self.run_state("commit", "--round", "2", "--summary", "s").stderr)
        self.assertEqual(self.run_state("commit", "--round", "1", "--summary", "s").returncode, 0)

    def test_goal_text_and_report_escaping(self):
        self.run_state("init", "--goal", "提升测试质量", "--max-rounds", "5")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add feature")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.run_state("goal-met", "--goal", "提升测试质量\u200b", "--round", "1")
        brief = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(brief["goals_met"])
        self.assertFalse(brief["continue"])
        self.assertIn("does not match any configured goal",
                      self.run_state("goal-met", "--goal", "totally different").stderr)
        self.run_state("backlog-add", "--title", "line1\nline2|PIPE\tTAB", "--value", "3", "--effort", "1")
        self.run_state("goal-met", "--goal", "G", "--next-step", "stepA\nstepB|X")
        out = self.run_state("report").stdout
        self.assertIn("line1 line2\\|PIPE TAB", out)
        self.assertIn("stepA stepB\\|X", out)

    def test_path_guard_and_secret_patterns(self):
        self.assertFalse(path_allowed("secrets/prod/keys.txt", [], ["secrets\\"]))
        self.assertFalse(path_allowed("secrets/prod/keys.txt", [], ["secrets/"]))
        self.assertFalse(path_allowed("src/a.py", [], ["src/**/*.py"]))
        self.assertFalse(path_allowed("src/deep/b.py", [], ["src/**/*.py"]))
        self.assertFalse(path_allowed("notes/a.log", [], ["*.log"]))
        for text in ("-----BEGIN ENCRYPTED PRIVATE KEY-----", "-----BEGIN OPENSSH PRIVATE KEY-----",
                     "token: gho_" + "a" * 36, "token: ghs_" + "b" * 36, "key = sk-proj-" + "c" * 30,
                     '"sk-live-abcdefghijklmnopqrst"'):
            self.assertTrue(_secret_hit(text), text)
        self.assertFalse(_secret_hit("the task-runner-configuration-for-nightly job"))
        self.assertFalse(_secret_hit("disk-utility-backup-script-v2 archive"))

    def test_version_consistency_across_files(self):
        import autopilot
        repo_root = Path(__file__).resolve().parent.parent
        version = autopilot.__version__
        for rel, needle in (
            ("SKILL.md", "version: {}".format(version)),
            ("agents/openai.yaml", "version: {}".format(version)),
            ("references/overview.md", "Version {}".format(version)),
            ("README.md", "Version {}".format(version)),
            ("README.zh-CN.md", "版本 {}".format(version)),
            ("CHANGELOG.md", "## {} (".format(version)),
        ):
            self.assertIn(needle, (repo_root / rel).read_text(encoding="utf-8"), rel)

    def test_directives_and_agent_detect(self):
        self.run_state("init")
        self.run_state("directive-add", "--text", "rule A")
        self.run_state("directive-add", "--text", "rule B")
        data = json.loads(self.run_state("directive-list").stdout)
        self.assertEqual([d["index"] for d in data["directives"]], [1, 2])
        self.assertIn("as shown by directive-list", self.run_state("directive-remove", "--index", "9").stderr)
        result = self.run_state("directive-remove", "--index", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([d["text"] for d in json.loads(self.run_state("directive-list").stdout)["directives"]],
                         ["rule B"])
        env = dict(self.env)
        for var in ("OPENCODE", "CLAUDE_CODE", "CODEX", "SKILL_DIR", "AUTOPILOT_AGENT"):
            env.pop(var, None)
        env["AUTOPILOT_AGENT"] = "ClaudeCode"
        result = subprocess.run(
            [sys.executable, str(self.script), "detect-agent", "--repo", str(self.repo), "--home", str(self.tmp)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            encoding="utf-8", errors="replace", env=env)
        self.assertIn("not one of", result.stderr)
        env["OPENCODE"] = ""
        result = subprocess.run(
            [sys.executable, str(self.script), "detect-agent", "--repo", str(self.repo), "--home", str(self.tmp)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            encoding="utf-8", errors="replace", env=env)
        self.assertEqual(json.loads(result.stdout)["agent"], "generic")
        (self.repo / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
        payload = json.loads(self.run_state("detect-verify", "--json").stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("detected", payload)

    def test_migration_push_and_json_contracts(self):
        self.run_state("init", "--push")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["schema"] = 5
        state.pop("goal_seeds", None)
        state_path.write_text(json.dumps(state), encoding="utf-8")
        self.run_state("read")
        self.assertEqual(json.loads(state_path.read_text(encoding="utf-8"))["schema"], 7)
        self.assertIn("state-migrate", (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8"))
        result = self.run_state("push", "--json")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertFalse(json.loads(result.stdout)["ok"])
        self.assertIn("No git remote is configured", json.loads(result.stdout)["message"])
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        self.add_file("f.py")
        self.git("config", "--local", "--unset", "user.name")
        self.git("config", "--local", "--unset", "user.email")
        result = self.run_state("commit", "--summary", "s", "--json")
        self.assertFalse(json.loads(result.stdout)["ok"])
        self.assertIn("Git identity is not configured", json.loads(result.stdout)["message"])

    def test_git_push_prefers_origin_over_alphabetical_first(self):
        origin = Path(self.tmp) / "origin.git"
        fork = Path(self.tmp) / "a-fork.git"
        for remote in (origin, fork):
            self.git("init", "-q", "--bare", str(remote))
        self.git("remote", "add", "fork", str(fork))
        self.git("remote", "add", "origin", str(origin))
        self.add_file("f.py")
        self.git("commit", "-q", "-m", "x")
        branch = (self.repo / ".git" / "HEAD").read_text(encoding="utf-8").strip().split("/")[-1]
        output, err = ap_io.git_push(self.repo)
        self.assertIsNone(err, err)
        self.assertNotEqual(self.git("ls-remote", str(origin), "refs/heads/" + branch).stdout.strip(), "")
        self.assertEqual(self.git("ls-remote", str(fork), "refs/heads/" + branch).stdout.strip(), "")

    def test_subprocess_entry_and_report_paths(self):
        self.run_state("init")
        self.run_state("goal-met", "--goal", "G", "--next-step", "seed \U0001f680 title")
        env = dict(self.env)
        env.pop("PYTHONIOENCODING", None)
        result = subprocess.run(
            [sys.executable, str(self.script), "check", "--brief", "--repo", str(self.repo)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            encoding="utf-8", errors="replace", env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        outside = Path(self.tmp) / "elsewhere"
        outside.mkdir()
        result = subprocess.run(
            [sys.executable, str(self.script), "report", "--repo", str(self.repo), "--output", "out.md"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            encoding="utf-8", errors="replace", env=self.env, cwd=str(outside))
        self.assertTrue((self.repo / "out.md").exists())
        self.assertFalse((outside / "out.md").exists())
        self.assertIsNone(ap_io.parse_deadline("+" + "9" * 30 + "w"))
        self.assertIsNone(ap_io.parse_deadline("+not-a-duration"))
        self.assertIsNotNone(ap_io.parse_deadline("+1h"))

    def test_dry_run_mutates_nothing(self):
        self.run_state("init", "--push")
        self.git("commit", "--allow-empty", "-q", "-m", "base")
        self.run_state("directive-add", "--text", "rule")
        self.run_state("backlog-add", "--title", "seeded", "--value", "3", "--effort", "1")
        self.run_state("backlog-add", "--title", "work", "--value", "4", "--effort", "2")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "work")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("begin-round", "--title", "t", "--reason", "r", "--candidate-id", "candidate-002")
        self.run_state("goal-met", "--goal", "G", "--next-step", "N")

        def snapshot():
            directives_path = self.repo / ".autopilot" / "directives.json"
            return (
                (self.repo / ".autopilot" / "state.json").read_text(encoding="utf-8"),
                (self.repo / ".autopilot" / "backlog.json").read_text(encoding="utf-8"),
                directives_path.read_text(encoding="utf-8") if directives_path.exists() else "",
                self.git("rev-parse", "HEAD").stdout,
            )

        before = snapshot()
        for command, args in (("complete-round", ("--summary", "s")),
                              ("block-round", ("--reason", "b")),
                              ("cancel-round", ("--reason", "c"))):
            result = self.run_state(command, *args, "--dry-run")
            self.assertEqual(result.returncode, 0, (command, result.stderr))
            self.assertIn("[DRY-RUN]", result.stderr, command)
            self.assertEqual(snapshot(), before, command)
        self.run_state("cancel-round", "--reason", "close")
        self.run_state("goal-met", "--goal", "G", "--next-step", "N")
        before = snapshot()
        for command, args in (
            ("goal-met", ("--goal", "G", "--next-step", "N")),
            ("seed-reject", ("--id", "seed-001", "--reason", "x")),
            ("undo-round", ("--sha", sha)),
            ("analysis-save", ("--content", "{}")),
            ("directive-remove", ("--index", "1")),
            ("backlog-update", ("--id", "candidate-001", "--value", "5")),
            ("ensure-branch", ()), ("push", ()), ("branch-gc", ()),
        ):
            result = self.run_state(command, *args, "--dry-run")
            self.assertEqual(result.returncode, 0, (command, result.stderr))
            self.assertIn("[DRY-RUN]", result.stderr, command)
            self.assertEqual(snapshot(), before, command)
        # finish --dry-run 会诚实回答 gate 结局（轮 15 candidate-296）：
        # 有工作没停机条件时报 REFUSE（exit 2），无论 0 还是 2，零变更不变。
        finish_dry = self.run_state("finish", "--dry-run")
        self.assertIn(finish_dry.returncode, (0, 2), finish_dry.stderr)
        self.assertEqual(snapshot(), before, "finish")
        self.assertFalse((self.repo / ".git" / "REVERT_HEAD").exists())

    def test_uninitialized_guard_matrix(self):
        for command in ("directive-list", "secret-scan", "retrospective", "analysis-load"):
            result = self.run_state(command)
            self.assertNotEqual(result.returncode, 0, command)
            self.assertNotIn("Traceback", result.stderr, command)
            self.assertIn("not initialized", result.stderr, command)
        for command, args in (("read", ()), ("goal-met", ("--goal", "G")),
                              ("seed-reject", ("--id", "seed-001", "--reason", "r"))):
            result = self.run_state(command, *args)
            self.assertNotEqual(result.returncode, 0, command)
            self.assertNotIn("Traceback", result.stderr, command)
            self.assertIn("state.json not found", result.stderr, command)
        # report 走同族守卫（轮 14 candidate-294）：未初始化时报
        # "Autopilot not initialized" 且 JSON 模式仍是单对象
        result = self.run_state("report")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("not initialized", result.stderr)

    def test_complete_round_push_fail_and_backlog_guard(self):
        self.run_state("init", "--push")
        self.git("remote", "add", "origin", str(Path(self.tmp) / "no-such-origin.git"))
        self.run_state("backlog-add", "--title", "t", "--value", "3", "--effort", "1")
        self.run_state("begin-round", "--title", "t", "--reason", "r", "--candidate-id", "candidate-001")
        self.add_file("f.py")
        self.git("add", "-A")
        r = self.run_state("commit", "--summary", "s")
        sha = [l.split()[2].rstrip(":") for l in r.stdout.splitlines() if l.startswith("[OK] Committed ")][0]
        result = self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("push failed", result.stdout + result.stderr)
        self.assertEqual(self.read_json("state.json")["history"][-1]["status"], "completed")
        # backlog without init / corrupt state
        other = Path(self.tmp) / "fresh"
        other.mkdir()
        result = self.run_state("backlog-add", "--title", "t", "--value", "3", "--effort", "1", "--repo", str(other))
        self.assertIn("not initialized", result.stderr)
        (self.repo / ".autopilot" / "state.json").write_text("{ not json", encoding="utf-8")
        result = self.run_state("backlog-add", "--title", "t", "--value", "3", "--effort", "1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)

    def test_undo_round_merge_commit_points_at_mainline(self):
        self.run_state("init")
        self.git("checkout", "-q", "-b", "side")
        self.add_file("conflict.txt", "side\n")
        self.git("commit", "-q", "-m", "side change")
        self.git("checkout", "-q", self.initial_branch)
        self.add_file("other.txt", "main\n")
        self.git("commit", "-q", "-m", "main change")
        self.git("merge", "-q", "--no-edit", "side")
        merge_sha = self.git("rev-parse", "HEAD").stdout.strip()
        result = self.run_state("undo-round", "--sha", merge_sha)
        self.assertIn("merge commit", result.stderr)
        self.assertEqual(self.read_json("state.json")["reverted_rounds"], 0)

    def test_check_expansion_tolerates_corrupt_seed_entries(self):
        self.run_state("init")
        self.run_state("goal-met", "--goal", "G", "--next-step", "real seed")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["goal_seeds"] = ["oops", 42, None] + state["goal_seeds"]
        state["goal_events"] = ["bad-event"] + state["goal_events"]
        state_path.write_text(json.dumps(state), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["phase"], "iterate")

class BacklogManageTests(RepoTest):
    def test_backlog_add_warns_without_evidence(self):
        """扩展阶段候选必须带证据（Batch 3 实测：5 条 lens 候选全部
        evidence=None，因为 helper 不提醒）。seed promote 豁免。"""
        self.run_state("init")
        result = self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4", "--effort", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No --evidence", result.stderr)
        result = self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "4",
                                "--effort", "2", "--evidence", "tests/test_x.py:10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("No --evidence", result.stderr)

    def test_backlog_update_and_remove(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r", "--value", "3", "--effort", "3")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        result = self.run_state("backlog-update", "--id", cid, "--value", "5", "--effort", "1", "--title", "T2")
        self.assertEqual(result.returncode, 0, result.stderr)
        c = self.read_json("backlog.json")["candidates"][0]
        self.assertEqual(c["value"], 5)
        self.assertEqual(c["effort"], 1)
        self.assertEqual(c["title"], "T2")
        result = self.run_state("backlog-remove", "--id", cid)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("backlog.json")["candidates"], [])

    def test_backlog_update_validation(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        result = self.run_state("backlog-update", "--id", cid, "--value", "9")
        self.assertNotEqual(result.returncode, 0)

    def test_backlog_update_status(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r")
        cid = self.read_json("backlog.json")["candidates"][0]["id"]
        result = self.run_state("backlog-update", "--id", cid, "--status", "blocked")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read_json("backlog.json")["candidates"][0]["status"], "blocked")

    def test_backlog_list_requires_init(self):
        result = self.run_state("backlog-list")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not initialized", result.stderr.lower())


class PureHelperUnitTests(unittest.TestCase):
    """Pure helpers via the autopilot_state entry module (no git setup)."""

    @classmethod
    def setUpClass(cls):
        import sys as _sys
        if str(SCRIPT.parent) not in _sys.path:
            _sys.path.insert(0, str(SCRIPT.parent))
        import autopilot_state as ap
        cls.ap = ap

    def test_detect_shell_and_skill_root(self):
        """mine test-gap（轮 5）：detect_shell 与 skill_root 此前无直接测试。"""
        from autopilot import agent
        old = {k: os.environ.get(k) for k in ("MSYSTEM", "SHELL")}
        try:
            if os.name == "nt":
                os.environ["MSYSTEM"] = "MINGW64"
                self.assertEqual(agent.detect_shell("powershell"), "bash")
                os.environ.pop("MSYSTEM", None)
                os.environ["SHELL"] = "C:\\Git\\bin\\bash.exe"
                self.assertEqual(agent.detect_shell("powershell"), "bash")
                os.environ.pop("SHELL", None)
                self.assertEqual(agent.detect_shell("powershell"), "powershell")
            else:
                # 非 Windows 不读 MSYSTEM/SHELL：直通 profile 默认
                self.assertEqual(agent.detect_shell("powershell"), "powershell")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        root = agent.skill_root()
        self.assertTrue((root / "SKILL.md").exists())
        self.assertTrue((root / "scripts" / "autopilot_state.py").exists())

    def test_parse_time_and_numstat(self):
        ap = self.ap
        for value in ("2020-01-01T00:00:00+00:00", "2020-01-01T00:00:00+0000",
                      "2020-01-01T00:00:00Z", "2020-01-01T00:00:00+08:00"):
            self.assertIsNotNone(ap.parse_time(value), value)
        self.assertIsNone(ap.parse_time("not-a-time"))
        self.assertIsNone(ap.parse_time(None))
        text, binary = ap._parse_numstat("1\t2\tfile.py\n3\t4\tfile2.py\n")
        self.assertEqual((text, binary), (10, 0))
        text, binary = ap._parse_numstat("-\t-\tblob.bin\n-\t-\timg.png\n")
        self.assertEqual((text, binary), (0, 2))

    def test_stop_reasons_table(self):
        ap = self.ap
        base = {
            "finished_at": None, "stop_reason": None, "goals": [], "completed_goals": [],
            "completed_rounds": 0, "blocked_rounds": 0, "history": [],
            "estimated_tokens_used": 0, "last_activity_at": None, "started_at": None,
        }
        cases = [
            (dict(base, estimated_tokens_used=50),
             {"goals": [], "max_rounds": None, "max_minutes": None, "max_tokens": 10,
              "max_blocked_in_a_row": None}, "max_tokens"),
            (dict(base, last_activity_at="2020-01-01T00:00:00+00:00",
                  started_at="2020-01-01T00:00:00+00:00"),
             {"goals": [], "max_rounds": None, "max_minutes": 1, "max_tokens": None,
              "max_blocked_in_a_row": None}, "max_minutes"),
            (dict(base),
             {"goals": [], "max_rounds": None, "max_minutes": None, "max_tokens": None,
              "max_blocked_in_a_row": None, "deadline": "2000-01-01T00:00:00+00:00"}, "deadline"),
        ]
        for state, cfg, needle in cases:
            self.assertIn(needle, ap.compute_stop_reason(state, cfg), needle)
        state = dict(base)
        cfg = {"goals": [], "max_rounds": None, "max_minutes": None, "max_tokens": None,
               "max_blocked_in_a_row": None, "deadline": "2999-01-01T00:00:00+00:00"}
        self.assertIsNone(ap.compute_stop_reason(state, cfg))

    def test_goals_score_rank_and_stats(self):
        ap = self.ap
        state = {"goals": [], "completed_goals": ["A"]}
        config = {"goals": ["A", "B"], "expand_after_goals": False}
        self.assertFalse(ap.all_goals_met(config, state))
        self.assertEqual(ap._candidate_score({"value": "x", "effort": "y"}), 1.0)
        self.assertEqual(ap._candidate_score({"value": 5, "effort": 2}), 2.5)
        backlog = {"candidates": [
            {"id": "candidate-001", "title": "a", "value": 5, "effort": 1, "risk": 1,
             "type": "bugfix", "status": "pending"},
            {"id": "candidate-002", "title": "b", "value": 3, "effort": 5, "risk": 3,
             "type": "feature", "status": "pending"},
        ]}
        cfg = {"ranking_mode": "classic", "min_candidate_value": None,
               "max_same_type_per_round": None, "type_saturation_threshold": 2}
        ranked = ap.rank_candidates(backlog, cfg, progress=0.0, completed_goals=[])
        self.assertEqual(ranked[0]["id"], "candidate-001")
        self.assertEqual(ap_state.split_goals("改进A，并且改进B"), ["改进A", "改进B"])
        stats = ap.compute_type_stats({"candidates": [
            {"status": "completed", "type": "bugfix", "value": 3},
            {"status": "blocked", "type": "bugfix", "value": 2},
        ]})
        self.assertIn("bugfix", stats)

class IoAppendLogTests(unittest.TestCase):
    """candidate-377：io.append_log 是全部审计事件的落点（12+ 命令共用），
    此前零直测。锁四条契约：JSONL 行结构与 ts、unicode 原样、超限三代轮转、
    OSError 软失败（WARN 不抛）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="autopilot-appendlog-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()

    def _log_lines(self, path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_append_log_writes_jsonl_entry(self):
        ap_io.append_log(self.repo, "commit", "error", reason="nothing staged", paths=["a.py"])
        entry = self._log_lines(self.repo / ".autopilot" / "log.jsonl")[0]
        self.assertEqual(entry["event"], "commit")
        self.assertEqual(entry["status"], "error")
        self.assertEqual(entry["reason"], "nothing staged")
        self.assertEqual(entry["paths"], ["a.py"])
        self.assertIsNotNone(ap_io.parse_time(entry["ts"]))

    def test_append_log_appends_and_preserves_unicode(self):
        ap_io.append_log(self.repo, "begin-round", "success", title="注册表轮")
        ap_io.append_log(self.repo, "complete-round", "success", summary="轮次收官")
        entries = self._log_lines(self.repo / ".autopilot" / "log.jsonl")
        self.assertEqual([e["event"] for e in entries], ["begin-round", "complete-round"])
        self.assertEqual(entries[0]["title"], "注册表轮")

    def test_append_log_rotates_three_generations(self):
        # 每条自带 >200B 的 reason，保证每次 append 都越过阈值各轮转一代。
        filler = "x" * 250
        with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 200), \
                mock.patch.object(ap_io, "LOG_ROTATE_KEEP", 3):
            for index in range(1, 6):
                ap_io.append_log(self.repo, "event-{}".format(index), "success", note=filler)
        log_dir = self.repo / ".autopilot"
        # KEEP=3：.3=[e2], .2=[e3], .1=[e4], log=[e5]；最老的 e1 被丢弃
        self.assertEqual(self._log_lines(log_dir / "log.jsonl.3")[0]["event"], "event-2")
        self.assertEqual(self._log_lines(log_dir / "log.jsonl.2")[0]["event"], "event-3")
        self.assertEqual(self._log_lines(log_dir / "log.jsonl.1")[0]["event"], "event-4")
        self.assertEqual(self._log_lines(log_dir / "log.jsonl")[0]["event"], "event-5")
        self.assertFalse((log_dir / "log.jsonl.4").exists(), "no fourth generation")

    def test_append_log_soft_fails_on_unwritable_target(self):
        target = self.repo / ".autopilot" / "log.jsonl"
        target.parent.mkdir()
        target.mkdir()  # 目录占用目标路径：open("a") 必抛 OSError 子类
        stderr = StringIO()
        with mock.patch.object(ap_io, "LOG_ROTATE_BYTES", 10):
            with redirect_stderr(stderr):
                ap_io.append_log(self.repo, "commit", "error", reason="boom")
        self.assertIn("[WARN] Failed to append", stderr.getvalue())


class EstimateTokensUnitTests(RepoTest):
    """candidate-388：run 级单调记账（io.estimate_tokens_for_round）直测。
    锁六条契约：空 run 零计费（TOKEN_BASE 不落零差轮）、首轮 500+12/行、
    水位线防重复计费、改小不退账、二进制按文件平价、坏 base sha fail-closed。"""

    def _initial_commit(self):
        (self.repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        self.git("add", "seed.txt")
        self.git("commit", "-q", "-m", "seed")
        return self.git("rev-parse", "HEAD").stdout.strip()

    def test_empty_run_bills_zero(self):
        head = self._initial_commit()  # RepoTest 已含 README 1 行，从 HEAD 起算
        result = ap_io.estimate_tokens_for_round(self.repo, head, 0, 0)
        self.assertEqual(result, (0, 0, 0))  # 零差不收 TOKEN_BASE

    def test_first_round_charges_base_plus_lines(self):
        run_start = self._initial_commit()
        (self.repo / "b.txt").write_text("1\n2\n3\n", encoding="utf-8")
        self.git("add", "b.txt")
        tokens, total_t, total_b = ap_io.estimate_tokens_for_round(self.repo, run_start, 0, 0)
        self.assertEqual((tokens, total_t, total_b), (500 + 3 * 12, 3, 0))

    def test_monotonic_marks_prevent_double_billing(self):
        run_start = self._initial_commit()
        (self.repo / "b.txt").write_text("1\n2\n3\n", encoding="utf-8")
        self.git("add", "b.txt")
        first = ap_io.estimate_tokens_for_round(self.repo, run_start, 0, 0)
        self.assertEqual(first[0], 500 + 3 * 12)
        self.git("commit", "-q", "-m", "b")  # 提交后行数离开 worktree 差
        again = ap_io.estimate_tokens_for_round(self.repo, run_start, first[1], first[2])
        self.assertEqual(again[0], 0)  # 已计费行不再计费
        self.assertEqual(again[1], 3)  # 总量口径不变
        (self.repo / "b.txt").write_text("1\n2\n3\n4\n5\n", encoding="utf-8")
        self.git("add", "b.txt")
        third = ap_io.estimate_tokens_for_round(self.repo, run_start, first[1], first[2])
        self.assertEqual(third[0], 500 + 2 * 12)  # 只对增量收

    def test_observation_below_marks_clamps_to_zero(self):
        # max(0, total-billed) 的夹零契约：_close_round 持久化的单调水位线
        # 高于本次观测时（行被提交/重写），本轮 0 计费、绝不退账。
        run_start = self._initial_commit()
        (self.repo / "b.txt").write_text("1\n2\n3\n", encoding="utf-8")
        self.git("add", "b.txt")
        tokens, total_t, total_b = ap_io.estimate_tokens_for_round(self.repo, run_start, 100, 5)
        self.assertEqual((tokens, total_t, total_b), (0, 3, 0))

    def test_binary_files_flat_cost(self):
        run_start = self._initial_commit()
        (self.repo / "blob.bin").write_bytes(b"\x00\x01\x02binary")
        self.git("add", "blob.bin")
        tokens, total_t, total_b = ap_io.estimate_tokens_for_round(self.repo, run_start, 0, 0)
        self.assertEqual((tokens, total_t, total_b), (500 + 100, 0, 1))

    def test_worktree_and_index_combined(self):
        run_start = self._initial_commit()
        (self.repo / "b.txt").write_text("1\n2\n3\n", encoding="utf-8")
        self.git("add", "b.txt")          # index +3
        with open(self.repo / "b.txt", "a", encoding="utf-8") as handle:
            handle.write("4\n5\n6\n7\n")  # worktree 再 +4
        _, total_t, _ = ap_io.estimate_tokens_for_round(self.repo, run_start, 0, 0)
        self.assertEqual(total_t, 7)

    def test_bad_start_sha_fails_closed(self):
        self._initial_commit()
        with self.assertRaises(SystemExit):
            ap_io.estimate_tokens_for_round(self.repo, "deadbeef" * 5 + "0000", 0, 0)


class HeadProbeTests(RepoTest):
    """candidate-390：io.head_sha 单探针契约 + analysis 探针复用预载文档。"""

    def test_head_sha_none_without_commits(self):
        bare = Path(tempfile.mkdtemp(prefix="autopilot-headsha-"))
        self.addCleanup(shutil.rmtree, bare, ignore_errors=True)
        self.assertIsNone(ap_io.head_sha(bare))  # 无 git/无提交 → None
        self.git("commit", "-q", "--allow-empty", "-m", "init")
        self.assertEqual(len(ap_io.head_sha(self.repo)), 40)

    def test_analysis_validity_returns_parsed_doc(self):
        self.run_state("init")
        status, reason, doc = ap_state.analysis_validity(self.repo)
        self.assertEqual(status, "missing")
        self.assertIsNone(doc)
        content = {"scanned": True}
        self.run_state("analysis-save", "--content", json.dumps(content))
        status, reason, doc = ap_state.analysis_validity(self.repo)
        self.assertEqual(status, "fresh")
        self.assertEqual(doc.get("analysis"), content)  # 解析结果随三元组带出
        # commits_behind 接受预载文档，不再二次解析
        self.assertIsNotNone(ap_state.analysis_commits_behind(self.repo, analysis=doc))


class Python36FloorTests(unittest.TestCase):
    """directive：代码必须兼容 Python 3.6+。dashboard 曾用 3.8 的 unlink
    missing-ok 旗标与 3.7 的 capture_output kwargs 打破 README 的 3.6+ 承诺
    （candidate-395）——源码静态守卫防回归。token 扫描是粗粒度：
    autopilot 包源码内不得出现这两个 token（含注释/文档串）。"""

    FORBIDDEN_TOKENS = ("missing_ok", "capture_output")

    def test_no_post36_only_apis_in_package(self):
        pkg_dir = Path(autopilot.__file__).resolve().parent
        offenders = []
        for path in sorted(pkg_dir.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for token in self.FORBIDDEN_TOKENS:
                if token in text:
                    offenders.append("{}: {}".format(path.name, token))
        self.assertEqual(offenders, [])


class OptimizationTests(RepoTest):
    """Dirty-tree rules, budgets, deadline, JSON shapes, config errors."""

    def test_dirty_tree_rules(self):
        (self.repo / "x.txt").write_text("x\n", encoding="utf-8")
        self.assertNotEqual(self.run_state("init").returncode, 0)
        self.assertEqual(self.run_state("init", "--allow-uncommitted-changes").returncode, 0)
        self.assertEqual(self.run_state("begin-round", "--title", "t", "--reason", "r").returncode, 0)
        self.run_state("cancel-round", "--reason", "x")
        self.run_state("init", "--force")
        self.assertNotEqual(self.run_state("begin-round", "--title", "t", "--reason", "r").returncode, 0)

    def test_budget_and_round_stops(self):
        self.run_state("init", "--max-tokens", "1", "--max-rounds", "20")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        self.add_file()
        self.run_state("commit", "--summary", "s")
        self.run_state("complete-round", "--summary", "s", "--tokens", "50")
        brief = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(brief["continue"])
        self.run_state("init", "--force", "--max-rounds", "1")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        self.run_state("complete-round", "--summary", "s")
        self.assertIn("stopped", self.run_state("begin-round", "--title", "t", "--reason", "r").stderr.lower())

    def test_deadline_config_is_stop_condition(self):
        self.assertEqual(self.run_state("init", "--deadline", "+1h").returncode, 0)
        self.assertTrue(self.read_json("config.json").get("deadline"))
        brief = json.loads(self.run_state("check", "--brief").stdout)
        self.assertIn("budget", brief)
        self.assertEqual(self.run_state("init", "--force", "--deadline", "+1d").returncode, 0)
        # invalid date string: rejected cleanly or resolved — never a traceback
        result = self.run_state("init", "--force", "--deadline", "garbage-when")
        self.assertNotIn("Traceback", result.stderr)

    def test_json_shapes_and_invalid_sha(self):
        payload = json.loads(self.run_state("init", "--json").stdout)
        self.assertTrue(payload["ok"])
        self.assertIn("run_id", payload)
        self.git("commit", "--allow-empty", "-q", "-m", "base")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        self.assertNotEqual(self.run_state("complete-round", "--summary", "s",
                                           "--commit-sha", "deadbeef").returncode, 0)
        self.assertEqual(self.run_state("complete-round", "--summary", "s").returncode, 0)

    def test_config_errors_clean(self):
        self.run_state("init")
        (self.repo / ".autopilot" / "config.json").write_text("{", encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        (self.repo / ".autopilot" / "config.json").write_text(json.dumps({"max_rounds": "10"}), encoding="utf-8")
        result = self.run_state("check")
        self.assertIn("max_rounds", result.stderr)

    def test_binary_scope_and_init_flags(self):
        self.run_state("init", "--max-round-scope", "2")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        (self.repo / "b.bin").write_bytes(b"\x00\x01\x02")
        self.git("add", "b.bin")
        self.assertNotEqual(self.run_state("commit", "--summary", "s").returncode, 0)
        self.run_state("init", "--force", "--check-commands", "echo ok", "--candidates-per-round", "2",
                       "--commit-every-rounds", "1", "--verify-every-rounds", "1")
        cfg = self.read_json("config.json")
        self.assertEqual((cfg["candidates_per_round"], cfg["check_commands"]), (2, ["echo ok"]))

    def test_push_rules(self):
        self.run_state("init")
        self.assertIn("push is disabled", self.run_state("push").stderr)
        self.run_state("init", "--force", "--push")
        origin = Path(self.tmp) / "origin.git"
        self.git("init", "-q", "--bare", str(origin))
        self.git("remote", "add", "origin", str(origin))
        self.assertEqual(self.run_state("push").returncode, 0)

    def test_finish_auto_cancels_open_round(self):
        self.run_state("init", "--max-rounds", "2")
        self.run_state("begin-round", "--title", "open", "--reason", "r")
        self.assertEqual(self.run_state("finish", "--force").returncode, 0)
        self.assertIsNone(self.read_json("state.json")["current_round"])
        self.assertEqual(self.read_json("state.json")["cancelled_rounds"], 1)

class FeatureTests(RepoTest):
    """End-to-end feature contracts (consolidated from 17 methods)."""

    def test_subcommand_version_probe(self):
        """轮 22（candidate-325）：--version 在子命令后也可用（装机后确认
        「装的是哪个版本」的基础探针；此前报 unrecognized arguments）。"""
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "init", "--version"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("auto-iterate-project", result.stdout)

    def test_backlog_pick_guard_and_stats_sync(self):
        """轮 14（candidate-295）：backlog-pick 不得改写 completed/blocked
        账本；pick 后 type_stats 与 backlog 保持同步。"""
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("begin-round", "--title", "r", "--reason", "x", "--candidate-id", "candidate-001")
        self.add_file("a.py", "a = 1\n")
        self.run_state("commit", "--summary", "w")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("backlog-pick", "--id", "candidate-001")
        self.assertNotEqual(result.returncode, 0)
        # 非 JSON 模式的拒绝消息走 stderr（emit_result 契约）
        self.assertIn("already 'completed'", result.stdout + result.stderr)
        self.assertEqual(self.read_json("backlog.json")["candidates"][0]["status"], "completed")
        self.run_state("backlog-add", "--title", "U", "--reason", "r", "--value", "4", "--effort", "2")
        self.assertEqual(self.run_state("backlog-pick", "--id", "candidate-002").returncode, 0)
        self.assertEqual(self.read_json("backlog.json")["candidates"][1]["status"], "picked")
        stats = self.read_json("state.json").get("type_stats") or {}
        self.assertEqual((stats.get("feature") or {}).get("completed"), 1)

    def test_dashboard_ensure_warns_instead_of_silent_none(self):
        """轮 15（candidate-304）：ensure_dashboard 失败必须留 warn 事件，
        不再静默返回 None（「面板为什么没起来」要有答案）。"""
        from autopilot import dashboard
        from unittest import mock
        self.run_state("init")
        self.run_state("config-set", "--dashboard")
        with mock.patch.object(dashboard, "read_info", side_effect=RuntimeError("boom")):
            result = dashboard.ensure_dashboard(self.repo, {"dashboard": {"enabled": True}})
        self.assertIsNone(result)
        events = [
            json.loads(line)
            for line in (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        warns = [e for e in events if e.get("event") == "dashboard" and e.get("status") == "warn"]
        self.assertTrue(warns)
        self.assertIn("ensure failed", warns[-1].get("reason", ""))

    def test_finish_dry_run_reports_gate_refusal(self):
        """轮 15（candidate-296）：finish --dry-run 的预检必须回答真实
        调用的结局——gate 会拒的 dry-run 报 REFUSE（exit 2），不谎报成功。"""
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("mine", "--apply", "--dry-run")
        result = self.run_state("finish", "--dry-run", "--reason", "not yet")
        self.assertEqual(result.returncode, 2)
        self.assertIn("Would REFUSE to finish", result.stderr)

    def test_init_dry_run_validates_secret_pattern(self):
        """轮 15（candidate-296）：init --dry-run 也要过 validate_config——
        坏 --secret-pattern 正则的预检必须失败而不是谎报成功。"""
        result = self.run_state("init", "--dry-run", "--force",
                                "--secret-pattern", "[")
        self.assertNotEqual(result.returncode, 0)

    def test_token_estimate_fails_closed_on_bad_base(self):
        """轮 13（candidate-297）：numstat 读不出来时计费 fail-closed——
        静默按 0 行会让 max_tokens 软预算失效且无警告。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["run_start_sha"] = "0" * 40  # 不存在的提交：diff 必失败
        state_path.write_text(json.dumps(state), encoding="utf-8")
        result = self.run_state("complete-round", "--summary", "done")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refusing to treat the diff as empty", result.stderr)

    def test_report_json_uninitialized_contract(self):
        """轮 13（candidate-294）：report --json 未初始化时返回 ok:false 的
        JSON 对象而非纯文本 stderr（与 retrospective 同族守卫）。"""
        result = self.run_state("report", "--json")
        self.assertNotEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("not initialized", payload["message"])

    def test_io_current_branch_and_has_commits(self):
        """轮 11 test-gap（candidate-292/293）：io 层两个基础探测——
        已提交/committed 分支名、detached 报 HEAD、unborn 仓库 has_commits False。
        （RepoTest 基类自带 initial commit，unborn 场景用手工新仓库。）"""
        from autopilot import io as _io
        self.assertTrue(_io.has_commits(self.repo))
        self.assertEqual(_io.current_branch(self.repo), self.initial_branch)
        head_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("checkout", "-q", "--detach", head_sha)
        self.assertEqual(_io.current_branch(self.repo), "HEAD")
        self.git("checkout", "-q", self.initial_branch)
        fresh = Path(self.tmp) / "unborn"
        fresh.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=str(fresh),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertFalse(_io.has_commits(str(fresh)))
        self.assertTrue(len(_io.current_branch(str(fresh))) > 0)

    def test_report_and_undo_round(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "handover-A", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("backlog-add", "--title", "handover-B", "--reason", "r", "--value", "3", "--effort", "1")
        # 有就绪候选时 begin-round 必须显式选人（护栏本身正确）——
        # handover-A 被消费，handover-B 留给交接表。
        self.run_state("begin-round", "--title", "t", "--reason", "r", "--candidate-id", "candidate-001")
        self.add_file()
        self.run_state("commit", "--summary", "add")
        self.run_state("complete-round", "--summary", "done")
        self.assertEqual(self.run_state("report").returncode, 0)
        self.assertEqual(self.run_state("report", "--output", "out.md").returncode, 0)
        report = (self.repo / "out.md").read_text(encoding="utf-8")
        # Pending handover section (candidate-273): the next run must see
        # where to pick up without re-mining.
        self.assertIn("待办交接", report)
        self.assertIn("handover-A", report)
        self.assertIn("handover-B", report)
        self.assertTrue((self.repo / "out.md").exists())
        result = self.run_state("undo-round", "--sha", "HEAD", "--summary", "bad")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.run_state("undo-round", "--sha", "notasha").returncode, 0)
        self.run_state("begin-round", "--title", "t", "--reason", "r", "--candidate-id", "candidate-002")
        self.assertNotEqual(self.run_state("undo-round", "--sha", "HEAD", "--summary", "x").returncode, 0)

    def test_allow_deny_paths(self):
        self.run_state("init", "--allow-path", "src/**", "--deny-path", "src/secret.txt")
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "ok.py").write_text("x=1\n", encoding="utf-8")
        self.git("add", "src/ok.py")
        self.assertEqual(self.run_state("commit", "--summary", "s").returncode, 0)
        self.run_state("begin-round", "--title", "t", "--reason", "r")
        (self.repo / "src" / "secret.txt").write_text("nope\n", encoding="utf-8")
        self.git("add", "src/secret.txt")
        self.assertNotEqual(self.run_state("commit", "--summary", "s").returncode, 0)

    def test_phase_report_interval(self):
        self.run_state("init", "--commit-every-rounds", "1", "--max-rounds", "20")
        for i in range(10):
            self.run_state("begin-round", "--title", "t%d" % i, "--reason", "r")
            self.run_state("complete-round", "--summary", "s")
        reports = list((self.repo / ".autopilot").glob("phase-report-round-*.md"))
        self.assertTrue(reports)

    def test_detect_verify_python(self):
        (self.repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        result = self.run_state("detect-verify", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertIn("detected", data)

    def test_detect_verify_discovers_bare_test_dir(self):
        """Fresh projects grow tests/ before packaging config; the test
        modules alone are already a pytest signal (1.11 实测回归：全新仓库
        detect-verify 落空，被迫手动 config-set）。"""
        tests_dir = self.repo / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        result = self.run_state("detect-verify", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["commands"], ["pytest"])

    def test_goals_from_prompt_split(self):
        result = self.run_state("init", "--goals-from-prompt", "改进A，并且改进B。另外修C")
        self.assertEqual(result.returncode, 0, result.stderr)
        goals = self.read_json("config.json")["goals"]
        self.assertTrue(len(goals) >= 2)

class SecretScanTests(RepoTest):
    def test_commit_refuses_secret(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("creds.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        result = self.run_state("commit", "--summary", "oops")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr.lower())

    def test_commit_allow_secrets_bypass(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("creds.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        result = self.run_state("commit", "--summary", "force", "--allow-secrets")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_commit_scan_secrets_disabled(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["scan_secrets"] = False
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("creds.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        result = self.run_state("commit", "--summary", "ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_commit_refuses_custom_pattern(self):
        self.run_state("init")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["secret_patterns"] = [r"MYTOKEN[0-9]{6}"]
        config_path.write_text(json.dumps(config), encoding="utf-8")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("t.py", "t = 'MYTOKEN123456'\n")
        result = self.run_state("commit", "--summary", "oops")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr.lower())

    def test_secret_scan_command(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("creds.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        result = self.run_state("secret-scan", "--json")
        self.assertNotEqual(result.returncode, 0)
        data = json.loads(result.stdout)
        self.assertFalse(data["clean"])
        self.assertTrue(data["findings"])


class AnalysisCacheTests(RepoTest):
    def test_analysis_missing(self):
        self.run_state("init")
        result = self.run_state("analysis-load")
        data = json.loads(result.stdout)
        self.assertFalse(data["valid"])
        self.assertEqual(data["status"], "missing")

    def test_analysis_save_load_fresh(self):
        self.run_state("init")
        result = self.run_state("analysis-save", "--content", '{"tree": ["src/"], "lang": "py"}')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_state("analysis-load")
        data = json.loads(result.stdout)
        self.assertTrue(data["valid"])
        self.assertEqual(data["status"], "fresh")
        self.assertEqual(data["analysis"]["tree"], ["src/"])

    def test_analysis_invalid_content_refused(self):
        self.run_state("init")
        result = self.run_state("analysis-save", "--content", "not-json")
        self.assertNotEqual(result.returncode, 0)

    def test_analysis_stale_after_commit(self):
        self.run_state("init")
        self.run_state("analysis-save", "--content", "{}")
        self.add_file("new.py")
        self.git("commit", "-q", "-m", "new")
        result = self.run_state("analysis-load")
        data = json.loads(result.stdout)
        self.assertFalse(data["valid"])
        self.assertEqual(data["status"], "stale")

    def test_analysis_stale_after_config_change(self):
        self.run_state("init")
        self.run_state("analysis-save", "--content", "{}")
        config_path = self.repo / ".autopilot" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["max_rounds"] = 3
        config_path.write_text(json.dumps(config), encoding="utf-8")
        result = self.run_state("analysis-load")
        data = json.loads(result.stdout)
        self.assertFalse(data["valid"])
        self.assertIn("config", data["reason"])


class BatchCommitTests(RepoTest):
    def test_complete_round_without_sha(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        result = self.run_state("complete-round", "--summary", "no commit yet")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["completed_rounds"], 1)
        self.assertIsNone(state["history"][-1]["commit_sha"])

    def test_batch_flush_backfills_batch_commit_sha(self):
        """seed-002 延伸（1.9）：flush --round N 时把批次 sha 回填给本批
        无独立 sha 的 completed 轮（观察台准逐轮锚点的数据源）。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        self.run_state("complete-round", "--summary", "r1 done")
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.add_file("b.py", "b = 2\n")
        self.run_state("complete-round", "--summary", "r2 done")
        result = self.run_state("commit", "--round", "2", "--summary", "flush")
        self.assertEqual(result.returncode, 0, result.stderr)
        history = self.read_json("state.json")["history"]
        by_round = {h["round"]: h for h in history}
        self.assertEqual(by_round[1]["batch_commit_sha"],
                         by_round[2]["batch_commit_sha"])
        self.assertIsNotNone(by_round[2].get("batch_commit_sha"))

    def test_token_no_double_count_batch(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file("a.py", "1\n2\n")
        self.run_state("complete-round", "--summary", "a")
        after_r1 = self.read_json("state.json")["estimated_tokens_used"]

        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.add_file("b.py", "3\n4\n5\n")
        self.run_state("complete-round", "--summary", "b")
        after_r2 = self.read_json("state.json")["estimated_tokens_used"]

        round2 = after_r2 - after_r1
        self.assertGreaterEqual(round2, 500)
        self.assertLess(round2, 550)

    def test_flush_warns_on_deferred_files_not_staged(self):
        """冲刷对账（1.11 实测事故的机制修复）：history.deferred_dirty_files
        在 commit 时与未提交集合对账，批内有未暂存的轮内产物 → WARN 点名，
        而不是让 agent 事后靠 git status 自行发现。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        # Written WITHOUT staging: a staged file cannot be missed by a flush.
        (self.repo / "deferred-work.py").write_text("d = 1\n", encoding="utf-8")
        self.run_state("complete-round", "--summary", "r1 leaves work uncommitted")
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.add_file("flush-me.py", "f = 1\n")
        self.git("add", "flush-me.py")
        result = self.run_state("commit", "--summary", "stages only part of the batch")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("deferred-work.py", result.stderr)
        self.assertIn("Run-deferred files", result.stderr)
        # Once the deferred file joins the batch, the warning goes quiet.
        self.git("add", "deferred-work.py")
        result = self.run_state("commit", "--round", "1", "--summary", "rest of the batch")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Run-deferred files", result.stderr)

    def test_history_records_full_candidate_batch(self):
        """A multi-candidate round's history entry must replay the whole batch
        (1.12 field test: only the first candidate_id survived there)."""
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4", "--effort", "2")
        self.run_state("backlog-add", "--title", "B", "--reason", "r", "--value", "3", "--effort", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x",
                       "--candidate-id", "candidate-001", "--candidate-id", "candidate-002")
        self.add_file("a.py", "a = 1\n")
        self.run_state("complete-round", "--summary", "both")
        entry = self.read_json("state.json")["history"][-1]
        self.assertEqual(entry["candidate_ids"], ["candidate-001", "candidate-002"])
        self.assertEqual(entry["candidate_id"], "candidate-001")

    def test_begin_round_batch_dirty_warn_deferred_wording(self):
        """Batch mode's dirty-tree warning must NOT advise 'commit them first'
        — accumulating until the flush round IS the correct action there
        (1.12 field test: rounds 2/3 got misleading advice)."""
        self.run_state("init", "--commit-every-rounds", "3")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        self.run_state("complete-round", "--summary", "deferred")
        result = self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("expected in", result.stderr.lower())
        self.assertIn("flush", result.stderr)
        self.assertNotIn("Consider committing or reverting", result.stderr)

    def test_resume_on_run_branch_with_deferred_work(self):
        """Cold-resume contract (Batch 4 field test): ensure-branch must be a
        no-op success when HEAD already sits on the run branch, even with a
        deferred-dirty tree — the tracked-changes refusal is for SWITCHES."""
        self.add_file("base.py", "b = 0\n")
        self.git("commit", "-q", "-m", "base")
        self.run_state("init", "--branch-mode", "feature", "--commit-every-rounds", "3")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        (self.repo / "base.py").write_text("b = 1\n", encoding="utf-8")
        self.run_state("complete-round", "--summary", "deferred")
        result = self.run_state("ensure-branch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Already on the run branch", result.stdout + result.stderr)
        # check's dirty warning uses the batch-deferred wording too (1.12.3
        # fixed begin-round; 1.12.4 syncs check).
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("expected in batch mode" in w for w in data["warnings"]))
        self.assertFalse(any("Commit or stash before starting the run" in w for w in data["warnings"]))


class DirectiveTests(RepoTest):
    def test_requires_init(self):
        result = self.run_state("directive-add", "--text", "x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not initialized", result.stderr.lower())

    def test_add_and_list(self):
        self.run_state("init")
        result = self.run_state("directive-add", "--text", "优先保证向后兼容")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_state("directive-add", "--text", "改动公共 API 前先 grep 调用方")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.run_state("directive-list").stdout)
        self.assertEqual(len(data["directives"]), 2)
        self.assertEqual(data["directives"][0]["text"], "优先保证向后兼容")

    def test_directive_add_requires_text(self):
        self.run_state("init")
        result = self.run_state("directive-add", "--text", "")
        self.assertNotEqual(result.returncode, 0)

    def test_directive_add_dry_run(self):
        self.run_state("init")
        result = self.run_state("directive-add", "--text", "dry", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[DRY-RUN]", result.stderr)
        data = json.loads(self.run_state("directive-list").stdout)
        self.assertEqual(data["directives"], [])


class FailurePathTests(RepoTest):
    def test_corrupt_lock_is_removed(self):
        self.run_state("init")
        lock_path = self.repo / ".autopilot" / "lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("not-json", encoding="utf-8")
        result = self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(lock_path.exists())

    def test_state_non_object_clean_error(self):
        self.run_state("init")
        (self.repo / ".autopilot" / "state.json").write_text("[]", encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("state.json", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_state_corrupt_field_type_clean_error(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["completed_rounds"] = "many"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        result = self.run_state("check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("completed_rounds", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_corrupt_analysis_reports_stale(self):
        self.run_state("init")
        self.run_state("analysis-save", "--content", "{}")
        (self.repo / ".autopilot" / "analysis.json").write_text("[]", encoding="utf-8")
        result = self.run_state("analysis-load")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], "stale")

    def test_diagnose_reports_non_git_directory(self):
        plain = Path(self.tmp) / "notgit"
        plain.mkdir()
        result = subprocess.run(
            [sys.executable, str(self.script), "diagnose", "--repo", str(plain)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertFalse(data["is_git_repo"])

    def test_check_warns_on_detached_head(self):
        self.run_state("init")
        self.git("checkout", "--detach", "-q")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("Detached HEAD" in w for w in data["warnings"]))

    def test_push_failure_reported(self):
        missing_remote = Path(self.tmp) / "missing-remote.git"
        self.git("remote", "add", "origin", str(missing_remote))
        self.run_state("init", "--push")
        result = self.run_state("push")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("push failed", result.stderr)

    def test_ensure_branch_refuses_tracked_changes(self):
        self.run_state("init", "--branch-mode", "feature")
        self.run_state("finish", "--force")
        (self.repo / "README.md").write_text("# changed by user\n", encoding="utf-8")
        result = self.run_state("ensure-branch")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tracked changes", result.stderr)


class ContractTests(RepoTest):
    """JSON output is the machine interface agents consume: assert exact key sets
    so accidental field removal fails loudly."""

    def test_check_brief_contract(self):
        self.run_state("init")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(
            set(data),
            {
                "continue", "stop_reason", "warnings", "goals_met", "goals_unverified",
                "phase", "next_verify_round", "next_commit_round", "next_checkpoint_round",
                "backlog", "type_stats_drift", "action_hint", "selected_count", "selected_empty_reason",
                "wave_no", "lenses_used", "lenses_unused", "leap", "analysis", "mining",
                "blocked_streak", "budget", "expansion_budget",
                "round_progress", "aborted_rounds",
            },
        )
        self.assertEqual(
            set(data["leap"]),
            {
                "profile", "generative_lenses_used", "generative_lenses_unused",
                "review_health", "ideas_due", "experiments",
            },
        )
        self.assertEqual(
            set(data["backlog"]),
            {"pending", "ready", "min_pending_candidates", "needs_expansion"},
        )
        self.assertEqual(
            set(data["expansion_budget"]),
            {"waves_used", "max_waves", "waves_left"},
        )
        self.assertIn(data["action_hint"], ("work", "expand", "mine", "stop"))

    def test_detect_agent_contract_with_autopilot_state(self):
        """Cross-contract (seed-001): detect-agent's key set must not drift when
        the repo already carries .autopilot state (the common mid-run case)."""
        self.run_state("init")
        self.run_state("goal-met", "--goal", "G", "--next-step", "N")
        env = dict(self.env)
        for var in ("OPENCODE", "CLAUDE_CODE", "CODEX", "AUTOPILOT_AGENT", "SKILL_DIR"):
            env.pop(var, None)
        result = subprocess.run(
            [sys.executable, str(self.script), "detect-agent", "--repo", str(self.repo), "--home", str(self.tmp)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(
            set(data),
            {"agent", "label", "detected_by", "shell", "python_cmd", "skill_dir",
             "project_marker", "agent_config", "adaptation"},
        )
        # Seed/expand context must not leak into the agent-detection payload.
        self.assertNotIn("expansion", data)
        self.assertNotIn("goal_seeds", data)

    def test_detect_agent_contract(self):
        env = dict(self.env)
        for var in ("OPENCODE", "CLAUDE_CODE", "CODEX", "AUTOPILOT_AGENT", "SKILL_DIR"):
            env.pop(var, None)
        result = subprocess.run(
            [sys.executable, str(self.script), "detect-agent", "--repo", str(self.repo), "--home", str(self.tmp)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(
            set(data),
            {"agent", "label", "detected_by", "shell", "python_cmd", "skill_dir",
             "project_marker", "agent_config", "adaptation"},
        )

    def test_detect_agent_reports_bash_in_git_bash_session(self):
        """MSYSTEM/SHELL are unambiguous Git Bash signals on Windows; the
        os.name guess alone misreports such sessions as powershell and the
        loop would then emit powershell syntax into a bash interpreter
        (1.11 实测：Git Bash 宿主被报 powershell）。"""
        env = dict(self.env)
        for var in ("OPENCODE", "CLAUDE_CODE", "CODEX", "AUTOPILOT_AGENT", "SKILL_DIR"):
            env.pop(var, None)
        env["MSYSTEM"] = "MINGW64"
        env["SHELL"] = "C:\\Program Files\\Git\\usr\\bin\\bash.exe"
        result = subprocess.run(
            [sys.executable, str(self.script), "detect-agent", "--repo", str(self.repo), "--home", str(self.tmp)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["shell"], "bash")
        self.assertEqual(data["adaptation"]["command_style"], "bash")

    def test_check_brief_analysis_shape_stable(self):
        """`analysis.cached` exists in BOTH round-prep and check --brief —
        same-named fields must not appear in one payload and vanish from the
        other (1.12 field-test friction)."""
        self.run_state("init")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertIn("cached", data["analysis"])
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertIn("cached", prep["analysis"])

    def test_backlog_rank_entry_contract(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "A", "--reason", "r", "--value", "4", "--effort", "2")
        ranked = json.loads(self.run_state("backlog-rank").stdout)
        self.assertEqual(
            set(ranked[0]),
            {
                "id", "title", "reason", "type", "risk", "depends_on", "impact",
                "value", "effort", "status", "round", "created_at", "updated_at",
                "origin", "score", "score_breakdown", "ready", "blocked_by",
                "unlocks", "below_floor", "selected",
            },
        )
        self.assertEqual(
            set(ranked[0]["score_breakdown"]),
            {
                "base_value", "origin", "confidence", "confidence_factor",
                "goal_chain_factor", "success_rate", "calibration", "expected_value",
                "unlocks", "unlock_bonus", "risk", "risk_weight", "risk_factor",
                "saturation_factor", "mix_penalty", "effort_cost",
            },
        )
        # Neutral prediction factors for a plain (observed) candidate — 刀 B
        # must not move legacy scores.
        self.assertEqual(ranked[0]["score_breakdown"]["origin"], "observed")
        self.assertEqual(ranked[0]["score_breakdown"]["confidence_factor"], 1.0)
        self.assertEqual(ranked[0]["score_breakdown"]["goal_chain_factor"], 1.0)

    def test_state_json_required_keys(self):
        self.run_state("init")
        state_data = self.read_json("state.json")
        for key in (
            "schema", "run_id", "repo", "branch", "origin_branch", "created_at",
            "started_at", "last_activity_at", "round", "completed_rounds",
            "blocked_rounds", "cancelled_rounds", "reverted_rounds",
            "estimated_tokens_used", "type_stats", "goals", "completed_goals",
            "goal_events", "goal_seeds", "expansion_waves",
            "current_round", "history", "stop_reason", "finished_at",
            "config_fingerprint",
        ):
            self.assertIn(key, state_data)

    def test_check_brief_expansion_contract(self):
        """Expand phase adds a stable-key `expansion` object; iterate phase must
        NOT carry it (exact-set contract above). `seeds` is [] rather than a
        missing key even when no goal has produced seeds yet."""
        self.run_state("init", "--goal", "G", "--expand-after-goals", "--max-rounds", "50")
        self.run_state("goal-met", "--goal", "G")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(data["phase"], "expand")
        self.assertEqual(
            set(data["expansion"]),
            {
                "seeds", "completed_goals", "recent_types",
                "saturated_types", "underused_types", "suggested_themes",
                "min_pending_candidates",
            },
        )
        self.assertEqual(data["expansion"]["seeds"], [])
        self.assertEqual(data["expansion"]["completed_goals"], ["G"])
        self.assertIn("bugfix", data["expansion"]["underused_types"])
        # With a seed present, the seed summary carries the stable field set.
        self.run_state("goal-met", "--goal", "G2", "--next-step", "next thing")
        data = json.loads(self.run_state("check", "--brief").stdout)
        seeds = data["expansion"]["seeds"]
        self.assertEqual(len(seeds), 1)
        self.assertEqual(
            set(seeds[0]),
            {"id", "title", "type", "from_capability", "source_goal", "status"},
        )


class MiningAndFinishGateTests(RepoTest):
    """Mine supply + early-stop finish gate (consolidated from 23 methods)."""

    def test_mine_writes_audit_event(self):
        """mine 运行本身必须落 log.jsonl（Batch 4 实测：只有逐候选的
        backlog-add 事件，回放看不到何时跑过 mine、产出了多少）。"""
        (self.repo / "a.py").write_text("# TODO: x\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "seed")
        self.run_state("init")
        self.run_state("mine", "--apply")
        events = [
            json.loads(line)
            for line in (self.repo / ".autopilot" / "log.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        mine_events = [e for e in events if e.get("event") == "mine"]
        self.assertTrue(mine_events)
        self.assertEqual(mine_events[-1].get("apply"), True)
        self.assertGreaterEqual(mine_events[-1].get("findings", 0), 1)

    def test_mining_exhausted_pure_contract(self):
        """轮 6 test-gap：never-mined 不算枯竭；连续两次零新增才算；
        只读探针（有 findings 未 apply）被排除在证据链外——不重置零新增链。"""
        from autopilot import commands as _commands
        exhausted = _commands.mining_exhausted
        self.assertFalse(exhausted({}))
        self.assertFalse(exhausted({"mining_runs": []}))
        self.assertFalse(exhausted({"mining_runs": [{"apply": True, "new": 0}]}))
        self.assertFalse(exhausted({"mining_runs": [
            {"apply": True, "new": 3}, {"apply": True, "new": 0}]}))
        self.assertTrue(exhausted({"mining_runs": [
            {"apply": True, "new": 0}, {"apply": True, "new": 0}]}))
        # 中间的只读探针被排除：首尾两次零新增依然构成连续证据链
        self.assertTrue(exhausted({"mining_runs": [
            {"apply": True, "new": 0},
            {"apply": False, "findings": 5, "new": 5},
            {"apply": True, "new": 0}]}))
        self.assertTrue(exhausted({"mining_runs": [
            {"apply": False, "findings": 0, "new": 0},
            {"apply": True, "new": 0}]}))

    def test_mine_hotspot_ignores_run_commits(self):
        """Pre-run churn is the hotspot signal; the run's own commits are work
        in progress, not pre-existing hotspots (1.12 field test: the scanner
        flagged files the run itself had just written)."""
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "initial")
        (self.repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "tune a")
        self.run_state("init", "--commit-every-rounds", "1")
        for i in range(2):
            self.run_state("begin-round", "--title", "r%d" % i, "--reason", "x")
            (self.repo / "b.py").write_text("b = %d\n" % i, encoding="utf-8")
            self.git("add", "b.py")
            self.run_state("commit", "--summary", "run work")
            self.run_state("complete-round", "--summary", "done")
        data = json.loads(
            self.run_state("mine", "--kind", "hotspot", "--dry-run", "--json").stdout
        )
        titles = " | ".join(f.get("title", "") for f in data.get("findings", []))
        self.assertIn("a.py", titles)
        self.assertNotIn("b.py", titles)

    def test_mine_finds_and_records(self):
        (self.repo / "a.py").write_text("# TODO: fix this\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "seed")
        self.run_state("init")
        result = self.run_state("mine", "--apply", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertTrue(data.get("ok", True))
        backlog = self.read_json("backlog.json")
        self.assertTrue(backlog["candidates"])
        st = self.read_json("state.json")
        self.assertTrue(st.get("mining_runs"))
        # second dry mine with zero new findings counts toward exhaustion
        self.assertEqual(self.run_state("mine", "--dry-run").returncode, 0)

    def test_finish_gate_blocks_on_work(self):
        self.run_state("init", "--max-rounds", "50")
        self.run_state("backlog-add", "--title", "ready work", "--value", "4", "--effort", "1")
        result = self.run_state("finish", "--force" if False else "--reason", "early")
        # without --force: refused (ready work remains)
        result = self.run_state("finish", "--reason", "early")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Refusing to finish", result.stdout + result.stderr)
        self.assertEqual(self.run_state("finish", "--force", "--reason", "forced").returncode, 0)

    def test_check_action_hint_mine_when_thin(self):
        self.run_state("init")
        brief = json.loads(self.run_state("check", "--brief").stdout)
        self.assertIn(brief.get("action_hint"), ("mine", "expand", None))
        self.assertEqual(self.run_state("mine", "--apply").returncode, 0)

    def test_mine_dedup_and_scanner_basics(self):
        (self.repo / "mod.py").write_text(
            "def foo():\n    pass\n\n# FIXME: later\n", encoding="utf-8")
        (self.repo / "test_mod.py").write_text("def test_foo():\n    assert True\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "seed")
        self.run_state("init")
        self.run_state("mine", "--apply")
        titles = [c["title"] for c in self.read_json("backlog.json")["candidates"]]
        self.assertTrue(titles)
        # limit zero yields nothing
        result = self.run_state("mine", "--limit", "0", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_diagnose_non_git(self):
        fresh = Path(self.tmp) / "plain"
        fresh.mkdir()
        result = self.run_state("diagnose", "--repo", str(fresh))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("git", result.stdout.lower())

class LifecycleStateFixTests(RepoTest):
    """Lifecycle and messaging contracts (consolidated from 25 methods)."""

    def test_init_side_effects_and_duplicate_refusal(self):
        result = self.run_state("init", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[DRY-RUN]", result.stderr)
        self.assertFalse((self.repo / ".autopilot").exists())
        self.assertEqual(self.run_state("init").returncode, 0)
        result = self.run_state("init")
        self.assertNotEqual(result.returncode, 0)
        result = self.run_state("init", "--json")
        self.assertFalse(json.loads(result.stdout)["ok"])
        fresh = Path(self.tmp) / "notgit"
        fresh.mkdir()
        result = self.run_state("init", "--repo", str(fresh))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((fresh / ".autopilot").exists())

    def test_begin_round_dirty_keeps_candidates_pending(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "t", "--value", "3", "--effort", "1")
        (self.repo / "dirty.txt").write_text("d\n", encoding="utf-8")
        result = self.run_state("begin-round", "--title", "t", "--reason", "r", "--candidate-id", "candidate-001")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_json("backlog.json")["candidates"][0]["status"], "pending")

    def test_corrupt_state_null_and_future_schema(self):
        self.run_state("init")
        (self.repo / ".autopilot" / "state.json").write_text("null", encoding="utf-8")
        result = self.run_state("read")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)
        self.run_state("init", "--force")
        path = self.repo / ".autopilot" / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["schema"] = 99
        path.write_text(json.dumps(state), encoding="utf-8")
        before = path.read_text(encoding="utf-8")
        result = self.run_state("read")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_finish_dirty_warning_and_unmerged_note(self):
        self.run_state("init", "--branch-mode", "feature", "--report-lang", "en",
                       "--commit-every-rounds", "1", "--allow-uncommitted-changes")
        (self.repo / "user.txt").write_text("u\n", encoding="utf-8")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.run_state("commit", "--summary", "add")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "done", "--commit-sha", sha)
        result = self.run_state("finish", "--force", "--reason", "done")
        combined = result.stdout + result.stderr
        self.assertIn("user.txt", combined)
        self.assertIn("Commits remain on branch", combined)
        self.assertIn("not merged into", combined)
        retrospective = (self.repo / ".autopilot" / "retrospective.md").read_text(encoding="utf-8")
        self.assertIn("Commits remain on branch", retrospective)

    def test_check_dirty_and_secret_scanning_warnings(self):
        self.run_state("init")
        (self.repo / "user.txt").write_text("u\n", encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("dirty" in w.lower() for w in data["warnings"]))
        self.run_state("init", "--no-scan-secrets", "--force")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("secret" in w.lower() for w in data["warnings"]))

    def test_goal_unverified_and_report_branch(self):
        self.run_state("init", "--goal", "G")
        result = self.run_state("goal-met", "--goal", "G")
        combined = result.stdout + result.stderr
        self.assertTrue("unverified" in combined.lower() or "not" in combined.lower())
        branch = self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        report = self.run_state("report").stdout + self.run_state("report", "--lang", "en").stdout
        self.assertIn(branch, report)

    def test_uninitialized_refusals(self):
        for command, args in (("read", ()), ("check", ()), ("begin-round", ("--title", "t", "--reason", "r"))):
            result = self.run_state(command, *args)
            self.assertNotEqual(result.returncode, 0, command)
            self.assertNotIn("Traceback", result.stderr, command)
        self.assertFalse((self.repo / ".autopilot" / "state.json").exists())

class SecurityFixRegressionTests(RepoTest):
    """Security-audit locks: secret prefix bypass, branch guard, scope guards."""

    def test_secret_scan_prefix_bypass_and_attribution(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        (self.repo / "leak.py").write_text("++ghp_" + "a" * 36 + "\n", encoding="utf-8")
        self.git("add", "leak.py")
        result = self.run_state("commit", "--summary", "oops")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr.lower())
        (self.repo / "leak.py").write_text("++ ghp_" + "b" * 36 + "\n", encoding="utf-8")
        self.git("add", "leak.py")
        result = self.run_state("commit", "--summary", "oops")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret", result.stderr.lower())
        (self.repo / "leak.py").unlink()
        self.git("reset", "-q")
        self.add_file("creds.py", 'KEY = "ghp_' + "c" * 36 + '"\n')
        result = self.run_state("secret-scan", "--json")
        self.assertNotEqual(result.returncode, 0)
        data = json.loads(result.stdout)
        self.assertFalse(data["clean"])
        self.assertEqual(data["findings"][0]["file"], "creds.py")
        self.assertTrue(all("+++ b/" not in f["text"] for f in data["findings"]))

    def test_commit_refusal_names_pattern(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("creds.py", 'KEY = "AKIAIOSFODNN7EXAMPLE"\n')
        result = self.run_state("commit", "--summary", "oops")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("(matched AKIA", result.stderr)

    def test_branch_guard_blocks_drift_on_round_commands(self):
        self.run_state("init", "--branch-mode", "feature")
        expected = self.read_json("state.json")["branch"]
        self.git("checkout", "-q", self.initial_branch)
        self.add_file()
        result = self.run_state("commit", "--summary", "wrong branch")
        self.assertNotEqual(result.returncode, 0)
        for needle in ("Branch drift", self.initial_branch, expected, "ensure-branch"):
            self.assertIn(needle, result.stderr)
        self.assertEqual(self.git("log", "-1", "--pretty=%s").stdout.strip(), "initial")
        self.assertNotEqual(self.run_state("begin-round", "--title", "r", "--reason", "x").returncode, 0)
        self.assertIsNone(self.read_json("state.json")["current_round"])
        self.git("reset", "-q")
        self.git("stash", "-q", "-u")
        self.run_state("ensure-branch")
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), expected)

    def test_branch_guard_complete_and_detached(self):
        self.run_state("init", "--branch-mode", "feature")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.git("checkout", "-q", self.initial_branch)
        result = self.run_state("complete-round", "--summary", "done")
        self.assertIn("Branch drift", result.stderr)
        self.assertIsNotNone(self.read_json("state.json")["current_round"])
        self.run_state("ensure-branch")
        self.git("checkout", "--detach", "-q")
        self.add_file()
        result = self.run_state("commit", "--summary", "dangling")
        self.assertIn("Detached HEAD", result.stderr)

    def test_current_mode_has_no_branch_guard(self):
        self.run_state("init")
        self.git("checkout", "-q", "-b", "side-branch")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file()
        self.assertEqual(self.run_state("commit", "--summary", "current mode is free").returncode, 0)

    def test_check_warns_branch_drift(self):
        self.run_state("init", "--branch-mode", "feature", "--report-lang", "zh")
        self.git("checkout", "-q", self.initial_branch)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("分支漂移" in w and "ensure-branch" in w for w in data["warnings"]))
        self.run_state("init", "--branch-mode", "feature", "--report-lang", "en", "--force")
        self.git("checkout", "-q", self.initial_branch)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(any("Branch drift" in w for w in data["warnings"]))

    def test_commit_intercepts_user_and_autopilot_paths(self):
        self.run_state("init", "--commit-every-rounds", "1")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file("a.py")
        self.assertEqual(self.run_state("commit", "--summary", "work").returncode, 0)
        self.run_state("complete-round", "--summary", "a")
        (self.repo / "user.txt").write_text("user work\n", encoding="utf-8")
        self.git("add", "user.txt")
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        self.add_file("b.py")
        result = self.run_state("commit", "--summary", "own work")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("user.txt", result.stderr)
        self.git("reset", "-q", "user.txt")
        self.assertEqual(self.run_state("commit", "--summary", "own work").returncode, 0)
        self.run_state("begin-round", "--title", "r3", "--reason", "x")
        self.git("add", "-f", ".autopilot/state.json")
        result = self.run_state("commit", "--summary", "s")
        self.assertIn(".autopilot/state.json", result.stderr)
        self.git("reset", "-q", "HEAD", "--", ".autopilot/state.json")

    def test_secret_scan_fails_closed_on_unreadable_diff(self):
        self.run_state("init", "--commit-every-rounds", "1")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("b.py", "x = 1\n")
        self.git("add", "b.py")
        real_run = ap_io.run_git

        def fake_run(repo, *args, **kw):
            if args and args[0] == "-c":
                return type("R", (), {"returncode": 1, "stdout": "", "stderr": "diff fail"})()
            return real_run(repo, *args, **kw)

        with mock.patch("autopilot.secrets.io.run_git", side_effect=fake_run):
            result = self.run_state("commit", "--summary", "s")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Refusing", result.stdout + result.stderr)

class DashboardContractTests(RepoTest):
    """观察台契约（2026-09-27 审查修复）：只读保证、HTTP 面、锚点对称、
    快照 shape、预算/决策可见性。此前 Dashboard* 细碎用例被精简误删，
    这里按安全边界重锁。"""

    def _seed_run(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.add_file("work.py", "x = 1\n")
        self.run_state("complete-round", "--summary", "did work")

    def _autopilot_listing(self):
        ap = self.repo / ".autopilot"
        return sorted(p.name for p in ap.iterdir())

    def test_dashboard_html_directions_sink_escaped(self):
        """wave12 candidate-412：fmt() 是 String() 非转义——value/effort 曾是
        页面仅剩的原始 innerHTML 汇点。钉死修复形态（宽泛的 fmt 静态守卫会
        误伤 textContent 安全流，故只锁此汇点的转义包裹）。"""
        html = (Path(autopilot.__file__).parent / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("escapeHtml(fmt(c.value))", html)
        self.assertIn("escapeHtml(fmt(c.effort))", html)

    def test_dashboard_html_server_death_banner_contract(self):
        """遗留项（1.14 尾组 v1）：轮询失败曾全静默——server 死后画面冻结
        而观者以为实时。横幅契约：元素默认 hidden、连续失败达阈值才亮、
        成功一拍立即复位、亮着时写明停留的快照时点。"""
        html = (Path(autopilot.__file__).parent / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('id="conn-banner" hidden', html)
        self.assertIn("failStreak = 0", html)              # 成功拍复位
        self.assertRegex(html, r"failStreak >= CONN_FAILS")  # 阈值才亮
        self.assertRegex(html, r"CONN_FAILS = 2")           # 阈值=2（单拍抖动不吓人）
        self.assertIn("showConn(true)", html)               # 恢复即隐
        show_conn = html.split("function showConn")[1].split("async function poll")[0]
        self.assertIn("generated_at", show_conn)            # 横幅写明停留时点

    def test_unlink_info_tolerates_locked_file(self):
        """candidate-397：Windows 句柄释放竞态——刚被杀掉的 server 留下的
        打开句柄会让 unlink 抛 PermissionError；_unlink_info 必须容忍而不是
        炸掉 stop_server/init 剪枝路径。"""
        if sys.platform != "win32":
            self.skipTest("Windows handle-lock semantics")
        from autopilot import dashboard as ap_dashboard
        info = ap_dashboard._info_path(self.repo)
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_text("{}", encoding="utf-8")
        with open(info, "r"):
            ap_dashboard._unlink_info(self.repo)  # 持句柄时删除：容忍失败不抛
        info.exists()  # 可能仍在（句柄未放）；本断言只关心不抛

    def test_read_info_degrades_to_none(self):
        """轮 6 test-gap：read_info 的退化路径（缺失/正常/非 dict/损坏），
        任何一种都不得 raise——info_alive/stop_server 依赖这个契约。"""
        from autopilot import dashboard
        self.assertIsNone(dashboard.read_info(self.repo))
        info_path = self.repo / ".autopilot" / "dashboard.json"
        info_path.parent.mkdir(parents=True, exist_ok=True)
        info_path.write_text('{"pid": 123, "port": 8123}', encoding="utf-8")
        self.assertEqual(dashboard.read_info(self.repo), {"pid": 123, "port": 8123})
        info_path.write_text("[]", encoding="utf-8")
        self.assertIsNone(dashboard.read_info(self.repo))
        info_path.write_text("{corrupt", encoding="utf-8")
        self.assertIsNone(dashboard.read_info(self.repo))

    def test_clear_stale_info_and_stop_server(self):
        """轮 7 test-gap：clear_stale_info 只删死记录；stop_server 杀进程
        且总是删 info 文件，无记录时返回 False。"""
        from autopilot import dashboard
        info_path = self.repo / ".autopilot" / "dashboard.json"
        info_path.parent.mkdir(parents=True, exist_ok=True)
        # 无记录：stop_server 返回 False
        self.assertFalse(dashboard.stop_server(self.repo))
        # 死服务记录：pid 大到不可活、port 1 必拒绝 → clear 删除文件
        info_path.write_text('{"pid": 4000000000, "port": 1}', encoding="utf-8")
        dashboard.clear_stale_info(self.repo)
        self.assertFalse(info_path.exists())
        # 活记录（本进程 + port 0 非法走 pid 兜底）：clear 保留
        info_path.write_text('{"pid": %d, "port": 0}' % os.getpid(), encoding="utf-8")
        dashboard.clear_stale_info(self.repo)
        self.assertTrue(info_path.exists())
        # stop_server：真实子进程被杀、info 总被删除
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            info_path.write_text('{"pid": %d, "port": 0}' % sleeper.pid, encoding="utf-8")
            self.assertTrue(dashboard.stop_server(self.repo))
            self.assertFalse(info_path.exists())
            sleeper.wait(timeout=10)
            self.assertIsNotNone(sleeper.returncode)
        finally:
            if sleeper.poll() is None:
                sleeper.kill()
                sleeper.wait(timeout=5)

    def test_invalidate_snapshot_cache_contract(self):
        """轮 8 test-gap：显式失效接缝必须把缓存键打回 None。"""
        from autopilot import dashboard
        dashboard._snapshot_cache["key"] = "stale-key"
        dashboard.invalidate_snapshot_cache()
        self.assertIsNone(dashboard._snapshot_cache["key"])

    def test_compute_round_file_changes_attributes_rounds(self):
        """轮 8 test-gap：anchor walk 的文件归因——first_round 取最小、
        touches 计出现、rounds 去重。"""
        from autopilot import dashboard_data
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.run_state("commit", "--summary", "add a")
        sha1 = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "r1", "--commit-sha", sha1)
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        (self.repo / "a.py").write_text("x = 2\n", encoding="utf-8")
        (self.repo / "b.py").write_text("y = 1\n", encoding="utf-8")
        self.git("add", "a.py", "b.py")
        self.run_state("commit", "--summary", "touch a, add b")
        sha2 = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "r2", "--commit-sha", sha2)
        state = self.read_json("state.json")
        history = state["history"]
        run_start_sha = state["run_start_sha"]
        changes = dashboard_data.compute_round_file_changes(self.repo, history, run_start_sha)
        self.assertIsNotNone(changes)
        self.assertEqual(changes["a.py"]["first_round"], 1)
        self.assertEqual(changes["a.py"]["touches"], 2)
        self.assertEqual(len(changes["a.py"]["rounds"]), 2)
        self.assertEqual(changes["b.py"]["first_round"], 2)
        self.assertEqual(changes["b.py"]["touches"], 1)
        self.assertGreaterEqual(changes["a.py"]["insertions"], 2)

    def test_compute_round_stats_rows(self):
        """轮 10 test-gap（candidate-289）：与 file changes 同一 anchor walk
        的逐轮 churn 行——轮 1/2 各一行，insertions/files_changed 下界。"""
        from autopilot import dashboard_data
        self.run_state("init")
        self.run_state("begin-round", "--title", "r1", "--reason", "x")
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.run_state("commit", "--summary", "add a")
        sha1 = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "r1", "--commit-sha", sha1)
        self.run_state("begin-round", "--title", "r2", "--reason", "x")
        (self.repo / "a.py").write_text("x = 2\n", encoding="utf-8")
        (self.repo / "b.py").write_text("y = 1\n", encoding="utf-8")
        self.git("add", "a.py", "b.py")
        self.run_state("commit", "--summary", "touch a, add b")
        sha2 = self.git("rev-parse", "HEAD").stdout.strip()
        self.run_state("complete-round", "--summary", "r2", "--commit-sha", sha2)
        state = self.read_json("state.json")
        stats = dashboard_data.compute_round_stats(self.repo, state["history"], state["run_start_sha"])
        by_round = {row["round"]: row for row in stats}
        self.assertEqual(sorted(by_round), [1, 2])
        self.assertGreaterEqual(by_round[1]["insertions"], 1)
        self.assertEqual(by_round[1]["files_changed"], 1)
        self.assertGreaterEqual(by_round[2]["insertions"], 2)
        self.assertEqual(by_round[2]["files_changed"], 2)

    def test_aggregate_modules_domains(self):
        """轮 10 test-gap（candidate-290）：domain 聚合——内置启发式命中、
        touches 降序与 weight 归一、domain_map 优先、空输入返回 []。"""
        from autopilot import dashboard_data as dd
        self.assertEqual(dd.aggregate_modules({}, None), [])
        changes = {
            "scripts/tool.py": {"first_round": 1, "touches": 4, "insertions": 10, "deletions": 2, "rounds": [1, 2, 3, 4]},
            "tests/test_tool.py": {"first_round": 2, "touches": 2, "insertions": 6, "deletions": 0, "rounds": [2, 3]},
            "README.md": {"first_round": 1, "touches": 1, "insertions": 5, "deletions": 1, "rounds": [1]},
        }
        domains = dd.aggregate_modules(changes, None)
        self.assertEqual([d["name"] for d in domains], ["工具与脚本", "测试", "文档与知识"])
        self.assertEqual(domains[0]["weight"], 1.0)
        self.assertEqual(domains[0]["modules"][0]["path"], "scripts/tool.py")
        mapped = dd.aggregate_modules(changes, {"scripts/": {"name": "引擎"}})
        self.assertEqual([d["name"] for d in mapped][0], "引擎")

    def test_correlate_events_cards(self):
        """轮 10 test-gap（candidate-291）：history → 演化卡——输入序保留、
        domains 排序、缺 review_score 记 None、commit_sha 透传。"""
        from autopilot import dashboard_data as dd
        history = [
            {"round": 2, "status": "completed", "title": "b", "summary": "s2",
             "review_score": 4, "commit_sha": "sha2"},
            {"round": 1, "status": "completed", "title": "a", "summary": "s1",
             "review_score": None, "commit_sha": "sha1"},
        ]
        events = dd.correlate_events(history, {1: ["测试", "工具与脚本"]})
        self.assertEqual([e["round"] for e in events], [2, 1])
        self.assertEqual(events[1]["domains"], ["工具与脚本", "测试"])
        self.assertIsNone(events[1]["score"])
        self.assertEqual(events[0]["commit_sha"], "sha2")

    def test_build_snapshot_is_read_only(self):
        self._seed_run()
        before = self._autopilot_listing()
        from autopilot import dashboard_data as dd
        snap = dd.build_snapshot(self.repo)
        self.assertIn("meta", snap)
        self.assertEqual(self._autopilot_listing(), before)

    def test_http_endpoints_and_404(self):
        self._seed_run()
        from autopilot import dashboard as ap_dash
        import urllib.error
        import urllib.request
        server, port = ap_dash.start_in_thread(self.repo)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = "http://127.0.0.1:{}/".format(port)
        page = urllib.request.urlopen(base, timeout=5)
        self.assertEqual(page.status, 200)
        self.assertIn("text/html", page.headers.get("Content-Type", ""))
        body = urllib.request.urlopen(base + "api/snapshot", timeout=5)
        self.assertEqual(body.status, 200)
        payload = json.loads(body.read().decode("utf-8"))
        self.assertIn("meta", payload)
        try:
            urllib.request.urlopen(base + "etc/passwd", timeout=5)
            self.fail("unknown path must 404")
        except urllib.error.HTTPError as err:
            self.assertEqual(err.code, 404)

    def test_ensure_dashboard_failure_never_raises(self):
        self._seed_run()
        from autopilot import dashboard as ap_dash
        cfg = {"dashboard": {"enabled": True, "port": 0, "auto_open": False}}
        with mock.patch.object(ap_dash, "spawn_server", side_effect=RuntimeError("boom")):
            self.assertIsNone(ap_dash.ensure_dashboard(self.repo, cfg))  # 不抛

    def test_page_snapshot_refs_subset_of_snapshot_keys(self):
        import re
        from autopilot import dashboard_data as dd
        self._seed_run()
        snap = dd.build_snapshot(self.repo)
        page = (Path(autopilot.__file__).resolve().parent / "dashboard.html")
        refs = {m.group(1).split(".")[0]
                for m in re.finditer(r"\bsnapshot\.([A-Za-z_][A-Za-z0-9_]*)",
                                     page.read_text(encoding="utf-8"))}
        self.assertTrue(refs)
        self.assertLessEqual(refs, set(snap) | {"error"})

    def test_batch_commit_sha_is_a_first_class_anchor(self):
        """flush --round 只写 batch_commit_sha 时，文件改动与逐轮 stats 必须
        同时锚定成功——不得因 stats 缺锚而丢掉整棵生长树。"""
        from autopilot import dashboard_data as dd
        base = self.git("rev-parse", "HEAD").stdout.strip()
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "anchor")
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        history = [{"round": 1, "status": "completed", "title": "t",
                    "summary": "s", "review_score": 4,
                    "commit_sha": None, "batch_commit_sha": sha,
                    "estimated_tokens": 0}]
        changes, stats = dd.walk_round_anchors(self.repo, history, base)
        self.assertIsNotNone(changes)
        self.assertIn("a.py", changes)
        self.assertEqual(stats[0]["files_changed"], 1)
        # build_snapshot 不得因 batch 锚点走降级
        st = {
            "run_id": "run-test", "history": history, "run_start_sha": base,
            "project_map": None, "estimated_tokens_used": 0,
            "goals": [], "completed_goals": [], "expansion_waves": [],
            "round": 1, "round_seq": 1,
        }
        ap = self.repo / ".autopilot"
        ap.mkdir(exist_ok=True)
        ap_io.save_json(ap / "state.json", st)
        snap = dd.build_snapshot(self.repo)
        self.assertNotIn("growth", snap["meta"]["degraded"])
        self.assertEqual(snap["growth"]["granularity"], "per-round")

    def test_snapshot_shape_budget_and_outlook(self):
        self._seed_run()
        from autopilot import dashboard_data as dd
        snap = dd.build_snapshot(self.repo)
        self.assertIn("degraded", snap["meta"])
        self.assertIn("granularity", snap["growth"])
        self.assertIn("totals", snap["growth"])
        self.assertGreaterEqual(snap["growth"]["totals"]["files"], 1)
        budget = snap["status"]["budget"]
        for key in ("max_minutes", "remaining_minutes",
                    "deadline_remaining_minutes", "estimated_tokens_used",
                    "max_rounds", "round_progress"):
            self.assertIn(key, budget)
        self.assertIn("stop_reason", snap["status"])
        self.assertIn("action_hint", snap["status"])
        self.assertIn(snap["status"]["action_hint"],
                      ("stop", "work", "expand", "mine"))

    def test_degraded_growth_ships_static_totals(self):
        """无锚点且 run 级 diff 失败时 growth 如实降级，仍给静态汇总。"""
        from autopilot import dashboard_data as dd
        ap = self.repo / ".autopilot"
        ap.mkdir(exist_ok=True)
        ap_io.save_json(ap / "state.json", {
            "run_id": "run-test",
            "history": [{"round": 1, "status": "completed", "title": "t",
                         "summary": "s", "review_score": 3,
                         "commit_sha": None, "estimated_tokens": 0}],
            "run_start_sha": "missing", "project_map": None,
            "estimated_tokens_used": 0, "goals": [], "completed_goals": [],
            "expansion_waves": [], "round": 1, "round_seq": 1,
        })

        class _FailGit(object):
            @staticmethod
            def run_git(repo, *args):
                return None

        snap = dd.build_snapshot(self.repo, gitio=_FailGit)
        self.assertIn("growth", snap["meta"]["degraded"])
        self.assertEqual(snap["growth"]["totals"]["files"], 0)

    def test_project_map_stale_detects_drift_and_ignores_small_churn(self):
        from autopilot import dashboard_data as dd

        def add(name):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            self.add_file(name, "x = 1\n")

        for i in range(5):
            add("pkg{}/m.py".format(i))
        self.git("commit", "-q", "-m", "seed")
        fm = dd.scan_project_framework(self.repo)
        self.assertIsNotNone(fm)
        self.assertTrue(dd.project_map_stale(None, self.repo))
        self.assertFalse(dd.project_map_stale(fm, self.repo))
        add("pkg99/m.py")  # 单文件：未到阈值
        self.assertFalse(dd.project_map_stale(fm, self.repo))
        for i in range(30):
            add("extra{}/m.py".format(i))
        self.assertTrue(dd.project_map_stale(fm, self.repo))

    def test_log_tail_read_only_returns_recent(self):
        from autopilot import dashboard_data as dd
        self._seed_run()
        events = dd._recent_log_events(self.repo, limit=10)
        self.assertTrue(events)
        self.assertTrue(all("event" in e for e in events))

    def test_info_alive_requires_listening_port(self):
        from autopilot import dashboard as ap_dash
        # 有 pid 无监听端口 → 不算活（防 pid 复用假活）
        ap_dash.write_info(self.repo, {
            "pid": os.getpid(), "port": 1,  # port 1 通常无人监听
            "started_at": "t", "opened": False,
        })
        self.assertFalse(ap_dash.info_alive(self.repo))
        server, port = ap_dash.start_in_thread(self.repo)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertTrue(ap_dash.info_alive(self.repo))


class ProjectFrameworkTests(RepoTest):
    """项目总框架（1.9.1）：init 扫描仓库产出 state.project_map（域→模块→
    文件数），生长树据此绘制完整骨架；轮次活动按同名域 + 模块路径前缀叠加
    其上。旧 run 无存档时 begin-round 自愈补扫。"""

    def _scan(self, domain_map=None):
        from autopilot import dashboard_data as dd
        return dd.scan_project_framework(self.repo, domain_map)

    def _add(self, name, content="x = 1\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.add_file(name, content)

    def test_scan_groups_domains_counts_files_and_excludes_noise(self):
        self._add("scripts/autopilot/a.py")
        self._add("scripts/autopilot/b.py")
        self._add("scripts/test_a.py", "z = 3\n")
        self._add("docs/guide.md", "guide\n")
        self._add("node_modules/pkg/index.js", "m\n")   # 噪声目录不进骨架
        fm = self._scan()
        self.assertIsNotNone(fm)
        self.assertTrue(fm["scanned_at"])
        by = {d["name"]: d for d in fm["domains"]}
        tools = by["工具与脚本"]
        mods = {m["name"]: m for m in tools["modules"]}
        self.assertEqual(mods["autopilot"]["files"], 2)     # 二级目录聚合
        self.assertEqual(mods["autopilot"]["path"], "scripts/autopilot")
        self.assertEqual(set(mods), {"autopilot"})          # test_* 不在工具域
        # 深度不足的文件取文件名为模块（test_* 同时命中「测试」域）
        self.assertEqual({m["name"] for m in by["测试"]["modules"]}, {"test_a.py"})
        self.assertEqual({m["name"] for m in by["文档与知识"]["modules"]}, {"README.md", "guide.md"})
        self.assertNotIn(".autopilot", by)                  # 运行目录永不入骨架
        self.assertNotIn("node_modules", {d["name"] for d in fm["domains"]})

    def test_scan_caps_modules_and_folds_overflow_into_other(self):
        from autopilot import dashboard_data as dd
        for i in range(12):
            self._add("pkg{}/mod.py".format(i), "x = {}\n".format(i))
        fm = self._scan()
        by = {d["name"]: d for d in fm["domains"]}
        core = by["核心实现"]                               # setUp 的 README 另属文档域
        self.assertEqual(len(core["modules"]), dd.FRAMEWORK_MAX_MODULES + 1)
        self.assertEqual(core["modules"][-1]["name"], "其他")
        self.assertEqual(core["modules"][-1]["files"], 12 - dd.FRAMEWORK_MAX_MODULES)

    def test_scan_caps_domains_via_domain_map(self):
        from autopilot import dashboard_data as dd
        for i in range(12):
            self._add("pkg{}/mod.py".format(i), "x = {}\n".format(i))
        dmap = {"pkg{}/".format(i): {"name": "域{}".format(i)} for i in range(12)}
        fm = self._scan(dmap)
        names = [d["name"] for d in fm["domains"]]
        self.assertEqual(len(names), dd.FRAMEWORK_MAX_DOMAINS + 1)  # 10 + 「其他」
        self.assertEqual(names[-1], "其他")

    def test_init_stores_project_map(self):
        self._add("scripts/autopilot/a.py")
        self.git("commit", "-q", "-m", "seed")   # init 拒绝脏树，先落锚
        result = self.run_state("init")
        self.assertEqual(result.returncode, 0, result.stderr)
        st = self.read_json("state.json")
        fm = st["project_map"]
        self.assertTrue(fm and fm["domains"])
        self.assertIn("工具与脚本", [d["name"] for d in fm["domains"]])

    def test_begin_round_backfills_missing_project_map(self):
        """早于框架特性的旧 run：开轮时补扫一次，观察台也能画完整骨架。"""
        self.run_state("init")
        st = self.read_json("state.json")
        st["project_map"] = None
        (self.repo / ".autopilot" / "state.json").write_text(
            json.dumps(st, ensure_ascii=False), encoding="utf-8")
        result = self.run_state("begin-round", "--title", "r1", "--reason", "x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.read_json("state.json")["project_map"])

    def test_merge_overlays_activity_on_framework(self):
        from autopilot import dashboard_data as dd
        fm = {"scanned_at": "t", "domains": [
            {"name": "工具与脚本", "meaning": "", "modules": [
                {"name": "autopilot", "path": "scripts/autopilot", "files": 13},
                {"name": "cli.py", "path": "scripts/cli.py", "files": 1}]}]}
        growth = [{"id": "工具与脚本", "name": "工具与脚本", "meaning": "构建与辅助工具链",
                   "first_round": 2, "active_rounds": [2, 5], "weight": 1.0, "modules": [
                       {"name": "a.py", "path": "scripts/autopilot/a.py", "first_round": 2,
                        "churn": {"touches": 3, "insertions": 10, "deletions": 1},
                        "files": ["scripts/autopilot/a.py"]},
                       {"name": "new.py", "path": "scripts/new.py", "first_round": 5,
                        "churn": {"touches": 1, "insertions": 2, "deletions": 0},
                        "files": ["scripts/new.py"]}]}]
        merged = dd.merge_project_framework(fm, growth)
        self.assertEqual(len(merged), 1)
        d = merged[0]
        self.assertEqual(d["first_round"], 2)
        self.assertEqual(d["weight"], 1.0)
        self.assertEqual(d["framework_files"], 14)          # 框架文件数如实带出
        mods = {m["path"]: m for m in d["modules"]}
        auto = mods["scripts/autopilot"]
        self.assertEqual(auto["first_round"], 2)            # 活动叠加到骨架
        self.assertEqual(auto["churn"]["touches"], 3)
        self.assertEqual(auto["total_files"], 13)
        self.assertEqual(auto["files"], ["scripts/autopilot/a.py"])
        newm = mods["scripts/new.py"]                       # run 新建文件：growth-only 追加
        self.assertEqual(newm["total_files"], 1)
        self.assertEqual(newm["first_round"], 5)
        cli = mods["scripts/cli.py"]                        # 未触达骨架：仍在树上
        self.assertIsNone(cli["first_round"])
        self.assertEqual(cli["churn"]["touches"], 0)
        paths = [m["path"] for m in d["modules"]]           # 触达排前、骨架压后
        self.assertLess(paths.index("scripts/autopilot"), paths.index("scripts/cli.py"))

    def test_merge_appends_run_created_domain_and_passthrough_without_map(self):
        from autopilot import dashboard_data as dd
        fm = {"domains": [{"name": "工具与脚本", "meaning": "", "modules": [
            {"name": "cli.py", "path": "scripts/cli.py", "files": 1}]}]}
        growth = [{"id": "测试", "name": "测试", "meaning": "回归防护网",
                   "first_round": 1, "active_rounds": [1], "weight": 1.0, "modules": []}]
        merged = dd.merge_project_framework(fm, growth)
        by = {d["name"]: d for d in merged}
        self.assertEqual(by["测试"]["framework_files"], 0)  # run 中长出来的域
        self.assertEqual(by["工具与脚本"]["framework_files"], 1)
        self.assertIs(dd.merge_project_framework(None, growth), growth)  # 无存档原样


class ProjectFrameworkSnapshotTests(AutopilotTestBase):
    """快照层契约：项目框架让完全降级的生长树保持可用。基类不落提交锚点
    （HEAD 不存在），叠加重放的 shaless 完成轮——正是 batch 模式的降级路径。"""

    def _seed_state(self, **overrides):
        st = {
            "schema": "auto-iterate-state/1", "run_id": "run-test",
            "repo": str(self.repo), "branch": "main",
            "created_at": "2026-09-26T00:00:00+00:00",
            "started_at": "2026-09-26T00:00:00+00:00",
            "round": 1, "round_seq": 1,
            "blocked_rounds": 0, "cancelled_rounds": 0,
            "completed_rounds": 99,
            "estimated_tokens_used": 4200,
            "goals": ["g1", "g2"], "completed_goals": ["g1"],
            "expansion_waves": [{"id": 1}],
            "history": [], "finished_at": None, "run_start_sha": None,
        }
        st.update(overrides)
        ap = self.repo / ".autopilot"
        ap.mkdir(parents=True, exist_ok=True)
        ap_io.save_json(ap / "state.json", st)
        return st

    def test_snapshot_framework_keeps_tree_alive_when_growth_degraded(self):
        """轮次叠加层完全降级（完成轮无锚点且无 touched_files）时，init 扫描
        的项目框架仍让 growth.domains 非空——树活着，降级标记如实保留。"""
        from autopilot import dashboard_data as dd
        self._seed_state(
            project_map={"scanned_at": "t", "domains": [
                {"name": "工具与脚本", "meaning": "构建与辅助工具链", "modules": [
                    {"name": "autopilot", "path": "scripts/autopilot", "files": 13}]}]},
            history=[
                {"round": 1, "status": "completed", "title": "t1", "summary": "s1",
                 "review_score": 4, "commit_sha": None, "estimated_tokens": 0},
            ])
        snap = dd.build_snapshot(self.repo)
        self.assertIn("growth", snap["meta"]["degraded"])       # 降级如实标注
        names = [d["name"] for d in snap["growth"]["domains"]]
        self.assertEqual(names, ["工具与脚本"])                  # 框架让树活着
        self.assertEqual(snap["growth"]["domains"][0]["modules"][0]["total_files"], 13)


class SaveJsonAtomicTests(unittest.TestCase):
    """1.16.1 六维扫描 P0：io.save_json 是 state/backlog/config 的唯一落盘
    原语，此前零故障注入——rename 失败时 tmp 是否清理、原文件是否完好、
    NaN 是否 fail-closed，全部无守卫。写坏即全停，这是唯一真源。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="autopilot-savejson-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = self.tmp / "state.json"

    def test_replace_failure_keeps_original_and_cleans_tmp(self):
        ap_io.save_json(self.path, {"round": 1})
        before = self.path.read_text(encoding="utf-8")
        with mock.patch.object(ap_io.os, "replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                ap_io.save_json(self.path, {"round": 2})
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        leftovers = [p.name for p in self.tmp.iterdir() if p.name.startswith(".tmp-")]
        self.assertEqual(leftovers, [], "failed atomic write left a temp file behind")

    def test_nan_payload_fails_closed_without_writing(self):
        with self.assertRaises(ValueError):
            ap_io.save_json(self.path, {"confidence": float("nan")})
        self.assertFalse(self.path.exists(), "fail-closed must not publish a partial file")

    def test_success_round_trips_unicode_payload(self):
        ap_io.save_json(self.path, {"title": "轮次", "n": 2})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"title": "轮次", "n": 2})


class SchemaBackfillTests(RepoTest):
    """migrate_state 每次版本升级都走，但此前只有 null/未来 schema 的拒绝
    测试，缺「删字段→load→回填→持久化、用户数据不丢」的金样。"""

    _BACKFILLED = ("billed_text", "billed_binary", "field_test_runs",
                   "goal_seeds", "expansion_waves", "round_seq", "run_id")

    def test_missing_fields_are_backfilled_persisted_and_user_data_kept(self):
        self.run_state("init")
        path = self.repo / ".autopilot" / "state.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        for key in self._BACKFILLED:
            data.pop(key, None)
        data["operator_note"] = "keep me"
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        result = self.run_state("read")
        self.assertEqual(result.returncode, 0, result.stderr)
        reloaded = json.loads(path.read_text(encoding="utf-8"))
        for key in self._BACKFILLED:
            self.assertIn(key, reloaded, "migrate_state did not persist {!r}".format(key))
        self.assertEqual(reloaded["operator_note"], "keep me")
        self.assertEqual(reloaded["billed_text"], 0)
        self.assertEqual(reloaded["field_test_runs"], [])


class CliEntryPointTests(RepoTest):
    """六维扫描 P1：38 个子命令中 dashboard 与 detect-agent 两个入口零派发
    ——参数解析与退出码从未经 build_parser 触达（函数体测试算不上入口）。"""

    def test_dashboard_stop_without_record_exits_nonzero(self):
        self.run_state("init")
        result = self.run_state("dashboard", "--stop")
        # stop_server: 无记录→False→cmd 以 2 退出（既有契约）。
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_detect_agent_entry_emits_json_payload(self):
        result = self.run_state("detect-agent")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn(payload["agent"],
                      ("antigravity", "opencode", "claude-code", "codex", "generic"))
        self.assertIn("adaptation", payload)


class MinerScannerTests(unittest.TestCase):
    """六维扫描 P1：单扫描器只有一条 scanner_basics 兜底。四条边界契约：
    markers 的 limit 截断与不可读文件容错、syntax 的语法错误定位、
    test-gap 的「无测试」单条高价值、dead-export 的未引用符号。"""

    def setUp(self):
        from autopilot import miner as _miner
        self.miner = _miner
        self.tmp = Path(tempfile.mkdtemp(prefix="autopilot-miner-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pkg = self.tmp / "pkg"
        self.pkg.mkdir()

    def test_scan_markers_respects_limit_and_skips_test_paths(self):
        for name in ("a.py", "b.py", "c.py"):
            (self.pkg / name).write_text("# TODO: fix {}\nx = 1\n".format(name), encoding="utf-8")
        (self.pkg / "test_ignored.py").write_text("# TODO: fixture only\n", encoding="utf-8")
        findings = self.miner.scan_markers(self.tmp, limit=2)
        self.assertEqual(len(findings), 2)
        for finding in findings:
            self.assertEqual(finding["kind"], "markers")
            self.assertNotIn("test_ignored", finding["file"] or "")

    def test_scan_markers_survives_undecodable_file(self):
        (self.pkg / "bad.py").write_bytes(b"\xff\xfe# TODO: crushed bytes\n")
        (self.pkg / "ok.py").write_text("# TODO: real\n", encoding="utf-8")
        findings = self.miner.scan_markers(self.tmp, limit=10)
        # 坏编码文件被 errors="replace" 容忍，真实 marker 仍在
        self.assertTrue(any("ok.py" in (f["file"] or "") for f in findings))

    def test_scan_syntax_flags_broken_python_with_line(self):
        (self.pkg / "broken.py").write_text("def f(:\n    pass\n", encoding="utf-8")
        findings = self.miner.scan_syntax(self.tmp, limit=5)
        broken = [f for f in findings if (f["file"] or "").endswith("broken.py")]
        self.assertEqual(len(broken), 1)
        self.assertEqual(broken[0]["kind"], "syntax")
        self.assertIn("broken.py", broken[0]["evidence"])

    def test_scan_test_gap_reports_single_high_value_finding_without_tests(self):
        (self.pkg / "mod.py").write_text("def public_api():\n    return 1\n", encoding="utf-8")
        findings = self.miner.scan_test_gap(self.tmp, limit=5)
        self.assertEqual(len(findings), 1)
        self.assertIn("test suite", findings[0]["title"].lower())
        self.assertEqual(findings[0]["value"], 5)

    def test_scan_dead_export_flags_unreferenced_symbol(self):
        (self.pkg / "mod.py").write_text(
            "def lonely_helper():\n    return 1\n\n\ndef used_helper():\n    return 2\n\n"
            "used_helper()\n", encoding="utf-8")
        findings = self.miner.scan_dead_export(self.tmp, limit=10)
        names = [f["title"] for f in findings]
        self.assertTrue(any("lonely_helper" in title for title in names), names)
        self.assertFalse(any("used_helper" in title for title in names), names)


class ConfigDocsTests(unittest.TestCase):
    """漂移的结构性根因：config.py 自称 config.md 是镜像，但镜像没有任何
    机器校验——三次漂移提交全落在无测试的面。两条守卫都从 live 真源提取：
    ①default_config 的键↔config.md 小节；②build_parser 注册的旗标↔清单文本。"""

    # repo 不是可配置字段（它是每条命令的 --repo 参数），文档按惯例不单列。
    DOC_EXEMPT_FIELDS = {"repo"}

    def _config_md(self):
        return (SCRIPT.parent.parent / "references" / "config.md").read_text(encoding="utf-8")

    def test_every_default_config_field_has_a_section(self):
        text = self._config_md()
        documented = set()
        for heading in re.findall(r"(?m)^### (.+)$", text):
            # 合并小节：### allow_paths / deny_paths
            for part in heading.split("/"):
                documented.add(part.strip())
        fields = [
            key for key in config_module.default_config(Path("."))
            if key not in self.DOC_EXEMPT_FIELDS
        ]
        missing = sorted(key for key in fields if key not in documented)
        self.assertEqual(missing, [], "config.md is missing sections for: {}".format(missing))

    def test_init_flags_cover_every_mirrored_config_field(self):
        from autopilot import surface as ap_surface
        init_flags = set(ap_surface.surface_from_parser(build_parser())["init"])
        line = next(
            (ln for ln in self._config_md().splitlines() if ln.startswith("- `init`")), None)
        self.assertIsNotNone(line, "config.md init entry line not found")
        missing = []
        for key in config_module.default_config(Path(".")):
            if key in self.DOC_EXEMPT_FIELDS:
                continue
            flag = "--" + key.replace("_", "-")
            if flag in init_flags and flag not in line:
                missing.append(flag)
        self.assertEqual(missing, [], "config.md init flag list is missing: {}".format(missing))

    def test_config_set_flags_are_documented(self):
        from autopilot import surface as ap_surface
        set_flags = set(ap_surface.surface_from_parser(build_parser())["config-set"])
        text = self._config_md()
        missing = []
        for key in config_module.default_config(Path(".")):
            if key in self.DOC_EXEMPT_FIELDS:
                continue
            flag = "--" + key.replace("_", "-")
            if flag in set_flags and flag not in text:
                missing.append(flag)
        self.assertEqual(missing, [], "config.md never mentions config-set flags: {}".format(missing))


class SurfaceTests(unittest.TestCase):
    """surface.py 是 miner→cli 分层倒置的替代物：纯数据表 + live parser
    反提取。两条守卫：表与真实 parser 全等（防漂移），miner 不重新引入
    反向 import（防分层倒置复发）。"""

    def test_surface_table_equals_live_parser(self):
        from autopilot import surface as ap_surface
        self.assertEqual(
            ap_surface.CLI_SURFACE,
            ap_surface.surface_from_parser(build_parser()),
            "CLI_SURFACE drifted from build_parser(); regenerate it from "
            "surface_from_parser(cli.build_parser())",
        )

    def test_miner_does_not_import_cli(self):
        text = (SCRIPT.parent / "autopilot" / "miner.py").read_text(encoding="utf-8")
        self.assertNotIn("import cli", text)
        self.assertNotIn("from .cli", text)


class RunGitSoftTimeoutTests(RepoTest):
    """1.16.1：push 超时从硬杀 exit 2 改为与 rc!=0 一致的 WARN 软降级——
    慢网络不得把已提交完成的轮判死。默认超时语义保持硬退出（卡死的 git
    必须大声停住循环）。"""

    def test_soft_timeout_returns_none_with_warn(self):
        stderr = StringIO()
        with mock.patch.object(ap_io.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=120)):
            with redirect_stderr(stderr):
                result = ap_io.run_git(self.repo, "status", soft_timeout=True)
        self.assertIsNone(result)
        self.assertIn("[WARN]", stderr.getvalue())
        self.assertIn("status", stderr.getvalue())
        self.assertNotIn("[ERROR]", stderr.getvalue())

    def test_default_timeout_still_exits_two(self):
        with mock.patch.object(ap_io.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=120)):
            with redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    ap_io.run_git(self.repo, "status")
        self.assertEqual(raised.exception.code, 2)

    def test_git_push_timeout_degrades_to_message(self):
        self.git("remote", "add", "origin", "https://example.invalid/repo.git")
        real = ap_io.run_git

        def fake(repo, *args, **kwargs):
            if args and args[0] == "push":
                self.assertTrue(kwargs.get("soft_timeout"),
                                "git_push must request the soft timeout")
                return None
            return real(repo, *args, **kwargs)

        with mock.patch.object(ap_io, "run_git", side_effect=fake):
            stdout, error = ap_io.git_push(self.repo)
        self.assertIsNone(stdout)
        self.assertIn("timed out", error)

    def test_run_git_env_pins_locale_and_prompt(self):
        captured = {}

        def fake(cmd, **kwargs):
            captured.update(kwargs)
            return RunResult(0, "", "")

        with mock.patch.object(ap_io.subprocess, "run", side_effect=fake):
            ap_io.run_git(self.repo, "status")
        self.assertEqual(captured["env"]["LC_ALL"], "C")
        self.assertEqual(captured["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertIn("creationflags", captured)


class NoWindowFlagsTests(unittest.TestCase):
    """Windows 探针子进程不得闪控制台窗（GUI agent 宿主下纯观感但刺眼）。"""

    def test_posix_returns_zero(self):
        with mock.patch.object(ap_io.os, "name", "posix"):
            self.assertEqual(ap_io.no_window_flags(), 0)

    def test_windows_returns_create_no_window(self):
        with mock.patch.object(ap_io.os, "name", "nt"):
            self.assertEqual(
                ap_io.no_window_flags(),
                getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )


class DashboardStopTests(RepoTest):
    """1.16.1：杀失败不得删注册记录（否则活服务器成无记录孤儿，--stop
    永远打不到，ensure 还会再 spawn 第二个）；跨主机记录拒杀（pid 号
    跨机无意义，taskkill 可能命中无关本地进程）。"""

    def _write_info(self, **info):
        from autopilot import dashboard as ap_dash
        payload = {"pid": os.getpid(), "port": 0, "started_at": ap_io.now_iso(),
                   "opened": False}
        payload.update(info)
        ap_dash.write_info(self.repo, payload)
        return ap_dash

    def _live_listener(self):
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        return sock.getsockname()[1]

    def test_failed_kill_keeps_record_and_audits_warn(self):
        port = self._live_listener()
        ap_dash = self._write_info(port=port)
        with mock.patch.object(ap_dash, "_kill_server_pid", return_value=False):
            with redirect_stderr(StringIO()):
                stopped = ap_dash.stop_server(self.repo)
        self.assertFalse(stopped)
        self.assertIsNotNone(ap_dash.read_info(self.repo), "failed kill must keep the record")
        log = self.repo / ".autopilot" / "log.jsonl"
        self.assertIn("stop_server kill failed", log.read_text(encoding="utf-8"))

    def test_successful_kill_removes_record(self):
        port = self._live_listener()
        ap_dash = self._write_info(port=port)
        with mock.patch.object(ap_dash, "_kill_server_pid", return_value=True):
            self.assertTrue(ap_dash.stop_server(self.repo))
        self.assertIsNone(ap_dash.read_info(self.repo))

    def test_foreign_host_record_is_never_killed(self):
        ap_dash = self._write_info(port=1, hostname="some-other-host")
        with mock.patch.object(ap_dash, "_kill_server_pid") as killer:
            with redirect_stderr(StringIO()) as stderr:
                stopped = ap_dash.stop_server(self.repo)
        self.assertFalse(stopped)
        self.assertFalse(killer.called, "must not kill a pid recorded by another host")
        self.assertIsNotNone(ap_dash.read_info(self.repo))
        self.assertIn("some-other-host", stderr.getvalue())


class DashboardHostnameTests(RepoTest):
    """dashboard.json 补 hostname：服务端写入，读取侧对异机记录判活
    （本机 pid 探活对异机 pid 号无意义），旧记录无字段仍按本机信任。"""

    def test_start_in_thread_records_hostname_and_cleans_up(self):
        import platform
        from autopilot import dashboard as ap_dash
        server, _port = ap_dash.start_in_thread(self.repo)
        try:
            info = ap_dash.read_info(self.repo)
            self.assertIn("hostname", info)
            self.assertEqual(info["hostname"], platform.node())
        finally:
            server.shutdown()
            server.server_close()

    def test_foreign_host_record_counts_as_alive(self):
        from autopilot import dashboard as ap_dash
        ap_dash.write_info(self.repo, {"pid": 999999, "port": 1,
                                       "hostname": "some-other-host"})
        self.assertTrue(ap_dash.info_alive(self.repo))

    def test_legacy_record_without_hostname_stays_local(self):
        from autopilot import dashboard as ap_dash
        # 不存在的本地 pid：无 hostname 的旧记录仍走本机探活→判死。
        ap_dash.write_info(self.repo, {"pid": 999999, "port": 1})
        self.assertFalse(ap_dash.info_alive(self.repo))


class HealUnclosedRoundTests(RepoTest):
    """1.16.1：_close_round 双写窗口（backlog 先行/state 殿后）崩溃后，
    轮未关而候选已终态。begin-round 必须按 _close_round 的记账语义补关
    该轮，绝不回退候选（cancel-round 会把已计费工作打回 pending），绝不
    二次计费（水位线 max(existing,current)）。"""

    def _open_round_then_crash_close(self, status="completed"):
        self.run_state("init")
        added = self.run_state("backlog-add", "--title", "T", "--reason", "r",
                               "--value", "4", "--effort", "2")
        self.assertEqual(added.returncode, 0, added.stderr)
        cid = added.stdout.strip().splitlines()[-1]
        opened = self.run_state("begin-round", "--title", "r1", "--reason", "x",
                                "--candidate-id", cid)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(path.read_text(encoding="utf-8"))
        for candidate in backlog["candidates"]:
            if candidate["id"] == cid:
                candidate["status"] = status
        path.write_text(json.dumps(backlog, indent=2) + "\n", encoding="utf-8")
        return cid

    def test_begin_round_heals_terminal_candidate_under_open_round(self):
        cid = self._open_round_then_crash_close("completed")
        result = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = self.read_json("state.json")
        self.assertEqual(state["completed_rounds"], 1)
        self.assertEqual(state["current_round"]["round"], 2)
        backlog = self.read_json("backlog.json")
        candidate = next(c for c in backlog["candidates"] if c["id"] == cid)
        self.assertEqual(candidate["status"], "completed", "healing must not roll back work")
        reconciled = [h for h in state["history"] if h.get("reconciled_after_crash")]
        self.assertEqual(len(reconciled), 1)
        self.assertEqual(reconciled[0]["round"], 1)
        self.assertEqual(state["billed_text"], 0, "no work happened: nothing to bill")

    def test_round_with_live_candidate_still_refuses(self):
        self.run_state("init")
        added = self.run_state("backlog-add", "--title", "T", "--reason", "r",
                               "--value", "4", "--effort", "2")
        cid = added.stdout.strip().splitlines()[-1]
        self.run_state("begin-round", "--title", "r1", "--reason", "x", "--candidate-id", cid)
        result = self.run_state("begin-round", "--title", "r2", "--reason", "y")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already open", result.stdout + result.stderr)
        self.assertEqual(self.read_json("state.json")["completed_rounds"], 0)

    def test_dry_run_never_heals(self):
        self._open_round_then_crash_close("completed")
        result = self.run_state("begin-round", "--title", "r2", "--reason", "y", "--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.read_json("state.json")["completed_rounds"], 0)


class CorruptionMessageTests(RepoTest):
    """损坏提示必须先指向 .bak 恢复：save 侧精心维护单代备份，load 侧
    却只说「删除后重新 init」，用户照做即丢整个 run 历史。"""

    def test_state_corruption_points_at_backup(self):
        self.run_state("init")
        (self.repo / ".autopilot" / "state.json").write_text("null\n", encoding="utf-8")
        result = self.run_state("read")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("state.json.bak", result.stderr)

    def test_backlog_corruption_points_at_backup(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "T", "--reason", "r",
                       "--value", "4", "--effort", "2")
        path = self.repo / ".autopilot" / "backlog.json"
        backlog = json.loads(path.read_text(encoding="utf-8"))
        backlog["candidates"].append(dict(backlog["candidates"][0]))
        path.write_text(json.dumps(backlog), encoding="utf-8")
        result = self.run_state("check", "--brief")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("backlog.json.bak", result.stderr)
        self.assertIn("Invalid .autopilot/backlog.json", result.stderr)


class CheckViewPublicNamesTests(unittest.TestCase):
    """check_view 的三个函数被 commands 正式消费——私有名下划线是误标；
    backlog_watch 因测试锚定保留一行别名。"""

    def test_public_names_are_importable(self):
        from autopilot import check_view
        self.assertTrue(callable(check_view.check_text))
        self.assertTrue(callable(check_view.ready_valuable_count))
        self.assertTrue(callable(check_view.backlog_watch))

    def test_legacy_alias_still_resolves(self):
        from autopilot import check_view
        self.assertIs(check_view._backlog_watch, check_view.backlog_watch)


class SuiteIntegrityTests(unittest.TestCase):
    """Meta-guard: discovery must collect every test method defined in this
    file. Two classes once shared the name ImportUnitTests and the second
    silently shadowed the first — 14 cases ran zero times while the suite
    stayed green. A duplicate class name or any other collection drift now
    fails the build."""

    def test_suite_collects_every_defined_test(self):
        suite = unittest.defaultTestLoader.discover(
            str(SCRIPT.parent), pattern=SCRIPT.name, top_level_dir=str(SCRIPT.parent),
        )
        collected = suite.countTestCases()
        # Line-anchored: the counting expression itself must not be counted.
        defined = len(re.findall(r"(?m)^\s*def test_", SCRIPT.read_text(encoding="utf-8")))
        self.assertEqual(
            collected, defined,
            "unittest discover collected {} tests but the source defines {} test methods "
            "(duplicate class name shadows cases?)".format(collected, defined),
        )


class RoundPrepTests(RepoTest):
    """round-prep exists because the loop paid four script calls (and four
    tool round-trips) per round before it started working: check,
    analysis-load, backlog-rank, directive-list."""

    def _add(self, title, **extra):
        args = ["--title", title, "--reason", "r", "--value", "4", "--effort", "2"]
        for key, value in extra.items():
            args += ["--" + key.replace("_", "-"), value]
        result = self.run_state("backlog-add", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().splitlines()[-1]

    def _seed(self, count=4):
        self.run_state("init")
        return [self._add("pend{}".format(i)) for i in range(count)]

    def test_check_payload_carries_round_progress(self):
        """轮次进度（预算可见性）：round_seq/max_rounds/remaining 在 brief
        payload 可读——max_rounds 为 null 时 remaining 为 null。"""
        self.run_state("init")
        self.run_state("begin-round", "--title", "r", "--reason", "x")
        self.add_file("a.py", "a = 1\n")
        self.run_state("complete-round", "--summary", "done")
        result = self.run_state("check", "--brief")
        self.assertEqual(result.returncode, 0, result.stderr)
        import json as _json
        payload = _json.loads(result.stdout)
        progress = payload["round_progress"]
        self.assertEqual(progress["round_seq"], 1)
        self.assertEqual(progress["remaining"],
                         progress["max_rounds"] - progress["round_seq"])

    def test_carries_every_check_brief_field(self):
        """Nothing the loop used to read from check may go missing."""
        self._seed()
        brief = json.loads(self.run_state("check", "--brief").stdout)
        prep = json.loads(self.run_state("round-prep").stdout)
        for key in brief:
            self.assertIn(key, prep, "round-prep dropped check field {!r}".format(key))
        self.assertEqual(brief["action_hint"], prep["action_hint"])
        self.assertEqual(brief["continue"], prep["continue"])

    def test_suggested_candidates_match_backlog_rank(self):
        self._seed()
        ranked = json.loads(self.run_state("backlog-rank", "--pending-only", "--top", "5", "--brief").stdout)
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual([c["id"] for c in prep["candidates"]], [c["id"] for c in ranked])
        self.assertTrue(prep["recommended"])
        self.assertEqual(
            prep["recommended"],
            [c["id"] for c in prep["candidates"] if c["selected"]],
        )

    def test_next_round_number_matches_begin_round(self):
        """The number must come from the same monotonic sequence begin-round
        uses, not from the completed counters."""
        ids = self._seed()
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(prep["next_round_number"], 1)
        self.assertIsNone(prep["open_round"])
        result = self.run_state("begin-round", "--title", "t", "--reason", "r",
                                "--candidate-id", ids[0])
        self.assertEqual(result.returncode, 0, result.stderr)
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(prep["open_round"]["number"], 1)
        self.assertEqual(prep["open_round"]["candidate_ids"], [ids[0]])
        self.assertEqual(prep["next_round_number"], 2)
        self.assertIn("current_round is open", " ".join(prep["warnings"]))

    def test_top_limits_the_context_head_when_the_batch_fits(self):
        self._seed(6)
        prep = json.loads(self.run_state("round-prep", "--top", "2").stdout)
        # 6 条同类型 → 类型配额把批次收窄到头部之内 → 无补回，--top 仍是头部上限
        self.assertEqual(len(prep["candidates"]), 2)
        self.assertEqual(prep["recommended_overflow"], 0)
        self.assertEqual(prep["withheld"], 4)

    def test_top_zero_is_rejected(self):
        self._seed()
        result = self.run_state("round-prep", "--top", "0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--top must be a positive integer", result.stderr)

    def test_default_top_is_batch_plus_one(self):
        self._seed(6)
        self.run_state("config-set", "--candidates-per-round", "3")
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(len(prep["candidates"]), 4)

    def test_directives_and_cached_analysis_are_included(self):
        self._seed()
        self.run_state("directive-add", "--text", "always run the suite")
        self.run_state("analysis-save", "--content", '{"notes": "hello"}')
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual([d["text"] for d in prep["directives"]], ["always run the suite"])
        loaded = json.loads(self.run_state("analysis-load").stdout)
        self.assertEqual(prep["analysis"]["cached"], loaded["analysis"])

    def test_not_initialized_is_a_clean_error(self):
        result = self.run_state("round-prep")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not initialized", result.stderr.lower())


class BatchVisibilityTests(RepoTest):
    """2026-10-11 隔离 A/B 实测修正：头部截断视图会静默少报推荐批次。

    复现条件（1.15 与 1.16 都有，非版本回归）：预测候选靠已兑现子账的校准
    加成按分数占满排序列头部，origin 配额把批次的观测回填推到头部之外——
    实测默认配置每轮实际选中 4 条，而 round-prep 的旧口径把批次截到头部
    只剩 1~2 条，`backlog-rank --pending-only --top 5`（SKILL.md 推荐给循环
    的用法）同样只报 1~2 条。照截断视图开轮的循环每轮少干一半到 3/4 的活。
    """

    def _seed_predicted_dominated_head(self):
        """3 条已兑现 predicted（子账 done=3 → 校准加成生效）+ 4 条 pending
        predicted（value 5）+ 12 条 pending observed（value 4）。排序列头部
        5 条全为 predicted，批次 = 1 predicted + 3 observed，后两条落在头部之外。"""
        self.run_state("init")
        rows = []
        for i in range(3):
            rows.append({
                "id": "candidate-%03d" % (i + 1), "title": "predicted history %d" % i,
                "reason": "seed", "type": "feature", "risk": 1, "depends_on": [],
                "value": 4, "effort": 2, "status": "completed", "round": i + 1,
                "origin": "predicted", "confidence": 0.9,
                "review_score": 4 if i % 2 else 5,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            })
        pred_types = ("feature", "bugfix", "refactor", "test")
        for i in range(4):
            rows.append({
                "id": "candidate-%03d" % (101 + i), "title": "predicted supply %d" % i,
                "reason": "seed", "type": pred_types[i], "risk": 1, "depends_on": [],
                "value": 5, "effort": 2, "status": "pending", "origin": "predicted",
                "confidence": 1.0, "evidence": "seed | predicted supply",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            })
        obs_types = ("bugfix", "refactor", "test", "docs")
        for i in range(12):
            rows.append({
                "id": "candidate-%03d" % (201 + i), "title": "observed supply %d" % i,
                "reason": "seed", "type": obs_types[i % 4], "risk": 2, "depends_on": [],
                "value": 4, "effort": 2, "status": "pending", "origin": "observed",
                "evidence": "seed | observed supply",
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            })
        (self.repo / ".autopilot" / "backlog.json").write_text(
            json.dumps({"next_id": 900, "candidates": rows}, ensure_ascii=False),
            encoding="utf-8")

    def test_round_prep_recommended_carries_the_whole_batch(self):
        self._seed_predicted_dominated_head()
        prep = json.loads(self.run_state("round-prep").stdout)
        ids = [c["id"] for c in prep["candidates"]]
        selected = [c["id"] for c in prep["candidates"] if c.get("selected")]
        # 旧口径在同样输入下只报 2 条（头部 5 条里 1 条 predicted 入选，
        # 第 5 条恰为观测）——批次必须满额且完整可见
        self.assertEqual(len(prep["recommended"]), 4)
        self.assertEqual(prep["recommended"], selected)
        # 批次成员都带细节，开轮不必再补一次 backlog-rank
        self.assertTrue(set(prep["recommended"]).issubset(set(ids)))
        self.assertGreater(prep["recommended_overflow"], 0)
        self.assertEqual(prep["withheld"], 16 - len(ids))

    def test_backlog_rank_top_keeps_the_selected_batch(self):
        self._seed_predicted_dominated_head()
        ranked = json.loads(self.run_state(
            "backlog-rank", "--pending-only", "--top", "5", "--brief").stdout)
        selected = [c["id"] for c in ranked if c.get("selected")]
        self.assertEqual(len(selected), 4)
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(selected, prep["recommended"])
        # --top 仍是上下文头部：头部 5 条一个不少、顺序一致
        self.assertEqual([c["id"] for c in ranked][:5],
                         [c["id"] for c in prep["candidates"]][:5])

    def test_select_batch_view_order_preserving_and_overflow_counted(self):
        entries = [{"id": i, "selected": i in (0, 3)} for i in range(5)]
        visible, overflow = ap_state.select_batch_view(entries, 2)
        self.assertEqual([e["id"] for e in visible], [0, 1, 3])
        self.assertEqual(overflow, 1)
        visible, overflow = ap_state.select_batch_view(entries, 9)
        self.assertEqual([e["id"] for e in visible], [0, 1, 2, 3, 4])
        self.assertEqual(overflow, 0)
        self.assertEqual(ap_state.select_batch_view([], 3), ([], 0))


# ---- 分层验证（1.9 goal：轮间 smoke <60s，全量留给边界轮）----
# SLOW_TEST_CLASSES：单类实测耗时超过 SLOW_CLASS_SECONDS 的类名清单（由
# scripts/test_autopilot_state.py --time-report 生成）。--smoke 跳过它们；
# 新类默认进 smoke（fail-safe：smoke 只做轮间快检，全量才是边界的证明）。
SLOW_CLASS_SECONDS = 2.0
SLOW_TEST_CLASSES = [
    "AnalysisCacheTests",
    "BacklogManageTests",
    "BacklogRankTests",
    "BatchCommitTests",
    "BatchContractTests",
    "BatchVisibilityTests",
    "BeginRoundStopTests",
    "BranchGcTests",
    "BranchTests",
    "BudgetAccountingTests",
    "ConfigSetTests",
    "ContractTests",
    "CorruptionMessageTests",
    "DashboardContractTests",
    "DirectiveTests",
    "EstimateTokensUnitTests",
    "ExpansionWaveTests",
    "FailurePathTests",
    "FeatureTests",
    "FieldTestLedgerTests",
    "FinishGateTests",
    "HealUnclosedRoundTests",
    "InitTests",
    "LedgerGuardTests",
    "LifecycleStateFixTests",
    "MiningAndFinishGateTests",
    "NextImprovementSectionTests",
    "OptimizationTests",
    "PredictedHardeningTests",
    "PredictedRatchetTests",
    "ProjectFrameworkTests",
    "RobustnessTests",
    "RoundFlowTests",
    "RoundPrepTests",
    "SaturationThresholdTests",
    "SecretScanTests",
    "SecurityFixRegressionTests",
    "SupplyMixTests",
    "TypeStatsDriftTests",
]


def _render_slow_list(slow_names):
    """把慢类名清单渲染为 SLOW_TEST_CLASSES 赋值块（--update-slow 写回用）。"""
    lines = ["SLOW_TEST_CLASSES = ["]
    for name in slow_names:
        lines.append('    "{}",'.format(name))
    lines.append("]")
    return "\n".join(lines)


def _update_slow_list(slow_names):
    """把新清单写回本文件源码的 SLOW_TEST_CLASSES 块（方括号配平定位，
    自修改仅限该标记区间）。"""
    source_path = __file__
    text = open(source_path, encoding="utf-8").read()
    start = text.index("SLOW_TEST_CLASSES = [")
    depth = 0
    end = start
    for idx in range(start, len(text)):
        if text[idx] == "[":
            depth += 1
        elif text[idx] == "]":
            depth -= 1
            if depth == 0:
                end = idx + 1
                break
    updated = text[:start] + _render_slow_list(slow_names) + text[end:]
    with open(source_path, "w", encoding="utf-8", newline="") as fh:
        fh.write(updated)


def _run_time_report(update=False):
    """按类计时跑全量（诊断入口）：打印每类耗时；--update-slow 时把新清单
    直接写回源码的 SLOW_TEST_CLASSES 块。"""
    loader = unittest.TestLoader()
    names = sorted(n for n, o in globals().items()
                   if isinstance(o, type) and issubclass(o, unittest.TestCase)
                   and o.__module__ == __name__)
    total0 = time.time()
    slow = []
    for n in names:
        suite = loader.loadTestsFromTestCase(globals()[n])
        t0 = time.time()
        res = unittest.TextTestRunner(verbosity=0).run(suite)
        dt = time.time() - t0
        if dt >= SLOW_CLASS_SECONDS:
            slow.append((dt, n))
            print("%7.2fs %s" % (dt, n))
    print("TOTAL %.1fs across %d classes; %d slow (>= %.1fs)"
          % (time.time() - total0, len(names), len(slow), SLOW_CLASS_SECONDS))
    if update:
        _update_slow_list([n for _, n in slow])
        print("[OK] SLOW_TEST_CLASSES updated ({} classes)".format(len(slow)))


def _run_smoke():
    """全量减去 SLOW_TEST_CLASSES：轮间快速回归。新类默认包含——漏标记的
    慢类只会让 smoke 变慢，不会让它漏测新代码；全量才是提交边界证明。"""
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    slow = set(SLOW_TEST_CLASSES)
    count = 0
    for n in sorted(globals()):
        obj = globals()[n]
        if isinstance(obj, type) and issubclass(obj, unittest.TestCase)                 and obj.__module__ == __name__ and n not in slow:
            suite.addTest(loader.loadTestsFromTestCase(obj))
            count += 1
    t0 = time.time()
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    elapsed = time.time() - t0
    print("[smoke] %d classes, %.1fs (excluded %d slow classes)"
          % (count, elapsed, len(slow)))
    # seed-001 对账：60s 是轮间快检的承诺线。既有类变慢（如新增子进程测试）
    # 会无声击穿它——超线即提示重跑 --time-report 刷新 SLOW_TEST_CLASSES。
    if elapsed > 60:
        print("[smoke-warn] %.0fs 超过 60s 承诺线：慢类清单可能已漂移，"
              "运行 py -3.13 scripts/test_autopilot_state.py --time-report 对账"
              % elapsed, file=sys.stderr)
    return 0 if result.wasSuccessful() else 1


def _parallel_worker(class_name):
    """--jobs worker（进程级）：独立进程跑一个 TestCase 类，返回结果摘要。
    类间无共享 fixture（各自 mkdtemp/随机端口），进程隔离下互不干扰。"""
    import io as _io
    import time as _time
    import unittest as _unittest
    loader = _unittest.TestLoader()
    suite = loader.loadTestsFromTestCase(globals()[class_name])
    devnull = open(os.devnull, "w")
    t0 = _time.time()
    result = _unittest.TextTestRunner(verbosity=0, stream=devnull).run(suite)
    devnull.close()
    return {
        "name": class_name, "ran": result.testsRun,
        "seconds": round(_time.time() - t0, 1),
        "problems": [str(f) for f in result.failures + result.errors],
        "skipped": len(result.skipped),
    }


def _run_parallel(class_names, jobs):
    """全量按类并行：慢类彼此独立，进程池把 455s 压到约 1/3（expansion
    lens performance）。失败清单聚合打印，任一失败退出 1。"""
    import multiprocessing
    all_names = sorted(n for n, o in globals().items()
                       if isinstance(o, type) and issubclass(o, unittest.TestCase)
                       and o.__module__ == __name__)
    if class_names:
        unknown = [n for n in class_names if n not in all_names]
        if unknown:
            print("[ERROR] unknown test classes: {}".format(", ".join(unknown)))
            return 2
        targets = class_names
    else:
        targets = all_names
    t0 = time.time()
    with multiprocessing.Pool(processes=jobs) as pool:
        results = pool.map(_parallel_worker, targets)
    bad = []
    total = 0
    for r in sorted(results, key=lambda x: -x["seconds"]):
        total += r["ran"]
        if r["problems"]:
            bad.append(r["name"])
            print("[FAIL] {} ({}s)".format(r["name"], r["seconds"]))
            for p in r["problems"]:
                print(p)
    print("[parallel jobs={}] {} classes, {} tests, {} failures/errors, "
          "{:.1f}s total".format(jobs, len(results), total, len(bad),
                                 time.time() - t0))
    return 1 if bad else 0


def _run_parallel_smoke(jobs, subset=None):
    """smoke 子集的并行版：同 _run_parallel 但目标是 smoke 类集合
    （全量减 SLOW_TEST_CLASSES），轮间验证进一步压缩。subset 可再过滤
    （--jobs 4 --smoke 类名...：在 smoke 集内只跑指定类）。"""
    import multiprocessing
    slow = set(SLOW_TEST_CLASSES)
    targets = sorted(n for n, o in globals().items()
                     if isinstance(o, type) and issubclass(o, unittest.TestCase)
                     and o.__module__ == __name__ and n not in slow)
    if subset:
        unknown = [n for n in subset if n not in targets]
        if unknown:
            print("[ERROR] classes not in smoke set: {}".format(", ".join(unknown)))
            return 2, []
        targets = subset
    t0 = time.time()
    with multiprocessing.Pool(processes=jobs) as pool:
        results = pool.map(_parallel_worker, targets)
    bad = []
    total = 0
    for r in results:
        total += r["ran"]
        if r["problems"]:
            bad.append(r["name"])
            print("[FAIL] {} ({}s)".format(r["name"], r["seconds"]))
            for p in r["problems"]:
                print(p)
    print("[smoke-parallel jobs={}] {} classes, {} tests, {:.1f}s".format(
        jobs, len(results), total, time.time() - t0))
    return (1 if bad else 0), results


def main(argv):
    """Dispatch for `python test_autopilot_state.py ...`。提取成函数是为了
    可测试性：flag 顺序契约（--smoke 放 --jobs 前）用注入桩在进程内验证，
    不再拉真实 multiprocessing（Batch/轮 2：子进程 + pytest 捕获管道 +
    spawn 三者叠加会死锁，bash 直跑却 0.8s）。"""
    jobs = None
    rest = []
    i = 0
    while i < len(argv):
        if argv[i] == "--jobs":
            jobs = int(argv[i + 1])
            i += 2
        else:
            rest.append(argv[i])
            i += 1
    if jobs is not None:
        if "--smoke" in rest:
            rest.remove("--smoke")
            code, _ = _run_parallel_smoke(jobs, subset=rest or None)
            return code
        return _run_parallel(rest or None, jobs)
    if "--time-report" in rest:
        rest.remove("--time-report")
        update = "--update-slow" in rest
        if update:
            rest.remove("--update-slow")
        _run_time_report(update=update)
        return 0
    if "--smoke" in rest:
        rest.remove("--smoke")
        if rest:
            # --smoke 显式跟类名：只跑指定类（人工快检，不走 smoke 子集）
            unittest.main(argv=[sys.argv[0]] + rest)
            return 0
        return _run_smoke()
    unittest.main(argv=[sys.argv[0]] + rest)
    return 0


class DivergentLeapTests(RepoTest):
    """1.17 Divergent & Leap Engine plus P1/P2 bug-fix regressions."""

    def test_generative_lens_catalog_matches_constant(self):
        catalog = []
        doc = Path(__file__).resolve().parent.parent / "references" / "generative-lenses.md"
        for line in doc.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\| ([a-z0-9-]+) \|", line.strip())
            if m:
                catalog.append(m.group(1))
        from autopilot import state as ap_state
        self.assertTrue(catalog)
        self.assertEqual(catalog, list(ap_state.GENERATIVE_LENSES))

    def test_dual_track_expansion_record_and_check_leap(self):
        self.run_state("init")
        res = self.run_state(
            "expansion-record", "--lens", "docs", "--lens", "user-journey",
            "--findings", "4", "--applied", "2",
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertIn("docs", data["lenses_used"])
        self.assertNotIn("user-journey", data["lenses_used"])
        self.assertIn("user-journey", data["leap"]["generative_lenses_used"])
        self.assertNotIn("user-journey", data["leap"]["generative_lenses_unused"])

    def test_untracked_file_counts_in_worktree_and_prevents_fake_abort(self):
        self.run_state("init")
        self.run_state("begin-round", "--title", "new file", "--reason", "test")
        (self.repo / "brand_new.py").write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
        from autopilot import io as ap_io
        text_lines, binary = ap_io.worktree_units(self.repo)
        self.assertEqual((text_lines, binary), (3, 0))
        res = self.run_state("cancel-round", "--reason", "stop after work")
        self.assertEqual(res.returncode, 0, res.stderr)
        st = self.read_json("state.json")
        self.assertEqual(st["history"][-1]["status"], "cancelled")
        self.assertEqual(st["cancelled_rounds"], 1)

    def test_commit_sha_autobind_and_duplicate_and_offbranch_refused(self):
        self.run_state("init", "--branch-mode", "feature")
        self.run_state("begin-round", "--title", "r1", "--reason", "first")
        self.add_file("one.py", "a = 1\n")
        c1 = self.run_state("commit", "--summary", "one", "--json")
        self.assertEqual(c1.returncode, 0, c1.stderr)
        sha1 = json.loads(c1.stdout)["commit_sha"]
        # Omit --commit-sha: auto-fills from current_round.commit_shas!
        done1 = self.run_state("complete-round", "--summary", "r1 done", "--json")
        self.assertEqual(done1.returncode, 0, done1.stderr)
        self.assertEqual(json.loads(done1.stdout)["commit_sha"], sha1)

        # Round 2 reusing round 1 SHA must be refused.
        self.run_state("begin-round", "--title", "r2", "--reason", "second")
        dup = self.run_state("complete-round", "--summary", "dup", "--commit-sha", sha1)
        self.assertNotEqual(dup.returncode, 0)
        self.assertIn("already recorded", dup.stderr)

        # Off-branch commit SHA must be refused.
        run_branch = self.read_json("state.json")["branch"]
        self.git("checkout", "-b", "side-branch", "HEAD~1")
        (self.repo / "side.txt").write_text("side\n", encoding="utf-8")
        self.git("add", "side.txt")
        self.git("commit", "-m", "side")
        side_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("checkout", run_branch)
        off = self.run_state("complete-round", "--summary", "off", "--commit-sha", side_sha)
        self.assertNotEqual(off.returncode, 0)
        self.assertIn("not an ancestor of HEAD", off.stderr)

    def test_strict_int_rejects_bool_in_state(self):
        self.run_state("init")
        state_path = self.repo / ".autopilot" / "state.json"
        for field in ("round", "billed_text", "expansion_wave_seq"):
            st = json.loads(state_path.read_text(encoding="utf-8"))
            st[field] = True
            state_path.write_text(json.dumps(st), encoding="utf-8")
            res = self.run_state("read")
            self.assertNotEqual(res.returncode, 0, field)
            self.assertIn("must be a number", res.stderr)

    def test_supply_gap_counts_completed_only(self):
        self.run_state("init")
        self.run_state("backlog-add", "--title", "bug", "--reason", "r", "--type", "bugfix", "--value", "4", "--effort", "1")
        state_path = self.repo / ".autopilot" / "state.json"
        st = json.loads(state_path.read_text(encoding="utf-8"))
        # 7 aborted + 2 completed (< 8 completed): supply-gap warning must NOT fire.
        st["history"] = [{"round": i, "status": "aborted"} for i in range(1, 8)] + [
            {"round": 8, "status": "completed", "candidate_types": ["bugfix"]},
            {"round": 9, "status": "completed", "candidate_types": ["bugfix"]},
        ]
        state_path.write_text(json.dumps(st), encoding="utf-8")
        data = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(any("patching, not growing" in w or "修补而非生长" in w for w in data["warnings"]))

    def test_status_labels_no_duplicate_aborted_key_en_report(self):
        self.run_state("init", "--report-lang", "en")
        self.run_state("begin-round", "--title", "noop", "--reason", "probe")
        self.run_state("cancel-round", "--reason", "abort me")
        md = self.run_state("report", "--lang", "en").stdout
        self.assertIn("| aborted | noop |", md)
        self.assertNotIn("| aborted rounds | noop |", md)
        self.assertIn("- aborted rounds: 1", md)

    def test_dashboard_host_header_blocks_dns_rebinding(self):
        import urllib.error
        import urllib.request
        from autopilot import dashboard as ap_dash
        self.run_state("init")
        server, port = ap_dash.start_in_thread(self.repo)
        try:
            # Localhost succeeds.
            with urllib.request.urlopen("http://127.0.0.1:{}/api/snapshot".format(port), timeout=5) as resp:
                self.assertEqual(resp.status, 200)
            # Foreign Host header gets 403.
            req = urllib.request.Request(
                "http://127.0.0.1:{}/api/snapshot".format(port),
                headers={"Host": "evil.example.com"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()

    def test_review_signal_collapse_resets_calibration_and_warns(self):
        from autopilot import state as ap_state
        self.run_state("init")
        backlog = {
            "next_id": 13,
            "candidates": [
                {"id": "candidate-{:03d}".format(i), "title": "t", "type": "bugfix",
                 "value": 3, "effort": 2, "status": "completed", "review_score": 4}
                for i in range(1, 13)
            ],
        }
        health = ap_state.review_signal_health(backlog)
        self.assertTrue(health["collapsed"])
        self.assertEqual(health["dominant_score"], 4)
        stats = ap_state.compute_type_stats(backlog)
        self.assertEqual(stats["bugfix"]["calibration"], 1.0)
        (self.repo / ".autopilot" / "backlog.json").write_text(json.dumps(backlog), encoding="utf-8")
        check = json.loads(self.run_state("check", "--brief").stdout)
        self.assertTrue(check["leap"]["review_health"]["collapsed"])
        self.assertTrue(any("坍缩" in w or "collapsed" in w.lower() for w in check["warnings"]))

    def test_portfolio_reserves_explore_slot(self):
        from autopilot import state as ap_state
        backlog = {
            "next_id": 5,
            "candidates": [
                {"id": "candidate-001", "title": "safe1", "type": "bugfix", "value": 5, "effort": 1, "risk": 1, "status": "pending", "origin": "observed"},
                {"id": "candidate-002", "title": "safe2", "type": "test", "value": 5, "effort": 1, "risk": 1, "status": "pending", "origin": "observed"},
                {"id": "candidate-003", "title": "safe3", "type": "docs", "value": 5, "effort": 1, "risk": 1, "status": "pending", "origin": "observed"},
                {"id": "candidate-004", "title": "bold", "type": "feature", "value": 3, "effort": 5, "risk": 5, "status": "pending", "origin": "observed", "lane": "explore"},
            ],
        }
        plain = ap_state.rank_candidates(backlog, {"candidates_per_round": 2, "portfolio": None})
        self.assertFalse(next(e for e in plain if e["id"] == "candidate-004")["selected"])
        with_port = ap_state.rank_candidates(
            backlog, {"candidates_per_round": 2, "portfolio": {"exploit": 0.5, "growth": 0.0, "explore": 0.5}}
        )
        self.assertTrue(next(e for e in with_port if e["id"] == "candidate-004")["selected"])

    def test_spike_kill_spares_blocked_streak_and_logs_killed_idea(self):
        self.run_state("init", "--max-blocked-in-a-row", "1")
        op = self.run_state(
            "round-start", "--mode", "spike", "--title", "Try AST cache",
            "--hypothesis", "AST cache cuts mine time 5x", "--falsify-by", "gain < 1.5x",
        )
        self.assertEqual(op.returncode, 0, op.stderr)
        done = self.run_state("complete-round", "--outcome", "kill", "--summary", "only 1.1x gain", "--json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["outcome"], "kill")
        st = self.read_json("state.json")
        self.assertEqual(st["blocked_rounds"], 0)
        self.assertEqual(st["experiment_stats"]["spikes_kill"], 1)
        ideas_data = json.loads(self.run_state("idea-list", "--status", "killed").stdout)
        self.assertEqual(len(ideas_data["ideas"]), 1)
        self.assertEqual(ideas_data["ideas"][0]["title"], "Try AST cache")

    def test_simplify_and_user_walk_modes(self):
        self.add_file("big.py", "a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
        self.git("commit", "-q", "-m", "add big")
        self.run_state("init")
        op = self.run_state("round-start", "--mode", "simplify", "--title", "Shrink big.py")
        self.assertEqual(op.returncode, 0, op.stderr)
        (self.repo / "big.py").write_text("a = 1\n", encoding="utf-8")
        res = self.run_state("complete-round", "--summary", "removed 4 lines", "--json")
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        st = self.read_json("state.json")
        self.assertEqual(st["experiment_stats"]["simplify_rounds"], 1)
        self.assertEqual(st["experiment_stats"]["simplify_net_lines"], -4)

        op2 = self.run_state("round-start", "--mode", "user-walk", "--title", "First-run walk")
        self.assertEqual(op2.returncode, 0, op2.stderr)
        res2 = self.run_state("complete-round", "--summary", "logged 2 friction points", "--json")
        self.assertEqual(res2.returncode, 0, res2.stderr + res2.stdout)
        self.assertEqual(json.loads(res2.stdout)["outcome"], "findings")
        self.assertEqual(self.read_json("state.json")["experiment_stats"]["user_walk_rounds"], 1)

    def test_ideas_crud_dormant_trigger_and_recombine(self):
        self.run_state("init")
        add = self.run_state(
            "idea-add", "--title", "Batch export", "--why", "saves clicks",
            "--falsify-by", "nobody exports >1", "--status", "dormant",
            "--revisit-when", "has_file:trigger.flag", "--json",
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        idea_id = json.loads(add.stdout)["idea"]["id"]
        check_before = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual(check_before["leap"]["ideas_due"], [])
        (self.repo / "trigger.flag").write_text("ok\n", encoding="utf-8")
        check_after = json.loads(self.run_state("check", "--brief").stdout)
        self.assertEqual([i["id"] for i in check_after["leap"]["ideas_due"]], [idea_id])
        self.run_state("idea-resolve", "--id", idea_id, "--status", "open", "--reason", "triggered")
        self.assertEqual(json.loads(self.run_state("idea-list", "--status", "open").stdout)["summary"]["open"], 1)

        self.run_state("capability-add", "--name", "Mine", "--domain", "supply", "--operators", "batch")
        self.run_state("capability-add", "--name", "Report", "--domain", "output", "--operators", "export-viz")
        pairs = json.loads(self.run_state("idea-recombine", "--limit", "2").stdout)["pairs"]
        self.assertGreaterEqual(len(pairs), 1)
        gaps = json.loads(self.run_state("capability-gaps", "--limit", "5").stdout)["gaps"]
        self.assertTrue(any(g["operator"] == "resume" for g in gaps))

    def test_profile_detection_and_command(self):
        from autopilot import profiles as ap_profiles
        (self.repo / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
        self.assertEqual(ap_profiles.detect_profile(self.repo)[0], "node-web")
        (self.repo / "package.json").unlink()
        (self.repo / "Cargo.toml").write_text('[package]\nname="x"\n', encoding="utf-8")
        self.assertEqual(ap_profiles.detect_profile(self.repo)[0], "rust-cli")
        (self.repo / "Cargo.toml").unlink()
        (self.repo / "go.mod").write_text("module example.com/x\n", encoding="utf-8")
        self.assertEqual(ap_profiles.detect_profile(self.repo)[0], "go-service")
        (self.repo / "go.mod").unlink()
        (self.repo / "project.godot").write_text("", encoding="utf-8")
        self.assertEqual(ap_profiles.detect_profile(self.repo)[0], "game-project")
        self.run_state("init")
        prof = json.loads(self.run_state("profile").stdout)
        self.assertEqual(prof["name"], "game-project")

    def test_custom_scanners_and_evaluators_no_shell(self):
        scanner = self.repo / "scan_plugin.py"
        scanner.write_text(
            "import json\n"
            "print(json.dumps({'title':'Plugin gap','reason':'r','evidence':'scan:1','type':'feature','value':4,'effort':2}))\n",
            encoding="utf-8",
        )
        evaluator = self.repo / "eval_plugin.py"
        evaluator.write_text(
            "import json, pathlib\n"
            "v = 80.0 if not pathlib.Path('step2').exists() else 85.5\n"
            "print(json.dumps({'coverage': v, 'bad': True}))\n",
            encoding="utf-8",
        )
        self.add_file("scan_plugin.py", scanner.read_text(encoding="utf-8"))
        self.add_file("eval_plugin.py", evaluator.read_text(encoding="utf-8"))
        self.git("commit", "-q", "-m", "add plugins")
        py_exe = sys.executable.replace("\\", "/")
        init_res = self.run_state(
            "init",
            "--custom-scanner", "{} scan_plugin.py".format(py_exe),
            "--custom-evaluator", "{} eval_plugin.py".format(py_exe),
        )
        self.assertEqual(init_res.returncode, 0, init_res.stderr)
        mine_raw = self.run_state("mine", "--apply", "--json")
        self.assertEqual(mine_raw.returncode, 0, mine_raw.stderr + mine_raw.stdout)
        mine_res = json.loads(mine_raw.stdout)
        self.assertEqual(mine_res["by_kind"].get("plugin"), 1)
        eval1 = json.loads(self.run_state("eval-run", "--json").stdout)
        self.assertEqual(eval1["metrics"], {"coverage": 80.0})
        (self.repo / "step2").write_text("1\n", encoding="utf-8")
        eval2 = json.loads(self.run_state("eval-run", "--json").stdout)
        self.assertEqual(eval2["deltas"], {"coverage": 5.5})
        # Shell metacharacters must never execute (shell=False).
        from autopilot import plugins as ap_plugins
        _, warns = ap_plugins.run_custom_evaluators(self.repo, ["echo hi && touch pwned.txt"])
        self.assertFalse((self.repo / "pwned.txt").exists())

    def test_backlog_archive_and_auto_archive_on_finish(self):
        self.run_state("init", "--auto-archive-completed", "--max-rounds", "1")
        self.run_state("backlog-add", "--title", "done item", "--reason", "r", "--value", "4", "--effort", "1")
        self.run_state("backlog-add", "--title", "pending item", "--reason", "r", "--value", "3", "--effort", "2")
        self.run_state("begin-round", "--title", "r1", "--reason", "r", "--candidate-id", "candidate-001")
        self.run_state("complete-round", "--summary", "ok")
        self.run_state("finish", "--reason", "max rounds")
        backlog = self.read_json("backlog.json")
        self.assertEqual([c["id"] for c in backlog["candidates"]], ["candidate-002"])
        self.assertEqual(backlog["archived_count"], 1)
        self.assertTrue(list((self.repo / ".autopilot" / "archive").glob("backlog-*.json")))

    def test_round_start_one_shot_and_non_goals(self):
        self.run_state("init", "--non-goal", "No blockchain")
        self.run_state("backlog-add", "--title", "real work", "--reason", "r", "--value", "4", "--effort", "1")
        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(prep["non_goals"], ["No blockchain"])
        started = self.run_state("round-start", "--json")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(json.loads(started.stdout)["round"]["candidate_ids"], ["candidate-001"])

    def test_miner_generic_user_gap_multilang_and_ast(self):
        from autopilot import miner
        # Non-autopilot repo must NOT fire autopilot_state command gap.
        (self.repo / "README.md").write_text(
            "# WebApp\n\n`autopilot_state.py nonexistent`\n\n"
            "Run `npm run deploy` and `make release`.\n\n"
            "See [missing](./docs/missing-page.md).\n\n"
            "TODO: finish installation guide\n",
            encoding="utf-8",
        )
        (self.repo / "package.json").write_text('{"scripts":{"test":"echo ok"}}\n', encoding="utf-8")
        (self.repo / "Makefile").write_text("build:\n\techo build\n", encoding="utf-8")
        (self.repo / "app.js").write_text("try { f(); } catch (e) {}\n", encoding="utf-8")
        (self.repo / "svc.go").write_text("package main\nfunc f() { _ = err }\n", encoding="utf-8")
        # Python AST: mention `secret_helper` ONLY in a test comment/string!
        (self.repo / "lib.py").write_text("def secret_helper():\n    return 1\n", encoding="utf-8")
        tests_dir = self.repo / "tests"
        tests_dir.mkdir(exist_ok=True)
        (tests_dir / "test_lib.py").write_text("# covers secret_helper in comment only\nx = 'secret_helper'\n", encoding="utf-8")

        ug = [f["title"] for f in miner.scan_user_gap(str(self.repo))]
        self.assertFalse(any("nonexistent" in t for t in ug), ug)
        self.assertTrue(any("npm run deploy" in t for t in ug), ug)
        self.assertTrue(any("make release" in t for t in ug), ug)

        sw = [f["file"] for f in miner.scan_swallowed(str(self.repo))]
        self.assertIn("app.js", sw)
        self.assertIn("svc.go", sw)

        dd = [f["title"] for f in miner.scan_docs_drift(str(self.repo))]
        self.assertTrue(any("missing-page.md" in t for t in dd), dd)

        mk = [f["suggested_type"] for f in miner.scan_markers(str(self.repo)) if f["file"] == "README.md"]
        self.assertEqual(mk, ["docs"])

        tg = [f["title"] for f in miner.scan_test_gap(str(self.repo))]
        self.assertTrue(any("secret_helper" in t for t in tg), tg)


class AntiDriftGuardsTests(unittest.TestCase):
    """Permanent static guards against duplicate dict keys and doc-CLI drift."""

    def test_no_duplicate_dict_keys_in_package(self):
        pkg_dir = Path(autopilot.__file__).resolve().parent
        duplicates = []
        for path in sorted(pkg_dir.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Dict):
                    continue
                seen = set()
                for key in node.keys:
                    if isinstance(key, ast.Constant) and key.value is not None:
                        marker = (type(key.value), key.value)
                        if marker in seen:
                            duplicates.append("{}:{}: {}".format(path.name, node.lineno, key.value))
                        seen.add(marker)
        self.assertEqual(duplicates, [])

    def test_docs_cli_flags_exist_in_surface(self):
        from autopilot import surface as ap_surface
        repo_root = Path(__file__).resolve().parent.parent
        docs = [repo_root / "SKILL.md"] + sorted((repo_root / "references").glob("*.md"))
        unknown = []
        for doc in docs:
            text = doc.read_text(encoding="utf-8")
            for match in re.finditer(r"autopilot_state\.py[ \t]+([a-z][a-z0-9-]*)([^\n`|]*)", text):
                cmd = match.group(1)
                if cmd not in ap_surface.CLI_SURFACE:
                    unknown.append("{}: unknown command {}".format(doc.name, cmd))
                    continue
                allowed = set(ap_surface.CLI_SURFACE[cmd])
                for flag in re.findall(r"--[a-z][a-z0-9-]*", match.group(2)):
                    if flag not in allowed and "--clear-" not in flag:
                        unknown.append("{}: {} {}".format(doc.name, cmd, flag))
            for match in re.finditer(r"\bconfig-set\s+(--[a-z][a-z0-9-]*)", text):
                flag = match.group(1)
                if flag not in ap_surface.CLI_SURFACE["config-set"]:
                    unknown.append("{}: config-set {}".format(doc.name, flag))
        self.assertEqual(unknown, [])

    def test_python38_syntax_floor(self):
        pkg_dir = Path(autopilot.__file__).resolve().parent
        bad = []
        for path in sorted(pkg_dir.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for pat in (r"\.removeprefix\(", r"\.removesuffix\("):
                if re.search(pat, text):
                    bad.append("{}: {}".format(path.name, pat))
            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if node.__class__.__name__ == "Match":
                    bad.append("{}:{}: match/case syntax".format(path.name, node.lineno))
        self.assertEqual(bad, [])


class ShuabaoFieldFixTests(RepoTest):
    """1.17.1 regressions traced directly to the Shuabao (node-web/game) field run."""

    def test_miner_ignores_nested_git_repo_gitexclude_and_minified_bundles(self):
        from autopilot import miner
        # Nested cloned repo (even if not in .gitignore — e.g. only .git/info/exclude).
        nested = self.repo / "vendored-tool"
        (nested / "scripts").mkdir(parents=True, exist_ok=True)
        (nested / ".git").mkdir(parents=True, exist_ok=True)
        (nested / "scripts" / "tool.py").write_text("def hidden_fn():\n    try:\n        pass\n    except Exception:\n        pass\n", encoding="utf-8")
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.write_text(exclude.read_text(encoding="utf-8") + "\nvendored-tool/\n", encoding="utf-8")

        # Universal generated/minified signals (no project-specific path hardcoding).
        gen = self.repo / "gen"
        gen.mkdir(parents=True, exist_ok=True)
        (gen / "index-DujIXjVl.js").write_text("// TODO: fake\n" + "a=1;" * 400 + "\n", encoding="utf-8")
        (gen / "schema.ts").write_text("// @generated DO NOT EDIT\nexport function genFn() { return 1; }\n", encoding="utf-8")
        (gen / "proto.pb.js").write_text("export function protoFn() { return 1; }\n", encoding="utf-8")

        # Project-local opt-out directory handled purely via mine_exclude.
        scratch = self.repo / "mockups"
        scratch.mkdir(parents=True, exist_ok=True)
        (scratch / "demo.ts").write_text("export function mockupFn() { return 0; }\n", encoding="utf-8")

        # Real TS source + test file.
        src = self.repo / "src"
        tests = src / "__tests__"
        tests.mkdir(parents=True, exist_ok=True)
        (src / "loot.ts").write_text(
            "export const MAX_ITEMS = 99;\n"
            "export const helperArrow = () => 2;\n"
            "export function untestedCalc() { return 42; }\n"
            "export function testedCalc() { return 1; }\n",
            encoding="utf-8",
        )
        (tests / "loot.test.ts").write_text("import { testedCalc } from '../loot'; testedCalc();\n", encoding="utf-8")

        # Commit dotfile + docs + lockfile + real source to verify hotspot skips non-code.
        (self.repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Demo\n", encoding="utf-8")
        (self.repo / "package-lock.json").write_text("{}\n", encoding="utf-8")
        self.git("add", "src/loot.ts", "src/__tests__/loot.test.ts", ".gitignore", "README.md", "package-lock.json", "mockups/demo.ts")
        self.git("commit", "-q", "-m", "add ts src")
        # Second commit so churn counts >= 2 trigger hotspot for real code (still skipping dotfiles/non-code).
        (src / "loot.ts").write_text(
            (src / "loot.ts").read_text(encoding="utf-8") + "// churn\n",
            encoding="utf-8",
        )
        (self.repo / ".gitignore").write_text("node_modules/\ndist/\n", encoding="utf-8")
        (self.repo / "README.md").write_text("# Demo v2\n", encoding="utf-8")
        (self.repo / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        self.git("add", "src/loot.ts", ".gitignore", "README.md", "package-lock.json")
        self.git("commit", "-q", "-m", "second churn commit")

        res = miner.mine_repo(self.repo, exclude_patterns=["mockups/"])
        all_files = [str(f.get("file") or "") for f in res["findings"]]
        self.assertFalse(any("vendored-tool" in p for p in all_files), all_files)
        self.assertFalse(any("index-DujIXjVl" in p for p in all_files), all_files)
        self.assertFalse(any("gen/schema.ts" in p for p in all_files), all_files)
        self.assertFalse(any("proto.pb.js" in p for p in all_files), all_files)
        self.assertFalse(any("mockups/demo.ts" in p for p in all_files), all_files)

        gap_titles = [f["title"] for f in res["findings"] if f["kind"] == "test-gap"]
        self.assertTrue(any("`untestedCalc`" in t for t in gap_titles), gap_titles)
        self.assertFalse(any("`testedCalc`" in t for t in gap_titles), gap_titles)
        self.assertFalse(any("`MAX_ITEMS`" in t for t in gap_titles), gap_titles)
        # export function must rank ahead of export const arrow helper.
        self.assertLess(
            next(i for i, t in enumerate(gap_titles) if "`untestedCalc`" in t),
            next(i for i, t in enumerate(gap_titles) if "`helperArrow`" in t),
            gap_titles,
        )

        # Hotspot must skip dotfiles and non-code files universally.
        hotspot_files = [f["file"] for f in res["findings"] if f["kind"] == "hotspot"]
        self.assertNotIn(".gitignore", hotspot_files)
        self.assertNotIn("README.md", hotspot_files)
        self.assertNotIn("package-lock.json", hotspot_files)
        self.assertIn("src/loot.ts", hotspot_files)

        # Without mine_exclude, mockups/demo.ts is visible (no hardcoded path).
        res_unfiltered = miner.mine_repo(self.repo, kinds=["test-gap"])
        self.assertTrue(
            any("`mockupFn`" in f["title"] for f in res_unfiltered["findings"]),
            res_unfiltered["findings"],
        )

    def test_miner_fair_diversify_and_config_set_mine_exclude(self):
        from autopilot import miner
        src = self.repo / "src"
        src.mkdir(parents=True, exist_ok=True)
        # One noisy file with 6 empty catches, plus a second file with 1.
        (src / "noisy.ts").write_text(
            "".join("try { f(); } catch (e) {}\n" for _ in range(6)),
            encoding="utf-8",
        )
        (src / "core.ts").write_text("try { g(); } catch (e) {}\n", encoding="utf-8")
        self.git("add", "src/noisy.ts", "src/core.ts")
        self.git("commit", "-q", "-m", "add swallowed files")

        # Per-kind limit of 3 must include BOTH files via round-robin diversification.
        got = miner.scan_swallowed(self.repo, limit=3)
        files = {f["file"] for f in got}
        self.assertEqual(files, {"src/noisy.ts", "src/core.ts"}, got)

        # config-set --mine-exclude / --clear-mine-exclude work and stay in sync.
        self.run_state("init")
        r = self.run_state("config-set", "--mine-exclude", "mockups/", "--mine-exclude", "*.gen.ts")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_json("config.json")["mine_exclude"], ["mockups/", "*.gen.ts"])
        # mine respects configured mine_exclude automatically.
        (self.repo / "mockups").mkdir(parents=True, exist_ok=True)
        (self.repo / "mockups" / "x.ts").write_text("try { h(); } catch (e) {}\n", encoding="utf-8")
        m = json.loads(self.run_state("mine", "--kind", "swallowed", "--json").stdout)
        self.assertFalse(any("mockups/x.ts" in (f.get("file") or "") for f in m["findings"]), m)
        c = self.run_state("config-set", "--clear-mine-exclude")
        self.assertEqual(c.returncode, 0, c.stderr)
        self.assertEqual(self.read_json("config.json")["mine_exclude"], [])

    def test_profile_detects_web_game_and_real_npm_scripts(self):
        from autopilot import profiles as ap_profiles
        (self.repo / "package.json").write_text(
            json.dumps({
                "dependencies": {"pixi.js": "^8.0.0", "react": "^19.0.0"},
                "scripts": {"verify": "vitest run", "typecheck": "tsc --noEmit"},
            }),
            encoding="utf-8",
        )
        resolved = ap_profiles.resolve_profile(self.repo, "auto")
        self.assertEqual(resolved["name"], "game-project")
        self.assertEqual(resolved["verify_hints"], ["npm run verify", "npm run typecheck"])

    def test_detect_agent_recognizes_antigravity(self):
        from autopilot import agent as ap_agent
        with mock.patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}, clear=False):
            os.environ.pop("AUTOPILOT_AGENT", None)
            detected, by = ap_agent.detect_agent(cwd=self.repo, home=self.tmp)
        self.assertEqual(detected, "antigravity")
        self.assertEqual(by, "env:ANTIGRAVITY_AGENT")

    def test_begin_round_inherits_title_reason_and_warns_prep_override(self):
        self.run_state("init", "--candidates-per-round", "1")
        self.run_state("backlog-add", "--title", "First A", "--reason", "reason A", "--value", "5", "--effort", "1", "--type", "bugfix")
        self.run_state("backlog-add", "--title", "Second B", "--reason", "reason B", "--value", "3", "--effort", "2", "--type", "feature")
        # Backlog-add always stamps origin explicitly now.
        b = self.read_json("backlog.json")
        self.assertEqual(b["candidates"][0]["origin"], "observed")

        prep = json.loads(self.run_state("round-prep").stdout)
        self.assertEqual(prep["recommended"], ["candidate-001"])
        # Override without --override-reason warns, and inherits title/reason automatically!
        res = self.run_state("begin-round", "--candidate-id", "candidate-002")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("ignores round-prep", res.stderr)
        cur = self.read_json("state.json")["current_round"]
        self.assertEqual(cur["title"], "Second B")
        self.assertEqual(cur["reason"], "reason B")
        # Unverified visual + high score warns.
        done = self.run_state("complete-round", "--summary", "ui tweaked", "--review-score", "4", "--unverified-visual")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--unverified-visual", done.stderr)
        self.assertTrue(self.read_json("state.json")["history"][-1]["unverified_visual"])

    def test_retro_reports_untagged_legacy_origin_honestly(self):
        self.run_state("init")
        b_path = self.repo / ".autopilot" / "backlog.json"
        b = {
            "next_id": 2,
            "candidates": [{"id": "candidate-001", "title": "legacy", "type": "bugfix", "value": 4, "effort": 1, "status": "completed"}],
        }
        b_path.write_text(json.dumps(b), encoding="utf-8")
        retro = self.run_state("retrospective", "--lang", "en").stdout
        self.assertIn("untagged", retro)
        self.assertNotIn("observed (mine/routine)（observed）：1", retro)

    def test_user_walk_warning_and_goal_met_seed_hint(self):
        self.run_state("init", "--goal", "Ship X")
        self.run_state("backlog-add", "--title", "fake", "--reason", "r", "--type", "docs", "--value", "3", "--effort", "1")
        op = self.run_state("begin-round", "--mode", "user-walk", "--candidate-id", "candidate-001")
        self.assertEqual(op.returncode, 0, op.stderr)
        self.assertIn("placeholder", op.stderr)
        done = self.run_state("complete-round", "--summary", "walked", "--outcome", "findings")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("[NEXT]", done.stderr)
        gm = self.run_state("goal-met", "--goal", "Ship X", "--round", "1")
        self.assertEqual(gm.returncode, 0, gm.stderr)
        self.assertIn("without --next-step", gm.stderr)

    def test_detect_python_prefers_38_plus_and_uses_resolved_path(self):
        from autopilot import agent as ap_agent
        seen = []

        def fake_which(name):
            return {"python": "C:/py36/python.exe", "python3": "C:/py313/python3.exe"}.get(name)

        def fake_run(argv, **kwargs):
            seen.append(argv[0])
            res = mock.Mock()
            res.returncode = 0
            res.stdout = b"Python 3.6.5\n" if "py36" in argv[0] else b"Python 3.13.12\n"
            res.stderr = b""
            return res

        with mock.patch("autopilot.agent.shutil.which", side_effect=fake_which), \
             mock.patch("autopilot.agent.subprocess.run", side_effect=fake_run):
            self.assertEqual(ap_agent.detect_python(), "python3")
        self.assertEqual(seen, ["C:/py36/python.exe", "C:/py313/python3.exe"])

    def test_killed_spike_excluded_from_retro_and_links_from_idea(self):
        self.run_state("init", "--max-rounds", "1")
        idea = json.loads(self.run_state("idea-add", "--title", "Try filter", "--json").stdout)["idea"]
        self.run_state(
            "backlog-add", "--title", "Spike filter", "--reason", "test",
            "--type", "perf", "--origin", "expansion", "--from-idea", idea["id"],
        )
        op = self.run_state("round-start", "--mode", "spike", "--candidate-id", "candidate-001")
        self.assertEqual(op.returncode, 0, op.stderr)
        done = self.run_state("complete-round", "--outcome", "kill", "--summary", "too weak", "--review-score", "3")
        self.assertEqual(done.returncode, 0, done.stderr)
        retro = self.run_state("retrospective", "--lang", "en").stdout
        self.assertNotIn("| perf | 1 |", retro)
        self.assertIn("kill=1", retro)
        ideas_data = json.loads(self.run_state("idea-list").stdout)["ideas"]
        self.assertEqual(len(ideas_data), 1)
        self.assertEqual(ideas_data[0]["status"], "killed")
        # Stopped check suppresses batch-size noise and returns selected_count=0.
        stopped = json.loads(self.run_state("check", "--brief").stdout)
        self.assertFalse(stopped["continue"])
        self.assertEqual(stopped["selected_count"], 0)
        # idea-resolve accepts --notes alias.
        reopen = self.run_state("idea-resolve", "--id", idea["id"], "--status", "open", "--notes", "re-check")
        self.assertEqual(reopen.returncode, 0, reopen.stderr)

    def test_review_signal_health_deduplicates_per_round(self):
        from autopilot import state as ap_state
        # 10 candidates across only 2 rounds must NOT trigger collapse (2 < 10 rounds).
        bl = {
            "next_id": 11,
            "candidates": [
                {"id": "c-{}".format(i), "title": "t", "type": "bugfix",
                 "status": "completed", "round": 1 if i <= 5 else 2, "review_score": 4}
                for i in range(1, 11)
            ],
        }
        health = ap_state.review_signal_health(bl)
        self.assertEqual(health["samples"], 2)
        self.assertFalse(health["collapsed"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
