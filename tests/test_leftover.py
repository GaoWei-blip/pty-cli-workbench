"""12-03 单元测试：回复还没出字就被中断时，CLI 会把刚发的消息退回输入框；下一条发之前要先清掉（server.Runner.clear_leftover）。
实录：line-layout 对话里连着发了三条，第二条变成“第一条＋第二条”，第三条变成“第二条＋第三条”。
- 输入框开头是我们发过的消息：清掉，再粘贴新消息，最后发出去的只有新消息
- 空输入框的灰色提示（读屏也读得到）、用户自己在终端里打的字：不动
- 多行的旧消息也清干净
运行：.venv/bin/python -I tests/test_leftover.py
"""
import os
import shutil
import sys
import tempfile
import threading
import time

TMP = tempfile.mkdtemp(prefix='cwb-left-')
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47965')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server as S  # noqa: E402

FAIL = []
HINT = 'Try "fix lint errors"'


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


class FakeCli:
    """只模拟 CLI 的输入框：粘贴、Ctrl+U（清当前行）、退格、回车（提交并清空）。"""
    def __init__(self, text='', sent=(), eat_enters=0):
        self.text, self.sent, self.keys, self.submitted = text, list(sent), 0, []
        self.queue, self.state, self.sending, self.sid = [], {'busy': False}, False, 'test-sid'
        self.eat_enters, self.enters = eat_enters, 0

    def screen_lines(self):
        body = (self.text or HINT).split('\n')
        return [''] * 20 + ['─' * 80, '❯ ' + body[0]] + ['  ' + b for b in body[1:]] + ['─' * 80, '  ? for shortcuts']

    def key(self, name):
        self.keys += 1
        if name == 'kill-line':
            self.text = self.text.rsplit('\n', 1)[0] + '\n' if '\n' in self.text else ''

    def write(self, b):
        if b == b'\x7f':
            self.text = self.text[:-1]
        elif b == b'\r':
            self.enters += 1
            if self.eat_enters > 0:
                self.eat_enters -= 1
                return
            self.submitted.append(self.text)
            self.text = ''
        else:
            s = b.decode()
            self.text += s.replace('\x1b[200~', '').replace('\x1b[201~', '')

    def analyze(self, force=False):
        pass

    clear_leftover = S.Runner.clear_leftover
    _flush = S.Runner._flush


def main():
    first = '夹角 ≥60°，穿越的话就要换地埋了吧'
    second = '夹角 ≥60°，长度该不该控制'

    # 实录：第一条被中断后退回输入框，再发第二条
    c = FakeCli(text=first, sent=[S.squash(first)])
    c.queue.append((second, [], False))
    c._flush()
    for _ in range(100):
        if not c.sending:
            break
        time.sleep(0.05)
    check(c.submitted == [second], f'被中断退回的旧消息先清掉，只发新消息（实际发出 {c.submitted!r}）')

    # 发完一条正常提交，再发第二条：输入框里只有灰色提示，不按清除键
    c = FakeCli()
    c.queue.append((first, [], False))
    c._flush()
    for _ in range(100):
        if not c.sending:
            break
        time.sleep(0.05)
    keys = c.keys
    c.queue.append((second, [], False))
    c._flush()
    for _ in range(100):
        if not c.sending:
            break
        time.sleep(0.05)
    check(c.submitted == [first, second], f'正常连发两条，各发各的（实际 {c.submitted!r}）')
    check(c.keys == keys, '输入框只有灰色提示时不按清除键')

    # 很短的消息（如 y）：灰色提示里也有 y，不能当成旧消息
    c = FakeCli(sent=['y'])
    check(c.clear_leftover() is False and c.keys == 0, '短消息不会把灰色提示误认成旧消息')

    # 用户自己在终端里打的字：不是我们发的，不动
    c = FakeCli(text='用户在终端里打的字', sent=[S.squash(first)])
    check(c.clear_leftover() is False and c.text == '用户在终端里打的字', '不是我们发过的内容不清')

    # 多行的旧消息
    multi = '第一行说明\n第二行补充\n第三行'
    c = FakeCli(text=multi, sent=[S.squash(multi)])
    check(c.clear_leftover() is True and c.text == '', f'多行的旧消息清干净（剩下 {c.text!r}）')

    # @文件路径结尾：粘贴末尾补空格避免触发 @ 补全，且即使第一次回车被弹窗吃掉也能自动补回车提交
    at_msg = '@/Users/gw70899/Downloads/失败请求.json'
    c = FakeCli(eat_enters=1)
    c.queue.append((at_msg, [], False))
    c._flush()
    for _ in range(100):
        if not c.sending:
            break
        time.sleep(0.05)
    check(c.submitted == [at_msg + ' '] and c.enters == 2,
          f'@路径末尾补空格且回车被吃时自动补按提交（发出 {c.submitted!r}，回车 {c.enters} 次）')

    # 单字母短消息（T）正常提交后，不会被灰色提示（Try "fix lint errors"）误判而多按回车
    c = FakeCli()
    c.queue.append(('T', [], False))
    c._flush()
    for _ in range(100):
        if not c.sending:
            break
        time.sleep(0.05)
    check(c.submitted == ['T'] and c.enters == 1,
          f'短消息 T 正常提交后不多按回车（发出 {c.submitted!r}，回车 {c.enters} 次）')


if __name__ == '__main__':
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f'\n失败 {len(FAIL)} 项' + ('：' + '；'.join(FAIL) if FAIL else ''))
    sys.exit(1 if FAIL else 0)
