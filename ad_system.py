"""广告投放模块（独立模块，默认不自动发送）。

安全原则：
- 目标必须显式标记 authorized=True 才允许投放。
- 新建广告默认为 paused。
- 仅允许管理员管理广告数据。
- 每个广告按目标、日期、时间槽记录发送结果，避免重复发送。
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application

logger = logging.getLogger(__name__)
ADS_FILE = Path(__file__).resolve().parent / "ads.json"
TIMEZONE_NAME = os.getenv("AD_TIMEZONE", "Asia/Manila")
CHECK_INTERVAL_SECONDS = max(20, int(os.getenv("AD_CHECK_INTERVAL_SECONDS", "30")))
URL_RE = re.compile(r"^https://\\S+$", re.IGNORECASE)


def admin_ids() -> set[int]:
    """读取允许管理广告的 Telegram 用户 ID，格式：123,456。"""
    values = os.getenv("ADMIN_IDS", "")
    result: set[int] = set()
    for value in values.split(","):
        value = value.strip()
        if value.isdigit():
            result.add(int(value))
    return result


def is_admin(user_id: int | None) -> bool:
    return user_id is not None and user_id in admin_ids()


def load_ads_store() -> dict[str, Any]:
    if not ADS_FILE.exists():
        return {"targets": [], "ads": [], "delivery_log": []}
    with ADS_FILE.open("r", encoding="utf-8") as file:
        data = json.load(file)
    if not isinstance(data, dict):
        raise ValueError("ads.json 最外层必须是对象")
    data.setdefault("targets", [])
    data.setdefault("ads", [])
    data.setdefault("delivery_log", [])
    return data


def save_ads_store(data: dict[str, Any]) -> None:
    """原子替换文件，避免进程中断时写出半截 JSON。"""
    ADS_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix="ads-", suffix=".tmp", dir=str(ADS_FILE.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_name, ADS_FILE)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def validate_ad(ad: dict[str, Any]) -> None:
    required = ("id", "title", "photo", "text", "link", "target_ids", "times")
    missing = [key for key in required if not ad.get(key)]
    if missing:
        raise ValueError("广告缺少字段：" + ", ".join(missing))
    if not URL_RE.match(str(ad["link"])):
        raise ValueError("广告跳转链接必须是 https:// 开头的链接")
    if not isinstance(ad["target_ids"], list) or not isinstance(ad["times"], list):
        raise ValueError("target_ids 和 times 必须是数组")
    for time_value in ad["times"]:
        if not re.fullmatch(r"(?:[01]\\d|2[0-3]):[0-5]\\d", str(time_value)):
            raise ValueError(f"无效时间：{time_value}，请使用 HH:MM")


def add_target(
    chat_id: int,
    title: str,
    target_type: str,
    consent_confirmed: bool = False,
) -> dict[str, Any]:
    """登记投放目标。未明确授权时始终保持未授权状态。"""
    if target_type not in {"channel", "group"}:
        raise ValueError("target_type 只能是 channel 或 group")
    store = load_ads_store()
    existing = next((x for x in store["targets"] if x.get("chat_id") == chat_id), None)
    target = {
        "chat_id": chat_id,
        "title": title.strip(),
        "type": target_type,
        "authorized": bool(consent_confirmed),
        "consent_confirmed_at": (
            datetime.now(ZoneInfo(TIMEZONE_NAME)).isoformat()
            if consent_confirmed else None
        ),
        "enabled": True,
    }
    if existing:
        existing.update(target)
        target = existing
    else:
        store["targets"].append(target)
    save_ads_store(store)
    return target


def set_target_authorization(chat_id: int, authorized: bool) -> bool:
    store = load_ads_store()
    for target in store["targets"]:
        if target.get("chat_id") == chat_id:
            target["authorized"] = bool(authorized)
            target["consent_confirmed_at"] = (
                datetime.now(ZoneInfo(TIMEZONE_NAME)).isoformat()
                if authorized else None
            )
            save_ads_store(store)
            return True
    return False


def add_ad(ad: dict[str, Any]) -> dict[str, Any]:
    """新广告一律先暂停，须由管理员完成预览和确认后再启用。"""
    validate_ad(ad)
    store = load_ads_store()
    if any(x.get("id") == ad["id"] for x in store["ads"]):
        raise ValueError("广告 ID 已存在")
    saved = dict(ad)
    saved["status"] = "paused"
    saved["last_sent"] = {}
    saved["created_at"] = datetime.now(ZoneInfo(TIMEZONE_NAME)).isoformat()
    store["ads"].append(saved)
    save_ads_store(store)
    return saved


def set_ad_status(ad_id: str, status: str) -> bool:
    if status not in {"active", "paused"}:
        raise ValueError("广告状态只能是 active 或 paused")
    store = load_ads_store()
    ad = next((x for x in store["ads"] if x.get("id") == ad_id), None)
    if not ad:
        return False
    if status == "active":
        validate_ad(ad)
        authorized_ids = {
            x["chat_id"] for x in store["targets"]
            if x.get("authorized") is True and x.get("enabled") is True
        }
        if not any(target_id in authorized_ids for target_id in ad["target_ids"]):
            raise ValueError("没有可投放的已授权目标；请先取得授权")
    ad["status"] = status
    save_ads_store(store)
    return True


def _due_slot(now: datetime, times: list[str]) -> str | None:
    slot = now.strftime("%H:%M")
    return slot if slot in times else None


async def publish_due_ads(application: Application) -> None:
    """检查当前分钟的投放任务；未授权目标永远跳过。"""
    now = datetime.now(ZoneInfo(TIMEZONE_NAME)).replace(second=0, microsecond=0)
    store = load_ads_store()
    targets = {
        item["chat_id"]: item for item in store["targets"]
        if item.get("authorized") is True and item.get("enabled") is True
    }
    changed = False

    for ad in store["ads"]:
        if ad.get("status") != "active":
            continue
        slot = _due_slot(now, ad.get("times", []))
        if not slot:
            continue

        for target_id in ad.get("target_ids", []):
            target = targets.get(target_id)
            if not target:
                continue
            sent_key = f"{target_id}:{now.date().isoformat()}:{slot}"
            if ad.setdefault("last_sent", {}).get(sent_key):
                continue

            caption = f"<b>{html.escape(str(ad.get('title', '')))}</b>\\n\\n"
            caption += html.escape(str(ad.get("text", "")))
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("查看详情", url=ad["link"])
            ]])
            try:
                await application.bot.send_photo(
                    chat_id=target_id,
                    photo=ad["photo"],
                    caption=caption[:1024],
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
                result = "sent"
                message = "ok"
            except Exception as exc:  # 记录错误，避免单个目标阻塞其他目标
                result = "failed"
                message = str(exc)[:500]
                logger.warning("广告 %s 投放到 %s 失败：%s", ad.get("id"), target_id, exc)

            ad["last_sent"][sent_key] = result
            store["delivery_log"].append({
                "ad_id": ad.get("id"),
                "target_id": target_id,
                "scheduled_at": now.isoformat(),
                "status": result,
                "detail": message,
            })
            changed = True

    if changed:
        # 只保留最近 1000 条记录，避免日志无限增长
        store["delivery_log"] = store["delivery_log"][-1000:]
        save_ads_store(store)


async def scheduler_loop(application: Application) -> None:
    """由 bot.py 在启动后创建一个后台任务；不会调用 getUpdates。"""
    while True:
        try:
            await publish_due_ads(application)
        except Exception:
            logger.exception("广告定时任务执行异常")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)
