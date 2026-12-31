from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

import discord
import aiohttp
import psycopg
from discord import app_commands
from discord.ext import commands

from cogs._config import get_frc_ask_config, required_snowflake
from cogs.frc_manual.discord_reply import (
    FRC_FIXED_REPLIES,
    format_frc_ask_reply,
    split_discord_reply,
)
from cogs.frc_manual.gemini import (
    GeminiError,
    GeminiClient,
    embed_text_batch_with_fallback,
    build_gemini_prompt,
)
from cogs.frc_manual.retrieval import (
    InvalidFRCQuestion,
    build_frc_context,
    build_frc_search_keywords,
    extract_question_rule_numbers,
    extract_question_team_update_numbers,
    merge_frc_search_results,
    normalize_frc_question,
)
from database import (
    DatabaseBusyError,
    complete_frc_ask_usage,
    consume_frc_ask_quota,
    frc_question_hash,
    get_frc_ask_cache,
    get_latest_enabled_frc_season,
    get_frc_manual_chunks_for_summaries,
    save_frc_ask_cache,
    search_frc_manual_chunks,
    search_semantic_frc_manual_chunks,
    search_semantic_frc_manual_section_summaries,
)

logger = logging.getLogger(__name__)
NO_EVIDENCE_REPLY = FRC_FIXED_REPLIES.no_evidence
FRC_ASK_CACHE_VERSION = "section-summary-context-v4"


def _gemini_error_reply(error: GeminiError) -> str:
    error_message = str(error).casefold()
    if "429" in error_message:
        return FRC_FIXED_REPLIES.gemini_rate_limited
    if "401" in error_message or "403" in error_message:
        return FRC_FIXED_REPLIES.gemini_auth
    if "逾時" in error_message or "timeout" in error_message:
        return FRC_FIXED_REPLIES.gemini_timeout
    return FRC_FIXED_REPLIES.gemini_unavailable


class FRCAsk(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._gemini_semaphore = asyncio.Semaphore(4)
        self._active_tasks: set[asyncio.Task[object]] = set()
        try:
            self.update_owner_id = required_snowflake("UPDATE_OWNER_ID")
        except RuntimeError:
            self.update_owner_id = None

    def cog_unload(self) -> None:
        for task in tuple(self._active_tasks):
            task.cancel()
        self._active_tasks.clear()

    @app_commands.command(
        name="ask",
        description=(
            "查詢最新賽季 FRC 官方 Game Manual 與 Team Update 合併檔，"
            "並提供具規則來源的回答。"
        ),
    )
    @app_commands.describe(question="要查詢的 FRC 官方規則問題")
    async def ask(
        self,
        interaction: discord.Interaction,
        question: str,
    ) -> None:
        await interaction.response.defer(thinking=True)

        try:
            normalized_question = normalize_frc_question(question)
        except InvalidFRCQuestion as error:
            await interaction.followup.send(
                str(error),
                ephemeral=True,
            )
            return

        if self.bot.database is None:
            await interaction.followup.send(
                "目前無法使用規則資料庫，請稍後再試。",
                ephemeral=True,
            )
            return

        try:
            config = get_frc_ask_config()
        except RuntimeError as error:
            logger.exception("Invalid FRC /ask GAS configuration")
            await interaction.followup.send(
                str(error),
                ephemeral=True,
            )
            return

        if not config.enabled:
            await interaction.followup.send(
                "FRC `/ask` 功能目前未啟用。",
                ephemeral=True,
            )
            return

        try:
            season = await get_latest_enabled_frc_season(self.bot.database)
            if season is None:
                await interaction.followup.send(
                    FRC_FIXED_REPLIES.document_not_indexed,
                    ephemeral=True,
                )
                return

            question_hash = frc_question_hash(
                f"{FRC_ASK_CACHE_VERSION}:{normalized_question}"
            )
            cached = await get_frc_ask_cache(
                self.bot.database,
                question_hash,
                season,
            )
            if cached is not None:
                reply = format_frc_ask_reply(
                    interaction.user.mention,
                    question,
                    str(cached["answer_text"]),
                )
                for part in split_discord_reply(reply):
                    await interaction.followup.send(
                        part,
                        allowed_mentions=discord.AllowedMentions(
                            users=[interaction.user],
                            roles=False,
                            everyone=False,
                            replied_user=False,
                        ),
                        ephemeral=True,
                    )
                return

            rule_numbers = extract_question_rule_numbers(normalized_question)
            team_update_numbers = extract_question_team_update_numbers(
                normalized_question
            )
            keywords = build_frc_search_keywords(normalized_question)
            rows = await search_frc_manual_chunks(
                self.bot.database,
                season,
                rule_numbers,
                keywords,
                config.max_context_chunks,
                team_update_numbers=team_update_numbers,
            )
            keyword_hit_count = len(rows)
            semantic_rows: list[dict[str, object]] = []
            summary_rows: list[dict[str, object]] = []
            summary_chunk_rows: list[dict[str, object]] = []
            used_embedding_model = (
                "team-update-number-filter"
                if team_update_numbers
                else "disabled"
            )
            if config.embedding_enabled and not team_update_numbers:
                try:
                    query_vectors, used_embedding_model = await embed_text_batch_with_fallback(
                        [normalized_question],
                        models=config.embedding_models,
                        timeout_seconds=float(
                            config.timeout_seconds
                        ),
                        task="query",
                    )
                    semantic_rows = await search_semantic_frc_manual_chunks(
                        self.bot.database,
                        season,
                        query_vectors[0],
                        config.max_context_chunks,
                        used_embedding_model,
                        config.semantic_min_score,
                    )
                    summary_rows = (
                        await search_semantic_frc_manual_section_summaries(
                            self.bot.database,
                            season,
                            query_vectors[0],
                            config.max_context_chunks,
                            used_embedding_model,
                            config.semantic_min_score,
                        )
                    )
                    summary_chunk_rows = (
                        await get_frc_manual_chunks_for_summaries(
                            self.bot.database,
                            summary_rows,
                        )
                    )
                except (GeminiError, aiohttp.ClientError, asyncio.TimeoutError) as embedding_error:
                    used_embedding_model = "unavailable"
                    if isinstance(embedding_error, GeminiError):
                        logger.warning(
                            "FRC /ask semantic fallback unavailable: %s",
                            str(embedding_error),
                        )
                    else:
                        logger.warning(
                            "FRC /ask semantic fallback unavailable: %s",
                            type(embedding_error).__name__,
                        )
            direct_rows = merge_frc_search_results(
                rows,
                semantic_rows,
                limit=config.max_context_chunks,
            )
            rows = merge_frc_search_results(
                direct_rows,
                summary_chunk_rows,
                limit=config.max_context_chunks,
            )
            logger.info(
                "FRC /ask retrieval season=%s keyword_hits=%s "
                "semantic_hits=%s summary_hits=%s summary_source_hits=%s "
                "context_chunks=%s embedding_model=%s",
                season,
                keyword_hit_count,
                len(semantic_rows),
                len(summary_rows),
                len(summary_chunk_rows),
                len(rows),
                used_embedding_model,
            )
            context, chunks = build_frc_context(
                rows,
                max_chunks=config.max_context_chunks,
                max_chars=config.max_context_chars,
            )
            if not chunks:
                reply = format_frc_ask_reply(
                    interaction.user.mention,
                    question,
                    "目前提供的官方文件中，找不到足以確認此問題的內容。",
                )
                await interaction.followup.send(
                    reply,
                    allowed_mentions=discord.AllowedMentions(
                        users=[interaction.user],
                        roles=False,
                        everyone=False,
                        replied_user=False,
                    ),
                    ephemeral=True,
                )
                return

            allowed, retry_after, quota_name_or_usage_id = (
                await consume_frc_ask_quota(
                    self.bot.database,
                    interaction.user.id,
                    season,
                    exempt_user=(
                        self.update_owner_id is not None
                        and interaction.user.id == self.update_owner_id
                    ),
                    max_user_hour=config.max_user_hour,
                    max_user_day=config.max_user_day,
                    max_global_minute=config.max_global_minute,
                    max_global_hour=config.max_global_hour,
                    max_global_day=config.max_global_day,
                )
            )
            if not allowed:
                await interaction.followup.send(
                    f"已達到{quota_name_or_usage_id}配額，"
                    f"請約 {max(1, int(retry_after))} 秒後再試。",
                    ephemeral=True,
                )
                return

            usage_id = int(quota_name_or_usage_id)
            source_urls = [
                chunk.source_url
                for chunk in chunks
                if chunk.source_url
            ]
            prompt = build_gemini_prompt(
                normalized_question,
                season,
                context,
                source_urls,
            )
            async with self._gemini_semaphore:
                gemini_task = asyncio.create_task(
                    GeminiClient().generate(prompt)
                )
                self._active_tasks.add(gemini_task)
                try:
                    result = await gemini_task
                finally:
                    self._active_tasks.discard(gemini_task)

            await complete_frc_ask_usage(
                self.bot.database,
                usage_id,
                success=True,
                source="gemini",
                error_type="",
            )

            expires_at = (
                datetime.now(timezone.utc)
                + timedelta(hours=config.cache_hours)
            ).isoformat()
            sources_json = json.dumps(
                source_urls,
                ensure_ascii=False,
            )
            try:
                await save_frc_ask_cache(
                    self.bot.database,
                    question_hash,
                    season,
                    result.text,
                    sources_json,
                    expires_at,
                )
            except (DatabaseBusyError, psycopg.Error, RuntimeError):
                logger.exception("Unable to save FRC /ask cache")

            reply = format_frc_ask_reply(
                interaction.user.mention,
                question,
                result.text,
            )
            for part in split_discord_reply(reply):
                await interaction.followup.send(
                    part,
                    allowed_mentions=discord.AllowedMentions(
                        users=[interaction.user],
                        roles=False,
                        everyone=False,
                        replied_user=False,
                    ),
                    ephemeral=True,
                )
        except GeminiError as error:
            logger.warning("FRC /ask Gemini error: %s", str(error))
            if "usage_id" in locals():
                try:
                    await complete_frc_ask_usage(
                        self.bot.database,
                        usage_id,
                        success=False,
                        source="gemini",
                        error_type=type(error).__name__,
                    )
                except (DatabaseBusyError, psycopg.Error, RuntimeError):
                    logger.exception("Unable to complete FRC /ask usage")
            await interaction.followup.send(
                _gemini_error_reply(error),
                ephemeral=True,
            )
        except (DatabaseBusyError, psycopg.Error, RuntimeError) as error:
            logger.exception("FRC /ask database or runtime error")
            await interaction.followup.send(
                FRC_FIXED_REPLIES.cache_or_database_busy,
                ephemeral=True,
            )


async def setup(bot: commands.Bot) -> None:
    try:
        config = get_frc_ask_config()
    except RuntimeError as error:
        raise RuntimeError(f"無法載入 FRC `/ask` 設定：{error}") from error
    if not config.enabled:
        logger.info("FRC /ask Cog not loaded because FRC_ASK_ENABLED=false")
        return
    await bot.add_cog(FRCAsk(bot))
