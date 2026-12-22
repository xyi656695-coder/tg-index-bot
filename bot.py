import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
from pathlib import Path
from decimal import Decimal
from threading import Lock, Thread
from typing import Any
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dotenv import load_dotenv
from telegram import (BotCommand, BotCommandScopeChatAdministrators, BotCommandScopeChat, BotCommandScopeChatMember, BotCommandScopeDefault, InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.error import BadRequest
import database as db
from link_checker import check_telegram_link
import group_moderation as gm
import group_auto_moderation as gam
import group_faq as gf
import group_verification as gv
from directory_navigation import (
    CATEGORY_FILTERS, CATEGORY_KEY_TO_LABEL, REGION_FILTERS, SCENARIO_FILTERS,
    build_filter_menu, callback_data as directory_callback_data,
    filter_resources, paginate, parse_callback as parse_directory_callback,
    resource_callback_data, resource_detail_text,
)
from resource_catalog import build_public_catalog, validate_public_catalog
from resource_approval import ApprovalError, transition_approval
from resource_approval_store import ApprovalStoreError, load_manifest as load_local_approval_manifest, save_manifest as save_local_approval_manifest
import resource_approval_github_store

from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
USDT_NETWORK = os.getenv("USDT_NETWORK", "").strip().upper()
USDT_WALLET_ADDRESS = os.getenv("USDT_WALLET_ADDRESS", "").strip()
ADMIN_USER_ID_RAW = os.getenv("ADMIN_USER_ID", "").strip()
RESOURCE_APPROVALS_FILE_RAW = os.getenv("RESOURCE_APPROVALS_FILE", "").strip()
RESOURCE_RESEARCH_FILE = Path(__file__).resolve().parent / "resource_candidates" / "CONSOLIDATED_REVIEW.json"
DATA_FILE = Path(__file__).resolve().parent / "data.json"
MESSAGE_LIMIT = 3800
SEARCH_LIMIT = 15
GROUPS_PER_PAGE = 20
DEFAULT_CATEGORIES = ["官方频道", "交流群", "活动专区", "资源专区", "客服专区", "备用入口"]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)


class SecretRedactionFilter(logging.Filter):
    """Redact the configured Telegram bot token from messages and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        secret = BOT_TOKEN
        if not secret:
            return True

        def redact(value: str) -> str:
            return value.replace(secret, "[REDACTED]")

        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:
            record.msg = "[LOG MESSAGE REDACTED]"
            record.args = ()

        if record.exc_info:
            try:
                record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            finally:
                record.exc_info = None
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


# HTTPX logs full request URLs at INFO, which include /bot<TOKEN>/.
# Keep request diagnostics quiet and apply a final redaction layer to all
# records handled by the root logger.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
_secret_redaction_filter = SecretRedactionFilter()
for _handler in logging.getLogger().handlers:
    _handler.addFilter(_secret_redaction_filter)

logger = logging.getLogger(__name__)
data_lock = Lock()


def get_admin_id() -> int | None:
    if not ADMIN_USER_ID_RAW:
        return None
    try:
        return int(ADMIN_USER_ID_RAW)
    except ValueError:
        raise RuntimeError("ADMIN_USER_ID 必须填写数字形式的 Telegram 用户 ID。")


ADMIN_USER_ID = get_admin_id()


def start_health_server() -> ThreadingHTTPServer:
    """为 Render Web Service 提供健康检查端口；机器人仍使用 Telegram polling。"""
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            from urllib.parse import urlsplit as split_url
            request_path = split_url(self.path).path.rstrip("/") or "/"
            if request_path not in ("/", "/health"):
                self.send_error(404)
                return
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    Thread(target=server.serve_forever, name="render-health-server", daemon=True).start()
    logger.info("Render health server listening on port %s", port)
    return server


def load_data() -> dict[str, Any]:
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            f"找不到数据文件：{DATA_FILE}。请确认 data.json 与 bot.py 在同一目录。"
        )
    try:
        with DATA_FILE.open("r", encoding="utf-8") as file:
            raw = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(f"data.json 不是有效的 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("data.json 最外层必须是 JSON 对象。")

    raw_groups = raw.get("groups", raw.get("组", []))
    if not isinstance(raw_groups, list):
        raise ValueError('data.json 中的 "groups" 必须是数组。')

    groups = []
    for number, item in enumerate(raw_groups, start=1):
        if not isinstance(item, dict):
            item = {"name": f"第{number}项", "description": str(item)}
        group = dict(item)
        group.setdefault("id", str(number))
        group.setdefault("name", group.get("名称") or f"第{number}项")
        group.setdefault("description", group.get("介绍") or "")
        group.setdefault("link", group.get("链接") or "")
        group.setdefault("category", "交流群")
        groups.append(group)

    categories = raw.get("categories")
    if not isinstance(categories, list):
        categories = list(DEFAULT_CATEGORIES)
    categories = [str(c).strip() for c in categories if str(c).strip()]
    for group in groups:
        category = str(group.get("category") or "交流群").strip()
        group["category"] = category
        if category not in categories:
            categories.append(category)

    return {"categories": categories, "groups": groups}


def save_data() -> None:
    """原子写入 JSON，保留原有 groups 数据并保存分类信息。"""
    with data_lock:
        temp_file = DATA_FILE.with_suffix(".json.tmp")
        with temp_file.open("w", encoding="utf-8") as file:
            json.dump(DATA, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        temp_file.replace(DATA_FILE)


DATA = load_data()


def sync_approved_resources_from_db() -> None:
    """Reconcile database-managed directory rows after a Render redeploy."""
    if not os.getenv("DATABASE_URL", "").strip():
        return
    try:
        resources = db.list_directory_resources()
    except Exception:
        logger.exception("从 PostgreSQL 同步资源目录失败；保留当前 data.json。")
        return

    changed = False
    synced_count = 0
    removed_count = 0
    reserved_ids = {
        str(group.get("id"))
        for group in DATA["groups"]
        if group.get("id") not in (None, "")
    }
    database_ids = {
        str(item.get("directory_id"))
        for item in resources
        if item.get("directory_id") not in (None, "")
    }
    numeric_ids = [
        int(value)
        for value in reserved_ids | database_ids
        if value.isdigit()
    ]
    next_id = max(numeric_ids or [0]) + 1

    for item in resources:
        link = str(item.get("link") or "").strip()
        directory_id = str(item.get("directory_id") or "").strip()
        status = str(item.get("status") or "").strip().lower()

        if status != "approved":
            # Only remove a DB-managed directory entry with its stable ID.
            # Static JSON entries are left untouched.
            if directory_id:
                before = len(DATA["groups"])
                DATA["groups"] = [
                    group for group in DATA["groups"]
                    if str(group.get("id")) != directory_id
                ]
                removed_count += before - len(DATA["groups"])
                changed = changed or before != len(DATA["groups"])
            continue

        if not link:
            continue
        if any(
            str(group.get("link") or "").strip().lower() == link.lower()
            for group in DATA["groups"]
        ):
            continue

        if not directory_id or directory_id in reserved_ids:
            while str(next_id) in reserved_ids or str(next_id) in database_ids:
                next_id += 1
            directory_id = str(next_id)
            next_id += 1
            db.set_resource_directory_id_by_link(link, int(directory_id))

        category = str(item.get("category") or "资源专区")
        if category not in DATA["categories"]:
            DATA["categories"].append(category)
        DATA["groups"].append({
            "id": directory_id,
            "category": category,
            "name": str(item.get("name") or "未命名资源"),
            "link": link,
            "description": str(item.get("description") or ""),
        })
        reserved_ids.add(directory_id)
        changed = True
        synced_count += 1

    if changed:
        save_data()
    logger.info(
        "PostgreSQL 目录同步完成：读取 %s 条，新增 %s 条，移除已下架/移除资源 %s 条。",
        len(resources), synced_count, removed_count,
    )


def record_name(item: dict[str, Any], index: int) -> str:
    return str(item.get("name") or item.get("名称") or f"第{index}项")


def record_text(item: dict[str, Any]) -> str:
    lines = []
    for key, label in (("category", "分类"), ("description", "介绍"), ("link", "链接")):
        value = item.get(key)
        if value:
            lines.append(f"{label}：{value}")
    known = {"id", "directory_id", "name", "名称", "description", "介绍", "link", "链接", "category"}
    for key, value in item.items():
        if key not in known and value not in (None, ""):
            lines.append(f"{key}：{value}")
    return "\n".join(lines) or "暂无详细信息"


def split_message(message: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    chunks, current = [], ""
    for line in message.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current)
            current = line
        else:
            current += line
    if current:
        chunks.append(current)
    return chunks or [message[:limit]]


async def reply_long_text(update: Update, message: str) -> None:
    if update.effective_message:
        for part in split_message(message):
            await update.effective_message.reply_text(part)


PUBLIC_RESOURCE_CATEGORY_MAP = {
    "官方频道": "官方频道",
    "新闻资讯": "新闻资讯",
    "学习教育": "学习教育",
    "游戏娱乐": "游戏娱乐",
    "购物优惠": "购物优惠",
    "优惠福利": "购物优惠",
    "实用工具": "实用工具",
    "海外生活": "海外生活",
    "活动专区": "活动专区",
}


def public_resource_home_category(item: dict[str, Any]) -> str | None:
    return PUBLIC_RESOURCE_CATEGORY_MAP.get(str(item.get("category") or "").strip())


def home_keyboard(
    admin: bool = False,
    public_catalog: list[dict[str, Any]] | None = None,
) -> InlineKeyboardMarkup:
    # Show exactly the 14 requested shortcuts; keep category indices tied to DATA.
    preferred_order = [
        "官方频道", "交流群", "新闻资讯", "学习教育", "商务合作",
        "游戏娱乐", "影视音乐", "购物优惠", "实用工具", "海外生活",
        "交友社区", "活动专区", "资源专区", "客服专区",
    ]
    category_icons = {
        "官方频道": "📢", "交流群": "👥", "新闻资讯": "📰",
        "学习教育": "📚", "商务合作": "🤝", "游戏娱乐": "🎮",
        "影视音乐": "🎬", "购物优惠": "🛍", "实用工具": "🛠",
        "海外生活": "🌏", "交友社区": "💬", "活动专区": "🎁",
        "资源专区": "📂", "客服专区": "🎧",
    }
    categories = DATA["categories"]
    ordered = [name for name in preferred_order if name in categories]
    catalog = public_catalog or []
    rows = []
    for start in range(0, len(ordered), 2):
        row = []
        for name in ordered[start:start + 2]:
            index = categories.index(name)
            legacy_count = sum(1 for g in DATA["groups"] if g.get("category") == name)
            public_count = sum(1 for item in catalog if public_resource_home_category(item) == name)
            count = legacy_count + public_count
            icon = category_icons.get(name, "📁")
            row.append(InlineKeyboardButton(
                f"{icon} {name}（{count}）",
                callback_data=f"cat|{index}",
            ))
        rows.append(row)
    rows.append([InlineKeyboardButton("🧭 场景 / 地区资源导航", callback_data="dir|home")])
    rows.append([
        InlineKeyboardButton("🔎 搜索方法", callback_data="searchhelp"),
        InlineKeyboardButton("❓ 使用帮助", callback_data="help"),
    ])
    rows.append([InlineKeyboardButton("📨 提交资源（审核后收录）", callback_data="resource_submit")])
    rows.append([
        InlineKeyboardButton("🏪 商家入驻 / 广告推广", callback_data="advertise_start"),
        InlineKeyboardButton("📦 我的订单", callback_data="my_orders"),
    ])
    featured = [g for g in DATA["groups"] if str(g.get("id")) in {str(x) for x in DATA.get("featured_ids", [])}][:3]
    if featured:
        rows.append([InlineKeyboardButton("⭐ 首页热门推荐", callback_data="featured_list")])
        for item in featured:
            link = str(item.get("link") or "").strip()
            label = f"⭐ {record_name(item, 0)[:40]}"
            if is_valid_link(link):
                rows.append([InlineKeyboardButton(label, callback_data=f"open|{item.get('id', '')}")])
            else:
                rows.append([InlineKeyboardButton(label, callback_data=f"info|{item.get('id','')}")])
    try:
        popular_rows = db.list_daily_popular_resources(limit=1000) if os.getenv("DATABASE_URL", "").strip() else []
        popular = [
            (row, find_directory_resource(str(row.get("directory_id") or "")))
            for row in popular_rows
        ]
        popular = [(row, group) for row, group in popular if group and is_valid_link(str(group.get("link") or "").strip())][:3]
        if popular:
            rows.append([InlineKeyboardButton("🔥 今日点击热度榜 TOP 3", callback_data="popular_list")])
            for stat, group in popular:
                rows.append([InlineKeyboardButton(
                    f"🔥 {record_name(group, 0)[:32]} · {stat['clicks']}",
                    callback_data=f"open|{group.get('id', '')}",
                )])
    except Exception:
        logger.exception("首页读取热门点击排行失败；继续显示基础导航。")
    if admin:
        rows.append([InlineKeyboardButton("🛠 管理员快捷指令", callback_data="admin_tools")])
    return InlineKeyboardMarkup(rows)


def category_keyboard(category: str, public_catalog: list[dict[str, Any]] | None = None) -> InlineKeyboardMarkup:
    # Only valid, currently published directory entries are shown.
    groups = [
        g for g in DATA["groups"]
        if g.get("category") == category
        and is_valid_link(str(g.get("link") or "").strip())
    ]
    try:
        daily_rows = db.list_daily_popular_resources(limit=1000) if os.getenv("DATABASE_URL", "").strip() else []
        daily_counts = {str(item["directory_id"]): int(item["clicks"]) for item in daily_rows}
        groups.sort(key=lambda item: daily_counts.get(str(item.get("id")), 0), reverse=True)
    except Exception:
        logger.exception("读取分类每日热度失败；按原目录顺序显示。")
    rows = []
    buttons = []
    for group in groups[:GROUPS_PER_PAGE]:
        name = record_name(group, 0)
        buttons.append(InlineKeyboardButton(
            f"🔥 {name[:45]}",
            callback_data=f"open|{group.get('id', '')}",
        ))
    for item in (public_catalog or []):
        if public_resource_home_category(item) == category:
            name = str(item.get("name") or "未命名资源")[:45]
            buttons.append(InlineKeyboardButton(
                f"📌 {name}",
                callback_data=resource_callback_data(item["candidate_id"]),
            ))
    for start in range(0, len(buttons), 2):
        rows.append(buttons[start:start + 2])
    rows.append([InlineKeyboardButton("⬅️ 返回目录首页", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def is_valid_link(link: str) -> bool:
    try:
        parsed = urlsplit(link)
        return parsed.scheme in ("https", "http") and bool(parsed.netloc)
    except ValueError:
        return False


async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False) -> None:
    text = (
        "🐺 搜搜｜综合导航中心\n\n"
        "欢迎来到搜搜综合导航平台！\n"
        "这里汇集频道、交流群与实用资源，方便你快速查找。\n\n"
        "📂 点击下方分类浏览资源\n"
        "🔎 也可以直接发送关键词，快速搜索索引内容。\n"
        "🏪 商家可通过「商家入驻 / 广告推广」提交推广申请。"
    )
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=home_keyboard(admin=is_admin(update), public_catalog=get_public_resource_catalog(context)))
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=home_keyboard(admin=is_admin(update), public_catalog=get_public_resource_catalog(context)))


GROUP_RULES_TEXT = (
    "📜 搜搜｜TG索引交流群群规\n\n"
    "欢迎加入搜搜交流社区。为保持群内信息清晰、安全、有序，请大家共同遵守以下规则：\n\n"
    "一、友好交流\n"
    "尊重每位成员，理性讨论；禁止辱骂、人身攻击、骚扰、歧视及恶意挑衅。\n\n"
    "二、禁止刷屏与干扰\n"
    "禁止连续发送无意义内容、重复消息、恶意艾特、刷表情或其他影响正常交流的行为。\n\n"
    "三、广告与推广管理\n"
    "未经管理员许可，不得发布广告、推广链接、邀请链接、开户链接或私下拉人信息。商家合作请通过机器人「商家入驻 / 广告推广」入口提交申请。\n\n"
    "四、反诈骗与账号安全\n"
    "禁止冒充管理员、客服或官方人员，禁止诱导转账、虚假承诺及任何诈骗行为。任何人索要验证码、密码、助记词或要求远程控制设备，都请提高警惕并向管理员举报。\n\n"
    "五、隐私与链接安全\n"
    "未经本人同意，不得公开他人个人资料、聊天记录或联系方式。打开陌生链接前请先核实来源，不要随意下载不明文件。\n\n"
    "六、内容合规\n"
    "禁止违法违规、侵权、色情骚扰、恶意引战及违反 Telegram 平台规则的内容。\n\n"
    "七、管理与反馈\n"
    "管理员可根据情况提醒、删除违规内容、警告、禁言或移出违规成员。对可疑账号或消息，请及时联系管理员处理。\n\n"
    "🔎 资源导航：发送 /start 打开搜搜导航菜单。\n"
    "📖 查看群规：发送 /rules。\n"
    "📢 重要通知：请留意群内置顶消息。\n\n"
    "感谢理解与配合，祝大家交流愉快！"
)


async def show_group_rules(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(GROUP_RULES_TEXT, disable_web_page_preview=True)


async def pin_group_rules(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Publish and pin the official group rules when invoked by the superadmin in a group."""
    if not await require_admin(update):
        return
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在「搜搜｜官方交流群」群内发送 /pinrules。")
        return
    try:
        rules_message = await context.bot.send_message(
            chat_id=chat.id,
            text=GROUP_RULES_TEXT,
            disable_web_page_preview=True,
        )
        await context.bot.pin_chat_message(
            chat_id=chat.id,
            message_id=rules_message.message_id,
            disable_notification=True,
        )
        await message.reply_text("✅ 群规已发布并置顶。新成员可发送 /rules 随时查看。")
        logger.info("管理员在群组 %s 发布并置顶群规。", chat.id)
    except Exception:
        logger.exception("发布或置顶群规失败：chat_id=%s", chat.id)
        await message.reply_text(
            "❌ 群规发布或置顶失败。请确认机器人是群管理员，并拥有「置顶消息」权限。"
        )


async def announce_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Publish and pin a group announcement; superadmin only."""
    if not await require_admin(update):
        return
    message = update.effective_message
    chat = update.effective_chat
    announcement = " ".join(context.args).strip()
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在官方群内发送 /announce 公告内容。")
        return
    if not announcement:
        await message.reply_text("用法：/announce 公告内容\n示例：/announce 📢 本周六晚进行系统维护，请提前安排使用。")
        return
    if len(announcement) > 4000:
        await message.reply_text("公告内容过长，请控制在 4000 个字符以内。")
        return
    try:
        posted = await context.bot.send_message(
            chat_id=chat.id,
            text="📢 搜搜｜官方群公告\n\n" + announcement,
            disable_web_page_preview=True,
        )
        # Persist ownership so edit/delete can only target announcements created
        # by this bot through this command, not arbitrary group messages.
        db.record_group_announcement(
            chat_id=chat.id, actor_user_id=update.effective_user.id,
            message_id=posted.message_id,
        )
        await context.bot.pin_chat_message(
            chat_id=chat.id,
            message_id=posted.message_id,
            disable_notification=True,
        )
        await message.reply_text(
            f"✅ 公告已发布并置顶。\n公告消息ID：{posted.message_id}\n"
            f"修改：/announce_edit {posted.message_id}|新公告内容\n"
            f"删除：/announce_delete {posted.message_id}"
        )
        logger.info("超级管理员发布并置顶群公告：chat_id=%s message_id=%s", chat.id, posted.message_id)
    except Exception:
        logger.exception("发布群公告失败：chat_id=%s", chat.id)
        await message.reply_text("❌ 公告发布或置顶失败，请检查机器人是否拥有发送消息和置顶消息权限。")


async def edit_group_announcement(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Edit a previously published bot announcement."""
    if not await require_admin(update):
        return
    message = update.effective_message
    chat = update.effective_chat
    raw = " ".join(context.args).strip()
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在官方群内使用此命令。")
        return
    configured_group_id = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured_group_id and str(chat.id) != configured_group_id:
        await message.reply_text("⛔ 公告管理仅允许在指定官方群中使用。")
        return
    if "|" not in raw:
        await message.reply_text("用法：/announce_edit 消息ID|新公告内容")
        return
    message_id_text, new_text = raw.split("|", 1)
    new_text = new_text.strip()
    try:
        message_id = int(message_id_text.strip())
    except ValueError:
        await message.reply_text("消息ID必须是数字。")
        return
    if not new_text or len(new_text) > 4000:
        await message.reply_text("新公告内容不能为空，且不能超过 4000 个字符。")
        return
    try:
        owned = db.is_group_announcement(chat_id=chat.id, message_id=message_id)
    except Exception:
        logger.exception("验证公告归属失败：chat_id=%s message_id=%s", chat.id, message_id)
        await message.reply_text("❌ 暂时无法验证公告归属，请检查 PostgreSQL。")
        return
    if not owned:
        await message.reply_text("⛔ 只能修改机器人通过 /announce 发布的公告。")
        return
    try:
        await context.bot.edit_message_text(
            chat_id=chat.id,
            message_id=message_id,
            text="📢 搜搜｜官方群公告\n\n" + new_text,
            disable_web_page_preview=True,
        )
        await message.reply_text("✅ 公告内容已更新；如果原公告仍处于置顶状态，置顶会保留。")
        logger.info("超级管理员修改群公告：chat_id=%s message_id=%s", chat.id, message_id)
    except Exception:
        logger.exception("修改群公告失败：chat_id=%s message_id=%s", chat.id, message_id)
        await message.reply_text("❌ 修改失败。请确认消息ID正确，且该消息由机器人发布并仍可编辑。")


async def delete_group_announcement(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Delete a previously published announcement and its pin."""
    if not await require_admin(update):
        return
    message = update.effective_message
    chat = update.effective_chat
    raw = " ".join(context.args).strip()
    if not message or not chat or chat.type not in ("group", "supergroup"):
        if message:
            await message.reply_text("请在官方群内使用此命令。")
        return
    configured_group_id = os.getenv("INDEX_GROUP_ID", "").strip()
    if configured_group_id and str(chat.id) != configured_group_id:
        await message.reply_text("⛔ 公告管理仅允许在指定官方群中使用。")
        return
    try:
        message_id = int(raw)
    except ValueError:
        await message.reply_text("用法：/announce_delete 消息ID")
        return
    try:
        owned = db.is_group_announcement(chat_id=chat.id, message_id=message_id)
    except Exception:
        logger.exception("验证公告归属失败：chat_id=%s message_id=%s", chat.id, message_id)
        await message.reply_text("❌ 暂时无法验证公告归属，请检查 PostgreSQL。")
        return
    if not owned:
        await message.reply_text("⛔ 只能删除机器人通过 /announce 发布的公告。")
        return
    try:
        try:
            await context.bot.unpin_chat_message(chat_id=chat.id, message_id=message_id)
        except BadRequest as exc:
            if "not pinned" not in str(exc).lower():
                logger.info("公告可能未置顶，继续尝试删除：%s", exc)
        await context.bot.delete_message(chat_id=chat.id, message_id=message_id)
        await message.reply_text("✅ 公告已删除；其他置顶消息不会受到影响。")
        logger.info("超级管理员删除群公告：chat_id=%s message_id=%s", chat.id, message_id)
    except Exception:
        logger.exception("删除群公告失败：chat_id=%s message_id=%s", chat.id, message_id)
        await message.reply_text("❌ 删除失败。请确认消息ID正确，且机器人有删除消息权限。")


async def welcome_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Record new human members and welcome them using persisted group settings."""
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat or chat.type not in ("group", "supergroup"):
        return
    new_members = message.new_chat_members or []
    human_members = [member for member in new_members if not member.is_bot]
    for member in human_members:
        try:
            db.record_group_member_join(
                chat_id=chat.id,
                member_user_id=member.id,
                username=getattr(member, "username", None),
                first_name=getattr(member, "first_name", None),
            )
        except Exception:
            logger.exception(
                "记录新成员加入失败：chat_id=%s user_id=%s", chat.id, member.id
            )
    if not human_members:
        return

    # Newcomer verification is a security control, not a welcome-message
    # preference. Run it regardless of the welcome toggle or welcome-settings
    # database availability, so disabling greetings cannot bypass verification.
    for member in human_members:
        await gv.verify_new_member(message, chat, member, context.bot)

    try:
        settings = db.get_group_welcome_settings(chat.id)
    except Exception:
        logger.exception("读取群欢迎设置失败，已完成新人验证流程；跳过欢迎消息：chat_id=%s", chat.id)
        return
    if not settings.get("enabled", True):
        return
    for member in human_members:
        display_name = (member.full_name or "新朋友").strip()
        welcome_text = gm.build_welcome_message(settings, display_name)
        try:
            await message.reply_text(welcome_text, disable_web_page_preview=True)
        except Exception:
            logger.exception("发送群欢迎消息失败：chat_id=%s user_id=%s", chat.id, member.id)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_home(update, context)


async def index_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_home(update, context)


async def chatid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show current chat ID and chat type for safe group configuration."""
    del context
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    await message.reply_text(
        f"📍 当前聊天信息\nChat ID：{chat.id}\n类型：{chat.type}\n名称：{chat.title or '私聊'}"
    )


async def myid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message and update.effective_user:
        await update.effective_message.reply_text(
            f"你的 Telegram 用户 ID：{update.effective_user.id}\n"
            "如需设置为唯一超级管理员，请把这个数字填入 Render 的 ADMIN_USER_ID。"
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(
            "📖 索引机器人使用帮助\n\n"
            "• /start 或 /index：打开分类目录\n"
            "• /list：查看全部索引\n"
            "• /search 关键词：搜索群组\n"
            "• 直接发送关键词：快速搜索\n"
            "• 点击分类按钮：查看分类内的群组\n"
            "• /faq：查看常见问题\n"
        "• 管理员可使用 /channel 检查频道连接"
        )


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    groups = DATA["groups"]
    if not groups:
        await update.effective_message.reply_text("目前索引数据为空。")
        return
    lines = [f"📚 全部索引（共 {len(groups)} 条）：", ""]
    for index, item in enumerate(groups, start=1):
        lines.extend([f"{index}. {record_name(item, index)}", record_text(item), ""])
    await reply_long_text(update, "\n".join(lines))


async def search_keyword(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    keyword = " ".join(context.args or []).strip()
    if not keyword and update.effective_message.text:
        keyword = update.effective_message.text.strip()
    if not keyword:
        await update.effective_message.reply_text("请发送要搜索的关键词。")
        return
    matches = []
    for index, item in enumerate(DATA["groups"], start=1):
        name = record_name(item, index)
        details = record_text(item)
        if keyword.casefold() in f"{name}\n{details}".casefold():
            matches.append((name, details))
    if not matches:
        await update.effective_message.reply_text(
            f"没有找到与「{keyword}」相关的内容。\n请尝试其他关键词，或发送 /index 查看目录。"
        )
        return
    lines = [f"🔎 关键词「{keyword}」搜索结果（{len(matches)} 条）：", ""]
    for index, (name, details) in enumerate(matches[:SEARCH_LIMIT], start=1):
        lines.extend([f"【{index}】{name}", details, ""])
    if len(matches) > SEARCH_LIMIT:
        lines.append(f"还有 {len(matches) - SEARCH_LIMIT} 条结果未显示，请使用更具体的关键词。")
    await reply_long_text(update, "\n".join(lines))


RESOURCE_REPORT_REASONS = {
    "broken_link": "链接失效 / 无法访问",
    "scam": "诈骗 / 诱导转账",
    "fake": "虚假信息 / 冒充他人",
    "spam": "垃圾广告 / 恶意刷屏",
    "illegal": "违法违规内容",
    "other": "其他问题",
}


async def handle_resource_feedback_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Consume optional feedback/report details without interfering with other forms."""
    message = update.effective_message
    user = update.effective_user
    if not message or not message.text or not user:
        return False
    value = message.text.strip()
    skip = value.lower() in {"跳过", "无", "不需要", "skip", "none"}
    feedback_state = context.user_data.get("resource_feedback_comment")
    if feedback_state:
        comment = "" if skip else value
        if len(comment) > 500:
            await message.reply_text("评价内容最多500字，请精简后重新发送，或发送「跳过」。")
            return True
        try:
            if not skip:
                db.update_resource_feedback_comment(
                    feedback_state["directory_id"], user.id, comment
                )
            context.user_data.pop("resource_feedback_comment", None)
            await message.reply_text("✅ 感谢你的评价！你的评分和意见已保存。")
        except Exception:
            logger.exception("保存资源评价内容失败")
            await message.reply_text("❌ 评价内容保存失败；你的星级评分已先行保存，请稍后再试。")
        return True
    report_state = context.user_data.get("resource_report_details")
    if report_state:
        details = "" if skip else value
        if len(details) > 1000:
            await message.reply_text("补充说明最多1000字，请精简后重新发送，或发送「跳过」。")
            return True
        try:
            db.update_resource_report_details(
                report_state["report_id"], user.id, details
            )
            context.user_data.pop("resource_report_details", None)
            await message.reply_text(
                f"✅ 举报已提交，编号：#{report_state['report_id']}。"
                "管理员核查后会处理，感谢你帮助维护资源质量。"
            )
        except Exception:
            logger.exception("保存资源举报补充说明失败")
            await message.reply_text("❌ 补充说明保存失败；举报记录已提交，请稍后联系管理员。")
        return True
    return False


async def reports_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    status = context.args[0].lower() if context.args else "pending"
    labels = {
        "pending": "待处理", "in_review": "处理中",
        "resolved": "已处理", "dismissed": "不成立", "all": "全部",
    }
    if status not in labels:
        await update.effective_message.reply_text(
            "用法：/reports [pending|in_review|resolved|dismissed|all]"
        )
        return
    try:
        rows = db.list_resource_reports(status=status, limit=30)
        if not rows:
            await update.effective_message.reply_text(f"📭 当前没有「{labels[status]}」举报。")
            return
        lines = [f"🚩 资源举报列表｜{labels[status]}（最多30条）", ""]
        for item in rows:
            group = find_directory_resource(str(item["directory_id"]))
            name = record_name(group, 0) if group else f"资源编号 {item['directory_id']}（当前不在目录）"
            reason = RESOURCE_REPORT_REASONS.get(item["reason_code"], item["reason_code"])
            created = item["created_at"].strftime("%Y-%m-%d %H:%M") if hasattr(item["created_at"], "strftime") else str(item["created_at"])
            lines.append(
                f"举报 #{item['id']}｜{item['status']}\n"
                f"资源：{name}（编号 {item['directory_id']}）\n"
                f"原因：{reason}｜提交者：{item['reporter_user_id']}\n"
                f"时间：{created}\n详情：/reportdetail {item['id']}\n"
            )
        await reply_long_text(update, "\n".join(lines))
    except Exception:
        logger.exception("读取资源举报列表失败")
        await update.effective_message.reply_text("❌ 读取举报失败，请检查 PostgreSQL 和 Render Logs。")


async def report_detail_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/reportdetail 举报编号")
        return
    try:
        item = db.get_resource_report(int(context.args[0]))
        if not item:
            await update.effective_message.reply_text("没有找到这条举报记录。")
            return
        group = find_directory_resource(str(item["directory_id"]))
        name = record_name(group, 0) if group else "资源当前不在公开目录"
        link = str(group.get("link") or "") if group else ""
        reason = RESOURCE_REPORT_REASONS.get(item["reason_code"], item["reason_code"])
        await update.effective_message.reply_text(
            f"🚩 举报详情 #{item['id']}\n\n"
            f"资源：{name}\n资源编号：{item['directory_id']}\n"
            f"链接：{link or '暂无'}\n举报原因：{reason}\n"
            f"补充说明：{item['details'] or '未填写'}\n"
            f"举报用户：{item['reporter_user_id']}\n状态：{item['status']}\n"
            f"处理管理员：{item['reviewed_by'] or '尚未处理'}\n"
            f"处理备注：{item['review_note'] or '暂无'}\n\n"
            f"处理命令：/reportresolve {item['id']} resolved 处理说明\n"
            f"驳回命令：/reportresolve {item['id']} dismissed 驳回原因\n"
            f"标记处理中：/reportresolve {item['id']} in_review 正在核查"
        )
    except Exception:
        logger.exception("读取举报详情失败")
        await update.effective_message.reply_text("❌ 读取举报详情失败，请稍后重试。")


async def report_resolve_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if len(context.args) < 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/reportresolve 举报编号 resolved|dismissed|in_review 处理说明"
        )
        return
    report_id = int(context.args[0])
    status = context.args[1].lower()
    note = " ".join(context.args[2:]).strip()
    if status not in {"resolved", "dismissed", "in_review"}:
        await update.effective_message.reply_text("状态只能是 resolved、dismissed 或 in_review。")
        return
    try:
        result = db.resolve_resource_report(
            report_id, update.effective_user.id, status, note
        )
        if not result:
            await update.effective_message.reply_text(
                "未更新：举报不存在，或已被处理。请使用 /reportdetail 查看最新状态。"
            )
            return
        labels = {"resolved": "已处理", "dismissed": "不成立", "in_review": "处理中"}
        await update.effective_message.reply_text(
            f"✅ 举报 #{report_id} 已更新为「{labels[status]}」。\n"
            f"处理备注：{note or '无'}\n管理员操作已写入审计日志。"
        )
        if status in {"resolved", "dismissed"}:
            try:
                await context.bot.send_message(
                    chat_id=int(result["reporter_user_id"]),
                    text=f"你提交的资源举报 #{report_id} 已有处理结果：{labels[status]}。"
                         + (f"\n管理员备注：{note}" if note else ""),
                )
            except Exception:
                logger.info("举报结果通知未能发送给用户：report_id=%s", report_id)
    except Exception:
        logger.exception("处理资源举报失败")
        await update.effective_message.reply_text("❌ 举报处理失败，请检查数据库和 Render Logs。")


async def resource_feedback_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    resource_id = context.args[0] if context.args else None
    if resource_id is not None and not resource_id.isdigit():
        await update.effective_message.reply_text("用法：/resourcefeedback [资源编号]")
        return
    try:
        if resource_id:
            group = find_directory_resource(resource_id)
            name = record_name(group, 0) if group else f"资源编号 {resource_id}（当前不在目录）"
            rows = db.list_resource_feedback(directory_id=resource_id, limit=30)
            if not rows:
                await update.effective_message.reply_text(f"资源「{name}」目前还没有用户评分。")
                return
            average = sum(int(item["rating"]) for item in rows) / len(rows)
            lines = [f"⭐ 资源评价｜{name}（编号 {resource_id}）",
                     f"当前显示 {len(rows)} 条，显示记录平均分 {average:.2f}/5", ""]
        else:
            summaries = db.list_resource_feedback_summary(limit=30)
            if not summaries:
                await update.effective_message.reply_text("目前还没有用户评分记录。")
                return
            lines = ["⭐ 资源评分排行（最多30项）", ""]
            for index, item in enumerate(summaries, start=1):
                group = find_directory_resource(str(item["directory_id"]))
                name = record_name(group, 0) if group else f"资源编号 {item['directory_id']}"
                lines.append(
                    f"{index}. {name}｜{item['average_rating']}/5｜"
                    f"{item['rating_count']}条评价｜低分 {item['low_ratings']}条"
                )
            lines.extend(["", "查看单项评价：/resourcefeedback 资源编号"])
            await reply_long_text(update, "\n".join(lines))
            return
        for item in rows:
            created = item["updated_at"].strftime("%Y-%m-%d %H:%M") if hasattr(item["updated_at"], "strftime") else str(item["updated_at"])
            lines.append(
                f"{'⭐' * int(item['rating'])}（{item['rating']}/5）｜用户 {item['telegram_user_id']}\n"
                f"评价：{item['comment'] or '未填写文字评价'}\n更新时间：{created}\n"
            )
        await reply_long_text(update, "\n".join(lines))
    except Exception:
        logger.exception("读取资源评价列表失败")
        await update.effective_message.reply_text("❌ 读取资源评价失败，请检查 PostgreSQL 和 Render Logs。")


async def feedback_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    try:
        stats = db.resource_feedback_stats()
        await update.effective_message.reply_text(
            "📊 资源反馈与举报统计（仅管理员可见）\n\n"
            f"累计评分数：{stats['total_feedback']}\n"
            f"近7天新增评分：{stats['feedback_7d']}\n"
            f"平均星级：{stats['average_rating']} / 5\n\n"
            f"累计举报：{stats['total_reports']}\n"
            f"待处理：{stats['pending_reports']}\n"
            f"处理中：{stats['in_review_reports']}\n"
            f"已处理：{stats['resolved_reports']}\n"
            f"不成立：{stats['dismissed_reports']}\n\n"
            "提示：用户评分仅反映体验反馈，不等同于安全认证。"
        )
    except Exception:
        logger.exception("读取资源反馈统计失败")
        await update.effective_message.reply_text("❌ 统计失败，请检查 PostgreSQL 和 Render Logs。")




def load_checked_in_public_resource_catalog() -> list[dict[str, Any]]:
    """Build the public directory only from the checked-in research and explicit approval ledger."""
    research_file = RESOURCE_RESEARCH_FILE
    approval_file = Path(__file__).resolve().parent / "resource_approvals.json"
    try:
        research = json.loads(research_file.read_text(encoding="utf-8"))
        manifest = json.loads(approval_file.read_text(encoding="utf-8"))
        approvals = manifest.get("approvals", {})
        if not isinstance(approvals, dict):
            raise ValueError("resource_approvals.json approvals must be an object")
        catalog = build_public_catalog(research, approvals)
        errors = validate_public_catalog(catalog)
        if errors:
            raise ValueError("public catalog validation failed: " + "; ".join(errors))
        logger.info("已加载经明确批准的公开资源：%s 条。", len(catalog))
        return catalog
    except (OSError, json.JSONDecodeError, ValueError):
        logger.exception("读取或构建公开资源目录失败；本次保持空目录，不影响原有目录和数据库。")
        return []

def get_public_resource_catalog(context: ContextTypes.DEFAULT_TYPE) -> list[dict[str, Any]]:
    """Read only an explicitly injected, validated public catalog; default is empty."""
    catalog = context.bot_data.get("public_resource_catalog", [])
    if not isinstance(catalog, list):
        return []
    try:
        if validate_public_catalog(catalog):
            return []
    except Exception:
        logger.exception("新版资源目录校验失败；本次不显示研究资源。")
        return []
    return [] if not catalog else catalog


async def directory_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    action = parse_directory_callback(query.data)
    if not action:
        await query.answer("导航选项无效，请返回重新选择。", show_alert=True)
        return
    await query.answer()
    catalog = get_public_resource_catalog(context)

    if action.get("action") == "home":
        await query.edit_message_text(
            "🧭 资源导航\n\n请选择查找方式：",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🎯 按使用场景", callback_data="dir|scenarios")],
                [InlineKeyboardButton("🌏 按国家 / 地区", callback_data="dir|regions")],
                [InlineKeyboardButton("📂 按资源分类", callback_data="dir|categories")],
                [InlineKeyboardButton("⬅️ 返回原目录", callback_data="home")],
            ]),
        )
        return

    if action.get("action") in {"scenarios", "regions", "categories"}:
        kind, entries, title = {
            "scenarios": ("scenario", SCENARIO_FILTERS, "🎯 选择使用场景"),
            "regions": ("region", REGION_FILTERS, "🌏 选择国家 / 地区"),
            "categories": ("category", CATEGORY_FILTERS, "📂 选择资源分类"),
        }[action["action"]]
        rows = []
        for row in build_filter_menu(kind, entries):
            rows.append([InlineKeyboardButton(label, callback_data=data) for label, data in row])
        rows.append([InlineKeyboardButton("⬅️ 返回导航", callback_data="dir|home")])
        await query.edit_message_text(
            f"{title}\n\n当前可浏览 {len(catalog)} 条已配置的公开资源。",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if action.get("kind"):
        kind, key, page = action["kind"], action["key"], action["page"]
        filter_key = key
        if kind == "category":
            key = CATEGORY_KEY_TO_LABEL.get(key, "")
            if not key:
                await query.edit_message_text("分类已更新，请重新选择。", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("返回导航", callback_data="dir|home")]]))
                return
        matches = filter_resources(catalog, kind, key)
        page_data = paginate(matches, page)
        rows = []
        for item in page_data["items"]:
            name = str(item.get("name") or "未命名资源")[:48]
            rows.append([InlineKeyboardButton(f"🔗 {name}", callback_data=resource_callback_data(item["candidate_id"]))])
        nav = []
        if page_data["has_previous"]:
            nav.append(InlineKeyboardButton("⬅️ 上一页", callback_data=directory_callback_data(kind, filter_key, page_data["page"] - 1)))
        if page_data["has_next"]:
            nav.append(InlineKeyboardButton("下一页 ➡️", callback_data=directory_callback_data(kind, filter_key, page_data["page"] + 1)))
        if nav:
            rows.append(nav)
        rows.append([InlineKeyboardButton("⬅️ 返回导航", callback_data="dir|home")])
        if not matches:
            body = f"目前「{key}」没有已配置的公开资源。\n研究候选资源不会自动公开，需完成审核和明确批准后才会显示。"
        else:
            body = f"📚 找到 {len(matches)} 条资源｜第 {page_data['page'] + 1}/{page_data['pages']} 页"
        await query.edit_message_text(body, reply_markup=InlineKeyboardMarkup(rows))
        return

    if action.get("action") == "view":
        item = next((entry for entry in catalog if entry.get("candidate_id") == action["candidate_id"]), None)
        if not item:
            await query.edit_message_text(
                "该资源当前不可见或已撤下。",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回导航", callback_data="dir|home")]]),
            )
            return
        await query.edit_message_text(
            resource_detail_text(item),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔗 打开 Telegram 资源", url=item["link"])],
                [InlineKeyboardButton("⬅️ 返回导航", callback_data="dir|home")],
            ]),
            disable_web_page_preview=True,
        )
        return

    await query.edit_message_text("导航状态无效，请重新打开目录。", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("返回导航", callback_data="dir|home")]]))


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    payload = query.data or ""
    if payload.startswith("dir|"):
        await directory_callback(update, context)
        return
    if not (
        payload.startswith(("open|", "rate|", "rateval|", "report|", "reportreason|"))
        or payload == "feedbackcancel"
    ):
        await query.answer()
    if payload.startswith("open|"):
        group_id = payload.split("|", 1)[1]
        group = find_directory_resource(group_id)
        if not group:
            await query.answer("该资源已下架或不存在。", show_alert=True)
            return
        link = str(group.get("link") or "").strip()
        if not is_valid_link(link):
            await query.answer("该资源链接暂不可用。", show_alert=True)
            return
        try:
            click_result = db.record_resource_click(
                group_id,
                record_name(group, 0),
                str(group.get("category") or "未分类"),
                query.from_user.id,
            )
            if click_result["recorded"]:
                answer_text = "已记录访问，正在为你打开资源。"
            else:
                answer_text = "你在10分钟内已访问过此资源，本次不重复计入热度。"
        except Exception:
            logger.exception("记录资源点击量失败；不影响用户打开资源。")
            answer_text = "暂时无法记录访问热度，但你仍可正常打开资源。"
        await query.answer(answer_text)
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"🔗 {record_name(group, 0)}\n点击下方按钮进入，也欢迎完成评价或反馈问题：",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("立即打开", url=link)],
                [
                    InlineKeyboardButton("⭐ 评价资源", callback_data=f"rate|{group_id}"),
                    InlineKeyboardButton("🚩 举报问题", callback_data=f"report|{group_id}"),
                ],
            ]),
        )
    elif payload.startswith("rate|"):
        parts = payload.split("|")
        if len(parts) != 2 or not parts[1].isdigit():
            await query.answer("资源编号无效。", show_alert=True)
            return
        resource_id = parts[1]
        group = find_directory_resource(resource_id)
        if not group:
            await query.answer("该资源已下架或不存在。", show_alert=True)
            return
        await query.answer()
        rows = [[InlineKeyboardButton(f"{'⭐' * score}", callback_data=f"rateval|{resource_id}|{score}")]
                for score in range(1, 6)]
        rows.append([InlineKeyboardButton("取消", callback_data="feedbackcancel")])
        await query.message.reply_text(
            f"⭐ 请为「{record_name(group, 0)}」打分（1–5星）：",
            reply_markup=InlineKeyboardMarkup(rows),
        )
    elif payload.startswith("rateval|"):
        parts = payload.split("|")
        if len(parts) != 3 or not parts[1].isdigit() or not parts[2].isdigit():
            await query.answer("评分参数无效。", show_alert=True)
            return
        resource_id, rating = parts[1], int(parts[2])
        if not 1 <= rating <= 5 or not find_directory_resource(resource_id):
            await query.answer("资源不存在或评分无效。", show_alert=True)
            return
        await query.answer()
        try:
            db.save_resource_feedback(resource_id, query.from_user.id, rating)
            context.user_data.pop("resource_report_details", None)
            context.user_data["resource_feedback_comment"] = {"directory_id": resource_id}
            await query.message.reply_text(
                f"✅ 已记录 {rating} 星评分。\n"
                "如果愿意，请补充一句使用体验（最多500字）；不想填写请发送「跳过」。\n"
                "发送 /cancel 可取消补充说明，已保存的星级评分会保留。"
            )
        except Exception:
            logger.exception("保存资源星级评分失败")
            await query.message.reply_text("❌ 评分暂时无法保存，请稍后重试。")
    elif payload.startswith("report|"):
        parts = payload.split("|")
        if len(parts) != 2 or not parts[1].isdigit() or not find_directory_resource(parts[1]):
            await query.answer("该资源不存在或已下架。", show_alert=True)
            return
        resource_id = parts[1]
        await query.answer()
        rows = [
            [InlineKeyboardButton("🔗 链接失效", callback_data=f"reportreason|{resource_id}|broken_link")],
            [InlineKeyboardButton("⚠️ 诈骗 / 诱导转账", callback_data=f"reportreason|{resource_id}|scam")],
            [InlineKeyboardButton("🎭 虚假信息 / 冒充", callback_data=f"reportreason|{resource_id}|fake")],
            [InlineKeyboardButton("📢 垃圾广告 / 刷屏", callback_data=f"reportreason|{resource_id}|spam")],
            [InlineKeyboardButton("⛔ 违法违规内容", callback_data=f"reportreason|{resource_id}|illegal")],
            [InlineKeyboardButton("其他问题", callback_data=f"reportreason|{resource_id}|other")],
            [InlineKeyboardButton("取消", callback_data="feedbackcancel")],
        ]
        await query.message.reply_text(
            "🚩 请选择举报原因。请勿提交无依据或恶意举报。",
            reply_markup=InlineKeyboardMarkup(rows),
        )
    elif payload.startswith("reportreason|"):
        parts = payload.split("|")
        if len(parts) != 3 or not parts[1].isdigit() or parts[2] not in RESOURCE_REPORT_REASONS:
            await query.answer("举报选项无效。", show_alert=True)
            return
        resource_id, reason_code = parts[1], parts[2]
        if not find_directory_resource(resource_id):
            await query.answer("该资源已下架或不存在。", show_alert=True)
            return
        await query.answer()
        try:
            report = db.create_resource_report(resource_id, query.from_user.id, reason_code)
            if report.get("duplicate"):
                await query.message.reply_text(
                    f"你已经提交过这条资源的待处理举报，编号：#{report['id']}。"
                    "管理员处理后，如仍有新问题可以再次反馈。"
                )
                return
            context.user_data.pop("resource_feedback_comment", None)
            context.user_data["resource_report_details"] = {"report_id": int(report["id"])}
            await query.message.reply_text(
                f"✅ 举报已登记，编号：#{report['id']}。\n"
                "如有截图说明或具体情况，请补充文字（最多1000字）；"
                "没有补充请发送「跳过」。\n发送 /cancel 可取消补充说明，举报记录仍会保留。"
            )
            if ADMIN_USER_ID is not None:
                try:
                    group = find_directory_resource(resource_id)
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"🚩 收到新资源举报 #{report['id']}\n"
                             f"资源：{record_name(group, 0) if group else resource_id}\n"
                             f"编号：{resource_id}\n原因：{RESOURCE_REPORT_REASONS[reason_code]}\n"
                             f"查看：/reportdetail {report['id']}",
                    )
                except Exception:
                    logger.exception("发送新举报管理员通知失败")
        except Exception:
            logger.exception("创建资源举报失败")
            await query.message.reply_text("❌ 举报提交失败，请稍后重试。")
    elif payload == "feedbackcancel":
        context.user_data.pop("resource_feedback_comment", None)
        context.user_data.pop("resource_report_details", None)
        await query.answer("已取消本次操作。")
    elif payload == "home":
        await show_home(update, context, edit=True)
    elif payload == "help":
        await query.edit_message_text(
            "📖 使用方法\n\n点击分类查看群组；点击群组按钮即可跳转。\n"
            "也可以发送关键词搜索，或使用 /search 关键词。\n\n"
            "发送 /index 返回目录首页。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回目录", callback_data="home")]]),
        )
    elif payload == "searchhelp":
        await query.edit_message_text(
            "🔎 搜索方法\n\n直接发送群名或关键词，机器人会搜索名称、分类和介绍。\n"
            "也可以使用 /search 关键词。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回目录", callback_data="home")]]),
        )
    elif payload == "resource_submit":
        await start_resource_submission(update, context)
    elif payload == "featured_list":
        featured = [g for g in DATA["groups"] if str(g.get("id")) in {str(x) for x in DATA.get("featured_ids", [])}][:3]
        if not featured:
            await query.edit_message_text("目前暂无热门推荐。", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回目录", callback_data="home")]]))
        else:
            lines = ["⭐ 首页热门推荐", ""]
            rows = []
            for item in featured:
                lines.append(f"• {record_name(item, 0)}")
                if item.get("description"):
                    lines.append(str(item["description"]))
                link = str(item.get("link") or "").strip()
                if is_valid_link(link):
                    rows.append([InlineKeyboardButton(f"🔗 {record_name(item, 0)[:40]}", callback_data=f"open|{item.get('id', '')}")])
            rows.append([InlineKeyboardButton("⬅️ 返回目录", callback_data="home")])
            await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    elif payload == "popular_list":
        try:
            popular = db.list_daily_popular_resources(limit=1000)
        except Exception:
            logger.exception("读取热门资源列表失败")
            await query.edit_message_text("暂时无法读取热门排行，请稍后再试。", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回目录", callback_data="home")]]))
            return
        lines = ["🔥 今日资源点击热度排行榜（菲律宾时间）", ""]
        rows = []
        for stat in popular:
            group = find_directory_resource(str(stat.get("directory_id") or ""))
            if not group or not is_valid_link(str(group.get("link") or "").strip()):
                continue
            lines.append(f"{len(rows) + 1}. {record_name(group, 0)}｜{stat['clicks']} 次")
            rows.append([InlineKeyboardButton(
                f"打开：{record_name(group, 0)[:35]}",
                callback_data=f"open|{group.get('id', '')}",
            )])
            if len(rows) >= 20:
                break
        if not rows:
            lines.append("目前暂无有效的热门资源记录。")
        rows.append([InlineKeyboardButton("⬅️ 返回目录", callback_data="home")])
        await query.edit_message_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(rows))
    elif payload == "admin_tools":
        if not is_admin(update):
            await query.answer("仅超级管理员可使用。", show_alert=True)
            return
        await query.edit_message_text(
            "🛠 管理员快捷指令目录\n\n"
            "📂 索引管理\n"
            "/addcategory 分类名称 — 新增分类\n"
            "/delcategory 分类名称 — 删除空分类\n"
            "/addgroup 分类|名称|链接|介绍 — 添加索引\n"
            "/editgroup 编号|分类|名称|链接|介绍 — 修改索引\n"
            "/delgroup 编号 — 删除索引\n"
            "/editresource 编号|分类|名称|链接|介绍 — 编辑已提交资源\n"
            "/unpublishresource 编号 — 下架资源\n"
            "/publishresource 编号 — 重新上架资源\n"
            "/delresource 编号 — 永久删除资源\n"
            "/groups — 查看全部索引\n"
            "/setfeatured 编号 — 设置首页热门推荐（最多3条）\n"
            "/unfeature 编号 — 取消首页热门推荐\n"
            "/featured — 查看当前热门推荐\n"
            "/topresources — 查看今日点击 TOP20\n"
            "/topresourcesall — 查看累计点击 TOP20\n"
            "/pendingresources — 待审核资源\n"
            "/reports — 查看待处理举报\n"
            "/reportdetail 编号 — 查看举报详情\n"
            "/reportresolve 编号 状态 备注 — 处理举报\n"
            "/feedbackstats — 反馈统计\n"
            "/resourcefeedback [资源编号] — 查看评分排行或单项评价\n"
            "/approveresource 编号 — 通过资源申请\n"
            "/rejectresource 编号 原因 — 拒绝资源申请\n\n"
            "📢 频道管理\n"
            "/channel — 检查频道权限\n"
            "/post 内容 — 发布频道消息\n"
            "/delete_post 消息ID — 删除频道消息\n\n"
            "💼 商家与订单\n"
            "/orders — 待审核订单\n"
            "/allorders — 查看全部真实订单（排除测试订单）\n"
            "/bizstats — 经营统计\n"
            "/order 编号 — 查看订单\n"
            "/cancel_order 编号 原因 — 取消待付款订单\n"
            "/renew 编号 — 创建续费订单\n\n"
            "🧪 系统测试\n"
            "/test_reminder — 模拟提醒\n"
            "/create_reminder_test — 创建真实定时提醒测试\n"
            "/cleanup_reminder_test — 清理提醒测试记录\n"
            "/test_expiry — 测试自动下架\n\n"
            "点击 Telegram 输入框旁的 / 菜单，也可以快速选择命令。",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ 返回目录", callback_data="home")]]),
        )
    elif payload.startswith("cat|"):
        try:
            index = int(payload.split("|", 1)[1])
            category = DATA["categories"][index]
        except (ValueError, IndexError):
            await query.edit_message_text("这个分类已更新，请返回首页重新选择。", reply_markup=home_keyboard(admin=is_admin(update)))
            return
        groups = [
            g for g in DATA["groups"]
            if g.get("category") == category and is_valid_link(str(g.get("link") or "").strip())
        ]
        public_catalog = get_public_resource_catalog(context)
        public_items = [item for item in public_catalog if public_resource_home_category(item) == category]
        total = len(groups) + len(public_items)
        body = f"📁 {category}\n\n共找到 {total} 个有效资源。\n点击下方按钮查看资源详情或直接打开："
        await query.edit_message_text(body, reply_markup=category_keyboard(category, public_catalog))
    elif payload.startswith("info|"):
        group_id = payload.split("|", 1)[1]
        group = next((g for g in DATA["groups"] if str(g.get("id")) == group_id), None)
        if not group:
            await query.edit_message_text("该群组记录已不存在。", reply_markup=home_keyboard())
            return
        link = str(group.get("link") or "")
        rows = []
        if is_valid_link(link):
            rows.append([InlineKeyboardButton("🔗 打开群组", callback_data=f"open|{group_id}")])
        rows.append([InlineKeyboardButton("⬅️ 返回目录", callback_data="home")])
        await query.edit_message_text(
            f"📌 {record_name(group, 0)}\n\n{record_text(group)}",
            reply_markup=InlineKeyboardMarkup(rows),
        )


def is_admin(update: Update) -> bool:
    return bool(
        ADMIN_USER_ID is not None
        and update.effective_user
        and update.effective_user.id == ADMIN_USER_ID
    )


async def require_admin(update: Update) -> bool:
    if is_admin(update):
        return True
    if update.effective_message:
        await update.effective_message.reply_text("⛔ 此命令仅限超级管理员使用。")
    return False


def parse_pipe_args(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    raw = " ".join(context.args).strip()
    return [part.strip() for part in raw.split("|")]



def _resource_approval_admin_private(update: Update) -> bool:
    return bool(
        update.effective_chat
        and update.effective_chat.type == "private"
        and update.effective_user
        and is_admin(update)
    )


async def _require_resource_approval_admin(update: Update) -> bool:
    if not await require_admin(update):
        return False
    if not update.effective_chat or update.effective_chat.type != "private":
        if update.effective_message:
            await update.effective_message.reply_text("为避免审核理由公开，请在机器人私聊中使用资源审核命令。")
        return False
    if resource_approval_github_store.configured():
        return True
    if not RESOURCE_APPROVALS_FILE_RAW:
        if update.effective_message:
            await update.effective_message.reply_text(
                "资源研究审核入口目前处于关闭状态。请配置 GitHub 审核存储凭据，"
                "或在本地开发环境配置 RESOURCE_APPROVALS_FILE 绝对路径。"
            )
        return False
    return True


def _load_approval_manifest():
    if resource_approval_github_store.configured():
        return resource_approval_github_store.load_manifest()
    if os.getenv("RENDER", "").strip().lower() == "true":
        raise ApprovalStoreError("Render ephemeral local approval storage is disabled")
    return load_local_approval_manifest(RESOURCE_APPROVALS_FILE_RAW)


def _save_approval_manifest(manifest):
    if resource_approval_github_store.configured():
        return resource_approval_github_store.save_manifest(manifest)
    if os.getenv("RENDER", "").strip().lower() == "true":
        raise ApprovalStoreError("Render ephemeral local approval storage is disabled")
    return save_local_approval_manifest(RESOURCE_APPROVALS_FILE_RAW, manifest)


def _load_resource_research() -> dict:
    try:
        return json.loads(RESOURCE_RESEARCH_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ApprovalStoreError("研究候选文件无法读取") from exc


def _resource_score_index(research: dict) -> dict:
    return {
        str(item.get("candidate_id")): item
        for item in (research.get("latest_research_round_37") or {}).get("results", [])
        if isinstance(item, dict) and item.get("candidate_id")
    }


async def resource_audit_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_resource_approval_admin(update):
        return
    message = update.effective_message
    if not message:
        return
    try:
        research = _load_resource_research()
        manifest = _load_approval_manifest()
        candidates = research.get("candidates", [])
        scores = _resource_score_index(research)
        if context.args:
            candidate_id = context.args[0].strip().upper()
            candidate = next((item for item in candidates if item.get("candidate_id") == candidate_id), None)
            if not candidate:
                await message.reply_text("没有找到这个候选编号。")
                return
            approval = manifest["approvals"].get(candidate_id, {})
            score = scores.get(candidate_id, {})
            lines = [
                f"🔎 资源审核详情：{candidate_id}",
                f"名称：{candidate.get('name', '')}",
                f"分类：{candidate.get('category', '')}",
                f"链接：{candidate.get('link', '')}",
                f"评分：{score.get('score', '未评分')}｜层级：{score.get('tier', '未定')}｜研究决定：{score.get('decision', '未记录')}",
                f"审核状态：{approval.get('publication_status', 'pending')}",
                f"核验说明：{candidate.get('verification_notes', '')}",
                f"安全提示：{candidate.get('safety_notes', '')}",
                "证据链接：" + "、".join(candidate.get("evidence_urls", [])),
            ]
            await message.reply_text("\n".join(lines), disable_web_page_preview=True)
            return

        pending = []
        for candidate in candidates:
            cid = str(candidate.get("candidate_id") or "")
            approval = manifest["approvals"].get(cid, {})
            status = str(approval.get("publication_status") or "pending")
            if status == "pending":
                score = scores.get(cid, {})
                pending.append(
                    f"{cid}｜{candidate.get('name', '')}｜{score.get('tier', '-')}级｜{score.get('score', '-')}分"
                )
        if not pending:
            await message.reply_text("当前没有待审核候选资源。")
            return
        await message.reply_text(
            "📋 资源候选审核队列（仅研究清单，不代表已公开）\n\n"
            + "\n".join(pending[:24])
            + ("\n……其余请用 /resourceaudit 编号 查看。" if len(pending) > 24 else "")
            + "\n\n查看详情：/resourceaudit R001"
        )
    except (ApprovalStoreError, OSError, ValueError) as exc:
        logger.warning("读取资源审核清单失败：%s", exc)
        await message.reply_text("❌ 审核清单读取失败，请检查研究文件和审核存储路径。")


async def _resource_approval_transition_command(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target_status: str
) -> None:
    if not await _require_resource_approval_admin(update):
        return
    message = update.effective_message
    user = update.effective_user
    if not message or not user:
        return
    raw = " ".join(context.args).strip()
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        usage = ("/resourceapprove R001 | 审核理由 | 公开提示（C级必填）" if target_status == "approved" else { "hold": "/resourcehold R001 | 处理理由", "rejected": "/resourcereject R001 | 处理理由", "revoked": "/resourcerevoke R001 | 处理理由" }.get(target_status, "/resourceaudit"))
        await message.reply_text("用法：" + usage)
        return
    candidate_id, rationale = parts[0].upper(), parts[1]
    public_caveat = parts[2] if len(parts) > 2 else ""
    if len(parts) > 3 or (target_status != "approved" and public_caveat):
        await message.reply_text("参数格式不正确；请使用编号 | 理由，批准 C 级资源时再增加 | 公开提示。")
        return
    try:
        research = _load_resource_research()
        manifest = _load_approval_manifest()
        current = manifest["approvals"].get(candidate_id)
        record = transition_approval(
            research,
            candidate_id,
            current=current,
            target_status=target_status,
            actor=str(user.id),
            timestamp=datetime.now(timezone.utc).isoformat(),
            rationale=rationale,
            public_caveat=public_caveat,
        )
        manifest["approvals"][candidate_id] = record
        submission = _save_approval_manifest(manifest)
        if isinstance(submission, dict) and submission.get("pull_request_url"):
            await message.reply_text(
                f"📝 资源审核变更已提交人工复核 PR\n编号：{candidate_id}\n拟变更状态：{target_status}\n"
                f"审核人：{user.id}\n理由：{rationale}\n\n"
                f"PR：{submission['pull_request_url']}\n"
                "当前为草稿 PR，尚未合并；不会立即改变公开目录。请在 GitHub 检查后再标记 Ready 并合并。"
            )
        else:
            await message.reply_text(
                f"✅ 研究候选审核记录已更新\n编号：{candidate_id}\n状态：{target_status}\n"
                f"审核人：{user.id}\n理由：{rationale}\n"
                "注意：此操作只更新独立审核清单，不会自动发布到机器人目录。"
            )
    except ApprovalError as exc:
        await message.reply_text("⛔ 未执行审核：" + str(exc))
    except (ApprovalStoreError, OSError, ValueError):
        logger.exception("写入资源审核记录失败")
        await message.reply_text("❌ 审核记录写入失败；请检查持久化路径，勿重复提交。")


async def resource_approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _resource_approval_transition_command(update, context, "approved")


async def resource_hold_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _resource_approval_transition_command(update, context, "hold")


async def resource_reject_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _resource_approval_transition_command(update, context, "rejected")


async def resource_revoke_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _resource_approval_transition_command(update, context, "revoked")


async def admin_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    await update.effective_message.reply_text(
        "🛠 管理员命令\n\n"
        "/addcategory 分类名称\n"
        "/delcategory 分类名称\n"
        "/addgroup 分类|名称|链接|介绍\n"
        "/editgroup 编号|分类|名称|链接|介绍\n"
        "/delgroup 编号\n"
        "/editresource 编号|分类|名称|链接|介绍\n"
        "/unpublishresource 编号 - 下架已提交资源\n"
        "/publishresource 编号 - 重新上架资源\n"
        "/delresource 编号 - 永久删除已提交资源\n"
        "/groups 查看全部群组\n"
        "/setfeatured 编号 - 设置首页热门推荐（最多3条）\n"
        "/unfeature 编号 - 取消首页热门推荐\n"
        "/featured - 查看当前热门推荐\n"
        "/topresources - 查看今日点击 TOP20\n"
        "/topresourcesall - 查看累计点击 TOP20\n"
        "/clickalerts - 查看资源点击异常记录\n"
        "/resourcequality - 查看近7天资源热度评分\n"
        "/recommend - 查看综合推荐榜（用户可用）\n"
        "/recommendweights [五个权重] - 查看或调整推荐权重\n"
        "/checklinks [1-20] - 检查 Telegram 公共链接（不会自动下架）\n"
        "/linkhealth - 查看最近链接检查记录\n"
        "/requestchanges 编号 修改要求 - 要求申请人修改\n"
        "/resubmitresource 编号|分类|名称|链接|介绍 - 申请人重新提交\n"
        "/reports [状态] - 查看资源举报列表\n"
        "/reportdetail 编号 - 查看举报详情\n"
        "/reportresolve 编号 状态 备注 - 处理举报\n"
        "/feedbackstats - 查看评分与举报统计\n"
        "/resourcefeedback [资源编号] - 查看评分排行或单项评价\n"
        "/pendingresources 查看待审核资源\n"
        "/approveresource 编号\n"
        "/rejectresource 编号 原因\n"
        "/resourceaudit [候选编号] - 查看研究候选审核队列或详情\n"
        "/resourceapprove 编号 | 理由 | C级公开提示\n"
        "/resourcehold 编号 | 理由\n"
        "/resourcereject 编号 | 理由\n"
        "/resourcerevoke 编号 | 理由\n\n"
        "用户提交：/submitresource 或首页「提交资源」按钮\n"
        "添加示例：\n/addgroup 交流群|官方交流群|https://t.me/example|欢迎加入\n\n"
        "频道命令（仅超级管理员）：\n"
        "/channel - 检查频道连接和发布权限\n"
        "/post 消息内容 - 发布文字到频道\n"
        "/delete_post 消息ID - 删除频道消息\n"
        "/orders - 查看待审核订单\n"
        "/allorders - 查看全部真实订单（排除测试订单）\n"
        "/bizstats - 查看经营统计（仅管理员）\n"
        "/order 编号 - 查看自己的订单详情\n"
        "/renew 已到期订单编号 - 创建续费订单（商家）\n"
        "/test_renew 测试订单编号 - 模拟续费（仅管理员）\n"
        "/test_renew_status 编号 - 查询模拟续费记录（仅管理员）\n"
        "/txid 订单编号 交易哈希 - 补充TXID（商家）\n"
        "/cancel_order 编号 原因 - 取消待付款订单\n"
        "/create_reminder_test - 创建真实定时任务提醒测试（仅管理员）\n"
        "/cleanup_reminder_test - 清理提醒测试记录（仅管理员）\n"
        "/commerce_status - 商业系统配置状态\n"
        "/announce 公告内容 - 发布并置顶官方群公告\n"
        "/announce_edit 消息ID|新内容 - 修改公告\n"
        "/announce_delete 消息ID - 删除公告\n"
        "/chatid - 查看当前群组 ID\n"
        "/groupstats - 查看交流群人数和管理员状态\n"
        "/groupactivity 天数 - 查看近期活跃成员、消息数和新成员\n"
        "/grouptop 天数 - 查看近期群活跃排行榜\n"
        "/warn（回复成员）原因 - 永久记录警告（PostgreSQL）\n"
        "/warnings（回复成员） - 查看最近10条警告记录\n"
        "/warnsettings - 查看群警告规则\n"
        "/setwarnrule 次数 on/off 分钟 - 设置警告阈值与自动禁言\n"
        "/mute（回复成员）分钟 原因 - 临时禁言\n"
        "/unmute（回复成员） - 解除禁言\n"
        "/ban（回复成员）原因 - 封禁成员\n"
        "/unban 用户ID - 解除封禁\n"
        "/groupnotice 公告内容 - 发布并置顶群公告\n"
        "/groupaudit - 查看最近20条群管理操作记录\n"
        "/groupreports [pending|confirm|false|all] - 查看群消息举报\n"
        "/groupreportdetail 编号 - 查看群消息举报详情\n"
        "/groupreportreview 编号 confirm|false 备注 - 审核群消息举报\n"
        "/welcomesettings - 查看欢迎语设置\n"
        "/welcometoggle on|off - 开关新成员欢迎\n"
        "/welcomerulestoggle on|off - 开关欢迎语中的群规入口\n"
        "/welcometext 内容 - 设置自定义欢迎语"
    )


async def add_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    name = " ".join(context.args).strip()
    if not name:
        await update.effective_message.reply_text("用法：/addcategory 分类名称")
        return
    if name in DATA["categories"]:
        await update.effective_message.reply_text("这个分类已经存在。")
        return
    DATA["categories"].append(name)
    save_data()
    await update.effective_message.reply_text(f"✅ 已新增分类：{name}")


async def delete_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    name = " ".join(context.args).strip()
    if not name:
        await update.effective_message.reply_text("用法：/delcategory 分类名称")
        return
    if any(g.get("category") == name for g in DATA["groups"]):
        await update.effective_message.reply_text("该分类仍有群组，请先移动或删除其中的群组。")
        return
    if name not in DATA["categories"]:
        await update.effective_message.reply_text("没有找到这个分类。")
        return
    DATA["categories"].remove(name)
    save_data()
    await update.effective_message.reply_text(f"✅ 已删除空分类：{name}")


async def add_groups_bulk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Validate a whole batch before writing any resources to the public directory."""
    if not await require_admin(update):
        return
    message = update.effective_message
    if not message or not message.text:
        return
    lines = message.text.splitlines()[1:]
    try:
        from bulk_resource_import import parse_bulk_resource_rows, BulkResourceImportError
        rows = parse_bulk_resource_rows(
            lines,
            existing_links=[str(group.get("link") or "") for group in DATA["groups"]],
            limit=20,
        )
    except BulkResourceImportError as exc:
        await message.reply_text(f"❌ 批量导入已取消，未添加任何资源。\n{exc}")
        return
    except Exception:
        logger.exception("批量资源导入预检查失败")
        await message.reply_text("❌ 批量导入预检查失败，未添加任何资源。")
        return

    next_id = max(
        [int(group.get("id", 0)) for group in DATA["groups"] if str(group.get("id", "")).isdigit()] or [0]
    ) + 1
    added = []
    for offset, row in enumerate(rows):
        resource_id = next_id + offset
        if row["category"] not in DATA["categories"]:
            DATA["categories"].append(row["category"])
        DATA["groups"].append({
            "id": str(resource_id),
            "category": row["category"],
            "name": row["name"],
            "link": row["link"],
            "description": row["description"],
        })
        added.append(f"{resource_id}. {row['name']}（{row['category']}）")
    try:
        save_data()
    except Exception:
        logger.exception("批量资源写入失败")
        added_ids = {str(next_id + offset) for offset in range(len(rows))}
        DATA["groups"] = [group for group in DATA["groups"] if str(group.get("id")) not in added_ids]
        await message.reply_text("❌ 保存失败，批量导入未完成。请检查日志后重试。")
        return

    await reply_long_text(
        update,
        f"✅ 批量导入成功：{len(rows)} 条资源\n" + "\n".join(added)
        + "\n\n已一次性保存到公开导航目录。"
    )


async def add_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    parts = parse_pipe_args(context)
    if len(parts) < 4 or not all(parts[:3]):
        await update.effective_message.reply_text(
            "用法：/addgroup 分类|名称|链接|介绍\n"
            "示例：/addgroup 交流群|官方交流群|https://t.me/example|欢迎加入"
        )
        return
    category, name, link, description = parts[0], parts[1], parts[2], "|".join(parts[3:])
    if not is_valid_link(link):
        await update.effective_message.reply_text("链接必须是有效的 http:// 或 https:// 地址。")
        return
    if category not in DATA["categories"]:
        DATA["categories"].append(category)
    next_id = max([int(g.get("id", 0)) for g in DATA["groups"] if str(g.get("id", "")).isdigit()] or [0]) + 1
    DATA["groups"].append({
        "id": str(next_id), "category": category, "name": name,
        "link": link, "description": description,
    })
    save_data()
    await update.effective_message.reply_text(f"✅ 已添加群组：{name}\n分类：{category}\n编号：{next_id}")


async def delete_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args:
        await update.effective_message.reply_text("用法：/delgroup 编号")
        return
    group_id = context.args[0]
    before = len(DATA["groups"])
    DATA["groups"] = [g for g in DATA["groups"] if str(g.get("id")) != group_id]
    DATA["featured_ids"] = [str(x) for x in DATA.get("featured_ids", []) if str(x) != group_id]
    if len(DATA["groups"]) == before:
        await update.effective_message.reply_text("没有找到这个编号。")
        return
    save_data()
    await update.effective_message.reply_text(f"✅ 已删除群组编号：{group_id}")


async def edit_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    parts = parse_pipe_args(context)
    if len(parts) < 5:
        await update.effective_message.reply_text(
            "用法：/editgroup 编号|分类|名称|链接|介绍"
        )
        return
    group_id, category, name, link = parts[:4]
    description = "|".join(parts[4:])
    if not is_valid_link(link):
        await update.effective_message.reply_text("链接必须是有效的 http:// 或 https:// 地址。")
        return
    group = next((g for g in DATA["groups"] if str(g.get("id")) == group_id), None)
    if not group:
        await update.effective_message.reply_text("没有找到这个群组编号。")
        return
    if category not in DATA["categories"]:
        DATA["categories"].append(category)
    group.update({"category": category, "name": name, "link": link, "description": description})
    save_data()
    await update.effective_message.reply_text(f"✅ 已更新群组：{name}")




def find_directory_resource(resource_id: str) -> dict[str, Any] | None:
    return next((g for g in DATA["groups"] if str(g.get("id")) == resource_id), None)


async def edit_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    parts = parse_pipe_args(context)
    if len(parts) < 5:
        await update.effective_message.reply_text(
            "用法：/editresource 编号|分类|名称|链接|介绍\n"
            "示例：/editresource 3|资源专区|新名称|https://example.com/new|更新后的介绍"
        )
        return
    resource_id, category, name, link = parts[:4]
    description = "|".join(parts[4:])
    if not resource_id.isdigit():
        await update.effective_message.reply_text("编号必须是数字。")
        return
    if not category or not name or len(name) > 80 or len(description) > 500:
        await update.effective_message.reply_text("分类、名称不能为空；名称最多80字，介绍最多500字。")
        return
    if not is_valid_link(link):
        await update.effective_message.reply_text("链接必须是有效的 http:// 或 https:// 地址。")
        return
    group = find_directory_resource(resource_id)
    if not group:
        await update.effective_message.reply_text("没有找到这个正式索引编号。")
        return
    if any(str(g.get("link", "")).strip().lower() == link.lower()
           and str(g.get("id")) != resource_id for g in DATA["groups"]):
        await update.effective_message.reply_text("新链接已被目录中的其他资源使用。")
        return
    old_link = str(group.get("link") or "")
    try:
        updated_in_db = db.update_approved_resource_by_link(
            old_link, category=category, name=name, link=link,
            description=description, reviewer_id=update.effective_user.id,
        )
        if not updated_in_db:
            raise ValueError("该资源不是资源审核系统收录的数据库记录；请使用 /editgroup 管理静态目录资源。")
        if category not in DATA["categories"]:
            DATA["categories"].append(category)
        group.update({"category": category, "name": name, "link": link, "description": description})
        save_data()
        await update.effective_message.reply_text(
            f"✅ 资源已更新。\n正式索引编号：{resource_id}\n分类：{category}\n名称：{name}"
        )
    except ValueError as exc:
        await update.effective_message.reply_text("⚠️ " + str(exc))
    except Exception:
        logger.exception("编辑正式资源失败")
        await update.effective_message.reply_text("❌ 更新失败，请检查 Render Logs；目录未确认更新。")


async def unpublish_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/unpublishresource 正式索引编号")
        return
    resource_id = context.args[0]
    group = find_directory_resource(resource_id)
    if not group:
        await update.effective_message.reply_text("没有找到这个正式索引编号。")
        return
    try:
        resource_link = str(group.get("link") or "")
        db.set_resource_directory_id_by_link(resource_link, int(resource_id))
        if not db.set_resource_status_by_link(resource_link, "disabled", update.effective_user.id):
            raise ValueError("该资源不是资源审核系统收录的数据库记录；无法执行持久下架。")
        DATA["groups"] = [g for g in DATA["groups"] if str(g.get("id")) != resource_id]
        save_data()
        await update.effective_message.reply_text(
            f"⏸️ 资源已下架，不再出现在公开目录。\n原索引编号：{resource_id}\n可用 /publishresource {resource_id} 恢复。"
        )
    except Exception:
        logger.exception("资源下架失败")
        await update.effective_message.reply_text("❌ 下架失败，请检查 Render Logs。")


async def publish_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/publishresource 正式索引编号")
        return
    resource_id = context.args[0]
    try:
        # The original index number is retained in the disabled record below when available.
        group = find_directory_resource(resource_id)
        if group:
            await update.effective_message.reply_text("该资源已经在公开目录中。")
            return
        # Disabled rows are restored from PostgreSQL using their stable resource ID encoded in a lookup.
        restored = db.list_disabled_resources()
        record = next((x for x in restored if str(x.get("directory_id") or "") == resource_id), None)
        if not record:
            await update.effective_message.reply_text("没有找到可恢复的下架资源编号。")
            return
        if any(str(g.get("link", "")).strip().lower() == str(record["link"]).lower() for g in DATA["groups"]):
            await update.effective_message.reply_text("该链接已经存在于公开目录。")
            return
        if not db.set_resource_status_by_link(str(record["link"]), "approved", update.effective_user.id):
            raise ValueError("数据库状态更新失败，资源未重新上架。")
        DATA["groups"].append({
            "id": resource_id, "category": record["category"], "name": record["name"],
            "link": record["link"], "description": record["description"],
        })
        if record["category"] not in DATA["categories"]:
            DATA["categories"].append(record["category"])
        save_data()
        await update.effective_message.reply_text(f"✅ 资源已重新上架。正式索引编号：{resource_id}")
    except Exception:
        logger.exception("资源重新上架失败")
        await update.effective_message.reply_text("❌ 重新上架失败，请检查 Render Logs。")


async def delete_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/delresource 正式索引编号")
        return
    resource_id = context.args[0]
    group = find_directory_resource(resource_id)
    if not group:
        await update.effective_message.reply_text("没有找到这个正式索引编号。")
        return
    try:
        if not db.delete_resource_by_link(str(group.get("link") or ""), update.effective_user.id):
            raise ValueError("该资源不是资源审核系统收录的数据库记录；无法执行持久删除。")
        DATA["groups"] = [g for g in DATA["groups"] if str(g.get("id")) != resource_id]
        DATA["featured_ids"] = [str(x) for x in DATA.get("featured_ids", []) if str(x) != resource_id]
        save_data()
        await update.effective_message.reply_text(
            f"🗑️ 资源已从公开目录永久移除；审核历史保留。原正式索引编号：{resource_id}"
        )
    except Exception:
        logger.exception("永久删除资源失败")
        await update.effective_message.reply_text("❌ 删除失败，请检查 Render Logs。")


async def set_featured_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/setfeatured 索引编号")
        return
    resource_id = context.args[0]
    group = find_directory_resource(resource_id)
    if not group:
        await update.effective_message.reply_text("没有找到这个正式索引编号。")
        return
    featured_ids = [str(x) for x in DATA.get("featured_ids", []) if str(x) in {str(g.get("id")) for g in DATA["groups"]}]
    if resource_id in featured_ids:
        await update.effective_message.reply_text("这条资源已经在首页热门推荐中。")
        return
    if len(featured_ids) >= 3:
        await update.effective_message.reply_text("首页最多设置3条热门推荐。请先使用 /unfeature 编号 移除一条。")
        return
    featured_ids.append(resource_id)
    DATA["featured_ids"] = featured_ids
    save_data()
    await update.effective_message.reply_text(f"⭐ 已设置首页热门推荐：{record_name(group, 0)}（编号：{resource_id}）")


async def unfeature_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/unfeature 索引编号")
        return
    resource_id = context.args[0]
    featured_ids = [str(x) for x in DATA.get("featured_ids", [])]
    if resource_id not in featured_ids:
        await update.effective_message.reply_text("这条资源当前没有设置为首页热门推荐。")
        return
    DATA["featured_ids"] = [x for x in featured_ids if x != resource_id]
    save_data()
    await update.effective_message.reply_text(f"✅ 已取消编号 {resource_id} 的首页热门推荐。")


async def featured_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    featured = [g for g in DATA["groups"] if str(g.get("id")) in {str(x) for x in DATA.get("featured_ids", [])}]
    if not featured:
        await update.effective_message.reply_text("目前没有设置首页热门推荐。\n使用 /setfeatured 编号 设置，最多3条。")
        return
    lines = ["⭐ 当前首页热门推荐："]
    for item in featured:
        lines.append(f"编号：{item.get('id')}｜{record_name(item, 0)}｜{item.get('category')}")
    await update.effective_message.reply_text("\n".join(lines))


async def click_alerts_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    try:
        rows = db.list_resource_click_anomalies(limit=30)
    except Exception:
        logger.exception("读取资源点击异常记录失败")
        await update.effective_message.reply_text("❌ 暂时无法读取异常记录，请检查 Render Logs。")
        return
    if not rows:
        await update.effective_message.reply_text(
            "🛡 资源点击异常检测\n\n目前没有触发异常阈值的记录。\n"
            "系统只记录异常供管理员复核，不会自动封禁用户。"
        )
        return
    lines = ["🛡 资源点击异常记录（最近30条）", ""]
    for item in rows:
        details = item.get("details") or {}
        if item["anomaly_type"] == "user_multi_resource":
            description = (
                f"用户 ID：{item['entity_key']}\n"
                f"10分钟内点击不同资源：{item['observed_count']} 个"
            )
        else:
            description = (
                f"资源编号：{item['entity_key']}\n"
                f"资源名称：{details.get('name', '未知资源')}\n"
                f"5分钟内有效点击：{item['observed_count']} 次"
            )
        lines.extend([
            f"异常记录 #{item['id']}｜{item['created_at_local']}（菲律宾时间）",
            description,
            f"触发阈值：{item['threshold_count']} 次 / {item['window_minutes']} 分钟",
            "",
        ])
    lines.append("说明：异常仅供人工核查，不会自动封禁或删除用户。")
    await reply_long_text(update, "\n".join(lines))


async def resource_quality_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    active = [
        group for group in DATA["groups"]
        if is_valid_link(str(group.get("link") or "").strip())
    ]
    if not active:
        await update.effective_message.reply_text("目前没有可评分的有效资源。")
        return
    ids = [str(group.get("id")) for group in active]
    try:
        scores = db.list_resource_quality_scores(ids)
    except Exception:
        logger.exception("读取资源质量评分失败")
        await update.effective_message.reply_text("❌ 暂时无法计算资源评分，请检查 Render Logs。")
        return
    score_map = {str(row["directory_id"]): row for row in scores}
    lines = ["🏅 资源热度质量评分（近7天）", ""]
    for index, group in enumerate(active, start=1):
        row = score_map.get(str(group.get("id")), {})
        lines.extend([
            "{}. {}".format(index, record_name(group, 0)),
            "分类：{}｜编号：{}".format(group.get("category") or "未分类", group.get("id")),
            "评分：{}/100".format(row.get("score", 0)),
            "近7天独立访问用户：{} 人".format(row.get("visitors_7d", 0)),
            "近7天有效点击：{} 次".format(row.get("clicks_7d", 0)),
            "",
        ])
    lines.append(
        "评分说明：按近7天独立访问用户（70%）和有效点击量（30%）计算，"
        "并在当前有效资源中归一化为0–100分。最高分代表相对热度最高，"
        "不代表内容安全或真实性已获验证。"
    )
    await reply_long_text(update, "\n".join(lines))




async def top_resources_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    try:
        rows = db.list_daily_popular_resources(limit=1000)
    except Exception:
        logger.exception("读取每日热门资源排行失败")
        await update.effective_message.reply_text("❌ 暂时无法读取每日点击统计，请检查 Render Logs。")
        return
    active = []
    for item in rows:
        group = find_directory_resource(str(item.get("directory_id") or ""))
        if group and is_valid_link(str(group.get("link") or "").strip()):
            active.append((group, item))
            if len(active) >= 20:
                break
    if not active:
        await update.effective_message.reply_text("📊 今日暂无有效点击统计。每日统计按菲律宾时间 00:00 自动切换。")
        return
    lines = ["📊 今日资源点击排行榜（菲律宾时间）", ""]
    for index, (group, item) in enumerate(active, start=1):
        lines.extend([
            f"{index}. {record_name(group, 0)}",
            f"分类：{group.get('category') or '未分类'}｜编号：{group.get('id')}",
            f"今日点击：{item['clicks']} 次",
            "",
        ])
    await reply_long_text(update, "\n".join(lines))


async def top_resources_all_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    try:
        rows = db.list_popular_resources(limit=1000)
    except Exception:
        logger.exception("读取累计热门资源排行失败")
        await update.effective_message.reply_text("❌ 暂时无法读取累计点击统计，请检查 Render Logs。")
        return
    active = []
    for item in rows:
        group = find_directory_resource(str(item.get("directory_id") or ""))
        if group and is_valid_link(str(group.get("link") or "").strip()):
            active.append((group, item))
            if len(active) >= 20:
                break
    if not active:
        await update.effective_message.reply_text("📊 暂无有效的累计点击统计。")
        return
    lines = ["📊 资源累计点击排行榜", ""]
    for index, (group, item) in enumerate(active, start=1):
        lines.extend([
            f"{index}. {record_name(group, 0)}",
            f"分类：{group.get('category') or '未分类'}｜编号：{group.get('id')}",
            f"累计点击：{item['clicks']} 次",
            "",
        ])
    await reply_long_text(update, "\n".join(lines))


async def list_groups_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    if not DATA["groups"]:
        await update.effective_message.reply_text("目前没有群组记录。")
        return
    lines = ["🗂 管理员群组清单："]
    for group in DATA["groups"]:
        lines.append(
            f"编号：{group.get('id')}｜{group.get('category')}｜{group.get('name')}\n"
            f"链接：{group.get('link')}"
        )
    await reply_long_text(update, "\n\n".join(lines))




def commerce_ready() -> tuple[bool, str]:
    if not os.getenv("DATABASE_URL", "").strip():
        return False, "数据库尚未配置 DATABASE_URL。"
    if USDT_NETWORK not in {"TRC20", "ERC20", "BEP20"}:
        return False, "USDT_NETWORK 尚未配置为 TRC20、ERC20 或 BEP20。"
    if not USDT_WALLET_ADDRESS:
        return False, "USDT_WALLET_ADDRESS 尚未配置。"
    return True, ""


def plan_keyboard(plans: list[dict[str, Any]], admin: bool = False) -> InlineKeyboardMarkup:
    rows = []
    for plan in plans:
        rows.append([InlineKeyboardButton(
            f"{plan['name']} — {Decimal(str(plan['amount_usdt'])):.2f} USDT",
            callback_data=f"plan|{plan['code']}",
        )])
    if admin:
        rows.append([InlineKeyboardButton(
            "🧪 管理员免费测试（0 USDT，不收款）",
            callback_data="plan|__admin_test__",
        )])
    rows.append([InlineKeyboardButton("⬅️ 返回首页", callback_data="home")])
    return InlineKeyboardMarkup(rows)


async def advertise_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ready, reason = commerce_ready()
    if not ready:
        if update.effective_message:
            await update.effective_message.reply_text(
                "⚠️ 商家收款功能正在配置中，暂时不能创建付款订单。\n" + reason +
                "\n请稍后再试。"
            )
        return
    context.user_data["commerce_form"] = {"step": "merchant_name"}
    await update.effective_message.reply_text(
        "🏪 商家推广申请（第1/3步）\n\n请发送商家/频道名称。\n"
        "发送 /cancel 取消本次申请。"
    )


async def advertise_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await advertise_start(update, context)


async def start_resource_submission(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not os.getenv("DATABASE_URL", "").strip():
        target = update.effective_message or (update.callback_query.message if update.callback_query else None)
        if target:
            await target.reply_text("资源申请系统暂不可用，请稍后再试。")
        return
    context.user_data["resource_form"] = {"step": "category"}
    categories = "、".join(DATA["categories"])
    target = update.effective_message or (update.callback_query.message if update.callback_query else None)
    if target:
        await target.reply_text(
            "📨 资源收录申请（第1/4步）\n\n"
            f"请选择分类，并发送分类名称：\n{categories}\n\n"
            "所有申请先进入待审核区，通过后才会公开展示。\n"
            "发送 /cancel 可取消。"
        )


async def submit_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_resource_submission(update, context)


async def handle_resource_submission_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    form = context.user_data.get("resource_form")
    if not form or not update.effective_message or not update.effective_message.text:
        return False
    value = update.effective_message.text.strip()
    step = form.get("step")
    if step == "category":
        if value not in DATA["categories"]:
            await update.effective_message.reply_text(
                "没有找到这个分类，请从列表中选择一个准确的分类名称：\n"
                + "、".join(DATA["categories"])
            )
            return True
        form["category"] = value
        form["step"] = "name"
        await update.effective_message.reply_text("第2/4步：请发送资源名称（2～80个字符）。")
        return True
    if step == "name":
        if len(value) < 2 or len(value) > 80:
            await update.effective_message.reply_text("资源名称请填写2～80个字符。")
            return True
        form["name"] = value
        form["step"] = "link"
        await update.effective_message.reply_text("第3/4步：请发送资源链接，必须是有效的 http:// 或 https:// 地址。")
        return True
    if step == "link":
        if not is_valid_link(value):
            await update.effective_message.reply_text("链接格式不正确，请重新发送完整的 http:// 或 https:// 链接。")
            return True
        if any(str(g.get("link", "")).strip().lower() == value.lower() for g in DATA["groups"]):
            await update.effective_message.reply_text("这个链接已经在导航目录中，请勿重复提交。")
            return True
        form["link"] = value
        form["step"] = "description"
        await update.effective_message.reply_text("第4/4步：请发送资源介绍，最多500字。")
        return True
    if step == "description":
        if len(value) > 500:
            await update.effective_message.reply_text("资源介绍不能超过500字，请精简后重新发送。")
            return True
        try:
            result = db.submit_resource(
                category=form["category"], name=form["name"], link=form["link"],
                description=value, user_id=update.effective_user.id,
            )
        except ValueError as exc:
            await update.effective_message.reply_text(f"⚠️ {exc}")
            context.user_data.pop("resource_form", None)
            return True
        except Exception:
            logger.exception("提交资源申请失败")
            await update.effective_message.reply_text("❌ 提交失败，请稍后重试；申请没有公开发布。")
            context.user_data.pop("resource_form", None)
            return True
        context.user_data.pop("resource_form", None)
        await update.effective_message.reply_text(
            "✅ 资源申请已提交，等待管理员审核！\n"
            f"申请编号：#{result['id']}\n"
            f"分类：{result['category']}\n"
            f"名称：{result['name']}\n\n"
            "审核通过后才会加入正式导航目录。"
        )
        return True
    context.user_data.pop("resource_form", None)
    return False


async def pending_resources_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    try:
        items = db.list_pending_resources()
    except Exception:
        logger.exception("读取待审核资源失败")
        await update.effective_message.reply_text("❌ 读取失败，请检查 PostgreSQL 和 Render Logs。")
        return
    if not items:
        await update.effective_message.reply_text("📭 目前没有待审核资源申请。")
        return
    lines = [f"📨 待审核资源（共 {len(items)} 条）：", ""]
    for item in items:
        lines.extend([
            f"申请编号：#{item['id']}｜{item['category']}",
            f"名称：{item['name']}",
            f"链接：{item['link']}",
            f"介绍：{item['description'] or '无'}",
            f"提交者ID：{item['created_by']}",
            f"提交时间：{format_order_time(item['created_at'])}",
            f"通过：/approveresource {item['id']}",
            f"拒绝：/rejectresource {item['id']} 原因",
            "",
        ])
    await reply_long_text(update, "\n".join(lines))


async def approve_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/approveresource 申请编号")
        return
    resource_id = int(context.args[0])
    try:
        pending = next((x for x in db.list_pending_resources(limit=100) if int(x["id"]) == resource_id), None)
        if not pending:
            await update.effective_message.reply_text("没有找到这条待审核申请，或它已经处理过。")
            return
        if any(str(g.get("link", "")).strip().lower() == str(pending["link"]).lower() for g in DATA["groups"]):
            db.review_resource_submission(resource_id, update.effective_user.id, False, "重复链接：目录中已存在")
            await update.effective_message.reply_text("⚠️ 该链接已在正式目录中，已拒绝重复申请。")
            return
        result = db.review_resource_submission(resource_id, update.effective_user.id, True, "管理员审核通过")
        if not result:
            await update.effective_message.reply_text("该申请已被处理，请刷新 /pendingresources。")
            return
        if result["category"] not in DATA["categories"]:
            DATA["categories"].append(result["category"])
        next_id = max(
            [int(g.get("id", 0)) for g in DATA["groups"] if str(g.get("id", "")).isdigit()] or [0]
        ) + 1
        DATA["groups"].append({
            "id": str(next_id), "category": result["category"], "name": result["name"],
            "link": result["link"], "description": result["description"],
            "directory_id": str(next_id),
        })
        save_data()
        await update.effective_message.reply_text(
            "✅ 资源审核通过，已加入正式导航目录。\n"
            f"申请编号：#{resource_id}\n正式索引编号：{next_id}\n"
            f"分类：{result['category']}\n名称：{result['name']}"
        )
    except Exception:
        logger.exception("审核通过资源失败")
        await update.effective_message.reply_text("❌ 审核操作失败，请检查 Render Logs；请勿重复操作，先用 /pendingresources 核实状态。")


async def reject_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if len(context.args) < 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/rejectresource 申请编号 拒绝原因")
        return
    resource_id = int(context.args[0])
    reason = " ".join(context.args[1:]).strip()
    try:
        result = db.review_resource_submission(resource_id, update.effective_user.id, False, reason)
        if not result:
            await update.effective_message.reply_text("没有找到这条待审核申请，或它已经处理过。")
            return
        await update.effective_message.reply_text(
            f"⛔ 已拒绝资源申请 #{resource_id}\n原因：{reason}"
        )
    except Exception:
        logger.exception("拒绝资源申请失败")
        await update.effective_message.reply_text("❌ 拒绝操作失败，请检查 Render Logs。")


async def commerce_text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Run group text moderation inside the existing text router so normal
    # messages continue through search and commerce flows when not deleted.
    if update.effective_chat and update.effective_chat.type in ("group", "supergroup"):
        if await gam.moderate_group_message(update, context):
            return
    if await handle_resource_feedback_text(update, context):
        return
    if await handle_resource_submission_text(update, context):
        return
    form = context.user_data.get("commerce_form")
    if not form:
        # Handle concise group FAQs before falling back to resource search.
        if await gf.handle_group_faq_text(update, context):
            return
        # Ordinary text messages must reach search here: python-telegram-bot
        # only runs the first matching handler in a handler group.
        if update.effective_message and update.effective_message.text:
            await search_keyword(update, context)
        return
    if not update.effective_message or not update.effective_message.text:
        return
    value = update.effective_message.text.strip()
    step = form.get("step")
    if value == "/cancel":
        context.user_data.pop("commerce_form", None)
        await update.effective_message.reply_text("已取消本次商家申请。")
        return
    if step == "merchant_name":
        if len(value) < 2 or len(value) > 80:
            await update.effective_message.reply_text("名称请填写2～80个字符。")
            return
        form["merchant_name"] = value
        form["step"] = "resource_link"
        await update.effective_message.reply_text("第2/3步：请发送频道、群组或网站链接（必须以 https:// 或 http:// 开头）。")
        return
    if step == "resource_link":
        if not is_valid_link(value):
            await update.effective_message.reply_text("链接格式不正确，请重新发送完整的 https:// 或 http:// 链接。")
            return
        form["resource_link"] = value
        form["step"] = "description"
        await update.effective_message.reply_text("第3/3步：请发送推广介绍，最多500字。")
        return
    if step == "description":
        if len(value) > 500:
            await update.effective_message.reply_text("介绍不能超过500字，请精简后重新发送。")
            return
        form["description"] = value
        form["step"] = "choose_plan"
        try:
            plans = db.list_active_plans()
        except Exception:
            logger.exception("读取推广套餐失败")
            await update.effective_message.reply_text("❌ 暂时无法读取套餐，请稍后再试。")
            return
        if not plans:
            await update.effective_message.reply_text("目前没有开放的推广套餐，请联系管理员。")
            return
        await update.effective_message.reply_text(
            "请选择推广套餐。价格以 USDT 计价，付款网络和地址会在订单中显示：",
            reply_markup=plan_keyboard(plans, admin=is_admin(update)),
        )


def order_status_label(status: str) -> str:
    return {
        "awaiting_payment": "待付款",
        "pending_review": "待人工审核",
        "approved": "已通过／推广中",
        "rejected": "已拒绝",
        "expired": "已到期",
        "cancelled": "已取消",
    }.get(status, status)


def format_order_time(value: Any) -> str:
    if not value:
        return "尚未开始"
    try:
        return value.strftime("%Y-%m-%d %H:%M UTC")
    except AttributeError:
        return str(value)


async def my_orders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not update.effective_user or not update.effective_message:
        return
    ready, reason = commerce_ready()
    if not ready:
        await update.effective_message.reply_text("订单功能暂不可用：" + reason)
        return
    try:
        orders = db.list_user_orders(update.effective_user.id)
        if not orders:
            await update.effective_message.reply_text("你目前还没有订单。")
            return
        lines = ["📦 我的最近订单（最多10笔）："]
        for item in orders:
            lines.append(
                f"订单 #{item['id']}｜{item['merchant_name']}\n"
                f"套餐：{item['plan_name']}｜{Decimal(str(item['amount_usdt'])):.2f} USDT\n"
                f"状态：{order_status_label(item['status'])}\n"
                f"TXID：{'已填写' if item.get('payment_txid') else '未填写'}\n"
                f"推广到期：{format_order_time(item.get('expires_at'))}\n"
                f"详情：/order {item['id']}"
            )
        await update.effective_message.reply_text("\n\n".join(lines))
    except Exception:
        logger.exception("读取用户订单失败")
        await update.effective_message.reply_text("❌ 暂时无法读取订单，请稍后再试。")


async def order_detail_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.effective_message:
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/order 订单编号")
        return
    try:
        order = db.get_user_order(int(context.args[0]), update.effective_user.id)
        if not order:
            await update.effective_message.reply_text("没有找到属于你的这笔订单。")
            return
        body = (
            f"📦 订单详情 #{order['id']}\n\n"
            f"商家：{order['merchant_name']}\n"
            f"套餐：{order['plan_name']}\n"
            f"金额：{Decimal(str(order['amount_usdt'])):.2f} USDT\n"
            f"状态：{order_status_label(order['status'])}\n"
            f"收款网络：{order.get('payment_network') or USDT_NETWORK}\n"
            f"TXID：{order.get('payment_txid') or '尚未填写'}\n"
            f"推广链接：{order['resource_link']}\n"
            f"创建时间：{format_order_time(order.get('created_at'))}\n"
            f"推广开始：{format_order_time(order.get('starts_at'))}\n"
            f"推广到期：{format_order_time(order.get('expires_at'))}"
        )
        await update.effective_message.reply_text(body, disable_web_page_preview=True)
    except Exception:
        logger.exception("读取订单详情失败")
        await update.effective_message.reply_text("❌ 暂时无法读取订单详情，请稍后再试。")



async def send_renewal_order(update: Update, context: ContextTypes.DEFAULT_TYPE, source_order_id: int) -> None:
    """Create and explain a renewal order for the requesting merchant."""
    user = update.effective_user
    message = update.effective_message
    if not user or not message:
        return
    ready, reason = commerce_ready()
    if not ready:
        await message.reply_text("续费功能暂不可用：" + reason)
        return
    try:
        order = db.create_renewal_order(source_order_id, user.id, user.username)
        context.user_data["awaiting_proof_order_id"] = int(order["id"])
        db.write_audit_log(
            user.id, "create_renewal_order", "order", str(order["id"]),
            {"renewal_of_order_id": source_order_id},
        )
        await message.reply_text(
            f"♻️ 续费订单创建成功\n\n"
            f"新订单编号：#{order['id']}\n"
            f"原推广订单：#{source_order_id}\n"
            f"商家：{order['merchant_name']}\n"
            f"套餐：{order['plan_name']}\n"
            f"应付金额：{Decimal(str(order['amount_usdt'])):.2f} USDT\n"
            f"收款网络：{USDT_NETWORK}\n"
            f"收款地址：\n{USDT_WALLET_ADDRESS}\n\n"
            "请使用指定网络和准确金额付款。付款后发送截图，并填写：\n"
            f"/submitproof {order['id']}\n"
            "上传凭证后按提示补充64位 TXID。管理员核实链上到账后才会批准并重新发布。"
        )
    except ValueError as exc:
        await message.reply_text("❌ " + str(exc))
    except Exception:
        logger.exception("创建续费订单失败")
        await message.reply_text("❌ 创建续费订单失败，请稍后重试。")


async def renew_order_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create a new payment order for the user's expired promotion."""
    if not context.args or not context.args[0].isdigit():
        if update.effective_message:
            await update.effective_message.reply_text(
                "用法：/renew 已到期订单编号\n例如：/renew 12\n"
                "目前只支持为已经到期的推广创建续费订单。"
            )
        return
    await send_renewal_order(update, context, int(context.args[0]))


async def commerce_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    payload = query.data or ""
    if payload == "advertise_start":
        await query.answer()
        await advertise_start(update, context)
        return
    if payload == "my_orders":
        await query.answer()
        if not update.effective_user:
            return
        ready, reason = commerce_ready()
        if not ready:
            await query.message.reply_text("订单功能暂不可用：" + reason)
            return
        try:
            orders = db.list_user_orders(update.effective_user.id)
        except Exception:
            logger.exception("读取用户订单失败")
            await query.message.reply_text("❌ 暂时无法读取订单，请稍后再试。")
            return
        if not orders:
            await query.message.reply_text("你目前还没有订单。")
            return
        lines = ["📦 我的最近订单："]
        for item in orders:
            lines.append(
                f"订单 #{item['id']}｜{item['merchant_name']}\n"
                f"{item['plan_name']}｜{Decimal(str(item['amount_usdt'])):.2f} USDT\n"
                f"状态：{item['status']}"
            )
        await query.message.reply_text("\n\n".join(lines))
        return
    if payload.startswith("renew_expired|"):
        await query.answer()
        if not update.effective_user or not query.message:
            return
        raw_id = payload.split("|", 1)[1]
        if not raw_id.isdigit():
            await query.message.reply_text("续费订单编号无效，请联系平台客服。")
            return
        await send_renewal_order(update, context, int(raw_id))
        return
    if payload.startswith("plan|"):
        await query.answer()
        if not update.effective_user:
            return
        form = context.user_data.get("commerce_form")
        if not form or form.get("step") != "choose_plan":
            await query.message.reply_text("申请信息已过期，请重新点击商家入驻。")
            return
        plan_code = payload.split("|", 1)[1]
        if plan_code == "__admin_test__":
            if not await require_admin(update):
                return
            try:
                order = db.create_admin_commerce_test_order(
                    user_id=update.effective_user.id,
                    username=update.effective_user.username,
                    merchant_name=form["merchant_name"],
                    resource_link=form["resource_link"],
                    description=form.get("description", ""),
                )
            except Exception:
                logger.exception("创建管理员免费测试订单失败")
                await query.message.reply_text("❌ 免费测试订单创建失败，请稍后查看 Render 日志。")
                return
            context.user_data.pop("commerce_form", None)
            await query.message.reply_text(
                f"🧪 管理员免费测试订单已创建\n\n订单编号：#{order['id']}\n"
                f"商家：{order['merchant_name']}\n"
                f"套餐：{order['plan_name']}\n金额：0.00 USDT\n"
                "状态：待人工审核（测试隔离）\n\n"
                "此订单不会显示收款地址、不需要转账、不产生收入，也不会发布到频道。\n"
                f"请使用 /test_review {order['id']} approve 或 /test_review {order['id']} reject "
                "模拟审核；模拟审核不会发布广告。"
            )
            return
        try:
            order = db.create_order(
                user_id=update.effective_user.id,
                username=update.effective_user.username,
                merchant_name=form["merchant_name"],
                resource_link=form["resource_link"],
                description=form.get("description", ""),
                plan_code=plan_code,
            )
            db.upsert_user(
                update.effective_user.id,
                update.effective_user.username,
                update.effective_user.first_name,
            )
            plan = next((p for p in db.list_active_plans() if p["code"] == plan_code), None)
            if not plan:
                raise ValueError("套餐已暂停销售。")
        except Exception:
            logger.exception("创建推广订单失败")
            await query.message.reply_text("❌ 创建订单失败，请稍后重试或联系管理员。")
            return
        context.user_data.pop("commerce_form", None)
        context.user_data["awaiting_proof_order_id"] = int(order["id"])
        await query.message.reply_text(
            f"🧾 订单创建成功\n\n订单编号：#{order['id']}\n"
            f"商家：{order['merchant_name']}\n套餐：{order['plan_name']}\n"
            f"应付金额：{Decimal(str(order['amount_usdt'])):.2f} USDT\n"
            f"收款网络：{USDT_NETWORK}\n"
            f"收款地址：\n{USDT_WALLET_ADDRESS}\n\n"
            "请务必使用以上指定网络转账，金额必须准确。转账完成后，"
            "请在本对话发送付款截图（照片），建议在图片说明中填写 TXID:交易哈希。\n"
            "⚠️ 上传截图不代表付款成功；管理员核实链上到账后才会批准订单。"
        )
        return
    if payload.startswith("approve|") or payload.startswith("reject|"):
        await query.answer()
        if not await require_admin(update):
            return
        action, raw_id = payload.split("|", 1)
        if not raw_id.isdigit():
            await query.message.reply_text("订单编号无效。")
            return
        order_id = int(raw_id)
        try:
            if action == "approve":
                current = db.get_order(order_id)
                if current and current.get('is_test_order'):
                    await query.message.reply_text("🧪 这是测试订单，请使用 /test_review 编号 approve|reject；普通批准按钮已禁用，测试订单不会发布。")
                    return
                if not current or current["status"] != "pending_review":
                    await query.message.reply_text("订单不存在，或已经审核过。")
                    return
                if not current.get("payment_proof_file_id"):
                    await query.message.reply_text("❌ 缺少付款凭证，不能批准。")
                    return
                if not current.get("payment_txid"):
                    await query.message.reply_text(
                        f"❌ 订单 #{order_id} 尚未填写 TXID。请先让商家发送：/txid {order_id} 交易哈希"
                    )
                    return
                if (current.get("payment_network") or "").upper() != USDT_NETWORK:
                    await query.message.reply_text("❌ 订单收款网络与当前配置不一致，不能批准。")
                    return
            order = db.review_order(order_id, update.effective_user.id, action == "approve")
            if not order:
                await query.message.reply_text("订单不存在、已审核，或缺少付款审核资料。")
                return
            if action == "reject":
                db.write_audit_log(update.effective_user.id, "reject_order", "order", str(order_id))
                await context.bot.send_message(
                    chat_id=order["user_id"],
                    text=f"订单 #{order_id} 未通过审核。如有疑问，请联系平台客服。",
                )
                await query.message.reply_text(f"已拒绝订单 #{order_id}。")
                return
            if not CHANNEL_ID:
                await query.message.reply_text(
                    f"订单 #{order_id} 已审核通过，但 CHANNEL_ID 未配置，尚未发布。"
                )
                return
            ad_text = (
                f"📢 商家推广｜{order['merchant_name']}\n\n"
                f"{order['description']}\n\n"
                f"🔗 访问入口：{order['resource_link']}\n"
                "（付费推广内容）"
            )
            sent = await context.bot.send_message(chat_id=CHANNEL_ID, text=ad_text)
            plan = next((p for p in db.list_active_plans() if p["code"] == order["plan_code"]), None)
            duration = int(plan["duration_days"]) if plan else 30
            db.record_published_ad(order_id, sent.message_id, duration)
            db.write_audit_log(update.effective_user.id, "approve_and_publish", "order", str(order_id),
                               {"channel_message_id": sent.message_id})
            await context.bot.send_message(
                chat_id=order["user_id"],
                text=f"✅ 订单 #{order_id} 已核实并通过，推广内容已发布到频道。",
            )
            await query.message.reply_text(
                f"✅ 订单 #{order_id} 已批准并发布。频道消息ID：{sent.message_id}"
            )
        except Exception as exc:
            logger.exception("审核/发布订单失败")
            await query.message.reply_text(
                f"审核或发布过程中发生错误：{type(exc).__name__}。请检查订单状态和频道日志，避免重复收款或重复审核。"
            )


async def payment_proof_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.effective_message or not update.effective_message.photo:
        return
    order_id = context.user_data.get("awaiting_proof_order_id")
    if not order_id:
        return
    ready, reason = commerce_ready()
    if not ready:
        await update.effective_message.reply_text("付款凭证暂时无法提交：" + reason)
        return
    photo = update.effective_message.photo[-1]
    caption = update.effective_message.caption or ""
    txid = None
    for line in caption.splitlines():
        if line.strip().upper().startswith("TXID:"):
            txid = line.split(":", 1)[1].strip() or None
    if txid and not re.fullmatch(r"[0-9a-fA-F]{64}", txid):
        await update.effective_message.reply_text(
            "❌ TXID 格式不正确。TRON 交易哈希应为64位十六进制字符，请检查后重新发送截图。"
        )
        return
    if txid and db.txid_is_used(txid):
        await update.effective_message.reply_text(
            "❌ 这个 TXID 已被其他订单使用，不能重复提交。请核对交易哈希。"
        )
        return
    try:
        saved = db.submit_payment_proof(
            int(order_id), update.effective_user.id, photo.file_id, USDT_NETWORK, txid
        )
        if not saved:
            await update.effective_message.reply_text("该订单不存在、已提交凭证或不属于你的账号。")
            context.user_data.pop("awaiting_proof_order_id", None)
            return
        context.user_data.pop("awaiting_proof_order_id", None)
        await update.effective_message.reply_text(
            f"✅ 已收到订单 #{order_id} 的付款凭证，状态变为「待人工审核」。\n"
            "请务必补充64位 TRON TXID："
            f"/txid {order_id} 交易哈希\n"
            "管理员核实链上实际到账、金额和网络后才会批准。"
        )
    except Exception:
        logger.exception("保存付款凭证失败")
        await update.effective_message.reply_text("❌ 保存付款凭证失败，请稍后重试。")


async def submit_proof_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message or not update.effective_user or not context.args:
        await update.effective_message.reply_text("用法：/submitproof 订单编号")
        return
    try:
        order_id = int(context.args[0])
        order = db.get_order(order_id)
        if not order or order["user_id"] != update.effective_user.id or order["status"] != "awaiting_payment":
            await update.effective_message.reply_text("找不到属于你的待付款订单，或订单状态已改变。")
            return
        context.user_data["awaiting_proof_order_id"] = order_id
        await update.effective_message.reply_text(
            f"请现在发送订单 #{order_id} 的付款截图（照片）。"
            "建议在图片说明中写入 TXID:交易哈希。"
        )
    except ValueError:
        await update.effective_message.reply_text("订单编号必须是数字。")
    except Exception:
        logger.exception("准备付款凭证上传失败")
        await update.effective_message.reply_text("❌ 暂时无法读取订单，请稍后重试。")


async def txid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not context.args or len(context.args) < 2:
        await update.effective_message.reply_text("用法：/txid 订单编号 交易哈希")
        return
    if not commerce_ready()[0]:
        await update.effective_message.reply_text("订单功能暂不可用。")
        return
    try:
        order_id = int(context.args[0])
        txid = " ".join(context.args[1:]).strip()
        if not re.fullmatch(r"[0-9a-fA-F]{64}", txid):
            raise ValueError
        if db.txid_is_used(txid, exclude_order_id=order_id):
            await update.effective_message.reply_text("❌ 这个 TXID 已被其他订单使用，不能重复提交。")
            return
        ok = db.attach_txid(order_id, update.effective_user.id, txid)
        await update.effective_message.reply_text(
            "✅ 64位 TRON TXID 已补充。" if ok else "❌ 无法更新：请确认订单属于你、已提交凭证，且 TXID 未被其他订单使用。"
        )
    except ValueError:
        await update.effective_message.reply_text("订单编号或交易哈希格式不正确。")
    except Exception:
        logger.exception("补充交易哈希失败")
        await update.effective_message.reply_text("❌ 更新失败，请稍后重试。")


async def cancel_commerce_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("commerce_form", None)
    context.user_data.pop("resource_form", None)
    context.user_data.pop("awaiting_proof_order_id", None)
    context.user_data.pop("resource_feedback_comment", None)
    context.user_data.pop("resource_report_details", None)
    await update.effective_message.reply_text("已取消当前申请/凭证上传/反馈补充流程；已提交的评分或举报记录会保留。")


async def business_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if not await require_admin(update):
        return
    if not commerce_ready()[0]:
        await update.effective_message.reply_text("商业系统尚未配置完整，无法统计。")
        return
    try:
        stats = db.business_stats()
        confirmed = Decimal(str(stats.get("confirmed_usdt") or 0))
        today_confirmed = Decimal(str(stats.get("today_confirmed_usdt") or 0))
        await update.effective_message.reply_text(
            "📊 商家经营统计（仅管理员可见）\n\n"
            f"订单总数：{stats.get('total_orders', 0)}\n"
            f"今日新增：{stats.get('today_orders', 0)}\n"
            f"待付款：{stats.get('awaiting_payment', 0)}\n"
            f"待人工审核：{stats.get('pending_review', 0)}\n"
            f"已通过／推广中：{stats.get('approved', 0)}\n"
            f"已拒绝：{stats.get('rejected', 0)}\n"
            f"已到期：{stats.get('expired', 0)}\n"
            f"已取消：{stats.get('cancelled', 0)}\n\n"
            f"累计已审核订单金额：{confirmed:.2f} USDT\n"
            f"今日审核通过金额：{today_confirmed:.2f} USDT\n\n"
            "说明：这里只统计已审核通过或已到期订单金额，不代表钱包实时余额；"
            "请以链上实际到账记录和财务账本为准。"
        )
    except Exception:
        logger.exception("生成经营统计失败")
        await update.effective_message.reply_text("❌ 统计失败，请检查 PostgreSQL 连接和日志。")


async def cancel_order_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only cancellation for unpaid orders; never cancel payment-review orders."""
    if not await require_admin(update):
        return
    if not update.effective_message or not update.effective_user:
        return
    if len(context.args) < 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/cancel_order 订单编号 取消原因\n"
            "示例：/cancel_order 9 测试订单清理\n"
            "仅可取消「待付款」订单；待人工审核、已批准或已发布订单不可使用此命令。"
        )
        return
    order_id = int(context.args[0])
    reason = " ".join(context.args[1:]).strip()
    if not reason:
        await update.effective_message.reply_text("请填写取消原因。")
        return
    try:
        current = db.get_order(order_id)
        if not current:
            await update.effective_message.reply_text(f"没有找到订单 #{order_id}。")
            return
        if current["status"] == "pending_review":
            await update.effective_message.reply_text(
                f"⚠️ 订单 #{order_id} 已进入待人工审核。付款可能已经到账，"
                "为避免误取消真实付款，本命令不允许取消待审核订单。请先核实链上资金并按财务流程处理。"
            )
            return
        if current["status"] != "awaiting_payment":
            await update.effective_message.reply_text(
                f"订单 #{order_id} 当前状态为「{order_status_label(current['status'])}」，"
                "只有待付款订单可以通过此命令取消。"
            )
            return
        cancelled = db.cancel_unpaid_order(order_id, update.effective_user.id, reason)
        if not cancelled:
            await update.effective_message.reply_text(
                f"订单 #{order_id} 状态已发生变化或已被处理，请重新查询后再操作。"
            )
            return
        await update.effective_message.reply_text(
            f"✅ 已取消待付款订单 #{order_id}\n"
            f"商家：{cancelled['merchant_name']}\n"
            f"原因：{reason}\n"
            "已记录管理员操作日志。"
        )
        try:
            await context.bot.send_message(
                chat_id=int(cancelled["user_id"]),
                text=f"订单 #{order_id} 已由平台管理员取消。原因：{reason}",
            )
        except Exception:
            logger.exception("通知订单用户取消结果失败：订单 #%s", order_id)
    except Exception:
        logger.exception("管理员取消订单失败：订单 #%s", order_id)
        await update.effective_message.reply_text("❌ 取消订单失败，请检查数据库日志。")


async def test_payment_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only simulation; requires an unpaid order explicitly labelled as a test."""
    if not await require_admin(update):
        return
    if not update.effective_message or not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/test_payment 测试订单编号\n仅接受商家名称或介绍含‘测试’的待付款订单；不会模拟真实到账。"
        )
        return
    try:
        order_id = int(context.args[0])
        order = db.mark_test_order_pending_review(order_id)
        if not order:
            await update.effective_message.reply_text(
                "❌ 未能启动模拟审核。请确认订单仍为待付款，且商家名称或推广介绍中包含‘测试’。"
            )
            return
        await update.effective_message.reply_text(
            f"🧪 已将测试订单 #{order_id} 转入模拟待审核。\n"
            "没有提交付款截图、没有 TXID、没有发生转账；此订单不会发布到频道，也不会计入真实收入。\n\n"
            f"请执行：/test_review {order_id} approve 或 /test_review {order_id} reject"
        )
        await context.bot.send_message(chat_id=order['user_id'],
            text=f"🧪 测试订单 #{order_id} 已进入模拟审核流程。此状态不代表付款到账。")
    except Exception:
        logger.exception("创建模拟付款审核失败")
        await update.effective_message.reply_text("❌ 模拟审核启动失败，请检查数据库日志。")


async def test_review_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only simulated decision, explicitly separated from real approve/publish."""
    if not await require_admin(update):
        return
    if not update.effective_message or len(context.args) != 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/test_review 测试订单编号 approve|reject\n仅作用于 /test_payment 标记的测试订单。"
        )
        return
    decision = context.args[1].lower()
    if decision not in ('approve', 'reject'):
        await update.effective_message.reply_text("第二个参数只能是 approve 或 reject。")
        return
    order_id = int(context.args[0])
    try:
        order = db.review_test_order(order_id, update.effective_user.id, decision == 'approve')
        if not order:
            await update.effective_message.reply_text("❌ 找不到处于待审核状态的测试订单，或该订单不是测试订单。")
            return
        outcome = '模拟批准' if decision == 'approve' else '模拟拒绝'
        await update.effective_message.reply_text(
            f"🧪 订单 #{order_id} 已完成{outcome}。\n"
            "本次没有真实收款、没有发布频道广告、不会计入真实营业收入。")
        await context.bot.send_message(chat_id=order['user_id'],
            text=f"🧪 测试订单 #{order_id} 的模拟审核结果：{outcome}。\n此结果不代表真实付款，也没有发布广告。")
    except Exception:
        logger.exception("模拟订单审核失败：订单 #%s", order_id)
        await update.effective_message.reply_text("❌ 模拟审核失败，请检查数据库日志。")


async def test_renew_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only, zero-value renewal simulation for the dedicated expiry test order."""
    if not await require_admin(update):
        return
    if not update.effective_message or not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/test_renew 已到期的自动下架测试订单编号\n"
            "例如：/test_renew 14\n"
            "只接受金额为0、商家为‘自动下架测试’且状态已到期的测试订单。"
        )
        return
    try:
        source_id = int(context.args[0])
        test_order = db.create_test_renewal_order(source_id, update.effective_user.id)
        if not test_order:
            await update.effective_message.reply_text(
                "❌ 续费测试未创建。请确认原订单是已到期的‘自动下架测试’订单，且金额为0。"
            )
            return
        await update.effective_message.reply_text(
            "🧪 模拟续费测试记录已创建\n\n"
            f"测试续费记录：#{test_order['id']}\n"
            f"原到期订单：#{source_id}\n"
            f"套餐：{test_order['plan_name']}\n"
            "金额：0.00 USDT（TEST ONLY）\n"
            "状态：已隔离并标记取消\n\n"
            "没有真实收款、没有钱包付款要求、没有TXID、没有发布频道广告；"
            "此测试记录不会阻止商家以后正常续费，也不计入经营统计。\n"
            f"查询结果：/test_renew_status {test_order['id']}"
        )
    except ValueError as exc:
        await update.effective_message.reply_text("❌ " + str(exc))
    except Exception:
        logger.exception("模拟续费测试创建失败")
        await update.effective_message.reply_text("❌ 模拟续费测试失败，请检查 Render 日志。")


async def test_renew_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only lookup for an isolated test-renewal record."""
    if not await require_admin(update):
        return
    if not update.effective_message or not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/test_renew_status 测试续费记录编号")
        return
    try:
        test_order = db.get_test_renewal_order(int(context.args[0]))
        if not test_order:
            await update.effective_message.reply_text("❌ 未找到该模拟续费测试记录。")
            return
        await update.effective_message.reply_text(
            f"🧪 模拟续费记录 #{test_order['id']}\n"
            f"原订单：#{test_order['renewal_of_order_id']}\n"
            f"套餐：{test_order['plan_name']}\n"
            f"金额：{Decimal(str(test_order['amount_usdt'])):.2f} USDT\n"
            f"状态：{order_status_label(test_order['status'])}\n"
            f"收款标记：{test_order['payment_network']}\n\n"
            "测试记录已隔离：无真实收款、无TXID、无频道广告。"
        )
    except Exception:
        logger.exception("读取模拟续费测试状态失败")
        await update.effective_message.reply_text("❌ 查询测试记录失败，请检查 Render 日志。")

async def all_orders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show recent real (non-test) orders to the sole administrator."""
    if not await require_admin(update):
        return
    if not commerce_ready()[0]:
        await update.effective_message.reply_text("商业系统尚未配置完整，无法读取订单。")
        return
    try:
        orders = db.list_real_orders(limit=50)
        if not orders:
            await update.effective_message.reply_text("目前没有真实订单记录（测试订单已排除）。")
            return
        lines = [f"📋 最近真实订单（最多显示50笔；测试订单已排除，共 {len(orders)} 笔）：", ""]
        for item in orders:
            username = f"@{item['username']}" if item.get("username") else "未设置"
            network = item.get("payment_network") or "未填写"
            lines.append(
                f"订单 #{item['id']}｜{order_status_label(item['status'])}\n"
                f"商家：{item['merchant_name']}\n"
                f"套餐：{item['plan_name']}｜{Decimal(str(item['amount_usdt'])):.2f} USDT\n"
                f"用户：{username}\n"
                f"付款网络：{network}\n"
                f"TXID：{'已填写' if item.get('has_txid') else '未填写'}\n"
                f"创建时间：{format_order_time(item.get('created_at'))}\n"
                f"详情：/order {item['id']}"
            )
        await reply_long_text(update, "\n\n".join(lines))
    except Exception:
        logger.exception("读取全部真实订单失败")
        await update.effective_message.reply_text("❌ 读取订单失败，请检查 Render 日志。")


async def pending_orders_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not commerce_ready()[0]:
        await update.effective_message.reply_text("商业系统尚未配置完整，无法读取订单。")
        return
    try:
        orders = db.list_pending_orders()
        if not orders:
            await update.effective_message.reply_text("目前没有待审核订单。")
            return
        for order in orders:
            if order.get('is_test_order'):
                body = (
                    f"🧪 测试订单待模拟审核 #{order['id']}\n"
                    f"商家：{order['merchant_name']}\n金额标记：{Decimal(str(order['amount_usdt'])):.2f} USDT（仅测试，不代表收款）\n"
                    "没有真实付款凭证或 TXID。\n"
                    f"模拟批准：/test_review {order['id']} approve\n"
                    f"模拟拒绝：/test_review {order['id']} reject\n"
                    "此订单不会发布频道广告，也不会计入真实收入。"
                )
                await update.effective_message.reply_text(body)
                continue
            body = (
                f"🧾 待审核订单 #{order['id']}\n"
                f"商家：{order['merchant_name']}\n"
                f"用户ID：{order['user_id']}｜用户名：@{order['username'] or '无'}\n"
                f"套餐：{order['plan_name']}｜金额：{Decimal(str(order['amount_usdt'])):.2f} USDT\n"
                f"网络：{order['payment_network'] or '未记录'}\n"
                f"TXID：{order['payment_txid'] or '未填写'}\n"
                f"链接：{order['resource_link']}\n"
                f"介绍：{order['description'] or '无'}\n\n"
                "请核实区块链实际到账金额、网络和交易状态后再审核。"
            )
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ 核实到账并批准", callback_data=f"approve|{order['id']}"),
                InlineKeyboardButton("❌ 拒绝", callback_data=f"reject|{order['id']}"),
            ]])
            if order["payment_proof_file_id"]:
                await context.bot.send_photo(
                    chat_id=update.effective_user.id,
                    photo=order["payment_proof_file_id"],
                    caption=body[:1024],
                    reply_markup=keyboard,
                )
            else:
                await update.effective_message.reply_text(body, reply_markup=keyboard)
    except Exception:
        logger.exception("读取待审核订单失败")
        await update.effective_message.reply_text("❌ 读取订单失败，请检查数据库连接。")


async def commerce_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    ready, reason = commerce_ready()
    try:
        if os.getenv("DATABASE_URL", "").strip():
            # Retry schema initialization from the admin diagnostic command.
            db.init_db()
            plans = db.list_active_plans()
            db_status = f"可连接，已开放 {len(plans)} 个套餐"
        else:
            db_status = "未配置"
    except Exception as exc:
        # This command is admin-only; include the server's useful error detail,
        # but never print DATABASE_URL or credentials.
        detail = " ".join(str(exc).split())[:300]
        db_status = f"连接失败（{type(exc).__name__}: {detail}）"
    await update.effective_message.reply_text(
        "🛠 商业系统状态\n\n"
        f"PostgreSQL：{db_status}\n"
        f"收款网络：{USDT_NETWORK or '尚未配置'}\n"
        f"收款地址：{'已配置' if USDT_WALLET_ADDRESS else '尚未配置'}\n"
        f"频道：{'已配置' if CHANNEL_ID else '尚未配置'}\n"
        f"商家下单：{'可用' if ready else '暂不可用：' + reason}"
    )


async def channel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not CHANNEL_ID:
        await update.effective_message.reply_text(
            "❌ 尚未设置 CHANNEL_ID。请在 Render Environment 中设置为 @sou261315。"
        )
        return
    try:
        chat = await context.bot.get_chat(CHANNEL_ID)
        bot_user = await context.bot.get_me()
        member = await context.bot.get_chat_member(chat.id, bot_user.id)
        status = getattr(member, "status", "unknown")
        can_post = status == "creator" or bool(getattr(member, "can_post_messages", False))
        can_delete = status == "creator" or bool(getattr(member, "can_delete_messages", False))
        text = (
            "📡 频道连接检查\n\n"
            f"频道：{getattr(chat, 'title', CHANNEL_ID)}\n"
            f"频道ID：{chat.id}\n"
            f"Bot状态：{status}\n"
            f"发布消息权限：{'✅ 已开启' if can_post else '❌ 未开启'}\n"
            f"删除消息权限：{'✅ 已开启' if can_delete else '⚠️ 未确认/未开启'}"
        )
        await update.effective_message.reply_text(text)
    except Exception as exc:
        logger.exception("频道连接检查失败")
        await update.effective_message.reply_text(
            "❌ 无法访问频道。请确认 CHANNEL_ID=@sou261315，"
            "并确认 @bqyc_bot 已加入频道管理员。\n"
            f"错误类型：{type(exc).__name__}"
        )


async def post_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not CHANNEL_ID:
        await update.effective_message.reply_text("❌ 尚未设置 CHANNEL_ID。")
        return
    message = " ".join(context.args).strip()
    if not message:
        await update.effective_message.reply_text(
            "用法：/post 这里填写要发布到频道的内容"
        )
        return
    try:
        sent = await context.bot.send_message(chat_id=CHANNEL_ID, text=message)
        await update.effective_message.reply_text(
            f"✅ 频道发布成功！\n频道消息ID：{sent.message_id}"
        )
    except Exception as exc:
        logger.exception("频道发布失败")
        await update.effective_message.reply_text(
            "❌ 发布失败，请先使用 /channel 检查频道权限。\n"
            f"错误类型：{type(exc).__name__}"
        )


async def delete_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if not CHANNEL_ID:
        await update.effective_message.reply_text("❌ 尚未设置 CHANNEL_ID。")
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "用法：/delete_post 消息ID\n请填写 /post 发布成功后返回的消息ID。"
        )
        return
    message_id = int(context.args[0])
    try:
        await context.bot.delete_message(chat_id=CHANNEL_ID, message_id=message_id)
        await update.effective_message.reply_text(f"✅ 已删除频道消息：{message_id}")
    except Exception as exc:
        logger.exception("删除频道消息失败")
        await update.effective_message.reply_text(
            "❌ 删除失败，请确认消息ID正确，并检查 Bot 的删除消息权限。\n"
            f"错误类型：{type(exc).__name__}"
        )


async def test_expiry_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Publish a zero-value test post and register it for automatic expiry cleanup."""
    if not await require_admin(update):
        return
    if not CHANNEL_ID:
        await update.effective_message.reply_text("❌ 尚未设置 CHANNEL_ID。")
        return
    if not os.getenv("DATABASE_URL", "").strip():
        await update.effective_message.reply_text("❌ 尚未配置 DATABASE_URL，不能登记测试广告。")
        return
    try:
        sent = await context.bot.send_message(
            chat_id=CHANNEL_ID,
            text="🧪【自动下架测试】此消息由搜搜导航机器人生成，将在约90秒后自动删除。无需付款。",
        )
    except Exception as exc:
        logger.exception("自动下架测试消息发布失败")
        await update.effective_message.reply_text(f"❌ 测试消息发布失败：{type(exc).__name__}")
        return

    try:
        order_id = db.create_expiry_test_ad(
            user_id=update.effective_user.id,
            message_id=sent.message_id,
            duration_seconds=90,
        )
    except Exception as exc:
        logger.exception("登记自动下架测试广告失败")
        try:
            await context.bot.delete_message(chat_id=CHANNEL_ID, message_id=sent.message_id)
        except Exception:
            logger.exception("清理未登记成功的测试消息失败")
        await update.effective_message.reply_text(
            f"❌ 测试广告登记失败，已尝试清理频道测试消息。错误类型：{type(exc).__name__}"
        )
        return

    await update.effective_message.reply_text(
        "✅ 自动下架测试已创建！\n"
        f"测试订单编号：#{order_id}\n"
        f"频道消息ID：{sent.message_id}\n"
        "预计90秒后到期；定时任务每5分钟检查一次，因此请等待下一轮检查。\n"
        "测试期间请勿手动删除频道消息。"
    )


async def test_reminder_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a clearly marked simulated expiry reminder to the invoking superadmin only."""
    if not await require_admin(update):
        return
    if not update.effective_user or not update.effective_message:
        return

    simulated_text = (
        "🧪【到期提醒测试｜模拟消息】\n\n"
        "⏰ 推广到期提醒（测试）\n"
        "商家：测试商家（模拟数据）\n"
        "订单：#TEST-REMINDER\n"
        "预计到期时间：模拟为24小时内\n\n"
        "请提前安排续费。真实订单到期并完成下架后，可发送：\n"
        "/renew 订单编号\n"
        "创建续费订单。续费仍需付款凭证和管理员核实到账。\n\n"
        "说明：这是一条管理员测试消息，不读取或修改真实订单，不会通知任何商家，也不会触发付款或下架。"
    )
    try:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text=simulated_text,
        )
        await update.effective_message.reply_text(
            "✅ 测试提醒已发送到你的管理员私聊。请打开与机器人的私聊查看。"
        )
        logger.info("管理员 %s 执行了模拟到期提醒测试。", update.effective_user.id)
    except Exception:
        logger.exception("发送管理员模拟到期提醒失败")
        await update.effective_message.reply_text(
            "❌ 测试提醒发送失败。请先打开机器人私聊并发送 /start，再重新执行 /test_reminder。"
        )



async def create_real_reminder_test_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create a scheduler-backed private test reminder for the superadmin."""
    if not await require_admin(update):
        return
    if not update.effective_user or not update.effective_message:
        return
    try:
        case = db.create_reminder_test_case(update.effective_user.id)
        await update.effective_message.reply_text(
            "✅ 已创建定时提醒测试记录（不是商业订单）\n"
            f"测试编号：{case['id']}\n"
            "预计触发：约12小时后到期，提醒任务每5分钟检查一次。\n"
            "提醒只会发送给你的管理员账号，不会通知商家，不会计入收入，也不会发布或下架频道消息。\n"
            "可用 /cleanup_reminder_test 清理所有尚未处理的提醒测试记录。"
        )
        logger.info("管理员 %s 创建定时到期提醒测试记录 #%s", update.effective_user.id, case["id"])
    except Exception:
        logger.exception("创建定时提醒测试记录失败")
        await update.effective_message.reply_text("❌ 创建失败，请检查 Render Logs。")


async def cleanup_reminder_test_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remove only reminder test cases owned by the invoking superadmin."""
    if not await require_admin(update):
        return
    if not update.effective_user or not update.effective_message:
        return
    try:
        count = db.cleanup_reminder_test_cases(update.effective_user.id)
        await update.effective_message.reply_text(f"✅ 已清理 {count} 条属于你的提醒测试记录。")
        logger.info("管理员 %s 清理提醒测试记录 %s 条", update.effective_user.id, count)
    except Exception:
        logger.exception("清理提醒测试记录失败")
        await update.effective_message.reply_text("❌ 清理失败，请检查 Render Logs。")


async def expiry_reminder_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Notify each merchant once when an approved promotion is within 24 hours of expiry."""
    if not os.getenv("DATABASE_URL", "").strip():
        return
    try:
        due_orders = db.list_orders_due_for_reminder(limit=100)
    except Exception:
        logger.exception("读取即将到期订单失败；下一轮任务会重试。")
        return

    for order in due_orders:
        order_id = int(order["id"])
        is_test = bool(order.get("is_test", False))
        try:
            expires_at = format_order_time(order.get("expires_at"))
            if is_test:
                message_text = (
                    "🧪【真实定时任务测试提醒】\n\n"
                    "⏰ 推广到期提醒（测试记录）\n"
                    f"商家：{order['merchant_name']}\n"
                    f"测试编号：{abs(order_id)}\n"
                    f"模拟到期时间：{expires_at}\n\n"
                    "这条消息由 Render 每5分钟运行的到期提醒任务从 PostgreSQL 测试表读取并发送。"
                    "它不是商业订单，不涉及付款、收入统计、频道发布或自动下架。"
                )
            else:
                message_text = (
                    f"⏰ 推广到期提醒\n\n"
                    f"商家：{order['merchant_name']}\n"
                    f"订单：#{order_id}\n"
                    f"预计到期时间：{expires_at}\n\n"
                    "请提前安排续费。推广到期并完成下架后，可发送：\n"
                    f"/renew {order_id}\n"
                    "创建续费订单。续费仍需付款凭证和管理员核实到账。"
                )
            await context.bot.send_message(chat_id=int(order["user_id"]), text=message_text)
            db.mark_expiry_reminder_sent(order_id)
            logger.info("%s #%s 的24小时到期提醒已发送。", "提醒测试" if is_test else "订单", abs(order_id))
        except Exception:
            logger.exception("订单 #%s 到期提醒发送失败；后续任务会重试。", order_id)


async def expire_ads_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Delete published channel ads after expiry; failed transient deletes are retried next run."""
    if not os.getenv("DATABASE_URL", "").strip() or not CHANNEL_ID:
        return
    try:
        expired_ads = db.list_expired_ads(limit=50)
    except Exception:
        logger.exception("读取待下架广告失败；下次定时任务会重试。")
        return

    for ad in expired_ads:
        order_id = int(ad["order_id"])
        message_id = int(ad["channel_message_id"])
        try:
            await context.bot.delete_message(chat_id=CHANNEL_ID, message_id=message_id)
        except BadRequest as exc:
            if "message to delete not found" not in str(exc).lower():
                logger.exception("广告订单 #%s 删除失败，保留待处理状态。", order_id)
                continue
        except Exception:
            logger.exception("广告订单 #%s 下架时发生临时错误，将稍后重试。", order_id)
            continue

        try:
            db.mark_ad_expired(order_id)
            logger.info("广告订单 #%s 已到期并完成下架，频道消息ID=%s。", order_id, message_id)
        except Exception:
            logger.exception("广告订单 #%s 已删除频道消息，但数据库状态更新失败；下次任务会重试。", order_id)


async def expiry_notice_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send a durable post-removal renewal notice once the channel ad is expired."""
    if not os.getenv("DATABASE_URL", "").strip():
        return
    try:
        due = db.list_expired_orders_pending_notice(limit=50)
    except Exception:
        logger.exception("读取待发送的到期下架通知失败；下次任务会重试。")
        return
    for order in due:
        order_id = int(order["id"])
        try:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("♻️ 立即续费", callback_data=f"renew_expired|{order_id}")
            ]])
            await context.bot.send_message(
                chat_id=int(order["user_id"]),
                text=(
                    "📭【推广已到期并完成下架】\n\n"
                    f"商家：{order['merchant_name']}\n"
                    f"原订单：#{order_id}\n"
                    f"原套餐：{order['plan_name']}\n"
                    f"下架时间：{format_order_time(order.get('updated_at'))}\n\n"
                    "你的推广内容已从频道移除。如需继续推广，可点击下方按钮创建续费订单。"
                    "续费需重新付款并提交凭证，管理员人工核实到账后才会重新发布。"
                ),
                reply_markup=keyboard,
            )
            if db.mark_expiry_notice_sent(order_id):
                logger.info("已向商家发送订单 #%s 的到期下架续费通知。", order_id)
        except Exception:
            logger.exception("订单 #%s 的到期下架续费通知发送失败；后续任务会重试。", order_id)


async def recommendations_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show a transparent, weighted ranking of currently valid directory entries."""
    del context
    groups = [
        item for item in DATA.get("groups", [])
        if is_valid_link(str(item.get("link") or "").strip())
    ]
    if not groups:
        await update.effective_message.reply_text("目前没有可推荐的有效资源。")
        return
    ids = [str(item.get("directory_id") or item.get("id") or "") for item in groups]
    featured_ids = [str(value) for value in DATA.get("featured_ids", [])]
    try:
        scores = db.list_recommendation_scores(ids, featured_ids)
        score_map = {str(row["directory_id"]): row for row in scores}
    except Exception:
        logger.exception("读取加权推荐排行失败")
        await update.effective_message.reply_text("推荐排行暂时不可用，请稍后重试。")
        return
    groups.sort(
        key=lambda item: int(score_map.get(
            str(item.get("directory_id") or item.get("id") or ""), {}
        ).get("score", 0)),
        reverse=True,
    )
    lines = ["⭐ 综合推荐榜（当前有效资源）", "",
             "综合近期点击、用户评分、评价数量及首页精选权重计算；仅供发现资源参考。", ""]
    for index, item in enumerate(groups[:10], start=1):
        key = str(item.get("directory_id") or item.get("id") or "")
        metric = score_map.get(key, {})
        lines.append(
            f"{index}. {record_name(item, index)}\n"
            f"分类：{item.get('category') or '未分类'}｜推荐分：{metric.get('score', 0)}/100\n"
            f"近7天点击：{metric.get('click_7d', 0)}｜近30天点击：{metric.get('click_30d', 0)}\n"
            f"用户评分：{float(metric.get('rating_avg') or 0):.2f}/5"
            f"（{metric.get('rating_count', 0)}条）\n"
            f"链接：{str(item.get('link') or '')}"
        )
    await reply_long_text(update, "\n\n".join(lines))


async def recommendation_weights_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    keys = ["click_7d", "click_30d", "rating_avg", "rating_count", "featured"]
    try:
        if context.args:
            if len(context.args) != 5:
                await update.effective_message.reply_text(
                    "用法：/recommendweights 近7天点击权重 近30天点击权重 平均评分权重 评价数量权重 精选权重\n"
                    "例如：/recommendweights 1 0.25 2 0.5 10"
                )
                return
            try:
                values = [float(value) for value in context.args]
            except ValueError:
                await update.effective_message.reply_text("权重必须是数字。")
                return
            weights = dict(zip(keys, values))
            db.update_recommendation_weights(update.effective_user.id, weights)
            await update.effective_message.reply_text("✅ 推荐权重已更新，并写入管理员审计日志。")
        current = db.get_recommendation_weights()
        await update.effective_message.reply_text(
            "⚙️ 当前推荐权重（仅管理员可见）\n\n"
            f"近7天点击：{current['click_7d']}\n"
            f"近30天点击：{current['click_30d']}\n"
            f"平均评分：{current['rating_avg']}\n"
            f"评价数量：{current['rating_count']}\n"
            f"首页精选：{current['featured']}\n\n"
            "修改示例：/recommendweights 1 0.25 2 0.5 10\n"
            "所有权重范围：0–1000。"
        )
    except Exception:
        logger.exception("读取或更新推荐权重失败")
        await update.effective_message.reply_text("❌ 推荐权重操作失败，请检查数据库和日志。")


async def resubmit_resource_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user:
        return
    parts = parse_pipe_args(context)
    if len(parts) < 5 or not parts[0].isdigit() or not all(parts[1:4]):
        await update.effective_message.reply_text(
            "用法：/resubmitresource 申请编号|分类|名称|链接|介绍\n"
            "仅原申请人可修改仍在待审核状态的申请。"
        )
        return
    resource_id = int(parts[0])
    category, name, link = parts[1:4]
    description = "|".join(parts[4:])
    if not is_valid_link(link):
        await update.effective_message.reply_text("链接必须是有效的 http:// 或 https:// 地址。")
        return
    try:
        updated = db.update_pending_resource(
            resource_id, update.effective_user.id, category=category,
            name=name, link=link, description=description
        )
        if not updated:
            await update.effective_message.reply_text(
                "无法修改：申请不存在、已处理，或你不是原申请人。"
            )
            return
        await update.effective_message.reply_text(
            f"✅ 申请 #{resource_id} 已更新并重新提交，仍处于待审核状态。"
        )
        if ADMIN_USER_ID is not None:
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"📨 资源申请 #{resource_id} 已由申请人修改。\n"
                         f"名称：{name}\n分类：{category}\n"
                         f"请使用 /pendingresources 重新审核。"
                )
            except Exception:
                logger.info("申请修改后的管理员通知发送失败：resource_id=%s", resource_id)
    except ValueError as exc:
        await update.effective_message.reply_text("❌ " + str(exc))
    except Exception:
        logger.exception("申请人修改资源失败")
        await update.effective_message.reply_text("❌ 修改失败，请稍后重试。")


async def request_resource_changes_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    if len(context.args) < 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text("用法：/requestchanges 申请编号 修改要求")
        return
    resource_id = int(context.args[0])
    note = " ".join(context.args[1:]).strip()
    try:
        item = db.request_resource_changes(resource_id, update.effective_user.id, note)
        if not item:
            await update.effective_message.reply_text("没有找到待审核申请，或它已被处理。")
            return
        message = (
            f"📝 资源申请 #{resource_id} 已标记为需要修改。\n"
            f"资源：{item['name']}\n要求：{note}\n"
            "申请仍保留在待审核队列中，修改后由管理员再次审核。"
        )
        await update.effective_message.reply_text(message)
        if item.get("created_by"):
            try:
                await context.bot.send_message(
                    chat_id=int(item["created_by"]),
                    text=(
                        f"你的资源收录申请 #{resource_id} 需要补充或修改：\n"
                        f"{note}\n\n请根据要求联系管理员修改，当前申请尚未通过。"
                    ),
                )
            except Exception:
                logger.info("资源修改要求通知未能发送：resource_id=%s", resource_id)
    except ValueError as exc:
        await update.effective_message.reply_text("❌ " + str(exc))
    except Exception:
        logger.exception("记录资源修改要求失败")
        await update.effective_message.reply_text("❌ 操作失败，请检查数据库和日志。")


async def check_links_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only bounded Telegram-link check; never removes or disables resources."""
    if not await require_admin(update):
        return
    if len(context.args) > 2:
        await update.effective_message.reply_text("用法：/checklinks [数量1-20] [起始序号]")
        return
    raw_limit = context.args[0] if context.args else "10"
    raw_start = context.args[1] if len(context.args) > 1 else "1"
    if not raw_limit.isdigit() or not 1 <= int(raw_limit) <= 20 or not raw_start.isdigit() or int(raw_start) < 1:
        await update.effective_message.reply_text("用法：/checklinks [数量1-20] [起始序号]")
        return
    start_index = int(raw_start)
    items = DATA.get("groups", [])[start_index - 1:start_index - 1 + int(raw_limit)]
    if not items:
        await update.effective_message.reply_text("指定范围内没有资源。")
        return
    await update.effective_message.reply_text(
        f"🔎 开始检查目录第 {start_index}–{start_index + len(items) - 1} 条资源。"
        "仅检查 Telegram 公共链接；其他域名会标记为 blocked，不会自动下架或删除。"
    )
    semaphore = asyncio.Semaphore(4)

    async def run_check(item: dict[str, Any], index: int) -> tuple[dict[str, Any], str, dict[str, Any]]:
        link = str(item.get("link") or item.get("链接") or "").strip()
        if not link:
            return item, str(item.get("directory_id") or item.get("id") or index), {
                "result": "blocked", "http_status": None, "error_summary": "没有填写链接"
            }
        async with semaphore:
            result = await asyncio.to_thread(check_telegram_link, link)
        return item, str(item.get("directory_id") or item.get("id") or index), result

    checked = await asyncio.gather(*[
        run_check(item, start_index + offset)
        for offset, item in enumerate(items)
    ])
    counts = {"reachable": 0, "unreachable": 0, "blocked": 0, "error": 0, "unknown": 0}
    lines = ["🔎 资源链接检查结果", ""]
    for offset, (item, directory_id, result) in enumerate(checked):
        link = str(item.get("link") or item.get("链接") or "").strip()
        try:
            db.record_resource_link_check(
                directory_id, link or "(empty)", result["result"],
                result.get("http_status"), result.get("error_summary", "")
            )
        except Exception:
            logger.exception("保存资源链接检查结果失败：directory_id=%s", directory_id)
            result["result"] = "error"
            result["error_summary"] = "检查结果保存失败"
        counts[result["result"]] = counts.get(result["result"], 0) + 1
        labels = {
            "reachable": "可访问", "unreachable": "无法访问",
            "blocked": "已阻止/不支持", "error": "检查错误", "unknown": "未知",
        }
        lines.append(
            f"{start_index + offset}. {record_name(item, start_index + offset)}（编号 {directory_id}）\\n"
            f"结果：{labels.get(result['result'], result['result'])}"
            + (f"｜HTTP {result['http_status']}" if result.get("http_status") else "")
            + (f"\\n说明：{result['error_summary']}" if result.get("error_summary") else "")
        )
    lines.extend([
        "",
        "汇总：" + "｜".join(f"{key} {value}" for key, value in counts.items()),
        "注意：链接检查只是技术信号；不会自动认定诈骗、不会自动删除或下架资源。"
    ])
    await reply_long_text(update, "\\n\\n".join(lines))


async def link_health_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_admin(update):
        return
    try:
        rows = db.list_recent_resource_link_checks(30)
        if not rows:
            await update.effective_message.reply_text("目前没有链接检查记录。先运行 /checklinks。")
            return
        lines = ["📋 最近链接检查记录（最多30条）", ""]
        for row in rows:
            checked = row["checked_at"].strftime("%Y-%m-%d %H:%M") if hasattr(row["checked_at"], "strftime") else str(row["checked_at"])
            lines.append(
                f"资源编号：{row.get('directory_id') or '未关联'}｜结果：{row['result']}\n"
                f"链接：{row['checked_url']}\n"
                f"HTTP：{row.get('http_status') or '无'}｜时间：{checked}"
                + (f"\n说明：{row['error_summary']}" if row.get("error_summary") else "")
            )
        await reply_long_text(update, "\n\n".join(lines))
    except Exception:
        logger.exception("读取资源链接检查记录失败")
        await update.effective_message.reply_text("❌ 读取链接检查记录失败，请检查数据库和日志。")


async def post_init(application: Application) -> None:
    """Register Telegram command menus and scheduled jobs after startup."""
    public_commands = [
        BotCommand("start", "打开导航首页"),
        BotCommand("index", "打开分类目录"),
        BotCommand("list", "查看全部索引"),
        BotCommand("search", "搜索关键词"),
        BotCommand("help", "使用帮助"),
        BotCommand("faq", "查看常见问题"),
        BotCommand("report", "举报可疑群消息"),
        BotCommand("rules", "查看官方群规"),
        BotCommand("advertise", "商家推广申请"),
        BotCommand("myorders", "查看我的订单"),
        BotCommand("submitresource", "提交资源收录申请"),
        BotCommand("recommend", "查看综合推荐榜"),
        BotCommand("chatid", "查看当前群组 ID"),
    ]
    try:
        await application.bot.set_my_commands(public_commands, scope=BotCommandScopeDefault())
        # Give this group its own public menu and a separate admin-only menu.
        official_group_id = -1005635040488
        await application.bot.set_my_commands(
            public_commands, scope=BotCommandScopeChat(chat_id=official_group_id)
        )
        group_admin_commands = public_commands + [
            BotCommand("adminhelp", "管理员命令说明"),
            BotCommand("groupstats", "查看交流群状态"),
            BotCommand("groupactivity", "查看群活跃统计"),
            BotCommand("grouptop", "查看群活跃排行榜"),
            BotCommand("warn", "警告成员（先回复其消息）"),
            BotCommand("warnings", "查看成员警告记录（回复其消息）"),
            BotCommand("warnsettings", "查看警告与自动禁言规则"),
            BotCommand("setwarnrule", "设置警告阈值和自动禁言"),
            BotCommand("mute", "禁言成员（先回复其消息）"),
            BotCommand("unmute", "解除成员禁言（回复其消息）"),
            BotCommand("ban", "封禁成员（先回复其消息）"),
            BotCommand("unban", "解除成员封禁（回复其消息）"),
            BotCommand("antispam", "查看或设置群反垃圾"),
            BotCommand("groupnotice", "发布群公告"),
            BotCommand("groupaudit", "查看群管理操作记录"),
            BotCommand("groupreports", "查看待审核群消息举报"),
            BotCommand("groupreportdetail", "查看群消息举报详情"),
            BotCommand("groupreportreview", "审核群消息举报"),
            BotCommand("welcomesettings", "查看新人欢迎设置"),
            BotCommand("welcometoggle", "开关新人欢迎"),
            BotCommand("welcomerulestoggle", "开关欢迎语群规入口"),
            BotCommand("welcometext", "设置新人欢迎语"),
            BotCommand("pinrules", "发布并置顶群规"),
            BotCommand("announce", "发布并置顶群公告"),
            BotCommand("announce_edit", "修改群公告"),
            BotCommand("announce_delete", "删除群公告"),
        ]
        if ADMIN_USER_ID is not None:
            await application.bot.set_my_commands(
                group_admin_commands,
                scope=BotCommandScopeChatMember(
                    chat_id=official_group_id, user_id=ADMIN_USER_ID
                ),
            )
        await application.bot.set_my_commands(
            group_admin_commands,
            scope=BotCommandScopeChatAdministrators(chat_id=official_group_id),
        )
        if ADMIN_USER_ID is not None:
            admin_commands = public_commands + [
                BotCommand("adminhelp", "管理员命令说明"),
                BotCommand("groupstats", "查看交流群状态"),
                BotCommand("groupactivity", "查看群活跃统计"),
                BotCommand("grouptop", "查看群活跃排行榜"),
                BotCommand("warn", "警告群成员（回复消息）"),
                BotCommand("warnsettings", "查看群警告规则"),
                BotCommand("setwarnrule", "设置警告阈值和自动禁言"),
                BotCommand("mute", "禁言群成员（回复消息）"),
                BotCommand("unmute", "解除群成员禁言"),
                BotCommand("ban", "封禁群成员（回复消息）"),
                BotCommand("unban", "解除成员封禁"),
                BotCommand("groupnotice", "发布并置顶群公告"),
                BotCommand("groupaudit", "查看群管理操作记录"),
                BotCommand("groupreports", "查看待审核群消息举报"),
                BotCommand("groupreportdetail", "查看群消息举报详情"),
                BotCommand("groupreportreview", "审核群消息举报"),
                BotCommand("welcomesettings", "查看欢迎语设置"),
                BotCommand("welcometoggle", "开关新成员欢迎"),
                BotCommand("welcomerulestoggle", "开关欢迎语群规入口"),
                BotCommand("welcometext", "设置自定义欢迎语"),
                BotCommand("pinrules", "发布并置顶官方群规"),
                BotCommand("announce", "发布并置顶群公告"),
                BotCommand("announce_edit", "修改群公告"),
                BotCommand("announce_delete", "删除群公告"),
                BotCommand("groups", "查看全部索引"),
                BotCommand("addgroup", "添加导航资源"),
                BotCommand("addgroups", "批量添加导航资源（最多20条）"),
                BotCommand("editgroup", "编辑导航资源"),
                BotCommand("delgroup", "删除导航资源"),
                BotCommand("setfeatured", "设置首页热门推荐"),
                BotCommand("unfeature", "取消首页热门推荐"),
                BotCommand("featured", "查看首页热门推荐"),
                BotCommand("topresources", "查看今日点击 TOP20"),
                BotCommand("topresourcesall", "查看累计点击 TOP20"),
                BotCommand("recommendweights", "设置推荐评分权重"),
                BotCommand("checklinks", "检查目录资源链接"),
                BotCommand("linkhealth", "查看链接检查记录"),
                BotCommand("channel", "检查频道连接"),
                BotCommand("post", "发布频道消息"),
                BotCommand("delete_post", "删除频道消息"),
                BotCommand("orders", "查看待审核订单"),
                BotCommand("allorders", "查看全部真实订单"),
                BotCommand("test_payment", "启动测试订单模拟审核"),
                BotCommand("test_review", "完成测试订单模拟审核"),
                BotCommand("test_renew", "模拟续费测试（零金额）"),
                BotCommand("test_renew_status", "查询模拟续费测试"),
                BotCommand("bizstats", "经营统计"),
                BotCommand("order", "查看订单详情"),
                BotCommand("cancel_order", "取消待付款订单"),
                BotCommand("test_reminder", "模拟到期提醒"),
                BotCommand("create_reminder_test", "创建真实提醒测试"),
                BotCommand("cleanup_reminder_test", "清理提醒测试记录"),
                BotCommand("test_expiry", "测试自动下架"),
                BotCommand("pendingresources", "查看待审核资源"),
                BotCommand("approveresource", "审核通过资源申请"),
                BotCommand("rejectresource", "拒绝资源申请"),
                BotCommand("requestchanges", "要求资源申请修改"),
                BotCommand("resubmitresource", "申请人修改待审核资源"),
                BotCommand("editresource", "编辑已提交资源"),
                BotCommand("unpublishresource", "下架已提交资源"),
                BotCommand("publishresource", "重新上架已提交资源"),
                BotCommand("delresource", "永久删除已提交资源"),
            ]
            await application.bot.set_my_commands(
                admin_commands, scope=BotCommandScopeChat(chat_id=ADMIN_USER_ID)
            )
        logger.info("Telegram 快捷命令菜单已配置。")
    except Exception:
        logger.exception("设置 Telegram 快捷命令菜单失败。")

    if application.job_queue is not None and os.getenv("DATABASE_URL", "").strip():
        application.job_queue.run_repeating(
            gv.expire_pending_verifications,
            interval=30,
            first=30,
            name="expire_pending_group_verifications",
        )
        logger.info("新人验证超时清理任务已启动：每30秒检查 PostgreSQL。")

    if not os.getenv("DATABASE_URL", "").strip():
        logger.info("未配置 DATABASE_URL，跳过广告自动下架任务。")
        return
    if not CHANNEL_ID:
        logger.warning("未配置 CHANNEL_ID，广告自动下架任务暂不启动。")
        return
    if application.job_queue is None:
        logger.error("JobQueue 不可用；请安装 requirements.txt 中的 job-queue 依赖。")
        return
    application.job_queue.run_repeating(
        expire_ads_job,
        interval=300,
        first=30,
        name="expire_published_ads",
    )
    application.job_queue.run_repeating(
        expiry_notice_job,
        interval=300,
        first=60,
        name="post_expiry_renewal_notices",
    )
    application.job_queue.run_repeating(
        expiry_reminder_job,
        interval=300,
        first=45,
        name="merchant_expiry_reminders",
    )
    logger.info("广告自动下架任务已启动：每5分钟检查一次到期广告。")
    logger.info("商家24小时到期提醒任务已启动：每5分钟检查一次。")


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("没有读取到 BOT_TOKEN，请在 Render Environment 中设置 BOT_TOKEN。")
    if ADMIN_USER_ID is None:
        logger.warning("未设置 ADMIN_USER_ID：机器人可浏览目录，但管理员命令不可用。")

    if os.getenv("DATABASE_URL", "").strip():
        try:
            db.init_db()
            sync_approved_resources_from_db()
            logger.info("PostgreSQL 商业系统表结构、资源审核表和默认套餐已初始化。")
        except Exception:
            logger.exception("PostgreSQL 初始化失败；机器人将继续启动，但商业功能不可用。")
    else:
        logger.info("未配置 DATABASE_URL，商业订单功能保持关闭。")
    health_server = start_health_server()
    application = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    application.bot_data["public_resource_catalog"] = load_checked_in_public_resource_catalog()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("rules", show_group_rules))
    application.add_handler(CommandHandler("pinrules", pin_group_rules))
    application.add_handler(CommandHandler("announce", announce_group))
    application.add_handler(CommandHandler("announce_edit", edit_group_announcement))
    application.add_handler(CommandHandler("announce_delete", delete_group_announcement))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome_new_members))
    # Captions are not handled by commerce_text_handler; run their
    # moderation in a later handler group so payment-photo handling still runs.
    application.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.CAPTION,
        gam.moderate_group_message,
    ), group=1)
    # Ordinary group text is moderated once inside commerce_text_handler.
    # Keep only the caption handler here, since captions use other message routes.
    application.add_handler(CommandHandler("index", index_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("faq", gf.faq_command))
    application.add_handler(CommandHandler("myid", myid_command))
    application.add_handler(CommandHandler("chatid", chatid_command))
    application.add_handler(CommandHandler("groupstats", gm.group_stats))
    application.add_handler(CommandHandler("report", gm.report_group_message))
    application.add_handler(CommandHandler("groupactivity", gm.group_activity))
    application.add_handler(CommandHandler("grouptop", gm.group_activity_top))
    application.add_handler(CommandHandler("antispam", gam.antispam_command))
    application.add_handler(CommandHandler("warn", gm.warn_member))
    application.add_handler(CommandHandler("warnings", gm.warnings_member))
    application.add_handler(CommandHandler("warnsettings", gm.warn_settings))
    application.add_handler(CommandHandler("setwarnrule", gm.set_warn_rule))
    application.add_handler(CommandHandler("mute", gm.mute_member))
    application.add_handler(CommandHandler("unmute", gm.unmute_member))
    application.add_handler(CommandHandler("ban", gm.ban_member))
    application.add_handler(CommandHandler("unban", gm.unban_member))
    application.add_handler(CommandHandler("groupnotice", gm.group_notice))
    application.add_handler(CommandHandler("groupaudit", gm.group_audit))
    application.add_handler(CommandHandler("groupreports", gm.group_message_reports))
    application.add_handler(CommandHandler("groupreportdetail", gm.group_message_report_detail))
    application.add_handler(CommandHandler("groupreportreview", gm.review_group_message_report))
    application.add_handler(CommandHandler("welcomesettings", gm.welcome_settings))
    application.add_handler(CommandHandler("welcometoggle", gm.welcome_toggle))
    application.add_handler(CommandHandler("welcomerulestoggle", gm.welcome_rules_toggle))
    application.add_handler(CommandHandler("welcometext", gm.set_welcome_text))
    application.add_handler(CommandHandler("list", list_command))
    application.add_handler(CommandHandler("submitresource", submit_resource_command))
    application.add_handler(CommandHandler("pendingresources", pending_resources_command))
    application.add_handler(CommandHandler("approveresource", approve_resource_command))
    application.add_handler(CommandHandler("rejectresource", reject_resource_command))
    application.add_handler(CommandHandler("resourceaudit", resource_audit_command))
    application.add_handler(CommandHandler("resourceapprove", resource_approve_command))
    application.add_handler(CommandHandler("resourcehold", resource_hold_command))
    application.add_handler(CommandHandler("resourcereject", resource_reject_command))
    application.add_handler(CommandHandler("resourcerevoke", resource_revoke_command))
    application.add_handler(CommandHandler("resubmitresource", resubmit_resource_command))
    application.add_handler(CommandHandler("requestchanges", request_resource_changes_command))
    application.add_handler(CommandHandler("search", search_keyword))
    application.add_handler(CommandHandler("adminhelp", admin_help))
    application.add_handler(CommandHandler("addcategory", add_category))
    application.add_handler(CommandHandler("delcategory", delete_category))
    application.add_handler(CommandHandler("addgroup", add_group))
    application.add_handler(CommandHandler("addgroups", add_groups_bulk))
    application.add_handler(CommandHandler("delgroup", delete_group))
    application.add_handler(CommandHandler("editgroup", edit_group))
    application.add_handler(CommandHandler("editresource", edit_resource_command))
    application.add_handler(CommandHandler("unpublishresource", unpublish_resource_command))
    application.add_handler(CommandHandler("publishresource", publish_resource_command))
    application.add_handler(CommandHandler("delresource", delete_resource_command))
    application.add_handler(CommandHandler("groups", list_groups_admin))
    application.add_handler(CommandHandler("setfeatured", set_featured_command))
    application.add_handler(CommandHandler("unfeature", unfeature_command))
    application.add_handler(CommandHandler("featured", featured_command))
    application.add_handler(CommandHandler("topresources", top_resources_command))
    application.add_handler(CommandHandler("topresourcesall", top_resources_all_command))
    application.add_handler(CommandHandler("clickalerts", click_alerts_command))
    application.add_handler(CommandHandler("recommend", recommendations_command))
    application.add_handler(CommandHandler("recommendweights", recommendation_weights_command))
    application.add_handler(CommandHandler("resourcequality", resource_quality_command))
    application.add_handler(CommandHandler("checklinks", check_links_command))
    application.add_handler(CommandHandler("linkhealth", link_health_command))
    application.add_handler(CommandHandler("reports", reports_command))
    application.add_handler(CommandHandler("reportdetail", report_detail_command))
    application.add_handler(CommandHandler("reportresolve", report_resolve_command))
    application.add_handler(CommandHandler("feedbackstats", feedback_stats_command))
    application.add_handler(CommandHandler("resourcefeedback", resource_feedback_command))
    application.add_handler(CommandHandler("channel", channel_command))
    application.add_handler(CommandHandler("post", post_channel))
    application.add_handler(CommandHandler("delete_post", delete_channel_post))
    application.add_handler(CommandHandler("test_expiry", test_expiry_command))
    application.add_handler(CommandHandler("advertise", advertise_command))
    application.add_handler(CommandHandler("myorders", my_orders_command))
    application.add_handler(CommandHandler("renew", renew_order_command))
    application.add_handler(CommandHandler("order", order_detail_command))
    application.add_handler(CommandHandler("bizstats", business_stats_command))
    application.add_handler(CommandHandler("txid", txid_command))
    application.add_handler(CommandHandler("submitproof", submit_proof_command))
    application.add_handler(CommandHandler("cancel", cancel_commerce_command))
    application.add_handler(CommandHandler("cancel_order", cancel_order_admin_command))
    application.add_handler(CommandHandler("test_reminder", test_reminder_command))
    application.add_handler(CommandHandler("create_reminder_test", create_real_reminder_test_command))
    application.add_handler(CommandHandler("cleanup_reminder_test", cleanup_reminder_test_command))
    application.add_handler(CommandHandler("orders", pending_orders_command))
    application.add_handler(CommandHandler("allorders", all_orders_command))
    application.add_handler(CommandHandler("test_payment", test_payment_command))
    application.add_handler(CommandHandler("test_review", test_review_command))
    application.add_handler(CommandHandler("test_renew", test_renew_command))
    application.add_handler(CommandHandler("test_renew_status", test_renew_status_command))
    application.add_handler(CommandHandler("commerce_status", commerce_status_command))
    application.add_handler(CallbackQueryHandler(gv.verification_callback, pattern=r"^member_verify:"))
    application.add_handler(CallbackQueryHandler(commerce_callback, pattern=r"^(advertise_start|my_orders|renew_expired\||plan\||approve\||reject\|)"))
    application.add_handler(MessageHandler(filters.PHOTO, payment_proof_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, commerce_text_handler))
    application.add_handler(CallbackQueryHandler(menu_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search_keyword))

    logger.info("索引机器人启动中……")
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()
