<p align="center">
  <img src="docs/images/logo.webp" width="104" alt="Rail Watch 標誌" />
</p>

<h1 align="center">SharkYY Rail Watch｜雙鐵監票機器人</h1>

<p align="center">
  盯著台鐵和高鐵的餘位，有人退票就用 Discord 通知你。
</p>

![Rail Watch 網頁面板：台鐵與高鐵的餘位、票價和大學生優惠](docs/images/overview.webp)

車票賣完了，又不想一直重新整理官網？把路線、日期和時段交給 Rail Watch，它會定時查詢餘位。一有座位釋出，就在 Discord 列出所有符合的車次，並附上官網連結讓你去訂票。

專為親友小群組設計：每個人在 Discord 管理自己的監控，查同一條路線時只呼叫一次 API，用免費的 TDX 額度就能運作。

> **本專案不會替你訂票。** 不破解驗證碼、不自動送出訂單或佔位，也不儲存身分證字號與帳密。訂票請到官方網站完成。本專案與台鐵、高鐵公司無關。

## 畫面

| 餘位與票價 | 車站選擇 | 時間選擇 |
| :---: | :---: | :---: |
| <img src="docs/images/mobile-board.webp" width="250" alt="手機版餘位列表，標出大學生折扣與折後票價" /> | <img src="docs/images/mobile-station-picker.webp" width="250" alt="依縣市分組的車站選擇器" /> | <img src="docs/images/mobile-time-picker.webp" width="250" alt="圓形指針的時間選擇器" /> |
| 有位的車次排在最前面 | 依縣市或支線分組，也能直接搜尋 | 轉動指針選擇時段 |

<sub>截圖使用示範資料。台鐵班次取自官網時刻表，座位狀態與高鐵班次為虛構。</sub>

### Discord 通知範例

> **台鐵餘位提醒｜臺北 → 花蓮**
>
> **座位有限**｜3 班（原本已售完）<br>
> **22 次** 普悠瑪｜07:05 → 09:13｜大學生 7折 **$408**<br>
> **428 次** 自強(3000)｜13:52 → 16:21｜大學生 8折 **$466**<br>
> **436 次** 自強(3000)｜18:00 → 20:15｜大學生 5折 **$292**
>
> 訂票網站：開啟台鐵官網，查看這些車次並訂票

## 功能

- **餘位通知**：從「已售完」變成有位就立即通知，可發到頻道或私訊。台鐵的連結已帶入日期、起訖站與時段，每班車旁邊都有「訂票」按鈕。
- **大學生優惠**：台鐵標出每班車的 5／7／8 折與折後票價；高鐵列出 5 折、75 折、88 折的價格，並附上官網的適用車次連結。
- **票價試算**：支援全票、孩童、敬老、愛心的多人組合。
- **網頁面板**：電腦和手機都能用，可新增監控、即時檢查、看通知紀錄，也能設定存取密碼。
- **額度控管**：依本月剩餘的 TDX 額度自動調整查詢頻率，剩餘額度少時會自動放慢。

## 運作方式

```mermaid
flowchart LR
  A[TDX 官方餘位資料] --> B[排程查詢<br/>相同路線合併]
  B --> C{和上次比較<br/>有座位釋出？}
  C -- 有 --> D[Discord 通知<br/>附官網連結]
  C -- 沒有 --> E[等下一輪]
  B --> F[(SQLite)]
  F --> G[網頁面板]
```

多久查一次：

| | 查詢頻率 |
| :--- | :--- |
| **台鐵** | 乘車日當天與前一天最快每 2 分鐘；一週內放寬為 4 倍間隔，更早為 12 倍 |
| **高鐵** | 乘車日當天每 12 分鐘；其他日子每天 10:05、16:05、22:05 |

- 新增監控後會立即查第一次，不必等下一輪。
- 高鐵的查詢時間是配合 TDX 的更新頻率。
- 台鐵只包含對號車，區間車免訂位，不在餘位資料內。
- 本月呼叫達 `TDX_MONTHLY_CALLS`（免費會員約 4,500 次）時，暫停台鐵自動查詢。

## 本地快速啟動

建議使用 Python 3.11 以上，並準備 [Discord Bot Token](https://discord.com/developers/applications) 和免費的 [TDX 金鑰](https://tdx.transportdata.tw/)。

**Windows（PowerShell）**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

> 找不到 `python` 時，請改用你安裝的 Python 完整路徑，或在編輯器裡選擇 Python 環境後再執行。只有第一行需要，之後都用 `.venv` 裡的 Python。

**macOS / Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

編輯 `.env`：

| 設定 | 說明 |
| :--- | :--- |
| `DISCORD_TOKEN` | Discord Bot Token |
| `DISCORD_GUILD_ID` | 伺服器 ID，填了指令會更快出現 |
| `ADMIN_IDS` | 管理員的 Discord User ID |
| `TDX_CLIENT_ID`、`TDX_CLIENT_SECRET` | TDX 金鑰 |
| `DEFAULT_NOTIFY_CHANNEL_ID` | 預設通知頻道，留空則私訊 |
| `WEB_ACCESS_TOKEN` | 網頁存取密碼。**對外開放前務必設定**：進得去的人都能看到並修改所有監控 |
| `WEB_DOMAIN` | 你自己的網域，只用來顯示在網頁左上角，留空則顯示目前網址 |
| `DONATE_URL` | 贊助頁網址，留空則不顯示贊助區塊 |

啟動後打開 <http://localhost:8080>：

```powershell
.\.venv\Scripts\python.exe -m bot.main      # Windows
```

```bash
.venv/bin/python -m bot.main                # macOS / Linux
```

只想看網頁介面，可在 `.env` 設定 `WEB_ONLY=true`。

---

## 樹莓派 5 部署指南（Raspberry Pi OS ARM64）

### 1. 下載專案並一鍵安裝

```bash
git clone https://github.com/Larryeng/rail-watch-bot.git /opt/rail-watch-bot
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

### 4. 對外開放（選用）

只在自己電腦或家裡網路使用的話，可以跳過這一步。

要從外面連線，請準備一個自己的網域，並從下面兩個方案選一個。**範例中的 `rail.example.com` 都要換成你的網域。**

> - 網域上已經有網站時，請用子網域（例如 `rail.你的網域`），否則原本的網站會連不上。
> - 對外開放前務必設定 `WEB_ACCESS_TOKEN`。
> - 建議在 `.env` 設定 `WEB_HOST=127.0.0.1`，外面就不能繞過 HTTPS 直接連 8080 埠。

#### 方案 A（推薦）：Cloudflare Tunnel（免開路由器 Port、自帶 HTTPS）

網域的 DNS 需要交給 Cloudflare 代管。

```bash
# 安裝 cloudflared（ARM64）
sudo curl -L -o /usr/local/bin/cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64
sudo chmod +x /usr/local/bin/cloudflared

# 登入並建立 Tunnel
cloudflared tunnel login
cloudflared tunnel create rail-watch
cp deploy/cloudflared-config.example.yml ~/.cloudflared/config.yml
nano ~/.cloudflared/config.yml   # 填入 Tunnel ID、使用者名稱和你的網域

# 綁定 DNS 並安裝為服務
cloudflared tunnel route dns rail-watch rail.example.com
sudo cloudflared --config "$HOME/.cloudflared/config.yml" service install
sudo systemctl enable --now cloudflared
```

#### 方案 B：Caddy 反向代理（有公網 IP 並已轉發 80 / 443）

```bash
sudo apt install -y caddy
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile   # 換成你的網域
sudo systemctl reload caddy
```

---

## Discord Slash Commands 一覽

| 指令 | 說明 |
| :--- | :--- |
| `/fare` | 查詢台鐵／高鐵票價與多票種組合總價（同樣先選縣市） |
| `/watch add` | 新增個人監控：先選縣市再選車站，並設定日期、時段、票種與艙等 |
| `/watch list` | 檢視自己的監控清單與啟用配額 |
| `/watch toggle` / `remove` | 暫停、恢復或刪除監控（從選單選，標出日期與起訖站） |
| `/watch check` | 手動即時檢查單筆監控的車次狀態（同樣從選單選） |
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

---

## 專案結構

| 路徑 | 內容 |
| :--- | :--- |
| `bot/adapters/` | TDX 連線，以及台鐵、高鐵的資料轉換 |
| `bot/scheduler.py` | 排程查詢、狀態比對與通知 |
| `bot/cogs/` | Discord 指令 |
| `bot/web/`、`web/` | 網頁 API 與前端（無需建置） |
| `bot/station_groups.py` | 車站的縣市與支線分組 |
| `bot/student_discount.py` | 台鐵大學生優惠車次表，官網更新時需手動修改 |
| `deploy/` | 樹莓派部署腳本與設定 |

## 資料來源

- 餘位、票價與時刻：交通部 [TDX 運輸資料流通服務](https://tdx.transportdata.tw/)
- 台鐵大學生優惠車次表與車站分組：國營臺灣鐵路股份有限公司
- 高鐵大學生優惠的適用車次須經書面同意才能引用，因此只附上官網連結，不自動抓取

## 授權

本專案採用 [MIT 授權](LICENSE)。網頁內附的 Inter 字型不在此限，採用 [SIL Open Font License 1.1](web/static/fonts/Inter-LICENSE.txt)。
