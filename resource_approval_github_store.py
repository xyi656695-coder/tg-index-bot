"""GitHub Contents API backend for the research-only approval manifest.

Writes are pinned to the research branch; the production branch is never targeted.
The token is read only from the process environment and is never included in errors.
"""
import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

from resource_approval_store import ApprovalStoreError

REPOSITORY = "xyi656695-coder/tg-index-bot"
BRANCH = "research/resources-audit-2026-12-10"
MANIFEST_PATH = "resource_approvals.json"
API_ROOT = "https://api.github.com"


def configured():
    return bool(os.getenv("GITHUB_RESOURCE_APPROVALS_TOKEN", "").strip())


def _request(method, path, payload=None):
    token = os.getenv("GITHUB_RESOURCE_APPROVALS_TOKEN", "").strip()
    if not token:
        raise ApprovalStoreError("GitHub approval storage is not configured")
    url = API_ROOT + path
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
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
        with urllib.request.urlopen(request, timeout=15) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and method == "GET":
            return None
        if exc.code in (409, 422):
            raise ApprovalStoreError("GitHub approval manifest changed concurrently; retry after reloading") from exc
        if exc.code in (401, 403):
            raise ApprovalStoreError("GitHub approval storage authorization failed") from exc
        raise ApprovalStoreError(f"GitHub approval storage request failed (HTTP {exc.code})") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise ApprovalStoreError("GitHub approval storage is temporarily unavailable") from exc


def _validate(manifest):
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ApprovalStoreError("unsupported approval manifest schema")
    if not isinstance(manifest.get("approvals"), dict):
        raise ApprovalStoreError("manifest approvals must be an object")
    return manifest


def load_manifest():
    path = urllib.parse.quote(MANIFEST_PATH, safe="/")
    branch = urllib.parse.quote(BRANCH, safe="")
    result = _request(
        "GET",
        f"/repos/{REPOSITORY}/contents/{path}?ref={branch}",
    )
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


def save_manifest(manifest):
    _validate(manifest)
    path = urllib.parse.quote(MANIFEST_PATH, safe="/")
    branch = urllib.parse.quote(BRANCH, safe="")
    current = _request(
        "GET",
        f"/repos/{REPOSITORY}/contents/{path}?ref={branch}",
    )
    payload = {
        "message": "Record resource approval decision",
        "content": base64.b64encode(
            (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        ).decode("ascii"),
        "branch": BRANCH,
    }
    if current is not None:
        sha = current.get("sha")
        if not sha:
            raise ApprovalStoreError("GitHub approval manifest SHA is missing")
        payload["sha"] = sha
    _request(
        "PUT",
        f"/repos/{REPOSITORY}/contents/{path}",
        payload,
    )
