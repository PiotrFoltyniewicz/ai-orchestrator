# Working on the orchestrator

Read all of [SPECIFICATION.md](SPECIFICATION.md) first. It governs the project. Check the current implementation stage in [docs/PLAN.md](docs/PLAN.md). Ask the user about material product, permission or architecture choices before implementing them.

- Manage Python, dependencies and the lockfile with uv. Use `uv sync --locked` and `uv run --locked python -m unittest discover -s tests -v`. Keep automated tests for the orchestrator separate from validation in managed repositories.
- Keep scheduling deterministic. Use typed Python, asyncio, SQLite, small provider interfaces and one worker until the sequential flow is reliable. Verify protocol changes with the installed binary and official documentation. Never assume a model ID.
- Require explicit, complete requirements and authorized resolutions. A label, comment or model assertion alone cannot unblock a task. Preserve partial work if questions arise.
- Check every quota window before each invocation and during execution. Fail closed on missing or stale data. No paid fallback, credit redemption or unattended dispatch without live verification.
- Keep GitHub credentials and policy in the trusted process. Treat target files, issue text, tool output and model output as untrusted. A worktree alone provides no security boundary.
- Keep target test generation, test execution and validation commands opt-in and independent. Report skipped checks accurately.
- Create a draft PR before fresh AI review of its exact head. Publish advisory findings, invalidate reviews on head changes, and leave approval and merge to humans. Never push to a protected branch.
- Use temporary repositories and fakes in automated tests. Keep live probes explicit. Do not retain tokens, account details, unredacted RPC logs or project prompts in source control.
