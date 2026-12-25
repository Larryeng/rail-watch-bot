from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import Scope

from bot.adapters.tdx_client import TDXClient, TDXError
from bot.adapters.thsr import THSR_BOOKING_URL
from bot.adapters.tra import TRA_BOOKING_URL
from bot.cogs.common import parse_csv_tokens, validate_date, validate_time_window
from bot.db import Database
from bot.fare_service import FareService, TrainPrice
from bot.models import Rail, SeatStatus, TicketMix, TrainOffer, WatchGroupKey
from bot.scheduler import WatchScheduler
from bot.station_groups import build_catalog
from config import BASE_DIR, TAIPEI_TZ, Settings

log = logging.getLogger(__name__)

WEB_DIR = BASE_DIR / "web"
STATIC_DIR = WEB_DIR / "static"
SESSION_COOKIE = "rw_session"

# Windows 會依登錄檔猜檔案類型，常把這幾種判錯，這裡固定下來
for _ext, _type in (
    (".js", "text/javascript"),
    (".css", "text/css"),
    (".webp", "image/webp"),
    (".woff2", "font/woff2"),
):
    mimetypes.add_type(_type, _ext)

OPEN_STATUSES = (SeatStatus.AVAILABLE, SeatStatus.LIMITED)

CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
CACHE_SHORT = "public, max-age=3600"


class CachedStaticFiles(StaticFiles):
    """帶版本號（?v=）的檔案與字型永久快取；其他靜態檔短暫快取。"""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            is_font = path.replace("\\", "/").startswith("fonts/")
            response.headers["Cache-Control"] = (
                CACHE_IMMUTABLE if versioned or is_font else CACHE_SHORT
            )
        return response


def _asset_version() -> str:
    """依靜態檔的修改時間與大小產生版本號，檔案一改瀏覽器就會抓新版。"""
    digest = hashlib.sha1()
    for f in sorted(STATIC_DIR.glob("*.*")):
        st = f.stat()
        digest.update(f"{f.name}:{st.st_mtime_ns}:{st.st_size};".encode())
    return digest.hexdigest()[:10]


def _price_fields(price: TrainPrice | None) -> dict[str, Any]:
    return {
        "price": price.full if price else None,
        "student_label": price.student_label if price else None,
        "student_price": price.student_price if price else None,
    }


def _etag_response(request: Request, body: bytes, media_type: str, cache: str) -> Response:
    etag = f'"{hashlib.sha1(body).hexdigest()[:20]}"'
    headers = {"ETag": etag, "Cache-Control": cache}
    # 經過壓縮或 Cloudflare 時 ETag 可能被加上弱驗證前綴 W/
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type=media_type, headers=headers)


class LoginRequest(BaseModel):
    token: str


class TicketMixIn(BaseModel):
    adult: int = Field(default=1, ge=0, le=20)
    child: int = Field(default=0, ge=0, le=20)
    elder: int = Field(default=0, ge=0, le=20)
    disabled: int = Field(default=0, ge=0, le=20)


class FareRequest(BaseModel):
    rail: str = Field(pattern="^(TRA|THSR)$")
    origin_id: str = Field(min_length=1, max_length=20)
    dest_id: str = Field(min_length=1, max_length=20)
    cabin_class: int = Field(default=1, ge=1, le=2)
    ticket_mix: TicketMixIn = Field(default_factory=TicketMixIn)


class CreateWatchRequest(BaseModel):
    discord_id: int | None = None
    owner_label: str = Field(default="Web 監控", max_length=40)
    rail: str = Field(pattern="^(TRA|THSR)$")
    origin_id: str = Field(min_length=1, max_length=20)
    dest_id: str = Field(min_length=1, max_length=20)
    travel_date: str
    time_start: str = "00:00"
    time_end: str = "23:59"
    cabin_class: int = Field(default=1, ge=1, le=2)
    ticket_mix: TicketMixIn = Field(default_factory=TicketMixIn)
    train_nos: str = ""
    train_types: str = ""


class RefreshRequest(BaseModel):
    target: str = Field(default="all", pattern="^(stations|fares|all)$")


def create_web_app(
    *,
    settings: Settings,
    db: Database,
    tdx: TDXClient,
    fare_service: FareService,
    watch_scheduler: WatchScheduler,
    bot_status_fn: Callable[[], dict[str, Any]],
) -> FastAPI:
    app = FastAPI(title="SharkYY Rail Watch", docs_url=None, redoc_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=600, compresslevel=6)
    sessions: set[str] = set()

    def _auth_required() -> bool:
        return bool(settings.web_access_token)

    def _is_authenticated(request: Request) -> bool:
        if not _auth_required():
            return True
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            bearer = auth_header[7:].strip()
            if hmac.compare_digest(bearer, settings.web_access_token):
                return True
        sid = request.cookies.get(SESSION_COOKIE, "")
        return bool(sid and sid in sessions)

    async def require_auth(request: Request) -> None:
        if not _is_authenticated(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="需要存取密碼才能檢視監控面板。",
            )

    def _is_https(request: Request) -> bool:
        proto = request.headers.get("x-forwarded-proto", "")
        return request.url.scheme == "https" or "https" in proto.lower()

    # ── Static & Index ───────────────────────────────────────────────────
    if STATIC_DIR.exists():
        app.mount("/static", CachedStaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index(request: Request) -> Response:
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("__ASSET_V__", _asset_version())
        return _etag_response(request, html.encode(), "text/html; charset=utf-8", "no-cache")

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "ts": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds")}

    # ── Auth Endpoints ───────────────────────────────────────────────────
    @app.get("/api/auth/status")
    async def auth_status(request: Request) -> dict[str, Any]:
        return {
            "auth_required": _auth_required(),
            "authenticated": _is_authenticated(request),
            "domain": settings.web_domain,
        }

    @app.post("/api/auth/login")
    async def auth_login(payload: LoginRequest, request: Request, response: Response) -> dict[str, bool]:
        if not _auth_required():
            return {"ok": True}
        if not hmac.compare_digest(payload.token.strip(), settings.web_access_token):
            raise HTTPException(status_code=401, detail="密碼錯誤，請重新輸入。")
        sid = secrets.token_urlsafe(32)
        sessions.add(sid)
        response.set_cookie(
            key=SESSION_COOKIE,
            value=sid,
            httponly=True,
            samesite="lax",
            secure=_is_https(request),
            max_age=86400 * 14,
        )
        return {"ok": True}

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request, response: Response) -> dict[str, bool]:
        sid = request.cookies.get(SESSION_COOKIE, "")
        sessions.discard(sid)
        response.delete_cookie(SESSION_COOKIE)
        return {"ok": True}

    # ── Protected Dashboard APIs ─────────────────────────────────────────
    async def _overview() -> dict[str, Any]:
        return {
            "stats": await db.get_admin_stats(),
            "bot": bot_status_fn(),
            "config": {
                "domain": settings.web_domain,
                "tdx_configured": tdx.is_configured,
                "tdx_max_req_per_min": settings.tdx_max_req_per_min,
                "thsr_today_interval_min": settings.thsr_today_interval_min,
                "tra_interval_min": watch_scheduler.tra_minutes,
                "tdx_monthly_calls": settings.tdx_monthly_calls,
                "auth_required": _auth_required(),
                "default_notify_channel_id": (
                    str(settings.default_notify_channel_id)
                    if settings.default_notify_channel_id
                    else None
                ),
            },
            "urls": {
                "thsr": THSR_BOOKING_URL,
                "tra": TRA_BOOKING_URL,
                "donate": settings.donate_url,
            },
            "server_time": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"),
        }

    async def _users() -> list[dict[str, Any]]:
        users = await db.list_all_users()
        for u in users:
            u["discord_id"] = str(u["discord_id"])
        return users

    async def _watches(
        rail: str | None = None, status_filter: str | None = None, discord_id: str | None = None
    ) -> list[dict[str, Any]]:
        uid = int(discord_id) if (discord_id and discord_id.isdigit()) else None
        rows = await db.list_all_watches(rail=rail, status=status_filter, discord_id=uid)
        for r in rows:
            r["discord_id"] = str(r["discord_id"])
            r["booking_url"] = THSR_BOOKING_URL if r["rail"] == "THSR" else TRA_BOOKING_URL
        return rows

    async def _notifications(limit: int) -> list[dict[str, Any]]:
        rows = await db.list_recent_notifications(limit=limit)
        for r in rows:
            if r.get("discord_id") is not None:
                r["discord_id"] = str(r["discord_id"])
        return rows

    async def _board(watches: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """首頁看板：每筆啟用中的監控，列出符合條件的車次與最近一次查到的餘位。"""
        names = {w["id"]: (w["origin_name"], w["dest_name"]) for w in watches}
        now = datetime.now(TAIPEI_TZ)
        today, clock = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
        cache: dict[WatchGroupKey, dict[str, dict]] = {}
        thsr_timetable_url = "https://www.thsrc.com.tw/ArticleContent/a3b630bb-1066-4352-a1ef-58c7b4e8ef7c"
        board: list[dict[str, Any]] = []
        for w in await db.list_active_watches():
            key = w.group_key
            if key not in cache:
                cache[key] = await db.get_group_snapshots(key)
            fares = await fare_service.cached_adult_fares(
                w.rail, w.origin_id, w.dest_id, w.cabin_class
            )
            trains: list[tuple[bool, str, TrainOffer]] = []
            checked_at = ""
            for no, snap in cache[key].items():
                offer = TrainOffer(
                    rail=w.rail,
                    origin_id=w.origin_id,
                    dest_id=w.dest_id,
                    travel_date=w.travel_date,
                    train_no=no,
                    train_type_name=snap["train_type_name"],
                    dep_time=snap["dep_time"],
                    arr_time=snap["arr_time"],
                    std_status=SeatStatus(snap["std_status"]),
                    biz_status=SeatStatus(snap["biz_status"]),
                )
                checked_at = max(checked_at, snap["checked_at"])
                departed = w.travel_date == today and offer.dep_time and offer.dep_time < clock
                if w.matches_offer(offer) and not departed:
                    sold_out = offer.status_for_cabin(w.cabin_class) not in OPEN_STATUSES
                    trains.append((sold_out, offer.dep_time, offer))
            # 有座位的排前面，其次依出發時間
            trains.sort(key=lambda t: t[:2])
            origin_name, dest_name = names.get(w.id, (w.origin_id, w.dest_id))
            board.append(
                {
                    "watch_id": w.id,
                    "rail": w.rail.value,
                    "origin_name": origin_name,
                    "dest_name": dest_name,
                    "travel_date": w.travel_date,
                    "time_start": w.time_start,
                    "time_end": w.time_end,
                    "booking_url": THSR_BOOKING_URL if w.rail is Rail.THSR else TRA_BOOKING_URL,
                    "checked_at": checked_at,
                    "interval_min": (
                        int(watch_scheduler.tra_interval(w.travel_date).total_seconds() // 60)
                        if w.rail is Rail.TRA
                        else None
                    ),
                    # 高鐵適用車次只在官網公布，這裡列出各折扣的價錢並附上官網查詢頁
                    "student_tiers": (
                        fare_service.thsr_student_tiers(fares)
                        if w.rail is Rail.THSR and w.cabin_class == 1
                        else []
                    ),
                    "student_url": thsr_timetable_url,
                    "trains": [
                        {
                            "no": o.train_no,
                            "type": o.train_type_name,
                            "dep": o.dep_time,
                            "arr": o.arr_time,
                            "status": o.status_for_cabin(w.cabin_class).value,
                            **_price_fields(fare_service.price_train(o, fares)),
                        }
                        for _, _, o in trains
                    ],
                }
            )
        return board

    async def _dashboard() -> dict[str, Any]:
        watches = await _watches()
        return {
            "overview": await _overview(),
            "board": await _board(watches),
            "notifications": await _notifications(20),
            "users": await _users(),
            "watches": watches,
        }

    @app.get("/api/bootstrap")
    async def bootstrap(request: Request) -> dict[str, Any]:
        """首次載入用：登入狀態與整個面板的資料一次給齊。"""
        authenticated = _is_authenticated(request)
        return {
            "auth_required": _auth_required(),
            "authenticated": authenticated,
            "domain": settings.web_domain,
            "data": await _dashboard() if authenticated else None,
        }

    @app.get("/api/dashboard", dependencies=[Depends(require_auth)])
    async def dashboard() -> dict[str, Any]:
        return await _dashboard()

    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    async def overview() -> dict[str, Any]:
        return await _overview()

    @app.get("/api/users", dependencies=[Depends(require_auth)])
    async def list_users() -> list[dict[str, Any]]:
        return await _users()

    @app.get("/api/stations/catalog", dependencies=[Depends(require_auth)])
    async def station_catalog(request: Request) -> Response:
        """雙鐵車站與縣市／支線分組，供選站器使用。"""
        catalog = build_catalog(
            await db.search_stations(Rail.TRA, "", limit=500),
            await db.search_stations(Rail.THSR, "", limit=100),
        )
        body = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode()
        return _etag_response(request, body, "application/json", "private, no-cache")

    @app.get("/api/stations", dependencies=[Depends(require_auth)])
    async def search_stations(
        rail: str = Query(..., pattern="^(TRA|THSR)$"),
        q: str = Query(default="", max_length=30),
        limit: int = Query(default=25, ge=1, le=250),
    ) -> list[dict[str, str]]:
        rows = await db.search_stations(Rail(rail), q, limit=limit)
        return [
            {"rail": s.rail.value, "station_id": s.station_id, "station_name": s.station_name}
            for s in rows
        ]

    @app.get("/api/watches", dependencies=[Depends(require_auth)])
    async def list_watches(
        rail: str | None = Query(default=None, pattern="^(TRA|THSR)$"),
        status_filter: str | None = Query(default=None, alias="status"),
        discord_id: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        return await _watches(rail, status_filter, discord_id)

    @app.post("/api/watches", dependencies=[Depends(require_auth)])
    async def create_watch(payload: CreateWatchRequest) -> dict[str, Any]:
        date_ok, date_err = validate_date(payload.travel_date)
        if date_err:
            raise HTTPException(status_code=400, detail=date_err)
        ts, te, time_err = validate_time_window(payload.time_start, payload.time_end)
        if time_err:
            raise HTTPException(status_code=400, detail=time_err)

        mix = TicketMix(
            adult=payload.ticket_mix.adult,
            child=payload.ticket_mix.child,
            elder=payload.ticket_mix.elder,
            disabled=payload.ticket_mix.disabled,
        )
        if mix.total == 0:
            raise HTTPException(status_code=400, detail="請至少選擇 1 張車票。")

        rail_enum = Rail(payload.rail)
        origin_st = await db.resolve_station(rail_enum, payload.origin_id)
        dest_st = await db.resolve_station(rail_enum, payload.dest_id)
        if not origin_st or not dest_st:
            raise HTTPException(status_code=400, detail="找不到指定的車站，請先同步車站清單。")
        if origin_st.station_id == dest_st.station_id:
            raise HTTPException(status_code=400, detail="出發站與到達站不能相同。")

        owner_id = payload.discord_id
        if owner_id is None:
            owner_id = next(iter(settings.admin_ids), 0)
        is_admin = owner_id in settings.admin_ids or owner_id == 0
        await db.ensure_user(
            owner_id,
            payload.owner_label.strip() or ("Web 控制台" if owner_id == 0 else str(owner_id)),
            default_max_watches=settings.default_max_watches,
            is_admin=is_admin,
            default_notify_channel_id=settings.default_notify_channel_id,
        )

        cabin_class = payload.cabin_class if rail_enum is Rail.THSR else 1
        wid = await db.create_watch(
            discord_id=owner_id,
            rail=rail_enum,
            origin_id=origin_st.station_id,
            dest_id=dest_st.station_id,
            travel_date=date_ok,
            time_start=ts,
            time_end=te,
            train_nos=parse_csv_tokens(payload.train_nos),
            train_types=parse_csv_tokens(payload.train_types),
            cabin_class=cabin_class,
            ticket_mix=mix,
            target_channel=None,
            cooldown_sec=settings.default_cooldown_sec,
        )
        watch_scheduler.check_new_watch(await db.get_watch(wid))
        return {"id": wid, "ok": True}

    @app.post("/api/watches/{watch_id}/toggle", dependencies=[Depends(require_auth)])
    async def toggle_watch(watch_id: int) -> dict[str, Any]:
        w = await db.get_watch(watch_id)
        if not w:
            raise HTTPException(status_code=404, detail="找不到此監控任務。")
        if w.status == "expired":
            raise HTTPException(status_code=400, detail="已過期的監控無法重新啟用。")
        new_status = "paused" if w.status == "active" else "active"
        await db.set_watch_status(watch_id, new_status)
        return {"id": watch_id, "status": new_status}

    @app.delete("/api/watches/{watch_id}", dependencies=[Depends(require_auth)])
    async def delete_watch(watch_id: int) -> dict[str, Any]:
        w = await db.get_watch(watch_id)
        if not w:
            raise HTTPException(status_code=404, detail="找不到此監控任務。")
        await db.set_watch_status(watch_id, "deleted")
        return {"id": watch_id, "status": "deleted"}

    @app.post("/api/watches/{watch_id}/check", dependencies=[Depends(require_auth)])
    async def check_watch(watch_id: int) -> dict[str, Any]:
        w = await db.get_watch(watch_id)
        if not w:
            raise HTTPException(status_code=404, detail="找不到此監控任務。")
        try:
            offers = await watch_scheduler.check_watch(w)
        except TDXError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        matched = [o for o in offers if w.matches_offer(o)]
        fares = await fare_service.cached_adult_fares(w.rail, w.origin_id, w.dest_id, w.cabin_class)
        return {
            "watch_id": watch_id,
            "rail": w.rail.value,
            "travel_date": w.travel_date,
            "booking_url": THSR_BOOKING_URL if w.rail is Rail.THSR else TRA_BOOKING_URL,
            "offers": [
                {
                    "train_no": o.train_no,
                    "train_type_name": o.train_type_name,
                    "dep_time": o.dep_time,
                    "arr_time": o.arr_time,
                    "status": o.status_for_cabin(w.cabin_class).value,
                    "status_label": o.status_for_cabin(w.cabin_class).label,
                    "std_status": o.std_status.value,
                    "biz_status": o.biz_status.value,
                    **_price_fields(fare_service.price_train(o, fares)),
                }
                for o in matched
            ],
        }

    @app.get("/api/snapshots", dependencies=[Depends(require_auth)])
    async def snapshots(limit: int = Query(default=40, ge=1, le=200)) -> list[dict[str, Any]]:
        return await db.list_recent_snapshots(limit=limit)

    @app.get("/api/notifications", dependencies=[Depends(require_auth)])
    async def notifications(limit: int = Query(default=30, ge=1, le=100)) -> list[dict[str, Any]]:
        return await _notifications(limit)

    @app.post("/api/fare", dependencies=[Depends(require_auth)])
    async def calc_fare(payload: FareRequest) -> dict[str, Any]:
        mix = TicketMix(
            adult=payload.ticket_mix.adult,
            child=payload.ticket_mix.child,
            elder=payload.ticket_mix.elder,
            disabled=payload.ticket_mix.disabled,
        )
        if mix.total == 0:
            raise HTTPException(status_code=400, detail="請至少選擇 1 張車票。")
        rail_enum = Rail(payload.rail)
        cabin = payload.cabin_class if rail_enum is Rail.THSR else 1
        origin_st = await db.resolve_station(rail_enum, payload.origin_id)
        dest_st = await db.resolve_station(rail_enum, payload.dest_id)
        if not origin_st or not dest_st:
            raise HTTPException(status_code=400, detail="找不到指定的車站。")
        if origin_st.station_id == dest_st.station_id:
            raise HTTPException(status_code=400, detail="出發站與到達站不能相同。")
        try:
            summaries = await fare_service.calculate_mix(
                rail_enum, origin_st.station_id, dest_st.station_id, mix, cabin
            )
        except TDXError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "rail": rail_enum.value,
            "origin": origin_st.station_name,
            "dest": dest_st.station_name,
            "cabin_class": cabin,
            "ticket_mix_label": mix.format_zh(),
            "total_tickets": mix.total,
            "summaries": [
                {
                    "train_type_label": s.train_type_label,
                    "unit_prices": s.unit_prices,
                    "total_price": s.total_price,
                    "notes": s.notes,
                }
                for s in summaries
            ],
        }

    @app.post("/api/admin/refresh", dependencies=[Depends(require_auth)])
    async def admin_refresh(payload: RefreshRequest) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if payload.target in ("stations", "all"):
            try:
                result["stations"] = await fare_service.ensure_stations(force=True)
            except TDXError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        if payload.target in ("fares", "all"):
            result["cleared_fares"] = await db.clear_fare_cache()
        return result

    return app
