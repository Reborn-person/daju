/* 大橘进销存 — 管理 › 账户管理（仅管理员可见）
 * 给同事开账号、改姓名/角色、重置密码、停用/启用、删除。
 * 角色分 管理员（admin）、经理（manager）、普通成员（member）、顾客（customer）；
 * 经理与顾客通过安卓 App 使用（App 上的权限由服务端按角色控制）；接口 /api/admin/users 只接受管理员会话。
 */
(function () {
  'use strict';

  const host = window.dajuHost;
  if (!host || typeof host.addView !== 'function') return;

  let rootEl = null;
  const state = { items: [], warehouses: [], roles: { admin: '管理员', manager: '经理', member: '普通成员', customer: '顾客' }, loading: false, error: '', forbidden: false, loaded: false };
  const MODULE_DEFS = [
    ['business', '业务开单与单据', '开单、单据、审核、库存流水'],
    ['finance', '收付款与往来账款', '收付款登记、应收应付对账'],
    ['reports', '报表中心', '销售/采购/进销存/货值/毛利报表'],
    ['catalog', '商品资料 / 价格 / 往来单位 / 包装', '商品、价格、往来单位、包装单位维护'],
    ['warehouse', '仓库与库位', '仓库布局、库位、调拨与盘点'],
    ['printing', '打印中心与模板', '打印模板管理、套打校准'],
    ['settings', '系统设置与 AI', 'AI 模型、助手权限、MCP 接入'],
  ];

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k === 'value') node.value = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat(Infinity)) {
      if (c == null || c === false) continue;
      node.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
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

  function toast(msg, isErr) { if (typeof host.toast === 'function') host.toast(msg, !!isErr); }
  function me() { return host.getState().user || null; }
  function isSelf(u) { const m = me(); return !!(m && m.id === u.id); }

  function fmtTime(iso) {
    if (!iso) return '—';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const p = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  async function api(method, payload) {
    const opts = { method: method || 'GET', credentials: 'same-origin', headers: {} };
    if (payload !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(payload); }
    let res;
    try { res = await fetch('/api/admin/users', opts); } catch (e) { const err = new Error('无法连接本地服务，请确认服务已启动。'); err.code = 'NETWORK'; throw err; }
    let body = null;
    try { body = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok || !body || body.ok === false) {
      const info = (body && body.error) || {};
      const err = new Error(info.message || ('请求失败（HTTP ' + res.status + '）'));
      err.code = info.code || String(res.status);
      err.httpStatus = res.status;
      if (res.status === 401 && window.DajuAuth && window.DajuAuth.onUnauthorized) window.DajuAuth.onUnauthorized();
      throw err;
    }
    return body.data || {};
  }

  async function load() {
    if (state.loading) return;
    state.loading = true;
    state.error = '';
    state.forbidden = false;
    render();
    try {
      const data = await api('GET');
      state.items = Array.isArray(data.items) ? data.items : [];
      state.roles = data.roles || state.roles;
      try {
        const w = await host.action('list_warehouses', {});
        state.warehouses = (w && w.data && Array.isArray(w.data.items)) ? w.data.items : [];
      } catch (_) { state.warehouses = []; }
      state.loaded = true;
    } catch (err) {
      state.error = err.message || String(err);
      if (err.httpStatus === 403) state.forbidden = true;
    }
    state.loading = false;
    if (rootEl) render();
  }

  function roleLabel(role) { return state.roles[role] || role; }

  function permSummary(u) {
    if (!u || !u.permissions) return '';
    if (u.role === 'admin') return '全部权限';
    if (u.role === 'customer') return '安卓 App 只读库存/扫码';
    const perms = u.permissions;
    const mods = perms.modules || {};
    const off = Object.keys(mods).filter((k) => mods[k] === false);
    const parts = [];
    if (u.role === 'manager') parts.push(perms.desktop_access ? '电脑端已开通' : '仅安卓 App');
    parts.push(off.length ? '关闭模块：' + off.map((k) => (MODULE_DEFS.find(([key]) => key === k) || [k, k])[1]).join('、') : '全部模块');
    if ((perms.warehouse_ids || []).length) parts.push('仓库：' + perms.warehouse_ids.join('、'));
    return parts.join(' · ');
  }

  // ---------------- 弹窗 ----------------
  function openFormModal(existing) {
    const isEdit = !!existing;
    const errBox = el('div', { class: 'form-error', role: 'alert', hidden: true });
    const usernameInp = el('input', { class: 'input' + (isEdit ? ' mono' : ''), type: 'text', maxlength: '32', autocomplete: 'off',
      value: existing ? existing.username : '', readonly: isEdit ? 'readonly' : null, placeholder: '字母或数字，如 lisi' });
    const displayInp = el('input', { class: 'input', type: 'text', maxlength: '40', value: existing ? existing.display_name : '', placeholder: '例如：李四（显示在单据制单人里）' });
    const roleSel = el('select', { class: 'select' },
      el('option', { value: 'member', text: '普通成员（电脑网页端业务功能 + 按下方模块/仓库授权）' }),
      el('option', { value: 'admin', text: '管理员（电脑端全部功能 + 账户管理 + 审核）' }),
      el('option', { value: 'manager', text: '经理（默认安卓 App；可按下方开关开放电脑端）' }),
      el('option', { value: 'customer', text: '顾客（安卓 App：只看库存，可扫码看价）' }));
    roleSel.value = existing ? existing.role : 'member';
    const existingPerms = Object.assign({ modules: {}, warehouse_ids: [], desktop_access: false }, (existing && existing.permissions) || {});
    const permModules = Object.assign({}, existingPerms.modules || {});
    const mkCheck = (checked) => {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = !!checked;
      Object.assign(cb.style, { accentColor: 'var(--accent)', width: '15px', height: '15px', marginTop: '2px' });
      return cb;
    };
    const permChecks = {};
    const moduleChecksBox = el('div', { style: 'display:flex;flex-direction:column;gap:7px' },
      MODULE_DEFS.map(([key, label, hint]) => {
        const cb = mkCheck(permModules[key] !== false);
        permChecks[key] = cb;
        return el('label', { style: 'display:flex;align-items:flex-start;gap:8px;font-weight:500;font-size:13px;cursor:pointer' },
          cb, el('span', null, el('span', { text: label }), el('span', { class: 'field-hint', style: 'display:block', text: hint })));
      }));
    const desktopCb = mkCheck(!!existingPerms.desktop_access);
    const desktopRow = el('label', { style: 'display:flex;align-items:flex-start;gap:8px;font-weight:500;font-size:13px;cursor:pointer' },
      desktopCb, el('span', null, el('span', { text: '允许该经理登录电脑网页端' }),
        el('span', { class: 'field-hint', style: 'display:block', text: '电脑端仅能查看数据与保存待审核单据，不能直接过账、收付款或修改基础资料；模块与仓库范围按下方设置生效' })));
    const whChecks = {};
    const whBox = el('div', { style: 'display:flex;flex-wrap:wrap;gap:8px 14px' },
      state.warehouses.length ? state.warehouses.map((w) => {
        const id = w.id || w.warehouse_id;
        const cb = mkCheck((existingPerms.warehouse_ids || []).includes(id));
        Object.assign(cb.style, { marginTop: '0' });
        whChecks[id] = cb;
        return el('label', { style: 'display:inline-flex;align-items:center;gap:6px;font-weight:500;font-size:13px;cursor:pointer' }, cb, el('span', { text: (w.name || id) + '（' + id + '）' }));
      }) : [el('span', { class: 'field-hint', text: '暂无仓库，后续新建仓库后可在编辑账号时勾选' })]);
    const desktopHost = el('div', { style: 'display:none' }, desktopRow);
    const permBox = el('div', { style: 'display:flex;flex-direction:column;gap:12px;padding:12px;border:1px solid var(--border);border-radius:10px;background:var(--surface-soft)' },
      el('div', { class: 'field' }, el('label', { text: '可用模块' }), moduleChecksBox),
      desktopHost,
      el('div', { class: 'field' }, el('label', { text: '可访问仓库' }), whBox,
        el('p', { class: 'field-hint', text: '不勾选任何仓库 = 可访问全部仓库；勾选后只能查看和操作所选仓库的单据与库存' })));
    const syncPermVisibility = () => {
      const role = roleSel.value;
      permBox.hidden = role === 'admin' || role === 'customer';
      desktopHost.style.display = role === 'manager' ? '' : 'none';
    };
    roleSel.addEventListener('change', syncPermVisibility);
    syncPermVisibility();
    const pwInp = isEdit ? null : el('input', { class: 'input', type: 'password', maxlength: '128', autocomplete: 'new-password', placeholder: '初始密码（至少 6 位）' });
    const pw2Inp = isEdit ? null : el('input', { class: 'input', type: 'password', maxlength: '128', autocomplete: 'new-password', placeholder: '再输入一次初始密码' });
    const saveBtn = el('button', { type: 'submit', form: 'adminUserForm', class: 'btn btn-primary', text: isEdit ? '保存修改' : '创建账号' });
    const close = () => { document.removeEventListener('keydown', onKey, true); backdrop.remove(); };
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); } };
    const fail = (msg, focusEl) => { errBox.textContent = msg; errBox.hidden = false; if (focusEl) focusEl.focus(); };

    const form = el('form', { id: 'adminUserForm', class: 'modal-body', style: 'display:flex;flex-direction:column;gap:12px', novalidate: 'novalidate', onsubmit: async (ev) => {
      ev.preventDefault();
      errBox.hidden = true;
      const username = usernameInp.value.trim();
      const display = displayInp.value.trim();
      if (!isEdit && !username) { fail('请填写用户名。', usernameInp); return; }
      if (!display) { fail('请填写姓名（显示在单据制单人里）。', displayInp); return; }
      if (!isEdit) {
        if (pwInp.value.length < 6) { fail('初始密码至少 6 位。', pwInp); return; }
        if (pwInp.value !== pw2Inp.value) { fail('两次输入的密码不一致。', pw2Inp); return; }
      }
      saveBtn.disabled = true; saveBtn.textContent = '正在保存…';
      try {
        const permissions = {
          modules: Object.fromEntries(MODULE_DEFS.map(([key]) => [key, !!permChecks[key].checked])),
          warehouse_ids: Object.keys(whChecks).filter((id) => whChecks[id].checked),
          desktop_access: roleSel.value === 'manager' ? !!desktopCb.checked : false,
        };
        if (isEdit) {
          const data = await api('POST', { action: 'update', id: existing.id, display_name: display, role: roleSel.value, permissions });
          if (isSelf(existing) && data.user && window.DajuApp && typeof window.DajuApp.setUser === 'function') {
            window.DajuApp.setUser(Object.assign({}, me(), { display_name: data.user.display_name, role: data.user.role, role_label: data.user.role_label, permissions: data.user.permissions }));
          }
          toast('已保存「' + display + '」的账号信息');
        } else {
          await api('POST', { action: 'create', username, display_name: display, password: pwInp.value, role: roleSel.value, permissions });
          toast('已创建账号「' + username + '」');
        }
        close();
        await load();
      } catch (err) {
        saveBtn.disabled = false; saveBtn.textContent = isEdit ? '保存修改' : '创建账号';
        fail(err.message || '保存失败，请重试。');
        if (err.code === 'USERNAME_TAKEN') usernameInp.focus();
      }
    } },
      el('div', { class: 'form-grid' },
        el('div', { class: 'field' }, el('label', { htmlFor: 'auUsername', text: '用户名' }), Object.assign(usernameInp, { id: 'auUsername' }),
          el('p', { class: 'field-hint', text: isEdit ? '用户名创建后不可修改' : '2–32 位字母、数字、下划线、点或短横线' })),
        el('div', { class: 'field' }, el('label', { htmlFor: 'auDisplay', text: '姓名' }), Object.assign(displayInp, { id: 'auDisplay' }),
          el('p', { class: 'field-hint', text: '开单的制单人 / 过账记录自动用这个名字' })),
        el('div', { class: 'field span-2' }, el('label', { htmlFor: 'auRole', text: '角色' }), Object.assign(roleSel, { id: 'auRole' })),
        isEdit ? null : el('div', { class: 'field' }, el('label', { htmlFor: 'auPw', text: '初始密码' }), Object.assign(pwInp, { id: 'auPw' })),
        isEdit ? null : el('div', { class: 'field' }, el('label', { htmlFor: 'auPw2', text: '确认初始密码' }), Object.assign(pw2Inp, { id: 'auPw2' })),
      ),
      permBox,
      errBox);

    const box = el('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'adminUserModalTitle' },
      el('div', { class: 'modal-head' },
        el('div', null, el('h2', { id: 'adminUserModalTitle', text: isEdit ? '编辑账号' : '新建账号' }),
          el('p', { class: 'modal-sub', text: isEdit ? (existing.display_name + '（' + existing.username + '）') : '创建后把用户名和初始密码告诉同事即可登录' })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', onclick: close }, svgIcon('x'))),
      form,
      el('div', { class: 'modal-foot' },
        el('span', { class: 'modal-foot-hint', text: isEdit ? '' : '密码至少 6 位，保存后只存不可逆的加盐哈希' }),
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: close }),
        saveBtn));
    const backdrop = el('div', { class: 'modal-backdrop', id: 'adminUserModal' }, box);
    backdrop.addEventListener('click', (e) => e.stopPropagation());
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) close(); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(backdrop);
    setTimeout(() => { (isEdit ? displayInp : usernameInp).focus(); }, 30);
  }

  function openResetPasswordModal(u) {
    const errBox = el('div', { class: 'form-error', role: 'alert', hidden: true });
    const pwInp = el('input', { class: 'input', type: 'password', maxlength: '128', autocomplete: 'new-password', placeholder: '新密码（至少 6 位）' });
    const pw2Inp = el('input', { class: 'input', type: 'password', maxlength: '128', autocomplete: 'new-password', placeholder: '再输入一次新密码' });
    const saveBtn = el('button', { type: 'submit', form: 'adminResetPwForm', class: 'btn btn-primary', text: '重置密码' });
    const close = () => { document.removeEventListener('keydown', onKey, true); backdrop.remove(); };
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); close(); } };
    const form = el('form', { id: 'adminResetPwForm', class: 'modal-body', style: 'display:flex;flex-direction:column;gap:12px', novalidate: 'novalidate', onsubmit: async (ev) => {
      ev.preventDefault();
      errBox.hidden = true;
      if (pwInp.value.length < 6) { errBox.textContent = '新密码至少 6 位。'; errBox.hidden = false; pwInp.focus(); return; }
      if (pwInp.value !== pw2Inp.value) { errBox.textContent = '两次输入的密码不一致。'; errBox.hidden = false; pw2Inp.focus(); return; }
      saveBtn.disabled = true; saveBtn.textContent = '正在重置…';
      try {
        await api('POST', { action: 'set_password', id: u.id, password: pwInp.value });
        close();
        toast('已重置「' + u.display_name + '」的密码，对方需要重新登录');
        await load();
      } catch (err) {
        saveBtn.disabled = false; saveBtn.textContent = '重置密码';
        errBox.textContent = err.message || '重置失败，请重试。'; errBox.hidden = false;
      }
    } },
      el('p', { class: 'field-hint', style: 'margin:0', text: '重置后该账号现有的登录会立即失效，需要用新密码重新登录。' }),
      el('div', { class: 'field' }, el('label', { htmlFor: 'arpPw', text: '新密码' }), Object.assign(pwInp, { id: 'arpPw' })),
      el('div', { class: 'field' }, el('label', { htmlFor: 'arpPw2', text: '确认新密码' }), Object.assign(pw2Inp, { id: 'arpPw2' })),
      errBox);
    const box = el('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'adminResetPwTitle' },
      el('div', { class: 'modal-head' },
        el('div', null, el('h2', { id: 'adminResetPwTitle', text: '重置密码' }), el('p', { class: 'modal-sub', text: u.display_name + '（' + u.username + '）' })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', onclick: close }, svgIcon('x'))),
      form,
      el('div', { class: 'modal-foot' },
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: close }),
        saveBtn));
    const backdrop = el('div', { class: 'modal-backdrop', id: 'adminResetPwModal' }, box);
    backdrop.addEventListener('click', (e) => e.stopPropagation());
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) close(); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(backdrop);
    setTimeout(() => pwInp.focus(), 30);
  }

  // ---------------- 行操作 ----------------
  async function toggleActive(u) {
    const next = !u.active;
    if (!next && !window.confirm('停用账号「' + u.display_name + '（' + u.username + '）」？\n停用后该账号不能登录，已登录的会话会立即失效。')) return;
    try {
      await api('POST', { action: 'set_active', id: u.id, active: next });
      toast(next ? '已启用「' + u.display_name + '」' : '已停用「' + u.display_name + '」');
      await load();
    } catch (err) { toast(err.message || '操作失败', true); }
  }

  async function removeUser(u) {
    if (!window.confirm('删除账号「' + u.display_name + '（' + u.username + '）」？\n删除后不可恢复；历史单据上的制单人文字不受影响。')) return;
    try {
      await api('POST', { action: 'delete', id: u.id });
      toast('已删除账号「' + u.username + '」');
      await load();
    } catch (err) { toast(err.message || '删除失败', true); }
  }

  // ---------------- 渲染 ----------------
  function render() {
    if (!rootEl) return;
    rootEl.replaceChildren();
    rootEl.appendChild(el('div', { class: 'page-head' },
      el('div', { class: 'page-title-wrap' },
        el('h1', { class: 'page-title', text: '账户管理' }),
        el('p', { class: 'page-desc', text: '给同事开账号、停用或重置密码。角色分管理员、经理、普通成员、顾客：经理和顾客使用安卓 App；开单的制单人自动取账号的姓名。' })),
      el('div', { class: 'page-actions' },
        el('button', { type: 'button', class: 'btn btn-ghost', text: '刷新', disabled: state.loading, onclick: () => load() }),
        el('button', { type: 'button', class: 'btn btn-primary', disabled: state.forbidden, onclick: () => openFormModal(null) }, svgIcon('plus'), el('span', { text: '新建账号' })))));

    if (state.forbidden) {
      rootEl.appendChild(el('div', { class: 'panel' }, el('div', { class: 'empty-state compact' },
        el('p', { class: 'empty-title', text: '需要管理员权限' }),
        el('p', { class: 'empty-desc', text: '当前账号不能查看或修改账号。请用管理员账号登录。' }))));
      return;
    }

    const panel = el('div', { class: 'panel flush' });
    if (state.error) {
      panel.appendChild(el('div', { class: 'panel-body' }, el('div', { class: 'banner err', role: 'alert' },
        el('span', { text: '读取账号列表失败：' + state.error }),
        el('button', { type: 'button', class: 'btn btn-secondary btn-sm', text: '重试', onclick: () => load() }))));
      rootEl.appendChild(panel);
      return;
    }
    if (state.loading && !state.loaded) {
      panel.appendChild(el('div', { class: 'empty-state compact' }, el('p', { class: 'empty-title', text: '正在读取账号…' })));
      rootEl.appendChild(panel);
      return;
    }

    const activeCount = state.items.filter((u) => u.active).length;
    const adminCount = state.items.filter((u) => u.active && u.role === 'admin').length;
    panel.appendChild(el('div', { class: 'admin-summary' },
      el('span', { text: '共 ' + state.items.length + ' 个账号' }),
      el('span', { text: '启用 ' + activeCount + ' 个' }),
      el('span', { text: '管理员 ' + adminCount + ' 个' })));

    const thead = el('thead', null, el('tr', null,
      el('th', { text: '用户名' }),
      el('th', { text: '姓名' }),
      el('th', { text: '角色' }),
      el('th', { text: '状态' }),
      el('th', { text: '最近登录' }),
      el('th', { text: '创建时间' }),
      el('th', { class: 'admin-col-actions', text: '操作' })));
    const tbody = el('tbody');
    for (const u of state.items) {
      const self = isSelf(u);
      tbody.appendChild(el('tr', { class: u.active ? '' : 'is-inactive' },
        el('td', null,
          el('span', { class: 'mono cell-main', text: u.username }),
          self ? el('span', { class: 'tag tag-accent', style: 'margin-left:6px', text: '当前登录' }) : null),
        el('td', null, el('span', { class: 'cell-main', text: u.display_name })),
        el('td', null, el('span', { class: 'tag ' + (u.role === 'admin' ? 'tag-accent' : 'tag-neutral'), text: roleLabel(u.role) }),
          permSummary(u) ? el('div', { class: 'cell-sub', style: 'margin-top:4px;max-width:260px;white-space:normal', text: permSummary(u) }) : null),
        el('td', null, u.active ? el('span', { class: 'tag tag-ok', text: '启用' }) : el('span', { class: 'tag tag-neutral', text: '已停用' })),
        el('td', { class: 'cell-sub', text: fmtTime(u.last_login_at) }),
        el('td', { class: 'cell-sub', text: fmtTime(u.created_at) }),
        el('td', { class: 'admin-col-actions' },
          el('div', { class: 'row-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '编辑', onclick: () => openFormModal(u) }),
            el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: '重置密码', onclick: () => openResetPasswordModal(u) }),
            self ? null : el('button', { type: 'button', class: 'btn btn-ghost btn-xs', text: u.active ? '停用' : '启用', onclick: () => toggleActive(u) }),
            self ? null : el('button', { type: 'button', class: 'btn btn-ghost btn-xs admin-danger', text: '删除', onclick: () => removeUser(u) }),
          ))));
    }
    panel.appendChild(el('div', { class: 'table-scroll' }, el('table', { class: 'data-table admin-table' }, thead, tbody)));
    panel.appendChild(el('div', { class: 'table-footnote', text: '提示：至少保留一个启用的管理员；不能停用或删除当前登录的账号。普通成员默认可用电脑端全部模块，可为单个账号关闭模块或限定仓库范围；经理默认使用安卓 App，可开启电脑端权限（仅能查看与保存待审核单据，不能过账）；顾客用安卓 App 只看库存，可扫码看价。' }));
    rootEl.appendChild(panel);
  }

  function mount(root) {
    rootEl = root;
    root.classList.add('admin-root');
    const user = me();
    if (!user || user.role !== 'admin') {
      state.forbidden = true;
      state.loaded = true;
      render();
      return undefined;
    }
    state.loaded = false;
    state.items = [];
    render();
    load();
    return () => { rootEl = null; };
  }

  host.addView({ id: 'admin', title: '账户管理', icon: 'users', mount });
})();
