"""Trusted GitHub App publisher. Only dedicated issue branches are writable."""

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


async def push_issue(config: Config, github: GitHub, path: Path, branch: str, head: str,
                     *, base: str | None = None):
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
    if base is not None and report["base_sha"] != base:
        raise RuntimeError("Base branch advanced. Replan against the current base.")
    if config.github.protection == "native" and (
            report["protected"] is not True or not report["required_approvals"]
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
        if existing["commit"]["sha"] == head:
            return
        if existing["commit"]["sha"] != await git(path, "rev-parse", head + "^"):
            raise RuntimeError("Unexpected remote issue branch head")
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
    await _transfer(directory, token, "push", "--no-follow-tags", f"https://github.com/{repository}.git",
                    f"{head}:refs/heads/{branch}", objects=objects)


async def fetch_branch(gh: GitHub, source: Path, branch: str, sha: str):
    """Fetch in a blank repository. Never expose the read grant to checkout config."""
    if not isinstance(gh.credentials, Installation) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid authenticated fetch")
    await git(source, "check-ref-format", "--branch", branch)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        await git(directory, "init", "--bare", "--template=")
        token = await asyncio.to_thread(gh.credentials.token)
        await _transfer(directory, token, "fetch", "--no-tags",
                        f"https://github.com/{gh.settings.repository}.git",
                        f"refs/heads/{branch}:refs/heads/incoming")
        if await git(directory, "rev-parse", "refs/heads/incoming") != sha:
            raise RuntimeError("Remote ref changed during fetch")
        await git(source, "fetch", "--no-tags", str(directory), "refs/heads/incoming")


async def _transfer(directory: Path, token: str, *args: str, objects: Path | None = None):
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    if objects:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    env.update(GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https",
               ORCHESTRATOR_GIT_AUTH="Authorization: Basic " + basic)
    process = await asyncio.create_subprocess_exec(
        "git", "-c", "core.hooksPath=" + os.devnull, "-c", "credential.helper=",
        "-c", "http.followRedirects=false", "--config-env=http.extraHeader=ORCHESTRATOR_GIT_AUTH",
        *args, cwd=directory, env=env, stdin=asyncio.subprocess.DEVNULL,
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
        raise RuntimeError(f"GitHub {args[0]} failed. Verify the remote head before retrying.")
