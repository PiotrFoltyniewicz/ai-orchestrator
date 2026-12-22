# AI Orchestrator

A Python orchestrator for a GitHub issue → isolated worktree → draft PR → advisory AI review → human approval and merge workflow. Read the [specification](SPECIFICATION.md), [implementation plan](docs/PLAN.md) and [integration evidence](docs/SPIKE.md).

**Current stage** — live Codex diagnostics and an offline sequential MVP. The integration suite uses real Git worktrees, a local bare remote, SQLite, simulated agents and mocked GitHub responses. There is no live dispatch command. GitHub writes and unattended work are disabled.

## Local dashboard

On Windows, double-click **Orchestrator.cmd** in the project folder. Keep its window open while you use the dashboard. Close the window or press Ctrl+C to stop the server. The launcher uses uv and opens your default browser. It also checks for Codex bundled with the Windows x64 VS Code extension if Codex is missing from PATH.

1. Select **Set up project** and browse to the checkout. Enter the GitHub repository, bot and authorized reviewers.
2. Select **Load models** to discover Codex model IDs and reasoning options, or enter them manually. Saving writes `config.local.yaml` locally. The dashboard preserves existing execution settings and validation commands. Saving rewrites YAML formatting and removes comments.
3. Use **Check** beside a connection to run that check. GitHub requires `GITHUB_TOKEN` in the launch environment. Codex checks start no model turns. Neither service is contacted on page load.
4. **Refresh** reads local task history and pause status. **Pause** and **Resume** change the manual pause flag in the CLI's SQLite database. Live dispatch stays disabled.

The server binds to 127.0.0.1 on a temporary port. Keep the printed session link private. The optional CLI equivalent is `uv run --locked orchestrator ui`. Use `--no-browser` to print the link without opening it. Custom `--config` and `--state` paths work as for the other commands.

## Run locally

Requires Git, uv and Python 3.12 or newer managed by uv. Run from this directory.

```sh
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked orchestrator --help
```

The tests never start a real model or call GitHub. To exercise only the sequential workflow, use `uv run --locked python -m unittest discover -s tests -p test_flow.py -v`. Temporary repositories and databases are removed after the tests.

## Configuration and checks

Copy [examples/project.yaml](examples/project.yaml) to the ignored `config.local.yaml` outside the target checkout. Set the checkout path, local base branch, repository owner and name, bot login and authorized human reviewers. Relative paths resolve from the YAML file. Choose each role's model ID and reasoning effort from the discovered catalog. Placeholder values are for demonstration only.

| Command after `uv run --locked orchestrator` | Effect |
| --- | --- |
| `check` | Check a clean local Git root, branch and matching HTTPS or SSH origin without fetching. |
| `probe-codex` | Read ChatGPT authentication, visible models, reasoning options and quota windows via local Codex App Server. Requires a network connection and Codex on PATH. |
| `probe-codex --config config.local.yaml` | Also validate the configured role choices against that catalog. |
| `probe-codex --turns` | Explicitly consume subscription quota for two small read-only turns in a temporary directory, using the discovered default and built-in gate. |
| `probe-github` | When a dedicated test repo is available, check bot identity, repository permissions and branch metadata using read-only GitHub REST requests. No proof of write access. |
| `status`, `pause`, `resume` | Inspect local tasks or persist a manual pause flag. Resume clears the flag. These commands do not start a worker. |

Use `--config PATH` to select another project file. State commands accept `--state PATH` and default to `.state/project.db`. Use a separate database per project.

The only implemented GitHub authentication method is `github.authentication: env`. Provide `GITHUB_TOKEN` to the trusted process using your environment's secret management. Keep tokens out of YAML, command arguments, chat and Git. The configured bot must match the authenticated login and cannot be an authorized reviewer. The offline flow conservatively checks both approver and merger against the configured human list. GitHub App authentication is deferred.

## Boundaries of this milestone

- The scheduler processes one ready issue at a time through injected provider, publishing and validation interfaces. The Codex probe runs fixed inputs only. Live worker isolation, secure remote fetching and publishing, and a sandboxed validation runner are unfinished.
- A complete structured specification is required even for ready issues. Unanswered questions stop work. Only recorded human merges satisfy dependencies. Full dependency graph validation, authorized answer re-evaluation and human-requested corrections are pending.
- Target test generation and execution default to false independently. Commands are argument lists and default to empty. Configured checks require a runner. Preliminary path filtering supplements the policy and cannot replace sandbox enforcement.
- The quota gate checks all discovered windows. Defaults are 20% reserve, 5 percentage points of buffer and a provisional one-point in-flight estimate per invocation. Unknown or stale telemetry blocks admission. A later scheduling pass can retry a budget pause before worktree creation.
- SQLite records claims, attempts, sessions, branches, heads, PR numbers and verdicts. A surviving claim blocks duplicate work. Automatic recovery of interrupted claims or partial worktrees, reconciliation of changed heads, and safe retries across every remote write remain open.
