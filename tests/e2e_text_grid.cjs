// 需要 Playwright 和 Edge：node tests/e2e_text_grid.cjs。只加载本地静态文件，不连接工作台后台。
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('playwright');

(async () => {
  const browser = await chromium.launch({channel: 'msedge'});
  try {
    const page = await browser.newPage();
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.pathname.startsWith('/static/')) return route.fulfill({path: path.join(__dirname, '..', url.pathname)});
      return route.fulfill({json: {projects: []}});
    });
    await page.addInitScript(() => {
      window.EventSource = class {};
      Object.defineProperty(navigator, 'clipboard', {value: {writeText: t => window.copied = t}});
    });
    await page.goto('http://localhost/static/index.html');
    await page.waitForFunction(() => window.CWB?.S.booted);
    const row = (label, cols) => '│ ' + label + ' '.repeat(51 - cols) + '│';
    const source = ['┌' + '─'.repeat(52) + '┐', row('分享项目', 8), row('河北张北风电场项目', 18),
      row('🔍 输入姓名或工号搜索用户', 25), row('张三（我）   可查看 ▼', 21), row('👩‍💻 AI 项目', 10),
      row('链接 <a> & e\u0301', 12), '└' + '─'.repeat(52) + '┘'].join('\n');
    await page.evaluate(source => {
      document.body.classList.remove('nosess', 'h-home');
      CWB.S.cur = 'test';
      const block = (lang, s) => '```' + lang + '\n' + s + '\n```';
      const text = [block('text', source), block('', '+----+\n|中文|\n+----+'), block('plaintext', '╭──╮\n│中│\n╰──╯'),
        block('js', '// ┌──┐\n// └──┘'), block('text', '普通文本\n只有一条 ───'), block('text', '┌──┐\n└──┘\n' + 'x'.repeat(20000))].join('\n\n');
      const tl = document.createElement('div'); tl.className = 'tl';
      tl.append(CWB.renderItem({id: 'test', k: 'text', text}));
      document.querySelector('#feed').replaceChildren(tl);
    }, source);
    const grid = page.locator('#feed code.text-grid').first();
    assert.equal(await page.locator('#feed code.text-grid').count(), 3);
    assert.equal(await grid.textContent(), source + '\n');
    assert.equal(await grid.locator('a').count(), 0);
    assert.equal(await page.locator('#feed code.language-js.hljs').count(), 1);
    const edges = code => {
      const walker = document.createTreeWalker(code, NodeFilter.SHOW_TEXT);
      const positions = [], range = document.createRange();
      for (let n; (n = walker.nextNode());) {
        const i = n.data.length - 1;
        if (!/[┐│┘]/.test(n.data[i])) continue;
        range.setStart(n, i); range.setEnd(n, i + 1);
        positions.push(range.getBoundingClientRect().x);
      }
      return positions;
    };
    for (const font of ['s', 'l', 'm']) {
      await page.evaluate(v => document.documentElement.dataset.font = v, font);
      const x = await grid.evaluate(edges);
      assert.equal(x.length, 8);
      assert.ok(Math.max(...x) - Math.min(...x) < 1, `字号 ${font} 边框错位: ${x}`);
    }
    await page.locator('#feed .code-hd .cp').first().click();
    assert.equal(await page.evaluate(() => window.copied), source + '\n');
    await page.keyboard.press('Meta+f');
    await page.locator('#fdQ').fill('AI 项目');
    await page.locator('#fdQ').press('Enter');
    assert.equal(await page.locator('.fd-n').textContent(), '1/1');
    await page.keyboard.press('Escape');
    await grid.evaluate(c => c.closest('.md').style.width = '280px');
    assert.ok(await grid.evaluate(c => c.scrollWidth > c.clientWidth && getComputedStyle(c).overflowX === 'auto' && getComputedStyle(c).whiteSpace === 'pre'));
    await page.evaluate(() => document.querySelector('#expBtn').click());
    const download = page.waitForEvent('download');
    await page.getByText('导出为网页', {exact: true}).click();
    const html = require('node:fs').readFileSync(await (await download).path(), 'utf8');
    const exported = await browser.newPage();
    await exported.setContent(html);
    const x = await exported.locator('code.text-grid').first().evaluate(edges);
    assert.ok(x.length === 8 && Math.max(...x) - Math.min(...x) < 1);
    console.log('通过：多字号边框对齐、组合表情、原文复制、跨段查找、横向滚动、代码高亮、超大文本回退和 HTML 导出');
  } finally { await browser.close(); }
})();
