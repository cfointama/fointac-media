#!/usr/bin/env bash
# Run monitor + scan every N minutes, appending to data/scan_log.txt.
# Settings (API key, KALSHI_AGENT_MODE, KALSHI_AGENT_AUTO) come from data/.env.
# Before the live cutover this paper-trades; after it, it trades live only if
# KALSHI_AGENT_MODE=live, and never paper-trades.
# Usage: scripts/scan_loop.sh [minutes] [max_runs]
cd "$(dirname "$0")/.." || exit 1
[ -f data/.env ] && . data/.env
mins=${1:-15}; runs=${2:-0}; n=0
mkdir -p data
while :; do
  {
    echo "=== $(date -u +%FT%TZ) ==="
    python3 -m kalshi_agent monitor
    python3 -m kalshi_agent scan --top 3 $([ -n "$SLACK_WEBHOOK_URL" ] && echo --slack)
  } >> data/scan_log.txt 2>&1
  n=$((n+1)); [ "$runs" -gt 0 ] && [ "$n" -ge "$runs" ] && break
  sleep $((mins*60))
done
