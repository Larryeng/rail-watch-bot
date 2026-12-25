from __future__ import annotations

import logging
from datetime import datetime

import discord
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from bot.adapters.tdx_client import TDXError, TDXNotConfiguredError
from bot.adapters.thsr import THSRAdapter
from bot.adapters.tra import TRAAdapter
from bot.db import Database
from bot.fare_service import FareService
from bot.models import (
    CABIN_CLASS_LABELS,
    Rail,
    SeatStatus,
    TrainOffer,
    WatchGroupKey,
    WatchRecord,
    is_improved,
)
from config import TAIPEI_TZ, Settings

log = logging.getLogger(__name__)


def build_booking_view(url: str, label: str = "前往官方訂票／查餘位") -> discord.ui.View:
    view = discord.ui.View()
    if url:
        view.add_item(discord.ui.Button(label=label, url=url, style=discord.ButtonStyle.link))
    return view


class WatchScheduler:
    """負責去重輪詢、快照比對與狀態變化通知。"""

    def __init__(
        self,
        bot: discord.Client | None,
        settings: Settings,
        db: Database,
        thsr: THSRAdapter,
        tra: TRAAdapter,
        fare_service: FareService,
    ) -> None:
        self.bot = bot
        self.settings = settings
        self.db = db
        self.thsr = thsr
        self.tra = tra
        self.fare_service = fare_service
        self.scheduler = AsyncIOScheduler(timezone=TAIPEI_TZ)

    def start(self) -> None:
        # 高鐵當日 (D)：配合官方每 10 分鐘更新一次
        self.scheduler.add_job(
            self.poll_thsr_today,
            IntervalTrigger(minutes=self.settings.thsr_today_interval_min, timezone=TAIPEI_TZ),
            id="thsr_today",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # 高鐵未來 (D+1~D+27)：官方 10:00、16:00、22:00 更新，延後 5 分鐘查詢
        self.scheduler.add_job(
            self.poll_thsr_future,
            CronTrigger(hour="10,16,22", minute=5, timezone=TAIPEI_TZ),
            id="thsr_future",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # 每日維護：標記過期監控 + 更新過期車站清單
        self.scheduler.add_job(
            self.daily_maintenance,
            CronTrigger(hour=0, minute=5, timezone=TAIPEI_TZ),
            id="daily_maintenance",
            replace_existing=True,
            max_instances=1,
        )
        self.scheduler.start()
        log.info(
            "排程器已啟動：高鐵當日每 %d 分鐘；高鐵未來每日 10:05/16:05/22:05；每日維護 00:05",
            self.settings.thsr_today_interval_min,
        )

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    async def daily_maintenance(self) -> None:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        expired = await self.db.expire_past_watches(today_str)
        if expired:
            log.info("每日維護：已將 %d 筆過期監控標記為 expired", expired)
        try:
            await self.fare_service.ensure_stations(force=False)
        except TDXError as exc:
            log.warning("每日維護更新車站失敗：%s", exc)

    async def poll_thsr_today(self) -> None:
        await self._poll_thsr(today_only=True, future_only=False)

    async def poll_thsr_future(self) -> None:
        await self._poll_thsr(today_only=False, future_only=True)

    async def _poll_thsr(self, *, today_only: bool, future_only: bool) -> None:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        await self.db.expire_past_watches(today_str)

        groups = await self.db.get_active_groups(
            Rail.THSR, today_only=today_only, future_only=future_only
        )
        if not groups:
            return
        log.info("開始檢查高鐵去重群組（共 %d 組）", len(groups))
        for key, watchers in groups.items():
            try:
                await self.check_group(key, watchers, notify=True)
            except TDXNotConfiguredError:
                log.warning("尚未設定 TDX 金鑰，略過高鐵排程查詢")
                return
            except Exception as exc:
                log.exception("檢查高鐵群組 %s 失敗：%s", key, exc)

    async def check_group(
        self,
        key: WatchGroupKey,
        watchers: list[WatchRecord],
        *,
        notify: bool = True,
    ) -> list[TrainOffer]:
        """查詢單一去重群組；若 notify=True 則針對狀態變好的車次推播給訂閱者。"""
        if key.rail is Rail.THSR:
            offers = await self.thsr.fetch_seat_offers(
                key.origin_id, key.dest_id, key.travel_date
            )
        else:
            offers = await self.tra.fetch_seat_offers(
                key.origin_id, key.dest_id, key.travel_date
            )

        if not offers:
            return []

        # 先取出所有車次的舊狀態，避免邊更新邊比對導致同群組其他訂閱者漏收通知
        prev_map: dict[str, tuple[SeatStatus, SeatStatus] | None] = {}
        snaps = await self.db.get_group_snapshots(key)
        for offer in offers:
            snap = snaps.get(offer.train_no)
            prev_map[offer.train_no] = (
                (SeatStatus(snap["std_status"]), SeatStatus(snap["biz_status"])) if snap else None
            )

        if notify and key.rail is Rail.THSR:
            for watch in watchers:
                improved_items: list[tuple[TrainOffer, SeatStatus | None, SeatStatus]] = []
                for offer in offers:
                    if not watch.matches_offer(offer):
                        continue
                    prev_pair = prev_map.get(offer.train_no)
                    old_status = (
                        prev_pair[1] if (prev_pair and watch.cabin_class == 2) else (prev_pair[0] if prev_pair else None)
                    )
                    new_status = offer.status_for_cabin(watch.cabin_class)
                    if not is_improved(old_status, new_status):
                        continue
                    if not await self.db.can_notify(watch.id, offer.train_no, watch.cooldown_sec):
                        continue
                    improved_items.append((offer, old_status, new_status))

                if improved_items:
                    await self._send_watch_alert(watch, improved_items)

        # 全部比對通知後再寫入新快照
        await self.db.upsert_snapshots(key, offers)
        return offers

    async def _send_watch_alert(
        self,
        watch: WatchRecord,
        items: list[tuple[TrainOffer, SeatStatus | None, SeatStatus]],
    ) -> None:
        origin_name = await self.db.get_station_name(watch.rail, watch.origin_id)
        dest_name = await self.db.get_station_name(watch.rail, watch.dest_id)
        cabin_label = CABIN_CLASS_LABELS.get(watch.cabin_class, "標準車廂")

        # 試算總價（走本地快取，幾乎零成本）
        price_line = "尚未取得票價快取"
        try:
            summaries = await self.fare_service.calculate_mix(
                watch.rail, watch.origin_id, watch.dest_id, watch.ticket_mix, watch.cabin_class
            )
            if summaries:
                price_line = f"約 **NT$ {summaries[0].total_price:,}**（{watch.ticket_mix.format_zh()}）"
        except TDXError:
            pass

        lines: list[str] = []
        for offer, old_st, new_st in items[:10]:
            old_txt = old_st.label if old_st else "首次檢查"
            time_txt = f"{offer.dep_time} → {offer.arr_time}" if offer.dep_time else "時刻請見官網"
            lines.append(
                f"{new_st.emoji} **{offer.train_no} 次**｜{time_txt}\n"
                f"　狀態：`{old_txt}` → **`{new_st.label}`**"
            )
        if len(items) > 10:
            lines.append(f"…另有 {len(items) - 10} 班符合條件，請直接前往官網查看。")

        embed = discord.Embed(
            title=f"🚄 {watch.rail.label}餘位提醒｜{origin_name} → {dest_name}",
            description="\n".join(lines),
            color=discord.Color.green(),
            timestamp=datetime.now(TAIPEI_TZ),
        )
        embed.add_field(name="乘車日期", value=watch.travel_date, inline=True)
        embed.add_field(name="艙等", value=cabin_label, inline=True)
        embed.add_field(name="預估總價", value=price_line, inline=False)
        embed.set_footer(text=f"監控 ID #{watch.id}｜僅供狀態提醒，請至官方頁面完成購票")

        url = items[0][0].booking_url
        view = build_booking_view(url, f"開啟{watch.rail.label}官方訂票頁")

        user_row = await self.db.get_user(watch.discord_id)
        if watch.target_channel:
            target_channel_id = watch.target_channel
        elif user_row and user_row["notify_mode"] == "channel":
            target_channel_id = user_row["notify_channel"] or self.settings.default_notify_channel_id
        elif user_row and user_row["notify_mode"] == "dm":
            target_channel_id = None
        else:
            target_channel_id = self.settings.default_notify_channel_id

        delivered = False
        if self.bot is None:
            log.info("Discord Bot 未啟用，跳過推播（watch=#%d，%d 班狀態改善）", watch.id, len(items))
            for offer, old_st, new_st in items:
                await self.db.record_notification(watch.id, offer.train_no, old_st, new_st)
            return

        if target_channel_id:
            ch = self.bot.get_channel(target_channel_id)
            if ch is None:
                try:
                    ch = await self.bot.fetch_channel(target_channel_id)
                except discord.HTTPException:
                    ch = None
            if isinstance(ch, discord.abc.Messageable):
                try:
                    await ch.send(content=f"<@{watch.discord_id}>", embed=embed, view=view)
                    delivered = True
                except discord.HTTPException as exc:
                    log.warning("頻道通知失敗 (ch=%s): %s", target_channel_id, exc)

        if not delivered:
            try:
                user = self.bot.get_user(watch.discord_id) or await self.bot.fetch_user(watch.discord_id)
                await user.send(embed=embed, view=view)
                delivered = True
            except discord.HTTPException as exc:
                log.warning("DM 通知失敗 (user=%s): %s", watch.discord_id, exc)

        if delivered:
            for offer, old_st, new_st in items:
                await self.db.record_notification(watch.id, offer.train_no, old_st, new_st)
