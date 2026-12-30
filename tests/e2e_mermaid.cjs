// 需要 Playwright 和 Edge：node tests/e2e_mermaid.cjs。只加载本地静态文件，不连接工作台后台。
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
    assert.equal(await page.evaluate(() => typeof window.mermaid), 'undefined');
    const diagram = 'flowchart TB\nA["项目"] -.->|可查看| B["李四"]\nstyle A fill:#dbeafe,stroke:#2563eb';
    await page.evaluate(source => {
      document.body.classList.remove('nosess', 'h-home');
      const text = ['mermaid\n' + source, 'Mermaid\nsequenceDiagram\nA->>B: 你好', 'mermaid\nflowchart TB\nB[', 'js\nlet x = 1;']
        .map(s => '```' + s + '\n```').join('\n\n');
      document.querySelector('#feed').replaceChildren(CWB.renderItem({id: 'test', k: 'text', text}));
    }, diagram);
    const blocks = page.locator('#feed pre');
    const flow = blocks.first(), img = flow.locator('img');
    await img.waitFor();
    await blocks.nth(1).locator('img').waitFor();
    await blocks.nth(2).getByText(/无法预览/).waitFor();
    assert.ok(await blocks.nth(2).locator('code').isVisible());
    assert.ok(await blocks.nth(3).locator('code.hljs').isVisible());
    assert.match(decodeURIComponent(await img.getAttribute('src')), /可查看/);
    await img.click();
    assert.ok(await page.locator('#lightbox').isVisible());
    await page.locator('#lightbox').click();
    await flow.getByText('复制').click();
    assert.equal(await page.evaluate(() => window.copied.trim()), diagram);
    await flow.getByText('源码').click();
    assert.ok(await img.isHidden() && await flow.locator('code').isVisible());
    await flow.getByText('图表').click();
    assert.ok(await img.isVisible() && await flow.locator('code').isHidden());
    console.log('通过：Mermaid 按需加载、流程图和时序图、放大、复制、源码切换、错误回退及普通代码高亮');
  } finally { await browser.close(); }
})();
