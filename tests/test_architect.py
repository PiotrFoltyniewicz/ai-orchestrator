from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from orchestrator.architect import architect
from orchestrator.budget import Usage, Window
from orchestrator.config import load
from orchestrator.github import GitHub
from orchestrator.github_writes import WorkflowAPI
from orchestrator.providers.base import Result
from orchestrator.state import State
from test_flow import actor, issue
from test_github_app import permission, settings
from test_recovery import task


class ArchitectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.db = root / "project.db"
        self.cfg = replace(load(Path("examples/project.yaml")), path=root / "repo",
                           github=replace(settings(), decision_makers=("owner",)))
        self.worker = AsyncMock()
        self.worker.usage.return_value = Usage(time.time(), (
            Window("quota", 1, 60, int(time.time()) + 600),), True)

        @asynccontextmanager
        async def provider(*args):
            yield self.worker

        self.enterContext(patch("orchestrator.architect.isolated_provider", provider))
        self.gh = AsyncMock()
        self.workflow = self.enterContext(patch("orchestrator.architect.GitHub.workflow", return_value=self.gh))

    async def call(self, action, version="", **data):
        return await architect(self.cfg, self.db, action, dict(confirm=True, version=version, **data))

    async def test_discuss_preview_publish_and_wait(self):
        tasks = [dict(task("enemy.py", [2]), status="needs-input", questions=["How much HP?"]), task()]
        self.worker.execute.side_effect = [
            Result("first", {"reply": "What kind of enemy?"}),
            Result("second", {"reply": "What health should it have?"}),
            Result("draft", {"summary": "Plan", "tasks": tasks})]
        chat = await self.call("send", message="Private brainstorming")
        chat = await self.call("send", chat["version"], message="Ranged")
        self.assertEqual(len(chat["messages"]), 4)
        self.assertEqual((await self.call("history"))["messages"], chat["messages"])
        preview = await self.call("draft", chat["version"])
        self.assertEqual(preview["proposal"]["tasks"][0]["questions"], ["How much HP?"])
        self.assertEqual(self.worker.execute.await_args.args[0].agent, self.cfg.agents["architect"])
        self.assertEqual(self.worker.execute.await_args.args[0].context["conversation"], chat["messages"])
        self.assertFalse(any(c.args[0].writable for c in self.worker.execute.await_args_list))
        with self.assertRaises(ValueError):
            await self.call("publish", chat["version"], publish=self.cfg.github.repository)
        payload = dict(publish=self.cfg.github.repository, paths=[["enemy.py"], ["a.py"]])
        with self.assertRaises(ValueError):
            await self.call("publish", preview["version"], **dict(payload, paths=[[".env"], ["a.py"]]))
        self.workflow.assert_not_called()

        async def create(title, body, *, key, needs_input):
            self.assertNotIn("Private brainstorming", body)
            if needs_input:
                self.assertIn("How much HP?", body)
                self.assertIn("#10", body)
            return {"number": 11 if needs_input else 10, "body": body + "\n\nmarker", "state": "open"}

        self.gh.create_issue.side_effect = create
        self.gh.questions.return_value = 123
        result = await self.call("publish", preview["version"], **payload)
        self.assertEqual(result["published"], {"2": 10, "1": 11})
        with self.assertRaises(ValueError):
            await self.call("publish", result["version"], **payload)
        self.assertEqual(self.gh.create_issue.await_count, 2)
        state = State(self.db, self.cfg.github.repository)
        self.addCleanup(state.db.close)
        self.assertEqual([r["phase"] for r in state.status()], ["awaiting-ready", "needs-input"])
        self.assertEqual(state.checkpoint(11)["after"], 123)
        self.assertEqual(state.checkpoint(11)["required"], [10])
        self.assertEqual(state.active_count(), 0)
        self.assertEqual((await self.call("clear", result["version"]))["messages"], [])

    async def test_new_proposal_cannot_inherit_auto_accept(self):
        state = State(self.db, self.cfg.github.repository)
        self.addCleanup(state.db.close)
        state.save_chat(dict(version="old", messages=[{"role": "human", "text": "Draft it"}],
                             policies=["auto"], complete=True, published={"1": 10}))
        self.worker.execute.return_value = Result("new", {"summary": "New", "tasks": [
            dict(task(), merge_preference="auto")]})
        draft = await self.call("draft", "old")
        self.assertNotIn("policies", draft)
        self.assertEqual(draft["published"], {})
        self.workflow.assert_not_called()

    async def test_missing_quota_preserves_conversation_and_releases_worker(self):
        self.worker.usage.return_value = None
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            await self.call("send", message="Help me plan")
        self.worker.execute.assert_not_awaited()
        self.assertEqual((await self.call("history"))["messages"], [])
        state = State(self.db, self.cfg.github.repository)
        self.addCleanup(state.db.close)
        self.assertEqual(state.active_count(), 0)

    async def test_release_requires_latest_authorized_human_label(self):
        api = AsyncMock()
        gh = GitHub(self.cfg.github, api)
        gh.credentials.login = "automation[bot]"
        event = dict(id=1, event="labeled", actor=dict(actor("writer"), id=42),
                     label={"name": "ai:ready"})
        for role in ("write", "maintain", "admin", "read", "none"):
            api.request.side_effect = [[event], permission("writer", role)]
            self.assertEqual(bool(await gh.ready_by(issue(1))), role in ("write", "maintain", "admin"))
        for last in (dict(event, id=2, event="unlabeled"),
                     dict(event, id=2, actor=dict(event["actor"], type="Bot")),
                     dict(event, id=2, performed_via_github_app={"id": 5})):
            api.request.side_effect = [[last, event]]
            self.assertIsNone(await gh.ready_by(issue(1)))
        api.request.side_effect = [[]]
        self.assertIsNone(await gh.ready_by(issue(1)))
        with self.assertRaises(ValueError):
            await gh.transition(1, "ready")

    async def test_quiet_promotion_still_requires_human_merge(self):
        cfg = replace(self.cfg.github, request_reviews=False, authorized_reviewers=())
        api = AsyncMock()
        gh = GitHub(cfg, api)
        gh.set_draft = AsyncMock()
        pr = dict(draft=True, number=1, merged=False)
        await gh.request_human(pr)
        gh.set_draft.assert_awaited_once_with(pr, False)
        api.request.assert_not_awaited()
        self.assertFalse(await gh.human_merge(pr, "sha"))
        writer = WorkflowAPI(gh.credentials, "main")
        self.assertFalse(writer.allowed("POST", writer.root + "/pulls/1/requested_reviewers",
                                            {"reviewers": []}))
        self.assertFalse(writer.allowed("POST", writer.root + "/issues",
                         {"title": "test", "body": "test", "labels": ["ai:ready"]}))
