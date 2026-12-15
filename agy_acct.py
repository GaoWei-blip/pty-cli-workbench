"""11-30：Antigravity 账号——显示当前登录的账号、在工作台里切换账号。

实测（agy 1.5.17，11-30）：
- Google 登录整台电脑只有一份（钥匙串里），不按 --gemini-dir / --app-data-dir 分开：空的 --gemini-dir 照样能建会话。
  所以只做“切换当前登录的账号”，不做多账号并存；工作台不读、不写钥匙串。
- `agy acp --login` 在已经登录时也会打开浏览器重新走 Google 登录，登录成功就退出（退出码 0），新账号覆盖旧的；
  终端里的 agy 跟着换，旧的 Antigravity 对话换账号后照样能续接。
- 当前账号：优先用 `agy login --status` 读取邮箱，不受交互界面的首次引导影响；不支持该命令的旧版本，
  在伪终端里起一次 `agy` 读“Antigravity CLI <版本> / <邮箱> (<套餐>)”后关闭。结果缓存，打开设置页才读。

切换流程（api_agy_login start）：有 Antigravity 对话在回复、排队、等确认或子代理在跑时拒绝；
停掉工作台的 agy 进程（下次用到时自己再起）→ 伪终端里跑 `agy acp --login --app-data-dir antigravity-cwb`（它自己开浏览器，
输出里的登录链接也带给界面，浏览器没弹出来时可以点）→ 浏览器登录完给一串验证码，agy 在命令行等着输入：界面贴进来，
写进登录进程的终端再回车（action code；回显的验证码不再显示给界面）→ 退出码 0 算成功：再停一次 agy 进程、清状态缓存、重读账号、推提示。
测试用 CWB_AGY_ACCT_CMD（JSON 数组，读账号用的命令）、CWB_AGY_LOGIN_CMD（登录用的命令）换成假的。
"""
import json
import os
import re
import select
import signal
import subprocess
import threading
import time

NS = {}      # server 的全局字典（providers.setup 里给）
PV = None    # providers 模块
LOCK = threading.RLock()
ACCT = {'email': '', 'plan': '', 'version': '', 'at': 0, 'error': ''}
LOGIN = {'state': 'idle', 'url': '', 'tail': '', 'prompt': '', 'started': 0, 'ended': 0, 'error': '', 'proc': None, 'fd': None,
         'secret': '', 'codeSent': 0}
CODE_RE = re.compile(r'^[\x21-\x7e]{4,2048}$')  # 浏览器给的验证码：可见 ASCII、不含空白
READING = {'on': False}
ACCT_TTL = 600
READ_TIMEOUT = float(os.environ.get('CWB_AGY_ACCT_TIMEOUT') or 25)
PLAN_WAIT = float(os.environ.get('CWB_AGY_PLAN_WAIT') or 15)
LOGIN_TIMEOUT = float(os.environ.get('CWB_AGY_LOGIN_TIMEOUT') or 600)
# 版本、账号两行左边可能还有 logo 的字符（不同终端、配色下 logo 不一样），所以下一行邮箱前允许任意非 @ 字符
HEAD_RE = re.compile(r'Antigravity CLI\s+v?([\d.]+)[^\n]*\n[^\n@]*?([\w.+-]+@[\w-]+(?:\.[\w-]+)+)[ \t]*(?:\(([^)\n]*)\))?')
EMAIL_RE = re.compile(r'[\w.+-]+@([\w-]+(?:\.[\w-]+)+)')
URL_RE = re.compile(r'https://[^\s\x1b"\'<>]+')
ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[=>]')
STATUS_RE = re.compile(r'^Signed in as\s+([\w.+-]+@[\w-]+(?:\.[\w-]+)+)(?=[\s.(]|$)', re.I | re.M)


def log(*a):
    if 'log' in NS:
        NS['log']('[Antigravity 账号]', *a)


def adapter():
    return PV.ADAPTERS.get('agy') if PV else None


def exe():
    a = adapter()
    return (a.argv()[0] if a else None) or 'agy'


def env():
    a = adapter()
    e = a.env() if a else dict(os.environ)
    e['TERM'] = 'xterm-256color'
    return e


def acct_cmd():
    if os.environ.get('CWB_AGY_ACCT_CMD'):
        return json.loads(os.environ['CWB_AGY_ACCT_CMD'])
    return [exe()]


def login_cmd():
    if os.environ.get('CWB_AGY_LOGIN_CMD'):
        return json.loads(os.environ['CWB_AGY_LOGIN_CMD'])
    import prov_acp
    return [exe(), 'acp', '--login', '--app-data-dir', prov_acp.APP_DATA]


def spawn_pty(cmd, cwd, cols=120, rows=40):
    """在伪终端里起命令（自成进程组，方便整组关掉）；返回 (进程, 主端 fd)。"""
    import fcntl
    import struct
    import termios
    mfd, sfd = os.openpty()
    try:
        fcntl.ioctl(sfd, termios.TIOCSWINSZ, struct.pack('HHHH', rows, cols, 0, 0))
    except OSError:
        pass
    try:
        p = subprocess.Popen(cmd, stdin=sfd, stdout=sfd, stderr=sfd, cwd=cwd, env=env(), start_new_session=True, close_fds=True)
    finally:
        os.close(sfd)
    return p, mfd


def kill_group(p):
    if not p or p.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 2)):
        try:
            os.killpg(p.pid, sig)
        except OSError:
            return
        try:
            p.wait(wait)
            return
        except subprocess.TimeoutExpired:
            pass


def read_account(found=None):
    """新版本直接读官方登录状态；旧版本或测试替身仍用启动屏幕。"""
    if not os.environ.get('CWB_AGY_ACCT_CMD'):
        try:
            p = subprocess.run([exe(), 'login', '--status'], cwd=NS.get('HOME') or os.path.expanduser('~'),
                               env=env(), capture_output=True, text=True, timeout=min(READ_TIMEOUT, 10))
        except subprocess.TimeoutExpired:
            raise ValueError('Antigravity 登录状态查询超时，请稍后刷新') from None
        txt = ANSI_RE.sub('', p.stdout)
        m = STATUS_RE.search(txt)
        if p.returncode == 0 and m:
            # 括号里的 Google OAuth 是登录方式，不是套餐；状态命令也不提供 CLI 版本。
            return {'email': m.group(1), 'plan': '', 'version': ''}
        if p.returncode != 0 and re.search(r'\bnot signed in\b', txt + '\n' + p.stderr, re.I):
            raise ValueError('Antigravity 还没登录')
    return read_screen(found)


def read_screen(found=None):
    """在伪终端里起一次 agy，读开头的“Antigravity CLI <版本> / <邮箱> (<套餐>)”；读到就关。返回 dict 或抛 ValueError。
    套餐要联网查，常比邮箱晚好几秒（实测服务里 6 秒还没出来）：读到邮箱先调 found(结果)，再最多等 PLAN_WAIT 秒的套餐。"""
    import pyte
    scr = pyte.Screen(120, 40)
    st = pyte.ByteStream(scr)
    p, fd = spawn_pty(acct_cmd(), NS.get('HOME') or os.path.expanduser('~'))
    t0 = time.time()
    got, grace = None, 0
    try:
        while time.time() - t0 < READ_TIMEOUT + (PLAN_WAIT if got else 0) and not (got and time.time() > grace):
            r, _, _ = select.select([fd], [], [], 0.25)
            if r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b''
                if not data:
                    break
                st.feed(data)
                txt = '\n'.join(x.rstrip() for x in scr.display)
                if 'Choose your color scheme:' in txt:
                    raise ValueError('请先在终端运行 agy 完成首次设置，再刷新账号')
                m = HEAD_RE.search(txt)
                if m:
                    first = not got
                    got = {'version': m.group(1), 'email': m.group(2), 'plan': (m.group(3) or '').strip()}
                    if got['plan']:
                        return got
                    if first:
                        grace = time.time() + PLAN_WAIT
                        if found:
                            found(got)
            elif p.poll() is not None:
                break
        if got:
            return got
        txt = '\n'.join(x.rstrip() for x in scr.display if x.strip())
        log('没读到账号，屏幕开头：', repr(EMAIL_RE.sub(r'***@\1', txt)[:600]), '退出码', p.poll())
        if re.search(r'(?i)log ?in|sign ?in', txt):
            raise ValueError('Antigravity 还没登录')
        raise ValueError('没读到账号（agy 的开头显示可能改版了）')
    finally:
        kill_group(p)
        try:
            os.close(fd)
        except OSError:
            pass


def refresh_acct():
    """重读账号；读到邮箱（或读完、出错）就返回，套餐在后台接着等（READING 期间界面每 1.5 秒查一次）。"""
    ev = threading.Event()
    with LOCK:
        if READING['on']:
            ev = READING.get('ev') or ev
            busy = True
        else:
            READING.update(on=True, ev=ev)
            busy = False
    if busy:
        ev.wait(READ_TIMEOUT + 2)
        return

    def put(d):
        with LOCK:
            ACCT.update(d, at=time.time(), error='')
        ev.set()

    def run():
        try:
            put(read_account(put))
        except Exception as e:
            with LOCK:
                ACCT.update(email='', plan='', at=time.time(), error=str(e) if isinstance(e, ValueError) else '读取失败：' + repr(e))
            log('读账号失败', repr(e))
        finally:
            with LOCK:
                READING['on'] = False
            ev.set()
    threading.Thread(target=run, daemon=True).start()
    ev.wait(READ_TIMEOUT + 2)


def acct_view():
    with LOCK:
        a = {k: ACCT[k] for k in ('email', 'plan', 'version', 'at', 'error')}
        lg = {k: LOGIN[k] for k in ('state', 'url', 'prompt', 'started', 'ended', 'error', 'codeSent')}
        if LOGIN['secret']:  # 终端会回显贴进去的验证码，界面上不再显示它
            lg['prompt'] = lg['prompt'].replace(LOGIN['secret'], '***')
        a['reading'] = READING['on']
    return {'account': a, 'login': lg}


def installed():
    a = adapter()
    try:
        return bool(a and a.status().get('installed'))
    except Exception:
        return False


def api_agy_account(b):
    """{} 读缓存（过期或没读过时在后台读，界面看 reading 等结果）；{refresh: true} 强制重读，读完再返回。"""
    if not installed():
        return {'installed': False}
    stale = not ACCT['at'] or time.time() - ACCT['at'] > ACCT_TTL
    if b.get('refresh'):
        if LOGIN['state'] != 'running':
            refresh_acct()
    elif stale and LOGIN['state'] != 'running' and not READING['on']:
        threading.Thread(target=refresh_acct, daemon=True).start()
        time.sleep(0.05)
    return dict(acct_view(), installed=True)


def busy_reason():
    a = adapter()
    if not a:
        return ''
    cs = a.convs()
    if any(c.busy or c.queue or c.attention() for c in cs):
        return '有 Antigravity 对话正在回复、排队或等你确认，等它结束再切换账号'
    if a.rpc and a.kids_running(cs):
        return 'Antigravity 的子代理还在运行，等它们结束再切换账号'
    return ''


def stop_agy(why):
    a = adapter()
    if a and a.rpc:
        a.stop_proc(why)


def run_login(p, fd):
    buf = ''
    t0 = time.time()
    try:
        while True:
            if time.time() - t0 > LOGIN_TIMEOUT:
                kill_group(p)
                with LOCK:
                    LOGIN.update(state='failed', error='等了太久还没完成登录，已取消')
                return
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b''
                if data:
                    buf = (buf + ANSI_RE.sub('', data.decode('utf-8', 'replace')))[-8000:]
                    m = URL_RE.findall(buf)
                    lines = [x.strip() for x in buf.replace('\r', '\n').splitlines() if x.strip()]
                    with LOCK:
                        LOGIN['tail'] = buf[-2000:]
                        LOGIN['prompt'] = lines[-1][:300] if lines else ''
                        if m and not LOGIN['url']:
                            LOGIN['url'] = m[0]
                    continue
            if p.poll() is not None:
                break
        code = p.wait()
        with LOCK:
            cancelled = LOGIN['state'] == 'cancelled'
        if cancelled:
            return
        if code != 0:
            lines = [x.strip() for x in buf.splitlines() if x.strip()]
            with LOCK:
                LOGIN.update(state='failed', error=f'登录没有完成（退出码 {code}）' + ('：' + lines[-1][:200] if lines else ''))
            return
        stop_agy('relogin')  # 登录期间要是有人新开了 Antigravity 对话，进程拿的还是旧令牌
        a = adapter()
        if a:
            a.st_cache = None
        with LOCK:
            old = ACCT['email']
        refresh_acct()
        with LOCK:
            LOGIN.update(state='done', error='')
            new = ACCT['email']
        txt = ('已切换到 ' + new) if new and new != old else ('已重新登录 ' + new if new else '已登录 Antigravity')
        NS['BUS'].emit({'type': 'toast', 'text': txt})
        log('登录完成', '换了账号' if new != old else '账号没变')
    except Exception as e:
        log('登录出错', repr(e))
        with LOCK:
            LOGIN.update(state='failed', error='登录出错：' + repr(e))
        kill_group(p)
    finally:
        with LOCK:
            if LOGIN['secret']:  # 回显的验证码可能落在失败提示（最后一行输出）里
                LOGIN['error'] = LOGIN['error'].replace(LOGIN['secret'], '***')
            LOGIN.update(ended=time.time(), proc=None, fd=None, secret='')
        try:
            os.close(fd)
        except OSError:
            pass


def api_agy_login(b):
    """{action: start|code|cancel|status}。start：检查没有在用的 Antigravity 对话，停掉 agy 进程，起登录；之后界面按 status 轮询。
    code：{code} 把浏览器页面给的验证码写进登录进程（agy 登录后要求在命令行输入它）。"""
    act = b.get('action') or 'status'
    if act == 'start':
        if not installed():
            raise ValueError('没有找到 agy 命令')
        with LOCK:
            if LOGIN['state'] == 'running':
                return acct_view()
        why = busy_reason()
        if why:
            raise ValueError(why)
        stop_agy('relogin')
        p, fd = spawn_pty(login_cmd(), NS.get('HOME') or os.path.expanduser('~'))
        with LOCK:
            LOGIN.update(state='running', url='', tail='', prompt='', started=time.time(), ended=0, error='', proc=p, fd=fd,
                         secret='', codeSent=0)
        threading.Thread(target=run_login, args=(p, fd), daemon=True).start()
        log('开始登录', p.pid)
    elif act == 'code':  # agy 登录要把浏览器给的验证码贴回命令行：写进登录进程的终端，回车
        code = str(b.get('code') or '').strip()
        if not CODE_RE.match(code):
            raise ValueError('验证码格式不对：从浏览器页面完整复制那一串（不含空格）')
        with LOCK:
            fd = LOGIN['fd']
            if LOGIN['state'] != 'running' or fd is None:
                raise ValueError('登录已经结束了，重新点“切换账号”')
            os.write(fd, code.encode() + b'\r')
            LOGIN.update(secret=code, codeSent=time.time())
        log('已提交验证码')
    elif act == 'cancel':
        with LOCK:
            p = LOGIN['proc']
            if LOGIN['state'] == 'running':
                LOGIN.update(state='cancelled', error='')
        kill_group(p)
    return acct_view()


def setup(ns, pv):
    global NS, PV
    NS, PV = ns, pv
    ns['API'].update({'agy-account': api_agy_account, 'agy-login': api_agy_login})
