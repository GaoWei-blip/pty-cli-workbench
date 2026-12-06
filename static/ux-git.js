(() => {
'use strict';
const C = window.CWB;
const {S, esc, store} = C;
const cache = new Map(), TTL = 20000;
const inside = (path, parent) => path === parent || path.startsWith(parent.replace(/\/$/, '') + '/');
const selectedKey = cwd => 'git.selected.' + cwd;
const expandedKey = cwd => 'git.expanded.' + cwd;
const hosts = () => [...document.querySelectorAll('[data-git-project]')];
const entry = cwd => {
  if (!cache.has(cwd)) cache.set(cwd, {repos: null, at: 0, error: '', pending: null});
  return cache.get(cwd);
};
function currentProject() {
  return (S.projects || []).filter(p => !p.hidden && (inside(S.cwd || '', p.cwd) || (p.sessions || []).some(s => s.sid === S.cur)))
    .sort((a, b) => b.cwd.length - a.cwd.length)[0];
}
C.sessionGitCwd = () => {
  const p = currentProject(), repos = p && entry(p.cwd).repos;
  if (!repos || !repos.length) return S.cwd;
  const match = repos.filter(r => inside(S.cwd || '', r.cwd)).sort((a, b) => b.cwd.length - a.cwd.length)[0];
  if (match) return match.cwd;
  if (S.cwd !== p.cwd) return S.cwd;  // 独立 worktree 等会话目录始终按自己的仓库读取
  return (repos.find(r => r.cwd === store.get(selectedKey(p.cwd))) || repos[0]).cwd;
};
function status(r) {
  if (r.error) return '状态不可用';
  const n = r.counts || {};
  if (n.conflicts) return '冲突 ' + n.conflicts;
  return n.files ? n.files + ' 项改动' : r.unborn ? '暂无提交' : '干净';
}
function sync(r) {
  if (r.error) return '';
  const parts = [r.ahead ? '↑' + r.ahead : '', r.behind ? '↓' + r.behind : ''].filter(Boolean);
  return parts.join(' ') || (r.upstream ? '' : '未关联上游');
}
function repoButton(p, r, single) {
  const active = C.pane.R.tab === 'review' && !document.querySelector('#rpane').hidden && C.reviewCwd() === r.cwd;
  const rel = r.rel && r.rel !== '.' && r.rel !== '..' && !r.rel.startsWith('../') ? r.rel : r.name;
  const name = single ? '' : `<span class="git-repo-name">${esc(rel)}</span>`;
  const detail = [r.branch, sync(r)].filter(Boolean).join(' · ');
  return `<button type="button" class="git-repo${single ? ' single' : ''}${active ? ' selected' : ''}" data-git-repo="${esc(r.cwd)}" aria-pressed="${active}" title="${esc(r.cwd + (r.error ? '\n' + r.error : '\n同步信息基于上次拉取'))}">` +
    `<span class="git-repo-top"><span class="git-branch-icon" aria-hidden="true">⎇</span>${name}${single ? `<span class="git-branch">${esc(r.branch || r.name)}</span>` : ''}<span class="git-repo-status${r.counts && r.counts.conflicts ? ' conflict' : ''}">${esc(status(r))}</span></span>` +
    (single ? (sync(r) ? `<span class="git-repo-sync">${esc(sync(r))}</span>` : '') : `<span class="git-repo-detail">${esc(detail)}</span>`) + '</button>';
}
function draw(root) {
  const p = (S.projects || []).find(p => p.cwd === root.dataset.gitProject);
  if (!p) return;
  const st = entry(p.cwd), repos = st.repos;
  root.hidden = !!repos && !repos.length && !st.error;
  if (st.error) { root.innerHTML = `<button type="button" class="git-retry" data-git-refresh title="${esc(st.error)}">Git 状态读取失败 · 重试</button>`; return; }
  if (!repos) { root.innerHTML = '<span class="git-hint">读取 Git 仓库…</span>'; return; }
  if (!repos.length) { root.innerHTML = ''; return; }
  if (repos.length === 1) { root.innerHTML = repoButton(p, repos[0], true); return; }
  const expanded = store.get(expandedKey(p.cwd), true), dirty = repos.filter(r => r.counts && r.counts.files).length;
  const errors = repos.filter(r => r.error).length;
  root.innerHTML = `<button type="button" class="git-fold" data-git-fold aria-expanded="${expanded}"><span aria-hidden="true">${expanded ? '▾' : '▸'}</span> Git 仓库 ${repos.length}` +
    `${dirty ? ` · ${dirty} 个有改动` : ''}${errors ? ` · ${errors} 个不可用` : ''}</button>` +
    (expanded ? `<div class="git-repos">${repos.map(r => repoButton(p, r, false)).join('')}</div>` : '');
}
function drawHosts(cwd) {
  hosts().filter(root => !cwd || root.dataset.gitProject === cwd).forEach(draw);
  for (const project of document.querySelectorAll('.proj[data-project-cwd]')) {
    const row = project.querySelector('.prow');
    row.querySelector('.git-conflict-badge')?.remove();
    if (project.classList.contains('open')) continue;
    const conflicts = (cache.get(project.dataset.projectCwd)?.repos || []).reduce((n, r) => n + (r.counts?.conflicts || 0), 0);
    if (conflicts) {
      const badge = document.createElement('span'); badge.className = 'git-conflict-badge';
      badge.textContent = '冲突 ' + conflicts; row.querySelector('.pname').after(badge);
    }
  }
}
C.refreshGitSidebar = () => drawHosts();
C.gitStatusLoaded = d => {
  if (!d.git) return;
  for (const st of cache.values()) for (const repo of st.repos || []) if (repo.cwd === d.top) {
    for (const key of ['branch', 'detached', 'unborn', 'ahead', 'behind', 'upstream', 'counts']) repo[key] = d[key];
    delete repo.error;
  }
  drawHosts();
};
async function refresh(cwd, force = false) {
  const st = entry(cwd);
  if (st.pending) return st.pending;
  if (!force && Date.now() - st.at < TTL) return;
  st.pending = (async () => {
    try {
      const d = await C.api('git-repos', {cwd});
      if (!Array.isArray(d.repos)) throw new Error('仓库列表读取失败');
      st.repos = d.repos; st.error = '';
      if (currentProject()?.cwd === cwd && C.refreshGitReview) C.refreshGitReview();
    } catch (e) { st.error = e.message; }
    finally { st.at = Date.now(); st.pending = null; drawHosts(cwd); }
  })();
  return st.pending;
}
async function refreshVisible(force = false) {
  if (document.hidden) return;
  const paths = new Set(hosts().map(root => root.dataset.gitProject));
  const p = currentProject(); if (p) paths.add(p.cwd);
  // 逐项目读取，避免同时展开很多项目时瞬间启动大量 git 子进程。
  for (const cwd of paths) await refresh(cwd, force);
}
async function addRepo(p) {
  const path = await C.askText('添加项目内的 Git 仓库（相对项目路径或完整路径）', '');
  if (!path || !path.trim()) return;
  try {
    const d = await C.api('git-add-repo', {cwd: p.cwd, path: path.trim()});
    await refresh(p.cwd, true);
    C.toggleProject(p.cwd, true); C.renderSide();
    selectRepo(p.cwd, d.cwd);
  } catch (e) { C.toast(e.message); }
}
function selectRepo(project, cwd) {
  store.set(selectedKey(project), cwd);
  C.openGitReview(cwd);
  drawHosts();
}
C.projectGit = p => {
  const root = document.createElement('div'); root.className = 'project-git'; root.dataset.gitProject = p.cwd;
  draw(root);
  root.onclick = e => {
    const b = e.target.closest('button'); if (!b) return;
    e.stopPropagation();
    if (b.dataset.gitRepo) selectRepo(p.cwd, b.dataset.gitRepo);
    else if (b.hasAttribute('data-git-fold')) { store.set(expandedKey(p.cwd), !store.get(expandedKey(p.cwd), true)); draw(root); root.querySelector('[data-git-fold]')?.focus(); }
    else if (b.hasAttribute('data-git-refresh')) refresh(p.cwd, true);
  };
  return root;
};
const menuExtra = C.projectMenuExtra;
C.projectMenuExtra = p => [...(menuExtra ? menuExtra(p) : []),
  {label: '查看 Git 仓库', fn: async () => {
    await refresh(p.cwd, true);
    const repos = entry(p.cwd).repos || [];
    if (!repos.length) { C.toast(entry(p.cwd).error || '项目本身和下一级目录没有 Git 仓库，可手动添加更深层的仓库'); return; }
    C.toggleProject(p.cwd, true); C.renderSide();
    selectRepo(p.cwd, (repos.find(r => r.cwd === store.get(selectedKey(p.cwd))) || repos[0]).cwd);
  }},
  {label: '刷新 Git 状态', fn: () => refresh(p.cwd, true)},
  {label: '添加 Git 仓库…', fn: () => addRepo(p)}];
let timer;
function soon(force = false) { clearTimeout(timer); timer = setTimeout(() => refreshVisible(force), 150); }
for (const [name, fn] of [['onSide', () => { drawHosts(); soon(); }], ['onLoad', () => soon()],
  ['onEvent', ev => { if (ev.type === 'sessions' || (ev.type === 'items' && (ev.patch || []).some(x => x.done))) soon(true); }]]) {
  const previous = C[name];
  C[name] = (...args) => { try { return previous && previous(...args); } finally { fn(...args); } };
}
addEventListener('focus', () => soon(true));
document.addEventListener('visibilitychange', () => { if (!document.hidden) soon(true); });
setInterval(() => refreshVisible(), TTL);
C.renderSide();
})();
