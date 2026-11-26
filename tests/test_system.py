import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from cogs.activity.system import SYSTEM_LINKS, System, SystemView


class SystemCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_private_embed_with_direct_link_buttons(self) -> None:
        response = SimpleNamespace(
            send_message=AsyncMock(),
        )
        interaction = SimpleNamespace(response=response, user=SimpleNamespace())

        await System.system.callback(System(Mock()), interaction)

        response.send_message.assert_awaited_once()
        kwargs = response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(kwargs["embed"].title, "系統入口")
        self.assertIsInstance(kwargs["view"], SystemView)
        self.assertEqual(
            [
                (button.label, button.url, button.style)
                for button in kwargs["view"].children
            ],
            [
                (label, url, discord.ButtonStyle.link)
                for label, url in SYSTEM_LINKS
            ],
        )

    async def test_system_command_name_is_system(self) -> None:
        self.assertEqual(System.system.name, "system")


if __name__ == "__main__":
    unittest.main()
