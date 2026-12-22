import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from orchestrator.budget import Budget, Usage, Window
from orchestrator.config import GitHubSettings, Validation, load
from orchestrator.github import EnvironmentToken, GitHub, GitHubError, ReadOnlyAPI
from orchestrator.providers.codex import parse_limits
from orchestrator.requirements import dependencies, review
from orchestrator.state import State
from orchestrator.workspace import allowed_path


class Policy(unittest.TestCase):
    def test_budget_boundary_and_reset(self):
        def blocked(percent, now=1000, in_flight=0):
            usage = Usage(1000, (Window("a", 1, 5, 1200), Window("b", percent, 10, 1050)), True)
            return Budget().block_reason(usage, now=now, in_flight=in_flight)

        self.assertIsNone(blocked(74))
        self.assertIsNotNone(blocked(74, in_flight=1))
        self.assertIsNotNone(blocked(75))
        self.assertIsNotNone(blocked(5, now=1050))
        self.assertIsNotNone(blocked(-1))
        self.assertIsNotNone(blocked(True))
        self.assertIsNotNone(blocked(10, now=999))
        self.assertIsNotNone(Budget().block_reason(None))
        self.assertIsNotNone(Budget().block_reason(
            Usage(0, (Window("short", 0, 100, 200),), True), now=60))

    def test_codex_buckets_and_unknown_telemetry(self):
        primary = {"usedPercent": 0, "windowDurationMins": 60, "resetsAt": 2000}
        bucket = {"primary": primary, "secondary": None}
        data = {"rateLimits": bucket}

        def reason():
            return Budget().block_reason(parse_limits(data, 1000), now=1001)

        self.assertIsNotNone(reason())
        data["ordinaryUsageAllowed"] = True
        self.assertIsNone(reason())
        data["rateLimitsByLimitId"] = {"bucket": bucket, "other": {
            "primary": primary, "secondary": dict(primary, usedPercent=99)}}
        self.assertIsNotNone(reason())
        data["rateLimitsByLimitId"]["other"] = {}
        self.assertIsNotNone(reason())
        del data["rateLimitsByLimitId"]
        bucket["spendControlReached"] = True
        self.assertIsNotNone(reason())
        bucket["spendControlReached"] = False
        primary["resetsAt"] = None
        self.assertIsNotNone(reason())

    def test_config(self):
        cfg = load(Path("examples/project.yaml"))
        self.assertEqual(cfg.validation, Validation())
        self.assertEqual(cfg.budget, Budget())
        self.assertNotEqual(cfg.agents["architect"].reasoning, cfg.agents["developer"].reasoning)
        self.assertEqual(cfg.github.authentication, "env")
        self.assertFalse(Validation(generate_tests=True).run_tests)
        self.assertFalse(Validation(run_tests=True).generate_tests)
        with self.assertRaises(ValueError):
            Validation(run_tests="false")
        with self.assertRaises(ValueError):
            GitHubSettings("owner", "repo", "bot", ["BOT"])
        with self.assertRaises(ValueError):
            GitHubSettings("owner", "repo", "bot", ["user"], "app")
        with self.assertRaises(ValueError):
            GitHubSettings("owner", "../bad", "bot", ["user"])

    def test_paths_and_structured_outputs(self):
        for path in ("AGENTS.md", ".github/workflows/build.yml", "docs/ARCHITECTURE.md",
                     ".env", "credentials.json", "sub/secret.pem"):
            self.assertFalse(allowed_path(path, True))
        self.assertFalse(allowed_path("tests/test_feature.py", False))
        self.assertTrue(allowed_path("tests/test_feature.py", True))
        with self.assertRaises(ValueError):
            dependencies(1, {"status": "complete", "questions": ["unanswered"]})
        with self.assertRaises(ValueError):
            review({"verdict": "changes_requested", "summary": "bad", "findings": []})

    def test_atomic_claim_across_connections_and_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.db"
            first, second = State(path, "a/b"), State(path, "a/b")
            try:
                self.assertTrue(first.claim(3))
                self.assertFalse(second.claim(3))
                self.assertFalse(second.claim(4))
                first.record(3, "review", pr=5, head="abc")
                first.db.close()
                self.assertFalse(second.claim(3))
                self.assertEqual(second.task(3)["pr"], 5)
                with self.assertRaises(ValueError):
                    State(path, "c/d")
            finally:
                first.db.close()
                second.db.close()


class GitHubBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_token_resolution_no_writes_or_redirects(self):
        with patch.dict(os.environ, {}, clear=True):
            api = ReadOnlyAPI(EnvironmentToken())
            with self.assertRaises(RuntimeError):
                await api.request("GET", "/user")
            with self.assertRaises(PermissionError):
                await api.request("POST", "/graphql", {})
            os.environ["GITHUB_TOKEN"] = "mock-token"
            with patch("http.client.HTTPSConnection") as connection:
                response = io.BytesIO(b'{"login":"bot"}')
                response.status = 200
                connection.return_value.getresponse.return_value = response
                self.assertEqual(await api.request("GET", "/user"), {"login": "bot"})
                self.assertEqual(connection.call_args.args[0], "api.github.com")
                headers = connection.return_value.request.call_args.kwargs["headers"]
                self.assertEqual(headers["Authorization"], "Bearer mock-token")
                response.status = 302
                with self.assertRaises(GitHubError):
                    await api.request("GET", "/user")
                self.assertEqual(connection.return_value.request.call_count, 2)

    async def test_permissions_unknown_and_wrong_identity(self):
        settings = GitHubSettings("owner", "repo", "bot", ["human"])
        transport = AsyncMock()
        gh = GitHub(settings, transport)
        transport.request.side_effect = [
            {"login": "human"}, {"login": "BOT"},
            {"full_name": settings.repository, "has_issues": True, "permissions": {"push": True}},
            {"protected": True}, GitHubError(403)]
        with self.assertRaises(PermissionError):
            await gh.verify_identity()
        report = await gh.inspect("release/test")
        self.assertIsNone(report["required_approvals"])
        self.assertFalse(report["write_capabilities_verified"])
        self.assertTrue(report["protected"])
        self.assertIn("release%2Ftest", transport.request.call_args.args[1])
