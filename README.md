# SharkYY 雙鐵監票機器人（Discord Bot + Liquid Glass Web UI）

專為小規模親友伺服器設計的**台鐵 + 高鐵**票價與餘位監控系統，整合 **Discord Slash Commands** 與 **質感黑 Apple Liquid Glass 響應式網頁面板**（支援 `sharkyy.org` 與樹莓派 5 長期運作）。

> **合規聲明**：本專案不破解驗證碼、不自動送出訂票或佔位、不儲存身分證字號與帳密。僅提供票價試算、雙鐵 TDX 官方餘位狀態變化提醒，以及一鍵開啟官方頁面手動購票。

---

## 功能亮點

- **質感黑 Liquid Glass Web UI（隨時隨地監看）**
  - 深邃黑曜石底色 + 動態液態光場 + 磨砂折射卡片 + 游標跟隨高光 + 滑動膠囊導覽。
  - 車站選擇器仿台鐵官網：縣市／支線分組、常用站，並可直接輸入站名或代碼搜尋（分組資料在 `bot/station_groups.py`）。
  - 手機版底部浮動 Dock，適合隨時在手機上檢視快照、通知紀錄、新增監控與試算票價。
  - 內建 `WEB_ACCESS_TOKEN` 存取密碼保護（HttpOnly Cookie Session）。
- **Discord Bot 多帳號隔離監控（情境 A）**
  - 以 Discord User ID 隔離清單、上限配額與通知方式（DM 或頻道 `@提及`）。
  - **查詢去重合併**：多人監控同一組「鐵路＋起訖站＋日期」只查一次 API。
- **高鐵智慧排程**（配合 TDX 官方更新頻率）
  - 當日（D）：每 12 分鐘檢查（`THSR_TODAY_INTERVAL_MIN`）。
  - 未來（D+1～D+27）：每日 `10:05`、`16:05`、`22:05` 檢查。
- **台鐵對號車餘位**（TDX 官方 `AvailableSeatStatus`，每次查詢即時向臺鐵取得）
  - 查詢間隔依本月剩餘額度自動調整：乘車日前一天起最快每 2 分鐘（`TRA_INTERVAL_MIN`），一週內放寬為 4 倍間隔，更早為 12 倍。
  - 從「已售完」變成有位一律立即通知，不受冷卻時間限制。
  - 通知會列出所有符合的車次；台鐵附上官網連結，已帶入日期、起訖站與時段，每班都可直接按「訂票」。
  - TDX 限制單次時段 8 小時，較長的時段會自動分段查詢；區間車免訂位，不在餘位資料內。
  - 本月呼叫達 `TDX_MONTHLY_CALLS`（免費會員約 4,500 次）時暫停台鐵自動查詢。
- **大學生優惠標示**
  - 台鐵：依官網「大學生優惠車次表」標出每班車的 5／7／8 折與折扣後票價（首頁、即時檢查與 Discord 通知）。資料來源：國營臺灣鐵路股份有限公司；車次表更新時請改 `bot/student_discount.py`。
  - 高鐵：列出 5 折、75 折、88 折各是多少錢。適用車次只在高鐵官網公布，且引用須經書面同意，因此附上官網連結而不自動抓取。
- **新增監控後立即查第一次**，不必等下一輪排程。
- **單一進程零衝突**：FastAPI 與 Discord Bot 共用同一個 asyncio 事件迴圈、SQLite 與 TDX 限流器。

---

## 本地快速啟動（Windows / macOS / Linux）

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

編輯 `.env` 填入：
- `DISCORD_TOKEN`、`DISCORD_GUILD_ID`、`ADMIN_IDS`
- `TDX_CLIENT_ID`、`TDX_CLIENT_SECRET`
- `WEB_DOMAIN=sharkyy.org`、`WEB_ACCESS_TOKEN=請設定強密碼`

啟動：

```powershell
python -m bot.main
```

- Web UI 預設開啟於 `http://localhost:8080`
- 若只想先單獨預覽網頁介面，可於 `.env` 設定 `WEB_ONLY=true`。
- 首頁最下方可顯示贊助區塊：把贊助頁網址填到 `DONATE_URL` 才會出現，留空則不顯示。

---

## 樹莓派 5 部署指南（Raspberry Pi OS ARM64）

### 1. 下載專案並一鍵安裝

```bash
git clone <你的_GITHUB_REPO_URL> /opt/rail-watch-bot
cd /opt/rail-watch-bot
chmod +x deploy/install_pi5.sh
./deploy/install_pi5.sh
```

> 若 `/opt` 需要權限，可改放在 `~/rail-watch-bot`，腳本會自動偵測路徑與當前使用者。

### 2. 設定 `.env`

```bash
nano .env
```

**務必設定 `WEB_ACCESS_TOKEN`**（可用以下指令產生隨機強密碼）：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

### 3. 啟用開機自動執行（systemd）

```bash
sudo cp /tmp/rail-bot.service /etc/systemd/system/rail-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now rail-bot
sudo journalctl -u rail-bot -f
```

### 4. 綁定網域 `sharkyy.org`（二選一）

#### 方案 A（推薦）：Cloudflare Tunnel（免開路由器 Port、自帶 HTTPS）

```bash
# 安裝 cloudflared (ARM64)
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64 -o /usr/local/bin/cloudflared
sudo chmod +x /usr/local/bin/cloudflared

# 登入並建立 Tunnel
cloudflared tunnel login
cloudflared tunnel create rail-watch
cp deploy/cloudflared-config.example.yml ~/.cloudflared/config.yml
nano ~/.cloudflared/config.yml   # 填入你的 Tunnel ID

# 綁定 DNS 並安裝為服務
cloudflared tunnel route dns rail-watch sharkyy.org
sudo cloudflared service install
sudo systemctl enable --now cloudflared
```

> 建議在 `.env` 將 `WEB_HOST=127.0.0.1`，僅讓本機 Tunnel 存取 8080 埠，安全性更高。

#### 方案 B：Caddy 反向代理（有公網 IP 並已轉發 80 / 443）

```bash
sudo apt install -y caddy
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

---

## Discord Slash Commands 一覽

| 指令 | 說明 |
| :--- | :--- |
| `/fare` | 查詢台鐵／高鐵票價與多票種組合總價 |
| `/watch add` | 新增個人監控（起訖站、日期、時段、票種、艙等） |
| `/watch list` | 檢視自己的監控清單與啟用配額 |
| `/watch toggle` / `remove` | 暫停、恢復或刪除監控 |
| `/watch check` | 手動即時檢查單筆監控的車次狀態 |
| `/settings notify` / `info` | 切換 DM 或頻道通知、檢視個人配額 |
| `/admin overview` / `limit` / `pause_user` / `refresh` | 管理員總覽、調額度、強制暫停與重整快取 |

---

## 後續更新部署指令（樹莓派 5）

```bash
cd /opt/rail-watch-bot
git pull
source .venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart rail-bot
```
