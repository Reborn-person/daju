/* 大橘进销存 — 报表中心
 * 销售报表、采购报表、进销存汇总、库存货值与毛利报表，支持导出 CSV（可用 Excel 打开）。
 */
const STYLE_URL = new URL('./reports.css', import.meta.url).href;

const TABS = [
  ['sales', '销售报表'],
  ['purchases', '采购报表'],
  ['stock', '进销存汇总'],
  ['inventory', '库存货值'],
  ['profit', '毛利报表'],
];
const GROUP_BY = {
  sales: [['day', '按日期'], ['partner', '按客户'], ['product', '按商品']],
  purchases: [['day', '按日期'], ['partner', '按供应商'], ['product', '按商品']],
  profit: [['product', '按商品'], ['partner', '按客户'], ['day', '按日期']],
};

function ensureStyle() {
  if (!document.querySelector('link[data-rep-style="1"]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-rep-style', '1');
    document.head.appendChild(link);
  }
}

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'htmlFor') node.htmlFor = v;
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value') node.value = v;
      else if (k === 'disabled') node.disabled = !!v;
      else if (k === 'selected') node.selected = !!v;
      else node.setAttribute(k, v);
    }
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
  }
  return node;
}

function pad2(n) { return String(n).padStart(2, '0'); }
function dayKey(d) { return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; }
function today() { const n = new Date(); return new Date(n.getFullYear(), n.getMonth(), n.getDate()); }
function shiftDay(d, n) { return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n); }

const PRESETS = [
  ['today', '今天'], ['d7', '近 7 天'], ['month', '本月'], ['last_month', '上月'], ['year', '今年'], ['all', '全部日期'],
];
function presetRange(key) {
  const t = today();
  if (key === 'today') return [dayKey(t), dayKey(t)];
  if (key === 'd7') return [dayKey(shiftDay(t, -6)), dayKey(t)];
  if (key === 'month') return [dayKey(new Date(t.getFullYear(), t.getMonth(), 1)), dayKey(t)];
  if (key === 'last_month') {
    const first = new Date(t.getFullYear(), t.getMonth() - 1, 1);
    const last = new Date(t.getFullYear(), t.getMonth(), 0);
    return [dayKey(first), dayKey(last)];
  }
  if (key === 'year') return [dayKey(new Date(t.getFullYear(), 0, 1)), dayKey(t)];
  return ['', ''];
}
function matchPreset(from, to) {
  for (const [key] of PRESETS) {
    const [f, t] = presetRange(key);
    if (f === from && t === to) return key;
  }
  return 'custom';
}

function csvCell(v) {
  const s = String(v == null ? '' : v);
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('reports.register 需要有效的 host');
  if (register._done) return;
  register._done = true;
  ensureStyle();

  const money = (cents) => host.formatMoney(cents);
  const yuan = (cents) => (Math.round(Number(cents) || 0) / 100).toFixed(2);
  const signedMoney = (cents) => {
    const n = Number(cents) || 0;
    return (n < 0 ? '-' : '') + host.formatMoney(Math.abs(n));
  };
  const pct = (bps) => (Number(bps) / 100).toFixed(2) + '%';
  const signedPct = (bps) => {
    const n = Number(bps) || 0;
    return (n < 0 ? '-' : '') + Math.abs(n / 100).toFixed(2) + '%';
  };

  const st = {
    tab: 'sales',
    dateFrom: '',
    dateTo: '',
    groupBy: { sales: 'day', purchases: 'day', profit: 'product' },
    invQuery: '',
    data: null,
    loading: false,
    error: '',
  };
  let rootEl = null;
  let observer = null;
  let wasVisible = false;

  function toast(msg, isErr) { if (host.toast) host.toast(msg, !!isErr); }

  async function load() {
    st.loading = true;
    st.error = '';
    render();
    try {
      let res;
      const range = {};
      if (st.dateFrom) range.date_from = st.dateFrom;
      if (st.dateTo) range.date_to = st.dateTo;
      if (st.tab === 'sales' || st.tab === 'purchases') {
        const action = st.tab === 'sales' ? 'report_sales_summary' : 'report_purchase_summary';
        res = await host.action(action, Object.assign({ group_by: st.groupBy[st.tab] }, range));
      } else if (st.tab === 'profit') {
        res = await host.action('report_profit', Object.assign({ group_by: st.groupBy.profit }, range));
      } else if (st.tab === 'stock') {
        res = await host.action('report_stock_summary', range);
      } else {
        const args = {};
        if (st.invQuery.trim()) args.query = st.invQuery.trim();
        res = await host.action('report_inventory', args);
      }
      st.data = res.data || null;
    } catch (err) {
      st.data = null;
      st.error = (err && err.message) || String(err);
    } finally {
      st.loading = false;
      render();
    }
  }

  // ---------------- 表格列定义 ----------------
  function columnsFor() {
    const t = st.tab;
    if (t === 'sales' || t === 'purchases') {
      const isSale = t === 'sales';
      const g = st.groupBy[t];
      const amountHead = isSale ? '销售额' : '采购额';
      if (g === 'day') {
        return [
          { title: '日期', text: (r) => r.date, csv: (r) => r.date },
          { title: '单据数', num: true, text: (r) => r.doc_count, csv: (r) => r.doc_count },
          { title: amountHead, num: true, text: (r) => money(r.sale_cents), csv: (r) => yuan(r.sale_cents) },
          { title: '退货额', num: true, text: (r) => money(r.return_cents), csv: (r) => yuan(r.return_cents) },
          { title: '净额', num: true, amount: true, text: (r) => money(r.net_cents), csv: (r) => yuan(r.net_cents) },
          { title: '净数量', num: true, text: (r) => r.net_qty, csv: (r) => r.net_qty },
        ];
      }
      if (g === 'partner') {
        return [
          { title: isSale ? '客户' : '供应商', text: (r) => r.partner_name || r.label, csv: (r) => r.partner_name || r.label },
          { title: '单据数', num: true, text: (r) => r.doc_count, csv: (r) => r.doc_count },
          { title: amountHead, num: true, text: (r) => money(r.sale_cents), csv: (r) => yuan(r.sale_cents) },
          { title: '退货额', num: true, text: (r) => money(r.return_cents), csv: (r) => yuan(r.return_cents) },
          { title: '净额', num: true, amount: true, text: (r) => money(r.net_cents), csv: (r) => yuan(r.net_cents) },
          { title: '净数量', num: true, text: (r) => r.net_qty, csv: (r) => r.net_qty },
        ];
      }
      return [
        { title: 'SKU', text: (r) => r.sku, csv: (r) => r.sku },
        { title: '商品', text: (r) => r.name, csv: (r) => r.name },
        { title: '单位', text: (r) => r.unit, csv: (r) => r.unit },
        { title: '净数量', num: true, text: (r) => r.net_qty, csv: (r) => r.net_qty },
        { title: amountHead, num: true, text: (r) => money(r.sale_cents), csv: (r) => yuan(r.sale_cents) },
        { title: '退货额', num: true, text: (r) => money(r.return_cents), csv: (r) => yuan(r.return_cents) },
        { title: '净额', num: true, amount: true, text: (r) => money(r.net_cents), csv: (r) => yuan(r.net_cents) },
      ];
    }
    if (t === 'stock') {
      return [
        { title: 'SKU', text: (r) => r.sku, csv: (r) => r.sku },
        { title: '商品', text: (r) => r.name, csv: (r) => r.name },
        { title: '单位', text: (r) => r.unit, csv: (r) => r.unit },
        { title: '期初', num: true, text: (r) => r.opening_qty, csv: (r) => r.opening_qty },
        { title: '入库', num: true, text: (r) => r.in_qty, csv: (r) => r.in_qty },
        { title: '出库', num: true, text: (r) => r.out_qty, csv: (r) => r.out_qty },
        { title: '期末', num: true, text: (r) => r.closing_qty, csv: (r) => r.closing_qty },
        { title: '采购净额', num: true, text: (r) => money(r.purchase_net_cents), csv: (r) => yuan(r.purchase_net_cents) },
        { title: '销售净额', num: true, text: (r) => money(r.sale_net_cents), csv: (r) => yuan(r.sale_net_cents) },
      ];
    }
    if (t === 'inventory') {
      return [
        { title: 'SKU', text: (r) => r.sku, csv: (r) => r.sku },
        { title: '商品', text: (r) => r.name, csv: (r) => r.name },
        { title: '单位', text: (r) => r.unit, csv: (r) => r.unit },
        { title: '库存', num: true, text: (r) => r.stock, csv: (r) => r.stock },
        { title: '预警线', num: true, text: (r) => (r.low_stock ? r.low_stock : '—'), csv: (r) => (r.low_stock || 0) },
        { title: '移动加权均价', num: true, text: (r) => host.formatMoney(r.avg_cost_cents), csv: (r) => yuan(r.avg_cost_cents) },
        { title: '库存货值', num: true, amount: true, text: (r) => money(r.cost_value_cents), csv: (r) => yuan(r.cost_value_cents) },
        { title: '参考进价', num: true, text: (r) => (r.purchase_price_cents == null ? '—' : host.formatMoney(r.purchase_price_cents)), csv: (r) => (r.purchase_price_cents == null ? '' : yuan(r.purchase_price_cents)) },
        { title: '参考售价', num: true, text: (r) => (r.sale_price_cents == null ? '—' : host.formatMoney(r.sale_price_cents)), csv: (r) => (r.sale_price_cents == null ? '' : yuan(r.sale_price_cents)) },
      ];
    }
    // profit
    const g = st.groupBy.profit;
    const head = [];
    if (g === 'day') head.push({ title: '日期', text: (r) => r.date, csv: (r) => r.date });
    else if (g === 'partner') head.push({ title: '客户', text: (r) => r.partner_name || r.label, csv: (r) => r.partner_name || r.label });
    else head.push({ title: 'SKU', text: (r) => r.sku, csv: (r) => r.sku }, { title: '商品', text: (r) => r.name, csv: (r) => r.name }, { title: '单位', text: (r) => r.unit, csv: (r) => r.unit });
    head.push({ title: '净数量', num: true, text: (r) => r.net_qty, csv: (r) => r.net_qty });
    if (g !== 'day') head.push({ title: '单据数', num: true, text: (r) => r.doc_count, csv: (r) => r.doc_count });
    head.push(
      { title: '销售收入', num: true, text: (r) => money(r.revenue_cents), csv: (r) => yuan(r.revenue_cents) },
      { title: '销售成本', num: true, text: (r) => money(r.cost_cents), csv: (r) => yuan(r.cost_cents) },
      { title: '毛利', num: true, amount: true, text: (r) => signedMoney(r.profit_cents), csv: (r) => yuan(r.profit_cents) },
      { title: '毛利率', num: true, text: (r) => signedPct(r.margin_bps), csv: (r) => (Number(r.margin_bps || 0) / 100).toFixed(2) + '%' },
    );
    if (g === 'day') head.push({ title: '单据数', num: true, text: (r) => r.doc_count, csv: (r) => r.doc_count });
    return head;
  }

  // ---------------- 指标卡 ----------------
  function metricsFor() {
    const d = st.data;
    const tot = (d && d.totals) || {};
    if (st.tab === 'sales' || st.tab === 'purchases') {
      const isSale = st.tab === 'sales';
      return [
        [isSale ? '销售额' : '采购额', money(tot.sale_cents || 0), `单据 ${tot.doc_count || 0} 张`, 'is-accent'],
        ['退货额', money(tot.return_cents || 0), '已从净额中冲减', ''],
        [isSale ? '净销售额' : '净采购额', money(tot.net_cents || 0), '金额口径：单据成交额', ''],
        ['单据数', String(tot.doc_count || 0), '包含退货单', ''],
      ];
    }
    if (st.tab === 'stock') {
      return [
        ['期初数量', String(tot.opening_qty || 0), '开始日期前的结存', ''],
        ['入库数量', String(tot.in_qty || 0), '采购、销退、盘盈、调入', ''],
        ['出库数量', String(tot.out_qty || 0), '销售、采退、盘亏、调出', ''],
        ['期末数量', String(tot.closing_qty || 0), `采购净额 ${money(tot.purchase_net_cents || 0)}`, ''],
      ];
    }
    if (st.tab === 'inventory') {
      return [
        ['商品数', String(tot.sku_count || 0), '按 SKU 统计', ''],
        ['库存总数量', String(tot.total_stock || 0), '基础单位合计', ''],
        ['库存成本货值', money(tot.total_cost_value_cents || 0), '移动加权平均成本', 'is-accent'],
        ['—', '—', '', ''],
      ];
    }
    return [
      ['销售收入', money(tot.revenue_cents || 0), '销售出库减退货', 'is-accent'],
      ['销售成本', money(tot.cost_cents || 0), '移动加权平均成本结转', ''],
      ['毛利', signedMoney(tot.profit_cents || 0), '销售净收入 − 销售成本', (tot.profit_cents || 0) >= 0 ? 'is-good' : 'is-bad'],
      ['毛利率', signedPct(tot.margin_bps || 0), tot.has_estimated ? '部分历史单据成本为估算' : '毛利 ÷ 销售收入', ''],
    ];
  }

  // ---------------- 页面渲染 ----------------
  function render() {
    if (!rootEl) return;
    rootEl.classList.add('rep-page');
    rootEl.replaceChildren();

    const exportBtn = el('button', {
      type: 'button', class: 'btn btn-secondary', disabled: !st.data || !(st.data.items || []).length,
      text: '导出 CSV',
      onclick: () => exportCsv(),
    });
    const aiBtn = el('button', {
      type: 'button', class: 'btn btn-primary', text: 'AI 经营分析',
      title: '让已配置的 AI 模型根据当前账本数据生成经营分析报告',
      onclick: () => openAnalysis(),
    });
    rootEl.appendChild(host.pageHead({
      title: '报表中心',
      desc: '销售、采购、进销存、库存货值与毛利报表，可导出 CSV 用 Excel 打开',
      actions: [aiBtn, exportBtn],
    }));

    rootEl.appendChild(el('div', { class: 'segmented', role: 'tablist', 'aria-label': '报表类型' },
      TABS.map(([key, label]) => el('button', {
        type: 'button', role: 'tab', class: st.tab === key ? 'is-active' : '', 'aria-selected': st.tab === key ? 'true' : 'false',
        text: label,
        onclick: () => {
          if (st.tab === key) return;
          st.tab = key;
          st.data = null;
          load();
        },
      }))));

    const preset = matchPreset(st.dateFrom, st.dateTo);
    const dateControls = el('div', { class: 'rep-toolbar-right' },
      el('select', { class: 'select', 'aria-label': '日期范围', onchange: (e) => {
        const v = e.target.value;
        if (v === 'custom') return;
        const [f, t] = presetRange(v);
        st.dateFrom = f; st.dateTo = t; load();
      } },
        (preset === 'custom' ? [el('option', { value: 'custom', text: '自定义日期', selected: true })] : [])
          .concat(PRESETS.map(([key, label]) => el('option', { value: key, text: label, selected: key === preset })))),
      el('input', { type: 'date', class: 'input', 'aria-label': '开始日期', value: st.dateFrom, onchange: (e) => { st.dateFrom = e.target.value; load(); } }),
      el('span', { class: 'rep-count', text: '至' }),
      el('input', { type: 'date', class: 'input', 'aria-label': '结束日期', value: st.dateTo, onchange: (e) => { st.dateTo = e.target.value; load(); } }),
    );
    const groupSelect = GROUP_BY[st.tab] ? el('select', { class: 'select', 'aria-label': '分组方式', onchange: (e) => {
      st.groupBy[st.tab] = e.target.value; load();
    } }, GROUP_BY[st.tab].map(([v, l]) => el('option', { value: v, text: l, selected: v === st.groupBy[st.tab] }))) : null;
    const invSearch = st.tab === 'inventory' ? el('div', { class: 'search-field search-sm' },
      el('input', {
        type: 'search', placeholder: '搜索商品名称、SKU、品牌…', 'aria-label': '搜索商品', value: st.invQuery,
        onkeydown: (e) => { if (e.key === 'Enter') { st.invQuery = e.target.value; load(); } },
        onchange: (e) => { st.invQuery = e.target.value; },
      })) : null;

    rootEl.appendChild(el('div', { class: 'rep-toolbar' },
      el('div', { class: 'rep-toolbar-right' },
        el('span', { class: 'rep-count', text: st.loading ? '加载中…' : '' }),
        groupSelect, invSearch),
      st.tab === 'inventory' ? el('div', { class: 'rep-toolbar-right' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: st.loading ? '加载中…' : '查询', disabled: st.loading, onclick: () => load() })
      ) : dateControls,
    ));

    if (st.error) rootEl.appendChild(el('div', { class: 'rep-error', role: 'alert', text: st.error }));

    if (st.tab === 'profit' && st.data && st.data.totals && st.data.totals.has_estimated) {
      rootEl.appendChild(el('p', { class: 'rep-hint', text: `本次统计中有 ${st.data.totals.estimated_lines} 行升级前的历史单据缺少成本快照，已按当前移动加权均价估算；新过账的单据成本为精确值。` }));
    }
    if (st.tab === 'stock' && st.data) {
      rootEl.appendChild(el('p', { class: 'rep-hint', style: 'background:var(--surface-soft);border-color:var(--border);color:var(--muted)', text: '口径：期初 = 开始日期之前的累计变动；入库含采购、销售退货、盘盈与调入；出库含销售、采购退货、盘亏与调出；调拨在仓库间一进一出。' }));
    }

    const metrics = metricsFor();
    rootEl.appendChild(el('div', { class: 'rep-metrics' },
      metrics.map(([k, v, s, cls]) => el('div', { class: 'rep-metric' },
        el('div', { class: 'k', text: k }), el('div', { class: 'v ' + (cls || ''), text: v }), el('div', { class: 's', text: s })))));

    const panel = el('section', { class: 'panel flush', 'aria-label': '报表结果' });
    if (st.loading && !st.data) {
      panel.appendChild(el('div', { class: 'rep-empty', text: '正在生成报表…' }));
    } else if (!st.data) {
      panel.appendChild(el('div', { class: 'rep-empty', text: '暂无数据' }));
    } else {
      const items = st.data.items || [];
      if (!items.length) {
        panel.appendChild(el('div', { class: 'rep-empty', text: st.dateFrom || st.dateTo ? '所选日期范围内没有业务数据' : '暂无业务数据' }));
      } else {
        panel.appendChild(renderTable(items));
        panel.appendChild(el('div', { class: 'rep-foot', text: `共 ${items.length} 行` + (st.dateFrom || st.dateTo ? ` · 统计范围 ${st.dateFrom || '最早'} 至 ${st.dateTo || '最新'}` : '') }));
      }
    }
    rootEl.appendChild(panel);
  }

  function renderTable(items) {
    const cols = columnsFor();
    const wrap = el('div', { class: 'rep-table-wrap' });
    const table = el('table', { class: 'rep-table' });
    table.appendChild(el('thead', null, el('tr', null, cols.map((c) => el('th', { class: c.num ? 'num' : '', text: c.title })))));
    const tbody = el('tbody');
    for (const row of items) {
      const tr = el('tr');
      for (const c of cols) {
        const td = el('td', { class: c.num ? 'num' : (c.wrap ? 'wrap' : '') });
        const txt = c.text(row);
        if (c.amount) td.appendChild(el('span', { class: 'rep-amount ' + (Number(row.profit_cents) < 0 ? 'neg' : Number(row.profit_cents) > 0 ? 'pos' : ''), text: String(txt) }));
        else td.textContent = String(txt == null ? '' : txt);
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function openAnalysis() {
    let backdrop = null;
    const fromInput = el('input', { type: 'date', class: 'input', value: st.dateFrom || '' });
    const toInput = el('input', { type: 'date', class: 'input', value: st.dateTo || '' });
    const errBox = el('div', { class: 'rep-ai-error', role: 'alert', hidden: true });
    const resultBox = el('div', { class: 'rep-ai-result', hidden: true });
    const metaEl = el('div', { class: 'rep-ai-meta', text: '' });
    const reportEl = el('pre', { class: 'rep-ai-report', text: '' });
    const genBtn = el('button', { type: 'button', class: 'btn btn-primary', text: '生成分析' });
    const copyBtn = el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '复制全文', onclick: async () => {
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) await navigator.clipboard.writeText(reportEl.textContent || '');
        else throw new Error('no clipboard');
        toast('已复制分析报告');
      } catch (_) { toast('复制失败，请手动选择文本复制', true); }
    } });
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); close(); } };
    function close() {
      document.removeEventListener('keydown', onKey, true);
      if (backdrop) { backdrop.remove(); backdrop = null; }
    }
    async function generate() {
      if (!genBtn || genBtn.disabled) return;
      errBox.hidden = true;
      resultBox.hidden = true;
      genBtn.disabled = true;
      genBtn.textContent = 'AI 分析中…';
      const body = {};
      if (fromInput.value) body.date_from = fromInput.value;
      if (toInput.value) body.date_to = toInput.value;
      try {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 90000);
        let res;
        try {
          res = await fetch('/api/ai/analyze', {
            method: 'POST', credentials: 'same-origin', signal: controller.signal,
            headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
          });
        } catch (e) {
          if (e && e.name === 'AbortError') throw new Error('生成分析超时，请稍后重试');
          throw new Error('无法连接本地服务，请确认服务已启动');
        } finally { clearTimeout(timer); }
        let data = null;
        try { data = await res.json(); } catch (_) { /* ignore */ }
        if (!res.ok || !data || data.ok === false) {
          const info = (data && data.error) || {};
          if (res.status === 401 && window.DajuAuth && typeof window.DajuAuth.onUnauthorized === 'function') window.DajuAuth.onUnauthorized();
          throw new Error(info.message || ('生成失败（HTTP ' + res.status + '）'));
        }
        const d = data.data || {};
        reportEl.textContent = d.report || '';
        metaEl.textContent = `统计期间：${d.date_from || '最早'} 至 ${d.date_to || '今天'}` + (d.model ? ` · 模型 ${d.model}` : '') + (d.generated_at ? ` · 生成于 ${new Date(d.generated_at).toLocaleString('zh-CN', { hour12: false })}` : '');
        resultBox.hidden = false;
      } catch (err) {
        errBox.textContent = (err && err.message) || String(err);
        errBox.hidden = false;
      } finally {
        genBtn.disabled = false;
        genBtn.textContent = '重新生成';
      }
    }
    genBtn.addEventListener('click', generate);
    resultBox.appendChild(el('div', { class: 'rep-ai-result-head' }, metaEl, copyBtn));
    resultBox.appendChild(reportEl);
    const modal = el('div', { class: 'rep-ai-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'AI 经营分析' },
      el('div', { class: 'rep-ai-head' },
        el('div', null,
          el('h2', { text: 'AI 经营分析' }),
          el('p', { text: '结合销售、采购、进销存、库存货值、毛利与提醒，由已配置的 AI 模型生成经营分析报告；请核对数字后再决策。' })),
        el('button', { type: 'button', class: 'rep-ai-close', 'aria-label': '关闭', text: '×', onclick: close })),
      el('div', { class: 'rep-ai-body' },
        el('div', { class: 'rep-ai-controls' },
          el('label', null, el('span', { text: '开始日期' }), fromInput),
          el('label', null, el('span', { text: '结束日期' }), toInput),
          el('span', { class: 'rep-ai-hint', text: '留空默认本月' }),
          genBtn),
        errBox, resultBox));
    backdrop = el('div', { class: 'rep-ai-backdrop', onclick: (e) => { if (e.target === backdrop) close(); } }, modal);
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(backdrop);
    generate();
  }

  function exportCsv() {
    if (!st.data || !(st.data.items || []).length) return;
    const cols = columnsFor();
    const tabLabel = (TABS.find(([k]) => k === st.tab) || ['', '报表'])[1];
    const lines = [cols.map((c) => csvCell(c.title)).join(',')];
    for (const row of st.data.items) lines.push(cols.map((c) => csvCell(c.csv(row))).join(','));
    const csv = '\ufeff' + lines.join('\r\n') + '\r\n';
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    const rangeTag = st.dateFrom || st.dateTo ? `_${st.dateFrom || 'start'}_${st.dateTo || 'end'}` : '';
    a.href = url;
    a.download = `${tabLabel}${rangeTag}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
    toast('已导出 CSV 文件');
  }

  host.addView({
    id: 'reports',
    title: '报表中心',
    icon: 'chart',
    canLeave: () => true,
    mount: (root) => {
      rootEl = root;
      root.classList.add('rep-page');
      render();
      load();
      if (window.MutationObserver && !observer) {
        observer = new MutationObserver(() => {
          const visible = !root.hidden;
          if (visible && !wasVisible) load();
          wasVisible = visible;
        });
        observer.observe(root, { attributes: true, attributeFilter: ['hidden'] });
        wasVisible = !root.hidden;
      }
      return () => {
        if (observer) { observer.disconnect(); observer = null; }
        if (rootEl === root) rootEl = null;
      };
    },
  });
}

if (typeof window !== 'undefined') window.DajuReports = { register };
export default { register };
