# Resource approval workflow (research branch)

Date: 2026-12-11

## Scope and safety

This workflow is separate from the existing user-submitted resource approval flow.
It manages only the 48 research candidates in `resource_candidates/CONSOLIDATED_REVIEW.json`.

- It does not write to PostgreSQL, `data.json`, or the live public catalog.
- The public catalog is still empty unless a separate approved catalog is explicitly injected.
- R008 and R036 are hard-blocked in both the transition layer and public catalog validator.
- No candidate is pre-approved. `resource_approvals.example.json` is an empty template only.
- Commands are restricted to the configured `ADMIN_USER_ID` and private chat.
- Every decision requires a rationale; C-tier approvals also require a public caveat.
- Each transition appends actor, timestamp, old status, new status, and rationale to the record history.
- Revoke clears the current approval fields but preserves the complete decision history.

## Admin commands

After the feature is deliberately enabled with a durable absolute file path:

- `/resourceaudit` — list pending research candidates.
- `/resourceaudit R001` — inspect a candidate's evidence notes and current decision.
- `/resourceapprove R001 | rationale` — approve A/B tier candidate.
- `/resourceapprove R025 | rationale | public caveat` — approve C-tier candidate with public warning.
- `/resourcehold R001 | rationale` — hold pending more evidence.
- `/resourcereject R001 | rationale` — reject a pending/held candidate.
- `/resourcerevoke R001 | rationale` — revoke an existing approval.

A held candidate can be reconsidered with a new approval or rejection. Rejected candidates are terminal in this workflow. R008 and R036 cannot be approved, regardless of score or manifest contents.

## Storage decision for the current Render Free service

The connected Render service `tg-index-bot` is currently a Free web service. Render's current documentation says persistent disks are available only for paid web services, private services, and background workers. The free service's ordinary filesystem is ephemeral, so the local JSON store must not be enabled there.

The research branch now includes a GitHub Contents API store as a no-extra-Render-resource alternative:

- It reads/writes only `resource_approvals.json` on `research/resources-audit-2026-12-10`.
- It never targets `main`, PostgreSQL, or `data.json`.
- Configure `GITHUB_RESOURCE_APPROVALS_TOKEN` only after the code is deliberately released. Use a fine-grained token restricted to this repository with Contents read/write permission; never paste the token into chat or commit it.
- The service selects this backend when the token is present. If running on Render without this token, approval commands fail closed and refuse to use the ephemeral local filesystem.
- Concurrent updates are rejected rather than silently overwriting another reviewer's change; reload and retry after resolving the conflict.

For local development only, `RESOURCE_APPROVALS_FILE` may still point to an absolute local path. This local file store is not an acceptable production store on the current Free Render service.

The empty `resource_approvals.json` ledger is tracked on the research branch. No approvals are recorded. The existing `resource_approvals.example.json` remains a template. This project change does not configure a token, change Render environment variables, deploy, or modify the production database.

## Current state

- Approval transition rules, atomic local JSON store, and GitHub Contents API store are implemented and unit-tested.
- Admin command handlers remain disabled on Render until the GitHub token is deliberately configured after code release.
- No approval records have been created.
- R008 and R036 remain pending and blocked.
- PR #15 must remain Draft/Open and unmerged.
- No Render deployment or production database changes are part of this work.
