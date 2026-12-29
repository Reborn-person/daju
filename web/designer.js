/* 03 所见即所得模板设计器（原生 DOM，无构建依赖）
 * 左：控件库 + 可搜索字段树；中：毫米标尺、网格、真实分页渲染画布；右：选中元素 / 整张纸属性。
 */
import { buildSamplePayload } from './center-helpers.js';

const E = () => window.DajuPrintEngine;
const B = () => window.DajuPrintBarcode;

const PALETTE_GROUPS = [
  { title: '常用', items: [
    { type: 'text', label: '静态文字', desc: '一段固定文字，如单据标题' },
    { type: 'field', label: '动态字段', desc: '单据里的值：单号、客户、日期…' },
  ] },
  { title: '表头', items: [
    { type: 'image', label: '图片标识', desc: 'Logo 或印章图片' },
    { type: 'barcode', label: '条形码', desc: '单据号或 SKU 的条码' },
    { type: 'qrcode', label: '二维码', desc: '扫码可读的编号信息' },
  ] },
  { title: '明细', items: [
    { type: 'table', label: '明细表格', desc: '商品明细行，自动分页' },
    { type: 'sign', label: '签字栏', desc: '经办 / 复核 / 签收等签字项' },
  ] },
  { title: '装饰', items: [
    { type: 'line', label: '线条', desc: '分隔线' },
    { type: 'rect', label: '矩形框', desc: '边框或底色块' },
  ] },
];

let FIELDS_CACHE = null;
export function setFieldsMeta(meta) { if (meta) FIELDS_CACHE = meta; }
export function getFieldsMeta() { return FIELDS_CACHE || { fields: {}, line_fields: {} }; }

function deepClone(v) { return JSON.parse(JSON.stringify(v)); }

function defaultElement(type, x, y, contentW) {
  const id = 'el-' + Math.random().toString(36).slice(2, 8);
  const w = Math.min(contentW, 60);
  switch (type) {
    case 'text':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: Math.min(contentW - x, 80), height_mm: 8, text: '双击或右侧编辑文字', font_pt: 12, align: 'left' };
    case 'field':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: w, height_mm: 7, bind: 'partner', prefix: '' };
    case 'table':
      return {
        id, type: 'table', band: 'detail', x_mm: 0, y_mm: 0, width_mm: contentW, height_mm: 20, bind: 'lines',
        row_height_mm: 8, show_header: true, page_subtotal: false, grand_total: true,
        columns: [
          { bind: 'line_no', label: '序号', width_mm: Math.min(12, contentW * 0.08), align: 'center' },
          { bind: 'sku', label: '编码', width_mm: round1(contentW * 0.18) },
          { bind: 'name', label: '商品名称', width_mm: round1(contentW * 0.42) },
          { bind: 'quantity', label: '数量', width_mm: round1(contentW * 0.14), align: 'right' },
          { bind: 'unit', label: '单位', width_mm: round1(contentW * 0.08), align: 'center' },
          { bind: 'total_cents', label: '金额', width_mm: round1(contentW - Math.min(12, contentW * 0.08) - round1(contentW * 0.18) - round1(contentW * 0.42) - round1(contentW * 0.14) - round1(contentW * 0.08)), align: 'right' },
        ],
      };
    case 'sign':
      return { id, type, band: 'footer', x_mm: 0, y_mm: 5, width_mm: contentW, height_mm: 8, labels: ['经办', '复核', '签收'], pages: 'last' };
    case 'line':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: Math.min(contentW - x, 100), height_mm: 0.5, border_width_mm: 0.3, border_style: 'solid', border_color: '#333333' };
    case 'rect':
      return { id, type, band: 'body', x_mm: round1(x), y_mm: round1(y), width_mm: 60, height_mm: 20, border_width_mm: 0.3, border_color: '#555555' };
    case 'image':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: 32, height_mm: 18, src: '', keep_aspect: true };
    case 'barcode':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: Math.min(contentW - x, 50), height_mm: 16, bind: 'id', barcode_format: 'CODE128', show_text: true };
    case 'qrcode':
      return { id, type, band: 'header', x_mm: round1(x), y_mm: round1(y), width_mm: 22, height_mm: 22, bind: 'id' };
    default:
      return { id, type: 'text', band: 'header', x_mm: 0, y_mm: 0, width_mm: 50, height_mm: 8, text: type };
  }
}

function round1(n) { return Math.round(Number(n) * 10) / 10; }
function round2(n) { return Math.round(Number(n) * 100) / 100; }

export function createDesigner(host, options) {
  options = options || {};
  let template = deepClone(options.template);
  template.schema_version = template.schema_version || 1;
  template.paper = template.paper || { width_mm: 210, height_mm: 297, orientation: 'portrait', margin_mm: [10, 10, 10, 10] };

  const state = {
    meta: options.meta ? { ...options.meta } : null, // {id, revision, is_builtin}
    dirty: false,
    savedSnapshot: JSON.stringify(template),
    selected: new Set(),
    zoom: options.zoom || 1,
    snap: true,
    gridMm: 5,
    showGrid: true,
    previewMode: 'sample', // 'sample' | 'doc' | 'field' | 'actual'
    sampleVariant: 'multi',
    docPayload: options.docPayload || null,
    layout: null,
    undoStack: [],
    redoStack: [],
    clipboard: [],
    lastCalcOffset: { x: 0, y: 0 },
    profile: null, // matched calibration profile
  };

  let rootEl = null;
  let canvasWrap = null;
  let stageEl = null;
  let leftPanelBody = null;
  let rightPanelBody = null;
  let statusEl = null;
  let zoomLabel = null;
  let toolbarNameInput = null;
  let toolbarKindLabel = null;
  let toolbarRevisionLabel = null;
  let toastTimer = null;
  let layoutTimer = null;
  let renderSeq = 0;
  let offscreenMeasureHost = null;
  let disposed = false;
  let dragCleanup = null;
  let keyHandler = null;
  let autoSaveProtectedByRevision = true;
  let autoFitPending = options.zoom === undefined;

  function kindLabel(k) {
    return ({ sale: '销售出库', purchase: '采购入库', sale_return: '销售退货', purchase_return: '采购退货', transfer: '调拨单', stocktake: '盘点单' })[k] || k;
  }

  function paperTypeKey() {
    const p = template.paper;
    if (p.paper_type && /^[A-Za-z0-9_\-x×\.]{1,40}$/.test(p.paper_type)) {
      const presets = { A4: [210, 297], A5: [148, 210], 'CONT-241x140': [241, 140], 'CONT-220x140': [220, 140], 'RECEIPT-80': [80, 200], 'RECEIPT-58': [58, 180] };
      const pr = presets[p.paper_type];
      if (!pr || (Math.abs(p.width_mm - pr[0]) < 2 && Math.abs(p.height_mm - pr[1]) < 3)) return p.paper_type;
    }
    return 'CUSTOM-' + p.width_mm + 'x' + p.height_mm;
  }

  function markDirty(pushUndo, keepInspector) {
    state.dirty = true;
    updateStatus();
    scheduleLayout(pushUndo === true ? false : true, keepInspector === true);
  }

  function updateStatus(extraText) {
    if (!statusEl) return;
    const revInfo = state.meta
      ? (state.meta.is_builtin ? '内置只读（保存时自动另存副本）' : '版本 r' + state.meta.revision + (state.meta.id ? ' · ' + state.meta.id : ''))
      : '未保存的新模板';
    statusEl.textContent = (state.dirty ? '● 未保存  ' : '✓ 已保存  ') + revInfo + (extraText ? ' · ' + extraText : '');
    statusEl.classList.toggle('dirty', state.dirty);
    if (toolbarRevisionLabel) toolbarRevisionLabel.textContent = state.meta && !state.meta.is_builtin ? 'r' + state.meta.revision : (state.meta ? '内置' : '新');
  }

  function snapshotForUndo() {
    const snap = JSON.stringify(template);
    const prev = state.undoStack[state.undoStack.length - 1];
    if (prev !== snap) {
      state.undoStack.push(snap);
      if (state.undoStack.length > 80) state.undoStack.shift();
    }
    state.redoStack = [];
  }

  function undo() {
    if (!state.undoStack.length) return;
    const cur = JSON.stringify(template);
    state.redoStack.push(cur);
    template = JSON.parse(state.undoStack.pop());
    state.dirty = (JSON.stringify(template) !== state.savedSnapshot);
    state.selected = new Set(Array.from(state.selected).filter((id) => template.elements.some((e) => e.id === id)));
    renderAll();
  }

  function redo() {
    if (!state.redoStack.length) return;
    state.undoStack.push(JSON.stringify(template));
    template = JSON.parse(state.redoStack.pop());
    state.dirty = (JSON.stringify(template) !== state.savedSnapshot);
    renderAll();
  }

  function getMargins() {
    const m = template.paper.margin_mm || [10, 10, 10, 10];
    return m.map(Number);
  }

  function contentWidth() {
    const m = getMargins();
    return round2(template.paper.width_mm - m[1] - m[3]);
  }

  function effectiveHmFm() {
    let hm = Number(template.paper.header_mm) || 0, fm = Number(template.paper.footer_mm) || 0;
    for (const e of template.elements) {
      const bottom = (Number(e.y_mm) || 0) + (Number(e.height_mm) || 0);
      if (e.band === 'header') hm = Math.max(hm, bottom);
      if (e.band === 'footer') fm = Math.max(fm, bottom);
    }
    return { hm, fm };
  }

  function absPosOfElement(e) {
    const m = getMargins();
    const { fm } = effectiveHmFm();
    const hmEff = state.layout ? state.layout.meta.hm : effectiveHmFm().hm;
    const fmEff = state.layout ? state.layout.meta.fm : fm;
    let top = m[0] + (e.y_mm || 0);
    if (e.band === 'header') top = m[0] + (e.y_mm || 0);
    else if (e.band === 'footer') top = template.paper.height_mm - m[2] - fmEff + (e.y_mm || 0);
    else top = m[0] + hmEff + (e.y_mm || 0);
    return { left: m[3] + (e.x_mm || 0), top };
  }

  function bandFromYAndType(elModel) {
    if (elModel.type === 'table') return 'detail';
    return elModel.band || 'header';
  }

  // ---------------- Overflow & bounds report (exact mm) ----------------
  function computeLocalOverlays() {
    const p = template.paper;
    const m = getMargins();
    const cw = round2(p.width_mm - m[1] - m[3]);
    const ch = round2(p.height_mm - m[0] - m[2]);
    const hm = template.paper.header_mm || 0, fm = template.paper.footer_mm || 0;
    const list = [];
    for (const e of template.elements) {
      const issues = [];
      const w = Number(e.width_mm) || 0, h = Number(e.height_mm) || 0, x = Number(e.x_mm) || 0, y = Number(e.y_mm) || 0;
      if (x < -0.05) issues.push({ axis: 'left', mm: round2(-x), text: '左边缘超出 ' + round2(-x) + ' mm' });
      if (y < -0.05) issues.push({ axis: 'top', mm: round2(-y), text: '上边缘超出 ' + round2(-y) + ' mm' });
      if (x + w > cw + 0.05) issues.push({ axis: 'right', mm: round2(x + w - cw), text: '右边缘超出可打印宽度 ' + round2(x + w - cw) + ' mm' });
      if (e.band === 'header' && hm > 0 && y + h > hm + 0.5) issues.push({ axis: 'band-bottom', mm: round2(y + h - hm), text: '超出页眉高度 ' + round2(y + h - hm) + ' mm（可能压到明细）' });
      if (e.band === 'footer' && fm > 0 && y + h > fm + 0.5) issues.push({ axis: 'band-bottom', mm: round2(y + h - fm), text: '超出页脚高度 ' + round2(y + h - fm) + ' mm' });
      if (e.type === 'table' && e.columns) {
        const cs = round2(e.columns.reduce((s, c) => s + Number(c.width_mm || 0), 0));
        if (!e.receipt_mode && cs > w + 0.05) issues.push({ axis: 'cols', mm: round2(cs - w), text: '列宽总和 ' + cs + ' mm 超过表宽 ' + round2(w) + ' mm（超 ' + round2(cs - w) + ' mm）' });
      }
      if (issues.length) list.push({ id: e.id, issues });
    }
    return { list, cw, ch };
  }

  // ---------------- Public controller ----------------
  const controller = {
    get template() { return template; },
    isDirty: () => state.dirty,
    canLeave() {
      // 切去别的菜单时设计器保留在内存中，不弹原生确认框；返回时设计草稿原样还在。
      return true;
    },
    async save(opts = {}) {
      if (!host || typeof host.action !== 'function') throw new Error('宿主 host.action 不可用');
      const asCopy = !!opts.asCopy || !!(state.meta && state.meta.is_builtin);
      const clean = cleanTemplateForSave(template);
      const args = {
        request_id: (host.uuid ? host.uuid() : String(Date.now()) + Math.random()),
        template: clean,
        name: clean.name,
        save_as_copy: asCopy || !state.meta,
      };
      if (state.meta && !asCopy && !state.meta.is_builtin) {
        args.id = state.meta.id;
        args.expected_revision = state.meta.revision;
      } else if (state.meta && state.meta.is_builtin) {
        // Saving a builtin always creates a user copy
        args.name = clean.name.includes('副本') ? clean.name : clean.name + '（自定义）';
      }
      if (opts.setDefault) {
        args.set_default = true;
        args.copy_label = template.paper.copy_label || '';
      }
      try {
        const res = await host.action('save_print_template', args);
        const item = res.data && (res.data.item || res.data);
        state.meta = { id: item.id, revision: item.revision, is_builtin: !!item.is_builtin };
        template.name = item.template ? item.template.name : template.name;
        state.savedSnapshot = JSON.stringify(template);
        state.dirty = false;
        updateStatus('保存成功');
        if (typeof options.onSaved === 'function') options.onSaved(item, { isNewCopy: args.save_as_copy });
        return item;
      } catch (err) {
        // Keep draft intact; on revision conflict offer Save-as-copy or Load latest (never silent overwrite).
        if (err && err.code === 'REVISION_CONFLICT') {
          const msg = (err.message || '版本冲突') + '\n\n点「确定」将当前草稿另存为新模板副本（保留你的全部修改，不覆盖他人版本）。\n点「取消」留在草稿，可手动「加载最新版本」查看差异。';
          if (window.confirm(msg)) {
            return controller.save({ asCopy: true, setDefault: opts.setDefault });
          }
        }
        notify('保存失败（草稿已保留）：' + ((err && err.message) || String(err)), true);
        throw err;
      }
    },
    async loadTemplate(itemOrEnvelope, opts = {}) {
      const item = itemOrEnvelope.template ? itemOrEnvelope : (itemOrEnvelope.item || itemOrEnvelope);
      const defn = item.template || item;
      if (!opts.force && state.dirty && !window.confirm('当前模板有未保存修改，切换到其他模板会丢弃这些修改。\n\n点「确定」继续切换，点「取消」留在当前模板。')) {
        return false;
      }
      template = deepClone(defn);
      template.name = item.name || template.name;
      state.meta = { id: item.id || null, revision: item.revision || 1, is_builtin: !!item.is_builtin };
      if (toolbarNameInput) toolbarNameInput.value = template.name || '';
      if (toolbarKindLabel) toolbarKindLabel.textContent = kindLabel(template.kind) + ' · ' + (paperTypeKey());
      state.undoStack = [];
      state.redoStack = [];
      state.selected.clear();
      state.savedSnapshot = JSON.stringify(template);
      state.dirty = false;
      renderAll();
      if (template.kind && state.docPayload && state.docPayload.kind !== template.kind) state.docPayload = null;
      scheduleLayout(true);
      return true;
    },
    setDocumentPayload(payload) {
      state.docPayload = payload;
      if (state.previewMode !== 'sample') state.previewMode = 'actual';
      renderPreviewDataControls();
      scheduleLayout(true);
    },
    setDocumentDocAndPrompt(payload) {
      controller.setDocumentPayload(payload);
    },
    loadLatestRevision() {
      if (!state.meta || !state.meta.id || state.meta.is_builtin) return;
      host.action('get_print_template', { id: state.meta.id }).then((res) => {
        const it = res.data.item;
        template = deepClone(it.template);
        state.meta.revision = it.revision;
        if (toolbarNameInput) toolbarNameInput.value = template.name || '';
        state.savedSnapshot = JSON.stringify(template);
        state.dirty = false;
        renderAll();
        scheduleLayout(true);
      }).catch((err) => notify('加载最新版本失败：' + err.message, true));
    },
    mount(root, opts = {}) {
      rootEl = root;
      rootEl.replaceChildren();
      rootEl.classList.add('dpr');
      buildShell(rootEl);
      renderAll();
      scheduleLayout(true);
      keyHandler = onKeyDown;
      window.addEventListener('keydown', keyHandler);
      window.addEventListener('beforeunload', onBeforeUnload);
      if (opts.docPayload) controller.setDocumentPayload(opts.docPayload);
      return () => {
        disposed = true;
        if (dragCleanup) dragCleanup();
        if (layoutTimer) clearTimeout(layoutTimer);
        window.removeEventListener('keydown', keyHandler);
        window.removeEventListener('beforeunload', onBeforeUnload);
        if (offscreenMeasureHost && offscreenMeasureHost.parentNode) offscreenMeasureHost.parentNode.removeChild(offscreenMeasureHost);
      };
    },
  };

  function isDesignerVisible() {
    return !!(rootEl && rootEl.isConnected && rootEl.offsetParent !== null);
  }

  function onBeforeUnload(ev) {
    /* 不在关闭页面时弹原生离开确认 */
  }

  function cleanTemplateForSave(tpl) {
    const out = deepClone(tpl);
    delete out.id;
    delete out.builtin;
    out.paper.paper_type = paperTypeKey();
    if (out.paper.copy_label === undefined) out.paper.copy_label = '';
    return out;
  }

  function notify(msg, isErr) {
    if (host && typeof host.toast === 'function') host.toast(msg, !!isErr);
  }

  // ---------------- UI Construction ----------------
  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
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
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      n.appendChild(typeof kid === 'string' ? document.createTextNode(kid) : kid);
    }
    return n;
  }

  function buildShell(root) {
    const backBtn = el('button', { type: 'button', class: 'btn', text: '← 返回打印中心', onclick: () => {
      if (typeof options.onBack === 'function') {
        if (controller.canLeave()) options.onBack();
      } else controller.canLeave() && host.openView('print-center');
    } });

    toolbarNameInput = el('input', { type: 'text', class: 'dpr-ds-name-input', value: template.name || '未命名模板', title: '模板名称', 'aria-label': '模板名称', oninput: (e) => {
      snapshotForUndo();
      template.name = e.target.value;
      markDirty(false);
    }, onchange: () => { state.dirty = true; updateStatus(); } });
    toolbarKindLabel = el('span', { class: 'tag tag-neutral', text: kindLabel(template.kind) + ' · ' + paperTypeKey() });
    toolbarRevisionLabel = el('span', { class: 'tag tag-neutral', text: 'r1' });

    const undoBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '撤销', title: 'Ctrl+Z', onclick: undo });
    const redoBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '重做', title: 'Ctrl+Y', onclick: redo });
    zoomLabel = el('span', { class: 'dpr-sub', text: Math.round(state.zoom * 100) + '%' });

    statusEl = el('span', { class: 'dpr-ds-status' });
    updateStatus();

    const saveBtn = el('button', { type: 'button', class: 'btn btn-primary btn-sm', text: '保存', onclick: () => controller.save().catch(() => {}) });
    const saveAsBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '另存为', onclick: () => openSaveAsModal() });
    const saveDefBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '保存并设默认', onclick: () => controller.save({ setDefault: true }).then(() => notify('已保存并设为默认模板')).catch(() => {}) });
    const verBtn = el('button', { type: 'button', class: 'btn btn-sm', text: '版本历史', onclick: () => openVersionsModal() });

    const toolbar = el('div', { class: 'dpr-ds-toolbar' },
      backBtn,
      toolbarNameInput,
      toolbarKindLabel,
      toolbarRevisionLabel,
      el('span', { class: 'sep' }),
      undoBtn, redoBtn,
      el('span', { class: 'sep' }),
      el('button', { type: 'button', class: 'btn btn-sm', text: '－', onclick: () => setZoom(state.zoom - 0.1) }),
      zoomLabel,
      el('button', { type: 'button', class: 'btn btn-sm', text: '＋', onclick: () => setZoom(state.zoom + 0.1) }),
      el('button', { type: 'button', class: 'btn btn-sm', text: '适应宽度', onclick: fitZoom }),
      el('button', { type: 'button', class: 'btn btn-sm', text: '100%', onclick: () => setZoom(1) }),
      el('span', { class: 'sep' }),
      saveBtn, saveAsBtn, saveDefBtn, verBtn,
      el('span', { class: 'sep' }),
      statusEl,
    );

    // Left panel: palette + fields
    leftPanelBody = el('div', { class: 'dpr-ds-panel-body' });
    const leftPanel = el('div', { class: 'dpr-ds-left' },
      el('div', { class: 'dpr-ds-panel-head' }, el('span', { text: '控件库 & 字段' })),
      leftPanelBody,
    );

    // Center canvas
    stageEl = el('div', { class: 'dpr-sheet-stack' });
    canvasWrap = el('div', { class: 'dpr-ds-canvas-wrap', tabindex: '0', 'aria-label': '模板设计画布' }, stageEl);
    canvasWrap.addEventListener('dragover', (e) => {
      if (e.dataTransfer) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; }
    });
    canvasWrap.addEventListener('drop', onCanvasDrop);

    rightPanelBody = el('div', { class: 'dpr-ds-panel-body' });
    const rightPanel = el('div', { class: 'dpr-ds-right' },
      el('div', { class: 'dpr-ds-panel-head' }, el('span', { text: '属性设置' }), el('span', { class: 'dpr-sub', text: '单位 mm / pt' })),
      rightPanelBody,
    );

    const centerCol = el('div', { class: 'dpr-ds-center-col' },
      el('div', { 'data-role': 'center-bars', class: 'dpr-ds-center-bars' }),
      canvasWrap,
    );
    canvasWrap.style.flex = '1';
    canvasWrap.style.minHeight = '420px';
    const main = el('div', { class: 'dpr-ds-main' }, leftPanel, centerCol, rightPanel);
    root.append(toolbar, main);
    renderLeftPanel();
  }

  function setZoom(z) {
    state.zoom = Math.max(0.2, Math.min(3, Math.round(z * 100) / 100));
    if (zoomLabel) zoomLabel.textContent = Math.round(state.zoom * 100) + '%';
    scheduleLayout();
  }

  function fitZoom() {
    if (!canvasWrap) return;
    const availW = canvasWrap.clientWidth - 80;
    const z = (availW * 25.4) / (96 * template.paper.width_mm);
    setZoom(z);
  }

  function scheduleLayout(immediate, keepInspector) {
    if (layoutTimer) clearTimeout(layoutTimer);
    if (immediate) { renderCanvasAndInspector(keepInspector); return; }
    layoutTimer = setTimeout(() => { renderCanvasAndInspector(keepInspector); }, 80);
  }

  function activePreviewData() {
    if (state.previewMode === 'actual' || state.previewMode === 'doc') {
      if (state.docPayload && state.docPayload.kind === template.kind) return state.docPayload;
    }
    const variant = state.previewMode === 'field' ? 'one' : state.sampleVariant;
    const s = buildSamplePayload(template.kind || 'sale', variant);
    if (state.previewMode === 'field') {
      // Field mode: replace strings with [字段名] visual labels on field elements via separate flag
    }
    return s;
  }

  function renderAll() {
    renderLeftPanel();
    renderCanvasAndInspector();
    renderPreviewDataControls();
  }

  function renderPreviewDataControls() {
    if (!stageEl) return;
    let holder = canvasWrap.parentNode.querySelector('[data-role="preview-mode-bar"]');
    if (!holder) {
      const bar = el('div', { 'data-role': 'preview-mode-bar', class: 'dpr-preview-bar' });
      const barsHost = rootEl.querySelector('[data-role="center-bars"]') || canvasWrap.parentNode;
      barsHost.appendChild(bar);
      holder = bar;
    }
    holder.replaceChildren();
    holder.appendChild(el('span', { class: 'dpr-sub', text: '预览数据' }));
    btnGroup(['sample', '示例数据'], ['actual', '当前单据'], ['field', '只看字段名']).forEach((b) => holder.appendChild(b));
    function btnGroup(...pairs) {
      return pairs.map(([val, label]) => el('button', {
        type: 'button', class: 'btn btn-sm' + (state.previewMode === val ? ' btn-accent-soft' : ''), text: label,
        'aria-pressed': state.previewMode === val ? 'true' : 'false',
        onclick: () => {
          if (val === 'actual' && (!state.docPayload || state.docPayload.kind !== template.kind)) {
            openPickRealDocModal();
            return;
          }
          state.previewMode = val;
          renderPreviewDataControls();
          scheduleLayout(true);
        },
      }));
    }
    holder.appendChild(el('span', { class: 'dpr-preview-bar-sep', 'aria-hidden': 'true' }));
    holder.appendChild(el('label', { class: 'dpr-check' },
      el('input', { type: 'checkbox', checked: state.snap, 'aria-label': '网格吸附', onchange: (e) => { state.snap = e.target.checked; } }),
      document.createTextNode(' 网格吸附')));
    holder.appendChild(el('label', { class: 'dpr-check' },
      el('input', { type: 'checkbox', checked: state.showGrid, onchange: (e) => { state.showGrid = e.target.checked; renderCanvasAndInspector(); } }),
      document.createTextNode(' 显示网格')));
    holder.appendChild(el('button', { type: 'button', class: 'btn btn-sm', text: '校准页预览', onclick: previewCalibrationPage }));
  }

  function previewCalibrationPage() {
    if (!canvasWrap) return;
    const m = getMargins();
    const paper = Object.assign({}, template.paper, { margin_mm: m });
    const ox = state.profile ? state.profile.offset_x_mm : 0;
    const oy = state.profile ? state.profile.offset_y_mm : 0;
    E().buildCalibrationLayout(paper, ox, oy).then((lr) => {
      const scale = state.zoom;
      const pageW = lr.width_mm, pageH = lr.height_mm;
      const scaledPageWpx = pageW * E().MM_TO_PX * scale;
      const scaledPageHpx = pageH * E().MM_TO_PX * scale;
      stageEl.style.transform = '';
      stageEl.style.width = (scaledPageWpx + 80) + 'px';
      stageEl.replaceChildren();
      (lr.pages.length ? lr.pages : []).forEach((pl, idx) => {
        const pageShell = el('div', {
          class: 'dpr-canvas-page',
          style: { width: scaledPageWpx + 'px', height: scaledPageHpx + 'px', marginBottom: '14px' },
          'data-canvas-page': String(idx),
        });
        const scaledInner = el('div', {
          style: { position: 'absolute', left: '0', top: '0', width: pageW + 'mm', height: pageH + 'mm', transformOrigin: 'top left', transform: 'scale(' + scale + ')' },
        });
        const pg = E().renderPageNode(lr, pl, { template: lr.template, offsetXmm: ox, offsetYmm: oy });
        pg.style.margin = '0';
        pg.style.boxShadow = 'none';
        scaledInner.appendChild(pg);
        pageShell.appendChild(scaledInner);
        stageEl.appendChild(pageShell);
      });
      renderRulers(scaledPageWpx);
      notify('已进入套打校准标尺预览（含 100mm 标尺与十字定位点，坐标平移已生效）');
    });
  }

  function renderLeftPanel() {
    if (!leftPanelBody) return;
    leftPanelBody.replaceChildren();
    leftPanelBody.appendChild(el('div', { class: 'dpr-insp-title', text: '点击或拖入画布添加控件' }));
    for (const group of PALETTE_GROUPS) {
      leftPanelBody.appendChild(el('div', { class: 'dpr-pal-group-title', text: group.title }));
      const pal = el('div', { class: 'dpr-palette' });
      for (const item of group.items) {
        const it = el('div', { class: 'dpr-pal-item', text: item.label, title: item.desc, draggable: 'true', tabindex: '0', role: 'button', 'aria-label': '添加控件：' + item.label });
        it.addEventListener('dragstart', (ev) => {
          ev.dataTransfer.setData('application/dpr-type', item.type);
          ev.dataTransfer.effectAllowed = 'copy';
        });
        it.addEventListener('click', () => addControl(item.type));
        it.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); addControl(item.type); }
        });
        pal.appendChild(it);
      }
      leftPanelBody.appendChild(pal);
    }

    // Field tree search
    const searchInp = el('input', { type: 'search', class: 'dpr-field-search', placeholder: '搜索可绑定字段…' });
    const fieldList = el('div');
    leftPanelBody.append(el('div', { class: 'dpr-insp-title', text: '可绑定字段树（点击添加到页眉）' }), searchInp, fieldList);

    const renderFields = () => {
      const q = searchInp.value.trim().toLowerCase();
      fieldList.replaceChildren();
      const meta = getFieldsMeta();
      const headerFields = Object.values(meta.fields || {});
      const groups = new Map();
      for (const f of headerFields) {
        if (f.sensitive) continue; // hidden by default; can still bind via property dropdown when explicitly enabled
        if (f.kinds && f.kinds.length && template.kind && !f.kinds.includes(template.kind) && !f.env) continue;
        if (q && !f.label.toLowerCase().includes(q) && !f.key.toLowerCase().includes(q)) continue;
        const g = f.group || '其他';
        if (!groups.has(g)) groups.set(g, []);
        groups.get(g).push(f);
      }
      for (const [g, list] of groups.entries()) {
        const box = el('div', { class: 'dpr-field-group' }, el('div', { class: 'dpr-field-group-title', text: g }));
        for (const f of list) {
          const pill = el('span', { class: 'dpr-field-pill', text: f.label, title: '字段键：' + f.key + '（点击添加到页眉，或拖到画布）', draggable: 'true', tabindex: '0', role: 'button', 'aria-label': '添加字段：' + f.label });
          pill.addEventListener('click', () => addFieldElement(f.key, f.label));
          pill.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); addFieldElement(f.key, f.label); }
          });
          pill.addEventListener('dragstart', (ev) => {
            ev.dataTransfer.setData('application/dpr-field', f.key);
            ev.dataTransfer.effectAllowed = 'copy';
          });
          box.appendChild(pill);
        }
        fieldList.appendChild(box);
      }
      // Line fields group
      const lineFields = Object.values(meta.line_fields || {}).filter((f) => !q || f.label.toLowerCase().includes(q) || f.key.toLowerCase().includes(q));
      const lb = el('div', { class: 'dpr-field-group' }, el('div', { class: 'dpr-field-group-title', text: '明细列字段（点击新增到明细表，或选中表格后添加）' }));
      for (const f of lineFields) {
        const pill = el('span', { class: 'dpr-field-pill', text: f.label, title: '点击添加列到明细表格', draggable: 'true', tabindex: '0', role: 'button', 'aria-label': '添加明细列：' + f.label });
        pill.addEventListener('click', () => addLineColumn(f.key, f.label));
        pill.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); addLineColumn(f.key, f.label); }
        });
        boxAppend(lb, pill);
      }
      fieldList.appendChild(lb);
    };
    function boxAppend(parent, child) { parent.appendChild(child); }
    searchInp.addEventListener('input', renderFields);
    renderFields();
  }

  function findFreePos(band, w, h) {
    const cw = contentWidth();
    let x = 2, y = 2;
    const occupied = template.elements.filter((e) => e.band === band);
    for (let attempt = 0; attempt < 80; attempt++) {
      const conflict = occupied.some((e) => x < (e.x_mm + e.width_mm) && x + w > e.x_mm && y < (e.y_mm + e.height_mm) && y + h > e.y_mm);
      if (!conflict && x + w <= cw) return { x: round1(x), y: round1(y) };
      x += 5;
      if (x + w > cw - 2) { x = 2; y += 4; }
    }
    return { x: 2, y: Math.max(0, round1(cw / 8)) };
  }

  function addControl(type, atPos) {
    snapshotForUndo();
    const band = type === 'table' ? 'detail' : (type === 'sign' ? 'footer' : 'header');
    let pos = atPos || findFreePos(band, 60, 8);
    if (type === 'table') {
      const existing = template.elements.find((e) => e.type === 'table');
      if (existing) {
        state.selected = new Set([existing.id]);
        notify('当前模板已有明细表，已为你选中；可拖入字段新增列');
        renderCanvasAndInspector();
        return;
      }
      pos = { x: 0, y: 2 };
    }
    const ne = defaultElement(type, pos.x, pos.y, contentWidth());
    ne.band = band;
    template.elements.push(ne);
    state.selected = new Set([ne.id]);
    markDirty(false);
    renderCanvasAndInspector();
  }

  function addFieldElement(bindKey, label) {
    snapshotForUndo();
    const isLine = LINE_KEY_SET().has(bindKey) && !HEADER_KEY_SET().has(bindKey);
    if (isLine) { addLineColumn(bindKey, label); return; }
    const pos = findFreePos('header', 60, 7);
    const ne = { id: 'f-' + Math.random().toString(36).slice(2, 7), type: 'field', band: 'header', x_mm: pos.x, y_mm: pos.y, width_mm: Math.min(contentWidth() - pos.x, 70), height_mm: 7, bind: bindKey };
    template.elements.push(ne);
    state.selected = new Set([ne.id]);
    markDirty(false);
    renderCanvasAndInspector();
  }

  function HEADER_KEY_SET() { return new Set(Object.keys(getFieldsMeta().fields || {})); }
  function LINE_KEY_SET() { return new Set(Object.keys(getFieldsMeta().line_fields || {})); }

  function addLineColumn(bindKey, label) {
    let tbl = state.selected.size === 1 ? template.elements.find((e) => state.selected.has(e.id) && e.type === 'table') : null;
    if (!tbl) tbl = template.elements.find((e) => e.type === 'table');
    if (!tbl) { addControl('table'); tbl = template.elements.find((e) => e.type === 'table'); }
    if (!tbl) return;
    snapshotForUndo();
    const colW = Math.max(14, round1(tbl.width_mm * 0.12));
    tbl.columns.forEach((c) => { c.width_mm = round2(c.width_mm * (tbl.width_mm - colW) / tbl.width_mm); });
    const last = tbl.columns[tbl.columns.length - 1];
    const sum = tbl.columns.reduce((s, c) => s + c.width_mm, 0);
    if (last && sum < tbl.width_mm) last.width_mm = round2(last.width_mm + (tbl.width_mm - sum));
    tbl.columns.push({ bind: bindKey, label, width_mm: colW, align: ['quantity', 'total_cents', 'unit_price_cents'].includes(bindKey) ? 'right' : 'left' });
    state.selected = new Set([tbl.id]);
    markDirty(false);
    renderCanvasAndInspector();
  }

  function onCanvasDrop(ev) {
    ev.preventDefault();
    const r = canvasWrap.getBoundingClientRect();
    // 44px left stage padding; 20px sticky ruler + 28px top stage padding above the paper.
    const mmX = (ev.clientX - r.left + canvasWrap.scrollLeft - 44) / (state.zoom * 96 / 25.4);
    const mmY = (ev.clientY - r.top + canvasWrap.scrollTop - 48) / (state.zoom * 96 / 25.4);
    const m = getMargins();
    const contentX = round1(Math.max(0, mmX - m[3]));
    const cw = contentWidth();
    const bandInfo = bandAtAbsY(mmY);
    const pos = { x: Math.min(Math.max(0, contentX), Math.max(0, cw - 30)), y: Math.max(0, bandInfo.relY) };
    const fieldKey = ev.dataTransfer && ev.dataTransfer.getData('application/dpr-field');
    const type = ev.dataTransfer && ev.dataTransfer.getData('application/dpr-type');
    if (fieldKey) {
      snapshotForUndo();
      const ne = { id: 'f-' + Math.random().toString(36).slice(2, 7), type: 'field', band: bandInfo.band, x_mm: pos.x, y_mm: pos.y, width_mm: Math.min(cw - pos.x, 65), height_mm: 7, bind: fieldKey };
      template.elements.push(ne);
      state.selected = new Set([ne.id]);
      markDirty(false);
      renderCanvasAndInspector();
    } else if (type) {
      if (type === 'table') { addControl('table', { x: 0, y: pos.y }); }
      else {
        snapshotForUndo();
        const ne = defaultElement(type, pos.x, pos.y, cw);
        ne.band = type === 'sign' ? 'footer' : bandInfo.band;
        template.elements.push(ne);
        state.selected = new Set([ne.id]);
        markDirty(false);
        renderCanvasAndInspector();
      }
    }
  }

  function bandAtAbsY(absY) {
    const m = getMargins();
    const hmEff = state.layout ? state.layout.meta.hm : effectiveHmFm().hm;
    const fmEff = state.layout ? state.layout.meta.fm : effectiveHmFm().fm;
    const headerEnd = m[0] + hmEff;
    const footerStart = template.paper.height_mm - m[2] - fmEff;
    if (absY < headerEnd) return { band: 'header', relY: round1(absY - m[0]) };
    if (absY > footerStart) return { band: 'footer', relY: round1(absY - footerStart) };
    return { band: 'detail', relY: round1(absY - headerEnd) };
  }

  // ---------------- Canvas rendering (real engine layout + interactive overlays) ----------------
  async function renderCanvasAndInspector(keepInspector) {
    if (layoutTimer) { clearTimeout(layoutTimer); layoutTimer = null; }
    if (!stageEl || disposed) return;
    const seq = ++renderSeq;
    const data = activePreviewData();
    const tplCopy = deepClone(template);
    const lr = await E().layoutDocument(tplCopy, data, { barcodeApi: B(), copy_label: tplCopy.paper.copy_label || '' });
    if (disposed || seq !== renderSeq) return;
    lr.template = tplCopy;
    state.layout = lr;

    const pageW = lr.width_mm, pageH = lr.height_mm;
    // First render on desktop: fit the real paper width inside the work area instead of starting at a clipped 100%.
    if (autoFitPending && canvasWrap && canvasWrap.clientWidth > 0) {
      autoFitPending = false;
      if (canvasWrap.clientWidth >= 600) {
        const fit = ((canvasWrap.clientWidth - 80) * 25.4) / (96 * pageW);
        const target = Math.max(0.2, Math.min(1, Math.round(fit * 100) / 100));
        if (fit >= 0.45 && target < state.zoom) {
          state.zoom = target;
          if (zoomLabel) zoomLabel.textContent = Math.round(state.zoom * 100) + '%';
        }
      }
    }
    stageEl.style.transform = '';
    stageEl.replaceChildren();
    const scale = state.zoom;
    const scaledPageWpx = pageW * E().MM_TO_PX * scale;
    const scaledPageHpx = pageH * E().MM_TO_PX * scale;
    stageEl.style.width = (scaledPageWpx + 80) + 'px';

    // Warning summary banner on canvas top
    const over = computeLocalOverlays();
    const warnBox = el('div', { style: { width: scaledPageWpx + 'px', marginBottom: '8px', fontSize: '12px' } });
    if (lr.errors.length) {
      warnBox.appendChild(el('div', { class: 'dpr-alert err', text: '分页错误：' + lr.errors.join('\n') }));
    }
    const allWarn = [...lr.warnings];
    if (over.list.length) allWarn.push('以下组件越界（不会自动裁切或缩小）：' + over.list.map((o) => o.id + '（' + o.issues.map((i) => i.text).join('；') + '）').join('、'));
    if (allWarn.length) warnBox.appendChild(el('div', { class: 'dpr-alert warn', text: allWarn.slice(0, 6).join('\n') + (allWarn.length > 6 ? '\n…共 ' + allWarn.length + ' 条提示' : '') }));
    stageEl.appendChild(warnBox);

    // Choose which page(s) to show interactively — render all pages; page 1 carries full drag/drop handles
    const pagesToRender = lr.pages.length ? lr.pages : [{ page_no: 1, page_count: 1, realRows: [], fillerCount: 0 }];
    pagesToRender.forEach((pl, idx) => {
      const pageShell = el('div', { class: 'dpr-canvas-page', style: {
        width: scaledPageWpx + 'px', height: scaledPageHpx + 'px', marginBottom: '14px',
      }, 'data-canvas-page': String(idx) });

      const scaledInner = el('div', {
        style: { position: 'absolute', left: '0', top: '0', width: pageW + 'mm', height: pageH + 'mm', transformOrigin: 'top left', transform: 'scale(' + scale + ')' },
      });
      // Render real layout into scaledInner (so DOM coordinates match actual print pixels)
      const pageNode = E().renderPageNode(lr, pl, { template: tplCopy, copy_label: tplCopy.paper.copy_label || '' });
      pageNode.style.margin = '0';
      pageNode.style.boxShadow = 'none';
      scaledInner.appendChild(pageNode);

      if (state.showGrid && idx === 0) {
        const grid = el('div', { class: 'dpr-grid-overlay', style: {
          width: pageW + 'mm', height: pageH + 'mm',
          backgroundImage: 'linear-gradient(to right, rgba(0,0,0,.06) 1px, transparent 1px), linear-gradient(to bottom, rgba(0,0,0,.06) 1px, transparent 1px)',
          backgroundSize: (state.gridMm * E().MM_TO_PX) + 'px ' + (state.gridMm * E().MM_TO_PX) + 'px',
        } });
        scaledInner.appendChild(grid);
      }

      if (idx === 0 || !lr.pages.length) {
        renderInteractiveOverlays(scaledInner, tplCopy, lr, data, pageW, pageH);
      }

      // Ruler H & V above/left of each page (simplified px ticks in screen space)
      pageShell.appendChild(scaledInner);
      stageEl.appendChild(pageShell);
    });

    renderRulers(scaledPageWpx);
    if (keepInspector) renderInspectorValuesOnly();
    else renderInspector();
    renderPageSummary(lr);
  }

  function renderRulers(pageWpx) {
    // Top ruler sticks vertically but scrolls horizontally with the paper so ticks stay aligned.
    let ruler = canvasWrap.querySelector('[data-role="ruler-h"]');
    if (ruler) ruler.remove();
    ruler = el('div', { 'data-role': 'ruler-h', class: 'dpr-ruler-h', 'aria-hidden': 'true', style: { width: (pageWpx + 80) + 'px' } });
    const inner = el('div', { class: 'dpr-ruler-inner', style: { width: pageWpx + 'px' } });
    const totalMm = Math.ceil(template.paper.width_mm / 10) * 10;
    for (let mm = 0; mm <= totalMm; mm += 10) {
      const leftPx = mm * E().MM_TO_PX * state.zoom;
      const tick = el('div', { style: { position: 'absolute', left: leftPx + 'px', bottom: '0', width: '1px', height: (mm % 50 === 0 ? '10px' : '6px'), background: '#8C857C' } });
      inner.appendChild(tick);
      if (mm % 20 === 0 && mm > 0) {
        inner.appendChild(el('span', { text: String(mm), style: { position: 'absolute', left: (leftPx + 2) + 'px', top: '0', fontSize: '9px' } }));
      }
    }
    ruler.appendChild(inner);
    canvasWrap.insertBefore(ruler, canvasWrap.firstChild);
  }

  function renderPageSummary(lr) {
    let sumBar = rootEl.querySelector('[data-role="page-summary"]');
    if (!sumBar) {
      sumBar = el('div', { 'data-role': 'page-summary', style: { fontSize: '12px', color: '#6F6961', marginTop: '6px', padding: '4px 6px' } });
      const barsHost = rootEl.querySelector('[data-role="center-bars"]') || canvasWrap.parentNode;
      barsHost.appendChild(sumBar);
    }
    const ranges = lr.pages.map((p) => '第' + p.page_no + '页:' + (p.realRows.length ? (p.realRows[0].line_no + '–' + p.realRows[p.realRows.length - 1].line_no + '行(' + p.realRows.length + '行)') : '0行')).join('  ');
    sumBar.textContent = '纸型 ' + lr.width_mm + '×' + lr.height_mm + ' mm · 共 ' + lr.pages.length + ' 页 · ' + (ranges || '无明细');
  }

  function renderInteractiveOverlays(container, tplCopy, lr, data, pageW, pageH) {
    const m = getMargins();
    const hmEff = lr.meta.hm, fmEff = lr.meta.fm;
    const overMap = new Map(computeLocalOverlays().list.map((o) => [o.id, o]));
    const ctx = { page_no: 1, page_count: lr.pages.length || 1, copy_label: tplCopy.paper.copy_label || '' };

    tplCopy.elements.forEach((e) => {
      const isSelected = state.selected.has(e.id);
      // Compute absolute position in page mm
      let leftMm, topMm;
      if (e.band === 'header') { leftMm = m[3] + e.x_mm; topMm = m[0] + e.y_mm; }
      else if (e.band === 'footer') { leftMm = m[3] + e.x_mm; topMm = pageH - m[2] - fmEff + e.y_mm; }
      else {
        leftMm = m[3] + e.x_mm;
        if (e.flow_mode === 'follow' && lr.meta && lr.meta.contentW) {
          // Follow tables on current page: find rendered table/summary bottom via DOM below
          topMm = (m[0] + hmEff) + (e.y_mm || 0);
        } else {
          topMm = m[0] + hmEff + (e.y_mm || 0);
        }
      }

      const wrap = el('div', {
        class: 'dpr-node' + (isSelected && state.selected.size === 1 ? ' selected' : '') + (isSelected && state.selected.size > 1 ? ' multi-selected' : '') + (e.locked ? ' locked' : ''), 'data-el-type': e.type, 'data-bind': e.bind || '',
        'data-node-id': e.id, title: e.id + ' (' + e.type + ')' + (e.locked ? ' [已锁定]' : ''),
        style: { left: (leftMm * E().MM_TO_PX) + 'px', top: (topMm * E().MM_TO_PX) + 'px', width: (e.width_mm * E().MM_TO_PX) + 'px', height: (e.height_mm * E().MM_TO_PX) + 'px' },
      });

      if (overMap.has(e.id)) {
        wrap.style.outline = '2px solid rgba(185,28,28,.75)';
        wrap.style.background = 'rgba(254,202,202,.18)';
      }

      // Visual content preview inside node wrapper
      renderNodeInnerPreview(wrap, e, tplCopy, data, ctx);

      // Band visual guide lines on first render
      wrap.addEventListener('pointerdown', (ev) => onNodePointerDown(ev, e.id));
      wrap.addEventListener('dblclick', (ev) => {
        ev.stopPropagation();
        if (e.type === 'text') inlineEditText(e);
        else if (e.type === 'table') editColumnsModal(e);
      });

      if (isSelected && !e.locked) {
        for (const h of ['nw', 'ne', 'sw', 'se']) {
          const hd = el('div', { class: 'dpr-handle', 'data-handle': h, style: {
            left: h.endsWith('w') ? '0px' : '100%',
            top: h.startsWith('n') ? '0px' : '100%',
          } });
          hd.addEventListener('pointerdown', (ev) => onResizePointerDown(ev, e.id, h));
          wrap.appendChild(hd);
        }
      }

      // Table column resize handles
      if (isSelected && e.type === 'table' && !e.locked && e.columns) {
        let acc = 0;
        e.columns.forEach((c, ci) => {
          acc = round2(acc + Number(c.width_mm || 0));
          if (ci < e.columns.length - 1) {
            const ch = el('div', { class: 'dpr-col-handle', title: '拖动调整第 ' + (ci + 1) + ' 列宽', style: { left: (acc * E().MM_TO_PX) + 'px', height: Math.min(e.height_mm * E().MM_TO_PX, 60) + 'px' } });
            ch.addEventListener('pointerdown', (ev) => onColResizePointerDown(ev, e.id, ci));
            wrap.appendChild(ch);
          }
        });
      }

      container.appendChild(wrap);
    });

    // Click blank canvas -> deselect & show paper props
    container.addEventListener('pointerdown', (ev) => {
      if (ev.target === container || ev.classList && (ev.target.classList.contains('dpr-page') || ev.target.classList.contains('dpr-page-inner') || ev.target.classList.contains('dpr-grid-overlay'))) {
        if (!ev.shiftKey) state.selected.clear();
        renderSelectionStylesOnly();
        renderInspector();
      }
    });
  }

  function renderNodeInnerPreview(wrap, e, tplCopy, data, ctx) {
    // Underlying layer already renders the exact print pixels via DajuPrintEngine.renderPageNode.
    // Overlays here are interactive frames (selection outlines, resize handles, column guides)
    // plus placeholder hints for empty resources. Never double-draw the same text on top.
    if (e.type === 'table' && Array.isArray(e.columns)) {
      wrap.style.background = 'transparent';
      let acc = 0;
      e.columns.forEach((c, i) => {
        acc = round2(acc + Number(c.width_mm || 0));
        if (i < e.columns.length - 1) {
          wrap.appendChild(el('div', { style: { position: 'absolute', left: (acc * E().MM_TO_PX) + 'px', top: '0', width: '1px', height: '100%', background: 'rgba(234,88,12,.18)', pointerEvents: 'none' } }));
        }
      });
      // Faint field-name badge at top-left only when field mode is selected or table selected
      if (state.previewMode === 'field' || state.selected.has(e.id)) {
        wrap.appendChild(el('span', { text: '明细表 lines · ' + e.columns.length + ' 列', style: { position: 'absolute', left: '2px', bottom: '2px', fontSize: '9px', color: '#C2410C', background: 'rgba(255,247,237,.9)', padding: '0 4px', borderRadius: '2px', pointerEvents: 'none' } }));
      }
    } else if (e.type === 'text' || e.type === 'field') {
      if (state.previewMode === 'field' && e.type === 'field') {
        // In field-name mode, veil underlying text with white and show bind name
        wrap.style.background = '#ffffff';
        wrap.style.color = '#C2410C';
        wrap.style.fontSize = (e.font_pt || tplCopy.paper.font_pt || 10) + 'pt';
        wrap.style.padding = '1px 2px';
        wrap.style.textAlign = e.align || 'left';
        wrap.textContent = '[' + (e.bind || '') + ']';
      } else {
        wrap.style.background = state.selected.has(e.id) ? 'rgba(234,88,12,.08)' : 'transparent';
      }
    } else if (e.type === 'image' && !e.src) {
      wrap.textContent = '[图片标识 · 右侧上传]';
      wrap.style.cssText += ';border:1px dashed #A8A29E;color:#78716C;font-size:10px;display:flex;align-items:center;justify-content:center;background:rgba(255,255,255,.7);';
    }
    if (e.opacity !== undefined) wrap.style.opacity = String(e.opacity);
  }

  function renderSelectionStylesOnly() {
    if (!stageEl) return;
    stageEl.querySelectorAll('.dpr-node').forEach((n) => {
      const id = n.dataset.nodeId;
      const sel = state.selected.has(id);
      n.classList.toggle('selected', sel && state.selected.size === 1);
      n.classList.toggle('multi-selected', sel && state.selected.size > 1);
    });
    scheduleLayout(true);
  }

  function inlineEditText(e) {
    const val = window.prompt('编辑静态文字内容（特殊字符会原样显示为普通文本）', e.text || '');
    if (val !== null) {
      snapshotForUndo();
      e.text = val;
      markDirty(false);
      renderCanvasAndInspector();
    }
  }

  // ---------------- Drag / Resize / Column resize with grid snap ----------------
  function snapMm(v) {
    if (!state.snap) return round2(v);
    const g = state.gridMm || 5;
    return round1(Math.round(v / g) * g);
  }

  function onNodePointerDown(ev, id) {
    if (ev.button !== 0) return;
    ev.stopPropagation();
    const e = template.elements.find((x) => x.id === id);
    if (!e) return;
    if (!state.selected.has(id)) {
      if (ev.shiftKey) state.selected.add(id);
      else state.selected = new Set([id]);
    } else if (ev.shiftKey && state.selected.size > 1) {
      // Allow toggling off on click without drag
    }
    // Visual selection update immediately
    stageEl.querySelectorAll('.dpr-node').forEach((n) => {
      const sel = state.selected.has(n.dataset.nodeId);
      n.classList.toggle('selected', sel && state.selected.size === 1);
      n.classList.toggle('multi-selected', sel && state.selected.size > 1);
    });

    if (e.locked) { renderInspector(); return; }

    const movable = Array.from(state.selected).map((sid) => template.elements.find((x) => x.id === sid)).filter((x) => x && !x.locked);
    if (!movable.length) return;
    const startX = ev.clientX, startY = ev.clientY;
    const pxToMm = 1 / (state.zoom * E().MM_TO_PX);
    const startPositions = movable.map((m) => ({ el: m, x: Number(m.x_mm) || 0, y: Number(m.y_mm) || 0, band: m.band }));
    const mMargins = getMargins();
    const hmEff = state.layout ? state.layout.meta.hm : effectiveHmFm().hm;
    let moved = false;
    let lastUndoPushed = false;

    const onMove = (me) => {
      const dxMm = (me.clientX - startX) * pxToMm;
      const dyMm = (me.clientY - startY) * pxToMm;
      if (!moved && Math.hypot(dxMm, dyMm) < 0.8) return;
      if (!moved) {
        moved = true;
        snapshotForUndo();
      }
      const cw = contentWidth();
      movable.forEach((m, idx) => {
        const s = startPositions[idx];
        let nx = s.x + dxMm, ny = s.y + dyMm;
        if (state.snap) { nx = Math.round(nx / state.gridMm) * state.gridMm; ny = Math.round(ny / state.gridMm) * state.gridMm; }
        nx = round2(nx); ny = round2(ny);
        // Allow overflow beyond right/bottom to show warnings (never silently clamp!), only keep >= 0
        nx = Math.max(0, nx); ny = Math.max(0, ny);
        if (m.type === 'table') { m.x_mm = nx; m.y_mm = ny; }
        else {
          // Cross-band vertical movement: convert absolute mm delta to target band
          if (s.band === 'detail') {
            // compute page-absolute top for start and now
            const oldPageTop = mMargins[0] + hmEff + s.y;
            const newPageTop = oldPageTop + dyMm;
            const bandInfo = bandAtAbsY(newPageTop);
            if (bandInfo.band !== m.band) m.band = bandInfo.band;
            m.y_mm = snapMm(bandInfo.relY);
          } else if (s.band === 'header') {
            const oldPageTop = mMargins[0] + s.y;
            const newPageTop = oldPageTop + dyMm;
            const bandInfo = bandAtAbsY(newPageTop);
            if (bandInfo.band !== m.band && m.type !== 'sign') m.band = bandInfo.band;
            const base = m.band === 'header' ? mMargins[0] : (m.band === 'detail' ? mMargins[0] + hmEff : template.paper.height_mm - mMargins[2] - (state.layout ? state.layout.meta.fm : 14));
            m.y_mm = snapMm(newPageTop - base);
          } else {
            m.y_mm = Math.max(0, round2(ny));
          }
        }
        m.x_mm = Math.max(0, snapMm(nx));
        updateNodeDomPos(m.id);
      });
      renderInspectorValuesOnly();
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      dragCleanup = null;
      if (moved) { markDirty(true); }
      else { renderInspector(); }
    };
    dragCleanup = onUp;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  }

  function updateNodeDomPos(id) {
    if (!stageEl) return;
    const e = template.elements.find((x) => x.id === id);
    if (!e) return;
    const node = stageEl.querySelector('.dpr-node[data-node-id="' + CSS.escape(id) + '"]');
    if (!node) return;
    const m = getMargins();
    const hmEff = state.layout ? state.layout.meta.hm : effectiveHmFm().hm;
    const fmEff = state.layout ? state.layout.meta.fm : effectiveHmFm().fm;
    const pageH = template.paper.height_mm;
    let topMm;
    if (e.band === 'header') topMm = m[0] + e.y_mm;
    else if (e.band === 'footer') topMm = pageH - m[2] - fmEff + e.y_mm;
    else topMm = m[0] + hmEff + e.y_mm;
    node.style.left = ((m[3] + e.x_mm) * E().MM_TO_PX) + 'px';
    node.style.top = (topMm * E().MM_TO_PX) + 'px';
    node.style.width = (e.width_mm * E().MM_TO_PX) + 'px';
    node.style.height = (e.height_mm * E().MM_TO_PX) + 'px';
  }

  function onResizePointerDown(ev, id, handle) {
    ev.stopPropagation();
    ev.preventDefault();
    const e = template.elements.find((x) => x.id === id);
    if (!e || e.locked) return;
    snapshotForUndo();
    const sx = ev.clientX, sy = ev.clientY;
    const pxToMm = 1 / (state.zoom * E().MM_TO_PX);
    const orig = { x: e.x_mm, y: e.y_mm, w: e.width_mm, h: e.height_mm };
    const onMove = (me) => {
      const dx = (me.clientX - sx) * pxToMm;
      const dy = (me.clientY - sy) * pxToMm;
      let { x, y, w, h } = orig;
      if (handle.includes('e')) w = round2(orig.w + dx);
      if (handle.includes('s')) h = round2(orig.h + dy);
      if (handle.includes('w')) { x = round2(orig.x + dx); w = round2(orig.w - dx); }
      if (handle.includes('n')) { y = round2(orig.y + dy); h = round2(orig.h - dy); }
      if (w < 3) { if (handle.includes('w')) x = orig.x + orig.w - 3; w = 3; }
      if (h < 2 && e.type !== 'line') { if (handle.includes('n')) y = orig.y + orig.h - 2; h = 2; }
      if (e.type === 'table') { x = round2(x); y = round2(y); }
      e.x_mm = Math.max(0, x); e.y_mm = Math.max(0, y); e.width_mm = w; e.height_mm = Math.max(0.2, h);
      // Scale table columns proportionally when resizing table width from corners/edges
      if (e.type === 'table' && handle.includes('e') && Array.isArray(e.columns)) {
        const sum = e.columns.reduce((s, c) => s + Number(c.width_mm || 0), 0);
        if (sum > 0) e.columns.forEach((c) => { c.width_mm = round2(Number(c.width_mm) * e.width_mm / sum); });
      }
      updateNodeDomPos(e.id);
      renderInspectorValuesOnly();
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      dragCleanup = null;
      markDirty(true);
    };
    dragCleanup = onUp;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  }

  function onColResizePointerDown(ev, tableId, colIdx) {
    ev.stopPropagation();
    ev.preventDefault();
    const tbl = template.elements.find((x) => x.id === tableId);
    if (!tbl || !tbl.columns) return;
    snapshotForUndo();
    const sx = ev.clientX;
    const pxToMm = 1 / (state.zoom * E().MM_TO_PX);
    const origCols = tbl.columns.map((c) => ({ ...c }));
    const onMove = (me) => {
      const dxMm = (me.clientX - sx) * pxToMm;
      tbl.columns = origCols.map((c) => ({ ...c }));
      let d = round2(dxMm);
      const cA = tbl.columns[colIdx], cB = tbl.columns[colIdx + 1];
      const minW = 4;
      const movableDelta = Math.max(-(cA.width_mm - minW), Math.min(cB.width_mm - minW, d));
      cA.width_mm = round2(cA.width_mm + movableDelta);
      cB.width_mm = round2(cB.width_mm - movableDelta);
      scheduleLayout(true);
      renderInspector();
    };
    const onUp = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      dragCleanup = null;
      markDirty(true);
    };
    dragCleanup = onUp;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
  }

  // ---------------- Keyboard shortcuts ----------------
  function isTypingInInput() {
    const ae = document.activeElement;
    if (!ae) return false;
    const tag = (ae.tagName || '').toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || ae.isContentEditable;
  }

  function onKeyDown(ev) {
    if (disposed || !rootEl || !rootEl.isConnected) return;
    // Only handle shortcuts when designer view is active/visible
    if (rootEl.closest('.view') && rootEl.closest('.view').hidden) return;
    // A modal (or another view's dialog) owns the keyboard while it is open.
    if (document.querySelector('.dpr-modal-backdrop')) return;
    const activeEl = document.activeElement;
    if (activeEl && activeEl.closest && activeEl.closest('.dpr-modal-backdrop')) return;

    if (isTypingInInput()) {
      // Never hijack typing in input fields; only Ctrl+S allowed globally for save convenience
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') { ev.preventDefault(); controller.save().catch(() => {}); }
      return;
    }

    const ctrl = ev.ctrlKey || ev.metaKey;
    if (ctrl && ev.key.toLowerCase() === 'z' && !ev.shiftKey) { ev.preventDefault(); undo(); return; }
    if (ctrl && (ev.key.toLowerCase() === 'y' || (ev.key.toLowerCase() === 'z' && ev.shiftKey))) { ev.preventDefault(); redo(); return; }
    if (ctrl && ev.key.toLowerCase() === 's') { ev.preventDefault(); controller.save().catch(() => {}); return; }
    const hasTextSelection = (() => {
      try {
        const sel = window.getSelection && window.getSelection();
        return !!(sel && !sel.isCollapsed && String(sel).trim());
      } catch (_) { return false; }
    })();
    if (ctrl && ev.key.toLowerCase() === 'c') {
      if (hasTextSelection) return; // let the browser copy highlighted text
      const list = selectedElements().map((e) => deepClone(e));
      if (list.length) { state.clipboard = list; notify('已复制 ' + list.length + ' 个组件'); ev.preventDefault(); }
      return;
    }
    if (ctrl && ev.key.toLowerCase() === 'v') {
      if (hasTextSelection) return;
      if (state.clipboard.length) {
        ev.preventDefault();
        snapshotForUndo();
        const ids = [];
        for (const raw of state.clipboard) {
          const copy = deepClone(raw);
          copy.id = uniqueId(raw.id);
          copy.x_mm = round2((copy.x_mm || 0) + 4);
          copy.y_mm = round2((copy.y_mm || 0) + 4);
          template.elements.push(copy);
          ids.push(copy.id);
        }
        state.selected = new Set(ids);
        markDirty(true);
      }
      return;
    }
    if (ev.key === 'Delete' || ev.key === 'Backspace') {
      if (state.selected.size) { ev.preventDefault(); deleteSelected(); }
      return;
    }
    if (ev.key === 'Escape') { state.selected.clear(); scheduleLayout(true); return; }

    if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(ev.key) && state.selected.size) {
      ev.preventDefault();
      snapshotForUndo();
      const step = ev.shiftKey ? 5 : (state.gridMm || 5) * 0.2;
      for (const e of selectedElements()) {
        if (e.locked) continue;
        if (ev.key === 'ArrowLeft') e.x_mm = round2(Math.max(0, e.x_mm - step));
        if (ev.key === 'ArrowRight') e.x_mm = round2(e.x_mm + step);
        if (ev.key === 'ArrowUp') e.y_mm = round2(Math.max(0, e.y_mm - step));
        if (ev.key === 'ArrowDown') e.y_mm = round2(e.y_mm + step);
      }
      markDirty(true);
      renderCanvasAndInspector();
    }
  }

  function uniqueId(base) {
    const clean = String(base || 'el').replace(/[^A-Za-z0-9_-]/g, '') || 'el';
    let id = (clean.slice(0, 20) + '-' + Math.random().toString(36).slice(2, 6));
    if (!/^[A-Za-z]/.test(id)) id = 'e' + id;
    return id.slice(0, 64);
  }

  function selectedElements() {
    return template.elements.filter((e) => state.selected.has(e.id));
  }

  function deleteSelected() {
    const unlocked = selectedElements().filter((e) => !e.locked).map((e) => e.id);
    if (!unlocked.length) { notify('选中的组件已锁定，请先解锁', true); return; }
    snapshotForUndo();
    template.elements = template.elements.filter((e) => !unlocked.includes(e.id));
    state.selected.clear();
    markDirty(true);
    renderCanvasAndInspector();
  }

  // ---------------- Right property panel (Inspector) ----------------
  let boundInputs = [];

  function renderInspectorValuesOnly() {
    for (const { input, get } of boundInputs) {
      if (document.activeElement !== input) input.value = get();
    }
  }

  function renderInspector() {
    if (!rightPanelBody) return;
    boundInputs = [];
    rightPanelBody.replaceChildren();

    const sel = selectedElements();
    if (sel.length === 0) renderPaperInspector();
    else if (sel.length === 1) renderSingleElementInspector(sel[0]);
    else renderMultiInspector(sel);

    // Bottom common actions
    if (sel.length) {
      const actions = el('div', { class: 'dpr-insp-section' },
        el('div', { class: 'dpr-insp-actions' },
          el('button', { type: 'button', class: 'btn btn-sm', text: '复制', onclick: copySelected }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '粘贴', onclick: pasteBelow }),
          el('button', { type: 'button', class: 'btn btn-sm btn-danger', text: '删除', onclick: deleteSelected }),
        ),
        el('div', { class: 'dpr-insp-actions' },
          el('button', { type: 'button', class: 'btn btn-sm', text: '左对齐', onclick: () => alignSelected('left') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '水平居中', onclick: () => alignSelected('hcenter') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '右对齐', onclick: () => alignSelected('right') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '顶对齐', onclick: () => alignSelected('top') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '垂直居中', onclick: () => alignSelected('vcenter') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '底对齐', onclick: () => alignSelected('bottom') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '横向等距', onclick: () => distributeSelected('h') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '纵向等距', onclick: () => distributeSelected('v') }),
        ),
        el('div', { class: 'dpr-insp-actions' },
          el('button', { type: 'button', class: 'btn btn-sm', text: '置于顶层', onclick: () => reorderLayer('front') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '上移一层', onclick: () => reorderLayer('up') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '下移一层', onclick: () => reorderLayer('down') }),
          el('button', { type: 'button', class: 'btn btn-sm', text: '置于底层', onclick: () => reorderLayer('back') }),
        ),
      );
      rightPanelBody.appendChild(actions);
    }
  }

  function copySelected() {
    state.clipboard = selectedElements().map((e) => deepClone(e));
    notify('已复制 ' + state.clipboard.length + ' 个组件');
  }

  function pasteBelow() {
    if (!state.clipboard.length) { notify('剪贴板为空'); return; }
    snapshotForUndo();
    const ids = [];
    for (const raw of state.clipboard) {
      const copy = deepClone(raw);
      copy.id = uniqueId(raw.id);
      copy.x_mm = round2(Math.max(0, (copy.x_mm || 0) + 5));
      copy.y_mm = round2(Math.max(0, (copy.y_mm || 0) + 5));
      template.elements.push(copy);
      ids.push(copy.id);
    }
    state.selected = new Set(ids);
    markDirty(true);
    renderCanvasAndInspector();
  }

  function alignSelected(mode) {
    const list = selectedElements().filter((e) => !e.locked);
    if (list.length < 2) return;
    snapshotForUndo();
    const left = Math.min(...list.map((e) => e.x_mm));
    const right = Math.max(...list.map((e) => e.x_mm + e.width_mm));
    const top = Math.min(...list.map((e) => e.y_mm));
    const bottom = Math.max(...list.map((e) => e.y_mm + e.height_mm));
    for (const e of list) {
      if (mode === 'left') e.x_mm = left;
      if (mode === 'right') e.x_mm = round2(right - e.width_mm);
      if (mode === 'hcenter') e.x_mm = round2((left + right) / 2 - e.width_mm / 2);
      if (mode === 'top') e.y_mm = top;
      if (mode === 'bottom') e.y_mm = round2(bottom - e.height_mm);
      if (mode === 'vcenter') e.y_mm = round2((top + bottom) / 2 - e.height_mm / 2);
    }
    markDirty(true);
    renderCanvasAndInspector();
  }

  function distributeSelected(axis) {
    const list = selectedElements().filter((e) => !e.locked);
    if (list.length < 3) { notify('等距分布需要至少选中 3 个组件'); return; }
    snapshotForUndo();
    if (axis === 'h') {
      list.sort((a, b) => a.x_mm - b.x_mm);
      const start = list[0].x_mm, end = list[list.length - 1].x_mm + list[list.length - 1].width_mm;
      const totalW = list.reduce((s, e) => s + e.width_mm, 0);
      const gap = (end - start - totalW) / (list.length - 1);
      let x = start;
      for (const e of list) { e.x_mm = round2(x); x += e.width_mm + gap; }
    } else {
      list.sort((a, b) => a.y_mm - b.y_mm);
      const start = list[0].y_mm, end = list[list.length - 1].y_mm + list[list.length - 1].height_mm;
      const totalH = list.reduce((s, e) => s + e.height_mm, 0);
      const gap = (end - start - totalH) / (list.length - 1);
      let y = start;
      for (const e of list) { e.y_mm = round2(y); y += e.height_mm + gap; }
    }
    markDirty(true);
    renderCanvasAndInspector();
  }

  function reorderLayer(where) {
    const selIds = new Set(state.selected);
    snapshotForUndo();
    const arr = template.elements;
    const selected = arr.filter((e) => selIds.has(e.id));
    const rest = arr.filter((e) => !selIds.has(e.id));
    if (where === 'front') template.elements = rest.concat(selected);
    else if (where === 'back') template.elements = selected.concat(rest);
    else if (where === 'up') {
      const next = arr.slice();
      for (let i = next.length - 2; i >= 0; i--) {
        if (selIds.has(next[i].id) && !selIds.has(next[i + 1].id)) { const t = next[i]; next[i] = next[i + 1]; next[i + 1] = t; }
      }
      template.elements = next;
    } else if (where === 'down') {
      const next = arr.slice();
      for (let i = 1; i < next.length; i++) {
        if (selIds.has(next[i].id) && !selIds.has(next[i - 1].id)) { const t = next[i]; next[i] = next[i - 1]; next[i - 1] = t; }
      }
      template.elements = next;
    }
    markDirty(true);
    renderCanvasAndInspector();
  }

  function addRow(label, inputEl, getValue) {
    if (getValue && inputEl) boundInputs.push({ input: inputEl, get: getValue });
    return el('div', { class: 'dpr-insp-row' }, el('label', { text: label }), inputEl);
  }

  function numInput(getFn, setFn, opts = {}) {
    const input = el('input', { type: 'number', step: String(opts.step || 0.5), value: String(round2(getFn() ?? 0)), min: opts.min !== undefined ? String(opts.min) : undefined, max: opts.max !== undefined ? String(opts.max) : undefined, 'data-prop': opts.prop || '' });
    const commit = () => {
      const v = parseFloat(input.value);
      if (!isFinite(v)) { input.value = String(round2(getFn())); return; }
      let nv = opts.min !== undefined ? Math.max(opts.min, v) : v;
      nv = opts.max !== undefined ? Math.min(opts.max, nv) : nv;
      if (nv !== getFn()) {
        snapshotForUndo();
        setFn(round2(nv));
        state.dirty = true;
        updateStatus();
        scheduleLayout(false, true);
      } else {
        input.value = String(round2(getFn() ?? 0));
      }
    };
    input.addEventListener('change', commit);
    boundInputs.push({ input, get: () => String(round2(getFn() ?? 0)) });
    return input;
  }

  function textInput(getFn, setFn, placeholder) {
    const input = el('input', { type: 'text', value: getFn() || '', placeholder: placeholder || '' });
    input.addEventListener('input', () => { setFn(input.value); state.dirty = true; updateStatus(); scheduleLayout(false, true); });
    input.addEventListener('focus', () => snapshotForUndo());
    boundInputs.push({ input, get: () => getFn() || '' });
    return input;
  }

  function selectInput(optionsList, getFn, setFn) {
    const s = el('select');
    for (const [val, label] of optionsList) {
      const o = document.createElement('option');
      o.value = String(val); o.textContent = label;
      s.appendChild(o);
    }
    s.value = String(getFn());
    s.addEventListener('change', () => { snapshotForUndo(); setFn(s.value); state.dirty = true; updateStatus(); scheduleLayout(false, true); });
    boundInputs.push({ input: s, get: () => String(getFn()) });
    return s;
  }

  function checkRow(label, getFn, setFn) {
    const cb = el('input', { type: 'checkbox', checked: !!getFn(), onchange: (e) => { snapshotForUndo(); setFn(e.target.checked); markDirty(true); } });
    return el('label', { class: 'dpr-check dpr-check-block' }, cb, document.createTextNode(label));
  }

  function renderMultiInspector(sel) {
    const box = el('div', { class: 'dpr-insp-section' }, el('div', { class: 'dpr-insp-title', text: '已选中 ' + sel.length + ' 个组件（下方可批量对齐/分布）' }));
    const allFont = sel.every((e) => (e.font_pt || 10) === (sel[0].font_pt || 10));
    if (sel.some((e) => ['text', 'field', 'table', 'sign'].includes(e.type))) {
      box.appendChild(addRow('统一字号 pt', numInput(() => sel[0].font_pt || template.paper.font_pt || 10, (v) => sel.forEach((e) => { e.font_pt = v; }), { min: 5, max: 72, step: 1 })));
      box.appendChild(addRow('统一颜色', textInput(() => sel[0].color || '#24211E', (v) => sel.forEach((e) => { e.color = v; }))));
    }
    rightPanelBody.appendChild(box);
  }

  function renderSingleElementInspector(e) {
    const sec = el('div', { class: 'dpr-insp-section' }, el('div', { class: 'dpr-insp-title', text: typeTitle(e) + '（' + e.id + '）' }));
    const group = (title) => el('div', { class: 'dpr-insp-group' }, el('div', { class: 'dpr-insp-subtitle', text: title }));
    const pos = group('位置与尺寸');
    const content = group('内容');
    const style = group('样式');

    // ---------------- 位置与尺寸 ----------------
    pos.appendChild(addRow('所在区域', selectInput([['header', '页眉（每页重复）'], ['detail', '明细区'], ['footer', '页脚（每页/末页）']], () => e.band, (v) => {
      e.band = e.type === 'table' ? 'detail' : v;
    })));
    if (e.type === 'table') {
      // band select fixed
      pos.lastChild.querySelector('select').disabled = true;
    }

    const posGrid = el('div', { class: 'dpr-insp-grid-4', style: { marginTop: '6px' } });
    posGrid.append(
      el('div', {}, el('label', { class: 'dpr-sub', text: 'X mm' }), numInput(() => e.x_mm, (v) => { e.x_mm = v; }, { min: 0, step: 1, prop: 'x_mm' })),
      el('div', {}, el('label', { class: 'dpr-sub', text: 'Y mm' }), numInput(() => e.y_mm, (v) => { e.y_mm = v; }, { min: -50, step: 1, prop: 'y_mm' })),
      el('div', {}, el('label', { class: 'dpr-sub', text: '宽 mm' }), numInput(() => e.width_mm, (v) => {
        e.width_mm = v;
        if (e.type === 'table' && e.columns) {
          const sum = e.columns.reduce((s, c) => s + c.width_mm, 0);
          e.columns.forEach((c) => { c.width_mm = round2(c.width_mm * v / sum); });
        }
      }, { min: 1, step: 1 })),
      el('div', {}, el('label', { class: 'dpr-sub', text: '高 mm' }), numInput(() => e.height_mm, (v) => { e.height_mm = v; }, { min: e.type === 'line' ? 0.2 : 2, step: 0.5, prop: 'height_mm' })),
    );
    pos.appendChild(posGrid);

    pos.appendChild(el('div', { class: 'dpr-insp-actions' },
      el('button', { type: 'button', class: 'btn btn-sm' + (e.locked ? ' btn-accent-soft' : ''), text: e.locked ? '已锁定（点击解锁）' : '锁定位置 / 防误拖', onclick: () => { e.locked = !e.locked; markDirty(true); renderCanvasAndInspector(); } }),
    ));

    // Display page range
    if (e.band !== 'detail' || e.flow_mode === 'follow') {
      pos.appendChild(addRow('显示页范围', selectInput([['all', '每一页'], ['first', '仅首页'], ['last', '仅末页'], ['not_first', '非首页'], ['not_last', '非末页']], () => e.pages || 'all', (v) => { e.pages = v; })));
    }

    // ---------------- 内容 ----------------
    if (e.type === 'text' || e.type === 'field') {
      if (e.type === 'text') content.appendChild(addRow('文字内容', textInput(() => e.text, (v) => { e.text = v; })));
      else {
        const meta = getFieldsMeta();
        const opts = [['', '— 选择字段 —']];
        for (const f of Object.values(meta.fields || {})) {
          opts.push([f.key, f.label + ' (' + f.key + ')']);
        }
        if (e.bind && !opts.some((o) => o[0] === e.bind)) opts.push([e.bind, e.bind]);
        content.appendChild(addRow('绑定字段', selectInput(opts, () => e.bind || '', (v) => { e.bind = v; })));
        content.appendChild(addRow('前缀文字', textInput(() => e.prefix, (v) => { e.prefix = v; })));
        content.appendChild(addRow('后缀文字', textInput(() => e.suffix, (v) => { e.suffix = v; })));
        content.appendChild(addRow('空值占位文字', textInput(() => e.empty_text, (v) => { e.empty_text = v; }, '为空时显示的文字')));
        if (['partner_phone', 'partner_address', 'partner_contact'].includes(e.bind)) {
          content.appendChild(checkRow('明确启用客户敏感信息（电话/地址，默认关闭）', () => e.allow_sensitive, (v) => { e.allow_sensitive = v; }));
        }
      }
      content.appendChild(addRow('日期格式', textInput(() => e.format || '', (v) => { e.format = v; }, '留空默认，如 YYYY-MM-DD')));
    }

    if (e.type === 'table') {
      content.appendChild(el('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '8px' } },
        el('strong', { text: '明细列（' + e.columns.length + ' 列）' }),
        el('button', { type: 'button', class: 'btn btn-sm', text: '+ 添加列', onclick: () => addLineColumn('name', '新列') }),
      ));
      e.columns.forEach((c, idx) => {
        const item = el('div', { class: 'dpr-col-item' });
        const meta = getFieldsMeta();
        const opts = Object.values(meta.line_fields || {}).map((f) => [f.key, f.label]);
        item.append(
          el('div', { style: { display: 'flex', gap: '4px', alignItems: 'center' } },
            el('span', { class: 'dpr-sub', text: String(idx + 1) }),
            selectInput(opts, () => c.bind, (v) => { c.bind = v; if (!c.label || c.label === '新列') { const f = meta.line_fields[v]; c.label = f ? f.label : v; } markDirty(true); }),
            el('button', { type: 'button', class: 'btn btn-sm btn-danger', text: '×', title: '删除此列', onclick: () => {
              if (e.columns.length <= 1) { notify('明细表至少保留一列', true); return; }
              snapshotForUndo(); e.columns.splice(idx, 1); markDirty(true); renderCanvasAndInspector();
            } }),
          ),
          el('div', { style: { display: 'grid', gridTemplateColumns: '1fr 64px 62px', gap: '4px', marginTop: '4px' } },
            textInput(() => c.label || '', (v) => { c.label = v; }),
            numInput(() => c.width_mm, (v) => {
              const nv = Math.max(2, Math.min(e.width_mm - 2 * (e.columns.length - 1), v));
              c.width_mm = round2(nv);
              if (e.columns.length > 1) {
                const others = e.columns.filter((_, oi) => oi !== idx);
                const remain = Math.max(2 * others.length, round2(e.width_mm - nv));
                const oSum = others.reduce((s, o) => s + Number(o.width_mm || 2), 0) || 1;
                let accO = 0;
                others.forEach((o, oi2) => {
                  if (oi2 < others.length - 1) { o.width_mm = Math.max(2, round2(o.width_mm * remain / oSum)); accO = round2(accO + o.width_mm); }
                  else { o.width_mm = Math.max(2, round2(remain - accO)); }
                });
              }
            }, { min: 2, step: 1 }),
            selectInput([['left', '左'], ['center', '中'], ['right', '右']], () => c.align || 'left', (v) => { c.align = v; }),
          ),
          el('div', { style: { display: 'flex', justifyContent: 'space-between', marginTop: '3px' } },
            el('button', { type: 'button', class: 'btn btn-sm', text: '← 前移', disabled: idx === 0, onclick: () => { snapshotForUndo(); const t = e.columns[idx - 1]; e.columns[idx - 1] = e.columns[idx]; e.columns[idx] = t; markDirty(true); renderCanvasAndInspector(); } }),
            el('button', { type: 'button', class: 'btn btn-sm', text: '后移 →', disabled: idx === e.columns.length - 1, onclick: () => { snapshotForUndo(); const t = e.columns[idx + 1]; e.columns[idx + 1] = e.columns[idx]; e.columns[idx] = t; markDirty(true); renderCanvasAndInspector(); } }),
            el('button', { type: 'button', class: 'btn btn-sm', text: '剩余列宽', title: '让最后一列自动填满剩余表宽', onclick: () => {
              snapshotForUndo();
              const others = e.columns.slice(0, -1).reduce((s, x) => s + x.width_mm, 0);
              const last = e.columns[e.columns.length - 1];
              last.width_mm = Math.max(4, round2(e.width_mm - others));
              markDirty(true); renderCanvasAndInspector();
            } }),
          ),
        );
        content.appendChild(item);
      });
      content.appendChild(el('button', { type: 'button', class: 'btn btn-sm', text: '一键分配剩余列宽到最后一列', onclick: () => {
        snapshotForUndo();
        const others = e.columns.slice(0, -1).reduce((s, x) => s + Number(x.width_mm || 0), 0);
        const last = e.columns[e.columns.length - 1];
        last.width_mm = Math.max(4, round2(e.width_mm - others));
        markDirty(true); renderCanvasAndInspector();
      } }));
    }

    if (e.type === 'sign') {
      content.appendChild(addRow('签字项（逗号分隔）', textInput(() => (e.labels || []).join('，'), (v) => { e.labels = v.split(/[,，]/).map((s) => s.trim()).filter(Boolean).slice(0, 8); })));
    }

    if (e.type === 'image') {
      const fileInp = el('input', { type: 'file', accept: 'image/png,image/jpeg' });
      fileInp.addEventListener('change', () => {
        const f = fileInp.files && fileInp.files[0];
        if (!f) return;
        if (f.size > 350 * 1024) { notify('图片过大（' + Math.round(f.size / 1024) + ' KiB）。为避免超过 1 MiB 请求限制，请选择小于 350 KiB 的 PNG/JPG。', true); fileInp.value = ''; return; }
        const reader = new FileReader();
        reader.onload = () => {
          snapshotForUndo();
          e.src = String(reader.result || '');
          markDirty(true);
          renderCanvasAndInspector();
        };
        reader.readAsDataURL(f);
      });
      content.appendChild(addRow('上传本地 PNG/JPG', fileInp));
      content.appendChild(checkRow('保持图片比例', () => e.keep_aspect !== false, (v) => { e.keep_aspect = v; }));
      content.appendChild(el('button', { type: 'button', class: 'btn btn-sm btn-danger', text: '清除图片', onclick: () => { snapshotForUndo(); e.src = ''; markDirty(true); renderCanvasAndInspector(); } }));
    }

    if (e.type === 'barcode' || e.type === 'qrcode') {
      const bOpts = [['id', '单据号 id'], ['sku', 'SKU（首行）'], ['partner_id', '客户/供应商编码']];
      if (e.bind === 'line.sku') bOpts.push(['line.sku', '明细行 SKU']);
      content.appendChild(addRow('编码绑定', selectInput(bOpts, () => e.bind || 'id', (v) => { e.bind = v; })));
      if (e.type === 'barcode') {
        content.appendChild(checkRow('显示人眼可读值', () => e.show_text !== false, (v) => { e.show_text = v; }));
        content.appendChild(el('div', { class: 'dpr-sub', text: '说明：Code 128 支持英文/数字/半角符号并保留静区；含中文请改用二维码。' }));
      }
    }

    if (e.band === 'detail' && e.type !== 'table') {
      content.appendChild(addRow('明细区定位方式', selectInput([['fixed', '固定在明细区顶部（按 Y 坐标）'], ['follow', '跟随明细（排在表格下方，绝不压页脚）']], () => e.flow_mode || 'fixed', (v) => { e.flow_mode = v; })));
    }

    // ---------------- 样式 ----------------
    if (e.type === 'text' || e.type === 'field') {
      style.appendChild(addRow('字号 pt', numInput(() => e.font_pt || template.paper.font_pt || 10, (v) => { e.font_pt = v; }, { min: 5, max: 72, step: 1 })));
      style.appendChild(addRow('对齐', selectInput([['left', '左对齐'], ['center', '居中'], ['right', '右对齐']], () => e.align || 'left', (v) => { e.align = v; })));
      style.appendChild(addRow('字重', selectInput([['normal', '常规'], ['bold', '加粗']], () => e.font_weight || (e.bold ? 'bold' : 'normal'), (v) => { e.font_weight = v; })));
      style.appendChild(addRow('文字颜色', textInput(() => e.color || '#24211E', (v) => { e.color = v; })));
      style.appendChild(addRow('背景色（可空）', textInput(() => e.background || '', (v) => { e.background = v; })));
      style.appendChild(addRow('内边距 mm', numInput(() => e.padding_mm || 0.5, (v) => { e.padding_mm = v; }, { min: 0, max: 20, step: 0.2 })));
      style.appendChild(checkRow('自动换行', () => e.wrap !== false, (v) => { e.wrap = v; }));
      style.appendChild(checkRow('是否打印此组件（关闭则仅设计器可见）', () => e.printable !== false, (v) => { e.printable = v; }));
    }

    if (e.type === 'table') {
      style.appendChild(addRow('行高 mm（自动换行会增高）', numInput(() => e.row_height_mm || 8, (v) => { e.row_height_mm = v; }, { min: 3, max: 60, step: 0.5 })));
      style.appendChild(addRow('明细字号 pt', numInput(() => e.font_pt || template.paper.font_pt || 10, (v) => { e.font_pt = v; }, { min: 5, max: 30, step: 1 })));
      style.appendChild(checkRow('每页重复显示表头', () => e.show_header !== false, (v) => { e.show_header = v; }));
      style.appendChild(checkRow('每页小计（不含补空行）', () => !!e.page_subtotal, (v) => { e.page_subtotal = v; }));
      style.appendChild(checkRow('末页总计（只出现一次）', () => !!e.grand_total, (v) => { e.grand_total = v; }));
      style.appendChild(checkRow('小票双行紧凑排版', () => !!e.receipt_mode, (v) => { e.receipt_mode = v; }));
      style.appendChild(addRow('边框粗细 mm', numInput(() => e.border_width_mm || 0.2, (v) => { e.border_width_mm = v; }, { min: 0, max: 2, step: 0.1 })));
    }

    if (e.type === 'line' || e.type === 'rect') {
      style.appendChild(addRow('线型', selectInput([['solid', '实线'], ['dashed', '虚线'], ['dotted', '点线']], () => e.border_style || 'solid', (v) => { e.border_style = v; })));
      style.appendChild(addRow('线宽 mm', numInput(() => e.border_width_mm || 0.3, (v) => { e.border_width_mm = v; }, { min: 0.1, max: 5, step: 0.1 })));
      style.appendChild(addRow('颜色', textInput(() => e.border_color || '#333333', (v) => { e.border_color = v; })));
      if (e.type === 'rect') {
        style.appendChild(addRow('圆角 mm', numInput(() => e.radius_mm || 0, (v) => { e.radius_mm = v; }, { min: 0, max: 30, step: 0.5 })));
        style.appendChild(addRow('填充色', textInput(() => e.background || '', (v) => { e.background = v; }, '留空为透明')));
      } else {
        style.appendChild(addRow('方向', selectInput([['horizontal', '水平线'], ['vertical', '垂直线']], () => e.orientation || 'horizontal', (v) => { e.orientation = v; })));
      }
    }

    [pos, content, style].forEach((g) => { if (g.childElementCount > 1) sec.appendChild(g); });
    rightPanelBody.appendChild(sec);
  }
  function typeTitle(e) {
    const map = { text: '静态文字', field: '动态字段', table: '明细表格', sign: '签字栏', line: '线条', rect: '矩形', image: '图片', barcode: '条形码', qrcode: '二维码' };
    return map[e.type] || e.type;
  }

  // ---------------- Paper Inspector ----------------
  function renderPaperInspector() {
    const p = template.paper;
    const sec = el('div', { class: 'dpr-insp-section' }, el('div', { class: 'dpr-insp-title', text: '纸张与版面属性（未选中组件）' }));

    const paperTypeSel = selectInput([
      ['A4', 'A4 (210×297 mm)'], ['A5', 'A5 (148×210 mm)'], ['CONT-241x140', '连续纸 241×140 mm'],
      ['CONT-220x140', '二等分连续纸 220×140 mm（针式）'],
      ['RECEIPT-80', '热敏小票 80 mm'], ['RECEIPT-58', '热敏小票 58 mm'], ['CUSTOM', '自定义宽高'],
    ], () => {
      const presets = { A4: [210, 297], A5: [148, 210], 'CONT-241x140': [241, 140], 'CONT-220x140': [220, 140], 'RECEIPT-80': [80, 200], 'RECEIPT-58': [58, 180] };
      if (p.paper_type && presets[p.paper_type] && Math.abs(p.width_mm - presets[p.paper_type][0]) < 2) return p.paper_type;
      return 'CUSTOM';
    }, (v) => {
      snapshotForUndo();
      const presets = { A4: [210, 297, [10, 10, 10, 10]], A5: [148, 210, [8, 10, 8, 10]], 'CONT-241x140': [241, 140, [6, 10, 6, 10]], 'CONT-220x140': [220, 140, [6, 4, 6, 4]], 'RECEIPT-80': [80, 200, [3, 4, 3, 4]], 'RECEIPT-58': [58, 180, [3, 3, 3, 3]] };
      if (presets[v]) {
        p.paper_type = v;
        p.width_mm = presets[v][0]; p.height_mm = presets[v][1]; p.margin_mm = presets[v][2].slice();
      } else { p.paper_type = ''; }
      markDirty(true);
      renderCanvasAndInspector();
    });
    sec.appendChild(addRow('选择纸型', paperTypeSel));

    const orientSel = selectInput([['portrait', '纵向 Portrait'], ['landscape', '横向 Landscape']], () => p.orientation || 'portrait', (v) => {
      if ((p.orientation || 'portrait') !== v && v) {
        const oldW = p.width_mm;
        // swap only if currently matching orientation
        if ((v === 'landscape' && p.width_mm < p.height_mm) || (v === 'portrait' && p.width_mm > p.height_mm)) {
          const tmp = p.width_mm; p.width_mm = p.height_mm; p.height_mm = tmp;
        }
      }
      p.orientation = v;
      markDirty(true);
      renderCanvasAndInspector();
    });
    sec.appendChild(addRow('纸张方向', orientSel));

    const dimGrid = el('div', { class: 'dpr-insp-grid' });
    dimGrid.append(
      el('div', {}, el('label', { class: 'dpr-sub', text: '宽 mm' }), numInput(() => p.width_mm, (v) => { p.width_mm = v; p.paper_type = ''; }, { min: 20, max: 1000, step: 1 })),
      el('div', {}, el('label', { class: 'dpr-sub', text: '高 mm' }), numInput(() => p.height_mm, (v) => { p.height_mm = v; p.paper_type = ''; }, { min: 20, max: 2000, step: 1 })),
    );
    sec.appendChild(dimGrid);

    sec.appendChild(el('div', { class: 'dpr-insp-title', text: '四边距（上 / 右 / 下 / 左）mm', style: { marginTop: '8px' } }));
    const m = p.margin_mm || [10, 10, 10, 10];
    const mGrid = el('div', { class: 'dpr-insp-grid-4' });
    ['上', '右', '下', '左'].forEach((lb, i) => {
      mGrid.appendChild(el('div', {}, el('label', { class: 'dpr-sub', text: lb }), numInput(() => (p.margin_mm || m)[i], (v) => {
        if (!p.margin_mm) p.margin_mm = m.slice();
        p.margin_mm[i] = v;
      }, { min: 0, max: 150, step: 1 })));
    });
    sec.appendChild(mGrid);

    sec.appendChild(addRow('页眉高 mm', numInput(() => p.header_mm || 0, (v) => { p.header_mm = v; }, { min: 0, max: 200, step: 1 })));
    sec.appendChild(addRow('页脚高 mm', numInput(() => p.footer_mm || 0, (v) => { p.footer_mm = v; }, { min: 0, max: 200, step: 1 })));
    sec.appendChild(addRow('默认字号 pt', numInput(() => p.font_pt || 10, (v) => { p.font_pt = v; }, { min: 5, max: 72, step: 1 })));
    sec.appendChild(addRow('行距倍数', numInput(() => p.line_height || 1.35, (v) => { p.line_height = v; }, { min: 1, max: 3, step: 0.05 })));
    sec.appendChild(addRow('默认字体', textInput(() => p.font_family || '"Microsoft YaHei", sans-serif', (v) => { p.font_family = v; })));
    sec.appendChild(checkRow('固定明细行数（连续纸/补空行，关闭为自动分页）', () => !!(p.fixed_rows), (v) => { p.fixed_rows = v ? 10 : null; }));
    if (p.fixed_rows) {
      sec.appendChild(addRow('固定行数', numInput(() => p.fixed_rows || 10, (v) => { p.fixed_rows = Math.max(1, Math.round(v)); }, { min: 1, max: 100, step: 1 })));
    }
    sec.appendChild(checkRow('首末页差异（预留开关，配合组件页范围使用）', () => !!p.first_page_diff, (v) => { p.first_page_diff = v; }));
    sec.appendChild(addRow('默认联次', textInput(() => p.copy_label || '', (v) => { p.copy_label = v; }, '例如 客户联')));
    sec.appendChild(el('div', { class: 'dpr-sub', text: '当前适配单据类型：' + kindLabel(template.kind) }));

    rightPanelBody.appendChild(sec);
  }

  // ---------------- Modals (version history / save as / columns / pick doc) ----------------
  function openModal(title, bodyNode, footerButtons) {
    const prevFocus = document.activeElement;
    const titleId = 'dpr-ds-modal-title-' + Math.random().toString(36).slice(2, 8);
    const backdrop = el('div', { class: 'dpr dpr-modal-backdrop' });
    let closed = false;
    const close = () => {
      if (closed) return;
      closed = true;
      document.removeEventListener('keydown', onModalKey, true);
      backdrop.remove();
      if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === 'function') {
        try { prevFocus.focus(); } catch (_) { /* ignore */ }
      }
    };
    const modal = el('div', { class: 'dpr-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId },
      el('div', { class: 'dpr-modal-head' },
        el('span', { id: titleId, text: title }),
        el('button', { type: 'button', class: 'btn btn-sm', text: '×', 'aria-label': '关闭', onclick: close })),
      el('div', { class: 'dpr-modal-body' }, bodyNode),
      footerButtons && footerButtons.length ? el('div', { class: 'dpr-modal-foot' }, footerButtons.map((b) => el('button', { type: 'button', class: 'btn ' + (b.primary ? 'btn-primary' : ''), text: b.label, onclick: () => b.onClick(close) }))) : null,
    );
    const focusables = () => Array.from(modal.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]')).filter((n) => n.offsetParent !== null);
    function onModalKey(ev) {
      if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); return; }
      if (ev.key === 'Tab') {
        const list = focusables();
        if (!list.length) return;
        const first = list[0], last = list[list.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
        else if (!modal.contains(document.activeElement)) { ev.preventDefault(); first.focus(); }
      }
    }
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) close(); });
    backdrop.appendChild(modal);
    document.body.appendChild(backdrop);
    document.addEventListener('keydown', onModalKey, true);
    const firstField = modal.querySelector('.dpr-modal-body input, .dpr-modal-body select, .dpr-modal-body textarea') || focusables()[0];
    if (firstField) { try { firstField.focus(); } catch (_) { /* ignore */ } }
    return close;
  }

  function openSaveAsModal() {
    const inp = el('input', { type: 'text', value: (template.name || '未命名模板').replace(/（副本）$/, '') + '（副本）' });
    openModal('另存为模板副本', el('div', { class: 'dpr-field' }, el('label', { text: '新模板名称' }), inp), [
      { label: '取消', onClick: (close) => close() },
      { label: '保存副本', primary: true, onClick: async (close) => {
        template.name = inp.value.trim() || template.name;
        if (toolbarNameInput) toolbarNameInput.value = template.name;
        await controller.save({ asCopy: true });
        close();
      } },
    ]);
  }

  function openVersionsModal() {
    if (!state.meta || !state.meta.id || state.meta.is_builtin) {
      openModal('版本历史', el('div', { class: 'dpr-sub', text: '内置模板只读不存历史版本，请「另存为」副本后再查看版本历史。' }), [{ label: '知道了', onClick: (c) => c() }]);
      return;
    }
    const box = el('div', {}, el('div', { class: 'dpr-sub', text: '正在加载版本历史…' }));
    const close = openModal('版本历史 — ' + (template.name || ''), box, [
      { label: '恢复选中历史版为新版本', primary: true, onClick: async (c) => {
        const radio = box.querySelector('input[name="hist-rev"]:checked');
        if (!radio) { notify('请先选择要恢复的版本'); return; }
        try {
          const res = await host.action('restore_print_template', { id: state.meta.id, target_revision: Number(radio.value), request_id: host.uuid() });
          await controller.loadTemplate(res.data.item || res.data, { force: true });
          notify('已基于所选历史版本创建新版本');
          c();
        } catch (err) { notify('恢复失败：' + err.message, true); }
      } },
      { label: '关闭', onClick: (c) => c() },
    ]);
    host.action('get_print_template', { id: state.meta.id }).then((res) => {
      box.replaceChildren();
      (res.data.versions || []).forEach((v) => {
        box.appendChild(el('label', { class: 'dpr-check', style: { display: 'flex', padding: '6px 0', borderBottom: '1px solid #EEE' } },
          el('input', { type: 'radio', name: 'hist-rev', value: String(v.revision) }),
          document.createTextNode(' r' + v.revision + '  ' + String(v.created_at || '').slice(0, 19).replace('T', ' ') + '  ' + (v.note || '')),
        ));
      });
    }).catch((err) => { box.textContent = '加载失败：' + err.message; });
  }

  function editColumnsModal(tbl) {
    state.selected = new Set([tbl.id]);
    renderCanvasAndInspector();
    notify('已选中明细表，可在右侧「内容」里增删列、调整列宽和顺序');
  }

  function openPickRealDocModal() {
    const docs = (host.getState && host.getState().documents) || [];
    const matched = docs.filter((d) => d.kind === template.kind);
    const box = el('div');
    if (!matched.length) box.appendChild(el('div', { class: 'dpr-empty', text: '当前账本暂无「' + kindLabel(template.kind) + '」类型的单据，可先使用示例数据预览。' }));
    matched.slice(0, 30).forEach((d) => {
      const row = el('div', { class: 'dpr-doc-row', style: { cursor: 'pointer' }, tabindex: '0', role: 'button', 'aria-label': '用单据 ' + d.id + ' 试排', onclick: async () => {
        try {
          const res = await host.action('get_print_payload', { id: d.id });
          state.docPayload = res.data;
          state.previewMode = 'actual';
          renderPreviewDataControls();
          scheduleLayout(true);
          close();
        } catch (err) { notify('读取单据失败：' + err.message, true); }
      } },
        el('div', { class: 'dpr-doc-row-main' }, el('strong', { text: d.id }), el('div', { class: 'dpr-sub', text: (d.partner || '') + ' · ' + String(d.created_at || '').slice(0, 16) })),
        el('span', { text: host.formatMoney ? host.formatMoney(d.total_cents) : String(d.total_cents) }),
      );
      row.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); row.click(); }
      });
      box.appendChild(row);
    });
    const close = openModal('选择当前账本的「' + kindLabel(template.kind) + '」单据试排', box, [{ label: '取消', onClick: (c) => c() }]);
  }

  return controller;
}

export function lineFieldAllowed(kind, bind) {
  const f = (getFieldsMeta().line_fields || {})[bind];
  if (!f || !f.kinds) return true;
  return f.kinds.includes(kind);
}
