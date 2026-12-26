from __future__ import annotations

from datetime import date

import discord
from discord import app_commands
from discord.ext import commands

from bot.adapters.tdx_client import TDXError
from bot.adapters.thsr import THSR_BOOKING_URL
from bot.adapters.tra import TRA_BOOKING_URL
from bot.cogs.common import (
    CABIN_CHOICES,
    MAX_CHOICES,
    RAIL_CHOICES,
    area_autocomplete,
    parse_csv_tokens,
    parse_rail,
    station_autocomplete,
    validate_date,
    validate_time_window,
)
from bot.models import CABIN_CLASS_LABELS, Rail, TicketMix, WatchRecord
from bot.scheduler import build_booking_view

STATUS_LABELS = {
    "active": "🟢 監控中",
    "paused": "⏸️ 已暫停",
    "expired": "⌛ 已過期",
}


WEEKDAY_NAMES = "一二三四五六日"
STATUS_ORDER = {"active": 0, "paused": 1, "expired": 2}


def watch_label(row: dict) -> str:
    """一行說明一筆監控，例如：#1｜12/27（日）嘉義 → 中壢｜07:00–22:00｜台鐵"""
    day = date.fromisoformat(row["travel_date"])
    whole_day = (row["time_start"], row["time_end"]) == ("00:00", "23:59")
    window = "整天" if whole_day else f"{row['time_start']}–{row['time_end']}"
    origin = row["origin_name"] or row["origin_id"]
    dest = row["dest_name"] or row["dest_id"]
    return (
        f"#{row['id']}｜{day.month}/{day.day}（{WEEKDAY_NAMES[day.weekday()]}）{origin} → {dest}"
        f"｜{window}｜{Rail(row['rail']).label}"
    )


def watch_autocomplete(*statuses: str):
    """建立監控編號的選單。一般使用者只看得到自己的；管理員也看得到別人的，排在後面並標出名字。"""

    async def autocomplete(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        bot, me = interaction.client, interaction.user.id
        is_admin = me in bot.settings.admin_ids
        rows = await bot.db.list_all_watches(discord_id=None if is_admin else me)
        rows = [r for r in rows if r["status"] in statuses]
        rows.sort(
            key=lambda r: (
                r["discord_id"] != me,
                STATUS_ORDER.get(r["status"], 9),
                r["travel_date"],
                r["time_start"],
                r["id"],
            )
        )
        text = str(current or "").strip().lstrip("#")
        choices: list[app_commands.Choice[int]] = []
        for r in rows:
            name = watch_label(r)
            if r["status"] == "paused":
                name += "｜已暫停"
            elif r["status"] == "expired":
                name += "｜已過期"
            if r["discord_id"] != me:
                name += f"｜{r['display_name'] or '未知成員'}"
            if text in name:
                choices.append(app_commands.Choice(name=name[:100], value=r["id"]))
        if not choices and not text:
            return [app_commands.Choice(name="沒有可以選的監控，用 /watch add 新增", value=0)]
        return choices[:MAX_CHOICES]

    return autocomplete


class WatchCog(commands.GroupCog, group_name="watch", description="管理個人火車票／高鐵票監控清單"):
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

    async def _describe(self, w: WatchRecord) -> str:
        return watch_label(
            {
                "id": w.id,
                "rail": w.rail.value,
                "travel_date": w.travel_date,
                "time_start": w.time_start,
                "time_end": w.time_end,
                "origin_id": w.origin_id,
                "dest_id": w.dest_id,
                "origin_name": await self.bot.db.get_station_name(w.rail, w.origin_id),
                "dest_name": await self.bot.db.get_station_name(w.rail, w.dest_id),
            }
        )

    @app_commands.command(name="add", description="新增一筆監控任務（每個 Discord 帳號獨立計算配額）")
    @app_commands.describe(
        rail="選擇高鐵或台鐵",
        origin_city="出發縣市（也可輸入支線名稱，例如：內灣線）",
        origin="出發站（依上一欄的縣市列出）",
        dest_city="到達縣市（也可輸入支線名稱）",
        dest="到達站（依上一欄的縣市列出）",
        date="乘車日期 YYYY-MM-DD",
        time_start="最早出發時間 HH:MM（預設 00:00）",
        time_end="最晚出發時間 HH:MM（預設 23:59）",
        adult="全票張數",
        child="孩童票張數",
        elder="敬老票張數",
        disabled="愛心票張數",
        cabin="車廂艙等（商務僅高鐵）",
        train_nos="指定車次，多個用逗號分隔（選填）",
        train_types="篩選車種關鍵字，例如：自強,普悠瑪（選填）",
        channel="此筆監控通知要發到的頻道（選填，預設依個人設定）",
    )
    @app_commands.choices(rail=RAIL_CHOICES, cabin=CABIN_CHOICES)
    @app_commands.autocomplete(
        origin_city=area_autocomplete,
        origin=station_autocomplete("origin_city"),
        dest_city=area_autocomplete,
        dest=station_autocomplete("dest_city"),
    )
    async def add(
        self,
        interaction: discord.Interaction,
        rail: app_commands.Choice[str],
        origin_city: str,
        origin: str,
        dest_city: str,
        dest: str,
        date: str,
        time_start: str = "00:00",
        time_end: str = "23:59",
        adult: app_commands.Range[int, 0, 20] = 1,
        child: app_commands.Range[int, 0, 20] = 0,
        elder: app_commands.Range[int, 0, 20] = 0,
        disabled: app_commands.Range[int, 0, 20] = 0,
        cabin: app_commands.Choice[int] | None = None,
        train_nos: str | None = None,
        train_types: str | None = None,
        channel: discord.TextChannel | None = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        user_row = await self._ensure_caller(interaction)
        active_cnt = await self.bot.db.count_active_watches(interaction.user.id)
        if active_cnt >= user_row["max_watches"]:
            await interaction.followup.send(
                f"你目前已有 {active_cnt} 筆啟用中的監控，已達上限（{user_row['max_watches']} 筆）。"
                "請先暫停或刪除舊任務，或聯繫管理員調整額度。",
                ephemeral=True,
            )
            return

        date_ok, date_err = validate_date(date)
        if date_err:
            await interaction.followup.send(date_err, ephemeral=True)
            return
        ts, te, time_err = validate_time_window(time_start, time_end)
        if time_err:
            await interaction.followup.send(time_err, ephemeral=True)
            return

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
                "找不到指定的車站，請透過自動補全選擇正確站名。", ephemeral=True
            )
            return
        if origin_st.station_id == dest_st.station_id:
            await interaction.followup.send("出發站與到達站不能相同。", ephemeral=True)
            return

        watch_id = await self.bot.db.create_watch(
            discord_id=interaction.user.id,
            rail=rail_enum,
            origin_id=origin_st.station_id,
            dest_id=dest_st.station_id,
            travel_date=date_ok,
            time_start=ts,
            time_end=te,
            train_nos=parse_csv_tokens(train_nos),
            train_types=parse_csv_tokens(train_types),
            cabin_class=cabin_class,
            ticket_mix=mix,
            target_channel=channel.id if channel else None,
            cooldown_sec=self.bot.settings.default_cooldown_sec,
        )

        tip = ""
        if rail_enum is Rail.TRA:
            tip = (
                "\n> ℹ️ 台鐵對號車餘位會自動檢查，越接近乘車日查得越密，最快每 "
                f"{self.bot.settings.tra_interval_min} 分鐘一次（依 TDX 剩餘額度調整）。"
            )
        else:
            tip = (
                "\n> ℹ️ 高鐵當日每 "
                f"{self.bot.settings.thsr_today_interval_min} 分鐘檢查一次；"
                "未來日期配合官方於 10:05 / 16:05 / 22:05 檢查。"
            )

        self.bot.watch_scheduler.check_new_watch(await self.bot.db.get_watch(watch_id))

        embed = discord.Embed(
            title=f"✅ 已建立監控 #{watch_id}",
            description=(
                f"**{rail_enum.label}**｜{origin_st.station_name} → {dest_st.station_name}\n"
                f"日期：`{date_ok}`｜時段：`{ts} - {te}`\n"
                f"艙等：{CABIN_CLASS_LABELS.get(cabin_class, '標準車廂')}\n"
                f"票種：{mix.format_zh()}"
                + (f"\n指定車次：{train_nos}" if train_nos else "")
                + (f"\n車種篩選：{train_types}" if train_types else "")
                + tip
            ),
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="list", description="檢視自己的監控清單")
    async def list_watches(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        user_row = await self._ensure_caller(interaction)
        watches = await self.bot.db.list_user_watches(interaction.user.id)
        if not watches:
            await interaction.followup.send("你目前還沒有任何監控任務，使用 `/watch add` 新增吧！", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"📋 {interaction.user.display_name} 的監控清單",
            description=f"啟用上限：**{await self.bot.db.count_active_watches(interaction.user.id)} / {user_row['max_watches']}**",
            color=discord.Color.blurple(),
        )
        for w in watches[:15]:
            oname = await self.bot.db.get_station_name(w.rail, w.origin_id)
            dname = await self.bot.db.get_station_name(w.rail, w.dest_id)
            badge = STATUS_LABELS.get(w.status, w.status)
            extra = []
            if w.train_nos:
                extra.append("車次:" + ",".join(w.train_nos))
            if w.train_types:
                extra.append("車種:" + ",".join(w.train_types))
            embed.add_field(
                name=f"#{w.id}｜{badge}｜{w.rail.label} {oname}→{dname}",
                value=(
                    f"`{w.travel_date}` `{w.time_start}-{w.time_end}`｜{w.ticket_mix.format_zh()}"
                    + (f"｜{' '.join(extra)}" if extra else "")
                ),
                inline=False,
            )
        if len(watches) > 15:
            embed.set_footer(text=f"共 {len(watches)} 筆，僅顯示前 15 筆。")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(name="toggle", description="暫停或恢復指定的監控任務")
    @app_commands.describe(watch_id="選擇要暫停或恢復的監控")
    @app_commands.autocomplete(watch_id=watch_autocomplete("active", "paused"))
    async def toggle(self, interaction: discord.Interaction, watch_id: int) -> None:
        await interaction.response.defer(ephemeral=True)
        await self._ensure_caller(interaction)
        w = await self.bot.db.get_watch(watch_id)
        if not w:
            await interaction.followup.send(f"找不到監控 `#{watch_id}`。", ephemeral=True)
            return
        is_admin = interaction.user.id in self.bot.settings.admin_ids
        if w.discord_id != interaction.user.id and not is_admin:
            await interaction.followup.send("你只能操作自己的監控任務。", ephemeral=True)
            return
        if w.status == "expired":
            await interaction.followup.send("已過期的監控無法重新啟用。", ephemeral=True)
            return

        new_status = "paused" if w.status == "active" else "active"
        if new_status == "active":
            owner = await self.bot.db.get_user(w.discord_id)
            active_cnt = await self.bot.db.count_active_watches(w.discord_id)
            if owner and active_cnt >= owner["max_watches"] and not is_admin:
                await interaction.followup.send("啟用數量已達上限，請先暫停其他任務。", ephemeral=True)
                return

        await self.bot.db.set_watch_status(watch_id, new_status)
        await interaction.followup.send(
            f"{await self._describe(w)}\n已切換為：**{STATUS_LABELS.get(new_status, new_status)}**。",
            ephemeral=True,
        )

    @app_commands.command(name="remove", description="刪除指定的監控任務")
    @app_commands.describe(watch_id="選擇要刪除的監控")
    @app_commands.autocomplete(watch_id=watch_autocomplete("active", "paused", "expired"))
    async def remove(self, interaction: discord.Interaction, watch_id: int) -> None:
        await interaction.response.defer(ephemeral=True)
        await self._ensure_caller(interaction)
        w = await self.bot.db.get_watch(watch_id)
        if not w:
            await interaction.followup.send(f"找不到監控 `#{watch_id}`。", ephemeral=True)
            return
        is_admin = interaction.user.id in self.bot.settings.admin_ids
        if w.discord_id != interaction.user.id and not is_admin:
            await interaction.followup.send("你只能刪除自己的監控任務。", ephemeral=True)
            return
        await self.bot.db.set_watch_status(watch_id, "deleted")
        await interaction.followup.send(f"已刪除監控：{await self._describe(w)}", ephemeral=True)

    @app_commands.command(name="check", description="手動即時檢查一筆監控目前的車次與狀態")
    @app_commands.describe(watch_id="選擇要立即檢查的監控")
    @app_commands.autocomplete(watch_id=watch_autocomplete("active", "paused"))
    async def check(self, interaction: discord.Interaction, watch_id: int) -> None:
        await interaction.response.defer(ephemeral=True)
        await self._ensure_caller(interaction)
        w = await self.bot.db.get_watch(watch_id)
        if not w:
            await interaction.followup.send(f"找不到監控 `#{watch_id}`。", ephemeral=True)
            return
        is_admin = interaction.user.id in self.bot.settings.admin_ids
        if w.discord_id != interaction.user.id and not is_admin:
            await interaction.followup.send("你只能查詢自己的監控任務。", ephemeral=True)
            return

        try:
            offers = await self.bot.watch_scheduler.check_watch(w)
        except TDXError as exc:
            await interaction.followup.send(f"查詢失敗：{exc}", ephemeral=True)
            return

        matched = [o for o in offers if w.matches_offer(o)]
        oname = await self.bot.db.get_station_name(w.rail, w.origin_id)
        dname = await self.bot.db.get_station_name(w.rail, w.dest_id)

        if not matched:
            await interaction.followup.send(
                f"查無符合 `#{w.id}`（{w.rail.label} {oname}→{dname} {w.travel_date} {w.time_start}-{w.time_end}）的車次。",
                ephemeral=True,
            )
            return

        lines: list[str] = []
        for o in matched[:15]:
            st = o.status_for_cabin(w.cabin_class)
            t_txt = f"{o.dep_time}→{o.arr_time}" if o.dep_time else "時刻請見官網"
            lines.append(f"{st.emoji} **{o.train_no}**（{o.train_type_name}）｜`{t_txt}`｜**{st.label}**")

        embed = discord.Embed(
            title=f"🔎 監控 #{w.id}｜{w.rail.label} {oname} → {dname}",
            description="\n".join(lines),
            color=discord.Color.blue(),
        )
        if len(matched) > 15:
            embed.set_footer(text=f"共 {len(matched)} 班符合，僅顯示前 15 班。")
        elif w.rail is Rail.TRA:
            embed.set_footer(text="僅列對號車；區間車免訂位，不在餘位資料內。")

        url = THSR_BOOKING_URL if w.rail is Rail.THSR else TRA_BOOKING_URL
        view = build_booking_view(url, f"開啟{w.rail.label}官方查詢／訂票頁")
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(WatchCog(bot))
