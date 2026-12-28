// node tests/test_file_chips.cjs；使用前端实际的 marked 扩展和附件编解码，不启动 CLI。
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const {marked} = require('../static/vendor/marked.min.js');
const src = fs.readFileSync(require.resolve('../static/app.js'), 'utf8');
const part = (from, to) => src.slice(src.indexOf(from), src.indexOf(to));
const ctx = {marked, window: {marked}, S: {atts: []}, renderAtts() {}, fileUrl: p => 'img:' + p};
vm.runInNewContext([
  part('const esc =', 'const sleep ='),
  part('const MATH_BLOCK =', '/* 11-23：正文里'),
  part('function messageText(', 'function renderAtts('),
  part('function addPaths(', 'const pasteCbs ='),
].join('\n'), ctx);

const doc = '/Users/test/附件1：技术方案模板.docx';
const copy = '/tmp/.run/uploads/20261228/142113-6a53-合同 & 报价.pdf';
ctx.addPaths([doc, '/tmp/图.png', copy]);
const text = ctx.messageText('请填写', ctx.S.atts);
assert.equal(text, `请填写\n@${doc}\n@"${copy}"`);
assert.equal(ctx.messageText('', [ctx.S.atts[0]]), '@' + doc);
const draft = ctx.draftParts(text);
assert.equal(draft.text, '请填写');
assert.deepEqual(Array.from(draft.atts, a => a.path), [doc, copy]);
assert.equal(draft.atts[1].name, '合同 & 报价.pdf');
assert.equal(ctx.messageText(draft.text, draft.atts), text);
const html = ctx.userHtml(`@${doc}\n\n<示例> @同事 @"${copy}"`);
assert.equal((html.match(/class="path file-chip"/g) || []).length, 2);
assert.ok(html.includes('&lt;示例&gt; @同事') && html.includes('>合同 &amp; 报价.pdf</span>'));
assert.ok(!html.includes('@/Users'));

const cite = `:codex-file-citation{path="${doc}" purpose="output"}`;
const reply = ctx.md(`已完成：${cite}\n\n:${cite}`);
assert.equal(reply.split(`data-path="${doc}"`).length, 3);
assert.ok(!reply.includes('codex-file-citation'));
assert.ok(!ctx.md('`' + cite + '`\n\n```\n' + cite + '\n```').includes('file-chip'));
assert.ok(!ctx.md(':codex-file-citation{path="/tmp/<img>.txt"}').includes('<img>'));
console.log('通过：文件标签、混合附件、撤回、Codex 文件引用及代码转义');
