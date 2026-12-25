from __future__ import annotations

import logging
from dataclasses import dataclass

from bot.adapters.thsr import THSRAdapter
from bot.adapters.tra import TRAAdapter
from bot.db import Database
from bot.models import FareRow, Rail, TicketMix, TrainOffer, TRA_TRAIN_TYPE_LABELS
from bot.student_discount import thsr_student_prices, tra_discount, tra_student_price

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FareSummary:
    train_type_label: str
    cabin_class: int
    unit_prices: dict[str, int]
    total_price: int
    notes: list[str]


@dataclass(frozen=True)
class TrainPrice:
    """單一車次的全票票價；有大學生優惠時附上折扣與折扣後票價。"""

    full: int
    student_label: str | None = None
    student_price: int | None = None


class FareService:
    """整合雙鐵車站與票價快取，提供票種組合總價試算。"""

    def __init__(
        self,
        db: Database,
        tra: TRAAdapter,
        thsr: THSRAdapter,
        fare_cache_ttl_days: int = 30,
        station_cache_ttl_days: int = 7,
    ) -> None:
        self.db = db
        self.tra = tra
        self.thsr = thsr
        self.fare_cache_ttl_days = fare_cache_ttl_days
        self.station_cache_ttl_days = station_cache_ttl_days

    async def ensure_stations(self, *, force: bool = False) -> dict[str, int]:
        counts: dict[str, int] = {}
        for rail, adapter in ((Rail.THSR, self.thsr), (Rail.TRA, self.tra)):
            if not force and await self.db.stations_fresh(rail, self.station_cache_ttl_days):
                continue
            stations = await adapter.fetch_stations()
            if stations:
                await self.db.replace_stations(rail, stations)
                counts[rail.value] = len(stations)
                log.info("已更新 %s 車站清單：%d 站", rail.label, len(stations))
        return counts

    async def get_fares(
        self, rail: Rail, origin_id: str, dest_id: str, *, force: bool = False
    ) -> list[FareRow]:
        if not force:
            cached = await self.db.get_cached_fares(
                rail, origin_id, dest_id, self.fare_cache_ttl_days
            )
            if cached is not None:
                return cached
        adapter = self.thsr if rail is Rail.THSR else self.tra
        fares = await adapter.fetch_fares(origin_id, dest_id)
        if fares:
            await self.db.replace_fares(rail, origin_id, dest_id, fares)
        return fares

    async def cached_adult_fares(
        self, rail: Rail, origin_id: str, dest_id: str, cabin_class: int = 1
    ) -> dict[int, FareRow]:
        """只讀快取的全票單程票價（車種代碼 → 票價），不會呼叫 TDX。"""
        rows = await self.db.get_cached_fares(rail, origin_id, dest_id, self.fare_cache_ttl_days)
        return {
            f.train_type: f
            for f in rows or []
            if f.ticket_type == 1 and f.fare_class == 1 and f.cabin_class == cabin_class
        }

    @staticmethod
    def price_train(offer: TrainOffer, fares: dict[int, FareRow]) -> TrainPrice | None:
        """依車種找出票價，台鐵再對照大學生優惠車次表。"""
        if offer.rail is Rail.THSR:
            fare = fares.get(0)
            return TrainPrice(fare.price) if fare else None
        fare = next(
            (
                f
                for code, f in fares.items()
                if TRA_TRAIN_TYPE_LABELS.get(str(code)) == offer.train_type_name
            ),
            None,
        )
        if fare is None:
            return None
        discount = tra_discount(offer.train_no, offer.travel_date, fare.distance)
        if discount is None:
            return TrainPrice(fare.price)
        return TrainPrice(fare.price, f"{discount}折", tra_student_price(fare.price, discount))

    @staticmethod
    def thsr_student_tiers(fares: dict[int, FareRow]) -> list[dict[str, str | int]]:
        """高鐵標準車廂三種大學生折扣的票價。"""
        return thsr_student_prices(fares[0].price) if 0 in fares else []

    async def calculate_mix(
        self,
        rail: Rail,
        origin_id: str,
        dest_id: str,
        ticket_mix: TicketMix,
        cabin_class: int = 1,
    ) -> list[FareSummary]:
        """依一般票（TicketType=1）計算各車種票種組合總價。"""
        fares = await self.get_fares(rail, origin_id, dest_id)
        if not fares:
            return []

        # 只抓一般單程票（TicketType=1），若該區間無 TicketType=1 則 fallback 全部
        normal_fares = [f for f in fares if f.ticket_type == 1 and f.cabin_class == cabin_class]
        if not normal_fares:
            normal_fares = [f for f in fares if f.cabin_class == cabin_class]
        if not normal_fares:
            return []

        by_train_type: dict[int, dict[int, int]] = {}
        for f in normal_fares:
            by_train_type.setdefault(f.train_type, {})[f.fare_class] = f.price

        summaries: list[FareSummary] = []
        for ttype, class_map in sorted(by_train_type.items()):
            adult_price = class_map.get(1)
            if adult_price is None:
                continue

            notes: list[str] = []
            # 高鐵常見：1 成人 / 2 孩童 / 4 敬老 / 5 愛心
            # 台鐵常見：1 成人 / 3 孩童 / 4 敬老 / 5 愛心
            child_price = class_map.get(3) if rail is Rail.TRA else class_map.get(2)
            if child_price is None:
                child_price = class_map.get(2) or class_map.get(3)
            if child_price is None:
                child_price = adult_price // 2
                if ticket_mix.child:
                    notes.append("孩童票以全票半價估算")

            elder_price = class_map.get(4)
            if elder_price is None:
                elder_price = adult_price // 2
                if ticket_mix.elder:
                    notes.append("敬老票以全票半價估算")

            disabled_price = class_map.get(5)
            if disabled_price is None:
                disabled_price = adult_price // 2
                if ticket_mix.disabled:
                    notes.append("愛心票以全票半價估算")

            total = (
                adult_price * ticket_mix.adult
                + child_price * ticket_mix.child
                + elder_price * ticket_mix.elder
                + disabled_price * ticket_mix.disabled
            )
            if rail is Rail.THSR:
                label = "高鐵"
                notes.append("TDX 為常態固定票價，不含早鳥／大學生優惠")
            else:
                label = TRA_TRAIN_TYPE_LABELS.get(str(ttype), f"車種代碼 {ttype}")

            summaries.append(
                FareSummary(
                    train_type_label=label,
                    cabin_class=cabin_class,
                    unit_prices={
                        "全票": adult_price,
                        "孩童": child_price,
                        "敬老": elder_price,
                        "愛心": disabled_price,
                    },
                    total_price=total,
                    notes=notes,
                )
            )
        return summaries
