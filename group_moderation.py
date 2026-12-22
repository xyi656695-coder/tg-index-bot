"""Group moderation helpers for tg-index-bot.

All moderation commands are restricted to the configured superadmin.
Commands that target a member must be used as a reply to that member's message,
except /unban which accepts a numeric Telegram user ID.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone

from telegram import ChatPermissions, Update
from telegram.ext import ContextTypes

import database as db


logger = logging.getLogger(__name__)


def _record_action_safely(update: Update, action: str, target_user_id: int,
                          **details: object) -> None:
    """Audit a completed Telegram action; audit failure must not undo moderation."""
    chat = update.effective_chat
    actor = update.effective_user
    if not chat or not actor:
        return
    try:
        db.record_group_moderation_action(
            chat_id=chat.id,
            actor_user_id=actor.id,
            action=action,
            target_user_id=target_user_id,
            details=details,
        )
    except Exception:
        logger.exception("群管理操作已执行，但审计日志写入失败：action=%s chat_id=%s", action, chat.id)


async def report_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Persist a replied-to suspicious message and notify the configured superadmin."""
    message = update.effective_message
    chat = update.effective_chat
    reporter = update.effective_user
    if not message or not chat or chat.type not in ("group", "supergroup") or not reporter:
        if message:
            await message.reply_text("请在官方群内回复可疑消息后使用 /report。")
        return
    configured_group_id = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured_group_id:
        try:
            if chat.id != int(configured_group_id):
                await message.reply_text("⛔ 举报入口仅开放在指定的官方交流群。")
                return
        except ValueError:
            await message.reply_text("❌ INDEX_GROUP_ID 配置无效，请联系管理员。")
            return
    target_message = message.reply_to_message
    if not target_message or not target_message.from_user:
        await message.reply_text("用法：回复疑似诈骗或垃圾广告消息后发送 /report [原因]")
        return
    if target_message.from_user.is_bot:
        await message.reply_text("机器人消息无需举报。")
        return
    admin_id = _admin_id()
    if admin_id is None:
        await message.reply_text("❌ 举报通知暂不可用，请联系群管理员。")
        return

    now = time.monotonic()
    rate = context.chat_data.setdefault("group_report_rate", {})
    last = rate.get(reporter.id)
    if last is not None and now - float(last) < 30:
        await message.reply_text("⏳ 举报提交过于频繁，请稍后再试。")
        return

    target = target_message.from_user
    reason = " ".join(getattr(context, "args", []) or []).strip()[:200] or "未填写"
    message_text = (target_message.text or target_message.caption or "[非文字消息]")[:500]
    try:
        report_id = db.create_group_message_report(
            chat_id=chat.id,
            reporter_user_id=reporter.id,
            reported_user_id=target.id,
            message_id=target_message.message_id,
            reason=reason,
            message_text=message_text,
        )
    except Exception:
        logger.exception("保存群消息举报失败：chat_id=%s reporter_id=%s", chat.id, reporter.id)
        await message.reply_text("❌ 举报记录保存失败，请稍后重试或联系管理员。")
        return

    detail = (
        f"🚨 群消息举报 #{report_id}（待审核）\n"
        f"群组：{chat.title or chat.id}（{chat.id}）\n"
        f"举报人：{reporter.full_name}（{reporter.id}）\n"
        f"被举报成员：{target.full_name}（{target.id}）\n"
        f"举报原因：{reason}\n"
        f"原消息 ID：{target_message.message_id}\n"
        f"消息内容：{message_text}\n\n"
        f"审核命令：/groupreportreview {report_id} confirm|false [备注]"
    )
    notification_sent = False
    try:
        await context.bot.send_message(chat_id=admin_id, text=detail)
        notification_sent = True
        try:
            await context.bot.forward_message(
                chat_id=admin_id,
                from_chat_id=chat.id,
                message_id=target_message.message_id,
            )
        except Exception:
            logger.info("群消息举报摘要已发送，但原消息转发失败。")
    except Exception:
        logger.exception("发送群消息举报通知失败：chat_id=%s report_id=%s", chat.id, report_id)

    rate[reporter.id] = now
    if notification_sent:
        await message.reply_text(f"✅ 举报已登记，编号 #{report_id}，已转交管理员审核。")
    else:
        await message.reply_text(
            f"✅ 举报已保存，编号 #{report_id}；但管理员通知暂时发送失败，记录仍可通过 /groupreports 查看。"
        )


async def group_message_reports(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """List recent group reports for the authorized superadmin."""
    if not await _require_group_admin(update):
        return
    args = list(getattr(context, "args", []) or [])
    status = args[0].lower() if args else "pending"
    aliases = {"pending": "pending", "confirm": "confirmed_violation",
               "false": "false_positive", "all": "all"}
    if status not in aliases:
        await update.effective_message.reply_text(
            "用法：/groupreports [pending|confirm|false|all]，默认显示待审核举报。"
        )
        return
    try:
        rows = db.list_group_message_reports(
            chat_id=update.effective_chat.id, status=aliases[status], limit=10
        )
    except Exception:
        logger.exception("读取群消息举报失败：chat_id=%s", update.effective_chat.id)
        await update.effective_message.reply_text("❌ 读取举报记录失败，请检查 PostgreSQL。")
        return
    if not rows:
        await update.effective_message.reply_text("📭 当前没有符合条件的群消息举报记录。")
        return
    status_labels = {
        "pending": "待审核", "confirmed_violation": "确认违规",
        "false_positive": "误报",
    }
    lines = [f"📋 群消息举报记录（{status_labels.get(aliases[status], '全部')}，最多10条）", ""]
    for row in rows:
        created = row.get("created_at")
        time_text = created.strftime("%m-%d %H:%M UTC") if created else "时间未知"
        lines.append(
            f"#{row['id']}｜{status_labels.get(row['status'], row['status'])}\n"
            f"被举报用户：{row['reported_user_id']}｜举报人：{row['reporter_user_id']}\n"
            f"原因：{row.get('reason') or '未填写'}｜时间：{time_text}\n"
            f"审核：/groupreportreview {row['id']} confirm|false [备注]"
        )
    await update.effective_message.reply_text("\n\n".join(lines))


async def group_message_report_detail(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the stored text and review metadata for one report in this group."""
    if not await _require_group_admin(update):
        return
    args = list(getattr(context, "args", []) or [])
    if len(args) != 1:
        await update.effective_message.reply_text("用法：/groupreportdetail 举报编号")
        return
    try:
        report_id = int(args[0])
        if report_id <= 0:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text("❌ 举报编号必须是正整数。")
        return
    try:
        row = db.get_group_message_report(update.effective_chat.id, report_id)
    except Exception:
        logger.exception("读取群消息举报详情失败：chat_id=%s report_id=%s",
                         update.effective_chat.id, report_id)
        await update.effective_message.reply_text("❌ 读取举报详情失败，请检查 PostgreSQL。")
        return
    if not row:
        await update.effective_message.reply_text("📭 当前群组没有找到这条举报记录。")
        return
    labels = {
        "pending": "待审核", "confirmed_violation": "确认违规",
        "false_positive": "误报",
    }
    created = row.get("created_at")
    reviewed = row.get("reviewed_at")
    created_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "时间未知"
    reviewed_text = reviewed.strftime("%Y-%m-%d %H:%M UTC") if reviewed else "尚未审核"
    await update.effective_message.reply_text(
        f"🔎 群消息举报 #{row['id']}\n"
        f"状态：{labels.get(row['status'], row['status'])}\n"
        f"举报人：{row['reporter_user_id']}\n"
        f"被举报用户：{row['reported_user_id']}\n"
        f"原消息 ID：{row['message_id']}\n"
        f"举报原因：{row.get('reason') or '未填写'}\n"
        f"原消息内容：{row.get('message_text') or '[无文字内容]'}\n"
        f"提交时间：{created_text}\n"
        f"审核人：{row.get('reviewed_by') or '暂无'}\n"
        f"审核时间：{reviewed_text}\n"
        f"审核备注：{row.get('review_note') or '无'}"
    )


async def review_group_message_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Mark a report as confirmed or false-positive; never auto-ban the reported user."""
    if not await _require_group_admin(update):
        return
    args = list(getattr(context, "args", []) or [])
    if len(args) < 2:
        await update.effective_message.reply_text(
            "用法：/groupreportreview 举报编号 confirm|false [审核备注]\n"
            "confirm=确认违规；false=误报。此操作只记录审核结果，不会自动封禁成员。"
        )
        return
    try:
        report_id = int(args[0])
        if report_id <= 0:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text("❌ 举报编号必须是正整数。")
        return
    decision = args[1].lower()
    status_map = {"confirm": "confirmed_violation", "false": "false_positive"}
    if decision not in status_map:
        await update.effective_message.reply_text("❌ 审核结果只能填写 confirm 或 false。")
        return
    note = " ".join(args[2:]).strip()[:300]
    try:
        changed = db.resolve_group_message_report(
            chat_id=update.effective_chat.id,
            report_id=report_id,
            status=status_map[decision],
            reviewed_by=update.effective_user.id,
            review_note=note,
        )
    except Exception:
        logger.exception("处理群消息举报失败：chat_id=%s report_id=%s",
                         update.effective_chat.id, report_id)
        await update.effective_message.reply_text("❌ 保存审核结果失败，请检查 PostgreSQL。")
        return
    if not changed:
        await update.effective_message.reply_text(
            "⚠️ 未找到该群的待审核举报，或这条举报已经处理过。"
        )
        return
    label = "已确认违规" if decision == "confirm" else "已标记为误报"
    await update.effective_message.reply_text(
        f"✅ 举报 #{report_id}{label}。审核人：{update.effective_user.id}。"
        + (f"\n备注：{note}" if note else "")
        + "\n本次只记录审核结果，没有自动封禁成员。"
    )


def _admin_id() -> int | None:
    raw = os.getenv("ADMIN_USER_ID", "").strip()
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


async def _is_superadmin(update: Update) -> bool:
    user = update.effective_user
    return bool(user and _admin_id() is not None and user.id == _admin_id())


async def _require_group_admin(update: Update) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在索引交流群内使用此命令。")
        return False

    # When INDEX_GROUP_ID is configured, keep moderation commands scoped
    # to the designated official index community. Empty keeps backward compatibility.
    configured_group_id = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured_group_id:
        try:
            expected_group_id = int(configured_group_id)
        except ValueError:
            await message.reply_text("❌ INDEX_GROUP_ID 配置无效，请在 Render 环境变量中填写数字群组 ID。")
            return False
        if chat.id != expected_group_id:
            await message.reply_text("⛔ 此管理命令仅允许在指定的搜搜索引交流群内使用。")
            return False

    if not await _is_superadmin(update):
        await message.reply_text("⛔ 此命令仅限平台超级管理员使用。")
        return False
    return True


def _replied_member(update: Update):
    message = update.effective_message
    if not message or not message.reply_to_message:
        return None
    member = message.reply_to_message.from_user
    if not member or member.is_bot:
        return None
    return member


def _activity_period(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    args = list(getattr(context, "args", []) or [])
    if not args:
        return 7
    try:
        days = int(args[0])
    except (TypeError, ValueError):
        return None
    return days if 1 <= days <= 30 else None


async def group_activity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show group message activity and new-member counts for 1–30 days."""
    if not await _require_group_admin(update):
        return
    days = _activity_period(context)
    if days is None:
        await update.effective_message.reply_text("用法：/groupactivity [天数]（1至30天，默认7天）")
        return
    try:
        stats = db.get_group_activity_summary(update.effective_chat.id, days)
    except Exception:
        logger.exception("读取群活跃统计失败：chat_id=%s", update.effective_chat.id)
        await update.effective_message.reply_text("❌ 读取群活跃统计失败，请检查 PostgreSQL 和 Render Logs。")
        return
    await update.effective_message.reply_text(
        f"📊 群活跃统计（最近 {days} 天）\n\n"
        f"活跃成员：{int(stats.get('active_members', 0))} 人\n"
        f"消息总数：{int(stats.get('total_messages', 0))} 条\n"
        f"新加入成员：{int(stats.get('new_members', 0))} 人\n\n"
        "统计按菲律宾时间（Asia/Manila）计算。"
    )


async def group_activity_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the top ten group members by message activity."""
    if not await _require_group_admin(update):
        return
    days = _activity_period(context)
    if days is None:
        await update.effective_message.reply_text("用法：/grouptop [天数]（1至30天，默认7天）")
        return
    try:
        rows = db.list_group_activity_top(update.effective_chat.id, days, 10)
    except Exception:
        logger.exception("读取群活跃排行失败：chat_id=%s", update.effective_chat.id)
        await update.effective_message.reply_text("❌ 读取活跃排行失败，请检查 PostgreSQL 和 Render Logs。")
        return
    if not rows:
        await update.effective_message.reply_text(f"📭 最近 {days} 天还没有群消息活跃记录。")
        return
    lines = [f"🏆 群活跃排行榜（最近 {days} 天）", ""]
    for index, item in enumerate(rows, start=1):
        username = item.get("username")
        first_name = item.get("first_name")
        label = f"@{username}" if username else (first_name or f"用户 {item['member_user_id']}")
        lines.append(f"{index}. {label}｜{int(item.get('message_count', 0))} 条消息")
    await update.effective_message.reply_text("\n".join(lines))


async def group_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await _require_group_admin(update):
        return
    chat = update.effective_chat
    message = update.effective_message
    try:
        count = await chat.get_member_count()
        admins = await chat.get_administrators()
        bot_user = await message.get_bot().get_me()
        bot_admin = any(a.user.is_bot and a.user.id == bot_user.id for a in admins)
        await message.reply_text(
            "📊 索引交流群状态\n\n"
            f"群名称：{chat.title or '未命名'}\n"
            f"群组类型：{chat.type}\n"
            f"群组 ID：{chat.id}\n"
            f"指定官方群：{'是' if not os.getenv('INDEX_GROUP_ID', '').strip() or str(chat.id) == os.getenv('INDEX_GROUP_ID', '').strip() else '否'}\n"
            f"当前成员：{count}\n"
            f"管理员数量：{len(admins)}\n"
            f"Bot 管理员：{'是' if bot_admin else '否'}"
        )
    except Exception:
        await message.reply_text("❌ 获取群组信息失败，请确认 Bot 已加入群组。")


async def warn_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    target = _replied_member(update)
    if not target:
        await message.reply_text("用法：回复违规成员的消息后发送 /warn 原因")
        return
    if not os.getenv("DATABASE_URL", "").strip():
        await message.reply_text("❌ PostgreSQL 尚未配置，无法永久保存警告记录。请检查 Render 的 DATABASE_URL。")
        return
    reason = " ".join(context.args).strip() or "未填写原因"
    try:
        record = db.record_group_warning(
            chat_id=update.effective_chat.id,
            member_user_id=target.id,
            actor_user_id=update.effective_user.id,
            reason=reason,
        )
    except Exception:
        await message.reply_text("❌ 警告记录保存失败，请检查 Render Logs 和 PostgreSQL 连接。")
        return
    _record_action_safely(
        update, "warn", target.id,
        reason=record["reason"], warning_count=record["warning_count"],
    )
    await message.reply_text(
        f"⚠️ 已记录对 {target.full_name} 的第 {record['warning_count']} 次警告。\n"
        f"原因：{record['reason']}\n"
        "✅ 已保存至 PostgreSQL，机器人重启后仍会保留。"
    )
    try:
        settings = db.get_group_warning_settings(update.effective_chat.id)
        if record["warning_count"] == settings["warning_threshold"]:
            await message.reply_text(
                f"🚨 管理员提醒：{target.full_name} 已累计达到 "
                f"{settings['warning_threshold']} 次警告，请管理员关注。"
            )
            if settings["auto_mute"]:
                until = datetime.now(timezone.utc) + timedelta(minutes=settings["mute_minutes"])
                await context.bot.restrict_chat_member(
                    chat_id=update.effective_chat.id,
                    user_id=target.id,
                    permissions=ChatPermissions(can_send_messages=False),
                    until_date=until,
                )
                _record_action_safely(
                    update, "mute", target.id,
                    minutes=settings["mute_minutes"], reason="达到警告阈值自动禁言",
                    automatic=True, warning_count=record["warning_count"],
                )
                await message.reply_text(
                    f"🔇 已按群警告规则自动禁言 {target.full_name} "
                    f"{settings['mute_minutes']} 分钟。"
                )
    except Exception:
        await message.reply_text("⚠️ 警告已保存，但阈值提醒或自动禁言执行失败，请管理员检查 Bot 权限和 Render Logs。")


async def warn_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await _require_group_admin(update):
        return
    try:
        settings = db.get_group_warning_settings(update.effective_chat.id)
    except Exception:
        await update.effective_message.reply_text("❌ 读取警告规则失败，请检查 PostgreSQL 连接。")
        return
    await update.effective_message.reply_text(
        "⚙️ 当前群警告规则\n\n"
        f"触发阈值：累计 {settings['warning_threshold']} 次\n"
        "达到阈值提醒：开启\n"
        f"自动禁言：{'开启' if settings['auto_mute'] else '关闭'}\n"
        f"自动禁言时长：{settings['mute_minutes']} 分钟\n\n"
        "修改格式：/setwarnrule 次数 on/off 分钟数\n"
        "示例：/setwarnrule 3 off 10"
    )


async def set_warn_rule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    if len(context.args) != 3:
        await update.effective_message.reply_text(
            "用法：/setwarnrule 警告次数 on/off 禁言分钟\n"
            "示例：/setwarnrule 3 off 10（达到3次提醒，不自动禁言）"
        )
        return
    try:
        threshold = int(context.args[0])
        auto_mute_raw = context.args[1].lower()
        minutes = int(context.args[2])
        if auto_mute_raw not in ("on", "off"):
            raise ValueError("自动禁言参数只能填写 on 或 off。")
        settings = db.set_group_warning_settings(
            update.effective_chat.id, threshold, auto_mute_raw == "on", minutes
        )
    except ValueError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return
    except Exception:
        await update.effective_message.reply_text("❌ 保存规则失败，请检查 PostgreSQL 连接。")
        return
    await update.effective_message.reply_text(
        "✅ 群警告规则已保存至 PostgreSQL。\n"
        f"触发阈值：{settings['warning_threshold']} 次\n"
        f"自动禁言：{'开启' if settings['auto_mute'] else '关闭'}\n"
        f"禁言时长：{settings['mute_minutes']} 分钟"
    )


async def warnings_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    target = _replied_member(update)
    if not target:
        await message.reply_text("用法：回复成员的消息后发送 /warnings")
        return
    if not os.getenv("DATABASE_URL", "").strip():
        await message.reply_text("❌ PostgreSQL 尚未配置，无法读取警告记录。")
        return
    try:
        records = db.list_group_warnings(
            chat_id=update.effective_chat.id,
            member_user_id=target.id,
            limit=10,
        )
    except Exception:
        await message.reply_text("❌ 读取警告记录失败，请检查 Render Logs 和 PostgreSQL 连接。")
        return
    if not records:
        await message.reply_text(f"📭 {target.full_name} 暂无警告记录。")
        return
    lines = [f"📋 {target.full_name} 的最近警告记录（共显示 {len(records)} 条）：", ""]
    for index, item in enumerate(records, start=1):
        created_at = item.get("created_at")
        time_text = created_at.strftime("%Y-%m-%d %H:%M UTC") if created_at else "时间未知"
        lines.append(
            f"{index}. {time_text}\n"
            f"原因：{item.get('reason') or '未填写原因'}\n"
            f"记录编号：#{item['id']}｜管理员 ID：{item['actor_user_id']}"
        )
    await message.reply_text("\n\n".join(lines))


async def mute_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    target = _replied_member(update)
    if not target:
        await message.reply_text("用法：回复成员消息后发送 /mute 分钟数 原因（1至10080分钟）")
        return
    minutes = 10
    reason_parts = context.args
    if reason_parts:
        try:
            minutes = int(reason_parts[0])
        except ValueError:
            await message.reply_text("分钟数必须是整数。用法：/mute 10 刷屏")
            return
    if not 1 <= minutes <= 10080:
        await message.reply_text("禁言时长需在 1 至 10080 分钟之间。")
        return
    reason = " ".join(reason_parts[1:]).strip() if reason_parts else ""
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    try:
        await context.bot.restrict_chat_member(
            chat_id=update.effective_chat.id,
            user_id=target.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=until,
        )
        _record_action_safely(
            update, "mute", target.id, minutes=minutes, reason=reason[:250],
        )
        await message.reply_text(
            f"🔇 已禁言 {target.full_name}，时长 {minutes} 分钟。"
            + (f"\n原因：{reason[:250]}" if reason else "")
        )
    except Exception:
        await message.reply_text("❌ 禁言失败，请确认 Bot 是管理员并拥有「限制成员」权限。")


async def unmute_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    target = _replied_member(update)
    if not target:
        await message.reply_text("用法：回复已禁言成员的消息后发送 /unmute")
        return
    try:
        await context.bot.restrict_chat_member(
            chat_id=update.effective_chat.id,
            user_id=target.id,
            permissions=ChatPermissions(
                can_send_messages=True,
                can_send_audios=True,
                can_send_documents=True,
                can_send_photos=True,
                can_send_videos=True,
                can_send_video_notes=True,
                can_send_voice_notes=True,
                can_send_polls=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True,
            ),
        )
        _record_action_safely(update, "unmute", target.id)
        await message.reply_text(f"✅ 已解除 {target.full_name} 的禁言。")
    except Exception:
        await message.reply_text("❌ 解除禁言失败，请确认 Bot 管理权限。")


async def ban_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    target = _replied_member(update)
    if not target:
        await message.reply_text("用法：回复违规成员的消息后发送 /ban 原因")
        return
    reason = " ".join(context.args).strip() or "违反群规"
    try:
        await context.bot.ban_chat_member(
            chat_id=update.effective_chat.id,
            user_id=target.id,
        )
        _record_action_safely(update, "ban", target.id, reason=reason[:250])
        await message.reply_text(f"⛔ 已封禁 {target.full_name}。\n原因：{reason[:250]}")
    except Exception:
        await message.reply_text("❌ 封禁失败，请确认 Bot 是管理员并拥有「封禁成员」权限。")


async def unban_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    if not context.args:
        await message.reply_text("用法：/unban Telegram用户ID")
        return
    try:
        user_id = int(context.args[0])
    except ValueError:
        await message.reply_text("用户 ID 必须是数字。")
        return
    try:
        await context.bot.unban_chat_member(
            chat_id=update.effective_chat.id,
            user_id=user_id,
            only_if_banned=True,
        )
        _record_action_safely(update, "unban", user_id)
        await message.reply_text(f"✅ 已提交解除封禁操作，用户 ID：{user_id}")
    except Exception:
        await message.reply_text("❌ 解除封禁失败，请确认用户 ID 和 Bot 管理权限。")





def build_welcome_message(settings: dict, display_name: str) -> str:
    """Render a warm, practical welcome message from validated group settings."""
    name = (display_name or "新朋友").strip() or "新朋友"
    custom_text = str(settings.get("welcome_text") or "").strip()
    if custom_text:
        # Keep the administrator's saved welcome copy, while appending the
        # current navigation shortcuts and anti-scam reminder consistently.
        return (
            custom_text.replace("{name}", name)
            + "\n\n🔎 快速入口：发送 /start 打开导航菜单，发送 /rules 查看群规。"
            + "\n🛡️ 安全提醒：谨防陌生私聊、转账要求和虚假客服；不要泄露验证码、密码或钱包助记词。"
            + "\n📌 重要通知请留意群内置顶消息。"
        )
    rules_line = (
        "📜 群规与交流须知：发送 /rules 查看，重要内容请看群内置顶消息。\n\n"
        if settings.get("rules_enabled", True) else ""
    )
    return (
        f"🐺 欢迎 {name} 加入「搜搜｜TG索引交流群」！\n\n"
        "很高兴认识你，欢迎来到搜搜资源导航交流社区。这里可以查找实用频道、交流群和各类资源，也欢迎大家友好交流、分享经验。\n\n"
        "🔎 🧭 快速开始\n"
        "• 发送 /start：打开搜搜导航菜单\n"
        "• 使用搜索功能：输入关键词查找相关资源\n"
        "• 遇到问题：说明你要找的内容和遇到的情况，方便大家帮你\n"
        "• 商家合作：通过机器人「商家入驻 / 广告推广」入口提交申请\n\n"
        + rules_line
        + "🛡️ 🛡️ 安全提醒\n"
        "请勿轻信陌生私聊、私下转账或所谓内部渠道；不要向任何人提供验证码、密码、钱包助记词。"
        "遇到可疑账号或信息，请先核实并联系管理员。\n\n"
        "祝你在搜搜交流愉快，轻松找到需要的资源！"
    )


async def welcome_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await _require_group_admin(update):
        return
    try:
        settings = db.get_group_welcome_settings(update.effective_chat.id)
    except Exception:
        await update.effective_message.reply_text("❌ 读取欢迎设置失败，请检查 PostgreSQL。")
        return
    await update.effective_message.reply_text(
        "⚙️ 群欢迎设置\n\n"
        f"新成员欢迎：{'开启' if settings['enabled'] else '关闭'}\n"
        f"欢迎语中显示群规入口：{'开启' if settings['rules_enabled'] else '关闭'}\n"
        f"自定义欢迎语：{'已设置' if settings['welcome_text'] else '使用默认欢迎语'}\n\n"
        "命令：\n/welcometoggle on|off\n"
        "/welcomerulestoggle on|off\n"
        "/welcometext 欢迎语内容（可使用 {name} 代表新成员昵称）"
    )


async def _change_welcome_setting(update: Update, key: str) -> None:
    if not await _require_group_admin(update):
        return
    args = update.effective_message.text.split(maxsplit=1)
    if len(args) != 2 or args[1].strip().lower() not in {"on", "off"}:
        await update.effective_message.reply_text("用法：命令 on 或 off")
        return
    try:
        settings = db.get_group_welcome_settings(update.effective_chat.id)
        settings[key] = args[1].strip().lower() == "on"
        saved = db.set_group_welcome_settings(
            update.effective_chat.id, update.effective_user.id, settings
        )
    except Exception:
        await update.effective_message.reply_text("❌ 保存欢迎设置失败，请检查 PostgreSQL。")
        return
    label = "新成员欢迎" if key == "enabled" else "欢迎语群规入口"
    await update.effective_message.reply_text(
        f"✅ {label}已{'开启' if saved[key] else '关闭'}，设置已保存。"
    )


async def welcome_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    await _change_welcome_setting(update, "enabled")


async def welcome_rules_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    await _change_welcome_setting(update, "rules_enabled")


async def set_welcome_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    raw = " ".join(context.args).strip()
    if not raw:
        await update.effective_message.reply_text(
            "用法：/welcometext 欢迎语内容\n可使用 {name} 代表新成员昵称。"
        )
        return
    if len(raw) > 2500:
        await update.effective_message.reply_text("欢迎语不能超过2500个字符。")
        return
    try:
        settings = db.get_group_welcome_settings(update.effective_chat.id)
        settings["welcome_text"] = raw
        db.set_group_welcome_settings(update.effective_chat.id, update.effective_user.id, settings)
    except Exception:
        await update.effective_message.reply_text("❌ 保存欢迎语失败，请检查 PostgreSQL。")
        return
    await update.effective_message.reply_text("✅ 自定义欢迎语已保存。可使用 {name} 自动替换新成员昵称。")


async def group_audit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the latest successful group moderation actions to the superadmin."""
    del context
    if not await _require_group_admin(update):
        return
    try:
        rows = db.list_recent_group_moderation_actions(chat_id=update.effective_chat.id, limit=20)
    except Exception:
        logger.exception("读取群管理审计记录失败")
        await update.effective_message.reply_text("❌ 读取管理操作记录失败，请检查 PostgreSQL 和 Render Logs。")
        return
    if not rows:
        await update.effective_message.reply_text("📭 暂无群管理操作记录。")
        return
    labels = {
        "group_warn": "警告", "group_mute": "禁言", "group_unmute": "解除禁言",
        "group_ban": "封禁", "group_unban": "解除封禁",
    }
    lines = ["📋 最近群管理操作（最多20条）", ""]
    for index, item in enumerate(rows, start=1):
        created = item.get("created_at")
        time_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "时间未知"
        details = item.get("details") or {}
        lines.append(
            f"{index}. {labels.get(item.get('action'), item.get('action'))}\n"
            f"目标用户：{item.get('target_id')}｜管理员：{item.get('actor_user_id')}\n"
            f"群组：{details.get('chat_id', '未知')}｜时间：{time_text}"
        )
    await update.effective_message.reply_text("\n\n".join(lines))


async def group_notice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_group_admin(update):
        return
    message = update.effective_message
    # Preserve line breaks in multi-line announcements instead of flattening context.args.
    raw_text = (message.text or "").split(maxsplit=1)
    text = raw_text[1].strip() if len(raw_text) > 1 else ""
    if not text:
        await message.reply_text(
            "用法：/groupnotice 公告内容\n"
            "支持多行排版，例如：\n"
            "正文支持多行排版，发送时直接换行即可。"
        )
        return
    if len(text) > 3500:
        await message.reply_text("公告过长，请控制在 3500 字以内。")
        return
    try:
        posted = await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="📢 搜搜｜TG索引交流群公告\n\n" + text + "\n\n— 搜搜管理团队",
            disable_web_page_preview=True,
        )
    except Exception:
        await message.reply_text("❌ 群公告发送失败，请检查 Bot 的发消息权限。")
        return

    try:
        await context.bot.pin_chat_message(
            chat_id=update.effective_chat.id,
            message_id=posted.message_id,
            disable_notification=True,
        )
    except Exception:
        await message.reply_text(
            f"⚠️ 群公告已发送，但置顶失败。消息 ID：{posted.message_id}\n"
            "请检查 Bot 的置顶权限，可在群内手动置顶该消息。"
        )
        return

    await message.reply_text(f"✅ 群公告已发布并置顶。消息 ID：{posted.message_id}")