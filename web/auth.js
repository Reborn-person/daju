/* 大橘进销存 — 登录 / 首次创建管理员 / 当前账号菜单 / 修改密码
 * 除登录相关接口外，服务端要求所有 /api/* 都带有效会话；未登录时只显示登录页。
 * 登录成功后整页刷新，让应用以新会话重新启动（换账号时不会残留上一个人的页面状态）。
 */
(function () {
  'use strict';

  let me = null;
  let gateShown = false;
  let gateInfo = { demo: false, catalogReview: false };

  function $(id) { return document.getElementById(id); }

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k === 'value') node.value = v;
        else node.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat(Infinity)) {
      if (c == null || c === false) continue;
      node.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function svgIcon(name, size) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'icon' + (size === 16 ? ' icon-16' : size === 18 ? ' icon-18' : size === 14 ? ' icon-14' : ''));
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }

  async function api(path, payload, method) {
    const opts = { method: method || (payload === undefined ? 'GET' : 'POST'), credentials: 'same-origin', headers: {} };
    if (payload !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(payload); }
    let res;
    try { res = await fetch(path, opts); } catch (e) { const err = new Error('无法连接本地服务，请确认服务已启动。'); err.code = 'NETWORK'; throw err; }
    let body = null;
    try { body = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok || !body || body.ok === false) {
      const info = (body && body.error) || {};
      const err = new Error(info.message || ('请求失败（HTTP ' + res.status + '）'));
      err.code = info.code || String(res.status);
      err.httpStatus = res.status;
      throw err;
    }
    return body.data || {};
  }

  // ---------------- 登录 / 首次创建管理员 ----------------
  function authField(cfg) {
    const input = el('input', {
      class: 'input',
      type: cfg.type || 'text',
      name: cfg.name,
      autocomplete: cfg.autocomplete,
      maxlength: cfg.maxlength,
      placeholder: cfg.placeholder,
      required: 'required',
    });
    input.id = cfg.id;
    if (cfg.value) input.value = cfg.value;

    let control = input;
    if (cfg.eye) {
      const eye = el('button', { type: 'button', class: 'auth-eye', 'aria-label': '显示密码', title: '显示密码' }, svgIcon('eye', 16));
      eye.addEventListener('click', () => {
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        eye.replaceChildren(svgIcon(show ? 'eye-off' : 'eye', 16));
        eye.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
        eye.title = show ? '隐藏密码' : '显示密码';
        input.focus();
      });
      control = el('div', { class: 'auth-pw-wrap' }, input, eye);
    }

    const field = el('div', { class: 'auth-field' },
      el('label', { class: 'auth-label', htmlFor: cfg.id, text: cfg.label }),
      control,
    );
    return { field, input };
  }

  function showGate(mode, notice) {
    gateShown = true;
    const gate = $('authGate');
    const shell = $('appShell');
    if (shell) shell.hidden = true;
    if (!gate) return;
    gate.hidden = false;
    gate.replaceChildren();

    const isSetup = mode === 'setup';
    const ledger = gateInfo.demo ? '演示账本' : gateInfo.catalogReview ? '资料复核副本' : '本地账本';
    const errBox = el('div', { class: 'form-error', role: 'alert', hidden: true });
    const showErr = (msg) => { errBox.textContent = msg; errBox.hidden = false; };

    const usernameF = authField({
      id: 'authUsername', label: '用户名', name: 'username', autocomplete: 'username', maxlength: 32,
      placeholder: isSetup ? '如 admin' : '请输入用户名', value: isSetup ? 'admin' : '',
    });
    const displayF = isSetup ? authField({
      id: 'authDisplay', label: '姓名', name: 'display_name', autocomplete: 'name', maxlength: 40,
      placeholder: '如 张三',
    }) : null;
    const pwF = authField({
      id: 'authPassword', label: '密码', name: 'password', type: 'password', eye: true,
      autocomplete: isSetup ? 'new-password' : 'current-password', maxlength: 128,
      placeholder: isSetup ? '至少 6 位' : '请输入密码',
    });
    const pw2F = isSetup ? authField({
      id: 'authPassword2', label: '确认密码', name: 'password2', type: 'password', eye: true,
      autocomplete: 'new-password', maxlength: 128, placeholder: '再次输入密码',
    }) : null;

    const submitLabel = isSetup ? '创建管理员并进入' : '登录';
    const submitBtn = el('button', { type: 'submit', class: 'btn btn-primary btn-block auth-submit', text: submitLabel });

    const form = el('form', {
      class: 'auth-form', novalidate: 'novalidate', onsubmit: async (ev) => {
        ev.preventDefault();
        errBox.hidden = true;
        const username = usernameF.input.value.trim();
        const password = pwF.input.value;
        if (!username) { showErr('请填写用户名。'); usernameF.input.focus(); return; }
        if (!password) { showErr('请填写密码。'); pwF.input.focus(); return; }
        if (isSetup) {
          const display = displayF.input.value.trim();
          if (!display) { showErr('请填写姓名（会显示在单据的制单人里）。'); displayF.input.focus(); return; }
          if (password.length < 6) { showErr('密码至少 6 位。'); pwF.input.focus(); return; }
          if (password !== pw2F.input.value) { showErr('两次输入的密码不一致。'); pw2F.input.focus(); return; }
        }
        submitBtn.disabled = true;
        submitBtn.textContent = isSetup ? '正在创建…' : '正在登录…';
        try {
          if (isSetup) await api('/api/auth/setup', { username, display_name: displayF.input.value.trim(), password });
          else await api('/api/auth/login', { username, password });
          location.reload();
        } catch (err) {
          submitBtn.disabled = false;
          submitBtn.textContent = submitLabel;
          showErr(err.message || '操作失败，请重试。');
          if (err.code === 'INVALID_CREDENTIALS' || err.code === 'INVALID_PASSWORD') { pwF.input.value = ''; pwF.input.focus(); }
        }
      },
    },
      usernameF.field,
      displayF ? displayF.field : null,
      isSetup ? el('p', { class: 'auth-hint', text: '用户名支持字母、数字、下划线；姓名会显示在单据制单人里。' }) : null,
      pwF.field,
      pw2F ? pw2F.field : null,
      errBox,
      submitBtn,
    );

    let extra = null;
    if (!isSetup) {
      const resetBox = el('div', { class: 'auth-reset-note', hidden: true },
        '关闭服务后在本机终端运行 ', el('code', { text: 'py -3 -X utf8 server.py --reset-admin' }), ' 即可重置管理员密码。');
      const toggleBtn = el('button', {
        type: 'button', class: 'auth-link', 'aria-expanded': 'false', text: '忘记管理员密码？',
        onclick: () => {
          resetBox.hidden = !resetBox.hidden;
          toggleBtn.setAttribute('aria-expanded', resetBox.hidden ? 'false' : 'true');
        },
      });
      extra = el('div', { class: 'auth-extra' }, toggleBtn, resetBox);
    }

    const pane = el('section', { class: 'auth-pane' },
      el('header', { class: 'auth-brand' },
        el('img', { src: './logo.svg', alt: '', width: '32', height: '32', class: 'auth-logo' }),
        el('div', { class: 'auth-brand-text' },
          el('span', { class: 'auth-brand-name', text: '大橘进销存' }),
          el('span', { class: 'auth-ledger' + (gateInfo.demo ? ' is-demo' : ''), text: ledger }))),
      el('div', { class: 'auth-main' },
        el('h2', { text: isSetup ? '创建管理员账号' : '登录' }),
        el('p', { class: 'auth-desc', text: isSetup
          ? '首次使用，请先创建管理员账号；之后可在「管理 › 账户管理」为同事开号。'
          : '请输入账号和密码。' }),
        notice ? el('div', { class: 'banner warn', role: 'status' }, el('span', { text: notice })) : null,
        form,
        extra),
      el('footer', { class: 'auth-foot', text: '账号与数据受登录保护，请妥善保管密码' }));

    gate.appendChild(el('div', { class: 'auth-layout' }, pane));
    setTimeout(() => { (isSetup ? displayF.input : usernameF.input).focus(); }, 30);
  }

  // 经理默认只使用安卓 App；管理员可在账户管理里为经理开通电脑端权限（desktop_access）
  function canUseDesktop(user) {
    if (!user) return false;
    if (user.role === 'admin' || user.role === 'member') return true;
    if (user.role === 'manager') return !!(user.permissions && user.permissions.desktop_access);
    return false;
  }

  function showMobileOnly(user) {
    const gate = $('authGate');
    if (!gate) return;
    gate.hidden = false;
    const roleLabel = user.role_label || (user.role === 'manager' ? '经理' : '顾客');
    const hint = user.role === 'manager'
      ? '该经理账号尚未开通电脑端权限，请联系管理员在「账户管理」中开启，或使用大橘进销存安卓 App 登录。'
      : '请使用大橘进销存安卓 App 登录；电脑网页端仅限管理员和普通成员使用。';
    gate.replaceChildren(el('div', { class: 'auth-layout' },
      el('div', { class: 'auth-card' },
        el('h2', { text: '请在安卓 App 上使用' }),
        el('p', { class: 'auth-desc', text: '账号「' + (user.display_name || user.username) + '」的角色是' + roleLabel + '，' + hint }),
        el('button', { type: 'button', class: 'btn btn-secondary', text: '退出登录', onclick: () => logout() }))));
  }

  // ---------------- 顶栏账号菜单 ----------------
  function setUser(user) {
    if (user !== undefined) me = user || me;
    const nameEl = $('userChipName');
    if (nameEl && me) nameEl.textContent = me.display_name || me.username || '账号';
    const roleEl = $('userMenuRole');
    if (roleEl && me) roleEl.textContent = (me.display_name || me.username) + ' · ' + (me.role_label || (me.role === 'admin' ? '管理员' : '普通成员')) + '（' + me.username + '）';
  }

  function closeUserMenu(restoreFocus) {
    const list = $('userMenuList');
    if (list) list.hidden = true;
    const btn = document.querySelector('[data-action="toggle-user-menu"]');
    if (btn) {
      btn.setAttribute('aria-expanded', 'false');
      if (restoreFocus) btn.focus();
    }
  }

  function toggleUserMenu() {
    const list = $('userMenuList');
    if (!list) return;
    const willOpen = list.hidden;
    closeUserMenu(false);
    if (willOpen) {
      list.hidden = false;
      const btn = document.querySelector('[data-action="toggle-user-menu"]');
      if (btn) btn.setAttribute('aria-expanded', 'true');
      const first = list.querySelector('button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])');
      if (first) first.focus();
    }
  }

  async function logout() {
    closeUserMenu();
    try { await api('/api/auth/logout', {}); } catch (e) { /* 即使接口失败也回到登录页 */ }
    location.reload();
  }

  // ---------------- 修改密码弹窗 ----------------
  function openChangePassword() {
    if (document.getElementById('changePwModal')) return;
    const cur = el('input', { class: 'input', type: 'password', autocomplete: 'current-password', maxlength: '128', placeholder: '当前密码' });
    const nw = el('input', { class: 'input', type: 'password', autocomplete: 'new-password', maxlength: '128', placeholder: '新密码（至少 6 位）' });
    const nw2 = el('input', { class: 'input', type: 'password', autocomplete: 'new-password', maxlength: '128', placeholder: '再输入一次新密码' });
    const errBox = el('div', { class: 'form-error', role: 'alert', hidden: true });
    const submitBtn = el('button', { type: 'submit', form: 'changePwForm', class: 'btn btn-primary', text: '保存新密码' });
    const returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const close = () => {
      document.removeEventListener('keydown', onKey, true);
      backdrop.remove();
      if (returnFocus && returnFocus.isConnected) returnFocus.focus();
    };
    const onKey = (ev) => {
      if (ev.key === 'Escape') {
        ev.preventDefault(); ev.stopPropagation(); close(); return;
      }
      if (ev.key !== 'Tab') return;
      const focusables = Array.from(backdrop.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'))
        .filter((node) => !node.hidden && node.getClientRects().length);
      if (!focusables.length) { ev.preventDefault(); return; }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    };

    const form = el('form', {
      id: 'changePwForm', class: 'modal-body', style: 'display:flex;flex-direction:column;gap:12px', novalidate: 'novalidate', onsubmit: async (ev) => {
        ev.preventDefault();
        errBox.hidden = true;
        if (!cur.value) { errBox.textContent = '请填写当前密码。'; errBox.hidden = false; cur.focus(); return; }
        if (nw.value.length < 6) { errBox.textContent = '新密码至少 6 位。'; errBox.hidden = false; nw.focus(); return; }
        if (nw.value !== nw2.value) { errBox.textContent = '两次输入的新密码不一致。'; errBox.hidden = false; nw2.focus(); return; }
        submitBtn.disabled = true; submitBtn.textContent = '正在保存…';
        try {
          await api('/api/auth/change-password', { current_password: cur.value, new_password: nw.value });
          close();
          if (window.dajuHost && typeof window.dajuHost.toast === 'function') window.dajuHost.toast('密码已修改，其他设备上的登录已失效');
        } catch (err) {
          submitBtn.disabled = false; submitBtn.textContent = '保存新密码';
          errBox.textContent = err.message || '修改失败，请重试。'; errBox.hidden = false;
          if (err.code === 'INVALID_PASSWORD') { cur.value = ''; cur.focus(); }
        }
      },
    },
      el('div', { class: 'field' }, el('label', { htmlFor: 'cpwCur', text: '当前密码' }), Object.assign(cur, { id: 'cpwCur' })),
      el('div', { class: 'field' }, el('label', { htmlFor: 'cpwNew', text: '新密码' }), Object.assign(nw, { id: 'cpwNew' })),
      el('div', { class: 'field' }, el('label', { htmlFor: 'cpwNew2', text: '确认新密码' }), Object.assign(nw2, { id: 'cpwNew2' })),
      errBox);
    const box = el('div', { class: 'modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'changePwTitle' },
      el('div', { class: 'modal-head' },
        el('div', null, el('h2', { id: 'changePwTitle', text: '修改密码' }),
          el('p', { class: 'modal-sub', text: me ? (me.display_name || '') + '（' + me.username + '）' : '' })),
        el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', onclick: close }, svgIcon('x'))),
      form,
      el('div', { class: 'modal-foot' },
        el('button', { type: 'button', class: 'btn btn-secondary', text: '取消', onclick: close }),
        submitBtn));
    const backdrop = el('div', { class: 'modal-backdrop', id: 'changePwModal' }, box);
    backdrop.addEventListener('click', (e) => e.stopPropagation());
    backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) close(); });
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(backdrop);
    setTimeout(() => cur.focus(), 30);
  }

  // ---------------- 启动 ----------------
  async function boot() {
    const gate = $('authGate');
    try {
      const status = await api('/api/auth/status');
      gateInfo = { demo: !!status.demo, catalogReview: !!status.catalog_review };
      if (status.setup_required) { showGate('setup'); return; }
      if (!status.authenticated || !status.user) { showGate('login'); return; }
      me = status.user;
      window.dajuCurrentUser = me;
      if (!canUseDesktop(me)) { showMobileOnly(me); return; }
      if (gate) gate.hidden = true;
      if ($('appShell')) $('appShell').hidden = false;
      setUser(me);
      if (window.DajuApp && typeof window.DajuApp.start === 'function') window.DajuApp.start();
    } catch (err) {
      if (gate) {
        gate.hidden = false;
        gate.replaceChildren(el('div', { class: 'auth-layout' },
          el('div', { class: 'auth-card' },
            el('h2', { text: '无法连接服务' }),
            el('p', { class: 'auth-desc', text: err.message || '请确认网络与服务状态后刷新页面。' }))));
      }
    }
  }

  function onUnauthorized() {
    if (gateShown) return;
    closeUserMenu();
    showGate('login', '登录已失效，请重新登录。');
  }

  document.addEventListener('click', (e) => {
    if (!e.target.closest('#userMenu')) closeUserMenu(false);
  });

  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const list = $('userMenuList');
    if (!list || list.hidden) return;
    e.preventDefault();
    e.stopPropagation();
    closeUserMenu(true);
  });

  window.DajuAuth = { boot, onUnauthorized, setUser, openChangePassword, logout, toggleUserMenu, closeUserMenu, currentUser: () => me };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
