#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.stockpredict.autotrader"

if launchctl print "gui/$(id -u)/$LABEL"; then
  :
else
  echo "not loaded: $LABEL"
fi

echo
echo "recent stdout:"
tail -n 40 "$ROOT_DIR/logs/autotrader.launchd.out.log" 2>/dev/null || true

echo
echo "recent stderr:"
tail -n 40 "$ROOT_DIR/logs/autotrader.launchd.err.log" 2>/dev/null || true
