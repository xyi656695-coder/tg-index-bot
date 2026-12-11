"""GitHub PR-backed storage for the research-only approval manifest.

Render writes go only to a dedicated review branch and draft pull request.
The running bot never writes the production branch; human merge is required.
"""
import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid

from resource_approval_store import ApprovalStoreError

REPOSITORY = "xyi656695-coder/tg-index-bot"
BASE_BRANCH = "main"
MANIFEST_PATH = "resource_approvals.json"
REVIEW_BRANCH_PREFIX = "resource-approval/review-"
API_ROOT = "https://api.github.com"


def configured():
    return bool(os.getenv("GITHUB_RESOURCE_APPROVALS_TOKEN", "").strip())


def _request(method, path, payload=None):
    token = os.getenv("GITHUB_RESOURCE_APPROVALS_TOKEN", "").strip()
    if not token:
        raise ApprovalStoreError("GitHub approval storage is not configured")
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        API_ROOT + path,
        data=body,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "tg-index-bot-resource-approval-store",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and method == "GET":
            return None
        if exc.code in (409, 422):
            raise ApprovalStoreError("GitHub review branch changed concurrently; reload and retry") from exc
        if exc.code in (401, 403):
            raise ApprovalStoreError(
                "GitHub approval storage authorization failed; token needs Contents and Pull requests write access"
            ) from exc
        raise ApprovalStoreError(f"GitHub approval storage request failed (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ApprovalStoreError("GitHub approval storage is temporarily unavailable") from exc


def _validate(manifest):
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ApprovalStoreError("unsupported approval manifest schema")
    if not isinstance(manifest.get("approvals"), dict):
        raise ApprovalStoreError("manifest approvals must be an object")
    return manifest


def _manifest_path(branch):
    path = urllib.parse.quote(MANIFEST_PATH, safe="/")
    ref = urllib.parse.quote(branch, safe="")
    return f"/repos/{REPOSITORY}/contents/{path}?ref={ref}"


def _open_review_pr():
    pulls = _request(
        "GET",
        f"/repos/{REPOSITORY}/pulls?state=open&base={BASE_BRANCH}&per_page=100",
    ) or []
    for pull in pulls:
        head = pull.get("head") or {}
        if str(head.get("ref") or "").startswith(REVIEW_BRANCH_PREFIX):
            return pull
    return None


def _read_manifest(branch):
    result = _request("GET", _manifest_path(branch))
    if result is None:
        return {"schema_version": 1, "approvals": {}}
    if not isinstance(result, dict) or result.get("encoding") != "base64":
        raise ApprovalStoreError("GitHub approval manifest response is invalid")
    try:
        raw = base64.b64decode(result.get("content", ""), validate=False)
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApprovalStoreError("GitHub approval manifest content is invalid") from exc
    return _validate(manifest)


def load_manifest():
    pull = _open_review_pr()
    branch = ((pull or {}).get("head") or {}).get("ref") or BASE_BRANCH
    return _read_manifest(branch)


def _write_manifest(branch, manifest):
    current = _request("GET", _manifest_path(branch))
    payload = {
        "message": "Submit resource approval decision for human review",
        "content": base64.b64encode(
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        ).decode("ascii"),
        "branch": branch,
    }
    if current is not None:
        sha = current.get("sha")
        if not sha:
            raise ApprovalStoreError("GitHub approval manifest SHA is missing")
        payload["sha"] = sha
    path = urllib.parse.quote(MANIFEST_PATH, safe="/")
    _request("PUT", f"/repos/{REPOSITORY}/contents/{path}", payload)


def save_manifest(manifest):
    _validate(manifest)
    pull = _open_review_pr()
    if pull:
        branch = pull["head"]["ref"]
        _write_manifest(branch, manifest)
        return {
            "pull_request_number": pull.get("number"),
            "pull_request_url": pull.get("html_url"),
            "branch": branch,
            "draft": bool(pull.get("draft", True)),
            "updated": True,
        }

    branch = REVIEW_BRANCH_PREFIX + uuid.uuid4().hex[:10]
    base_ref = _request("GET", f"/repos/{REPOSITORY}/git/ref/heads/{BASE_BRANCH}")
    if not isinstance(base_ref, dict) or not (base_ref.get("object") or {}).get("sha"):
        raise ApprovalStoreError("GitHub base branch could not be resolved")
    _request(
        "POST",
        f"/repos/{REPOSITORY}/git/refs",
        {"ref": "refs/heads/" + branch, "sha": base_ref["object"]["sha"]},
    )
    _write_manifest(branch, manifest)
    pull_result = _request(
        "POST",
        f"/repos/{REPOSITORY}/pulls",
        {
            "title": "Review resource approval manifest",
            "head": branch,
            "base": BASE_BRANCH,
            "draft": True,
            "body": (
                "## Resource approval decision review\n\n"
                "This draft PR was created by the Telegram bot. It contains only a proposed "
                "change to resource_approvals.json.\n\n"
                "- No production branch was written by the running bot.\n"
                "- The change does not take effect until a human reviews and merges this PR.\n"
                "- Review candidate evidence, rationale, status transitions, and any public caveat "
                "before marking this PR ready and merging."
            ),
        },
    )
    return {
        "pull_request_number": pull_result.get("number"),
        "pull_request_url": pull_result.get("html_url"),
        "branch": branch,
        "draft": bool(pull_result.get("draft", True)),
        "updated": False,
    }
