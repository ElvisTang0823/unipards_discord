import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs._gas_config import CONFIG_VALUES

with patch.dict(
    CONFIG_VALUES,
    {
        "ARCHIVE_CATEGORY_ID": "1",
        "PRIVATE_GROUP_CATEGORY_ID": "2",
        "ACTIVITY_PROJECT_CATEGORY_ID": "3",
    },
):
    from cogs.channels.channel_permissions import ChannelPermissions


class ChannelPermissionOwnerResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetched_member_is_used_for_owner_permission_overwrite(self) -> None:
        owner = Mock(spec=discord.Member)
        owner.id = 456
        guild = Mock()
        guild.get_member.return_value = None
        guild.fetch_member = AsyncMock(return_value=owner)
        channel = Mock(spec=discord.TextChannel)
        channel.guild = guild
        channel.id = 789
        channel.overwrites_for.return_value = discord.PermissionOverwrite()
        channel.set_permissions = AsyncMock()

        cog = ChannelPermissions(Mock())

        resolved_owner = await cog.resolve_owner_member(channel, owner.id)
        if resolved_owner is None:
            self.fail("The owner member should be fetched from the guild")
        result = await cog.ensure_owner_permissions(channel, resolved_owner)

        self.assertTrue(result)
        guild.fetch_member.assert_awaited_once_with(owner.id)
        channel.set_permissions.assert_awaited_once()
        self.assertIs(channel.set_permissions.await_args.args[0], owner)


if __name__ == "__main__":
    unittest.main()
