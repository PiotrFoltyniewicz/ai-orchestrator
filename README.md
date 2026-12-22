# AI Orchestrator

A Python orchestrator for a GitHub issue → isolated worktree → draft PR → advisory AI review → human approval and merge workflow. Read the [specification](SPECIFICATION.md), [implementation plan](docs/PLAN.md) and [integration evidence](docs/SPIKE.md).

**Current stage** — live Codex diagnostics and an offline sequential MVP. The integration suite uses real Git worktrees, a local bare remote, SQLite, simulated agents and mocked GitHub responses. There is no live dispatch command. GitHub writes and unattended work are disabled.

## Local dashboard

On Windows, double-click **Orchestrator.cmd** in the project folder. Keep its window open while you use the dashboard. Close the window or press Ctrl+C to stop the server. The launcher uses uv and opens your default browser. It also checks for Codex bundled with the Windows x64 VS Code extension if Codex is missing from PATH.

1. Select **Set up project** and browse to the checkout. Enter the GitHub repository, authentication method, requested reviewers and human review policy.
2. Select **Load models** to discover Codex model IDs and reasoning options, or enter them manually. Saving writes `config.local.yaml` locally. The dashboard preserves existing execution settings and validation commands. Saving rewrites YAML formatting and removes comments.
3. Use **Check** beside a connection to run that check. GitHub App mode discovers the installation and shows granted permissions, branch protection and reviewer access. Codex checks start no model turns. Neither service is contacted on page load.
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

Use the dashboard or copy [examples/project.yaml](examples/project.yaml) to the ignored `config.local.yaml` outside the target checkout. The sample uses environment authentication. For App authentication replace the GitHub section as described below. Relative checkout paths resolve from the YAML file. Choose each role's model ID and reasoning effort from the discovered catalog.

| Command after `uv run --locked orchestrator` | Effect |
| --- | --- |
| `check` | Check a clean local Git root, branch and matching HTTPS or SSH origin without fetching. |
| `probe-codex` | Read ChatGPT authentication, visible models, reasoning options and quota windows via local Codex App Server. Requires a network connection and Codex on PATH. |
| `probe-codex --config config.local.yaml` | Also validate the configured role choices against that catalog. |
| `probe-codex --turns` | Explicitly consume subscription quota for two small read-only turns in a temporary directory, using the discovered default and built-in gate. |
| `probe-github` | Check identity, repository grants and branch metadata. App mode requests a read-only installation token. No repository writes are attempted. |
| `status`, `pause`, `resume` | Inspect local tasks or persist a manual pause flag. Resume clears the flag. These commands do not start a worker. |

Use `--config PATH` to select another project file. State commands accept `--state PATH` and default to `.state/project.db`. Use a separate database per project.

## GitHub authentication

For **GitHub App** mode, install the App on the target repository. Use its numeric App ID or its Client ID. If both are present both must match. Select the local PEM file in the dashboard. Store it outside both checkouts. Only the absolute path belongs in the configuration.

```yaml
github:
  owner: OWNER
  name: REPOSITORY
  authentication: app
  app_id: 123456
  private_key_path: /absolute/path/to/app.private-key.pem
  authorized_reviewers: [REVIEWER]
  review_policy: repository_write
```

The trusted process signs the App assertion locally and [requests a short-lived installation token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) scoped to the configured repository. Tokens are held in memory and renewed on demand within two minutes of expiration. App mode never falls back to environment authentication. The dashboard check requests read permissions only. The full workflow needs Contents, Issues and Pull requests write. Inspecting classic branch protection also requires Administration read.

For **environment** mode set `authentication: env`, specify the bot login in `bot` and provide `GITHUB_TOKEN` to the trusted process. Keep credentials out of YAML, chat, logs and Git.

**Review policy** controls whose approval and merge count. The configured usernames receive review requests. The default `listed` policy limits approval and merge detection to these users. With `repository_write`, the orchestrator independently checks each actor's [current GitHub repository permission](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user) when observing a merge. Write, Maintain and Admin qualify. The App, GitHub Bot actors and the PR author's own approval cannot count. Only approvals matching the AI-reviewed head count. The policy does not delegate product decisions.

## Boundaries of this milestone

- The scheduler processes one ready issue at a time through injected provider, publishing and validation interfaces. The Codex probe runs fixed inputs only. Live worker isolation, secure remote fetching, GitHub writes and a sandboxed validation runner are unfinished.
- The App issue-branch publisher was exercised against a local test remote only. It has no dashboard or CLI entry point. It requires verified classic branch protection with approvals and dismissal of stale reviews, and refuses protected or ruleset-controlled issue branches. Ruleset-only protection of the base branch still requires reconciliation.
- A complete structured specification is required even for ready issues. Unanswered questions stop work. Only recorded human merges satisfy dependencies. Full dependency graph validation, authorized answer re-evaluation and human-requested corrections are pending.
- Target test generation and execution default to false independently. Commands are argument lists and default to empty. Configured checks require a runner. Preliminary path filtering supplements the policy and cannot replace sandbox enforcement.
- The quota gate checks all discovered windows. Defaults are 20% reserve, 5 percentage points of buffer and a provisional one-point in-flight estimate per invocation. Unknown or stale telemetry blocks admission. A later scheduling pass can retry a budget pause before worktree creation.
- SQLite records claims, attempts, sessions, branches, heads, PR numbers and verdicts. A surviving claim blocks duplicate work. Automatic recovery of interrupted claims or partial worktrees, reconciliation of changed heads, and safe retries across every remote write remain open.
