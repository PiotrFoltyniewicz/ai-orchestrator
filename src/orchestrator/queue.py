"""Poll explicitly enrolled jobs. A public label alone never authorizes dispatch."""

import asyncio
from pathlib import Path

from .config import Config
from .github import GitHub
from .leases import lease, recover
from .state import State
from .workflow import observe, run_issue, transient


async def cycle(cfg: Config, db: Path) -> list[dict]:
    db = db.resolve()
    if db.is_relative_to(cfg.path):
        raise ValueError("Keep state outside the checkout")
    if not db.exists():
        return []
    state = State(db, cfg.github.repository)
    try:
        if state.paused:
            return []
        with lease(db, 0):
            recover(db, state)
        batch = [r for r in state.status() if r["issue"] > 0 and not r["claimed"]
                 and r["phase"] not in ("blocked", "done")
                 and (r["phase"] != "review-required" or state.checkpoint(r["issue"]).get("step") == "refresh")]
        slots = asyncio.Semaphore(cfg.execution.max_parallel_workers)

        async def process(row):
            n = row["issue"]
            async with slots:
                if state.paused:
                    return
                try:
                    if row["phase"] == "human-review":
                        with lease(db, n):
                            gh = GitHub.workflow(cfg.github, cfg.base_branch)
                            await observe(cfg, state, gh, db, n)
                    elif row["phase"] == "planned":
                        with lease(db, n):
                            children = state.checkpoint(n)["children"].values()
                            if children and all(state.task(c)["phase"] == "done" for c in children):
                                gh = GitHub.workflow(cfg.github, cfg.base_branch)
                                await gh.verify_identity()
                                await gh.transition(n, "done")
                                state.record(n, "done", release=True)
                    elif files := state.files(n):
                        await run_issue(cfg, db, n, list(files))
                    else:
                        return
                except BlockingIOError:
                    return {"issue": n, "phase": "busy"}
                except Exception as exc:
                    reason = str(exc) if type(exc) in (ValueError, RuntimeError) else type(exc).__name__
                    return {"issue": n, "error": reason, "transient": transient(exc)}
                result = state.task(n)
                return {"issue": n, "phase": result["phase"]}

        results = await asyncio.gather(*(process(row) for row in batch))
        return [r for r in results if r]
    finally:
        state.db.close()


async def watch(cfg: Config, db: Path, report):
    failures = 0
    while True:
        results = await cycle(cfg, db)
        report(results)
        failures = failures + 1 if any(r.get("transient") for r in results) else 0
        if failures > cfg.execution.max_retries:
            raise RuntimeError("Too many transient failures. Check the connection.")
        await asyncio.sleep(cfg.execution.poll_seconds * 2 ** min(failures, 5))
