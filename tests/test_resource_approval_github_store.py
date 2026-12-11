import base64
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from resource_approval_github_store import (
    ApprovalStoreError,
    BASE_BRANCH,
    MANIFEST_PATH,
    REVIEW_BRANCH_PREFIX,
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


def encoded_manifest(manifest, sha="abc123"):
    return {
        "encoding": "base64",
        "content": base64.b64encode(json.dumps(manifest).encode("utf-8")).decode("ascii"),
        "sha": sha,
    }


class GitHubApprovalStoreTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GITHUB_RESOURCE_APPROVALS_TOKEN": "test-token"})
        self.env.start()
        self.addCleanup(self.env.stop)

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_missing_remote_file_returns_empty_manifest(self, mocked):
        mocked.side_effect = [
            FakeResponse([]),
            urllib.error.HTTPError("url", 404, "Not Found", {}, None),
        ]
        self.assertEqual(load_manifest(), {"schema_version": 1, "approvals": {}})

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_load_decodes_manifest_from_main_when_no_pr(self, mocked):
        manifest = {"schema_version": 1, "approvals": {"R001": {"publication_status": "approved"}}}
        mocked.side_effect = [FakeResponse([]), FakeResponse(encoded_manifest(manifest))]
        self.assertEqual(load_manifest(), manifest)
        self.assertIn("ref=main", mocked.call_args_list[1].args[0].full_url)

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_save_creates_review_branch_and_draft_pr_without_writing_main(self, mocked):
        mocked.side_effect = [
            FakeResponse([]),
            FakeResponse({"object": {"sha": "base123"}}),
            FakeResponse({"ref": "refs/heads/" + REVIEW_BRANCH_PREFIX + "abc123"}),
            FakeResponse({"sha": "manifest-sha"}),
            FakeResponse({"content": {"sha": "new-sha"}}),
            FakeResponse({"number": 12, "html_url": "https://github.com/example/repo/pull/12", "draft": True}),
        ]
        result = save_manifest({"schema_version": 1, "approvals": {}})
        requests = [call.args[0] for call in mocked.call_args_list]
        self.assertEqual(requests[4].method, "PUT")
        payload = json.loads(requests[4].data.decode("utf-8"))
        self.assertTrue(payload["branch"].startswith(REVIEW_BRANCH_PREFIX))
        self.assertEqual(payload["sha"], "manifest-sha")
        self.assertNotEqual(payload["branch"], BASE_BRANCH)
        pr_payload = json.loads(requests[5].data.decode("utf-8"))
        self.assertTrue(pr_payload["draft"])
        self.assertEqual(pr_payload["base"], BASE_BRANCH)
        self.assertEqual(result["pull_request_number"], 12)
        self.assertTrue(result["pull_request_url"].endswith("/12"))

    @patch("resource_approval_github_store.urllib.request.urlopen")
    def test_save_updates_existing_open_review_pr(self, mocked):
        branch = REVIEW_BRANCH_PREFIX + "existing"
        pull = {"number": 8, "html_url": "https://github.com/example/repo/pull/8",
                "draft": True, "head": {"ref": branch}}
        mocked.side_effect = [
            FakeResponse([pull]),
            FakeResponse({"sha": "current-sha"}),
            FakeResponse({"content": {"sha": "updated-sha"}}),
        ]
        result = save_manifest({"schema_version": 1, "approvals": {}})
        request = mocked.call_args_list[2].args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["branch"], branch)
        self.assertEqual(payload["sha"], "current-sha")
        self.assertTrue(result["updated"])
        self.assertEqual(result["pull_request_number"], 8)

    def test_missing_token_fails_closed(self):
        with patch.dict(os.environ, {"GITHUB_RESOURCE_APPROVALS_TOKEN": ""}):
            with self.assertRaises(ApprovalStoreError):
                load_manifest()


if __name__ == "__main__":
    unittest.main()
