"""Restricted collaboration routes and a separate, SHA-bound App merge operation."""

import asyncio
import re

from .github_auth import Installation, exchange, request_json

READY = """mutation($pr: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $pr}) {
    pullRequest { isDraft headRefOid }
  }
}"""
REDRAFT = READY.replace("markPullRequestReadyForReview", "convertPullRequestToDraft")


class WorkflowAPI:
    def __init__(self, app: Installation, base: str):
        self.app = app
        self.base = base
        self.root = "/repos/" + app.settings.repository

    def allowed(self, method: str, path: str, body: dict) -> bool:
        if path == "/graphql":
            return (method == "POST" and set(body) == {"query", "variables"}
                    and body["query"] in (READY, REDRAFT) and set(body["variables"]) == {"pr"})
        if not path.startswith(self.root + "/"):
            return False
        route = path[len(self.root):]
        if method == "PATCH":
            return (bool(re.fullmatch(r"/issues/[1-9]\d*", route)) and set(body) == {"labels"}
                    and all(label.casefold() != "ai:ready" for label in body["labels"]))
        if method != "POST":
            return False
        if route == "/pulls":
            return (set(body) == {"head", "base", "title", "body", "draft"}
                    and body["draft"] is True and body["base"] == self.base
                    and bool(re.fullmatch(r"ai/issue-[1-9]\d*", body["head"])))
        if re.fullmatch(r"/pulls/[1-9]\d*/reviews", route):
            return (set(body) == {"event", "commit_id", "body", "comments"}
                    and body["event"] == "COMMENT")
        if re.fullmatch(r"/pulls/[1-9]\d*/requested_reviewers", route):
            return self.app.settings.request_reviews and body == {
                "reviewers": list(self.app.settings.authorized_reviewers)}
        if re.fullmatch(r"/issues/[1-9]\d*/comments", route):
            return set(body) == {"body"}
        if route == "/labels":
            return set(body) == {"name", "color"} and body["name"].startswith("ai:")
        if route != "/issues" or set(body) != {"title", "body", "labels"}:
            return False
        labels = body["labels"]
        return (labels[:1] in (["ai:backlog"], ["ai:needs-input"]) and
                (labels[1:] in ([], ["ai:require-approval"]) or
                 self.app.settings.allow_auto_accept and labels[1:] == ["ai:auto-accept"]))

    async def merge_reviewed(self, number: int, sha: str, method: str):
        if (not self.app.settings.allow_auto_accept or type(number) is not int or number < 1
                or not re.fullmatch("[0-9a-f]{40}", sha) or method not in ("merge", "squash", "rebase")):
            raise PermissionError("Invalid automatic merge scope")
        token = await asyncio.to_thread(self.app.push_token)
        path = f"{self.root}/pulls/{number}/merge"
        return await asyncio.to_thread(exchange, token, "PUT", path,
                                       {"sha": sha, "merge_method": method}, "Merge reviewed PR")

    async def request(self, method: str, path: str, body: dict | None = None):
        if method == "GET" and body is None and (path == self.root or path.startswith(self.root + "/")):
            return await asyncio.to_thread(lambda: request_json(self.app.token(), path))
        if not isinstance(body, dict) or not self.allowed(method, path, body):
            raise PermissionError("Operation outside the GitHub workflow")
        token = await asyncio.to_thread(self.app.collaboration_token)
        return await asyncio.to_thread(exchange, token, method, path, body, method + " " + path)
