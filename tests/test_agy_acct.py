"""11-30：Antigravity 账号（agy_acct.py）。用假命令代替 agy：读账号＝打印交互界面开头；登录＝打印链接、改“当前账号”、退出。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import Mock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='cwb-agyacct-')
os.environ['CWB_DATA_DIR'] = os.path.join(TMP, 'data')
EMAIL = os.path.join(TMP, 'email.txt')
FAKE_ACCT = os.path.join(TMP, 'fake_acct.py')
FAKE_LOGIN = os.path.join(TMP, 'fake_login.py')
with open(FAKE_ACCT, 'w') as f:
    f.write(f'''import sys, time
e = open({EMAIL!r}).read().strip()
if not e:
    print("Please sign in with Google"); sys.stdout.flush(); time.sleep(30)
sys.stdout.write("\\x1b[2J\\x1b[H\\x1b[1;35mAntigravity CLI 1.5.17\\x1b[0m\\r\\n" + e + " (Google AI Pro)\\r\\nGemini 4 Neon (High)\\r\\n")
sys.stdout.flush()
time.sleep(30)
''')
FAKE_LATE = os.path.join(TMP, 'fake_late.py')
with open(FAKE_LATE, 'w') as f:
    f.write('''import sys, time
w = sys.stdout.write
w("\\x1b[2J\\x1b[H   ab  Antigravity CLI 1.5.17\\r\\n  cdef late@gmail.com\\r\\n"); sys.stdout.flush()
time.sleep(1.2)
w("\\x1b[2;1H  cdef late@gmail.com (Google AI Ultra)\\r\\n"); sys.stdout.flush()
time.sleep(30)
''')
with open(FAKE_LOGIN, 'w') as f:
    f.write(f'''import sys, time
mode = sys.argv[1]
print("Opening browser: https://accounts.google.com/o/oauth2/auth?client_id=x&state=y")
if mode == 'slow':
    time.sleep(30)
if mode == 'fail':
    print("login failed: user denied"); sys.exit(3)
code = input("Enter the authorization code: ").strip()
if code != "4/0AbCd-xyz_123":
    print("Invalid code"); sys.exit(2)
open({EMAIL!r}, 'w').write("new.user@gmail.com")
''')
open(EMAIL, 'w').write('old.user@gmail.com')
PY = sys.executable
os.environ['CWB_AGY_ACCT_CMD'] = json.dumps([PY, FAKE_ACCT])
os.environ['CWB_AGY_ACCT_TIMEOUT'] = '6'
os.environ['CWB_AGY_PLAN_WAIT'] = '4'
sys.path.insert(0, ROOT)
import server as S  # noqa: E402
import providers as PV  # noqa: E402
import prov_acp as PA  # noqa: E402
import agy_acct as AA  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


S.CONF_PATH = os.path.join(TMP, 'config.json')
EVENTS = []
_emit = S.BUS.emit
S.BUS.emit = lambda ev: (EVENTS.append(ev), _emit(ev))


class Fake(PA.AcpAdapter):
    stops = 0

    def status(self, force=False):
        return {'installed': True, 'ok': True}

    def stop_proc(self, why):
        Fake.stops += 1

    def kids_running(self, cs):
        return False


def wait_login(t=10):
    end = time.time() + t
    while time.time() < end:
        v = AA.api_agy_login({'action': 'status'})
        if v['login']['state'] != 'running':
            return v
        time.sleep(0.1)
    return AA.api_agy_login({'action': 'status'})


def set_login(mode):
    os.environ['CWB_AGY_LOGIN_CMD'] = json.dumps([PY, FAKE_LOGIN, mode])


def t_registered():
    check('agy-account' in S.API and 'agy-login' in S.API, '接口已登记')


def t_read():
    v = AA.api_agy_account({'refresh': True})
    a = v['account']
    check(v['installed'] and a['email'] == 'old.user@gmail.com' and a['plan'] == 'Google AI Pro' and a['version'] == '1.5.17',
          f'读账号：从伪终端屏幕读出邮箱、套餐、版本（{a}）')
    t0 = time.time()
    v = AA.api_agy_account({})
    check(v['account']['email'] == 'old.user@gmail.com' and time.time() - t0 < 0.5, '没过期时直接用缓存')
    open(EMAIL, 'w').write('')
    v = AA.api_agy_account({'refresh': True})
    check(not v['account']['email'] and '没登录' in v['account']['error'], f'没登录时提示（{v["account"]["error"]}）')
    open(EMAIL, 'w').write('old.user@gmail.com')
    AA.api_agy_account({'refresh': True})


def t_head_re():
    scr = ("     ▄▀▀▄        Antigravity CLI 1.5.17\n     ▀▀▀▀▀▀       someone@gmail.com (Google AI Pro)\n"
           "    ▀▀▀▀▀▀▀▀      Gemini 4 Neon (High)\n")
    m = AA.HEAD_RE.search(scr)
    check(m and m.groups() == ('1.5.17', 'someone@gmail.com', 'Google AI Pro'), f'左边带 logo 字符的开头也认得出（{m and m.groups()}）')
    m = AA.HEAD_RE.search("Antigravity CLI 1.5.17\nsomeone@example.co.uk\nGemini\n")
    check(m and m.groups() == ('1.5.17', 'someone@example.co.uk', None), '没有套餐时也认得出邮箱')


def t_login_status():
    with patch.dict(os.environ):
        os.environ.pop('CWB_AGY_ACCT_CMD', None)
        with patch.object(AA.subprocess, 'run') as run, patch.object(AA, 'read_screen') as screen:
            run.return_value = Mock(returncode=0, stdout='\x1b[32mSigned in as current.user@example.co.uk (Google OAuth).\x1b[0m\n', stderr='')
            v = AA.api_agy_account({'refresh': True})['account']
            check(v['email'] == 'current.user@example.co.uk' and not v['error'] and not screen.called,
                  '官方登录状态直接读邮箱，不启动会卡在首次引导的交互界面')
            check(not v['plan'] and run.call_args.args[0][-2:] == ['login', '--status'],
                  '只调用只读状态命令，Google OAuth 不当作套餐')

            fallback = {'email': 'legacy@example.com', 'plan': 'Google AI Pro', 'version': '1.5.17'}
            screen.return_value = fallback
            run.return_value = Mock(returncode=2, stdout='', stderr='unknown command: login')
            found = Mock()
            check(AA.read_account(found) == fallback and screen.call_args.args == (found,),
                  '旧版本不支持登录状态命令时，仍读启动屏幕并传递套餐回调')

            screen.reset_mock()
            run.return_value = Mock(returncode=1, stdout='', stderr="Error: not signed in; run 'agy login' to sign in")
            try:
                AA.read_account()
                check(False, '官方状态未登录应报错')
            except ValueError as e:
                check('还没登录' in str(e) and not screen.called, '官方状态未登录时明确提示，不启动交互登录')

            run.return_value = Mock(returncode=1, stdout='Signed in as stale@example.com (Google OAuth).', stderr='failed')
            check(AA.read_account() == fallback, '失败命令输出里的邮箱不视为已登录账号')

            screen.reset_mock()
            run.side_effect = subprocess.TimeoutExpired(['agy', 'login', '--status'], 10)
            try:
                AA.read_account()
                check(False, '状态查询超时应报错')
            except ValueError as e:
                check('查询超时' in str(e) and not screen.called, '状态查询超时给出提示，不再启动交互界面')

    with patch.object(AA.subprocess, 'run') as run, patch.object(AA, 'read_screen', return_value=fallback):
        check(AA.read_account() == fallback and not run.called, '测试替身命令仍直接读屏幕，不调用真实 agy')


def t_onboarding():
    cmd = [PY, '-c', 'import time; print("Welcome to Antigravity CLI!\\nChoose your color scheme:", flush=True); time.sleep(30)']
    with patch.dict(os.environ, CWB_AGY_ACCT_CMD=json.dumps(cmd)):
        t0 = time.time()
        try:
            AA.read_account()
            check(False, '首次引导页应明确提示')
        except ValueError as e:
            check('完成首次设置' in str(e) and time.time() - t0 < 3,
                  '旧版本停在配色引导时立即明确提示，不误报界面改版')


def t_plan_late():
    keep = os.environ['CWB_AGY_ACCT_CMD']
    os.environ['CWB_AGY_ACCT_CMD'] = json.dumps([PY, FAKE_LATE])
    try:
        t0 = time.time()
        v = AA.api_agy_account({'refresh': True})
        a = v['account']
        check(a['email'] == 'late@gmail.com' and not a['plan'] and a['reading'] and time.time() - t0 < 1.0,
              f'读到邮箱先返回，套餐还在等（{a}，{time.time() - t0:.1f}s）')
        end = time.time() + 5
        while AA.READING['on'] and time.time() < end:
            time.sleep(0.1)
        a = AA.api_agy_account({})['account']
        check(a['plan'] == 'Google AI Ultra' and not a['reading'], f'套餐晚出来也补上（{a}）')
    finally:
        os.environ['CWB_AGY_ACCT_CMD'] = keep
        AA.api_agy_account({'refresh': True})


def t_switch_ok():
    set_login('ok')
    n0, s0 = len(EVENTS), Fake.stops
    v = AA.api_agy_login({'action': 'start'})
    check(v['login']['state'] == 'running' and Fake.stops == s0 + 1, '开始登录：先停掉 agy 进程')
    time.sleep(0.3)
    v = AA.api_agy_login({'action': 'status'})
    check(v['login']['url'].startswith('https://accounts.google.com/'), f'登录链接带给界面（{v["login"]["url"]}）')
    time.sleep(0.3)
    v = AA.api_agy_login({'action': 'status'})
    check(v['login']['state'] == 'running' and 'authorization code' in v['login']['prompt'], f'等验证码时把提示带给界面（{v["login"]["prompt"]}）')
    for bad in ('', 'ab', 'has space', 'x\ny'):
        try:
            AA.api_agy_login({'action': 'code', 'code': bad})
            check(False, f'验证码 {bad!r} 应报错')
        except ValueError:
            pass
    v = AA.api_agy_login({'action': 'code', 'code': '  4/0AbCd-xyz_123 '})
    check(v['login']['codeSent'] > 0 and '4/0AbCd' not in v['login']['prompt'], '提交验证码：写进登录进程，回显的验证码不给界面')
    v = wait_login()
    check(v['login']['state'] == 'done' and v['account']['email'] == 'new.user@gmail.com', f'登录完成：重读到新账号（{v}）')
    try:
        AA.api_agy_login({'action': 'code', 'code': '4/0AbCd-xyz_123'})
        check(False, '登录结束后提交验证码应报错')
    except ValueError as e:
        check('已经结束' in str(e), '登录结束后再提交验证码：提示重新开始')
    check(Fake.stops == s0 + 2, '登录完成后再停一次 agy 进程')
    toasts = [e['text'] for e in EVENTS[n0:] if e.get('type') == 'toast']
    check(toasts == ['已切换到 new.user@gmail.com'], f'推“已切换到”提示（{toasts}）')


def t_switch_fail():
    set_login('fail')
    AA.api_agy_login({'action': 'start'})
    v = wait_login()
    check(v['login']['state'] == 'failed' and '退出码 3' in v['login']['error'] and 'denied' in v['login']['error'],
          f'登录失败：带退出码和最后一行输出（{v["login"]["error"]}）')
    set_login('ok')
    AA.api_agy_login({'action': 'start'})
    time.sleep(0.4)
    AA.api_agy_login({'action': 'code', 'code': 'wrong-code'})
    v = wait_login()
    check(v['login']['state'] == 'failed' and 'Invalid code' in v['login']['error'] and 'wrong-code' not in v['login']['error'],
          f'验证码不对：登录失败，带上 agy 的提示（{v["login"]["error"]}）')
    check(v['account']['email'] == 'new.user@gmail.com', '失败时账号显示不变')


def t_cancel():
    set_login('slow')
    v = AA.api_agy_login({'action': 'start'})
    p = AA.LOGIN['proc']
    time.sleep(0.3)
    v2 = AA.api_agy_login({'action': 'start'})
    check(v2['login']['state'] == 'running' and AA.LOGIN['proc'] is p, '登录进行中再点开始：不重复起')
    v = AA.api_agy_login({'action': 'cancel'})
    time.sleep(0.8)
    v = AA.api_agy_login({'action': 'status'})
    check(v['login']['state'] == 'cancelled' and p.poll() is not None, '取消：登录进程被关掉')


def t_busy():
    import uuid
    c = PV.PConv(str(uuid.uuid4()), 'agy', TMP)
    PV.CONVS[c.sid] = c
    c.busy = True
    set_login('ok')
    try:
        AA.api_agy_login({'action': 'start'})
        check(False, '有对话在回复时应拒绝')
    except ValueError as e:
        check('正在回复' in str(e) and AA.LOGIN['state'] != 'running', f'有对话在回复时拒绝切换（{e}）')
    finally:
        c.busy = False
        PV.CONVS.pop(c.sid, None)


def main():
    old = PV.ADAPTERS['agy']
    PV.ADAPTERS['agy'] = Fake()
    PV.ADAPTERS['agy'].rpc = object()  # 当作 agy 进程在跑（stop_proc 被换成计数）
    try:
        for f in (t_registered, t_read, t_head_re, t_login_status, t_onboarding, t_plan_late, t_switch_ok, t_switch_fail, t_cancel, t_busy):
            try:
                f()
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(False, f'{f.__name__} 异常：{e!r}')
    finally:
        PV.ADAPTERS['agy'] = old
        shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
