// 两台电脑都在回环上模拟。使用真实工作台 Handler、插件配对/加密流/本地网关；不读写用户绑定。
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { once } = require('node:events');
const { spawn } = require('node:child_process');
const root = path.resolve(__dirname, '..');
const plugin = require('node:module').createRequire(path.resolve(process.env.AI_HUB_PLUGIN_DIR || path.join(root, '../dsh-mobile-plugin'), 'host.js'));

test('AI-HUB 电脑绑定 → 工作台网页、项目、事件流 → 撤销', { timeout: 20000 }, async t => {
  const tmp = fs.mkdtempSync('/tmp/cwb-desk-');
  Object.assign(process.env, { CWB_AI_HUB: '1', CWB_WORKBENCH_ROOT: tmp, CWB_PORT: '47982',
    DSH_HOME: tmp, DEVICE_CREDENTIALS_FILE: path.join(tmp, 'devices.json'), DSH_MOBILE_REMOTE_STORE: path.join(tmp, 'bindings.json') });
  const py = spawn(path.join(root, '.venv/bin/python'), ['-B', '-c', `
import os, sys, server as s
s.RUN_DIR = os.path.join(os.environ['CWB_WORKBENCH_ROOT'], '.run')
s.TOKEN = 'local-only-test-master'
s.API = {'remote-me': s.RM.api_me, 'projects': lambda b: {'projects': [{'cwd': '/remote/project'}]}}
srv = s.RM.start_desktop(s.Handler)
print('ready', flush=True)
sys.stdin.read()
srv.shutdown()
srv.server_close()
`], {cwd: root, stdio: ['pipe', 'pipe', 'inherit']});
  t.after(async () => {
    py.stdin.end();
    if (py.exitCode === null) await once(py, 'exit');
    fs.rmSync(tmp, {recursive: true, force: true});
  });
  const [ready] = await Promise.race([once(py.stdout, 'data'), once(py, 'exit')]);
  assert.equal(String(ready).trim(), 'ready');
  const { mountRemoteComputers } = plugin('./lib/remote/runtime.cjs');
  const { pairComputer, openRemoteStream } = plugin('./lib/remote/transport.cjs');
  const { createLocalGateway } = plugin('./lib/remote/local.cjs');
  const credentials = plugin('./lib/shared/credentials-entry.js').credentialsEntry();
  const server = http.createServer((req, res) => host.handlePair(req, res));
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const route = { url: `http://127.0.0.1:${server.address().port}`, channel: 'lan' };
  const state = { name: 'A', instanceId: 'computer-a', cloudflareUrl: route.url };
  const ctx = { effect(fn) { t.after(fn()); } };
  const host = mountRemoteComputers({ ctx, state, credentials, registerRoute() {}, lanPortInUse: () => 0 });
  server.on('upgrade', host.handleUpgrade);
  t.after(() => server.close());
  const { invite } = await host.mintInvite();
  const binding = await pairComputer(invite, {routes: [route], name: 'B'});
  const record = credentials.find(binding.credential, state.instanceId);
  assert.equal(record.remoteWorkbench, true);
  assert.deepEqual(record.permissions, []);
  delete record.remoteWorkbench;
  await assert.rejects(openRemoteStream(binding, route), {code:'REMOTE_REVOKED'});
  record.remoteWorkbench = true;
  const local = createLocalGateway({connect: () => openRemoteStream(binding, route)});
  t.after(() => local.close());
  const {url} = await local.start();
  const origin = new URL(url).origin;
  const [entry] = await once(http.get(url, {headers:{'sec-fetch-mode':'navigate', 'sec-fetch-dest':'document'}}), 'response');
  entry.resume();
  assert.equal(entry.statusCode, 303);
  const cookie = entry.headers['set-cookie'][0].split(';')[0];
  const get = p => fetch(origin + p, {headers:{cookie, origin}});
  const post = p => fetch(origin + p, {method:'POST', headers:{cookie, origin, 'Content-Type':'application/json'}, body:'{}'});
  assert.deepEqual(await local.probe(), {ok:true, title:'Claude 工作台'});
  assert.equal((await fetch(origin + '/')).status, 401);
  const html = await (await get('/')).text();
  assert.match(html, /data-cwb-remote="ai-hub"/);
  assert.doesNotMatch(html, /local-only-test-master|cwb_desktop=/);
  assert.equal((await (await post('/api/remote-me')).json()).id, 'ai-hub:' + binding.keyId);
  assert.equal((await (await post('/api/projects')).json()).projects[0].cwd, '/remote/project');
  for (const p of ['/api/ai-hub-stop', '/api/remote-enable', '/api/remote-forget', '/api/restart-service', '/hook/test', '/mcp']) {
    assert.equal((await post(p)).status, 403, p);
  }
  const events = await get('/events?t=');
  assert.equal(events.headers.get('content-type'), 'text/event-stream');
  const reader = events.body.getReader();
  assert.match(Buffer.from((await reader.read()).value).toString(), /: hi/);
  assert.equal((await get('/static/ux-r.js')).status, 200);
  credentials.revokeDevice(state.instanceId, binding.deviceId);
  host.revoke(binding.deviceId);
  const closed = await reader.read().then(r => r.done, () => true);
  assert.ok(closed);
  await assert.rejects(openRemoteStream(binding, route), {code:'REMOTE_REVOKED'});
});
