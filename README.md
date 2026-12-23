# AI Orchestrator

A Python orchestrator for a GitHub issue → isolated worktree → draft PR → advisory AI review → human approval and merge workflow. Read the [specification](SPECIFICATION.md), [implementation plan](docs/PLAN.md) and [integration evidence](docs/SPIKE.md).

**Current stage** — a supervised GitHub App run reached human review on a public sandbox. Automatic merging, planning, recovery and parallel workers have been tested with fixtures.

## Local dashboard

On Windows, double-click **Orchestrator.cmd** in the project folder. Keep its window open while you use the dashboard. Close the window or press Ctrl+C to stop the server. The launcher uses uv and opens your default browser. It also checks for Codex bundled with the Windows x64 VS Code extension if Codex is missing from PATH.

1. Select **Set up project** and browse to the checkout. Enter the GitHub repository, authentication method, requested reviewers and human review policy.
2. Select **Load models** to populate the dropdowns. Select a model and a supported reasoning level for each role. Saving writes `config.local.yaml` locally. The dashboard preserves existing execution settings and validation commands. Saving rewrites YAML formatting and removes comments.
3. Use **Check** beside a connection to run that check. GitHub App mode discovers the installation and shows granted permissions, branch protection and reviewer access. Codex checks start no model turns. Neither service is contacted on page load.
4. **Local preview** accepts a text, Markdown or JSON task. List up to 32 relative paths, one per line. Confirm to use Codex. The resulting patch and worktree stay under the state directory. Reopen a preview from task history. A local preview creates no PR and performs no AI review.
5. To publish, configure a GitHub App and select a protection policy. **Set up labels** creates missing lifecycle labels when confirmed. In GitHub create an issue with one lifecycle label. Use **ai:ready** for one implementation or **ai:backlog** for a feature. Select **Run issue**, enter the issue number, choose the action and specify editable paths. Confirm the repository and file list. Only enroll trusted, reviewed requests.
6. **Process queue once** checks for human answers, reviews and merges and runs eligible enrolled tasks. **Start polling** repeats this while the page is open. It can consume quota and write to GitHub. Closing the tab stops future polling. **Pause** also interrupts active model work on the next check. **Resume** clears the pause flag. **Refresh** only reads local state.

### Brainstorm with the architect

1. Open **Architect**. Discuss the feature, ask for alternatives and refine the plan. Each turn uses the configured architect model. The conversation is saved in the local project database. With no context paths selected, no source files are sent. Optional context includes the selected files from the checkout's committed HEAD and root AGENTS.md.
2. Select **Generate issue drafts**. Review the proposed scope, dependencies, acceptance criteria and questions. Continue chatting and regenerate to refine the batch. Confirm each issue's editable paths before selecting **Publish issues to GitHub**. Publication sends the proposed issues and their questions. Keep sensitive information out of generated text.
3. Complete proposals start as `ai:backlog`. Incomplete proposals start as `ai:needs-input`. A named product decision maker answers with a new GitHub comment such as `/answer Give the scout 40 HP, 6 damage and a 2 second cooldown.` Process the queue to re-evaluate the answers. Remaining questions stay blocked. A complete answer returns the issue to the backlog with updated acceptance criteria.
4. Review the issue on GitHub and apply **ai:ready**. The orchestrator checks who applied the current label using [issue events](https://docs.github.com/en/rest/issues/events#list-issue-events). By default a human must have current Write, Maintain or Admin access. You can restrict this to named decision makers in settings. The App cannot label work ready. Polling or **Process queue once** picks up enrolled work after release and after all prerequisite merges are verified.

The planner supports up to 12 child issues per proposal. A public issue or label alone never enrolls work. The **Run issue** path also requires human release for new implementations. Review corrections continue on the same PR. Configure product decision makers separately from reviewers. An empty decision maker list keeps unanswered tasks on hold.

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
  request_reviews: false
  ready_policy: repository_write
  protection: application
  decision_makers: []
```

The trusted process signs the App assertion locally and [requests a short-lived installation token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) scoped to the configured repository. Tokens are held in memory and renewed on demand within two minutes of expiration. App mode never falls back to environment authentication. The dashboard check requests read permissions only. The full workflow needs Contents, Issues and Pull requests write. Inspecting classic branch protection also requires Administration read.

For **environment** mode set `authentication: env`, specify the bot login in `bot` and provide `GITHUB_TOKEN` to the trusted process. Keep credentials out of YAML, chat, logs and Git.

**Review policy** controls whose approval and merge count. Turn off **Send GitHub review requests when a PR is ready** to skip explicit review requests. This leaves approval and merge checks in place. Existing requests and GitHub notification subscriptions are unchanged. The default `listed` policy limits approval and merge detection to configured users. With `repository_write`, the orchestrator independently checks each actor's [current GitHub repository permission](https://docs.github.com/en/rest/collaborators/collaborators#get-repository-permissions-for-a-user) when observing a merge. Write, Maintain and Admin qualify. The App, GitHub Bot actors and the PR author's own approval cannot count. Only approvals matching the AI-reviewed head count. The policy does not delegate product decisions.

**Branch protection** defaults to `native`. Publication requires verified classic protection with an approval and dismissal of stale reviews. Selecting `application` allows an unprotected base. Both modes publish only to unprotected issue branches. Unknown issue branch restrictions block publication. Application protection cannot stop another GitHub client from pushing or merging. GitHub [draft PR availability](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request) also depends on the plan. A failed draft creation stops the workflow.

### Optional automatic acceptance

Enable **Allow automatic merge for ai:auto-accept issues** under Project settings for a GitHub App project (`github.allow_auto_accept: true`). The default for new projects is off. Select **Set up labels** to create the policy labels on GitHub.

| Issue policy before applying `ai:ready` | Outcome |
| --- | --- |
| No policy label | Human approval and human merge |
| `ai:require-approval` | Human approval and merge, even if both labels exist |
| `ai:auto-accept` | After satisfactory AI review, the controller can merge the exact reviewed head without human PR approval |

Tell the architect which changes can merge automatically, then confirm **Auto-merge after AI review** on each applicable draft before publication. Alternatively a human with current Write, Maintain or Admin access can apply the label on GitHub. The label must be present at development release and verified again at merge time. Remove it or add the human override before the final check to cancel authorization. The controller checks issue labels separately from the [GitHub merge call](https://docs.github.com/en/rest/pulls/pulls#merge-a-pull-request), which pins the head SHA. Pause before changing policy during active work. A merge already submitted cannot be cancelled by changing a label.

Draft review and corrections remain mandatory. No fake approval is submitted. GitHub requirements still apply, including mandatory human reviews on protected branches. A non-clean PR or protection refusal falls back to human review. Verified automatic merges release dependents like verified human merges. The setting does not retroactively merge PRs already awaiting human review.

## Explicit workflow commands

Replace the example paths and repository with the configured project. Only `preview` is local. The other commands can publish to GitHub and consume quota.

```sh
uv run --locked orchestrator preview --task request.md --files src/main.py README.md
uv run --locked orchestrator run --issue 123 --files src/main.py README.md --publish OWNER/REPOSITORY
uv run --locked orchestrator plan --issue 124 --files src/main.py README.md --publish OWNER/REPOSITORY
uv run --locked orchestrator cycle --publish OWNER/REPOSITORY
uv run --locked orchestrator watch --publish OWNER/REPOSITORY
```

## Operating boundaries

- Use the GitHub App for publication. Environment authentication supports checks. Read, collaboration and Git push grants are separate. A model receives the task, selected committed text files and root AGENTS.md through an isolated session. It cannot access a shell, network or GitHub credentials. Check the selection for sensitive content before submitting it.
- The worker returns complete file replacements. The host checks paths, sizes, file modes, change scope and Git state. Keep the checkout clean. The controller works from a separate clone and fetches into a blank repository if the remote base has moved. The original checkout stays untouched. Conflicts, unexpected heads and unsafe or stale worktrees require inspection. There is no force push.
- The default is one worker. Raise `execution.max_parallel_workers` to at most eight for independent tasks. Parallel claims require disjoint paths. Concurrent turns reserve quota for the configured worker capacity. The budget checks every reported window before and during turns. The default 20% reserve includes an additional five-point safety margin and a provisional point per worker. External usage and delayed signals can affect the actual stop. Unknown telemetry pauses dispatch. Active polling retries when all windows are safe.
- Local state stores execution checkpoints, specifications, authorized answers, review feedback, session IDs, branch names and SHAs. Treat the state directory and worktrees as private. Preserve them across restarts. Interrupted remote operations reconcile against existing PRs, issues and review markers. Unexpected partial edits are preserved for inspection. CLI polling backs off on transient errors. The dashboard stops polling on errors.
- Test creation and execution are independent and off by default. Explicit validation commands require an isolated runner. Disabled checks are reported as skipped. GitHub Actions on a target repository can still run independently.
- Use one database per repository. Keep the settings, state, signing key and worktrees outside the managed checkout. Verify real permissions, branch rules and human review behavior before enabling unsupervised work.
