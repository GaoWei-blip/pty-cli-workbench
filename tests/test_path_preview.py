"""文件路径解析回归：Markdown 锚点不当作文件名，真实目录名里的 # 保留。运行：.venv/bin/python -I tests/test_path_preview.py"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as S


class PathPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='cwb-path-preview-')
        self.root = Path(self.tmp.name).resolve()
        self.file = self.root / 'a.md'
        self.file.write_text('# 标题\n\n正文\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_markdown_anchor_is_stripped(self):
        for suffix in ('#xxx', '#统一资源权限114', '#report-generation-service', '#section-1', '#L12-L20', '#%E4%B8%AD%E6%96%87', '#'):
            with self.subTest(suffix=suffix):
                self.assertEqual(S.resolve_path(str(self.file) + suffix, str(self.root)), str(self.file))
                self.assertEqual(S.resolve_path('a.md' + suffix, str(self.root)), str(self.file))
                self.assertEqual(S.resolve_path('file://' + str(self.file) + suffix, str(self.root)), str(self.file))
                for path in (str(self.file), 'a.md', self.file.as_uri()):
                    d = S.api_preview({'path': path + suffix, 'cwd': str(self.root)})
                    self.assertEqual((d['kind'], d['name'], d['text']), ('md', 'a.md', '# 标题\n\n正文\n'))

    def test_hash_in_directory_is_preserved(self):
        folder = self.root / 'release#2026'
        folder.mkdir()
        path = folder / 'b.md'
        path.write_text('ok\n', encoding='utf-8')
        self.assertEqual(S.resolve_path(str(path), str(self.root)), str(path))
        self.assertEqual(S.resolve_path('release#2026/b.md', str(self.root)), str(path))
        self.assertEqual(S.resolve_path('release#2026/b.md#中文锚点', str(self.root)), str(path))

    def test_nested_markdown_link_preview(self):
        folder = self.root / 'doc'
        folder.mkdir()
        path = folder / 'integration.md'
        path.write_text('# 集成配置\n', encoding='utf-8')
        d = S.api_preview({'path': 'doc/integration.md#统一资源权限114', 'cwd': str(self.root)})
        self.assertEqual((d['path'], d['kind'], d['text']), (str(path), 'md', '# 集成配置\n'))


if __name__ == '__main__':
    unittest.main()
