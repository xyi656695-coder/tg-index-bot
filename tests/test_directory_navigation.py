import unittest

from directory_navigation import (
    build_filter_menu, callback_data, filter_resources, paginate,
    parse_callback, resource_callback_data, resource_detail_text,
)


def item(name, **kwargs):
    base = {
        "name": name, "publication_status": "approved",
        "scenario_tags": ["news"], "region_code": "singapore",
        "category": "新闻资讯", "recommendation_tier": "A",
        "region_label": "新加坡", "description": "公开介绍",
        "source_type": "第三方", "link": "https://t.me/example",
        "public_caveat": "",
    }
    base.update(kwargs)
    return base


class DirectoryNavigationTests(unittest.TestCase):
    def test_filter_only_returns_approved_items(self):
        resources = [item("A"), item("B", publication_status="pending"), item("C", region_code="malaysia", scenario_tags=["other"])]
        self.assertEqual([x["name"] for x in filter_resources(resources, "scenario", "news")], ["A"])
        self.assertEqual([x["name"] for x in filter_resources(resources, "region", "singapore")], ["A"])

    def test_pagination_boundaries(self):
        resources = [item(str(i)) for i in range(17)]
        first = paginate(resources, 0)
        middle = paginate(resources, 1)
        last = paginate(resources, 99)
        self.assertEqual((first["page"], first["pages"], len(first["items"])), (0, 3, 8))
        self.assertTrue(first["has_next"])
        self.assertTrue(middle["has_previous"])
        self.assertEqual((last["page"], len(last["items"])), (2, 1))
        self.assertFalse(last["has_next"])

    def test_callback_round_trip_and_rejects_bad_payload(self):
        payload = callback_data("scenario", "official_alerts", 2)
        self.assertLessEqual(len(payload.encode("utf-8")), 64)
        self.assertEqual(parse_callback(payload), {"kind": "scenario", "key": "official_alerts", "page": 2})
        self.assertIsNone(parse_callback("dir|x|bad|0"))
        self.assertIsNone(parse_callback("dir|s|news|-1"))

    def test_root_menu_actions_and_resource_callback(self):
        self.assertEqual(parse_callback("dir|home"), {"action": "home"})
        self.assertEqual(parse_callback("dir|regions"), {"action": "regions"})
        self.assertEqual(parse_callback(resource_callback_data("R036")), {
            "action": "view", "candidate_id": "R036"
        })

    def test_menu_rows_have_at_most_two_buttons(self):
        rows = build_filter_menu("region", [
            {"id": "singapore", "label": "新加坡"},
            {"id": "malaysia", "label": "马来西亚"},
            {"id": "philippines", "label": "菲律宾"},
        ])
        self.assertEqual([len(row) for row in rows], [2, 1])
        self.assertEqual(parse_callback(rows[0][0][1])["key"], "singapore")

    def test_detail_escapes_html_and_excludes_internal_fields(self):
        resource = item("<script>alert(1)</script>", internal_review="do not show")
        rendered = resource_detail_text(resource)
        self.assertIn("&lt;script&gt;", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("internal_review", rendered)

    def test_detail_rejects_unapproved_or_unsafe_link(self):
        with self.assertRaises(ValueError):
            resource_detail_text(item("Hidden", publication_status="pending"))
        with self.assertRaises(ValueError):
            resource_detail_text(item("Bad", link="https://example.com"))


if __name__ == "__main__":
    unittest.main()
