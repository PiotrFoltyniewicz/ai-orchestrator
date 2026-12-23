"""Single-flight, stdio Codex App Server adapter. No raw RPC logging."""

import asyncio
import json
import os
import tempfile
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic, time

from orchestrator.budget import Budget, Usage, Window
from orchestrator.edits import apply_edits, paths_for_run, snapshot
from orchestrator.workspace import git
from .base import Paused, Request, Result
from . import roles


def parse_limits(data: dict, observed: float) -> Usage:
    primary = data["rateLimits"]
    buckets = data.get("rateLimitsByLimitId")
    if buckets is None:
        buckets = {primary.get("limitId") or "default": primary}
    if not isinstance(buckets, dict) or not buckets:
        raise ValueError("Missing quota buckets")
    entries = list(buckets.items())
    if primary not in buckets.values():
        entries.append(("<legacy>", primary))
    windows = []
    allowed = data.get("ordinaryUsageAllowed")
    for name, bucket in entries:
        if not isinstance(bucket, dict):
            raise ValueError("Malformed quota bucket")
        if bucket.get("rateLimitReachedType") or bucket.get("spendControlReached") is True:
            allowed = False
        if bucket.get("individualLimit") is not None:
            allowed = None  # Spend caps need their own policy.
        if bucket.get("primary") is None:
            allowed = None
        for key in ("primary", "secondary"):
            window = bucket.get(key)
            if window is not None:
                windows.append(Window(f"{name}/{key}", window["usedPercent"],
                                      window.get("windowDurationMins"), window.get("resetsAt")))
    return Usage(observed, tuple(windows), allowed)


class AppServer:
    def __init__(self, process: asyncio.subprocess.Process):
        self.process = process
        self.sequence = 0
        self.pending = deque()
        self.updates = 0
        self.last_usage = None

    async def send(self, message: dict):
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def receive(self) -> dict:
        line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("App Server disconnected")
        message = json.loads(line)
        if "method" in message and "id" in message:
            await self.send({"id": message["id"], "error": {
                "code": -32601, "message": "Client actions are disabled"}})
            raise RuntimeError("App Server requested a disabled action")
        if message.get("method") == "account/rateLimits/updated":
            self.updates += 1
        return message

    async def call(self, method: str, **params) -> dict:
        self.sequence += 1
        async with asyncio.timeout(30):
            await self.send({"id": self.sequence, "method": method, "params": params})
            while True:
                message = await self.receive()
                if message.get("id") == self.sequence:
                    if "error" in message:
                        code = message["error"].get("code")
                        raise RuntimeError(f"{method} failed (RPC {code})")
                    return message["result"]
                if message.get("method") in ("item/completed", "turn/completed",
                                              "account/rateLimits/updated"):
                    self.pending.append(message)

    async def models(self) -> list[dict]:
        cursor = None
        models = []
        while True:
            page = await self.call("model/list", cursor=cursor, includeHidden=False)
            models.extend(m for m in page["data"] if not m["hidden"])
            cursor = page.get("nextCursor")
            if not cursor:
                return models

    async def usage(self) -> Usage:
        observed = time()
        data = await self.call("account/rateLimits/read", excludeResetCreditDetails=True)
        self.last_usage = parse_limits(data, observed)
        return self.last_usage

    async def enforce(self, budget: Budget, in_flight: int):
        try:
            usage = await self.usage()
        except (OSError, RuntimeError, TypeError, KeyError, ValueError) as error:
            raise Paused("Telemetry unavailable") from error
        if reason := budget.block_reason(usage, in_flight=in_flight):
            raise Paused(reason)

    async def probe_turn(self, model: dict, *, interrupt: bool) -> str:
        """Only fixed input in an empty directory. Never run a target worker here."""
        selected = model["model"]
        session = await self.call("thread/start", ephemeral=True, model=selected,
                                  sandbox="read-only", approvalPolicy="never")
        sandbox = session["sandbox"]
        if (session["model"] != selected or session["modelProvider"] != "openai"
                or session["approvalPolicy"] != "never" or sandbox["type"] != "readOnly"
                or sandbox.get("networkAccess", False) is not False):
            raise RuntimeError("Unexpected thread configuration")
        thread = session["thread"]["id"]
        schema = {"type": "object", "properties": {"result": {"type": "string"}},
                  "required": ["result"], "additionalProperties": False}
        prompt = 'Return {"result":"ok"} only. Do not use any tools or access files.'
        effort = model["supportedReasoningEfforts"][0]["reasoningEffort"]
        result = await self.turn(thread, selected, effort, prompt, schema, Budget(), 10, 90, interrupt)
        if interrupt:
            return "interrupted"
        if result != {"result": "ok"}:
            raise RuntimeError("Unexpected probe result")
        return "structured output verified"

    async def turn(self, thread: str, selected: str, effort: str, prompt: str, schema: dict,
                   budget: Budget, poll: int, timeout: int, interrupt: bool = False,
                   in_flight: int = 1) -> dict:
        await self.enforce(budget, in_flight)
        started = await self.call("turn/start", threadId=thread, model=selected, effort=effort,
                                  serviceTierForTurn="default", outputSchema=schema,
                                  input=[{"type": "text", "text": prompt}])
        turn = started["turn"]["id"]
        cancelled = False
        try:
            if interrupt:
                await self.call("turn/interrupt", threadId=thread, turnId=turn)
                cancelled = True
            async with asyncio.timeout(timeout):
                result = None
                next_poll = monotonic() + poll
                while True:
                    if not cancelled and monotonic() >= next_poll:
                        await self.enforce(budget, in_flight)
                        next_poll = monotonic() + poll
                    try:
                        async with asyncio.timeout(poll if cancelled else max(.01, next_poll - monotonic())):
                            msg = self.pending.popleft() if self.pending else await self.receive()
                    except TimeoutError:
                        continue
                    params = msg.get("params", {})
                    if msg.get("method") == "account/rateLimits/updated":
                        next_poll = 0
                    if params.get("threadId") != thread:
                        continue
                    if msg["method"] == "item/completed" and params["turnId"] == turn:
                        item = params["item"]
                        if item["type"] == "agentMessage":
                            result = item["text"]
                    if msg["method"] == "turn/completed" and params["turn"]["id"] == turn:
                        status = params["turn"]["status"]
                        cancelled = True  # Terminal event. Never interrupt a completed turn.
                        if interrupt and status == "interrupted":
                            return {}
                        if not interrupt and status == "completed" and result:
                            return json.loads(result)
                        raise RuntimeError("Codex did not complete with structured output")
        except BaseException:
            if not cancelled:
                await self.call("turn/interrupt", threadId=thread, turnId=turn)
            raise


class CodexProvider:
    """One tool-free session per role. No access to the Git checkout or credentials."""

    def __init__(self, rpc: AppServer, catalog: list[dict], paths: tuple[str, ...],
                 budget: Budget, poll: int):
        self.rpc = rpc
        self.catalog = {m["id"]: m for m in catalog}
        self.paths = paths
        self.budget = budget
        self.poll = poll
        self.in_flight = 1
        self.active = False

    async def usage(self):
        # During a turn the single stdio reader polls and handles sparse notifications.
        return self.rpc.last_usage if self.active else await self.rpc.usage()

    async def execute(self, request: Request) -> Result:
        if self.active:
            raise RuntimeError("One simultaneous turn is supported")
        agent = request.agent
        discussion = request.role in ("brainstorm", "propose")
        if self.paths or not discussion:
            paths_for_run(list(self.paths), request.validation.generate_tests)
        model = self.catalog.get(agent.model)
        if not model or agent.reasoning not in {e["reasoningEffort"] for e in model["supportedReasoningEfforts"]}:
            raise ValueError("Unsupported role model or effort")
        files = {}
        if self.paths:
            ref = await git(request.workspace, "rev-parse", "HEAD")
            if request.role == "reviewer" and request.context.get("head") != ref:
                raise RuntimeError("Review head changed")
            files = await snapshot(request.workspace, ref, self.paths)
        payload = {"task": request.context, "files": files, "editable": [] if discussion else self.paths,
                   "generate_tests": request.validation.generate_tests,
                   "run_tests": request.validation.run_tests}
        self.active = True
        try:
            session = await self.rpc.call(
                "thread/start", model=model["model"], ephemeral=True, isolatedDynamicTools=True,
                dynamicTools=[], environments=[], sandbox="read-only", approvalPolicy="never",
                allowProviderModelFallback=False, baseInstructions=roles.BASE,
                developerInstructions=roles.PROMPTS[request.role])
            if (session.get("isolatedDynamicTools") is not True or session.get("instructionSources") != []
                    or session["modelProvider"] != "openai" or session["model"] != model["model"]
                    or session["approvalPolicy"] != "never" or session["sandbox"]["type"] != "readOnly"
                    or session["sandbox"].get("networkAccess", False) is not False):
                raise RuntimeError("Codex could not confirm isolated execution")
            thread = session["thread"]["id"]
            if request.on_session:
                request.on_session(thread)
            output = await self.rpc.turn(thread, model["model"], agent.reasoning,
                                         json.dumps(payload, ensure_ascii=False), roles.SCHEMAS[request.role],
                                         self.budget, self.poll, request.timeout_seconds,
                                         in_flight=self.in_flight)
            roles.validate(request.role, output)
            if request.writable:
                if await git(request.workspace, "rev-parse", "HEAD") != ref:
                    raise RuntimeError("Worktree head changed")
                apply_edits(request.workspace, self.paths, files, output.pop("files"))
            return Result(thread, output)
        finally:
            self.active = False


@asynccontextmanager
async def isolated_provider(config, paths):
    with tempfile.TemporaryDirectory() as empty:
        async with connect(Path(empty), isolated=True) as rpc:
            provider = CodexProvider(rpc, await rpc.models(), paths, config.budget, config.execution.poll_seconds)
            provider.in_flight = config.execution.max_parallel_workers
            yield provider


@asynccontextmanager
async def connect(cwd: Path, *, isolated: bool = False):
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "USERPROFILE",
               "HOME", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "CODEX_HOME"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    restrictions = ["--disable", "hooks", "--disable", "apps", "--disable", "shell_tool"] if isolated else []
    process = await asyncio.create_subprocess_exec(
        "codex", "app-server", "--stdio", "--forced-login-method", "chatgpt",
        *restrictions,
        cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
    try:
        rpc = AppServer(process)
        await rpc.call("initialize", clientInfo={"name": "ai_orchestrator", "version": "0.1.0"},
                       capabilities={"experimentalApi": isolated})
        await rpc.send({"method": "initialized"})
        account = (await rpc.call("account/read", refreshToken=False)).get("account")
        if not account or account.get("type") != "chatgpt":
            raise RuntimeError("A ChatGPT login is required")
        yield rpc
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            process.kill()
            await process.wait()
