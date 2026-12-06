import os
import json
import asyncio
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data.json")

with open(DATA_FILE, "r", encoding="utf-8") as f:
    data = json.load(f)
    if isinstance(data, dict) and "组" in data:
        INDEX_DATA = data["组"]
    elif isinstance(data, list):
        INDEX_DATA = data
    else:
        INDEX_DATA = []
        print("⚠️ data.json 格式不匹配，已返回空列表")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "欢迎使用索引机器人！\n\n"
        "使用方法：\n"
        "• 直接发送关键词搜索\n"
        "• /list 查看全部条目\n"
        "• /help 获取帮助"
    )

if __name__ == "__main__":
    print("🤖 机器人启动中...")
    application = ApplicationBuilder().token(BOT_TOKEN).build()
    
    application.add_handler(CommandHandler("start", start))
    
    print("✅ 开始监听消息...")
    application.run_polling()
