"""11-29：看过的时间（seen_at）存在后台、各设备同步。只写临时目录里的标记文件，不碰真实的 .run。"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server as S  # noqa: E402

FAIL = []


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


def main():
    S.MARKS_PATH = os.path.join(tempfile.mkdtemp(), 'marks.json')
    ev = []
    S.BUS.emit = lambda e: ev.append(e)
    for k in S.MARKS:
        S.MARKS[k].clear()
    S.load_marks()
    check('*' in S.MARKS['seen_at'], '首次加载记下基准 *')
    sid = '11111111-2222-4333-8444-555555555555'
    check(S.seen_of(sid) == S.MARKS['seen_at']['*'], '没看过的对话用基准')
    t = time.time() - 10
    check(S.mark_seen(sid, t) and S.seen_of(sid) == t, 'mark_seen 记下时间')
    check(not S.mark_seen(sid, t - 5), '更早的时间不回退')
    check(ev and ev[-1] == {'type': 'marks', 'sid': sid, 'seen_at': t}, '广播 marks 事件')
    with open(S.MARKS_PATH, encoding='utf-8') as f:
        check(json.load(f)['seen_at'][sid] == t, '写进标记文件')
    r = S.api_mark_seen({'marks': {sid: t + 3, 'bad-id': 1, '*': 0}})
    check(r['n'] == 1 and S.seen_of(sid) == t + 3 and S.MARKS['seen_at']['*'] > 0, '批量上传：非法 ID、* 都忽略')
    check(S.api_mark_seen({'sid': sid})['n'] == 1, '不带时间就用现在')
    S.mark_seen(sid, time.time() + 9999)
    check(S.MARKS['seen_at'][sid] <= time.time() + 6, '未来时间截到现在 +5 秒')
    S.MARKS['seen_at'].clear()
    S.load_marks()
    check(sid in S.MARKS['seen_at'], '重新加载后还在')
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
