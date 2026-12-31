/* Build a portable, read-only review in the browser. No page HTML, login state or storage is copied. */
const LeapsArchive = (() => {
    'use strict';
    const js=['vendor/plotly-2.35.2.min.js','leaps_ga_favorites.js','leaps_ga_fixed.js','leaps_ga_review.js','leaps_ga_v4.js'];
    const css=['leaps_ga_v4.css','leaps_ga_review.css','leaps_ga_fixed.css'];

    async function asset(file) {
        const style=file.endsWith('.css');
        const nodes=document.querySelectorAll(style?'link[rel=stylesheet]':'script[src]');
        const url=Array.from(nodes,node=>new URL(style?node.href:node.src))
            .find(u=>u.origin===location.origin && u.pathname.endsWith('/static/'+file));
        if (!url) throw new Error('没有找到图表文件，请刷新页面。');
        const response=await fetch(url,{mode:'same-origin',redirect:'error'});
        const mime=response.headers.get('content-type')||'';
        if (!response.ok || !mime.includes(style?'css':'javascript')) throw new Error('图表文件读取失败，请重试。');
        return response.text();
    }

    function capture(state,url) {
        const stage=state.rounds[state.step];
        if (stage.manual && !stage.locked) throw new Error('先锁定规则，揭晓后再保存。');
        const {step,index,tab,cash,dd,history,showAll,fixed,slice,metric}=state;
        // Drop any parameters/fragments on the current URL, including imported bookmarks.
        const site=new URL(url);
        return {site:site.origin+site.pathname,result:state.result,after:stage.comparison,
            view:{step,index,tab,cash,dd,history,showAll,fixed,slice,metric}};
    }

    function documentHTML(snapshot,scripts,styles) {
        const data=JSON.stringify(snapshot).replaceAll('<','\\u003c');
        const inline=scripts.map(source=>'<script>'+source.replace(/<\/script/gi,'<\\/script')+'\n</script>');
        return `<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; base-uri 'none'; form-action 'none'">
<title>LEAPS 规则复盘</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,"PingFang SC",sans-serif;--blue:#2162a1;line-height:1.6}
.shell{margin:22px auto 34px;max-width:1160px;padding:0 18px}
.top{display:flex;justify-content:space-between;align-items:center;gap:9px;flex-wrap:wrap;margin-bottom:16px}
.top h1{font-size:22px;margin:0}
.top p,.shell footer{color:#49637a;font-size:13px;margin:5px 0}
.shell [data-fav]{display:none!important}
.shell .lr-open,.top a{color:#195883;text-decoration:none;border-radius:7px;border:1px solid #bdd4e3;white-space:nowrap;padding:6px 8px;font-size:12px;font-weight:600;display:inline-block;background:white}
.shell .top a{background:#0c7065;color:white;font-size:14px;padding:8px 13px}
.shell #leapsGaMainPanel{overflow:hidden}
@media(max-width:620px){.shell{padding:0 7px;margin-top:10px}.top,.shell footer{padding:0 6px}.shell .lr-open{padding:5px}}
${styles.join('\n')}
</style>
<body data-leaps-preview>
<div class="shell">
<div class="top"><div class="title"><h1>LEAPS 规则复盘</h1><p id="origin"></p></div>
<a id="site" target="_blank" rel="noreferrer">进入实验室 ↗</a></div>
<main id="leapsGaMainPanel" data-engine="v4"></main>
<footer>本地保存的历史模拟，不会刷新行情。期权价格用股价估算，不能预测未来收益。「带去回放」只带买卖规则和模拟设置，打开链接不会自动执行。</footer>
</div>
<script type="application/json" id="snapshot">${data}</script>
${inline.join('\n')}
<script>
(()=>{
    const saved=JSON.parse(document.getElementById('snapshot').textContent);
    const r=saved.result,c=r.config;
    document.getElementById('site').href=saved.site;
    document.getElementById('origin').textContent=c.start+' 至 '+(r.requestedEnd||c.end)+
        ' · '+(c.guarded?'V4.1':'V4.0')+' · '+(saved.after?'自选回放':'自动分段')+
        ' · 行情记录 '+r.v4_report.data_hash.slice(0,12);
    const root=document.getElementById('leapsGaMainPanel');
    root.innerHTML=LeapsV4.html(r);
    LeapsV4.review.mount(root.querySelector('[data-review-root]'),r,saved);
})();
</script>
</body></html>`;
    }

    async function download(state) {
        const snapshot=capture(state,location.href);
        const assets=await Promise.all([...js,...css].map(asset));
        const html=documentHTML(snapshot,assets.slice(0,js.length),assets.slice(js.length));
        const link=document.createElement('a');
        const hash=(snapshot.after||snapshot.result.v4_report).data_hash.slice(0,8);
        const cfg=snapshot.result.config;
        link.download=['LEAPS',cfg.guarded?'V4.1':'V4.0',snapshot.after?'自选':'两轮',
            cfg.start,snapshot.result.requestedEnd||cfg.end,hash].join('-')+'.html';
        link.href=URL.createObjectURL(new Blob([html],{type:'text/html;charset=utf-8'}));
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(()=>URL.revokeObjectURL(link.href),60000);
    }
    return {capture,documentHTML,download};
})();
if (typeof module!=='undefined') module.exports=LeapsArchive;
