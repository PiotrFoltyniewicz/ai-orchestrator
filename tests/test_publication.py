from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from orchestrator.config import load
from orchestrator.github import GitHub, GitHubError, LIFECYCLE
from orchestrator.github_git import push_issue
from orchestrator.github_writes import READY
from orchestrator.workspace import git
from test_github_app import settings


class Publication(unittest.IsolatedAsyncioTestCase):
    async def test_no_merge_approval_or_general_write_api(self):
        gh = GitHub.workflow(settings(), "main")
        gh.credentials.collaboration_token = Mock(return_value="unused")
        for method, route, body in (
            ("PUT", "/pulls/7/merge", {}),
            ("POST", "/pulls/7/reviews", dict(event="APPROVE", commit_id="a", body="x", comments=[])),
            ("POST", "/pulls", dict(head="ai/issue-5", base="main", draft=False, title="", body="")),
            ("PATCH", "/issues/3", dict(state="closed")),
            ("POST", "/git/refs", {}),
            ("POST", "/../labels", dict(name="ai:ready", color="ffffff")),
        ):
            with self.assertRaises(PermissionError):
                await gh.api.request(method, gh.root + route, body)
        with self.assertRaises(PermissionError):
            await gh.api.request("POST", "/graphql", {"query": READY + " mutation mergePullRequest",
                                                      "variables": {"pr": "x"}})
        gh.credentials.collaboration_token.assert_not_called()

    async def test_bootstrap_and_deduplicate_issue(self):
        gh = GitHub.workflow(settings(), "main")
        gh.credentials.login = "example[bot]"
        gh.credentials.collaboration_token = Mock(return_value="unused")
        gh.credentials.token = Mock(return_value="unused")
        with patch("orchestrator.github_writes.request_json", return_value=[]) as read, \
                patch("orchestrator.github_writes.exchange", return_value={"number": 7}) as send:
            await gh.ensure_labels()
            self.assertEqual(send.call_count, len(LIFECYCLE))
            await gh.create_issue("Task", "Body", key="stable")
            sent = send.call_args.args[3]
            read.return_value = [{**sent, "user": {"login": gh.bot}, "number": 7}]
            result = await gh.create_issue("Task", "Body", key="stable")
            self.assertEqual(result["number"], 7)
            self.assertEqual(send.call_count, len(LIFECYCLE) + 1)

    async def test_application_mode_still_protects_issue_branch_and_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            branch = "ai/issue-1"
            await git(root, "init", "-b", branch)
            await git(root, "-c", "user.name=Test", "-c", "user.email=fixture@example.invalid",
                      "commit", "--allow-empty", "-m", "test")
            sha = await git(root, "rev-parse", "HEAD")
            cfg = replace(load(Path("examples/project.yaml")), path=root,
                          github=replace(settings(), protection="application"))
            gh = GitHub(cfg.github, AsyncMock())
            gh.credentials.push_token = Mock(return_value="fixture")
            gh.inspect = AsyncMock(return_value={"protected": False, "base_sha": sha})
            with self.assertRaises(PermissionError):
                await push_issue(cfg, gh, root, "main", sha)
            with self.assertRaises(RuntimeError):
                await push_issue(cfg, gh, root, branch, sha, base="stale")
            gh.api.request.return_value = {"protected": True}
            with self.assertRaises(PermissionError):
                await push_issue(cfg, gh, root, branch, sha)
            gh.api.request.side_effect = [GitHubError(404), []]
            with patch("orchestrator.github_git._send") as send:
                await push_issue(cfg, gh, root, branch, sha)
                send.assert_awaited_once()
