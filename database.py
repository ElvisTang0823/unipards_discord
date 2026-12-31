import asyncio
import json
import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial, wraps
from pathlib import Path
from typing import Any, Awaitable, Callable, Concatenate, ParamSpec, TypeVar, cast

import pgembed
from pgembed import _commands as pgembed_commands
import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

P = ParamSpec("P")
R = TypeVar("R")
PGEMBED_START_TIMEOUT_SECONDS = 120
PGEMBED_START_LOCK = threading.Lock()
FRC_MANUAL_CHUNK_MAX_CHARS = 12_000
FRC_RULE_NUMBER_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])([RCI]\d{1,4})(?![A-Za-z0-9])",
    re.IGNORECASE,
)
FRC_MANUAL_SEARCH_INDEX_STATEMENT = """
CREATE INDEX IF NOT EXISTS idx_frc_manual_chunks_fulltext
ON frc_manual_chunks USING GIN (
    to_tsvector('simple', coalesce(normalized_text, ''))
)
"""


class Database:
    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool
        self.executor = ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="postgres-db",
        )
        self.queue: asyncio.Queue[
            tuple[
                Callable[..., Any],
                tuple[Any, ...],
                dict[str, Any],
                asyncio.Future[Any],
            ]
        ] = asyncio.Queue(maxsize=32)
        self.workers: list[asyncio.Task[None]] = []
        self.accepting = False
        self.closed = False

    async def open(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            self.executor,
            partial(self.pool.open, wait=True),
        )
        self.accepting = True
        self.workers = [
            asyncio.create_task(self._worker(), name=f"postgres-db-{index}")
            for index in range(4)
        ]

    async def run(self, function: Callable[..., Any], *args: Any) -> Any:
        return await self._submit(function, args, {})

    async def _submit(
        self,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        if not self.accepting:
            raise RuntimeError("PostgreSQL database is not accepting operations")
        loop = asyncio.get_running_loop()
        result: asyncio.Future[Any] = loop.create_future()
        try:
            self.queue.put_nowait((function, args, kwargs, result))
        except asyncio.QueueFull as error:
            raise DatabaseBusyError(
                "PostgreSQL operation queue is full"
            ) from error
        return await result

    async def _worker(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            function, args, kwargs, result = await self.queue.get()
            try:
                value = await loop.run_in_executor(
                    self.executor,
                    partial(self._run_with_kwargs, function, args, kwargs),
                )
            except Exception as error:
                if not result.done():
                    result.set_exception(error)
            else:
                if not result.done():
                    result.set_result(value)
            finally:
                self.queue.task_done()

    def _run_with_kwargs(
        self,
        function: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        with self.pool.connection() as connection:
            return function(connection, *args, **kwargs)

    async def close(self) -> None:
        if self.closed:
            return
        self.accepting = False
        try:
            await self.queue.join()
        finally:
            for worker in self.workers:
                worker.cancel()
            if self.workers:
                await asyncio.gather(*self.workers, return_exceptions=True)
            self.workers.clear()
            try:
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(self.executor, self.pool.close)
            finally:
                await asyncio.to_thread(self.executor.shutdown, wait=True)
                self.closed = True


class DatabaseBusyError(psycopg.OperationalError):
    pass


def database_operation(
    function: Callable[Concatenate[psycopg.Connection[Any], P], R],
) -> Callable[Concatenate[Database, P], Awaitable[R]]:
    @wraps(function)
    async def run(
        database: Database,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        return await database._submit(
            function,
            args,
            dict(kwargs),
        )

    return cast(Callable[Concatenate[Database, P], Awaitable[R]], run)


def _initialize_schema(connection: psycopg.Connection[Any]) -> None:
    statements = (
        """
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS channel_owners (
            feature TEXT NOT NULL,
            channel_id BIGINT NOT NULL,
            owner_id BIGINT NOT NULL,
            PRIMARY KEY (feature, channel_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS vote_polls (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            channel_id BIGINT NOT NULL,
            message_id BIGINT,
            creator_id BIGINT NOT NULL,
            creator_name TEXT NOT NULL DEFAULT '',
            creator_avatar_url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            options_json TEXT NOT NULL,
            max_votes INTEGER NOT NULL,
            deadline_at TEXT NOT NULL,
            webhook_id BIGINT,
            webhook_token TEXT,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closing', 'closed')),
            result_message_id BIGINT,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS vote_ballots (
            poll_id BIGINT NOT NULL REFERENCES vote_polls(id) ON DELETE CASCADE,
            voter_id BIGINT NOT NULL,
            option_index INTEGER NOT NULL,
            PRIMARY KEY (poll_id, voter_id, option_index)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_vote_polls_status_deadline
        ON vote_polls(status, deadline_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS signup_events (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            channel_id BIGINT NOT NULL,
            panel_message_id BIGINT,
            creator_id BIGINT NOT NULL,
            creator_name TEXT NOT NULL,
            creator_avatar_url TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            deadline_at TEXT NOT NULL,
            capacity INTEGER NOT NULL DEFAULT 0,
            role_ids_json TEXT NOT NULL,
            webhook_id BIGINT,
            webhook_token TEXT,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (
                    status IN (
                        'open', 'closing', 'selecting', 'announcing', 'closed'
                    )
                ),
            selection_deadline_at TEXT,
            selection_message_id BIGINT,
            selection_channel_id BIGINT,
            selected_user_ids_json TEXT NOT NULL DEFAULT '[]',
            announcement_message_ids_json TEXT NOT NULL DEFAULT '[]',
            organizer_notice_message_id BIGINT,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS signup_members (
            event_id BIGINT NOT NULL REFERENCES signup_events(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL,
            display_name TEXT NOT NULL,
            registered_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            eligible_at_cutoff INTEGER,
            result TEXT CHECK (result IN ('accepted', 'waitlist', 'ineligible')),
            PRIMARY KEY (event_id, user_id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_signup_events_status_deadline
        ON signup_events(status, deadline_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS order_events (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            guild_id BIGINT NOT NULL,
            channel_id BIGINT NOT NULL,
            panel_message_id BIGINT,
            creator_id BIGINT NOT NULL,
            creator_name TEXT NOT NULL,
            creator_avatar_url TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            attachment_url TEXT NOT NULL,
            deadline_at TEXT NOT NULL,
            webhook_id BIGINT,
            webhook_token TEXT,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'announcing', 'closed')),
            announcement_message_ids_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS order_participants (
            event_id BIGINT NOT NULL REFERENCES order_events(id) ON DELETE CASCADE,
            user_id BIGINT NOT NULL,
            display_name TEXT NOT NULL,
            items TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (event_id, user_id)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_order_events_status_deadline
        ON order_events(status, deadline_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS command_rate_limits (
            user_id BIGINT NOT NULL,
            bucket TEXT NOT NULL,
            last_request_at TIMESTAMPTZ NOT NULL,
            previous_request_at TIMESTAMPTZ,
            PRIMARY KEY (user_id, bucket)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS first_rss_items (
            guid TEXT PRIMARY KEY,
            link TEXT NOT NULL UNIQUE,
            message_id BIGINT NOT NULL,
            published_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS first_rss_history_scans (
            channel_id BIGINT PRIMARY KEY,
            completed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS team_update_items (
            link TEXT PRIMARY KEY,
            update_number INTEGER NOT NULL,
            message_id BIGINT,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_command_rate_limits_last_request
        ON command_rate_limits(last_request_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_manual_documents (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            season INTEGER NOT NULL,
            source_url TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            index_version INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL DEFAULT '',
            file_size_bytes BIGINT NOT NULL DEFAULT 0
                CHECK (file_size_bytes >= 0),
            fetched_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            last_error TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_manual_chunks (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            document_id BIGINT NOT NULL
                REFERENCES frc_manual_documents(id) ON DELETE CASCADE,
            season INTEGER NOT NULL,
            section TEXT NOT NULL DEFAULT '',
            section_path TEXT NOT NULL DEFAULT '',
            doc_type TEXT NOT NULL DEFAULT 'manual',
            rule_number TEXT,
            page_number INTEGER NOT NULL CHECK (page_number > 0),
            raw_text TEXT NOT NULL,
            normalized_text TEXT NOT NULL,
            sort_index INTEGER NOT NULL CHECK (sort_index >= 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (document_id, sort_index)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_frc_manual_chunks_lookup
        ON frc_manual_chunks(season, rule_number, page_number)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_frc_manual_chunks_document
        ON frc_manual_chunks(document_id, sort_index)
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_manual_embeddings (
            document_id BIGINT NOT NULL
                REFERENCES frc_manual_documents(id) ON DELETE CASCADE,
            sort_index INTEGER NOT NULL CHECK (sort_index >= 0),
            embedding_model TEXT NOT NULL,
            embedding_json TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (document_id, sort_index)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_manual_section_summaries (
            document_id BIGINT NOT NULL
                REFERENCES frc_manual_documents(id) ON DELETE CASCADE,
            summary_index INTEGER NOT NULL CHECK (summary_index >= 0),
            section_path TEXT NOT NULL,
            page_start INTEGER NOT NULL CHECK (page_start > 0),
            page_end INTEGER NOT NULL CHECK (page_end >= page_start),
            source_sort_indexes_json TEXT NOT NULL,
            source_hash TEXT NOT NULL,
            summary_text TEXT NOT NULL,
            embedding_model TEXT NOT NULL,
            embedding_json TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (document_id, summary_index)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_manual_ingestions (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            season INTEGER NOT NULL,
            source_url TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL,
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL
                CHECK (status IN ('success', 'failed', 'unchanged')),
            sha256 TEXT,
            added_chunks INTEGER NOT NULL DEFAULT 0,
            updated_chunks INTEGER NOT NULL DEFAULT 0,
            deleted_chunks INTEGER NOT NULL DEFAULT 0,
            error_type TEXT NOT NULL DEFAULT '',
            error_summary TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_frc_manual_ingestions_season
        ON frc_manual_ingestions(season, started_at DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_ask_usage (
            id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            user_id BIGINT NOT NULL,
            season INTEGER NOT NULL,
            requested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            success BOOLEAN NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            error_type TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_frc_ask_usage_user_request
        ON frc_ask_usage(user_id, requested_at DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS frc_ask_cache (
            question_hash TEXT NOT NULL,
            season INTEGER NOT NULL,
            answer_text TEXT NOT NULL,
            sources_json TEXT NOT NULL DEFAULT '[]',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (question_hash, season)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_frc_ask_cache_expiry
        ON frc_ask_cache(expires_at)
        """,
    )
    for statement in statements:
        connection.execute(statement)
    connection.execute(FRC_MANUAL_SEARCH_INDEX_STATEMENT)
    connection.execute(
        "ALTER TABLE frc_manual_chunks "
        "ADD COLUMN IF NOT EXISTS section_path TEXT NOT NULL DEFAULT ''"
    )
    connection.execute(
        "ALTER TABLE frc_manual_chunks "
        "ADD COLUMN IF NOT EXISTS doc_type TEXT NOT NULL DEFAULT 'manual'"
    )
    connection.execute(
        "ALTER TABLE frc_manual_documents "
        "ADD COLUMN IF NOT EXISTS index_version INTEGER NOT NULL DEFAULT 1"
    )
    connection.execute(
        "ALTER TABLE frc_manual_documents "
        "DROP CONSTRAINT IF EXISTS frc_manual_documents_season_sha256_key"
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_frc_manual_documents_version
        ON frc_manual_documents(season, sha256, index_version)
        """
    )


def _executemany(
    connection: psycopg.Connection[Any],
    query: str,
    parameters: Any,
) -> None:
    with connection.cursor() as cursor:
        cursor.executemany(query, parameters)


def normalize_frc_question(question: str) -> str:
    return " ".join(question.strip().split()).casefold()


def frc_question_hash(question: str) -> str:
    normalized = normalize_frc_question(question)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def extract_frc_rule_numbers(text: str) -> list[str]:
    return list(
        dict.fromkeys(
            match.group(1).upper()
            for match in FRC_RULE_NUMBER_PATTERN.finditer(text)
        )
    )


@database_operation
def upsert_frc_manual_document(
    connection: psycopg.Connection[Any],
    season: int,
    source_url: str,
    sha256: str,
    title: str,
    file_size_bytes: int,
    *,
    index_version: int = 1,
    enabled: bool = True,
    last_error: str = "",
) -> int:
    row = connection.execute(
        """
        INSERT INTO frc_manual_documents (
            season, source_url, sha256, index_version, title, file_size_bytes,
            enabled, last_error, fetched_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (season, sha256, index_version) DO UPDATE SET
            source_url = excluded.source_url,
            title = excluded.title,
            file_size_bytes = excluded.file_size_bytes,
            enabled = excluded.enabled,
            last_error = excluded.last_error,
            fetched_at = CURRENT_TIMESTAMP
        RETURNING id
        """,
        (
            season,
            source_url,
            sha256,
            index_version,
            title,
            file_size_bytes,
            enabled,
            last_error,
        ),
    ).fetchone()
    connection.commit()
    return int(row["id"])


@database_operation
def get_frc_manual_document(
    connection: psycopg.Connection[Any],
    season: int,
    sha256: str,
    index_version: int = 1,
) -> dict[str, Any] | None:
    return connection.execute(
        """
        SELECT * FROM frc_manual_documents
        WHERE season = %s AND sha256 = %s AND index_version = %s
        """,
        (season, sha256, index_version),
    ).fetchone()


@database_operation
def replace_frc_manual_chunks(
    connection: psycopg.Connection[Any],
    document_id: int,
    season: int,
    chunks: list[
        tuple[str, str, str, str | None, int, str, str, int]
    ],
) -> tuple[int, int]:
    for (
        section,
        section_path,
        doc_type,
        rule_number,
        page_number,
        raw_text,
        normalized_text,
        sort_index,
    ) in chunks:
        if len(raw_text) > FRC_MANUAL_CHUNK_MAX_CHARS:
            raise ValueError(
                f"FRC manual chunk exceeds {FRC_MANUAL_CHUNK_MAX_CHARS} characters"
            )
        if page_number <= 0:
            raise ValueError("FRC manual chunk page_number must be positive")
        if sort_index < 0:
            raise ValueError("FRC manual chunk sort_index must not be negative")

    with connection.transaction():
        previous_count = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM frc_manual_chunks "
                "WHERE document_id = %s",
                (document_id,),
            ).fetchone()["count"]
        )
        connection.execute(
            "DELETE FROM frc_manual_chunks WHERE document_id = %s",
            (document_id,),
        )
        connection.execute(
            "DELETE FROM frc_manual_embeddings WHERE document_id = %s",
            (document_id,),
        )
        connection.execute(
            "DELETE FROM frc_manual_section_summaries "
            "WHERE document_id = %s",
            (document_id,),
        )
        _executemany(
            connection,
            """
            INSERT INTO frc_manual_chunks (
                document_id, season, section, section_path, doc_type,
                rule_number, page_number, raw_text, normalized_text, sort_index
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                (
                    document_id,
                    season,
                    section,
                    section_path,
                    doc_type,
                    rule_number,
                    page_number,
                    raw_text,
                    normalized_text,
                    sort_index,
                )
                for (
                    section,
                    section_path,
                    doc_type,
                    rule_number,
                    page_number,
                    raw_text,
                    normalized_text,
                    sort_index,
                ) in chunks
            ),
        )
    return len(chunks), previous_count


@database_operation
def get_frc_manual_chunks(
    connection: psycopg.Connection[Any],
    document_id: int,
) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM frc_manual_chunks
            WHERE document_id = %s
            ORDER BY sort_index, page_number
            """,
            (document_id,),
        )
    )


@database_operation
def get_frc_manual_embedding_status(
    connection: psycopg.Connection[Any],
    document_id: int,
) -> tuple[str | None, int]:
    row = connection.execute(
        """
        SELECT COUNT(*) AS embedding_count,
               COUNT(DISTINCT embedding_model) AS model_count,
               MIN(embedding_model) AS embedding_model
        FROM frc_manual_embeddings
        WHERE document_id = %s
        """,
        (document_id,),
    ).fetchone()
    if row is None:
        return None, 0
    model = (
        str(row["embedding_model"])
        if int(row["model_count"]) == 1
        else None
    )
    return model, int(row["embedding_count"])


@database_operation
def save_frc_manual_embeddings(
    connection: psycopg.Connection[Any],
    document_id: int,
    embedding_model: str,
    embeddings: list[tuple[int, list[float]]],
) -> None:
    with connection.transaction():
        connection.execute(
            "DELETE FROM frc_manual_embeddings WHERE document_id = %s",
            (document_id,),
        )
        _executemany(
            connection,
            """
            INSERT INTO frc_manual_embeddings (
                document_id, sort_index, embedding_model, embedding_json
            )
            VALUES (%s, %s, %s, %s)
            """,
            (
                (
                    document_id,
                    sort_index,
                    embedding_model,
                    json.dumps(embedding, ensure_ascii=False),
                )
                for sort_index, embedding in embeddings
            ),
        )


@database_operation
def get_frc_manual_section_summaries(
    connection: psycopg.Connection[Any],
    document_id: int,
) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT *
            FROM frc_manual_section_summaries
            WHERE document_id = %s
            ORDER BY summary_index
            """,
            (document_id,),
        )
    )


@database_operation
def save_frc_manual_section_summaries(
    connection: psycopg.Connection[Any],
    document_id: int,
    summaries: list[dict[str, Any]],
) -> None:
    for summary in summaries:
        page_start = int(summary["page_start"])
        page_end = int(summary["page_end"])
        source_indexes = summary["source_sort_indexes"]
        if page_start <= 0 or page_end < page_start:
            raise ValueError("Invalid FRC manual summary page range")
        if not isinstance(source_indexes, list) or not source_indexes:
            raise ValueError("FRC manual summary must reference source chunks")
        if any(
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
            for index in source_indexes
        ):
            raise ValueError("Invalid FRC manual summary source chunk index")
        if not summary["summary_text"].strip():
            raise ValueError("FRC manual summary text must not be empty")
        if not summary["embedding_model"] or not summary["embedding"]:
            raise ValueError("FRC manual summary embedding must not be empty")

    with connection.transaction():
        connection.execute(
            "DELETE FROM frc_manual_section_summaries "
            "WHERE document_id = %s",
            (document_id,),
        )
        _executemany(
            connection,
            """
            INSERT INTO frc_manual_section_summaries (
                document_id, summary_index, section_path, page_start,
                page_end, source_sort_indexes_json, source_hash,
                summary_text, embedding_model, embedding_json
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                (
                    document_id,
                    int(summary["summary_index"]),
                    str(summary["section_path"]),
                    int(summary["page_start"]),
                    int(summary["page_end"]),
                    json.dumps(
                        summary["source_sort_indexes"],
                        ensure_ascii=False,
                    ),
                    str(summary["source_hash"]),
                    str(summary["summary_text"]),
                    str(summary["embedding_model"]),
                    json.dumps(summary["embedding"], ensure_ascii=False),
                )
                for summary in summaries
            ),
        )


@database_operation
def search_semantic_frc_manual_section_summaries(
    connection: psycopg.Connection[Any],
    season: int,
    query_embedding: list[float],
    limit: int,
    embedding_model: str,
    min_score: float = 0.4,
) -> list[dict[str, Any]]:
    if not query_embedding or limit <= 0:
        return []
    rows = list(
        connection.execute(
            """
            SELECT s.*, d.source_url, d.season
            FROM frc_manual_section_summaries AS s
            JOIN frc_manual_documents AS d ON d.id = s.document_id
            WHERE d.enabled = TRUE
              AND d.season = %s
              AND s.embedding_model = %s
            """,
            (season, embedding_model),
        )
    )
    query_norm = sum(value * value for value in query_embedding) ** 0.5
    if query_norm == 0:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        try:
            embedding = json.loads(str(row["embedding_json"]))
        except (json.JSONDecodeError, TypeError):
            continue
        if (
            not isinstance(embedding, list)
            or len(embedding) != len(query_embedding)
        ):
            continue
        try:
            values = [float(value) for value in embedding]
        except (TypeError, ValueError):
            continue
        dot_product = sum(
            query_value * summary_value
            for query_value, summary_value in zip(query_embedding, values)
        )
        summary_norm = sum(value * value for value in values) ** 0.5
        if summary_norm == 0:
            continue
        similarity = dot_product / (query_norm * summary_norm)
        if similarity >= min_score:
            scored.append((similarity, row))

    scored.sort(
        key=lambda item: (
            item[0],
            -int(item[1]["page_start"]),
            -int(item[1]["summary_index"]),
        ),
        reverse=True,
    )
    results: list[dict[str, Any]] = []
    seen_sections: set[tuple[int, str]] = set()
    for _, row in scored:
        key = (int(row["document_id"]), str(row["section_path"]))
        if key in seen_sections:
            continue
        results.append(row)
        seen_sections.add(key)
        if len(results) >= min(max(limit, 1), 30):
            break
    return results


@database_operation
def get_frc_manual_chunks_for_summaries(
    connection: psycopg.Connection[Any],
    summaries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not summaries:
        return []
    document_ids: list[int] = []
    sort_indexes: list[int] = []
    summary_ranks: list[int] = []
    source_ranks: list[int] = []
    for summary_rank, summary in enumerate(summaries):
        try:
            indexes = json.loads(
                str(summary["source_sort_indexes_json"])
            )
        except (KeyError, json.JSONDecodeError, TypeError) as error:
            raise RuntimeError(
                "FRC manual summary has invalid source chunk references"
            ) from error
        if not isinstance(indexes, list) or not indexes:
            raise RuntimeError(
                "FRC manual summary has invalid source chunk references"
            )
        for source_rank, sort_index in enumerate(indexes):
            if (
                not isinstance(sort_index, int)
                or isinstance(sort_index, bool)
                or sort_index < 0
            ):
                raise RuntimeError(
                    "FRC manual summary has invalid source chunk references"
                )
            document_ids.append(int(summary["document_id"]))
            sort_indexes.append(sort_index)
            summary_ranks.append(summary_rank)
            source_ranks.append(source_rank)

    rows = list(
        connection.execute(
            """
            SELECT c.*, d.source_url,
                   requested.summary_rank, requested.source_rank
            FROM unnest(
                %s::bigint[], %s::integer[], %s::integer[], %s::integer[]
            ) AS requested(document_id, sort_index, summary_rank, source_rank)
            JOIN frc_manual_chunks AS c
              ON c.document_id = requested.document_id
             AND c.sort_index = requested.sort_index
            JOIN frc_manual_documents AS d ON d.id = c.document_id
            WHERE d.enabled = TRUE
            ORDER BY requested.summary_rank, requested.source_rank
            """,
            (
                document_ids,
                sort_indexes,
                summary_ranks,
                source_ranks,
            ),
        )
    )
    if len(rows) != len(document_ids):
        raise RuntimeError(
            "FRC manual summary references missing source chunks"
        )
    return rows


@database_operation
def search_semantic_frc_manual_chunks(
    connection: psycopg.Connection[Any],
    season: int,
    query_embedding: list[float],
    limit: int,
    embedding_model: str,
    min_score: float = 0.45,
) -> list[dict[str, Any]]:
    if not query_embedding or limit <= 0:
        return []
    normalized_limit = min(max(limit, 1), 30)
    rows = list(
        connection.execute(
            """
            SELECT c.*, d.source_url, e.embedding_json
            FROM frc_manual_chunks AS c
            JOIN frc_manual_documents AS d
              ON d.id = c.document_id
            JOIN frc_manual_embeddings AS e
              ON e.document_id = c.document_id
             AND e.sort_index = c.sort_index
             AND e.embedding_model = %s
            WHERE d.enabled = TRUE
              AND c.season = %s
            """,
            (embedding_model, season),
        )
    )

    query_norm = sum(value * value for value in query_embedding) ** 0.5
    if query_norm == 0:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        try:
            embedding = json.loads(str(row["embedding_json"]))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(embedding, list) or len(embedding) != len(query_embedding):
            continue
        dot_product = sum(
            float(query_value) * float(chunk_value)
            for query_value, chunk_value in zip(query_embedding, embedding)
        )
        chunk_norm = sum(float(value) * float(value) for value in embedding) ** 0.5
        if chunk_norm == 0:
            continue
        similarity = dot_product / (query_norm * chunk_norm)
        if similarity >= min_score:
            scored.append((similarity, row))

    scored.sort(
        key=lambda item: (
            item[0],
            -int(item[1]["page_number"]),
            -int(item[1]["sort_index"]),
        ),
        reverse=True,
    )
    return [row for _, row in scored[:normalized_limit]]


@database_operation
def get_latest_enabled_frc_season(
    connection: psycopg.Connection[Any],
) -> int | None:
    row = connection.execute(
        """
        SELECT season
        FROM frc_manual_documents
        WHERE enabled = TRUE
        ORDER BY season DESC, fetched_at DESC, id DESC
        LIMIT 1
        """
    ).fetchone()
    return int(row["season"]) if row is not None else None


@database_operation
def search_frc_manual_chunks(
    connection: psycopg.Connection[Any],
    season: int,
    rule_numbers: list[str],
    keywords: str,
    limit: int = 8,
    team_update_numbers: list[str] | None = None,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    normalized_limit = min(max(limit, 1), 30)

    if team_update_numbers:
        update_patterns = [
            (
                "team[[:space:]]+updates?[[:space:]]*#?"
                f"[[:space:]]*0*{int(number)}([^0-9]|$)"
            )
            for number in team_update_numbers
        ]
        return list(
            connection.execute(
                """
                SELECT c.*, d.source_url
                FROM frc_manual_chunks AS c
                JOIN frc_manual_documents AS d
                  ON d.id = c.document_id
                WHERE d.enabled = TRUE
                  AND c.season = %s
                  AND d.source_url ILIKE %s
                  AND EXISTS (
                      SELECT 1
                      FROM unnest(%s::text[]) AS patterns(pattern)
                      WHERE c.normalized_text ~* patterns.pattern
                  )
                ORDER BY c.page_number, c.sort_index, c.id
                LIMIT %s
                """,
                (
                    season,
                    "%combined%",
                    update_patterns,
                    normalized_limit,
                ),
            )
        )

    if rule_numbers:
        exact_patterns = [
            f"%{rule_number}%"
            for rule_number in rule_numbers
        ]
        exact_rows = list(
            connection.execute(
                """
                SELECT c.*, d.source_url
                FROM frc_manual_chunks AS c
                JOIN frc_manual_documents AS d
                  ON d.id = c.document_id
                WHERE d.enabled = TRUE
                  AND c.season = %s
                  AND (
                      c.rule_number = ANY(%s)
                      OR c.normalized_text ILIKE ANY(%s)
                  )
                ORDER BY
                    CASE c.doc_type WHEN 'team_update' THEN 0 ELSE 1 END,
                    c.page_number,
                    c.sort_index,
                    c.id
                LIMIT %s
                """,
                (
                    season,
                    [item.upper() for item in rule_numbers],
                    exact_patterns,
                    normalized_limit,
                ),
            )
        )
        if exact_rows:
            return exact_rows

    keyword_text = " ".join(keywords.strip().split())
    if not keyword_text:
        return []

    keyword_tokens = [
        token
        for token in keyword_text.split()
        if len(token) >= 2
    ]
    if not keyword_tokens:
        keyword_tokens = [keyword_text]
    keyword_patterns = [
        f"%{token.casefold()}%"
        for token in keyword_tokens
    ]

    return list(
        connection.execute(
            """
            SELECT c.*, d.source_url,
                   ts_rank(
                       to_tsvector('simple', coalesce(c.normalized_text, '')),
                       plainto_tsquery('simple', %s)
                   ) AS search_rank,
                   (
                       SELECT COUNT(*)
                       FROM unnest(%s::text[]) AS term
                       WHERE strpos(c.normalized_text, term) > 0
                   ) AS natural_match_count
            FROM frc_manual_chunks AS c
            JOIN frc_manual_documents AS d
              ON d.id = c.document_id
            WHERE d.enabled = TRUE
              AND c.season = %s
              AND (
                  to_tsvector('simple', coalesce(c.normalized_text, ''))
                  @@ plainto_tsquery('simple', %s)
                  OR c.normalized_text ILIKE ANY(%s)
              )
            ORDER BY natural_match_count DESC,
                     search_rank DESC,
                     c.page_number,
                     c.sort_index,
                     c.id
            LIMIT %s
            """,
            (
                keyword_text,
                [term.casefold() for term in keyword_tokens],
                season,
                keyword_text,
                keyword_patterns,
                normalized_limit,
            ),
        )
    )


@database_operation
def record_frc_manual_ingestion(
    connection: psycopg.Connection[Any],
    season: int,
    source_url: str,
    started_at: str,
    status: str,
    *,
    finished_at: str | None = None,
    sha256: str | None = None,
    added_chunks: int = 0,
    updated_chunks: int = 0,
    deleted_chunks: int = 0,
    error_type: str = "",
    error_summary: str = "",
) -> int:
    if status not in {"success", "failed", "unchanged"}:
        raise ValueError("Invalid FRC manual ingestion status")
    row = connection.execute(
        """
        INSERT INTO frc_manual_ingestions (
            season, source_url, started_at, finished_at, status, sha256,
            added_chunks, updated_chunks, deleted_chunks,
            error_type, error_summary
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            season,
            source_url,
            started_at,
            finished_at,
            status,
            sha256,
            added_chunks,
            updated_chunks,
            deleted_chunks,
            error_type,
            error_summary,
        ),
    ).fetchone()
    connection.commit()
    return int(row["id"])


@database_operation
def consume_frc_ask_quota(
    connection: psycopg.Connection[Any],
    user_id: int,
    season: int,
    *,
    exempt_user: bool = False,
    max_user_hour: int,
    max_user_day: int,
    max_global_minute: int,
    max_global_hour: int,
    max_global_day: int,
) -> tuple[bool, float, str]:
    with connection.transaction():
        windows: tuple[
            tuple[str, int, str, tuple[Any, ...]],
            ...
        ] = ()
        if not exempt_user:
            windows += (
                (
                    "個人每小時",
                    max_user_hour,
                    """
                    SELECT COUNT(*) AS count FROM frc_ask_usage
                    WHERE user_id = %s
                      AND requested_at >= clock_timestamp() - INTERVAL '1 hour'
                    """,
                    (user_id,),
                ),
                (
                    "個人每日",
                    max_user_day,
                    """
                    SELECT COUNT(*) AS count FROM frc_ask_usage
                    WHERE user_id = %s
                      AND requested_at >= clock_timestamp() - INTERVAL '1 day'
                    """,
                    (user_id,),
                ),
            )
        windows += (
            (
                "全域每分鐘",
                max_global_minute,
                """
                SELECT COUNT(*) AS count FROM frc_ask_usage
                WHERE requested_at >= clock_timestamp() - INTERVAL '1 minute'
                """,
                (),
            ),
            (
                "全域每小時",
                max_global_hour,
                """
                SELECT COUNT(*) AS count FROM frc_ask_usage
                WHERE requested_at >= clock_timestamp() - INTERVAL '1 hour'
                """,
                (),
            ),
            (
                "全域每日",
                max_global_day,
                """
                SELECT COUNT(*) AS count FROM frc_ask_usage
                WHERE requested_at >= clock_timestamp() - INTERVAL '1 day'
                """,
                (),
            ),
        )
        for label, maximum, query, parameters in windows:
            row = connection.execute(query, parameters).fetchone()
            count = int(row["count"])
            if count >= maximum:
                return False, 60.0 if "分鐘" in label else 3600.0, label

        row = connection.execute(
            """
            INSERT INTO frc_ask_usage (
                user_id, season, success, source, error_type
            )
            VALUES (%s, %s, FALSE, '', 'pending')
            RETURNING id
            """,
            (user_id, season),
        ).fetchone()
    return True, 0.0, str(row["id"])


@database_operation
def complete_frc_ask_usage(
    connection: psycopg.Connection[Any],
    usage_id: int,
    *,
    success: bool,
    source: str = "",
    error_type: str = "",
) -> None:
    connection.execute(
        """
        UPDATE frc_ask_usage
        SET success = %s, source = %s, error_type = %s
        WHERE id = %s
        """,
        (success, source, error_type, usage_id),
    )
    connection.commit()


@database_operation
def record_frc_ask_usage(
    connection: psycopg.Connection[Any],
    user_id: int,
    season: int,
    success: bool,
    *,
    source: str = "",
    error_type: str = "",
) -> int:
    row = connection.execute(
        """
        INSERT INTO frc_ask_usage (
            user_id, season, success, source, error_type
        )
        VALUES (%s, %s, %s, %s, %s)
        RETURNING id
        """,
        (user_id, season, success, source, error_type),
    ).fetchone()
    connection.commit()
    return int(row["id"])


@database_operation
def get_frc_ask_cache(
    connection: psycopg.Connection[Any],
    question_hash: str,
    season: int,
) -> dict[str, Any] | None:
    return connection.execute(
        """
        SELECT * FROM frc_ask_cache
        WHERE question_hash = %s
          AND season = %s
          AND expires_at > CURRENT_TIMESTAMP
        """,
        (question_hash, season),
    ).fetchone()


@database_operation
def save_frc_ask_cache(
    connection: psycopg.Connection[Any],
    question_hash: str,
    season: int,
    answer_text: str,
    sources_json: str,
    expires_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO frc_ask_cache (
            question_hash, season, answer_text, sources_json, expires_at
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (question_hash, season) DO UPDATE SET
            answer_text = excluded.answer_text,
            sources_json = excluded.sources_json,
            created_at = CURRENT_TIMESTAMP,
            expires_at = excluded.expires_at
        """,
        (
            question_hash,
            season,
            answer_text,
            sources_json,
            expires_at,
        ),
    )
    connection.commit()


@database_operation
def activate_frc_manual_document(
    connection: psycopg.Connection[Any],
    document_id: int,
    season: int,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE frc_manual_documents SET enabled = TRUE "
            "WHERE id = %s",
            (document_id,),
        )


@database_operation
def activate_frc_manual_sources(
    connection: psycopg.Connection[Any],
    season: int,
    document_ids: list[int],
) -> None:
    if not document_ids:
        raise ValueError("At least one staged FRC manual document is required")
    connection.execute(
        """
        UPDATE frc_manual_documents
        SET enabled = (season = %s AND id = ANY(%s::bigint[]))
        WHERE enabled = TRUE OR season = %s
        """,
        (season, document_ids, season),
    )
    connection.commit()


@database_operation
def cleanup_frc_ask_cache(
    connection: psycopg.Connection[Any],
) -> int:
    cursor = connection.execute(
        "DELETE FROM frc_ask_cache WHERE expires_at <= CURRENT_TIMESTAMP"
    )
    connection.commit()
    return int(cursor.rowcount)


@database_operation
def get_recent_frc_manual_ingestions(
    connection: psycopg.Connection[Any],
    limit: int = 20,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    return list(
        connection.execute(
            """
            SELECT * FROM frc_manual_ingestions
            ORDER BY started_at DESC, id DESC
            LIMIT %s
            """,
            (min(limit, 100),),
        )
    )


@database_operation
def get_first_rss_items(
    connection: psycopg.Connection[Any],
    guids: list[str],
    links: list[str],
) -> list[dict[str, Any]]:
    if not guids:
        return []
    return list(
        connection.execute(
            """
            SELECT guid, link
            FROM first_rss_items
            WHERE guid = ANY(%s) OR link = ANY(%s)
            """,
            (guids, links),
        )
    )


@database_operation
def has_first_rss_history_scan(
    connection: psycopg.Connection[Any],
    channel_id: int,
) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM first_rss_history_scans WHERE channel_id = %s",
            (channel_id,),
        ).fetchone()
        is not None
    )


@database_operation
def save_first_rss_history(
    connection: psycopg.Connection[Any],
    channel_id: int,
    items: list[tuple[str, str, int]],
    *,
    history_scan_completed: bool,
) -> None:
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO first_rss_items (guid, link, message_id)
            VALUES (%s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            items,
        )
    if history_scan_completed:
        connection.execute(
            """
            INSERT INTO first_rss_history_scans (channel_id)
            VALUES (%s)
            ON CONFLICT (channel_id) DO NOTHING
            """,
            (channel_id,),
        )
    connection.commit()


@database_operation
def save_first_rss_item(
    connection: psycopg.Connection[Any],
    guid: str,
    link: str,
    message_id: int,
) -> None:
    connection.execute(
        """
        INSERT INTO first_rss_items (guid, link, message_id)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (guid, link, message_id),
    )
    connection.commit()


@database_operation
def get_team_update_links(
    connection: psycopg.Connection[Any],
) -> set[str]:
    return {
        row["link"]
        for row in connection.execute("SELECT link FROM team_update_items")
    }


@database_operation
def save_team_update_items(
    connection: psycopg.Connection[Any],
    items: list[tuple[str, int, int | None]],
) -> None:
    if not items:
        return
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO team_update_items (link, update_number, message_id)
            VALUES (%s, %s, %s)
            ON CONFLICT (link) DO NOTHING
            """,
            items,
        )
    connection.commit()


async def initialize_database(database_url: str) -> Database:
    pool = ConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=4,
        timeout=15,
        kwargs={
            "row_factory": dict_row,
            "connect_timeout": 10,
            "options": "-c statement_timeout=10000",
        },
        open=False,
    )
    database = Database(pool)
    try:
        await database.open()
        await database.run(_initialize_schema)
    except Exception:
        await database.close()
        raise
    return database


def _start_embedded_postgres(
    data_directory: Path,
) -> pgembed.PostgresServer:
    data_directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        original_pg_ctl = pgembed_commands.pg_ctl
    except AttributeError as error:
        raise RuntimeError(
            "pgembed is missing pg_ctl.exe; reinstall pgembed in this Python environment"
        ) from error

    def pg_ctl_with_separate_log(
        arguments: list[str],
        **kwargs: Any,
    ) -> str:
        command_arguments = list(arguments)
        if "-l" in command_arguments:
            log_argument = command_arguments.index("-l") + 1
            if log_argument >= len(command_arguments):
                raise ValueError("pg_ctl -l requires a log file path")
            command_arguments[log_argument] = str(
                data_directory.parent / f"{data_directory.name}-pgembed-server.log"
            )
        command_kwargs = dict(kwargs)
        command_kwargs["timeout"] = PGEMBED_START_TIMEOUT_SECONDS
        return original_pg_ctl(command_arguments, **command_kwargs)

    # Keep pg_ctl's output separate from PostgreSQL's recovery log path.
    with PGEMBED_START_LOCK:
        pgembed_commands.pg_ctl = pg_ctl_with_separate_log
        try:
            server = pgembed.get_server(data_directory, cleanup_mode="stop")
        finally:
            pgembed_commands.pg_ctl = original_pg_ctl
    return server.__enter__()


async def initialize_embedded_database(
    data_directory: Path,
) -> tuple[Database, pgembed.PostgresServer]:
    server = await asyncio.to_thread(_start_embedded_postgres, data_directory)
    try:
        database = await initialize_database(server.get_uri())
    except BaseException:
        await asyncio.to_thread(server.__exit__, None, None, None)
        raise
    return database, server


async def close_embedded_postgres(server: pgembed.PostgresServer) -> None:
    # Exiting stop mode preserves the data directory; cleanup() deletes it.
    await asyncio.to_thread(server.__exit__, None, None, None)


@database_operation
def create_vote_poll(
    connection: psycopg.Connection[Any],
    guild_id: int,
    channel_id: int,
    creator_id: int,
    creator_name: str,
    creator_avatar_url: str,
    title: str,
    description: str,
    options_json: str,
    max_votes: int,
    deadline_at: str,
    created_at: str,
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO vote_polls (
            guild_id, channel_id, creator_id, creator_name, creator_avatar_url,
            title, description, options_json, max_votes, deadline_at, created_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            guild_id,
            channel_id,
            creator_id,
            creator_name,
            creator_avatar_url,
            title,
            description,
            options_json,
            max_votes,
            deadline_at,
            created_at,
        ),
    )
    connection.commit()
    return int(cursor.fetchone()["id"])


@database_operation
def set_vote_poll_webhook(
    connection: psycopg.Connection[Any],
    poll_id: int,
    webhook_id: int,
    webhook_token: str,
) -> None:
    connection.execute(
        """
        UPDATE vote_polls
        SET webhook_id = %s, webhook_token = %s
        WHERE id = %s
        """,
        (webhook_id, webhook_token, poll_id),
    )
    connection.commit()


@database_operation
def get_open_vote_polls(connection: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM vote_polls
            WHERE status IN ('open', 'closing')
            ORDER BY id
            """
        )
    )


@database_operation
def get_vote_poll(
    connection: psycopg.Connection[Any],
    poll_id: int,
) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM vote_polls WHERE id = %s",
        (poll_id,),
    ).fetchone()


@database_operation
def get_vote_poll_and_selection(
    connection: psycopg.Connection[Any],
    poll_id: int,
    voter_id: int,
) -> tuple[dict[str, Any] | None, list[int]]:
    rows = connection.execute(
        """
        SELECT poll.*, ballot.option_index
        FROM vote_polls AS poll
        LEFT JOIN vote_ballots AS ballot
            ON ballot.poll_id = poll.id AND ballot.voter_id = %s
        WHERE poll.id = %s
        ORDER BY ballot.option_index
        """,
        (voter_id, poll_id),
    ).fetchall()
    if not rows:
        return None, []

    poll = {
        key: value
        for key, value in rows[0].items()
        if key != "option_index"
    }
    selected_indices = [
        int(row["option_index"])
        for row in rows
        if row["option_index"] is not None
    ]
    return poll, selected_indices


@database_operation
def set_vote_poll_message(
    connection: psycopg.Connection[Any],
    poll_id: int,
    message_id: int,
) -> None:
    connection.execute(
        "UPDATE vote_polls SET message_id = %s WHERE id = %s",
        (message_id, poll_id),
    )
    connection.commit()


@database_operation
def delete_vote_poll(connection: psycopg.Connection[Any], poll_id: int) -> None:
    connection.execute("DELETE FROM vote_polls WHERE id = %s", (poll_id,))
    connection.commit()


@database_operation
def get_vote_selection(
    connection: psycopg.Connection[Any],
    poll_id: int,
    voter_id: int,
) -> list[int]:
    rows = connection.execute(
        """
        SELECT option_index FROM vote_ballots
        WHERE poll_id = %s AND voter_id = %s
        ORDER BY option_index
        """,
        (poll_id, voter_id),
    )
    return [int(row["option_index"]) for row in rows]


@database_operation
def replace_vote_selection(
    connection: psycopg.Connection[Any],
    poll_id: int,
    voter_id: int,
    option_indices: list[int],
) -> str:
    with connection.transaction():
        poll = connection.execute(
            "SELECT status, max_votes, options_json FROM vote_polls WHERE id = %s",
            (poll_id,),
        ).fetchone()
        if poll is None or poll["status"] != "open":
            return "closed"

        option_count = len(json.loads(poll["options_json"]))
        if (
            not option_indices
            or len(option_indices) > poll["max_votes"]
            or len(set(option_indices)) != len(option_indices)
            or any(index < 0 or index >= option_count for index in option_indices)
        ):
            return "invalid"

        connection.execute(
            "DELETE FROM vote_ballots WHERE poll_id = %s AND voter_id = %s",
            (poll_id, voter_id),
        )
        _executemany(
            connection,
            """
            INSERT INTO vote_ballots (poll_id, voter_id, option_index)
            VALUES (%s, %s, %s)
            """,
            (
                (poll_id, voter_id, option_index)
                for option_index in option_indices
            ),
        )
        return "saved"


@database_operation
def set_vote_result_message(
    connection: psycopg.Connection[Any],
    poll_id: int,
    result_message_id: int,
) -> None:
    connection.execute(
        "UPDATE vote_polls SET result_message_id = %s WHERE id = %s",
        (result_message_id, poll_id),
    )
    connection.commit()


@database_operation
def begin_vote_poll_close(
    connection: psycopg.Connection[Any],
    poll_id: int,
) -> dict[str, Any] | None:
    with connection.transaction():
        poll = connection.execute(
            "SELECT * FROM vote_polls WHERE id = %s",
            (poll_id,),
        ).fetchone()
        if poll is None or poll["status"] == "closed":
            return None
        connection.execute(
            "UPDATE vote_polls SET status = 'closing' WHERE id = %s",
            (poll_id,),
        )
    return poll


@database_operation
def get_vote_results(
    connection: psycopg.Connection[Any],
    poll_id: int,
) -> tuple[dict[int, int], int, int]:
    rows = connection.execute(
        """
        SELECT option_index, COUNT(*) AS vote_count
        FROM vote_ballots
        WHERE poll_id = %s
        GROUP BY option_index
        """,
        (poll_id,),
    )
    counts = {int(row["option_index"]): int(row["vote_count"]) for row in rows}
    totals = connection.execute(
        """
        SELECT COUNT(DISTINCT voter_id) AS voter_count, COUNT(*) AS ballot_count
        FROM vote_ballots WHERE poll_id = %s
        """,
        (poll_id,),
    ).fetchone()
    return counts, int(totals["voter_count"]), int(totals["ballot_count"])


@database_operation
def complete_vote_poll(
    connection: psycopg.Connection[Any],
    poll_id: int,
    result_message_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            """
            UPDATE vote_polls
            SET status = 'closed', result_message_id = %s, webhook_token = NULL
            WHERE id = %s
            """,
            (result_message_id, poll_id),
        )


@database_operation
def create_signup_event(
    connection: psycopg.Connection[Any],
    guild_id: int,
    channel_id: int,
    creator_id: int,
    creator_name: str,
    creator_avatar_url: str,
    title: str,
    description: str,
    deadline_at: str,
    capacity: int,
    role_ids_json: str,
    created_at: str,
) -> int:
    with connection.transaction():
        cursor = connection.execute(
            """
            INSERT INTO signup_events (
                guild_id, channel_id, creator_id, creator_name,
                creator_avatar_url, title, description, deadline_at,
                capacity, role_ids_json, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                guild_id,
                channel_id,
                creator_id,
                creator_name,
                creator_avatar_url,
                title,
                description,
                deadline_at,
                capacity,
                role_ids_json,
                created_at,
            ),
        )
        event_id = int(cursor.fetchone()["id"])
        connection.execute(
            """
            INSERT INTO signup_members (
                event_id, user_id, display_name, registered_at, eligible_at_cutoff, result
            )
            VALUES (%s, %s, %s, %s, 1, 'accepted')
            """,
            (event_id, creator_id, creator_name, created_at),
        )
    return event_id


@database_operation
def set_signup_event_webhook(
    connection: psycopg.Connection[Any],
    event_id: int,
    webhook_id: int,
    webhook_token: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET webhook_id = %s, webhook_token = %s WHERE id = %s",
            (webhook_id, webhook_token, event_id),
        )


@database_operation
def set_signup_event_message(
    connection: psycopg.Connection[Any],
    event_id: int,
    message_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET panel_message_id = %s WHERE id = %s",
            (message_id, event_id),
        )


@database_operation
def get_signup_event(
    connection: psycopg.Connection[Any],
    event_id: int,
) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM signup_events WHERE id = %s",
        (event_id,),
    ).fetchone()


@database_operation
def get_signup_event_by_message(
    connection: psycopg.Connection[Any],
    message_id: int,
) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM signup_events WHERE panel_message_id = %s",
        (message_id,),
    ).fetchone()


@database_operation
def get_open_signup_events(
    connection: psycopg.Connection[Any],
) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM signup_events
            WHERE status IN ('open', 'closing', 'selecting', 'announcing')
            ORDER BY id
            """
        )
    )


@database_operation
def delete_signup_event(connection: psycopg.Connection[Any], event_id: int) -> None:
    with connection.transaction():
        connection.execute("DELETE FROM signup_events WHERE id = %s", (event_id,))


@database_operation
def add_signup_member(
    connection: psycopg.Connection[Any],
    event_id: int,
    user_id: int,
    display_name: str,
    registered_at: str,
) -> bool:
    with connection.transaction():
        cursor = connection.execute(
            """
            INSERT INTO signup_members (
                event_id, user_id, display_name, registered_at
            )
            SELECT %s, %s, %s, %s
            WHERE EXISTS (
                SELECT 1 FROM signup_events
                WHERE id = %s AND status = 'open'
            )
            ON CONFLICT DO NOTHING
            """,
            (event_id, user_id, display_name, registered_at, event_id),
        )
    return cursor.rowcount > 0


@database_operation
def remove_signup_member(
    connection: psycopg.Connection[Any],
    event_id: int,
    user_id: int,
) -> bool:
    with connection.transaction():
        cursor = connection.execute(
            """
            DELETE FROM signup_members
            WHERE event_id = %s AND user_id = %s
                AND user_id != (
                    SELECT creator_id FROM signup_events WHERE id = %s
                )
                AND EXISTS (
                    SELECT 1 FROM signup_events
                    WHERE id = %s AND status = 'open'
                )
            """,
            (event_id, user_id, event_id, event_id),
        )
    return cursor.rowcount > 0


@database_operation
def update_signup_member_note(
    connection: psycopg.Connection[Any],
    event_id: int,
    user_id: int,
    note: str,
) -> bool:
    with connection.transaction():
        cursor = connection.execute(
            """
            UPDATE signup_members
            SET note = %s
            WHERE event_id = %s AND user_id = %s
                AND EXISTS (
                    SELECT 1 FROM signup_events
                    WHERE id = %s AND status = 'open'
                )
            """,
            (note, event_id, user_id, event_id),
        )
    return cursor.rowcount > 0


@database_operation
def get_signup_members(
    connection: psycopg.Connection[Any],
    event_id: int,
) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM signup_members
            WHERE event_id = %s
            ORDER BY registered_at, user_id
            """,
            (event_id,),
        )
    )


@database_operation
def reconcile_signup_members(
    connection: psycopg.Connection[Any],
    event_id: int,
    active_members: list[tuple[int, str, str]],
    creator_id: int,
) -> None:
    with connection.transaction():
        active_ids = {user_id for user_id, _, _ in active_members}
        active_ids.add(creator_id)
        existing_ids = {
            int(row["user_id"])
            for row in connection.execute(
                "SELECT user_id FROM signup_members WHERE event_id = %s",
                (event_id,),
            )
        }
        stale_ids = existing_ids - active_ids - {creator_id}
        _executemany(
            connection,
            "DELETE FROM signup_members WHERE event_id = %s AND user_id = %s",
            ((event_id, user_id) for user_id in stale_ids),
        )
        for user_id, display_name, registered_at in active_members:
            connection.execute(
                """
                INSERT INTO signup_members (
                    event_id, user_id, display_name, registered_at
                )
                VALUES (%s, %s, %s, %s)
                ON CONFLICT(event_id, user_id) DO UPDATE SET
                    display_name = excluded.display_name
                """,
                (event_id, user_id, display_name, registered_at),
            )


@database_operation
def set_signup_eligibility(
    connection: psycopg.Connection[Any],
    event_id: int,
    eligibility: dict[int, bool],
) -> None:
    with connection.transaction():
        _executemany(
            connection,
            """
            UPDATE signup_members SET eligible_at_cutoff = %s
            WHERE event_id = %s AND user_id = %s
            """,
            (
                (int(is_eligible), event_id, user_id)
                for user_id, is_eligible in eligibility.items()
            ),
        )


@database_operation
def begin_signup_selection(
    connection: psycopg.Connection[Any],
    event_id: int,
    deadline_at: str,
    creator_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            """
            UPDATE signup_events
            SET status = 'selecting', selection_deadline_at = %s,
                selected_user_ids_json = %s
            WHERE id = %s AND status IN ('open', 'closing')
            """,
            (deadline_at, json.dumps([creator_id]), event_id),
        )
        connection.execute(
            """
            UPDATE signup_members
            SET result = CASE
                WHEN user_id = (
                    SELECT creator_id FROM signup_events WHERE id = %s
                ) THEN 'accepted'
                WHEN eligible_at_cutoff = 1 THEN 'waitlist'
                ELSE 'ineligible'
            END
            WHERE event_id = %s
            """,
            (event_id, event_id),
        )


@database_operation
def set_signup_selection_message(
    connection: psycopg.Connection[Any],
    event_id: int,
    channel_id: int,
    message_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            """
            UPDATE signup_events
            SET selection_channel_id = %s, selection_message_id = %s
            WHERE id = %s
            """,
            (channel_id, message_id, event_id),
        )


@database_operation
def set_signup_selected_user_ids(
    connection: psycopg.Connection[Any],
    event_id: int,
    user_ids_json: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET selected_user_ids_json = %s WHERE id = %s",
            (user_ids_json, event_id),
        )


@database_operation
def finalize_signup_event(
    connection: psycopg.Connection[Any],
    event_id: int,
    accepted_user_ids: list[int],
    announcement_message_ids_json: str = "[]",
) -> bool:
    accepted_ids = set(accepted_user_ids)
    with connection.transaction():
        cursor = connection.execute(
            """
            UPDATE signup_events
            SET status = 'announcing',
                selected_user_ids_json = %s,
                announcement_message_ids_json = %s
            WHERE id = %s AND status IN ('closing', 'selecting')
            """,
            (
                json.dumps(sorted(accepted_ids)),
                announcement_message_ids_json,
                event_id,
            ),
        )
        if cursor.rowcount == 0:
            return False

        rows = connection.execute(
            "SELECT user_id, eligible_at_cutoff FROM signup_members WHERE event_id = %s",
            (event_id,),
        ).fetchall()
        _executemany(
            connection,
            """
            UPDATE signup_members
            SET result = %s
            WHERE event_id = %s AND user_id = %s
            """,
            (
                (
                    "accepted"
                    if int(row["user_id"]) in accepted_ids
                    else "waitlist"
                    if row["eligible_at_cutoff"] == 1
                    else "ineligible",
                    event_id,
                    int(row["user_id"]),
                )
                for row in rows
            ),
        )
    return True


@database_operation
def set_signup_announcement_message_ids(
    connection: psycopg.Connection[Any],
    event_id: int,
    message_ids_json: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET announcement_message_ids_json = %s WHERE id = %s",
            (message_ids_json, event_id),
        )


@database_operation
def set_signup_organizer_notice_message_id(
    connection: psycopg.Connection[Any],
    event_id: int,
    message_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET organizer_notice_message_id = %s WHERE id = %s",
            (message_id, event_id),
        )


@database_operation
def set_signup_event_status(
    connection: psycopg.Connection[Any],
    event_id: int,
    status: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE signup_events SET status = %s WHERE id = %s",
            (status, event_id),
        )


@database_operation
def complete_signup_event(connection: psycopg.Connection[Any], event_id: int) -> None:
    with connection.transaction():
        connection.execute(
            """
            UPDATE signup_events
            SET status = 'closed', webhook_token = NULL
            WHERE id = %s
            """,
            (event_id,),
        )


@database_operation
def create_order_event(
    connection: psycopg.Connection[Any],
    guild_id: int,
    channel_id: int,
    creator_id: int,
    creator_name: str,
    creator_avatar_url: str,
    title: str,
    description: str,
    attachment_url: str,
    deadline_at: str,
    created_at: str,
) -> int:
    with connection.transaction():
        cursor = connection.execute(
            """
            INSERT INTO order_events (
                guild_id, channel_id, creator_id, creator_name,
                creator_avatar_url, title, description, attachment_url,
                deadline_at, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                guild_id,
                channel_id,
                creator_id,
                creator_name,
                creator_avatar_url,
                title,
                description,
                attachment_url,
                deadline_at,
                created_at,
            ),
        )
        event_id = int(cursor.fetchone()["id"])
        connection.execute(
            """
            INSERT INTO order_participants (
                event_id, user_id, display_name, items, updated_at
            )
            VALUES (%s, %s, %s, '', %s)
            """,
            (event_id, creator_id, creator_name, created_at),
        )
    return event_id


@database_operation
def set_order_event_webhook(
    connection: psycopg.Connection[Any],
    event_id: int,
    webhook_id: int,
    webhook_token: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE order_events SET webhook_id = %s, webhook_token = %s WHERE id = %s",
            (webhook_id, webhook_token, event_id),
        )


@database_operation
def set_order_event_message(
    connection: psycopg.Connection[Any],
    event_id: int,
    message_id: int,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE order_events SET panel_message_id = %s WHERE id = %s",
            (message_id, event_id),
        )


@database_operation
def get_order_event(
    connection: psycopg.Connection[Any],
    event_id: int,
) -> dict[str, Any] | None:
    return connection.execute(
        "SELECT * FROM order_events WHERE id = %s",
        (event_id,),
    ).fetchone()


@database_operation
def get_open_order_events(connection: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM order_events
            WHERE status IN ('open', 'announcing')
            ORDER BY id
            """
        )
    )


@database_operation
def delete_order_event(connection: psycopg.Connection[Any], event_id: int) -> None:
    with connection.transaction():
        connection.execute("DELETE FROM order_events WHERE id = %s", (event_id,))


@database_operation
def save_order_items(
    connection: psycopg.Connection[Any],
    event_id: int,
    user_id: int,
    display_name: str,
    items: str,
    updated_at: str,
) -> bool:
    with connection.transaction():
        if not items:
            connection.execute(
                """
                DELETE FROM order_participants
                WHERE event_id = %s AND user_id = %s
                    AND EXISTS (
                        SELECT 1 FROM order_events
                        WHERE id = %s AND status = 'open'
                    )
                """,
                (event_id, user_id, event_id),
            )
            event = connection.execute(
                "SELECT status FROM order_events WHERE id = %s",
                (event_id,),
            ).fetchone()
            return event is not None and event["status"] == "open"

        cursor = connection.execute(
            """
            INSERT INTO order_participants (
                event_id, user_id, display_name, items, updated_at
            )
            SELECT %s, %s, %s, %s, %s
            WHERE EXISTS (
                SELECT 1 FROM order_events
                WHERE id = %s AND status = 'open'
            )
            ON CONFLICT(event_id, user_id) DO UPDATE SET
                display_name = excluded.display_name,
                items = excluded.items,
                updated_at = excluded.updated_at
            """,
            (event_id, user_id, display_name, items, updated_at, event_id),
        )
    return cursor.rowcount > 0


@database_operation
def get_order_participants(
    connection: psycopg.Connection[Any],
    event_id: int,
) -> list[dict[str, Any]]:
    return list(
        connection.execute(
            """
            SELECT * FROM order_participants
            WHERE event_id = %s
            ORDER BY updated_at, user_id
            """,
            (event_id,),
        )
    )


@database_operation
def set_order_event_status(
    connection: psycopg.Connection[Any],
    event_id: int,
    status: str,
    expected_status: str | None = None,
) -> bool:
    with connection.transaction():
        if expected_status is None:
            cursor = connection.execute(
                "UPDATE order_events SET status = %s WHERE id = %s",
                (status, event_id),
            )
        else:
            cursor = connection.execute(
                "UPDATE order_events SET status = %s WHERE id = %s AND status = %s",
                (status, event_id, expected_status),
            )
    return cursor.rowcount > 0


@database_operation
def set_order_announcement_message_ids(
    connection: psycopg.Connection[Any],
    event_id: int,
    message_ids_json: str,
) -> None:
    with connection.transaction():
        connection.execute(
            "UPDATE order_events SET announcement_message_ids_json = %s WHERE id = %s",
            (message_ids_json, event_id),
        )


@database_operation
def complete_order_event(connection: psycopg.Connection[Any], event_id: int) -> None:
    with connection.transaction():
        connection.execute(
            """
            UPDATE order_events
            SET status = 'closed', webhook_token = NULL
            WHERE id = %s
            """,
            (event_id,),
        )


@database_operation
def load_channel_owners(
    connection: psycopg.Connection[Any],
    feature: str,
) -> dict[int, int]:
    rows = connection.execute(
        "SELECT channel_id, owner_id FROM channel_owners WHERE feature = %s",
        (feature,),
    )
    return {int(row["channel_id"]): int(row["owner_id"]) for row in rows}


@database_operation
def load_all_channel_owners(connection: psycopg.Connection[Any]) -> dict[int, int]:
    rows = connection.execute(
        "SELECT channel_id, owner_id FROM channel_owners"
    )
    return {int(row["channel_id"]): int(row["owner_id"]) for row in rows}


@database_operation
def save_channel_owners(
    connection: psycopg.Connection[Any],
    feature: str,
    owners: dict[int, int],
) -> None:
    with connection.transaction():
        connection.execute(
            "DELETE FROM channel_owners WHERE feature = %s",
            (feature,),
        )
        _executemany(
            connection,
            """
            INSERT INTO channel_owners (feature, channel_id, owner_id)
            VALUES (%s, %s, %s)
            """,
            (
                (feature, channel_id, owner_id)
                for channel_id, owner_id in owners.items()
            ),
        )


@database_operation
def consume_command_rate_limit(
    connection: psycopg.Connection[Any],
    user_id: int,
    bucket: str,
) -> tuple[bool, float]:
    if bucket == "commands":
        allowed = connection.execute(
            """
            INSERT INTO command_rate_limits (
                user_id, bucket, last_request_at, previous_request_at
            )
            VALUES (%s, %s, clock_timestamp(), NULL)
            ON CONFLICT (user_id, bucket) DO UPDATE
            SET previous_request_at = command_rate_limits.last_request_at,
                last_request_at = clock_timestamp()
            WHERE command_rate_limits.previous_request_at IS NULL
                OR command_rate_limits.previous_request_at
                    <= clock_timestamp() - INTERVAL '1 second'
            RETURNING user_id
            """,
            (user_id, bucket),
        ).fetchone()
        if allowed is not None:
            return True, 0.0
        retry_after = connection.execute(
            """
            SELECT GREATEST(
                0,
                EXTRACT(
                    EPOCH FROM (
                        previous_request_at + INTERVAL '1 second'
                        - clock_timestamp()
                    )
                )
            ) AS retry_after
            FROM command_rate_limits
            WHERE user_id = %s AND bucket = %s
            """,
            (user_id, bucket),
        ).fetchone()
    elif bucket == "create":
        allowed = connection.execute(
            """
            INSERT INTO command_rate_limits (
                user_id, bucket, last_request_at, previous_request_at
            )
            VALUES (%s, %s, clock_timestamp(), NULL)
            ON CONFLICT (user_id, bucket) DO UPDATE
            SET previous_request_at = command_rate_limits.last_request_at,
                last_request_at = clock_timestamp()
            WHERE command_rate_limits.last_request_at
                <= clock_timestamp() - INTERVAL '30 minutes'
            RETURNING user_id
            """,
            (user_id, bucket),
        ).fetchone()
        if allowed is not None:
            return True, 0.0
        retry_after = connection.execute(
            """
            SELECT GREATEST(
                0,
                EXTRACT(
                    EPOCH FROM (
                        last_request_at + INTERVAL '30 minutes'
                        - clock_timestamp()
                    )
                )
            ) AS retry_after
            FROM command_rate_limits
            WHERE user_id = %s AND bucket = %s
            """,
            (user_id, bucket),
        ).fetchone()
    else:
        raise ValueError(f"Unknown command rate-limit bucket: {bucket}")

    return False, float(retry_after["retry_after"])


@database_operation
def cleanup_command_rate_limits(connection: psycopg.Connection[Any]) -> None:
    connection.execute(
        """
        DELETE FROM command_rate_limits
        WHERE last_request_at < clock_timestamp() - INTERVAL '1 day'
        """
    )
