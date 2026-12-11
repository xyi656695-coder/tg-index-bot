import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import group_faq


class GroupFaqTests(unittest.TestCase):
    def test_known_help_phrase_gets_answer(self):
        answer = group_faq.find_faq_response("请问怎么搜索资源？")
        self.assertIsNotNone(answer)
        self.assertIn("/search", answer)

    def test_normal_conversation_is_not_interrupted(self):
        self.assertIsNone(group_faq.find_faq_response("大家晚上好，今天挺热闹"))

    def test_longer_trigger_wins(self):
        answer = group_faq.find_faq_response("我找不到资源，搜索不到怎么办")
        self.assertIn("换成更短", answer)


class GroupFaqHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_group_faq_is_answered(self):
        message = SimpleNamespace(text="怎么搜索", reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(type="supergroup"),
            effective_user=SimpleNamespace(is_bot=False),
        )
        handled = await group_faq.handle_group_faq_text(update, SimpleNamespace())
        self.assertTrue(handled)
        message.reply_text.assert_awaited_once()

    async def test_private_chat_is_ignored(self):
        message = SimpleNamespace(text="怎么搜索", reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(type="private"),
            effective_user=SimpleNamespace(is_bot=False),
        )
        handled = await group_faq.handle_group_faq_text(update, SimpleNamespace())
        self.assertFalse(handled)
        message.reply_text.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
