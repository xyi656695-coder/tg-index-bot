import fcntl
import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable

from dotenv import load_dotenv
from telegram import Update
from telegram.error import Conflict
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "data.json"
LOCK_FILE = Path("/tmp/tg-index-bot.lock")
MESSAGE_LIMIT = 3800
SEARCH_LIMIT = 15

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Keep this file handle open for the whole process. On Render/Linux this
# prevents two bot processes in the same runtime from polling simultaneously.
_PROCESS_LOCK = None


def acquire_process_lock() -> None:
    global _PROCESS_LOCK
    _PROCESS_LOCK = LOCK_FILE.open("w")
    try:
        fcntl.flock(_PROCESS_LOCK.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        _PROCESS_LOCK.close()
        _PROCESS_LOCK = None
        raise RuntimeError(
            "检测到同一运行环境中已有一个机器人进程，当前进程不会重复启动。"
        ) from exc
    _PROCESS_LOCK.write(str(os.getpid()))
    _PROCESS_LOCK.flush()


def load_index_data() -> Any:
    if not DATA_FILE.exists():
        raise FileNotFoundError(
            f"找不到数据文件：{DATA_FILE}。请将 data.json 与 bot.py 放在同一目录。"
        )
    try:
        with DATA_FILE.open("r", encoding="utf-8") as file:
            raw_data = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(f"data.json 不是有效的 JSON：{exc}") from exc

    if not isinstance(raw_data, dict) or "组" not in raw_data:
        raise ValueError('data.json 格式错误：最外层必须包含“组”字段。')
    return raw_data["组"]


INDEX_DATA = load_index_data()


def iter_records(data: Any, path: str = "") -> Iterable[tuple[str, Any]]:
    """把索引展开为可搜索记录，兼容字典、列表和嵌套结构。"""
    if isinstance(data, dict):
        for key, value in data.items():
            current_path = f"{path} / {key}" if path else str(key)
            if not path:
                yield current_path, value
            else:
                yield from iter_records(value, current_path)
    elif isinstance(data, list):
        for number, value in enumerate(data, start=1):
            current_path = f"{path} / 第{number}项" if path else f"第{number}项"
            yield current_path, value
    else:
        yield path or "索引", data


def stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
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
    return chunks or [text[:limit]]


async def reply_long_text(update: Update, text: str) -> None:
    if update.effective_message is None:
        return
    for part in split_message(text):
        await update.effective_message.reply_text(part)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(
            "欢迎使用索引机器人！\n\n"
            "使用方法：\n"
            "🔎 直接发送关键词，即可搜索索引内容\n"
            "📚 /list 查看全部索引分组\n"
            "❓ /help 查看使用帮助"
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message:
        await update.effective_message.reply_text(
            "📖 索引机器人使用帮助\n\n"
            "1. 直接发送关键词：搜索相关索引内容\n"
            "2. /search 关键词：按指定关键词搜索\n"
            "3. /list：查看全部索引分组\n"
            "4. /start：打开欢迎页面\n"
            "5. /help：查看本帮助\n\n"
            "小提示：关键词尽量具体，搜索结果会更准确。"
        )


async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    del context
    if update.effective_message is None:
        return
    records = list(iter_records(INDEX_DATA))
    if not records:
        await update.effective_message.reply_text("目前索引数据为空。")
        return

    lines = ["📚 全部索引：", ""]
    for number, (name, content) in enumerate(records, start=1):
        preview = stringify(content).replace("\n", " ").strip()
        if len(preview) > 120:
            preview = preview[:120] + "……"
        lines.append(f"{number}. {name}")
        if preview:
            lines.append(f"   {preview}")
    await reply_long_text(update, "\n".join(lines))


async def search_keyword(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    if update.effective_message is None:
        return

    keyword = " ".join(context.args).strip()
    if not keyword and update.effective_message.text:
        keyword = update.effective_message.text.strip()
    if not keyword:
        await update.effective_message.reply_text("请发送要搜索的关键词。")
        return

    matches: list[tuple[str, str]] = []
    for name, content in iter_records(INDEX_DATA):
        content_text = stringify(content)
        if keyword.casefold() in f"{name}\n{content_text}".casefold():
            matches.append((name, content_text))

    if not matches:
        await update.effective_message.reply_text(
            f"没有找到与「{keyword}」相关的内容。\n"
            "可以尝试更换关键词，或发送 /list 查看索引分组。"
        )
        return

    lines = [f"🔎 关键词「{keyword}」搜索结果：", ""]
    for number, (name, content) in enumerate(matches[:SEARCH_LIMIT], start=1):
        lines.extend([f"【{number}】{name}", content, ""])
    if len(matches) > SEARCH_LIMIT:
        lines.append(
            f"另有 {len(matches) - SEARCH_LIMIT} 条匹配结果未显示，"
            "请使用更具体的关键词缩小范围。"
        )
    await reply_long_text(update, "\n".join(lines))


async def error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    del update
    error = context.error

    if isinstance(error, Conflict):
        logger.critical(
            "检测到 Telegram getUpdates 冲突：另一个进程正在使用同一个 Bot Token。"
            "当前进程将安全退出，请确认 Render 只运行一个实例。"
        )
        context.application.stop_running()
        return

    logger.exception(
        "处理 Telegram 更新时发生异常",
        exc_info=error,
    )


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError(
            "没有读取到 BOT_TOKEN，请在 Render 的 Environment 中设置。"
        )

    acquire_process_lock()

    application = Application.builder().token(BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("list", list_command))
    application.add_handler(CommandHandler("search", search_keyword))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, search_keyword)
    )
    application.add_error_handler(error_handler)

    logger.info("索引机器人启动中……")
    # 只启动一个 polling 实例；保留 Telegram 服务器上的待处理消息。
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=False,
        bootstrap_retries=0,
    )


if __name__ == "__main__":
    main()
