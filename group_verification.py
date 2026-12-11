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


def _normal_permissions() -> ChatPermissions:
    return ChatPermissions(
        can_send_messages=True, can_send_audios=True,
        can_send_documents=True, can_send_photos=True,
        can_send_videos=True, can_send_video_notes=True,
        can_send_voice_notes=True, can_send_polls=True,
        can_send_other_messages=True, can_add_web_page_previews=True,
    )


async def _restore_member_permissions(bot: Any, chat_id: int, user_id: int) -> bool:
    try:
        # Restore the group's configured default permissions instead of
        # granting every possible permission to this individual member.
        group = await bot.get_chat(chat_id)
        permissions = getattr(group, "permissions", None) or _normal_permissions()
        await bot.restrict_chat_member(
            chat_id=chat_id, user_id=user_id,
            permissions=permissions,
        )
        return True
    except Exception:
        logger.exception("恢复成员群组默认权限失败：chat_id=%s user_id=%s", chat_id, user_id)
        return False


def _member_is_already_gone(error: Exception) -> bool:
    """Recognize Telegram responses meaning the user is no longer in the group."""
    message = str(error).lower()
    return any(phrase in message for phrase in (
        "user not found", "participant_id_invalid", "user_id_invalid",
        "not a participant", "user is not a member", "participant not found",
    ))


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
        await _restore_member_permissions(bot, chat.id, member.id)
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
        # Claim the pending record before changing Telegram permissions.
        # The timeout worker only selects pending rows, so it cannot remove a
        # member after this atomic transition succeeds.
        if not db.complete_group_member_verification(chat_id, user_id):
            await query.answer("验证已过期或已处理，请重新加入后再试。", show_alert=True)
            return
        if not await _restore_member_permissions(context.bot, chat_id, user_id):
            # Keep the challenge retryable; if its deadline has passed, the
            # timeout worker will safely remove it on its next pass.
            db.reopen_group_member_verification(chat_id, user_id)
            await query.answer("恢复群组权限失败，请稍后重试或联系管理员。", show_alert=True)
            return
        await query.answer("验证成功，欢迎加入！")
        try:
            await query.edit_message_text("✅ 验证成功，已恢复正常发言权限。欢迎加入搜搜交流群！")
        except Exception:
            logger.debug("验证成功后无法编辑验证提示", exc_info=True)
    except Exception:
        logger.exception("新人验证处理失败：chat_id=%s user_id=%s", chat_id, user_id)
        await query.answer("验证暂时失败，请稍后重试或联系管理员。", show_alert=True)


async def expire_pending_verifications(context: Any) -> None:
    """Remove expired newcomers, and recover safely when Telegram rejects removal."""
    try:
        expired = db.list_expired_group_member_verifications()
    except Exception:
        logger.exception("读取超时新人验证记录失败")
        return

    for item in expired:
        chat_id, user_id = int(item["chat_id"]), int(item["member_user_id"])
        # Atomically claim the expired row before calling Telegram. If the
        # member verified first, this returns false and the timeout worker skips.
        try:
            if not db.expire_group_member_verification(chat_id, user_id):
                continue
        except Exception:
            logger.exception("领取超时验证记录失败：chat_id=%s user_id=%s", chat_id, user_id)
            continue
        try:
            # Ban then immediately unban to remove the unverified member without
            # permanently blocking a later rejoin.
            await context.bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
            await context.bot.unban_chat_member(
                chat_id=chat_id, user_id=user_id, only_if_banned=True
            )
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"⏳ 用户 {user_id} 未在 {VERIFY_MINUTES} 分钟内完成入群验证，已移出群组。可重新加入并完成验证。",
            )
        except Exception as exc:
            if _member_is_already_gone(exc):
                # A member who left voluntarily needs no further action. Marking
                # the row terminal prevents the 30-second job retrying forever.
                # The row was atomically marked expired before the Telegram call.
                continue

            logger.exception("移出未完成验证成员失败：chat_id=%s user_id=%s", chat_id, user_id)
            # Common cause: the bot can restrict users but lacks the separate
            # ban-users permission. Fail open rather than leave a member muted
            # indefinitely, and make the permission problem visible to admins.
            if await _restore_member_permissions(context.bot, chat_id, user_id):
                # The row is terminal (expired); the member has been released.
                try:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            f"⚠️ 用户 {user_id} 的入群验证超时，但机器人未能将其移出。"
                            "已恢复该成员的群组默认权限并停止重复处理，请管理员检查机器人是否拥有“封禁用户”权限。"
                        ),
                    )
                except Exception:
                    logger.exception("发送新人验证权限告警失败：chat_id=%s", chat_id)
            else:
                # If we could neither remove nor release the member, reopen the
                # expired record so the 30-second worker can retry safely.
                try:
                    db.reopen_group_member_verification(chat_id, user_id)
                except Exception:
                    logger.exception("重新排队超时验证记录失败：chat_id=%s user_id=%s", chat_id, user_id)
