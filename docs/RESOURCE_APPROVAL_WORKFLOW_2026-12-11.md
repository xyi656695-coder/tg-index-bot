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

## Enabling the command store

The command handlers are present in the research branch but remain disabled unless `RESOURCE_APPROVALS_FILE` is configured with an **absolute path**.

The path must be on storage that survives process restarts and redeploys. A normal Render service filesystem may be ephemeral; do not enable this on Render until durable storage is explicitly arranged and tested. This project change does not add a disk, create a Render resource, change environment variables, or deploy anything.

Example path format only (not configured): `/var/data/resource_approvals.json`.

The empty template is `resource_approvals.example.json`. Copy it to the configured persistent location before enabling commands. Do not put approval history into `data.json` or the production database.

## Current state

- Approval transition rules and atomic JSON store are implemented and unit-tested.
- Admin command handlers are implemented, but remain disabled without `RESOURCE_APPROVALS_FILE`.
- No approval records have been created.
- R008 and R036 remain pending and blocked.
- PR #15 must remain Draft/Open and unmerged.
- No Render deployment or production database changes are part of this work.
