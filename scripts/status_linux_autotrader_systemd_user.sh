#!/usr/bin/env bash
set -euo pipefail

SERVICE_NAME="stockpredict-autotrader.service"

systemctl --user status "$SERVICE_NAME" --no-pager || true
echo ""
echo "Recent logs:"
journalctl --user -u "$SERVICE_NAME" -n 80 --no-pager || true

