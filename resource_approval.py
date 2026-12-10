"""Pure, auditable resource approval transitions. No Telegram, DB, filesystem, or network access."""

from datetime import datetime

# These candidates must remain outside the public catalog until a separate
# evidence review explicitly changes the project policy in a future revision.
HARD_BLOCKED_CANDIDATE_IDS = {"R008", "R036"}
VALID_TARGETS = {"approved", "hold", "rejected", "revoked"}
REASON_REQUIRED = {"hold", "rejected", "revoked"}


class ApprovalError(ValueError):
    """Raised when a requested approval transition is not permitted."""


def _candidate_index(research):
    candidates = research.get("candidates")
    if not isinstance(candidates, list):
        raise ApprovalError("research candidates must be a list")
    index = {}
    for item in candidates:
        if not isinstance(item, dict):
            raise ApprovalError("candidate must be an object")
        candidate_id = str(item.get("candidate_id") or "").strip()
        if not candidate_id or candidate_id in index:
            raise ApprovalError("candidate IDs must be present and unique")
        index[candidate_id] = item
    return index


def _timestamp(value):
    raw = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ApprovalError("timestamp must be ISO-8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ApprovalError("timestamp must include a timezone")
    return parsed.isoformat()


def transition_approval(
    research,
    candidate_id,
    current=None,
    target_status="approved",
    actor="",
    timestamp="",
    rationale="",
    public_caveat="",
):
    """Return a new approval record; never mutates the supplied record."""
    cid = str(candidate_id or "").strip()
    if cid in HARD_BLOCKED_CANDIDATE_IDS:
        raise ApprovalError(f"{cid} is hard-blocked pending separate evidence review")
    candidates = _candidate_index(research)
    if cid not in candidates:
        raise ApprovalError(f"unknown candidate: {cid}")

    target = str(target_status or "").strip().lower()
    if target not in VALID_TARGETS:
        raise ApprovalError(f"unsupported target status: {target}")

    reviewer = str(actor or "").strip()
    if not reviewer:
        raise ApprovalError("reviewer identity is required")
    when = _timestamp(timestamp)
    reason = str(rationale or "").strip()
    caveat = str(public_caveat or "").strip()
    if not reason:
        raise ApprovalError(f"rationale is required for {target}")

    previous = dict(current or {})
    previous_status = str(previous.get("publication_status") or "pending").lower()
    if target == "approved":
        if previous_status not in {"pending", "hold"}:
            raise ApprovalError("only pending or held candidates can be approved")
        score_index = {
            str(row.get("candidate_id")): row
            for row in (research.get("latest_research_round_37") or {}).get("results", [])
            if isinstance(row, dict) and row.get("candidate_id")
        }
        score = score_index.get(cid, {})
        if str(score.get("decision") or "").lower() in {"pending", "preliminary_hold", "reject", "excluded"}:
            raise ApprovalError("research decision blocks publication")
        tier = str(score.get("tier") or "").upper()
        if tier == "P":
            raise ApprovalError("P-tier candidates cannot be approved")
        if tier == "C" and not caveat:
            raise ApprovalError("C-tier candidates require a public caveat")
    elif target in {"hold", "rejected"}:
        if previous_status not in {"pending", "hold"} or previous_status == target:
            raise ApprovalError(f"candidate cannot be moved from {previous_status} to {target}")
    elif target == "revoked":
        if previous_status != "approved":
            raise ApprovalError("only approved candidates can be revoked")

    history = list(previous.get("history") or [])
    event = {
        "from_status": previous_status,
        "to_status": target,
        "actor": reviewer,
        "timestamp": when,
        "rationale": reason,
    }
    history.append(event)

    result = {
        "candidate_id": cid,
        "publication_status": target,
        "approved_by": reviewer if target == "approved" else "",
        "approved_at": when if target == "approved" else "",
        "public_caveat": caveat if target == "approved" else "",
        "last_reviewed_by": reviewer,
        "last_reviewed_at": when,
        "rationale": reason,
        "history": history,
    }
    return result
