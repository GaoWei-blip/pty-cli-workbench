// 无额外依赖的浏览器回归：隔离的临时 Git 仓库、配置和 Edge 配置目录。
// node tests/e2e_git_projects.mjs；可用 CWB_CHROME 指定 Chromium 系浏览器。
import {spawn} from 'node:child_process';
import {mkdtemp, mkdir, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const profile = await mkdtemp(join(tmpdir(), 'cwb-git-ui-'));
const historyMode = process.argv.includes('--history');
const server = spawn('.venv/bin/python', ['-B', '-I', historyMode ? 'tests/test_local_history.py' : 'tests/test_git_projects.py', '--serve'], {stdio:['ignore','pipe','pipe']});
let browser, socket, stderr = '';
server.stderr.on('data', b => { stderr += b; });
function matchOutput(stream, pattern) {
  return new Promise((resolve, reject) => {
    let output = '';
    const timer = setTimeout(() => { cleanup(); reject(new Error('启动超时：' + output.slice(-800))); }, 20000);
    const listener = b => { output += b; const match = output.match(pattern); if (match) { cleanup(); resolve(match); } };
    const cleanup = () => { clearTimeout(timer); stream.off('data', listener); };
    stream.on('data', listener);
  });
}
try {
  const fx = JSON.parse((await matchOutput(server.stdout, /(\{[^\n]+\})/))[1]);
  const executable = process.env.CWB_CHROME || '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge';
  browser = spawn(executable, ['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check',
    '--remote-debugging-port=0','--user-data-dir=' + profile,'about:blank'], {stdio:['ignore','ignore','pipe']});
  const ws = (await matchOutput(browser.stderr, /DevTools listening on (ws:\/\/[^\s]+)/))[1];
  socket = new WebSocket(ws);
  await new Promise((resolve,reject) => { socket.onopen=resolve; socket.onerror=reject; });
  let id = 0;
  const pending = new Map(), errors = [];
  socket.onmessage = ev => {
    const m = JSON.parse(ev.data);
    if (m.id) { const cb = pending.get(m.id); if (cb) { pending.delete(m.id); m.error ? cb.reject(new Error(JSON.stringify(m.error))) : cb.resolve(m.result); } }
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
  };
  const send = (method, params = {}, sessionId) => new Promise((resolve,reject) => {
    const i=++id; pending.set(i,{resolve,reject}); socket.send(JSON.stringify({id:i,method,params,sessionId}));
  });
  const target = (await send('Target.getTargets')).targetInfos.find(t => t.type === 'page');
  const session = (await send('Target.attachToTarget',{targetId:target.targetId,flatten:true})).sessionId;
  const call = (method,params={}) => send(method,params,session);
  await call('Runtime.enable'); await call('Page.enable');
  await call('Emulation.setDeviceMetricsOverride',{width:1440,height:960,deviceScaleFactor:1,mobile:false});
  await call('Page.addScriptToEvaluateOnNewDocument',{source:
    `localStorage.setItem('cwb.q.mode','"project"');localStorage.setItem('cwb.expanded',${JSON.stringify(JSON.stringify([fx.project,fx.web].filter(Boolean)))});localStorage.setItem('cwb.pref.startup','"new"');`});
  await call('Page.navigate',{url:`http://127.0.0.1:${fx.port}/?t=${fx.token}`});
  const evaluate = async expression => {
    const r = await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result.value;
  };
  const wait = async expression => {
    for (let n=0;n<100;n++) { if (await evaluate(expression)) return; await new Promise(r=>setTimeout(r,100)); }
    throw new Error('等待页面状态超时：' + expression);
  };
  const repoButton = cwd => `[...document.querySelectorAll('[data-git-repo]')].find(b=>b.dataset.gitRepo===${JSON.stringify(cwd)})`;
  const select = async cwd => {
    await evaluate(`${repoButton(cwd)}.click()`);
    await wait(`CWB.pane.R.review?.top===${JSON.stringify(cwd)}`);
  };
  if (historyMode) {
    await wait("window.CWB?.S?.projects?.some(p=>p.sessions.some(s=>s.prov==='codex'))");
    const project = await evaluate('CWB.S.projects[0]');
    assert.equal(project.sessions.length,2);
    assert.equal(project.cwd,fx.project);
    const codex = project.sessions.find(s=>s.prov==='codex');
    await evaluate(`CWB.openSession(${JSON.stringify(codex.sid)})`);
    await wait("document.querySelector('#feed').textContent.includes('Codex 历史内容 719')");
    assert.equal(await evaluate('CWB.S.cwd'),fx.project);
    assert.equal(await evaluate(`CWB.api('page',{sid:${JSON.stringify(codex.sid)},before:CWB.S.byId.keys().next().value,n:120}).then(d=>d.items[0].text)`),'Codex 历史内容 0');
    await evaluate(`CWB.openSession(${JSON.stringify(fx.claude)})`);
    await wait("document.querySelector('#feed').textContent.includes('Claude 历史回答')");
    const search = await evaluate("CWB.api('search',{q:'Codex 历史内容'}).then(d=>d.results.some(r=>r.prov==='codex'))");
    assert.equal(search,true);
    const check = await evaluate("CWB.api('history-test-check')");
    assert.deepEqual(check,{unchanged:true,copies:0});
    await mkdir('.run/git-qa',{recursive:true});
    const png = await call('Page.captureScreenshot',{format:'png'});
    await writeFile('.run/git-qa/history.png',Buffer.from(png.data,'base64'));
    assert.deepEqual(errors,[]);
    console.log('通过：Claude/Codex 本机历史同项目显示；正文、分页、搜索正常；原始记录未变，未创建工作台副本；页面无异常');
  } else {
  await wait("document.querySelectorAll('[data-git-repo]').length >= 3");
  assert.equal(await evaluate("document.querySelectorAll('.git-fold').length"),1);
  await select(fx.web);
  assert.equal(await evaluate('CWB.S.cur'),null);
  assert.equal(await evaluate('CWB.S.cwd'),'');
  await evaluate("document.querySelector('.rv-name').click()");
  await wait("document.querySelector('.rv-diff')?.textContent.includes('web change')");
  await select(fx.api);
  assert.equal(await evaluate("document.querySelectorAll('.rv-diff').length"),0);
  await evaluate("[...document.querySelectorAll('.rv-file')].find(e=>e.dataset.pathKey==='sample.txt').querySelector('.rv-name').click()");
  await wait("document.querySelector('.rv-diff')?.textContent.includes('api change')");
  assert.equal(await evaluate("document.querySelector('.rv-diff').textContent.includes('web change')"),false);
  console.log('通过：无对话查看仓库；切换仓库后同名文件差异不串仓库');

  // 点击真实按钮，但替换 AI 发送和新建接口，避免启动 CLI 或提交改动。
  assert.equal(await evaluate("document.querySelector('.racts [data-a=claude]').disabled"),false);
  await evaluate(`(() => {
    const originalApi = CWB.api, originalSend = CWB.sendText;
    window.commitCalls = [];
    window.restoreCommitTest = () => { CWB.api = originalApi; CWB.sendText = originalSend; CWB.clearMain(); };
    CWB.api = async (name, body) => {
      if (name !== 'new') return originalApi(name, body);
      commitCalls.push(['new', body.cwd]);
      return {sid:'commit-target', cwd:body.cwd, title:'提交目标', items:[], opts:{}};
    };
    CWB.sendText = async text => commitCalls.push(['send', CWB.S.cur, text]);
    CWB.S.cur = 'unrelated'; CWB.S.cwd = '/unrelated';
    document.querySelector('.racts [data-a=claude]').click();
  })()`);
  await wait("window.commitCalls?.some(c=>c[0]==='send')");
  const commitCalls = await evaluate('window.commitCalls');
  assert.deepEqual(commitCalls[0],['new',fx.project]);
  assert.equal(commitCalls[1][1],'commit-target');
  assert.ok(commitCalls[1][2].includes(fx.api));
  assert.ok(commitCalls[1][2].endsWith('不要推送。'));
  await evaluate('restoreCommitTest()');
  console.log('通过：真实按钮按仓库所属项目新建并发送，不发送到无关对话');

  // 已有提交行为也必须作用于选中仓库，而不是空的/父级对话目录。
  await select(fx.web);
  await evaluate("document.querySelector('.racts [data-a=commit]').click()");
  await wait("!document.querySelector('#modal').hidden && document.querySelector('#card .ask')");
  await evaluate("document.querySelector('#card .ask').value='UI repository target test';document.querySelector('#card [data-a=ok]').click()");
  await wait("CWB.pane.R.review?.counts?.files===0");
  assert.equal(await evaluate(`${repoButton(fx.web)}.textContent.includes('干净')`),true);
  const untouched = await evaluate(`CWB.api('git-status',{cwd:${JSON.stringify(fx.api)}}).then(d=>d.counts.files)`);
  assert.equal(untouched,2);
  console.log('通过：提交目标是选中的 web 仓库，api 改动保持原样');

  await evaluate(`(async()=>{CWB.askText=async()=> 'packages/deep';const p=CWB.S.projects.find(p=>p.cwd===${JSON.stringify(fx.project)});await CWB.projectMenuExtra(p).find(x=>x.label==='添加 Git 仓库…').fn()})()`);
  await wait(`CWB.pane.R.review?.top===${JSON.stringify(fx.deep)}`);
  assert.equal(await evaluate("document.querySelector('.git-fold').textContent.includes('3')"),true);
  await evaluate(`CWB.S.cur='test-session';CWB.S.cwd=${JSON.stringify(fx.project)}`);
  assert.equal(await evaluate('CWB.sessionGitCwd()'),fx.deep);
  await evaluate(`CWB.S.cwd=${JSON.stringify(fx.web + '/src')}`);
  assert.equal(await evaluate('CWB.sessionGitCwd()'),fx.web);
  await select(fx.api);
  assert.equal(await evaluate('CWB.S.cwd'),fx.web + '/src');
  console.log('通过：添加深层仓库；记住上次选择；子目录自动匹配；审阅不改变对话目录');

  await call('Emulation.setDeviceMetricsOverride',{width:1100,height:900,deviceScaleFactor:1,mobile:false});
  await evaluate("CWB.fitPane()");
  const overflow = await evaluate("[...document.querySelectorAll('.git-repo')].filter(e=>e.scrollWidth>e.clientWidth+1).map(e=>e.textContent)");
  assert.deepEqual(overflow,[]);
  await mkdir('.run/git-qa',{recursive:true});
  const png = await call('Page.captureScreenshot',{format:'png'});
  await writeFile('.run/git-qa/multi-repo.png',Buffer.from(png.data,'base64'));
  assert.deepEqual(errors,[]);
  console.log('通过：窄侧栏无溢出，页面无 JavaScript 异常；截图 .run/git-qa/multi-repo.png');
  }
} catch (e) {
  console.error(stderr.slice(-1200));
  throw e;
} finally {
  socket?.close();
  if (browser) { browser.kill('SIGTERM'); await new Promise(r=>browser.exitCode!==null?r():browser.once('exit',r)); }
  server.kill('SIGTERM');
  await new Promise(r=>server.exitCode!==null?r():server.once('exit',r));
  await rm(profile,{recursive:true,force:true});
}
