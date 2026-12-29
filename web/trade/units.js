/* 大橘进销存 — 商品单位与包装换算
 * 契约动作：list_product_units({sku}) / save_product_unit（sku+unit 定位，expected_revision，request_id）
 * 规则：基础单位倍率为 1、不可停用/删除；包装直接相对基础单位；禁止零、负数、小数、布尔倍率。
 */
import {
  el, clear, icon, debounce, fmtMoney, strictPosInt, cleanText, unwrapData,
  errMessage, isRevisionConflict, notify, openModal, confirmDialog, forceCloseAllModals,
  fieldErrorBanner, ProductPicker, pageHead, MAX_QTY,
} from './common.js';

export function createUnitsView(host, { onDirtyChange } = {}) {
  const state = {
    destroyed: false,
    sku: null,
    productMeta: null, // {sku,name,unit}
    data: null, // {items, base_unit, stock}
    loading: false,
    error: '',
    searchKw: '',
    converter: { packUnit: '', qty: '2', baseQty: '25' },
    pendingKey: null,
    unsubState: null,
  };

  const dirtySet = new Set();
  const openModalSet = new Set();
  const markDirty = (entry, isDirty = true) => {
    if (isDirty) dirtySet.add(entry); else dirtySet.delete(entry);
    if (onDirtyChange) onDirtyChange(dirtySet.size > 0);
  };
  const hasDirty = () => dirtySet.size > 0;

  function currentBaseUnit() {
    if (state.data && state.data.base_unit) return state.data.base_unit;
    if (state.productMeta && state.productMeta.unit) return state.productMeta.unit;
    const item = state.data && state.data.items && state.data.items.find((u) => u.is_base);
    return (item && item.unit) || '基础单位';
  }

  function quickProducts() {
    const st = host && typeof host.getState === 'function' ? (host.getState() || {}) : {};
    const products = Array.isArray(st.products) ? st.products : [];
    if (state.sku && !products.some((p) => String(p.sku) === String(state.sku)) && state.productMeta) {
      return [state.productMeta, ...products.slice(0, 5)];
    }
    return products.slice(0, 6);
  }

  async function selectSku(p, { force = false } = {}) {
    if (!p || !p.sku) return;
    if (state.sku === p.sku && !force) return;
    state.sku = String(p.sku);
    state.productMeta = { sku: p.sku, name: p.name || '', unit: p.unit || '' };
    state.converter.packUnit = '';
    state.data = null;
    await loadUnits();
  }

  async function loadUnits({ silent = false } = {}) {
    if (!state.sku) { renderBody(); return; }
    const seqSku = state.sku;
    if (!silent) { state.loading = true; state.error = ''; renderBody(); }
    try {
      const res = unwrapData(await host.action('list_product_units', { sku: seqSku }));
      if (state.destroyed || state.sku !== seqSku) return;
      state.data = {
        items: Array.isArray(res.items) ? res.items : [],
        base_unit: res.base_unit || (state.productMeta && state.productMeta.unit) || '',
        stock: typeof res.stock === 'number' ? res.stock : (res.stock != null ? Number(res.stock) : null),
      };
      state.loading = false;
      state.error = '';
      const activeItems = state.data.items.filter((u) => u.active !== false);
      const firstPack = activeItems.find((u) => !u.is_base) || activeItems[0] || state.data.items[0];
      if (!state.data.items.some((u) => u.unit === state.converter.packUnit)) {
        state.converter.packUnit = firstPack ? firstPack.unit : '';
      }
      renderBody();
    } catch (err) {
      if (state.destroyed || state.sku !== seqSku) return;
      state.loading = false;
      state.error = errMessage(err);
      renderBody();
    }
  }

  async function toggleUnit(u) {
    if (!u || !state.sku) return;
    if (u.is_base || u.unit === state.data.base_unit) {
      notify(host, '基础单位不可停用', true);
      return;
    }
    const nextActive = u.active === false;
    if (!nextActive) {
      const ok = await confirmDialog({
        title: '停用包装「' + u.unit + '」',
        message: '停用后新单据不再提供该包装单位；历史单据仍按原倍率 ' + u.unit_factor + ' 退货换算。确认停用？',
        confirmText: '确认停用', danger: true,
      });
      if (!ok) return;
    }
    const key = state.sku + '|' + u.unit;
    state.pendingKey = key;
    renderBody();
    try {
      const args = { sku: state.sku, unit: u.unit, active: nextActive, request_id: host.uuid() };
      if (u.revision != null) args.expected_revision = u.revision;
      unwrapData(await host.action('save_product_unit', args));
      notify(host, '已' + (nextActive ? '启用' : '停用') + '单位「' + u.unit + '」');
      await host.refresh();
      await loadUnits({ silent: true });
    } catch (err) {
      notify(host, errMessage(err), true);
      if (isRevisionConflict(err)) loadUnits({ silent: true });
    } finally {
      state.pendingKey = null;
      renderBody();
    }
  }

  let headerEl, bodyEl, skuPicker;

  // 右侧：换算预览（正向：交易数量 → 最小单位；反向：最小单位 → 几包余几）
  function renderConverter() {
    const d = state.data;
    const baseUnit = currentBaseUnit();
    const items = d ? d.items : [];
    const activeItems = items.filter((u) => u.active !== false || u.is_base);
    const packUnitName = state.converter.packUnit || (items[0] && items[0].unit) || '';
    const selected = items.find((u) => u.unit === packUnitName) || items[0] || null;

    const packId = 'trd-pack-unit';
    const packSelect = el('select', { class: 'select', id: packId, 'aria-label': '选择换算单位' },
      (activeItems.length ? activeItems : items).map((u) => el('option', {
        value: u.unit, text: u.unit + (u.is_base ? '（基础）' : '（1=' + u.unit_factor + baseUnit + '）'),
        selected: selected && u.unit === selected.unit,
      })),
    );
    packSelect.addEventListener('change', (e) => { state.converter.packUnit = e.target.value; renderBody(); });

    const qtyInput = el('input', {
      type: 'text', inputmode: 'numeric', class: 'input', id: 'trd-calc-qty', value: state.converter.qty, placeholder: '正整数', 'aria-label': '交易数量',
      onInput: (e) => { state.converter.qty = e.target.value; updateForward(); },
    });
    const forwardOut = el('div', { class: 'trd-strong trd-calc-out', 'aria-live': 'polite' });
    function updateForward() {
      clear(forwardOut);
      if (!selected) { forwardOut.textContent = '请先选择单位'; return; }
      try {
        const n = strictPosInt(qtyInput.value, '数量');
        const baseQty = n * Number(selected.unit_factor || 1);
        if (!Number.isSafeInteger(baseQty)) throw new Error('换算结果超出安全整数范围');
        forwardOut.textContent = n + ' ' + selected.unit + ' = ' + baseQty.toLocaleString('zh-CN') + ' ' + (selected.base_unit || baseUnit);
      } catch (err) {
        forwardOut.textContent = err.message;
        forwardOut.style.color = 'var(--red)';
        return;
      }
      forwardOut.style.color = '';
    }
    updateForward();

    const baseInput = el('input', {
      type: 'text', inputmode: 'numeric', class: 'input', id: 'trd-calc-base', value: state.converter.baseQty, placeholder: '最小单位数量', 'aria-label': baseUnit + '数量',
      onInput: (e) => { state.converter.baseQty = e.target.value; updateReverse(); },
    });
    const reverseOut = el('div', { class: 'trd-strong trd-calc-out', 'aria-live': 'polite' });
    function updateReverse() {
      clear(reverseOut);
      if (!selected) { reverseOut.textContent = '—'; return; }
      try {
        const b = strictPosInt(baseInput.value, baseUnit + '数量');
        const f = Number(selected.unit_factor) || 1;
        const whole = Math.floor(b / f);
        const rem = b % f;
        reverseOut.textContent = whole > 0
          ? b + ' ' + baseUnit + ' = ' + whole + ' ' + selected.unit + (rem > 0 ? ' 余 ' + rem + ' ' + baseUnit : '（整包无余数）')
          : b + ' ' + baseUnit + '（不足 1 ' + selected.unit + '，余 ' + rem + ' ' + baseUnit + '）';
        reverseOut.style.color = '';
      } catch (err) {
        reverseOut.textContent = err.message;
        reverseOut.style.color = 'var(--red)';
      }
    }
    updateReverse();

    return el('aside', { class: 'panel side-panel', 'aria-label': '换算预览' },
      el('div', { class: 'panel-head' },
        el('div', null,
          el('h3', { class: 'panel-title', text: '换算预览' }),
          el('p', { class: 'panel-sub', text: '开单时库存按「数量 × 倍率」折算为最小单位' })),
      ),
      el('div', { class: 'panel-body trd-stack' },
        el('div', { class: 'field' },
          el('label', { class: 'trd-label', htmlFor: packId, text: '交易包装单位' }),
          packSelect,
        ),
        el('div', { class: 'field' },
          el('label', { class: 'trd-label', htmlFor: 'trd-calc-qty', text: '按包装算数量' }),
          qtyInput,
          forwardOut,
        ),
        el('div', { class: 'field' },
          el('label', { class: 'trd-label', htmlFor: 'trd-calc-base', text: '按最小单位算几' + (selected ? selected.unit : '包') + '余几' + baseUnit }),
          baseInput,
          reverseOut,
        ),
        el('p', { class: 'field-hint', text: '倍率始终直接相对基础单位（例如 1 箱 = 24 瓶、1 提 = 6 瓶），包装之间不互相引用。' }),
      ),
    );
  }
  function openUnitEditor(existing = null) {
    if (!state.sku) return;
    const isNew = !existing;
    const baseUnit = currentBaseUnit();
    const isBase = existing ? Boolean(existing.is_base || existing.unit === baseUnit) : false;
    const initial = {
      unit: isNew ? '' : String(existing.unit || ''),
      factor: isNew ? '' : String(existing.unit_factor != null ? existing.unit_factor : 1),
      barcode: isNew ? '' : String(existing.barcode || ''),
      purchase_default: isNew ? false : Boolean(existing.purchase_default),
      sale_default: isNew ? false : Boolean(existing.sale_default),
      active: isNew ? true : existing.active !== false,
    };
    let isDirty = false;
    let entry = null;
    const touch = () => { isDirty = true; if (entry) markDirty(entry, true); };

    const uid = 'trd-unit-' + Math.random().toString(36).slice(2, 8);
    const fieldIds = { unit: uid + '-unit', factor: uid + '-factor', barcode: uid + '-barcode' };
    const errIds = { unit: fieldIds.unit + '-err', factor: fieldIds.factor + '-err', barcode: fieldIds.barcode + '-err' };
    const hintIds = { unit: isNew ? '' : fieldIds.unit + '-hint', factor: fieldIds.factor + '-hint', barcode: '' };
    const unitInp = el('input', {
      type: 'text', id: fieldIds.unit, class: 'input', maxlength: '32', value: initial.unit,
      placeholder: isBase ? baseUnit : '如 提、箱（不可与现有包装重名）',
      'aria-describedby': [hintIds.unit, errIds.unit].filter(Boolean).join(' '),
      disabled: !isNew,
      onInput: (e) => { initial.unit = e.target.value; touch(); errFor('unit', ''); },
    });
    const factorInp = el('input', {
      type: 'text', inputmode: 'numeric', id: fieldIds.factor, class: 'input', maxlength: '10', value: initial.factor,
      placeholder: isBase ? '1' : '如 6、24（直接相对基础单位）',
      'aria-describedby': [hintIds.factor, errIds.factor].filter(Boolean).join(' '),
      disabled: isBase,
      onInput: (e) => { initial.factor = e.target.value; touch(); errFor('factor', ''); updatePreview(); },
    });
    const barcodeInp = el('input', {
      type: 'text', id: fieldIds.barcode, class: 'input', maxlength: '64', value: initial.barcode,
      placeholder: '选填，全系统唯一；留空则不绑定包装条码',
      'aria-describedby': errIds.barcode,
      onInput: (e) => { initial.barcode = e.target.value; touch(); errFor('barcode', ''); },
    });
    const inputsByKey = { unit: unitInp, factor: factorInp, barcode: barcodeInp };

    const mkChk = (key, label, locked = false) => {
      const c = el('input', { type: 'checkbox', checked: initial[key], disabled: locked, onChange: (e) => { initial[key] = e.target.checked; touch(); } });
      return el('label', { class: 'switch', title: locked ? '基础单位不可停用' : '' }, c, el('span', { class: 'switch-track' }), el('span', { text: label }));
    };
    const purchaseChk = mkChk('purchase_default', '设为默认采购单位');
    const saleChk = mkChk('sale_default', '设为默认销售单位');
    const activeChk = mkChk('active', '启用该单位', isBase);

    const previewBox = el('div', { class: 'trd-unit-preview', 'aria-live': 'polite' });
    function updatePreview() {
      clear(previewBox);
      const raw = initial.factor.trim();
      if (!/^\d+$/.test(raw)) {
        previewBox.textContent = isBase ? '基础单位倍率固定为 1' : '输入整数倍率后显示换算预览';
        return;
      }
      const f = Number(raw);
      if (f <= 0) { previewBox.textContent = '倍率必须大于 0'; return; }
      previewBox.appendChild(el('div', null,
        el('span', { class: 'trd-strong' }, (initial.unit.trim() || '该单位') + ' 1 = ' + f.toLocaleString('zh-CN') + ' ' + baseUnit),
      ));
      previewBox.appendChild(el('div', { class: 'trd-small text-muted' },
        '示例：2 ' + (initial.unit.trim() || '单位') + ' = ' + (2 * f).toLocaleString('zh-CN') + ' ' + baseUnit +
        '；单价按「每 ' + (initial.unit.trim() || '单位') + '」计价，不按瓶价反推乘算。'));
    }
    updatePreview();

    const errBox = {};
    const errFor = (key, msg) => {
      if (errBox[key]) { errBox[key].textContent = msg; errBox[key].hidden = !msg; }
      const inp = inputsByKey[key];
      if (inp) {
        inp.classList.toggle('is-invalid', Boolean(msg));
        if (msg) inp.setAttribute('aria-invalid', 'true');
        else inp.removeAttribute('aria-invalid');
      }
    };
    for (const k of ['unit', 'factor', 'barcode']) errBox[k] = el('div', { class: 'trd-err', id: errIds[k], hidden: true });

    const globalErr = el('div', { class: 'trd-span-all span-2', hidden: true });
    const saveBtn = el('button', { type: 'button', class: 'btn btn-primary', text: isNew ? '添加包装单位' : '保存单位设置' });

    const submit = async () => {
      globalErr.hidden = true;
      for (const k of Object.keys(errBox)) errFor(k, '');
      try {
        const unitName = isBase ? baseUnit : cleanText(initial.unit, '单位名称', 32, { required: true });
        if (!isNew && existing.unit !== unitName) throw Object.assign(new Error('定位单位不可修改'), { field: 'unit' });
        // 前端重复单位校验（重名）
        if (isNew && state.data && state.data.items.some((u) => String(u.unit).toLowerCase() === unitName.toLowerCase())) {
          throw Object.assign(new Error('单位「' + unitName + '」已存在，不可重名；如需调整请直接编辑原包装'), { field: 'unit' });
        }
        const factor = isBase ? 1 : strictPosInt(initial.factor, '倍率', MAX_QTY);
        const barcode = cleanText(initial.barcode, '条码', 64);
        if (barcode && state.data) {
          const dup = state.data.items.find((u) => u.unit !== unitName && u.barcode && String(u.barcode).trim() === barcode);
          if (dup) throw Object.assign(new Error('条码 ' + barcode + ' 已被单位「' + dup.unit + '」使用'), { field: 'barcode' });
        }
        if (unitName === baseUnit && factor !== 1) throw Object.assign(new Error('基础单位倍率必须为 1'), { field: 'factor' });

        const payload = {
          sku: state.sku,
          unit: unitName,
          unit_factor: factor,
          barcode: barcode || null,
          purchase_default: Boolean(initial.purchase_default),
          sale_default: Boolean(initial.sale_default),
          active: isBase ? true : Boolean(initial.active),
          request_id: host.uuid(),
        };
        if (!isNew && existing.revision != null) payload.expected_revision = existing.revision;

        saveBtn.disabled = true;
        saveBtn.textContent = '保存中…';
        unwrapData(await host.action('save_product_unit', payload));
        markDirty(entry, false);
        entry.close(true);
        notify(host, '已保存「' + unitName + '」包装设置');
        await host.refresh();
        await loadUnits({ silent: true });
      } catch (err) {
        saveBtn.disabled = false;
        saveBtn.textContent = isNew ? '添加包装单位' : '保存单位设置';
        let shown = false;
        let firstKey = '';
        const markField = (k, msg) => {
          if (!errBox[k]) return;
          errFor(k, msg);
          shown = true;
          if (!firstKey) firstKey = k;
        };
        if (err && err.field) {
          const map = { 单位名称: 'unit', 倍率: 'factor', 条码: 'barcode' };
          markField(map[err.field] || err.field, err.message);
        }
        const dField = err && err.details && (err.details.field || (Array.isArray(err.details.missing_fields) && err.details.missing_fields[0]));
        if (dField === 'unit_factor' || dField === 'factor') markField('factor', errMessage(err));
        if (dField === 'barcode') markField('barcode', errMessage(err));
        if (dField === 'unit') markField('unit', errMessage(err));
        if (!shown) {
          globalErr.hidden = false;
          globalErr.replaceChildren(fieldErrorBanner(errMessage(err) + (isRevisionConflict(err) ? '（记录已被修改，请关闭后刷新）' : '')));
        } else if (firstKey && inputsByKey[firstKey] && !inputsByKey[firstKey].disabled) {
          inputsByKey[firstKey].focus();
        }
        if (isRevisionConflict(err)) loadUnits({ silent: true });
      }
    };
    saveBtn.addEventListener('click', submit);

    entry = openModal({
      title: isNew ? '新增包装单位' : (isBase ? '编辑基础单位' : '编辑包装单位'),
      subtitle: '商品 SKU：' + state.sku + '（' + ((state.productMeta && state.productMeta.name) || '') + '） · 基础单位：' + baseUnit,
      dirty: () => isDirty,
      onClose: () => { openModalSet.delete(entry); if (entry) markDirty(entry, false); },
      renderBody: (body) => {
        const grid = el('div', { class: 'form-grid' },
          el('div', { class: 'field' },
            el('label', { class: 'trd-label', htmlFor: fieldIds.unit }, '交易单位名称', el('span', { class: 'req', text: '*' })),
            unitInp, errBox.unit,
            !isNew ? el('p', { class: 'field-hint', id: hintIds.unit, text: '单位名称建档后不可改名；如需调整请停用后新建' }) : null,
          ),
          el('div', { class: 'field' },
            el('label', { class: 'trd-label', htmlFor: fieldIds.factor }, '换算倍率（相对 ' + baseUnit + '）', el('span', { class: 'req', text: '*' })),
            factorInp, errBox.factor,
            isBase ? el('p', { class: 'field-hint', id: hintIds.factor, text: '基础单位倍率固定为 1' })
              : el('p', { class: 'field-hint', id: hintIds.factor, text: '填正整数（如 6、24）；已入账的包装修改倍率会被拒绝' }),
          ),
          el('div', { class: 'field span-2' },
            el('label', { class: 'trd-label', htmlFor: fieldIds.barcode, text: '包装条码（可选）' }), barcodeInp, errBox.barcode),
          el('div', { class: 'field span-2', role: 'group', 'aria-label': '默认与启停' },
            el('span', { class: 'trd-label', text: '默认与启停' }),
            el('div', { class: 'trd-switch-row' }, purchaseChk, saleChk, activeChk),
            el('p', { class: 'field-hint', text: '每个方向（采购 / 销售）最多一个默认单位，设置新的默认后原默认自动取消。' }),
          ),
          el('div', { class: 'field span-2' }, previewBox),
          globalErr,
        );
        body.appendChild(grid);
        setTimeout(() => { if (isNew) unitInp.focus(); else factorInp.focus(); }, 30);
      },
      footer: (foot) => {
        foot.append(
          el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => entry.close() }),
          saveBtn,
        );
      },
    });
    if (entry) openModalSet.add(entry);
  }

  function renderBody() {
    if (!bodyEl) return;
    clear(headerEl);
    clear(bodyEl);
    if (newBtn) newBtn.disabled = !state.sku || !state.data;

    // 顶部：选择商品
    if (!skuPicker) {
      skuPicker = new ProductPicker({
        host,
        ariaLabel: '选择商品',
        placeholder: '选择商品（输入 SKU / 名称 / 条码检索）…',
        onChange: (p) => selectSku(p, { force: false }),
      });
    }
    if (state.sku && state.productMeta) {
      skuPicker.setValue({ sku: state.sku, name: state.productMeta.name, unit: currentBaseUnit() });
    }
    headerEl.append(
      el('span', { class: 'trd-picker-label', text: '选择商品' }),
      skuPicker.root,
    );

    if (!state.sku) {
      const quick = quickProducts();
      bodyEl.appendChild(el('div', { class: 'panel' },
        el('div', { class: 'empty-state compact' },
          emptyArt(),
          el('p', { class: 'empty-title', text: '先选择一个商品' }),
          el('p', { class: 'empty-desc', text: '在上方选择商品后，即可为它配置「瓶 / 提 / 箱」等包装换算。' }),
          quick.length ? el('div', { class: 'trd-chips', style: 'margin-top:10px;justify-content:center;' },
            quick.map((p) => el('button', {
              type: 'button', class: 'chip', style: 'cursor:pointer;',
              onClick: () => selectSku(p),
            }, el('span', { class: 'mono trd-strong', text: p.sku }), ' · ' + (p.name || '')))) : null,
        ),
      ));
      return;
    }

    if (state.error && !state.data) {
      bodyEl.appendChild(fieldErrorBanner(state.error, { onRetry: () => loadUnits() }));
      return;
    }

    const d = state.data;
    const baseUnit = currentBaseUnit();
    const stockVal = d && d.stock != null ? d.stock : null;
    const p = state.productMeta || { sku: state.sku, name: '' };
    const packs = (d && d.items ? d.items : []).filter((u) => u.active !== false && Number(u.unit_factor) > 1).sort((a, b) => b.unit_factor - a.unit_factor);

    // 选中商品后的一条信息条
    const stat = (label, value, sub, valueStyle) => el('div', { class: 'stat' },
      el('div', { class: 'stat-label', text: label }),
      el('div', { class: 'stat-value', style: valueStyle || '', text: value }),
      sub ? el('div', { class: 'stat-sub', text: sub }) : null);
    bodyEl.appendChild(el('div', { class: 'stat-strip trd-product-strip' },
      stat('商品', p.name || p.sku, p.sku, 'font-size:var(--fs-14);overflow-wrap:anywhere'),
      stat('基础单位', baseUnit, '倍率固定为 1，不可停用'),
      stat('当前总库存', stockVal != null ? stockVal.toLocaleString('zh-CN') + ' ' + baseUnit : '—', '按最小单位计'),
      stat('折合最大包装', packs.length && stockVal != null
        ? Math.floor(Number(stockVal) / Number(packs[0].unit_factor)) + ' ' + packs[0].unit + ' 余 ' + (Number(stockVal) % Number(packs[0].unit_factor)) + ' ' + baseUnit
        : '—', packs.length ? '按 1 ' + packs[0].unit + ' = ' + packs[0].unit_factor + ' ' + baseUnit : '还没有配置包装单位')));

    if (state.loading && !d) {
      const sk = el('div', { class: 'panel panel-body trd-stack' });
      for (let i = 0; i < 3; i++) sk.appendChild(el('div', { class: 'trd-skeleton', style: 'height:36px;' }));
      bodyEl.appendChild(sk);
      return;
    }

    // 下方：单位列表 + 换算预览
    const items = d ? d.items : [];
    const rows = items.map((u) => {
      const isBase = Boolean(u.is_base || u.unit === baseUnit);
      const key = state.sku + '|' + u.unit;
      return el('tr', null,
        el('td', null,
          el('div', { class: 'trd-row', style: 'gap:6px;' },
            el('span', { class: 'cell-main', text: u.unit }),
            isBase ? el('span', { class: 'tag tag-neutral', text: '基础单位' }) : null)),
        el('td', { class: 'num', text: '1 ' + u.unit + ' = ' + Number(u.unit_factor) + ' ' + baseUnit }),
        el('td', null, u.barcode ? el('span', { class: 'mono', text: u.barcode }) : el('span', { class: 'trd-faint', text: '—' })),
        el('td', null, el('div', { class: 'trd-row', style: 'gap:4px;' },
          u.purchase_default ? el('span', { class: 'tag tag-neutral', text: '采购默认' }) : null,
          u.sale_default ? el('span', { class: 'tag tag-ok', text: '销售默认' }) : null,
          !u.purchase_default && !u.sale_default ? el('span', { class: 'trd-faint', text: '—' }) : null,
        )),
        el('td', null, u.active !== false
          ? el('span', { class: 'tag tag-ok', text: '启用' })
          : el('span', { class: 'tag tag-neutral', text: '停用' })),
        el('td', { class: 'trd-col-actions' },
          el('div', { class: 'row-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '编辑', 'aria-label': '编辑单位 ' + u.unit, onClick: () => openUnitEditor(u) }),
            isBase ? el('span', { class: 'trd-small trd-faint', style: 'padding:0 6px;', text: '不可停用' })
              : el('button', {
                  type: 'button', class: 'btn btn-ghost btn-xs',
                  disabled: state.pendingKey === key,
                  'aria-label': (u.active !== false ? '停用单位 ' : '启用单位 ') + u.unit,
                  text: u.active !== false ? '停用' : '启用',
                  onClick: () => toggleUnit(u),
                }))),
      );
    });

    bodyEl.appendChild(el('div', { class: 'layout-main-aside' },
      el('div', { class: 'panel' },
        el('div', { class: 'panel-head' },
          el('div', null,
            el('h3', { class: 'panel-title', text: '单位列表' }),
            el('p', { class: 'panel-sub', text: '共 ' + items.length + ' 项 · 倍率均直接相对「' + baseUnit + '」' })),
          ),
        items.length ? el('div', { class: 'trd-table-wrap' },
          el('table', { class: 'trd-table data-table' },
            el('thead', null, el('tr', null,
              el('th', { text: '单位名称' }), el('th', { class: 'num', text: '换算倍率' }), el('th', { text: '包装条码' }),
              el('th', { text: '默认方向' }), el('th', { text: '状态' }), el('th', { class: 'trd-col-actions', text: '操作' }))),
            el('tbody', null, rows),
          ),
        ) : el('div', { class: 'panel-body text-muted' }, '暂无单位记录'),
        el('div', { class: 'table-footnote' },
          '未配置的单位开单时会提示单位不匹配，系统不会按名称猜测换算率；包装条码若填写必须全局唯一。'),
      ),
      renderConverter(),
    ));
  }

  function emptyArt() {
    return host && typeof host.emptyArt === 'function' ? host.emptyArt() : el('div', { class: 'trd-empty-icon' }, icon('layers'));
  }

  let newBtn = null;

  function mount(root, params = {}) {
    state.destroyed = false;
    clear(root);
    root.classList.add('trd');

    newBtn = el('button', {
      type: 'button', class: 'btn btn-primary', disabled: true,
      onClick: () => openUnitEditor(null),
    }, icon('plus'), el('span', { text: '新增包装单位' }));
    headerEl = el('div', { class: 'trd-picker-row' });
    bodyEl = el('div', { class: 'trd-stack' });

    root.appendChild(pageHead(host, {
      title: '包装单位',
      desc: '维护商品包装、换算倍率、包装条码与默认交易单位；库存按最小单位记账。',
      actions: [newBtn],
    }));
    root.appendChild(headerEl);
    root.appendChild(bodyEl);
    renderBody();

    if (params && params.sku && state.sku !== String(params.sku)) {
      state.sku = String(params.sku);
      state.productMeta = { sku: state.sku, name: '', unit: '' };
      selectSku({ sku: state.sku, name: params.name || '' }, { force: true });
    } else if (!state.sku) {
      const st = host.getState ? host.getState() : {};
      const first = Array.isArray(st.products) && st.products[0];
      if (first) selectSku(first);
    } else {
      loadUnits({ silent: true });
    }

    const onRefreshed = () => {
      if (state.destroyed || hasDirty()) return;
      if (state.sku) loadUnits({ silent: true });
    };
    window.addEventListener('daju:state-refreshed', onRefreshed);
    state.unsubState = () => window.removeEventListener('daju:state-refreshed', onRefreshed);

    return () => {
      state.destroyed = true;
      openModalSet.forEach((m) => m.forceClose && m.forceClose());
      openModalSet.clear();
      forceCloseAllModals();
      if (skuPicker) skuPicker.destroy();
      skuPicker = null;
      newBtn = null;
      if (state.unsubState) state.unsubState();
      dirtySet.clear();
    };
  }
  return { mount, hasDirty };
}
