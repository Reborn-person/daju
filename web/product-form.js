/* 大橘进销存 — 统一商品表单（新建与编辑共用一个入口）
 * 新建走 create_product；编辑走商品资料模块的 save_catalog_product（只提交改动过的字段）。
 * 宿主（顶栏「新建」、开单页、商品库存页）和商品资料模块都通过 window.dajuProductForm.open(opts) 调用。
 *   open({ prefill: { sku, name, unit, brand_id, ... } })            新建
 *   open({ product, rawIssues, onSaved })                           编辑（需要商品资料模块）
 */
(function () {
  'use strict';

  const PRICE_FIELDS = [
    { key: 'sale_price_cents', label: '销售一价' },
    { key: 'sale_price2_cents', label: '销售二价' },
    { key: 'min_sale_price_cents', label: '最低售价' },
    { key: 'purchase_price_cents', label: '参考进价' },
  ];
  const TEXT_FIELDS = [
    ['category', '品类', '例如：调味品', 'pfCats'],
    ['subcategory', '子类', '例如：酱油', 'pfSubcats'],
    ['spec', '包装规格', '仅作说明，不会自动换算', ''],
    ['barcode', '条码', '保留前导零', ''],
  ];
  const host = () => window.dajuHost;
  let current = null;            // 当前打开的表单 { backdrop, requestClose, forceClose }
  let pendingRequestId = null;   // 新建的幂等请求号：网络失败重试时沿用，业务拒绝后更换

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k === 'dataset') Object.assign(node.dataset, v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k in node && k !== 'list' && typeof v !== 'object') { try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); } }
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.appendChild(typeof child === 'string' || typeof child === 'number' ? document.createTextNode(String(child)) : child);
    }
    return node;
  }

  function svgIcon(name) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }

  function yuanToCents(str) {
    const t = String(str == null ? '' : str).trim();
    if (!t) return null;
    if (!/^\d+(\.\d{1,2})?$/.test(t)) return NaN;
    return Math.round(Number(t) * 100);
  }

  const centsToYuan = (c) => (c == null ? '' : (c / 100).toFixed(2));
  const hasModule = (name) => Array.isArray(host().getState().modules) && host().getState().modules.includes(name);

  function field(labelText, input, opts = {}) {
    const id = 'pf-' + (input.dataset.key || labelText) + '-' + Math.random().toString(36).slice(2, 7);
    input.id = id;
    const wrap = el('div', { class: 'field' + (opts.wide ? ' span-2' : '') },
      el('label', { htmlFor: id }, labelText, opts.required ? el('span', { class: 'req', text: '*' }) : null),
      input);
    if (opts.hint) wrap.appendChild(el('p', { class: 'field-hint', text: opts.hint }));
    return wrap;
  }

  function showFormErrorBox(errBox, msg) {
    if (!errBox) return;
    errBox.textContent = msg;
    errBox.hidden = false;
  }

  function open(opts) {
    opts = opts || {};
    if (current) current.forceClose();
    const h = host();
    if (!h) return;
    pendingRequestId = h.uuid();

    const prefill = opts.prefill || opts.create || {};
    let product = opts.product || null;
    if (!product && opts.sku) product = h.getState().products.find((p) => p.sku === opts.sku) || null;
    const isEdit = Boolean(product) && hasModule('brands');
    if (opts.product && !isEdit) { h.toast('编辑商品资料需要安装商品资料模块', true); return; }
    const canBrand = hasModule('brands');

    const v = isEdit ? {
      sku: product.sku, name: product.name || '', unit: product.unit || '', lowStock: String(product.low_stock || 0),
      brandId: product.brand_id || '', category: product.category || '', subcategory: product.subcategory || '', spec: product.spec || '', barcode: product.barcode || '',
      prices: Object.fromEntries(PRICE_FIELDS.map(({ key }) => [key, centsToYuan(product[key])])),
    } : {
      sku: prefill.sku || '', name: prefill.name || '', unit: prefill.unit || '件', lowStock: '0',
      brandId: prefill.brand_id || '', category: prefill.category || '', subcategory: prefill.subcategory || '', spec: prefill.spec || '', barcode: prefill.barcode || '',
      prices: Object.fromEntries(PRICE_FIELDS.map(({ key }) => [key, centsToYuan(prefill[key])])),
    };
    const init = JSON.stringify(v);
    const inputs = {};
    let dirty = false;

    const backdrop = el('div', { class: 'modal-backdrop', id: 'productFormModal', hidden: true });
    const box = el('div', { class: 'modal modal-wide', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'productFormTitle' });
    const errBox = el('div', { class: 'form-error span-2', role: 'alert', hidden: true });

    const mark = () => {
      dirty = JSON.stringify(v) !== init;
      saveBtn.disabled = false;
      errBox.hidden = true;
    };
    const bind = (key, input) => {
      input.dataset.key = key;
      inputs[key] = input;
      input.addEventListener('input', () => {
        if (key.startsWith('price:')) v.prices[key.slice(6)] = input.value;
        else if (key === 'lowStock') v.lowStock = input.value;
        else v[key] = input.value;
        input.removeAttribute('aria-invalid');
        mark();
      });
      input.addEventListener('change', mark);
      return input;
    };

    // ---- 字段 ----
    const skuInp = isEdit
      ? el('input', { class: 'input', type: 'text', value: v.sku, readonly: true })
      : bind('sku', el('input', { class: 'input mono', type: 'text', maxlength: '64', value: v.sku, placeholder: '例如：COLA-330', autocomplete: 'off' }));
    const nameInp = bind('name', el('input', { class: 'input', type: 'text', maxlength: '200', value: v.name, placeholder: '例如：可口可乐 330ml', autocomplete: 'off' }));
    const unitInp = isEdit
      ? el('input', { class: 'input', type: 'text', value: v.unit, readonly: true })
      : bind('unit', el('input', { class: 'input', type: 'text', list: 'pfUnitOptions', maxlength: '20', value: v.unit, placeholder: '瓶 / 箱 / 件 / kg', autocomplete: 'off' }));
    const lowInp = bind('lowStock', el('input', { class: 'input', type: 'number', min: '0', step: '1', value: v.lowStock, inputmode: 'numeric' }));
    const brandSel = bind('brandId', el('select', { class: 'select' }, el('option', { value: '', text: '暂不归属' })));
    const textInputs = {};
    for (const [key, , placeholder, listId] of TEXT_FIELDS) {
      textInputs[key] = bind(key, el('input', { class: 'input', type: 'text', maxlength: '80', list: listId || null, value: v[key], placeholder }));
    }
    const priceInputs = {};
    for (const { key } of PRICE_FIELDS) {
      priceInputs[key] = bind('price:' + key, el('input', { class: 'input', type: 'text', inputmode: 'decimal', value: v.prices[key], placeholder: '0.00' }));
    }

    // ---- 布局 ----
    const form = el('form', { class: 'modal-body form-grid', novalidate: true, onsubmit: (e) => { e.preventDefault(); save(); } },
      field('商品编码 SKU', skuInp, { required: !isEdit, hint: '唯一标识，建档后不可修改' }),
      field('商品名称', nameInp, { required: true }),
      field('计量单位', unitInp, { required: !isEdit, hint: '库存按此单位核算，建档后不可修改' }),
      field('低库存预警线', lowInp, { hint: '库存 ≤ 该值时提醒；0 表示不预警' }),
      canBrand ? field('品牌档案', brandSel) : null,
      field('品类', textInputs.category),
      field('子类', textInputs.subcategory),
      field('包装规格', textInputs.spec),
      field('条码', textInputs.barcode),
      el('div', { class: 'span-2' },
        el('p', { class: 'section-title', style: 'margin-top:4px', text: '参考价（元 / ' + (isEdit ? v.unit : '单位') + '）' }),
        el('p', { class: 'field-hint', style: 'margin-bottom:10px', text: '销售一价 / 二价、最低售价供价格体系与开单报价使用；参考进价用于采购默认价。留空表示未设置。' }),
        el('div', { class: 'price-grid' }, PRICE_FIELDS.map(({ key, label }) => el('div', { class: 'field' },
          el('label', { htmlFor: 'pf-price-' + key, text: label }),
          el('div', { class: 'input-unit' },
            Object.assign(priceInputs[key], { id: 'pf-price-' + key }),
            el('span', { class: 'unit-suffix', text: '元' })))))),
      errBox);

    if (isEdit && Array.isArray(opts.rawIssues) && opts.rawIssues.length) {
      form.appendChild(el('div', { class: 'span-2' }, renderRawBlock(product, opts.rawIssues)));
    }

    form.id = 'productForm-' + Date.now();
    const cancelBtn = el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: () => requestClose() });
    const saveBtn = el('button', { type: 'submit', form: form.id, class: 'btn btn-primary', text: isEdit ? '保存修改' : '保存商品档案' });
    const delBtn = isEdit ? el('button', {
      type: 'button', class: 'btn btn-secondary btn-outline-danger', text: '删除商品', style: 'margin-right:auto',
      onclick: () => {
        const deleteViaHost = (host() && typeof host().deleteProducts === 'function') ? host().deleteProducts : (window.dajuHost && window.dajuHost.deleteProducts);
        if (typeof deleteViaHost === 'function') {
          dirty = false;
          remove();
          deleteViaHost([product.sku], { onDone: (res) => {
            if (res && res.deleted_count) {
              const win = window;
              if (win.dajuHost && typeof win.dajuHost.refresh === 'function') win.dajuHost.refresh();
            }
          } });
        } else {
          showFormErrorBox(errBox, '删除功能未就绪，请刷新页面后重试');
        }
      },
    }) : null;
    const foot = el('div', { class: 'modal-foot' },
      delBtn,
      el('span', { class: 'modal-foot-hint', text: isEdit ? '只提交改动过的字段；提交携带修订号，防止覆盖他人修改' : '建档后编码与单位不可修改，其余资料随时可编辑' }),
      cancelBtn, saveBtn);
    const stockNote = isEdit ? `库存 ${product.stock} ${product.unit}` : '建立商品档案后即可采购入库与销售出库';
    box.append(
      el('div', { class: 'modal-head' },
        el('div', null,
          el('h2', { id: 'productFormTitle', text: isEdit ? '编辑商品资料' : '新建商品' }),
          el('p', { class: 'modal-sub', text: isEdit ? `${product.name} · 编码 ${product.sku} · ${stockNote}` : stockNote })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', onclick: () => requestClose() }, svgIcon('x'))),
      form, foot,
      el('datalist', { id: 'pfUnitOptions' }, ['件', '瓶', '箱', '袋', '盒', 'kg', '升'].map((u) => el('option', { value: u }))),
      el('datalist', { id: 'pfCats' }), el('datalist', { id: 'pfSubcats' }));
    backdrop.appendChild(box);
    // 弹窗自己管理关闭，不让宿主的全局点击委托把遮罩当成普通弹窗
    backdrop.addEventListener('click', (e) => e.stopPropagation());
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) requestClose(); });
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); requestClose(); }
    };
    document.addEventListener('keydown', onKey, true);

    function remove() {
      document.removeEventListener('keydown', onKey, true);
      backdrop.remove();
      if (current && current.backdrop === backdrop) current = null;
    }
    const requestClose = () => {
      if (dirty && !window.confirm('当前修改尚未保存，确定放弃并关闭吗？')) return;
      remove();
    };
    current = { backdrop, requestClose, forceClose: remove, isDirty: () => dirty };
    document.body.appendChild(backdrop);
    backdrop.hidden = false;
    requestAnimationFrame(() => { (isEdit ? nameInp : skuInp).focus(); });

    function showErr(msg, focusEl) {
      errBox.textContent = msg;
      errBox.hidden = false;
      if (focusEl) { focusEl.setAttribute('aria-invalid', 'true'); focusEl.focus(); }
    }

    function validate() {
      if (!isEdit) {
        if (!v.sku.trim()) return { msg: '请填写商品编码（SKU）。', el: skuInp };
        if (!v.unit.trim()) return { msg: '请填写计量单位。', el: unitInp };
      }
      if (!v.name.trim()) return { msg: '请填写商品名称。', el: nameInp };
      if (v.lowStock.trim() !== '' && (!/^\d+$/.test(v.lowStock.trim()) || Number(v.lowStock) > 1e9)) return { msg: '低库存预警线必须是非负整数（例如 0、10、50）。', el: lowInp };
      for (const { key, label } of PRICE_FIELDS) {
        const c = yuanToCents(v.prices[key]);
        if (Number.isNaN(c)) return { msg: `${label}格式不正确，最多两位小数。`, el: priceInputs[key] };
      }
      return null;
    }

    async function save() {
      if (saveBtn.disabled) return;
      const bad = validate();
      if (bad) { showErr(bad.msg, bad.el); return; }
      saveBtn.disabled = true;
      const oldText = saveBtn.textContent;
      saveBtn.textContent = '正在保存…';
      try {
        if (isEdit) {
          const args = { sku: product.sku, expected_revision: product.catalog_revision, request_id: h.uuid() };
          let changed = 0;
          if (v.name.trim() !== (product.name || '')) { args.name = v.name.trim(); changed++; }
          if (String(v.brandId) !== String(product.brand_id || '')) { args.brand_id = v.brandId || null; changed++; }
          for (const [key] of TEXT_FIELDS) {
            if ((v[key] || '').trim() !== (product[key] || '')) { args[key] = (v[key] || '').trim(); changed++; }
          }
          if (Number(v.lowStock || 0) !== Number(product.low_stock || 0)) { args.low_stock = Number(v.lowStock || 0); changed++; }
          for (const { key } of PRICE_FIELDS) {
            const c = yuanToCents(v.prices[key]);
            if (c !== (product[key] == null ? null : Number(product[key]))) { args[key] = c; changed++; }
          }
          if (!changed) { h.toast('没有需要保存的修改'); remove(); return; }
          await h.action('save_catalog_product', args);
          h.toast(`商品「${args.name || product.name}」已保存（${changed} 项修改）`);
        } else {
          const args = { sku: v.sku.trim(), name: v.name.trim(), unit: v.unit.trim(), low_stock: v.lowStock.trim() ? Number(v.lowStock) : 0, request_id: pendingRequestId };
          if (v.brandId) args.brand_id = v.brandId;
          for (const [key] of TEXT_FIELDS) if ((v[key] || '').trim()) args[key] = v[key].trim();
          for (const { key } of PRICE_FIELDS) { const c = yuanToCents(v.prices[key]); if (c) args[key] = c; }
          await h.action('create_product', args);
          h.toast(`商品「${args.name}」建档成功`);
        }
        dirty = false;
        await h.refresh();
        remove();
        if (typeof opts.onSaved === 'function') opts.onSaved();
      } catch (err) {
        const code = err && err.code;
        showErr((err && err.message) || String(err));
        if (!isEdit && err && err.httpStatus >= 400 && err.httpStatus < 500) pendingRequestId = h.uuid();
        if (isEdit && code && /REVISION|CONFLICT/.test(code)) errBox.textContent += ' 请关闭后刷新列表再编辑。';
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = oldText;
      }
    }

    // ---- 异步补全选项（品牌、品类） ----
    (async () => {
      if (canBrand) {
        try {
          const res = await h.action('list_brands', { active: true });
          if (!current || current.backdrop !== backdrop) return;
          const items = (res.data && res.data.items) || [];
          brandSel.replaceChildren(el('option', { value: '', text: '暂不归属' }),
            ...items.map((b) => el('option', { value: b.id, text: `${b.name} · ${b.code || b.id}` })));
          const known = items.some((b) => String(b.id) === String(v.brandId));
          if (v.brandId && !known) brandSel.appendChild(el('option', { value: v.brandId, text: product && product.brand ? `${product.brand}（已停用）` : '当前品牌（已停用）' }));
          brandSel.value = v.brandId || '';
        } catch (err) { /* 品牌读取失败不影响建档 */ }
      }
      try {
        const res = await h.action('list_catalog_categories', {});
        if (!current || current.backdrop !== backdrop) return;
        const cats = el('datalist', { id: 'pfCats' }), subs = el('datalist', { id: 'pfSubcats' });
        // 品类接口返回 [{ name, count }]，按 name 取值
        const nameOf = (x) => (x && typeof x === 'object' ? x.name : x);
        for (const c of (res.data && res.data.categories) || []) cats.appendChild(el('option', { value: nameOf(c) }));
        for (const s of (res.data && res.data.subcategories) || []) subs.appendChild(el('option', { value: nameOf(s) }));
        form.querySelector('#pfCats')?.replaceWith(cats);
        form.querySelector('#pfSubcats')?.replaceWith(subs);
      } catch (err) { /* 没有商品资料模块时没有品类建议 */ }
    })();
  }

  // 从「资料体检」进入时附带的原始值对照
  function renderRawBlock(product, issues) {
    const row = (k, val) => el('div', { class: 'raw-row' }, el('span', { text: k }), el('strong', { text: val == null || val === '' ? '—' : String(val) }));
    return el('div', { class: 'raw-box' },
      el('p', { class: 'raw-title', text: '原始资料对照' }),
      el('div', { class: 'raw-grid' },
        row('原始行号', product.source_row), row('原始品牌', product.source_brand), row('原始功能类别', product.source_function),
        row('当前条码', product.barcode), row('当前品类', [product.category, product.subcategory].filter(Boolean).join(' / '))),
      el('ul', { class: 'raw-issues' }, issues.map((it) => el('li', { text: (it.label || it.type || '问题') + (it.detail ? '：' + it.detail : '') }))));
  }

  window.dajuProductForm = {
    open,
    isOpen: () => Boolean(current),
    isDirty: () => Boolean(current && current.isDirty()),
    close: (force) => { if (current) { if (force) current.forceClose(); else current.requestClose(); } },
  };
})();
