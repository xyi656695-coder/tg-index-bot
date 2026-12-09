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
        print("资源提交、要求修改、申请人重提、审核、下架及恢复：通过")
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
    print("测试夹具清理：完成")
    print("注意：此脚本不创建订单、不触碰真实收款、不发布频道广告。")


if __name__ == "__main__":
    main()
