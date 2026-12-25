#!/usr/bin/env bash
set -euo pipefail

# ─────────────────────────────────────────────────────────────
# Raspberry Pi 5 一鍵安裝腳本（Debian Bookworm / Trixie ARM64）
# 使用方式：
#   chmod +x deploy/install_pi5.sh
#   ./deploy/install_pi5.sh
# ─────────────────────────────────────────────────────────────

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
echo "==> 安裝路徑: ${APP_DIR}"

echo "==> [1/5] 更新系統套件與安裝 Python 環境..."
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git sqlite3

echo "==> [2/5] 建立虛擬環境並安裝依賴..."
cd "${APP_DIR}"
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "==> [3/5] 準備環境變數檔..."
if [ ! -f .env ]; then
  cp .env.example .env
  echo "    已建立 .env，請務必填入金鑰與 WEB_ACCESS_TOKEN！"
else
  echo "    已存在 .env，保留原設定。"
fi

echo "==> [4/5] 建立資料目錄..."
mkdir -p data

echo "==> [5/5] 產生客製化 systemd 服務檔..."
CURRENT_USER="$(whoami)"
SERVICE_FILE="/tmp/rail-bot.service"
sed -e "s|User=pi|User=${CURRENT_USER}|g" \
    -e "s|/opt/rail-watch-bot|${APP_DIR}|g" \
    deploy/rail-bot.service > "${SERVICE_FILE}"

echo ""
echo "✅ 安裝完成！接下來請執行："
echo "  1. 編輯金鑰：nano ${APP_DIR}/.env"
echo "     （強烈建議設定 WEB_ACCESS_TOKEN 保護 sharkyy.org！）"
echo "  2. 測試啟動：${APP_DIR}/.venv/bin/python -m bot.main"
echo "  3. 安裝為開機自動執行服務："
echo "     sudo cp ${SERVICE_FILE} /etc/systemd/system/rail-bot.service"
echo "     sudo systemctl daemon-reload"
echo "     sudo systemctl enable --now rail-bot"
echo "  4. 查看日誌：sudo journalctl -u rail-bot -f"
