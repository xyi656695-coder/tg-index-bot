import unittest

from scripts.database_target_guard import (
    EXPECTED_TEST_DATABASE_HOST,
    validate_test_database_url,
)


class TestDatabaseTargetGuardTests(unittest.TestCase):
    def test_exact_test_endpoint_is_accepted(self):
        url = (
            f"postgresql://tester:secret@{EXPECTED_TEST_DATABASE_HOST}/neondb"
            "?sslmode=require"
        )
        parsed = validate_test_database_url(url)
        self.assertEqual(parsed.hostname, EXPECTED_TEST_DATABASE_HOST)
        self.assertEqual(parsed.path, "/neondb")

    def test_other_neon_endpoint_is_rejected(self):
        url = "postgresql://tester:secret@ep-production.aws.neon.tech/neondb"
        with self.assertRaisesRegex(RuntimeError, "未指向已确认的 Neon 测试项目"):
            validate_test_database_url(url)

    def test_same_endpoint_with_different_database_is_rejected(self):
        url = (
            f"postgresql://tester:secret@{EXPECTED_TEST_DATABASE_HOST}/production"
        )
        with self.assertRaises(RuntimeError):
            validate_test_database_url(url)

    def test_non_postgres_scheme_is_rejected(self):
        url = f"https://{EXPECTED_TEST_DATABASE_HOST}/neondb"
        with self.assertRaises(RuntimeError):
            validate_test_database_url(url)

    def test_empty_url_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "缺少 TEST_DATABASE_URL"):
            validate_test_database_url("")

    def test_malformed_url_is_rejected(self):
        with self.assertRaises(RuntimeError):
            validate_test_database_url("postgresql://[invalid")


if __name__ == "__main__":
    unittest.main()
