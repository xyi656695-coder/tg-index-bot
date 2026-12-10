import json
import unittest
from pathlib import Path

from resource_approval import ApprovalError, transition_approval

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = json.loads((ROOT / "resource_candidates" / "CONSOLIDATED_REVIEW.json").read_text(encoding="utf-8"))
ACTOR = "123456789"
WHEN = "2026-12-11T10:00:00+08:00"


class ApprovalTransitionTests(unittest.TestCase):
    def transition(self, cid, current=None, target="approved", **kwargs):
        return transition_approval(
            RESEARCH, cid, current=current, target_status=target,
            actor=ACTOR, timestamp=WHEN, **kwargs
        )

    def test_approval_requires_explicit_actor_and_timezone_aware_timestamp(self):
        with self.assertRaises(ApprovalError):
            transition_approval(RESEARCH, "R001", actor="", timestamp=WHEN)
        with self.assertRaises(ApprovalError):
            transition_approval(RESEARCH, "R001", actor=ACTOR, timestamp="2026-12-11")

    def test_r008_and_r036_are_hard_blocked(self):
        for cid in ("R008", "R036"):
            with self.subTest(candidate_id=cid):
                with self.assertRaises(ApprovalError):
                    self.transition(cid)

    def test_p_tier_cannot_be_approved(self):
        with self.assertRaises(ApprovalError):
            self.transition("R008")

    def test_a_tier_can_be_explicitly_approved_and_audited(self):
        result = self.transition("R001", rationale="核验完成，批准公开。")
        self.assertEqual(result["publication_status"], "approved")
        self.assertEqual(result["approved_by"], ACTOR)
        self.assertEqual(result["approved_at"], WHEN)
        self.assertEqual(result["history"][0]["to_status"], "approved")

    def test_c_tier_requires_public_caveat(self):
        with self.assertRaises(ApprovalError):
            self.transition("R025", rationale="允许附条件公开。")
        result = self.transition(
            "R025", rationale="附条件公开。", public_caveat="官方归属仍需以官网为准。"
        )
        self.assertEqual(result["public_caveat"], "官方归属仍需以官网为准。")

    def test_hold_reject_and_revoke_require_rationale(self):
        with self.assertRaises(ApprovalError):
            self.transition("R001", target="hold")
        with self.assertRaises(ApprovalError):
            self.transition("R001", target="rejected")
        approved = self.transition("R001", rationale="批准。")
        with self.assertRaises(ApprovalError):
            self.transition("R001", current=approved, target="revoked")
        revoked = self.transition(
            "R001", current=approved, target="revoked", rationale="发现需要重新核验。"
        )
        self.assertEqual(revoked["publication_status"], "revoked")
        self.assertEqual(revoked["approved_by"], "")
        self.assertEqual([e["to_status"] for e in revoked["history"]], ["approved", "revoked"])

    def test_terminal_transition_rules_and_no_input_mutation(self):
        held = self.transition("R001", target="hold", rationale="补充证据后再审。")
        snapshot = dict(held)
        with self.assertRaises(ApprovalError):
            self.transition("R001", current=held, target="approved")
        self.assertEqual(held, snapshot)

    def test_held_candidate_can_be_reconsidered_with_a_new_decision(self):
        held = self.transition("R001", target="hold", rationale="等待补充证据。")
        approved = self.transition(
            "R001", current=held, rationale="补充证据已核验，批准。"
        )
        self.assertEqual(approved["publication_status"], "approved")
        self.assertEqual([e["to_status"] for e in approved["history"]], ["hold", "approved"])

    def test_approval_requires_rationale(self):
        with self.assertRaises(ApprovalError):
            self.transition("R001")

    def test_unknown_candidate_and_unknown_status_rejected(self):
        with self.assertRaises(ApprovalError):
            self.transition("R999")
        with self.assertRaises(ApprovalError):
            self.transition("R001", target="published")


if __name__ == "__main__":
    unittest.main()
