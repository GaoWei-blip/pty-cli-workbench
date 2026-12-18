"""单元测试：切换对话/刷新/重连后排队中消息的恢复（Claude 与 Codex/Antigravity）。
运行：.venv/bin/python -I tests/test_queue_restore.py
"""
import os
import shutil
import sys
import tempfile
import threading

TMP = tempfile.mkdtemp(prefix='cwb-qrest-')
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47967')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server as S  # noqa: E402
import providers as PV  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


def main():
    # 1. server.queued_on_screen：单条、多条、多行、无排队
    lines_one = [
        '⏺ 正在处理中…',
        '',
        '❯ http://example/#/batch',
        '  ⎿  Queued · ctrl+x ctrl+s to send now',
        '✢ Thinking…',
        '❯ Press up to edit queued messages',
    ]
    check(S.queued_on_screen(lines_one) == ['http://example/#/batch'], f'单条排队提取：{S.queued_on_screen(lines_one)}')

    lines_multi = [
        '⏺ 正在分析',
        '',
        '❯ 第一条排队消息',
        '  第一条续行',
        '❯ 第二条排队消息…',
        '  ⎿  Queued · ctrl+x ctrl+s to send now',
        '✢ Thinking…',
    ]
    qs = S.queued_on_screen(lines_multi)
    check(qs == ['第一条排队消息\n第一条续行', '第二条排队消息…'], f'多条多行排队提取：{qs}')
    check(S.queued_on_screen(['⏺ 普通输出', '❯ ']) == [], '无排队提示时返回空列表')

    # 2. Runner.queued_items：屏幕截断时从 sent_q 还原完整文本与图片，并拼接本地 r.queue
    r = S.Runner.__new__(S.Runner)
    r.have_screen = True
    r.qlock = threading.Lock()
    r.state = {'alive': True, 'busy': True}
    r.sending = False
    r.screen_lines = lambda: lines_multi
    r.sent_q = [
        {'text': '第一条排队消息\n第一条续行', 'imgs': ['/tmp/a.png']},
        {'text': '第二条排队消息完整很长很长的内容', 'imgs': []},
    ]
    r.queue = [('第三条还在本地队列', ['/tmp/b.png'], False)]
    items = r.queued_items()
    check(len(items) == 3 and items[0] == {'text': '第一条排队消息\n第一条续行', 'imgs': ['/tmp/a.png']}
          and items[1]['text'] == '第二条排队消息完整很长很长的内容'
          and items[2] == {'text': '第三条还在本地队列', 'imgs': ['/tmp/b.png']},
          f'Runner.queued_items 完整还原 CLI 屏幕排队 + 本地队列：{items}')

    # 3. providers.payload 返回 c.queue（Codex / Antigravity）
    c = PV.PConv('44444444-4444-4444-4444-444444444444', 'codex', TMP)
    PV.CONVS[c.sid] = c
    c.busy = True
    c.queue = [('排队一', ['/tmp/1.png']), ('排队二', [])]
    p = PV.payload(c)
    check(p.get('queued') == [{'text': '排队一', 'imgs': ['/tmp/1.png']}, {'text': '排队二', 'imgs': []}],
          f'providers.payload 返回排队列表：{p.get("queued")}')
    PV.api_unqueue({'sid': c.sid})
    check(PV.payload(c).get('queued') == [], 'unqueue 后 payload.queued 清空')
    PV.CONVS.pop(c.sid, None)

    shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
