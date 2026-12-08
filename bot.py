import json
import logging
import os
from pathlib import Path
from threading import Lock, Thread
from typing import Any
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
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
ADMIN_USER_ID_RAW = os.getenv("ADMIN_USER_ID", "").strip()
DATA_FILE = Path(__file__).resolve().parent / "data.json"
MESSAGE_LIMIT = 3800
SEARCH_LIMIT = 15
GROUPS_PER_PAGE = 20
DEFAULT_CATEGORIES = ["官方频道", "交流群", "活动专区", "资源专区", "客服专区", "备用入口"]

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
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


def record_name(item: dict[str, Any], index: int) -> str:
    return str(item.get("name") or item.get("名称") or f"第{index}项")


def record_text(item: dict[str, Any]) -> str:
    lines = []
    for key, label in (("category", "分类"), ("description", "介绍"), ("link", "链接")):
        value = item.get(key)
        if value:
            lines.append(f"{label}：{value}")
    known = {"id", "name", "名称", "description", "介绍", "link", "链接", "category"}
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


def home_keyboard() -> InlineKeyboardMarkup:
    categories = DATA["categories"]
    rows = []
    for start in range(0, len(categories), 2):
        row = []
        for index in range(start, min(start + 2, len(categories))):
            name = categories[index]
            count = sum(1 for g in DATA["groups"] if g.get("category") == name)
            row.append(InlineKeyboardButton(f"📁 {name}（{count}）", callback_data=f"cat|{index}"))
        rows.append(row)
    rows.append([
        InlineKeyboardButton("🔎 搜索说明", callback_data="searchhelp"),
        InlineKeyboardButton("❓ 使用帮助", callback_data="help"),
    ])
    return InlineKeyboardMarkup(rows)


def category_keyboard(category: str) -> InlineKeyboardMarkup:
    groups = [g for g in DATA["groups"] if g.get("category") == category]
    rows = []
    for start in range(0, min(len(groups), GROUPS_PER_PAGE), 2):
        row = []
        for group in groups[start:start + 2]:
            name = record_name(group, 0)
            link = str(group.get("link") or "").strip()
            if is_valid_link(link):
                row.append(InlineKeyboardButton(f"🔗 {name[:45]}", url=link))
            else:
                row.append(InlineKeyboardButton(f"ℹ️ {name[:45]}", callback_data=f"info|{group.get('id','')}"))
        if row:
            rows.append(row)
    rows.append([InlineKeyboardButton("⬅️ 返回目录首页", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def is_valid_link(link: str) -> bool:
    try:
        parsed = urlsplit(link)
        return parsed.scheme in ("https", "http") and bool(parsed.netloc)
    except ValueError:
        return False


async def show_home(update: Update, edit: bool = False) -> None:
    text = (
        "🐺 TG 索引导航中心\n\n"
        "欢迎来到群组导航目录！\n"
        "请选择下方分类，查找你需要的频道或群组。\n\n"
        "🔎 也可以直接发送关键词搜索。"
    )
    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=home_keyboard())
    elif update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=home_keyboard())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    await show_home(update)


async def index_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    await show_home(update)


async def myid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message and update.effective_user:
        await update.effective_message.reply_text(
            f"你的 Telegram 用户 ID：{update.effective_user.id}\\n"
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
    keyword = " ".join(context.args).strip()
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


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    query = update.callback_query
    await query.answer()
    payload = query.data or ""
    if payload == "home":
        await show_home(update, edit=True)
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
    elif payload.startswith("cat|"):
        try:
            index = int(payload.split("|", 1)[1])
            category = DATA["categories"][index]
        except (ValueError, IndexError):
            await query.edit_message_text("这个分类已更新，请返回首页重新选择。", reply_markup=home_keyboard())
            return
        groups = [g for g in DATA["groups"] if g.get("category") == category]
        body = f"📁 {category}\n\n共找到 {len(groups)} 个群组。\n点击下方按钮即可进入："
        if len(groups) > GROUPS_PER_PAGE:
            body += f"\n（当前显示前 {GROUPS_PER_PAGE} 个，请联系管理员调整目录数量。）"
        await query.edit_message_text(body, reply_markup=category_keyboard(category))
    elif payload.startswith("info|"):
        group_id = payload.split("|", 1)[1]
        group = next((g for g in DATA["groups"] if str(g.get("id")) == group_id), None)
        if not group:
            await query.edit_message_text("该群组记录已不存在。", reply_markup=home_keyboard())
            return
        link = str(group.get("link") or "")
        rows = []
        if is_valid_link(link):
            rows.append([InlineKeyboardButton("🔗 打开群组", url=link)])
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
        "/groups 查看全部群组\n\n"
        "添加示例：\n/addgroup 交流群|官方交流群|https://t.me/example|欢迎加入\n\n"
        "频道命令（仅超级管理员）：\n"
        "/channel - 检查频道连接和发布权限\n"
        "/post 消息内容 - 发布文字到频道\n"
        "/delete_post 消息ID - 删除频道消息"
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



async def channel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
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


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("没有读取到 BOT_TOKEN，请在 Render Environment 中设置 BOT_TOKEN。")
    if ADMIN_USER_ID is None:
        logger.warning("未设置 ADMIN_USER_ID：机器人可浏览目录，但管理员命令不可用。")

    health_server = start_health_server()
    application = Application.builder().token(BOT_TOKEN).build()

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("index", index_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("myid", myid_command))
    application.add_handler(CommandHandler("list", list_command))
    application.add_handler(CommandHandler("search", search_keyword))
    application.add_handler(CommandHandler("adminhelp", admin_help))
    application.add_handler(CommandHandler("addcategory", add_category))
    application.add_handler(CommandHandler("delcategory", delete_category))
    application.add_handler(CommandHandler("addgroup", add_group))
    application.add_handler(CommandHandler("delgroup", delete_group))
    application.add_handler(CommandHandler("editgroup", edit_group))
    application.add_handler(CommandHandler("groups", list_groups_admin))
    application.add_handler(CommandHandler("channel", channel_command))
    application.add_handler(CommandHandler("post", post_channel))
    application.add_handler(CommandHandler("delete_post", delete_channel_post))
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
