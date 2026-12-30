const assert = require('node:assert/strict');
const fs = require('node:fs');
const {html} = require('./web/static/leaps_ga_v4.js');
const favorites = require('./web/static/leaps_ga_favorites.js');
const id = '4.0~100~40~15~touch~20~100~40~90~80~50~10~10';
const rule = favorites.decode(id);
assert.equal(rule.params.stage2_sell,50);
assert.equal(rule.params.entry_mode,'touch');
assert.equal(favorites.encode(rule.params,{...rule,total_capital:8888,symbols:['QQQ.US']}),id);
assert.equal(favorites.decode(id.replace('4.0','4.1')).algorithm_version,'leaps-v4.1');
for (const bad of [id+'~10',null,'',id.replace('touch','<img>'),id.replace('touch','constructor'),
    id.replace('4.0','5.0'),id.replace('4.0~100~40','4.1~100~20'),id.replace('~20~','~90~'),
    id.replace('~50~','~NaN~'),id.replace('~15~','~Infinity~'),id.replace('~20~','~2.5~')]) {
    assert.equal(favorites.decode(bad),null);
}
assert.deepEqual(favorites.tickers('nvda，aapl.us、 NVDA QQQ'),['NVDA.US','AAPL.US','QQQ.US']);
assert.deepEqual(favorites.tickers('QQQ 0700.HK'),[]);
assert.deepEqual(favorites.tickers('<img>'),[]);
const reports = JSON.parse(fs.readFileSync(0, 'utf8')).map(r => html(r, 2500));
const [empty, passed, failed] = reports;
for (const h of reports) {
    assert(!/undefined|NaN|<img|onclick|存为预设|\[object Object\]/.test(h));
    assert.equal(h.match(/class="v4-row"/g).length, 15);
    assert.equal(h.match(/data-fav="save"/g).length, h.includes('时间留出') ? 19 : 18);
    assert(h.includes('程序自动选参') && h.includes('class="v4-history"><details><summary>'));
    assert(!h.includes('W1') && !h.includes('每次平均收益') && h.includes('第 1 段 · '));
    for (const match of h.matchAll(/data-rule="([^"]+)" data-origin="([^"]+)"/g)) {
        assert(favorites.decode(match[1]));
        const src = JSON.parse(decodeURIComponent(match[2]));
        assert(src.start && src.end && src.capital>0 && src.symbols.length>0);
    }
    for (const term of ['买点','买多少','怎么卖','模拟','筛选条件','行情和日期','组里','种子','分数']) assert(h.includes(term), term);
}
assert(empty.includes('没买入') && empty.includes('不排名') && empty.includes('&lt;img onerror=bad&gt;'));
assert(!empty.includes('这次选中的规则'));
assert(passed.includes('通过本次检验') && passed.includes('这次选中的规则') && passed.includes('时间留出'));
assert(failed.includes('未通过检验') && failed.includes('试算用的规则'));
