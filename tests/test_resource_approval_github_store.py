import base64
import json
import os
import unittest
from unittest.mock import patch

from resource_approval_github_store import (
    ApprovalStoreError,
    BRANCH,
    MANIFEST_PATH,
    load_manifest,
    save_manifest,
)


class FakeResponse:
    def __init__(self, value):
        self.value = value
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.value).encode("utf-8")


class GitHubApprovalStoreTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GITHUB_RESOURCE_APPROVALS_TOKEN": "test-token"})
        self.env.start()
        self.addCleanup(self.env.stop)

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_missing_remote_file_returns_empty_manifest(self, mocked):
        import urllib.error
        mocked.side_effect = urllib.error.HTTPError("url", 404, "Not Found", {}, None)
        self.assertEqual(load_manifest(), {"schema_version": 1, "approvals": {}})

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_load_decodes_manifest(self, mocked):
        manifest = {"schema_version": 1, "approvals": {"R001": {"publication_status": "approved"}}}
        mocked.return_value = FakeResponse({
            "encoding": "base64",
            "content": base64.b64encode(json.dumps(manifest).encode()).decode(),
            "sha": "abc123",
        })
        self.assertEqual(load_manifest(), manifest)

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_save_uses_sha_and_research_branch(self, mocked):
        mocked.side_effect = [
            FakeResponse({"sha": "abc123"}),
            FakeResponse({"content": {"sha": "def456"}}),
        ]
        save_manifest({"schema_version": 1, "approvals": {}})
        request = mocked.call_args_list[1].args[0]
        payload = json.loads(request.data.decode())
        self.assertEqual(payload["sha"], "abc123")
        self.assertEqual(payload["branch"], BRANCH)
        self.assertIn(MANIFEST_PATH, request.full_url)

    def test_missing_token_fails_closed(self):
        with patch.dict(os.environ, {"GITHUB_RESOURCE_APPROVALS_TOKEN": ""}):
            with self.assertRaises(ApprovalStoreError):
                load_manifest()


if __name__ == "__main__":
    unittest.main()
