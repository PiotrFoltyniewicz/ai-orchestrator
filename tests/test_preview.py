from contextlib import asynccontextmanager
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.budget import Usage, Window
from orchestrator.config import load
from orchestrator.edits import apply_edits, paths_for_run
from orchestrator.preview import preview
from orchestrator.providers.codex import CodexProvider
from orchestrator.workspace import git
from test_recovery import task


class Preview(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        repo = root / "repo"
        repo.mkdir()
        self.db = root / "local.db"
        self.cfg = replace(load(Path("examples/project.yaml")), path=repo)
        await git(repo, "init", "-b", "main")
        for path, text in [("a.py", "x = 0\n"), ("AGENTS.md", "Project notes\n"),
                           ("other", "private fixture\n")]:
            (repo / path).write_bytes(text.encode())
        await git(repo, "add", ".")
        await git(repo, "-c", "user.name=Test", "-c", "user.email=fixture@example.invalid",
                  "commit", "-m", "baseline")
        self.rpc = AsyncMock()
        self.rpc.usage.return_value = Usage(time.time(), (Window("quota", 1, 60, int(time.time()) + 600),), True)
        agent = self.cfg.agents["architect"]
        session = dict(modelProvider="openai", isolatedDynamicTools=True, instructionSources=[],
                       model=agent.model, approvalPolicy="never", sandbox={"type": "readOnly"})
        self.rpc.call.side_effect = [dict(session, thread={"id": n}) for n in ("A", "B")]
        spec = task()
        del spec["paths"], spec["title"]
        worker = dict(status="complete", summary="Edited", limitations="No execution",
                      questions=[], files=[{"path": "a.py", "content": "x = 1\n"},
                                           {"path": "src/new.py", "content": "y = 2\n"}])
        self.rpc.turn.side_effect = [spec, worker]

        @asynccontextmanager
        async def fake(cfg, paths):
            catalog = [{"model": agent.model, "id": agent.model, "supportedReasoningEfforts":
                        [{"reasoningEffort": a.reasoning} for a in cfg.agents.values()]}]
            yield CodexProvider(self.rpc, catalog, paths, cfg.budget, 10)

        context = patch("orchestrator.preview.isolated_provider", fake)
        context.start()
        self.addCleanup(context.stop)

    async def test_real_git_snapshot_and_bounded_tool_free_edits(self):
        result = await preview(self.cfg, self.db, "Task", ["a.py", "src/new.py"])
        self.assertEqual(result["phase"], "preview")
        self.assertIn("+x = 1", result["diff"])
        self.assertIn("+y = 2", result["diff"])
        self.assertIn("skipped", result["summary"])
        self.assertEqual(await git(Path(result["worktree"]), "remote"), "")
        self.assertEqual(await git(self.cfg.path, "status", "--porcelain"), "")
        self.assertEqual([c.args[0] for c in self.rpc.turn.await_args_list], ["A", "B"])
        for call in self.rpc.call.await_args_list:
            self.assertTrue(call.kwargs["isolatedDynamicTools"])
            self.assertFalse(call.kwargs["allowProviderModelFallback"])
            self.assertEqual(call.kwargs["environments"], [])
            self.assertIn("Never push, approve, merge", call.kwargs["baseInstructions"])
        snapshot = json.loads(self.rpc.turn.await_args.args[3])
        self.assertEqual(snapshot["files"], {"a.py": "x = 0\n", "AGENTS.md": "Project notes\n",
                                             "src/new.py": None})
        self.assertFalse(snapshot["run_tests"])

    async def test_explicit_questions_prevent_planning_and_implementation(self):
        result = await preview(self.cfg, self.db, json.dumps(
            {"status": "needs-input", "questions": ["Which unit?"]}), ["a.py"])
        self.assertEqual(result["phase"], "needs-input")
        self.assertNotIn("worktree", result)
        self.rpc.turn.assert_not_awaited()

    async def test_telemetry_and_isolation_fail_closed(self):
        self.rpc.usage.return_value = None
        result = await preview(self.cfg, self.db, "Feature", ["a.py"])
        self.assertEqual(result["phase"], "budget")
        self.rpc.call.assert_not_awaited()
        self.rpc.usage.return_value = Usage(time.time(), (Window("quota", 1, 60, int(time.time()) + 600),), True)
        self.rpc.call.side_effect = [{"isolatedDynamicTools": False}]
        with self.assertRaisesRegex(RuntimeError, "isolated"):
            await preview(self.cfg, self.db, "Feature", ["a.py"])
        self.rpc.turn.assert_not_awaited()

    async def test_path_restrictions_and_edit_batch(self):
        for name in ("../outside", "a/.env", "credentials.txt", "tests/a.py", "NUL",
                     "orchestrator.yaml", "C:/file", "AGENTS.md", "docs/ARCHITECTURE.md"):
            with self.assertRaises(ValueError):
                paths_for_run([name], False)
        with self.assertRaises(ValueError):
            apply_edits(self.cfg.path, ("a.py",), {"a.py": "x = 0\n"},
                        [{"path": "a.py", "content": "change"}, {"path": "other", "content": "bad"}])
        self.assertEqual((self.cfg.path / "a.py").read_text(), "x = 0\n")
