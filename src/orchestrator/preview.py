"""Supervised local previews use no GitHub credentials or remote writes."""

import asyncio
from contextlib import ExitStack
from pathlib import Path

from . import requirements
from .config import Config
from .edits import paths_for_run
from .leases import lease, recover
from .providers.base import Paused
from .providers.codex import isolated_provider
from .scheduler import Runner
from .state import State
from .workspace import baseline, git


def directory(db: Path, number: int) -> Path:
    if type(number) is not int or number >= 0:
        raise ValueError("Invalid local run")
    return db.parent / f"{db.stem}-previews" / str(-number)


def details(db: Path, number: int) -> dict:
    root = directory(db, number)
    result = {}
    for key, filename in (("summary", "result.txt"), ("diff", "changes.patch")):
        path = root / filename
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 1_000_000:
            result[key] = path.read_text(encoding="utf-8")
    if (root / "worktree").is_dir():
        result["worktree"] = str(root / "worktree")
    return result


async def preview(cfg: Config, db: Path, task: str, paths: list[str]) -> dict:
    selected = paths_for_run(paths, cfg.validation.generate_tests)
    if (not isinstance(task, str) or not task.strip() or len(task) > 16000
            or "PRIVATE KEY-----" in task or "\0" in task):
        raise ValueError("Describe one task in 1–16,000 characters")
    if any(cfg.agents[role].provider != "codex" for role in ("architect", "developer")):
        raise ValueError("Local previews require Codex")
    if cfg.validation.run_tests or cfg.validation.commands:
        raise ValueError("Configured validation requires an isolated runner")
    db = db.resolve()
    if db.is_relative_to(cfg.path) or directory(db, -1).parent.resolve().is_relative_to(cfg.path):
        raise ValueError("Store preview data outside the target checkout")
    db.parent.mkdir(parents=True, exist_ok=True)
    state = State(db, cfg.github.repository)
    locks = ExitStack()
    try:
        with lease(db, 0):
            recover(db, state)
            number = state.claim_preview()
            locks.enter_context(lease(db, number))
        root = directory(db, number)
        try:
            root.mkdir(parents=True)
            base = await baseline(cfg.path, cfg.base_branch)
            store = root / "git"
            await git(root, "clone", "--bare", "--no-local", "--template=", "--single-branch",
                      "--branch", cfg.base_branch, "--", str(cfg.path), str(store))
            if await git(store, "rev-parse", "HEAD") != base:
                raise RuntimeError("Base changed while preparing preview")
            await git(store, "remote", "remove", "origin")
            state.record(number, "planning", base=base)
            async with isolated_provider(cfg, selected) as provider:
                runner = Runner(cfg, state, {"codex": provider})
                phase, summary = await implement(runner, number, root, base, task, selected)
            (root / "result.txt").write_text(summary, encoding="utf-8")
            state.record(number, phase, release=True)
        except Paused as exc:
            state.record(number, "paused" if state.paused else "budget", release=True, error=str(exc))
        except (Exception, asyncio.CancelledError) as exc:
            state.record(number, "blocked", release=True, error=type(exc).__name__)
            raise
        return {**dict(state.task(number)), **details(db, number)}
    finally:
        locks.close()
        state.db.close()


async def implement(runner: Runner, number: int, root: Path, base: str, task: str,
                    selected: tuple[str, ...]) -> tuple[str, str]:
    store, path = root / "git", root / "worktree"
    supplied = requirements.supplied_spec(task)
    if supplied and (missing := requirements.questions(supplied)):
        return "needs-input", "\n".join(f"{n}. {q}" for n, q in enumerate(missing, 1))
    plan = await runner.invoke(number, "architect", store, {"request": task})
    if missing := requirements.questions(plan.output):
        return "needs-input", "\n".join(f"{n}. {q}" for n, q in enumerate(missing, 1))
    dependencies = requirements.dependencies(number, plan.output)
    if supplied:
        dependencies = sorted(set(dependencies + requirements.dependencies(number, supplied)))
    for dependency in dependencies:
        prior = runner.state.task(dependency)
        if not prior or prior["phase"] != "done":
            return "waiting", f"Dependency #{dependency} has no verified merge."
    branch = f"ai/preview-{-number}"
    runner.state.record(number, "implementing", branch=branch)
    await git(store, "worktree", "add", "-b", branch, str(path), base)
    worker = await runner.invoke(number, "developer", path, {"request": task, "spec": plan.output})
    if missing := requirements.questions(worker.output):
        return "needs-input", "\n".join(f"{n}. {q}" for n, q in enumerate(missing, 1))
    if worker.output["status"] != "complete":
        return "blocked", requirements.required_text(worker.output["limitations"])
    if runner.state.paused:
        raise Paused("Manual pause")
    for name in selected:
        if (path / name).is_file():
            await git(path, "add", "--", name)
    names = await git(path, "diff", "--cached", "--no-renames", "--name-only", "-z")
    if not names or not set(names.rstrip("\0").split("\0")) <= set(selected):
        raise RuntimeError("Expected changes only to selected files")
    await git(path, "diff", "--cached", "--check")
    diff = await git(path, "diff", "--cached", "--no-ext-diff", "--no-textconv", strip=False)
    (root / "changes.patch").write_bytes(diff.encode("utf-8"))
    return "preview", (f"{worker.output['summary']}\n{worker.output['limitations']}\n"
                       "Tests and validation commands skipped. AI review requires a draft PR.")
