import os
import json
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

# 使用安全路径
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(BASE_DIR, "data.json")

with open(DATA_FILE, "r", encoding="utf-8") as f:
    INDEX_DATA = json.load(f)["组"]

async def start(update, context):
    await update.message.reply_text(
        "欢迎使用索引机器人！\n\n"
        "使用方法：\n"
        "• 直接发送关键词搜索\n"
        "• /list 查看全部条目\n"
        "• /help 获取帮助"
    )
