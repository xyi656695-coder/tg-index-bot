"""管理员广告目标与授权审核命令。默认只登记，不会发送广告。"""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.constants import ChatMemberStatus, ChatType
from telegram.ext import Application, CommandHandler, ContextTypes

from ad_system import (
    TIMEZONE_NAME,
    add_target,
    admin_ids,
    is_admin,
    load_ads_store,
    save_ads_store,
)

logger = logging.getLogger(__name__)
CONFIRM_WORD = "I_CONFIRM_PERMISSION"


async def _deny_unless_admin(update: Update) -> bool:
    user = update.effective_user
    if user is None or not is_admin(user.id):
        if update.effective_message:
            await update.effective_message.reply_text(
                "⛔ 此命令仅限广告管理员使用。请先在 Render 环境变量设置 ADMIN_IDS。"
            )
        return False
    return True


async def my_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    user = update.effective_user
    if user and update.effective_message:
        await update.effective_message.reply_text(
            f"你的 Telegram 数字用户 ID：{user.id}\n"
            "请只把这个数字填写到 Render 的 ADMIN_IDS 环境变量，不要发送机器人 Token。" 
        )

async def ad_admin_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await _deny_unless_admin(update):
        return
    await update.effective_message.reply_text(
        "📢 广告管理命令（管理员专用）\n\n"
        "/ad_targets - 查看投放目标及授权状态\n"
        "/ad_target_add <chat_id> <channel|group> <名称> - 登记目标\n"
        f"/ad_authorize <chat_id> {CONFIRM_WORD} - 确认已取得发布授权\n"
        "/ad_revoke <chat_id> - 撤销授权并停止该目标投放\n"
        "/ad_check <chat_id> - 检查机器人在目标中的发布权限\n\n"
        "注意：登记目标不等于取得广告授权。必须先获得频道/群组管理者明确许可，"
        "并把机器人设为有发图权限的管理员，再执行授权确认。"
    )


async def ad_targets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _deny_unless_admin(update):
        return
    store = load_ads_store()
    targets = store.get("targets", [])
    if not targets:
        await update.effective_message.reply_text(
            "目前没有投放目标。先把机器人加入已同意合作的频道/群组，再使用 /ad_target_add 登记。"
        )
        return
    lines = ["📋 广告投放目标："]
    for item in targets:
        status = "✅ 已授权" if item.get("authorized") else "⏳ 未授权"
        enabled = "启用" if item.get("enabled", True) else "停用"
        lines.append(
            f"\n{item.get('title', '未命名')}\n"
            f"类型：{item.get('type')}｜ID：{item.get('chat_id')}\n"
            f"授权：{status}｜状态：{enabled}"
        )
    await update.effective_message.reply_text("\n".join(lines))


async def ad_target_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _deny_unless_admin(update):
        return
    message = update.effective_message
    if not context.args or len(context.args) < 3:
        await message.reply_text(
            "用法：/ad_target_add <chat_id> <channel|group> <名称>\n"
            "示例：/ad_target_add -1001234567890 channel 合作频道"
        )
        return
    try:
        chat_id = int(context.args[0])
        target_type = context.args[1].lower()
        title = " ".join(context.args[2:]).strip()
        if not title:
            raise ValueError("请填写目标名称")
        if target_type == "channel":
            target_type = "channel"
        elif target_type in {"group", "supergroup"}:
            target_type = "group"
        else:
            raise ValueError("类型只能填写 channel 或 group")
        target = add_target(chat_id, title, target_type, consent_confirmed=False)
        await message.reply_text(
            f"已登记：{title}\n目标 ID：{chat_id}\n授权状态：未授权\n\n"
            "登记不会发送任何消息。取得对方明确许可后，再执行 /ad_check 检查权限，"
            "然后使用 /ad_authorize 确认。"
        )
    except Exception as exc:
        await message.reply_text(f"登记失败：{exc}")


async def _check_bot_publish_permission(application: Application, chat_id: int) -> tuple[bool, str]:
    try:
        chat = await application.bot.get_chat(chat_id)
        me = await application.bot.get_me()
        member = await application.bot.get_chat_member(chat_id, me.id)
    except Exception as exc:
        return False, f"无法读取目标或机器人成员状态：{exc}"

    if chat.type == ChatType.CHANNEL:
        if member.status not in {ChatMemberStatus.ADMINISTRATOR, "creator"}:
            return False, "机器人不是该频道管理员。请先添加机器人并授予发布消息权限。"
        if member.status == ChatMemberStatus.ADMINISTRATOR and not getattr(member, "can_post_messages", False):
            return False, "机器人缺少频道发布消息权限（can_post_messages）。"
        return True, "频道发布权限检查通过。"

    if chat.type in {ChatType.GROUP, ChatType.SUPERGROUP}:
        if member.status not in {ChatMemberStatus.ADMINISTRATOR, "creator"}:
            return False, "为避免未经允许发布，当前版本要求机器人在群组中为管理员。"
        if member.status == ChatMemberStatus.ADMINISTRATOR:
            if not getattr(member, "can_send_messages", True):
                return False, "机器人缺少发送消息权限。"
            if not getattr(member, "can_send_photos", True):
                return False, "机器人缺少发送图片权限。"
        return True, "群组发送消息和图片权限检查通过。"

    return False, "该目标不是频道或群组。"


async def ad_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _deny_unless_admin(update):
        return
    if not context.args:
        await update.effective_message.reply_text("用法：/ad_check <chat_id>")
        return
    try:
        chat_id = int(context.args[0])
        ok, detail = await _check_bot_publish_permission(context.application, chat_id)
        await update.effective_message.reply_text(
            ("✅ " if ok else "⚠️ ") + detail +
            ("\n权限检查不代表对方已同意投放广告。" if ok else "")
        )
    except Exception as exc:
        await update.effective_message.reply_text(f"检查失败：{exc}")


async def ad_authorize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _deny_unless_admin(update):
        return
    if len(context.args) != 2 or context.args[1] != CONFIRM_WORD:
        await update.effective_message.reply_text(
            f"用法：/ad_authorize <chat_id> {CONFIRM_WORD}\n"
            "只有在你已经取得该频道/群组管理者明确广告发布许可后，才可执行。"
        )
        return
    try:
        chat_id = int(context.args[0])
        ok, detail = await _check_bot_publish_permission(context.application, chat_id)
        if not ok:
            await update.effective_message.reply_text(
                f"暂不能授权：{detail}\n请先解决权限问题。"
            )
            return

        store = load_ads_store()
        target = next((x for x in store["targets"] if x.get("chat_id") == chat_id), None)
        if not target:
            await update.effective_message.reply_text(
                "目标尚未登记，请先使用 /ad_target_add。"
            )
            return
        target["authorized"] = True
        target["enabled"] = True
        target["authorized_by"] = update.effective_user.id
        target["consent_confirmed_at"] = datetime.now(
            ZoneInfo(TIMEZONE_NAME)
        ).isoformat()
        target["consent_confirmation"] = "Admin confirmed explicit permission"
        store.setdefault("audit_log", []).append({
            "action": "authorize",
            "target_id": chat_id,
            "target_title": target.get("title"),
            "admin_id": update.effective_user.id,
            "at": target["consent_confirmed_at"],
            "note": "Administrator confirmed explicit advertising permission",
        })
        store["audit_log"] = store["audit_log"][-500:]
        save_ads_store(store)
        await update.effective_message.reply_text(
            f"✅ 已记录授权：{target.get('title')}\n"
            "系统已记录管理员确认及机器人发布权限。"
        )
    except Exception as exc:
        await update.effective_message.reply_text(f"授权失败：{exc}")


async def ad_revoke(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _deny_unless_admin(update):
        return
    if not context.args:
        await update.effective_message.reply_text("用法：/ad_revoke <chat_id>")
        return
    try:
        chat_id = int(context.args[0])
        store = load_ads_store()
        target = next((x for x in store["targets"] if x.get("chat_id") == chat_id), None)
        if not target:
            await update.effective_message.reply_text("没有找到这个投放目标。")
            return
        target["authorized"] = False
        target["enabled"] = False
        target["revoked_by"] = update.effective_user.id
        target["revoked_at"] = datetime.now(ZoneInfo(TIMEZONE_NAME)).isoformat()
        store.setdefault("audit_log", []).append({
            "action": "revoke",
            "target_id": chat_id,
            "target_title": target.get("title"),
            "admin_id": update.effective_user.id,
            "at": target["revoked_at"],
        })
        store["audit_log"] = store["audit_log"][-500:]
        for ad in store.get("ads", []):
            if chat_id in ad.get("target_ids", []):
                ad["last_sent"] = ad.get("last_sent", {})
        save_ads_store(store)
        await update.effective_message.reply_text(
            f"⛔ 已撤销 {target.get('title')} 的投放授权。该目标将不再收到广告。"
        )
    except Exception as exc:
        await update.effective_message.reply_text(f"撤销失败：{exc}")


def register_ad_admin_handlers(application: Application) -> None:
    """只注册命令，不启动 polling，也不启动定时发布。"""
    application.add_handler(CommandHandler("myid", my_id))
    application.add_handler(CommandHandler("ad_help", ad_admin_help))
    application.add_handler(CommandHandler("ad_targets", ad_targets))
    application.add_handler(CommandHandler("ad_target_add", ad_target_add))
    application.add_handler(CommandHandler("ad_check", ad_check))
    application.add_handler(CommandHandler("ad_authorize", ad_authorize))
    application.add_handler(CommandHandler("ad_revoke", ad_revoke))
