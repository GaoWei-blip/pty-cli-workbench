"""第十七轮 U：三家额度快照（Claude、Codex、Antigravity）、定时读取、预警。

窗口归一化、匀速线和节奏按 T3 Code 移植（MIT，Copyright (c) 2026 T3 Tools Inc.）：
- 移植自 T3 Code packages/provider-core/src/server/usageLimits.ts：clamp_percent（clampPercent）、窗口排序（sortWindows／WINDOW_KIND_ORDER）、
  失败时保留上次的窗口（resolveUsageLimitsAfterProbe）；
- 移植自 T3 Code packages/shared/src/usageLimits.ts：elapsed_share（elapsedShare）、pace_of（paceOf／paceOfShares，±5 个点）、
  agy 窗口显示顺序（displayLimitWindows：Gemini 组在前）；
- 移植自 T3 Code apps/server/src/provider/codexUsageLimits.ts：codex_windows（codexRateLimitsToWindows／codexRateLimitsToLimits）、
  codex_reset_credits（codexResetCreditsToContract）；
- 移植自 T3 Code apps/server/src/provider/antigravityUsageLimits.ts：agy_windows（summaryWindows／summaryResetTime／quotaWindow）；
- 移植自 T3 Code apps/server/src/provider/claudeUsageLimits.ts：Claude 窗口的 id 和种类（five_hour／seven_day／按模型的 seven_day_<名>）。

偏离 T3 的地方（理由只有三类，见 NOTES-U）：
- Claude：T3 经 Agent SDK 的 get_usage 和 rate_limit_event 取额度；工作台只读状态栏脚本写的 ~/.claude/.crs-quota.json（G2／G2a，
  不为拿数据启动 claude，不用 SDK、-p、/api/oauth/usage；也是第十四轮已有链路）。
- Antigravity：T3 用 OAuth 令牌调 Google 内部接口 v1internal:retrieveUserQuotaSummary（要读钥匙串）；工作台改用命令行
  `agy usage --output-format json`（不采用逆向接口）。返回的 groups/buckets 结构与 T3 解析的 Summary 一致（蛇形命名），
  解析逻辑照 summaryWindows。
- Codex：T3 在提供方健康检查里顺带读；工作台复用第十六轮 P 的提供方进程（prov_codex.CodexAdapter.read_quota，写 data/quota-codex.json），
  进程不在时临时起一个 `codex app-server` 只做 initialize＋config/read＋account/rateLimits/read（已有链路＋PLAN U3）。
- 窗口文字用中文（工作台界面是中文）；对外结构按 PLAN X1（kind 用 5h/week/month/model/other，节奏用 fast/ok/slow）。

对外接口（PLAN X1，M 线会 import）：
  snapshot(max_age=None) -> {"providers": [P…]}
  get(pid, max_age=None) -> P
  tightest(pid) -> {"usedPercent", "label", "resetsAt"} | None
P = {id, label, ok, ts(毫秒), stale, src, plan?, windows:[W…], credits?, resetCredits?, unavailable?:{reason,text}, viaProxy?, lastGood?, checking?}
W = {id, label, kind, group?, usedPercent, windowMins?, resetsAt(毫秒)?, elapsed?, pace?}
max_age 秒：传了且这家的快照比它旧，就当场刷新一次（最多等 20 秒，超时先返回已有的，刷新在后台继续）。

【红线】Codex 额度只读：只调 account/rateLimits/read；“消耗重置券”的方法（account/rateLimitResetCredit 下的 consume）绝不调用。
"""
import json
import os
import shutil
import signal
import subprocess
import threading
import time

NS = {}
PIDS = ('claude', 'codex', 'agy')
LABEL = {'claude': 'Claude', 'codex': 'Codex', 'agy': 'Antigravity'}
STALE_MS = 15 * 60 * 1000          # U2：超过 15 分钟没更新标“可能已过时”
EVERY = {'codex': 600, 'agy': 900, 'claude': 600}  # U3：Codex 每 10 分钟、agy 每 15 分钟；11-29 Claude 中转额度每 10 分钟（开关关着时直接返回）
OPEN_THROTTLE = 60                  # 打开页面时的“立即读”：同一家 60 秒内不重复
WAIT_MAX = 20                       # X1：max_age 当场刷新最多等 20 秒
AGY_TIMEOUT = float(os.environ.get('CWB_QUOTA_AGY_TIMEOUT') or 30)   # T3 antigravityUsageLimits：30 秒
CODEX_TIMEOUT = float(os.environ.get('CWB_QUOTA_CODEX_TIMEOUT') or 20)
TICK = float(os.environ.get('CWB_QUOTA_TICK') or 30)
ALERT_USED = 80                     # U9：已用 ≥80%
ALERT_FAST_LEFT = 30                # U9：节奏偏快且剩余不到 30%
KEEP_ACTIVE = []                    # 协作线（M）可以登记一个返回 True/False 的函数：协作开着时没有窗口也定时读

SESSION_MINS, WEEK_MINS, MONTH_MINS = 5 * 60, 7 * 24 * 60, 30 * 24 * 60
KIND_ORDER = {'5h': 0, 'week': 1, 'month': 2, 'model': 3, 'other': 4}   # T3 WINDOW_KIND_ORDER（session、weekly、monthly、other）
T3_KIND = {'session': '5h', 'weekly': 'week', 'monthly': 'month', 'other': 'other'}
KIND_LABEL = {'5h': '5 小时', 'week': '每周', 'month': '每月'}

_lock = threading.RLock()
_state = {}        # pid -> 最近一次的 P（不含按当前时间算的 elapsed/pace）
_busy = {}         # pid -> threading.Event（正在刷新；完成时 set）
_last_try = {}     # pid -> 最近一次开始刷新的时间（秒）
_codex_raw = {}    # {'ts': 毫秒, 'raw': account/rateLimits/read 的原始结果}：临时进程读到的
_codex_bal = {}    # 11-29：第三方服务余额 {'ts', 'host', 'remaining', 'unit', 'active'} 或 {'ts', 'host', 'error'}
_sig = {}          # pid -> 上次推送的指纹
_started = [False]


def log(*a):
    try:
        NS['log']('[额度]', *a)
    except Exception:
        pass


def now_ms():
    return int(time.time() * 1000)


def data_dir():
    try:
        import providers as PV
        return PV.DATA_DIR
    except Exception:
        return os.environ.get('CWB_DATA_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')


def run_dir():
    return NS.get('RUN_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '.run')


def home():
    return NS.get('HOME') or os.path.expanduser('~')


def read_json(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def write_json(p, doc):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, p)
    except Exception as e:
        log('写文件失败', p, repr(e))


# ---------------------------------------------------------------- T3：通用（provider-core usageLimits.ts、shared usageLimits.ts）
def clamp_percent(v):
    """T3 clampPercent。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return 0.0
    if v != v or v in (float('inf'), float('-inf')):
        return 0.0
    return max(0.0, min(100.0, v))


def sort_windows(ws):
    """T3 sortWindows：按种类（5 小时、每周、每月、其他），同种按 id。"""
    return sorted(ws, key=lambda w: (KIND_ORDER.get(w.get('kind'), 9), str(w.get('id'))))


def elapsed_share(w, now=None):
    """T3 elapsedShare：窗口已过去的比例；没有重置时间或窗口长度返回 None。"""
    r, mins = w.get('resetsAt'), w.get('windowMins')
    if not r or not mins:
        return None
    length = mins * 60000
    if length <= 0:
        return None
    now = now_ms() if now is None else now
    return max(0.0, min(1.0, (length - (r - now)) / length))


def pace_of(w, now=None):
    """T3 paceOf／paceOfShares：已用％比时间进度高出 5 个点以上偏快，低 5 个点以上偏慢（ahead/on/under → fast/ok/slow）。"""
    el = elapsed_share(w, now)
    if el is None:
        return None
    gap = float(w.get('usedPercent') or 0) - el * 100
    return 'fast' if gap > 5 else 'slow' if gap < -5 else 'ok'


def with_pace(p, now=None):
    """给窗口补上按当前时间算的 elapsed、pace（不改缓存里的原件）。"""
    now = now_ms() if now is None else now
    out = dict(p)

    def deco(ws):
        res = []
        for w in ws or []:
            w = dict(w)
            el = elapsed_share(w, now)
            if el is not None:
                w['elapsed'] = round(el, 4)
                w['pace'] = pace_of(w, now)
            res.append(w)
        return res
    out['windows'] = deco(p.get('windows'))
    if p.get('lastGood'):
        out['lastGood'] = dict(p['lastGood'], windows=deco(p['lastGood'].get('windows')))
    ts = p.get('ts') or 0
    good_ts = ts if p.get('ok') else (p.get('lastGood') or {}).get('ts') or 0
    out['stale'] = bool(good_ts) and now - good_ts > STALE_MS
    return out


def empty_p(pid, src):
    return {'id': pid, 'label': LABEL[pid], 'ok': False, 'ts': 0, 'stale': False, 'src': src, 'windows': []}


def keep_last_good(p, prev):
    """T3 resolveUsageLimitsAfterProbe：这次没读到，保留上次读到的窗口（放在 lastGood，界面显示它和“x 分钟前”）。"""
    if p.get('ok'):
        p['lastGood'] = {'ts': p['ts'], 'windows': p['windows']}
    elif prev:
        lg = prev.get('lastGood') or ({'ts': prev.get('ts'), 'windows': prev.get('windows')} if prev.get('ok') else None)
        if lg and lg.get('windows'):
            p['lastGood'] = lg
    return p


# ---------------------------------------------------------------- Claude：~/.claude/.crs-quota.json（claudeUsageLimits.ts 的窗口 id）
def claude_file():
    return os.path.join(home(), '.claude', '.crs-quota.json')


def claude_windows(d):
    """crs 文件 {ts, w:[{lbl, u 已用%, r 重置时间（秒）, t 窗口秒数}], err?} → 窗口。
    5h → five_hour（T3 Session），7d → seven_day（T3 Weekly），其余（如 Fable）→ 按模型的每周额度 seven_day_<名>（T3 scopedWindow）。"""
    ws = []
    for w in d.get('w') or []:
        if not isinstance(w, dict) or not isinstance(w.get('u'), (int, float)):
            continue
        lbl = str(w.get('lbl') or '').strip()
        r, t = w.get('r'), w.get('t')
        mins = int(t // 60) if isinstance(t, (int, float)) and t > 0 else None
        if lbl == '5h':
            win = {'id': 'five_hour', 'kind': '5h', 'label': KIND_LABEL['5h'], 'windowMins': mins or SESSION_MINS}
        elif lbl == '7d':
            win = {'id': 'seven_day', 'kind': 'week', 'label': KIND_LABEL['week'], 'windowMins': mins or WEEK_MINS}
        elif lbl:
            tok = ''.join(ch if ch.isalnum() else '_' for ch in lbl.lower()).strip('_')
            win = {'id': 'seven_day_' + tok, 'kind': 'model', 'group': lbl, 'label': f'每周 · {lbl}', 'windowMins': mins or WEEK_MINS}
        else:
            continue
        win['usedPercent'] = clamp_percent(w['u'])
        if isinstance(r, (int, float)) and r > 0:
            win['resetsAt'] = int(r * 1000)
        ws.append(win)
    return sort_windows(ws)


def read_claude():
    p = _read_claude()
    rl = claude_relay_out()
    if rl:
        p['relay'] = rl  # 11-29：界面据此显示“由工作台查询中转额度”的开关
    return p


def _read_claude():
    prev = _state.get('claude')
    p = empty_p('claude', 'file')
    d = read_json(claude_file())
    if d is None:
        if os.path.exists(claude_file()):
            p['unavailable'] = {'reason': 'probeFailed', 'text': '额度文件读不出来'}
        else:
            p['unavailable'] = {'reason': 'none', 'text': '没有额度数据（状态栏脚本没运行）'}
        return keep_last_good(p, prev)
    ts = d.get('ts') if isinstance(d.get('ts'), (int, float)) else 0
    p['ts'] = int(ts * 1000) if ts else 0
    ws = claude_windows(d)
    if d.get('err'):
        p['unavailable'] = {'reason': 'probeFailed', 'text': '网关查询失败'}
        log('Claude 额度：状态栏脚本报错', str(d.get('err'))[:120])
        if ws:
            p['lastGood'] = {'ts': p['ts'], 'windows': ws}
        return keep_last_good(p, prev)
    if not ws:
        p['unavailable'] = {'reason': 'probeFailed', 'text': '额度文件里没有窗口数据'}
        return keep_last_good(p, prev)
    p.update(ok=True, windows=ws)
    return keep_last_good(p, prev)


# ---------------------------------------------------------------- 11-29：Claude 走中转（CRS）时由工作台自己查额度
# 中转方的状态栏脚本 ~/.claude/crs-statusline.sh 查完会写 ~/.claude/.crs-quota.json（上面 read_claude 读的就是它），
# 但脚本只认旧格式的 Key（cr_ + 64 位十六进制），新格式的 Key 一律不查。这里照脚本的两步查询：
#   POST {CRS_DATA}/get-key-id {apiKey} → viewToken；POST {CRS_DATA}/user-stats {viewToken, setupVersion} → claudeUsage
# 写同一个文件、同一个格式（工作台、VS Code 额度条都能读）。默认关闭（prefs.claudeRelayQuota）。
# 防封 IP：中转方 24 小时内 5 次“查不到的 Key”会自动封 IP。所以：查询地址取脚本里写死的 CRS_DATA，且要和
# ANTHROPIC_BASE_URL 同一个域名、Key 以 cr_ 开头才查；服务端明确说 Key 不可用后 24 小时内不再查；平时 10 分钟一次。
CLAUDE_EVERY = 600
RELAY_TIMEOUT = float(os.environ.get('CWB_QUOTA_RELAY_TIMEOUT') or 20)
KEYBAD_SECS = 86400


def relay_enabled():
    try:
        return bool((NS['load_prefs']() or {}).get('claudeRelayQuota'))
    except Exception:
        return False


def _domain(host):
    parts = (host or '').lower().strip('.').split('.')
    return '.'.join(parts[-2:]) if len(parts) >= 2 else ''


def claude_relay():
    """(查询地址, Key, 中转域名) 或 None。Key 只在这个模块里用，不写日志、不给界面。"""
    import re
    import urllib.parse
    st = read_json(os.path.join(home(), '.claude', 'settings.json')) or {}
    env = st.get('env') if isinstance(st.get('env'), dict) else {}
    base, key = str(env.get('ANTHROPIC_BASE_URL') or ''), env.get('ANTHROPIC_AUTH_TOKEN')
    if not base or not isinstance(key, str) or not key.startswith('cr_'):
        return None
    try:
        with open(os.path.join(home(), '.claude', 'crs-statusline.sh'), encoding='utf-8', errors='replace') as f:
            src = f.read(200_000)
    except OSError:
        return None
    m = re.search(r"^CRS_DATA=['\"]?(https://[^'\"\s]+)", src, re.M)
    if not m:
        return None
    data = m.group(1).rstrip('/')
    bh, dh = urllib.parse.urlparse(base).hostname, urllib.parse.urlparse(data).hostname
    if not _domain(bh) or _domain(bh) != _domain(dh):
        return None
    ver = re.search(r"^CRS_SETUP_VER=['\"]?([^'\"\s]*)", src, re.M)
    return data, key.strip(), _domain(dh), (ver.group(1) if ver else '')


def _keysum(key):
    import hashlib
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def keybad_path():
    return os.path.join(data_dir(), 'claude-relay.keybad')


def _post(url, doc):
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(doc).encode(), method='POST',
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                                          'User-Agent': 'claude-workbench-quota/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=RELAY_TIMEOUT, context=tls_context()) as r:
            return r.read(2_000_000).decode('utf-8', 'replace')
    except Exception as e:
        body = ''
        try:
            body = e.read(200_000).decode('utf-8', 'replace') if hasattr(e, 'read') else ''
        except Exception:
            pass
        if body:  # 4xx 的正文里可能就是 key_not_found 之类，交给调用方判断
            return body
        raise


def _walk(x, key, out):
    """按文档顺序找出所有名为 key 的字典值。"""
    if isinstance(x, dict):
        for k, v in x.items():
            if k == key and isinstance(v, dict):
                out.append(v)
            _walk(v, key, out)
    elif isinstance(x, list):
        for v in x:
            _walk(v, key, out)
    return out


def _first(x, key):
    if isinstance(x, dict):
        if key in x and not isinstance(x[key], (dict, list)):
            return x[key]
        for v in x.values():
            r = _first(v, key)
            if r is not None:
                return r
    elif isinstance(x, list):
        for v in x:
            r = _first(v, key)
            if r is not None:
                return r
    return None


def _iso_epoch(s):
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp())
    except Exception:
        return None


def relay_windows(doc):
    """user-stats 的返回 → crs 文件的 w：取最后一个 claudeUsage（服务端把在用的号放在最后，和脚本一致）。"""
    us = _walk(doc, 'claudeUsage', [])
    if not us:
        return []
    u, out = us[-1], []
    for k, lbl, hours in (('fiveHour', '5h', 5), ('sevenDay', '7d', 168), ('sevenDayOpus', None, 168)):
        b = u.get(k)
        if not isinstance(b, dict) or not isinstance(b.get('utilization'), (int, float)):
            continue
        out.append({'lbl': lbl or str(b.get('modelName') or 'Opus'), 'u': b['utilization'],
                    'r': _iso_epoch(b.get('resetsAt')), 't': hours * 3600})
    return out


def write_claude_file(doc):
    p = claude_file()
    tmp = p + f'.tmp.{os.getpid()}'
    try:
        old = os.umask(0o077)
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(doc, f, ensure_ascii=False)
        finally:
            os.umask(old)
        os.replace(tmp, p)
    except Exception as e:
        log('Claude 额度：写文件失败', repr(e))


def refresh_claude_relay():
    if not relay_enabled():
        return
    cr = claude_relay()
    if not cr:
        return
    data, key, dom, ver = cr
    ks, bad = _keysum(key), read_json(keybad_path()) or {}
    if bad.get('k') == ks and time.time() - float(bad.get('ts') or 0) < KEYBAD_SECS:
        return  # 服务端说过这把 Key 不可用：24 小时内不再试（防自动封 IP）
    now = int(time.time())

    def key_bad(text, remember):
        if remember:
            try:
                os.makedirs(data_dir(), exist_ok=True)
                write_json(keybad_path(), {'ts': time.time(), 'k': ks})
            except Exception:
                pass
        write_claude_file({'ts': now, 'w': [], 'err': text})
        log('Claude 额度：', text, dom)
    try:
        resp = _post(data + '/get-key-id', {'apiKey': key})
    except Exception as e:
        log('Claude 额度：查询失败', dom, type(e).__name__)
        return
    try:
        rd = json.loads(resp)
    except ValueError:
        rd = None
    vt = _first(rd, 'viewToken') if rd is not None else None
    if not vt:
        if '"key_not_found"' in resp or '"invalid_request_error"' in resp:
            key_bad('Key 不可用', True)
        return
    try:
        body = _post(data + '/user-stats', {'viewToken': vt, 'setupVersion': ver})
        doc = json.loads(body)
    except Exception as e:
        log('Claude 额度：查询失败', dom, type(e).__name__)
        return
    if '"key_disabled"' in body:
        return key_bad('Key 已停用', False)
    if '"key_not_found"' in body:
        return key_bad('Key 不可用', True)
    if _first(doc, 'expired') is True:
        return key_bad('Key 已到期', False)
    ws = relay_windows(doc)
    if ws:
        write_claude_file({'ts': now, 'w': ws})
    else:
        log('Claude 额度：返回里没有额度窗口', dom)


def claude_relay_out():
    """给界面：能不能由工作台查（中转域名），开没开。"""
    try:
        cr = claude_relay()
    except Exception:
        cr = None
    return {'host': cr[2], 'on': relay_enabled()} if cr else None


def relay_pref_changed():
    def run():
        try:
            refresh_claude_relay()
        except Exception as e:
            log('Claude 额度：出错', repr(e))
        _load('claude')
        push(force=True)
    threading.Thread(target=run, daemon=True, name='quota-claude-relay').start()


# ---------------------------------------------------------------- Codex（codexUsageLimits.ts）
def _iso_s(v):
    return int(v * 1000) if isinstance(v, (int, float)) and v > 0 else None


def _kind_for_duration(mins):
    """T3 kindForDuration。"""
    if mins >= MONTH_MINS:
        return 'month'
    if mins >= WEEK_MINS:
        return 'week'
    return '5h'


def codex_windows(snapshot):
    """T3 codexRateLimitsToWindows：primary/secondary 是位置；没有 windowDurationMins 时，付费计划按 5 小时／每周，Free/Go 按每月。
    按模型的额度（limitId 不是 codex）不进主窗口。"""
    snapshot = snapshot or {}
    if snapshot.get('limitId') and snapshot.get('limitId') != 'codex':
        return []
    monthly = snapshot.get('planType') in ('free', 'go')
    ws = []
    for wid, w, fallback in (('primary', snapshot.get('primary'), MONTH_MINS if monthly else SESSION_MINS),
                             ('secondary', snapshot.get('secondary'), WEEK_MINS)):
        if not isinstance(w, dict) or not isinstance(w.get('usedPercent'), (int, float)):
            continue
        mins = w.get('windowDurationMins') if isinstance(w.get('windowDurationMins'), (int, float)) else fallback
        kind = _kind_for_duration(mins)
        win = {'id': wid, 'kind': kind, 'label': KIND_LABEL[kind], 'usedPercent': clamp_percent(w['usedPercent']), 'windowMins': int(mins)}
        r = _iso_s(w.get('resetsAt'))
        if r:
            win['resetsAt'] = r
        ws.append(win)
    il = snapshot.get('individualLimit')
    if isinstance(il, dict) and isinstance(il.get('remainingPercent'), (int, float)):
        win = {'id': 'individual', 'kind': 'month', 'label': '每月额度上限', 'usedPercent': clamp_percent(100 - il['remainingPercent'])}
        r = _iso_s(il.get('resetsAt'))
        if r:
            win['resetsAt'] = r
        ws.append(win)
    return ws


def codex_reset_credits(summary):
    """T3 codexResetCreditsToContract：只显示张数和最近的过期时间（绝不兑换）。"""
    if not isinstance(summary, dict):
        return None
    exp = [c.get('expiresAt') for c in summary.get('credits') or [] if isinstance(c, dict) and c.get('status') == 'available'
           and isinstance(c.get('expiresAt'), (int, float))]
    out = {'availableCount': max(0, int(summary.get('availableCount') or 0))}
    if exp:
        out['nextExpiresAt'] = int(min(exp) * 1000)
    return out


def codex_from_raw(res):
    """T3 codexRateLimitsToLimits：优先 rateLimitsByLimitId.codex，其次 rateLimits。"""
    snap = (res.get('rateLimitsByLimitId') or {}).get('codex') or res.get('rateLimits') or {}
    return sort_windows(codex_windows(snap)), snap


def codex_from_doc_windows(ws):
    """没有原始结果时（比如刚启动），用 P 线写的 data/quota-codex.json 里已转换的窗口；按模型的（kind=model）不进主窗口，和 T3 一致。"""
    out = []
    for w in ws or []:
        if not isinstance(w, dict) or w.get('kind') == 'model' or not isinstance(w.get('usedPercent'), (int, float)):
            continue
        w = dict(w)
        if w.get('kind') in KIND_LABEL:
            w['label'] = KIND_LABEL[w['kind']]
        w['usedPercent'] = clamp_percent(w['usedPercent'])
        out.append(w)
    return sort_windows(out)


def codex_adapter():
    try:
        import providers as PV
        return PV.ADAPTERS.get('codex')
    except Exception:
        return None


def codex_file():
    return os.path.join(data_dir(), 'quota-codex.json')


def read_codex():
    p = _read_codex()
    try:
        cp = codex_custom_provider()
    except Exception:
        cp = None
    if cp:
        import urllib.parse
        p['thirdParty'] = urllib.parse.urlparse(cp[0]).hostname or ''  # 11-29：用第三方服务（只给域名，令牌不出这个模块）
    bal = codex_balance_out()
    if bal:
        ws = bal.pop('windows', None)
        p['balance'] = bal  # 11-29：第三方服务余额（界面在“没有额度窗口”时显示它）
        if ws and not p.get('ok'):  # 中转套餐有上限：当成 Codex 的额度窗口（参与最紧额度、用量预警）
            p.update(ok=True, windows=ws, ts=bal.get('ts') or p.get('ts'), src='relay')
            p.pop('unavailable', None)
            if bal.get('plan'):
                p['plan'] = bal['plan']
    return p


def balance_pref_changed():
    """设置里开关余额查询后：只查一次余额（不跑整套 Codex 刷新），重组 Codex 的 P 并推送。"""
    def run():
        try:
            refresh_codex_balance()
        except Exception as e:
            log('Codex 余额：出错', repr(e))
        _load('codex')
        push(force=True)
    threading.Thread(target=run, daemon=True, name='quota-codex-balance').start()


def _read_codex():
    """组装 Codex 的 P：状态以 data/quota-codex.json 为准（P 线和这里都往里写）；窗口用 T3 的规则从原始结果重算。"""
    prev = _state.get('codex')
    p = empty_p('codex', 'protocol')
    a = codex_adapter()
    try:
        st = a.status() if a else {'installed': False}
    except Exception:
        st = {'installed': True}
    doc = read_json(codex_file()) or {}
    if not st.get('installed') and not doc:
        p['unavailable'] = {'reason': 'none', 'text': '没有安装 Codex'}
        return p
    ts = int(doc.get('ts') or 0)
    p['ts'] = ts
    raw = None
    if _codex_raw.get('ts') == ts and _codex_raw.get('raw'):
        raw = _codex_raw['raw']
    elif a is not None and getattr(a, 'quota_raw', None) and isinstance(getattr(a, 'quota', None), dict) and a.quota.get('ts') == ts:
        raw = a.quota_raw
    if raw:
        ws, snap = codex_from_raw(raw)
        if snap.get('planType'):
            p['plan'] = snap['planType']
        if isinstance(snap.get('credits'), dict):
            p['credits'] = snap['credits']
        rc = codex_reset_credits(raw.get('rateLimitResetCredits'))
    else:
        ws = codex_from_doc_windows(doc.get('windows'))
        if doc.get('plan'):
            p['plan'] = doc['plan']
        if isinstance(doc.get('credits'), dict):
            p['credits'] = doc['credits']
        rc = codex_reset_credits(doc.get('resetCredits'))
    if rc:
        p['resetCredits'] = rc
    if doc.get('viaProxy'):
        p['viaProxy'] = True
    un = doc.get('unavailable')
    if isinstance(un, dict):
        reason = un.get('reason')
        if reason == 'notLoggedIn':  # -32600：API key 或没用 ChatGPT 登录（T3 记 unsupported）
            p['unavailable'] = {'reason': 'unsupported', 'text': '这种登录方式没有额度'}
        elif reason == 'signedOut':
            p['unavailable'] = {'reason': 'none', 'text': 'Codex 还没登录'}
        else:
            p['unavailable'] = {'reason': 'probeFailed', 'text': '这次没读到 Codex 额度'}
        lg = doc.get('lastGood') or {}
        if lg.get('windows'):
            p['lastGood'] = {'ts': int(lg.get('ts') or 0), 'windows': codex_from_doc_windows(lg.get('windows'))}
        return keep_last_good(p, prev)
    if not doc:
        p['unavailable'] = {'reason': 'none', 'text': '还没读过 Codex 额度'}
        return keep_last_good(p, prev)
    if not ws:
        p['unavailable'] = {'reason': 'probeFailed', 'text': 'Codex 没有返回额度窗口'}
        return keep_last_good(p, prev)
    p.update(ok=True, windows=ws)
    return keep_last_good(p, prev)


# ---------------------------------------------------------------- 11-29：Codex 用第三方服务时查余额（设置里打开 codexBalance 才查）
# Codex 用自定义 model_provider（API Key，不是 ChatGPT 登录）时，account/rateLimits/read 读不到额度窗口（-32600）。
# 很多中转平台提供 GET {base_url}/v1/usage（CC Switch 的用量查询脚本也用它），返回剩余余额。
# 这要读 Codex 配置里的令牌并发请求，和“工作台不碰凭证”的默认做法不同，所以默认关闭；只请求 Codex 配置里的那个 base_url。
BAL_TIMEOUT = float(os.environ.get('CWB_QUOTA_BAL_TIMEOUT') or 10)


def balance_enabled():
    try:
        return bool((NS['load_prefs']() or {}).get('codexBalance'))
    except Exception:
        return False


def codex_custom_provider(codex_home=None):
    """读 Codex 配置：自定义 provider（不是 openai）且是 https 时返回 (base_url, 令牌)，否则 None。
    令牌：experimental_bearer_token，或 env_key 指的环境变量（取登录 shell 的环境）。令牌不写日志、不返回给界面。"""
    try:
        import tomllib
    except ImportError:
        return None
    ch = codex_home or os.environ.get('CODEX_HOME') or os.path.join(home(), '.codex')  # 用量统计传它自己扫的目录
    try:
        with open(os.path.join(ch, 'config.toml'), 'rb') as f:
            cfg = tomllib.load(f)
    except Exception:
        return None
    pid = str(cfg.get('model_provider') or '')
    prov = (cfg.get('model_providers') or {}).get(pid) if pid and pid != 'openai' else None
    if not isinstance(prov, dict):
        return None
    base = str(prov.get('base_url') or '').strip().rstrip('/')
    if not base.startswith('https://'):
        return None
    tok = prov.get('experimental_bearer_token')
    if not tok and prov.get('env_key'):
        env = NS.get('LOGIN_ENV') or {}
        tok = env.get(str(prov['env_key'])) or os.environ.get(str(prov['env_key']))
    if not isinstance(tok, str) or not tok.strip():
        return None
    return base, tok.strip()


def parse_balance(d):
    """和 CC Switch 的用量查询脚本同一取法：remaining ?? quota.remaining ?? balance；unit 默认 USD；is_active 默认 True。"""
    if not isinstance(d, dict):
        return None
    q = d.get('quota') if isinstance(d.get('quota'), dict) else {}
    rem = d.get('remaining', q.get('remaining', d.get('balance')))
    try:
        rem = float(rem)
    except (TypeError, ValueError):
        return None
    unit = str(d.get('unit') or q.get('unit') or 'USD')
    act = d.get('is_active', d.get('isValid', True))
    out = {'remaining': rem, 'unit': unit[:12], 'active': act is not False}
    sub = d.get('subscription') if isinstance(d.get('subscription'), dict) else None
    if sub:
        out.update(relay_subscription(sub))
        if isinstance(d.get('planName'), str) and d['planName'].strip():
            out['plan'] = d['planName'].strip()[:40]
    return out


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def relay_subscription(sub):
    """11-29：中转套餐（sub2api 一类的 subscription）：{daily,weekly,monthly}_{limit,usage}_usd、weekly_window_start。
    有上限的周期出额度窗口（已用％、金额）；周窗口按 weekly_window_start + 7 天给重置时间，日、月没有周期起点就不给。
    各周期的已用金额（没上限也有）作为中转平台统计的实际花费。"""
    from datetime import datetime
    ws, spent = [], {}
    wk_start = None
    try:
        wk_start = int(datetime.fromisoformat(str(sub.get('weekly_window_start'))).timestamp() * 1000)
    except Exception:
        pass
    for key, kind, label, reset in (('daily', 'day', '每天', None), ('weekly', 'week', '每周', wk_start and wk_start + 7 * 86400_000),
                                    ('monthly', 'month', '每月', None)):
        used, lim = _num(sub.get(f'{key}_usage_usd')), _num(sub.get(f'{key}_limit_usd'))
        if used is not None:
            spent[kind] = round(used, 4)
        if lim and lim > 0 and used is not None:
            w = {'id': 'relay_' + key, 'kind': kind if kind != 'day' else 'other', 'label': label,
                 'usedPercent': clamp_percent(used / lim * 100), 'usedUsd': round(used, 2), 'limitUsd': round(lim, 2),
                 'windowMins': {'day': 1440, 'week': WEEK_MINS, 'month': MONTH_MINS}[kind]}
            if reset and reset > now_ms():
                w['resetsAt'] = reset
            ws.append(w)
    return {'windows': sort_windows(ws), 'relaySpent': spent} if ws or spent else {}


def tls_context():
    """带令牌的请求必须验证证书。独立安装的 Python（uv、python.org）在 macOS 上常常找不到系统根证书
    （cafile 为 None → CERTIFICATE_VERIFY_FAILED，curl 却能连）：依次用 certifi、/etc/ssl/cert.pem、Python 默认。"""
    import ssl
    for get in (lambda: __import__('certifi').where(), lambda: '/etc/ssl/cert.pem'):
        try:
            f = get()
            if f and os.path.exists(f):
                return ssl.create_default_context(cafile=f)
        except Exception:
            pass
    return ssl.create_default_context()


def refresh_codex_balance():
    if not balance_enabled():
        _codex_bal.clear()
        return
    cp = codex_custom_provider()
    if not cp:
        _codex_bal.clear()
        return
    base, tok = cp
    import urllib.parse
    import urllib.request
    host = urllib.parse.urlparse(base).hostname or ''
    url = (base[:-3] if base.endswith('/v1') else base) + '/v1/usage'
    out = {'ts': now_ms(), 'host': host}
    try:
        req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + tok, 'Accept': 'application/json',
                                                   'User-Agent': 'claude-workbench-quota/1.0'})
        with urllib.request.urlopen(req, timeout=BAL_TIMEOUT, context=tls_context()) as r:
            b = parse_balance(json.loads(r.read(200_000).decode('utf-8', 'replace')))
        if b:
            out.update(b)
            log_balance(out)
            rs = out.pop('relaySpent', None)
            out['spent'] = dict(rs, src='relay') if rs else balance_spent(host, out.get('unit'))
        else:
            out['error'] = '返回里没有余额字段'
    except Exception as e:
        code = getattr(e, 'code', None)
        reason = getattr(e, 'reason', None)
        out['error'] = f'HTTP {code}' if code else ('证书验证失败' if 'CERTIFICATE' in str(reason) else type(e).__name__)
        log('Codex 余额：查询失败', host, out['error'])
    _codex_bal.clear()
    _codex_bal.update(out)


# 11-29：按余额变化算实际扣费——每次查到余额记一行，相邻两次下降的部分算花掉的，上升当充值（不算）。只能从开始记录起算。
BAL_KEEP_DAYS = 40


def balance_log_path():
    return os.path.join(data_dir(), 'codex-balance.jsonl')


def log_balance(rec):
    """rec：{'ts', 'host', 'remaining', 'unit'}；换了服务或单位时，前后不连续，按段分开算（spent_since 里比较 host、unit）。"""
    p = balance_log_path()
    line = json.dumps({'ts': rec['ts'], 'host': rec.get('host'), 'remaining': rec['remaining'], 'unit': rec.get('unit')}) + '\n'
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        cut = now_ms() - BAL_KEEP_DAYS * 86400_000
        rows = read_balance_log()
        if rows and rows[0]['ts'] < cut:  # 有过期的才重写，平时只追加
            keep = [r for r in rows if r['ts'] >= cut]
            tmp = p + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                f.writelines(json.dumps(r) + '\n' for r in keep)
                f.write(line)
            os.replace(tmp, p)
        else:
            with open(p, 'a', encoding='utf-8') as f:
                f.write(line)
    except Exception as e:
        log('Codex 余额：记录失败', repr(e))


def read_balance_log():
    out = []
    try:
        with open(balance_log_path(), encoding='utf-8') as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    if isinstance(r.get('ts'), (int, float)) and isinstance(r.get('remaining'), (int, float)):
                        out.append(r)
                except ValueError:
                    pass
    except OSError:
        pass
    out.sort(key=lambda r: r['ts'])
    return out


def spent_since(rows, since_ms, host, unit):
    """since_ms 之后（含跨过 since_ms 的那一段）同一服务、同一单位的余额下降之和；上升（充值）不算。"""
    rows = [r for r in rows if r.get('host') == host and (r.get('unit') or 'USD') == (unit or 'USD')]
    total, prev = 0.0, None
    for r in rows:
        if prev is not None and r['ts'] > since_ms:
            d = prev['remaining'] - r['remaining']
            if d > 0:
                total += d
        prev = r
    return round(total, 4)


def balance_spent(host, unit):
    rows = read_balance_log()
    mine = [r for r in rows if r.get('host') == host and (r.get('unit') or 'USD') == (unit or 'USD')]
    if len(mine) < 2:
        return {'since': mine[0]['ts'] if mine else None}
    now = now_ms()
    return {'since': mine[0]['ts'], 'day': spent_since(rows, now - 86400_000, host, unit),
            'week': spent_since(rows, now - 7 * 86400_000, host, unit)}


def codex_balance_out():
    """给界面的余额（不含令牌）；设置关了或没查过返回 None。"""
    if not _codex_bal or not balance_enabled():
        return None
    return dict(_codex_bal)


def refresh_codex():
    """Codex 进程在：用它读（prov_codex.CodexAdapter.read_quota，写 data/quota-codex.json）；
    不在：临时起一个 codex app-server，只做 initialize＋config/read＋account/rateLimits/read，然后关掉。
    临时进程不登记到适配器（不算进 prov-busy 的进程和 restart_when_idle 的忙闲判断），单独进程组，结束时整组收掉。"""
    try:
        refresh_codex_balance()
    except Exception as e:
        log('Codex 余额：出错', repr(e))
    a = codex_adapter()
    if a is None:
        return
    try:
        if not a.status().get('installed'):
            return
    except Exception:
        pass
    r = getattr(a, 'rpc', None)
    if r is not None and r.alive():
        try:
            a.read_quota()
        except Exception as e:
            log('Codex 额度：用现有进程读失败', repr(e))
        return
    try:
        signed_out = not a.logged_in_files()
    except Exception:
        signed_out = False
    if signed_out:  # 没登录：不为查额度去起进程
        try:
            a.save_quota_doc({'v': 1, 'provider': 'codex', 'ts': now_ms(), 'src': 'protocol', 'windows': [],
                              'unavailable': {'reason': 'signedOut', 'text': 'Codex 还没登录'}})
        except Exception:
            pass
        return
    probe_codex_temp(a)


# 临时进程不需要 MCP 服务和插件（实测关掉后进程组里只剩 app-server 自己，读额度不受影响）；起不来就去掉这两项再试一次
TEMP_ARGS = ['-c', 'mcp_servers={}', '-c', 'features.plugins=false']


def probe_codex_temp(a, extra=True):
    import providers as PV
    argv = a.argv() + (TEMP_ARGS if extra else [])
    exe = argv[0]
    if not (os.path.isabs(exe) and os.path.exists(exe)) and not PV.which(exe):
        return
    logpath = os.path.join(run_dir(), f'quota-codex-{NS.get("PORT", 0)}.log')
    holder = {}

    def on_request(rid, method, params):
        rpc = holder.get('r')
        if rpc:
            rpc.respond(rid, error={'code': -32601, 'message': 'not supported'})
    try:
        rpc = PV.Rpc('codex-quota', argv, a.env(), home(), lambda m, p: None, on_request, lambda code: None, logpath)
    except OSError as e:
        log('Codex 额度：临时进程起不来', repr(e))
        return
    holder['r'] = rpc
    t0 = time.time()
    doc = None
    try:
        try:
            rpc.request('initialize', {'clientInfo': {'name': 'claude_workbench', 'title': 'Claude 工作台', 'version': '1.0'}}, CODEX_TIMEOUT)
        except PV.RpcError:
            if extra and not rpc.alive():
                rpc.close(1)
                log('Codex 额度：带精简参数起不来，改用原参数再试')
                return probe_codex_temp(a, extra=False)
            raise
        rpc.notify('initialized')
        provider = ''
        try:
            cfg = (rpc.request('config/read', {}, CODEX_TIMEOUT) or {}).get('config') or {}
            provider = str(cfg.get('model_provider') or '')
        except Exception:
            pass
        try:
            res = rpc.request('account/rateLimits/read', {}, CODEX_TIMEOUT) or {}
        except PV.RpcError as e:
            reason = 'notLoggedIn' if e.code == -32600 or 'authentication' in str(e.message).lower() else 'probeFailed'
            log('Codex 额度读不出来（临时进程）', e.code, str(e.message)[:200])
            doc = {'v': 1, 'provider': 'codex', 'ts': now_ms(), 'src': 'protocol', 'windows': [],
                   'unavailable': {'reason': reason, 'text': str(e.message)[:300]}}
        else:
            doc = a.quota_doc(res)
            doc.pop('viaProxy', None)
            if provider and provider != 'openai':
                doc['viaProxy'] = True  # 请求转给了别的提供方：账号额度和实际用量可能不符
            _codex_raw.update(ts=doc['ts'], raw=res)
    except Exception as e:
        log('Codex 额度：临时进程出错', repr(e))
        doc = {'v': 1, 'provider': 'codex', 'ts': now_ms(), 'src': 'protocol', 'windows': [],
               'unavailable': {'reason': 'probeFailed', 'text': str(e)[:300]}}
    finally:
        rpc.close(3)
    if doc is not None:
        try:
            a.save_quota_doc(doc)  # 现有对象的方法：保留 lastGood，写 data/quota-codex.json
        except Exception:
            write_json(codex_file(), doc)
    log('Codex 额度：临时进程读完', f'{time.time() - t0:.1f}s')


# ---------------------------------------------------------------- Antigravity（antigravityUsageLimits.ts 的 summaryWindows）
SUMMARY_WINDOW_MINS = {'5h': SESSION_MINS, 'weekly': WEEK_MINS}


def _iso_ms(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp() * 1000)
    except Exception:
        return None


def agy_windows(data, requested_at):
    """T3 summaryWindows：按 bucket id 归组（gemini-argon-/gemini-carbon- 用组名，gemini- → Gemini，3p- → Claude 与 GPT（共享）），
    窗口 weekly → 每周、5h → 5 小时；已用％＝(1−remaining_fraction)×100（T3 quotaWindow）；
    没动过的桶（剩余 1、没有说明、重置时间≈请求时刻＋整窗）不给重置时间（T3 summaryResetTime）。"""
    wins = {}
    groups = data.get('groups') if isinstance(data, dict) else None
    if not (isinstance(groups, list) and any(isinstance(g, dict) and g.get('buckets') for g in groups)):
        groups = [{'buckets': (data or {}).get('buckets') or []}]
    for g in groups:
        if not isinstance(g, dict):
            continue
        gname = str(g.get('name') or g.get('displayName') or '').strip()
        for b in g.get('buckets') or []:
            if not isinstance(b, dict) or b.get('disabled'):
                continue
            bid = str(b.get('id') or b.get('bucketId') or '').strip()
            if not bid:
                continue
            rf = b.get('remaining_fraction', b.get('remainingFraction'))
            if not isinstance(rf, (int, float)):
                continue
            if bid.startswith('gemini-argon-'):
                fam = gname or 'Gemini Argon'
            elif bid.startswith('gemini-carbon-'):
                fam = gname or 'Gemini Carbon'
            elif bid.startswith('gemini-'):
                fam = 'Gemini'
            elif bid.startswith('3p-'):
                fam = 'Claude 与 GPT（共享）'
            else:
                fam = gname or bid
            window = str(b.get('window') or '')
            weekly, session = window == 'weekly', window == '5h'
            mins = SUMMARY_WINDOW_MINS.get(window)
            reset = _iso_ms(b.get('reset_time', b.get('resetTime')))
            untouched = (rf == 1 and not b.get('description') and mins is not None and reset is not None
                         and abs(reset - requested_at - mins * 60000) <= 60000)
            kind = 'week' if weekly else '5h' if session else 'other'
            w = {'id': bid, 'kind': kind, 'group': fam,
                 'label': fam + ('· ' if fam.endswith('）') else ' · ') + ('每周' if weekly else '5 小时' if session else str(b.get('name') or b.get('displayName') or '额度').strip()),
                 'usedPercent': (1 - max(0.0, min(1.0, float(rf)))) * 100}
            if mins is not None:
                w['windowMins'] = mins
            if reset and not untouched:
                w['resetsAt'] = reset
            wins[bid] = w
    # T3 displayLimitWindows：Gemini 组在前，同组按去掉后缀的 id，再按种类
    import re as _re
    return sorted(wins.values(), key=lambda w: (not w['id'].startswith('gemini-'), _re.sub(r'-(5h|weekly|quota)$', '', w['id']),
                                                KIND_ORDER.get(w['kind'], 9)))


def agy_file():
    return os.path.join(data_dir(), 'quota-agy.json')


def agy_bin():
    if os.environ.get('CWB_AGY_BIN'):
        return os.environ['CWB_AGY_BIN']
    try:
        import providers as PV
        return PV.which('agy')
    except Exception:
        return shutil.which('agy') or ''


def read_agy():
    """从 data/quota-agy.json 读（结构就是 X1 的 P）；没有文件时看装没装。"""
    d = read_json(agy_file())
    if isinstance(d, dict) and d.get('id') == 'agy':
        p = {k: v for k, v in d.items() if k != 'v'}
        p['windows'] = sort_agy(p.get('windows') or [])
        return p
    p = empty_p('agy', 'cli')
    p['unavailable'] = ({'reason': 'none', 'text': '没有安装 Antigravity'} if not agy_bin()
                        else {'reason': 'none', 'text': '还没读过 Antigravity 额度'})
    return p


def sort_agy(ws):
    import re as _re
    return sorted(ws, key=lambda w: (not str(w.get('id')).startswith('gemini-'), _re.sub(r'-(5h|weekly|quota)$', '', str(w.get('id'))),
                                     KIND_ORDER.get(w.get('kind'), 9)))


def refresh_agy():
    """agy usage --output-format json：命令行默认数据目录（不带 --app-data-dir，不碰 antigravity-cwb），只读、不开回合、不耗额度。
    有超时（30 秒，T3 同值），单独进程组，超时整组结束。结果写 data/quota-agy.json。"""
    exe = agy_bin()
    prev = read_json(agy_file())
    prev = prev if isinstance(prev, dict) and prev.get('id') == 'agy' else None
    p = empty_p('agy', 'cli')
    p['ts'] = now_ms()
    if not exe:
        p['unavailable'] = {'reason': 'none', 'text': '没有安装 Antigravity'}
        write_json(agy_file(), dict(keep_last_good(p, prev), v=1))
        return
    cwd = os.path.join(run_dir(), 'quota-agy-cwd')
    os.makedirs(cwd, exist_ok=True)
    env = dict(NS.get('LOGIN_ENV') or os.environ)
    if not env.get('PATH'):
        env['PATH'] = os.environ.get('PATH', '/usr/bin:/bin')
    out, code, err = '', None, ''
    try:
        proc = subprocess.Popen([exe, 'usage', '--output-format', 'json'], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except OSError as e:
        p['unavailable'] = {'reason': 'probeFailed', 'text': 'Antigravity 命令运行不了'}
        log('agy 额度：起不来', repr(e))
        write_json(agy_file(), dict(keep_last_good(p, prev), v=1))
        return
    try:
        o, e = proc.communicate(timeout=AGY_TIMEOUT)
        out, err, code = o.decode('utf-8', 'replace'), e.decode('utf-8', 'replace'), proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        code = 'timeout'
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # 整组收掉，不留进程（组长已退出时组号可能空了，忽略）
        except OSError:
            pass
    if code == 'timeout':
        p['unavailable'] = {'reason': 'probeFailed', 'text': 'Antigravity 没有及时返回额度'}
        log('agy 额度：超时', AGY_TIMEOUT)
    elif code != 0:
        detail = (err + '\n' + out).lower()
        if 'not eligible for antigravity' in detail or 'verify your account' in detail:
            p['unavailable'] = {'reason': 'verificationRequired',
                                'text': '当前账号需要浏览器验证；在终端运行 agy usage 按提示验证后刷新，或切换账号'}
        elif 'not signed in' in detail or 'authentication required' in detail:
            p['unavailable'] = {'reason': 'signedOut', 'text': 'Antigravity 还没登录，请先登录后刷新额度'}
        else:
            p['unavailable'] = ({'reason': 'unsupported', 'text': '这种登录方式没有额度'} if code == 2
                                else {'reason': 'probeFailed', 'text': '这次没读到 Antigravity 额度'})
        # 错误输出可能带一次性的 Google 验证链接，不将其写入日志。
        log('agy 额度：退出码', code, p['unavailable']['reason'])
    else:
        try:
            d = json.loads(out.strip().splitlines()[-1] if out.strip() else '{}')
        except Exception:
            try:
                d = json.loads(out)
            except Exception:
                d = {}
        command = d.get('command') if isinstance(d, dict) else None
        data = command.get('data') if isinstance(command, dict) else d
        ws = agy_windows(data or {}, p['ts']) if isinstance(data, dict) else []
        if ws:
            p.update(ok=True, windows=ws)
        else:
            p['unavailable'] = {'reason': 'probeFailed', 'text': 'Antigravity 没有返回可用的额度信息'}
            log('agy 额度：没有窗口', out[:300])
    write_json(agy_file(), dict(keep_last_good(p, prev), v=1))


# ---------------------------------------------------------------- 刷新调度
READERS = {'claude': read_claude, 'codex': read_codex, 'agy': read_agy}
REFRESHERS = {'codex': refresh_codex, 'agy': refresh_agy, 'claude': refresh_claude_relay}


def _load(pid):
    try:
        p = READERS[pid]()
    except Exception as e:
        log('读额度出错', pid, repr(e))
        p = empty_p(pid, 'file')
        p['unavailable'] = {'reason': 'probeFailed', 'text': '读取出错'}
    with _lock:
        _state[pid] = p
        if pid in _busy and not _busy[pid].is_set():
            p = dict(p, checking=True)
    return p


def start_refresh(pid):
    """后台刷新一家（同一家同时只跑一个）；返回这次刷新的完成事件。"""
    if pid not in REFRESHERS:
        ev = threading.Event()
        ev.set()
        return ev
    with _lock:
        ev = _busy.get(pid)
        if ev is not None and not ev.is_set():
            return ev
        ev = _busy[pid] = threading.Event()
        _last_try[pid] = time.time()

    def run():
        try:
            REFRESHERS[pid]()
        except Exception as e:
            log('刷新额度出错', pid, repr(e))
        finally:
            ev.set()
            _load(pid)
            push()
    threading.Thread(target=run, daemon=True, name=f'quota-{pid}').start()
    return ev


def get(pid, max_age=None):
    """X1：一家的快照。max_age（秒）：快照比它旧就当场刷新一次，最多等 20 秒。"""
    if pid not in PIDS:
        raise ValueError('没有这个提供方')
    p = _load(pid)
    if max_age is not None and pid in REFRESHERS:
        ts = p.get('ts') or 0
        if now_ms() - ts > float(max_age) * 1000:
            ev = start_refresh(pid)
            ev.wait(WAIT_MAX)
            p = _load(pid)
    return with_pace(p)


def snapshot(max_age=None):
    """X1：三家的快照。max_age 时几家并行刷新，总共最多等 20 秒。"""
    if max_age is not None:
        evs = []
        for pid in REFRESHERS:
            p = _load(pid)
            if now_ms() - (p.get('ts') or 0) > float(max_age) * 1000:
                evs.append(start_refresh(pid))
        t_end = time.time() + WAIT_MAX
        for ev in evs:
            ev.wait(max(0, t_end - time.time()))
    return {'providers': [with_pace(_load(pid)) for pid in PIDS]}


def _live_windows(p, now=None):
    now = now_ms() if now is None else now
    if not p.get('ok'):
        return []
    return [w for w in p.get('windows') or [] if not (w.get('resetsAt') and w['resetsAt'] <= now)]


def tightest(pid):
    """X1：这家已用最多的窗口（已过重置时间的不算）；拿不到额度返回 None。"""
    try:
        p = get(pid)
    except ValueError:
        return None
    ws = _live_windows(p)
    if not ws:
        return None
    w = max(ws, key=lambda x: x.get('usedPercent') or 0)
    return {'usedPercent': w.get('usedPercent'), 'label': w.get('label'), 'resetsAt': w.get('resetsAt')}


def tightest_all(ps):
    """侧栏小条（U8）：三家里已用最多的那个窗口，带是哪家。"""
    best = None
    for p in ps:
        for w in _live_windows(p):
            if best is None or (w.get('usedPercent') or 0) > best['usedPercent']:
                best = {'provider': p['id'], 'providerLabel': p['label'], 'id': w.get('id'), 'label': w.get('label'), 'usedPercent': w.get('usedPercent') or 0,
                        'resetsAt': w.get('resetsAt'), 'kind': w.get('kind')}
                if w.get('pace'):
                    best['pace'] = w['pace']
    return best


def push(force=False):
    """额度有变化就推 quota 事件（接口三）。"""
    try:
        ps = [with_pace(_load(pid)) for pid in PIDS]
        # 复核 REVIEW-U 第 2 条：指纹去掉按当前时间算的 elapsed（每个节拍都变），额度没变就不推、页面不重画；节奏档位变了照推
        sig = json.dumps([[p.get('ts'), p.get('ok'), [{k: v for k, v in w.items() if k != 'elapsed'} if isinstance(w, dict) else w
                                                     for w in (p.get('windows') or [])],
                           p.get('unavailable'), p.get('checking'),
                           {k: v for k, v in (p.get('balance') or {}).items() if k != 'ts'}] for p in ps], sort_keys=True, default=str)
        if not force and _sig.get('all') == sig:
            return
        _sig['all'] = sig
        NS['BUS'].emit({'type': 'quota', 'providers': ps, 'tightest': tightest_all(ps)})
    except Exception as e:
        log('推送额度出错', repr(e))


# ---------------------------------------------------------------- 预警（U9）
def alerts_path():
    return os.path.join(run_dir(), 'quota-alerts.json')


def fmt_left(ms):
    """离重置还有多久（T3 formatDuration 的中文：x 天 x 小时／x 小时 x 分钟／x 分钟）。"""
    s = max(0, int(ms // 1000))
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if d:
        return f'{d} 天 {h} 小时'
    if h:
        return f'{h} 小时 {m} 分钟'
    return f'{max(1, m)} 分钟'


def check_alerts(ps=None, now=None):
    """任一窗口已用 ≥80%，或节奏“偏快”且剩余不到 30%：每个窗口每个重置周期只发一次通知（沿用 notify 事件；远程窗口由 ux-r.js 改成页面内提示）。
    发过的记在 .run/quota-alerts.json（键：提供方:窗口:重置时间），过了重置时间的记录清掉。返回这次发出的通知。"""
    now = now_ms() if now is None else now
    ps = ps if ps is not None else [with_pace(_load(pid), now) for pid in PIDS]
    sent = read_json(alerts_path()) or {}
    sent = {k: v for k, v in sent.items() if isinstance(v, (int, float)) and (v == 0 or v > now - 86400000)}
    out, changed = [], False
    for p in ps:
        for w in _live_windows(p, now):
            used = float(w.get('usedPercent') or 0)
            left = 100 - used
            fast = w.get('pace') == 'fast' or pace_of(w, now) == 'fast'
            r = w.get('resetsAt') or 0
            key = f"{p['id']}:{w.get('id')}:{r // 60000 if r else 'na'}"
            if not (used >= ALERT_USED or (fast and left < ALERT_FAST_LEFT)):
                # 11-30：没有重置时间的窗口（如中转套餐的“每月”）键里没有周期，提醒过一次就永远不再提醒；
                # 用量回到提醒线以下说明已经重置过了，清掉记录，下个周期再超线还会提醒
                if not r and sent.pop(key, None) is not None:
                    changed = True
                continue
            if key in sent:
                continue
            sent[key] = r or 0
            text = f"{p['label']} · {w.get('label')}：剩余 {round(left)}%"
            if r:
                text += f'，{fmt_left(r - now)}后重置'
            if used < ALERT_USED:
                text += '（用得偏快）'
            out.append({'type': 'notify', 'title': '额度提醒', 'text': text, 'sid': ''})
    if out or changed:
        write_json(alerts_path(), sent)
        for ev in out:
            try:
                NS['BUS'].emit(ev)
            except Exception:
                pass
    return out


# ---------------------------------------------------------------- 定时读取（U4）
def active():
    """只在有窗口连接、或协作开关打开时才定时读（没人看就不跑）。"""
    try:
        if NS['BUS'].clients:
            return True
    except Exception:
        pass
    for fn in list(KEEP_ACTIVE):
        try:
            if fn():
                return True
        except Exception:
            pass
    try:
        c = NS['load_conf']().get('collab') or {}
        return bool(isinstance(c, dict) and (c.get('enabled') or c.get('on')))
    except Exception:
        return False


def loop():
    while True:
        time.sleep(TICK)
        try:
            if not active():
                continue
            t = time.time()
            for pid, every in EVERY.items():
                if t - _last_try.get(pid, 0) >= every:
                    start_refresh(pid)
            push()
            if NS['BUS'].clients:
                check_alerts()
        except Exception as e:
            log('定时读取出错', repr(e))


def open_refresh(pids):
    """打开额度页（quota 接口带 refresh）：各家 60 秒内没读过就立即在后台读一次。"""
    t = time.time()
    for pid in pids:
        if pid in REFRESHERS and t - _last_try.get(pid, 0) >= OPEN_THROTTLE:
            start_refresh(pid)


# ---------------------------------------------------------------- 接口
def setup(ns):
    """server.py import 之后调用一次：包 quota 接口（原有字段不变，加 providers、tightest），起定时线程。"""
    global NS
    NS = ns
    API = ns['API']
    orig = API.get('quota')

    def quota(b):
        b = b or {}
        d = orig(b) if orig else {}
        prov = str(b.get('provider') or 'all')
        pids = list(PIDS) if prov == 'all' else [prov] if prov in PIDS else []
        if b.get('refresh'):
            open_refresh(pids)
        ps = [with_pace(_load(pid)) for pid in PIDS]
        d = dict(d)
        d['providers'] = [p for p in ps if p['id'] in pids]
        d['tightest'] = tightest_all(ps)
        return d
    API['quota'] = quota
    if not _started[0] and not os.environ.get('CWB_QUOTA_NO_LOOP'):
        _started[0] = True
        threading.Thread(target=loop, daemon=True, name='quota-loop').start()
