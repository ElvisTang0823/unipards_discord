import unittest
from unittest.mock import AsyncMock, Mock

from cogs._gas_config import CONFIG_VALUES
from cogs.frc_manual.ask import FRCAsk, _gemini_error_reply, setup
from cogs.frc_manual.discord_reply import FRC_FIXED_REPLIES
from cogs.frc_manual.gemini import GeminiError


class FRCAskCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.previous = dict(CONFIG_VALUES)

    def tearDown(self) -> None:
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(self.previous)

    def test_gemini_errors_are_reported_with_the_correct_category(self) -> None:
        self.assertEqual(
            _gemini_error_reply(GeminiError("Gemini 回應失敗（HTTP 429）")),
            FRC_FIXED_REPLIES.gemini_rate_limited,
        )
        self.assertEqual(
            _gemini_error_reply(GeminiError("Gemini 驗證失敗（HTTP 403）")),
            FRC_FIXED_REPLIES.gemini_auth,
        )
        self.assertEqual(
            _gemini_error_reply(GeminiError("Gemini 回應缺少 candidate")),
            FRC_FIXED_REPLIES.gemini_unavailable,
        )

    async def test_disabled_cog_is_not_registered(self) -> None:
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(
            {
                "FRC_ASK_ENABLED": "false",
            }
        )
        bot = Mock()
        bot.add_cog = AsyncMock()

        await setup(bot)

        bot.add_cog.assert_not_awaited()

    async def test_enabled_cog_is_registered(self) -> None:
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(
            {
                "FRC_ASK_ENABLED": "true",
                "FRC_ASK_MODEL": "gemini-test-model",
                "FRC_ASK_MAX_GLOBAL_MINUTE": "12",
                "FRC_ASK_MAX_GLOBAL_DAY": "450",
                "FRC_ASK_MAX_TPM_ESTIMATE": "200000",
            }
        )
        bot = Mock()
        bot.database = None
        bot.add_cog = AsyncMock()

        await setup(bot)

        bot.add_cog.assert_awaited_once()
        cog = bot.add_cog.await_args.args[0]
        self.assertIsInstance(cog, FRCAsk)
        self.assertEqual(FRCAsk.ask.name, "ask")

    async def test_invalid_question_returns_followup(self) -> None:
        cog = FRCAsk(Mock(database=None))
        response = Mock()
        response.defer = AsyncMock()
        followup = Mock()
        followup.send = AsyncMock()
        interaction = Mock(
            response=response,
            followup=followup,
        )

        await FRCAsk.ask.callback(cog, interaction, "\x00")

        response.defer.assert_awaited_once_with(thinking=True)
        followup.send.assert_awaited_once()
        self.assertIn("空白", followup.send.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
