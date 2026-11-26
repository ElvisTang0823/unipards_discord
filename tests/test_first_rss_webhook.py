import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs._gas_config import CONFIG_VALUES

CONFIG_VALUES.update(
    {
        "NOTIFY_CHANNEL_ID": "1",
        "NOTIFY_ROLE_ID": ["2", "3"],
    }
)

from cogs.notifies.first_rss import (  # noqa: E402
    WEBHOOK_AVATAR_URL,
    WEBHOOK_NAME,
    is_first_rss_message,
    send_first_rss_notification,
)


class FirstRssWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_notification_as_temporary_named_webhook(self) -> None:
        message = SimpleNamespace(id=123)
        webhook = SimpleNamespace(
            token="temporary-token",
            send=AsyncMock(return_value=message),
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(
            create_webhook=AsyncMock(return_value=webhook),
        )
        role = discord.Object(id=3)
        allowed_mentions = discord.AllowedMentions(
            everyone=False,
            users=False,
            roles=[role],
            replied_user=False,
        )
        embed = discord.Embed(title="FRC blog")

        sent = await send_first_rss_notification(
            channel,
            embed,
            allowed_mentions,
        )

        self.assertIs(sent, message)
        channel.create_webhook.assert_awaited_once_with(
            name=WEBHOOK_NAME,
            reason="Publish FIRST blog RSS notification",
        )
        kwargs = webhook.send.await_args.kwargs
        self.assertEqual(kwargs["username"], "FRCblog推播通知")
        self.assertEqual(kwargs["avatar_url"], WEBHOOK_AVATAR_URL)
        self.assertEqual(kwargs["embed"], embed)
        self.assertTrue(kwargs["content"].endswith("<@&3>"))
        self.assertIs(kwargs["allowed_mentions"], allowed_mentions)
        self.assertTrue(kwargs["wait"])
        webhook.delete.assert_awaited_once_with(
            reason="FIRST blog RSS notification was sent"
        )

    async def test_history_scan_recognizes_first_rss_webhook_posts(self) -> None:
        bot_message = SimpleNamespace(
            author=SimpleNamespace(id=10, name="Bot"),
            webhook_id=None,
        )
        rss_webhook_message = SimpleNamespace(
            author=SimpleNamespace(id=20, name=WEBHOOK_NAME),
            webhook_id=30,
        )
        other_webhook_message = SimpleNamespace(
            author=SimpleNamespace(id=20, name="Other webhook"),
            webhook_id=30,
        )

        self.assertTrue(is_first_rss_message(bot_message, 10))
        self.assertTrue(is_first_rss_message(rss_webhook_message, 10))
        self.assertFalse(is_first_rss_message(other_webhook_message, 10))


if __name__ == "__main__":
    unittest.main()
