"""实时渲染优化单元测试：
1. 前端 static/app.js renderLive：
   - Antigravity / Codex（st.prov 存在）首字 0ms 直出、滑动窗口不卡顿
   - Claude PTY：单帧重绘闪烁仍被过滤；短正文往后增长不重置防抖计时，120ms 到点立即自触发渲染；
     已显示后继续增长（含不足 24 字与超过 6000 字尾窗滚动）0ms 直出
2. 后端 providers.py：set_live 立即唤醒 loop()，首包 < 50ms 推出，连续分块按 ~40ms 节奏推送且尾包不滞留
3. 后端 server.py：Runner._reader 尾包在 ~50ms 节拍内立即 analyze（不再被 250ms timeout 拖住）；_sse 关闭代理缓冲与 Nagle

运行：.venv/bin/python -I tests/test_live_realtime.py
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time

TMP = tempfile.mkdtemp(prefix='cwb-rt-')
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47965')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


def t_frontend_render_live():
    app_js = os.path.join(ROOT, 'static', 'app.js')
    node = shutil.which('node')
    check(bool(node), '已找到 node 用于测试 static/app.js renderLive')
    if not node:
        return
    js = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('const normTxt =');
const end = src.indexOf('/* ---- 时间线末尾的动态提示');
if (start < 0 || end < 0) throw new Error('cannot slice renderLive block');
const snippet = src.slice(start, end);

let now = 1000;
const timers = [];
let nextTid = 1;
const RealDate = Date;
function FakeDate() { return new RealDate(now); }
FakeDate.now = () => now;

function makeEl(tag, cls) {
  const el = {
    tagName: (tag || 'DIV').toUpperCase(),
    className: cls || '',
    children: [],
    parentNode: null,
    _html: '',
    get innerHTML() { return this._html; },
    set innerHTML(v) {
      this._html = String(v);
      if (v === '<div class="md"></div>') {
        const md = makeEl('div', 'md');
        md.parentNode = this;
        this.children = [md];
      }
    },
    get firstElementChild() { return this.children[0] || null; },
    get lastElementChild() { return this.children[this.children.length - 1] || null; },
    classList: { add() {}, remove() {}, toggle() {} },
    appendChild(ch) {
      if (ch.parentNode) ch.parentNode.children = ch.parentNode.children.filter(x => x !== ch);
      ch.parentNode = this;
      this.children.push(ch);
      return ch;
    },
    remove() {
      if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(x => x !== this);
      this.parentNode = null;
    },
  };
  return el;
}

const feed = makeEl('div');
const S = {cur: 's1', byId: new Map(), pendings: [], runner: null, tl: null, liveSid: null, liveTxt: '', liveCand: null, liveEl: null, liveAt: 0};
let rendered = [];
const ctx = {
  Date: FakeDate,
  S,
  $: sel => sel === '#feed' ? feed : null,
  document: {createElement: tag => makeEl(tag)},
  window: {},
  esc: s => String(s),
  purify: s => s,
  nearBottom: () => true,
  toBottom: () => {},
  setTimeout: (fn, ms) => { const id = nextTid++; timers.push({id, at: now + ms, fn}); return id; },
  clearTimeout: id => { const i = timers.findIndex(t => t.id === id); if (i >= 0) timers.splice(i, 1); },
};
vm.createContext(ctx);
vm.runInContext(snippet, ctx);
ctx.liveMd = (box, txt) => { box._rendered = txt; rendered.push({t: now, txt}); };

function runTimersUntil(t) {
  while (true) {
    timers.sort((a, b) => a.at - b.at);
    if (!timers.length || timers[0].at > t) break;
    const item = timers.shift();
    now = item.at;
    item.fn();
  }
  now = t;
}

const out = {};

// 1. 协议提供方（Antigravity / Codex）：首字 0ms 直出，不防抖，滑动窗口也不卡顿
S.cur = 'p1';
S.runner = {alive: true, busy: true, sid: 'p1', prov: 'agy', live: '好'};
ctx.renderLive(S.runner);
out.provFirstImmediate = S.liveEl && S.liveEl._txt === '好' && rendered.length === 1;
now += 20;
S.runner = {alive: true, busy: true, sid: 'p1', prov: 'agy', live: '好的，马上开始'};
ctx.renderLive(S.runner);
out.provGrowImmediate = S.liveEl && S.liveEl._txt === '好的，马上开始' && rendered.length === 2;
now += 20;
S.runner = {alive: true, busy: true, sid: 'p1', prov: 'agy', live: '全新的滑动窗口起点内容'};
ctx.renderLive(S.runner);
out.provSlideImmediate = S.liveEl && S.liveEl._txt === '全新的滑动窗口起点内容' && rendered.length === 3;

// 2. Claude PTY：单帧闪现（50ms 后消失）不显示
rendered = [];
S.cur = 'c1';
now = 2000;
S.runner = {alive: true, busy: true, sid: 'c1', live: '单帧误抓残影'};
ctx.renderLive(S.runner);
out.claudeFlashHiddenAt0 = !S.liveEl;
now = 2050;
S.runner = {alive: true, busy: true, sid: 'c1', live: ''};
ctx.renderLive(S.runner);
runTimersUntil(2300);
out.claudeFlashSuppressed = !S.liveEl && rendered.length === 0;

// 3. Claude PTY：短文本逐字流式增长（< 24 字）不重置防抖计时，120ms 自触发渲染
rendered = [];
S.cur = 'c2';
now = 3000;
S.runner = {alive: true, busy: true, sid: 'c2', live: '好'};
ctx.renderLive(S.runner);
now = 3040;
S.runner = {alive: true, busy: true, sid: 'c2', live: '好的'};
ctx.renderLive(S.runner);
now = 3080;
S.runner = {alive: true, busy: true, sid: 'c2', live: '好的，我来查'};
ctx.renderLive(S.runner);
out.claudeWaitBefore120 = !S.liveEl;
runTimersUntil(3120);
out.claudeShownAt120 = S.liveEl && S.liveEl._txt === '好的，我来查' && rendered.length === 1 && rendered[0].t === 3120;

// 4. 已显示后继续增长（仍不足 24 字）0ms 直出
now = 3150;
S.runner = {alive: true, busy: true, sid: 'c2', live: '好的，我来查一下这个文件'};
ctx.renderLive(S.runner);
out.claudeContinueImmediate = S.liveEl && S.liveEl._txt === '好的，我来查一下这个文件' && rendered.length === 2 && rendered[1].t === 3150;

// 5. 超过 6000 字后的尾窗滑动：0ms 直出不冻结
const body = '甲乙丙丁戊己庚辛壬癸'.repeat(30); // 300 chars
now = 3200;
S.runner = {alive: true, busy: true, sid: 'c2', live: '好的，我来查一下这个文件' + body};
ctx.renderLive(S.runner);
now = 3240;
const shifted = body.slice(25) + '这是新追加的尾巴内容';
S.runner = {alive: true, busy: true, sid: 'c2', live: shifted};
ctx.renderLive(S.runner);
out.claudeTailSlideImmediate = S.liveEl && S.liveEl._txt === shifted && rendered[rendered.length - 1].t === 3240;

// 6. 同轮多步（正文 A -> 工具 -> 正文 B）：正文 B 开头短前缀出现在正文 A 里时不被 liveLanded 误吞
rendered = [];
S.cur = 'p2';
S.byId = new Map([
  ['u1', {id: 'u1', k: 'user', text: '查一下'}],
  ['t1', {id: 't1', k: 'text', text: '我先检查一下这个文件。'}],
  ['tl1', {id: 'tl1', k: 'tool', name: 'Read', desc: '', path: '/tmp/a.py'}],
]);
now = 4000;
S.runner = {alive: true, busy: true, sid: 'p2', prov: 'agy', live: '我'};
ctx.renderLive(S.runner);
out.multiStepChar1Shown = S.liveEl && S.liveEl._txt === '我';
now = 4020;
S.runner = {alive: true, busy: true, sid: 'p2', prov: 'agy', live: '我先看日志'};
ctx.renderLive(S.runner);
out.multiStepPrefixShown = S.liveEl && S.liveEl._txt === '我先看日志';

// 7. 已落地的完全相同短正文（如 Claude 工具运行期间屏幕仍挂着上一段）：liveLanded 依然去重
rendered = [];
S.cur = 'c3';
S.byId = new Map([
  ['u2', {id: 'u2', k: 'user', text: '继续'}],
  ['t2', {id: 't2', k: 'text', text: '先看一下文件。'}],
  ['tl2', {id: 'tl2', k: 'tool', name: 'Read', desc: '', path: '/tmp/b.py'}],
]);
now = 5000;
S.runner = {alive: true, busy: true, sid: 'c3', live: '先看一下文件。'};
ctx.renderLive(S.runner);
runTimersUntil(5200);
out.exactLandedStillDeduped = !S.liveEl && rendered.length === 0;

console.log(JSON.stringify(out));
"""
    p = subprocess.run([node, '-e', js, app_js], capture_output=True, text=True, timeout=10)
    check(p.returncode == 0, f'node 执行前端 renderLive 测试成功（{p.stderr.strip() or "ok"}）')
    if p.returncode != 0:
        return
    res = json.loads(p.stdout.strip())
    check(res['provFirstImmediate'], '协议提供方（Antigravity/Codex）首字 0ms 立即渲染')
    check(res['provGrowImmediate'], '协议提供方续字 0ms 立即渲染')
    check(res['provSlideImmediate'], '协议提供方滑动窗口起点变化时 0ms 立即渲染')
    check(res['claudeFlashHiddenAt0'] and res['claudeFlashSuppressed'], 'Claude PTY 单帧闪现仍被过滤')
    check(res['claudeWaitBefore120'] and res['claudeShownAt120'], 'Claude PTY 短正文流式增长不重置防抖，120ms 到点自触发渲染')
    check(res['claudeContinueImmediate'], 'Claude PTY 显示后继续增长（< 24 字）0ms 立即渲染')
    check(res['claudeTailSlideImmediate'], 'Claude PTY 长正文尾窗滑动 0ms 立即渲染不卡顿')
    check(res['multiStepChar1Shown'] and res['multiStepPrefixShown'], '同轮多步回复：新段短前缀与上段重字时不被 liveLanded 误吞')
    check(res['exactLandedStillDeduped'], '已落地的完全相同短正文仍正常去重')


def t_provider_fast_wake():
    import providers as PV

    events = []
    PV.NS.update(
        BUS=type('B', (), {'emit': lambda _s, ev: events.append((time.monotonic(), ev)), 'last_seen': time.time()})(),
        SL=type('S', (), {'eff_since': lambda _s, x: x, 'slept': lambda _s, a, b: 0, 'on_wake': lambda _s, fn: None})(),
        MARKS={'done_at': {}},
        PERMS={},
        clear_interrupted=lambda _sid: None,
        mark_done=lambda _sid: None,
        load_conf=lambda: {},
        log=lambda *a: None,
    )
    t = threading.Thread(target=PV.loop, daemon=True)
    t.start()
    time.sleep(0.05)

    c = PV.PConv('11111111-1111-1111-1111-111111111111', 'agy', TMP)
    PV.CONVS[c.sid] = c
    c.claim()
    c.begin_turn('hello', [])
    time.sleep(0.06)  # 让首包间隔就绪
    n0 = len(events)
    t0 = time.monotonic()
    c.set_live('首字')
    deadline = t0 + 0.08
    while len(events) == n0 and time.monotonic() < deadline:
        time.sleep(0.003)
    dt_first = (events[n0][0] - t0) if len(events) > n0 else 9.9
    check(dt_first < 0.05, f'providers.loop 收到首包后立即唤醒推出（实测 {dt_first * 1000:.1f}ms < 50ms）')

    # 连续快发 5 个增量，应按 ~40ms 合并且尾包在 80ms 内落地
    t1 = time.monotonic()
    for i in range(1, 6):
        c.set_live('首字' + '续' * i)
        time.sleep(0.005)
    t_end_write = time.monotonic()
    deadline = t_end_write + 0.12
    while time.monotonic() < deadline:
        evs = [e for _, e in events[n0:] if e.get('type') == 'runner' and e.get('sid') == c.sid]
        if evs and evs[-1]['state'].get('liveEnd') == len('首字' + '续' * 5):
            break
        time.sleep(0.005)
    evs = [(ts, e) for ts, e in events[n0:] if e.get('type') == 'runner' and e.get('sid') == c.sid]
    tail_dt = evs[-1][0] - t_end_write
    check(evs[-1][1]['state'].get('liveEnd') == len('首字' + '续' * 5) and tail_dt < 0.09,
          f'providers.loop 连续流式尾包不滞留（实测 {tail_dt * 1000:.1f}ms < 90ms，共推 {len(evs)} 次）')

    # 并发竞态测试：高频写 set_live 与并发 push_state，不得出现 liveAt/liveAdd/liveEnd 不一致或丢尾包
    c2 = PV.PConv('33333333-3333-3333-3333-333333333333', 'agy', TMP)
    PV.CONVS[c2.sid] = c2
    c2.claim()
    c2.begin_turn('race', [])
    n_race = len(events)
    stop_flag = threading.Event()

    def pusher():
        while not stop_flag.is_set():
            c2.push_state()
            time.sleep(0.001)

    pt = threading.Thread(target=pusher, daemon=True)
    pt.start()
    acc = ''
    for i in range(250):
        acc += f'[{i:03d}]'
        c2.set_live(acc)
        if i % 10 == 0:
            time.sleep(0.001)
    stop_flag.set()
    pt.join(timeout=1)
    if c2.dirty:
        c2.push_state()
    race_evs = [e['state'] for _, e in events[n_race:] if e.get('type') == 'runner' and e.get('sid') == c2.sid]
    bad_len = [st for st in race_evs if 'liveAdd' in st and st['liveAt'] + len(st['liveAdd']) != st['liveEnd']]
    # 模拟 ux-v.js liveIn 重组
    base = {}
    dropped = 0
    for st in race_evs:
        if 'liveAdd' not in st:
            base = {'from': st['liveFrom'], 'end': st['liveEnd'], 'text': st['live']}
        elif base and base['from'] == st['liveFrom'] and st['liveAt'] <= base['end'] <= st['liveEnd']:
            skip = base['end'] - st['liveAt']
            base['text'] += st['liveAdd'][skip:]
            base['end'] = st['liveEnd']
        else:
            dropped += 1
    check(not bad_len and dropped == 0 and base.get('text') == c2.live_view()[1],
          f'PConv.push_state 并发安全：无长度错位（{len(bad_len)}）、无增量断链（{dropped}）、尾包完整')
    PV.CONVS.pop(c2.sid, None)
    PV.CONVS.pop(c.sid, None)


def t_server_pty_and_sse():
    import server as S

    # 验证 _reader 尾包刷新延迟（不再被 250ms inbox timeout 拖住）
    r = S.Runner.__new__(S.Runner)
    r.sid = '22222222-2222-2222-2222-222222222222'
    r.inbox = queue.Queue()
    r.lock = threading.Lock()
    r.screen = S.pyte.Screen(80, 24)
    r.stream = S.pyte.ByteStream(r.screen)
    r.seq = 0
    r.dirty = False
    r.last_an = 0.0
    an_times = []

    def fake_analyze(force=False):
        r.dirty = False
        r.last_an = time.monotonic()
        an_times.append(time.monotonic())

    r.analyze = fake_analyze
    r._exited = lambda *a: None
    th = threading.Thread(target=r._reader, daemon=True)
    th.start()

    # 第 1 包立即 analyze，10ms 后发尾包，应在 ~50ms 内补刷而非 250ms
    r.inbox.put(('out', {'seq': 1}, b'a'))
    deadline = time.monotonic() + 0.1
    while len(an_times) < 1 and time.monotonic() < deadline:
        time.sleep(0.003)
    time.sleep(0.01)
    t_tail = time.monotonic()
    r.inbox.put(('out', {'seq': 2}, b'b'))
    deadline = t_tail + 0.15
    while len(an_times) < 2 and time.monotonic() < deadline:
        time.sleep(0.003)
    r.inbox.put(('exit', {}, b''))
    th.join(timeout=1)
    dt_tail = (an_times[1] - t_tail) if len(an_times) >= 2 else 9.9
    check(len(an_times) >= 2 and dt_tail < 0.09,
          f'server.Runner._reader 尾包按 50ms 边界及时补刷（实测 {dt_tail * 1000:.1f}ms < 90ms）')

    # 检查 _sse 源码包含 TCP_NODELAY 与 X-Accel-Buffering
    src = open(os.path.join(ROOT, 'server.py'), encoding='utf-8').read()
    check('TCP_NODELAY' in src and "X-Accel-Buffering" in src, 'server._sse 已设置 TCP_NODELAY 和 X-Accel-Buffering: no')


def main():
    t_frontend_render_live()
    t_provider_fast_wake()
    t_server_pty_and_sse()
    shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
