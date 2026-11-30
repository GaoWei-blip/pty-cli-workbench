"""11-30：额度提醒（quota_hub.check_alerts）。假的事件总线收通知，提醒记录写临时目录。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_hub as QH  # noqa: E402

FAIL = []
H = 3600_000


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


class Bus:
    clients = []

    def __init__(self):
        self.ev = []

    def emit(self, e):
        self.ev.append(e)


def P(pid, label, *ws):
    return {'id': pid, 'label': label, 'ok': True, 'ts': 1, 'windows': list(ws)}


def W(wid, label, used, reset=None, mins=300, kind='5h'):
    w = {'id': wid, 'label': label, 'usedPercent': used, 'windowMins': mins, 'kind': kind}
    if reset:
        w['resetsAt'] = reset
    return w


def main():
    rd = tempfile.mkdtemp()
    QH.run_dir = lambda: rd
    bus = Bus()
    QH.NS.update({'BUS': bus, 'log': lambda *a: None})
    now = 1_800_000_000_000

    # 有重置时间的窗口：≥80% 提醒一次，同一周期不重复；下个周期（重置时间变了）再提醒
    out = QH.check_alerts([P('claude', 'Claude', W('five_hour', '5 小时', 85, now + 2 * H))], now)
    check(len(out) == 1 and out[0]['type'] == 'notify' and out[0]['title'] == '额度提醒'
          and out[0]['text'] == 'Claude · 5 小时：剩余 15%，2 小时 0 分钟后重置', f'≥80%：发通知（{out and out[0]["text"]}）')
    check(bus.ev and bus.ev[-1] == out[0], '通知通过事件总线发给界面（界面转成系统通知）')
    check(QH.check_alerts([P('claude', 'Claude', W('five_hour', '5 小时', 90, now + 2 * H))], now + 60_000) == [], '同一周期不重复提醒')
    out = QH.check_alerts([P('claude', 'Claude', W('five_hour', '5 小时', 82, now + 7 * H))], now + 5 * H)
    check(len(out) == 1, '下一个周期（重置时间变了）再超线：再提醒')

    # 没超线不提醒；节奏偏快且剩余不到 30% 提醒，并注明“用得偏快”
    check(QH.check_alerts([P('agy', 'Antigravity', W('g5', 'Gemini · 5 小时', 50, now + 4 * H))], now) == [], '50% 不提醒')
    fast = W('g5', 'Gemini · 5 小时', 75, now + 4 * H)  # 5 小时窗口才过 1 小时就用了 75%
    out = QH.check_alerts([P('agy', 'Antigravity', fast)], now)
    check(len(out) == 1 and out[0]['text'].endswith('（用得偏快）'), f'偏快且剩余 <30%：提醒并注明（{out and out[0]["text"]}）')

    # 没有重置时间的窗口（中转套餐“每月”）：提醒后，用量回落（已重置）要能在下个周期再提醒
    mon = lambda u: P('codex', 'Codex', W('relay_monthly', '每月', u, None, 43200, 'month'))
    out = QH.check_alerts([mon(85)], now)
    check(len(out) == 1 and out[0]['text'] == 'Codex · 每月：剩余 15%', f'月度窗口 85%：提醒（{out and out[0]["text"]}）')
    check(QH.check_alerts([mon(90)], now + H) == [], '月度窗口还在高位：不重复提醒')
    check(QH.check_alerts([mon(5)], now + 2 * H) == [], '回落到 5%（已重置）：不提醒，清掉记录')
    check(len(QH.check_alerts([mon(81)], now + 3 * H)) == 1, '下个周期再到 81%：再提醒（修之前这里永远不再提醒）')
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
