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

Render's current documentation confirms that Free web services cannot attach persistent disks and their local files are lost on restart, redeploy, or spin-down. Free Key Value does not persist data, and Free Postgres expires after 30 days. Therefore, none of these is suitable as a durable approval ledger for this workflow.

A GitHub Contents API backend exists for research-branch-only storage, but it writes a commit directly to `research/resources-audit-2026-12-10`. It does **not** create a reviewable PR for each decision. A fine-grained token with Contents write permission would therefore let the running bot bypass the human PR review gate. For that reason:

- Do not configure `GITHUB_RESOURCE_APPROVALS_TOKEN` on Render.
- Research-candidate approval commands are deliberately disabled on Render, even if that token is present.
- Do not configure `RESOURCE_APPROVALS_FILE` on Render Free; its filesystem is ephemeral.
- The GitHub API backend remains an isolated implementation/test utility, not an enabled production approval path.
- The safe current workflow is manual, assistant-mediated changes to the empty `resource_approvals.json` on this research branch, with each decision reviewed in PR #15 before any later release.
- No candidate is approved by this change. R008 and R036 remain blocked.

For local development only, `RESOURCE_APPROVALS_FILE` may point to an absolute local path. Local test data must not be treated as the shared or authoritative approval ledger.

This project change does not configure a token, change Render environment variables, deploy, modify PostgreSQL, or modify `data.json`.
## Current state

- Approval transition rules, atomic local JSON store, and GitHub Contents API store are implemented and unit-tested.
- Admin command handlers remain disabled on Render; a GitHub token is intentionally not sufficient because the current backend commits directly rather than opening a review PR.
- No approval records have been created.
- R008 and R036 remain pending and blocked.
- PR #15 must remain Draft/Open and unmerged.
- No Render deployment or production database changes are part of this work.
