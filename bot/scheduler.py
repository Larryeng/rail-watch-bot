from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, timedelta

import discord
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from bot.adapters.tdx_client import TDXError, TDXNotConfiguredError
from bot.adapters.thsr import THSRAdapter
from bot.adapters.tra import TRAAdapter, split_window, tra_search_url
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

# 額度不夠時，台鐵近兩日的檢查最慢放寬到這個間隔（分鐘）
TRA_SLOWEST_MIN = 30
# 目前的監控最多動用本月剩餘額度的一半，其餘留給高鐵、手動檢查與之後新增的監控
TRA_QUOTA_SHARE = 0.5
# (乘車日前幾天起, 間隔倍數)：越接近乘車日查得越密
TRA_TIERS = ((1, 1), (7, 4), (math.inf, 12))
# Discord 嵌入訊息內文上限為 4096 字，留一點餘裕；超過就分成多則
ALERT_PAGE_CHARS = 3800


def build_booking_view(url: str, label: str = "前往官方訂票／查餘位") -> discord.ui.View:
    view = discord.ui.View()
    if url:
        view.add_item(discord.ui.Button(label=label, url=url, style=discord.ButtonStyle.link))
    return view


def paginate_lines(lines: list[str], limit: int = ALERT_PAGE_CHARS) -> list[str]:
    """把多行文字分頁，每頁不超過 limit 字，且不會把一行切成兩半。"""
    pages: list[str] = []
    page = ""
    for line in lines:
        if page and len(page) + 1 + len(line) > limit:
            pages.append(page)
            page = ""
        page = f"{page}\n{line}" if page else line
    pages.append(page)
    return pages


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
        self._last_check: dict[WatchGroupKey, datetime] = {}
        self._fares_tried: dict[tuple[Rail, str, str], date] = {}
        self._background: set[asyncio.Task] = set()
        self.tra_minutes = TRA_SLOWEST_MIN  # 近兩日目前的間隔，由 _plan_tra 依額度更新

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
        # 台鐵：TDX 即時向臺鐵查詢，查得越密越快發現退票；每分鐘看一次哪些路線輪到了
        self.scheduler.add_job(
            self.poll_tra,
            IntervalTrigger(minutes=1, timezone=TAIPEI_TZ),
            id="tra",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(TAIPEI_TZ) + timedelta(seconds=20),  # 等 Discord 先上線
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
            "排程器已啟動：高鐵當日每 %d 分鐘；高鐵未來每日 10:05/16:05/22:05；"
            "台鐵依額度自動調整，最快每 %d 分鐘；每日維護 00:05",
            self.settings.thsr_today_interval_min,
            self.settings.tra_interval_min,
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
        await self._check_groups(groups)

    def tra_interval(self, travel_date: str) -> timedelta:
        days = (date.fromisoformat(travel_date) - datetime.now(TAIPEI_TZ).date()).days
        factor = next(f for limit, f in TRA_TIERS if days <= limit)
        return timedelta(minutes=self.tra_minutes * factor)

    def _tra_demand(
        self, key: WatchGroupKey, watchers: list[WatchRecord], now: datetime
    ) -> tuple[int, float]:
        """回傳 (每次查詢的呼叫數, 近兩日每分鐘查一次時到發車或月底共需的呼叫數)。"""
        start = min(w.time_start for w in watchers)
        end = max(w.time_end for w in watchers)
        cost = len(split_window(start, end))
        trip_day = datetime.fromisoformat(key.travel_date).replace(tzinfo=TAIPEI_TZ)
        month_end = (now.replace(day=1) + timedelta(days=32)).replace(
            day=1, hour=0, minute=0, second=0, microsecond=0
        )
        stop = min(datetime.fromisoformat(f"{key.travel_date}T{end}").replace(tzinfo=TAIPEI_TZ), month_end)
        calls = 0.0
        upper = stop
        for limit, factor in TRA_TIERS:
            tier_start = now if limit == math.inf else max(now, trip_day - timedelta(days=limit))
            calls += max(0.0, (upper - tier_start).total_seconds() / 60) / factor
            upper = min(upper, tier_start)
        return cost, cost * calls

    def _plan_tra(
        self, groups: dict[WatchGroupKey, list[WatchRecord]], used: int, now: datetime
    ) -> int:
        """算出近兩日的檢查間隔：在剩餘額度與每分鐘限流內盡量快。"""
        plans = [self._tra_demand(key, watchers, now) for key, watchers in groups.items()]
        budget = (self.settings.tdx_monthly_calls - used) * TRA_QUOTA_SHARE
        by_quota = sum(calls for _, calls in plans) / budget
        # 每分鐘保留 1 次給手動檢查與高鐵
        by_rate = sum(cost for cost, _ in plans) / max(1, self.settings.tdx_max_req_per_min - 1)
        minutes = math.ceil(max(by_quota, by_rate, self.settings.tra_interval_min))
        return min(minutes, max(TRA_SLOWEST_MIN, self.settings.tra_interval_min))

    async def poll_tra(self) -> None:
        now = datetime.now(TAIPEI_TZ)
        await self.db.expire_past_watches(now.strftime("%Y-%m-%d"))
        groups = await self.db.get_active_groups(Rail.TRA)
        if not groups:
            return
        used = await self.db.get_monthly_tdx_calls()
        if used >= self.settings.tdx_monthly_calls:
            log.warning("本月 TDX 呼叫已達 %d 次上限，暫停台鐵自動查詢", used)
            return
        minutes = self._plan_tra(groups, used, now)
        if minutes != self.tra_minutes:
            log.info("台鐵檢查間隔調整為每 %d 分鐘（本月已用 %d 次）", minutes, used)
            self.tra_minutes = minutes

        slack = timedelta(seconds=20)  # 容許排程觸發的些微誤差
        due = {
            key: watchers
            for key, watchers in groups.items()
            if key not in self._last_check
            or now - self._last_check[key] >= self.tra_interval(key.travel_date) - slack
        }
        if not due:
            return
        await self._check_groups(due)

    async def _check_groups(self, groups: dict[WatchGroupKey, list[WatchRecord]]) -> None:
        log.info("開始檢查 %d 個去重群組", len(groups))
        for key, watchers in groups.items():
            self._last_check[key] = datetime.now(TAIPEI_TZ)
            try:
                await self._warm_fares(key)
                await self.check_group(key, watchers, notify_to=watchers)
            except TDXNotConfiguredError:
                log.warning("尚未設定 TDX 金鑰，略過排程查詢")
                return
            except TDXError as exc:
                log.warning("查詢 %s 失敗：%s", key, exc)
            except Exception:
                log.exception("檢查群組 %s 時發生錯誤", key)

    async def _warm_fares(self, key: WatchGroupKey) -> None:
        """備妥票價快取供首頁與通知標價；每條路線一天最多試一次，失敗不影響餘位檢查。"""
        route = (key.rail, key.origin_id, key.dest_id)
        today = datetime.now(TAIPEI_TZ).date()
        if self._fares_tried.get(route) == today:
            return
        self._fares_tried[route] = today
        try:
            await self.fare_service.get_fares(*route)
        except TDXNotConfiguredError:
            raise
        except TDXError as exc:
            log.warning("取得 %s 票價失敗，暫不標示價格：%s", key, exc)

    def check_new_watch(self, watch: WatchRecord) -> None:
        """新增監控後立刻在背景查第一次，不必等下一輪排程。"""

        async def run() -> None:
            groups = await self.db.get_active_groups(watch.rail)
            if watch.group_key in groups:
                await self._check_groups({watch.group_key: groups[watch.group_key]})

        task = asyncio.create_task(run(), name=f"first-check-{watch.id}")
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def check_watch(self, watch: WatchRecord) -> list[TrainOffer]:
        """手動即時檢查：結果直接回給操作者，同路線的其他人若有座位變化仍會收到通知。"""
        groups = await self.db.get_active_groups(watch.rail)
        others = [w for w in groups.get(watch.group_key, []) if w.id != watch.id]
        return await self.check_group(watch.group_key, [watch], notify_to=others)

    async def check_group(
        self,
        key: WatchGroupKey,
        watchers: list[WatchRecord],
        *,
        notify_to: list[WatchRecord],
    ) -> list[TrainOffer]:
        """查詢單一去重群組、更新快照，並把狀態變好的車次推播給 notify_to。"""
        if key.rail is Rail.THSR:
            offers = await self.thsr.fetch_seat_offers(
                key.origin_id, key.dest_id, key.travel_date
            )
        else:
            start = min(w.time_start for w in watchers)
            end = max(w.time_end for w in watchers)
            now = datetime.now(TAIPEI_TZ)
            if key.travel_date == now.strftime("%Y-%m-%d"):
                start = max(start, now.strftime("%H:%M"))  # 已開走的車不必再查
            offers = await self.tra.fetch_seat_offers(
                key.origin_id, key.dest_id, key.travel_date, start, end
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

        for watch in notify_to:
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
                # 從售完變成有位是真的有人退票，一律通知；冷卻只用來擋其他狀態的重複提醒
                if old_status is not SeatStatus.FULL and not await self.db.can_notify(
                    watch.id, offer.train_no, watch.cooldown_sec
                ):
                    continue
                improved_items.append((offer, old_status, new_status))

            if improved_items:
                await self._send_watch_alert(watch, improved_items)

        # 全部比對通知後再寫入新快照
        await self.db.upsert_snapshots(key, offers)
        return offers

    @staticmethod
    async def _send_pages(
        target: discord.abc.Messageable,
        embeds: list[discord.Embed],
        view: discord.ui.View,
        content: str | None = None,
    ) -> None:
        """依序送出每一頁：只有第一則提及使用者，只有最後一則附訂票按鈕。"""
        for i, embed in enumerate(embeds):
            extra = {"view": view} if i == len(embeds) - 1 else {}
            await target.send(content=content if i == 0 else None, embed=embed, **extra)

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
                # 台鐵各車種票價不同，優先用通知裡第一班車的車種
                train_type = items[0][0].train_type_name
                fare = next((f for f in summaries if f.train_type_label == train_type), summaries[0])
                price_line = f"約 **NT$ {fare.total_price:,}**（{watch.ticket_mix.format_zh()}）"
        except TDXError:
            pass

        adult_fares = await self.fare_service.cached_adult_fares(
            watch.rail, watch.origin_id, watch.dest_id, watch.cabin_class
        )
        # 依「原狀態 → 新狀態」分組，標題只寫一次，才放得下所有車次
        groups: dict[tuple[SeatStatus | None, SeatStatus], list[TrainOffer]] = {}
        for offer, old_st, new_st in items:
            groups.setdefault((old_st, new_st), []).append(offer)
        lines: list[str] = []
        for (old_st, new_st), offers in sorted(groups.items(), key=lambda g: -g[0][1].rank):
            old_txt = f"原本{old_st.label}" if old_st else "首次檢查"
            if lines:
                lines.append("")
            lines.append(f"{new_st.emoji} **{new_st.label}**｜{len(offers)} 班（{old_txt}）")
            for offer in offers:
                time_txt = f"{offer.dep_time} → {offer.arr_time}" if offer.dep_time else "時刻請見官網"
                # 高鐵只有一種車，不必每行重複車種
                type_txt = f" {offer.train_type_name}" if watch.rail is Rail.TRA else ""
                line = f"**{offer.train_no} 次**{type_txt}｜{time_txt}"
                price = self.fare_service.price_train(offer, adult_fares)
                if price and price.student_price is not None:
                    line += f"｜大學生 {price.student_label} **${price.student_price:,}**"
                lines.append(line)

        if watch.rail is Rail.TRA:
            url = tra_search_url(
                watch.origin_id,
                origin_name,
                watch.dest_id,
                dest_name,
                watch.travel_date,
                watch.time_start,
                watch.time_end,
            )
            link_text = "開啟台鐵官網，查看這些車次並訂票"
        else:
            url = items[0][0].booking_url
            link_text = f"開啟{watch.rail.label}官方訂票頁"

        pages = paginate_lines(lines)
        embeds: list[discord.Embed] = []
        for no, page in enumerate(pages, 1):
            suffix = f"（{no}/{len(pages)}）" if len(pages) > 1 else ""
            embeds.append(
                discord.Embed(
                    title=f"🚄 {watch.rail.label}餘位提醒｜{origin_name} → {dest_name}{suffix}",
                    url=url or None,
                    description=page,
                    color=discord.Color.green(),
                    timestamp=datetime.now(TAIPEI_TZ),
                )
            )
        last = embeds[-1]
        last.add_field(name="乘車日期", value=watch.travel_date, inline=True)
        last.add_field(name="艙等", value=cabin_label, inline=True)
        last.add_field(name="預估總價", value=price_line, inline=False)
        if url:
            last.add_field(name="訂票網站", value=f"[{link_text}]({url})", inline=False)
        last.set_footer(text=f"監控 ID #{watch.id}｜僅供狀態提醒，請至官方頁面完成購票")
        view = build_booking_view(url, link_text)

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
                    await self._send_pages(ch, embeds, view, content=f"<@{watch.discord_id}>")
                    delivered = True
                except discord.HTTPException as exc:
                    log.warning("頻道通知失敗 (ch=%s): %s", target_channel_id, exc)

        if not delivered:
            try:
                user = self.bot.get_user(watch.discord_id) or await self.bot.fetch_user(watch.discord_id)
                await self._send_pages(user, embeds, view)
                delivered = True
            except discord.HTTPException as exc:
                log.warning("DM 通知失敗 (user=%s): %s", watch.discord_id, exc)

        if delivered:
            for offer, old_st, new_st in items:
                await self.db.record_notification(watch.id, offer.train_no, old_st, new_st)
