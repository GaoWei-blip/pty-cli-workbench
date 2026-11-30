"""11-30：截图在原生 App 截不了时改用无头浏览器（features.api_ui_shot / headless_shot）。不启动真的浏览器，输出写临时目录。"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import features as F  # noqa: E402

FAIL = []


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


class Bus:
    clients = []

    def emit(self, ev):
        pass


def main():
    logs = []
    F.NS.update({'BUS': Bus(), 'log': lambda *a: logs.append(' '.join(map(str, a)))})
    F.ui_sid = lambda b: 'sid'
    d = tempfile.mkdtemp()
    out = os.path.join(d, 'a.png')
    F.shot_out = lambda o: out
    body = {'sid': '0' * 36, 'url': 'https://example.com/', 'w': 800, 'h': 600}

    calls = []

    def fake_ok(url, w, h, o):
        calls.append((url, w, h, o))
        return w, h, 1234
    F.headless_shot = fake_ok
    r = F.api_ui_shot(dict(body))
    check(calls == [('https://example.com/', 800, 600, out)] and r == {'path': out, 'w': 800, 'h': 600, 'bytes': 1234, 'via': 'headless'},
          '没打开工作台窗口：改用无头浏览器，返回 via=headless')
    check(any('改用无头浏览器' in x for x in logs), '记一条日志说明原生没截成')

    def fake_bad(url, w, h, o):
        raise ValueError('本机没有 Chrome')
    F.headless_shot = fake_bad
    try:
        F.api_ui_shot(dict(body))
        check(False, '两边都失败应该报错')
    except ValueError as e:
        check('工作台窗口没有打开' in str(e) and '本机没有 Chrome' in str(e), f'两边都失败：报错里有两边的原因（{e}）')

    try:
        F.api_ui_shot(dict(body, w=100))
        check(False, '尺寸超范围应该报错')
    except ValueError as e:
        check('尺寸超出范围' in str(e), '尺寸检查在两条路之前，不会去起浏览器')

    os.environ['CWB_CHROME'] = sys.executable  # 指定的可执行文件优先
    check(F.chrome_bin() == sys.executable, 'CWB_CHROME 指定浏览器')
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
