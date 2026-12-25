from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.adapters.tdx_client import TDXError


class AdminCog(commands.GroupCog, group_name="admin", description="管理員控管指令"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    def _is_admin(self, user_id: int) -> bool:
        return user_id in self.bot.settings.admin_ids

    async def _require_admin(self, interaction: discord.Interaction) -> bool:
        if self._is_admin(interaction.user.id):
            return True
        await interaction.response.send_message("此指令僅限管理員（`ADMIN_IDS`）使用。", ephemeral=True)
        return False

    @app_commands.command(name="overview", description="檢視全伺服器監控數、去重群組與 TDX 呼叫量")
    async def overview(self, interaction: discord.Interaction) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        stats = await self.bot.db.get_admin_stats()
        embed = discord.Embed(title="🛠️ 系統總覽", color=discord.Color.gold())
        embed.add_field(name="註冊使用者數", value=str(stats["users"]), inline=True)
        embed.add_field(name="啟用監控筆數", value=str(stats["active_watches"]), inline=True)
        embed.add_field(name="去重查詢群組數", value=str(stats["dedup_groups"]), inline=True)
        embed.add_field(name="票價快取筆數", value=str(stats["cached_fares"]), inline=True)
        embed.add_field(
            name=f"{stats['month']} TDX 呼叫次數",
            value=f"{stats['tdx_calls_this_month']} / {self.bot.settings.tdx_monthly_calls}",
            inline=True,
        )
        embed.set_footer(
            text=f"TDX 限流：{self.bot.settings.tdx_max_req_per_min} 次/分｜高鐵當日每 {self.bot.settings.thsr_today_interval_min} 分"
            f"｜台鐵近兩日每 {self.bot.watch_scheduler.tra_minutes} 分"
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="limit", description="調整指定使用者的監控上限")
    @app_commands.describe(member="目標 Discord 使用者", max_watches="新的最大啟用監控筆數")
    async def limit(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        max_watches: app_commands.Range[int, 0, 50],
    ) -> None:
        if not await self._require_admin(interaction):
            return
        await self.bot.db.ensure_user(
            member.id,
            member.display_name,
            default_max_watches=self.bot.settings.default_max_watches,
            is_admin=self._is_admin(member.id),
            default_notify_channel_id=self.bot.settings.default_notify_channel_id,
        )
        await self.bot.db.set_user_max_watches(member.id, max_watches)
        await interaction.response.send_message(
            f"已將 {member.mention} 的監控上限調整為 **{max_watches}** 筆。", ephemeral=True
        )

    @app_commands.command(name="pause_user", description="強制暫停指定使用者的所有啟用監控")
    async def pause_user(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not await self._require_admin(interaction):
            return
        count = await self.bot.db.pause_all_user_watches(member.id)
        await interaction.response.send_message(
            f"已暫停 {member.mention} 的 **{count}** 筆啟用監控。", ephemeral=True
        )

    @app_commands.command(name="refresh", description="手動重新同步車站清單並清除票價快取")
    @app_commands.choices(
        target=[
            app_commands.Choice(name="僅車站清單", value="stations"),
            app_commands.Choice(name="僅清除票價快取", value="fares"),
            app_commands.Choice(name="全部重整", value="all"),
        ]
    )
    async def refresh(
        self, interaction: discord.Interaction, target: app_commands.Choice[str]
    ) -> None:
        if not await self._require_admin(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        msgs: list[str] = []
        if target.value in ("stations", "all"):
            try:
                counts = await self.bot.fare_service.ensure_stations(force=True)
                msgs.append(f"車站更新完成：{counts or '無更新'}")
            except TDXError as exc:
                msgs.append(f"車站更新失敗：{exc}")
        if target.value in ("fares", "all"):
            deleted = await self.bot.db.clear_fare_cache()
            msgs.append(f"已清除 {deleted} 筆票價快取（下次查詢時自動重新抓取）。")
        await interaction.followup.send("\n".join(msgs), ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
