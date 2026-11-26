from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord.ext import commands

from cogs._config import required_snowflake, required_snowflake_list
from cogs._discord import get_text_channel

REQUEST_CHANNEL_ID = required_snowflake("ROLE_REQUEST_CHANNEL_ID")
NOTIFY_ROLE_CARD_FOOTER = "UNIPARDS_NOTIFY_ROLE_PANEL"
NOTIFY_ROLE_IDS = required_snowflake_list("NOTIFY_ROLE_ID")
NOTIFY_ROLE_EMOJI_IDS = required_snowflake_list("NOTIFY_ROLE_EMOJI_ID")
NOTIFY_ROLE_LABELS = (
    "TeamUpdate推播通知",
    "FRCblog推播推知",
    "TBA推播通知",
    "Bot更新推播通知",
)
NOTIFY_ROLE_EMOJI_NAMES = ("TU", "FB", "TBA", "BOT")
if len(NOTIFY_ROLE_IDS) < len(NOTIFY_ROLE_LABELS):
    raise RuntimeError("NOTIFY_ROLE_ID must contain at least four Discord role IDs")
if len(NOTIFY_ROLE_EMOJI_IDS) < len(NOTIFY_ROLE_LABELS):
    raise RuntimeError(
        "NOTIFY_ROLE_EMOJI_ID must contain at least four Discord emoji IDs"
    )
NOTIFY_ROLE_OPTIONS = tuple(
    (
        discord.PartialEmoji(name=emoji_name, id=emoji_id),
        role_id,
        label,
    )
    for emoji_name, emoji_id, role_id, label in zip(
        NOTIFY_ROLE_EMOJI_NAMES,
        NOTIFY_ROLE_EMOJI_IDS,
        NOTIFY_ROLE_IDS,
        NOTIFY_ROLE_LABELS,
    )
)
logger = logging.getLogger(__name__)
RECONCILE_BATCH_SIZE = 5


class NotifyRole(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._notify_role_message_id: int | None = None
        self._reconcile_lock = asyncio.Lock()

    async def cog_load(self) -> None:
        await self.ensure_notify_role_card()

    async def ensure_notify_role_card(self) -> discord.Message:
        channel = await get_text_channel(self.bot, REQUEST_CHANNEL_ID)
        if self.bot.user is None:
            raise RuntimeError("Bot user is unavailable while loading notify role cog")

        try:
            notify_role_card: discord.Message | None = None
            async for message in channel.history(limit=None):
                if message.author.id == self.bot.user.id and any(
                    embed.footer.text == NOTIFY_ROLE_CARD_FOOTER
                    for embed in message.embeds
                ):
                    notify_role_card = message
                    break

            if notify_role_card is None:
                embed = discord.Embed(
                    title="通知推播身分組領取",
                    description="\n".join(
                        f"{emoji} — **{label}**"
                        for emoji, _, label in NOTIFY_ROLE_OPTIONS
                    ),
                    color=discord.Color.blurple(),
                )
                embed.set_footer(text=NOTIFY_ROLE_CARD_FOOTER)
                notify_role_card = await channel.send(embed=embed)
                logger.info(
                    "Published notification role card to channel %s",
                    REQUEST_CHANNEL_ID,
                )
            else:
                logger.info(
                    "Notification role card already exists in channel %s",
                    REQUEST_CHANNEL_ID,
                )

            existing_emoji_ids = {
                reaction.emoji.id
                for reaction in notify_role_card.reactions
                if isinstance(reaction.emoji, discord.PartialEmoji)
            }
            for emoji, _, _ in NOTIFY_ROLE_OPTIONS:
                if emoji.id not in existing_emoji_ids:
                    await notify_role_card.add_reaction(emoji)
            self._notify_role_message_id = notify_role_card.id
            return notify_role_card
        except discord.HTTPException:
            logger.exception(
                "Failed to check or publish notification role card "
                "in channel %s",
                REQUEST_CHANNEL_ID,
            )
            raise

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        await self.reconcile_notify_role_reactions()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        await self.reconcile_notify_role_reactions()

    async def reconcile_notify_role_reactions(self) -> None:
        if self._reconcile_lock.locked():
            logger.debug("Notification role reconciliation is already running")
            return

        async with self._reconcile_lock:
            if self.bot.user is None:
                logger.error("Cannot reconcile notification roles without bot user")
                return

            try:
                channel = await get_text_channel(self.bot, REQUEST_CHANNEL_ID)
                if self._notify_role_message_id is None:
                    message = await self.ensure_notify_role_card()
                else:
                    try:
                        message = await channel.fetch_message(
                            self._notify_role_message_id
                        )
                    except discord.NotFound:
                        logger.warning(
                            "Notification role card %s was not found; "
                            "searching for or recreating it",
                            self._notify_role_message_id,
                        )
                        message = await self.ensure_notify_role_card()

                if message.author.id != self.bot.user.id or not any(
                    embed.footer.text == NOTIFY_ROLE_CARD_FOOTER
                    for embed in message.embeds
                ):
                    logger.warning(
                        "Stored notification role card %s is invalid; "
                        "searching for or recreating it",
                        message.id,
                    )
                    message = await self.ensure_notify_role_card()

                guild = message.guild
                if guild is None:
                    logger.error(
                        "Notification role card %s is not in a guild",
                        message.id,
                    )
                    return

                logger.info(
                    "Starting notification role reconciliation for message %s",
                    message.id,
                )
                reactions_by_emoji_id = {
                    reaction.emoji.id: reaction
                    for reaction in message.reactions
                    if isinstance(reaction.emoji, discord.PartialEmoji)
                }
                for emoji, role_id, _ in NOTIFY_ROLE_OPTIONS:
                    reaction = reactions_by_emoji_id.get(emoji.id)
                    if reaction is None:
                        logger.warning(
                            "Notification role card %s is missing reaction %s",
                            message.id,
                            emoji.id,
                        )
                        continue

                    role = guild.get_role(role_id)
                    if role is None:
                        logger.error(
                            "Notification role %s is not present in guild %s",
                            role_id,
                            guild.id,
                        )
                        continue

                    scanned_count = 0
                    added_count = 0
                    reaction_started_at = time.monotonic()
                    user_batch: list[discord.User | discord.Member] = []
                    try:
                        async for user in reaction.users(limit=None):
                            if user.bot:
                                continue
                            scanned_count += 1
                            user_batch.append(user)
                            if len(user_batch) == RECONCILE_BATCH_SIZE:
                                results = await asyncio.gather(
                                    *(
                                        self.restore_role_for_reacting_user(
                                            guild,
                                            user,
                                            role,
                                            role_id,
                                        )
                                        for user in user_batch
                                    )
                                )
                                added_count += sum(results)
                                user_batch.clear()

                        if user_batch:
                            results = await asyncio.gather(
                                *(
                                    self.restore_role_for_reacting_user(
                                        guild,
                                        user,
                                        role,
                                        role_id,
                                    )
                                    for user in user_batch
                                )
                            )
                            added_count += sum(results)
                    except discord.HTTPException:
                        logger.exception(
                            "Failed to reconcile notification role %s "
                            "from reaction %s on message %s",
                            role_id,
                            emoji.id,
                            message.id,
                        )
                        continue

                    logger.info(
                        "Reconciled notification role %s from reaction %s "
                        "on message %s: checked %s member(s), restored %s "
                        "role(s) in %.2f sec",
                        role_id,
                        emoji.id,
                        message.id,
                        scanned_count,
                        added_count,
                        time.monotonic() - reaction_started_at,
                    )
            except (discord.HTTPException, TypeError):
                logger.exception(
                    "Failed to reconcile notification roles after reconnect"
                )

    async def restore_role_for_reacting_user(
        self,
        guild: discord.Guild,
        user: discord.User | discord.Member,
        role: discord.Role,
        role_id: int,
    ) -> bool:
        if user.bot:
            return False

        member = (
            user
            if isinstance(user, discord.Member)
            else guild.get_member(user.id)
        )
        if member is None:
            try:
                member = await guild.fetch_member(user.id)
            except discord.NotFound:
                logger.info(
                    "Skipping notification-role reaction from departed user %s",
                    user.id,
                )
                return False
            except discord.HTTPException:
                logger.exception(
                    "Failed to fetch member %s while reconciling "
                    "notification role %s",
                    user.id,
                    role_id,
                )
                return False

        if role in member.roles:
            return False
        try:
            await member.add_roles(
                role,
                reason=(
                    "Restored notification role from "
                    "existing panel reaction after reconnect"
                ),
            )
        except discord.HTTPException:
            logger.exception(
                "Failed to restore notification role %s for member %s",
                role_id,
                user.id,
            )
            return False
        return True

    @commands.Cog.listener()
    async def on_raw_reaction_add(
        self,
        payload: discord.RawReactionActionEvent,
    ) -> None:
        await self.process_notify_role_reaction(payload, added=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(
        self,
        payload: discord.RawReactionActionEvent,
    ) -> None:
        await self.process_notify_role_reaction(payload, added=False)

    async def process_notify_role_reaction(
        self,
        payload: discord.RawReactionActionEvent,
        added: bool,
    ) -> None:
        if payload.channel_id != REQUEST_CHANNEL_ID or payload.emoji.id is None:
            return
        if self.bot.user is not None and payload.user_id == self.bot.user.id:
            return

        selected_option = next(
            (
                option
                for option in NOTIFY_ROLE_OPTIONS
                if option[0].id == payload.emoji.id
            ),
            None,
        )
        if selected_option is None:
            return

        _, role_id, _ = selected_option
        try:
            channel = await get_text_channel(self.bot, payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            if (
                self.bot.user is None
                or message.author.id != self.bot.user.id
                or not any(
                    embed.footer.text == NOTIFY_ROLE_CARD_FOOTER
                    for embed in message.embeds
                )
            ):
                return

            guild = message.guild
            if guild is None:
                return
            role = guild.get_role(role_id)
            if role is None:
                logger.error(
                    "Notification role %s is not present in guild %s",
                    role_id,
                    guild.id,
                )
                return

            member = payload.member or guild.get_member(payload.user_id)
            if member is None:
                member = await guild.fetch_member(payload.user_id)
            if member.bot:
                return

            if added and role not in member.roles:
                await member.add_roles(role, reason="Member selected notification role")
            elif not added and role in member.roles:
                await member.remove_roles(
                    role,
                    reason="Member removed notification reaction",
                )
        except discord.HTTPException:
            logger.exception(
                "Failed to %s notification role %s for user %s",
                "add" if added else "remove",
                role_id,
                payload.user_id,
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(NotifyRole(bot))
