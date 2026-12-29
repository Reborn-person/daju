/* 大橘进销存 — 管理 › 操作日志（仅管理员）
 * 记录登录、账号、单据、收付款、商品、价格、往来单位、仓库、打印模板、系统设置等操作。
 */
const STYLE_URL = new URL('./oplog.css', import.meta.url).href;

function ensureStyle() {
  if (!document.querySelector('link[data-ol-style="1"]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-ol-style', '1');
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
function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('oplog.register 需要有效的 host');
  if (register._done) return;
  register._done = true;
  ensureStyle();

  const PAGE = 100;
  const st = {
    items: [], total: 0, categories: {}, loading: false, error: '',
    category: '', query: '', dateFrom: '', dateTo: '', offset: 0, expanded: new Set(), loaded: false,
  };
  let rootEl = null;

  async function load() {
    st.loading = true;
    st.error = '';
    render();
    try {
      const args = { limit: PAGE, offset: st.offset };
      if (st.category) args.category = st.category;
      if (st.query.trim()) args.query = st.query.trim();
      if (st.dateFrom) args.date_from = st.dateFrom;
      if (st.dateTo) args.date_to = st.dateTo;
      const res = await host.action('list_audit_logs', args);
      const data = res.data || {};
      st.items = data.items || [];
      st.total = data.total || 0;
      st.categories = data.categories || {};
      st.loaded = true;
    } catch (err) {
      st.error = (err && err.message) || String(err);
    } finally {
      st.loading = false;
      render();
    }
  }

  function render() {
    if (!rootEl) return;
    rootEl.classList.add('ol-page');
    rootEl.replaceChildren();
    rootEl.appendChild(host.pageHead({
      title: '操作日志',
      desc: '记录登录、账号、单据、收付款、商品、价格、往来单位、仓库与设置变更，供管理员追溯',
      actions: [el('button', { type: 'button', class: 'btn btn-secondary', text: st.loading ? '刷新中…' : '刷新', disabled: st.loading, onclick: () => load() })],
    }));

    const catKeys = Object.keys(st.categories);
    const catSel = el('select', { class: 'select', 'aria-label': '操作类型', onchange: (e) => { st.category = e.target.value; st.offset = 0; load(); } },
      el('option', { value: '', text: '全部类型', selected: !st.category }),
      catKeys.map((k) => el('option', { value: k, text: st.categories[k], selected: k === st.category })));
    catSel.value = st.category;
    const searchInp = el('input', {
      type: 'search', placeholder: '搜索操作人、摘要、单号…', 'aria-label': '搜索操作日志', value: st.query,
      onkeydown: (e) => { if (e.key === 'Enter') { st.query = e.target.value; st.offset = 0; load(); } },
      onchange: (e) => { st.query = e.target.value; },
    });
    rootEl.appendChild(el('div', { class: 'ol-toolbar' },
      el('div', { class: 'ol-toolbar-right' },
        catSel,
        el('input', { type: 'date', class: 'input', 'aria-label': '开始日期', value: st.dateFrom, onchange: (e) => { st.dateFrom = e.target.value; st.offset = 0; load(); } }),
        el('span', { class: 'ol-count', text: '至' }),
        el('input', { type: 'date', class: 'input', 'aria-label': '结束日期', value: st.dateTo, onchange: (e) => { st.dateTo = e.target.value; st.offset = 0; load(); } }),
        el('div', { class: 'search-field search-sm' }, searchInp),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '查询', disabled: st.loading, onclick: () => { st.query = searchInp.value; st.offset = 0; load(); } }),
      ),
      el('span', { class: 'ol-count', text: st.loading ? '加载中…' : `共 ${st.total} 条` }),
    ));

    if (st.error) rootEl.appendChild(el('div', { class: 'ol-error', role: 'alert', text: st.error }));

    const panel = el('section', { class: 'panel flush', 'aria-label': '操作日志列表' });
    if (st.loading && !st.loaded) {
      panel.appendChild(el('div', { class: 'ol-empty', text: '正在读取操作日志…' }));
    } else if (!st.items.length) {
      panel.appendChild(el('div', { class: 'ol-empty', text: '没有符合条件的操作日志' }));
    } else {
      const wrap = el('div', { class: 'ol-table-wrap' });
      const table = el('table', { class: 'ol-table' });
      table.appendChild(el('thead', null, el('tr', null,
        ['时间', '操作人', '类型', '操作', '摘要'].map((h) => el('th', { text: h })))));
      const tbody = el('tbody');
      for (const it of st.items) {
        const open = st.expanded.has(it.id);
        const toggle = () => {
          if (open) st.expanded.delete(it.id); else st.expanded.add(it.id);
          render();
        };
        const tr = el('tr', { class: 'ol-row' + (open ? ' is-open' : ''), tabindex: 0, onclick: toggle,
          onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } } },
          el('td', { class: 'time', text: fmtTime(it.created_at) }),
          el('td', { class: 'nowrap' }, el('div', { class: 'ol-actor', text: it.actor_name || '系统' }),
            it.actor_role ? el('div', { class: 'ol-role', text: it.actor_role }) : null),
          el('td', { class: 'nowrap' }, el('span', { class: 'ol-cat ' + it.category, text: it.category_label || it.category })),
          el('td', { class: 'nowrap', text: it.action || '—' }),
          el('td', { text: it.summary || '—' }),
        );
        tbody.appendChild(tr);
        if (open) {
          const detail = it.detail;
          const detailText = detail == null ? '（无更多详情）' : (typeof detail === 'string' ? detail : JSON.stringify(detail, null, 2));
          tbody.appendChild(el('tr', { class: 'ol-detail-row' }, el('td', { colspan: 5 },
            el('pre', { class: 'ol-detail-pre', text: detailText }))));
        }
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      panel.appendChild(wrap);
      const from = st.offset + 1;
      const to = Math.min(st.offset + PAGE, st.total);
      panel.appendChild(el('div', { class: 'ol-foot' },
        el('span', { text: `第 ${from}–${to} 条，共 ${st.total} 条 · 点击一行展开详情` }),
        el('div', { class: 'ol-pager' },
          el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '上一页', disabled: st.offset <= 0 || st.loading, onclick: () => { st.offset = Math.max(0, st.offset - PAGE); load(); } }),
          el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '下一页', disabled: st.offset + PAGE >= st.total || st.loading, onclick: () => { st.offset += PAGE; load(); } }),
        )));
    }
    rootEl.appendChild(panel);
  }

  host.addView({
    id: 'oplog',
    title: '操作日志',
    icon: 'history',
    canLeave: () => true,
    mount: (root) => {
      rootEl = root;
      root.classList.add('ol-page');
      render();
      load();
      return () => { if (rootEl === root) rootEl = null; };
    },
  });
}

if (typeof window !== 'undefined') window.DajuOplog = { register };
export default { register };
