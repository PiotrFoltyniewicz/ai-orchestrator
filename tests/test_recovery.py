import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from graphlib import CycleError
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.config import load
from orchestrator.github import GitHub
from orchestrator.leases import lease, recover
from orchestrator.planning import ordered_tasks, plan_feature
from orchestrator.providers.base import Paused, Result
from orchestrator.queue import cycle
from orchestrator.scheduler import Scheduler
from orchestrator.state import State
from orchestrator.workflow import refresh_review
from orchestrator.workspace import git
from test_flow import MockAPI, FakeProvider, actor, issue


def task(path="a.py", deps=None):
    spec = dict.fromkeys(("objective", "scope", "non_goals", "context", "constraints",
                          "acceptance", "deliverables", "complexity", "validation"), "defined")
    return dict(spec, title="Task", paths=[path], status="complete", questions=[],
                dependencies=deps or [])


class Recovery(unittest.IsolatedAsyncioTestCase):
    async def test_changed_authorized_head_returns_to_draft_for_review(self):
        source = self.cfg.path
        source.mkdir()
        await git(source, "init", "-b", "main")
        await git(source, "config", "user.name", "Test")
        await git(source, "config", "user.email", "test@example.invalid")
        await git(source, "commit", "--allow-empty", "-m", "base")
        base = await git(source, "rev-parse", "HEAD")
        await git(source, "switch", "-c", "incoming")
        (source / "a.py").write_text("x = 1\n")
        await git(source, "add", "a.py")
        await git(source, "commit", "-m", "new head")
        head = await git(source, "rev-parse", "HEAD")
        await git(source, "switch", "main")
        gh = GitHub(self.cfg.github, MockAPI(self.cfg.github))
        gh.pull = AsyncMock(return_value={
            "number": 7, "state": "open", "draft": False, "user": actor(gh.bot),
            "base": {"sha": base, "ref": "main"}, "head": {
                "sha": head, "ref": "ai/issue-1", "repo": {"full_name": gh.settings.repository}}})
        gh.set_draft = AsyncMock()
        flow = Scheduler(self.cfg, self.state, gh, {}, self.root / "trees", AsyncMock())
        flow.selected = ("a.py",)
        self.state.claim(1, flow.selected)
        self.state.record(1, "review-required", reviewed="old")
        with patch("orchestrator.workflow.fetch_branch"):
            await refresh_review(flow, 1, {"pr": 7}, base)
        gh.set_draft.assert_awaited_once_with(gh.pull.return_value, True)
        self.assertIsNone(self.state.task(1)["reviewed"])
        self.assertEqual(self.state.checkpoint(1)["head"], head)
        self.assertEqual(self.state.checkpoint(1)["step"], "review")
        self.assertEqual(await git(flow.worktrees / "issue-1", "rev-parse", "HEAD"), head)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = self.root / "project.db"
        self.cfg = replace(load(Path("examples/project.yaml")), path=self.root / "target")
        self.state = State(self.db, self.cfg.github.repository)
        self.addCleanup(self.state.db.close)

    def test_graph_validation(self):
        paths = ("a.py", "b.py")
        self.assertEqual(ordered_tasks([task(deps=[2]), task("b.py")], paths, False), (2, 1))
        with self.assertRaises(CycleError):
            ordered_tasks([task(deps=[2]), task("b.py", [1])], paths, False)
        for invalid in [task(deps=[2]), task("forbidden"), task(deps=[True]),
                        dict(task(), questions=["Missing?"])]:
            with self.assertRaises(ValueError):
                ordered_tasks([invalid], paths, False)
        self.state.enqueue(1, paths, {"spec": task(deps=[2])})
        with self.assertRaises(ValueError):
            self.state.check_dependencies(2, [1])

    async def test_planner_rewrites_dependencies_and_enrolls_children(self):
        gh = GitHub(self.cfg.github, MockAPI(self.cfg.github))
        gh.create_issue = AsyncMock(side_effect=lambda title, body, key: {
            "number": 20 + int(key[-1]), "body": body + "\n\nmarker", "state": "open"})
        flow = Scheduler(self.cfg, self.state, gh, {}, self.root / "trees", AsyncMock())
        flow.selected = ("a.py", "b.py")
        flow.invoke = AsyncMock(return_value=Result("id", {"status": "complete", "questions": [],
            "summary": "Overview", "tasks": [task(deps=[2]), task("b.py")]}))
        self.state.claim(1, flow.selected)
        await plan_feature(flow, issue(1), {"feature": True})
        self.assertEqual(self.state.task(1)["phase"], "planned")
        self.assertEqual(self.state.checkpoint(21)["required"], [22])
        self.assertEqual(self.state.files(21), ("a.py",))
        self.assertEqual(self.state.task(22)["phase"], "awaiting-ready")
        self.assertIn("#22", gh.create_issue.call_args.args[1])
        await plan_feature(flow, issue(1), self.state.checkpoint(1))
        self.assertEqual(gh.create_issue.await_count, 2)

    async def test_only_new_named_human_answers(self):
        api = AsyncMock()
        gh = GitHub(replace(self.cfg.github, decision_makers=("product",)), api)
        answer = dict(id=9, user=actor("Product"), body="/answer Yes")
        api.request.return_value = [dict(answer, id=6), dict(answer, user=actor("other")),
                                    dict(answer, user=dict(actor("product"), type="Bot")),
                                    dict(answer, body="just a comment"), answer]
        self.assertEqual(await gh.answers(2, 7), [{"id": 9, "login": "product", "answer": "Yes"}])
        self.assertEqual(await gh.answers(2, 9), [])

    async def test_change_request_requires_current_authorized_human_and_exact_head(self):
        api = AsyncMock()
        gh = GitHub(self.cfg.github, api)
        request = dict(id=14, user=actor(self.cfg.github.authorized_reviewers[0]), commit_id="new",
                       state="CHANGES_REQUESTED", body="Fix the wording")
        api.request.side_effect = [[dict(request, commit_id="old"), dict(request, user=actor("other")),
                                    request], [{"path": "a.py", "body": "See here"}]]
        self.assertEqual(await gh.human_changes(2, "new"),
                         [{"review": 14, "notes": ["Fix the wording", "a.py See here"]}])
        api.request.side_effect = [[request, dict(request, state="DISMISSED")]]
        self.assertEqual(await gh.human_changes(2, "new"), [])

    def test_atomic_overlaps_capacity_orphan_recovery_and_exclusive_preview(self):
        other = State(self.db, self.cfg.github.repository)
        self.addCleanup(other.db.close)
        with lease(self.db, 1):
            self.assertTrue(self.state.claim(1, ("src/A.py",), limit=2))
            self.assertFalse(other.claim(2, ("src/a.py",), limit=2))
            self.assertFalse(other.claim(2, ("src",), limit=2))
            self.assertTrue(other.claim(2, ("b.py",), limit=2))
            self.assertFalse(other.claim(3, ("c.py",), limit=2))
            with self.assertRaises(RuntimeError):
                other.claim_preview()
            recover(self.db, other)
            self.assertEqual(other.task(2)["phase"], "interrupted")
            self.assertEqual(other.task(1)["claimed"], 1)
        recover(self.db, other)
        self.assertEqual(other.task(1)["claimed"], 0)
        self.assertTrue(other.claim(1, ("src/A.py",), resume=True))
        self.assertEqual(other.task(1)["attempt"], 2)

    async def test_queue_concurrency_and_manual_pause(self):
        cfg = replace(self.cfg, execution=replace(self.cfg.execution, max_parallel_workers=2))
        for n in range(1, 5):
            self.state.enqueue(n, (f"file{n}",), {})
        running, peak = 0, 0

        async def run(cfg, db, n, files):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(.02)
            running -= 1

        with patch("orchestrator.queue.run_issue", side_effect=run):
            self.state.pause(True)
            self.assertEqual(await cycle(cfg, self.db), [])
            self.state.pause(False)
            self.assertEqual(len(await cycle(cfg, self.db)), 4)
            self.assertEqual(peak, 2)

    async def test_parallel_claims_use_separate_real_worktrees(self):
        cfg = replace(self.cfg, execution=replace(self.cfg.execution, max_parallel_workers=2))
        repo = cfg.path
        repo.mkdir()
        await git(repo, "init", "-b", "main")
        await git(repo, "-c", "user.name=Test", "-c", "user.email=fixture@example.invalid",
                  "commit", "--allow-empty", "-m", "baseline")
        base = await git(repo, "rev-parse", "HEAD")
        apis = {}
        workers = {}
        barrier = asyncio.Barrier(2)
        for n in (1, 2):
            self.state.enqueue(n, (f"file{n}.py",), {})
            api = MockAPI(cfg.github)
            api.base = base
            api.issues = [issue(n)]
            apis[n] = api

        class Worker(FakeProvider):
            async def execute(self, req):
                if req.role == "architect":
                    return await super().execute(req)
                self.calls.append(req)
                if req.writable:
                    async with asyncio.timeout(15):
                        await barrier.wait()
                    (req.workspace / self.filename).write_text("value = 1\n")
                    return Result("worker", dict(status="complete", summary="ok", limitations="none",
                                                questions=[]))
                assert self.filename in req.context["diff"]
                return Result("review", dict(verdict="satisfactory", summary="ok", findings=[]))

        @asynccontextmanager
        async def provider(local, paths):
            n = int(paths[0][4])
            workers[n] = Worker(apis[n])
            workers[n].filename = paths[0]
            yield workers[n]

        async def publish(local, gh, path, branch, head, *, base):
            gh.api.head = head

        githubs = [GitHub(cfg.github, apis[n]) for n in (1, 2)]
        with patch("orchestrator.workflow.GitHub.workflow", side_effect=githubs), \
                patch("orchestrator.workflow.preflight", return_value={"base_sha": base}), \
                patch("orchestrator.workflow.isolated_provider", provider), \
                patch("orchestrator.workflow.push_issue", publish):
            result = await cycle(cfg, self.db)
        self.assertEqual(result, [{"issue": n, "phase": "human-review"} for n in (1, 2)])
        self.assertNotEqual(workers[1].calls[1].workspace, workers[2].calls[1].workspace)
        self.assertNotEqual(apis[1].head, apis[2].head)
        self.assertEqual(await git(repo, "branch", "--list"), "* main")
        self.assertEqual(self.state.active_count(), 0)

    async def test_budget_accounts_for_second_worker(self):
        fake = FakeProvider(None)
        usage = await fake.usage()
        fake.usage = AsyncMock(return_value=replace(usage, windows=(replace(
            usage.windows[0], used_percent=73),)))
        flow = Scheduler(self.cfg, self.state, GitHub(self.cfg.github), {"codex": fake},
                         self.root / "trees", AsyncMock())
        self.state.claim(1, ("a",), limit=2)
        await flow.check(fake)
        self.state.claim(2, ("b",), limit=2)
        with self.assertRaises(Paused):
            await flow.check(fake)
