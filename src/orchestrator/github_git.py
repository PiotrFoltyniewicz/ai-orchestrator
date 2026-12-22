"""Trusted GitHub App publisher for supervised use. No UI or CLI write entry point."""

import asyncio
import base64
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote

from .config import Config
from .github import GitHub, GitHubError
from .github_auth import Installation
from .workspace import git


async def push_issue(config: Config, github: GitHub, path: Path, branch: str, head: str):
    """Fail closed before requesting a separate, repository-scoped Contents grant."""
    if (github.settings != config.github or not isinstance(github.credentials, Installation)
            or not re.fullmatch(r"ai/issue-[1-9][0-9]*", branch)
            or branch == config.base_branch or not re.fullmatch("[0-9a-f]{40}", head)):
        raise PermissionError("Expected an App and a dedicated issue branch")
    if (await git(path, "symbolic-ref", "--short", "HEAD") != branch
            or await git(path, "rev-parse", "HEAD") != head):
        raise RuntimeError("Branch or head changed before publication")
    objects = Path(await git(config.path, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    if not objects.is_dir() or not objects.resolve().is_relative_to(config.path):
        raise RuntimeError("Expected a local Git object store")
    await git(config.path, "cat-file", "-e", head + "^{commit}")
    report = await github.inspect(config.base_branch)
    if (report["protected"] is not True or not report["required_approvals"]
            or report["dismiss_stale_reviews"] is not True):
        raise PermissionError("Fresh human review on the base branch is not enforced")
    ref = quote(branch, safe="")
    try:
        existing = await github.api.request("GET", f"{github.root}/branches/{ref}")
    except GitHubError as error:
        if error.status != 404:
            raise
    else:
        if existing["protected"] is not False:
            raise PermissionError("Cannot push to a protected branch")
    rules = await github.api.request("GET", f"{github.root}/rules/branches/{ref}")
    if rules != []:
        raise PermissionError("Issue branch has repository rules requiring human inspection")
    with tempfile.TemporaryDirectory() as temp:
        # Keep network credentials out of the checkout and its hooks, config and helpers.
        directory = Path(temp)
        await git(directory, "init", "--bare", "--template=")
        token = await asyncio.to_thread(github.credentials.push_token)
        await _send(directory, objects, config.github.repository, branch, head, token)


async def _send(directory: Path, objects: Path, repository: str, branch: str, head: str, token: str):
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    env.update(GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
               ORCHESTRATOR_GIT_AUTH="Authorization: Basic " + basic)
    process = await asyncio.create_subprocess_exec(
        "git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
        "-c", "http.followRedirects=false", "--config-env=http.extraHeader=ORCHESTRATOR_GIT_AUTH",
        "push", "--no-follow-tags", f"https://github.com/{repository}.git",
        f"{head}:refs/heads/{branch}", cwd=directory, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(90):
            status = await process.wait()
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if status:
        raise RuntimeError("GitHub issue-branch push failed. Verify the remote head before retrying.")
