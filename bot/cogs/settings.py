from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands


class SettingsCog(commands.GroupCog, group_name="settings", description="個人通知偏好設定"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _ensure_caller(self, interaction: discord.Interaction) -> dict:
        return await self.bot.db.ensure_user(
            interaction.user.id,
            interaction.user.display_name,
            default_max_watches=self.bot.settings.default_max_watches,
            is_admin=interaction.user.id in self.bot.settings.admin_ids,
            default_notify_channel_id=self.bot.settings.default_notify_channel_id,
        )

    @app_commands.command(name="notify", description="設定有票提醒要私訊 DM 還是發送到指定頻道")
    @app_commands.describe(
        mode="通知方式",
        channel="若選擇頻道通知，請指定目標文字頻道",
    )
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="私訊 (DM)", value="dm"),
            app_commands.Choice(name="指定頻道 @提及", value="channel"),
        ]
    )
    async def notify(
        self,
        interaction: discord.Interaction,
        mode: app_commands.Choice[str],
        channel: discord.TextChannel | None = None,
    ) -> None:
        await self._ensure_caller(interaction)
        if mode.value == "channel" and channel is None:
            await interaction.response.send_message(
                "選擇「指定頻道 @提及」時，請一併填寫 `channel` 參數。", ephemeral=True
            )
            return
        await self.bot.db.set_user_notify(
            interaction.user.id,
            mode.value,
            channel.id if (mode.value == "channel" and channel) else None,
        )
        msg = (
            f"已切換為 **頻道通知**（{channel.mention}）。"
            if mode.value == "channel" and channel
            else "已切換為 **私訊 DM 通知**（請確保允許伺服器成員傳送私訊）。"
        )
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="info", description="檢視自己的通知設定與監控配額")
    async def info(self, interaction: discord.Interaction) -> None:
        user_row = await self._ensure_caller(interaction)
        active = await self.bot.db.count_active_watches(interaction.user.id)
        mode_txt = (
            f"頻道通知 (<#{user_row['notify_channel']}>)"
            if user_row["notify_mode"] == "channel" and user_row["notify_channel"]
            else "私訊 (DM)"
        )
        embed = discord.Embed(title="⚙️ 個人設定", color=discord.Color.greyple())
        embed.add_field(name="角色", value=user_row["role"], inline=True)
        embed.add_field(name="啟用監控", value=f"{active} / {user_row['max_watches']}", inline=True)
        embed.add_field(name="預設通知方式", value=mode_txt, inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SettingsCog(bot))
