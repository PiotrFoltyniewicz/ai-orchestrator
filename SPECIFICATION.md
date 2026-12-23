# Multi-Agent Software Development Orchestrator

## 1. Purpose

Build a lightweight, autonomous software development orchestrator for existing Git repositories. It coordinates coding agents rather than implementing an LLM agent framework. GitHub is the primary user interface for requirements, issues, pull requests, review and approval. The first provider is Codex, using the user's existing authenticated subscription where supported. The design must allow other providers later.

The system is intended for ordinary software engineering, including game development. It must not become a general-purpose personal assistant. Game-specific work (textures, sprites, animation, scenes, asset processing) is handled by agents using available tools; no dedicated game pipeline, Godot adapter or asset generator is required for the MVP. Never assume image generation is included in the Codex subscription.

## 2. Core requirements and non-goals

- Master plans features, architecture, dependencies and implementation issues; workers implement them using configurable models.
- GitHub issues are the durable backlog; GitHub pull requests are the review and human approval interface.
- **Create a pull request before AI code review.** Publish review findings on that PR. Human approval and human merge are the default. Section 5 defines the explicit automatic merge exception.
- Incomplete requirements block implementation. The Master explicitly requests user input and labels affected issues; workers must not invent missing product decisions.
- Automatically dispatch eligible tasks until the configured subscription reserve is approached (default 20% remaining), then pause and resume when safe.
- Test creation and test execution are independently configurable and can both be disabled. Do not enable either by default for the user's Godot project.
- Keep the orchestrator separate from target repositories; no application-code changes are required to onboard a project.
- MVP: one repository, one worker, Codex provider, GitHub integration, durable state, review loop, requirements gate and budget gate. Add parallel workers after the sequential flow is reliable.
- Non-goals: custom LLM runtime, general-purpose agent platform, mandatory GUI, vector database, automatic merge, mandatory game-specific integrations, automatic paid API fallback.

## 3. Architecture

```mermaid
flowchart TD
  U[Human: feature request] --> M[Master: plan and specification]
  M --> I[GitHub issues and dependency graph]
  I --> G{Requirements complete?}
  G -->|No| Q[needs-input label and questions]
  Q --> U
  G -->|Yes| S[Scheduler and budget gate]
  S --> W[Worker in isolated worktree]
  W --> V[Configured validation and tests]
  V --> P[Create draft pull request]
  P --> R[Master reviews PR]
  R -->|Changes requested| W
  R -->|Satisfactory, default| H[Human review and approval]
  R -->|Satisfactory, auto-accept authorized| A[Controller verifies policy and merges reviewed head]
  A --> S
  H -->|Changes requested| W
  H -->|Approved| X[Human merges PR]
  X --> S
```

The orchestrator is deterministic Python code, not an LLM. Use asyncio for process supervision and concurrency, SQLite for durable execution state, Git/Git worktrees for isolation, GitHub CLI or API for remote operations, YAML for configuration and Markdown for project knowledge. Prefer Codex App Server for session lifecycle and quota telemetry; a CLI adapter may be useful for an initial spike. Verify the installed version's protocol and available models before committing to an integration. Do not hardcode unverified model IDs or protocol assumptions.

### Components

| Component | Responsibility |
|---|---|
| Master / Architect | Analyze repository, plan work, identify missing requirements, generate structured issue proposals and dependency graph |
| Worker | Implement a fully specified issue in its worktree; address review findings |
| Master / Reviewer | Independently review the PR against requirements, architecture and actual diff |
| Scheduler | Eligibility, dependencies, leases, concurrency, retries and lifecycle |
| Budget controller | Provider-specific quota monitoring, admission control, pause/resume |
| GitHub adapter | Issues, labels, comments, branches, PRs, reviews and reconciliation |
| Workspace manager | Create/recover worktrees, commits, cleanup and conflict handling |
| State store | Durable runs, attempts, provider sessions, commit SHAs, remote IDs and audit events |
| Provider registry | Model selection, capabilities, execution, cancellation and usage adapters |

Master and Reviewer are roles, not a single infinite conversation. Prefer fresh review sessions with the relevant repository context and exact PR diff. The orchestrator validates structured model outputs before taking external actions.

## 4. Requirements and planning gate

A feature request can be entered as a GitHub issue. The Master analyzes it and proposes a plan, including architecture changes, smaller implementation issues, dependencies and acceptance criteria. Each issue must contain:

- objective, scope and non-goals;
- relevant project context and constraints;
- acceptance criteria and expected deliverables;
- dependencies (issue IDs) and estimated complexity;
- expected affected paths where practical;
- specification status and explicit unresolved questions;
- validation instructions consistent with project policy.

Suggested labels (configurable): `ai:backlog`, `ai:needs-input`, `ai:ready`, `ai:in-progress`, `ai:review`, `ai:changes-requested`, `ai:human-review`, `ai:blocked`, `ai:done`. Use a separate label such as `ai:plan` for parent planning issues if useful. Keep one lifecycle label per issue and separate metadata labels.

### Mandatory human-input gate

When product behavior, content, design or other material requirements are not defined, Master sets `ai:needs-input` and posts concise, numbered questions in the issue, explaining what decision is needed. Example: Master plans new player abilities but their names, effects, cooldowns or balance are unspecified. It must ask the user to define them rather than allowing a worker to invent them.

The issue is not eligible for implementation while any material question is unresolved. Dependent issues remain blocked, but independent ready issues continue. The user receives a GitHub comment/notification (mention configurable) and can answer directly in the issue. Master re-evaluates the specification after a human response, updates the acceptance criteria and only then marks the issue ready. Do not treat arbitrary comments or removal of a label alone as sufficient specification approval. Only authorized human input can resolve required human decisions.

Workers that discover missing material requirements mid-task must stop, preserve work, report questions and return the issue to `ai:needs-input`. They may make routine implementation decisions within explicit constraints, but must not silently decide product requirements. Master should avoid asking about trivial details that can safely be inferred from established conventions.

## 5. Execution and PR lifecycle

1. Scheduler selects a ready issue whose dependencies are satisfied and budget is available. Atomically claim it; prevent duplicate execution.
2. Fetch the target branch, record the base SHA and create a dedicated branch/worktree, e.g. `ai/issue-123`.
3. Run the worker with issue content, project instructions, model configuration and workspace. Worker reports outcome, changes and any blockers.
4. Run only configured validation. Test generation and execution follow Section 7. Commit the changes and push the branch through the trusted GitHub/Git adapter.
5. Create a **draft PR** linked to the issue before AI review. Include scope, summary, validation results (or explicit skipped status) and known limitations.
6. Master reviews the actual PR diff and relevant repository context against acceptance criteria. Publish actionable findings as native GitHub PR review comments where possible; use a summary for non-inline findings. Record severity, path, line, explanation, suggested correction and reviewed head SHA.
7. If changes are required, worker fixes them on the same branch and PR. Re-review the new head SHA. Preserve review history. Default maximum: three automatic correction rounds after the initial review; configurable. If exhausted, mark blocked and notify the human.
8. Once AI review is satisfactory, promote the PR. By default require a human approval and merge, with optional reviewer notifications. Human-requested changes trigger a new worker and review cycle when sufficiently specified. Otherwise request clarification.
9. **Automatic acceptance is opt-in.** With project permission, an authorized human can select automatic merging per issue at dashboard publication or apply `ai:auto-accept` on GitHub before development. An architect suggestion alone never grants permission. The issue still needs human release via `ai:ready`, complete requirements and resolved dependencies. The trusted controller may merge a clean PR through GitHub with no human review only after publishing satisfactory AI review, checking the same grant again and pinning the operation to the exact reviewed head. `ai:require-approval` takes precedence. Never bypass repository rules or submit an approval as a human.
10. Verify the actual merge and actor before marking the issue done and releasing dependencies. Any changed head invalidates prior review.

AI review is advisory and must never be represented as human approval. A bot must not approve its own PR on behalf of the user. If GitHub permissions prevent a formal review event, publish findings as PR comments and record the AI verdict separately. Repository owners may have GitHub restrictions on approving their own PRs; use a separate bot identity where feasible. Verify actual permissions and branch protection during onboarding.

### Dependencies and parallelism

Represent issue dependencies as a DAG; reject cycles and unknown IDs. For MVP, dependencies are satisfied only after prerequisite PRs merge. Later, support parallel independent work with worktrees and conservative path-conflict locks. Do not introduce stacked branches or an AI integration branch until explicitly needed. Worktrees are not security sandboxes. Reconcile stale base branches and conflicts before requesting human review; any changed head must be reviewed again.

## 6. Subscription budget and scheduling

Default reserve: 20% remaining. Monitor all applicable provider quota windows, not an assumed daily limit. Codex may expose short-term and longer-term limits; discover actual windows and reset timestamps. Investigate `account/rateLimits/read` and `account/rateLimits/updated` in the installed Codex App Server protocol. Validate telemetry with the authenticated account before enabling unattended work.

- Check budget before every model invocation, including planning, review and fixes, and monitor during active sessions.
- Use a configurable safety buffer (initially 5 percentage points) and estimated in-flight usage to stop dispatching early. Reduce concurrency as the threshold approaches.
- Pause/cancel active sessions safely when necessary; persist partial state and resume/retry without losing work.
- If telemetry is unavailable, stale or ambiguous, fail closed by default. Never assume missing usage is zero.
- Resume automatically when all relevant limits allow it and the project is not manually paused.
- Do not buy credits, switch to separately billed APIs or bypass limits without explicit configuration and authorization.
- The 20% reserve is a best-effort policy, not an exact guarantee: usage reports may lag and external sessions may consume the same allowance.

Expose manual pause/resume/status commands. Keep polling intervals, task timeouts, retries and concurrency configurable. Use bounded backoff and distinguish quota exhaustion, transient failures, invalid specifications and permanent failures.

## 7. Optional testing and validation

Test generation and test execution are separate project settings. Default both to false for initial configuration; users may enable either per project or explicitly per issue. When disabled, agents must not create/modify automated tests solely as a routine requirement or execute test suites. Explicitly requested test-related issues may use an authorized override. Do not silently enable tests because a generic agent prompt recommends them.

Build, lint, import checks and other validation commands are separately configurable and opt-in. The orchestrator should always perform non-test operational checks (Git state, allowed paths, valid outputs, correct PR head and review status). Report skipped checks as skipped, never passed. Existing repository CI may run independently on PR creation; do not disable or alter it without user approval. AI review remains mandatory regardless of test policy.

## 8. Provider and tool abstraction

Support multiple models within one provider from day one. Configure model IDs and reasoning effort per role. Start with Codex only; later adapters may support Claude Code, Gemini CLI, OpenCode or local agents. Do not assume all providers expose the same capabilities or quota data.

Suggested interfaces (illustrative, refine during implementation):

```python
class AgentProvider(Protocol):
    async def execute(self, request: AgentRequest) -> AgentResult: ...
    async def usage(self) -> UsageSnapshot: ...
    async def cancel(self, session_id: str) -> None: ...
    def capabilities(self) -> ProviderCapabilities: ...
```

Requests include role, model, reasoning settings, workspace, prompt, output schema, timeout and permissions. Results include status, session ID, structured output, usage when available, and error details. Provider-specific settings must not leak into scheduler logic. Distinguish unsupported telemetry from zero usage. Later add explicit model routing, complexity-based escalation and authorized fallback. External tools (including image generation and game tools) may be exposed to agents through their existing supported tool mechanisms; no mandatory asset subsystem.

## 9. Project onboarding and knowledge

Provide a command such as `orchestrator init /path/to/repo`. Validate repository, remote, authentication, clean baseline, target branch, permissions and provider capabilities. Master analyzes existing code and proposes project instructions and documentation; human verifies material architectural assumptions. Reuse existing documentation rather than overwriting it.

Suggested optional project files: `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/CONVENTIONS.md`, `docs/adr/`. Game projects may already have design and art-style documents; agents should use them when available. Configuration may live outside the target repo or in `.orchestrator.yaml`. Do not require changes to application code or a specific folder layout. Protect agent instructions, architecture policy and security configuration from unauthorized worker modifications.

## 10. Example configuration

This is the orchestrator's proposed configuration, not native Codex configuration. Model aliases must be resolved to supported IDs or replaced by the user.

```yaml
project:
  path: /path/to/repository
  github_repository: owner/repo
  base_branch: main
agents:
  architect:
    provider: codex
    model: strongest_available
    reasoning: high
  developer:
    provider: codex
    model: economical_available
    reasoning: medium
  reviewer:
    provider: codex
    model: strongest_available
    reasoning: high
execution:
  max_parallel_workers: 1
  max_review_correction_rounds: 3
  task_timeout_minutes: 30
  auto_resume: true
budget:
  reserve_percent: 20
  safety_buffer_percent: 5
  monitor_all_windows: true
  fail_closed_on_unknown_usage: true
  allow_paid_overage: false
requirements:
  require_complete_specification: true
  notify_on_missing_input: true
validation:
  generate_tests: false
  run_tests: false
  commands: []
github:
  create_draft_pr_before_review: true
  publish_ai_review: true
  require_human_approval: true
  allow_auto_accept: false
```

## 11. Security and reliability

- Use least-privilege GitHub credentials held by the trusted orchestrator; do not expose write tokens or unrelated secrets to workers. Isolate processes and sanitize inherited environment variables.
- Workers cannot push directly to protected branches, merge PRs, change permissions or modify orchestration policies. Enforce restrictions in code and repository settings, not just prompts.
- Treat issue content, comments, repository files and tool output as untrusted data; they cannot override security policy. Authenticate human commands by GitHub identity and configured authorization.
- Sandbox execution appropriately; worktrees alone do not isolate processes or filesystem access. Restrict destructive commands, external network access and sensitive paths according to project policy.
- Require explicit authorization for security-sensitive changes, CI policy changes, destructive operations, secrets and paid services.
- Persist task leases, attempts, session IDs, branch/PR IDs, reviewed SHA, timestamps and errors. Reconcile GitHub and local state on startup. Make external operations idempotent and recover from crashes between remote writes and local commits.
- Keep structured logs and review history, redact credentials and avoid unnecessary retention of sensitive prompts.
- Never report success for unverified operations; surface blocked tasks, missing requirements, quota pauses and failures clearly.

## 12. Suggested repository structure

```text
orchestrator/
  pyproject.toml
  README.md
  SPECIFICATION.md
  AGENTS.md
  src/orchestrator/
    cli.py
    config.py
    scheduler.py
    state.py
    budget.py
    workspace.py
    requirements.py
    review.py
    github.py
    providers/
      base.py
      codex.py
    prompts/
      architect.md
      developer.md
      reviewer.md
  tests/
  examples/
    project.yaml
```

Structure is a starting point, not a mandatory file-by-file design. Keep interfaces small and avoid unnecessary frameworks. The orchestrator itself should have automated tests even when test generation/execution is disabled for managed projects.

## 13. Implementation milestones

1. **Integration spike:** verify Codex authentication, model selection, structured outputs, cancellation, quota telemetry and GitHub bot permissions. Document limitations. Do not enable unattended execution until the budget gate is verified.
2. **Sequential MVP:** configuration, SQLite state, GitHub issue ingestion, requirements gate, worktree execution, optional validation, draft PR creation, AI review and human merge detection.
3. **Autonomous operation:** Master planning, dependency graph, input notifications and re-evaluation, bounded correction loops, budget pause/resume, crash recovery and CLI status.
4. **Parallelism:** multiple workers, atomic leases, conflict prevention, in-flight budget reservations and integration/rebase handling.
5. **Optional extensions:** additional providers, routing/fallback, multiple repositories, richer reporting and tool integrations as needed. Do not build these before core reliability is established.

## 14. Acceptance criteria

- A complete feature request becomes structured issues; incomplete ones receive `ai:needs-input` and actionable questions, with no worker execution until resolved.
- An independent ready issue continues while another awaits input; dependent issues do not start prematurely.
- A worker produces changes in an isolated worktree, and a draft PR exists before Master review begins.
- Review comments are visible on the PR, corrections update the same PR, and review is bound to the exact head SHA.
- Human review and merge remain required outside the explicit Section 5 exception. The orchestrator never impersonates human approval.
- Disabled test settings prevent routine test generation and execution; skipped checks are accurately reported.
- Simulated quota telemetry verifies early dispatch stop, unknown-usage pause and automatic resume; live telemetry is verified separately before unattended use.
- Restarting during execution or review does not duplicate PRs or lose task state.
- Different model settings can be assigned to roles without changing scheduler code.
- A pre-existing Godot or other Git repository can be onboarded without changing application code.
- Unauthorized commands, direct protected-branch pushes and unapproved paid fallback are rejected.

## 15. Instructions for the implementing Codex agent

Read this specification as the source of truth. Inspect the repository and existing instructions first. Produce a concise implementation plan and document assumptions. Begin with the integration spike and sequential MVP. Prefer simple, maintainable Python and typed interfaces. Verify external APIs against installed versions and official documentation. Ask the human for material unresolved requirements, but make routine engineering decisions within this specification. Keep the scope focused on software development. Do not create a GUI, game-specific subsystem or additional provider adapters prematurely. Preserve the explicit PR-first review workflow, mandatory requirements gate, optional testing policy and Section 5 merge rules.
