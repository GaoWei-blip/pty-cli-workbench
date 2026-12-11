"""项目 Git 仓库发现与状态回归；只创建临时仓库，不启动 AI CLI。
运行：.venv/bin/python -B -I tests/test_git_projects.py
--serve 为浏览器回归提供隔离页面和临时仓库。
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as S


class GitProjects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cwb-git-projects-')
        self.root = Path(self.tmp.name).resolve()
        self.project = self.root / '业务 平台'
        self.project.mkdir()
        self.old_conf = S.CONF_PATH
        S.CONF_PATH = str(self.root / 'config.json')

    def tearDown(self):
        S.CONF_PATH = self.old_conf
        self.tmp.cleanup()

    def git(self, path, *args, check=True):
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                   GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
        return subprocess.run(['git', '-C', str(path), *args], check=check, capture_output=True, text=True, env=env)

    def repo(self, name, commit=True):
        path = self.project / name
        path.mkdir(parents=True, exist_ok=True)
        self.git(path, 'init', '-b', 'main')
        self.git(path, 'config', 'core.hooksPath', '/dev/null')
        self.git(path, 'config', 'commit.gpgsign', 'false')
        self.git(path, 'config', 'user.name', 'Test')
        self.git(path, 'config', 'user.email', 'test@example.invalid')
        if commit:
            (path / 'sample.txt').write_text('base\n')
            self.git(path, 'add', '.')
            self.git(path, 'commit', '-m', 'initial')
        return path

    def status(self, path):
        return S.api_git_status({'cwd': str(path)})

    def repos(self):
        return S.api_git_repos({'cwd': str(self.project)})['repos']

    def test_discovery(self):
        web, api = self.repo('web'), self.repo('api')
        (web / 'src').mkdir()
        self.repo('node_modules/ignored')
        deep = self.repo('packages/deep')
        (self.project / 'alias').symlink_to(web, target_is_directory=True)
        self.assertEqual({r['cwd'] for r in self.repos()}, {str(web), str(api)})
        S.api_git_add_repo({'cwd': str(self.project), 'path': 'packages/deep'})
        S.api_git_add_repo({'cwd': str(self.project), 'path': str(deep)})
        self.assertEqual(len(self.repos()), 3)
        self.assertEqual(S.load_conf()['git_repos'][str(self.project)], [str(deep)])
        with self.assertRaises(ValueError):
            S.api_git_add_repo({'cwd': str(web), 'path': str(api)})

    def test_root_and_worktree(self):
        root = self.repo('.')
        child = self.repo('child')
        worktree = self.project / 'worktree'
        self.git(root, 'worktree', 'add', '-b', 'feature/worktree', str(worktree))
        self.assertTrue((worktree / '.git').is_file())
        self.assertEqual({r['cwd'] for r in self.repos()}, {str(root), str(child), str(worktree)})
        self.assertEqual(self.status(worktree)['branch'], 'feature/worktree')

    def test_status_groups_and_paths(self):
        repo = self.repo('web')
        (repo / 'sample.txt').write_text('staged\n')
        self.git(repo, 'add', 'sample.txt')
        (repo / 'sample.txt').write_text('unstaged\n')
        (repo / '新 文件.txt').write_text('one\ntwo\n')
        self.git(repo, 'add', '新 文件.txt')
        (repo / 'untracked.txt').write_text('new\n')
        (repo / 'src').mkdir()
        d = self.status(repo / 'src')
        self.assertEqual(d['top'], str(repo))
        self.assertEqual(d['counts'], {'files': 3, 'staged': 2, 'unstaged': 1, 'untracked': 1, 'conflicts': 0})
        f = {f['path']: f for f in d['files']}
        self.assertTrue(f['sample.txt']['staged'] and f['sample.txt']['unstaged'])
        self.assertEqual(f['新 文件.txt']['add'], '2')
        self.assertEqual(d['last_commit']['subject'], 'initial')
        self.assertIn('unstaged', S.api_git_diff({'cwd': str(repo), 'path': 'sample.txt'})['diff'])

    def test_unborn_and_detached(self):
        repo = self.repo('new', commit=False)
        (repo / 'first.txt').write_text('first\n')
        self.git(repo, 'add', 'first.txt')
        d = self.status(repo)
        self.assertEqual(d['branch'], 'main')
        self.assertTrue(d['unborn'])
        self.assertFalse(d['detached'])
        self.assertIsNone(d['last_commit'])
        self.assertIn('+first', S.api_git_diff({'cwd': str(repo), 'path': 'first.txt'})['diff'])
        (repo / 'first.txt').write_text('working tree\nsecond line\n')
        d = self.status(repo)
        self.assertTrue(d['files'][0]['staged'] and d['files'][0]['unstaged'])
        self.assertEqual(d['files'][0]['add'], '2')
        diff = S.api_git_diff({'cwd': str(repo), 'path': 'first.txt'})['diff']
        self.assertIn('+working tree', diff)
        self.assertNotIn('+first', diff)
        self.git(repo, 'commit', '-m', 'first')
        self.git(repo, 'checkout', '--detach')
        self.assertTrue(self.status(repo)['detached'])

    def test_conflict_aa(self):
        repo = self.repo('conflict')
        self.git(repo, 'checkout', '-b', 'other')
        (repo / 'same.txt').write_text('other\n')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-m', 'other')
        self.git(repo, 'checkout', 'main')
        (repo / 'same.txt').write_text('main\n')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-m', 'main')
        self.git(repo, 'merge', 'other', check=False)
        d = self.status(repo)
        self.assertEqual(d['counts']['conflicts'], 1)
        self.assertEqual(d['files'][0]['kind'], '冲突')
        self.assertEqual(d['files'][0]['x'] + d['files'][0]['y'], 'AA')

    def test_rename_and_limit(self):
        repo = self.repo('rename')
        self.git(repo, 'mv', 'sample.txt', '新 名称.txt')
        self.assertEqual(self.status(repo)['files'][0]['path'], '新 名称.txt')
        for i in range(405):
            (repo / ('new-%d' % i)).write_text('new\n')
        d = self.status(repo)
        self.assertEqual(d['counts']['files'], 406)
        self.assertEqual(len(d['files']), 400)
        self.assertEqual(d['more'], 6)

    def test_plain_directory(self):
        self.assertEqual(self.repos(), [])
        self.assertEqual(self.status(self.project), {'git': False})
        with self.assertRaises(ValueError):
            S.api_git_repos({'cwd': str(self.project / 'missing')})

    def test_upstream_and_read_error(self):
        repo = self.repo('web')
        self.git(repo, 'remote', 'add', 'origin', str(self.root / 'remote.git'))
        self.git(repo, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git(repo, 'branch', '--set-upstream-to=origin/main')
        (repo / 'sample.txt').write_text('next\n')
        self.git(repo, 'add', '.')
        self.git(repo, 'commit', '-m', 'next')
        d = self.status(repo)
        self.assertEqual((d['ahead'], d['behind'], d['upstream_name']), (1, 0, 'origin/main'))
        real_git = S.git
        def broken(cwd, *args, **kwargs):
            return (1, '', 'index unreadable') if args[0] == 'status' else real_git(cwd, *args, **kwargs)
        with patch.object(S, 'git', broken):
            with self.assertRaisesRegex(ValueError, 'index unreadable'):
                self.status(repo)
            self.assertEqual(self.repos()[0]['error'], 'index unreadable')


def serve():
    """浏览器测试只使用临时配置及 Git 接口；其他接口返回空数据，不启动 CLI。"""
    fx = GitProjects('test_discovery')
    fx.setUp()
    web, api = fx.repo('web'), fx.repo('api')
    deep = fx.repo('packages/deep')
    (web / 'sample.txt').write_text('web change\n')
    (api / 'sample.txt').write_text('api change\n')
    (api / 'api-only.txt').write_text('api change\n')
    original = dict(S.API)
    S.API = {name: (lambda b: {}) for name in original}
    for name in ('git-repos', 'git-add-repo', 'git-status', 'git-diff', 'git-commit', 'git-revert'):
        S.API[name] = original[name]
    projects = [{'cwd': str(fx.project), 'name': '业务平台', 'sessions': []},
                {'cwd': str(web), 'name': '单仓库', 'sessions': []}]
    S.API['projects'] = lambda b: {'projects': projects, 'home': str(fx.root), 'boot': S.BOOT,
                                 'models': {'default': '', 'list': []}, 'status': '', 'blockedCmds': []}
    S.API['prefs'] = lambda b: {'prefs': {}, 'cwd': str(fx.project)}
    S.API['turn-changes'] = lambda b: {'turns': [], 'all': {'files': []}}
    srv = S.ThreadingHTTPServer(('127.0.0.1', 0), S.Handler)
    srv.daemon_threads = True
    print(json.dumps({'port': srv.server_address[1], 'token': S.TOKEN, 'project': str(fx.project),
                      'web': str(web), 'api': str(api), 'deep': str(deep)}), flush=True)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        fx.tearDown()


if __name__ == '__main__':
    if '--serve' in sys.argv:
        serve()
    else:
        unittest.main()
