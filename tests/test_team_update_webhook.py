import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs._gas_config import CONFIG_VALUES

CONFIG_VALUES.update(
    {
        "NOTIFY_CHANNEL_ID": "1",
        "NOTIFY_ROLE_ID": ["2"],
    }
)

from cogs.notifies.team_update import (  # noqa: E402
    TARGET_ROLE_ID,
    WEBHOOK_AVATAR_URL,
    WEBHOOK_NAME,
    send_team_update_notification,
)


class TeamUpdateWebhookTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_and_deletes_named_webhook(self) -> None:
        message = SimpleNamespace(id=123)
        webhook = SimpleNamespace(
            token="temporary-token",
            send=AsyncMock(return_value=message),
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(create_webhook=AsyncMock(return_value=webhook))
        role = discord.Object(id=TARGET_ROLE_ID)
        allowed_mentions = discord.AllowedMentions(
            everyone=False,
            users=False,
            roles=[role],
            replied_user=False,
        )
        embed = discord.Embed(title="Team Update 22")

        sent = await send_team_update_notification(
            channel,
            embed,
            allowed_mentions,
        )

        self.assertIs(sent, message)
        channel.create_webhook.assert_awaited_once_with(
            name="TeamUpdate推播通知",
            reason="Publish FRC Team Update notification",
        )
        kwargs = webhook.send.await_args.kwargs
        self.assertEqual(kwargs["username"], WEBHOOK_NAME)
        self.assertEqual(kwargs["avatar_url"], WEBHOOK_AVATAR_URL)
        self.assertEqual(kwargs["embed"], embed)
        self.assertTrue(kwargs["content"].endswith(f"<@&{TARGET_ROLE_ID}>"))
        self.assertIs(kwargs["allowed_mentions"], allowed_mentions)
        self.assertTrue(kwargs["wait"])
        webhook.delete.assert_awaited_once_with(
            reason="FRC Team Update notification was sent"
        )

    async def test_deletes_webhook_if_send_fails(self) -> None:
        webhook = SimpleNamespace(
            token="temporary-token",
            send=AsyncMock(
                side_effect=discord.HTTPException(
                    SimpleNamespace(status=500, reason="Internal Server Error"),
                    "send failed",
                )
            ),
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(create_webhook=AsyncMock(return_value=webhook))

        with self.assertRaises(discord.HTTPException):
            await send_team_update_notification(
                channel,
                discord.Embed(title="Team Update 22"),
                discord.AllowedMentions.none(),
            )

        webhook.delete.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
