import unittest

from bulk_resource_import import BulkResourceImportError, parse_bulk_resource_rows


class BulkResourceImportTests(unittest.TestCase):
    def test_parses_multiple_rows_and_keeps_pipe_in_description(self):
        rows = parse_bulk_resource_rows([
            "工具|资源 A|https://t.me/a|简介一",
            "资讯|资源 B|https://example.com/b|简介二|补充",
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["description"], "简介二|补充")

    def test_rejects_entire_batch_when_one_link_is_invalid(self):
        with self.assertRaises(BulkResourceImportError):
            parse_bulk_resource_rows([
                "工具|有效资源|https://t.me/ok|简介",
                "工具|无效资源|javascript:alert(1)|简介",
            ])

    def test_rejects_duplicate_existing_or_in_batch_links(self):
        with self.assertRaises(BulkResourceImportError):
            parse_bulk_resource_rows([
                "工具|重复资源|https://t.me/existing|简介",
            ], existing_links=["https://t.me/existing"])
        with self.assertRaises(BulkResourceImportError):
            parse_bulk_resource_rows([
                "工具|资源一|https://t.me/same|简介",
                "工具|资源二|https://t.me/same|简介",
            ])

    def test_enforces_batch_limit(self):
        rows = [f"工具|资源{i}|https://t.me/item{i}|简介" for i in range(21)]
        with self.assertRaises(BulkResourceImportError):
            parse_bulk_resource_rows(rows, limit=20)


if __name__ == "__main__":
    unittest.main()
