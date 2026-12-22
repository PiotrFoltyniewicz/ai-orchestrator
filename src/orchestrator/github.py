"""Trusted GitHub boundary. Only the injected test transport handles writes today."""

import asyncio
import os
from typing import Protocol
from urllib.parse import quote, urlencode

from .config import GitHubSettings
from .github_auth import GitHubError, Installation, request_json


LIFECYCLE = {"ai:" + phase for phase in (
    "backlog", "needs-input", "ready", "in-progress", "review", "changes-requested",
    "human-review", "blocked", "done")}


class Credentials(Protocol):
    def token(self) -> str: ...

    async def verify(self, api: "Transport", settings: GitHubSettings) -> None: ...


class EnvironmentToken:
    def token(self) -> str:
        value = os.getenv("GITHUB_TOKEN", "").strip()
        if not value or any(c.isspace() for c in value):
            raise RuntimeError("Missing or invalid GITHUB_TOKEN")
        return value

    async def verify(self, api: "Transport", settings: GitHubSettings) -> None:
        user = await api.request("GET", "/user")
        if user["login"].lower() != settings.bot.lower():
            raise PermissionError("GitHub identity does not match configured bot")


def credentials_for(settings: GitHubSettings) -> Credentials:
    if settings.authentication == "app":
        return Installation(settings)
    if settings.authentication == "env":
        return EnvironmentToken()
    raise ValueError("Unsupported GitHub authentication method")


class Transport(Protocol):
    async def request(self, method: str, path: str, body: dict | None = None): ...


class ReadOnlyAPI:
    def __init__(self, credentials: Credentials):
        self.credentials = credentials

    async def request(self, method: str, path: str, body: dict | None = None):
        if method != "GET" or body is not None:
            raise PermissionError("Live GitHub writes are disabled")
        return await asyncio.to_thread(self._get, path)

    def _get(self, path: str):
        return request_json(self.credentials.token(), path)


class GitHub:
    def __init__(self, settings: GitHubSettings, transport: Transport | None = None):
        self.settings = settings
        self.credentials = credentials_for(settings)
        self.api = transport or ReadOnlyAPI(self.credentials)
        self.root = f"/repos/{settings.repository}"

    async def verify_identity(self):
        await self.credentials.verify(self.api, self.settings)

    @property
    def bot(self) -> str:
        if isinstance(self.credentials, Installation):
            if not self.credentials.login:
                raise RuntimeError("GitHub App identity has not been verified")
            return self.credentials.login
        return self.settings.bot

    async def inspect(self, branch: str) -> dict:
        await self.verify_identity()
        repo = await self.api.request("GET", self.root)
        if repo["full_name"].lower() != self.settings.repository.lower():
            raise RuntimeError("Unexpected GitHub repository")
        path = self.root + "/branches/" + quote(branch, safe="")
        metadata = await self.api.request("GET", path)
        try:
            rules = await self.api.request("GET", path + "/protection")
            review = rules.get("required_pull_request_reviews") or {}
            required = review.get("required_approving_review_count", 0)
            dismiss = review.get("dismiss_stale_reviews", False)
        except GitHubError as error:
            if error.status not in (403, 404):
                raise
            required = None
            dismiss = None
        app = self.credentials.info if isinstance(self.credentials, Installation) else None
        reviewers = {}
        if self.settings.review_policy == "repository_write":
            for login in self.settings.authorized_reviewers:
                reviewers[login] = await self.repository_role(login)
        return {"bot": self.bot, "app": app, "issues_enabled": repo["has_issues"],
                "reviewer_roles": reviewers,
                "permissions": app["permissions"] if app else repo.get("permissions"),
                "protected": metadata["protected"], "required_approvals": required,
                "dismiss_stale_reviews": dismiss,
                "write_capabilities_verified": False}

    async def pages(self, path: str, **filters):
        for page in range(1, 101):
            query = urlencode(dict(filters, per_page=100, page=page))
            rows = await self.api.request("GET", f"{self.root}{path}?{query}")
            yield rows
            if len(rows) < 100:
                return
        raise RuntimeError("GitHub pagination limit exceeded")

    async def issues(self) -> list[dict]:
        return [issue async for page in self.pages("/issues", state="open", labels="ai:ready")
                for issue in page if "pull_request" not in issue and issue["state"] == "open"
                and [l["name"] for l in issue["labels"] if l["name"] in LIFECYCLE]
                == ["ai:ready"]]

    async def transition(self, number: int, phase: str, *, planned_issue: dict | None = None):
        label = "ai:" + phase
        if label not in LIFECYCLE:
            raise ValueError("Invalid lifecycle label")
        path = f"{self.root}/issues/{number}"
        current = await self.api.request("GET", path)
        if planned_issue is not None:
            lifecycle = [item["name"] for item in current["labels"] if item["name"] in LIFECYCLE]
            if (lifecycle != ["ai:ready"] or current["state"] != "open"
                    or any(current[k] != planned_issue[k] for k in ("number", "title", "body"))):
                raise RuntimeError("Issue changed during planning")
        labels = [item["name"] for item in current["labels"] if item["name"] not in LIFECYCLE]
        await self.api.request("PATCH", path, {"labels": labels + [label]})

    async def questions(self, issue: dict, questions: list[str]):
        await self.transition(issue["number"], "needs-input")
        path = f"{self.root}/issues/{issue['number']}"
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
        await self.api.request("POST", path + "/comments", {"body": body})

    async def exhausted(self, number: int):
        await self.transition(number, "blocked")
        await self.api.request("POST", f"{self.root}/issues/{number}/comments", {
            "body": "Automatic correction limit reached. Human intervention is required."})

    async def draft(self, issue: int, branch: str, base: str, body: str) -> dict:
        matches = [pr async for page in self.pages("/pulls", state="all", base=base,
                   head=f"{self.settings.owner}:{branch}") for pr in page]
        if len(matches) > 1:
            raise RuntimeError("Ambiguous PR history")
        if matches:
            return matches[0]
        return await self.api.request("POST", self.root + "/pulls", {
            "head": branch, "base": base, "draft": True, "title": f"Implement #{issue}",
            "body": f"Closes #{issue}\n\n{body}"})

    async def pull(self, number: int) -> dict:
        return await self.api.request("GET", f"{self.root}/pulls/{number}")

    async def publish(self, number: int, sha: str, summary: str, comments: list[dict]):
        path = f"{self.root}/pulls/{number}/reviews"
        body = f"Advisory AI review of {sha}\n\n{summary}"
        try:
            await self.api.request("POST", path, {
                "event": "COMMENT", "commit_id": sha, "body": body, "comments": comments})
        except GitHubError as error:
            if error.status not in (403, 422):
                raise
            for c in comments:
                body += f"\n- {c['path']}:{c['line']} {c['body']}"
            await self.api.request("POST", f"{self.root}/issues/{number}/comments", {"body": body})

    async def request_human(self, pr: dict):
        query = """mutation($pr: ID!) {
          markPullRequestReadyForReview(input: {pullRequestId: $pr}) {
            pullRequest { isDraft headRefOid }
          }
        }"""
        result = await self.api.request("POST", "/graphql", {
            "query": query, "variables": {"pr": pr["node_id"]}})
        if result.get("errors"):
            raise RuntimeError("PR promotion failed")
        updated = result["data"]["markPullRequestReadyForReview"]["pullRequest"]
        if updated["isDraft"] is not False or updated["headRefOid"] != pr["head"]["sha"]:
            raise RuntimeError("PR changed during promotion")
        await self.api.request("POST", f"{self.root}/pulls/{pr['number']}/requested_reviewers",
                               {"reviewers": list(self.settings.authorized_reviewers)})

    async def repository_role(self, login: str, user_id: int | None = None) -> str:
        path = f"{self.root}/collaborators/{quote(login, safe='')}/permission"
        try:
            response = await self.api.request("GET", path)
        except GitHubError as error:
            if error.status == 404:
                return "none"
            raise
        user = response.get("user") or {}
        if (user.get("type") != "User" or user.get("login", "").lower() != login.lower()
                or (user_id is not None and user.get("id") != user_id)):
            return "none"
        # GitHub maps Maintain to Write and Triage to Read in the permission field.
        permission = response.get("permission", "none")
        if permission == "write" and response.get("role_name") == "maintain":
            return "maintain"
        return permission

    async def human(self, actor: dict) -> bool:
        login = actor.get("login", "").lower()
        if actor.get("type") != "User" or not login or login == self.bot.lower():
            return False
        if self.settings.review_policy == "listed":
            return login in self.settings.authorized_reviewers
        if type(actor.get("id")) is not int:
            return False
        return await self.repository_role(login, actor["id"]) in ("write", "maintain", "admin")

    async def human_merge(self, pr: dict, reviewed: str) -> bool:
        if (pr["merged"] is not True or pr["head"]["sha"] != reviewed
                or not await self.human(pr.get("merged_by") or {})):
            return False
        decisions = {}
        async for page in self.pages(f"/pulls/{pr['number']}/reviews"):
            for review in page:
                actor = review.get("user") or {}
                if (actor.get("login") and review["commit_id"] == reviewed
                        and review["state"] in ("APPROVED", "DISMISSED", "CHANGES_REQUESTED")):
                    decisions[actor["login"].lower()] = actor, review["state"]
        approved = False
        for login, (actor, decision) in decisions.items():
            if decision == "DISMISSED" or login == pr["user"]["login"].lower():
                continue
            if await self.human(actor):
                if decision == "CHANGES_REQUESTED":
                    return False
                approved = True
        return approved
