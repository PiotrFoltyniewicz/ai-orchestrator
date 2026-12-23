"""Explicit GitHub App dispatch. The configured checkout remains read-only."""

import asyncio
from dataclasses import replace
from pathlib import Path

from .config import Config
from .controls import check_repository
from .edits import paths_for_run
from .github import GitHub, GitHubError, LIFECYCLE
from .github_git import fetch_branch, push_issue
from .leases import lease, recover
from .providers.base import Paused
from .providers.codex import isolated_provider
from .scheduler import Scheduler
from .state import State
from .workspace import git, verify_changes


async def preflight(cfg: Config, gh: GitHub) -> dict:
    if cfg.validation.run_tests or cfg.validation.commands:
        raise ValueError("Configured validation requires an isolated runner")
    if any(agent.provider != "codex" for agent in cfg.agents.values()):
        raise ValueError("No matching live provider")
    report = await gh.inspect(cfg.base_branch)
    if not report["issues_enabled"] or report["app"]["missing_write_permissions"]:
        raise PermissionError("Enable issues and verify GitHub App permissions")
    if cfg.github.protection == "native" and (
            report["protected"] is not True or not report["required_approvals"]
            or report["dismiss_stale_reviews"] is not True):
        raise PermissionError("Native protection requires approvals and stale review dismissal")
    await check_repository(cfg)
    return report


async def checkout(cfg: Config, root: Path, base: str, gh: GitHub) -> Config:
    root.mkdir(exist_ok=True, parents=True)
    source = root / "source"
    await git(root, "clone", "--no-local", "--template=", "--single-branch", "--branch",
              cfg.base_branch, "--", str(cfg.path), str(source))
    await git(source, "remote", "remove", "origin")
    if await git(source, "rev-parse", "HEAD") != base:
        await fetch_branch(gh, source, cfg.base_branch, base)
        await git(source, "switch", "--detach", base)
        await git(source, "branch", "-f", cfg.base_branch, base)
        await git(source, "switch", cfg.base_branch)
    bot = gh.bot
    await git(source, "config", "user.name", bot)
    await git(source, "config", "user.email", bot + "@users.noreply.github.com")
    return replace(cfg, path=source)


def transient(exc: Exception) -> bool:
    if isinstance(exc, GitHubError):
        return exc.status in (408, 429, 500, 502, 503, 504)
    return isinstance(exc, (TimeoutError, ConnectionError))


async def observe(cfg: Config, state: State, gh: GitHub, db: Path, number: int):
    async def forbidden(*args):
        raise PermissionError("Observation does not publish code")

    observer = Scheduler(cfg, state, gh, {}, db.parent / "observe", forbidden)
    await gh.verify_identity()
    await observer.observe(number)


async def run_issue(cfg: Config, db: Path, number: int, files: list[str], *,
                    feature: bool = False) -> dict:
    selected = paths_for_run(files, cfg.validation.generate_tests)
    db = db.resolve()
    if db.is_relative_to(cfg.path) or type(number) is not int or number < 1:
        raise ValueError("Select a positive issue and a database outside the checkout")
    db.parent.mkdir(exist_ok=True, parents=True)
    state = State(db, cfg.github.repository)
    try:
        if state.paused:
            raise RuntimeError("Project paused")
        with lease(db, 0):
            recover(db, state)
        with lease(db, number):
            gh = GitHub.workflow(cfg.github, cfg.base_branch)
            row = state.task(number)
            if row and row["phase"] == "human-review":
                await observe(cfg, state, gh, db, number)
                return dict(state.task(number))
            job = state.checkpoint(number)
            if row and row["phase"] != "done" and job.get("step") == "merging":
                await gh.verify_identity()
                observer = Scheduler(cfg, state, gh, {}, db.parent / "observe", None)
                if await observer.reconcile_merge(number):
                    return dict(state.task(number))
            if job.get("step") == "human":
                state.record(number, "human-review", release=True)
                return dict(state.task(number))
            if row and row["phase"] in ("done", "blocked", "planned"):
                return dict(row)
            if row and row["phase"] == "review-required" and job.get("step") != "refresh":
                return dict(row)
            if row and not state.files(number):
                raise RuntimeError("Cannot automatically recover a legacy task")
            if job.get("step") == "answer":
                await gh.verify_identity()
                if not await gh.answers(number, job["after"]):
                    return dict(row)
            if job.get("step") == "waiting" and any(
                    not state.task(dep) or state.task(dep)["phase"] != "done"
                    for dep in job["spec"]["dependencies"]):
                return dict(row)
            item = await gh.issue(number)
            labels = [l["name"] for l in item["labels"] if l["name"] in LIFECYCLE]
            feature = job.setdefault("feature", feature)
            if not feature and job.get("step", "plan") in ("plan", "waiting", "prepare") and not (
                    job.get("released_by") or job.get("resolving")):
                await gh.verify_identity()
                if not await gh.ready_by(item):
                    if not row:
                        raise ValueError("An authorized human must apply ai:ready on GitHub")
                    state.record(number, "awaiting-ready", release=True)
                    return dict(state.task(number))
            elif (item["state"] != "open" or not labels or "ai:blocked" in labels or "ai:done" in labels):
                raise ValueError("Select an open issue with an active lifecycle label")
            if feature and not row and labels != ["ai:backlog"]:
                raise ValueError("Expected ai:backlog for a feature")
            report = await preflight(cfg, gh)
            if not state.claim(number, selected, limit=cfg.execution.max_parallel_workers, resume=True):
                raise BlockingIOError("Project paused, overlapping paths or no free workers")
            state.save(number, job)
            try:
                if not row:
                    await gh.ensure_labels()
                await execute(cfg, db, number, item, job, state, gh, report["base_sha"], selected)
            except Paused as exc:
                state.record(number, "paused" if state.paused else "budget", release=True, error=str(exc))
            except asyncio.CancelledError:
                state.record(number, "interrupted", release=True, error="Cancelled")
                raise
            except Exception as exc:
                saved = state.checkpoint(number)
                retry = transient(exc) and saved.get("failures", 0) < cfg.execution.max_retries
                if retry:
                    saved["failures"] = saved.get("failures", 0) + 1
                    state.save(number, saved)
                state.record(number, "retry" if retry else "blocked", release=True, error=type(exc).__name__)
                raise
            return dict(state.task(number))
    finally:
        state.db.close()


async def execute(cfg: Config, db: Path, number: int, item: dict, job: dict,
                  state: State, gh: GitHub, base: str, selected: tuple[str, ...]):
    refresh = job.get("step") == "refresh"
    if job.get("base") and job["base"] != base and not refresh:
        state.record(number, "review-required", reviewed=None, release=True,
                     error="Base advanced. Reconcile the preserved branch before publishing.")
        return
    root = db.parent / f"{db.stem}-runs" / str(number)
    if root.resolve().is_relative_to(cfg.path):
        raise ValueError("Keep worktrees outside the checkout")
    if not refresh and job.get("workspace") and job.get("snapshot") == base:
        root = root / str(job["workspace"])
        local = replace(cfg, path=root / "source")
        if await git(local.path, "rev-parse", "HEAD") != base:
            raise RuntimeError("Preserved base changed")
    else:
        attempt = state.task(number)["attempt"]
        root = root / str(attempt)
        local = await checkout(cfg, root, base, gh)
        if job.get("snapshot") and job.get("step") == "waiting":
            job.update(step="plan")
        job.update(workspace=attempt, snapshot=base)
        state.save(number, job)

    async def publish(path, branch, head):
        if state.paused:
            raise Paused("Manual pause")
        current = await gh.issue(number)
        if (current["state"] != "open" or any(current[k] != item[k] for k in ("body", "title"))
                or any(l["name"] in ("ai:blocked", "ai:needs-input") for l in current["labels"])):
            raise RuntimeError("Issue changed during implementation")
        await push_issue(local, gh, path, branch, head, base=base)

    async with isolated_provider(local, selected) as provider:
        flow = Scheduler(local, state, gh, {"codex": provider}, root / "trees", publish)
        flow.selected = selected
        if refresh:
            await refresh_review(flow, number, job, base)
        if job.get("step") == "redraft":
            pr = await flow.checked_draft(number, allow_ready=True)
            if not pr["draft"]:
                await gh.set_draft(pr, True)
            await flow.checked_draft(number)
            job.update(step="plan")
            state.save(number, job)
        if job.get("feature"):
            from .planning import plan_feature
            await plan_feature(flow, item, job)
        else:
            await flow.run_issue(item)


async def refresh_review(flow: Scheduler, number: int, job: dict, base: str):
    """Re-review only an authenticated, in-scope branch already current with the base."""
    gh, state = flow.github, flow.state
    pr = await gh.pull(job["pr"])
    branch = f"ai/issue-{number}"
    if (pr["state"] != "open" or pr.get("auto_merge") or pr["number"] != job["pr"]
            or pr["head"]["ref"] != branch or pr["base"]["ref"] != flow.config.base_branch
            or pr["base"]["sha"] != base or pr["user"]["login"].lower() != gh.bot.lower()
            or pr["head"]["repo"]["full_name"].lower() != gh.settings.repository.lower()):
        raise RuntimeError("Cannot verify changed PR")
    if not pr["draft"]:
        await gh.set_draft(pr, True)
    head = pr["head"]["sha"]
    source = flow.config.path
    await fetch_branch(gh, source, branch, head)
    await git(source, "merge-base", "--is-ancestor", base, head)
    await verify_changes(source, base, head, flow.selected)
    flow.worktrees.mkdir(parents=True, exist_ok=True)
    path = flow.worktrees / f"issue-{number}"
    await git(source, "worktree", "add", "-b", branch, str(path), head)
    state.record(number, "review", head=head, base=base, reviewed=None)
    job.update(step="review", head=head, base=base, feedback=None,
               validation="New head. Tests and validation commands skipped.")
    state.save(number, job)
