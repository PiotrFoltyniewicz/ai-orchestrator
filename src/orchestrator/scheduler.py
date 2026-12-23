"""One issue per isolated workspace. Only trusted adapters publish changes."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import requirements, workspace
from .config import Config, Validation
from .github import GitHub, GitHubError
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
        reason = self.config.budget.block_reason(usage, in_flight=max(1, self.state.active_count()))
        if reason or self.state.paused:
            raise Paused(reason or "Manual pause")

    async def invoke(self, issue: int, role: str, path: Path, context: dict) -> Result:
        agent = self.config.agents["architect" if role in ("planner", "brainstorm", "propose") else role]
        provider = self.providers[agent.provider]
        seconds = self.config.execution.task_timeout_minutes * 60

        def started(session: str):
            self.state.record(issue, role + "-started", session=requirements.required_text(session))

        request = Request(role, agent, path, context, self.config.validation, seconds, started)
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
        self.selected = ()
        if self.worktrees.is_relative_to(config.path) or config.github != github.settings:
            raise ValueError("Invalid project boundary")

    async def once(self):
        if self.state.paused:
            return
        await self.github.verify_identity()
        for issue in await self.github.issues():
            number = issue["number"]
            if not await self.github.ready_by(issue):
                continue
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

    async def needs_input(self, issue: dict, questions: list[str], job: dict):
        number = issue["number"]
        job.pop("released_by", None)
        job.update(step="asking", questions=questions)
        self.state.save(number, job)
        self.state.record(number, "needs-input")
        comment = await self.github.questions(issue, questions)
        job.update(step="answer", after=max(comment or 0, job.get("after", 0)))
        self.state.save(number, job)
        self.state.record(number, "needs-input", release=True)

    async def run_issue(self, issue: dict):
        cfg = self.config
        number = issue["number"]
        job = self.state.checkpoint(number)
        branch = f"ai/issue-{number}"
        path = self.worktrees / f"issue-{number}"
        policy = cfg.validation
        instructions = {"title": issue["title"], "body": issue["body"]}
        fingerprint = requirements.fingerprint(instructions)
        if job.setdefault("source", fingerprint) != fingerprint:
            raise RuntimeError("The issue changed since admission")
        if job.get("step") == "asking":
            return await self.needs_input(issue, job["questions"], job)
        if job.get("step") == "answer":
            answers = await self.github.answers(number, job["after"])
            if not answers:
                self.state.record(number, "needs-input", release=True)
                return
            job.setdefault("answers", []).extend(answers)
            job.update(step="plan", resolving=True, after=max(a["id"] for a in answers))
            self.state.save(number, job)
        if job.get("answers"):
            instructions.update(answers=job["answers"], questions=job["questions"])
        if job.get("human_changes"):
            instructions["human_changes"] = job["human_changes"]
        if job.get("step", "plan") == "plan":
            supplied = requirements.supplied_spec(issue["body"])
            if supplied and not job.get("answers") and (missing := requirements.questions(supplied)):
                return await self.needs_input(issue, missing, job)
            plan = await self.invoke(number, "architect", cfg.path, instructions)
            if missing := requirements.questions(plan.output):
                return await self.needs_input(issue, missing, job)
            dependencies = requirements.dependencies(number, plan.output)
            for dep in job.get("required", []) + (supplied or {}).get("dependencies", []):
                if dep not in dependencies:
                    dependencies.append(dep)
            requirements.dependencies(number, plan.output)
            if self.selected:
                for dep in dependencies:
                    if not self.state.task(dep):
                        await self.github.issue(dep)
            self.state.check_dependencies(number, dependencies)
            job.update(spec=plan.output, planner=plan.session_id,
                       step="clarified" if job.get("resolving") else "waiting")
            self.state.save(number, job)
        spec = job["spec"]
        if job["step"] == "clarified":
            await self.github.comment_once(number, "Updated acceptance criteria\n\n" + spec["acceptance"]
                                           + "\n\nApply ai:ready to release this issue for development.")
            await self.github.transition(number, "backlog")
            job.update(step="waiting", resolving=False)
            self.state.save(number, job)
            self.state.record(number, "awaiting-ready", release=True)
            return
        if job["step"] == "waiting":
            for dep in requirements.dependencies(number, spec):
                prior = self.state.task(dep)
                if not prior or prior["phase"] != "done":
                    self.state.record(number, "waiting", release=True)
                    return
            if (policy.commands or policy.run_tests) and not self.validate:
                raise RuntimeError("Configured validation requires an isolated runner")
            base = await workspace.baseline(cfg.path, cfg.base_branch)
            job.setdefault("base", base)
            job.setdefault("parent", base)
            job.update(step="prepare")
            self.state.save(number, job)
        base = job["base"]
        if job["step"] == "prepare":
            self.state.record(number, "preparing", branch=branch, base=base)
            current = await self.github.issue(number)
            if any(current[k] != issue[k] for k in ("title", "body")):
                raise RuntimeError("Issue changed during planning")
            in_progress = any(l["name"] == "ai:in-progress" for l in current["labels"])
            if job.get("human_changes") and job.get("released_by"):
                await self.github.comment_once(number, "Updated acceptance criteria\n\n" + spec["acceptance"])
                if not in_progress:
                    await self.github.transition(number, "in-progress")
            elif not (in_progress and job.get("released_by")):
                login = await self.github.ready_by(current)
                if not login:
                    job.pop("released_by", None)
                    self.state.save(number, job)
                    self.state.record(number, "awaiting-ready", release=True)
                    return
                grant = await self.github.auto_grant(current, job.get("confirmed_auto") is True)
                job.update(released_by=login, auto_grant=grant)
                self.state.save(number, job)
                await self.github.transition(number, "in-progress", planned_issue=issue)
            self.worktrees.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                await workspace.git(cfg.path, "worktree", "add", "-b", branch, str(path), base)
            job.update(step="develop")
            self.state.save(number, job)
        while True:
            if self.state.paused:
                raise Paused("Manual pause")
            if job["step"] == "develop":
                if job.get("round", 0) > cfg.execution.max_review_correction_rounds:
                    await self.github.exhausted(number)
                    self.state.record(number, "blocked", release=True, error="Correction limit reached")
                    return
                if (await workspace.git(path, "rev-parse", "HEAD") != job["parent"]
                        or await workspace.git(path, "status", "--porcelain")):
                    raise RuntimeError("Preserved work needs inspection before another developer turn")
                worker = await self.invoke(number, "developer", path, {
                    "issue": instructions, "spec": spec, "feedback": job.get("feedback")})
                if missing := requirements.questions(worker.output):
                    return await self.needs_input(issue, missing, job)
                if worker.output["status"] != "complete":
                    raise RuntimeError("Worker blocked")
                summary = requirements.required_text(worker.output["summary"])
                limitations = requirements.required_text(worker.output["limitations"])
                validation = "Validation commands skipped."
                if policy.commands or policy.run_tests:
                    validation = requirements.required_text(await self.validate(path, policy))
                if not policy.run_tests:
                    validation += " Tests skipped."
                body = (f"{spec['scope']}\n\n{summary}\n\n{validation}\n\nLimitations: {limitations}"
                        + ("\n\nEligible for automatic merge after satisfactory AI review."
                           if job.get("auto_grant") else "\n\nA human must approve and merge this PR."))
                job.update(step="commit", worker=worker.session_id, body=body, validation=validation)
                self.state.save(number, job)
            if job["step"] == "commit":
                head = await workspace.git(path, "rev-parse", "HEAD")
                if head == job["parent"]:
                    head = await workspace.commit(path, branch, job["parent"], policy.generate_tests)
                elif await workspace.git(path, "rev-parse", head + "^") != job["parent"]:
                    raise RuntimeError("Unexpected commit after restart")
                if self.selected:
                    await workspace.verify_changes(path, job["parent"], head, self.selected)
                job.update(step="publish", head=head)
                self.state.save(number, job)
            head = job["head"]
            if job["step"] == "publish":
                self.state.record(number, "publishing", head=head, reviewed=None)
                if self.state.paused:
                    raise Paused("Manual pause")
                await self.publish(path, branch, head)
                if not job.get("pr"):
                    pr = await self.github.draft(number, branch, cfg.base_branch, job["body"])
                    job["pr"] = pr["number"]
                job.update(step="review")
                self.state.save(number, job)
            pr_id = job["pr"]
            if job["step"] == "review":
                self.state.record(number, "review", pr=pr_id)
                await self.github.transition(number, "review")
                await self.checked_draft(number)
                diff = await workspace.git(path, "diff", "--no-ext-diff", "--no-textconv",
                                           "--binary", base, head, strip=False)
                result = await self.invoke(number, "reviewer", path, {
                    "spec": spec, "head": head, "diff": diff, "validation": job["validation"]})
                if result.session_id in (job["worker"], job["planner"]):
                    raise RuntimeError("A fresh review session is required")
                requirements.review(result.output)
                job.update(step="feedback", feedback=result.output)
                self.state.save(number, job)
            if job["step"] == "feedback":
                feedback = job["feedback"]
                summary, comments = requirements.review(feedback)
                if self.state.paused:
                    raise Paused("Manual pause")
                await self.checked_draft(number)
                await self.github.publish(pr_id, head, summary, comments)
                self.state.record(number, feedback["verdict"], reviewed=head)
                if feedback["verdict"] == "changes_requested":
                    await self.github.transition(number, "changes-requested")
                    job.update(step="develop", round=job.get("round", 0) + 1, parent=head)
                    self.state.save(number, job)
                    continue
                job.update(step="promote")
                self.state.save(number, job)
            if job["step"] not in ("promote", "merging"):
                raise RuntimeError("Unexpected workflow checkpoint")
            pr = await self.checked_draft(number, allow_ready=True)
            for delay in (1, 2, 4):
                if pr.get("mergeable") is not None:
                    break
                await asyncio.sleep(delay)
                pr = await self.checked_draft(number, allow_ready=True)
            if pr.get("mergeable") is not True:
                raise RuntimeError("Mergeability not yet verified")
            if self.state.paused:
                raise Paused("Manual pause")
            if job.get("auto_grant") and cfg.github.allow_auto_accept:
                if await self.try_auto_merge(number, job, pr):
                    return
                pr = await self.checked_draft(number, allow_ready=True)
            await self.github.request_human(pr)
            await self.github.transition(number, "human-review")
            job.update(step="human")
            self.state.save(number, job)
            self.state.record(number, "human-review", release=True)
            return

    async def try_auto_merge(self, number: int, job: dict, pr: dict) -> bool:
        gh = self.github
        row = self.state.task(number)
        if (not gh.settings.allow_auto_accept or not job.get("auto_grant")
                or not job.get("released_by") or job.get("human_changes")
                or job["feedback"]["verdict"] != "satisfactory" or job["feedback"]["findings"]
                or row["reviewed"] != row["head"] or row["head"] != job["head"]
                or row["pr"] != job["pr"] or row["branch"] != f"ai/issue-{number}"):
            return False
        if pr["draft"]:
            await gh.set_draft(pr, False)
        repo = await gh.api.request("GET", gh.root)
        method = next((name for name, flag in (("merge", "allow_merge_commit"),
                      ("squash", "allow_squash_merge"), ("rebase", "allow_rebase_merge"))
                       if repo.get(flag) is True), None)
        if not method or await gh.human_changes(row["pr"], row["head"]):
            return False
        item = await gh.issue(number)
        if (requirements.fingerprint({k: item[k] for k in ("title", "body")}) != job["source"]
                or not any(l["name"] == "ai:review" for l in item["labels"])
                or await gh.auto_grant(item, job.get("confirmed_auto") is True) != job["auto_grant"]):
            return False
        pr = await self.checked_draft(number, allow_ready=True)
        if (pr.get("draft") is not False
                or any(l["name"] in ("ai:require-approval", "ai:human-review") for l in pr["labels"])):
            return False
        if pr.get("mergeable_state") == "unknown" or pr.get("mergeable") is None:
            self.state.record(number, "waiting-checks", release=True)
            return True
        if pr.get("mergeable") is not True or pr.get("mergeable_state") != "clean":
            return False
        if self.state.paused:
            raise Paused("Manual pause")
        job.update(step="merging")
        self.state.save(number, job)
        self.state.record(number, "merging")
        try:
            result = await gh.api.merge_reviewed(row["pr"], row["head"], method)
        except GitHubError as error:
            if error.status in (403, 405, 422):
                return False
            raise
        if result.get("merged") is not True:
            raise RuntimeError("GitHub did not confirm the merge")
        if not await self.reconcile_merge(number):
            self.state.record(number, "merging", release=True)
        return True

    async def reconcile_merge(self, number: int) -> bool:
        row = self.state.task(number)
        job = self.state.checkpoint(number)
        pr = await self.github.pull(row["pr"])
        if not pr["merged"]:
            return False
        actor = pr.get("merged_by") or {}
        if (job.get("step") != "merging" or not job.get("auto_grant")
                or job["feedback"]["verdict"] != "satisfactory"
                or pr["head"]["sha"] != row["reviewed"] or row["reviewed"] != job["head"]
                or pr["base"]["ref"] != self.config.base_branch or pr["number"] != job["pr"]
                or pr["head"]["ref"] != f"ai/issue-{number}"
                or pr["user"]["login"].lower() != self.github.bot.lower()
                or pr["head"]["repo"]["full_name"].lower() != self.config.github.repository.lower()
                or actor.get("type") != "Bot" or actor.get("login", "").lower() != self.github.bot.lower()):
            raise RuntimeError("Unable to verify automatic merge")
        await self.github.transition(number, "done")
        self.state.record(number, "auto-merged")
        self.state.record(number, "done", release=True)
        return True

    async def checked_draft(self, number: int, *, allow_ready: bool = False) -> dict:
        row = self.state.task(number)
        pr = await self.github.pull(row["pr"])
        if (pr["number"] != row["pr"] or pr["state"] != "open" or (not allow_ready and pr["draft"] is not True)
                or pr["user"]["login"].lower() != self.github.bot.lower()
                or pr["head"]["ref"] != row["branch"] or pr["head"]["sha"] != row["head"]
                or pr["base"]["ref"] != self.config.base_branch or pr["base"]["sha"] != row["base"]
                or pr["head"]["repo"]["full_name"].lower() != self.config.github.repository.lower()
                or pr.get("auto_merge") or pr.get("mergeable") is False):
            raise RuntimeError("Unverified draft, conflict or changed head/base")
        return pr

    async def observe(self, number: int):
        row = self.state.task(number)
        if not row or row["phase"] != "human-review":
            return
        pr = await self.github.pull(row["pr"])
        if (not row["reviewed"] or pr["head"]["sha"] != row["reviewed"]
                or pr["base"]["ref"] != self.config.base_branch or pr["number"] != row["pr"]
                or pr["user"]["login"].lower() != self.github.bot.lower()
                or pr["head"]["ref"] != row["branch"] or pr.get("auto_merge")
                or pr["head"]["repo"]["full_name"].lower() != self.config.github.repository.lower()
                or (not pr.get("merged") and pr["base"]["sha"] != row["base"])):
            job = self.state.checkpoint(number)
            if job.get("pr") and pr.get("state") == "open":
                job.update(step="refresh")
                self.state.save(number, job)
            self.state.record(number, "review-required", reviewed=None, release=True)
        elif await self.github.human_merge(pr, row["reviewed"]):
            await self.github.transition(number, "done")
            self.state.record(number, "done", release=True)
        elif pr["state"] == "open" and not pr["merged"] and self.state.files(number):
            changes = await self.github.human_changes(row["pr"], row["reviewed"])
            if changes:
                job = self.state.checkpoint(number)
                job.update(step="redraft", human_changes=changes, parent=row["head"], round=0,
                           feedback=None)
                self.state.save(number, job)
                self.state.record(number, "changes-requested", reviewed=None, release=True)
        elif pr.get("state") == "closed":
            self.state.record(number, "blocked", release=True, error="No verified human approval and merge")
