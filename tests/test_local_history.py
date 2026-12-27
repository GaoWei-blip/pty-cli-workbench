"""本机历史回归：全部记录、配置、数据库与工作台副本位于临时目录，不启动真实模型。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as S
import providers as PV
from local_history import CodexIndex, CodexTranscript


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cwb-history-')
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'codex'
        self.project = self.root / '项目'
        self.project.mkdir()
        self.patches = [patch.object(S, 'HOME', str(self.root)), patch.object(S, 'PROJECTS_DIR', str(self.root / 'claude/projects')),
                        patch.object(S, 'CONF_PATH', str(self.root / 'config.json')),
                        patch.object(S, 'LOGIN_ENV', {'HOME': str(self.root), 'PATH': os.environ.get('PATH', ''), 'CODEX_HOME': str(self.home),
                                                    'CLAUDE_CONFIG_DIR': str(self.root / 'claude-custom')}),
                        patch.object(PV, 'CONV_DIR', str(self.root / 'data/conv')), patch.object(PV, 'CONVS', {}),
                        patch.object(PV, 'HISTORY_INDEX', None), patch.object(PV, 'SEARCH_CACHE', {}),
                        patch.dict(os.environ, {'CWB_CODEX_HOME': str(self.home)})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def line(self, kind, payload):
        return {'timestamp': '2026-12-01T01:00:00Z', 'type': kind, 'payload': payload}

    def message(self, role, text):
        return self.line('response_item', {'type': 'message', 'role': role, 'content': [{'type': 'input_text' if role == 'user' else 'output_text', 'text': text}]})

    def rollout(self, native=None, rows=None, archived=False, source='vscode'):
        native = native or str(uuid.uuid4())
        parent = self.home / ('archived_sessions' if archived else 'sessions/2026/12/01')
        parent.mkdir(parents=True, exist_ok=True)
        path = parent / ('rollout-2026-12-01T01-00-00-' + native + '.jsonl')
        meta = self.line('session_meta', {'id': native, 'cwd': str(self.project), 'timestamp': '2026-12-01T01:00:00Z', 'source': source})
        records = [meta] + (rows if rows is not None else [self.message('user', '历史问题'), self.message('assistant', '历史回答')])
        path.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in records))
        return native, path

    def imported(self):
        PV.sync_history(True)
        return list(PV.CONVS.values())

    def fingerprint(self, path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_discover_dedup_and_subagents(self):
        native, path = self.rollout()
        self.rollout(source={'subagent': {'thread_spawn': {'parent_thread_id': native}}})
        self.rollout(source={'subagent': 'guardian'})
        (self.home / 'session_index.jsonl').write_text(json.dumps({'id': native, 'thread_name': '自定义标题'}) + '\n')
        c, = self.imported()
        self.assertEqual(c.meta['title'], '自定义标题')
        self.assertFalse(c.loaded)
        self.assertFalse(Path(c.path).exists())
        self.assertEqual(len(self.imported()), 1)
        owned = PV.PConv(str(uuid.uuid4()), 'codex', str(self.project))
        owned.meta['native'] = native
        PV.CONVS = {owned.sid: owned}
        PV.sync_history(True)
        self.assertEqual(list(PV.CONVS), [owned.sid])

    def test_open_readonly_and_pagination(self):
        _, path = self.rollout(rows=[self.message('user' if i % 2 == 0 else 'assistant', '第%d条' % i) for i in range(720)])
        before = self.fingerprint(path)
        c, = self.imported()
        d = PV.api_open({'sid': c.sid, 'n': 600})
        self.assertEqual((len(d['items']), d['hidden']), (600, 120))
        page = PV.api_page({'sid': c.sid, 'before': d['items'][0]['id'], 'n': 120})
        self.assertEqual(len(page['items']), 120)
        self.assertEqual(page['items'][0]['text'], '第0条')
        self.assertEqual(PV.api_session_path({'sid': c.sid})['path'], str(path))
        self.assertEqual(before, self.fingerprint(path))
        self.assertFalse(Path(c.path).exists())

    def test_fallback_and_tools(self):
        _, path = self.rollout(rows=[
            self.message('developer', 'private instructions'), self.message('user', '# AGENTS.md instructions'),
            self.line('event_msg', {'type': 'user_message', 'message': '真实问题'}), self.message('user', '真实问题'),
            self.line('response_item', {'type': 'function_call', 'name': 'exec_command', 'arguments': '{"cmd":"ls"}', 'call_id': 'call1'}),
            self.line('response_item', {'type': 'function_call_output', 'call_id': 'call1', 'output': 'result'}),
            self.message('assistant', '回答'), self.line('event_msg', {'type': 'agent_message', 'message': '回答'})])
        items = CodexTranscript(str(path)).read()
        self.assertEqual([i['k'] for i in items], ['user', 'tool', 'text'])
        self.assertEqual(items[1]['out'], 'result')
        _, old = self.rollout(rows=[self.line('event_msg', {'type': 'user_message', 'message': '旧格式问题'}),
                                   self.line('event_msg', {'type': 'agent_message', 'message': '旧格式回答'})])
        self.assertEqual([i['text'] for i in CodexTranscript(str(old)).read()], ['旧格式问题', '旧格式回答'])

    def test_external_update_and_resume(self):
        native, path = self.rollout()
        c, = self.imported()
        c.ensure_loaded()
        with path.open('a') as f:
            f.write(json.dumps(self.message('assistant', '外部追加')) + '\n')
        c.ensure_loaded()
        self.assertEqual(c.items[-1]['text'], '外部追加')
        before = self.fingerprint(path)
        class Rpc:
            def __init__(self): self.calls = []
            def request(self, method, args, timeout):
                self.calls.append((method, args))
                return {'thread': {'id': args['threadId']}}
        rpc = Rpc()
        with patch.object(PV.ADAPTERS['codex'], 'start_proc', return_value=rpc):
            PV.ADAPTERS['codex'].ensure_attached(c)
        self.assertEqual(rpc.calls[0][0], 'thread/resume')
        self.assertEqual(rpc.calls[0][1]['threadId'], native)
        c.add({'k': 'user', 'text': '继续'})
        self.assertTrue(Path(c.path).exists())
        replay = PV.PConv(c.sid, '', '')
        replay.replay()
        self.assertEqual([i['text'] for i in replay.items], ['历史问题', '历史回答', '外部追加', '继续'])
        self.assertEqual(before, self.fingerprint(path))

    def test_active_writer_failure_keeps_native_history_live(self):
        native, path = self.rollout()
        c, = self.imported()
        before = self.fingerprint(path)
        events = []

        class Rpc:
            def request(self, method, args, timeout):
                raise PV.RpcError(-32603, f'thread {native} already has an active writer')

        with patch.object(PV.ADAPTERS['codex'], 'start_proc', return_value=Rpc()), patch.object(PV, 'emit', side_effect=events.append):
            c.claim()
            c.queue.append(('排队消息也没有发出', []))
            PV.start_turn(c, '这条消息没有发出', [])

        self.assertFalse(c.busy)
        self.assertIsNone(c.turn)
        self.assertFalse(Path(c.path).exists(), '未发送成功时不应留下会冻结历史的本地副本')
        self.assertEqual(before, self.fingerprint(path), '原生 Codex 记录保持只读')
        self.assertEqual([i['text'] for i in c.items], ['历史问题', '历史回答'])
        unsent = next(e for e in events if e.get('type') == 'pv-unsent')
        self.assertEqual(unsent['texts'], ['这条消息没有发出', '排队消息也没有发出'])
        self.assertIn('Codex Desktop 正在使用', unsent['error'])
        self.assertTrue(any(e.get('type') == 'reset' and e.get('sid') == c.sid for e in events))

        with path.open('a') as f:
            f.write(json.dumps(self.message('user', 'Desktop 后续问题')) + '\n')
            f.write(json.dumps(self.message('assistant', 'Desktop 后续回答')) + '\n')
        c.ensure_loaded()
        self.assertEqual([i['text'] for i in c.items[-2:]], ['Desktop 后续问题', 'Desktop 后续回答'])
        self.assertFalse(Path(c.path).exists())

    def test_recover_legacy_active_writer_copy_only(self):
        native, path = self.rollout()
        c, = self.imported()
        sid = c.sid
        old_error = f'Codex 续接不上这个对话（thread {native} already has an active writer）。原来的记录可能已被 Codex 删除。'
        c.claim()
        c.begin_turn('旧版本未发送的消息', [])
        c.add({'k': 'error', 'etype': '启动失败', 'text': old_error})
        c.end_turn('error', error_type='start_failed', error_msg=old_error)
        with path.open('a') as f:
            f.write(json.dumps(self.message('assistant', '失败之后 Desktop 仍在继续')) + '\n')

        PV.CONVS.clear()
        PV.scan()
        self.assertNotIn(sid, PV.CONVS)
        backups = list(Path(PV.CONV_DIR).glob(sid + '.jsonl.active-writer-backup*'))
        self.assertEqual(len(backups), 1, '旧副本改名备份，不直接销毁')
        c, = self.imported()
        self.assertEqual(c.sid, sid)
        c.ensure_loaded()
        self.assertEqual(c.items[-1]['text'], '失败之后 Desktop 仍在继续')
        self.assertFalse(Path(c.path).exists())

        # 有过成功本地回复的副本不是“只有未发送尝试”，必须原样保留。
        _, other_source = self.rollout()
        other, = [x for x in self.imported() if x.meta['native'] != native]
        other.claim()
        other.begin_turn('已经发送', [])
        other.add({'k': 'text', 'text': '本地回复'})
        other.end_turn('done')
        self.assertFalse(PV.recover_active_writer_copy(other.path))
        self.assertTrue(Path(other.path).exists())
        self.assertTrue(other_source.exists())

    def test_delete_hides_entry_and_archive_override(self):
        native, path = self.rollout(archived=True)
        before = self.fingerprint(path)
        c, = self.imported()
        projects = PV.merge_projects([])
        self.assertTrue(projects[0]['sessions'][0]['archived'])
        PV.api_archive({'sid': c.sid, 'on': False})
        self.assertFalse(PV.merge_projects([])[0]['sessions'][0]['archived'])
        with patch.object(PV.ADAPTERS['codex'], 'detach'):
            PV.api_delete({'sid': c.sid})
        self.assertIn(native, S.load_conf()['hidden_codex_history'])
        self.assertEqual(self.imported(), [])
        self.assertEqual(before, self.fingerprint(path))

    @unittest.skipUnless(shutil.which('zstd'), '需要 zstd 来构造压缩夹具')
    def test_compressed_and_duplicate(self):
        native, path = self.rollout(archived=True)
        compressed = Path(str(path) + '.zst')
        subprocess.run([shutil.which('zstd'), '-q', '-f', str(path), '-o', str(compressed)], check=True)
        idx = CodexIndex(str(self.home), shutil.which('zstd'))
        self.assertEqual(len(idx.scan(True)), 1)
        self.assertEqual(idx.rows[0]['path'], str(path))
        path.unlink()
        self.assertEqual(idx.scan(True)[0]['path'], str(compressed))
        self.assertEqual(CodexTranscript(str(compressed)).read(shutil.which('zstd'))[-1]['text'], '历史回答')

    def test_database_hint_and_malformed_fallback(self):
        native, path = self.rollout()
        with sqlite3.connect(self.home / 'state_5.sqlite') as db:
            db.execute('create table threads (id text, rollout_path text, cwd text, title text, source text)')
            db.execute('insert into threads values (?,?,?,?,?)', (native, str(path), str(self.project), '数据库标题', 'vscode'))
        idx = CodexIndex(str(self.home))
        self.assertEqual(idx.scan(True)[0]['title'], '数据库标题')
        (self.home / 'state_5.sqlite').write_text('broken')
        _, bad = self.rollout(rows=[])
        bad.write_text('null\n{broken\n[]\n')
        self.assertEqual(idx.scan(True)[0]['title'], '历史问题')

    def test_claude_default_and_custom(self):
        sid = str(uuid.uuid4())
        sid_dup = str(uuid.uuid4())
        sid_custom = str(uuid.uuid4())
        p_def = Path(S.PROJECTS_DIR) / 'encoded-project' / (sid + '.jsonl')
        p_def.parent.mkdir(parents=True)
        p_def.write_text(json.dumps({'type': 'user', 'uuid': 'u1', 'cwd': str(self.project), 'message': {'role': 'user', 'content': 'Claude 历史'}}) + '\n' +
                         json.dumps({'type': 'assistant', 'uuid': 'a1', 'message': {'content': [{'type': 'text', 'text': 'Claude 回答'}]}}) + '\n')
        for root in [Path(S.PROJECTS_DIR), self.root / 'claude-custom/projects']:
            p = root / 'encoded-project' / (sid_dup + '.jsonl')
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({'type': 'user', 'uuid': 'u2', 'cwd': str(self.project), 'message': {'role': 'user', 'content': '重复会话'}}) + '\n')
        pc = self.root / 'claude-custom/projects/encoded-project' / (sid_custom + '.jsonl')
        pc.write_text(json.dumps({'type': 'user', 'uuid': 'u3', 'cwd': str(self.project), 'message': {'role': 'user', 'content': '自定义目录历史'}}) + '\n')
        idx = S.Index()
        self.assertEqual(len(idx.scan(True)), 3)
        self.assertTrue(any(s['title'] == 'Claude 历史' for s in idx.sessions))
        with patch.object(S, 'INDEX', idx), patch.object(S, 'TRANSCRIPTS', {}):
            d = S.api_open({'sid': sid})
            self.assertEqual(d['cwd'], str(self.project))
            self.assertTrue(any(i.get('text') == 'Claude 回答' for i in d['items']))
            # 默认目录（~/.claude）续接时不得设置 CLAUDE_CONFIG_DIR，保持原生读取 ~/.claude.json
            self.assertNotIn('CLAUDE_CONFIG_DIR', S.claude_session_env(sid))
            # 自定义目录历史照常设置 CLAUDE_CONFIG_DIR
            self.assertEqual(S.claude_session_env(sid_custom)['CLAUDE_CONFIG_DIR'], str(self.root / 'claude-custom'))
        self.assertIsNotNone(S.find_transcript(sid))

    def test_search_native_history(self):
        self.rollout()
        c, = self.imported()
        matches = PV.search_convs('历史问题')
        self.assertEqual(matches[0]['sid'], c.sid)
        self.assertFalse(Path(c.path).exists())

    def test_codex_only_project_is_returned(self):
        self.rollout()
        with patch.object(S, 'INDEX', S.Index()), patch.object(S, 'model_list', return_value={'default': '', 'list': []}):
            result = S.API['projects']({})
        self.assertEqual(len(result['projects']), 1)
        self.assertEqual(result['projects'][0]['sessions'][0]['prov'], 'codex')


if __name__ == '__main__':
    if '--serve' in sys.argv:
        fx = HistoryTests('test_search_native_history')
        fx.setUp()
        native, source = fx.rollout(rows=[fx.message('user' if i % 2 == 0 else 'assistant', 'Codex 历史内容 %d' % i) for i in range(720)])
        claude_sid = str(uuid.uuid4())
        claude = Path(S.PROJECTS_DIR) / 'encoded' / (claude_sid + '.jsonl')
        claude.parent.mkdir(parents=True)
        claude.write_text(json.dumps({'type': 'user', 'uuid': 'cu1', 'cwd': str(fx.project), 'message': {'role': 'user', 'content': 'Claude 旧问题'}}) + '\n' +
                          json.dumps({'type': 'assistant', 'uuid': 'ca1', 'message': {'content': [{'type': 'text', 'text': 'Claude 历史回答'}]}}) + '\n')
        before = fx.fingerprint(source), fx.fingerprint(claude)
        S.INDEX, S.TRANSCRIPTS = S.Index(), {}
        S.SHOW_TMP = True
        S.model_list = lambda: {'default': '', 'list': []}
        original = dict(S.API)
        S.API = {name: (lambda b: {}) for name in original}
        for name in ('projects', 'open', 'page', 'session-path', 'search'):
            S.API[name] = original[name]
        S.API['prefs'] = lambda b: {'prefs': {}, 'cwd': str(fx.project)}
        S.API['history-test-check'] = lambda b: {'unchanged': before == (fx.fingerprint(source), fx.fingerprint(claude)),
                                                'copies': len(list(Path(PV.CONV_DIR).glob('*.jsonl')))}
        srv = S.ThreadingHTTPServer(('127.0.0.1', 0), S.Handler)
        srv.daemon_threads = True
        print(json.dumps({'port': srv.server_address[1], 'token': S.TOKEN, 'project': str(fx.project),
                          'claude': claude_sid, 'native': native}), flush=True)
        try:
            srv.serve_forever()
        finally:
            srv.server_close()
            fx.tearDown()
    else:
        unittest.main()
