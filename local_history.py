"""只读索引本机 Codex 历史；正文复用已有 rollout 解析器，打开时才读。"""
from contextlib import contextmanager
from datetime import datetime
import json
import os
import sqlite3
import subprocess
import threading
import time

from prov_agents import CodexKid, _ts


def timestamp(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 100_000_000_000 else value
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0


def context_message(text):
    return text.lstrip().startswith(('# AGENTS.md', '<environment_context>', '<permissions instructions>', '<INSTRUCTIONS>'))


def message_text(payload):
    return '\n'.join(str(p.get('text') or '') for p in payload.get('content') or []
                     if isinstance(p, dict) and p.get('type') in ('input_text', 'output_text', 'text')).strip()


def subagent(source):
    if isinstance(source, str):
        try:
            source = json.loads(source)
        except ValueError:
            return source.lower().startswith(('subagent', 'sub_agent'))
    return isinstance(source, dict) and bool(source.get('subagent') or source.get('subAgent'))


@contextmanager
def rollout_stream(path, zstd=None):
    if not path.endswith('.zst'):
        with open(path, 'rb') as f:
            yield f
        return
    try:
        from compression import zstd as codec
    except ImportError:
        if not zstd:
            raise ValueError('读取压缩 Codex 历史需要 zstd 或 Python 3.14 及以上版本')
        proc = subprocess.Popen([zstd, '-dc', '-q', '--', path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            yield proc.stdout
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    else:
        with codec.open(path, 'rb') as f:
            yield f


class CodexIndex:
    def __init__(self, home, zstd=None):
        self.home, self.zstd = os.path.realpath(home), zstd
        self.cache, self.rows, self.at = {}, [], float('-inf')
        self.lock = threading.RLock()

    def database(self):
        """数据库只是加速提示；缺失或结构不匹配时仍从 rollout 发现历史。"""
        out = {}
        try:
            names = sorted((n for n in os.listdir(self.home) if n.startswith('state_') and n.endswith('.sqlite')),
                           key=lambda n: int(n[6:-7]) if n[6:-7].isdigit() else -1, reverse=True)
        except OSError:
            return out
        for name in names:
            try:
                from pathlib import Path
                db = sqlite3.connect(Path(os.path.join(self.home, name)).as_uri() + '?mode=ro', uri=True, timeout=.2)
                try:
                    columns = {r[1] for r in db.execute('PRAGMA table_info(threads)')}
                    keys = [k for k in ('id', 'rollout_path', 'cwd', 'title', 'name', 'first_user_message', 'source',
                                        'created_at', 'updated_at', 'created_at_ms', 'updated_at_ms', 'archived') if k in columns]
                    if not {'id', 'rollout_path', 'cwd'} <= set(keys):
                        continue
                    for row in db.execute('SELECT ' + ','.join(keys) + ' FROM threads'):
                        d = dict(zip(keys, row))
                        if isinstance(d.get('rollout_path'), str):
                            out[d['rollout_path'].removesuffix('.zst')] = d
                    return out
                finally:
                    db.close()
            except (OSError, sqlite3.Error):
                continue
        return out

    def titles(self):
        out = {}
        try:
            with open(os.path.join(self.home, 'session_index.jsonl'), encoding='utf-8') as f:
                for line in f:
                    try:
                        d = json.loads(line)
                        if isinstance(d.get('id'), str) and isinstance(d.get('thread_name'), str) and d['thread_name'].strip():
                            out[d['id']] = ' '.join(d['thread_name'].split())[:100]
                    except (ValueError, AttributeError):
                        pass
        except OSError:
            pass
        return out

    def metadata(self, path):
        meta, first, read = {}, '', 0
        with rollout_stream(path, self.zstd) as stream:
            for line in stream:
                read += len(line)
                try:
                    row = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(row, dict):
                    continue
                p = row.get('payload') or {}
                if not isinstance(p, dict):
                    continue
                if row.get('type') == 'session_meta':
                    meta = dict(p)
                    if subagent(meta.get('source')):
                        return meta
                elif row.get('type') == 'response_item' and p.get('type') == 'message' and p.get('role') == 'user':
                    text = message_text(p)
                    if text and not context_message(text):
                        first = text
                elif row.get('type') == 'event_msg' and p.get('type') == 'user_message':
                    first = str(p.get('message') or '')
                if (meta and first) or read > 8 << 20:
                    break
        meta['first_user_message'] = first
        return meta

    def scan(self, force=False):
        with self.lock:
            if not force and time.monotonic() - self.at < 5:
                return self.rows
            db, titles, best = self.database(), self.titles(), {}
            for directory in ('sessions', 'archived_sessions'):
                for parent, _, files in os.walk(os.path.join(self.home, directory)):
                    for name in files:
                        if not name.startswith('rollout-') or not name.endswith(('.jsonl', '.jsonl.zst')):
                            continue
                        path = os.path.join(parent, name)
                        try:
                            stat = os.stat(path)
                            d = db.get(path.removesuffix('.zst'))
                            if d is None:
                                sig = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
                                old = self.cache.get(path)
                                if old and old[0] == sig:
                                    d = old[1]
                                else:
                                    d = self.metadata(path)
                                    self.cache[path] = (sig, d)
                            if not isinstance(d.get('id'), str) or not isinstance(d.get('cwd'), str) or not d['cwd'] or subagent(d.get('source')):
                                continue
                            native = d['id']
                            title = titles.get(native) or d.get('name') or d.get('title') or d.get('first_user_message') or 'Codex 历史对话'
                            info = {'native': native, 'path': path, 'cwd': d['cwd'], 'title': ' '.join(str(title).split())[:100],
                                    'created': timestamp(d.get('created_at_ms') or d.get('created_at') or d.get('timestamp')) or stat.st_mtime,
                                    'mtime': timestamp(d.get('updated_at_ms') or d.get('updated_at')) or stat.st_mtime,
                                    'archived': directory == 'archived_sessions' or bool(d.get('archived'))}
                            old = best.get(native)
                            if old is None or (old['path'].endswith('.zst') and not path.endswith('.zst')):
                                best[native] = info
                        except (OSError, ValueError):
                            continue  # 写到一半或损坏的单个文件不影响其他会话
            self.rows = sorted(best.values(), key=lambda d: -d['mtime'])
            self.at = time.monotonic()
            return self.rows


class CodexTranscript(CodexKid):
    """主对话保留全部条目用于分页；不采用子代理的 400 条上限和父历史裁剪。"""
    def on_reset(self):
        super().on_reset()
        self.canonical = set()
        self.record_at = 0

    def add(self, item):
        self.seq += 1
        item.update(id='h%d' % self.seq, at=self.record_at)
        self.items.append(item)

    def line(self, idx, line):
        row = json.loads(line)
        if row.get('type') == 'session_meta':
            self.meta = row.get('payload') or {}
            return
        self.record_at = _ts(row.get('timestamp')) or self.record_at
        p = row.get('payload') or {}
        if not isinstance(p, dict):
            return
        if row.get('type') == 'response_item' and p.get('type') == 'message':
            role, text = p.get('role'), message_text(p)
            if role not in ('user', 'assistant') or not text or (role == 'user' and context_message(text)):
                return
            self.canonical.add(role)
            self.add({'k': 'user' if role == 'user' else 'text', 'text': text})
        elif row.get('type') == 'event_msg' and p.get('type') in ('user_message', 'agent_message'):
            role = 'user' if p['type'] == 'user_message' else 'assistant'
            text = str(p.get('message') or '')
            if text and not (role == 'user' and context_message(text)):
                self.add({'k': 'user' if role == 'user' else 'text', 'text': text, '_fallback': role})
        else:
            super().row(row)

    def read(self, zstd=None):
        with rollout_stream(self.path, zstd) as f:
            for line in f:
                if line.endswith(b'\n'):
                    self.one(line.rstrip(b'\n'))
        return [{k: v for k, v in it.items() if not k.startswith('_')}
                for it in self.items if not it.get('_hide') and it.get('_fallback') not in self.canonical]
