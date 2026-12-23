"""Convert an explicitly selected feature into a bounded, checked issue graph."""

from graphlib import TopologicalSorter

from . import requirements
from .edits import paths_for_run
from .scheduler import Scheduler


def ordered_tasks(tasks: list[dict], allowed: tuple[str, ...] | None, generate_tests: bool,
                  *, preview: bool = False) -> tuple[int, ...]:
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 12:
        raise ValueError("Expected 1–12 implementation issues")
    graph = {}
    for index, task in enumerate(tasks, 1):
        requirements.required_text(task["title"])
        paths = () if preview and task["paths"] == [] else paths_for_run(task["paths"], generate_tests)
        if allowed is not None and not set(paths) <= set(allowed):
            raise ValueError("Feature exceeds the approved file scope")
        if allowed is None and task["status"] == "needs-input" and requirements.questions(task):
            dependencies = requirements.dependencies(index, dict(task, status="complete", questions=[]))
        else:
            dependencies = requirements.dependencies(index, task)
        if any(dep > len(tasks) for dep in dependencies):
            raise ValueError("Unknown task dependency")
        graph[index] = dependencies
    return tuple(TopologicalSorter(graph).static_order())


def issue_body(parent: int | None, task: dict, dependencies: list[int]) -> str:
    fields = ("objective", "scope", "non_goals", "context", "constraints", "acceptance",
              "deliverables", "complexity", "validation")
    sections = [f"Part of #{parent}"] if parent else []
    if task["questions"]:
        sections.append("### Human input required\n" +
                        "\n".join(f"{i}. {q}" for i, q in enumerate(task["questions"], 1))
                        + "\n\nA product decision maker must reply with `/answer` and the decisions.")
    else:
        sections.append("Specification complete. Awaiting a human to apply `ai:ready`.")
    sections.extend(f"### {key.replace('_', ' ').capitalize()}\n{task[key]}" for key in fields)
    sections.append("### Files\n" + ", ".join(task["paths"]))
    sections.append("### Dependencies\n" + (", ".join(f"#{n}" for n in dependencies) or "None"))
    return "\n\n".join(sections)


async def plan_feature(flow: Scheduler, issue: dict, job: dict):
    n = issue["number"]
    state, gh = flow.state, flow.github
    request = {"title": issue["title"], "body": issue["body"]}
    if job.setdefault("source", requirements.fingerprint(request)) != requirements.fingerprint(request):
        raise RuntimeError("Feature changed during planning")
    if job.get("step") == "asking":
        return await flow.needs_input(issue, job["questions"], job)
    if job.get("step") == "answer":
        answers = await gh.answers(n, job["after"])
        if not answers:
            state.record(n, "needs-input", release=True)
            return
        job.setdefault("answers", []).extend(answers)
        job.update(after=max(a["id"] for a in answers), step="plan")
        state.save(n, job)
    if job.get("step", "plan") == "plan":
        request.update(answers=job.get("answers", []), questions=job.get("questions", []))
        plan = (await flow.invoke(n, "planner", flow.config.path, request)).output
        if missing := requirements.questions(plan):
            return await flow.needs_input(issue, missing, job)
        if plan["status"] != "complete":
            raise ValueError("Incomplete feature plan")
        order = ordered_tasks(plan["tasks"], flow.selected, flow.config.validation.generate_tests)
        job.update(step="creating", order=order, plan=plan, children={})
        state.save(n, job)
    if job["step"] == "creating":
        for index in job["order"]:
            task = job["plan"]["tasks"][index - 1]
            deps = [job["children"][str(dep)] for dep in task["dependencies"]]
            body = issue_body(n, task, deps)
            key = f"feature/{n}/{index}"
            if str(index) not in job["children"]:
                child = await gh.create_issue(task["title"], body, key=key)
                if child["state"] != "open" or not child["body"].startswith(body + "\n\n"):
                    raise RuntimeError("Previously created child issue changed")
                job["children"][str(index)] = child["number"]
                state.save(n, job)
        for index in job["order"]:
            task = job["plan"]["tasks"][index - 1]
            deps = [job["children"][str(dep)] for dep in task["dependencies"]]
            state.enqueue(job["children"][str(index)], tuple(task["paths"]), {"required": deps},
                          phase="awaiting-ready")
        numbers = ", ".join("#" + str(job["children"][str(i)]) for i in job["order"])
        await gh.comment_once(n, job["plan"]["summary"] + "\n\nImplementation issues: " + numbers)
        await gh.transition(n, "in-progress")
        job.update(step="planned")
        state.save(n, job)
    state.record(n, "planned", release=True)
