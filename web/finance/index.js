/* 大橘进销存 — 收付款与往来账款
 * 收款/付款登记、单据核销、客户应收与供应商应付对账。
 */
const STYLE_URL = new URL('./finance.css', import.meta.url).href;

const PAY_METHODS = [
  ['cash', '现金'], ['bank', '银行转账'], ['wechat', '微信'], ['alipay', '支付宝'], ['other', '其他'],
];
const METHOD_LABEL = Object.fromEntries(PAY_METHODS);
const KIND_META = {
  receipt: { label: '收款', partnerKind: 'customer', partnerLabel: '客户', docKind: 'sale', sign: 1 },
  payment: { label: '付款', partnerKind: 'supplier', partnerLabel: '供应商', docKind: 'purchase', sign: -1 },
};
const DOC_KIND_LABEL = {
  sale: '销售出库', purchase: '采购入库', sale_return: '销售退货', purchase_return: '采购退货',
  receipt: '收款', payment: '付款',
};

function ensureStyle() {
  if (!document.querySelector('link[data-fin-style="1"]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-fin-style', '1');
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
      else if (k === 'checked') node.checked = !!v;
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
function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

function yuanToCents(str, { allowZero = false } = {}) {
  const s = String(str == null ? '' : str).trim();
  if (!/^\d+(\.\d{1,2})?$/.test(s)) throw new Error('请输入正确的金额，最多两位小数（例如 12.50）');
  const [a, b = ''] = s.split('.');
  const cents = Number(a) * 100 + Number((b + '00').slice(0, 2));
  if (!Number.isSafeInteger(cents) || cents < 0 || (!allowZero && cents === 0)) {
    throw new Error(allowZero ? '金额不能为负数' : '金额必须大于 0');
  }
  return cents;
}

function centsToYuan(cents) {
  const n = Math.max(0, Math.round(Number(cents) || 0));
  return Math.floor(n / 100) + '.' + String(n % 100).padStart(2, '0');
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('finance.register 需要有效的 host');
  if (register._done) return;
  register._done = true;
  ensureStyle();

  const money = (cents) => host.formatMoney(cents);
  const signedMoney = (cents) => {
    const n = Number(cents) || 0;
    return (n < 0 ? '-' : '') + host.formatMoney(Math.abs(n));
  };

  const st = {
    tab: 'receipt',       // receipt | payment | customers | suppliers
    payments: [],
    accounts: { receipt: null, payment: null },
    dateFrom: '',
    dateTo: '',
    query: '',
    loading: false,
    error: '',
    partnerNames: {},
  };
  let rootEl = null;
  let layerEl = null;
  let modal = null;        // 收付款表单弹窗
  let statement = null;    // 对账抽屉
  let observer = null;
  let wasVisible = false;
  let escHandler = null;

  function toast(msg, isErr) { if (host.toast) host.toast(msg, !!isErr); }

  // ---------------- 数据加载 ----------------
  function filterArgs() {
    const a = {};
    if (st.dateFrom) a.date_from = st.dateFrom;
    if (st.dateTo) a.date_to = st.dateTo;
    return a;
  }

  async function load() {
    st.loading = true;
    st.error = '';
    render();
    try {
      const range = filterArgs();
      const payArgs = Object.assign({ status: 'all' }, range);
      if (st.query.trim()) payArgs.query = st.query.trim();
      const [pays, cust, supp] = await Promise.all([
        host.action('list_payments', payArgs),
        host.action('list_partner_accounts', Object.assign({ kind: 'receipt' }, range)),
        host.action('list_partner_accounts', Object.assign({ kind: 'payment' }, range)),
      ]);
      st.payments = (pays.data && pays.data.items) || [];
      st.accounts.receipt = (cust.data && cust.data.totals) || null;
      st.accounts.payment = (supp.data && supp.data.totals) || null;
      st.accounts.receiptItems = (cust.data && cust.data.items) || [];
      st.accounts.paymentItems = (supp.data && supp.data.items) || [];
      for (const list of [st.accounts.receiptItems, st.accounts.paymentItems]) {
        for (const item of list) st.partnerNames[item.partner_id] = item.name;
      }
    } catch (err) {
      st.error = (err && err.message) || String(err);
    } finally {
      st.loading = false;
      render();
    }
  }

  // ---------------- 页面渲染 ----------------
  function render() {
    if (!rootEl) return;
    rootEl.classList.add('fin-page');
    rootEl.replaceChildren();
    const meta = KIND_META;
    const totalsR = st.accounts.receipt || { balance_cents: 0, paid_cents: 0, total_docs_cents: 0, positive_cents: 0, advance_cents: 0 };
    const totalsP = st.accounts.payment || { balance_cents: 0, paid_cents: 0, total_docs_cents: 0, positive_cents: 0, advance_cents: 0 };

    rootEl.appendChild(host.pageHead({
      title: '收付款',
      desc: '登记收款与付款、核销单据，查看客户应收与供应商应付',
      actions: [
        el('button', { type: 'button', class: 'btn btn-secondary', text: '登记付款', onclick: () => openPaymentModal({ kind: 'payment' }) }),
        el('button', { type: 'button', class: 'btn btn-primary', text: '登记收款', onclick: () => openPaymentModal({ kind: 'receipt' }) }),
      ],
    }));

    rootEl.appendChild(el('div', { class: 'fin-metrics' },
      metricCard('客户应收余额', money(totalsR.balance_cents), `本期单据 ${money(totalsR.total_docs_cents)} · 本期已收 ${money(totalsR.paid_cents)}`, totalsR.balance_cents > 0 ? 'is-recv' : ''),
      metricCard('供应商应付余额', money(totalsP.balance_cents), `本期采购 ${money(totalsP.total_docs_cents)} · 本期已付 ${money(totalsP.paid_cents)}`, totalsP.balance_cents > 0 ? 'is-pay' : ''),
      metricCard('预收余额', money(totalsR.advance_cents || 0), '客户多付或提前收款', ''),
      metricCard('预付余额', money(totalsP.advance_cents || 0), '向供应商多付或提前付款', ''),
    ));

    const activeCount = st.payments.filter((p) => p.status === 'active');
    const tabs = [
      ['receipt', '收款记录', activeCount.filter((p) => p.kind === 'receipt').length],
      ['payment', '付款记录', activeCount.filter((p) => p.kind === 'payment').length],
      ['customers', '客户应收', (st.accounts.receiptItems || []).length],
      ['suppliers', '供应商应付', (st.accounts.paymentItems || []).length],
    ];
    rootEl.appendChild(el('div', { class: 'fin-toolbar' },
      el('div', { class: 'segmented', role: 'tablist', 'aria-label': '收付款视图' },
        tabs.map(([key, label, count]) => el('button', {
          type: 'button', role: 'tab', class: st.tab === key ? 'is-active' : '', 'aria-selected': st.tab === key ? 'true' : 'false',
          onclick: () => { st.tab = key; render(); },
        }, label, el('span', { class: 'fin-tab-count', text: String(count) })))),
      el('div', { class: 'fin-toolbar-right' },
        ['receipt', 'payment'].includes(st.tab) ? el('div', { class: 'search-field search-sm' },
          el('input', {
            type: 'search', placeholder: '搜索单号、往来单位或备注…', 'aria-label': '搜索收付款', value: st.query,
            onkeydown: (e) => { if (e.key === 'Enter') { st.query = e.target.value; load(); } },
            onchange: (e) => { st.query = e.target.value; },
          })) : null,
        el('input', {
          type: 'date', class: 'input', title: '开始日期', 'aria-label': '开始日期', value: st.dateFrom,
          onchange: (e) => { st.dateFrom = e.target.value; load(); },
        }),
        el('span', { class: 'fin-count', text: '至' }),
        el('input', {
          type: 'date', class: 'input', title: '结束日期', 'aria-label': '结束日期', value: st.dateTo,
          onchange: (e) => { st.dateTo = e.target.value; load(); },
        }),
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: st.loading ? '加载中…' : '查询', disabled: st.loading,
          onclick: () => load(),
        }),
      ),
    ));

    if (st.error) {
      rootEl.appendChild(el('div', { class: 'fin-error', role: 'alert', text: st.error }));
    }

    const panel = el('section', { class: 'panel flush', 'aria-label': '收付款列表' });
    if (st.loading && !st.payments.length) {
      panel.appendChild(el('div', { class: 'fin-empty', text: '正在加载…' }));
    } else if (['receipt', 'payment'].includes(st.tab)) {
      panel.appendChild(st.tab === 'receipt' ? renderPaymentTable('receipt') : renderPaymentTable('payment'));
    } else {
      const kind = st.tab === 'customers' ? 'receipt' : 'payment';
      panel.appendChild(renderAccountsTable(kind));
    }
    rootEl.appendChild(panel);
  }

  function metricCard(label, value, sub, cls) {
    return el('div', { class: 'fin-metric' },
      el('div', { class: 'k', text: label }),
      el('div', { class: 'v ' + (cls || ''), text: value }),
      el('div', { class: 's', text: sub }));
  }

  function renderPaymentTable(kind) {
    const m = KIND_META[kind];
    const items = st.payments.filter((p) => p.kind === kind);
    const wrap = el('div', { class: 'fin-table-wrap' });
    if (!items.length) {
      wrap.appendChild(el('div', { class: 'fin-empty', text: `还没有${m.label}记录。点右上角「登记${m.label}」开始。` }));
      return wrap;
    }
    const table = el('table', { class: 'fin-table' });
    table.appendChild(el('thead', null, el('tr', null,
      ['日期', '单号', m.partnerLabel, '方式', '金额', '核销情况', '状态', ''].map((h, i) => el('th', { class: [4, 5].includes(i) ? 'num' : '', text: h })),
    )));
    const tbody = el('tbody');
    for (const p of items) {
      const allocText = p.allocations && p.allocations.length
        ? p.allocations.map((a) => `${a.document_id} ${money(a.amount_cents)}`).join('；')
        : '未核销（挂账/预收预付）';
      const sub = p.unallocated_cents > 0 && p.allocations && p.allocations.length
        ? `未核销 ${money(p.unallocated_cents)}` : '';
      const tr = el('tr', null,
        el('td', null, el('div', { class: 'fin-mono', text: p.paid_at }), el('div', { class: 'fin-sub', text: p.id })),
        el('td', null, el('span', { class: 'fin-mono', text: p.id })),
        el('td', null, el('div', { text: p.partner_name || p.partner || '—' }),
          p.note ? el('div', { class: 'fin-sub', text: p.note }) : null),
        el('td', null, el('span', { text: METHOD_LABEL[p.method] || p.method || '—' })),
        el('td', { class: 'num' }, el('span', { class: 'fin-amount', text: money(p.amount_cents) })),
        el('td', { class: 'num' }, el('div', { class: 'fin-sub', style: 'white-space:normal;max-width:220px;margin-left:auto', text: allocText }),
          sub ? el('div', { class: 'fin-sub', text: sub }) : null),
        el('td', null, el('span', { class: 'fin-status ' + (p.status === 'active' ? 'ok' : 'void'), text: p.status === 'active' ? '有效' : '已作废' }),
          p.status === 'void' && p.void_reason ? el('div', { class: 'fin-sub', text: p.void_reason }) : null),
        el('td', null, p.status === 'active' ? el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '作废',
          onclick: () => voidPayment(p),
        }) : null),
      );
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function renderAccountsTable(kind) {
    const items = kind === 'receipt' ? (st.accounts.receiptItems || []) : (st.accounts.paymentItems || []);
    const isCust = kind === 'receipt';
    const wrap = el('div', { class: 'fin-table-wrap' });
    if (!items.length) {
      wrap.appendChild(el('div', { class: 'fin-empty', text: `暂无${isCust ? '客户应收' : '供应商应付'}数据。开单关联往来单位或登记收付款后会显示在这里。` }));
      return wrap;
    }
    const table = el('table', { class: 'fin-table' });
    table.appendChild(el('thead', null, el('tr', null,
      ['编码', isCust ? '客户' : '供应商', isCust ? '销售净额' : '采购净额', isCust ? '已收' : '已付', isCust ? '应收余额' : '应付余额', '最近业务', ''].map((h, i) => el('th', { class: [2, 3, 4].includes(i) ? 'num' : '', text: h })),
    )));
    const tbody = el('tbody');
    for (const it of items) {
      const tr = el('tr', { class: 'clickable', tabindex: 0, onclick: () => openStatement(kind, it.partner_id),
        onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openStatement(kind, it.partner_id); } } },
        el('td', null, el('span', { class: 'fin-mono', text: it.code })),
        el('td', null, el('div', { text: it.name }), it.active ? null : el('div', { class: 'fin-sub', text: '已停用' })),
        el('td', { class: 'num', text: money(it.total_docs_cents - it.total_returns_cents) }),
        el('td', { class: 'num', text: money(it.paid_cents) }),
        el('td', { class: 'num' }, el('span', { class: 'fin-amount ' + (it.balance_cents > 0 ? 'pos' : it.balance_cents < 0 ? 'neg' : ''), text: signedMoney(it.balance_cents) })),
        el('td', null, el('span', { class: 'fin-sub', text: it.last_activity || '—' })),
        el('td', null, el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '对账',
          onclick: (e) => { e.stopPropagation(); openStatement(kind, it.partner_id); },
        })),
      );
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  // ---------------- 作废 ----------------
  async function voidPayment(p) {
    const reason = window.prompt(`作废${KIND_META[p.kind].label}单 ${p.id}（${money(p.amount_cents)}）？\n请输入作废原因（可留空）：`, '');
    if (reason === null) return;
    try {
      await host.action('void_payment', { id: p.id, reason: reason.trim(), request_id: host.uuid() });
      toast(`${KIND_META[p.kind].label}单 ${p.id} 已作废`);
      await load();
    } catch (err) {
      toast((err && err.message) || String(err), true);
    }
  }

  // ---------------- 弹层基础 ----------------
  function ensureLayer() {
    if (!layerEl) {
      layerEl = el('div', { class: 'fin-layer', hidden: true });
      document.body.appendChild(layerEl);
      document.addEventListener('keydown', onEscape);
    }
    return layerEl;
  }
  function onEscape(e) {
    if (e.key !== 'Escape' || !layerEl || layerEl.hidden) return;
    if (modal) { closeModal(); e.stopPropagation(); }
    else if (statement) { closeStatement(); e.stopPropagation(); }
  }
  function showLayer(content) {
    const layer = ensureLayer();
    layer.replaceChildren(content);
    layer.hidden = false;
  }
  function hideLayer() {
    if (layerEl) { layerEl.replaceChildren(); layerEl.hidden = true; }
  }
  function closeModal() { modal = null; if (statement) renderStatement(); else hideLayer(); }
  function closeStatement() { statement = null; if (modal) renderModal(); else hideLayer(); }

  // ---------------- 收付款表单 ----------------
  async function openPaymentModal(opts) {
    const kind = opts.kind;
    modal = {
      kind, partnerId: opts.partnerId || '', docId: opts.docId || '',
      amount: opts.amountCents != null ? centsToYuan(opts.amountCents) : '',
      method: 'cash', paidAt: todayStr(), note: '',
      partners: [], account: null, alloc: {}, loadingPartners: true, loadingAccount: false,
      saving: false, error: '', docTotalCents: opts.docTotalCents || 0,
    };
    statement = null;
    renderModal();
    try {
      const res = await host.action('list_partners', { kind: KIND_META[kind].partnerKind });
      modal.partners = (res.data && res.data.items) || [];
      modal.loadingPartners = false;
      if (!modal.partnerId && modal.partners.length === 1) modal.partnerId = modal.partners[0].id;
      renderModal();
      if (modal.partnerId) await loadModalAccount();
    } catch (err) {
      if (modal) {
        modal.loadingPartners = false;
        modal.error = '加载往来单位失败：' + ((err && err.message) || err);
        renderModal();
      }
    }
  }

  async function loadModalAccount() {
    if (!modal || !modal.partnerId) return;
    modal.loadingAccount = true;
    modal.account = null;
    modal.alloc = {};
    renderModal();
    try {
      const res = await host.action('get_partner_account', { kind: modal.kind, partner_id: modal.partnerId });
      if (!modal) return;
      modal.account = res.data || null;
      if (modal.docId) {
        const out = (modal.account && modal.account.outstanding) || [];
        const target = out.find((d) => d.document_id === modal.docId);
        if (target) {
          if (!modal.amount) modal.amount = centsToYuan(target.outstanding_cents);
          modal.alloc[modal.docId] = centsToYuan(target.outstanding_cents);
        }
      }
    } catch (err) {
      if (modal) modal.error = '加载往来账款失败：' + ((err && err.message) || err);
    } finally {
      if (modal) { modal.loadingAccount = false; renderModal(); }
    }
  }

  function modalAllocTotalCents() {
    let sum = 0;
    for (const v of Object.values(modal.alloc || {})) {
      try { sum += yuanToCents(v, { allowZero: true }); } catch (_) { /* 校验在提交时提示 */ }
    }
    return sum;
  }

  function renderModal() {
    if (!modal) return;
    const m = KIND_META[modal.kind];
    const body = el('div', { class: 'fin-modal-body' });
    const partnerOptions = modal.partners.map((p) => el('option', {
      value: p.id, text: `${p.name}（${p.code}）`, selected: p.id === modal.partnerId,
    }));
    if (!modal.partners.some((p) => p.id === modal.partnerId)) {
      partnerOptions.unshift(el('option', { value: '', text: modal.loadingPartners ? '加载中…' : `请选择${m.partnerLabel}…`, selected: !modal.partnerId }));
    }
    const partnerSelect = el('select', {
      disabled: !!modal.docId || modal.saving,
      onchange: (e) => { modal.partnerId = e.target.value; modal.docId = ''; modal.error = ''; loadModalAccount(); },
    }, partnerOptions);
    partnerSelect.value = modal.partnerId;
    const amountInput = el('input', {
      type: 'text', inputmode: 'decimal', placeholder: '0.00', value: modal.amount,
      oninput: (e) => { modal.amount = e.target.value; updateAllocSummary(); },
    });
    const methodSelect = el('select', { disabled: modal.saving,
      onchange: (e) => { modal.method = e.target.value; } },
      PAY_METHODS.map(([v, l]) => el('option', { value: v, text: l, selected: v === modal.method })));
    methodSelect.value = modal.method;
    const dateInput = el('input', { type: 'date', value: modal.paidAt, disabled: modal.saving,
      onchange: (e) => { modal.paidAt = e.target.value || todayStr(); } });
    const noteInput = el('input', { type: 'text', placeholder: '例如：现金收款、月结、预收定金…', maxlength: 200, value: modal.note,
      oninput: (e) => { modal.note = e.target.value; } });

    body.appendChild(el('div', { class: 'fin-form-grid' },
      el('div', { class: 'fin-field' }, el('label', { text: m.partnerLabel + ' *' }), partnerSelect),
      el('div', { class: 'fin-field' }, el('label', { text: `${m.label}金额（元）*` }), amountInput),
      el('div', { class: 'fin-field' }, el('label', { text: '收付方式' }), methodSelect),
      el('div', { class: 'fin-field' }, el('label', { text: '日期' }), dateInput),
      el('div', { class: 'fin-field span-2' }, el('label', { text: '备注' }), noteInput),
    ));

    if (modal.docId) {
      body.appendChild(el('p', { class: 'fin-hint', text: `已从单据 ${modal.docId} 带入，本次${m.label}金额与核销金额可在下方调整。` }));
    }

    const allocHost = el('div', { id: 'finAllocHost' });
    body.appendChild(allocHost);
    fillAllocHost(allocHost);
    modal._allocHost = allocHost;

    if (modal.error) body.appendChild(el('div', { class: 'fin-error', role: 'alert', text: modal.error }));

    const footHint = el('span', { class: 'fin-foot-hint', id: 'finFootHint', text: '' });
    const saveBtn = el('button', {
      type: 'button', class: 'btn btn-primary', disabled: modal.saving || modal.loadingPartners,
      text: modal.saving ? '保存中…' : `保存${m.label}`,
      onclick: () => submitModal(),
    });
    const overlay = el('div', {
      class: 'fin-overlay', onclick: (e) => { if (e.target === overlay) closeModal(); },
    }, el('div', { class: 'fin-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': `登记${m.label}` },
      el('div', { class: 'fin-modal-head' },
        el('div', null, el('h2', { text: `登记${m.label}` }), el('p', { text: `${m.label}可核销已过账${m.docKind === 'sale' ? '销售出库单' : '采购入库单'}，也可作为预收/预付挂账。` })),
        el('button', { type: 'button', class: 'fin-close', 'aria-label': '关闭', text: '×', onclick: () => closeModal() })),
      body,
      el('div', { class: 'fin-modal-foot' }, footHint,
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', disabled: modal.saving, onclick: () => closeModal() }),
        saveBtn),
    ));
    showLayer(overlay);
    updateAllocSummary();
  }

  function fillAllocHost(hostEl) {
    if (!hostEl || !modal) return;
    hostEl.replaceChildren();
    const m = KIND_META[modal.kind];
    if (!modal.partnerId) {
      hostEl.appendChild(el('p', { class: 'fin-hint', text: `选择${m.partnerLabel}后可核销未结清的单据。` }));
      return;
    }
    if (modal.loadingAccount) {
      hostEl.appendChild(el('p', { class: 'fin-hint', text: '正在读取往来账款…' }));
      return;
    }
    const outstanding = (modal.account && modal.account.outstanding) || [];
    if (!outstanding.length) {
      hostEl.appendChild(el('div', { class: 'fin-alloc-box' },
        el('div', { class: 'fin-section-title' }, el('span', { text: '核销单据' })),
        el('p', { class: 'fin-hint', text: `该${m.partnerLabel}当前没有未结清的单据，本次${m.label}将记为挂账${modal.kind === 'receipt' ? '预收' : '预付'}。` })));
      return;
    }
    const table = el('table', { class: 'fin-alloc-table' });
    table.appendChild(el('thead', null, el('tr', null,
      el('th', { text: '' }), el('th', { text: '单据' }), el('th', { text: '日期' }),
      el('th', { class: 'num', text: '未结（元）' }), el('th', { class: 'num', text: '本次核销（元）' }),
    )));
    const tbody = el('tbody');
    for (const d of outstanding) {
      const checked = modal.alloc[d.document_id] !== undefined;
      const checkbox = el('input', {
        type: 'checkbox', checked: !!checked, disabled: modal.saving,
        onchange: (e) => {
          if (e.target.checked) {
            modal.alloc[d.document_id] = centsToYuan(d.outstanding_cents);
          } else {
            delete modal.alloc[d.document_id];
          }
          fillAllocHost(hostEl);
          updateAllocSummary();
        },
      });
      const input = el('input', {
        type: 'text', inputmode: 'decimal', value: modal.alloc[d.document_id] || '',
        disabled: !checked || modal.saving,
        oninput: (e) => { modal.alloc[d.document_id] = e.target.value; updateAllocSummary(); },
      });
      tbody.appendChild(el('tr', null,
        el('td', null, checkbox),
        el('td', null, el('span', { class: 'fin-mono', text: d.document_id })),
        el('td', null, el('span', { class: 'fin-sub', text: d.date })),
        el('td', { class: 'num' }, el('span', { class: 'fin-mono', text: centsToYuan(d.outstanding_cents) })),
        el('td', { class: 'num' }, input),
      ));
    }
    table.appendChild(tbody);
    hostEl.appendChild(el('div', { class: 'fin-alloc-box' },
      el('div', { class: 'fin-section-title' }, el('span', { text: '核销单据（可选）' }),
        el('span', { class: 'fin-hint', text: '勾选并填写核销金额，留空则挂账' })),
      el('div', { class: 'fin-alloc-scroll' }, table)));
  }

  function updateAllocSummary() {
    if (!modal || !modal._allocHost) return;
    const hint = modal._allocHost.parentElement && modal._allocHost.parentElement.querySelector('#finFootHint');
    let amountCents = 0;
    try { amountCents = yuanToCents(modal.amount, { allowZero: false }); } catch (_) { amountCents = 0; }
    const allocCents = modalAllocTotalCents();
    const remain = amountCents - allocCents;
    const elHint = document.getElementById('finFootHint');
    if (modal.error) {
      const errBox = modal._allocHost.parentElement && modal._allocHost.parentElement.querySelector('.fin-error');
      if (errBox) errBox.remove();
      modal.error = '';
    }
    if (elHint) {
      elHint.textContent = amountCents > 0 && modal.partnerId
        ? `本次核销 ${money(allocCents)}` + (remain > 0 ? `，未核销（挂账）${money(remain)}` : remain < 0 ? '，核销合计超过金额' : '')
        : '';
    }
  }

  async function submitModal() {
    if (!modal || modal.saving) return;
    const m = KIND_META[modal.kind];
    try {
      if (!modal.partnerId) throw new Error(`请选择${m.partnerLabel}`);
      const amountCents = yuanToCents(modal.amount);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(modal.paidAt)) throw new Error('请选择正确的日期');
      const allocations = [];
      let allocSum = 0;
      for (const [docId, val] of Object.entries(modal.alloc)) {
        if (String(val).trim() === '') continue;
        const c = yuanToCents(val, { allowZero: true });
        if (c <= 0) continue;
        allocSum += c;
        allocations.push({ document_id: docId, amount_cents: c });
      }
      if (allocSum > amountCents) throw new Error('核销金额合计不能超过本次收付款金额');
      modal.saving = true;
      modal.error = '';
      renderModal();
      const payload = {
        request_id: host.uuid(), kind: modal.kind, partner_id: modal.partnerId,
        amount_cents: amountCents, method: modal.method, paid_at: modal.paidAt,
        note: modal.note.trim() || undefined,
      };
      if (allocations.length) payload.allocations = allocations;
      const res = await host.action('save_payment', payload);
      const saved = (res.data && res.data.id) || '';
      modal = null;
      hideLayer();
      toast(`${m.label}单 ${saved} 已保存`);
      await load();
    } catch (err) {
      if (modal) {
        modal.saving = false;
        modal.error = (err && err.message) || String(err);
        renderModal();
      } else {
        toast((err && err.message) || String(err), true);
      }
    }
  }

  // ---------------- 对账抽屉 ----------------
  async function openStatement(kind, partnerId) {
    modal = null;
    statement = { kind, partnerId, data: null, loading: true, error: '' };
    renderStatement();
    try {
      const res = await host.action('get_partner_account', Object.assign({ kind, partner_id: partnerId }, filterArgs()));
      if (!statement) return;
      statement.data = res.data || null;
      statement.loading = false;
    } catch (err) {
      if (statement) { statement.loading = false; statement.error = (err && err.message) || String(err); }
    }
    renderStatement();
  }

  function renderStatement() {
    if (!statement) return;
    const stKind = statement.kind;
    const stPartnerId = statement.partnerId;
    const m = KIND_META[stKind];
    const body = el('div', { class: 'fin-modal-body' });
    const d = statement.data;
    if (statement.loading) body.appendChild(el('p', { class: 'fin-hint', text: '正在加载对账数据…' }));
    else if (statement.error) body.appendChild(el('div', { class: 'fin-error', text: statement.error }));
    else if (d) {
      body.appendChild(el('div', { class: 'fin-kv' },
        kvBox('期初余额', signedMoney(d.opening_cents)),
        kvBox(m.label === '收款' ? '应收余额' : '应付余额', signedMoney(d.balance_cents)),
        kvBox(stKind === 'receipt' ? '本期销售净额' : '本期采购净额', money(d.total_docs_cents - d.total_returns_cents)),
        kvBox(stKind === 'receipt' ? '本期已收' : '本期已付', money(d.paid_cents)),
      ));
      if (d.advance_cents > 0) {
        body.appendChild(el('p', { class: 'fin-hint warn', text: `${stKind === 'receipt' ? '客户多付/预收' : '向供应商多付/预付'}：${money(d.advance_cents)}` }));
      }
      const outstanding = d.outstanding || [];
      if (outstanding.length) {
        body.appendChild(el('div', { class: 'fin-alloc-box' },
          el('div', { class: 'fin-section-title' }, el('span', { text: `未结清单据（${outstanding.length} 张）` })),
          el('div', { class: 'fin-alloc-scroll' }, (() => {
            const t = el('table', { class: 'fin-alloc-table' });
            t.appendChild(el('thead', null, el('tr', null,
              el('th', { text: '单据' }), el('th', { text: '日期' }), el('th', { class: 'num', text: '单据金额' }),
              el('th', { class: 'num', text: '已核销' }), el('th', { class: 'num', text: '未结' }),
            )));
            const tb = el('tbody');
            for (const o of outstanding) {
              tb.appendChild(el('tr', null,
                el('td', null, el('span', { class: 'fin-mono', text: o.document_id })),
                el('td', null, el('span', { class: 'fin-sub', text: o.date })),
                el('td', { class: 'num', text: money(o.total_cents) }),
                el('td', { class: 'num', text: money(o.allocated_cents) }),
                el('td', { class: 'num' }, el('span', { class: 'fin-amount pos', text: money(o.outstanding_cents) })),
              ));
            }
            t.appendChild(tb);
            return t;
          })())));
      }
      body.appendChild(el('div', null,
        el('div', { class: 'fin-section-title' }, el('span', { text: '对账明细' })),
        (() => {
          const lines = d.lines || [];
          if (!lines.length) return el('p', { class: 'fin-hint', text: '当前日期范围内没有业务记录。' });
          const t = el('table', { class: 'fin-alloc-table' });
          t.appendChild(el('thead', null, el('tr', null,
            el('th', { text: '日期' }), el('th', { text: '类型' }), el('th', { text: '单号' }),
            el('th', { class: 'num', text: '金额' }), el('th', { class: 'num', text: '余额' }),
          )));
          const tb = el('tbody');
          for (const ln of lines) {
            tb.appendChild(el('tr', null,
              el('td', null, el('span', { class: 'fin-sub', text: ln.date })),
              el('td', { text: DOC_KIND_LABEL[ln.type] || ln.type }),
              el('td', null, el('span', { class: 'fin-mono', text: ln.ref_id })),
              el('td', { class: 'num' }, el('span', { class: 'fin-amount ' + (ln.amount_cents < 0 ? 'neg' : 'pos'), text: signedMoney(ln.amount_cents) })),
              el('td', { class: 'num' }, el('span', { class: 'fin-mono', text: signedMoney(ln.balance_cents) })),
            ));
          }
          t.appendChild(tb);
          return t;
        })()));
    }
    const overlay = el('div', {
      class: 'fin-overlay is-drawer', onclick: (e) => { if (e.target === overlay) closeStatement(); },
    }, el('aside', { class: 'fin-drawer', role: 'dialog', 'aria-modal': 'true', 'aria-label': `${m.label}对账` },
      el('div', { class: 'fin-modal-head' },
        el('div', null,
          el('h2', { text: d ? `${d.partner.name} · ${stKind === 'receipt' ? '客户对账' : '供应商对账'}` : `${m.label}对账` }),
          el('p', { text: d ? `编码 ${d.partner.code}${d.date_from || d.date_to ? ` · ${d.date_from || '最早'} 至 ${d.date_to || '最新'}` : ''}` : '' })),
        el('button', { type: 'button', class: 'fin-close', 'aria-label': '关闭', text: '×', onclick: () => closeStatement() })),
      body,
      el('div', { class: 'fin-modal-foot' },
        el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', onclick: () => closeStatement() }),
        d ? el('button', {
          type: 'button', class: 'btn btn-primary', text: `登记${m.label}`,
          onclick: () => { statement = null; openPaymentModal({ kind: stKind, partnerId: stPartnerId }); },
        }) : null)));
    showLayer(overlay);
  }

  function kvBox(k, v) {
    return el('div', { class: 'box' }, el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v }));
  }

  // ---------------- 注册视图与单据动作 ----------------
  host.addView({
    id: 'finance',
    title: '收付款',
    icon: 'wallet',
    canLeave: () => true,
    mount: (root) => {
      rootEl = root;
      root.classList.add('fin-page');
      st.tab = 'receipt';
      render();
      load();
      if (window.MutationObserver && !observer) {
        // 视图隐藏时保留数据，重新显示时自动刷新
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

  host.addDocumentAction({
    id: 'fin-payment',
    title: '登记收/付款',
    run: async (docId) => {
      let doc;
      try {
        const res = await host.action('get_document', { id: docId });
        doc = res.data;
      } catch (err) {
        toast('读取单据失败：' + ((err && err.message) || err), true);
        return;
      }
      if (!doc || !['sale', 'purchase'].includes(doc.kind)) {
        toast('只有销售出库单和采购入库单可以登记收付款', true);
        return;
      }
      if (!doc.partner_id) {
        toast('该单据未关联往来单位档案，请先在开单时选择客户/供应商', true);
        return;
      }
      const kind = doc.kind === 'sale' ? 'receipt' : 'payment';
      let amountCents = 0;
      try {
        const acct = await host.action('get_partner_account', { kind, partner_id: doc.partner_id });
        const target = ((acct.data && acct.data.outstanding) || []).find((o) => o.document_id === docId);
        if (!target) {
          toast('该单据已结清，无需再登记收付款');
          return;
        }
        amountCents = target.outstanding_cents;
      } catch (err) {
        toast('读取往来账款失败：' + ((err && err.message) || err), true);
        return;
      }
      openPaymentModal({ kind, partnerId: doc.partner_id, docId, amountCents });
    },
  });
}

if (typeof window !== 'undefined') window.DajuFinance = { register };
export default { register };
