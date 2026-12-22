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

GitHub CLI was absent from PATH. No live requests, pushes, permission changes or notifications were made. Use a separate test repository and bot when supplied. A successful account lookup alone cannot prove write scope or branch enforcement.

- Check [authenticated user](https://docs.github.com/en/rest/users/users#get-the-authenticated-user), repository and branch metadata. [Protection inspection](https://docs.github.com/en/rest/branches/branch-protection#get-branch-protection) can require Administration read. Treat inaccessible rules as unverified. Confirm applicable rulesets, restrictions on direct pushes and fresh human review separately.
- [Issue responses](https://docs.github.com/en/rest/issues/issues) can include PRs. Filter them out. Verify Issues write for labels and questions, Contents write for a dedicated feature branch and Pull requests write for [draft creation](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request). Check plan and repository support for drafts.
- Send AI findings as [COMMENT reviews](https://docs.github.com/en/rest/pulls/reviews#create-a-review-for-a-pull-request) with the exact commit ID. Verify comment fallback, draft promotion and [review requests](https://docs.github.com/en/rest/pulls/review-requests#request-reviewers-for-a-pull-request) with a human distinct from the PR author. No merge or approval API for the bot.
