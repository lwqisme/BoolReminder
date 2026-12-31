/* Compare the same historical rules in each period. Later outcomes never set the row order. */
const LeapsFixed = (() => {
    'use strict';
    function activate(s,mode) {
        if (s.busy || s.rounds[s.step]?.locked) return;
        const r=s.result.v4_report, pack=r.fixed, screen=pack?.screens[mode];
        if (!screen) return;
        const manual=s.result.mode==='shortlist';
        const end=pack.periods[screen.used-1].end;
        const train={...screen,start:pack.periods[0].start,end};
        const stage={fixed:true,manual,train,results:{},period:manual?s.rounds[0].period:null};
        Object.assign(s,{fixed:mode,step:0,index:0,rounds:[stage],metric:'roi',slice:'blocks',error:'',
            chosen:new Set(screen.diagnostics.map(r=>r.key))});
    }
    function count(parts,key,limit) {
        const out={profits:0,wins:0,breaches:0,active:0,empty:0,missing:0,losses:0};
        for (const p of parts) {
            const m=p.results[key];
            if (!m||!p.benchmark||p.issues.length) {out.missing++;continue;}
            if (!m.trade_count) {out.empty++;continue;}
            out.active++;
            if (m.total_roi>0) {
                out.profits++;
                if (m.total_roi>p.benchmark.total_roi) out.wins++;
            } else if (m.total_roi<0) out.losses++;
            if (m.max_drawdown_pct>limit) out.breaches++;
        }
        return out;
    }
    function validYears(out,expected) {
        const {start,end}=out.config;
        if (!/^\d{4}-\d{2}-\d{2}$/.test(out.completed_through)) return false;
        const through=out.completed_through<end?out.completed_through:end;
        const first=Number(start.slice(0,4)),last=Number(through.slice(0,4));
        const prices=m=>Number.isFinite(m?.total_roi) && Number.isFinite(m?.max_drawdown_pct);
        if (through<start || last-first>30) return false;
        const years=[],rolling=[];
        for(let y=first;y<=last;y++) {
            years.push([y===first?start:y+'-01-01',y===last?through:y+'-12-31']);
            for (const m of [0,3,6,9]) {
                const a=new Date(Date.UTC(y,m,1)).toISOString().slice(0,10);
                const b=new Date(Date.UTC(y+1,m,0)).toISOString().slice(0,10);
                if (a>=start && b<=through) rolling.push([a,b]);
            }
        }
        const valid=(rows,bounds)=>Array.isArray(rows) && rows.length===bounds.length && rows.every((p,i)=>{
            if (p?.start!==bounds[i][0] || p.end!==bounds[i][1] || !Array.isArray(p.issues) || !p.results) return false;
            const n=Object.keys(p.results).length;
            if (p.issues.length) return !n && !p.benchmark;
            return n===expected.length && prices(p.benchmark) && expected.every(({key})=>{
                const m=p.results[key];
                return prices(m) && Number.isInteger(m.trade_count) && m.trade_count>=0;
            });
        });
        return valid(out.years,years) && valid(out.rolling,rolling);
    }
    function create(ui) {
        const {btn,segment,short,text,fmt,pct,range,dollar,change,score,table,params,
            purchases,symbols,favorites,why,delta,spread}=ui;
        const name=i=>'第 '+(i+1)+' 名';
        const signed=v=>pct(v,true);
        const allYears=x=>x.start.endsWith('-01-01') && x.end.endsWith('-12-31');
        const when=x=>allYears(x)?x.start.slice(0,4)+' 年':range(x);
        const badge=(v,label)=>`<span class="ls-chip ls-${v}">${label}</span>`;
        const cell=(n,label)=>`<div><small>${label}</small><b>${n}</b></div>`;
        function tabs(s,stage) {
            if (!s.result.v4_report.fixed || stage.locked) return '';
            const opts=[btn('view','all',stage.manual?'按多段表现挑':'四段一起挑',s.fixed==='all')];
            if (!stage.manual) opts.push(btn('view','early','前两段挑，后两段验',s.fixed==='early'));
            opts.push(btn('view','original',stage.manual?'按原综合分挑':'查看原两轮检验',!s.fixed));
            return `<nav class="ls-nav">${segment('选规则的方式',opts)}</nav>`;
        }
        function budget(s,t) {
            const c=s.result.config,prev=t.checks.at(-2),last=t.checks.at(-1);
            const cap=t.evaluated===450;
            const headline=cap?'已经试满 450 组，加代数不会多试。':
                t.evaluated<c.budget?'本次可生成的不同规则已经试完。':
                `目前试了 ${t.evaluated} 组，最多可试 450 组。`;
            const next=prev&&last.keys.length&&prev.keys.length?
                `从 ${prev.size} 组增加到 ${last.size} 组，${prev.keys[0]===last.keys[0]?'首选没变':'首选变了'}，有 ${last.keys.filter(k=>prev.keys.includes(k)).length} 组两次都入选。`:'';
            const names=new Map();
            const id=k=>{ if (!names.has(k)) names.set(k,String.fromCharCode(65+names.size)); return names.get(k); };
            return `<details class="ls-budget"><summary>要不要加代数？${headline}</summary>
                <p>${next}每轮 ${c.population_size} 组 × ${c.generations} 代，共申请 ${c.requested_budget} 组。当前上限只限制试多少组，不能证明已经找到最优解。</p>
                ${table(['已试组数','过筛','首选','入选顺序'],t.checks.map(x=>[x.size,x.eligible,
                    x.keys.length?id(x.keys[0]):'无',x.keys.map(id).join('、')||'无']))}
                <p>同一字母代表同一套参数。各行只用当时已试过的组合重排，未增搜。多试后，先看原来的强项还在不在，再把规则固定下来检验。</p></details>`;
        }
        function intro(s,stage) {
            const r=s.result.v4_report,c=s.result.config,t=stage.train,early=s.fixed==='early';
            const initial=early?r.folds[0].training:r.training, rows=t.diagnostics;
            const lead=!rows.length?'没有通过全部筛选的规则':!t.all_profitable?
                `没有一组 ${t.used} 段都赚钱，最多赚了 ${rows[0].stats.profits} 段`:
                `${t.used} 段全赚的有 ${t.all_profitable} 组，其中 ${t.all_won} 组每段都跑赢正股`;
            const meaning=stage.manual?(stage.locked?'已锁定所选规则，后段成绩不改名次。':'只用分界日及以前的行情。勾选后再取后段行情。'):
                early?'只按前两段排出名次，后两段用同一组买卖参数检验。':
                '四段都参与了排名。想知道当时选出来的规则后来怎样，点「前两段挑，后两段验」。';
            const later=stage.manual?stage.period:early?{start:r.fixed.periods[2].start,end:r.fixed.periods[3].end}:null;
            const tested=t.eligible===t.distinct?'':`，其中 ${t.eligible-t.distinct} 组表现重复`;
            const reason=t.issues.length?why(t.issues):!rows.length?
                !initial.counts.gate_passed?'没有同时满足买入次数、分段、盈利、跌幅和打分条件。':'通过初筛的规则都缺少足够的微调证据或微调后不够稳定。':'';
            const held=r.coverage.windows[4];
            const limit=stage.manual?'':`${r.sealed_symbols.length?symbols(r.sealed_symbols)+' 和':''}${text(held.start)} 起的保留期都未参与排名。`;
            const check=stage.manual?'':`原两轮会重新选参，${ui.status(r.status)}${r.holdout_evaluated?'，最终只测了原首选':'，未开启最终测试'}。`;
            const tests=early?r.fixed.periods.slice(t.used):[];
            const laterStats=tests.length?rows.map(row=>count(tests,row.key,c.max_drawdown_limit)):[];
            const won=laterStats.filter(x=>x.profits===tests.length);
            const complete=laterStats.every(x=>!x.missing);
            return `<header class="ls-heading"><h3>${lead}</h3>
                ${badge('quiet',`${t.used} 段选参 · ${c.guarded?'V4.1':'V4.0'}`)}</header>
                <div class="lr-dates"><span><b>选参</b>${range(t)}</span>${later?
                    `<span class="lr-next">→</span><span><b>${stage.manual&&!stage.locked?'待揭晓':'检验'}</b>${range(later)}</span>`:''}</div>
                <div class="lr-context">${symbols(r.development_symbols)} · 每段本金 ${dollar(c.total_capital)} · 每次买卖扣 ${pct(c.cost_bps/100)} · 跌幅上限 ${c.max_drawdown_limit}%</div>
                <p class="ls-tip">${meaning}${limit}</p>
                ${laterStats.length?`<p class="ls-verdict">${complete?
                    `入选的 ${rows.length} 组里，后来两段都赚钱的有 ${won.length} 组，其中 ${won.filter(x=>!x.breaches).length} 组的跌幅始终在 ${c.max_drawdown_limit}% 以内。`:
                    '后段行情不完整，暂不统计连续赚钱的组数。'}</p>`:''}
                <details class="ls-screen"><summary>试了 ${t.evaluated} 组 → 初筛 ${initial.counts.gate_passed} 组 → 微调后 ${initial.counts.stable} 组${tested} → 列出 ${rows.length} 组</summary>
                <p>选参期至少买入 ${r.limits.min_train} 笔、分布在两段或以上，扣费后盈利，整段和每个分段的最大跌幅都不超过 ${c.max_drawdown_limit}%，原评分为正。至少 ${r.limits.min_neighbors} 个相近方案能打分，至少 ${fmt(r.limits.neighbor_fraction*100,0)}% 通过初筛，中间分为正。</p>
                <p>先比赚钱段数，再比赚钱且跑赢股票的段数，再比有买入的段数。仍持平时依次比较有买入时最差一段的收益、原综合分和最大跌幅。最后按参数编号排。整段及各段收益、跌幅和笔数都相同的只列一组。最多列五组。</p>
                <p>选参期连续回放与分段模拟各算一次。每段重置资金和仓位，分段收益不能直接相加。正股按期初等额买入并持有。没买入不算赢。</p>
                ${check?`<p>${check}</p>`:''}
                </details>
                ${reason?`<p class="v4-warning">${reason} 可切到${stage.manual?'「按原综合分挑」':'「查看原两轮检验」'}查看试算和原因。</p>`:''}`;
        }
        function following(s,row) {
            if (s.fixed!=='early') return '';
            const tests=s.result.v4_report.fixed.periods.slice(2);
            const k=count(tests,row.key,s.result.config.max_drawdown_limit);
            const gains=tests.map((p,i)=>{
                const m=p.results[row.key];
                return `<span>第 ${i+3} 段 ${p.issues.length||!m?'资料不足':m.trade_count?change(m.total_roi):'没买入'}</span>`;
            });
            const dd=k.missing||!k.active?'':Math.max(...tests.map(p=>p.results[row.key].max_drawdown_pct));
            return `<div class="ls-follow"><b>后来</b>${gains.join('')}
                ${dd!==''?`<span class="${k.breaches?'lr-limit':''}">最大跌幅 ${pct(dd)}${k.breaches?' 超限':''}</span>`:''}</div>`;
        }
        function board(s,stage) {
            const t=stage.train,c=s.result.config, rows=t.diagnostics;
            const pick=stage.manual&&!stage.locked;
            if (!rows.length) return '';
            return `<div class="ls-line ls-label"><span>${pick?'勾选待测规则':'点一行看入选原因'}</span>
                <span>赚钱</span><span>又赢正股</span><span>最差一段</span><span>最大跌幅</span><span>连续收益</span><span>${s.offline?'复用':'收藏'}</span></div>
                <div class="ls-list">${rows.map((row,i)=>{
                const k=row.stats,m=row.training;
                const check=pick?`<input type="checkbox" data-select="${i}" aria-label="勾选第 ${i+1} 名" ${s.busy?'disabled':''} ${s.chosen.has(row.key)?'checked':''}>`:'';
                return `<div class="ls-line ls-item ${s.index===i?'ls-picked':''}" data-fixed-index="${i}">
                        <div class="ls-title">${check}<button type="button" data-lr="rule" data-choice="${i}" aria-pressed="${s.index===i}">
                            <b>${i+1}</b><span>${short(row.params)}
                            <small>冷却 ${row.params.cooldown_days} 天 · 买入 ${m.trade_count} 笔 · ${k.active===t.used?'每段有买入':(t.used-k.active)+' 段没买入'}</small></span>
                        </button></div>
                        ${cell(k.profits+' / '+t.used,'赚钱')}${cell(k.wins+' / '+t.used,'又赢正股')}
                        ${cell(change(k.worst),'最差一段')}${cell(pct(row.train_worst_drawdown),'最大跌幅')}
                        ${cell(change(m.total_roi),'连续收益')}
                        <div class="ls-save">${favorites.button(row.params,c,t,s.result.v4_report.development_symbols)}</div>
                        ${following(s,row)}</div>`;
            }).join('')}</div>
            <p class="lr-note">「又赢正股」指赚钱且跑赢直接买股票。最大跌幅取连续回放和分段中的最大值，只看选参期。</p>
            ${pick?`<div class="lr-reveal"><span>选择 1 至 ${rows.length} 组，揭晓后不再换组。</span>
               <button type="button" data-lr="reveal" ${s.busy||!s.chosen.size?'disabled':''}>${s.busy?'正在回放…':'锁定 '+s.chosen.size+' 组，揭晓后段'}</button>
               <span role="status" class="v4-warning">${text(s.error||'')}</span></div>`:''}`;
        }
        function whyRank(t,i) {
            const row=t.diagnostics[i],j=i===0?1:0,other=t.diagnostics[j];
            if (!other) return '只有这一组通过全部条件并保留了独立名次。';
            const a=row.stats,b=other.stats;
            const fields=[
                ['赚钱段数',a.profits,b.profits,String],
                ['赚钱且跑赢正股的段数',a.wins,b.wins,String],
                ['有买入的段数',a.active,b.active,String],
                ['最差一段的收益',a.worst,b.worst,signed],
                ['原综合分',row.plateau_score,other.plateau_score,score],
                ['最大跌幅',row.train_worst_drawdown,other.train_worst_drawdown,pct]
            ];
            const at=fields.findIndex(([,v,w])=>v!==w);
            if (at<0) return '与'+name(j)+'的各项比较持平，按参数编号排序。';
            const [title,v,w,format]=fields[at];
            const same=at>2?'赚钱、跑赢和有买入的段数都一样。':at>0?'赚钱段数相同。':'';
            return `和${name(j)}比，${same}决定名次的是${title}，这组 ${format(v)}，对方 ${format(w)}。`;
        }
        function observations(s,stage) {
            const data=s.result.v4_report.fixed, t=stage.train, early=s.fixed==='early';
            const field=s.slice==='rolling'?'rolling':'years';
            const sliced=s.slice!=='blocks' && t[field]?.length;
            const before=sliced?t[field]:data.periods.slice(0,t.used);
            const later=early?(sliced?data.later[field]:data.periods.slice(t.used)):stage.locked?stage.comparison[field]:[];
            return {before,later};
        }
        function precision(s,stage,row) {
            const {before,later}=observations(s,stage), limit=s.result.config.max_drawdown_limit;
            const report=(periods,label)=>{
                if (!periods.length) return '';
                const k=count(periods,row.key,limit);
                const active=periods.filter(p=>!p.issues.length&&p.results[row.key]?.trade_count);
                const worst=active.reduce((x,p)=>!x||p.results[row.key].total_roi<x.results[row.key].total_roi?p:x,null);
                return `<p><b>${label}</b><span>${periods.length} 段中 ${k.profits} 段赚钱，${k.wins} 段还跑赢正股。${k.empty?k.empty+' 段没买入。':''}${k.missing?k.missing+' 段资料不足。':''}${k.breaches?`<strong class="v4-down">${k.breaches} 段跌幅超限。</strong>`:''}${worst?`有买入时最差的是 ${when(worst)}，收益 ${change(worst.results[row.key].total_roi)}。`:''}</span></p>`;
            };
            const unpicked=stage.locked&&!stage.results[row.key];
            const shortLater=s.slice==='rolling' && (s.fixed==='early'||stage.locked) && !later.length;
            const sample=stage.train.rolling;
            const k=s.slice==='blocks' && sample?.length?count(sample,row.key,limit):null;
            return `<div class="lr-summary ls-observed">${report(before,s.slice==='year'?'逐年复盘':'选参期')}
                ${unpicked?'<p><b>后来</b>没有勾选这组，未运行后段。</p>':report(later,'后来表现')}
                ${!unpicked&&shortLater?'<p><b>后来</b>后段没有能跑满一年的季度起点。</p>':''}
                ${k?`<p><b>换起点</b><span>选参期有 ${sample.length} 个季度起点能跑满一年，赚 ${k.profits} 次，亏 ${k.losses} 次。${k.empty?k.empty+' 次未买入。':''}${k.missing?k.missing+' 次缺行情。':''}区间有重叠。</span></p>`:''}</div>`;
        }
        function heatCell(s,p,row) {
            const m=p.results[row.key];
            if (!m) return p.issues.length?'缺行情':'未勾选';
            if (p.issues.length) return '资料不足';
            if (!m.trade_count) return '<span class="ls-muted">没买入</span>';
            const dd=s.metric==='dd', diff=s.metric==='edge',limit=s.result.config.max_drawdown_limit;
            const x=dd?m.max_drawdown_pct:diff?spread(m,p.benchmark):m.total_roi;
            if (x==null) return '—';
            const color=dd?(x>limit?'183,57,31':'50,107,168'):x>0?'15,149,119':x<0?'201,67,35':'97,120,138';
            const opacity=Math.min(.26,.045+.0025*Math.abs(x));
            return `<div class="ls-tile" style="background:rgba(${color},${opacity})">
                   <b>${dd?pct(x):diff?delta(x):change(x)}</b>
                   <small class="${m.max_drawdown_pct>limit?'lr-limit':''}">${m.trade_count} 笔 · ${dd?'收益 '+signed(m.total_roi):'跌 '+pct(m.max_drawdown_pct)}${m.max_drawdown_pct>limit?' 超限':''}</small></div>`;
        }
        function matrix(s,stage) {
            const t=stage.train, rows=t.diagnostics;
            const {before,later}=observations(s,stage);
            const sections=parts=>parts.map(p=>{
                const label=s.slice==='year'&&allYears(p)?p.start.slice(0,4)+' 年':`${text(p.start)}<br>至 ${text(p.end)}`;
                const base=p.benchmark;
                return `<tr><th scope="row">${label}</th>
                   <td class="ls-stocks">${base&&!p.issues.length?s.metric==='dd'?pct(base.max_drawdown_pct):change(base.total_roi):'—'}</td>
                   ${rows.map((row,i)=>`<td class="${i===s.index?'ls-current':''}">${heatCell(s,p,row)}</td>`).join('')}</tr>`;
            }).join('');
            const head=label=>`<tr class="ls-divider"><th colspan="${2+rows.length}"><span>${label}</span></th></tr>`;
            return `<div class="ls-matrix">
                 <header><h4>同一组参数，换段行情</h4>
                 ${t.years?.length?segment('时段划分',[btn('slice','blocks','按原分段',s.slice==='blocks'),
                    btn('slice','year','按自然年',s.slice==='year'),t.rolling.length?btn('slice','rolling','换起点跑一年',s.slice==='rolling'):'']):''}
                 ${segment('对比项目',[btn('metric','roi','收益',s.metric==='roi'),btn('metric','edge','比正股',s.metric==='edge'),btn('metric','dd','最大跌幅',s.metric==='dd')])}</header>
                 ${precision(s,stage,rows[s.index])}
                 ${s.slice==='rolling'?'<p class="ls-tip">每年 1、4、7、10 月初分别开始，连续模拟 12 个月。前后两次重叠 9 个月，不能把赚钱次数当成未来胜率。不参与排名。</p>':''}
                 <span class="ls-pan" hidden>左右滑动表格，查看其余名次</span>
                 <div class="v4-scroll" tabindex="0"><table aria-label="固定参数跨时段比较"><thead><tr><th>回放日期</th>
                   <th>直接买股</th>${rows.map((r,i)=>`<th class="${i===s.index?'ls-current':''}">${btn('rule',i,name(i),i===s.index)}</th>`).join('')}</tr></thead>
                   <tbody>${later.length?head('选参时'):''}${sections(before)}
                   ${later.length?head(stage.manual&&s.slice!=='rolling'?'后来 · 逐年检查，不参与排名':'后来 · 继续用原参数，不参与排名')+sections(later):''}</tbody>
                 </table></div>
                 <p class="lr-note">${s.metric==='edge'?'赢输单位为百分点，正股列是该段收益率。':''}每行从 ${dollar(s.result.config.total_capital)} 重新开始，仓位清零，不能相加。${s.slice==='year'||(stage.locked&&s.slice==='blocks')?'按年回放另算，首尾不足一年按实际日期显示，不改名次。':''}</p>
                 </div>`;
        }
        function later(s,stage) {
            if (!stage.locked) return '';
            const data=stage.train.diagnostics,base=stage.benchmark,limit=s.result.config.max_drawdown_limit;
            const rows=data.flatMap((r,i)=>{
                const m=stage.results[r.key];
                if (!m) return [];
                return [[btn('rule',i,name(i),s.index===i),m.trade_count?change(m.total_roi):'没买入',
                    delta(spread(m,base)),m.trade_count?pct(m.max_drawdown_pct)+(m.max_drawdown_pct>limit?'<b class="lr-limit"> 超限</b>':''):'—',
                    m.trade_count+' 笔',dollar(m.final_equity)]];
            });
            const missing=Object.values(stage.coverage||{}).some(x=>!x.warmup_ok||x.missing[0]||x.unexpected[0]);
            const m=stage.results[data[s.index].key];
            return `<div class="ls-later"><h4>锁定后连续持有 · ${range(stage.period)}</h4>
                <p>同一段直接买股票 ${change(base?.total_roi)}。以下按原来的名次列出，跨年不清仓。</p>
                ${missing?'<p class="v4-warning">后段行情有缺口或预热不足，只作试算。</p>':''}
                ${table(['原名次','后来收益','比正股（百分点）','最大跌幅','买入','期末资金'],rows)}
                ${m?.activity?purchases(m.activity):''}</div>`;
        }
        function concentration(s,row) {
            const x=row.concentration;
            if (!x) return '';
            const m=x.without,min=s.result.v4_report.limits.min_train;
            const impact=!m?'只选了一只股票。':!m.trade_count?'拿掉它后，没有买入。':
                `拿掉它重新跑，买入 ${m.trade_count} 笔，收益 ${change(m.total_roi)}，最大跌幅 ${pct(m.max_drawdown_pct)}。${m.trade_count<min?'不足 '+min+' 笔，样本少。':''}`;
            return `<div class="ls-stock-check"><b>选参期 ${row.training.trade_count} 笔买入里，${x.count} 笔是 ${text(x.symbol)}。</b>${impact}</div>
                ${purchases(row.training.activity)}`;
        }
        function detail(s,stage) {
            const t=stage.train,i=s.index,row=t.diagnostics[i],cfg=s.result.config;
            return `<div class="lr-card ls-why">
                <header><h3>为什么排${name(i)}？</h3>${badge('quiet',`微调后 ${row.neighbor_passed} / ${row.neighbor_count} 组仍达标`)}</header>
                <p class="ls-reason">${whyRank(t,i)}${row.same>1?' 有 '+row.same+' 组在选参期表现相同，已合并。':''}</p>
                ${params(row.params)}
                <p class="lr-note">买入看近 120 个交易日高点和布林下轨。${cfg.guarded?'还需收盘高于 200 日均线，次日收盘买入，130 天内同一股票限 1 笔，总共限 2 笔。':'信号当天收盘买入，冷却后可以重复买。'}每笔 ${dollar(cfg.total_capital*row.params.position_pct/100)}。两档各按原始仓位卖一次，卖完为止，约 130 天清仓。</p>
                ${concentration(s,row)}
              </div>`;
        }
        function render(s,stage) {
            const yes=stage.train.diagnostics.length;
            return `<div class="ls-view">${intro(s,stage)}${board(s,stage)}
               ${yes?later(s,stage)+detail(s,stage)+matrix(s,stage):''}
               ${budget(s,stage.train)}
               <p class="lr-note">期权按股价估算，已扣模拟成本。历史表现不能保证未来收益。</p>
               </div>`;
        }
        return {tabs,render,whyRank,observations};
    }
    return {activate,count,validYears,create};
})();
if (typeof module!=='undefined') module.exports=LeapsFixed;
