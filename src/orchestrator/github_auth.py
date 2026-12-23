"""GitHub App authentication for one repository. No token or key reaches the UI."""

import asyncio
import http.client
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import jwt
from cryptography.exceptions import UnsupportedAlgorithm

from .config import GitHubSettings


class GitHubError(RuntimeError):
    def __init__(self, status: int, operation: str = "GitHub"):
        super().__init__(f"{operation} returned HTTP {status}")
        self.status = status
        self.operation = operation


def request_json(token: str, path: str, *, grant: dict | None = None,
                 operation: str = "GitHub"):
    """GET only, except for minting an installation token at GitHub's fixed endpoint."""
    if grant is not None and not re.fullmatch(r"/app/installations/[1-9][0-9]*/access_tokens", path):
        raise PermissionError("Invalid token endpoint")
    return exchange(token, "POST" if grant else "GET", path, grant, operation)


def exchange(token: str, method: str, path: str, body: dict | None, operation: str):
    conn = http.client.HTTPSConnection("api.github.com", timeout=20)
    try:
        headers = {"User-Agent": "ai-orchestrator", "Accept": "application/vnd.github+json",
                   "Authorization": "Bearer " + token}
        if body is None:
            conn.request(method, path, headers=headers)
        else:
            headers["Content-Type"] = "application/json"
            conn.request(method, path, body=json.dumps(body), headers=headers)
        response = conn.getresponse()
        if response.status not in (200, 201):
            raise GitHubError(response.status, operation)
        return json.load(response)
    finally:
        conn.close()


def sign_app(settings: GitHubSettings) -> str:
    now = int(time.time())
    claims = {"iss": settings.client_id or str(settings.app_id), "iat": now - 60, "exp": now + 540}
    try:
        path = Path(settings.private_key_path)
        if not path.is_file() or path.stat().st_size > 65536:
            raise OSError
        return jwt.encode(claims, path.read_bytes(), algorithm="RS256")
    except OSError:
        raise RuntimeError("Cannot read the configured GitHub App .pem file") from None
    except (ValueError, TypeError, jwt.PyJWTError, UnsupportedAlgorithm):
        raise RuntimeError("Expected an unencrypted GitHub App RSA private key") from None


class Installation:
    def __init__(self, settings: GitHubSettings):
        self.settings = settings
        self.login = ""
        self.info = {}
        self._lock = threading.Lock()
        self._token = ""
        self._expires = 0.0
        self._writer = ""
        self._writer_expires = 0.0

    async def verify(self, api, settings: GitHubSettings) -> None:
        if settings != self.settings:
            raise PermissionError("Unexpected GitHub App settings")
        await asyncio.to_thread(self.token)

    def token(self) -> str:
        with self._lock:
            if time.time() + 120 >= self._expires:
                self._token, self._expires = self._issue(push=False)
            return self._token

    def push_token(self) -> str:
        """One short-lived grant for the trusted issue-branch publisher only."""
        with self._lock:
            token, _ = self._issue(push=True)
            return token

    def collaboration_token(self) -> str:
        with self._lock:
            if time.time() + 120 >= self._writer_expires:
                self._writer, self._writer_expires = self._issue(push=False, collaborate=True)
            return self._writer

    def _issue(self, *, push: bool, collaborate: bool = False) -> tuple[str, float]:
        cfg = self.settings
        signed = sign_app(cfg)
        app = request_json(signed, "/app", operation="App identity check")
        if ((cfg.app_id and app["id"] != cfg.app_id)
                or (cfg.client_id and app.get("client_id") != cfg.client_id)
                or not app.get("slug")):
            raise RuntimeError("Authenticated GitHub App does not match configuration")
        install = request_json(signed, f"/repos/{cfg.repository}/installation",
                               operation="Repository installation lookup")
        if (install["app_id"] != app["id"] or install["account"]["login"].lower() != cfg.owner.lower()
                or install.get("suspended_at") or type(install["id"]) is not int):
            raise RuntimeError("GitHub App installation is suspended or does not match this repository")
        permissions = install["permissions"]
        missing = [k for k in ("contents", "issues", "pull_requests")
                   if permissions.get(k) != "write"]
        if push:
            if "contents" in missing:
                raise PermissionError("App requires Contents write to publish an issue branch")
            requested = {"contents": "write"}
        elif collaborate:
            if missing:
                raise PermissionError("Missing GitHub App permissions")
            requested = {"issues": "write", "pull_requests": "write", "contents": "read"}
        else:
            requested = {k: "read" for k in ("contents", "issues", "pull_requests", "administration")
                         if permissions.get(k) in ("read", "write")}
            if "contents" not in requested:
                raise RuntimeError("App needs Contents read to check the branch")
        result = request_json(signed, f"/app/installations/{install['id']}/access_tokens",
                              grant={"repositories": [cfg.name], "permissions": requested},
                              operation="Installation token request")
        repos = result.get("repositories", [])
        if len(repos) != 1 or repos[0]["full_name"].lower() != cfg.repository.lower():
            raise RuntimeError("Installation token repository scope could not be verified")
        granted = result["permissions"]
        allowed = {**requested, "metadata": "read"}
        if (any(allowed.get(k) != v for k, v in granted.items())
                or any(granted.get(k) != v for k, v in requested.items())):
            raise RuntimeError("Unexpected installation token permissions")
        expiry = datetime.fromisoformat(result["expires_at"])
        token = result["token"]
        if (expiry.tzinfo is None or expiry.timestamp() <= time.time() + 120 or not token
                or not token.isascii() or not token.isprintable() or " " in token):
            raise RuntimeError("Invalid or expiring installation token")
        self.login = app["slug"] + "[bot]"
        self.info = {"app_id": app["id"], "login": self.login, "installation_id": install["id"],
                     "permissions": permissions, "missing_write_permissions": missing}
        return token, expiry.timestamp()
