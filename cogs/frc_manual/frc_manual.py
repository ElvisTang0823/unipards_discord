from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
import psycopg
from discord.ext import commands, tasks
from pypdf import PdfReader

from database import (
    activate_frc_manual_sources,
    get_frc_manual_document,
    get_frc_manual_chunks,
    get_frc_manual_embedding_status,
    record_frc_manual_ingestion,
    replace_frc_manual_chunks,
    save_frc_manual_embeddings,
    upsert_frc_manual_document,
)
from cogs._config import get_frc_ask_config
from cogs.frc_manual.gemini import (
    GeminiError,
    embed_texts_with_fallback,
)

SEASON_MATERIALS_URL = (
    "https://www.firstinspires.org/resources/library/frc/season-materials"
)
MAX_PAGE_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 25 * 1024 * 1024
MAX_CHUNK_BYTES = 12_000
MAX_STRUCTURED_CHUNK_CHARS = 1_000
STRUCTURED_CHUNK_OVERLAP = 120
POLL_INTERVAL_HOURS = 24
ALLOWED_PDF_HOSTS = {
    "firstinspires.org",
    "www.firstinspires.org",
    "firstfrc.blob.core.windows.net",
}
GAME_MANUAL_LABEL = re.compile(r"\bgame\s*manual\b", re.IGNORECASE)
TEAM_UPDATE_LABEL = re.compile(r"\bteam\s*updates?\b", re.IGNORECASE)
COMBINED_LABEL = re.compile(r"\bcombined\b", re.IGNORECASE)
SEASON_PATTERN = re.compile(r"(20[0-9]{2})")
SECTION_PATTERN = re.compile(
    r"(?m)^\s*(?:chapter\s*)?([0-9]+(?:\.[0-9]+)*\s+[^\n]{2,80}|"
    r"[A-Z][A-Z\s]{2,60})\s*$",
    re.IGNORECASE,
)
RULE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])([RCI]\d{1,4})(?![A-Za-z0-9])",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ManualLink:
    season: int
    url: str
    fetched_at: str


class ManualLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.entries: dict[str, tuple[int, str]] = {}
        self.team_update_entries: dict[str, tuple[int, str]] = {}
        self._anchor_href: str | None = None
        self._anchor_text: list[str] | None = None

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag.casefold() != "a" or self._anchor_text is not None:
            return
        href = dict(attrs).get("href")
        if href:
            self._anchor_href = href
            self._anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._anchor_text is not None:
            self._anchor_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() != "a" or self._anchor_text is None:
            return

        label = " ".join(" ".join(self._anchor_text).split())
        if (GAME_MANUAL_LABEL.search(label) or TEAM_UPDATE_LABEL.search(label)) and self._anchor_href:
            link = urljoin(SEASON_MATERIALS_URL, self._anchor_href)
            parsed = urlsplit(link)
            if (
                parsed.scheme == "https"
                and parsed.hostname
                and is_allowed_manual_host(parsed.hostname)
                and parsed.path.casefold().endswith(".pdf")
            ):
                season_match = SEASON_PATTERN.search(
                    f"{label} {link}"
                )
                if season_match:
                    season = int(season_match.group(1))
                    if (
                        TEAM_UPDATE_LABEL.search(label)
                        and COMBINED_LABEL.search(label)
                    ):
                        self.team_update_entries.setdefault(link, (season, link))
                    elif is_base_game_manual_url(link):
                        self.entries.setdefault(link, (season, link))

        self._anchor_href = None
        self._anchor_text = None


def is_allowed_manual_host(hostname: str) -> bool:
    hostname = hostname.casefold()
    if hostname in ALLOWED_PDF_HOSTS:
        return True
    return hostname.endswith(".firstinspires.org")


def is_base_game_manual_url(url: str) -> bool:
    parsed = urlsplit(url)
    path = parsed.path.casefold()
    filename = path.rsplit("/", 1)[-1]
    if (
        "translation" in path
        or "teamupdate" in path
        or "-tu" in filename
        or "update" in filename
    ):
        return False
    return (
        "gamemanual" in filename
        or "game-manual" in filename
        or "manual" in filename
    )


def parse_team_update_links(page: str) -> list[ManualLink]:
    parser = ManualLinkParser()
    parser.feed(page)
    parser.close()
    return [
        ManualLink(
            season=season,
            url=url,
            fetched_at=datetime.now(timezone.utc).isoformat(),
        )
        for url, (season, _) in sorted(
            parser.team_update_entries.items(),
            key=lambda item: (item[1][0], item[0]),
        )
    ]


def parse_manual_link(page: str) -> ManualLink | None:
    parser = ManualLinkParser()
    parser.feed(page)
    parser.close()
    if not parser.entries:
        return None

    season, url = max(
        parser.entries.values(),
        key=lambda entry: (entry[0], entry[1]),
    )
    return ManualLink(
        season=season,
        url=url,
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )


def normalize_pdf_text(text: str) -> str:
    lines = [
        " ".join(line.split())
        for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    ]
    return "\n".join(line for line in lines if line)


def remove_pdf_repeated_headers(page_texts: list[str]) -> list[str]:
    if not page_texts:
        return []
    first_lines = [
        normalize_pdf_text(text).split("\n")[:2]
        for text in page_texts
    ]
    last_lines = [
        normalize_pdf_text(text).split("\n")[-2:]
        for text in page_texts
    ]
    common_first = set(first_lines[0]) if first_lines else set()
    for lines in first_lines[1:]:
        common_first.intersection_update(lines)
    common_last = set(last_lines[0]) if last_lines else set()
    for lines in last_lines[1:]:
        common_last.intersection_update(lines)
    repeated = {line for line in common_first | common_last if len(line) > 2}

    cleaned: list[str] = []
    for text in page_texts:
        normalized = normalize_pdf_text(text)
        retained = [
            line
            for line in normalized.split("\n")
            if line not in repeated
        ]
        cleaned.append("\n".join(retained))
    return cleaned


def extract_manual_chunks(
    pdf_bytes: bytes,
    season: int,
    *,
    doc_type: str = "manual",
    title: str = "FRC Game Manual",
) -> list[tuple[str, str, str, str | None, int, str, str, int]]:
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("Downloaded content does not contain a PDF header")

    reader = PdfReader(BytesIO(pdf_bytes))
    page_texts = [
        page.extract_text() or ""
        for page in reader.pages
    ]
    page_texts = remove_pdf_repeated_headers(page_texts)

    def split_with_overlap(text: str) -> list[str]:
        if len(text) <= MAX_STRUCTURED_CHUNK_CHARS:
            return [text]
        pieces: list[str] = []
        start = 0
        while start < len(text):
            end = min(start + MAX_STRUCTURED_CHUNK_CHARS, len(text))
            piece = text[start:end].strip()
            if piece:
                pieces.append(piece)
            if end >= len(text):
                break
            start = max(0, end - STRUCTURED_CHUNK_OVERLAP)
        return pieces

    chunks: list[
        tuple[str, str, str, str | None, int, str, str, int]
    ] = []
    sort_index = 0
    current_section = ""
    current_parent_sections: list[str] = []
    for page_number, text in enumerate(page_texts, start=1):
        lines = normalize_pdf_text(text).split("\n")
        blocks: list[str] = []
        block_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if block_lines:
                    blocks.append("\n".join(block_lines))
                    block_lines = []
                continue
            block_lines.append(stripped)
        if block_lines:
            blocks.append("\n".join(block_lines))

        for block in blocks:
            lines = block.split("\n")
            heading_lines = [
                line for line in lines[:3]
                if len(line) <= 100
                and (
                    SECTION_PATTERN.fullmatch(line)
                    or re.search(r"^(?:section|chapter|[ivx]+)[ .]", line, re.IGNORECASE)
                )
            ]
            if heading_lines:
                heading = heading_lines[0].strip()
                current_section = heading
                if heading not in current_parent_sections:
                    current_parent_sections.append(heading)
                    current_parent_sections = current_parent_sections[-3:]

            normalized = normalize_pdf_text(block)
            if not normalized:
                continue
            rules = RULE_PATTERN.findall(normalized)
            rule_number = rules[0].upper() if rules else None
            section_path = " > ".join(
                [title, str(season)]
                + current_parent_sections
                + ([rule_number] if rule_number else [])
            )

            for raw_piece in split_with_overlap(normalized):
                raw = f"[{section_path} | page {page_number}]\n{raw_piece}"
                chunks.append(
                    (
                        current_section,
                        section_path,
                        doc_type,
                        rule_number,
                        page_number,
                        raw,
                        normalize_pdf_text(raw).casefold(),
                        sort_index,
                    )
                )
                sort_index += 1

    if not chunks:
        raise ValueError("PDF contained no extractable manual text")
    return chunks


def sanitize_ingestion_error(error: BaseException) -> tuple[str, str]:
    error_type = type(error).__name__
    message = str(error).strip()
    if not message:
        message = "Crawler failed"
    message = re.sub(r"[A-Za-z]:[/\\\\][^\s]+", "[path]", message)
    message = re.sub(
        r"(?i)(api[_ -]?key|token|authorization)\s*[:=]\s*[^\s]+",
        r"\1=[redacted]",
        message,
    )
    message = re.sub(r"\s+", " ", message)
    return error_type, message[:500]


async def read_limited_response(
    response: aiohttp.ClientResponse,
    max_bytes: int,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Response exceeds the {max_bytes}-byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


class FRCManualCrawler(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._checking = False

    async def cog_load(self) -> None:
        self.check_manual.start()

    def cog_unload(self) -> None:
        self.check_manual.cancel()

    @tasks.loop(hours=POLL_INTERVAL_HOURS)
    async def check_manual(self) -> None:
        if self._checking:
            return
        self._checking = True
        logger.info("Starting FRC Game Manual indexing")
        started_at = datetime.now(timezone.utc).isoformat()
        try:
            manual = await self.fetch_manual_link()
            if manual is None:
                raise ValueError("No official FRC Game Manual PDF was found")

            if self.bot.database is None:
                raise RuntimeError("PostgreSQL database is unavailable")

            team_updates = await self.fetch_team_update_links()
            team_updates = [
                team_update
                for team_update in team_updates
                if team_update.season == manual.season
            ]
            logger.info(
                "Discovered %s FRC Team Update PDF(s)",
                len(team_updates),
            )
            if len(team_updates) != 1:
                raise ValueError(
                    "Expected exactly one current-season combined "
                    "FRC Team Update PDF"
                )
            sources = [
                (team_update, "FRC Team Update")
                for team_update in team_updates
            ] + [(manual, "FRC Game Manual")]

            total_chunks = 0
            for source, title in sources:
                pdf_bytes = await self.download_manual_pdf(source.url)
                sha256 = hashlib.sha256(pdf_bytes).hexdigest()
                existing = await get_frc_manual_document(
                    self.bot.database,
                    source.season,
                    sha256,
                )
                if existing is not None:
                    existing_chunks = await get_frc_manual_chunks(
                        self.bot.database,
                        int(existing["id"]),
                    )
                    needs_structured_rebuild = (
                        not existing_chunks
                        or any(
                            not chunk.get("section_path")
                            or not chunk.get("doc_type")
                            for chunk in existing_chunks
                        )
                    )
                    if needs_structured_rebuild:
                        existing = None
                if existing is not None:
                    await upsert_frc_manual_document(
                        self.bot.database,
                        source.season,
                        source.url,
                        sha256,
                        title,
                        len(pdf_bytes),
                        enabled=True,
                        last_error="",
                    )
                    try:
                        config = get_frc_ask_config()
                    except RuntimeError as error:
                        logger.warning(
                            "Unable to read FRC embedding configuration: %s",
                            type(error).__name__,
                        )
                        config = None
                    if config is not None and config.embedding_enabled:
                        try:
                            chunks = await get_frc_manual_chunks(
                                self.bot.database,
                                int(existing["id"]),
                            )
                            if chunks:
                                embedding_model, embedding_count = (
                                    await get_frc_manual_embedding_status(
                                        self.bot.database,
                                        int(existing["id"]),
                                    )
                                )
                                if (
                                    embedding_count == len(chunks)
                                    and embedding_model
                                    in config.embedding_models
                                ):
                                    logger.info(
                                        "Existing FRC embeddings are current "
                                        "for %s %s: %s chunks using %s",
                                        title,
                                        source.season,
                                        embedding_count,
                                        embedding_model,
                                    )
                                else:
                                    vectors, used_embedding_model = await embed_texts_with_fallback(
                                        [
                                            str(chunk["raw_text"])
                                            for chunk in chunks
                                        ],
                                        models=config.embedding_models,
                                        timeout_seconds=float(
                                            config.timeout_seconds
                                        ),
                                        task="document",
                                    )
                                    embedding_pairs = [
                                        (int(chunk["sort_index"]), vector)
                                        for chunk, vector in zip(chunks, vectors)
                                    ]
                                    await save_frc_manual_embeddings(
                                        self.bot.database,
                                        int(existing["id"]),
                                        used_embedding_model,
                                        embedding_pairs,
                                    )
                                    logger.info(
                                        "Backfilled FRC embeddings for %s %s: "
                                        "%s chunks using %s",
                                        title,
                                        source.season,
                                        len(embedding_pairs),
                                        used_embedding_model,
                                    )
                        except (
                            GeminiError,
                            aiohttp.ClientError,
                            asyncio.TimeoutError,
                        ) as embedding_error:
                            logger.warning(
                                "Unable to backfill FRC chunk embeddings: %s",
                                (
                                    str(embedding_error)
                                    if isinstance(embedding_error, GeminiError)
                                    else type(embedding_error).__name__
                                ),
                            )
                    await record_frc_manual_ingestion(
                        self.bot.database,
                        source.season,
                        source.url,
                        started_at,
                        "unchanged",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                        sha256=sha256,
                    )
                    logger.info("%s %s is unchanged", title, source.season)
                    continue

                document_id = await upsert_frc_manual_document(
                    self.bot.database,
                    source.season,
                    source.url,
                    sha256,
                    title,
                    len(pdf_bytes),
                    enabled=False,
                    last_error="",
                )
                chunks = await asyncio.to_thread(
                    extract_manual_chunks,
                    pdf_bytes,
                    source.season,
                    doc_type=(
                        "team_update"
                        if title == "FRC Team Update"
                        else "manual"
                    ),
                    title=title,
                )
                added_chunks, previous_count = await replace_frc_manual_chunks(
                    self.bot.database,
                    document_id,
                    source.season,
                    chunks,
                )
                try:
                    config = get_frc_ask_config()
                except RuntimeError as error:
                    logger.warning(
                        "Unable to read FRC embedding configuration: %s",
                        type(error).__name__,
                    )
                    config = None
                if config is not None and config.embedding_enabled:
                    try:
                        vectors, used_embedding_model = await embed_texts_with_fallback(
                            [
                                chunk[5]
                                for chunk in chunks
                            ],
                            models=config.embedding_models,
                            timeout_seconds=float(config.timeout_seconds),
                            task="document",
                        )
                        embedding_pairs = [
                            (int(chunk[7]), vector)
                            for chunk, vector in zip(chunks, vectors)
                        ]
                        await save_frc_manual_embeddings(
                            self.bot.database,
                            document_id,
                            used_embedding_model,
                            embedding_pairs,
                        )
                        logger.info(
                            "Generated FRC embeddings for %s %s: "
                            "%s chunks using %s",
                            title,
                            source.season,
                            len(embedding_pairs),
                            used_embedding_model,
                        )
                    except (
                        GeminiError,
                        aiohttp.ClientError,
                        asyncio.TimeoutError,
                    ):
                        logger.exception(
                            "Unable to generate FRC chunk embeddings"
                        )
                await record_frc_manual_ingestion(
                    self.bot.database,
                    source.season,
                    source.url,
                    started_at,
                    "success",
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    sha256=sha256,
                    added_chunks=added_chunks,
                    deleted_chunks=previous_count,
                )
                total_chunks += added_chunks
                logger.info(
                    "Indexed %s %s: %s chunks",
                    title,
                    source.season,
                    added_chunks,
                )
            await activate_frc_manual_sources(
                self.bot.database,
                manual.season,
                [source.url for source, _ in sources],
            )
            logger.info(
                "Activated only the Game Manual and combined Team Update "
                "for season %s",
                manual.season,
            )
            logger.info(
                "FRC source indexing complete: %s chunks from %s sources",
                total_chunks,
                len(sources),
            )
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            psycopg.Error,
            RuntimeError,
            ValueError,
        ) as error:
            error_type, error_summary = sanitize_ingestion_error(error)
            logger.exception("FRC Game Manual ingestion failed")
            if self.bot.database is not None:
                try:
                    await record_frc_manual_ingestion(
                        self.bot.database,
                        0,
                        SEASON_MATERIALS_URL,
                        started_at,
                        "failed",
                        finished_at=datetime.now(timezone.utc).isoformat(),
                        error_type=error_type,
                        error_summary=error_summary,
                    )
                except (psycopg.Error, RuntimeError):
                    logger.exception(
                        "Unable to persist FRC manual ingestion failure"
                    )
        finally:
            self._checking = False

    @check_manual.before_loop
    async def before_check_manual(self) -> None:
        await self.bot.wait_until_ready()

    @staticmethod
    async def fetch_manual_link() -> ManualLink | None:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                SEASON_MATERIALS_URL,
                headers={"User-Agent": "Unipards Discord FRC Manual monitor"},
            ) as response:
                response.raise_for_status()
                page_bytes = await read_limited_response(
                    response,
                    MAX_PAGE_BYTES,
                )
        page = page_bytes.decode("utf-8", errors="replace")
        return parse_manual_link(page)

    @staticmethod
    async def fetch_team_update_links() -> list[ManualLink]:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                SEASON_MATERIALS_URL,
                headers={"User-Agent": "Unipards Discord FRC Manual monitor"},
            ) as response:
                response.raise_for_status()
                page_bytes = await read_limited_response(
                    response,
                    MAX_PAGE_BYTES,
                )
        page = page_bytes.decode("utf-8", errors="replace")
        return parse_team_update_links(page)

    @staticmethod
    async def download_manual_pdf(url: str) -> bytes:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or not is_allowed_manual_host(parsed.hostname)
        ):
            raise ValueError("Rejected a non-official FRC Manual PDF URL")

        timeout = aiohttp.ClientTimeout(
            total=60,
            sock_connect=10,
            sock_read=30,
        )
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                url,
                headers={"User-Agent": "Unipards Discord FRC Manual monitor"},
                allow_redirects=True,
                max_redirects=3,
            ) as response:
                response.raise_for_status()
                content_type = response.headers.get(
                    "Content-Type",
                    "",
                ).casefold()
                pdf = await read_limited_response(
                    response,
                    MAX_PDF_BYTES,
                )

        if not pdf.startswith(b"%PDF"):
            raise ValueError("Downloaded content does not contain a PDF header")
        if content_type and "pdf" not in content_type:
            raise ValueError("Downloaded response is not a PDF content type")
        return pdf


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FRCManualCrawler(bot))
