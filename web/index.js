/* 大橘进销存 — 仓库看板（默认）与布局调整（编辑模式）
 * 纯原生 DOM + SVG，无外部依赖。坐标单位 mm，右手系、俯视绕 Z 逆时针为正。
 */
(function () {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const STOCKABLE = new Set(['bin', 'staging']);
  const TYPE_META = {
    zone:     { label: '分区',   color: '#8B5CF6', bg: '#F5F3FF', w: 9000, d: 5000, h: 3600, prefix: 'Q' },
    shelf:    { label: '货架',   color: '#EA580C', bg: '#FFF7ED', w: 3600, d: 1000, h: 3600, prefix: 'A' },
    bin:      { label: '货格',   color: '#2563EB', bg: '#EFF6FF', w: 1000, d: 800,  h: 1000, prefix: 'B' },
    staging:  { label: '暂存位', color: '#0D9488', bg: '#F0FDFA', w: 2000, d: 1500, h: 1500, prefix: 'Z' },
    aisle:    { label: '通道',   color: '#A8A29E', bg: '#F5F5F4', w: 6000, d: 1400, h: 50,   prefix: 'TD' },
    gate:     { label: '出入口', color: '#16A34A', bg: '#F0FDF4', w: 2400, d: 300,  h: 2800, prefix: 'CK' },
    obstacle: { label: '障碍物', color: '#78716C', bg: '#E7E5E4', w: 1000, d: 1000, h: 2000, prefix: 'ZD' },
  };
  const ADD_TYPES = ['zone', 'shelf', 'bin', 'staging', 'aisle', 'gate', 'obstacle'];
  const DRAFT_PREFIX = 'daju.wh.layoutDraft.v2.';
  const LAST_WH_KEY = 'daju.wh.lastWarehouse';

  const STATUS_STYLE = {
    empty:    { label: '空位',     fill: '#FFFFFF', stroke: '#B7C3B2' },
    occupied: { label: '有货',     fill: '#EAF6EE', stroke: '#1E7F43' },
    near:     { label: '接近上限', fill: '#FFFBEB', stroke: '#D97706' },
    full:     { label: '已满',     fill: '#FEF2F2', stroke: '#DC2626' },
    disabled: { label: '停用',     fill: '#F3F4F6', stroke: '#A8A29E' },
    nonstock: { label: '非存储',   fill: '#F8F7F4', stroke: '#CFC9C0' },
  };
  // 状态的非颜色标记：图例、节点、状态胶囊共用，避免只靠颜色区分
  const STATUS_GLYPH = {
    empty: '○', occupied: '✓', near: '!', full: '×', disabled: '–', nonstock: '·',
  };
  const KIND_LABEL = {
    purchase: '采购入库', sale: '销售出库', transfer: '库存调拨', stocktake: '盘点调整',
    purchase_return: '采购退货', sale_return: '销售退回',
  };

  let host = null;

  // ---------------- 纯几何函数（保留旧导出契约） ----------------
  function rad(deg) { return (Number(deg) || 0) * Math.PI / 180; }
  function trig(deg) {
    const d = ((Number(deg) || 0) % 360 + 360) % 360;
    if (d === 0) return { c: 1, s: 0 };
    if (d === 90) return { c: 0, s: 1 };
    if (d === 180) return { c: -1, s: 0 };
    if (d === 270) return { c: 0, s: -1 };
    return { c: Math.cos(rad(d)), s: Math.sin(rad(d)) };
  }
  function roundClean(n) {
    const v = Math.round(n * 1000) / 1000;
    return Object.is(v, -0) || Math.abs(v) < 1e-9 ? 0 : v;
  }
  function normAngle(deg) {
    let d = (Number(deg) || 0) % 360;
    if (d > 180) d -= 360;
    if (d <= -180) d += 360;
    return roundClean(d);
  }
  function localToWorldOffset(lx, ly, lz, lrot, parent) {
    const { c, s } = trig(parent ? parent.rot : 0);
    return {
      x: roundClean((parent ? parent.x : 0) + lx * c - ly * s),
      y: roundClean((parent ? parent.y : 0) + lx * s + ly * c),
      z: roundClean((parent ? parent.z : 0) + lz),
      rot: roundClean((parent ? parent.rot : 0) + (lrot || 0)),
    };
  }
  function worldOffsetToLocal(wx, wy, wz, wrot, parent) {
    const { c, s } = trig(parent ? parent.rot : 0);
    const dx = wx - (parent ? parent.x : 0);
    const dy = wy - (parent ? parent.y : 0);
    return {
      x: roundClean(dx * c + dy * s),
      y: roundClean(-dx * s + dy * c),
      z: roundClean(wz - (parent ? parent.z : 0)),
      rot: normAngle((wrot || 0) - (parent ? parent.rot : 0)),
    };
  }
  function worldPosition(loc, byId) {
    if (!loc) return { x: 0, y: 0, z: 0, rot: 0 };
    function compute(node, stack) {
      const nx = Number(node.x) || 0, ny = Number(node.y) || 0, nz = Number(node.z) || 0;
      const nr = Number(node.rotation_z) || 0;
      const pid = node.parent_id;
      if (!pid || !byId || !byId.has(pid) || stack.has(pid)) {
        return { x: nx, y: ny, z: nz, rot: nr };
      }
      const next = new Set(stack);
      next.add(pid);
      return localToWorldOffset(nx, ny, nz, nr, compute(byId.get(pid), next));
    }
    return compute(loc, new Set([loc.id]));
  }
  function project(wx, wy, depth, view) {
    return { sx: view.left + wx * view.scale, sy: view.top + (depth - wy) * view.scale };
  }
  function unproject(sx, sy, depth, view) {
    return { x: (sx - view.left) / view.scale, y: depth - (sy - view.top) / view.scale };
  }
  function footprintWorld(loc, byId) {
    const w = worldPosition(loc, byId);
    const W = Number(loc.width) || 0, D = Number(loc.depth) || 0;
    const { c, s } = trig(w.rot);
    const corners = [[-W / 2, -D / 2], [W / 2, -D / 2], [W / 2, D / 2], [-W / 2, D / 2]].map(([lx, ly]) => ({
      x: w.x + lx * c - ly * s,
      y: w.y + lx * s + ly * c,
    }));
    return { center: w, corners };
  }
  function isDescendant(childId, ancestorId, byId) {
    let cur = byId.get(childId);
    const seen = new Set();
    while (cur && cur.parent_id && !seen.has(cur.parent_id)) {
      seen.add(cur.parent_id);
      if (cur.parent_id === ancestorId) return true;
      cur = byId.get(cur.parent_id);
    }
    return false;
  }

  // ---------------- 通用工具 ----------------
  function byIdMap(list) {
    const m = new Map();
    (list || []).forEach((l) => m.set(String(l.id), l));
    return m;
  }
  function num(v, fallback) {
    const n = Number(v);
    return Number.isFinite(n) ? n : (fallback == null ? 0 : fallback);
  }
  function clamp(v, min, max) { return Math.max(min, Math.min(max, v)); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }
  function fmtQty(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return String(n);
    return v.toLocaleString('zh-CN', { maximumFractionDigits: 3 });
  }
  function fmtMeters(mm) {
    const m = (Number(mm) || 0) / 1000;
    return (Math.round(m * 100) / 100) + ' m';
  }
  function fmtTime(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16).replace('T', ' ');
    return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
  }
  function debounce(fn, ms) {
    let t = null;
    return function (...args) {
      clearTimeout(t);
      t = setTimeout(() => fn.apply(this, args), ms);
    };
  }
  function svgEl(tag, attrs, text) {
    const n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        n.setAttribute(k, String(v));
      }
    }
    if (text != null) n.textContent = String(text);
    return n;
  }
  function el(tag, className, text) {
    const n = document.createElement(tag);
    if (className) n.className = className;
    if (text != null) n.textContent = String(text);
    return n;
  }
  function uid(prefix) {
    const raw = (host && typeof host.uuid === 'function') ? host.uuid() : String(Date.now() + Math.random());
    return (prefix || 'WH') + '-' + String(raw).replace(/[^A-Za-z0-9]/g, '').slice(0, 12).toUpperCase();
  }
  function notify(msg, isError) {
    if (host && typeof host.toast === 'function') host.toast(msg, !!isError);
  }
  function describeError(err) {
    if (!err) return '操作失败';
    let msg = err.message || String(err);
    if (err.code === 'LAYOUT_CONFLICT') {
      msg = '仓库布局已被更新（版本冲突：服务器版本与当前草稿不一致）。当前草稿已保留。';
    } else if (err.code === 'LOCATION_NOT_EMPTY') {
      msg = '库位内还有库存，不能停用或改为非存储类型，请先移库或出库。';
    }
    return msg;
  }
  function clone(v) { return JSON.parse(JSON.stringify(v)); }

  // ---------------- 状态 ----------------
  const S = {
    hostMounted: false,
    root: null,
    mode: 'board',
    tool: 'select',
    warehouses: [],
    warehouseId: '',
    warehouse: null,
    layoutRevision: 1,
    baseline: [],
    locations: [],
    stocks: [],
    summary: null,
    categoryFilter: '',
    brandFilter: '',
    catalogStats: null,
    selectedId: null,
    query: '',
    otherMaps: new Map(),
    searchOtherLoading: false,
    loadingList: false,
    loadingMap: false,
    listError: '',
    mapError: '',
    dirtyIds: new Set(),
    archiveIds: new Set(),
    undo: [],
    redo: [],
    view: { scale: 0.02, left: 40, top: 40 },
    fittedKey: '',
    userZoomed: false,
    inspectorCollapsed: false,
    inspectorManual: false,
    dragging: null,
    suppressClick: false,
    spaceDown: false,
    openForm: null,
    savingLayout: false,
    saveError: '',
    saveErrorCode: '',
    savingWarehouse: false,
    locationStock: null,
    locationStockLoading: false,
    movements: null,
    movementsLoading: false,
    detailToken: 0,
    crossSearchToken: 0,
    _mapFocusId: null,
    _mapOrder: [],
  };
  const ui = { els: {}, resizeObserver: null, shellObserver: null };

  // ---------------- 查询派生 ----------------
  function mapById() { return byIdMap(S.locations); }
  function isChainActive(loc, byId) {
    let cur = loc, guard = 0;
    const map = byId || mapById();
    while (cur) {
      if (cur.active === false) return false;
      const pid = cur.parent_id ? String(cur.parent_id) : null;
      if (!pid) return true;
      if (++guard > 100) return false;
      cur = map.get(pid);
    }
    return false;
  }
  function activeLocs() {
    const byId = mapById();
    return S.locations.filter((l) => l.active !== false && isChainActive(l, byId));
  }
  function productMatchesFilter(s) {
    if (S.categoryFilter && (s.category || '未分类') !== S.categoryFilter) return false;
    if (S.brandFilter && (s.brand || '未识别') !== S.brandFilter) return false;
    return true;
  }
  function filteredStocks() { return S.stocks.filter((s) => Number(s.qty_base) > 0 && productMatchesFilter(s)); }
  function allStockProducts() {
    const state = (host && typeof host.getState === 'function' && host.getState()) || {};
    return state.products || [];
  }
  function stocksAt(locId) {
    return S.stocks.filter((s) => String(s.location_id) === String(locId) && Number(s.qty_base) > 0);
  }
  function occupancy(loc) {
    if (loc.active === false || !isChainActive(loc)) return { key: 'disabled', ...STATUS_STYLE.disabled, rows: [], ratio: null };
    if (!STOCKABLE.has(loc.object_type)) return { key: 'nonstock', ...STATUS_STYLE.nonstock, rows: [], ratio: null };
    const rows = stocksAt(loc.id);
    if (!rows.length) return { key: 'empty', ...STATUS_STYLE.empty, rows, ratio: null };
    const cap = loc.capacity != null && loc.capacity !== '' ? Number(loc.capacity) : null;
    if (cap && cap > 0) {
      const unit = loc.capacity_unit || (rows.every((r) => r.base_unit === rows[0].base_unit) ? rows[0].base_unit : '');
      const sameUnit = !loc.capacity_unit || rows.every((r) => (r.base_unit || '') === unit);
      if (sameUnit && unit) {
        const sum = rows.reduce((a, r) => a + Number(r.qty_base || 0), 0);
        const ratio = sum / cap;
        const key = ratio >= 1 ? 'full' : ratio >= 0.8 ? 'near' : 'occupied';
        return { key, ...STATUS_STYLE[key], rows, ratio };
      }
    }
    return { key: 'occupied', ...STATUS_STYLE.occupied, rows, ratio: null };
  }
  function ancestorChain(loc) {
    const map = mapById();
    const chain = [];
    let cur = loc, guard = 0;
    while (cur && guard++ < 100) {
      chain.unshift(cur);
      cur = cur.parent_id ? map.get(String(cur.parent_id)) : null;
    }
    return chain;
  }
  function shelfOf(loc) {
    const chain = ancestorChain(loc);
    for (let i = chain.length - 1; i >= 0; i--) {
      if (chain[i].object_type === 'shelf') return chain[i];
    }
    return null;
  }
  function zoneOf(loc) {
    const chain = ancestorChain(loc);
    for (let i = chain.length - 1; i >= 0; i--) {
      if (chain[i].object_type === 'zone') return chain[i];
    }
    return null;
  }
  function pathLabel(loc, withLevel) {
    const parts = ancestorChain(loc).map((l) => l.code);
    let s = parts.join(' / ');
    if (withLevel && STOCKABLE.has(loc.object_type)) s += ' · 第' + (loc.level || 1) + '层';
    return s || loc.code;
  }
  // 状态胶囊：颜色之外始终带一个符号 + 文字标签
  function statusPillHtml(occ) {
    const glyph = STATUS_GLYPH[occ.key] || '';
    return `<span class="wh-status-pill is-${esc(occ.key)}">` +
      (glyph ? `<i class="wh-status-glyph" aria-hidden="true">${esc(glyph)}</i>` : '') +
      `${esc(occ.label)}</span>`;
  }
  // 平面图节点的无障碍名称：类型/编码/名称/停用/占用状态/库存数量/容量占比/选中态
  function nodeAriaLabel(loc, occ) {
    const meta = TYPE_META[loc.object_type] || TYPE_META.bin;
    const parts = [meta.label, String(loc.code || '')];
    if (loc.name && loc.name !== loc.code) parts.push(loc.name);
    if (loc.active === false) parts.push('已停用');
    if (loc.object_type === 'shelf') {
      const kids = S.locations.filter((l) => String(l.parent_id) === String(loc.id) && STOCKABLE.has(l.object_type)).length;
      if (kids) parts.push('下辖 ' + kids + ' 个货位');
    }
    if (STOCKABLE.has(loc.object_type)) {
      const o = occ || occupancy(loc);
      if (o.key !== 'disabled') {
        parts.push(o.label);
        if (o.rows && o.rows.length) {
          const shown = o.rows.slice(0, 3).map((r) => fmtQty(r.qty_base) + (r.base_unit || '')).join('、');
          parts.push('库存 ' + shown + (o.rows.length > 3 ? ' 等 ' + o.rows.length + ' 种' : ''));
        } else {
          parts.push('无库存');
        }
        if (o.ratio != null) parts.push('占用 ' + Math.round(o.ratio * 100) + '%');
      } else if (loc.active !== false) {
        parts.push('已停用');
      }
    }
    if (loc.id === S.selectedId) parts.push('已选中');
    return parts.join('，');
  }
  function lowStockProducts() {
    const ps = (host && typeof host.getState === 'function' && (host.getState().products || [])) || [];
    return ps.filter((p) => Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock));
  }
  function queryMatches(loc, q) {
    const needle = String(q || '').trim().toLowerCase();
    if (!needle) return true;
    if (String(loc.code || '').toLowerCase().includes(needle)) return true;
    if (String(loc.name || '').toLowerCase().includes(needle)) return true;
    return stocksAt(loc.id).some(s => matchesStock(s, needle));
  }
  function matchesStock(s, needle) {
    return productMatchesFilter(s) && [s.sku, s.name, s.brand, s.barcode, s.spec].some(v => String(v || '').toLowerCase().includes(needle));
  }
  function matchDetails(loc, q) {
    const needle = String(q || '').trim().toLowerCase();
    const rows = stocksAt(loc.id).filter(s => needle && matchesStock(s, needle));
    return { rows };
  }
  function isEmptyWarehouse() {
    const defId = S.warehouse && S.warehouse.default_location_id;
    const objs = activeLocs().filter((l) => {
      if (l.object_type === 'staging' && (l.id === defId || l.code === 'DEFAULT') && !l._isNew) return false;
      return ['zone', 'shelf', 'bin', 'staging'].includes(l.object_type);
    });
    return objs.length === 0;
  }

  // ---------------- 本地草稿保护 ----------------
  function storageGet(k) { try { return window.localStorage.getItem(k); } catch (_) { return null; } }
  function storageSet(k, v) { try { if (v == null) window.localStorage.removeItem(k); else window.localStorage.setItem(k, v); } catch (_) {} }
  function draftKey(whId) { return DRAFT_PREFIX + whId; }
  function hasUnsaved() { return S.dirtyIds.size > 0 || S.archiveIds.size > 0; }
  function saveDraftToStorage() {
    if (!S.warehouseId) return;
    if (!hasUnsaved()) { storageSet(draftKey(S.warehouseId), null); return; }
    storageSet(draftKey(S.warehouseId), JSON.stringify({
      revision: S.layoutRevision, savedAt: Date.now(), locations: S.locations,
      dirtyIds: Array.from(S.dirtyIds), archiveIds: Array.from(S.archiveIds),
    }));
  }
  function clearStoredDraft(whId) { storageSet(draftKey(whId || S.warehouseId), null); }
  function readStoredDraft(whId) {
    try {
      const obj = JSON.parse(storageGet(draftKey(whId)) || 'null');
      if (obj && Array.isArray(obj.locations) && Array.isArray(obj.dirtyIds)) return obj;
    } catch (_) {}
    return null;
  }

  // ---------------- 数据加载 ----------------
  async function loadWarehouses() {
    S.loadingList = true;
    S.listError = '';
    renderAll();
    try {
      const res = await host.action('list_warehouses', {});
      S.warehouses = (res.data && res.data.items) || [];
    } catch (err) {
      S.listError = describeError(err);
      S.loadingList = false;
      renderAll();
      return;
    }
    S.loadingList = false;
    if (!S.warehouses.length) {
      S.warehouseId = ''; S.warehouse = null; S.locations = []; S.stocks = [];
      renderAll();
      return;
    }
    let target = S.warehouseId && S.warehouses.some((w) => w.id === S.warehouseId) ? S.warehouseId : null;
    if (!target) {
      const last = storageGet(LAST_WH_KEY);
      if (last && S.warehouses.some((w) => w.id === last)) target = last;
    }
    if (!target) target = (S.warehouses.find((w) => w.id === 'WH-DEFAULT') || S.warehouses.find((w) => w.active !== false) || S.warehouses[0]).id;
    renderWarehouseOptions();
    await loadMap(target, { fit: true, checkDraft: true });
  }

  async function loadMap(warehouseId, opts = {}) {
    if (!warehouseId) return false;
    if (warehouseId !== S.warehouseId && S.mode === 'edit' && hasUnsaved()) {
      saveDraftToStorage();
      notify('当前仓库的布局草稿已自动保存在本机，切回来会自动恢复');
    }
    const prevWh = S.warehouseId;
    const token = Symbol('map');
    loadMap._token = token;
    S.loadingMap = true;
    S.mapError = '';
    clearDraftState();
    renderAll();
    try {
      const res = await host.action('get_warehouse_map', { warehouse_id: warehouseId });
      if (loadMap._token !== token) return false;
      const d = res.data || {};
      if (prevWh !== warehouseId) { S.brandFilter = ''; S.categoryFilter = ''; }
      S.warehouseId = d.warehouse ? d.warehouse.id : warehouseId;
      S.warehouse = d.warehouse || S.warehouses.find((w) => w.id === warehouseId) || null;
      S.layoutRevision = Number(d.layout_revision || (S.warehouse && S.warehouse.layout_revision) || 1);
      S.baseline = clone(d.locations || []);
      S.locations = clone(d.locations || []);
      S.stocks = clone(d.stocks || []);
      S.summary = d.summary || null;
      S.loadingMap = false;
      storageSet(LAST_WH_KEY, S.warehouseId);

      const localDraft = opts.checkDraft !== false ? readStoredDraft(S.warehouseId) : null;
      if (localDraft && (localDraft.dirtyIds.length || localDraft.archiveIds.length)) {
        S.locations = clone(localDraft.locations);
        S.dirtyIds = new Set(localDraft.dirtyIds);
        S.archiveIds = new Set(localDraft.archiveIds || []);
        S.layoutRevision = localDraft.revision || S.layoutRevision;
        S.mode = 'edit'; S.tool = 'select';
        notify('已恢复你上次未保存的布局调整（草稿已自动保留在本机）');
      }

      S.selectedId = null;
      S._mapFocusId = null;
      S.userZoomed = false;
      S._mobileScrollInit = false;
      if (prevWh !== S.warehouseId || opts.fit) S.fittedKey = '';
      renderAll();
      return true;
    } catch (err) {
      if (loadMap._token !== token) return false;
      S.loadingMap = false;
      S.mapError = describeError(err);
      renderAll();
      return false;
    }
  }

  function clearDraftState() {
    S.dirtyIds = new Set();
    S.archiveIds = new Set();
    S.undo = []; S.redo = [];
    S.openForm = null;
    S.locationStock = null; S.movements = null;
    S.savingLayout = false;
    S.saveError = ''; S.saveErrorCode = '';
  }

  // ---------------- 搜索 ----------------
  function searchResults() {
    const q = S.query.trim().toLowerCase();
    if (!q) return [];
    const out = [];
    for (const loc of activeLocs()) {
      if (!STOCKABLE.has(loc.object_type) || !queryMatches(loc, q)) continue;
      const occ = occupancy(loc);
      const detail = matchDetails(loc, q);
      const showRows = detail.rows.length ? detail.rows : (occ.rows.length ? occ.rows.filter(productMatchesFilter) : [null]);
      for (const row of showRows.slice(0, 6)) {
        out.push({
          loc, whName: S.warehouse ? S.warehouse.name : '', whId: S.warehouseId,
          path: pathLabel(loc, true), sku: row ? row.sku : '', name: row ? row.name : '',
          qty: row ? row.qty_base : 0, unit: row ? row.base_unit : '',
          statusLabel: occ.label, statusKey: occ.key,
        });
      }
    }
    for (const [whId, map] of S.otherMaps.entries()) {
      if (whId === S.warehouseId) continue;
      const wh = S.warehouses.find((w) => w.id === whId);
      const wById = byIdMap(map.locations || []);
      for (const loc of (map.locations || [])) {
        if (loc.active === false || !STOCKABLE.has(loc.object_type) || !isChainActive(loc, wById)) continue;
        if (!matchOtherLoc(loc, map.stocks || [], q)) continue;
        const rows = (map.stocks || []).filter((s) => String(s.location_id) === String(loc.id) && Number(s.qty_base) > 0);
        const mRows = rows.filter(s => matchesStock(s, q));
        const useRows = mRows.length ? mRows : (rows.length ? rows.filter(productMatchesFilter) : [null]);
        for (const row of useRows.slice(0, 4)) {
          const chain = [];
          let cur = loc, g = 0;
          while (cur && g++ < 50) { chain.unshift(cur); cur = cur.parent_id ? wById.get(String(cur.parent_id)) : null; }
          out.push({
            loc, externalWhId: whId, whName: wh ? wh.name : whId, whId,
            path: chain.map((c) => c.code).join(' / ') + (loc.level ? ' · 第 ' + loc.level + ' 层' : ''),
            sku: row ? row.sku : '', name: row ? row.name : '', qty: row ? row.qty_base : 0, unit: row ? row.base_unit : '',
            statusLabel: row ? '有货' : '空位', statusKey: row ? 'occupied' : 'empty',
          });
        }
      }
    }
    return out;
  }
  function matchOtherLoc(loc, stocks, q) {
    if (String(loc.code || '').toLowerCase().includes(q) || String(loc.name || '').toLowerCase().includes(q)) return true;
    return stocks.some(s => s.qty_base > 0 && String(s.location_id) === String(loc.id) && matchesStock(s, q));
  }
  const loadOtherMapsDebounced = debounce(async () => {
    const q = S.query.trim();
    if (!q || S.mode !== 'board') return;
    const token = ++S.crossSearchToken;
    S.searchOtherLoading = true;
    if (S.query.trim()) renderInspector();
    await Promise.all(S.warehouses.map(async (w) => {
      if (w.id === S.warehouseId || S.otherMaps.has(w.id) || w.active === false) return;
      try {
        const res = await host.action('get_warehouse_map', { warehouse_id: w.id });
        S.otherMaps.set(w.id, res.data || {});
      } catch (_) {}
    }));
    if (token !== S.crossSearchToken) return;
    S.searchOtherLoading = false;
    renderInspector();
  }, 260);

  function onSearchInput(value) {
    S.query = value;
    if (ui.els.searchInput && ui.els.searchInput.value !== value) ui.els.searchInput.value = value;
    ui.els.searchClear.hidden = !value;
    renderMap({ preserveView: true });
    renderInspector();
    if (value.trim()) loadOtherMapsDebounced();
  }

  // ---------------- 骨架与全局事件（只绑定一次） ----------------
  // 左侧「添加对象」面板里每项的说明（一句话讲清楚它是什么）
  const ADD_DESC = {
    zone: '把仓库划成区域，方便归类（如 饮料区）',
    shelf: '放货格的架子，货格挂在货架下面',
    bin: '一个货位，商品放在这里，带库存状态',
    staging: '临时放货的地方（待检、待发）',
    aisle: '留出通道，方便搬运和行走',
    gate: '仓库的出入口位置',
    obstacle: '柱子、墙等不能放货的位置',
  };

  function mountShell(root) {
    root.innerHTML = '';
    root.classList.add('wh-root');
    const wrap = el('div', 'wh-app');
    wrap.innerHTML = `
      <div class="page-head wh-head">
        <div class="page-title-wrap">
          <div class="wh-title-line">
            <h1 class="page-title">仓库</h1>
            <span class="tag tag-ok wh-mode-badge" data-el="modeBadge">仓库看板</span>
            <span class="tag tag-amber" data-el="dirtyBadge" hidden>未保存</span>
          </div>
          <p class="page-desc" data-el="subtitle">选择库位查看存放商品，可直接办理出入库与移库</p>
        </div>
      </div>

      <div class="wh-banner-slot" data-el="banner" hidden></div>

      <div class="wh-toolbar" data-el="toolbar">
        <div class="wh-toolbar-group wh-board-tools" data-el="boardTools">
          <label class="wh-wh-pick">
            <span class="wh-wh-pick-label">仓库</span>
            <select class="select wh-warehouse-select" data-el="warehouseSelect" aria-label="选择仓库"></select>
          </label>
          <div class="search-field wh-search-wrap">
            <svg class="icon icon-16" aria-hidden="true"><use href="#i-search"></use></svg>
            <input type="search" class="wh-search-input" data-el="searchInput"
                   placeholder="商品名、品牌、条码、SKU 或库位…" aria-label="搜索商品或库位" autocomplete="off" />
            <button type="button" class="icon-btn icon-btn-xs wh-search-clear" data-el="searchClear" aria-label="清空搜索" hidden>×</button>
          </div>
        </div>
        <div class="wh-toolbar-group wh-board-actions" data-el="boardActions">
          <button type="button" class="btn btn-secondary wh-toolbar-btn" data-act="stocktake-warehouse">盘点</button>
          <button type="button" class="btn btn-secondary wh-toolbar-btn" data-act="enter-edit">调整布局</button>
          <button type="button" class="btn btn-ghost wh-toolbar-btn" data-act="new-warehouse">＋ 新建仓库</button>
        </div>
        <div class="wh-toolbar-group wh-edit-actions" data-el="editActions" hidden>
          <button type="button" class="btn btn-ghost wh-toolbar-btn" data-act="exit-edit">返回看板</button>
          <button type="button" class="wh-mini-btn wh-icon-btn" data-act="undo" title="撤销 (Ctrl+Z)" aria-label="撤销">↶</button>
          <button type="button" class="wh-mini-btn wh-icon-btn" data-act="redo" title="重做 (Ctrl+Y)" aria-label="重做">↷</button>
          <button type="button" class="btn btn-ghost wh-toolbar-btn" data-act="discard-layout">放弃修改</button>
          <button type="button" class="btn btn-primary wh-toolbar-btn" data-act="save-layout">保存布局</button>
        </div>
        <div class="wh-toolbar-meta" data-el="toolbarMeta"></div>
      </div>

      <div class="wh-body" data-el="body">
        <aside class="wh-add-panel" data-el="addPanel" hidden aria-label="添加对象">
          <div class="wh-add-head">
            <h3 class="panel-title">添加对象</h3>
            <p class="panel-sub">选一种类型，再到平面图上点一下放置</p>
          </div>
          <div class="wh-tool-group" role="group" aria-label="画布工具">
            <button type="button" class="wh-tool-btn is-active" data-tool="select" title="选择并拖动对象 (V)">选择</button>
            <button type="button" class="wh-tool-btn" data-tool="pan" title="拖动画布平移 (H / 空格)">平移</button>
          </div>
          <div class="wh-add-list">
            ${ADD_TYPES.map((t) => `<button type="button" class="wh-add-item" data-add-type="${t}">
              <span class="wh-add-swatch" style="background:${TYPE_META[t].bg};border-color:${TYPE_META[t].color}" aria-hidden="true"></span>
              <span class="wh-add-text"><b>${TYPE_META[t].label}</b><small>${ADD_DESC[t]}</small></span>
            </button>`).join('')}
          </div>
          <div class="wh-add-batch">
            <button type="button" class="btn btn-secondary wh-full-btn" data-act="open-batch">批量建货格</button>
            <p class="wh-field-hint">选好货架后，一次生成整齐的货格</p>
          </div>
          <div class="wh-add-shelves">
            <div class="wh-sec-title">已有货架 <span data-el="shelfCount"></span></div>
            <div data-el="shelfList"></div>
          </div>
          <p class="wh-toolbar-hint" data-el="toolbarHint">点击对象后可在右侧改属性，直接拖动可调整位置</p>
        </aside>
        <section class="wh-stage-card" aria-label="仓库平面图">
          <div class="wh-stage-head">
            <div class="wh-legend" data-el="legend" aria-label="库位状态图例">
              <span class="wh-lg-item"><i class="wh-dot is-empty" aria-hidden="true">○</i>空位</span>
              <span class="wh-lg-item"><i class="wh-dot is-occupied" aria-hidden="true">✓</i>有货</span>
              <span class="wh-lg-item"><i class="wh-dot is-near" aria-hidden="true">!</i>接近上限</span>
              <span class="wh-lg-item"><i class="wh-dot is-full" aria-hidden="true">×</i>已满</span>
              <span class="wh-lg-item"><i class="wh-dot is-disabled" aria-hidden="true">–</i>停用</span>
            </div>
            <div class="wh-stage-tools">
              <div class="wh-zoom-group" role="group" aria-label="画布缩放">
                <button type="button" class="wh-mini-btn" data-act="zoom-out" title="缩小" aria-label="缩小">−</button>
                <button type="button" class="wh-mini-btn wh-zoom-label" data-act="fit-view" title="适应全部仓库">适应画布</button>
                <button type="button" class="wh-mini-btn" data-act="zoom-in" title="放大" aria-label="放大">＋</button>
              </div>
              <button type="button" class="wh-mini-btn wh-panel-toggle" data-act="toggle-inspector" title="收起或展开右侧信息板">信息板</button>
            </div>
          </div>
          <p class="wh-mobile-edit-hint">手机上可以点选对象、修改名称和容量；拖动摆放、毫米级调整请在电脑上操作。</p>
          <div class="wh-canvas-wrap" data-el="canvasWrap">
            <p class="wh-sr-only" id="wh-map-help">仓库平面图。按 Tab 进入后，使用方向键在对象之间移动，按回车或空格选择对象，按 Esc 取消选择。</p>
            <svg class="wh-map-svg" data-el="svg" role="group" aria-label="仓库平面布局图" aria-describedby="wh-map-help"></svg>
            <div class="wh-map-tooltip" data-el="tooltip" hidden></div>
            <div class="wh-mobile-list" data-el="mobileList" hidden></div>
            <div class="wh-empty-overlay" data-el="emptyOverlay" hidden></div>
            <div class="wh-mobile-bar" data-el="mobileBar" hidden></div>
          </div>
        </section>
        <aside class="wh-inspector" data-el="inspector" aria-label="仓库与库位信息"></aside>
      </div>
    `;
    root.appendChild(wrap);

    const q = (sel) => wrap.querySelector(sel);
    ui.els = {
      wrap,
      modeBadge: q('[data-el="modeBadge"]'), dirtyBadge: q('[data-el="dirtyBadge"]'), subtitle: q('[data-el="subtitle"]'),
      warehouseSelect: q('[data-el="warehouseSelect"]'), searchInput: q('[data-el="searchInput"]'), searchClear: q('[data-el="searchClear"]'),
      boardActions: q('[data-el="boardActions"]'), editActions: q('[data-el="editActions"]'),
      toolbar: q('[data-el="toolbar"]'), toolbarMeta: q('[data-el="toolbarMeta"]'), boardTools: q('[data-el="boardTools"]'),
      addPanel: q('[data-el="addPanel"]'), shelfList: q('[data-el="shelfList"]'), shelfCount: q('[data-el="shelfCount"]'),
      toolbarHint: q('[data-el="toolbarHint"]'),
      banner: q('[data-el="banner"]'), body: q('[data-el="body"]'), canvasWrap: q('[data-el="canvasWrap"]'),
      svg: q('[data-el="svg"]'), tooltip: q('[data-el="tooltip"]'), emptyOverlay: q('[data-el="emptyOverlay"]'),
      inspector: q('[data-el="inspector"]'), mobileBar: q('[data-el="mobileBar"]'), mobileList: q('[data-el="mobileList"]'),
    };

    wrap.addEventListener('click', onClick);
    wrap.addEventListener('change', onChange);
    wrap.addEventListener('input', onInput);
    ui.els.warehouseSelect.addEventListener('change', (e) => {
      if (e.target.value !== S.warehouseId) loadMap(e.target.value, { fit: true, checkDraft: true });
    });
    ui.els.searchInput.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { onSearchInput(''); ui.els.searchInput.blur(); }
      if (e.key === 'Enter') {
        const r = searchResults();
        if (r.length) jumpToLocation(r[0].loc.id, r[0].externalWhId || null);
      }
    });
    ui.els.svg.addEventListener('pointerdown', onSvgPointerDown);
    ui.els.svg.addEventListener('keydown', onSvgKeyDown);
    ui.els.svg.addEventListener('focusin', onSvgFocusIn);
    ui.els.canvasWrap.addEventListener('wheel', onWheel, { passive: false });

    if (!S._globalBound) {
      S._globalBound = true;
      window.addEventListener('pointermove', onPointerMove);
      window.addEventListener('pointerup', onPointerUp);
      window.addEventListener('pointercancel', onPointerUp);
      window.addEventListener('daju:state-refreshed', onBackgroundRefresh);
      window.addEventListener('keydown', onKeyDown);
      window.addEventListener('keyup', onKeyUp);
      window.addEventListener('beforeunload', onBeforeUnload);
    }

    if (ui.resizeObserver) ui.resizeObserver.disconnect();
    let lastCwW = 0, lastCwH = 0;
    ui.resizeObserver = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => {
      if (!isWarehouseVisible()) return;
      const r = ui.els.canvasWrap.getBoundingClientRect();
      if (Math.abs(r.width - lastCwW) < 1 && Math.abs(r.height - lastCwH) < 1) return;
      lastCwW = r.width; lastCwH = r.height;
      syncViewportBox();
      updateLayoutClasses();
      renderMobileList();
      if (!S.userZoomed) fitView(false);
      else applyViewBox();
      if (!S.dragging && S.warehouse) renderMap({ preserveView: true });
    }) : null;
    if (ui.resizeObserver) ui.resizeObserver.observe(ui.els.canvasWrap);

    if (ui.shellObserver) ui.shellObserver.disconnect();
    const shell = document.querySelector('.app-shell');
    if (shell && typeof MutationObserver !== 'undefined') {
      ui.shellObserver = new MutationObserver(() => {
        // 视图隐藏时（切到别的页面）不需要重新适应画布
        if (!isWarehouseVisible()) return;
        updateLayoutClasses();
        if (S.inspectorManual === false) renderInspector();
        fitView(false);
        renderMap({ preserveView: true });
      });
      ui.shellObserver.observe(shell, { attributes: true, attributeFilter: ['class'] });
    }
  }

  // 编辑模式左侧面板：已有货架列表
  function renderAddPanelShelves() {
    const box = ui.els.shelfList;
    if (!box) return;
    const shelves = activeLocs().filter((l) => l.object_type === 'shelf');
    if (ui.els.shelfCount) ui.els.shelfCount.textContent = shelves.length ? shelves.length + ' 个' : '';
    box.innerHTML = shelves.length
      ? shelves.map((s) => `
          <div class="wh-shelf-edit-row">
            <div><b>${esc(s.code)}</b><small>${esc(s.name || '')}</small></div>
            <button type="button" class="wh-link-btn" data-act="search-locate" data-loc-id="${esc(s.id)}" aria-label="选中货架 ${esc(s.code)}">选中</button>
          </div>`).join('')
      : '<p class="wh-muted-note">还没有货架：点上方「货架」，再在平面图上点一下放置</p>';
  }

  // 手机端（看板模式）：货位列表优先，点一行选中该库位
  function mobileLocInfo(l) {
    const occ = occupancy(l);
    const shelf = shelfOf(l);
    const zone = zoneOf(l);
    const path = [zone ? zone.code : '', shelf ? shelf.code : ''].filter(Boolean).join(' / ');
    const qty = occ.rows.length
      ? occ.rows.map((r) => fmtQty(r.qty_base) + (r.base_unit || '')).join('、')
      : '空位';
    return { occ, path, qty };
  }
  function mobileLocButtonHtml(l) {
    const { occ, path, qty } = mobileLocInfo(l);
    const active = S.selectedId != null && String(l.id) === String(S.selectedId);
    return `<button type="button" class="wh-mloc${active ? ' is-active' : ''}" data-act="search-locate" data-loc-id="${esc(l.id)}" aria-pressed="${active ? 'true' : 'false'}">
        <span class="wh-mloc-top"><b>${esc(l.code)}</b>${statusPillHtml(occ)}</span>
        <span class="wh-mloc-sub">${esc(path || '直属仓库')}${l.name && l.name !== l.code ? ' · ' + esc(l.name) : ''}</span>
        <span class="wh-mloc-qty">${esc(qty)}</span>
      </button>`;
  }
  // 选中态就地切换，不重建列表，避免 390px 下列表滚动位置跳动
  function syncMobileListSelection() {
    const box = ui.els.mobileList;
    if (!box || box.hidden) return;
    const selected = S.selectedId != null ? String(S.selectedId) : null;
    box.querySelectorAll('.wh-mloc[data-loc-id]').forEach((btn) => {
      const active = !!selected && btn.getAttribute('data-loc-id') === selected;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }
  // 库存同步后就地更新每行的数量/状态文本，保留行顺序与滚动位置
  function updateMobileList() {
    const box = ui.els.mobileList;
    if (!box || box.hidden) return;
    const buttons = box.querySelectorAll('.wh-mloc[data-loc-id]');
    if (!buttons.length) { renderMobileList(); return; }
    const byId = mapById();
    for (const btn of buttons) {
      const id = btn.getAttribute('data-loc-id');
      const loc = S.locations.find((l) => String(l.id) === id);
      if (!loc || loc.active === false || !STOCKABLE.has(loc.object_type) || !isChainActive(loc, byId)) {
        renderMobileList();
        return;
      }
      const info = mobileLocInfo(loc);
      const codeEl = btn.querySelector('.wh-mloc-top b');
      if (codeEl && codeEl.textContent !== String(loc.code)) codeEl.textContent = loc.code;
      const pill = btn.querySelector('.wh-status-pill');
      const pillClass = 'wh-status-pill is-' + info.occ.key;
      const pillText = (STATUS_GLYPH[info.occ.key] || '') + info.occ.label;
      if (pill && (pill.className !== pillClass || pill.textContent !== pillText)) {
        pill.outerHTML = statusPillHtml(info.occ);
      }
      const sub = btn.querySelector('.wh-mloc-sub');
      const subText = (info.path || '直属仓库') + (loc.name && loc.name !== loc.code ? ' · ' + loc.name : '');
      if (sub && sub.textContent !== subText) sub.textContent = subText;
      const qtyEl = btn.querySelector('.wh-mloc-qty');
      if (qtyEl && qtyEl.textContent !== info.qty) qtyEl.textContent = info.qty;
      const active = S.selectedId != null && String(S.selectedId) === id;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    }
  }
  function renderMobileList() {
    const box = ui.els.mobileList;
    if (!box) return;
    const mobile = window.innerWidth <= 760;
    if (!mobile || !S.warehouse || S.mode !== 'board' || S.loadingMap || S.loadingList) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    const locs = activeLocs().filter((l) => STOCKABLE.has(l.object_type));
    if (!locs.length) { box.hidden = true; box.innerHTML = ''; return; }
    const order = { full: 0, near: 1, occupied: 2, empty: 3 };
    const sorted = locs.slice().sort((a, b) => {
      const oa = occupancy(a), ob = occupancy(b);
      return (order[oa.key] ?? 9) - (order[ob.key] ?? 9) || String(a.code).localeCompare(String(b.code), 'zh-CN');
    });
    box.hidden = false;
    box.innerHTML = sorted.map((l) => mobileLocButtonHtml(l)).join('');
  }
  function isWarehouseVisible() { return !!(S.root && !S.root.hidden && S.hostMounted); }

  // ---------------- 事件 ----------------
  function onClick(e) {
    const toolBtn = e.target.closest('[data-tool]');
    if (toolBtn) { setTool(toolBtn.dataset.tool); return; }
    const addBtn = e.target.closest('[data-add-type]');
    if (addBtn) { setTool('add:' + addBtn.dataset.addType); return; }
    const actBtn = e.target.closest('[data-act]');
    if (actBtn) { handleAction(actBtn.dataset.act, actBtn); return; }
    const hit = e.target.closest('[data-loc-id]');
    if (hit && !S.suppressClick) { selectLocation(hit.getAttribute('data-loc-id')); return; }
    if (e.target === ui.els.svg && (S.mode === 'board' || S.tool === 'select')) selectLocation(null);
  }

  async function handleAction(act, btn) {
    switch (act) {
      case 'enter-edit': enterEditMode(); break;
      case 'exit-edit': exitEditMode(); break;
      case 'save-layout': await saveLayout(); break;
      case 'discard-layout': discardLayoutChanges(); break;
      case 'reload-latest': await reloadLatestLayout(); break;
      case 'retry-map': await loadMap(S.warehouseId, { fit: true, checkDraft: false }); break;
      case 'retry-list': await loadWarehouses(); break;
      case 'stocktake-warehouse': await openOrderModal('stocktake', {}); break;
      case 'new-warehouse':
        S.openForm = S.openForm === 'new-warehouse' ? null : 'new-warehouse';
        S.selectedId = null;
        S.inspectorManual = false; S.inspectorCollapsed = false;
        renderAll();
        scrollMobileInspector();
        break;
      case 'edit-warehouse':
        S.openForm = 'edit-warehouse';
        S.inspectorManual = false; S.inspectorCollapsed = false;
        renderAll();
        scrollMobileInspector();
        break;
      case 'toggle-inspector':
        if (!S.inspectorManual) {
          S.inspectorManual = true;
          S.inspectorCollapsed = isInspectorEffectivelyCollapsed();
        }
        S.inspectorCollapsed = !S.inspectorCollapsed;
        updateLayoutClasses();
        renderInspector();
        break;
      case 'close-inspector':
        if (S.openForm === 'new-warehouse' && !S.warehouse) { S.openForm = null; renderAll(); return; }
        S.selectedId = null;
        S.openForm = null;
        S.locationStock = null; S.movements = null;
        renderMap({ preserveView: true });
        renderInspector();
        renderMobileBar();
        syncMobileListSelection();
        break;
      case 'clear-search': onSearchInput(''); break;
      case 'zoom-in': zoomBy(1.25); break;
      case 'zoom-out': zoomBy(1 / 1.25); break;
      case 'fit-view': S.userZoomed = false; fitView(true); renderMap({ preserveView: true }); break;
      case 'open-batch':
        S.openForm = S.openForm === 'batch' ? null : 'batch';
        renderInspector();
        scrollMobileInspector();
        break;
      case 'submit-batch': {
        const form = ui.els.inspector.querySelector('[data-form="batch"]');
        if (form) applyBatchForm(form);
        break;
      }
      case 'undo': undoEdit(); break;
      case 'redo': redoEdit(); break;
      case 'rotate-90': rotateSelected(90); break;
      case 'rotate--90': rotateSelected(-90); break;
      case 'duplicate': duplicateSelected(); break;
      case 'toggle-active': toggleActiveSelected(); break;
      case 'delete-obj': removeSelected(); break;
      case 'quick-batch': quickGenerateBins(btn.dataset.targetId); break;
      case 'search-locate': jumpToLocation(btn.dataset.locId, btn.dataset.whId || null); break;
      case 'clear-catalog-filter': S.categoryFilter = ''; S.brandFilter = ''; renderAll(); break;
      case 'filter-category': S.categoryFilter = btn.dataset.category || ''; renderAll(); break;
      case 'filter-brand': S.brandFilter = btn.dataset.brand || ''; renderAll(); break;
      case 'order':
        await openOrderModal(btn.dataset.kind, {
          warehouse_id: btn.dataset.warehouseId || S.warehouseId,
          location_id: btn.dataset.locId || undefined,
          sku: btn.dataset.sku || undefined,
        });
        break;
      default: break;
    }
  }

  function onChange(e) {
    if (e.target.matches('[data-wh-brand]')) {
      S.brandFilter = e.target.value;
      renderAll();
    } else if (e.target.matches('[data-prop]')) {
      applyPropInput(e.target);
      renderInspector();
    } else if (e.target.matches('[data-batch-field]')) updateBatchPreview();
  }
  function onInput(e) {
    if (e.target.matches('[data-batch-field]')) updateBatchPreview();
    else if (e.target === ui.els.searchInput) onSearchInput(e.target.value);
  }

  async function openOrderModal(kind, prefill) {
    if (S.mode === 'edit' && hasUnsaved()) {
      saveDraftToStorage();
    }
    if (!host || typeof host.openDocumentModal !== 'function') {
      notify('当前宿主不支持打开单据弹窗', true);
      return;
    }
    const payload = { warehouse_id: prefill.warehouse_id || S.warehouseId || undefined };
    if (prefill.location_id) payload.location_id = prefill.location_id;
    if (prefill.sku) payload.sku = prefill.sku;
    host.openDocumentModal(kind, payload);
  }

  function onKeyDown(e) {
    if (!isWarehouseVisible()) return;
    const target = e.target;
    const tag = target && target.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    const interactive = !!(target && target.closest && target.closest('button, a, summary, [contenteditable="true"]'));
    if (e.key === 'Escape') {
      if (S.tool !== 'select') { setTool('select'); return; }
      if (S.selectedId) { selectLocation(null); return; }
      if (S.query) { onSearchInput(''); return; }
      if (S.openForm) { S.openForm = null; renderInspector(); }
      return;
    }
    if (S.mode !== 'edit') return;
    if (e.code === 'Space' && !interactive) { S.spaceDown = true; ui.els.wrap.classList.add('is-pan-mode'); }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (e.shiftKey) redoEdit(); else undoEdit();
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
      e.preventDefault(); redoEdit();
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      // 焦点在按钮/链接/折叠标题等交互元素上时，不误触删除
      if (!interactive && S.selectedId) { e.preventDefault(); removeSelected(); }
    } else if (e.key.toLowerCase() === 'v') {
      setTool('select');
    } else if (e.key.toLowerCase() === 'h') {
      setTool('pan');
    } else if (e.key.toLowerCase() === 'r' && S.selectedId && !e.ctrlKey && !e.metaKey) {
      // 焦点在交互元素上时，不误触旋转
      if (!interactive) rotateSelected(e.shiftKey ? -90 : 90);
    }
  }
  function onKeyUp(e) {
    if (e.code === 'Space') { S.spaceDown = false; if (ui.els.wrap) ui.els.wrap.classList.toggle('is-pan-mode', S.tool === 'pan'); }
  }

  // ---------------- 平面图键盘导航（roving tabindex） ----------------
  function mapNodeById(id) {
    if (!ui.els.svg) return null;
    const want = String(id);
    const nodes = ui.els.svg.querySelectorAll('.wh-node');
    for (const n of nodes) {
      if (n.getAttribute('data-loc-id') === want) return n;
    }
    return null;
  }
  function focusMapNode(id, opts = {}) {
    const node = mapNodeById(id);
    if (!node) return false;
    S._mapFocusId = String(id);
    if (ui.els.svg) {
      ui.els.svg.querySelectorAll('.wh-node').forEach((n) => {
        n.setAttribute('tabindex', n === node ? '0' : '-1');
      });
    }
    if (!opts.noFocus) {
      try { node.focus({ preventScroll: true }); } catch (_) { try { node.focus(); } catch (_) {} }
    }
    return true;
  }
  function onSvgFocusIn(e) {
    const node = e.target && e.target.closest ? e.target.closest('.wh-node') : null;
    if (!node || !ui.els.svg || !ui.els.svg.contains(node)) return;
    const id = node.getAttribute('data-loc-id');
    if (!id) return;
    S._mapFocusId = id;
    ui.els.svg.querySelectorAll('.wh-node').forEach((n) => {
      n.setAttribute('tabindex', n === node ? '0' : '-1');
    });
  }
  function spatialNeighbor(id, dir) {
    const ids = S._mapOrder || [];
    if (ids.length <= 1) return null;
    const centers = S.slotCenters || new Map();
    const cur = centers.get(String(id));
    if (!cur) return null;
    let best = null;
    let bestScore = Infinity;
    for (const cid of ids) {
      if (cid === id) continue;
      const c = centers.get(String(cid));
      if (!c) continue;
      const dx = c.x - cur.x;
      const dy = -(c.y - cur.y); // 屏幕坐标 y 向下
      let along = 0;
      let across = 0;
      if (dir === 'right') { if (dx <= 1) continue; along = dx; across = Math.abs(dy); }
      else if (dir === 'left') { if (dx >= -1) continue; along = -dx; across = Math.abs(dy); }
      else if (dir === 'down') { if (dy <= 1) continue; along = dy; across = Math.abs(dx); }
      else { if (dy >= -1) continue; along = -dy; across = Math.abs(dx); }
      const score = along + across * 2.4;
      if (score < bestScore) { bestScore = score; best = cid; }
    }
    if (best) return best;
    // 同位置叠层（编辑模式上下层货格）或到达边缘时，按 DOM 顺序循环
    const idx = ids.indexOf(String(id));
    if (idx < 0) return null;
    if (dir === 'right' || dir === 'down') return ids[(idx + 1) % ids.length];
    return ids[(idx - 1 + ids.length) % ids.length];
  }
  function onSvgKeyDown(e) {
    const node = e.target && e.target.closest ? e.target.closest('.wh-node') : null;
    if (!node || e.altKey || e.ctrlKey || e.metaKey) return;
    const id = node.getAttribute('data-loc-id');
    if (!id) return;
    if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar') {
      e.preventDefault();
      e.stopPropagation();
      selectLocation(id);
      return;
    }
    const dirMap = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down' };
    if (dirMap[e.key]) {
      e.preventDefault();
      e.stopPropagation();
      const next = spatialNeighbor(id, dirMap[e.key]);
      if (next && next !== String(id)) focusMapNode(next);
      return;
    }
    if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      e.stopPropagation();
      const ids = S._mapOrder || [];
      if (ids.length) focusMapNode(e.key === 'Home' ? ids[0] : ids[ids.length - 1]);
    }
  }
  function onBeforeUnload(e) { saveDraftToStorage(); }

  // ---------------- 选择、定位与详情 ----------------
  function selectLocation(id, opts = {}) {
    const prev = S.selectedId;
    S.selectedId = id ? String(id) : null;
    syncMobileListSelection();
    if (S.selectedId) S._mapFocusId = S.selectedId;
    if (S.selectedId !== prev) {
      S.locationStock = null; S.movements = null;
      if (S.openForm !== 'new-warehouse' && S.openForm !== 'edit-warehouse' && S.openForm !== 'batch') S.openForm = null;
    }
    if (S.mode === 'board' && S.selectedId) {
      S.inspectorManual = false; S.inspectorCollapsed = false;
      updateLayoutClasses();
    }
    renderMap({ preserveView: true });
    renderInspector();
    renderMobileBar();
    if (S.selectedId) loadSelectedDetails();
    if (opts.scrollInspector) scrollMobileInspector();
  }

  async function jumpToLocation(locId, otherWhId) {
    if (otherWhId && otherWhId !== S.warehouseId) {
      const ok = await loadMap(otherWhId, { fit: true, checkDraft: true });
      if (!ok) return;
    }
    S.query = '';
    if (ui.els.searchInput) ui.els.searchInput.value = '';
    ui.els.searchClear.hidden = true;
    selectLocation(locId, { scrollInspector: window.innerWidth <= 760 });
    centerOnLocation(locId);
  }

  async function loadSelectedDetails() {
    const locId = S.selectedId;
    const loc = S.locations.find((l) => l.id === locId);
    if (!locId || !loc || S.mode !== 'board') return;
    const token = ++S.detailToken;
    S.locationStockLoading = true;
    S.movementsLoading = true;
    renderSelectedDetailListsOnly();
    try {
      const [stRes, mvRes] = await Promise.all([
        host.action('get_location_stock', { warehouse_id: S.warehouseId, location_id: locId }),
        STOCKABLE.has(loc.object_type) ? host.action('list_warehouse_movements', { warehouse_id: S.warehouseId, location_id: locId, limit: 8 }) : Promise.resolve({ data: { items: [] } }),
      ]);
      if (token !== S.detailToken || S.selectedId !== locId) return;
      S.locationStock = { locId, items: (stRes.data && stRes.data.items || []).filter((x) => Number(x.qty_base) > 0) };
      S.locationStockLoading = false;
      S.movements = { locId, items: (mvRes.data && mvRes.data.items) || [] };
      S.movementsLoading = false;
    } catch (err) {
      if (token !== S.detailToken) return;
      S.locationStock = { locId, items: stocksAt(locId) };
      S.movements = { locId, items: [] };
      S.locationStockLoading = false; S.movementsLoading = false;
    }
    renderSelectedDetailListsOnly();
  }
  function renderSelectedDetailListsOnly() {
    if (S.mode !== 'board' || !S.selectedId || !ui.els.inspector) return;
    const hostBox = ui.els.inspector.querySelector('[data-role="selected-details"]');
    if (hostBox) hostBox.innerHTML = selectedDetailsHtml(S.locations.find((l) => l.id === S.selectedId));
  }

  // ---------------- 模式切换与草稿 ----------------
  function enterEditMode() {
    if (!S.warehouse) { S.openForm = 'new-warehouse'; renderAll(); return; }
    if (S.warehouse.active === false) { notify('该仓库已停用，不能调整布局，请先启用仓库。', true); return; }
    S.mode = 'edit';
    S.tool = 'select';
    S.query = ''; ui.els.searchInput.value = ''; ui.els.searchClear.hidden = true;
    S.userZoomed = false;
    S.inspectorManual = false; S.inspectorCollapsed = false;
    S.fittedKey = '';
    renderAll();
    fitView(true);
    renderMap({ preserveView: true });
  }
  function exitEditMode() {
    if (hasUnsaved()) saveDraftToStorage();
    doExitEdit();
    if (hasUnsaved()) notify('未保存的布局草稿已保留在本机，点「调整布局」可继续编辑或保存');
  }
  function doExitEdit() {
    S.mode = 'board'; S.tool = 'select'; S.openForm = null;
    S.userZoomed = false; S.fittedKey = '';
    renderAll();
    fitView(true);
    renderMap({ preserveView: true });
  }
  function discardLayoutChanges() {
    // 放弃修改不需要原生确认：直接回退到服务器已保存版本（用户点了『放弃修改』按钮本身已是明确操作）
    S.locations = clone(S.baseline);
    clearDraftState();
    clearStoredDraft(S.warehouseId);
    notify('已放弃未保存的布局调整');
    renderAll();
    fitView(true);
    renderMap({ preserveView: true });
  }
  async function reloadLatestLayout() {
    clearStoredDraft(S.warehouseId);
    const whId = S.warehouseId;
    clearStoredDraft(whId);
    S.mode = 'edit'; S.tool = 'select';
    clearDraftState();
    await loadMap(whId, { fit: false, checkDraft: false });
  }

  function pushHistory() {
    S.undo.push({ locations: clone(S.locations), dirtyIds: Array.from(S.dirtyIds), archiveIds: Array.from(S.archiveIds) });
    if (S.undo.length > 60) S.undo.shift();
    S.redo = [];
  }
  function applySnapshot(snap) {
    S.locations = clone(snap.locations);
    S.dirtyIds = new Set(snap.dirtyIds);
    S.archiveIds = new Set(snap.archiveIds);
    saveDraftToStorage();
    renderAll();
  }
  function undoEdit() {
    if (!S.undo.length || S.mode !== 'edit') return;
    S.redo.push({ locations: clone(S.locations), dirtyIds: Array.from(S.dirtyIds), archiveIds: Array.from(S.archiveIds) });
    applySnapshot(S.undo.pop());
  }
  function redoEdit() {
    if (!S.redo.length || S.mode !== 'edit') return;
    S.undo.push({ locations: clone(S.locations), dirtyIds: Array.from(S.dirtyIds), archiveIds: Array.from(S.archiveIds) });
    applySnapshot(S.redo.pop());
  }
  function setTool(tool) {
    S.tool = tool;
    ui.els.wrap.classList.toggle('is-pan-mode', tool === 'pan');
    ui.els.wrap.querySelectorAll('[data-tool]').forEach((b) => b.classList.toggle('is-active', b.dataset.tool === tool));
    ui.els.wrap.querySelectorAll('[data-add-type]').forEach((b) => b.classList.toggle('is-active', tool === 'add:' + b.dataset.addType));
    if (ui.els.toolbarHint) {
      ui.els.toolbarHint.textContent = tool.startsWith('add:')
        ? '在仓库地面点击放置「' + TYPE_META[tool.slice(4)].label + '」，Esc 退出放置'
        : tool === 'pan' ? '拖动平移画布，滚轮缩放' : '点击对象编辑属性，拖动移动位置（R 键顺时针旋转 90°）';
    }
  }

  function uniqueCode(prefix) {
    const used = new Set(S.locations.map((l) => String(l.code)));
    let i = 1;
    while (used.has(prefix + '-' + String(i).padStart(2, '0'))) i++;
    return prefix + '-' + String(i).padStart(2, '0');
  }
  function parentForNewType(type, worldX, worldY) {
    const byId = mapById();
    const act = activeLocs().filter((l) => l.object_type === 'zone' || l.object_type === 'shelf');
    if (type === 'bin') {
      for (let i = act.length - 1; i >= 0; i--) {
        const p = act[i];
        if (p.object_type !== 'shelf') continue;
        const wp = worldPosition(p, byId);
        const local = worldOffsetToLocal(worldX, worldY, 0, 0, wp);
        if (Math.abs(local.x) <= p.width / 2 && Math.abs(local.y) <= p.depth / 2) return p;
      }
    }
    for (let i = act.length - 1; i >= 0; i--) {
      const p = act[i];
      if (p.object_type !== 'zone') continue;
      const wp = worldPosition(p, byId);
      const local = worldOffsetToLocal(worldX, worldY, 0, 0, wp);
      if (Math.abs(local.x) <= p.width / 2 && Math.abs(local.y) <= p.depth / 2) return p;
    }
    return null;
  }
  // 在给定父级内（或仓库地面）寻找一个不与现有对象重叠且满足边界/包含约束的位置
  function findFreePlacement(type, baseParentId, w, d, h, initLocalX, initLocalY, initZ) {
    const W = (S.warehouse && S.warehouse.width) || 20000;
    const D = (S.warehouse && S.warehouse.depth) || 12000;
    const byId = mapById();
    const parent = baseParentId ? byId.get(String(baseParentId)) : null;
    const active = activeLocs().filter((l) => l.object_type !== 'zone' && l.object_type !== 'aisle' && l.object_type !== 'gate');
    const step = 200;

    function collidesWithOthers(candParentId, wx, wy, z, ww, dd, hh) {
      // 与所有非祖先/非子级对象做世界坐标 AABB 近似检查（相同高度区间重叠才算）
      for (const e of active) {
        if (e.id === candParentId) continue; // 不与父容器自身判重叠
        if (candParentId && isDescendant(candParentId, e.id, byId)) continue; // 祖先容器不判重叠
        const ewp = worldPosition(e, byId);
        const halfW = (Math.abs(e.width * Math.cos(rad(ewp.rot))) + Math.abs(e.depth * Math.sin(rad(ewp.rot)))) / 2;
        const halfD = (Math.abs(e.width * Math.sin(rad(ewp.rot))) + Math.abs(e.depth * Math.cos(rad(ewp.rot)))) / 2;
        const ez0 = ewp.z, ez1 = ez0 + e.height;
        if (z >= ez1 - 2 || ez0 >= z + hh - 2) continue;
        if (Math.abs(wx - ewp.x) * 2 < (ww + halfW * 2) - 4 && Math.abs(wy - ewp.y) * 2 < (dd + halfD * 2) - 4) return true;
      }
      return false;
    }

    function fits(parentObj, wx, wy, z) {
      if (z < 0) return false;
      const cos = Math.abs(Math.cos(rad(0))), sin = 0;
      const hw = (w + d) / 2 * 0.7072;
      if (!parentObj) {
        if (wx - w / 2 < 10 || wx + w / 2 > W - 10 || wy - d / 2 < 10 || wy + d / 2 > D - 10) return false;
        if (z + h > (S.warehouse ? S.warehouse.height : 6000)) return false;
        return !collidesWithOthers(null, wx, wy, z, w, d, h);
      }
      const pw = worldPosition(parentObj, byId);
      const local = worldOffsetToLocal(wx, wy, z, 0, pw);
      const { c, s } = trig(-pw.rot);
      const hx = (w * Math.abs(c) + d * Math.abs(s)) / 2;
      const hy = (w * Math.abs(s) + d * Math.abs(c)) / 2;
      if (Math.abs(local.x) + hx > parentObj.width / 2 - 5 || Math.abs(local.y) + hy > parentObj.depth / 2 - 5) return false;
      if (parentObj.object_type === 'shelf' && (z < 0 || z + h > parentObj.height - 2)) return false;
      return !collidesWithOthers(parentObj.id, wx, wy, z, w, d, h);
    }

    if (parent) {
      const pw = worldPosition(parent, byId);
      const zs = [Math.max(0, Math.round(initZ))];
      for (let lv = 1; lv <= 8; lv++) {
        const zh = Math.round(lv * (parent.height - h - 100) / 8);
        if (zh >= 0 && zh + h <= parent.height) zs.push(zh);
      }
      for (const z of zs) {
        for (let ring = 0; ring <= 24; ring++) {
          for (let a = -ring; a <= ring; a++) {
            for (let b = -ring; b <= ring; b++) {
              if (Math.abs(a) !== ring && Math.abs(b) !== ring) continue;
              const lx = Math.round(initLocalX + a * step), ly = Math.round(initLocalY + b * Math.round(step / 2));
              const wx = pw.x + lx * Math.cos(rad(pw.rot)) - ly * Math.sin(rad(pw.rot));
              const wy = pw.y + lx * Math.sin(rad(pw.rot)) + ly * Math.cos(rad(pw.rot));
              if (fits(parent, wx, wy, z)) {
                return { parent_id: parent.id, x: lx, y: ly, z: Math.round(z) };
              }
            }
          }
        }
      }
      // 父级内部已放不下：回退到仓库地面空白处（parent_id=null）
    }

    // 仓库地面搜索
    for (let ring = 0; ring <= 60; ring++) {
      const maxIx = Math.ceil(W / 2 / step), maxIy = Math.ceil(D / 2 / step);
      for (let ix = -ring; ix <= ring; ix += 1) {
        for (let iy = -ring; iy <= ring; iy += 1) {
          if (Math.abs(ix) !== ring && Math.abs(iy) !== ring) continue;
          const wx = Math.round(W / 2 + ix * step * 2), wy = Math.round(D / 2 + iy * step * 2);
          if (fits(null, wx, wy, 0)) return { parent_id: null, x: wx, y: wy, z: 0 };
        }
      }
    }
    return { parent_id: parent ? null : null, x: Math.round(W / 2), y: Math.round(D / 2), z: 0 };
  }

  function createObjectAt(type, wx, wy, overrides = {}) {
    const meta = TYPE_META[type];
    let parent = overrides.parent !== undefined ? overrides.parent : parentForNewType(type, wx, wy);
    let lx = Math.round(wx), ly = Math.round(wy), lz = 0;
    if (parent) {
      const pw = worldPosition(parent, mapById());
      const local = worldOffsetToLocal(wx, wy, 0, 0, pw);
      lx = Math.round(local.x); ly = Math.round(local.y);
      lz = type === 'bin' ? 60 : 0;
    }
    // createObjectAt 的 wx/wy 是世界坐标，需换算为局部坐标传给 findFreePlacement
    const w = Number(overrides.width || meta.w), d = Number(overrides.depth || meta.d), h = Number(overrides.height || meta.h);
    // 若新货格默认尺寸过大放不进目标货架（如默认 1000 宽、货架层净高不足），适度收窄以适配父级
    const fitW = parent ? Math.min(w, Math.max(200, parent.width - 120)) : w;
    const fitD = parent ? Math.min(d, Math.max(200, parent.depth - 60)) : d;
    const fitH = parent ? Math.min(h, Math.max(100, parent.height - 200)) : h;
    const spot = overrides.skipAutoFit ? { parent_id: parent ? parent.id : null, x: lx, y: ly, z: lz } : findFreePlacement(type, parent ? parent.id : null, fitW, fitD, fitH, lx, ly, lz);
    parent = spot.parent_id ? mapById().get(String(spot.parent_id)) || null : null;
    const loc = {
      id: uid('L'), warehouse_id: S.warehouseId, parent_id: spot.parent_id,
      object_type: type, code: overrides.code || uniqueCode(meta.prefix),
      name: overrides.name || meta.label,
      x: spot.x, y: spot.y, z: spot.z,
      width: fitW, depth: fitD, height: fitH,
      rotation_x: 0, rotation_y: 0, rotation_z: 0,
      level: Number(overrides.level || 1), sort_order: Number(overrides.sort_order || 0),
      color: null, capacity: overrides.capacity != null ? Number(overrides.capacity) : null,
      capacity_unit: overrides.capacity ? (overrides.capacity_unit || '件') : null,
      active: true, model_key: null, _isNew: true,
    };
    S.locations.push(loc);
    S.dirtyIds.add(loc.id);
    return loc;
  }

  function selectedObject() { return S.selectedId ? S.locations.find((l) => l.id === S.selectedId) || null : null; }

  function applyPropInput(input) {
    const loc = selectedObject();
    if (!loc || S.mode !== 'edit') return;
    const key = input.dataset.prop;
    let val = input.value;
    pushHistory();
    if (key === 'code') {
      loc.code = val.trim() || loc.code;
      input.value = loc.code;
    } else if (key === 'name') loc.name = val;
    else if (key === 'capacity_unit') {
      loc.capacity_unit = val.trim() || null;
      if (loc.capacity == null && loc.capacity_unit) loc.capacity = 100;
    } else if (key === 'parent_id') loc.parent_id = val || null;
    else if (key === 'capacity') {
      if (val === '') { loc.capacity = null; loc.capacity_unit = null; }
      else {
        loc.capacity = Math.max(0, Math.round(Number(val) || 0));
        if (!loc.capacity_unit) loc.capacity_unit = '件';
      }
    } else if (key === 'per_layer') {
      loc._perLayer = clamp(Math.round(Number(val) || 4), 1, 20);
      input.value = loc._perLayer;
    } else if (['width', 'depth', 'height', 'x', 'y', 'z'].includes(key)) {
      const raw = Number(val);
      if (val === '' || !Number.isFinite(raw)) { S.undo.pop(); return; }
      const isM = input.dataset.unit === 'm';
      const min = (key === 'x' || key === 'y') ? -100000000 : 1;
      loc[key] = Math.max(min, Math.round(isM ? raw * 1000 : raw));
      input.value = isM ? +(loc[key] / 1000).toFixed(3) : loc[key];
    } else if (key === 'rotation_z') {
      loc.rotation_z = normAngle(Math.round(Number(val) || 0));
      input.value = loc.rotation_z;
    } else if (key === 'level') {
      loc.level = Math.max(1, Math.round(Number(val) || 1));
      input.value = loc.level;
    } else if (key === 'object_type') {
      if (!TYPE_META[val]) { input.value = loc.object_type; S.undo.pop(); return; }
      loc.object_type = val;
    } else { S.undo.pop(); return; }

    S.dirtyIds.add(loc.id);
    saveDraftToStorage();
    renderMap({ preserveView: true });
    updateChromeOnly();
    renderBanner();
    // 只刷新面板中非输入元素的文本，避免重建输入框打断连续输入
    const titleEl = ui.els.inspector.querySelector('.wh-panel-title');
    if (titleEl && (key === 'code' || key === 'object_type')) titleEl.textContent = loc.code;
  }

  function rotateSelected(deg) {
    const loc = selectedObject();
    if (!loc) return;
    pushHistory();
    loc.rotation_z = normAngle(num(loc.rotation_z, 0) + deg);
    S.dirtyIds.add(loc.id);
    saveDraftToStorage();
    renderAll();
  }

  function toggleActiveSelected(force) {
    const loc = selectedObject();
    if (!loc) return;
    const next = force !== undefined ? force : loc.active === false;
    if (!next) {
      if (S.locations.some((l) => l.parent_id === loc.id && l.active !== false)) { notify('请先停用下级对象，再停用该对象', true); return; }
      if (STOCKABLE.has(loc.object_type) && stocksAt(loc.id).length) { notify('库位内还有库存，请先移库或出库后再停用', true); return; }
    }
    pushHistory();
    loc.active = next;
    S.dirtyIds.add(loc.id);
    saveDraftToStorage();
    renderAll();
  }

  function removeSelected() {
    const loc = selectedObject();
    if (!loc) return;
    const byId = mapById();
    const subtree = S.locations.filter((l) => l.id === loc.id || isDescendant(l.id, loc.id, byId));
    const stockCount = subtree.reduce((sum, l) => sum + stocksAt(l.id).length, 0);
    if (stockCount > 0) { notify('该位置下还有存放商品，请先移库后再移除或停用', true); return; }
    pushHistory();
    const ids = new Set(subtree.map((l) => l.id));
    const rebuilt = [];
    for (const item of S.locations) {
      if (!ids.has(item.id)) { rebuilt.push(item); continue; }
      if (!item._isNew) {
        item.active = false;
        S.archiveIds.add(item.id);
        S.dirtyIds.delete(item.id);
        rebuilt.push(item);
      } else {
        S.dirtyIds.delete(item.id);
        S.archiveIds.delete(item.id);
      }
    }
    S.locations = rebuilt;
    S.selectedId = null;
    S._mapFocusId = null;
    saveDraftToStorage();
    renderAll();
    notify('已从布局草稿中移除（保存后生效）');
  }

  function duplicateSelected() {
    const loc = selectedObject();
    if (!loc) return;
    pushHistory();
    const copy = clone(loc);
    copy.id = uid('L');
    copy._isNew = true;
    copy.code = uniqueCode(loc.code.replace(/-?\d+$/, '') || TYPE_META[loc.object_type].prefix);
    copy.name = (loc.name || loc.code) + ' 副本';
    if (STOCKABLE.has(copy.object_type) && stocksAt(loc.id).length) {
      // 复制位置不复制库存：库存通过单据移动，这里只复制几何位置属性
    }
    const spot = findFreePlacement(copy.object_type, copy.parent_id || null, copy.width, copy.depth, copy.height,
      num(loc.x, 0) + copy.width + 200, num(loc.y, 0), num(loc.z, 0));
    copy.parent_id = spot.parent_id;
    copy.x = spot.x; copy.y = spot.y; copy.z = spot.z;
    copy.capacity = null; copy.capacity_unit = null;
    S.locations.push(copy);
    S.dirtyIds.add(copy.id);
    S.selectedId = copy.id;
    saveDraftToStorage();
    renderAll();
  }

  // ---------------- 批量建货格 ----------------
  function computeBatchPlan(opts) {
    const shelf = opts.shelf || null;
    const cols = clamp(Math.round(Number(opts.cols) || 4), 1, 20);
    const rows = clamp(Math.round(Number(opts.levels) || 3), 1, 12);
    const prefix = (opts.prefix || (shelf ? shelf.code.replace(/[^A-Za-z0-9]/g, '') : 'B')).toUpperCase().slice(0, 24) || 'B';
    const startCode = Math.max(1, Math.round(Number(opts.startCode) || 1));
    const result = [];
    const usedCodes = new Set(S.locations.map((l) => l.code));
    const makeCode = (base) => {
      let code = base, n = 1;
      while (usedCodes.has(code)) code = base + '-' + (++n);
      usedCodes.add(code);
      return code;
    };

    if (shelf) {
      const gap = 60;
      const colW = Math.floor((shelf.width - 160 - gap * (cols - 1)) / cols);
      const levelH = Math.floor((shelf.height - 120) / rows);
      const binH = Math.max(120, levelH - 120);
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          result.push({
            object_type: 'bin', parent_id: shelf.id,
            code: makeCode(prefix + '-' + String(startCode + r * cols + c)),
            name: '第' + (r + 1) + '层' + (c + 1) + '格',
            x: Math.round(-shelf.width / 2 + 80 + colW / 2 + c * (colW + gap)),
            y: 0, z: Math.round(60 + r * levelH),
            width: Math.max(100, colW), depth: Math.max(100, Math.round(shelf.depth - 80)), height: binH,
            rotation_z: 0, level: r + 1, sort_order: r * cols + c + 1,
          });
        }
      }
    } else {
      const W = (S.warehouse && S.warehouse.width) || 20000;
      const D = (S.warehouse && S.warehouse.depth) || 12000;
      const bw = Math.min(1400, Math.floor((W * 0.75) / cols - 150));
      const bd = Math.min(1000, 900);
      const gapX = bw + 150, gapY = bd + 200;
      const total = cols * rows;
      const numRows = Math.ceil(total / cols);
      const startX = (W - ((cols - 1) * gapX + bw)) / 2;
      const startY = (D + ((numRows - 1) * gapY + bd)) / 2;
      for (let i = 0; i < total; i++) {
        const rr = Math.floor(i / cols), cc = i % cols;
        result.push({
          object_type: 'bin', parent_id: null,
          code: makeCode(prefix + '-' + String(startCode + i).padStart(2, '0')),
          name: '货格',
          x: Math.round(startX + cc * gapX), y: Math.round(startY - rr * gapY), z: 0,
          width: Math.max(200, bw), depth: Math.max(200, bd), height: 1000,
          rotation_z: 0, level: 1, sort_order: i + 1,
        });
      }
    }
    return result;
  }

  function rectsOverlap(a, b) {
    return Math.abs(a.x - b.x) * 2 < (a.width + b.width) - 2 && Math.abs(a.y - b.y) * 2 < (a.depth + b.depth) - 2;
  }
  // 过滤掉与同父级下现有货格在同一 z 高度区间重叠的方案，避免生成后端必然拒绝的重叠草稿
  function filterNonOverlappingBatch(plan, shelfId) {
    const existing = S.locations.filter((l) => l.active !== false && (l.parent_id || null) === (shelfId || null));
    const accepted = [];
    let skipped = 0;
    for (const p of plan) {
      const hit = existing.concat(accepted).some((e) => {
        const ez0 = num(e.z, 0), ez1 = ez0 + num(e.height, 1000);
        const pz0 = num(p.z, 0), pz1 = pz0 + num(p.height, 1000);
        if (pz0 >= ez1 - 1 || ez0 >= pz1 - 1) return false;
        return rectsOverlap(p, e);
      });
      if (hit) skipped++; else accepted.push(p);
    }
    return { accepted, skipped };
  }

  function quickGenerateBins(targetId) {
    const shelf = S.locations.find((l) => l.id === targetId) || selectedObject();
    if (!shelf || shelf.object_type !== 'shelf') { S.openForm = 'batch'; renderInspector(); return; }
    const existing = S.locations.filter((l) => l.parent_id === shelf.id && l.object_type === 'bin');
    if (existing.length >= 40) { notify('该货架货格较多，请使用「批量建货格」指定新层数，或先调整货架高度', true); return; }
    // 若该货架已有货格，自动在其上方扩展一层，而不是覆盖已有位置
    let cols = shelf._perLayer || 4, levels = 3;
    let startZ = 60;
    if (existing.length) {
      const maxTop = Math.max.apply(null, existing.map((b) => num(b.z, 0) + num(b.height, 1000)));
      const shelfH = num(shelf.height, 3600);
      if (maxTop + 300 > shelfH - 20) { notify(shelf.code + ' 现有高度内已排满货格，请先加高货架高度再批量扩展', true); return; }
      const remainH = shelfH - maxTop - 40;
      levels = Math.max(1, Math.min(3, Math.floor(remainH / 800)));
      startZ = Math.round(maxTop + 30);
    }
    pushHistory();
    const raw = computeBatchPlan({ shelf, cols, levels, prefix: shelf.code.replace(/[^A-Za-z0-9]/g, ''), startCode: 101 + existing.length });
    if (existing.length) {
      raw.forEach((r, idx) => { const lv = Number(r.level || 1); r.z = Math.round(startZ + (lv - 1) * ((num(shelf.height, 3600) - startZ - 60) / levels)); });
    }
    const { accepted, skipped } = filterNonOverlappingBatch(raw, shelf.id);
    if (!accepted.length) { S.undo.pop(); notify('该货架内已无空位可批量生成新货格，请先调整已有货格或加高货架', true); return; }
    accepted.forEach((p) => {
      const item = Object.assign({ id: uid('L'), warehouse_id: S.warehouseId, color: null, capacity: null, capacity_unit: null, active: true, rotation_x: 0, rotation_y: 0, model_key: null, _isNew: true }, p);
      S.locations.push(item);
      S.dirtyIds.add(item.id);
    });
    saveDraftToStorage();
    renderAll();
    notify('已为 ' + shelf.code + ' 新增 ' + accepted.length + ' 个货格草稿' + (skipped ? '（已跳过 ' + skipped + ' 个重叠位置）' : '') + '，保存后生效');
  }

  function updateBatchPreview() {
    const form = ui.els.inspector.querySelector('[data-form="batch"]');
    if (!form) return;
    const read = (name, dflt) => { const f = form.querySelector(`[name="${name}"]`); return f && f.value !== '' ? f.value : dflt; };
    const shelf = S.locations.find((l) => l.id === read('shelf_id', '')) || null;
    const plan = computeBatchPlan({ shelf, cols: read('cols', 4), levels: read('levels', 3), prefix: read('prefix', ''), startCode: read('start', 1) });
    const pv = form.querySelector('[data-role="batch-preview"]');
    if (pv) {
      pv.innerHTML = `<strong>将生成 ${plan.length} 个货格</strong>` +
        (shelf ? `<span>放入货架 ${esc(shelf.code)}，单格约 ${fmtMeters(plan[0].width)} × ${fmtMeters(plan[0].depth)}</span>` : `<span>直接铺在仓库地面（共 ${read('levels', 3)} 排）</span>`) +
        `<span class="wh-code-preview">${plan.slice(0, 8).map((p) => esc(p.code)).join('、')}${plan.length > 8 ? ' …' : ''}</span>`;
    }
  }

  function applyBatchForm(form) {
    const read = (name, dflt) => { const f = form.querySelector(`[name="${name}"]`); return f && f.value !== '' ? f.value : dflt; };
    const shelf = S.locations.find((l) => l.id === read('shelf_id', '')) || null;
    const raw = computeBatchPlan({ shelf, cols: read('cols', 4), levels: read('levels', 3), prefix: String(read('prefix', '')).trim(), startCode: read('start', 1) });
    const { accepted, skipped } = filterNonOverlappingBatch(raw, shelf ? shelf.id : null);
    if (!accepted.length) { notify('所选位置已全部被现有货格占用，未生成新货格。可换货架或减少列数。', true); return; }
    pushHistory();
    accepted.forEach((p) => {
      const item = Object.assign({ id: uid('L'), warehouse_id: S.warehouseId, color: null, capacity: null, capacity_unit: null, active: true, rotation_x: 0, rotation_y: 0, model_key: null, _isNew: true }, p);
      S.locations.push(item);
      S.dirtyIds.add(item.id);
    });
    S.openForm = null;
    saveDraftToStorage();
    renderAll();
    notify('已生成 ' + accepted.length + ' 个货格草稿' + (skipped ? '（已自动跳过 ' + skipped + ' 个与现有货格重叠的位置）' : '') + '，点击「保存布局」写入仓库');
  }

  // ---------------- 保存布局 ----------------
  const UPSERT_FIELDS = ['id', 'parent_id', 'object_type', 'code', 'name', 'x', 'y', 'z', 'width', 'depth', 'height', 'rotation_x', 'rotation_y', 'rotation_z', 'level', 'sort_order', 'color', 'capacity', 'capacity_unit', 'active', 'model_key'];
  function buildLayoutPayload() {
    const upserts = [];
    for (const loc of S.locations) {
      if (S.archiveIds.has(loc.id) || !S.dirtyIds.has(loc.id)) continue;
      const clean = {};
      for (const k of UPSERT_FIELDS) clean[k] = loc[k] !== undefined ? loc[k] : null;
      clean.rotation_x = 0; clean.rotation_y = 0;
      clean.rotation_z = Math.round(num(loc.rotation_z, 0));
      clean.x = Math.round(num(clean.x, 0)); clean.y = Math.round(num(clean.y, 0)); clean.z = Math.max(0, Math.round(num(clean.z, 0)));
      clean.width = Math.max(1, Math.round(num(clean.width, 1000)));
      clean.depth = Math.max(1, Math.round(num(clean.depth, 1000)));
      clean.height = Math.max(1, Math.round(num(clean.height, 1000)));
      clean.level = Math.max(1, Math.round(num(clean.level, 1)));
      clean.sort_order = Math.round(num(clean.sort_order, 0));
      clean.active = loc.active !== false;
      if (!clean.parent_id) clean.parent_id = null;
      if (clean.capacity == null || clean.capacity === '') { clean.capacity = null; clean.capacity_unit = null; }
      else { clean.capacity = Math.round(Number(clean.capacity)); clean.capacity_unit = clean.capacity_unit || '件'; }
      // 明确绝不携带库存字段
      upserts.push(clean);
    }
    return {
      warehouse_id: S.warehouseId, expected_revision: Number(S.layoutRevision),
      upserts, archive_ids: Array.from(S.archiveIds), request_id: host.uuid(),
    };
  }

  async function saveLayout(opts = {}) {
    if (!hasUnsaved() || S.savingLayout) {
      if (!opts.stayInEdit) doExitEdit();
      return true;
    }
    if (S.warehouse && S.warehouse.active === false) { notify('仓库已停用，无法保存布局', true); return false; }
    S.savingLayout = true;
    S.saveError = ''; S.saveErrorCode = '';
    updateChromeOnly(); renderBanner();
    const payload = buildLayoutPayload();
    try {
      const res = await host.action('save_warehouse_layout', payload);
      const d = res.data || {};
      S.layoutRevision = Number(d.layout_revision || (S.layoutRevision + 1));
      S.baseline = clone(d.locations || []);
      S.locations = clone(d.locations || []);
      S.stocks = clone(d.stocks || []);
      S.summary = d.summary || S.summary;
      if (d.warehouse) S.warehouse = d.warehouse;
      S.dirtyIds.clear(); S.archiveIds.clear(); S.undo = []; S.redo = [];
      S.savingLayout = false;
      clearStoredDraft(S.warehouseId);
      notify('布局已保存');
      if (opts.stayInEdit) {
        renderAll();
      } else {
        S.mode = 'board'; S.tool = 'select'; S.openForm = null; S.selectedId = null;
        S.userZoomed = false; S.fittedKey = '';
        renderAll();
        fitView(true);
        renderMap({ preserveView: true });
      }
      try { host.refresh && host.refresh(); } catch (_) {}
      return true;
    } catch (err) {
      S.savingLayout = false;
      S.saveError = describeError(err);
      S.saveErrorCode = err.code || '';
      updateChromeOnly(); renderBanner();
      notify(S.saveError, true);
      return false;
    }
  }

  async function submitWarehouseForm(form) {
    if (S.savingWarehouse) return;
    const fd = new FormData(form);
    const id = String(fd.get('id') || '').trim();
    const code = String(fd.get('code') || '').trim();
    const name = String(fd.get('name') || '').trim();
    const address = String(fd.get('address') || '').trim();
    const width = Math.round((Number(fd.get('width_m')) || 20) * 1000);
    const depth = Math.round((Number(fd.get('depth_m')) || 12) * 1000);
    const height = Math.round((Number(fd.get('height_m')) || 6) * 1000);
    const errBox = form.querySelector('[data-role="wh-form-error"]');
    if (!code || !name) { if (errBox) { errBox.hidden = false; errBox.textContent = '请填写仓库编码和仓库名称'; } return; }
    S.savingWarehouse = true;
    const submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = '保存中…'; }
    try {
      const args = { code, name, address, width, depth, height, request_id: host.uuid() };
      if (id) { args.id = id; args.active = fd.get('active') !== '0'; }
      const res = await host.action('save_warehouse', args);
      const saved = res.data || {};
      S.savingWarehouse = false;
      S.openForm = null;
      const list = await host.action('list_warehouses', {});
      S.warehouses = (list.data && list.data.items) || S.warehouses;
      const targetId = saved.id || id || (S.warehouses.find((w) => w.code === code) || {}).id;
      renderWarehouseOptions();
      if (targetId && (targetId !== S.warehouseId || !id)) {
        await loadMap(targetId, { fit: true, checkDraft: false });
      } else if (targetId) {
        await loadMap(targetId, { fit: true, checkDraft: false });
      } else {
        renderAll();
      }
      notify(id ? '仓库信息已更新' : '仓库「' + name + '」已创建，现在可以添加货架或批量建货格');
    } catch (err) {
      S.savingWarehouse = false;
      if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = id ? '保存设置' : '创建仓库'; }
      if (errBox) { errBox.hidden = false; errBox.textContent = describeError(err); }
    }
  }

  // ---------------- 视图与几何换算 ----------------
  function syncViewportBox() {
    // SVG preserveAspectRatio="none" 时，SVG 元素像素尺寸与 viewBox 单位 1:1 对应
    const box = ui.els.svg.getBoundingClientRect();
    S.view.physW = Math.max(240, box.width || ui.els.canvasWrap.getBoundingClientRect().width || 800);
    S.view.physH = Math.max(200, box.height || ui.els.canvasWrap.getBoundingClientRect().height || 480);
  }
  function fitView(apply) {
    syncViewportBox();
    S.view.lastFitStamp = S.view.layoutStamp || 0;
    const W = (S.warehouse && S.warehouse.width) || 20000;
    const D = (S.warehouse && S.warehouse.depth) || 12000;
    const areaW = S.view.physW, areaH = S.view.physH;
    const margin = areaW < 500 ? 20 : 40;
    const whRatio = W / D;
    let drawW, drawH;
    if (whRatio >= (areaW - margin * 2) / (areaH - margin * 2)) {
      drawW = areaW - margin * 2; drawH = drawW / whRatio;
    } else {
      drawH = areaH - margin * 2; drawW = drawH * whRatio;
    }
    S.view.scale = drawW / W;
    S.view.drawW = drawW; S.view.drawH = drawH;
    S.view.left = (areaW - drawW) / 2;
    S.view.top = (areaH - drawH) / 2 + 6;
    S.view.userScaleMul = 1; S.view.userOffsetX = 0; S.view.userOffsetY = 0;
    applyViewBox();
    if (apply) renderMap({ preserveView: true });
  }
  function applyViewBox() {
    const v = S.view;
    if (!v.physW || !ui.els.svg) return;
    const mul = v.userScaleMul || 1;
    const vbW = v.physW / mul, vbH = v.physH / mul;
    const vx = (v.physW - vbW) / 2 + (v.userOffsetX || 0);
    const vy = (v.physH - vbH) / 2 + (v.userOffsetY || 0);
    v._curVb = { x: vx, y: vy, w: vbW, h: vbH };
    ui.els.svg.setAttribute('viewBox', `${vx.toFixed(2)} ${vy.toFixed(2)} ${vbW.toFixed(2)} ${vbH.toFixed(2)}`);
    ui.els.svg.setAttribute('preserveAspectRatio', 'none');
    v.textScale = 1 / mul;
    centerMobileCanvasScroll();
  }
  function svgPointFromEvent(e) {
    const r = ui.els.svg.getBoundingClientRect();
    const vb = S.view._curVb || { x: 0, y: 0, w: r.width, h: r.height };
    return { sx: vb.x + (e.clientX - r.left) / Math.max(1, r.width) * vb.w, sy: vb.y + (e.clientY - r.top) / Math.max(1, r.height) * vb.h };
  }
  function clientToWorld(e) {
    const p = svgPointFromEvent(e);
    return unproject(p.sx, p.sy, (S.warehouse && S.warehouse.depth) || 12000, S.view);
  }
  function zoomBy(factor, centerSx, centerSy) {
    const v = S.view;
    const oldMul = v.userScaleMul || 1;
    const newMul = clamp(oldMul * factor, 1, 10);
    S.userZoomed = true;
    const oldVb = v._curVb;
    if (centerSx != null && oldVb) {
      const relX = (centerSx - oldVb.x) / oldVb.w, relY = (centerSy - oldVb.y) / oldVb.h;
      const fixedVx = oldVb.x + relX * oldVb.w, fixedVy = oldVb.y + relY * oldVb.h;
      v.userScaleMul = newMul;
      const vbW = v.physW / newMul, vbH = v.physH / newMul;
      // userOffset 使得固定点保持在视图同一相对位置
      const newVx = fixedVx - relX * vbW, newVy = fixedVy - relY * vbH;
      v.userOffsetX = newVx - (v.physW - vbW) / 2;
      v.userOffsetY = newVy - (v.physH - vbH) / 2;
    } else {
      v.userScaleMul = newMul;
    }
    applyViewBox();
  }
  function onWheel(e) {
    if (!S.warehouse || S.loadingMap) return;
    e.preventDefault();
    const pt = svgPointFromEvent(e);
    zoomBy(e.deltaY < 0 ? 1.12 : 1 / 1.12, pt.sx, pt.sy);
  }

  // ---------------- 编辑模式指针交互 ----------------
  function onSvgPointerDown(e) {
    if (!S.warehouse || S.loadingMap || S.mode !== 'edit' || e.button !== 0) return;
    const hit = e.target.closest('[data-loc-id]');
    e.preventDefault();

    if (S.tool.startsWith('add:')) {
      const w = clientToWorld(e);
      pushHistory();
      const loc = createObjectAt(S.tool.slice(4), w.x, w.y);
      S.selectedId = loc.id;
      setTool('select');
      saveDraftToStorage();
      renderAll();
      return;
    }

    const wantPan = S.tool === 'pan' || S.spaceDown;
    if (wantPan || !hit) {
      S.dragging = {
        kind: 'pan', clientX0: e.clientX, clientY0: e.clientY,
        baseOx: S.view.userOffsetX || 0, baseOy: S.view.userOffsetY || 0, moved: false, pointerId: e.pointerId,
      };
      try { ui.els.svg.setPointerCapture(e.pointerId); } catch (_) {}
      return;
    }

    let id = hit.getAttribute('data-loc-id');
    let loc = S.locations.find((l) => l.id === id);
    if (!loc) return;

    // 编辑模式真实坐标下多层货格上下重叠：连续点击同一位置（未拖动）按高度循环选中各层
    const pt = clientToWorld(e);
    const stackHere = S.locations.filter((l) => {
      if (l.object_type === 'shelf' || l.object_type === 'zone') return false;
      const wp = worldPosition(l, mapById());
      const r = normAngle(wp.rot);
      const { c, s } = trig(r);
      const dx = pt.x - wp.x, dy = pt.y - wp.y;
      const lx = dx * c + dy * s, ly = -dx * s + dy * c;
      return Math.abs(lx) <= l.width / 2 + 5 && Math.abs(ly) <= l.depth / 2 + 5;
    }).sort((a, b) => (num(b.z, 0) - num(a.z, 0)) || (num(b.level, 0) - num(a.level, 0)) || String(a.id).localeCompare(String(b.id)));

    if (stackHere.length > 1 && stackHere.some((l) => l.id === S.selectedId)) {
      const curIdx = stackHere.findIndex((l) => l.id === S.selectedId);
      // 若当前命中顶层（stackHere[0]）且已有选中对象在栈内，切到下一个；否则尊重用户点选
      if (id === stackHere[0].id) {
        const next = stackHere[(curIdx + 1) % stackHere.length];
        id = next.id;
        loc = next;
      }
    }

    if (S.selectedId !== id) selectLocation(id);
    if (loc.active === false) return;
    pushHistory();
    S.dragging = {
      kind: 'object', locId: id, pointerId: e.pointerId,
      startWorld: clientToWorld(e), startX: num(loc.x, 0), startY: num(loc.y, 0),
      moved: false, beforeSnap: { locations: clone(S.locations), dirtyIds: Array.from(S.dirtyIds), archiveIds: Array.from(S.archiveIds) },
    };
    try { ui.els.svg.setPointerCapture(e.pointerId); } catch (_) {}
  }

  function onPointerMove(e) {
    if (S.dragging) {
      const d = S.dragging;
      if (d.kind === 'pan') {
        const p0 = S.view._curVb;
        const rect = ui.els.svg.getBoundingClientRect();
        const ratioX = p0.w / Math.max(1, rect.width), ratioY = p0.h / Math.max(1, rect.height);
        const mdx = (e.clientX - d.clientX0) * ratioX, mdy = (e.clientY - d.clientY0) * ratioY;
        if (Math.abs(e.clientX - d.clientX0) + Math.abs(e.clientY - d.clientY0) > 4) d.moved = true;
        S.view.userOffsetX = d.baseOx - mdx;
        S.view.userOffsetY = d.baseOy - mdy;
        applyViewBox();
        return;
      }
      if (d.kind === 'object') {
        const loc = S.locations.find((l) => l.id === d.locId);
        if (!loc) return;
        const w = clientToWorld(e);
        const dx = w.x - d.startWorld.x, dy = w.y - d.startWorld.y;
        if (!d.moved && Math.hypot(dx, dy) < 45) return;
        d.moved = true;
        let nx = d.startX + dx, ny = d.startY + dy;
        const byId = mapById();
        if (loc.parent_id && byId.has(loc.parent_id)) {
          const pw = worldPosition(byId.get(loc.parent_id), byId);
          const tr = trig(-pw.rot);
          nx = d.startX + dx * tr.c - dy * tr.s;
          ny = d.startY + dx * tr.s + dy * tr.c;
        }
        const snap = 50;
        loc.x = Math.round(Math.round(nx / snap) * snap);
        loc.y = Math.round(Math.round(ny / snap) * snap);
        S.dirtyIds.add(loc.id);
        S.suppressClick = true;
        renderMap({ preserveView: true });
        const xIn = ui.els.inspector.querySelector('[data-prop="x"]');
        const yIn = ui.els.inspector.querySelector('[data-prop="y"]');
        if (xIn) xIn.value = loc.x;
        if (yIn) yIn.value = loc.y;
        return;
      }
    }
    if (!ui.els.tooltip) return;
    if (S.mode !== 'board' || S.root.hidden) { ui.els.tooltip.hidden = true; return; }
    const target = e.target && e.target.closest ? e.target.closest('[data-loc-id]') : null;
    if (!target) { ui.els.tooltip.hidden = true; return; }
    const loc = S.locations.find((l) => l.id === target.getAttribute('data-loc-id'));
    if (!loc) { ui.els.tooltip.hidden = true; return; }
    const occ = occupancy(loc);
    let html = `<strong>${esc(loc.code)}</strong><span>${esc(TYPE_META[loc.object_type].label)}${loc.name && loc.name !== loc.code ? ' · ' + esc(loc.name) : ''}</span>`;
    if (STOCKABLE.has(loc.object_type)) {
      const stockText = occ.rows.length ? occ.rows.map((r) => fmtQty(r.qty_base) + (r.base_unit || '')).join(' / ') : '可入库';
      html += `<em class="is-${occ.key}">${esc(STATUS_GLYPH[occ.key] || '')} ${esc(occ.label)} · ${esc(stockText)}</em>`;
    }
    ui.els.tooltip.innerHTML = html;
    ui.els.tooltip.hidden = false;
    const wrapRect = ui.els.canvasWrap.getBoundingClientRect();
    ui.els.tooltip.style.left = clamp(e.clientX - wrapRect.left + 14, 8, Math.max(8, wrapRect.width - 230)) + 'px';
    ui.els.tooltip.style.top = clamp(e.clientY - wrapRect.top + 14, 8, Math.max(8, wrapRect.height - 90)) + 'px';
  }

  function onPointerUp() {
    if (!S.dragging) return;
    const d = S.dragging;
    S.dragging = null;
    if (d.kind === 'object') {
      if (d.moved) {
        S.undo[S.undo.length - 1] = d.beforeSnap;
        saveDraftToStorage();
        renderAll();
        notify('位置已调整（草稿，尚未保存）');
      } else {
        S.undo.pop();
      }
      setTimeout(() => { S.suppressClick = false; }, 0);
    } else if (d.kind === 'pan' && d.moved) {
      S.suppressClick = true;
      setTimeout(() => { S.suppressClick = false; }, 0);
    }
  }

  function centerMobileCanvasScroll(force) {
    if (window.innerWidth > 760 || !ui.els.canvasWrap) return;
    if (S._mobileScrollInit && !force) return;
    const wrap = ui.els.canvasWrap;
    const maxScroll = wrap.scrollWidth - wrap.clientWidth;
    if (maxScroll > 20) {
      wrap.scrollLeft = Math.round(maxScroll * 0.28);
      S._mobileScrollInit = true;
    }
  }

  function centerOnLocation(id) {
    const loc = S.locations.find((l) => l.id === id);
    if (!loc || !S.warehouse) return;
    const slot = S.slotCenters && S.slotCenters.get(String(loc.id));
    const wp = slot || worldPosition(loc, mapById());
    const p = project(wp.x, wp.y, S.warehouse.depth || 12000, S.view);
    const v = S.view;
    S.userZoomed = true;
    v.userScaleMul = Math.max(v.userScaleMul || 1, 1.9);
    applyViewBox();
    const vb = v._curVb;
    const mul = v.userScaleMul;
    v.userOffsetX = (v.userOffsetX || 0) + (p.sx - (vb.x + vb.w / 2)) / mul;
    v.userOffsetY = (v.userOffsetY || 0) + (p.sy - (vb.y + vb.h / 2)) / mul;
    applyViewBox();
  }

  // ---------------- 视图渲染 ----------------
  function renderAll() {
    if (!ui.els.wrap) return;
    S.view.layoutStamp = (S.view.layoutStamp || 0) + 1;
    renderWarehouseOptions();
    updateChromeOnly();
    renderBanner();
    updateLayoutClasses();
    renderMap({ preserveView: true });
    renderInspector();
    renderEmptyState();
    renderMobileBar();
    renderMobileList();
  }

  function renderWarehouseOptions() {
    const sel = ui.els.warehouseSelect;
    if (!sel) return;
    sel.replaceChildren();
    if (!S.warehouses.length) {
      const opt = document.createElement('option');
      opt.value = ''; opt.textContent = S.loadingList ? '加载仓库中…' : '暂无仓库';
      sel.appendChild(opt);
      return;
    }
    for (const w of S.warehouses) {
      const opt = document.createElement('option');
      opt.value = w.id; opt.textContent = w.name + (w.active === false ? '（已停用）' : '');
      sel.appendChild(opt);
    }
    if (S.warehouseId) sel.value = S.warehouseId;
  }

  function isInspectorEffectivelyCollapsed() {
    if (S.inspectorManual) return !!S.inspectorCollapsed;
    if (S.mode === 'edit') return false; // 调整布局时右侧属性面板始终显示
    if (window.innerWidth <= 760) return false; // 移动端信息流内自然排列
    const shell = document.querySelector('.app-shell');
    const aiOpen = shell && shell.classList.contains('ai-open');
    if (aiOpen && window.innerWidth < 1480) return !S.selectedId && !S.openForm;
    if (window.innerWidth < 1060) return !S.selectedId && !S.openForm;
    return false;
  }
  function updateLayoutClasses() {
    if (!ui.els.wrap) return;
    const edit = S.mode === 'edit';
    ui.els.wrap.classList.toggle('is-edit-mode', edit);
    ui.els.wrap.classList.toggle('is-board-mode', !edit);
    ui.els.wrap.classList.toggle('is-inspector-collapsed', isInspectorEffectivelyCollapsed());
    ui.els.wrap.classList.toggle('is-pan-mode', edit && (S.tool === 'pan' || S.spaceDown));
  }

  function updateChromeOnly() {
    if (!ui.els.modeBadge) return;
    const edit = S.mode === 'edit';
    ui.els.modeBadge.textContent = edit ? '调整布局' : '仓库看板';
    ui.els.modeBadge.classList.toggle('is-edit', edit);
    ui.els.boardActions.hidden = edit;
    ui.els.editActions.hidden = !edit;
    ui.els.addPanel.hidden = !edit;
    ui.els.dirtyBadge.hidden = !hasUnsaved();
    ui.els.searchInput.placeholder = edit ? '调整布局时请先返回看板搜索' : '商品名、品牌、条码、SKU 或库位…';
    ui.els.searchInput.disabled = edit;
    ui.els.searchClear.hidden = !S.query;
    if (S.warehouse) {
      const w = S.warehouse;
      ui.els.subtitle.textContent = edit
        ? `${w.name} · 地面 ${fmtMeters(w.width)} × ${fmtMeters(w.depth)} · 调整后点「保存布局」生效`
        : `${w.name}${w.address ? ' · ' + w.address : ''} · 地面 ${fmtMeters(w.width)} × ${fmtMeters(w.depth)}`;
    } else {
      ui.els.subtitle.textContent = '多仓库存管理：查看库位占用、搜索存放位置、直接出入库';
    }
    ui.els.wrap.querySelectorAll('[data-tool]').forEach((b) => b.classList.toggle('is-active', b.dataset.tool === S.tool));
    ui.els.wrap.querySelectorAll('[data-add-type]').forEach((b) => b.classList.toggle('is-active', S.tool === 'add:' + b.dataset.addType));
    if (ui.els.toolbarMeta) {
      if (edit) {
        ui.els.toolbarMeta.textContent = 'R 旋转 · 空格拖动画布 · 方向键切换对象';
      } else if (S.warehouse) {
        const stockables = activeLocs().filter((l) => STOCKABLE.has(l.object_type));
        const occupied = stockables.filter((l) => stocksAt(l.id).length > 0).length;
        ui.els.toolbarMeta.textContent = stockables.length + ' 个货位 · ' + occupied + ' 个有货';
      } else {
        ui.els.toolbarMeta.textContent = '';
      }
    }
    if (edit) renderAddPanelShelves();
    const undoBtn = ui.els.editActions.querySelector('[data-act="undo"]');
    const redoBtn = ui.els.editActions.querySelector('[data-act="redo"]');
    if (undoBtn) undoBtn.disabled = !S.undo.length;
    if (redoBtn) redoBtn.disabled = !S.redo.length;
    const saveBtn = ui.els.editActions.querySelector('[data-act="save-layout"]');
    if (saveBtn) {
      saveBtn.disabled = S.savingLayout || !hasUnsaved();
      saveBtn.textContent = S.savingLayout ? '保存中…' : (hasUnsaved() ? '保存布局 (' + (S.dirtyIds.size + S.archiveIds.size) + ')' : '保存布局');
    }
  }

  function renderBanner() {
    const b = ui.els.banner;
    if (!b) return;
    if (S.listError) {
      b.hidden = false;
      b.innerHTML = `<div class="wh-banner is-err"><span>无法读取仓库列表：${esc(S.listError)}</span><button type="button" class="btn btn-secondary wh-btn-sm" data-act="retry-list">重试</button></div>`;
      return;
    }
    if (S.mapError) {
      b.hidden = false;
      b.innerHTML = `<div class="wh-banner is-err"><span>仓库平面图加载失败：${esc(S.mapError)}</span><button type="button" class="btn btn-secondary wh-btn-sm" data-act="retry-map">重新加载</button></div>`;
      return;
    }
    if (S.mode === 'edit' && S.saveError) {
      b.hidden = false;
      const conflict = S.saveErrorCode === 'LAYOUT_CONFLICT';
      b.innerHTML = `<div class="wh-banner ${conflict ? 'is-warn' : 'is-err'}">
        <div><strong>${conflict ? '版本冲突：' : '保存未成功：'}</strong>${esc(S.saveError)}
        <div class="wh-banner-sub">草稿已保留在本机，不会因失败丢失。可点击「重新载入最新布局」后再调整。</div></div>
        <div class="wh-banner-actions">
          ${conflict ? '<button type="button" class="btn btn-secondary wh-btn-sm" data-act="reload-latest">重新载入最新布局</button>' : ''}
          <button type="button" class="btn btn-primary wh-btn-sm" data-act="save-layout">重试保存</button>
        </div></div>`;
      return;
    }
    if (S.mode === 'edit' && hasUnsaved()) {
      b.hidden = false;
      b.innerHTML = `<div class="wh-banner is-info"><span>正在调整布局（未保存）：已修改 ${S.dirtyIds.size} 项${S.archiveIds.size ? '，移除/停用 ' + S.archiveIds.size + ' 项' : ''}。保存成功后自动回到仓库看板。</span></div>`;
      return;
    }
    b.hidden = true;
    b.innerHTML = '';
  }

  function renderEmptyState() {
    const ov = ui.els.emptyOverlay;
    if (!ov) return;
    if (S.loadingMap || S.loadingList) {
      ov.hidden = false;
      ov.innerHTML = `<div class="wh-loading-card"><div class="wh-spinner"></div><p>正在读取仓库平面图…</p></div>`;
      return;
    }
    if (!S.warehouses.length && !S.listError) {
      ov.hidden = false;
      ov.innerHTML = `
        <div class="wh-onboard">
          <div class="wh-onboard-icon" aria-hidden="true">仓</div>
          <h3>还没有仓库，先建一个仓库</h3>
          <p>建立仓库后即可添加货架、批量生成货格，并直接在库位上办理入库。</p>
          <ol class="wh-steps">
            <li class="is-current"><b>1</b><span>新建仓库</span></li>
            <li><b>2</b><span>添加第一个货架</span></li>
            <li><b>3</b><span>把商品放进去</span></li>
          </ol>
          <button type="button" class="btn btn-primary wh-btn-lg" data-act="new-warehouse">＋ 新建第一个仓库</button>
        </div>`;
      return;
    }
    if (S.mode === 'board' && S.warehouse && isEmptyWarehouse()) {
      ov.hidden = false;
      ov.innerHTML = `
        <div class="wh-onboard">
          <div class="wh-onboard-icon" aria-hidden="true">▦</div>
          <h3>「${esc(S.warehouse.name)}」还没有摆放货架或货格</h3>
          <p>点「调整布局」后，在左侧「添加对象」里选「货架」，再到图上点一下放下；也可以用「批量建货格」一次生成整齐的货格。</p>
          <ol class="wh-steps">
            <li class="is-done"><b>✓</b><span>新建仓库</span></li>
            <li class="is-current"><b>2</b><span>添加第一个货架</span></li>
            <li><b>3</b><span>把商品放进去</span></li>
          </ol>
          <div class="wh-onboard-actions">
            <button type="button" class="btn btn-primary wh-btn-lg" data-act="enter-edit">调整布局，添加货架</button>
            <button type="button" class="btn btn-secondary wh-btn-lg" data-act="order" data-kind="purchase">直接办理入库</button>
          </div>
        </div>`;
      return;
    }
    ov.hidden = true;
    ov.innerHTML = '';
  }

  function renderMap(opts = {}) {
    if (!ui.els.svg || !S.warehouse) {
      if (ui.els.svg) ui.els.svg.innerHTML = '';
      return;
    }
    const activeEl = document.activeElement;
    const activeNode = activeEl && activeEl.closest ? activeEl.closest('.wh-node') : null;
    const hadFocusInMap = !!(activeNode && ui.els.svg.contains(activeNode));
    const restoreFocusId = hadFocusInMap ? activeNode.getAttribute('data-loc-id') : null;

    const whKey = S.warehouseId + ':' + S.mode;
    if (S.fittedKey !== whKey || S.view.lastFitStamp !== S.view.layoutStamp) {
      fitView(false);
      S.fittedKey = whKey;
    }
    const byId = mapById();
    const W = Number(S.warehouse.width) || 20000;
    const D = Number(S.warehouse.depth) || 12000;
    const v = S.view;
    const ts = v.textScale || 1;
    const strokeUnit = (k) => k * ts;
    const coarse = window.innerWidth <= 760 || (typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches);
    const frag = document.createDocumentFragment();

    const origin = project(0, D, D, v);
    const wwPx = W * v.scale, dhPx = D * v.scale;
    frag.appendChild(svgEl('rect', {
      x: origin.sx, y: origin.sy, width: wwPx, height: dhPx, rx: 8 * ts,
      fill: '#F8F7F2', stroke: '#CFC8BA', 'stroke-width': strokeUnit(1.8), class: 'wh-floor',
    }));

    const orderRank = { zone: 1, aisle: 2, gate: 2, obstacle: 3, shelf: 4, staging: 5, bin: 6 };
    const q = S.query.trim();
    // 看板模式：货架内多层货格按「层（高度）× 列（横向位置）」在货架分组容器内平铺为矩阵，
    // 避免俯视投影上下层完全重叠；编辑模式：严格按真实物理包围盒与坐标绘制。
    const items = S.mode === 'board' ? buildBoardCells(byId) : S.locations.map((loc) => ({
      loc, wp: worldPosition(loc, byId), rot: worldPosition(loc, byId).rot, wWorld: loc.width, dWorld: loc.depth, slot: false,
    }));
    S.slotCenters = new Map();
    items.forEach((it) => {
      S.slotCenters.set(String(it.loc.id), { x: it.wp.x, y: it.wp.y, dispW: it.dispW || it.wWorld, dispD: it.dispD || it.dWorld });
    });

    const sorted = items.slice().sort((a, b) => {
      const ra = orderRank[a.loc.object_type] || 4, rb = orderRank[b.loc.object_type] || 4;
      if (ra !== rb) return ra - rb;
      if (S.mode === 'edit') {
        // 编辑模式下低层先画、高层后画，点击可逐层循环切换
        return (num(a.loc.z, 0) - num(b.loc.z, 0)) || (num(a.loc.level, 0) - num(b.loc.level, 0)) || (num(b.loc.width) * num(b.loc.depth) - num(a.loc.width) * num(a.loc.depth));
      }
      return (num(b.loc.width) * num(b.loc.depth)) - (num(a.loc.width) * num(a.loc.depth));
    });

    // roving tabindex：整张图只保留一个 Tab 停靠点，优先选中的节点
    const orderIds = sorted.map((it) => String(it.loc.id));
    S._mapOrder = orderIds;
    const preferredFocus = (S._mapFocusId && orderIds.includes(String(S._mapFocusId))) ? String(S._mapFocusId)
      : (S.selectedId && orderIds.includes(String(S.selectedId))) ? String(S.selectedId)
        : (orderIds.find((id) => { const l = byId.get(id); return l && STOCKABLE.has(l.object_type); }) || orderIds[0] || null);

    for (const it of sorted) {
      const loc = it.loc;
      const wp = it.wp;
      const p = project(wp.x, wp.y, D, v);
      const wpx = Math.max(2, it.wWorld * v.scale), hpx = Math.max(2, it.dWorld * v.scale);
      const occ = occupancy(loc);
      const isSelected = loc.id === S.selectedId;
      const matched = q && queryMatches(loc, q);
      const childHit = q && loc.object_type === 'shelf' && S.locations.some((c) => isDescendant(c.id, loc.id, byId) && queryMatches(c, q));
      const dimmed = q && !matched && loc.object_type !== 'zone' && loc.object_type !== 'aisle' && !childHit;
      const g = svgEl('g', {
        class: 'wh-node wh-type-' + loc.object_type + (it.slot ? ' is-rack-slot' : '') + (isSelected ? ' is-selected' : '') + (matched ? ' is-match' : '') + (childHit ? ' has-match-child' : '') + (dimmed ? ' is-dimmed' : '') + (loc.active === false ? ' is-disabled' : '') + (S.mode === 'edit' && S.dirtyIds.has(loc.id) ? ' is-dirty' : ''),
        transform: 'rotate(' + (-it.rot) + ' ' + p.sx + ' ' + p.sy + ')',
        'data-loc-id': loc.id,
        role: 'button',
        tabindex: String(loc.id) === preferredFocus ? '0' : '-1',
        'aria-label': nodeAriaLabel(loc, occ),
        'aria-pressed': isSelected ? 'true' : 'false',
      });

      // 触控：小于 44px 的节点补一个透明命中区，不改变可见几何
      if (coarse) {
        const padX = Math.max(0, (44 * ts - wpx) / 2);
        const padY = Math.max(0, (44 * ts - hpx) / 2);
        if (padX > 0.5 || padY > 0.5) {
          g.appendChild(svgEl('rect', {
            x: p.sx - wpx / 2 - padX, y: p.sy - hpx / 2 - padY,
            width: wpx + padX * 2, height: hpx + padY * 2,
            fill: '#000000', 'fill-opacity': 0, 'pointer-events': 'all',
            class: 'wh-node-hit', 'aria-hidden': 'true',
          }));
        }
      }

      if (loc.object_type === 'zone') {
        g.appendChild(svgEl('rect', {
          x: p.sx - wpx / 2, y: p.sy - hpx / 2, width: wpx, height: hpx, rx: 8 * ts,
          fill: loc.color || 'rgba(139,92,246,0.05)', stroke: loc.color || '#A78BFA',
          'stroke-width': strokeUnit(1.4), 'stroke-dasharray': `${6 * ts} ${4 * ts}`,
          class: 'wh-node-shape',
        }));
        if (wpx > 50 * ts) {
          g.appendChild(svgEl('text', {
            x: p.sx - wpx / 2 + 10 * ts, y: p.sy - hpx / 2 + 17 * ts,
            fill: loc.color || '#7C3AED', 'font-size': 12 * ts, 'font-weight': 700, class: 'wh-node-title',
          }, `分区 ${loc.code}${loc.name && loc.name !== loc.code ? ' · ' + loc.name : ''}`));
        }
        frag.appendChild(g);
        continue;
      }

      if (loc.object_type === 'shelf') {
        g.appendChild(svgEl('rect', {
          x: p.sx - wpx / 2, y: p.sy - hpx / 2, width: wpx, height: hpx, rx: Math.min(7 * ts, wpx / 4),
          fill: loc.color || '#FFF9F3', stroke: isSelected ? '#EA580C' : (childHit ? '#EA580C' : '#C2410C'),
          'stroke-width': strokeUnit(isSelected ? 2.4 : 1.6),
          'stroke-dasharray': loc.active === false ? `${4 * ts} ${3 * ts}` : null,
          class: 'wh-node-shape',
        }));
        if (wpx > 26 * ts && hpx >= 8 * ts) {
          const label = loc.code + (loc.name && loc.name !== loc.code && wpx > 120 * ts ? ' · ' + loc.name : '');
          // 货架标题放在货架卡片顶部外侧（上方居中，水平方向文字不随货架翻转）
          const radSh = rad(it.rot || 0);
          const halfScreenD = (Math.abs(wpx * Math.sin(radSh)) + Math.abs(hpx * Math.cos(radSh))) / 2;
          const fs = Math.min(12.5 * ts, Math.max(9.5 * ts, (wpx - 6 * ts) / Math.max(2, label.length * 0.66)));
          g.appendChild(svgEl('text', {
            x: p.sx, y: p.sy - halfScreenD - 5 * ts,
            'text-anchor': 'middle',
            fill: '#9A3412', 'font-size': fs, 'font-weight': 700, class: 'wh-shelf-label',
            transform: 'rotate(' + (-(it.rot || 0)) + ' ' + p.sx + ' ' + (p.sy - halfScreenD - 5 * ts) + ')',
          }, label));
        }
        frag.appendChild(g);
        continue;
      }

      // 筛选仅淡化不匹配的位置，不能把有货库位变成“空位”。
      if (S.mode === 'board' && !isSelected && (S.categoryFilter || S.brandFilter)
          && STOCKABLE.has(loc.object_type) && !occ.rows.some(productMatchesFilter)) g.setAttribute('opacity', '0.35');
      let fill = loc.color || TYPE_META[loc.object_type].bg;
      let stroke = TYPE_META[loc.object_type].color;
      if (STOCKABLE.has(loc.object_type)) { fill = occ.fill; stroke = occ.stroke; }
      if (loc.object_type === 'aisle') { fill = 'rgba(168,162,158,0.13)'; stroke = '#C8C2B8'; }
      if (loc.object_type === 'gate') { fill = '#DCFCE7'; stroke = '#16A34A'; }

      g.appendChild(svgEl('rect', {
        x: p.sx - wpx / 2, y: p.sy - hpx / 2, width: wpx, height: hpx,
        rx: Math.min(5 * ts, wpx / 5, hpx / 5),
        fill, stroke: isSelected ? '#EA580C' : stroke,
        'stroke-width': strokeUnit(isSelected ? 2.6 : 1.4),
        'stroke-dasharray': loc.active === false ? `${4 * ts} ${3 * ts}` : (loc.object_type === 'aisle' ? `${5 * ts} ${4 * ts}` : null),
        class: 'wh-node-shape',
      }));

      let textTwoLines = false;
      if (STOCKABLE.has(loc.object_type) || loc.object_type === 'gate' || loc.object_type === 'aisle') {
        // 货格文字始终水平可读（槽位旋转时反向旋转文字组，并按屏幕水平/垂直跨度计算可用宽度）
        const radR = rad(it.rot || 0);
        const availX = Math.abs(wpx * Math.cos(radR)) + Math.abs(hpx * Math.sin(radR));
        const availY = Math.abs(wpx * Math.sin(radR)) + Math.abs(hpx * Math.cos(radR));
        const codeText = shortCode(loc.code, availX, ts);
        if (availX > 14 * ts && availY > 11 * ts) {
          const twoLines = STOCKABLE.has(loc.object_type) && availY >= 25 * ts && availX >= 28 * ts;
          textTwoLines = twoLines;
          const fs = Math.min(13 * ts, Math.max(8 * ts, Math.min(availY * (twoLines ? 0.4 : 0.62), (availX - 4 * ts) / Math.max(2, codeText.length * 0.6))));
          const tg = svgEl('g', { transform: 'rotate(' + (it.rot || 0) + ' ' + p.sx + ' ' + p.sy + ')' });
          tg.appendChild(svgEl('text', {
            x: p.sx, y: twoLines ? p.sy - 1.8 * ts : p.sy + fs * 0.35,
            'text-anchor': 'middle', 'font-size': fs, 'font-weight': 700,
            fill: loc.active === false ? '#78716C' : '#24211E', class: 'wh-bin-code',
          }, codeText));
          if (textTwoLines) {
            const subFs = Math.min(11 * ts, Math.max(9 * ts, fs * 0.78));
            const glyph = STATUS_GLYPH[occ.key] || '';
            const subText = (glyph ? glyph + ' ' : '') + statusSubLabel(loc, occ);
            tg.appendChild(svgEl('text', {
              x: p.sx, y: p.sy + subFs + 0.6 * ts,
              'text-anchor': 'middle', 'font-size': subFs, 'font-weight': 700,
              fill: occ.key === 'full' ? '#DC2626' : occ.key === 'near' ? '#B45309' : occ.key === 'occupied' ? '#1E7F43' : '#6F6961',
              class: 'wh-bin-status-text',
            }, subText));
          }
          g.appendChild(tg);
        }
      }
      // 单行/小尺寸货格：用带符号的状态徽标保证非颜色状态可读
      if (!textTwoLines && STOCKABLE.has(loc.object_type) && Math.min(wpx, hpx) > 14 * ts) {
        const glyph = occ.key === 'empty' ? '' : (STATUS_GLYPH[occ.key] || '');
        const br = 5.2 * ts;
        const bx = p.sx + wpx / 2 - br - 1.6 * ts;
        const by = p.sy - hpx / 2 + br + 1.6 * ts;
        const badgeStroke = occ.key === 'empty' ? '#8C877E' : occ.stroke;
        g.appendChild(svgEl('circle', {
          cx: bx, cy: by, r: br,
          fill: occ.key === 'empty' ? '#FFFFFF' : occ.fill,
          stroke: badgeStroke, 'stroke-width': strokeUnit(1.2), class: 'wh-status-badge',
        }));
        if (glyph) {
          g.appendChild(svgEl('text', {
            x: bx, y: by + 2.7 * ts, 'text-anchor': 'middle',
            'font-size': 8.2 * ts, 'font-weight': 800, fill: badgeStroke, class: 'wh-status-glyph-text',
          }, glyph));
        }
      }

      if (S.mode === 'edit' && isSelected) {
        const handleR = 3.4 * ts;
        [[-1, -1], [1, -1], [1, 1], [-1, 1]].forEach(([sx, sy]) => {
          g.appendChild(svgEl('circle', {
            cx: p.sx + sx * wpx / 2, cy: p.sy + sy * hpx / 2, r: handleR,
            fill: '#FFFFFF', stroke: '#EA580C', 'stroke-width': strokeUnit(1.6), class: 'wh-handle-dot',
          }));
        });
      }
      frag.appendChild(g);
    }

    frag.appendChild(svgEl('text', {
      x: origin.sx + 6, y: origin.sy - 8, fill: '#6F6961', 'font-size': 11 * ts, 'font-weight': 600, class: 'wh-wall-label',
    }, `${S.warehouse.name} · ${fmtMeters(W)} × ${fmtMeters(D)}`));

    ui.els.svg.replaceChildren(frag);
    applyViewBox();
    if (hadFocusInMap) {
      const target = (restoreFocusId && orderIds.includes(String(restoreFocusId))) ? String(restoreFocusId)
        : (S.selectedId && orderIds.includes(String(S.selectedId)) ? String(S.selectedId) : preferredFocus);
      if (target) focusMapNode(target);
    }
  }

  function shortCode(code, wpx, ts) {
    // 短编号（<=6 位）始终完整显示，绝不截断尾号；超长编号只在极窄时截断
    const s = String(code || '');
    if (s.length <= 6) return s;
    const maxChars = Math.floor((wpx - 3 * ts) / (5.6 * ts));
    if (maxChars >= s.length) return s;
    if (maxChars >= 4 && s.includes('-')) {
      const tail = s.split('-').pop();
      if (tail.length <= maxChars) return tail;
    }
    return s.slice(0, Math.max(5, maxChars));
  }

  // 看板货格矩阵投影（只影响屏幕排布与货架卡片显示深度，绝不修改数据坐标）
  function buildBoardCells(byId) {
    const cells = [];
    const shelves = S.locations.filter((l) => l.object_type === 'shelf');
    const scale = S.view.scale || 0.03;
    const desiredRowPx = 32; // 货格槽位期望屏幕高度（约 32px 可读两行编号 + 状态符号/短文本）
    const desiredHeaderPx = 22;
    const bufferWorld = 300 / Math.max(scale * 30, 1); // 至少留出安全通道余量

    for (const loc of S.locations) {
      if (loc.object_type === 'shelf') continue;
      const parent = loc.parent_id ? byId.get(String(loc.parent_id)) : null;
      if (parent && parent.object_type === 'shelf') continue;
      const wp = worldPosition(loc, byId);
      cells.push({ loc, wp, rot: wp.rot, wWorld: loc.width, dWorld: loc.depth, slot: false });
    }

    for (const shelf of shelves) {
      const sp = worldPosition(shelf, byId);
      const sw = num(shelf.width, 3600), sd = num(shelf.depth, 1200);
      const kids = S.locations.filter((l) => l.parent_id === shelf.id);
      kids.filter((k) => k.object_type !== 'bin').forEach((nb) => {
        const wp = worldPosition(nb, byId);
        cells.push({ loc: nb, wp, rot: wp.rot, wWorld: nb.width, dWorld: nb.depth, slot: false });
      });
      const bins = kids.filter((k) => k.object_type === 'bin');
      if (!bins.length) {
        cells.push({ loc: shelf, wp: sp, rot: sp.rot, wWorld: sw, dWorld: sd, slot: false });
        continue;
      }

      const zs = Array.from(new Set(bins.map((b) => Math.round(num(b.z, 0))))).sort((a, b) => a - b);
      const tolZ = Math.max(80, Math.min(350, num(shelf.height, 3600) / 12));
      const zGroups = [];
      for (const z of zs) {
        const g = zGroups[zGroups.length - 1];
        if (!g || Math.abs(z - g.avg) > tolZ) zGroups.push({ avg: z, items: [z] });
        else { g.items.push(z); g.avg = g.items.reduce((a, b) => a + b, 0) / g.items.length; }
      }
      const localItems = bins.map((b) => {
        const wp = worldPosition(b, byId);
        const local = worldOffsetToLocal(wp.x, wp.y, wp.z, wp.rot, sp);
        let rowIdx = 0, best = Infinity;
        zGroups.forEach((g, idx) => { const d = Math.abs(num(b.z, 0) - g.avg); if (d < best) { best = d; rowIdx = idx; } });
        return { bin: b, local, rowIdx };
      });
      const nRows = Math.max(1, zGroups.length);
      const rowBuckets = [];
      for (let r = 0; r < nRows; r++) rowBuckets.push(localItems.filter((it) => it.rowIdx === r).sort((a, b) => a.local.x - b.local.x));
      const maxCols = Math.max(1, ...rowBuckets.map((r) => r.length));

      // 对称扩展显示深度，严格限制在与其他对象（所有货架/货位/障碍等原始足迹）不重叠的安全间距内
      const wantD = Math.max(sd, (desiredHeaderPx + 8) / scale + nRows * desiredRowPx / scale);
      let dispD = wantD;
      const cos = Math.cos(rad(sp.rot)), sin = Math.sin(rad(sp.rot));
      for (const o of S.locations) {
        if (o.id === shelf.id || o.object_type === 'aisle' || o.object_type === 'gate') continue;
        if (isDescendant(o.id, shelf.id, byId) || isDescendant(shelf.id, o.id, byId)) continue;
        if (o.active === false && o.object_type !== 'shelf') continue;
        const owp = worldPosition(o, byId);
        const dx = owp.x - sp.x, dy = owp.y - sp.y;
        const oxLocal = dx * cos + dy * sin;
        const oyLocal = -dx * sin + dy * cos;
        // 把对方 OBB 投影到本货架局部 X / Y 轴上的半跨度
        const oCos = Math.cos(rad(owp.rot)), oSin = Math.sin(rad(owp.rot));
        const oHalfOnMyX = (Math.abs(o.width * (oCos * cos + oSin * sin)) + Math.abs(o.depth * (-oSin * cos + oCos * sin))) / 2;
        const oHalfOnMyY = (Math.abs(o.width * (-oCos * sin + oSin * cos)) + Math.abs(o.depth * (oSin * sin + oCos * cos))) / 2;
        if (Math.abs(oxLocal) < (sw + 2 * oHalfOnMyX) / 2 - 60 && Math.abs(oyLocal) > sd / 2 - 40) {
          const limitHalf = Math.abs(oyLocal) - oHalfOnMyY - 260;
          if (limitHalf * 2 > sd) dispD = Math.min(dispD, limitHalf * 2);
          else dispD = Math.min(dispD, sd);
        }
      }
      dispD = Math.max(sd, dispD);
      cells.push({ loc: shelf, wp: sp, rot: sp.rot, wWorld: sw, dWorld: dispD, dispW: sw, dispD, slot: false, isSchematic: dispD > sd + 1 });

      const titleBand = Math.min(dispD * 0.24, (desiredHeaderPx * 0.6 + 6) / scale);
      const padSide = Math.min(sw * 0.025, 50 / scale);
      const usableW = sw - padSide * 2;
      const usableD = Math.max(dispD * 0.55, dispD - titleBand - 6 / scale);
      const cellW = usableW / maxCols;
      const cellH = usableD / nRows;
      const topY = dispD / 2 - titleBand;

      rowBuckets.forEach((rowItems, r) => {
        rowItems.forEach((it, idxInRow) => {
          const colIdx = rowItems.length === maxCols ? idxInRow : clamp(Math.round(((it.local.x + usableW / 2) / usableW) * (maxCols - 1)), 0, maxCols - 1);
          const lx = -sw / 2 + padSide + (colIdx + 0.5) * cellW;
          const ly = topY - (r + 0.5) * cellH;
          cells.push({
            loc: it.bin,
            wp: { x: sp.x + lx * cos - ly * sin, y: sp.y + lx * sin + ly * cos, z: num(it.bin.z, 0), rot: sp.rot },
            rot: sp.rot, wWorld: cellW * 0.9, dWorld: cellH * 0.88, slot: true,
          });
        });
      });
    }
    return cells;
  }
  function statusSubLabel(loc, occ) {
    if (occ.key === 'empty') return '空位';
    if (occ.key === 'disabled') return '停用';
    if (occ.key === 'full') return '已满';
    if (occ.ratio != null) return Math.round(occ.ratio * 100) + '%';
    if (occ.rows.length === 1) return fmtQty(occ.rows[0].qty_base) + (occ.rows[0].base_unit || '');
    return occ.rows.length + '种';
  }

  function renderMobileBar() {
    const bar = ui.els.mobileBar;
    if (!bar) return;
    // 手机端看板用货位列表（点一行 → 下方信息板里操作），不再显示盖在画布上的悬浮条
    if (window.innerWidth <= 760) { bar.hidden = true; bar.innerHTML = ''; return; }
    const loc = S.selectedId ? S.locations.find((l) => l.id === S.selectedId) : null;
    if (!loc || S.mode !== 'board' || S.openForm || S.query.trim()) { bar.hidden = true; bar.innerHTML = ''; return; }
    bar.hidden = false;
    const isStock = STOCKABLE.has(loc.object_type);
    bar.innerHTML = `<div class="wh-mobile-bar-info"><b>${esc(loc.code)}</b><span>${esc(occupancy(loc).label)}</span></div>` +
      (isStock ? `<div class="wh-mobile-bar-btns">
        <button type="button" data-act="order" data-kind="purchase" data-loc-id="${esc(loc.id)}" data-warehouse-id="${esc(S.warehouseId)}">入库</button>
        <button type="button" data-act="order" data-kind="sale" data-loc-id="${esc(loc.id)}" data-warehouse-id="${esc(S.warehouseId)}">出库</button>
        <button type="button" data-act="order" data-kind="transfer" data-loc-id="${esc(loc.id)}" data-warehouse-id="${esc(S.warehouseId)}">移库</button>
        <button type="button" data-act="order" data-kind="stocktake" data-loc-id="${esc(loc.id)}" data-warehouse-id="${esc(S.warehouseId)}">盘点</button>
      </div>` : `<button type="button" class="wh-link-btn" data-act="close-inspector">关闭</button>`);
  }

  function scrollMobileInspector() {
    if (window.innerWidth <= 760 && ui.els.inspector) ui.els.inspector.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  // ---------------- 右侧信息板 ----------------
  function renderInspector() {
    const box = ui.els.inspector;
    if (!box) return;
    if (isInspectorEffectivelyCollapsed()) {
      box.innerHTML = `<button type="button" class="wh-collapsed-tab" data-act="toggle-inspector" title="展开信息板" aria-label="展开右侧信息板"><span>信息</span><b>◀</b></button>`;
      return;
    }
    if (S.openForm === 'new-warehouse' || (S.openForm === 'edit-warehouse' && S.warehouse)) {
      box.innerHTML = warehouseFormHtml(S.openForm === 'edit-warehouse' ? S.warehouse : null);
      return;
    }
    if (S.mode === 'edit') {
      box.innerHTML = editInspectorHtml();
      updateBatchPreview();
      return;
    }
    if (S.query.trim()) {
      box.innerHTML = searchPanelHtml();
      return;
    }
    const loc = selectedObject();
    if (loc) {
      box.innerHTML = boardSelectedHtml(loc);
      if (!S.locationStock || S.locationStock.locId !== loc.id || !S.movements || S.movements.locId !== loc.id) {
        loadSelectedDetails();
      }
      return;
    }
    box.innerHTML = boardSummaryHtml();
  }

  function boardSummaryHtml() {
    const wh = S.warehouse || {};
    const act = activeLocs();
    const stockables = act.filter((l) => STOCKABLE.has(l.object_type));
    const occupied = stockables.filter((l) => stocksAt(l.id).length > 0).length;
    const nearFull = stockables.filter((l) => occupancy(l).key === 'near' || occupancy(l).key === 'full').length;
    const stocksNow = filteredStocks();
    const brands = new Map();
    for (const s of S.stocks) {
      if (s.qty_base <= 0) continue;
      const brand = s.brand || '未识别';
      if (!brands.has(brand)) brands.set(brand, new Set());
      brands.get(brand).add(s.sku);
    }
    const skuSet = new Set(stocksNow.map((s) => s.sku));
    const totals = new Map();
    for (const s of stocksNow) totals.set(s.base_unit, (totals.get(s.base_unit) || 0) + Number(s.qty_base));
    const byUnit = Array.from(totals, ([unit, n]) => `${fmtQty(n)} ${unit || ''}`).join('、');
    const low = lowStockProducts().slice(0, 5);
    const shelves = act.filter((l) => l.object_type === 'shelf');

    return `
      <div class="wh-panel-head">
        <div>
          <div class="wh-panel-eyebrow">本仓概览</div>
          <h3 class="wh-panel-title">${esc(wh.name || '仓库')}</h3>
        </div>
        <div class="wh-panel-head-btns">
          <button type="button" class="wh-mini-btn" data-act="edit-warehouse">设置</button>
          <button type="button" class="wh-mini-btn" data-act="toggle-inspector">收起</button>
        </div>
      </div>
      <div class="wh-stats">
        <div class="wh-stat"><span>商品种数</span><strong>${skuSet.size}<small> 种</small></strong></div>
        <div class="wh-stat"><span>按单位汇总</span><strong${totals.size > 1 ? ' class="is-wrap"' : ''}>${esc(byUnit || '0')}</strong></div>
        <div class="wh-stat"><span>占用货位</span><strong>${occupied}<small> / ${stockables.length}</small></strong></div>
        <div class="wh-stat"><span>接近满位</span><strong class="${nearFull ? 'is-warn' : ''}">${nearFull}<small> 个</small></strong></div>
      </div>
      <div class="wh-panel-section">
        <div class="wh-sec-title">商品分类 <span>${esc(S.categoryFilter || '全部')}</span></div>
        <div class="wh-cat-chips">
          <button type="button" class="wh-cat-chip ${!S.categoryFilter ? 'is-active' : ''}" data-act="filter-category" data-category="">全部</button>
          ${Object.entries((S.summary && S.summary.categories) || {}).sort((a,b)=>b[1]-a[1]).slice(0,10).map(([c, n]) => `<button type="button" class="wh-cat-chip ${S.categoryFilter === c ? 'is-active' : ''}" data-act="filter-category" data-category="${esc(c)}">${esc(c)} <small>${n}</small></button>`).join('')}
        </div>
        <label class="wh-field wh-brand-field">品牌筛选
          <select class="select" data-wh-brand aria-label="按品牌筛选在库商品">
            <option value="">全部在库品牌</option>
            ${Array.from(brands).sort((a,b) => b[1].size - a[1].size).map(([name, skus]) => `<option value="${esc(name)}" ${name === S.brandFilter ? 'selected' : ''}>${esc(name)} · ${skus.size} 种</option>`).join('')}
          </select>
        </label>
        ${S.brandFilter ? `<div class="wh-filter-note">品牌：${esc(S.brandFilter)} <button type="button" class="wh-link-btn" data-act="filter-brand" data-brand="">清除</button></div>` : ''}
      </div>

      <div class="wh-panel-section">
        <div class="wh-sec-title">货架概览 <span>${shelves.length ? shelves.length + ' 个货架' : ''}</span></div>
        ${shelves.length ? `<div class="wh-shelf-pills">${shelves.slice(0, 24).map((s) => {
          const kids = stockables.filter((k) => isDescendant(k.id, s.id, mapById()));
          const used = kids.filter((k) => stocksAt(k.id).length > 0).length;
          return `<button type="button" class="wh-shelf-pill" data-act="search-locate" data-loc-id="${esc(s.id)}"><b>${esc(s.code)}</b><span>${used}/${kids.length} 位</span></button>`;
        }).join('')}</div>` : `<p class="wh-muted-note">还没有货架，点上方「调整布局」添加货架或批量建货格。</p>`}
      </div>

      <div class="wh-panel-section">
        <div class="wh-sec-title">库存提示 <span>${low.length ? low.length + ' 项预警' : ''}</span></div>
        ${low.length ? `<ul class="wh-low-list">${low.map((p) => `
          <li>
            <div class="wh-low-main"><b>${esc(p.name)}</b><small>${esc(p.sku)}</small></div>
            <span class="wh-low-qty">${fmtQty(p.stock)} / 预警 ${fmtQty(p.low_stock)} ${esc(p.unit || '')}</span>
          </li>`).join('')}</ul>` : `<div class="wh-ok-note">库存均在预警线以上，仓库运转正常</div>`}
      </div>

      <div class="wh-panel-section">
        <div class="wh-sec-title">快捷作业</div>
        <div class="wh-actions">
          <div class="wh-act-main">
            <button type="button" class="wh-act-btn is-primary" data-act="order" data-kind="purchase" data-warehouse-id="${esc(S.warehouseId)}"><b>入库</b><span>采购入库开单</span></button>
            <button type="button" class="wh-act-btn" data-act="order" data-kind="sale" data-warehouse-id="${esc(S.warehouseId)}"><b>出库</b><span>销售出库开单</span></button>
          </div>
          <div class="wh-act-sub">
            <button type="button" class="wh-sub-act" data-act="order" data-kind="transfer" data-warehouse-id="${esc(S.warehouseId)}">移库</button>
            <button type="button" class="wh-sub-act" data-act="stocktake-warehouse">盘点</button>
          </div>
        </div>
        <p class="wh-tip-text">点击图上的货格可查看存放商品、最近流水并直接开单；搜索框支持商品名、SKU 或库位码。</p>
      </div>
    `;
  }

  function boardSelectedHtml(loc) {
    const occ = occupancy(loc);
    const shelf = shelfOf(loc);
    const zone = zoneOf(loc);
    const isStock = STOCKABLE.has(loc.object_type);
    const typeText = isStock ? ('货位 · 第 ' + (loc.level || 1) + ' 层') : TYPE_META[loc.object_type].label;
    const parentText = shelf ? `${shelf.code}${shelf.name && shelf.name !== shelf.code ? ' · ' + shelf.name : ''}` : (zone ? `分区 ${zone.code}` : '直属仓库');
    const firstSku = (occ.rows[0] && occ.rows[0].sku) || '';

    return `
      <div class="wh-panel-head">
        <div class="wh-panel-head-main">
          <h3 class="wh-panel-title wh-loc-code">${esc(loc.code)}</h3>
          ${statusPillHtml(occ)}
        </div>
        <button type="button" class="wh-mini-btn wh-icon-btn" data-act="close-inspector" aria-label="取消选中" title="关闭">✕</button>
      </div>
      <dl class="wh-loc-meta">
        <div class="wh-meta-row"><dt>类型</dt><dd>${esc(typeText)}</dd></div>
        <div class="wh-meta-row"><dt>归属</dt><dd>${esc(parentText)}</dd></div>
        <div class="wh-meta-row"><dt>路径</dt><dd class="wh-path-text">${esc(pathLabel(loc, false))}</dd></div>
        ${loc.name && loc.name !== loc.code ? `<div class="wh-meta-row"><dt>名称</dt><dd>${esc(loc.name)}</dd></div>` : ''}
        ${loc.capacity ? `<div class="wh-meta-row"><dt>容量上限</dt><dd>${fmtQty(loc.capacity)} ${esc(loc.capacity_unit || '')}</dd></div>` : ''}
      </dl>
      ${!isStock ? `<div class="wh-nonstock-note">这是${esc(TYPE_META[loc.object_type].label)}，不直接存放库存。请点选货格或暂存位查看库存与办理出入库。</div>` : `
      <div class="wh-actions">
        <div class="wh-act-main">
          <button type="button" class="wh-act-btn is-primary" data-act="order" data-kind="purchase" data-loc-id="${esc(loc.id)}" data-sku="${esc(firstSku)}" data-warehouse-id="${esc(S.warehouseId)}" ${loc.active === false ? 'disabled' : ''}><b>入库</b><span>放入此位</span></button>
          <button type="button" class="wh-act-btn" data-act="order" data-kind="sale" data-loc-id="${esc(loc.id)}" data-sku="${esc(firstSku)}" data-warehouse-id="${esc(S.warehouseId)}" ${loc.active === false ? 'disabled' : ''}><b>出库</b><span>从此位出</span></button>
        </div>
        <div class="wh-act-sub">
          <button type="button" class="wh-sub-act" data-act="order" data-kind="transfer" data-loc-id="${esc(loc.id)}" data-sku="${esc(firstSku)}" data-warehouse-id="${esc(S.warehouseId)}" ${loc.active === false ? 'disabled' : ''}>移库</button>
          <button type="button" class="wh-sub-act" data-act="order" data-kind="stocktake" data-loc-id="${esc(loc.id)}" data-sku="${esc(firstSku)}" data-warehouse-id="${esc(S.warehouseId)}" ${loc.active === false ? 'disabled' : ''}>盘点</button>
        </div>
      </div>
      <div class="wh-panel-section">
        <div class="wh-sec-title">存放商品与流水 <span>${occ.rows.length ? occ.rows.length + ' 种在库' : ''}</span></div>
        <div data-role="selected-details">${selectedDetailsHtml(loc)}</div>
      </div>`}
    `;
  }

  function selectedDetailsHtml(loc) {
    if (!loc) return '';
    const rawRows = (S.locationStock && S.locationStock.locId === loc.id) ? S.locationStock.items : stocksAt(loc.id);
    const rows = rawRows.filter(r => Number(r.qty_base) > 0 && productMatchesFilter(r));
    let html = '';
    if (S.locationStockLoading && !rows.length) {
      html += `<p class="wh-muted-note">正在读取余额…</p>`;
    } else if (!rows.length) {
      html += rawRows.some(r => r.qty_base > 0)
        ? `<div class="wh-empty-slot-tip"><b>库位有货，但不符合当前筛选</b><button type="button" class="wh-link-btn" data-act="clear-catalog-filter">查看全部商品</button></div>`
        : `<div class="wh-empty-slot-tip"><b>当前空位</b><span>可点上方「入库」把商品放到这里</span></div>`;
    } else {
      const products = (host.getState && host.getState().products) || [];
      html += `<ul class="wh-stock-list">${rows.map((s) => {
        const p = products.find((x) => x.sku === s.sku);
        const low = p && Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock);
        return `<li>
          <div class="wh-stock-main">
            <b>${esc(s.name)}</b>
            <small>${esc(s.sku)}${s.brand ? ' · ' + esc(s.brand) : ''}${s.spec ? ' · ' + esc(s.spec) : ''}${s.barcode ? ' · 条码 ' + esc(s.barcode) : ''}${low ? ' · <span class="wh-inline-warn">低库存</span>' : ''}</small>
          </div>
          <div class="wh-stock-side">
            <strong>${fmtQty(s.qty_base)} <small>${esc(s.base_unit || '')}</small></strong>
            <button type="button" class="wh-link-btn" data-act="order" data-kind="sale" data-loc-id="${esc(loc.id)}" data-sku="${esc(s.sku)}" data-warehouse-id="${esc(S.warehouseId)}">出库</button>
          </div>
        </li>`;
      }).join('')}</ul>`;
    }
    html += `<div class="wh-mov-block"><div class="wh-sec-title wh-mov-title">最近流水</div>`;
    if (S.movementsLoading && (!S.movements || !S.movements.items.length)) {
      html += `<p class="wh-muted-note">正在读取流水…</p>`;
    } else if (!S.movements || !S.movements.items.length) {
      html += `<p class="wh-muted-note">这个库位还没有出入库记录</p>`;
    } else {
      html += `<ul class="wh-mov-list">${S.movements.items.slice(0, 8).map((m) => {
        const d = Number(m.delta);
        return `<li>
          <div class="wh-mov-main"><b>${esc(KIND_LABEL[m.kind] || m.kind)}</b><span>${esc(m.name || m.sku)}</span><small>${fmtTime(m.created_at)} · ${esc(m.document_id)}</small></div>
          <strong class="${d >= 0 ? 'is-pos' : 'is-neg'}">${d > 0 ? '+' : ''}${fmtQty(d)}</strong>
        </li>`;
      }).join('')}</ul>`;
    }
    return html + `</div>`;
  }

  function searchPanelHtml() {
    const results = searchResults();
    const whCount = new Set(results.map((r) => r.whId)).size;
    return `
      <div class="wh-panel-head">
        <div>
          <div class="wh-panel-eyebrow">搜索结果</div>
          <h3 class="wh-panel-title">“${esc(S.query.trim())}” 的存放位置</h3>
        </div>
        <button type="button" class="wh-mini-btn" data-act="clear-search">清空</button>
      </div>
      <div class="wh-search-summary" role="status">
        找到 <b>${results.length}</b> 个匹配位置${whCount > 1 ? `（跨 ${whCount} 个仓库）` : ''}
        ${S.searchOtherLoading ? '<span class="wh-muted-note"> · 正在查其他仓库…</span>' : ''}
      </div>
      ${results.length ? `<ul class="wh-result-list">${results.map((r) => `
        <li>
          <button type="button" class="wh-result-card ${r.loc.id === S.selectedId ? 'is-active' : ''}" data-act="search-locate" data-loc-id="${esc(r.loc.id)}" data-wh-id="${r.externalWhId ? esc(r.externalWhId) : ''}">
            <div class="wh-result-top">
              <b class="wh-result-code">${esc(r.loc.code)}</b>
              ${statusPillHtml({ key: r.statusKey, label: r.statusLabel })}
            </div>
            <div class="wh-result-path">${esc(r.whName)} · ${esc(r.path)}</div>
            ${r.sku ? `<div class="wh-result-stock"><span>${esc(r.name)} <small>(${esc(r.sku)})</small></span><b>${r.qty ? fmtQty(r.qty) + ' ' + esc(r.unit) : ''}</b></div>` : `<div class="wh-result-stock is-empty">空货位，可直接入库</div>`}
          </button>
        </li>`).join('')}</ul>` : `
        <div class="wh-no-result">
          <p>没有找到匹配「${esc(S.query.trim())}」的货位或商品。</p>
          <span>试试输入商品名称、SKU 编码，或货格编号（如“A-01”）。</span>
        </div>`}
    `;
  }

  function editInspectorHtml() {
    const loc = selectedObject();
    if (S.openForm === 'batch') return batchFormHtml();
    const wh = S.warehouse || {};
    if (!loc) {
      return `
        <div class="wh-panel-head">
          <div><div class="wh-panel-eyebrow">调整布局</div><h3 class="wh-panel-title">对象属性</h3></div>
        </div>
        <p class="wh-edit-guide">在左侧「添加对象」里选一种类型（货架、货格…），再到平面图上点一下即可放下；点图上的对象，这里会显示它的名称、容量等属性。</p>
        <div class="wh-panel-section">
          <details class="wh-adv-details">
            <summary>仓库尺寸</summary>
            <p class="wh-field-hint">当前仓库：宽 ${fmtMeters(wh.width)} × 深 ${fmtMeters(wh.depth)} × 高 ${fmtMeters(wh.height)}</p>
            <button type="button" class="btn btn-secondary wh-full-btn" data-act="edit-warehouse">修改仓库名称与尺寸</button>
          </details>
        </div>
      `;
    }
    const meta = TYPE_META[loc.object_type] || TYPE_META.bin;
    const isShelf = loc.object_type === 'shelf';
    const isStock = STOCKABLE.has(loc.object_type);
    const parents = activeLocs().filter((l) => (l.object_type === 'zone' || l.object_type === 'shelf') && l.id !== loc.id && !isDescendant(l.id, loc.id, mapById()));
    const meters = (mm) => +(Number(mm || 0) / 1000).toFixed(3);
    return `
      <div class="wh-panel-head">
        <div><div class="wh-panel-eyebrow">${meta.label}属性 ${S.dirtyIds.has(loc.id) ? '· 未保存' : ''}</div><h3 class="wh-panel-title">${esc(loc.code)}</h3></div>
        <button type="button" class="wh-mini-btn wh-icon-btn" data-act="close-inspector" aria-label="取消选中" title="关闭">✕</button>
      </div>
      <div class="wh-prop-stack">
        <label class="wh-field">编号（全仓唯一）<input class="input" type="text" data-prop="code" value="${esc(loc.code)}" maxlength="60"></label>
        <label class="wh-field">名称<input class="input" type="text" data-prop="name" value="${esc(loc.name || '')}" maxlength="80"></label>
        ${isStock ? `
        <div class="wh-prop-grid">
          <label class="wh-field">在第几层<input class="input" type="number" min="1" max="99" data-prop="level" value="${esc(loc.level || 1)}"></label>
          <label class="wh-field">层高（米）<input class="input" type="number" min="0.05" max="100" step="0.05" data-prop="height" data-unit="m" value="${meters(loc.height)}"></label>
        </div>
        <div class="wh-prop-grid">
          <label class="wh-field">容量上限（留空不限）<input class="input" type="number" min="0" step="1" placeholder="不限" data-prop="capacity" value="${loc.capacity != null ? esc(loc.capacity) : ''}"></label>
          <label class="wh-field">容量单位（件/箱）<input class="input" type="text" placeholder="件" data-prop="capacity_unit" value="${esc(loc.capacity_unit || '')}"></label>
        </div>` : isShelf ? `
        <label class="wh-field">每层格数（建货格时参考）<input class="input" type="number" min="1" max="20" data-prop="per_layer" value="${esc(loc._perLayer || 4)}"></label>
        <div class="wh-prop-grid">
          <label class="wh-field">货架宽（米）<input class="input" type="number" min="0.2" max="100" step="0.05" data-prop="width" data-unit="m" value="${meters(loc.width)}"></label>
          <label class="wh-field">货架深（米）<input class="input" type="number" min="0.1" max="100" step="0.05" data-prop="depth" data-unit="m" value="${meters(loc.depth)}"></label>
        </div>
        <label class="wh-field">货架总高（米）<input class="input" type="number" min="0.2" max="100" step="0.05" data-prop="height" data-unit="m" value="${meters(loc.height)}"></label>` : `
        <div class="wh-prop-grid">
          <label class="wh-field">长（米）<input class="input" type="number" min="0.1" max="1000" step="0.05" data-prop="width" data-unit="m" value="${meters(loc.width)}"></label>
          <label class="wh-field">深（米）<input class="input" type="number" min="0.1" max="1000" step="0.05" data-prop="depth" data-unit="m" value="${meters(loc.depth)}"></label>
        </div>
        <label class="wh-field">高（米）<input class="input" type="number" min="0.05" max="1000" step="0.05" data-prop="height" data-unit="m" value="${meters(loc.height)}"></label>`}
        <label class="wh-field">放在哪里（所属位置）
          <select class="select" data-prop="parent_id">
            <option value="">直属仓库（地面）</option>
            ${parents.map((p) => `<option value="${esc(p.id)}" ${loc.parent_id === p.id ? 'selected' : ''}>${esc(TYPE_META[p.object_type].label + ' ' + p.code)}</option>`).join('')}
          </select>
        </label>
        <div class="wh-obj-btn-row">
          <button type="button" class="wh-mini-btn" data-act="rotate--90" title="逆时针旋转 90°">↺ 逆时针 90°</button>
          <button type="button" class="wh-mini-btn" data-act="rotate-90" title="顺时针旋转 90°">↻ 顺时针 90°</button>
          <button type="button" class="wh-mini-btn" data-act="duplicate">复制一个</button>
        </div>
        <div class="wh-obj-btn-row">
          <button type="button" class="wh-mini-btn" data-act="toggle-active">${loc.active === false ? '重新启用' : '停用'}</button>
          ${isShelf ? `<button type="button" class="wh-mini-btn" data-act="quick-batch" data-target-id="${esc(loc.id)}">一键建货格</button>` : ''}
          <button type="button" class="wh-mini-btn is-danger" data-act="delete-obj">删除</button>
        </div>
        <details class="wh-adv-details">
          <summary>精确调整（毫米尺寸 / 旋转 / 坐标）</summary>
          <div class="wh-prop-grid">
            <label class="wh-field">宽（mm）<input class="input" type="number" min="1" max="1000000" step="50" data-prop="width" value="${Math.round(loc.width)}"></label>
            <label class="wh-field">深（mm）<input class="input" type="number" min="1" max="1000000" step="50" data-prop="depth" value="${Math.round(loc.depth)}"></label>
          </div>
          <label class="wh-field">高（mm）<input class="input" type="number" min="1" max="1000000" step="50" data-prop="height" value="${Math.round(loc.height)}"></label>
          <div class="wh-prop-grid">
            <label class="wh-field">局部 X（mm）<input class="input" type="number" step="50" data-prop="x" value="${Math.round(loc.x)}"></label>
            <label class="wh-field">局部 Y（mm）<input class="input" type="number" step="50" data-prop="y" value="${Math.round(loc.y)}"></label>
          </div>
          <div class="wh-prop-grid">
            <label class="wh-field">底面高度 Z（mm）<input class="input" type="number" min="0" step="50" data-prop="z" value="${Math.round(loc.z)}"></label>
            <label class="wh-field">旋转角（度，逆时针正）<input class="input" type="number" step="90" data-prop="rotation_z" value="${esc(loc.rotation_z || 0)}"></label>
          </div>
          <p class="wh-field-hint">局部 X / Y 相对父级底面中心；没有父级时相对仓库左下角（西南角）原点。</p>
          <label class="wh-field">对象类型
            <select class="select" data-prop="object_type">${ADD_TYPES.map((t) => `<option value="${t}" ${loc.object_type === t ? 'selected' : ''}>${TYPE_META[t].label}</option>`).join('')}</select>
          </label>
        </details>
      </div>
    `;
  }
  function batchFormHtml() {
    const shelves = activeLocs().filter((l) => l.object_type === 'shelf');
    const selShelf = selectedObject() && selectedObject().object_type === 'shelf' ? selectedObject().id : (shelves[0] ? shelves[0].id : '');
    return `
      <div class="wh-panel-head">
        <div><div class="wh-panel-eyebrow">批量建货格</div><h3 class="wh-panel-title">一次生成整齐货格</h3></div>
        <button type="button" class="wh-mini-btn wh-icon-btn" data-act="open-batch" aria-label="关闭批量建货格" title="关闭">✕</button>
      </div>
      <form class="wh-batch-form" data-form="batch" onsubmit="return false">
        <label class="wh-field">放到哪个货架
          <select name="shelf_id" data-batch-field>
            <option value="">不选货架（直接铺在仓库地面）</option>
            ${shelves.map((s) => `<option value="${esc(s.id)}" ${s.id === selShelf ? 'selected' : ''}>${esc(s.code + ' · ' + (s.name || '货架'))}</option>`).join('')}
          </select>
        </label>
        <div class="wh-prop-grid">
          <label class="wh-field">每排/每层列数<input type="number" name="cols" data-batch-field min="1" max="20" value="4"></label>
          <label class="wh-field">层数（层）<input type="number" name="levels" data-batch-field min="1" max="12" value="3"></label>
        </div>
        <div class="wh-prop-grid">
          <label class="wh-field">编号前缀（可留空）<input type="text" name="prefix" data-batch-field placeholder="默认取货架编码"></label>
          <label class="wh-field">起始序号<input type="number" name="start" data-batch-field min="1" max="9999" value="1"></label>
        </div>
        <div class="wh-batch-preview" data-role="batch-preview"></div>
        <div class="wh-obj-btn-row">
          <button type="button" class="btn btn-primary wh-btn" data-act="submit-batch">生成到布局</button>
          <button type="button" class="btn btn-secondary wh-btn" data-act="open-batch">取消</button>
        </div>
        <p class="wh-field-hint">生成的是草稿货格，确认满意后点顶部「保存布局」写入。</p>
      </form>
    `;
  }

  function warehouseFormHtml(wh) {
    const editing = !!wh;
    return `
      <div class="wh-panel-head">
        <div><div class="wh-panel-eyebrow">${editing ? '仓库设置' : '第 1 步 / 新建仓库'}</div><h3 class="wh-panel-title">${editing ? '修改仓库信息' : '新建仓库'}</h3></div>
        <button type="button" class="wh-mini-btn wh-icon-btn" data-act="close-inspector" aria-label="关闭" title="关闭">✕</button>
      </div>
      <form class="wh-wh-form" onsubmit="return false">
        ${editing ? `<input type="hidden" name="id" value="${esc(wh.id)}">` : ''}
        <label class="wh-field">仓库编码 <span class="wh-req">*</span><input type="text" name="code" required maxlength="64" placeholder="例如：WH-02" value="${editing ? esc(wh.code) : ''}"></label>
        <label class="wh-field">仓库名称 <span class="wh-req">*</span><input type="text" name="name" required maxlength="80" placeholder="例如：华东一号仓" value="${editing ? esc(wh.name) : ''}"></label>
        <label class="wh-field">仓库地址<input type="text" name="address" maxlength="200" placeholder="选填" value="${editing ? esc(wh.address || '') : ''}"></label>
        <div class="wh-prop-grid">
          <label class="wh-field">地面宽（米）<input type="number" name="width_m" min="1" max="10000" step="0.5" value="${editing ? (Number(wh.width) / 1000) : 20}"></label>
          <label class="wh-field">地面深（米）<input type="number" name="depth_m" min="1" max="10000" step="0.5" value="${editing ? (Number(wh.depth) / 1000) : 12}"></label>
        </div>
        <label class="wh-field">层高（米）<input type="number" name="height_m" min="2" max="50" step="0.5" value="${editing ? (Number(wh.height) / 1000) : 6}"></label>
        ${editing ? `<label class="wh-field">仓库状态<select name="active"><option value="1" ${wh.active !== false ? 'selected' : ''}>启用中</option><option value="0" ${wh.active === false ? 'selected' : ''}>停用（不再用于新单据）</option></select></label>` : ''}
        <div class="wh-form-error" data-role="wh-form-error" hidden></div>
        <div class="wh-obj-btn-row">
          <button type="submit" class="btn btn-primary wh-btn wh-flex1">${editing ? '保存设置' : '创建仓库'}</button>
          <button type="button" class="btn btn-secondary wh-btn" data-act="close-inspector">取消</button>
        </div>
      </form>
    `;
  }

  // 面板内表单提交（事件委托在 wrap 上，submit 不冒泡到 click，单独监听）
  document.addEventListener('submit', (e) => {
    if (e.target && e.target.classList && e.target.classList.contains('wh-wh-form') && S.root && S.root.contains(e.target)) {
      e.preventDefault();
      submitWarehouseForm(e.target);
    }
  });

  // ---------------- 后台同步：只刷新库存角标，保留草稿/选中/搜索 ----------------
  async function onBackgroundRefresh() {
    if (!isWarehouseVisible() || !S.warehouseId || S.loadingMap || S.savingLayout) return;
    try {
      const res = await host.action('get_warehouse_map', { warehouse_id: S.warehouseId });
      const d = res.data || {};
      S.stocks = clone(d.stocks || []);
      S.summary = d.summary || S.summary;
      if (d.warehouse) {
        const wInList = S.warehouses.find((w) => w.id === S.warehouseId);
        if (wInList) wInList.occupied_locations = d.warehouse.occupied_locations;
        if (S.mode === 'board' && !S.openForm) S.warehouse = d.warehouse;
      }
      if (S.mode === 'board') {
        renderMap({ preserveView: true });
        updateMobileList();
        if (!S.selectedId && !S.query.trim() && !S.openForm) renderInspector();
        else if (S.selectedId) renderSelectedDetailListsOnly();
      } else {
        renderMap({ preserveView: true });
      }
      renderWarehouseOptions();
    } catch (_) {}
  }

  // ---------------- 注册入口 ----------------
  function register(h) {
    if (h) host = h;
    if (!host) throw new Error('仓库模块需要 host');
    if (register._done) return;
    register._done = true;

    host.addView({
      id: 'warehouse', title: '仓库', icon: 'warehouse',
      canLeave: () => true,
      mount: (root, params) => {
        S.root = root;
        S.hostMounted = true;
        mountShell(root);
        if (params && params.warehouse_id) S.warehouseId = String(params.warehouse_id);
        renderAll();
        loadWarehouses().then(() => {
          if (params && params.location_id) {
            const loc = S.locations.find((l) => String(l.id) === String(params.location_id));
            if (loc) selectLocation(loc.id);
          } else if (params && params.sku && S.warehouse) {
            // 深链带上 SKU：直接按它搜索存放位置，右侧列出所在库位
            onSearchInput(String(params.sku));
          }
        });
        return () => {
          S.hostMounted = false;
          if (ui.resizeObserver) ui.resizeObserver.disconnect();
          if (ui.shellObserver) ui.shellObserver.disconnect();
        };
      },
    });
  }

  window.DajuWarehouse = { register };
  window.DajuWarehouseGeometry = {
    worldPosition, localToWorldOffset, worldOffsetToLocal, project, unproject,
    normAngle, TYPE_META, footprintWorld,
  };
  if (window.dajuHost && typeof window.dajuHost.addView === 'function') {
    register(window.dajuHost);
  }
})();
