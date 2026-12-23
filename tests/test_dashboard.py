import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from orchestrator.config import load
from orchestrator.controls import project_state
from orchestrator.dashboard import Dashboard, Server, settings
from orchestrator.state import State


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.config = self.directory / "config.local.yaml"
        self.db = self.directory / "tasks.db"
        self.app = Dashboard(self.config, self.db)
        self.values = settings(load(Path("examples/project.yaml")))
        self.values["project"]["path"] = str(self.directory / "checkout")

    def save(self, revision=""):
        return self.app.dispatch("save", {"settings": self.values, "revision": revision})

    def test_setup_shares_cli_pause_and_history(self):
        self.assertIsNone(self.app.dispatch("status", {})["settings"])
        result = self.save()
        self.assertFalse(result["paused"])
        self.assertFalse(self.db.exists())
        cfg = load(self.config)
        self.assertFalse(cfg.validation.run_tests)
        self.assertFalse(cfg.validation.generate_tests)
        self.assertFalse(cfg.path.exists())
        revision = {"revision": result["revision"]}
        self.assertTrue(self.app.dispatch("pause", revision)["paused"])
        self.assertTrue(project_state(cfg, self.db, "status")["paused"])
        self.assertFalse(self.app.dispatch("resume", revision)["paused"])
        state = State(self.db, cfg.github.repository)
        try:
            self.assertTrue(state.claim(4))
            state.record(4, "review", pr=5, head="abc")
        finally:
            state.db.close()
        self.assertEqual(self.app.dispatch("status", {})["tasks"][0]["pr"], 5)

    def test_explicit_run_consent_and_private_settings(self):
        self.values["github"].update(protection="application", decision_makers=["Product"])
        self.values["execution"]["max_parallel_workers"] = 2
        result = self.save()
        cfg = load(self.config)
        self.assertEqual(cfg.github.decision_makers, ("product",))
        self.assertEqual(cfg.github.protection, "application")
        self.assertEqual(cfg.execution.max_parallel_workers, 2)
        payload = {"revision": result["revision"], "files": ["a.py"], "issue": 3}
        with patch("orchestrator.dashboard.run_issue", return_value={"phase": "planned"}) as run:
            for action in ("plan", "cycle", "run", "preview", "labels"):
                with self.assertRaises(ValueError):
                    self.app.dispatch(action, payload)
            with self.assertRaises(ValueError):
                self.app.dispatch("run", dict(payload, confirm=True, publish="wrong/repo"))
            run.assert_not_called()
            self.app.dispatch("plan", dict(payload, confirm=True, publish=cfg.github.repository))
            self.assertTrue(run.await_args.kwargs["feature"])
        with self.assertRaises(ValueError):
            self.app.dispatch("preview-details", dict(payload, issue=99))

    def test_folder_picker_has_no_browser_supplied_arguments(self):
        with patch("orchestrator.dashboard.choose_folder", return_value="selected") as picker:
            answer = self.app.dispatch("browse", {"revision": "", "path": "ignored"})
            picker.assert_called_once_with()
            self.assertEqual(answer, {"path": "selected"})

    def test_preserve_advanced_settings_and_hide_commands(self):
        self.save()
        text = self.config.read_text().replace("validation:", "validation:\n  commands: [[lint, private]]")
        self.config.write_text(text + "execution:\n  poll_seconds: 14\n", encoding="utf-8")
        snapshot = self.app.dispatch("status", {})
        self.assertNotIn("private", json.dumps(snapshot))
        self.values = snapshot["settings"]
        self.values["validation"]["generate_tests"] = True
        self.save(snapshot["revision"])
        cfg = load(self.config)
        self.assertEqual(cfg.validation.commands, (("lint", "private"),))
        self.assertEqual(cfg.execution.poll_seconds, 14)
        self.assertTrue(cfg.validation.generate_tests)
        self.assertFalse(cfg.validation.run_tests)

    def test_reject_stale_state_and_untrusted_commands(self):
        snapshot = self.save()
        previous = self.config.read_bytes()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.save()
        self.values["validation"]["commands"] = [["anything"]]
        with self.assertRaisesRegex(ValueError, "validation"):
            self.save(snapshot["revision"])
        self.assertEqual(self.config.read_bytes(), previous)
        with self.assertRaises(ValueError):
            self.app.dispatch("pause", {"revision": ""})

    def test_reject_invalid_settings_and_db_switch(self):
        self.values["github"]["authorized_reviewers"] = [self.values["github"]["bot"]]
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.config.exists())
        self.values["github"]["authorized_reviewers"] = ["reviewer"]
        snapshot = self.save()
        self.app.dispatch("pause", snapshot)
        self.values["github"]["owner"] = "different"
        with self.assertRaisesRegex(ValueError, "different repository"):
            self.save(snapshot["revision"])
        self.assertTrue(self.app.dispatch("status", {})["paused"])

    def test_http_access_and_read_only_checks(self):
        with Server(self.app) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def request(path, headers=None, body=None):
                    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
                    try:
                        conn.request("GET" if body is None else "POST", path,
                                     json.dumps(body) if body is not None else None, headers or {})
                        response = conn.getresponse()
                        return response.status, response.read()
                    finally:
                        conn.close()

                for path in ("/", "/app.js", "/style.css", "/branch.svg"):
                    code, body = request(path)
                    self.assertEqual(code, 200)
                    self.assertNotIn(server.key.encode(), body)
                self.assertEqual(request("/../config.local.yaml")[0], 404)
                headers = {"Content-Type": "application/json", "Origin": server.origin,
                           "X-Session": server.key}
                for field, value in (("Host", "other"), ("Origin", "https://other.invalid"),
                                     ("Content-Type", "text/plain"), ("X-Session", "invalid")):
                    invalid = {**headers, field: value}
                    self.assertEqual(request("/api/save", invalid, {})[0], 403)
                with patch("orchestrator.dashboard.inspect_codex", return_value={}) as codex:
                    self.assertEqual(request("/api/codex", headers, {"revision": "", "turns": True})[0], 200)
                    codex.assert_awaited_once_with(None)
                self.assertEqual(request("/api/dispatch", headers, {"revision": ""})[0], 400)
                self.assertFalse(self.config.exists())
            finally:
                server.shutdown()
                thread.join()
