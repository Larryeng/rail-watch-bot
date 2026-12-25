from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Rail(str, Enum):
    TRA = "TRA"
    THSR = "THSR"

    @property
    def label(self) -> str:
        return "台鐵" if self is Rail.TRA else "高鐵"


class SeatStatus(str, Enum):
    AVAILABLE = "AVAILABLE"  # 尚有座位
    LIMITED = "LIMITED"      # 座位有限／零星座位
    FULL = "FULL"            # 已售完
    UNKNOWN = "UNKNOWN"      # 來源未提供即時餘位

    @property
    def rank(self) -> int:
        return {
            SeatStatus.UNKNOWN: -1,
            SeatStatus.FULL: 0,
            SeatStatus.LIMITED: 1,
            SeatStatus.AVAILABLE: 2,
        }[self]

    @property
    def label(self) -> str:
        return {
            SeatStatus.AVAILABLE: "尚有座位",
            SeatStatus.LIMITED: "座位有限",
            SeatStatus.FULL: "已售完",
            SeatStatus.UNKNOWN: "請至官網確認",
        }[self]

    @property
    def emoji(self) -> str:
        return {
            SeatStatus.AVAILABLE: "🟢",
            SeatStatus.LIMITED: "🟡",
            SeatStatus.FULL: "🔴",
            SeatStatus.UNKNOWN: "⚪",
        }[self]


def is_improved(old_status: SeatStatus | None, new_status: SeatStatus) -> bool:
    """狀態變好才觸發通知（避免洗版）。"""
    if new_status not in (SeatStatus.AVAILABLE, SeatStatus.LIMITED):
        return False
    if old_status is None or old_status is SeatStatus.UNKNOWN:
        return True
    return new_status.rank > old_status.rank


def map_seat_code(raw: str | None) -> SeatStatus:
    """將 TDX 剩餘座位代碼（高鐵與台鐵共用）轉為統一 SeatStatus。

    TDX 常見代碼：
    - O: 尚有座位
    - L / N: 座位有限（幾近額滿）
    - X: 已無座位（售完）
    """
    if not raw:
        return SeatStatus.UNKNOWN
    code = raw.strip().upper()
    if code == "O":
        return SeatStatus.AVAILABLE
    if code in {"L", "N", "LIMITED"}:
        return SeatStatus.LIMITED
    if code == "X":
        return SeatStatus.FULL
    return SeatStatus.UNKNOWN


# TDX FareClass 常見代碼（台鐵／高鐵共用主要級距）
FARE_CLASS_LABELS: dict[int, str] = {
    1: "全票",
    2: "學生/孩童",
    3: "孩童",
    4: "敬老",
    5: "愛心",
    7: "愛心陪伴",
}

CABIN_CLASS_LABELS: dict[int, str] = {
    1: "標準車廂",
    2: "商務車廂",
    3: "自由座",
}

TICKET_TYPE_LABELS: dict[int, str] = {
    1: "一般票",
    2: "回數票",
    3: "電子票證/定期",
}

# TDX 台鐵常見 TrainTypeCode 對照（非詳盡，作為顯示友善名稱）
TRA_TRAIN_TYPE_LABELS: dict[str, str] = {
    "1": "太魯閣",
    "2": "普悠瑪",
    "3": "自強",
    "4": "莒光",
    "5": "復興",
    "6": "區間",
    "7": "普快",
    "10": "區間快",
    "11": "自強(3000)",
}


@dataclass(frozen=True)
class TicketMix:
    adult: int = 1
    child: int = 0
    elder: int = 0
    disabled: int = 0

    @property
    def total(self) -> int:
        return self.adult + self.child + self.elder + self.disabled

    def to_json(self) -> str:
        return json.dumps(
            {
                "adult": self.adult,
                "child": self.child,
                "elder": self.elder,
                "disabled": self.disabled,
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, raw: str) -> TicketMix:
        data = json.loads(raw) if raw else {}
        return cls(
            adult=max(0, int(data.get("adult", 0))),
            child=max(0, int(data.get("child", 0))),
            elder=max(0, int(data.get("elder", 0))),
            disabled=max(0, int(data.get("disabled", 0))),
        )

    def format_zh(self) -> str:
        parts: list[str] = []
        if self.adult:
            parts.append(f"全票×{self.adult}")
        if self.child:
            parts.append(f"孩童×{self.child}")
        if self.elder:
            parts.append(f"敬老×{self.elder}")
        if self.disabled:
            parts.append(f"愛心×{self.disabled}")
        return "、".join(parts) if parts else "全票×1"


@dataclass(frozen=True)
class Station:
    rail: Rail
    station_id: str
    station_name: str


@dataclass(frozen=True)
class FareRow:
    rail: Rail
    origin_id: str
    dest_id: str
    train_type: int
    ticket_type: int
    fare_class: int
    cabin_class: int
    price: int
    distance: float = 0.0  # 乘車里程（公里），僅台鐵提供


@dataclass(frozen=True)
class TrainOffer:
    rail: Rail
    origin_id: str
    dest_id: str
    travel_date: str
    train_no: str
    train_type_name: str
    dep_time: str
    arr_time: str
    std_status: SeatStatus = SeatStatus.UNKNOWN
    biz_status: SeatStatus = SeatStatus.UNKNOWN
    booking_url: str = ""
    raw_extra: dict[str, Any] = field(default_factory=dict)

    def status_for_cabin(self, cabin_class: int) -> SeatStatus:
        if self.rail is Rail.THSR and cabin_class == 2:
            return self.biz_status
        return self.std_status


@dataclass(frozen=True)
class WatchGroupKey:
    """查詢去重合併的最小鍵值。"""
    rail: Rail
    origin_id: str
    dest_id: str
    travel_date: str


@dataclass(frozen=True)
class WatchRecord:
    id: int
    discord_id: int
    rail: Rail
    origin_id: str
    dest_id: str
    travel_date: str
    time_start: str
    time_end: str
    train_nos: tuple[str, ...]
    train_types: tuple[str, ...]
    cabin_class: int
    ticket_mix: TicketMix
    target_channel: int | None
    status: str
    cooldown_sec: int
    created_at: str

    @property
    def group_key(self) -> WatchGroupKey:
        return WatchGroupKey(
            rail=self.rail,
            origin_id=self.origin_id,
            dest_id=self.dest_id,
            travel_date=self.travel_date,
        )

    def matches_offer(self, offer: TrainOffer) -> bool:
        if self.train_nos and offer.train_no not in self.train_nos:
            return False
        if self.train_types:
            if not any(t in offer.train_type_name for t in self.train_types):
                return False
        if offer.dep_time:
            if offer.dep_time < self.time_start or offer.dep_time > self.time_end:
                return False
        return True
