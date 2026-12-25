from __future__ import annotations

import logging
from typing import Any

from bot.adapters.tdx_client import TDXClient
from bot.models import FareRow, Rail, SeatStatus, Station, TrainOffer, TRA_TRAIN_TYPE_LABELS

log = logging.getLogger(__name__)

TRA_QUERY_URL = "https://tip.railway.gov.tw/tra-tip-web/tip/tip001/tip112/querybytime"


class TRAAdapter:
    """台鐵 TDX v3 Adapter。

    合規設計：
    - 車站、票價、時刻表皆透過官方 TDX v3 API 取得。
    - 由於台鐵官方未開放即時餘票 Open API，預設 `mode='link_only'`，
      提供車次、票價試算與台鐵官方查詢／訂票連結，不做驗證碼破解或自動訂票。
    """

    rail = Rail.TRA

    def __init__(self, tdx: TDXClient, mode: str = "link_only") -> None:
        self.tdx = tdx
        self.mode = mode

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
        rows: list[FareRow] = []
        for item in items:
            train_type = int(item.get("TrainType", 0))
            for fare in item.get("Fares") or []:
                price = fare.get("Price")
                if price is None:
                    continue
                rows.append(
                    FareRow(
                        rail=Rail.TRA,
                        origin_id=origin_id,
                        dest_id=dest_id,
                        train_type=train_type,
                        ticket_type=int(fare.get("TicketType", 1)),
                        fare_class=int(fare.get("FareClass", 1)),
                        cabin_class=int(fare.get("CabinClass", 1)),
                        price=int(price),
                    )
                )
        return rows

    async def fetch_seat_offers(
        self, origin_id: str, dest_id: str, travel_date: str
    ) -> list[TrainOffer]:
        """取得台鐵每日時刻車次（link_only 模式餘位標記為 UNKNOWN 並附官方連結）。"""
        data: Any = await self.tdx.get_json(
            f"/v3/Rail/TRA/DailyTimetable/OD/{origin_id}/to/{dest_id}/{travel_date}"
        )
        items = data.get("TrainTimetables", []) if isinstance(data, dict) else (data or [])
        offers: list[TrainOffer] = []
        for item in items:
            info = item.get("TrainInfo") or {}
            train_no = str(info.get("TrainNo", "")).strip()
            if not train_no:
                continue
            type_name_obj = info.get("TrainTypeName") or {}
            type_name = str(type_name_obj.get("Zh_tw") or "").strip()
            if not type_name:
                type_code = str(info.get("TrainTypeCode", "")).strip()
                type_name = TRA_TRAIN_TYPE_LABELS.get(type_code, "台鐵列車")

            stop_times = item.get("StopTimes") or []
            dep = ""
            arr = ""
            if len(stop_times) >= 2:
                dep = str(stop_times[0].get("DepartureTime", "")).strip()[:5]
                arr = str(stop_times[-1].get("ArrivalTime", "")).strip()[:5]
            elif len(stop_times) == 1:
                dep = str(stop_times[0].get("DepartureTime", "")).strip()[:5]

            offers.append(
                TrainOffer(
                    rail=Rail.TRA,
                    origin_id=origin_id,
                    dest_id=dest_id,
                    travel_date=travel_date,
                    train_no=train_no,
                    train_type_name=type_name,
                    dep_time=dep,
                    arr_time=arr,
                    std_status=SeatStatus.UNKNOWN,
                    biz_status=SeatStatus.UNKNOWN,
                    booking_url=TRA_QUERY_URL,
                )
            )

        offers.sort(key=lambda o: (o.dep_time or "99:99", o.train_no))
        return offers
