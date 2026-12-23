"""Run: python -m unittest discover -s miniapp -p 'test_*.py' -v"""
import hashlib
import hmac
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from server import (AppServer, Catalog, RateLimit, Unauthorized, external_items,
                    merge_catalog, search_catalog, telegram_link, verify_init_data)

TOKEN = "12345:test-only-secret"
NOW = 1800000000


def signed(**changes):
    data = {"auth_date": str(NOW), "query_id": "AA", "user": json.dumps({"id": 42, "first_name": "测试"})}
    data.update(changes)
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    sig = hmac.new(secret, "\n".join(f"{k}={data[k]}" for k in sorted(data)).encode(), hashlib.sha256).hexdigest()
    return urlencode({**data, "hash": sig})


class AuthTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(verify_init_data(signed(), TOKEN, NOW)["id"], 42)

    def test_tampered(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed().replace("query_id=AA", "query_id=BB"), TOKEN, NOW)

    def test_wrong_token(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), "wrong", NOW)

    def test_duplicate(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed() + "&auth_date=" + str(NOW), TOKEN, NOW)

    def test_expired(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), TOKEN, NOW + 3601)

    def test_future(self):
        with self.assertRaises(Unauthorized):
            verify_init_data(signed(), TOKEN, NOW - 61)

    def test_user_invalid(self):
        for user in ('[]', '{}', '{"id":true}', '{"id":-1}'):
            with self.subTest(user=user), self.assertRaises(Unauthorized):
                verify_init_data(signed(user=user), TOKEN, NOW)


class CatalogTests(unittest.TestCase):
    def test_url_normalization(self):
        for url in ["https://t.me/Example/12", "https://t.me/s/example/24", "http://telegram.me/EXAMPLE?x=1"]:
            self.assertEqual(telegram_link(url), "https://t.me/example")

    def test_reject_websites_and_private_links(self):
        for url in ["https://evil.com/t.me/example", "https://t.me.evil.com/example",
                    "https://t.me@evil.com/example", "https://user@t.me/example",
                    "https://t.me/+secret", "https://t.me/c/123/22", "https://t.me/share/url",
                    "javascript:alert(1)", "https://t.me/example/foo", "https://t.me/example/1/2"]:
            self.assertEqual(telegram_link(url), "", url)

    def test_disabled_and_pending_never_resurface_from_legacy(self):
        rows = [
            {"name":"下架", "link":"https://t.me/Blocked", "status":"disabled", "directory_id":9},
            {"name":"待审", "link":"https://t.me/pending", "status":"pending"},
            {"name":"可用", "link":"https://t.me/approved", "status":"approved", "category":"工具"},
            {"name":"停用分类", "link":"https://t.me/inactive", "status":"approved", "active":False},
        ]
        legacy = [{"id":9,"link":"https://t.me/other"}, {"link":"https://t.me/s/blocked/42"},
                  {"link":"https://t.me/pending"}, {"link":"https://t.me/approved/1"},
                  {"link":"https://t.me/inactive"}, {"name":"静态","link":"https://t.me/static"}]
        items, blocked = merge_catalog(rows, legacy)
        self.assertEqual({item["id"] for item in items}, {"approved","static"})
        self.assertIn("https://t.me/blocked", blocked)

    def test_external_dedupe_and_block(self):
        raw = [{"url":"https://t.me/s/example/12","title":"甲"},
               {"url":"https://t.me/EXAMPLE/14","title":"乙"},
               {"url":"https://t.me/blocked","title":"下架"},
               {"url":"https://example.com","title":"网页"}]
        result=external_items(raw, {"https://t.me/blocked"})
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["source"], "external")

    def test_rank_and_filter(self):
        items, _ = merge_catalog([
            {"name":"搜搜", "link":"https://t.me/sousou", "status":"approved", "category":"工具"},
            {"name":"中文导航", "description":"搜搜 工具", "link":"https://t.me/nav123", "status":"approved", "category":"学习"}
        ], [])
        self.assertEqual(search_catalog(items, "搜搜")[0]["name"], "搜搜")
        self.assertEqual(len(search_catalog(items,"搜搜","学习")), 1)
        self.assertEqual(search_catalog(items,"不存在"), [])

    def test_rate_limit(self):
        limiter = RateLimit(2,60)
        self.assertTrue(limiter.allow(1))
        self.assertTrue(limiter.allow(1))
        self.assertFalse(limiter.allow(1))
        self.assertTrue(limiter.allow(2))


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.server = AppServer(("127.0.0.1", 0), TOKEN, Catalog(True))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def get(self, path, header=""):
        with urlopen(Request(self.base+path, headers={"X-Telegram-Init-Data":header}), timeout=3) as res:
            return json.loads(res.read())

    def test_demo_catalog_and_search(self):
        data=self.get("/api/catalog")
        self.assertTrue(data["demo"])
        self.assertEqual(data["total"], 2)
        q=urlencode({"q":"搜搜","page":1})
        self.assertEqual(self.get("/api/search?"+q)["total"], 2)

    def test_saved_checks_current_catalog(self):
        data = self.get("/api/saved?ids=sou261315,removed")
        self.assertEqual([item["id"] for item in data["items"]], ["sou261315"])

    def test_production_rejects_unsigned(self):
        self.server.catalog.demo=False
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/catalog")
        self.assertEqual(exc.exception.code,401)

    def test_invalid_page(self):
        with self.assertRaises(HTTPError) as exc:
            self.get("/api/search?page=0")
        self.assertEqual(exc.exception.code,400)

    def test_static(self):
        with urlopen(self.base+"/",timeout=3) as response:
            self.assertIn("搜搜".encode(), response.read())
            self.assertIn("no-store",response.headers["Cache-Control"])


if __name__ == "__main__":
    unittest.main()
