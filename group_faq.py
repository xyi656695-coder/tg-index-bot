"""Small, conservative FAQ replies for the official Telegram community.

Only explicit help phrases trigger an automatic answer. Ordinary chat remains
untouched and continues to the existing resource search flow.
"""
from __future__ import annotations

from typing import Any

FAQ_ENTRIES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("怎么搜索", "如何搜索", "怎么找资源", "如何找资源"),
        "🔎 搜索资源：直接发送关键词即可查找，也可以发送 /search 关键词。"
        "\n建议使用具体名称、主题或地区词，结果会更准确。",
    ),
    (
        ("群规", "群规则", "交流规则"),
        "📜 群规与交流须知：发送 /rules 查看完整群规；重要通知请留意群内置顶消息。",
    ),
    (
        ("怎么提交资源", "如何提交资源", "分享资源", "提交资源"),
        "📚 分享资源：请先通过机器人查看资源提交入口，按提示填写名称、分类和链接。"
        "\n请只提交合法、可访问且描述真实的资源。",
    ),
    (
        ("举报诈骗", "遇到诈骗", "可疑链接", "举报"),
        "🛡️ 安全举报：遇到疑似诈骗、冒充客服或诱导转账，请回复可疑消息发送 /report，机器人会将原消息转交管理员核查。"
        "\n不要点击可疑链接，也不要提供验证码、密码或钱包助记词。",
    ),
    (
        ("广告合作", "商家入驻", "推广合作"),
        "🤝 商务合作：请通过机器人菜单中的「商家入驻／广告推广」入口提交申请，"
        "不要在群内重复刷屏推广。",
    ),
    (
        ("找不到资源", "没有搜到", "搜索不到"),
        "📭 没有搜到时，可以换成更短、更具体的关键词，或尝试同义词；"
        "也可以发送 /start 浏览分类目录。",
    ),
)


def find_faq_response(text: str) -> str | None:
    """Return a response only for explicit FAQ phrases, preferring longer triggers."""
    normalized = " ".join(str(text or "").casefold().split())
    if not normalized:
        return None
    matches = [
        (len(trigger), response)
        for triggers, response in FAQ_ENTRIES
        for trigger in triggers
        if trigger.casefold() in normalized
    ]
    return max(matches, key=lambda item: item[0])[1] if matches else None


async def handle_group_faq_text(update: Any, context: Any) -> bool:
    """Reply to a matching FAQ in groups, leaving private chats and normal text alone."""
    del context
    message = getattr(update, "effective_message", None)
    chat = getattr(update, "effective_chat", None)
    user = getattr(update, "effective_user", None)
    if (
        not message
        or not chat
        or chat.type not in ("group", "supergroup")
        or not user
        or getattr(user, "is_bot", False)
    ):
        return False
    response = find_faq_response(getattr(message, "text", "") or "")
    if not response:
        return False
    await message.reply_text(response, disable_web_page_preview=True)
    return True


async def faq_command(update: Any, context: Any) -> None:
    """Show the supported community FAQ topics."""
    del context
    message = getattr(update, "effective_message", None)
    if message:
        await message.reply_text(
            "❓ 搜搜交流群常见问题\n\n"
            "• 搜索资源：直接发送关键词，或使用 /search 关键词\n"
            "• 查看群规：发送 /rules\n"
            "• 分享资源：通过机器人菜单查看资源提交入口\n"
            "• 举报诈骗：保留证据并联系群管理员\n"
            "• 商务合作：通过机器人「商家入驻／广告推广」入口申请\n\n"
            "也可以直接描述问题，管理员会协助处理。"
        )
