import asyncio
import ast
import logging
import math
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import discord
import psycopg
from pgembed import PostgresServer
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from cogs._config import required_bootstrap_owner_id, required_snowflake
from cogs._gas_config import load_gas_config
from database import (
    Database,
    DatabaseBusyError,
    close_embedded_postgres,
    cleanup_command_rate_limits,
    consume_command_rate_limit,
    initialize_embedded_database,
    initialize_database,
)


BASE_DIR = Path(__file__).resolve().parent
COGS_DIR = BASE_DIR / "cogs"
LOG_DIR = BASE_DIR / "logs"
CREATE_COMMANDS = {
    "create-channel",
    "create-vote",
    "create-signup",
    "create-order",
    "create-card",
}

load_dotenv(BASE_DIR / ".env")
BOOTSTRAP_OWNER_ID = required_bootstrap_owner_id()
UPDATE_OWNER_ID: int | None = None

logger = logging.getLogger(__name__)


def discover_cog_modules(cogs_dir: Path) -> dict[str, str]:
    cog_modules: dict[str, str] = {}
    for cog_file in cogs_dir.rglob("*.py"):
        if cog_file.name == "__init__.py" or cog_file.name.startswith("_"):
            continue

        module = ast.parse(
            cog_file.read_text(encoding="utf-8"),
            filename=str(cog_file),
        )
        if not any(
            isinstance(node, ast.AsyncFunctionDef) and node.name == "setup"
            for node in module.body
        ):
            continue

        cog_modules[cog_file.stem] = ".".join(
            cog_file.relative_to(cogs_dir.parent).with_suffix("").parts
        )
    return cog_modules


def configure_logging() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log_path = LOG_DIR / f"bot_{timestamp}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_path, mode="x", encoding="utf-8"),
        ],
    )
    return log_path


async def initialize_bot_database() -> tuple[Database, PostgresServer | None]:
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        try:
            psycopg.conninfo.conninfo_to_dict(database_url)
        except psycopg.ProgrammingError as error:
            raise ValueError(
                "DATABASE_URL must be a PostgreSQL connection URI "
                "(postgresql://...) or libpq keyword string; a host:port "
                "address by itself is not a database connection string."
            ) from error
        database = await initialize_database(database_url)
        logger.info("Configured PostgreSQL database initialized")
        return database, None

    database, postgres_server = await initialize_embedded_database(
        BASE_DIR / "data" / "postgres"
    )
    logger.info("Project-local PostgreSQL database initialized")
    return database, postgres_server


class SharedCommandRateLimit(commands.CommandError):
    def __init__(self, retry_after: float, is_create: bool) -> None:
        super().__init__("Shared command rate limit exceeded")
        self.retry_after = retry_after
        self.is_create = is_create


class RateLimitUnavailable(commands.CommandError):
    pass


class RateLimitedCommandTree(app_commands.CommandTree):
    async def sync(
        self,
        *,
        guild: discord.abc.Snowflake | None = None,
    ) -> list[app_commands.AppCommand]:
        if guild is not None:
            return await super().sync(guild=guild)

        if self.client.application_id is None:
            raise app_commands.MissingApplicationID

        application_id = self.client.application_id
        commands_to_sync = self._get_all_commands()
        if self.translator:
            payload = [
                await command.get_translated_payload(self, self.translator)
                for command in commands_to_sync
            ]
        else:
            payload = [command.to_dict(self) for command in commands_to_sync]

        existing_commands = await self._http.get_global_commands(application_id)
        entry_point_fields = (
            "name",
            "name_localizations",
            "description",
            "description_localizations",
            "type",
            "default_member_permissions",
            "dm_permission",
            "nsfw",
            "integration_types",
            "contexts",
            "handler",
        )
        entry_points = [
            {
                key: command[key]
                for key in entry_point_fields
                if key in command
            }
            for command in existing_commands
            if command.get("type") == 4
        ]
        payload.extend(entry_points)

        try:
            data = await self._http.bulk_upsert_global_commands(
                application_id,
                payload=payload,
            )
        except discord.HTTPException as error:
            if error.status == 400 and error.code == 50035:
                raise app_commands.CommandSyncFailure(
                    error,
                    commands_to_sync,
                ) from None
            raise

        return [
            app_commands.AppCommand(data=command, state=self._state)
            for command in data
        ]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        command = interaction.command
        if command is None or interaction.user.bot:
            return True

        bot = self.client
        if not isinstance(bot, DiscordBot) or bot.database is None:
            logger.error("Cannot rate-limit interaction without database")
            await interaction.response.send_message(
                "目前無法處理指令，請稍後再試。",
                ephemeral=True,
            )
            return False

        is_create = command.name in CREATE_COMMANDS
        is_ask = command.name == "ask"
        if (
            (is_create or is_ask)
            and UPDATE_OWNER_ID is not None
            and interaction.user.id == UPDATE_OWNER_ID
        ):
            return True

        bucket = "create" if is_create else "commands"
        try:
            allowed, retry_after = await consume_command_rate_limit(
                bot.database,
                interaction.user.id,
                bucket,
            )
        except (DatabaseBusyError, psycopg.Error):
            logger.exception("Unable to check application-command rate limit")
            await interaction.response.send_message(
                "系統目前忙碌，暫時無法驗證指令頻率，請稍後再試。",
                ephemeral=True,
            )
            return False
        if allowed:
            return True

        if is_create:
            wait_minutes = max(1, math.ceil(retry_after / 60))
            message = (
                f"建立類指令共用每 30 分鐘一次的冷卻，請約 "
                f"{wait_minutes} 分鐘後再試。"
            )
        else:
            wait_seconds = max(1, math.ceil(retry_after))
            message = f"指令使用過於頻繁，請 {wait_seconds} 秒後再試。"
        await interaction.response.send_message(message, ephemeral=True)
        return False


class DiscordBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guild_reactions = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            tree_cls=RateLimitedCommandTree,
        )
        self.database: Database | None = None
        self.postgres_server: PostgresServer | None = None
        self._guild_command_cleanup_complete = False
        self._cog_test_mode = False
        self._registered_global_commands: set[str] = set()
        self._gas_config_startup_error = False
        self._gas_config_notification: str | None = None
        self._gas_config_notification_attempted = False
        self.add_check(self._rate_limit_prefix_command)

    async def setup_hook(self) -> None:
        global UPDATE_OWNER_ID

        gas_config = await load_gas_config(BASE_DIR)
        self._gas_config_notification = gas_config.notification
        if gas_config.source == "unavailable":
            self._gas_config_startup_error = True
            logger.error("GAS settings unavailable; bot features will not load")
            return
        try:
            UPDATE_OWNER_ID = required_snowflake("UPDATE_OWNER_ID")
        except RuntimeError:
            self._gas_config_startup_error = True
            self._gas_config_notification = (
                "GAS 設定缺少有效的 UPDATE_OWNER_ID，Bot 未載入功能。"
                "請在試算表新增或修正該設定後重新啟動。"
            )
            logger.exception("GAS config does not contain a valid UPDATE_OWNER_ID")
            return

        database, self.postgres_server = await initialize_bot_database()
        self.database = database
        await cleanup_command_rate_limits(database)
        self.cleanup_rate_limits.start()

        cog_modules = discover_cog_modules(COGS_DIR)
        available_cogs = set(cog_modules)
        configured_cogs = os.getenv("BOT_COGS")
        if configured_cogs is None:
            cogs_to_load = sorted(available_cogs)
        else:
            self._cog_test_mode = True
            requested_cogs = configured_cogs.strip()
            cogs_to_load = (
                ["vote"]
                if not requested_cogs
                else list(
                    dict.fromkeys(
                        cog_name
                        for cog_name in re.split(r"[\s,]+", requested_cogs)
                        if cog_name
                    )
                )
            )
            unknown_cogs = sorted(set(cogs_to_load) - available_cogs)
            if unknown_cogs:
                raise ValueError(
                    "BOT_COGS contains unknown cog(s): "
                    + ", ".join(unknown_cogs)
                )

        if "role_request" in cogs_to_load and "notify_role" in cogs_to_load:
            cogs_to_load.remove("role_request")
            cogs_to_load.insert(cogs_to_load.index("notify_role"), "role_request")

        for cog_name in cogs_to_load:
            await self.load_extension(cog_modules[cog_name])
            logger.info("Loaded cog: %s", cog_name)

        self._registered_global_commands = {
            command.name
            for command in self.tree.get_commands()
        }
        synced_commands = await self.tree.sync()
        if self._cog_test_mode:
            logger.info(
                "Cog isolation enabled; loaded %s and synchronized %s global "
                "application command(s)",
                ", ".join(cogs_to_load),
                len(synced_commands),
            )
        else:
            logger.info(
                "Synchronized %s global application command(s): %s",
                len(synced_commands),
                ", ".join(command.name for command in synced_commands),
            )

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (ID: %s)", self.user, self.user.id)
        if (
            self._gas_config_notification
            and not self._gas_config_notification_attempted
        ):
            self._gas_config_notification_attempted = True
            try:
                owner = self.get_user(BOOTSTRAP_OWNER_ID)
                if owner is None:
                    owner = await self.fetch_user(BOOTSTRAP_OWNER_ID)
                await owner.send(self._gas_config_notification)
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Unable to notify the update control administrator "
                    "about GAS configuration"
                )

        if self._gas_config_startup_error:
            await self.close()
            return

        try:
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.playing,
                    name="FRC6998團隊的24小時助理機器人",
                )
            )
        except discord.HTTPException:
            logger.exception("Unable to update bot activity presence")

        if self._guild_command_cleanup_complete:
            return

        cleanup_complete = True
        for guild in self.guilds:
            try:
                guild_commands = await self.tree.fetch_commands(guild=guild)
                for command in guild_commands:
                    if (
                        command.name in self._registered_global_commands
                        and command.type is discord.AppCommandType.chat_input
                    ):
                        await command.delete()
                        logger.info(
                            "Removed guild-scoped /%s command that conflicts "
                            "with its global definition in guild %s",
                            command.name,
                            guild.id,
                        )
            except discord.HTTPException:
                cleanup_complete = False
                logger.exception(
                    "Unable to check legacy guild commands in guild %s",
                    guild.id,
                )

        self._guild_command_cleanup_complete = cleanup_complete

    @tasks.loop(hours=24)
    async def cleanup_rate_limits(self) -> None:
        if self.database is None:
            return
        try:
            await cleanup_command_rate_limits(self.database)
        except (DatabaseBusyError, psycopg.Error):
            logger.exception("Unable to clean expired command rate limits")

    @cleanup_rate_limits.before_loop
    async def before_cleanup_rate_limits(self) -> None:
        await self.wait_until_ready()

    async def _rate_limit_prefix_command(self, ctx: commands.Context) -> bool:
        if ctx.author.bot:
            return True
        if self.database is None:
            raise RuntimeError("PostgreSQL database is not initialized")

        try:
            allowed, retry_after = await consume_command_rate_limit(
                self.database,
                ctx.author.id,
                "commands",
            )
        except (DatabaseBusyError, psycopg.Error) as error:
            logger.exception("Unable to check prefix-command rate limit")
            raise RateLimitUnavailable(
                "Unable to verify the command rate limit"
            ) from error
        if not allowed:
            raise SharedCommandRateLimit(retry_after, is_create=False)
        return True

    async def on_command_error(
        self,
        ctx: commands.Context,
        error: commands.CommandError,
    ) -> None:
        if isinstance(error, SharedCommandRateLimit):
            wait_seconds = max(1, math.ceil(error.retry_after))
            try:
                await ctx.send(
                    f"指令使用過於頻繁，請 {wait_seconds} 秒後再試。"
                )
            except discord.HTTPException:
                logger.exception("Unable to send prefix-command rate-limit notice")
            return
        if isinstance(error, RateLimitUnavailable):
            try:
                await ctx.send(
                    "系統目前忙碌，暫時無法驗證指令頻率，請稍後再試。"
                )
            except discord.HTTPException:
                logger.exception("Unable to send rate-limit storage failure notice")
            return
        if isinstance(error, commands.CommandNotFound):
            return
        await super().on_command_error(ctx, error)

    async def close(self) -> None:
        self.cleanup_rate_limits.cancel()
        try:
            await super().close()
        finally:
            try:
                if self.database is not None:
                    database = self.database
                    self.database = None
                    await database.close()
                    logger.info("PostgreSQL database pool closed")
            finally:
                if self.postgres_server is not None:
                    server = self.postgres_server
                    self.postgres_server = None
                    await close_embedded_postgres(server)
                    logger.info("Project-local PostgreSQL server stopped")


async def main() -> None:
    if sys.version_info[:3] != (3, 14, 8):
        raise RuntimeError(
            "This bot requires exactly Python 3.14.8; "
            f"running {sys.version.split()[0]}."
        )
    configure_logging()
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        logger.error("DISCORD_TOKEN is missing from the .env file")
        raise RuntimeError(
            "Missing DISCORD_TOKEN. Add your bot token to the .env file."
        )

    logger.info("Starting Discord bot")
    async with DiscordBot() as bot:
        await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
