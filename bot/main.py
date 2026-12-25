from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

import discord
import uvicorn
from discord.ext import commands

# 確保可從專案根目錄直接執行 `python -m bot.main` 或 `python bot/main.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from bot.adapters.tdx_client import TDXClient, TDXError
from bot.adapters.thsr import THSRAdapter
from bot.adapters.tra import TRAAdapter
from bot.db import Database
from bot.fare_service import FareService
from bot.scheduler import WatchScheduler
from bot.web.app import create_web_app
from config import Settings, load_settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# 台鐵排程每分鐘觸發一次，只保留錯誤訊息，避免洗版
logging.getLogger("apscheduler").setLevel(logging.ERROR)
log = logging.getLogger("rail-bot")

COGS = (
    "bot.cogs.fare",
    "bot.cogs.watch",
    "bot.cogs.settings",
    "bot.cogs.admin",
)


class RailRuntime:
    """整合 DB、TDX、排程器，供 Discord Bot 與 FastAPI Web UI 共用。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.db = Database(settings.db_path)
        self.tdx = TDXClient(
            client_id=settings.tdx_client_id,
            client_secret=settings.tdx_client_secret,
            db=self.db,
            max_req_per_min=settings.tdx_max_req_per_min,
        )
        self.thsr = THSRAdapter(self.tdx)
        self.tra = TRAAdapter(self.tdx)
        self.fare_service = FareService(
            db=self.db,
            tra=self.tra,
            thsr=self.thsr,
            fare_cache_ttl_days=settings.fare_cache_ttl_days,
            station_cache_ttl_days=settings.station_cache_ttl_days,
        )
        self.bot: RailWatchBot | None = None
        self.watch_scheduler = WatchScheduler(
            bot=None,  # type: ignore[arg-type]
            settings=settings,
            db=self.db,
            thsr=self.thsr,
            tra=self.tra,
            fare_service=self.fare_service,
        )

    async def init(self) -> None:
        await self.db.connect()
        if self.tdx.is_configured:
            try:
                await self.fare_service.ensure_stations(force=False)
            except TDXError as exc:
                log.warning("啟動時同步車站失敗（可稍後於 Web 或 /admin refresh 重試）：%s", exc)
        else:
            log.warning("尚未設定 TDX_CLIENT_ID / TDX_CLIENT_SECRET，票價與餘位查詢暫停。")

    async def close(self) -> None:
        self.watch_scheduler.shutdown()
        await self.tdx.close()
        await self.db.close()

    def bot_status(self) -> dict:
        if self.bot is None:
            return {"enabled": False, "online": False, "user": None, "latency_ms": None}
        latency = self.bot.latency
        return {
            "enabled": True,
            "online": self.bot.is_ready(),
            "user": str(self.bot.user) if self.bot.user else None,
            "latency_ms": round(latency * 1000) if latency and latency == latency else None,
        }


class RailWatchBot(commands.Bot):
    def __init__(self, runtime: RailRuntime) -> None:
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.runtime = runtime
        self.settings = runtime.settings
        self.db = runtime.db
        self.tdx = runtime.tdx
        self.thsr = runtime.thsr
        self.tra = runtime.tra
        self.fare_service = runtime.fare_service
        self.watch_scheduler = runtime.watch_scheduler

    async def setup_hook(self) -> None:
        for ext in COGS:
            await self.load_extension(ext)

        if self.settings.discord_guild_id:
            guild = discord.Object(id=self.settings.discord_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info("已同步 %d 個 Slash Commands 到指定伺服器 (%s)", len(synced), guild.id)
        else:
            synced = await self.tree.sync()
            log.info("已全域同步 %d 個 Slash Commands", len(synced))

    async def on_ready(self) -> None:
        log.info("Discord Bot 已上線：%s (ID: %s)", self.user, self.user.id if self.user else "?")


async def run_all(settings: Settings) -> None:
    runtime = RailRuntime(settings)
    await runtime.init()

    has_token = bool(settings.discord_token and not settings.discord_token.startswith("your_"))
    run_discord = has_token and not settings.web_only
    if not run_discord and not settings.web_only:
        log.warning(
            "未設定有效的 DISCORD_TOKEN，將僅啟動 Web UI（%s:%d）。",
            settings.web_host,
            settings.web_port,
        )
    if not run_discord and not settings.web_enabled:
        log.error("Discord Bot 與 Web UI 皆未啟用，請檢查 .env 設定。")
        await runtime.close()
        sys.exit(1)

    tasks: list[asyncio.Task] = []
    uvi_server: uvicorn.Server | None = None

    if run_discord:
        bot = RailWatchBot(runtime)
        runtime.bot = bot
        runtime.watch_scheduler.bot = bot
        tasks.append(asyncio.create_task(bot.start(settings.discord_token), name="discord-bot"))

    runtime.watch_scheduler.start()

    if settings.web_enabled:
        app = create_web_app(
            settings=settings,
            db=runtime.db,
            tdx=runtime.tdx,
            fare_service=runtime.fare_service,
            watch_scheduler=runtime.watch_scheduler,
            bot_status_fn=runtime.bot_status,
        )
        uvi_config = uvicorn.Config(
            app=app,
            host=settings.web_host,
            port=settings.web_port,
            log_level="info",
            proxy_headers=True,
            forwarded_allow_ips="*",
        )
        uvi_server = uvicorn.Server(uvi_config)
        log.info(
            "Web UI 已啟動：http://%s:%d （對外網域：%s）",
            settings.web_host,
            settings.web_port,
            settings.web_domain or "未設定",
        )
        tasks.append(asyncio.create_task(uvi_server.serve(), name="web-ui"))

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass  # Windows event loop 不支援 add_signal_handler

    waiter = asyncio.create_task(stop_event.wait(), name="stop-waiter")
    all_wait = [*tasks, waiter]
    try:
        done, _ = await asyncio.wait(all_wait, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            if d is not waiter and d.exception():
                log.error("背景任務 %s 異常中止：%s", d.get_name(), d.exception())
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        waiter.cancel()
        if uvi_server is not None:
            uvi_server.should_exit = True
        if runtime.bot is not None and not runtime.bot.is_closed():
            await runtime.bot.close()
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await runtime.close()


def main() -> None:
    settings = load_settings()
    try:
        asyncio.run(run_all(settings))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
