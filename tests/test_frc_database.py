import unittest

from database import (
    FRC_MANUAL_CHUNK_MAX_CHARS,
    _initialize_schema,
    activate_frc_manual_sources,
    extract_frc_rule_numbers,
    frc_question_hash,
    normalize_frc_question,
    replace_frc_manual_chunks,
    search_frc_manual_chunks,
)


class RecordingConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.parameters: list[object] = []

    def execute(self, statement: str, parameters: object = None) -> object:
        self.statements.append(statement)
        self.parameters.append(parameters)
        return []

    def commit(self) -> None:
        pass


class FRCDatabaseSchemaTests(unittest.TestCase):
    def test_phase_one_tables_are_idempotent(self) -> None:
        connection = RecordingConnection()

        _initialize_schema(connection)  # type: ignore[arg-type]

        joined = "\n".join(connection.statements)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_manual_documents", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_manual_chunks", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_manual_ingestions", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_ask_usage", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_ask_cache", joined)
        self.assertIn("CREATE TABLE IF NOT EXISTS frc_manual_embeddings", joined)
        self.assertIn("UNIQUE (season, sha256)", joined)
        self.assertIn("ON DELETE CASCADE", joined)

    def test_normalized_question_hash_ignores_whitespace_and_case(self) -> None:
        self.assertEqual(
            normalize_frc_question("  R101   是否有效？\n"),
            "r101 是否有效？",
        )
        self.assertEqual(
            frc_question_hash("R101 是否有效？"),
            frc_question_hash("  r101   是否有效？ "),
        )

    def test_rule_number_extraction_handles_supported_prefixes(self) -> None:
        self.assertEqual(
            extract_frc_rule_numbers("依據 R101、C5 與 I12；R101 重複。"),
            ["R101", "C5", "I12"],
        )

    def test_rule_number_extraction_allows_adjacent_chinese_text(self) -> None:
        self.assertEqual(
            extract_frc_rule_numbers("R107是重要規則"),
            ["R107"],
        )

    def test_explicit_team_update_search_targets_the_combined_source(self) -> None:
        connection = RecordingConnection()

        results = search_frc_manual_chunks.__wrapped__(
            connection,  # type: ignore[arg-type]
            2026,
            [],
            "",
            team_update_numbers=["12"],
        )

        self.assertEqual(results, [])
        statement = connection.statements[-1]
        self.assertIn("source_url ILIKE %s", statement)
        self.assertIn("normalized_text ~*", statement)
        parameters = connection.parameters[-1]
        self.assertEqual(parameters[0], 2026)  # type: ignore[index]
        self.assertEqual(parameters[1], "%combined%")  # type: ignore[index]
        self.assertIn("12", parameters[2][0])  # type: ignore[index]

    def test_source_activation_retires_old_seasons_and_single_files(self) -> None:
        connection = RecordingConnection()

        activate_frc_manual_sources.__wrapped__(
            connection,  # type: ignore[arg-type]
            2027,
            [
                "https://firstfrc.blob.core.windows.net/frc2027/Manual/2027GameManual.pdf",
                "https://firstfrc.blob.core.windows.net/frc2027/Manual/TeamUpdates/TeamUpdate-Combined.pdf",
            ],
        )

        statement = connection.statements[-1]
        self.assertIn("SET enabled = (season = %s AND source_url = ANY", statement)
        self.assertIn("WHERE enabled = TRUE OR season = %s", statement)
        self.assertEqual(connection.parameters[-1][0], 2027)  # type: ignore[index]

    def test_chunk_replacement_rejects_oversized_chunk(self) -> None:
        connection = RecordingConnection()

        with self.assertRaisesRegex(ValueError, "exceeds"):
            replace_frc_manual_chunks.__wrapped__(
                connection,
                1,
                2026,
                [
                    (
                        "第 1 節",
                        "FRC Game Manual > 2026 > 第 1 節",
                        "manual",
                        "R101",
                        1,
                        "x" * (FRC_MANUAL_CHUNK_MAX_CHARS + 1),
                        "x",
                        0,
                    )
                ],
            )


if __name__ == "__main__":
    unittest.main()
