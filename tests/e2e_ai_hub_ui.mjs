// Real Edge UI smoke test for Settings → AI-HUB. No npm packages, no real CLI calls.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';

const EDGE = process.env.CWB_EDGE || '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge';
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const token = fs.readFileSync(`${ROOT}/.run/token-47821`, 'utf8').trim();
const profile = fs.mkdtempSync('/tmp/cwb-ai-hub-edge-');
const browser = spawn(EDGE, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
  `--user-data-dir=${profile}`, 'about:blank',
], { stdio: ['ignore', 'ignore', 'pipe'] });

let ws;
let nextId = 0;
const pending = new Map();
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function connect(url) {
  return new Promise((resolve, reject) => {
    ws = new WebSocket(url);
    ws.addEventListener('open', () => resolve());
    ws.addEventListener('error', reject);
    ws.addEventListener('message', event => {
      const data = JSON.parse(String(event.data));
      if (!data.id || !pending.has(data.id)) return;
      const { resolve: ok, reject: fail } = pending.get(data.id);
      pending.delete(data.id);
      if (data.error) fail(new Error(JSON.stringify(data.error)));
      else ok(data.result || {});
    });
  });
}

function send(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params }));
  });
}

async function evaluate(expression) {
  const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
  return result.result && result.result.value;
}

async function waitFor(expression, timeout = 20000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    if (await evaluate(`!!(${expression})`)) return;
    await sleep(200);
  }
  throw new Error(`等待超时：${expression}`);
}

async function framePanelText() {
  const tree = await send('Page.getFrameTree');
  const stack = [tree.frameTree];
  while (stack.length) {
    const frame = stack.pop();
    if (frame && frame.frame && frame.frame.url.includes('127.0.0.1:3080')) {
      const world = await send('Page.createIsolatedWorld', { frameId: frame.frame.id, worldName: 'cwb-ai-hub-test' });
      const result = await send('Runtime.evaluate', {
        expression: 'document.body ? document.body.innerText : ""',
        contextId: world.executionContextId, returnByValue: true,
      });
      return result.result && result.result.value || '';
    }
    stack.push(...(frame && frame.childFrames || []));
  }
  return '';
}

try {
  let port = 0;
  let stderr = '';
  browser.stderr.on('data', chunk => { stderr += chunk; });
  const deadline = Date.now() + 15000;
  while (!port && Date.now() < deadline) {
    const match = /DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)/.exec(stderr);
    if (match) port = Number(match[1]);
    else await sleep(100);
  }
  if (!port) throw new Error('Edge 没有启动 DevTools 监听');
  let pages;
  for (let i = 0; i < 50; i++) {
    try { pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json(); break; }
    catch { await sleep(100); }
  }
  const target = (pages || []).find(item => item.type === 'page');
  if (!target) throw new Error('Edge 没有可用页面');
  await connect(target.webSocketDebuggerUrl);
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 860, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `http://127.0.0.1:47821/?t=${encodeURIComponent(token)}` });
  await waitFor('window.CWB && window.CWB.openSettings');
  await evaluate("CWB.openSettings('aiHub'); true");
  await waitFor(`document.querySelector('#sjSet .sj-nav [data-s=aiHub].on') && document.querySelector('.sj-ai-frame iframe')`);
  const local = await evaluate(`(() => {
    const frame = document.querySelector('.sj-ai-frame iframe');
    return {
      title: document.querySelector('.sj-body h2').textContent,
      status: document.querySelector('.sj-body').innerText.includes('已就绪'),
      src: frame && frame.getAttribute('src'),
      sandbox: frame && frame.getAttribute('sandbox'),
    };
  })()`);
  if (!local.status || local.title !== 'AI-HUB' || !local.src || !local.sandbox.includes('allow-scripts')) {
    throw new Error(`本机 AI-HUB 页面断言失败：${JSON.stringify(local)}`);
  }
  let panel = '';
  for (let i = 0; i < 40 && panel.length < 100; i++) { panel = await framePanelText(); await sleep(250); }
  if (panel.length < 100) throw new Error('iframe 内没有读到完整面板内容');
  if (panel.includes('本项目需要具备') || panel.includes('ModelGo')) throw new Error('提示卡或推广条仍在面板中');
  const screenshot = await send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync('/tmp/cwb-ai-hub-settings.png', Buffer.from(screenshot.data, 'base64'));

  // Simulate the remote marker in the disposable browser: no iframe is allowed.
  await evaluate('CWB.closeSettings(); window.CWB_R = {remote: true}; CWB.openSettings("aiHub"); true');
  await waitFor(`document.querySelector('.sj-body').innerText.includes('127.0.0.1')`);
  const remote = await evaluate(`({iframe: !!document.querySelector('.sj-ai-frame iframe'), text: document.querySelector('.sj-body').innerText})`);
  if (remote.iframe || !remote.text.includes('电脑上的工作台')) throw new Error('远程模式仍会创建本机 iframe');
  console.log(JSON.stringify({ local, panelTextLength: panel.length, remoteIframe: remote.iframe, screenshot: '/tmp/cwb-ai-hub-settings.png' }, null, 2));
} finally {
  try { if (ws) ws.close(); } catch {}
  browser.kill('SIGTERM');
  await sleep(300);
  fs.rmSync(profile, { recursive: true, force: true });
}
