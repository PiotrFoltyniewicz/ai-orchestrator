import argparse
import asyncio
import json
from pathlib import Path

from .config import load
from .controls import check_repository, inspect_codex, project_state
from .github import GitHub


async def run(args):
    config = load(args.config) if args.config else None
    if args.command == "probe-codex":
        result = await inspect_codex(config, turns=args.turns)
        print(json.dumps({key: result[key] for key in ("authentication", "models")}))
        print(json.dumps({key: result[key] for key in ("usage", "blocked")}))
        if result["unsupported"]:
            raise ValueError(f"Unsupported role settings for {', '.join(result['unsupported'])}")
        if args.turns:
            print(*result["turns"], sep="\n")
            print(f"Quota notifications observed: {result['updates']}")
    elif args.command == "check":
        print(json.dumps(await check_repository(config)))
    elif args.command == "preview":
        from .preview import preview
        result = await preview(config, args.state, args.task.read_text(encoding="utf-8"), args.files)
        print(json.dumps(result))
    elif args.command == "probe-github":
        print(json.dumps(await GitHub(config.github).inspect(config.base_branch)))
    else:
        print(json.dumps(project_state(config, args.state, args.command)))


def main():
    parser = argparse.ArgumentParser(prog="orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)
    codex = commands.add_parser("probe-codex")
    codex.add_argument("--turns", action="store_true", help="Run two quota-consuming probes")
    codex.add_argument("--config", type=Path, help="Check role settings against the live catalog")
    for name in ("check", "probe-github", "status", "pause", "resume", "ui", "preview"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=Path("config.local.yaml"))
        if name == "ui":
            command.add_argument("--no-browser", action="store_true", help="Only print the local URL")
        if name == "preview":
            command.add_argument("--task", type=Path, required=True, help="Local UTF-8 task description")
            command.add_argument("--files", nargs="+", required=True, help="Editable repository paths")
        if name in ("status", "pause", "resume", "ui", "preview"):
            command.add_argument("--state", type=Path, default=Path(".state/project.db"))
    args = parser.parse_args()
    if args.command == "probe-codex" and args.turns and args.config:
        parser.error("--turns uses the discovered default and built-in budget, omit --config")
    try:
        if args.command == "ui":
            from .dashboard import serve
            return serve(args.config, args.state, open_browser=not args.no_browser)
        asyncio.run(run(args))
    except (OSError, RuntimeError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"{args.command} failed: {error}\n")
