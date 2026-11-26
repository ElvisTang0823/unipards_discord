import discord
from discord import app_commands
from discord.ext import commands


SYSTEM_LINKS = (
    ("雲豹的窩", "https://unipards-nest-536540585001.asia-east1.run.app/"),
    ("倉儲系統", "https://frc6998-inventory.wenhung.chatgpt.site/"),
    ("報帳系統", "https://two-chi-74.vercel.app/"),
)


class SystemView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)
        for label, url in SYSTEM_LINKS:
            self.add_item(
                discord.ui.Button(
                    label=label,
                    style=discord.ButtonStyle.link,
                    url=url,
                )
            )


class System(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(
        name="system",
        description="查看雲豹的窩、倉儲與報帳系統連結",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(
        guilds=True,
        dms=True,
        private_channels=True,
    )
    async def system(self, interaction: discord.Interaction) -> None:
        embed = discord.Embed(
            title="系統入口",
            description="選擇下方按鈕開啟要使用的系統。",
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(
            embed=embed,
            view=SystemView(),
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(System(bot))
