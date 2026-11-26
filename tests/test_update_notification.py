import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs._gas_config import CONFIG_VALUES

CONFIG_VALUES.update(
    {
        "UPDATE_OWNER_ID": "1",
        "NOTIFY_CHANNEL_ID": "2",
        "NOTIFY_ROLE_ID": ["10", "20", "30", "40"],
    }
)

from cogs.admin.update_manager import (  # noqa: E402
    MAX_UPDATE_NOTIFICATION_TEXT_LENGTH,
    UPDATE_NOTIFICATION_AVATAR_URL,
    UPDATE_NOTIFICATION_MENTION,
    UPDATE_NOTIFICATION_WEBHOOK_NAME,
    RestartApprovalView,
    UpdateNotificationModal,
    send_update_notification,
)


class UpdateNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_and_deletes_a_one_time_webhook(self) -> None:
        role = SimpleNamespace(id=40)
        webhook = SimpleNamespace(
            send=AsyncMock(),
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(
            guild=SimpleNamespace(get_role=Mock(return_value=role)),
            create_webhook=AsyncMock(return_value=webhook),
        )
        with patch(
            "cogs.admin.update_manager.get_text_channel",
            new=AsyncMock(return_value=channel),
        ):
            await send_update_notification(
                Mock(),
                "**Update**\nNew features",
            )

        channel.create_webhook.assert_awaited_once_with(
            name=UPDATE_NOTIFICATION_WEBHOOK_NAME,
            reason="Send one-time Bot update announcement",
        )
        webhook.send.assert_awaited_once()
        kwargs = webhook.send.await_args.kwargs
        self.assertEqual(
            kwargs["content"],
            f"{UPDATE_NOTIFICATION_MENTION}\n**Update**\nNew features",
        )
        self.assertEqual(kwargs["username"], UPDATE_NOTIFICATION_WEBHOOK_NAME)
        self.assertEqual(kwargs["avatar_url"], UPDATE_NOTIFICATION_AVATAR_URL)
        self.assertEqual(kwargs["allowed_mentions"].roles, [role])
        self.assertFalse(kwargs["allowed_mentions"].everyone)
        self.assertFalse(kwargs["allowed_mentions"].users)
        webhook.delete.assert_awaited_once_with(
            reason="Remove one-time update announcement webhook"
        )

    async def test_deletes_webhook_if_sending_fails(self) -> None:
        webhook = SimpleNamespace(
            send=AsyncMock(
                side_effect=discord.HTTPException(
                    SimpleNamespace(status=500, reason="Internal Server Error"),
                    "send failed",
                )
            ),
            delete=AsyncMock(),
        )
        channel = SimpleNamespace(
            guild=SimpleNamespace(
                get_role=Mock(return_value=SimpleNamespace(id=40))
            ),
            create_webhook=AsyncMock(return_value=webhook),
        )
        with (
            patch(
                "cogs.admin.update_manager.get_text_channel",
                new=AsyncMock(return_value=channel),
            ),
            self.assertRaises(discord.HTTPException),
        ):
            await send_update_notification(Mock(), "Update")

        webhook.delete.assert_awaited_once()

    async def test_restart_prompt_has_notification_button(self) -> None:
        view = RestartApprovalView(Mock())

        self.assertEqual(
            [item.label for item in view.children],
            ["立即重啟", "暫不重啟", "發布更新通知"],
        )
        self.assertLessEqual(
            len(UPDATE_NOTIFICATION_MENTION) + 1
            + MAX_UPDATE_NOTIFICATION_TEXT_LENGTH,
            2000,
        )

    async def test_notification_button_opens_markdown_modal(self) -> None:
        response = SimpleNamespace(send_modal=AsyncMock())
        interaction = SimpleNamespace(response=response)
        view = RestartApprovalView(Mock())
        button = view.children[2]

        await button.callback(interaction)

        response.send_modal.assert_awaited_once()
        modal = response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, UpdateNotificationModal)
        self.assertEqual(
            modal.notification_text.component.max_length,
            MAX_UPDATE_NOTIFICATION_TEXT_LENGTH,
        )


if __name__ == "__main__":
    unittest.main()
