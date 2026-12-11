import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

try:
    import telegram
except ModuleNotFoundError:
    telegram = types.ModuleType("telegram")
    telegram.ChatPermissions = type("ChatPermissions", (), {"__init__": lambda self, **kw: setattr(self, "values", kw)})
    sys.modules["telegram"] = telegram

if not hasattr(telegram, "InlineKeyboardButton"):
    telegram.InlineKeyboardButton = lambda *args, **kwargs: SimpleNamespace(args=args, kwargs=kwargs)
if not hasattr(telegram, "InlineKeyboardMarkup"):
    telegram.InlineKeyboardMarkup = lambda rows: SimpleNamespace(inline_keyboard=rows)

import group_verification as gv


class NewMemberVerificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_official_group_is_targeted_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertTrue(gv._target_group(-1005635040488))
            self.assertFalse(gv._target_group(-100123))

    async def test_verification_restricts_member_and_sends_button(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        chat = SimpleNamespace(id=-1005635040488)
        member = SimpleNamespace(id=123, username="newbie", first_name="New", full_name="Newbie")
        bot = SimpleNamespace(
            restrict_chat_member=AsyncMock(),
            get_chat=AsyncMock(return_value=SimpleNamespace(
                permissions=SimpleNamespace(can_send_messages=True)
            )),
        )
        with patch.dict("os.environ", {}, clear=True), patch.object(
            gv.db, "create_group_member_verification", return_value={}
        ):
            started = await gv.verify_new_member(message, chat, member, bot)
        self.assertTrue(started)
        bot.restrict_chat_member.assert_awaited_once()
        self.assertFalse(bot.restrict_chat_member.await_args.kwargs["permissions"].can_send_messages)
        message.reply_text.assert_awaited_once()
        markup = message.reply_text.await_args.kwargs["reply_markup"]
        self.assertEqual(markup.inline_keyboard[0][0].callback_data, "member_verify:-1005635040488:123")

    async def test_failed_challenge_delivery_restores_permissions_and_cancels(self):
        message = SimpleNamespace(reply_text=AsyncMock(side_effect=RuntimeError("send failed")))
        chat = SimpleNamespace(id=-1005635040488)
        member = SimpleNamespace(id=123, username=None, first_name="New", full_name="Newbie")
        bot = SimpleNamespace(
            restrict_chat_member=AsyncMock(),
            get_chat=AsyncMock(return_value=SimpleNamespace(
                permissions=SimpleNamespace(can_send_messages=True)
            )),
        )
        with patch.dict("os.environ", {}, clear=True), patch.object(
            gv.db, "create_group_member_verification", return_value={}
        ), patch.object(gv.db, "cancel_group_member_verification") as cancel:
            started = await gv.verify_new_member(message, chat, member, bot)
        self.assertFalse(started)
        self.assertEqual(bot.restrict_chat_member.await_count, 2)
        self.assertTrue(bot.restrict_chat_member.await_args.kwargs["permissions"].can_send_messages)
        cancel.assert_called_once_with(chat.id, member.id)

    async def test_button_rejects_other_users(self):
        query = SimpleNamespace(data="member_verify:-1005635040488:123", answer=AsyncMock())
        update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=456),
                                 effective_chat=SimpleNamespace(id=-1005635040488))
        await gv.verification_callback(update, SimpleNamespace())
        query.answer.assert_awaited_once()
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])

    async def test_timeout_marks_member_who_already_left_as_expired(self):
        bot = SimpleNamespace(
            ban_chat_member=AsyncMock(side_effect=RuntimeError("User not found")),
            unban_chat_member=AsyncMock(),
            send_message=AsyncMock(),
            restrict_chat_member=AsyncMock(),
            get_chat=AsyncMock(return_value=SimpleNamespace(
                permissions=SimpleNamespace(can_send_messages=True)
            )),
        )
        context = SimpleNamespace(bot=bot)
        item = {"chat_id": -1005635040488, "member_user_id": 123}
        with patch.object(gv.db, "list_expired_group_member_verifications", return_value=[item]), patch.object(
            gv.db, "expire_group_member_verification", return_value=True
        ) as expire:
            await gv.expire_pending_verifications(context)
        expire.assert_called_once_with(-1005635040488, 123)
        bot.unban_chat_member.assert_not_awaited()
        bot.send_message.assert_not_awaited()

    async def test_timeout_without_ban_permission_restores_member_and_alerts_admins(self):
        bot = SimpleNamespace(
            ban_chat_member=AsyncMock(side_effect=RuntimeError("not enough rights to ban users")),
            unban_chat_member=AsyncMock(),
            send_message=AsyncMock(),
            restrict_chat_member=AsyncMock(),
            get_chat=AsyncMock(return_value=SimpleNamespace(
                permissions=SimpleNamespace(can_send_messages=True)
            )),
        )
        context = SimpleNamespace(bot=bot)
        item = {"chat_id": -1005635040488, "member_user_id": 123}
        with patch.object(gv.db, "list_expired_group_member_verifications", return_value=[item]), patch.object(
            gv.db, "expire_group_member_verification", return_value=True
        ) as expire:
            await gv.expire_pending_verifications(context)
        bot.restrict_chat_member.assert_awaited_once()
        self.assertTrue(bot.restrict_chat_member.await_args.kwargs["permissions"].can_send_messages)
        expire.assert_called_once_with(-1005635040488, 123)
        bot.send_message.assert_awaited_once()
        self.assertIn("封禁用户", bot.send_message.await_args.kwargs["text"])


if __name__ == "__main__":
    unittest.main()
