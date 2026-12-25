from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TAIPEI_TZ = ZoneInfo("Asia/Taipei")
BASE_DIR = Path(__file__).resolve().parent


def _parse_int_set(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        s = part.strip()
        if s.isdigit():
            ids.add(int(s))
    return frozenset(ids)


def _parse_optional_int(raw: str) -> int | None:
    s = raw.strip()
    return int(s) if s.isdigit() else None


@dataclass(frozen=True)
class Settings:
    discord_token: str
    discord_guild_id: int | None
    default_notify_channel_id: int | None
    admin_ids: frozenset[int]
    tdx_client_id: str
    tdx_client_secret: str
    tdx_max_req_per_min: int
    fare_cache_ttl_days: int
    station_cache_ttl_days: int
    thsr_today_interval_min: int
    tra_interval_min: int
    tdx_monthly_calls: int
    default_max_watches: int
    default_cooldown_sec: int
    db_path: Path
    web_enabled: bool
    web_host: str
    web_port: int
    web_domain: str
    web_access_token: str
    web_only: bool
    donate_url: str

    @property
    def tdx_configured(self) -> bool:
        return bool(
            self.tdx_client_id
            and self.tdx_client_secret
            and not self.tdx_client_id.startswith("your_")
            and not self.tdx_client_secret.startswith("your_")
        )


def _parse_bool(raw: str, default: bool = False) -> bool:
    s = raw.strip().lower()
    if not s:
        return default
    return s in {"1", "true", "yes", "on"}


def _parse_web_url(raw: str) -> str:
    """只接受 http(s) 網址；其他內容一律當作沒設定。"""
    url = raw.strip()
    return url if url.lower().startswith(("https://", "http://")) else ""


def load_settings() -> Settings:
    db_raw = os.getenv("DB_PATH", "data/bot.db").strip()
    db_path = Path(db_raw)
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    return Settings(
        discord_token=os.getenv("DISCORD_TOKEN", "").strip(),
        discord_guild_id=_parse_optional_int(os.getenv("DISCORD_GUILD_ID", "")),
        default_notify_channel_id=_parse_optional_int(os.getenv("DEFAULT_NOTIFY_CHANNEL_ID", "")),
        admin_ids=_parse_int_set(os.getenv("ADMIN_IDS", "")),
        tdx_client_id=os.getenv("TDX_CLIENT_ID", "").strip(),
        tdx_client_secret=os.getenv("TDX_CLIENT_SECRET", "").strip(),
        tdx_max_req_per_min=max(1, int(os.getenv("TDX_MAX_REQ_PER_MIN", "4"))),
        fare_cache_ttl_days=max(1, int(os.getenv("FARE_CACHE_TTL_DAYS", "30"))),
        station_cache_ttl_days=max(1, int(os.getenv("STATION_CACHE_TTL_DAYS", "7"))),
        thsr_today_interval_min=max(5, int(os.getenv("THSR_TODAY_INTERVAL_MIN", "12"))),
        tra_interval_min=max(1, int(os.getenv("TRA_INTERVAL_MIN", "2"))),
        tdx_monthly_calls=max(1, int(os.getenv("TDX_MONTHLY_CALLS", "4500"))),
        default_max_watches=max(1, int(os.getenv("DEFAULT_MAX_WATCHES", "5"))),
        default_cooldown_sec=max(60, int(os.getenv("DEFAULT_COOLDOWN_SEC", "1800"))),
        db_path=db_path,
        web_enabled=_parse_bool(os.getenv("WEB_ENABLED", "true"), default=True),
        web_host=os.getenv("WEB_HOST", "0.0.0.0").strip() or "0.0.0.0",
        web_port=max(1, min(65535, int(os.getenv("WEB_PORT", "8080")))),
        web_domain=os.getenv("WEB_DOMAIN", "sharkyy.org").strip() or "sharkyy.org",
        web_access_token=os.getenv("WEB_ACCESS_TOKEN", "").strip(),
        web_only=_parse_bool(os.getenv("WEB_ONLY", "false"), default=False),
        donate_url=_parse_web_url(os.getenv("DONATE_URL", "")),
    )
