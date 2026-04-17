#!/usr/bin/env bash
set -euo pipefail

TARGET="${TARGET:-polymarket_health}"
URL="${URL:-https://clob.polymarket.com/health}"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-30}"
PYTHON_BIN="${PYTHON_BIN:-python3.12}"

echo "Starting latency monitor..."
echo "TARGET=${TARGET}"
echo "URL=${URL}"
echo "INTERVAL_SECONDS=${INTERVAL_SECONDS}"

while true; do
  "${PYTHON_BIN}" -m src.monitor.latency_probe --target "${TARGET}" --url "${URL}"
  sleep "${INTERVAL_SECONDS}"
done
