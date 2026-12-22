"""Local Git operations. Publishing is a separate trusted dependency."""

import asyncio
import os
import re
from pathlib import Path


async def git(path: Path, *args: str, strip: bool = True) -> str:
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file")
    process = await asyncio.create_subprocess_exec(
        "git", "-c", "core.hooksPath=" + os.devnull, *args, cwd=path, env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        async with asyncio.timeout(60):
            stdout, _ = await process.communicate()
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(f"Git operation failed ({args[0]})")
    text = stdout.decode("utf-8")
    return text.rstrip("\n") if strip else text


async def baseline(path: Path, branch: str) -> str:
    if Path(await git(path, "rev-parse", "--show-toplevel")).resolve() != path.resolve():
        raise ValueError("Expected repository root")
    if await git(path, "status", "--porcelain"):
        raise ValueError("Dirty repository")
    await git(path, "check-ref-format", "--branch", branch)
    return await git(path, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")


def allowed_path(name: str, generate_tests: bool) -> bool:
    parts = name.lower().replace("\\", "/").split("/")
    for part in parts:
        if (part.startswith(".") or part in {"agents.md", "architecture.md", "secrets",
                "credentials.json", "auth.json", "security.md", "adr", "conventions.md"}
                or part.endswith((".key", ".pem"))):
            return False
        if not generate_tests and re.search(r"(^|[._-])(tests?|specs?)([._-]|$)", part):
            return False
    return True


async def commit(path: Path, branch: str, parent: str, generate_tests: bool) -> str:
    if (await git(path, "symbolic-ref", "--short", "HEAD") != branch
            or await git(path, "rev-parse", "HEAD") != parent):
        raise RuntimeError("Unexpected branch or parent")
    await git(path, "add", "--all")
    names = await git(path, "diff", "--cached", "--no-renames", "--name-only", "-z")
    if not names or not all(allowed_path(n, generate_tests) for n in names.rstrip("\0").split("\0")):
        raise RuntimeError("Empty changes or forbidden paths")
    await git(path, "commit", "-m", f"Implement {branch}")
    return await git(path, "rev-parse", "HEAD")
