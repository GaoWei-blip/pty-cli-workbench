// 12-01：app.js 里的公式（KaTeX）和中文加粗扩展。由 test_md_math.py 调用：node md_math.cjs <仓库目录>，输出 JSON
global.window = global;
const path = require('path'), fs = require('fs'), R = process.argv[2];
global.marked = require(path.join(R, 'static/vendor/marked.min.js')).marked;
global.katex = require(path.join(R, 'static/vendor/katex/katex.min.js'));
global.esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const src = fs.readFileSync(path.join(R, 'static/app.js'), 'utf8');
const a = src.indexOf('/* 12-01：公式'), b = src.indexOf('/* 11-23：agy（Antigravity）');
if (a < 0 || b < a) throw new Error('app.js 里找不到公式扩展');
eval(src.slice(a, b).replace(/^const /gm, 'var '));
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = cases.map(c => {
  const h = marked.parse(c);
  return {katex: (h.match(/class="katex"/g) || []).length, display: (h.match(/katex-display/g) || []).length,
    error: /katex-error/.test(h), strong: (h.match(/<strong>[^<]*/g) || []).map(x => x.slice(8)),
    dollar: /\$/.test(h.replace(/<code>[\s\S]*?<\/code>/g, '')), stars: /\*\*/.test(h)};
});
process.stdout.write(JSON.stringify(out));
