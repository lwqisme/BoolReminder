/* LEAPS preview controls and a read-only report. Pure HTML renderer also tested in Node. */
const LeapsV4 = (() => {
    'use strict';
    const favorites = typeof module==='undefined' ? LeapsFavorites : require('./leaps_ga_favorites.js');
    const example = ['QQQ.US','GOOGL.US','TSLA.US','TSM.US'];
    const $ = id => document.getElementById(id);
    const val = id => $(id).value;
    const active = () => document.querySelector('input[name="leapsGaEngine"]:checked').value;
    const text = x => String(x ?? '—').replace(/[&<>"']/g, ch => (
        {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch]));
    const fmt = (x, digits=2) => x == null || !Number.isFinite(Number(x)) ? '—' : Number(x).toFixed(digits);
    const pct = (x, signed=false) => x == null ? '—' : (signed && x>0 ? '+' : '') + fmt(x)+'%';
    const score = x => fmt(x, 4);
    const range = w => text(w.start)+' 至 '+text(w.end);
    const dollar = x => '$'+Number(x).toLocaleString('en-US',{maximumFractionDigits:2});
    const change = x => `<strong class="${x > 0 ? 'v4-up' : x < 0 ? 'v4-down' : ''}">${pct(x,true)}</strong>`;
    const status = code => ({passed:'通过本次检验', failed:'未通过检验', insufficient:'样本不足'}[code] || '未执行');
    const labels = {
        warmup:'指标预热不完整', short_window:'窗口不足 190 日或 120 个交易日', incomplete_quotes:'交易日行情缺失或错位',
        insufficient_trades:'交易次数或活跃窗口不足', drawdown:'回撤超限', nonpositive_return:'扣费后未盈利',
        nonpositive_score:'评分不为正', no_score:'无活跃样本', few_neighbors:'可评分的邻居不足 4 个',
        training_failed:'没有同时满足交易数、收益、回撤和评分的训练候选', no_plateau:'邻近参数表现不稳定',
        no_sealed_symbols:'不足四个标的，未做独立标的验证', wf_gate:'滚动验证未通过，未开启最终测试',
        retrain_gate:'开发期重训没有稳定入选参数，未开启最终测试'
    };
    const why = codes => (codes || []).map(c => text(labels[c] || c)).join(' · ');
    const badge = (type, label) => `<span class="v4-badge v4-${text(type)}">${text(label || status(type))}</span>`;
    const table = (head, rows) => `<div class="v4-scroll" tabindex="0"><table><thead><tr>${head.map(x => '<th>'+text(x)+'</th>').join('')}</tr></thead><tbody>${
        rows.map(row => '<tr>'+row.map(x => '<td>'+x+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`;
    const details = (title, content) => `<details><summary>${title}</summary>${content}</details>`;
    const symbols = list => list.map(text).join('、') || '无';
    const review = (typeof module==='undefined' ? LeapsReview : require('./leaps_ga_review.js')).create({
        text,fmt,pct,range,dollar,change,score,details,table,params,purchases,favorites,why,symbols,status
    });
    function completion(result) {
        const screen=result.v4_report.fixed?.screens.all;
        if (!screen) return '已完成 · '+status(result.v4_report.status);
        const n=screen.diagnostics.length;
        return !n?'未找到满足全部条件的固定规则':result.mode==='shortlist'?
            `已列出 ${n} 组，等待你勾选`:`已完成 · 固定规则榜 ${n} 组`;
    }

    function refresh() {
        const v4 = active() === 'v4';
        $('leapsGaMainPanel').dataset.engine = active();
        $('leapsGaSeed').placeholder = v4 || active() === 'v3' ? '默认 7' : '空为随机';
        for (const key of ['MutationRate','CrossoverRate']) {
            $('leapsGa'+key).closest('label').hidden = v4 || active() === 'v3';
        }
        const selected = getLeapsGaSelectedSymbols();
        $('leapsV4UniverseHint').textContent = `已选 ${selected.length} 个`;
        const manual = v4 && $('leapsPickFirst').checked;
        if (!leapsGaRunning) $('leapsGaRunBtn').textContent=manual ? '先看候选规则' : '🚀 开始进化';
        if (!v4) return;
        const guarded = val('leapsV4Guard') === 'on';
        const cap = Math.min(10, Number(val('leapsV4DD')) / 4);
        $('leapsV4Policy').textContent = guarded
            ? `单笔 ≤ ${Number(cap.toFixed(3))}% · 130 天至多 2 笔，同标的 1 笔。收盘高于 200 日均线才考虑信号，次日收盘模拟买入。`
            : '原始仓位按初始资金固定分配，允许重复开仓。信号日收盘模拟买入。';
        const start = val('leapsGaStart'), end = val('leapsGaEnd');
        const cutoff = $('leapsCutoff');
        $('leapsCutoffLabel').hidden=!manual;
        if (manual && start && end && end>start && !cutoff.dataset.edited) {
            const point = new Date(+new Date(start) + Math.floor((new Date(end)-new Date(start))/86400000*2/3)*86400000);
            const december = point.getUTCFullYear()+'-12-31';
            cutoff.value = december<end ? december : point.toISOString().slice(0,10);
        }
        $('leapsRunNote').textContent = manual ? '先取分界日及以前的行情。勾好规则，再看后面一段。' :
            '挑出多段赚钱的规则，再看每一年。也可以前两段选、后两段验。';
        const n=Number(val('leapsGaPopSize')),g=Number(val('leapsGaGenerations'));
        const roundCap=Math.ceil(450/n);
        $('leapsBudgetNote').textContent=n>0&&g>0?`${n} 组 × ${g} 代，最多试 ${Math.min(n*g,450)} 组。`+
            (n*g>=450?`第 ${roundCap} 代已到 450 组上限，再加代数不会多试。`:
                roundCap<=100?`每轮 ${n} 组时，${roundCap} 代可达到 450 组上限。`:'最多试 450 组。'):'';
        const news = [];
        const foreign = selected.filter(s => /\.[A-Z]{2,3}$/i.test(s) && !/\.US$/i.test(s));
        if (foreign.length) news.push('只支持美股，请取消 '+foreign.join('、'));
        if (!manual && selected.length < 4) news.push('少于四只，无法单独留一只做检验');
        if (manual && new Date(cutoff.value)-new Date(start) < 759*86400000) news.push('前段不足 760 天，只能做试算');
        if (!manual && new Date(end)-new Date(start) < 1947*86400000) news.push('建议多选几年');
        if (end > $('leapsGaEnd').dataset.last) news.push('收盘行情截至 '+$('leapsGaEnd').dataset.last);
        if (document.querySelector('input[name="leapsGaCapitalMode"]:checked').value !== 'fixed') news.push('请在更多设置里选固定仓位');
        $('leapsV4Dates').hidden=start==='2018-01-01' && end===$('leapsGaEnd').dataset.last;
        $('leapsV4Sample').hidden=selected.length===example.length && example.every(s=>selected.includes(s));
        $('leapsV4Hint').textContent = (guarded ? 'V4.1 限制重复买入' : 'V4.0 允许重复买入')+
            (news.length?'  ·  '+news.join('  ·  '):'');
        $('leapsV4Hint').classList.toggle('v4-warning', !!news.length);
    }

    function init() {
        const end = $('leapsGaEnd'), start = $('leapsGaStart');
        const preview = !!document.body.dataset.leapsPreview;
        let saved = {}, engine;
        try {
            saved = JSON.parse(localStorage.getItem('strategyLabAutoDefaults') || '{}').leapsGa || {};
            engine = localStorage.getItem('leapsGaEngine');
            if (preview && !localStorage.getItem('leapsV4UpgradeInitialized')) {
                if (!engine || engine === 'v3') {
                    document.querySelector('input[name="leapsGaEngine"][value="v4"]').checked = true;
                    localStorage.setItem('leapsGaEngine','v4');
                }
                localStorage.setItem('leapsV4UpgradeInitialized','1');
            }
        } catch (_) { /* storage is optional */ }
        const oldDefaults = !saved.v4DatesSaved && saved.leapsGaStart === '2024-01-01' &&
                            saved.leapsGaEnd === '2025-06-01';
        if (preview && active()==='v4' && oldDefaults) start.value='2018-01-01';
        if ((preview && active()==='v4' && (oldDefaults || !saved.leapsGaEnd)) || saved.followLatest) {
            end.value = end.dataset.last;
            end.dataset.follow = '1';
        }
        end.addEventListener('input', () => {end.dataset.follow = '0';});
        $('leapsCutoff').addEventListener('input',e=>{e.target.dataset.edited='1';});
        $('leapsCutoff').addEventListener('change',e=>{e.target.dataset.edited='1';});
        $('leapsV4Dates').addEventListener('click', () => {
            start.value='2018-01-01';
            end.value=end.dataset.last;
            end.dataset.follow='1';
            refresh();
            autoSaveParameterLabDefaults();
        });
        $('leapsV4Sample').addEventListener('click', () => {
            document.querySelectorAll('.leaps-ga-symbol-cb').forEach(cb => {cb.checked=example.includes(cb.value);});
            refresh();
            autoSaveParameterLabDefaults();
        });
        $('leapsGaSymbolsGrid').addEventListener('change', autoSaveParameterLabDefaults);
        $('leapsGaMainPanel').addEventListener('change', refresh);
        $('leapsGaMainPanel').addEventListener('input', refresh);
        refresh();
        favorites.init({text,params,dollar,performance,pct,change,range,table,details,refresh});
    }

    function validate() {
        if (document.querySelector('input[name="leapsGaCapitalMode"]:checked').value !== 'fixed') {
            $('leapsAdvanced').open=true;
            throw new Error('请在更多设置里选择固定仓位');
        }
        for (const name of ['leapsGaStart','leapsGaEnd','leapsV4Cost','leapsV4DD','leapsGaTotalCapital',
                            'leapsGaPopSize','leapsGaGenerations']) {
            if (!val(name) || !$(name).checkValidity()) {
                if ($(name).closest('#leapsAdvanced')) $('leapsAdvanced').open=true;
                $(name).focus();
                throw new Error('请检查 '+$(name).closest('label').textContent.trim());
            }
        }
        if (val('leapsGaStart') >= val('leapsGaEnd')) throw new Error('结束日期要晚于开始日期');
        if (val('leapsTicker').trim() && !$('leapsSymbolEntry').hidden)
            throw new Error('先确认添加的股票，再运行。');
        if ($('leapsPickFirst').checked) {
            const cut=val('leapsCutoff');
            if (!cut || new Date(cut)-new Date(val('leapsGaStart'))<7*86400000 || cut>=val('leapsGaEnd'))
                throw new Error('选参至少需要 8 天，分界日要早于结束日期。');
            if (val('leapsGaEnd')>$('leapsGaEnd').dataset.last)
                throw new Error('结束日期请选 '+$('leapsGaEnd').dataset.last+' 或更早。');
        }
    }

    function params(p) {
        const mode = {touch:'触及下轨',bounce:'回到带内',both:'触及或回升'}[p.entry_mode] || p.entry_mode;
        return `<div class="v4-params"><span>高点回撤 ${text(p.drawdown_threshold_pct)}% · ${text(mode)}</span>
            <span>单笔 ${text(p.position_pct)}% · 冷却 ${text(p.cooldown_days)} 天</span>
            <span>第 1 档 ≥ ${text(p.stage1_days)} 天，涨 ${text(p.stage1_profit)}% 卖 ${text(p.stage1_sell)}%</span>
            <span>第 2 档 ≥ ${text(p.stage2_days)} 天，涨 ${text(p.stage2_profit)}% 卖 ${text(p.stage2_sell)}%</span></div>`;
    }

    // Explain the exact row that generated the return, never a later re-fit.
    function ruleCard(t, cfg, observed, title, period, universe) {
        const row=t.diagnostics[0], p=row.params, c=t.counts;
        const entry = {touch:'收盘碰到或跌破布林下轨', bounce:'前一天收在布林下轨或以下，今天收回下轨上方',
            both:'收盘触及或跌破布林下轨，或从下轨下方收回'}[p.entry_mode];
        const delay = cfg.guarded ? '股价还要高于 200 日均线，下一交易日收盘买入' : '信号当天收盘买入';
        const cost = dollar(cfg.total_capital*p.position_pct/100);
        const reason = row.training_reasons.includes('insufficient_trades')
            ? `过去买了 ${row.training.trade_count} 次，分布在 ${row.components.active_windows} 个时段，要求至少 6 次且分布在两个时段。`
            : row.training_reasons.length ? why(row.training_reasons)+'。'
            : row.neighbor_scored<4 ? '相近的方案太少，无法判断稳定性。'
            : `微调后，${row.neighbor_count} 组里有 ${row.neighbor_passed} 组也达标。`;
        return `<div class="v4-rule"><header><h4>${text(title)}</h4>${favorites.button(p,cfg,period,universe)}</header>
            <dl><dt>买点</dt><dd>比近 120 个交易日高点低至少 ${text(p.drawdown_threshold_pct)}%，${entry}。${delay}。</dd>
            <dt>买多少</dt><dd>每笔 ${text(p.position_pct)}%（${cost}），买入后停 ${text(p.cooldown_days)} 天。${cfg.guarded?'130 天内共买至多两笔，同一只限一笔。':''}</dd>
            <dt>怎么卖</dt><dd>持满 ${text(p.stage1_days)} 天且期权涨 ${text(p.stage1_profit)}%，卖 ${text(p.stage1_sell)}%。满 ${text(p.stage2_days)} 天且涨 ${text(p.stage2_profit)}%，卖 ${text(p.stage2_sell)}%。每档按原始仓位卖一次，最多卖完余仓。约 130 天清仓。</dd></dl>
            ${observed?'<small>这组没通过筛选，仅用来展示买卖过程。</small>':''}
            <p>${t.evaluated} 组里，${c.gate_passed} 组符合初筛，${c.stable} 组在旧行情里微调后仍达标。${reason}</p></div>`;
    }

    function purchases(m) {
        if (!m?.purchases?.length) return '';
        const items = m.purchases.map(t => [text(t.symbol), text(t.entry), text(t.end),
            dollar(t.premium), t.open_pct ? '剩余 '+pct(t.open_pct) : '已平仓',
            `<span class="${t.pnl<0?'v4-down':'v4-up'}">${dollar(t.pnl)}</span>`]);
        return details(`逐笔买入 · ${items.length} 笔 · 有持仓 ${m.active_days} / ${m.trading_days} 个交易日`,
            table(['标的','买入日','卖完或估值日','投入含费','期末状态','扣费盈亏'],items)+
            '<p>持仓天数含买卖当日，重叠持仓只计一天。分批卖出仍算一笔买入，剩余按期末价格估值。</p>');
    }

    function curve(m, capital) {
        const nav = m.nav_curve || [];
        if (nav.length < 2 || !m.trade_count) return '';
        const ys = nav.map(n => n[1]), low = Math.min(capital, ...ys), high = Math.max(capital, ...ys);
        const y = x => 60 - 54 * (x-low) / Math.max(.001,high-low);
        const points = nav.map((n,i) => fmt(360*i/(nav.length-1),1)+','+fmt(y(n[1]),1)).join(' ');
        return `<svg viewBox="0 0 360 66" role="img" aria-label="独立初始资金的模拟净值。虚线为初始资金" preserveAspectRatio="none">
            <path stroke="#a1afbe" stroke-dasharray="4 4" d="M0 ${y(capital)} H360"/>
            <polyline fill="none" stroke="${m.total_roi >= 0 ? '#087966' : '#bd432e'}" stroke-width="1.7"
             vector-effect="non-scaling-stroke" points="${points}"/></svg>
            <div class="v4-dates"><span>${text(nav[0][0])} · ${dollar(capital)}</span><span>${text(nav.at(-1)[0])} · ${dollar(m.final_equity)}</span></div>`;
    }

    function performance(m, bench, capital) {
        const value = m.trade_count ? change(m.total_roi) : '<strong>空仓</strong>';
        return `<div class="v4-numbers"><div>扣费后收益${value}</div><div>从高点最多跌<strong>${pct(m.max_drawdown_pct)}</strong></div>
            <div>买入<strong>${m.trade_count} 笔</strong></div></div>
            ${curve(m, capital)}
            <p>直接买股票 ${change(bench?.total_roi)}，从高点最多跌 ${pct(bench?.max_drawdown_pct)}。</p>
            ${purchases(m.activity)}`;
    }

    function counts(t) {
        const c=t.counts;
        return `<div class="v4-counts"><span>共 ${t.evaluated} 组</span><span>有买入 ${t.evaluated-c.no_trades}</span>
            <span>零买入 ${c.no_trades}</span><span>交易不足 ${c.insufficient_trades}</span>
            <span>回撤超限 ${c.drawdown}</span><span>未盈利 ${c.nonpositive_return}</span><span>评分 ≤ 0 有 ${c.nonpositive_score} 组</span>
            <span>盈利但评分 ≤ 0 有 ${c.positive_return_nonpositive_score} 组</span>
            <span>训练达标 ${c.gate_passed}</span><span>邻域不足 ${c.few_neighbors}</span>
            <span>孤立高分 ${c.isolated}</span><span>稳定 ${c.stable}</span></div>`;
    }

    function diagnostics(t,cfg,report) {
        const windows=report.coverage.windows;
        return t.diagnostics.map((r,i) => {
            const m=r.training, c=r.components;
            const state = !m.trade_count ? '没有买入 · 不排名' : r.stable ? '旧行情初筛通过' :
                r.training_reasons.length ? why(r.training_reasons) : r.neighbor_scored<4 ? '相近方案太少' : '改动后不稳定';
            const parts=r.train_blocks.map((b,j)=>['第 '+(j+1)+' 段 · '+range(windows[j]), change(b.total_roi), pct(b.max_drawdown_pct), b.trade_count, b.open_positions]);
            return `<details class="v4-row">
                <summary><b>${m.trade_count ? '第 '+(i+1)+' 组' : '未排名'}</b><span>历史收益 ${m.trade_count ? change(m.total_roi) : '—'}</span>
                    <span>从高点最多跌 ${pct(m.max_drawdown_pct)}</span>
                    <span>${m.trade_count} 笔</span>
                    ${badge('neutral',state)}${favorites.button(r.params,cfg,t,report.development_symbols)}</summary>
                <div class="v4-row-body">${params(r.params)}
                <p>上面是全程连续跑的结果。下面每段都用 ${dollar(cfg.total_capital)} 重新开始，前一段的持仓不会带过来。</p>
                ${table(['分段日期','收益','最大回撤','买入笔数','期末未平仓'],parts)}
                <details><summary>查看评分 · 年化 ${pct(m.cagr,true)} · 分数 ${score(r.train_score)}</summary>
                <p>全程和各段中最大的回撤为 ${pct(r.train_worst_drawdown)}。</p>
                <p>邻居 ${r.neighbor_passed} / ${r.neighbor_count} 通过 · 可评分 ${r.neighbor_scored} 组 · 中位分 ${score(r.neighbor_median_score)} · 稳定性合成分 ${score(r.plateau_score)}</p>
                <p>${c.score==null ? '没有可用的交易样本，不计算评分。' :
                    `全段增长 ${score(c.g_full)} × 0.75 ＋ 活跃窗中位增长 ${score(c.g_med)} × 0.25 − 回撤 ${score(c.drawdown)} × 0.5 − 下行离散度 ${score(c.downside_dispersion)} × 0.25
                    = ${score(c.raw_score)}，乘交易收缩系数 ${score(c.shrink)} 后为 ${score(c.score)}。`}</p>
                </details></div></details>`;
        }).join('');
    }

    function fold(f, r, cfg) {
        const w=r.coverage.windows[f.fold+1], t=f.training;
        const lab = f.diagnostic_only ? '仅供参考' : f.status==='passed' ? '计入检验' : status(f.status);
        const message = f.diagnostic_only ? '当时没有选出合格方案，下面是试算结果。' :
            f.reasons.includes('drawdown') ? `${f.test.total_roi>0?'最后赚钱了，但':''}中途从高点跌了 ${pct(f.test.max_drawdown_pct)}，超过 ${cfg.max_drawdown_limit}% 上限。` : why(f.reasons);
        const p=t.diagnostics[0].params;
        return `<article><header><h4>第 ${f.fold} 次${f.diagnostic_only?'试算':'检验'}</h4>${badge(f.diagnostic_only?'insufficient':f.status,lab)}</header>
            <p>程序用 ${range(t)} 的行情${f.diagnostic_only?'试选':'选参'}。</p>
            <p class="v4-explain">跌 ${text(p.drawdown_threshold_pct)}% · ${{touch:'触及下轨',bounce:'回到带内',both:'触及或回升'}[p.entry_mode]} · 每笔 ${text(p.position_pct)}%</p>
            <p>接着模拟 ${range(w)}</p>
            <p class="v4-warning v4-reason">${message}</p>
            ${performance(f.test,f.benchmark,cfg.total_capital)}
            ${ruleCard(t,cfg,f.diagnostic_only,f.diagnostic_only?'试算用的规则':'这次选中的规则',w,r.development_symbols)}
            ${details('查看筛选过程和分数',
                `<p>仅看 ${range(t)} 的旧行情。${why(f.reasons)}</p>`+counts(t)+diagnostics(t,cfg,r))}
            </article>`;
    }

    function holdout(r,cfg) {
        const w=r.coverage.windows[4];
        const title=`<h3>最后一段行情 <small>${range(w)}</small></h3>`;
        if (!r.holdout_evaluated) return title+`<p>${r.skip_reason==='wf_gate'?'前两次检验没有全部达标':'用全部早期数据没选出合格方案'}，这段行情${r.sealed_symbols.length?'和另留的 '+symbols(r.sealed_symbols):''} 都没有用来打分。</p>`;
        const part = (title,m) => m ? `<article><header><h4>${title}</h4>${badge(m.status)}</header>
            <p>${symbols(m.symbols)} · ${why(m.reasons) || '通过设定门槛'}</p>${performance(m,m.benchmark,cfg.total_capital)}</article>` :
            '<article><h4>未见标的</h4><p>不足四个标的，无法进行独立标的验证。</p></article>';
        return title+'<p>程序只测试这一组参数，测试后不再改动。</p>'+favorites.button(r.frozen.params,cfg,w,r.holdout.symbols)+params(r.frozen.params)+
               `<div class="v4-pair">${part('时间留出',r.holdout)}${part('未见标的',r.unseen_symbol_holdout)}</div>`;
    }

    function coverage(r,cfg) {
        const c=r.coverage;
        const rows = Object.entries(c.symbols).map(([name,s]) => [
            text(name),r.sealed_symbols.includes(name)?'未见':'开发',text(s.first_bar),
            String(s.warmup_days)+(s.warmup_ok?'':' · 不足'),range(s),s.trading_days,
            s.by_window.join(' / '),s.missing.reduce((a,b)=>a+b,0),s.unexpected.reduce((a,b)=>a+b,0)
        ]);
        const b=c.windows.map((w,i)=>{
            const m=w.name==='H'?r.holdout?.benchmark:r.benchmarks[w.name];
            return [i===4?'最后一段':'第 '+(i+1)+' 段', range(w), w.calendar_days, w.trading_days+' / '+w.expected_days,
                text(w.first_close)+' 至 '+text(w.last_close), m?change(m.total_roi):'未测', pct(m?.max_drawdown_pct)];
        });
        return `<h3>行情与对照 <small>申请 ${range(cfg)}</small></h3>
            <p>${c.requested_end_incomplete ? '所选结束日尚未完成，计算截至 '+text(c.completed_through)+'。' : ''}
                ${c.short_sample ? '部分子窗不到一年，短样本的表现可能不稳定。' : ''}
                最少预热 ${r.limits.warmup} 根日线，缺失或错位会标记证据不足。</p>
            ${table(['标的','用途','首根行情','预热天数','实际回放覆盖','交易日','各段交易日（按时间顺序）','缺日','额外日'],rows)}
            ${table(['窗口','请求区间','日历日','共同 / 应有交易日','实际首末收盘','等额持股','持股回撤'],b)}
            <p>现金收益和回撤均为 0%，只作对照。正股按期初等额买入持有，未扣期权费用，风险暴露与期权不同。</p>`;
    }

    function html(result,elapsed) {
        const r=result.v4_report, cfg=result.config, t=r.training, wf=r.walk_forward;
        const time=elapsed ?? result.diagnostics.elapsed_ms;
        const lim=r.limits, pos=cfg.param_ranges.position_pct;
        const explorer='<div class="lr-explorer" data-review-root></div>';
        if (result.mode==='shortlist') {
            return `<div class="v4-report">${explorer}
                <section>${details('当时的筛选条件和分数',counts(t)+diagnostics(t,cfg,r))}</section>
                <section>${details('核对前段行情和设置',coverage(r,cfg)+
                    `<p>${text(cfg.algorithm_version)} · 种子 ${cfg.seed} · ${t.evaluated} 组 · 耗时 ${fmt(time/1000,1)} 秒</p>
                    <p>配置 <code>${text(r.config_hash)}</code><br>行情 <code>${text(r.data_hash)}</code><br>候选池 <code>${text(r.pool_hash)}</code></p>`)}</section>
            </div>`;
        }
        const top=t.diagnostics[0], obs=wf.diagnostic_only;
        const valid = r.folds.filter(f => !f.diagnostic_only);
        const selectedTrades = valid.reduce((n,f) => n+f.test.trade_count, 0);
        const selectedDD = valid.length ? Math.max(...valid.map(f=>f.test.max_drawdown_pct)) : null;
        const label = obs && valid.length ? '第 '+valid[0].fold+' 次检验' : '两次检验';
        const changed = r.folds[0].key !== r.folds[1].key;
        const breached = valid.filter(f=>f.test.max_drawdown_pct>cfg.max_drawdown_limit);
        const notes = !wf.trade_count && !wf.observational_trades && !r.holdout_evaluated ?
            '两段行情里都没买入，没有成绩，空仓不算赢。' :
            obs ? (!valid.length ? '两次都没有选出合格方案。下面列出了实际试算，不能算通过。' :
            `第 ${r.folds.find(f=>f.diagnostic_only).fold} 次没选出合格方案。只有${label}有成绩，还不能判断是否稳定。`) :
            r.status==='passed' ? '通过了这次历史检验，未来仍有亏损风险。' :
            r.reasons.includes('drawdown') ? `${breached.length===2?'两次检验中，账户都曾':breached.length?'第 '+breached[0].fold+' 次检验中，账户曾':'最后检验时，账户曾'}从高点下跌超过 ${cfg.max_drawdown_limit}%。即使最后赚钱也不能通过。` :
            r.reasons.includes('insufficient_trades') ? '买入次数不够，暂时无法判断这套买法是否稳定。' :
            r.reasons.includes('nonpositive_return') ? '扣掉买卖成本后，有一项盈利要求没达到。' :
            (why(r.reasons)||'还没有足够的证据。');
        const summary = `<section class="v4-summary">
            <header><h3>程序自动选参，后来表现如何？</h3>${badge(r.status)}</header>
            <p class="v4-explain">${notes}</p>
            ${selectedTrades ? `<div class="v4-stats">
              ${r.folds.map(f=>`<div><span>第 ${f.fold} 轮首选后来的收益</span><b>${f.diagnostic_only?'未选出':f.test.trade_count?change(f.test.total_roi):'没买入'}</b></div>`).join('')}
              <div><span>检验中从高点最多跌</span><b>${pct(selectedDD)}</b></div>
              <div><span>检验共买入</span><b>${selectedTrades} 次</b></div>
            </div>` : ''}
            <p class="v4-note">${obs?'':changed?'两轮首选参数不同，分别从相同本金开始。':'两轮选中同一组参数，分别从相同本金开始。'}${cfg.guarded?'V4.1 限制重复买入':'V4.0 允许重复买入'} · 用历史股价估算期权价格，已扣模拟成本。${fmt(time/1000,1)} 秒</p>
            </section>`;
        return `<div class="v4-report">${summary}${explorer}
            <section><details class="v4-audit"><summary>核对两轮自动选中的规则、交易和打分</summary>
                <p>${obs?'没选出合格参数时只做试算。':changed?'两次选出了不同的参数。':'两次碰巧选中了同一组参数。'}每次都从 ${dollar(cfg.total_capital)} 重新开始。检验用 ${symbols(r.development_symbols)}。</p>
                <div class="v4-pair">${r.folds.map(f=>fold(f,r,cfg)).join('')}</div>
            </details></section>
            <section>${holdout(r,cfg)}</section>
            <section class="v4-history"><details><summary>查看并收藏 ${t.diagnostics.length} 组历史参数 · 收益仅来自选参时的旧行情</summary>
                <p class="v4-explain">程序已看过上面两段检验的行情，又重新挑了一次。这里的收益不能算作前两次的检验成绩。</p>
                <p>${range(t)} · ${symbols(r.development_symbols)} · ${t.evaluated-t.counts.no_trades} 组有买入。优先展示小改参数后仍达标的方案，未按收益高低排序。</p>
                ${ruleCard(t,cfg,!t.selected,t.selected?'程序看完整段旧行情后重新选的规则':'第一组试算规则',t,r.development_symbols)}
                ${details('查看筛选条件和淘汰原因',`
                ${counts(t)}
                <p>各项淘汰原因可能重叠。至少 ${lim.min_train} 笔买入且有两个活跃子窗才符合样本要求。至少 ${lim.min_neighbors} 个邻居有分数，${fmt(lim.neighbor_fraction*100,0)}% 通过且中位分为正，才算稳定。</p>
                <p>同期等额持股 ${change(t.benchmark?.total_roi)} · 回撤 ${pct(t.benchmark?.max_drawdown_pct)}。零买入样本不排名。展开可查看参数与分数构成。</p>
                <p>两次检验都须选出合格方案并买入，合计至少 ${lim.min_wf} 笔，扣费后的几何平均收益须为正，且各次回撤不超限。</p>`)}
                ${diagnostics(t,cfg,r)}
                ${t.activity && top.training.trade_count?'<h4>第一组在旧行情里的买入记录</h4>'+purchases(t.activity):''}
            </details></section>
            <section>${details('查看各只股票的行情和日期',coverage(r,cfg))}</section>
            <section>${details('计算方法与运行记录',`<p>${range(cfg)} · 训练 ${symbols(r.development_symbols)} · 单独保留 ${symbols(r.sealed_symbols)} · 单边 ${cfg.cost_bps} bps · 回撤上限 ${cfg.max_drawdown_limit}% · 单笔 ${pos[0]}% 至 ${pos[1]}% · 种子 ${cfg.seed}</p>
                <p>固定 IV 为 40% 的合成期权模型，未使用真实历史期权报价。${cfg.guarded?'信号收盘高于 200 日均线，下一交易日收盘模拟买入，130 天最多 2 笔、同标的 1 笔。此规则在观察 V4.0 的风险后制定。':'按信号日收盘价买入，可能连续加仓。'} 按初始资金比例投入，约 190 天到期，约 130 天退出，行权价约为入场价格的 1.1 倍。允许分数合约，期末剩余仓位按最后报价估值。</p>
                <p>${wf.geometric_mean_roi==null?'':`两次检验的几何平均收益 ${pct(wf.geometric_mean_roi,true)}，没有年化。`}训练增长使用年化对数收益，回撤以比例计，正分按交易笔数收缩。不同子窗重置资金，交易路径可能与连续持有不同。</p>
                <p>历史已被反复查看，存在选股和存活者偏差，不能当作未来独立验证。模型未还原波动率曲面、股息、点差、滑点和流动性，需新增样本与真实期权报价复核。</p>
                <p>实际 ${result.total_evaluated} 组 / 预算 ${cfg.budget} 组（含邻居） · 训练模拟 ${result.diagnostics.training_simulations} 次 · 解释回放 ${result.diagnostics.training_detail_replays} 次 · 验证 ${result.diagnostics.fold_tests} 次 · 并排试算 ${result.diagnostics.comparison_tests} 次 · 留出 ${result.diagnostics.holdout_tests} 次 · 计算 ${fmt(result.diagnostics.elapsed_ms/1000)} 秒</p>
                <p>配置 <code>${text(r.config_hash)}</code><br>行情 <code>${text(r.data_hash)}</code><br>候选池 <code>${text(r.pool_hash)}</code></p>`)}</section>
        </div>`;
    }

    function render(result,elapsed) {
        window._leapsGaBest=null;
        window._leapsGaPop=[];
        window._leapsGaConfig=result.config;
        review.unmount();
        $('leapsGaBest').innerHTML=html(result,elapsed);
        favorites.sync();
        $('leapsGaPopulation').replaceChildren();
        $('leapsGaResults').style.display='block';
        review.mount($('leapsGaBest').querySelector('[data-review-root]'),result);
        $('leapsGaBest').scrollIntoView({block:'start',behavior:'instant'});
    }
    return {example, init, refresh, validate, status, completion, html, render, review};
})();
if (typeof module !== 'undefined') module.exports=LeapsV4;
