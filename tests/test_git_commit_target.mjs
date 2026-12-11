// node tests/test_git_commit_target.mjs；只记录发送，不启动 AI CLI。
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../static/ux-git.js', import.meta.url), 'utf8');
function setup(sessions = [], state = {}) {
  const calls = [], R = {gitCwd: '/project/api', gitProject: '/project'};
  const S = {cur: 'other', cwd: '/other', projects: [{cwd: '/project', sessions}], ...state};
  const C = {S, pane: {R}, esc: String, store: {get: () => null, set() {}}, renderSide() {},
    toggleProject() {}, refreshSide() {}, toast: message => calls.push(['error', message]),
    openGitReview: (cwd, project) => Object.assign(R, {gitCwd: cwd, gitProject: project}),
    openSession: async sid => { calls.push(['open', sid]); S.cur = sid; },
    api: async (name, body) => { calls.push([name, body.cwd]); return {sid: 'new', cwd: body.cwd}; },
    load: d => { S.cur = d.sid; S.cwd = d.cwd; },
    sendText: async text => { calls.push(['send', S.cur, text]); }};
  vm.runInNewContext(source, {window: {CWB: C}, document: {querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({dataset: {}})}, addEventListener() {}, setInterval() {}});
  return {C, S, R, calls};
}
const latest = {sid: 'latest', mtime: 20}, older = {sid: 'older', mtime: 10};
const archived = {sid: 'archived', mtime: 100, archived: true};
const worktree = {sid: 'worktree', mtime: 200, wt: 'feature'};
const prompt = '请检查仓库 /project/api 当前未提交的改动，写好提交说明后提交。不要推送。';

// 切换到所点击的项目，跳过归档及其他工作树；项目内保留当前对话。
let fx = setup([older, archived, worktree, latest]);
const root = fx.C.projectGit(fx.S.projects[0]);
root.onclick({stopPropagation() {}, target: {closest: () => ({dataset: {gitRepo: '/project/api'}})}});
assert.equal(fx.R.gitProject, '/project');
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, [['open', 'latest'], ['send', 'latest', prompt]]);
fx = setup([latest, older], {cur: 'older', cwd: '/project'});
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, [['send', 'older', prompt]]);
fx = setup([], {cur: 'fresh', cwd: '/project'});
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, [['send', 'fresh', prompt]]);
fx = setup([older], {cur: 'older', cwd: '/project'});
fx.R.gitCwd = ''; fx.R.gitProject = '';
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, [['send', 'older', prompt]]);

// 首页也能发送；没有可用对话时在所属项目创建，而不是在原项目创建。
fx = setup([latest], {cur: null, cwd: ''});
await fx.C.sendGitCommit('/project/api');
assert.equal(fx.calls.at(-1)[1], 'latest');
fx = setup([archived, worktree]);
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, [['new', '/project'], ['send', 'new', prompt]]);

// 同一仓库可以显示在不同项目下，仍按点击来源选择项目。
fx = setup([latest]);
fx.S.projects.push({cwd: '/project/api', sessions: [{sid: 'nested', mtime: 30}]});
await fx.C.sendGitCommit('/project/api');
assert.equal(fx.calls.at(-1)[1], 'latest');

// 工作树单独匹配，缺少对话时在工作树目录创建。
fx = setup([latest, worktree]);
await fx.C.sendGitCommit('/project/.claude/worktrees/feature');
assert.equal(fx.calls.at(-1)[1], 'worktree');
fx = setup([latest]);
await fx.C.sendGitCommit('/project/.claude/worktrees/feature');
assert.deepEqual(fx.calls[0], ['new', '/project/.claude/worktrees/feature']);
fx = setup([latest], {projects: [{cwd: '/project/.claude/worktrees/feature', sessions: [latest]}]});
fx.R.gitProject = '/project/.claude/worktrees/feature';
await fx.C.sendGitCommit('/project/.claude/worktrees/feature');
assert.equal(fx.calls.at(-1)[1], 'latest');

// 打开失败、用户中途切换或重复点击均不能误发。
fx = setup([latest]);
fx.C.openSession = async () => {};
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, []);
fx = setup([]);
fx.C.api = async () => { fx.S.cur = 'switched'; return {sid: 'new', cwd: '/project'}; };
await fx.C.sendGitCommit('/project/api');
assert.deepEqual(fx.calls, []);
fx = setup([latest]);
await Promise.all([fx.C.sendGitCommit('/project/api'), fx.C.sendGitCommit('/project/api')]);
assert.equal(fx.calls.filter(c => c[0] === 'send').length, 1);
console.log('通过：项目对话选择、首页新建、工作树隔离、打开失败与重复点击保护');
