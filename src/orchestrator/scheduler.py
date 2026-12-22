"""Supervised sequential flow. Live workers and network publishing are not wired."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import requirements, workspace
from .config import Config, Validation
from .github import GitHub
from .providers.base import Paused, Provider, Request, Result
from .state import State


Publisher = Callable[[Path, str, str], Awaitable[None]]
Validator = Callable[[Path, Validation], Awaitable[str]]


class Runner:
    def __init__(self, config: Config, state: State, providers: dict[str, Provider]):
        self.config = config
        self.state = state
        self.providers = providers

    async def check(self, provider: Provider):
        if self.state.paused:
            raise Paused("Manual pause")
        try:
            async with asyncio.timeout(self.config.execution.poll_seconds):
                usage = await provider.usage()
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            raise Paused("Telemetry unavailable") from error
        reason = self.config.budget.block_reason(usage, in_flight=1)
        if reason or self.state.paused:
            raise Paused(reason or "Manual pause")

    async def invoke(self, issue: int, role: str, path: Path, context: dict) -> Result:
        agent = self.config.agents[role]
        provider = self.providers[agent.provider]
        seconds = self.config.execution.task_timeout_minutes * 60
        request = Request(role, agent, path, context, self.config.validation, seconds)
        await self.check(provider)
        async with asyncio.timeout(seconds):
            task = asyncio.create_task(provider.execute(request))
            try:
                while not task.done():
                    done, _ = await asyncio.wait({task}, timeout=self.config.execution.poll_seconds)
                    if not done:
                        await self.check(provider)
                result = task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        session = requirements.required_text(result.session_id)
        if not isinstance(result.output, dict):
            raise ValueError("Expected structured output")
        self.state.record(issue, role, session=session)
        return result

class Scheduler(Runner):
    def __init__(self, config: Config, state: State, github: GitHub,
                 providers: dict[str, Provider], worktrees: Path, publish: Publisher,
                 validate: Validator | None = None):
        super().__init__(config, state, providers)
        self.github = github
        self.worktrees = worktrees.resolve()
        self.publish = publish
        self.validate = validate
        if self.worktrees.is_relative_to(config.path) or config.github != github.settings:
            raise ValueError("Invalid project boundary")

    async def once(self):
        if self.state.paused:
            return
        await self.github.verify_identity()
        for issue in await self.github.issues():
            number = issue["number"]
            if type(number) is not int or number < 1:
                raise ValueError("Invalid issue number")
            if not self.state.claim(number):
                continue
            try:
                await self.run_issue(issue)
            except Paused as exc:
                self.state.record(number, "budget" if not self.state.paused else "paused",
                                  release=True, error=str(exc))
                break
            except (Exception, asyncio.CancelledError) as exc:
                self.state.record(number, "blocked", release=True, error=type(exc).__name__)
                raise

    async def needs_input(self, issue: dict, questions: list[str]):
        self.state.record(issue["number"], "needs-input")
        await self.github.questions(issue, questions)
        self.state.record(issue["number"], "needs-input", release=True)

    async def run_issue(self, issue: dict):
        cfg = self.config
        number = issue["number"]
        instructions = {"title": issue["title"], "body": issue["body"]}
        plan = await self.invoke(number, "architect", cfg.path, instructions)
        spec = plan.output
        if missing := requirements.questions(spec):
            return await self.needs_input(issue, missing)
        for dependency in requirements.dependencies(number, spec):
            prior = self.state.task(dependency)
            if not prior or prior["phase"] != "done":
                self.state.record(number, "waiting", release=True)
                return
        policy = cfg.validation
        if (policy.commands or policy.run_tests) and not self.validate:
            raise RuntimeError("Configured validation requires an isolated runner")
        base = await workspace.baseline(cfg.path, cfg.base_branch)
        branch = f"ai/issue-{number}"
        path = self.worktrees / f"issue-{number}"
        self.state.record(number, "preparing", branch=branch, base=base)
        await self.github.transition(number, "in-progress", planned_issue=issue)
        self.worktrees.mkdir(parents=True, exist_ok=True)
        await workspace.git(cfg.path, "worktree", "add", "-b", branch, str(path), base)
        parent = base
        pr_id = None
        feedback = None
        for _ in range(cfg.execution.max_review_correction_rounds + 1):
            worker = await self.invoke(number, "developer", path,
                                       {"issue": instructions, "spec": spec, "feedback": feedback})
            if missing := requirements.questions(worker.output):
                return await self.needs_input(issue, missing)
            if worker.output["status"] != "complete":
                raise RuntimeError("Worker blocked")
            summary = requirements.required_text(worker.output["summary"])
            limitations = requirements.required_text(worker.output["limitations"])
            validation = "Validation commands skipped."
            if policy.commands or policy.run_tests:
                validation = requirements.required_text(await self.validate(path, policy))
            if not policy.run_tests:
                validation += " Tests skipped."
            head = await workspace.commit(path, branch, parent, policy.generate_tests)
            self.state.record(number, "publishing", head=head, reviewed=None)
            await self.publish(path, branch, head)
            if pr_id is None:
                body = f"{spec['scope']}\n\n{summary}\n\n{validation}\n\nLimitations: {limitations}"
                pr = await self.github.draft(number, branch, cfg.base_branch, body)
                pr_id = pr["number"]
            self.state.record(number, "review", pr=pr_id)
            await self.github.transition(number, "review")
            await self.checked_draft(number)
            diff = await workspace.git(path, "diff", "--no-ext-diff", "--no-textconv",
                                       "--binary", base, head)
            result = await self.invoke(number, "reviewer", path, {
                "spec": spec, "head": head, "diff": diff, "validation": validation})
            if result.session_id in (worker.session_id, plan.session_id):
                raise RuntimeError("A fresh review session is required")
            feedback = result.output
            summary, comments = requirements.review(feedback)
            await self.checked_draft(number)
            await self.github.publish(pr_id, head, summary, comments)
            self.state.record(number, feedback["verdict"], reviewed=head)
            pr = await self.checked_draft(number)
            if feedback["verdict"] == "satisfactory":
                if pr.get("mergeable") is not True:
                    raise RuntimeError("Mergeability not yet verified")
                await self.github.request_human(pr)
                await self.github.transition(number, "human-review")
                self.state.record(number, "human-review", release=True)
                return
            await self.github.transition(number, "changes-requested")
            parent = head
        await self.github.exhausted(number)
        self.state.record(number, "blocked", release=True, error="Correction limit reached")

    async def checked_draft(self, number: int) -> dict:
        row = self.state.task(number)
        pr = await self.github.pull(row["pr"])
        if (pr["number"] != row["pr"] or pr["state"] != "open" or pr["draft"] is not True
                or pr["user"]["login"].lower() != self.github.bot.lower()
                or pr["head"]["ref"] != row["branch"] or pr["head"]["sha"] != row["head"]
                or pr["base"]["ref"] != self.config.base_branch or pr["base"]["sha"] != row["base"]
                or pr["head"]["repo"]["full_name"].lower() != self.config.github.repository.lower()
                or pr.get("mergeable") is False):
            raise RuntimeError("Unverified draft, conflict or changed head/base")
        return pr

    async def observe(self, number: int):
        row = self.state.task(number)
        if not row or row["phase"] != "human-review":
            return
        pr = await self.github.pull(row["pr"])
        if (pr["head"]["sha"] != row["reviewed"] or pr["base"]["ref"] != self.config.base_branch
                or pr["number"] != row["pr"]):
            self.state.record(number, "review-required", reviewed=None, release=True)
        elif await self.github.human_merge(pr, row["reviewed"]):
            await self.github.transition(number, "done")
            self.state.record(number, "done", release=True)
