/* 大橘进销存 — 审核（单据审核 + 正式单据统一打印）
 * 开单页「保存待审核」的单据会出现在「待审核」里；管理员审核通过后写入库存与正式单据，
 * 正式单据在本页「正式单据」里统一筛选、批量打印（审核通过时也可选择立即打印）。
 */

const STYLE_URL = new URL('./audit.css', import.meta.url).href;

const KIND_META = {
  sale: { label: '销售出库单', badge: '销', cls: 'kind-sale', money: true },
  purchase: { label: '采购入库单', badge: '采', cls: 'kind-purchase', money: true },
  transfer: { label: '库存调拨单', badge: '调', cls: 'kind-transfer', money: false },
  stocktake: { label: '库存盘点单', badge: '盘', cls: 'kind-stocktake', money: false },
  sale_return: { label: '销售退货单', badge: '销退', cls: 'kind-sale_return', money: true },
  purchase_return: { label: '采购退货单', badge: '采退', cls: 'kind-purchase_return', money: true },
};

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'html') node.innerHTML = v;
      else if (k === 'htmlFor') node.htmlFor = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value') node.value = v;
      else if (k === 'checked') node.checked = !!v;
      else if (k === 'disabled') node.disabled = !!v;
      else if (k === 'hidden') node.hidden = !!v;
      else node.setAttribute(k, v);
    }
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
  }
  return node;
}

function opt(value, text) {
  return el('option', { value, text });
}

function timeText(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  } catch (_) { return String(iso); }
}

function localDay(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  } catch (_) { return String(iso).slice(0, 10); }
}

function inDateRange(iso, from, to) {
  const day = localDay(iso);
  if (!day) return !from && !to;
  if (from && day < from) return false;
  if (to && day > to) return false;
  return true;
}

// ---------------- 日期范围选择器（今天 / 昨天 / 前天 / 3天内 / 近7天 / 近30天 / 自定义周期） ----------------
const DRP_ICON_CAL = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M16 3v4M8 3v4M3 11h18"/></svg>';
const DRP_ICON_CHEV = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
const DRP_ICON_PREV = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>';
const DRP_ICON_NEXT = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
const DRP_ICON_CHECK = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5 9-10"/></svg>';

const RANGE_PRESETS = [
  { key: 'today', label: '今天' },
  { key: 'yesterday', label: '昨天' },
  { key: 'before_yesterday', label: '前天' },
  { key: 'within3', label: '3天内' },
  { key: 'last7', label: '近7天' },
  { key: 'last30', label: '近30天' },
];
const DRP_WEEKDAYS = ['日', '一', '二', '三', '四', '五', '六'];

function drpPad(n) { return String(n).padStart(2, '0'); }
function dayKey(d) { return `${d.getFullYear()}-${drpPad(d.getMonth() + 1)}-${drpPad(d.getDate())}`; }
function parseDayKey(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || ''));
  if (!m) return null;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  return Number.isNaN(d.getTime()) ? null : d;
}
function shiftDay(base, delta) { return new Date(base.getFullYear(), base.getMonth(), base.getDate() + delta); }
function todayDay() { const n = new Date(); return new Date(n.getFullYear(), n.getMonth(), n.getDate()); }
function presetRange(key) {
  const t = todayDay();
  if (key === 'today') return [dayKey(t), dayKey(t)];
  if (key === 'yesterday') { const d = shiftDay(t, -1); return [dayKey(d), dayKey(d)]; }
  if (key === 'before_yesterday') { const d = shiftDay(t, -2); return [dayKey(d), dayKey(d)]; }
  if (key === 'within3') return [dayKey(shiftDay(t, -2)), dayKey(t)];
  if (key === 'last7') return [dayKey(shiftDay(t, -6)), dayKey(t)];
  if (key === 'last30') return [dayKey(shiftDay(t, -29)), dayKey(t)];
  return ['', ''];
}
function matchPreset(from, to) {
  if (!from && !to) return '';
  if (!from || !to) return 'custom';
  for (const p of RANGE_PRESETS) {
    const [f, t] = presetRange(p.key);
    if (f === from && t === to) return p.key;
  }
  return 'custom';
}
function shortRangeText(from, to) {
  const f = parseDayKey(from), t = parseDayKey(to);
  const fp = (d) => `${d.getFullYear()}/${drpPad(d.getMonth() + 1)}/${drpPad(d.getDate())}`;
  if (!f && !t) return '日期';
  if (f && !t) return fp(f);
  if (!f && t) return fp(t);
  if (f.getFullYear() === t.getFullYear()) {
    if (f.getTime() === t.getTime()) return `${drpPad(f.getMonth() + 1)}/${drpPad(f.getDate())}`;
    return `${drpPad(f.getMonth() + 1)}/${drpPad(f.getDate())} – ${drpPad(t.getMonth() + 1)}/${drpPad(t.getDate())}`;
  }
  return `${fp(f)} – ${fp(t)}`;
}
function fullRangeText(from, to) {
  const f = parseDayKey(from), t = parseDayKey(to);
  const fp = (d) => `${d.getFullYear()}/${drpPad(d.getMonth() + 1)}/${drpPad(d.getDate())}`;
  if (f && t) return `${fp(f)} – ${fp(t)}`;
  if (f) return `${fp(f)} – 请选择结束日期`;
  if (t) return `请选择开始日期 – ${fp(t)}`;
  return '请选择日期范围';
}

function buildDateRangePicker(opts) {
  const onChange = (opts && opts.onChange) || (() => {});
  let from = (opts && opts.from) || '';
  let to = (opts && opts.to) || '';
  let pop = null;
  let draftFrom = '';
  let draftTo = '';
  let activePreset = '';
  let viewYear = 0;
  let viewMonth = 0;

  const labelEl = el('span', { class: 'au-drp-label' });
  const trigger = el('button', {
    type: 'button', class: 'au-drp-trigger', 'aria-haspopup': 'dialog', 'aria-expanded': 'false',
    title: '按日期筛选：今天 / 昨天 / 前天 / 3天内 / 近7天 / 近30天 / 自定义周期',
  },
    el('span', { class: 'au-drp-ico', html: DRP_ICON_CAL }),
    labelEl,
    el('span', { class: 'au-drp-caret', html: DRP_ICON_CHEV }));
  const wrap = el('div', { class: 'au-drp' }, trigger);
  trigger.addEventListener('click', (ev) => { ev.stopPropagation(); if (pop) close(); else open(); });

  function refreshTrigger() {
    labelEl.textContent = shortRangeText(from, to);
    trigger.classList.toggle('has-range', !!(from || to));
  }
  refreshTrigger();

  function onDocDown(ev) {
    if (!pop) return;
    if (pop.contains(ev.target) || trigger.contains(ev.target)) return;
    close();
  }
  function onKey(ev) {
    if (ev.key === 'Escape' && pop) { ev.preventDefault(); ev.stopPropagation(); close(); }
  }
  function onResize() { if (pop) close(); }
  function onScroll(ev) { if (pop && !pop.contains(ev.target)) close(); }

  function close() {
    if (!pop) return;
    document.removeEventListener('mousedown', onDocDown, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onResize);
    window.removeEventListener('scroll', onScroll, true);
    pop.remove();
    pop = null;
    trigger.setAttribute('aria-expanded', 'false');
  }

  function open() {
    draftFrom = from;
    draftTo = to;
    activePreset = matchPreset(from, to);
    const base = parseDayKey(draftFrom) || parseDayKey(draftTo) || todayDay();
    viewYear = base.getFullYear();
    viewMonth = base.getMonth();
    pop = el('div', { class: 'au-drp-pop', role: 'dialog', 'aria-label': '选择日期范围' });
    document.body.appendChild(pop);
    paintPop();
    positionPop();
    trigger.setAttribute('aria-expanded', 'true');
    document.addEventListener('mousedown', onDocDown, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onResize);
    window.addEventListener('scroll', onScroll, true);
  }

  function positionPop() {
    if (!pop) return;
    const r = trigger.getBoundingClientRect();
    const pw = pop.offsetWidth;
    const ph = pop.offsetHeight;
    let left = r.left;
    if (left + pw > window.innerWidth - 8) left = Math.max(8, window.innerWidth - 8 - pw);
    let top = r.bottom + 6;
    if (top + ph > window.innerHeight - 8) top = Math.max(8, r.top - 6 - ph);
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }

  function shiftMonth(delta) {
    const d = new Date(viewYear, viewMonth + delta, 1);
    viewYear = d.getFullYear();
    viewMonth = d.getMonth();
    paintPop();
  }

  function pickDay(k) {
    if (activePreset !== 'custom') {
      // 从快捷范围切到自定义：点中的一天作为新的开始日期
      draftFrom = k; draftTo = ''; activePreset = 'custom';
    } else if (!draftFrom || (draftFrom && draftTo)) {
      draftFrom = k; draftTo = '';
    } else if (k < draftFrom) {
      draftTo = draftFrom; draftFrom = k;
    } else {
      draftTo = k;
    }
    paintPop();
  }

  function apply() {
    let f = draftFrom || '';
    let t = draftTo || '';
    if (f && !t) t = f;
    if (t && !f) f = t;
    from = f;
    to = t;
    refreshTrigger();
    close();
    onChange(from, to);
  }

  function paintPop() {
    if (!pop) return;
    pop.replaceChildren();

    const left = el('div', { class: 'au-drp-left' });
    for (const p of RANGE_PRESETS) {
      const on = activePreset === p.key;
      left.appendChild(el('button', {
        type: 'button', class: 'au-drp-preset' + (on ? ' is-active' : ''), 'aria-pressed': String(on),
        onclick: () => {
          const [f, t] = presetRange(p.key);
          draftFrom = f; draftTo = t; activePreset = p.key;
          const d = parseDayKey(f) || todayDay();
          viewYear = d.getFullYear(); viewMonth = d.getMonth();
          paintPop();
        },
      }, el('span', { text: p.label }), on ? el('span', { class: 'au-drp-preset-check', html: DRP_ICON_CHECK }) : null));
    }
    const customOn = activePreset === 'custom';
    left.appendChild(el('button', {
      type: 'button', class: 'au-drp-preset' + (customOn ? ' is-active' : ''), 'aria-pressed': String(customOn),
      onclick: () => { activePreset = 'custom'; paintPop(); },
    }, el('span', { text: '自定义周期' }), customOn ? el('span', { class: 'au-drp-preset-check', html: DRP_ICON_CHECK }) : null));

    const right = el('div', { class: 'au-drp-right' },
      el('div', { class: 'au-drp-head' },
        el('button', { type: 'button', class: 'au-drp-nav', 'aria-label': '上个月', html: DRP_ICON_PREV, onclick: () => shiftMonth(-1) }),
        el('div', { class: 'au-drp-month', text: `${viewYear}年${viewMonth + 1}月` }),
        el('button', { type: 'button', class: 'au-drp-nav', 'aria-label': '下个月', html: DRP_ICON_NEXT, onclick: () => shiftMonth(1) })),
      el('div', { class: 'au-drp-week' }, DRP_WEEKDAYS.map((w) => el('span', { text: w }))));

    const grid = el('div', { class: 'au-drp-grid' });
    const first = new Date(viewYear, viewMonth, 1);
    const startDay = shiftDay(first, -first.getDay());
    const todayK = dayKey(todayDay());
    const [a, b] = (draftFrom && draftTo)
      ? (draftFrom <= draftTo ? [draftFrom, draftTo] : [draftTo, draftFrom])
      : [draftFrom, ''];
    for (let i = 0; i < 42; i++) {
      const d = shiftDay(startDay, i);
      const k = dayKey(d);
      const isStart = !!a && k === a;
      const isEnd = !!b && k === b;
      const inRange = !!a && !!b && k > a && k < b;
      let cls = 'au-drp-day';
      if (d.getMonth() !== viewMonth) cls += ' is-out';
      if (k === todayK) cls += ' is-today';
      if (isStart) cls += ' is-edge is-start';
      if (isEnd) cls += ' is-edge is-end';
      if (isStart && isEnd) cls += ' is-single';
      if (inRange) cls += ' is-mid';
      grid.appendChild(el('button', {
        type: 'button', class: cls, 'data-day': k, text: String(d.getDate()),
        'aria-label': `${d.getFullYear()}年${d.getMonth() + 1}月${d.getDate()}日`,
        'aria-pressed': String(isStart || isEnd || inRange),
        onclick: () => pickDay(k),
      }));
    }
    right.appendChild(grid);
    right.appendChild(el('div', { class: 'au-drp-foot' },
      el('span', { class: 'au-drp-range-text', text: fullRangeText(draftFrom, draftTo) }),
      el('div', { class: 'au-drp-actions' },
        el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '取消', onclick: () => close() }),
        el('button', { type: 'button', class: 'btn btn-primary btn-sm au-drp-apply', text: '应用', onclick: () => apply() }))));

    pop.append(left, right);
  }

  function setValue(f, t) {
    from = f || '';
    to = t || '';
    refreshTrigger();
  }

  return { el: wrap, setValue, close };
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('audit.register 需要有效的 host');
  if (register._done) return;
  register._done = true;

  if (!document.querySelector('link[data-au-style="1"]')) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-au-style', '1');
    document.head.appendChild(link);
  }

  const st = {
    tab: 'pending',          // pending | docs
    drafts: [],
    loadingDrafts: false,
    selectedId: '',
    postingId: '',
    pendingSelected: new Set(),
    batchBusy: false,
    error: '',
    banner: '',
    whNames: {},
    partnerNames: {},
    docsSelected: new Set(),
    docQuery: '',
    docKind: '',
    docDateFrom: '',
    docDateTo: '',
    pendingQuery: '',
    pendingDateFrom: '',
    pendingDateTo: '',
    refreshing: false,
  };
  let rootEl = null;
  let viewObserver = null;
  let wasActive = false;

  function currentUser() {
    const s = host.getState ? host.getState() : null;
    return (s && s.user) || window.dajuCurrentUser || null;
  }
  function isAdmin() {
    const u = currentUser();
    return !!(u && u.role === 'admin');
  }
  function operatorName() {
    const u = currentUser();
    const name = u && String(u.display_name || '').trim();
    return name || '本机操作员';
  }
  function toast(msg, isErr) { if (typeof host.toast === 'function') host.toast(msg, !!isErr); }

  function kindMeta(kind) {
    return KIND_META[kind] || { label: kind || '单据', badge: '单', cls: '', money: false };
  }

  function kindBadge(kind) {
    const m = kindMeta(kind);
    return el('span', { class: 'au-kind-badge ' + m.cls, text: m.badge, title: m.label });
  }

  function productName(sku, fallbackName) {
    const products = (host.getState().products || []);
    const p = products.find((x) => x.sku === sku);
    return (p && p.name) || fallbackName || '';
  }

  function lineUnit(ln, sku) {
    if (ln.unit) return ln.unit;
    const products = (host.getState().products || []);
    const p = products.find((x) => x.sku === sku);
    return (p && p.unit) || '';
  }

  function lineQty(ln, kind) {
    if (kind === 'stocktake') return ln.counted_quantity != null ? ln.counted_quantity : '—';
    return ln.quantity != null ? ln.quantity : '—';
  }

  function linePriceText(ln) {
    if (ln.unit_price_cents != null && Number.isFinite(Number(ln.unit_price_cents))) {
      const s = String(host.formatMoney(Number(ln.unit_price_cents)));
      return s.indexOf('.') >= 0 ? s.replace(/0+$/, '').replace(/\.$/, '') : s;
    }
    if (ln.price_mode === 'auto' || ln.quote_ref) return '自动报价';
    return '—';
  }

  function lineSubtotal(ln) {
    const q = Number(ln.quantity), c = Number(ln.unit_price_cents);
    if (Number.isInteger(q) && q > 0 && Number.isInteger(c) && c > 0) return host.formatMoney(q * c);
    return '—';
  }

  function draftTotalCents(d) {
    if (kindMeta(d.kind).money && d.total_cents) return d.total_cents;
    let sum = 0;
    for (const ln of d.lines || []) {
      const q = Number(ln.quantity), c = Number(ln.unit_price_cents);
      if (Number.isInteger(q) && q > 0 && Number.isInteger(c) && c > 0) sum += q * c;
    }
    return sum;
  }

  function partnerNameOf(d) {
    if (d.partner) return d.partner;
    if (d.partner_id && st.partnerNames[d.partner_id]) return st.partnerNames[d.partner_id];
    const snap = d.partner_snapshot;
    if (snap && typeof snap === 'object' && snap.name) return snap.name;
    return '';
  }

  function draftWho(d) {
    const pn = partnerNameOf(d);
    if (pn) return pn;
    if (d.warehouse_id) return st.whNames[d.warehouse_id] || d.warehouse_id;
    return '—';
  }

  function docWho(d) {
    const pn = partnerNameOf(d);
    if (pn) return pn;
    if (d.warehouse_name) return d.warehouse_name;
    if (d.warehouse_id) return st.whNames[d.warehouse_id] || d.warehouse_id;
    return '—';
  }

  function selectedDraft() {
    return st.drafts.find((d) => d.id === st.selectedId) || null;
  }

  // ---------------- 数据加载 ----------------
  async function loadWarehouses() {
    try {
      const res = await host.action('list_warehouses', { active: true });
      const items = (res && res.data && res.data.items) || [];
      const map = {};
      for (const w of items) map[w.id] = w.name || w.id;
      st.whNames = map;
    } catch (_) { /* 名字取不到就显示仓库 ID */ }
  }

  async function loadPartnerNames() {
    try {
      const map = {};
      for (const kind of ['customer', 'supplier']) {
        const res = await host.action('list_partners', { kind });
        const items = (res && res.data && res.data.items) || [];
        for (const p of items) if (p && p.id) map[p.id] = p.name || p.id;
      }
      st.partnerNames = map;
    } catch (_) { /* 往来方名字取不到时回退显示仓库 / 散客 */ }
  }

  async function loadDrafts() {
    st.loadingDrafts = true;
    try {
      const res = await host.action('list_doc_drafts', { status: 'draft', limit: 500 });
      const items = (res && res.data && res.data.items) || [];
      st.drafts = items.filter((d) => d.status === 'draft' || d.status === 'posting');
    } catch (e) {
      st.error = '读取待审核单据失败：' + ((e && e.message) || String(e));
      st.drafts = [];
    } finally {
      st.loadingDrafts = false;
    }
    if (st.selectedId && !st.drafts.some((d) => d.id === st.selectedId)) st.selectedId = '';
    if (!st.selectedId && st.tab === 'pending' && st.drafts.length) st.selectedId = st.drafts[0].id;
    for (const id of Array.from(st.pendingSelected)) {
      if (!st.drafts.some((d) => d.id === id)) st.pendingSelected.delete(id);
    }
  }

  async function refreshAll(silent) {
    if (st.refreshing) return;
    st.refreshing = true;
    st.error = '';
    render();
    try {
      if (typeof host.refresh === 'function') {
        try { await host.refresh({ silent: true }); } catch (_) { /* 忽略，仍用当前缓存渲染 */ }
      }
      await Promise.all([loadDrafts(), loadWarehouses(), loadPartnerNames()]);
    } finally {
      st.refreshing = false;
      render();
    }
    if (!silent) toast('已刷新审核数据');
  }

  function openPrintFor(ids, opts) {
    const list = (ids || []).filter(Boolean);
    if (!list.length) return;
    const params = { documentIds: list.slice() };
    if (opts && opts.directPrint) params.directPrint = true;
    if (window.DajuPrinting && typeof window.DajuPrinting.openPrint === 'function') {
      window.DajuPrinting.openPrint(params);
      return;
    }
    host.openView('print-center', { documentIds: list.slice() });
  }

  // ---------------- 审核动作 ----------------
  async function approveDraft(d, andPrint) {
    if (!d || st.postingId) return;
    if (!isAdmin()) { toast('仅管理员可审核过账', true); return; }
    if (d.status === 'posting') { toast('这张单据正在过账中，请稍候刷新', true); return; }
    st.error = '';
    st.banner = '';
    st.postingId = d.id;
    render();
    try {
      const res = await host.action('post_doc_draft', {
        id: d.id,
        expected_revision: d.revision,
        reviewer: operatorName(),
        request_id: host.uuid(),
      });
      const doc = (res && res.data) || {};
      const docId = doc.id || d.doc_no || '';
      const dk = kindMeta(d.kind);
      st.postingId = '';
      st.pendingSelected.delete(d.id);
      st.banner = '审核通过：' + dk.label + '（' + timeText(d.created_at) + '），库存与流水已更新。';
      st.selectedId = '';
      try { window.dispatchEvent(new CustomEvent('daju:audit-posted', { detail: { draftId: d.id, doc } })); } catch (_) { /* ignore */ }
      await Promise.all([loadDrafts(), loadWarehouses(), loadPartnerNames()]);
      try { await host.refresh({ silent: true }); } catch (_) { /* ignore */ }
      if (st.tab === 'pending' && !st.selectedId && st.drafts.length) st.selectedId = st.drafts[0].id;
      render();
      toast('审核通过：' + dk.label);
      if (andPrint && docId) openPrintFor([docId]);
    } catch (e) {
      st.postingId = '';
      st.error = '审核未通过：' + ((e && e.message) || String(e));
      await loadDrafts();
      render();
    }
  }

  // 批量审核：逐张审核所选待审核单据，全部成功后按需一次批量打印生成的所有正式单据
  async function batchApprove(andPrint) {
    if (st.batchBusy || st.postingId) return;
    if (!isAdmin()) { toast('仅管理员可审核过账', true); return; }
    const targets = st.drafts.filter((d) => st.pendingSelected.has(d.id) && d.status === 'draft');
    if (!targets.length) { toast('请先勾选要审核的单据', true); return; }
    st.error = '';
    st.banner = '';
    st.batchBusy = true;
    render();
    const okDocs = [];
    const failures = [];
    for (const d of targets) {
      try {
        const res = await host.action('post_doc_draft', {
          id: d.id, expected_revision: d.revision, reviewer: operatorName(), request_id: host.uuid(),
        });
        const doc = (res && res.data) || {};
        const docId = doc.id || d.doc_no || '';
        if (docId) okDocs.push(docId);
        st.pendingSelected.delete(d.id);
        try { window.dispatchEvent(new CustomEvent('daju:audit-posted', { detail: { draftId: d.id, doc } })); } catch (_) { /* ignore */ }
      } catch (e) {
        failures.push(kindMeta(d.kind).label + '（' + timeText(d.created_at) + '）：' + ((e && e.message) || String(e)));
      }
    }
    st.batchBusy = false;
    await Promise.all([loadDrafts(), loadWarehouses(), loadPartnerNames()]);
    try { await host.refresh({ silent: true }); } catch (_) { /* ignore */ }
    if (failures.length) st.error = '有 ' + failures.length + ' 张审核未通过：' + failures.join('；');
    if (okDocs.length) {
      st.banner = '批量审核通过 ' + okDocs.length + ' 张，库存与流水已更新。';
      toast('批量审核通过 ' + okDocs.length + ' 张');
    }
    st.selectedId = st.drafts.length ? st.drafts[0].id : '';
    render();
    if (andPrint && okDocs.length) openPrintFor(okDocs, { directPrint: true });
  }

  // ---------------- 查询筛选 ----------------
  function pendingFilterActive() {
    return !!(st.pendingQuery.trim() || st.pendingDateFrom || st.pendingDateTo);
  }

  function filteredDrafts() {
    const q = st.pendingQuery.trim().toLowerCase();
    return st.drafts.filter((d) => {
      if (!inDateRange(d.created_at, st.pendingDateFrom, st.pendingDateTo)) return false;
      if (!q) return true;
      const k = kindMeta(d.kind);
      const hay = [k.label, partnerNameOf(d), d.note, d.maker, d.warehouse_id, st.whNames[d.warehouse_id] || '',
        ...(d.lines || []).map((ln) => (ln.sku || '') + ' ' + (productName(ln.sku, ln.name) || ln.name || ''))].join(' ').toLowerCase();
      return hay.includes(q);
    });
  }

  // ---------------- 渲染：待审核 ----------------
  function buildDraftList() {
    const listCard = el('section', { class: 'panel au-list-card', 'aria-label': '待审核单据' });
    listCard.appendChild(el('div', { class: 'panel-head' },
      el('div', null,
        el('h3', null, '待审核单据', el('span', { class: 'au-count', text: String(st.drafts.length) })),
        el('p', { class: 'panel-sub', text: '「开单」页保存待审核的单据会到这里；可按单据名称、客户、商品或日期查询，点一行查看明细，或勾选多张批量审核、批量审核并打印。' }))));
    if (st.loadingDrafts && !st.drafts.length) {
      listCard.appendChild(el('div', { class: 'au-empty', text: '正在读取待审核单据…' }));
      return listCard;
    }
    if (!st.drafts.length) {
      listCard.appendChild(el('div', { class: 'au-empty' },
        el('strong', { text: '没有待审核的单据' }),
        el('span', { text: '在「开单」页填好单据后点「保存待审核」（或按 Ctrl+S），保存的单据会出现在这里等待审核。' })));
      return listCard;
    }
    const qInp = el('input', {
      class: 'input au-search', type: 'search', value: st.pendingQuery,
      placeholder: '搜索客户 / 商品 / 备注…', 'aria-label': '搜索待审核单据',
    });
    const countEl = el('span', { class: 'au-query-count', text: '' });
    const area = el('div');

    const paintPending = () => {
      const shown = filteredDrafts();
      countEl.textContent = `共 ${st.drafts.length} 张 · 当前显示 ${shown.length} 张`;
      area.replaceChildren();
      if (!shown.length) {
        area.appendChild(el('div', { class: 'au-empty' },
          el('strong', { text: '没有符合条件的待审核单据' }),
          el('span', { text: '换个关键词或日期范围试试，或点「清空筛选」查看全部。' })));
        return;
      }
      const admin = isAdmin();
      const busy = st.batchBusy || !!st.postingId;
      const allChecked = shown.length > 0 && shown.every((d) => st.pendingSelected.has(d.id));
      const selCount = st.pendingSelected.size;
      const bar = el('div', { class: 'au-pending-bar' },
        el('label', { class: 'au-check-all' },
          el('input', {
            type: 'checkbox', checked: allChecked, disabled: !shown.length || busy, 'aria-label': '全选待审核单据',
            onchange: (ev) => {
              if (ev.target.checked) for (const d of shown) st.pendingSelected.add(d.id);
              else st.pendingSelected.clear();
              render();
            },
          }),
          el('span', { text: '全选' })),
        el('button', {
          type: 'button', class: 'btn btn-ghost btn-sm', text: '清空选择', disabled: !selCount || busy,
          onclick: () => { st.pendingSelected.clear(); render(); },
        }),
        el('span', { class: 'au-sel-count' + (selCount ? ' has' : ''), text: selCount ? ('已选 ' + selCount + ' 张') : '勾选后可批量审核' }),
        el('div', { class: 'au-pending-actions' },
          el('button', {
            type: 'button', class: 'btn btn-secondary', text: st.batchBusy ? '正在审核…' : '批量审核通过',
            disabled: !admin || !selCount || busy,
            title: admin ? '审核通过所选单据（不立即打印）' : '仅管理员可审核过账',
            onclick: () => { batchApprove(false); },
          }),
          el('button', {
            type: 'button', class: 'btn btn-primary', text: st.batchBusy ? '正在审核…' : '批量审核并打印',
            disabled: !admin || !selCount || busy,
            title: admin ? '审核通过所选单据，然后一次批量打印这些正式单据' : '仅管理员可审核过账',
            onclick: () => { batchApprove(true); },
          })));
      area.appendChild(bar);

      const table = el('table', { class: 'au-table au-pending-table' },
        el('thead', null, el('tr', null,
          el('th', { class: 'au-cb-col', text: '' }), el('th', { text: '客户名称 / 日期' }), el('th', { text: '日期' }), el('th', { text: '客户 / 供应商 · 仓库' }),
          el('th', { class: 'num', text: '行数' }), el('th', { class: 'num', text: '金额' }), el('th', { text: '制单人' }))),
        el('tbody', null, shown.map((d) => {
          const k = kindMeta(d.kind);
          const total = k.money ? host.formatMoney(draftTotalCents(d)) : '—';
          const selected = d.id === st.selectedId;
          const checked = st.pendingSelected.has(d.id);
          return el('tr', {
            class: 'au-row' + (selected ? ' is-selected' : '') + (d.status === 'posting' ? ' is-posting' : ''),
            tabindex: '0', role: 'button', 'aria-pressed': String(selected),
            onclick: (ev) => {
              if (ev.target.closest('.au-cb-col')) return;
              st.selectedId = d.id; render();
            },
            onkeydown: (ev) => {
              if (ev.target.closest('.au-cb-col')) return;
              if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); st.selectedId = d.id; render(); }
            },
          },
            el('td', { class: 'au-cb-col' },
              el('input', {
                type: 'checkbox', checked, disabled: d.status === 'posting', 'aria-label': '选择待审核单据 ' + k.label + ' ' + timeText(d.created_at),
                onclick: (ev) => ev.stopPropagation(),
                onchange: (ev) => {
                  if (ev.target.checked) st.pendingSelected.add(d.id); else st.pendingSelected.delete(d.id);
                  render();
                },
              })),
            el('td', null, kindBadge(d.kind), el('span', { class: 'au-kind-text', text: draftWho(d) + ' · ' + localDay(d.created_at), title: k.label })),
            el('td', { class: 'au-time', text: timeText(d.created_at) }),
            el('td', { class: 'au-ellipsis', text: draftWho(d), title: draftWho(d) }),
            el('td', { class: 'num', text: String((d.lines || []).length) }),
            el('td', { class: 'num au-amount', text: total }),
            el('td', { text: d.maker || '—' }));
        })));
      area.appendChild(el('div', { class: 'au-table-wrap' }, table));
    };

    const datePicker = buildDateRangePicker({
      from: st.pendingDateFrom, to: st.pendingDateTo,
      onChange: (f, t) => { st.pendingDateFrom = f; st.pendingDateTo = t; st.pendingSelected.clear(); paintPending(); },
    });
    qInp.addEventListener('input', () => { st.pendingQuery = qInp.value; st.pendingSelected.clear(); paintPending(); });
    const clearBtn = el('button', {
      type: 'button', class: 'btn btn-ghost btn-sm', text: '清空筛选',
      onclick: () => {
        st.pendingQuery = ''; st.pendingDateFrom = ''; st.pendingDateTo = '';
        qInp.value = ''; datePicker.setValue('', '');
        st.pendingSelected.clear(); paintPending();
      },
    });
    listCard.appendChild(el('div', { class: 'au-docs-toolbar au-query-bar' },
      el('div', { class: 'au-docs-filters' },
        qInp, datePicker.el, clearBtn),
      el('div', { class: 'au-docs-tools' }, countEl)));
    listCard.appendChild(area);
    paintPending();
    return listCard;
  }

  function buildDraftDetail() {
    const d = selectedDraft();
    const card = el('section', { class: 'panel au-detail-card', 'aria-label': '审核详情' });
    if (!d) {
      card.appendChild(el('div', { class: 'au-empty' },
        el('strong', { text: '请选择一张待审核单据' }),
        el('span', { text: '在左侧列表点一张单据，这里会显示客户、商品明细和合计，管理员可在这里审核通过或审核通过并打印。' })));
      return card;
    }
    const k = kindMeta(d.kind);
    const admin = isAdmin();
    const busy = st.postingId === d.id;
    card.appendChild(el('div', { class: 'panel-head' },
      el('div', { class: 'au-detail-title' },
        el('h3', null, kindBadge(d.kind), el('span', { text: k.label })),
        el('p', { class: 'panel-sub', text: '日期 ' + timeText(d.created_at) + ' · 制单人 ' + (d.maker || '—') }))));

    const meta = el('dl', { class: 'au-meta' });
    const row = (label, value) => {
      if (value === undefined || value === null || value === '') return;
      meta.append(el('dt', { text: label }), el('dd', { text: String(value) }));
    };
    if (d.kind === 'transfer' || d.kind === 'stocktake') row('仓库', st.whNames[d.warehouse_id] || d.warehouse_id || '—');
    else row(d.kind === 'purchase' || d.kind === 'purchase_return' ? '供应商' : '客户', partnerNameOf(d) || '散客 / 无往来方');
    row('备注', d.note || '');
    if (d.ref_document_id) {
      const orig = (host.getState().documents || []).find((x) => x.id === d.ref_document_id);
      row('退货原单', orig ? (kindMeta(orig.kind).label + '（' + timeText(orig.created_at) + '）') : '原单');
    }
    card.appendChild(meta);

    // 明细表
    const lines = Array.isArray(d.lines) ? d.lines : [];
    const cols = [];
    if (d.kind === 'stocktake') cols.push(['商品', 'prod'], ['库位', 'loc'], ['实盘数', 'qty', 'num'], ['差异原因', 'reason']);
    else if (d.kind === 'transfer') cols.push(['商品', 'prod'], ['单位', 'unit'], ['数量', 'qty', 'num'], ['调出库位', 'from'], ['调入库位', 'to']);
    else if (d.kind === 'sale_return' || d.kind === 'purchase_return') cols.push(['商品', 'prod'], ['退货数量', 'qty', 'num'], ['单价', 'price', 'num'], ['小计', 'sub', 'num'], ['原单行', 'ref']);
    else cols.push(['商品', 'prod'], ['单位', 'unit'], ['数量', 'qty', 'num'], ['单价', 'price', 'num'], ['小计', 'sub', 'num']);

    const thead = el('tr', null, cols.map(([label, , cls]) => el('th', { class: cls || '', text: label })));
    const tbody = el('tbody', null, lines.map((ln) => el('tr', null, cols.map(([, key, cls]) => {
      switch (key) {
        case 'prod': {
          const nm = productName(ln.sku, ln.name) || ln.sku || '—';
          return el('td', null, el('div', { class: 'au-prod-name', text: nm }), el('div', { class: 'au-prod-sku', text: ln.sku || '' }));
        }
        case 'unit': return el('td', { text: lineUnit(ln, ln.sku) || '—' });
        case 'loc': return el('td', { class: 'au-mono', text: ln.location_id || '默认库位' });
        case 'qty': return el('td', { class: 'num', text: String(lineQty(ln, d.kind)) });
        case 'price': return el('td', { class: 'num', text: linePriceText(ln) });
        case 'sub': return el('td', { class: 'num au-amount', text: lineSubtotal(ln) });
        case 'reason': return el('td', { text: ln.reason || '—' });
        case 'from': return el('td', { class: 'au-mono', text: (ln.from_warehouse_id ? (st.whNames[ln.from_warehouse_id] || ln.from_warehouse_id) + ' / ' : '') + (ln.from_location_id || '默认库位') });
        case 'to': return el('td', { class: 'au-mono', text: (ln.to_warehouse_id ? (st.whNames[ln.to_warehouse_id] || ln.to_warehouse_id) + ' / ' : '') + (ln.to_location_id || '默认库位') });
        case 'ref': return el('td', { text: ln.ref_line_no != null ? '第 ' + ln.ref_line_no + ' 行' : '—' });
        default: return el('td', { text: '—' });
      }
    }))));
    card.appendChild(el('div', { class: 'au-table-wrap' },
      el('table', { class: 'au-table au-lines-table' }, el('thead', null, thead), tbody)));

    const totalCents = draftTotalCents(d);
    const footInfo = el('div', { class: 'au-detail-total' },
      el('span', { text: `共 ${lines.length} 行` }),
      kindMeta(d.kind).money ? [el('span', { text: '合计' }), el('strong', { text: host.formatMoney(totalCents) })] : null);
    card.appendChild(footInfo);

    if (d.status === 'posting') {
      card.appendChild(el('div', { class: 'au-hint warn', text: '这张单据正在过账中，请稍候点右上角「刷新」查看结果。' }));
    } else if (!admin) {
      card.appendChild(el('div', { class: 'au-hint', text: '仅管理员可以审核过账。你可以在「正式单据」里查看和打印已审核通过的单据。' }));
    }
    const actions = el('div', { class: 'au-detail-actions' },
      el('button', {
        type: 'button', class: 'btn btn-secondary', text: busy ? '正在审核…' : '审核通过',
        disabled: !admin || busy || d.status === 'posting',
        title: admin ? '审核通过并写入库存与正式单据（不立即打印）' : '仅管理员可审核过账',
        onclick: () => { approveDraft(d, false); },
      }),
      el('button', {
        type: 'button', class: 'btn btn-primary', text: busy ? '正在审核…' : '审核通过并打印',
        disabled: !admin || busy || d.status === 'posting',
        title: admin ? '审核通过，然后立即打开打印预览' : '仅管理员可审核过账',
        onclick: () => { approveDraft(d, true); },
      }));
    card.appendChild(actions);
    return card;
  }

  function buildPendingTab() {
    return el('div', { class: 'au-grid' }, buildDraftList(), buildDraftDetail());
  }

  // ---------------- 渲染：正式单据统一打印 ----------------
  function filteredDocs() {
    const docs = (host.getState().documents || []).slice();
    const q = st.docQuery.trim().toLowerCase();
    const kind = st.docKind;
    return docs.filter((d) => {
      if (kind && d.kind !== kind) return false;
      if (!inDateRange(d.created_at, st.docDateFrom, st.docDateTo)) return false;
      if (!q) return true;
      const hay = [kindMeta(d.kind).label, partnerNameOf(d), d.note, d.warehouse_name, d.warehouse_id,
        ...(d.lines || []).map((ln) => (ln.sku || '') + ' ' + (ln.name || ''))].join(' ').toLowerCase();
      return hay.includes(q);
    });
  }

  function buildDocsTab() {
    const card = el('section', { class: 'panel au-docs-card', 'aria-label': '正式单据统一打印' });
    const allDocs = host.getState().documents || [];
    const search = el('input', {
      class: 'input au-search', type: 'search', value: st.docQuery, placeholder: '搜索客户 / 商品 / 备注…', 'aria-label': '搜索正式单据',
    });
    const kindSel = el('select', { class: 'select au-kind-filter', 'aria-label': '单据类型筛选' },
      opt('', '全部类型'),
      ...Object.keys(KIND_META).map((k) => opt(k, KIND_META[k].label)));
    kindSel.value = st.docKind;
    const datePicker = buildDateRangePicker({
      from: st.docDateFrom, to: st.docDateTo,
      onChange: (f, t) => { st.docDateFrom = f; st.docDateTo = t; st.docsSelected.clear(); paintDocs(); },
    });
    const clearFilterBtn = el('button', {
      type: 'button', class: 'btn btn-ghost btn-sm', text: '清空筛选',
      onclick: () => {
        st.docQuery = ''; st.docKind = ''; st.docDateFrom = ''; st.docDateTo = '';
        search.value = ''; kindSel.value = ''; datePicker.setValue('', '');
        paintDocs();
      },
    });
    const countEl = el('span', { class: 'au-docs-count' });
    const bodyWrap = el('div', { class: 'au-docs-body' });
    const printBtn = el('button', { type: 'button', class: 'btn btn-primary au-batch-print', disabled: true, onclick: () => { openPrintFor(Array.from(st.docsSelected), { directPrint: true }); } });
    const clearBtn = el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '清空选择', onclick: () => { st.docsSelected.clear(); paintDocs(); } });
    const selectAllBtn = el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '全选当前', onclick: () => {
      for (const d of filteredDocs()) st.docsSelected.add(d.id);
      paintDocs();
    } });
    const refreshBtn = el('button', { type: 'button', class: 'btn btn-secondary btn-sm au-refresh-btn', text: st.refreshing ? '刷新中…' : '刷新', disabled: st.refreshing, onclick: () => { refreshAll(false); } });

    function paintDocs() {
      const list = filteredDocs();
      // 清理已不存在的选中项
      const aliveIds = new Set(allDocs.map((d) => d.id));
      for (const id of Array.from(st.docsSelected)) if (!aliveIds.has(id)) st.docsSelected.delete(id);
      countEl.textContent = `共 ${allDocs.length} 张正式单据 · 当前显示 ${list.length} 张`;
      printBtn.textContent = st.docsSelected.size ? `批量打印 (${st.docsSelected.size})` : '批量打印';
      printBtn.disabled = !st.docsSelected.size;
      clearBtn.disabled = !st.docsSelected.size;
      bodyWrap.replaceChildren();
      if (!allDocs.length) {
        bodyWrap.appendChild(el('div', { class: 'au-empty' },
          el('strong', { text: '还没有正式单据' }),
          el('span', { text: '管理员在「待审核」里审核通过后，正式单据会出现在这里，可统一筛选、批量打印。' })));
        return;
      }
      if (!list.length) {
        bodyWrap.appendChild(el('div', { class: 'au-empty' }, el('strong', { text: '没有匹配的正式单据' }), el('span', { text: '换个关键词、类型或日期范围试试，或点「清空筛选」。' })));
        return;
      }
      const headCb = el('input', {
        type: 'checkbox', 'aria-label': '全选当前筛选结果',
        checked: list.length > 0 && list.every((d) => st.docsSelected.has(d.id)),
        onchange: (ev) => {
          if (ev.target.checked) for (const d of list) st.docsSelected.add(d.id);
          else for (const d of list) st.docsSelected.delete(d.id);
          paintDocs();
        },
      });
      const table = el('table', { class: 'au-table au-docs-table' },
        el('thead', null, el('tr', null,
          el('th', { class: 'au-cb-col' }, headCb),
          el('th', { text: '客户名称 / 日期' }), el('th', { text: '日期' }), el('th', { text: '客户 / 供应商 · 仓库' }),
          el('th', { class: 'num', text: '明细' }), el('th', { class: 'num', text: '金额' }),
          el('th', { class: 'au-ops-col', text: '操作' }))),
        el('tbody', null, list.slice(0, 300).map((d) => {
          const k = kindMeta(d.kind);
          const checked = st.docsSelected.has(d.id);
          const cb = el('input', {
            type: 'checkbox', checked, 'aria-label': '选择单据 ' + k.label + ' ' + timeText(d.created_at),
            onchange: (ev) => {
              if (ev.target.checked) st.docsSelected.add(d.id); else st.docsSelected.delete(d.id);
              paintDocs();
            },
          });
          return el('tr', { class: checked ? 'is-selected' : '' },
            el('td', { class: 'au-cb-col' }, cb),
            el('td', null, kindBadge(d.kind), el('span', { class: 'au-kind-text', text: docWho(d) + ' · ' + localDay(d.created_at), title: k.label })),
            el('td', { class: 'au-time', text: timeText(d.created_at) }),
            el('td', { class: 'au-ellipsis', text: docWho(d), title: docWho(d) }),
            el('td', { class: 'num', text: String((d.lines || []).length) + ' 行' }),
            el('td', { class: 'num au-amount', text: k.money ? host.formatMoney(d.total_cents || 0) : '—' }),
            el('td', { class: 'au-ops-col' },
              el('div', { class: 'au-row-ops' },
                el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '详情', onclick: () => { if (typeof host.openDocument === 'function') host.openDocument(d.id); } }),
                el('button', { type: 'button', class: 'btn btn-accent-soft btn-xs', text: '打印', title: '打印这张正式单据', onclick: () => { openPrintFor([d.id]); } }))));
        })));
      bodyWrap.appendChild(el('div', { class: 'au-table-wrap' }, table));
      if (list.length > 300) bodyWrap.appendChild(el('p', { class: 'au-hint', text: '只显示最近 300 张，可用搜索或类型筛选缩小范围。' }));
    }

    search.addEventListener('input', () => { st.docQuery = search.value; paintDocs(); });
    kindSel.addEventListener('change', () => { st.docKind = kindSel.value; paintDocs(); });

    card.appendChild(el('div', { class: 'au-docs-toolbar' },
      el('div', { class: 'au-docs-filters' },
        search, kindSel, datePicker.el, clearFilterBtn, selectAllBtn, clearBtn),
      el('div', { class: 'au-docs-tools' }, countEl, refreshBtn)));
    card.appendChild(bodyWrap);
    card.appendChild(el('div', { class: 'au-docs-footer' }, printBtn,
      el('span', { class: 'au-docs-tip', text: '勾选多张正式单据后可统一批量打印；单张也可直接点右侧「打印」。' })));
    paintDocs();
    return card;
  }

  // ---------------- 整体渲染 ----------------
  function render() {
    if (!rootEl) return;
    const prevScroll = window.scrollY;
    rootEl.replaceChildren();
    rootEl.classList.add('au-page');

    const pendingN = st.drafts.length;
    const docsN = (host.getState().documents || []).length;
    rootEl.appendChild(el('div', { class: 'page-head au-head' },
      el('div', { class: 'page-title-wrap' },
        el('h1', { class: 'page-title', text: '审核' }),
        el('p', { class: 'page-desc', text: '管理员在这里审核开单页保存待审核的单据；审核通过后成为正式单据，可在本页统一批量打印，也可审核通过时立即打印。' })),
      el('div', { class: 'page-actions' },
        isAdmin() ? el('span', { class: 'au-role-tag', text: '管理员 · 可审核' }) : el('span', { class: 'au-role-tag is-readonly', text: '只读 · 仅管理员可审核' }),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: st.refreshing ? '刷新中…' : '刷新', disabled: st.refreshing, onclick: () => { refreshAll(false); } }))));

    const tabs = el('div', { class: 'segmented au-tabs', role: 'tablist', 'aria-label': '审核视图' },
      el('button', {
        type: 'button', role: 'tab', 'aria-selected': String(st.tab === 'pending'),
        class: 'au-tab' + (st.tab === 'pending' ? ' is-active' : ''),
        onclick: () => { st.tab = 'pending'; if (!st.selectedId && st.drafts.length) st.selectedId = st.drafts[0].id; render(); },
      }, '待审核 ', el('span', { class: 'au-tab-count', text: String(pendingN) })),
      el('button', {
        type: 'button', role: 'tab', 'aria-selected': String(st.tab === 'docs'),
        class: 'au-tab' + (st.tab === 'docs' ? ' is-active' : ''),
        onclick: () => { st.tab = 'docs'; render(); },
      }, '正式单据 ', el('span', { class: 'au-tab-count', text: String(docsN) })));
    rootEl.appendChild(tabs);

    if (st.error) rootEl.appendChild(el('div', { class: 'banner err au-banner', text: st.error }));
    if (st.banner) rootEl.appendChild(el('div', { class: 'banner ok au-banner', text: st.banner }));

    rootEl.appendChild(st.tab === 'pending' ? buildPendingTab() : buildDocsTab());
    try { window.scrollTo(0, prevScroll); } catch (_) { /* ignore */ }
  }

  function setActiveObserver(root) {
    if (viewObserver) { viewObserver.disconnect(); viewObserver = null; }
    wasActive = !root.hidden && root.classList.contains('is-active');
    viewObserver = new MutationObserver(() => {
      const active = !root.hidden && root.classList.contains('is-active');
      if (active && !wasActive) {
        // 从别的页面切回审核：把开单页刚保存 / 别处新过账的数据拉最新
        refreshAll(true);
      }
      wasActive = active;
    });
    viewObserver.observe(root, { attributes: true, attributeFilter: ['hidden', 'class'] });
  }

  host.addView({
    id: 'audit',
    title: '单据审核',
    icon: 'shield',
    canLeave: () => true,
    mount: (root, params) => {
      rootEl = root;
      root.classList.add('au-page');
      if (params && params.tab === 'docs') st.tab = 'docs';
      else if (params && params.tab === 'pending') st.tab = 'pending';
      render();
      refreshAll(true);
      setActiveObserver(root);
      return () => {
        if (viewObserver) { viewObserver.disconnect(); viewObserver = null; }
        if (rootEl === root) rootEl = null;
      };
    },
  });
}
