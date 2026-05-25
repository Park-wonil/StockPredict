#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_NAME="stockpredict-autotrader.service"
SYSTEMD_USER_DIR="$HOME/.config/systemd/user"
SERVICE_PATH="$SYSTEMD_USER_DIR/$SERVICE_NAME"
LOG_DIR="$ROOT_DIR/logs"
MODE="${1:---paper-orders}"

if [[ "$MODE" != "--paper-orders" && "$MODE" != "--auto-trading" && "$MODE" != "--dry-run" ]]; then
  echo "usage: $0 [--paper-orders|--auto-trading|--dry-run]" >&2
  exit 2
fi

PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$ROOT_DIR/trading_bot/.venv/bin/python"
fi
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

mkdir -p "$SYSTEMD_USER_DIR" "$LOG_DIR"

cat > "$SERVICE_PATH" <<SERVICE
[Unit]
Description=StockPredict AutoTrader
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT_DIR
Environment=PYTHONUNBUFFERED=1
Environment=PORT=8080
ExecStart=$PYTHON_BIN main.py --web $MODE
Restart=always
RestartSec=10
StartLimitIntervalSec=300
StartLimitBurst=10
StandardOutput=append:$LOG_DIR/autotrader.systemd.out.log
StandardError=append:$LOG_DIR/autotrader.systemd.err.log

[Install]
WantedBy=default.target
SERVICE

systemctl --user daemon-reload
systemctl --user enable "$SERVICE_NAME"
systemctl --user restart "$SERVICE_NAME"

echo "installed: $SERVICE_PATH"
echo "mode: $MODE"
echo "status: systemctl --user status $SERVICE_NAME"
echo "logs: journalctl --user -u $SERVICE_NAME -f"
echo ""
echo "For boot without an interactive login, run once:"
echo "  sudo loginctl enable-linger $(whoami)"

