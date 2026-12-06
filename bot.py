import os
import json
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes
)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")

with open("data.json", "r", encoding="utf-8") as f:
    INDEX_DATA = json.load(f)["groups"]

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔍 欢迎使用索引机器人！\n\n"
        "📌 使用方法：\n"
        "• 直接发送关键词搜索\n"
        "• /list 查看全部条目\n"
        "• /help 获取帮助"
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "ℹ️ 帮助说明\n\n"
        "直接输入关键词，即可搜索群名和简介。\n"
        "数据保存在 data.json 文件中，随时可手动添加。"
    )

async def list_all(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not INDEX_DATA:
        await update.message.reply_text("📋 暂无数据，请先编辑 data.json")
        return
    text = "📋 全部条目：\n\n"
    for i, item in enumerate(INDEX_DATA, 1):
        text += f"{i}. {item['name']}\n   {item['description']}\n   🔗 {item['link']}\n\n"
    await update.message.reply_text(text, disable_web_page_preview=True)

async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.message.text.strip().lower()
    results = [
        item for item in INDEX_DATA
        if q in item["name"].lower() or q in item["description"].lower()
    ]
    if not results:
        await update.message.reply_text("🔍 没有找到相关结果，换个词试试？")
        return
    text = f"✅ 找到 {len(results)} 个结果：\n\n"
    for i, item in enumerate(results, 1):
        text += f"{i}. {item['name']}\n   {item['description']}\n   🔗 {item['link']}\n\n"
    await update.message.reply_text(text, disable_web_page_preview=True)

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("list", list_all))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, search))
    print("🤖 机器人运行中... 打开 Telegram 跟它打个招呼吧！")
    app.run_polling()

if __name__ == "__main__":
    main()
