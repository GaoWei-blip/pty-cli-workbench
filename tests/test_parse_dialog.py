"""单元测试：server.parse_dialog 识别 Claude Code v2.1.337 启动引导屏与常规弹窗。
运行：.venv/bin/python -I tests/test_parse_dialog.py
"""
import os
import shutil
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix='cwb-dlg-')
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47966')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server as S  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


def main():
    # 1. Claude Code v2.1.337 主题选择屏（光标在 ✔ 行）
    theme1 = [
        'Welcome to Claude Code v2.1.337',
        '',
        " Let's get started.",
        ' Choose the text style that looks best with your terminal',
        ' To change this later, run /theme',
        '',
        ' ❯ ✔ Auto (match terminal)',
        '     Dark mode',
        '     Light mode',
        '     Dark mode (colorblind-friendly)',
        '     Light mode (colorblind-friendly)',
        '     Dark mode (ANSI colors only)',
        '     Light mode (ANSI colors only)',
        '',
        '  Syntax theme: Monokai Extended (ctrl+t to disable)',
    ]
    d = S.parse_dialog(theme1)
    check(d and len(d['options']) == 7 and d['cur'] == 0 and d['options'][0]['label'] == '✔ Auto (match terminal)'
          and d['options'][1]['label'] == 'Dark mode',
          f'主题选择屏（光标在 ✔ 行）：识别全部 7 个选项（{d and len(d["options"])}）')

    # 2. 主题选择屏（光标移到非 ✔ 行）
    theme2 = list(theme1)
    theme2[6] = '   ✔ Auto (match terminal)'
    theme2[7] = ' ❯   Dark mode'
    d2 = S.parse_dialog(theme2)
    check(d2 and len(d2['options']) == 7 and d2['cur'] == 1 and d2['options'][1]['label'] == 'Dark mode',
          f'主题选择屏（光标移到未勾选行）：识别全部 7 个选项且 cur=1（{d2 and (len(d2["options"]), d2["cur"])}）')

    # 3. 安全提示单步确认屏（Press Enter to continue，没有 ❯）
    sec = [
        'Welcome to Claude Code v2.1.337',
        '',
        ' Security notes:',
        ' 1. Claude can make mistakes.',
        '    You are responsible for Claude actions.',
        ' 2. Due to prompt injection risks, only use it with code you trust',
        '',
        ' Press Enter to continue',
    ]
    d3 = S.parse_dialog(sec)
    check(d3 and len(d3['options']) == 1 and d3['cur'] == 0 and 'Security notes' in d3['text'],
          f'安全提示屏（Press Enter to continue）：生成单步确认弹窗（{d3 and d3["options"]}）')

    # 4. 常规信任文件夹弹窗不受影响
    trust = [
        ' Accessing workspace:',
        ' /Users/example/proj',
        ' Quick safety check: Is this a project you trust?',
        ' ❯ No, exit',
        '   Yes, I trust this folder',
        ' Enter to confirm · Esc to cancel',
    ]
    d4 = S.parse_dialog(trust)
    check(d4 and d4['kind'] == 'trust' and len(d4['options']) == 2 and d4['cur'] == 0,
          f'信任文件夹弹窗照常识别（{d4 and (d4["kind"], len(d4["options"]))}）')

    # 5. 普通无弹窗画面返回 None
    check(S.parse_dialog(['hello world', 'ordinary output']) is None, '普通输出画面返回 None')

    shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
