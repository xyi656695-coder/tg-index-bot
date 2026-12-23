"""V1.9 aggregate operator dashboard: PostgreSQL reads, local privacy-limited counters."""
from __future__ import annotations

import hashlib
import hmac
import logging
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

if __package__:
    from .commerce import connection, ORDER_STATUSES
else:
    from commerce import connection, ORDER_STATUSES

log = logging.getLogger("sousou-miniapp")
METRICS = ("catalog_loads", "search_requests", "zero_results",
           "provider_requests", "provider_errors", "cache_hits")
RESOURCE_STATES = ("pending", "approved", "rejected", "disabled")
REPORT_STATES = ("pending", "in_review", "resolved", "dismissed")
AD_STATES = ("scheduled", "published", "expired", "removed", "failed")

ACCOUNT_SQL = """SELECT COUNT(*) AS total,
    COUNT(*) FILTER (WHERE last_seen_at >= NOW() - INTERVAL '7 days') AS recent
    FROM app_users"""
RESOURCE_SQL = "SELECT status, COUNT(*) AS count FROM resources GROUP BY status"
REPORT_SQL = "SELECT status, COUNT(*) AS count FROM resource_reports GROUP BY status"
ORDER_SQL = "SELECT status, COUNT(*) AS count FROM orders WHERE is_test_order IS FALSE GROUP BY status"
AD_SQL = """SELECT a.status, COUNT(*) AS count FROM advertisements a
    JOIN orders o ON o.id=a.order_id WHERE o.is_test_order IS FALSE GROUP BY a.status"""
PLAN_SQL = "SELECT COUNT(*) AS count FROM plans WHERE is_active IS TRUE"
CATEGORY_SQL = "SELECT COUNT(*) AS count FROM categories WHERE is_active IS TRUE"
BOT_DAY_SQL = "SELECT CURRENT_DATE AS day"
BOT_CLICK_SQL = """SELECT click_date AS day, SUM(clicks)::bigint AS count
    FROM resource_click_daily
    WHERE click_date BETWEEN CURRENT_DATE - %s AND CURRENT_DATE
    GROUP BY click_date ORDER BY click_date"""


def validate_days(days: int):
    if type(days) is not int or days not in (7, 30):
        raise ValueError("invalid operations window")


def utc_day() -> date:
    return datetime.now(timezone.utc).date()


def day_range(end: date, days: int):
    return [(end - timedelta(days=offset)).isoformat() for offset in reversed(range(days))]


def grouped(rows, states):
    counts = {status: 0 for status in states}
    counts["other"] = 0
    for row in rows:
        status = row["status"] if row["status"] in states else "other"
        counts[status] += int(row["count"])
    return {"counts": counts, "total": sum(counts.values())}


def read_database_overview(conn, days: int) -> dict:
    validate_days(days)
    account = conn.execute(ACCOUNT_SQL).fetchone()
    resources = grouped(conn.execute(RESOURCE_SQL).fetchall(), RESOURCE_STATES)
    reports = grouped(conn.execute(REPORT_SQL).fetchall(), REPORT_STATES)
    orders = grouped(conn.execute(ORDER_SQL).fetchall(), ORDER_STATUSES)
    ads = grouped(conn.execute(AD_SQL).fetchall(), AD_STATES)
    active_plans = int(conn.execute(PLAN_SQL).fetchone()["count"])
    active_categories = int(conn.execute(CATEGORY_SQL).fetchone()["count"])
    db_day = conn.execute(BOT_DAY_SQL).fetchone()["day"]
    rows = conn.execute(BOT_CLICK_SQL, (days - 1,)).fetchall()
    click_map = {r["day"].isoformat(): int(r["count"]) for r in rows}
    clicks = [{"day": day, "count": click_map.get(day, 0)} for day in day_range(db_day, days)]
    return {
        "bot_accounts": {"total": int(account["total"]), "seen_7d": int(account["recent"])},
        "resources": resources, "reports": reports, "orders": orders, "ads": ads,
        "active_plans": active_plans, "active_categories": active_categories,
        "bot_clicks": {"total": sum(r["count"] for r in clicks), "days": clicks},
        "database_day": db_day.isoformat(),
    }


def database_overview(days: int = 7) -> dict:
    validate_days(days)
    with connection() as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'")
        return read_database_overview(conn, days)


def readonly_sqlite(path: Path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)


def table_exists(conn, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def empty_snapshot(enabled: bool, state: str) -> dict:
    return {"enabled": enabled, "state": state, "started_on": None, "days": [], "totals": None}


class OperationsMetrics:
    """No raw IDs or queries on disk. Daily keyed pseudonyms allow UTC daily dedupe."""
    def __init__(self, path: Path, enabled: bool):
        self.path = Path(path)
        self.enabled = enabled

    def record_open(self, user_id: int, secret: str):
        if not self.enabled or type(user_id) is not int or user_id <= 0 or not secret:
            return
        self._write({"catalog_loads": 1}, user_id, secret)

    def record(self, **counters):
        if not self.enabled:
            return
        if not counters or any(k not in METRICS or k == "catalog_loads" or type(v) is not int or v < 0 or v > 1 for k, v in counters.items()):
            raise ValueError("invalid aggregate counter")
        self._write({k: v for k, v in counters.items() if v}, None, "")

    def _write(self, counters, user_id, secret):
        if not counters:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            today = utc_day()
            day = today.isoformat()
            cutoff = (today - timedelta(days=30)).isoformat()
            conn = sqlite3.connect(self.path, timeout=1)
            try:
                with conn:
                    conn.execute("""CREATE TABLE IF NOT EXISTS ops_daily (
                        day TEXT NOT NULL, metric TEXT NOT NULL, count INTEGER NOT NULL,
                        PRIMARY KEY(day,metric))""")
                    conn.execute("""CREATE TABLE IF NOT EXISTS ops_daily_accounts (
                        day TEXT NOT NULL, fingerprint TEXT NOT NULL,
                        PRIMARY KEY(day,fingerprint))""")
                    conn.execute("""CREATE TABLE IF NOT EXISTS ops_meta (
                        key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
                    conn.execute("INSERT OR IGNORE INTO ops_meta VALUES('started_on',?)", (day,))
                    for metric, value in counters.items():
                        conn.execute("""INSERT INTO ops_daily VALUES(?,?,?)
                            ON CONFLICT(day,metric) DO UPDATE SET count=count+excluded.count""",
                            (day, metric, value))
                    if user_id is not None:
                        digest = hmac.new(secret.encode("utf-8"),
                                          f"sousou-ops-v1:{day}:{user_id}".encode("utf-8"),
                                          hashlib.sha256).hexdigest()
                        conn.execute("INSERT OR IGNORE INTO ops_daily_accounts VALUES(?,?)", (day, digest))
                    conn.execute("DELETE FROM ops_daily WHERE day < ?", (cutoff,))
                    conn.execute("DELETE FROM ops_daily_accounts WHERE day < ?", (cutoff,))
            finally:
                conn.close()
        except Exception as exc:
            # Telemetry is best effort; resource/search functionality must not fail.
            log.warning("Operations metrics unavailable (%s)", type(exc).__name__)

    def beta_activity(self, user_ids: frozenset[int], secret: str) -> dict:
        """Count configured testers with recorded opens. No ID or digest leaves the server."""
        if not user_ids:
            return {"state":"not_configured","opened_7d":None}
        if not self.enabled:
            return {"state":"disabled","opened_7d":None}
        if not self.path.is_file():
            return {"state":"not_started","opened_7d":None}
        try:
            dates=day_range(utc_day(),7)
            fingerprints={hmac.new(secret.encode("utf-8"),f"sousou-ops-v1:{day}:{uid}".encode("utf-8"),
                         hashlib.sha256).hexdigest():uid for day in dates for uid in user_ids}
            conn=readonly_sqlite(self.path)
            try:
                if not table_exists(conn,"ops_daily_accounts"):
                    return {"state":"not_started","opened_7d":None}
                placeholders=",".join("?" for _ in fingerprints)
                rows=conn.execute("SELECT fingerprint FROM ops_daily_accounts WHERE day BETWEEN ? AND ? AND fingerprint IN ("+placeholders+")",
                                  (dates[0],dates[-1],*fingerprints)).fetchall()
                return {"state":"ok","opened_7d":len({fingerprints[row[0]] for row in rows})}
            finally:
                conn.close()
        except Exception as exc:
            log.warning("Beta activity unavailable (%s)",type(exc).__name__)
            return {"state":"unavailable","opened_7d":None}


    def snapshot(self, days: int):
        validate_days(days)
        if not self.enabled:
            return empty_snapshot(False, "disabled")
        if not self.path.is_file():
            return empty_snapshot(True, "not_started")
        try:
            conn = readonly_sqlite(self.path)
            try:
                if not all(table_exists(conn, table) for table in ("ops_daily", "ops_daily_accounts", "ops_meta")):
                    return empty_snapshot(True, "not_started")
                # Consistent view while other requests write counters.
                conn.execute("BEGIN")
                start = conn.execute("SELECT value FROM ops_meta WHERE key='started_on'").fetchone()
                if not start:
                    return empty_snapshot(True, "not_started")
                started = date.fromisoformat(start[0])
                today = utc_day()
                dates = [d for d in day_range(today, days) if d >= started.isoformat()]
                if not dates:
                    return empty_snapshot(True, "not_started")
                metrics = {(d, m): int(n) for d, m, n in conn.execute(
                    "SELECT day,metric,count FROM ops_daily WHERE day BETWEEN ? AND ?",
                    (dates[0], dates[-1])) if m in METRICS}
                accounts = dict(conn.execute(
                    "SELECT day,COUNT(*) FROM ops_daily_accounts WHERE day BETWEEN ? AND ? GROUP BY day",
                    (dates[0], dates[-1])))
                series = [{"day": d, "accounts": int(accounts.get(d, 0)),
                           **{m: metrics.get((d, m), 0) for m in METRICS}} for d in dates]
                totals = {m: sum(row[m] for row in series) for m in METRICS}
                # Same account on separate dates is not a unique period visitor.
                totals["account_days"] = sum(row["accounts"] for row in series)
                return {"enabled": True, "state": "ok", "started_on": started.isoformat(),
                        "days": series, "totals": totals}
            finally:
                conn.close()
        except Exception as exc:
            log.warning("Operations metrics read unavailable (%s)", type(exc).__name__)
            return empty_snapshot(True, "unavailable")


def mini_click_snapshot(path: Path, enabled: bool, days: int) -> dict:
    validate_days(days)
    if not enabled:
        return {"enabled": False, "state": "disabled", "total": None, "days": []}
    if not path.is_file():
        return {"enabled": True, "state": "not_started", "total": None, "days": []}
    try:
        conn = readonly_sqlite(path)
        try:
            if not table_exists(conn, "mini_click_daily"):
                return {"enabled": True, "state": "not_started", "total": None, "days": []}
            dates = day_range(utc_day(), days)
            counts = dict(conn.execute("""SELECT day,SUM(count) FROM mini_click_daily
                WHERE day BETWEEN ? AND ? GROUP BY day""", (dates[0], dates[-1])))
            return {"enabled": True, "state": "ok", "total": sum(int(n) for n in counts.values()),
                    "days": [{"day": d, "count": int(counts.get(d, 0))} for d in dates]}
        finally:
            conn.close()
    except Exception as exc:
        log.warning("Click aggregate unavailable (%s)", type(exc).__name__)
        return {"enabled": True, "state": "unavailable", "total": None, "days": []}
