import json
import unittest

from database import (
    FRC_MANUAL_CHUNK_MAX_CHARS,
    _initialize_schema,
    activate_frc_manual_sources,
    extract_frc_rule_numbers,
    frc_question_hash,
    get_frc_manual_chunks_for_summaries,
    get_frc_manual_document,
    normalize_frc_question,
    replace_frc_manual_chunks,
    search_frc_manual_chunks,
    search_semantic_frc_manual_section_summaries,
    upsert_frc_manual_document,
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


class FetchOneConnection(RecordingConnection):
    def execute(self, statement: str, parameters: object = None) -> object:
        super().execute(statement, parameters)
        return MockFetchOne({"id": 42})


class FetchManyConnection(RecordingConnection):
    def __init__(self, rows: list[dict[str, object]]) -> None:
        super().__init__()
        self.rows = rows

    def execute(self, statement: str, parameters: object = None) -> object:
        super().execute(statement, parameters)
        return self.rows


class MockFetchOne:
    def __init__(self, row: dict[str, int]) -> None:
        self.row = row

    def fetchone(self) -> dict[str, int]:
        return self.row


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
        self.assertIn(
            "CREATE TABLE IF NOT EXISTS frc_manual_section_summaries",
            joined,
        )
        self.assertIn("index_version INTEGER NOT NULL DEFAULT 1", joined)
        self.assertIn(
            "DROP CONSTRAINT IF EXISTS "
            "frc_manual_documents_season_sha256_key",
            joined,
        )
        self.assertIn(
            "ON frc_manual_documents(season, sha256, index_version)",
            joined,
        )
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

    def test_document_versions_can_share_a_source_hash(self) -> None:
        connection = FetchOneConnection()

        document_id = upsert_frc_manual_document.__wrapped__(
            connection,  # type: ignore[arg-type]
            2026,
            "https://example.test/manual.pdf",
            "same-pdf-hash",
            "Game Manual",
            100,
            index_version=2,
            enabled=False,
        )

        self.assertEqual(document_id, 42)
        self.assertIn(
            "ON CONFLICT (season, sha256, index_version)",
            connection.statements[-1],
        )
        self.assertEqual(connection.parameters[-1][3], 2)  # type: ignore[index]

        get_frc_manual_document.__wrapped__(
            connection,  # type: ignore[arg-type]
            2026,
            "same-pdf-hash",
            2,
        )

        self.assertIn("AND index_version = %s", connection.statements[-1])
        self.assertEqual(
            connection.parameters[-1],
            (2026, "same-pdf-hash", 2),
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

    def test_summary_search_filters_by_enabled_season_and_embedding_model(
        self,
    ) -> None:
        connection = FetchManyConnection(
            [
                {
                    "document_id": 1,
                    "summary_index": 0,
                    "section_path": "Manual > 2026 > 1. General",
                    "page_start": 3,
                    "embedding_json": json.dumps([1.0, 0.0]),
                    "summary_text": "first section",
                },
                {
                    "document_id": 1,
                    "summary_index": 1,
                    "section_path": "Manual > 2026 > 1. General",
                    "page_start": 5,
                    "embedding_json": json.dumps([0.99, 0.1]),
                    "summary_text": "duplicate section",
                },
                {
                    "document_id": 1,
                    "summary_index": 2,
                    "section_path": "Manual > 2026 > 2. Field",
                    "page_start": 9,
                    "embedding_json": json.dumps([0.8, 0.6]),
                    "summary_text": "second section",
                },
            ]
        )

        results = search_semantic_frc_manual_section_summaries.__wrapped__(
            connection,  # type: ignore[arg-type]
            2026,
            [1.0, 0.0],
            5,
            "gemini-embedding-2",
            0.4,
        )

        self.assertEqual(
            [row["summary_text"] for row in results],
            ["first section", "second section"],
        )
        self.assertIn("d.enabled = TRUE", connection.statements[-1])
        self.assertIn("s.embedding_model = %s", connection.statements[-1])
        self.assertEqual(
            connection.parameters[-1],
            (2026, "gemini-embedding-2"),
        )

    def test_summary_source_lookup_preserves_ranked_chunk_references(self) -> None:
        connection = FetchManyConnection([{}, {}, {}])

        results = get_frc_manual_chunks_for_summaries.__wrapped__(
            connection,  # type: ignore[arg-type]
            [
                {
                    "document_id": 42,
                    "source_sort_indexes_json": "[3, 5]",
                },
                {
                    "document_id": 43,
                    "source_sort_indexes_json": "[2]",
                },
            ],
        )

        self.assertEqual(len(results), 3)
        self.assertIn("requested.summary_rank", connection.statements[-1])
        self.assertEqual(
            connection.parameters[-1],
            ([42, 42, 43], [3, 5, 2], [0, 0, 1], [0, 1, 0]),
        )
        with self.assertRaisesRegex(RuntimeError, "source chunk references"):
            get_frc_manual_chunks_for_summaries.__wrapped__(
                connection,  # type: ignore[arg-type]
                [
                    {
                        "document_id": 42,
                        "source_sort_indexes_json": "[true]",
                    }
                ],
            )

    def test_source_activation_retires_old_seasons_and_single_files(self) -> None:
        connection = RecordingConnection()

        activate_frc_manual_sources.__wrapped__(
            connection,  # type: ignore[arg-type]
            2027,
            [12, 14],
        )

        statement = connection.statements[-1]
        self.assertIn("SET enabled = (season = %s AND id = ANY", statement)
        self.assertIn("WHERE enabled = TRUE OR season = %s", statement)
        self.assertEqual(connection.parameters[-1][0], 2027)  # type: ignore[index]
        self.assertEqual(connection.parameters[-1][1], [12, 14])  # type: ignore[index]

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
