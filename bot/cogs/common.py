from __future__ import annotations

import re
from datetime import datetime

import discord
from discord import app_commands

from bot.models import Rail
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


async def station_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    bot = interaction.client
    rail_raw = getattr(interaction.namespace, "rail", None) or "THSR"
    rail = parse_rail(str(rail_raw))
    stations = await bot.db.search_stations(rail, current, limit=25)
    return [
        app_commands.Choice(name=f"{st.station_name} ({st.station_id})", value=st.station_id)
        for st in stations
    ]
