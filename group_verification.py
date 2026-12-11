"""Persistent, button-based newcomer verification for the official Telegram group."""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup

import database as db

logger = logging.getLogger(__name__)
VERIFY_MINUTES = 10
OFFICIAL_GROUP_ID = -1005635040488


def _target_group(chat_id: int) -> bool:
    configured = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured:
        try:
            return chat_id == int(configured)
        except ValueError:
            logger.error("INDEX_GROUP_ID 无效，跳过新人验证")
            return False
    return chat_id == OFFICIAL_GROUP_ID


async def verify_new_member(message: Any, chat: Any, member: Any, bot: Any) -> bool:
    """Restrict a newcomer, persist pending state, and post a one-user challenge."""
    if not _target_group(chat.id):
        return False
    try:
        # Persist first. If PostgreSQL is unavailable, fail open rather than
        # leaving a member restricted with no recoverable verification record.
        db.create_group_member_verification(
            chat_id=chat.id, member_user_id=member.id,
            username=getattr(member, "username", None),
            first_name=getattr(member, "first_name", None),
            expires_minutes=VERIFY_MINUTES,
        )
        await bot.restrict_chat_member(
            chat_id=chat.id, user_id=member.id,
            permissions=ChatPermissions(
                can_send_messages=False, can_send_audios=False,
                can_send_documents=False, can_send_photos=False,
                can_send_videos=False, can_send_video_notes=False,
                can_send_voice_notes=False, can_send_polls=False,
                can_send_other_messages=False, can_add_web_page_previews=False,
            ),
        )
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "✅ 我是真人，完成验证",
                callback_data=f"member_verify:{chat.id}:{member.id}",
            )
        ]])
        await message.reply_text(
            f"👋 欢迎 {member.full_name}！为了保护交流群，请在 {VERIFY_MINUTES} 分钟内点击下方按钮完成验证。\n"
            "验证前暂时不能发言；验证成功后会自动恢复正常权限。",
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        return True
    except Exception:
        logger.exception("新人验证启动失败：chat_id=%s user_id=%s", chat.id, member.id)
        # Never leave a newcomer restricted if the challenge could not be
        # delivered; restore ordinary permissions before cancelling the row.
        try:
            await bot.restrict_chat_member(
                chat_id=chat.id, user_id=member.id,
                permissions=ChatPermissions(
                    can_send_messages=True, can_send_audios=True,
                    can_send_documents=True, can_send_photos=True,
                    can_send_videos=True, can_send_video_notes=True,
                    can_send_voice_notes=True, can_send_polls=True,
                    can_send_other_messages=True, can_add_web_page_previews=True,
                ),
            )
        except Exception:
            logger.exception("验证消息发送失败后恢复新人权限失败：chat_id=%s user_id=%s", chat.id, member.id)
        try:
            db.cancel_group_member_verification(chat.id, member.id)
        except Exception:
            logger.exception("清理失败的新人验证记录失败")
        return False


async def verification_callback(update: Any, context: Any) -> None:
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    if not query or not user or not chat:
        return
    try:
        _, chat_id_raw, user_id_raw = (query.data or "").split(":", 2)
        chat_id, user_id = int(chat_id_raw), int(user_id_raw)
    except (ValueError, TypeError):
        await query.answer("验证信息无效，请联系管理员。", show_alert=True)
        return
    if chat.id != chat_id or user.id != user_id:
        await query.answer("这不是发给你的验证按钮，请使用自己入群时收到的按钮。", show_alert=True)
        return
    try:
        pending = db.get_group_member_verification(chat_id, user_id)
        if not pending or pending.get("status") != "pending":
            await query.answer("验证已完成或已过期，请联系管理员。", show_alert=True)
            return
        expires_at = pending.get("expires_at")
        if expires_at and expires_at <= datetime.now(timezone.utc):
            await query.answer("验证已超时，请重新加入群组后再验证。", show_alert=True)
            return
        await context.bot.restrict_chat_member(
            chat_id=chat_id, user_id=user_id,
            permissions=ChatPermissions(
                can_send_messages=True, can_send_audios=True,
                can_send_documents=True, can_send_photos=True,
                can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True,
                can_send_other_messages=True, can_add_web_page_previews=True,
            ),
        )
        db.complete_group_member_verification(chat_id, user_id)
        await query.answer("验证成功，欢迎加入！")
        try:
            await query.edit_message_text("✅ 验证成功，已恢复正常发言权限。欢迎加入搜搜交流群！")
        except Exception:
            logger.debug("验证成功后无法编辑验证提示", exc_info=True)
    except Exception:
        logger.exception("新人验证处理失败：chat_id=%s user_id=%s", chat_id, user_id)
        await query.answer("验证暂时失败，请稍后重试或联系管理员。", show_alert=True)


async def expire_pending_verifications(context: Any) -> None:
    """Remove only expired, still-pending newcomers; state survives process restarts."""
    try:
        expired = db.list_expired_group_member_verifications()
    except Exception:
        logger.exception("读取超时新人验证记录失败")
        return
    for item in expired:
        chat_id, user_id = int(item["chat_id"]), int(item["member_user_id"])
        try:
            # Ban then immediately unban to remove the unverified member without
            # permanently blocking a later rejoin.
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
            await context.bot.unban_chat_member(chat_id=chat_id, user_id=user_id, only_if_banned=True)
            db.expire_group_member_verification(chat_id, user_id)
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"⏳ 用户 {user_id} 未在 {VERIFY_MINUTES} 分钟内完成入群验证，已移出群组。可重新加入并完成验证。",
            )
        except Exception:
            logger.exception("移出未完成验证成员失败：chat_id=%s user_id=%s", chat_id, user_id)
