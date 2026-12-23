"""Loopback-only dashboard. Browser requests never contain GitHub credentials."""

import asyncio
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import webbrowser
from dataclasses import asdict
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from .config import Config, parse
from .controls import check_repository, inspect_codex, project_state
from .github import GitHub, GitHubError
from .preview import details, preview
from .workflow import run_issue
from .queue import cycle
from .architect import architect


ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/architect.js": ("architect.js", "text/javascript"),
          "/style.css": ("style.css", "text/css"), "/branch.svg": ("branch.svg", "image/svg+xml")}


def choose_folder(*, key: bool = False) -> str:
    # Run a fixed picker in its own UI thread without inheriting credentials.
    if sys.platform == "win32":
        exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$picker = New-Object System.Windows.Forms.FolderBrowserDialog
$picker.Description = 'Select Git checkout'
$picker.ShowNewFolderButton = $false
if ($picker.ShowDialog() -eq 'OK') {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    ConvertTo-Json -InputObject $picker.SelectedPath -Compress
}
$picker.Dispose()
"""
        if key:
            script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$picker = New-Object System.Windows.Forms.OpenFileDialog
$picker.Title = 'Select GitHub App private key'
$picker.Filter = 'PEM files (*.pem)|*.pem'
if ($picker.ShowDialog() -eq 'OK') {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    ConvertTo-Json -InputObject $picker.FileName -Compress
}
$picker.Dispose()
"""
        command = [str(exe), "-NoProfile", "-STA", "-Command", script]
    else:
        script = """
import json
import sys
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
root.attributes("-topmost", True)
choice = (filedialog.askopenfilename(parent=root, title="Select GitHub App private key",
                                    filetypes=[("PEM files", "*.pem")]) if sys.argv[1] == "key"
          else filedialog.askdirectory(parent=root, title="Select Git checkout", mustexist=True))
print(json.dumps(choice))
root.destroy()
"""
        command = [sys.executable, "-I", "-c", script, "key" if key else "folder"]
    allowed = {"SYSTEMROOT", "WINDIR", "PATH", "USERPROFILE", "HOME", "TEMP", "TMP",
               "DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    try:
        result = subprocess.run(command, env=env, capture_output=True, check=True, timeout=300)
        return json.loads(result.stdout) if result.stdout.strip() else ""
    except (subprocess.SubprocessError, OSError, ValueError):
        raise RuntimeError("Picker unavailable. Paste your local path instead.") from None


def settings(config: Config) -> dict:
    return {
        "project": {"path": str(config.path), "base_branch": config.base_branch},
        "github": {k: v for k, v in asdict(config.github).items() if v is not None},
        "agents": {role: asdict(agent) for role, agent in config.agents.items()},
        "budget": {"reserve_percent": config.budget.reserve,
                   "safety_buffer_percent": config.budget.buffer},
        "execution": {"max_parallel_workers": config.execution.max_parallel_workers,
                      "poll_seconds": config.execution.poll_seconds},
        "validation": {"generate_tests": config.validation.generate_tests,
                       "run_tests": config.validation.run_tests},
    }


class Dashboard:
    def __init__(self, path: Path, db: Path):
        self.path = path.absolute()
        self.db = db.resolve()
        self.lock = threading.Lock()

    def read(self) -> tuple[Config | None, str]:
        if not self.path.exists():
            return None, ""
        data = self.path.read_bytes()
        return parse(data.decode("utf-8"), self.path), sha256(data).hexdigest()

    def save(self, values: dict, current: Config | None):
        if self.path.is_symlink() or self.path.suffix.lower() not in (".yaml", ".yml"):
            raise ValueError("Choose a regular YAML file for the dashboard")
        # Only the fields shown on the form are writable. Never accept commands from HTTP.
        if set(values) != {"project", "github", "agents", "budget", "execution", "validation"}:
            raise ValueError("Unexpected settings")
        if set(values["execution"]) != {"max_parallel_workers", "poll_seconds"}:
            raise ValueError("Unexpected execution settings")
        if set(values["validation"]) != {"generate_tests", "run_tests"}:
            raise ValueError("Unexpected validation settings")
        if not values["project"]["path"].strip():
            raise ValueError("Enter a checkout path")
        if current:
            values["execution"] = {**asdict(current.execution), **values["execution"]}
            values["validation"]["commands"] = current.validation.commands
        text = yaml.safe_dump(values, sort_keys=False, allow_unicode=True)
        config = parse(text, self.path)
        if self.path.resolve().is_relative_to(config.path):
            raise ValueError("Keep the settings file outside the target checkout")
        # Reject a repository change if the selected database belongs to another project.
        project_state(config, self.db, "status")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
            candidate = Path(tmp.name)
            tmp.write(text.encode("utf-8"))
        try:
            candidate.replace(self.path)
        finally:
            candidate.unlink(missing_ok=True)

    def dispatch(self, action: str, payload: dict) -> dict:
        with self.lock:
            cfg, revision = self.read()
            if action != "status" and payload.get("revision") != revision:
                raise ValueError("Settings changed. Refresh the dashboard and try again.")
            if action == "save":
                self.save(payload["settings"], cfg)
                cfg, revision = self.read()
            if action in ("status", "pause", "resume", "save"):
                if not cfg:
                    if action != "status":
                        raise ValueError("Set up a project first")
                    return {"settings": None, "revision": "", "paused": False, "tasks": []}
                state = project_state(cfg, self.db, action if action != "save" else "status")
                return {**state, "settings": settings(cfg), "revision": revision,
                        "pollSeconds": cfg.execution.poll_seconds, "workers": cfg.execution.max_parallel_workers}
        if action == "browse":
            return {"path": choose_folder()}
        if action == "browse-key":
            return {"path": choose_folder(key=True)}
        if action == "codex":
            return asyncio.run(inspect_codex(cfg))
        if cfg and action.startswith("architect-"):
            return asyncio.run(architect(cfg, self.db, action.removeprefix("architect-"), payload))
        if cfg and action == "preview":
            if payload.get("confirm") is not True:
                raise ValueError("Confirm subscription use for this local preview")
            return asyncio.run(preview(cfg, self.db, payload["task"], payload["files"]))
        if cfg and action in ("run", "plan", "cycle", "labels"):
            if payload.get("confirm") is not True or payload.get("publish") != cfg.github.repository:
                raise ValueError("Confirm publication to the configured repository")
            if action == "cycle":
                return {"results": asyncio.run(cycle(cfg, self.db))}
            if action == "labels":
                gh = GitHub.workflow(cfg.github, cfg.base_branch)
                asyncio.run(gh.ensure_labels())
                return {"ready": True}
            return asyncio.run(run_issue(cfg, self.db, payload["issue"], payload["files"],
                                         feature=action == "plan"))
        if cfg and action == "preview-details":
            number = payload["issue"]
            tasks = project_state(cfg, self.db, "status")["tasks"]
            for task in tasks:
                if task["issue"] == number:
                    return {**task, **details(self.db, number)}
            raise ValueError("Unknown preview")
        if cfg and action == "git":
            return asyncio.run(check_repository(cfg))
        if cfg and action == "github":
            return asyncio.run(GitHub(cfg.github).inspect(cfg.base_branch))
        raise ValueError("Unknown action or missing project setup")


class Server(ThreadingHTTPServer):
    def __init__(self, app: Dashboard):
        self.app = app
        self.key = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 10

    def log_message(self, *args):
        pass  # Avoid retaining request data.

    def reply(self, body: bytes, kind: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return "http://" + self.headers.get("Host", "") == self.server.origin

    def do_GET(self):
        if not self.valid_host() or self.path not in ASSETS:
            return self.reply(b"", "text/plain", 404)
        name, kind = ASSETS[self.path]
        self.reply((Path(__file__).parent / "web" / name).read_bytes(), kind)

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != self.server.origin
                or self.headers.get_content_type() != "application/json"
                or not secrets.compare_digest(self.headers.get("X-Session", "").encode(),
                                              self.server.key.encode())):
            return self.reply(b'{"error":"Reopen the launcher link."}', "application/json", 403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 65536 or not self.path.startswith("/api/"):
                raise ValueError("Invalid request")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("Expected an object")
            result = self.server.app.dispatch(self.path[5:], payload)
        except GitHubError as error:
            message = f"{error}. Check the repository, identity and installation permissions."
        except (ValueError, RuntimeError) as error:
            message = str(error) if type(error) in (ValueError, RuntimeError) else "Check failed"
        except FileNotFoundError:
            message = "Check your project path and that the required program is on PATH."
        except (KeyError, AttributeError, TypeError, yaml.YAMLError):
            message = "Check the project settings and try again."
        except (OSError, sqlite3.Error):
            message = "Could not access a local file, database or service."
        else:
            return self.reply(json.dumps(result).encode(), "application/json")
        self.reply(json.dumps({"error": message}).encode(), "application/json", 400)


def serve(path: Path, db: Path, *, open_browser: bool):
    with Server(Dashboard(path, db)) as server:
        url = f"{server.origin}/#{server.key}"
        print(f"Private local dashboard: {url}\nKeep this window open. Press Ctrl+C to stop.",
              flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
