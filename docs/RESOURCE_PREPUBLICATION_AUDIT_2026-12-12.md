# Resource pre-publication audit — 2026-12-12

## Owner scope

Per the owner's explicit instruction in chat: R040 and R043 are excluded; R008 and R036 remain hard-blocked; the other 44 candidates are approved for the curated public-catalog review path.

## Changes staged on this review branch

- 44/44 candidate approval records now exist in `resource_approvals.json`.
- 39 new approval records were added; the 5 pre-existing approvals were preserved.
- All approval entries include actor, timezone-aware timestamp, rationale and history.
- C-tier caveats were added for R025, R046, R050 and R053.
- A curated public-only export was generated at `public_catalog/resource_catalog.json`.
- Export contains 44 records: 23 A-tier, 17 B-tier and 4 C-tier.
- Export contains only the public field allowlist; research evidence URLs and internal review notes are not included.
- R008, R036, R040 and R043 are absent from the export.

## Link and identity checks

On 2026-12-12, Telegram public preview pages were accessible for 37 of the 39 newly approved candidates. Two preview pages could not be fetched directly by the checker, but alternate evidence was found:

- R032 — a Malaysian government publication lists `t.me/jabatanpeneranganmalaysia`; Telegram search preview also identifies the verified official JAPEN channel.
- R039 — ShopBack's official support/help-center social-platform list names `t.me/SBMoolahSavers`; the channel is a commercial promotions channel and should be presented as such.

Preview accessibility alone does not establish operator identity. Existing official-source evidence in the research file was retained for the remaining candidates. Commercial/third-party status remains visible through the public `source_type` field.

## Validation performed

- Exactly 44 records in export.
- All 14 required public fields present; no research-only fields.
- Every record has `publication_status=approved`.
- No duplicate candidate IDs or normalized Telegram links.
- No excluded or hard-blocked candidate is present.
- Every C-tier record has a public caveat.
- Region assignments and scenario/operator metadata were carried into the export.

## Production status

This remains a review-branch artifact and draft PR only. No live `data.json`, PostgreSQL, Render configuration or deployment has been changed. The bot's runtime directory remains unchanged until a separate integration/release change is reviewed and explicitly released.

## Next release gate

Review the exact 44 public-facing names, descriptions, categories, region labels, source types and caveats in the JSON export. Then implement the runtime adapter/navigation changes as a separate PR; do not import research metadata directly into `DATA["groups"]`.
