"""12-02 单元测试：回复生成中的实时预览（server.live_text）——从终端屏幕取正在出的正文。
- CLI 2.1+ 回复过程中的简报行“⏺ 正文 · summary”：末尾的 summary 标签是 CLI 的界面文字，不进预览
- 正文后空一行、接着是进行中的工具（“  说明文字”＋“⎿ 命令”，没有 ⏺）：正文到空行为止，不因为看到 ⎿ 就整段不显示
- ⏺ 下面紧跟 ⎿ 的仍是工具块，不当正文
运行：.venv/bin/python -I tests/test_live_text.py
"""
import os
import shutil
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix='cwb-live-')
os.environ.update(CWB_DATA_DIR=os.path.join(TMP, 'data'), CWB_PORT='47964')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server as S  # noqa: E402

FAIL = []


def check(cond, msg):
    print(('通过 ' if cond else '失败 ') + msg, flush=True)
    if not cond:
        FAIL.append(msg)


def screen(**rows):
    lines = [''] * 50
    for k, v in rows.items():
        lines[int(k[1:])] = v
    return lines


def main():
    # 实录（12-02）：简报行 + 排队的消息 + 进行中的工具
    ls = screen(l24='  ⎿ \xa0(timeout 6m 40s)', l25='  ⎿ \xa0Allowed by auto mode',
                l27='⏺ 两个 T 接用例已通过（场景已改为 B 偏离干线 3000',
                l28='  m）。接下来同时验证复用该场景的价格一致性测试，并试验备选站址用例的新场景。 ·\xa0summary',
                l30='  Tabulate overhead vs cable per-km prices by circuit load',
                l31='  ⎿  $ LC_ALL=en_US.UTF-8 python -', l32="     2>/dev/null <<'EOF'",
                l39='❯ http://example/#/batch', l40='  ⎿  Queued · ctrl+x ctrl+s to send now',
                l42='✢ Flummoxing… (7m 47s · ↓ 14.1k tokens)', l46='❯\xa0Press up to edit queued messages')
    t = S.live_text(ls, 46, cols=150)
    check(t.startswith('两个 T 接用例已通过') and t.endswith('新场景。') and 'summary' not in t and 'Tabulate' not in t,
          f'简报行：去掉末尾的 · summary 标签，后面进行中的工具（说明文字＋⎿ 命令）不算正文（{t!r}）')
    check('3000 m）。接下来' in t and '\n' not in t, f'中文整句被 CLI 挪到下一行的折行接回去（{t!r}）')
    ls = screen(l3='⏺ 先跑测试，再看结果。 ·\xa0summary', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == '先跑测试，再看结果。', f'单行简报：只去标签（{t!r}）')
    ls = screen(l3='⏺ 先看一下文件。', l5='  Read the config', l6='  ⎿  Reading…', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == '先看一下文件。', f'普通正文后接进行中的工具：正文照常显示（{t!r}）')
    ls = screen(l3='⏺ Bash(ls -la)', l4='  ⎿  Running…', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == '', f'⏺ 紧跟 ⎿ 的工具块不当正文（{t!r}）')
    ls = screen(l3='⏺ 第一段。', l5='  第二段还在写', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == '第一段。\n\n第二段还在写', f'多段正文照常（{t!r}）')
    ls = screen(l3='⏺ 结论如下：', l4='  - 第一点', l5='  - 第二点', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == '结论如下：\n- 第一点\n- 第二点', f'短行后面的列表项不接回去（{t!r}）')
    ls = screen(l3='⏺ The quick brown fox jumps over the lazy dog and keeps running across the wide field until', l4='  it stops.', l8='❯\xa0')
    t = S.live_text(ls, 8, cols=150)
    check(t == 'The quick brown fox jumps over the lazy dog and keeps running across the wide field until it stops.', f'英文写满一行的折行照旧接回去（{t!r}）')
    shutil.rmtree(TMP, ignore_errors=True)
    print('\n全部通过' if not FAIL else f'\n失败 {len(FAIL)} 项：' + '；'.join(FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == '__main__':
    main()
