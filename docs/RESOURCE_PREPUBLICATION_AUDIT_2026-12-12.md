# Resource pre-publication audit — 2026-12-12

## Scope

This audit follows the owner instruction in chat: exclude R040 and R043; keep the hard-blocked R008 and R036 on hold; prepare the remaining 44 research candidates for publication review.

This is a review artifact only. It does not approve candidates, modify the live public catalog, change data.json, touch PostgreSQL, change Render configuration, or deploy the bot.

## Current approval ledger

- Candidate scope after exclusions: 44.
- Existing explicit approval records: R001, R002, R003, R018, R020 (5).
- Still awaiting an individual approval record: 39.
- Hard-blocked and excluded from this scope: R008, R036.
- Owner-excluded from this scope: R040, R043.

A research decision or tier is not an owner approval. The 39 pending records must pass the approval transition rules and receive an auditable rationale before the public catalog builder can include them.

## Telegram preview spot-check

On 2026-12-12, public Telegram preview pages were opened for the 39 pending candidates. 37 pages were accessible to the checker and 2 could not be fetched by the checker:

- R032 — Jabatan Penerangan Malaysia (JAPEN), https://t.me/jabatanpeneranganmalaysia
- R039 — ShopBack Moolah Savers, https://t.me/SBMoolahSavers

A fetch failure is not proof that a channel is invalid; these two entries need a manual Telegram/app or alternate official-source check before approval. Preview accessibility alone does not independently prove the operator's identity or content quality. Existing official-source cross-checks in the research file must still be reviewed, and third-party/commercial status must be represented accurately.

## Additional mandatory blockers

The public catalog builder requires an explicit approved record, valid region mapping, valid HTTPS Telegram link, a non-blocked research decision, and required public fields.

The following four C-tier candidates currently have no public caveat in the approval ledger and cannot be published until an accurate caveat is supplied:

- R025 — Official Kementerian Kesihatan Malaysia
- R046 — SG Tech & Games
- R050 — InaTEWS BMKG
- R053 — Anwar Ibrahim (official)

R025 and R050 have identity/link caveats in the research notes that must be preserved. R046 and R053 need caveats grounded in their evidence and actual operator status; do not invent assurances.

## Safe next actions

1. Finish manual checks for R032 and R039.
2. Review the source evidence and public-facing descriptions for all 39 pending candidates, with extra care for third-party, commercial, government, health, immigration, finance and emergency channels.
3. Record each explicit owner approval using the project's transition rules, with a real authorized actor identity, timestamp, rationale and C-tier public caveat.
4. Run the public catalog builder and validator; inspect the exact public-only export.
5. Only after review, create a separate implementation/release change for runtime integration. No production import or Render deployment is included here.

## Guardrails

- R008 and R036 remain hard-blocked.
- R040 and R043 remain excluded by owner instruction.
- Do not import CONSOLIDATED_REVIEW.json directly into DATA[groups].
- Do not configure the GitHub Contents token or enable research approval commands on the Render Free service.
- Do not merge or deploy this audit-only change as a production resource release.
