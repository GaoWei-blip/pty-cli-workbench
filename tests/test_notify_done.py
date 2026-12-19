"""回复完成通知：只认整轮 turn 结束，不把授权弹窗等短暂 busy=false 当成完成。
直接抽取 app.js / ux-j.js 的实际处理函数，用 node 验证状态序列。运行：.venv/bin/python -I tests/test_notify_done.py
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JS = r"""
const fs = require('fs'), path = require('path'), assert = require('node:assert/strict');
const root = process.argv[1];
const app = fs.readFileSync(path.join(root, 'static/app.js'), 'utf8');
const ux = fs.readFileSync(path.join(root, 'static/ux-j.js'), 'utf8');
function between(src, start, end) {
  const a = src.indexOf(start), b = src.indexOf(end, a);
  assert.ok(a >= 0 && b > a, '找不到被测代码：' + start);
  return src.slice(a, b);
}
const sideFn = between(app, 'function setSideFlags(', '\nfunction hook(');
const alwaysFn = between(ux, "chain('onEvent', ev => {", '\n});') + '\n});';
const active = {alive: true, busy: true, turn: true};
const waiting = {alive: true, busy: false, turn: true};
const done = {alive: true, busy: false, turn: false};

function runSide(seq, focused = false) {
  const notes = [], S = {busyMap: {}, turnMap: {}};
  const document = {hasFocus: () => focused};
  function notifyLocal(...a) { notes.push(a); }
  function sessTitle() { return '对话'; }
  function findSession() { return null; }
  function refreshSide() {}
  eval(sideFn);
  for (const st of seq) setSideFlags('s', st);
  return notes;
}

function runAlways(seq) {
  const notes = [], S = {turnMap: {}};
  const document = {hasFocus: () => true};
  const C = {sessTitle: () => '对话'};
  let listener;
  function pref() { return 'always'; }
  function chain(name, fn) { listener = fn; }
  function sysNotify(...a) { notes.push(a); }
  eval(alwaysFn);
  for (const st of seq) {
    listener({type: 'runner', sid: 's', state: st});
    S.turnMap.s = !!st.turn;  // app.js 的 setSideFlags 随后更新上一次回合状态
  }
  return notes;
}

for (const run of [runSide, runAlways]) {
  assert.equal(run([active, waiting, active, waiting]).length, 0, '回合中的 busy 抖动不能通知');
  assert.equal(run([active, waiting, waiting, done]).length, 1, '等待后即使没再出现 busy，真正结束仍要通知');
  assert.equal(run([active, done, done]).length, 1, '同一轮只通知一次');
  assert.equal(run([done]).length, 0, '打开时已空闲不能通知');
}
assert.equal(runSide([active, done], true).length, 0, '普通模式前台不通知');
console.log('全部通过：回复完成只看 turn 结束；普通模式与总是模式行为一致');
"""


def main():
    node = shutil.which('node')
    if not node:
        print('没有 node，跳过')
        return
    p = subprocess.run([node, '-e', JS, ROOT], capture_output=True, text=True, timeout=20)
    if p.stdout:
        print(p.stdout, end='')
    if p.returncode:
        print(p.stderr, file=sys.stderr)
        sys.exit(p.returncode)


if __name__ == '__main__':
    main()
