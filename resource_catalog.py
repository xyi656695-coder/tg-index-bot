"""Isolated public catalog builder. No Telegram, DB, filesystem, or network dependencies."""
from collections import Counter
from datetime import date
from urllib.parse import urlsplit

from resource_approval import HARD_BLOCKED_CANDIDATE_IDS

PUBLIC_FIELDS = {
    "candidate_id", "name", "link", "category", "description",
    "region_code", "region_label", "scenario_tags", "source_type",
    "operator_group", "recommendation_tier", "public_caveat",
    "last_reviewed_at", "publication_status",
}
BLOCKED_DECISIONS = {"pending", "preliminary_hold", "reject", "excluded"}


class CatalogValidationError(ValueError):
    pass


def _telegram_link(value):
    link = str(value or "").strip()
    try:
        parsed = urlsplit(link)
    except ValueError as exc:
        raise CatalogValidationError("invalid URL") from exc
    if parsed.scheme != "https" or parsed.hostname not in {"t.me", "telegram.me"}:
        raise CatalogValidationError("only HTTPS Telegram links are allowed")
    if parsed.username or parsed.password or parsed.port or not parsed.path.strip("/"):
        raise CatalogValidationError("invalid Telegram URL structure")
    if parsed.query or parsed.fragment:
        raise CatalogValidationError("query strings and fragments are not allowed")
    return link


def _indexes(research):
    candidates = research.get("candidates")
    if not isinstance(candidates, list):
        raise CatalogValidationError("candidates must be a list")
    candidate_index = {}
    for item in candidates:
        if not isinstance(item, dict):
            raise CatalogValidationError("candidate must be an object")
        cid = str(item.get("candidate_id") or "").strip()
        if not cid or cid in candidate_index:
            raise CatalogValidationError("missing or duplicate candidate_id")
        candidate_index[cid] = item

    scores = {
        str(item.get("candidate_id")): item
        for item in (research.get("latest_research_round_37") or {}).get("results", [])
        if isinstance(item, dict) and item.get("candidate_id")
    }
    round38 = research.get("latest_research_round_38") or {}
    navigation = round38.get("navigation") or {}
    regions = {}
    for region in navigation.get("regions", []):
        rid, label = str(region.get("id") or "").strip(), str(region.get("label") or "").strip()
        if not rid or not label:
            raise CatalogValidationError("region requires id and label")
        for cid in region.get("candidate_ids", []):
            if cid not in candidate_index or cid in regions:
                raise CatalogValidationError("unknown or multiply assigned region candidate")
            regions[cid] = {"id": rid, "label": label}

    scenarios = {}
    for scenario in navigation.get("scenarios", []):
        sid = str(scenario.get("id") or "").strip()
        if not sid:
            raise CatalogValidationError("scenario id is required")
        scenarios[sid] = list(scenario.get("candidate_ids", []))
        if any(cid not in candidate_index for cid in scenarios[sid]):
            raise CatalogValidationError("unknown candidate in scenario")

    operators = {}
    for operator in round38.get("operator_groups", []):
        oid, label = str(operator.get("id") or "").strip(), str(operator.get("label") or "").strip()
        if not oid or not label:
            raise CatalogValidationError("operator group requires id and label")
        for cid in operator.get("candidate_ids", []):
            if cid not in candidate_index or cid in operators:
                raise CatalogValidationError("unknown or multiply assigned operator candidate")
            operators[cid] = label
    return candidate_index, scores, regions, scenarios, operators, str(round38.get("audit_date") or "")


def build_public_catalog(research, approvals=None):
    """Only a separate, explicit owner approval can publish a candidate."""
    approvals = approvals or {}
    candidates, scores, regions, scenarios, operators, audit_date = _indexes(research)
    scenario_tags = {}
    for sid, ids in scenarios.items():
        for cid in ids:
            scenario_tags.setdefault(cid, []).append(sid)

    result, seen_links = [], set()
    for cid, candidate in candidates.items():
        if cid in HARD_BLOCKED_CANDIDATE_IDS:
            continue
        approval = approvals.get(cid)
        if not isinstance(approval, dict):
            continue
        if str(approval.get("publication_status") or "").lower() != "approved":
            continue
        if not str(approval.get("approved_by") or "").strip():
            continue
        try:
            date.fromisoformat(str(approval.get("approved_at") or "")[:10])
        except ValueError:
            continue

        score = scores.get(cid, {})
        decision = str(score.get("decision") or "").lower()
        tier = str(score.get("tier") or "").upper()
        if decision in BLOCKED_DECISIONS or tier == "P":
            continue
        region = regions.get(cid)
        if not region:
            continue
        link = _telegram_link(candidate.get("link"))
        normalized = link.rstrip("/").casefold()
        if normalized in seen_links:
            raise CatalogValidationError("duplicate normalized Telegram link")
        seen_links.add(normalized)

        caveat = str(approval.get("public_caveat") or "").strip()
        if tier == "C" and not caveat:
            continue
        name = str(candidate.get("name") or "").strip()
        category = str(candidate.get("category") or "").strip()
        description = str(candidate.get("content_summary") or "").strip()
        if not name or not category or not description:
            continue

        result.append({
            "candidate_id": cid,
            "name": name,
            "link": link,
            "category": category,
            "description": description,
            "region_code": region["id"],
            "region_label": region["label"],
            "scenario_tags": sorted(scenario_tags.get(cid, [])),
            "source_type": str(candidate.get("source_type") or "未核实"),
            "operator_group": operators.get(cid, ""),
            "recommendation_tier": tier if tier in {"A", "B", "C"} else "",
            "public_caveat": caveat,
            "last_reviewed_at": audit_date,
            "publication_status": "approved",
        })
    result.sort(key=lambda item: ({"A": 0, "B": 1, "C": 2}.get(item["recommendation_tier"], 3), item["name"].casefold()))
    return result


def validate_public_catalog(catalog):
    errors = []
    if not isinstance(catalog, list):
        return ["catalog must be a list"]
    ids, links = [], []
    for index, item in enumerate(catalog):
        prefix = f"catalog[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} must be an object")
            continue
        missing, extra = PUBLIC_FIELDS - set(item), set(item) - PUBLIC_FIELDS
        if missing:
            errors.append(f"{prefix} missing fields: {', '.join(sorted(missing))}")
        if extra:
            errors.append(f"{prefix} contains non-public fields: {', '.join(sorted(extra))}")
        candidate_id = str(item.get("candidate_id") or "")
        ids.append(candidate_id)
        if candidate_id in HARD_BLOCKED_CANDIDATE_IDS:
            errors.append(f"{prefix} candidate is hard-blocked")
        if item.get("publication_status") != "approved":
            errors.append(f"{prefix} is not approved")
        if item.get("recommendation_tier") == "P":
            errors.append(f"{prefix} has blocked P tier")
        try:
            links.append(_telegram_link(item.get("link")).rstrip("/").casefold())
        except CatalogValidationError as exc:
            errors.append(f"{prefix} invalid link: {exc}")
        if not isinstance(item.get("scenario_tags"), list):
            errors.append(f"{prefix} scenario_tags must be a list")
    if any(n > 1 for n in Counter(ids).values()):
        errors.append("duplicate candidate IDs")
    if any(n > 1 for n in Counter(links).values()):
        errors.append("duplicate normalized Telegram links")
    return errors
