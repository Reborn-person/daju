/* 所有过账从这里提交一次。几何草稿和库存快照保持独立。 */
'use strict';
window.createWarehouseOrders = function ({ host, el, yuanToCents, openModal, closeModal, docKindLabel, showFormError, closeNewMenu }) {
  const $ = id => document.getElementById(id);
  const fields = $('orderFields'), submit = $('docSubmitBtn');
  const labels = { purchase: '确认入库并记账', sale: '确认出库并记账', transfer: '确认调拨', stocktake: '确认盘点', sale_return: '确认销退入库', purchase_return: '确认采退出库' };
  const option = (value, text) => el('option', { value, text });
  const button = (text, onclick) => el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text, onclick });
  function field(label, input, cls = '') {
    input.setAttribute('aria-label', label);
    const block = el('label', { class: 'field ' + cls }, el('span', { text: label }), input);
    return block;
  }
  const input = (attrs = {}) => el('input', { autocomplete: 'off', ...attrs });
  const action = async (name, args) => (await host.action(name, args)).data;
  const centsLabel = n => host.formatMoney(n);
  const key = (loc, sku) => JSON.stringify([loc, sku]);
  let draft = null;

  function canClose() {
    if (draft?.saving) return false;
    if (draft?.uncertain && !confirm('上次提交结果未知。关闭后请先核对单据中心，不要重复开单。确定关闭？')) return false;
    draft = null;
    return true;
  }

  async function open(kind, prefill = {}) {
    if (!(kind in labels) || draft?.saving) return;
    closeNewMenu();
    const state = host.getState();
    const multi = state.modules?.includes('warehouse');
    const trade = state.modules?.includes('trade');
    const isReturn = kind.endsWith('_return');
    const ref = prefill.original;
    if (isReturn && !ref) return host.toast('请从购销原单发起退货。', true);
    if (!multi && !['purchase', 'sale'].includes(kind)) return host.toast('请先重启新版仓库服务。', true);
    const d = draft = { kind, state, multi, trade, ref, isReturn, saving: false, requestId: host.uuid(), rows: [], maps: new Map() };
    $('docModalTitle').textContent = docKindLabel(kind) + '单';
    $('docModalSub').textContent = isReturn ? '关联原单 ' + ref.id + ' · 只填写本次要退的数量' : kind === 'stocktake' ? '按基础单位填写实盘数，空白不等于零。' : kind === 'transfer' ? '从指定库位移出并同步入库，全仓总量不变。' : '按交易单位计价，所有明细一起入账。';
    $('docFormError').hidden = true;
    fields.disabled = false;
    fields.replaceChildren(el('p', { class: 'field-hint', text: '正在读取库存…' }));
    submit.textContent = labels[kind];
    submit.disabled = true;
    $('orderTotal').textContent = '';
    openModal('docModal');
    try {
      if (!state.products.length) throw new Error('账本还没有商品，请先关闭此窗口并点击「商品建档」。');
      const warehouses = multi ? (await action('list_warehouses', { active: true })).items : [{ id: '', name: '本地库存' }];
      if (draft !== d) return;
      if (!warehouses.length) throw new Error('没有启用中的仓库。请先到仓库平面图新建或启用仓库。');
      d.warehouses = warehouses;
      build(d, prefill);
    } catch (err) {
      if (draft !== d) return;
      fields.replaceChildren(button('重新读取', () => open(kind, prefill)));
      showFormError('docFormError', err.message);
    }
  }

  function build(d, prefill) {
    const { kind, multi, trade, ref, isReturn, warehouses } = d;
    const selectWarehouse = () => el('select', null, warehouses.map(w => option(w.id, `${w.name} · ${w.code}`)));
    const from = selectWarehouse(), to = selectWarehouse();
    const initial = prefill.warehouse_id || ref?.warehouse_id || 'WH-DEFAULT';
    if (warehouses.some(w => w.id === initial)) from.value = initial;
    to.value = warehouses.find(w => w.id !== from.value)?.id || from.value;
    const top = el('div', { class: 'order-top' });
    if (multi) top.append(field(kind === 'transfer' ? '调出仓库' : '仓库', from));
    if (kind === 'transfer') top.append(field('调入仓库', to));
    const partner = input({ placeholder: '可选，输入名称', maxlength: 200 });
    const partnerList = el('select', null, option('', '临时往来单位'));
    if (kind === 'purchase' || kind === 'sale') {
      const label = kind === 'sale' ? '客户' : '供应商';
      if (trade) {
        top.append(field(label + '档案', partnerList));
        d.loadingPartners = true;
        action('list_partners', { kind: kind === 'sale' ? 'customer' : 'supplier', active: true }).then(data => {
          if (draft !== d) return;
          for (const p of data.items) partnerList.append(option(p.id, `${p.name} · ${p.code}`));
        }).catch(err => {
          if (draft === d) showFormError('docFormError', `${label}档案读取失败：${err.message}。请重新开单。`);
          d.partnerError = true;
        }).finally(() => { d.loadingPartners = false; update(d); });
      }
      top.append(field(label + '名称（可选）', partner));
    }
    const note = input({ maxlength: 500, placeholder: kind === 'stocktake' ? '例如：复核破损、账实差异' : '可选' });
    const rows = el('div', { class: 'order-lines' });
    const add = button('＋ 添加商品', () => addLine(d));
    const reload = button('重新读取余额', () => { d.maps.clear(); resetLocations(); });
    const controls = el('div', { class: 'order-controls' }, multi && !isReturn && add, multi && reload);
    Object.assign(d, { from, to, partner, partnerList, note, rowsRoot: rows, add });
    fields.replaceChildren(top, rows, controls, field(kind === 'stocktake' ? '盘点原因' : '备注', note));
    function resetLocations() {
      for (const row of d.rows) {
        if (kind === 'stocktake') row.qty.value = '';
        loadLocations(d, row, row.loc.value, row.target.value);
      }
    }
    from.onchange = to.onchange = resetLocations;
    partner.oninput = () => {
      for (const row of d.rows) if (row.mode.value === 'auto') scheduleQuote(d, row);
    };
    partnerList.onchange = () => {
      partner.closest('label').hidden = !!partnerList.value;
      for (const row of d.rows) scheduleQuote(d, row);
    };
    if (isReturn) {
      const returned = new Map();
      for (const doc of d.state.documents) {
        if (doc.ref_document_id !== ref.id) continue;
        for (const ln of doc.lines || []) returned.set(ln.ref_line_no, (returned.get(ln.ref_line_no) || 0) + ln.quantity);
      }
      for (const line of ref.lines || [ref]) {
        const available = line.quantity - (returned.get(line.line_no) || 0);
        if (available > 0) addLine(d, { ...line, available });
      }
      if (!d.rows.length) showFormError('docFormError', '这张单据已全部退完。');
    } else {
      addLine(d, prefill);
    }
  }

  function addLine(d, seed = {}) {
    const { kind, state, isReturn, multi, trade } = d;
    const isCount = kind === 'stocktake', transfer = kind === 'transfer';
    const sku = el('select');
    const search = input({ type: 'search', placeholder: '输入名称、品牌、SKU 或条码', 'aria-label': '筛选开单商品' });
    function fillProducts(query, current) {
      const matches = state.products.filter(p => !query || [p.sku, p.name, p.barcode, p.brand, p.spec]
        .some(v => String(v || '').toLowerCase().includes(query)));
      const subset = matches.slice(0, 120);
      const selected = matches.find(p => p.sku === current);
      if (selected && !subset.includes(selected)) subset.unshift(selected);
      const opts = subset.map(p => option(p.sku, [p.name, p.spec, p.unit, p.sku].filter(Boolean).join(' · ')));
      if (isReturn) {
        sku.replaceChildren(option(seed.sku, `${seed.name} · ${seed.sku}`));
        return;
      }
      if (!matches.length || matches.length > 1 && !selected) {
        opts.unshift(option('', matches.length ? `找到 ${matches.length} 项，请选择商品` : '没有匹配的商品'));
      }
      sku.replaceChildren(...opts);
      if (selected) sku.value = selected.sku;
    }
    fillProducts('', seed.sku || (state.products.length < 120 ? state.products[0]?.sku : null));
    const unit = el('select');
    const loc = el('select'), target = el('select');
    const qty = input({ type: 'number', min: isReturn || isCount ? 0 : 1, max: seed.available ?? 1000000000, step: 1, inputMode: 'numeric', value: isReturn ? '0' : isCount ? '' : '1' });
    const price = input({ type: 'text', inputMode: 'decimal', placeholder: '0.00', value: isReturn ? (seed.unit_price_cents / 100).toFixed(2) : seed.price || '' });
    const mode = el('select', null, option('manual', '手工单价'), option('auto', '按价表取价'));
    const status = el('div', { class: 'row-info' });
    const remove = button('移除', () => {
      if (d.rows.length === 1) return;
      clearTimeout(row.timer);
      d.rows.splice(d.rows.indexOf(row), 1);
      block.remove(); update(d);
    });
    const block = el('section', { class: 'order-row' });
    const title = el('strong');
    const cell = el('div', { class: 'order-grid' }, field('选择商品', sku, 'wide'),
      multi && field(transfer ? '调出库位' : '库位', loc, 'wide'), transfer && field('调入库位', target, 'wide'),
      field(isCount ? '实盘数' : isReturn ? `退货数（最多 ${seed.available}）` : '数量', qty), field('单位', unit),
      trade && kind === 'sale' && field('取价方式', mode),
      !isCount && !transfer && field('单价（元 / 单位）', price, 'wide'));
    if (!isReturn && state.products.length > 12) {
      cell.firstElementChild.insertBefore(search, sku);
      search.oninput = () => {
        const before = sku.value;
        fillProducts(search.value.trim().toLowerCase(), before);
        if (before !== sku.value) sku.onchange();
      };
      search.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); sku.focus(); } };
    }
    block.append(el('div', { class: 'order-row-title' }, title, !isReturn && multi && remove), cell, status);
    d.rowsRoot.append(block);
    const row = { seed, sku, unit, loc, target, qty, price, mode, status, title, remove, factors: new Map(), busy: true };
    d.rows.push(row);
    sku.disabled = isReturn;
    price.readOnly = isReturn;
    sku.onchange = () => {
      price.value = '';
      if (isCount) qty.value = '';
      loadUnits(d, row);
    };
    loc.onchange = () => { if (isCount) qty.value = ''; update(d); };
    target.onchange = () => update(d);
    unit.onchange = () => { price.value = ''; scheduleQuote(d, row); };
    qty.oninput = mode.onchange = () => scheduleQuote(d, row);
    price.oninput = () => update(d);
    if (trade && kind === 'sale' && !seed.price) mode.value = 'auto';
    loadLocations(d, row, seed.location_id);
    loadUnits(d, row);
  }

  function mapFor(d, id) {
    if (!d.multi) return Promise.resolve({ locations: [], stocks: [] });
    if (!d.maps.has(id)) d.maps.set(id, action('get_warehouse_map', { warehouse_id: id }));
    return d.maps.get(id);
  }

  function fillLocations(select, map, preferred) {
    const byId = new Map(map.locations.map(loc => [loc.id, loc]));
    const allowed = map.locations.filter(loc => {
      if (!['bin', 'staging'].includes(loc.object_type)) return false;
      for (let parent = loc; parent; parent = byId.get(parent.parent_id)) if (!parent.active) return false;
      return true;
    });
    const wh = map.warehouse;
    select.replaceChildren(option('', '请选择库位'), ...allowed.map(l => option(l.id, `${l.code} · ${l.name}`)));
    const wanted = preferred || (!wh.fine_management && wh.default_location_id);
    if (allowed.some(l => l.id === wanted)) select.value = wanted;
  }

  async function loadLocations(d, row, locId, targetId) {
    const token = row.locationToken = Symbol();
    row.busy = true; row.mapError = ''; update(d);
    try {
      const [map, other] = await Promise.all([mapFor(d, d.from.value), d.kind === 'transfer' ? mapFor(d, d.to.value) : null]);
      if (token !== row.locationToken || d !== draft) return;
      row.map = map; row.other = other;
      if (d.multi) fillLocations(row.loc, map, locId);
      if (other) fillLocations(row.target, other, targetId);
    } catch (err) {
      row.mapError = err.message;
    } finally {
      if (token === row.locationToken) { row.busy = false; update(d); }
    }
  }

  async function loadUnits(d, row) {
    const token = row.unitToken = Symbol();
    const product = d.state.products.find(p => p.sku === row.sku.value);
    row.product = product;
    clearTimeout(row.timer);
    row.quoteToken = Symbol(); row.quote = null; row.quoteError = ''; row.quoting = false;
    row.loadingUnit = false;
    if (!product) {
      row.unit.replaceChildren(); row.factors.clear(); row.unitError = '';
      update(d);
      return;
    }
    const base = d.isReturn ? row.seed.unit : product.unit;
    row.unit.replaceChildren(option(base, base));
    row.factors = new Map([[base, row.seed.unit_factor || 1]]);
    row.unit.disabled = true;
    row.unitError = '';
    if (d.trade && !d.isReturn && d.kind !== 'stocktake') {
      row.loadingUnit = true; update(d);
      try {
        const opts = await action('get_trade_options', { sku: product.sku, kind: d.kind === 'purchase' ? 'purchase' : 'sale' });
        if (draft !== d || token !== row.unitToken) return;
        for (const u of opts.units || []) {
          if (row.factors.has(u.unit)) continue;
          row.factors.set(u.unit, u.unit_factor);
          row.unit.append(option(u.unit, u.unit));
        }
        if (row.factors.has(opts.default_unit)) row.unit.value = opts.default_unit;
        if (row.factors.has(row.seed.unit) && row.seed.sku === row.sku.value) row.unit.value = row.seed.unit;
        row.unit.disabled = row.factors.size < 2;
      } catch (err) {
        if (token === row.unitToken) row.unitError = err.message;
      } finally { if (token === row.unitToken) row.loadingUnit = false; }
    }
    if (token === row.unitToken) scheduleQuote(d, row);
  }

  function scheduleQuote(d, row) {
    clearTimeout(row.timer);
    const token = row.quoteToken = Symbol();
    row.quote = null; row.quoteError = ''; row.quoting = false;
    if (row.mode.value === 'auto' && row.product && !row.loadingUnit) {
      row.price.readOnly = true; row.price.value = '';
      if (Number(row.qty.value) > 0 && Number.isInteger(Number(row.qty.value))) {
        row.quoting = true;
        row.timer = setTimeout(async () => {
          try {
            if (draft !== d || token !== row.quoteToken || row.loadingUnit) return;
            const args = { sku: row.sku.value, quantity: Number(row.qty.value), unit: row.unit.value };
            if (d.partnerList.value) args.partner_id = d.partnerList.value;
            else if (d.partner.value.trim()) args.partner = d.partner.value.trim();
            const quote = await action('resolve_price', args);
            if (d !== draft || row.quoteToken !== token || row.loadingUnit) return;
            row.quote = quote; row.price.value = (quote.unit_price_cents / 100).toFixed(2);
          } catch (err) {
            if (row.quoteToken === token) row.quoteError = err.message + (err.code === 'PRICE_NOT_FOUND' ? ' 可切换为「手工单价」后填写确认价格。' : '');
          } finally {
            if (row.quoteToken === token) { row.quoting = false; update(d); }
          }
        }, 200);
      }
    } else if (!d.isReturn) row.price.readOnly = false;
    update(d);
  }

  // 用本次开单读取的余额和版本预览，避免后台同步替换实盘基准。
  function update(d) {
    if (d !== draft || !d.rowsRoot) return;
    const { kind, from, to, isReturn } = d;
    const isCount = kind === 'stocktake', transfer = kind === 'transfer';
    let total = 0, valid = true;
    const lines = [], projected = new Map();
    d.rows.forEach((row, i) => {
      const sku = row.sku.value, loc = row.loc.value, qty = Number(row.qty.value);
      const unit = row.unit.value, factor = row.factors.get(unit);
      const product = row.product;
      row.title.textContent = isReturn ? `原单第 ${row.seed.line_no} 行` : `明细 ${i + 1}`;
      row.remove.disabled = d.rows.length <= 1;
      const warn = (msg, invalid = true) => {
        row.status.classList.toggle('text-red', invalid);
        row.status.textContent = msg;
        valid = false;
      };
      if (row.busy || row.loadingUnit || row.quoting) return warn('正在核对库存和价格…', false);
      if (!row.sku.value) return warn('请先搜索并选择具体商品与包装。', false);
      if (row.mapError || row.unitError || row.quoteError) return warn(row.mapError || row.unitError || row.quoteError);
      if (!product || !factor || !row.map) return warn('请确认商品和单位。');
      if (d.multi && !loc) return warn('请选择库位。', false);
      const record = row.map.stocks.find(s => s.location_id === loc && s.sku === sku);
      const book = d.multi ? record?.qty_base ?? 0 : product.stock;
      const before = projected.get(key(loc, sku)) ?? book;
      if (!row.qty.value || !Number.isSafeInteger(qty) || qty < (isCount || isReturn ? 0 : 1) || qty > 1000000000) {
        return warn(`该位账面 ${book} ${product.unit}，请填写${isCount ? '实盘数' : '正整数数量'}。`, false);
      }
      if (isReturn && qty > row.seed.available) return warn('退货数量超过原单可退余量。');
      const amount = qty * factor;
      if (!Number.isSafeInteger(amount)) return warn('换算数量过大。');
      const after = isCount ? qty : before + (kind === 'purchase' || kind === 'sale_return' ? amount : -amount);
      const info = [`${d.multi ? '该位' : '现存'} ${before} → ${after} ${product.unit}`];
      if (factor !== 1) info.push(`${qty} ${unit} × ${factor} = ${amount} ${product.unit}`);
      if (after < 0) return warn(`库存不足：该位可用 ${before} ${product.unit}，需 ${amount} ${product.unit}。`);
      const line = { sku, unit, quantity: qty, location_id: loc };
      if (isCount) {
        if (projected.has(key(loc, sku))) return warn('同一库位与商品只能盘点一次。');
        info.push('差异 ' + (qty - book));
        lines.push({ sku, location_id: loc, counted_quantity: qty, expected_revision: record?.revision ?? 0, reason: d.note.value.trim() });
      } else if (transfer) {
        const target = row.target.value;
        if (!target || loc === target) return warn('请选择不同的调入库位。', false);
        const current = projected.get(key(target, sku)) ?? row.other.stocks.find(s => s.location_id === target && s.sku === sku)?.qty_base ?? 0;
        info.push(`调入位 ${current} → ${current + amount} ${product.unit}`);
        projected.set(key(target, sku), current + amount);
        lines.push({ sku, unit, quantity: qty, from_warehouse_id: from.value, from_location_id: loc, to_warehouse_id: to.value, to_location_id: target });
      } else {
        let price;
        try { price = yuanToCents(row.price.value); } catch (_) { return warn(`${before} ${product.unit} 在库 · 请填写单价，最多两位小数。`, false); }
        if (price <= 0 || !Number.isSafeInteger(total + price * qty)) return warn('请核对单价或拆分超大单据。');
        total += price * qty;
        info.push('小计 ' + centsLabel(price * qty));
        if (isReturn) {
          if (qty > 0) lines.push({ ...line, ref_line_no: row.seed.line_no, warehouse_id: from.value });
        } else if (row.mode.value === 'auto') {
          if (!row.quote?.quote_ref) return warn('请重新获取报价。');
          const labels = { standard: '标准售价', customer: '客户专价', group: '客户组价', discount: '折扣价', special: '已批准特批' };
          info.push(row.quote.explanation || `报价来源：${labels[row.quote.price_source] || '按价表取价'}`);
          lines.push({ ...line, price_mode: 'auto', quote_ref: row.quote.quote_ref });
        } else lines.push({ ...line, unit_price_cents: price });
      }
      projected.set(key(loc, sku), after);
      row.status.classList.remove('text-red');
      row.status.textContent = info.join('　·　');
    });
    $('orderTotal').textContent = isCount || transfer ? `${lines.length} 行 · 不计购销金额` : `${lines.length} 行 · ${centsLabel(total)}`;
    d.add.disabled = d.rows.length >= 200;
    submit.disabled = !valid || !lines.length || d.saving || !!d.loadingPartners || !!d.partnerError;
    if (submit.disabled) return null;
    const args = { request_id: d.requestId, lines, note: d.note.value.trim() };
    if (!transfer && d.multi) args.warehouse_id = from.value;
    if (isReturn) { args.ref_document_id = d.ref.id; args.kind = kind; }
    else if (!transfer && !isCount) {
      if (d.partnerList.value) args.partner_id = d.partnerList.value;
      else if (d.partner.value.trim()) args.partner = d.partner.value.trim();
    }
    if (!d.multi) {
      Object.assign(args, lines[0]); delete args.lines; delete args.location_id;
    }
    return { name: transfer ? 'transfer_stock' : isReturn ? 'return_goods' : kind, args };
  }

  $('docForm').addEventListener('submit', async e => {
    e.preventDefault();
    const d = draft;
    if (!d || d.saving) return;
    const payload = d.uncertain || update(d);
    if (!payload) return;
    $('docFormError').hidden = true;
    fields.disabled = true; submit.disabled = true; d.saving = true;
    submit.textContent = '正在提交…';
    try {
      const res = await host.action(payload.name, payload.args);
      d.uncertain = null; d.saving = false;
      closeModal('docModal');
      await host.refresh();
      host.toast(`${docKindLabel(d.kind)}${res.replayed ? '已记账，未重复提交' : '成功'} · ${res.data.id}`);
      host.openDocument(res.data.id);
    } catch (err) {
      d.saving = false;
      const rejected = err.httpStatus >= 400 && err.httpStatus < 500;
      d.uncertain = rejected ? null : payload;
      fields.disabled = !rejected; submit.disabled = false;
      submit.textContent = rejected ? labels[d.kind] : '重试原单';
      if (rejected) d.requestId = host.uuid();
      if (err.code === 'PRICE_CHANGED') d.rows.forEach(row => scheduleQuote(d, row));
      if (err.code === 'STOCK_CHANGED') submit.disabled = true;
      showFormError('docFormError', err.message + (rejected ? '' : '。结果未知，请核对单号或按原请求重试。'));
    }
  });
  return { open, canClose };
};
