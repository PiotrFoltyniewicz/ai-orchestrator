"""Single-flight, stdio Codex App Server adapter. No raw RPC logging."""

import asyncio
import json
import os
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from time import time

from orchestrator.budget import Budget, Usage, Window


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
        return parse_limits(data, observed)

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
        budget = Budget()
        reason = budget.block_reason(await self.usage(), in_flight=1)
        if reason:
            raise RuntimeError(reason)
        schema = {"type": "object", "properties": {"result": {"type": "string"}},
                  "required": ["result"], "additionalProperties": False}
        prompt = 'Return {"result":"ok"} only. Do not use any tools or access files.'
        effort = model["supportedReasoningEfforts"][0]["reasoningEffort"]
        started = await self.call("turn/start", threadId=thread, model=selected, effort=effort,
                                  serviceTierForTurn="default", outputSchema=schema,
                                  input=[{"type": "text", "text": prompt}])
        turn = started["turn"]["id"]
        cancelled = False
        try:
            if interrupt:
                await self.call("turn/interrupt", threadId=thread, turnId=turn)
                cancelled = True
            async with asyncio.timeout(90):
                result = None
                next_poll = time() + 10
                while True:
                    if not cancelled and time() >= next_poll:
                        reason = budget.block_reason(await self.usage(), in_flight=1)
                        if reason:
                            raise RuntimeError(reason)
                        next_poll = time() + 10
                    try:
                        async with asyncio.timeout(10):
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
                        if interrupt and status == "interrupted":
                            return status
                        if not interrupt and status == "completed" and result:
                            if json.loads(result) == {"result": "ok"}:
                                return "structured output verified"
                        raise RuntimeError("Unexpected probe result")
        except BaseException:
            if not cancelled:
                await self.call("turn/interrupt", threadId=thread, turnId=turn)
            raise


@asynccontextmanager
async def connect(cwd: Path):
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "USERPROFILE",
               "HOME", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "CODEX_HOME"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    process = await asyncio.create_subprocess_exec(
        "codex", "app-server", "--stdio", "--forced-login-method", "chatgpt",
        cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
    try:
        rpc = AppServer(process)
        await rpc.call("initialize", clientInfo={"name": "ai_orchestrator", "version": "0.1.0"})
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
