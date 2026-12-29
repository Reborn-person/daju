/* 大橘进销存 — 顶栏通知提醒
 * 待审核单据、缺货补货建议、客户信用额度/账期逾期提醒、今日与本月经营简报。
 */
const STYLE_URL = new URL('./notify.css', import.meta.url).href;

function ensureStyle() {
  if (!document.querySelector('link[data-ntf-style="1"]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-ntf-style', '1');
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
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'disabled') node.disabled = !!v;
      else node.setAttribute(k, v);
    }
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
  }
  return node;
}

function svgIcon(name, cls) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', 'icon ' + (cls || 'icon-16'));
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#i-' + name);
  svg.appendChild(use);
  return svg;
}

export function register(host) {
  if (!host || typeof host.action !== 'function') throw new Error('notify.register 需要有效的 host');
  if (register._done) return;
  register._done = true;
  ensureStyle();

  const money = (cents) => host.formatMoney(cents);
  const signedMoney = (cents) => {
    const n = Number(cents) || 0;
    return (n < 0 ? '-' : '') + host.formatMoney(Math.abs(n));
  };
  const st = { data: null, loading: false, error: '', open: false, loaded: false };

  const badge = el('span', { class: 'ntf-badge', hidden: true });
  const btn = el('button', {
    type: 'button', class: 'btn btn-ghost ntf-btn', id: 'notifyBtn', 'aria-label': '通知提醒', title: '通知提醒', 'aria-expanded': 'false', 'aria-controls': 'notifyPanel',
    onclick: (e) => { e.stopPropagation(); togglePanel(); },
  }, svgIcon('bell', 'icon-16'), el('span', { class: 'hide-xs', text: '提醒' }), badge);
  const panel = el('div', { class: 'ntf-panel', id: 'notifyPanel', role: 'dialog', 'aria-label': '通知提醒', hidden: true });
  const anchor = el('div', { class: 'menu-anchor', id: 'notifyAnchor' }, btn, panel);

  const actions = document.querySelector('.topbar-actions');
  const userMenu = document.getElementById('userMenu');
  if (actions) {
    if (userMenu && userMenu.parentElement === actions) actions.insertBefore(anchor, userMenu);
    else actions.appendChild(anchor);
  }

  function updateBadge() {
    const counts = (st.data && st.data.counts) || null;
    const total = counts ? Number(counts.total || 0) : 0;
    const danger = counts ? (Number(counts.credit_limit || 0) + Number(counts.overdue || 0) + (Number(counts.pending_drafts || 0) > 0 ? 1 : 0)) > 0 : false;
    badge.hidden = total <= 0;
    badge.textContent = total > 99 ? '99+' : String(total);
    badge.classList.toggle('is-danger', danger);
  }

  async function refresh() {
    if (st.loading) return;
    st.loading = true;
    try {
      const res = await host.action('get_notifications', {});
      st.data = res.data || null;
      st.error = '';
      st.loaded = true;
    } catch (err) {
      st.error = (err && err.message) || String(err);
    } finally {
      st.loading = false;
      updateBadge();
      if (st.open) renderPanel();
    }
  }

  function togglePanel() {
    st.open = !st.open;
    panel.hidden = !st.open;
    btn.setAttribute('aria-expanded', st.open ? 'true' : 'false');
    if (st.open) {
      renderPanel();
      refresh();
    }
  }
  function closePanel() {
    if (!st.open) return;
    st.open = false;
    panel.hidden = true;
    btn.setAttribute('aria-expanded', 'false');
  }

  function itemButton(it) {
    const sev = it.severity === 'danger' ? 'danger' : it.severity === 'info' ? 'info' : '';
    return el('button', {
      type: 'button', class: 'ntf-item',
      onclick: () => {
        closePanel();
        if (it.link && typeof host.openView === 'function') host.openView(it.link);
      },
    },
      el('span', { class: 'ti' }, el('span', { class: 'ntf-dot ' + sev }), el('span', { text: it.title || '' })),
      el('span', { class: 'de', text: it.detail || '' }));
  }

  function section(title, sectionData) {
    const items = (sectionData && sectionData.items) || [];
    const count = sectionData ? Number(sectionData.count || items.length) : 0;
    if (!count) return null;
    return el('div', null,
      el('div', { class: 'ntf-section-title' }, el('span', { text: title }), el('span', { class: 'cnt', text: `共 ${count} 项` })),
      el('div', { class: 'ntf-list' }, items.map(itemButton)));
  }

  function briefCard(title, b) {
    if (!b) return null;
    return el('div', { class: 'ntf-brief-card' },
      el('div', { class: 't', text: title }),
      el('div', { class: 'ntf-brief-row' }, el('span', { class: 'k', text: '销售净额' }), el('span', { class: 'v', text: money(b.sales_net_cents) })),
      el('div', { class: 'ntf-brief-row' }, el('span', { class: 'k', text: '采购净额' }), el('span', { class: 'v', text: money(b.purchase_net_cents) })),
      el('div', { class: 'ntf-brief-row' }, el('span', { class: 'k', text: b.has_estimated ? '毛利（含估算）' : '毛利' }),
        el('span', { class: 'v ' + (Number(b.profit_cents) >= 0 ? 'good' : 'bad'), text: signedMoney(b.profit_cents) })),
      el('div', { class: 'ntf-brief-row' }, el('span', { class: 'k', text: '销售 / 采购单' }), el('span', { class: 'v', text: `${b.sale_doc_count || 0} / ${b.purchase_doc_count || 0}` })),
    );
  }

  function renderPanel() {
    if (!st.open) return;
    panel.replaceChildren();
    panel.appendChild(el('div', { class: 'ntf-head' },
      el('div', null,
        el('h3', { text: '通知提醒' }),
        el('div', { class: 'ntf-sub', text: st.data && st.data.generated_at ? '更新于 ' + new Date(st.data.generated_at).toLocaleTimeString('zh-CN', { hour12: false }) : '正在读取…' })),
      el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: st.loading ? '刷新中…' : '刷新', disabled: st.loading, onclick: () => refresh() })));
    const body = el('div', { class: 'ntf-body' });
    if (st.error) body.appendChild(el('div', { class: 'ntf-error', text: '读取提醒失败：' + st.error }));
    const d = st.data;
    if (!d && !st.error) {
      body.appendChild(el('div', { class: 'ntf-empty', text: '正在读取提醒…' }));
    } else if (d) {
      const brief = d.brief || {};
      body.appendChild(el('div', { class: 'ntf-brief' },
        briefCard('今日简报', brief.today),
        briefCard(d.month_from ? `${d.month_from.slice(0, 7)} 本月简报` : '本月简报', brief.month)));
      const secs = [
        section('待审核单据', d.pending_drafts),
        section('补货建议 · 低库存', d.low_stock),
        section('应收提醒 · 信用额度 / 逾期', d.receivables),
      ].filter(Boolean);
      if (secs.length) body.appendChild(el('div', { style: 'display:flex;flex-direction:column;gap:10px' }, secs));
      else body.appendChild(el('div', { class: 'ntf-empty', text: '暂无待处理提醒，经营状态良好。' }));
    }
    panel.appendChild(body);
    panel.appendChild(el('div', { class: 'ntf-foot', text: '点击提醒可跳转到对应页面；数据随账本刷新自动更新。' }));
  }

  document.addEventListener('click', (e) => {
    if (st.open && !anchor.contains(e.target)) closePanel();
  });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && st.open) closePanel(); });
  window.addEventListener('daju:state-refreshed', () => { refresh(); });
  setInterval(() => { if (!document.hidden && st.loaded) refresh(); }, 60_000);
  // 用户切换后刷新（整页刷新场景由页面重新加载处理；这里兜底）
  const origRefresh = host.refresh;
  refresh();
}

if (typeof window !== 'undefined') window.DajuNotify = { register };
export default { register };
