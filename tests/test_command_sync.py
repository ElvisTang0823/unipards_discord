import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands

with patch.dict(os.environ, {"GAS_BOOTSTRAP_OWNER_ID": "1"}):
    import main


class GlobalCommandSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_existing_entry_point_command(self) -> None:
        entry_point = {
            "id": "900",
            "application_id": "123",
            "name": "launch",
            "description": "Open the Activity",
            "type": 4,
            "handler": 2,
            "integration_types": [0, 1],
            "contexts": [0, 1, 2],
            "version": "901",
        }
        http = SimpleNamespace(
            get_global_commands=AsyncMock(return_value=[entry_point]),
            bulk_upsert_global_commands=AsyncMock(return_value=[]),
        )
        client = SimpleNamespace(
            http=http,
            _connection=SimpleNamespace(_command_tree=None, _translator=None),
            application_id=123,
        )
        tree = main.RateLimitedCommandTree(client)

        @app_commands.command(name="sample", description="A test command")
        async def sample(interaction: discord.Interaction) -> None:
            return None

        tree.add_command(sample)

        synced = await tree.sync()

        self.assertEqual(synced, [])
        http.get_global_commands.assert_awaited_once_with(123)
        payload = http.bulk_upsert_global_commands.await_args.kwargs["payload"]
        self.assertEqual(len(payload), 2)
        self.assertEqual(
            next(command for command in payload if command["type"] == 4),
            {
                "name": "launch",
                "description": "Open the Activity",
                "type": 4,
                "handler": 2,
                "integration_types": [0, 1],
                "contexts": [0, 1, 2],
            },
        )
        self.assertEqual(
            next(command for command in payload if command["name"] == "sample")[
                "type"
            ],
            1,
        )


if __name__ == "__main__":
    unittest.main()
