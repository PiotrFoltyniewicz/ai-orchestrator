import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from orchestrator.config import GitHubSettings, load
from orchestrator.github import GitHub, GitHubError, ReadOnlyAPI
from orchestrator.github_auth import Installation, request_json, sign_app
from orchestrator.github_git import push_issue
from orchestrator.workspace import git


def settings(**overrides):
    options = dict(owner="example", name="project", authorized_reviewers=("owner",),
                   review_policy="repository_write", authentication="app", app_id=123,
                   private_key_path=str(Path(tempfile.gettempdir()).resolve() / "example.pem"))
    return GitHubSettings(**{**options, **overrides})


def grant(token="fixture", expires=4600):
    return {"token": token, "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(),
            "permissions": {"metadata": "read", "contents": "read", "issues": "read",
                            "pull_requests": "read", "administration": "read"},
            "repositories": [{"full_name": "example/project"}]}


APP = {"id": 123, "client_id": "Iv1.example", "slug": "automation"}
INSTALL = {"id": 987, "app_id": 123, "account": {"login": "Example"},
           "permissions": {"metadata": "read", "contents": "write", "issues": "write",
                           "pull_requests": "write", "administration": "read"}}


class GitHubAppTests(unittest.IsolatedAsyncioTestCase):
    def test_signed_app_assertion_and_bad_key(self):
        with tempfile.TemporaryDirectory() as directory:
            pem = Path(directory).resolve() / "temporary.pem"
            cfg = settings(private_key_path=str(pem), client_id="Iv1.example")
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            pem.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()))
            claims = jwt.decode(sign_app(cfg), key.public_key(), algorithms=["RS256"])
            self.assertEqual(claims["iss"], "Iv1.example")
            self.assertEqual(claims["exp"] - claims["iat"], 600)
            pem.write_text("invalid-secret")
            with self.assertRaises(RuntimeError) as error:
                sign_app(cfg)
            self.assertNotIn("invalid-secret", str(error.exception))

    def test_config_and_token_endpoint_guards(self):
        self.assertEqual(settings(app_id=None, client_id="Iv1.example").authentication, "app")
        for invalid in [{"app_id": 0}, {"app_id": None}, {"bot": "unexpected"},
                        {"private_key_path": "-----BEGIN PRIVATE KEY-----"},
                        {"private_key_path": "relative.pem"}, {"review_policy": "anyone"}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                settings(**invalid)
        with self.assertRaises(PermissionError):
            request_json("token", "/repos/example/project/issues", grant={})

    @patch("orchestrator.github_auth.time.time", return_value=1000)
    @patch("orchestrator.github_auth.sign_app", return_value="jwt")
    @patch("orchestrator.github_auth.request_json")
    def test_scoped_token_and_early_refresh(self, http, sign, clock):
        http.side_effect = [APP, INSTALL, grant(), APP, INSTALL, grant("renewed", 8000)]
        auth = Installation(settings())
        self.assertEqual(auth.token(), "fixture")
        self.assertEqual(auth.token(), "fixture")
        self.assertEqual(sign.call_count, 1)
        self.assertEqual(auth.login, "automation[bot]")
        self.assertNotIn("fixture", json.dumps(auth.info))
        self.assertEqual(http.call_args_list[1].args[1], "/repos/example/project/installation")
        self.assertEqual(http.call_args.args[1], "/app/installations/987/access_tokens")
        self.assertEqual(http.call_args.kwargs["grant"], {
            "repositories": ["project"], "permissions": {"contents": "read", "issues": "read",
                                                        "pull_requests": "read", "administration": "read"}})
        clock.return_value = 4490
        self.assertEqual(auth.token(), "renewed")
        self.assertEqual(sign.call_count, 2)

    @patch("orchestrator.github_auth.time.time", return_value=1000)
    @patch("orchestrator.github_auth.sign_app", return_value="jwt")
    @patch("orchestrator.github_auth.request_json")
    def test_push_grant_is_separate_from_reads(self, http, sign, clock):
        http.side_effect = [APP, INSTALL, grant(), APP, INSTALL, dict(
            grant("push"), permissions={"metadata": "read", "contents": "write"})]
        auth = Installation(settings())
        self.assertEqual(auth.token(), "fixture")
        self.assertEqual(auth.push_token(), "push")
        self.assertEqual(http.call_args.kwargs["grant"], {
            "repositories": ["project"], "permissions": {"contents": "write"}})
        self.assertEqual(auth.token(), "fixture")

    @patch("orchestrator.github_auth.time.time", return_value=1000)
    @patch("orchestrator.github_auth.sign_app", return_value="jwt")
    @patch("orchestrator.github_auth.request_json")
    def test_rejects_mismatches_without_env_fallback(self, http, sign, clock):
        cases = [
            [dict(APP, id=321)],
            [APP, dict(INSTALL, app_id=321)],
            [APP, dict(INSTALL, suspended_at="yesterday")],
            [APP, dict(INSTALL, account={"login": "another"})],
            [APP, INSTALL, grant(expires=1001)],
            [APP, INSTALL, dict(grant(), repositories=[])],
            [APP, INSTALL, dict(grant(), permissions={"contents": "write"})],
        ]
        for sequence in cases:
            with self.subTest(sequence=sequence), self.assertRaises(RuntimeError):
                http.side_effect = sequence
                Installation(settings()).token()

    @patch("orchestrator.github_auth.time.time", return_value=1000)
    @patch("orchestrator.github_auth.sign_app", return_value="jwt")
    @patch("orchestrator.github_auth.request_json")
    async def test_inspection_uses_app_instead_of_personal_login(self, http, sign, clock):
        http.side_effect = [APP, INSTALL, grant()]
        transport = AsyncMock()
        transport.request.side_effect = [
            {"full_name": "example/project", "has_issues": True}, {"protected": False},
            GitHubError(404), permission("owner", "admin")]
        gh = GitHub(settings(), transport)
        result = await gh.inspect("main")
        self.assertEqual(result["app"]["missing_write_permissions"], [])
        self.assertEqual(result["reviewer_roles"], {"owner": "admin"})
        self.assertFalse(result["write_capabilities_verified"])
        self.assertNotIn("fixture", json.dumps(result))
        self.assertTrue(all(c.args[1].startswith("/repos/example/project")
                            for c in transport.request.call_args_list))
        with self.assertRaises(PermissionError):
            await ReadOnlyAPI(gh.credentials).request("POST", "/graphql", {})


def actor(login, uid=42):
    return {"login": login, "type": "User", "id": uid}


def permission(login, role, uid=42):
    return {"user": actor(login, uid), "permission": "write" if role == "maintain" else role,
            "role_name": role}


class HumanReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_authorize_current_repository_users_only(self):
        transport = AsyncMock()
        gh = GitHub(settings(), transport)
        gh.credentials.login = "automation[bot]"
        for role in ("write", "maintain", "admin", "read", "none"):
            transport.request.return_value = permission("other", role)
            self.assertEqual(await gh.human(actor("other")), role in {"write", "maintain", "admin"})
        transport.request.return_value = permission("owner", "admin", uid=43)
        self.assertFalse(await gh.human(actor("owner")))
        self.assertFalse(await gh.human(dict(actor("other"), type="Bot")))
        self.assertFalse(await gh.human(actor("automation[bot]")))
        transport.request.side_effect = GitHubError(404)
        self.assertFalse(await gh.human(actor("owner")))
        transport.request.side_effect = GitHubError(403)
        with self.assertRaises(GitHubError):
            await gh.human(actor("owner"))

    async def test_authorize_merger_and_approver_independently_for_same_head(self):
        transport = AsyncMock()
        gh = GitHub(settings(), transport)
        gh.credentials.login = "automation[bot]"
        pr = {"number": 2, "merged": True, "merged_by": actor("merger", 5),
              "head": {"sha": "abc"}, "user": actor(gh.credentials.login)}
        review = {"user": actor("other"), "state": "APPROVED", "commit_id": "abc"}
        for merger, reviewer, expected in (("admin", "write", True), ("maintain", "read", False),
                                           ("read", "write", False)):
            transport.request.side_effect = [permission("merger", merger, 5), [review],
                                             permission("other", reviewer)]
            self.assertEqual(await gh.human_merge(pr, "abc"), expected)
        transport.request.side_effect = [permission("merger", "admin", 5),
                                         [review, dict(review, state="DISMISSED")]]
        self.assertFalse(await gh.human_merge(pr, "abc"))
        self.assertFalse(await gh.human_merge(pr, "another"))


class PublishingTests(unittest.IsolatedAsyncioTestCase):
    async def test_collaboration_grant_cannot_write_contents(self):
        app = Installation(settings())
        token = grant()
        token["permissions"] = {"contents": "read", "issues": "write", "pull_requests": "write"}
        with patch("orchestrator.github_auth.sign_app", return_value="jwt"), \
                patch("orchestrator.github_auth.time.time", return_value=1000), \
                patch("orchestrator.github_auth.request_json", side_effect=[APP, INSTALL, token]) as http:
            self.assertEqual(app.collaboration_token(), token["token"])
            self.assertEqual(app.collaboration_token(), token["token"])
            self.assertEqual(http.call_count, 3)
            self.assertEqual(http.call_args.kwargs["grant"]["permissions"], token["permissions"])

    async def test_publisher_isolation_and_protection(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        source, remote = root / "source", root / "remote"
        source.mkdir()
        remote.mkdir()
        await git(remote, "init", "--bare")
        branch = "ai/issue-123"
        await git(source, "init", "-b", branch)
        await git(source, "-c", "user.name=fixture", "-c", "user.email=test@example.invalid",
                  "commit", "--allow-empty", "-m", "fixture")
        sha = await git(source, "rev-parse", "HEAD")
        cfg = replace(load(Path("examples/project.yaml")), path=source, github=settings())
        gh = GitHub(cfg.github, AsyncMock())
        gh.credentials.push_token = Mock(return_value="fixture-secret")
        gh.inspect = AsyncMock(return_value={"protected": False})
        for ref in (cfg.base_branch, "ai/issue-1:main", branch):
            with self.assertRaises(PermissionError):
                await push_issue(cfg, gh, source, ref, sha)
        gh.inspect.return_value = {"protected": True, "required_approvals": 1,
                                   "dismiss_stale_reviews": True}
        gh.api.request.return_value = {"protected": True}
        with self.assertRaises(PermissionError):
            await push_issue(cfg, gh, source, branch, sha)
        gh.credentials.push_token.assert_not_called()
        gh.api.request.side_effect = [GitHubError(404), []]
        create = asyncio.create_subprocess_exec

        async def offline(*args, **kwargs):
            if "push" in args:
                self.assertNotEqual(kwargs["cwd"], source)
                self.assertNotIn("fixture-secret", repr(args))
                self.assertIn("ORCHESTRATOR_GIT_AUTH", kwargs["env"])
                self.assertNotIn("GITHUB_TOKEN", kwargs["env"])
                self.assertEqual(args[-2], "https://github.com/example/project.git")
                args = (*args[:-2], str(remote), args[-1])
                kwargs["env"]["GIT_ALLOW_PROTOCOL"] = "file"
            return await create(*args, **kwargs)

        with patch("asyncio.create_subprocess_exec", side_effect=offline):
            await push_issue(cfg, gh, source, branch, sha)
        self.assertEqual(await git(remote, "rev-parse", branch), sha)
