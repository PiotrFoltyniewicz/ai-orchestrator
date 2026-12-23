"""Local architect conversation with a separate, explicitly confirmed publishing step."""

import json
import secrets
from pathlib import Path

from .config import Config
from .edits import paths_for_run
from .github import GitHub
from .leases import lease, recover
from .planning import issue_body, ordered_tasks
from .providers.codex import isolated_provider
from .scheduler import Runner
from .state import State


def empty_chat() -> dict:
    return {"version": "", "messages": [], "files": [], "proposal": None, "published": {}}


async def architect(cfg: Config, db: Path, action: str, payload: dict) -> dict:
    db = db.resolve()
    if db.is_relative_to(cfg.path):
        raise ValueError("Keep the conversation database outside the checkout")
    db.parent.mkdir(exist_ok=True, parents=True)
    state = State(db, cfg.github.repository)
    try:
        if action == "history":
            return state.checkpoint(0) or empty_chat()
        with lease(db, 0):
            recover(db, state)
        with lease(db, "architect"):
            chat = state.checkpoint(0) or empty_chat()
            if payload.get("version") != chat["version"]:
                raise ValueError("Conversation changed. Reopen the Architect tab.")
            if payload.get("confirm") is not True:
                raise ValueError("Confirm this architect action")
            if action == "clear":
                chat = empty_chat()
            elif action == "publish":
                if cfg.github.authentication != "app" or payload.get("publish") != cfg.github.repository:
                    raise ValueError("Confirm the target GitHub App repository")
                if state.paused:
                    raise RuntimeError("Resume the project before publishing")
                await publish(cfg, state, chat, payload)
            elif action in ("send", "draft"):
                if chat.get("publishing"):
                    raise ValueError("Finish or clear the current publication first")
                state.claim_chat()
                try:
                    await discuss(cfg, state, chat, action, payload)
                finally:
                    state.record(0, "idle", release=True)
            else:
                raise ValueError("Unknown architect action")
            chat["version"] = secrets.token_hex(16)
            state.save_chat(chat)
            return chat
    finally:
        state.db.close()


async def discuss(cfg: Config, state: State, chat: dict, action: str, payload: dict):
    if cfg.agents["architect"].provider != "codex":
        raise ValueError("No matching live architect provider")
    files = payload.get("files", [])
    selected = paths_for_run(files, cfg.validation.generate_tests) if files != [] else ()
    messages = chat["messages"]
    if action == "send":
        text = payload.get("message")
        if (not isinstance(text, str) or not text.strip() or len(text) > 8000
                or "PRIVATE KEY-----" in text or "\0" in text):
            raise ValueError("Write a message up to 8,000 characters without secrets")
        messages.append({"role": "human", "text": text.strip()})
    elif not messages:
        raise ValueError("Discuss the feature with the architect first")
    previous = chat.get("proposal") or chat.get("previous")
    context = {"conversation": messages, "previous_proposal": previous}
    if len(json.dumps(context, ensure_ascii=False)) > 96000:
        raise ValueError("Conversation limit reached. Start a new conversation.")
    role = "brainstorm" if action == "send" else "propose"
    async with isolated_provider(cfg, selected) as provider:
        runner = Runner(cfg, state, {"codex": provider})
        result = await runner.invoke(0, role, cfg.path, context)
    if action == "send":
        messages.append({"role": "architect", "text": result.output["reply"]})
        chat.update(proposal=None, previous=previous, published={})
    else:
        tasks = result.output["tasks"]
        ordered_tasks(tasks, None, cfg.validation.generate_tests, preview=True)
        chat.update(proposal=result.output, previous=None, published={})
    chat["files"] = files
    chat.pop("policies", None)
    chat["complete"] = False


async def publish(cfg: Config, state: State, chat: dict, payload: dict):
    if not chat.get("proposal") or chat.get("complete"):
        raise ValueError("Generate a fresh issue preview first")
    tasks = chat["proposal"]["tasks"]
    scopes = payload.get("paths")
    if not isinstance(scopes, list) or len(scopes) != len(tasks):
        raise ValueError("Confirm the editable paths for every issue")
    policies = payload.get("policies", ["default"] * len(tasks))
    if (not isinstance(policies, list) or len(policies) != len(tasks)
            or any(p not in ("human", "auto", "default") for p in policies)
            or (not cfg.github.allow_auto_accept and any(p != "default" for p in policies))
            or (chat.get("publishing") and policies != chat.get("policies"))):
        raise ValueError("Invalid or changed merge policy")
    chat["policies"] = policies
    if chat.get("publishing") and scopes != [task["paths"] for task in tasks]:
        raise ValueError("Retry with the previously confirmed paths")
    for task, paths in zip(tasks, scopes):
        task["paths"] = paths
    order = ordered_tasks(tasks, None, cfg.validation.generate_tests)
    if any(t["questions"] for t in tasks) and not cfg.github.decision_makers:
        raise ValueError("Set product decision makers in project settings first")
    gh = GitHub.workflow(cfg.github, cfg.base_branch)
    await gh.verify_identity()
    await gh.ensure_labels()
    chat["publishing"] = True
    state.save_chat(chat)
    numbers = chat["published"]
    for index in order:
        if state.paused:
            raise RuntimeError("Publication paused")
        task = tasks[index - 1]
        deps = [numbers[str(dep)] for dep in task["dependencies"]]
        body = issue_body(None, task, deps)
        missing = task["questions"]
        policy = policies[index - 1]
        labels = {"human": "ai:require-approval", "auto": "ai:auto-accept"}
        options = {"policy": labels[policy]} if policy in labels else {}
        child = await gh.create_issue(task["title"], body, key=f"chat/{chat['version']}/{index}",
                                      needs_input=bool(missing), **options)
        if child["state"] != "open" or not child["body"].startswith(body + "\n\n"):
            raise RuntimeError("An existing issue changed during publication")
        number = child["number"]
        numbers[str(index)] = number
        state.save_chat(chat)
        data = {"required": deps, "confirmed_auto": policy == "auto"}
        if missing:
            comment = await gh.questions(child, missing)
            data.update(step="answer", questions=missing, after=comment)
        state.enqueue(number, tuple(task["paths"]), data,
                      phase="needs-input" if missing else "awaiting-ready")
    chat.update(publishing=False, complete=True)
