/* 大橘进销存 — 03 单据打印、套打与模板设计器入口
 * 导出 register(host)，通过 host.addView / host.addDocumentAction 接入宿主。
 * 样式全部限定在 .dpr 作用域；打印输出通过独立 iframe 隔离文档。
 */
import { createDesigner, setFieldsMeta } from './designer.js';
import {
  buildSamplePayload, paperGroupInfo, groupByPaper,
  printLayoutsViaIframe, openPreviewInSystemBrowser, downloadJson, fmtKind, fmtCents,
} from './center-helpers.js';

const STYLE_URL = new URL('./print.css', import.meta.url).href;
const BARCODE_URL = new URL('./barcode.js', import.meta.url).href;
const ENGINE_URL = new URL('./engine.js', import.meta.url).href;

function ensureStyles(doc) {
  doc = doc || document;
  let link = doc.querySelector('link[data-dpr-style="1"]');
  if (!link) {
    link = doc.createElement('link');
    link.rel = 'stylesheet';
    link.href = STYLE_URL;
    link.setAttribute('data-dpr-style', '1');
    (doc.head || doc.documentElement).appendChild(link);
  }
  return link;
}

function loadScriptOnce(src, flagKey) {
  if (window[flagKey]) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const existing = document.querySelector('script[src="' + src + '"]');
    if (existing) {
      existing.addEventListener('load', () => resolve(), { once: true });
      existing.addEventListener('error', () => reject(new Error('加载打印引擎脚本失败：' + src)), { once: true });
      return;
    }
    const s = document.createElement('script');
    s.src = src;
    s.onload = () => resolve();
    s.onerror = () => reject(new Error('加载打印脚本失败：' + src));
    document.head.appendChild(s);
  });
}

function ensureEngineScripts() {
  ensureStyles(document);
  return loadScriptOnce(BARCODE_URL, 'DajuPrintBarcode').then(() => loadScriptOnce(ENGINE_URL, 'DajuPrintEngine'));
}

// Choices for the "默认纸型" preference: laser/inkjet first, then dot-matrix continuous forms,
// then receipts. Keys must match PAPER_PRESETS in inventory/printing/fields.py.
const PAPER_CHOICES = [
  ['A4', 'A4（激光 / 喷墨）'],
  ['CONT-220x140', '二等分连续纸 220×140（针式）'],
  ['CONT-241x140', '连续纸 241×140（针式）'],
  ['A5', 'A5（激光 / 喷墨）'],
  ['RECEIPT-80', '80 mm 小票（热敏）'],
  ['RECEIPT-58', '58 mm 小票（热敏）'],
];
const PAPER_PREF_KEY = 'daju.print.preferredPaper';
const DEFAULT_PAPER_TYPE = 'CONT-220x140';
const PAPER_SHORT_LABELS = {
  A4: 'A4（210×297）',
  'CONT-220x140': '二等分 220×140（针式）',
  'CONT-241x140': '连续纸 241×140（针式）',
  A5: 'A5（148×210）',
  'RECEIPT-80': '80mm 小票',
  'RECEIPT-58': '58mm 小票',
};
let paperPrefFallback = null;

function shortPaperLabel(paperType) {
  return PAPER_SHORT_LABELS[paperType] || String(paperType || '');
}

// 销售单默认走送货/批发单纸型（二等分针式连打），小票纸型只供后续独立的门店收银模式使用。
function isReceiptPaper(pt) {
  return String(pt || '').startsWith('RECEIPT-');
}

const QR_BASE_URL_KEY = 'daju.print.qrBaseUrl';
let qrBaseUrlCache = null;
function getQrBaseUrl() {
  if (qrBaseUrlCache !== null) return qrBaseUrlCache;
  try { qrBaseUrlCache = (localStorage.getItem(QR_BASE_URL_KEY) || '').trim().replace(/\/+$/, ''); } catch (err) { qrBaseUrlCache = ''; }
  return qrBaseUrlCache || '';
}
function setQrBaseUrlCache(v) {
  qrBaseUrlCache = String(v || '').trim().replace(/\/+$/, '');
  try { localStorage.setItem(QR_BASE_URL_KEY, qrBaseUrlCache); } catch (err) { /* ignore */ }
}
function effectiveQrOrigin() {
  return getQrBaseUrl() || (window.location && window.location.origin) || '';
}

const SHOW_QR_KEY = 'daju.print.showQr';
function showQrEnabled() {
  try { return localStorage.getItem(SHOW_QR_KEY) !== '0'; } catch (err) { return true; }
}
function setShowQrEnabled(v) {
  try { localStorage.setItem(SHOW_QR_KEY, v ? '1' : '0'); } catch (err) { /* ignore */ }
}

function preferredPaper() {
  if (paperPrefFallback && !isReceiptPaper(paperPrefFallback)) return paperPrefFallback;
  paperPrefFallback = null;
  try {
    const v = localStorage.getItem(PAPER_PREF_KEY);
    if (v && PAPER_CHOICES.some(([k]) => k === v) && !isReceiptPaper(v)) return v;
    if (isReceiptPaper(v)) {
      localStorage.setItem(PAPER_PREF_KEY, DEFAULT_PAPER_TYPE);
      paperPrefFallback = DEFAULT_PAPER_TYPE;
    }
    return DEFAULT_PAPER_TYPE;
  } catch (err) {
    return DEFAULT_PAPER_TYPE;
  }
}

const SHOP_HEADER_DEFAULTS = {
  shop_title: '惠来县佳津调味食品商行销售单',
  shop_tel: '订货电话：6516898 6516358 传真6513635 手机：13500164089',
  shop_simple_title: '销售单',
  shop_simple_tel: '订货电话：13500164089',
  shop_normal_title: '销售单',
  shop_normal_tel: '13500164089',
  shop_foot_note: '注：货物当面点清，过后概不退补。单据说明（白色：存根联 红色：结算联）',
  shop_return_note: '所有货物：非我方原因，概不退换',
};
// 两种销售单版式：simple = 简版（大标题“销售单”），full = 公司抬头版（带公司名、传真）
const SLIP_VARIANTS = [
  { key: 'simple', id: 'bt-sale-cont-220-simple', label: '普通销售单（无条形码）', short: '普通销售单' },
  { key: 'full', id: 'bt-sale-cont-220', label: '公司抬头版 · 带公司名与条形码', short: '公司抬头版' },
];
const SLIP_VARIANT_PREF_KEY = 'daju.print.slipVariant';

function preferredSlipVariant() {
  try {
    const v = localStorage.getItem(SLIP_VARIANT_PREF_KEY);
    if (v === 'simple' || v === 'full') return v;
  } catch (err) { /* ignore */ }
  return 'simple';
}

function rememberSlipVariant(v) {
  try { localStorage.setItem(SLIP_VARIANT_PREF_KEY, v); } catch (err) { /* ignore */ }
  if (typeof hostRefForSlipPref !== 'undefined' && hostRefForSlipPref) {
    hostRefForSlipPref.action('save_app_settings', {
      settings: { preferred_slip_template: v },
      request_id: (hostRefForSlipPref.uuid && hostRefForSlipPref.uuid()) || ('sv-' + Date.now()),
    }).catch(() => {});
  }
}
let hostRefForSlipPref = null;
const SHOP_HEADER_KEYS = Object.keys(SHOP_HEADER_DEFAULTS);
let shopHeaderCache = null;

function loadShopHeaderLocal() {
  if (shopHeaderCache) return shopHeaderCache;
  const out = Object.assign({}, SHOP_HEADER_DEFAULTS);
  try {
    const raw = JSON.parse(localStorage.getItem('daju.print.shopHeader') || '{}');
    for (const k of SHOP_HEADER_KEYS) if (typeof raw[k] === 'string' && raw[k].trim()) out[k] = raw[k].trim();
  } catch (err) { /* ignore */ }
  shopHeaderCache = out;
  return out;
}

async function loadShopHeader(host) {
  loadShopHeaderLocal();
  if (host && typeof host.action === 'function') {
    try {
      const res = await host.action('get_app_settings', { keys: [...SHOP_HEADER_KEYS, 'qr_base_url'] });
      const st = (res && res.data && res.data.settings) || {};
      let changed = false;
      if (Object.prototype.hasOwnProperty.call(st, 'qr_base_url') && typeof st.qr_base_url === 'string') {
        setQrBaseUrlCache(st.qr_base_url);
      }
      for (const k of SHOP_HEADER_KEYS) {
        if (typeof st[k] === 'string' && st[k].trim() && shopHeaderCache[k] !== st[k].trim()) {
          shopHeaderCache[k] = st[k].trim();
          changed = true;
        }
      }
      if (changed) {
        try { localStorage.setItem('daju.print.shopHeader', JSON.stringify(shopHeaderCache)); } catch (err) { /* ignore */ }
      }
    } catch (err) { /* local cache still works */ }
  }
  return shopHeaderCache;
}

async function saveShopHeader(values, host) {
  const cur = loadShopHeaderLocal();
  for (const k of SHOP_HEADER_KEYS) {
    if (typeof values[k] === 'string' && values[k].trim()) cur[k] = values[k].trim();
  }
  shopHeaderCache = cur;
  try { localStorage.setItem('daju.print.shopHeader', JSON.stringify(cur)); } catch (err) { /* ignore */ }
  if (host && typeof host.action === 'function') {
    await host.action('save_app_settings', {
      settings: Object.assign({}, cur),
      request_id: (host.uuid && host.uuid()) || ('sh-' + Date.now()),
    });
  }
  return cur;
}

function rememberPaper(paperType, host) {
  paperPrefFallback = paperType;
  try {
    localStorage.setItem(PAPER_PREF_KEY, paperType);
  } catch (err) {
    // Storage unavailable: the choice only lasts for this page session.
  }
  if (host && typeof host.action === 'function') {
    host.action('save_app_settings', {
      settings: { preferred_paper: paperType },
      request_id: (host.uuid && host.uuid()) || ('pp-' + Date.now()),
    }).catch(() => { /* local fallback still works offline */ });
  }
}

async function hydratePaperFromServer(host) {
  if (!host || typeof host.action !== 'function') return;
  try {
    const res = await host.action('get_app_settings', { keys: ['preferred_paper'] });
    const v = res && res.data && res.data.settings && res.data.settings.preferred_paper;
    if (v && PAPER_CHOICES.some(([k]) => k === v) && !isReceiptPaper(v)) {
      paperPrefFallback = v;
      try { localStorage.setItem(PAPER_PREF_KEY, v); } catch (err) { /* ignore */ }
    } else if (isReceiptPaper(v) || !v) {
      // 历史库或本地误存了小票纸型：纠正为送货销售单默认纸型并写回服务端
      paperPrefFallback = DEFAULT_PAPER_TYPE;
      try { localStorage.setItem(PAPER_PREF_KEY, DEFAULT_PAPER_TYPE); } catch (err) { /* ignore */ }
      rememberPaper(DEFAULT_PAPER_TYPE, host);
    }
  } catch (err) { /* server preference optional */ }
}

function el(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') n.className = v;
      else if (k === 'text') n.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(n.style, v);
      else if (k.startsWith('on') && typeof v === 'function') n.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'checked') n.checked = !!v;
      else if (k === 'value') n.value = v;
      else if (k === 'disabled') n.disabled = !!v;
      else n.setAttribute(k, v);
    }
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
  }
  return n;
}

export function register(host) {
  if (!host || typeof host.addView !== 'function') throw new Error('printing.register 需要有效的 host');
  if (register._done) return;
  register._done = true;
  ensureStyles(document);
  ensureEngineScripts().catch((err) => console.warn('[printing] 引擎脚本预加载失败：', err));

  const center = createPrintCenter(host, ensureEngineScripts);
  const designers = new Map(); // host-root -> { controller, cleanup, dirtyHostRoot }

  host.addView({
    id: 'print-center',
    title: '打印中心',
    icon: 'doc',
    canLeave: () => center.canLeave(),
    mount: (root, params) => {
      return center.mount(root, params || {});
    },
  });

  host.addDocumentAction({
    id: 'print-preview',
    title: '打印',
    run: (documentId) => {
      return center.openPrint({ documentIds: [documentId] });
    },
  });

  window.DajuPrinting = { register, center, openPrint: (params) => center.openPrint(params) };
}

function createPrintCenter(host, readyPromiseFactory) {
  hostRefForSlipPref = host;
  let rootEl = null;
  let shellBody = null;
  let tabsEl = null;
  let tabButtons = {};
  let currentTab = 'print'; // 'print' | 'library' | 'design' | 'calibration'
  let engineReady = null;

  // Persistent state preserved across params updates & background refresh
  const state = {
    templates: [],
    defaults: [],
    profiles: [],
    fieldsMeta: null,
    selectedDocIds: [],
    docPayloads: [],
    selectedTemplateId: '',
    copyLabel: '客户联',
    copies: 1,
    partnerFilterId: '',
    dedupeSelected: true,
    sortOrder: 'selected',
    designerInstance: null,
    designerOwnerDocKey: '',
    designDraftTemplate: null,
    designTemplateItem: null,
    activeDesignRoot: null,
    lastPreviewResults: [],
    lastGroupKey: null,
    qrUrlMap: {},
    previewToken: 0,
  };

  function ensureReady() {
    if (!engineReady) engineReady = readyPromiseFactory().then(() => loadListTemplates());
    return engineReady;
  }

  async function loadListTemplates() {
    try {
      const res = await host.action('list_print_templates', { include_archived: true });
      state.templates = res.data.items || [];
      state.defaults = res.data.defaults || [];
      if (res.data.fields) setFieldsMeta(res.data.fields);
      try {
        try {
        const vr = await host.action('get_app_settings', { keys: ['preferred_slip_template'] });
        const vv = vr && vr.data && vr.data.settings && vr.data.settings.preferred_slip_template;
        if (vv === 'simple' || vv === 'full') { try { localStorage.setItem(SLIP_VARIANT_PREF_KEY, vv); } catch (e) {} }
      } catch (e) {}
      const pr = await host.action('list_print_profiles', {});
        state.profiles = pr.data.items || [];
      } catch (e) { /* profiles non-fatal */ }
    } catch (err) {
      notify('读取打印模板失败：' + err.message, true);
    }
  }

  function notify(msg, isErr) {
    if (typeof host.toast === 'function') host.toast(msg, !!isErr);
  }

  function canLeaveCurrent() {
    if (state.designerInstance && currentTab === 'design' && state.designerInstance.isDirty()) {
      return state.designerInstance.canLeave();
    }
    return true;
  }

  // 宿主切换页面时调用：只有正在「模板设计器」且有未保存修改才拦截
  function canLeave() { return true; }

  function setTab(tab) {
    if (tab !== currentTab && !canLeaveCurrent()) return;
    currentTab = tab;
    updateTabChrome();
    renderBody();
  }

  function mount(root, params) {
    rootEl = root;
    rootEl.classList.add('dpr');
    rootEl.replaceChildren();
    const head = el('div', { class: 'page-head dpr-head' },
      el('div', { class: 'page-title-wrap' },
        el('h1', { class: 'page-title', text: '打印中心' }),
        el('p', { class: 'page-desc', text: '单据预览与打印、模板库、模板设计器与套打校准。打印只读取历史快照，不会改动单据与库存。' }),
      ),
    );
    tabsEl = el('nav', { class: 'tabs dpr-tabs', role: 'tablist', 'aria-label': '打印中心功能标签' });
    buildTabs();
    shellBody = el('div', { class: 'dpr-shell' });
    rootEl.append(head, tabsEl, shellBody);

    const readyP = ensureReady().then(() => hydratePaperFromServer(host)).then(() => loadShopHeader(host)).then(() => loadListTemplates());
    if (params && params.previewPayload && typeof params.previewPayload === 'object') {
      // 开单页「打印预览」：用草稿当前内容试排，不生成单据、不动库存
      state.draftPreviewMode = true;
      state.docPayloads = [params.previewPayload];
      state.selectedDocIds = [];
      state.selectedTemplateId = '';
      currentTab = 'print';
      readyP.then(() => renderBody()).catch((err) => notify(err.message || String(err), true));
      shellBody.appendChild(el('div', { class: 'dpr-card', text: '正在按草稿内容生成打印预览…' }));
    } else if (params && Array.isArray(params.documentIds) && params.documentIds.length) {
      state.draftPreviewMode = false;
      state.selectedDocIds = uniqueStrings(params.documentIds);
      state.selectedTemplateId = '';
      currentTab = 'print';
      readyP.then(() => loadSelectedDocPayloads()).then(() => renderBody()).catch((err) => notify(err.message || String(err), true));
      shellBody.appendChild(el('div', { class: 'dpr-card', text: '正在读取所选单据的历史快照…' }));
    } else {
      // 从导航正常进入打印中心：不沿用上一次的草稿预览内容
      if (state.draftPreviewMode) { state.draftPreviewMode = false; state.docPayloads = []; }
      readyP.then(() => renderBody()).catch((err) => {
        shellBody.replaceChildren(el('div', { class: 'dpr-alert err', text: '打印引擎初始化失败：' + err.message }));
      });
    }
    updateTabChrome();
    renderBody();
    return () => {
      // Do not destroy designer state on simple host tab switch unless remounting params.
    };
  }

  function buildTabs() {
    if (!tabsEl) return;
    tabsEl.replaceChildren();
    tabButtons = {};
    for (const [id, label] of [['print', '单据预览与打印'], ['library', '模板库管理'], ['design', '模板设计器'], ['calibration', '套打校准']]) {
      const b = el('button', { type: 'button', role: 'tab', class: 'dpr-tab', text: label, onclick: () => setTab(id) });
      tabButtons[id] = b;
      tabsEl.appendChild(b);
    }
    tabsEl.addEventListener('keydown', (e) => {
      const ids = ['print', 'library', 'design', 'calibration'];
      const idx = ids.indexOf(currentTab);
      let next = null;
      if (e.key === 'ArrowRight') next = ids[(idx + 1) % ids.length];
      else if (e.key === 'ArrowLeft') next = ids[(idx - 1 + ids.length) % ids.length];
      else if (e.key === 'Home') next = ids[0];
      else if (e.key === 'End') next = ids[ids.length - 1];
      if (!next) return;
      e.preventDefault();
      if (next !== currentTab) setTab(next);
      const btn = tabButtons[next];
      if (btn) btn.focus();
    });
    updateTabChrome();
  }

  function updateTabChrome() {
    Object.entries(tabButtons || {}).forEach(([id, b]) => {
      const on = currentTab === id;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
      b.tabIndex = on ? 0 : -1;
    });
  }
  function renderBody() {
    if (!shellBody) return;
    if (currentTab === 'print') renderPrintTab();
    else if (currentTab === 'library') renderLibraryTab();
    else if (currentTab === 'design') renderDesignTab();
    else if (currentTab === 'calibration') renderCalibrationTab();
  }

  // =====================================================================
  // TAB 1: 单据预览与打印（支持单张与批量、去重、排序、每单页数、纸型分组）
  // =====================================================================
  async function loadQrUrlsForTab() {
    const ids = state.docPayloads.map((p) => p.id).filter(Boolean);
    if (!ids.length) return;
    try {
      const res = await host.action('get_print_qr_urls', { ids, origin: effectiveQrOrigin() });
      const urls = (res && res.data && res.data.urls) || {};
      state.qrUrlMap = Object.assign({}, state.qrUrlMap, urls);
      for (const p of state.docPayloads) if (urls[p.id]) p.qr_url = urls[p.id];
    } catch (err) { /* ignore */ }
  }

  function renderPrintTab() {
    loadQrUrlsForTab().catch(() => {});
    if (!state.templates.length) {
      shellBody.replaceChildren(el('div', { class: 'dpr-card', text: '模板加载中…' }));
      return;
    }
    const wrap = el('div', { class: 'dpr-preview-grid' });
    const left = el('div', { class: 'dpr-card dpr-left-card' });
    const right = el('div', { class: 'dpr-preview-right' });

    // --- 左栏：只放 选单 / 模板 / 联次 / 份数 ---
    left.appendChild(el('div', { class: 'dpr-sec-title', text: '选单' }));

    // Pick from recent docs
    const allDocs = (host.getState && host.getState().documents) || [];
    const pickerSelect = el('select', { 'aria-label': '从单据中心添加单据' },
      el('option', { value: '', text: allDocs.length ? '＋ 从单据中心添加单据…（共 ' + allDocs.length + ' 张）' : '账本中暂无已过账单据' }),
    );
    for (const d of allDocs.slice(0, 120)) {
      pickerSelect.appendChild(el('option', { value: d.id, text: d.id + ' · ' + fmtKind(d.kind) + ' · ' + (d.partner || '') + ' · ' + fmtCents(d.total_cents) }));
    }
    pickerSelect.addEventListener('change', async () => {
      const id = pickerSelect.value;
      if (!id) return;
      pickerSelect.value = '';
      if (!state.selectedDocIds.includes(id)) {
        state.selectedDocIds.push(id);
        await loadSelectedDocPayloads();
      }
      renderPrintTab();
    });
    left.appendChild(pickerSelect);

    const docActions = el('div', { class: 'dpr-doc-actions' },
      el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '使用本地样张', onclick: () => {
        state.selectedDocIds = [];
        state.docPayloads = [];
        renderPrintTab();
      } }),
      el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '清空所选', onclick: () => {
        state.selectedDocIds = []; state.docPayloads = []; renderPrintTab();
      } }),
      el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '单据全选(前20)', onclick: async () => {
        state.selectedDocIds = allDocs.slice(0, 20).map((d) => d.id);
        await loadSelectedDocPayloads();
        renderPrintTab();
      } }),
    );
    left.appendChild(docActions);

    // Selected doc list with remove/reorder
    const listBox = el('div', { class: 'dpr-doc-list' });
    if (!state.docPayloads.length) {
      listBox.appendChild(el('div', { class: 'dpr-sub', text: '当前使用本地样张（标注「样张 · 不入账」）。添加真实单据后读取历史成交快照。' }));
    } else {
      state.docPayloads.forEach((p, idx) => {
        const moveBtn = el('div', { class: 'dpr-doc-move' },
          el('button', { type: 'button', class: 'icon-btn icon-btn-xs', text: '↑', title: '上移', 'aria-label': '上移 ' + p.id, disabled: idx === 0, onclick: () => moveDoc(idx, -1) }),
          el('button', { type: 'button', class: 'icon-btn icon-btn-xs', text: '↓', title: '下移', 'aria-label': '下移 ' + p.id, disabled: idx === state.docPayloads.length - 1, onclick: () => moveDoc(idx, 1) }),
        );
        listBox.appendChild(el('div', { class: 'dpr-doc-row' },
          el('div', { class: 'dpr-doc-row-main', title: p.id },
            el('div', { text: (idx + 1) + '. ' + p.id }),
            el('div', { class: 'dpr-sub', text: fmtKind(p.kind) + ' · ' + (p.partner || '') + ' · ' + fmtCents(p.total_cents) }),
          ),
          moveBtn,
          el('button', { type: 'button', class: 'icon-btn icon-btn-xs', text: '×', title: '移除', 'aria-label': '移除 ' + p.id, onclick: () => {
            state.selectedDocIds = state.selectedDocIds.filter((id) => id !== p.id);
            state.docPayloads = state.docPayloads.filter((x) => x.id !== p.id);
            renderPrintTab();
          } }),
        ));
      });
    }
    left.appendChild(el('div', { class: 'dpr-sub', text: '已选 ' + state.selectedDocIds.length + ' 张单据' }));
    left.appendChild(listBox);

    // Template selector (custom styled picker)
    const selectedTemplate = findSelectedTemplateObject();
    const tplPicker = createTemplatePicker(() => renderPrintTab());

    // Copy label & copies
    const { copySel, copiesInp } = buildCopyControls(() => renderPrintTab());
    const paperSel = buildPaperSelect(() => renderPrintTab());

    const defHint = !state.selectedTemplateId && selectedTemplate
      ? el('div', { class: 'dpr-sub' }, '默认纸型为「' + shortPaperLabel(preferredPaper()) + '」，默认模板在「模板库管理」里可改。')
      : el('div', { class: 'dpr-sub' }, '已手动指定模板，仅本次预览打印使用。');

    left.append(
      el('div', { class: 'dpr-left-sec' },
        el('div', { class: 'dpr-sec-title', text: '模板' }),
        tplPicker.root,
        defHint,
      ),
      el('div', { class: 'dpr-left-sec' },
        el('div', { class: 'dpr-sec-title', text: '纸型与联次' }),
        el('div', { class: 'dpr-field' }, el('label', { text: '默认纸型（自动匹配用）' }), paperSel),
        el('div', { class: 'dpr-insp-grid', style: { marginTop: '6px' } },
          el('div', { class: 'dpr-field' }, el('label', { text: '联次' }), copySel),
          el('div', { class: 'dpr-field' }, el('label', { text: '每单份数（1–10）' }), copiesInp),
        ),
      ),
    );

    // Right side rendered async below
    wrap.append(left, right);
    shellBody.replaceChildren(wrap);
    renderPreviewRight(right).catch((err) => {
      right.replaceChildren(el('div', { class: 'dpr-alert err', text: '预览排版失败：' + (err.message || err) }));
    });
  }
  function findSelectedTemplateObject() {
    const selected = state.templates.find((t) => t.id === state.selectedTemplateId && !t.archived);
    if (selected) return selected;
    const firstPayload = state.docPayloads[0];
    const kind = firstPayload ? firstPayload.kind : 'sale';
    // Match default resolution client-side display (server resolution also used on apply)
    const cl = state.copyLabel || '';
    const pp = preferredPaper();
    const defRow = state.defaults.find((d) => d.kind === kind && d.copy_label === cl && d.paper_type === pp && !d.partner_id);
    if (defRow) {
      const dt = state.templates.find((t) => t.id === defRow.template_id && !t.archived);
      if (dt) return dt;
    }
    return state.templates.find((t) => !t.archived && t.kind === kind && t.paper_type === pp)
      || state.templates.find((t) => !t.archived && t.kind === kind && t.paper_type === 'A4')
      || state.templates.find((t) => !t.archived);
  }

  async function applyDefaultsPerDoc() {
    // For mixed kinds, we'll compute per-doc template at render time; clear explicit template override
    state.selectedTemplateId = '';
    notify('已切换为按单据类型 + 纸型 + 联次匹配默认模板');
  }

  async function loadSelectedDocPayloads() {
    if (!state.selectedDocIds.length) { state.docPayloads = []; return; }
    try {
      const res = await host.action('get_batch_print_payload', { ids: state.selectedDocIds, unique_only: state.dedupeSelected });
      const byId = new Map((res.data.items || []).map((x) => [x.id, x]));
      const ordered = [];
      const seen = new Set();
      for (const id of state.selectedDocIds) {
        if (seen.has(id)) continue;
        seen.add(id);
        if (byId.has(id)) ordered.push(byId.get(id));
      }
      state.docPayloads = ordered;
      state.selectedDocIds = Array.from(seen);
      if (res.data.errors && res.data.errors.length) {
        notify(res.data.errors.length + ' 张单据读取失败：' + res.data.errors.map((e) => e.id).join(', '), true);
      }
    } catch (err) {
      notify('批量读取单据失败：' + err.message, true);
    }
  }

  function moveDoc(idx, delta) {
    const arr = state.docPayloads;
    const j = idx + delta;
    if (j < 0 || j >= arr.length) return;
    const tmp = arr[idx]; arr[idx] = arr[j]; arr[j] = tmp;
    state.selectedDocIds = arr.map((d) => d.id);
    renderPrintTab();
  }

  async function resolveTemplateForPayload(payload, explicitTemplate) {
    if (explicitTemplate) return { item: explicitTemplate, source: 'explicit', copyLabel: state.copyLabel };
    try {
      const res = await host.action('resolve_print_template', {
        kind: payload.kind,
        paper_type: preferredPaper(),
        copy_label: state.copyLabel || '',
        partner_id: payload.partner_id || '',
      });
      return { item: res.data.item, source: res.data.source, copyLabel: state.copyLabel };
    } catch (err) {
      return { item: findSelectedTemplateObject(), source: 'fallback', copyLabel: state.copyLabel };
    }
  }

  function enrichPayloadForSlip(payload) {
    if (!payload || typeof payload !== 'object') return payload;
    const out = Object.assign({}, payload);
    if (!Array.isArray(out.lines)) out.lines = [];
    const prods = ((host.getState && host.getState().products) || []);
    const bySku = new Map(prods.map((x) => [x.sku, x]));
    out.lines = out.lines.map((ln) => {
      if (!ln) return ln;
      const pr = bySku.get(ln.sku) || {};
      return Object.assign({}, ln, {
        barcode: ln.barcode || pr.barcode || '',
        spec: ln.spec || pr.spec || '',
        line_note: ln.line_note || ln.note || '',
      });
    });
    if (out.qty_total === undefined || out.qty_total === null) {
      out.qty_total = out.lines.reduce((a, l) => a + (Number(l && l.quantity) || 0), 0);
    }
    const sh = loadShopHeaderLocal();
    for (const k of SHOP_HEADER_KEYS) if (!out[k]) out[k] = sh[k];
    if (!out.maker) {
      const u = (host.getState && host.getState().user) || null;
      out.maker = (u && String(u.display_name || '').trim()) || '管理员';
    }
    return out;
  }

  async function renderPreviewRight(container, opts) {
    opts = opts || {};
    const E = window.DajuPrintEngine;
    const token = ++state.previewToken;
    const explicitTpl = state.selectedTemplateId ? state.templates.find((t) => t.id === state.selectedTemplateId) : null;
    const isSample = state.docPayloads.length === 0;
    const sampleKind = explicitTpl ? explicitTpl.kind : 'sale';
    const sampleVariant = isSample ? (state.sampleVariant || 'multi') : '';
    const payloads = isSample ? [buildSamplePayload(sampleKind, sampleVariant)] : state.docPayloads;

    // Resolve job list: (payload, template, copyLabel, jobIndex)
    const jobs = [];
    for (let di = 0; di < payloads.length; di++) {
      const p = enrichPayloadForSlip(payloads[di]);
      const rt = await resolveTemplateForPayload(p, explicitTpl);
      if (!rt.item) continue;
      const qrCandidate = p.qr_url || state.qrUrlMap[p.id] || state.qrUrlMap[p.doc_no] || '';
      const hasValidQr = /^https?:\/\//i.test(qrCandidate);
      const withQr = Object.assign({}, p, { qr_url: hasValidQr ? qrCandidate : '', _no_qr: !hasValidQr });
      jobs.push({ payload: withQr, tplItem: rt.item, source: rt.source, kind: rt.item.kind });
    }
    if (token !== state.previewToken) return null;

    container.replaceChildren();

    if (state.draftPreviewMode) {
      container.appendChild(el('div', {
        class: opts.inModal ? 'dpr-draft-strip' : 'dpr-alert info',
        text: opts.inModal
          ? '草稿预览（未过账，不落单据、不动库存），过账后单号正式写入'
          : '未过账草稿预览：这里只按当前填写内容预览打印排版，不会生成单据或库存流水；单号与制单人在审核过账时正式写入。',
      }));
    }

    // Sample variant selector banner
    if (isSample) {
      const activeVariant = state.sampleVariant || 'multi';
      const variantBtn = (val, label) => el('button', {
        type: 'button',
        class: 'btn btn-sm' + (activeVariant === val ? ' btn-accent-soft' : ' btn-secondary'),
        text: label,
        'aria-pressed': activeVariant === val ? 'true' : 'false',
        onclick: () => { state.sampleVariant = val; if (opts.refresh) opts.refresh(); else renderPrintTab(); },
      });
      const bar = el('div', { class: 'dpr-group-banner' },
        el('span', { text: '当前为本地样张预览（标注「样张 · 不入账」，绝不生成业务单据或库存流水）' }),
        el('div', { style: { display: 'flex', gap: '5px', flexWrap: 'wrap' } },
          variantBtn('one', '1行'),
          variantBtn('multi', '常规多行'),
          variantBtn('51', '多页 51 行'),
          variantBtn('long', '超长中文'),
        ),
      );
      container.appendChild(bar);
    }

    // Group jobs by paper group key + orientation
    const jobGroups = groupByPaper(jobs.map((j) => ({ template: j.tplItem.template }))).map((g) => {
      const ids = new Set(g.items.map((it) => it.template));
      return { info: g.info, jobs: jobs.filter((j) => ids.has(j.tplItem.template)) };
    });

    const totalPagesApprox = jobs.length; // actual computed below

    // Compute all layouts
    const groupResults = [];
    let allErrors = [];
    for (const g of jobGroups) {
      const pagesOut = []; // array of {layout, tplItem, docId, copyLabel, copyIndex}
      let groupPagesTotal = 0;
      for (const j of g.jobs) {
        const tpl = JSON.parse(JSON.stringify(j.tplItem.template));
        if (!showQrEnabled() || j.payload._no_qr) {
          tpl.elements = (tpl.elements || []).filter((e) => e.type !== 'qrcode' && e.id !== 'qr_cap');
        }
        // Apply selected copy label override (for client binding display) without mutating stored template
        tpl.paper.copy_label = state.copyLabel || tpl.paper.copy_label || '';
        for (let c = 0; c < state.copies; c++) {
          const clabel = state.copyLabel || tpl.paper.copy_label || '';
          const lr = await E.layoutDocument(tpl, j.payload, { copy_label: clabel, barcodeApi: window.DajuPrintBarcode });
          lr.template = tpl;
          groupPagesTotal += lr.pages.length;
          pagesOut.push({ layout: lr, tplItem: j.tplItem, docId: j.payload.id, copyLabel: clabel, copyIndex: c + 1, jobKind: j.kind, source: j.source });
          for (const w of lr.warnings) allErrors.push({ type: 'warn', text: j.payload.id + '（' + clabel + ' 第' + (c + 1) + '份）：' + w });
          for (const e of lr.errors) allErrors.push({ type: 'err', text: j.payload.id + '（' + clabel + ' 第' + (c + 1) + '份）：' + e });
        }
      }
      groupResults.push({ info: g.info, pagesOut, groupPagesTotal });
    }
    if (token !== state.previewToken) return null;
    state.lastPreviewResults = groupResults;
    state.lastGroupKey = jobGroups.map((g) => g.key).join(';;');

    // Show group banners & individual group print buttons
    groupResults.forEach((gr, gIdx) => {
      const docSummaries = gr.pagesOut.filter((p) => p.copyIndex === 1).map((p) => p.docId + '(' + p.layout.pages.length + '页)').join('、');
      // Label the form by its real geometry: continuous forms such as 220×140 are landscape even
      // though templates store orientation "portrait" next to explicit width/height.
      const gOrient = Number(gr.info.width_mm) > Number(gr.info.height_mm) ? '横向' : '纵向';
      const gTitle = '纸型 ' + gr.info.paper_type + ' · ' + gr.info.width_mm + '×' + gr.info.height_mm + ' mm（' + gOrient + '）';
      const banner = el('div', { class: 'dpr-group-banner' },
        el('div', {},
          el('div', { style: { fontWeight: '700' }, text: (groupResults.length > 1 ? '分组 ' + (gIdx + 1) + '/' + groupResults.length + '：' : '') + gTitle + ' · 共 ' + gr.groupPagesTotal + ' 页（含份数）' }),
          el('div', { class: 'dpr-sub', text: '明细范围：' + (docSummaries || '—') }),
          String(gr.info.paper_type || '').startsWith('CONT-') ? el('div', { class: 'dpr-alert info', style: { marginTop: '4px' }, text: '针式打印：对话框里选针式机和 ' + gr.info.width_mm + '×' + gr.info.height_mm + ' mm（' + gOrient + '）纸张，缩放 100%，关闭页眉页脚；用多联无碳复写纸时「每单份数」填 1，所有联一次打齐。' }) : null,
        ),
        el('div', { style: { display: 'flex', gap: '6px', flexWrap: 'wrap' } },
          opts.inModal && groupResults.length === 1 ? null : el('button', { type: 'button', class: 'btn btn-sm', text: '系统浏览器打开 / 存 PDF', onclick: () => openGroupInBrowser(gr, gIdx) }),
          opts.inModal && groupResults.length === 1 ? null : el('button', { type: 'button', class: 'btn btn-primary btn-sm', text: '打印本组（调起系统打印）', onclick: () => triggerPrintGroup(gr, gIdx, banner) }),
          opts.inModal && groupResults.length === 1 ? el('span', { class: 'dpr-sub', text: '右上角「打印」即可直接调起系统打印' }) : null,
        ),
      );
      container.appendChild(banner);
    });

    if (allErrors.length) {
      container.appendChild(el('div', { class: 'dpr-alert ' + (allErrors.some((e) => e.type === 'err') ? 'err' : 'warn'), text: allErrors.slice(0, 8).map((e) => (e.type === 'err' ? '【错误】' : '【提示】') + e.text).join('\n') }));
    }

    // 套打偏移不在这里调：只留一个去「套打校准」的入口
    let profBar = null;
    if (!opts.hideProfBar) {
      const profiles = state.profiles || [];
      profBar = el('div', { class: 'dpr-card dpr-cal-link' },
        el('span', { text: '打印位置有偏差？' }),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '去套打校准', onclick: () => {
          if (opts.onGoCalibration) { opts.onGoCalibration(); return; }
          setTab('calibration');
        } }),
        el('span', { class: 'dpr-sub', text: profiles.length ? '已保存 ' + profiles.length + ' 套校准配置，在「套打校准」里调整偏移。' : '还没有保存的校准配置，首次使用请先校准。' }),
      );
    }
    let currentOffsetX = 0, currentOffsetY = 0;

    // Stage (render all groups' pages)
    const stage = el('div', { class: 'dpr-preview-stage' + (opts.inModal ? ' dpr-preview-stage-modal' : '') });
    container.append(stage);

    const fitNodes = [];
    function renderStageDom() {
      stage.replaceChildren();
      fitNodes.length = 0;
      for (const gr of groupResults) {
        for (const item of gr.pagesOut) {
          for (const pl of item.layout.pages) {
            const pg = E.renderPageNode(item.layout, pl, { template: item.layout.template, offsetXmm: currentOffsetX, offsetYmm: currentOffsetY, copy_label: item.copyLabel });
            if (opts.inModal) {
              const scaler = el('div', { class: 'dpr-page-scaler' }, pg);
              const box = el('div', { class: 'dpr-page-fit' }, scaler);
              stage.appendChild(box);
              fitNodes.push({ box, scaler, wMm: Number(item.layout.paper.width_mm) || Number(gr.info.width_mm) || 210, hMm: Number(item.layout.paper.height_mm) || Number(gr.info.height_mm) || 297 });
            } else {
              stage.appendChild(pg);
            }
          }
        }
      }
      if (opts.inModal) fitModalPages(stage, fitNodes);
    }
    // Render stage with profiles offset default if saved profile matches
    state.lastOffsetX = currentOffsetX;
    state.lastOffsetY = currentOffsetY;
    renderStageDom();
    if (profBar) container.insertBefore(profBar, stage);
    return groupResults;
  }

  function fitModalPages(stage, fitNodes) {
    if (!stage || !stage.isConnected || !fitNodes.length) return;
    const availW = Math.max(260, stage.clientWidth - 56);
    const availH = Math.max(220, stage.clientHeight - 56);
    const mmToPx = 96 / 25.4;
    for (const n of fitNodes) {
      const wPx = n.wMm * mmToPx, hPx = n.hMm * mmToPx;
      const scale = fitNodes.length === 1
        ? Math.min(availW / wPx, availH / hPx, 1.65)
        : Math.min(availW / wPx, 1.15);
      n.scaler.style.width = wPx + 'px';
      n.scaler.style.height = hPx + 'px';
      n.scaler.style.transform = 'scale(' + scale.toFixed(4) + ')';
      n.box.style.width = (wPx * scale).toFixed(1) + 'px';
      n.box.style.height = (hPx * scale).toFixed(1) + 'px';
    }
  }

  function buildPaperSelect(onChange) {
    const sel = el('select', { class: 'dpr-select', 'aria-label': '默认纸型' });
    for (const [k] of PAPER_CHOICES.filter(([k]) => !isReceiptPaper(k))) sel.appendChild(el('option', { value: k, text: shortPaperLabel(k) }));
    sel.value = preferredPaper();
    sel.addEventListener('change', () => { rememberPaper(sel.value, host); onChange(); });
    return sel;
  }

  function buildCopyControls(onChange) {
    const selectedTemplate = findSelectedTemplateObject();
    const copySel = el('select', { class: 'dpr-select', 'aria-label': '联次' });
    const copyOpts = ['客户联', '仓库联', '财务联', '存根联', '供应商联', '库管联', '验收联', '司机联', '送货联', ''];
    const baseCopies = Array.from(new Set([...(selectedTemplate && selectedTemplate.copy_label ? [selectedTemplate.copy_label] : []), ...copyOpts]));
    for (const c of baseCopies) copySel.appendChild(el('option', { value: c, text: c || '（默认/无联次）' }));
    if (!baseCopies.includes(state.copyLabel)) copySel.appendChild(el('option', { value: state.copyLabel, text: state.copyLabel }));
    copySel.value = state.copyLabel;
    copySel.addEventListener('change', () => { state.copyLabel = copySel.value; onChange(); });

    const copiesInp = el('input', { type: 'number', min: '1', max: '10', value: String(state.copies), 'aria-label': '每单份数', class: 'dpr-copies-input' });
    copiesInp.addEventListener('change', () => {
      state.copies = Math.max(1, Math.min(10, parseInt(copiesInp.value || '1', 10) || 1));
      copiesInp.value = String(state.copies);
      onChange();
    });
    return { copySel, copiesInp };
  }

  // 自定义模板下拉：分组 + 徽章标签 + 搜索，替代又长又挤的原生 select
  function createTemplatePicker(onChange) {
    const root = el('div', { class: 'dpr-tpicker' });
    const btn = el('button', { type: 'button', class: 'dpr-tpicker-btn', 'aria-label': '打印模板', 'aria-haspopup': 'listbox', 'aria-expanded': 'false' });
    const panel = el('div', { class: 'dpr-tpicker-panel', role: 'listbox', 'aria-label': '选择打印模板', hidden: true });
    root.append(btn, panel);
    let open = false;
    let query = '';

    const onDocDown = (e) => { if (open && !root.contains(e.target)) setOpen(false); };

    function setOpen(v) {
      if (open === v) return;
      open = v;
      panel.hidden = !v;
      btn.setAttribute('aria-expanded', String(v));
      root.classList.toggle('is-open', v);
      if (v) {
        renderPanel();
        document.addEventListener('mousedown', onDocDown, true);
        setTimeout(() => { const s = panel.querySelector('input'); if (s && root.isConnected) s.focus(); }, 0);
      } else {
        document.removeEventListener('mousedown', onDocDown, true);
      }
    }

    function pick(id) {
      state.selectedTemplateId = id;
      setOpen(false);
      renderBtn();
      onChange();
    }

    function primaryKindOf() {
      const kinds = Array.from(new Set(state.docPayloads.map((d) => d.kind)));
      return kinds.length === 1 ? kinds[0] : null;
    }

    function renderBtn() {
      const sel = findSelectedTemplateObject();
      const title = sel ? sel.name : '暂无可用模板';
      const metaPaper = sel ? shortPaperLabel(sel.paper_type) : '';
      btn.replaceChildren(
        el('span', { class: 'dpr-tpicker-text' },
          el('span', { class: 'dpr-tpicker-title', text: title }),
          el('span', { class: 'dpr-tpicker-meta' },
            metaPaper ? el('span', { class: 'dpr-pill dpr-pill-paper', text: metaPaper }) : null,
            el('span', { class: 'dpr-tpicker-mode', text: state.selectedTemplateId ? '已指定模板' : '默认匹配' })),
        ),
        el('span', { class: 'dpr-tpicker-chevron', 'aria-hidden': 'true' }),
      );
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('width', '14'); svg.setAttribute('height', '14');
      svg.setAttribute('viewBox', '0 0 16 16'); svg.setAttribute('fill', 'none');
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', 'M4 6l4 4 4-4');
      path.setAttribute('stroke', 'currentColor'); path.setAttribute('stroke-width', '1.6');
      path.setAttribute('stroke-linecap', 'round'); path.setAttribute('stroke-linejoin', 'round');
      svg.appendChild(path);
      btn.querySelector('.dpr-tpicker-chevron').appendChild(svg);
    }

    function renderPanel() {
      panel.replaceChildren();
      const searchWrap = el('div', { class: 'dpr-tpicker-search' });
      const search = el('input', { type: 'search', placeholder: '搜索模板名称或纸型…', value: query, 'aria-label': '搜索模板' });
      search.addEventListener('input', () => { query = search.value; renderPanelItems(listWrap); });
      search.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); const first = listWrap.querySelector('.dpr-tpicker-item'); if (first) first.focus(); }
        if (e.key === 'Enter') {
          const active = listWrap.querySelector('.dpr-tpicker-item.is-active') || listWrap.querySelectorAll('.dpr-tpicker-item')[1] || listWrap.querySelector('.dpr-tpicker-item');
          if (active) { e.preventDefault(); active.click(); }
        }
      });
      searchWrap.appendChild(search);
      panel.appendChild(searchWrap);

      const listWrap = el('div', { class: 'dpr-tpicker-list' });
      panel.appendChild(listWrap);
      renderPanelItems(listWrap);

      function renderPanelItems(box) {
        box.replaceChildren();
        const primaryKind = primaryKindOf();
        const effId = state.selectedTemplateId || ((findSelectedTemplateObject() || {}).id || '');
        const qFilter = query.trim().toLowerCase();
        const list = state.templates.filter((t) => !t.archived
          && (!primaryKind || t.kind === primaryKind)
          && (!qFilter || (t.name + ' ' + t.paper_type + ' ' + (t.copy_label || '') + ' ' + t.id).toLowerCase().includes(qFilter)));
        const autoItem = el('div', {
          tabindex: '-1', class: 'dpr-tpicker-item dpr-tpicker-auto' + (!state.selectedTemplateId ? ' is-mode' : ''), role: 'option',
          'aria-selected': String(!state.selectedTemplateId),
          onclick: () => pick(''),
        },
          el('span', { class: 'dpr-tpicker-item-main' },
            el('span', { class: 'dpr-tpicker-item-title', text: '自动匹配默认模板' }),
            el('span', { class: 'dpr-tpicker-item-sub', text: '跟随默认纸型与单据类型自动选择' })),
          el('span', { class: 'dpr-tpicker-check', text: !state.selectedTemplateId ? '✓' : '' }),
        );
        box.appendChild(autoItem);

        const groups = new Map();
        for (const t of list) {
          if (!groups.has(t.paper_type)) groups.set(t.paper_type, []);
          groups.get(t.paper_type).push(t);
        }
        const order = Array.from(groups.keys()).sort((a, b) => {
          const rank = (k) => (k === preferredPaper() ? -1 : (PAPER_CHOICES.findIndex(([pk]) => pk === k) + 1 || 99));
          return rank(a) - rank(b);
        });
        let shown = 0;
        for (const pt of order) {
          const items = groups.get(pt);
          box.appendChild(el('div', { class: 'dpr-tpicker-group', text: shortPaperLabel(pt) + ' · ' + items.length + ' 个模板' }));
          for (const t of items) {
            shown += 1;
            const isActive = t.id === effId;
            box.appendChild(el('div', {
              tabindex: '-1', class: 'dpr-tpicker-item' + (isActive ? ' is-active' : ''), role: 'option', 'aria-selected': String(isActive),
              onclick: () => pick(t.id),
            },
              el('span', { class: 'dpr-tpicker-item-main' },
                el('span', { class: 'dpr-tpicker-item-title', text: t.name }),
                el('span', { class: 'dpr-tpicker-badges' },
                  t.copy_label ? el('span', { class: 'dpr-pill', text: t.copy_label }) : null,
                  el('span', { class: 'dpr-pill dpr-pill-muted', text: t.is_builtin ? '内置' : '自定义' }),
                  (!state.selectedTemplateId && t.id === effId) ? el('span', { class: 'dpr-pill dpr-pill-auto', text: '当前使用' }) : null)),
              el('span', { class: 'dpr-tpicker-check', text: isActive ? '✓' : '' }),
            ));
          }
        }
        if (!shown) box.appendChild(el('div', { class: 'dpr-tpicker-empty', text: '没有匹配的模板' }));
      }
    }

    btn.addEventListener('click', () => setOpen(!open));
    btn.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setOpen(true); }
    });
    renderBtn();
    return {
      root,
      refresh: () => { renderBtn(); if (open) renderPanel(); },
      close: () => setOpen(false),
      isOpen: () => open,
    };
  }

  // ---------------- 就地打印预览弹窗（不跳转页面，打开即看到打印样子） ----------------
  let activePrintModalClose = null;

  // 让就地打印预览弹窗可以按住标题栏拖动（双击标题栏还原居中），方便对照后面的单据/页面
  function enablePrintModalDrag(modal, handle) {
    if (!modal || !handle) return;
    let dx = 0, dy = 0, startX = 0, startY = 0, startDx = 0, startDy = 0, startRect = null, dragging = false;
    const apply = () => { modal.style.transform = (dx || dy) ? 'translate(' + dx + 'px, ' + dy + 'px)' : ''; };
    handle.style.cursor = 'move';
    handle.style.touchAction = 'none';
    handle.title = '按住这里拖动可移动窗口（双击还原）';
    handle.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0) return;
      if (ev.target && ev.target.closest && ev.target.closest('button, input, select, textarea, a, .dpr-tpicker')) return;
      dragging = true;
      startX = ev.clientX; startY = ev.clientY;
      startDx = dx; startDy = dy;
      startRect = modal.getBoundingClientRect();
      try { handle.setPointerCapture(ev.pointerId); } catch (_) { /* ignore */ }
      ev.preventDefault();
    });
    handle.addEventListener('pointermove', (ev) => {
      if (!dragging || !startRect) return;
      const deltaX = ev.clientX - startX;
      const deltaY = ev.clientY - startY;
      let left = startRect.left + deltaX;
      let top = startRect.top + deltaY;
      // 允许移开大部分，但始终至少留 220px 宽 / 70px 高的标题区域在屏幕内，方便拖回来或点关闭
      const minLeft = -(startRect.width - 220);
      const maxLeft = window.innerWidth - 220;
      const maxTop = window.innerHeight - 70;
      left = Math.min(Math.max(left, minLeft), maxLeft);
      top = Math.min(Math.max(top, 0), maxTop);
      dx = startDx + (left - startRect.left);
      dy = startDy + (top - startRect.top);
      apply();
    });
    const endDrag = (ev) => {
      if (!dragging) return;
      dragging = false;
      try { if (ev && ev.pointerId != null) handle.releasePointerCapture(ev.pointerId); } catch (_) { /* ignore */ }
    };
    handle.addEventListener('pointerup', endDrag);
    handle.addEventListener('pointercancel', endDrag);
    handle.addEventListener('dblclick', (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest('button, input, select, textarea, a')) return;
      dx = 0; dy = 0; apply();
    });
  }

  // 批量打印：不弹预览窗口，直接按当前默认模板/纸型排版并调起系统打印
  async function directBatchPrint(params) {
    const ids = uniqueStrings(Array.isArray(params.documentIds) ? params.documentIds : []);
    if (!ids.length) { notify('没有可打印的正式单据', true); return; }
    const snap = {
      selectedDocIds: state.selectedDocIds.slice(),
      docPayloads: state.docPayloads.slice(),
      draftPreviewMode: !!state.draftPreviewMode,
      selectedTemplateId: state.selectedTemplateId,
      copyLabel: state.copyLabel,
      copies: state.copies,
    };
    try {
      await ensureReady();
      loadShopHeaderLocal();
      hydratePaperFromServer(host);
      await loadShopHeader(host);
      await loadListTemplates();

      const res = await host.action('get_batch_print_payload', { ids, unique_only: true });
      const byId = new Map((res.data.items || []).map((x) => [x.id, x]));
      state.docPayloads = ids.map((id) => byId.get(id)).filter(Boolean);
      state.selectedDocIds = state.docPayloads.map((d) => d.id);
      state.draftPreviewMode = false;
      if (!state.docPayloads.length) { notify('未找到可打印的单据内容', true); return; }

      const initVariant = preferredSlipVariant();
      const initVariantTpl = SLIP_VARIANTS.find((v) => v.key === initVariant) || SLIP_VARIANTS[0];
      state.selectedTemplateId = '';
      state.slipVariantKey = initVariant;
      if (state.templates.some((t) => t.id === initVariantTpl.id)) state.selectedTemplateId = initVariantTpl.id;
      state.copies = 1;
      state.copyLabel = '客户联';

      const qids = state.docPayloads.map((p) => p.id).filter(Boolean);
      if (qids.length) {
        try {
          const qr = await host.action('get_print_qr_urls', { ids: qids, origin: effectiveQrOrigin() });
          const urls = (qr && qr.data && qr.data.urls) || {};
          state.qrUrlMap = Object.assign({}, state.qrUrlMap, urls);
          for (const p of state.docPayloads) if (urls[p.id]) p.qr_url = urls[p.id];
        } catch (err) { /* 二维码非必需 */ }
      }

      const tmp = document.createElement('div');
      const groups = await renderPreviewRight(tmp, { inModal: true, hideProfBar: true });
      const list = (groups || []).filter((g) => g && g.pagesOut && g.pagesOut.length);
      if (!list.length) { notify('没有可打印的页面', true); return; }
      if (list.length > 1) notify('存在 ' + list.length + ' 个纸型分组，将按分组依次调起打印。');
      for (let i = 0; i < list.length; i++) {
        if (i > 0) await new Promise((r) => setTimeout(r, 800));
        await triggerPrintGroup(list[i], i, null);
      }
    } catch (err) {
      notify('批量打印失败：' + ((err && err.message) || String(err)), true);
    } finally {
      Object.assign(state, snap);
    }
  }

  function openPrintModal(params) {
    params = params || {};
    if (typeof activePrintModalClose === 'function') activePrintModalClose();
    if (params.directPrint) {
      directBatchPrint(params);
      return () => {};
    }

    const prevFocus = document.activeElement;
    const snap = {
      selectedDocIds: state.selectedDocIds.slice(),
      docPayloads: state.docPayloads.slice(),
      draftPreviewMode: !!state.draftPreviewMode,
      selectedTemplateId: state.selectedTemplateId,
      copyLabel: state.copyLabel,
      copies: state.copies,
    };
    let closed = false;
    let jumped = false;
    let modalGroups = [];

    const titleId = 'dpr-print-modal-title';
    const back = el('div', { class: 'dpr dpr-modal-backdrop dpr-print-backdrop' });
    const subEl = el('div', { class: 'dpr-print-sub', text: '正在准备打印内容…' });
    const holder = el('div', { class: 'dpr-print-holder' },
      el('div', { class: 'dpr-empty', text: '正在按内容生成打印预览…' }));
    const bodyWrap = el('div', { class: 'dpr-print-body' }, holder);

    const picker = createTemplatePicker(() => { refreshModal().catch(showModalErr); });
    const paperSel = buildPaperSelect(() => { refreshModal().catch(showModalErr); });
    const { copySel, copiesInp } = buildCopyControls(() => { refreshModal().catch(showModalErr); });

    const closeBtn = el('button', { type: 'button', class: 'dpr-print-close', 'aria-label': '关闭打印预览', title: '关闭（Esc）', text: '×', onclick: () => close() });
    const openCenterBtn = el('button', {
      type: 'button', class: 'btn btn-ghost btn-sm', text: '在打印中心打开',
      title: '前往打印中心进行批量选单、模板设计等高级操作',
      onclick: () => {
        const navParams = state.draftPreviewMode && state.docPayloads[0]
          ? { previewPayload: state.docPayloads[0] }
          : { documentIds: state.selectedDocIds.slice() };
        jumped = true;
        close();
        host.openView('print-center', navParams);
      },
    });

    const pdfBtn = el('button', {
      type: 'button', class: 'btn btn-secondary', text: '存 PDF / 浏览器打开', disabled: true,
      onclick: () => {
        const gr = modalGroups[0];
        if (!gr) return;
        if (modalGroups.length > 1) notify('存在多个纸型分组，已打开第 1 组；其余分组请在下方分组条操作。');
        openGroupInBrowser(gr, 0);
      },
    });
    const printBtn = el('button', {
      type: 'button', class: 'btn btn-primary dpr-print-now', text: '打印', disabled: true, 'data-dpr-modal-print': '1',
      onclick: async () => {
        const gr = modalGroups[0];
        if (!gr) { notify('预览尚未生成，请稍候', true); return; }
        if (modalGroups.length > 1) notify('存在多个纸型分组，已调起第 1 组打印，其余分组请在下方分组条点「打印本组」。');
        await triggerPrintGroup(gr, 0, null);
      },
    });

    const m = el('div', { class: 'dpr-modal dpr-print-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId },
      el('div', { class: 'dpr-modal-head dpr-print-modal-head' },
        el('div', { class: 'dpr-print-head-text' },
          el('div', { class: 'dpr-print-title', id: titleId, text: '打印预览' }),
          subEl),
        el('div', { class: 'dpr-print-head-actions' }, openCenterBtn, closeBtn)),
      el('div', { class: 'dpr-print-toolbar' },
        el('div', { class: 'dpr-print-tb-item dpr-print-tb-variant' }, el('label', { text: '单据版式' }), buildSlipVariantSelect()),
        el('div', { class: 'dpr-print-tb-item dpr-print-tb-tpl' }, el('label', { text: '模板（高级切换）' }), picker.root),
        el('div', { class: 'dpr-print-tb-item' }, el('label', { text: '纸型' }), paperSel),
        el('div', { class: 'dpr-print-tb-item dpr-print-tb-sm' }, el('label', { text: '联次' }), copySel),
        el('div', { class: 'dpr-print-tb-item dpr-print-tb-copies' }, el('label', { text: '份数' }), copiesInp),
        el('div', { class: 'dpr-print-tb-spacer' }),
        el('label', { class: 'dpr-qr-check', title: '打印在单据上，手机相机/微信一扫即可查看单据' },
          el('input', { type: 'checkbox', checked: showQrEnabled(), onchange: (e) => { setShowQrEnabled(e.target.checked); refreshModal().catch(showModalErr); } }),
          el('span', { text: '二维码' })),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', 'data-dpr-shop-btn': '1', text: '抬头设置', title: '修改公司名称（单据标题）、订货电话与底部说明文字', onclick: () => openShopHeaderEditor() }),
        pdfBtn, printBtn),
      bodyWrap);
    back.appendChild(m);
    enablePrintModalDrag(m, m.querySelector('.dpr-print-modal-head'));

    function onModalKey(ev) {
      if (ev.key === 'Escape') {
        ev.preventDefault(); ev.stopPropagation();
        if (picker.isOpen()) { picker.close(); return; }
        close();
        return;
      }
      if (ev.key === 'Tab') {
        const list = Array.from(m.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex="0"]')).filter((n) => n.offsetParent !== null);
        if (!list.length) return;
        const first = list[0], last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
      }
    }
    function onWinResize() { fitModalPages(holder.querySelector('.dpr-preview-stage'), collectFitNodes(holder)); }

    back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
    document.body.appendChild(back);
    document.addEventListener('keydown', onModalKey, true);
    window.addEventListener('resize', onWinResize);
    setTimeout(() => { try { closeBtn.focus(); } catch (_) { /* ignore */ } }, 0);

    activePrintModalClose = close;

    function close() {
      if (closed) return;
      closed = true;
      closeShopPanel();
      picker.close();
      document.removeEventListener('keydown', onModalKey, true);
      window.removeEventListener('resize', onWinResize);
      back.remove();
      if (activePrintModalClose === close) activePrintModalClose = null;
      if (!jumped) {
        Object.assign(state, snap);
        if (rootEl && rootEl.isConnected && currentTab === 'print' && shellBody && shellBody.isConnected) renderPrintTab();
      }
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === 'function') {
        try { prevFocus.focus(); } catch (_) { /* ignore */ }
      }
    }

    function showModalErr(err) {
      holder.replaceChildren(el('div', { class: 'dpr-alert err', text: '预览排版失败：' + ((err && err.message) || String(err)) }));
    }

    let shopPanelEl = null;
    function closeShopPanel() {
      if (shopPanelEl) { shopPanelEl.remove(); shopPanelEl = null; }
    }

    async function openMobilePreview() {
      await preloadQrUrls().catch(() => {});
      const first = state.docPayloads[0];
      const url = first ? (first.qr_url || state.qrUrlMap[first.id] || state.qrUrlMap[first.doc_no]) : '';
      if (!url) {
        notify('请先让单据过账或暂存草稿（或在顶部「服务器扫码网址前缀」填好地址保存后重试）', true);
        return;
      }
      const w = window.open(url, '_blank');
      if (!w) notify('浏览器拦截了新窗口，请允许弹出窗口后重试', true);
    }

    function openShopHeaderEditor() {
      if (shopPanelEl) { closeShopPanel(); return; }
      const cur = loadShopHeaderLocal();
      const mkInp = (label, key, multiline) => {
        const inp = el(multiline ? 'textarea' : 'input', { value: cur[key] || '', rows: multiline ? '2' : null, class: multiline ? 'dpr-shop-ta' : '' });
        inp.setAttribute('data-shop-key', key);
        return el('label', { class: 'dpr-shop-field' }, el('span', { text: label }), inp);
      };
      shopPanelEl = el('div', { class: 'dpr-shop-popover' },
        el('div', { class: 'dpr-shop-head' },
          el('strong', { text: '单据抬头与说明设置' }),
          el('button', { type: 'button', class: 'dpr-print-close', style: { width: '26px', height: '26px', minHeight: '26px' }, text: '×', onclick: closeShopPanel })),
        el('div', { class: 'dpr-shop-grid' },
          el('div', { class: 'dpr-shop-group-label', text: '公司抬头版（带公司名版式）' }),
          mkInp('公司名 / 单据标题（显示在顶部正中，可带“销售单”后缀）', 'shop_title'),
          mkInp('订货电话 / 传真 / 手机行', 'shop_tel'),
          el('div', { class: 'dpr-shop-group-label', text: '普通销售单（8列无条码，默认版式）' }),
          mkInp('普通销售单标题（默认“销售单”）', 'shop_normal_title'),
          mkInp('普通销售单订货电话（只填号码即可）', 'shop_normal_tel'),
          el('div', { class: 'dpr-shop-group-label', text: '简版（旧版式）' }),
          mkInp('简版单据标题（默认“销售单”）', 'shop_simple_title'),
          mkInp('简版订货电话行', 'shop_simple_tel'),
          mkInp('底部注脚（联次与退换提示）', 'shop_foot_note', true),
          mkInp('底部左下退换说明', 'shop_return_note'),
          el('div', { class: 'dpr-shop-group-label', text: '手机扫码看单据（二维码里的网址）' }),
          (() => {
            const inp = el('input', { value: getQrBaseUrl() || '', placeholder: '留空=用当前访问地址；部署后填 https://你的域名' });
            inp.setAttribute('data-shop-key', 'qr_base_url');
            inp.setAttribute('data-dpr-qrbase', '1');
            return el('label', { class: 'dpr-shop-field' },
              el('span', { text: '服务器扫码网址前缀（手机扫码直接打开单据网页，无需登录）' }), inp,
              el('small', { class: 'dpr-shop-tip', text: '例如 https://erp.example.com 或 http://服务器IP:端口。二维码会自动拼上 /d/单据安全码，手机相机或微信一扫即可打开单据详情页。' }));
          })(),
          el('div', { class: 'dpr-shop-test-row' },
            el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '预览手机扫码后看到的页面', onclick: () => openMobilePreview() }))),
        el('div', { class: 'dpr-shop-foot' },
          el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '恢复默认文字', onclick: () => {
            for (const k of SHOP_HEADER_KEYS) {
              const inp = shopPanelEl.querySelector('[data-shop-key="' + k + '"]');
              if (inp) inp.value = SHOP_HEADER_DEFAULTS[k];
            }
          } }),
          el('button', { type: 'button', class: 'btn btn-primary btn-sm', text: '保存并刷新预览', onclick: async (ev) => {
            const values = {};
            for (const k of SHOP_HEADER_KEYS) {
              const inp = shopPanelEl.querySelector('[data-shop-key="' + k + '"]');
              values[k] = inp ? inp.value.trim() : '';
            }
            if (!values.shop_title) { notify('公司名 / 单据标题不能为空', true); return; }
            const btn = ev.currentTarget;
            btn.disabled = true; btn.textContent = '保存中…';
            try {
              const qrInp = m.querySelector('[data-dpr-qrbase]');
              const qrBase = qrInp ? qrInp.value.trim().replace(/\/+$/, '') : getQrBaseUrl();
              if (qrBase && !/^https?:\/\//i.test(qrBase)) {
                notify('扫码网址前缀需以 http:// 或 https:// 开头', true);
                btn.disabled = false; btn.textContent = '保存并刷新预览';
                return;
              }
              await saveShopHeader(values, host);
              try {
                await host.action('save_app_settings', { settings: { qr_base_url: qrBase }, request_id: (host.uuid && host.uuid()) || ('qr-' + Date.now()) });
              } catch (err) { /* local cache still applies */ }
              setQrBaseUrlCache(qrBase);
              // Clear cached QR links so new base URL takes effect immediately
              state.qrUrlMap = {};
              for (const pl of state.docPayloads) delete pl.qr_url;
              closeShopPanel();
              await refreshModal();
              notify('抬头设置已保存，预览与打印同步生效');
            } catch (err) {
              closeShopPanel();
              await refreshModal();
              notify('已保存到本机并刷新预览（服务端保存提示：' + (err.message || String(err)) + '）');
            }
          } })));
      m.appendChild(shopPanelEl);
    }

    function buildSlipVariantSelect() {
      const sel = el('select', { class: 'dpr-select', 'aria-label': '单据版式', 'data-dpr-slipsel': '1' });
      for (const v of SLIP_VARIANTS) sel.appendChild(el('option', { value: v.key, text: v.short }));
      sel.value = state.slipVariantKey || preferredSlipVariant();
      sel.addEventListener('change', () => {
        const v = SLIP_VARIANTS.find((x) => x.key === sel.value) || SLIP_VARIANTS[0];
        state.slipVariantKey = v.key;
        rememberSlipVariant(v.key);
        if (state.templates.some((t) => t.id === v.id)) {
          state.selectedTemplateId = v.id;
        } else {
          state.selectedTemplateId = '';
          notify('当前模板库中尚未找到该版式模板，请刷新页面重试', true);
        }
        picker.refresh();
        refreshModal().catch(showModalErr);
      });
      return sel;
    }

    async function preloadQrUrls() {
      const payloads = state.docPayloads.length
        ? state.docPayloads
        : (state.selectedTemplateId ? [buildSamplePayload('sale', 'one')] : []);
      const ids = payloads.map((x) => (x._draft_preview ? (x.doc_no || x.id) : x.id)).filter(Boolean);
      if (!ids.length) return;
      const res = await host.action('get_print_qr_urls', { ids, origin: effectiveQrOrigin() });
      const urls = (res && res.data && res.data.urls) || {};
      for (const [k, v] of Object.entries(urls)) {
        state.qrUrlMap[k] = v;
        for (const p of state.docPayloads) {
          if (p.id === k || p.doc_no === k) p.qr_url = v;
        }
      }
    }

    async function refreshModal() {
      const vSel = m.querySelector('[data-dpr-slipsel]');
      if (vSel) {
        const match = SLIP_VARIANTS.find((v) => v.id === state.selectedTemplateId);
        if (match) { state.slipVariantKey = match.key; vSel.value = match.key; }
      }
      paperSel.value = preferredPaper();
      copySel.value = state.copyLabel;
      copiesInp.value = String(state.copies);
      picker.refresh();
      await preloadQrUrls().catch(() => {});
      const groups = await renderPreviewRight(holder, {
        inModal: true, hideProfBar: true, refresh: refreshModal,
      });
      if (closed) return;
      modalGroups = groups || [];
      pdfBtn.disabled = !modalGroups.length;
      printBtn.disabled = !modalGroups.length;
    }

    (async () => {
      try {
        await ensureReady();
        loadShopHeaderLocal();
        hydratePaperFromServer(host);
        await loadShopHeader(host);
        await loadListTemplates();
        if (closed) return;

        const initVariant = preferredSlipVariant();
        const initVariantTpl = SLIP_VARIANTS.find((v) => v.key === initVariant) || SLIP_VARIANTS[0];
        state.selectedTemplateId = '';
        state.slipVariantKey = initVariant;
        // For sales preview, directly select the chosen 版式 template so dropdown clearly shows it selected
        if (!params.noSlipVariantDefault) {
          const hasSale = params.previewPayload ? params.previewPayload.kind === 'sale' : true;
          if (hasSale && state.templates.some((t) => t.id === initVariantTpl.id)) {
            state.selectedTemplateId = initVariantTpl.id;
          }
        }
        state.copies = 1;
        state.copyLabel = '客户联';

        if (params.previewPayload && typeof params.previewPayload === 'object') {
          state.draftPreviewMode = true;
          state.docPayloads = [params.previewPayload];
          state.selectedDocIds = [];
        } else if (Array.isArray(params.documentIds) && params.documentIds.length) {
          const ids = uniqueStrings(params.documentIds);
          const res = await host.action('get_batch_print_payload', { ids, unique_only: true });
          if (closed) return;
          const byId = new Map((res.data.items || []).map((x) => [x.id, x]));
          state.docPayloads = ids.map((id) => byId.get(id)).filter(Boolean);
          state.selectedDocIds = state.docPayloads.map((d) => d.id);
          state.draftPreviewMode = false;
        } else {
          state.draftPreviewMode = false;
          state.docPayloads = [];
          state.selectedDocIds = [];
        }

        const first = state.docPayloads[0];
        subEl.textContent = first
          ? fmtKind(first.kind) + ' · ' + (first._draft_preview ? '草稿未过账' : ('单号 ' + (first.doc_no || first.id))) + ' · 显示效果即打印效果'
          : '本地样张预览（不入账）';
        await refreshModal();
      } catch (err) {
        if (!closed) showModalErr(err);
      }
    })();

    return close;
  }

  function collectFitNodes(scope) {
    return Array.from(scope.querySelectorAll('.dpr-page-fit')).map((box) => {
      const scaler = box.querySelector('.dpr-page-scaler');
      const pg = box.querySelector('.dpr-page');
      return { box, scaler, wMm: parseFloat(pg && pg.style.width) || 210, hMm: parseFloat(pg && pg.style.height) || 297 };
    });
  }

  function buildGroupLayouts(gr, templateOverride) {
    const all = [];
    for (const item of gr.pagesOut) {
      all.push({ layout: item.layout, tpl: item.layout.template, copyLabel: item.copyLabel });
    }
    return all;
  }

  async function triggerPrintGroup(gr, gIdx, bannerEl) {
    // Only user click triggers window.print(); group printed separately with own paper size
    const E = window.DajuPrintEngine;
    // Re-layout with current offsets from stage? Keep offsets stored on gr
    const layouts = [];
    for (const item of gr.pagesOut) {
      const tpl = item.layout.template;
      const lr = await E.layoutDocument(tpl, item.layout.meta.data, { copy_label: item.copyLabel, barcodeApi: window.DajuPrintBarcode });
      lr.template = tpl;
      layouts.push(lr);
    }
    // Read offsets from first inputs in profBar (we can store on state)
    const ox = state.lastOffsetX || 0, oy = state.lastOffsetY || 0;
    const bg = state.lastPrintBackground || null;
    const firstPaper = gr.info;
    const result = await printLayoutsViaIframe(layouts, {
      pageWidthMm: firstPaper.width_mm,
      pageHeightMm: firstPaper.height_mm,
      offsetXmm: ox, offsetYmm: oy,
      copy_label: state.copyLabel,
      background: bg,
      title: '大橘进销存 - ' + gr.info.paper_type,
      template: null,
    });
    // Fix per-page template inside buildPrintHtml: layouts all in this group share tpl (or check!)
    if (result.ok) notify('已调起浏览器打印对话框（系统打印或另存为 PDF）。取消打印不会改变单据、状态或库存。');
    else notify('无法调起内置浏览器打印，请使用「系统浏览器打开」后再打印：' + (result.reason || ''), true);
  }

  async function openGroupInBrowser(gr) {
    const E = window.DajuPrintEngine;
    const layouts = [];
    let tplFirst = gr.pagesOut[0].layout.template;
    for (const item of gr.pagesOut) {
      const lr = await E.layoutDocument(item.layout.template, item.layout.meta.data, { copy_label: item.copyLabel, barcodeApi: window.DajuPrintBarcode });
      lr.template = item.layout.template;
      layouts.push(lr);
    }
    // Handle potential mixed template widths inside group (groupByPaper ensures same paper size/margins, so layout compatible)
    const html = E.buildPrintHtml(layouts, {
      pageWidthMm: gr.info.width_mm, pageHeightMm: gr.info.height_mm,
      offsetXmm: state.lastOffsetX || 0, offsetYmm: state.lastOffsetY || 0,
      title: '大橘进销存 单据预览（' + gr.info.paper_type + '）',
      barcodeApi: window.DajuPrintBarcode,
    });
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const win = window.open(url, '_blank');
    setTimeout(() => URL.revokeObjectURL(url), 120000);
    if (!win) notify('浏览器拦截了新窗口，请允许弹出窗口后重试（或使用直接系统打印）', true);
    else notify('已在系统浏览器新标签打开，可用 Ctrl+P 打印或「另存为 PDF」');
  }

  // =====================================================================
  // TAB 2: 模板库管理
  // =====================================================================
  let openCardMenu = null;
  let openCardMenuBtn = null;
  document.addEventListener('click', () => { closeCardMenu(); });
  function closeCardMenu() {
    if (openCardMenu) { openCardMenu.hidden = true; openCardMenu = null; }
    if (openCardMenuBtn) { openCardMenuBtn.setAttribute('aria-expanded', 'false'); openCardMenuBtn = null; }
  }

  function renderLibraryTab() {
    closeCardMenu();
    const filterState = state.libFilter || (state.libFilter = { kind: '', paper: '', query: '', showArchived: false });
    const box = el('div', { class: 'dpr-lib-wrap' });
    const bar = el('div', { class: 'dpr-card dpr-filter-bar' },
      el('div', { class: 'dpr-field' }, el('label', { text: '单据类型' }), selectEl([
        ['', '全部类型'], ['sale', '销售出库'], ['purchase', '采购入库'], ['sale_return', '销售退货'],
        ['purchase_return', '采购退货'], ['transfer', '调拨单'], ['stocktake', '盘点单'],
      ], filterState.kind, (v) => { filterState.kind = v; renderLibraryTab(); })),
      el('div', { class: 'dpr-field' }, el('label', { text: '纸型' }), selectEl([
        ['', '全部纸型'], ['A4', 'A4'], ['A5', 'A5'], ['CONT-220x140', '二等分 220×140（针式）'], ['CONT-241x140', '连续纸 241×140'], ['RECEIPT-80', '80mm 小票'], ['RECEIPT-58', '58mm 小票'],
      ], filterState.paper, (v) => { filterState.paper = v; renderLibraryTab(); })),
      el('div', { class: 'dpr-field dpr-field-grow' }, el('label', { text: '名称搜索' }), el('input', { type: 'search', value: filterState.query, placeholder: '模板名称关键字', oninput: (e) => { filterState.query = e.target.value; renderCards(); } })),
      el('label', { class: 'dpr-check dpr-filter-check' }, el('input', { type: 'checkbox', checked: filterState.showArchived, onchange: (e) => { filterState.showArchived = e.target.checked; renderCards(); } }), document.createTextNode(' 显示已归档')),
      el('div', { class: 'dpr-filter-spacer' }),
      el('div', { class: 'dpr-field' }, el('label', { text: '默认纸型（自动匹配用）' }), selectEl(PAPER_CHOICES, preferredPaper(), (v) => { rememberPaper(v, host); renderLibraryTab(); })),
      el('button', { type: 'button', class: 'btn btn-secondary', text: '刷新列表', onclick: async () => { await loadListTemplates(); renderLibraryTab(); } }),
      el('button', { type: 'button', class: 'btn btn-secondary', text: '导入 JSON 模板', onclick: () => openImportModal() }),
      el('button', { type: 'button', class: 'btn btn-primary', text: '＋ 新建空白模板', onclick: () => startNewTemplate('sale') }),
    );
    box.appendChild(bar);
    box.appendChild(el('p', { class: 'dpr-sub dpr-lib-hint', text: '默认模板只在这里设置：打开模板卡片的「⋯」菜单选「设为默认模板」。卡片上「编辑 / 设计」直接进入设计器。' }));
    const cardsWrap = el('div');
    box.appendChild(cardsWrap);
    shellBody.replaceChildren(box);

    function renderCards() {
      cardsWrap.replaceChildren();
      const grid = el('div', { class: 'dpr-tpl-grid' });
      const q = filterState.query.toLowerCase();
      const items = state.templates.filter((t) =>
        (filterState.showArchived ? true : !t.archived) &&
        (!filterState.kind || t.kind === filterState.kind) &&
        (!filterState.paper || t.paper_type === filterState.paper) &&
        (!q || t.name.toLowerCase().includes(q) || t.id.toLowerCase().includes(q)),
      );
      if (!items.length) grid.appendChild(el('div', { class: 'dpr-empty', style: { gridColumn: '1 / -1' }, text: '没有符合条件的模板。可新建或导入模板。' }));
      for (const t of items) {
        grid.appendChild(buildTemplateCard(t));
      }
      cardsWrap.appendChild(grid);
    }
    renderCards();
  }

  function buildTemplateCard(t) {
    const isDefault = state.defaults.some((d) => d.template_id === t.id);
    const thumb = el('div', { class: 'dpr-tpl-thumb', role: 'button', tabindex: '0', title: '点击试排预览', 'aria-label': '预览模板 ' + t.name });
    thumb.addEventListener('click', () => previewTemplateById(t.id));
    thumb.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); previewTemplateById(t.id); }
    });
    const card = el('div', { class: 'dpr-tpl-card' + (isDefault ? ' is-default' : '') });
    const menu = el('div', { class: 'dpr-card-menu', role: 'menu', hidden: true, 'aria-label': t.name + ' 更多操作' });
    const item = (label, fn, opts = {}) => menu.appendChild(el('button', {
      type: 'button', class: 'dpr-menu-item' + (opts.danger ? ' is-danger' : ''), role: 'menuitem', text: label,
      onclick: (ev) => { ev.stopPropagation(); closeCardMenu(); fn(); },
    }));
    item('试排预览', () => previewTemplateById(t.id));
    item('复制为副本', () => loadInDesignerAsCopy(t));
    item('重命名', () => renameTemplateModal(t));
    item('设为默认模板', () => openSetDefaultModal(t));
    item('历史版本', () => openVersionListModal(t));
    item('导出 JSON', async () => {
      try {
        const res = await host.action('export_print_template', { id: t.id });
        downloadJson('打印模板-' + t.name.replace(/[\\/:*?"<>|]/g, '_') + '-r' + t.revision + '.json', res.data);
        notify('已导出模板 JSON（仅含布局与字段绑定，不含真实客户数据）');
      } catch (err) { notify('导出失败：' + err.message, true); }
    });
    if (t.archived) {
      item('取消归档', async () => {
        try {
          await host.action('archive_print_template', { id: t.id, archived: false, request_id: host.uuid() });
          await loadListTemplates(); renderLibraryTab();
        } catch (err) { notify(err.message, true); }
      });
    } else {
      item('归档', () => openArchiveModal(t), { danger: true });
    }
    const moreBtn = el('button', {
      type: 'button', class: 'dpr-menu-btn', text: '⋯', title: '更多操作', 'aria-label': '更多操作', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
      onclick: (ev) => {
        ev.stopPropagation();
        const willOpen = menu.hidden;
        closeCardMenu();
        if (willOpen) {
          menu.hidden = false;
          openCardMenu = menu;
          openCardMenuBtn = moreBtn;
          moreBtn.setAttribute('aria-expanded', 'true');
          const firstItem = menu.querySelector('button');
          if (firstItem) firstItem.focus();
        }
      },
    });
    menu.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        closeCardMenu();
        moreBtn.focus();
      }
    });
    card.append(
      thumb,
      el('div', { class: 'dpr-tpl-body' },
        el('div', { class: 'dpr-tpl-name' },
          el('span', { class: 'dpr-tpl-title', text: t.name }),
          t.is_builtin ? el('span', { class: 'tag tag-accent', text: '内置只读' }) : null,
          t.archived ? el('span', { class: 'tag tag-low', text: '已归档' }) : null,
          isDefault ? el('span', { class: 'tag tag-ok', text: '默认' }) : null,
        ),
        el('div', { class: 'dpr-sub', text: fmtKind(t.kind) + ' · ' + t.paper_type + '（' + t.width_mm + '×' + t.height_mm + 'mm）' + (t.copy_label ? ' · ' + t.copy_label : '') }),
        el('div', { class: 'dpr-sub', text: '版本 r' + t.revision + ' · 组件 ' + t.element_count + ' 个' + (t.default_scopes && t.default_scopes.length ? ' · ' + t.default_scopes.length + ' 个默认范围' : '') }),
        el('div', { class: 'dpr-tpl-actions' },
          el('button', { type: 'button', class: 'btn btn-accent-soft btn-sm', text: '编辑 / 设计', onclick: () => openInDesigner(t) }),
          moreBtn,
        ),
        menu,
      ),
    );

    // Async thumbnail preview via shared layout renderer on scaled page
    renderThumbInto(thumb, t);
    return card;
  }
  function renderThumbInto(thumb, t) {
    const sample = buildSamplePayload(t.kind, 'one');
    window.DajuPrintEngine.layoutDocument(t.template, sample, { barcodeApi: window.DajuPrintBarcode }).then((lr) => {
      lr.template = t.template;
      const pg = window.DajuPrintEngine.renderPageNode(lr, lr.pages[0] || { page_no: 1, page_count: 1, realRows: [], fillerCount: 0, page_subtotal_cents: 0 }, { template: t.template });
      pg.style.margin = '0';
      pg.style.boxShadow = 'none';
      const targetW = 200;
      const scale = targetW / (t.width_mm * window.DajuPrintEngine.MM_TO_PX);
      const visualH = t.height_mm * window.DajuPrintEngine.MM_TO_PX * scale;
      const paperBox = el('div', { class: 'dpr-tpl-thumb-paper', style: {
        width: (t.width_mm * window.DajuPrintEngine.MM_TO_PX) + 'px', height: (t.height_mm * window.DajuPrintEngine.MM_TO_PX) + 'px',
        transform: 'scale(' + scale + ')', transformOrigin: 'top center',
      } });
      paperBox.appendChild(pg);
      thumb.replaceChildren(paperBox);
      // Short landscape slips sit centered; portrait forms start at the top so the title stays visible.
      const short = visualH < 150;
      thumb.style.alignItems = short ? 'center' : 'flex-start';
      thumb.style.paddingTop = short ? '0' : '14px';
    }).catch(() => { thumb.textContent = t.paper_type; });
  }

  function selectEl(opts, value, onChange) {
    const s = el('select');
    for (const [v, label] of opts) s.appendChild(el('option', { value: v, text: label }));
    s.value = value;
    s.addEventListener('change', () => onChange(s.value));
    return s;
  }

  function modal(title, bodyNode, footButtons) {
    const prevFocus = document.activeElement;
    const titleId = 'dpr-modal-title-' + Math.random().toString(36).slice(2, 8);
    const back = el('div', { class: 'dpr dpr-modal-backdrop' });
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      document.removeEventListener('keydown', onModalKey, true);
      back.remove();
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === 'function') {
        try { prevFocus.focus(); } catch (_) { /* ignore */ }
      }
    };
    const m = el('div', { class: 'dpr-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId },
      el('div', { class: 'dpr-modal-head' },
        el('span', { id: titleId, text: title }),
        el('button', { type: 'button', class: 'btn btn-sm', text: '×', 'aria-label': '关闭', onclick: close })),
      el('div', { class: 'dpr-modal-body' }, bodyNode),
      footButtons && footButtons.length ? el('div', { class: 'dpr-modal-foot' }, footButtons.map((b) => el('button', { type: 'button', class: 'btn ' + (b.primary ? 'btn-primary' : ''), text: b.label, onclick: () => b.onClick(close) }))) : null,
    );
    const focusables = () => Array.from(m.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]')).filter((n) => n.offsetParent !== null);
    function onModalKey(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); return; }
      if (ev.key === 'Tab') {
        const list = focusables();
        if (!list.length) return;
        const first = list[0], last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
        else if (!m.contains(document.activeElement)) { ev.preventDefault(); first.focus(); }
      }
    }
    back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
    back.appendChild(m);
    document.body.appendChild(back);
    document.addEventListener('keydown', onModalKey, true);
    const firstField = m.querySelector('.dpr-modal-body input, .dpr-modal-body select, .dpr-modal-body textarea') || focusables()[0];
    if (firstField) { try { firstField.focus(); } catch (_) { /* ignore */ } }
    return close;
  }

  async function loadInDesignerAsCopy(t) {
    try {
      const res = await host.action('get_print_template', { id: t.id });
      const it = res.data.item;
      const tplCopy = JSON.parse(JSON.stringify(it.template));
      tplCopy.name = it.name + '（副本）';
      tplCopy.paper_type = t.paper_type;
      state.designTemplateItem = { id: null, revision: 1, is_builtin: false };
      state.designDraftTemplate = tplCopy;
      currentTab = 'design';
      updateTabChrome();
      renderBody();
      notify('已复制为草稿，保存后将生成新模板');
    } catch (err) { notify('复制失败：' + err.message, true); }
  }

  function startNewTemplate(kind) {
    const k = kind || 'sale';
    const pp = preferredPaper();
    const base = state.templates.find((t) => t.is_builtin && t.kind === k && t.paper_type === pp)
      || state.templates.find((t) => t.is_builtin && t.kind === k && t.paper_type === 'A4')
      || state.templates.find((t) => t.kind === k);
    const tpl = base ? JSON.parse(JSON.stringify(base.template)) : { schema_version: 1, paper: { width_mm: 210, height_mm: 297, margin_mm: [10, 10, 10, 10] }, elements: [] };
    tpl.name = fmtKind(k) + ' · 新建模板';
    tpl.kind = k;
    state.designTemplateItem = { id: null, revision: 1, is_builtin: false };
    state.designDraftTemplate = tpl;
    currentTab = 'design';
    updateTabChrome();
    renderBody();
  }

  function openInDesigner(t) {
    host.action('get_print_template', { id: t.id }).then((res) => {
      state.designTemplateItem = res.data.item;
      state.designDraftTemplate = JSON.parse(JSON.stringify(res.data.item.template));
      currentTab = 'design';
      updateTabChrome();
      renderBody();
    }).catch((err) => notify('读取模板失败：' + err.message, true));
  }

  function previewTemplateById(id) {
    state.selectedTemplateId = id;
    currentTab = 'print';
    updateTabChrome();
    renderBody();
  }

  function renameTemplateModal(t) {
    if (t.is_builtin) { notify('内置模板只读，请「复制」后修改副本名称', true); return; }
    const inp = el('input', { type: 'text', value: t.name });
    modal('重命名模板', el('div', { class: 'dpr-field' }, el('label', { text: '新名称' }), inp), [
      { label: '取消', onClick: (c) => c() },
      { label: '保存', primary: true, onClick: async (c) => {
        try {
          const tpl = JSON.parse(JSON.stringify(t.template));
          tpl.name = inp.value.trim() || t.name;
          await host.action('save_print_template', { id: t.id, expected_revision: t.revision, template: tpl, name: tpl.name, request_id: host.uuid() });
          await loadListTemplates(); renderLibraryTab(); c();
        } catch (err) { notify('改名失败：' + err.message, true); }
      } },
    ]);
  }

  function openSetDefaultModal(t) {
    const copySel = el('input', { type: 'text', value: t.copy_label || '客户联' });
    const pInp = el('input', { type: 'text', value: '', placeholder: '留空为通用默认；填入 C001 则为指定客户专用默认' });
    const body = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } },
      el('div', { class: 'dpr-sub', text: '适用类型：' + fmtKind(t.kind) + ' · 纸型：' + t.paper_type + '（必须与模板严格一致）' }),
      el('div', { class: 'dpr-field' }, el('label', { text: '联次' }), copySel),
      el('div', { class: 'dpr-field' }, el('label', { text: '专用客户/供应商 partner_id（可选，旧单无 partner_id 不按同名匹配）' }), pInp),
      el('div', { class: 'dpr-sub', text: '同一「类型+纸型+联次+客户」范围只会存在一份生效默认，重复设置会替换旧默认。' }),
    );
    modal('设为默认模板 — ' + t.name, body, [
      { label: '取消', onClick: (c) => c() },
      { label: '确认设为默认', primary: true, onClick: async (c) => {
        try {
          await host.action('set_print_default', { template_id: t.id, kind: t.kind, paper_type: t.paper_type, copy_label: copySel.value.trim(), partner_id: pInp.value.trim(), request_id: host.uuid() });
          await loadListTemplates(); renderLibraryTab(); c();
          notify('默认模板已设置');
        } catch (err) { notify('设置默认失败：' + err.message, true); }
      } },
    ]);
  }

  function openArchiveModal(t) {
    const body = el('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } });
    const fbLabel = el('label', { class: 'dpr-check' }, el('input', { type: 'radio', name: 'arch-mode', value: 'builtin', checked: true }), document.createTextNode(' 回退到内置模板（移除该自定义默认引用，保留历史版本）'));
    const repLabel = el('label', { class: 'dpr-check' }, el('input', { type: 'radio', name: 'arch-mode', value: 'replace' }), document.createTextNode(' 指定替代模板：'));
    const candidates = state.templates.filter((x) => x.id !== t.id && !x.archived && x.kind === t.kind && x.paper_type === t.paper_type);
    const repSel = selectEl(candidates.map((c) => [c.id, c.name]), candidates[0] ? candidates[0].id : '', () => {});
    body.append(fbLabel, el('div', { style: { display: 'flex', gap: '8px', alignItems: 'center' } }, repLabel, repSel));
    body.appendChild(el('div', { class: 'dpr-sub', text: '如果该模板当前是默认模板，必须选择替代或回退内置后才能归档。归档不会删除任何历史版本。' }));

    modal('归档模板 — ' + t.name, body, [
      { label: '取消', onClick: (c) => c() },
      { label: '确认归档', primary: true, onClick: async (c) => {
        const mode = (backVal('arch-mode', body));
        try {
          const args = { id: t.id, archived: true, request_id: host.uuid() };
          if (mode === 'replace') args.replacement_id = repSel.value;
          else args.fallback_builtin = true;
          await host.action('archive_print_template', args);
          await loadListTemplates(); renderLibraryTab(); c();
          notify('已归档模板「' + t.name + '」');
        } catch (err) { notify('归档失败：' + err.message, true); }
      } },
    ]);
  }

  function backVal(name, container) {
    const r = container.querySelector('input[name="' + name + '"]:checked');
    return r ? r.value : '';
  }

  function openVersionListModal(t) {
    const box = el('div', { text: '加载中…' });
    modal('历史版本 — ' + t.name, box, [{ label: '关闭', onClick: (c) => c() }]);
    host.action('get_print_template', { id: t.id }).then((res) => {
      box.replaceChildren();
      (res.data.versions || []).forEach((v) => {
        box.appendChild(el('div', { class: 'dpr-doc-row' },
          el('span', { text: 'r' + v.revision + ' · ' + String(v.created_at || '').slice(0, 19).replace('T', ' ') + ' · ' + (v.note || '') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '恢复此版为新版本', disabled: t.is_builtin, onclick: async () => {
            try {
              await host.action('restore_print_template', { id: t.id, target_revision: v.revision, request_id: host.uuid() });
              await loadListTemplates();
              document.querySelector('.dpr-modal-backdrop').remove();
              renderLibraryTab();
              notify('已基于 r' + v.revision + ' 创建新版本（历史版本未改动）');
            } catch (err) { notify('恢复失败：' + err.message, true); }
          } }),
        ));
      });
    }).catch((err) => { box.textContent = err.message; });
  }

  function openImportModal() {
    const fileInp = el('input', { type: 'file', accept: '.json,application/json' });
    const textArea = el('textarea', { rows: '6', placeholder: '或粘贴导出的模板 JSON 内容' });
    const info = el('div');
    let currentPkg = null;

    async function previewPkg(pkg) {
      currentPkg = pkg;
      info.replaceChildren();
      try {
        const res = await host.action('preview_import_print_template', { package: pkg });
        const d = res.data;
        if (!d.valid) {
          info.appendChild(el('div', { class: 'dpr-alert err', text: '导入校验未通过（不会修改现有模板）：\n' + d.errors.join('\n') }));
        } else {
          info.appendChild(el('div', { class: 'dpr-alert info', text: '校验通过 · 名称：' + d.meta.name + '\n单据类型：' + fmtKind(d.meta.kind) + ' · 纸型：' + d.meta.paper_type + '（' + d.meta.width_mm + '×' + d.meta.height_mm + 'mm） · 版本 schema ' + d.meta.schema_version + ' · 组件数：' + d.meta.component_count + '\n默认以「新建副本」导入，不会覆盖任何已有模板。' + (d.warnings.length ? '\n提示：' + d.warnings.join('；') : '') }));
        }
      } catch (err) {
        info.appendChild(el('div', { class: 'dpr-alert err', text: err.message }));
      }
    }

    fileInp.addEventListener('change', async () => {
      const f = fileInp.files && fileInp.files[0];
      if (!f) return;
      if (f.size > 900 * 1024) { info.textContent = '文件过大（>900 KiB），请压缩图片后再试。'; currentPkg = null; return; }
      try {
        const txt = await f.text();
        const pkg = JSON.parse(txt);
        textArea.value = txt.slice(0, 2000) + (txt.length > 2000 ? '\n…（文件内容已读取，共 ' + txt.length + ' 字符）' : '');
        await previewPkg(pkg);
      } catch (err) {
        currentPkg = null;
        info.textContent = 'JSON 解析失败：' + err.message;
      }
    });
    textArea.addEventListener('change', async () => {
      if (!textArea.value.trim()) return;
      try { await previewPkg(JSON.parse(textArea.value)); } catch (err) { currentPkg = null; info.textContent = 'JSON 解析失败：' + err.message; }
    });

    modal('导入打印模板 JSON', el('div', { style: { display: 'flex', flexDirection: 'column', gap: '10px' } }, fileInp, textArea, info), [
      { label: '取消', onClick: (c) => c() },
      { label: '确认导入为新副本', primary: true, onClick: async (c) => {
        if (!currentPkg) { notify('请先选择有效的模板 JSON 文件或粘贴 JSON 后点「校验预览」', true); return; }
        try {
          await host.action('import_print_template', { package: currentPkg, request_id: host.uuid(), as_copy: true });
          await loadListTemplates();
          renderLibraryTab();
          c();
          notify('模板已作为新副本导入，未覆盖任何现有模板');
        } catch (err) { notify('导入失败：' + (err.message || err), true); }
      } },
    ]);
    // Add a preview button into body
    const prevBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '校验预览粘贴的 JSON', onclick: () => textArea.dispatchEvent(new Event('change')) });
    info.parentNode.insertBefore(prevBtn, info);
  }

  // =====================================================================
  // TAB 3: 设计器
  // =====================================================================
  function getActiveDesigner() {
    return state.designerInstance || null;
  }

  function renderDesignTab() {
    if (!state.designDraftTemplate) {
      const first = state.templates.find((t) => !t.archived);
      if (first) {
        state.designTemplateItem = first;
        state.designDraftTemplate = JSON.parse(JSON.stringify(first.template));
      } else {
        startNewTemplate('sale');
        return;
      }
    }

    // Keep mounted designer if same document session so drafts survive switching views
    const ownerKey = JSON.stringify([state.designTemplateItem && state.designTemplateItem.id || 'new', state.designDraftTemplate.name]);
    if (state.designerInstance && state.activeDesignRoot && state.activeDesignRoot.isConnected && state.designerOwnerDocKey === ownerKey) {
      shellBody.replaceChildren(state.activeDesignRoot);
      return;
    }

    // 上一个设计器实例（换了模板 / 重挂载）先清理，避免 window 上的键盘监听累积
    if (state.designerCleanup) { try { state.designerCleanup(); } catch (_) { /* ignore */ } state.designerCleanup = null; }
    shellBody.replaceChildren();
    const hostDiv = el('div');
    shellBody.appendChild(hostDiv);
    state.activeDesignRoot = hostDiv;
    state.designerOwnerDocKey = ownerKey;
    state.designerInstance = createDesigner(host, {
      template: state.designDraftTemplate,
      meta: state.designTemplateItem ? { id: state.designTemplateItem.id || null, revision: state.designTemplateItem.revision || 1, is_builtin: !!state.designTemplateItem.is_builtin } : null,
      onBack: () => {
        setTab('library');
      },
      onSaved: async (item, info) => {
        await loadListTemplates();
        if (info && info.isNewCopy) {
          // Switch designer to the newly saved copy so subsequent saves update the copy
          const res = await host.action('get_print_template', { id: item.id });
          state.designTemplateItem = res.data.item;
          state.designDraftTemplate = JSON.parse(JSON.stringify(res.data.item.template));
          state.designerInstance.loadTemplate(state.designTemplateItem, { force: true });
          notify('已另存为新模板副本「' + item.name + '」');
        }
      },
    });
    state.designerCleanup = state.designerInstance.mount(hostDiv, {
      docPayload: state.docPayloads.length ? state.docPayloads[0] : null,
    });
  }

  // =====================================================================
  // TAB 4: 套打校准
  // =====================================================================
  // =====================================================================
  // TAB 4: 套打校准（选纸型 → 打印标尺页 → 填偏差 → 保存；底图叠印收进「高级」）
  // =====================================================================
  function renderCalibrationTab() {
    const cal = state.cal || (state.cal = {
      device_alias: '默认针式/激光打印机', paper_type: 'A4', width_mm: 210, height_mm: 297, orientation: 'portrait',
      offset_x_mm: 0, offset_y_mm: 0, selectedProfileId: '',
      bg: { src: '', name: '', width_mm: 210, height_mm: 297, x_mm: 0, y_mm: 0, opacity: 0.35, locked: true, print_background: false },
      useCalibPage: true,
    });

    const wrap = el('div', { class: 'dpr-cal-grid' });
    const left = el('div', { class: 'dpr-cal-steps' });
    const right = el('div', { class: 'dpr-cal-right' });

    // 步骤条：4 步一眼看清
    const stepper = el('ol', { class: 'stepper dpr-cal-stepper' });
    ['选纸型', '打印标尺页', '填偏差', '保存'].forEach((label, i) => {
      stepper.appendChild(el('li', { class: 'step-item' + (i === 0 ? ' is-active' : '') },
        el('span', { class: 'step-no', text: String(i + 1) }),
        el('span', { class: 'step-name', text: label })));
    });
    left.appendChild(stepper);

    const card = (title, sub, ...children) => el('div', { class: 'dpr-card dpr-cal-card' },
      el('div', { class: 'dpr-sec-title', text: title }),
      sub ? el('p', { class: 'dpr-sub dpr-cal-sub', text: sub }) : null,
      ...children);

    const aliasInp = el('input', { type: 'text', value: cal.device_alias, placeholder: '例如：前台针式打印机 LQ-630K' });
    aliasInp.addEventListener('change', () => { cal.device_alias = aliasInp.value; });

    // Saved profile picker
    const profSel = el('select');
    profSel.appendChild(el('option', { value: '', text: '— 选择已保存校准配置载入 —' }));
    for (const p of state.profiles) {
      profSel.appendChild(el('option', { value: p.id, text: p.device_alias + ' · ' + p.paper_type + ' (' + p.width_mm + '×' + p.height_mm + ') ' + (p.orientation === 'landscape' ? '横' : '纵') + ' · 偏移 ' + p.offset_x_mm + ',' + p.offset_y_mm + ' mm' }));
    }
    profSel.addEventListener('change', () => {
      const p = state.profiles.find((x) => x.id === profSel.value);
      if (p) {
        Object.assign(cal, { device_alias: p.device_alias, paper_type: p.paper_type, width_mm: p.width_mm, height_mm: p.height_mm, orientation: p.orientation, offset_x_mm: p.offset_x_mm, offset_y_mm: p.offset_y_mm, selectedProfileId: p.id });
        if (p.background) cal.bg = Object.assign({}, cal.bg, p.background);
        renderCalibrationTab();
      }
    });

    const ptSel = selectEl([
      ['A4', 'A4 (210×297)'], ['A5', 'A5 (148×210)'], ['CONT-241x140', '连续纸 241×140'], ['CONT-220x140', '二等分连续纸 220×140（针式）'], ['RECEIPT-80', '80mm 小票'], ['RECEIPT-58', '58mm 小票'], ['CUSTOM', '自定义'],
    ], cal.paper_type, (v) => {
      cal.paper_type = v;
      const presets = { A4: [210, 297], A5: [148, 210], 'CONT-241x140': [241, 140], 'CONT-220x140': [220, 140], 'RECEIPT-80': [80, 200], 'RECEIPT-58': [58, 180] };
      if (presets[v]) { cal.width_mm = presets[v][0]; cal.height_mm = presets[v][1]; }
      renderCalibrationTab();
    });

    const numPair = (label, key, step, min, max) => {
      const i = el('input', { type: 'number', step: String(step || 0.5), value: String(cal[key]), 'aria-label': label });
      i.addEventListener('change', () => {
        cal[key] = Math.max(min, Math.min(max, parseFloat(i.value) || 0));
        i.value = String(cal[key]);
        renderCalibrationTab();
      });
      return el('div', { class: 'dpr-field' }, el('label', { text: label }), i);
    };

    // ---- 第 1 步：选纸型 ----
    left.appendChild(card('1 · 选纸型',
      '纸型必须与打印机驱动里选的纸张一致；浏览器不能替你切换打印机，用「设备别名」记下这台机器。',
      el('div', { class: 'dpr-field' }, el('label', { text: '设备别名' }), aliasInp),
      el('div', { class: 'dpr-field' }, el('label', { text: '已保存的校准配置（载入后可继续微调）' }), profSel),
      el('div', { class: 'dpr-insp-grid' },
        el('div', { class: 'dpr-field' }, el('label', { text: '纸型' }), ptSel),
        el('div', { class: 'dpr-field' }, el('label', { text: '方向' }), selectEl([['portrait', '纵向'], ['landscape', '横向']], cal.orientation, (v) => { cal.orientation = v; renderCalibrationTab(); })),
      ),
      el('div', { class: 'dpr-insp-grid' }, numPair('纸宽 mm', 'width_mm', 1, 20, 2000), numPair('纸高 mm', 'height_mm', 1, 20, 5000)),
    ));

    // ---- 第 2 步：打印标尺页 ----
    const cMode = el('div', { class: 'dpr-cal-modes' },
      el('button', { type: 'button', class: 'btn btn-sm' + (cal.useCalibPage ? ' btn-accent-soft' : ' btn-secondary'), text: '100mm 标尺校准页', onclick: () => { cal.useCalibPage = true; renderCalibrationTab(); } }),
      el('button', { type: 'button', class: 'btn btn-sm' + (!cal.useCalibPage ? ' btn-accent-soft' : ' btn-secondary'), text: '单据样张对位', onclick: () => { cal.useCalibPage = false; renderCalibrationTab(); } }),
    );
    left.appendChild(card('2 · 打印标尺页',
      '先在系统打印对话框里把纸张设为 ' + cal.width_mm + '×' + cal.height_mm + ' mm，缩放选「实际大小 / 100%」，页边距选「无」，关闭浏览器页眉页脚，再打印下面的标尺页。',
      cMode,
      el('div', { class: 'dpr-cal-btn-row' },
        el('button', { type: 'button', class: 'btn btn-primary', text: '打印校准测试页', onclick: async () => {
          const layouts = await buildCalibrationLayouts(cal);
          await printLayoutsViaIframe(layouts, {
            pageWidthMm: cal.width_mm, pageHeightMm: cal.height_mm,
            offsetXmm: cal.offset_x_mm, offsetYmm: cal.offset_y_mm,
            title: '套打校准页 ' + cal.width_mm + 'x' + cal.height_mm,
            template: layouts[0] && layouts[0].template,
          });
        } }),
        el('button', { type: 'button', class: 'btn btn-secondary', text: '系统浏览器打开标尺页', onclick: async () => {
          const layouts = await buildCalibrationLayouts(cal);
          const html = window.DajuPrintEngine.buildPrintHtml(layouts, {
            pageWidthMm: cal.width_mm, pageHeightMm: cal.height_mm,
            title: '套打校准标尺 ' + cal.width_mm + 'x' + cal.height_mm,
            template: layouts[0] && layouts[0].template,
          });
          const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
          window.open(URL.createObjectURL(blob), '_blank');
        } }),
      ),
    ));

    // ---- 第 3 步：填偏差 ----
    left.appendChild(card('3 · 填偏差',
      '用尺量一下纸上 100 mm 刻度是否准确：刻度偏短或偏长说明纸型/缩放不对，先回第 1 步；整体位置偏了再填下面的平移量（正数 = 右移 / 下移）。',
      el('div', { class: 'dpr-insp-grid' }, numPair('平移 X mm（+右移）', 'offset_x_mm', 0.5, -100, 100), numPair('平移 Y mm（+下移）', 'offset_y_mm', 0.5, -100, 100)),
    ));

    // ---- 第 4 步：保存（底图叠印收进「高级」）----
    const bgFile = el('input', { type: 'file', accept: 'image/png,image/jpeg' });
    bgFile.addEventListener('change', () => {
      const f = bgFile.files && bgFile.files[0];
      if (!f) return;
      if (f.size > 400 * 1024) { notify('底图请压缩到 400 KiB 以内（避免超过 1 MiB 请求限制）', true); bgFile.value = ''; return; }
      const r = new FileReader();
      r.onload = () => { cal.bg.src = String(r.result || ''); cal.bg.name = f.name; renderCalibrationTab(); };
      r.readAsDataURL(f);
    });
    const bgLockedCb = el('input', { type: 'checkbox', checked: cal.bg.locked });
    bgLockedCb.addEventListener('change', () => { cal.bg.locked = bgLockedCb.checked; renderCalibrationTab(); });
    const bgPrintCb = el('input', { type: 'checkbox', checked: cal.bg.print_background });
    bgPrintCb.addEventListener('change', () => { cal.bg.print_background = bgPrintCb.checked; renderCalibrationTab(); });
    const bgW = el('input', { type: 'number', step: '1', value: String(cal.bg.width_mm) });
    bgW.addEventListener('change', () => { cal.bg.width_mm = parseFloat(bgW.value) || cal.width_mm; renderCalibrationTab(); });
    const bgX = el('input', { type: 'number', step: '0.5', value: String(cal.bg.x_mm) });
    bgX.addEventListener('change', () => { cal.bg.x_mm = parseFloat(bgX.value) || 0; renderCalibrationTab(); });
    const bgY = el('input', { type: 'number', step: '0.5', value: String(cal.bg.y_mm) });
    bgY.addEventListener('change', () => { cal.bg.y_mm = parseFloat(bgY.value) || 0; renderCalibrationTab(); });
    const bgOp = el('input', { type: 'number', step: '0.05', min: '0.05', max: '1', value: String(cal.bg.opacity) });
    bgOp.addEventListener('change', () => { cal.bg.opacity = parseFloat(bgOp.value) || 0.3; renderCalibrationTab(); });

    left.appendChild(card('4 · 保存',
      '保存后，打印页会自动选用这份校准配置；下次可在第 1 步的下拉里直接载入。',
      el('button', { type: 'button', class: 'btn btn-primary', text: '保存校准配置到当前账本', onclick: async () => {
        try {
          await host.action('save_print_profile', {
            id: cal.selectedProfileId || undefined,
            device_alias: cal.device_alias.trim() || '未命名设备',
            paper_type: cal.paper_type === 'CUSTOM' ? ('CUSTOM-' + cal.width_mm + 'x' + cal.height_mm) : cal.paper_type,
            width_mm: cal.width_mm, height_mm: cal.height_mm, orientation: cal.orientation,
            offset_x_mm: cal.offset_x_mm, offset_y_mm: cal.offset_y_mm,
            background: cal.bg && cal.bg.src ? cal.bg : null,
            request_id: host.uuid(),
          });
          try {
        const vr = await host.action('get_app_settings', { keys: ['preferred_slip_template'] });
        const vv = vr && vr.data && vr.data.settings && vr.data.settings.preferred_slip_template;
        if (vv === 'simple' || vv === 'full') { try { localStorage.setItem(SLIP_VARIANT_PREF_KEY, vv); } catch (e) {} }
      } catch (e) {}
      const pr = await host.action('list_print_profiles', {});
          state.profiles = pr.data.items || [];
          renderCalibrationTab();
          notify('套打校准配置已保存');
        } catch (err) { notify('保存校准配置失败：' + err.message, true); }
      } }),
      el('details', { class: 'dpr-adv-details' },
        el('summary', { text: '高级：扫描底图叠印（对位核对用）' }),
        el('p', { class: 'dpr-sub', text: '上传一张空白单据扫描图叠在预览上对位；默认只在屏幕显示，不随正式打印输出。' }),
        el('div', { class: 'dpr-field' }, el('label', { text: '底图图片（PNG / JPG，≤ 400 KiB）' }), bgFile),
        el('label', { class: 'dpr-check' }, bgLockedCb, document.createTextNode(' 锁定底图尺寸与偏移（防止误拖动）')),
        el('label', { class: 'dpr-check' }, bgPrintCb, document.createTextNode(' 正式打印时输出底图（默认关闭）')),
        el('div', { class: 'dpr-insp-grid' }, el('div', { class: 'dpr-field' }, el('label', { text: '底图宽 mm' }), bgW), el('div', { class: 'dpr-field' }, el('label', { text: '底图透明度' }), bgOp)),
        el('div', { class: 'dpr-insp-grid' }, el('div', { class: 'dpr-field' }, el('label', { text: '底图 X mm' }), bgX), el('div', { class: 'dpr-field' }, el('label', { text: '底图 Y mm' }), bgY)),
        cal.bg.src ? el('div', { class: 'dpr-cal-bgstate' },
          el('span', { text: '当前底图：' + (cal.bg.name || '已载入') }),
          el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '移除底图', onclick: () => { cal.bg.src = ''; cal.bg.name = ''; renderCalibrationTab(); } })) : null,
      ),
    ));

    wrap.append(left, right);
    shellBody.replaceChildren(wrap);

    // Right preview
    buildCalibrationLayouts(cal).then((layouts) => {
      const out = el('div', { class: 'dpr-preview-stage' });
      const warns = [];
      for (const lr of layouts) {
        for (const w of lr.warnings) warns.push(w);
        for (const pl of lr.pages) {
          out.appendChild(window.DajuPrintEngine.renderPageNode(lr, pl, {
            template: lr.template, offsetXmm: cal.offset_x_mm, offsetYmm: cal.offset_y_mm,
          }));
        }
      }
      // Check offset-induced overflow warning
      const overflowInfo = [];
      if (cal.offset_x_mm < 0) overflowInfo.push('左移偏移导致左侧 ' + (-cal.offset_x_mm) + ' mm 内容移出纸张边界');
      if (cal.offset_x_mm > 0) overflowInfo.push('右移偏移使纸张右侧约 ' + cal.offset_x_mm + ' mm 宽区域被推至纸外');
      if (cal.offset_y_mm < 0) overflowInfo.push('上移偏移使顶部约 ' + (-cal.offset_y_mm) + ' mm 内容移出纸张上边界');
      if (cal.offset_y_mm > 0) overflowInfo.push('下移偏移使底部约 ' + cal.offset_y_mm + ' mm 内容超出下边界');

      const rightWrap = el('div', { class: 'dpr-cal-right' });
      if (overflowInfo.length) rightWrap.appendChild(el('div', { class: 'dpr-alert warn', text: '套打偏移后越界报警：\n' + overflowInfo.join('\n') + '\n（超出部分将被物理纸张裁掉，请减小平移量或调整驱动纸型）' }));
      if (warns.length) rightWrap.appendChild(el('div', { class: 'dpr-alert warn', text: warns.slice(0, 4).join('\n') }));
      // Background scan overlay on preview (screen only unless print_background)
      if (cal.bg.src) {
        out.querySelectorAll('.dpr-page').forEach((pg) => {
          const img = document.createElement('img');
          img.src = cal.bg.src;
          img.setAttribute('data-cal-bg', '1');
          img.style.cssText = 'position:absolute;left:' + (cal.bg.x_mm + cal.offset_x_mm) + 'mm;top:' + (cal.bg.y_mm + cal.offset_y_mm) + 'mm;width:' + cal.bg.width_mm + 'mm;height:' + cal.bg.height_mm + 'mm;opacity:' + cal.bg.opacity + ';pointer-events:none;z-index:2;';
          if (!cal.bg.print_background) img.setAttribute('data-screen-only', '1');
          const inner = pg.querySelector('.dpr-page-inner') || pg;
          inner.insertBefore(img, inner.firstChild);
        });
      }
      rightWrap.appendChild(out);
      right.replaceChildren(rightWrap);
    });
  }
  async function buildCalibrationLayouts(cal) {
    const E = window.DajuPrintEngine;
    const paper = { width_mm: cal.width_mm, height_mm: cal.height_mm, margin_mm: [10, 10, 10, 10], orientation: cal.orientation };
    if (cal.useCalibPage) {
      return [await E.buildCalibrationLayout(paper, 0, 0)];
    }
    const tplItem = state.templates.find((t) => t.paper_type === cal.paper_type) || state.templates[0];
    const tpl = tplItem ? JSON.parse(JSON.stringify(tplItem.template)) : { paper, elements: [] };
    tpl.paper.width_mm = cal.width_mm; tpl.paper.height_mm = cal.height_mm;
    const lr = await E.layoutDocument(tpl, buildSamplePayload(tpl.kind || 'sale', 'multi'), { barcodeApi: window.DajuPrintBarcode });
    lr.template = tpl;
    return [lr];
  }

  return { mount, canLeave, getActiveDesigner, openPrint: openPrintModal, openWithDocumentIds: (ids) => { state.selectedDocIds = uniqueStrings(ids); } };
}

function uniqueStrings(arr) {
  const seen = new Set(), out = [];
  for (const x of arr) {
    const s = String(x);
    if (!seen.has(s)) { seen.add(s); out.push(s); }
  }
  return out;
}

export default { register };
