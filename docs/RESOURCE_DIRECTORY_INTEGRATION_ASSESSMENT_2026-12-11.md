# Resource Directory Integration Assessment — 2026-12-11

## Status and scope

This document records a read-only technical assessment of the current bot and a safe integration design for the 48-resource research catalog.

- Repository: `xyi656695-coder/tg-index-bot`
- Working branch: `research/resources-audit-2026-12-10`
- Related draft PR: #15
- This is a design/research artifact only. It does not modify runtime code, `data.json`, database rows, environment variables, or Render services.
- PR #15 must remain Draft/Open/unmerged. No deployment or production database changes are authorized by this work.

## 1. Existing runtime architecture observed

### Data source

- `bot.py` loads `data.json` at module startup through `load_data()`.
- Current `data.json` contains two existing entries: the platform's official channel and its discussion group.
- Runtime records are represented as `DATA["groups"]` dictionaries with `id`, `category`, `name`, `link`, and `description`.
- `save_data()` writes the full in-memory `DATA` snapshot back to `data.json`.
- When `DATABASE_URL` is configured, `sync_approved_resources_from_db()` reconciles database-managed approved resources with the JSON snapshot. Non-approved database-managed entries can be removed from the runtime snapshot by stable numeric `directory_id`.
- The research candidate IDs (for example `R001`) are strings and are not interchangeable with the existing numeric `directory_id` field used by PostgreSQL.

### Existing user navigation

- `/start` and `/index` open `show_home()`.
- `home_keyboard()` builds the category/home navigation, featured entries and popular entries.
- Category buttons use positional callback data (`cat|<category-index>`).
- `category_keyboard()` displays up to `GROUPS_PER_PAGE` entries, currently 20, with two buttons per row. It does not currently provide next/previous page controls.
- `menu_callback()` handles home, category, open-resource, info, featured and popular actions.
- `/search` and free-text search match the existing runtime name/details and return text results, not structured result cards.
- `/list` outputs all runtime entries as long text.
- Opening a resource already records click statistics when the database is available, then offers an external URL plus feedback/rating controls.

### Existing operational safeguards worth preserving

- Admin-only resource editing and approval commands already exist.
- Resource link checks are restricted to public Telegram hosts and do not follow redirects.
- User reports, ratings and click tracking already exist.
- Startup can continue with the JSON snapshot if database reconciliation fails.
- The current startup reconciliation and moderation tests should remain green.

## 2. Main integration gap

The 48-resource research catalog is not a production-ready runtime dataset.

It contains research-only information such as evidence URLs, audit notes, confidence, commercial relationships, score tiers and unresolved review decisions. The bot's current runtime model has no explicit fields for country/region, operator group, recommendation tier, review state, caveats or source provenance.

**Do not load `CONSOLIDATED_REVIEW.json` directly into `DATA["groups"]`.** In particular, `record_text()` renders unknown dictionary keys, so copying research metadata into runtime records could expose internal audit notes or source evidence to users.

The score tier must not be treated as a publish/approval flag. A high score does not authorize publication; a candidate with an unresolved identity or safety issue remains blocked even if other dimensions score well.

## 3. Recommended target architecture

### Separate research and public runtime data

Keep these responsibilities separate:

1. `resource_candidates/CONSOLIDATED_REVIEW.json`: research evidence and review history; never imported directly by the bot.
2. A future curated public catalog export: only explicitly approved public fields and approved entries.
3. Existing `data.json` and PostgreSQL: current runtime directory and user/admin-managed entries; preserve current records and IDs.

A future public record should use an explicit whitelist, for example:

- `source_candidate_id`: original research ID such as `R012`, for traceability only.
- `directory_id`: stable numeric runtime ID compatible with the current database schema.
- `name`, `link`, `description`, `category`.
- `region_code` and `region_label`.
- `scenario_tags`.
- `source_type` and `operator_group` where appropriate.
- `recommendation_tier` (display hint only).
- `public_caveat` and `last_reviewed_at`.
- `publication_status`, which must be explicitly set to `approved` by the authorized review process.

Do not expose internal score breakdowns, private review notes, third-party risk annotations or evidence collection notes in public descriptions.

### Approval gate

A candidate may enter the future public export only if all of the following are true:

- Its review decision is no longer `pending`.
- Its publication status has been explicitly approved by the authorized owner.
- Its public Telegram link and destination are rechecked.
- The public display name, region, category and caveat are reviewed.
- Any commercial/affiliate status is represented honestly.
- High-impact government, health, finance, immigration and emergency information includes a primary-source verification reminder where needed.

R008 and R036 must remain excluded while pending. R025 and R050 require their documented identity/link caveats to be preserved. A/B/C scores alone never override these gates.

## 4. Proposed user navigation flow

Recommended first-level navigation:

1. Browse by scenario.
2. Filter or browse by country/region.
3. Browse by category.
4. Search by keyword.
5. Open a resource detail card.
6. Open the Telegram link, or return to results.

Resource detail cards should show only public-safe fields:

- Resource name and short purpose.
- Region / country.
- Official, third-party, commercial, personal-account or student-organization label.
- Recommendation tier (optional; never a trust or safety guarantee).
- Public caveat / verification reminder.
- Buttons: Open resource, Report a problem, Back to results.

### Callback and pagination design

- Use stable short slugs for regions and scenarios rather than array positions.
- Add page/offset to callback data; preserve Telegram's callback-data size limit.
- Use one callback namespace for browse actions and keep existing `open|`, `rate|`, and `report|` contracts stable.
- Add explicit previous/next controls and a visible page indicator.
- Rebuild result pages from the approved runtime catalog on each callback; do not trust stale button labels as authorization to open a resource.
- Validate every opened record against the current published runtime set.

### Search behavior

- Keep existing free-text search backward compatible.
- Extend search to match approved public fields such as region, scenario tags, category and operator label.
- Do not search internal research notes or evidence URLs in public chat.
- Paginate search results rather than truncating without navigation.

## 5. Implementation sequence (research branch only)

### Stage A — data contract and validation

- Define a public catalog schema and explicit field allowlist.
- Add a pure transformation/validation module that reads the research file but exports only explicitly approved records.
- Add hard checks for duplicate candidate IDs, duplicate normalized Telegram links, missing fields, invalid region/scenario IDs, unknown publication statuses and pending candidates.
- Keep the export empty or fixture-only until explicit publication approval is granted.

### Stage B — bot navigation

- Add scenario and region menus.
- Add category filters and page controls.
- Add public resource detail cards with caveats and existing feedback actions.
- Preserve existing /start, /index, /list, /search, open, rating and reporting behavior.

### Stage C — test coverage

- Unit tests for schema validation, allowlisting, approval gating and pending exclusion.
- Tests proving internal audit fields never appear in public text.
- Tests for pagination boundaries, stale callback handling and Telegram callback-data length.
- Regression tests for existing two static entries, DB reconciliation, resource opening, click tracking, reports and ratings.
- Test with mocked Telegram/database dependencies; no production DB connection.

### Stage D — review and release preparation

- Run the existing CI and new unit tests on the research branch.
- Inspect the generated public catalog diff and all public-facing labels.
- Obtain explicit approval before any PR status change, merge, production database import or Render deployment.

## 6. Acceptance criteria

- Existing two directory entries remain unchanged.
- Research-only and pending candidates cannot enter the public runtime catalog.
- R008 and R036 are excluded.
- No internal evidence URLs, raw audit notes or unverified risk claims appear in user-facing messages.
- Region and scenario filters return only approved published entries.
- Pagination supports all result counts without silently dropping entries.
- Existing resource open, rating, report and click-statistics flows continue to work.
- All tests pass without contacting production services.
- PR #15 remains Draft/Open/unmerged until the user explicitly authorizes otherwise.

## 7. Current decision

**Proceed with a schema/adapter and isolated tests on the research branch only. Do not change `bot.py`, `data.json`, PostgreSQL production data, Render configuration or deployment as part of this assessment.**