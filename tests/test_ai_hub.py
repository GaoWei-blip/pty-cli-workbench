"""AI-HUB 设置页宿主管理接口的窄契约；测试不启动真实 Node 宿主。"""
import os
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


if __name__ == '__main__':
    unittest.main()
