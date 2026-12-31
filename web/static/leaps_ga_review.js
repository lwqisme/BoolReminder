/* Read the shortlist in the original selection order. No result in a later period is a sort key. */
const LeapsReview = (() => {
    'use strict';
    const fixed=typeof module==='undefined'?LeapsFixed:require('./leaps_ga_fixed.js');
    const DAY=86400000;
    const after=iso=>new Date(Date.parse(iso)+DAY).toISOString().slice(0,10);
    const modes={touch:'触及下轨',bounce:'回到带内',both:'触及或回升'};
    const fields={drawdown_threshold_pct:'买入跌幅',position_pct:'单笔仓位',cooldown_days:'冷却',
        stage1_days:'首档持有',stage2_days:'二档持有',stage1_sell:'首档卖出',stage2_sell:'二档卖出',
        stage1_profit:'首档止盈',stage2_profit:'二档止盈'};
    const colors=['#086f62','#8456bc','#2b74c9','#ba681e','#b54476'];
    const factors={growth:'历史收益',risk:'控制跌幅',dispersion:'较差时段的表现',trade_discount:'交易笔数折扣',similar:'相近规则的表现'};
    const valid=(stage,row)=>!!stage.train.selected && row.stable;
    const spread=(m,b)=>m?.trade_count && Number.isFinite(b?.total_roi)
        ? Math.round((m.total_roi-b.total_roi)*100)/100 : null;
    const valueColor=n=>n>0?'v4-up':n<0?'v4-down':'lr-flat';
    const yearOK=(period)=>period && Date.parse(period.end)-Date.parse(period.start)>=364*DAY;
    function contrast(stage,row,i) {
        const ref=i===0?1:0, rival=stage.train.diagnostics[ref];
        if (!rival || !valid(stage,row) || !valid(stage,rival)) return null;
        const points=row.evidence.points, other=rival.evidence.points;
        if (!points || !other) return null;
        const values=Object.keys(factors).map(k=>({factor:factors[k],gap:points[k]-other[k]}));
        const max=values.reduce((a,b)=>a.gap>b.gap?a:b), min=values.reduce((a,b)=>a.gap<b.gap?a:b);
        const difference=row.plateau_score-rival.plateau_score;
        const label='第 '+(ref+1)+' 名';
        const main=Math.abs(difference)<1e-12?'综合分相同，依次按较小跌幅、固定参数编号决定名次':
            difference>0?'领先主要靠'+max.factor:'主要差距在'+min.factor;
        const extra=difference>0&&min.gap<-1e-6?'，弱项是'+min.factor:
            difference<0&&max.gap>1e-6?'，优势是'+max.factor:'';
        return {label,rival,values,difference,summary:'和'+label+'比，'+main+extra+'。'};
    }
    function stages(result) {
        const r=result.v4_report, windows=r.coverage.windows;
        if (result.mode==='shortlist') {
            return [{manual:true,train:r.training,period:{start:after(r.training.end),end:result.requestedEnd},results:{}}];
        }
        const rounds=r.folds.map((f,i)=>({
            name:'第 '+(i+1)+' 轮',train:f.training,period:windows[i+2],benchmark:f.benchmark,
            results:{...f.alternatives,[f.key]:f.test},issues:f.reasons
        }));
        const held=r.holdout_evaluated && r.frozen && r.holdout;
        rounds.push({name:'最终备选',train:r.training,final:true,period:windows[4],
            benchmark:held?held.benchmark:null,results:held?{[r.frozen.key]:held}:{},issues:held?held.reasons:[]});
        return rounds;
    }
    function context(result) {
        const rounds=stages(result);
        const step=Math.max(0,rounds.findIndex(s=>!s.final && s.train.selected));
        const chosen=new Set(rounds[step].train.diagnostics.filter(r=>valid(rounds[step],r)).map(r=>r.key));
        return {result,rounds,step,index:0,chosen,cash:false,busy:false,error:'',showAll:false,dd:false,fixed:null,
            history:!Object.keys(rounds[step].results).length,
            tab:Object.keys(rounds[step].results).length?'compare':'reason'};
    }
    function lockedPayload(state) {
        const stage=state.rounds[state.step],c=state.result.config;
        if (!stage.manual || stage.locked || state.busy) throw new Error('本次候选已锁定。');
        const rows=stage.train.diagnostics.filter(row=>state.chosen.has(row.key) && row.training.trade_count);
        if (!rows.length) throw new Error('请至少选择一组有过买入的规则。');
        const rules=rows.map(row=>({algorithm_version:c.algorithm_version,params:row.params,
            cost_bps:c.cost_bps,max_drawdown_limit:c.max_drawdown_limit}));
        return {engine_version:'v4',mode:'compare',rules,...(stage.fixed?{fixed_periods:true}:{}),capital_mode:'fixed',total_capital:c.total_capital,
            symbols:[...c.symbols],trained_through:stage.train.end,start:stage.period.start,end:stage.period.end};
    }
    function accept(state,out) {
        const stage=state.rounds[state.step],cfg=state.result.config,c=out?.config;
        const expected=stage.train.diagnostics.filter(row=>state.chosen.has(row.key) && row.training.trade_count);
        if (!stage.manual || stage.locked || !expected.length || out?.mode!=='compare' ||
            c?.start!==stage.period.start || c.end!==stage.period.end || (stage.fixed&&!fixed.validYears(out,expected)) ||
            c.total_capital!==cfg.total_capital || c.algorithm_version!==cfg.algorithm_version ||
            c.cost_bps!==cfg.cost_bps || c.max_drawdown_limit!==cfg.max_drawdown_limit ||
            JSON.stringify(c.symbols)!==JSON.stringify(cfg.symbols) || out.comparisons?.length!==expected.length ||
            !expected.every((row,i)=>out.comparisons[i]?.key===row.key && out.comparisons[i].metrics &&
                Object.keys(row.params).every(k=>row.params[k]===out.comparisons[i].params?.[k]))) {
            throw new Error('返回的条件与勾选时不同，没有合并结果。请重新运行。');
        }
        stage.results=Object.fromEntries(out.comparisons.map(item=>[item.key,item.metrics]));
        stage.benchmark=out.benchmark;
        stage.coverage=out.coverage;
        stage.hash=out.data_hash;
        stage.comparison=out;
        stage.locked=true;
        if (!stage.results[stage.train.diagnostics[state.index].key]) state.index=stage.train.diagnostics.indexOf(expected[0]);
        state.tab='compare';
        state.history=false;
    }
    function amounts(metrics,symbols) {
        if (!metrics?.activity) return null;
        const groups=new Map(symbols.map(s=>[s,{pnl:0,count:0,open:0}]));
        for (const trade of metrics.activity.purchases) {
            const x=groups.get(trade.symbol);
            if (!x) continue;
            x.pnl+=Math.round(trade.pnl*100);
            x.count++;
            if (trade.open_pct>0) x.open++;
        }
        return symbols.map(symbol=>({symbol,...groups.get(symbol),pnl:groups.get(symbol).pnl/100}));
    }
    function create(ui) {
        const {text,fmt,pct,range,dollar,change,details,params,purchases,favorites,symbols,score,table}=ui;
        let root, state, observer;
        const btn=(kind,value,label,on=false)=>`<button type="button" data-lr="${kind}" data-choice="${value}" aria-pressed="${on}">${label}</button>`;
        const segment=(label,buttons)=>`<div role="group" class="lr-switch" aria-label="${label}">${buttons.join('')}</div>`;
        const gapText=n=>n==null?'—':n===0?'持平':(n>0?'赢 ':'输 ')+fmt(Math.abs(n));
        const delta=n=>n==null?'—':`<b class="${valueColor(n)}">${gapText(n)}</b>`;
        const short=p=>`跌 ${text(p.drawdown_threshold_pct)}% · ${text(modes[p.entry_mode])} · 每笔 ${text(p.position_pct)}%`;
        const consistent=fixed.create({...ui,btn,segment,short,delta,spread});
        const title=(stage,row,i)=>!row.training.trade_count?'未排名':valid(stage,row)?'第 '+(i+1)+' 名':'试算 '+(i+1);
        const gain=m=>m?.trade_count?change(m.total_roi):m?'没买入':'—';
        const rate=(m,period)=>!m?'—':!m.trade_count?'没买入':yearOK(period)?change(m.cagr):'不足一年';
        const benchmark=(s,stage,history=false)=>s.cash?{total_roi:0,max_drawdown_pct:0}:
            history?stage.train.benchmark:stage.benchmark;
        const target=s=>s.cash?'现金':'直接买股票';
        const graph=(value,max)=>`<span class="lr-axis" aria-hidden="true"><i class="${valueColor(value)}"
            style="width:${Math.min(50,Math.abs(value)*50/(max||1))}%;${value<0?'right':'left'}:50%"></i></span>`;
        function whyNot(row,t,limit) {
            if (!row.training.trade_count) return '全程没买入，不参与排名';
            if (row.training_reasons.includes('insufficient_trades')) return `只有 ${row.training.trade_count} 笔买入，覆盖 ${row.components.active_windows} 段，要求至少 6 笔、分布在至少两段`;
            if (row.training_reasons.includes('drawdown')) return `最差跌幅 ${pct(row.train_worst_drawdown)} 超过 ${limit}%`;
            if (row.training_reasons.includes('nonpositive_return')) return '选参期间扣费后没有盈利';
            if (row.training_reasons.includes('nonpositive_score')) return '计入跌幅和较差时段后，分数没有超过零';
            if (row.neighbor_scored<4) return `只有 ${row.neighbor_scored} 组相近参数能打分，需要至少 4 组`;
            if (row.neighbor_pass_fraction<0.6) return `微调后只有 ${row.neighbor_passed}/${row.neighbor_count} 组达标，低于 60%`;
            if (!(row.neighbor_median_score>0)) return '相近方案的中间分数没有超过零';
            if (!t.selected) return '行情不全或区间过短，无法确认入选';
            return '';
        }
        function fitText(stage,row,index,limit) {
            const t=stage.train,e=row.evidence;
            const fail=whyNot(row,t,limit);
            if (fail) return `仅供试算。${fail}。`;
            const comp=contrast(stage,row,index);
            const wins=`${row.train_blocks.length} 段里有 ${e.profitable_windows} 段赚钱`;
            const support=`微调后 ${row.neighbor_passed}/${row.neighbor_count} 组仍达标`;
            return `${comp?.summary||'这是唯一通过所有筛选条件的规则。'}${wins}，${support}。`;
        }
        function rowNote(stage,row) {
            const m=row.training;
            if (!m.trade_count) return '没有买入';
            if (row.training_reasons.includes('insufficient_trades')) return '交易次数或时段不足';
            if (row.training_reasons.includes('drawdown')) return '跌幅超限';
            if (row.training_reasons.length) return '扣费后收益或评分不足';
            if (row.neighbor_scored<4) return '相近方案不足 4 组';
            if (!row.stable) return '微调后不稳定';
            if (!stage.train.selected) return '可用行情不足';
            return `${row.evidence.profitable_windows}/${row.train_blocks.length} 段赚钱 · 微调 ${row.neighbor_passed}/${row.neighbor_count} 达标`;
        }
        function selection(s,t,available) {
            const c=s.result.config,lim=s.result.v4_report.limits,n=t.counts;
            return `<details class="lr-how"><summary><span class="lr-pipeline">
                <span>共试 ${t.evaluated} 组</span><i>›</i><span>初筛 ${n.gate_passed} 组</span><i>›</i>
                <span>微调后仍达标 ${n.stable} 组</span><i>›</i>
                <strong>${available?'列出前 '+Math.min(available,t.diagnostics.length)+' 名':'没有合格方案'}</strong>
                <span class="lr-how-link">怎么排的？</span></span></summary>
                <ol>
                  <li><b>生成规则。</b>轮流搭配买入跌幅、布林带条件、仓位和卖法。每选一组基础参数，最多再试 5 种小改动。微调也算进 ${t.evaluated} 组。</li>
                  <li><b>初筛。</b>至少买入 ${lim.min_train} 笔、覆盖至少两段、扣费后盈利、最差跌幅不超过 ${c.max_drawdown_limit}%、评分为正。共 ${t.evaluated-n.gate_passed} 组没过。</li>
                  <li><b>检查微调。</b>至少要有 ${lim.min_neighbors} 个可打分的相近方案，至少 ${fmt(lim.neighbor_fraction*100,0)}% 的相近方案通过初筛，且中间分为正。初筛后有 ${n.few_neighbors} 组能比较的方案太少，另有 ${n.isolated} 组微调后表现不稳。</li>
                  <li><b>排出名次。</b>看整段和分段的增长，扣掉大跌、个别差时段的影响，买入少还会打折。自己的分数和相近方案的中间分各占一半。同分优先选跌幅小的。直接买股票和持有现金仅用于对照。</li>
                </ol></details>`;
        }
        function header(s,stage) {
            const r=s.result.v4_report,t=stage.train,c=s.result.config;
            const live=Object.keys(stage.results).length>0;
            const past=stage.manual && !stage.locked;
            const choices=s.rounds.map((a,i)=>btn('stage',i,a.name,s.step===i));
            const lead=stage.manual?(past?'先挑规则，再看后面的行情':'已锁定规则 · 后段回放'):stage.final?'按全部旧行情重选':'当时为什么选它，后来表现怎样？';
            const warning=stage.final?(live?'最后一段只检验已锁定的第一名，其他组不补测。':'前面的检验未达标，最后一段未开启。'):
                past?'后段行情尚未请求。':stage.manual?'已按你之前的选择回放。':
                (s.step===1?'加入第 1 轮的检验行情后重新排名。':'')+(t.selected?'只有程序当时的首选计入正式检验。':'');
            const available=t.selected?t.counts.stable:0;
            return `<header><h3>${lead}</h3>${stage.manual?'':segment('选择回放轮次',choices)}</header>
                <div class="lr-dates"><span><b>选参</b>${range(t)}</span><span class="lr-next">→</span>
                <span><b>${past?'待揭晓':stage.final&&!live?'未开启':'检验'}</b>${range(stage.period)}</span></div>
                <div class="lr-context">${symbols(r.development_symbols)} · 每段从 ${dollar(c.total_capital)} 开始 · ${c.guarded?'V4.1':'V4.0'} · 每次买卖扣 ${pct(c.cost_bps/100)}</div>
                ${selection(s,t,available)}
                <p class="lr-note">${warning}${!available?' 以下仅作试算。':available<t.diagnostics.length?' 标为「试算」的组没有入选。':''}${past||!available?'':' 名次只看选参期。'}</p>`;
        }
        function matrix(s,stage) {
            const rows=stage.train.diagnostics, first=rows[0].params;
            const labels=rows.map((row,i)=>title(stage,row,i));
            const metrics=[['drawdown_threshold_pct','买入跌幅'],['entry_mode','布林带条件'],['position_pct','每笔仓位'],['cooldown_days','冷却'],
                ['stage1_days','首档持有'],['stage1_profit','首档止盈'],['stage1_sell','首档卖出'],
                ['stage2_days','二档持有'],['stage2_profit','二档止盈'],['stage2_sell','二档卖出']];
            const params=metrics.map(([key,name])=>[name,...rows.map(row=>{
                const v=row.params[key];
                const formatted=key==='entry_mode'?text(modes[v]):text(v)+(key.endsWith('_days')?' 天':'%');
                return first[key]===v?formatted:'<b class="lr-diff">'+formatted+'</b>';
            })]);
            const windows=s.result.v4_report.coverage.windows;
            const heatCell=m=>{
                if (!m?.trade_count) return m?'没买入':'—';
                const bg=m.total_roi>0?'20,150,125':'214,89,64';
                return `<span class="lr-cell" style="background:rgba(${bg},${Math.min(.23,Math.abs(m.total_roi)*.002+.035)})">${change(m.total_roi)}</span>`;
            };
            const heat=rows[0].train_blocks.map((_,i)=>[range(windows[i]),...rows.map(row=>heatCell(row.train_blocks[i]))]);
            if (Object.keys(stage.results).length) heat.push(['后来 · '+range(stage.period),...rows.map(row=>heatCell(stage.results[row.key]))]);
            return `<div class="lr-matrix">${details('横向对比全部买卖参数和分段收益',
                `<p>蓝色表示和第一组不同。两档卖出比例按原始仓位计算，卖完为止。</p>
                ${table(['买卖规则',...labels],params)}
                <p>每段从相同的本金重新开始。横向看同一段里各组的差别，纵向看同一组换了行情的表现。</p>
                ${table(['模拟日期',...labels],heat)}`)}</div>`;
        }

        function board(s,stage) {
            const t=stage.train, cfg=s.result.config, rows=t.diagnostics, set=stage.results;
            const beforeOnly=!Object.keys(set).length;
            const pick=stage.manual && !stage.locked;
            const base=benchmark(s,stage), previous=benchmark(s,stage,true);
            const gaps=rows.map(row=>spread(set[row.key],base));
            const prior=rows.map(row=>spread(row.training,previous));
            const max=Math.max(1,...gaps.concat(prior).map(n=>Math.abs(n||0)));
            const bar=(period,gap)=>`<div class="lr-gap"><span>${period}</span>${graph(gap||0,max)}${gap==null?'<b>—</b>':delta(gap)}</div>`;
            const heading=beforeOnly?['选参收益','最差跌幅','买入次数','综合分']:['选参收益','后来收益','后来最大跌幅','比'+target(s)+'（百分点）'];
            const contents=rows.map((row,i)=>{
                const m=row.training,f=set[row.key],g=gaps[i],selected=i===s.index;
                const label=title(stage,row,i), skipped=stage.final?'未测试':'未勾选';
                const scoreValue=row.plateau_score==null?'—':score(row.plateau_score);
                const check=pick?`<label class="lr-box"><input type="checkbox" data-select="${i}" aria-label="勾选${label}做后段回放"
                        ${s.chosen.has(row.key)?'checked':''} ${!m.trade_count||s.busy?'disabled':''}></label>`:'';
                const values=beforeOnly?[gain(m),m.trade_count?pct(row.train_worst_drawdown):'—',m.trade_count+' 笔',scoreValue]:
                    [gain(m),f?gain(f):skipped,f?.trade_count?`<span class="${f.max_drawdown_pct>cfg.max_drawdown_limit?'lr-limit':''}">${pct(f.max_drawdown_pct)}${f.max_drawdown_pct>cfg.max_drawdown_limit?' 超限':''}</span>`:'—',
                    bar('选参',prior[i])+bar('后来',g)];
                const col=values.map((value,j)=>`<td data-head="${heading[j]}">${value}</td>`).join('');
                return `<tr data-index="${i}" class="${selected?'lr-active':''}">
                    <td><div class="lr-main-cell">${check}
                    <button type="button" class="lr-name" data-lr="rule" data-choice="${i}" aria-pressed="${selected}">
                        <span class="${valid(stage,row)?'lr-rank':'lr-test'}">${label}</span>
                        <span>${short(row.params)}<small>${rowNote(stage,row)}</small></span>
                    </button></div></td>${col}
                    <td>${favorites.button(row.params,cfg,t,s.result.v4_report.development_symbols)}</td></tr>`;
            }).join('');
            const comparable=gaps.filter((n,i)=>n!=null && valid(stage,rows[i]));
            const trials=gaps.filter((n,i)=>n!=null && !valid(stage,rows[i]));
            const winners=list=>list.filter(n=>n>0).length;
            const summary=[comparable.length?`入选 ${winners(comparable)} / ${comparable.length} 组`:'',
                trials.length?`试算 ${winners(trials)} / ${trials.length} 组`:''].filter(Boolean).join('，');
            const vs=beforeOnly?'':`<div class="lr-board-tools">
                <span>${base?`${target(s)} · 选参 ${change(previous?.total_roi)}，后来 ${change(base.total_roi)}。${summary?'后来跑赢的有 '+summary+'（只算有买入的组）。':'后来没有可比较的买入。'}`:'同期股票行情不完整，无法对比。'}</span>
                ${segment('选择对照',[btn('base','stock','直接买股票',!s.cash),btn('base','cash','持有现金',s.cash)])}</div>`;
            return `${vs}<table class="lr-board" aria-label="按选参时的表现排列，不受后段表现影响">
                <thead><tr><th>${pick?'勾选待测的规则':'点选规则看详情'}</th>${heading.map(h=>' <th>'+h+'</th>').join('')}<th>保存规则</th></tr></thead>
                <tbody>${contents}</tbody></table>${matrix(s,stage)}
                ${pick?`<div class="lr-reveal">
                    <span>${rows.some(x=>x.training.trade_count)?'可勾选有买入的规则。揭晓后锁定，想换规则需重新开始。':'未触发买入，没有可以锁定的规则。'}</span>
                    <button type="button" data-lr="reveal" ${s.busy || !s.chosen.size?'disabled':''}>${s.busy?'正在回放…':'锁定 '+s.chosen.size+' 组，揭晓后段'}</button>
                    <span role="status" class="v4-warning">${s.error?text(s.error):''}</span></div>`:''}
                ${integrity(s,stage)}`;
        }
        function integrity(s,stage) {
            const notes=[];
            if (stage.train.reasons.some(x=>['incomplete_quotes','warmup','short_window'].includes(x))) notes.push('选参期有行情缺口、预热不足或时段偏短。');
            if (stage.issues?.some(x=>['incomplete_quotes','warmup','short_window'].includes(x))) notes.push('后段行情不足，结果仅供观察。');
            if (stage.coverage) {
                const bad=Object.entries(stage.coverage).filter(([,v])=>!v.warmup_ok||v.missing[0]||v.unexpected[0]);
                if (bad.length) notes.push(symbols(bad.map(([k])=>k))+' 预热或行情不全。');
            }
            if (Object.keys(stage.results).length && Date.parse(stage.period.end)-Date.parse(stage.period.start)<189*DAY) notes.push('后段短于 190 天，不能据此判断稳定性。');
            return notes.length?`<p class="v4-warning">${notes.join(' ')}</p>`:'';
        }
        function heat(s,stage,row) {
            const w=s.result.v4_report.coverage.windows,r=stage.results[row.key];
            const cells=row.train_blocks.map((block,i)=>[block,w[i],false]);
            if (r) cells.push([r,stage.period,true]);
            return `<h4>换个时段，表现还一样吗？</h4>
                <div class="lr-heat">${cells.map(([m,period,last],i)=>{
                    const strength=Math.min(1,Math.abs(m.total_roi)/80);
                    const rgb=m.total_roi>0?'22,156,124':'220,94,60';
                    const bg=m.trade_count&&m.total_roi?`rgba(${rgb},${0.05+strength*.16})`:'#f1f4f7';
                    return `<div class="${last?'lr-later':''}" style="background:${bg}">
                        <b>${last?'后来':'第 '+(i+1)+' 段'}</b><small>${range(period)}</small>
                        <span>${gain(m)}</span><small>${m.trade_count} 笔 · 最多跌 ${pct(m.max_drawdown_pct)}</small></div>`;
                }).join('')}</div>
                <p class="lr-note">每格独立从 ${dollar(s.result.config.total_capital)} 开始。分段重置了现金和仓位，不能把收益直接相加。</p>`;
        }
        function scoreChart(s,stage,row) {
            const ref=contrast(stage,row,s.index);
            if (!ref) return '';
            const max=Math.max(1e-10,...ref.values.map(v=>Math.abs(v.gap)));
            const points=x=>(x>0?'+':'')+fmt(x,5);
            const risk=row.train_worst_drawdown-ref.rival.train_worst_drawdown;
            const edge=row.training.total_roi-ref.rival.training.total_roi;
            const diff=(v,name)=>name+(Math.abs(v)<0.005?'相同':(v>0?'高 ':'低 ')+fmt(Math.abs(v))+' 个百分点');
            return `<div class="lr-score-reason">
                <p>和${ref.label}相比，${diff(edge,'选参收益')}，${diff(risk,'最差跌幅')}。买入 ${row.training.trade_count} 笔，对方 ${ref.rival.training.trade_count} 笔。</p>
                ${details('分数差由哪些项目造成？',`<p>右边是优势，左边是劣势。各项相加是与${ref.label}的综合分差 ${points(ref.difference)}，分数不代表收益率。</p>
                    ${ref.values.map(item=>`<div class="lr-factor"><span>${item.factor}</span>${graph(item.gap,max)}<b class="${valueColor(item.gap)}">${points(item.gap)}</b></div>`).join('')}`)}
                </div>`;
        }
        function whyPanel(s,stage,row) {
            const e=row.evidence,t=stage.train, active=e.active;
            const ranks=(label,n,value)=>`<div><small>${label}</small><b>${value}</b>
                <div class="lr-meter"><i style="width:${n ? (active-n+1)*100/active : 0}%"></i></div>
                <span>${n?'第 '+n+' / '+active+' 组':'没有买入，不排名'}</span></div>`;
            const m=row.training;
            const changed=x=>Object.entries(x).map(([k,v])=>`${text(fields[k]||k)} ${text(row.params[k])} → ${text(v)}${k.endsWith('_days')?' 天':'%' }`).join('、');
            const variations=e.variations.map(x=>({name:changed(x.changed),roi:x.total_roi,dd:x.worst_dd,trades:x.trade_count,reasons:x.reasons}));
            const data=[{name:'原参数',roi:m.total_roi,dd:row.train_worst_drawdown,trades:m.trade_count,reasons:row.training_reasons},...variations];
            const max=Math.max(1,...data.map(v=>Math.abs(v.roi)));
            const summary=`<div class="lr-strength">
                ${ranks('累计收益，越高越靠前',e.return_rank,gain(m))}
                ${ranks('最差跌幅，越小越靠前',e.risk_rank,m.trade_count?pct(row.train_worst_drawdown):'—')}
                <div><small>盈利时段</small><b>${e.profitable_windows} / ${row.train_blocks.length}</b>
                <div class="lr-meter"><i style="width:${100*e.profitable_windows/row.train_blocks.length}%"></i></div>
                <span>共买入 ${m.trade_count} 笔</span></div>
                <div><small>微调后达标</small><b>${row.neighbor_passed} / ${row.neighbor_count}</b>
                <div class="lr-meter"><i style="width:${100*row.neighbor_pass_fraction}%"></i></div>
                <span>至少 4 组可打分，60% 达标</span></div></div>`;
            const variationChart=variations.length?`<div class="lr-variants">
                ${data.map(x=>`<div><span>${x.name}</span>${graph(x.roi,max)}
                    <b>${x.trades?change(x.roi):'没买入'}</b><small>最差跌幅 ${pct(x.dd)} · ${x.trades} 笔</small>
                    <strong class="${x.reasons.length?'lr-limit':'v4-up'}">${x.reasons.length?'未达标':'初筛通过'}</strong></div>`).join('')}
                </div>`:'<p>这批候选中没有足够接近的规则，无法判断改动后是否仍可靠。</p>';
            return `${summary}${scoreChart(s,stage,row)}
                <p class="lr-note">两项名次都在有买入的 ${active} 组中比较，允许并列。最差跌幅取连续回放和各段回放中的最大值。</p>
                ${heat(s,stage,row)}
                <h4>参数只改一点，历史成绩会变多少？</h4>
                <p>本轮 ${t.evaluated} 组中，${t.enough_variations} 组有至少 4 组相近参数可比。下面只列这组实际试过的改动。</p>${variationChart}
                ${details('查看这组的选参分数',
                    `<p>先看扣费后收益、最差跌幅、买入次数和有交易的时段。正分按笔数打折，交易越少折扣越大。</p>
                    <p>自身分数 ${score(row.train_score)} · 相近参数的中间分 ${score(row.neighbor_median_score)} · ${row.stable?'两项各占一半，综合分 '+score(row.plateau_score):'未达到所有条件，不计入正式名次'}。</p>
                    <p>要满足全部条件，至少买入 6 笔、覆盖 2 段、扣费后盈利、最差跌幅不超过 ${s.result.config.max_drawdown_limit}%、分数为正。至少 4 组相近参数能打分，全部相近组合中至少 60% 通过初筛且中间分为正。</p>`)}`;
        }

        function outcome(s,stage,row) {
            const m=stage.results[row.key], b=benchmark(s,stage), cfg=s.result.config;
            if (!m) return stage.final?'这组没有使用最后一段行情。':stage.manual&&!stage.locked?'后段尚未揭晓。':'这组没有勾选，未运行。';
            if (!m.trade_count) return '后来没有买入，不能按空仓判赢。';
            const gap=spread(m,b);
            const against=gap==null?'':gap===0?'，和'+target(s)+'持平':
                `，${gap>0?'跑赢':'跑输'}${target(s)} ${fmt(Math.abs(gap))} 个百分点`;
            const verdict=`后来${m.total_roi===0?'持平':(m.total_roi>0?'赚了 ':'亏了 ')+pct(Math.abs(m.total_roi))}${against}。`;
            const dd=m.max_drawdown_pct>cfg.max_drawdown_limit?`从高点最多跌 ${pct(m.max_drawdown_pct)}，超过 ${cfg.max_drawdown_limit}% 筛选线。`:'';
            return verdict+dd+(m.trade_count<2?'只有一笔买入。':'');
        }
        function comparePanel(s,stage,row) {
            const old=row.training,next=stage.results[row.key],base=benchmark(s,stage,true),future=benchmark(s,stage);
            const lines=[
                ['累计收益',gain(old),gain(next)],
                ['年化收益',rate(old,stage.train),rate(next,stage.period)],
                ['从高点最多跌',old.trade_count?pct(old.max_drawdown_pct):'—',next?.trade_count?pct(next.max_drawdown_pct):'—'],
                ['买入笔数',old.trade_count,next?.trade_count??'—'],
                ['期末资金',dollar(old.final_equity),next?dollar(next.final_equity):'—'],
                [target(s),change(base?.total_roi),next?change(future?.total_roi):'—'],
                ['相差（百分点）',delta(spread(old,base)),delta(spread(next,future))]
            ];
            const selected=next&&!s.history?stage.period:stage.train;
            return `<div class="lr-compare">
                <div class="lr-values"><h4>同一组规则，分开看两段</h4>
                ${table(['项目','选参时','后来'],lines)}
                <p class="lr-note">两段长短不同，年化便于比较。不足一年不显示年化。</p></div>
                <div class="lr-visual">
                    <header>${next?segment('查看哪一段',[btn('history','yes','选参时',s.history),btn('history','no','后来',!s.history)]):'<h4>选参时</h4>'}
                    ${segment('曲线指标',[btn('curve','balance','资金',!s.dd),btn('curve','dd','从高点跌幅',s.dd)])}</header>
                    <div class="lr-chart" role="img" aria-label="${range(selected)} 的规则与${target(s)}对比图"></div>
                    <div class="lr-legend"><span>${range(selected)}</span>
                        <button type="button" data-lr="overlay" aria-pressed="${s.showAll}">${s.showAll?'仅看这一组':'叠加其他组'}</button></div>
                </div></div>
                <p class="lr-note">每段每组各从 ${dollar(s.result.config.total_capital)} 重来，仓位不带到下一段。${s.cash?'现金按零收益计算。':'正股按期初等额买入并持有，不扣期权费用。'}期权价格由股价估算，期末剩余仓位按当时价格计入。</p>
                ${heat(s,stage,row)}`;
        }
        function pnlPanel(s,stage,row) {
            const list=s.result.v4_report.development_symbols, before=row.training, later=stage.results[row.key];
            const left=amounts(before,list),right=amounts(later,list);
            let lead='';
            const best=left?.reduce((a,b)=>b.pnl>a.pnl?b:a);
            if (best?.pnl>0 && list.length>1) {
                const next=right?.find(x=>x.symbol===best.symbol);
                const positives=left.reduce((sum,x)=>sum+Math.max(0,x.pnl),0);
                lead=`选参时，${text(best.symbol)} 的期权赚了 ${dollar(best.pnl)}，占所有盈利股票合计利润的 ${fmt(100*best.pnl/positives,1)}%。`;
                if (next) lead+='后来这只股票'+(!next.count?'没有买入':!next.pnl?'盈亏持平':
                    (next.pnl>0?'赚了 ':'亏了 ')+dollar(Math.abs(next.pnl)))+'。';
            }
            const peak=Math.max(1,...[...(left||[]),...(right||[])].map(x=>Math.abs(x.pnl)));
            const cell=x=>x?.count?`<span class="lr-money">${graph(x.pnl,peak)}<b class="${valueColor(x.pnl)}">${x.pnl<0?'−':x.pnl>0?'+':''}${dollar(Math.abs(x.pnl))}</b>
                <small>${x.count} 笔${x.open?' · 未卖完 '+x.open+' 笔':''}</small></span>`:x?'没买入':'—';
            const rows=list.map((name,i)=>`<div><b>${text(name)}</b><div>${cell(left?.[i])}</div><div>${cell(right?.[i])}</div></div>`).join('');
            return `<h4>哪只股票的期权赚了钱，哪只拖累了结果？</h4>
                ${lead?'<p class="lr-insight">'+lead+'</p>':''}
                <div class="lr-pnl"><div><b>股票</b><b>选参时</b><b>后来</b></div>${rows}</div>
                <p class="lr-note">按买入股票分组，显示整段美元盈亏，包含未平仓估值。每组按相同本金独立回放，两段时长不同。</p>
                <div class="lr-trades"><h4>选参时 · ${range(stage.train)}</h4>${purchases(before.activity)||'<p>没有买入记录。</p>'}
                ${later?`<h4>后来 · ${range(stage.period)}</h4>${purchases(later.activity)||'<p>没有买入记录。</p>'}`:''}</div>`;
        }
        function detail(s,stage) {
            const row=stage.train.diagnostics[s.index], cfg=s.result.config;
            const functions={reason:whyPanel,compare:comparePanel,pnl:pnlPanel};
            const lead=title(stage,row,s.index);
            return `<div class="lr-card" id="leapsRuleDetail">
                <header><h3>${lead} · ${short(row.params)}</h3>
                ${segment('查看规则详情',[btn('panel','reason','入选依据',s.tab==='reason'),
                    btn('panel','compare','前后表现',s.tab==='compare'),btn('panel','pnl','盈亏明细',s.tab==='pnl')])}</header>
                <div class="lr-summary">
                   <p><b>当时</b>${fitText(stage,row,s.index,cfg.max_drawdown_limit)}</p>
                   <p><b>后来</b>${outcome(s,stage,row).replace(/^后来/,'')}</p>
                </div>
                <details class="lr-rules"><summary>完整买卖规则 · 冷却 ${row.params.cooldown_days} 天 · 首档 ${row.params.stage1_days} 天 · 二档 ${row.params.stage2_days} 天</summary>
                  ${params(row.params)}
                  <p>买入看近 120 个交易日高点和布林下轨。${cfg.guarded?'收盘还要高于 200 日均线，下一交易日收盘模拟买入。130 天内总共最多两笔，同一只限一笔。':'满足条件当天收盘模拟买入，可重复买入。'}每笔 ${dollar(cfg.total_capital*row.params.position_pct/100)}。每档按初始持仓比例卖一次，约 130 天清仓。${cfg.max_drawdown_limit}% 是筛选条件，不会触发自动卖出。</p>
                </details>
                ${functions[s.tab](s,stage,row)}
            </div>`;
        }
        function html(s) {
            const stage=s.rounds[s.step];
            const subtitle=stage.manual?`<p class="lr-note">这是自选历史回放，使用所有勾选股票。已反复查看的历史无法代替未来表现。${stage.hash?'后段行情记录 '+text(stage.hash.slice(0,12))+'。':''}</p>`:'';
            const save=s.offline || (stage.manual&&!stage.locked)?'':`<div class="lr-export">
                <button type="button" data-lr="download" ${s.saving?'disabled':''}>${s.saving?'正在打包…':'保存本次图表'}</button>
                <span role="status">${text(s.savedMessage||'下载到本机，保留当时的参数、排名和盈亏，可离线查看。')}</span></div>`;
            const content=s.fixed?consistent.render(s,stage):header(s,stage)+board(s,stage)+detail(s,stage);
            return `<section class="lr-workspace">${consistent.tabs(s,stage)}${content}${subtitle}${save}</section>`;
        }
        function series(s) {
            const stage=s.rounds[s.step],rows=stage.train.diagnostics,focus=rows[s.index];
            const history=s.history||!stage.results[focus.key],capital=s.result.config.total_capital;
            const bench=benchmark(s,stage,history);
            const traces=[];
            function add(nav,name,color,selected,baseline=false) {
                if (!nav?.length) return;
                let peak=capital;
                const y=nav.map(([,v])=>{
                    peak=Math.max(peak,v);
                    return s.dd?100*(v/peak-1):v;
                });
                traces.push({x:nav.map(n=>n[0]),y,type:'scatter',mode:nav.length>1?'lines':'markers',
                    name,line:{color,width:selected?2.6:baseline?1.8:1.45,dash:baseline?'dot':'solid'},
                    opacity:selected||baseline?1:.75,hovertemplate:name+' · '+(s.dd?'%{y:.2f}%':'$%{y:,.2f}')+'<extra></extra>'});
            }
            const primary=history?focus.training:stage.results[focus.key];
            const nav=primary.nav_curve||[];
            add(s.cash?nav.map(([d])=>[d,capital]):bench?.nav_curve,target(s),'#687e92',false,true);
            for (const [i,row] of rows.entries()) {
                if (i===s.index||!s.showAll) continue;
                const m=history?row.training:stage.results[row.key];
                if (m?.trade_count) add(m.nav_curve,title(stage,row,i),colors[i],false);
            }
            add(nav,title(stage,focus,s.index),colors[s.index],true);
            return traces;
        }
        function chart() {
            const plot=root?.querySelector('.lr-chart');
            if (!plot) return;
            const traces=series(state);
            if (typeof Plotly==='undefined'||!traces.length) {
                plot.textContent='没有可用曲线，请查看左侧数据。';
                return;
            }
            const dd=state.dd,cap=state.result.config.total_capital;
            const layout={
                autosize:true,margin:{l:65,r:14,t:8,b:36},paper_bgcolor:'rgba(0,0,0,0)',plot_bgcolor:'#f9fbfd',
                font:{family:'system-ui, sans-serif',size:11,color:'#415973'},dragmode:false,hovermode:'x unified',
                hoverlabel:{bgcolor:'#ffffff',font:{size:12}},showlegend:true,
                legend:{orientation:'h',x:0,y:1.01,yanchor:'bottom',itemclick:false,itemdoubleclick:false},
                xaxis:{type:'date',fixedrange:true,showgrid:false,nticks:plot.clientWidth<430?3:5,
                       tickformat:'%Y-%m',hoverformat:'%Y-%m-%d',automargin:true},
                yaxis:{fixedrange:true,gridcolor:'#dfe7ef',nticks:5,tickprefix:dd?'':'$',ticksuffix:dd?'%':'',
                       tickformat:dd?'.1f':',.0f',automargin:true,rangemode:dd?'tozero':'normal',zeroline:false},
                shapes:[{type:'line',xref:'paper',x0:0,x1:1,y0:dd?0:cap,y1:dd?0:cap,
                    line:{width:1,dash:'dash',color:'#9aacbd'},layer:'below'}]
            };
            Plotly.newPlot(plot,traces,layout,{displayModeBar:false,scrollZoom:false,responsive:false});
            if (typeof ResizeObserver!=='undefined') {
                observer=new ResizeObserver(()=>{
                    if (plot.isConnected && plot.clientWidth>0 && plot.clientHeight>0) Plotly.Plots.resize(plot);
                });
                observer.observe(plot);
            }
        }

        function clearChart() {
            observer?.disconnect();
            observer=null;
            const old=root?.querySelector('.lr-chart');
            if (old && typeof Plotly!=='undefined' && old.data) Plotly.purge(old);
        }
        function paint(focus) {
            const open=['.lr-how','.lr-rules','.lr-matrix details','.lr-score-reason details','.ls-budget','.ls-screen'].filter(q=>root.querySelector(q)?.open);
            clearChart();
            root.innerHTML=html(state);
            for (const q of open) root.querySelector(q)?.setAttribute('open','');
            if (!state.offline) favorites.sync();
            else if (state.offline.site) {
                const heading=root.querySelector('.lr-board th:last-child');
                if (heading) heading.textContent='复用规则';
                for (const b of root.querySelectorAll('button[data-rule]')) {
                    const a=document.createElement('a');
                    a.className='lr-open';
                    a.href=state.offline.site+'#leaps-rule='+b.dataset.rule;
                    a.target='_blank';
                    a.rel='noreferrer';
                    a.textContent='带去回放 ↗';
                    b.replaceWith(a);
                }
            }
            else root.querySelectorAll('[data-fav]').forEach(x=>x.hidden=true);
            chart();
            const scroller=root.querySelector('.ls-matrix .v4-scroll');
            if (scroller && scroller.scrollWidth>scroller.clientWidth+1) {
                root.querySelector('.ls-pan').hidden=false;
                const selected=scroller.querySelector('thead .ls-current');
                const offset=selected.getBoundingClientRect().right-scroller.getBoundingClientRect().right;
                if (offset>0) scroller.scrollLeft=Math.ceil(offset)+6;
            }
            if (focus) root.querySelector(focus)?.focus({preventScroll:true});
        }
        async function saveCharts(s) {
            if (s.offline || s.saving) return;
            function status(message,saving) {
                s.savedMessage=message;
                s.saving=saving;
                if (s!==state) return;
                const b=root.querySelector('[data-lr=download]');
                b.disabled=saving;
                b.textContent=saving?'正在打包…':'保存本次图表';
                b.nextElementSibling.textContent=message;
            }
            status('准备离线图表，不重新请求行情。',true);
            try {
                await LeapsArchive.download(s);
                status('已请求下载。用浏览器打开 HTML 文件就能查看这次结果。',false);
            } catch {
                status('图表下载失败，请检查网络后重试。本次结果仍保留在页面上。',false);
            }
        }
        async function reveal() {
            if (leapsGaRunning || state.busy) return;
            const current=state;
            try {
                const payload=lockedPayload(current);
                current.busy=true;
                current.error='';
                leapsGaRunning=true;
                document.getElementById('leapsGaRunBtn').disabled=true;
                paint();
                const response=await fetch(leapsGaEndpoint,{method:'POST',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify(payload)});
                const data=await response.json().catch(()=>null);
                if (state!==current) return;
                if (!response.ok || !data?.success) throw new Error(data?.message || '未能取得后段行情，可以重试。');
                accept(current,data.result);
                document.getElementById('leapsGaStatus').textContent='已用当时勾选的 '+payload.rules.length+' 组完成后段回放';
            } catch (e) {
                current.error=e.message || '检验失败，请重试。';
            } finally {
                current.busy=false;
                leapsGaRunning=false;
                document.getElementById('leapsGaRunBtn').disabled=false;
                LeapsV4.refresh();
                if (state===current) {
                    paint('[data-lr="rule"][aria-pressed="true"]');
                    if (current.rounds[current.step].locked) root.scrollIntoView({block:'start'});
                }
            }
        }
        function choose(e) {
            if (state.busy || !e.target.matches('input[data-select]')) return;
            const stage=state.rounds[state.step], row=stage.train.diagnostics[Number(e.target.dataset.select)];
            if (!stage.manual || stage.locked || !row.training.trade_count) return;
            if (e.target.checked) state.chosen.add(row.key);
            else state.chosen.delete(row.key);
            const b=root.querySelector('[data-lr="reveal"]');
            b.disabled=!state.chosen.size;
            b.textContent='锁定 '+state.chosen.size+' 组，揭晓后段';
        }
        function handle(e) {
            if (state.busy || e.target.closest('[data-fav],label,input,a')) return;
            const row=e.target.closest('tr[data-index],[data-fixed-index]');
            const button=e.target.closest('button[data-lr]');
            if (!row&&!button) return;
            const kind=button?.dataset.lr||'rule', v=button?.dataset.choice??row?.dataset.index??row?.dataset.fixedIndex;
            const s=state;
            switch (kind) {
                case 'view':
                    if (s.rounds[s.step].locked) return;
                    if (v==='original') Object.assign(s,context(s.result));
                    else fixed.activate(s,v);
                    break;
                case 'slice': s.slice=v; break;
                case 'metric': s.metric=v; break;
                case 'stage':
                    s.step=Number(v);s.index=0;
                    s.history=!Object.keys(s.rounds[s.step].results).length;
                    if (s.history) s.tab='reason';
                    break;
                case 'rule':
                    s.index=Number(v);
                    if (s.rounds[s.step].results[s.rounds[s.step].train.diagnostics[s.index].key]) s.history=false;
                    break;
                case 'base': s.cash=v==='cash'; break;
                case 'history': s.history=v==='yes'; break;
                case 'curve': s.dd=v==='dd'; break;
                case 'overlay': s.showAll=!s.showAll; break;
                case 'panel': s.tab=v; break;
                case 'reveal': reveal(); return;
                case 'download': saveCharts(s); return;
                default: return;
            }
            paint('[data-lr="'+kind+'"]'+(v==null?'':'[data-choice="'+v+'"]'));
            if (kind==='rule' && window.innerWidth<720 && !button?.closest('.ls-matrix')) {
                root.querySelector('.lr-card')?.scrollIntoView({block:'start'});
            }
            if (kind==='view') root.scrollIntoView({block:'start'});
        }
        function unmount() {
            clearChart();
            root?.removeEventListener('click',handle);
            root?.removeEventListener('change',choose);
            state=null;
            root=null;
        }
        function mount(node,result,offline=false) {
            unmount();
            root=node;
            state=context(result);
            state.offline=offline;
            const first=offline?.view ? offline.view.fixed : 'all';
            if (first) fixed.activate(state,first);
            if (offline?.view) {
                if (offline.after) {
                    state.chosen=new Set(offline.after.comparisons.map(x=>x.key));
                    accept(state,offline.after);
                }
                Object.assign(state,offline.view);
            }
            root.addEventListener('click',handle);
            root.addEventListener('change',choose);
            paint();
        }
        return {mount,unmount,context,accept,lockedPayload,html,series,amounts,spread,contrast};
    }
    return {create};
})();
if (typeof module!=='undefined') module.exports=LeapsReview;
