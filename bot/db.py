from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import aiosqlite

from bot.models import (
    FareRow,
    Rail,
    SeatStatus,
    Station,
    TicketMix,
    TrainOffer,
    WatchGroupKey,
    WatchRecord,
)
from config import TAIPEI_TZ

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    discord_id       INTEGER PRIMARY KEY,
    display_name     TEXT NOT NULL,
    role             TEXT NOT NULL DEFAULT 'member',
    max_watches      INTEGER NOT NULL DEFAULT 5,
    notify_mode      TEXT NOT NULL DEFAULT 'dm',
    notify_channel   INTEGER,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stations (
    rail             TEXT NOT NULL,
    station_id       TEXT NOT NULL,
    station_name     TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    PRIMARY KEY (rail, station_id)
);

CREATE TABLE IF NOT EXISTS fare_cache (
    rail             TEXT NOT NULL,
    origin_id        TEXT NOT NULL,
    dest_id          TEXT NOT NULL,
    train_type       INTEGER NOT NULL DEFAULT 0,
    ticket_type      INTEGER NOT NULL,
    fare_class       INTEGER NOT NULL,
    cabin_class      INTEGER NOT NULL,
    price            INTEGER NOT NULL,
    updated_at       TEXT NOT NULL,
    distance         REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (rail, origin_id, dest_id, train_type, ticket_type, fare_class, cabin_class)
);

CREATE TABLE IF NOT EXISTS watchlists (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    discord_id       INTEGER NOT NULL REFERENCES users(discord_id),
    rail             TEXT NOT NULL,
    origin_id        TEXT NOT NULL,
    dest_id          TEXT NOT NULL,
    travel_date      TEXT NOT NULL,
    time_start       TEXT NOT NULL DEFAULT '00:00',
    time_end         TEXT NOT NULL DEFAULT '23:59',
    train_nos        TEXT NOT NULL DEFAULT '[]',
    train_types      TEXT NOT NULL DEFAULT '[]',
    cabin_class      INTEGER NOT NULL DEFAULT 1,
    ticket_mix       TEXT NOT NULL,
    target_channel   INTEGER,
    status           TEXT NOT NULL DEFAULT 'active',
    cooldown_sec     INTEGER NOT NULL DEFAULT 1800,
    created_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_watch_active_group
ON watchlists (status, rail, origin_id, dest_id, travel_date);

CREATE INDEX IF NOT EXISTS idx_watch_user
ON watchlists (discord_id, status);

CREATE TABLE IF NOT EXISTS seat_snapshots (
    rail             TEXT NOT NULL,
    origin_id        TEXT NOT NULL,
    dest_id          TEXT NOT NULL,
    travel_date      TEXT NOT NULL,
    train_no         TEXT NOT NULL,
    std_status       TEXT NOT NULL,
    biz_status       TEXT NOT NULL,
    checked_at       TEXT NOT NULL,
    dep_time         TEXT NOT NULL DEFAULT '',
    arr_time         TEXT NOT NULL DEFAULT '',
    train_type_name  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (rail, origin_id, dest_id, travel_date, train_no)
);

CREATE TABLE IF NOT EXISTS notifications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id         INTEGER NOT NULL REFERENCES watchlists(id),
    train_no         TEXT NOT NULL,
    old_status       TEXT,
    new_status       TEXT NOT NULL,
    sent_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notif_watch_train
ON notifications (watch_id, train_no, sent_at);

CREATE INDEX IF NOT EXISTS idx_notif_sent
ON notifications (sent_at);

CREATE INDEX IF NOT EXISTS idx_snapshot_checked
ON seat_snapshots (checked_at);

CREATE TABLE IF NOT EXISTS api_state (
    key              TEXT PRIMARY KEY,
    value            TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
"""


def _fold_tai(text: str) -> str:
    """台鐵站名用「臺」、高鐵用「台」；比對時一律視為同一個字。"""
    return text.replace("臺", "台")


def _now_iso() -> str:
    return datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        # WAL 模式下 NORMAL 不會損毀資料庫，且省去每次 commit 的磁碟同步（樹莓派 SD 卡差異明顯）
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(SCHEMA_SQL)
        await self._migrate()
        await self._conn.commit()

    async def _migrate(self) -> None:
        """替舊資料庫補上後來新增的欄位。"""
        async with self.conn.execute("PRAGMA table_info(seat_snapshots)") as cur:
            existing = {r["name"] for r in await cur.fetchall()}
        for col in ("dep_time", "arr_time", "train_type_name"):
            if col not in existing:
                await self.conn.execute(
                    f"ALTER TABLE seat_snapshots ADD COLUMN {col} TEXT NOT NULL DEFAULT ''"
                )
        async with self.conn.execute("PRAGMA table_info(fare_cache)") as cur:
            existing = {r["name"] for r in await cur.fetchall()}
        if "distance" not in existing:
            await self.conn.execute(
                "ALTER TABLE fare_cache ADD COLUMN distance REAL NOT NULL DEFAULT 0"
            )
            await self.conn.execute("DELETE FROM fare_cache")  # 舊快取沒有里程，下次用到再重抓

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected.")
        return self._conn

    # ── Users ────────────────────────────────────────────────────────────
    async def ensure_user(
        self,
        discord_id: int,
        display_name: str,
        default_max_watches: int = 5,
        is_admin: bool = False,
        default_notify_channel_id: int | None = None,
    ) -> dict:
        role = "admin" if is_admin else "member"
        async with self.conn.execute(
            "SELECT * FROM users WHERE discord_id = ?", (discord_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            notify_mode = "channel" if default_notify_channel_id else "dm"
            await self.conn.execute(
                """
                INSERT INTO users (discord_id, display_name, role, max_watches, notify_mode, notify_channel, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    discord_id,
                    display_name,
                    role,
                    default_max_watches,
                    notify_mode,
                    default_notify_channel_id,
                    _now_iso(),
                ),
            )
            await self.conn.commit()
        else:
            if row["display_name"] != display_name or (is_admin and row["role"] != "admin"):
                await self.conn.execute(
                    "UPDATE users SET display_name = ?, role = ? WHERE discord_id = ?",
                    (display_name, role if is_admin else row["role"], discord_id),
                )
                await self.conn.commit()
        async with self.conn.execute(
            "SELECT * FROM users WHERE discord_id = ?", (discord_id,)
        ) as cur:
            return dict(await cur.fetchone())

    async def get_user(self, discord_id: int) -> dict | None:
        async with self.conn.execute(
            "SELECT * FROM users WHERE discord_id = ?", (discord_id,)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def set_user_notify(
        self, discord_id: int, mode: str, channel_id: int | None
    ) -> None:
        await self.conn.execute(
            "UPDATE users SET notify_mode = ?, notify_channel = ? WHERE discord_id = ?",
            (mode, channel_id, discord_id),
        )
        await self.conn.commit()

    async def set_user_max_watches(self, discord_id: int, max_watches: int) -> None:
        await self.conn.execute(
            "UPDATE users SET max_watches = ? WHERE discord_id = ?",
            (max_watches, discord_id),
        )
        await self.conn.commit()

    # ── Stations ─────────────────────────────────────────────────────────
    async def replace_stations(self, rail: Rail, stations: list[Station]) -> None:
        now = _now_iso()
        await self.conn.execute("DELETE FROM stations WHERE rail = ?", (rail.value,))
        await self.conn.executemany(
            """
            INSERT INTO stations (rail, station_id, station_name, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            [(s.rail.value, s.station_id, s.station_name, now) for s in stations],
        )
        await self.conn.commit()

    async def stations_fresh(self, rail: Rail, ttl_days: int) -> bool:
        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt, MAX(updated_at) AS latest FROM stations WHERE rail = ?",
            (rail.value,),
        ) as cur:
            row = await cur.fetchone()
        if not row or row["cnt"] == 0 or not row["latest"]:
            return False
        latest = datetime.fromisoformat(row["latest"])
        return datetime.now(TAIPEI_TZ) - latest < timedelta(days=ttl_days)

    async def search_stations(self, rail: Rail, query: str, limit: int = 25) -> list[Station]:
        q = _fold_tai(query.strip())
        if q:
            like = f"%{q}%"
            sql = """
                SELECT rail, station_id, station_name FROM stations
                WHERE rail = ? AND (REPLACE(station_name, '臺', '台') LIKE ? OR station_id LIKE ?)
                ORDER BY
                    CASE WHEN REPLACE(station_name, '臺', '台') = ? THEN 0
                         WHEN REPLACE(station_name, '臺', '台') LIKE ? THEN 1
                         ELSE 2 END,
                    station_id
                LIMIT ?
            """
            params = (rail.value, like, like, q, f"{q}%", limit)
        else:
            sql = """
                SELECT rail, station_id, station_name FROM stations
                WHERE rail = ?
                ORDER BY station_id
                LIMIT ?
            """
            params = (rail.value, limit)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [Station(Rail(r["rail"]), r["station_id"], r["station_name"]) for r in rows]

    async def resolve_station(self, rail: Rail, id_or_name: str) -> Station | None:
        key = id_or_name.strip()
        async with self.conn.execute(
            """
            SELECT rail, station_id, station_name FROM stations
            WHERE rail = ? AND (station_id = ? OR REPLACE(station_name, '臺', '台') = ?)
            LIMIT 1
            """,
            (rail.value, key, _fold_tai(key)),
        ) as cur:
            row = await cur.fetchone()
        if row:
            return Station(Rail(row["rail"]), row["station_id"], row["station_name"])
        return None

    async def get_station_name(self, rail: Rail, station_id: str) -> str:
        async with self.conn.execute(
            "SELECT station_name FROM stations WHERE rail = ? AND station_id = ?",
            (rail.value, station_id),
        ) as cur:
            row = await cur.fetchone()
        return row["station_name"] if row else station_id

    # ── Fare Cache ───────────────────────────────────────────────────────
    async def get_cached_fares(
        self, rail: Rail, origin_id: str, dest_id: str, ttl_days: int
    ) -> list[FareRow] | None:
        async with self.conn.execute(
            """
            SELECT * FROM fare_cache
            WHERE rail = ? AND origin_id = ? AND dest_id = ?
            """,
            (rail.value, origin_id, dest_id),
        ) as cur:
            rows = await cur.fetchall()
        if not rows:
            return None
        latest = max(datetime.fromisoformat(r["updated_at"]) for r in rows)
        if datetime.now(TAIPEI_TZ) - latest >= timedelta(days=ttl_days):
            return None
        return [
            FareRow(
                rail=Rail(r["rail"]),
                origin_id=r["origin_id"],
                dest_id=r["dest_id"],
                train_type=r["train_type"],
                ticket_type=r["ticket_type"],
                fare_class=r["fare_class"],
                cabin_class=r["cabin_class"],
                price=r["price"],
                distance=r["distance"],
            )
            for r in rows
        ]

    async def replace_fares(
        self, rail: Rail, origin_id: str, dest_id: str, fares: list[FareRow]
    ) -> None:
        now = _now_iso()
        await self.conn.execute(
            "DELETE FROM fare_cache WHERE rail = ? AND origin_id = ? AND dest_id = ?",
            (rail.value, origin_id, dest_id),
        )
        await self.conn.executemany(
            """
            INSERT OR REPLACE INTO fare_cache
            (rail, origin_id, dest_id, train_type, ticket_type, fare_class, cabin_class, price,
             updated_at, distance)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    f.rail.value,
                    f.origin_id,
                    f.dest_id,
                    f.train_type,
                    f.ticket_type,
                    f.fare_class,
                    f.cabin_class,
                    f.price,
                    now,
                    f.distance,
                )
                for f in fares
            ],
        )
        await self.conn.commit()

    async def clear_fare_cache(self) -> int:
        cur = await self.conn.execute("DELETE FROM fare_cache")
        await self.conn.commit()
        return cur.rowcount

    # ── Watchlists ───────────────────────────────────────────────────────
    def _row_to_watch(self, row: aiosqlite.Row) -> WatchRecord:
        return WatchRecord(
            id=row["id"],
            discord_id=row["discord_id"],
            rail=Rail(row["rail"]),
            origin_id=row["origin_id"],
            dest_id=row["dest_id"],
            travel_date=row["travel_date"],
            time_start=row["time_start"],
            time_end=row["time_end"],
            train_nos=tuple(json.loads(row["train_nos"] or "[]")),
            train_types=tuple(json.loads(row["train_types"] or "[]")),
            cabin_class=row["cabin_class"],
            ticket_mix=TicketMix.from_json(row["ticket_mix"]),
            target_channel=row["target_channel"],
            status=row["status"],
            cooldown_sec=row["cooldown_sec"],
            created_at=row["created_at"],
        )

    async def count_active_watches(self, discord_id: int) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM watchlists WHERE discord_id = ? AND status = 'active'",
            (discord_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row["cnt"]) if row else 0

    async def create_watch(
        self,
        discord_id: int,
        rail: Rail,
        origin_id: str,
        dest_id: str,
        travel_date: str,
        time_start: str,
        time_end: str,
        train_nos: list[str],
        train_types: list[str],
        cabin_class: int,
        ticket_mix: TicketMix,
        target_channel: int | None,
        cooldown_sec: int,
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO watchlists (
                discord_id, rail, origin_id, dest_id, travel_date,
                time_start, time_end, train_nos, train_types, cabin_class,
                ticket_mix, target_channel, status, cooldown_sec, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                discord_id,
                rail.value,
                origin_id,
                dest_id,
                travel_date,
                time_start,
                time_end,
                json.dumps(train_nos, ensure_ascii=False),
                json.dumps(train_types, ensure_ascii=False),
                cabin_class,
                ticket_mix.to_json(),
                target_channel,
                cooldown_sec,
                _now_iso(),
            ),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def list_user_watches(self, discord_id: int) -> list[WatchRecord]:
        async with self.conn.execute(
            """
            SELECT * FROM watchlists
            WHERE discord_id = ? AND status != 'deleted'
            ORDER BY travel_date ASC, id DESC
            """,
            (discord_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [self._row_to_watch(r) for r in rows]

    async def list_active_watches(self) -> list[WatchRecord]:
        async with self.conn.execute(
            "SELECT * FROM watchlists WHERE status = 'active' ORDER BY travel_date, time_start, id"
        ) as cur:
            return [self._row_to_watch(r) for r in await cur.fetchall()]

    async def get_watch(self, watch_id: int) -> WatchRecord | None:
        async with self.conn.execute(
            "SELECT * FROM watchlists WHERE id = ? AND status != 'deleted'",
            (watch_id,),
        ) as cur:
            row = await cur.fetchone()
        return self._row_to_watch(row) if row else None

    async def set_watch_status(self, watch_id: int, status: str) -> None:
        await self.conn.execute(
            "UPDATE watchlists SET status = ? WHERE id = ?", (status, watch_id)
        )
        await self.conn.commit()

    async def pause_all_user_watches(self, discord_id: int) -> int:
        cur = await self.conn.execute(
            "UPDATE watchlists SET status = 'paused' WHERE discord_id = ? AND status = 'active'",
            (discord_id,),
        )
        await self.conn.commit()
        return cur.rowcount

    async def expire_past_watches(self, today_str: str) -> int:
        cur = await self.conn.execute(
            "UPDATE watchlists SET status = 'expired' WHERE status IN ('active', 'paused') AND travel_date < ?",
            (today_str,),
        )
        await self.conn.commit()
        return cur.rowcount

    async def get_active_groups(
        self, rail: Rail, *, today_only: bool = False, future_only: bool = False
    ) -> dict[WatchGroupKey, list[WatchRecord]]:
        today_str = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d")
        sql = "SELECT * FROM watchlists WHERE status = 'active' AND rail = ?"
        params: list[object] = [rail.value]
        if today_only:
            sql += " AND travel_date = ?"
            params.append(today_str)
        elif future_only:
            sql += " AND travel_date > ?"
            params.append(today_str)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        grouped: dict[WatchGroupKey, list[WatchRecord]] = {}
        for r in rows:
            rec = self._row_to_watch(r)
            grouped.setdefault(rec.group_key, []).append(rec)
        return grouped

    # ── Snapshots & Notifications ────────────────────────────────────────
    async def upsert_snapshots(self, key: WatchGroupKey, offers: list[TrainOffer]) -> None:
        """整批寫入同一群組的餘位快照（單一交易，避免每班車各寫一次磁碟）。"""
        now = _now_iso()
        await self.conn.executemany(
            """
            INSERT INTO seat_snapshots
            (rail, origin_id, dest_id, travel_date, train_no, std_status, biz_status, checked_at,
             dep_time, arr_time, train_type_name)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rail, origin_id, dest_id, travel_date, train_no) DO UPDATE SET
                std_status = excluded.std_status,
                biz_status = excluded.biz_status,
                checked_at = excluded.checked_at,
                dep_time = excluded.dep_time,
                arr_time = excluded.arr_time,
                train_type_name = excluded.train_type_name
            """,
            [
                (
                    key.rail.value,
                    key.origin_id,
                    key.dest_id,
                    key.travel_date,
                    o.train_no,
                    o.std_status.value,
                    o.biz_status.value,
                    now,
                    o.dep_time,
                    o.arr_time,
                    o.train_type_name,
                )
                for o in offers
            ],
        )
        await self.conn.commit()

    async def can_notify(self, watch_id: int, train_no: str, cooldown_sec: int) -> bool:
        async with self.conn.execute(
            """
            SELECT sent_at FROM notifications
            WHERE watch_id = ? AND train_no = ?
            ORDER BY sent_at DESC LIMIT 1
            """,
            (watch_id, train_no),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return True
        last = datetime.fromisoformat(row["sent_at"])
        return (datetime.now(TAIPEI_TZ) - last).total_seconds() >= cooldown_sec

    async def record_notification(
        self, watch_id: int, train_no: str, old_status: SeatStatus | None, new_status: SeatStatus
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO notifications (watch_id, train_no, old_status, new_status, sent_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                watch_id,
                train_no,
                old_status.value if old_status else None,
                new_status.value,
                _now_iso(),
            ),
        )
        await self.conn.commit()

    # ── API State & Admin Stats ──────────────────────────────────────────
    async def get_state(self, key: str) -> str | None:
        async with self.conn.execute(
            "SELECT value FROM api_state WHERE key = ?", (key,)
        ) as cur:
            row = await cur.fetchone()
        return row["value"] if row else None

    async def set_state(self, key: str, value: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO api_state (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, _now_iso()),
        )
        await self.conn.commit()

    async def get_monthly_tdx_calls(self) -> int:
        ym = datetime.now(TAIPEI_TZ).strftime("%Y-%m")
        return int(await self.get_state(f"tdx_calls_{ym}") or 0)

    async def inc_monthly_tdx_calls(self) -> int:
        ym = datetime.now(TAIPEI_TZ).strftime("%Y-%m")
        count = await self.get_monthly_tdx_calls() + 1
        await self.set_state(f"tdx_calls_{ym}", str(count))
        return count

    async def get_admin_stats(self) -> dict:
        ym = datetime.now(TAIPEI_TZ).strftime("%Y-%m")
        async with self.conn.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM users) AS users,
                (SELECT COUNT(*) FROM watchlists WHERE status = 'active') AS active_watches,
                (SELECT COUNT(*) FROM (
                    SELECT DISTINCT rail, origin_id, dest_id, travel_date
                    FROM watchlists WHERE status = 'active'
                )) AS dedup_groups,
                (SELECT COUNT(*) FROM fare_cache) AS cached_fares,
                (SELECT value FROM api_state WHERE key = ?) AS calls
            """,
            (f"tdx_calls_{ym}",),
        ) as cur:
            row = await cur.fetchone()
        return {
            "users": row["users"],
            "active_watches": row["active_watches"],
            "dedup_groups": row["dedup_groups"],
            "cached_fares": row["cached_fares"],
            "month": ym,
            "tdx_calls_this_month": int(row["calls"]) if row["calls"] else 0,
        }

    # ── Web Dashboard Queries ────────────────────────────────────────────
    async def list_all_users(self) -> list[dict]:
        async with self.conn.execute(
            """
            SELECT u.*,
                   (SELECT COUNT(*) FROM watchlists w
                    WHERE w.discord_id = u.discord_id AND w.status = 'active') AS active_count
            FROM users u
            ORDER BY u.role DESC, u.created_at ASC
            """
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def list_all_watches(
        self,
        *,
        rail: str | None = None,
        status: str | None = None,
        discord_id: int | None = None,
    ) -> list[dict]:
        sql = """
            SELECT w.*, u.display_name,
                   os.station_name AS origin_name,
                   ds.station_name AS dest_name
            FROM watchlists w
            LEFT JOIN users u ON u.discord_id = w.discord_id
            LEFT JOIN stations os ON os.rail = w.rail AND os.station_id = w.origin_id
            LEFT JOIN stations ds ON ds.rail = w.rail AND ds.station_id = w.dest_id
            WHERE w.status != 'deleted'
        """
        params: list[object] = []
        if rail:
            sql += " AND w.rail = ?"
            params.append(rail)
        if status:
            sql += " AND w.status = ?"
            params.append(status)
        if discord_id is not None:
            sql += " AND w.discord_id = ?"
            params.append(discord_id)
        sql += " ORDER BY CASE w.status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END, w.travel_date ASC, w.id DESC"
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        results: list[dict] = []
        for r in rows:
            d = dict(r)
            d["train_nos"] = json.loads(d["train_nos"] or "[]")
            d["train_types"] = json.loads(d["train_types"] or "[]")
            d["ticket_mix"] = json.loads(d["ticket_mix"] or "{}")
            d["origin_name"] = d.get("origin_name") or d["origin_id"]
            d["dest_name"] = d.get("dest_name") or d["dest_id"]
            d["display_name"] = d.get("display_name") or str(d["discord_id"])
            results.append(d)
        return results

    async def list_recent_snapshots(self, limit: int = 40) -> list[dict]:
        async with self.conn.execute(
            """
            SELECT s.*,
                   os.station_name AS origin_name,
                   ds.station_name AS dest_name
            FROM seat_snapshots s
            LEFT JOIN stations os ON os.rail = s.rail AND os.station_id = s.origin_id
            LEFT JOIN stations ds ON ds.rail = s.rail AND ds.station_id = s.dest_id
            ORDER BY s.checked_at DESC, s.origin_id, s.dest_id, s.travel_date, s.train_no
            LIMIT ?
            """,
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        items: list[dict] = []
        for r in rows:
            d = dict(r)
            d["origin_name"] = d.get("origin_name") or d["origin_id"]
            d["dest_name"] = d.get("dest_name") or d["dest_id"]
            items.append(d)
        return items

    async def list_recent_notifications(self, limit: int = 30) -> list[dict]:
        async with self.conn.execute(
            """
            SELECT n.*, w.rail, w.origin_id, w.dest_id, w.travel_date, w.discord_id,
                   u.display_name,
                   os.station_name AS origin_name,
                   ds.station_name AS dest_name
            FROM notifications n
            LEFT JOIN watchlists w ON w.id = n.watch_id
            LEFT JOIN users u ON u.discord_id = w.discord_id
            LEFT JOIN stations os ON os.rail = w.rail AND os.station_id = w.origin_id
            LEFT JOIN stations ds ON ds.rail = w.rail AND ds.station_id = w.dest_id
            ORDER BY n.sent_at DESC
            LIMIT ?
            """,
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
        items: list[dict] = []
        for r in rows:
            d = dict(r)
            d["origin_name"] = d.get("origin_name") or d.get("origin_id")
            d["dest_name"] = d.get("dest_name") or d.get("dest_id")
            d["display_name"] = d.get("display_name") or str(d.get("discord_id") or "")
            items.append(d)
        return items

    async def get_group_snapshots(self, key: WatchGroupKey) -> dict[str, dict]:
        async with self.conn.execute(
            """
            SELECT train_no, std_status, biz_status, checked_at,
                   dep_time, arr_time, train_type_name
            FROM seat_snapshots
            WHERE rail = ? AND origin_id = ? AND dest_id = ? AND travel_date = ?
            """,
            (key.rail.value, key.origin_id, key.dest_id, key.travel_date),
        ) as cur:
            rows = await cur.fetchall()
        return {r["train_no"]: dict(r) for r in rows}
