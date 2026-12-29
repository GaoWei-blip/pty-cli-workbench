"""Optional AI-HUB host lifecycle for the local settings page.

Only sanitized status is returned. Pairing tickets, device credentials and relay
configuration stay in the AI-HUB host; remote PWA requests are blocked in remote.py.
"""
import json
import os
import shutil
import subprocess
import urllib.request

NS = {}
PANEL = 'http://127.0.0.1:3080/api/relay/panel'
HEALTH = 'http://127.0.0.1:3080/api/mobile/v1/health'
STATUS = 'http://127.0.0.1:3080/api/relay/status'


def log(*args):
    (NS.get('log') or (lambda *_: None))(*args)


def pid_alive():
    """Only a live process that still looks like our host counts as managed."""
    try:
        pid = int(open(os.path.join(NS['ROOT'], '.run', 'ai-hub', 'host.pid')).read().strip())
        if pid <= 0:
            return False
        os.kill(pid, 0)
        command = subprocess.run(['ps', '-p', str(pid), '-o', 'command='], capture_output=True, text=True, timeout=2).stdout
        return 'dsh-mobile-plugin' in command and 'host.js' in command
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def read_json(url, timeout=1):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data = json.loads(response.read().decode('utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def status():
    health = read_json(HEALTH)
    ready = health.get('ok') is True and health.get('service') == 'dsh-mobile-plugin'
    host = read_json(STATUS) if ready else {}
    lan = host.get('lan') if isinstance(host.get('lan'), dict) else {}
    devices = host.get('devices') if isinstance(host.get('devices'), dict) else {}
    return {
        'running': pid_alive(),
        'ready': ready,
        'enabled': host.get('enabled') is True,
        'panel': PANEL,
        'lan': {
            'enabled': lan.get('enabled') is True,
            'state': str(lan.get('state') or ''),
            'port': int(lan.get('port') or 0),
        },
        'devices': max(0, int(devices.get('count') or 0)),
        'relayConfigured': bool(host.get('relayUrl') or host.get('relayUrls')),
    }


def api_status(_body):
    return status()


def script_env():
    # 只借用登录环境的工具路径，不把 shell 里的其他凭据传给插件和安装脚本。
    env = dict(os.environ)
    login = NS.get('LOGIN_ENV') or {}
    for key in ('PATH', 'HOME', 'NVM_DIR', 'PNPM_HOME'):
        if login.get(key):
            env[key] = login[key]
    env['CWB_PORT'] = str(NS.get('PORT', 47821))
    return env


def preflight_start(env):
    plugin_dir = env.get('AI_HUB_PLUGIN_DIR') or os.path.join(
        os.path.dirname(os.path.abspath(NS['ROOT'])), 'dsh-mobile-plugin'
    )
    if not (os.path.isfile(os.path.join(plugin_dir, 'host.js')) and os.path.isfile(os.path.join(plugin_dir, 'package.json'))):
        raise ValueError('找不到 AI-HUB 插件目录 dsh-mobile-plugin（默认应与工作台同级，或设置 AI_HUB_PLUGIN_DIR）')
    if not all(os.path.isfile(os.path.join(plugin_dir, 'lib', 'mobile', 'workbench', name))
               for name in ('proxy.js', 'config.js')):
        raise ValueError('AI-HUB 缺少工作台桥接文件，请将 dsh-mobile-plugin 切换至 pty-bridge 分支')
    parts = [p for p in (env.get('PATH') or '').split(os.pathsep) if p]
    # 原生应用没有加载用户 shell 时，与 start.sh 使用相同的工具路径。
    home = env.get('HOME') or os.path.expanduser('~')
    nvm = env.get('NVM_DIR') or os.path.join(home, '.nvm')
    try:
        with open(os.path.join(nvm, 'alias', 'default'), encoding='utf-8') as f:
            version = f.read().strip().removeprefix('v')
        if version:
            parts.append(os.path.join(nvm, 'versions', 'node', 'v' + version, 'bin'))
    except OSError:
        pass
    pnpm_home = env.get('PNPM_HOME') or os.path.join(home, 'Library', 'pnpm')
    for extra in (pnpm_home, '/opt/homebrew/bin', '/usr/local/bin'):
        if extra not in parts:
            parts.append(extra)
    search_path = os.pathsep.join(parts)
    if not shutil.which('node', path=search_path):
        raise ValueError('未检测到 Node.js，请先安装 Node.js')
    if not shutil.which('pnpm', path=search_path):
        raise ValueError('未检测到 pnpm，请先安装 pnpm（如 brew install pnpm）')


def run_script(name, timeout, env=None):
    path = os.path.join(NS['ROOT'], 'ai_hub', name)
    if not os.path.isfile(path):
        raise ValueError('找不到 AI-HUB 启动脚本：' + name)
    env = script_env() if env is None else env
    try:
        result = subprocess.run([path], cwd=NS['ROOT'], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError('AI-HUB 宿主操作超时')
    if result.returncode != 0:
        # Do not expose arbitrary process output or credentials to the UI.
        log('AI-HUB', name, '退出码', result.returncode)
        if os.path.isfile(os.path.join(NS['ROOT'], '.run', 'ai-hub', 'host.log')):
            raise ValueError('AI-HUB 宿主操作失败，请查看 .run/ai-hub/host.log')
        raise ValueError('AI-HUB 宿主操作失败，未生成 host.log，请检查依赖或查看 .run/server.log')
    return status()


def api_start(_body):
    if status()['ready']:
        return status()
    env = script_env()
    preflight_start(env)
    return run_script('start.sh', 120, env=env)


def api_stop(_body):
    return run_script('stop.sh', 20)


def setup(namespace):
    global NS
    NS = namespace
    NS['API'].update({'ai-hub-status': api_status, 'ai-hub-start': api_start, 'ai-hub-stop': api_stop})
