/* 大橘进销存 — 开单工作台
 * 开单只做填写并保存（存 doc_drafts，绝不动库存）；管理员在「审核」页审核通过时由服务端在同一事务内写入正式单据与库存流水。
 * 页面结构：多单据标签栏（含新建按钮）→ 一张开单卡片（顶部单据抬头/往来方选择 + 商品明细）→ 吸底操作栏（含合计与备注）。保存后由「审核」页审核过账、统一打印。
 */

const KIND_META = {
  sale: { label: '销售出库单', short: '销售出库', tabBadge: '销', partnerLabel: '客户', price: true, hasPartner: true },
  purchase: { label: '采购入库单', short: '采购入库', tabBadge: '采', partnerLabel: '供应商', price: true, hasPartner: true },
  transfer: { label: '库存调拨单', short: '调拨', tabBadge: '调', price: false, hasPartner: false, requires: 'warehouse' },
  stocktake: { label: '库存盘点单', short: '盘点', tabBadge: '盘', price: false, hasPartner: false, requires: 'warehouse' },
  sale_return: { label: '销售退货单', short: '销售退货', tabBadge: '销退', partnerLabel: '客户', price: true, hasPartner: true, isReturn: true, refKind: 'sale', requires: 'warehouse' },
  purchase_return: { label: '采购退货单', short: '采购退货', tabBadge: '采退', partnerLabel: '供应商', price: true, hasPartner: true, isReturn: true, refKind: 'purchase', requires: 'warehouse' },
};

const LAST_WAREHOUSE_KEY = 'daju.dw.lastWarehouse';
const PRICE_SOURCE_LABELS = {
  standard: '标准售价', group: '客户组价', customer: '客户专价',
  discount: '折扣价', special: '特批价', manual: '手工价',
};
let rowSeq = 0;
let closeLivePicker = null;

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

function icon(name) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', 'icon icon-14');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '#i-' + name);
  svg.appendChild(use);
  return svg;
}

function byId(id) {
  return document.getElementById(id);
}

function yuanToCents(str) {
  const t = String(str ?? '').trim();
  if (!t) return null;
  if (!/^\d+(\.\d{1,2})?$/.test(t)) return NaN;
  return Math.round(Number(t) * 100);
}

function localDateStr(iso) {
  try {
    const d = new Date(iso);
    return d.toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
  } catch (e) { return String(iso || ''); }
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('docs.register 需要有效的 host');
  if (register._done) return;
  register._done = true;

  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = new URL('./docs.css', import.meta.url).href;
  document.head.appendChild(link);

  const cache = { warehouses: null, partners: null, locationsByWh: new Map(), docNoTouched: false };

  // 工作台内提示去重：连续成功操作 2.5s 内只弹一条 toast（结果仍在上方 banner 中），相同错误 1.5s 内不重复弹
  let lastOkToastAt = 0;
  let lastErrToast = { msg: '', at: 0 };
  function notify(message, isError = false) {
    if (!host || typeof host.toast !== 'function') return;
    const msg = String(message || '');
    const now = Date.now();
    if (isError) {
      if (lastErrToast.msg === msg && now - lastErrToast.at < 1500) return;
      lastErrToast = { msg, at: now };
    } else {
      if (now - lastOkToastAt < 2500) return;
      lastOkToastAt = now;
    }
    host.toast(msg, !!isError);
  }

  // 制单人自动写入：取当前登录账号的姓名（单机版登录后才有页面，未登录时不会进到这里）
  function operatorName() {
    const st = (host && typeof host.getState === 'function' ? host.getState() : null) || {};
    const user = st.user || window.dajuCurrentUser || null;
    const name = user && String(user.display_name || '').trim();
    return name || '本机操作员';
  }

  // 「有未保存内容」= 当前内容与最近一次保存/载入后的快照不一致；空白行的默认值（数量 1、默认库位）不算填写
  function fingerprint(s) {
    return JSON.stringify([
      s.docNo, s.maker, s.partnerId, s.partner, s.warehouseId, s.toWarehouseId, s.refDocumentId, s.note,
      s.rows.map((r) => [r.sku, r.unit, r.qty, r.priceMode === 'auto' ? '' : r.price, r.priceMode, r.locId, r.fromLoc, r.toLoc, r.counted, r.reason]),
    ]);
  }

  function markClean(s) {
    s.baseline = fingerprint(s);
  }

  // 只有明细行真的填了商品（或盘点填了实盘数/原因）才视为值得确认的「未保存内容」；
  // 只填了客户名或备注还没选商品时，切走由内存保留/找回机制兜底，不打断用户操作。
  function hasMeaningfulRows(s) {
    return (s.rows || []).some((r) => (r.sku && String(r.sku).trim()) || (r.counted !== '' && r.counted != null && String(r.counted).trim() !== '') || (r.reason && String(r.reason).trim()));
  }

  function isDirtyState(s) {
    if (!s || s.status !== 'draft' || s.saving) return false;
    return s.baseline !== fingerprint(s) && hasMeaningfulRows(s);
  }

  function isDirty() {
    return isDirtyState(current);
  }

  let current = null;
  // 开单页同时打开的多张单据标签（含正在查看的那张 current）
  let openDocs = [];
  let docSeq = 0;
  let docMenuCleanup = null;
  function closeDocMenu() {
    if (!docMenuCleanup) return;
    const cleanup = docMenuCleanup;
    docMenuCleanup = null;
    cleanup();
  }
  // 挂在 body 上的商品候选下拉的收尾函数；整页重渲染或离开页面时调用
  let liveDropCleanup = null;
  function closeLiveDrop() {
    if (!liveDropCleanup) return;
    const cleanup = liveDropCleanup;
    liveDropCleanup = null;
    cleanup();
  }

  let activeChoiceModalClose = null;

  host.addView({
    id: 'doc-workspace',
    title: '开单',
    icon: 'doc',
    canLeave: () => {
      // 多标签后，带参数进入开单页总是「新开一个标签」，不会覆盖已打开的单据，因此不需要离开确认
      return true;
    },
    mount: (root, params) => {
      return mountWorkspace(root, params || {});
    },
  });

  // 审核页审核通过后，同步更新开单页里还开着的同 id 草稿标签（避免仍显示草稿状态）
  window.addEventListener('daju:audit-posted', (ev) => {
    const detail = (ev && ev.detail) || {};
    const draftId = detail.draftId;
    const doc = detail.doc || {};
    if (!draftId) return;
    let touched = false;
    for (const s of openDocs) {
      if (s.id === draftId && s.status === 'draft') {
        s.status = 'posted';
        s.docNo = doc.id || s.docNo;
        s.postedDoc = { id: doc.id || s.docNo };
        s.banner = '审核通过！正式单号：' + (doc.id || s.docNo || '') + '，库存与流水已更新。';
        s.error = '';
        touched = true;
      }
    }
    if (touched && current && current.root) renderAll(current.root);
  });

  // 应用内样式确认框：替代浏览器原生 window.confirm，支持「先保存待审核再继续」
  function showUnsavedChoiceModal(s, opts) {
    if (typeof activeChoiceModalClose === 'function') activeChoiceModalClose();
    const prevFocus = document.activeElement;
    const canSaveDraft = (() => { try { buildDraftPayload(s); return s.status === 'draft' && !s.saving; } catch (_) { return false; } })();
    const summaryBits = [];
    if (s.partner) summaryBits.push('往来方：' + s.partner);
    const skuCount = s.rows.filter((r) => r.sku).length;
    if (skuCount) summaryBits.push('已填商品 ' + skuCount + ' 行');

    const back = el('div', { class: 'dw-confirm-backdrop', role: 'presentation' });
    const close = () => {
      if (!back.isConnected) return;
      document.removeEventListener('keydown', onKey, true);
      back.remove();
      if (activeChoiceModalClose === close) activeChoiceModalClose = null;
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === 'function') {
        try { prevFocus.focus(); } catch (_) { /* ignore */ }
      }
    };
    const runProceed = async () => { close(); if (opts.onProceed) await opts.onProceed(); };

    const foot = el('div', { class: 'dw-confirm-foot' });
    foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '继续填写', onclick: close }));
    foot.appendChild(el('button', {
      type: 'button', class: 'btn btn-ghost dw-confirm-discard', text: opts.discardLabel || '放弃未保存内容',
      onclick: () => { runProceed().catch((e) => notify(e.message || String(e), true)); },
    }));
    if (canSaveDraft) {
      const saveBtn = el('button', {
        type: 'button', class: 'btn btn-primary', text: opts.saveLabel || '保存待审核后继续', disabled: s.saving,
        onclick: async () => {
          if (s.saving) return;
          saveBtn.disabled = true;
          saveBtn.textContent = '正在暂存…';
          try {
            const d = await saveOnly(s, s.root || s.rootEl, true);
            if (!d) { close(); return; }
            await runProceed();
          } catch (e) {
            notify('保存失败：' + (e.message || String(e)), true);
            close();
          }
        },
      });
      foot.appendChild(saveBtn);
    }

    const box = el('div', { class: 'modal dw-confirm-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': opts.title || '当前单据还没保存' },
      el('div', { class: 'dw-confirm-body' },
        el('div', { class: 'dw-confirm-title', text: opts.title || '当前单据还没保存' }),
        el('p', { class: 'dw-confirm-text', text: opts.actionText || '' }),
        summaryBits.length ? el('p', { class: 'dw-confirm-sub', text: '当前内容：' + summaryBits.join(' · ') + '（' + s.meta.label + '）' }) : null,
        canSaveDraft ? el('p', { class: 'dw-confirm-hint', text: '可先保存待审核（不动库存），管理员稍后在「审核」页审核过账。' }) : null),
      foot);
    back.appendChild(box);
    function onKey(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); }
      if (ev.key === 'Enter' && ev.target.tagName === 'BUTTON') return;
    }
    back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
    document.body.appendChild(back);
    document.addEventListener('keydown', onKey, true);
    activeChoiceModalClose = close;
    setTimeout(() => { const primary = foot.querySelector('.btn-primary') || foot.querySelector('.btn-secondary'); if (primary) primary.focus(); }, 0);
  }

  function lastWarehouseId() {
    try { return localStorage.getItem(LAST_WAREHOUSE_KEY) || ''; } catch (e) { return ''; }
  }

  function rememberWarehouse(whId) {
    if (!whId) return;
    try { if (localStorage.getItem(LAST_WAREHOUSE_KEY) !== whId) localStorage.setItem(LAST_WAREHOUSE_KEY, whId); } catch (e) { /* ignore */ }
  }

  // 仓库默认用上次使用的那个；是否仍可用由 initAsync 拉取最新仓库列表后校验，失效再回落到默认仓库
  function defaultWarehouseId() {
    const last = lastWarehouseId();
    if (last) return last;
    const hstate = host.getState();
    const list = hstate.warehousesCache || cache.warehouses || [];
    if (list.length) {
      const d = list.find((w) => w.id === 'WH-DEFAULT') || list[0];
      if (d) return d.id;
    }
    return 'WH-DEFAULT';
  }

  function hasModule(name) {
    const mods = host.getState().modules;
    return Array.isArray(mods) && mods.includes(name);
  }

  async function loadWarehouses() {
    try {
      const res = await host.action('list_warehouses', { active: true });
      cache.warehouses = res.data.items || [];
    } catch (e) {
      cache.warehouses = [];
    }
  }

  async function loadLocations(whId) {
    if (!whId) return [];
    if (cache.locationsByWh.has(whId)) return cache.locationsByWh.get(whId);
    try {
      const res = await host.action('list_locations', { warehouse_id: whId });
      const list = (res.data.items || []).filter((l) => l.active !== false && l.active !== 0 && (l.object_type === 'bin' || l.object_type === 'staging'));
      cache.locationsByWh.set(whId, list);
      return list;
    } catch (e) {
      return [];
    }
  }

  // 从仓库的某个库位点「入库 / 出库」进来时只带 location_id，需要先查出它属于哪个仓库
  async function findLocationWarehouse(locId) {
    for (const w of cache.warehouses || []) {
      const list = await loadLocations(w.id);
      if (list.some((l) => l.id === locId)) return w.id;
    }
    return '';
  }

  async function loadPartners(kind) {
    const key = kind === 'purchase' ? 'supplier' : 'customer';
    try {
      // 每次都拉最新档案：在「资料 › 往来单位」新增客户后回到开单页，下拉里立刻能看到
      const res = await host.action('list_partners', { kind: key, active: true });
      cache.partners = cache.partners || {};
      cache.partners[key] = res.data.items || [];
      return cache.partners[key];
    } catch (e) {
      return (cache.partners && cache.partners[key]) || [];
    }
  }

  function newRow() {
    return {
      rid: ++rowSeq,
      sku: '', name: '', unit: '', unitFactor: 1, baseUnit: '',
      qty: '1', price: '', priceMode: 'manual', quoteRef: '', autoPrice: false,
      quoteSeq: 0, quoteLoading: false, quoteError: '', quoteCode: '', priceSource: '',
      locId: '', stockQty: null, stockRev: null,
      units: [], unitLoading: false,
      fromWh: '', fromLoc: '', toWh: '', toLoc: '',
      refLineNo: null, maxReturn: null, counted: '', reason: '',
    };
  }

  // 销售 / 采购开单行显示密度：正在编辑的那一行展开全部控件，其余行收成一行摘要（数据仍在，不隐藏不折叠）
  function isTradeKind(s) {
    return !!s && (s.kind === 'sale' || s.kind === 'purchase');
  }

  function ensureActiveRow(s) {
    if (!isTradeKind(s)) return;
    if (s.rows.some((r) => r.rid === s.activeRowRid)) return;
    s.activeRowRid = s.rows.length ? s.rows[s.rows.length - 1].rid : null;
  }

  function syncCompactRows(s) {
    const root = s && s.root;
    if (!root || !isTradeKind(s)) return;
    for (const tr of root.querySelectorAll('.dw-table tbody tr[data-row-id]')) {
      const rid = Number(tr.getAttribute('data-row-id'));
      const compact = !(s.status === 'draft' && rid === s.activeRowRid);
      tr.classList.toggle('is-compact', compact);
      tr.classList.toggle('is-clickable', compact && s.status === 'draft' && !s.saving);
      if (compact && s.status === 'draft' && !s.saving) tr.title = '点击这一行继续编辑';
      else tr.removeAttribute('title');
    }
  }

  function activateRow(s, rid) {
    if (!s || s.status !== 'draft' || s.activeRowRid === rid) return;
    s.activeRowRid = rid;
    syncCompactRows(s);
  }

  // 预填明细：单个商品（sku / quantity / price）或多行（lines，用于「再开一单」）
  function buildPrefillRows(prefill, autoPrice) {
    const mk = (ln) => Object.assign(newRow(), {
      sku: ln.sku || '', unit: ln.unit || '',
      qty: ln.quantity != null && ln.quantity !== '' ? String(ln.quantity) : '1',
      price: autoPrice || ln.price == null ? '' : String(ln.price),
      priceMode: autoPrice ? 'auto' : 'manual', autoPrice,
      locId: ln.location_id || prefill.location_id || '',
    });
    if (Array.isArray(prefill.lines) && prefill.lines.length) return prefill.lines.map(mk);
    return [mk({ sku: prefill.sku, unit: prefill.unit, quantity: prefill.quantity, price: prefill.price })];
  }

  // 预填里的仓库/库位（含多行 lines 的 warehouse_id / location_id）一律优先保留，不静默回默认仓库
  function prefillWarehouseHint(prefill) {
    const lines = Array.isArray(prefill.lines) ? prefill.lines : [];
    const lineWh = (lines.find((l) => l && l.warehouse_id) || {}).warehouse_id || '';
    const lineLoc = (lines.find((l) => l && l.location_id) || {}).location_id || '';
    const origWh = prefill.original && prefill.original.warehouse_id ? prefill.original.warehouse_id : '';
    return {
      warehouseId: prefill.warehouse_id || lineWh || '',
      locationId: prefill.location_id || lineLoc || '',
      origWarehouseId: origWh,
    };
  }

  function makeState(kind, prefill = {}) {
    const operator = operatorName();
    const autoPrice = !!(prefill.autoPrice || prefill.auto_price);
    const whHint = prefillWarehouseHint(prefill);
    const pinnedWh = whHint.warehouseId || whHint.origWarehouseId || '';
    // 带了库位却没带仓库时先留空，等查到库位所属仓库再定
    const warehouseId = pinnedWh || (whHint.locationId ? '' : defaultWarehouseId());
    const s = {
      uid: ++docSeq,
      kind, meta: KIND_META[kind] || KIND_META.sale,
      id: null, status: 'draft', revision: null,
      docNo: prefill.docNo || '',
      maker: prefill.maker || operator,
      reviewer: prefill.reviewer || '',
      partnerId: prefill.partner_id || '',
      partner: prefill.partner || '',
      warehouseId,
      warehousePinned: !!(pinnedWh || whHint.locationId),
      toWarehouseId: prefill.to_warehouse_id || '',
      refDocumentId: prefill.ref_document_id || (prefill.original && prefill.original.id) || '',
      note: prefill.note || '',
      rows: buildPrefillRows(prefill, autoPrice),
      activeRowRid: null,
      postedDoc: prefill.postedDoc || null,
      saving: false, error: '', banner: '', stockConflict: null,
      savingRequestId: host.uuid(), postRequestId: host.uuid(),
      origDoc: prefill.original || null, returnedMap: new Map(),
      root: null,
    };
    s.activeRowRid = s.rows.length ? s.rows[s.rows.length - 1].rid : null;
    markClean(s);
    return s;
  }

  let unsavedStash = null;

  function snapshotDraftState(s) {
    const cleanRows = s.rows
      .filter((r) => r.sku || (r.counted !== '' && r.counted != null) || r.reason)
      .map((r) => JSON.parse(JSON.stringify(Object.assign({}, r, { units: [] }))));
    return {
      kind: s.kind, partnerId: s.partnerId, partner: s.partner, warehouseId: s.warehouseId,
      toWarehouseId: s.toWarehouseId, refDocumentId: s.refDocumentId, note: s.note, docNo: s.docNo,
      rows: cleanRows.length ? cleanRows : JSON.parse(JSON.stringify(s.rows.map((r) => Object.assign({}, r, { units: [] })))),
      label: s.meta.label, partnerText: s.partner || '', savedAt: Date.now(),
    };
  }

  async function restoreStashedDraft(s, snap) {
    Object.assign(s, {
      kind: snap.kind, meta: KIND_META[snap.kind] || KIND_META.sale,
      partnerId: snap.partnerId, partner: snap.partner, warehouseId: snap.warehouseId,
      toWarehouseId: snap.toWarehouseId, refDocumentId: snap.refDocumentId, note: snap.note,
      docNo: snap.docNo || '', rows: snap.rows.map((r) => Object.assign({}, r, { units: [] })),
      stashNotice: null, banner: '', error: '',
    });
    s.activeRowRid = s.rows.length ? s.rows[s.rows.length - 1].rid : null;
    await ensureRowUnitsAndLocs(s);
    s.baseline = s.baseline || '';
    if (s.root) renderAll(s.root);
    unsavedStash = null;
    notify('已恢复上一份未保存的填写内容，点「保存待审核」即可保存');
  }

  function buildStashBanner(s) {
    if (!s.stashNotice) return null;
    const st = s.stashNotice;
    return el('div', { class: 'dw-stash-banner' },
      el('span', { text: '上一份未保存的' + (st.label || '单据') + '已自动帮你留住' + (st.partnerText ? '（' + st.partnerText + '）' : '') + '，需要的话可以直接找回。' }),
      el('div', { class: 'dw-stash-actions' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-xs', text: '找回上一份内容', onclick: () => { restoreStashedDraft(s, st).catch((e) => notify(e.message || String(e), true)); } }),
        el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '忽略', onclick: () => { s.stashNotice = null; unsavedStash = null; if (s.root) renderAll(s.root); } })));
  }

  // Ctrl+S（Mac 为 ⌘S）= 保存待审核：在开单页任意位置按下都生效，并阻止浏览器“保存网页”弹窗
  function onDocSaveShortcut(ev) {
    if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || ev.shiftKey) return;
    const key = String(ev.key || '').toLowerCase();
    if (key !== 's' && ev.code !== 'KeyS') return;
    const st = host.getState ? host.getState() : null;
    if (!st || st.view !== 'doc-workspace') return;
    ev.preventDefault();
    ev.stopPropagation();
    if (ev.repeat) return;
    const s = current;
    if (!s || !openDocs.includes(s)) return;
    const root = s.root || document.getElementById('view-doc-workspace');
    if (!root || s.saving) return;
    // 有确认框 / 选品弹窗 / 打印弹窗打开时先不保存，避免页面被重绘打断弹窗
    // （页面里常驻隐藏的 .modal-backdrop，只算真正显示出来的）
    const overlays = document.querySelectorAll('.dw-confirm-backdrop, .dw-picker-backdrop, .dpr-print-backdrop, .modal-backdrop');
    for (const n of overlays) {
      if (n.hidden) continue;
      const cs = getComputedStyle(n);
      if (cs.display !== 'none' && cs.visibility !== 'hidden') return;
    }
    if (s.status !== 'draft') { notify('这张单据已过账或已作废，无需保存', false); return; }
    saveOnlyAndStartNext(s, root);
  }

  // Ctrl+S 连续开单：保存待审核成功后，当前标签直接换成一张同类型的空白单据继续录入
  async function saveOnlyAndStartNext(s, root) {
    const d = await saveOnly(s, root, true);
    if (!d) return;
    if (current !== s || !openDocs.includes(s)) return;
    const idx = openDocs.indexOf(s);
    const next = makeState(s.kind, {});
    next.maker = operatorName();
    next.root = root;
    if (idx >= 0) openDocs[idx] = next; else openDocs.push(next);
    current = next;
    cache.docNoTouched = false;
    renderAll(root);
    notify('已保存到「审核」页（' + (d.doc_no || d.id) + '），继续录入下一张' + (next.meta.label || '单据'));
    initAsync(next, root, {}).then(() => {
      if (current !== next || !next.root) return;
      const inp = next.root.querySelector('.dw-partner-input');
      if (inp && !inp.disabled) { try { inp.focus(); } catch (_) { /* ignore */ } }
    });
  }

  function mountWorkspace(root, params) {
    const p = params || {};
    const hasParams = Object.keys(p).length > 0;
    root.replaceChildren();
    root.classList.add('dw-page');
    let s;
    const reusable = !hasParams && current && openDocs.includes(current);
    if (reusable) {
      s = current;
    } else {
      // 每次带参数进入（顶部新建 / 再开一单 / 按原单退货等）都新开一个标签，已打开的单据保留
      const kind = p.kind && KIND_META[p.kind] ? p.kind : 'sale';
      s = makeState(kind, p);
      s.maker = operatorName();
      if (openDocs.length === 0 && unsavedStash && p.keepUnsavedStash !== false) s.stashNotice = unsavedStash;
      openDocs.push(s);
    }
    current = s;
    s.root = root;
    renderAll(root);
    if (!reusable) {
      if (p.draftId) {
        loadWarehouses()
          .then(() => openDraftById(s, p.draftId))
          .then(() => { markClean(s); if (current === s && openDocs.includes(s)) renderAll(root); })
          .catch(() => { markClean(s); if (current === s && openDocs.includes(s)) renderAll(root); });
      } else {
        initAsync(s, root, p);
      }
    }
    document.addEventListener('keydown', onDocSaveShortcut, true);
    // 焦点进到某一行输入框时，如果它被底部吸底操作栏挡住或在屏幕外，就把这一行滚到视野中间，
    // 保证连续录多行时始终能看到正在输入的那一行。
    const onWorkspaceFocusIn = (ev) => {
      const t = ev.target;
      if (!t || !t.closest || !t.closest('.dw-table tbody tr')) return;
      requestAnimationFrame(() => {
        if (!t.isConnected || !root.isConnected) return;
        const r = t.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return;
        const foot = root.querySelector('.dw-footbar');
        const footTop = foot ? foot.getBoundingClientRect().top : window.innerHeight;
        const visTop = 8;
        const visBottom = Math.min(window.innerHeight, footTop) - 8;
        if (r.top >= visTop && r.bottom <= visBottom) return;
        try { t.scrollIntoView({ block: 'center', inline: 'nearest' }); } catch (_) { /* ignore */ }
      });
    };
    root.addEventListener('focusin', onWorkspaceFocusIn);
    return () => {
      root.removeEventListener('focusin', onWorkspaceFocusIn);
      document.removeEventListener('keydown', onDocSaveShortcut, true);
      closeLiveDrop();
      closeDocMenu();
      if (closeLivePicker) closeLivePicker('cleanup');
      // 已打开的单据标签和内容都保留在 openDocs 里；这里只做界面清理
    };
  }

  async function initAsync(s, root, prefill) {
    try {
      await loadWarehouses();
      if (!openDocs.includes(s)) return;
      const whHint = prefillWarehouseHint(prefill);
      const locHint = prefill.location_id || whHint.locationId;
      if (!s.warehouseId && locHint) s.warehouseId = await findLocationWarehouse(locHint);
      if (!openDocs.includes(s)) return;
      if (!s.warehouseId || (!s.warehousePinned && !(cache.warehouses || []).some((w) => w.id === s.warehouseId))) {
        s.warehouseId = (cache.warehouses && cache.warehouses[0] && cache.warehouses[0].id) || 'WH-DEFAULT';
      }
      rememberWarehouse(s.warehouseId);
      if (s.kind === 'transfer' && !s.toWarehouseId) {
        const other = (cache.warehouses || []).find((w) => w.id !== s.warehouseId);
        s.toWarehouseId = other ? other.id : s.warehouseId;
      }
      if (s.meta.hasPartner) await loadPartners(s.kind);
      if (!s.docNo && !s.id && !cache.docNoTouched) s.docNo = '';
      await ensureRowUnitsAndLocs(s);
      if (!openDocs.includes(s)) return;
      if (prefill.original && s.meta.isReturn) {
        await prepareReturnRows(s, prefill.original);
        await ensureRowUnitsAndLocs(s);
        if (!openDocs.includes(s)) return;
      }
      // 从「按此报价开单」进来：先取到报价再显示
      if (s.kind === 'sale') {
        const autoRows = s.rows.filter((r) => r.priceMode === 'auto' && r.sku);
        await Promise.all(autoRows.map((r) => doQuoteForRow(s, r)));
      }
    } catch (e) {
      s.error = e.message || String(e);
    } finally {
      markClean(s);
      if (current === s && openDocs.includes(s)) renderAll(s.root || root);
    }
  }

  async function ensureRowUnitsAndLocs(s) {
    const locs = await loadLocations(s.warehouseId);
    for (const r of s.rows) {
      if (!r.locId && locs.length) r.locId = locs[0].id;
      if (!r.fromLoc && locs.length) r.fromLoc = locs[0].id;
      if (s.kind === 'transfer' && !r.toLoc) {
        const tlocs = await loadLocations(s.toWarehouseId || s.warehouseId);
        if (tlocs.length) r.toLoc = tlocs[0].id;
      }
      if (r.sku) { await hydrateRowProduct(s, r); await loadStockForRow(s, r); }
    }
  }

  async function hydrateRowProduct(s, r) {
    const p = host.getState().products.find((x) => x.sku === r.sku);
    if (p) { r.name = p.name; r.baseUnit = p.unit; }
    try {
      const u = await host.action('list_product_units', { sku: r.sku });
      r.units = u.data.items || [];
      if (!r.unit && r.units.length) {
        const explicitDef = r.units.find((x) => (s.kind === 'purchase' ? x.purchase_default : x.sale_default) && Number(x.unit_factor || 1) > 1);
        const activeUnits = r.units.filter((x) => x.active !== false);
        const biggest = activeUnits.slice().sort((a, b) => (Number(b.unit_factor || 1) - Number(a.unit_factor || 1)) || (unitSizeRank(b.unit) - unitSizeRank(a.unit)))[0];
        r.unit = (explicitDef || biggest || r.units[0]).unit;
      }
      r._unitSliderFactor = undefined;
      const found = r.units.find((x) => x.unit === r.unit);
      r.unitFactor = found ? found.unit_factor : 1;
    } catch (e) {
      r.units = r.unit ? [{ unit: r.unit, unit_factor: r.unitFactor || 1 }] : [];
    }
  }

  function returnedQtyByLine(s, origDoc) {
    const retKind = s.kind === 'sale_return' ? 'sale_return' : 'purchase_return';
    const returned = new Map();
    for (const d of (host.getState().documents || [])) {
      if (d.kind !== retKind || d.ref_document_id !== origDoc.id) continue;
      for (const ln of (d.lines || [])) {
        if (ln.ref_line_no != null) returned.set(ln.ref_line_no, (returned.get(ln.ref_line_no) || 0) + (ln.quantity || 0));
      }
    }
    return returned;
  }

  // 退货草稿只保存 sku/数量/原单行号/库位；重载时从原单行恢复交易单位、单价与剩余可退量
  function applyReturnOrigInfo(s, origDoc) {
    if (!s || !s.meta.isReturn || !origDoc) return;
    s.origDoc = origDoc;
    s.refDocumentId = s.refDocumentId || origDoc.id;
    const lines = Array.isArray(origDoc.lines) && origDoc.lines.length ? origDoc.lines : [origDoc];
    const returned = returnedQtyByLine(s, origDoc);
    for (const r of s.rows) {
      if (!r || !r.sku) continue;
      let origLn = null;
      if (r.refLineNo != null) {
        origLn = lines.find((ln) => (ln.line_no || 1) === r.refLineNo && ln.sku === r.sku)
          || lines.find((ln) => (ln.line_no || 1) === r.refLineNo) || null;
      }
      if (!origLn) {
        const sameSku = lines.filter((ln) => ln.sku === r.sku);
        if (sameSku.length === 1) origLn = sameSku[0];
      }
      if (!origLn) continue;
      r.refLineNo = origLn.line_no || r.refLineNo || 1;
      r.name = origLn.name || r.name || '';
      r.unit = origLn.unit || r.unit || '';
      r.unitFactor = origLn.unit_factor || 1;
      r.baseUnit = origLn.base_unit || r.baseUnit || '';
      if (origLn.unit_price_cents != null) { r.price = centsToPriceText(origLn.unit_price_cents); r._quotedPriceCents = origLn.unit_price_cents; }
      r.maxReturn = Math.max(0, (origLn.quantity || 0) - (returned.get(r.refLineNo) || 0));
      if (!r.locId) r.locId = origLn.location_id || '';
    }
  }

  async function prepareReturnRows(s, origDoc) {
    s.origDoc = origDoc;
    s.refDocumentId = origDoc.id;
    if (origDoc.warehouse_id && (!s.warehouseId || !s.warehousePinned)) {
      s.warehouseId = origDoc.warehouse_id;
      s.warehousePinned = true;
    }
    s.partner = origDoc.partner || '';
    s.partnerId = origDoc.partner_id || '';
    // Compute already-returned quantities from all posted return docs.
    const returned = returnedQtyByLine(s, origDoc);
    const locs = await loadLocations(origDoc.warehouse_id || s.warehouseId);
    const rows = [];
    for (const ln of (origDoc.lines || [origDoc])) {
      const avail = (ln.quantity || 0) - (returned.get(ln.line_no) || 0);
      if (avail <= 0) continue;
      const r = newRow();
      r.sku = ln.sku; r.name = ln.name; r.unit = ln.unit; r.unitFactor = ln.unit_factor || 1;
      r.price = centsToPriceText(ln.unit_price_cents || 0);
      r.qty = String(avail);
      r.refLineNo = ln.line_no || 1;
      r.maxReturn = avail;
      r.locId = ln.location_id || (locs[0] && locs[0].id) || '';
      rows.push(r);
    }
    if (rows.length) s.rows = rows;
  }

  async function openDraftById(s, id) {
    const res = await host.action('get_doc_draft', { id });
    await applyDraftToState(s, res.data);
    await ensureRowUnitsAndLocs(s);
    await requoteAutoRows(s);
  }

  // 草稿里自动报价行没有保存单价，载入后重新走同一报价路径；失败会显示在行内
  async function requoteAutoRows(s) {
    if (s.kind !== 'sale' || s.status !== 'draft') return;
    const autoRows = s.rows.filter((r) => r.priceMode === 'auto' && r.sku);
    if (autoRows.length) await Promise.all(autoRows.map((r) => doQuoteForRow(s, r)));
  }

  async function applyDraftToState(s, d) {
    s.id = d.id; s.status = d.status; s.revision = d.revision;
    s.kind = d.kind; s.meta = KIND_META[d.kind] || KIND_META.sale;
    s.docNo = d.doc_no || ''; s.note = d.note || ''; s.maker = d.maker || s.maker || '';
    s.partnerId = d.partner_id || ''; s.partner = d.partner || '';
    s.warehouseId = d.warehouse_id || s.warehouseId;
    if (d.warehouse_id) { s.warehousePinned = true; rememberWarehouse(d.warehouse_id); }
    s.stockConflict = null;
    s.toWarehouseId = d.to_warehouse_id || (d.lines && d.lines[0] && d.lines[0].to_warehouse_id) || '';
    s.refDocumentId = d.ref_document_id || '';
    // 已过账草稿保留正式单据引用，供页头、详情与打印中心回看；草稿/作废不带引用
    let postedId = d.status === 'posted' ? (d.posted_document_id || '') : '';
    if (d.status === 'posted' && !postedId) {
      const formal = (host.getState().documents || []).find((x) => x.id === d.doc_no);
      if (formal) postedId = formal.id;
    }
    s.postedDoc = postedId ? { id: postedId } : null;
    s.error = ''; s.banner = d.status === 'void' ? ('该单据已作废' + (d.void_reason ? '：' + d.void_reason : '')) : '';
    const locsPromise = loadLocations(s.warehouseId);
    s.rows = (d.lines && d.lines.length ? d.lines : [{}]).map((ln) => {
      const r = newRow();
      r.sku = ln.sku || ''; r.name = ln.name || ''; r.unit = ln.unit || '';
      r.qty = ln.quantity != null ? String(ln.quantity) : (ln.counted_quantity != null ? String(ln.counted_quantity) : '');
      r.counted = ln.counted_quantity != null ? String(ln.counted_quantity) : '';
      r.price = ln.unit_price_cents ? centsToPriceText(ln.unit_price_cents) : '';
      r.priceMode = ln.price_mode === 'auto' ? 'auto' : 'manual';
      r.autoPrice = r.priceMode === 'auto';
      r.quoteRef = ln.quote_ref || '';
      r.locId = ln.location_id || '';
      r.fromWh = ln.from_warehouse_id || s.warehouseId; r.fromLoc = ln.from_location_id || '';
      r.toWh = ln.to_warehouse_id || s.toWarehouseId; r.toLoc = ln.to_location_id || '';
      r.refLineNo = ln.ref_line_no || null;
      r.reason = ln.reason || '';
      return r;
    });
    s.activeRowRid = s.rows.length ? s.rows[s.rows.length - 1].rid : null;
    let origDoc = null;
    if (s.meta.isReturn && s.refDocumentId) {
      origDoc = (host.getState().documents || []).find((x) => x.id === s.refDocumentId) || null;
      if (!origDoc) {
        try {
          const res = await host.action('get_document', { id: s.refDocumentId });
          origDoc = res && res.data ? res.data : null;
        } catch (e) { origDoc = null; }
      }
    }
    if (origDoc) applyReturnOrigInfo(s, origDoc);
    await locsPromise;
    for (const r of s.rows) if (r.sku) await hydrateRowProduct(s, r);
    if (origDoc) applyReturnOrigInfo(s, origDoc);
    if (s.meta.hasPartner) await loadPartners(s.kind);
    cache.docNoTouched = true;
  }

  // ---------------- 渲染 ----------------

  function statusOf(s) {
    if (s.status === 'posted') return { cls: 'dw-status-posted', text: '已过账' };
    if (s.status === 'void') return { cls: 'dw-status-void', text: '已作废' };
    if (s.id) return { cls: 'dw-status-draft', text: '已保存 · 待审核' };
    return { cls: 'dw-status-new', text: '未保存' };
  }

  // 标签显示该单据的客户 / 供应商名；还没选往来方时回落到单据类型（不在客户名前面加单据类型）
  function docTabLabel(s) {
    if (s.partner) return s.partner;
    const base = (s.meta && s.meta.label) || '单据';
    if (s.docNo) return base + ' · ' + s.docNo;
    return base;
  }

  function docTabTitle(doc, label, dirty) {
    const kindLabel = (doc.meta && doc.meta.label) || '单据';
    const bits = [kindLabel];
    if (label && label !== kindLabel) bits.push(label);
    if (doc.status === 'posted' && doc.docNo) bits.push(doc.docNo);
    if (dirty) bits.push('有未保存内容');
    return bits.join(' · ');
  }

  // 直接编辑客户名称时，标签跟着即时更新（不整页重绘，避免输入框丢焦点）
  function refreshDocTabLabels(root) {
    if (!root) return;
    const counts = new Map();
    for (const d of openDocs) {
      const l = docTabLabel(d);
      counts.set(l, (counts.get(l) || 0) + 1);
    }
    const seen = new Map();
    const nodes = root.querySelectorAll('.dw-doc-tab');
    openDocs.forEach((d, idx) => {
      const node = nodes[idx];
      if (!node) return;
      const base = docTabLabel(d);
      let label = base;
      if (counts.get(base) > 1) {
        const n = (seen.get(base) || 0) + 1;
        seen.set(base, n);
        label = base + ' (' + n + ')';
      }
      const lbl = node.querySelector('.dw-doc-tab-label');
      if (lbl) lbl.textContent = label;
      node.title = docTabTitle(d, label, isDirtyState(d));
      const cb = node.querySelector('.dw-doc-tab-close');
      if (cb) cb.setAttribute('aria-label', '关闭 ' + label);
    });
  }

  // 切换标签：各单据内容分别保存在 openDocs 的状态里，互不覆盖
  function activateTab(target, root) {
    if (!target || !openDocs.includes(target) || target === current) return true;
    if (current && current.saving) { notify('正在保存或过账，请稍候再切换单据', true); return false; }
    closeLiveDrop();
    closeDocMenu();
    if (closeLivePicker) closeLivePicker('cleanup');
    current = target;
    const r = root || target.root || (openDocs[0] && openDocs[0].root);
    if (!r) return false;
    target.root = r;
    renderAll(r);
    return true;
  }

  // 新开一个单据标签（同类型也可以多张），原有的标签继续保留
  function newDocTab(kind, prefill, root) {
    if (current && current.saving) { notify('正在保存或过账，请稍候再新建单据', true); return null; }
    const r = root || (current && current.root) || (openDocs[0] && openDocs[0].root);
    if (!r) return null;
    if (!KIND_META[kind]) kind = 'sale';
    closeLiveDrop();
    closeDocMenu();
    if (closeLivePicker) closeLivePicker('cleanup');
    const s = makeState(kind, prefill || {});
    s.maker = operatorName();
    s.root = r;
    openDocs.push(s);
    current = s;
    cache.docNoTouched = false;
    renderAll(r);
    initAsync(s, r, prefill || {});
    return s;
  }

  function removeDocTab(doc, root) {
    const idx = openDocs.indexOf(doc);
    if (idx < 0) return;
    if (doc.saving) { notify('正在保存或过账，请稍候再关闭', true); return; }
    const wasActive = doc === current;
    openDocs.splice(idx, 1);
    if (!wasActive) { renderAll(root); return; }
    closeLiveDrop();
    closeDocMenu();
    if (closeLivePicker) closeLivePicker('cleanup');
    const next = openDocs[idx] || openDocs[idx - 1] || null;
    current = next;
    if (next) next.root = root;
    renderAll(root);
  }

  function requestCloseDoc(doc, root) {
    if (!doc) return;
    if (doc.saving) { notify('正在保存或过账，请稍候再关闭', true); return; }
    // 关闭前先切到该标签，确认框里的「保存待审核」等操作都针对这张单据
    if (doc !== current && !activateTab(doc, root)) return;
    const doClose = () => removeDocTab(doc, root);
    if (isDirtyState(doc)) {
      showUnsavedChoiceModal(doc, {
        title: '关闭这张单据？',
        actionText: '「' + docTabLabel(doc) + '」还有没保存的填写内容，关闭这个标签后会丢失。',
        discardLabel: '放弃内容并关闭',
        saveLabel: '保存待审核并关闭',
        onProceed: doClose,
      });
      return;
    }
    doClose();
  }

  function buildDocTabs(root, s) {
    const wrap = el('div', { class: 'dw-doc-bar' });
    const counts = new Map();
    for (const d of openDocs) {
      const l = docTabLabel(d);
      counts.set(l, (counts.get(l) || 0) + 1);
    }
    const seen = new Map();
    const tabs = el('div', { class: 'dw-doc-tabs', role: 'tablist', 'aria-label': '已打开的单据' });
    for (const doc of openDocs) {
      const active = doc === s;
      const dirty = isDirtyState(doc);
      const baseLabel = docTabLabel(doc);
      let label = baseLabel;
      if (counts.get(baseLabel) > 1) {
        const n = (seen.get(baseLabel) || 0) + 1;
        seen.set(baseLabel, n);
        label = baseLabel + ' (' + n + ')';
      }
      const tab = el('div', {
        class: 'dw-doc-tab' + (active ? ' is-active' : '') + (dirty ? ' is-dirty' : ''),
        role: 'tab', tabindex: active ? '0' : '-1',
        'aria-selected': String(active),
        title: docTabTitle(doc, label, dirty),
        onclick: (ev) => {
          if (ev.target.closest('.dw-doc-tab-close') || doc === current) return;
          activateTab(doc, root);
        },
        onkeydown: (ev) => {
          if (ev.target.closest('.dw-doc-tab-close')) return;
          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); if (doc !== current) activateTab(doc, root); }
        },
      },
        el('span', { class: 'dw-doc-tab-badge kind-' + (doc.kind || 'sale'), 'aria-hidden': 'true', text: (doc.meta && doc.meta.tabBadge) || '单' }),
        el('span', { class: 'dw-doc-tab-dot', 'aria-hidden': 'true', hidden: !dirty, title: '有未保存内容' }),
        el('span', { class: 'dw-doc-tab-label', text: label }),
        (doc.status === 'posted' || doc.status === 'void')
          ? el('span', { class: 'dw-doc-tab-status dw-status ' + statusOf(doc).cls, text: statusOf(doc).text })
          : null,
        el('button', {
          type: 'button', class: 'dw-doc-tab-close', title: '关闭这张单据', 'aria-label': '关闭 ' + label, text: '×',
          onclick: (ev) => { ev.stopPropagation(); requestCloseDoc(doc, root); },
        }));
      tabs.appendChild(tab);
    }
    if (!openDocs.length) tabs.appendChild(el('span', { class: 'dw-doc-tabs-empty', text: '没有打开的单据' }));
    wrap.appendChild(tabs);

    // ＋ 新建单据：选单据类型，开一个新标签
    const menu = el('div', { class: 'dw-doc-new-menu', role: 'menu', hidden: true, 'aria-label': '新建单据类型' });
    const newBtn = el('button', {
      type: 'button', class: 'btn btn-secondary btn-sm dw-doc-new-btn', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
      title: '新开一张单据（已打开的单据都会保留在标签里）',
    }, icon('plus'), el('span', { text: '新建单据' }));
    const onDocDown = (ev) => { if (!wrap.contains(ev.target)) closeMenu(); };
    const closeMenu = () => {
      menu.hidden = true;
      newBtn.setAttribute('aria-expanded', 'false');
      if (docMenuCleanup === closeMenu) docMenuCleanup = null;
      document.removeEventListener('mousedown', onDocDown, true);
    };
    newBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const willOpen = menu.hidden;
      if (willOpen) {
        closeLiveDrop();
        menu.hidden = false;
        newBtn.setAttribute('aria-expanded', 'true');
        docMenuCleanup = closeMenu;
        document.addEventListener('mousedown', onDocDown, true);
      } else closeMenu();
    });
    for (const k of Object.keys(KIND_META)) {
      const meta = KIND_META[k];
      if (meta.requires && !hasModule(meta.requires)) continue;
      menu.appendChild(el('button', {
        type: 'button', class: 'dw-doc-new-kind', role: 'menuitem', text: meta.label,
        onclick: (ev) => { ev.stopPropagation(); closeMenu(); newDocTab(k, {}, root); },
      }));
    }
    wrap.appendChild(el('div', { class: 'dw-doc-new' }, newBtn, menu));

    // 右侧操作：新建空白单（原页头去掉，收进标签栏这一行）
    if (s) {
      const quickNewBtn = el('button', {
        type: 'button', class: 'btn btn-secondary btn-sm', title: '新开一张同类型空白单据（当前单据保留在标签里）',
        disabled: s.saving,
        onclick: () => newDocTab(s.kind, {}, root),
      }, icon('plus'), el('span', { text: '新建空白单' }));
      wrap.appendChild(el('div', { class: 'dw-doc-actions' }, quickNewBtn));
    }
    return wrap;
  }

  let fieldSeq = 0;
  function field(labelText, input, opts = {}) {
    const id = 'dw-field-' + (++fieldSeq);
    const control = (input && input.__dwInput) || input;
    control.id = id;
    const wrap = el('div', { class: 'field' + (opts.wide ? ' span-all' : '') },
      el('label', { htmlFor: id, text: labelText }), input);
    if (opts.hint) wrap.appendChild(el('p', { class: 'field-hint', text: opts.hint }));
    return wrap;
  }

  function warehouseOptions(selectedId) {
    const sel = el('select', { class: 'select' });
    const warehouses = cache.warehouses || [];
    if (!warehouses.length) sel.appendChild(opt('', '加载仓库中…'));
    for (const w of warehouses) sel.appendChild(opt(w.id, `${w.name}（${w.code || w.id}）`));
    // 预填/草稿里带的是当前不可选（已停用或列表未含）的仓库时，保留它而不是显示空白
    if (selectedId && !warehouses.some((w) => w.id === selectedId)) {
      sel.appendChild(opt(selectedId, `${selectedId}（当前单据仓库）`));
    }
    return sel;
  }

  // 往来方（客户 / 供应商）可搜索下拉：像商品一样点选或输入名称 / 编码 / 电话筛选，↑↓选择，回车选中并跳到商品明细第一行
  function buildPartnerCombobox(s, root, plist, editable) {
    const label = s.meta.partnerLabel || '客户';
    const dropId = 'dw-partner-drop-' + (++fieldSeq);
    const selectedDisplay = () => {
      const found = plist.find((p) => p.id === s.partnerId);
      return found ? found.name : (s.partnerId ? (s.partner || '') : '');
    };
    const inp = el('input', {
      class: 'input dw-partner-input', type: 'text', value: selectedDisplay(), autocomplete: 'off',
      placeholder: `输入或点选${label}（名称 / 编码 / 电话）`, spellcheck: 'false',
      disabled: !editable, role: 'combobox', 'aria-label': `${label}档案`,
      'aria-autocomplete': 'list', 'aria-expanded': 'false', 'aria-controls': dropId, 'aria-haspopup': 'listbox',
    });
    const drop = el('div', { class: 'dw-prod-results dw-partner-results', role: 'listbox', id: dropId, hidden: true, 'aria-label': `${label}候选` });
    // 输入框内联补全（与商品一致）：已输入部分占位，补全部分变色显示
    const ghTyped = el('span', { class: 'dw-ghost-typed' });
    const ghFill = el('span', { class: 'dw-ghost-fill' });
    const ghost = el('div', { class: 'dw-ghost dw-partner-ghost', 'aria-hidden': 'true', hidden: true }, ghTyped, ghFill);
    const box = el('div', { class: 'dw-partner-box' }, inp, ghost);
    box.__dwInput = inp;
    function hideGhost() { ghost.hidden = true; ghFill.textContent = ''; }

    let dropItems = [];
    let cursor = -1;
    let composing = false;
    let imeLane = false;
    let blurTimer = null;
    const IME_LANE_PX = 48;

    function placeDrop() {
      if (drop.hidden) return;
      const rect = inp.getBoundingClientRect();
      const viewH = window.innerHeight;
      drop.style.width = Math.max(rect.width, 320) + 'px';
      let top;
      if (imeLane) {
        const belowAvail = viewH - rect.bottom - 8;
        const aboveAvail = rect.top - 8;
        if (belowAvail >= IME_LANE_PX + 120 || belowAvail >= aboveAvail) {
          drop.style.maxHeight = Math.max(96, Math.min(320, belowAvail - IME_LANE_PX)) + 'px';
          top = rect.bottom + IME_LANE_PX;
        } else {
          const gap = belowAvail < IME_LANE_PX ? IME_LANE_PX : 4;
          drop.style.maxHeight = Math.max(96, Math.min(320, aboveAvail - gap)) + 'px';
          top = rect.top - drop.offsetHeight - gap;
        }
      } else {
        drop.style.maxHeight = '320px';
        const dropH = Math.min(drop.scrollHeight || 300, 320);
        const below = rect.bottom + 4;
        const flip = below + dropH > viewH - 8 && rect.top - dropH - 4 > 8;
        top = flip ? rect.top - dropH - 4 : below;
      }
      drop.style.top = Math.round(top) + 'px';
      const over = rect.left + drop.offsetWidth - (window.innerWidth - 8);
      drop.style.left = Math.round(Math.max(8, rect.left - Math.max(0, over))) + 'px';
    }
    function onOuterScroll(e) {
      if (drop.hidden || drop.contains(e.target)) return;
      if (!inp.isConnected) { hideDrop(); return; }
      const r = inp.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) { hideDrop(); return; }
      placeDrop();
    }
    function hideDrop() {
      if (liveDropCleanup === hideDrop) liveDropCleanup = null;
      inp.setAttribute('aria-expanded', 'false');
      inp.removeAttribute('aria-activedescendant');
      drop.hidden = true;
      imeLane = false;
      drop.classList.remove('is-ime-lane');
      if (drop.isConnected) drop.remove();
      hideGhost();
      window.removeEventListener('scroll', onOuterScroll, true);
      window.removeEventListener('resize', placeDrop);
    }
    function showDrop() {
      if (liveDropCleanup && liveDropCleanup !== hideDrop) liveDropCleanup();
      drop.classList.toggle('is-ime-lane', imeLane);
      if (!drop.isConnected) document.body.appendChild(drop);
      drop.hidden = false;
      inp.setAttribute('aria-expanded', 'true');
      liveDropCleanup = hideDrop;
      placeDrop();
      window.addEventListener('scroll', onOuterScroll, true);
      window.addEventListener('resize', placeDrop);
    }

    function filterPartners(raw) {
      const kw = String(raw || '').trim().toLowerCase();
      if (!kw) return plist.slice(0, 80);
      return plist.filter((p) => [p.name, p.code, p.phone, p.contact, p.price_group]
        .some((v) => String(v || '').toLowerCase().includes(kw))).slice(0, 80);
    }
    function paintCursor() {
      Array.from(drop.children).forEach((node, i) => {
        if (!node.classList || !node.classList.contains('dw-partner-item')) return;
        const on = i === cursor;
        node.classList.toggle('is-cursor', on);
        node.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      const cur = drop.children[cursor];
      if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
      if (cursor >= 0 && dropItems[cursor]) inp.setAttribute('aria-activedescendant', dropId + '-opt-' + cursor);
      else inp.removeAttribute('aria-activedescendant');
    }
    function renderList(raw) {
      const rawText = String(raw || '');
      const kw = rawText.trim();
      const kwLow = kw.toLowerCase();
      dropItems = filterPartners(raw);
      // 名称前缀命中优先：显示在输入框里并默认高亮，回车直接选中
      const ghostIdx = kw ? dropItems.findIndex((p) => String(p.name || '').toLowerCase().startsWith(kwLow)) : -1;
      cursor = dropItems.length ? (ghostIdx >= 0 ? ghostIdx : 0) : -1;
      if (kw && ghostIdx >= 0) {
        const full = String(dropItems[ghostIdx].name || '');
        if (full.length > kw.length) {
          ghTyped.textContent = rawText;
          ghFill.textContent = full.slice(kw.length);
          ghost.hidden = false;
        } else hideGhost();
      } else hideGhost();
      drop.replaceChildren();
      if (!dropItems.length) {
        drop.appendChild(el('div', { class: 'dw-drop-empty' },
          el('span', { text: `没有匹配的${label}，可直接在「${label}名称」里填写，或回车按此名称开单` })));
        inp.removeAttribute('aria-activedescendant');
        drop.classList.toggle('is-ime-lane', imeLane);
        showDrop();
        return;
      }
      dropItems.forEach((p, i) => {
        const subText = [p.code ? '编码 ' + p.code : '', p.contact ? '联系人 ' + p.contact : '', p.phone ? '电话 ' + p.phone : '', p.price_group ? '价格组 ' + p.price_group : '']
          .filter(Boolean).join(' · ') || '无更多资料';
        drop.appendChild(el('div', {
          class: 'dw-prod-item dw-partner-item' + (i === cursor ? ' is-cursor' : ''), role: 'option',
          id: dropId + '-opt-' + i, 'aria-selected': i === cursor ? 'true' : 'false',
          onmousedown: (ev) => { ev.preventDefault(); choosePartner(p, true); },
        },
          el('div', { class: 'dw-prod-main' },
            el('strong', null, highlightMatches(p.name, kw)),
            el('span', null, highlightMatches(subText, kw)))));
      });
      drop.classList.toggle('is-ime-lane', imeLane);
      showDrop();
      paintCursor();
    }

    function focusProductRow() {
      const r0 = root || s.root;
      if (!r0) return;
      const target = r0.querySelector('.dw-table tbody tr:not(.is-compact) input[role="combobox"]')
        || r0.querySelector('.dw-table tbody input[role="combobox"]');
      if (target && !target.disabled) {
        target.focus();
        if (typeof target.select === 'function') target.select();
      }
    }
    function applyPartner(p) {
      if (!p || !editable) return;
      hideDrop();
      const changed = s.partnerId !== p.id || s.partner !== p.name;
      s.partnerId = p.id;
      s.partner = p.name;
      inp.value = p.name;
      if (changed) scheduleAutoQuotes(s);
      renderAll(root);
      focusProductRow();
    }
    function applyFreeText(raw) {
      if (!editable) return;
      hideDrop();
      const changed = s.partnerId !== '' || s.partner !== raw;
      s.partnerId = '';
      s.partner = raw;
      if (changed) scheduleAutoQuotes(s);
      renderAll(root);
      focusProductRow();
    }
    function choosePartner(p, jump) {
      if (!p || !editable) return;
      void jump;
      applyPartner(p);
    }

    inp.addEventListener('focus', () => {
      if (!editable) return;
      clearTimeout(blurTimer);
      renderList('');
      if (s.partnerId) { try { inp.select(); } catch (_) { /* ignore */ } }
    });
    inp.addEventListener('click', () => {
      if (!editable) return;
      if (drop.hidden) renderList('');
    });
    inp.addEventListener('compositionstart', () => { composing = true; hideGhost(); });
    inp.addEventListener('compositionend', () => { composing = false; renderList(inp.value); });
    inp.addEventListener('input', (ev) => {
      if (!editable) return;
      if (composing || ev.isComposing || ev.keyCode === 229) return;
      renderList(inp.value);
    });
    inp.addEventListener('keydown', (ev) => {
      if (ev.isComposing || composing || ev.keyCode === 229) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        if (!editable) return;
        ev.preventDefault();
        if (drop.hidden) { renderList(''); return; }
        if (!dropItems.length) return;
        if (cursor < 0) cursor = ev.key === 'ArrowDown' ? 0 : dropItems.length - 1;
        else cursor = (cursor + (ev.key === 'ArrowDown' ? 1 : -1) + dropItems.length) % dropItems.length;
        paintCursor();
        return;
      }
      if (ev.key === 'Escape') {
        if (!drop.hidden) { ev.preventDefault(); ev.stopPropagation(); hideDrop(); inp.value = selectedDisplay(); }
        return;
      }
      if (ev.key === 'Tab') { hideDrop(); return; }
      if (ev.key !== 'Enter') return;
      if (!editable) return;
      ev.preventDefault();
      const raw = inp.value.trim();
      let pick = null;
      if (!drop.hidden && cursor >= 0 && dropItems[cursor]) pick = dropItems[cursor];
      if (!pick && raw) {
        const low = raw.toLowerCase();
        pick = plist.find((p) => String(p.name || '').toLowerCase() === low)
          || plist.find((p) => String(p.code || '').toLowerCase() === low)
          || null;
      }
      if (pick) { applyPartner(pick); return; }
      if (!raw) {
        // 清空往来方（散客）
        if (s.partnerId || s.partner) { applyFreeText(''); return; }
        hideDrop();
        focusProductRow();
        return;
      }
      // 没有档案匹配：把输入当作临时往来方名称，直接进入商品明细第一行
      applyFreeText(raw);
    });
    inp.addEventListener('blur', () => {
      clearTimeout(blurTimer);
      blurTimer = setTimeout(() => {
        hideDrop();
        if (!inp.isConnected) return;
        inp.value = selectedDisplay();
      }, 150);
    });

    return box;
  }

  // 单据抬头（并入开单卡片顶部，不再单独占一张卡片）
  function buildInfoSection(root, s) {
    const editable = s.status === 'draft' && !s.saving;
    const isTrade = s.kind === 'sale' || s.kind === 'purchase';
    const meta = el('div', { class: 'dw-meta' + (isTrade ? ' dw-meta-compact' : ''), 'aria-label': '单据信息' });

    if (s.kind === 'transfer') {
      const fromWh = warehouseOptions(s.warehouseId); fromWh.value = s.warehouseId || ''; fromWh.disabled = !editable;
      fromWh.addEventListener('change', async () => {
        s.warehouseId = fromWh.value;
        s.warehousePinned = true;
        rememberWarehouse(s.warehouseId);
        cache.locationsByWh.delete(s.warehouseId);
        for (const r of s.rows) r.fromLoc = '';
        await ensureRowUnitsAndLocs(s);
        renderAll(root);
      });
      const toWh = warehouseOptions(s.toWarehouseId || s.warehouseId); toWh.value = s.toWarehouseId || s.warehouseId || ''; toWh.disabled = !editable;
      toWh.addEventListener('change', async () => {
        s.toWarehouseId = toWh.value;
        for (const r of s.rows) r.toLoc = '';
        await ensureRowUnitsAndLocs(s);
        renderAll(root);
      });
      meta.appendChild(field('调出仓库', fromWh));
      meta.appendChild(field('调入仓库', toWh));
    } else if (s.meta.isReturn) {
      // 退货必须回到原单仓库：选原单后自动带入，未选前按上次使用仓库
      const whSel = warehouseOptions(s.warehouseId);
      whSel.value = s.warehouseId || '';
      whSel.disabled = !editable;
      whSel.addEventListener('change', async () => {
        s.warehouseId = whSel.value;
        s.warehousePinned = true;
        rememberWarehouse(s.warehouseId);
        cache.locationsByWh.delete(s.warehouseId);
        for (const r of s.rows) r.locId = '';
        await ensureRowUnitsAndLocs(s);
        renderAll(root);
      });
      meta.appendChild(field('退货入 / 出库仓库', whSel));
    }
    // 销售 / 采购开单不再让用户选仓库：自动用上次使用的仓库（见 defaultWarehouseId）

    if (s.meta.hasPartner) {
      const listKey = s.kind === 'purchase' ? 'supplier' : 'customer';
      const plist = (cache.partners && cache.partners[listKey]) || [];
      if (s.meta.isReturn) {
        // 退货的往来方由原单带出，仍用只读下拉
        const pSel = el('select', { class: 'select', disabled: !editable || s.meta.isReturn });
        pSel.appendChild(opt('', '按原单往来方'));
        for (const p of plist) pSel.appendChild(opt(p.id, `${p.name} · ${p.code}`));
        pSel.value = s.partnerId || '';
        pSel.addEventListener('change', () => {
          s.partnerId = pSel.value;
          const found = plist.find((p) => p.id === s.partnerId);
          s.partner = found ? found.name : '';
          scheduleAutoQuotes(s);
          renderAll(root);
        });
        meta.appendChild(field(s.meta.partnerLabel + '档案', pSel));
      } else {
        // 销售 / 采购：像商品一样用可搜索下拉选择客户 / 供应商
        const pCombo = buildPartnerCombobox(s, root, plist, editable);
        meta.appendChild(field(s.meta.partnerLabel + '档案', pCombo));
      }
      const pInp = el('input', { class: 'input', type: 'text', maxlength: '200', value: s.partner, placeholder: s.meta.isReturn ? '' : '没有档案时直接填名称', readonly: !editable || !!s.partnerId, spellcheck: 'false' });
      pInp.addEventListener('input', () => { s.partner = pInp.value; refreshDocTabLabels(root); });
      pInp.addEventListener('keydown', (ev) => {
        if (s.meta.isReturn || ev.key !== 'Enter' || ev.isComposing || ev.keyCode === 229) return;
        ev.preventDefault();
        const r0 = root || s.root;
        if (!r0 || !editable) return;
        const target = r0.querySelector('.dw-table tbody tr:not(.is-compact) input[role="combobox"]')
          || r0.querySelector('.dw-table tbody input[role="combobox"]');
        if (target && !target.disabled) {
          target.focus();
          if (typeof target.select === 'function') target.select();
        }
      });
      meta.appendChild(field(s.meta.partnerLabel + '名称', pInp, { hint: s.meta.isReturn ? null : '散客或临时往来方可只填名称' }));
    }

    if (s.meta.isReturn) {
      const refSel = el('select', { class: 'select', disabled: !editable });
      refSel.appendChild(opt('', '请选择要退货的原单…'));
      const candidates = (host.getState().documents || []).filter((d) => d.kind === s.meta.refKind).slice(0, 100);
      for (const d of candidates) {
        refSel.appendChild(opt(d.id, `${d.id} · ${d.partner || '散客'} · ${host.formatMoney(d.total_cents || 0)} · ${localDateStr(d.created_at)}`));
      }
      refSel.value = s.refDocumentId || '';
      refSel.addEventListener('change', async () => {
        const orig = candidates.find((d) => d.id === refSel.value);
        if (!orig) return;
        s.refDocumentId = orig.id;
        if (orig.warehouse_id) { s.warehouseId = orig.warehouse_id; s.warehousePinned = true; rememberWarehouse(s.warehouseId); }
        await prepareReturnRows(s, orig);
        await ensureRowUnitsAndLocs(s);
        renderAll(root);
      });
      meta.appendChild(field('原单引用', refSel, { wide: true, hint: '按原单价与剩余可退量退货' }));
    }

    // 单号与制单人由系统在暂存 / 过账时自动写入（仓库也自动沿用上次使用的），这里不再显示提示行
    return meta;
  }

  function linesHint(s) {
    if (s.meta.isReturn) return '按原单单价和剩余可退量退货，可改小退数';
    if (s.kind === 'stocktake') return '每行选库位、填实盘数，差异自动计算';
    if (s.kind === 'transfer') return '每行选择调出与调入库位';
    if (s.kind === 'sale') return '输入名称 / SKU / 条码检索，回车跳到下一行；单价可手输，或点「常用价」一键填入';
    return '输入名称 / SKU / 条码检索，回车跳到下一行；单价可手输，或点「常用价」一键填入';
  }

  // 开单卡片：顶部单据抬头（往来方 / 仓库 / 原单）+ 商品明细表
  function buildLinesSection(root, s) {
    const editable = s.status === 'draft' && !s.saving;
    const sec = el('section', { class: 'panel flush dw-card dw-lines-card dw-order-card', 'aria-label': '商品明细' });
    sec.appendChild(buildInfoSection(root, s));
    const tools = el('div', { class: 'toolbar-right dw-line-tools' });
    if (editable && !s.meta.isReturn) {
      tools.appendChild(el('button', {
        type: 'button', class: 'btn btn-secondary btn-sm', disabled: s.saving,
        onclick: () => {
          const nr = newRow();
          s.rows.push(nr);
          if (isTradeKind(s)) s.activeRowRid = nr.rid;
          renderAll(root);
          const trs = root.querySelectorAll('.dw-table tbody tr');
          const p = trs.length ? trs[trs.length - 1].querySelector('input[role="combobox"]') : null;
          if (p && !p.disabled) p.focus();
        },
      }, icon('plus'), '添加行'));
      tools.appendChild(el('button', {
        type: 'button', class: 'btn btn-ghost btn-sm', disabled: s.saving,
        'data-dw-picker-trigger': '1',
        onclick: (e) => openProductPicker(s, root, e.currentTarget),
      }, '从档案选品'));
    }
    if (editable && typeof host.openProductModal === 'function') {
      tools.appendChild(el('button', { type: 'button', class: 'btn btn-ghost btn-sm', onclick: () => host.openProductModal() }, '新建商品'));
    }
    sec.appendChild(el('div', { class: 'panel-head dw-lines-head' },
      el('div', { class: 'dw-lines-head-text' }, el('h3', { text: '商品明细' }), el('p', { class: 'panel-sub', text: linesHint(s) })),
      tools));

    const locs = cache.locationsByWh.get(s.warehouseId) || [];
    const toLocs = cache.locationsByWh.get(s.toWarehouseId || s.warehouseId) || [];
    const isTrade = s.kind === 'purchase' || s.kind === 'sale';
    const isTransfer = s.kind === 'transfer';
    const isStocktake = s.kind === 'stocktake';
    const showTradeLoc = isTrade && !s.meta.isReturn && locs.length > 1;

    const theadCols = [{ label: '商品' }];
    const colWidths = ['21%'];
    if (isTrade) { theadCols.push({ label: '单位' }); colWidths[0] = showTradeLoc ? '18.5%' : '21%'; colWidths.push(showTradeLoc ? '13%' : '15.5%'); }
    if (showTradeLoc) { theadCols.push({ label: '库位' }); colWidths.push('7.5%'); }
    if (isTrade) {
      theadCols.push({ label: '数量', num: true }, { label: '单价(元)', num: true }, { label: '小计', num: true });
      colWidths.push(showTradeLoc ? '7.5%' : '8%', showTradeLoc ? '36.5%' : '39%', showTradeLoc ? '8.5%' : '8%');
    }
    if (isTransfer) {
      theadCols.push({ label: '调出库位' }, { label: '调入库位' }, { label: '数量', num: true });
      colWidths.push('21%', '21%', '11%');
    }
    if (isStocktake) {
      theadCols.push({ label: '库位' }, { label: '账面库存', num: true }, { label: '实盘数', num: true }, { label: '差异 / 原因' });
      colWidths.push('18%', '11%', '12%', '24%');
    }
    if (s.meta.isReturn) {
      theadCols.push({ label: '库位' }, { label: '可退数', num: true }, { label: '本次退数', num: true }, { label: '单价 / 小计', num: true });
      colWidths.push('18%', '10%', '11%', '19%');
    }
    theadCols.push({ label: '' });
    colWidths.push('44px');

    const tbody = el('tbody');
    const ctx = { root, locs, toLocs, isTrade, isTransfer, isStocktake, showTradeLoc, editable };
    if (isTrade) ensureActiveRow(s);
    s.rows.forEach((r, idx) => { tbody.appendChild(buildRowTr(s, r, idx, ctx)); });

    const tableWrap = el('div', { class: 'dw-table-wrap' },
      el('table', { class: 'dw-table' },
        el('colgroup', null, colWidths.map((w) => { const c = document.createElement('col'); c.style.width = w; return c; })),
        el('thead', null, el('tr', null, theadCols.map((c) => el('th', { class: c.num ? 'num' : '', text: c.label })))),
        tbody));
    sec.appendChild(tableWrap);
    return sec;
  }

  function focusCell(root, rowIdx, selector) {
    const tr = root.querySelectorAll('.dw-table tbody tr')[rowIdx];
    const inp = tr && tr.querySelector(selector);
    if (inp && !inp.disabled) { inp.focus(); if (inp.select) inp.select(); return true; }
    return false;
  }

  // 回车跳到下一行同一列；已在最后一行时先补一行空行
  function enterNext(s, root, rowIdx, selector, ev) {
    if (ev.key !== 'Enter') return;
    ev.preventDefault();
    let next = rowIdx + 1;
    if (next >= s.rows.length) {
      if (s.status !== 'draft' || s.meta.isReturn) return;
      s.rows.push(newRow());
      renderAll(root);
    }
    for (let i = next; i < s.rows.length; i++) {
      if (focusCell(root, i, selector)) return;
    }
  }

  // 商品格下方的库存提示：销售时数量超过可用量要提醒
  function stockHint(s, r) {
    if (!r.sku || s.kind === 'transfer' || s.kind === 'stocktake' || r.stockQty == null) return null;
    const unit = r.baseUnit || r.unit;
    const need = (Number(r.qty) || 0) * (r.unitFactor || 1);
    if (s.kind === 'sale' && Number.isFinite(need) && need > r.stockQty) {
      return { cls: 'warn', text: `库存 ${r.stockQty} ${unit}，不足（需 ${need}）` };
    }
    return { cls: '', text: `库存 ${r.stockQty} ${unit}` };
  }

  function locSelect(value, list, onChange, editable) {
    const sel = el('select', { class: 'select', disabled: !editable, onchange: (e) => onChange(e.target.value) });
    sel.appendChild(opt('', '默认库位'));
    const seen = new Set();
    for (const l of list) {
      seen.add(l.id);
      sel.appendChild(opt(l.id, `${l.code}${l.name && l.name !== l.code ? ' · ' + l.name : ''}`));
    }
    if (value && !seen.has(value)) sel.appendChild(opt(value, value));
    sel.value = value || '';
    return sel;
  }

  function productDisplay(r) {
    return r.name && r.sku ? `${r.name}（${r.sku}）` : (r.sku || '');
  }

  // 商品候选里给店员看的有效信息：主行「名称 · 规格」，下方小标签显示品牌 / 分类（没有就显示单位）
  // 内部 SKU 编码和条码数字对选东西没帮助，不占位
  function productTags(p) {
    const tags = [];
    if (p.brand) tags.push(String(p.brand));
    if (p.category) tags.push(p.subcategory ? `${p.category}/${p.subcategory}` : p.category);
    if (!tags.length && p.unit) tags.push('单位 ' + p.unit);
    return tags;
  }

  // 同名多包装 SKU（如 43g芥辣 的 1支 / 10支/件 / 10支/盒）在下拉里只显示一条：
  // 用最大包装单位（件/箱…）那条做代表，选中后仍可在「单位」按钮里切换其它包装
  function dedupeProductsByName(list) {
    const byName = new Map();
    const order = [];
    for (const p of list || []) {
      const key = String(p.name || p.sku || '').trim();
      if (!byName.has(key)) { byName.set(key, p); order.push(key); continue; }
      const cur = byName.get(key);
      if (unitSizeRank(p.unit) > unitSizeRank(cur.unit)) byName.set(key, p);
    }
    return order.map((k) => byName.get(k));
  }

  // 把命中的关键字包成变色 <mark>（大小写不敏感，多处命中都标）
  function highlightMatches(text, kw) {
    const s = String(text || '');
    const k = String(kw || '').trim();
    if (!k) return [s];
    const low = s.toLowerCase();
    const kl = k.toLowerCase();
    const out = [];
    let i = 0;
    while (i < s.length) {
      const idx = low.indexOf(kl, i);
      if (idx < 0) { out.push(s.slice(i)); break; }
      if (idx > i) out.push(s.slice(i, idx));
      out.push(el('mark', { class: 'dw-match-hl', text: s.slice(idx, idx + k.length) }));
      i = idx + k.length;
    }
    return out;
  }

  function productTitleNode(p, kw) {
    return el('strong', null,
      highlightMatches(p.name, kw),
      p.spec ? el('span', { class: 'dw-prod-spec' }, highlightMatches(' · ' + p.spec, kw)) : null);
  }

  function productTagsNode(p) {
    const tags = productTags(p);
    if (!tags.length) return null;
    return el('div', { class: 'dw-prod-tags' }, tags.map((t) => el('span', { class: 'dw-prod-tag', text: t })));
  }

  // 条码 / SKU / 名称精确匹配：扫码枪输入后回车或失焦时直接命中
  function findExactProduct(raw) {
    const kw = String(raw || '').trim().toLowerCase();
    if (!kw) return null;
    const all = host.getState().products || [];
    const byBarcode = all.find((p) => String(p.barcode || '').trim().toLowerCase() === kw);
    if (byBarcode) return byBarcode;
    const bySku = all.find((p) => String(p.sku || '').trim().toLowerCase() === kw);
    if (bySku) return bySku;
    return all.find((p) => String(p.name || '').trim().toLowerCase() === kw) || null;
  }

  function bumpQuoteSeq(r) {
    r.quoteSeq = (r.quoteSeq || 0) + 1;
    return r.quoteSeq;
  }

  function invalidateRowQuote(r, loading = false) {
    bumpQuoteSeq(r);
    r.quoteRef = '';
    r.priceSource = '';
    r.quoteError = '';
    r.quoteCode = '';
    r.quoteLoading = !!loading;
  }

  function quoteInfoSpec(r) {
    if (r.quoteLoading) return { cls: 'is-loading', text: '报价中…' };
    if (r.quoteError) return { cls: 'is-error', text: '报价失败：' + r.quoteError, error: true };
    if (r.priceMode === 'auto') {
      if (r.priceSource) return { cls: 'is-ok', text: PRICE_SOURCE_LABELS[r.priceSource] || r.priceSource };
      if (r.quoteRef) return { cls: 'is-ok', text: '自动报价' };
      return { cls: '', text: '待报价' };
    }
    return null;
  }

  function renderQuoteInfo(container, s, r) {
    const spec = quoteInfoSpec(r);
    container.replaceChildren();
    container.hidden = !spec;
    container.className = 'dw-quote-info' + (spec && spec.cls ? ' ' + spec.cls : '');
    if (!spec) return;
    container.appendChild(el('span', { text: spec.text, title: r.quoteError || spec.text }));
    if (spec.error) {
      container.appendChild(el('button', {
        type: 'button', class: 'dw-quote-retry', text: '重试',
        onclick: () => { doQuoteForRow(s, r); },
      }));
    }
  }

  // 报价完成后只原地更新这一行的单价 / 小计 / 来源 / 错误，避免整表重绘抢走输入焦点
  function refreshRowQuoteUI(s, r) {
    if (!s || !s.root) return;
    const tr = s.root.querySelector('tr[data-row-id="' + r.rid + '"]');
    if (!tr) return;
    const priceInp = tr.querySelector('input[aria-label="单价"]');
    if (priceInp && r.priceMode === 'auto') priceInp.value = r.price || '';
    const psHost = tr.querySelector('.dw-price-slider-host');
    if (psHost) paintPriceSlider(psHost, s, r, s.root, priceInp, tr.querySelector('[data-dw-quote-info]'));
    const sub = tr.querySelector('[data-dw-subtotal]');
    if (sub) sub.textContent = rowSubtotalText(r);
    const info = tr.querySelector('[data-dw-quote-info]');
    if (info) renderQuoteInfo(info, s, r);
    if (tr._dwPaintCompact) tr._dwPaintCompact();
    if (current === s) refreshTotalText();
  }

  function focusNextRowProduct(s, root, rowIdx, curRow) {
    let next = rowIdx + 1;
    if (next >= s.rows.length) {
      if (s.status !== 'draft' || s.meta.isReturn) {
        // If cannot add new row, go to footer primary button
        const postBtn = s.root && Array.from(s.root.querySelectorAll('.dw-foot-right button')).find(b => b.textContent.includes('过账') || b.textContent.includes('审核'));
        if (postBtn && !postBtn.disabled) { postBtn.focus(); return true; }
        return false;
      }
      s.rows.push(newRow());
      if (isTradeKind(s)) s.activeRowRid = s.rows[s.rows.length - 1].rid;
      renderAll(root);
    } else if (isTradeKind(s) && s.rows[next]) {
      s.activeRowRid = s.rows[next].rid;
      renderAll(root);
    }
    for (let i = next; i < s.rows.length; i++) {
      if (focusCell(root, i, 'input[role="combobox"]')) return true;
    }
    return false;
  }

  function focusRowUnitSlider(root, r) {
    if (!root || !r) return false;
    const tr = root.querySelector('tr[data-row-id="' + r.rid + '"]');
    if (!tr) return false;
    const track = tr.querySelector('.dw-unit-slider');
    if (track) {
      track.focus({ preventScroll: true });
      try { track.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' }); } catch (_) { /* ignore */ }
      return true;
    }
    return focusNextAfterProductQtyOnly(root, r);
  }

  function focusNextAfterProductQtyOnly(root, r) {
    if (!root || !r) return false;
    const tr = root.querySelector('tr[data-row-id="' + r.rid + '"]');
    if (!tr) return false;
    const next = tr.querySelector('input[aria-label="数量"], input[aria-label="实盘数量"], input[aria-label="退货数量"]');
    if (next && !next.disabled) {
      next.focus();
      if (typeof next.select === 'function') next.select();
      return true;
    }
    const nextTr = tr.nextElementSibling;
    const nextProd = nextTr && nextTr.querySelector('input[role="combobox"]');
    if (nextProd && !nextProd.disabled) { nextProd.focus(); return true; }
    return false;
  }

  function focusNextAfterProduct(root, r) {
    // 选完商品后优先落到单位滑块（可用 → 键切换单位，回车/空格跳数量）
    return focusRowUnitSlider(root, r);
  }

  // 行内搜索选品、快速选品弹窗、草稿重算报价共用同一条落行与报价路径
  async function applyProductToRow(s, r, p) {
    if (!s || !r || !p) return r;
    const isReturn = !!s.meta.isReturn;
    const isTrade = s.kind === 'purchase' || s.kind === 'sale';
    const keepAuto = s.kind === 'sale' && r.priceMode === 'auto';
    r.sku = p.sku;
    r.name = p.name || '';
    r.baseUnit = p.unit || '';
    if (!isReturn) { r.units = []; r.unit = ''; r.unitFactor = 1; }
    invalidateRowQuote(r, false);
    r.priceMode = 'manual';
    r.autoPrice = false;
    await hydrateRowProduct(s, r);
    if (isReturn) {
      const origLn = (s.origDoc && (s.origDoc.lines || [])) || [];
      const match = origLn.find((ln) => ln.sku === p.sku);
      if (match) r.price = centsToPriceText(match.unit_price_cents || 0);
    } else if (isTrade) {
      if (s.kind === 'sale') {
        const s1 = p.sale_price_cents || p.min_sale_price_cents || null;
        const ufNow = Number(r.unitFactor) || 1;
        r.price = s1 ? centsToPriceText(Math.round(s1 * ufNow)) : '';
        r.priceMode = 'manual';
        r.autoPrice = false;
        r._priceTag = 's1';
        refreshPromoPriceOption(s, r).catch(() => {});
      } else {
        const refPrice = isAdminUser() ? p.purchase_price_cents : (p.sale_price_cents || null);
        r.price = refPrice ? centsToPriceText(refPrice * (Number(r.unitFactor) || 1)) : '';
        r.priceMode = 'manual';
        r.autoPrice = false;
        r._priceTag = isAdminUser() ? 'cost' : 's1';
      }
    }
    await loadStockForRow(s, r);
    if (s.kind === 'sale' && r.priceMode === 'auto' && r.unit && Number(r.qty) > 0) {
      await doQuoteForRow(s, r);
    }
    return r;
  }

  // ---------------- 单位滑块与数量/单价换算 ----------------
  // 大单位在前：箱/件 最大，盒/包/捆 中包装，袋/瓶/支/条 最小
  function unitSizeRank(u) {
    const map = {
      箱: 100, 件: 95, 筐: 90, 提: 80,
      盒: 70, 包: 65, 捆: 60, 网袋: 55, 打: 58, 排: 57,
      袋: 40, 瓶: 30, 壶: 30, 桶: 28, 罐: 30, 筒: 25, 坛: 25,
      支: 20, 条: 20, 粒: 20, 块: 20, 个: 20, 对: 20, 枚: 20,
      斤: 10, 两: 9,
    };
    return map[u] || 35;
  }

  // 解析规格中「1 个当前单位」对应的内装倍率（相对最小内装单位，用于同名不同 SKU 之间的换算）
  // 例：spec='10袋/件' (unit=件) -> { innerQty: 10, innerUnit: '袋', containerQtyPer: 10 }
  // 对 1袋=10条、1件=10袋 这类同名规格，先把同一商品名下各级单位的「内装容量」建起来，再统一折算到最小单位
  function specInnerInfo(name, unit, spec) {
    const s = String(spec || '').trim();
    const m = s.match(/^(\d+)\s*([^/]+)\s*\/\s*(.+)$/);
    if (m) {
      const n = Number(m[1]);
      const innerL = m[2].trim();
      const outerL = m[3].trim();
      return { n, innerL, outerL };
    }
    const m2 = s.match(/^(\d+)([^\d/]+)$/);
    if (m2) return { n: Number(m2[1]), innerL: m2[2].trim(), outerL: unit };
    return null;
  }

  // 构建统一基准：每个单位对应多少「最小零售包装单位」(例如 1件=10袋, 1袋=1袋 -> 件基准系数=10, 袋基准系数=1)
  function buildUnifiedUnitItems(s, r) {
    const allP = (host.getState && host.getState().products) || [];
    const curProd = allP.find((x) => x.sku === r.sku) || { sku: r.sku, unit: r.unit || r.baseUnit, name: r.name };
    // Same-name product group (for sibling packages) + explicit trade_units on current SKU
    const groupProds = allP.filter((x) => x.name === r.name && x.unit);
    if (!groupProds.some((x) => x.sku === curProd.sku)) groupProds.unshift(curProd);

    // 1. Compute each SKU's base_unit conversion to the smallest inner unit label via its spec (e.g. '10袋/件' -> 1件=10袋)
    // Label graph: outerLabel -> n * innerLabel
    const labelEdges = []; // [fromLabel, toLabel, mult]
    for (const gp of groupProds) {
      const info = specInnerInfo(gp.name, gp.unit, gp.spec);
      if (info && info.n > 0 && info.innerL && info.outerL && info.innerL !== info.outerL) {
        labelEdges.push([info.outerL, info.innerL, info.n]);
        labelEdges.push([info.innerL, info.outerL, 1 / info.n]);
      }
    }
    // Find innermost label (lowest rank, or most incoming references)
    const labels = Array.from(new Set(labelEdges.flatMap(([a, b]) => [a, b]).concat(groupProds.map((x) => x.unit))));
    let anchorLabel = labels.slice().sort((a, b) => unitSizeRank(a) - unitSizeRank(b))[0] || curProd.unit;
    // Distance from label L to anchorLabel
    function distToAnchor(fromL) {
      const dist = { [fromL]: 1 };
      const q = [fromL];
      while (q.length) {
        const cur = q.shift();
        for (const [a, b, m] of labelEdges) {
          if (a !== cur) continue;
          const nd = dist[cur] * m;
          if (dist[b] === undefined || dist[b] < nd) { dist[b] = nd; q.push(b); }
        }
      }
      return dist[anchorLabel] || 1;
    }
    // factor per label relative to anchorLabel
    const labelFactor = {};
    for (const l of labels) labelFactor[l] = distToAnchor(l);

    // 2. Build options list
    // Priority A: trade_units on current SKU (base_unit = curProd.unit, unit_factor is relative to curProd.unit)
    const packUnits = (r.units || []).filter((u) => u && u.unit && u.active !== false);
    const items = [];
    const seenKey = new Set();

    if (packUnits.length > 1) {
      // Same SKU multi-pack: anchorLabel for factor should just use base-unit multiples (1 base unit = unit_factor)
      for (const u of packUnits) {
        const k = 'u:' + u.unit;
        if (seenKey.has(k)) continue;
        seenKey.add(k);
        items.push({
          key: 'same:' + u.unit, kind: 'same', label: u.unit, unit: u.unit, sku: r.sku,
          unitFactor: Number(u.unit_factor) || 1, // relative to r.baseUnit
          factor: Number(u.unit_factor) || 1,     // relative to current baseUnit (anchor unit for same-SKU)
          product: curProd,
        });
      }
    } else {
      // Current SKU has only base unit: merge same-name sibling SKUs whose units differ
      // Reference scale: how many anchorLabel inside 1 unit of current product
      const curBaseL = curProd.unit || r.baseUnit || r.unit;
      const curLabelScale = labelFactor[curBaseL] || 1; // 1 base unit of current SKU = curLabelScale anchorLabel units
      // Anchor measure for this group = anchorLabel
      const addItem = (prod, factorToAnchor, unitFactorToBase) => {
        const k = prod.sku + ':' + prod.unit;
        if (seenKey.has(k)) return;
        // Avoid duplicate unit label from different SKUs (prefer the cheaper/pack one or first)
        if (items.some((x) => x.unit === prod.unit)) return;
        seenKey.add(k);
        items.push({
          key: (prod.sku === r.sku ? 'same:' : 'sku:') + prod.sku + ':' + prod.unit,
          kind: prod.sku === r.sku ? 'same' : 'sibling',
          label: prod.unit, unit: prod.unit, sku: prod.sku,
          unitFactor: unitFactorToBase, // relative to THIS SKU's own base unit
          factor: factorToAnchor,       // relative to shared anchor unit (smallest inner pack)
          product: prod,
        });
      };
      addItem(curProd, curLabelScale, 1);
      for (const gp of groupProds) {
        if (gp.sku === curProd.sku) continue;
        const gf = labelFactor[gp.unit] || 1;
        addItem(gp, gf, 1);
      }
    }
    items.sort((a, b) => (b.factor - a.factor) || (unitSizeRank(b.unit) - unitSizeRank(a.unit)));
    return items;
  }

  function getCurrentRowMeasureFactor(items, r) {
    // For 'same' SKU items, r.unitFactor is relative to baseUnit (same as item.unitFactor).
    // For 'sibling' SKU items, r.unitFactor is relative to sibling's baseUnit and item.factor is relative to anchor.
    const bySame = items.find((x) => x.kind === 'same' && x.unit === r.unit && x.sku === r.sku);
    if (bySame) return Number(r.unitFactor) || Number(bySame.factor) || 1;
    const bySibling = items.find((x) => x.kind === 'sibling' && x.sku === r.sku && x.unit === r.unit);
    if (bySibling) return Number(bySibling.factor) || Number(r.unitFactor) || 1;
    // Fallback by factor
    const byFactor = items.find((x) => Math.abs(Number(x.factor) - (Number(r.unitFactor) || 1)) < 1e-6);
    return byFactor ? Number(byFactor.factor) : (Number(r.unitFactor) || 1);
  }

  function buildRowUnitItems(s, r) {
    return buildUnifiedUnitItems(s, r);
  }

  function formatQtyNum(n) {
    if (!Number.isFinite(n)) return '0';
    if (Math.abs(n - Math.round(n)) < 1e-6) return String(Math.round(n));
    return String(Math.round(n * 100) / 100);
  }

  // 实时换算提示：当前数量折合其它单位是多少
  function qtyEquivText(s, r) {
    if (!r.sku || !r.unit) return '';
    const items = buildUnifiedUnitItems(s, r);
    if (items.length <= 1) return '';
    const curMeasure = getCurrentRowMeasureFactor(items, r);
    const qty = Number(r.qty);
    if (!Number.isFinite(qty) || qty <= 0) return '';
    // Total in anchor measure units = qty * curMeasure (where curMeasure is in current SKU base units for same-SKU; to keep exact consistency
    // curMeasure for 'same' uses base unit scale = unitFactor. For sibling it is relative to its own base unit (1) times anchor factor.
    // Note: same-SKU r.unitFactor is relative to r.baseUnit; for current item in same-SKU list, item.factor === r.unitFactor.
    const curItem = items.find((x) => (x.kind === 'same' && x.unit === r.unit && x.sku === r.sku) || (x.kind === 'sibling' && x.sku === r.sku && x.unit === r.unit));
    const unitMeasure = curItem ? Number(curItem.factor) || curMeasure : curMeasure;
    const innerQty = qty * unitMeasure;
    const others = items.filter((x) => Math.abs(x.factor - unitMeasure) > 1e-9).slice(0, 3);
    if (!others.length) return '';
    const parts = others.map((x) => {
      const v = innerQty / x.factor;
      const str = Math.abs(v - Math.round(v)) < 1e-6 ? String(Math.round(v)) : (Math.abs(v - Math.round(v * 10) / 10) < 0.001 ? String(Math.round(v * 10) / 10) : ('≈' + (Math.round(v * 100) / 100)));
      return str + x.label;
    });
    return '= ' + parts.join(' · ');
  }

  async function switchRowUnit(s, r, item, root, silent = false, keepFocusOnSlider = false) {
    if (!s || !r || !item || s.status !== 'draft' || s.saving) return;
    const items = buildUnifiedUnitItems(s, r);
    r._prevSwitchTag = r._priceTag || 's1';
    const oldQty = Number(r.qty) || 0;
    const oldPriceY = Number(r.price) || 0;
    const oldItem = items.find((x) => (x.kind === 'same' && x.unit === r.unit && x.sku === r.sku) || (x.kind === 'sibling' && x.sku === r.sku && x.unit === r.unit));
    // Determine multiplier in anchor units for current row:
    const curAnchorFactor = oldItem ? Number(oldItem.factor) || 1 : (Number(r.unitFactor) || 1);
    const newAnchorFactor = Number(item.factor) || 1;
    const ratio = newAnchorFactor / curAnchorFactor; // how much quantity multiplier: old qty in new units = oldQty * curAnchorFactor / newAnchorFactor

    if (!silent && item.unit === r.unit && (item.kind === 'same' || item.sku === r.sku)) return;

    if (item.kind === 'same') {
      const newFactor = Number(item.factor) || 1;
      if (oldQty > 0) {
        // Both same-SKU factor are relative to r.baseUnit, so ratio = item.factor / curItemFactor
        const curSameFactor = oldItem && oldItem.kind === 'same' ? Number(oldItem.factor) || 1 : (Number(r.unitFactor) || 1);
        const rawQ = (oldQty * curSameFactor) / newFactor;
        r.qty = String(Math.max(1, Math.round(rawQ)));
      }
      r.unit = item.unit;
      r.unitFactor = newFactor;
      const tierTag = r._priceTag || 's1';
      if (tierTag !== 'temp') {
        // 当前在设定价格档位上：切换单位后保持该档位（如一价→二价仍是二价，售价仍是售价），重算新单位下的档位价
        r._priceTag = tierTag;
        const tierOpt = buildPriceOptions(s, r).find((o) => o.key === tierTag && o.cents != null);
        if (tierOpt) {
          r.price = priceYuanFmt(tierOpt.cents);
        } else if (oldPriceY > 0) {
          const curSameFactor = oldItem && oldItem.kind === 'same' ? Number(oldItem.factor) || 1 : (Number(r.unitFactor) || 1);
          r.price = centsToPriceText(Math.max(1, Math.round(oldPriceY * 100 * newFactor / curSameFactor)));
        }
      } else if (oldPriceY > 0) {
        // 临时价状态切单位：按比例换算临时价，但标签保持临时价不变
        const curSameFactor = oldItem && oldItem.kind === 'same' ? Number(oldItem.factor) || 1 : (Number(r.unitFactor) || 1);
        r.price = centsToPriceText(Math.max(1, Math.round(oldPriceY * 100 * newFactor / curSameFactor)));
      }
      invalidateRowQuote(r, false);
      await loadStockForRow(s, r);
      if (s.kind === 'sale' && r.priceMode === 'auto') await doQuoteForRow(s, r);
    } else if (item.kind === 'sibling' && item.product) {
      // Cross SKU switch: inner physical quantity = oldQty * curSameFactor(relative to current SKU base)
      // oldItem.factor is in anchor units per 1 old unit; item.factor is in anchor units per 1 new unit.
      // So newQty = oldQty * (oldItem.factor / item.factor)!
      const rawNewQty = oldQty > 0 ? (oldQty * curAnchorFactor / newAnchorFactor) : 1;
      const nextQtyStr = String(Math.max(1, Math.round(rawNewQty)));
      // Save manual price scaled proportionally BEFORE applyProductToRow overwrites r.price
      const scaledPriceCents = oldPriceY > 0 ? Math.max(1, Math.round(oldPriceY * 100 * newAnchorFactor / curAnchorFactor)) : null;
      r._inUnitDefault = true;
      try { await applyProductToRow(s, r, item.product); } finally { r._inUnitDefault = false; }
      r.unit = item.unit;
      const uRow = (r.units || []).find((u) => u.unit === r.unit);
      r.unitFactor = uRow ? Number(uRow.unit_factor || 1) : 1;
      r.qty = nextQtyStr;
      const savedTag = r._prevSwitchTag || r._priceTag;
      // applyProductToRow reset tag to s1; restore selected price tier on the new package if available
      const newOpts = buildPriceOptions(s, r);
      const keepOpt = savedTag && savedTag !== 'temp' ? newOpts.find((o) => o.key === savedTag && o.cents != null) : null;
      if (keepOpt) {
        r._priceTag = keepOpt.key;
        r.price = priceYuanFmt(keepOpt.cents);
      } else if (scaledPriceCents !== null) {
        r._priceTag = savedTag || 's1';
        r.price = centsToPriceText(scaledPriceCents);
      }
      invalidateRowQuote(r, false);
      if (s.kind === 'sale' && r.priceMode === 'auto') await doQuoteForRow(s, r);
    }

    if (silent) return;
    patchRowUnitDomInPlace(s, r, item.key, !!keepFocusOnSlider);
  }

  // 原地更新当前行的单位按钮选中态、数量、单价、小计与换算提示（不整表重绘，焦点不丢，连续按 → 极顺滑）
  function patchRowUnitDomInPlace(s, r, preferredKey, keepFocusOnSlider) {
    const root = s.root || document;
    const tr = root.querySelector('tr[data-row-id="' + r.rid + '"]');
    if (!tr) { renderAll(s.root); return; }
    const track = tr.querySelector('.dw-unit-slider');
    const hadFocusOnTrack = track && (document.activeElement === track || track.contains(document.activeElement));

    if (track) {
      // Rebuild buttons in place so newly unlocked unit sets also appear
      const items = buildUnifiedUnitItems(s, r);
      track.replaceChildren();
      for (const it of items) {
        const isActive = (it.unit === r.unit && (it.kind === 'same' || it.sku === r.sku)) || (it.key === preferredKey && it.unit === r.unit);
        const btn = el('button', {
          type: 'button',
          class: 'dw-unit-seg' + (it.unit === r.unit ? ' is-active' : ''),
          role: 'radio',
          'aria-checked': String(it.unit === r.unit),
          tabindex: '-1',
          disabled: s.saving,
          title: it.kind === 'same' ? `单位 ${it.label}（按 → 切下一档，← 切上一档，回车确认）` : `切换为同品名包装：${it.product.name}`,
          'data-dw-unit-btn': it.key,
          onclick: (e) => {
            e.preventDefault();
            e.stopPropagation();
            const tb = tr.querySelector('.dw-unit-slider');
            if (tb) tb.focus({ preventScroll: true });
            switchRowUnit(s, r, it, root, false, true).catch((err) => notify((err && err.message) || '切换单位失败', true));
          },
        }, it.label);
        track.appendChild(btn);
      }
      const activeBtn = track.querySelector('.dw-unit-seg.is-active');
      if (activeBtn && typeof activeBtn.scrollIntoView === 'function') {
        try { activeBtn.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' }); } catch (_) { /* ignore */ }
      }
      if (keepFocusOnSlider || hadFocusOnTrack) track.focus({ preventScroll: true });
    }

    // Quantity, price, subtotal, hints in place
    const qtyInp = tr.querySelector('input[aria-label="数量"]');
    if (qtyInp) qtyInp.value = r.qty;
    const priceInp = tr.querySelector('input[aria-label="单价"]');
    if (priceInp && r.priceMode !== 'auto') priceInp.value = r.price || '';
    const sub = tr.querySelector('[data-dw-subtotal]');
    if (sub) sub.textContent = rowSubtotalText(r);
    const hint = tr.querySelector('.dw-qty-equiv');
    if (hint) hint.textContent = qtyEquivText(s, r);
    refreshTotalText();
    const pHost = tr.querySelector('.dw-price-slider-host');
    if (pHost) paintPriceSlider(pHost, s, r, root, priceInp, tr.querySelector('[data-dw-quote-info]'));

    // Update product sub-row hint & stock text minimally (paint name line if needed)
    const subHintEl = tr.querySelector('.dw-cell-sub');
    if (subHintEl && r.name) {
      const parts = [r.sku];
      if (Number(r.unitFactor) > 1) parts.push(`1 ${r.unit} = ${r.unitFactor} ${r.baseUnit}`);
      subHintEl.dataset.unitPart = parts.slice(1).join('');
    }
  }

  async function cycleRowUnitByKey(s, r, dir, root) {
    if (!s || !r || s.status !== 'draft' || s.saving || !r.sku) return;
    const items = buildUnifiedUnitItems(s, r);
    if (items.length <= 1) {
      // Only one unit available: ArrowDown or Enter moves to quantity
      return;
    }
    let curIdx = items.findIndex((it) => it.unit === r.unit && (it.kind === 'same' || it.sku === r.sku));
    if (curIdx < 0) curIdx = 0;
    let nextIdx;
    if (dir === 'first') nextIdx = 0;
    else if (dir === 'last') nextIdx = items.length - 1;
    else nextIdx = Math.max(0, Math.min(items.length - 1, curIdx + dir));
    if (nextIdx === curIdx) {
      // At edge: flash subtle feedback via class? Keep focus on track, do nothing
      const tr = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
      const t = tr && tr.querySelector('.dw-unit-slider');
      if (t) { t.classList.remove('dw-slider-bump'); void t.offsetWidth; t.classList.add('dw-slider-bump'); }
      return;
    }
    await switchRowUnit(s, r, items[nextIdx], root, false, true);
  }

  function buildUnitSlider(s, r, root, editable) {
    const wrap = el('div', { class: 'dw-unit-slider-wrap' });
    const track = el('div', {
      class: 'dw-unit-slider dw-seg-track', role: 'radiogroup', tabindex: r.sku && editable ? '0' : '-1',
      'aria-label': '单位切换滑块（左右方向键切换单位，回车或空格确认）',
      title: '按 → 换小单位、按 ← 换大单位、回车或空格跳到数量输入',
      onkeydown: (ev) => {
        if (s.status !== 'draft' || s.saving || !editable) return;
        if (ev.key === 'ArrowRight' || ev.key === 'ArrowDown') {
          ev.preventDefault();
          if (ev.key === 'ArrowDown') { focusNextAfterProductQtyOnly(root, r); return; }
          cycleRowUnitByKey(s, r, 1, root).catch((e) => notify(e.message || String(e), true));
        } else if (ev.key === 'ArrowLeft') {
          ev.preventDefault();
          cycleRowUnitByKey(s, r, -1, root).catch((e) => notify(e.message || String(e), true));
        } else if (ev.key === 'Home') {
          ev.preventDefault(); cycleRowUnitByKey(s, r, 'first', root).catch(() => {});
        } else if (ev.key === 'End') {
          ev.preventDefault(); cycleRowUnitByKey(s, r, 'last', root).catch(() => {});
        } else if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          focusNextAfterProductQtyOnly(root, r);
        }
      },
      onfocus: () => {
        track.classList.add('is-keyboard-focus');
        // When keyboard enters track via Tab, make sure children radios are not separately tabbed (roving tabindex)
      },
      onblur: () => { track.classList.remove('is-keyboard-focus'); },
    });
    const items = r.sku ? buildUnifiedUnitItems(s, r) : [];
    if (!items.length) {
      track.appendChild(el('span', { class: 'dw-unit-empty', text: r.unit || '—' }));
    } else {
      for (const it of items) {
        const isActive = (it.kind === 'same' && it.unit === r.unit && it.sku === r.sku) || (it.kind === 'sibling' && it.unit === r.unit && it.sku === r.sku);
        const btn = el('button', {
          type: 'button',
          class: 'dw-unit-seg dw-seg-btn' + (isActive ? ' is-active' : ''),
          role: 'radio',
          'aria-checked': String(isActive),
          tabindex: '-1',
          disabled: !editable || s.saving,
          title: it.kind === 'same'
            ? `单位 ${it.label}`
            : `切换为同品名包装：${it.product.name}（${it.product.unit}）`,
          'data-dw-unit-btn': it.key,
          onclick: (e) => {
            e.preventDefault();
            e.stopPropagation();
            switchRowUnit(s, r, it, root, false, true).catch((err) => notify((err && err.message) || '切换单位失败', true));
          },
        }, it.label);
        track.appendChild(btn);
      }
    }
    if (s.kind === 'purchase' || s.kind === 'sale') {
      const addBtn = el('button', {
        type: 'button',
        class: 'dw-unit-add',
        title: '新增包装单位与换算倍率（如 1件 = 40包）',
        'aria-label': '新增包装单位换算',
        disabled: !editable || !r.sku,
        text: '＋换算',
        onclick: (e) => {
          e.preventDefault();
          e.stopPropagation();
          openUnitFactorModal(s, r, items, root);
        },
      });
      wrap.classList.add('has-add');
      wrap.append(track, addBtn);
    } else {
      wrap.appendChild(track);
    }
    return wrap;
  }

  function openUnitFactorModal(s, r, currentItems, root) {
    if (!r.sku) { notify('请先选择商品，再添加包装换算单位', true); return; }
    const pInfo = (host.getState().products || []).find((p) => p.sku === r.sku) || {};
    const curBase = r.baseUnit || r.unit || '件';

    // Parse inner unit from spec like '12瓶/件' or '10袋/件' for smart prefill
    let preInnerUnit = '';
    let preCount = '';
    const sm = String(pInfo.spec || '').match(/^(\d+)\s*([^\d/]+)\s*\//);
    if (sm && Number(sm[1]) >= 2) {
      preCount = sm[1];
      preInnerUnit = sm[2].trim();
    } else {
      const sm2 = String(pInfo.spec || '').match(/^1\*(\d+)(.*)$/);
      if (sm2 && Number(sm2[1]) >= 2) { preCount = sm2[1]; preInnerUnit = (sm2[2] || '').trim(); }
    }
    if (!preInnerUnit || preInnerUnit === curBase) {
      preInnerUnit = unitSizeRank('包') < unitSizeRank(curBase) ? '包' : '箱';
    }
    if (!preCount) preCount = '12';

    const leftInp = el('input', { class: 'input dw-ratio-unit-inp', type: 'text', value: curBase, maxlength: '8', list: 'dwRatioUnitList', 'aria-label': '左边的单位' });
    const rightInp = el('input', { class: 'input dw-ratio-unit-inp', type: 'text', value: preInnerUnit, maxlength: '8', list: 'dwRatioUnitList', 'aria-label': '右边的单位' });
    const numInp = el('input', { class: 'input dw-ratio-num-inp', type: 'number', min: '2', step: '1', value: preCount, 'aria-label': '每份的个数' });
    const datalist = el('datalist', { id: 'dwRatioUnitList' },
      ['箱', '件', '盒', '包', '袋', '瓶', '支', '条', '桶', '提'].map((u) => el('option', { value: u })));

    const errEl = el('div', { class: 'dw-ratio-error', hidden: true, role: 'alert' });
    const hintBox = el('div', { class: 'dw-ratio-hint' });
    let busy = false;

    // Helper: rank of a unit label (default 件 -> 95)
    const rk = (u) => unitSizeRank(u.trim());

    function updatePreview() {
      const lu = leftInp.value.trim() || '?';
      const ru = rightInp.value.trim() || '?';
      const n = numInp.value || '?';
      const biggerLeft = rk(lu) >= rk(ru);
      const orderHint = biggerLeft
        ? `保存后滑块顺序（大→小）：${lu} → ${ru}`
        : `已按大小自动排好滑块顺序（大→小）：${ru}（大） → ${lu}（小）`;
      hintBox.replaceChildren(
        el('div', { class: 'dw-ratio-hint-line', text: `单位含义：1 ${lu} = ${n} ${ru}` }),
        el('div', { class: 'dw-ratio-hint-sub', text: orderHint }));
    }
    leftInp.addEventListener('input', updatePreview);
    rightInp.addEventListener('input', updatePreview);
    numInp.addEventListener('input', updatePreview);
    updatePreview();

    const close = () => { back.remove(); document.removeEventListener('keydown', onKey, true); };
    function showErr(msg) { errEl.textContent = msg; errEl.hidden = !msg; }

    async function submit() {
      if (busy) return;
      showErr('');
      const lu = leftInp.value.trim();
      const ru = rightInp.value.trim();
      const n = parseInt(numInp.value || '0', 10);
      if (!lu || !ru) { showErr('请把两边的单位都填完整'); return; }
      if (lu === ru) { showErr('两边的单位不能一样（例如左边填「件」，右边填「包」）'); return; }
      if (!Number.isInteger(n) || n < 2) { showErr('每份个数请填大于等于 2 的整数（例如 8 或 40）'); numInp.focus(); return; }

      // Normalize so left is the BIGGER unit in the equation (e.g. user typed 1包 = ...? if right rank bigger, swap equation cleanly)
      let eqLeft = lu, eqRight = ru, eqCount = n;
      if (rk(lu) < rk(ru)) {
        // User typed e.g. left=包, right=件, count=8 -> they meant 1件 = 8包? Don't silently invert math unless explicit!
        // In our formula we always interpret 1 [left] = [count] [right] literally. Never swap numbers silently.
        void 0;
      }

      // Call backend save_pack_ratio with literal 1 left = count right, normalized so bigger container comes first in API semantics:
      // API accepts:
      //   - left=bigger, right=current base (adds left as trade_unit factor=count)
      //   - left=current base, right=smaller (re-bases product to smaller right unit and sets left trade_unit factor=count)
      // For arbitrary equation 1 eqLeft = count eqRight:
      //   if eqLeft == base unit -> matches Case 2 directly
      //   if eqRight == base unit -> matches Case 1 directly (need eqLeft > eqRight in meaning; API checks base unit equality, not rank)
      //   if NEITHER equals current base -> ask to anchor to current base
      let apiLeft = eqLeft, apiRight = eqRight;
      if (eqLeft !== curBase && eqRight !== curBase) {
        showErr(`当前商品库存是按「${curBase}」记的。请加与「${curBase}」直接相关的换算（如「1件 = ${n}${curBase}」或「1${curBase} = ${n}包」），其中一边必须是「${curBase}」。`);
        return;
      }

      busy = true;
      okBtn.disabled = true;
      okBtn.textContent = '正在保存…';
      try {
        const res = await host.action('save_pack_ratio', {
          sku: r.sku, left_unit: apiLeft, right_unit: apiRight, count: n,
          request_id: host.uuid(),
        });
        const msg = (res.data && res.data.ok_message) || '换算已保存';
        // Re-fetch product info and trade units for this row (and if base_unit changed, update r.baseUnit & r.units)
        const uRes = await host.action('list_product_units', { sku: r.sku });
        r.units = uRes.data.items || [];
        r.baseUnit = uRes.data.base_unit || r.baseUnit || curBase;
        // Reload product info from host state (server state refresh to keep products array's unit consistent)
        if (typeof host.refresh === 'function') await host.refresh();
        close();
        // If r.unit no longer exists or r.baseUnit changed, pick the biggest unit by default (大单位优先)
        const items = buildRowUnitItems(s, r);
        const targetUnit = items.some((it) => it.unit === r.unit) ? r.unit : (items[0] ? items[0].unit : r.baseUnit);
        const match = items.find((it) => it.unit === targetUnit && (it.kind === 'same' || it.sku === r.sku)) || items[0];
        if (match) {
          const refreshFound = (r.units || []).find((u) => u.unit === r.unit);
          if (refreshFound) r.unitFactor = Number(refreshFound.unit_factor) || 1;
          await switchRowUnit(s, r, match, root);
        }
        if (s.root || root) renderAll(s.root || root);
        notify(msg);
      } catch (err) {
        showErr((err && err.message) || '保存包装换算失败');
        busy = false;
        okBtn.disabled = false;
        okBtn.textContent = '保存并切换';
      }
    }

    const okBtn = el('button', { type: 'button', class: 'btn btn-primary dw-ratio-save-btn', text: '保存并切换', onclick: () => { submit(); } });
    const cancelBtn = el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: close });

    // Quick preset buttons: fill common patterns based on current base unit
    const presetBar = el('div', { class: 'dw-ratio-presets' },
      el('span', { class: 'dw-ratio-preset-label', text: '快速填入：' }),
      el('button', { type: 'button', class: 'dw-chip', text: '1件 = 40包', onclick: () => { leftInp.value = '件'; rightInp.value = '包'; numInp.value = '40'; updatePreview(); } }),
      el('button', { type: 'button', class: 'dw-chip', text: '1件 = 12瓶', onclick: () => { leftInp.value = '件'; rightInp.value = '瓶'; numInp.value = '12'; updatePreview(); } }),
      el('button', { type: 'button', class: 'dw-chip', text: '1箱 = 10件', onclick: () => { leftInp.value = '箱'; rightInp.value = curBase === '箱' ? '件' : curBase; numInp.value = '10'; updatePreview(); } }),
    );

    const box = el('div', { class: 'modal dw-ratio-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'dw-ratio-title' },
      el('div', { class: 'dw-ratio-head' },
        el('div', null,
          el('h3', { id: 'dw-ratio-title', text: '添加单位换算' }),
          el('p', { class: 'dw-ratio-sub', text: `${r.name} · 库存基础单位「${curBase}」` })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', text: '×', onclick: close })),
      el('div', { class: 'dw-ratio-body' },
        el('div', { class: 'dw-ratio-equation' },
          el('span', { class: 'dw-ratio-one', text: '1' }),
          leftInp,
          el('span', { class: 'dw-ratio-eq', text: '=' }),
          numInp,
          rightInp),
        presetBar,
        hintBox,
        errEl,
        el('p', { class: 'dw-ratio-footnote', text: '提示：单位滑块会自动按「大包装 → 小包装」排列。例如上面写 1 件 = 8 包，保存后滑块显示 [件] [包]，默认选大件，切换时数量和单价自动换算。' })),
      el('div', { class: 'dw-ratio-foot' }, cancelBtn, okBtn),
      datalist);

    const back = el('div', { class: 'dw-confirm-backdrop dw-ratio-backdrop' }, box);
    back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
    function onKey(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); }
      if (ev.key === 'Enter' && ev.target.tagName === 'INPUT') { ev.preventDefault(); submit(); }
    }
    document.body.appendChild(back);
    document.addEventListener('keydown', onKey, true);
    setTimeout(() => { numInp.focus(); numInp.select(); }, 0);
  }

  // 单价显示去掉小数尾零：18.85 → 18.85，18.80 → 18.8，18.00 → 18
  function trimYuanZeros(text) {
    const t = String(text == null ? '' : text);
    return t.indexOf('.') >= 0 ? t.replace(/0+$/, '').replace(/\.$/, '') : t;
  }
  function centsToPriceText(cents) {
    if (cents == null || !Number.isFinite(Number(cents))) return '';
    return trimYuanZeros((Number(cents) / 100).toFixed(2));
  }

  // ---------------- 价格滑块（设定价格一键切换 + 临时价） ----------------
  function priceYuanFmt(cents) {
    if (typeof cents !== 'number' || !Number.isFinite(cents) || cents <= 0) return '';
    return centsToPriceText(cents);
  }

  // 构建该商品在当前单位下的价格滑块候选（支持档案 4 档价格 + 报价单匹配价）
  // 同时兼容同品名其它包装 SKU 的价格按比例折算到当前 SKU 的当前单位？不，直接取当前商品档案价 × 单位倍率
  // ---------------- 价格滑块：三售价 + 进价(仅管理员) + 临时/活动价 ----------------
  // ---------------- 价格滑块（售价/二价/最低固定显示，进价仅管理员，默认售价，改动跳临时价/活动价） ----------------
  function priceYuanFmt(cents) {
    if (typeof cents !== 'number' || !Number.isFinite(cents) || cents <= 0) return '';
    return centsToPriceText(cents);
  }

  function isAdminUser() {
    const st = host.getState ? host.getState() : null;
    const u = (st && st.user) || null;
    return !!(u && u.role === 'admin');
  }

  function unitScaledCents(baseCents, r) {
    if (typeof baseCents !== 'number' || !Number.isFinite(baseCents) || baseCents <= 0) return null;
    const uf = Number(r.unitFactor) || 1;
    return Math.max(1, Math.round(baseCents * uf));
  }

  function priceShortBadge(cents) {
    if (typeof cents !== 'number' || !Number.isFinite(cents) || cents <= 0) return '';
    return centsToPriceText(cents);
  }

  function buildPriceOptions(s, r) {
    const allP = (host.getState && host.getState().products) || [];
    const prod = allP.find((x) => x.sku === r.sku) || {};
    const opts = [
      { key: 's1', label: '售价', cents: unitScaledCents(prod.sale_price_cents, r), hint: prod.sale_price_cents ? '销售一价（默认售价）' : '档案未设置销售一价（点「编辑资料」可填）' },
      { key: 's2', label: '二价', cents: unitScaledCents(prod.sale_price2_cents, r), hint: prod.sale_price2_cents ? '销售二价' : '档案未设置销售二价' },
      { key: 'min', label: '最低', cents: unitScaledCents(prod.min_sale_price_cents, r), hint: prod.min_sale_price_cents ? '最低售价' : '档案未设置最低售价' },
    ];
    if (typeof r._promoPriceCents === 'number' && r._promoPriceCents > 0) {
      opts.push({ key: 'act', label: '活动价', cents: r._promoPriceCents, hint: '促销 / 活动价（价格体系计算）' });
    }
    if (isAdminUser()) {
      opts.push({ key: 'cost', label: '进价', cents: unitScaledCents(prod.purchase_price_cents, r), hint: prod.purchase_price_cents ? '参考进价（仅管理员可见）' : '档案未设置进价' });
    }
    return opts;
  }

  function priceTagForCents(s, r, cents) {
    if (cents == null) return 'temp';
    for (const o of buildPriceOptions(s, r)) {
      if (o.cents != null && o.cents === cents) return o.key;
    }
    return 'temp';
  }

  function applyPriceOption(s, r, opt, root, priceInp, quoteInfo) {
    if (!opt || opt.cents == null || opt.cents <= 0) return;
    if (opt.key === 'cost' && !isAdminUser()) return;
    r.price = priceYuanFmt(opt.cents);
    r.priceMode = 'manual';
    r.autoPrice = false;
    r._priceTag = opt.key;
    invalidateRowQuote(r, false);

    const tr = (s.root || root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
    const pIn = tr ? (tr.querySelector('input[aria-label="单价"]') || priceInp) : priceInp;
    if (pIn) pIn.value = r.price;
    if (tr) {
      const sub = tr.querySelector('[data-dw-subtotal]');
      if (sub) sub.textContent = rowSubtotalText(r);
      const qi = tr.querySelector('[data-dw-quote-info]') || quoteInfo;
      if (qi) renderQuoteInfo(qi, s, r);
      const hostEl = tr.querySelector('.dw-price-slider-host');
      if (hostEl) paintPriceSlider(hostEl, s, r, root, pIn, qi);
      if (tr._dwPaintCompact) tr._dwPaintCompact();
    } else if (s.root) {
      renderAll(s.root);
    }
    refreshTotalText();
  }

  function paintPriceSlider(container, s, r, root, priceInp, quoteInfo) {
    if (!container || !r.sku) { if (container) container.hidden = true; return; }
    container.hidden = false;
    const opts = buildPriceOptions(s, r);
    const curCents = r.price !== '' && r.price != null && Number.isFinite(Number(r.price)) ? Math.round(Number(r.price) * 100) : null;
    if (!r._priceTag) r._priceTag = 's1';
    let tag = r._priceTag;
    if (tag !== 'temp') {
      const curOpt = opts.find((o) => o.key === tag);
      if (!curOpt || curOpt.cents == null || (tag === 'cost' && !isAdminUser())) {
        tag = 's1';
        r._priceTag = 's1';
      }
    }

    // The bar IS the segmented track (matches unit slider track visually)
    const bar = el('div', { class: 'dw-price-slider dw-seg-track', role: 'radiogroup', 'aria-label': '价格滑块（左边可手输价格，右边点击切换设定售价）' });

    // Embed the actual price input as the leftmost segment inside the track!
    if (priceInp && priceInp !== bar.querySelector('input.dw-price-inp')) {
      bar.appendChild(priceInp);
      // ensure input stays bound to row even if re-parented (listeners are on the node itself so preserved)
    } else if (priceInp) {
      bar.appendChild(priceInp);
    }
    for (const o of opts) {
      const disabled = o.cents == null || o.cents <= 0 || s.status !== 'draft' || s.saving;
      const on = !disabled && tag === o.key && tag !== 'temp';
      bar.appendChild(el('button', {
        type: 'button',
        class: 'dw-price-seg dw-seg-btn' + (on ? ' is-active' : '') + (o.cents == null ? ' is-unset' : ''),
        role: 'radio',
        'aria-checked': String(!!on),
        disabled,
        title: o.hint + (o.cents != null ? `（当前单位 ¥${priceYuanFmt(o.cents)}）` : '') + ' · 点击切到此设定价格',
        tabindex: '-1',
        'data-dw-price-btn': o.key,
        onclick: (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          applyPriceOption(s, r, o, root, priceInp, quoteInfo);
        },
      },
        el('span', { class: 'dw-price-seg-lbl', text: o.label }),
        o.cents != null ? el('span', { class: 'dw-price-seg-val', text: priceShortBadge(o.cents) }) : null));
    }

    // 临时价段（点击不直接变临时价，只聚焦左侧输入框让你敲数字）
    const tempOn = tag === 'temp';
    bar.appendChild(el('button', {
      type: 'button',
      class: 'dw-price-seg dw-seg-btn dw-price-seg-temp' + (tempOn ? ' is-active' : ''),
      title: tempOn ? `当前为手输临时价 ¥${priceYuanFmt(curCents)}（点上方设定售价按钮切回标准售价）` : '临时价：在左侧单价格手输数字即成为临时价',
      tabindex: '-1',
      'data-dw-price-btn': 'temp',
      onclick: (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const inpInBar = bar.querySelector('input.dw-price-inp') || priceInp;
        if (inpInBar) { inpInBar.focus({ preventScroll: true }); inpInBar.select(); }
      },
    }, tempOn && curCents != null ? `临 ${priceShortBadge(curCents)}` : '临时价'));

    container.replaceChildren(bar);
  }

  // 按键切换设定价格档位（跳过未填价的空档，绝不进入临时价）
  function cyclePriceOption(s, r, dir, root) {
    if (!r || !r.sku || s.status !== 'draft' || s.saving) return;
    const opts = buildPriceOptions(s, r).filter((o) => o.cents != null && o.cents > 0);
    if (!opts.length) return;
    let idx = opts.findIndex((o) => o.key === r._priceTag && o.key !== 'temp');
    if (idx < 0) {
      // 当前是临时价：向右 -> 切到售价(s1/第一个可用档)，向左 -> 切最后一个设定档
      idx = dir > 0 ? -1 : 0;
    }
    let nextIdx = idx + dir;
    if (nextIdx < 0 || nextIdx >= opts.length) {
      // 到头了，保持不变
      const tr0 = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
      const host0 = tr0 && tr0.querySelector('.dw-price-slider');
      if (host0) { host0.classList.remove('dw-slider-bump'); void host0.offsetWidth; host0.classList.add('dw-slider-bump'); }
      return;
    }
    nextIdx = Math.max(0, Math.min(opts.length - 1, nextIdx));
    applyPriceOption(s, r, opts[nextIdx], root);
    // 保持单价框全选状态，方便继续按 →/← 连切或直接敲数字改成临时价
    const tr = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
    const pIn = tr && tr.querySelector('input[aria-label="单价"]');
    if (pIn) { pIn.focus({ preventScroll: true }); pIn.select(); }
  }

  function goToNextRowProduct(s, root, idx) {
    let next = idx + 1;
    if (next >= s.rows.length) {
      if (s.status !== 'draft' || s.meta.isReturn) {
        // Last row of return order: focus quantity or stay
        return;
      }
      s.rows.push(newRow());
    }
    // 下一行成为正在编辑的行（展开），上一行收成一行摘要
    if (isTradeKind(s) && s.rows[next]) s.activeRowRid = s.rows[next].rid;
    renderAll(root);
    const targetTr = root.querySelectorAll('.dw-table tbody tr')[next];
    const pInp = targetTr && targetTr.querySelector('input[role="combobox"]');
    if (pInp && !pInp.disabled) {
      pInp.focus();
      if (typeof pInp.select === 'function') pInp.select();
    }
  }

  function buildRowTr(s, r, idx, ctx) {
    const { root, locs, toLocs, isTrade, isTransfer, isStocktake, showTradeLoc, editable } = ctx;
    const isReturn = !!s.meta.isReturn;
    // 销售 / 采购行：只有正在编辑的那一行展开全部控件，其余行收成单行摘要
    const rowCompact = isTrade && !(s.status === 'draft' && r.rid === s.activeRowRid);
    const tr = el('tr', {
      class: (editable ? '' : 'dw-void-mask') + (rowCompact ? ' is-compact' : '') + (rowCompact && editable ? ' is-clickable' : ''),
      'data-row-id': r.rid,
    });
    let paintCompact = null;
    let compactNameEl = null;
    let compactWarnEl = null;
    let compactLocEl = null;
    let compactUnitEl = null;
    let compactQtyEl = null;
    let compactPriceEl = null;
    if (isTrade) {
      // 焦点进入某一行 → 该行展开、其余行收成摘要（只切换样式，不重绘，不丢焦点）
      tr.addEventListener('focusin', (ev) => {
        if (ev.target.closest('.dw-cell-del') || ev.target.closest('.dw-compact-only')) return;
        if (s.status === 'draft' && s.activeRowRid !== r.rid) activateRow(s, r.rid);
      });
      // 点击收起的摘要行 → 展开并聚焦所点的列（操作逻辑不变，只是少点一次）
      tr.addEventListener('click', (ev) => {
        if (s.status !== 'draft' || s.saving || !tr.classList.contains('is-compact')) return;
        if (ev.target.closest('button')) return;
        ev.preventDefault();
        activateRow(s, r.rid);
        const td = ev.target.closest('td');
        let target = td ? td.querySelector('input[role="combobox"], .dw-unit-slider, input[aria-label="数量"], input[aria-label="单价"], select') : null;
        if (!target || target.offsetParent === null) target = tr.querySelector('input[role="combobox"]');
        if (target && !target.disabled) { try { target.focus(); } catch (_) { /* ignore */ } }
      });
      tr.addEventListener('keydown', (ev) => {
        if (!tr.classList.contains('is-compact') || ev.target.closest('button')) return;
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          activateRow(s, r.rid);
          const p = tr.querySelector('input[role="combobox"]');
          if (p && !p.disabled) p.focus();
        }
      });
    }

    // 商品格：候选下拉挂在 body 上用固定定位，避免被表格的横向滚动容器裁掉
    const prodBox = el('div', { class: 'dw-prod-box' });
    const dropId = 'dw-prod-drop-' + r.rid;
    const pInp = el('input', {
      class: 'input dw-prod-input', type: 'text', value: productDisplay(r),
      placeholder: '搜索名称 / SKU / 条码', autocomplete: 'off', disabled: !editable || isReturn,
      role: 'combobox', 'aria-label': `第${idx + 1}行商品`, 'aria-autocomplete': 'list',
      'aria-expanded': 'false', 'aria-controls': dropId, 'aria-haspopup': 'listbox',
    });
    const drop = el('div', { class: 'dw-prod-results', role: 'listbox', id: dropId, hidden: true, 'aria-label': '商品候选' });
    // 输入框内联补全：已输入部分占位对齐，后面补全的匹配文字变色显示在输入框里
    const ghostTyped = el('span', { class: 'dw-ghost-typed' });
    const ghostFill = el('span', { class: 'dw-ghost-fill' });
    const ghost = el('div', { class: 'dw-ghost dw-prod-ghost', 'aria-hidden': 'true', hidden: true }, ghostTyped, ghostFill);
    function hideGhost() { ghost.hidden = true; ghostFill.textContent = ''; }
    const subEl = el('div', { class: 'dw-cell-sub' });
    let dropItems = [];
    let cursor = -1;
    // 输入法候选条贴在输入框下沿（空间不足时翻到上沿）：组词/打字期间下拉主动让出一条通道
    const IME_LANE_PX = 48;
    let composing = false;
    let imeLane = false;
    let blurTimer = null;
    const isImeKey = (ev) => composing || ev.isComposing || ev.keyCode === 229;

    function setImeLane(on) {
      imeLane = on;
      if (!drop.hidden) {
        drop.classList.toggle('is-ime-lane', on);
        placeDrop();
      }
    }

    function placeDrop() {
      if (drop.hidden) return;
      const rect = pInp.getBoundingClientRect();
      const viewH = window.innerHeight;
      drop.style.width = Math.min(Math.max(rect.width, 410), window.innerWidth - 16) + 'px';
      let top;
      if (imeLane) {
        const belowAvail = viewH - rect.bottom - 8;
        const aboveAvail = rect.top - 8;
        if (belowAvail >= IME_LANE_PX + 120 || belowAvail >= aboveAvail) {
          // 下方留 48px 给系统输入法候选条
          drop.style.maxHeight = Math.max(96, Math.min(300, belowAvail - IME_LANE_PX)) + 'px';
          top = rect.bottom + IME_LANE_PX;
        } else {
          // 下方实在放不下才翻到输入框上方；若输入法候选条也翻到上方，则同样留出通道
          const imeAlsoAbove = belowAvail < IME_LANE_PX;
          const gap = imeAlsoAbove ? IME_LANE_PX : 4;
          drop.style.maxHeight = Math.max(96, Math.min(300, aboveAvail - gap)) + 'px';
          top = rect.top - drop.offsetHeight - gap;
        }
      } else {
        drop.style.maxHeight = '300px';
        const dropH = Math.min(drop.scrollHeight || 280, 300);
        const below = rect.bottom + 4;
        const flip = below + dropH > viewH - 8 && rect.top - dropH - 4 > 8;
        top = flip ? rect.top - dropH - 4 : below;
      }
      drop.style.top = Math.round(top) + 'px';
      const over = rect.left + drop.offsetWidth - (window.innerWidth - 8);
      drop.style.left = Math.round(Math.max(8, rect.left - Math.max(0, over))) + 'px';
    }
    function onOuterScroll(e) {
      // 外层滚动（含 focus 自动滚入视口）时让下拉跟随输入框重定位，不直接关掉；下拉内部滚动不处理
      if (drop.hidden || drop.contains(e.target)) return;
      if (!pInp.isConnected) { hideDrop(); return; }
      const r = pInp.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) { hideDrop(); return; }
      placeDrop();
    }
    function hideDrop() {
      if (liveDropCleanup === hideDrop) liveDropCleanup = null;
      pInp.setAttribute('aria-expanded', 'false');
      pInp.removeAttribute('aria-activedescendant');
      drop.hidden = true;
      imeLane = false;
      drop.classList.remove('is-ime-lane');
      if (drop.isConnected) drop.remove();
      hideGhost();
      window.removeEventListener('scroll', onOuterScroll, true);
      window.removeEventListener('resize', placeDrop);
    }
    function showDrop() {
      if (liveDropCleanup && liveDropCleanup !== hideDrop) liveDropCleanup();
      drop.classList.toggle('is-ime-lane', imeLane);
      if (!drop.isConnected) document.body.appendChild(drop);
      drop.hidden = false;
      pInp.setAttribute('aria-expanded', 'true');
      liveDropCleanup = hideDrop;
      placeDrop();
      window.addEventListener('scroll', onOuterScroll, true);
      window.addEventListener('resize', placeDrop);
    }

    const paintSub = () => {
      const parts = [];
      if (r.unitFactor > 1) parts.push(`1 ${r.unit} = ${r.unitFactor} ${r.baseUnit}`);
      const hint = stockHint(s, r);
      subEl.className = 'dw-cell-sub';
      subEl.replaceChildren();
      if (r.name) {
        // 已选商品全名固定在副行第一行（超长省略，完整名看 title）：输入框里打字 / 拼音覆盖原文时也始终看得见
        subEl.appendChild(el('span', { class: 'dw-cell-cur-name', text: r.name, title: r.name }));
      }
      if (parts.length) {
        // 副行只放单位换算，库存改到商品框旁边的方形库存框里显示
        subEl.appendChild(el('span', { class: 'dw-cell-sub-parts', text: parts.join(' · ') }));
      }
      subEl.hidden = !r.name && !parts.length;
      if (paintCompact) paintCompact();
    };

    const paintCursor = () => {
      if (!dropItems.length) { pInp.removeAttribute('aria-activedescendant'); return; }
      Array.from(drop.children).forEach((node, i) => {
        const on = i === cursor;
        node.classList.toggle('is-cursor', on);
        node.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      const cur = cursor >= 0 ? drop.children[cursor] : null;
      if (cur && cur.id) pInp.setAttribute('aria-activedescendant', cur.id);
      else pInp.removeAttribute('aria-activedescendant');
      // 只在下拉自身内部滚动，避免 scrollIntoView 连带滚动外层页面触发位置跳动
      if (cur) {
        const top = cur.offsetTop;
        const bottom = top + cur.offsetHeight;
        if (top < drop.scrollTop) drop.scrollTop = top;
        else if (bottom > drop.scrollTop + drop.clientHeight) drop.scrollTop = bottom - drop.clientHeight;
      }
    };

    const moveCursor = (delta) => {
      if (!dropItems.length) return;
      if (cursor < 0) cursor = delta > 0 ? 0 : dropItems.length - 1;
      else cursor = (cursor + delta + dropItems.length) % dropItems.length;
      paintCursor();
    };

    const fillRowProduct = async (p) => {
      if (!p || !editable) return;
      hideDrop();
      await applyProductToRow(s, r, p);
      if (current !== s) return;
      renderAll(root);
      focusNextAfterProduct(root, r);
    };

    const renderDrop = (q, opts = {}) => {
      const raw = String(q || '').trim();
      const kw = raw.toLowerCase();
      const all = host.getState().products || [];
      const matched = dedupeProductsByName(kw
        ? all.filter((p) => [p.name, p.sku, p.barcode, p.spec, p.brand, p.category, p.subcategory].some((v) => String(v || '').toLowerCase().includes(kw)))
        : all).slice(0, 30);
      dropItems = matched;
      // 前缀命中的第一条用于输入框内联补全
      const ghostIdx = raw ? matched.findIndex((p) => productDisplay(p).toLowerCase().startsWith(kw)) : -1;
      if (!opts.keepCursor) {
        let exactIdx = -1;
        if (raw) {
          exactIdx = matched.findIndex((p) => String(p.barcode || '').trim().toLowerCase() === kw);
          if (exactIdx < 0) exactIdx = matched.findIndex((p) => String(p.sku || '').trim().toLowerCase() === kw);
          // 没有完整编码命中时默认高亮第一条匹配（前缀命中优先），回车可直接选中
          if (exactIdx < 0 && matched.length) exactIdx = ghostIdx >= 0 ? ghostIdx : 0;
        }
        cursor = exactIdx;
      } else if (cursor >= dropItems.length) {
        cursor = -1;
      }
      if (raw && ghostIdx >= 0) {
        const full = productDisplay(matched[ghostIdx]);
        if (full.length > raw.length) {
          ghostTyped.textContent = raw;
          ghostFill.textContent = full.slice(raw.length);
          ghost.hidden = false;
        } else hideGhost();
      } else hideGhost();
      drop.replaceChildren();
      if (!matched.length) {
        cursor = -1;
        const empty = el('div', { class: 'dw-drop-empty', text: '没有匹配商品' });
        if (typeof host.openProductModal === 'function' && editable) {
          empty.appendChild(el('button', {
            type: 'button', class: 'btn btn-xs btn-accent-soft',
            onmousedown: (ev) => ev.preventDefault(),
            onclick: () => { hideDrop(); host.openProductModal({ name: raw }); },
          }, '新建商品'));
        }
        drop.appendChild(empty);
        showDrop();
        paintCursor();
        return;
      }
      matched.forEach((p, i) => {
        const item = el('div', {
          class: 'dw-prod-item' + (i === cursor ? ' is-cursor' : ''), role: 'option',
          id: dropId + '-opt-' + i, 'aria-selected': i === cursor ? 'true' : 'false',
          onmousedown: (ev) => { ev.preventDefault(); fillRowProduct(p); },
        },
          el('div', { class: 'dw-prod-main' },
            productTitleNode(p, raw),
            productTagsNode(p)),
          // 库存放右边：紧凑的圆角小标签，数字大一点、变颜色，不占名字的地方
          el('div', { class: 'dw-prod-stock-right ' + (p.stock > 0 ? 'is-ok' : 'is-out'), title: `库存 ${p.stock} ${p.unit}` },
            el('span', { class: 'dw-prod-stock-lbl', text: '库存' }),
            el('strong', { class: 'dw-prod-stock-num', text: String(p.stock) }),
            el('span', { class: 'dw-prod-stock-unit', text: p.unit })));
        drop.appendChild(item);
      });
      showDrop();
      paintCursor();
    };

    pInp.addEventListener('focus', () => {
      if (!editable || isReturn) return;
      clearTimeout(blurTimer);
      renderDrop('', { keepCursor: false });
    });
    pInp.addEventListener('click', () => {
      if (!editable || isReturn) return;
      renderDrop(pInp.value === productDisplay(r) ? '' : pInp.value);
    });
    pInp.addEventListener('compositionstart', () => {
      if (!editable || isReturn) return;
      composing = true;
      hideGhost();
      setImeLane(true);
    });
    pInp.addEventListener('compositionend', () => {
      if (!editable || isReturn) return;
      composing = false;
      setImeLane(true);
      renderDrop(pInp.value, { keepCursor: true });
    });
    pInp.addEventListener('input', (ev) => {
      if (!editable || isReturn) return;
      setImeLane(true);
      // 拼音组词期间不拿未上屏的字母刷候选，等汉字上屏后再过滤
      if (composing || ev.isComposing) return;
      renderDrop(pInp.value);
    });
    pInp.addEventListener('keydown', (ev) => {
      if (isImeKey(ev)) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        if (!editable || isReturn) return;
        ev.preventDefault();
        if (drop.hidden) renderDrop(pInp.value, { keepCursor: true });
        moveCursor(ev.key === 'ArrowDown' ? 1 : -1);
        return;
      }
      if (ev.key === 'Escape') {
        if (!drop.hidden) { ev.preventDefault(); ev.stopPropagation(); hideDrop(); }
        return;
      }
      if (ev.key === ' ' && editable && !isReturn && !composing && !ev.isComposing) {
        const rawSp = pInp.value.trim();
        // Space confirms when user already typed an exact barcode/SKU or kept the current selected product name (avoid hijacking multi-word search)
        const exactSp = findExactProduct(rawSp);
        if ((r.sku && (rawSp === productDisplay(r) || rawSp === r.sku)) || (exactSp && rawSp.length >= 6)) {
          ev.preventDefault();
          hideDrop();
          if (r.sku && (rawSp === productDisplay(r) || rawSp === r.sku)) {
            focusRowUnitSlider(root, r);
          } else if (exactSp) {
            fillRowProduct(exactSp);
          }
          return;
        }
      }
      if (ev.key !== 'Enter' || !editable || isReturn) return;
      ev.preventDefault();
      const raw = pInp.value.trim();
      if (r.sku && (raw === productDisplay(r) || raw === r.sku)) {
        focusNextAfterProduct(root, r);
        return;
      }
      // 条码 / SKU / 名称精确命中优先；其次只选明确高亮的候选项，空输入不盲选第一项
      const exact = findExactProduct(raw);
      if (exact) { fillRowProduct(exact); return; }
      if (!drop.hidden && cursor >= 0 && dropItems[cursor]) { fillRowProduct(dropItems[cursor]); return; }
    });
    pInp.addEventListener('blur', () => {
      composing = false;
      setImeLane(false);
      clearTimeout(blurTimer);
      blurTimer = setTimeout(hideDrop, 150);
      const kw = pInp.value.trim();
      if (!kw || kw === productDisplay(r) || (r.sku && kw === r.sku)) return;
      const exact = findExactProduct(kw);
      if (exact && exact.sku !== r.sku) fillRowProduct(exact);
    });
    prodBox.append(pInp, ghost);
    if (isTrade) {
      compactNameEl = el('span', { class: 'dw-compact-name' });
      compactWarnEl = el('span', { class: 'dw-compact-warn', hidden: true });
      tr.appendChild(el('td', { class: 'dw-cell-product' },
        el('div', { class: 'dw-edit-only' }, prodBox, subEl),
        el('div', {
          class: 'dw-compact-only dw-compact-prod', tabindex: '0', role: 'button', 'aria-label': '展开编辑这一行',
        }, compactNameEl, compactWarnEl)));
    } else {
      tr.appendChild(el('td', null, prodBox, subEl));
    }
    paintSub();

    if (isTrade) {
      compactUnitEl = el('span', { class: 'dw-compact-only dw-compact-chip' });
      tr.appendChild(el('td', { class: 'dw-cell dw-unit-cell' },
        el('div', { class: 'dw-edit-only' }, buildUnitSlider(s, r, root, editable)),
        compactUnitEl));

      // 仓库里有多个库位时可选从哪个库位出 / 入
      if (showTradeLoc) {
        compactLocEl = el('span', { class: 'dw-compact-only' });
        tr.appendChild(el('td', { class: 'dw-cell' },
          el('div', { class: 'dw-edit-only' }, locSelect(r.locId, locs, (v) => {
            r.locId = v;
            if (tr._dwPaintCompact) tr._dwPaintCompact();
            loadStockForRow(s, r).then(paintSub);
          }, editable)),
          compactLocEl));
      }

      const qtyInp = el('input', { class: 'input', type: 'number', min: '1', step: '1', value: r.qty, disabled: !editable, 'aria-label': '数量' });
      const priceInp = el('input', {
        class: 'input dw-price-inp', type: 'text', inputMode: 'decimal', value: r.price,
        placeholder: '手输', title: '可直接输入单价；手输价格按临时价处理',
        disabled: !editable, 'aria-label': '单价',
      });
      const priceSliderBox = el('div', { class: 'dw-price-slider-host' });
      const quoteInfo = el('div', { class: 'dw-quote-info', 'data-dw-quote-info': '1', hidden: true });
      renderQuoteInfo(quoteInfo, s, r);
      const subTotalInner = el('div', { class: 'dw-subtotal', 'data-dw-subtotal': '1', text: rowSubtotalText(r) });
      const updateMoney = () => {
        subTotalInner.textContent = rowSubtotalText(r);
        refreshTotalText();
        paintSub();
        paintPriceSlider(priceSliderBox, s, r, root, priceInp, quoteInfo);
      };

      qtyInp.addEventListener('keydown', (ev) => {
        if (ev.key === 'e' || ev.key === 'E' || ev.key === '+' || ev.key === '-') ev.preventDefault();
      });
      qtyInp.addEventListener('input', () => {
        const rawQ = String(qtyInp.value || '').replace(/[^0-9]/g, '');
        if (rawQ !== qtyInp.value) qtyInp.value = rawQ;
        r.qty = rawQ;
        if (r.priceMode === 'auto') scheduleAutoQuotes(s);
        updateMoney();
      });
      qtyInp.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter') return;
        ev.preventDefault();
        // 数量回车 -> 先跳到单价（全选，方便改价），不是直接下一行
        const trNow = s.root && s.root.querySelector('tr[data-row-id="' + r.rid + '"]');
        const pInpNext = trNow && trNow.querySelector('input[aria-label="单价"]');
        if (pInpNext && !pInpNext.disabled) { pInpNext.focus(); pInpNext.select(); }
      });
      const qtyHint = el('div', { class: 'dw-qty-equiv', text: qtyEquivText(s, r) });
      qtyInp.addEventListener('input', () => { qtyHint.textContent = qtyEquivText(s, r); });
      compactQtyEl = el('span', { class: 'dw-compact-only dw-compact-num' });
      tr.appendChild(el('td', { class: 'dw-cell num' },
        el('div', { class: 'dw-edit-only' }, qtyInp, qtyHint),
        compactQtyEl));

      // 手工输入价格 = 临时价：自动退出自动报价模式，单价立即可改
      function sanitizePriceText(raw) {
        const s0 = String(raw || '');
        let out = '';
        let dotCount = 0;
        let decimals = 0;
        for (const ch of s0) {
          if (ch >= '0' && ch <= '9') {
            if (dotCount === 1) {
              if (decimals >= 2) continue;
              decimals += 1;
            }
            out += ch;
          } else if (ch === '.' && dotCount === 0) {
            dotCount = 1;
            out += '.';
          }
        }
        if (out.startsWith('.')) out = '0' + out;
        if (out.length > 12) out = out.slice(0, 12);
        return out;
      }

      // 在插入前拦截非数字字符（包括中文输入法拼音字母）
      priceInp.addEventListener('beforeinput', (ev) => {
        if (s.status !== 'draft' || s.saving || !editable) return;
        const t = ev.inputType || '';
        if (t === 'insertText' || t === 'insertCompositionText' || t === 'insertReplacementText') {
          const data = ev.data != null ? String(ev.data) : '';
          if (data && /[^0-9.]/.test(data)) {
            ev.preventDefault();
            return;
          }
          if (data === '.') {
            const cur = priceInp.value || '';
            if (cur.includes('.')) { ev.preventDefault(); return; }
            const selStart = priceInp.selectionStart || 0, selEnd = priceInp.selectionEnd || 0;
            const nextRaw = cur.slice(0, selStart) + '.' + cur.slice(selEnd);
            const decimalsPart = (nextRaw.split('.')[1] || '');
            if (decimalsPart.length > 2) ev.preventDefault();
          }
        }
      });
      // 中文输入法直接进数字（阻止弹出拼音缓冲）
      priceInp.addEventListener('compositionstart', (ev) => {
        if (ev.cancelable) ev.preventDefault();
      });

      priceInp.addEventListener('input', () => {
        const rawVal = priceInp.value;
        const cleanVal = sanitizePriceText(rawVal);
        if (rawVal !== cleanVal) {
          const pos = priceInp.selectionStart != null ? priceInp.selectionStart : cleanVal.length;
          const beforePartClean = sanitizePriceText(rawVal.slice(0, pos)).length;
          priceInp.value = cleanVal;
          const newPos = Math.max(0, Math.min(cleanVal.length, beforePartClean));
          try { priceInp.setSelectionRange(newPos, newPos); } catch (_) { /* ignore */ }
        }
        r.price = cleanVal;
        r.priceMode = 'manual';
        r.autoPrice = false;
        r._priceTag = 'temp';
        invalidateRowQuote(r, false);
        updateMoney();
      });

      priceInp.addEventListener('blur', () => {
        const v = priceInp.value.trim();
        if (v !== '' && v !== '.') {
          const num = Number(v);
          if (Number.isFinite(num) && num > 0) {
            const cents = Math.round(num * 100);
            const formatted = centsToPriceText(cents);
            priceInp.value = formatted;
            r.price = formatted;
            subTotalInner.textContent = rowSubtotalText(r);
            refreshTotalText();
            paintSub();
          }
        }
      });
      priceInp.addEventListener('keydown', (ev) => {
        if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
          const selStart = priceInp.selectionStart, selEnd = priceInp.selectionEnd;
          const isAllSelected = priceInp.value.length > 0 && selStart === 0 && selEnd === priceInp.value.length;
          if (ev.altKey || isAllSelected) {
            ev.preventDefault();
            cyclePriceOption(s, r, ev.key === 'ArrowRight' ? 1 : -1, root);
          }
          return;
        }
        if (ev.key !== 'Enter') return;
        ev.preventDefault();
        // 单价回车 -> 去下一行商品（没有下一行则自动新增一行）
        goToNextRowProduct(s, root, idx);
      });
      priceInp.addEventListener('change', () => { priceInp.value = r.price || ''; updateMoney(); });

      paintPriceSlider(priceSliderBox, s, r, root, priceInp, quoteInfo);
      const priceInlineRow = el('div', { class: 'dw-price-inline-row' }, priceSliderBox);
      compactPriceEl = el('span', { class: 'dw-compact-only dw-compact-price' });
      tr.appendChild(el('td', { class: 'dw-cell num dw-cell-price' },
        el('div', { class: 'dw-edit-only' }, priceInlineRow, quoteInfo),
        compactPriceEl));

      tr.appendChild(el('td', { class: 'dw-cell num' }, subTotalInner));

      // 收成一行时显示的摘要（数据随状态实时更新，不丢任何字段）
      paintCompact = () => {
        if (!compactNameEl) return;
        const hasSku = !!r.sku;
        compactNameEl.textContent = hasSku ? (r.name || r.sku) : '点击选择商品';
        compactNameEl.classList.toggle('is-empty', !hasSku);
        const hint = stockHint(s, r);
        const warn = !!(hint && hint.cls === 'warn');
        compactNameEl.title = hasSku ? [productDisplay(r), warn ? hint.text : ''].filter(Boolean).join(' · ') : '';
        compactWarnEl.textContent = warn ? '库存不足' : '';
        compactWarnEl.title = warn ? hint.text : '';
        compactWarnEl.hidden = !warn;
        if (compactUnitEl) compactUnitEl.textContent = r.unit || '—';
        if (compactQtyEl) compactQtyEl.textContent = r.qty !== '' && r.qty != null ? String(r.qty) : '—';
        if (compactPriceEl) {
          const cents = yuanToCents(r.price);
          compactPriceEl.textContent = Number.isInteger(cents) && cents > 0 ? formatTotalCents(cents) : '—';
        }
        if (compactLocEl) {
          const found = (locs || []).find((l) => l.id === r.locId);
          compactLocEl.textContent = found ? (found.code || found.id) : (r.locId || '默认库位');
        }
      };
      tr._dwPaintCompact = paintCompact;
      paintCompact();
    }

    if (isTransfer) {
      tr.appendChild(el('td', { class: 'dw-cell' }, locSelect(r.fromLoc, locs, (v) => { r.fromLoc = v; }, editable)));
      tr.appendChild(el('td', { class: 'dw-cell' }, locSelect(r.toLoc, toLocs, (v) => { r.toLoc = v; }, editable)));
      const qtyInp = el('input', { class: 'input', type: 'number', min: '1', step: '1', value: r.qty, disabled: !editable, 'aria-label': '数量' });
      qtyInp.addEventListener('input', () => { r.qty = qtyInp.value; });
      qtyInp.addEventListener('keydown', (ev) => enterNext(s, root, idx, 'input[aria-label="数量"]', ev));
      tr.appendChild(el('td', { class: 'dw-cell num' }, qtyInp));
    }

    if (isStocktake) {
      const bookTd = el('td', { class: 'dw-cell num', 'data-dw-book': '1' });
      const cInp = el('input', { class: 'input', type: 'number', min: '0', step: '1', value: r.counted || '', placeholder: '实盘基础数', disabled: !editable, 'aria-label': '实盘数量' });
      const diffSpan = el('div', { class: 'dw-cell-sub dw-diff', text: '差异：—' });
      const calcDiff = () => {
        const c = Number(cInp.value);
        r.counted = cInp.value;
        if (r.stockQty != null && cInp.value !== '' && Number.isFinite(c)) {
          const diff = c - r.stockQty;
          diffSpan.textContent = `差异：${diff > 0 ? '+' : ''}${diff} ${r.baseUnit || r.unit}`;
          diffSpan.className = 'dw-cell-sub dw-diff ' + (diff === 0 ? 'ok' : 'warn');
        } else {
          diffSpan.textContent = '差异：—';
          diffSpan.className = 'dw-cell-sub dw-diff';
        }
      };
      const paintBook = () => {
        bookTd.textContent = r.stockQty != null ? `${r.stockQty} ${r.baseUnit || r.unit}` : (r.sku ? '读取中…' : '—');
        calcDiff();
      };
      const locSel = locSelect(r.locId, locs, (v) => {
        r.locId = v;
        r.stockQty = null;
        r.stockRev = null;
        paintBook();
        loadStockForRow(s, r).then(() => { if (current === s) paintBook(); });
      }, editable);
      tr.appendChild(el('td', { class: 'dw-cell' }, locSel));
      tr.appendChild(bookTd);
      paintBook();
      if (r.sku && r.stockQty == null) loadStockForRow(s, r).then(() => { if (current === s) paintBook(); });
      cInp.addEventListener('input', calcDiff);
      cInp.addEventListener('keydown', (ev) => enterNext(s, root, idx, 'input[aria-label="实盘数量"]', ev));
      const reasonInp = el('input', { class: 'input', type: 'text', value: r.reason || '', placeholder: '差异原因（可选）', disabled: !editable });
      reasonInp.addEventListener('input', () => { r.reason = reasonInp.value; });
      tr.appendChild(el('td', { class: 'dw-cell dw-counted-cell' }, cInp, diffSpan, reasonInp));
    }

    if (isReturn) {
      tr.appendChild(el('td', { class: 'dw-cell' }, locSelect(r.locId, locs, (v) => { r.locId = v; loadStockForRow(s, r).then(paintSub); }, editable)));
      tr.appendChild(el('td', { class: 'dw-cell num', text: r.maxReturn != null ? `${r.maxReturn} ${r.unit}` : '—' }));
      const qtyInp = el('input', { class: 'input', type: 'number', min: '1', max: r.maxReturn || undefined, step: '1', value: r.qty, disabled: !editable, 'aria-label': '退货数量' });
      const subTxt = el('div', { class: 'dw-cell-sub dw-return-sub', 'data-dw-subtotal': '1', text: rowSubtotalText(r) });
      qtyInp.addEventListener('input', () => { r.qty = qtyInp.value; subTxt.textContent = rowSubtotalText(r); refreshTotalText(); paintSub(); });
      qtyInp.addEventListener('keydown', (ev) => enterNext(s, root, idx, 'input[aria-label="退货数量"]', ev));
      tr.appendChild(el('td', { class: 'dw-cell num' }, qtyInp));
      tr.appendChild(el('td', { class: 'dw-cell num' }, el('div', { class: 'dw-return-price', text: r.price ? host.formatMoney(Math.round((Number(r.price) || 0) * 100)) + ' / ' + r.unit : '—' }), subTxt));
    }

    tr.appendChild(el('td', { class: 'dw-cell dw-cell-del' },
      editable && !isReturn ? el('button', {
        type: 'button', class: 'icon-btn', title: '删除此行', 'aria-label': `删除第${idx + 1}行`, html: window.dajuUiIcon ? window.dajuUiIcon.trash(14) : '×',
        onclick: () => {
          s.rows.splice(idx, 1);
          if (!s.rows.length) s.rows.push(newRow());
          renderAll(root);
        },
      }) : null));
    return tr;
  }

  function formatTotalCents(cents) {
    return '¥ ' + (cents / 100).toFixed(2);
  }

  function calcTotal(s) {
    let sum = 0;
    for (const r of s.rows) {
      const q = Number(r.qty), c = yuanToCents(r.price);
      if (Number.isInteger(q) && q > 0 && Number.isInteger(c) && c > 0) sum += q * c;
    }
    return sum;
  }

  function rowSubtotalText(r) {
    const q = Number(r.qty), c = yuanToCents(r.price);
    if (Number.isInteger(q) && q > 0 && Number.isInteger(c) && c >= 0) return formatTotalCents(q * c);
    return '—';
  }

  function refreshTotalText() {
    if (!current || !current.root) return;
    const t = current.root.querySelector('[data-dw-total-amount]');
    if (t) t.textContent = formatTotalCents(calcTotal(current));
  }

  async function loadStockForRow(s, r) {
    if (!r.sku || s.kind === 'transfer') return false;
    try {
      const args = { sku: r.sku };
      if (r.locId) args.location_id = r.locId;
      const res = await host.action('get_location_stock', args);
      const items = (res.data && res.data.items) || [];
      if (r.locId) {
        const hit = items.find((it) => it.location_id === r.locId);
        r.stockQty = hit ? hit.qty_base : 0;
        r.stockRev = hit ? hit.revision : 0;
      } else {
        const sum = items.reduce((acc, it) => acc + (it.qty_base || 0), 0);
        r.stockQty = sum;
      }
      return true;
    } catch (e) {
      return false; // non-fatal display hint
    }
  }

  // 客户、数量、单位变化时先作废旧报价，再防抖重算；旧响应由行内 token 与参数快照拦截
  function scheduleAutoQuotes(s) {
    clearTimeout(s._quoteTimer);
    if (s.kind === 'sale') {
      for (const r of s.rows) {
        if (r.priceMode !== 'auto' || !r.sku) continue;
        invalidateRowQuote(r, Number(r.qty) > 0);
        refreshRowQuoteUI(s, r);
      }
      if (current === s) refreshTotalText();
    }
    s._quoteTimer = setTimeout(async () => {
      if (!openDocs.includes(s) || s.status !== 'draft') return;
      const autoRows = s.rows.filter((r) => r.priceMode === 'auto' && r.sku && Number(r.qty) > 0);
      await Promise.all(autoRows.map((r) => doQuoteForRow(s, r)));
      if (!openDocs.includes(s)) return;
      for (const r of s.rows) {
        if (r.priceMode === 'auto' && r.quoteLoading && !(Number(r.qty) > 0)) {
          r.quoteLoading = false;
          if (current === s) refreshRowQuoteUI(s, r);
        }
      }
      if (current === s) refreshTotalText();
    }, 350);
  }

  // 试算客户价/活动价：若算出的价格与默认售价不同，则标为「活动价」显示；相同则保持「一价」高亮
  async function refreshPromoPriceOption(s, r) {
    if (!r.sku || s.kind !== 'sale' || !r.unit) return;
    const qty = Math.max(1, Number(r.qty) || 1);
    try {
      const args = { sku: r.sku, unit: r.unit, quantity: qty };
      if (s.partnerId) args.partner_id = s.partnerId;
      const res = await host.action('resolve_price', args);
      const q = (res && res.data) || {};
      if (!s.rows.includes(r)) return;
      if (q.price_source === 'discount' || q.price_source === 'special' || q.price_source === 'customer' || q.price_source === 'group') {
        if (q.unit_price_cents && q.unit_price_cents > 0) {
          r._promoPriceCents = q.unit_price_cents;
          r.quoteRef = q.quote_ref || '';
          r.priceSource = q.price_source || '';
        }
      } else {
        r._promoPriceCents = null;
      }
      const tr = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
      if (tr) {
        const hostEl = tr.querySelector('.dw-price-slider-host');
        if (hostEl) paintPriceSlider(hostEl, s, r, s.root, tr.querySelector('input[aria-label="单价"]'), tr.querySelector('[data-dw-quote-info]'));
      }
    } catch (_) {
      r._promoPriceCents = null;
    }
  }

  async function resolveSaleActivityQuote(s, r, applyIfDifferent) {
    if (!r.sku || !r.unit || !(Number(r.qty) > 0)) return;
    try {
      const args = { sku: r.sku, unit: r.unit, quantity: Number(r.qty) };
      if (s.partnerId) args.partner_id = s.partnerId;
      const res = await host.action('resolve_price', args);
      const q = (res && res.data) || {};
      if (!q.quote_ref || !s.rows.includes(r)) return;
      r._quotedPriceCents = q.unit_price_cents || 0;
      r.quoteRef = q.quote_ref;
      r.priceSource = q.price_source || '';
      r.quoteError = '';
      if (applyIfDifferent) {
        const prod = ((host.getState().products || []).find((x) => x.sku === r.sku)) || {};
        const defaultS1 = Math.round((prod.sale_price_cents || 0) * (Number(r.unitFactor) || 1));
        if (q.unit_price_cents && q.unit_price_cents !== defaultS1) {
          r.price = centsToPriceText(q.unit_price_cents);
          r._priceTagKind = '活动价';
          r.priceMode = 'manual'; // 结算按已取的活动价提交，避免被后台重算覆盖
          r.autoPrice = false;
        }
      }
      const tr = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
      if (tr) {
        const pIn = tr.querySelector('input[aria-label="单价"]');
        if (pIn && r.priceMode === 'manual') pIn.value = r.price || '';
        const sb = tr.querySelector('.dw-price-slider-host');
        if (sb) paintPriceSlider(sb, s, r, s.root, pIn, tr.querySelector('[data-dw-quote-info]'));
      }
    } catch (err) {
      // 未命中价格体系报价时静默回退到默认售价，不阻塞开单
      r._quotedPriceCents = 0;
      r.priceSource = '';
      const tr = (s.root || document).querySelector('tr[data-row-id="' + r.rid + '"]');
      if (tr) {
        const sb = tr.querySelector('.dw-price-slider-host');
        if (sb) paintPriceSlider(sb, s, r, s.root, tr.querySelector('input[aria-label="单价"]'), tr.querySelector('[data-dw-quote-info]'));
      }
    }
  }

  async function doQuoteForRow(s, r) {
    if (!r.sku || !r.unit || !(Number(r.qty) > 0) || !Number.isInteger(Number(r.qty))) {
      if (r.quoteLoading) { r.quoteLoading = false; refreshRowQuoteUI(s, r); }
      return;
    }
    const seq = bumpQuoteSeq(r);
    const snap = { sku: r.sku, unit: r.unit, qty: Number(r.qty), partnerId: s.partnerId || '' };
    r.quoteLoading = true;
    r.quoteError = '';
    r.quoteCode = '';
    r.quoteRef = '';
    r.priceSource = '';
    refreshRowQuoteUI(s, r);
    const stale = () => !openDocs.includes(s) || !s.rows.includes(r) || r.quoteSeq !== seq
      || r.priceMode !== 'auto' || r.sku !== snap.sku || r.unit !== snap.unit
      || Number(r.qty) !== snap.qty || (s.partnerId || '') !== snap.partnerId;
    try {
      const args = { sku: snap.sku, unit: snap.unit, quantity: snap.qty };
      if (snap.partnerId) args.partner_id = snap.partnerId;
      const res = await host.action('resolve_price', args);
      if (stale()) return;
      const q = res.data || {};
      if (!q.quote_ref) throw new Error('报价响应缺少 quote_ref');
      r.quoteRef = q.quote_ref;
      if (q.unit_price_cents != null) { r.price = centsToPriceText(q.unit_price_cents); r._quotedPriceCents = q.unit_price_cents; }
      r.priceSource = q.price_source || '';
      r.quoteError = '';
      r.quoteCode = '';
    } catch (e) {
      if (stale()) return;
      r.quoteRef = '';
      r.priceSource = '';
      r.quoteError = (e && e.message) || '报价失败';
      r.quoteCode = (e && e.code) || '';
    } finally {
      if (r.quoteSeq === seq) {
        r.quoteLoading = false;
        if (current === s && s.rows.includes(r)) refreshRowQuoteUI(s, r);
      }
    }
  }

  // 盘点过账遇到 STOCK_CHANGED：只刷新账面库存与 revision，保留用户已填的实盘数和差异原因
  async function refreshStocktakeBook(s) {
    if (!s || s.status !== 'draft' || s.saving) return;
    s.error = '';
    s.stockConflict = null;
    s.banner = '';
    let failed = 0;
    await Promise.all(s.rows.map(async (r) => {
      if (!r.sku) return;
      r.stockQty = null;
      r.stockRev = null;
      const ok = await loadStockForRow(s, r);
      if (!ok) failed += 1;
    }));
    if (current !== s) return;
    if (failed) {
      s.error = `有 ${failed} 行账面库存读取失败，请稍后重试刷新。`;
      s.stockConflict = { failed: true };
    } else {
      s.banner = '已刷新账面库存与版本号，实盘数和差异原因保持不变。请核对差异后重新过账。';
    }
    if (s.root) renderAll(s.root);
    if (!failed) notify('账面库存已刷新，实盘数已保留');
  }

  // 提示条：紧跟在操作栏上方，点完按钮就能看到结果
  function buildNotices(s) {
    const box = el('div', { class: 'dw-notices', role: 'status', 'aria-live': 'polite' });
    if (s.error) {
      const errBox = el('div', { class: 'banner err dw-error' },
        el('span', { class: 'dw-error-text', text: s.error }));
      if (s.stockConflict) {
        errBox.appendChild(el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '刷新账面库存',
          title: '重新读取各库位账面数量与版本号，保留已填写的实盘数和差异原因',
          onclick: () => refreshStocktakeBook(s),
        }));
      }
      box.appendChild(errBox);
    }
    if (s.banner) box.appendChild(el('div', { class: 'banner ok dw-banner', text: s.banner }));
    return box;
  }

  // ③ 吸底操作栏（含合计与备注）
  function canDirectPost() {
    try {
      const u = host.getState().user;
      return !!(u && (u.role === 'admin' || u.role === 'member'));
    } catch (_) { return true; }
  }
  function buildFooter(root, s) {
    const left = el('div', { class: 'dw-foot-left' });
    const right = el('div', { class: 'dw-foot-right' });
    const hasTotal = s.kind === 'purchase' || s.kind === 'sale' || s.meta.isReturn;
    const editable = s.status === 'draft' && !s.saving;
    let noteBox = null;

    if (s.status === 'draft') {
      left.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '保存待审核', disabled: s.saving, title: '保存单据到「审核」页等待管理员审核，不动库存（Ctrl+S）', onclick: () => saveOnly(s, root, false) }));
      if (s.id) {
        left.appendChild(el('button', { type: 'button', class: 'btn btn-danger', text: '作废', title: '作废这张已保存单据（不产生库存变动）', disabled: s.saving, onclick: () => voidDraft(s, root) }));
      }
      left.appendChild(el('span', { class: 'dw-foot-note dw-foot-audit-hint', text: canDirectPost() ? '保存后到「审核」页审核，或点右侧「保存并直接打印」直接过账打印' : '保存后到「审核」页等待管理员审核过账（当前账号仅可保存待审核单据）' }));
      // 备注放在操作栏这一行，不再占顶部单据信息的位置
      const noteInp = el('input', {
        class: 'input dw-foot-note-input', type: 'text', maxlength: '500',
        value: s.note || '', readonly: !editable, 'aria-label': '备注', autocomplete: 'off',
        placeholder: s.kind === 'stocktake' ? '盘点说明（每行的差异原因写在明细里）' : '备注（会打印在单据上）',
      });
      noteInp.addEventListener('input', () => { s.note = noteInp.value; });
      noteBox = el('div', { class: 'dw-foot-note-wrap' }, noteInp);
      right.appendChild(el('span', { class: 'dw-foot-sum' },
        el('span', { text: `共 ${s.rows.length} 行` }),
        hasTotal ? [el('span', { text: '合计' }), el('strong', { 'data-dw-total-amount': '1', text: formatTotalCents(calcTotal(s)) })] : null));
      right.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '打印预览', title: '按当前填写内容预览打印排版（不生成单据、不动库存）', onclick: () => openPrintPreview(s, root) }));
      if (canDirectPost()) {
        right.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: s.saving ? '正在处理…' : '保存并直接打印', disabled: s.saving, title: '保存并直接过账（跳过审核），然后立即打开打印', onclick: () => saveAndPostPrint(s, root) }));
      }
    } else if (s.status === 'posted') {
      left.appendChild(el('span', { class: 'dw-foot-note', text: '已过账 · 库存与流水已入账，改数请按原单退货' }));
      if (s.note) left.appendChild(el('span', { class: 'dw-foot-note dw-foot-note-read', text: '备注：' + s.note }));
      right.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '查看单据详情', onclick: () => s.postedDoc && host.openDocument(s.postedDoc.id) }));
      right.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '打印预览', title: '预览并打印这张正式单据', onclick: () => openPrintPreview(s, root) }));
      right.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: '再开一单', onclick: () => newDocTab(s.kind, {}, root) }));
    } else {
      left.appendChild(el('span', { class: 'dw-foot-note', text: '已作废 · 未产生库存变动' }));
      if (s.note) left.appendChild(el('span', { class: 'dw-foot-note dw-foot-note-read', text: '备注：' + s.note }));
      right.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: '新建单据', onclick: () => newDocTab(s.kind, {}, root) }));
    }
    return el('div', { class: 'dw-footbar' }, left, noteBox, right);
  }

  function renderAll(root) {
    const s = current && openDocs.includes(current) ? current : null;
    root.classList.add('dw-page');
    closeLiveDrop();
    closeDocMenu();
    root.replaceChildren();
    if (!s) {
      current = null;
      root.appendChild(buildDocTabs(root, null));
      root.appendChild(el('div', { class: 'panel dw-card dw-empty-docs' },
        el('h3', { text: '当前没有打开的单据' }),
        el('p', { class: 'panel-sub', text: '点上方「＋ 新建单据」选择单据类型开一张；可以同时打开多张单据，点标签随时切换，未保存内容互不覆盖。' })));
      return;
    }
    s.root = root;
    root.appendChild(buildDocTabs(root, s));

    const main = el('div', { class: 'dw-main' },
      buildStashBanner(s),
      buildLinesSection(root, s),
      buildNotices(s),
      buildFooter(root, s));
    root.appendChild(main);
  }

  async function openDraftToState(s, id) {
    const res = await host.action('get_doc_draft', { id });
    await applyDraftToState(s, res.data);
    cache.docNoTouched = true;
    if (s.meta.isReturn && s.refDocumentId) {
      const orig = (host.getState().documents || []).find((d) => d.id === s.refDocumentId);
      if (orig) s.origDoc = orig;
    }
  }

  function buildDraftPayload(s) {
    const lines = [];
    for (const [i, r] of s.rows.entries()) {
      const n = i + 1;
      if (!r.sku) throw new Error(`第 ${n} 行还没有选择商品`);
      if (s.kind === 'transfer') {
        const qty = Number(r.qty);
        if (!Number.isInteger(qty) || qty < 1) throw new Error(`第 ${n} 行数量必须是正整数`);
        lines.push({
          sku: r.sku, unit: r.unit || undefined, quantity: qty,
          from_warehouse_id: s.warehouseId, from_location_id: r.fromLoc || undefined,
          to_warehouse_id: s.toWarehouseId || s.warehouseId, to_location_id: r.toLoc || undefined,
        });
      } else if (s.kind === 'stocktake') {
        if (!r.locId) throw new Error(`第 ${n} 行请选择具体盘点库位（不能只用默认位）`);
        if (r.counted === '' || r.counted == null) throw new Error(`第 ${n} 行请填写实盘数量`);
        const cnt = Number(r.counted);
        if (!Number.isInteger(cnt) || cnt < 0) throw new Error(`第 ${n} 行实盘数量必须是非负整数`);
        lines.push({ sku: r.sku, location_id: r.locId, counted_quantity: cnt, expected_revision: r.stockRev != null ? r.stockRev : 0, reason: r.reason || undefined });
      } else if (s.meta.isReturn) {
        const qty = Number(r.qty);
        if (!Number.isInteger(qty) || qty < 1) throw new Error(`第 ${n} 行退货数量必须是正整数`);
        if (r.maxReturn != null && qty > r.maxReturn) throw new Error(`第 ${n} 行退货数量超过剩余可退量 ${r.maxReturn}`);
        lines.push({ sku: r.sku, quantity: qty, ref_line_no: r.refLineNo || undefined, location_id: r.locId || undefined });
      } else {
        const qty = Number(r.qty);
        if (!Number.isInteger(qty) || qty < 1) throw new Error(`第 ${n} 行数量必须是正整数`);
        const ln = { sku: r.sku, unit: r.unit, quantity: qty, warehouse_id: s.warehouseId, location_id: r.locId || undefined };
        if (r.priceMode === 'auto' && s.kind === 'sale') {
          if (!r.quoteRef) {
            const why = r.quoteError ? '失败：' + r.quoteError : '尚未生成';
            throw new Error(`第 ${n} 行自动报价${why}。请稍等、点「重试」，或取消勾选「自动报价」手工填写单价。`);
          }
          ln.price_mode = 'auto';
          ln.quote_ref = r.quoteRef;
        } else {
          const c = yuanToCents(r.price);
          if (!Number.isInteger(c) || c <= 0) throw new Error(`第 ${n} 行请填写正确的单价（元，最多两位小数，且大于0）`);
          ln.price_mode = 'manual';
          ln.unit_price_cents = c;
        }
        lines.push(ln);
      }
    }
    if (s.kind === 'transfer') {
      for (const [i, ln] of lines.entries()) {
        if (!ln.from_location_id) throw new Error(`第 ${i + 1} 行请选择调出库位`);
        if (!ln.to_location_id) throw new Error(`第 ${i + 1} 行请选择调入库位`);
      }
    }
    if (s.meta.isReturn && !s.refDocumentId) throw new Error('请先选择退货原单');

    const payload = {
      kind: s.kind, request_id: s.savingRequestId,
      note: s.note || undefined, maker: operatorName(), warehouse_id: s.warehouseId || undefined,
      ref_document_id: s.refDocumentId || undefined, lines,
    };
    if (s.id) { payload.id = s.id; if (s.revision) payload.expected_revision = s.revision; }
    if (s.kind !== 'transfer' && s.kind !== 'stocktake') {
      if (s.partnerId) payload.partner_id = s.partnerId;
      else if (s.partner.trim()) payload.partner = s.partner.trim();
    }
    return payload;
  }

  async function saveOnly(s, root, silent) {
    if (s.saving) return null;
    s.error = ''; s.banner = '';
    let payload;
    try { payload = buildDraftPayload(s); }
    catch (e) { s.error = e.message; renderAll(root); return null; }
    s.saving = true; renderAll(root);
    try {
      const res = await host.action('save_doc_draft', payload);
      const d = res.data;
      s.id = d.id; s.docNo = d.doc_no; s.revision = d.revision;
      s.savingRequestId = host.uuid();
      rememberWarehouse(s.warehouseId);
      s.banner = '已保存，等待管理员在「审核」页审核（未动库存、未生成正式单据）。';
      markClean(s);
      if (!silent) notify('已保存，已送到「审核」页');
      return d;
    } catch (e) {
      s.error = '保存失败：' + (e.message || String(e));
      return null;
    } finally {
      s.saving = false;
      if (current === s) renderAll(root);
    }
  }

  // 写单据 → 保存 → 直接过账并打印（跳过审核，所有登录账号可用）
  async function saveAndPostPrint(s, root) {
    if (s.saving) return;
    s.error = ''; s.banner = ''; s.stockConflict = null;
    const d = await saveOnly(s, root, true);
    if (!d) return;
    s.saving = true;
    renderAll(root);
    try {
      const res = await host.action('post_doc_draft', {
        id: d.id, expected_revision: d.revision, reviewer: operatorName(),
        request_id: s.postRequestId,
      });
      const doc = (res && res.data) || {};
      const docId = doc.id || d.doc_no;
      s.status = 'posted';
      s.postedDoc = { id: docId };
      s.docNo = docId || s.docNo;
      s.postRequestId = host.uuid();
      s.banner = `已直接过账并打印，正式单号：${docId}，库存与流水已实时更新。`;
      await host.refresh();
      notify('已过账，单号 ' + docId);
      renderAll(root);
      if (docId) openPrintDialog({ documentIds: [docId] });
    } catch (e) {
      const code = e && e.code;
      if (code === 'STOCK_CHANGED' && s.kind === 'stocktake') {
        s.stockConflict = { message: (e && e.message) || '', details: (e && e.details) || null };
        s.error = '直接过账未通过：账面库存已发生变化，单据已保存为待审核（库存未改动）。\n'
          + ((e && e.message) || String(e))
          + '\n请在「审核」页重新审核，或修改后再保存。';
      } else {
        s.error = '直接过账未通过，单据已保存为待审核（库存未改动）：\n' + ((e && e.message) || String(e));
      }
      s.postRequestId = host.uuid();
      renderAll(root);
    } finally {
      s.saving = false;
      if (current === s) renderAll(root);
    }
  }

  async function voidDraft(s, root) {
    if (!s.id) return;
    const reason = window.prompt('请输入作废原因（可选）：', '误录入作废');
    if (reason === null) return;
    try {
      await host.action('void_doc_draft', { id: s.id, reason: reason || undefined, expected_revision: s.revision || undefined, request_id: host.uuid() });
      s.status = 'void'; s.banner = '该单据已作废，未产生任何库存变动。';
      renderAll(root);
      notify('已作废');
    } catch (e) {
      s.error = '作废失败：' + (e.message || String(e));
      renderAll(root);
    }
  }

  // ---------------- 打印预览 ----------------
  function pad2(n) { return String(n).padStart(2, '0'); }

  // 把当前草稿整理成打印引擎认识的单据数据（只用于预览排版，不落库、不生成单据）
  function buildDraftPreviewPayload(s) {
    const whName = (wid) => { const w = (cache.warehouses || []).find((x) => x.id === wid); return w ? w.name : (wid || ''); };
    const isAmt = s.kind === 'purchase' || s.kind === 'sale' || s.meta.isReturn;
    const lines = [];
    for (const r of s.rows) {
      if (!r.sku || !r.unit) continue;
      const factor = Number(r.unitFactor) > 0 ? Number(r.unitFactor) : 1;
      const base = {
        line_no: lines.length + 1, sku: r.sku, name: r.name || '', unit: r.unit, unit_factor: factor, base_unit: r.baseUnit || r.unit,
        warehouse_id: s.warehouseId || '', warehouse_name: whName(s.warehouseId), location_id: r.locId || '', location_code: r.locId || '',
        ref_document_id: s.refDocumentId || '', ref_line_no: r.refLineNo || null,
      };
      if (s.kind === 'stocktake') {
        if (r.counted === '' || r.counted == null || !Number.isFinite(Number(r.counted))) continue;
        const cnt = Number(r.counted);
        const book = r.stockQty != null ? Number(r.stockQty) : null;
        lines.push(Object.assign(base, {
          quantity: cnt, base_quantity: cnt, unit_price_cents: null, total_cents: null,
          book_quantity: book, counted_quantity: cnt, counted_input: String(cnt), delta: book != null ? cnt - book : null, reason: r.reason || '',
        }));
        continue;
      }
      const qty = Number(r.qty);
      if (!Number.isFinite(qty) || qty <= 0) continue;
      const unitPrice = (s.kind === 'transfer') ? null
        : (r.priceMode === 'auto' ? Math.max(0, Math.round(Number(r.price || 0) * 100)) : (Math.max(0, Number(yuanToCents(r.price)) || 0)));
      const prod = (host.getState().products || []).find((x) => x.sku === r.sku) || {};
      const ln = Object.assign(base, {
        quantity: qty, base_quantity: qty * factor,
        unit_price_cents: unitPrice, total_cents: unitPrice != null ? qty * unitPrice : null,
        barcode: r.barcode || prod.barcode || '',
        spec: r.spec || prod.spec || '',
        line_note: r.line_note || r.note || '',
      });
      if (s.kind === 'transfer') {
        Object.assign(ln, {
          warehouse_name: '', location_code: '',
          from_warehouse_id: r.fromWh || s.warehouseId || '', from_warehouse_name: whName(r.fromWh || s.warehouseId), from_location_id: r.fromLoc || '', from_location_code: r.fromLoc || '',
          to_warehouse_id: r.toWh || s.toWarehouseId || s.warehouseId || '', to_warehouse_name: whName(r.toWh || s.toWarehouseId || s.warehouseId), to_location_id: r.toLoc || '', to_location_code: r.toLoc || '',
        });
      }
      lines.push(ln);
    }
    const total = isAmt ? lines.reduce((a, l) => a + (l.total_cents || 0), 0) : null;
    const byUnit = new Map(); const byBase = new Map();
    for (const l of lines) {
      byUnit.set(l.unit, (byUnit.get(l.unit) || 0) + Number(l.quantity || 0));
      if (l.base_unit) byBase.set(l.base_unit, (byBase.get(l.base_unit) || 0) + Number(l.base_quantity || 0));
    }
    const d = new Date();
    const created = d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    const label = s.docNo || '待审核（未过账）';
    return {
      id: label, doc_no: label, kind: s.kind, kind_label: s.meta.label, direction_label: s.meta.label,
      created_at: created, partner_id: s.partnerId || '', partner: s.partner || '',
      warehouse_id: s.warehouseId || '', warehouse_name: whName(s.warehouseId), location_code: '',
      note: s.note || '', maker: operatorName(), total_cents: total, total_upper: '',
      ref_document_id: s.refDocumentId || '',
      from_warehouse_name: s.kind === 'transfer' ? whName(s.warehouseId) : '',
      to_warehouse_name: s.kind === 'transfer' ? whName(s.toWarehouseId || s.warehouseId) : '',
      qty_summary: Array.from(byUnit, ([u, q]) => q + u).join(' / '),
      qty_total: lines.reduce((a, l) => a + (Number(l.quantity) || 0), 0),
      base_qty_summary: Array.from(byBase, ([u, q]) => q + u).join(' / '),
      partner_snapshot: { phone: r0Phone(s) || '' },
      lines, _draft_preview: true,
    };
  }

  function r0Phone(s) {
    try {
      const list = (cache.partners && cache.partners[s.meta.isReturn ? (s.kind === 'purchase_return' ? 'supplier' : 'customer') : (s.kind === 'purchase' ? 'supplier' : 'customer')]) || [];
      const found = list.find((x) => x.id === s.partnerId);
      return found ? (found.phone || '') : '';
    } catch (_) { return ''; }
  }

  function openPrintDialog(params) {
    if (window.DajuPrinting && typeof window.DajuPrinting.openPrint === 'function') {
      return window.DajuPrinting.openPrint(params);
    }
    host.openView('print-center', params);
  }

  function openPrintPreview(s, root) {
    if (s.status === 'posted' && s.postedDoc) { openPrintDialog({ documentIds: [s.postedDoc.id] }); return; }
    const payload = buildDraftPreviewPayload(s);
    if (!payload.lines.length) {
      s.error = '还没有可预览的明细：请至少填一行商品、单位和数量，再点「打印预览」。';
      renderAll(root);
      return;
    }
    s.error = '';
    openPrintDialog({ previewPayload: payload });
  }

  function openQuickProductModal() {
    // 通过宿主接口打开商品表单，不再依赖页面上恰好存在某个全局按钮
    if (host && typeof host.openProductModal === 'function') host.openProductModal();
  }

  function openProductPicker(s, root, opener) {
    if (!s || s.status !== 'draft' || s.saving) return;
    const overlay = el('div', { class: 'dw-picker-backdrop' });
    const titleId = 'dw-picker-title-' + (++fieldSeq);
    const box = el('div', { class: 'modal dw-picker-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId });
    const listBox = el('div', { class: 'dw-picker-list', role: 'listbox', 'aria-label': '商品列表' });
    const search = el('input', {
      class: 'input', type: 'search', placeholder: '搜索名称 / SKU / 条码，↑↓ 选择，回车加入',
      'aria-label': '搜索商品', autocomplete: 'off',
    });
    const status = el('span', { class: 'dw-picker-status', role: 'status', 'aria-live': 'polite' });
    const prevActive = opener || document.activeElement;
    let items = [];
    let cursor = -1;
    let added = 0;
    let closed = false;
    let searchComposing = false;

    function pickerFocusables() {
      return Array.from(box.querySelectorAll('button:not(:disabled), input:not(:disabled), [tabindex="0"]'))
        .filter((n) => n.getAttribute('tabindex') !== '-1' && n.offsetParent !== null);
    }
    function onDocKeyDown(e) {
      if (searchComposing || e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        close('escape');
        return;
      }
      if (e.key === 'Tab') {
        const f = pickerFocusables();
        if (!f.length) return;
        const first = f[0];
        const last = f[f.length - 1];
        const active = document.activeElement;
        if (e.shiftKey && (active === first || !box.contains(active))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (active === last || !box.contains(active))) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    function close(reason) {
      if (closed) return;
      closed = true;
      if (closeLivePicker === close) closeLivePicker = null;
      document.removeEventListener('keydown', onDocKeyDown, true);
      overlay.remove();
      if (reason === 'cleanup') return;
      let target = prevActive;
      if (!target || !target.isConnected) target = root ? root.querySelector('[data-dw-picker-trigger="1"]') : null;
      if (target && typeof target.focus === 'function' && target.isConnected) target.focus();
    }

    const paintCursor = () => {
      if (!items.length) return;
      Array.from(listBox.children).forEach((node, i) => {
        if (!node.classList || !node.classList.contains('dw-picker-item')) return;
        const on = i === cursor;
        node.classList.toggle('is-cursor', on);
        node.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      const cur = listBox.children[cursor];
      if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
    };

    const renderList = (keepCursor = false) => {
      listBox.replaceChildren();
      const raw = search.value.trim();
      const kw = raw.toLowerCase();
      const all = host.getState().products || [];
      items = dedupeProductsByName(kw
        ? all.filter((p) => [p.name, p.sku, p.barcode, p.spec, p.brand, p.category, p.subcategory].some((v) => String(v || '').toLowerCase().includes(kw)))
        : all).slice(0, 80);
      if (!keepCursor) {
        let exactIdx = -1;
        if (raw) {
          exactIdx = items.findIndex((p) => String(p.barcode || '').trim().toLowerCase() === kw);
          if (exactIdx < 0) exactIdx = items.findIndex((p) => String(p.sku || '').trim().toLowerCase() === kw);
        }
        cursor = exactIdx;
      } else if (cursor >= items.length) {
        cursor = -1;
      }
      if (!items.length) {
        cursor = -1;
        listBox.appendChild(el('p', { class: 'field-hint dw-picker-empty', text: '没有匹配商品' }));
        return;
      }
      items.forEach((p, i) => {
        listBox.appendChild(el('button', {
          type: 'button', role: 'option', tabindex: '-1',
          class: 'dw-picker-item' + (i === cursor ? ' is-cursor' : ''),
          'aria-selected': i === cursor ? 'true' : 'false',
          onmousedown: (ev) => ev.preventDefault(),
          onclick: () => addProduct(p),
        },
          el('div', { class: 'dw-picker-info' },
            productTitleNode(p),
            productTagsNode(p),
            el('span', {
              class: 'dw-picker-sub',
              text: [
                `库存 ${p.stock} ${p.unit}`,
                p.sale_price_cents ? host.formatMoney(p.sale_price_cents) + ' / ' + p.unit : '',
              ].filter(Boolean).join(' · '),
            })),
          el('span', { class: 'dw-picker-add', text: '加入' })));
      });
      paintCursor();
    };

    const addProduct = async (p) => {
      if (!p || closed) return;
      let row = s.rows.find((r) => !r.sku);
      if (!row) { row = newRow(); s.rows.push(row); }
      await applyProductToRow(s, row, p);
      if (isTradeKind(s) && s.status === 'draft') s.activeRowRid = row.rid;
      if (current !== s || closed) return;
      added += 1;
      status.textContent = `已加入 ${added} 行 · ${p.name}（${p.sku}）`;
      renderAll(root);
      if (closed) return;
      search.value = '';
      cursor = -1;
      renderList(false);
      search.focus();
    };

    search.addEventListener('compositionstart', () => { searchComposing = true; });
    search.addEventListener('compositionend', () => {
      searchComposing = false;
      cursor = -1;
      renderList(false);
    });
    search.addEventListener('input', (ev) => {
      if (searchComposing || ev.isComposing) return;
      cursor = -1;
      renderList(false);
    });
    search.addEventListener('keydown', (ev) => {
      if (searchComposing || ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!items.length) return;
        if (cursor < 0) cursor = ev.key === 'ArrowDown' ? 0 : items.length - 1;
        else cursor = (cursor + (ev.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        paintCursor();
        return;
      }
      if (ev.key === 'Enter') {
        ev.preventDefault();
        const raw = search.value.trim();
        if (cursor >= 0 && items[cursor]) { addProduct(items[cursor]); return; }
        if (raw) { const exact = findExactProduct(raw); if (exact) addProduct(exact); }
      }
    });
    renderList(false);
    box.append(
      el('div', { class: 'modal-head' },
        el('h2', { id: titleId, text: '从商品档案快速选品' }),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', html: window.dajuUiIcon ? window.dajuUiIcon.x(16) : '×', onclick: () => close('x') })),
      el('div', { class: 'modal-body' }, search, listBox),
      el('div', { class: 'modal-foot' },
        status,
        el('button', { type: 'button', class: 'btn btn-primary', text: '完成', onclick: () => close('done') })),
    );
    overlay.appendChild(box);
    // 自带遮罩类名 + 阻止冒泡：不触发宿主 document 上基于 .modal-backdrop 的 closeModal('')
    overlay.addEventListener('click', (e) => { e.stopPropagation(); if (e.target === overlay) close('backdrop'); });
    document.body.appendChild(overlay);
    document.addEventListener('keydown', onDocKeyDown, true);
    closeLivePicker = close;
    setTimeout(() => { if (!closed) search.focus(); }, 30);
  }

  window.DajuDocs = { register };
}
