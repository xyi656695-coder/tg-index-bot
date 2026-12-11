"""Opt-in, conservative anti-spam moderation for Telegram groups.

Normal resource links are preserved. Only repeated-message and short-window
message-burst patterns are classified; history resets when the process restarts.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import deque
from typing import Any

import database as db
from telegram import ChatPermissions

URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
SPACE_RE = re.compile(r"\s+")
logger = logging.getLogger(__name__)


def normalize_message(text: str) -> str:
    return SPACE_RE.sub(" ", (text or "").strip()).casefold()


def classify_spam(text: str, recent: list[tuple[float, str]], now: float,
                  threshold: int = 4, window_seconds: int = 30) -> str | None:
    """Return a conservative reason code, or None for ordinary conversation."""
    normalized = normalize_message(text)
    if not normalized:
        return None
    recent_window = [
        (stamp, body) for stamp, body in recent
        if 0 <= now - stamp <= window_seconds
    ]
    identical = sum(1 for _, body in recent_window if body == normalized)
    if identical >= max(2, threshold - 1):
        return "repeated_message"
    if len(recent_window) >= threshold + 2:
        return "message_burst"
    return None


def _settings(context: Any, chat_id: int) -> dict[str, Any] | None:
    """Return cached settings or load the persisted policy; None means DB unavailable."""
    all_settings = context.application.bot_data.setdefault("antispam_settings", {})
    if chat_id in all_settings:
        return all_settings[chat_id]
    try:
        settings = db.get_group_antispam_settings(chat_id)
    except Exception:
        logger.exception("读取群组防刷屏配置失败：chat_id=%s", chat_id)
        return None
    all_settings[chat_id] = settings
    return settings


async def antispam_command(update: Any, context: Any) -> None:
    """Configure opt-in anti-spam. Only ADMIN_USER_ID may change settings."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在交流群内使用 /antispam。")
        return
    configured_group_id = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured_group_id:
        try:
            if chat.id != int(configured_group_id):
                await message.reply_text("⛔ 防刷屏设置仅允许在指定的官方交流群中修改。")
                return
        except ValueError:
            await message.reply_text("❌ INDEX_GROUP_ID 配置无效，请检查 Render 环境变量。")
            return
    try:
        admin_id = int(os.getenv("ADMIN_USER_ID", "").strip())
    except ValueError:
        admin_id = None
    if not user or admin_id is None or user.id != admin_id:
        await message.reply_text("⛔ 此设置仅限平台超级管理员使用。")
        return

    settings = _settings(context, chat.id)
    if settings is None:
        await message.reply_text("❌ 无法读取防刷屏设置，系统已保持关闭，请检查 PostgreSQL。")
        return
    args = list(getattr(context, "args", []) or [])
    if not args or args[0].lower() == "status":
        await message.reply_text(
            "🛡️ 群组防刷屏设置\n"
            f"状态：{'开启' if settings['enabled'] else '关闭'}\n"
            f"检测阈值：{settings['threshold']}\n"
            "命令：/antispam on｜off｜status\n"
            "调整阈值：/antispam threshold 3（范围 3–10）"
        )
        return
    action = args[0].lower()
    if action in ("on", "off") and len(args) == 1:
        updated = {**settings, "enabled": action == "on"}
        try:
            settings = db.set_group_antispam_settings(chat.id, user.id, updated)
        except Exception:
            logger.exception("保存群组防刷屏设置失败：chat_id=%s", chat.id)
            await message.reply_text("❌ 保存失败，防刷屏设置未更改。")
            return
        context.application.bot_data.setdefault("antispam_settings", {})[chat.id] = settings
        await message.reply_text(
            "✅ 防刷屏已开启，设置已保存。系统只会处理重复消息和短时间内大量刷屏；正常频道、群组及资源链接不会仅因数量较多而被删除。"
            if settings["enabled"] else "已关闭自动防刷屏，设置已保存，不影响现有群组管理功能。"
        )
        return
    if action == "threshold" and len(args) == 2:
        try:
            threshold = int(args[1])
        except ValueError:
            threshold = 0
        if not 3 <= threshold <= 10:
            await message.reply_text("阈值必须是 3 至 10 之间的整数。")
            return
        updated = {**settings, "threshold": threshold}
        try:
            settings = db.set_group_antispam_settings(chat.id, user.id, updated)
        except Exception:
            logger.exception("保存防刷屏阈值失败：chat_id=%s", chat.id)
            await message.reply_text("❌ 保存失败，防刷屏阈值未更改。")
            return
        context.application.bot_data.setdefault("antispam_settings", {})[chat.id] = settings
        await message.reply_text(f"✅ 防刷屏阈值已调整为 {threshold}，设置已保存。")
        return
    await message.reply_text("用法：/antispam on｜off｜status 或 /antispam threshold 3")


async def moderate_group_message(update: Any, context: Any) -> bool:
    """Delete high-confidence spam and report whether the message was handled."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or not user or chat.type not in ("group", "supergroup"):
        return False
    if user.is_bot:
        return False
    # Activity collection is independent from the anti-spam toggle.
    try:
        db.record_group_message_activity(
            chat_id=chat.id,
            member_user_id=user.id,
            username=getattr(user, "username", None),
            first_name=getattr(user, "first_name", None),
        )
    except Exception:
        logger.exception(
            "记录群活跃数据失败：chat_id=%s user_id=%s", chat.id, user.id
        )
    settings = _settings(context, chat.id)
    if settings is None or not settings.get("enabled", False):
        return False
    # Fail closed: if admin status cannot be checked, do not delete.
    try:
        member = await chat.get_member(user.id)
        if member.status in ("administrator", "creator"):
            return False
    except Exception:
        return False
    try:
        superadmin = int(os.getenv("ADMIN_USER_ID", "").strip())
    except ValueError:
        superadmin = None
    if user.id == superadmin:
        return False

    body = (message.text or message.caption or "").strip()
    if not body:
        return False
    history_by_user = context.chat_data.setdefault("antispam_history", {})
    history = history_by_user.setdefault(user.id, deque(maxlen=20))
    now = time.monotonic()
    reason = classify_spam(
        body, list(history), now, threshold=int(settings.get("threshold", 4))
    )
    history.append((now, normalize_message(body)))
    if not reason:
        return False
    try:
        await message.delete()
        logger.info(
            "群组自动防护已删除消息：chat_id=%s user_id=%s reason=%s",
            chat.id, user.id, reason,
        )
        # Persist a warning so repeated violations can follow the group's
        # existing warning policy. Ordinary resource links are never a reason.
        try:
            bot_id = int(context.bot.id)
            warning = db.record_group_warning(
                chat_id=chat.id,
                member_user_id=user.id,
                actor_user_id=bot_id,
                reason=f"自动防护：{reason}",
            )
            warning_count = int(warning.get("warning_count", 0))
            warning_settings = db.get_group_warning_settings(chat.id)
            threshold = int(warning_settings.get("warning_threshold", 3))
            await message.reply_text(
                f"⚠️ {user.full_name}，检测到重复刷屏或短时大量发送消息，"
                f"已删除该消息并记录第 {warning_count} 次警告。"
            )
            if (
                warning_count >= threshold
                and warning_settings.get("auto_mute", False)
            ):
                minutes = int(warning_settings.get("mute_minutes", 10))
                await context.bot.restrict_chat_member(
                    chat_id=chat.id,
                    user_id=user.id,
                    permissions=ChatPermissions(can_send_messages=False),
                    until_date=int(time.time()) + minutes * 60,
                )
                db.record_group_moderation_action(
                    chat_id=chat.id,
                    actor_user_id=bot_id,
                    action="mute",
                    target_user_id=user.id,
                    details={
                        "minutes": minutes,
                        "reason": "达到自动防刷屏警告阈值",
                        "automatic": True,
                        "warning_count": warning_count,
                    },
                )
                await context.bot.send_message(
                    chat_id=chat.id,
                    text=f"🔇 {user.full_name} 已累计 {warning_count} 次警告，"
                         f"自动禁言 {minutes} 分钟。",
                )
        except Exception:
            logger.exception(
                "自动防护已删除消息，但警告记录或自动禁言未能完成：chat_id=%s user_id=%s",
                chat.id, user.id,
            )
        return True
    except Exception:
        logger.exception(
            "自动删除疑似垃圾消息失败：chat_id=%s user_id=%s", chat.id, user.id
        )
        return True