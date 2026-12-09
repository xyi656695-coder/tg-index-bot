from pathlib import Path
import unittest


class CommerceTestIsolationSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = (Path(__file__).resolve().parents[1] / "database.py").read_text(
            encoding="utf-8"
        )

    def test_real_expiry_reminders_exclude_test_orders(self):
        start = self.source.index("def list_orders_due_for_reminder")
        end = self.source.index("\ndef mark_expiry_reminder_sent", start)
        query = self.source[start:end]
        self.assertIn("AND NOT is_test_order", query)

    def test_real_expiry_notices_exclude_test_orders(self):
        start = self.source.index("def list_expired_orders_pending_notice")
        end = self.source.index("\ndef mark_expiry_notice_sent", start)
        query = self.source[start:end]
        self.assertIn("AND NOT o.is_test_order", query)

    def test_real_renewals_reject_test_orders(self):
        start = self.source.index("def create_renewal_order")
        end = self.source.index("\ndef cancel_unpaid_order", start)
        function = self.source[start:end]
        self.assertIn("AND is_test_order=FALSE", function)

    def test_formal_ad_publication_rejects_test_orders(self):
        start = self.source.index("def record_published_ad")
        end = self.source.index("\ndef create_expiry_test_ad", start)
        function = self.source[start:end]
        self.assertIn("AND is_test_order=FALSE", function)
        self.assertIn("if updated.rowcount != 1:", function)
        self.assertIn("只有真实且已批准的订单才能发布正式广告", function)


if __name__ == "__main__":
    unittest.main()
