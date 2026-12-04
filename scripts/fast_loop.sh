#!/usr/bin/env bash
# BTC 15-minute markets: every minute, settle / sell early / enter.
# Appends to data/fast_log.txt. Settings come from data/.env.
# Usage: scripts/fast_loop.sh [seconds] [max_runs]
cd "$(dirname "$0")/.." || exit 1
[ -f data/.env ] && . data/.env
secs=${1:-60}; runs=${2:-0}; n=0
mkdir -p data
while :; do
  start=$(date +%s)
  timeout 50 python3 -m kalshi_agent fast >> data/fast_log.txt 2>&1 || echo "[$(date -u +%FT%TZ)] fast pass failed or timed out (exit $?)" >> data/fast_log.txt
  n=$((n+1)); [ "$runs" -gt 0 ] && [ "$n" -ge "$runs" ] && break
  left=$(( secs - ($(date +%s) - start) )); [ "$left" -gt 0 ] && sleep "$left"
done
