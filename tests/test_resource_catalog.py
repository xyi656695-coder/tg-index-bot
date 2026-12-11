import json
import unittest
from pathlib import Path

from resource_catalog import build_public_catalog, validate_public_catalog, CatalogValidationError

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = json.loads((ROOT / "resource_candidates" / "CONSOLIDATED_REVIEW.json").read_text(encoding="utf-8"))


class PublicCatalogGateTests(unittest.TestCase):
    def test_no_explicit_approvals_means_empty_catalog(self):
        self.assertEqual(build_public_catalog(RESEARCH), [])

    def test_pending_and_p_tier_candidates_are_blocked_even_if_approved(self):
        approvals = {
            cid: {"publication_status": "approved", "approved_by": "owner", "approved_at": "2026-12-11"}
            for cid in ("R008", "R036")
        }
        self.assertEqual(build_public_catalog(RESEARCH, approvals), [])

    def test_hard_blocked_candidates_stay_hidden_even_if_research_score_changes(self):
        research = json.loads(json.dumps(RESEARCH))
        for row in research["latest_research_round_37"]["results"]:
            if row["candidate_id"] in {"R008", "R036"}:
                row["decision"] = "keep"
                row["tier"] = "A"
        approvals = {
            cid: {"publication_status": "approved", "approved_by": "owner", "approved_at": "2026-12-11"}
            for cid in ("R008", "R036")
        }
        self.assertEqual(build_public_catalog(research, approvals), [])

    def test_approved_a_candidate_exports_only_public_fields(self):
        approvals = {"R001": {"publication_status": "approved", "approved_by": "owner", "approved_at": "2026-12-11"}}
        catalog = build_public_catalog(RESEARCH, approvals)
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]["region_code"], "global")
        self.assertEqual(validate_public_catalog(catalog), [])
        for private_field in ("evidence_urls", "verification_notes", "safety_notes", "score"):
            self.assertNotIn(private_field, catalog[0])

    def test_c_tier_requires_explicit_public_caveat(self):
        approval = {"publication_status": "approved", "approved_by": "owner", "approved_at": "2026-12-11"}
        self.assertEqual(build_public_catalog(RESEARCH, {"R025": approval}), [])
        approval["public_caveat"] = "官方归属存在保留，请以官网为准。"
        catalog = build_public_catalog(RESEARCH, {"R025": approval})
        self.assertEqual([item["candidate_id"] for item in catalog], ["R025"])

    def test_non_telegram_url_is_rejected(self):
        research = {
            "candidates": [{"candidate_id": "X", "name": "X", "link": "https://example.com/x", "category": "x", "content_summary": "x"}],
            "latest_research_round_37": {"results": [{"candidate_id": "X", "decision": "keep", "tier": "A"}]},
            "latest_research_round_38": {"audit_date": "2026-12-11", "navigation": {"regions": [{"id": "global", "label": "Global", "candidate_ids": ["X"]}], "scenarios": []}, "operator_groups": []},
        }
        approvals = {"X": {"publication_status": "approved", "approved_by": "owner", "approved_at": "2026-12-11"}}
        with self.assertRaises(CatalogValidationError):
            build_public_catalog(research, approvals)

    def test_region_map_covers_each_candidate_once(self):
        regions = RESEARCH["latest_research_round_38"]["navigation"]["regions"]
        ids = [cid for region in regions for cid in region["candidate_ids"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(ids), {item["candidate_id"] for item in RESEARCH["candidates"]})


    def test_checked_in_approval_manifest_exposes_only_the_44_owner_approved_candidates(self):
        manifest = json.loads((ROOT / "resource_approvals.json").read_text(encoding="utf-8"))
        catalog = build_public_catalog(RESEARCH, manifest.get("approvals", {}))
        expected = {
            item["candidate_id"] for item in RESEARCH["candidates"]
            if item["candidate_id"] not in {"R008", "R036", "R040", "R043"}
        }
        actual = {item["candidate_id"] for item in catalog}
        self.assertEqual(actual, expected)
        self.assertEqual(len(catalog), 44)
        self.assertEqual(validate_public_catalog(catalog), [])
        for candidate_id in ("R008", "R036", "R040", "R043"):
            self.assertNotIn(candidate_id, actual)
        for item in catalog:
            if item["recommendation_tier"] == "C":
                self.assertTrue(item["public_caveat"])


if __name__ == "__main__":
    unittest.main()
