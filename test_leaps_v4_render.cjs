const assert = require('node:assert/strict');
const fs = require('node:fs');
const {html,review} = require('./web/static/leaps_ga_v4.js');
const favorites = require('./web/static/leaps_ga_favorites.js');
const archive = require('./web/static/leaps_ga_archive.js');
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
const raw = JSON.parse(fs.readFileSync(0, 'utf8'));
const reports = raw.map(r => html(r, 2500));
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

// Exercise every candidate and view. The presentation cannot change the selection order.
for (const result of raw) {
    const before = JSON.stringify(result);
    const s = review.context(result);
    assert.equal(s.rounds.length,3);
    for (const [i,stage] of s.rounds.entries()) {
        const rankings = stage.train.diagnostics;
        s.step = i;
        assert.equal(Object.keys(stage.results).length, i<2?5:Number(result.v4_report.holdout_evaluated));
        for (const [j,row] of rankings.entries()) {
            s.index = j;
            for (const tab of ['reason','compare','pnl']) {
                s.tab = tab;
                const page = review.html(s);
                assert(!/undefined|NaN|<img|onclick|存为预设|\[object Object\]/.test(page));
                assert.equal(page.match(/data-index="/g).length,rankings.length);
                assert(page.includes('完整买卖规则') && page.includes('横向对比'));
                if (!row.training.trade_count) assert(page.includes('没有买入') && !page.includes('class="lr-rank"'));
                if (tab==='reason' && review.contrast(stage,row,j)) {
                    const c = review.contrast(stage,row,j);
                    assert(Math.abs(c.difference-c.values.reduce((a,v)=>a+v.gap,0))<1e-10);
                    assert.equal(page.match(/class="lr-factor"/g).length,5);
                }
                if (i===2 && !result.v4_report.holdout_evaluated) assert(page.includes('最后一段未开启'));
            }
        }
    }
    assert.equal(JSON.stringify(result),before);
}
assert.equal(review.spread({trade_count:4,total_roi:48.16},{total_roi:72.08}),-23.92);
assert.equal(review.spread({trade_count:0,total_roi:0},{total_roi:-40}),null);
assert.equal(review.spread({trade_count:4,total_roi:4},null),null);
assert.deepEqual(review.amounts({activity:{purchases:[
    {symbol:'A',pnl:-3.12,open_pct:30},{symbol:'A',pnl:4.21,open_pct:0}
]}},['A','B']),[{symbol:'A',pnl:1.09,count:2,open:1},{symbol:'B',pnl:0,count:0,open:0}]);

// Blank future up to explicit selection. Reject stale, reordered or changed comparisons.
const manual = review.context({...raw[1],mode:'shortlist',requestedEnd:'2024-07-01'});
const stage = manual.rounds[0];
const [a,b,c] = stage.train.diagnostics;
const pageUrl = 'https://test.invalid/lab?remove=this#leaps-rule=example';
assert.throws(()=>archive.capture(manual,pageUrl));
assert(!review.html(manual).includes('保存本次图表'));
assert(!review.html(manual).includes('后来收益'));
manual.chosen.clear();
assert.throws(()=>review.lockedPayload(manual));
manual.chosen.add(c.key);
manual.chosen.add(b.key);
const payload=review.lockedPayload(manual);
assert.equal(payload.trained_through,stage.train.end);
assert.equal(Date.parse(payload.start)-Date.parse(stage.train.end),86400000);
assert.deepEqual(payload.rules.map(x=>x.params),[b.params,c.params]);
const after={mode:'compare',config:{...manual.result.config,start:payload.start,end:payload.end},
    comparisons:[b,c].map(r=>({key:r.key,params:r.params,metrics:{...r.training,total_roi:r===c?500:1}}))};
assert.throws(()=>review.accept(manual,{...after,config:{...after.config,start:stage.train.end}}));
assert.throws(()=>review.accept(manual,{...after,config:{...after.config,total_capital:70000}}));
assert.throws(()=>review.accept(manual,{...after,comparisons:after.comparisons.slice().reverse()}));
assert.throws(()=>review.accept(manual,{...after,comparisons:[{...after.comparisons[0],params:a.params},after.comparisons[1]]}));
review.accept(manual,after);
assert.equal(manual.index,1);
assert(!stage.results[a.key] && stage.locked);
assert.deepEqual(Object.keys(stage.results),[b.key,c.key]);
assert(review.html(manual).includes('未勾选'));
assert.throws(()=>review.lockedPayload(manual));
assert.throws(()=>review.accept(manual,after));
assert(review.html(manual).includes('保存本次图表'));
const record = archive.capture(manual,pageUrl);
assert.equal(record.site,'https://test.invalid/lab');
assert.deepEqual(record.after,after);
assert.equal(record.view.index,1);
assert.equal(archive.capture(review.context(raw[1]),pageUrl).after,undefined);
const offline = archive.documentHTML({...record,danger:'</script><img onerror=bad>'},['/* </script> */'],[]);
assert(!offline.includes('remove=this') && !offline.includes('leaps-rule=example'));
assert(!offline.includes('<img onerror=bad>') && !offline.includes('/* </script>'));
assert(offline.includes("default-src 'none'"));
const embedded = JSON.parse(offline.split('id="snapshot">')[1].split('</script>')[0]);
assert.deepEqual(embedded.after,after);
assert.equal(embedded.danger,'</script><img onerror=bad>');
manual.offline=record;
assert(!review.html(manual).includes('data-lr="download"'));
