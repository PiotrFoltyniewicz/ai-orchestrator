import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from orchestrator.config import load
from orchestrator.github import GitHub, GitHubError
from orchestrator.scheduler import Scheduler
from orchestrator.state import State
from orchestrator.workspace import git
from test_flow import MockAPI, FakeProvider
from test_github_app import settings, actor, permission


class AutoAPI(MockAPI):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.issues[0]["labels"].append({"name": "ai:auto-accept"})
        self.merges = []
        self.ready_state = "clean"
        self.refuse = False
        self.crash = False
        self.revoked = False

    async def request(self, method, path, body=None):
        if method == "GET":
            if path == "/repos/" + self.cfg.repository:
                return {"allow_squash_merge": True}
            if "/events?" in path:
                return [dict(id=i, event="labeled", actor=actor("writer"), label={"name": label})
                        for i, label in enumerate(["ai:ready", "ai:auto-accept"], 1)]
            if "/permission" in path:
                return permission("writer", "write")
            if "/comments?" in path:
                return []
        answer = await super().request(method, path, body)
        if path == "/graphql" and self.revoked:
            self.issues[0]["labels"].append({"name": "ai:require-approval"})
        if method == "POST" and path.endswith("/pulls"):
            self.pr.update(mergeable_state=self.ready_state, labels=[], user={"login": "automation[bot]"})
        return answer

    async def merge_reviewed(self, pr, sha, method):
        assert self.pr["draft"] is False
        assert self.pr["head"]["sha"] == sha
        assert any(p.endswith("/reviews") and m == "POST" and b["commit_id"] == sha
                   for m, p, b in self.calls)
        self.merges.append((pr, sha, method))
        if self.refuse:
            raise GitHubError(405)
        self.pr.update(merged=True, state="closed", merged_by=dict(type="Bot", login="automation[bot]"))
        if self.crash:
            raise ConnectionError
        return {"merged": True}


class AutomaticMerge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        target = root / "target"
        target.mkdir()
        cfg = replace(load(Path("examples/project.yaml")), path=target, github=settings(allow_auto_accept=True))
        self.api = AutoAPI(cfg.github)
        self.gh = GitHub(cfg.github, self.api)
        self.gh.verify_identity = AsyncMock()
        self.gh.credentials.login = "automation[bot]"
        self.provider = FakeProvider(self.api)
        await git(target, "init", "-b", cfg.base_branch)
        await git(target, "config", "user.email", "fixture@example.invalid")
        await git(target, "config", "user.name", "Fixture")
        await git(target, "commit", "--allow-empty", "-m", "baseline")
        self.api.base = await git(target, "rev-parse", "HEAD")
        self.state = State(root / "state.db", cfg.github.repository)
        self.addCleanup(self.state.db.close)

        async def push(path, branch, head):
            self.api.head = head
            if self.api.pr:
                self.api.pr["head"]["sha"] = head

        self.flow = Scheduler(cfg, self.state, self.gh, {"codex": self.provider}, root / "trees", push)

    async def test_merge_after_correction_only_on_final_sha(self):
        self.provider.corrections = 1
        await self.flow.once()
        self.assertEqual(self.api.merges, [(9, self.state.task(1)["reviewed"], "squash")])
        self.assertEqual(self.state.task(1)["phase"], "done")
        self.assertFalse(any("requested_reviewers" in p for _, p, _ in self.api.calls))

    async def test_removed_permission_at_promotion_prevents_merge(self):
        self.api.revoked = True
        await self.flow.once()
        self.assertEqual(self.api.merges, [])
        self.assertEqual(self.state.task(1)["phase"], "human-review")

    async def test_github_protection_cannot_be_bypassed(self):
        self.api.refuse = True
        await self.flow.once()
        self.assertEqual(len(self.api.merges), 1)
        self.assertEqual(self.state.task(1)["phase"], "human-review")

    async def test_changed_head_never_merges(self):
        self.provider.change_head = True
        with self.assertRaisesRegex(RuntimeError, "changed head"):
            await self.flow.once()
        self.assertFalse(self.api.merges)

    async def test_unlabeled_default_and_checks(self):
        self.api.issues[0]["labels"].pop()
        await self.flow.once()
        self.assertFalse(self.api.merges)
        self.assertEqual(self.state.task(1)["phase"], "human-review")

    async def test_pending_mergeability_resumes_without_another_turn(self):
        self.api.ready_state = "unknown"
        await self.flow.once()
        self.assertEqual(self.state.task(1)["phase"], "waiting-checks")
        self.assertFalse(self.api.merges)
        self.api.pr["mergeable_state"] = "clean"
        self.state.claim(1, resume=True)
        await self.flow.run_issue(self.api.issues[0])
        self.assertEqual(self.state.task(1)["phase"], "done")
        self.assertEqual(len(self.provider.calls), 3)

    async def test_recover_lost_merge_response(self):
        self.api.crash = True
        with self.assertRaises(ConnectionError):
            await self.flow.once()
        self.assertTrue(await self.flow.reconcile_merge(1))
        self.assertEqual(self.state.task(1)["phase"], "done")
        self.assertEqual(len(self.api.merges), 1)

    async def test_no_grant_from_untrusted_bot_or_viewer(self):
        item = self.api.issues[0]
        api = AsyncMock()
        self.gh.api = api
        event = dict(id=1, event="labeled", actor=dict(type="Bot", login=self.gh.bot),
                     label={"name": "ai:auto-accept"})
        api.request.return_value = [event]
        self.assertIsNone(await self.gh.auto_grant(item, False))
        self.assertEqual(await self.gh.auto_grant(item, True), 1)
        api.request.side_effect = [[dict(event, actor=actor("reader"))], permission("reader", "read")]
        self.assertIsNone(await self.gh.auto_grant(item, True))

    async def test_dedicated_endpoint_needs_opt_in_and_exact_head(self):
        api = GitHub.workflow(settings(), "main").api
        with self.assertRaises(PermissionError):
            await api.merge_reviewed(3, "a" * 40, "merge")
        api = GitHub.workflow(settings(allow_auto_accept=True), "main").api
        api.app.push_token = Mock(return_value="fake")
        with patch("orchestrator.github_writes.exchange") as send:
            with self.assertRaises(PermissionError):
                await api.merge_reviewed(3, "", "merge")
            await api.merge_reviewed(3, "a" * 40, "merge")
            send.assert_called_once_with("fake", "PUT", "/repos/example/project/pulls/3/merge",
                                         {"sha": "a" * 40, "merge_method": "merge"}, "Merge reviewed PR")
