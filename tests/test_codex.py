"""Replay a small subset of the installed stdio protocol without running Codex."""

import asyncio
import json
import time
import unittest
from unittest.mock import AsyncMock, Mock

from orchestrator.providers.codex import AppServer


MODEL = {"model": "fixture", "supportedReasoningEfforts": [{"reasoningEffort": "low"}]}


def quota(used):
    return {"ordinaryUsageAllowed": True, "rateLimits": {
        "primary": {"usedPercent": used, "windowDurationMins": 60,
                    "resetsAt": int(time.time()) + 600}}}


def response(number, result):
    return {"id": number, "result": result}


def event(method, **params):
    return {"method": method, "params": params}


thread = response(1, {"thread": {"id": "T"}, "model": MODEL["model"], "modelProvider": "openai",
                      "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"})
turn = response(3, {"turn": {"id": "A"}})


class Protocol(unittest.IsolatedAsyncioTestCase):
    def replay(self, *messages):
        process = Mock()
        process.stdin.drain = AsyncMock()
        process.stdout = asyncio.StreamReader()
        for message in messages:
            process.stdout.feed_data(json.dumps(message).encode() + b"\n")
        process.stdout.feed_eof()
        self.sent = process.stdin.write.call_args_list
        return AppServer(process)

    async def test_result_can_arrive_before_rpc_response(self):
        item = event("item/completed", threadId="T", turnId="A",
                     item={"type": "agentMessage", "text": '{"result":"ok"}'})
        rpc = self.replay(thread, response(2, quota(0)), item, turn,
                          event("turn/completed", threadId="T", turn={"id": "A", "status": "completed"}))
        self.assertEqual(await rpc.probe_turn(MODEL, interrupt=False), "structured output verified")
        params = json.loads(self.sent[-1].args[0])["params"]
        self.assertEqual(params["model"], MODEL["model"])
        self.assertIn("outputSchema", params)

    async def test_update_forces_full_refresh_and_interrupt(self):
        rpc = self.replay(thread, response(2, quota(0)), turn,
                          event("account/rateLimits/updated", rateLimits={}),
                          response(4, quota(98)), response(5, {}))
        with self.assertRaisesRegex(RuntimeError, "reserve"):
            await rpc.probe_turn(MODEL, interrupt=False)
        self.assertEqual([json.loads(call.args[0])["method"] for call in self.sent],
                         ["thread/start", "account/rateLimits/read", "turn/start",
                          "account/rateLimits/read", "turn/interrupt"])

    async def test_interrupt_waits_for_matching_notification(self):
        rpc = self.replay(thread, response(2, quota(0)), turn, response(4, {}),
                          event("turn/completed", threadId="T", turn={"id": "B", "status": "completed"}),
                          event("turn/completed", threadId="T", turn={"id": "A", "status": "interrupted"}))
        self.assertEqual(await rpc.probe_turn(MODEL, interrupt=True), "interrupted")

    async def test_unknown_usage_prevents_turn(self):
        rpc = self.replay(thread, response(2, dict(quota(0), ordinaryUsageAllowed=None)))
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            await rpc.probe_turn(MODEL, interrupt=False)
        self.assertEqual(len(self.sent), 2)

    async def test_server_approval_request_denied(self):
        rpc = self.replay({"method": "item/commandExecution/requestApproval", "id": 8})
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            await rpc.receive()
        self.assertIn("error", json.loads(self.sent[0].args[0]))
