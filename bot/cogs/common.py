from __future__ import annotations

import re
from datetime import datetime

import discord
from discord import app_commands

from bot.models import Rail
from bot.station_groups import match_areas, tra_areas
from config import TAIPEI_TZ

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

RAIL_CHOICES = [
    app_commands.Choice(name="高鐵 (THSR)", value="THSR"),
    app_commands.Choice(name="台鐵 (TRA)", value="TRA"),
]

CABIN_CHOICES = [
    app_commands.Choice(name="標準車廂", value=1),
    app_commands.Choice(name="商務車廂（僅高鐵）", value=2),
]


def parse_rail(value: str) -> Rail:
    return Rail.THSR if value == "THSR" else Rail.TRA


def validate_date(raw: str) -> tuple[str | None, str | None]:
    s = raw.strip()
    if not DATE_RE.match(s):
        return None, "日期格式錯誤，請使用 `YYYY-MM-DD`（例如 `2026-12-31`）。"
    try:
        dt = datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None, "日期無效，請確認月份與日期是否正確。"
    today = datetime.now(TAIPEI_TZ).date()
    if dt < today:
        return None, f"乘車日期不可早於今天（{today.isoformat()}）。"
    return s, None


def validate_time_window(start: str, end: str) -> tuple[str | None, str | None, str | None]:
    s, e = start.strip(), end.strip()
    if not TIME_RE.match(s) or not TIME_RE.match(e):
        return None, None, "時間格式錯誤，請使用 `HH:MM`（例如 `08:00` 與 `12:30`）。"
    if s > e:
        return None, None, "起始時間不可晚於結束時間。"
    return s, e, None


def parse_csv_tokens(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [tok.strip() for tok in raw.split(",") if tok.strip()]


# Discord 一次最多顯示 25 個選項；官網每個縣市的車站都在 25 站以內，先選縣市就能全部列出
MAX_CHOICES = 25
THSR_AREA = "高鐵"


def _selected_rail(interaction: discord.Interaction) -> Rail:
    return parse_rail(str(getattr(interaction.namespace, "rail", None) or "THSR"))


async def area_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """列出縣市；輸入支線名稱（例如「內灣」）也找得到。"""
    if _selected_rail(interaction) is Rail.THSR:
        return [app_commands.Choice(name="高鐵不分縣市，請直接選下一欄的車站", value=THSR_AREA)]
    stations = await interaction.client.db.search_stations(Rail.TRA, "", limit=500)
    areas = tra_areas([st.station_id for st in stations])
    return [
        app_commands.Choice(name=f"{name}（{len(areas[name])} 站）", value=name)
        for name in match_areas(areas, current)[:MAX_CHOICES]
    ]


def station_autocomplete(area_param: str):
    """建立車站欄位的選單：依 area_param 欄位選到的縣市列出車站。"""

    async def autocomplete(
        interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        db = interaction.client.db
        rail = _selected_rail(interaction)
        found = await db.search_stations(rail, current, limit=500)
        if rail is Rail.TRA:
            everyone = await db.search_stations(rail, "", limit=500) if current.strip() else found
            areas = tra_areas([st.station_id for st in everyone])
            picked = str(getattr(interaction.namespace, area_param, None) or "")
            matched = match_areas(areas, picked) if picked.strip() else []
            allowed = {sid for name in matched for sid in areas[name]}
            # 輸入的站名不在所選縣市時，改從全部車站找，不讓選單變成空白
            found = [st for st in found if st.station_id in allowed] or found
        return [
            app_commands.Choice(name=f"{st.station_name} ({st.station_id})", value=st.station_id)
            for st in found[:MAX_CHOICES]
        ]

    return autocomplete
