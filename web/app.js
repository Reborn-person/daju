/* 大橘进销存 — 原生 JavaScript 工作台 */
(function () {
  'use strict';

  // ---------------- 工具函数 ----------------
  const $ = (id) => document.getElementById(id);

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k in node && k !== 'list' && typeof v !== 'object') {
          try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); }
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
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

  function uuid() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const h = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return h.slice(0, 8) + '-' + h.slice(8, 12) + '-' + h.slice(12, 16) + '-' + h.slice(16, 20) + '-' + h.slice(20);
  }

  // 人民币元字符串 -> 整数分（严格校验，拒绝多余小数与科学计数法）
  function yuanToCents(str) {
    const s = String(str == null ? '' : str).trim();
    if (!/^\d+(\.\d{1,2})?$/.test(s)) {
      throw new Error('请输入正确的金额，最多保留两位小数（例如 12.50）');
    }
    const [intPart, decPart = ''] = s.split('.');
    const cents = Number(intPart) * 100 + Number((decPart + '00').slice(0, 2));
    if (!Number.isSafeInteger(cents)) throw new Error('金额超出可处理范围');
    return cents;
  }

  function formatMoney(cents, withSymbol) {
    const n = Number(cents);
    if (!Number.isFinite(n)) return '—';
    const sign = n < 0 ? '-' : '';
    const abs = Math.abs(Math.round(n));
    const yuan = Math.floor(abs / 100);
    const cent = String(abs % 100).padStart(2, '0');
    const yuanStr = yuan.toLocaleString('zh-CN');
    return (withSymbol === false ? '' : '¥') + sign + yuanStr + '.' + cent;
  }

  // 单价去掉小数尾零：18.85 → 18.85，18.80 → 18.8，18.00 → 18
  function formatUnitPrice(cents, withSymbol) {
    const s = formatMoney(cents, withSymbol);
    return s.indexOf('.') >= 0 ? s.replace(/0+$/, '').replace(/\.$/, '') : s;
  }

  function parseIsoDate(value) {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function formatTime(value, withSeconds) {
    const d = parseIsoDate(value);
    if (!d) return '—';
    const pad = (n) => String(n).padStart(2, '0');
    const base = pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    return withSeconds ? base + ':' + pad(d.getSeconds()) : base;
  }

  function localDayKey(date) {
    const pad = (n) => String(n).padStart(2, '0');
    return date.getFullYear() + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate());
  }

  function escapeText(s) {
    return String(s == null ? '' : s);
  }

  // ---------------- 状态 ----------------
  const state = {
    user: null,                // 当前登录账号 {id, username, display_name, role, role_label}
    products: [],
    documents: [],
    movements: [],
    modules: null,
    chat: { configured: false, mode: 'read', model: '' },
    demo: false,
    loaded: false,
    loading: false,
    connected: false,
    lastSyncedAt: null,
    view: 'overview',
    chartRange: 7,
    productQuery: '', selectedProductSkus: new Set(),
    productPage: 1,
    lowOnly: false,
    productUnits: {},          // sku -> [{unit, unit_factor, is_base, ...}]（包装换算，按页懒加载缓存）
    productUnitsPending: new Set(),
    productUnitSel: {},        // sku -> 当前库存列表显示单位（仅本页会话记忆）
    docFilter: 'all',
    docQuery: '',
    docDateFrom: '',
    docDateTo: '',
    movFilter: 'all',
    movQuery: '',
    aiOpen: false,
    aiSending: false,
    chatHistory: [],
    selectedDocs: new Set(),
    pendingIds: { product: uuid() },
    category: 'home',          // 当前大类
    settingsSection: 'about',  // 设置页当前分区
    lastByCat: {},             // 每个大类最后访问的子项，切回大类时回到原处
  };

  // ---------------- 网络 ----------------
  async function fetchJson(url, options) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), options && options.timeout ? options.timeout : 20000);
    let res;
    try {
      res = await fetch(url, Object.assign({ credentials: 'same-origin', signal: controller.signal }, options || {}));
    } catch (err) {
      clearTimeout(timeout);
      if (err && err.name === 'AbortError') {
        const e = new Error('请求超时，请检查本地服务状态后重试');
        e.code = 'TIMEOUT';
        throw e;
      }
      const e = new Error('无法连接本地服务，请确认服务已启动');
      e.code = 'NETWORK';
      throw e;
    }
    clearTimeout(timeout);

    let body = null;
    try {
      body = await res.json();
    } catch (_) {
      const e = new Error('服务返回了无法识别的数据（HTTP ' + res.status + '）');
      e.code = 'BAD_JSON';
      throw e;
    }
    if (!res.ok || !body || body.ok === false) {
      const msg = (body && body.error && body.error.message) ? body.error.message : ('请求失败（HTTP ' + res.status + '）');
      const e = new Error(msg);
      e.code = (body && body.error && body.error.code) || String(res.status);
      e.details = body && body.error && body.error.details;
      e.steps = body && body.steps;
      e.refreshState = body && body.refresh_state;
      e.httpStatus = res.status;
      if (res.status === 401 && window.DajuAuth && typeof window.DajuAuth.onUnauthorized === 'function') {
        try { window.DajuAuth.onUnauthorized(); } catch (_) { /* ignore */ }
      }
      throw e;
    }
    return body;
  }

  // 网页 /api/action 显式白名单：基础动作 + 仓库模块公开动作（服务端另有白名单）
  const MODULE_ACTION_WHITELIST = new Set([
    'create_product', 'list_warehouses', 'save_warehouse', 'get_warehouse_map', 'save_warehouse_layout',
    'get_location_stock', 'list_warehouse_movements',
    'transfer_stock', 'stocktake', 'return_goods', 'purchase', 'sale',
    'list_documents', 'get_document', 'list_products', 'get_stock', 'list_movements',
    'list_locations', 'save_location', 'create_warehouse',
    'preview_catalog_import', 'import_catalog', 'catalog_health', 'list_catalog_categories',
    'save_doc_draft', 'get_doc_draft', 'list_doc_drafts', 'post_doc_draft', 'void_doc_draft',
    'get_app_settings', 'save_app_settings',
  ]);

  async function postAction(name, args) {
    if (!MODULE_ACTION_WHITELIST.has(name)) {
      const e = new Error('不允许的网页动作：' + String(name));
      e.code = 'ACTION_NOT_ALLOWED';
      throw e;
    }
    return fetchJson('/api/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, args }),
      timeout: 25000,
    });
  }

  // 统一业务信封解包：服务端可能直接返回 {ok,data} 或在 HTTP 200 返回 {ok:false}
  async function moduleAction(name, args) {
    if (!MODULE_ACTION_WHITELIST.has(name)) {
      const e = new Error('不允许的网页动作：' + String(name));
      e.code = 'ACTION_NOT_ALLOWED';
      throw e;
    }
    const res = await postAction(name, (args && typeof args === 'object') ? args : {});
    if (!res || res.ok !== true) {
      const info = (res && res.error) || {};
      const e = new Error(info.message || '业务操作未成功');
      e.code = info.code || 'ACTION_FAILED';
      e.details = info.details;
      throw e;
    }
    return res;
  }

  // ---------------- Toast ----------------
  let lastToast = null;
  function toast(message, isError, action) {
    const region = $('toastRegion');
    // 同一条提示在极短时间内重复触发时只保留一条（如刷新与保存各弹一次相同文案）
    const now = Date.now();
    if (lastToast && !action && lastToast.message === String(message) && lastToast.isError === Boolean(isError) && now - lastToast.at < 1500) return;
    lastToast = { message: String(message), isError: Boolean(isError), at: now };
    const item = el('div', { class: 'toast' + (isError ? ' err' : ''), role: isError ? 'alert' : 'status' });
    item.appendChild(el('span', { text: message }));
    if (action && typeof action.onClick === 'function') {
      const btn = el('button', { type: 'button', class: 'toast-action', text: action.label });
      btn.addEventListener('click', () => { action.onClick(); item.remove(); });
      item.appendChild(btn);
    }
    region.appendChild(item);
    setTimeout(() => { if (item.parentNode) item.remove(); }, isError ? 5200 : 3600);
  }

  // ---------------- 空状态插图（自绘 SVG） ----------------
  function emptyIllustration(kind) {
    const wrap = document.createElement('div');
    wrap.innerHTML = (
      '<svg class="empty-art" viewBox="0 0 120 96" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">' +
      '<rect x="14" y="14" width="92" height="68" rx="14" fill="#FFF4EB"/>' +
      '<path d="M24 30h72M24 44h48M24 58h56" stroke="#F5D4B8" stroke-width="5" stroke-linecap="round"/>' +
      '<circle cx="84" cy="60" r="21" fill="#FFF1E6"/>' +
      '<circle cx="84" cy="61" r="14" fill="#EA580C"/>' +
      '<path d="M85 47c0.5-4 3.5-7 8-7.5 0 4.5-2.5 7.5-7.5 8" fill="#3E8E4E"/>' +
      '<path d="M76 56c2-2.2 4.8-3.3 7.8-3" stroke="#FB923C" stroke-width="2.4" stroke-linecap="round"/>' +
      '<circle cx="32" cy="22" r="3" fill="#FDBA74"/>' +
      '</svg>'
    );
    return wrap.firstChild;
  }

  function renderEmpty(container, opts) {
    container.replaceChildren();
    const box = el('div', { class: 'empty-state' + (opts.compact ? ' compact' : '') });
    box.appendChild(emptyIllustration(opts.kind || 'default'));
    box.appendChild(el('p', { class: 'empty-title', text: opts.title }));
    if (opts.desc) box.appendChild(el('p', { class: 'empty-desc', text: opts.desc }));
    if (opts.actionLabel) {
      const btn = el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: opts.actionLabel });
      btn.addEventListener('click', opts.onAction);
      box.appendChild(btn);
    }
    container.appendChild(box);
  }

  // ---------------- 数据派生 ----------------
  function getLowStockProducts() {
    return state.products.filter((p) => Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock));
  }

  function docKindLabel(kind) {
    const labels = {
      purchase: '采购入库', sale: '销售出库', transfer: '库存调拨', stocktake: '库存盘点',
      sale_return: '销售退货', purchase_return: '采购退货', transfer_stock: '库存调拨', return_goods: '退货',
    };
    return labels[kind] || String(kind || '单据');
  }

  function sourceLabel(source) {
    const map = { web: '网页', mcp: 'MCP', chat: 'AI', demo: '演示数据' };
    return map[source] || source || '—';
  }

  function docIdShort(id) {
    const s = String(id || '');
    return s.length > 14 ? s.slice(0, 8) + '…' + s.slice(-4) : s || '—';
  }

  // ---------------- 顶部与全局渲染 ----------------
  const SETTINGS_META = {
    ai: ['AI 模型', '配置供应商、API Key 与可用模型'],
    perm: ['助手权限', '控制 AI 助手能对账本做什么'],
    mcp: ['MCP 接入', '让外部智能体通过 MCP 查询或操作账本'],
    about: ['账本与关于', '账本信息、同步状态与备份提醒'],
  };
  function ledgerName() { return state.demo ? '演示账本' : state.catalogReview ? '资料复核副本' : '本地账本'; }
  function isAdmin() { return !!(state.user && state.user.role === 'admin'); }
  function viewTitle(view) {
    if (view === 'settings') return (SETTINGS_META[state.settingsSection] || SETTINGS_META.about)[0];
    const titles = { overview: '经营概览', products: '商品库存', documents: '单据', movements: '库存流水', admin: '账户管理' };
    if (titles[view]) return titles[view];
    const rec = viewRegistry.get(view);
    return rec ? rec.title : '经营概览';
  }

  function renderChrome() {
    const name = ledgerName();
    $('brandLedgerLabel').textContent = name;
    $('brandLedgerLabel').classList.toggle('demo', state.demo);
    document.title = '大橘进销存 · ' + name + ' · ' + viewTitle(state.view);

    const dot = $('syncDot');
    dot.className = 'status-dot ' + (state.connected ? 'ok' : state.loaded ? 'err' : '');
    $('syncLabel').textContent = state.loading
      ? '正在同步数据…'
      : state.connected
        ? (state.lastSyncedAt ? '已同步 ' + formatTime(state.lastSyncedAt.toISOString()).slice(6) : '已连接账本')
        : '未连接服务';

    $('connBanner').hidden = state.connected || !state.loaded;
    $('refreshBtn').disabled = state.loading;

    const now = new Date();
    const weekNames = ['日', '一', '二', '三', '四', '五', '六'];
    $('todayLabel').textContent = (state.catalogReview ? '资料复核副本 · ' : '') + now.getFullYear() + '年' + (now.getMonth() + 1) + '月' + now.getDate() + '日 · 星期' + weekNames[now.getDay()];

    updateNavState();
  }

  // ---------------- 模块视图 / 单据动作 / 模块注册表 ----------------
  const BUILTIN_VIEWS = new Set(['overview', 'products', 'documents', 'movements', 'settings']);
  const viewRegistry = new Map();
  const viewInstances = new Map(); // id -> {root, cleanup, mounted}
  const documentActions = new Map();
  const moduleRegistry = new Map(); // name -> {name, url, loaded, registered, error}
  let modulesPromise = null;
  let modulesInitialized = false;
  const pendingModuleNames = new Set();
  let draftBadgeCache = 0;
  let auditPendingBadge = 0;

  // ---------------- 导航模型：顶部大类 → 左侧子项 ----------------
  // 声明式配置，书写顺序即界面顺序。子项可用性：内置视图恒可用，模块视图须已注册；when 可追加条件。
  const NAV = [
    { id: 'home', label: '工作台', items: [
      { view: 'overview', label: '经营概览', icon: 'grid' },
    ] },
    { id: 'business', label: '业务', items: [
      { view: 'doc-workspace', label: '开单', icon: 'edit', badge: () => (draftBadgeCache ? String(draftBadgeCache) : '') },
      { view: 'documents', label: '单据', icon: 'file' },
      { view: 'finance', label: '收付款', icon: 'wallet' },
      { view: 'movements', label: '库存流水', icon: 'flow' },
      { view: 'reports', label: '报表中心', icon: 'chart' },
    ] },
    { id: 'audit', label: '审核', items: [
      { view: 'audit', label: '单据审核', icon: 'shield', badge: () => (auditPendingBadge ? String(auditPendingBadge) : '') },
    ] },
    { id: 'stock', label: '库存', items: [
      { view: 'products', label: '商品库存', icon: 'box',
        badge: () => { const n = getLowStockProducts().length; return n ? String(n) : ''; } },
      { view: 'warehouse', label: '仓库', icon: 'warehouse' },
    ] },
    { id: 'data', label: '资料', items: [
      { view: 'brands', label: '商品资料', icon: 'tag' },
      { view: 'units', label: '包装单位', icon: 'layers' },
      { view: 'partners', label: '往来单位', icon: 'users' },
      { view: 'prices', label: '价格体系', icon: 'percent' },
    ] },
    { id: 'settings', label: '设置', items: [
      { view: 'print-center', label: '打印中心', icon: 'printer' },
      { view: 'settings', section: 'ai', label: 'AI 模型', icon: 'sparkles' },
      { view: 'settings', section: 'perm', label: '助手权限', icon: 'shield' },
      { view: 'settings', section: 'mcp', label: 'MCP 接入', icon: 'plug' },
      { view: 'settings', section: 'about', label: '账本与关于', icon: 'info' },
    ] },
    { id: 'admin', label: '管理', items: [
      { view: 'admin', label: '账户管理', icon: 'users', when: () => isAdmin() },
      { view: 'oplog', label: '操作日志', icon: 'history', when: () => isAdmin() },
    ] },
  ];
  const navIndex = new Map(); // navKey -> {cat, item, key}

  function navItemKey(item) { return item.view + (item.section ? '/' + item.section : ''); }
  function itemParams(item) { return item.section ? { section: item.section } : (item.params || undefined); }
  const VIEW_MODULES = {
    finance: 'finance', reports: 'reports',
    brands: 'catalog', units: 'catalog', partners: 'catalog', prices: 'catalog',
    warehouse: 'warehouse', 'print-center': 'printing',
  };
  function viewModule(view, section) {
    if (view === 'settings') return section === 'about' ? null : 'settings';
    return VIEW_MODULES[view] || null;
  }
  function moduleAllowed(mod) {
    if (!mod || !state.user || isAdmin()) return true;
    const perms = state.user.permissions;
    if (!perms || !perms.modules || typeof perms.modules !== 'object') return true;
    return perms.modules[mod] !== false;
  }
  function itemAvailable(item) {
    if (typeof item.when === 'function' && !item.when()) return false;
    if (!moduleAllowed(viewModule(item.view, item.section))) return false;
    return BUILTIN_VIEWS.has(item.view) || viewRegistry.has(item.view);
  }
  // 当前视图对应的导航键：设置页按分区区分，其它视图取第一个匹配项
  function currentNavKey() {
    const view = state.view;
    if (view === 'settings') return 'settings/' + (state.settingsSection || 'about');
    for (const [key, entry] of navIndex) if (entry.item.view === view) return key;
    return null;
  }

  // 整体重建导航 DOM（大类按钮 + 所有子菜单分组）。所有分组都留在 DOM 里、只隐藏非当前大类，
  // 以便深链与自动化测试随时能按 data-nav 找到入口。
  function buildNav() {
    const catNav = $('catNav'), cats = $('subnavCats'), groups = $('subnavGroups');
    if (!catNav || !groups) return;
    catNav.replaceChildren(); cats.replaceChildren(); groups.replaceChildren();
    navIndex.clear();
    for (const cat of NAV) {
      catNav.appendChild(el('button', { type: 'button', class: 'cat-btn', dataset: { cat: cat.id }, text: cat.label }));
      cats.appendChild(el('button', { type: 'button', class: 'cat-chip', dataset: { cat: cat.id }, text: cat.label }));
      const group = el('div', { class: 'subnav-group', dataset: { group: cat.id } },
        el('p', { class: 'subnav-label', text: cat.label }));
      for (const item of cat.items) {
        const key = navItemKey(item);
        navIndex.set(key, { cat, item, key });
        const btn = el('button', { type: 'button', class: 'subnav-item', dataset: { nav: item.view, navKey: key },
          title: item.label, 'aria-label': item.label },
          svgIcon(item.icon || 'grid'),
          el('span', { text: item.label }));
        if (item.badge) btn.appendChild(el('span', { class: 'nav-badge', hidden: true }));
        group.appendChild(btn);
      }
      groups.appendChild(group);
    }
    updateNavState();
  }

  // 只更新高亮、显隐与角标；每次渲染都会调用，必须轻量
  function updateNavState() {
    const key = currentNavKey();
    const entry = key ? navIndex.get(key) : null;
    const catAvailable = new Map(NAV.map((c) => [c.id, c.items.some(itemAvailable)]));
    let catId = entry ? entry.cat.id : 'home';
    if (!catAvailable.get(catId)) catId = (NAV.find((c) => catAvailable.get(c.id)) || { id: 'home' }).id;
    state.category = catId;
    if (entry) state.lastByCat[catId] = key;

    document.querySelectorAll('#catNav [data-cat], #subnavCats [data-cat]').forEach((b) => {
      const on = b.dataset.cat === catId;
      b.hidden = !catAvailable.get(b.dataset.cat);
      b.classList.toggle('is-active', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    document.querySelectorAll('#subnavGroups [data-group]').forEach((g) => { g.hidden = g.dataset.group !== catId; });
    document.querySelectorAll('#subnavGroups [data-nav-key]').forEach((btn) => {
      const rec = navIndex.get(btn.dataset.navKey);
      btn.hidden = !rec || !itemAvailable(rec.item);
      const on = btn.dataset.navKey === key;
      btn.classList.toggle('is-active', on);
      if (on) btn.setAttribute('aria-current', 'page'); else btn.removeAttribute('aria-current');
      const badge = btn.querySelector('.nav-badge');
      if (rec && badge) {
        const text = String(rec.item.badge ? (rec.item.badge() || '') : '');
        badge.textContent = text;
        badge.hidden = !text;
      }
    });
  }

  // 点大类：回到该大类上次停留的子项；没有则进第一个可用子项
  function switchCategory(catId) {
    if (catId === state.category) return;
    const cat = NAV.find((c) => c.id === catId);
    if (!cat) return;
    const last = state.lastByCat[catId] ? navIndex.get(state.lastByCat[catId]) : null;
    if (last && itemAvailable(last.item)) return switchView(last.item.view, itemParams(last.item));
    const first = cat.items.find(itemAvailable);
    if (first) return switchView(first.view, itemParams(first));
    return false;
  }

  function addView(def) {
    if (!def || typeof def !== 'object') throw new Error('addView 参数无效');
    const id = String(def.id || '');
    if (!/^[a-z][a-z0-9-]*$/.test(id) || BUILTIN_VIEWS.has(id)) {
      throw new Error('视图 ID 无效或与内置视图冲突：' + id);
    }
    if (typeof def.title !== 'string' || !def.title.trim() || typeof def.mount !== 'function') {
      throw new Error('视图必须提供 title 和 mount：' + id);
    }
    const existing = viewRegistry.get(id);
    if (existing) {
      if (existing.mount !== def.mount) throw new Error('视图重复注册：' + id);
      return id;
    }
    const record = {
      id, title: def.title.trim(), mount: def.mount,
      icon: typeof def.icon === 'string' ? def.icon : 'grid',
      canLeave: typeof def.canLeave === 'function' ? def.canLeave : null,
    };
    viewRegistry.set(id, record);
    mountRegisteredView(record);
    buildNav();
    return id;
  }

  function mountRegisteredView(record) {
    if (viewInstances.has(record.id)) return viewInstances.get(record.id);
    const root = document.createElement('section');
    root.id = 'view-' + record.id;
    root.className = 'view module-view';
    root.setAttribute('aria-label', record.title);
    root.hidden = state.view !== record.id;
    root.classList.toggle('is-active', state.view === record.id);
    $('mainContent').appendChild(root);
    const inst = { root, cleanup: null, mounted: false };
    viewInstances.set(record.id, inst);
    return inst;
  }

  function activateViewInstance(id, params) {
    const record = viewRegistry.get(id);
    if (!record) return false;
    const inst = mountRegisteredView(record);
    inst.root.hidden = false;
    inst.root.classList.add('is-active');
    if (!inst.mounted || params !== undefined) {
      try {
        if (typeof inst.cleanup === 'function') inst.cleanup();
        inst.cleanup = record.mount(inst.root, params);
        inst.mounted = true;
      } catch (err) {
        console.error('模块视图挂载失败：' + id, err);
        toast('视图「' + record.title + '」加载失败：' + (err.message || err), true);
      }
    }
    return true;
  }

  function deactivateOtherViews(activeId) {
    for (const v of BUILTIN_VIEWS) {
      const sec = $('view-' + v);
      sec.hidden = v !== activeId;
      sec.classList.toggle('is-active', v === activeId);
    }
    for (const [id, inst] of viewInstances.entries()) {
      if (id === activeId) {
        inst.root.hidden = false;
        inst.root.classList.add('is-active');
      } else {
        // 隐藏而不销毁：持久挂载，保留布局草稿、滚动位置与查询条件
        inst.root.hidden = true;
        inst.root.classList.remove('is-active');
      }
    }
  }

  // 离开当前模块视图前征求未保存确认；同视图带参数重挂载同样视为"离开"
  // 传入上下文让视图区分「仅切换页面（DOM 保留在内存）」与「真正重挂载覆盖内容」
  function canLeaveCurrentView(ctx) {
    const inst = viewInstances.get(state.view);
    if (!inst || !inst.mounted) return true;
    const record = viewRegistry.get(state.view);
    if (!record || typeof record.canLeave !== 'function') return true;
    return record.canLeave(ctx || {}) !== false;
  }

  // 模块脚本是异步加载的：刚打开页面就点模块入口时，视图可能还没注册。
  // 这里等注册完成（模块全部加载完仍没有则回退概览），避免点了入口却停在概览页。
  let modulesSettled = false;
  const pendingSwitchTimers = new Map();
  function navHasView(view) {
    for (const entry of navIndex.values()) if (entry.item.view === view) return true;
    return false;
  }
  function deferSwitchUntilRegistered(view, params, opts) {
    if (pendingSwitchTimers.has(view)) return;
    const finish = (target) => {
      clearInterval(timer);
      pendingSwitchTimers.delete(view);
      switchView(target, target === view ? params : undefined, opts);
    };
    const timer = setInterval(() => {
      if (viewRegistry.has(view)) finish(view);
      else if (modulesSettled) finish('overview');
    }, 40);
    pendingSwitchTimers.set(view, timer);
  }

  function switchView(view, params, opts) {
    opts = opts || {};
    if (view === 'admin' && !isAdmin()) view = 'overview';
    const registered = BUILTIN_VIEWS.has(view) || viewRegistry.has(view);
    if (!registered && navHasView(view)) { deferSwitchUntilRegistered(view, params, opts); return true; }
    let target = registered ? view : 'overview';
    if (target !== 'overview' && !moduleAllowed(viewModule(target, target === 'settings' ? ((params && params.section) || state.settingsSection || 'about') : undefined))) {
      target = 'overview';
    }
    const remount = target === state.view && params !== undefined;
    if ((state.view !== target || remount) && !canLeaveCurrentView({ target, params, remount, fromView: state.view, fromHash: !!opts.fromHash })) return false;
    state.view = target;
    if (target === 'settings') state.settingsSection = (params && params.section) || state.settingsSection || 'about';
    deactivateOtherViews(target);
    if (!BUILTIN_VIEWS.has(target)) activateViewInstance(target, params);
    else if (target === 'settings') renderSettingsView();
    closeMobileNav();
    renderAll();
    if (!opts.fromHash) syncHash(true);
    return true;
  }

  // ---------------- hash 路由：#/视图 或 #/视图/分区，刷新与前进后退保持位置 ----------------
  function parseHash() {
    const m = /^#\/([a-z0-9-]+)(?:\/([a-z0-9-]+))?$/.exec(String(location.hash || ''));
    return m ? { view: m[1], section: m[2] || '' } : null;
  }

  function syncHash(push) {
    const target = '#/' + (currentNavKey() || state.view);
    if (location.hash === target) return;
    if (push) history.pushState({ v: target }, '', target);
    else history.replaceState(null, '', target);
  }

  function onHashNavigate() {
    const parsed = parseHash();
    const current = '#/' + (currentNavKey() || state.view);
    if (!parsed || location.hash === current) return;
    const known = BUILTIN_VIEWS.has(parsed.view) || viewRegistry.has(parsed.view);
    const target = known ? parsed.view : 'overview';
    const params = target === 'settings' && parsed.section ? { section: parsed.section } : undefined;
    if (target === state.view && !params) { syncHash(false); return; }
    // 取消离开时把地址拉回到实际停留的位置
    if (!switchView(target, params, { fromHash: true })) history.replaceState(null, '', current);
    else syncHash(false);
  }

  // ---------------- 页头与设置页 ----------------
  // 统一页头：每页只有一个标题。模块通过 host.pageHead() 生成同样结构。
  function pageHead(opts) {
    opts = opts || {};
    const text = el('div', { class: 'page-title-wrap' });
    if (opts.title != null) text.appendChild(el('h1', { class: 'page-title', text: opts.title }));
    if (opts.desc) text.appendChild(el('p', { class: 'page-desc', text: opts.desc }));
    const actions = el('div', { class: 'page-actions' });
    for (const node of [].concat(opts.actions || [])) if (node) actions.appendChild(node);
    return el('div', { class: 'page-head' }, text, actions);
  }

  function renderSettingsView() {
    const section = SETTINGS_META[state.settingsSection] ? state.settingsSection : 'about';
    state.settingsSection = section;
    $('settingsTitle').textContent = SETTINGS_META[section][0];
    $('settingsDesc').textContent = SETTINGS_META[section][1];
    const body = $('settingsBody');
    if (window.dajuSettings && typeof window.dajuSettings.render === 'function') window.dajuSettings.render(section, body);
    else body.replaceChildren(el('p', { class: 'page-desc', text: '设置模块尚未加载。' }));
  }

  function addDocumentAction(def) {
    if (!def || typeof def.id !== 'string' || !def.id.trim() || typeof def.title !== 'string' || typeof def.run !== 'function') {
      throw new Error('单据动作必须包含 id、title、run');
    }
    if (documentActions.has(def.id)) throw new Error('单据动作重复注册：' + def.id);
    documentActions.set(def.id, { id: def.id.trim(), title: def.title.trim(), run: def.run });
    renderDetailDocumentActions();
  }

  function renderDetailDocumentActions() {
    const foot = $('detailModal') ? $('detailModal').querySelector('.modal-foot') : null;
    if (!foot) return;
    for (const def of documentActions.values()) {
      let btn = foot.querySelector('[data-doc-ext-action="' + def.id + '"]');
      if (!btn) {
        btn = el('button', { type: 'button', class: 'btn btn-secondary', dataset: { docExtAction: def.id }, text: def.title });
        foot.insertBefore(btn, foot.firstChild);
      }
      btn.onclick = () => {
        const docId = foot.dataset.docId;
        if (!docId) return;
        try {
          closeModal('detailModal');
          Promise.resolve(def.run(docId)).catch((err) => toast((err && err.message) || String(err), true));
        } catch (err) {
          toast((err && err.message) || String(err), true);
        }
      };
    }
  }

  function openDocument(id) {
    if (id && typeof id === 'object' && id.id) id = id.id;
    return openDetailModal(id);
  }

  const MODULE_SCRIPTS = {
    docs: '/docs/index.js', warehouse: '/warehouse/index.js', brands: '/brands/index.js',
    trade: '/trade/index.js', printing: '/printing/index.js', audit: '/audit/index.js',
    finance: '/finance/index.js', reports: '/reports/index.js',
    oplog: '/oplog/index.js', notify: '/notify/index.js',
  };

  async function loadInstalledModules(moduleNames) {
    // 只加载后端明确声明的受信任模块。首次 /api/state 失败时 moduleNames 为空：
    // 空装载只完成当前初始化，不缓存成最终结果；后续拿到模块列表仍可继续加载。
    for (const name of (moduleNames || [])) {
      if (!Object.hasOwn(MODULE_SCRIPTS, name)) continue;
      const existing = moduleRegistry.get(name);
      if (existing && (existing.loaded || existing.failed)) continue;
      pendingModuleNames.add(name);
    }
    if (modulesPromise) return modulesPromise;
    if (!pendingModuleNames.size && modulesInitialized) return Array.from(moduleRegistry.values());
    modulesSettled = false;
    const task = (async () => {
      let changed = !modulesInitialized;
      try {
        while (pendingModuleNames.size) {
          const batch = Array.from(pendingModuleNames);
          pendingModuleNames.clear();
          for (const name of batch) {
            const existing = moduleRegistry.get(name);
            if (existing && (existing.loaded || existing.failed)) continue;
            const url = MODULE_SCRIPTS[name];
            try {
              const mod = await import(url);
              moduleRegistry.set(name, { name, url, loaded: true, mod });
              changed = true;
            } catch (err) {
              moduleRegistry.set(name, { name, url, loaded: false, failed: true });
              toast(`模块 ${name} 未能加载：${err.message}`, true);
              changed = true;
            }
          }
          for (const entry of moduleRegistry.values()) {
            if (!entry.loaded || entry.registered || entry.registerFailed) continue;
            const nsKey = entry.name === 'printing' ? 'printing' : entry.name;
            const mod = entry.mod?.register ? entry.mod : window[nsKey] || window['Daju' + nsKey.charAt(0).toUpperCase() + nsKey.slice(1)] || window.DajuModules && window.DajuModules[entry.name];
            if (!mod || typeof mod.register !== 'function') {
              entry.registered = true;
              continue;
            }
            try {
              mod.register(host);
              entry.registered = true;
            } catch (err) {
              console.error('模块 register 失败：' + entry.name, err);
              entry.error = '模块注册失败：' + (err.message || String(err));
              entry.registerFailed = true;
            }
            changed = true;
          }
        }
        modulesSettled = true;
        if (changed || !modulesInitialized) {
          modulesInitialized = true;
          buildNav();
          renderAll();
        }
        return Array.from(moduleRegistry.values());
      } finally {
        modulesSettled = true;
      }
    })();
    modulesPromise = task;
    // 必须在赋值之后释放：空装载可能同步完成，在任务内部清空会被随后赋值覆盖成永久缓存。
    const release = () => { if (modulesPromise === task) modulesPromise = null; };
    task.then(release, release);
    return task;
  }

  // 安全宿主接口：仅暴露白名单方法，不暴露内部 state 或 DOM 修改权限
  const host = Object.freeze({
    addView(def) {
      const id = addView(def);
      const rec = viewRegistry.get(id);
      return Object.freeze({ id, title: rec.title });
    },
    addDocumentAction: (def) => addDocumentAction(def),
    openView: (id, params) => switchView(id, params),
    action: (name, args) => moduleAction(name, args),
    getState: () => ({
      user: state.user ? Object.assign({}, state.user) : null,
      products: state.products.slice(),
      documents: state.documents.slice(),
      movements: state.movements.slice(),
      demo: state.demo,
      loaded: state.loaded,
      connected: state.connected,
      modules: Array.isArray(state.modules) ? state.modules.slice() : null,
      view: state.view,
    }),
    refresh: (opts) => refreshState(Object.assign({ force: true, silent: true }, opts || {})),
    uuid: () => uuid(),
    formatMoney: (cents) => formatMoney(cents),
    openDocument: (id) => openDocument(id),
    toast: (message, isError) => toast(message, isError),
    renderTable: (container, config, rows, emptyOpts) => renderTable(container, config, rows, emptyOpts),
    openDocumentModal: (kind, prefill) => openDocModal(kind, prefill),
    openProductModal: (prefill) => openProductModal(prefill),
    openProductForm: (opts) => openProductForm(opts),
    deleteProducts: (skus, opts) => openDeleteProductsModal(skus, opts),
    pageHead: (opts) => pageHead(opts),
    emptyArt: () => emptyIllustration('default'),
    hasView: (id) => BUILTIN_VIEWS.has(id) || viewRegistry.has(id),
  });
  window.dajuHost = host;

  // ---------------- 概览渲染 ----------------
  const hasAmount = doc => !['transfer', 'stocktake'].includes(doc.kind);
  const documentLines = doc => Array.isArray(doc.lines) && doc.lines.length ? doc.lines : [doc];
  const netAmount = (doc, kind) => doc.kind === kind ? doc.total_cents : doc.kind === kind + '_return' ? -doc.total_cents : 0;

  function todayTotals(kind) {
    const today = localDayKey(new Date());
    let total = 0, count = 0, returns = 0;
    for (const d of state.documents) {
      const date = parseIsoDate(d.created_at);
      if (!date || localDayKey(date) !== today) continue;
      total += netAmount(d, kind);
      if (d.kind === kind) count++;
      if (d.kind === kind + '_return') returns++;
    }
    return { total, count, returns };
  }

  function stockValueCents() {
    // 单据倒序，按最近一次采购的交易单价折算到最小单位，最后再舍入。
    const lastBuy = new Map();
    for (const doc of state.documents) {
      if (doc.kind !== 'purchase') continue;
      for (const line of documentLines(doc)) {
        if (!lastBuy.has(line.sku)) lastBuy.set(line.sku, line);
      }
    }
    let sum = 0, priced = 0;
    for (const product of state.products) {
      const line = lastBuy.get(product.sku);
      if (line && product.stock > 0) {
        sum += Math.round(product.stock * line.unit_price_cents / (line.unit_factor || 1));
        priced++;
      }
    }
    return { sum, priced };
  }

  function dayTotals(key) {
    let total = 0, count = 0, returns = 0;
    for (const d of state.documents) {
      const date = parseIsoDate(d.created_at);
      if (!date || localDayKey(date) !== key) continue;
      total += netAmount(d, 'sale');
      if (d.kind === 'sale') count++;
      if (d.kind === 'sale_return') returns++;
    }
    return { total, count, returns };
  }

  function buildMetricCard(opts) {
    const card = el('button', { type: 'button', class: 'metric-card metric-tone-' + (opts.tone || 'neutral') });
    card.addEventListener('click', opts.onClick);
    const top = el('div', { class: 'metric-top' },
      el('span', { class: 'metric-label', text: opts.label }),
      el('span', { class: 'metric-icon' }, svgIcon(opts.icon || 'box', 'icon-18'))
    );
    const val = el('div', { class: 'metric-value', text: opts.value });
    const foot = el('div', { class: 'metric-foot' }, el('span', { class: opts.footClass || '', text: opts.foot }));
    card.append(top, val, foot);
    return card;
  }

  function renderMetrics() {
    const wrap = $('overviewMetrics');
    if (!state.loaded) {
      wrap.replaceChildren(...Array.from({ length: 4 }, () => el('div', { class: 'metric-card skeleton-box', 'aria-hidden': 'true' })));
      return;
    }

    const sale = todayTotals('sale');
    const purchase = todayTotals('purchase');
    const yKey = localDayKey(new Date(Date.now() - 86400000));
    const ySale = dayTotals(yKey);
    const low = getLowStockProducts();
    const stocked = state.products.filter(p => p.stock > 0);
    const stockVal = stockValueCents();

    const openFilteredDocs = (kind) => {
      state.docFilter = kind || 'all';
      state.docQuery = '';
      state.docDateFrom = '';
      state.docDateTo = '';
      if ($('docSearch')) $('docSearch').value = '';
      if ($('docDateFrom')) $('docDateFrom').value = '';
      if ($('docDateTo')) $('docDateTo').value = '';
      if (typeof updateSegmented === 'function') updateSegmented('[data-doc-filter]', state.docFilter);
      switchView('documents');
      renderDocumentsView();
    };

    const cards = [];
    // 1 今日销售额（与昨日对比）
    let saleFoot = '今日 ' + sale.count + ' 笔销售' + (sale.returns ? ' · 退货 ' + sale.returns + ' 笔已冲减' : '');
    let saleFootClass = 'metric-dim';
    if (ySale.total > 0) {
      const pct = ((sale.total - ySale.total) / ySale.total) * 100;
      const up = pct >= 0;
      saleFoot = (up ? '较昨日 +' : '较昨日 ') + pct.toFixed(1) + '%';
      saleFootClass = up ? 'metric-up' : 'metric-down';
    } else if (sale.total > 0) {
      saleFoot = '今日 ' + sale.count + ' 笔 · 昨日无销售';
      saleFootClass = 'metric-up';
    }
    cards.push(buildMetricCard({
      label: '今日销售额', tone: 'sale', icon: 'cart', value: formatMoney(sale.total),
      foot: saleFoot, footClass: saleFootClass, onClick: () => openFilteredDocs('sale'),
    }));

    // 2 今日采购额
    cards.push(buildMetricCard({
      label: '今日采购额', tone: 'green', icon: 'inbox', value: formatMoney(purchase.total),
      foot: '今日 ' + purchase.count + ' 笔入库' + (purchase.returns ? ' · 退货 ' + purchase.returns + ' 笔已冲减' : ''),
      footClass: 'metric-dim', onClick: () => openFilteredDocs('purchase'),
    }));

    // 3 商品档案 / 库存
    cards.push(buildMetricCard({
      label: '商品档案', tone: 'blue', icon: 'box', value: state.products.length.toLocaleString('zh-CN') + ' 种',
      foot: state.products.length
        ? (stocked.length + ' 种有库存' + (stockVal.priced > 0 ? ' · 估值 ' + formatMoney(stockVal.sum) : ''))
        : '点击去建立第一个商品档案',
      footClass: 'metric-dim', onClick: () => switchView('products'),
    }));

    // 4 低库存预警
    cards.push(buildMetricCard({
      label: '低库存预警', tone: low.length ? 'red' : 'neutral', icon: low.length ? 'alert' : 'check',
      value: low.length + ' 项',
      foot: !state.products.length ? '设置预警线后自动提醒' : low.length ? '低于预警线 · 点击补货' : '所有商品库存充足',
      footClass: low.length ? 'metric-down' : 'metric-dim',
      onClick: () => {
        if (low.length) { state.lowOnly = true; $('lowStockOnly').checked = true; }
        switchView('products');
      },
    }));
    wrap.replaceChildren(...cards);
  }

  // 1/2/5 漂亮刻度上限：把原始最大值扩到 1.15 倍后向上取到规整刻度（1, 2, 5 × 10^n）
  // Pick a clean maximum so 4 grid intervals are exact integer yuan: step = 1/2/5 * 10^n yuan, max = 4*step.
  function niceAxisMax(rawCents) {
    const yuan = rawCents / 100;
    if (yuan <= 0) return 10000;
    // Candidates max = 4 × step where step ∈ {1, 2, 5, 10} × 10^n (every tick then a clean integer yuan)
    for (let exp = 0; exp < 12; exp++) {
      const pow = Math.pow(10, exp);
      for (const mult of [1, 2, 5]) {
        const maxYuan = 4 * mult * pow;
        if (maxYuan >= yuan * 1.08) return Math.round(maxYuan * 100);
      }
    }
    return Math.ceil(yuan * 1.1) * 100;
  }

  // 平滑三次贝塞尔曲线，控制点 Y 夹在相邻点范围内，零值处不会出现下探过冲
  function smoothPath(pts) {
    if (!pts.length) return '';
    if (pts.length === 1) return 'M' + pts[0][0].toFixed(1) + ',' + pts[0][1].toFixed(1);
    let d = 'M' + pts[0][0].toFixed(1) + ',' + pts[0][1].toFixed(1);
    const clampY = (cy, a, b) => Math.max(Math.min(a, b), Math.min(Math.max(a, b), cy));
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)], p1 = pts[i], p2 = pts[i + 1], p3 = pts[Math.min(pts.length - 1, i + 2)];
      const c1x = p1[0] + (p2[0] - p0[0]) / 6;
      const c2x = p2[0] - (p3[0] - p1[0]) / 6;
      const c1y = clampY(p1[1] + (p2[1] - p0[1]) / 6, p1[1], p2[1]);
      const c2y = clampY(p2[1] - (p3[1] - p1[1]) / 6, p1[1], p2[1]);
      d += ' C' + c1x.toFixed(1) + ',' + c1y.toFixed(1) + ' ' + c2x.toFixed(1) + ',' + c2y.toFixed(1) + ' ' + p2[0].toFixed(1) + ',' + p2[1].toFixed(1);
    }
    return d;
  }

  function renderTrendChart() {
    const wrap = $('trendChartWrap');
    const tooltip = $('chartTooltip');
    tooltip.hidden = true;
    wrap.replaceChildren();

    const range = Number(state.chartRange) === 30 ? 30 : 7;
    document.querySelectorAll('[data-chart-range]').forEach((btn) => {
      const on = Number(btn.dataset.chartRange) === range;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      btn.onclick = () => {
        if (state.chartRange !== Number(btn.dataset.chartRange)) {
          state.chartRange = Number(btn.dataset.chartRange);
          renderTrendChart();
        }
      };
    });

    const days = [];
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    for (let i = range - 1; i >= 0; i--) {
      const d = new Date(today.getTime() - i * 86400000);
      days.push({
        key: localDayKey(d), label: (d.getMonth() + 1) + '/' + d.getDate(),
        full: (d.getMonth() + 1) + '月' + d.getDate() + '日', isToday: i === 0,
        sale: 0, purchase: 0, saleCount: 0, purchaseCount: 0,
      });
    }
    const dayMap = new Map(days.map((d) => [d.key, d]));
    for (const doc of state.documents) {
      const dt = parseIsoDate(doc.created_at);
      if (!dt) continue;
      const day = dayMap.get(localDayKey(dt));
      if (!day) continue;
      day.purchase += netAmount(doc, 'purchase');
      day.sale += netAmount(doc, 'sale');
      if (doc.kind === 'sale') day.saleCount++;
      if (doc.kind === 'purchase') day.purchaseCount++;
    }

    const totalSale = days.reduce((s, d) => s + d.sale, 0);
    const totalPurchase = days.reduce((s, d) => s + d.purchase, 0);
    $('chartSummary').textContent = range === 7 ? '近 7 天成交净额走势（退货已冲减）' : '近 30 天成交净额走势（退货已冲减）';
    $('kpiSaleValue').textContent = formatMoney(totalSale);
    $('kpiPurchaseValue').textContent = formatMoney(totalPurchase);
    const diffEl = $('kpiDiffValue');
    diffEl.textContent = formatMoney(totalSale - totalPurchase);
    diffEl.className = 'chart-kpi-diff-val ' + (totalSale - totalPurchase > 0 ? 'metric-up' : totalSale - totalPurchase < 0 ? 'metric-down' : 'metric-dim');

    const ns = 'http://www.w3.org/2000/svg';
    // 窄屏用更紧凑的坐标系，让趋势图在 390px 手机上有约 220px 的真实绘图高度
    const narrow = (wrap.clientWidth || window.innerWidth) < 520;
    const W = narrow ? 360 : 720;
    const H = narrow ? 228 : 268;
    const padL = narrow ? 42 : 56, padR = narrow ? 8 : 18, padT = 14, padB = narrow ? 30 : 34;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    svg.setAttribute('class', 'trend-svg');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '近' + range + '天购销趋势图：销售额 ' + formatMoney(totalSale) + '，采购额 ' + formatMoney(totalPurchase));
    const mk = (tag, attrs) => {
      const n = document.createElementNS(ns, tag);
      for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, String(v));
      return n;
    };

    const allZero = days.every((d) => d.sale === 0 && d.purchase === 0);
    const minVal = Math.min(0, ...days.flatMap((d) => [d.sale, d.purchase]));
    const maxCents = allZero ? 10000 : niceAxisMax(Math.max(...days.flatMap((d) => [d.sale, d.purchase]), 0));
    // Allow negative values (returns exceeding sales on a day) without distorting positive days.
    const spanCents = Math.max(10000, maxCents - Math.min(0, minVal));
    const y = (cents) => padT + plotH - ((cents - Math.min(0, minVal)) / spanCents) * plotH;
    const slot = plotW / days.length;
    const xAt = (idx) => padL + slot * (idx + 0.5);

    // 横向网格（4 等分，取整刻度）
    for (let t = 0; t <= 4; t++) {
      const cy = padT + plotH - (t / 4) * plotH;
      const valCents = Math.min(0, minVal) + (spanCents * t) / 4;
      svg.appendChild(mk('line', {
        x1: padL, x2: W - padR, y1: cy, y2: cy,
        stroke: t === 0 ? '#D8D3CA' : '#EFEDE7', 'stroke-width': 1,
      }));
      const lbl = valCents === 0 ? '0' : (Math.abs(valCents) >= 1000000 ? (valCents / 1000000) + '万' : (valCents / 100).toLocaleString('zh-CN', { maximumFractionDigits: 0 }));
      const txt = mk('text', { x: padL - (narrow ? 7 : 10), y: cy + 4, 'text-anchor': 'end', class: 'chart-axis-value' });
      txt.textContent = lbl;
      svg.appendChild(txt);
    }

    // X 轴标签：7 天全显，30 天隔 5 天显一次，避免拥挤
    days.forEach((day, idx) => {
      if (range === 30 && !(idx % 5 === 0 || idx === range - 1)) return;
      const txt = mk('text', { x: xAt(idx), y: H - (narrow ? 8 : 10), 'text-anchor': 'middle', class: 'chart-axis-label' + (day.isToday ? ' is-today' : '') });
      txt.textContent = day.isToday ? '今天' : day.label;
      svg.appendChild(txt);
    });

    if (!allZero) {
      const salePts = days.map((d, i) => [xAt(i), y(d.sale)]);
      const purPts = days.map((d, i) => [xAt(i), y(d.purchase)]);
      svg.appendChild(mk('path', { d: smoothPath(purPts), class: 'chart-line-purchase' }));
      svg.appendChild(mk('path', { d: smoothPath(salePts), class: 'chart-line-sale' }));
    }

    // 悬浮参考线 + 数据点（默认隐藏，悬停哪一列亮哪一列）
    const crossLine = mk('line', { y1: padT, y2: padT + plotH, class: 'chart-crosshair', visibility: 'hidden' });
    const dotSale = mk('circle', { r: 4.5, class: 'chart-focus-dot dot-sale-fill', visibility: 'hidden' });
    const dotPur = mk('circle', { r: 4, class: 'chart-focus-dot dot-purchase-fill', visibility: 'hidden' });
    svg.append(crossLine, dotPur, dotSale);

    days.forEach((day, idx) => {
      const hit = mk('rect', { x: padL + slot * idx, y: padT, width: slot, height: plotH, class: 'chart-hit', tabindex: '0' });
      hit.setAttribute('aria-label', day.full + '：销售额 ' + formatMoney(day.sale) + '，采购额 ' + formatMoney(day.purchase));
      const show = () => {
        const cx = xAt(idx);
        crossLine.setAttribute('x1', cx); crossLine.setAttribute('x2', cx);
        crossLine.setAttribute('visibility', 'visible');
        dotSale.setAttribute('cx', cx); dotSale.setAttribute('cy', y(day.sale)); dotSale.setAttribute('visibility', 'visible');
        dotPur.setAttribute('cx', cx); dotPur.setAttribute('cy', y(day.purchase)); dotPur.setAttribute('visibility', 'visible');

        tooltip.replaceChildren(
          el('div', { class: 'tt-title', text: day.full + (day.isToday ? '（今天）' : '') }),
          el('div', { class: 'tt-row' }, el('span', { class: 'tt-k' }, el('i', { class: 'legend-dot dot-sale' }), '销售额'), el('span', { class: 'tt-v', text: formatMoney(day.sale) })),
          el('div', { class: 'tt-row' }, el('span', { class: 'tt-k' }, el('i', { class: 'legend-dot dot-purchase' }), '采购额'), el('span', { class: 'tt-v', text: formatMoney(day.purchase) })),
          el('div', { class: 'tt-meta', text: '销售 ' + day.saleCount + ' 单 · 采购 ' + day.purchaseCount + ' 单' })
        );
        tooltip.hidden = false;
        const wrapRect = wrap.getBoundingClientRect();
        const relX = (cx / W) * wrapRect.width;
        const ttW = tooltip.offsetWidth || 176;
        let left = relX + 16;
        if (left + ttW > wrapRect.width - 4) left = relX - ttW - 16;
        tooltip.style.left = Math.max(4, left) + 'px';
        tooltip.style.top = '4px';
      };
      const hide = () => {
        tooltip.hidden = true;
        crossLine.setAttribute('visibility', 'hidden');
        dotSale.setAttribute('visibility', 'hidden');
        dotPur.setAttribute('visibility', 'hidden');
      };
      hit.addEventListener('mouseenter', show);
      hit.addEventListener('focus', show);
      hit.addEventListener('mouseleave', hide);
      hit.addEventListener('blur', hide);
      svg.appendChild(hit);
    });

    wrap.appendChild(svg);
    if (allZero) {
      const empty = el('div', { class: 'chart-empty-overlay' },
        el('div', { class: 'chart-empty-title', text: '这段时间还没有购销记录' }),
        el('div', { class: 'chart-empty-desc', text: '开一张采购单或销售单后，这里会自动画出每天的金额走势' })
      );
      wrap.appendChild(empty);
    }
  }

  function renderRestock() {
    const wrap = $('restockList');
    wrap.replaceChildren();
    if (!state.loaded) {
      for (let i = 0; i < 2; i++) wrap.appendChild(el('div', { class: 'skeleton-box', style: 'height:44px;border-radius:8px;margin:6px 0' }));
      return;
    }
    const low = getLowStockProducts().sort((a, b) => (Number(a.stock) - Number(a.low_stock)) - (Number(b.stock) - Number(b.low_stock)));
    $('restockSub').textContent = low.length ? '库存不高于预警线的商品（' + low.length + ' 项）' : '库存不高于预警线的商品';
    if (low.length === 0) {
      const box = el('div', { class: 'restock-ok' },
        el('span', { class: 'restock-ok-icon' }, svgIcon(state.products.length ? 'check' : 'box', 'icon-16')),
        el('div', { class: 'restock-ok-text' },
          el('strong', { text: state.products.length ? '库存充足，暂无补货提醒' : '还没有商品档案' }),
          el('span', { text: state.products.length ? '建档或调整预警线后会自动提醒' : '建档并设置预警线后会在这里提醒' })
        )
      );
      wrap.appendChild(box);
      return;
    }
    low.slice(0, 5).forEach((p) => {
      const btn = el('button', { type: 'button', class: 'btn btn-secondary btn-xs', text: '补货' });
      btn.addEventListener('click', (e) => { e.stopPropagation(); openDocModal('purchase', { sku: p.sku }); });
      const item = el('div', { class: 'restock-item' },
        el('div', { class: 'restock-main' },
          el('div', { class: 'restock-name', text: p.name }),
          el('div', { class: 'restock-meta' },
            el('span', { text: p.sku + ' · 现存 ' }),
            el('span', { class: 'low-num', text: String(p.stock) }),
            el('span', { text: p.unit + ' / 预警 ' + p.low_stock })
          )
        ),
        btn
      );
      wrap.appendChild(item);
    });
    if (low.length > 5) {
      wrap.appendChild(el('p', { class: 'panel-sub restock-more', text: '另有 ' + (low.length - 5) + ' 项，点右上角「全部」查看' }));
    }
  }

  function shortDocId(id) {
    if (!id) return '';
    const s = String(id);
    return s.length <= 20 ? s : s.slice(0, 10) + '…' + s.slice(-4);
  }

  function renderRecentDocs() {
    $('recentDocSub').textContent = '最近 ' + Math.min(state.documents.length, 8) + ' 条 · 共 ' + state.documents.length + ' 张单据';
    const wrap = $('recentDocs');
    wrap.replaceChildren();
    if (!state.loaded) {
      wrap.appendChild(el('div', { class: 'skeleton-box', style: 'height:64px;margin:12px 18px 18px;border-radius:8px' }));
      return;
    }
    if (!state.documents.length) {
      wrap.appendChild(el('div', { class: 'recent-empty' },
        el('span', { text: '还没有单据记录。点右上角「新建」开第一笔采购或销售，也可以让 AI 帮你记。' })
      ));
      return;
    }
    const scroll = el('div', { class: 'table-scroll' });
    const table = el('table', { class: 'data-table recent-table' });
    const thead = el('thead', null, el('tr', null,
      el('th', { text: '单号 / 类型' }),
      el('th', { text: '商品' }),
      el('th', { class: 'num', text: '数量' }),
      el('th', { text: '往来方' }),
      el('th', { class: 'num', text: '金额' }),
      el('th', { class: 'num', text: '时间' })
    ));
    const tbody = el('tbody');
    state.documents.slice(0, 8).forEach((d) => {
      const tagCls = d.kind === 'sale' ? 'tag-sale' : d.kind === 'purchase' ? 'tag-purchase' : (d.kind && d.kind.includes('return') ? 'tag-return' : 'tag-neutral');
      const first = (Array.isArray(d.lines) && d.lines.length) ? d.lines[0] : d;
      const name = (Array.isArray(d.lines) && d.lines.length > 1) ? first.name + ' 等 ' + d.lines.length + ' 项' : (first.name || first.sku || '—');
      const sku = first.sku || d.sku || '';
      const qtyText = d.quantity != null
        ? String(d.quantity) + ' ' + (d.unit || '')
        : (Array.isArray(d.lines) ? d.lines.length + ' 行' : '—');
      const tr = el('tr', { class: 'clickable', tabindex: '0', title: '点击查看单据详情' },
        el('td', null,
          el('div', { class: 'doc-id-cell' },
            el('span', { class: 'tag ' + tagCls, text: docKindLabel(d.kind) }),
            el('span', { class: 'mono doc-id-text', title: d.id || '', text: shortDocId(d.id) })
          )
        ),
        el('td', null,
          el('div', { class: 'cell-main', text: name }),
          sku && sku !== name ? el('div', { class: 'cell-sub mono', text: sku }) : null
        ),
        el('td', { class: 'num', text: qtyText }),
        el('td', { class: 'recent-partner', text: d.partner || '—' }),
        el('td', { class: 'num cell-main', text: hasAmount(d) ? formatMoney(d.total_cents) : '—' }),
        el('td', { class: 'num cell-sub', text: formatTime(d.created_at) })
      );
      tr.addEventListener('click', () => openDetailModal(d.id));
      tr.addEventListener('keydown', (e) => { if (e.target === tr && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); openDetailModal(d.id); } });
      tbody.appendChild(tr);
    });
    table.append(thead, tbody);
    scroll.appendChild(table);
    wrap.appendChild(scroll);
  }

  // 概览右栏：最近 5 条库存流水，点击打开对应单据
  function renderRecentMovements() {
    const wrap = $('recentMoves');
    wrap.replaceChildren();
    if (!state.loaded) {
      for (let i = 0; i < 3; i++) wrap.appendChild(el('div', { class: 'skeleton-box', style: 'height:38px;border-radius:8px;margin:0 18px 6px' }));
      return;
    }
    const list = state.movements.slice().sort((a, b) => parseIsoDate(b.created_at) - parseIsoDate(a.created_at)).slice(0, 5);
    $('movesSub').textContent = list.length ? '最近 ' + list.length + ' 条出入库变动' : '出入库变动会显示在这里';
    if (!list.length) {
      wrap.appendChild(el('div', { class: 'recent-empty', style: 'border-top:0', text: '还没有库存流水。开一张采购入库单后，这里会显示每一笔变动。' }));
      return;
    }
    for (const m of list) {
      const delta = Number(m.delta) || 0;
      wrap.appendChild(el('button', { type: 'button', class: 'move-item', title: '点击查看对应单据', onclick: () => openDetailModal(m.document_id) },
        el('div', { class: 'move-main' },
          el('div', { class: 'move-name', text: m.name || m.sku }),
          el('div', { class: 'move-meta', text: docKindLabel(m.kind) + ' · ' + formatTime(m.created_at) })),
        el('span', { class: 'move-delta ' + (delta >= 0 ? 'pos' : 'neg'), text: (delta > 0 ? '+' : '') + delta + ' ' + (m.unit || '') })));
    }
  }

  // ---------------- 通用表格渲染 ----------------
  function renderTable(container, config, rows, emptyOpts) {
    container.replaceChildren();
    if (!state.loaded) {
      const sk = el('div', { style: 'padding:16px;display:flex;flex-direction:column;gap:10px' });
      for (let i = 0; i < 5; i++) sk.appendChild(el('div', { class: 'skeleton-box', style: 'height:34px;border-radius:6px' }));
      container.appendChild(sk);
      return;
    }
    if (!rows.length) {
      renderEmpty(container, emptyOpts);
      return;
    }

    const scroll = el('div', { class: 'table-scroll' });
    const table = el('table', { class: 'data-table' });
    const thead = el('thead');
    const trh = el('tr');
    config.columns.forEach((col) => {
      trh.appendChild(el('th', { scope: 'col', class: col.num ? 'num' : '', text: col.title }));
    });
    thead.appendChild(trh);
    table.appendChild(thead);

    const tbody = el('tbody');
    rows.forEach((row, idx) => {
      const tr = el('tr');
      if (config.onRowClick) {
        tr.className = 'clickable';
        tr.tabIndex = 0;
        tr.addEventListener('click', () => config.onRowClick(row));
        tr.addEventListener('keydown', (e) => {
          if (e.target === tr && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); config.onRowClick(row); }
        });
      }
      config.columns.forEach((col) => {
        const td = el('td', { class: col.num ? 'num' : (col.wrap ? 'wrap-cell' : '') });
        const content = col.render(row, idx);
        if (content != null) {
          if (Array.isArray(content)) content.forEach((c) => td.appendChild(c));
          else if (typeof content === 'object') td.appendChild(content);
          else td.textContent = String(content);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    scroll.appendChild(table);
    container.appendChild(scroll);
    if (config.footer) container.appendChild(el('div', { class: 'table-footnote', text: config.footer(rows) }));
  }

  function kindTag(kind) {
    const cls = kind === 'purchase' ? 'tag-purchase' : kind === 'sale' ? 'tag-sale' : kind && kind.includes('return') ? 'tag-return' : 'tag-neutral';
    return el('span', { class: 'tag ' + cls, text: docKindLabel(kind) });
  }

  // 单据行内的快捷操作：打印 / 按原单退货（点行本身打开详情）
  function rowDocActions(doc, canPrint, canReturn) {
    const box = el('div', { class: 'row-actions' });
    if (canPrint) {
      box.appendChild(el('button', {
        type: 'button', class: 'icon-btn icon-btn-xs', title: '打印 / 预览', 'aria-label': '打印 ' + doc.id,
        onclick: (e) => {
          e.stopPropagation();
          const params = { documentIds: [doc.id] };
          if (window.DajuPrinting && typeof window.DajuPrinting.openPrint === 'function') window.DajuPrinting.openPrint(params);
          else host.openView('print-center', params);
        },
      }, svgIcon('printer')));
    }
    if (canReturn && ['purchase', 'sale'].includes(doc.kind)) {
      box.appendChild(el('button', {
        type: 'button', class: 'icon-btn icon-btn-xs', title: '按原单退货', 'aria-label': '按原单退货 ' + doc.id,
        onclick: (e) => { e.stopPropagation(); openDocModal(doc.kind + '_return', { original: doc }); },
      }, svgIcon('arrow-left')));
    }
    return box;
  }

  function renderDocTable(container, docs, opts) {
    opts = opts || {};
    const compact = !!opts.compact;
    const canPrint = viewRegistry.has('print-center');
    const canReturn = (state.modules || []).includes('warehouse');
    const note = (d) => (d.note ? el('div', { class: 'cell-sub', title: d.note, text: d.note.length > 16 ? d.note.slice(0, 16) + '…' : d.note }) : null);
    const config = {
      columns: [
        {
          title: '单号',
          render: (d) => el('div', null, el('div', { class: 'cell-main mono', text: d.id }), note(d)),
        },
        { title: '类型', render: (d) => kindTag(d.kind) },
        {
          title: '商品',
          render: (d) => {
            if (Array.isArray(d.lines) && d.lines.length) {
              const first = d.lines[0];
              return el('div', null,
                el('div', { class: 'cell-main', text: d.lines.length > 1 ? first.name + ' 等 ' + d.lines.length + ' 项' : (first.name || first.sku) }),
                el('div', { class: 'cell-sub mono', text: first.sku || '' })
              );
            }
            return el('div', null, el('div', { class: 'cell-main', text: d.name || d.sku }), el('div', { class: 'cell-sub mono', text: d.sku }));
          },
        },
        { title: '数量', num: true, render: (d) => el('span', { class: 'num', text: d.quantity != null ? d.quantity + ' ' + (d.unit || '') : (Array.isArray(d.lines) ? d.lines.length + ' 行' : '—') }) },
        { title: '合计', num: true, render: (d) => el('span', { class: 'cell-main num', text: hasAmount(d) ? formatMoney(d.total_cents) : '—' }) },
        {
          title: '往来方 / 来源',
          render: (d) => el('div', null,
            el('div', { text: d.partner || '—' }),
            el('div', { class: 'cell-sub', text: sourceLabel(d.source) })
          ),
        },
        { title: '时间', render: (d) => el('span', { class: 'num cell-sub', text: formatTime(d.created_at) }) },
      ],
      onRowClick: (d) => openDetailModal(d.id),
      footer: (rows) => opts.compact ? '点击任意单据行查看完整详情与库存变动' : '显示 ' + rows.length + ' 张单据 · 点击行查看详情',
    };
    if (!opts.compact && viewRegistry.has('print-center')) {
      const print = $('printSelected');
      const update = () => {
        print.hidden = false;
        print.disabled = !state.selectedDocs.size;
        print.textContent = `批量打印 (${state.selectedDocs.size})`;
      };
      config.columns.unshift({ title: '选择', render: doc => el('input', {
        type: 'checkbox', 'aria-label': '选择单据 ' + doc.id, checked: state.selectedDocs.has(doc.id),
        onclick: e => e.stopPropagation(), onchange: e => {
          if (e.target.checked) state.selectedDocs.add(doc.id); else state.selectedDocs.delete(doc.id);
          update();
        },
      }) });
      update();
    }
    if (!compact) config.columns.push({ title: '操作', render: (d) => rowDocActions(d, canPrint, canReturn) });
    renderTable(container, config, docs, {
      compact: opts.compact,
      title: opts.filtered ? '没有符合筛选条件的单据' : '还没有出入库单据',
      desc: opts.filtered ? '试试调整上方筛选条件或清空搜索关键词。' : '先采购入库建立库存，再开销售出库单；也可以在 AI 助手里一句话开单（需启用 write 模式）。',
      actionLabel: opts.filtered ? '清除筛选' : '新建采购入库单',
      onAction: opts.filtered
        ? () => {
          state.docFilter = 'all'; state.docQuery = ''; state.docDateFrom = ''; state.docDateTo = '';
          if ($('docSearch')) $('docSearch').value = '';
          if ($('docDateFrom')) $('docDateFrom').value = '';
          if ($('docDateTo')) $('docDateTo').value = '';
          updateSegmented('[data-doc-filter]', 'all'); renderDocumentsView();
        }
        : () => openDocModal('purchase'),
    });
  }

  // ---------------- 商品库存页 ----------------
  function updateSegmented(selector, value) {
    document.querySelectorAll(selector).forEach((btn) => {
      const key = btn.dataset.docFilter || btn.dataset.movFilter || btn.dataset.docKind;
      const active = key === value;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
  }

  function renderProductBatchBar(currentFiltered) {
    const hostBar = document.getElementById('productBatchBar');
    const bar = hostBar || el('div', { id: 'productBatchBar', class: 'product-batch-bar' });
    if (!hostBar) {
      const wrapPanel = document.querySelector('#view-products .panel.flush');
      if (wrapPanel) wrapPanel.parentNode.insertBefore(bar, wrapPanel);
    }
    const list = Array.isArray(currentFiltered) ? currentFiltered : [];
    const allChecked = list.length > 0 && list.every((p) => state.selectedProductSkus.has(p.sku));
    bar.replaceChildren();
    if (!state.selectedProductSkus.size && !list.length) { bar.hidden = true; return; }
    bar.hidden = false;
    bar.append(
      el('label', { class: 'product-batch-check' },
        el('input', {
          type: 'checkbox', checked: allChecked, 'aria-label': '全选当前筛选商品',
          onchange: (e) => {
            if (e.target.checked) for (const p of list) state.selectedProductSkus.add(p.sku);
            else for (const p of list) state.selectedProductSkus.delete(p.sku);
            renderProductsView();
          },
        }),
        el('span', { text: allChecked ? '取消全选' : '全选当前页' })),
      el('span', { class: 'product-batch-count', text: `已选 ${state.selectedProductSkus.size} 个商品` }),
      el('button', {
        type: 'button', class: 'btn btn-secondary btn-sm', text: '清空勾选',
        onclick: () => { state.selectedProductSkus.clear(); renderProductsView(); },
      }),
      el('button', {
        type: 'button', class: 'btn btn-danger btn-sm', text: '删除选中商品',
        onclick: () => openDeleteProductsModal(Array.from(state.selectedProductSkus)),
      }));
  }

  function openDeleteProductsModal(skus, opts) {
    opts = opts || {};
    const listSkus = Array.from(new Set((Array.isArray(skus) ? skus : []).map(String).filter(Boolean)));
    if (!listSkus.length) { toast('请先选择要删除的商品', true); return; }
    const prodsMap = new Map(state.products.map((p) => [p.sku, p]));

    // Check local draft preview warnings (server will also enforce transactional checks)
    const back = el('div', { class: 'modal-backdrop prod-del-backdrop' });
    const msgList = el('div', { class: 'prod-del-list' });
    listSkus.slice(0, 60).forEach((sku) => {
      const p = prodsMap.get(sku);
      const stock = p ? Number(p.stock || 0) : 0;
      msgList.appendChild(el('div', { class: 'prod-del-row' },
        el('div', null,
          el('div', { class: 'prod-del-name', text: p ? p.name : sku }),
          el('div', { class: 'cell-sub mono', text: sku })),
        el('span', {
          class: 'tag ' + (stock !== 0 ? 'tag-low' : 'tag-neutral'),
          text: stock !== 0 ? `库存 ${stock} · 不可直接删` : '库存 0',
        })));
    });
    if (listSkus.length > 60) msgList.appendChild(el('div', { class: 'cell-sub', text: `…共 ${listSkus.length} 个商品` }));

    let busy = false;
    let lastResult = null;

    const footMsg = el('span', { class: 'prod-del-foot-msg', text: '删除后商品资料不再出现在选品列表中，不影响已过账历史单据。' });
    const okBtn = el('button', { type: 'button', class: 'btn btn-primary prod-del-confirm-btn', text: listSkus.length > 1 ? `删除 ${listSkus.length} 个商品` : '确认删除商品' });
    const closeBtn = el('button', { type: 'button', class: 'btn btn-secondary', text: '取消' });

    function cleanup() {
      document.removeEventListener('keydown', onKey, true);
      back.remove();
    }
    closeBtn.onclick = cleanup;
    back.addEventListener('mousedown', (e) => { if (e.target === back) cleanup(); });
    function onKey(e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cleanup(); }
    }
    document.addEventListener('keydown', onKey, true);

    okBtn.onclick = async () => {
      if (busy) return;
      if (lastResult) {
        // After deletion results displayed, button becomes '完成'
        cleanup();
        return;
      }
      busy = true;
      okBtn.disabled = true;
      okBtn.textContent = '正在删除…';
      try {
        const res = await moduleAction('delete_products', { skus: listSkus, request_id: uuid() });
        const d = (res && res.data) || {};
        lastResult = d;
        await refreshState({ force: true, silent: true });
        for (const sku of (d.deleted_skus || [])) state.selectedProductSkus.delete(sku);
        renderAll();

        if ((d.deleted_count || 0) > 0) toast(`已删除 ${d.deleted_count} 个商品`);
        if ((d.deleted_count || 0) === 0 && (d.blocked || []).length === 0) toast('未找到可删除的商品');

        // Rebuild body with detailed outcome
        const headBox = back.querySelector('.prod-del-body-text');
        msgList.replaceChildren();
        if (d.deleted_count) {
          msgList.appendChild(el('div', { class: 'prod-del-ok-banner', text: `成功删除 ${d.deleted_count} 个商品` }));
        }
        for (const b of (d.blocked || [])) {
          msgList.appendChild(el('div', { class: 'prod-del-block-row' },
            el('span', { text: `${b.name || b.sku}（${b.sku}）` }),
            el('span', { class: 'prod-del-reason', text: b.reason || '' })));
        }
        if (!d.deleted_count && !(d.blocked || []).length) {
          msgList.appendChild(el('div', { class: 'cell-sub', text: '所选商品已不存在。' }));
        }
        if (headBox) {
          headBox.textContent = (d.deleted_count && !d.blocked.length)
            ? '商品档案已删除。'
            : (d.blocked.length ? `部分商品因安全规则未删除（保护库存与账务），请查看下方说明：` : '处理结果如下：');
        }
        footMsg.textContent = d.updated_drafts && d.updated_drafts.length
          ? `已同步从 ${d.updated_drafts.length} 份未过账草稿中移除被删商品。`
          : '已刷新的商品库存与选品列表已生效。';
        okBtn.textContent = '完成';
        okBtn.disabled = false;
        closeBtn.textContent = '关闭';
        busy = false;
        if (opts.onDone) {
          try { opts.onDone(d); } catch (_) { /* ignore */ }
        }
      } catch (err) {
        busy = false;
        okBtn.disabled = false;
        okBtn.textContent = '重试删除';
        toast('删除失败：' + ((err && err.message) || String(err)), true);
      }
    };

    const box = el('div', { class: 'modal prod-del-modal', role: 'dialog', 'aria-modal': 'true', 'aria-label': '删除商品' },
      el('div', { class: 'modal-head' },
        el('div', null, el('h2', { text: `删除商品（${listSkus.length} 个）` })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', text: '×', onclick: cleanup })),
      el('div', { class: 'modal-body', style: 'display:flex;flex-direction:column;gap:10px' },
        el('p', { class: 'prod-del-body-text', text: '确认删除以下商品档案吗？系统只会删除库存为 0、且未被正式出入库单据引用过的商品。' }),
        el('div', { class: 'prod-del-rule-hint', text: '有库存或已有入出库流水的商品会被自动保留并说明原因；待过账草稿里的该商品行会自动移除。' }),
        msgList),
      el('div', { class: 'modal-foot', style: 'justify-content:space-between;flex-wrap:wrap' },
        footMsg,
        el('div', { style: 'display:inline-flex;gap:8px' }, closeBtn, okBtn)));
    back.appendChild(box);
    document.body.appendChild(back);
    setTimeout(() => closeBtn.focus(), 0);
  }

  // 商品库存列表的单位切换：按包装换算（trade_units）把基础库存换算成所选单位显示
  function productUnitOptions(p) {
    const cached = (state.productUnits && state.productUnits[p.sku]) || [];
    if (cached.length) return cached.filter((u) => u.active !== false);
    return [{ unit: p.unit || '', unit_factor: 1, is_base: true, active: true, barcode: p.barcode || '' }];
  }
  function productDisplayUnit(p) {
    const options = productUnitOptions(p);
    const base = options.find((u) => u.is_base) || options[0] || { unit: p.unit || '', unit_factor: 1, is_base: true };
    const wanted = state.productUnitSel && state.productUnitSel[p.sku];
    const chosen = options.find((u) => u.unit === wanted) || base;
    return {
      unit: chosen.unit || base.unit || '',
      factor: Math.max(1, Number(chosen.unit_factor) || 1),
      baseUnit: base.unit || p.unit || '',
      options,
      isBase: !!chosen.is_base || chosen.unit === base.unit,
    };
  }
  function formatStockInUnit(baseQty, factor) {
    const n = Number(baseQty) || 0;
    const f = Math.max(1, Number(factor) || 1);
    if (f === 1) return String(n);
    const v = n / f;
    if (Number.isInteger(v)) return String(v);
    return String(Number(v.toFixed(3)));
  }
  function renderUnitCell(p) {
    const info = productDisplayUnit(p);
    if (info.options.length <= 1) {
      return el('span', { class: 'cell-sub unit-single', title: '在「资料 › 包装单位」给该商品添加包装换算（如 1箱=12瓶）后，可在这里切换显示单位并换算库存', text: info.unit || '—' });
    }
    const wrap = el('div', { class: 'unit-slider', role: 'group', 'aria-label': '切换显示单位：' + (p.name || p.sku) });
    for (const u of info.options) {
      const active = u.unit === info.unit;
      wrap.appendChild(el('button', {
        type: 'button', class: 'unit-slider-opt' + (active ? ' is-active' : ''), text: u.unit || '—',
        title: `1 ${u.unit} = ${u.unit_factor} ${info.baseUnit}` + (active ? '（当前显示）' : '（点击切换，库存按倍率换算）'),
        'aria-pressed': active ? 'true' : 'false',
        onclick: (e) => {
          e.stopPropagation();
          state.productUnitSel[p.sku] = u.unit;
          renderProductsView();
        },
      }));
    }
    return wrap;
  }

  function renderProductsView() {
    const q = state.productQuery.trim().toLowerCase();
    const lowAll = getLowStockProducts();
    $('lowStockCount').textContent = String(lowAll.length);
    document.querySelector('.search-clear').hidden = !state.productQuery;

    const brand = $('productBrand').value, category = $('productCategory').value;
    const editable = viewRegistry.has('brands');
    $('importProducts').hidden = !editable;
    const list = state.products.filter((p) => {
      if (state.lowOnly && !(Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock))) return false;
      if (brand && (p.brand || '未归属') !== brand) return false;
      if (category && (p.category || '未分类') !== category) return false;
      return !q || [p.name, p.sku, p.barcode, p.spec, p.brand, p.category, p.subcategory]
        .some(v => String(v || '').toLowerCase().includes(q));
    });
    const pageSize = 60, pages = Math.max(1, Math.ceil(list.length / pageSize));
    state.productPage = Math.min(state.productPage, pages);
    const start = (state.productPage - 1) * pageSize;
    const pageRows = list.slice(start, start + pageSize);
    $('productCountLabel').textContent = `${list.length} / ${state.products.length} 个 SKU`;

    // 按当前页批量加载包装换算单位（trade 模块存在时）；加载完成后重绘一次以显示单位滑轨
    if ((state.modules || []).includes('trade')) {
      const pending = state.productUnitsPending || (state.productUnitsPending = new Set());
      const missing = pageRows.map((p) => p.sku).filter((sku) => !(sku in state.productUnits) && !pending.has(sku));
      if (missing.length) {
        missing.forEach((sku) => pending.add(sku));
        moduleAction('list_product_units_bulk', { skus: missing }).then((res) => {
          const units = (res.data && res.data.units) || {};
          for (const sku of missing) {
            state.productUnits[sku] = Array.isArray(units[sku]) ? units[sku] : [];
            pending.delete(sku);
          }
          if (state.view === 'products') renderProductsView();
          if (currentProductDetailSku && missing.includes(currentProductDetailSku)
            && $('productDetail') && !$('productDetail').hidden) {
            openProductDetail(currentProductDetailSku);
          }
        }).catch(() => {
          for (const sku of missing) { state.productUnits[sku] = []; pending.delete(sku); }
        });
      }
    }

    const config = {
      columns: [
        {
          title: '', render: (p) => {
            const cb = el('input', {
              type: 'checkbox', 'aria-label': '选择商品 ' + p.name,
              checked: state.selectedProductSkus.has(p.sku),
              onclick: (e) => e.stopPropagation(),
              onchange: (e) => {
                if (e.target.checked) state.selectedProductSkus.add(p.sku);
                else state.selectedProductSkus.delete(p.sku);
                renderProductBatchBar();
                renderProductsView();
              },
            });
            return cb;
          },
        },
        { title: '商品 / 编码', render: p => el('div', { class: 'product-title' },
          el('button', { type: 'button', text: p.name, title: '查看商品详情',
            onclick: (e) => { e.stopPropagation(); openProductDetail(p.sku); } }),
          el('div', { class: 'cell-sub mono', text: p.sku })) },
        { title: '品牌 / 品类', render: p => el('div', null,
          el('span', { text: p.brand || '未归属' }),
          el('div', { class: 'cell-sub', text: [p.category, p.subcategory].filter(Boolean).join(' · ') || '未分类' })) },
        { title: '规格 / 条码', render: p => el('div', null, p.spec || '—', el('div', { class: 'cell-sub mono', text: p.barcode || '—' })) },
        { title: '单位', render: (p) => renderUnitCell(p) },
        {
          title: '当前库存',
          num: true,
          render: (p) => {
            const info = productDisplayUnit(p);
            const isLow = Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock);
            const shown = formatStockInUnit(p.stock, info.factor);
            const tip = info.factor > 1
              ? `基础库存 ${p.stock} ${info.baseUnit} · 按 1 ${info.unit} = ${info.factor} ${info.baseUnit} 换算为 ${shown} ${info.unit}`
              : '';
            return el('span', { class: isLow ? 'text-red' : 'cell-main num', text: shown, title: tip || null });
          },
        },
        { title: '预警线', num: true, render: (p) => {
          if (!(Number(p.low_stock) > 0)) return '未设置';
          const info = productDisplayUnit(p);
          return formatStockInUnit(p.low_stock, info.factor) + ' ' + info.unit;
        } },
        {
          title: '状态',
          render: (p) => {
            const isLow = Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock);
            if (isLow) return el('span', { class: 'tag tag-low', text: Number(p.stock) <= 0 ? '缺货 / 需补货' : '低库存' });
            return el('span', { class: 'tag tag-ok', text: '正常' });
          },
        },
        { title: '建档时间', render: (p) => el('span', { class: 'cell-sub num', text: formatTime(p.created_at) }) },
        {
          title: '操作',
          render: (p) => {
            const info = productDisplayUnit(p);
            const inBtn = el('button', {
              type: 'button', class: 'btn btn-secondary btn-sm', text: '入库',
              onclick: (e) => { e.stopPropagation(); openDocModal('purchase', { sku: p.sku, unit: info.unit }); },
            });
            const outBtn = el('button', {
              type: 'button', class: 'btn btn-ghost btn-sm', text: '出库',
              onclick: (e) => { e.stopPropagation(); openDocModal('sale', { sku: p.sku, unit: info.unit }); },
            });
            const delBtn = el('button', {
              type: 'button', class: 'btn btn-ghost btn-sm prod-del-btn btn-text-danger', text: '删除', title: '删除该商品档案',
              onclick: (e) => { e.stopPropagation(); openDeleteProductsModal([p.sku]); },
            });
            const box = el('div', { style: 'display:inline-flex;gap:4px;flex-wrap:nowrap' }, inBtn, outBtn, delBtn);
            return box;
          },
        },
      ],
      onRowClick: (p) => openProductDetail(p.sku),
      footer: rows => `显示第 ${start + 1}–${start + rows.length} 条 · 点击商品查看详情与库存分布`,
    };
    const filtered = Boolean(q || brand || category || state.lowOnly);
    renderProductBatchBar(list);
    renderTable($('productsTableWrap'), config, pageRows, {
      title: filtered ? '没有找到匹配的商品' : '还没有商品档案',
      desc: filtered ? '换个商品名称或编码试试，或清空筛选条件。' : '建立第一个商品档案后，就可以做采购入库、销售出库和库存管理了。',
      actionLabel: filtered ? '清空搜索与筛选' : '新建商品档案',
      onAction: filtered
        ? () => { state.productQuery = ''; state.lowOnly = false; $('productSearch').value = ''; $('productBrand').value = ''; $('productCategory').value = ''; $('lowStockOnly').checked = false; renderProductsView(); }
        : () => openProductModal(),
    });
    if (pages > 1) {
      const changePage = delta => {
        state.productPage += delta;
        renderProductsView();
        $('view-products').scrollIntoView({ block: 'start' });
      };
      $('productsTableWrap').append(el('div', { class: 'product-pages' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '上一页', disabled: state.productPage <= 1, onclick: () => changePage(-1) }),
        el('span', { class: 'muted-count', text: `第 ${state.productPage} / ${pages} 页` }),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '下一页', disabled: state.productPage >= pages, onclick: () => changePage(1) })));
    }
  }

  // ---------------- 商品详情抽屉 ----------------
  // 档案 + 参考价 + 分仓分位库存 + 最近流水；不再跳到另一个页面
  const PRODUCT_PRICE_FIELDS = [
    ['sale_price_cents', '销售一价'], ['sale_price2_cents', '销售二价'], ['min_sale_price_cents', '最低售价'], ['purchase_price_cents', '参考进价'],
  ];
  let warehousesListCache = null;           // [{ id, code, name }]，仓库模块存在时懒加载
  const locationLabelCache = new Map();      // warehouseId -> Map(locationId -> "编码 · 名称")
  let productDetailSeq = 0;
  let currentProductDetailSku = null;

  // 详情抽屉里切换显示单位（与库存列表共用 state.productUnitSel）
  function renderDetailUnitSlider(p, unitInfo) {
    if (unitInfo.options.length <= 1) return null;
    const wrap = el('div', { class: 'unit-slider unit-slider-detail', role: 'group', 'aria-label': '切换显示单位：' + (p.name || p.sku) });
    for (const u of unitInfo.options) {
      const active = u.unit === unitInfo.unit;
      wrap.appendChild(el('button', {
        type: 'button', class: 'unit-slider-opt' + (active ? ' is-active' : ''), text: u.unit || '—',
        title: `1 ${u.unit} = ${u.unit_factor} ${unitInfo.baseUnit}` + (active ? '（当前显示）' : '（点击切换，库存与参考价同步换算）'),
        'aria-pressed': active ? 'true' : 'false',
        onclick: (e) => {
          e.stopPropagation();
          state.productUnitSel[p.sku] = u.unit;
          if (state.view === 'products') renderProductsView();
          openProductDetail(p.sku);
        },
      }));
    }
    return wrap;
  }

  async function ensureWarehousesList() {
    if (warehousesListCache) return warehousesListCache;
    if (!(state.modules || []).includes('warehouse')) return (warehousesListCache = []);
    try {
      const res = await moduleAction('list_warehouses', { active: true });
      warehousesListCache = (res.data && res.data.items) || [];
    } catch (err) { warehousesListCache = []; }
    return warehousesListCache;
  }

  async function locationLabelsOf(whId) {
    if (locationLabelCache.has(whId)) return locationLabelCache.get(whId);
    const map = new Map();
    try {
      const res = await moduleAction('list_locations', { warehouse_id: whId });
      for (const l of res.data.items || []) map.set(l.id, [l.code, l.name && l.name !== l.code ? l.name : ''].filter(Boolean).join(' · '));
    } catch (err) { /* 读取失败时只显示编号 */ }
    locationLabelCache.set(whId, map);
    return map;
  }

  function productImageUrl(p) {
    return '/api/product-image?sku=' + encodeURIComponent(p.sku) + '&v=' + encodeURIComponent(p.image_updated_at || '');
  }

  function compressProductImageFile(file) {
    return new Promise((resolve, reject) => {
      if (!file) { reject(new Error('请选择图片')); return; }
      if (!String(file.type || '').startsWith('image/')) { reject(new Error('仅支持图片文件（JPG / PNG / WebP）')); return; }
      if (file.size > 15 * 1024 * 1024) { reject(new Error('图片超过 15 MB，请压缩后再试')); return; }
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        try {
          let w = img.naturalWidth || img.width;
          let h = img.naturalHeight || img.height;
          if (!w || !h) { URL.revokeObjectURL(url); reject(new Error('无法读取图片尺寸')); return; }
          const maxSide = 1000;
          if (w > maxSide || h > maxSide) {
            const s = maxSide / Math.max(w, h);
            w = Math.max(1, Math.round(w * s));
            h = Math.max(1, Math.round(h * s));
          }
          const canvas = document.createElement('canvas');
          canvas.width = w; canvas.height = h;
          const ctx = canvas.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          URL.revokeObjectURL(url);
          const dataUrl = canvas.toDataURL('image/jpeg', 0.85);
          resolve({ mime: 'image/jpeg', base64: dataUrl.split(',')[1] });
        } catch (err) {
          URL.revokeObjectURL(url);
          reject(new Error('图片处理失败：' + ((err && err.message) || err)));
        }
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败，请更换图片（支持 JPG / PNG / WebP）')); };
      img.src = url;
    });
  }

  function openProductImageLightbox(p) {
    if (!p || !p.image_file) return;
    const overlay = el('div', { class: 'prod-image-lightbox', role: 'dialog', 'aria-modal': 'true', 'aria-label': (p.name || p.sku) + ' 商品图片' });
    const img = el('img', { src: productImageUrl(p), alt: p.name || p.sku });
    img.addEventListener('error', () => { img.replaceWith(el('div', { class: 'prod-image-lightbox-empty', text: '图片加载失败' })); });
    const close = () => { document.removeEventListener('keydown', onKey, true); overlay.remove(); };
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); } };
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });
    overlay.appendChild(img);
    overlay.appendChild(el('div', { class: 'prod-image-lightbox-caption', text: (p.name || p.sku) + (p.spec ? ' · ' + p.spec : '') }));
    overlay.appendChild(el('button', { type: 'button', class: 'prod-image-lightbox-close', 'aria-label': '关闭图片预览', text: '×', onclick: close }));
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
  }

  function renderProductImageSection(container, p, editable) {
    container.replaceChildren();
    const hasImage = !!(p.image_file && p.image_updated_at);
    const panel = el('div', { class: 'prod-image-panel' });
    panel.appendChild(el('div', { class: 'prod-image-panel-title', text: '商品图片' }));
    const thumb = el('div', {
      class: 'prod-image-thumb' + (hasImage ? ' has-image' : ''),
      title: hasImage ? '点击放大查看' : '',
    });
    if (hasImage) {
      const img = el('img', { alt: p.name || p.sku, src: productImageUrl(p) });
      img.addEventListener('error', () => { img.replaceWith(el('div', { class: 'prod-image-empty', text: '图片加载失败' })); });
      thumb.appendChild(img);
      thumb.setAttribute('role', 'button');
      thumb.tabIndex = 0;
      thumb.setAttribute('aria-label', '放大查看商品图片');
      thumb.addEventListener('click', () => openProductImageLightbox(p));
      thumb.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openProductImageLightbox(p); }
      });
    } else {
      thumb.appendChild(el('div', { class: 'prod-image-empty', text: '暂无图片' }));
    }
    panel.appendChild(thumb);
    const actions = el('div', { class: 'prod-image-actions' });
    if (editable) {
      const fileInput = el('input', { type: 'file', accept: 'image/*', style: 'display:none' });
      fileInput.addEventListener('change', async (e) => {
        const file = e.target.files && e.target.files[0];
        e.target.value = '';
        if (!file) return;
        try {
          toast('正在处理并上传图片…');
          const img = await compressProductImageFile(file);
          await fetchJson('/api/product-image', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, timeout: 30000,
            body: JSON.stringify({ sku: p.sku, image_base64: img.base64, mime_type: img.mime }),
          });
          toast('商品图片已更新');
          await refreshState({ force: true, silent: true });
          if ($('productDetail') && !$('productDetail').hidden) openProductDetail(p.sku);
        } catch (err) {
          toast('上传失败：' + ((err && err.message) || err), true);
        }
      });
      actions.appendChild(fileInput);
      actions.appendChild(el('button', {
        type: 'button', class: 'btn btn-secondary btn-sm', text: hasImage ? '更换' : '上传图片',
        onclick: () => fileInput.click(),
      }));
      if (hasImage) {
        actions.appendChild(el('button', {
          type: 'button', class: 'btn btn-ghost btn-sm', text: '移除',
          onclick: async () => {
            if (!window.confirm('确定移除该商品的图片吗？')) return;
            try {
              await fetchJson('/api/product-image', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ sku: p.sku, remove: true }),
              });
              toast('已移除商品图片');
              await refreshState({ force: true, silent: true });
              if ($('productDetail') && !$('productDetail').hidden) openProductDetail(p.sku);
            } catch (err) { toast('移除失败：' + ((err && err.message) || err), true); }
          },
        }));
      }
    }
    if (actions.childNodes.length) panel.appendChild(actions);
    if (hasImage) panel.appendChild(el('div', { class: 'prod-image-zoom-hint', text: '点击图片放大' }));
    container.appendChild(panel);
  }

  function openProductDetail(sku) {
    const p = state.products.find((x) => x.sku === sku);
    if (!p) { toast('找不到商品：' + sku, true); return; }
    const seq = ++productDetailSeq;
    currentProductDetailSku = p.sku;
    const editable = viewRegistry.has('brands') && moduleAllowed('catalog');
    const fact = (label, value) => el('div', null, el('dt', { text: label }), el('dd', { text: value }));
    const isLow = Number(p.low_stock) > 0 && Number(p.stock) <= Number(p.low_stock);
    const unitInfo = productDisplayUnit(p);
    const unitLabel = unitInfo.unit || p.unit || '';
    const shownStock = formatStockInUnit(p.stock, unitInfo.factor);
    const shownLow = formatStockInUnit(p.low_stock, unitInfo.factor);

    // 若包装单位尚未缓存（例如从列表加载前就点了详情），补拉一次后刷新详情
    if ((state.modules || []).includes('trade') && !(p.sku in (state.productUnits || {}))) {
      const pending = state.productUnitsPending || (state.productUnitsPending = new Set());
      if (!pending.has(p.sku)) {
        pending.add(p.sku);
        moduleAction('list_product_units_bulk', { skus: [p.sku] }).then((res) => {
          const units = (res.data && res.data.units) || {};
          state.productUnits[p.sku] = Array.isArray(units[p.sku]) ? units[p.sku] : [];
          pending.delete(p.sku);
          if (seq === productDetailSeq && currentProductDetailSku === p.sku
            && $('productDetail') && !$('productDetail').hidden) openProductDetail(p.sku);
        }).catch(() => {
          state.productUnits[p.sku] = [];
          pending.delete(p.sku);
        });
      }
    }

    $('productDetailTitle').textContent = p.name;
    $('productDetailSub').textContent = [p.sku, p.brand, [p.category, p.subcategory].filter(Boolean).join(' · ')].filter(Boolean).join(' · ');
    const body = $('productDetailBody');
    const unitHint = unitInfo.factor > 1
      ? `基础库存 ${p.stock} ${unitInfo.baseUnit}`
      : (unitInfo.options.length > 1 ? '可切换库存与参考价显示单位' : null);
    const summaryBox = el('div', { class: 'detail-amount-box' },
      el('div', { class: 'detail-amount-main' },
        el('strong', {
          text: `${shownStock} ${unitLabel}`.trim(),
          title: unitInfo.factor > 1 ? `按 1 ${unitInfo.unit} = ${unitInfo.factor} ${unitInfo.baseUnit} 换算` : '当前库存',
        }),
        el('div', { class: 'detail-amount-sub', text: isLow
          ? `低于预警线 ${shownLow} ${unitLabel}，需要补货`
          : Number(p.low_stock) > 0 ? `预警线 ${shownLow} ${unitLabel}` : '未设预警线' }),
        renderDetailUnitSlider(p, unitInfo),
        unitHint ? el('div', { class: 'detail-unit-hint', text: unitHint }) : null),
      el('dl', { class: 'detail-kv' },
        fact('品牌', p.brand || '未归属'),
        fact('品类', [p.category, p.subcategory].filter(Boolean).join(' · ') || '未分类'),
        fact('规格', p.spec || '—'),
        fact('条码', p.barcode || '—'),
        fact('建档时间', formatTime(p.created_at)),
        p.updated_at ? fact('最近更新', formatTime(p.updated_at)) : null));
    // 顶部两块并排：左库存/档案摘要，右紧凑商品图片（点击图片放大）
    const imageSec = el('div', { class: 'prod-image-section' });
    renderProductImageSection(imageSec, p, editable);
    body.replaceChildren(el('div', { class: 'prod-detail-top' }, summaryBox, imageSec));

    if (PRODUCT_PRICE_FIELDS.some(([key]) => p[key] != null) || editable) {
      body.append(el('h3', { class: 'section-title', text: '参考价', title: editable ? '点击价格数字即可修改，修改后点下方「保存价格」生效' : '' }));
      const strip = el('div', { class: 'stat-strip' + (editable ? ' stat-strip-editable' : '') });
      const priceInputs = {};
      const centsToYuanText = (c) => (c == null ? '' : (Number(c) / 100).toFixed(2));
      const priceFactor = unitInfo.factor;
      const priceUnit = unitLabel;
      const toUnitCents = (baseCents) => (baseCents == null ? null : Math.round(Number(baseCents) * priceFactor));
      let saveBar = null;
      let savePriceBtn = null;
      const markDirty = () => {
        if (!strip.classList.contains('is-dirty')) {
          strip.classList.add('is-dirty');
          if (saveBar) saveBar.hidden = false;
        }
      };
      for (const [key, label] of PRODUCT_PRICE_FIELDS) {
        const stat = el('div', { class: 'stat' });
        stat.appendChild(el('div', { class: 'stat-label', text: label }));
        if (editable) {
          const inp = el('input', {
            class: 'stat-price-input', type: 'text', inputmode: 'decimal',
            value: centsToYuanText(toUnitCents(p[key])), placeholder: '—', 'aria-label': label,
            title: priceFactor > 1
              ? `当前按 ${priceUnit} 显示，保存时自动折算为每 ${unitInfo.baseUnit} 参考价`
              : '修改后点下方「保存价格」生效',
          });
          priceInputs[key] = inp;
          inp.addEventListener('input', markDirty);
          inp.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') { ev.preventDefault(); if (savePriceBtn) savePriceBtn.click(); }
            else if (ev.key === 'Escape') { ev.preventDefault(); inp.value = centsToYuanText(toUnitCents(p[key])); inp.blur(); }
          });
          stat.appendChild(el('div', { class: 'stat-value stat-value-edit' },
            el('span', { class: 'stat-currency', text: '¥' }), inp));
        } else {
          const shown = toUnitCents(p[key]);
          stat.appendChild(el('div', { class: 'stat-value', text: shown != null ? formatMoney(shown) : '—' }));
        }
        stat.appendChild(el('div', { class: 'stat-sub', text: priceUnit ? '每 ' + priceUnit : '' }));
        strip.appendChild(stat);
      }
      body.append(strip);
      if (priceFactor > 1) {
        body.append(el('p', {
          class: 'field-hint',
          text: `参考价按 1 ${priceUnit} = ${priceFactor} ${unitInfo.baseUnit} 换算为每 ${priceUnit} 显示` + (editable ? `，修改后按每 ${unitInfo.baseUnit} 折算保存。` : '。'),
        }));
      }
      if (editable) {
        savePriceBtn = el('button', { type: 'button', class: 'btn btn-primary btn-sm', text: '保存价格' });
        const resetPriceBtn = el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '还原' });
        resetPriceBtn.addEventListener('click', () => {
          for (const [key] of PRODUCT_PRICE_FIELDS) priceInputs[key].value = centsToYuanText(toUnitCents(p[key]));
          strip.classList.remove('is-dirty');
          saveBar.hidden = true;
        });
        savePriceBtn.addEventListener('click', async () => {
          if (savePriceBtn.disabled) return;
          const payload = { sku: p.sku, expected_revision: p.catalog_revision, request_id: uuid() };
          let changed = 0;
          for (const [key, label] of PRODUCT_PRICE_FIELDS) {
            const raw = String(priceInputs[key].value || '').trim();
            let cents = null;
            if (raw) {
              if (!/^\d+(\.\d{1,2})?$/.test(raw)) {
                toast(label + '格式不正确，请输入金额，最多两位小数（例如 12.50）', true);
                priceInputs[key].focus();
                return;
              }
              const parts = raw.split('.');
              let unitCents = Number(parts[0]) * 100 + Number(((parts[1] || '') + '00').slice(0, 2));
              if (!Number.isSafeInteger(unitCents) || unitCents > 1_000_000_000 * priceFactor) {
                toast(label + '金额超出可处理范围', true);
                priceInputs[key].focus();
                return;
              }
              // 包装单位下输入的是每包装价格，折算回基础单位保存
              cents = priceFactor > 1 ? Math.round(unitCents / priceFactor) : unitCents;
              if (priceFactor > 1 && unitCents > 0 && cents === 0) {
                toast(`${label}按每 ${priceUnit} 输入过小，折算为每 ${unitInfo.baseUnit} 后不足 ¥0.01`, true);
                priceInputs[key].focus();
                return;
              }
              if (!Number.isSafeInteger(cents) || cents > 1_000_000_000) {
                toast(label + '金额超出可处理范围', true);
                priceInputs[key].focus();
                return;
              }
            }
            const old = p[key] == null ? null : Number(p[key]);
            if (cents !== old) { payload[key] = cents; changed += 1; }
          }
          if (!changed) { toast('没有需要保存的价格修改'); return; }
          savePriceBtn.disabled = true;
          savePriceBtn.textContent = '保存中…';
          try {
            await host.action('save_catalog_product', payload);
            toast(priceFactor > 1 ? `参考价已保存（已折算为每 ${unitInfo.baseUnit} 价格）` : '参考价已保存');
            await refreshState({ force: true, silent: true });
            if ($('productDetail') && !$('productDetail').hidden) openProductDetail(p.sku);
          } catch (err) {
            savePriceBtn.disabled = false;
            savePriceBtn.textContent = '保存价格';
            toast((err && err.message) || String(err), true);
            if (err && /REVISION|CONFLICT/.test(String(err.code || ''))) {
              await refreshState({ force: true, silent: true });
              if ($('productDetail') && !$('productDetail').hidden) openProductDetail(p.sku);
            }
          }
        });
        saveBar = el('div', { class: 'prod-price-savebar', hidden: true },
          el('span', { class: 'field-hint', text: '价格已修改，保存后立即生效；留空表示不设置' }),
          resetPriceBtn, savePriceBtn);
        body.append(saveBar);
      }
    }

    // 分仓分位库存：仓库模块提供 get_location_stock；没有模块时只显示总库存
    body.append(el('h3', { class: 'section-title', text: '分仓分位库存' }));
    const stockWrap = el('div');
    body.append(stockWrap);
    stockWrap.appendChild(el('p', { class: 'field-hint', text: '读取中…' }));
    (async () => {
      if (!(state.modules || []).includes('warehouse')) {
        stockWrap.replaceChildren(el('p', { class: 'field-hint', text: '未安装仓库模块，仅显示总库存。' }));
        return;
      }
      try {
        const [whs, res] = await Promise.all([ensureWarehousesList(), moduleAction('get_location_stock', { sku, limit: 200 })]);
        if (seq !== productDetailSeq) return; // 用户已切到别的商品
        const items = (res.data && res.data.items) || [];
        if (!items.length) {
          stockWrap.replaceChildren(el('div', { class: 'empty-state compact' },
            el('p', { class: 'empty-title', text: '没有分位库存记录' }),
            el('p', { class: 'empty-desc', text: '总库存 ' + formatStockInUnit(p.stock, unitInfo.factor) + ' ' + unitLabel + '。通过仓库库位办理出入库后，这里会按库位列出。' })));
          return;
        }
        const whName = new Map(whs.map((w) => [w.id, w.name || w.code || w.id]));
        const labelMaps = new Map();
        for (const it of items) {
          if (!labelMaps.has(it.warehouse_id)) labelMaps.set(it.warehouse_id, await locationLabelsOf(it.warehouse_id));
        }
        if (seq !== productDetailSeq) return;
        const rows = items.map((it) => ({
          warehouse: whName.get(it.warehouse_id) || it.warehouse_id || '默认仓库',
          location: labelMaps.get(it.warehouse_id)?.get(it.location_id) || it.location_id || '默认库位',
          qty: formatStockInUnit(it.qty_base, unitInfo.factor), unit: unitLabel,
          baseQty: it.qty_base, baseUnit: it.base_unit || p.unit,
        }));
        renderTable(stockWrap, {
          columns: [
            { title: '仓库', render: r => el('span', { class: 'cell-main', text: r.warehouse }) },
            { title: '库位', render: r => r.location },
            { title: '数量', num: true, render: r => el('span', {
              class: 'num', text: `${r.qty} ${r.unit}`,
              title: unitInfo.factor > 1 ? `换算自 ${r.baseQty} ${r.baseUnit}` : '',
            }) },
          ],
        }, rows);
      } catch (err) {
        if (seq === productDetailSeq) stockWrap.replaceChildren(el('p', { class: 'field-hint', text: '分位库存读取失败：' + err.message }));
      }
    })();

    // 最近流水：按发生时间倒序取最新 8 条（state.movements 为时间正序）
    const recent = state.movements
      .filter((m) => m.sku === sku)
      .slice()
      .sort((a, b) => (parseIsoDate(b.created_at) || 0) - (parseIsoDate(a.created_at) || 0))
      .slice(0, 8);
    body.append(el('h3', {
      class: 'section-title',
      text: '最近流水' + (unitInfo.factor > 1 ? `（流水按基础单位 ${unitInfo.baseUnit} 记录）` : ''),
    }));
    const movWrap = el('div');
    body.append(movWrap);
    renderTable(movWrap, {
      columns: [
        { title: '时间', render: m => el('span', { class: 'cell-sub', text: formatTime(m.created_at, true) }) },
        { title: '类型', render: m => kindTag(m.kind) },
        { title: '变动', num: true, render: m => el('span', { class: Number(m.delta) >= 0 ? 'delta-pos' : 'delta-neg', text: (Number(m.delta) > 0 ? '+' : '') + m.delta + ' ' + (m.unit || '') }) },
        { title: '结存', num: true, render: m => `${m.location_before ?? m.stock_before} → ${m.location_after ?? m.stock_after}` },
      ],
      onRowClick: m => { if (m.document_id) { closeModal('productDetail'); openDetailModal(m.document_id); } },
    }, recent, {
      compact: true,
      title: '暂无流水',
      desc: '发生出入库后，这里会显示最近的库存变动。',
    });

    const foot = $('productDetailFoot');
    foot.replaceChildren(
      el('button', { type: 'button', class: 'btn btn-secondary', text: '采购入库', title: `按当前显示单位「${unitLabel}」开单`, onclick: () => { closeModal('productDetail'); openDocModal('purchase', { sku, unit: unitLabel }); } }),
      el('button', { type: 'button', class: 'btn btn-secondary', text: '销售出库', title: `按当前显示单位「${unitLabel}」开单`, onclick: () => { closeModal('productDetail'); openDocModal('sale', { sku, unit: unitLabel }); } }),
      el('button', { type: 'button', class: 'btn btn-secondary', text: '条码/二维码标签', title: '打印商品条码与二维码标签，App 扫码或扫码枪均可查价', onclick: () => openProductQrLabel(p) }),
      editable ? el('button', { type: 'button', class: 'btn btn-primary', text: '编辑资料', onclick: () => { closeModal('productDetail'); openProductForm({ sku }); } }) : null);
    if (editable) {
      const footEl = $('productDetail') ? $('productDetail').querySelector('.modal-foot') : null;
      if (footEl && !footEl.querySelector('.prod-del-detail-btn')) {
        footEl.insertBefore(el('button', {
          type: 'button', class: 'btn btn-secondary prod-del-detail-btn btn-outline-danger', text: '删除商品', style: 'margin-right:auto',
          onclick: () => { closeModal('productDetail'); openDeleteProductsModal([sku]); },
        }), footEl.firstChild);
      }
    }
    openModal('productDetail');
  }

  // 商品条码/二维码标签：二维码固定为商品编码 SKU；按包装单位选择条码打印 Code128（箱码/瓶码可不同）
  let barcodeLibPromise = null;
  function ensureBarcodeLib() {
    if (window.DajuPrintBarcode) return Promise.resolve(window.DajuPrintBarcode);
    if (!barcodeLibPromise) {
      barcodeLibPromise = new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = '/printing/barcode.js';
        s.onload = () => (window.DajuPrintBarcode ? resolve(window.DajuPrintBarcode) : reject(new Error('二维码组件不可用')));
        s.onerror = () => reject(new Error('二维码组件加载失败'));
        document.head.appendChild(s);
      }).catch((err) => { barcodeLibPromise = null; throw err; });
    }
    return barcodeLibPromise;
  }

  function escapeHtmlText(text) {
    return String(text == null ? '' : text).replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  }

  async function openProductQrLabel(p) {
    if (!p || !p.sku) return;
    let lib;
    try { lib = await ensureBarcodeLib(); } catch (err) { toast(err.message || String(err), true); return; }
    const sku = String(p.sku);
    const labelName = String(p.name || sku);
    const labelSpec = [p.spec, p.brand].filter(Boolean).join(' · ');
    const baseUnit = String(p.unit || '');
    // 读取包装单位及其条码：每个包装可以有自己的条码（箱码、瓶码等）
    let unitItems = [];
    try {
      const res = await host.action('list_product_units', { sku });
      unitItems = (res && res.data && Array.isArray(res.data.items)) ? res.data.items : [];
    } catch (_) { unitItems = []; }
    const units = [];
    for (const it of unitItems) {
      if (it.active === false) continue;
      let barcode = String(it.barcode || '').trim();
      if (it.is_base && !barcode) barcode = String(p.barcode || '').trim();
      units.push({ unit: String(it.unit || baseUnit), factor: Number(it.unit_factor || 1) || 1, barcode, isBase: !!it.is_base, saleDefault: !!it.sale_default });
    }
    if (!units.length) units.push({ unit: baseUnit, factor: 1, barcode: String(p.barcode || '').trim(), isBase: true, saleDefault: false });
    const preferredUnit = state.productUnitSel && state.productUnitSel[sku];
    let selected = preferredUnit ? units.findIndex((u) => u.unit === preferredUnit) : -1;
    if (selected < 0) selected = units.findIndex((u) => u.saleDefault && u.barcode);
    if (selected < 0) selected = units.findIndex((u) => u.isBase && u.barcode);
    if (selected < 0) selected = units.findIndex((u) => !!u.barcode);
    if (selected < 0) selected = 0;

    let current = { qrSvg: '', barSvg: '', barcode: '', unit: units[selected] };
    const previewHost = el('div', {});
    const renderPreview = () => {
      const u = units[selected] || units[0];
      const barcode = String(u.barcode || '').trim();
      previewHost.replaceChildren();
      const qrWrap = el('div', { class: 'prod-qr-canvas', style: { width: '170px', height: '170px', margin: '0 auto 4px' } });
      try { lib.drawQr(qrWrap, sku); } catch (err) { toast('生成二维码失败：' + (err.message || err), true); return; }
      const qrSvgEl = qrWrap.querySelector('svg');
      const qrSvg = qrSvgEl ? new XMLSerializer().serializeToString(qrSvgEl) : '';
      let barWrap = null;
      let barSvg = '';
      if (barcode && typeof lib.drawCode128 === 'function') {
        try {
          barWrap = el('div', { class: 'prod-bar-canvas', style: { width: '230px', height: '50px', margin: '4px auto 6px' } });
          lib.drawCode128(barWrap, barcode, { show_text: false });
          const bs = barWrap.querySelector('svg');
          barSvg = bs ? new XMLSerializer().serializeToString(bs) : '';
          if (barSvg) barWrap.appendChild(el('div', { style: { textAlign: 'center', fontSize: '12px', fontFamily: 'monospace', letterSpacing: '1px', marginTop: '1px' }, text: barcode }));
          else barWrap = null;
        } catch (_) { barWrap = null; barSvg = ''; }
      }
      current = { qrSvg, barSvg, barcode, unit: u };
      previewHost.appendChild(el('div', { style: { border: '1px dashed #c9c4b8', borderRadius: '8px', padding: '12px', maxWidth: '280px', margin: '0 auto', background: '#fff' } },
        qrWrap,
        barWrap,
        el('div', { style: { fontWeight: '700', fontSize: '15px', lineHeight: '1.3' }, text: labelName }),
        labelSpec ? el('div', { style: { fontSize: '12px', color: '#666', marginTop: '4px' }, text: labelSpec }) : null,
        el('div', { style: { fontSize: '12px', color: '#666', marginTop: '4px' }, text: '单位：' + u.unit + (u.factor > 1 ? `（1 ${u.unit} = ${u.factor} ${baseUnit}）` : '') }),
        barcode
          ? el('div', { style: { fontSize: '12px', color: '#666', marginTop: '2px', fontFamily: 'monospace' }, text: '条码：' + barcode })
          : el('div', { style: { fontSize: '12px', color: '#b45309', marginTop: '2px' }, text: '该包装未维护条码，仅打印二维码' }),
        el('div', { style: { fontSize: '12px', color: '#666', marginTop: '2px' }, text: '商品编码：' + sku }),
        el('div', { style: { fontSize: '11px', color: '#999', marginTop: '8px' }, text: barcode ? 'App 扫码 / 扫码枪扫条码，均识别为同一商品' : '用大橘进销存 App 扫码查价' })));
    };
    renderPreview();

    const unitSel = el('select', {
      class: 'input', 'aria-label': '选择包装单位条码',
      onchange: (e) => { selected = Number(e.target.value) || 0; renderPreview(); },
    }, units.map((u, idx) => el('option', {
      value: String(idx), selected: idx === selected,
      text: `${u.unit}${u.factor > 1 ? ' ×' + u.factor : ''}${u.isBase ? '（基础单位）' : ''} · ${u.barcode ? '条码 ' + u.barcode : '未维护条码'}`,
    })));
    unitSel.value = String(selected);

    const backdrop = el('div', { class: 'modal-backdrop', style: { zIndex: '1200' } });
    const close = () => { document.removeEventListener('keydown', onKey, true); backdrop.remove(); };
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); } };
    backdrop.addEventListener('mousedown', (ev) => { if (ev.target === backdrop) close(); });
    document.addEventListener('keydown', onKey, true);
    const printLabel = () => {
      const { qrSvg, barSvg, barcode, unit: u } = current;
      const lblCls = barSvg ? 'lbl' : 'lbl no-bar';
      const codesHtml = '<div class="codes"><div class="qr">' + qrSvg + '</div>'
        + (barSvg ? '<div class="bar">' + barSvg + '</div>' : '') + '</div>';
      const unitText = '单位：' + u.unit + (u.factor > 1 ? `（1${u.unit}=${u.factor}${baseUnit}）` : '');
      const html = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>商品标签 - ' + escapeHtmlText(sku) + '</title>'
        + '<style>@page{size:60mm 40mm;margin:0}html,body{margin:0;padding:0}body{font-family:"Microsoft YaHei",sans-serif}'
        + '.lbl{width:60mm;height:40mm;box-sizing:border-box;padding:2mm 2.5mm;display:flex;gap:2.5mm;align-items:center}'
        + '.codes{width:28mm;flex:none;display:flex;flex-direction:column;gap:1mm;align-items:center;justify-content:center}'
        + '.qr{width:24mm;height:24mm;flex:none}.qr svg,.bar svg{width:100%;height:100%;display:block}'
        + '.lbl.no-bar .qr{width:28mm;height:28mm}'
        + '.bar{width:28mm;height:9.5mm;flex:none}'
        + '.txt{min-width:0;flex:1;overflow:hidden}.nm{font-size:9.5pt;font-weight:700;line-height:1.25;max-height:5.2mm;overflow:hidden}'
        + '.sp{font-size:7pt;color:#333;line-height:1.3;margin-top:0.8mm;max-height:3.2mm;overflow:hidden}'
        + '.sku{font-size:7pt;color:#555;line-height:1.3;margin-top:0.8mm;word-break:break-all}'
        + '.tip{font-size:6.5pt;color:#888;margin-top:1mm;line-height:1.2}</style></head><body>'
        + '<div class="' + lblCls + '">' + codesHtml + '<div class="txt">'
        + '<div class="nm">' + escapeHtmlText(labelName) + '</div>'
        + (labelSpec ? '<div class="sp">' + escapeHtmlText(labelSpec) + '</div>' : '')
        + '<div class="sku">' + escapeHtmlText(unitText) + '</div>'
        + (barcode ? '<div class="sku">条码：' + escapeHtmlText(barcode) + '</div>' : '')
        + '<div class="sku">编码：' + escapeHtmlText(sku) + '</div>'
        + '<div class="tip">App 扫码 / 扫码枪均可查价</div>'
        + '</div></div></body></html>';
      document.querySelectorAll('iframe[data-prod-qr-print="1"]').forEach((f) => f.remove());
      const iframe = document.createElement('iframe');
      iframe.setAttribute('data-prod-qr-print', '1');
      iframe.style.cssText = 'position:fixed;left:-10000px;top:0;width:60mm;height:40mm;border:0;opacity:0;pointer-events:none;';
      document.body.appendChild(iframe);
      const doc = iframe.contentDocument || iframe.contentWindow.document;
      doc.open(); doc.write(html); doc.close();
      setTimeout(() => {
        try { iframe.contentWindow.focus(); iframe.contentWindow.print(); } catch (err) { toast('无法调起打印：' + (err.message || err), true); }
        setTimeout(() => iframe.remove(), 60000);
      }, 120);
    };
    const box = el('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', style: { maxWidth: '420px' } },
      el('div', { class: 'modal-head' },
        el('div', null,
          el('h2', { text: '商品条码 / 二维码标签' }),
          el('p', { class: 'modal-sub', text: '二维码固定为商品编码（SKU）；一维条码打印所选包装单位的条形码，扫任意码都识别为同一商品' }))),
      el('div', { class: 'modal-body', style: { textAlign: 'center' } },
        el('div', { style: { maxWidth: '280px', margin: '0 auto 10px', textAlign: 'left' } },
          el('label', { style: { display: 'block', fontSize: '12px', fontWeight: '600', color: 'var(--ink-2)', marginBottom: '4px' }, text: '选择包装 / 条码' }),
          unitSel),
        previewHost,
        el('p', { class: 'field-hint', style: { marginTop: '10px' }, text: '每个包装单位可维护自己的条码（箱码、瓶码等）；打印时请选择 60×40mm 标签纸。' })),
      el('div', { class: 'modal-foot' },
        el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', onclick: close }),
        el('button', { type: 'button', class: 'btn btn-primary', text: '打印标签', onclick: printLabel })));
    backdrop.appendChild(box);
    document.body.appendChild(backdrop);
    setTimeout(() => { try { box.querySelector('.btn-primary')?.focus(); } catch (_) { /* ignore */ } }, 30);
  }

  function refreshFilters() {
    for (const [id, field, label, empty] of [['productBrand', 'brand', '全部品牌', '未归属'], ['productCategory', 'category', '全部品类', '未分类']]) {
      const select = $(id), value = select.value;
      const names = [...new Set(state.products.map(p => p[field] || empty))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
      select.replaceChildren(new Option(label, ''), ...names.map(name => new Option(name, name)));
      if (names.includes(value)) select.value = value;
    }
  }

  // ---------------- 单据 ----------------
  // 草稿数同时显示在「单据」页头按钮和「开单」子菜单角标上
  async function refreshDraftBadge() {
    try {
      const res = await moduleAction('list_doc_drafts', { status: 'draft', limit: 500 });
      const n = (res.data && res.data.items && res.data.items.length) || 0;
      draftBadgeCache = n;
      auditPendingBadge = n;
      const btn = $('docDraftBoxBtn');
      if (btn) btn.textContent = n > 0 ? `草稿箱 (${n})` : '草稿箱';
      updateNavState();
    } catch (e) { /* ignore */ }
  }

  function renderDocumentsView() {
    const q = state.docQuery.trim().toLowerCase();
    const dayOf = (iso) => { const d = parseIsoDate(iso); return d ? localDayKey(d) : ''; };
    const from = state.docDateFrom || '';
    const to = state.docDateTo || '';
    const filteredDocs = state.documents.filter((d) => {
      if (state.docFilter !== 'all' && d.kind !== state.docFilter) return false;
      if (from || to) {
        const day = dayOf(d.created_at);
        if (!day) return false;
        if (from && day < from) return false;
        if (to && day > to) return false;
      }
      if (!q) return true;
      return [d.id, d.kind, docKindLabel(d.kind), d.partner, d.note, ...documentLines(d).flatMap(l => [l.sku, l.name, l.location_code, l.warehouse_name, l.to_location_code, l.to_warehouse_name])].some((f) => String(f || '').toLowerCase().includes(q));
    });
    $('docCountLabel').textContent = filteredDocs.length + ' / ' + state.documents.length + ' 张';
    const isFiltered = state.docFilter !== 'all' || Boolean(q) || Boolean(from) || Boolean(to);
    renderDocTable($('documentsTableWrap'), filteredDocs, { filtered: isFiltered });
    if (state.modules && state.modules.includes('docs') && !state._draftBadgeTicked) {
      state._draftBadgeTicked = true;
      refreshDraftBadge().finally(() => { state._draftBadgeTicked = false; });
    }
  }

  // ---------------- 库存流水 ----------------
  // 流水分组：退货、调拨 / 盘点按单据类型，其余按增减方向
  function movGroup(m) {
    const kind = String(m.kind || '');
    if (kind.includes('return')) return 'return';
    if (kind === 'transfer' || kind === 'stocktake') return 'adjust';
    return Number(m.delta) > 0 ? 'in' : 'out';
  }

  function renderMovementsView() {
    const q = state.movQuery.trim().toLowerCase();
    const list = state.movements.filter((m) => {
      if (state.movFilter !== 'all' && movGroup(m) !== state.movFilter) return false;
      if (!q) return true;
      return [m.document_id, m.sku, m.name, m.request_id, m.warehouse_name, m.location_code].some((f) => String(f || '').toLowerCase().includes(q));
    });
    $('movCountLabel').textContent = list.length + ' / ' + state.movements.length + ' 条';
    const isFiltered = state.movFilter !== 'all' || Boolean(q);

    const config = {
      columns: [
        { title: '类型', render: (m) => kindTag(m.kind) },
        {
          title: '商品',
          render: (m) => el('div', null,
            el('div', { class: 'cell-main', text: m.name || m.sku }),
            el('div', { class: 'cell-sub mono', text: m.sku })
          ),
        },
        {
          title: '变动数量',
          num: true,
          render: (m) => {
            const delta = Number(m.delta) || 0;
            return el('span', { class: delta >= 0 ? 'delta-pos' : 'delta-neg', text: (delta > 0 ? '+' : '') + delta + ' ' + (m.unit || '') });
          },
        },
        { title: '仓库 / 库位', render: m => locationLabel(m) },
        { title: '库位余额', num: true, render: m => `${m.location_before ?? m.stock_before} → ${m.location_after ?? m.stock_after}` },
        { title: '来源', render: (m) => el('span', { class: 'tag tag-neutral', text: sourceLabel(m.source) }) },
        {
          title: '关联单据',
          render: (m) => {
            const link = el('button', { type: 'button', class: 'metric-link mono', text: docIdShort(m.document_id), title: m.document_id || '' });
            link.addEventListener('click', (e) => { e.stopPropagation(); openDetailModal(m.document_id); });
            return link;
          },
        },
        { title: '发生时间', render: (m) => el('span', { class: 'num cell-sub', text: formatTime(m.created_at, true) }) },
      ],
      onRowClick: (m) => openDetailModal(m.document_id),
      footer: (rows) => '显示 ' + rows.length + ' 条库存变动流水 · 点击行查看对应单据',
    };
    renderTable($('movementsTableWrap'), config, list, {
      title: isFiltered ? '没有匹配的流水记录' : '暂无库存流水',
      desc: isFiltered ? '试试清空搜索关键词或切换变动方向筛选。' : '每次采购入库或销售出库都会自动生成一条库存变动流水。',
      actionLabel: isFiltered ? '清除筛选' : '去新建单据',
      onAction: isFiltered
        ? () => { state.movFilter = 'all'; state.movQuery = ''; $('movSearch').value = ''; updateSegmented('[data-mov-filter]', 'all'); renderMovementsView(); }
        : () => openDocModal('purchase'),
    });
  }

  // ---------------- 数据加载与刷新 ----------------
  let refreshTimer = null;
  async function refreshState(opts) {
    opts = opts || {};
    if (state.loading && !opts.force) return;
    state.loading = true;
    renderChrome();
    if (!state.loaded) renderAll();
    try {
      const res = await fetchJson('/api/state', { timeout: 12000 });
      const d = res.data || {};
      state.products = Array.isArray(d.products) ? d.products : [];
      refreshFilters();
      state.documents = Array.isArray(d.documents) ? d.documents : [];
      state.movements = Array.isArray(d.movements) ? d.movements : [];
      state.modules = Array.isArray(d.modules) ? d.modules.slice() : [];
      for (const name of d.module_actions || []) MODULE_ACTION_WHITELIST.add(name);
      // 依赖某个模块才可用的入口：未安装该模块时隐藏，不留点了会失败的按钮
      for (const btn of $('newDocMenu').querySelectorAll('[data-requires]')) {
        btn.hidden = !state.modules.includes(btn.dataset.requires);
      }
      document.querySelectorAll('[data-doc-filter-requires], [data-mov-filter-requires]').forEach((btn) => {
        const need = btn.dataset.docFilterRequires || btn.dataset.movFilterRequires;
        btn.hidden = !state.modules.includes(need);
      });
      if (state.modules.includes('docs') && !state._draftBadgeTicked) {
        state._draftBadgeTicked = true;
        refreshDraftBadge().finally(() => { state._draftBadgeTicked = false; });
      }
      if (d.user) state.user = d.user;
      if (window.DajuAuth && typeof window.DajuAuth.setUser === 'function') window.DajuAuth.setUser(state.user);
      state.chat = Object.assign({ configured: false, mode: 'read', model: '' }, d.chat || {});
      state.demo = Boolean(d.demo);
      state.catalogReview = Boolean(d.catalog_review);
      state.loaded = true;
      state.connected = true;
      state.lastSyncedAt = new Date();
      syncAiAvailability();
      renderAll();
      window.dispatchEvent(new CustomEvent('daju:state-refreshed', { detail: { connected: true } }));
      if (opts.notify) toast('已同步最新账本数据');
      // 首次 /api/state 失败时模块列表未知；重试成功后在这里补载已安装模块并重建导航/视图。
      try {
        await loadInstalledModules(state.modules);
      } catch (err) {
        console.error('模块加载失败', err);
      }
    } catch (err) {
      state.connected = false;
      renderChrome();
      renderAll();
      window.dispatchEvent(new CustomEvent('daju:state-refreshed', { detail: { connected: false, error: err.message } }));
      if (opts.notify) toast(err.message || '刷新失败，请稍后重试', true);
    } finally {
      state.loading = false;
      renderChrome();
      if ($('refreshBtn')) $('refreshBtn').disabled = false;
    }
  }

  function renderAll() {
    renderChrome();
    renderMetrics();
    renderTrendChart();
    renderRestock();
    renderRecentMovements();
    renderRecentDocs();
    renderProductsView();
    renderDocumentsView();
    renderMovementsView();

    syncAiAvailability();
  }

  // ---------------- 弹窗与焦点管理 ----------------
  const focusStack = [];
  function openModal(backdropId) {
    const bd = $(backdropId);
    if (bd.hidden) focusStack.push({ bd, from: document.activeElement });
    bd.hidden = false;
    requestAnimationFrame(() => { if (!bd.hidden) getFocusable(bd)[0]?.focus(); });
  }

  function closeModal(backdropId) {
    if (backdropId === 'docModal' && !orders.canClose()) return;
    const bd = $(backdropId);
    bd.hidden = true;
    const i = focusStack.findIndex(entry => entry.bd === bd);
    if (i !== -1) focusStack.splice(i, 1)[0].from?.focus();
  }

  function topModal() {
    return focusStack.at(-1)?.bd || document.querySelector('.wh-modal-backdrop');
  }

  function getFocusable(root) {
    return Array.from(root.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]'))
      .filter((n) => n.offsetParent !== null);
  }

  function anyModalOpen() {
    return Boolean(topModal());
  }

  // ---------------- 商品建档 / 编辑（统一商品表单） ----------------
  // 新建与编辑共用 web/product-form.js；顶栏「新建」、开单页、商品库存页、商品资料模块都走这里
  function openProductModal(prefill) {
    if (!window.dajuProductForm) { toast('商品表单模块未加载', true); return; }
    window.dajuProductForm.open({ prefill: prefill || {} });
  }

  function openProductForm(opts) {
    if (!window.dajuProductForm) { toast('商品表单模块未加载', true); return; }
    window.dajuProductForm.open(opts || {});
  }

  function showFormError(boxId, msg) {
    const box = $(boxId);
    box.textContent = msg;
    box.hidden = false;
  }

  // ---------------- 单据表单 ----------------
  const orders = window.createWarehouseOrders({
    host, el, yuanToCents, openModal, closeModal, docKindLabel, showFormError, closeNewMenu,
  });

  function openDocModal(kind, prefill) {
    // 统一进入全屏「开单」工作台（含单位切换滑块）。
    // 若开单模块尚未加载完成（例如刚进页面就点了快捷开单），先加载 docs 模块再进入工作台，绝不回退到旧紧凑弹窗。
    closeNewMenu();
    const params = Object.assign({ kind: kind || 'sale' }, prefill || {});
    if (viewRegistry.has('doc-workspace')) {
      return switchView('doc-workspace', params);
    }
    loadInstalledModules(['docs']).then(() => {
      if (viewRegistry.has('doc-workspace')) {
        switchView('doc-workspace', params);
      } else {
        toast('开单模块加载失败，请刷新页面后重试', true);
      }
    }).catch((err) => toast('开单模块加载失败：' + (err.message || String(err)), true));
    return true;
  }

  function locationLabel(line, prefix = '') {
    return [line[prefix + 'warehouse_name'] || line[prefix + 'warehouse_id'],
      line[prefix + 'location_code'] || line[prefix + 'location_id']].filter(Boolean).join(' / ') || '—';
  }

  async function openDetailModal(docId) {
    let doc = state.documents.find(d => d.id === docId);
    if (!doc) {
      try { doc = (await moduleAction('get_document', { id: docId })).data; }
      catch (err) { toast(err.message, true); return; }
    }
    const lines = documentLines(doc);
    const body = $('detailBody');
    const foot = $('detailModal').querySelector('.modal-foot');
    foot.dataset.docId = doc.id;
    foot.querySelectorAll('.doc-operation').forEach(n => n.remove());
    renderDetailDocumentActions();
    const transfer = doc.kind === 'transfer', count = doc.kind === 'stocktake';
    $('detailTitle').textContent = docKindLabel(doc.kind);
    $('detailSub').textContent = doc.id + ' · ' + formatTime(doc.created_at, true);

    // 概要：金额 + 往来方 / 来源 / 仓库 / 制单
    const fact = (label, value) => el('div', null, el('dt', { text: label }), el('dd', { text: value }));
    body.replaceChildren(el('div', { class: 'detail-amount-box' },
      el('div', { class: 'detail-amount-main' },
        el('strong', { text: hasAmount(doc) ? formatMoney(doc.total_cents) : '不计购销金额' }),
        el('div', { class: 'detail-amount-sub', text: lines.length + ' 行明细' + (doc.note ? ' · ' + doc.note : '') })),
      el('dl', { class: 'detail-kv' },
        fact('往来方', doc.partner || '—'),
        fact('来源', sourceLabel(doc.source)),
        transfer ? null : fact('仓库 / 库位', locationLabel(lines[0])),
        doc.ref_document_id ? fact('原单号', doc.ref_document_id) : null,
        doc.maker ? fact('制单', doc.maker) : null)));
    const lineTable = el('div');
    const columns = [
      { title: '商品', render: line => el('div', null, el('strong', { text: line.name }), el('div', { class: 'cell-sub', text: line.sku })) },
      { title: transfer ? '调出 → 调入' : '仓库 / 库位', render: line => transfer ? locationLabel(line, 'from_') + ' → ' + locationLabel(line, 'to_') : locationLabel(line) },
      { title: count ? '账面 → 实盘' : '数量', num: true, render: line => count ? `${line.book_quantity} → ${line.counted_quantity} ${line.base_unit}` :
        `${line.quantity} ${line.unit}` + (line.unit_factor > 1 ? `（${line.base_quantity} ${line.base_unit}）` : '') },
    ];
    if (count) columns.push({ title: '差异 / 原因', render: line => [line.delta, line.reason].filter(x => x != null).join(' ') });
    if (hasAmount(doc)) columns.push(
      { title: '单价', num: true, render: line => formatUnitPrice(line.unit_price_cents) },
      { title: '小计', num: true, render: line => formatMoney(line.total_cents) }
    );
    body.append(el('h3', { class: 'section-title', text: '明细' }));
    renderTable(lineTable, { columns }, lines);
    body.append(lineTable);
    body.append(el('h3', { class: 'section-title', text: '关联库存流水' }));
    const related = state.movements.filter(m => m.document_id === doc.id);
    const list = el('dl', { class: 'kv-table' });
    for (const m of related) {
      const change = (m.delta > 0 ? '+' : '') + m.delta + ' ' + m.unit;
      list.append(el('div', null, el('dt', { text: m.sku + (m.name ? ' · ' + m.name : '') }),
        el('dd', { text: `${locationLabel(m)} · ${change}，余额 ${m.location_before ?? m.stock_before} → ${m.location_after ?? m.stock_after}` })));
    }
    if (!related.length) list.append(el('p', { class: 'field-hint', style: 'padding:10px 12px', text: count && lines.every(l => !l.delta) ? '账实相符，未产生变动。' : '请刷新账本以查看该单最新流水。' }));
    body.append(list);

    // 底部操作：打印（打印模块注册的动作）/ 再开一单 / 按原单退货 / 关闭
    const addOp = (text, cls, run) => {
      const btn = el('button', { type: 'button', class: cls + ' doc-operation', text, onclick: () => { closeModal('detailModal'); run(); } });
      foot.insertBefore(btn, foot.lastElementChild);
    };
    const tradable = ['purchase', 'sale'].includes(doc.kind);
    if (tradable && viewRegistry.has('doc-workspace')) {
      addOp('再开一单', 'btn btn-secondary', () => openDocModal(doc.kind, repeatPrefill(doc, lines)));
    }
    if (tradable && (state.modules || []).includes('warehouse')) {
      addOp('按原单退货', 'btn btn-secondary', () => openDocModal(doc.kind + '_return', { original: doc }));
    }
    openModal('detailModal');
  }

  // 「再开一单」的预填：带往来方和全部明细；有客户档案的销售单改走价格体系自动报价
  function repeatPrefill(doc, lines) {
    const prefill = { partner_id: doc.partner_id || undefined, partner: doc.partner || '' };
    if (Array.isArray(doc.lines) && doc.lines.length) {
      const firstLine = doc.lines[0] || {};
      prefill.warehouse_id = doc.warehouse_id || firstLine.warehouse_id || '';
      prefill.lines = doc.lines.map((l) => ({
        sku: l.sku, unit: l.unit, quantity: l.quantity,
        warehouse_id: l.warehouse_id || prefill.warehouse_id,
        location_id: l.location_id || '',
        price: doc.partner_id ? null : formatUnitPrice(l.unit_price_cents ?? 0, false),
      }));
      if (doc.kind === 'sale' && doc.partner_id) prefill.auto_price = true;
      return prefill;
    }
    const l = lines[0];
    return Object.assign(prefill, { sku: l.sku, unit: l.unit, quantity: l.quantity, warehouse_id: l.warehouse_id, location_id: l.location_id,
      price: doc.partner_id ? '' : formatUnitPrice(l.unit_price_cents ?? 0, false) });
  }

  // ---------------- AI 助手 ----------------
  function setAiOpen(open) {
    state.aiOpen = Boolean(open);
    $('aiPanel').hidden = !state.aiOpen;
    $('appShell').classList.toggle('ai-open', state.aiOpen);
    $('topAiBtn').setAttribute('aria-expanded', state.aiOpen ? 'true' : 'false');
    if (state.aiOpen) {
      loadServerChatHistoryOnce();
      renderChatMessages();
      setTimeout(() => { if (!$('aiInput').disabled) $('aiInput').focus(); }, 50);
      if (!state.loaded) refreshState({ force: true });
    }
  }

  function aiModeText(mode) {
    if (mode === 'write') return '写入模式：AI 可执行建档与出入库';
    if (mode === 'preview') return '预演模式：仅模拟试算，不写入真实账本';
    return '只读模式：AI 仅查询库存与单据，不会改账';
  }

  // ---------------- AI 语音输入（浏览器 Web Speech API） ----------------
  let voiceRecognition = null;
  let voiceListening = false;
  function setVoiceUi(on) {
    const btn = $('aiVoiceBtn');
    const label = $('aiVoiceLabel');
    if (btn) btn.classList.toggle('is-recording', !!on);
    if (label) label.textContent = on ? '停止' : '语音';
    if (btn) btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  function stopVoiceInput() {
    if (voiceRecognition) {
      try { voiceRecognition.stop(); } catch (_) { /* ignore */ }
    }
  }
  function toggleVoiceInput() {
    if (voiceListening) { stopVoiceInput(); return; }
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      toast('当前浏览器不支持语音输入，请使用最新版 Chrome / Edge，或直接手动输入。', true);
      return;
    }
    const input = $('aiInput');
    if (input.disabled) { toast('请先配置并启用 AI 模型后再使用语音输入。', true); return; }
    const prefix = input.value && !/\s$/.test(input.value) ? input.value + '' : (input.value || '');
    let rec;
    try { rec = new SR(); } catch (err) { toast('无法启动语音识别：' + ((err && err.message) || err), true); return; }
    rec.lang = 'zh-CN';
    rec.continuous = false;
    rec.interimResults = true;
    rec.maxAlternatives = 1;
    voiceRecognition = rec;
    voiceListening = true;
    setVoiceUi(true);
    rec.onresult = (ev) => {
      let finalText = '', interimText = '';
      for (let i = 0; i < ev.results.length; i++) {
        const r = ev.results[i];
        const t = r && r[0] ? String(r[0].transcript || '') : '';
        if (r.isFinal) finalText += t; else interimText += t;
      }
      input.value = (prefix + finalText + interimText).slice(0, 2000);
    };
    rec.onerror = (ev) => {
      const code = ev && ev.error;
      if (code === 'not-allowed' || code === 'service-not-allowed') toast('麦克风权限被拒绝，请在浏览器地址栏允许使用麦克风后重试。', true);
      else if (code === 'no-speech') toast('没有听到声音，请靠近麦克风再试一次。', true);
      else if (code === 'audio-capture') toast('未检测到可用的麦克风设备。', true);
      else if (code !== 'aborted') toast('语音识别失败：' + (code || '未知错误'), true);
    };
    rec.onend = () => {
      voiceListening = false;
      voiceRecognition = null;
      setVoiceUi(false);
      if (!$('aiInput').disabled) setTimeout(() => { try { $('aiInput').focus(); } catch (_) { /* ignore */ } }, 30);
    };
    try { rec.start(); } catch (err) {
      voiceListening = false; voiceRecognition = null; setVoiceUi(false);
      toast('无法启动语音识别：' + ((err && err.message) || err), true);
    }
  }

  function syncAiAvailability() {
    if (window.dajuComposerModelPicker) window.dajuComposerModelPicker.render(state.chat || {});
    const configured = Boolean(state.chat.configured);
    const mode = state.chat.mode || 'read';
    const input = $('aiInput');
    const sendBtn = $('aiSendBtn');
    const voiceBtn = $('aiVoiceBtn');
    const canSend = configured && !state.aiSending && state.loaded;

    input.disabled = !configured || state.aiSending;
    sendBtn.disabled = !canSend;
    if (voiceBtn) voiceBtn.disabled = !configured || state.aiSending;
    if (!configured || state.aiSending) stopVoiceInput();

    if (!state.loaded) {
      $('aiStatusLine').textContent = '正在连接账本…';
    } else if (!configured) {
      $('aiStatusLine').textContent = '未启用模型 · 手动开单不受影响';
    } else {
      const shortMode = mode === 'write' ? '记账模式' : mode === 'preview' ? '预演模式' : '只读模式';
      $('aiStatusLine').textContent = (state.chat.model_label || state.chat.model || '已配置模型') + ' · ' + shortMode;
      $('aiStatusLine').title = state.chat.model_provider_name ? `当前走 ${state.chat.model_provider_name}（${state.chat.model || ''}）` : (state.chat.model || '');
    }

    const banner = $('aiModeBanner');
    if (!state.loaded) {
      banner.hidden = true;
    } else if (!configured) {
      banner.hidden = false;
      banner.className = 'ai-mode-banner warn';
      banner.textContent = 'AI 助手尚未配置模型。点「模型设置」填入接口地址和 API Key 并选择模型即可启用，无需重启服务。';
    } else if (mode !== 'write') {
      banner.hidden = false;
      banner.className = 'ai-mode-banner';
      banner.textContent = mode === 'preview'
        ? '当前为预演模式：AI 只模拟试算、不会真实入账。可在 设置 › 助手权限 切换为记账模式。'
        : '当前为只读模式：AI 仅可查询商品、库存、单据与流水。可在 设置 › 助手权限 切换为预演或记账模式。';
    } else if (state.chat.confirm_writes !== false) {
      banner.hidden = false;
      banner.className = 'ai-mode-banner';
      banner.textContent = '写前确认已开启：AI 准备开单或改库存前会先列出执行计划，经你确认后才落账。';
    } else {
      banner.hidden = true;
    }

    document.querySelectorAll('#aiSuggestions button, .suggestion-chip').forEach((b) => {
      b.disabled = !canSend;
    });
  }

  function summarizeToolResult(step) {
    const tool = step.tool || 'unknown';
    const res = step.result || {};
    const names = {
      create_product: '商品建档', list_products: '商品列表', get_stock: '库存查询',
      purchase: '采购入库', sale: '销售出库', list_documents: '单据列表',
      get_document: '单据详情', list_movements: '库存流水',
      transfer_stock: '库存调拨', stocktake: '盘点', return_goods: '退货', list_warehouses: '仓库列表',
      get_warehouse_map: '仓库平面图', get_location_stock: '库位余额', list_warehouse_movements: '库位流水', save_warehouse: '仓库档案',
    };
    const label = names[tool] || tool;
    if (!res.ok) {
      return { ok: false, label, summary: '执行失败：' + ((res.error && res.error.message) || '未知错误'), raw: res };
    }
    const data = res.data;
    const tags = [];
    if (res.dry_run) tags.push('预演未入账');
    if (res.replayed) tags.push('幂等去重');
    let summary = '';
    if (tool === 'create_product' && data) {
      summary = '已建立商品「' + (data.name || '') + '」（' + (data.sku || '') + '），单位：' + (data.unit || '') + '，预警线：' + (data.low_stock || 0);
    } else if (tool === 'get_stock' && data) {
      summary = (data.name || '') + '（' + (data.sku || '') + '）当前库存 ' + (data.stock != null ? data.stock : '—') + ' ' + (data.unit || '') + '，预警线 ' + (data.low_stock || 0);
    } else if (data && data.id && data.kind && Array.isArray(data.lines)) {
      summary = docKindLabel(data.kind) + ' · ' + data.id + ' · ' + data.lines.length + ' 行';
      if (hasAmount(data)) summary += ' · ' + formatMoney(data.total_cents);
    } else if (Array.isArray(data && data.items)) {
      summary = label + '：共返回 ' + data.items.length + ' 条记录';
    } else {
      summary = '执行成功';
    }
    if (tags.length) summary += '（' + tags.join(' · ') + '）';
    return { ok: true, label, summary, raw: res };
  }

  function renderChatMessages() {
    const wrap = $('aiMessages');
    wrap.replaceChildren();

    if (!state.chatHistory.length) {
      const welcome = el('div', { class: 'ai-welcome' });
      const holder = document.createElement('div');
      holder.innerHTML = '<svg class="ai-welcome-art" viewBox="0 0 80 68" fill="none" aria-hidden="true"><rect x="6" y="8" width="68" height="52" rx="16" fill="#FFF1E6"/><circle cx="40" cy="35" r="17" fill="#EA580C"/><path d="M41 18c.5-4.5 4-7.5 9-8 0 5-3 8.5-8.5 9" fill="#3E8E4E"/><path d="m36 29 3 3 6-6" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>';
      welcome.appendChild(holder.firstChild);
      welcome.appendChild(el('h3', { text: '我是大橘 AI 经营助手' }));
      welcome.appendChild(el('p', { text: state.chat.configured
        ? '可以直接问我库存、查单据，或一句话建档、开采购/销售单。我会展示每一步真实工具执行回执，绝不虚报结果。'
        : '配置模型后即可在这里一句话查账、开单。当前也可以点击右上角「新建」手动开单，所有功能完全可用。' }));
      wrap.appendChild(welcome);
      return;
    }

    state.chatHistory.forEach((entry) => {
      if (entry.role === 'user') {
        wrap.appendChild(el('div', { class: 'msg-user', text: entry.text }));
      } else if (entry.role === 'pending') {
        wrap.appendChild(el('div', { class: 'msg-ai' },
          el('div', { class: 'typing-dots' }, el('i'), el('i'), el('i'), el('span', { style: 'margin-left:4px', text: '大橘正在思考并调用工具…' }))
        ));
      } else {
        const box = el('div', { class: 'msg-ai' });
        const bubble = el('div', { class: 'msg-ai-bubble' });
        bubble.style.whiteSpace = 'pre-wrap';
        bubble.textContent = entry.reply;
        box.appendChild(bubble);
        if (entry.steps && entry.steps.length) {
          const stepsWrap = el('div', { class: 'step-list' });
          entry.steps.forEach((step) => {
            stepsWrap.appendChild(buildStepCard(step));
          });
          box.appendChild(stepsWrap);
        }
        if (entry.pendingId && !state.aiSending) {
          const actions = el('div', { style: { display: 'flex', gap: '8px', marginTop: '8px' } },
            el('button', { type: 'button', class: 'btn btn-primary btn-sm', text: '确认执行', onclick: () => confirmChatPlan(entry.pendingId, 'approve', entry) }),
            el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '取消', onclick: () => confirmChatPlan(entry.pendingId, 'reject', entry) }),
          );
          box.appendChild(actions);
        }
        if (entry.routeNote) {
          box.appendChild(el('div', { class: 'route-note', text: entry.routeNote }));
        } else if (entry.modelLabel) {
          box.appendChild(el('div', { class: 'route-note', text: '模型：' + entry.modelLabel }));
        }
        if (entry.time) box.appendChild(el('div', { class: 'msg-ai-time', text: entry.time }));
        wrap.appendChild(box);
      }
    });
    wrap.scrollTop = wrap.scrollHeight;
  }

  function buildStepCard(step) {
    const info = summarizeToolResult(step);
    const body = el('div', { class: 'step-body', hidden: true });
    body.appendChild(el('p', { class: 'step-summary', text: info.summary }));
    const details = el('details', { class: 'step-details', style: 'margin-top:6px' });
    details.appendChild(el('summary', { text: '查看原始返回数据' }));
    details.appendChild(el('pre', { class: 'step-json', text: JSON.stringify(info.raw, null, 2).slice(0, 6000) }));
    body.appendChild(details);

    const head = el('button', { type: 'button', class: 'step-head', 'aria-expanded': 'false' },
      el('span', { class: 'step-tool', text: info.label + ' · ' + (step.tool || '') }),
      el('span', { class: 'step-status ' + (info.ok ? 'ok' : 'err'), text: info.ok ? (step.result && step.result.dry_run ? '预演完成' : '成功') : '失败' })
    );
    head.addEventListener('click', () => {
      body.hidden = !body.hidden;
      head.setAttribute('aria-expanded', body.hidden ? 'false' : 'true');
    });
    return el('div', { class: 'step-card' }, head, body);
  }

  async function sendChatMessage(text) {
    const message = String(text || '').trim();
    if (!message || state.aiSending) return;
    if (!state.chat.configured) {
      toast('AI 尚未配置模型，请查看输入框上方说明；您仍可手动开单。', true);
      return;
    }

    state.aiSending = true;
    state.chatHistory.push({ role: 'user', text: message });
    state.chatHistory.push({ role: 'pending' });
    renderChatMessages();
    syncAiAvailability();

    const reqId = uuid();
    try {
      const res = await fetchJson('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message, request_id: reqId }),
        timeout: 60000,
      });
      state.chatHistory.pop(); // remove pending
      const data = res.data || {};
      const reply = typeof data.reply === 'string' && data.reply.trim() ? data.reply : '已完成处理。';
      const steps = Array.isArray(data.steps) ? data.steps : [];
      let routeNote = '';
      let modelLabel = '';
      if (data.route) {
        modelLabel = (data.route.model_id || '') + ' · ' + (data.route.provider_name || '');
        if (data.route.switched) {
          const failed = (data.route.attempts || []).filter(a => !a.ok).map(a => a.provider_name);
          routeNote = '已自动切换通路完成：' + failed.join('、') + ' 请求失败，已切至 ' + data.route.provider_name;
        }
      }
      state.chatHistory.push({ role: 'ai', reply, steps, modelLabel, routeNote, time: formatTime(new Date().toISOString(), true), pendingId: data.pending_id || null });
      if (data.refresh_state || res.refresh_state) refreshState({ force: true });
    } catch (err) {
      state.chatHistory.pop();
      const failedSteps = Array.isArray(err.steps) ? err.steps : [];
      if (err.refreshState) refreshState({ force: true });
      state.chatHistory.push({
        role: 'ai',
        reply: '本次指令未完成：' + (err.message || '网络或服务异常') + '（未确认成功的步骤请勿重复盲目重试）',
        steps: failedSteps,
        time: formatTime(new Date().toISOString(), true),
      });
    } finally {
      state.aiSending = false;
      renderChatMessages();
      syncAiAvailability();
    }
  }

  async function confirmChatPlan(pendingId, decision, entry) {
    if (state.aiSending || !pendingId) return;
    state.aiSending = true;
    if (entry) entry.pendingId = null;
    state.chatHistory.push({ role: 'user', text: decision === 'approve' ? '【确认执行计划】' : '【取消执行计划】' });
    state.chatHistory.push({ role: 'pending' });
    renderChatMessages();
    syncAiAvailability();
    try {
      const res = await fetchJson('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: decision, pending_id: pendingId, request_id: uuid() }),
        timeout: 90000,
      });
      state.chatHistory = state.chatHistory.filter((x) => x.role !== 'pending');
      const data = res.data || {};
      state.chatHistory.push({
        role: 'ai',
        reply: data.reply || '已处理。',
        steps: Array.isArray(data.steps) ? data.steps : [],
        time: formatTime(new Date().toISOString(), true),
        pendingId: data.pending_id || null,
      });
      if (data.refresh_state || res.refresh_state) refreshState({ force: true });
    } catch (err) {
      state.chatHistory = state.chatHistory.filter((x) => x.role !== 'pending');
      state.chatHistory.push({
        role: 'ai', reply: '处理失败：' + (err.message || '网络异常'),
        steps: Array.isArray(err.steps) ? err.steps : [], time: formatTime(new Date().toISOString(), true),
      });
      if (err.refreshState) refreshState({ force: true });
    } finally {
      state.aiSending = false;
      renderChatMessages();
      syncAiAvailability();
    }
  }

  // ---------------- AI 设置：统一落到 设置 › AI 模型 ----------------
  function openAiSettings() {
    return switchView('settings', { section: 'ai' });
  }

  async function loadServerChatHistoryOnce() {
    if (state._chatHistoryLoaded) return;
    state._chatHistoryLoaded = true;
    try {
      const res = await fetchJson('/api/ai/history', { timeout: 8000 });
      const items = (res.data && res.data.items) || [];
      if (items.length && !state.chatHistory.length) {
        state.chatHistory = items.map((it) => it.role === 'user'
          ? { role: 'user', text: it.text }
          : { role: 'ai', reply: it.reply || '', steps: Array.isArray(it.steps) ? it.steps : [], time: it.time || '', pendingId: null });
        renderChatMessages();
      }
    } catch (e) { /* non-fatal */ }
  }

  // ---------------- 移动导航与下拉菜单 ----------------
  function openMobileNav() {
    $('subnav').classList.add('is-open');
    $('navScrim').hidden = false;
  }
  function closeMobileNav() {
    const nav = $('subnav');
    if (!nav) return;
    nav.classList.remove('is-open');
    $('navScrim').hidden = true;
  }
  function closeNewMenu() {
    $('newDocMenu').hidden = true;
    document.querySelector('[data-action="toggle-new-menu"]').setAttribute('aria-expanded', 'false');
  }

  // ---------------- 事件绑定（全部外部绑定，无内联事件） ----------------
  function bindEvents() {
    // 全局委托
    document.addEventListener('click', (e) => {
      const catBtn = e.target.closest('[data-cat]');
      if (catBtn) {
        switchCategory(catBtn.dataset.cat);
        return;
      }

      const navBtn = e.target.closest('[data-nav-key]');
      if (navBtn) {
        const entry = navIndex.get(navBtn.dataset.navKey);
        if (entry) switchView(entry.item.view, itemParams(entry.item));
        return;
      }

      const actionEl = e.target.closest('[data-action]');
      if (actionEl) {
        const action = actionEl.dataset.action;
        if (action === 'toggle-ai') setAiOpen(!state.aiOpen);
        else if (action === 'refresh') refreshState({ force: true, notify: true });
        else if (action === 'open-product-modal') { closeNewMenu(); openProductModal(); }
        else if (action === 'open-doc-modal') { closeNewMenu(); openDocModal(actionEl.dataset.kind || 'sale'); }
        else if (action === 'open-ocr-order') {
          closeNewMenu();
          if (window.DajuOcr && typeof window.DajuOcr.open === 'function') window.DajuOcr.open();
          else toast('识别开单模块尚未加载', true);
        }
        else if (action === 'open-ai-settings') openAiSettings();
        else if (action === 'open-doc-workspace') { closeNewMenu(); openDocModal(actionEl.dataset.kind || 'sale'); }
        else if (action === 'open-doc-workspace-drafts') { openDocModal('sale', { panel: 'drafts' }); }
        else if (action === 'new-partner') { closeNewMenu(); switchView('partners', { openNew: true, kind: actionEl.dataset.kind || 'customer' }); }
        else if (action === 'close-doc-modal') closeModal('docModal');
        else if (action === 'close-detail') closeModal('detailModal');
        else if (action === 'close-product-detail') closeModal('productDetail');
        else if (action === 'open-mobile-nav') openMobileNav();
        else if (action === 'close-mobile-nav') closeMobileNav();
        else if (action === 'toggle-new-menu') {
          const menu = $('newDocMenu');
          const open = menu.hidden;
          menu.hidden = !open;
          actionEl.setAttribute('aria-expanded', open ? 'true' : 'false');
          if (window.DajuAuth && window.DajuAuth.closeUserMenu) window.DajuAuth.closeUserMenu();
        } else if (action === 'toggle-user-menu') {
          closeNewMenu();
          if (window.DajuAuth && window.DajuAuth.toggleUserMenu) window.DajuAuth.toggleUserMenu();
        } else if (action === 'open-change-password') {
          if (window.DajuAuth && window.DajuAuth.closeUserMenu) window.DajuAuth.closeUserMenu();
          if (window.DajuAuth && window.DajuAuth.openChangePassword) window.DajuAuth.openChangePassword();
        } else if (action === 'logout') {
          if (window.DajuAuth && window.DajuAuth.logout) window.DajuAuth.logout();
        } else if (action === 'clear-product-search') {
          state.productQuery = '';
          $('productSearch').value = '';
          renderProductsView();
          $('productSearch').focus();
        } else if (action === 'goto-low-stock') {
          state.lowOnly = true; state.productPage = 1; state.productQuery = '';
          $('productSearch').value = ''; $('productBrand').value = ''; $('productCategory').value = '';
          $('lowStockOnly').checked = true; switchView('products');
        } else if (action === 'goto-documents') {
          switchView('documents');
        } else if (action === 'goto-movements') {
          switchView('movements');
        } else if (action === 'clear-chat') {
          if (state.aiSending) return;
          state.chatHistory = [];
          fetchJson('/api/ai/history/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}', timeout: 8000 }).catch(() => {});
          renderChatMessages();
          toast('已清空对话记录与上下文记忆（不影响账本数据）');
        }
        return;
      }

      if (!e.target.closest('.menu-anchor')) closeNewMenu();

      const docFilterBtn = e.target.closest('[data-doc-filter]');
      if (docFilterBtn) {
        state.docFilter = docFilterBtn.dataset.docFilter;
        updateSegmented('[data-doc-filter]', state.docFilter);
        renderDocumentsView();
      }

      const movFilterBtn = e.target.closest('[data-mov-filter]');
      if (movFilterBtn) {
        state.movFilter = movFilterBtn.dataset.movFilter;
        updateSegmented('[data-mov-filter]', state.movFilter);
        renderMovementsView();
      }

      const suggestion = e.target.closest('.suggestion-chip');
      if (suggestion && !suggestion.disabled) {
        sendChatMessage(suggestion.dataset.prompt || suggestion.textContent);
      }

      // 点击遮罩空白处关闭弹窗
      if (e.target.classList.contains('modal-backdrop')) {
        closeModal(e.target.id);
      }
    });

    // 表单提交
    $('printSelected').addEventListener('click', () => {
      if (!state.selectedDocs.size) return;
      const params = { documentIds: Array.from(state.selectedDocs), directPrint: true };
      if (window.DajuPrinting && typeof window.DajuPrinting.openPrint === 'function') window.DajuPrinting.openPrint(params);
      else host.openView('print-center', params);
    });

    // 搜索与筛选输入
    const filterProducts = () => {
      state.productQuery = $('productSearch').value;
      state.lowOnly = $('lowStockOnly').checked;
      state.productPage = 1;
      renderProductsView();
    };
    $('productSearch').addEventListener('input', filterProducts);
    for (const id of ['lowStockOnly', 'productBrand', 'productCategory']) $(id).addEventListener('change', filterProducts);
    $('importProducts').addEventListener('click', () => host.openView('brands', { tab: 'import' }));
    $('docSearch').addEventListener('input', (e) => { state.docQuery = e.target.value; renderDocumentsView(); });
    for (const id of ['docDateFrom', 'docDateTo']) {
      const inp = $(id);
      if (inp) inp.addEventListener('change', (e) => {
        if (id === 'docDateFrom') state.docDateFrom = e.target.value; else state.docDateTo = e.target.value;
        renderDocumentsView();
      });
    }
    $('movSearch').addEventListener('input', (e) => { state.movQuery = e.target.value; renderMovementsView(); });

    // AI 输入
    if ($('aiVoiceBtn')) $('aiVoiceBtn').addEventListener('click', toggleVoiceInput);
    $('aiForm').addEventListener('submit', (e) => {
      e.preventDefault();
      const text = $('aiInput').value;
      if (text.trim()) {
        $('aiInput').value = '';
        sendChatMessage(text);
      }
    });
    $('aiInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        if (!$('aiInput').disabled) {
          const text = $('aiInput').value;
          if (text.trim()) {
            $('aiInput').value = '';
            sendChatMessage(text);
          }
        }
      }
    });

    // 键盘可访问性：Esc 关闭最上层弹窗/菜单/移动侧栏，Tab 焦点陷阱
    document.addEventListener('keydown', (e) => {
      if (e.defaultPrevented) return;
      if (e.key === 'Escape') {
        const visible = topModal();
        if (visible?.id) { e.preventDefault(); closeModal(visible.id); return; }
        // 优先交给当前激活模块视图处理 Esc（如取消拖拽/关闭模块内弹窗）
        const activeInst = viewInstances.get(state.view);
        if (activeInst && !activeInst.root.hidden) {
          const ev = new CustomEvent('daju:escape', { cancelable: true });
          activeInst.root.dispatchEvent(ev);
          if (ev.defaultPrevented) return;
        }
        if (!$('newDocMenu').hidden) closeNewMenu();
        else if ($('subnav').classList.contains('is-open')) closeMobileNav();
        else if (state.aiOpen && window.innerWidth <= 1240) setAiOpen(false);
      } else if (e.key === 'Tab' && anyModalOpen()) {
        const focusables = getFocusable(topModal());
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    });

    // 窗口重新激活 / 回到可见时刷新 MCP 变动，保留表单未提交输入与 request_id
    const onActive = () => {
      if (document.visibilityState === 'visible' && Date.now() - (state.lastSyncedAt ? state.lastSyncedAt.getTime() : 0) > 4000) {
        refreshState({ force: true });
      }
    };
    document.addEventListener('visibilitychange', onActive);
    window.addEventListener('focus', () => {
      if (Date.now() - (state.lastSyncedAt ? state.lastSyncedAt.getTime() : 0) > 8000) refreshState({ force: true });
    });
  }

  // ---------------- 启动 ----------------
  function init() {
    bindEvents();
    renderChatMessages();
    if (!parseHash()) history.replaceState(null, '', '#/overview');
    window.addEventListener('popstate', onHashNavigate);
    // 按后端声明的模块动态加载；模块文件不存在时安全降级并隐藏入口
    refreshState({ force: true }).finally(() => loadInstalledModules(state.modules)).then(() => {
      // 模块就位后再按地址栏恢复位置，深链指向模块视图时才能命中
      onHashNavigate();
    });
    // 定时低频同步（30 秒），页面隐藏时不轮询；不干扰正在编辑的表单
    setInterval(() => {
      if (document.visibilityState === 'visible' && !anyModalOpen()) {
        refreshState({ force: true });
      }
    }, 30000);
  }

  // 登录页（auth.js）确认已登录后才调用 DajuApp.start()；未登录时页面只显示登录 / 首次创建管理员
  window.DajuApp = {
    start: init,
    setUser: (user) => { if (user) state.user = user; renderChrome(); },
    isAdmin,
  };

  // 供 dsh 风格模型配置模块（ai-models.js）复用的宿主能力
  window.dajuAiHostBridge = {
    fetchJson, toast, openModal, closeModal,
    action: (name, args) => moduleAction(name, args),
    uuid: () => uuid(),
    refreshState: (opts) => refreshState(opts || { force: true }),
    getState: () => state,
  };

  // ---------------- 服务端版本自动检测（重启升级后自动刷新到最新前端代码） ----------------
  let knownServerStart = null;
  let versionBannerShown = false;
  function checkServerVersionTick() {
    fetch('/api/server-info', { cache: 'no-store' }).then((r) => (r.ok ? r.json() : null)).then((j) => {
      if (!j || !j.started_at) return;
      if (knownServerStart === null) { knownServerStart = j.started_at; return; }
      if (j.started_at !== knownServerStart) {
        const activeTag = document.activeElement && document.activeElement.tagName;
        const isTyping = activeTag === 'INPUT' || activeTag === 'TEXTAREA';
        const hasDirtyModal = document.querySelector('.dw-confirm-modal, #productFormModal:not([hidden]), .dpr-print-modal');
        if (!isTyping && !hasDirtyModal) {
          location.reload();
        } else if (!versionBannerShown) {
          versionBannerShown = true;
          const b = document.createElement('div');
          b.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:20000;background:#ea580c;color:#fff;text-align:center;padding:8px 12px;font-size:13px;font-weight:600;cursor:pointer;';
          b.textContent = '系统已更新到新版本（含单位滑块、商品删除等），点此立即刷新页面加载最新功能';
          b.onclick = () => location.reload();
          document.body.appendChild(b);
        }
      }
    }).catch(() => {});
  }
  setTimeout(checkServerVersionTick, 1500);
  setInterval(checkServerVersionTick, 10000);

})();
