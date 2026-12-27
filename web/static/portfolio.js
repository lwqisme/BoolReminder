(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const url = new URL(location.href);
  const sold = url.pathname.endsWith('/sold');
  const view = sold ? 'sold' : 'holding';
  const defaultSort = sold ? 'pnl' : 'cost';
  const colors = ['#3163dc', '#18a19a', '#8d76e0', '#eea34b', '#5badd8', '#ca769b', '#a7b5c9'];
  const sources = {sheet: '原表', longbridge: '长桥', ibkr: 'IBKR', opening: 'IBKR 期初'};
  let book = url.searchParams.get('book') === 'archive' ? 'archive' : 'live';
  let data, visible = [], kind = 'all', weight = 'cost', metric = 'pnl';
  let sort = defaultSort, direction = sold ? 1 : -1;
  let year = '', generation = 0, timer, controller;
  const open = new Set();

  const valid = Number.isFinite;
  const esc = value => String(value).replace(/[&<>"']/g, k => (
    {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[k]));
  const fmt = (num, places = 2, min = 2) => valid(num)
    ? num.toLocaleString('en-US', {minimumFractionDigits: min, maximumFractionDigits: places}) : '—';
  const signed = (num, percent = false) => valid(num)
    ? (num > 0 ? '+' : '') + fmt(num * (percent ? 100 : 1)) + (percent ? '%' : '') : '—';
  const tone = n => n > 0 ? 'gain' : n < 0 ? 'loss' : '';
  const isOption = row => row.multiplier === 100;
  const qty = (n, row) => fmt(n, 8, 0) + (isOption(row) ? ' 张' : ' 股');
  const contract = row => isOption(row) ? `${row.expiry} · ${fmt(row.strike, 3, 0)} ${row.right}` : '';
  const shortName = row => isOption(row)
    ? `${row.ticker} ${row.expiry.slice(2).replaceAll('-', '/')} ${fmt(row.strike, 3, 0)}${row.right}` : row.symbol;
  const price = n => fmt(n, 4, 2);
  function sum(rows, key) {
    const items = rows.filter(r => valid(r[key]));
    return items.length ? items.reduce((a, r) => a + r[key], 0) : null;
  }
  const shanghai = iso => new Date(iso).toLocaleString('sv-SE', {
    timeZone: 'Asia/Shanghai', hourCycle: 'h23', year: 'numeric', month: '2-digit',
    day: '2-digit', hour: '2-digit', minute: '2-digit'
  });
  function timeOf(row) {
    if (book === 'archive') return '原表快照';
    if (!row.asof) return data.quotes_pending ? '读取中…' : '暂无报价';
    return isOption(row) ? '日终 ' + row.asof.slice(5) : row.asof.slice(5, 16).replace('T', ' ');
  }

  const columns = sold ? [
    ['symbol', '标的'], ['qty', '卖出数量'], ['cost', '买入成本'], ['value', '卖出金额'],
    ['pnl', '已实现盈亏'], ['rate', '盈亏率'], ['last_sale', '最近卖出']
  ] : [
    ['symbol', '标的'], ['qty', '持仓数量'], ['cost', '持仓成本'], ['price', '最新价格'],
    ['value', '市值'], ['pnl', '浮动盈亏'], ['rate', '盈亏率'], ['target', '目标总价位'],
    ['remaining', '剩余可买']
  ];
  function summary(rows) {
    const valued = rows.filter(r => valid(r.pnl));
    const pnl = sum(valued, 'pnl'), basis = sum(valued, 'cost');
    const rate = basis && valid(pnl) ? pnl / basis : null;
    const items = [
      [sold ? '卖出金额' : '持仓市值', fmt(sum(rows, 'value')), 'value'],
      [sold ? '买入成本' : '持仓成本', fmt(sum(rows, 'cost')), 'cost'],
      [sold ? '已实现盈亏' : '浮动盈亏', signed(pnl), 'pnl', tone(pnl)],
      ['盈亏率', signed(rate, true), 'pnl', tone(rate)]
    ];
    $('stats').innerHTML = items.map(([label, amount, key, cls]) => {
      const count = rows.filter(r => valid(r[key])).length;
      const partial = count < rows.length ? `<small>${count}/${rows.length} 项</small>` : '';
      return `<div><span>${label}${partial}</span><strong class="${cls || ''}">${amount}</strong></div>`;
    }).join('');
    const warnings = [];
    const missing = rows.filter(r => !valid(r.cost)).map(shortName);
    const unquoted = rows.filter(r => !valid(r.value)).map(shortName);
    if (missing.length) warnings.push(`${missing.join('、')} 缺少买入成本，已排除在成本和盈亏统计之外。`);
    if (unquoted.length) warnings.push(data.quotes_pending
      ? `正在更新 ${unquoted.length} 个标的的报价，当前仅汇总已知金额。`
      : `${unquoted.join('、')} 暂无可用报价，市值和盈亏仅汇总有报价的标的。`);
    $('warnings').textContent = warnings.join(' ');
    $('warnings').hidden = !warnings.length;
  }

  function drawWeights(rows) {
    const total = sum(rows, weight);
    if (!total) {
      $('allocation').innerHTML = '<p class="empty">暂无可计算占比的金额</p>';
      return;
    }
    const entries = rows.filter(r => r[weight] > 0).sort((a, b) => b[weight] - a[weight]);
    const shown = entries.slice(0, 6).map(row => ({row, label: shortName(row), n: row[weight]}));
    if (entries.length > 6) shown.push({label: `其他 ${entries.length - 6} 项`, n: sum(entries.slice(6), weight)});
    let angle = 0;
    const stops = [], legend = [];
    shown.forEach(({row, label, n}, i) => {
      const start = angle;
      angle += n / total * 360;
      stops.push(`${colors[i]} ${start}deg ${angle}deg`);
      legend.push(`<button class="legend-item" ${row ? `data-jump="${esc(row.symbol)}"` : 'disabled'}
        title="${esc(label)} · $${fmt(n)}">
        <i style="background:${colors[i]}"></i><span>${esc(label)}</span><b>${fmt(n / total * 100, 1, 1)}%</b>
      </button>`);
    });
    $('allocation').innerHTML = `<div class="ring" style="background:conic-gradient(${stops.join(',')})">
      <div><b>${entries.length}</b><span>计入标的</span></div></div><div class="legend">${legend.join('')}</div>`;
  }

  function drawBars(rows) {
    const entries = rows.filter(r => valid(r[metric])).sort((a, b) => Math.abs(b[metric]) - Math.abs(a[metric]));
    $('more').hidden = entries.length <= 6;
    $('more').textContent = $('bars').classList.contains('expanded') ? '收起' : '展开全部 ' + entries.length + ' 项 ↓';
    const max = Math.max(...entries.map(r => Math.abs(r[metric])), 1e-10);
    $('plotTitle').textContent = metric === 'remaining' ? '购买力分布' : sold ? '已实现盈亏分布' : '浮动盈亏分布';
    $('bars').innerHTML = entries.map(row => {
      const n = row[metric], width = 49 * Math.abs(n) / max;
      const label = shortName(row);
      return `<button class="bar" data-jump="${esc(row.symbol)}" title="查看 ${esc(label)} 明细">
        <span>${esc(label)}</span><span class="track">
          <i class="${tone(n)}" style="width:${width}%;${n < 0 ? 'right' : 'left'}:50%"></i>
        </span><b class="${tone(n)}">${signed(n, metric === 'rate')}</b></button>`;
    }).join('') || `<p class="empty">${metric === 'remaining'
      ? '当前持仓没有填写目标总价位，剩余可买留空。'
      : data.quotes_pending ? '正在读取报价…' : '暂无可计算的盈亏'}</p>`;
  }

  function details(row) {
    const cells = (label, value, cls = '') => `<div><small>${label}</small><span class="${cls}">${value}</span></div>`;
    return `<div class="lots">
      <div class="detail-title"><strong>${esc(row.symbol)}</strong> · ${row.lots.length} 个${sold ? '卖出匹配' : '持仓'}批次
        ${isOption(row) ? ' · 每张 100 股' : ''}
        ${!sold && book === 'live' && row.asof ? ' · ' + (isOption(row) ? 'Polygon 日终 ' : '长桥 美东 ') +
          esc(row.asof.slice(0, 16).replace('T', ' ')) : ''}</div>
      ${row.lots.map(lot => `<div class="lot">
        ${cells('买入来源', esc(sources[lot.broker] || '—') + (lot.row ? ' #' + esc(lot.row) : ''))}
        ${cells('买入日期', esc(lot.bought || '未知'))}
        ${cells('买入单价', price(lot.price))}
        ${cells('数量', qty(lot.qty, row))}
        ${cells('成本', fmt(lot.cost))}
        ${sold ? cells('卖出来源', esc(sources[lot.seller] || '—')) +
          cells('卖出日期', esc(lot.sold)) + cells('卖出单价', price(lot.sell_price))
          : cells('目标总价位', fmt(lot.target))}
        ${cells(sold ? '卖出金额' : '市值', fmt(lot.value))}
        ${cells('盈亏', signed(lot.pnl), tone(lot.pnl))}
      </div>`).join('')}
    </div>`;
  }

  function cell(row, key) {
    if (key === 'symbol') return `<button class="instrument" data-open="${esc(row.symbol)}"
      aria-expanded="${open.has(row.symbol)}" aria-label="${esc(shortName(row))} 逐笔明细">
      <span class="chev"></span><span><strong>${esc(row.ticker)}</strong>
      ${isOption(row) ? `<small>${esc(contract(row))}</small>` : ''}</span></button>`;
    if (key === 'qty') return qty(row.qty, row);
    if (key === 'price') return `${price(row.price)}<small>${esc(timeOf(row))}</small>`;
    if (key === 'pnl' || key === 'rate') return `<strong class="${tone(row[key])}">${signed(row[key], key === 'rate')}</strong>`;
    if (key === 'last_sale') return esc(row.last_sale);
    if (key === 'cost' && !valid(row.cost)) return '<span class="unknown">成本未知</span>';
    return fmt(row[key]);
  }
  function compare(a, b) {
    if (a[sort] == null || b[sort] == null) return Number(a[sort] == null) - Number(b[sort] == null);
    return direction * (typeof a[sort] === 'string' ? a[sort].localeCompare(b[sort]) : a[sort] - b[sort]);
  }
  function table() {
    $('columns').innerHTML = '<tr>' + columns.map(([key, label]) => {
      const active = sort === key;
      const order = active ? (direction === 1 ? 'ascending' : 'descending') : 'none';
      return `<th scope="col" aria-sort="${order}"><button data-sort="${key}">${label}
        <span aria-hidden="true">${active ? direction === 1 ? '↑' : '↓' : '↕'}</span></button></th>`;
    }).join('') + '</tr>';
    $('rows').innerHTML = visible.map(row => {
      const symbol = esc(row.symbol);
      return `<tr class="summary-row" data-symbol="${symbol}">
        ${columns.map(([key, label]) => `<td data-label="${label}" class="c-${key}">${cell(row, key)}</td>`).join('')}
      </tr>` + (open.has(row.symbol) ? `<tr class="detail"><td colspan="${columns.length}">${details(row)}</td></tr>` : '');
    }).join('');
    $('empty').hidden = !!visible.length;
    $('export').disabled = !visible.length;
    $('count').textContent = `${visible.length} 个标的`;
  }

  function press(id, key, current) {
    $(id).querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', b.dataset[key] === current));
  }
  function render() {
    if (!data) return;
    press('kinds', 'kind', kind);
    press('weights', 'weight', weight);
    press('metrics', 'metric', metric);
    const term = $('search').value.toUpperCase().trim();
    visible = data.rows.filter(row =>
      (kind === 'all' || isOption(row) === (kind === 'option')) &&
      (!term || `${row.symbol} ${shortName(row)} ${contract(row)}`.toUpperCase().includes(term))
    ).sort(compare);
    $('reset').hidden = !year && !term && kind === 'all';
    $('charts').hidden = !visible.length;
    summary(visible);
    drawWeights(visible);
    drawBars(visible);
    table();
  }

  function navigation() {
    press('books', 'book', book);
    for (const key of ['holding', 'sold']) {
      const tab = $(key);
      tab.href = '/portfolio/' + key + (book === 'archive' ? '?book=archive' : '');
      tab.querySelector('b').textContent = data ? data.counts[key] : '';
    }
    $(view).setAttribute('aria-current', 'page');
    document.title = (sold ? '已卖出 Sold' : '持仓 Holding') + ' · BOLL 交易报表';
    $('year').hidden = !sold;
    $('tableTitle').textContent = sold ? '已卖出明细' : '持仓明细';
    $('charts').querySelector('h2').textContent = sold ? '已卖出分布' : '持仓分布';
    $('weights').querySelector('[data-weight=value]').textContent = sold ? '卖出额' : '市值';
    $('metrics').querySelector('[data-metric=remaining]').hidden = sold;
  }

  function describe() {
    const archive = book === 'archive';
    const delayed = data.health === 'delayed';
    $('sync').className = 'sync ' + (archive ? 'frozen' : delayed ? 'delayed' : 'success');
    $('sync').textContent = (archive ? '原表保存于 ' : delayed ? '上次核对通过 ' : '持仓已核对 · ') + shanghai(data.asof) + ' 北京时间';
    const status = $('state');
    status.hidden = !archive && !delayed && data.has_archive;
    status.className = 'notice' + (delayed ? ' warn' : '');
    status.textContent = archive
      ? `原表成交截至 ${data.cutoff}，报价取自保存时的原表。此视图不含后续券商成交与补录。`
      : delayed ? '最近的同步未通过或快照已过期，当前显示上次核对成功的记录。'
      : data.has_archive ? '' : '暂时无法读取原表附加列。目标总价位与剩余可买已留空。';
    $('cutoff').textContent = archive
      ? '原表快照来自服务器保存的历史记录。价格取标的各批次的算术平均，浮动盈亏逐笔计算后求和。'
      : `保留截至 ${data.cutoff} 的历史成交及已核实的补录，之后接续 IBKR 和长桥的逐笔成交。IBKR 活动报表截至 ${data.ib_end}，之后使用成交确认衔接。`;
    $('legend').textContent = (sold ? '按卖出日期统计。' : archive
      ? '价格取自原表快照。' : '股票取长桥最新成交价，时间为美东时间。期权取 Polygon 日终价，日期见价格下方。') +
      ' 点击标的可展开买卖批次。金额单位为美元。';
  }

  async function load(attempt = 0) {
    clearTimeout(timer);
    controller?.abort();
    controller = new AbortController();
    const token = ++generation;
    if (!attempt) {
      data = null;
      navigation();
      $('content').hidden = true;
      $('sync').className = 'sync';
      $('sync').textContent = '正在读取成交快照…';
      $('state').hidden = true;
    }
    $('refresh').disabled = true;
    try {
      const params = new URLSearchParams({book, view});
      if (sold && year) params.set('year', year);
      const response = await fetch('/portfolio/report?' + params, {
        cache: 'no-store', credentials: 'same-origin', signal: controller.signal
      });
      if (response.status === 401) throw new Error('需要登录，请刷新页面后重试。');
      const result = await response.json();
      if (token !== generation) return;
      if (!response.ok) throw new Error(result.message || '无法读取交易报表。');
      data = result;
      navigation();
      if (!attempt && sold) {
        $('year').innerHTML = '<option value="">全部年份</option>' +
          data.years.map(y => `<option value="${esc(y)}">${esc(y)} 年</option>`).join('');
        $('year').value = year;
      }
      describe();
      if (data.quotes_pending) {
        if (attempt < 15) timer = setTimeout(() => load(attempt + 1), Math.min(1100 + attempt * 250, 4000));
        else data.quotes_pending = false;
      }
      const focused = document.activeElement?.dataset.open;
      render();
      $('content').hidden = false;
      if (focused) findRecord(focused)?.focus({preventScroll:true});
    } catch (err) {
      if (token !== generation || err.name === 'AbortError') return;
      $('state').className = 'notice warn';
      $('state').textContent = err.message || '读取失败，请稍后再试。';
      $('state').hidden = false;
      if (!data) $('sync').textContent = '暂时无法读取报表';
      if (data?.quotes_pending) {
        data.quotes_pending = false;
        render();
      }
    } finally {
      if (token === generation) $('refresh').disabled = false;
    }
  }

  const findRecord = symbol => [...$('rows').querySelectorAll('[data-open]')].find(b => b.dataset.open === symbol);
  $('rows').addEventListener('click', event => {
    const symbol = event.target.closest('[data-symbol]')?.dataset.symbol;
    if (!symbol || window.getSelection()?.toString()) return;
    if (open.has(symbol)) open.delete(symbol);
    else open.add(symbol);
    table();
    findRecord(symbol)?.focus({preventScroll:true});
  });
  $('charts').addEventListener('click', event => {
    const symbol = event.target.closest('[data-jump]')?.dataset.jump;
    if (!symbol) return;
    open.add(symbol);
    table();
    const button = findRecord(symbol);
    button?.focus({preventScroll:true});
    button?.scrollIntoView({block: 'center'});
  });
  $('columns').addEventListener('click', event => {
    const key = event.target.closest('[data-sort]')?.dataset.sort;
    if (!key) return;
    direction = sort === key ? -direction : (key === 'symbol' ? 1 : -1);
    sort = key;
    visible.sort(compare);
    table();
    $('columns').querySelector(`[data-sort="${sort}"]`).focus({preventScroll:true});
  });
  $('books').addEventListener('click', event => {
    const next = event.target.dataset.book;
    if (!next || next === book) return;
    book = next;
    open.clear();
    year = '';
    if (book === 'archive') url.searchParams.set('book', book);
    else url.searchParams.delete('book');
    history.replaceState(null, '', url);
    load();
  });
  $('year').onchange = e => { year = e.target.value; open.clear(); load(); };
  $('refresh').onclick = () => load();
  $('search').oninput = render;
  $('kinds').onclick = e => { if (e.target.dataset.kind) { kind = e.target.dataset.kind; render(); } };
  $('weights').onclick = e => { if (e.target.dataset.weight) { weight = e.target.dataset.weight; render(); } };
  $('metrics').onclick = e => { if (e.target.dataset.metric) { metric = e.target.dataset.metric; render(); } };
  $('more').onclick = () => {
    const expanded = $('bars').classList.toggle('expanded');
    $('more').setAttribute('aria-expanded', expanded);
    drawBars(visible);
  };
  $('reset').onclick = () => {
    $('search').value = '';
    kind = 'all';
    if (year) { year = ''; load(); } else render();
  };
  $('export').onclick = () => {
    // The export is built locally from the current filter. Preserve raw numeric
    // values rather than formatted currency strings or rounded percentages.
    const keys = columns.map(([key]) => key);
    const lines = [columns.map(([key, label]) => key === 'rate' ? '盈亏率 (%)' : label)];
    lines[0].push('数量单位', '报价日期或时间');
    for (const row of visible) {
      const fields = keys.map(key => {
        if (key === 'rate' && valid(row.rate)) return Number((row.rate * 100).toFixed(8));
        return row[key] ?? '';
      });
      fields.push(isOption(row) ? '张' : '股', sold ? '' : row.asof || (book === 'archive' ? data.asof : ''));
      lines.push(fields);
    }
    const csv = lines.map(line => line.map(v => `"${String(v).replaceAll('"', '""')}"`).join(',')).join('\r\n');
    const a = document.createElement('a');
    a.download = `BOLL-${book}-${view}${year ? '-' + year : ''}.csv`;
    a.href = URL.createObjectURL(new Blob(['\uFEFF', csv], {type:'text/csv;charset=utf-8'}));
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 3000);
  };
  load();
})();
