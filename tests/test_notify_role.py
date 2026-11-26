import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs._gas_config import CONFIG_VALUES

CONFIG_VALUES.update(
    {
        "ROLE_REQUEST_CHANNEL_ID": "1",
        "NOTIFY_ROLE_ID": ["10", "20", "30", "40"],
        "NOTIFY_ROLE_EMOJI_ID": ["101", "102", "103", "104"],
    }
)

from cogs.roles.notify_role import (  # noqa: E402
    NOTIFY_ROLE_CARD_FOOTER,
    NOTIFY_ROLE_OPTIONS,
    NotifyRole,
)


class FakeReaction:
    def __init__(self, emoji_id: int, users: list[object]) -> None:
        self.emoji = discord.PartialEmoji(name="custom", id=emoji_id)
        self._users = users

    async def users(self, limit: int | None = None):
        assert limit is None
        for user in self._users:
            yield user


class NotifyRoleReconciliationTests(unittest.IsolatedAsyncioTestCase):
    async def test_restores_role_for_reaction_user_after_reconnect(self) -> None:
        roles = {
            role_id: SimpleNamespace(id=role_id)
            for role_id in (10, 20, 30, 40)
        }
        role = roles[10]
        missing_role_member = SimpleNamespace(
            id=501,
            bot=False,
            roles=[],
            add_roles=AsyncMock(),
        )
        already_assigned_member = SimpleNamespace(
            id=502,
            bot=False,
            roles=[role],
            add_roles=AsyncMock(),
        )
        uncached_user = SimpleNamespace(id=504, bot=False)
        fetched_member = SimpleNamespace(
            id=504,
            bot=False,
            roles=[],
            add_roles=AsyncMock(),
        )
        bot_user = SimpleNamespace(id=503, bot=True)
        guild = SimpleNamespace(
            id=5,
            get_role=Mock(side_effect=roles.get),
            get_member=Mock(
                side_effect={
                    501: missing_role_member,
                    502: already_assigned_member,
                }.get
            ),
            fetch_member=AsyncMock(return_value=fetched_member),
        )
        embed = discord.Embed()
        embed.set_footer(text=NOTIFY_ROLE_CARD_FOOTER)
        message = SimpleNamespace(
            id=100,
            author=SimpleNamespace(id=999),
            guild=guild,
            embeds=[embed],
            reactions=[
                FakeReaction(
                    emoji.id,
                    [
                        missing_role_member,
                        already_assigned_member,
                        uncached_user,
                        bot_user,
                    ],
                )
                if index == 0
                else FakeReaction(emoji.id, [])
                for index, (emoji, _, _) in enumerate(NOTIFY_ROLE_OPTIONS)
            ],
        )
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
        bot = SimpleNamespace(user=SimpleNamespace(id=999))
        cog = NotifyRole(bot)
        cog._notify_role_message_id = message.id

        with patch(
            "cogs.roles.notify_role.get_text_channel",
            new=AsyncMock(return_value=channel),
        ):
            await cog.reconcile_notify_role_reactions()

        missing_role_member.add_roles.assert_awaited_once_with(
            role,
            reason=(
                "Restored notification role from existing panel reaction "
                "after reconnect"
            ),
        )
        already_assigned_member.add_roles.assert_not_awaited()
        guild.fetch_member.assert_awaited_once_with(uncached_user.id)
        fetched_member.add_roles.assert_awaited_once_with(
            role,
            reason=(
                "Restored notification role from existing panel reaction "
                "after reconnect"
            ),
        )

    async def test_reconciles_on_ready_and_resumed_events(self) -> None:
        cog = NotifyRole(SimpleNamespace(user=SimpleNamespace(id=999)))
        cog.reconcile_notify_role_reactions = AsyncMock()

        await cog.on_ready()
        await cog.on_resumed()

        self.assertEqual(cog.reconcile_notify_role_reactions.await_count, 2)


if __name__ == "__main__":
    unittest.main()
