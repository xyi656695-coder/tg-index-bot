"""Small atomic JSON store for the separate resource approval manifest.

The store is intentionally opt-in: callers must provide a persistent file path.
It never connects to PostgreSQL or changes data.json.
"""
import json
import os
import tempfile
from pathlib import Path


class ApprovalStoreError(ValueError):
    """Raised for invalid or unavailable approval manifests."""


def load_manifest(path):
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise ApprovalStoreError("approval store path must be absolute")
    if not target.exists():
        return {"schema_version": 1, "approvals": {}}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApprovalStoreError("approval manifest cannot be read") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ApprovalStoreError("unsupported approval manifest schema")
    if not isinstance(data.get("approvals"), dict):
        raise ApprovalStoreError("manifest approvals must be an object")
    return data


def save_manifest(path, manifest):
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise ApprovalStoreError("approval store path must be absolute")
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ApprovalStoreError("unsupported approval manifest schema")
    if not isinstance(manifest.get("approvals"), dict):
        raise ApprovalStoreError("manifest approvals must be an object")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(manifest, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    except OSError as exc:
        raise ApprovalStoreError("approval manifest cannot be saved") from exc
