import asyncio
import copy
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

from orchestrator.budget import Usage, Window
from orchestrator.config import load, Validation
from orchestrator.github import GitHub, GitHubError
from orchestrator.providers.base import Result
from orchestrator.scheduler import Scheduler
from orchestrator.state import State
from orchestrator.workspace import git


def issue(number):
    return {"number": number, "state": "open", "title": f"Feature {number}", "body": "Requirements",
            "labels": [{"name": "ai:ready"}, {"name": "feature"}]}


def actor(login):
    return {"login": login, "type": "User"}


class MockAPI:
    def __init__(self, cfg):
        self.cfg = cfg
        self.issues = [issue(1)]
        self.calls = []
        self.pr = None
        self.reviews = []
        self.fallback = False

    async def request(self, method, path, body=None):
        path = urlsplit(path).path.removeprefix("/repos/" + self.cfg.repository)
        self.calls.append((method, path, body))
        if method == "GET":
            if path == "/user":
                return actor(self.cfg.bot)
            if path == "/issues":
                return copy.deepcopy(self.issues)
            if path.startswith("/issues/"):
                return next(i for i in self.issues if i["number"] == int(path.split("/")[-1]))
            if path == "/pulls":
                return [self.pr] if self.pr else []
            if path == "/pulls/9":
                return copy.deepcopy(self.pr)
            if path == "/pulls/9/reviews":
                return self.reviews
        if method == "PATCH" and path.startswith("/issues/"):
            item = next(i for i in self.issues if i["number"] == int(path.split("/")[-1]))
            item["labels"] = [{"name": label} for label in body["labels"]]
            return {}
        if method == "POST":
            if path.endswith("/comments") or path.endswith("/requested_reviewers"):
                return {}
            if path == "/pulls":
                assert body["draft"] and self.pr is None
                self.pr = {"number": 9, "node_id": "PR_node", "user": actor(self.cfg.bot),
                           "state": "open", "draft": True, "merged": False, "mergeable": True,
                           "head": {"ref": body["head"], "sha": self.head,
                                    "repo": {"full_name": self.cfg.repository}},
                           "base": {"ref": body["base"], "sha": self.base}}
                return self.pr
            if path == "/pulls/9/reviews":
                assert body["event"] == "COMMENT"
                assert body["commit_id"] == self.head
                if self.fallback:
                    raise GitHubError(403)
                return {}
            if path == "/graphql":
                assert "markPullRequestReadyForReview" in body["query"]
                self.pr["draft"] = False
                return {"data": {"markPullRequestReadyForReview": {
                    "pullRequest": {"isDraft": False, "headRefOid": self.head}}}}
        raise AssertionError((method, path))


class FakeProvider:
    def __init__(self, api):
        self.api = api
        self.calls = []
        self.quota_reads = 0
        self.corrections = 0
        self.dependencies = {}
        self.missing = set()
        self.worker_question = False
        self.change_head = False
        self.unknown = False

    async def usage(self):
        self.quota_reads += 1
        if self.unknown:
            return None
        return Usage(time.time(), (Window("short", 10, 300, int(time.time()) + 500),), True)

    async def execute(self, req):
        self.calls.append(req)
        assert req.writable == (req.role == "developer")
        if req.role == "architect":
            n = int(req.context["title"].split()[-1])
            output = dict.fromkeys(("objective", "scope", "non_goals", "context", "constraints",
                                    "acceptance", "deliverables", "complexity", "validation"), "defined")
            output.update(status="complete", dependencies=self.dependencies.get(n, []),
                          questions=["Which ability?"] if n in self.missing else [])
        elif req.role == "developer":
            (req.workspace / "feature.txt").write_text(f"version {len(self.calls)}\n")
            output = {"status": "complete", "summary": "Added feature", "limitations": "None",
                      "questions": ["What balance?"] if self.worker_question else []}
        else:
            assert self.api.pr["draft"] and self.api.head == req.context["head"]
            assert "feature.txt" in req.context["diff"]
            if self.change_head:
                self.api.pr["head"]["sha"] = "unexpected"
            output = {"verdict": "satisfactory", "summary": "Reviewed", "findings": []}
            if self.corrections:
                self.corrections -= 1
                output.update(verdict="changes_requested", findings=[{
                    "severity": "high", "path": "feature.txt", "line": 1,
                    "explanation": "Incomplete", "correction": "Update this line"}])
        return Result(str(len(self.calls)), output)


class Flow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        target = self.root / "target"
        target.mkdir()
        self.cfg = replace(load(Path("examples/project.yaml")), path=target)
        self.api = MockAPI(self.cfg.github)
        self.provider = FakeProvider(self.api)
        await git(target, "init", "-b", self.cfg.base_branch)
        await git(target, "config", "user.email", "fixture@example.invalid")
        await git(target, "config", "user.name", "Fixture")
        await git(target, "commit", "--allow-empty", "-m", "baseline")
        self.api.base = await git(target, "rev-parse", "HEAD")
        self.remote = self.root / "remote"
        self.remote.mkdir()
        await git(self.remote, "init", "--bare")
        self.restart()

    def restart(self):
        self.state = State(self.root / "state.db", self.cfg.github.repository)
        self.addCleanup(self.state.db.close)
        self.flow = Scheduler(self.cfg, self.state, GitHub(self.cfg.github, self.api),
                              {"codex": self.provider}, self.root / "trees", self.push)

    async def push(self, path, branch, head):
        self.assertRegex(branch, r"^ai/issue-\d+$")
        await git(path, "push", str(self.remote), f"{head}:refs/heads/{branch}")
        self.api.head = await git(self.remote, "rev-parse", branch)
        if self.api.pr:
            self.api.pr["head"]["sha"] = self.api.head

    async def test_complete_cycle_with_correction_restart_and_human_merge(self):
        self.provider.corrections = 1
        self.api.issues.extend([{**issue(2), "pull_request": {}}, {**issue(3), "state": "closed"}])
        await self.flow.once()
        self.assertEqual(self.state.task(1)["phase"], "human-review")
        self.assertEqual([r.role for r in self.provider.calls],
                         ["architect", "developer", "reviewer", "developer", "reviewer"])
        self.assertEqual(self.provider.quota_reads, 5)
        self.assertEqual(await git(self.cfg.path, "status", "--porcelain"), "")
        posts = [(p, b) for m, p, b in self.api.calls if m == "POST"]
        self.assertEqual([p for p, _ in posts], ["/pulls", "/pulls/9/reviews",
                         "/pulls/9/reviews", "/graphql", "/pulls/9/requested_reviewers"])
        self.assertIn("Tests skipped", posts[0][1]["body"])
        self.assertNotEqual(posts[1][1]["commit_id"], posts[2][1]["commit_id"])
        self.assertEqual(posts[1][1]["comments"][0]["line"], 1)
        self.restart()
        await self.flow.once()
        self.assertEqual(len(self.provider.calls), 5)
        reviewer = actor(self.cfg.github.authorized_reviewers[0].upper())
        self.api.pr.update(merged=True, merged_by=reviewer)
        self.api.reviews = [{"user": reviewer, "commit_id": "old", "state": "APPROVED"},
                            {"user": actor(self.cfg.github.bot), "commit_id": self.api.head,
                             "state": "APPROVED"}]
        await self.flow.observe(1)
        self.assertEqual(self.state.task(1)["phase"], "human-review")
        self.api.reviews.append({"user": reviewer, "commit_id": self.api.head, "state": "APPROVED"})
        await self.flow.observe(1)
        self.assertEqual(self.state.task(1)["phase"], "done")

    async def test_requirements_gate_and_independent_issue(self):
        self.provider.missing = {1}
        self.provider.dependencies = {2: [1]}
        self.api.issues.extend([issue(2), issue(3)])
        await self.flow.once()
        self.assertEqual([s["phase"] for s in self.state.status()],
                         ["needs-input", "waiting", "human-review"])
        self.assertEqual(self.api.pr["head"]["ref"], "ai/issue-3")
        self.assertIn(("PATCH", "/issues/1", {"labels": ["feature", "ai:needs-input"]}), self.api.calls)
        self.assertIn(("POST", "/issues/1/comments", {"body": "1. Which ability?"}), self.api.calls)
        self.assertFalse(self.state.claim(1))

    async def test_worker_questions_preserve_work(self):
        self.provider.worker_question = True
        await self.flow.once()
        self.assertEqual(self.state.task(1)["phase"], "needs-input")
        self.assertTrue((self.root / "trees/issue-1/feature.txt").exists())
        self.assertIsNone(self.api.pr)

    async def test_issue_changed_after_planning_stops_before_worker(self):
        original = self.provider.execute

        async def change_issue(request):
            output = await original(request)
            self.api.issues[0]["body"] = "New requirements"
            return output

        self.provider.execute = change_issue
        with self.assertRaisesRegex(RuntimeError, "changed during planning"):
            await self.flow.once()
        self.assertEqual([r.role for r in self.provider.calls], ["architect"])
        self.assertFalse((self.root / "trees").exists())

    async def test_review_race(self):
        self.provider.change_head = True
        with self.assertRaises(RuntimeError):
            await self.flow.once()
        self.assertTrue(self.api.pr["draft"])
        self.assertFalse(any(path.endswith("/reviews") for _, path, _ in self.api.calls))

    async def test_pause_unknown_resume_fallback_and_new_head(self):
        self.state.pause(True)
        self.restart()
        await self.flow.once()
        self.assertEqual(self.api.calls, [])
        self.state.pause(False)
        self.provider.unknown = True
        await self.flow.once()
        self.assertEqual(self.provider.calls, [])
        self.assertEqual(self.state.task(1)["phase"], "budget")
        self.provider.unknown = False
        self.api.fallback = True
        await self.flow.once()
        self.assertTrue(any(path == "/issues/9/comments" for _, path, _ in self.api.calls))
        self.api.pr["head"]["sha"] = "different"
        await self.flow.observe(1)
        self.assertIsNone(self.state.task(1)["reviewed"])
        self.assertEqual(self.state.task(1)["phase"], "review-required")

    async def test_validation_opt_in_and_correction_limit(self):
        policy = Validation(run_tests=True, commands=[["lint"]])
        self.flow.config = replace(self.cfg, validation=policy, execution=replace(
            self.cfg.execution, max_review_correction_rounds=0))
        self.flow.validate = AsyncMock(return_value="Lint and tests passed")
        self.provider.corrections = 1
        await self.flow.once()
        self.flow.validate.assert_awaited_once()
        self.assertTrue(self.api.pr["draft"])
        self.assertEqual(self.state.task(1)["phase"], "blocked")

    async def test_quota_loss_interrupts_running_provider(self):
        self.flow.config = replace(self.cfg, execution=replace(self.cfg.execution, poll_seconds=1))
        stopped = asyncio.Event()

        async def running(req):
            self.provider.unknown = True
            try:
                await asyncio.sleep(10)
            finally:
                stopped.set()

        self.provider.execute = running
        await self.flow.once()
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.state.task(1)["phase"], "budget")
