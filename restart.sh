#!/bin/bash
# 只重启后台服务（server.py），正在跑的 Claude 对话不受影响（CLI 在终端守护进程 ptyd 里）。
# 改了 Python 后端、想让它生效时用这个，不要用 stop.sh（stop.sh 会结束所有对话）。
#   ./restart.sh          立即重启；有 Codex / Antigravity 对话正在回复时先等它们空闲（它们由后台服务直接持有）
#   ./restart.sh --idle   等所有对话都空闲再重启（改了 ptyd.py 时用：新服务会在空闲时换掉旧的 ptyd）
# 前端（static/ 下的文件）改了不需要重启，在工作台里按 ⌘R 刷新即可。
DIR="$(cd "$(dirname "$0")" && pwd)"; PORT="${CWB_PORT:-47821}"
PY="$DIR/.venv/bin/python"
pid_of() { ps -ax -o pid=,command= | awk -v s="$DIR/server.py" 'index($0, s) && !/awk/ {print $1; exit}'; }

OLD="$(pid_of)"
if [ -z "$OLD" ]; then
  echo "后台服务没在运行，直接启动"
  exec "$DIR/start.sh" --server
fi
if [ "$1" = "--idle" ]; then
  "$PY" -I "$DIR/restart_when_idle.py"
  echo "已安排：所有对话都空闲后重启后台服务（进度见 .run/restart_when_idle.log）"
  exit 0
fi
"$PY" -I "$DIR/restart_when_idle.py" --server-now
echo "正在重启后台服务（旧进程 ${OLD}）…"
LOG="$DIR/.run/restart_when_idle.log"; said=""; gone=0
for _ in $(seq 1 600); do
  NEW="$(pid_of)"
  if [ -n "$NEW" ] && [ "$NEW" != "$OLD" ]; then echo "已重启：新进程 ${NEW}"; exit 0; fi
  # 旧服务结束后新服务通常由工作台 App 的看护拉起（每 20 秒）；App 没开时没人拉，等 20 秒还没有就自己启动
  if [ -z "$NEW" ]; then
    gone=$((gone + 1))
    if [ "$gone" -ge 20 ]; then echo "工作台 App 没把新服务拉起来，直接启动"; "$DIR/start.sh" --server; gone=-30; fi
  fi
  if [ -z "$said" ] && tail -1 "$LOG" 2>/dev/null | grep -q "等 Codex / Antigravity"; then
    echo "有 Codex / Antigravity 对话正在回复，等它们空闲后再换（Ctrl+C 不影响，重启会在后台继续）"; said=1
  fi
  sleep 1
done
echo "10 分钟还没换好，重启仍在后台等待；看 .run/restart_when_idle.log"
