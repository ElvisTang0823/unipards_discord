import unittest

from cogs.frc_manual.discord_reply import (
    DISCORD_MAX_REPLY_CHARS,
    FRC_FIXED_REPLIES,
    format_frc_ask_reply,
    split_discord_reply,
)


class FRCDiscordReplyTests(unittest.TestCase):
    def test_formats_question_and_answer_with_markdown_headings(self) -> None:
        self.assertEqual(
            format_frc_ask_reply(
                "<@123>",
                "R501 是什麼？",
                "它列出允許使用的馬達。",
            ),
            (
                "### <@123>提問：\n"
                "R501 是什麼？\n\n"
                "### AI 回覆：\n"
                "它列出允許使用的馬達。"
            ),
        )

    def test_question_is_plain_and_answer_markdown_is_preserved(self) -> None:
        self.assertEqual(
            format_frc_ask_reply(
                "<@123>",
                "問題",
                "**重點**\n- 第一項\n- 第二項",
            ),
            (
                "### <@123>提問：\n"
                "問題\n\n"
                "### AI 回覆：\n"
                "**重點**\n- 第一項\n- 第二項"
            ),
        )

    def test_answer_markdown_is_not_wrapped_in_a_code_block(self) -> None:
        reply = format_frc_ask_reply(
            "<@123>",
            "問題",
            "**重要**\n- 第一項",
        )

        self.assertIn("### AI 回覆：\n**重要**\n- 第一項", reply)

    def test_long_reply_is_split_below_discord_limit(self) -> None:
        text = "第一段。\n\n" + ("規則文字。" * 500)

        parts = split_discord_reply(text)

        self.assertGreater(len(parts), 1)
        self.assertTrue(
            all(len(part) <= DISCORD_MAX_REPLY_CHARS for part in parts)
        )
        reconstructed = "".join(part.strip() for part in parts)
        self.assertIn("規則文字", reconstructed)
        self.assertEqual(
            "".join(reconstructed.split()),
            "".join(text.split()),
        )

    def test_url_is_not_split(self) -> None:
        url = "https://www.firstinspires.org/frc/manual/game-manual.pdf"
        text = "來源：" + url + "\n" + ("規則" * 1000)

        parts = split_discord_reply(text)

        reconstructed = "".join(parts).replace("\n", "")
        self.assertIn(url, reconstructed)

    def test_fixed_replies_cover_known_failures(self) -> None:
        replies = (
            FRC_FIXED_REPLIES.no_evidence,
            FRC_FIXED_REPLIES.document_not_indexed,
            FRC_FIXED_REPLIES.gemini_timeout,
            FRC_FIXED_REPLIES.gemini_rate_limited,
            FRC_FIXED_REPLIES.gemini_auth,
            FRC_FIXED_REPLIES.gemini_unavailable,
            FRC_FIXED_REPLIES.cache_or_database_busy,
        )

        self.assertEqual(
            FRC_FIXED_REPLIES.no_evidence,
            "目前提供的官方文件中找不到相關內容。",
        )
        self.assertTrue(
            all("結論：" in reply for reply in replies[1:])
        )
        self.assertTrue(
            all("來源：" in reply for reply in replies[1:])
        )


if __name__ == "__main__":
    unittest.main()
