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

Add providers, routing, additional repositories or reporting only as needed. Preserve the merge policy and opt-in tests.

## Current decisions

- The Architect tab keeps brainstorming local to the project database and sends bounded turns to the selected provider. Draft generation and publication are distinct actions. Published tasks wait for an authorized human label and complete requirements. Product answers trigger re-evaluation and a fresh release. The sandbox skips explicit reviewer requests while still requiring human approval and merge.

- The dashboard and CLI share project state and configuration. Separate local previews, explicitly confirmed App publication and queue polling. Keep GitHub as the review and approval interface.
- Use uv for Python. Default to one active worker. Optional parallelism uses separate Git clones, tool-free Codex sessions, SQLite claims, process locks and non-overlapping scopes.
- Native protection is the default. The sandbox uses application protection with explicit per-issue automatic acceptance enabled. Human approval and merge remain the default. An authorized ai:auto-accept label permits the controller to merge only a clean, reviewed head. AI suggestions grant no permission. No live automatic merge has been performed.
- No default production model selection, target repository, bot, human list or credentials. Verify the user's choices before a live run. Default target test creation and execution to off.
- Verify changes in temporary repositories first. Only the dedicated sandbox trial was authorized for live writes. Never auto-start polling on dashboard launch.

## Verification status

| Phase | Evidence | Remaining verification |
| --- | --- | --- |
| Integration | Live included usage, quota updates, cancellation, tool isolation and GitHub App grants | Private-plan capabilities vary by repository |
| Sequential MVP | Real local patch and public sandbox issue through draft, advisory review and human review request | Human approval and human merge are pending |
| Autonomous operation | Tested DAG validation, clarification, polling, review corrections, quota recovery, restart after draft creation and same-head reconciliation | Exercise these paths on a live pilot before leaving polling unattended |
| Parallel workers | Tested capacity, path overlap, expired locks and in-flight reservations | Live parallel workload and conflict testing remain |

Optional providers, paid routing and additional repositories remain outside this rollout.
