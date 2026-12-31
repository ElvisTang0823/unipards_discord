import unittest

from cogs._config import get_frc_ask_config
from cogs._gas_config import CONFIG_VALUES
from cogs.frc_manual.retrieval import (
    FRC_MAX_CONTEXT_CHARS,
    FRC_MAX_QUESTION_CHARS,
    InvalidFRCQuestion,
    build_frc_context,
    build_frc_search_keywords,
    extract_question_rule_numbers,
    extract_question_team_update_numbers,
    merge_frc_search_results,
    normalize_frc_question,
)
from database import frc_question_hash


class FRCQuestionNormalizationTests(unittest.TestCase):
    def test_gas_model_supports_multiple_fallback_values(self) -> None:
        previous = dict(CONFIG_VALUES)
        CONFIG_VALUES.clear()
        CONFIG_VALUES["FRC_ASK_MODEL"] = (
            "gemini-primary",
            "gemini-fallback",
        )
        try:
            config = get_frc_ask_config()
            self.assertEqual(config.model, "gemini-primary")
            self.assertEqual(
                config.models,
                ("gemini-primary", "gemini-fallback"),
            )
        finally:
            CONFIG_VALUES.clear()
            CONFIG_VALUES.update(previous)

    def test_gas_values_are_parsed_with_safe_defaults(self) -> None:
        previous = dict(CONFIG_VALUES)
        CONFIG_VALUES.clear()
        CONFIG_VALUES.update(
            {
                "FRC_ASK_MODEL": "gemini-test-model",
                "FRC_ASK_ENABLED": "true",
                "FRC_ASK_MAX_GLOBAL_MINUTE": "12",
                "FRC_ASK_MAX_GLOBAL_DAY": "450",
                "FRC_ASK_MAX_TPM_ESTIMATE": "200000",
                "FRC_ASK_MAX_CONTEXT_CHUNKS": "16",
                "FRC_ASK_MAX_CONTEXT_CHARS": "30000",
                "FRC_ASK_EMBEDDING_ENABLED": "true",
                "FRC_ASK_EMBEDDING_MODEL": "gemini-embedding-2,gemini-embedding-001",
                "FRC_ASK_SEMANTIC_MIN_SCORE": "0.45",
            }
        )
        try:
            config = get_frc_ask_config()
            self.assertEqual(config.model, "gemini-test-model")
            self.assertTrue(config.enabled)
            self.assertEqual(config.max_global_minute, 12)
            self.assertEqual(config.max_global_day, 450)
            self.assertEqual(config.max_tpm_estimate, 200_000)
            self.assertEqual(config.max_context_chunks, 16)
            self.assertEqual(config.max_context_chars, 30_000)
            self.assertTrue(config.embedding_enabled)
            self.assertEqual(config.embedding_model, "gemini-embedding-2")
            self.assertEqual(
                config.embedding_models,
                ("gemini-embedding-2", "gemini-embedding-001"),
            )
            self.assertEqual(config.semantic_min_score, 0.45)
        finally:
            CONFIG_VALUES.clear()
            CONFIG_VALUES.update(previous)

    def test_context_limits_use_requested_defaults(self) -> None:
        previous = dict(CONFIG_VALUES)
        CONFIG_VALUES.clear()
        try:
            config = get_frc_ask_config()
            self.assertEqual(config.max_context_chunks, 16)
            self.assertEqual(config.max_context_chars, 30_000)
        finally:
            CONFIG_VALUES.clear()
            CONFIG_VALUES.update(previous)

    def test_gas_limits_reject_official_exceedance(self) -> None:
        previous = dict(CONFIG_VALUES)
        CONFIG_VALUES.clear()
        CONFIG_VALUES["FRC_ASK_MAX_GLOBAL_MINUTE"] = "16"
        try:
            with self.assertRaisesRegex(RuntimeError, "between 1 and 15"):
                get_frc_ask_config()
        finally:
            CONFIG_VALUES.clear()
            CONFIG_VALUES.update(previous)

    def test_whitespace_difference_produces_same_hash(self) -> None:
        first = normalize_frc_question("  R101   是否有效？\n")
        second = normalize_frc_question("R101 是否有效？")

        self.assertEqual(first, "R101 是否有效?")
        self.assertEqual(frc_question_hash(first), frc_question_hash(second))

    def test_rejects_blank_question(self) -> None:
        with self.assertRaises(InvalidFRCQuestion):
            normalize_frc_question("\x00 \n\t")

    def test_rejects_oversized_question(self) -> None:
        with self.assertRaisesRegex(InvalidFRCQuestion, "最多"):
            normalize_frc_question("規則 " * (FRC_MAX_QUESTION_CHARS // 2 + 1))

    def test_mentions_are_removed_before_search_and_hash(self) -> None:
        normalized = normalize_frc_question(
            "請查 <@123456789> 和 <#987654321> 的 R101"
        )

        self.assertNotIn("<@", normalized)
        self.assertNotIn("<#", normalized)
        self.assertEqual(
            extract_question_rule_numbers(normalized),
            ["R101"],
        )


class FRCRetrievalContextTests(unittest.TestCase):
    def test_semantic_results_are_not_dropped_when_keyword_results_fill_limit(self) -> None:
        keyword_rows = [
            {"document_id": 1, "sort_index": index}
            for index in range(8)
        ]
        semantic_rows = [
            {"document_id": 2, "sort_index": 0},
            {"document_id": 1, "sort_index": 0},
        ]

        rows = merge_frc_search_results(
            keyword_rows,
            semantic_rows,
            limit=8,
        )

        self.assertEqual(len(rows), 8)
        self.assertEqual(rows[0], keyword_rows[0])
        self.assertEqual(rows[1], semantic_rows[0])
        self.assertEqual(len({
            (row["document_id"], row["sort_index"])
            for row in rows
        }), len(rows))

    def test_rule_number_extraction_deduplicates_results(self) -> None:
        self.assertEqual(
            extract_question_rule_numbers("R101 與 C5；R101 再次出現"),
            ["R101", "C5"],
        )

    def test_search_keywords_use_normalized_question(self) -> None:
        self.assertIn(
            "機器人",
            build_frc_search_keywords("機器人 是否允許離開場地"),
        )

    def test_natural_season_theme_expands_to_manual_theme_terms(self) -> None:
        keywords = build_frc_search_keywords("今年的賽季主題是什麼")

        self.assertIn("主題", keywords)
        self.assertIn("rebuilt", keywords.casefold())

    def test_natural_robot_field_query_expands_intent_terms(self) -> None:
        keywords = build_frc_search_keywords("機器人可以離開場地嗎")

        self.assertIn("離開", keywords)
        self.assertIn("場地", keywords)
        self.assertIn("robot", keywords)

    def test_chinese_natural_questions_produce_searchable_terms(self) -> None:
        structure_keywords = build_frc_search_keywords(
            "今年的機器人大概需要甚麼結構"
        )
        bumper_keywords = build_frc_search_keywords("Bumper要做多厚")
        paraphrase_keywords = build_frc_search_keywords(
            "機器人設計時有哪些需要特別注意的地方"
        )

        self.assertIn("機器人", structure_keywords)
        self.assertIn("結構", structure_keywords)
        self.assertIn("bumper", bumper_keywords.casefold())
        self.assertIn("厚度", bumper_keywords)
        self.assertIn("設計", paraphrase_keywords)
        self.assertIn("注意", paraphrase_keywords)

    def test_rule_number_is_extracted_before_adjacent_chinese_text(self) -> None:
        self.assertEqual(
            extract_question_rule_numbers("R107是甚麼規則"),
            ["R107"],
        )

    def test_team_update_number_is_extracted_from_compact_question(self) -> None:
        self.assertEqual(
            extract_question_team_update_numbers(
                "team update12講了甚麼"
            ),
            ["12"],
        )

    def test_context_deduplicates_and_preserves_source_metadata(self) -> None:
        rows = [
            {
                "document_id": 1,
                "season": 2026,
                "doc_type": "manual",
                "section": "第 1 節",
                "section_path": "過長章節路徑不應出現在引用",
                "rule_number": "R101",
                "page_number": 12,
                "raw_text": "機器人不得離開場地。",
                "source_url": "https://www.firstinspires.org/manual.pdf",
            },
            {
                "document_id": 1,
                "season": 2026,
                "doc_type": "manual",
                "section": "第 1 節",
                "section_path": "過長章節路徑不應出現在引用",
                "rule_number": "R101",
                "page_number": 12,
                "raw_text": "機器人不得離開場地。",
                "source_url": "https://www.firstinspires.org/manual.pdf",
            },
        ]

        context, chunks = build_frc_context(rows, max_chunks=8)

        self.assertEqual(len(chunks), 1)
        self.assertIn("[Game Manual｜2026｜p.12｜R101]", context)
        self.assertNotIn("過長章節路徑", context)
        self.assertIn("機器人不得離開場地", context)

    def test_context_labels_combined_team_updates_concisely(self) -> None:
        rows = [
            {
                "document_id": 2,
                "season": 2026,
                "doc_type": "team_update",
                "section": "更新",
                "section_path": "冗長章節路徑",
                "rule_number": "R501",
                "page_number": 42,
                "raw_text": "允許的馬達。",
                "source_url": "",
            },
        ]

        context, _ = build_frc_context(rows, max_chunks=1)

        self.assertIn(
            "[Team Update 合併檔｜2026｜p.42｜R501]",
            context,
        )
        self.assertNotIn("冗長章節路徑", context)

    def test_context_respects_configured_character_limit(self) -> None:
        rows = [
            {
                "document_id": 1,
                "season": 2026,
                "section": "",
                "rule_number": None,
                "page_number": index,
                "raw_text": "x" * 100,
                "source_url": "",
            }
            for index in range(1, 400)
        ]

        context, chunks = build_frc_context(
            rows,
            max_chunks=100,
            max_chars=FRC_MAX_CONTEXT_CHARS,
        )

        self.assertLessEqual(len(context), FRC_MAX_CONTEXT_CHARS + 500)
        self.assertGreater(len(chunks), 0)


if __name__ == "__main__":
    unittest.main()
