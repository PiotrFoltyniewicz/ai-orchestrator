"""Shared operations for the command line and optional dashboard."""

import tempfile
from dataclasses import asdict
from pathlib import Path

from .budget import Budget
from .config import Config
from .providers.codex import connect
from .state import State
from .workspace import baseline, git


async def check_repository(config: Config) -> dict:
    sha = await baseline(config.path, config.base_branch)
    remote = await git(config.path, "remote", "get-url", "origin")
    repo = config.github.repository.lower()
    if remote.lower().removesuffix(".git") not in (
            f"https://github.com/{repo}", f"git@github.com:{repo}"):
        raise ValueError("Origin does not match configured GitHub repository")
    return {"base_sha": sha, "local_checks": "passed"}


def project_state(config: Config, db: Path, action: str) -> dict:
    db = db.resolve()
    if db.is_relative_to(config.path):
        raise ValueError("Keep state outside the target checkout")
    if action == "status" and not db.exists():
        return {"paused": False, "tasks": []}
    db.parent.mkdir(exist_ok=True, parents=True)
    state = State(db, config.github.repository)
    try:
        if action in ("pause", "resume"):
            state.pause(action == "pause")
        return {"paused": state.paused, "tasks": state.status()}
    finally:
        state.db.close()


async def inspect_codex(config: Config | None, *, turns: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as empty:
        async with connect(Path(empty)) as rpc:
            models = await rpc.models()
            catalog = [
                {"id": m["id"], "model": m["model"], "default": m["isDefault"],
                 "efforts": [e["reasoningEffort"] for e in m["supportedReasoningEfforts"]]}
                for m in models]
            options = {m["id"]: m["efforts"] for m in catalog}
            budget = config.budget if config else Budget()
            usage = await rpc.usage()
            result = {
                "authentication": "chatgpt", "models": catalog, "usage": asdict(usage),
                "blocked": budget.block_reason(usage, in_flight=1), "max_age": budget.max_age,
                "unsupported": [role for role, agent in config.agents.items()
                                if agent.provider != "codex" or
                                agent.reasoning not in options.get(agent.model, [])] if config else [],
            }
            if turns:
                default, = [model for model in models if model["isDefault"]]
                result["turns"] = [await rpc.probe_turn(default, interrupt=stop)
                                   for stop in (False, True)]
                result["updates"] = rpc.updates
            return result
