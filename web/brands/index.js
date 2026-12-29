/* 大橘进销存 — 商品资料模块（商品列表 / 品牌 / 资料体检 / 资料导入，原生 JS，无外部依赖）
 * 暴露 window.DajuBrands.register(host)，视图 id: brands。
 */
(function () {
  'use strict';

  const MAX_FILE_BYTES = 760 * 1024; // 760 KiB
  // 顺序即页面上的标签顺序；默认进商品列表
  const TABS = [
    { id: 'products', label: '商品列表' },
    { id: 'brands', label: '品牌' },
    { id: 'duplicates', label: '重复商品' },
    { id: 'health', label: '资料体检' },
    { id: 'import', label: '资料导入' },
  ];
  const DEFAULT_TAB = 'products';
  // 页头的一句话说明随标签页变化
  const TAB_DESC = {
    products: '维护商品档案、品牌归类与参考价；勾选后可批量归类。',
    brands: '维护品牌与别名；合并会迁移商品并保留别名。',
    duplicates: '同一商品同一条码的多个单位商品，合并为一个基础单位商品 + 包装换算；旧编码保留别名。',
    health: '检查资料完整性，不修改数据。',
    import: '导入 .xls 商品资料表：先预览、再确认。',
  };
  const PRICE_FIELDS = [
    { key: 'purchase_price_cents', label: '参考进价' },
    { key: 'min_sale_price_cents', label: '最低售价' },
    { key: 'sale_price_cents', label: '销售一价' },
    { key: 'sale_price2_cents', label: '销售二价' },
  ];

  let host = null;

  // ---------------- 基础工具 ----------------
  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k === 'checked') node.checked = !!v;
        else if (k === 'value') node.value = v == null ? '' : String(v);
        else if (k.startsWith('on') && typeof v === 'function') {
          node.addEventListener(k.slice(2).toLowerCase(), v);
        } else if (k in node && typeof v !== 'object' && k !== 'list') {
          try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); }
        } else {
          node.setAttribute(k, String(v));
        }
      }
    }
    for (const child of children.flat(Infinity)) {
      if (child == null || child === false || child === '') continue;
      node.appendChild(typeof child === 'string' || typeof child === 'number'
        ? document.createTextNode(String(child)) : child);
    }
    return node;
  }

  function icon(name, size) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    if (size) { svg.style.width = size + 'px'; svg.style.height = size + 'px'; }
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }

  function uuid() {
    if (host && typeof host.uuid === 'function') return host.uuid();
    return 'brd-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function toast(msg, isError) {
    if (host && typeof host.toast === 'function') host.toast(msg, !!isError);
  }

  // 动作调用：host.action 成功取 res.data，失败规范化为带 code/details 的 Error
  async function act(name, args) {
    const res = await host.action(name, args || {});
    if (res && res.ok === false) {
      const info = res.error || {};
      const err = new Error(info.message || '操作未成功');
      err.code = info.code || 'ACTION_FAILED';
      err.details = info.details;
      throw err;
    }
    if (!res || res.ok !== true || res.data === undefined) {
      const info = (res && res.error) || {};
      const err = new Error(info.message || ('操作失败（' + name + ' 未返回有效数据）'));
      err.code = info.code || err.code || 'ACTION_FAILED';
      err.details = info.details;
      throw err;
    }
    return res.data;
  }

  function errText(err) {
    if (!err) return '操作失败，请稍后重试';
    let msg = err.message || String(err);
    if (err.code && String(err.code).match(/REVISION|CONFLICT|VERSION/i)) {
      msg = '数据已被其他操作更新（版本冲突），请刷新后重试。' + (err.message ? '（' + err.message + '）' : '');
    }
    return msg;
  }

  // 严格人民币元字符串 -> 整数分；空字符串返回 null
  function yuanToCents(str) {
    const s = String(str == null ? '' : str).trim();
    if (s === '') return null;
    if (!/^\d+(\.\d{1,2})?$/.test(s)) {
      throw new Error('金额「' + s + '」格式不正确，请输入非负数字且最多两位小数（如 12.50），留空表示未设置');
    }
    const parts = s.split('.');
    const cents = Number(parts[0]) * 100 + Number(((parts[1] || '') + '00').slice(0, 2));
    if (!Number.isSafeInteger(cents)) throw new Error('金额「' + s + '」超出可处理范围');
    return cents;
  }

  function centsToYuanInput(cents) {
    if (cents == null || cents === '') return '';
    const n = Number(cents);
    if (!Number.isFinite(n)) return '';
    const sign = n < 0 ? '-' : '';
    const abs = Math.abs(Math.round(n));
    return sign + Math.floor(abs / 100) + '.' + String(abs % 100).padStart(2, '0');
  }

  function fmtMoney(cents) {
    if (cents == null || cents === '') return '—';
    if (host && typeof host.formatMoney === 'function') return host.formatMoney(cents);
    const n = Number(cents);
    if (!Number.isFinite(n)) return '—';
    return '¥' + (n / 100).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtQty(n) {
    const v = Number(n);
    return Number.isFinite(v) ? v.toLocaleString('zh-CN') : String(n == null ? 0 : n);
  }

  function debounce(fn, ms) {
    let t = null;
    const wrapped = function (...args) {
      clearTimeout(t);
      t = setTimeout(() => { t = null; fn.apply(null, args); }, ms);
    };
    wrapped.cancel = () => { clearTimeout(t); t = null; };
    return wrapped;
  }

  // 表单字段：共享 .field 结构（label + 控件 + 提示）
  function makeFormField(labelText, control, opts) {
    const o = opts || {};
    const wrap = el('div', { class: 'field' + (o.full ? ' span-2' : '') });
    const id = o.id || ('brd-f-' + Math.random().toString(36).slice(2, 9));
    control.id = id;
    wrap.appendChild(el('label', { htmlFor: id, text: labelText }));
    wrap.appendChild(control);
    if (o.hint) wrap.appendChild(el('p', { class: 'field-hint', text: o.hint }));
    return wrap;
  }

  function emptyState(title, desc, actionLabel, onAction) {
    const art = host && typeof host.emptyArt === 'function' ? host.emptyArt() : icon('box', 28);
    return el('div', { class: 'empty-state compact' },
      art,
      el('p', { class: 'empty-title', text: title }),
      desc ? el('p', { class: 'empty-desc', text: desc }) : null,
      actionLabel ? el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: actionLabel, onclick: onAction }) : null);
  }

  // 共享横幅：kind 为 'info' | 'warn' | 'err' | 'ok'，空串为中性提示；文本放 span，操作按钮靠右
  function banner(kind, text, actionBtn) {
    const cls = 'banner' + (kind ? ' ' + kind : '');
    return el('div', { class: cls, role: kind === 'err' ? 'alert' : 'status' },
      el('span', { text }),
      actionBtn || null);
  }

  // ---------------- 模块状态 ----------------
  const S = {
    root: null,
    mounted: false,
    tab: DEFAULT_TAB,
    seqs: { brands: 0, brandProducts: 0, products: 0, meta: 0, brandQuiet: 0, health: 0, duplicates: 0 },
    ignoreBgUntil: 0,
    modal: null, // { kind, dirty, close, confirmClose }
    listenersBound: false,
    bgTimer: null,

    brands: {
      items: [], total: 0, unassigned: 0,
      query: '', active: '', loading: false, error: '',
      selectedId: null,
      productsForBrand: [], productsLoading: false, productsTotal: 0,
    },
    products: {
      items: [], total: 0, loading: false, error: '',
      query: '', brandId: '', unassigned: false, category: '', subcategory: '',
      limit: 20, offset: 0, selected: new Map(), // sku -> product
      batchBrand: '', batchBusy: false,
      categories: [], subcategories: [],
      focusSku: '', focusBanner: '', pageFocus: '',
    },
    health: {
      products: 0, issueTypes: [], items: [], total: 0,
      type: '', query: '', limit: 20, offset: 0, loading: false, error: '', pageFocus: '',
    },
    duplicates: {
      loading: false, error: '', merging: '', summary: null, autoGroups: [], ambiguousGroups: [],
    },
    importState: {
      sourceMode: '', // 'file' or 'path'
      file: null, fileName: '', fileSize: 0, contentBase64: '',
      path: '', reading: false, readingError: '',
      previewing: false, preview: null, previewSig: '', previewError: '',
      confirmed: false, submitting: false, doneResult: null, doneError: '',
      issueFilter: '', previewOffset: 0, step: 1,
    },
  }

  function isVisible() {
    return !!(S.mounted && S.root && !S.root.hidden);
  }

  // 未保存判断：正在读写导入数据，或已在第 3 步勾选确认但还没提交。
  // 只生成过预览不算未保存——重新预览只需一次点击，不值得拦住用户切换页面。
  function importHasUncommitted() {
    const I = S.importState;
    if (I.submitting || I.reading) return true;
    return !!(I.confirmed && I.preview && !I.doneResult);
  }

  function productFormIsDirty() {
    return !!(window.dajuProductForm && typeof window.dajuProductForm.isDirty === 'function' && window.dajuProductForm.isDirty());
  }

  function hasUnsaved() {
    if (!isVisible()) return false;
    if (S.modal && S.modal.dirty) return true;
    // 统一商品表单挂在 body 上，由它自己判断是否有未保存修改
    if (productFormIsDirty()) return true;
    return S.tab === 'import' && importHasUncommitted();
  }

  // 放弃未保存内容：宿主切换页面时只隐藏视图、不调用本模块的 cleanup，这里主动收尾
  function discardUnsaved() {
    closeModalNow();
    if (window.dajuProductForm && typeof window.dajuProductForm.close === 'function') window.dajuProductForm.close(true);
    if (S.tab === 'import') resetImportDraft();
  }

  function canLeave() {
    if (!hasUnsaved()) {
      // 没有改动但商品表单还开着：一并关掉，别让它盖在别的页面上
      if (window.dajuProductForm && window.dajuProductForm.isOpen && window.dajuProductForm.isOpen()) discardUnsaved();
      return true;
    }
    const what = (S.modal && S.modal.dirty) || productFormIsDirty()
      ? '有尚未保存的修改'
      : '导入页中有尚未提交的预览数据';
    const ok = window.confirm(what + '，离开后可能丢失或需要重新预览。\n\n确定离开「商品资料」吗？');
    if (ok) discardUnsaved();
    return ok;
  }

  // ---------------- 外壳与标签页 ----------------
  function mountShell(root) {
    root.classList.add('brd-root');
    root.replaceChildren();
    const app = el('div', { class: 'brd-app' });
    app.appendChild(el('div', { class: 'page-head' },
      el('div', { class: 'page-title-wrap' },
        el('h1', { class: 'page-title', text: '商品资料' }),
        el('p', { class: 'page-desc', 'data-brd-page-desc': '' })),
      el('div', { class: 'page-actions', 'data-brd-page-actions': '' })));
    const tabNav = el('nav', { class: 'tabs', role: 'tablist', 'aria-label': '商品资料功能标签' });
    for (const t of TABS) {
      tabNav.appendChild(el('button', {
        type: 'button', role: 'tab', id: 'brd-tab-btn-' + t.id,
        'data-brd-tab': t.id, 'aria-controls': 'brd-panel-' + t.id, 'aria-selected': 'false',
        text: t.label, onclick: () => requestTab(t.id),
      }));
    }
    const body = el('div', { class: 'brd-body' }, tabNav);
    for (const t of TABS) {
      body.appendChild(el('div', {
        id: 'brd-panel-' + t.id, role: 'tabpanel', 'aria-labelledby': 'brd-tab-btn-' + t.id,
        class: 'brd-tabpanel', 'data-brd-panel': t.id, tabindex: '0', hidden: true,
      }));
    }
    app.appendChild(body);
    app.appendChild(el('div', { class: 'brd-modal-host', 'data-brd-modal-host': '' }));
    root.appendChild(app);
    root.removeEventListener('keydown', onRootKeydown);
    root.addEventListener('keydown', onRootKeydown);
  }

  // 页头的说明与操作随标签页变化：每个标签页只保留一个主操作
  function renderPageChrome() {
    if (!S.root) return;
    const desc = S.root.querySelector('[data-brd-page-desc]');
    if (desc) desc.textContent = TAB_DESC[S.tab] || '';
    const box = S.root.querySelector('[data-brd-page-actions]');
    if (!box || box.dataset.tab === S.tab) return;
    box.dataset.tab = S.tab;
    box.replaceChildren();
    if (S.tab === 'products' || S.tab === 'brands') {
      box.appendChild(el('button', { type: 'button', class: 'btn btn-ghost', text: '刷新', onclick: () => manualRefresh() }));
      box.appendChild(S.tab === 'products'
        ? el('button', { type: 'button', class: 'btn btn-primary', text: '新建商品', onclick: () => openProductCreate() })
        : el('button', { type: 'button', class: 'btn btn-primary', text: '新建品牌', onclick: () => openBrandModal(null) }));
    } else if (S.tab === 'health') {
      box.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '重新体检', onclick: () => loadHealth() }));
    } else if (S.tab === 'duplicates') {
      box.appendChild(el('button', { type: 'button', class: 'btn btn-ghost', text: '刷新', onclick: () => loadDuplicates() }));
    }
  }

  function panelEl(tab) {
    return S.root ? S.root.querySelector('[data-brd-panel="' + tab + '"]') : null;
  }

  function applyTabChrome() {
    if (!S.root) return;
    S.root.querySelectorAll('[data-brd-tab]').forEach((btn) => {
      const active = btn.dataset.brdTab === S.tab;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
      btn.tabIndex = active ? 0 : -1;
      const oldCount = btn.querySelector('.tab-count');
      if (oldCount) oldCount.remove();
      if (btn.dataset.brdTab === 'products' && S.products.unassigned === false && S.brands.unassigned > 0) {
        btn.appendChild(el('span', { class: 'tab-count is-warn', text: '未归属 ' + fmtQty(S.brands.unassigned), title: '有 ' + fmtQty(S.brands.unassigned) + ' 个商品未归属品牌' }));
      } else if (btn.dataset.brdTab === 'brands' && S.brands.total > 0) {
        btn.appendChild(el('span', { class: 'tab-count', text: fmtQty(S.brands.total) }));
      }
    });
    S.root.querySelectorAll('[data-brd-panel]').forEach((p) => {
      const active = p.dataset.brdPanel === S.tab;
      p.hidden = !active;
    });
    renderPageChrome();
  }

  function requestTab(nextTab, opts) {
    if (!TABS.some((t) => t.id === nextTab)) return false;
    if (nextTab === S.tab) {
      const focusSku = opts && opts.sku;
      if (focusSku && nextTab === 'products') focusProductBySku(focusSku);
      return true;
    }
    // 切换标签不弹原生确认框：未保存的编辑弹窗保留打开，用户可继续编辑
    if (S.modal) return false;
    // 离开导入页且放弃未提交预览时重置导入草稿
    if (S.tab === 'import' && (!opts || !opts.keepImport)) resetImportDraft();
    S.tab = nextTab;
    applyTabChrome();
    if (nextTab === 'brands') loadBrands();
    else if (nextTab === 'products') {
      applyProductParams(opts || {});
      renderProductsTab();
      loadProductMeta();
      loadProducts();
      loadBrandsQuiet();
    } else if (nextTab === 'health') loadHealth();
    else if (nextTab === 'duplicates') loadDuplicates();
    else if (nextTab === 'import') renderImportTab();
    return true;
  }

  function applyProductParams(params) {
    const P = S.products;
    if (params.tab || params.sku) {
      P.selected.clear();
      P.offset = 0;
    }
    if (!params.sku && params.query == null && P.queryFromFocus) {
      P.query = '';
      P.queryFromFocus = false;
    }
    if (params.brand_id != null) { P.brandId = String(params.brand_id || ''); P.unassigned = false; }
    if (params.unassigned_brand) { P.unassigned = true; P.brandId = ''; }
    if (params.query != null) P.query = String(params.query || '');
    if (params.category != null) P.category = String(params.category || '');
    P.focusBanner = '';
    if (params.sku) {
      P.focusSku = String(params.sku);
      P.query = String(params.sku);
      P.queryFromFocus = true;
      P.brandId = '';
      P.unassigned = false;
      P.category = '';
      P.subcategory = '';
      P.offset = 0;
    }
  }

  function manualRefresh() {
    if (S.modal) return;
    if (S.tab === 'brands') loadBrands();
    else if (S.tab === 'products') { loadProductMeta(); loadProducts(); loadBrandsQuiet(); }
    else if (S.tab === 'health') loadHealth();
    else if (S.tab === 'duplicates') loadDuplicates();
    else loadBrandsQuiet();
  }

  async function afterWrite() {
    if (host && typeof host.refresh === 'function') {
      S.ignoreBgUntil = Date.now() + 2000;
      try { await host.refresh(); } catch (_) {}
    }
    loadBrandsQuiet();
  }

  function loadBrandsQuiet() {
    // 只更新品牌下拉缓存与角标，不覆盖品牌页表格
    if (S.tab === 'brands') return;
    const seq = ++S.seqs.brandQuiet;
    act('list_brands', {}).then((data) => {
      if (seq !== S.seqs.brandQuiet || !isVisible() || S.tab === 'brands') return;
      S.brands.items = data.items || [];
      S.brands.total = Number(data.total != null ? data.total : S.brands.items.length) || 0;
      S.brands.unassigned = Number(data.unassigned_count) || 0;
      applyTabChrome();
      if (S.tab === 'products') refreshBrandSelectOptions();
    }).catch(() => {});
  }

  // ---------------- 品牌档案页 ----------------
  async function loadBrands() {
    const B = S.brands;
    const seq = ++S.seqs.brands;
    B.loading = true;
    B.error = '';
    renderBrandsTab();
    const args = {};
    if (B.query.trim()) args.query = B.query.trim();
    if (B.active !== '') args.active = B.active === 'true';
    try {
      const data = await act('list_brands', args);
      if (seq !== S.seqs.brands || !isVisible() || S.tab !== 'brands') return;
      B.items = Array.isArray(data.items) ? data.items : [];
      B.total = Number(data.total != null ? data.total : B.items.length) || 0;
      B.unassigned = Number(data.unassigned_count) || 0;
      // 保留有效选中项
      const ids = new Set(B.items.map((b) => String(b.id)));
      if (B.selectedId && !ids.has(String(B.selectedId))) B.selectedId = null;
      if (!B.selectedId && B.items.length) B.selectedId = String(B.items[0].id);
      B.loading = false;
      renderBrandsTab();
      applyTabChrome();
      if (B.selectedId) loadBrandProducts(B.selectedId);
    } catch (err) {
      if (seq !== S.seqs.brands || !isVisible()) return;
      B.loading = false;
      B.error = errText(err);
      renderBrandsTab();
    }
  }

  async function loadBrandProducts(brandId) {
    const B = S.brands;
    const seq = ++S.seqs.brandProducts;
    B.productsLoading = true;
    try {
      const data = await act('list_products', { brand_id: String(brandId), limit: 8, offset: 0 });
      if (seq !== S.seqs.brandProducts || !isVisible() || String(B.selectedId) !== String(brandId)) return;
      B.productsForBrand = data.items || [];
      B.productsTotal = Number(data.total) || 0;
    } catch (_) {
      if (seq !== S.seqs.brandProducts) return;
      B.productsForBrand = [];
      B.productsTotal = 0;
    }
    B.productsLoading = false;
    renderBrandDetail();
  }

  function renderBrandsTab() {
    const panel = panelEl('brands');
    if (!panel) return;
    const B = S.brands;
    const searchFocused = panel.contains(document.activeElement) && document.activeElement.type === 'search';
    const cursor = searchFocused ? document.activeElement.selectionStart : 0;
    const scrollTop = panel.querySelector('.brd-table-wrap')?.scrollTop || 0;
    panel.replaceChildren();

    const qInput = el('input', {
      type: 'search', placeholder: '查编码 / 名称 / 别名…', value: B.query,
      'aria-label': '搜索品牌编码、名称或别名', autocomplete: 'off',
      oninput: (e) => { B.query = e.target.value; searchBrandsDebounced(); },
      onkeydown: (e) => { if (e.key === 'Enter') { searchBrandsDebounced.cancel(); loadBrands(); } },
    });
    const activeSel = el('select', {
      class: 'select auto', 'aria-label': '品牌启用状态筛选',
      onchange: (e) => { B.active = e.target.value; loadBrands(); },
    },
      el('option', { value: '', text: '全部状态' }),
      el('option', { value: 'true', text: '仅启用' }),
      el('option', { value: 'false', text: '已停用' }));
    activeSel.value = B.active;

    const filters = el('div', { class: 'brd-filters' },
      el('div', { class: 'search-field' }, icon('search', 16), qInput),
      activeSel,
      B.unassigned > 0
        ? el('button', {
            type: 'button', class: 'btn btn-accent-soft btn-sm',
            text: '未归属商品 ' + fmtQty(B.unassigned),
            title: '查看尚未归属品牌的商品',
            onclick: () => gotoProducts({ unassigned: true }),
          })
        : null);

    const layout = el('div', { class: 'brd-brands-layout' },
      el('div', { class: 'panel flush' },
        el('div', { class: 'brd-toolbar' }, filters),
        renderBrandTable(B),
        el('div', { class: 'brd-footer' },
          el('span', { text: B.loading ? '正在加载品牌…' : ('共 ' + fmtQty(B.total) + ' 个品牌档案') }),
          B.items.length ? el('span', { text: '点击行预览档案，点击品牌名查看商品' }) : null)));
    const detail = el('aside', { class: 'panel side-panel brd-brand-detail', 'data-brd-brand-detail': '', 'aria-label': '品牌详情' });
    renderBrandDetailInto(detail);
    layout.appendChild(detail);
    panel.appendChild(layout);
    const scroller = panel.querySelector('.brd-table-wrap');
    if (scroller) scroller.scrollTop = scrollTop;
    if (searchFocused) {
      qInput.focus({ preventScroll: true });
      qInput.setSelectionRange(cursor, cursor);
    }
  }

  // 跳到商品列表并带上筛选（品牌页的“查看商品”入口）
  function gotoProducts(f) {
    const p = S.products;
    p.brandId = f.brandId != null ? String(f.brandId) : '';
    p.unassigned = !!f.unassigned;
    p.query = ''; p.category = ''; p.subcategory = '';
    p.offset = 0; p.selected.clear();
    requestTab('products');
  }

  function renderBrandDetail() {
    const hostEl = S.root ? S.root.querySelector('[data-brd-brand-detail]') : null;
    if (hostEl) renderBrandDetailInto(hostEl);
  }

  function renderBrandDetailInto(box) {
    box.replaceChildren();
    const B = S.brands;
    const b = B.items.find((x) => String(x.id) === String(B.selectedId));
    if (!b) {
      box.appendChild(el('div', { class: 'panel-head' }, el('h2', { text: '品牌速览' })));
      box.appendChild(el('div', { class: 'panel-body' },
        el('p', { class: 'text-muted', style: 'margin:0', text: '在左侧列表选择一个品牌，即可快速查看档案与商品示例。' })));
      return;
    }
    box.appendChild(el('div', { class: 'panel-head' },
      el('div', { class: 'page-title-wrap' },
        el('h2', { text: b.name || '（未命名品牌）' }),
        el('p', { class: 'panel-sub mono', text: '编码 ' + (b.code || '—') })),
      el('span', { class: 'tag ' + (b.active ? 'tag-ok' : 'tag-neutral'), text: b.active ? '启用中' : '已停用' })));

    const aliases = Array.isArray(b.aliases) ? b.aliases : [];
    const aliasWrap = el('div', null,
      el('p', { class: 'field-hint', style: 'margin-bottom:6px', text: '品牌别名（' + aliases.length + '）' }),
      aliases.length
        ? el('div', { class: 'brd-alias-chips' }, aliases.map((a) => el('span', { class: 'tag tag-neutral', text: a })))
        : el('p', { class: 'text-muted', style: 'margin:0', text: '暂无别名' }));

    const sampleBox = el('div', null,
      el('p', { class: 'field-hint', style: 'margin-bottom:6px', text: '部分商品（' + (B.productsLoading ? '加载中…' : fmtQty(B.productsTotal)) + '）' }),
      B.productsLoading
        ? el('p', { class: 'text-muted', text: '正在加载商品…' })
        : B.productsForBrand.length
          ? el('div', { class: 'brd-stack', style: 'gap:2px' }, B.productsForBrand.map((p) =>
              el('button', {
                type: 'button', class: 'brd-product-link',
                text: [p.name || p.sku, p.spec, p.unit].filter(Boolean).join(' · '),
                title: '编辑该商品资料', onclick: () => openProductModalFromRow(p, 'brands'),
              })))
          : el('p', { class: 'text-muted', style: 'margin:0', text: '该品牌下暂无商品' }));

    box.appendChild(el('div', { class: 'panel-body brd-stack' },
      el('dl', { class: 'detail-kv' },
        kvRow('商品数量', fmtQty(b.product_count) + ' 个'),
        kvRow('档案版本', 'r' + (b.revision != null ? b.revision : '—')),
        kvRow('备注', b.note || '—')),
      aliasWrap,
      sampleBox,
      el('div', { class: 'row-actions brd-wrap' },
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm',
          text: '查看全部商品 (' + fmtQty(b.product_count) + ')',
          onclick: () => gotoProducts({ brandId: b.id }),
        }),
        el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '编辑', onclick: () => openBrandModal(b) }),
        el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '合并到其他品牌', onclick: () => openMergeModal(b) }))));
  }

  function kvRow(k, v) {
    return el('div', null, el('dt', { text: k }), el('dd', { text: v }));
  }

  const searchBrandsDebounced = debounce(() => loadBrands(), 320);

  function renderBrandTable(B) {
    if (B.loading && !B.items.length) {
      return el('div', { class: 'brd-table-wrap' }, el('table', { class: 'data-table' },
        el('tbody', null, [1, 2, 3].map(() => el('tr', null,
          el('td', { colspan: 5, class: 'text-muted', style: 'padding:18px 16px', text: '正在加载品牌档案…' }))))));
    }
    if (B.error) {
      return el('div', { class: 'panel-body' }, banner('err', '品牌列表加载失败：' + B.error,
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '重试', onclick: () => loadBrands() })));
    }
    if (!B.items.length) {
      const hasFilter = !!(B.query.trim() || B.active !== '');
      return emptyState(
        hasFilter ? '没有符合条件的品牌' : '还没有品牌档案',
        hasFilter ? '试试清空搜索词或切换状态筛选。' : '新建一个品牌，或在「资料导入」中导入商品资料后自动归纳品牌。',
        hasFilter ? '清空筛选' : '新建品牌',
        () => {
          if (hasFilter) { B.query = ''; B.active = ''; loadBrands(); }
          else openBrandModal(null);
        });
    }
    const thead = el('thead', null, el('tr', null,
      el('th', { text: '品牌 / 编码', style: 'min-width:170px' }),
      el('th', { text: '别名' }),
      el('th', { text: '商品数' }),
      el('th', { text: '状态' }),
      el('th', { class: 'brd-col-actions', text: '操作' })));

    const tbody = el('tbody');
    for (const b of B.items) {
      const aliases = Array.isArray(b.aliases) ? b.aliases : [];
      const shownAliases = aliases.slice(0, 4);
      const isSel = String(B.selectedId) === String(b.id);
      tbody.appendChild(el('tr', {
        class: 'clickable' + (isSel ? ' is-selected' : '') + (b.active ? '' : ' is-inactive'),
        tabindex: '0',
        onclick: (e) => {
          if (e.target.closest('button') || e.target.closest('a') || e.target.closest('input')) return;
          B.selectedId = String(b.id);
          renderBrandsTab();
          loadBrandProducts(b.id);
        },
        onkeydown: (e) => {
          if (e.target.closest('button') || e.target.closest('a') || e.target.closest('input')) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            B.selectedId = String(b.id);
            renderBrandsTab();
            loadBrandProducts(b.id);
            setTimeout(() => {
              const row = Array.from(S.root.querySelectorAll('[data-brd-panel="brands"] tbody tr'))
                .find((tr) => tr.dataset.brandId === String(b.id));
              if (row) row.focus({ preventScroll: true });
            }, 0);
          }
        },
        'data-brand-id': String(b.id),
      },
        el('td', null,
          el('button', {
            type: 'button', class: 'cell-btn', text: b.name || '（未命名）', title: '查看该品牌下的商品',
            onclick: () => gotoProducts({ brandId: b.id }),
          }),
          el('div', { class: 'cell-sub mono', text: b.code ? ('编码 ' + b.code) : '—' })),
        el('td', null, aliases.length
          ? el('div', { class: 'brd-pill-list' },
              shownAliases.map((a) => el('span', { class: 'tag tag-neutral', text: a })),
              aliases.length > shownAliases.length ? el('span', { class: 'text-muted', text: '+' + (aliases.length - shownAliases.length) }) : null)
          : el('span', { class: 'text-muted', text: '—' })),
        el('td', { class: 'num' }, el('button', {
          type: 'button', class: 'cell-btn num', text: fmtQty(b.product_count),
          'aria-label': '查看 ' + (b.name || '品牌') + ' 的 ' + fmtQty(b.product_count) + ' 个商品',
          title: '在商品列表中查看', onclick: () => gotoProducts({ brandId: b.id }),
        })),
        el('td', null,
          b.merged_into
            ? el('span', { class: 'tag tag-neutral', text: '已合并' })
            : el('span', { class: 'tag ' + (b.active ? 'tag-ok' : 'tag-neutral'), text: b.active ? '启用' : '停用' })),
        el('td', { class: 'brd-col-actions' },
          el('div', { class: 'row-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '编辑', onclick: () => openBrandModal(b) }),
            !b.merged_into ? el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '合并', onclick: () => openMergeModal(b) }) : null,
            !b.merged_into ? el('button', {
              type: 'button', class: 'btn btn-ghost btn-xs', text: b.active ? '停用' : '启用',
              onclick: (e) => toggleBrandActive(b, e.currentTarget),
            }) : null))));
    }
    return el('div', { class: 'brd-table-wrap' }, el('table', { class: 'data-table', style: 'min-width:640px' }, thead, tbody));
  }
  async function toggleBrandActive(b, btn) {
    if (btn) btn.disabled = true;
    const next = !b.active;
    if (!next && Number(b.product_count) > 0) {
      if (!window.confirm('品牌「' + b.name + '」下还有 ' + fmtQty(b.product_count) + ' 个商品。\n停用后不会解除这些商品的归属，但新建或归类时将不再推荐选择。\n\n确定停用吗？')) {
        if (btn) btn.disabled = false;
        return;
      }
    }
    try {
      await act('save_brand', {
        id: b.id, active: next, expected_revision: b.revision, request_id: uuid(),
      });
      toast('已' + (next ? '启用' : '停用') + '品牌「' + b.name + '」');
      await afterWrite();
      loadBrands();
    } catch (err) {
      toast(errText(err), true);
      if (btn) btn.disabled = false;
      if (err && /REVISION|CONFLICT/i.test(err.code || '')) loadBrands();
    }
  }

  // 通用弹窗管理（挂在 .brd-root 内，离开视图时一并隐藏）
  function openModalShell(kind, opts) {
    const hostEl = S.root.querySelector('[data-brd-modal-host]');
    const prevFocus = document.activeElement;
    const titleId = 'brd-modal-title-' + Date.now().toString(36);
    const body = el('div', { class: 'brd-modal-body' });
    const foot = el('div', { class: 'brd-modal-foot' });
    const modalBox = el('div', { class: 'brd-modal' + (opts.wide ? ' brd-modal-wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId },
      el('div', { class: 'brd-modal-head' },
        el('div', null, el('h3', { id: titleId, text: opts.title }), opts.subtitle ? el('p', { class: 'brd-modal-sub', text: opts.subtitle }) : null),
        el('button', { type: 'button', class: 'brd-modal-x', 'aria-label': '关闭弹窗', text: '×', onclick: () => requestCloseModal() })),
      body, foot);
    const backdrop = el('div', {
      class: 'brd-backdrop',
      onclick: (e) => { if (e.target === backdrop) requestCloseModal(); },
    }, modalBox);

    const stateObj = {
      kind, dirty: false, body, foot, modalBox, backdrop, prevFocus,
      close: () => closeModalNow(),
    };
    if (S.modal) closeModalNow();
    S.modal = stateObj;
    hostEl.replaceChildren(backdrop);
    setTimeout(() => {
      const target = modalBox.querySelector('[autofocus]') || modalBox.querySelector('input, select, textarea, button');
      if (target) target.focus();
    }, 20);
    return stateObj;
  }

  function requestCloseModal() {
    if (!S.modal) return;
    if (S.modal.dirty && !window.confirm('当前修改尚未保存，确定放弃并关闭吗？')) return;
    closeModalNow();
  }

  function closeModalNow() {
    if (!S.modal) return;
    const prev = S.modal.prevFocus;
    S.modal.backdrop.remove();
    S.modal = null;
    if (prev && typeof prev.focus === 'function' && document.contains(prev)) prev.focus();
  }

  function onRootKeydown(e) {
    if (!S.modal) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      requestCloseModal();
    } else if (e.key === 'Tab') {
      const focusables = Array.from(S.modal.modalBox.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'))
        .filter((n) => n.offsetParent !== null);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    }
  }

  // ---------------- 品牌新增 / 编辑弹窗 ----------------
  function openBrandModal(brand) {
    const isEdit = !!brand;
    const M = openModalShell(isEdit ? 'brand-edit' : 'brand-create', {
      title: isEdit ? '编辑品牌档案' : '新建品牌',
      subtitle: isEdit ? ('编码 ' + (brand.code || '—') + ' · 当前版本 r' + brand.revision) : '创建后可在商品资料中为商品指定该品牌',
    });
    const errBoxId = 'brd-brand-err-' + Date.now().toString(36);
    const codeIn = el('input', {
      class: 'input', maxlength: 60, placeholder: '如 BR-001（可留空）', value: brand ? (brand.code || '') : '',
      'aria-describedby': errBoxId,
    });
    const nameIn = el('input', {
      class: 'input', maxlength: 120, required: true, placeholder: '请输入品牌名称', value: brand ? (brand.name || '') : '', autofocus: true,
      'aria-describedby': errBoxId,
    });
    const aliasIn = el('textarea', {
      placeholder: '多个别名用逗号或换行分隔，例如：\n阿里山\nA-Li-Shan',
      text: brand && Array.isArray(brand.aliases) ? brand.aliases.join('，') : '',
    });
    const noteIn = el('textarea', { maxlength: 500, placeholder: '选填，记录品牌来源或备注', text: brand ? (brand.note || '') : '' });
    const activeIn = el('input', { type: 'checkbox', checked: brand ? !!brand.active : true });
    const errBox = el('div', { class: 'span-2', id: errBoxId, hidden: true });

    const form = el('form', {
      onsubmit: (e) => { e.preventDefault(); save(); },
      oninput: () => {
        M.dirty = true;
        errBox.hidden = true;
        nameIn.removeAttribute('aria-invalid');
      },
    },
      el('div', { class: 'form-grid' },
        makeFormField('品牌名称 *', nameIn),
        makeFormField('品牌编码', codeIn),
        makeFormField('品牌别名', aliasIn, { full: true, hint: '支持中英文别名，导入和合并时有助于识别同一品牌。' }),
        makeFormField('备注', noteIn, { full: true }),
        el('label', { class: 'switch span-2' }, activeIn, el('span', { class: 'switch-track' }), '启用该品牌（停用不影响已有商品库存）'),
        errBox));

    const saveBtn = el('button', { type: 'button', class: 'btn btn-primary', text: isEdit ? '保存修改' : '创建品牌' });
    // 通过点击提交表单（保持表单语义与回车提交）
    saveBtn.addEventListener('click', () => form.requestSubmit());
    M.body.appendChild(form);
    M.foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: () => requestCloseModal() }));
    M.foot.appendChild(saveBtn);

    async function save() {
      errBox.hidden = true;
      const name = nameIn.value.trim();
      if (!name) {
        nameIn.setAttribute('aria-invalid', 'true');
        errBox.hidden = false;
        errBox.appendChild(banner('err', '请填写品牌名称'));
        nameIn.focus();
        return;
      }
      nameIn.removeAttribute('aria-invalid');
      const rawAliases = aliasIn.value.split(/[,，;；\n\r]+/).map((s) => s.trim()).filter(Boolean);
      const aliases = Array.from(new Set(rawAliases));
      saveBtn.disabled = true;
      saveBtn.textContent = '保存中…';
      const args = {
        name,
        code: codeIn.value.trim(),
        aliases,
        note: noteIn.value.trim(),
        active: activeIn.checked,
        request_id: uuid(),
      };
      if (!isEdit && !args.code) delete args.code;
      if (isEdit) {
        args.id = brand.id;
        args.expected_revision = brand.revision;
      }
      try {
        const data = await act('save_brand', args);
        M.dirty = false;
        closeModalNow();
        toast(isEdit ? '品牌「' + name + '」已更新' : '品牌「' + name + '」已创建');
        await afterWrite();
        if (data && data.brand && data.brand.id != null) S.brands.selectedId = String(data.brand.id);
        if (S.tab === 'brands') loadBrands();
      } catch (err) {
        errBox.hidden = false;
        errBox.replaceChildren(banner('err', errText(err)));
        saveBtn.disabled = false;
        saveBtn.textContent = isEdit ? '保存修改' : '创建品牌';
        if (/名称|name/i.test(err.message || '')) nameIn.setAttribute('aria-invalid', 'true');
      }
    }
  }

  // ---------------- 品牌合并弹窗 ----------------
  async function openMergeModal(source) {
    const M = openModalShell('brand-merge', {
      title: '合并品牌：' + (source.name || ''),
      subtitle: '将源品牌商品迁移到目标品牌，并保留别名',
    });
    let allBrands = S.brands.items.filter((b) => !b.merged_into && b.active);
    const targetSel = el('select', { class: 'select' });
    const previewBox = el('div', { class: 'brd-stack' });
    const confirmIn = el('input', { type: 'checkbox' });
    const confirmLabel = el('span', { class: 'brd-confirm-text' });
    const confirmBox = el('label', { class: 'brd-confirm-box' }, confirmIn, confirmLabel);
    confirmBox.hidden = true;
    const errBox = el('div', { class: 'span-2', hidden: true });
    const execBtn = el('button', { type: 'button', class: 'btn btn-primary', text: '确认合并', disabled: true });
    let targetObj = null;
    let mergedDone = false;

    function fillTargets() {
      targetSel.replaceChildren(el('option', { value: '', text: '请选择要并入的目标品牌…' }));
      for (const b of allBrands) {
        if (String(b.id) === String(source.id)) continue;
        targetSel.appendChild(el('option', { value: String(b.id), text: (b.name || '') + (b.code ? '（' + b.code + '）' : '') + ' · 现有 ' + fmtQty(b.product_count) + ' 个商品' }));
      }
    }

    function renderPreview() {
      previewBox.replaceChildren();
      confirmBox.hidden = true;
      confirmIn.checked = false;
      execBtn.disabled = true;
      targetObj = allBrands.find((b) => String(b.id) === targetSel.value) || null;
      if (!targetObj) {
        previewBox.appendChild(el('p', { class: 'text-muted', style: 'margin:0', text: '选择目标品牌后，这里会显示迁移商品数量与别名保留预览。' }));
        return;
      }
      const srcCount = Number(source.product_count) || 0;
      const tgtCount = Number(targetObj.product_count) || 0;
      const srcAliases = Array.isArray(source.aliases) ? source.aliases.slice() : [];
      const mergedAliases = Array.from(new Set([...(Array.isArray(targetObj.aliases) ? targetObj.aliases : []), source.name].concat(srcAliases))).filter(Boolean);
      previewBox.appendChild(el('dl', { class: 'kv-table' },
        kvRow('合并方向', (source.name || '') + ' → ' + (targetObj.name || '')),
        kvRow('迁移商品', fmtQty(srcCount) + ' 个'),
        kvRow('目标品牌商品数', fmtQty(tgtCount) + ' → ' + fmtQty(tgtCount + srcCount) + ' 个'),
        kvRow('合并后保留的别名', mergedAliases.join('、'))));
      previewBox.appendChild(el('p', { class: 'field-hint', text: '源品牌档案将停用并标记合并去向；商品库存与历史单据保持不变。' }));
      confirmLabel.textContent = '';
      confirmLabel.appendChild(el('strong', { text: '我确认将「' + source.name + '」的 ' + fmtQty(srcCount) + ' 个商品并入「' + targetObj.name + '」' }));
      confirmLabel.appendChild(document.createTextNode('，并保留上述别名。'));
      confirmBox.hidden = false;
      updateExec();
    }
    function updateExec() {
      execBtn.disabled = !(targetObj && confirmIn.checked);
    }

    M.body.replaceChildren(
      el('div', { class: 'brd-stack' },
        banner('info', '合并是不可轻易撤销的资料归类操作，请核对下方迁移数量与别名清单。确认合并后才会写入。'),
        makeFormField('目标品牌', targetSel, { full: true }),
        previewBox, confirmBox, errBox));
    fillTargets();

    targetSel.addEventListener('change', renderPreview);
    confirmIn.addEventListener('change', updateExec);
    M.foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: () => requestCloseModal() }));
    M.foot.appendChild(execBtn);
    renderPreview();

    // 拉取最新品牌列表以保证 revision 准确
    try {
      const fresh = await act('list_brands', {});
      if (S.modal !== M || mergedDone) return;
      const all = (fresh.items || []).filter((b) => !b.merged_into && b.active);
      allBrands = all;
      const prevVal = targetSel.value;
      fillTargets();
      targetSel.value = prevVal;
      if (targetSel.value) renderPreview();
    } catch (_) {}

    execBtn.addEventListener('click', async () => {
      if (!targetObj || !confirmIn.checked || execBtn.disabled) return;
      execBtn.disabled = true;
      execBtn.textContent = '正在合并…';
      errBox.hidden = true;
      try {
        const data = await act('merge_brands', {
          source_id: source.id,
          target_id: targetObj.id,
          source_revision: source.revision,
          target_revision: targetObj.revision,
          request_id: uuid(),
        });
        mergedDone = true;
        closeModalNow();
        const moved = data && data.moved_products != null ? data.moved_products : (source.product_count || 0);
        toast('已合并品牌：迁移 ' + fmtQty(moved) + ' 个商品至「' + (data && data.target && data.target.name ? data.target.name : targetObj.name) + '」');
        await afterWrite();
        if (S.tab === 'brands') loadBrands();
      } catch (err) {
        errBox.hidden = false;
        errBox.replaceChildren(banner('err', '合并失败：' + errText(err) + '（未执行写入的请刷新重试）'));
        execBtn.textContent = '确认合并';
        updateExec();
      }
    });
  }

  // ---------------- 商品资料页 ----------------
  async function loadProductMeta() {
    const seq = ++S.seqs.meta;
    try {
      const data = await act('list_catalog_categories', {});
      if (seq !== S.seqs.meta || !isVisible()) return;
      S.products.categories = data.categories || [];
      S.products.subcategories = data.subcategories || [];
      renderCategoryFilterOptions();
    } catch (_) {}
  }

  function refreshBrandSelectOptions() {
    if (!S.root || S.tab !== 'products') return;
    const sel = S.root.querySelector('[data-brd-product-brand]');
    if (sel) {
      const prev = sel.value;
      fillBrandOptions(sel, prev, '全部品牌');
    }
    const batchSel = S.root.querySelector('[data-brd-batch-brand]');
    if (batchSel) fillBrandOptions(batchSel, S.products.batchBrand, '选择目标品牌…');
  }

  function fillBrandOptions(sel, current, allLabel) {
    sel.replaceChildren(el('option', { value: '', text: allLabel }));
    const list = S.brands.items.filter((b) => !b.merged_into && (b.active || String(b.id) === String(current)));
    for (const b of list) {
      sel.appendChild(el('option', { value: String(b.id), text: b.name + (b.active ? '' : '（已停用）') }));
    }
    if (current && !list.some((b) => String(b.id) === String(current))) {
      sel.appendChild(el('option', { value: String(current), text: '当前品牌（已合并或停用）' }));
    }
    sel.value = current || '';
  }

  function renderCategoryFilterOptions() {
    if (!S.root || S.tab !== 'products') return;
    const P = S.products;
    const catSel = S.root.querySelector('[data-brd-product-cat]');
    if (catSel) {
      catSel.replaceChildren(el('option', { value: '', text: '全部品类' }));
      const opts = P.categories.map((c) => c.name);
      if (P.category && !opts.includes(P.category)) opts.push(P.category);
      for (const name of opts) catSel.appendChild(el('option', { value: name, text: name }));
      catSel.value = P.category;
    }
    const subSel = S.root.querySelector('[data-brd-product-subcat]');
    if (subSel) {
      subSel.replaceChildren(el('option', { value: '', text: '全部子类' }));
      const opts = P.subcategories.map((c) => c.name);
      if (P.subcategory && !opts.includes(P.subcategory)) opts.push(P.subcategory);
      for (const name of opts) subSel.appendChild(el('option', { value: name, text: name }));
      subSel.value = P.subcategory;
    }
  }

  async function loadProducts() {
    const P = S.products;
    const seq = ++S.seqs.products;
    P.loading = true;
    P.error = '';
    renderProductsTableOnly();
    const args = { limit: P.limit, offset: P.offset };
    if (P.query.trim()) args.query = P.query.trim();
    if (P.unassigned) args.unassigned_brand = true;
    else if (P.brandId) args.brand_id = P.brandId;
    if (P.category) args.category = P.category;
    if (P.subcategory) args.subcategory = P.subcategory;
    try {
      const data = await act('list_products', args);
      if (seq !== S.seqs.products || !isVisible()) return;
      P.items = Array.isArray(data.items) ? data.items : [];
      P.total = Number(data.total != null ? data.total : P.items.length) || 0;
      P.loading = false;
      // 保留勾选时的版本号；后台刷新不能代用户接受并发改动。
      renderProductsTableOnly();
      applyTabChrome();
      maybeOpenFocusSku();
    } catch (err) {
      if (seq !== S.seqs.products || !isVisible()) return;
      P.loading = false;
      P.error = errText(err);
      renderProductsTableOnly();
    }
  }

  // 支持 host.openView('brands', {tab:'products', sku:'...'}) 定位并打开编辑
  async function focusProductBySku(sku) {
    const P = S.products;
    P.focusSku = String(sku || '');
    if (!P.focusSku) return;
    if (S.tab !== 'products') {
      requestTab('products', { sku: P.focusSku });
      return;
    }
    P.query = P.focusSku;
    P.brandId = ''; P.unassigned = false; P.category = ''; P.subcategory = ''; P.offset = 0;
    const q = S.root.querySelector('[data-brd-product-query]');
    if (q) q.value = P.query;
    renderProductsTab();
    loadProducts();
  }

  async function maybeOpenFocusSku() {
    const sku = S.products.focusSku;
    if (!sku || S.tab !== 'products') return;
    // 若商品已在当前页结果中，直接打开编辑弹窗
    let found = S.products.items.find((p) => String(p.sku) === String(sku));
    S.products.focusSku = '';
    if (!found) {
      try {
        const data = await act('list_products', { sku: String(sku), limit: 10, offset: 0 });
        found = (data.items || []).find((p) => String(p.sku) === String(sku)) || (data.items || [])[0];
      } catch (_) {}
    }
    if (!found) {
      S.products.focusBanner = '未找到商品编码「' + sku + '」对应的商品，请检查编码是否正确。';
      renderProductsTab();
      return;
    }
    S.products.focusBanner = '已定位商品「' + (found.name || found.sku) + '」，编辑保存后将返回商品列表。';
    renderProductsTab();
    openProductModalFromRow(found, 'products');
  }

  function renderProductsTab() {
    const panel = panelEl('products');
    if (!panel) return;
    panel.replaceChildren();

    const P = S.products;
    const qInput = el('input', {
      type: 'search', placeholder: '搜索名称 / 编码 / 条码 / 规格…', value: P.query,
      'aria-label': '搜索商品资料', 'data-brd-product-query': '', autocomplete: 'off',
      oninput: (e) => { P.query = e.target.value; productSearchDebounced(); },
      onkeydown: (e) => { if (e.key === 'Enter') { productSearchDebounced.cancel(); P.offset = 0; loadProducts(); } },
    });
    const brandSel = el('select', {
      class: 'select auto', 'data-brd-product-brand': '', 'aria-label': '按品牌筛选',
      onchange: (e) => { P.brandId = e.target.value; if (P.brandId) P.unassigned = false; P.offset = 0; loadProducts(); },
    });
    fillBrandOptions(brandSel, P.brandId, '全部品牌');

    const unassignedChip = el('label', { class: 'check-chip' },
      el('input', {
        type: 'checkbox', checked: P.unassigned,
        onchange: (e) => { P.unassigned = e.target.checked; if (P.unassigned) P.brandId = ''; P.offset = 0; renderProductsTab(); loadProducts(); },
      }),
      el('span', { text: '仅看未归属品牌' }));

    const catSel = el('select', {
      class: 'select auto', 'data-brd-product-cat': '', 'aria-label': '按品类筛选',
      onchange: (e) => { P.category = e.target.value; P.offset = 0; loadProducts(); },
    }, el('option', { value: '', text: '全部品类' }));
    const subSel = el('select', {
      class: 'select auto', 'data-brd-product-subcat': '', 'aria-label': '按子类筛选',
      onchange: (e) => { P.subcategory = e.target.value; P.offset = 0; loadProducts(); },
    }, el('option', { value: '', text: '全部子类' }));

    const hasFilter = !!(P.query || P.brandId || P.unassigned || P.category || P.subcategory);
    const toolbar = el('div', { class: 'brd-toolbar' },
      el('div', { class: 'brd-filters' },
        el('div', { class: 'search-field' }, icon('search', 16), qInput),
        brandSel, unassignedChip, catSel, subSel,
        hasFilter
          ? el('button', {
              type: 'button', class: 'btn btn-ghost btn-sm', text: '重置筛选',
              onclick: () => {
                Object.assign(P, { query: '', brandId: '', unassigned: false, category: '', subcategory: '', offset: 0, focusBanner: '' });
                P.selected.clear();
                renderProductsTab();
                loadProducts();
              },
            })
          : null));

    panel.appendChild(el('div', { class: 'panel flush', 'data-brd-products-box': '' },
      toolbar,
      el('div', { 'data-brd-products-tablehost': '' })));
    renderCategoryFilterOptions();
    renderProductsTableOnly();
  }

  const productSearchDebounced = debounce(() => {
    S.products.offset = 0;
    loadProducts();
  }, 350);

  function renderProductsTableOnly() {
    if (S.tab !== 'products') return;
    const hostBox = S.root.querySelector('[data-brd-products-tablehost]');
    if (!hostBox) return;
    const P = S.products;
    hostBox.replaceChildren();
    if (P.focusBanner) hostBox.appendChild(el('div', { class: 'panel-body', style: 'padding-bottom:0' }, banner('info', P.focusBanner)));

    // 批量操作条：勾选商品后出现归类 / 清空品牌归属
    const pageSkus = P.items.map((p) => String(p.sku));
    const selectedOnPage = pageSkus.filter((s) => P.selected.has(s)).length;
    const allChecked = pageSkus.length > 0 && selectedOnPage === pageSkus.length;
    const pageCheck = el('input', {
      type: 'checkbox', checked: allChecked, 'aria-label': '全选本页商品',
      onchange: (e) => {
        if (e.target.checked) P.items.forEach((p) => P.selected.set(String(p.sku), p));
        else pageSkus.forEach((s) => P.selected.delete(s));
        renderProductsTableOnly();
      },
    });
    if (selectedOnPage > 0 && selectedOnPage < pageSkus.length) pageCheck.indeterminate = true;

    const batchBar = el('div', { class: 'brd-batchbar' },
      el('label', { class: 'check-chip' }, pageCheck, el('span', { text: '全选本页' })),
      P.selected.size
        ? el('span', { class: 'muted-count', text: '已选 ' + fmtQty(P.selected.size) + ' 项' + (selectedOnPage && P.selected.size > selectedOnPage ? '（跨页累计）' : '') })
        : el('span', { class: 'text-muted', style: 'font-size:var(--fs-12)', text: '勾选商品后可批量归类到品牌' }));

    if (P.selected.size) {
      const batchSel = el('select', {
        class: 'select sm auto', 'data-brd-batch-brand': '', 'aria-label': '批量归类目标品牌',
        onchange: (e) => { P.batchBrand = e.target.value; updateBatchButtons(); },
      });
      fillBrandOptions(batchSel, P.batchBrand, '选择目标品牌…');
      const assignBtn = el('button', {
        type: 'button', class: 'btn btn-primary btn-sm', text: '批量归类',
        disabled: P.batchBusy || !P.batchBrand,
        'data-brd-batch-assign': '',
        onclick: () => batchAssignBrand(false),
      });
      const clearBrandBtn = el('button', {
        type: 'button', class: 'btn btn-danger btn-sm', text: '清空品牌归属',
        disabled: P.batchBusy,
        'data-brd-batch-clear': '',
        onclick: () => batchAssignBrand(true),
      });
      batchBar.appendChild(el('span', { class: 'brd-batch-spacer' }));
      batchBar.appendChild(el('div', { class: 'brd-batch-controls' },
        el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '清除选择', onclick: () => { P.selected.clear(); renderProductsTableOnly(); } }),
        batchSel, assignBtn, clearBrandBtn));
      function updateBatchButtons() {
        assignBtn.disabled = P.batchBusy || P.selected.size === 0 || !P.batchBrand;
        clearBrandBtn.disabled = P.batchBusy || P.selected.size === 0;
      }
    }

    let content;
    if (P.loading && !P.items.length) {
      content = emptyState('正在加载商品资料…', '');
    } else if (P.error) {
      content = el('div', { class: 'panel-body' }, banner('err', '商品列表加载失败：' + P.error,
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '重试', onclick: () => loadProducts() })));
    } else if (!P.items.length) {
      const filtered = !!(P.query.trim() || P.brandId || P.unassigned || P.category || P.subcategory);
      content = emptyState(
        filtered ? '没有符合条件的商品' : '还没有商品档案',
        filtered ? '可调整筛选条件，或点「重置筛选」。' : '新建第一个商品，或到「资料导入」批量导入 .xls 商品资料表。',
        filtered ? '清空筛选' : '新建商品',
        () => {
          if (filtered) {
            Object.assign(P, { query: '', brandId: '', unassigned: false, category: '', subcategory: '', offset: 0 });
            renderProductsTab(); loadProducts();
          } else openProductCreate();
        });
    } else {
      const thead = el('thead', null, el('tr', null,
        el('th', { style: 'width:40px' }, el('span', { class: 'sr-only', text: '选择' })),
        el('th', { text: '商品 / 编码' }),
        el('th', { text: '品牌' }),
        el('th', { text: '品类 / 子类' }),
        el('th', { text: '规格 / 条码 / 单位' }),
        el('th', { text: '参考价（元）' }),
        el('th', { class: 'num', text: '库存 / 预警' }),
        el('th', { class: 'brd-col-actions', text: '操作' })));
      const tbody = el('tbody');
      const priceLabel = { purchase_price_cents: '进', min_sale_price_cents: '最低', sale_price_cents: '一价', sale_price2_cents: '二价' };
      for (const p of P.items) {
        const sku = String(p.sku);
        const cb = el('input', {
          type: 'checkbox', checked: P.selected.has(sku), 'aria-label': '选择商品 ' + (p.name || sku),
          onchange: (e) => {
            if (e.target.checked) P.selected.set(sku, p);
            else P.selected.delete(sku);
            renderProductsTableOnly();
          },
        });
        const prices = PRICE_FIELDS.map((f) =>
          el('span', { class: 'cell-sub', title: f.label }, priceLabel[f.key] + ' ' + fmtMoney(p[f.key])));
        tbody.appendChild(el('tr', { class: P.selected.has(sku) ? 'is-selected' : '' },
          el('td', null, cb),
          el('td', null,
            el('button', { type: 'button', class: 'cell-btn', text: p.name || '（未命名）', title: '编辑商品资料', onclick: () => openProductModalFromRow(p, 'products') }),
            el('div', { class: 'cell-sub mono', text: sku })),
          el('td', null,
            p.brand
              ? el('span', { class: 'tag tag-neutral', title: p.brand_source ? brandSourceLabel(p.brand_source) : '', text: p.brand })
              : el('span', { class: 'tag tag-amber', text: '未归属品牌' })),
          el('td', null,
            el('div', { text: p.category || '—' }),
            el('div', { class: 'cell-sub', text: p.subcategory || '无子类' })),
          el('td', null,
            el('div', { text: p.spec || '—' }),
            el('div', { class: 'cell-sub mono', text: (p.barcode ? '条码 ' + p.barcode : '无条码') + ' · 单位 ' + (p.unit || '—') })),
          el('td', null, el('div', { class: 'brd-price-grid' }, prices)),
          el('td', { class: 'num' },
            el('div', { text: fmtQty(p.stock) }),
            el('div', { class: 'cell-sub', text: '预警 ' + (p.low_stock != null ? p.low_stock : '—') })),
          el('td', { class: 'brd-col-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '编辑资料', onclick: () => openProductModalFromRow(p, 'products') }),
            el('button', {
              type: 'button', class: 'btn btn-ghost btn-sm btn-text-danger', text: '删除',
              onclick: async () => {
                const delFn = (host && typeof host.deleteProducts === 'function') ? host.deleteProducts : (window.dajuHost && window.dajuHost.deleteProducts);
                if (typeof delFn === 'function') {
                  delFn([p.sku], { onDone: () => { try { loadProducts(); loadCatalogMeta && loadCatalogMeta(); } catch (_) {} } });
                } else {
                  toast('删除功能未就绪，请刷新页面后重试', true);
                }
              },
            }))));
      }
      content = el('div', { class: 'brd-table-wrap' }, el('table', { class: 'data-table', style: 'min-width:1050px' }, thead, tbody));
    }

    const totalPages = Math.max(1, Math.ceil(P.total / P.limit));
    const curPage = Math.floor(P.offset / P.limit) + 1;
    const sizeSel = el('select', {
      class: 'select sm auto', 'aria-label': '每页显示条数',
      onchange: (e) => { P.limit = Number(e.target.value) || 20; P.offset = 0; loadProducts(); },
    });
    for (const n of [20, 50, 100]) {
      const o = el('option', { value: String(n), text: n + ' 条/页' });
      if (P.limit === n) o.selected = true;
      sizeSel.appendChild(o);
    }
    const footer = el('div', { class: 'brd-footer' },
      el('span', { text: '共 ' + fmtQty(P.total) + ' 个商品 · 第 ' + curPage + ' / ' + totalPages + ' 页' + (P.loading ? ' · 刷新中…' : '') }),
      el('div', { class: 'brd-pager' },
        sizeSel,
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '上一页', 'data-brd-page': 'prev',
          disabled: P.offset <= 0 || P.loading,
          onclick: () => { P.pageFocus = 'prev'; P.offset = Math.max(0, P.offset - P.limit); loadProducts(); },
        }),
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '下一页', 'data-brd-page': 'next',
          disabled: P.offset + P.limit >= P.total || P.loading,
          onclick: () => { P.pageFocus = 'next'; P.offset += P.limit; loadProducts(); },
        })));

    hostBox.appendChild(batchBar);
    hostBox.appendChild(content);
    hostBox.appendChild(footer);
    if (!P.loading && P.pageFocus) {
      const want = P.pageFocus;
      P.pageFocus = '';
      setTimeout(() => {
        let target = hostBox.querySelector('[data-brd-page="' + want + '"]');
        if (target && target.disabled) target = hostBox.querySelector('[data-brd-page]:not([disabled])');
        if (target) { try { target.focus({ preventScroll: true }); } catch (_) { target.focus(); } }
      }, 0);
    }
  }
  function brandSourceLabel(src) {
    const map = { manual: '手动指定', import: '导入识别', inferred_name: '品名识别', alias: '别名匹配', source: '原表类别', backfill: '旧档案', conflict: '待复核' };
    return map[src] || String(src);
  }

  async function batchAssignBrand(clear) {
    const P = S.products;
    const items = Array.from(P.selected.values()).map((p) => ({ sku: p.sku, expected_revision: p.catalog_revision }));
    if (!items.length || P.batchBusy) return;
    if (clear && !window.confirm('确定清空所选 ' + items.length + ' 个商品的品牌归属吗？商品本身不会被删除。')) return;
    P.batchBusy = true;
    renderProductsTableOnly();
    try {
      const data = await act('assign_product_brand', {
        brand_id: clear ? null : String(P.batchBrand),
        items,
        request_id: uuid(),
      });
      const updated = data && data.updated != null ? data.updated : items.length;
      toast(clear ? ('已清空 ' + updated + ' 个商品的品牌归属') : ('已将 ' + updated + ' 个商品归类到所选品牌'));
      P.batchBusy = false;
      P.selected.clear();
      await afterWrite();
      loadProducts();
    } catch (err) {
      P.batchBusy = false;
      renderProductsTableOnly();
      toast('批量归类未完成：' + errText(err), true);
      loadProducts();
    }
  }

  // 新建商品：统一商品表单（建档走 create_product）
  function openProductCreate(prefill) {
    if (!host || typeof host.openProductModal !== 'function') { toast('商品表单模块未加载', true); return; }
    host.openProductModal(prefill || {});
  }

  // 编辑商品资料（商品列表 / 资料体检 / 品牌速览共用）：统一商品表单，只提交改动过的字段
  function openProductModalFromRow(p, origin, rawIssues) {
    if (!host || typeof host.openProductForm !== 'function') { toast('商品表单模块未加载', true); return; }
    const issues = Array.isArray(rawIssues) && rawIssues.length ? rawIssues : (p.issues || []);
    host.openProductForm({
      product: p,
      rawIssues: origin === 'health' ? issues : null,
      onSaved: () => {
        if (origin === 'health') loadHealth();
        else if (origin === 'brands') loadBrands();
        else loadProducts();
      },
    });
  }
  // ---------------- 资料体检页 ----------------
  async function loadHealth() {
    const H = S.health;
    const seq = ++S.seqs.health;
    H.loading = true;
    H.error = '';
    renderHealthTab();
    const args = { limit: H.limit, offset: H.offset };
    if (H.type) args.type = H.type;
    if (H.query.trim()) args.query = H.query.trim();
    try {
      const data = await act('catalog_health', args);
      if (seq !== S.seqs.health || !isVisible()) return;
      H.products = Number(data.products) || 0;
      H.issueTypes = Array.isArray(data.issue_types) ? data.issue_types : [];
      H.items = Array.isArray(data.items) ? data.items : [];
      H.total = Number(data.total != null ? data.total : H.items.length) || 0;
      H.loading = false;
      renderHealthTab();
    } catch (err) {
      if (seq !== S.seqs.health || !isVisible()) return;
      H.loading = false;
      H.error = errText(err);
      renderHealthTab();
    }
  }

  // 面板只搭一次；之后的刷新只更新计数和结果区，搜索框不会因重新渲染而失焦
  function renderHealthTab() {
    const panel = panelEl('health');
    if (!panel) return;
    const H = S.health;
    if (!panel.querySelector('[data-brd-health-results]')) {
      const qInput = el('input', {
        type: 'search', placeholder: '按名称 / 编码 / 条码搜索问题商品…',
        'aria-label': '搜索问题商品', value: H.query,
        oninput: (e) => { H.query = e.target.value; healthSearchDebounced(); },
        onkeydown: (e) => { if (e.key === 'Enter') { healthSearchDebounced.cancel(); H.offset = 0; loadHealth(); } },
      });
      panel.appendChild(el('div', { class: 'panel flush' },
        el('div', { class: 'brd-health-top' },
          el('p', { class: 'brd-health-summary', 'data-brd-health-summary': '' }),
          el('div', { class: 'search-field' }, icon('search', 16), qInput)),
        el('div', { class: 'brd-health-types', role: 'group', 'aria-label': '按问题类型筛选', 'data-brd-health-types': '' }),
        el('div', { 'data-brd-health-results': '' })));
    }
    const q = panel.querySelector('input[type="search"]');
    if (q && document.activeElement !== q && q.value !== H.query) q.value = H.query;
    renderHealthChips(panel);
    renderHealthResults(panel);
  }

  // 问题类型筛选：类型集合不变时只切换选中态，按钮不会在点击后丢失焦点
  function renderHealthChips(panel) {
    const H = S.health;
    const box = panel.querySelector('[data-brd-health-types]');
    if (!box) return;
    const sig = H.issueTypes.filter((x) => Number(x.count) > 0).map((t) => t.type).join('|');
    if (box.dataset.sig !== sig) {
      box.dataset.sig = sig;
      box.replaceChildren();
      box.appendChild(el('button', {
        type: 'button', class: 'chip', 'data-brd-health-type': '', 'aria-pressed': 'false',
        onclick: () => { H.type = ''; H.offset = 0; loadHealth(); },
      }, el('span', { text: '全部问题' }), el('span', { class: 'chip-count', 'data-brd-health-count': '' })));
      for (const t of H.issueTypes.filter((x) => Number(x.count) > 0)) {
        box.appendChild(el('button', {
          type: 'button', class: 'chip', 'data-brd-health-type': t.type, 'aria-pressed': 'false',
          onclick: () => { H.type = H.type === t.type ? '' : t.type; H.offset = 0; loadHealth(); },
        }, el('span', { text: t.label || t.type }), el('span', { class: 'chip-count', text: fmtQty(t.count) })));
      }
    }
    box.querySelectorAll('[data-brd-health-type]').forEach((b) => {
      const active = b.dataset.brdHealthType === H.type;
      b.classList.toggle('is-active', active);
      b.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    const all = box.querySelector('[data-brd-health-count]');
    if (all) all.textContent = fmtQty(H.total);
    const summary = panel.querySelector('[data-brd-health-summary]');
    if (summary) {
      summary.textContent = '商品库共 ' + fmtQty(H.products) + ' 个商品'
        + (H.total ? '，' + fmtQty(H.total) + ' 个存在资料问题' : '，未发现资料问题');
    }
  }

  function renderHealthResults(panel) {
    const H = S.health;
    const box = panel.querySelector('[data-brd-health-results]');
    if (!box) return;
    box.replaceChildren();
    const filtered = !!(H.type || H.query);
    let content;
    if (H.loading && !H.items.length) {
      content = emptyState('正在检查商品资料…', '');
    } else if (H.error) {
      content = el('div', { class: 'panel-body' }, banner('err', '体检失败：' + H.error,
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '重试', onclick: () => loadHealth() })));
    } else if (!H.items.length) {
      content = emptyState(
        filtered ? '没有符合该筛选的问题商品' : '资料状态良好，未发现问题',
        filtered ? '可以切换其他问题类型或清空搜索词查看。' : '所有商品的品牌、条码、品类和参考价均通过检查。',
        filtered ? '查看全部问题' : null,
        () => {
          H.type = ''; H.query = ''; H.offset = 0;
          const q = panel.querySelector('input[type="search"]');
          if (q) q.value = '';
          loadHealth();
        });
    } else {
      const tbody = el('tbody');
      for (const p of H.items) {
        const issues = Array.isArray(p.issues) ? p.issues : [];
        tbody.appendChild(el('tr', null,
          el('td', null,
            el('div', { class: 'cell-main', text: p.name || '（未命名）' }),
            el('div', { class: 'cell-sub' },
              el('span', { class: 'mono', text: p.sku }),
              p.source_row != null && p.source_row !== '' ? ' · 原表第 ' + p.source_row + ' 行' : '')),
          el('td', null,
            el('div', { text: p.source_brand || '—' }),
            el('div', { class: 'cell-sub', text: '功能类 ' + (p.source_function || '—') + ' → ' + (p.category || '—') })),
          el('td', null,
            el('div', { class: 'mono', text: p.barcode || '（无条码）' }),
            el('div', { class: 'cell-sub', text: '进 ' + fmtMoney(p.purchase_price_cents) + ' · 售 ' + fmtMoney(p.sale_price_cents) })),
          el('td', null, el('div', { class: 'brd-pill-list' }, issues.map((iss) =>
            el('span', { class: 'tag tag-amber', title: iss.detail || '',
              text: iss.type === 'price_conflict' && iss.detail ? iss.detail.split('：')[0] : (iss.label || iss.type || '问题') })))),
          el('td', { class: 'brd-col-actions' },
            el('div', { class: 'row-actions' },
              el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '原始值', onclick: () => openHealthRawModal(p) }),
              el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '查看并编辑', onclick: () => openProductModalFromRow(p, 'health', issues) })))));
      }
      content = el('div', { class: 'brd-table-wrap' }, el('table', { class: 'data-table', style: 'min-width:860px' },
        el('thead', null, el('tr', null,
          el('th', { text: '商品' }),
          el('th', { text: '原始资料' }),
          el('th', { text: '条码 / 参考价' }),
          el('th', { text: '发现的问题' }),
          el('th', { class: 'brd-col-actions', text: '操作' }))),
        tbody));
    }
    const totalPages = Math.max(1, Math.ceil(H.total / H.limit));
    const curPage = Math.floor(H.offset / H.limit) + 1;
    box.appendChild(content);
    box.appendChild(el('div', { class: 'brd-footer' },
      el('span', { text: '当前筛选共 ' + fmtQty(H.total) + ' 条'
        + (H.items.length ? ' · 第 ' + curPage + ' / ' + totalPages + ' 页' : '')
        + (H.loading ? ' · 刷新中…' : '') }),
      el('div', { class: 'brd-pager' },
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '上一页', 'data-brd-page': 'prev',
          disabled: H.offset <= 0 || H.loading,
          onclick: () => { H.pageFocus = 'prev'; H.offset = Math.max(0, H.offset - H.limit); loadHealth(); },
        }),
        el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm', text: '下一页', 'data-brd-page': 'next',
          disabled: H.offset + H.limit >= H.total || H.loading,
          onclick: () => { H.pageFocus = 'next'; H.offset += H.limit; loadHealth(); },
        }))));
    if (!H.loading && H.pageFocus) {
      const want = H.pageFocus;
      H.pageFocus = '';
      setTimeout(() => {
        let target = box.querySelector('[data-brd-page="' + want + '"]');
        if (target && target.disabled) target = box.querySelector('[data-brd-page]:not([disabled])');
        if (target) { try { target.focus({ preventScroll: true }); } catch (_) { target.focus(); } }
      }, 0);
    }
  }

  const healthSearchDebounced = debounce(() => { S.health.offset = 0; loadHealth(); }, 350);

  function openHealthRawModal(p) {
    const issues = Array.isArray(p.issues) ? p.issues : [];
    const M = openModalShell('health-raw', { title: '体检详情 · 原始值', subtitle: '只读查看，不会修改数据' });
    const rows = [
      ['商品编码 SKU', p.sku],
      ['原始行号', p.source_row != null && p.source_row !== '' ? '第 ' + p.source_row + ' 行' : '无记录'],
      ['商品名称', p.name],
      ['原表商品类别', p.source_brand],
      ['原表功能类别', p.source_function],
      ['归类品牌', p.brand ? (p.brand + (p.brand_source ? '（' + brandSourceLabel(p.brand_source) + '）' : '')) : '未归属'],
      ['品类 / 子类', (p.category || '—') + ' / ' + (p.subcategory || '—')],
      ['规格 / 单位', (p.spec || '—') + ' / ' + (p.unit || '—')],
      ['条码', p.barcode || '（空）'],
      ['参考价（元）', PRICE_FIELDS.map((f) => f.label + ' ' + fmtMoney(p[f.key])).join('；')],
    ];
    M.body.appendChild(el('dl', { class: 'raw-box brd-raw-list' },
      rows.map(([k, v]) => el('div', null, el('dt', { text: k }), el('dd', { text: String(v == null || v === '' ? '—' : v) })))));
    M.body.appendChild(el('div', null,
      el('p', { class: 'field-hint', style: 'margin-bottom:6px', text: '问题明细（' + issues.length + '）' }),
      issues.length
        ? el('ul', { class: 'raw-issues', style: 'margin-top:0' }, issues.map((iss) =>
            el('li', { text: (iss.label || iss.type || '') + (iss.detail ? '：' + iss.detail : '') })))
        : el('p', { class: 'text-muted', text: '无', style: 'margin:0' })));
    M.foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', onclick: () => requestCloseModal() }));
    M.foot.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: '编辑该商品', onclick: () => { closeModalNow(); openProductModalFromRow(p, 'health', issues); } }));
  }

  // ---------------- 资料导入页（三步向导） ----------------
  const IMPORT_STEPS = [
    { label: '选择文件' },
    { label: '预览与问题清单' },
    { label: '确认导入' },
  ];

  function resetImportDraft() {
    S.importState = {
      sourceMode: '', // 'file' or 'path'
      file: null, fileName: '', fileSize: 0, contentBase64: '',
      path: '', reading: false, readingError: '',
      previewing: false, preview: null, previewSig: '', previewError: '',
      confirmed: false, submitting: false, doneResult: null, doneError: '',
      issueFilter: '', previewOffset: 0, step: 1,
    };
  }

  function importSignature(I) {
    if (I.sourceMode === 'file' && I.file) {
      return 'file:' + I.file.name + ':' + I.file.size + ':' + I.file.lastModified + ':' + (I.contentBase64 || '').slice(0, 32);
    }
    return 'path:' + I.path.trim();
  }

  // 面板只搭一次（步骤条 + 当前步骤内容区），之后只重画当前步骤
  function renderImportTab() {
    const panel = panelEl('import');
    if (!panel) return;
    panel.replaceChildren();
    const card = el('div', { class: 'panel flush brd-import-card' });
    card.appendChild(el('div', { class: 'brd-import-head', 'data-brd-import-stepper': '' }));
    card.appendChild(el('div', { class: 'brd-import-body', 'data-brd-import-step': '' }));
    panel.appendChild(card);
    renderImportStep();
  }

  function renderImportStepper() {
    const box = S.root ? S.root.querySelector('[data-brd-import-stepper]') : null;
    if (!box) return;
    const I = S.importState;
    box.replaceChildren();
    const done = !!I.doneResult;
    const list = el('ol', { class: 'stepper' });
    IMPORT_STEPS.forEach((st, idx) => {
      const n = idx + 1;
      const finished = done || n < I.step;
      list.appendChild(el('li', {
        class: 'step-item' + (finished ? ' is-done' : '') + (!finished && n === I.step ? ' is-active' : ''),
        'aria-current': (!finished && n === I.step) ? 'step' : null,
      },
        el('span', { class: 'step-no', 'aria-hidden': 'true' }, finished ? icon('check', 14) : String(n)),
        el('span', { class: 'step-name', text: st.label })));
    });
    box.appendChild(list);
    box.appendChild(el('span', { class: 'tag tag-ok', text: '只更新资料，不动库存' }));
  }

  function renderImportStep() {
    const panel = panelEl('import');
    if (!panel) return;
    const I = S.importState;
    renderImportStepper();
    const box = panel.querySelector('[data-brd-import-step]');
    if (!box) return;
    box.replaceChildren();
    if (I.step === 1) buildImportSource(I, box);
    else if (I.step === 2) buildImportPreview(I, box);
    else buildImportConfirm(I, box);
    updateImportButtons();
  }

  // 第 1 步：选文件（本机读取）或填写服务端本机路径
  function buildImportSource(I, out) {
    const fileInput = el('input', { type: 'file', accept: '.xls', class: 'sr-only', id: 'brd-file-input', tabindex: '-1' });
    fileInput.addEventListener('change', () => {
      const f = fileInput.files && fileInput.files[0];
      if (f) handlePickedFile(f);
      fileInput.value = '';
    });
    const drop = el('div', {
      class: 'brd-drop',
      ondragover: (e) => { e.preventDefault(); drop.classList.add('is-drag'); },
      ondragleave: () => drop.classList.remove('is-drag'),
      ondrop: (e) => {
        e.preventDefault(); drop.classList.remove('is-drag');
        const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (f) handlePickedFile(f);
      },
    },
      icon('file', 28),
      el('div', { class: 'brd-drop-title', text: I.fileName ? '已选择：' + I.fileName : '把 .xls 商品资料表拖到这里' }),
      el('div', {
        class: 'brd-drop-sub',
        text: I.fileSize
          ? ('大小 ' + (I.fileSize / 1024).toFixed(1) + ' KiB' + (I.fileSize > MAX_FILE_BYTES ? '，超过 760 KiB，请改用下方本地路径' : ''))
          : '本机读取上限 760 KiB，超出请填写下方本地路径',
      }),
      el('button', {
        type: 'button', class: 'btn btn-secondary btn-sm', text: I.fileName ? '重新选择 .xls 文件' : '选择本机 .xls 文件',
        disabled: I.reading || I.submitting,
        onclick: () => fileInput.click(),
      }));

    const pathIn = el('input', {
      class: 'input', placeholder: '填写服务端可访问的本机 .xls 完整路径，例如 D:\\data\\products.xls', value: I.path,
      'aria-label': '本地 .xls 文件路径', disabled: I.submitting, autocomplete: 'off',
      oninput: (e) => {
        I.path = e.target.value;
        if (I.path.trim()) I.sourceMode = 'path';
        else if (I.file && I.contentBase64) I.sourceMode = 'file';
        invalidateImportPreview();
        updateImportButtons();
      },
      onkeydown: (e) => { if (e.key === 'Enter') { e.preventDefault(); startPreviewFromInputs(); } },
    });

    const box = el('div', { class: 'brd-import-stepbody brd-stack' },
      el('p', { class: 'brd-lead', text: '选择要导入的商品资料表。下一步会先给出预览和问题清单，确认后才会写入。' }),
      fileInput, drop,
      el('div', { class: 'brd-or', text: '文件较大？改为填写本地路径' }),
      el('div', { class: 'brd-path-row' }, pathIn));
    if (I.readingError) box.appendChild(banner('err', I.readingError));
    if (I.reading) box.appendChild(banner('', '正在读取文件…'));
    else if (I.previewing) box.appendChild(banner('', '正在解析表格并生成预览，请稍候…'));
    else if (I.previewError) box.appendChild(banner('err', '预览失败：' + I.previewError + '（请检查路径是否正确、文件是否为有效的 .xls 表格）'));
    out.appendChild(box);
    out.appendChild(importNav(el('button', {
      type: 'button', class: 'btn btn-primary', text: '下一步：生成预览', 'data-brd-next-btn': '',
      onclick: () => startPreviewFromInputs(),
    }), null));
  }

  // 第 2 步：预览汇总与问题清单
  function buildImportPreview(I, out) {
    const box = el('div', { class: 'brd-import-stepbody brd-stack' });
    const P = I.preview;
    if (I.previewing && !P) {
      box.appendChild(el('p', { class: 'brd-lead text-muted', text: '正在解析表格并生成预览，请稍候…' }));
      out.appendChild(box);
      out.appendChild(importNav(null, '预览不会改动档案'));
      return;
    }
    if (I.previewError) box.appendChild(banner('err', '预览失败：' + I.previewError + '（请检查路径是否正确、文件是否为有效的 .xls 表格）'));
    if (!P) {
      box.appendChild(banner('warn', '还没有预览结果，请先选择文件并生成预览。'));
      out.appendChild(box);
      out.appendChild(importNav(null, null));
      return;
    }
    if (importSignature(I) !== I.previewSig) {
      box.appendChild(banner('warn', '文件或路径已发生变化，之前的预览结果已失效。请重新预览后再提交。'));
      out.appendChild(box);
      out.appendChild(importNav(el('button', { type: 'button', class: 'btn btn-primary', text: '重新预览', onclick: () => startPreviewFromInputs() }), null));
      return;
    }

    const dupCount = Array.isArray(P.duplicates) ? P.duplicates.length : (Number(P.duplicates) || 0);
    const conflictCount = Array.isArray(P.conflicts) ? P.conflicts.length : (Number(P.conflicts) || 0);
    box.appendChild(el('p', { class: 'brd-lead' },
      '预计导入 ',
      el('strong', { text: fmtQty(P.would_import) + ' 个商品' }),
      '（新增 ' + fmtQty(P.would_insert) + '、更新 ' + fmtQty(P.would_update) + '），来源：' + (P.source_file || I.fileName || I.path || '本地文件') + '。'));

    const kpis = [
      { label: '原表数据行', val: P.rows },
      { label: '新增商品', val: P.would_insert, cls: 'is-accent' },
      { label: '更新商品', val: P.would_update },
      { label: '跳过行', val: P.skipped },
      { label: '重复项', val: dupCount, cls: dupCount ? 'is-warn' : '' },
      { label: '冲突项', val: conflictCount, cls: conflictCount ? 'is-warn' : '' },
      { label: '涉及品牌', val: P.brand_count },
      { label: '未归属品牌', val: P.unassigned, cls: Number(P.unassigned) ? 'is-warn' : '' },
    ];
    box.appendChild(el('div', { class: 'brd-kpis' }, kpis.map((k) =>
      el('div', { class: 'brd-kpi' + (k.cls ? ' ' + k.cls : '') },
        el('span', { class: 'brd-kpi-val', text: fmtQty(k.val || 0) }),
        el('span', { class: 'brd-kpi-label', text: k.label })))));

    if (dupCount) {
      box.appendChild(banner('warn', '条码、品名、规格和单位相同的 ' + dupCount + ' 行重复资料不再另建商品'
        + (conflictCount ? '；' + conflictCount + ' 组存在差异，冲突价格留空或保留账本原值' : '') + '。请按原表行号核对。'));
    }

    // 问题清单（按类型筛选）
    const issueCounts = P.issue_counts && typeof P.issue_counts === 'object' ? Object.entries(P.issue_counts) : [];
    const issues = Array.isArray(P.issues) ? P.issues : [];
    if (issueCounts.length || issues.length) {
      const filteredIssues = I.issueFilter ? issues.filter((it) => it.type === I.issueFilter) : issues;
      const pageSize = 80;
      const page = I.issuePageFilter === I.issueFilter ? (I.issuePage || 0) : 0;
      const start = Math.min(page * pageSize, Math.max(0, Math.ceil(filteredIssues.length / pageSize) - 1) * pageSize);
      const issueTable = filteredIssues.length
        ? el('div', { class: 'brd-table-wrap brd-scroll-y' },
            el('table', { class: 'data-table' },
              el('thead', null, el('tr', null, el('th', { text: '行号' }), el('th', { text: '问题类型' }), el('th', { text: '商品名称' }), el('th', { text: '商品编码' }), el('th', { text: '具体说明' }))),
              el('tbody', null, filteredIssues.slice(start, start + pageSize).map((it) => el('tr', null,
                el('td', { class: 'mono', text: it.row != null ? String(it.row) : '—' }),
                el('td', null, el('span', { class: 'tag tag-amber', text: it.type || '提示' })),
                el('td', { text: it.name || '—' }),
                el('td', { class: 'mono', text: it.sku || '—' }),
                el('td', { class: 'wrap-cell', text: it.detail || '—' }))))))
        : el('p', { class: 'text-muted', text: '该问题类型下没有明细。', style: 'margin:0' });
      box.appendChild(el('div', { class: 'brd-stack', 'data-brd-issue-list': '' },
        el('div', { class: 'brd-subhead' },
          el('h3', { class: 'section-title', style: 'margin:0', text: '问题清单' }),
          el('div', { class: 'brd-issue-filter-row' },
            el('button', {
              type: 'button', class: 'chip' + (!I.issueFilter ? ' is-active' : ''), 'aria-pressed': I.issueFilter ? 'false' : 'true',
              onclick: () => { I.issueFilter = ''; I.issuePage = 0; renderIssueList(); },
            }, el('span', { text: '全部' }), el('span', { class: 'chip-count', text: fmtQty(issues.length) })),
            issueCounts.map(([type, count]) => el('button', {
              type: 'button', class: 'chip' + (I.issueFilter === type ? ' is-active' : ''), 'aria-pressed': I.issueFilter === type ? 'true' : 'false',
              onclick: () => { I.issueFilter = I.issueFilter === type ? '' : type; I.issuePage = 0; renderIssueList(); },
            }, el('span', { text: type }), el('span', { class: 'chip-count', text: fmtQty(count) }))))),
        issueTable,
        filteredIssues.length > pageSize ? el('div', { class: 'brd-pager' },
          el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '上一页', disabled: !start, onclick: () => { I.issuePageFilter = I.issueFilter; I.issuePage = start / pageSize - 1; renderIssueList(); } }),
          el('span', { class: 'text-muted', text: (start + 1) + '–' + Math.min(start + pageSize, filteredIssues.length) + ' / ' + filteredIssues.length }),
          el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '下一页', disabled: start + pageSize >= filteredIssues.length, onclick: () => { I.issuePageFilter = I.issueFilter; I.issuePage = start / pageSize + 1; renderIssueList(); } })) : null));
    } else {
      box.appendChild(banner('ok', '预览未发现资料问题。'));
    }

    // 预览商品样例（前几行）
    const prevItems = Array.isArray(P.preview) ? P.preview : [];
    if (prevItems.length) {
      box.appendChild(el('details', { class: 'brd-details' },
        el('summary', { text: '查看商品预览样例（前 ' + Math.min(prevItems.length, 50) + ' / 共 ' + prevItems.length + ' 条）' }),
        el('div', { class: 'brd-table-wrap' },
          el('table', { class: 'data-table' },
            el('thead', null, el('tr', null, el('th', { text: '商品名称' }), el('th', { text: '品牌' }), el('th', { text: '品类 / 子类' }), el('th', { text: '规格' }), el('th', { text: '条码' }))),
            el('tbody', null, prevItems.slice(0, 50).map((it) => el('tr', null,
              el('td', { text: it.name || '—' }),
              el('td', { text: it.brand || '（未归属）' }),
              el('td', { text: (it.category || '—') + ' / ' + (it.subcategory || '—') }),
              el('td', { text: it.spec || '—' }),
              el('td', { class: 'mono', text: it.barcode || '—' }))))))));
    }

    const canGo = !!P.preview_ref && P.would_import > 0 && !I.previewing;
    if (!P.preview_ref) box.appendChild(banner('err', '服务端未返回 preview_ref，无法执行正式导入。请重新预览或检查服务端版本。'));
    out.appendChild(box);
    out.appendChild(importNav(el('button', {
      type: 'button', class: 'btn btn-primary', text: '下一步：确认导入', disabled: !canGo, 'data-brd-next-btn': '',
      onclick: () => { I.step = 3; renderImportStep(); },
    }), P.would_import > 0 ? null : '没有可导入的商品，请检查表格内容。'));
  }

  // 只重画问题清单区，筛选按钮点击后不必重画整个步骤
  function renderIssueList() {
    const panel = panelEl('import');
    if (!panel || S.importState.step !== 2) return;
    const old = panel.querySelector('[data-brd-issue-list]');
    if (!old) return;
    const tmp = el('div');
    buildImportPreview(S.importState, tmp);
    const fresh = tmp.querySelector('[data-brd-issue-list]');
    if (fresh) old.replaceWith(fresh);
  }

  // 第 3 步：确认后才会写入
  function buildImportConfirm(I, out) {
    const P = I.preview;
    const R = I.doneResult;
    if (R) {
      out.appendChild(el('div', { class: 'brd-import-stepbody brd-stack' },
        banner('ok', '导入已完成：新增 ' + fmtQty(R.inserted != null ? R.inserted : R.would_insert)
          + ' 个商品，更新 ' + fmtQty(R.updated != null ? R.updated : R.would_update) + ' 个商品。库存数量未受影响。')));
      out.appendChild(importNav(
        el('button', { type: 'button', class: 'btn btn-primary', text: '前往「资料体检」检查并修正', onclick: () => { resetImportDraft(); requestTab('health'); } }),
        null,
        el('button', { type: 'button', class: 'btn btn-secondary', text: '继续导入其他文件', onclick: () => { resetImportDraft(); renderImportTab(); } })));
      return;
    }
    const box = el('div', { class: 'brd-import-stepbody brd-stack' });
    if (!P) {
      box.appendChild(banner('warn', '还没有可导入的预览结果，请先选择文件并生成预览。'));
      out.appendChild(box);
      out.appendChild(importNav(null, null));
      return;
    }
    if (importSignature(I) !== I.previewSig) {
      box.appendChild(banner('warn', '文件或路径已发生变化，预览结果已失效，请重新预览后再提交。'));
      out.appendChild(box);
      out.appendChild(importNav(el('button', { type: 'button', class: 'btn btn-primary', text: '重新预览', onclick: () => startPreviewFromInputs() }), null));
      return;
    }
    const dupCount = Array.isArray(P.duplicates) ? P.duplicates.length : (Number(P.duplicates) || 0);
    const conflictCount = Array.isArray(P.conflicts) ? P.conflicts.length : (Number(P.conflicts) || 0);
    box.appendChild(el('dl', { class: 'kv-table brd-recap' },
      recapRow('来源', P.source_file || I.fileName || I.path || '本地文件'),
      recapRow('将新增', fmtQty(P.would_insert) + ' 个商品'),
      recapRow('将更新', fmtQty(P.would_update) + ' 个商品'),
      recapRow('跳过', fmtQty(P.skipped || 0) + ' 行'),
      recapRow('需留意', [dupCount ? '重复 ' + fmtQty(dupCount) : '', conflictCount ? '冲突 ' + fmtQty(conflictCount) : '', Number(P.unassigned) ? '未归属品牌 ' + fmtQty(P.unassigned) : ''].filter(Boolean).join(' · ') || '无')));
    box.appendChild(el('div', { class: 'brd-notes' },
      el('p', { text: '· 导入只新增或更新商品资料（名称、品牌、品类、规格、条码、参考价），不改变库存数量。' }),
      el('p', { text: '· 不同包装规格视为不同商品，不会混合库存。' }),
      el('p', { text: '· 表格中缺失条码、价格异常或品牌未识别的商品，导入后可到「资料体检」继续修正。' })));

    const canSubmit = !!P.preview_ref && P.would_import > 0 && !I.previewing && !I.submitting;
    const confirmIn = el('input', {
      type: 'checkbox', checked: I.confirmed, disabled: !canSubmit,
      onchange: (e) => { I.confirmed = e.target.checked; updateImportButtons(); },
    });
    box.appendChild(el('label', { class: 'brd-confirm-box' },
      confirmIn,
      el('span', { text: '我已核对预览汇总与问题清单，确认正式导入。' })));
    if (!P.preview_ref) box.appendChild(banner('err', '服务端未返回 preview_ref，无法执行正式导入。请重新预览或检查服务端版本。'));
    if (I.doneError) box.appendChild(banner('err', '导入失败：' + I.doneError));

    out.appendChild(box);
    out.appendChild(importNav(el('button', {
      type: 'button', class: 'btn btn-primary', 'data-brd-submit-btn': '',
      text: I.submitting ? '正在正式导入…' : '确认正式导入（写入商品资料）',
      onclick: () => submitImport(),
    }), null));
  }

  function recapRow(k, v) {
    return el('div', null, el('dt', { text: k }), el('dd', { text: v }));
  }

  // 向导底部操作栏：左侧「上一步」（第 1 步没有），右侧依次是次要操作、提示、主操作
  function importNav(mainBtn, hint, before) {
    const nav = el('div', { class: 'brd-import-nav' });
    const I = S.importState;
    if (I.step > 1 && !I.doneResult) {
      nav.appendChild(el('button', { type: 'button', class: 'btn btn-ghost', text: '上一步', onclick: () => importPrevStep() }));
    }
    nav.appendChild(el('div', { class: 'brd-import-nav-main' },
      before || null,
      hint ? el('span', { class: 'text-muted', text: hint }) : null,
      mainBtn));
    return nav;
  }

  function importPrevStep() {
    const I = S.importState;
    if (I.submitting) return;
    if (I.step === 3) { I.step = 2; I.confirmed = false; I.doneError = ''; }
    else if (I.step === 2) I.step = 1;
    renderImportStep();
  }

  function canPreviewNow() {
    const I = S.importState;
    if (I.reading || I.previewing || I.submitting) return false;
    if (I.sourceMode === 'file') return !!(I.file && I.contentBase64 && I.file.size <= MAX_FILE_BYTES);
    return !!I.path.trim();
  }

  // 输入过程中只更新按钮状态，不重画步骤（路径输入框保持焦点）
  function updateImportButtons() {
    const panel = panelEl('import');
    if (!panel) return;
    const I = S.importState;
    if (I.step === 1) {
      const next = panel.querySelector('[data-brd-next-btn]');
      if (next) {
        next.disabled = !canPreviewNow();
        next.textContent = I.reading ? '正在读取文件…' : (I.previewing ? '正在生成预览…' : '下一步：生成预览');
      }
    } else if (I.step === 3) {
      const submit = panel.querySelector('[data-brd-submit-btn]');
      if (submit) submit.disabled = I.submitting || !I.confirmed;
      const check = panel.querySelector('.brd-confirm-box input');
      if (check) check.disabled = !!I.submitting || !(I.preview && I.preview.preview_ref && I.preview.would_import > 0);
    }
  }

  function invalidateImportPreview() {
    const I = S.importState;
    // 输入变化立即让旧 preview_ref 失效，禁止继续提交
    if (I.preview || I.confirmed || I.doneResult) {
      I.preview = null;
      I.previewRef = '';
      I.confirmed = false;
      I.doneResult = null;
      I.doneError = '';
      I.previewError = '';
      I.issueFilter = '';
    }
  }

  async function handlePickedFile(file) {
    const I = S.importState;
    if (!/\.xls$/i.test(file.name)) {
      toast('请选择 .xls 格式的表格文件', true);
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      I.file = null; I.fileName = file.name; I.fileSize = file.size; I.contentBase64 = '';
      I.sourceMode = 'path';
      invalidateImportPreview();
      I.readingError = '文件「' + file.name + '」大小为 ' + (file.size / 1024).toFixed(1) + ' KiB，超过 760 KiB 本机上传上限。请将文件放到本机并在下方填写其本地路径导入。';
      I.path = '';
      I.step = 1;
      renderImportStep();
      return;
    }
    invalidateImportPreview();
    I.file = file;
    I.fileName = file.name;
    I.fileSize = file.size;
    I.sourceMode = 'file';
    I.path = '';
    I.contentBase64 = '';
    I.reading = true;
    I.readingError = '';
    I.doneResult = null;
    I.step = 1;
    renderImportStep();

    try {
      const base64 = await readFileAsBase64(file);
      if (I.file !== file || !isVisible()) return;
      I.contentBase64 = base64;
      I.reading = false;
      renderImportStep();
      // 读完直接预览（纯预览不写库），成功后进入第 2 步
      runPreview({ content_base64: base64, source_file: file.name });
    } catch (err) {
      if (I.file !== file) return;
      I.reading = false;
      I.readingError = '文件读取失败：' + (err && err.message ? err.message : String(err));
      renderImportStep();
    }
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = String(reader.result || '');
        const comma = result.indexOf(',');
        // data:...;base64,XXXX -> 仅保留逗号后的纯 base64
        resolve(comma >= 0 ? result.slice(comma + 1) : result);
      };
      reader.onerror = () => reject(new Error('浏览器读取文件出错'));
      reader.readAsDataURL(file);
    });
  }

  function startPreviewFromInputs() {
    const I = S.importState;
    if (!canPreviewNow()) return;
    if (I.sourceMode === 'file' && I.file && I.contentBase64) {
      runPreview({ content_base64: I.contentBase64, source_file: I.file.name });
    } else if (I.path.trim()) {
      I.sourceMode = 'path';
      runPreview({ path: I.path.trim() });
    }
  }

  async function runPreview(sourceArgs) {
    const I = S.importState;
    I.previewing = true;
    I.confirmed = false;
    I.doneResult = null;
    I.doneError = '';
    I.previewError = '';
    I.issueFilter = ''; I.issuePage = 0;
    const reqSig = importSignature(I);
    I.previewSig = reqSig;
    renderImportStep();
    try {
      const data = await act('preview_catalog_import', sourceArgs);
      if (!isVisible() || I.previewSig !== reqSig) return;
      I.preview = data;
      I.previewing = false;
      I.previewOffset = 0;
      I.step = 2;
      renderImportStep();
    } catch (err) {
      if (!isVisible() || I.previewSig !== reqSig) return;
      I.previewing = false;
      I.preview = null;
      I.previewError = errText(err);
      I.step = 1;
      renderImportStep();
    }
  }

  function currentFileArgs() {
    const I = S.importState;
    if (I.sourceMode === 'file' && I.file && I.contentBase64) {
      return { content_base64: I.contentBase64, source_file: I.file.name };
    }
    if (I.sourceMode === 'path' && I.path.trim()) return { path: I.path.trim() };
    return null;
  }

  async function submitImport() {
    const I = S.importState;
    if (!I.confirmed || I.submitting || !I.preview || !I.preview.preview_ref) return;
    const fileArgs = currentFileArgs();
    if (!fileArgs) { toast('请先选择文件或填写路径', true); return; }
    const sigNow = importSignature(I);
    if (sigNow !== I.previewSig) {
      toast('输入内容已变化，请重新生成预览后再提交', true);
      I.confirmed = false;
      I.step = 2;
      renderImportStep();
      return;
    }
    if (I.retryRef !== I.preview.preview_ref) {
      I.retryRef = I.preview.preview_ref;
      I.requestId = uuid();
    }
    I.submitting = true;
    I.doneError = '';
    renderImportStep();
    try {
      const data = await act('import_catalog', Object.assign({}, fileArgs, {
        preview_ref: I.preview.preview_ref,
        request_id: I.requestId,
      }));
      I.submitting = false;
      I.confirmed = false;
      I.doneResult = data || {};
      toast('商品资料导入完成，库存数量未受影响');
      await afterWrite();
      loadBrandsQuiet();
      renderImportStep();
    } catch (err) {
      I.submitting = false;
      I.doneError = errText(err) + (/PREVIEW|STALE|REF/i.test(err.code || '') ? '（预览可能已过期，请返回上一步重新预览后再确认）' : '');
      renderImportStep();
    }
  }
  // ---------------- 后台同步与生命周期 ----------------
  function onBackgroundRefresh() {
    if (S.ignoreBgUntil && Date.now() < S.ignoreBgUntil) return;
    if (!isVisible() || S.modal) return;
    clearTimeout(S.bgTimer);
    S.bgTimer = setTimeout(() => {
      if (!isVisible() || S.modal) return;
      if (S.tab === 'brands' && !S.brands.loading) loadBrands();
      else if (S.tab === 'products' && !S.products.loading) { loadProductMeta(); loadProducts(); loadBrandsQuiet(); }
      else if (S.tab === 'health' && !S.health.loading) loadHealth();
      else if (S.tab === 'import') loadBrandsQuiet();
    }, 700);
  }

  function onBeforeUnload(e) { /* drafts kept; no browser unload prompt */ }

  function onWindowKeydown(e) {
    if (!isVisible()) return;
    // 在搜索框按 Escape 清空并失焦
    if (e.key === 'Escape' && !S.modal && e.target && e.target.matches && e.target.matches('input[type="search"]')) {
      if (e.target.value) {
        e.target.value = '';
        e.target.dispatchEvent(new Event('input', { bubbles: true }));
      }
      e.target.blur();
    }
  }

  // ---------------- 重复商品页 ----------------
  async function loadDuplicates() {
    const D = S.duplicates;
    const seq = ++S.seqs.duplicates;
    D.loading = true;
    D.error = '';
    renderDuplicatesTab();
    try {
      const data = await act('preview_duplicate_products', { include_auto: true, limit: 200 });
      if (seq !== S.seqs.duplicates || !isVisible()) return;
      D.summary = data.summary || {};
      D.autoGroups = Array.isArray(data.auto_groups) ? data.auto_groups : [];
      D.ambiguousGroups = Array.isArray(data.ambiguous_groups) ? data.ambiguous_groups : [];
      D.loading = false;
      renderDuplicatesTab();
    } catch (err) {
      if (seq !== S.seqs.duplicates || !isVisible()) return;
      D.loading = false;
      D.error = errText(err);
      renderDuplicatesTab();
    }
  }

  async function mergeAutoDuplicates() {
    const D = S.duplicates;
    if (D.merging) return;
    const sum = D.summary || {};
    if (!window.confirm(`将自动合并 ${fmtQty(sum.auto_mergeable_groups || 0)} 组同名同条码重复商品，删除 ${fmtQty(sum.auto_will_remove || 0)} 个重复商品档案并生成包装单位。\n\n合并后只保留基础单位的主商品，旧编码保留别名可继续扫码。是否继续？`)) return;
    D.merging = 'auto';
    D.error = '';
    renderDuplicatesTab();
    try {
      const res = await act('merge_duplicate_products', { request_id: uuid() });
      toast(`已合并 ${res.merged_groups} 组，删除 ${res.removed_products} 个重复商品，生成 ${res.packaging_units_added} 个包装单位`);
      if (host && typeof host.refresh === 'function') { try { await host.refresh(); } catch (_) {} }
    } catch (err) {
      toast('合并失败：' + errText(err), true);
    } finally {
      D.merging = '';
      await loadDuplicates();
    }
  }

  async function mergeOneDuplicateGroup(g) {
    const D = S.duplicates;
    if (D.merging) return;
    const pkg = (g.packaging || []).map((p) => `1 ${p.unit} = ${p.factor} ${g.base_unit}`).join('，') || '无';
    if (!window.confirm(`确认合并条码 ${g.barcode} 的 ${g.members.length} 个商品？\n主商品：${g.name}（${g.canonical_sku}，基础单位 ${g.base_unit}）\n包装换算：${pkg}\n其余 ${g.members.length - 1} 个商品档案将被删除，旧编码保留别名。`)) return;
    D.merging = g.barcode;
    D.error = '';
    renderDuplicatesTab();
    try {
      const res = await act('merge_duplicate_group', { barcode: g.barcode, request_id: uuid() });
      toast(`条码 ${g.barcode} 已合并为主商品 ${res.canonical_sku}`);
      if (host && typeof host.refresh === 'function') { try { await host.refresh(); } catch (_) {} }
    } catch (err) {
      toast('合并失败：' + errText(err), true);
    } finally {
      D.merging = '';
      await loadDuplicates();
    }
  }

  function duplicateGroupCard(g) {
    const D = S.duplicates;
    const busy = !!D.merging;
    const pkgText = (g.packaging || []).map((p) => `1 ${p.unit} = ${p.factor} ${g.base_unit}`).join('，') || '无包装换算';
    const mergeBtn = g.mergeable
      ? el('button', {
          type: 'button', class: 'btn btn-secondary btn-sm',
          text: D.merging === g.barcode ? '合并中…' : '合并本组', disabled: busy,
          onclick: (ev) => { ev.preventDefault(); ev.stopPropagation(); mergeOneDuplicateGroup(g); },
        })
      : null;
    const memberRows = (g.members || []).map((m) => el('tr', null,
      el('td', null, m.is_canonical ? el('span', { class: 'tag tag-ok', text: '主商品' }) : el('span', { class: 'tag tag-neutral', text: '并入' })),
      el('td', { class: 'mono', text: m.sku }),
      el('td', { class: 'wrap-cell', text: m.name || '—' }),
      el('td', { text: m.unit + (m.unit_factor > 1 ? ` ×${m.unit_factor}` : '') }),
      el('td', { text: m.spec || '—' }),
      el('td', { class: 'num', text: String(m.stock) }),
      el('td', { class: 'num', text: m.sale_price_cents != null ? host.formatMoney(m.sale_price_cents) : '—' }),
    ));
    const headRow = el('tr', null,
      ['处理', 'SKU', '名称', '单位', '规格', '库存', '参考售价'].map((t, i) => el('th', { class: [5, 6].includes(i) ? 'num' : '', text: t })));
    const membersTable = el('div', { class: 'brd-table-wrap', style: 'margin-top:8px' },
      el('table', { class: 'data-table' },
        el('thead', null, headRow),
        el('tbody', null, memberRows)));
    return el('details', { class: 'brd-details', style: 'border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:#fff', open: !!g.mergeable && !g.auto },
      el('summary', { style: 'cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap' },
        el('span', null,
          el('strong', { text: g.name || g.canonical_sku }),
          el('span', { class: 'cell-sub mono', style: 'margin-left:8px', text: `条码 ${g.barcode} · 主商品 ${g.canonical_sku}（${g.base_unit || '—'}）· ${g.members.length} 个档案` }),
          g.mergeable ? null : el('span', { class: 'tag tag-amber', style: 'margin-left:6px', text: '需人工处理' })),
        mergeBtn),
      el('p', { class: 'field-hint', style: 'margin:6px 0 0', text: g.mergeable
        ? `合并后包装换算：${pkgText}；主商品保留基础单位「${g.base_unit}」。`
        : `暂不能自动合并：${g.block_reason || '规格无法推断单位换算'}` }),
      membersTable);
  }

  function renderDuplicatesTab() {
    const panel = panelEl('duplicates');
    if (!panel) return;
    const D = S.duplicates;
    panel.replaceChildren();
    if (D.loading && !D.summary) {
      panel.appendChild(banner('info', '正在检查重复商品…'));
      return;
    }
    if (D.error) {
      panel.appendChild(banner('err', '读取重复商品失败：' + D.error));
      return;
    }
    const sum = D.summary || {};
    const autoCount = Number(sum.auto_groups || 0);
    const ambCount = Number(sum.ambiguous_groups || 0);
    const autoMergeable = Number(sum.auto_mergeable_groups || 0);
    const allGroups = [...D.autoGroups, ...D.ambiguousGroups];
    if (!allGroups.length && !autoCount && !ambCount) {
      panel.appendChild(banner('ok', '没有发现同条码的重复商品。'));
      return;
    }
    const autoBtn = el('button', {
      type: 'button', class: 'btn btn-primary',
      text: D.merging === 'auto' ? '正在合并…' : `一键合并同名重复商品（${fmtQty(autoMergeable)} 组）`,
      disabled: !autoMergeable || !!D.merging,
      onclick: mergeAutoDuplicates,
    });
    panel.appendChild(el('div', { class: 'panel', style: 'margin-bottom:12px' },
      el('div', { class: 'panel-body', style: 'display:flex;flex-direction:column;gap:8px' },
        el('div', { style: 'display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap' },
          el('div', null,
            el('h3', { style: 'margin:0;font-size:14.5px;font-weight:700', text: '重复商品合并' }),
            el('p', { class: 'field-hint', style: 'margin:4px 0 0;max-width:900px', text:
              `同名同条码重复：${fmtQty(autoCount)} 组（可自动合并 ${fmtQty(autoMergeable)} 组，将删除 ${fmtQty(sum.auto_will_remove || 0)} 个重复档案、保留 ${fmtQty(sum.auto_mergeable_groups || 0)} 个主商品）；` +
              `不同名或无法自动换算：${fmtQty(ambCount)} 组（其中 ${fmtQty(sum.ambiguous_mergeable_groups || 0)} 组可人工确认合并）。` })),
          autoBtn),
        el('p', { class: 'field-hint', style: 'margin:0', text: '合并规则：同一条码下以基础单位（支/瓶/袋等）为主商品，其他单位按规格换算为包装单位（如 1件=12瓶）写入「包装单位」；旧 SKU 写入别名，旧二维码标签和旧编码仍可查到这个商品。' }))));

    const mergeable = allGroups.filter((g) => g.mergeable);
    const blocked = allGroups.filter((g) => !g.mergeable);
    if (mergeable.length) {
      panel.appendChild(el('h3', { class: 'section-title', text: `可合并 / 待人工确认（${mergeable.length} 组，展开后点击「合并本组」）` }));
      const list = el('div', { style: 'display:flex;flex-direction:column;gap:8px;margin-bottom:14px' });
      for (const g of mergeable) list.appendChild(duplicateGroupCard(g));
      panel.appendChild(list);
    }
    if (blocked.length) {
      panel.appendChild(el('h3', { class: 'section-title', text: `需人工处理（${blocked.length} 组，规格无法推断换算或有库存/单据引用）` }));
      const list = el('div', { style: 'display:flex;flex-direction:column;gap:8px' });
      for (const g of blocked.slice(0, 200)) list.appendChild(duplicateGroupCard(g));
      panel.appendChild(list);
      if (blocked.length > 200) panel.appendChild(el('p', { class: 'field-hint', text: `仅显示前 200 组，其余 ${blocked.length - 200} 组请先处理已列出的问题。` }));
    }
  }

  // ---------------- 注册入口 ----------------
  function register(h) {
    if (h) host = h;
    if (!host) throw new Error('品牌管理模块需要 host');
    if (register._done) return;
    register._done = true;

    host.addView({
      id: 'brands',
      title: '商品资料',
      icon: 'tag',
      canLeave: () => true,
      mount: (root, params) => {
        const prev = S.mounted ? cleanup() : null;
        S.root = root;
        S.mounted = true;
        mountShell(root);
        applyTabChrome();

        if (!S.listenersBound) {
          S.listenersBound = true;
          window.addEventListener('daju:state-refreshed', onBackgroundRefresh);
          window.addEventListener('beforeunload', onBeforeUnload);
          window.addEventListener('keydown', onWindowKeydown);
        }

        const p = params || {};
        const tab = TABS.some((t) => t.id === p.tab) ? p.tab : DEFAULT_TAB;
        S.tab = tab;
        applyTabChrome();
        loadBrandsQuiet();

        if (tab === 'brands') loadBrands();
        else if (tab === 'products') {
          applyProductParams(p);
          renderProductsTab();
          loadProductMeta();
          loadProducts();
          loadBrandsQuiet();
        } else if (tab === 'health') loadHealth();
        else if (tab === 'duplicates') loadDuplicates();
        else if (tab === 'import') renderImportTab();

        return cleanup;
      },
    });
  }

  function cleanup() {
    // 清理计时器并移除全局监听；root DOM 由宿主管理（隐藏或重挂）
    searchBrandsDebounced.cancel();
    productSearchDebounced.cancel();
    healthSearchDebounced.cancel();
    clearTimeout(S.bgTimer);
    closeModalNow();
    S.mounted = false;
    for (const k of Object.keys(S.seqs)) S.seqs[k]++;
    if (S.listenersBound) {
      window.removeEventListener('daju:state-refreshed', onBackgroundRefresh);
      window.removeEventListener('beforeunload', onBeforeUnload);
      window.removeEventListener('keydown', onWindowKeydown);
      S.listenersBound = false;
    }
    if (S.root) S.root.classList.remove('brd-root');
    return null;
  }

  window.DajuBrands = { register };
  if (typeof window !== 'undefined' && window.dajuHost && typeof window.dajuHost.addView === 'function') {
    register(window.dajuHost);
  }
})();
