from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from bot.adapters.tdx_client import TDXClient
from bot.models import (
    FareRow,
    Rail,
    Station,
    TrainOffer,
    TRA_TRAIN_TYPE_LABELS,
    map_seat_code,
)

log = logging.getLogger(__name__)

TRA_BOOKING_URL = "https://tip.railway.gov.tw/tra-tip-web/tip/tip001/tip121/query"
TRA_SEARCH_URL = "https://tip.railway.gov.tw/tra-tip-web/tip/tip001/tip112/querybytime"

# TDX 限制單次餘位查詢的時間區段不可超過 8 小時
SEAT_WINDOW_MAX = timedelta(hours=8)


def tra_search_url(
    origin_id: str,
    origin_name: str,
    dest_id: str,
    dest_name: str,
    travel_date: str,
    time_start: str,
    time_end: str,
) -> str:
    """台鐵官網的車次查詢結果頁：已帶入日期、起訖站與時段，只列對號車，每班都有訂票按鈕。"""
    query = {
        "rideDate": travel_date.replace("-", "/"),
        "startStation": f"{origin_id}-{origin_name}",
        "endStation": f"{dest_id}-{dest_name}",
        "transfer": "ONE",
        "startOrEndTime": "true",
        "startTime": time_start,
        "endTime": time_end,
        "trainTypeList": "RESERVED_TRAIN",
    }
    return f"{TRA_SEARCH_URL}?{urlencode(query, safe='/:')}"


def split_window(start: str, end: str) -> list[tuple[str, str]]:
    """把 HH:MM 時段切成數段、每段不超過 8 小時，回傳 [(HHMM, HHMM), ...]。"""
    cur, last = datetime.strptime(start, "%H:%M"), datetime.strptime(end, "%H:%M")
    minute = timedelta(minutes=1)
    parts: list[tuple[str, str]] = []
    while cur <= last:
        stop = min(cur + SEAT_WINDOW_MAX - minute, last)
        parts.append((cur.strftime("%H%M"), stop.strftime("%H%M")))
        cur = stop + minute
    return parts


class TRAAdapter:
    """台鐵 TDX v3 Adapter：車站、票價與對號車即時餘位，全部來自官方開放資料。"""

    rail = Rail.TRA

    def __init__(self, tdx: TDXClient) -> None:
        self.tdx = tdx

    async def fetch_stations(self) -> list[Station]:
        data: Any = await self.tdx.get_json("/v3/Rail/TRA/Station")
        items = data.get("Stations", []) if isinstance(data, dict) else (data or [])
        stations: list[Station] = []
        for item in items:
            sid = str(item.get("StationID", "")).strip()
            name_obj = item.get("StationName") or {}
            sname = str(name_obj.get("Zh_tw") or "").strip()
            if sid and sname:
                stations.append(Station(Rail.TRA, sid, sname))
        return stations

    async def fetch_fares(self, origin_id: str, dest_id: str) -> list[FareRow]:
        data: Any = await self.tdx.get_json(
            f"/v3/Rail/TRA/ODFare/{origin_id}/to/{dest_id}"
        )
        items = data.get("ODFares", []) if isinstance(data, dict) else (data or [])
        # 每個車種都有順行與逆行（繞島另一側）兩個價格，取較低者才是一般搭乘方向的票價
        cheapest: dict[tuple[int, int, int, int], FareRow] = {}
        for item in items:
            train_type = int(item.get("TrainType", 0))
            for fare in item.get("Fares") or []:
                price = fare.get("Price")
                if price is None:
                    continue
                row = FareRow(
                    rail=Rail.TRA,
                    origin_id=origin_id,
                    dest_id=dest_id,
                    train_type=train_type,
                    ticket_type=int(fare.get("TicketType", 1)),
                    fare_class=int(fare.get("FareClass", 1)),
                    cabin_class=int(fare.get("CabinClass", 1)),
                    price=int(price),
                    distance=float(item.get("TravelDistance") or 0),
                )
                key = (row.train_type, row.ticket_type, row.fare_class, row.cabin_class)
                if key not in cheapest or row.price < cheapest[key].price:
                    cheapest[key] = row
        return list(cheapest.values())

    async def fetch_seat_offers(
        self,
        origin_id: str,
        dest_id: str,
        travel_date: str,
        time_start: str = "00:00",
        time_end: str = "23:59",
    ) -> list[TrainOffer]:
        """查詢指定日期、起訖站與出發時段的對號車餘位（區間車免訂位，不在資料內）。"""
        offers: dict[str, TrainOffer] = {}
        for start, end in split_window(time_start, time_end):
            data: Any = await self.tdx.get_json(
                f"/v3/Rail/TRA/AvailableSeatStatus/TrainDate/{travel_date}"
                f"/OD/{origin_id}/to/{dest_id}/DepartureTime/{start}/to/{end}",
                {"$top": 300},
            )
            for item in (data or {}).get("AvailableSeatStatuses") or []:
                train_no = str(item.get("TrainNo", "")).strip()
                if not train_no:
                    continue
                type_code = str(item.get("TrainTypeCode", "")).strip()
                offers[train_no] = TrainOffer(
                    rail=Rail.TRA,
                    origin_id=origin_id,
                    dest_id=dest_id,
                    travel_date=travel_date,
                    train_no=train_no,
                    train_type_name=TRA_TRAIN_TYPE_LABELS.get(type_code, "台鐵列車"),
                    dep_time=str(item.get("DepartureTime") or "").strip()[:5],
                    arr_time=str(item.get("ArrivalTime") or "").strip()[:5],
                    std_status=map_seat_code(item.get("StandardSeatStatus")),
                    biz_status=map_seat_code(item.get("BusinessSeatStatus")),
                    booking_url=TRA_BOOKING_URL,
                )
        return sorted(offers.values(), key=lambda o: (o.dep_time or "99:99", o.train_no))
