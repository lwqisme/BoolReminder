/* Local, read-only LEAPS experiments. The URL fragment contains only trading rules. */
const LeapsFavorites = (() => {
    'use strict';
    const key = 'leapsV4Favorites.v1', prefix = '#leaps-rule=';
    const fields = ['drawdown_threshold_pct','entry_mode','stage1_days','stage1_profit','stage1_sell',
                    'stage2_days','stage2_profit','stage2_sell','position_pct','cooldown_days'];
    const modes = {touch:'触及下轨', bounce:'回到带内', both:'触及或回升'};
    const $ = id => document.getElementById(id);
    let ui, saved = [], incoming = '', previousSearch = false;
    const recent = [];

    // Stable field order lets identical rules share a single bookmark across reports.
    function encode(params, config) {
        return [config.algorithm_version.replace('leaps-v',''),config.cost_bps,config.max_drawdown_limit,
                ...fields.map(k => params[k])].join('~');
    }
    function decode(id) {
        if (typeof id !== 'string' || id.length > 320) return null;
        const [version,fee,limit,...values] = id.split('~');
        if (!['4.0','4.1'].includes(version) || values.length !== fields.length ||
            !Object.hasOwn(modes,values[1])) return null;
        const params = Object.fromEntries(fields.map((k,i) => [k, i===1 ? values[i] : Number(values[i])]));
        const rule = {algorithm_version:'leaps-v'+version,cost_bps:Number(fee),max_drawdown_limit:Number(limit),params};
        const within = (x,lo,hi) => Number.isFinite(x) && x >= lo && x <= hi;
        if (encode(params,rule)!==id || !within(rule.cost_bps,0,500) || !(limit>0 && limit<=100) ||
            !['stage1_days','stage2_days','cooldown_days'].every(k=>Number.isInteger(params[k]) && within(params[k],0,3650)) ||
            !['drawdown_threshold_pct','position_pct','stage1_sell','stage2_sell'].every(k=>params[k]>0 && params[k]<=100) ||
            !['stage1_profit','stage2_profit'].every(k=>within(params[k],0,10000)) ||
            params.stage1_days>=params.stage2_days || params.stage1_profit<=params.stage2_profit ||
            (version==='4.1' && params.position_pct>Math.min(10,limit/4))) return null;
        return rule;
    }

    // A bookmark may remember where the user found it. This is a local convenience
    // only: the simulation always uses the form, and the shared fragment omits it.
    function origin(value) {
        const valid=d=>typeof d==='string' && /^\d{4}-\d\d-\d\d$/.test(d);
        if (!value || !valid(value.start) || !valid(value.end) || value.start>value.end ||
            !Number.isFinite(value.capital) || value.capital<1 || value.capital>1e12 ||
            !Array.isArray(value.symbols) || !value.symbols.length || value.symbols.length>25 ||
            !value.symbols.every(s=>typeof s==='string' && /^[A-Z][A-Z0-9.\-]{0,18}\.US$/.test(s))) return null;
        return {start:value.start,end:value.end,capital:value.capital,symbols:value.symbols};
    }
    function button(params, config, period, symbols) {
        const id = encode(params,config);
        const source=origin({start:period?.start,end:period?.end,capital:config.total_capital,symbols});
        const data=source?' data-origin="'+encodeURIComponent(JSON.stringify(source))+'"':'';
        return decode(id) ? `<button type="button" class="v4-star" data-fav="save" data-rule="${id}"${data}>☆ 收藏</button>` : '';
    }
    function label(rule) {
        const p=rule.params;
        return `跌 ${p.drawdown_threshold_pct}% · ${modes[p.entry_mode]} · 每笔 ${p.position_pct}% · 冷却 ${p.cooldown_days} 天`;
    }
    function settings(rule) {
        return `${rule.algorithm_version==='leaps-v4.1'?'V4.1 限制重复买入':'V4.0 允许重复买入'} · 单边费用 ${ui.pct(rule.cost_bps/100)} · 回撤筛选线 ${rule.max_drawdown_limit}%`;
    }
    function read() {
        const rows = JSON.parse(localStorage.getItem(key) || '[]');
        if (!Array.isArray(rows)) throw new Error('invalid storage');
        return rows.filter(x => x && decode(x.id) && typeof x.name==='string')
                   .map(x=>({id:x.id, name:x.name.slice(0,60),source:origin(x.source)}));
    }
    function message(msg, warn=false) {
        $('leapsFavStatus').classList.toggle('v4-warning',warn);
        $('leapsFavStatus').textContent=msg;
    }
    function sync() {
        document.querySelectorAll('#leapsGaMainPanel [data-fav="save"]').forEach(b=>{
            const found=saved.some(row=>row.id===b.dataset.rule);
            b.textContent=found ? '★ 已收藏 · 去回放' : '☆ 收藏';
            b.classList.toggle('is-saved',found);
        });
    }
    function card(row, shared) {
        const rule=decode(row.id), source=row.source;
        const action=(kind,title)=>`<button type="button" data-fav="${kind}" data-rule="${row.id}">${title}</button>`;
        return `<div class="v4-bookmark" data-id="${row.id}">
            <div><strong>${shared?'链接里的参数 · ':''}${ui.text(row.name || label(rule))}</strong>
                <details${shared?' open':''}><summary>${settings(rule)} · 查看参数</summary>${ui.params(rule.params)}</details>
                ${source?`<div class="v4-origin">${action('restore','填回原范围')} ${source.symbols.map(ui.text).join('、')} · ${ui.range(source)} · ${ui.dollar(source.capital)}</div>`:''}</div>
            <div class="v4-fav-actions">${action('run','用这组跑')}
                ${shared?button(rule.params,rule):action('rename','改名')+action('copy','复制链接')+action('remove','移除')}
            </div></div>`;
    }
    function show() {
        const extra=incoming && !saved.some(row=>row.id===incoming);
        $('leapsFavCount').textContent=String(saved.length);
        $('leapsFavList').innerHTML=(extra ? card({id:incoming}, true) : '')+
            saved.map(row=>card(row,false)).join('') ||
            '<p>在自动选参的结果里点「☆ 收藏」，就能把那组参数放在这里。</p>';
        sync();
    }
    function locate(id) {
        $('leapsFavorites').open=true;
        const target=Array.from($('leapsFavList').children).find(x=>x.dataset.id===id);
        if (!target) return;
        $('leapsFavList').prepend(target);
        target.querySelector('button').focus({preventScroll:true});
        $('leapsGaStart').closest('.leaps-fields').scrollIntoView({block:'center'});
    }
    function link() {
        incoming='';
        if (!location.hash.startsWith(prefix)) { show(); return; }
        const id=location.hash.slice(prefix.length);
        document.querySelector('input[name="leapsGaEngine"][value="v4"]').checked=true;
        ui.refresh();
        $('leapsFavorites').open=true;
        if (decode(id)) {
            incoming=id;
            message('');
        } else message('链接里的参数无效，请重新复制。',true);
        show();
        if (incoming) locate(id);
    }
    async function handle(e) {
        const b=e.target.closest('button[data-fav]');
        if (!b) return;
        e.preventDefault();
        const {fav,rule:id}=b.dataset, rule=decode(id);
        if (fav==='back') {
            $('leapsReplayResults').hidden=true;
            $('leapsGaResults').style.display='block';
            $('leapsGaBest').scrollIntoView({block:'start'});
            return;
        }
        if (fav==='edit') {
            if (!saved.some(row=>row.id===id)) { incoming=id; show(); }
            locate(id); return;
        }
        if (!rule) { message('参数无效，请重新收藏。',true); return; }
        if (fav==='run') { await run(id,rule); return; }
        if (fav==='restore') {
            const source=saved.find(row=>row.id===id)?.source;
            if (!source) return;
            $('leapsGaStart').value=source.start;
            $('leapsGaEnd').value=source.end;
            $('leapsGaEnd').dataset.follow='0';
            $('leapsGaTotalCapital').value=String(source.capital);
            selectSymbols(source.symbols,true);
            message('已填回收藏时的股票、日期和本金。点「用这组跑」查看结果。');
            locate(id);
            return;
        }
        if (fav==='copy') {
            const url=location.origin+location.pathname+prefix+id;
            try { await navigator.clipboard.writeText(url); message('已复制，只包含这组参数。'); }
            catch (_) { window.prompt('复制这组参数的链接',url); }
            return;
        }
        try {
            const rows=read(), row=rows.find(x=>x.id===id);
            if (fav==='save') {
                const source=b.dataset.origin ? origin(JSON.parse(decodeURIComponent(b.dataset.origin))) : null;
                if (row) {
                    if (!row.source && source) {
                        row.source=source;
                        localStorage.setItem(key,JSON.stringify(rows));
                    }
                    saved=rows; show(); locate(id); return;
                }
                rows.unshift({id,name:'',source});
            } else if (!row) { saved=rows; show(); return; }
            else if (fav==='rename') {
                const name=window.prompt('给这组参数起个名字（最多 60 字）',row.name || label(rule));
                if (name===null) return;
                row.name=name.trim().slice(0,60);
            } else if (fav==='remove') {
                if (!window.confirm('移除收藏「'+(row.name || label(rule))+'」？')) return;
                rows.splice(rows.indexOf(row),1);
            } else return;
            localStorage.setItem(key,JSON.stringify(rows));
            saved=rows;
        } catch (_) {
            window.alert('浏览器无法保存收藏。你可以复制参数链接，稍后打开。');
            window.prompt('复制参数链接',location.origin+location.pathname+prefix+id);
            return;
        }
        $('leapsFavorites').open=true;
        message('');
        show();
    }

    function replayHtml(result,id) {
        const {metrics:m,config:c,coverage}=result;
        const {text,pct,dollar,change,range,performance,table,details,params}=ui;
        const name=saved.find(row=>row.id===id)?.name;
        const warnings=[];
        if (c.end>result.completed_through) warnings.push('只算到已收盘的 '+text(result.completed_through));
        for (const [s,info] of Object.entries(coverage)) {
            if (!info.warmup_ok) warnings.push(text(s)+' 开始前的行情不足，早期可能漏掉信号');
            if (info.missing[0] || info.unexpected[0]) warnings.push(text(s)+' 的行情不完整，实际范围 '+range(info));
        }
        if (!m.trade_count) warnings.push('这段时间没有买入，资金一直是现金。');
        if (m.max_drawdown_pct>c.max_drawdown_limit) warnings.push('中途从高点跌了 '+pct(m.max_drawdown_pct)+'，超过 '+c.max_drawdown_limit+'% 的筛选线。模拟不会在这条线自动卖出。');
        const symbols=c.symbols.map(text).join('、');
        const fingerprint=JSON.stringify([id,c.symbols,c.start,c.end,c.total_capital]);
        const match=recent.findIndex(x=>x.fingerprint===fingerprint);
        if (match>=0) recent.splice(match,1);
        recent.unshift({id,fingerprint,values:[symbols,range(c),dollar(c.total_capital),
            m.trade_count?change(m.total_roi):'无买入',pct(m.max_drawdown_pct),m.trade_count]});
        recent.splice(30);
        const same=recent.filter(x=>x.id===id).slice(0,5);
        return `<section class="v4-summary">
            <header><h3>固定参数回放${name?' · '+text(name):''}</h3>
            <div class="v4-fav-actions"><button type="button" data-fav="edit" data-rule="${id}">换股票或日期</button>
            ${previousSearch?'<button type="button" data-fav="back">返回自动选参结果</button>':''}</div></header>
            <p class="v4-explain">${symbols} · ${range(c)} · ${dollar(c.total_capital)} → ${dollar(m.final_equity)}</p>
            <p>${settings(c)}。所有勾选的股票共用一份本金，全程用同一组参数。</p>
            ${warnings.length?'<p class="v4-warning">'+warnings.join(' · ')+'</p>':''}
            ${performance(m,result.benchmark,c.total_capital)}
            ${details('本次使用的买卖规则',params(result.params))}
            <p class="v4-note">期权价格由历史股价估算，已扣模拟费用。未卖出的部分按期末估值计算。</p>
            </section>${same.length<2?'':`<section class="v4-comparison"><h3>同一组参数，换个范围看</h3>
            <p>本页最近 ${same.length} 次不同设置，最新一次在最上面。每次都从本金重新开始。</p>
            ${table(['股票','日期','本金','收益','从高点最多跌','买入次数'],same.map(x=>x.values))}</section>`}`;
    }
    function beforeSearch() {
        $('leapsReplayResults').hidden=true;
        previousSearch=false;
        message('');
    }
    async function run(id,rule) {
        if (leapsGaRunning) { message('请等本次计算结束。'); return; }
        const symbols=getLeapsGaSelectedSymbols(), start=$('leapsGaStart').value, end=$('leapsGaEnd').value;
        const total_capital=Number($('leapsGaTotalCapital').value);
        if (!symbols.length || symbols.length>25) { message('请选择 1 至 25 只美股。',true); return; }
        if (!start || !end || end<start) { message('请检查开始和结束日期。',true); return; }
        if (!(total_capital>=1 && total_capital<=1e12)) { message('请检查本金。',true); return; }
        if ($('leapsTicker').value.trim() && !$('leapsSymbolEntry').hidden) {
            message('先点「只选这些」或「加到已选」，再回放。',true); return;
        }
        const output=$('leapsReplayResults'), search=$('leapsGaResults');
        previousSearch=previousSearch || search.style.display==='block';
        leapsGaRunning=true;
        $('leapsGaRunBtn').disabled=true;
        $('leapsGaStatus').textContent='';
        $('leapsGaTimer').textContent='';
        output.hidden=true;
        search.style.display='none';
        message('正在用这组参数回放 '+symbols.join('、')+' …');
        try {
            const response=await fetch(leapsGaEndpoint,{
                method:'POST', headers:{'Content-Type':'application/json'},
                body:JSON.stringify({engine_version:'v4',mode:'replay',rule,symbols,start,end,total_capital,capital_mode:'fixed'})
            });
            const data=await response.json().catch(()=>null);
            if (!response.ok || !data?.success || data.result?.mode!=='replay') {
                throw new Error(data?.message || (response.status===401 ? '请刷新页面后重新登录。' : '未能取得回放结果，请重试。'));
            }
            output.innerHTML=replayHtml(data.result,id);
            output.hidden=false;
            message('');
            output.focus({preventScroll:true});
            output.scrollIntoView({block:'start'});
        } catch (e) {
            message(e.message || '回放失败，请重试。',true);
            if (previousSearch) search.style.display='block';
        } finally {
            $('leapsGaRunBtn').disabled=false;
            leapsGaRunning=false;
        }
    }

    function tickers(value) {
        const symbols=value.toUpperCase().split(/[\s,，、;；]+/).filter(Boolean).map(s=>s.endsWith('.US')?s:s+'.US');
        if (!symbols.length || symbols.some(s=>!/^[A-Z][A-Z0-9-]{0,16}(?:\.[A-Z])?\.US$/.test(s))) return [];
        return [...new Set(symbols)];
    }
    function toggleInput(open) {
        $('leapsSymbolEntry').hidden=!open;
        $('leapsAddSymbol').setAttribute('aria-expanded',String(open));
        $('leapsTickerError').textContent='';
        if (open) $('leapsTicker').focus();
    }
    function addSymbols(only) {
        const syms=tickers($('leapsTicker').value);
        if (!syms.length) { $('leapsTickerError').textContent='请输入美股代码，如 AAPL 或 QQQ.US'; return; }
        selectSymbols(syms,only);
    }
    function selectSymbols(syms,only) {
        const selected=new Set(only ? syms : getLeapsGaSelectedSymbols().concat(syms));
        if (selected.size>25) { $('leapsTickerError').textContent='最多选择 25 只。'; return; }
        const grid=$('leapsGaSymbolsGridGrid');
        const seen=new Set();
        for (const cb of grid.querySelectorAll('.leaps-ga-symbol-cb')) {
            seen.add(cb.value);
            cb.checked=selected.has(cb.value);
        }
        for (const s of syms) {
            if (seen.has(s)) continue;
            const label=document.createElement('label'), box=document.createElement('input');
            label.className='symbol-picker-label';
            label.dataset.symbol=s;
            Object.assign(box,{type:'checkbox',className:'leaps-ga-symbol-cb',value:s,checked:true});
            label.append(box,' '+s);
            grid.prepend(label);
        }
        $('leapsGaSymbolsGridSearch').value='';
        filterSymbolPicker('leapsGaSymbolsGrid');
        $('leapsTicker').value='';
        toggleInput(false);
        grid.scrollTop=0;
        grid.dispatchEvent(new Event('change',{bubbles:true}));
    }
    function init(utils) {
        ui=utils;
        $('leapsAddSymbol').addEventListener('click',()=>toggleInput($('leapsSymbolEntry').hidden));
        $('leapsTickerAdd').addEventListener('click',()=>addSymbols(false));
        $('leapsTickerOnly').addEventListener('click',()=>addSymbols(true));
        $('leapsTicker').addEventListener('keydown',e=>{
            if (e.key==='Enter' && !e.isComposing) { e.preventDefault(); addSymbols(false); }
            if (e.key==='Escape') toggleInput(false);
        });
        $('leapsGaMainPanel').addEventListener('click',handle);
        try { saved=read(); } catch (_) { message('收藏读取失败，请检查浏览器存储权限。',true); }
        $('leapsFavorites').open=!!saved.length;
        window.addEventListener('storage',e=>{
            if (e.key && !e.key.endsWith(key)) return;
            try { saved=read(); show(); } catch (_) { message('收藏读取失败，请刷新重试。',true); }
        });
        window.addEventListener('hashchange',link);
        link();
    }
    return {init,button,sync,beforeSearch,encode,decode,tickers};
})();
if (typeof module!=='undefined') module.exports=LeapsFavorites;
