"""AI-HUB 设置页宿主管理接口的窄契约；测试不启动真实 Node 宿主。"""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ai_hub_control as AH
import remote


class AiHubControlTest(unittest.TestCase):
    def setUp(self):
        AH.NS = {'ROOT': ROOT, 'PORT': 47821, 'API': {}, 'log': lambda *args: None}

    def make_plugin(self, parent, bridge=True):
        plugin = os.path.join(parent, 'dsh-mobile-plugin')
        os.makedirs(plugin)
        files = ['host.js', 'package.json']
        if bridge:
            os.makedirs(os.path.join(plugin, 'lib/mobile/workbench'))
            files.extend(['lib/mobile/workbench/config.js', 'lib/mobile/workbench/proxy.js'])
        for name in files:
            open(os.path.join(plugin, name), 'w').close()
        return plugin

    def copy_start_script(self, root):
        directory = os.path.join(root, 'ai_hub')
        os.makedirs(directory)
        return shutil.copy(os.path.join(ROOT, 'ai_hub', 'start.sh'), directory)

    def test_setup_registers_only_three_local_endpoints(self):
        AH.setup(AH.NS)
        self.assertEqual({'ai-hub-status', 'ai-hub-start', 'ai-hub-stop'}, {
            name for name in AH.NS['API'] if name.startswith('ai-hub-')
        })
        for name in ('ai-hub-status', 'ai-hub-start', 'ai-hub-stop'):
            self.assertIn(name, remote.BLOCK)

    def test_status_when_stopped(self):
        with mock.patch.object(AH, 'pid_alive', return_value=False), mock.patch.object(AH, 'read_json', return_value={}):
            value = AH.status()
        self.assertFalse(value['ready'])
        self.assertFalse(value['running'])
        self.assertEqual(value['devices'], 0)
        self.assertEqual(value['panel'], 'http://127.0.0.1:3080/api/relay/panel')

    def test_status_is_sanitized(self):
        def payload(url):
            if url == AH.HEALTH:
                return {'ok': True, 'service': 'dsh-mobile-plugin', 'instanceId': 'private-id'}
            return {
                'enabled': True,
                'pairingCode': 'never-return-this',
                'pairingTicket': 'never-return-this-either',
                'relayUrl': 'https://relay.example',
                'lan': {'enabled': True, 'state': 'listening', 'port': 51887},
                'devices': {'count': 2},
            }
        with mock.patch.object(AH, 'pid_alive', return_value=True), mock.patch.object(AH, 'read_json', side_effect=payload):
            value = AH.status()
        self.assertTrue(value['ready'] and value['running'] and value['enabled'])
        self.assertEqual(value['devices'], 2)
        self.assertTrue(value['relayConfigured'])
        serialized = str(value)
        self.assertNotIn('pairing', serialized)
        self.assertNotIn('relay.example', serialized)
        self.assertNotIn('private-id', serialized)

    def test_start_is_noop_when_already_ready(self):
        with mock.patch.object(AH, 'status', return_value={'ready': True}), mock.patch.object(AH, 'run_script') as run:
            AH.api_start({})
        run.assert_not_called()

    def test_start_and_stop_delegate_to_existing_scripts(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'ai_hub'))
            for name in ('start.sh', 'stop.sh'):
                open(os.path.join(root, 'ai_hub', name), 'w').close()
            AH.NS['ROOT'] = root
            completed = mock.Mock(returncode=0, stdout='', stderr='')
            with mock.patch.object(AH.subprocess, 'run', return_value=completed) as run, mock.patch.object(AH, 'status', return_value={'ready': True}):
                AH.api_stop({})
            self.assertTrue(run.call_args.args[0][0].endswith('/ai_hub/stop.sh'))

    def test_script_failure_does_not_return_process_output(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, 'ai_hub'))
            open(os.path.join(root, 'ai_hub', 'stop.sh'), 'w').close()
            AH.NS['ROOT'] = root
            failed = mock.Mock(returncode=1, stdout='sensitive-output', stderr='sensitive-output')
            with mock.patch.object(AH.subprocess, 'run', return_value=failed):
                with self.assertRaises(ValueError) as caught:
                    AH.api_stop({})
            self.assertNotIn('sensitive-output', str(caught.exception))

    def test_non_utf8_script_output_does_not_mask_exit_status(self):
        with tempfile.TemporaryDirectory() as root:
            AH.NS['ROOT'] = root
            os.makedirs(os.path.join(root, 'ai_hub'))
            path = os.path.join(root, 'ai_hub', 'stop.sh')
            with open(path, 'w') as script:
                script.write("#!/bin/sh\nprintf '\\343' >&2\nexit 1\n")
            os.chmod(path, 0o755)
            with self.assertRaisesRegex(ValueError, 'AI-HUB 宿主操作失败'):
                AH.api_stop({})

    def test_missing_bridge_reports_required_branch(self):
        with tempfile.TemporaryDirectory() as root:
            plugin = self.make_plugin(root, bridge=False)
            env = dict(os.environ, AI_HUB_PLUGIN_DIR=plugin, AI_HUB_PIDFILE=os.path.join(root, 'host.pid'))
            script = self.copy_start_script(root)
            with self.subTest(source='shell'):
                result = subprocess.run([script], env=env, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 1)
                self.assertIn('pty-bridge', result.stderr.decode('utf-8'))
            with self.subTest(source='settings'), self.assertRaisesRegex(ValueError, 'pty-bridge'):
                AH.preflight_start(env)

    def test_start_preflight_reports_missing_plugin_and_pnpm(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, 'pty-cli-workbench')
            os.makedirs(os.path.join(root, 'ai_hub'))
            AH.NS['ROOT'] = root
            with mock.patch.object(AH, 'status', return_value={'ready': False}), mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ValueError) as missing_plugin:
                    AH.api_start({})
            self.assertIn('dsh-mobile-plugin', str(missing_plugin.exception))

            self.make_plugin(parent)
            with mock.patch.object(AH, 'status', return_value={'ready': False}), \
                    mock.patch.dict(os.environ, {'PATH': '/usr/bin'}, clear=True), \
                    mock.patch.object(AH.shutil, 'which', side_effect=lambda cmd, path=None: '/opt/homebrew/bin/node' if cmd == 'node' else None):
                with self.assertRaises(ValueError) as missing_pnpm:
                    AH.api_start({})
            self.assertIn('pnpm', str(missing_pnpm.exception))

    def test_script_env_uses_login_env_path(self):
        AH.NS['LOGIN_ENV'] = {'PATH': '/opt/homebrew/bin:/usr/bin', 'HOME': '/tmp/home', 'PRIVATE_KEY': 'not-for-plugin'}
        with mock.patch.dict(os.environ, {'PATH': '/usr/bin', 'AI_HUB_PLUGIN_DIR': '/tmp/custom-plugin'}, clear=True):
            env = AH.script_env()
        self.assertEqual(env['PATH'], '/opt/homebrew/bin:/usr/bin')
        self.assertEqual(env['AI_HUB_PLUGIN_DIR'], '/tmp/custom-plugin')
        self.assertEqual(env['CWB_PORT'], '47821')
        self.assertNotIn('PRIVATE_KEY', env)

    def test_preflight_checks_homebrew_and_local_fallback_paths(self):
        with tempfile.TemporaryDirectory() as parent:
            root = os.path.join(parent, 'pty-cli-workbench')
            os.makedirs(os.path.join(root, 'ai_hub'))
            self.make_plugin(parent)
            AH.NS['ROOT'] = root
            seen = []

            def fake_which(cmd, path=None):
                seen.append((cmd, path))
                return f'/opt/homebrew/bin/{cmd}'

            with mock.patch.object(AH.shutil, 'which', side_effect=fake_which):
                AH.preflight_start({'PATH': '/usr/bin'})
            self.assertEqual(len(seen), 2)
            for _, p in seen:
                self.assertIn('/opt/homebrew/bin', p.split(os.pathsep))
                self.assertIn('/usr/local/bin', p.split(os.pathsep))


    def test_start_transport_flags(self):
        for args, expected in [([], '0'), (['--offline'], '1'), (['--all-transports'], '0')]:
            with self.subTest(args=args):
                with tempfile.TemporaryDirectory() as root:
                    fake = os.path.join(root, 'bin')
                    os.makedirs(fake)
                    log = os.path.join(root, 'mode.log')
                    tools = {
                        'pnpm': '#!/bin/sh\nexit 0\n',
                        'curl': '#!/bin/sh\nprintf \'%s\\n\' \'{"ok":true,"service":"dsh-mobile-plugin"}\'\n',
                        'node': '#!/bin/sh\nprintf \'%s\\n\' "$CWB_AI_HUB_OFFLINE" > "$FAKE_LOG"\n',
                    }
                    for name, content in tools.items():
                        path = os.path.join(fake, name)
                        with open(path, 'w') as f:
                            f.write(content)
                        os.chmod(path, 0o755)
                    plugin = self.make_plugin(root)
                    path_env = fake + ':/usr/bin:/bin'
                    if args == ['--offline']:
                        compatible = os.path.join(root, '.nvm/versions/node/v26.13.0/bin')
                        os.makedirs(compatible)
                        os.rename(os.path.join(fake, 'node'), os.path.join(compatible, 'node'))
                        with open(os.path.join(fake, 'node'), 'w') as old:
                            old.write('#!/bin/sh\nexit 1\n')
                        os.chmod(os.path.join(fake, 'node'), 0o755)
                    if not args:  # macOS 原生 App 没有加载用户 shell 的 PATH
                        nvm = os.path.join(root, '.nvm')
                        os.makedirs(os.path.join(nvm, 'alias'))
                        with open(os.path.join(nvm, 'alias', 'default'), 'w') as f:
                            f.write('24.22.1\n')
                        for tool, directory in [('node', '.nvm/versions/node/v24.22.1/bin'),
                                                ('pnpm', 'Library/pnpm')]:
                            os.makedirs(os.path.join(root, directory))
                            os.rename(os.path.join(fake, tool), os.path.join(root, directory, tool))
                        AH.preflight_start({'HOME': root, 'PATH': path_env, 'AI_HUB_PLUGIN_DIR': plugin})
                    result = subprocess.run(
                        [self.copy_start_script(root), *args],
                        capture_output=True, text=True, timeout=10,
                        env=dict(HOME=root, PATH=path_env, FAKE_LOG=log, AI_HUB_PLUGIN_DIR=plugin,
                                 AI_HUB_PIDFILE=os.path.join(root, 'host.pid'), AI_HUB_DSH_HOME=os.path.join(root, 'dsh')),
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with open(log) as f:
                        self.assertEqual(f.read().strip(), expected)

    def test_start_rejects_unknown_transport_argument(self):
        result = subprocess.run(
            [os.path.join(ROOT, 'ai_hub', 'start.sh'), '--unknown'],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('--all-transports', result.stderr)


if __name__ == '__main__':
    unittest.main()
