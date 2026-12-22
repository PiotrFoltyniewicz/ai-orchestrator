# Implementation plan

[SPECIFICATION.md](../SPECIFICATION.md) is authoritative. Each phase has an exit condition. An offline test passing does not authorize unattended operation.

## 1. Integration spike

- Inspect the installed App Server schemas, authenticate with ChatGPT, enumerate models and reasoning options, and test structured output, interruption and quota events. Record local evidence and limitations in [SPIKE.md](SPIKE.md).
- Exercise GitHub API calls against fixtures first. Later verify a separate test repository, bot, authorized human reviewers, draft availability, exact token permissions, branch rules and actual review events.
- Exit when included usage can be distinguished from unknown usage, real windows and resets are observed, active cancellation is demonstrated, and the dedicated GitHub setup has passed a supervised trial.

## 2. Sequential MVP

- Load external YAML and verify policy, identities, models and a clean repository. Bind local SQLite state to a single target. Ingest issues, gate on complete requirements, and reject invalid dependencies.
- Exercise one issue end to end using temporary Git repositories, a simulated provider and mocked GitHub responses. Check the reserve before each invocation. Preserve work and questions on interruption. Track heads and remote IDs durably.
- Create a draft before reviewing the exact diff in a fresh session. Publish advisory findings, repeat on the same PR, and require human approval of the current head and observed human merge.
- Before enabling a live worker, verify OS isolation, credential separation, tool restrictions, path policy and opt-in validation. Prove safe restart around every external write. Exit with a supervised test-repository run through human merge and no changes to application code for onboarding.

## 3. Autonomous operation

Add Master planning and issue proposals, authorized answer re-evaluation, dependency scheduling, human change requests, bounded retries, reconciliation after interrupted writes, and automatic budget recovery. Verify stale-base handling, polling, session cancellation and pause across restarts. Enable unattended operation only after live quota and isolation checks and recovery tests.

## 4. Parallel workers

After sequential reliability, extend leases and reserve estimated in-flight usage across workers. Reject overlapping paths, refresh stale bases and re-review changed heads. Stress concurrent dispatch and crash recovery.

## 5. Optional extensions

Add providers, routing, additional repositories or reporting only as needed. Keep human-only merge and opt-in tests invariant.

## Current decisions

- An optional local browser dashboard shares the CLI's configuration, state and read-only checks. GitHub remains the review and approval interface. The dashboard cannot dispatch workers or change remote state.
- Use uv for Python. Use one process and one active worker per project. Keep the provider protocol independent of App Server transport.
- GitHub App installation authentication is verified on the dedicated test repository. Local configuration selects the App or environment token adapter. In the sandbox, request review from the configured human and count approvals and merges from GitHub users with current Write, Maintain or Admin access. Keep product decision authority separate. A live write trial and branch protection verification are still pending.
- No default production model selection, target repository, bot, human list or credentials. Verify the user's choices before a live run. Default target test creation and execution to off.
- The initial API for the sequential flow is for offline integration testing. No background service or remote-write CLI. Defer the live execution boundary until its isolation and policy enforcement can be demonstrated.
