/* 11-27：左栏顶部“待处理”队列——跨项目只列需要你动手的对话，减少挨个展开项目找红点。
   入队：等你确认（s.attention 或有挂起的授权）、跑完未读（C.ux.isUnread）。进行中不需要你，只在标题行计数。
   每条复用 app.js 的 sessionRow（点击、右键、多选都和项目里一样），外面单独包一层：
   ux-w.js 按“同一容器里的父对话”挪子任务、折叠，包一层后队列里的行不会被挪走或收起。
   在其他 onSide 装饰（未读点、提供方标识、子任务箭头）之前插入，让它们也作用到队列的行。
   搜索或按状态筛选时不显示（免得和筛选结果混在一起）。
   11-29：对话区顶部提示条（#qBar，在 #top 下面）：正在看某个对话、而别的对话在等你时出现，
   “另外 N 个对话在等你：左栏队列的第一条”，点一下跳过去；× 先关掉，有新的对话进来再出现。和左栏队列共用 collect()，不受左栏筛选影响。 */
(() => {
// app.js 整个包在 IIFE 里，S、$、esc、renderSide、sessionRow 都从 window.CWB 取
const C = window.CWB;
if (!C || typeof C.sessionRow !== 'function' || typeof C.renderSide !== 'function') return;
const {S, $, esc} = C;

const unread = sid => { try { return !!(C.ux && C.ux.isUnread && C.ux.isUnread(sid)); } catch { return false; } };
const permSids = () => { const m = S.perms; return new Set(m ? [...m.values()].map(p => p && p.sid).filter(Boolean) : []); };

function collect() {
  const ask = [], done = [], perms = permSids();
  let busy = 0;
  for (const p of S.projects || []) {
    if (p.hidden) continue;  // 归档的项目不进队列
    for (const s of p.sessions || []) {
      if (s.archived) continue;
      if (s.attention || perms.has(s.sid)) ask.push([s, p]);
      else if (s.busy) busy++;
      else if (s.sid !== S.cur && unread(s.sid)) done.push([s, p]);  // 正在看的那条不算未读
    }
  }
  const byTime = (a, b) => (b[0].mtime || 0) - (a[0].mtime || 0);
  ask.sort(byTime); done.sort(byTime);
  return {ask, done, busy};
}

/* 11-29：卡片里每条两行：第一行“[等确认] 标题 …… 时间”（标题占满，左栏窄，一行塞不下项目名和提供方），
   第二行小字“项目名 · 提供方”；提供方标识（ux-v 加在行上的 .pv-tag / .v-ptag）在队列里由 CSS 隐藏，挪到第二行 */
const PROV = {codex: 'Codex', agy: 'Antigravity'};
function item(s, p, why) {
  const w = document.createElement('div');
  w.className = 'q-item';
  const row = C.sessionRow(s, false), st = row.querySelector('.stitle');
  if (st) st.insertAdjacentHTML('afterbegin', `<span class="q-why ${why === 'ask' ? 'ask' : 'done'}">${why === 'ask' ? '等确认' : '已完成'}</span>`);
  w.appendChild(row);
  const sub = document.createElement('div');
  sub.className = 'q-sub';
  sub.title = p.cwd || '';
  sub.textContent = [p.name || '', PROV[s.prov] || ''].filter(Boolean).join(' · ');
  w.appendChild(sub);
  return w;
}

const MAX = 5;  // 11-29：队列最多先列 5 条，其余收进“展开其余 N 个”（太长会把项目挤下去）
const openKey = 'cwb.q.more';
const moreOpen = () => { try { return localStorage.getItem(openKey) === '1'; } catch { return false; } };
const setMore = on => { try { if (on) localStorage.setItem(openKey, '1'); else localStorage.removeItem(openKey); } catch {} };
let lastSig = '';
const sigOf = ({ask, done, busy}) => ask.map(x => x[0].sid).join(',') + '|' + done.map(x => x[0].sid).join(',') + '|' + busy;

function renderQueue() {
  const box = $('#projects');
  if (!box) return;
  box.querySelector(':scope > .q-box')?.remove();
  if ((S.filter || '').trim() || C.sideFilter) return;
  const c = collect(), {ask, done, busy} = c, n = ask.length + done.length;
  lastSig = sigOf(c);
  const q = document.createElement('div');
  q.className = 'q-box' + (n ? '' : ' empty');
  const busyTxt = busy ? `<span class="q-busy">进行中 ${busy}</span>` : '';
  if (!n) {
    q.innerHTML = `<div class="q-head"><span class="q-ok">✓</span><span>没有待处理</span><span class="grow"></span>${busyTxt}</div>`;
  } else {
    q.innerHTML = `<div class="q-head"><span class="q-ttl">待处理</span><span class="q-n">${n}</span><span class="grow"></span>${busyTxt}</div>`;
    const list = [...ask.map(x => [...x, 'ask']), ...done.map(x => [...x, 'done'])];
    const open = moreOpen(), shown = open || list.length <= MAX ? list : list.slice(0, MAX);
    for (const [s, p, why] of shown) q.appendChild(item(s, p, why));
    if (list.length > MAX) {
      const t = document.createElement('button');
      t.type = 'button'; t.className = 'q-more';
      t.textContent = open ? '收起' : `展开其余 ${list.length - MAX} 个`;
      t.onclick = () => { setMore(!open); C.renderSide(); };
      q.appendChild(t);
    }
  }
  box.prepend(q);
}

/* ---------- 对话区顶部提示条 ---------- */
let dismissed = new Set();  // 点 × 时在等的那些；之后只要有不在里面的新对话，提示条就再出现
function renderBar(c) {
  const top = $('#top');
  if (!top) return;
  let bar = $('#qBar');
  const ask = c.ask.filter(x => x[0].sid !== S.cur), done = c.done, all = [...ask, ...done], n = all.length;
  const show = !!S.cur && n > 0 && all.some(x => !dismissed.has(x[0].sid));
  if (!show) {
    if (!n) dismissed = new Set();  // 全处理完了，下次重新开始算
    if (bar) { bar.hidden = true; bar._sig = ''; }
    return;
  }
  // 推荐左栏队列的第一条（等确认在前，同类按最近活动），两边顺序一致
  const [t, tp] = ask[0] || done[0], why = ask.length ? 'ask' : 'done';
  const sig = S.cur + '|' + all.map(x => x[0].sid).join(',') + '|' + t.sid + '|' + (t.title || '');
  if (bar && bar._sig === sig && !bar.hidden) return;
  if (!bar) {
    bar = document.createElement('div'); bar.id = 'qBar';
    top.after(bar);
  }
  bar._sig = sig;
  const rest = n - 1;
  bar.innerHTML = `<button type="button" class="qb-main" title="打开：${esc(t.title || '')}">` +
    `<span class="qb-dot ${why}"></span><span class="qb-lead">另外 ${n} 个对话在等你：</span>` +
    `<span class="qb-why ${why}">${why === 'ask' ? '等确认' : '已完成'}</span>` +
    `<span class="qb-t">${esc(t.title || '未命名对话')}</span><span class="qb-p">${esc(tp.name || '')}</span>` +
    (rest ? `<span class="qb-rest">还有 ${rest} 个</span>` : '') + '<span class="qb-go">去处理 →</span></button>' +
    '<button type="button" class="qb-x" title="先不管，有新的再提醒" aria-label="关闭">×</button>';
  bar.querySelector('.qb-main').onclick = () => C.openSession(t.sid);
  bar.querySelector('.qb-x').onclick = () => { dismissed = new Set(all.map(x => x[0].sid)); bar.hidden = true; bar._sig = ''; };
  bar.hidden = false;
}

// 排在已有 onSide 链的最前面：先插队列，再让其他模块装饰（包括队列里的行）
const prev = C.onSide;
C.onSide = (...a) => {
  try { renderQueue(); renderBar(collect()); } catch (e) { console.error(e); }
  if (prev) return prev(...a);
};
// 换了对话（S.cur 变了）也要重算提示条：当前对话不算“另外”
const prevLoad = C.onLoad;
C.onLoad = (...a) => {
  try { if (prevLoad) prevLoad(...a); } finally { try { renderBar(collect()); } catch (e) { console.error(e); } }
};
if (S.projects && S.projects.length) C.renderSide();
/* 跑完变未读、看过变已读只走 ux-c.js 的 decorate()（只改圆点，不重画左栏）：每 1.5 秒比一下队列成员，变了才重画左栏 */
setInterval(() => {
  if (document.hidden) return;
  try {
    const c = collect(), filtering = !!(S.filter || '').trim() || !!C.sideFilter;
    if (!filtering && sigOf(c) !== lastSig) C.renderSide();  // 重画左栏时 onSide 里会顺带更新提示条
    else renderBar(c);
  } catch (e) { console.error(e); }
}, 1500);
})();
