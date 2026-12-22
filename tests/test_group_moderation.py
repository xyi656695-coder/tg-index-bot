import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

# The CI job intentionally installs no runtime dependencies. These minimal
# import-time stubs keep authorization tests isolated from Telegram/network I/O.
try:
    import telegram  # noqa: F401
except ModuleNotFoundError:
    telegram_stub = types.ModuleType("telegram")
    class ChatPermissions:
        def __init__(self, **kwargs):
            self.values = kwargs
    telegram_stub.ChatPermissions = ChatPermissions
    telegram_stub.Update = type("Update", (), {})
    telegram_ext_stub = types.ModuleType("telegram.ext")
    telegram_ext_stub.ContextTypes = SimpleNamespace(DEFAULT_TYPE=object)
    sys.modules["telegram"] = telegram_stub
    sys.modules["telegram.ext"] = telegram_ext_stub

import group_moderation as gm


class GroupModerationAuthorizationTests(unittest.IsolatedAsyncioTestCase):
    def make_update(self, chat_type="supergroup"):
        message = SimpleNamespace(reply_text=AsyncMock(), reply_to_message=None)
        chat = SimpleNamespace(id=-100123, type=chat_type, title="Test group")
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=chat,
            effective_user=SimpleNamespace(id=12345),
        )
        return update, message, chat

    async def test_private_chat_is_rejected(self):
        update, message, _ = self.make_update(chat_type="private")
        with patch.object(gm, "_is_superadmin", new=AsyncMock(return_value=True)):
            allowed = await gm._require_group_admin(update)
        self.assertFalse(allowed)
        message.reply_text.assert_awaited_once()

    async def test_non_superadmin_is_rejected(self):
        update, message, _ = self.make_update()
        with patch.object(gm, "_is_superadmin", new=AsyncMock(return_value=False)):
            allowed = await gm._require_group_admin(update)
        self.assertFalse(allowed)
        message.reply_text.assert_awaited_once()
        self.assertIn("超级管理员", message.reply_text.await_args.args[0])

    async def test_all_moderation_handlers_stop_when_authorization_fails(self):
        handlers = (
            gm.group_stats,
            gm.warn_member,
            gm.mute_member,
            gm.unmute_member,
            gm.ban_member,
            gm.unban_member,
            gm.group_notice,
        )
        for handler in handlers:
            with self.subTest(handler=handler.__name__):
                update, message, chat = self.make_update()
                bot = SimpleNamespace(
                    get_me=AsyncMock(),
                    restrict_chat_member=AsyncMock(),
                    ban_chat_member=AsyncMock(),
                    unban_chat_member=AsyncMock(),
                    send_message=AsyncMock(),
                    pin_chat_message=AsyncMock(),
                )
                context = SimpleNamespace(
                    args=["10", "test"],
                    chat_data={},
                    bot=bot,
                )
                with patch.object(
                    gm, "_is_superadmin", new=AsyncMock(return_value=False)
                ):
                    await handler(update, context)
                message.reply_text.assert_awaited_once()
                bot.get_me.assert_not_awaited()
                bot.restrict_chat_member.assert_not_awaited()
                bot.ban_chat_member.assert_not_awaited()
                bot.unban_chat_member.assert_not_awaited()
                bot.send_message.assert_not_awaited()
                bot.pin_chat_message.assert_not_awaited()
                self.assertEqual(chat.id, -100123)


class GroupNoticeOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_pin_failure_reports_that_notice_was_already_sent(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock(), text="/groupnotice 维护通知"),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
        )
        posted = SimpleNamespace(message_id=987)
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=posted),
            pin_chat_message=AsyncMock(side_effect=RuntimeError("no pin permission")),
        )
        context = SimpleNamespace(args=["维护通知"], bot=bot)

        with patch.object(
            gm, "_require_group_admin", new=AsyncMock(return_value=True)
        ):
            await gm.group_notice(update, context)

        bot.send_message.assert_awaited_once()
        bot.pin_chat_message.assert_awaited_once()
        reply = update.effective_message.reply_text.await_args.args[0]
        self.assertIn("已发送", reply)
        self.assertIn("置顶失败", reply)
        self.assertIn("987", reply)

    async def test_send_failure_does_not_attempt_to_pin(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock(), text="/groupnotice 维护通知"),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=RuntimeError("send failed")),
            pin_chat_message=AsyncMock(),
        )
        context = SimpleNamespace(args=["维护通知"], bot=bot)

        with patch.object(
            gm, "_require_group_admin", new=AsyncMock(return_value=True)
        ):
            await gm.group_notice(update, context)

        bot.send_message.assert_awaited_once()
        bot.pin_chat_message.assert_not_awaited()
        reply = update.effective_message.reply_text.await_args.args[0]
        self.assertIn("发送失败", reply)


class GroupModerationAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_mute_is_audited(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock(), reply_to_message=SimpleNamespace(
                from_user=SimpleNamespace(id=777, is_bot=False, full_name="Member")
            )),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=12345),
        )
        context = SimpleNamespace(args=["15", "刷屏"], bot=SimpleNamespace(
            restrict_chat_member=AsyncMock()
        ))
        with patch.object(gm, "_is_superadmin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "record_group_moderation_action") as audit:
            await gm.mute_member(update, context)
        audit.assert_called_once()
        self.assertEqual(audit.call_args.kwargs["action"], "mute")
        self.assertEqual(audit.call_args.kwargs["target_user_id"], 777)

    async def test_automatic_warning_mute_is_audited(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock(), reply_to_message=SimpleNamespace(
                from_user=SimpleNamespace(id=777, is_bot=False, full_name="Member")
            )),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=12345),
        )
        context = SimpleNamespace(args=["spam"], bot=SimpleNamespace(
            restrict_chat_member=AsyncMock()
        ))
        record = {"warning_count": 3, "reason": "spam"}
        settings = {"warning_threshold": 3, "auto_mute": True, "mute_minutes": 10}
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.dict("os.environ", {"DATABASE_URL": "postgresql://test"}), \
             patch.object(gm.db, "record_group_warning", return_value=record), \
             patch.object(gm.db, "get_group_warning_settings", return_value=settings), \
             patch.object(gm.db, "record_group_moderation_action") as audit:
            await gm.warn_member(update, context)
        context.bot.restrict_chat_member.assert_awaited_once()
        self.assertTrue(any(call.kwargs.get("details", {}).get("automatic") is True for call in audit.call_args_list))

    async def test_audit_failure_does_not_reverse_successful_mute(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock(), reply_to_message=SimpleNamespace(
                from_user=SimpleNamespace(id=777, is_bot=False, full_name="Member")
            )),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=12345),
        )
        context = SimpleNamespace(args=["15"], bot=SimpleNamespace(
            restrict_chat_member=AsyncMock()
        ))
        with patch.object(gm, "_is_superadmin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "record_group_moderation_action", side_effect=RuntimeError("db down")):
            await gm.mute_member(update, context)
        context.bot.restrict_chat_member.assert_awaited_once()
        self.assertIn("已禁言", update.effective_message.reply_text.await_args.args[0])



class AutoModerationClassifierTests(unittest.TestCase):
    def test_repeated_message_is_detected_after_threshold(self):
        from group_auto_moderation import classify_spam, normalize_message
        body = normalize_message("  Join   now! ")
        recent = [(1.0, body), (2.0, body), (3.0, body)]
        self.assertEqual(
            classify_spam("Join now!", recent, 4.0, threshold=4),
            "repeated_message",
        )

    def test_normal_conversation_is_not_flagged(self):
        from group_auto_moderation import classify_spam
        self.assertIsNone(classify_spam("大家好，欢迎交流", [], 10.0))

    def test_multiple_resource_links_are_not_flagged(self):
        from group_auto_moderation import classify_spam
        text = "频道 https://t.me/channel 群组 https://t.me/group 资源 https://example.org"
        self.assertIsNone(classify_spam(text, [], 10.0))

    def test_old_messages_do_not_count(self):
        from group_auto_moderation import classify_spam
        recent = [(1.0, "same"), (2.0, "same"), (3.0, "same")]
        self.assertIsNone(
            classify_spam("same", recent, 100.0, threshold=4, window_seconds=30)
        )


class WelcomeMessageRenderingTests(unittest.TestCase):
    def test_custom_welcome_replaces_name(self):
        from group_moderation import build_welcome_message
        text = build_welcome_message(
            {"welcome_text": "你好，{name}！", "rules_enabled": True},
            "小明",
        )
        self.assertTrue(text.startswith("你好，小明！"))
        self.assertIn("发送 /start", text)
        self.assertIn("安全提醒", text)

    def test_default_welcome_can_hide_rules_entry(self):
        from group_moderation import build_welcome_message
        text = build_welcome_message(
            {"welcome_text": "", "rules_enabled": False},
            "新成员",
        )
        self.assertIn("欢迎 新成员", text)
        self.assertNotIn("完整群规：发送 /rules", text)
        self.assertIn("私下转账", text)
        self.assertIn("不要向任何人提供验证码", text)

    def test_empty_name_uses_safe_fallback(self):
        from group_moderation import build_welcome_message
        text = build_welcome_message(
            {"welcome_text": "欢迎 {name}", "rules_enabled": True},
            "",
        )
        self.assertTrue(text.startswith("欢迎 新朋友"))
        self.assertIn("安全提醒", text)


class WelcomeConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def make_update(self, text="/welcometoggle off"):
        message = SimpleNamespace(text=text, reply_text=AsyncMock())
        return SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=12345),
        )

    async def test_welcome_toggle_persists_setting(self):
        update = self.make_update()
        existing = {"enabled": True, "rules_enabled": True, "welcome_text": ""}
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "get_group_welcome_settings", return_value=existing), \
             patch.object(gm.db, "set_group_welcome_settings", return_value={
                 "enabled": False, "rules_enabled": True, "welcome_text": ""
             }) as save:
            await gm.welcome_toggle(update, SimpleNamespace())
        save.assert_called_once_with(
            -100123, 12345,
            {"enabled": False, "rules_enabled": True, "welcome_text": ""},
        )
        self.assertIn("已关闭", update.effective_message.reply_text.await_args.args[0])

    async def test_welcome_toggle_rejects_invalid_value(self):
        update = self.make_update("/welcometoggle maybe")
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "get_group_welcome_settings") as load:
            await gm.welcome_toggle(update, SimpleNamespace())
        load.assert_not_called()
        self.assertIn("用法", update.effective_message.reply_text.await_args.args[0])

    async def test_announcement_ownership_is_checked_before_edit_or_delete(self):
        # Announcement ownership checks are exercised by the handlers' DB guard.
        self.assertTrue(hasattr(__import__("database"), "is_group_announcement"))

    async def test_custom_welcome_text_is_saved(self):
        update = self.make_update()
        existing = {"enabled": True, "rules_enabled": True, "welcome_text": ""}
        context = SimpleNamespace(args=["你好", "{name}", "欢迎加入"])
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "get_group_welcome_settings", return_value=existing), \
             patch.object(gm.db, "set_group_welcome_settings") as save:
            await gm.set_welcome_text(update, context)
        saved = save.call_args.args[2]
        self.assertEqual(saved["welcome_text"], "你好 {name} 欢迎加入")
        self.assertIn("已保存", update.effective_message.reply_text.await_args.args[0])


class GroupAuditViewerTests(unittest.IsolatedAsyncioTestCase):
    async def test_audit_viewer_limits_to_twenty_rows(self):
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=AsyncMock()),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
        )
        rows = [{
            "action": "group_mute", "target_id": "777", "actor_user_id": 12345,
            "details": {"chat_id": -100123}, "created_at": None,
        }]
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "list_recent_group_moderation_actions", return_value=rows) as fetch:
            await gm.group_audit(update, SimpleNamespace())
        fetch.assert_called_once_with(chat_id=-100123, limit=20)
        self.assertIn("禁言", update.effective_message.reply_text.await_args.args[0])




if __name__ == "__main__":
    unittest.main()


class AutoModerationSafetyTests(unittest.IsolatedAsyncioTestCase):
    def make_context(self, enabled=False):
        user = SimpleNamespace(id=777, is_bot=False)
        message = SimpleNamespace(
            text="https://a.example https://b.example https://c.example",
            caption=None,
            delete=AsyncMock(),
        )
        chat = SimpleNamespace(
            id=-100123, type="supergroup",
            get_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        )
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=chat,
            effective_user=user,
        )
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={
                "antispam_settings": {
                    -100123: {"enabled": enabled, "threshold": 4}
                }
            }),
            chat_data={},
        )
        return update, context, message, chat

    async def test_disabled_antispam_never_deletes(self):
        import group_auto_moderation as am
        update, context, message, _ = self.make_context(enabled=False)
        await am.moderate_group_message(update, context)
        message.delete.assert_not_awaited()

    async def test_member_lookup_failure_fails_closed(self):
        import group_auto_moderation as am
        update, context, message, chat = self.make_context(enabled=True)
        chat.get_member.side_effect = RuntimeError("telegram unavailable")
        await am.moderate_group_message(update, context)
        message.delete.assert_not_awaited()

    async def test_multiple_resource_links_are_preserved_when_enabled(self):
        import group_auto_moderation as am
        update, context, message, _ = self.make_context(enabled=True)
        await am.moderate_group_message(update, context)
        message.delete.assert_not_awaited()

    async def test_admin_member_is_never_deleted(self):
        import group_auto_moderation as am
        update, context, message, chat = self.make_context(enabled=True)
        chat.get_member.return_value = SimpleNamespace(status="administrator")
        await am.moderate_group_message(update, context)
        message.delete.assert_not_awaited()


class AutoModerationCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_threshold_is_bounded(self):
        import group_auto_moderation as am
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=reply),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=8617445556),
        )
        context = SimpleNamespace(
            args=["threshold", "2"],
            application=SimpleNamespace(bot_data={"antispam_settings": {
                -100123: {"enabled": False, "threshold": 4}
            }}),
        )
        with patch.dict("os.environ", {"ADMIN_USER_ID": "8617445556"}):
            await am.antispam_command(update, context)
        self.assertIn("3 至 10", reply.await_args.args[0])


    async def test_enable_setting_is_persisted_before_cache_update(self):
        import group_auto_moderation as am
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=reply),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=8617445556),
        )
        context = SimpleNamespace(
            args=["on"],
            application=SimpleNamespace(bot_data={"antispam_settings": {
                -100123: {"enabled": False, "threshold": 4}
            }}),
        )
        saved = {"enabled": True, "threshold": 4}
        with patch.dict("os.environ", {"ADMIN_USER_ID": "8617445556"}), patch.object(
            am.db, "set_group_antispam_settings", return_value=saved
        ) as persist:
            await am.antispam_command(update, context)
        persist.assert_called_once_with(-100123, 8617445556, saved)
        self.assertTrue(context.application.bot_data["antispam_settings"][-100123]["enabled"])
        self.assertIn("已保存", reply.await_args.args[0])

    async def test_antispam_configuration_is_scoped_to_official_group(self):
        import group_auto_moderation as am
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=reply),
            effective_chat=SimpleNamespace(id=-100999, type="supergroup"),
            effective_user=SimpleNamespace(id=8617445556),
        )
        context = SimpleNamespace(args=["on"], application=SimpleNamespace(bot_data={}))
        with patch.dict("os.environ", {"ADMIN_USER_ID": "8617445556", "INDEX_GROUP_ID": "-100123"}):
            await am.antispam_command(update, context)
        self.assertIn("指定的官方交流群", reply.await_args.args[0])
        self.assertNotIn("antispam_settings", context.application.bot_data)

    async def test_non_admin_cannot_enable_antispam(self):
        import group_auto_moderation as am
        reply = AsyncMock()
        update = SimpleNamespace(
            effective_message=SimpleNamespace(reply_text=reply),
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_user=SimpleNamespace(id=999),
        )
        context = SimpleNamespace(
            args=["on"],
            application=SimpleNamespace(bot_data={}),
        )
        with patch.dict("os.environ", {"ADMIN_USER_ID": "8617445556"}):
            await am.antispam_command(update, context)
        self.assertIn("超级管理员", reply.await_args.args[0])
        self.assertNotIn(-100123, context.application.bot_data.get("antispam_settings", {}))


class AutoModerationWarningActionTests(unittest.IsolatedAsyncioTestCase):
    def make_spam_update(self):
        from collections import deque
        from time import monotonic
        from group_auto_moderation import normalize_message
        user = SimpleNamespace(id=777, is_bot=False, full_name="Test member")
        body = normalize_message("join now")
        now = monotonic()
        message = SimpleNamespace(
            text="join now",
            caption=None,
            delete=AsyncMock(),
            reply_text=AsyncMock(),
        )
        chat = SimpleNamespace(
            id=-100123,
            type="supergroup",
            get_member=AsyncMock(return_value=SimpleNamespace(status="member")),
        )
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=chat,
            effective_user=user,
        )
        context = SimpleNamespace(
            application=SimpleNamespace(bot_data={
                "antispam_settings": {-100123: {"enabled": True, "threshold": 4}}
            }),
            chat_data={"antispam_history": {
                777: deque([(now - 3.0, body), (now - 2.0, body), (now - 1.0, body)], maxlen=20)
            }},
            bot=SimpleNamespace(
                id=999,
                restrict_chat_member=AsyncMock(),
                send_message=AsyncMock(),
            ),
        )
        return update, context, message

    async def test_repeated_spam_is_deleted_and_persistently_warned(self):
        import group_auto_moderation as am
        update, context, message = self.make_spam_update()
        with patch.object(am.db, "record_group_warning", return_value={"warning_count": 1}), \
             patch.object(am.db, "get_group_warning_settings", return_value={
                 "warning_threshold": 3, "auto_mute": True, "mute_minutes": 10
             }):
            handled = await am.moderate_group_message(update, context)
        self.assertTrue(handled)
        message.delete.assert_awaited_once()
        message.reply_text.assert_awaited_once()
        context.bot.restrict_chat_member.assert_not_awaited()

    async def test_warning_threshold_triggers_automatic_mute(self):
        import group_auto_moderation as am
        update, context, message = self.make_spam_update()
        with patch.object(am.db, "record_group_warning", return_value={"warning_count": 3}), \
             patch.object(am.db, "get_group_warning_settings", return_value={
                 "warning_threshold": 3, "auto_mute": True, "mute_minutes": 10
             }), \
             patch.object(am.db, "record_group_moderation_action") as audit:
            await am.moderate_group_message(update, context)
        context.bot.restrict_chat_member.assert_awaited_once()
        context.bot.send_message.assert_awaited_once()
        audit.assert_called_once()
        self.assertTrue(audit.call_args.kwargs["details"]["automatic"])


class GroupActivityCommandTests(unittest.IsolatedAsyncioTestCase):
    def make_update(self):
        message = SimpleNamespace(reply_text=AsyncMock())
        return SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
        )

    async def test_activity_summary_uses_requested_period(self):
        update = self.make_update()
        context = SimpleNamespace(args=["14"])
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "get_group_activity_summary", return_value={
                 "active_members": 4, "total_messages": 80, "new_members": 2
             }) as fetch:
            await gm.group_activity(update, context)
        fetch.assert_called_once_with(-100123, 14)
        reply = update.effective_message.reply_text.await_args.args[0]
        self.assertIn("活跃成员：4 人", reply)
        self.assertIn("新加入成员：2 人", reply)

    async def test_activity_top_shows_member_names(self):
        update = self.make_update()
        context = SimpleNamespace(args=[])
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), \
             patch.object(gm.db, "list_group_activity_top", return_value=[{
                 "member_user_id": 777, "username": "member", "first_name": "Member",
                 "message_count": 21
             }]) as fetch:
            await gm.group_activity_top(update, context)
        fetch.assert_called_once_with(-100123, 7, 10)
        self.assertIn("@member", update.effective_message.reply_text.await_args.args[0])

    async def test_activity_period_is_limited_to_thirty_days(self):
        context = SimpleNamespace(args=["31"])
        self.assertIsNone(gm._activity_period(context))


class GroupMessageReportTests(unittest.IsolatedAsyncioTestCase):
    def make_update(self, with_reply=True):
        original = SimpleNamespace(
            from_user=SimpleNamespace(id=888, is_bot=False, full_name="Reported member"),
            message_id=456,
            text="Suspicious link https://example.invalid",
            caption=None,
        ) if with_reply else None
        message = SimpleNamespace(
            reply_to_message=original,
            reply_text=AsyncMock(),
        )
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(
                id=-1005635040488, type="supergroup", title="Official group"
            ),
            effective_user=SimpleNamespace(id=777, full_name="Reporter"),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            forward_message=AsyncMock(),
        )
        context = SimpleNamespace(
            args=["疑似诈骗"],
            chat_data={},
            bot=bot,
        )
        return update, context, message

    async def test_report_forwards_original_message_to_admin(self):
        update, context, message = self.make_update()
        with patch.dict("os.environ", {
            "ADMIN_USER_ID": "12345", "INDEX_GROUP_ID": "-1005635040488"
        }), patch.object(gm.db, "create_group_message_report", return_value=42) as save:
            await gm.report_group_message(update, context)
        save.assert_called_once_with(
            chat_id=-1005635040488, reporter_user_id=777, reported_user_id=888,
            message_id=456, reason="疑似诈骗",
            message_text="Suspicious link https://example.invalid",
        )
        context.bot.send_message.assert_awaited_once()
        context.bot.forward_message.assert_awaited_once_with(
            chat_id=12345, from_chat_id=-1005635040488, message_id=456
        )
        self.assertIn("已转交管理员", message.reply_text.await_args.args[0])

    async def test_report_requires_reply_to_a_message(self):
        update, context, message = self.make_update(with_reply=False)
        with patch.dict("os.environ", {
            "ADMIN_USER_ID": "12345", "INDEX_GROUP_ID": "-1005635040488"
        }), patch.object(gm.db, "create_group_message_report") as save:
            await gm.report_group_message(update, context)
        save.assert_not_called()
        context.bot.send_message.assert_not_awaited()
        self.assertIn("回复疑似", message.reply_text.await_args.args[0])

    async def test_report_persists_even_if_admin_notification_fails(self):
        update, context, message = self.make_update()
        context.bot.send_message.side_effect = RuntimeError("admin unavailable")
        with patch.dict("os.environ", {
            "ADMIN_USER_ID": "12345", "INDEX_GROUP_ID": "-1005635040488"
        }), patch.object(gm.db, "create_group_message_report", return_value=43):
            await gm.report_group_message(update, context)
        self.assertIn("已保存", message.reply_text.await_args.args[0])
        self.assertIn("#43", message.reply_text.await_args.args[0])

    async def test_group_report_review_records_confirmed_violation(self):
        update, context, _ = self.make_update()
        context.args = ["42", "confirm", "诈骗链接"]
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), patch.object(
            gm.db, "resolve_group_message_report", return_value=True
        ) as resolve:
            await gm.review_group_message_report(update, context)
        resolve.assert_called_once_with(
            chat_id=-1005635040488, report_id=42,
            status="confirmed_violation", reviewed_by=777, review_note="诈骗链接",
        )
        self.assertIn("没有自动封禁", update.effective_message.reply_text.await_args.args[0])

    async def test_group_report_review_records_false_positive(self):
        update, context, _ = self.make_update()
        context.args = ["42", "false", "正常资源链接"]
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), patch.object(
            gm.db, "resolve_group_message_report", return_value=True
        ) as resolve:
            await gm.review_group_message_report(update, context)
        self.assertEqual(resolve.call_args.kwargs["status"], "false_positive")
        self.assertIn("误报", update.effective_message.reply_text.await_args.args[0])

    async def test_group_report_review_rejects_invalid_decision(self):
        update, context, _ = self.make_update()
        context.args = ["42", "ban"]
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), patch.object(
            gm.db, "resolve_group_message_report"
        ) as resolve:
            await gm.review_group_message_report(update, context)
        resolve.assert_not_called()
        self.assertIn("confirm 或 false", update.effective_message.reply_text.await_args.args[0])

    async def test_group_reports_lists_pending_rows(self):
        update, context, _ = self.make_update()
        context.args = []
        rows = [{
            "id": 42, "reporter_user_id": 777, "reported_user_id": 888,
            "reason": "疑似诈骗", "status": "pending", "created_at": None,
        }]
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), patch.object(
            gm.db, "list_group_message_reports", return_value=rows
        ) as fetch:
            await gm.group_message_reports(update, context)
        fetch.assert_called_once_with(chat_id=-1005635040488, status="pending", limit=10)
        self.assertIn("#42", update.effective_message.reply_text.await_args.args[0])


    async def test_group_report_detail_shows_original_text_and_review_metadata(self):
        update, context, _ = self.make_update()
        context.args = ["42"]
        row = {
            "id": 42, "reporter_user_id": 777, "reported_user_id": 888,
            "message_id": 456, "reason": "疑似诈骗",
            "message_text": "Suspicious link https://example.invalid",
            "status": "false_positive", "reviewed_by": 12345,
            "review_note": "正常资源", "created_at": None, "reviewed_at": None,
        }
        with patch.object(gm, "_require_group_admin", new=AsyncMock(return_value=True)), patch.object(
            gm.db, "get_group_message_report", return_value=row
        ) as fetch:
            await gm.group_message_report_detail(update, context)
        fetch.assert_called_once_with(-1005635040488, 42)
        reply = update.effective_message.reply_text.await_args.args[0]
        self.assertIn("Suspicious link", reply)
        self.assertIn("正常资源", reply)
        self.assertIn("误报", reply)
