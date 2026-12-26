from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from bot.adapters.tdx_client import TDXError
from bot.cogs.common import (
    CABIN_CHOICES,
    RAIL_CHOICES,
    area_autocomplete,
    parse_rail,
    station_autocomplete,
)
from bot.models import CABIN_CLASS_LABELS, Rail, TicketMix


class FareCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="fare", description="查詢台鐵／高鐵各票種票價與組合總價")
    @app_commands.describe(
        rail="選擇台鐵或高鐵",
        origin_city="出發縣市（也可輸入支線名稱，例如：內灣線）",
        origin="出發站（依上一欄的縣市列出）",
        dest_city="到達縣市（也可輸入支線名稱）",
        dest="到達站（依上一欄的縣市列出）",
        adult="全票張數（預設 1）",
        child="孩童票張數（預設 0）",
        elder="敬老票張數（預設 0）",
        disabled="愛心票張數（預設 0）",
        cabin="車廂艙等（商務車廂僅限高鐵）",
    )
    @app_commands.choices(rail=RAIL_CHOICES, cabin=CABIN_CHOICES)
    @app_commands.autocomplete(
        origin_city=area_autocomplete,
        origin=station_autocomplete("origin_city"),
        dest_city=area_autocomplete,
        dest=station_autocomplete("dest_city"),
    )
    async def fare(
        self,
        interaction: discord.Interaction,
        rail: app_commands.Choice[str],
        origin_city: str,
        origin: str,
        dest_city: str,
        dest: str,
        adult: app_commands.Range[int, 0, 20] = 1,
        child: app_commands.Range[int, 0, 20] = 0,
        elder: app_commands.Range[int, 0, 20] = 0,
        disabled: app_commands.Range[int, 0, 20] = 0,
        cabin: app_commands.Choice[int] | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        rail_enum = parse_rail(rail.value)
        cabin_class = cabin.value if (cabin and rail_enum is Rail.THSR) else 1

        mix = TicketMix(adult=adult, child=child, elder=elder, disabled=disabled)
        if mix.total == 0:
            await interaction.followup.send("請至少選擇 1 張車票。", ephemeral=True)
            return

        origin_st = await self.bot.db.resolve_station(rail_enum, origin)
        dest_st = await self.bot.db.resolve_station(rail_enum, dest)
        if not origin_st or not dest_st:
            await interaction.followup.send(
                "找不到指定的車站，請先確認車站清單是否已載入（管理員可執行 `/admin refresh`）。",
                ephemeral=True,
            )
            return
        if origin_st.station_id == dest_st.station_id:
            await interaction.followup.send("出發站與到達站不能相同。", ephemeral=True)
            return

        try:
            summaries = await self.bot.fare_service.calculate_mix(
                rail_enum, origin_st.station_id, dest_st.station_id, mix, cabin_class
            )
        except TDXError as exc:
            await interaction.followup.send(f"查詢票價失敗：{exc}", ephemeral=True)
            return

        if not summaries:
            await interaction.followup.send("查無此區間的一般票價資料（例如短程高鐵可能無商務車廂）。", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"💰 {rail_enum.label}票價試算｜{origin_st.station_name} → {dest_st.station_name}",
            description=(
                f"票種組合：**{mix.format_zh()}**（共 {mix.total} 張）\n"
                f"車廂艙等：{CABIN_CLASS_LABELS.get(cabin_class, '標準車廂')}"
            ),
            color=discord.Color.blue(),
        )
        notes_set: list[str] = []
        for s in summaries[:10]:
            unit_txt = " / ".join(f"{k} ${v}" for k, v in s.unit_prices.items())
            embed.add_field(
                name=f"{s.train_type_label}｜總計 NT$ {s.total_price:,}",
                value=f"單價：{unit_txt}",
                inline=False,
            )
            for n in s.notes:
                if n not in notes_set:
                    notes_set.append(n)
        if notes_set:
            embed.set_footer(text="；".join(notes_set))
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(FareCog(bot))
