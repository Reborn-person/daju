/* 大橘进销存 — 往来单位（客户 / 供应商）
 * 契约动作：list_partners / save_partner（request_id、expected_revision、仅改 active、历史单据详情）。
 */
import {
  el, clear, icon, debounce, fmtDateTime, fmtMoney, cleanText, unwrapData,
  errMessage, isRevisionConflict, notify, openModal, confirmDialog, forceCloseAllModals, renderPager,
  paginateLocal, fieldErrorBanner, ProductPicker, pageHead,
} from './common.js';

const PAGE_SIZE_DEFAULT = 20;

export function createPartnersView(host, { onDirtyChange } = {}) {
  const state = {
    root: null,
    kindTab: 'customer', // customer | supplier
    query: '',
    activeFilter: '', // '' | 'true' | 'false'
    items: [],
    loading: false,
    error: '',
    page: 1,
    pageSize: PAGE_SIZE_DEFAULT,
    selectedId: null,
    detail: null, // { loading, item, history, net_cents, error }
    detailSeq: 0,
    pendingToggleId: null,
    unsubState: null,
    liveTimer: null,
    destroyed: false,
  };

  const dirtyEditors = new Set();
  const openModalSet = new Set();
  function hasDirty() { return dirtyEditors.size > 0; }

  function markDirty(entry) {
    dirtyEditors.add(entry);
    if (onDirtyChange) onDirtyChange(hasDirty());
  }
  function clearDirty(entry) {
    dirtyEditors.delete(entry);
    if (onDirtyChange) onDirtyChange(hasDirty());
  }

  // 后端 list_partners 支持 active 布尔过滤，也兼容字符串形式：使用标准布尔值
  async function fetchList({ silent = false } = {}) {
    if (!silent) { state.loading = true; state.error = ''; renderListOnly(); }
    try {
      const args = {};
      if (state.query.trim()) args.query = state.query.trim();
      if (state.activeFilter !== '') args.active = state.activeFilter === 'true';
      // 按当前客户/供应商分类查询
      args.kind = state.kindTab;
      const res = unwrapData(await host.action('list_partners', args));
      if (state.destroyed) return;
      const raw = Array.isArray(res.items) ? res.items : [];
      // 客户端再按 kind 兜底过滤一次（避免后端 kind 参数忽略时混入）
      state.items = raw.filter((p) => !p.kind || p.kind === state.kindTab);
      state.loading = false;
      state.error = '';
      if (state.selectedId && !state.items.some((p) => String(p.id) === String(state.selectedId))) {
        // 若当前选中的单位被筛掉了，保留侧栏选中数据但取消高亮，或自动选首个
        if (!silent) state.selectedId = state.items[0] ? state.items[0].id : null;
      } else if (!state.selectedId && state.items.length && !silent) {
        state.selectedId = state.items[0].id;
      }
      renderListOnly();
      if (state.selectedId && (!state.detail || state.detail.id !== state.selectedId || !silent)) {
        loadDetail(state.selectedId, { silent: true });
      }
    } catch (err) {
      if (state.destroyed) return;
      state.loading = false;
      state.error = errMessage(err);
      renderListOnly();
    }
  }

  async function loadDetail(id, { silent = false } = {}) {
    if (!id) { state.detail = null; renderDetailPane(); return; }
    const seq = ++state.detailSeq;
    if (!silent || !state.detail || String(state.detail.id) !== String(id)) {
      state.detail = { id, loading: true, item: null, history: [], net_cents: null, error: '' };
      renderDetailPane();
    }
    try {
      const res = unwrapData(await host.action('list_partners', { id }));
      if (state.destroyed || seq !== state.detailSeq) return;
      const item = (res.item && typeof res.item === 'object') ? res.item
        : (res.partner && typeof res.partner === 'object') ? res.partner
        : (Array.isArray(res.items) && res.items.length) ? res.items.find((x) => String(x.id) === String(id)) || res.items[0]
        : (res.id ? res : (state.items.find((x) => String(x.id) === String(id)) || null));
      state.detail = {
        id,
        loading: false,
        item: item || state.items.find((x) => String(x.id) === String(id)) || null,
        history: Array.isArray(res.history) ? res.history : [],
        net_cents: typeof res.net_cents === 'number' ? res.net_cents : null,
        error: '',
      };
      renderDetailPane();
    } catch (err) {
      if (state.destroyed || seq !== state.detailSeq) return;
      state.detail = { id, loading: false, item: state.items.find((x) => String(x.id) === String(id)) || null, history: [], net_cents: null, error: errMessage(err) };
      renderDetailPane();
    }
  }

  let tabsWrap, listWrap, detailWrap;
  let newBtn = null;

  // 页头按钮随客户 / 供应商切换；标签页用共享的下划线样式
  function renderTabs() {
    clear(tabsWrap);
    const tabBtn = (key, label) => el('button', {
      type: 'button', role: 'tab', 'aria-selected': state.kindTab === key ? 'true' : 'false',
      class: 'trd-tab' + (state.kindTab === key ? ' is-active' : ''), text: label,
      onClick: () => switchKind(key),
    });
    tabsWrap.appendChild(el('nav', { class: 'tabs', role: 'tablist', 'aria-label': '往来单位类型' },
      tabBtn('customer', '客户'), tabBtn('supplier', '供应商')));
    if (newBtn) newBtn.querySelector('span').textContent = '新增' + (state.kindTab === 'customer' ? '客户' : '供应商');
  }

  function switchKind(key) {
    if (state.kindTab === key) return;
    state.kindTab = key;
    state.page = 1;
    state.selectedId = null;
    state.detail = null;
    renderTabs();
    fetchList();
  }

  function renderListOnly() {
    if (!listWrap) return;
    clear(listWrap);

    if (state.error) {
      listWrap.appendChild(el('div', { class: 'panel-body' },
        fieldErrorBanner(state.error, { onRetry: () => fetchList() }),
      ));
      return;
    }
    if (state.loading) {
      const sk = el('div', { class: 'panel-body trd-stack' });
      for (let i = 0; i < 5; i++) sk.appendChild(el('div', { class: 'trd-skeleton', style: 'height:38px;' }));
      listWrap.appendChild(sk);
      return;
    }
    const filtered = !!(state.query || state.activeFilter !== '');
    if (!state.items.length) {
      listWrap.appendChild(el('div', { class: 'empty-state compact' },
        emptyArt(),
        el('p', { class: 'empty-title', text: filtered ? '没有符合条件的往来单位' : (state.kindTab === 'customer' ? '还没有客户档案' : '还没有供应商档案') }),
        el('p', { class: 'empty-desc', text: filtered ? '清空搜索词或调整启停筛选再看。' : '点右上角「新增' + (state.kindTab === 'customer' ? '客户' : '供应商') + '」建立第一个档案。' }),
      ));
      return;
    }

    const pg = paginateLocal(state.items, state.page, state.pageSize);
    state.page = pg.page;
    const isCustomer = state.kindTab === 'customer';

    const head = el('thead', null, el('tr', null,
      el('th', { text: '编码' }),
      el('th', { text: '名称 / 联系人' }),
      isCustomer ? el('th', { text: '价格组' }) : null,
      el('th', { text: '电话 / 地址' }),
      el('th', { text: '状态' }),
      el('th', { class: 'num', text: '修订' }),
      el('th', { class: 'trd-col-actions', text: '操作' }),
    ));

    const tbody = el('tbody');
    const selectPartner = (p, { focus = false } = {}) => {
      state.selectedId = p.id;
      renderListOnly();
      if (focus) {
        setTimeout(() => {
          const btn = Array.from(listWrap.querySelectorAll('[data-partner-select]'))
            .find((b) => b.dataset.partnerSelect === String(p.id));
          if (btn) { try { btn.focus({ preventScroll: true }); } catch (_) { btn.focus(); } }
        }, 0);
      }
      loadDetail(p.id);
    };
    for (const p of pg.items) {
      const selected = String(p.id) === String(state.selectedId);
      const row = el('tr', {
        class: 'clickable' + (selected ? ' is-selected' : ''),
        onClick: () => selectPartner(p),
      },
        el('td', null,
          el('button', {
            type: 'button', class: 'cell-btn mono trd-strong', text: p.code || '—',
            'data-partner-select': String(p.id), title: '查看档案详情',
            'aria-label': '查看 ' + (p.name || p.code || '往来单位') + ' 档案详情',
            onClick: (ev) => { ev.stopPropagation(); selectPartner(p, { focus: true }); },
          })),
        el('td', null,
          el('div', { class: 'cell-main', text: p.name || '—' }),
          el('div', { class: 'cell-sub', text: [p.contact, p.id ? 'ID ' + String(p.id).slice(0, 10) : ''].filter(Boolean).join(' · ') || '—' }),
        ),
        isCustomer ? el('td', null, p.price_group ? el('span', { class: 'tag tag-neutral', text: p.price_group }) : el('span', { class: 'trd-faint', text: '—' })) : null,
        el('td', { class: 'trd-wrap-cell' },
          el('div', { class: 'trd-ellipsis', text: p.phone || '—' }),
          el('div', { class: 'cell-sub trd-ellipsis', style: 'max-width:220px;', title: p.address || '', text: p.address || '' }),
        ),
        el('td', null, p.active !== false
          ? el('span', { class: 'tag tag-ok', text: '启用' })
          : el('span', { class: 'tag tag-neutral', text: '已停用' })),
        el('td', { class: 'num', text: p.revision != null ? 'v' + p.revision : '—' }),
        el('td', { class: 'trd-col-actions', onClick: (ev) => ev.stopPropagation() },
          el('div', { class: 'row-actions' },
            el('button', {
              type: 'button', class: 'btn btn-ghost btn-xs', text: '编辑',
              'aria-label': '编辑 ' + (p.name || p.code || '往来单位'), onClick: () => openEditor(p),
            }),
            el('button', {
              type: 'button', class: 'btn btn-ghost btn-xs',
              disabled: state.pendingToggleId === p.id,
              'aria-label': (p.active !== false ? '停用 ' : '启用 ') + (p.name || p.code || '往来单位'),
              text: p.active !== false ? '停用' : '启用',
              onClick: () => toggleActive(p),
            }),
          ),
        ),
      );
      tbody.appendChild(row);
    }

    listWrap.appendChild(el('div', { class: 'trd-table-wrap' }, el('table', { class: 'trd-table data-table' }, head, tbody)));
    listWrap.appendChild(renderPager({
      key: 'partners',
      page: state.page, pageSize: state.pageSize, total: state.items.length,
      onPage: (next) => { state.page = next; renderListOnly(); },
      onPageSize: (size) => { state.pageSize = size; state.page = 1; renderListOnly(); },
    }));
  }

  // 右侧：档案资料 + 往来净额 + 历史单据
  function renderDetailPane() {
    if (!detailWrap) return;
    clear(detailWrap);
    const d = state.detail;
    if (!d || (!d.item && !d.loading && !d.error)) {
      detailWrap.appendChild(el('div', { class: 'empty-state compact' },
        emptyArt(),
        el('p', { class: 'empty-title', text: '选择一条档案查看详情' }),
        el('p', { class: 'empty-desc', text: '这里展示档案资料、往来净额和历史单据，可打开原单。' })));
      return;
    }
    const p = d.item;
    if (d.loading && !p) {
      detailWrap.appendChild(el('div', { class: 'panel-body trd-stack' },
        el('div', { class: 'trd-skeleton' }), el('div', { class: 'trd-skeleton', style: 'width:70%;' }), el('div', { class: 'trd-skeleton' })));
      return;
    }

    const body = el('div', { class: 'panel-body trd-stack' });
    if (d.error) body.appendChild(fieldErrorBanner(d.error, { onRetry: () => loadDetail(d.id) }));

    if (p) {
      body.appendChild(el('div', { class: 'trd-row', style: 'justify-content:space-between;' },
        el('div', { class: 'page-title-wrap' },
          el('h4', { class: 'trd-detail-name', text: p.name || '—' }),
          el('p', { class: 'panel-sub mono', text: (p.code || '') + ' · ID ' + String(p.id || '—') })),
        p.active !== false ? el('span', { class: 'tag tag-ok', text: '启用中' }) : el('span', { class: 'tag tag-neutral', text: '已停用' }),
      ));

      const kvItem = (k, v) => el('div', null, el('dt', { text: k }), el('dd', { text: v || '—' }));
      body.appendChild(el('dl', { class: 'detail-kv' },
        kvItem('联系人', p.contact),
        kvItem('电话', p.phone),
        kvItem('价格组', p.price_group || (p.kind === 'customer' ? '（未分组）' : '—')),
        ...(p.kind === 'customer' ? [
          kvItem('信用额度', Number(p.credit_limit_cents) > 0 ? fmtMoney(host, p.credit_limit_cents) : '不限制'),
          kvItem('账期', Number(p.payment_term_days) > 0 ? p.payment_term_days + ' 天' : '无账期'),
        ] : []),
        kvItem('修订版本', p.revision != null ? 'v' + p.revision : '—'),
        kvItem('地址', p.address),
        kvItem('备注', p.note),
      ));

      body.appendChild(el('div', { class: 'row-actions' },
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '编辑资料', onClick: () => openEditor(p) }),
        el('button', {
          type: 'button', class: 'btn btn-ghost btn-sm',
          text: p.active !== false ? '停用该档案' : '重新启用',
          onClick: () => toggleActive(p),
        }),
      ));

      if (p.active === false) {
        body.appendChild(el('div', { class: 'banner warn' },
          el('span', { text: '已停用的档案不能开新单，仍可查看历史或从原单办理退货。' })));
      }

      // 往来净额与历史单据
      const historyBox = (() => {
        if (!d.history.length) {
          return el('p', { class: 'text-muted', style: 'margin:0;font-size:var(--fs-12)', text: d.loading ? '正在读取历史单据…' : '还没有关联单据。' });
        }
        const kindMap = { sale: '销售出库', purchase: '采购入库', sale_return: '销售退货', purchase_return: '采购退货', transfer: '调拨' };
        const rows = d.history.map((h) => {
          const isReturn = h.kind === 'sale_return' || h.kind === 'purchase_return';
          const docId = h.id || h.document_id;
          const openDoc = () => {
            if (docId && typeof host.openDocument === 'function') host.openDocument(docId);
            else if (docId && typeof host.openView === 'function') host.openView('documents');
          };
          return el('tr', { class: 'clickable', onClick: openDoc },
            el('td', null, el('button', {
              type: 'button', class: 'btn btn-text btn-xs mono', style: 'padding-left:0', text: docId || '—',
              title: '打开原单查看快照', onClick: (ev) => { ev.stopPropagation(); openDoc(); },
            })),
            el('td', null, el('span', { class: 'tag ' + (isReturn ? 'tag-amber' : 'tag-neutral'), text: kindMap[h.kind] || h.kind || '—' })),
            el('td', { class: 'cell-sub', text: fmtDateTime(h.created_at) }),
            el('td', { class: 'num', text: h.quantity != null ? String(h.quantity) : '—' }),
            el('td', { class: 'num' }, fmtMoney(host, isReturn ? -Math.abs(Number(h.total_cents) || 0) : h.total_cents, { sign: true })),
          );
        });
        return el('div', { class: 'trd-table-wrap trd-history-scroll' },
          el('table', { class: 'data-table trd-table-sm' },
            el('thead', null, el('tr', null,
              el('th', { text: '单号' }), el('th', { text: '类型' }), el('th', { text: '日期' }),
              el('th', { class: 'num', text: '数量' }), el('th', { class: 'num', text: '金额' }))),
            el('tbody', null, rows),
          ));
      })();
      body.appendChild(el('section', { class: 'trd-history', 'aria-label': '历史单据' },
        el('div', { class: 'trd-row', style: 'justify-content:space-between;' },
          el('h4', { class: 'section-title', style: 'margin:0', text: '历史单据' }),
          el('span', { class: 'text-muted', style: 'font-size:var(--fs-12)' },
            '净额 ', el('strong', { class: 'num', style: 'color:var(--ink)', text: d.net_cents != null ? fmtMoney(host, d.net_cents, { sign: true }) : '—' }))),
        historyBox,
      ));
    }
    detailWrap.appendChild(body);
  }

  function emptyArt() {
    return host && typeof host.emptyArt === 'function' ? host.emptyArt() : el('div', { class: 'trd-empty-icon' }, icon('users'));
  }
  async function toggleActive(p) {
    if (!p || !p.id) return;
    const target = p.active === false;
    const label = target ? '启用' : '停用';
    if (!target) {
      const ok = await confirmDialog({
        title: label + (state.kindTab === 'customer' ? '客户' : '供应商') + '：' + (p.name || p.code),
        message: '停用后不可开新单' + (p.price_group ? '、不再参与新的客户组报价' : '') + '，但历史单据与退货办理不受影响。确认停用？',
        confirmText: '确认停用',
        danger: true,
      });
      if (!ok) return;
    }
    state.pendingToggleId = p.id;
    renderListOnly();
    try {
      const args = { id: p.id, active: target, request_id: host.uuid() };
      if (p.revision != null) args.expected_revision = p.revision;
      unwrapData(await host.action('save_partner', args));
      notify(host, '已' + label + '「' + (p.name || p.code) + '」');
      await host.refresh();
      await fetchList({ silent: true });
      if (state.selectedId) loadDetail(state.selectedId, { silent: true });
    } catch (err) {
      notify(host, errMessage(err), true);
      if (isRevisionConflict(err)) {
        await fetchList({ silent: true });
      }
    } finally {
      state.pendingToggleId = null;
      renderListOnly();
      if (state.selectedId) loadDetail(state.selectedId, { silent: true });
    }
  }

  function openEditor(existing = null, presetKind = null) {
    const isNew = !existing;
    const kind = isNew ? (presetKind || state.kindTab) : (existing.kind || 'customer');
    const init = {
      kind,
      code: isNew ? '' : String(existing.code || ''),
      name: isNew ? '' : String(existing.name || ''),
      contact: isNew ? '' : String(existing.contact || ''),
      phone: isNew ? '' : String(existing.phone || ''),
      address: isNew ? '' : String(existing.address || ''),
      note: isNew ? '' : String(existing.note || ''),
      price_group: isNew ? '' : String(existing.price_group || ''),
      credit_limit: isNew ? '' : (Number(existing.credit_limit_cents) > 0 ? (Number(existing.credit_limit_cents) / 100).toFixed(2) : ''),
      payment_term_days: isNew ? '' : (Number(existing.payment_term_days) > 0 ? String(existing.payment_term_days) : ''),
      active: isNew ? true : existing.active !== false,
    };
    const snapshot = JSON.stringify(init);
    let dirty = false;
    const mark = () => { dirty = true; };
    let codeTouched = false;
    let autoCodeReq = 0;
    let entry = null;

    const fieldDefs = [
      { key: 'code', label: '编码', required: !isNew, placeholder: isNew ? '自动生成中…' : '如 C001（保留前导零，分类内唯一）', max: 64 },
      { key: 'name', label: '名称', required: true, placeholder: '如 青禾便利店（允许同名，按编码/ID 区分）', max: 200 },
      { key: 'contact', label: '联系人', placeholder: '选填', max: 100 },
      { key: 'phone', label: '电话', placeholder: '选填', max: 64 },
      { key: 'price_group', label: '客户价格组', placeholder: '如 连锁便利 / 批发商（用于匹配客户组价）', max: 64, onlyCustomer: true },
      { key: 'credit_limit', label: '信用额度（元）', placeholder: '留空或 0 = 不限制；销售过账超过额度会被阻止', max: 16, onlyCustomer: true },
      { key: 'payment_term_days', label: '账期（天）', placeholder: '如 30；留空或 0 = 无账期', max: 4, onlyCustomer: true },
      { key: 'address', label: '地址', placeholder: '选填', max: 300, span: true },
    ];

    const inputs = {};
    const errEls = {};
    const fieldWraps = {};
    const formGrid = el('div', { class: 'form-grid' });
    const globalErrBox = el('div', { class: 'trd-span-all span-2', hidden: true });
    const uid = 'trd-partner-' + Math.random().toString(36).slice(2, 8);

    const showFieldError = (labelKey, msg) => {
      const box = errEls[labelKey];
      const inp = inputs[labelKey];
      if (!box) return;
      if (msg) {
        box.textContent = msg;
        box.hidden = false;
        if (inp) { inp.classList.add('is-invalid'); inp.setAttribute('aria-invalid', 'true'); }
      } else {
        box.textContent = '';
        box.hidden = true;
        if (inp) { inp.classList.remove('is-invalid'); inp.removeAttribute('aria-invalid'); }
      }
    };

    for (const f of fieldDefs) {
      if (f.onlyCustomer && kind !== 'customer') continue;
      const inputId = uid + '-' + f.key;
      const errId = inputId + '-err';
      const hintId = f.key === 'code' ? (uid + '-code-hint') : '';
      const inp = el('input', {
        type: 'text', id: inputId, class: 'input' + (f.key === 'code' ? ' mono' : ''),
        value: init[f.key], placeholder: f.placeholder, maxlength: String(f.max),
        'aria-describedby': [hintId, errId].filter(Boolean).join(' '),
        onInput: (e) => {
          init[f.key] = e.target.value;
          if (f.key === 'code') codeTouched = true;
          mark(); showFieldError(f.key, ''); globalErrBox.hidden = true;
        },
      });
      // code 在编辑态提示不可借给另一家（后端约束，若已有业务变更会被拒）
      inputs[f.key] = inp;
      errEls[f.key] = el('div', { class: 'trd-err', id: errId, hidden: true });
      fieldWraps[f.key] = el('div', { class: 'field' + (f.span ? ' span-2' : '') },
        el('label', { class: 'trd-label', htmlFor: inputId }, f.label, f.required ? el('span', { class: 'req', text: '*' }) : null),
        inp,
        f.key === 'code' && !isNew ? el('div', { class: 'field-hint', id: hintId, text: '已发生业务的编码不可换身份或借给其他单位' }) : null,
        f.key === 'code' && isNew ? el('div', { class: 'field-hint', id: hintId, 'data-auto-code-hint': '1', text: '编码已自动生成，可直接保存，也可修改' }) : null,
        errEls[f.key],
      );
      formGrid.appendChild(fieldWraps[f.key]);
    }

    const noteId = uid + '-note';
    const noteErrId = noteId + '-err';
    const noteInput = el('textarea', {
      id: noteId, class: 'input trd-textarea', rows: 2, maxlength: '500', placeholder: '选填备注', text: init.note,
      'aria-describedby': noteErrId,
      onInput: (e) => { init.note = e.target.value; mark(); showFieldError('note', ''); globalErrBox.hidden = true; },
    });
    noteInput.value = init.note;
    inputs.note = noteInput;
    errEls.note = el('div', { class: 'trd-err', id: noteErrId, hidden: true });

    const activeChk = el('input', {
      type: 'checkbox', checked: init.active,
      onChange: (e) => { init.active = e.target.checked; mark(); },
    });

    const submit = async () => {
      globalErrBox.hidden = true;
      Object.keys(errEls).forEach((k) => showFieldError(k, ''));
      try {
        // New records may leave code blank (or omit it): the server assigns a free code.
        const code = cleanText(init.code, '编码', 64, { required: !isNew });
        if (code && /\s/.test(code)) throw Object.assign(new Error('编码不能包含空白字符'), { field: 'code' });
        const name = cleanText(init.name, '名称', 200, { required: true });
        const contact = cleanText(init.contact, '联系人', 100);
        const phone = cleanText(init.phone, '电话', 64);
        const address = cleanText(init.address, '地址', 300);
        const note = cleanText(noteInput.value, '备注', 500);
        const priceGroup = kind === 'customer' ? cleanText(init.price_group, '价格组', 64) : '';
        let creditLimitCents = 0;
        let paymentTermDays = 0;
        if (kind === 'customer') {
          const cr = String(init.credit_limit || '').trim();
          if (cr) {
            if (!/^\d+(\.\d{1,2})?$/.test(cr)) throw Object.assign(new Error('信用额度请输入正确的金额（最多两位小数，0 表示不限制）'), { field: 'credit_limit' });
            const parts = cr.split('.');
            creditLimitCents = Number(parts[0]) * 100 + Number(((parts[1] || '') + '00').slice(0, 2));
            if (!Number.isSafeInteger(creditLimitCents) || creditLimitCents > 1_000_000_000) throw Object.assign(new Error('信用额度超出可处理范围'), { field: 'credit_limit' });
          }
          const td = String(init.payment_term_days || '').trim();
          if (td) {
            if (!/^\d+$/.test(td) || Number(td) > 3650) throw Object.assign(new Error('账期请输入 0–3650 的整数天数'), { field: 'payment_term_days' });
            paymentTermDays = Number(td);
          }
        }

        const payload = {
          kind,
          ...(code || !isNew ? { code } : {}),
          name,
          contact: contact || null,
          phone: phone || null,
          address: address || null,
          note: note || null,
          active: Boolean(init.active),
          request_id: host.uuid(),
        };
        // 兼容后端使用空字符串或 null 的可选文本：默认空字符串更安全（_opt_text 允许 ''）
        payload.contact = contact;
        payload.phone = phone;
        payload.address = address;
        payload.note = note;
        if (kind === 'customer') payload.price_group = priceGroup || null;
        if (kind === 'customer') { payload.credit_limit_cents = creditLimitCents; payload.payment_term_days = paymentTermDays; }

        if (!isNew) {
          payload.id = existing.id;
          if (existing.revision != null) payload.expected_revision = existing.revision;
          // 编辑编码若与原名一致且被锁定也无妨，后端自行裁决
        }
        saveBtn.disabled = true;
        saveBtn.textContent = '保存中…';
        const res = unwrapData(await host.action('save_partner', payload));
        clearDirty(entry);
        entry.close(true);
        notify(host, (isNew ? '已创建' : '已保存') + '「' + name + '」');
        await host.refresh();
        if (res && res.id != null) state.selectedId = res.id;
        else if (!isNew) state.selectedId = existing.id;
        await fetchList({ silent: true });
        if (state.selectedId) loadDetail(state.selectedId, { silent: true });
      } catch (err) {
        saveBtn.disabled = false;
        saveBtn.textContent = isNew ? '创建档案' : '保存修改';
        if (err && err.field) {
          const fMap = { '编码': 'code', '名称': 'name', '联系人': 'contact', '电话': 'phone', '地址': 'address', '备注': 'note', '价格组': 'price_group', '信用额度': 'credit_limit', '账期': 'payment_term_days' };
          const key = fMap[err.field] || err.field;
          showFieldError(key, err.message);
          if (inputs[key]) inputs[key].focus();
        }
        const detailField = err && err.details && (err.details.field || (Array.isArray(err.details.missing_fields) && err.details.missing_fields[0]));
        const backendKeyMap = { code: 'code', name: 'name', contact: 'contact', phone: 'phone', address: 'address', note: 'note', price_group: 'price_group', credit_limit_cents: 'credit_limit', payment_term_days: 'payment_term_days' };
        if (detailField && backendKeyMap[detailField]) showFieldError(backendKeyMap[detailField], errMessage(err));
        // Rejections keyed by error code rather than by a `field` detail still belong to one field.
        const codeField = { PARTNER_CODE_EXISTS: 'code', PARTNER_CODE_IMMUTABLE: 'code' }[String((err && err.code) || '').toUpperCase()];
        if (codeField && inputs[codeField]) {
          showFieldError(codeField, errMessage(err));
          inputs[codeField].focus();
        }
        globalErrBox.hidden = false;
        globalErrBox.replaceChildren(fieldErrorBanner(errMessage(err) + (isRevisionConflict(err) ? '（可关闭弹窗刷新列表获取最新修订版本后再修改）' : '')));
        if (isRevisionConflict(err)) {
          fetchList({ silent: true });
        }
      }
    };

    const cancelBtn = el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onClick: () => entry.close() });
    const saveBtn = el('button', { type: 'button', class: 'btn btn-primary', text: isNew ? '创建档案' : '保存修改', onClick: submit });

    entry = openModal({
      title: (isNew ? '新增' : '编辑') + (kind === 'customer' ? '客户' : '供应商'),
      subtitle: isNew ? '编码在分类内唯一，可保留前导零（如 0012）' : ('ID：' + (existing.id || '') + ' · 当前修订 v' + (existing.revision != null ? existing.revision : '—')),
      dirty: () => dirty,
      onClose: () => { openModalSet.delete(entry); clearDirty(entry); },
      renderBody: (bodyBox) => {
        formGrid.appendChild(el('div', { class: 'field span-2' },
          el('label', { class: 'trd-label', htmlFor: noteId, text: '备注' }), noteInput, errEls.note));
        formGrid.appendChild(el('label', { class: 'switch span-2' }, activeChk, el('span', { class: 'switch-track' }),
          el('span', { text: '启用该档案（仅启用的客户可销售开单，仅启用的供应商可采购开单）' })));
        formGrid.appendChild(globalErrBox);
        bodyBox.appendChild(formGrid);
        setTimeout(() => inputs.code && inputs.code.focus(), 30);
      },
      footer: (foot) => {
        foot.appendChild(el('span', { class: 'modal-foot-hint', text: isNew ? '' : '提交时自动携带修订号，防止覆盖他人修改' }));
        foot.append(cancelBtn, saveBtn);
      },
    });
    if (entry) { markDirty(entry); openModalSet.add(entry); }

    // Prefill the next free code on a new archive so the operator never has to look one up.
    // Never overwrites what the user already typed; auto-filled values alone do not mark dirty.
    if (isNew) {
      const req = ++autoCodeReq;
      host.action('next_partner_code', { kind }).then((res) => {
        if (req !== autoCodeReq || codeTouched || !inputs.code || !inputs.code.isConnected) return;
        const suggested = res && res.data && res.data.code;
        if (!suggested) return;
        init.code = String(suggested);
        inputs.code.value = init.code;
        inputs.code.placeholder = '如 C001（可修改）';
        const hint = fieldWraps.code && fieldWraps.code.querySelector('[data-auto-code-hint]');
        if (hint) hint.textContent = '已自动分配编码（可修改，留空保存也会自动分配）';
      }).catch(() => {
        // Suggestion is best-effort: the server also assigns a code when `code` is omitted.
        if (codeTouched || !inputs.code) return;
        inputs.code.placeholder = '留空自动分配';
      });
    }
  }

  let searchInputEl;
  const debouncedListFetch = debounce(() => { state.page = 1; fetchList({ silent: true }); }, 260);

  function mount(root) {
    state.root = root;
    state.destroyed = false;
    clear(root);
    root.classList.add('trd');

    // 搜索框（只建一次，列表刷新不会丢焦点）
    searchInputEl = el('input', {
      type: 'search', placeholder: '搜索编码、名称、联系人或电话…', 'aria-label': '搜索往来单位', autocomplete: 'off',
      value: state.query,
      onInput: (e) => {
        state.query = e.target.value;
        clearBtn.hidden = !state.query;
        debouncedListFetch();
      },
    });
    const clearBtn = el('button', {
      type: 'button', class: 'trd-search-clear icon-btn icon-btn-xs search-clear', 'aria-label': '清空搜索', hidden: !state.query,
      onClick: () => { state.query = ''; searchInputEl.value = ''; clearBtn.hidden = true; fetchList(); searchInputEl.focus(); },
    }, icon('x'));

    const activeSel = el('select', {
      class: 'select auto', 'aria-label': '启停状态筛选',
      onChange: (e) => { state.activeFilter = e.target.value; state.page = 1; fetchList(); },
    },
      el('option', { value: '', text: '全部状态', selected: state.activeFilter === '' }),
      el('option', { value: 'true', text: '仅启用', selected: state.activeFilter === 'true' }),
      el('option', { value: 'false', text: '仅停用', selected: state.activeFilter === 'false' }),
    );

    newBtn = el('button', {
      type: 'button', class: 'btn btn-primary', onClick: () => openEditor(null),
    }, icon('plus'), el('span', { text: '新增客户' }));

    tabsWrap = el('div');
    listWrap = el('div');
    detailWrap = el('div');

    root.appendChild(pageHead(host, {
      title: '往来单位',
      desc: '客户与供应商档案。停用后不可开新单，历史单据与退货不受影响。',
      actions: [newBtn],
    }));
    root.appendChild(tabsWrap);
    root.appendChild(el('div', { class: 'layout-main-aside trd-master-detail' },
      el('div', { class: 'panel' },
        el('div', { class: 'trd-list-toolbar' },
          el('div', { class: 'search-field' }, icon('search'), searchInputEl, clearBtn),
          activeSel),
        listWrap),
      el('aside', { class: 'panel side-panel trd-detail-side', 'aria-label': '档案详情' },
        el('div', { class: 'panel-head' }, el('h3', { class: 'panel-title', text: '档案详情' })),
        detailWrap),
    ));

    renderTabs();
    renderListOnly();
    renderDetailPane();
    fetchList();

    // 仅在没有弹窗草稿时响应宿主刷新（保护正在编辑的草稿）
    const onRefreshed = () => {
      if (state.destroyed || hasDirty()) return;
      fetchList({ silent: true });
    };
    window.addEventListener('daju:state-refreshed', onRefreshed);
    state.unsubState = () => window.removeEventListener('daju:state-refreshed', onRefreshed);

    return () => {
      state.destroyed = true;
      openModalSet.forEach((m) => m.forceClose && m.forceClose());
      openModalSet.clear();
      forceCloseAllModals();
      debouncedListFetch.cancel();
      if (state.unsubState) state.unsubState();
      dirtyEditors.clear();
    };
  }
  // 从别的页面带参数进入（openView('partners', { openNew: true, kind: 'supplier' })）：
  // 先把标签切到对应类型，再打开新增弹窗，保存后新档案会出现在当前列表里
  function openNew(kind) {
    const k = kind === 'supplier' ? 'supplier' : 'customer';
    if (state.kindTab !== k) switchKind(k);
    openEditor(null, k);
  }

  return { mount, hasDirty, openNew };
}
