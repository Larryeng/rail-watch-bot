"""車站分區資料：對照台鐵官網「文字站點查詢」的縣市／支線分組。

TDX 的車站清單只有代碼與站名，官網選站介面用的縣市、常用站與支線分組寫在這裡。
新車站不在表內時，會自動歸到代碼最接近的前一站所屬縣市，不會漏掉。
"""

from __future__ import annotations

from typing import Any

from bot.models import Rail, Station

# 官網的縣市順序與所屬車站（台鐵站碼）
TRA_COUNTIES: tuple[tuple[str, str], ...] = (
    ("基隆市", "0900 0910 0920 0930 0940 7361 7390"),
    (
        "新北市",
        "0950 0960 0970 1020 1030 1040 1050 1060 1070 1075 7290 7300 7310 7320 7330 "
        "7331 7332 7333 7334 7335 7336 7350 7360 7362 7380",
    ),
    ("臺北市", "0980 0990 1000 1001 1010"),
    ("桃園市", "1080 1090 1100 1105 1110 1120 1130 1140"),
    ("新竹縣", "1150 1160 1170 1180 1193 1194 1201 1202 1203 1204 1205 1206 1207 1208"),
    ("新竹市", "1190 1191 1192 1210 1220 1230"),
    (
        "苗栗縣",
        "1240 1250 2110 2120 2130 2140 2150 2160 2170 2180 3140 3150 3160 3170 3180 3190",
    ),
    (
        "臺中市",
        "2190 2200 2210 2220 2230 2240 2250 2260 3210 3220 3230 3240 3250 3260 3270 3280 "
        "3290 3300 3310 3320 3330 3340 3350",
    ),
    ("彰化縣", "3360 3370 3380 3390 3400 3410 3420 3430 3431"),
    ("南投縣", "3432 3433 3434 3435 3436"),
    ("雲林縣", "3450 3460 3470 3480 3490"),
    ("嘉義縣", "4050 4060 4090 4100"),
    ("嘉義市", "4070 4080"),
    (
        "臺南市",
        "4110 4120 4130 4140 4150 4160 4170 4180 4190 4200 4210 4220 4250 4260 4270 4271 4272",
    ),
    (
        "高雄市",
        "4290 4300 4310 4320 4330 4340 4350 4360 4370 4380 4390 4400 4410 4420 4430 4440 "
        "4450 4460",
    ),
    (
        "屏東縣",
        "4470 5000 5010 5020 5030 5040 5050 5060 5070 5080 5090 5100 5110 5120 5130 5140 5160",
    ),
    ("臺東縣", "5190 5200 5210 5220 5230 5240 6000 6010 6020 6030 6040 6050 6060 6070"),
    (
        "花蓮縣",
        "6080 6090 6100 6110 6120 6130 6140 6150 6160 6170 6180 6190 6200 6210 6220 6230 "
        "6240 6250 7000 7010 7020 7030 7040 7050 7060",
    ),
    (
        "宜蘭縣",
        "7070 7080 7090 7100 7110 7120 7130 7140 7150 7160 7170 7180 7190 7200 7210 7220 "
        "7230 7240 7250 7260 7270 7280",
    ),
)

# 官網「常用」分頁的車站
TRA_POPULAR = (
    "0900 0930 0980 0990 1000 1010 1020 1040 1080 1100 1210 1250 3160 3230 3300 3360 3390 "
    "3470 4080 4120 4220 4310 4340 4400 5000 5050 6000 6110 7000 7130 7190 7360"
).split()

# 官網「支線」分頁
TRA_LINES: tuple[tuple[str, str], ...] = (
    ("成追線", "2260 3350"),
    ("平溪線", "7330 7331 7332 7333 7334 7335 7336"),
    ("深澳線", "7360 7361 7362"),
    ("六家線", "1193 1194"),
    ("內灣線", "1190 1191 1192 1193 1201 1202 1203 1204 1205 1206 1207 1208"),
    ("集集線", "3430 3431 3432 3433 3434 3435 3436"),
    ("沙崙線", "4270 4271 4272"),
)

# TDX 有列、但官網選站介面不顯示的非一般旅客站；仍可用搜尋找到
TRA_SEARCH_ONLY = frozenset({"5170", "5998", "5999"})


def _tra_groups(ids: list[str]) -> dict[str, Any]:
    present = set(ids)
    county_of = {sid: name for name, raw in TRA_COUNTIES for sid in raw.split()}
    members: dict[str, list[str]] = {name: [] for name, _ in TRA_COUNTIES}
    last_county = TRA_COUNTIES[0][0]
    for sid in sorted(present):
        if sid in TRA_SEARCH_ONLY:
            continue
        last_county = county_of.get(sid, last_county)
        members[last_county].append(sid)

    def keep(sids: list[str]) -> list[str]:
        return [s for s in sids if s in present]

    return {
        "popular": keep(TRA_POPULAR),
        "counties": [{"name": n, "ids": m} for n, m in members.items() if m],
        "lines": [
            {"name": n, "ids": kept} for n, raw in TRA_LINES if (kept := keep(raw.split()))
        ],
    }


def _fold(text: str) -> str:
    return text.strip().replace("臺", "台")


def tra_areas(ids: list[str]) -> dict[str, list[str]]:
    """縣市（在前）與支線（在後）各自包含的車站代碼，順序同官網。"""
    groups = _tra_groups(ids)
    return {g["name"]: g["ids"] for g in (*groups["counties"], *groups["lines"])}


def match_areas(areas: dict[str, list[str]], query: str) -> list[str]:
    """用使用者輸入的文字找縣市或支線；沒輸入時只列縣市（支線可輸入名稱找到）。"""
    q = _fold(query)
    if not q:
        lines = {name for name, _ in TRA_LINES}
        return [name for name in areas if name not in lines]
    exact = [name for name in areas if _fold(name) == q]
    return exact or [name for name in areas if q in _fold(name)]


def build_catalog(tra: list[Station], thsr: list[Station]) -> dict[str, Any]:
    """組出前端選站器要用的完整目錄（雙鐵車站＋分組）。"""
    empty: dict[str, Any] = {"popular": [], "counties": [], "lines": []}
    return {
        Rail.TRA.value: {
            "stations": [[s.station_id, s.station_name] for s in tra],
            **(_tra_groups([s.station_id for s in tra]) if tra else empty),
        },
        Rail.THSR.value: {
            "stations": [[s.station_id, s.station_name] for s in thsr],
            **empty,
        },
    }
