# AI-HUB 兼容宿主（实验性）

让**现有 AI-HUB App 不加修改**连接当前工作台。宿主插件源码默认取相邻目录：

```text
ai-projects/
├── pty-cli-workbench/
└── dsh-mobile-plugin/
```

DSH 在这里只承担 Cordis、配对、E2EE、局域网和 AI-HUB 中转的运行容器；实际对话仍由工作台的 Claude PTY、Codex app-server 和 Antigravity ACP 驱动。不会为接入修改模型请求头，也不会把工作台主令牌交给手机。

## 启动与配对

本次适配基线：`dsh-mobile-plugin` **0.5.223**（`pty-bridge` 分支），隔离环境使用 `@deepseek-ai/dsh` **0.2.2-rc.5**。需要 Node.js **≥ 24.9.0**、pnpm 和已启动的工作台。默认 Node.js 版本过低时，启动脚本会在 nvm 中查找兼容版本，仅对本次启动生效。**插件的纯上游 `main` 不包含工作台桥接**，即使版本号相同也不能直接用。

在 `pty-cli-workbench` 根目录执行：

```bash
git -C ../dsh-mobile-plugin branch --show-current  # 通常为 pty-bridge
./ai_hub/start.sh --offline
```

如果插件在其他位置，使用 `AI_HUB_PLUGIN_DIR=/绝对路径/dsh-mobile-plugin ./ai_hub/start.sh --offline`。脚本检查桥接文件，不会自动切换分支或更新源码。

1. 手机和电脑接入同一局域网。在工作台打开 **设置 → AI-HUB**，或在本机访问 `http://127.0.0.1:3080/api/relay/panel`。远程 PWA 不开放宿主管理操作。
2. 在配对面板开启远程访问，确认局域网入口正在监听，再生成配对码，用 AI-HUB App 扫码。宿主已启动不等于远程访问已开启。
3. 不再使用时执行 `./ai_hub/stop.sh`。这只停止 AI-HUB 宿主，不影响工作台和正在运行的 CLI。

## 远程电脑（独立于 Tailscale）

两台电脑都要使用带电脑桥接的 `pty-bridge` 插件和新版工作台。升级后，先重启工作台后台，再重启 AI-HUB 宿主；仅刷新网页不会更新后端。原有 **设置 → 远程访问** 的 Tailscale 配置和手机配对不需要更改。

1. 两台电脑都启动工作台和 AI-HUB 宿主，进入 **设置 → AI-HUB → 远程电脑**。先在同一局域网验证；跨网络需有支持远程电脑的可达线路，手机文字公用中转不能承载电脑窗口。
2. 在被控电脑 A 点「生成本机绑定信息」，在电脑 B 点「添加远程电脑」并粘贴。邀请只能使用一次，10 分钟有效。仅发给可信电脑：对方能操作项目、文件和 CLI。
3. 在 B 点「在桌面端打开」，通过插件的独立窗口或浏览器访问 A 的工作台。面板沿用上游 DSH 文案，实际打开的页面由 A 决定。旧 DSH 电脑授权不会自动升级成工作台授权，请在升级后重新绑定。
4. 在 B「停止访问」只结束本次连接；在 A「可访问本机的电脑」中撤销授权会断开该电脑的连接，并阻止重新连接。两者都不停止 A 上的 CLI。

被控端只通过当前用户私有的 `.run/desk-<端口>/web.sock` 接收插件已经鉴权的电脑流，不向网络开放工作台管理端口。远程页面沿用 Tailscale 的接口限制，不能管理宿主、修改远程授权或重启工作台。工作台主令牌不参与电脑配对。AI-HUB 宿主运行时，工作台不会因长时间无窗口而自动退出；系统休眠或关机仍会中断连接。

## 线路模式

| 启动方式 | 行为 |
| --- | --- |
| `./ai_hub/start.sh` 或设置页「启动宿主」 | 沿用启动进程的 `CWB_AI_HUB_OFFLINE`，未设置时为 `0`，按插件默认策略运行 |
| `./ai_hub/start.sh --offline` | 强制为 `1`，禁用公用中转（Public Relay）和 Cloudflare 快速隧道 |
| `./ai_hub/start.sh --all-transports` | 强制为 `0`，恢复插件默认线路策略，仍尊重各线路开关和可用性 |

**`--offline` 不等于仅限局域网，也不禁止联网。** 它不会关闭已配置的自定义中转、Cloudflare 命名隧道、FRP 等其他线路。只需局域网时，请同时在面板核对其他线路。安装依赖时 pnpm 也可能访问网络。

线路模式只在启动时读取，不会保存在面板中。切换模式或更新插件代码后，先停止宿主再启动，例如：

```bash
./ai_hub/stop.sh
./ai_hub/start.sh --all-transports
```

## 连接方式

0.5.209 已移除 MQTT 保底线路。新的公用中转与用户配置的 AI-HUB relay 是两种不同的线路；面板显示「中转隧道未启用」不能说明所有公网线路都已关闭。

| 线路 | 用途与配置 |
| --- | --- |
| 局域网 IPv4 / IPv6 | 手机与电脑在同一网络时优先直连 |
| 公用中转（Public Relay） | 自动保底。`publicRelayFallback: false` 可关闭；没有可用清单时保持休眠，不保证有公网线路 |
| AI-HUB relay | 在本机面板配置自己的中转地址 |
| Cloudflare | 快速隧道按需启动；命名隧道使用自行配置的固定域名和凭据 |
| Tailcat / P2P | 由插件管理的直连隧道和点对点连接 |
| ZeroNews | 使用对应客户端和面板配置 |
| FRP / 自定义 TCP | 自建穿透服务或固定直连地址 |
| Tailscale | 将 Mac 的 tailnet 地址作为手动直连地址，与原 PWA 互不冲突 |

## 启动排查

- **找不到插件或缺少桥接文件**：检查 `AI_HUB_PLUGIN_DIR` 和当前分支，确认插件中有 `host.js`、`package.json` 以及 `lib/mobile/workbench/` 下的 `proxy.js` 和 `config.js`。
- **终端能启动，原生应用不能启动**：脚本在系统 PATH 不完整时补查 nvm 默认版本目录、`~/Library/pnpm` 和 Homebrew 路径。自定义安装可在终端配置好 PATH 后启动。
- **依赖安装或宿主启动失败**：运行 `tail -n 80 .run/ai-hub/host.log` 查看原因。脚本按锁文件安装工作台宿主和插件依赖，并用 `--ignore-scripts` 跳过依赖安装脚本。DSH 配置默认隔离在 `.run/ai-hub/dsh/`，无需清空配对数据。

## 当前适配范围

- 工作台项目/会话列表、历史消息和工具卡投影；
- Claude、Codex、Antigravity 新建会话（通过 AI-HUB 的 CLI 预设标识）；
- 文本与图片发送、queue/steer、停止、改名、归档、置顶和已读同步；
- 工作台权限审批与 AskUserQuestion 的回答映射；
- 三家模型目录和当前会话模型/思考强度切换；
- 工作台 SSE → AI-HUB mux → 原有加密移动 SSE。

DSH 专属的插件安装、宿主设置、日程、Forge 等写操作在 Workbench 模式下明确拒绝。已有会话不能在 Claude/Codex/Antigravity 之间换家；请新建对应 CLI 的会话。

## 验证状态与边界

**历史真机验证（2026-12-11，升级至 0.5.209 前）**：现有 AI-HUB App 扫码配对成功，可以新建对话并收到回复。0.5.223 适配后仍需重新验证配对、收发消息、审批、图片、queue/steer、模型切换、断线恢复和公网连接。上游的阿里云一键搭建与离线推送尚未在工作台模式下验收。

桥接代码位于插件的 `lib/mobile/workbench/`，测试位于 `test/workbench-bridge.test.cjs`。自动测试可以证明字段映射、队列、模型、审批和断连处理，但不能替代逐项真机联调：AI-HUB 手机 App 源码不在这个公开仓库里，部分业务字段和客户端降级行为只能从宿主实现与真机验证确认。

当前工作台已有的 Tailscale PWA 保持独立、可继续使用。AI-HUB 兼容宿主是可选组件，不改变工作台的默认 Python 依赖和启动流程。

## 测试

在工作台目录运行 `node --test tests/e2e_ai_hub_desktop.cjs`。测试用临时凭据、回环网络和真实 Python 请求处理器验证绑定、首页、模拟项目、权限限制、事件流和撤销，不连接真实设备。`node tests/e2e_ai_hub_ui.mjs` 需要正在运行的工作台、AI-HUB 和 Edge。

在插件目录运行桥接测试：

```bash
node --test test/workbench-bridge.test.cjs
node test/lan-direct-e2e.cjs
node test/sidecar-facade.cjs
```

宿主已启动且已在面板开启局域网入口时，可运行真实加密协议冒烟测试：

```bash
DSH_HOME="$PWD/../pty-cli-workbench/.run/ai-hub/dsh" node test/workbench-live.cjs
```

该脚本创建一次性测试设备，加密读取会话与历史，结束时吊销设备；不发送消息。脚本不会打印配对票据或设备凭据。
