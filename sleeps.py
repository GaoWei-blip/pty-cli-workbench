"""12-03：电脑睡眠的时段。合上盖子时正在跑的一轮会停在半路，醒来接着跑；用时按墙上时间算会把睡着的几个小时也算进去
（实录：Codex 一轮 17:24 开始，17:36 合盖，22:00 醒来，22:04 结束，左栏显示 4:39:28，实际干活约 15 分钟）。
这里记下睡眠时段，算用时的地方扣掉和这一轮重叠的部分：
- 运行中：每 2 秒比一下墙上时间和单调时钟（macOS 的单调时钟在睡眠时不走），墙上时间多走了一截＝刚睡过一觉
- 启动时：读一次系统电源日志（pmset -g log）补上服务没在看的那些睡眠（只在 macOS 上，读不到就算了）
- 存在 .run/sleeps.json，只留最近 14 天
DarkWake（合盖时系统短暂醒来几十秒做后台维护）当作醒着：这几十秒里程序确实在跑。"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime

KEEP = 14 * 86400
GAP = 15          # 墙上时间比单调时钟多走这么多秒才算睡过（进程偶尔卡顿不算）
LOCK = threading.Lock()
SPANS = []        # [[开始, 结束], ...]，按开始时间排，不重叠
PATH = None
_hooks = []
_log = print


def setup(run_dir, log=print):
    global PATH, _log
    PATH, _log = os.path.join(run_dir, 'sleeps.json'), log
    try:
        with open(PATH, encoding='utf-8') as f:
            for a, b in json.load(f):
                _add(float(a), float(b))
    except Exception:
        pass
    threading.Thread(target=_seed_pmset, daemon=True).start()
    threading.Thread(target=_watch, daemon=True).start()


def on_wake(fn):
    """醒来后调用 fn(睡了几秒)：正在跑的对话重新推一次状态，界面上的计时跟着更正。"""
    _hooks.append(fn)


def _add(a, b):
    if b - a < 1:
        return
    out, a2, b2 = [], a, b
    for x, y in SPANS:
        if y < a2 or x > b2:
            out.append([x, y])
        else:
            a2, b2 = min(a2, x), max(b2, y)
    out.append([a2, b2])
    out.sort()
    cut = time.time() - KEEP
    SPANS[:] = [s for s in out if s[1] > cut]


def add(a, b):
    with LOCK:
        _add(a, b)
        data = list(SPANS)
    if PATH:
        try:
            tmp = PATH + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f)
            os.replace(tmp, PATH)
        except OSError:
            pass


def slept(a, b):
    """a 到 b 之间睡着的秒数。"""
    if not a or not b or b <= a:
        return 0.0
    with LOCK:
        return sum(max(0.0, min(b, y) - max(a, x)) for x, y in SPANS if y > a and x < b)


def eff_since(t, now=None):
    """一轮的开始时间往后挪掉期间睡着的时间：界面按“现在 − 开始”算已用时间，挪过之后就只算醒着的时间。"""
    if not t:
        return t
    return t + slept(t, now or time.time())


def _watch():
    w0, m0 = time.time(), time.monotonic()
    while True:
        time.sleep(2)
        w1, m1 = time.time(), time.monotonic()
        gap = (w1 - w0) - (m1 - m0)
        w0, m0 = w1, m1
        if gap > GAP:
            add(w1 - gap, w1)
            _log('[睡眠] 电脑刚睡了', round(gap), '秒，正在跑的对话用时扣掉这段')
            for fn in list(_hooks):
                try:
                    fn(gap)
                except Exception as e:
                    _log('[睡眠] 醒来后更新状态出错', repr(e))


LINE = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}) (Sleep|Wake|DarkWake)(?:\t| {2,})')  # 类型列后面是空格补齐＋制表符；“Wake Requests”（预约下次唤醒）不算


def parse_pmset(text, since=0.0):
    """电源日志里的“Sleep … 下一条 Wake / DarkWake”配成一段睡眠。"""
    spans, start = [], None
    for line in text.splitlines():
        m = LINE.match(line)
        if not m:
            continue
        try:
            t = datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S %z').timestamp()
        except ValueError:
            continue
        if t < since:
            continue
        if m.group(2) == 'Sleep':
            start = start or t
        elif start:
            spans.append((start, t))
            start = None
    return spans


def _seed_pmset():
    if sys.platform != 'darwin':
        return
    try:
        out = subprocess.run(['pmset', '-g', 'log'], capture_output=True, text=True, timeout=60).stdout
    except Exception:
        return
    spans = parse_pmset(out, time.time() - KEEP)
    for a, b in spans:
        with LOCK:
            _add(a, b)
    if spans:
        add(0, 0)  # 写盘
