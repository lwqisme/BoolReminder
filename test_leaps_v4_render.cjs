const assert = require('node:assert/strict');
const fs = require('node:fs');
const {html} = require('./web/static/leaps_ga_v4.js');
const reports = JSON.parse(fs.readFileSync(0, 'utf8')).map(r => html(r, 2500));
const [empty, passed, failed] = reports;
for (const h of reports) {
    assert(!/undefined|NaN|<img|onclick|存为预设|\[object Object\]/.test(h));
    assert.equal(h.match(/class="v4-row"/g).length, 15);
    for (const term of ['买点','买多少','怎么卖','模拟','筛选条件','行情和日期','组里','种子','分数']) assert(h.includes(term), term);
}
assert(empty.includes('没买入') && empty.includes('不排名') && empty.includes('&lt;img onerror=bad&gt;'));
assert(!empty.includes('这次选中的规则'));
assert(passed.includes('通过本次检验') && passed.includes('这次选中的规则') && passed.includes('时间留出'));
assert(failed.includes('未通过检验') && failed.includes('试算用的规则'));
