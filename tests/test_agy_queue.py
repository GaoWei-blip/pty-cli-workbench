"""12-01 单元测试：Antigravity 回复中连续发消息（排队、立即发送＝插话、停止、兜底结束后紧接着发）。
用真的 AcpAdapter ＋ 假 ACP agent（tests/fakeacp.py，按实测的 agy 1.5.17 行为：再发 prompt＝插话、旧 prompt 马上回 end_turn；
正在取消时来的 prompt 回 -32603 "being cancelled"）。不启动真的 agy。
运行：.venv/bin/python -I tests/test_agy_queue.py
"""
import json
import os
import shutil
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix='cwb-agyq-')
ST = os.path.join(TMP, 'acp')
os.makedirs(ST)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47963', CWB_AGY_NETCHECK='off', CWB_AGY_CANCEL_STEP='0.2',
                  CWB_AGY_CMD=json.dumps([sys.executable, '-I', os.path.join(ROOT, 'tests', 'fakeacp.py'), ST]))
sys.path.insert(0, ROOT)
import server as S  # noqa: E402
import providers as PV  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


S.CONF_PATH = os.path.join(TMP, 'config.json')
S.MARKS_PATH = os.path.join(TMP, 'marks.json')
S.MARKS.update({'done_at': {}, 'interrupted': {}})
EVENTS = []
_emit = S.BUS.emit
S.BUS.emit = lambda ev: (EVENTS.append(ev), _emit(ev))


def conv():
    import uuid
    c = PV.PConv(str(uuid.uuid4()), 'agy', TMP)
    PV.CONVS[c.sid] = c
    return c


def wait_for(cond, t=8.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return bool(cond())


def prompts():
    try:
        return [json.loads(l) for l in open(os.path.join(ST, 'calls.jsonl')) if json.loads(l).get('method') == 'session/prompt']
    except OSError:
        return []


def ends(c):
    return [json.loads(l) for l in open(c.path, encoding='utf-8') if json.loads(l).get('t') == 'turn_end']


def ptext(m):
    return ' '.join(b.get('text', '') for b in m['params']['prompt'] if b.get('type') == 'text')


def started(c):
    return wait_for(lambda: c.busy and c.pv.get('prompting') and '第' in (c.live or ''))


def t_stop_returns_queue():
    c = conv()
    PV.api_send({'sid': c.sid, 'text': 'SLOW 停止测试'})
    started(c)
    PV.api_send({'sid': c.sid, 'text': '排队一'})
    PV.api_send({'sid': c.sid, 'text': '排队二'})
    check(len(c.queue) == 2, '回复中发的两条进队列')
    n0, p0 = len(EVENTS), len(prompts())
    PV.api_interrupt({'sid': c.sid})
    ev = [e for e in EVENTS[n0:] if e.get('type') == 'pv-unsent']
    check(not c.queue and ev and ev[0]['texts'] == ['排队一', '排队二'] and ev[0].get('stopped'), '点停止：排队的消息马上退回输入框')
    wait_for(lambda: not c.busy)
    time.sleep(0.6)
    te = ends(c)
    check(not c.busy and te[-1]['status'] == 'interrupted' and len(prompts()) == p0, f'停止后不再发出排队的消息（之后又发了 {len(prompts()) - p0} 个 prompt）')
    check(any(i['k'] == 'note' and '排队一' in i.get('text', '') for i in c.items), '时间线里说明哪几条没发')


def t_send_now_steers():
    c = conv()
    PV.api_send({'sid': c.sid, 'text': 'SLOW 插话测试'})
    started(c)
    PV.api_send({'sid': c.sid, 'text': '补充一'})
    r = PV.api_send({'sid': c.sid, 'text': '补充二', 'now': True})
    check(r.get('queued') and r.get('now') is True, f'接口告诉界面已插进当前回复（{r}）')
    wait_for(lambda: not c.busy, 10)
    ps = [m for m in prompts() if m['params']['sessionId'] == c.meta['native']]
    check(len(ps) == 2 and ptext(ps[1]) == '补充一\n\n补充二', f'立即发送：不中断，把排队的两条合成一条再发一个 prompt（{[ptext(m) for m in ps]}）')
    mids = [i for i in c.items if i['k'] == 'user' and i.get('mid')]
    check(len(mids) == 1 and mids[0]['text'] == '补充一\n\n补充二' and mids[0].get('merged') == 2, '时间线上画成一条“插入当前回复”的消息，记下合了几条')
    te = ends(c)
    check(len(te) == 1 and te[0]['status'] == 'completed', f'旧 prompt 先回 end_turn 不算结束；整轮只结束一次（{[t["status"] for t in te]}）')
    check(te[0].get('usage', {}).get('output') == 14, f'两个 prompt 的用量加起来（{te[0].get("usage")}）')
    txt = ''.join(i.get('text', '') for i in c.items if i['k'] == 'text')
    check('插话收到：补充一' in txt and '第0段' in txt, '插话前后的回复都在这一轮里')
    check(not any(i['k'] == 'error' for i in c.items), '没有出错条目')


def t_merge_after_turn():
    c = conv()
    PV.api_send({'sid': c.sid, 'text': 'SLOW 合并测试'})
    started(c)
    for t in ('甲', '乙', '丙'):
        PV.api_send({'sid': c.sid, 'text': t})
    p0 = len(prompts())
    PV.ADAPTERS['agy'].rpc.notify('session/cancel', {'sessionId': c.meta['native']})  # 对方自己结束（不是用户点停止）→ 中断原因是 other
    wait_for(lambda: len(prompts()) > p0, 6)
    wait_for(lambda: not c.busy, 8)
    ps = prompts()[p0:]
    check(len(ps) == 1 and ptext(ps[0]) == '甲\n\n乙\n\n丙', f'这一轮结束后：排队的三条合成一条、只开一轮（{[ptext(m) for m in ps]}）')
    us = [i for i in c.items if i['k'] == 'user' and not i.get('mid')]
    check(us[-1]['text'] == '甲\n\n乙\n\n丙' and us[-1].get('merged') == 3, '时间线上是一条消息，带 merged=3（界面据此收掉三个“排队中”气泡）')


def t_now_while_connecting():
    """还在连接（第一个 prompt 还没发出）时点“立即发送”：留在队列里，接口返回 now=False，界面据此把气泡留在“排队中”。"""
    c = conv()
    c.claim()  # 占住这一轮：和 start_turn 还在 ensure_attached 时一样，prompting 还是 False
    try:
        r = PV.api_send({'sid': c.sid, 'text': '插不进去', 'now': True})
        check(r.get('queued') and r.get('now') is False and c.queue == [('插不进去', [])], f'还没连上时“立即发送”：留在队列、告诉界面没插进去（{r}）')
        r = PV.api_send_now({'sid': c.sid})
        check(r.get('now') is False and len(c.queue) == 1, f'send-now 接口同样返回没插进去（{r}）')
    finally:
        c.queue.clear()
        c.busy = False


def t_forced_end_then_send():
    old = PV.STOP_GRACE
    PV.STOP_GRACE = 2.0
    try:
        c = conv()
        PV.api_send({'sid': c.sid, 'text': 'STUCK 兜底测试'})
        started(c)
        PV.api_interrupt({'sid': c.sid})
        ok = wait_for(lambda: not c.busy, 5)
        check(ok and ends(c)[-1]['status'] == 'interrupted', '对方取消后迟迟不结束：兜底在工作台这边结束')
        check(c.pv.get('zombie'), '记下旧一轮还没停：之后它推来的内容不记到下一轮')
        n_items = len(c.items)
        PV.api_send({'sid': c.sid, 'text': '下一条'})
        ok = wait_for(lambda: c.busy, 2) and wait_for(lambda: not c.busy, 10)
        te = ends(c)
        check(ok and te[-1]['status'] == 'completed', f'紧接着发的下一条：对方还在取消时被拒，等它停下后自动重发成功（{te[-1]["status"]}）')
        new = c.items[n_items:]
        check(not any(i['k'] == 'error' for i in new), '没有报“接口出错”')
        bad = [i for i in new if (i['k'] == 'text' and '第' in i.get('text', '')) or (i['k'] == 'tool')]
        check(not bad, f'旧一轮迟到的正文、工具调用没有混进下一轮（{[i.get("text") or i.get("name") for i in bad]}）')
        check(not [e for e in S.PERMS.values() if e['req'].get('sid') == c.sid], '旧一轮迟到的授权请求不弹卡')
        txt = ''.join(i.get('text', '') for i in new if i['k'] == 'text')
        check('收到：下一条' in txt and not c.pv.get('zombie'), '下一条的回复正常显示；旧一轮返回后不再过滤')
    finally:
        PV.STOP_GRACE = old


def main():
    for f in (t_stop_returns_queue, t_send_now_steers, t_merge_after_turn, t_now_while_connecting, t_forced_end_then_send):
        try:
            f()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(False, f'{f.__name__} 异常：{e!r}')
    try:
        PV.ADAPTERS['agy'].rpc.close(0)
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
