#!/bin/bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PIDFILE="$DIR/.run/ai-hub/host.pid"
if [ ! -f "$PIDFILE" ]; then
  echo "AI-HUB 宿主未由启动脚本运行"
  exit 0
fi
read -r PID < "$PIDFILE"
if kill -0 "$PID" 2>/dev/null; then
  kill -TERM "$PID"
  for _ in $(seq 1 20); do
    kill -0 "$PID" 2>/dev/null || break
    sleep 0.25
  done
fi
rm -f "$PIDFILE"
echo "AI-HUB 宿主已停止（工作台和正在运行的 CLI 不受影响）"
