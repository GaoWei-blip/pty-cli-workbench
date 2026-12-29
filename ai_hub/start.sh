#!/bin/bash
# Start the optional, isolated AI-HUB-compatible host for pty-cli-workbench.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLUGIN_DIR="${AI_HUB_PLUGIN_DIR:-$(cd "$DIR/.." && pwd)/dsh-mobile-plugin}"
PORT="${CWB_PORT:-47821}"
export DSH_HOME="${AI_HUB_DSH_HOME:-$DIR/.run/ai-hub/dsh}"
export DSH_MOBILE_PROFILE="${AI_HUB_PROFILE:-cwb}"
export CWB_AI_HUB=1
export CWB_WORKBENCH_ROOT="$DIR"
export CWB_PORT="$PORT"
# 显式参数优先。离线模式只限制公用中转与 Cloudflare 快速隧道，不是网络隔离。
case "$#:${1:-}" in
  1:--all-transports) export CWB_AI_HUB_OFFLINE=0 ;;
  1:--offline) export CWB_AI_HUB_OFFLINE=1 ;;
  0:) export CWB_AI_HUB_OFFLINE="${CWB_AI_HUB_OFFLINE:-0}" ;;
  *) echo "用法：$0 [--offline|--all-transports]" >&2; exit 2 ;;
esac
case "$CWB_AI_HUB_OFFLINE" in
  0) mode="插件默认线路：按配置和可用性启用公用中转与 Cloudflare 快速隧道" ;;
  1) mode="离线模式：禁用公用中转与 Cloudflare 快速隧道，其他已配置线路不变" ;;
  *) echo "CWB_AI_HUB_OFFLINE 只接受 0 或 1" >&2; exit 2 ;;
esac
PROFILE="$DSH_HOME/profiles/$DSH_MOBILE_PROFILE"
RUN="$DIR/.run/ai-hub"
PIDFILE="${AI_HUB_PIDFILE:-$RUN/host.pid}"

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "AI-HUB 宿主已在运行（PID $(cat "$PIDFILE")）"
  echo "线路模式只在启动时生效；需要切换请先运行 ./ai_hub/stop.sh"
  exit 0
fi
mkdir -p "$RUN"
# 原生 App 只传系统 PATH；优先沿用终端已有的工具，否则补上用户安装目录。
if ! command -v node >/dev/null || ! command -v pnpm >/dev/null; then
  NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
  if [ -s "$NVM_DIR/alias/default" ]; then
    version=$(cat "$NVM_DIR/alias/default")
    PATH="$PATH:$NVM_DIR/versions/node/v${version#v}/bin"
  fi
  export PATH="$PATH:${PNPM_HOME:-$HOME/Library/pnpm}:/opt/homebrew/bin:/usr/local/bin"
fi
# 安装阶段尚未启动 node，失败时也要在设置页提示的日志里留下原因。
install_deps() {
  pnpm --dir "$1" install --ignore-scripts "$2" 2>&1 | tee -a "$RUN/host.log"
}
if [ ! -f "$PLUGIN_DIR/host.js" ] || [ ! -f "$PLUGIN_DIR/package.json" ]; then
  echo "找不到 dsh-mobile-plugin：$PLUGIN_DIR" | tee -a "$RUN/host.log" >&2
  echo "可设置 AI_HUB_PLUGIN_DIR=/path/to/dsh-mobile-plugin" >&2
  exit 1
fi
if [ ! -f "$PLUGIN_DIR/lib/mobile/workbench/proxy.js" ] || [ ! -f "$PLUGIN_DIR/lib/mobile/workbench/config.js" ]; then
  echo "缺少工作台桥接文件：${PLUGIN_DIR}。请切换至 pty-bridge 分支，或用 AI_HUB_PLUGIN_DIR 指向带桥接的插件目录。" | tee -a "$RUN/host.log" >&2
  exit 1
fi
node_supports_dsh() {
  "$1" -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit(major > 24 || (major === 24 && minor >= 9) ? 0 : 1)'
}
if ! command -v node >/dev/null || ! node_supports_dsh node; then
  for candidate in "${NVM_DIR:-$HOME/.nvm}"/versions/node/v*/bin/node; do
    if [ -x "$candidate" ] && node_supports_dsh "$candidate"; then
      export PATH="${candidate%/node}:$PATH"
      break
    fi
  done
  if ! command -v node >/dev/null || ! node_supports_dsh node; then
    echo "AI-HUB 需要 Node.js 24.9.0 或更高版本，请检查 PATH 或 nvm" | tee -a "$RUN/host.log" >&2
    exit 1
  fi
fi
if ! command -v pnpm >/dev/null 2>&1; then
  echo "需要先安装 pnpm" | tee -a "$RUN/host.log" >&2
  exit 1
fi

echo "$mode" | tee -a "$RUN/host.log"
install_deps "$DIR/ai_hub" --frozen-lockfile
install_deps "$PLUGIN_DIR" --frozen-lockfile
mkdir -p "$PROFILE"
if [ ! -f "$PROFILE/package.json" ]; then
  node -e 'require("node:fs").writeFileSync(process.argv[1], JSON.stringify({name:"cwb-ai-hub-profile",private:true,dependencies:{"@deepseek-ai/dsh":"0.2.2-rc.5"},dsh:{profile:{bundles:["@deepseek-ai/dsh-base","@deepseek-ai/dsh-web-app"]}}},null,2)+"\n",{mode:0o600})' "$PROFILE/package.json"
fi
if [ ! -f "$PROFILE/pnpm-workspace.yaml" ]; then
  printf 'packages:\n  - .\n\nnodeLinker: hoisted\nautoInstallPeers: true\n' > "$PROFILE/pnpm-workspace.yaml"
fi
install_deps "$PROFILE" --config.auto-install-peers=true

nohup node "$PLUGIN_DIR/host.js" >> "$RUN/host.log" 2>&1 < /dev/null &
echo "$!" > "$PIDFILE"
for _ in $(seq 1 240); do
  if curl -s --noproxy '*' --max-time 1 http://127.0.0.1:3080/api/mobile/v1/health | grep -q '"ok":true'; then
    echo "AI-HUB 宿主已启动（PID $(cat "$PIDFILE")）"
    echo "配对面板：http://127.0.0.1:3080/api/relay/panel"
    echo "工作台：http://127.0.0.1:$PORT"
    exit 0
  fi
  if ! kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
    echo "AI-HUB 宿主启动失败，请查看 $RUN/host.log" >&2
    exit 1
  fi
  sleep 0.25
done
echo "AI-HUB 宿主尚未就绪，请查看 $RUN/host.log" >&2
exit 1
