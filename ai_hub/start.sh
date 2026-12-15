#!/bin/bash
# Start the optional, isolated AI-HUB-compatible host for pty-cli-workbench.
set -euo pipefail
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLUGIN_DIR="${AI_HUB_PLUGIN_DIR:-$(cd "$DIR/.." && pwd)/dsh-mobile-plugin}"
PORT="${CWB_PORT:-47821}"
export DSH_HOME="${AI_HUB_DSH_HOME:-$DIR/.run/ai-hub/dsh}"
export DSH_MOBILE_PROFILE="${AI_HUB_PROFILE:-cwb}"
export CWB_AI_HUB=1
export CWB_WORKBENCH_ROOT="$DIR"
export CWB_PORT="$PORT"
# Safe first run: no AI-HUB relay, MQTT fallback or Cloudflare download/tunnel.
# Set CWB_AI_HUB_OFFLINE=0 only when configuring external routes deliberately.
export CWB_AI_HUB_OFFLINE="${CWB_AI_HUB_OFFLINE:-1}"
PROFILE="$DSH_HOME/profiles/$DSH_MOBILE_PROFILE"
RUN="$DIR/.run/ai-hub"
PIDFILE="$RUN/host.pid"

if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
  echo "AI-HUB 宿主已在运行（PID $(cat "$PIDFILE")）"
  exit 0
fi
if [ ! -f "$PLUGIN_DIR/host.js" ] || [ ! -f "$PLUGIN_DIR/package.json" ]; then
  echo "找不到 dsh-mobile-plugin：$PLUGIN_DIR" >&2
  echo "可设置 AI_HUB_PLUGIN_DIR=/path/to/dsh-mobile-plugin" >&2
  exit 1
fi
if ! command -v pnpm >/dev/null 2>&1; then
  echo "需要先安装 pnpm" >&2
  exit 1
fi

mkdir -p "$PROFILE" "$RUN"
PNPM_FLAGS=(--config.minimum-release-age=0 --config.strict-dep-builds=false)
pnpm --dir "$DIR/ai_hub" install --frozen-lockfile "${PNPM_FLAGS[@]}" 2>&1 | tee -a "$RUN/host.log"
pnpm --dir "$PLUGIN_DIR" install --frozen-lockfile "${PNPM_FLAGS[@]}" 2>&1 | tee -a "$RUN/host.log"
if [ ! -f "$PROFILE/package.json" ]; then
  node -e 'require("node:fs").writeFileSync(process.argv[1], JSON.stringify({name:"cwb-ai-hub-profile",private:true,dependencies:{"@deepseek-ai/dsh":"0.2.2-rc.5"},dsh:{profile:{bundles:["@deepseek-ai/dsh-base","@deepseek-ai/dsh-web-app"]}}},null,2)+"\n",{mode:0o600})' "$PROFILE/package.json"
fi
if [ ! -f "$PROFILE/pnpm-workspace.yaml" ]; then
  printf 'packages:\n  - .\n\nnodeLinker: hoisted\nautoInstallPeers: true\n' > "$PROFILE/pnpm-workspace.yaml"
fi
pnpm --dir "$PROFILE" install --config.auto-install-peers=true "${PNPM_FLAGS[@]}" 2>&1 | tee -a "$RUN/host.log"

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
