"""Optional AI-HUB host lifecycle for the local settings page.

Only sanitized status is returned. Pairing tickets, device credentials and relay
configuration stay in the AI-HUB host; remote PWA requests are blocked in remote.py.
"""
import json
import os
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


def run_script(name, timeout):
    path = os.path.join(NS['ROOT'], 'ai_hub', name)
    if not os.path.isfile(path):
        raise ValueError('找不到 AI-HUB 启动脚本：' + name)
    env = dict(os.environ, CWB_PORT=str(NS.get('PORT', 47821)))
    try:
        result = subprocess.run([path], cwd=NS['ROOT'], env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ValueError('AI-HUB 宿主操作超时')
    if result.returncode != 0:
        # Do not expose arbitrary process output or credentials to the UI.
        log('AI-HUB', name, '退出码', result.returncode)
        raise ValueError('AI-HUB 宿主操作失败，请查看 .run/ai-hub/host.log')
    return status()


def api_start(_body):
    if status()['ready']:
        return status()
    return run_script('start.sh', 120)


def api_stop(_body):
    return run_script('stop.sh', 20)


def setup(namespace):
    global NS
    NS = namespace
    NS['API'].update({'ai-hub-status': api_status, 'ai-hub-start': api_start, 'ai-hub-stop': api_stop})
