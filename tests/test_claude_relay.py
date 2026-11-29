"""11-29：Claude 走中转时由工作台查额度（quota_hub.refresh_claude_relay）。临时 HOME、假脚本、假的 _post，不联网。"""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_hub as QH  # noqa: E402

FAIL = []
KEY = 'cr_' + 'x' * 68


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


def setup_home(base='https://api.relay.example.com/api', key=KEY, data="https://relay.example.com/q"):
    h = tempfile.mkdtemp()
    os.makedirs(os.path.join(h, '.claude'))
    with open(os.path.join(h, '.claude', 'settings.json'), 'w') as f:
        json.dump({'env': {'ANTHROPIC_BASE_URL': base, 'ANTHROPIC_AUTH_TOKEN': key}}, f)
    with open(os.path.join(h, '.claude', 'crs-statusline.sh'), 'w') as f:
        f.write(f"#!/bin/sh\nCRS_DATA='{data}'\nCRS_SETUP_VER='v9'\n")
    QH.NS['HOME'] = h
    return h


def main():
    prefs = {'claudeRelayQuota': True}
    logs, calls = [], []
    dd = tempfile.mkdtemp()
    QH.NS.update({'load_prefs': lambda: dict(prefs), 'log': lambda *a: logs.append(' '.join(map(str, a)))})
    QH.data_dir = lambda: dd
    QH.home = lambda: QH.NS['HOME']

    # 识别条件
    setup_home()
    cr = QH.claude_relay()
    check(cr and cr[0] == 'https://relay.example.com/q' and cr[2] == 'example.com' and cr[3] == 'v9', '识别：CRS_DATA、同域名、setupVersion')
    setup_home(base='https://api.other.com')
    check(QH.claude_relay() is None, '域名不同：不查（防止把别家的 Key 发过去）')
    setup_home(key='sk-ant-xxx')
    check(QH.claude_relay() is None, 'Key 不是 cr_ 开头：不查')
    setup_home(data='http://relay.example.com/q')
    check(QH.claude_relay() is None, '查询地址不是 https：不查')

    usage = {'fiveHour': {'utilization': 40.5, 'resetsAt': '2026-11-30T03:00:00.123+00:00'},
             'sevenDay': {'utilization': 12, 'resetsAt': '2026-12-03T09:00:00+00:00'},
             'sevenDayOpus': {'utilization': 7, 'modelName': 'Fable', 'resetsAt': '2026-12-03T09:00:00+00:00'}}
    replies = {}

    def fake_post(url, doc):
        calls.append((url.rsplit('/', 1)[-1], doc))
        return replies[url.rsplit('/', 1)[-1]]
    QH._post = fake_post
    h = setup_home()

    # 正常：两步查询，写 crs 文件
    replies.update({'get-key-id': json.dumps({'success': True, 'data': {'viewToken': 'VT'}}),
                    'user-stats': json.dumps({'data': {'accounts': [{'claudeUsage': {'fiveHour': {'utilization': 99}}}],
                                                       'statusline': {'claudeUsage': usage}}})})
    QH.refresh_claude_relay()
    check([c[0] for c in calls] == ['get-key-id', 'user-stats'] and calls[0][1] == {'apiKey': KEY}
          and calls[1][1] == {'viewToken': 'VT', 'setupVersion': 'v9'}, '两步查询：get-key-id 换 viewToken，再查 user-stats')
    d = json.load(open(os.path.join(h, '.claude', '.crs-quota.json')))
    check([w['lbl'] for w in d['w']] == ['5h', '7d', 'Fable'] and d['w'][0]['u'] == 40.5 and d['w'][0]['t'] == 18000,
          '取最后一个 claudeUsage（在用的号），三个窗口，第三个用 modelName')
    check(d['w'][0]['r'] == 1796007600 and oct(os.stat(os.path.join(h, '.claude', '.crs-quota.json')).st_mode)[-3:] == '600',
          '重置时间转成秒；文件权限 600')
    check(all(KEY not in x for x in logs) and KEY not in json.dumps(d), 'Key 不进日志、不进文件')
    w = QH.claude_windows(d)
    check([x['id'] for x in w] == ['five_hour', 'seven_day', 'seven_day_fable'], '工作台原有的读取逻辑能直接读')

    # Key 不可用：写错误、记下，24 小时内不再请求（防封 IP）
    calls.clear()
    replies['get-key-id'] = json.dumps({'error': {'type': 'invalid_request_error', 'code': 'key_not_found'}})
    QH.refresh_claude_relay()
    d = json.load(open(os.path.join(h, '.claude', '.crs-quota.json')))
    check(d.get('err') == 'Key 不可用' and os.path.exists(QH.keybad_path()), 'Key 不可用：写错误并记下')
    calls.clear()
    QH.refresh_claude_relay()
    check(calls == [], '记下之后 24 小时内不再请求')
    with open(QH.keybad_path(), 'w') as f:
        json.dump({'ts': time.time() - 90000, 'k': QH._keysum(KEY)}, f)
    replies['get-key-id'] = json.dumps({'data': {'viewToken': 'VT'}})
    QH.refresh_claude_relay()
    check(calls and calls[0][0] == 'get-key-id', '过了 24 小时再查')

    # 网络出错：不改文件、不记 keybad
    os.remove(QH.keybad_path())
    before = open(os.path.join(h, '.claude', '.crs-quota.json')).read()

    def boom(url, doc):
        raise OSError('down')
    QH._post = boom
    QH.refresh_claude_relay()
    check(open(os.path.join(h, '.claude', '.crs-quota.json')).read() == before and not os.path.exists(QH.keybad_path()),
          '网络出错：保留原文件，不当成 Key 不可用')

    # 开关关着：不请求
    QH._post = fake_post
    calls.clear()
    prefs['claudeRelayQuota'] = False
    QH.refresh_claude_relay()
    check(calls == [], '开关关着：不请求')
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
