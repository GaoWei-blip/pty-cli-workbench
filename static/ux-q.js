/* 12-03：左栏“按状态”视图 + 跳到下一个需要你的对话 + 稍后提醒。替代原来左栏顶部的“待处理”卡片和对话区顶部的提示条。
   参考 Claude Code 的多会话面板、Codex 桌面版的“优先级”排序、Slack 的 ⌥⇧↓、Linear 的稍后提醒：
   不另做组件，状态直接放进左栏列表；只有“需要你”用强调色；一个键跳到下一个要处理的。
   - 左栏顶部一个切换：按状态 / 按项目（记在 localStorage cwb.q.mode，默认按状态）。搜索或用筛选菜单时照旧显示项目树。
   - 按状态：跨项目的扁平列表，三段——
       进行中：你手上的对话都在这一段，位置固定（按进入这一段的先后排，新来的排到段尾），状态变了只换左边的点、不挪位置：
             原来“需要你”和“进行中”分两段，一轮对话要挪两次（发出去→进行中，跑完→需要你，看完→回进行中），得重新找它。
             进来的条件：正在回复；最近一小时内有动静（刚发过消息、刚回复完）；或者需要你——
               等确认（s.attention 或有挂起的授权）、跑完未读、被中断、到点的提醒，这几种不管多久都留着。
             需要你的行用强调色的点和状态字，段标题写“需要你 N”，⌥⇧↓ 只在它们之间跳。
             被中断＝服务重启、关机、CLI 意外退出时正在回复（后台 MARKS.interrupted，见 ux-e.js）：行上直接有“继续”，
             在后台发“继续”、不用切过去（后台按这个对话自己的模型和权限接着跑）；右键“不用继续”把它移走。
             （后台进程空闲时不马上退出，“进程开着”不代表在推进，所以按最后活动时间判断）
       最近：其余对话按最后活动时间（置顶的在前），先列 12 个，可展开
       稍后：设了稍后提醒、还没到点的，排在最后，写着几点回来
     行复用 app.js 的 sessionRow（点击、右键、多选、未读点、提供方标识都一样），标题后带项目名。
   - 点开就更新状态：跑完未读的打开就算看过、提醒打开就清掉，马上变成空闲（灰点），位置不动；
     等确认的要你确认了、被中断的要继续了才变。很久以前跑完的，看完也先留在原位，离开它才退到“最近”。⌥⇧↓ 记着打开的是第几个，下次从那里接着走。
   - 快捷键：⌥⇧↓ / ⌥⇧↑ 下一个 / 上一个需要你的对话（输入框里有字时让给系统的选中文字），⌘[ 回到进来前在看的对话（没有就回上一个对话）。
   - 稍后提醒（右键菜单）：一小时后、今晚 8 点、明天上午 9 点。到点前从“进行中”里拿走、放进“稍后”；
     到点后回到“进行中”、算需要你，标“提醒”，打开就清掉；期间有新回复跑完或新的确认请求，马上提前回来。先存在本机 localStorage。 */
(() => {
'use strict';
const C = window.CWB;
if (!C || typeof C.sessionRow !== 'function' || typeof C.renderSide !== 'function' || typeof C.openSession !== 'function') return;
const {S, $, esc, toast} = C;

const K = 'cwb.q.';
const ls = {
  get(k, d) { try { const v = localStorage.getItem(K + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { if (v == null) localStorage.removeItem(K + k); else localStorage.setItem(K + k, JSON.stringify(v)); } catch {} },
};
ls.set('more', null);  // 原来左栏卡片“展开其余”的状态，不再用

const RECENT = 12;
const NEED = new Set(['ask', 'done', 'intr', 'remind']);  // 需要你：强调色、⌥⇧↓ 在它们之间跳
const ACTIVE = 3600;  // 最后一次动静在这么久以内：算“进行中”（需要你的不受这个限制）
const V = {
  mode: ls.get('mode', 'status') === 'project' ? 'project' : 'status',
  enter: ls.get('enter', {}) || {},    // sid → 第一次看到它等确认的时间（秒）
  snooze: ls.get('snooze', {}) || {},  // sid → {until, at, done, att}：到点时间、设的时间、当时的 done_at、当时是否在等确认
  remind: ls.get('remind', {}) || {},  // sid → 到点了、还没打开的提醒
  active: ls.get('active', {}) || {},  // sid → 进入“进行中”的时间（排序用，先来先到）
  idx: 0, origin: '', prev: '', moreRecent: false,
  need: [], sig: '',
};
const save = k => ls.set(k, V[k]);
const now = () => Date.now() / 1000;
const unread = sid => { try { return !!(C.ux && C.ux.isUnread && C.ux.isUnread(sid)); } catch { return false; } };
const permSids = () => new Set([...(S.perms ? S.perms.values() : [])].map(p => p && p.sid).filter(Boolean));
const filtering = () => !!(S.filter || '').trim() || !!C.sideFilter;

/* ---------- 分段 ---------- */
function collect() {
  const t = now(), perms = permSids(), act = [], recent = [], later = [], alive = new Set();
  const ch = {enter: false, snooze: false, remind: false, active: false};
  for (const p of S.projects || []) {
    if (p.hidden) continue;
    for (const s of p.sessions || []) {
      if (s.archived) continue;
      alive.add(s.sid);
      const att = !!(s.attention || perms.has(s.sid)), cur = s.sid === S.cur;
      const sn = V.snooze[s.sid];
      if (sn) {
        if (t >= sn.until) { delete V.snooze[s.sid]; V.remind[s.sid] = sn.until; ch.snooze = ch.remind = true; }
        else if ((s.done_at || 0) > (sn.done || 0) + 0.5 || (att && !sn.att) || (s.intr_at || 0) > (sn.intr || 0) + 0.5) { delete V.snooze[s.sid]; ch.snooze = true; }  // 有新动静：提前回来
      }
      if (att) { if (!V.enter[s.sid]) { V.enter[s.sid] = t; ch.enter = true; } }
      else if (V.enter[s.sid]) { delete V.enter[s.sid]; ch.enter = true; }
      const last = Math.max(s.mtime || 0, s.done_at || 0), x = {s, p, last};
      // 状态：t 是这个状态开始的时间（第二行的“等了多久”）
      if (V.snooze[s.sid] && !cur) Object.assign(x, {why: 'later', t: V.snooze[s.sid].until});
      else if (att) Object.assign(x, {why: 'ask', t: V.enter[s.sid]});
      else if (s.busy) Object.assign(x, {why: 'run', t});
      else if (s.resumable) Object.assign(x, {why: 'intr', t: s.intr_at || s.mtime || t});
      else if (unread(s.sid)) Object.assign(x, {why: 'done', t: s.done_at || s.mtime || t});
      else if (V.remind[s.sid]) Object.assign(x, {why: 'remind', t: V.remind[s.sid]});
      else if ((last && t - last < ACTIVE) || (cur && V.active[s.sid])) Object.assign(x, {why: 'live', t: last});  // 正在看的不挪走，离开后才按一小时算
      else Object.assign(x, {why: 'idle', t: s.mtime || 0});
      x.need = NEED.has(x.why);
      // 进行中：记下进来的时间，排序用；状态在段内怎么变都不挪位置
      if (x.why !== 'later' && x.why !== 'idle') {
        if (!V.active[s.sid]) { V.active[s.sid] = x.why === 'run' ? t : (x.t || t); ch.active = true; }  // 第一次见到：按这个状态开始的时间，已有的按先后进来
        x.at = V.active[s.sid];
        act.push(x);
      } else {
        if (V.active[s.sid]) { delete V.active[s.sid]; ch.active = true; }
        (x.why === 'later' ? later : recent).push(x);
      }
    }
  }
  if (S.projects && S.projects.length) {
    for (const k of ['enter', 'snooze', 'remind', 'active']) for (const sid of Object.keys(V[k])) if (!alive.has(sid)) { delete V[k][sid]; ch[k] = true; }
  }
  for (const k of Object.keys(ch)) if (ch[k]) save(k);
  act.sort((a, b) => a.at - b.at);
  recent.sort((a, b) => (b.s.pinned ? 1 : 0) - (a.s.pinned ? 1 : 0) || b.t - a.t);
  later.sort((a, b) => a.t - b.t);
  return {act, need: act.filter(x => x.need), recent, later};
}

/* ---------- 文案 ---------- */
function age(sec) {
  const s = Math.max(0, sec);
  if (s < 60) return '刚刚';
  if (s < 3600) return Math.floor(s / 60) + ' 分钟';
  if (s < 86400) return Math.floor(s / 3600) + ' 小时';
  return Math.floor(s / 86400) + ' 天';
}
const pad = n => String(n).padStart(2, '0');
function clock(sec) {
  const d = new Date(sec * 1000), n = new Date();
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (d.toDateString() === n.toDateString()) return hm;
  const tm = new Date(n); tm.setDate(n.getDate() + 1);
  return (d.toDateString() === tm.toDateString() ? '明天 ' : `${d.getMonth() + 1}-${pad(d.getDate())} `) + hm;
}
const TAG = {ask: '等确认', done: '已完成', intr: '已中断', remind: '提醒'};  // 第二行开头的状态文字
const LATE = {ask: 600, done: 7200, intr: 0, remind: 0};  // 等确认超过 10 分钟、跑完超过 2 小时：时长变橙

/* ---------- 画：按状态 ---------- */
const PROV = {codex: 'Codex', agy: 'Antigravity'};
function short(sec) {  // 和左栏原来的时间一样：今天 hh:mm，今年 M-DD，更早 YYYY-M-DD
  if (!sec) return '';
  const d = new Date(sec * 1000), n = new Date();
  if (d.toDateString() === n.toDateString()) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return (d.getFullYear() === n.getFullYear() ? '' : d.getFullYear() + '-') + `${d.getMonth() + 1}-${pad(d.getDate())}`;
}
/* 12-03 排版：标题一行只放标题（左栏窄，状态标签和项目名挤在标题行会把标题截掉）；
   状态用左边固定位置的点（实心蓝＝等确认、空心蓝＝已完成、实心蓝方块＝被中断、橙色菱形＝提醒、橙色呼吸点＝回复中、灰点＝进行中但空闲，其余留空位），所有标题从同一条线开始；
   第二行小字：状态 · 等了多久 · 项目 · 提供方（最近：时间 · 项目）。右侧时间列只留给“进行中”的已跑时长（ux-c.js 填）。
   外面包一层：ux-w.js 会把子任务挪到同一容器里的父对话下面，包一层后这里的行不会被挪走 */
function row(x) {
  const r = C.sessionRow(x.s, false);
  const dot = r.querySelector('.sdot');
  if (dot) dot.className = 'sdot st-dot st-d-' + x.why;
  const w = document.createElement('div');
  w.className = 'st-item' + (x.need ? ' st-needy' : '');
  w.appendChild(r);
  const bits = [], t = now(), cur = x.s.sid === S.cur;
  if (TAG[x.why]) {
    bits.push([TAG[x.why], 'st-k st-k-' + x.why]);
    if (cur) bits.push(['正在看', 'st-curk']);
    else { const a = t - x.t; bits.push([age(a), LATE[x.why] && a > LATE[x.why] ? 'st-late' : '']); }
  } else if (x.why === 'run') bits.push(['回复中', 'st-k st-k-run']);
  else if (x.why === 'live') { const a = t - (x.last || t); bits.push(['空闲', 'st-k'], [a < 60 ? '刚刚' : age(a) + '前', '']); }  // 一小时内有过动静，轮到你或者先放着
  else if (x.why === 'later') bits.push(['到 ' + clock(x.t) + ' 提醒', '']);
  else if (x.why === 'idle') bits.push([short(x.s.mtime), '']);
  bits.push([x.p.name || '', ''], [PROV[x.s.prov] || '', '']);
  const sub = document.createElement('div');
  sub.className = 'st-sub'; sub.title = x.p.cwd || '';
  sub.innerHTML = bits.filter(b => b[0]).map(([v, c]) => `<span${c ? ` class="${c}"` : ''}>${esc(v)}</span>`).join('<i>·</i>');
  w.appendChild(sub);
  if (x.why === 'intr' && !cur) {  // 正在看的那个，时间线末尾已经有“继续”
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'st-go'; b.textContent = '继续'; b.title = '在后台接着回复，不切过去';
    b.onclick = e => { e.stopPropagation(); resume(x.s, b); };
    r.insertBefore(b, r.querySelector(':scope > .stime'));
  }
  return w;
}
async function resume(s, b) {
  if (b) b.disabled = true;
  try {
    const r = await C.api('send', {sid: s.sid, text: '继续'});
    if (r && r.error) throw new Error(r.error);
    toast('已在后台继续：' + (s.title || '对话'));
  } catch (e) {
    toast('没能继续：' + ((e && e.message) || e));
    if (b) b.disabled = false;
  }
}
function dropIntr(s) {
  s.resumable = false;
  C.renderSide();
  C.api('clear-interrupted', {sid: s.sid}).catch(e => toast('没能移走：' + ((e && e.message) || e)));
}
function section(cls, title, n, rows, extra, need) {
  const g = document.createElement('div');
  g.className = 'group st-grp ' + cls;
  g.innerHTML = `<div class="ghead st-head"><span>${esc(title)}</span>${n ? `<span class="st-n">${n}</span>` : ''}` +
    (need ? `<span class="st-needn" title="⌥⇧↓ 跳到下一个">需要你 ${need}</span>` : '') + '</div>';
  for (const r of rows) g.appendChild(r);
  if (extra) g.appendChild(extra);
  return g;
}
function renderStatus(box) {
  const c = collect();
  V.need = c.need;
  const top = box.scrollTop;
  box.innerHTML = '';
  if (c.act.length) box.appendChild(section('st-run', '进行中', c.act.length, c.act.map(row), null, c.need.length));
  if (c.recent.length) {
    const fold = !V.moreRecent && c.recent.length > RECENT;
    let extra = null;
    if (c.recent.length > RECENT) {
      extra = document.createElement('button'); extra.type = 'button'; extra.className = 'st-more';
      extra.textContent = fold ? `显示全部 ${c.recent.length} 个` : '收起';
      extra.onclick = () => { V.moreRecent = !V.moreRecent; C.renderSide(); };
    }
    box.appendChild(section('st-recent', '最近', 0, (fold ? c.recent.slice(0, RECENT) : c.recent).map(row), extra));
  }
  if (c.later.length) box.appendChild(section('st-later', '稍后', c.later.length, c.later.map(row)));
  box.scrollTop = top;
  return c;
}

/* ---------- 左栏顶部的切换：按状态 / 按项目 ---------- */
function modeBar(box) {
  box.querySelector(':scope > .st-mode')?.remove();
  const m = document.createElement('div');
  m.className = 'st-mode'; m.setAttribute('role', 'radiogroup'); m.setAttribute('aria-label', '左栏排列方式');
  m.innerHTML = [['status', '按状态'], ['project', '按项目']].map(([k, l]) =>
    `<button type="button" role="radio" data-m="${k}" aria-checked="${V.mode === k}"${V.mode === k ? ' class="on"' : ''}>${l}</button>`).join('');
  m.onclick = e => { const b = e.target.closest('[data-m]'); if (b) setMode(b.dataset.m); };
  box.prepend(m);
}
function setMode(m) {
  if (m === V.mode) return;
  V.mode = m === 'project' ? 'project' : 'status'; ls.set('mode', V.mode);
  C.renderSide();
}

/* ---------- 跳到下一个需要你的 ---------- */
function target(step) {
  const L = V.need;
  if (!L.length) return null;
  const i = L.findIndex(x => x.s.sid === S.cur);
  let j;
  if (i >= 0) j = (i + step + L.length) % L.length;
  else if (step > 0) j = Math.min(V.idx, L.length - 1);
  else j = Math.min(V.idx, L.length) - 1;
  if (j < 0) j = L.length - 1;
  const x = L[j];
  return x && x.s.sid !== S.cur ? x : null;
}
function go(step) {
  V.need = collect().need;
  if (!V.need.length) { toast('没有需要你处理的对话'); return; }
  const x = target(step);
  if (!x) { toast('需要你的只有正在看的这一个'); return; }
  if (!V.origin && S.cur && !V.need.some(y => y.s.sid === S.cur)) V.origin = S.cur;  // 记下进来前在看的对话，⌘[ 回去
  C.openSession(x.s.sid);
}
function back() {
  const sid = V.origin && V.origin !== S.cur ? V.origin : V.prev;
  if (!sid || sid === S.cur || !C.findSession(sid)) { toast('没有可以回去的对话'); return; }
  V.origin = '';
  C.openSession(sid);
}
const overlay = () => { const m = $('#modal'), p = $('#palette'); return (m && !m.hidden) || (p && !p.hidden); };
document.addEventListener('keydown', e => {
  if (e.isComposing || overlay()) return;
  if (e.altKey && e.shiftKey && !e.metaKey && !e.ctrlKey && (e.code === 'ArrowDown' || e.code === 'ArrowUp')) {
    const t = e.target;
    if (t && (t.isContentEditable || /^(INPUT|TEXTAREA)$/.test(t.tagName)) && t.value) return;  // 输入框里有字：让给系统的“选到段尾 / 段首”
    e.preventDefault(); e.stopPropagation(); go(e.code === 'ArrowDown' ? 1 : -1);
  } else if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.code === 'BracketLeft') {
    e.preventDefault(); e.stopPropagation(); back();
  }
}, true);
C.queueCmds = () => [
  {label: '下一个需要你的对话', sub: '⌥⇧↓', fn: () => go(1)},
  {label: '上一个需要你的对话', sub: '⌥⇧↑', fn: () => go(-1)},
  {label: '回到上一个对话', sub: '⌘[', fn: back},
  {label: V.mode === 'status' ? '左栏按项目排列' : '左栏按状态排列', fn: () => setMode(V.mode === 'status' ? 'project' : 'status')},
];

/* ---------- 稍后提醒（右键菜单） ---------- */
function laterTimes() {
  const n = new Date(), out = [['一小时后', n.getTime() / 1000 + 3600]];
  const ev = new Date(n); ev.setHours(20, 0, 0, 0);
  if (ev - n > 30 * 60 * 1000) out.push(['今晚 20:00', ev.getTime() / 1000]);
  const tm = new Date(n); tm.setDate(n.getDate() + 1); tm.setHours(9, 0, 0, 0);
  out.push(['明天上午 9:00', tm.getTime() / 1000]);
  return out;
}
function snooze(s, until) {
  V.snooze[s.sid] = {until, at: now(), done: s.done_at || 0, att: !!(s.attention || permSids().has(s.sid)), intr: s.intr_at || 0};
  delete V.remind[s.sid];
  save('snooze'); save('remind');
  toast('到 ' + clock(until) + ' 再提醒你；有新回复会提前回来');
  C.renderSide();
}
function unsnooze(sid) {
  delete V.snooze[sid]; delete V.remind[sid];
  save('snooze'); save('remind');
  C.renderSide();
}
const sme = C.sessionMenuExtra;
C.sessionMenuExtra = s => {
  let prev = sme ? sme(s) : [];
  if (s.archived) return prev;
  if (s.resumable && !s.busy) prev = [...prev, {label: '继续回复（不切过去）', fn: () => resume(s)}, {label: '不用继续', fn: () => dropIntr(s)}];
  if (V.snooze[s.sid] || V.remind[s.sid]) return [...prev, {label: '取消稍后提醒', fn: () => unsnooze(s.sid)}];
  return [...prev, ...laterTimes().map(([l, t]) => ({label: '稍后提醒：' + l, fn: () => snooze(s, t)}))];
};

/* ---------- 接入 ---------- */
const sigOf = c => [c.act.map(x => x.s.sid + x.why + (x.s.title || '') + Math.floor((now() - (x.why === 'live' ? x.last || 0 : x.t)) / 60)).join(','),
  c.later.map(x => x.s.sid).join(','), c.recent.slice(0, V.moreRecent ? 9999 : RECENT).map(x => x.s.sid).join(','), S.cur].join('|');
// 排在已有 onSide 链的最前面：先换成按状态的列表，再让其他模块装饰（未读点、提供方标识、子任务）
const prevSide = C.onSide;
C.onSide = (...a) => {
  try {
    const box = $('#projects');
    if (box) {
      if (V.mode === 'status' && !filtering()) V.sig = sigOf(renderStatus(box));
      else V.need = collect().need;
      modeBar(box);
    }
  } catch (e) { console.error(e); }
  if (prevSide) return prevSide(...a);
};
C.onPreLoad = (prev => (...a) => {
  try { if (prev) prev(...a); } finally {
    try {
      const d = a[0];
      if (d && d.sid !== S.cur) {
        const i = V.need.findIndex(x => x.s.sid === d.sid);
        if (i >= 0) V.idx = i;  // 打开后它不再算需要你，原来的位置上就是下一个：⌥⇧↓ 从这里接着走
        else { V.idx = 0; V.origin = ''; }  // 去了“需要你”以外的对话（包括回到原来那个）：不再记“回到”
        if (V.remind[d.sid]) { delete V.remind[d.sid]; save('remind'); }  // 打开就算处理了提醒
      }
    } catch (e) { console.error(e); }
  }
})(C.onPreLoad);
let lastCur = S.cur || '';
C.onLoad = (prev => (...a) => {
  try { if (prev) prev(...a); } finally {
    try {
      if (S.cur && S.cur !== lastCur) { if (lastCur && C.findSession(lastCur)) V.prev = lastCur; lastCur = S.cur; }
      sync();  // 打开就算看过（ux-c.js 的 onLoad 在前面已经记下）：马上换状态，不等下一次轮询
    } catch (e) { console.error(e); }
  }
})(C.onLoad);
if (S.projects && S.projects.length) C.renderSide();
/* 跑完变未读、看过变已读、授权到达与处理、提醒到点不一定重画左栏：每 1.5 秒比一下，变了才重画 */
function sync() {
  if (document.hidden || V.mode !== 'status' || filtering()) return;
  try { if (sigOf(collect()) !== V.sig) C.renderSide(); } catch (e) { console.error(e); }
}
setInterval(sync, 1500);
})();
