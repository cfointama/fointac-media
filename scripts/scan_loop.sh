#!/usr/bin/env bash
# Run monitor + scan (paper mode) every 15 minutes, appending to data/scan_log.txt.
# Usage: scripts/scan_loop.sh [minutes] [max_runs]
cd "$(dirname "$0")/.." || exit 1
mins=${1:-15}; runs=${2:-0}; n=0
mkdir -p data
while :; do
  {
    echo "=== $(date -u +%FT%TZ) ==="
    KALSHI_AGENT_MODE=paper python3 -m kalshi_agent monitor
    KALSHI_AGENT_MODE=paper python3 -m kalshi_agent scan --top 3 $([ -n "$SLACK_WEBHOOK_URL" ] && echo --slack)
  } >> data/scan_log.txt 2>&1
  n=$((n+1)); [ "$runs" -gt 0 ] && [ "$n" -ge "$runs" ] && break
  sleep $((mins*60))
done
