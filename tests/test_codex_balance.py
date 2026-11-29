"""11-29：Codex 用第三方服务时查余额（quota_hub）。只用临时 CODEX_HOME 和假的 urlopen，不联网、不读真实配置。"""
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quota_hub as QH  # noqa: E402

FAIL = []
FAKE = 'sk-test-0000'


def check(c, m):
    print(('通过 ' if c else '失败 ') + m)
    if not c:
        FAIL.append(m)


def cfg(text):
    d = tempfile.mkdtemp()
    with open(os.path.join(d, 'config.toml'), 'w', encoding='utf-8') as f:
        f.write(text)
    os.environ['CODEX_HOME'] = d


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def main():
    prefs = {'codexBalance': False}
    logs = []
    QH.NS.update({'load_prefs': lambda: dict(prefs), 'log': lambda *a: logs.append(' '.join(map(str, a))), 'LOGIN_ENV': {'MY_KEY': 'env-tok'}})

    # 配置解析
    cfg('model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://relay.example.com/"\nexperimental_bearer_token = "%s"\n' % FAKE)
    check(QH.codex_custom_provider() == ('https://relay.example.com', FAKE), '自定义 provider：base_url 去掉末尾 /，令牌取 experimental_bearer_token')
    cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "https://r.example.com/v1"\nenv_key = "MY_KEY"\n')
    check(QH.codex_custom_provider() == ('https://r.example.com/v1', 'env-tok'), 'env_key：从登录环境取令牌')
    cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "http://r.example.com"\nexperimental_bearer_token = "t"\n')
    check(QH.codex_custom_provider() is None, '不是 https 不查')
    cfg('model_provider = "openai"\n')
    check(QH.codex_custom_provider() is None, '官方 openai 不查')

    # 返回字段解析（和 CC Switch 脚本同一取法）
    check(QH.parse_balance({'remaining': 12.5}) == {'remaining': 12.5, 'unit': 'USD', 'active': True}, 'remaining，单位默认 USD')
    check(QH.parse_balance({'quota': {'remaining': '3', 'unit': 'CNY'}, 'is_active': False}) == {'remaining': 3.0, 'unit': 'CNY', 'active': False}, 'quota.remaining、unit、is_active')
    check(QH.parse_balance({'balance': 7})['remaining'] == 7.0, 'balance 字段')
    check(QH.parse_balance({'foo': 1}) is None and QH.parse_balance([]) is None, '没有余额字段返回 None')

    # 请求：开关关着不查；开着请求 {base}/v1/usage（base 已带 /v1 不重复），带 Bearer
    seen = []

    def fake_urlopen(req, timeout=None, context=None):
        seen.append((req.full_url, req.get_header('Authorization'), timeout))
        return Resp(json.dumps({'remaining': 42.1, 'unit': 'USD'}).encode())
    orig = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        cfg('model_provider = "x"\n[model_providers.x]\nbase_url = "https://r.example.com/v1"\nexperimental_bearer_token = "%s"\n' % FAKE)
        QH.refresh_codex_balance()
        check(not seen and QH.codex_balance_out() is None, '开关关着：不发请求')
        prefs['codexBalance'] = True
        QH.refresh_codex_balance()
        check(seen and seen[-1][0] == 'https://r.example.com/v1/usage' and seen[-1][1] == 'Bearer ' + FAKE, '开着：请求 /v1/usage，带 Bearer 令牌')
        out = QH.codex_balance_out()
        check(out and out['remaining'] == 42.1 and out['host'] == 'r.example.com', '余额和域名')
        check(FAKE not in json.dumps(out) and all(FAKE not in x for x in logs), '令牌不进返回值、不进日志')

        def bad(req, timeout=None, context=None):
            raise urllib.error.HTTPError(req.full_url, 401, 'no', {}, None)
        urllib.request.urlopen = bad
        QH.refresh_codex_balance()
        check(QH.codex_balance_out().get('error') == 'HTTP 401' and all(FAKE not in x for x in logs), '失败：记 HTTP 状态码，不带令牌')
        prefs['codexBalance'] = False
        check(QH.codex_balance_out() is None, '关掉后不再返回余额')
    finally:
        urllib.request.urlopen = orig
    print('全部通过' if not FAIL else f'失败 {len(FAIL)} 项：' + '；'.join(FAIL))


if __name__ == '__main__':
    main()
