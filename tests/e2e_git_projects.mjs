// 无额外依赖的浏览器回归：隔离的临时 Git 仓库、配置和 Edge 配置目录。
// node tests/e2e_git_projects.mjs；可用 CWB_CHROME 指定 Chromium 系浏览器。
import {spawn} from 'node:child_process';
import {mkdtemp, mkdir, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';

const profile = await mkdtemp(join(tmpdir(), 'cwb-git-ui-'));
const historyMode = process.argv.includes('--history');
const searchMode = process.argv.includes('--search');
const usageMode = process.argv.includes('--usage');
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
  if (usageMode) await call('Page.addScriptToEvaluateOnNewDocument',{source:`
    localStorage.setItem('cwb.uu.prov','"codex"');
    localStorage.setItem('cwb.uu.range','"today"');
    const realFetch = window.fetch.bind(window);
    window.fetch = async (url, options) => {
      if (!['/api/usage','/api/usage-summary'].includes(url)) return realFetch(url,options);
      const {range,legacy,claudeScope} = JSON.parse(options.body);
      const stats = {
        claude:{requests:claudeScope === 'wb' ? 1 : 3,tokens:10000,cost:0.42},
        codex:{requests:26,tokens:1090000,cost:null}, agy:{requests:2,tokens:100000,cost:null}
      };
      const today = stats[legacy || 'claude'];
      if (url === '/api/usage-summary') return Response.json({today});
      const inRange = k => range === 'today' ? k : {...k,requests:99};
      const kpi = inRange(today);
      const providers = legacy ? undefined : Object.entries(stats).map(([id,k])=>({id,kpi:inRange(k)}));
      return Response.json({range,today,kpi,providers});
    };`});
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
  if (usageMode) {
    const summary = `document.querySelector('#hUse').textContent`;
    const pick = (key,value) => evaluate(`document.querySelector('.sj-body [data-k="${key}"] [data-v="${value}"]').click()`);
    await wait(`window.CWB?.uu && ${summary} === '今天 26 次请求 · 1.1M Token'`);
    assert.ok(await evaluate(`document.querySelector('#hUse').scrollWidth <= document.querySelector('#hUse').clientWidth`));
    await evaluate(`document.querySelector('#hMe').click()`);
    await wait(`document.querySelector('.sj-kpi .v')?.textContent === '26'`);
    await pick('range','7d');
    await wait(`document.querySelector('.sj-kpi .v')?.textContent === '99'`);
    assert.equal(await evaluate(summary),'今天 26 次请求 · 1.1M Token');
    await pick('uprov','agy');
    await wait(`${summary} === '今天 2 次请求 · 100K Token'`);
    await pick('uprov','claude');
    await wait(`${summary} === '今天 3 次请求 · $0.42'`);
    await pick('ucscope','wb');
    await wait(`${summary} === '今天 1 次请求 · $0.42'`);
    await pick('uprov','all');
    await wait(`${summary}.startsWith('今天 29 次请求 · ')`);
    await pick('urange','today');
    await pick('ucscope','all');
    await wait(`${summary}.startsWith('今天 31 次请求 · ')`);
    assert.deepEqual(errors,[]);
    console.log('通过：侧栏今日用量与设置一致，覆盖启动、订阅 Token、估算费用、跨时段、切换提供方、Claude 范围及全部合计');
  } else if (searchMode) {
    await wait('window.CWB?.S?.projects?.length');
    await evaluate(`(() => {
      const session = (sid, title, extra = {}) => ({sid, title, mtime: Date.now() / 1000, ...extra});
      window.searchProjects = [
        {name:'auth-manage',cwd:'/workspace/services/auth-manage',sessions:[session('auth-login','登录配置'),session('auth-busy','权限同步',{busy:true}),session('auth-pin','重要事项',{pinned:1}),session('auth-old','历史方案',{archived:true})]},
        {name:'业务平台',cwd:'/workspace/energy/platform',sessions:[session('energy','仪表盘')]},
        {name:'docs',cwd:'/workspace/team-one/docs',sessions:[]},
        {name:'docs',cwd:'/workspace/team-two/docs',sessions:[session('docs','接口说明')]},
        {name:'旧项目',cwd:'/archive/legacy',hidden:true,sessions:[session('legacy','归档记录')]},
      ];
      const fetch = window.fetch.bind(window);
      window.fetch = (url, options) => {
        if (url === '/api/search') return Promise.resolve(new Response(JSON.stringify({results:[]})));
        if (url === '/api/projects') return Promise.resolve(new Response(JSON.stringify({projects:searchProjects,boot:CWB.S.boot,home:'/workspace'})));
        return fetch(url,options);
      };
      CWB.S.projects = searchProjects; CWB.S.expanded = new Set(); CWB.S.hits = [];
      CWB.projectGit = () => document.createElement('div');
      CWB.renderSide();
    })()`);
    const search = async query => {
      await evaluate(`(() => { const field=document.querySelector('#filter'); field.value=${JSON.stringify(query)}; field.dispatchEvent(new Event('input',{bubbles:true})); })()`);
      return evaluate(`({projects:[...document.querySelectorAll('.proj')].map(e=>e.querySelector('.pname').textContent),sessions:[...document.querySelectorAll('.srow[data-sid]')].map(e=>e.dataset.sid),text:document.querySelector('#projects').textContent})`);
    };
    assert.equal(await evaluate("document.querySelector('#filter').placeholder"),'搜索项目或对话');
    await evaluate(`(() => { const box=document.querySelector('#projects'),spacer=document.createElement('div'); spacer.style.height='2000px'; box.appendChild(spacer); box.scrollTop=800; })()`);
    assert.ok(await evaluate("document.querySelector('#projects').scrollTop > 0"));
    let result = await search('AUTH-MANAGE');
    assert.equal(await evaluate("document.querySelector('#projects').scrollTop"),0);
    assert.deepEqual([...result.sessions].sort(),['auth-busy','auth-login','auth-old','auth-pin']);
    assert.equal(result.projects.every(name=>name==='auth-manage'),true);
    result = await search('energy/platform');
    assert.deepEqual(result.sessions,['energy']);
    assert.deepEqual(result.projects,['业务平台']);
    result = await search('业务');
    assert.deepEqual(result.sessions,['energy']);
    result = await search('team-one/docs');
    assert.equal(result.projects.length,1);
    assert.ok(result.text.includes('暂无对话'));
    result = await search('team-two/docs');
    assert.deepEqual(result.sessions,['docs']);
    result = await search('登录配置');
    assert.deepEqual(result.sessions,['auth-login']);
    result = await search('旧项目');
    assert.deepEqual(result.sessions,['legacy']);
    assert.ok(result.text.includes('已归档'));
    await evaluate('CWB.sideFilter = s => !!s.busy');
    result = await search('auth-manage');
    assert.deepEqual(result.sessions,['auth-busy']);
    await evaluate('CWB.sideFilter = null; CWB.S.hits = [{sid:"stale",title:"旧搜索结果",snip:"旧关键字",mtime:0}]');
    result = await search('不存在的项目');
    assert.deepEqual(result.sessions,[]);
    assert.ok(result.text.includes('没有匹配的项目或对话'));
    assert.ok(!result.text.includes('旧搜索结果'));
    await search('auth-manage');
    await evaluate('document.querySelector("#filter").dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}))');
    assert.equal(await evaluate('CWB.S.filter'),'');
    assert.equal(await evaluate('CWB.S.expanded.size'),0);
    assert.equal(await evaluate("document.querySelectorAll('.proj').length"),4);
    await evaluate('document.querySelector(".st-mode [data-m=status]").click()');
    result = await search('auth-manage');
    assert.ok(result.sessions.includes('auth-login'));
    assert.ok(!result.sessions.includes('energy'));
    await mkdir('.run/git-qa',{recursive:true});
    const png = await call('Page.captureScreenshot',{format:'png'});
    await writeFile('.run/git-qa/project-search.png',Buffer.from(png.data,'base64'));
    await evaluate(`searchProjects.push(...Array.from({length:30}, (_,i)=>({name:'demo'+i,cwd:'/workspace/demo'+i,sessions:[]})))`);
    await evaluate(`document.querySelector('#hProj').click()`);
    assert.ok(await evaluate(`document.activeElement.matches('.h-projm input')`));
    const pickSearch = async q => {
      await evaluate(`(() => { const field=document.querySelector('.h-projm input'); field.value=${JSON.stringify(q)}; field.dispatchEvent(new Event('input',{bubbles:true})); })()`);
      return evaluate(`[...document.querySelectorAll('.h-projm [role=menuitemradio]')].filter(b=>b.offsetHeight).map(b=>b.dataset.key)`);
    };
    await evaluate(`document.querySelector('.h-proj-list').scrollTop=500`);
    assert.ok(await evaluate(`document.querySelector('.h-proj-list').scrollTop>0 && document.querySelector('.h-projm input').getBoundingClientRect().bottom <= document.querySelector('.h-proj-list').getBoundingClientRect().top`));
    assert.deepEqual(await pickSearch('业务'),['p:/workspace/energy/platform']);
    assert.deepEqual(await pickSearch('不存在'),[]);
    assert.ok(await evaluate(`document.querySelector('.h-projm .h-note').offsetHeight && document.querySelector('.h-projm [role=menuitem]').offsetHeight`));
    assert.equal((await pickSearch('')).length,35);
    assert.deepEqual(await pickSearch(' TEAM-TWO/docs '),['p:/workspace/team-two/docs']);
    await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
    await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Enter',code:'Enter',windowsVirtualKeyCode:13});
    await evaluate(`document.querySelector('#hProj').click()`);
    assert.equal(await evaluate(`document.querySelector('.h-projm input').value`),'');
    assert.equal(await evaluate(`document.querySelector('.h-projm [aria-checked=true]').dataset.key`),'p:/workspace/team-two/docs');
    console.log('通过：新对话项目搜索、长列表滚动、无匹配、清空、回车选中同名项目及重新打开');
    assert.deepEqual(errors,[]);
    console.log('通过：项目名称和路径、中文、同名项目、空项目、归档与置顶、标题搜索、状态筛选、过期结果清理、Esc 恢复及状态视图搜索');
  } else if (historyMode) {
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
