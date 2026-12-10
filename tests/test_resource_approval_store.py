import json
import tempfile
import unittest
from pathlib import Path

from resource_approval_store import ApprovalStoreError, load_manifest, save_manifest


class ApprovalManifestStoreTests(unittest.TestCase):
    def test_missing_file_returns_empty_manifest_without_creating_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approvals.json"
            self.assertEqual(load_manifest(path), {"schema_version": 1, "approvals": {}})
            self.assertFalse(path.exists())

    def test_save_and_reload_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approvals.json"
            manifest = {"schema_version": 1, "approvals": {"R001": {"publication_status": "approved"}}}
            save_manifest(path, manifest)
            self.assertEqual(load_manifest(path), manifest)

    def test_relative_paths_are_rejected(self):
        with self.assertRaises(ApprovalStoreError):
            load_manifest("approvals.json")
        with self.assertRaises(ApprovalStoreError):
            save_manifest("approvals.json", {"schema_version": 1, "approvals": {}})

    def test_invalid_manifest_schema_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approvals.json"
            path.write_text(json.dumps({"schema_version": 2, "approvals": {}}), encoding="utf-8")
            with self.assertRaises(ApprovalStoreError):
                load_manifest(path)

    def test_malformed_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "approvals.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(ApprovalStoreError):
                load_manifest(path)


if __name__ == "__main__":
    unittest.main()
