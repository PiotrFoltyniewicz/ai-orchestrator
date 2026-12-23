# Integration evidence

## Codex on Windows, 2026-12-22

Installed `codex-cli 0.180.0-alpha.5`. Verified against the [App Server guide](https://developers.openai.com/codex/app-server/) and locally generated v2 schemas. Regenerate under the ignored runtime directory with `codex app-server generate-json-schema --out .runtime/schema`. The installed build is experimental. Repeat after upgrades.

| Probe | Observed |
| --- | --- |
| Authentication | `codex login status` and stdio `account/read` confirmed ChatGPT. The probe forces ChatGPT login and omits API keys from the child environment. |
| Model selection | `model/list` advertised nine visible models. The reported default was `gpt-6.3-astra`. Two ephemeral read-only threads selected that model successfully. Discovery is runtime data. |
| Telemetry | `account/rateLimits/read` returned included usage allowed, 300-minute and 10,080-minute windows with used percentages and Unix reset times. One `account/rateLimits/updated` notification arrived. Updates can be sparse, so refetch the full snapshot. |
| Output | First fixed-input turn used `outputSchema`. The final agent message parsed to the exact expected object. |
| Interruption | Second turn received `turn/interrupt`. Its matching `turn/completed` reported `interrupted`. |

These were two authorized probes in an empty temporary directory. They do not prove repository isolation, resume after a crash, behavior at actual exhaustion, or that a quota reserve can be guaranteed. Dispatch requires positive `ordinaryUsageAllowed` and valid, fresh windows. A missing signal, an unhandled spending cap or an expired reset blocks work. No reset redemption, purchase or fallback path is implemented. Unattended execution stays disabled.

## GitHub

### Supervised public sandbox run

The owner made the sandbox public. A new read confirmed visibility, unprotected main and matching local and remote base SHAs. With explicit authorization, the App created lifecycle labels and one implementation issue. The controller used application-level protection to publish only the dedicated issue branch, opened a draft, ran a fresh advisory review, promoted the PR and requested human review. Independent REST reads confirmed a COMMENTED review on the exact head, an open unmerged PR, no auto-merge and the expected reviewer. A separate authenticated fetch into a temporary bare repository verified the two selected paths. No branch protection or visibility changes were made by the controller. Target tests and validation commands were skipped.

The local trial also produced a patch in a separate worktree. The installed server confirmed isolated dynamic tools, no inherited instruction sources, read-only sandbox and network access disabled. Worker requests use no environment or dynamic tools, fixed role instructions, a bounded source snapshot and structured responses. The trusted process applies proposed edits.

### Initial read-only inspection

GitHub CLI was absent from PATH. The trusted REST adapter authenticated a GitHub App on a separate test repository. A live read-only check verified the App identity, installation, scoped token, enabled issues, Contents/Issues/Pull requests write grants, Administration read and the requested reviewer's Admin access. The base branch was unprotected at inspection. No pushes, repository changes or notifications were made.

The [App JWT](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/obtaining-a-json-web-token-jwt-for-a-github-app) is signed locally. The [repository installation endpoint](https://docs.github.com/en/rest/apps/apps#get-a-repository-installation-for-the-authenticated-app) supplies the installation ID. The probe verifies repository and permission scope on the issued token. Renewal and the separate Contents-only publication grant were tested with fixtures. The isolated Git publisher was tested with a temporary local bare remote. A successful permission lookup alone cannot prove write access or branch enforcement.

- For environment authentication check the [authenticated user](https://docs.github.com/en/rest/users/users#get-the-authenticated-user). [Protection inspection](https://docs.github.com/en/rest/branches/branch-protection#get-branch-protection) can require Administration read. Treat inaccessible rules as unverified. Confirm applicable rulesets, restrictions on direct pushes and fresh human review separately.
- [Issue responses](https://docs.github.com/en/rest/issues/issues) can include PRs. Filter them out. Verify Issues write for labels and questions, Contents write for a dedicated feature branch and Pull requests write for [draft creation](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request). Check plan and repository support for drafts.
- Send AI findings as [COMMENT reviews](https://docs.github.com/en/rest/pulls/reviews#create-a-review-for-a-pull-request) with the exact commit ID. Verify comment fallback, draft promotion and [review requests](https://docs.github.com/en/rest/pulls/review-requests#request-reviewers-for-a-pull-request) with a human distinct from the PR author. No merge or approval API for the bot.
