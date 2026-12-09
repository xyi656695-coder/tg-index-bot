import unittest
from unittest.mock import patch

from link_checker import validate_public_telegram_url, check_telegram_link


class TelegramLinkValidationTests(unittest.TestCase):
    @patch("link_checker.socket.getaddrinfo")
    def test_public_t_me_link_is_accepted(self, lookup):
        lookup.return_value = [(None, None, None, None, ("8.8.8.8", 443))]
        valid, reason = validate_public_telegram_url("https://t.me/example_group")
        self.assertTrue(valid)
        self.assertEqual(reason, "")

    def test_non_telegram_host_is_blocked(self):
        valid, reason = validate_public_telegram_url("https://example.com/group")
        self.assertFalse(valid)
        self.assertIn("只检查 Telegram", reason)

    def test_non_http_scheme_is_blocked(self):
        valid, reason = validate_public_telegram_url("ftp://t.me/example")
        self.assertFalse(valid)
        self.assertIn("http/https", reason)

    def test_credentials_are_blocked(self):
        valid, reason = validate_public_telegram_url("https://user:pass@t.me/example")
        self.assertFalse(valid)
        self.assertIn("用户名或密码", reason)

    def test_missing_path_is_blocked(self):
        valid, reason = validate_public_telegram_url("https://t.me/")
        self.assertFalse(valid)
        self.assertIn("缺少", reason)

    @patch("link_checker.socket.getaddrinfo")
    def test_private_dns_result_is_blocked(self, lookup):
        lookup.return_value = [(None, None, None, None, ("127.0.0.1", 443))]
        result = check_telegram_link("https://t.me/example_group")
        self.assertEqual(result["result"], "blocked")
        self.assertIsNone(result["http_status"])


if __name__ == "__main__":
    unittest.main()
