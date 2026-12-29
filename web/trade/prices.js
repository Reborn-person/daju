/* 大橘进销存 — 价格工作台与报价试算
 * 契约动作：list_price_lists / save_price_list / review_special_price / get_trade_options / resolve_price
 * 约束：UI 不实现取价算法，报价试算完全由 resolve_price 服务端结果驱动；
 *       所有写操作携带 request_id: host.uuid()，成功后 host.refresh()；
 *       编辑携带 expected_revision，未保存草稿不被后台同步覆盖。
 */
import {
  el, clear, icon, debounce, todayStr, fmtDateTime, fmtMoney, parseYuanToCents, centsToYuanInput,
  strictPosInt, strictIntBps, isValidDateStr, cleanText, unwrapData, errMessage, isRevisionConflict,
  notify, openModal, confirmDialog, forceCloseAllModals, renderPager, paginateLocal, fieldErrorBanner, ProductPicker,
  priceSourceLabel, MAX_CENTS,
} from './common.js';

// 单价显示去掉小数尾零：18.85 → 18.85，18.80 → 18.8，18.00 → 18
function fmtPriceYuan(host, cents, opts) {
  const s = fmtMoney(host, cents, opts);
  return typeof s === 'string' && s.indexOf('.') >= 0 ? s.replace(/0+$/, '').replace(/\.$/, '') : s;
}

// 四个价表用下划线标签页切换；报价试算是页头切换的独立视图（不是标签页）
const KIND_TABS = [
  { key: 'standard', label: '标准售价' },
  { key: 'customer', label: '客户价格表' },
  { key: 'special', label: '特批价格表' },
  { key: 'discount', label: '折扣价格表' },
];
const KIND_HINTS = {
  standard: '全店统一基准价；按交易单位或基础单位维护。',
  customer: '指定客户或客户组的专价，优先于标准售价。',
  special: '固定特批单价：草稿 → 待审核 → 已批准 / 已驳回；批准且有效期内生效，不再叠加折扣。',
  discount: '按应收比例 discount_bps 计（九折 = 9000，八五折 = 8500）。',
  quote: '按客户、商品、包装和数量试算成交价；取价逻辑由服务端执行。',
};

const STATUS_META = {
  draft: { label: '草稿', cls: 'tag-neutral' },
  pending: { label: '待审核', cls: 'tag-amber' },
  approved: { label: '已批准', cls: 'tag-ok' },
  rejected: { label: '已驳回', cls: 'tag-low' },
  revoked: { label: '已撤销', cls: 'tag-neutral' },
};

const DRAFT_STORAGE_KEY = 'daju.trade.priceDrafts.v1';

function bpsLabel(bps) {
  if (bps == null || bps === '') return '—';
  const n = Number(bps);
  if (!Number.isFinite(n)) return String(bps);
  if (n === 10000) return '10000 bps（不打折 / 100%）';
  const zhe = n / 1000;
  const zheText = Number.isInteger(zhe) ? String(zhe) : String(Math.round(zhe * 100) / 100);
  return n + ' bps（' + zheText + ' 折，应收 ' + (n / 100) + '%）';
}

function cleanRulesForSave(rules, kind) {
  return (rules || []).map((r) => {
    const base = {
      sku: String(r.sku || '').trim(),
      unit: String(r.unit || '').trim(),
      min_base_quantity: Number(r.min_base_quantity != null ? r.min_base_quantity : 1),
    };
    if (kind === 'discount') base.discount_bps = Number(r.discount_bps);
    else base.unit_price_cents = Number(r.unit_price_cents);
    return base;
  });
}

export function createPricesView(host, { onDirtyChange } = {}) {
  const state = {
    destroyed: false,
    tab: 'standard', // standard | customer | special | discount | quote
    query: '',
    activeFilter: '',
    scopeFilter: '', // customer: group / partner / general
    statusFilter: '', // special: draft / pending / approved / rejected / revoked
    items: [],
    loading: false,
    error: '',
    page: 1,
    pageSize: 20,
    listSeq: 0,
    partners: [], // customer 档案缓存（用于专价名称与选择）
    partnersLoaded: false,
    partnerMap: new Map(),
    groupSuggestions: [],
    unsubState: null,
    quotePrefill: {},
  };

  const dirtySet = new Set();
  const markDirty = (entry, on = true) => {
    if (on) dirtySet.add(entry); else dirtySet.delete(entry);
    if (onDirtyChange) onDirtyChange(dirtySet.size > 0);
  };
  const hasDirty = () => dirtySet.size > 0;

  async function ensurePartners(force = false) {
    if (state.partnersLoaded && !force) return;
    try {
      const res = unwrapData(await host.action('list_partners', { kind: 'customer' }));
      const items = Array.isArray(res.items) ? res.items : [];
      state.partners = items;
      state.partnerMap = new Map(items.map((p) => [String(p.id), p]));
      const groups = new Set();
      items.forEach((p) => { if (p.price_group) groups.add(p.price_group); });
      state.items.forEach((pl) => { if (pl.price_group) groups.add(pl.price_group); });
      state.groupSuggestions = Array.from(groups).sort();
      state.partnersLoaded = true;
    } catch (_) {
      // 伙伴名称解析失败不阻塞价格表主列表；编辑器内会展示 ID 并允许重试
    }
  }

  async function loadLists({ silent = false } = {}) {
    if (!silent) { state.loading = true; state.error = ''; renderList(); }
    const seq = ++state.listSeq;
    try {
      const args = {};
      if (state.tab !== 'quote') args.kind = state.tab;
      if (state.query.trim()) args.query = state.query.trim();
      if (state.activeFilter !== '') args.active = state.activeFilter === 'true';
      if (state.tab !== 'quote') {
        const res = unwrapData(await host.action('list_price_lists', args));
        if (state.destroyed || seq !== state.listSeq) return;
        const items = Array.isArray(res.items) ? res.items : [];
        state.items = items.filter((p) => !p.kind || p.kind === state.tab);
      }
      state.loading = false;
      state.error = '';
      ensurePartners().then(() => { if (!state.destroyed) renderList(); });
      renderList();
    } catch (err) {
      if (state.destroyed || seq !== state.listSeq) return;
      state.loading = false;
      state.error = errMessage(err);
      renderList();
    }
  }

  function filteredItems() {
    let list = state.items.slice();
    const q = state.query.trim().toLowerCase();
    if (q) {
      list = list.filter((p) => {
        const partner = p.partner_id ? state.partnerMap.get(String(p.partner_id)) : null;
        return [p.code, p.name, p.price_group, p.id, partner && partner.name, partner && partner.code]
          .some((v) => String(v || '').toLowerCase().includes(q)) ||
          (Array.isArray(p.rules) && p.rules.some((r) => String(r.sku || '').toLowerCase().includes(q)));
      });
    }
    if (state.activeFilter !== '') {
      const want = state.activeFilter === 'true';
      list = list.filter((p) => (p.active !== false) === want);
    }
    if (state.tab === 'customer' && state.scopeFilter) {
      list = list.filter((p) => {
        const s = p.partner_id ? 'partner' : (p.price_group ? 'group' : 'general');
        return s === state.scopeFilter;
      });
    }
    if (state.tab === 'special' && state.statusFilter) {
      list = list.filter((p) => String(p.status || 'draft') === state.statusFilter);
    }
    return list;
  }

  function scopeBadge(p) {
    if (p.kind === 'standard') return el('span', { class: 'tag tag-neutral' }, '全店通用');
    if (p.partner_id) {
      const pt = state.partnerMap.get(String(p.partner_id));
      const label = pt ? (pt.code + ' · ' + pt.name) : ('客户 #' + String(p.partner_id));
      return el('span', { class: 'tag tag-neutral', title: '指定客户 partner_id=' + p.partner_id, text: '客户专价：' + label });
    }
    if (p.price_group) return el('span', { class: 'tag tag-neutral', title: 'price_group', text: '客户组：' + p.price_group });
    return el('span', { class: 'tag tag-neutral', text: p.kind === 'discount' ? '通用折扣' : '全部客户' });
  }

  function validityBadge(p) {
    const today = todayStr();
    if (p.valid_to && p.valid_to < today) return el('span', { class: 'tag', text: '已过期' });
    if (p.valid_from && p.valid_from > today) return el('span', { class: 'tag tag-amber', text: '未生效' });
    return el('span', { class: 'tag tag-ok', text: '有效期内' });
  }

  async function toggleListActive(p) {
    const next = !(p.active !== false);
    if (!next) {
      const ok = await confirmDialog({
        title: '停用价表：' + (p.name || p.code),
        message: '停用后该价格表内规则不再参与新单取价，历史单据快照不受影响。确认停用？',
        confirmText: '确认停用', danger: true,
      });
      if (!ok) return;
    }
    try {
      const args = {
        id: p.id,
        kind: p.kind,
        code: p.code,
        name: p.name,
        valid_from: p.valid_from,
        valid_to: p.valid_to || null,
        active: next,
        rules: cleanRulesForSave(p.rules, p.kind),
        request_id: host.uuid(),
      };
      if (p.partner_id) args.partner_id = p.partner_id;
      if (p.price_group) args.price_group = p.price_group;
      if (p.reason) args.reason = p.reason;
      if (p.revision != null) args.expected_revision = p.revision;
      unwrapData(await host.action('save_price_list', args));
      notify(host, '已' + (next ? '启用' : '停用') + '「' + p.name + '」');
      await host.refresh();
      await loadLists({ silent: true });
    } catch (err) {
      notify(host, errMessage(err), true);
      if (isRevisionConflict(err)) loadLists({ silent: true });
    }
  }

  // ---------------- 价表编辑弹窗（新建 / 编辑 / 复制草稿） ----------------
  let editorModalRef = null;
  function openPriceEditor({ existing = null, copyAsNew = false, seedFromHistory = null, restoreDraft = false, initialTabKind = null } = {}) {
    const kind = existing ? existing.kind : (seedFromHistory && seedFromHistory.kind ? seedFromHistory.kind : (initialTabKind || state.tab));
    const source = seedFromHistory || existing;
    const isNew = !existing || copyAsNew || restoreDraft;
    const isSpecial = kind === 'special';
    const isDiscount = kind === 'discount';
    const formUid = 'trd-price-' + Math.random().toString(36).slice(2, 8);

    const today = todayStr();
    const nextCopyCode = () => {
      const base = source && source.code ? String(source.code) : kind.slice(0, 2).toUpperCase() + '-';
      const cleanBase = base.replace(/-COPY\d*$/i, '').slice(0, 40);
      let candidate = cleanBase + '-COPY';
      while (candidate.length > 56) candidate = candidate.slice(0, -1);
      return candidate;
    };
    const codeVal = !source || !source.code ? '' : (restoreDraft ? String(source.code) : (copyAsNew || seedFromHistory ? nextCopyCode() : String(source.code)));

    const model = {
      id: isNew ? null : (source && source.id),
      kind,
      code: isNew && !source ? '' : codeVal,
      name: !source || !source.name ? '' : (restoreDraft ? String(source.name) : (isNew ? String(source.name) + '（副本）' : String(source.name))),
      scope: source && source.price_group && !isSpecial ? 'group' : (source?.partner_id || isSpecial || kind === 'customer' ? 'partner' : 'general'),
      partner_id: source && source.partner_id ? String(source.partner_id) : '',
      price_group: source && source.price_group ? String(source.price_group) : '',
      valid_from: source && source.valid_from ? String(source.valid_from) : today,
      valid_to: source && source.valid_to ? String(source.valid_to) : '',
      active: isNew ? true : (source ? source.active !== false : true),
      reason: source && source.reason ? String(source.reason || '') : '',
      revision: (!isNew && source && source.revision != null) ? source.revision : null,
      rules: Array.isArray(source && source.rules) && source.rules.length
        ? source.rules.map((r) => ({
            sku: String(r.sku || ''),
            name: String(r.name || ''),
            unit: String(r.unit || ''),
            min_base_quantity: r.min_base_quantity != null ? String(r.min_base_quantity) : '1',
            unit_price: isDiscount ? '' : centsToYuanInput(r.unit_price_cents),
            discount_bps: isDiscount && r.discount_bps != null ? String(r.discount_bps) : (isDiscount ? '9000' : ''),
            unitChoices: [],
            _pid: null,
            _rowErr: {},
          }))
        : [blankRule()],
    };

    function blankRule() {
      return { sku: '', name: '', unit: '', min_base_quantity: '1', unit_price: '', discount_bps: isDiscount ? '9000' : '', unitChoices: [], _pid: null, _rowErr: {} };
    }

    // 补充商品名称信息（从宿主商品快照映射）
    const st = host.getState ? (host.getState() || {}) : {};
    const prodBySku = new Map((Array.isArray(st.products) ? st.products : []).map((p) => [String(p.sku), p]));
    model.rules.forEach((r) => { if (!r.name && prodBySku.has(r.sku)) r.name = prodBySku.get(r.sku).name || ''; });

    let isDirty = false;
    let entry = null;
    let saving = false;
    const touch = () => { isDirty = true; persistDraftBackup(); if (entry) markDirty(entry, true); };

    // 草稿防丢备份（sessionStorage）：页面意外刷新后可恢复，保存成功即清除
    const backupKey = model.id ? (DRAFT_STORAGE_KEY + '.' + model.id) : (DRAFT_STORAGE_KEY + '.new.' + kind);
    function persistDraftBackup() {
      try {
        sessionStorage.setItem(backupKey, JSON.stringify({ savedAt: Date.now(), model }));
      } catch (_) { /* quota / private mode */ }
    }
    function clearDraftBackup() {
      try { sessionStorage.removeItem(backupKey); } catch (_) { /* ignore */ }
    }

    const ruleRowsEl = el('div');
    const ruleSummaryEl = el('div', { class: 'trd-small text-muted' });
    const globalErrEl = el('div', { class: 'trd-span-all span-2', hidden: true });

    // 头部输入控件
    const mkInput = (key, label, opts = {}) => {
      const inputId = formUid + '-' + key;
      const errId = inputId + '-err';
      const hintId = opts.hint ? inputId + '-hint' : '';
      const err = el('div', { class: 'trd-err', id: errId, hidden: true });
      const inp = el('input', {
        type: opts.type || 'text',
        id: inputId,
        class: 'input' + (opts.mono ? ' mono' : ''),
        placeholder: opts.placeholder || '',
        value: model[key],
        maxlength: opts.maxlength ? String(opts.maxlength) : null,
        disabled: Boolean(opts.disabled),
        'aria-describedby': [hintId, errId].filter(Boolean).join(' '),
        onInput: (e) => {
          model[key] = e.target.value;
          touch();
          err.textContent = '';
          err.hidden = true;
          inp.classList.remove('is-invalid');
          inp.removeAttribute('aria-invalid');
        },
      });
      return { err, inp, errId, hintId, wrap: el('div', { class: 'field' + (opts.span ? ' span-2' : '') },
        el('label', { class: 'trd-label', htmlFor: inputId }, label, opts.required ? el('span', { class: 'req', text: '*' }) : null),
        inp,
        opts.hint ? el('div', { class: 'field-hint', id: hintId, text: opts.hint }) : null,
        err) };
    };

    const codeF = mkInput('code', '价格表编号', { required: true, mono: true, placeholder: '如 STD-2026 / C001-VIP（保留前导零）', maxlength: 64 });
    const nameF = mkInput('name', '价格表名称', { required: true, placeholder: '如 2026 瓶装水客户组九折价目表', maxlength: 200 });
    const fromF = mkInput('valid_from', '生效日期（含当日）', { required: true, type: 'date' });
    const toF = mkInput('valid_to', isSpecial ? '截止日期（含当日）' : '截止日期（可空）', { type: 'date', required: isSpecial, hint: isSpecial ? '特批须限定有效期' : '起止日均包含在内，留空表示长期有效' });
    const reasonF = mkInput('reason', isSpecial ? '特批原因（必填）' : '备注原因（选填）', {
      required: isSpecial, placeholder: isSpecial ? '如 青禾便利店开业促销特批，有效期至月末' : '选填：调价背景说明',
      hint: isSpecial ? '特批报价与审核记录需要原因说明（仅内部可见，打印默认不显示）' : '', span: true,
    });

    // 适用范围控件（客户 / 特批 / 折扣）
    const scopeWrap = el('div', { class: 'field span-2', hidden: kind === 'standard', role: 'group', 'aria-label': '适用范围' });
    let partnerPickerUI = null;
    const scopeErrId = formUid + '-scope-err';
    const scopeErr = el('div', { class: 'trd-err', id: scopeErrId, hidden: true });
    const groupInputId = formUid + '-price-group';
    const groupHintId = groupInputId + '-hint';
    const groupInput = el('input', {
      type: 'text', id: groupInputId, list: 'trd-group-datalist', class: 'input', placeholder: '输入或选择客户价格组（如 连锁便利、批发商）',
      value: model.price_group, maxlength: '64', 'aria-describedby': groupHintId + ' ' + scopeErrId,
      onInput: (e) => {
        model.price_group = e.target.value;
        touch();
        scopeErr.hidden = true;
        groupInput.removeAttribute('aria-invalid');
      },
    });
    const datalistId = 'trd-group-dl-' + Math.random().toString(36).slice(2, 8);
    groupInput.setAttribute('list', datalistId);
    const dlEl = el('datalist', { id: datalistId },
      state.groupSuggestions.map((g) => el('option', { value: g })));

    const renderScopeControl = () => {
      clear(scopeWrap);
      if (kind === 'standard') { scopeWrap.hidden = true; return; }
      scopeWrap.hidden = false;
      const segBtns = [
        ...(isDiscount ? [{ k: 'general', label: '全部客户（通用）' }] : []),
        ...(!isSpecial ? [{ k: 'group', label: '客户价格组' }] : []),
        { k: 'partner', label: '指定客户' },
      ];
      const seg = el('div', { class: 'segmented', style: 'margin-bottom:8px;flex-wrap:wrap;' },
        segBtns.map((b) => el('button', {
          type: 'button', class: model.scope === b.k ? 'is-active' : '', text: b.label,
          'aria-pressed': model.scope === b.k ? 'true' : 'false',
          onClick: () => {
            model.scope = b.k;
            if (b.k !== 'partner') model.partner_id = '';
            if (b.k !== 'group') model.price_group = '';
            touch();
            renderScopeControl();
          },
        })),
      );
      scopeWrap.appendChild(seg);

      if (model.scope === 'group') {
        scopeWrap.appendChild(el('div', { class: 'field', style: 'max-width:420px;' },
          el('label', { class: 'trd-label', htmlFor: groupInputId, text: '客户价格组' }),
          groupInput,
          el('div', { class: 'field-hint', id: groupHintId, text: '选择已有的客户组，或输入与客户档案一致的新组名。' }),
          dlEl));
      } else if (model.scope === 'partner') {
        const partnerSelId = formUid + '-scope-partner';
        if (!partnerPickerUI) partnerPickerUI = createPartnerSelector({
          host, partners: state.partners, value: model.partner_id, id: partnerSelId, describedBy: scopeErrId,
          onChange: (id) => { model.partner_id = id; touch(); scopeErr.hidden = true; if (partnerPickerUI) partnerPickerUI.sel.removeAttribute('aria-invalid'); },
        });
        partnerPickerUI.refresh(state.partners, model.partner_id);
        scopeWrap.appendChild(el('div', { class: 'field', style: 'max-width:520px;' },
          el('label', { class: 'trd-label', htmlFor: partnerSelId, text: '指定客户' }),
          partnerPickerUI.el));
      }
      scopeWrap.appendChild(scopeErr);
    };
    renderScopeControl();
    ensurePartners(true).then(() => {
      if (entry && !model.partner_id && state.partners.length) renderScopeControl();
      else if (partnerPickerUI) partnerPickerUI.refresh(state.partners, model.partner_id);
    });

    // 规则行渲染
    function updateRowSummary() {
      clear(ruleSummaryEl);
      ruleSummaryEl.appendChild(el('span', { text: '共 ' + model.rules.length + ' 行规则 · 门槛按最小基础单位数量计算' }));
    }

    const livePickers = new Set();
    function destroyRulePickers() {
      livePickers.forEach((p) => { try { p.destroy(); } catch (_) {} });
      livePickers.clear();
    }

    const rowDomRefs = new Map();
    function renderRules() {
      destroyRulePickers();
      rowDomRefs.clear();
      clear(ruleRowsEl);
      updateRowSummary();
      model.rules.forEach((r, idx) => {
        // SKU 选择器
        const cellErrId = formUid + '-rule-err-' + idx;
        const picker = new ProductPicker({
          host,
          value: r.sku ? { sku: r.sku, name: r.name } : null,
          placeholder: '搜索 SKU / 商品名…',
          ariaLabel: '第 ' + (idx + 1) + ' 行商品 SKU',
          describedBy: cellErrId,
          onChange: (p) => {
            r.sku = p.sku;
            r.name = p.name;
            touch();
            if (p.unit && !r.unit) r.unit = p.unit;
            renderRules();
            loadUnitsForRow(r);
          },
        });
        if (r._rowErr.sku) picker.setInvalid(true);
        picker.root._picker = picker;
        livePickers.add(picker);

        // 单位输入 + datalist（来自 list_product_units 的已配置单位）
        const unitDlId = 'trd-udl-' + idx + '-' + Math.random().toString(36).slice(2, 6);
        const unitInp = el('input', {
          type: 'text', class: 'input sm' + (r._rowErr.unit ? ' is-invalid' : ''),
          value: r.unit, placeholder: '如 瓶 / 箱', list: unitDlId,
          'aria-label': '第 ' + (idx + 1) + ' 行交易单位',
          'aria-describedby': cellErrId,
          'aria-invalid': r._rowErr.unit ? 'true' : null,
          onInput: (e) => { r.unit = e.target.value; touch(); clearRowErr(r, unitInp); },
        });
        const unitDl = el('datalist', { id: unitDlId }, (r.unitChoices || []).map((u) => el('option', { value: u.unit, text: '1 ' + u.unit + ' = ' + u.unit_factor + ' ' + (u.base_unit || '') })));

        const minQtyInp = el('input', {
          type: 'text', inputmode: 'numeric',
          class: 'input sm num' + (r._rowErr.min_base_quantity ? ' is-invalid' : ''),
          value: r.min_base_quantity, placeholder: '1',
          'aria-label': '第 ' + (idx + 1) + ' 行最低基础数量',
          'aria-describedby': cellErrId,
          'aria-invalid': r._rowErr.min_base_quantity ? 'true' : null,
          onInput: (e) => { r.min_base_quantity = e.target.value; touch(); clearRowErr(r, minQtyInp); },
        });

        const priceInp = isDiscount
          ? el('input', {
              type: 'text', inputmode: 'numeric',
              class: 'input sm num' + (r._rowErr.price ? ' is-invalid' : ''),
              value: r.discount_bps, placeholder: '9000',
              'aria-label': '第 ' + (idx + 1) + ' 行折扣比例 bps',
              'aria-describedby': cellErrId,
              'aria-invalid': r._rowErr.price ? 'true' : null,
              onInput: (e) => { r.discount_bps = e.target.value; touch(); clearRowErr(r, priceInp); renderBpsQuickLabel(priceLbl, e.target.value); },
            })
          : el('input', {
              type: 'text', inputmode: 'decimal',
              class: 'input sm num' + (r._rowErr.price ? ' is-invalid' : ''),
              value: r.unit_price, placeholder: '0.00',
              'aria-label': '第 ' + (idx + 1) + ' 行单价（元 / 交易单位）',
              'aria-describedby': cellErrId,
              'aria-invalid': r._rowErr.price ? 'true' : null,
              onInput: (e) => { r.unit_price = e.target.value; touch(); clearRowErr(r, priceInp); },
            });
        const priceLbl = el('div', { class: 'field-hint' }, isDiscount ? bpsLabel(r.discount_bps) : '按交易单位计价');

        const cellErr = el('div', { class: 'trd-err', id: cellErrId, 'aria-live': 'polite' }, r._rowErr.msg || '');

        function clearRowErr(row, inputEl) {
          if (row._rowErr.msg) row._rowErr.msg = '';
          inputEl.classList.remove('is-invalid');
          inputEl.removeAttribute('aria-invalid');
          cellErr.textContent = '';
          refreshValidationSummaryOnly();
        }

        const rowEl = el('div', { class: 'trd-rule-row', 'data-idx': String(idx) },
          el('div', { class: 'field trd-rule-cell' },
            picker.root,
            r.sku && r.name ? el('div', { class: 'field-hint trd-ellipsis', text: r.name }) : null,
            !r.unit && r.sku ? el('button', {
              type: 'button', class: 'btn btn-text btn-sm', style: 'justify-content:flex-start;padding-left:0;',
              text: '读取可选包装单位', onClick: () => loadUnitsForRow(r, true),
            }) : null,
          ),
          el('div', { class: 'field' },
            unitInp, unitDl,
          ),
          el('div', { class: 'field' }, minQtyInp),
          el('div', { class: 'field' }, priceInp, priceLbl, cellErr),
          el('div', { class: 'trd-rule-remove-wrap' },
            el('button', {
              type: 'button', class: 'icon-btn', title: '删除该行', 'aria-label': '删除第 ' + (idx + 1) + ' 行规则',
              onClick: () => {
                if (model.rules.length === 1) {
                  model.rules[0] = blankRule();
                } else {
                  model.rules.splice(idx, 1);
                }
                touch();
                renderRules();
              },
            }, icon('x')),
          ),
        );
        rowEl._picker = picker;
        rowDomRefs.set(r, { unitInp, unitDl, minQtyInp, priceInp, priceLbl, cellErr, rowEl });
        ruleRowsEl.appendChild(rowEl);
      });
    }

    function refreshValidationSummaryOnly() {
      // 轻量更新保存按钮旁的计数提示，不重建 DOM 以免输入框失焦
      const count = model.rules.filter((r) => String(r.sku).trim() && String(r.unit).trim()).length;
      updateRowSummary();
      void count;
    }

    function renderBpsQuickLabel(labelEl, val) {
      labelEl.textContent = bpsLabel(val);
    }

    const unitsCache = new Map();
    function applyUnitChoices(r) {
      const dom = rowDomRefs.get(r);
      if (dom && dom.unitInp) {
        dom.unitInp.value = r.unit || '';
        if (dom.unitDl) {
          clear(dom.unitDl);
          (r.unitChoices || []).forEach((u) => dom.unitDl.appendChild(el('option', { value: u.unit, text: '1 ' + u.unit + ' = ' + u.unit_factor })));
        }
      }
    }
    async function loadUnitsForRow(r, rerender = false) {
      void rerender;
      if (!r.sku) return;
      if (unitsCache.has(r.sku)) {
        r.unitChoices = unitsCache.get(r.sku);
        if (!r.unit) {
          const def = r.unitChoices.find((u) => u.sale_default && u.active !== false) || r.unitChoices.find((u) => u.is_base) || r.unitChoices[0];
          if (def) r.unit = def.unit;
        }
        applyUnitChoices(r);
        return;
      }
      try {
        const res = unwrapData(await host.action('list_product_units', { sku: r.sku }));
        if (!model.rules.includes(r)) return;
        const items = (Array.isArray(res.items) ? res.items : []).filter((u) => u.active !== false || u.is_base);
        unitsCache.set(r.sku, items);
        r.unitChoices = items;
        if (!r.unit) {
          const def = items.find((u) => u.sale_default) || items.find((u) => u.is_base) || items[0];
          if (def) r.unit = def.unit;
        }
        applyUnitChoices(r);
      } catch (_) { /* 单位接口未就绪时仍可手动输入单位 */ }
    }

    // 批量添加规则辅助弹窗
    function openBatchAddRules() {
      const ta = el('textarea', {
        class: 'input trd-textarea', rows: 7,
        placeholder: isDiscount
          ? '每行一条：SKU,单位,最低基础数量,折扣bps\n例如：\nW500,瓶,10,9000\nW500,箱,2,8500'
          : '每行一条：SKU,单位,最低基础数量,单价(元)\n例如：\nW500,瓶,1,3.00\nW500,箱,5,69.00',
      });
      const info = el('div', { class: 'banner' }, '支持逗号或制表符（可从 Excel 直接粘贴）分隔；导入后可在表格中继续微调。');
      openModal({
        title: '批量添加价格明细行',
        size: 'lg',
        renderBody: (b) => {
          b.appendChild(el('div', { class: 'trd-stack' }, ta, info));
        },
        footer: (f, e) => {
          f.append(
            el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => e.close() }),
            el('button', {
              type: 'button', class: 'btn btn-primary', text: '解析并添加',
              onClick: () => {
                const lines = String(ta.value || '').split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
                const added = [];
                const errs = [];
                lines.forEach((line, i) => {
                  const parts = line.split(/[,\t，]/).map((s) => s.trim());
                  if (parts.length < 4) { errs.push('第 ' + (i + 1) + ' 行格式不足 4 列'); return; }
                  const [sku, unit, minQ, price] = parts;
                  try {
                    const mq = strictPosInt(minQ, '最低数量');
                    if (isDiscount) {
                      const bps = strictIntBps(price);
                      added.push({ sku, name: '', unit, min_base_quantity: String(mq), unit_price: '', discount_bps: String(bps), unitChoices: [], _rowErr: {} });
                    } else {
                      const cents = parseYuanToCents(price, '单价');
                      if (cents < 1) throw new Error('单价至少 1 分');
                      added.push({ sku, name: '', unit, min_base_quantity: String(mq), unit_price: centsToYuanInput(cents), discount_bps: '', unitChoices: [], _rowErr: {} });
                    }
                  } catch (err) { errs.push('第 ' + (i + 1) + ' 行：' + err.message); }
                });
                if (errs.length) { info.className = 'banner err'; info.textContent = errs.slice(0, 5).join('；'); return; }
                // 替换仅有一行空白的初始行
                if (model.rules.length === 1 && !model.rules[0].sku) model.rules = [];
                model.rules.push(...added);
                touch();
                renderRules();
                added.slice(0, 15).forEach((r) => { loadUnitsForRow(r, false); });
                e.close(true);
                notify(host, '已批量添加 ' + added.length + ' 行规则');
              },
            }),
          );
        },
      });
    }

    function validateAll() {
      const errs = [];
      const setFieldErr = (f, msg) => {
        f.err.textContent = msg || '';
        f.err.hidden = !msg;
        f.inp.classList.toggle('is-invalid', Boolean(msg));
        if (msg) f.inp.setAttribute('aria-invalid', 'true');
        else f.inp.removeAttribute('aria-invalid');
      };
      [codeF, nameF, fromF, toF, reasonF].forEach((f) => setFieldErr(f, ''));
      globalErrEl.hidden = true;
      scopeErr.textContent = '';
      scopeErr.hidden = true;
      groupInput.removeAttribute('aria-invalid');
      if (partnerPickerUI) partnerPickerUI.sel.removeAttribute('aria-invalid');

      try { model.code = cleanText(model.code, '编号', 64, { required: true }); }
      catch (err) { setFieldErr(codeF, err.message); errs.push(err.message); }
      try { model.name = cleanText(model.name, '名称', 200, { required: true }); }
      catch (err) { setFieldErr(nameF, err.message); errs.push(err.message); }

      if (!isValidDateStr(model.valid_from)) {
        const m = '生效日期格式不正确（应为 YYYY-MM-DD）'; setFieldErr(fromF, m); errs.push(m);
      }
      if (model.valid_to) {
        if (!isValidDateStr(model.valid_to)) { const m = '截止日期格式不正确'; setFieldErr(toF, m); errs.push(m); }
        else if (model.valid_from && model.valid_to < model.valid_from) { const m = '截止日期不能早于生效日期'; setFieldErr(toF, m); errs.push(m); }
      }
      if (isSpecial) {
        if (!model.valid_to) { const m = '请填写特批截止日期'; setFieldErr(toF, m); errs.push(m); }
        model.reason = String(model.reason || '').trim();
        if (!model.reason) { const m = '特批价格表必须填写特批原因'; setFieldErr(reasonF, m); errs.push(m); }
        else if (model.reason.length > 500) { const m = '特批原因不能超过 500 字'; setFieldErr(reasonF, m); errs.push(m); }
      }
      if (model.scope === 'partner' && !model.partner_id) {
        const m = '适用范围选择了「指定客户」，请选择具体客户';
        errs.push(m);
        scopeErr.textContent = m;
        scopeErr.hidden = false;
        if (partnerPickerUI) partnerPickerUI.sel.setAttribute('aria-invalid', 'true');
      }
      if (model.scope === 'group' && !String(model.price_group || '').trim()) {
        const m = '适用范围选择了「客户价格组」，请填写价格组名称';
        errs.push(m);
        scopeErr.textContent = m;
        scopeErr.hidden = false;
        groupInput.setAttribute('aria-invalid', 'true');
      }
      if (model.partner_id && model.price_group && model.scope === 'partner') model.price_group = '';
      if (model.scope === 'group' && model.partner_id) model.partner_id = '';

      if (!model.rules.length) errs.push('至少需要一行价格规则');
      const seenKey = new Map();
      model.rules.forEach((r, idx) => {
        r._rowErr = {};
        const sku = String(r.sku || '').trim();
        const unit = String(r.unit || '').trim();
        if (!sku) r._rowErr.sku = true;
        if (!unit) r._rowErr.unit = true;
        try { strictPosInt(r.min_base_quantity, '最低基础数量'); } catch (_) { r._rowErr.min_base_quantity = true; }
        if (isDiscount) {
          try { strictIntBps(r.discount_bps); } catch (_) { r._rowErr.price = true; }
        } else {
          try { const c = parseYuanToCents(r.unit_price, '单价'); if (c < 1) r._rowErr.price = true; } catch (_) { r._rowErr.price = true; }
        }
        const dupKey = sku + '|' + unit + '|' + String(r.min_base_quantity).trim();
        if (sku && unit && seenKey.has(dupKey)) {
          r._rowErr.msg = '与第 ' + (seenKey.get(dupKey) + 1) + ' 行 SKU+单位+门槛重复（同级重叠将被判为冲突）';
          errs.push('第 ' + (idx + 1) + ' 行与第 ' + (seenKey.get(dupKey) + 1) + ' 行规则重复');
        } else if (sku && unit) {
          seenKey.set(dupKey, idx);
        }
        if (r._rowErr.sku || r._rowErr.unit || r._rowErr.min_base_quantity || r._rowErr.price) {
          if (!r._rowErr.msg) r._rowErr.msg = !sku ? '请选择商品 SKU' : (!unit ? '请填写交易单位' : (r._rowErr.min_base_quantity ? '最低基础数量须为正整数' : (isDiscount ? '折扣 bps 须为 1–10000 整数' : '单价须为正金额，最多两位小数')));
          errs.push('第 ' + (idx + 1) + ' 行：' + r._rowErr.msg);
        }
      });

      if (errs.length) {
        globalErrEl.hidden = false;
        globalErrEl.replaceChildren(fieldErrorBanner('请修正以下 ' + errs.length + ' 处校验问题：' + errs.slice(0, 4).join('；') + (errs.length > 4 ? ' 等' : '')));
        renderRules();
        return false;
      }
      return true;
    }

    function buildSavePayload() {
      const rulesPayload = model.rules.map((r) => {
        const row = {
          sku: String(r.sku || '').trim(),
          unit: String(r.unit || '').trim(),
          min_base_quantity: Number(String(r.min_base_quantity).trim()),
        };
        if (isDiscount) row.discount_bps = Number(String(r.discount_bps).trim());
        else row.unit_price_cents = parseYuanToCents(r.unit_price, '单价');
        return row;
      });
      const payload = {
        kind: model.kind,
        code: model.code.trim(),
        name: model.name.trim(),
        valid_from: model.valid_from,
        valid_to: model.valid_to || null,
        active: Boolean(model.active),
        rules: rulesPayload,
        request_id: host.uuid(),
      };
      if (model.scope === 'partner' && model.partner_id) payload.partner_id = model.partner_id;
      else if (model.scope === 'group' && model.price_group) payload.price_group = String(model.price_group).trim();
      if (model.reason) payload.reason = String(model.reason).trim();
      if (!isNew && model.id) payload.id = model.id;
      if (!isNew && model.revision != null) payload.expected_revision = model.revision;
      return payload;
    }

    // ---- 保存出口 ----
    // 普通价表：保存为草稿（不启用）/ 保存并启用；特批价表：保存为特批草稿（再走审核）；已有价表可另存为副本。
    const saveBtns = [];
    let primaryBtn = null;
    const isNewRef = {
      forceNew: () => { isNewRef.overrideNew = true; },
      overrideNew: false,
    };
    // 用闭包变量包装 id 判定：overrideNew 时不带 id/expected_revision
    const origBuild = buildSavePayload;
    buildSavePayload = function () {
      const p = origBuild();
      if (isNewRef.overrideNew) {
        delete p.id;
        delete p.expected_revision;
        p.code = model.code.trim();
      }
      return p;
    };

    const activeChk = isSpecial
      ? el('input', { type: 'checkbox', checked: model.active, onChange: (e) => { model.active = e.target.checked; touch(); } })
      : null;

    async function submitSave({ active, asCopy = false } = {}) {
      if (saving) return;
      if (!validateAll()) return;
      saving = true;
      const oldText = primaryBtn ? primaryBtn.textContent : '';
      saveBtns.forEach((b) => { b.disabled = true; });
      if (primaryBtn) primaryBtn.textContent = '正在保存…';
      model.active = Boolean(active);
      if (asCopy) {
        // 另存为副本：当作新价表保存（不带 id 与修订号，编号加 -COPY，名称加「（副本）」）
        isNewRef.forceNew();
        model.id = null;
        model.revision = null;
        model.code = String(model.code || '').replace(/-COPY\d*$/i, '') + '-COPY';
        model.name = String(model.name || '') + '（副本）';
        if (codeF.inp) codeF.inp.value = model.code;
        if (nameF.inp) nameF.inp.value = model.name;
      }
      try {
        const payload = buildSavePayload();
        unwrapData(await host.action('save_price_list', payload));
        clearDraftBackup();
        isDirty = false;
        if (entry) { markDirty(entry, false); entry.close(true); }
        notify(host, asCopy ? '已另存为新价格表「' + model.code + '」'
          : (isNew ? '价格表已保存' + (isSpecial ? '（草稿状态，需提交审核并批准后才参与报价）' : (model.active ? '并启用' : '为草稿（暂不参与报价）')) : '价格表修改已保存'));
        await host.refresh();
        await ensurePartners(true);
        await loadLists({ silent: true });
      } catch (err) {
        saving = false;
        saveBtns.forEach((b) => { b.disabled = false; });
        if (primaryBtn) primaryBtn.textContent = oldText;
        globalErrEl.hidden = false;
        const banner = fieldErrorBanner(errMessage(err) + (isRevisionConflict(err) ? '。当前未保存的草稿已为您保留，不会丢失。' : ''));
        globalErrEl.replaceChildren(banner);
        if (isRevisionConflict(err) && model.id) {
          const conflictBox = el('div', { class: 'trd-row', style: 'margin-top:8px;' },
            el('button', {
              type: 'button', class: 'btn btn-sm btn-secondary', text: '把当前修改另存为新草稿副本',
              onClick: () => {
                isNewRef.forceNew();
                model.id = null;
                model.revision = null;
                model.code = model.code.replace(/-COPY\d*$/i, '') + '-COPY';
                codeF.inp.value = model.code;
                persistDraftBackup();
                notify(host, '已切换为新草稿模式，再次保存将创建新价表（不覆盖他人修改）');
                globalErrEl.hidden = true;
              },
            }),
            el('button', {
              type: 'button', class: 'btn btn-sm btn-ghost', text: '查看服务端最新版本',
              onClick: async () => {
                try {
                  const res = unwrapData(await host.action('list_price_lists', { id: model.id }));
                  const hist = Array.isArray(res.history) ? res.history : [];
                  const latest = hist[0] || (res.items && res.items.find((x) => String(x.id) === String(model.id))) || (res.item || res);
                  openModal({
                    title: '服务端最新版本对照',
                    size: 'lg',
                    renderBody: (b) => {
                      b.appendChild(el('pre', { style: 'white-space:pre-wrap;font-size:12px;background:var(--surface-soft);padding:12px;border-radius:8px;', text: JSON.stringify({ revision: latest && latest.revision, status: latest && statusText(latest), updated_at: latest && (latest.updated_at || latest.created_at), rules_count: latest && Array.isArray(latest.rules) ? latest.rules.length : 0, rules_sample: latest && Array.isArray(latest.rules) ? latest.rules.slice(0, 5) : [] }, null, 2) }));
                    },
                    footer: (f, e) => { f.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: '关闭', onClick: () => e.close() })); },
                  });
                } catch (e2) { notify(host, errMessage(e2), true); }
              },
            }),
          );
          globalErrEl.appendChild(conflictBox);
        }
        // 后端字段级错误定位
        const dField = err && err.details && (err.details.field || (Array.isArray(err.details.missing_fields) && err.details.missing_fields[0]));
        const fMap = { code: codeF, name: nameF, valid_from: fromF, valid_to: toF, reason: reasonF };
        if (dField && fMap[dField]) setTimeout(() => { fMap[dField].inp.focus(); }, 20);
      }
    }

    entry = openModal({
      title: (copyAsNew || (seedFromHistory && !restoreDraft) ? '复制为草稿' : (restoreDraft ? '恢复未提交草稿' : (isNew ? '新建' : '编辑'))) + KIND_LABELS[kind],
      subtitle: (isSpecial && source && source.status === 'approved' && (copyAsNew || seedFromHistory || !isNew))
        ? '已批准特批不可直接改价生效：编辑或复制后需重新走草稿→待审核→批准流程'
        : ('规则按 SKU、交易单位、最低基础数量（最小单位）维护 · 同档优先精确交易单位，冲突规则服务端将拒绝'),
      size: 'xl',
      drawer: true,
      fitContent: true,
      dirty: () => isDirty,
      onClose: () => {
        if (entry) markDirty(entry, false);
        editorModalRef = null;
        destroyRulePickers();
        if (!isDirty) clearDraftBackup();
      },
      renderBody: (body) => {
        const sectionHead = (title, sub) => el('div', { class: 'trd-section-head' },
          el('h3', { class: 'section-title', style: 'margin:0', text: title }),
          sub ? el('p', { class: 'panel-sub', text: sub }) : null);

        const baseGrid = el('div', { class: 'form-grid' },
          codeF.wrap, nameF.wrap,
          fromF.wrap, toF.wrap,
          reasonF.wrap,
        );

        const rulesHeader = el('div', { class: 'trd-rules-head' },
          el('div', { text: '商品 SKU（可搜索 4000+ 商品，分页浏览）' }),
          el('div', { text: '交易单位' }),
          el('div', { text: '最低基础数量' }),
          el('div', { text: isDiscount ? '折扣比例 bps（应收比例）' : '单价（元 / 交易单位）' }),
          el('div', { text: '' }),
        );

        const rulesBox = el('div', { class: 'trd-rules-box' },
          rulesHeader,
          ruleRowsEl,
          el('div', { class: 'trd-rules-foot' },
            el('div', { class: 'trd-row' },
              el('button', { type: 'button', class: 'btn btn-secondary btn-sm', onClick: () => { model.rules.push(blankRule()); touch(); renderRules(); } }, icon('plus'), '添加一行'),
              el('button', { type: 'button', class: 'btn btn-ghost btn-sm', text: '批量粘贴导入…', onClick: openBatchAddRules }),
            ),
            ruleSummaryEl,
          ),
        );

        body.appendChild(el('div', { class: 'trd-stack' },
          isSpecial ? el('div', { class: 'banner warn' }, icon('alert'),
            el('span', { text: '特批价仅对指定交易单位生效（不按瓶价反推箱价）。保存后为草稿，需在列表中「审核」→ 提交 → 填写批准人批准后才生效；AI 无代批准权限。' })) : null,
          el('section', null,
            sectionHead('基本信息', '编号、名称与有效期（起止日均包含当日）；留空截止日期表示长期有效'),
            baseGrid),
          kind === 'standard' ? null : el('section', null,
            sectionHead('适用范围', isDiscount ? '折扣优先级：客户专属 → 客户组 → 通用' : (isSpecial ? '特批固定价命中后不再叠加折扣' : '取价优先级：客户专价 → 客户组价 → 标准售价')),
            el('div', { class: 'form-grid' }, scopeWrap)),
          isSpecial ? el('label', { class: 'switch' }, activeChk, el('span', { class: 'switch-track' }),
            el('span', { text: '启用此价表档案（特批仍须状态为「已批准」且在有效期内才参与报价）' })) : null,
          el('section', null,
            sectionHead('价格规则', '规则按 SKU、交易单位、最低基础数量（最小单位）维护；同档优先精确交易单位，冲突规则服务端会拒绝'),
            rulesBox),
          globalErrEl,
        ));
        renderRules();
        // 预加载已有 SKU 的单位候选
        model.rules.slice(0, 30).forEach((r) => { if (r.sku) loadUnitsForRow(r, false); });
      },
      footer: (foot) => {
        foot.appendChild(el('span', { class: 'modal-foot-hint', text: !isNew ? '提交携带修订号 v' + (model.revision != null ? model.revision : '—') + '，防止覆盖他人修改' : '草稿内容自动暂存本机，意外关闭后可恢复' }));
        foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => entry.close() }));
        if (!isNew) {
          const copyBtn = el('button', { type: 'button', class: 'btn btn-ghost', text: '另存为副本', onClick: () => submitSave({ active: model.active, asCopy: true }) });
          saveBtns.push(copyBtn);
          foot.appendChild(copyBtn);
        }
        if (isSpecial) {
          primaryBtn = el('button', { type: 'button', class: 'btn btn-primary', text: '保存为特批草稿', onClick: () => submitSave({ active: model.active }) });
          saveBtns.push(primaryBtn);
          foot.appendChild(primaryBtn);
        } else {
          const draftBtn = el('button', { type: 'button', class: 'btn btn-secondary', text: '保存为草稿', title: '保存但不启用，暂不参与自动取价', onClick: () => submitSave({ active: false }) });
          primaryBtn = el('button', { type: 'button', class: 'btn btn-primary', text: '保存并启用', title: '保存后立即参与自动取价', onClick: () => submitSave({ active: true }) });
          saveBtns.push(draftBtn, primaryBtn);
          foot.append(draftBtn, primaryBtn);
        }
      },
    });
    editorModalRef = entry;
  }
  // 恢复上次意外中断的本机草稿（只针对新增草稿）
  function offerDraftRecovery() {
    if (state.tab === 'quote') return;
    let raw = null;
    try { raw = sessionStorage.getItem(DRAFT_STORAGE_KEY + '.new.' + state.tab); } catch (_) { return; }
    if (!raw) return;
    try {
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.model || !parsed.model.rules) { sessionStorage.removeItem(DRAFT_STORAGE_KEY + '.new.' + state.tab); return; }
      const m = parsed.model;
      if (!m.code && !m.rules.some((r) => r.sku)) { sessionStorage.removeItem(DRAFT_STORAGE_KEY + '.new.' + state.tab); return; }
      return el('div', { class: 'banner warn' },
        icon('history'),
        el('div', { class: 'trd-grow' }, '检测到本类价表有一份本机暂存的未提交草稿（编号：' + (m.code || '未填') + '，规则 ' + m.rules.length + ' 行，暂存于 ' + fmtDateTime(parsed.savedAt) + '）。'),
        el('button', {
          type: 'button', class: 'btn btn-sm btn-secondary', text: '恢复草稿',
          onClick: (ev) => { openPriceEditor({ existing: null, restoreDraft: true, initialTabKind: state.tab, seedFromHistory: { ...m, kind: state.tab } }); ev.currentTarget.closest('.banner').remove(); },
        }),
        el('button', {
          type: 'button', class: 'btn btn-sm btn-ghost', text: '丢弃',
          onClick: (ev) => { try { sessionStorage.removeItem(DRAFT_STORAGE_KEY + '.new.' + state.tab); } catch (_) {} ev.currentTarget.closest('.banner').remove(); },
        }),
      );
    } catch (_) { return null; }
  }

  // ---------------- 历史版本弹窗 ----------------
  async function openHistoryModal(p) {
    let modalEntry = null;
    const bodyContent = el('div', null, el('div', { class: 'text-muted', style: 'padding:20px;text-align:center;' }, '正在读取历史版本…'));

    const renderHist = async () => {
      clear(bodyContent).appendChild(el('div', { class: 'text-muted', style: 'padding:20px;text-align:center;' }, '正在读取历史版本…'));
      try {
        const res = unwrapData(await host.action('list_price_lists', { id: p.id }));
        const history = Array.isArray(res.history) ? res.history : [];
        clear(bodyContent);
        if (!history.length) {
          bodyContent.appendChild(el('div', { class: 'empty-state compact' }, el('p', { class: 'empty-title', text: '暂无历史版本快照' }), el('p', { class: 'empty-desc', text: '历史版本由服务端在每次保存价表时记录。' })));
          return;
        }
        const currentRev = p.revision;
        bodyContent.appendChild(el('p', { class: 'trd-small text-muted', style: 'margin:0 0 12px;', text: '共 ' + history.length + ' 个历史版本（当前修订 v' + (currentRev != null ? currentRev : '—') + '）。点击任一版本可展开规则快照并复制为新草稿。' }));
        const listBox = el('div', { style: 'display:flex;flex-direction:column;gap:12px;' });
        history.forEach((h, idx) => {
          const rules = Array.isArray(h.rules) ? h.rules : [];
          const detailId = 'trd-hist-detail-' + idx + '-' + Math.random().toString(36).slice(2, 6);
          const detailBox = el('div', { id: detailId, hidden: true, style: 'margin-top:10px;' });
          let expanded = false;

          const toggleDetail = () => {
            expanded = !expanded;
            detailBox.hidden = !expanded;
            if (expanded && !detailBox.childElementCount) {
              detailBox.appendChild(el('div', { class: 'trd-table-wrap' },
                el('table', { class: 'trd-table data-table' },
                  el('thead', null, el('tr', null, el('th', { text: 'SKU' }), el('th', { text: '单位' }), el('th', { class: 'num', text: '最低基础数量' }), el('th', { class: 'num', text: h.kind === 'discount' ? '折扣 bps' : '单价' }))),
                  el('tbody', null, rules.map((r) => el('tr', null,
                    el('td', { class: 'mono', text: r.sku }),
                    el('td', { text: r.unit }),
                    el('td', { class: 'num', text: String(r.min_base_quantity) }),
                    el('td', { class: 'num', text: h.kind === 'discount' ? bpsLabel(r.discount_bps) : fmtPriceYuan(host, r.unit_price_cents) }),
                  ))),
                )));
              if (!rules.length) detailBox.appendChild(el('div', { class: 'trd-small text-muted', text: '该版本无明细行' }));
            }
          };

          const headRow = el('div', { class: 'trd-row', style: 'justify-content:space-between;' },
            el('div', { class: 'trd-row' },
              el('span', { class: 'tag tag-neutral', text: h.revision != null ? 'v' + h.revision : ('快照 #' + (history.length - idx)) }),
              h.status ? el('span', { class: 'tag ' + ((STATUS_META[h.status] || {}).cls || ''), text: (STATUS_META[h.status] || {}).label || h.status }) : null,
              el('span', { class: 'tag ' + (h.active !== false ? 'tag-ok' : ''), text: h.active !== false ? '启用' : '停用' }),
              el('span', { class: 'trd-small text-muted', text: fmtDateTime(h.updated_at || h.created_at || h.saved_at || h.timestamp) }),
            ),
            el('div', { class: 'trd-row', style: 'gap:4px;' },
              el('button', {
                type: 'button', class: 'btn btn-ghost btn-sm',
                text: expanded ? '收起' : ('展开规则 (' + rules.length + ')'),
                'aria-expanded': 'false', 'aria-controls': detailId,
                onClick: (ev) => {
                  toggleDetail();
                  ev.currentTarget.textContent = expanded ? '收起' : ('展开规则 (' + rules.length + ')');
                  ev.currentTarget.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                },
              }),
              el('button', {
                type: 'button', class: 'btn btn-secondary btn-sm', text: '复制此版本为新草稿',
                onClick: () => {
                  if (modalEntry) modalEntry.close(true);
                  openPriceEditor({ existing: { ...h, id: p.id }, copyAsNew: true, seedFromHistory: { ...h, code: String(h.code || p.code || '') + '-V' + (h.revision || idx) } });
                },
              }),
            ),
          );

          listBox.appendChild(el('div', { class: 'panel', style: 'box-shadow:none;' },
            el('div', { class: 'panel-body' },
              headRow,
              el('div', { class: 'trd-small text-muted', style: 'margin-top:6px;' },
                (h.code || p.code) + ' · ' + (h.name || p.name) + ' · 有效期 ' + (h.valid_from || '—') + ' 至 ' + (h.valid_to || '长期') + (h.reason ? ' · 原因：' + h.reason : '')),
              detailBox,
            ),
          ));
        });
        bodyContent.appendChild(listBox);
      } catch (err) {
        clear(bodyContent).appendChild(fieldErrorBanner(errMessage(err), { onRetry: renderHist }));
      }
    };

    modalEntry = openModal({
      title: '历史版本：' + (p.name || p.code),
      subtitle: '价表编号 ' + (p.code || '—') + ' · 历史版本只读快照，可直接复制为新草稿再编辑保存',
      size: 'lg',
      renderBody: (b) => { b.appendChild(bodyContent); renderHist(); },
      footer: (f, e) => { f.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', onClick: () => e.close() })); },
    });
  }

  // ---------------- 特批审核弹窗（手动记录批准人） ----------------
  function openReviewModal(p) {
    const curStatus = String(p.status || 'draft');
    const meta = STATUS_META[curStatus] || { label: curStatus, cls: '' };
    const reviewUid = 'trd-review-' + Math.random().toString(36).slice(2, 8);
    const approverId = reviewUid + '-approver';
    const approverErrId = approverId + '-err';
    const approverHintId = approverId + '-hint';
    const noteId = reviewUid + '-note';
    const approverInp = el('input', {
      type: 'text', id: approverId, class: 'input', placeholder: '请手动填写操作人姓名或工号，如：张三（营业员01）', maxlength: '100',
      'aria-describedby': approverHintId + ' ' + approverErrId,
      onInput: () => {
        approverErr.hidden = true;
        approverInp.classList.remove('is-invalid');
        approverInp.removeAttribute('aria-invalid');
      },
    });
    const noteInp = el('textarea', { id: noteId, class: 'input trd-textarea', rows: 2, placeholder: '审核备注（选填），如：已核对门店开业活动审批单 #2026-08', maxlength: '500' });
    const approverErr = el('div', { class: 'trd-err', id: approverErrId, hidden: true });
    const globalErr = el('div', { hidden: true });
    let busy = false;

    const rules = Array.isArray(p.rules) ? p.rules : [];
    const auditFields = [];
    const pushIf = (label, val) => { if (val != null && val !== '') auditFields.push(el('div', { class: 'trd-kv-item' }, el('div', { class: 'trd-kv-k', text: label }), el('div', { class: 'trd-kv-v', text: String(val) }))); };
    pushIf('当前状态', meta.label);
    pushIf('批准人 / 审核人', p.approver || p.approved_by || p.reviewer || p.reviewed_by);
    pushIf('批准时间 / 审核时间', p.approved_at || p.reviewed_at || p.decided_at ? fmtDateTime(p.approved_at || p.reviewed_at || p.decided_at) : '');
    pushIf('提交人', p.submitted_by);
    pushIf('审核备注', p.review_note || p.approval_note || p.review_comment);
    if (p.approval_history && Array.isArray(p.approval_history)) pushIf('审核记录条数', p.approval_history.length);

    const runAction = async (action) => {
      if (busy) return;
      globalErr.hidden = true;
      approverErr.hidden = true;
      approverInp.classList.remove('is-invalid');
      approverInp.removeAttribute('aria-invalid');
      const approver = approverInp.value.trim();
      const note = noteInp.value.trim();
      if (action === 'approve' && !approver) {
        approverErr.textContent = '批准特批价必须手动填写批准人/操作人标识（单用户版为操作记录，AI 不得代批准）';
        approverErr.hidden = false;
        approverInp.classList.add('is-invalid');
        approverInp.setAttribute('aria-invalid', 'true');
        approverInp.focus();
        return;
      }
      const confirmTexts = {
        submit: '确认将该特批价提交审核？提交后状态变为「待审核」。',
        approve: '确认批准特批价「' + (p.name || p.code) + '」？批准人：' + approver + '。批准且在有效期内将优先于标准价和折扣参与报价。',
        reject: '确认驳回该特批价申请？',
        revoke: '确认撤销已批准的特批价？撤销后新报价不再命中该特批价，已成交历史单据快照保持不变。',
      };
      if (action === 'revoke' || action === 'reject') {
        const ok = await confirmDialog({ title: '请确认操作', message: confirmTexts[action], confirmText: '确认' + (action === 'revoke' ? '撤销' : '驳回'), danger: true });
        if (!ok) return;
      } else if (!window.confirm(confirmTexts[action])) return;

      busy = true;
      modalBtns.forEach((b) => { b.disabled = true; });
      try {
        const args = { id: p.id, expected_revision: p.revision, action, request_id: host.uuid() };
        if (approver) args.approver = approver;
        if (note) args.note = note;
        const data = unwrapData(await host.action('review_special_price', args));
        notify(host, '特批状态已更新为：' + ((STATUS_META[data.status] || {}).label || data.status || '已处理'));
        if (entry) entry.close(true);
        await host.refresh();
        await loadLists({ silent: true });
      } catch (err) {
        busy = false;
        modalBtns.forEach((b) => { b.disabled = false; });
        globalErr.hidden = false;
        globalErr.replaceChildren(fieldErrorBanner(errMessage(err) + (isRevisionConflict(err) ? '（记录状态已变化，请关闭弹窗刷新后重试）' : '')));
      }
    };

    const modalBtns = [];
    const mkAct = (action, label, cls) => {
      const b = el('button', { type: 'button', class: 'btn ' + cls, text: label, onClick: () => runAction(action) });
      modalBtns.push(b);
      return b;
    };

    const availActions = [];
    if (curStatus === 'draft' || curStatus === 'rejected' || curStatus === 'revoked') {
      availActions.push(mkAct('submit', curStatus === 'draft' ? '提交审核' : '重新提交审核', 'btn-primary'));
    }
    if (curStatus === 'pending') {
      availActions.push(mkAct('reject', '驳回', 'btn-danger'), mkAct('approve', '批准通过', 'btn-primary'));
    }
    if (curStatus === 'approved') {
      availActions.push(mkAct('revoke', '撤销特批', 'btn-danger'));
    }

    let entry = null;
    entry = openModal({
      title: '特批价格审核 · ' + (p.code || p.id),
      subtitle: '当前状态：' + meta.label + ' · 修订版本 v' + (p.revision != null ? p.revision : '—') + ' · 状态机：草稿 → 待批 → 已批准 / 已驳回（已批准可撤销）',
      size: 'lg',
      renderBody: (b) => {
        b.appendChild(el('div', { class: 'trd-stack' },
          el('div', { class: 'trd-kv' },
            el('div', { class: 'trd-kv-item' }, el('div', { class: 'trd-kv-k', text: '名称' }), el('div', { class: 'trd-kv-v', text: p.name || '—' })),
            el('div', { class: 'trd-kv-item' }, el('div', { class: 'trd-kv-k', text: '适用客户' }), scopeBadge(p)),
            el('div', { class: 'trd-kv-item' }, el('div', { class: 'trd-kv-k', text: '有效期' }), el('div', { class: 'trd-kv-v', text: (p.valid_from || '—') + ' 至 ' + (p.valid_to || '长期') })),
            el('div', { class: 'trd-kv-item' }, el('div', { class: 'trd-kv-k', text: '特批原因' }), el('div', { class: 'trd-kv-v', text: p.reason || '—' })),
          ),
          auditFields.length ? el('div', { class: 'trd-kv' }, auditFields) : null,
          el('div', { class: 'trd-table-wrap' },
            el('table', { class: 'trd-table data-table' },
              el('thead', null, el('tr', null, el('th', { text: 'SKU' }), el('th', { text: '交易单位' }), el('th', { class: 'num', text: '最低基础数量' }), el('th', { class: 'num', text: '特批固定单价' }))),
              el('tbody', null, rules.map((r) => el('tr', null,
                el('td', { class: 'mono', text: r.sku }),
                el('td', { text: r.unit }),
                el('td', { class: 'num', text: String(r.min_base_quantity) }),
                el('td', { class: 'num trd-strong', text: fmtPriceYuan(host, r.unit_price_cents) }),
              )))),
          ),
          el('div', { class: 'form-grid' },
            el('div', { class: 'field' },
              el('label', { class: 'trd-label', htmlFor: approverId }, '批准人 / 操作人标识', curStatus === 'pending' ? el('span', { class: 'req', text: '*' }) : null),
              approverInp, approverErr,
              el('div', { class: 'field-hint', id: approverHintId, text: '单用户版批准人为操作记录，不宣称多人身份认证；AI 不得代批准。' })),
            el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: noteId, text: '审核备注' }), noteInp),
          ),
          el('div', { class: 'banner warn' }, icon('alert'),
            el('span', { text: '改动已批准特批的内容需复制为新草稿重新审批；撤销后新报价回到正常基准价与折扣（例如 ¥2.80 → 九折 ¥2.52），旧单仍按原快照 ¥2.40 不变。' })),
          globalErr,
        ));
      },
      footer: (f) => {
        f.append(el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', onClick: () => entry.close() }), ...availActions);
      },
    });
  }

  // ---------------- 批量调价（先预览前后数量与金额，再一次提交一个价表多行） ----------------
  function openBatchAdjustModal() {
    // Only the current tab's lists have been loaded. Pin their revisions until submit.
    const adjKind = state.tab;
    const batchLists = state.items.slice();
    const selectedIds = new Set(); // 必须明确选中调价范围。
    let skuFilter = '';
    let method = adjKind === 'discount' ? 'delta_bps' : 'delta_yuan';
    let valueRaw = '';
    let preview = null; // { groups: [{list, newRules, changedRows, rows:[...]}], summary }
    let step = 'form';
    let busy = false;
    const countLabel = el('span', { class: 'trd-label' });

    const bodyHolder = el('div');
    const footHolder = el('div');
    let modalEntry = null;

    function computePreview() {
      preview = null;
      const lists = batchLists.filter((p) => p.kind === adjKind && selectedIds.has(p.id));
      const isDisc = adjKind === 'discount';
      const q = skuFilter.trim().toLowerCase();
      let totalRules = 0;
      let matchedRules = 0;
      let changedCount = 0;
      let invalidCount = 0;
      let beforeSum = 0; // 按 min_base_quantity × 单价 汇总调价前后金额（元分），衡量整体调价规模
      let afterSum = 0;
      const groups = [];
      const details = [];

      for (const list of lists) {
        const srcRules = Array.isArray(list.rules) ? list.rules : [];
        const newRules = cleanRulesForSave(srcRules, adjKind);
        const rows = [];
        let listChanged = 0;
        srcRules.forEach((r, i) => {
          totalRules++;
          const matchesSku = !q || String(r.sku || '').toLowerCase().includes(q);
          const item = {
            listId: list.id, listCode: list.code, listName: list.name,
            sku: r.sku, unit: r.unit, minQty: r.min_base_quantity, idx: i,
            before: isDisc ? Number(r.discount_bps) : Number(r.unit_price_cents),
            after: isDisc ? Number(r.discount_bps) : Number(r.unit_price_cents),
            changed: false, invalid: false, matched: matchesSku, err: '',
          };
          if (matchesSku) {
            matchedRules++;
            try {
              if (isDisc) {
                const b = Number(r.discount_bps);
                if (method === 'set_bps') item.after = strictIntBps(valueRaw, '目标折扣');
                else item.after = b + strictDeltaBps(valueRaw);
                if (item.after < 1 || item.after > 10000) { item.invalid = true; item.err = '折扣超出 1–10000 范围'; }
              } else {
                const c = Number(r.unit_price_cents);
                if (method === 'set_yuan') item.after = parseYuanToCents(valueRaw, '统一单价');
                else if (method === 'delta_yuan') item.after = c + parseSignedCents(valueRaw);
                else if (method === 'pct') {
                  const bpsDelta = parseSignedBpsFromPct(valueRaw);
                  // 整数运算四舍五入到分，避免浮点精度问题
                  const delta = Math.round((c * bpsDelta) / 10000);
                  item.after = c + delta;
                }
                if (!Number.isSafeInteger(item.after) || item.after < 1 || item.after > MAX_CENTS) {
                  item.invalid = true; item.err = '调整后单价超出 1 分～上限范围';
                }
              }
            } catch (err) {
              item.invalid = true;
              item.err = err.message || '参数错误';
            }
          }
          item.changed = matchesSku && !item.invalid && item.before !== item.after;
          if (item.changed) {
            newRules[i][isDisc ? 'discount_bps' : 'unit_price_cents'] = item.after;
            changedCount++;
            listChanged++;
          }
          if (item.invalid) invalidCount++;

          // The quantity threshold is measured in base units, not an order quantity.
          if (!isDisc && matchesSku) {
            beforeSum += item.before;
            afterSum += item.invalid ? item.before : item.after;
          }
          rows.push(item);
          if (item.matched) details.push(item);
        });
        if (listChanged > 0) groups.push({ list, newRules, changedCount: listChanged });
      }

      // 汇总数量口径：规则行数（调整前 N 行 → 调整后 N 行）+ 单条金额与按起订量合计金额
      const beforeMin = details.length && !isDisc ? Math.min(...details.map((d) => d.before)) : null;
      const beforeMax = details.length && !isDisc ? Math.max(...details.map((d) => d.before)) : null;
      const afterMin = details.length && !isDisc ? Math.min(...details.map((d) => d.invalid ? d.before : d.after)) : null;
      const afterMax = details.length && !isDisc ? Math.max(...details.map((d) => d.invalid ? d.before : d.after)) : null;

      preview = {
        lists, groups, details, totalRules, matchedRules, changedCount, invalidCount,
        beforeSum: isDisc ? null : beforeSum, afterSum: isDisc ? null : afterSum,
        beforeMin, beforeMax, afterMin, afterMax, isDisc,
      };
    }

    function strictDeltaBps(raw) {
      const s = String(raw || '').trim();
      if (!/^[+-]?\d+$/.test(s)) throw new Error('折扣增减须为整数 bps（如 +100 表示多收 1% 即折扣收紧）');
      const n = Number(s);
      if (!Number.isSafeInteger(n) || Math.abs(n) > 10000) throw new Error('bps 调整量绝对值不能超过 10000');
      return n;
    }
    function parseSignedCents(raw) {
      const s = String(raw || '').trim();
      if (!/^[+-]?\d+(\.\d{1,2})?$/.test(s) || s === '0' || s === '+0.00' || s === '-0.00') {
        // 允许 0 但预览为不变，这里只严格校验格式
        if (!/^[+-]?\d+(\.\d{1,2})?$/.test(s)) throw new Error('调整金额格式不正确（支持 ±金额，如 +0.50 或 -0.20）');
        return 0;
      }
      const neg = s.startsWith('-');
      const clean = s.replace(/^[+-]/, '');
      const [ip, dp = ''] = clean.split('.');
      const cents = Number(ip) * 100 + Number((dp + '00').slice(0, 2));
      if (!Number.isSafeInteger(cents)) throw new Error('调整金额过大');
      return neg ? -cents : cents;
    }
    function parseSignedBpsFromPct(raw) {
      const s = String(raw || '').trim();
      if (!/^[+-]?(\d+(\.\d{1,2})?|\.\d{1,2})$/.test(s)) throw new Error('调整百分比格式不正确（如 +5 表示涨 5%，-3.5 表示降 3.5%）');
      const pct = Number(s);
      if (!Number.isFinite(pct) || Math.abs(pct) >= 100) throw new Error('调整幅度须在 -100% 到 +100% 之间（降幅至少保留 1 分）');
      return Math.round(pct * 100);
    }

    let formSeq = 0;
    function renderForm() {
      clear(bodyHolder);
      clear(footHolder);
      const candidates = batchLists.filter(p => p.kind === adjKind);
      const kindSeg = el('span', { class: 'tag tag-neutral', text: KIND_LABELS[adjKind] });

      const isDisc = adjKind === 'discount';
      const methods = isDisc
        ? [{ k: 'set_bps', label: '统一设为折扣 bps' }, { k: 'delta_bps', label: '按 bps 增减（如 -100）' }]
        : [{ k: 'delta_yuan', label: '单价加减固定金额（元）' }, { k: 'pct', label: '按百分比调整（%）' }, { k: 'set_yuan', label: '统一设为指定单价（元）' }];

      const methodSel = el('select', { id: 'trd-batch-method', class: 'select', onChange: (e) => { method = e.target.value; preview = null; renderForm(); } },
        methods.map((m) => el('option', { value: m.k, text: m.label, selected: m.k === method })));

      const valPh = method === 'delta_yuan' ? '如 0.50 或 -0.20（元）' : method === 'pct' ? '如 5 或 -3.5（%）' : method === 'set_yuan' ? '如 3.20（元）' : method === 'delta_bps' ? '如 -100（即折扣加深 1%）' : '如 9000（九折）';
      const valInp = el('input', {
        type: 'text', id: 'trd-batch-value', class: 'input', placeholder: valPh, value: valueRaw,
        onInput: (e) => { valueRaw = e.target.value; },
      });

      const quickBtns = isDisc
        ? el('div', { class: 'trd-row', style: 'margin-top:6px;' },
            [['九折(9000)', '9000'], ['八五折(8500)', '8500'], ['九五折(9500)', '9500']].map(([l, v]) => el('button', {
              type: 'button', class: 'btn btn-ghost btn-sm', text: l, onClick: () => { valueRaw = v; valInp.value = v; },
            })))
        : null;

      const updateSelectedCount = () => { countLabel.textContent = `选择价表（已选 ${selectedIds.size} 张）`; };
      updateSelectedCount();
      const listsBox = el('div', { role: 'group', 'aria-label': '选择要调价的价表', style: 'max-height:210px;overflow-y:auto;border:1px solid var(--trd-border);border-radius:10px;' },
        candidates.length ? candidates.map((p) => {
          const chk = el('input', {
            type: 'checkbox', checked: selectedIds.has(p.id),
            onChange: (e) => { if (e.target.checked) selectedIds.add(p.id); else selectedIds.delete(p.id); updateSelectedCount(); },
          });
          return el('label', { style: 'display:flex;align-items:center;gap:10px;padding:8px 12px;border-bottom:1px solid var(--trd-border);cursor:pointer;' },
            chk,
            el('div', { class: 'trd-grow' },
              el('div', { class: 'trd-strong trd-small', text: (p.code || '') + ' · ' + (p.name || '') }),
              el('div', { class: 'trd-small text-muted' }, (Array.isArray(p.rules) ? p.rules.length : 0) + ' 行规则 · 有效期 ' + (p.valid_from || '') + ' 至 ' + (p.valid_to || '长期') + (p.active === false ? ' · 已停用' : ''))),
          );
        }) : el('div', { style: 'padding:16px;text-align:center;', class: 'text-muted trd-small' }, '当前类型下暂无已加载的价表（请先在列表中加载，或切换标签）'));

      bodyHolder.appendChild(el('div', { class: 'trd-stack' },
        el('div', { class: 'banner info' }, icon('alert'),
          el('span', { text: '勾选价表，输入调价幅度后点击「生成调价预览」。可按 SKU 缩小调价范围。' })),
        el('div', { class: 'field' }, el('span', { class: 'trd-label', text: '目标价表类别' }), kindSeg),
        el('div', { class: 'form-grid' },
          el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: 'trd-batch-method', text: '调整方式' }), methodSel),
          el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: 'trd-batch-value', text: '调整数值' }), valInp, quickBtns),
          el('div', { class: 'field span-2' },
            el('label', { class: 'trd-label', htmlFor: 'trd-batch-sku', text: '仅调整匹配 SKU 的行（选填，模糊匹配 SKU；留空则调整所选价表全部规则）' }),
            el('input', { type: 'text', id: 'trd-batch-sku', class: 'input', placeholder: '如 W500 或 WATER', value: skuFilter, onInput: (e) => { skuFilter = e.target.value; } })),
        ),
        el('div', { class: 'field' },
          el('div', { class: 'trd-row', style: 'justify-content:space-between;' },
            countLabel,
            el('div', { class: 'trd-row', style: 'gap:4px;' },
              el('button', { type: 'button', class: 'btn btn-text btn-sm', text: '全选', onClick: () => { candidates.forEach((p) => selectedIds.add(p.id)); renderForm(); } }),
              el('button', { type: 'button', class: 'btn btn-text btn-sm', text: '清空', onClick: () => { selectedIds.clear(); renderForm(); } }))),
          listsBox),
      ));

      const previewBtn = el('button', {
        type: 'button', class: 'btn btn-primary', text: '生成调价预览',
        onClick: () => {
          if (!selectedIds.size) { notify(host, '请至少选择一个要调价的价表', true); return; }
          if (!valueRaw.trim()) { notify(host, '请输入调整数值', true); valInp.focus(); return; }
          // 先全局试算参数合法性
          try {
            if (isDisc && method === 'set_bps') strictIntBps(valueRaw, '折扣');
            else if (isDisc) strictDeltaBps(valueRaw);
            else if (method === 'set_yuan') parseYuanToCents(valueRaw, '单价');
            else if (method === 'delta_yuan') parseSignedCents(valueRaw);
            else parseSignedBpsFromPct(valueRaw);
          } catch (err) { notify(host, err.message, true); valInp.focus(); return; }
          computePreview();
          if (!preview || !preview.matchedRules) { notify(host, '所选范围没有匹配的规则行，未生成变更', true); return; }
          step = 'preview';
          renderPreview();
        },
      });
      footHolder.append(
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => modalEntry.close() }),
        previewBtn,
      );
    }

    let previewPage = 1;
    function renderPreview() {
      computePreview();
      clear(bodyHolder);
      clear(footHolder);
      const pv = preview;
      const statCard = (label, val, sub) => el('div', { class: 'stat' },
        el('div', { class: 'stat-label', text: label }), el('div', { class: 'stat-value', text: val }), el('div', { class: 'stat-sub', text: sub }));

      const stats = el('div', { class: 'trd-stats' },
        statCard('涉及价表', String(pv.groups.length) + ' 张', '已选 ' + pv.lists.length + ' 张 · 一次保存，整批生效'),
        statCard('变更规则行数', pv.changedCount + ' / ' + pv.totalRules, '受影响行数（调整前 ' + pv.matchedRules + ' 匹配行 → 调整后 ' + pv.changedCount + ' 变更行）'),
        pv.isDisc
          ? statCard('不变 / 异常行', (pv.matchedRules - pv.changedCount - pv.invalidCount) + ' / ' + pv.invalidCount, '折扣 bps 需在 1–10000 范围内')
          : statCard('单价值区间（前 → 后）', (fmtPriceYuan(host, pv.beforeMin) + ' ~ ' + fmtPriceYuan(host, pv.beforeMax)), '调整后 ' + fmtPriceYuan(host, pv.afterMin) + ' ~ ' + fmtPriceYuan(host, pv.afterMax)),
        pv.isDisc
          ? statCard('异常行（阻止提交）', String(pv.invalidCount), pv.invalidCount ? '请调整折扣幅度使全部行在 1–10000' : '全部折扣均在合法区间')
          : statCard('匹配行单价之和（非订单金额）', fmtPriceYuan(host, pv.afterSum), '调整前 ' + fmtPriceYuan(host, pv.beforeSum) + '（差额 ' + fmtPriceYuan(host, pv.afterSum - pv.beforeSum, { sign: true }) + '）'),
      );

      const pg = paginateLocal(pv.details, previewPage, 30);
      previewPage = pg.page;
      const tbody = el('tbody');
      for (const d of pg.items) {
        tbody.appendChild(el('tr', null,
          el('td', null, el('div', { class: 'cell-main mono', text: d.listCode }), el('div', { class: 'cell-sub', text: d.listName })),
          el('td', { class: 'mono', text: d.sku }),
          el('td', { text: d.unit }),
          el('td', { class: 'num', text: String(d.minQty) }),
          el('td', { class: 'num' }, el('span', { class: 'trd-diff-before', text: pv.isDisc ? bpsLabel(d.before) : fmtPriceYuan(host, d.before) })),
          el('td', { class: 'num' }, el('span', { class: d.invalid ? '' : 'trd-diff-after', text: pv.isDisc ? String(d.after) : fmtPriceYuan(host, d.invalid ? d.before : d.after) })),
          el('td', null, d.invalid ? el('span', { class: 'tag tag-low', text: '异常：' + d.err }) : (d.changed ? el('span', { class: 'tag tag-amber', text: '将变更' }) : el('span', { class: 'tag tag-neutral', text: '不变' }))),
        ));
      }

      bodyHolder.appendChild(el('div', { class: 'trd-stack' },
        pv.invalidCount ? el('div', { class: 'banner err' }, icon('alert'),
          el('span', { text: '有 ' + pv.invalidCount + ' 行调整后超出合法价格/折扣范围，已阻止提交。请返回修改调整数值，确保没有任何一行越界后再提交（避免部分生效）。' })) : null,
        stats,
        el('div', { class: 'panel' },
          el('div', { class: 'panel-head' },
            el('h3', { class: 'panel-title', text: '逐行前后对比明细' }),
            el('span', { class: 'trd-small text-muted', text: '仅显示参与匹配的行（共 ' + pv.details.length + ' 行）；未匹配行保持原值并原样包含在该价表提交中' })),
          el('div', { class: 'trd-table-wrap' },
            el('table', { class: 'trd-table data-table' },
              el('thead', null, el('tr', null,
                el('th', { text: '价表' }), el('th', { text: 'SKU' }), el('th', { text: '单位' }), el('th', { class: 'num', text: '最低数量' }),
                el('th', { class: 'num', text: '调整前' }), el('th', { class: 'num', text: '调整后' }), el('th', { text: '结论' }))),
              tbody)),
          renderPager({ key: 'batch-preview', page: previewPage, pageSize: 30, total: pv.details.length, onPage: (p) => { previewPage = p; renderPreview(); } }),
        ),
      ));

      const submitBtn = el('button', {
        type: 'button', class: 'btn btn-primary', disabled: pv.invalidCount > 0 || busy || !pv.groups.length,
        text: '确认提交 ' + pv.groups.length + ' 个价表（共变更 ' + pv.changedCount + ' 行）',
        onClick: submitBatch,
      });
      footHolder.append(
        el('button', { type: 'button', class: 'btn btn-secondary', text: '← 返回调整参数', disabled: busy, onClick: () => { step = 'form'; renderForm(); } }),
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', disabled: busy, onClick: () => modalEntry.close() }),
        submitBtn,
      );
    }

    async function submitBatch() {
      if (busy || !preview?.groups.length || preview.invalidCount) return;
      busy = true;
      // Submit exactly the reviewed payload; a retry must not apply the delta twice.
      preview.requestId ||= host.uuid();
      const items = preview.groups.map(g => ({
        id: g.list.id, expected_revision: g.list.revision, rules: g.newRules,
      }));
      clear(footHolder).appendChild(el('div', { class: 'trd-small text-muted' }, '正在一起保存所有选中价表…'));
      try {
        await host.action('save_price_batch', { request_id: preview.requestId, items });
      } catch (err) {
        busy = false;
        const rejected = err.httpStatus >= 400 && err.httpStatus < 500;
        clear(footHolder).append(
          el('span', { class: 'trd-small', text: (rejected ? '本批未写入：' : '提交结果未知：') + errMessage(err) }),
          el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭并刷新',
            onClick: () => { modalEntry.close(true); loadLists({ silent: true }); } }),
          el('button', { type: 'button', class: 'btn btn-primary', text: rejected ? '重新调整' : '重试原请求',
            onClick: rejected ? () => { step = 'form'; renderForm(); } : submitBatch }));
        return;
      }
      busy = false;
      modalEntry.close(true);
      notify(host, `调价完成：${items.length} 张价表，共 ${preview.changedCount} 行。`);
      await host.refresh();
      await loadLists({ silent: true });
    }

    modalEntry = openModal({
      title: '批量调价',
      subtitle: '先预览变更，再一次性保存。若任一价表已被修改，整批不会生效。',
      dirty: () => busy || !!valueRaw.trim() || selectedIds.size > 0,
      size: 'xl',
      renderBody: (b) => { b.appendChild(bodyHolder); renderForm(); },
      footer: (f) => { f.appendChild(footHolder); },
    });
  }

  // ---------------- 报价试算面板 ----------------
  let quotePanelCleanup = null;
  function renderQuotePanel(container, prefill = {}) {
    clear(container);
    const qs = {
      partner_id: prefill.partner_id || '',
      sku: prefill.sku || '',
      skuName: prefill.skuName || '',
      unit: prefill.unit || '',
      quantity: String(prefill.quantity || 10),
      units: [],
      unitsLoading: false,
      options: null,
      optionsLoading: false,
      loading: false,
      result: null,
      error: null,
      partnerList: state.partners.filter((p) => p.active !== false),
      reqSeq: 0,
    };

    const resultBox = el('div', { 'aria-live': 'polite' });
    const optionsBox = el('div');
    function invalidateQuote() {
      qs.reqSeq++;
      qs.result = null;
      qs.loading = false;
      clear(resultBox);
    }
    container.addEventListener('input', invalidateQuote);
    container.addEventListener('change', invalidateQuote);
    let partnerSelectEl;
    const renderPartnerSelect = () => {
      const sel = el('select', { id: 'trd-quote-partner', class: 'select' },
        el('option', { value: '', text: '散客 / 不指定客户（仅匹配通用规则）' }),
        qs.partnerList.map((p) => el('option', {
          value: String(p.id),
          text: (p.code || '') + ' · ' + (p.name || '') + (p.price_group ? '（组：' + p.price_group + '）' : '') + (p.contact ? ' · ' + p.contact : ''),
          selected: String(p.id) === String(qs.partner_id),
        })),
      );
      sel.addEventListener('change', (e) => { qs.partner_id = e.target.value; loadTradeOptions(); });
      return sel;
    };
    partnerSelectEl = renderPartnerSelect();
    const partnerSelectHolder = el('div', null, partnerSelectEl);

    // 客户列表异步补齐后重绘下拉（仅替换 select 本身，保留 label）
    const ensureActivePartners = async () => {
      try {
        const res = unwrapData(await host.action('list_partners', { kind: 'customer', active: true }));
        if (state.destroyed) return;
        qs.partnerList = (Array.isArray(res.items) ? res.items : []).filter((p) => p.active !== false);
        partnerSelectEl = renderPartnerSelect();
        clear(partnerSelectHolder).appendChild(partnerSelectEl);
      } catch (_) { /* 保留缓存 */ }
    };
    ensureActivePartners();

    const pickerBox = el('div');
    const skuPicker = new ProductPicker({
      host,
      id: 'trd-quote-sku',
      ariaLabel: '商品 SKU',
      value: qs.sku ? { sku: qs.sku, name: qs.skuName } : null,
      placeholder: '点击搜索商品 SKU 或名称…',
      onChange: (p) => {
        qs.sku = p.sku;
        qs.skuName = p.name || '';
        qs.unit = '';
        qs.units = [];
        renderUnitControl();
        loadUnits();
        loadTradeOptions();
      },
    });
    pickerBox.appendChild(skuPicker.root);

    const unitWrap = el('div', { class: 'field' });
    function renderUnitControl() {
      clear(unitWrap);
      const unitControlId = qs.units.length ? 'trd-quote-unit' : 'trd-quote-unit-input';
      unitWrap.appendChild(el('label', { class: 'trd-label', htmlFor: unitControlId }, '交易单位', el('span', { class: 'req', text: '*' })));
      if (qs.units.length) {
        const sel = el('select', { id: 'trd-quote-unit', class: 'select' },
          qs.units.map((u) => el('option', {
            value: u.unit,
            text: u.unit + '（1 ' + u.unit + ' = ' + u.unit_factor + ' ' + (u.base_unit || '最小单位') + '）' + (u.sale_default ? ' · 默认' : ''),
            selected: u.unit === qs.unit,
          })));
        sel.addEventListener('change', (e) => { qs.unit = e.target.value; });
        unitWrap.appendChild(sel);
      } else {
        const inp = el('input', { type: 'text', id: 'trd-quote-unit-input', class: 'input', placeholder: qs.sku ? '输入交易单位（如 瓶、箱）' : '请先选择商品', value: qs.unit, onInput: (e) => { qs.unit = e.target.value; } });
        unitWrap.appendChild(inp);
        if (qs.sku && !qs.unitsLoading) {
          unitWrap.appendChild(el('div', { class: 'field-hint', text: '未获取到已配置单位列表，可直接输入单位；未配置单位将由服务端报 UNIT_MISMATCH。' }));
        }
      }
    }

    const qtyInp = el('input', { type: 'text', id: 'trd-quote-qty', inputmode: 'numeric', class: 'input', value: qs.quantity, placeholder: '正整数' });
    qtyInp.addEventListener('input', (e) => { qs.quantity = e.target.value; });

    async function loadUnits() {
      invalidateQuote();
      if (!qs.sku) return;
      const sku = qs.sku;
      qs.unitsLoading = true;
      try {
        const res = unwrapData(await host.action('list_product_units', { sku }));
        if (state.destroyed || qs.sku !== sku) return;
        const items = (res.items || []).filter(u => u.active !== false).map(u => ({ ...u, base_unit: res.base_unit }));
        qs.units = items;
        if (!items.some(u => u.unit === qs.unit)) {
          const def = items.find(u => u.sale_default) || items.find(u => u.is_base) || items[0];
          qs.unit = def ? def.unit : (res.base_unit || '');
        }
      } catch (err) {
        if (qs.sku === sku) resultBox.appendChild(fieldErrorBanner(errMessage(err)));
      } finally {
        if (qs.sku === sku) { qs.unitsLoading = false; renderUnitControl(); }
      }
    }

    async function loadTradeOptions() {
      if (!qs.sku) { clear(optionsBox); return; }
      const sku = qs.sku;
      qs.optionsLoading = true;
      try {
        const res = unwrapData(await host.action('get_trade_options', { kind: 'sale', sku }));
        if (qs.sku === sku) qs.options = res;
      } catch (err) {
        if (qs.sku === sku) qs.options = { error: errMessage(err) };
      } finally {
        if (qs.sku === sku) { qs.optionsLoading = false; renderOptionsBox(); }
      }
    }

    function renderOptionsBox() {
      clear(optionsBox);
      if (!qs.sku) return;
      if (qs.optionsLoading) {
        optionsBox.appendChild(el('div', { class: 'trd-small text-muted' }, '正在查询开单可选单位（get_trade_options）…'));
        return;
      }
      const o = qs.options;
      if (!o) return;
      if (o.error) {
        optionsBox.appendChild(el('div', { class: 'trd-small trd-faint' }, '开单选项速查暂不可用：' + o.error));
        return;
      }
      const units = Array.isArray(o.units) ? o.units : [];
      optionsBox.appendChild(el('div', { class: 'trd-chips', style: 'align-items:center;' },
        el('span', { class: 'trd-small text-muted', text: '开单可选单位（默认：' + (o.default_unit || '—') + '，基础单位：' + (o.base_unit || '—') + '）' }),
        ...units.map((u) => el('button', {
          type: 'button', class: 'trd-chip' + (u.unit === qs.unit ? ' is-active' : ''),
          'aria-pressed': u.unit === qs.unit ? 'true' : 'false',
          style: 'cursor:pointer;',
          onClick: () => { invalidateQuote(); qs.unit = u.unit; renderUnitControl(); renderOptionsBox(); },
        }, el('span', { class: 'trd-strong', text: u.unit }), el('span', { class: 'text-muted', text: '×' + u.unit_factor }))),
      ));
    }

    async function runQuote() {
      clear(resultBox);
      qs.error = null;
      let quantity;
      try {
        if (!qs.sku) throw new Error('请先选择试算商品 SKU');
        quantity = strictPosInt(qs.quantity, '数量');
        if (!String(qs.unit || '').trim()) throw new Error('请选择或填写交易单位');
      } catch (e) {
        resultBox.appendChild(fieldErrorBanner(e.message));
        return;
      }
      qs.loading = true;
      const seq = ++qs.reqSeq;
      resultBox.appendChild(el('div', { class: 'panel panel-body', style: 'text-align:center;' },
        el('span', { class: 'text-muted' }, '正在向服务端请求报价试算（resolve_price）…')));

      try {
        const args = { sku: qs.sku, unit: qs.unit.trim(), quantity };
        if (qs.partner_id) args.partner_id = qs.partner_id;
        const res = unwrapData(await host.action('resolve_price', args));
        if (state.destroyed || seq !== qs.reqSeq) return;
        qs.result = res;
        renderQuoteResult(res);
      } catch (err) {
        if (state.destroyed || seq !== qs.reqSeq) return;
        renderQuoteError(err, argsSummary(quantity));
      } finally {
        if (seq === qs.reqSeq) qs.loading = false;
      }
    }

    function argsSummary(qty) {
      return { sku: qs.sku, unit: qs.unit, quantity: qty, partner_id: qs.partner_id || '（散客/未指定）' };
    }

    function renderQuoteError(err, summary) {
      clear(resultBox);
      const code = String((err && err.code) || 'QUOTE_FAILED');
      const hints = {
        PRICE_NOT_FOUND: '没有任何基准售价（标准/客户专价/客户组价）或特批命中该 SKU + 交易单位 + 数量。请前往对应价表配置标准售价或适用客户价；系统不会回退到成本价或 0。',
        PRICE_CONFLICT: '命中了多条相同优先级、相同数量门槛且有效期重叠的规则，服务端拒绝模糊取价。请检查相关价表的生效/截止日期或门槛设置。',
        UNIT_MISMATCH: '该商品未配置此交易单位。请到「商品单位」页面为当前 SKU 配置对应包装及换算倍率。',
        INVALID_ARGUMENT: '请求参数未通过服务端校验，请检查数量是否为正整数、单位名称是否正确。',
      };
      resultBox.appendChild(el('div', { class: 'panel' },
        el('div', { class: 'panel-body trd-stack' },
          el('div', { class: 'banner err' },
            icon('alert'),
            el('div', null,
              el('div', { class: 'trd-strong', text: '报价未成功 [' + code + ']：' + errMessage(err) }),
              hints[code] ? el('div', { class: 'trd-small', style: 'margin-top:5px;', text: hints[code] }) : null)),
          el('div', { class: 'trd-small text-muted' },
            '本次试算条件：客户 ' + summary.partner_id + ' · 商品 ' + summary.sku + ' · ' + summary.quantity + ' ' + summary.unit),
          code === 'UNIT_MISMATCH' ? el('button', { type: 'button', class: 'btn btn-secondary btn-sm', style: 'width:fit-content;', onClick: () => { if (host.openView) host.openView('units', { sku: summary.sku }); } }, '前往商品单位配置') : null,
        ),
      ));
    }

    function renderQuoteResult(data) {
      clear(resultBox);
      const src = data.price_source || 'standard';
      const baseUnit = data.base_unit || '';
      const unit = data.unit || '';
      const factor = data.unit_factor != null ? data.unit_factor : '—';
      const baseQty = data.base_quantity != null ? data.base_quantity : '—';

      const saleQty = Number(data.quantity != null ? data.quantity : qs.quantity) || 1;
      // 按此报价开销售单：带上客户、商品、交易单位、数量并开启自动报价，进入开单页
      const saleBtn = el('button', {
        type: 'button', class: 'btn btn-secondary', style: 'margin-top:10px;',
        onClick: () => {
          const prefill = { sku: qs.sku, unit: data.unit || qs.unit, quantity: saleQty, auto_price: true };
          if (qs.partner_id) prefill.partner_id = qs.partner_id;
          if (typeof host.openDocumentModal === 'function') host.openDocumentModal('sale', prefill);
          else notify(host, '开单模块未加载，无法打开销售单', true);
        },
      }, icon('cart'), '按此报价开销售单');
      const hero = el('div', { class: 'trd-quote-hero' },
        el('div', null,
          el('div', { class: 'trd-small text-muted', text: '成交单价' }),
          el('div', { class: 'trd-quote-price' }, fmtPriceYuan(host, data.unit_price_cents), el('small', { text: '/ ' + unit })),
          el('div', { class: 'trd-row', style: 'margin-top:10px;' },
            el('span', { class: 'tag tag-neutral', text: '价格来源：' + priceSourceLabel(src) }),
            data.price_rule_id ? el('span', { class: 'tag tag-neutral' }, '命中规则：', el('span', { class: 'mono', text: String(data.price_rule_id) })) : null,
          ),
        ),
        el('div', { class: 'trd-quote-total' },
          el('div', { class: 'trd-small text-muted', text: '合计金额（' + (data.quantity != null ? data.quantity : qs.quantity) + ' ' + unit + '）' }),
          el('div', { class: 'trd-quote-total-val', text: fmtMoney(host, data.total_cents) }),
          el('div', { class: 'trd-small text-muted', style: 'margin-top:6px;', text: '扣减最小单位：' + baseQty + ' ' + baseUnit + '（1 ' + unit + ' = ' + factor + ' ' + baseUnit + '）' }),
          saleBtn,
        ),
      );

      const explain = el('div', { class: 'trd-explain' },
        el('div', { class: 'trd-explain-title' }, '取价说明'),
        el('div', { style: 'white-space:pre-wrap;', text: data.explanation || '服务端未返回文字说明，请参考下方命中规则、基准价与折扣。' }),
      );

      const baseCents = data.base_price_cents;
      const bps = data.discount_bps;
      const refBar = el('div', { class: 'stat-strip' },
        el('div', { class: 'stat' },
          el('div', { class: 'stat-label', text: '基准单价' }),
          el('div', { class: 'stat-value', text: baseCents != null ? fmtPriceYuan(host, baseCents) : '—' }),
          el('div', { class: 'stat-sub', text: src === 'special' ? '特批价直接生效，基准价仅供参考' : '当前匹配的基准价' })),
        el('div', { class: 'stat' },
          el('div', { class: 'stat-label', text: '适用折扣' }),
          el('div', { class: 'stat-value', style: 'font-size:18px;', text: bps != null ? bpsLabel(bps) : '未叠加折扣' }),
          el('div', { class: 'stat-sub', text: '特批固定价不再叠加折扣' })),
        el('div', { class: 'stat' },
          el('div', { class: 'stat-label', text: '报价指纹' }),
          el('div', { class: 'mono trd-strong', style: 'font-size:13px;word-break:break-all;padding:4px 0;', text: data.quote_ref || '—' }),
          el('button', {
            type: 'button', class: 'btn btn-text btn-xs', style: 'padding-left:0;align-self:flex-start;',
            text: '复制 quote_ref',
            onClick: async () => {
              try { if (navigator.clipboard) await navigator.clipboard.writeText(String(data.quote_ref || '')); notify(host, '已复制 quote_ref'); }
              catch (_) { notify(host, '复制失败，请手动选中复制', true); }
            },
          })),
      );

      const excl = Array.isArray(data.excluded) ? data.excluded : [];
      const exclBox = el('div', { class: 'panel' },
        el('div', { class: 'panel-head' },
          el('h3', { class: 'panel-title', text: '被排除的规则（未参与本次成交）' }),
          el('span', { class: 'tag' + (excl.length ? ' tag-amber' : ''), text: excl.length + ' 条' })),
        excl.length
          ? el('div', { class: 'panel-body trd-excl-list' },
              excl.map((it) => el('div', { class: 'trd-excl-item' },
                el('span', { class: 'trd-excl-code', title: String(it.code || ''), text: it.code || '（未标注规则）' }),
                el('span', { class: 'trd-grow', text: it.reason || '未命中适用条件' }),
              )))
          : el('div', { class: 'panel-body trd-small text-muted', text: '没有被排除的候选规则（或规则集为空 / 唯一命中）。' }),
      );

      resultBox.appendChild(el('div', { class: 'trd-stack' },
        hero, explain, refBar, exclBox,
        el('div', { class: 'banner' },
          el('span', { class: 'trd-small', text: '开单保存前会再次核价；客户、包装、数量或价表变更后请重新确认价格。' })),
      ));
    }

    renderUnitControl();

    const runBtn = el('button', { type: 'button', class: 'btn btn-primary', onClick: runQuote }, icon('calc'), '立即试算报价');
    container.appendChild(el('div', { class: 'trd-stack' },
      el('div', { class: 'panel' },
        el('div', { class: 'panel-head' },
          el('h3', { class: 'panel-title', text: '报价试算' }),
          el('span', { class: 'trd-small text-muted', text: '只读试算，不扣库存、不落单' })),
        el('div', { class: 'panel-body' },
          el('div', { class: 'trd-quote-grid form-grid' },
            el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: 'trd-quote-partner', text: '客户' }), partnerSelectHolder),
            el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: 'trd-quote-sku' }, '商品 SKU', el('span', { class: 'req', text: '*' })), pickerBox),
            unitWrap,
            el('div', { class: 'field' }, el('label', { class: 'trd-label', htmlFor: 'trd-quote-qty' }, '交易数量', el('span', { class: 'req', text: '*' })), qtyInp),
          ),
          el('div', { class: 'trd-row trd-quote-actions' },
            optionsBox,
            runBtn,
          ),
        ),
      ),
      resultBox,
    ));

    // 若预填了 sku 自动加载单位
    if (qs.sku) { loadUnits(); loadTradeOptions(); }

    quotePanelCleanup = () => {
      container.removeEventListener('input', invalidateQuote);
      container.removeEventListener('change', invalidateQuote);
      skuPicker.destroy(); qs.reqSeq++;
    };
  }

  // ---------------- 主列表与页面骨架 ----------------
  const KIND_LABELS = { standard: '标准售价', customer: '客户价格表', special: '特批价格表', discount: '折扣价格表', quote: '报价试算' };
  function statusText(p) { return (STATUS_META[p.status] || {}).label || p.status || '草稿'; }
  function emptyArt(iconName) {
    return host && typeof host.emptyArt === 'function' ? host.emptyArt() : el('div', { class: 'trd-empty-icon' }, icon(iconName || 'tag'));
  }

  let tabsEl, toolbarEl, noticeEl, contentEl, pageActionsBox, pageDescEl;
  const debouncedSearch = debounce(() => { state.page = 1; loadLists({ silent: true }); }, 260);
  let toolbarSearchInput = null;
  let toolbarBuiltForTab = null;

  // 页头：说明随当前标签 / 报价试算变化；操作固定为 报价试算（返回价表）· 批量调价 · 新建价表
  function renderPageChrome() {
    if (!pageActionsBox) return;
    const inQuote = state.tab === 'quote';
    if (pageDescEl) pageDescEl.textContent = inQuote ? KIND_HINTS.quote : (KIND_HINTS[state.tab] || '');
    clear(pageActionsBox);
    const btns = [
      el('button', { type: 'button', class: 'btn btn-secondary', onClick: () => switchTab(inQuote ? 'standard' : 'quote') },
        icon('calc'), inQuote ? '返回价表' : '报价试算'),
      !inQuote && state.tab !== 'special' ? el('button', { type: 'button', class: 'btn btn-secondary', text: '批量调价', onClick: openBatchAdjustModal }) : null,
      !inQuote ? el('button', { type: 'button', class: 'btn btn-primary', onClick: () => openPriceEditor({ initialTabKind: state.tab }) }, icon('plus'), '新建价表') : null,
    ];
    btns.filter(Boolean).forEach((b) => pageActionsBox.appendChild(b));
  }

  function switchTab(key) {
    if (state.tab === key) return;
    quotePanelCleanup && quotePanelCleanup();
    quotePanelCleanup = null;
    state.tab = key;
    state.page = 1;
    state.query = '';
    state.scopeFilter = '';
    state.statusFilter = '';
    renderTabs();
    renderPageChrome();
    if (state.tab === 'quote') {
      state.loading = false; state.error = '';
      renderList();
    } else {
      loadLists();
    }
  }

  function renderToolbar() {
    if (toolbarBuiltForTab !== state.tab) {
      buildToolbar();
      toolbarBuiltForTab = state.tab;
    }
    toolbarEl.hidden = state.tab === 'quote';
  }

  function buildToolbar() {
    clear(toolbarEl);
    if (state.tab === 'quote') { toolbarEl.hidden = true; return; }
    toolbarEl.hidden = false;

    toolbarSearchInput = el('input', {
      type: 'search', placeholder: '搜索编号、名称、价格组、客户名或 SKU…', value: state.query, 'aria-label': '搜索价格表', autocomplete: 'off',
      onInput: (e) => { state.query = e.target.value; debouncedSearch(); },
    });
    const searchBox = el('div', { class: 'search-field' }, icon('search'), toolbarSearchInput);

    const activeSel = el('select', {
      class: 'select auto', 'aria-label': '启停筛选',
      onChange: (e) => { state.activeFilter = e.target.value; state.page = 1; loadLists({ silent: true }); },
    },
      el('option', { value: '', text: '全部启停', selected: state.activeFilter === '' }),
      el('option', { value: 'true', text: '仅启用', selected: state.activeFilter === 'true' }),
      el('option', { value: 'false', text: '仅停用', selected: state.activeFilter === 'false' }),
    );
    toolbarEl.append(searchBox, activeSel);

    if (state.tab === 'customer') {
      toolbarEl.appendChild(el('select', {
        class: 'select auto', 'aria-label': '适用范围筛选',
        onChange: (e) => { state.scopeFilter = e.target.value; state.page = 1; renderList(); },
      },
        el('option', { value: '', text: '全部适用范围', selected: state.scopeFilter === '' }),
        el('option', { value: 'partner', text: '仅客户专价', selected: state.scopeFilter === 'partner' }),
        el('option', { value: 'group', text: '仅客户组价', selected: state.scopeFilter === 'group' }),
      ));
    }

    if (state.tab === 'special') {
      toolbarEl.appendChild(el('select', {
        class: 'select auto', 'aria-label': '审核状态筛选',
        onChange: (e) => { state.statusFilter = e.target.value; state.page = 1; renderList(); },
      },
        el('option', { value: '', text: '全部审核状态', selected: state.statusFilter === '' }),
        ...Object.entries(STATUS_META).map(([k, m]) => el('option', { value: k, text: m.label, selected: state.statusFilter === k })),
      ));
    }
  }

  function renderList() {
    renderToolbar();
    if (!contentEl || state.destroyed) return;
    clear(contentEl);
    clear(noticeEl);

    if (state.tab === 'quote') {
      quotePanelCleanup && quotePanelCleanup();
      quotePanelCleanup = null;
      renderQuotePanel(contentEl, state.quotePrefill);
      state.quotePrefill = {};
      return;
    }

    const recovery = offerDraftRecovery();
    if (recovery) noticeEl.appendChild(recovery);

    const panel = el('div', { class: 'panel' });
    panel.appendChild(toolbarEl);
    contentEl.appendChild(panel);

    if (state.error && !state.items.length) {
      panel.appendChild(el('div', { class: 'panel-body' }, fieldErrorBanner(state.error, { onRetry: () => loadLists() })));
      return;
    }

    const list = filteredItems();
    if (state.loading && !state.items.length) {
      const sk = el('div', { class: 'panel-body trd-stack' });
      for (let i = 0; i < 4; i++) sk.appendChild(el('div', { class: 'trd-skeleton', style: 'height:38px;' }));
      panel.appendChild(sk);
      return;
    }
    if (state.error) {
      panel.appendChild(el('div', { class: 'panel-body', style: 'padding-bottom:0' }, fieldErrorBanner(state.error, { onRetry: () => loadLists({ silent: true }) })));
    }
    if (!list.length) {
      panel.appendChild(el('div', { class: 'empty-state compact' },
        emptyArt('tag'),
        el('p', { class: 'empty-title', text: '暂无匹配的价表' }),
        el('p', { class: 'empty-desc', text: state.query || state.scopeFilter || state.statusFilter || state.activeFilter ? '试试调整搜索或筛选条件。' : '点右上角「新建价表」开始维护价格。' }),
      ));
      return;
    }

    const pg = paginateLocal(list, state.page, state.pageSize);
    state.page = pg.page;

    const tbody = el('tbody');
    let detailSeq = 0;
    for (const p of pg.items) {
      const rules = Array.isArray(p.rules) ? p.rules : [];
      const detailId = 'trd-price-detail-' + (detailSeq++);
      const detailRow = el('tr', { id: detailId, hidden: true });
      const detailCell = el('td', { colspan: '7', style: 'background:var(--surface-soft);padding:12px 16px;' });

      const buildDetail = () => {
        clear(detailCell);
        const box = el('div', { class: 'trd-stack' },
          el('div', { class: 'trd-row', style: 'justify-content:space-between;' },
            el('span', { class: 'trd-small trd-strong', text: '明细规则（' + rules.length + ' 行）· ID: ' + (p.id || '—') }),
            p.reason ? el('span', { class: 'trd-small text-muted', text: '原因：' + p.reason }) : null),
          rules.length ? el('div', { class: 'trd-table-wrap trd-detail-rules' },
            el('table', { class: 'data-table' },
              el('thead', null, el('tr', null,
                el('th', { text: 'SKU' }), el('th', { text: '交易单位' }), el('th', { class: 'num', text: '最低基础数量' }),
                el('th', { class: 'num', text: p.kind === 'discount' ? '折扣 bps' : '单价' }))),
              el('tbody', null, rules.map((r) => el('tr', null,
                el('td', { class: 'mono trd-strong', text: r.sku }),
                el('td', { text: r.unit }),
                el('td', { class: 'num', text: String(r.min_base_quantity) }),
                el('td', { class: 'num', text: p.kind === 'discount' ? bpsLabel(r.discount_bps) : fmtPriceYuan(host, r.unit_price_cents) }),
              ))),
            )) : el('p', { class: 'trd-small text-muted', style: 'margin:0', text: '（该价表暂无明细规则）' }),
        );
        detailCell.appendChild(box);
      };
      detailRow.appendChild(detailCell);

      let expanded = false;
      const expandBtn = el('button', {
        type: 'button', class: 'btn btn-text btn-xs', text: rules.length + ' 行 ▾',
        'aria-expanded': 'false', 'aria-controls': detailId,
        'aria-label': '展开 ' + rules.length + ' 行明细',
      });
      expandBtn.onclick = (ev) => {
        ev.stopPropagation();
        expanded = !expanded;
        detailRow.hidden = !expanded;
        if (expanded) buildDetail();
        expandBtn.textContent = expanded ? (rules.length + ' 行 ▴') : (rules.length + ' 行 ▾');
        expandBtn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        expandBtn.setAttribute('aria-label', (expanded ? '收起 ' : '展开 ') + rules.length + ' 行明细');
      };

      const mainRow = el('tr', null,
        el('td', null,
          el('div', { class: 'mono trd-strong', text: p.code || '—' }),
          el('div', { class: 'cell-sub', text: 'v' + (p.revision != null ? p.revision : '—') })),
        el('td', { class: 'trd-wrap-cell' },
          el('div', { class: 'cell-main', text: p.name || '—' }),
          p.reason ? el('div', { class: 'cell-sub trd-ellipsis', style: 'max-width:240px;', title: p.reason, text: p.reason }) : null),
        el('td', null, scopeBadge(p)),
        el('td', null,
          el('div', { class: 'cell-sub num', text: (p.valid_from || '—') + ' ~ ' + (p.valid_to || '长期') }),
          el('div', { style: 'margin-top:3px;' }, validityBadge(p))),
        el('td', null, expandBtn),
        el('td', null, (() => {
          if (p.kind === 'special') {
            const st = STATUS_META[p.status || 'draft'] || { label: p.status, cls: 'tag-neutral' };
            return el('div', { class: 'trd-row', style: 'gap:4px;' },
              el('span', { class: 'tag ' + (st.cls || 'tag-neutral'), text: st.label }),
              p.active === false ? el('span', { class: 'tag tag-neutral', text: '停用' }) : null);
          }
          return p.active !== false ? el('span', { class: 'tag tag-ok', text: '启用' }) : el('span', { class: 'tag tag-neutral', text: '停用' });
        })()),
        el('td', { class: 'trd-col-actions' },
          el('div', { class: 'row-actions' },
            p.kind === 'special' ? el('button', { type: 'button', class: 'btn btn-text btn-xs', text: '审核', onClick: () => openReviewModal(p) }) : null,
            el('button', {
              type: 'button', class: 'btn btn-ghost btn-xs', text: '编辑',
              title: (p.kind === 'special' && p.status === 'approved') ? '已批准特批改动内容需重新批准（建议复制）' : '编辑价表',
              onClick: () => openPriceEditor({ existing: p }),
            }),
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '复制', title: '复制为新草稿', onClick: () => openPriceEditor({ existing: p, copyAsNew: true }) }),
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '历史', onClick: () => openHistoryModal(p) }),
            el('button', {
              type: 'button', class: 'btn btn-ghost btn-xs', text: p.active !== false ? '停用' : '启用',
              onClick: () => toggleListActive(p),
            }),
          )),
      );
      tbody.append(mainRow, detailRow);
    }

    panel.appendChild(el('div', { class: 'trd-table-wrap' },
      el('table', { class: 'trd-table data-table' },
        el('thead', null, el('tr', null,
          el('th', { text: '编号' }), el('th', { text: '名称' }), el('th', { text: '适用范围' }), el('th', { text: '有效期' }),
          el('th', { text: '明细' }), el('th', { text: state.tab === 'special' ? '审核 / 启停' : '状态' }), el('th', { class: 'trd-col-actions', text: '操作' }))),
        tbody)));
    panel.appendChild(renderPager({
      key: 'prices-' + state.tab,
      page: state.page, pageSize: state.pageSize, total: list.length,
      onPage: (n) => { state.page = n; renderList(); },
      onPageSize: (s) => { state.pageSize = s; state.page = 1; renderList(); },
    }));
  }

  function renderTabs() {
    clear(tabsEl);
    tabsEl.appendChild(el('nav', { class: 'tabs', role: 'tablist', 'aria-label': '价格表类型' },
      KIND_TABS.map((t) => el('button', {
        type: 'button', role: 'tab', 'aria-selected': state.tab === t.key ? 'true' : 'false',
        class: 'trd-tab' + (state.tab === t.key ? ' is-active' : ''), text: t.label,
        onClick: () => switchTab(t.key),
      })),
    ));
  }

  function mount(root, params = {}) {
    state.destroyed = false;
    clear(root);
    root.classList.add('trd');
    if (params && params.sku) {
      state.tab = 'quote';
      state.quotePrefill = { sku: params.sku, partner_id: params.partner_id || '', unit: params.unit || '', quantity: params.quantity || 10 };
    } else if (params && params.tab && KIND_TABS.some((t) => t.key === params.tab)) {
      state.tab = params.tab;
    } else if (params && params.tab === 'quote') {
      state.tab = 'quote';
    }

    tabsEl = el('div');
    toolbarEl = el('div', { class: 'trd-list-toolbar' });
    noticeEl = el('div');
    contentEl = el('div', { class: 'trd-stack' });
    pageActionsBox = el('div', { class: 'page-actions', 'data-prices-actions': '' });
    pageDescEl = el('p', { class: 'page-desc' });

    root.appendChild(el('div', { class: 'page-head' },
      el('div', { class: 'page-title-wrap' }, el('h1', { class: 'page-title', text: '价格体系' }), pageDescEl),
      pageActionsBox));
    root.appendChild(el('div', { class: 'trd-stack' }, tabsEl, noticeEl, contentEl));

    renderTabs();
    renderPageChrome();
    renderList();
    if (state.tab !== 'quote') loadLists();

    // 后台自动同步：若有未保存草稿（编辑弹窗或批量弹窗）则绝不刷新列表覆盖草稿
    const onRefreshed = () => {
      if (state.destroyed || hasDirty()) return;
      if (state.tab !== 'quote') loadLists({ silent: true });
    };
    window.addEventListener('daju:state-refreshed', onRefreshed);
    state.unsubState = () => window.removeEventListener('daju:state-refreshed', onRefreshed);

    return () => {
      state.destroyed = true;
      if (editorModalRef && editorModalRef.close) editorModalRef.close(true);
      editorModalRef = null;
      debouncedSearch.cancel();
      if (quotePanelCleanup) { quotePanelCleanup(); quotePanelCleanup = null; }
      if (state.unsubState) state.unsubState();
      forceCloseAllModals();
      dirtySet.clear();
    };
  }

  return {
    mount,
    hasDirty,
    openNew: (kind) => openPriceEditor({ initialTabKind: kind || (state.tab !== 'quote' ? state.tab : 'standard') }),
  };
}
// ---------------- 客户选择子组件（同名客户展示编码与联系人，禁用客户明确标注） ----------------
function createPartnerSelector({ host, partners = [], value = '', onChange = null, id = '', describedBy = '' }) {
  let list = partners.slice();
  let selectedId = String(value || '');
  const sel = el('select', {
    id: id || null, class: 'select', 'aria-label': '指定客户',
    'aria-describedby': describedBy || null,
  });
  const rebuild = () => {
    const cur = selectedId;
    clear(sel);
    sel.appendChild(el('option', { value: '', text: '请选择客户（仅启用客户可开新单）' }));
    for (const p of list) {
      sel.appendChild(el('option', {
        value: String(p.id),
        text: (p.code || '无编码') + ' · ' + (p.name || '未命名') + (p.contact ? '（' + p.contact + '）' : '') + (p.active === false ? ' [已停用]' : '') + ' · ID:' + String(p.id).slice(0, 6),
        disabled: p.active === false && String(p.id) !== cur,
        selected: String(p.id) === cur,
      }));
    }
    sel.value = cur;
    if (sel.value !== cur && cur) sel.value = '';
  };
  sel.addEventListener('change', (e) => {
    selectedId = e.target.value;
    if (onChange) onChange(selectedId || '');
  });
  rebuild();
  return {
    el: el('div', { style: 'max-width:520px;' }, sel),
    sel,
    refresh(newList, id) {
      list = (newList || []).slice();
      if (id != null) selectedId = String(id);
      rebuild();
    },
  };
}
