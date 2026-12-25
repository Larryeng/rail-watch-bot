from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

import httpx

from bot.db import Database

log = logging.getLogger(__name__)

TDX_TOKEN_URL = (
    "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
)
TDX_API_BASE = "https://tdx.transportdata.tw/api/basic"
TOKEN_STATE_KEY = "tdx_token"
TOKEN_REFRESH_MARGIN_SEC = 3600  # 提前 1 小時更新


class TDXError(RuntimeError):
    """TDX API 呼叫失敗。"""


class TDXNotConfiguredError(TDXError):
    """尚未設定 TDX_CLIENT_ID / TDX_CLIENT_SECRET。"""


class TDXClient:
    """具 Token 快取、全域滑動視窗限流與退避重試的 TDX 非同步客戶端。"""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        db: Database,
        max_req_per_min: int = 4,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.db = db
        self.max_req_per_min = max(1, max_req_per_min)
        self._http = httpx.AsyncClient(timeout=20.0)
        self._token_lock = asyncio.Lock()
        self._rate_lock = asyncio.Lock()
        self._req_times: deque[float] = deque()
        self._access_token: str | None = None
        self._expires_at: float = 0.0

    @property
    def is_configured(self) -> bool:
        return bool(
            self.client_id
            and self.client_secret
            and not self.client_id.startswith("your_")
            and not self.client_secret.startswith("your_")
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _load_cached_token(self) -> None:
        raw = await self.db.get_state(TOKEN_STATE_KEY)
        if not raw:
            return
        try:
            data = json.loads(raw)
            token = data.get("access_token")
            expires_at = float(data.get("expires_at", 0))
            if token and expires_at > time.time() + TOKEN_REFRESH_MARGIN_SEC:
                self._access_token = token
                self._expires_at = expires_at
        except (ValueError, TypeError, json.JSONDecodeError):
            return

    async def _get_token(self, *, force_refresh: bool = False) -> str:
        if not self.is_configured:
            raise TDXNotConfiguredError(
                "尚未設定 TDX_CLIENT_ID / TDX_CLIENT_SECRET，請先編輯 .env 檔案。"
            )
        async with self._token_lock:
            now = time.time()
            if not force_refresh and not self._access_token:
                await self._load_cached_token()
            if (
                not force_refresh
                and self._access_token
                and self._expires_at > now + TOKEN_REFRESH_MARGIN_SEC
            ):
                return self._access_token

            log.info("向 TDX 取得新的 OAuth2 Access Token...")
            resp = await self._http.post(
                TDX_TOKEN_URL,
                headers={"content-type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
            )
            if resp.status_code != 200:
                raise TDXError(f"取得 TDX Token 失敗：HTTP {resp.status_code} {resp.text[:200]}")

            payload = resp.json()
            token = payload.get("access_token")
            expires_in = int(payload.get("expires_in", 86400))
            if not token:
                raise TDXError("TDX Token 回應缺少 access_token。")

            self._access_token = token
            self._expires_at = time.time() + expires_in
            await self.db.set_state(
                TOKEN_STATE_KEY,
                json.dumps(
                    {"access_token": self._access_token, "expires_at": self._expires_at}
                ),
            )
            return self._access_token

    async def _acquire_rate_slot(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            while self._req_times and now - self._req_times[0] >= 60.0:
                self._req_times.popleft()
            if len(self._req_times) >= self.max_req_per_min:
                wait_sec = 60.0 - (now - self._req_times[0]) + 0.25
                log.debug("TDX 全域限流等待 %.2f 秒", wait_sec)
                await asyncio.sleep(max(0.1, wait_sec))
                now = time.monotonic()
                while self._req_times and now - self._req_times[0] >= 60.0:
                    self._req_times.popleft()
            self._req_times.append(time.monotonic())

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{TDX_API_BASE}{path}"
        query = {"$format": "JSON"}
        if params:
            query.update(params)

        last_err: Exception | None = None
        for attempt in range(3):
            token = await self._get_token(force_refresh=(attempt == 1 and isinstance(last_err, _Unauthorized)))
            await self._acquire_rate_slot()
            try:
                resp = await self._http.get(
                    url,
                    params=query,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.HTTPError as exc:
                last_err = exc
                await asyncio.sleep(1.5 * (attempt + 1))
                continue

            await self.db.inc_monthly_tdx_calls()

            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 401 and attempt == 0:
                last_err = _Unauthorized()
                continue
            if resp.status_code in (429, 500, 502, 503, 504):
                last_err = TDXError(f"TDX HTTP {resp.status_code}: {path}")
                backoff = 5.0 * (attempt + 1) if resp.status_code == 429 else 2.0 * (attempt + 1)
                log.warning("TDX %s 回傳 %s，%.1f 秒後重試", path, resp.status_code, backoff)
                await asyncio.sleep(backoff)
                continue
            raise TDXError(f"TDX API 錯誤 HTTP {resp.status_code}：{_error_message(resp)}")

        raise TDXError(f"TDX API 重試後仍失敗 ({path}): {last_err}")


def _error_message(resp: httpx.Response) -> str:
    """取出 TDX 回應裡的說明文字（例如「時間區段不可超過 8 小時」）。"""
    try:
        data = resp.json()
        return str(data.get("Message") or data.get("message") or data)[:200]
    except (ValueError, AttributeError):
        return resp.text[:200]


class _Unauthorized(Exception):
    pass
