import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
import maintenance as m

class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory=Path(self.tmp.name)

    def test_https_validation(self):
        self.assertEqual(m.validated_https("https://abc.trycloudflare.com/"),"https://abc.trycloudflare.com")
        for url in ("http://abc.trycloudflare.com","https://127.0.0.1","https://abc.trycloudflare.com/api",
                    "https://abc.trycloudflare.com@evil.test","https://abc.trycloudflare.com?token=bad"):
            with self.assertRaises(ValueError): m.validated_https(url)

    def test_health_checks_mode_and_version(self):
        r=Mock()
        r.__enter__=Mock(return_value=r)
        r.__exit__=Mock(return_value=False)
        r.geturl.return_value="http://127.0.0.1:8766/health"
        with patch.object(m,"urlopen",return_value=r):
            for mode,version,expected in (("beta","2.4",True),("public","2.4",False),("beta","2.2",False)):
                r.read.return_value=json.dumps({"status":"ok","demo":False,"access_mode":mode,"version":version}).encode()
                self.assertEqual(bool(m.health("http://127.0.0.1:8766")),expected)

    def test_recovery_requires_two_failures_ready_and_cooldown(self):
        with patch.object(m,"windows_state",return_value={"bot":"Running","miniapp":"Ready","tunnel_running":True}), \
             patch.object(m,"health",return_value=None),patch.object(m,"recover_app",return_value=True) as recover:
            m.monitor(self.directory,recover=True)
            recover.assert_not_called()
            m.monitor(self.directory,recover=True)
            recover.assert_called_once()
            m.monitor(self.directory,recover=True)
            recover.assert_called_once()

    def test_no_recovery_when_running_or_occupied(self):
        for state,used in (("Running",False),("Ready",True),("Disabled",False)):
            with patch.object(m,"windows_state",return_value={"miniapp":state}),patch.object(m,"port_in_use",return_value=used),patch.object(m,"ps") as ps:
                self.assertFalse(m.recover_app())
                ps.assert_not_called()

    def test_alert_throttle_and_no_notification_by_default(self):
        tasks={"bot":"Running","miniapp":"Running","tunnel_running":False}
        with patch.object(m,"windows_state",return_value=tasks),patch.object(m,"health",return_value={}),patch.object(m,"send_admin",return_value=True) as send:
            m.monitor(self.directory)
            send.assert_not_called()
            m.monitor(self.directory,notify=True)
            send.assert_called_once()
            m.monitor(self.directory,notify=True)
            send.assert_called_once()
        state=json.loads((self.directory/"monitor-state.json").read_text())
        self.assertTrue(state["alert_open"])

    def test_unknown_task_state_alerts_but_never_recovers(self):
        with patch.object(m,"windows_state",side_effect=RuntimeError),patch.object(m,"health",return_value=None),patch.object(m,"send_admin",return_value=True) as send,patch.object(m,"recover_app") as recover:
            m.monitor(self.directory,notify=True,recover=True)
            m.monitor(self.directory,notify=True,recover=True)
            send.assert_called_once()
            recover.assert_not_called()

    def test_sqlite_online_copy(self):
        source=self.directory/"a.sqlite"
        with closing(sqlite3.connect(source)) as conn:
            with conn:
                conn.execute("create table a (n integer)")
                conn.execute("insert into a values (5)")
        dest=self.directory/"b.sqlite"
        m.copy_sqlite(source,dest)
        with closing(sqlite3.connect(dest)) as conn:
            self.assertEqual(conn.execute("select n from a").fetchone(),(5,))
        # Windows cannot unlink an SQLite file while a connection is open.
        source.unlink()
        dest.unlink()

    def test_rotation_only_own_completed_folders(self):
        for i in range(16):
            p=self.directory/("daily_20261224T000000%06dZ"%i)
            p.mkdir()
            (p/"program").mkdir()
            for n in ("production.dump","trends.sqlite3","program/bot.py"): (p/n).write_text("test")
            (p/"manifest.json").write_text(json.dumps({"complete":True,"files":{"production.dump":{},"trends.sqlite3":{},"program/bot.py":{}}}))
        manual=self.directory/"before_public_20261223"
        manual.mkdir()
        partial=self.directory/".partial_incomplete"
        partial.mkdir()
        self.assertEqual(m.rotate(self.directory),14)
        self.assertTrue(manual.is_dir() and partial.is_dir())
        self.assertFalse((self.directory/"daily_20261224T000000000000Z").exists())

    def test_failed_backup_does_not_rotate_or_publish(self):
        d=self.directory/"backup"
        with patch.object(m,"pg_environment",return_value={}),patch.object(m,"run_pg",side_effect=RuntimeError),patch.object(m,"rotate") as rotate:
            with self.assertRaises(RuntimeError): m.backup(d,self.directory,self.directory/"source")
            self.assertEqual(list(d.iterdir()),[])
            rotate.assert_not_called()

    def test_program_copy_excludes_secrets(self):
        root=self.directory/"root"
        root.mkdir()
        (root/"miniapp").mkdir()
        for name in ("bot.py","data.json","start_bot.ps1","start_miniapp.ps1","miniapp/server.py",".env","search_key.txt","miniapp/private.sqlite"):
            (root/name).write_text("example")
        dest=self.directory/"program"
        m.safe_copy_program(root,dest)
        self.assertTrue((dest/"bot.py").exists())
        self.assertFalse((dest/".env").exists())
        self.assertFalse((dest/"search_key.txt").exists())
        self.assertFalse((dest/"miniapp/private.sqlite").exists())
