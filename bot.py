import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

from dotenv import load_dotenv
from telegram import Update
from ad_admin import register_ad_admin_handlers\n\nfrom telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATA_FILE = Path(__file__).resolve().parent / "data.json"
MESSAGE_LIMIT = 3800
SEARCH_LIMIT = 15

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


def start_health_server() -> ThreadingHTTPServer:
    """为 Render Web Service 提供健康检查端口；机器人仍使用 Telegram polling。"""
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            # 兼容 /health/ 及带查询参数的健康检查请求
            from urllib.parse import urlsplit
            request_path = urlsplit(self.path).path.rstrip("/") or "/"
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
            # 避免健康检查请求刷屏
            return

    port = int(os.environ.get("PORT", "10000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    thread = Thread(target=server.serve_forever, name="render-health-server", daemon=True)
    thread.start()
    logger.info("Render health server listening on port %s", port)
    return server


def load_index_data() -> list[dict[str, Any]]:
    """读取 data.json，兼容现有的 groups 格式和旧版“组”格式。"""
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            f"找不到数据文件：{DATA_FILE}。请确认 data.json 与 bot.py 在同一目录。"
        )

    try:
        with DATA_FILE.open("r", encoding="utf-8") as file:
            raw_data = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(f"data.json 不是有效的 JSON：{exc}") from exc

    if not isinstance(raw_data, dict):
        raise ValueError("data.json 最外层必须是 JSON 对象。")

    groups = raw_data.get("groups", raw_data.get("组"))
    if not isinstance(groups, list):
        raise ValueError(
            'data.json 格式不正确：需要包含 "groups" 数组（或旧格式“组”数组）。'
        )

    normalized = []
    for index, item in enumerate(groups, start=1):
        if isinstance(item, dict):
            normalized.append(item)
        else:
            normalized.append({"name": f"第{index}项", "description": str(item)})
    return normalized


INDEX_DATA = load_index_data()


def record_name(item: dict[str, Any], index: int) -> str:
    return str(item.get("name") or item.get("名称") or f"第{index}项")


def record_text(item: dict[str, Any]) -> str:
    """将一条群组记录整理成可读文本，同时保留链接和描述。"""
    lines = []
    for key, label in (
        ("description", "介绍"),
        ("link", "链接"),
    ):
        value = item.get(key)
        if value:
            lines.append(f"{label}：{value}")

    # 兼容额外字段，避免新增数据字段被忽略
    known = {"name", "名称", "description", "link"}
    for key, value in item.items():
        if key not in known and value not in (None, ""):
            lines.append(f"{key}：{value}")

    return "\n".join(lines) or "暂无详细信息"


def split_message(message: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    chunks = []
    current = ""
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
    if update.effective_message is None:
        return
    for part in split_message(message):
        await update.effective_message.reply_text(part)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(
            "欢迎使用索引机器人！\n\n"
            "🔎 直接发送关键词，即可搜索群组\n"
            "📚 /list 查看全部索引\n"
            "❓ /help 查看使用帮助"
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(
            "📖 索引机器人使用帮助\n\n"
            "1. 直接发送关键词：搜索群组名称、介绍或链接\n"
            "2. /search 关键词：按指定关键词搜索\n"
            "3. /list：查看全部索引\n"
            "4. /start：打开欢迎页面\n"
            "5. /help：查看本帮助"
        )


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message is None:
        return
    if not INDEX_DATA:
        await update.effective_message.reply_text("目前索引数据为空。")
        return

    lines = [f"📚 全部索引（共 {len(INDEX_DATA)} 条）：", ""]
    for index, item in enumerate(INDEX_DATA, start=1):
        name = record_name(item, index)
        lines.append(f"{index}. {name}")
        detail = record_text(item).replace("\n", "；")
        if len(detail) > 180:
            detail = detail[:180] + "……"
        lines.append(f"   {detail}")
    await reply_long_text(update, "\n".join(lines))


async def search_keyword(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message is None:
        return

    keyword = " ".join(context.args).strip()
    if not keyword and update.effective_message.text:
        keyword = update.effective_message.text.strip()
    if not keyword:
        await update.effective_message.reply_text("请发送要搜索的关键词。")
        return

    matches = []
    for index, item in enumerate(INDEX_DATA, start=1):
        name = record_name(item, index)
        details = record_text(item)
        searchable = f"{name}\n{details}"
        if keyword.casefold() in searchable.casefold():
            matches.append((name, details))

    if not matches:
        await update.effective_message.reply_text(
            f"没有找到与「{keyword}」相关的内容。\n"
            "请尝试其他关键词，或发送 /list 查看全部索引。"
        )
        return

    lines = [f"🔎 关键词「{keyword}」搜索结果（{len(matches)} 条）：", ""]
    for index, (name, details) in enumerate(matches[:SEARCH_LIMIT], start=1):
        lines.extend([f"【{index}】{name}", details, ""])
    if len(matches) > SEARCH_LIMIT:
        lines.append(f"还有 {len(matches) - SEARCH_LIMIT} 条结果未显示，请使用更具体的关键词。")
    await reply_long_text(update, "\n".join(lines))


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("没有读取到 BOT_TOKEN，请在 Render 的 Environment 中设置 BOT_TOKEN。")

    health_server = start_health_server()
    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("list", list_command))
    application.add_handler(CommandHandler("search", search_keyword))\n    register_ad_admin_handlers(application)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search_keyword))

    logger.info("索引机器人启动中……")
    # 只能有一个 Render 实例使用此 Bot Token 进行 polling。
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        health_server.shutdown()
        health_server.server_close()


if __name__ == "__main__":
    main()
