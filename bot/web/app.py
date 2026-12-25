from __future__ import annotations

import hmac
import logging
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from bot.adapters.tdx_client import TDXClient, TDXError
from bot.adapters.thsr import THSR_BOOKING_URL
from bot.adapters.tra import TRA_QUERY_URL
from bot.cogs.common import parse_csv_tokens, validate_date, validate_time_window
from bot.db import Database
from bot.fare_service import FareService
from bot.models import Rail, TicketMix
from bot.scheduler import WatchScheduler
from config import BASE_DIR, TAIPEI_TZ, Settings

log = logging.getLogger(__name__)

WEB_DIR = BASE_DIR / "web"
SESSION_COOKIE = "rw_session"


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
    if (WEB_DIR / "static").exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(str(WEB_DIR / "index.html"))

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
    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    async def overview() -> dict[str, Any]:
        stats = await db.get_admin_stats()
        return {
            "stats": stats,
            "bot": bot_status_fn(),
            "config": {
                "domain": settings.web_domain,
                "tdx_configured": tdx.is_configured,
                "tdx_max_req_per_min": settings.tdx_max_req_per_min,
                "thsr_today_interval_min": settings.thsr_today_interval_min,
                "tra_mode": settings.tra_mode,
                "auth_required": _auth_required(),
                "default_notify_channel_id": (
                    str(settings.default_notify_channel_id)
                    if settings.default_notify_channel_id
                    else None
                ),
            },
            "urls": {
                "thsr": THSR_BOOKING_URL,
                "tra": TRA_QUERY_URL,
            },
            "server_time": datetime.now(TAIPEI_TZ).isoformat(timespec="seconds"),
        }

    @app.get("/api/users", dependencies=[Depends(require_auth)])
    async def list_users() -> list[dict[str, Any]]:
        users = await db.list_all_users()
        for u in users:
            u["discord_id"] = str(u["discord_id"])
        return users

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
        uid = int(discord_id) if (discord_id and discord_id.isdigit()) else None
        rows = await db.list_all_watches(rail=rail, status=status_filter, discord_id=uid)
        for r in rows:
            r["discord_id"] = str(r["discord_id"])
            r["booking_url"] = THSR_BOOKING_URL if r["rail"] == "THSR" else TRA_QUERY_URL
        return rows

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
            offers = await watch_scheduler.check_group(w.group_key, [w], notify=False)
        except TDXError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        matched = [o for o in offers if w.matches_offer(o)]
        return {
            "watch_id": watch_id,
            "rail": w.rail.value,
            "travel_date": w.travel_date,
            "booking_url": THSR_BOOKING_URL if w.rail is Rail.THSR else TRA_QUERY_URL,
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
                }
                for o in matched
            ],
        }

    @app.get("/api/snapshots", dependencies=[Depends(require_auth)])
    async def snapshots(limit: int = Query(default=40, ge=1, le=200)) -> list[dict[str, Any]]:
        return await db.list_recent_snapshots(limit=limit)

    @app.get("/api/notifications", dependencies=[Depends(require_auth)])
    async def notifications(limit: int = Query(default=30, ge=1, le=100)) -> list[dict[str, Any]]:
        rows = await db.list_recent_notifications(limit=limit)
        for r in rows:
            if r.get("discord_id") is not None:
                r["discord_id"] = str(r["discord_id"])
        return rows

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
