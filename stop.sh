#!/bin/bash
# 停止 Claude 工作台后台服务（会结束它启动的所有 claude 进程）。留一个标记，启动器的看护就不会把它重新拉起来
# 第十三轮 E：claude 在终端守护进程 ptyd 里，停掉后台服务后再让 ptyd 退出（它会先按原规则结束所有 claude）
DIR="$(cd "$(dirname "$0")" && pwd)"; PORT="${CWB_PORT:-47821}"
# 11-29：不带 -y 必须确认（只想让后端改动生效应该用 restart.sh，不会结束对话）。
#   非终端（管道、AI 助手的命令工具）没法问，就拒绝执行——曾有助手用 `echo n | ./stop.sh` 测试，管道不算终端，确认被跳过，停掉了所有对话
if [ "$1" != "-y" ]; then
  echo "这会结束所有正在运行的对话（Claude、Codex、Antigravity）。"
  echo "只想让后端改动生效，请改用 ./restart.sh（对话不受影响）。"
  if [ ! -t 0 ]; then
    echo "不是在终端里运行，没法确认，未执行。确实要全部停止请加 -y：./stop.sh -y"
    exit 1
  fi
  read -r -p "仍要全部停止吗？[y/N] " ans
  case "$ans" in y|Y|yes|YES) ;; *) echo "已取消"; exit 0 ;; esac
fi
mkdir -p "$DIR/.run"; touch "$DIR/.run/stopped-$PORT"
pkill -TERM -f "$DIR/server.py" && echo 已停止 || echo 未在运行
P="$(head -1 "$DIR/.run/ptyd-$PORT.lock" 2>/dev/null)"
if [ -n "$P" ] && ps -p "$P" -o command= 2>/dev/null | grep -q "ptyd.py"; then
  sleep 0.5; kill -TERM "$P" && echo 已结束终端守护进程
fi
