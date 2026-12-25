from __future__ import annotations

import logging
import time
from typing import Any

from bot.adapters.tdx_client import TDXClient
from bot.models import FareRow, Rail, SeatStatus, Station, TrainOffer, map_thsr_seat_code

log = logging.getLogger(__name__)

THSR_BOOKING_URL = "https://irs.thsrc.com.tw/IMINT/"
# 時刻表一天內幾乎不變；快取後每次查餘位只需 1 次 TDX 呼叫（原本 2 次）
TIMETABLE_TTL_SEC = 3600.0


class THSRAdapter:
    """高鐵 TDX v2 Adapter（支援車站、票價、時刻表與對號座餘位狀態）。"""

    rail = Rail.THSR

    def __init__(self, tdx: TDXClient) -> None:
        self.tdx = tdx
        self._timetables: dict[
            tuple[str, str, str], tuple[float, dict[str, tuple[str, str]]]
        ] = {}

    async def fetch_stations(self) -> list[Station]:
        data = await self.tdx.get_json("/v2/Rail/THSR/Station")
        stations: list[Station] = []
        for item in data if isinstance(data, list) else []:
            sid = str(item.get("StationID", "")).strip()
            name_obj = item.get("StationName") or {}
            sname = str(name_obj.get("Zh_tw") or "").strip()
            if sid and sname:
                stations.append(Station(Rail.THSR, sid, sname))
        return stations

    async def fetch_fares(self, origin_id: str, dest_id: str) -> list[FareRow]:
        data = await self.tdx.get_json(
            f"/v2/Rail/THSR/ODFare/{origin_id}/to/{dest_id}"
        )
        rows: list[FareRow] = []
        for item in data if isinstance(data, list) else []:
            for fare in item.get("Fares") or []:
                price = fare.get("Price")
                if price is None:
                    continue
                rows.append(
                    FareRow(
                        rail=Rail.THSR,
                        origin_id=origin_id,
                        dest_id=dest_id,
                        train_type=0,
                        ticket_type=int(fare.get("TicketType", 1)),
                        fare_class=int(fare.get("FareClass", 1)),
                        cabin_class=int(fare.get("CabinClass", 1)),
                        price=int(price),
                    )
                )
        return rows

    async def fetch_timetable(
        self, origin_id: str, dest_id: str, travel_date: str
    ) -> dict[str, tuple[str, str]]:
        """回傳 {train_no: (dep_time, arr_time)}。"""
        data = await self.tdx.get_json(
            f"/v2/Rail/THSR/DailyTimetable/OD/{origin_id}/to/{dest_id}/{travel_date}"
        )
        result: dict[str, tuple[str, str]] = {}
        for item in data if isinstance(data, list) else []:
            info = item.get("DailyTrainInfo") or {}
            train_no = str(info.get("TrainNo", "")).strip()
            origin_stop = item.get("OriginStopTime") or {}
            dest_stop = item.get("DestinationStopTime") or {}
            dep = str(origin_stop.get("DepartureTime", "")).strip()[:5]
            arr = str(dest_stop.get("ArrivalTime", "")).strip()[:5]
            if train_no:
                result[train_no] = (dep, arr)
        return result

    async def _get_timetable(
        self, origin_id: str, dest_id: str, travel_date: str, train_nos: set[str]
    ) -> dict[str, tuple[str, str]]:
        """取得時刻表（記憶體快取）；若出現快取裡沒有的車次（加班車）就立即重抓。"""
        key = (origin_id, dest_id, travel_date)
        now = time.monotonic()
        cached = self._timetables.get(key)
        if cached and now - cached[0] < TIMETABLE_TTL_SEC and train_nos <= cached[1].keys():
            return cached[1]
        timetable = await self.fetch_timetable(origin_id, dest_id, travel_date)
        self._timetables = {
            k: v for k, v in self._timetables.items() if now - v[0] < TIMETABLE_TTL_SEC
        }
        if timetable:
            self._timetables[key] = (now, timetable)
        return timetable

    async def fetch_seat_offers(
        self,
        origin_id: str,
        dest_id: str,
        travel_date: str,
        *,
        timetable: dict[str, tuple[str, str]] | None = None,
    ) -> list[TrainOffer]:
        """查詢高鐵指定日期與起訖站的對號座餘位狀態。"""
        seat_data: Any = await self.tdx.get_json(
            f"/v2/Rail/THSR/AvailableSeatStatus/Train/OD/{origin_id}/to/{dest_id}/TrainDate/{travel_date}"
        )
        # 防禦性解析：TDX 不同版本可能回傳 list 或 {"AvailableSeats": [...]}
        if isinstance(seat_data, dict):
            entries = seat_data.get("AvailableSeats") or seat_data.get("TrainSeats") or []
        elif isinstance(seat_data, list):
            entries = seat_data
        else:
            entries = []

        if timetable is None:
            train_nos = {str(e.get("TrainNo", "")).strip() for e in entries} - {""}
            timetable = await self._get_timetable(origin_id, dest_id, travel_date, train_nos)

        offers: list[TrainOffer] = []
        for item in entries:
            train_no = str(item.get("TrainNo", "")).strip()
            if not train_no:
                continue

            std_raw, biz_raw = self._extract_status_codes(item)
            std_status = map_thsr_seat_code(std_raw)
            biz_status = map_thsr_seat_code(biz_raw)
            dep, arr = timetable.get(train_no, ("", ""))

            offers.append(
                TrainOffer(
                    rail=Rail.THSR,
                    origin_id=origin_id,
                    dest_id=dest_id,
                    travel_date=travel_date,
                    train_no=train_no,
                    train_type_name="高鐵",
                    dep_time=dep,
                    arr_time=arr,
                    std_status=std_status,
                    biz_status=biz_status,
                    booking_url=THSR_BOOKING_URL,
                )
            )

        # 依出發時間排序
        offers.sort(key=lambda o: (o.dep_time or "99:99", o.train_no))
        return offers

    @staticmethod
    def _extract_status_codes(item: dict[str, Any]) -> tuple[str | None, str | None]:
        """兼容 TDX 直接欄位或嵌套結構的狀態代碼解析。"""
        std_raw = item.get("StandardSeatStatus") or item.get("StdSeatStatus")
        biz_raw = item.get("BusinessSeatStatus") or item.get("BizSeatStatus")
        if std_raw is not None or biz_raw is not None:
            return std_raw, biz_raw

        # 若回傳包含 StopStations（依站序呈現），取第一站作為起始狀態保守判斷
        stop_stations = item.get("StopStations")
        if isinstance(stop_stations, list) and stop_stations:
            first = stop_stations[0]
            return (
                first.get("StandardSeatStatus") or first.get("StdSeatStatus"),
                first.get("BusinessSeatStatus") or first.get("BizSeatStatus"),
            )
        return None, None
