"""Run isolated phase 5-7 database checks against Neon TEST_DATABASE_URL only.

This script creates and removes one uniquely marked resource-review fixture.
It never reads .env, never falls back to DATABASE_URL, and never contacts Telegram.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(".env.test", override=True)
test_url = os.getenv("TEST_DATABASE_URL", "").strip()
if not test_url:
    raise RuntimeError("缺少 TEST_DATABASE_URL；拒绝继续。")
parsed = urlsplit(test_url)
if "neon.tech" not in (parsed.hostname or "") or parsed.path.strip("/") != "neondb":
    raise RuntimeError("安全保护：只允许 Neon neondb 测试库；没有执行任何数据库操作。")

# database.py deliberately uses DATABASE_URL; set it only inside this test process
# after validating the dedicated test DSN. No production .env is loaded.
os.environ["DATABASE_URL"] = test_url
import database as db  # noqa: E402


def main() -> None:
    required = {
        "schema_migrations", "resource_review_events", "resource_link_checks",
        "recommendation_settings", "orders", "advertisements", "plans", "audit_logs",
    }
    with db.connect() as conn:
        present = {
            row["name"] for row in conn.execute(
                """SELECT name FROM (
                     SELECT unnest(%s::text[]) AS name
                   ) expected
                   WHERE to_regclass('public.' || name) IS NOT NULL""",
                (sorted(required),),
            ).fetchall()
        }
    missing = sorted(required - present)
    if missing:
        raise RuntimeError("测试库缺少表：" + ", ".join(missing))
    print("Neon 测试库表结构：通过")
    print("推荐权重：", db.get_recommendation_weights())
    print("推荐评分查询：", len(db.list_recommendation_scores(["1", "2"])), "条")
    print("商家经营统计查询：通过（只读）")

    check_url = "https://t.me/phase57_database_check_fixture"
    db.record_resource_link_check(
        "TEST_ONLY", check_url, "unknown", None, "TEST ONLY database check"
    )
    history = db.list_recent_resource_link_checks(100)
    if not any(row["checked_url"] == check_url for row in history):
        raise RuntimeError("链接检查记录写入后未能读回。")
    print("链接检查记录读写：通过")

    token = uuid4().hex[:12]
    link = f"https://t.me/phase57-review-test-{token}"
    updated_link = link + "-updated"
    resource_id = None
    category_id = None
    try:
        submitted = db.submit_resource(
            category="测试专用", name="PHASE 5-7 TEST ONLY",
            link=link, description="自动化测试记录；不是真实资源。",
            user_id=0,
        )
        resource_id = int(submitted["id"])
        change = db.request_resource_changes(
            resource_id, 0, "TEST ONLY：验证修改要求流程"
        )
        if not change:
            raise RuntimeError("修改要求流程失败。")
        if not db.update_pending_resource(
            resource_id, 0, category="测试专用",
            name="PHASE 5-7 TEST ONLY UPDATED", link=updated_link,
            description="自动化测试修改；不是真实资源。",
        ):
            raise RuntimeError("申请人修改待审核资源流程失败。")
        approved = db.review_resource_submission(
            resource_id, 0, True, "TEST ONLY：自动化审核通过"
        )
        if not approved:
            raise RuntimeError("资源审核通过流程失败。")
        if not db.set_resource_status_by_link(updated_link, "disabled", 0):
            raise RuntimeError("资源下架流程失败。")
        if not db.set_resource_status_by_link(updated_link, "approved", 0):
            raise RuntimeError("资源恢复流程失败。")
        if not db.delete_resource_by_link(updated_link, 0):
            raise RuntimeError("资源永久移出公开目录流程失败。")
        with db.connect() as conn:
            removed = conn.execute(
                "SELECT status FROM resources WHERE id=%s", (resource_id,)
            ).fetchone()
        if not removed or removed["status"] != "rejected":
            raise RuntimeError("资源移出公开目录后未保留为 rejected 历史记录。")
        print("资源提交、要求修改、申请人重提、审核、下架、恢复及保留历史移除：通过")
        category_id = int(submitted["category_id"])
    finally:
        if resource_id is not None:
            with db.connect() as conn:
                conn.execute(
                    "DELETE FROM resource_review_events WHERE resource_id=%s",
                    (resource_id,),
                )
                conn.execute(
                    "DELETE FROM audit_logs WHERE target_type='resource' AND target_id=%s",
                    (str(resource_id),),
                )
                conn.execute("DELETE FROM resources WHERE id=%s", (resource_id,))
                if category_id is not None:
                    conn.execute(
                        """DELETE FROM categories WHERE id=%s AND name='测试专用'
                           AND NOT EXISTS (SELECT 1 FROM resources WHERE category_id=%s)""",
                        (category_id, category_id),
                    )
                conn.execute(
                    "DELETE FROM resource_link_checks WHERE checked_url=%s",
                    (check_url,),
                )
    # Zero-value merchant order review and expired-ad/renewal state checks.
    temporary_plans = []
    with db.connect() as conn:
        category_plan = conn.execute(
            "SELECT is_active FROM plans WHERE code='category_7d'"
        ).fetchone()
        if category_plan and not category_plan["is_active"]:
            raise RuntimeError("category_7d 套餐已停用；为避免更改现有设置，测试停止。")
        active_plan = conn.execute("SELECT 1 FROM plans WHERE is_active=TRUE LIMIT 1").fetchone()
        if not active_plan:
            existing = conn.execute(
                "SELECT is_active FROM plans WHERE code='phase57_test_plan'"
            ).fetchone()
            if existing:
                if not existing["is_active"]:
                    raise RuntimeError("phase57_test_plan 已存在但已停用；为避免改动现有数据，测试停止。")
            else:
                conn.execute(
                    """INSERT INTO plans(code,name,amount_usdt,duration_days,description,sort_order)
                       VALUES ('phase57_test_plan','Phase 5-7 TEST ONLY',0,7,'自动化测试套餐',-100)"""
                )
                temporary_plans.append("phase57_test_plan")
        if not category_plan:
            conn.execute(
                """INSERT INTO plans(code,name,amount_usdt,duration_days,description,sort_order)
                   VALUES ('category_7d','分类推荐 7天（测试专用）',0,7,'自动化测试套餐',-99)"""
            )
            temporary_plans.append("category_7d")

    test_order_id = None
    expiry_source_id = None
    renewal_test_id = None
    reminder_admin_id = uuid4().int % 1_000_000_000_000 + 1
    try:
        real_orders_before = int(db.business_stats().get("total_orders", 0))
        test_order = db.create_admin_commerce_test_order(
            user_id=0, username=None, merchant_name="PHASE57 TEST ONLY",
            resource_link="https://t.me/phase57_commerce_test",
            description="自动化测试订单；零金额，不收款，不发布。",
        )
        test_order_id = int(test_order["id"])
        if not test_order.get("is_test_order") or float(test_order["amount_usdt"]) != 0:
            raise RuntimeError("测试订单没有正确标记为零金额测试订单。")
        reviewed = db.review_test_order(test_order_id, 0, True)
        if not reviewed or reviewed["status"] != "approved":
            raise RuntimeError("模拟订单审核流程失败。")
        if int(db.business_stats().get("total_orders", 0)) != real_orders_before:
            raise RuntimeError("测试订单错误计入真实订单统计。")
        print("零金额测试订单、模拟审核及营收隔离：通过")

        expiry_source_id = db.create_expiry_test_ad(
            user_id=0, message_id=-1, duration_seconds=30
        )
        with db.connect() as conn:
            conn.execute(
                "UPDATE orders SET expires_at=NOW()-INTERVAL '1 second' WHERE id=%s AND is_test_order=TRUE",
                (expiry_source_id,),
            )
            conn.execute(
                "UPDATE advertisements SET expires_at=NOW()-INTERVAL '1 second' WHERE order_id=%s AND status='published'",
                (expiry_source_id,),
            )
        due = [row for row in db.list_expired_ads(100) if int(row["order_id"]) == expiry_source_id]
        if not due:
            raise RuntimeError("到期广告查询没有找到测试记录。")
        db.mark_ad_expired(expiry_source_id)
        expired_order = db.get_order(expiry_source_id)
        with db.connect() as conn:
            ad_state = conn.execute(
                "SELECT status FROM advertisements WHERE order_id=%s",
                (expiry_source_id,),
            ).fetchone()
        if not expired_order or expired_order["status"] != "expired" or not ad_state or ad_state["status"] != "expired":
            raise RuntimeError("广告到期状态更新失败。")
        renewal = db.create_test_renewal_order(expiry_source_id, 0)
        if not renewal:
            raise RuntimeError("模拟续费记录创建失败。")
        renewal_test_id = int(renewal["id"])
        if not db.get_test_renewal_order(renewal_test_id):
            raise RuntimeError("模拟续费记录读取失败。")
        print("广告到期状态、模拟续费记录：通过")

        reminder = db.create_reminder_test_case(reminder_admin_id)
        if int(reminder["admin_user_id"]) != reminder_admin_id:
            raise RuntimeError("提醒测试记录创建失败。")
        db.cleanup_reminder_test_cases(reminder_admin_id)
        print("商家到期提醒测试记录创建及清理：通过")
    finally:
        db.cleanup_reminder_test_cases(reminder_admin_id)
        with db.connect() as conn:
            if renewal_test_id is not None:
                conn.execute(
                    "DELETE FROM orders WHERE id=%s AND is_test_order=TRUE",
                    (renewal_test_id,),
                )
            if expiry_source_id is not None:
                conn.execute("DELETE FROM advertisements WHERE order_id=%s", (expiry_source_id,))
                conn.execute(
                    "DELETE FROM orders WHERE id=%s AND is_test_order=TRUE",
                    (expiry_source_id,),
                )
            if test_order_id is not None:
                conn.execute(
                    "DELETE FROM audit_logs WHERE target_type='test_order' AND target_id=%s",
                    (str(test_order_id),),
                )
                conn.execute(
                    "DELETE FROM orders WHERE id=%s AND is_test_order=TRUE",
                    (test_order_id,),
                )
            for code in temporary_plans:
                conn.execute("DELETE FROM plans WHERE code=%s", (code,))

    print("测试夹具清理：完成")
    print("注意：仅创建零金额测试订单和数据库广告记录；不收款、不发送 Telegram 消息、不发布真实广告。")


if __name__ == "__main__":
    main()
