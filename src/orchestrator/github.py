"""Trusted GitHub boundary. Read-only unless explicitly given a workflow transport."""

import asyncio
import hashlib
import os
from typing import Protocol
from urllib.parse import quote, urlencode

from .config import GitHubSettings
from .github_auth import GitHubError, Installation, request_json
from .github_writes import READY, REDRAFT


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

    @classmethod
    def workflow(cls, settings: GitHubSettings, branch: str):
        from .github_writes import WorkflowAPI
        github = cls(settings)
        if not isinstance(github.credentials, Installation):
            raise PermissionError("Live publication requires a GitHub App")
        github.api = WorkflowAPI(github.credentials, branch)
        return github

    async def ensure_labels(self):
        existing = {row["name"] async for page in self.pages("/labels") for row in page}
        policies = {"ai:auto-accept", "ai:require-approval"} if self.settings.allow_auto_accept else set()
        for label in sorted((LIFECYCLE | policies) - existing):
            await self.api.request("POST", self.root + "/labels",
                                   {"name": label, "color": "007c64"})

    async def create_issue(self, title: str, body: str, *, key: str, needs_input: bool = False,
                           policy: str | None = None) -> dict:
        marker = "<!-- orchestrator:" + hashlib.sha256(key.encode()).hexdigest() + " -->"
        matches = [item async for page in self.pages("/issues", state="all") for item in page
                   if "pull_request" not in item and item["user"]["login"].lower() == self.bot.lower()
                   and marker in (item["body"] or "")]
        if len(matches) > 1:
            raise RuntimeError("Ambiguous issue history")
        if matches:
            return matches[0]
        labels = ["ai:needs-input" if needs_input else "ai:backlog"]
        if policy:
            labels.append(policy)
        return await self.api.request("POST", self.root + "/issues", {
            "title": title, "body": body + "\n\n" + marker,
            "labels": labels})

    async def auto_grant(self, issue: dict, confirmed: bool) -> int | None:
        labels = {l["name"] for l in issue["labels"]}
        if (not self.settings.allow_auto_accept or issue["state"] != "open"
                or "ai:auto-accept" not in labels or
                labels & {"ai:require-approval", "ai:human-review", "ai:blocked", "ai:needs-input"}):
            return None
        events = [e async for page in self.pages(f"/issues/{issue['number']}/events") for e in page
                  if e.get("event") in ("labeled", "unlabeled")
                  and (e.get("label") or {}).get("name") == "ai:auto-accept"]
        if not events:
            return None
        latest = max(events, key=lambda e: e["id"])
        if latest["event"] != "labeled" or type(latest["id"]) is not int:
            return None
        actor = latest.get("actor") or {}
        login = actor.get("login", "").lower()
        if confirmed and actor.get("type") == "Bot" and login == self.bot.lower() and len(events) == 1:
            return latest["id"]
        if (actor.get("type") == "User" and login and login != self.bot.lower()
                and not latest.get("performed_via_github_app") and type(actor.get("id")) is int
                and await self.repository_role(login, actor["id"]) in ("write", "maintain", "admin")):
            return latest["id"]
        return None

    async def ready_by(self, issue: dict) -> str | None:
        """Only the human who applied the current ready label can release the issue."""
        labels = {l["name"] for l in issue["labels"] if l["name"] in LIFECYCLE}
        if (issue["state"] != "open" or "ai:ready" not in labels
                or labels - {"ai:ready", "ai:backlog"}):
            return None
        latest = None
        async for page in self.pages(f"/issues/{issue['number']}/events"):
            for event in page:
                if (event.get("event") in ("labeled", "unlabeled")
                        and (event.get("label") or {}).get("name") == "ai:ready"):
                    if not latest or event["id"] > latest["id"]:
                        latest = event
        if not latest or latest["event"] != "labeled" or latest.get("performed_via_github_app"):
            return None
        actor = latest.get("actor") or {}
        login = actor.get("login", "").lower()
        if actor.get("type") != "User" or not login or login == self.bot.lower():
            return None
        if self.settings.ready_policy == "decision_makers":
            return login if login in self.settings.decision_makers else None
        if type(actor.get("id")) is int and await self.repository_role(login, actor["id"]) in (
                "write", "maintain", "admin"):
            return login
        return None

    async def issue(self, number: int) -> dict:
        if type(number) is not int or number < 1:
            raise ValueError("Invalid issue number")
        item = await self.api.request("GET", f"{self.root}/issues/{number}")
        if "pull_request" in item or item["number"] != number:
            raise ValueError("Expected a GitHub issue")
        return item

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
                "visibility": repo.get("visibility"), "base_sha": metadata.get("commit", {}).get("sha"),
                "protection": self.settings.protection,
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
        if label not in LIFECYCLE or label == "ai:ready":
            raise ValueError("Invalid lifecycle label")
        path = f"{self.root}/issues/{number}"
        current = await self.api.request("GET", path)
        if planned_issue is not None:
            lifecycle = [item["name"] for item in current["labels"] if item["name"] in LIFECYCLE]
            if (set(lifecycle) not in ({"ai:ready"}, {"ai:ready", "ai:backlog"}) or current["state"] != "open"
                    or any(current[k] != planned_issue[k] for k in ("number", "title", "body"))):
                raise RuntimeError("Issue changed during planning")
        labels = [item["name"] for item in current["labels"] if item["name"] not in LIFECYCLE]
        await self.api.request("PATCH", path, {"labels": labels + [label]})

    async def questions(self, issue: dict, questions: list[str]):
        await self.transition(issue["number"], "needs-input")
        path = f"{self.root}/issues/{issue['number']}"
        body = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
        if isinstance(self.credentials, Installation):
            body += "\n\nA configured product decision maker can reply with `/answer` and the decisions."
            async for page in self.pages(f"/issues/{issue['number']}/comments"):
                for comment in reversed(page):
                    if comment["user"]["login"].lower() == self.bot.lower() and comment["body"] == body:
                        return comment["id"]
        result = await self.api.request("POST", path + "/comments", {"body": body})
        return result.get("id")

    async def answers(self, number: int, after: int) -> list[dict]:
        replies = []
        if type(after) is not int or not self.settings.decision_makers:
            return replies
        async for page in self.pages(f"/issues/{number}/comments"):
            for comment in page:
                user = comment.get("user") or {}
                login = user.get("login", "").lower()
                command, _, text = (comment.get("body") or "").replace("\n", " ", 1).partition(" ")
                if (comment["id"] > after and command == "/answer" and text.strip()
                        and user.get("type") == "User" and login != self.bot.lower()
                        and login in self.settings.decision_makers):
                    replies.append({"id": comment["id"], "login": login, "answer": text.strip()})
        return replies

    async def human_changes(self, number: int, sha: str) -> list[dict]:
        latest = {}
        async for page in self.pages(f"/pulls/{number}/reviews"):
            for item in page:
                if item.get("commit_id") == sha and item["state"] in (
                        "APPROVED", "DISMISSED", "CHANGES_REQUESTED"):
                    latest[item["user"]["login"].lower()] = item
        requests = []
        for item in latest.values():
            if item["state"] == "CHANGES_REQUESTED" and await self.human(item["user"]):
                notes = [item.get("body") or ""]
                async for page in self.pages(f"/pulls/{number}/reviews/{item['id']}/comments"):
                    notes.extend(f"{c['path']} {c['body']}" for c in page)
                requests.append({"review": item["id"], "notes": notes})
        return requests

    async def exhausted(self, number: int):
        await self.transition(number, "blocked")
        await self.comment_once(number, "Automatic correction limit reached. Human intervention is required.")

    async def comment_once(self, number: int, body: str):
        if isinstance(self.credentials, Installation):
            async for page in self.pages(f"/issues/{number}/comments"):
                if any(c["user"]["login"].lower() == self.bot.lower() and c["body"] == body
                       for c in page):
                    return
        await self.api.request("POST", f"{self.root}/issues/{number}/comments", {"body": body})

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
        if isinstance(self.credentials, Installation):
            for suffix in (f"/pulls/{number}/reviews", f"/issues/{number}/comments"):
                async for page in self.pages(suffix):
                    if any(item["user"]["login"].lower() == self.bot.lower()
                           and (item.get("body") or "").startswith(f"Advisory AI review of {sha}\n")
                           for item in page):
                        return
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
        if pr["draft"]:
            await self.set_draft(pr, False)
        elif "requested_reviewers" in pr:
            requested = {u["login"].lower() for u in pr["requested_reviewers"]}
            if requested.issuperset(self.settings.authorized_reviewers):
                return
        if not self.settings.request_reviews:
            return
        await self.api.request("POST", f"{self.root}/pulls/{pr['number']}/requested_reviewers",
                               {"reviewers": list(self.settings.authorized_reviewers)})

    async def set_draft(self, pr: dict, draft: bool):
        query = REDRAFT if draft else READY
        action = "convertPullRequestToDraft" if draft else "markPullRequestReadyForReview"
        result = await self.api.request("POST", "/graphql", {
            "query": query, "variables": {"pr": pr["node_id"]}})
        if result.get("errors"):
            raise RuntimeError("PR promotion failed")
        updated = result["data"][action]["pullRequest"]
        if updated["isDraft"] is not draft or updated["headRefOid"] != pr["head"]["sha"]:
            raise RuntimeError("PR changed during promotion")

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
