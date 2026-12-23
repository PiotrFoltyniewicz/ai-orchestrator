"""A bounded source snapshot and explicit path allowlist for supervised edits."""

import os
import re
from pathlib import Path, PureWindowsPath

from .workspace import allowed_path, git

LIMIT = 192_000


def paths_for_run(paths: list[str], generate_tests: bool) -> tuple[str, ...]:
    if not isinstance(paths, list) or not 1 <= len(paths) <= 32:
        raise ValueError("Select 1–32 editable source paths")
    seen = set()
    for name in paths:
        if (not isinstance(name, str) or not name or len(name) > 240
                or not allowed_path(name, generate_tests)
                or name.casefold() in seen or PureWindowsPath(name).is_absolute()
                or any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_. -]*", part)
                       or part.endswith((" ", ".")) or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", part)
                       for part in name.split("/"))
                or re.search(r"(?i)(credentials|password|token|secret|private[-_]?key|"
                             r"(^|/)(id_rsa|id_ed25519|config\.local\.ya?ml|orchestrator\.ya?ml|"
                             r"CODE_OF_CONDUCT\.md|Jenkinsfile|Dockerfile|Makefile)($|[./])|"
                             r"security|jenkinsfile|codeowners|\.pfx$|\.p12$|\.crt$)", name)):
            raise ValueError("Invalid, duplicate or restricted file path")
        seen.add(name.casefold())
    return tuple(paths)


async def snapshot(root: Path, ref: str, paths: tuple[str, ...]) -> dict[str, str | None]:
    files = {}
    total = 0
    for name in (*paths, "AGENTS.md"):
        entry = await git(root, "ls-tree", "-z", ref, "--", name)
        if not entry:
            if name in paths:
                files[name] = None
            continue
        meta, filename = entry.rstrip("\0").split("\t", 1)
        if not meta.startswith("100644 blob ") or filename != name:
            raise ValueError("Select regular non-executable files only")
        oid = meta.split()[-1]
        total += int(await git(root, "cat-file", "-s", oid))
        if total > LIMIT:
            raise ValueError("Selected source exceeds the supervised context limit")
        content = await git(root, "cat-file", "blob", oid, strip=False)
        if "\0" in content or "PRIVATE KEY-----" in content:
            raise ValueError("Binary files and private keys cannot be sent to a worker")
        files[name] = content
    return files


def apply_edits(root: Path, paths: tuple[str, ...], files: dict, edits: list[dict]):
    pending = {}
    size = 0
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "content"}:
            raise ValueError("Invalid edit")
        name, content = edit["path"], edit["content"]
        if (name not in paths or name in pending or not isinstance(content, str)
                or not content.strip() or "\0" in content or "PRIVATE KEY-----" in content):
            raise ValueError("Out-of-scope or invalid edit")
        size += len(content.encode("utf-8"))
        if size > LIMIT:
            raise ValueError("Edits exceed the supervised size limit")
        target = root / name
        if target.resolve() != target.absolute() or not target.resolve().is_relative_to(root.resolve()):
            raise ValueError("Unsafe filesystem path")
        if files[name] is None:
            if os.path.lexists(target):
                raise ValueError("Unexpected local file")
        elif (not target.is_file() or target.stat().st_nlink != 1
              or target.read_text(encoding="utf-8") != files[name].replace("\r\n", "\n")):
            raise ValueError("Source changed during execution")
        pending[name] = content
    for name, content in pending.items():
        target = root / name
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("x" if files[name] is None else "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
