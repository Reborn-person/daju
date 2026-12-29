/* 大橘进销存 — 01 模块共用工具（纯原生 DOM，所有动态文本通过 textContent 防 XSS） */

export const MAX_QTY = 1_000_000_000;
export const MAX_CENTS = 1_000_000_000;
export const MAX_SAFE_PRODUCT_FETCH = 12000;

export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') node.className = String(v);
      else if (k === 'text') node.textContent = String(v);
      else if (k === 'htmlFor') node.htmlFor = String(v);
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'value') node.value = String(v);
      else if (k === 'checked') node.checked = Boolean(v);
      else if (k in node && k !== 'list' && k !== 'form' && typeof v !== 'object') {
        if (typeof v === 'boolean' && !['disabled', 'checked', 'selected', 'hidden', 'readOnly', 'required', 'multiple'].includes(k)) continue;
        try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); }
      } else {
        node.setAttribute(k, String(v));
      }
    }
  }
  appendChildren(node, children);
  return node;
}

export function appendChildren(node, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || typeof c === 'boolean' || c === '') continue;
    node.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function clear(node) {
  if (node) node.replaceChildren();
  return node;
}

const ICON_SHAPES = {
  search: 'M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16Zm10 2-4.35-4.35',
  plus: 'M12 5v14M5 12h14',
  x: 'M18 6 6 18M6 6l12 12',
  refresh: 'M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6',
  edit: 'M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z',
  copy: 'M9 9h11v11H9zM5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1',
  history: 'M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5M12 7v5l3 2',
  check: 'M20 6 9 17l-5-5',
  alert: 'M12 9v4M12 17h.01M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z',
  chevronLeft: 'm15 18-6-6 6-6',
  chevronRight: 'm9 18 6-6-6-6',
  chevronDown: 'm6 9 6 6 6-6',
  external: 'M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14 21 3',
  users: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75',
  box: 'M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z M3.3 7 12 12l8.7-5M12 22V12',
  tag: 'M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42zM7.5 7.5h.01',
  calc: 'M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm3 4h10M7 11h2m4 0h2m4 0h.01M7 15h2m4 0h2m4 0h.01',
  eye: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Zm10 3a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z',
  layers: 'm12 2 10 5-10 5L2 7l10-5Zm10 10-10 5L2 12m20 5-10 5L2 17',
};

export function icon(name, cls = 'trd-icon') {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', cls);
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', ICON_SHAPES[name] || ICON_SHAPES.box);
  svg.appendChild(path);
  return svg;
}

export function debounce(fn, ms = 250) {
  let t = null;
  const wrapped = (...args) => {
    clearTimeout(t);
    t = setTimeout(() => { t = null; fn(...args); }, ms);
  };
  wrapped.cancel = () => { clearTimeout(t); t = null; };
  return wrapped;
}

export function todayStr() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
}

export function fmtDateTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const pad = (n) => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
}

export function fmtMoney(host, cents, opts = {}) {
  if (cents == null || cents === '' || !Number.isFinite(Number(cents))) return '—';
  const n = Math.round(Number(cents));
  if (host && typeof host.formatMoney === 'function' && !opts.forcePlain) {
    try {
      const s = host.formatMoney(n);
      if (opts.sign && n < 0) return String(s).startsWith('-') ? s : '-' + String(s).replace(/^¥?/, '¥');
      return s;
    } catch (_) { /* fallback */ }
  }
  const sign = n < 0 ? '-' : '';
  const abs = Math.abs(n);
  return sign + '¥' + Math.floor(abs / 100).toLocaleString('zh-CN') + '.' + String(abs % 100).padStart(2, '0');
}

export function parseYuanToCents(raw, label = '金额') {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) throw fieldError(label + '不能为空');
  if (!/^\d+(\.\d{1,2})?$/.test(s)) throw fieldError(label + '最多两位小数（例如 12.50）');
  const [ip, dp = ''] = s.split('.');
  const cents = Number(ip) * 100 + Number((dp + '00').slice(0, 2));
  if (!Number.isSafeInteger(cents) || cents < 0 || cents > MAX_CENTS) throw fieldError(label + '超出允许范围');
  return cents;
}

export function centsToYuanInput(cents) {
  if (cents == null || cents === '') return '';
  const n = Number(cents);
  if (!Number.isFinite(n)) return '';
  const s = (n / 100).toFixed(2);
  return s.indexOf('.') >= 0 ? s.replace(/0+$/, '').replace(/\.$/, '') : s;
}

export function fieldError(msg, field) {
  const e = new Error(msg);
  e.field = field || null;
  return e;
}

export function strictPosInt(raw, label, max = MAX_QTY) {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) throw fieldError(label + '不能为空');
  if (!/^\d+$/.test(s)) throw fieldError(label + '必须是正整数（不能包含小数、负数或字母）');
  const n = Number(s);
  if (!Number.isSafeInteger(n) || n <= 0 || n > max) throw fieldError(label + '必须在 1 到 ' + max + ' 之间');
  return n;
}

export function strictIntBps(raw, label = '折扣比例') {
  const s = String(raw == null ? '' : raw).trim();
  if (!s) throw fieldError(label + '不能为空');
  if (!/^\d+$/.test(s)) throw fieldError(label + '必须是 1–10000 的整数（九折为 9000）');
  const n = Number(s);
  if (!Number.isSafeInteger(n) || n < 1 || n > 10000) throw fieldError(label + '必须在 1–10000 之间（九折=9000，10000 表示不打折）');
  return n;
}

export function isValidDateStr(s) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(s || ''))) return false;
  const [y, m, d] = s.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d;
}

export function cleanText(raw, label, maxLen, { required = false } = {}) {
  const s = String(raw == null ? '' : raw).trim();
  if (required && !s) throw fieldError(label + '不能为空', label);
  if (s.length > maxLen) throw fieldError(label + '长度不能超过 ' + maxLen + ' 个字符', label);
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f]/.test(s)) throw fieldError(label + '不能包含控制字符', label);
  return s;
}

// 解包 host.action 返回值：兼容返回完整 {ok,data} 信封或直接返回 data 对象
export function unwrapData(res) {
  if (res == null) return {};
  if (typeof res === 'object' && 'ok' in res && ('data' in res || res.ok === false)) {
    if (res.ok === false) {
      const info = res.error || {};
      const err = new Error(info.message || '业务操作未成功');
      err.code = info.code || 'ACTION_FAILED';
      err.details = info.details;
      throw err;
    }
    return res.data || {};
  }
  return res;
}

export function errMessage(err) {
  const code = err && err.code ? String(err.code) : '';
  const msg = (err && err.message) ? String(err.message) : String(err || '未知错误');
  if (!code) return msg;
  const map = {
    REVISION_CONFLICT: '并发冲突：该记录已被他人修改，请刷新后再编辑（' + code + '）',
    STALE_REVISION: '并发冲突：记录修订号已过期（' + code + '）',
    OPTIMISTIC_LOCK_FAILED: '并发冲突：记录已变更（' + code + '）',
    CONFLICT: '数据冲突（' + code + '）',
    PRICE_CONFLICT: '价格规则冲突：同范围、同门槛且日期重叠的规则不可重复发布',
    PRICE_NOT_FOUND: '未找到可用售价：请配置标准售价或适用规则',
    UNIT_MISMATCH: '单位不匹配：未配置该交易单位',
  };
  if (map[code]) {
    const mapped = map[code];
    return code.includes('CONFLICT') || code.includes('REVISION') ? mapped : (mapped + (msg && msg !== mapped ? '：' + msg : ''));
  }
  if (code === 'NETWORK' || code === 'TIMEOUT') return msg + '（请检查本地服务后重试，表单草稿已保留）';
  return msg + (msg.includes(code) ? '' : ' [' + code + ']');
}

export function isRevisionConflict(err) {
  const c = String((err && err.code) || '').toUpperCase();
  const m = String((err && err.message) || '');
  return c.includes('REVISION') || c.includes('STALE') || c.includes('CONCURRENT') || /修订|已被.*修改|并发/.test(m) && !c.includes('BARCODE') && !c.includes('CODE') && !c.includes('NAME');
}

export function fieldErrorBanner(message, { onRetry = null, onDismiss = null, kind = 'error' } = {}) {
  const cls = kind === 'error' ? 'err' : (kind === 'warn' ? 'warn' : (kind === 'ok' ? 'ok' : 'info'));
  return el('div', { class: 'banner ' + cls, role: kind === 'error' ? 'alert' : 'status' },
    el('span', null, message),
    onRetry ? el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '重试', onClick: onRetry }) : null,
    onDismiss ? el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '知道了', onClick: onDismiss }) : null,
  );
}

// 统一页头：与宿主 app.js 的 pageHead 同结构，页面只保留一个标题
export function pageHead(host, { title, desc = '', actions = [] } = {}) {
  if (host && typeof host.pageHead === 'function') return host.pageHead({ title, desc, actions });
  return el('div', { class: 'page-head' },
    el('div', { class: 'page-title-wrap' },
      el('h1', { class: 'page-title', text: title }),
      desc ? el('p', { class: 'page-desc', text: desc }) : null),
    el('div', { class: 'page-actions' }, actions || []),
  );
}

export function notify(host, message, isError = false) {
  if (host && typeof host.toast === 'function') {
    try { host.toast(message, Boolean(isError)); return; } catch (_) { /* fallback */ }
  }
  // 轻量自带提示（限定在 .trd-overlay-root 内）
  const root = ensureOverlayRoot();
  const box = el('div', {
    class: 'banner ' + (isError ? 'err' : 'ok'),
    style: 'position:fixed;right:22px;bottom:22px;z-index:1600;max-width:420px;box-shadow:0 8px 24px rgba(0,0,0,0.12);',
    role: isError ? 'alert' : 'status',
  }, el('span', { text: message }));
  root.appendChild(box);
  setTimeout(() => box.remove(), isError ? 5200 : 3200);
}

// ---------------- 弹窗管理（Esc / 遮罩 / 焦点恢复 / 脏检查） ----------------
let overlayRoot = null;
const modalStack = [];

function ensureOverlayRoot() {
  if (!overlayRoot || !overlayRoot.isConnected) {
    overlayRoot = el('div', { class: 'trd-overlay-root trd' });
    document.body.appendChild(overlayRoot);
  }
  return overlayRoot;
}

export function closeAllModals() {
  while (modalStack.length) {
    const m = modalStack[modalStack.length - 1];
    if (!m.close()) break;
  }
}

// 放弃全部弹窗（含未保存的）：离开页面时调用，宿主只隐藏视图、不会逐个关闭挂在 body 上的弹窗
export function forceCloseAllModals() {
  while (modalStack.length) modalStack.pop().forceClose();
}

const SIZE_CLASS = { sm: ' trd-modal-sm', lg: ' modal-wide', xl: ' trd-modal-xl'};

// 弹窗 / 抽屉共用一套结构：结构类名来自 styles.css（.modal-head/.modal-body/.modal-foot），
// trd-modal / trd-modal-title 保留作浏览器测试的钩子。drawer: true 时为整高右侧抽屉。
export function openModal({ title, subtitle = '', size = '', drawer = false, fitContent = false, renderBody, footer, dirty = null, onClose = null, closeOnBackdrop = false }) {
  const hostRoot = ensureOverlayRoot();
  const prevFocus = document.activeElement;
  const titleId = 'trd-modal-title-' + Math.random().toString(36).slice(2, 9);
  const bodyBox = el('div', { class: 'modal-body' });
  const footBox = el('div', { class: 'modal-foot' });
  let closed = false;
  let forceClose = false;

  const handleClose = () => {
    closed = true;
    const idx = modalStack.indexOf(entry);
    if (idx >= 0) modalStack.splice(idx, 1);
    mask.remove();
    if (onClose) { try { onClose(); } catch (_) { /* ignore */ } }
    if (prevFocus && typeof prevFocus.focus === 'function' && prevFocus.isConnected) {
      try { prevFocus.focus({ preventScroll: true }); } catch (_) { /* ignore */ }
    }
  };

  const requestClose = (opts = {}) => {
    if (closed) return true;
    const force = opts === true || forceClose || (opts && opts.force);
    if (!force && typeof dirty === 'function' && dirty()) {
      const ok = window.confirm('当前弹窗有未保存的修改，确定放弃并关闭吗？');
      if (!ok) return false;
    }
    handleClose();
    return true;
  };

  const closeBtn = el('button', {
    type: 'button', class: 'icon-btn', 'aria-label': '关闭弹窗', title: '关闭 (Esc)',
    onClick: () => requestClose(),
  }, icon('x'));

  const header = el('div', { class: 'modal-head' },
    el('div', { class: 'trd-grow' },
      el('h2', { class: 'trd-modal-title', id: titleId }, title),
      subtitle ? el('p', { class: 'modal-sub', text: subtitle }) : null,
    ),
    closeBtn,
  );

  const modalEl = el('div', {
    class: 'trd-modal modal' + (SIZE_CLASS[size] || '') + (drawer ? ' drawer' + (size === 'xl' ? ' trd-drawer-wide' : '') + (fitContent ? ' trd-drawer-auto' : '') : ''),
    role: 'dialog', 'aria-modal': 'true', tabindex: '-1', 'aria-labelledby': titleId,
    onKeydown: (ev) => {
      if (ev.key === 'Escape') {
        ev.stopPropagation();
        ev.preventDefault();
        // 若弹窗内存在展开的组合下拉，先收起下拉
        const openCombo = modalEl.querySelector('.trd-combo-pop:not([hidden])');
        if (openCombo) {
          const cb = openCombo.closest('.trd-combo');
          if (cb && cb._closePop) { cb._closePop(); return; }
        }
        requestClose();
      } else if (ev.key === 'Tab') {
        // 焦点留在弹窗内
        const focusables = Array.from(modalEl.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'))
          .filter((n) => n.getClientRects().length > 0);
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
        else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
      }
    },
  }, header, bodyBox, footBox);

  const mask = el('div', {
    class: 'trd-mask' + (drawer ? ' drawer-backdrop' : ''),
    onMousedown: (ev) => {
      if (ev.target === mask && closeOnBackdrop) requestClose();
    },
  }, modalEl);
  const entry = { close: requestClose, forceClose: () => { forceClose = true; requestClose(true); }, el: modalEl };
  modalStack.push(entry);
  hostRoot.appendChild(mask);

  const rendered = renderBody ? renderBody(bodyBox, entry) : null;
  if (footer) {
    const footResult = typeof footer === 'function' ? footer(footBox, entry) : footer;
    if (footResult instanceof Node) footBox.appendChild(footResult);
    footBox.hidden = footBox.childElementCount === 0;
  }
  if (rendered instanceof Node) bodyBox.appendChild(rendered);

  setTimeout(() => {
    if (closed) return;
    // 初始焦点放在弹窗内容的第一个输入框；没有输入框时落在底部主按钮，最后才退到弹窗本身（避免焦点环落在右上角关闭按钮上）
    const focusable = bodyBox.querySelector('input:not([disabled]), select:not([disabled]), textarea:not([disabled])')
      || footBox.querySelector('button:not([disabled])')
      || modalEl.querySelector('button:not([disabled])');
    (focusable || modalEl).focus({ preventScroll: true });
  }, 20);

  return entry;
}

export function confirmDialog({ title, message, confirmText = '确定', danger = false }) {
  return new Promise((resolve) => {
    let decided = false;
    openModal({
      title,
      size: 'sm',
      onClose: () => { if (!decided) resolve(false); },
      renderBody: () => el('p', { style: 'margin:0;line-height:1.65;color:var(--ink-2);', text: message }),
      footer: (foot, entry) => {
        foot.append(
          el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => { decided = true; entry.close(true); resolve(false); } }),
          el('button', {
            type: 'button', class: 'btn ' + (danger ? 'btn-danger' : 'btn-primary'), text: confirmText,
            onClick: () => { decided = true; entry.close(true); resolve(true); },
          }),
        );
      },
    });
  });
}

// ---------------- 分页器 ----------------
// 翻页会重建列表与分页条；用 key 记住本次翻页的控件，在 DOM 更新后把焦点还给等价按钮。
function restorePagerFocus(key, target, tries = 5) {
  const run = () => {
    const pagers = Array.from(document.querySelectorAll('[data-trd-pager]'));
    const pager = pagers.find((p) => p.dataset.trdPager === key);
    if (!pager) {
      if (tries > 0) setTimeout(run, 16);
      return;
    }
    let next = null;
    if (target === 'size') {
      next = pager.querySelector('[data-pager-control="size"]');
    } else {
      next = Array.from(pager.querySelectorAll('[data-pager-target]')).find((b) => b.dataset.pagerTarget === target) || null;
    }
    if (next && !next.disabled) {
      try { next.focus({ preventScroll: true }); } catch (_) { next.focus(); }
      return;
    }
    // 目标按钮可能在新页被禁用（如已到末页），退回到当前页按钮
    const fallback = pager.querySelector('[aria-current="page"]')
      || pager.querySelector('[data-pager-target]:not([disabled])');
    if (fallback) {
      try { fallback.focus({ preventScroll: true }); } catch (_) { fallback.focus(); }
    } else if (tries > 0) {
      setTimeout(run, 16);
    }
  };
  setTimeout(run, 0);
}

export function renderPager({ page, pageSize, total, onPage, onPageSize = null, key = 'default' }) {
  const pages = Math.max(1, Math.ceil((total || 0) / pageSize));
  const cur = Math.min(Math.max(1, page), pages);
  const btnWrap = el('div', { class: 'trd-pager-pages' });
  const pagerKey = String(key || 'default');

  const makeBtn = (label, target, opts = {}) => {
    const focusTarget = opts.focusTarget || ('page:' + target);
    return el('button', {
      type: 'button',
      class: 'btn btn-xs ' + (opts.active ? 'btn-primary' : 'btn-secondary'),
      disabled: Boolean(opts.disabled),
      'data-pager-target': focusTarget,
      'aria-current': opts.active ? 'page' : null,
      'aria-label': opts.active ? '当前页 ' + label : (opts.ariaLabel || null),
      text: label,
      onClick: () => {
        if (opts.disabled || target === cur) return;
        onPage(target);
        restorePagerFocus(pagerKey, focusTarget);
      },
    });
  };

  btnWrap.appendChild(makeBtn('上一页', cur - 1, { disabled: cur <= 1, focusTarget: 'prev', ariaLabel: '上一页' }));
  const nums = new Set([1, pages, cur - 1, cur, cur + 1]);
  if (cur <= 3) [2, 3, 4].forEach((n) => nums.add(n));
  if (cur >= pages - 2) [pages - 3, pages - 2, pages - 1].forEach((n) => nums.add(n));
  const sorted = Array.from(nums).filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b);
  let last = 0;
  for (const n of sorted) {
    if (last && n - last > 1) btnWrap.appendChild(el('span', { text: '…', class: 'trd-faint', style: 'padding:0 4px;' }));
    btnWrap.appendChild(makeBtn(String(n), n, { active: n === cur, focusTarget: 'page:' + n, ariaLabel: '第 ' + n + ' 页' }));
    last = n;
  }
  btnWrap.appendChild(makeBtn('下一页', cur + 1, { disabled: cur >= pages, focusTarget: 'next', ariaLabel: '下一页' }));

  const left = el('div', { class: 'trd-row', style: 'gap:10px;' },
    el('span', { text: '共 ' + Number(total || 0).toLocaleString('zh-CN') + ' 条 · 第 ' + cur + '/' + pages + ' 页' }),
    onPageSize ? (() => {
      const sel = el('select', { class: 'select sm auto', 'aria-label': '每页条数', 'data-pager-control': 'size' },
        [10, 20, 50, 100].map((n) => el('option', { value: String(n), text: String(n) + ' 条/页', selected: n === pageSize })),
      );
      sel.addEventListener('change', () => {
        onPageSize(Number(sel.value));
        restorePagerFocus(pagerKey, 'size');
      });
      return sel;
    })() : null,
  );
  return el('div', { class: 'trd-pager', role: 'navigation', 'aria-label': '分页', 'data-trd-pager': pagerKey }, left, btnWrap);
}

// ---------------- 可搜索 + 分页的商品选择器（支持约 4000+ SKU） ----------------
// 数据策略：优先 host.getState().products（宿主全量商品快照，零网络延迟筛选）；
// 若宿主未加载商品快照或快照为空，则通过 list_products 按 query 远程分页检索（limit=100, offset 分页，不硬编码全量拉取）。
export class ProductPicker {
  constructor({ host, value = null, placeholder = '点击搜索商品（SKU / 名称）', onChange = null, disabled = false, id = '', ariaLabel = '', describedBy = '' }) {
    this.host = host;
    this.selected = value ? { ...value } : null;
    this.placeholder = placeholder;
    this.onChange = onChange;
    this.disabled = Boolean(disabled);
    this.uid = 'trd-combo-' + Math.random().toString(36).slice(2, 9);
    this.controlId = id || (this.uid + '-control');
    this.listId = this.uid + '-listbox';
    this.ariaLabel = ariaLabel || '';
    this.describedBy = describedBy || '';
    this.page = 1;
    this.pageSize = 20;
    this.query = '';
    this.items = [];
    this.total = 0;
    this.loading = false;
    this.error = '';
    this.cursor = -1;
    this.open = false;
    this.requestSeq = 0;
    this._pageFocus = '';
    this.debouncedSearch = debounce(() => { this.page = 1; this.search(); }, 220);
    this.build();
  }

  build() {
    this.textEl = el('span', { class: 'trd-combo-text' });
    this.btnEl = el('button', {
      type: 'button', id: this.controlId, class: 'trd-combo-control',
      role: 'combobox', 'aria-haspopup': 'listbox', 'aria-expanded': 'false', 'aria-controls': this.listId,
      'aria-describedby': this.describedBy || null,
      disabled: this.disabled,
      onClick: () => this.toggle(),
      onKeydown: (e) => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          if (!this.open) this.openPop();
          else this.moveCursor(e.key === 'ArrowDown' ? 1 : -1);
        } else if (e.key === 'Escape' && this.open) {
          e.stopPropagation();
          this.closePop();
        }
      },
    }, this.textEl, icon('chevronDown'));
    this.searchInput = el('input', {
      type: 'search', placeholder: '输入 SKU、商品名称或条码搜索…', 'aria-label': '搜索商品',
      role: 'combobox', 'aria-controls': this.listId, 'aria-expanded': 'false', 'aria-autocomplete': 'list',
      onInput: (e) => {
        this.query = e.target.value;
        this.cursor = -1;
        this.debouncedSearch();
        this.renderStatusHint();
      },
      onKeydown: (e) => {
        if (e.key === 'ArrowDown') { e.preventDefault(); this.moveCursor(1); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); this.moveCursor(-1); }
        else if (e.key === 'Home' && this.items.length) { e.preventDefault(); this.cursor = 0; this.renderList(); this.syncActiveDescendant(); }
        else if (e.key === 'End' && this.items.length) { e.preventDefault(); this.cursor = this.items.length - 1; this.renderList(); this.syncActiveDescendant(); }
        else if (e.key === 'Enter') { e.preventDefault(); if (this.items[this.cursor]) this.pick(this.items[this.cursor]); }
        else if (e.key === 'Escape') { e.stopPropagation(); this.closePop(); }
        else if (e.key === 'Tab') { this.closePop(); }
      },
    });
    this.listEl = el('div', { id: this.listId, class: 'trd-combo-list', role: 'listbox', 'aria-label': '商品选项', 'aria-busy': 'false' });
    this.footEl = el('div', { class: 'trd-combo-foot', role: 'status', 'aria-live': 'polite' });
    this.popEl = el('div', { class: 'trd-combo-pop', hidden: true },
      el('div', { class: 'trd-combo-search' }, icon('search'), this.searchInput),
      this.listEl,
      this.footEl,
    );
    this.root = el('div', { class: 'trd-combo' }, this.btnEl, this.popEl);
    this.root._closePop = () => this.closePop();
    this.onDocMouseDown = (ev) => {
      if (this.open && !this.root.contains(ev.target) && !this.popEl.contains(ev.target)) this.closePop();
    };
    this.renderButton();
  }

  setInvalid(flag) {
    this.btnEl.classList.toggle('is-invalid', Boolean(flag));
    if (flag) {
      this.btnEl.setAttribute('aria-invalid', 'true');
      this.searchInput.setAttribute('aria-invalid', 'true');
    } else {
      this.btnEl.removeAttribute('aria-invalid');
      this.searchInput.removeAttribute('aria-invalid');
    }
  }

  setDescribedBy(ids) {
    this.describedBy = ids || '';
    if (this.describedBy) {
      this.btnEl.setAttribute('aria-describedby', this.describedBy);
      this.searchInput.setAttribute('aria-describedby', this.describedBy);
    } else {
      this.btnEl.removeAttribute('aria-describedby');
      this.searchInput.removeAttribute('aria-describedby');
    }
  }

  setValue(item) {
    this.selected = item ? { ...item } : null;
    this.renderButton();
  }

  getValue() { return this.selected; }

  renderButton() {
    clear(this.textEl);
    if (this.selected && this.selected.sku) {
      this.textEl.appendChild(el('span', { class: 'mono trd-strong' }, this.selected.sku));
      if (this.selected.name) this.textEl.appendChild(document.createTextNode(' · ' + this.selected.name));
      if (this.selected.unit) this.textEl.appendChild(el('span', { class: 'text-muted trd-small' }, '（基础单位：' + this.selected.unit + '）'));
    } else {
      this.textEl.classList.add('trd-combo-ph');
      this.textEl.textContent = this.placeholder;
    }
    if (this.selected && this.selected.sku) this.textEl.classList.remove('trd-combo-ph');
    if (this.ariaLabel) {
      const valueText = this.selected && this.selected.sku
        ? [this.selected.sku, this.selected.name].filter(Boolean).join(' ')
        : this.placeholder;
      this.btnEl.setAttribute('aria-label', this.ariaLabel + '：' + valueText);
    }
  }

  localCandidates() {
    const st = this.host && typeof this.host.getState === 'function' ? (this.host.getState() || {}) : {};
    const list = Array.isArray(st.products) ? st.products : [];
    if (!list.length) return null; // 宿主快照不可用，走远程
    const q = this.query.trim().toLowerCase();
    return list.filter((p) => {
      if (!q) return true;
      return [p.sku, p.name, p.barcode, p.brand].some((v) => String(v || '').toLowerCase().includes(q));
    });
  }

  async search() {
    const seq = ++this.requestSeq;
    this.loading = true;
    this.error = '';
    if (this.open) this.renderList();
    try {
      const local = this.localCandidates();
      if (local) {
        this.total = local.length;
        const pages = Math.max(1, Math.ceil(this.total / this.pageSize));
        if (this.page > pages) this.page = pages;
        const start = (this.page - 1) * this.pageSize;
        this.items = local.slice(start, start + this.pageSize);
        this.sourceMode = 'local';
      } else {
        this.sourceMode = 'remote';
        const offset = (this.page - 1) * this.pageSize;
        const args = { limit: this.pageSize, offset };
        if (this.query.trim()) args.query = this.query.trim();
        const res = unwrapData(await this.host.action('list_products', args));
        if (seq !== this.requestSeq) return;
        this.items = Array.isArray(res.items) ? res.items : (Array.isArray(res.products) ? res.products : []);
        this.total = typeof res.total === 'number' ? res.total
          : typeof res.total_count === 'number' ? res.total_count
          : (this.items.length < this.pageSize ? offset + this.items.length : offset + this.items.length + 1);
      }
    } catch (err) {
      if (seq !== this.requestSeq) return;
      this.error = errMessage(err);
      this.items = [];
      this.total = 0;
    } finally {
      if (seq === this.requestSeq) {
        this.loading = false;
        if (this.open) this.renderList();
      }
    }
  }

  renderStatusHint() {
    if (this.sourceMode === 'local' || !this.error) {
      clear(this.footEl);
      this.footEl.textContent = this.total
        ? '共 ' + this.total.toLocaleString('zh-CN') + ' 个匹配商品 · 第 ' + this.page + '/' + Math.max(1, Math.ceil(this.total / this.pageSize)) + ' 页'
        : (this.query.trim() ? '没有匹配的商品' : '输入关键词搜索商品');
    }
  }

  syncActiveDescendant() {
    if (!this.open || this.cursor < 0 || !this.items[this.cursor]) {
      this.searchInput.removeAttribute('aria-activedescendant');
      return;
    }
    this.searchInput.setAttribute('aria-activedescendant', this.uid + '-opt-' + this.cursor);
  }

  restorePageFocus(prevBtn, nextBtn) {
    const want = this._pageFocus;
    this._pageFocus = '';
    if (!want) return;
    setTimeout(() => {
      if (!this.open) return;
      const target = want === 'prev' ? prevBtn : want === 'next' ? nextBtn : null;
      if (target && !target.disabled && target.isConnected) {
        try { target.focus({ preventScroll: true }); } catch (_) { target.focus(); }
      } else if (this.searchInput && this.searchInput.isConnected) {
        try { this.searchInput.focus({ preventScroll: true }); } catch (_) { this.searchInput.focus(); }
      }
    }, 0);
  }

  renderList() {
    clear(this.listEl);
    this.listEl.setAttribute('aria-busy', this.loading ? 'true' : 'false');
    if (this.loading) {
      for (let i = 0; i < 4; i++) this.listEl.appendChild(el('div', { style: 'padding:9px 10px;' }, el('div', { class: 'trd-skeleton', style: 'width:' + (60 + i * 8) + '%;' })));
      clear(this.footEl).appendChild(document.createTextNode('正在检索商品…'));
      this.syncActiveDescendant();
      return;
    }
    if (this.error) {
      this.listEl.appendChild(el('div', { style: 'padding:10px;' },
        fieldErrorBanner(this.error, { onRetry: () => this.search() }),
      ));
      clear(this.footEl);
      this.syncActiveDescendant();
      return;
    }
    if (!this.items.length) {
      this.listEl.appendChild(el('div', { class: 'empty-state compact', style: 'padding:22px 10px;' },
        el('p', { class: 'empty-title', text: '未找到匹配商品' }),
        el('p', { class: 'empty-desc', text: this.query.trim() ? '换个 SKU 或名称关键词试试' : '可先在「商品库存」建档' }),
      ));
      clear(this.footEl);
      this.syncActiveDescendant();
      return;
    }
    this.items.forEach((p, idx) => {
      const isSel = this.selected && String(this.selected.sku) === String(p.sku);
      const itemBtn = el('button', {
        type: 'button', id: this.uid + '-opt-' + idx, role: 'option', tabindex: '-1',
        'aria-selected': isSel ? 'true' : 'false',
        class: 'trd-combo-item' + (isSel ? ' is-selected' : '') + (idx === this.cursor ? ' is-cursor' : ''),
        onMousedown: (ev) => ev.preventDefault(),
        onClick: () => this.pick(p),
      },
        el('div', { style: 'min-width:0;' },
          el('div', { class: 'trd-ellipsis' },
            el('span', { class: 'mono trd-strong' }, p.sku),
            document.createTextNode(' · ' + (p.name || '—')),
          ),
          p.barcode ? el('div', { class: 'trd-small trd-faint', text: '条码 ' + p.barcode }) : null,
        ),
        el('span', { class: 'tag tag-neutral' }, p.unit || '—'),
      );
      this.listEl.appendChild(itemBtn);
    });
    this.syncActiveDescendant();
    this.renderStatusHint();
    // 分页栏（商品多时可在弹层内直接翻页）
    const pages = Math.max(1, Math.ceil(this.total / this.pageSize));
    let prev = null;
    let next = null;
    if (pages > 1 || this.page > 1 || this.sourceMode === 'remote') {
      prev = el('button', {
        type: 'button', class: 'trd-page-btn', disabled: this.page <= 1, text: '‹ 上一页', 'aria-label': '上一页商品',
        onClick: (ev) => {
          ev.stopPropagation();
          if (this.page <= 1) return;
          this._pageFocus = 'prev';
          this.page = Math.max(1, this.page - 1);
          this.search();
        },
      });
      next = el('button', {
        type: 'button', class: 'trd-page-btn', disabled: this.page >= pages, text: '下一页 ›', 'aria-label': '下一页商品',
        onClick: (ev) => {
          ev.stopPropagation();
          if (this.page >= pages) return;
          this._pageFocus = 'next';
          this.page += 1;
          this.search();
        },
      });
      this.footEl.appendChild(el('div', { style: 'display:flex;justify-content:space-between;align-items:center;gap:6px;margin-top:5px;' }, prev, next));
      this.restorePageFocus(prev, next);
    }
  }

  moveCursor(delta) {
    if (!this.items.length) return;
    this.cursor = (this.cursor + delta + this.items.length) % this.items.length;
    this.renderList();
    this.syncActiveDescendant();
    const cur = this.listEl.querySelector('.is-cursor');
    if (cur) cur.scrollIntoView({ block: 'nearest' });
  }

  toggle() { if (this.open) this.closePop(); else this.openPop(); }

  openPop() {
    if (this.disabled || this.open) return;
    this.open = true;
    this.popEl.hidden = false;
    this.btnEl.setAttribute('aria-expanded', 'true');
    this.searchInput.setAttribute('aria-expanded', 'true');
    this.popEl.classList.remove('is-fixed');
    this.root.appendChild(this.popEl);
    // 若弹层超出视口底部且弹窗内滚动受限，使用 fixed 定位避免裁剪
    const r = this.btnEl.getBoundingClientRect();
    const popH = 340;
    if (r.bottom + popH > window.innerHeight && r.top > popH) {
      this.popEl.classList.add('is-fixed');
      this.popEl.style.top = Math.max(8, r.top - popH - 4) + 'px';
      this.popEl.style.left = Math.round(r.left) + 'px';
      this.popEl.style.width = Math.max(280, Math.round(r.width)) + 'px';
    } else {
      this.popEl.style.top = '';
      this.popEl.style.left = '';
      this.popEl.style.width = '';
    }
    this.query = '';
    this.page = 1;
    this.cursor = -1;
    this._pageFocus = '';
    this.searchInput.value = '';
    document.addEventListener('mousedown', this.onDocMouseDown, true);
    this.search();
    setTimeout(() => { if (this.open) this.searchInput.focus(); }, 20);
  }

  closePop() {
    if (!this.open) return;
    const hadFocusInside = this.popEl.contains(document.activeElement);
    this.open = false;
    this.popEl.hidden = true;
    this.btnEl.setAttribute('aria-expanded', 'false');
    this.searchInput.setAttribute('aria-expanded', 'false');
    this.searchInput.removeAttribute('aria-activedescendant');
    this._pageFocus = '';
    this.debouncedSearch.cancel();
    document.removeEventListener('mousedown', this.onDocMouseDown, true);
    if (hadFocusInside && this.btnEl.isConnected) {
      try { this.btnEl.focus({ preventScroll: true }); } catch (_) { this.btnEl.focus(); }
    }
  }

  pick(p) {
    this.selected = { sku: p.sku, name: p.name || '', unit: p.unit || '', barcode: p.barcode || '' };
    this.renderButton();
    this.closePop();
    this.setInvalid(false);
    if (this.onChange) this.onChange(this.selected);
  }

  destroy() {
    this.closePop();
    this.debouncedSearch.cancel();
  }
}

export function paginateLocal(list, page, pageSize) {
  const total = list.length;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const cur = Math.min(Math.max(1, page), pages);
  const start = (cur - 1) * pageSize;
  return { items: list.slice(start, start + pageSize), page: cur, total, pages };
}

export function priceSourceLabel(src) {
  const map = { standard: '标准售价', group: '客户组价', customer: '客户专价', discount: '折扣价', special: '特批价', manual: '手工价' };
  return map[src] || (src ? String(src) : '—');
}
