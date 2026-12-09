from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DirectoryStartupReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bot = (ROOT / "bot.py").read_text(encoding="utf-8")
        cls.database = (ROOT / "database.py").read_text(encoding="utf-8")

    def test_startup_snapshot_includes_approved_and_removed_rows(self):
        start = self.database.index("def list_directory_resources")
        end = self.database.index("\ndef set_resource_directory_id_by_link", start)
        query = self.database[start:end]
        self.assertIn("r.status='approved'", query)
        self.assertIn("r.status IN ('disabled','rejected')", query)
        self.assertIn("r.directory_id IS NOT NULL", query)

    def test_startup_sync_removes_non_approved_database_entries(self):
        start = self.bot.index("def sync_approved_resources_from_db")
        end = self.bot.index("\ndef record_name", start)
        sync = self.bot[start:end]
        self.assertIn('if status != "approved":', sync)
        self.assertIn('str(group.get("id")) != directory_id', sync)
        self.assertIn("removed_count", sync)

    def test_startup_sync_preserves_static_entries_and_avoids_id_collisions(self):
        start = self.bot.index("def sync_approved_resources_from_db")
        end = self.bot.index("\ndef record_name", start)
        sync = self.bot[start:end]
        self.assertIn("reserved_ids", sync)
        self.assertIn("database_ids", sync)
        self.assertIn("while str(next_id) in reserved_ids or str(next_id) in database_ids", sync)

    def test_database_failure_keeps_current_json_snapshot(self):
        start = self.bot.index("def sync_approved_resources_from_db")
        end = self.bot.index("\ndef record_name", start)
        sync = self.bot[start:end]
        self.assertIn("同步资源目录失败；保留当前 data.json", sync)
        self.assertIn("return", sync)


if __name__ == "__main__":
    unittest.main()
