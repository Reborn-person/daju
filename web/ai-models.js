/* AI 模型管理 —— 设置页的「AI 模型」「助手权限」两个分区
 * 整页渲染：顶部"当前对话模型"摘要条，左侧供应商列表，右侧「连接」与「模型列表」。
 * 拉取模型、添加模型、能力覆盖用弹出面板承载，不再把页面内容往下顶。
 * 保存语义：Base URL 与 API Key 各自即时保存；权限设置改动即生效。
 */
(function () {
  'use strict';

  const host = () => window.dajuAiHostBridge;
  const $ = (id) => document.getElementById(id);
  const UI_ICONS = () => window.dajuUiIcon;
  const EYE_SVG = window.dajuUiIcon ? window.dajuUiIcon.eye(15) : '';
  const EYE_OFF_SVG = window.dajuUiIcon ? window.dajuUiIcon.eyeOff(15) : '';
  const TRASH_SVG = window.dajuUiIcon ? window.dajuUiIcon.trash(15) : '';
  const PLUS_SVG = window.dajuUiIcon ? window.dajuUiIcon.plus(13) : '';
  const DOWN_SVG = window.dajuUiIcon ? window.dajuUiIcon.download(13) : '';
  const CLOSE_SVG = window.dajuUiIcon ? window.dajuUiIcon.x(16) : '';

  function btnContent(iconHtml, label, spinning) {
    return el('span', { class: 'mc-btn-inner' },
      iconHtml ? el('span', { class: 'mc-btn-ico', html: iconHtml }) : null,
      el('span', { text: label }),
    );
  }

  const ui = {
    cfg: null,
    selectedId: null,
    addingProvider: false,
    showCustomForm: false,
    customForm: { name: '', baseUrl: '', protocol: 'openai-compatible', error: '' },
    drafts: new Map(),
  };
  let aiRoot = null; // 设置页里承载「AI 模型」分区的容器
  let loadSeq = 0;    // 每次挂载递增，防止切换分区后被迟到的响应覆盖

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'html') node.innerHTML = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k in node && k !== 'list' && typeof v !== 'object') { try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); } }
        else node.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat(Infinity)) {
      if (c == null || c === false) continue;
      node.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function iconBadge(text, color, large, brandOpts) {
    const size = large ? 24 : 18;
    const bo = Object.assign({ size, fallback: text }, brandOpts || {});
    const htmlStr = window.dajuBrandIcon ? window.dajuBrandIcon(bo.providerId || '', bo) : '';
    const isRealBrand = !!(window.dajuBrandIcon && !htmlStr.includes('mc-letter-badge'));
    if (isRealBrand) {
      return el('span', { class: `mc-brand-mark${large ? ' mc-brand-mark-lg' : ''}`, html: htmlStr });
    }
    return el('span', { class: `mc-icon${large ? ' mc-icon-lg' : ''}`, style: `background:${color || '#78716C'}`, text: text || 'AI' });
  }

  function modelBrandNode(m, p) {
    const htmlStr = window.dajuModelBrandIcon ? window.dajuModelBrandIcon(m.id, p.id, { size: 16, fallback: p.icon }) : '';
    return el('span', { class: 'mc-model-brand-ico', html: htmlStr || '' });
  }

  function activeListProviders() {
    return (ui.cfg?.providers || []).filter((p) => p.in_list);
  }

  function findProvider(pid) {
    return (ui.cfg?.providers || []).find((p) => p.id === pid) || null;
  }

  function protocolShort(pidProto) {
    if (pidProto === 'openai-responses') return 'Responses';
    if (pidProto === 'anthropic-messages') return 'Messages';
    return '对话';
  }

  function fmtTokens(n) {
    if (!n || typeof n !== 'number') return '';
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + 'M';
    if (n >= 1000) return Math.round(n / 1024) + 'K';
    return String(n);
  }

  function profileTags(prof, hasOverrides) {
    const p = prof || {};
    const tags = [];
    const catCls = p.category === 'text' ? 'cat-text' : (p.category && p.category !== 'unknown' ? 'cat-nontext' : '');
    tags.push(el('span', { class: `mc-cap-tag ${catCls}`, text: p.category_label || '未识别' }));
    if (p.context_window) tags.push(el('span', { class: 'mc-cap-tag', text: fmtTokens(p.context_window) + ' 上下文' }));
    if (p.tools === true) tags.push(el('span', { class: 'mc-cap-tag cap-green', text: '工具调用' }));
    else if (p.tools === false && p.category === 'text') tags.push(el('span', { class: 'mc-cap-tag cat-nontext', text: '不支持工具' }));
    if (p.reasoning) tags.push(el('span', { class: 'mc-cap-tag cap-purple', text: '推理' }));
    if (p.vision) tags.push(el('span', { class: 'mc-cap-tag', text: '可读图' }));
    if (hasOverrides) tags.push(el('span', { class: 'mc-cap-tag cap-manual', text: '手动覆盖' }));
    return el('span', { class: 'mc-cap-tags' }, tags);
  }

  function isHttpUrl(v) {
    try { const u = new URL(v); return u.protocol === 'http:' || u.protocol === 'https:'; } catch (_) { return false; }
  }

  function getDraft(p) {
    let d = ui.drafts.get(p.id);
    if (!d) {
      d = {
        baseUrl: p.base_url || '',
        apiKey: '',
        showKey: false,
        keySavedFlash: false,
        urlSavedFlash: false,
        testing: false,
        testMsg: null,
        savingKey: false,
        savingUrl: false,
        fetch: null,
        addingModel: false,
        newModelId: '',
        newModelName: '',
        modelErr: '',
        listQuery: '',
      };
      ui.drafts.set(p.id, d);
    }
    return d;
  }

  function isKeyDirty(d) { return d.apiKey.trim().length > 0; }

  let refreshTimer = null;
  function refreshStateInBg() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => { host().refreshState({ force: true }).catch(() => {}); }, 120);
  }

  function postConfig(body, timeout = 15000) {
    return host().fetchJson('/api/ai/config', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), timeout,
    }).then((res) => {
      ui.cfg = res.data;
      syncPermInputs();
      refreshStateInBg();
      return res.data;
    });
  }

  function syncPermInputs() {
    document.querySelectorAll('input[name="mcAiMode"]').forEach((r) => {
      r.checked = r.value === (ui.cfg?.mode || 'read');
    });
    const cb = $('aiConfirmWritesCheck');
    if (cb) cb.checked = ui.cfg?.confirm_writes !== false;
  }

  // 保存状态文案显示在分区顶部的摘要条里
  function updateSaveStatus(pending, text, cls) {
    const st = $('mcSaveStatus');
    if (!st) return;
    st.textContent = text || (pending ? '有未保存的修改（API Key 或 Base URL）' : '所有改动已保存到本机');
    st.className = 'save-status' + (cls ? ` ${cls}` : (pending ? ' is-pending' : ' ok'));
  }

  // ---------------- 整体渲染 ----------------

  // 顶部摘要：AI 助手当前使用的模型，可在此直接切换
  function renderSummary() {
    const activeP = findProvider(ui.cfg.active_provider);
    const current = activeP && activeP.model ? (activeP.models.find((m) => m.id === activeP.model) || { id: activeP.model }) : null;
    const box = el('div', { class: 'mc-summary' },
      el('div', { class: 'mc-summary-text' },
        el('span', { class: 'mc-summary-label', text: '当前对话模型' }),
        el('span', { class: 'mc-summary-value' },
          iconBadge(activeP ? activeP.icon : 'AI', activeP ? activeP.color : null, true, activeP ? { providerId: activeP.id, baseUrl: activeP.base_url } : {}),
          el('span', { text: current ? ((current.display_name || current.id) + ' · ' + activeP.display_name) : '尚未选择对话模型' }))));
    if (activeP) {
      const enabledModels = activeP.models.filter((m) => m.enabled);
      const opts = enabledModels.length ? enabledModels : (activeP.model ? [{ id: activeP.model }] : []);
      const sel = el('select', { class: 'select sm', 'aria-label': '当前对话模型' });
      for (const m of opts) {
        const o = el('option', { value: m.id, text: (m.display_name || m.name || m.id) + (m.id ? '  ·  ' + m.id : '') });
        if (m.id === activeP.model) o.selected = true;
        sel.appendChild(o);
      }
      sel.addEventListener('change', async () => {
        try {
          await postConfig({ provider_activate: activeP.id, model: sel.value });
          renderAiPane();
          host().toast(`当前对话模型已切换为 ${sel.value}`);
        } catch (err) { host().toast('切换模型失败：' + err.message, true); renderAiPane(); }
      });
      box.appendChild(sel);
      if (!activeP.has_api_key) box.appendChild(el('span', { class: 'mc-hint-warn', text: '该供应商尚未保存 API Key' }));
    }
    box.appendChild(el('span', { class: 'save-status', id: 'mcSaveStatus' }));
    return box;
  }

  function renderAiPane(opts) {
    const o = opts || {};
    if (!aiRoot || !ui.cfg) return;
    const prevDetail = $('mcDetailScroll');
    const prevScroll = prevDetail && prevDetail.dataset.provider === ui.selectedId ? prevDetail.scrollTop : 0;
    const prevProvider = prevDetail ? prevDetail.dataset.provider : null;
    aiRoot.replaceChildren(renderSummary());
    const layout = el('div', { class: 'mc-layout' });
    layout.appendChild(renderSidebar());
    const right = el('div', { class: 'mc-detail-col' });

    if (ui.addingProvider) {
      right.appendChild(renderAddProviderPanel());
    } else {
      const list = activeListProviders();
      const selected = list.find((p) => p.id === ui.selectedId) || list[0] || null;
      if (selected) {
        ui.selectedId = selected.id;
        right.appendChild(renderDetail(selected));
      } else {
        right.appendChild(el('div', { class: 'mc-empty' }, '从左侧选择一个供应商，或点「添加供应商」开始使用'));
      }
    }
    layout.appendChild(right);
    aiRoot.appendChild(layout);

    const detailNow = $('mcDetailScroll');
    if (detailNow && !o.resetScroll) {
      detailNow.scrollTop = (prevProvider && prevProvider !== ui.selectedId) ? 0 : prevScroll;
      if (prevProvider && prevProvider !== ui.selectedId) {
        detailNow.classList.add('mc-fade-enter');
      }
    }
    const p = !ui.addingProvider ? findProvider(ui.selectedId) : null;
    const d = p ? getDraft(p) : null;
    const pending = !!(p && d && (isKeyDirty(d) || d.baseUrl.trim() !== (p.base_url || '')));
    updateSaveStatus(pending, pending ? '有未保存的修改（API Key 或 Base URL）' : '所有改动已保存到本机', pending ? 'is-pending' : 'ok');
  }

  function renderSidebar() {
    const list = activeListProviders();
    const side = el('div', { class: 'mc-sidebar' });
    side.appendChild(el('div', { class: 'mc-col-label', text: '供应商' }));
    const ul = el('div', { class: 'mc-provider-list', role: 'listbox', 'aria-label': '供应商列表' });
    if (!list.length) ul.appendChild(el('p', { class: 'mc-hint', style: 'padding:10px 8px', text: '还没有添加供应商' }));

    for (const p of list) {
      const sel = !ui.addingProvider && p.id === ui.selectedId;
      ul.appendChild(el(
        'button',
        {
          type: 'button', class: `mc-provider-item${sel ? ' is-selected' : ''}`, role: 'option',
          'aria-selected': sel ? 'true' : 'false', title: `${p.display_name}（${p.has_api_key ? '已配置 API Key' : '未配置 API Key'}）`,
          onclick: () => { ui.selectedId = p.id; ui.addingProvider = false; renderAiPane(); },
        },
        el('span', { class: `mc-dot ${p.has_api_key ? 'has-key' : 'no-key'}` }),
        iconBadge(p.icon, p.color, false, { providerId: p.id, baseUrl: p.base_url }),
        el('span', { class: 'mc-provider-name', text: p.display_name }),
        p.declared ? el('span', { class: 'mc-tag-mini', text: '自定义' }) : null,
      ));
    }
    side.appendChild(ul);

    side.appendChild(el(
      'button',
          { type: 'button', class: 'btn btn-secondary btn-block mc-add-provider-btn', onclick: () => { ui.addingProvider = true; renderAiPane(); } },
          btnContent(PLUS_SVG, '添加供应商'),
    ));
    return side;
  }

  // ---------------- 右栏：供应商详情 ----------------

  function fieldRow(label, ...bodyChildren) {
    return el('div', { class: 'mc-field' },
      el('span', { class: 'mc-field-label', text: label }),
      el('div', { class: 'mc-field-body' }, bodyChildren));
  }

  function renderDetail(p) {
    const d = getDraft(p);
    const wrap = el('div', { class: 'mc-detail', id: 'mcDetailScroll' });
    wrap.dataset.provider = p.id;

    wrap.appendChild(el(
      'div',
      { class: 'mc-detail-head' },
      iconBadge(p.icon, p.color, true, { providerId: p.id, baseUrl: p.base_url }),
      el('h3', { class: 'mc-detail-title', text: p.display_name }),
      el('span', { class: 'mc-pill mc-pill-neutral', text: p.declared ? '自定义' : '内置' }),
      ui.cfg.active_provider === p.id ? el('span', { class: 'mc-pill mc-pill-green', text: '正在使用' }) : null,
      el('span', { class: 'mc-spacer' }),
      el('button', {
        type: 'button', class: 'mc-icon-btn', title: '从列表移除（保留已配置的 API Key）', 'aria-label': '从列表移除',
        html: window.dajuUiIcon.trash(15),
        onclick: async () => {
          if (!window.confirm(`从列表移除供应商「${p.display_name}」？\n\n只从左侧列表移除，已配置的 API Key 会保留——以后重新添加这个供应商时会自动带回来。`)) return;
          try {
            await postConfig({ provider_remove_from_list: p.id });
            ui.selectedId = null;
            renderAiPane();
            host().toast('已从列表移除，API Key 已保留');
          } catch (err) { host().toast('移除失败：' + err.message, true); }
        },
      }),
    ));

    // Base URL
    const buInput = el('input', { class: 'input mc-input-code', type: 'text', value: d.baseUrl, placeholder: 'https://api.example.com/v1', 'aria-label': 'Base URL' });
    buInput.addEventListener('input', () => {
      d.baseUrl = buInput.value;
      const dirty = isKeyDirty(d) || d.baseUrl.trim() !== (p.base_url || '');
      updateSaveStatus(dirty, dirty ? '有未保存的修改（API Key 或 Base URL）' : '所有改动已保存到本机');
    });
    wrap.appendChild(fieldRow('Base URL', el('div', { class: 'mc-field-row' }, buInput,
      el('button', {
        type: 'button', class: `btn btn-sm btn-secondary${d.urlSavedFlash ? ' is-saved' : ''}`, disabled: d.savingUrl,
        onclick: () => saveBaseUrl(p, d),
      }, d.urlSavedFlash ? '✓ 已保存' : (d.savingUrl ? '保存中…' : '保存')))));

    // API 格式
    const protoSel = el('select', { class: 'select', 'aria-label': 'API 格式' });
    for (const pr of (ui.cfg.protocols || [])) {
      const o = el('option', { value: pr.id, text: pr.label });
      if (pr.id === p.protocol) o.selected = true;
      protoSel.appendChild(o);
    }
    protoSel.addEventListener('change', async () => {
      try {
        await postConfig({ provider_save: { id: p.id, protocol: protoSel.value } });
        if (d.fetch && d.fetch.status === 'ready') d.fetch = null;
        renderAiPane();
      } catch (err) { host().toast('切换 API 格式失败：' + err.message, true); renderAiPane(); }
    });
    const protoChildren = [
      el('div', { class: 'mc-field-row' }, protoSel,
        p.protocol_override ? el('button', {
          type: 'button', class: 'btn btn-sm btn-secondary', title: '恢复出厂默认协议',
          onclick: async () => {
            await postConfig({ provider_save: { id: p.id, protocol: p.default_protocol || 'openai-compatible' } });
            renderAiPane();
          },
        }, '恢复默认') : null),
      el('p', { class: p.protocol_override ? 'mc-hint mc-hint-warn' : 'mc-hint',
        text: p.protocol_override ? `已手动指定：${p.protocol}` : `接口路径：${p.protocol === 'anthropic-messages' ? 'POST /v1/messages' : p.protocol === 'openai-responses' ? 'POST /responses' : 'POST /chat/completions'}` }),
    ];
    wrap.appendChild(fieldRow('API 格式', protoChildren));

    // API Key
    const keyInput = el('input', {
      class: 'input', type: d.showKey ? 'text' : 'password', value: d.apiKey,
      placeholder: p.has_api_key ? `已保存密钥 ${p.api_key_preview}（留空保持原密钥）` : 'sk-…（留空表示未配置）',
      autocomplete: 'new-password', 'aria-label': 'API Key',
    });
    keyInput.addEventListener('input', () => {
      d.apiKey = keyInput.value;
      const dirty = isKeyDirty(d) || d.baseUrl.trim() !== (p.base_url || '');
      updateSaveStatus(dirty, dirty ? '有未保存的修改（API Key 或 Base URL）' : '所有改动已保存到本机');
    });
    const eyeBtn = el('button', {
      type: 'button', class: 'mc-key-eye', title: d.showKey ? '隐藏' : '显示', 'aria-label': d.showKey ? '隐藏密钥' : '显示密钥',
      html: d.showKey ? EYE_OFF_SVG : EYE_SVG,
      onclick: (e) => {
        d.showKey = !d.showKey;
        keyInput.type = d.showKey ? 'text' : 'password';
        e.currentTarget.innerHTML = d.showKey ? EYE_OFF_SVG : EYE_SVG;
        e.currentTarget.title = d.showKey ? '隐藏' : '显示';
        keyInput.focus();
        try { keyInput.setSelectionRange(keyInput.value.length, keyInput.value.length); } catch (_) {}
      },
    });
    const keyChildren = [
      el('div', { class: 'mc-field-row' },
        el('div', { class: 'mc-key-wrap' }, keyInput, eyeBtn),
        el('button', {
          type: 'button', class: `btn btn-sm btn-primary${d.keySavedFlash ? ' is-saved' : ''}`, disabled: d.savingKey,
          onclick: () => saveKey(p, d, false),
        }, d.keySavedFlash ? '✓ 已保存' : (d.savingKey ? '保存中…' : '保存')),
        el('button', {
          type: 'button', class: 'btn btn-sm btn-secondary', disabled: d.testing,
          onclick: () => testConnection(p, d),
        }, d.testing ? '测试中…' : '测试连接')),
    ];
    if (p.doc_url) keyChildren.push(el('a', { class: 'mc-link-key', href: p.doc_url, target: '_blank', rel: 'noreferrer' }, '获取 API Key', el('span', { class: 'mc-inline-ico', html: window.dajuUiIcon.external(11) })));
    if (d.testMsg) keyChildren.push(el('p', { class: d.testMsg.ok ? 'mc-status-ok' : 'mc-status-err', text: d.testMsg.text, role: 'status' }));
    const poolKeys = (ui.cfg.key_pool || []).filter((k) => k.provider === p.id);
    if (poolKeys.length) {
      const kpWrap = el('div', { class: 'mc-key-pool' }, el('span', { class: 'mc-key-pool-title', text: `Key 池（已存 ${poolKeys.length} 把，多把 Key 自动轮换抗限流）` }));
      for (const k of poolKeys) {
        const isCurrent = (p.api_key_preview || '') === (k.preview || '');
        kpWrap.appendChild(el('div', { class: 'mc-key-pool-row' },
          el('span', { class: 'mc-key-pool-mask', text: k.preview || '••••••' }),
          isCurrent ? el('span', { class: 'mc-key-pool-active', text: '当前使用' }) : el('button', {
            type: 'button', class: 'mc-text-btn',
            onclick: async () => {
              try { await postConfig({ provider_save: { id: p.id, select_pool_key: k.id } }); renderAiPane(); host().toast('已切换为池中的该把 Key'); }
              catch (err) { host().toast('切换失败：' + err.message, true); }
            },
          }, '使用'),
          el('button', {
            type: 'button', class: 'mc-icon-btn', style: 'width:22px;height:22px;font-size:11px', title: '从 Key 池移除', text: '✕',
            onclick: async () => {
              try { await postConfig({ provider_remove_pool_key: k.id }); renderAiPane(); }
              catch (err) { host().toast('移除失败：' + err.message, true); }
            },
          })));
      }
      keyChildren.push(kpWrap);
    }
    wrap.appendChild(fieldRow('API Key', keyChildren));

    wrap.appendChild(renderModelsSection(p, d));
    return wrap;
  }

  async function saveBaseUrl(p, d) {
    const bu = d.baseUrl.trim().replace(/\/+$/, '');
    if (!isHttpUrl(bu)) { host().toast('Base URL 需要以 http:// 或 https:// 开头', true); return; }
    d.savingUrl = true;
    try {
      await postConfig({ provider_save: { id: p.id, base_url: bu } });
      d.baseUrl = bu;
      d.savingUrl = false;
      d.urlSavedFlash = true;
      renderAiPane();
      setTimeout(() => { d.urlSavedFlash = false; if (aiRoot && aiRoot.isConnected) renderAiPane(); }, 2000);
    } catch (err) {
      d.savingUrl = false;
      host().toast('保存 Base URL 失败：' + err.message, true);
      renderAiPane();
    }
  }

  async function saveKey(p, d, silent) {
    const trimmed = d.apiKey.trim();
    if (!trimmed && p.has_api_key) {
      if (!silent && !window.confirm('输入框是空的。保存会删除已配置的 API Key，确定要清除吗？')) {
        d.apiKey = '';
        renderAiPane();
        return false;
      }
      if (silent) return true; // 底部统一保存时空输入不清空已存 Key，避免误删
      await postConfig({ provider_save: { id: p.id, clear_api_key: true } });
    } else if (trimmed) {
      d.savingKey = true;
      await postConfig({ provider_save: { id: p.id, api_key: trimmed } });
      d.savingKey = false;
    }
    d.apiKey = '';
    if (!silent) {
      d.keySavedFlash = true;
      renderAiPane();
      host().toast('API Key 已保存');
      setTimeout(() => { d.keySavedFlash = false; if (aiRoot && aiRoot.isConnected) renderAiPane(); }, 2000);
    }
    return true;
  }

  async function testConnection(p, d) {
    d.testing = true;
    d.testMsg = null;
    const btn = findBtnByText('测试连接');
    if (btn) { btn.disabled = true; btn.replaceChildren(btnContent(window.dajuUiIcon.loader(13), '测试中…')); }
    try {
      const body = { provider_id: p.id, base_url: d.baseUrl.trim(), protocol: p.protocol };
      if (d.apiKey.trim()) body.api_key = d.apiKey.trim();
      if (p.model) body.model = p.model;
      const res = await host().fetchJson('/api/ai/test', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), timeout: 30000,
      });
      const r = res.data || {};
      d.testMsg = r.ok
        ? { ok: true, text: `连接正常（${r.model} · ${protocolShort(p.protocol)}）：${r.reply || 'OK'}（耗时 ${r.latency_ms}ms）` }
        : { ok: false, text: r.error || '连接失败' };
    } catch (err) {
      d.testMsg = { ok: false, text: err.message || '请求测试接口失败' };
    } finally {
      d.testing = false;
      renderAiPane();
    }
  }

  function findBtnByText(txt) {
    return Array.from(document.querySelectorAll('#mcDetailScroll .btn')).find((b) => b.textContent.includes(txt));
  }

  // ---------------- 模型列表、拉取、添加 ----------------

  function renderModelsSection(p, d) {
    const sec = el('div', { class: 'mc-models-section' });
    const isActivePair = ui.cfg.active_provider === p.id && !!p.model;
    sec.appendChild(el(
      'div',
      { class: 'mc-models-head' },
      el('span', { class: 'mc-models-title', text: '模型列表' }),
      el('span', { class: 'mc-models-count', text: `${p.models.length} 个` }),
      isActivePair ? el('span', { class: 'mc-pill mc-pill-accent', text: `对话模型：${p.model}` }) : null,
      el('span', { class: 'mc-models-actions' },
        el('button', {
          type: 'button', class: 'btn btn-sm btn-secondary',
          onclick: () => openDiscovery(p, d), title: '向服务商请求模型清单，勾选后加入此供应商',
        }, btnContent(DOWN_SVG, '拉取模型')),
        el('button', {
          type: 'button', class: 'btn btn-sm btn-secondary',
          onclick: () => openAddModel(p, d),
        }, btnContent(PLUS_SVG, '添加模型'))
      )
    ));

    if (p.models.length > 5 || d.listQuery) {
      const qIn = el('input', { class: 'input sm', type: 'text', placeholder: '筛选已添加模型…', value: d.listQuery, 'aria-label': '筛选已添加模型' });
      const rowsBox = el('div', { class: 'mc-model-list' });
      const renderFilteredRows = () => {
        const q = d.listQuery.trim().toLowerCase();
        rowsBox.replaceChildren();
        const vis = p.models.filter((m) => !q || m.id.toLowerCase().includes(q) || (m.name || '').toLowerCase().includes(q));
        if (!vis.length) rowsBox.appendChild(el('p', { class: 'mc-empty-dashed', text: '没有符合筛选条件的模型' }));
        for (const m of vis) rowsBox.appendChild(renderModelRow(p, m));
      };
      qIn.addEventListener('input', () => { d.listQuery = qIn.value; renderFilteredRows(); });
      sec.appendChild(el('div', { class: 'mc-filter-bar' }, qIn));
      renderFilteredRows();
      sec.appendChild(rowsBox);
    } else if (!p.models.length) {
      sec.appendChild(el('p', { class: 'mc-empty-dashed', text: '该供应商下还没有模型 —— 点「拉取模型」从服务商清单里勾选，或「添加模型」手填一个 ID' }));
    } else {
      const rowsBox = el('div', { class: 'mc-model-list' });
      for (const m of p.models) rowsBox.appendChild(renderModelRow(p, m));
      sec.appendChild(rowsBox);
    }
    return sec;
  }

  function renderModelRow(p, m) {
    const prof = m.profile || { category: 'text', usable_for_chat: true };
    const usable = !!prof.usable_for_chat;
    const isCurrentModel = ui.cfg.active_provider === p.id && p.model === m.id;
    const d = getDraft(p);
    const niceName = m.display_name || m.name || m.id;

    const toggleBtn = el('button', {
      type: 'button', class: `mc-toggle${m.enabled ? ' on' : ''}`, role: 'switch', 'aria-checked': m.enabled ? 'true' : 'false',
      title: m.enabled ? '点击停用该模型' : '点击启用该模型',
      onclick: async (ev) => {
        const btn = ev.currentTarget;
        const next = !btn.classList.contains('on');
        // 原位即时反馈，不重建整个详情面板、不跳滚动
        btn.classList.toggle('on', next);
        btn.setAttribute('aria-checked', next ? 'true' : 'false');
        row.classList.toggle('is-off', !next);
        const useBtn = row.querySelector('.mc-model-select-btn');
        if (useBtn) useBtn.disabled = !next;
        m.enabled = next;
        try {
          await postConfig({ provider_save: { id: p.id, toggle_model: { id: m.id, enabled: next } } });
        } catch (err) {
          btn.classList.toggle('on', !next);
          m.enabled = !next;
          host().toast('操作失败：' + err.message, true);
        }
      },
    });

    const row = el('div', { class: `mc-model-row${m.enabled ? '' : ' is-off'}${isCurrentModel ? ' is-current-model' : ''}` },
      el('div', { class: 'mc-model-info-col' },
        el('div', { class: 'mc-model-name-line' },
          modelBrandNode(m, p),
          el('span', { class: 'mc-model-disp-name', text: niceName, title: niceName }),
          m.has_overrides ? el('span', { class: 'mc-cap-tag cap-manual', text: '手动覆盖' }) : null),
        el('div', { class: 'mc-model-sub-line' },
          el('span', { class: 'mc-model-id', text: m.id, title: m.id }),
          profileTags(prof, false))),
      isCurrentModel
        ? el('span', { class: 'mc-pill mc-pill-accent', text: '当前对话' })
        : usable
          ? el('button', {
              type: 'button', class: 'mc-model-select-btn', disabled: !m.enabled,
              title: m.enabled ? '设为 AI 助手首选通路（同模型其它通路自动互备）' : '请先开启右侧开关再设为对话模型',
              onclick: () => activateModel(p, m),
            }, '用于对话')
          : el('span', { class: 'mc-pill mc-pill-neutral', title: '非文本或不支持工具调用的模型不能作为对话模型' }, prof.category !== 'text' ? '非对话模型' : '不支持工具'),
      usable ? (() => {
        const sel = el('select', {
          class: 'select mc-select-xs-model', title: '这条模型使用的请求协议（默认跟随供应商，混合中转站可按模型指定）',
          'aria-label': `模型 ${m.id} 的协议`,
          onclick: (e) => e.stopPropagation(),
        });
        const optsList = [
          { v: '', label: '自动（' + ((m.effective_protocol === 'anthropic-messages') ? 'Messages' : m.effective_protocol === 'openai-responses' ? 'Responses' : '对话') + '）' },
          { v: 'openai-compatible', label: '对话' },
          { v: 'openai-responses', label: 'Responses' },
          { v: 'anthropic-messages', label: 'Messages' },
        ];
        const curExplicit = (m.protocol_override) ? m.effective_protocol : '';
        for (const it of optsList) {
          const o = el('option', { value: it.v, text: it.label });
          if (curExplicit === it.v && (it.v !== '' || !curExplicit)) o.selected = true;
          sel.appendChild(o);
        }
        sel.addEventListener('change', async () => {
          try {
            await postConfig({ provider_save: { id: p.id, model_protocol: { model_id: m.id, protocol: sel.value } } });
            renderAiPane();
          } catch (err) { host().toast('设置模型协议失败：' + err.message, true); }
        });
        return sel;
      })() : null,
      el('button', {
        type: 'button', class: 'mc-btn-xs mc-edit-btn', title: '调整模型能力参数', 'aria-label': `调整模型 ${m.id} 的能力参数`,
        html: window.dajuUiIcon.sliders(14),
        onclick: () => openOverrideEditor(p, m, d),
      }),
      el('button', {
        type: 'button', class: 'mc-icon-btn plain', style: 'width:26px;height:26px', title: '删除此模型', 'aria-label': `删除模型 ${m.id}`,
        html: TRASH_SVG,
        onclick: async (ev) => {
          if (!window.confirm(`删除模型「${m.id}」？\n\n只删除本系统里的这条模型配置，不影响服务商那边。`)) return;
          try {
            await postConfig({ provider_save: { id: p.id, remove_model: m.id } });
            row.classList.add('mc-row-remove');
            setTimeout(() => renderAiPane(), 130);
          } catch (err) { host().toast('删除模型失败：' + err.message, true); }
        },
      }),
      toggleBtn,
    );
    return row;
  }

  // 能力覆盖编辑器：渲染进弹出面板；done 关闭面板并刷新页面
  function buildModelOverrideEditor(p, m, d, done) {
    const ov = Object.assign({}, ((d.editOvDraft && d.editOvDraft.id === m.id) ? d.editOvDraft.data : null) || currentOverridesOf(p, m.id));
    const keep = (k, v) => { ov[k] = v; d.editOvDraft = { id: m.id, data: ov }; };

    const catSel = el('select', { class: 'select sm' });
    [['', '自动识别'], ['text', '文本对话'], ['image', '生图'], ['video', '视频'], ['audio', '音频'], ['vector', '向量'], ['rerank', '重排']].forEach(([v, label]) => {
      const o = el('option', { value: v, text: label });
      if ((ov.category || '') === v) o.selected = true;
      catSel.appendChild(o);
    });
    catSel.addEventListener('change', () => keep('category', catSel.value || undefined));

    const ctxIn = el('input', { class: 'input sm', type: 'number', placeholder: '如 131072', value: ov.context_window || '' });
    ctxIn.addEventListener('input', () => keep('context_window', ctxIn.value ? Number(ctxIn.value) : undefined));

    const outIn = el('input', { class: 'input sm', type: 'number', placeholder: '如 8192', value: ov.max_output_tokens || '' });
    outIn.addEventListener('input', () => keep('max_output_tokens', outIn.value ? Number(outIn.value) : undefined));

    const boolSel = (key, labelOn, labelOff) => {
      const s = el('select', { class: 'select sm' });
      [['', '自动识别'], ['true', labelOn], ['false', labelOff]].forEach(([v, l]) => {
        const o = el('option', { value: v, text: l });
        if (ov[key] === true && v === 'true') o.selected = true;
        if (ov[key] === false && v === 'false') o.selected = true;
        s.appendChild(o);
      });
      s.addEventListener('change', () => keep(key, s.value === '' ? undefined : s.value === 'true'));
      return s;
    };

    return el('div', { class: 'mc-model-edit-panel' },
      el('div', { class: 'mc-edit-grid' },
        el('label', {}, '用途分类', catSel),
        el('label', {}, '上下文窗口 Token', ctxIn),
        el('label', {}, '最大输出 Token', outIn),
        el('label', {}, '工具调用能力', boolSel('tools', '支持工具', '不支持工具')),
        el('label', {}, '推理/思考能力', boolSel('reasoning', '支持推理', '不推理')),
        el('label', {}, '读图视觉能力', boolSel('vision', '可读图', '不支持读图'))),
      el('div', { class: 'mc-disc-bar', style: 'justify-content:flex-end' },
        m.has_overrides ? el('button', {
          type: 'button', class: 'link-btn text-muted', style: 'margin-right:auto',
          onclick: async () => {
            try {
              await postConfig({ provider_save: { id: p.id, model_overrides: { model_id: m.id, overrides: {} } } });
              d.editOvDraft = null; d.editingModelId = null;
              done();
              host().toast('已恢复自动识别');
            } catch (err) { host().toast('恢复失败：' + err.message, true); }
          },
        }, '恢复全部自动识别') : null,
        el('button', { type: 'button', class: 'btn btn-ghost', onclick: done }, '取消'),
        el('button', {
          type: 'button', class: 'btn btn-primary',
          onclick: async () => {
            try {
              await postConfig({ provider_save: { id: p.id, model_overrides: { model_id: m.id, overrides: ov } } });
              done();
              host().toast('模型能力覆盖已保存');
            } catch (err) { host().toast('保存失败：' + err.message, true); }
          },
        }, '保存覆盖')));
  }

  function openOverrideEditor(p, m, d) {
    openMcModal('调整模型能力参数 · ' + m.id, (body, api) => {
      body.appendChild(buildModelOverrideEditor(p, m, d, () => { api.close(); renderAiPane(); }));
    }, { wide: true });
  }

  function currentOverridesOf(p, mid) {
    const row = (ui.cfg.providers || []).find((r) => r.id === p.id);
    const m = row?.models?.find((x) => x.id === mid);
    return {};
  }

  async function activateModel(p, m) {
    try {
      await postConfig({ provider_activate: p.id, model: m.id });
      renderAiPane();
      host().toast(`已启用 ${p.display_name} 的 ${m.id} 作为当前对话模型`);
    } catch (err) { host().toast('启用失败：' + err.message, true); }
  }

  // ---------------- 弹出面板 ----------------

  // 通用弹出面板：挂在 body 上，自带 Esc / 点遮罩关闭；关闭时整块从 DOM 移除
  function openMcModal(title, build, opts) {
    const o = opts || {};
    const bd = el('div', { class: 'modal-backdrop', id: 'mcModal' });
    const box = el('div', { class: 'modal' + (o.wide ? ' modal-wide' : ''), role: 'dialog', 'aria-modal': 'true', 'aria-label': title });
    const from = document.activeElement;
    const api = { onClose: null, close: null };
    const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); api.close(); } };
    api.close = () => {
      if (!bd.isConnected) return;
      document.removeEventListener('keydown', onKey, true);
      bd.remove();
      if (from && typeof from.focus === 'function') from.focus();
      if (typeof api.onClose === 'function') api.onClose();
    };
    const body = el('div', { class: 'modal-body' });
    build(body, api);
    box.appendChild(el('div', { class: 'modal-head' },
      el('h2', { text: title }),
      el('button', { type: 'button', class: 'icon-btn', 'aria-label': '关闭', html: CLOSE_SVG, onclick: api.close })));
    box.appendChild(body);
    bd.appendChild(box);
    // 面板自己管理关闭，不让宿主的全局点击委托把遮罩当成普通弹窗
    bd.addEventListener('click', (e) => e.stopPropagation());
    bd.addEventListener('mousedown', (e) => { if (e.target === bd) api.close(); });
    document.body.appendChild(bd);
    document.addEventListener('keydown', onKey, true);
    requestAnimationFrame(() => {
      const first = bd.querySelector('input, select, textarea, button.btn');
      if (first) first.focus();
    });
    return api;
  }

  // 拉取模型：向服务商请求清单，在弹出面板里勾选后加入此供应商
  function openDiscovery(p, d) {
    const f = { status: 'loading', items: [], selected: new Set(), error: '', query: '', statusFilter: 'all' };
    const modal = openMcModal('拉取模型', (body) => {
      body.appendChild(el('div', { id: 'mcDiscoveryPanel' }));
    }, { wide: true });
    const paint = () => {
      const panel = $('mcDiscoveryPanel');
      if (!panel) return; // 面板已关闭，迟到的响应直接丢弃
      panel.replaceChildren(renderDiscoveryContent(p, d, f, paint, modal));
    };
    const load = async () => {
      f.status = 'loading'; f.error = ''; f.items = []; f.selected = new Set();
      paint();
      try {
        const body = { provider_id: p.id, base_url: d.baseUrl.trim(), protocol: p.protocol };
        if (d.apiKey.trim()) body.api_key = d.apiKey.trim();
        const res = await host().fetchJson('/api/ai/models', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), timeout: 25000,
        });
        const items = (res.data && res.data.items) || ((res.data?.models || []).map((id) => ({ id, name: '' })));
        f.status = 'ready'; f.items = items;
      } catch (err) {
        f.status = 'error'; f.error = err.message || '拉取模型失败';
      }
      paint();
    };
    modal.onClose = () => renderAiPane();
    load();
  }

  function renderDiscoveryContent(p, d, f, paint, modal) {
    const box = el('div', { class: 'mc-disc-body' });

    if (f.status === 'loading') {
      box.appendChild(el('p', { class: 'mc-hint' }, btnContent(window.dajuUiIcon.loader(14), `正在向 ${d.baseUrl} 拉取模型清单…`)));
      return box;
    }
    if (f.status === 'error') {
      box.appendChild(el('p', { class: 'mc-status-err', text: '⚠ ' + f.error }));
      box.appendChild(el('div', { class: 'mc-disc-bar' },
        el('button', { type: 'button', class: 'btn btn-sm btn-secondary', onclick: () => modal.reload() }, '重试'),
        el('button', { type: 'button', class: 'btn btn-sm btn-ghost', onclick: () => modal.close() }, '关闭')));
      return box;
    }

    const existingIds = new Set(p.models.map((m) => m.id));
    const filtered = () => {
      const q = f.query.trim().toLowerCase();
      return f.items.filter((it) => {
        const exists = existingIds.has(it.id);
        if (f.statusFilter === 'new' && exists) return false;
        if (f.statusFilter === 'added' && !exists) return false;
        if (f.statusFilter === 'chat') {
          const pr = it.profile || {};
          if (pr.usable_for_chat === false || (pr.category && pr.category !== 'text')) return false;
        }
        if (q && !it.id.toLowerCase().includes(q) && !(it.name || '').toLowerCase().includes(q)) return false;
        return true;
      });
    };

    const qIn = el('input', { class: 'input sm', type: 'text', placeholder: '搜索模型 ID 或名称…', value: f.query, 'aria-label': '搜索拉取的模型' });
    const stSel = el('select', { class: 'select sm', 'aria-label': '拉取状态筛选' },
      el('option', { value: 'all', text: '全部状态' }),
      el('option', { value: 'new', text: '未加入' }),
      el('option', { value: 'added', text: '已加入' }),
      el('option', { value: 'chat', text: '仅对话文本' }));
    stSel.value = f.statusFilter;

    const listBox = el('div', { class: 'mc-disc-list' });
    const statsEl = el('span', { class: 'mc-disc-stats' });
    const applyBtn = el('button', { type: 'button', class: 'btn btn-primary' });

    const syncApplyBtn = () => {
      const np = [...f.selected].filter((id) => !existingIds.has(id));
      applyBtn.textContent = np.length ? `应用所选（新增 ${np.length}）` : '应用所选';
      applyBtn.disabled = np.length === 0;
    };
    const refreshDiscView = () => {
      const vis = filtered();
      statsEl.textContent = `筛选出 ${vis.length} 项 · 已勾选 ${f.selected.size} 项`;
      syncApplyBtn();
      listBox.replaceChildren();
      if (!vis.length) {
        listBox.appendChild(el('p', { class: 'mc-empty-dashed', style: 'padding:14px', text: f.items.length ? '没有符合搜索或筛选条件的模型。' : '服务商没有返回模型，可点「添加模型」手填。' }));
      }
      for (const it of vis) {
        const exists = existingIds.has(it.id);
        const cb = el('input', { type: 'checkbox', checked: f.selected.has(it.id), disabled: exists });
        cb.addEventListener('change', () => {
          if (cb.checked) f.selected.add(it.id); else f.selected.delete(it.id);
          statsEl.textContent = `筛选出 ${vis.length} 项 · 已勾选 ${f.selected.size} 项`;
          syncApplyBtn();
        });
        listBox.appendChild(el('label', { class: 'mc-disc-item' },
          cb,
          el('span', { class: 'mc-disc-id', text: it.id, title: it.id }),
          profileTags(it.profile, false),
          exists ? el('span', { class: 'mc-pill mc-pill-neutral', text: '已加入' }) : null,
        ));
      }
    };

    qIn.addEventListener('input', () => { f.query = qIn.value; refreshDiscView(); });
    stSel.addEventListener('change', () => { f.statusFilter = stSel.value; refreshDiscView(); });
    applyBtn.addEventListener('click', async () => {
      const picked = f.items.filter((it) => f.selected.has(it.id) && !existingIds.has(it.id));
      if (!picked.length) return;
      applyBtn.disabled = true;
      try {
        await postConfig({ provider_save: { id: p.id, add_models: picked.map((it) => ({ id: it.id, name: it.name || '', enabled: true })) } });
        modal.close();
        host().toast(`已加入 ${picked.length} 个模型`);
      } catch (err) { host().toast('添加模型失败：' + err.message, true); refreshDiscView(); }
    });

    box.appendChild(el('div', { class: 'mc-disc-bar' }, qIn, stSel));
    box.appendChild(el('div', { class: 'mc-disc-bar' }, statsEl, el('span', { class: 'mc-spacer' }),
      el('button', { type: 'button', class: 'link-btn', onclick: () => { for (const it of filtered()) if (!existingIds.has(it.id)) f.selected.add(it.id); refreshDiscView(); } }, '仅选当前结果'),
      el('button', { type: 'button', class: 'link-btn text-muted', onclick: () => { for (const it of filtered()) f.selected.delete(it.id); refreshDiscView(); } }, '取消当前勾选')));
    box.appendChild(listBox);
    box.appendChild(el('div', { class: 'mc-disc-bar', style: 'justify-content:flex-end' }, applyBtn,
      el('button', { type: 'button', class: 'btn btn-secondary', onclick: () => modal.close() }, '关闭')));
    refreshDiscView();
    return box;
  }

  // 添加模型：手填模型 ID，自动识别能力
  function openAddModel(p, d) {
    const modal = openMcModal('添加模型', (body) => {
      const idIn = el('input', { class: 'input', type: 'text', placeholder: '模型 ID（必填，如 deepseek-chat）', value: d.newModelId, 'aria-label': '新模型 ID' });
      const nameIn = el('input', { class: 'input', type: 'text', placeholder: '显示名（选填）', value: d.newModelName, 'aria-label': '新模型显示名' });
      const recBox = el('p', { class: 'field-hint', style: 'display:none' });
      let recTimer = null;
      const previewRecognize = () => {
        clearTimeout(recTimer);
        const mid = d.newModelId.trim();
        if (!mid) { recBox.style.display = 'none'; return; }
        recTimer = setTimeout(async () => {
          try {
            const res = await host().fetchJson('/api/ai/recognize', {
              method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ model_id: mid }), timeout: 5000,
            });
            const pr = res.data?.profile || {};
            recBox.style.display = '';
            recBox.textContent = '自动识别：' + (pr.category_label || '未识别')
              + (pr.context_window ? ' · 上下文 ' + fmtTokens(pr.context_window) : '')
              + (pr.max_output_tokens ? ' · 最大输出 ' + fmtTokens(pr.max_output_tokens) : '')
              + (pr.tools === true ? ' · 支持工具' : pr.tools === false ? ' · 不支持工具' : '')
              + (pr.reasoning ? ' · 推理' : '') + (pr.vision ? ' · 可读图' : '')
              + (pr.usable_for_chat === false ? '（不能作为对话模型）' : '');
          } catch (_) { recBox.style.display = 'none'; }
        }, 220);
      };
      idIn.addEventListener('input', () => { d.newModelId = idIn.value; previewRecognize(); });
      nameIn.addEventListener('input', () => { d.newModelName = nameIn.value; });

      const errEl = el('p', { class: 'mc-status-err', style: d.modelErr ? '' : 'display:none', text: d.modelErr });
      const confirmAdd = async () => {
        const mid = d.newModelId.trim();
        if (!mid) { errEl.textContent = '模型 ID 不能为空'; errEl.style.display = ''; return; }
        if (p.models.some((m) => m.id === mid)) { errEl.textContent = `该供应商下已有模型 ${mid}`; errEl.style.display = ''; return; }
        try {
          await postConfig({ provider_save: { id: p.id, add_models: [{ id: mid, name: d.newModelName.trim(), enabled: true }] } });
          d.newModelId = ''; d.newModelName = ''; d.modelErr = '';
          modal.close();
          renderAiPane();
          host().toast(`已添加模型 ${mid}`);
        } catch (err) { errEl.textContent = err.message || '添加失败'; errEl.style.display = ''; }
      };
      idIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); confirmAdd(); } });

      body.appendChild(el('div', { class: 'mc-add-model-form' },
        el('div', { class: 'mc-disc-bar' }, idIn, nameIn,
          el('button', { type: 'button', class: 'btn btn-ghost', onclick: () => { d.modelErr = ''; modal.close(); } }, '取消'),
          el('button', { type: 'button', class: 'btn btn-primary', onclick: confirmAdd }, '确认添加')),
        recBox, errEl));
    });
  }

  // ---------------- 添加供应商页 ----------------

  function renderAddProviderPanel() {
    const activeIds = new Set(activeListProviders().map((p) => p.id));
    const wrap = el('div', { class: 'mc-detail', style: 'padding-right:4px' });
    wrap.appendChild(el('div', { class: 'mc-detail-head' },
      el('button', {
        type: 'button', class: 'mc-icon-btn plain', title: '返回', 'aria-label': '返回',
        onclick: () => { ui.addingProvider = false; renderAiPane(); },
        html: window.dajuUiIcon.arrowLeft(17),
      }),
      el('h3', { class: 'mc-detail-title', text: '添加供应商' })));

    wrap.appendChild(el('div', { class: 'mc-add-section-title', text: '内置' }));
    const grid = el('div', { class: 'mc-add-grid' });
    for (const cat of (ui.cfg.catalog || [])) {
      const exists = activeIds.has(cat.id);
      grid.appendChild(el('button', {
        type: 'button', class: 'mc-add-card-btn', title: exists ? `${cat.display_name}（已在列表，点击切换过去）` : `添加 ${cat.display_name}`,
        onclick: async () => {
          try {
            await postConfig({ provider_add: { catalog_id: cat.id, select: true } });
            ui.selectedId = cat.id;
            ui.addingProvider = false;
            renderAiPane();
            if (!exists) host().toast(`已添加供应商 ${cat.display_name}`);
          } catch (err) { host().toast('添加失败：' + err.message, true); }
        },
      },
        iconBadge(cat.icon, cat.color, true, { providerId: cat.id, baseUrl: cat.base_url }),
        el('span', { class: 'mc-add-card-name', text: cat.display_name }),
        el('span', { class: 'mc-pill mc-pill-neutral', text: protocolShort(cat.protocol) }),
        exists ? el('span', { style: 'color:#10B981;font-size:13px;font-weight:700', text: '✓' }) : null));
    }
    wrap.appendChild(grid);

    wrap.appendChild(el('div', { class: 'mc-add-section-title', style: 'margin-top:18px', text: '其它' }));
    if (!ui.showCustomForm) {
      wrap.appendChild(el('button', {
        type: 'button', class: 'btn btn-secondary btn-block', style: 'height:42px;border-style:dashed',
        onclick: () => { ui.showCustomForm = true; renderAiPane(); },
      }, btnContent(PLUS_SVG, '创建自定义供应商')));
    } else {
      const cf = ui.customForm;
      const nameIn = el('input', { class: 'input sm', type: 'text', placeholder: '供应商名称，如 我的中转站', value: cf.name, 'aria-label': '自定义供应商名称' });
      const buIn = el('input', { class: 'input mc-input-code', type: 'text', placeholder: 'Base URL，如 https://api.example.com/v1', value: cf.baseUrl, 'aria-label': '自定义供应商 Base URL' });
      const prSel = el('select', { class: 'select sm', 'aria-label': '自定义供应商协议' });
      for (const pr of (ui.cfg.protocols || [])) {
        const o = el('option', { value: pr.id, text: pr.label });
        if (pr.id === cf.protocol) o.selected = true;
        prSel.appendChild(o);
      }
      nameIn.addEventListener('input', () => { cf.name = nameIn.value; });
      buIn.addEventListener('input', () => { cf.baseUrl = buIn.value; });
      prSel.addEventListener('change', () => { cf.protocol = prSel.value; });
      const errP = el('p', { class: 'mc-status-err', style: cf.error ? '' : 'display:none', text: cf.error });

      const createBtn = el('button', {
        type: 'button', class: 'btn btn-sm btn-primary',
        onclick: async () => {
          cf.error = '';
          if (!cf.name.trim()) { cf.error = '请填供应商名称'; errP.textContent = cf.error; errP.style.display = ''; return; }
          if (!isHttpUrl(cf.baseUrl.trim())) { cf.error = 'Base URL 需要以 http:// 或 https:// 开头'; errP.textContent = cf.error; errP.style.display = ''; return; }
          createBtn.disabled = true;
          try {
            await postConfig({ provider_add: { name: cf.name.trim(), base_url: cf.baseUrl.trim(), protocol: cf.protocol, select: true } });
            ui.selectedId = ui.cfg.selected_provider || ui.cfg.active_provider;
            ui.addingProvider = false;
            ui.showCustomForm = false;
            ui.customForm = { name: '', baseUrl: '', protocol: 'openai-compatible', error: '' };
            renderAiPane();
            host().toast('已创建自定义供应商，请填写 API Key 并拉取或添加模型');
          } catch (err) {
            createBtn.disabled = false;
            errP.textContent = err.message || '创建失败'; errP.style.display = '';
          }
        },
      }, '创建并添加');

      wrap.appendChild(el('div', { class: 'mc-custom-box' },
        nameIn, buIn, prSel, errP,
        el('div', { class: 'mc-disc-bar' }, createBtn,
          el('button', { type: 'button', class: 'btn btn-sm btn-secondary', onclick: () => { ui.showCustomForm = false; cf.error = ''; renderAiPane(); } }, '取消'),
          el('span', { class: 'mc-hint', text: 'Base URL 写到 /v1 即可' }))));
    }
    return wrap;
  }

  // ---------------- 设置页挂载入口 ----------------

  async function loadConfig() {
    const res = await host().fetchJson('/api/ai/config', { timeout: 10000 });
    ui.cfg = res.data;
    return res.data;
  }

  // 设置 › AI 模型
  async function mountAi(root) {
    const seq = ++loadSeq;
    aiRoot = root;
    root.replaceChildren(el('p', { class: 'page-desc', text: '正在读取 AI 配置…' }));
    try {
      await loadConfig();
    } catch (err) {
      if (seq !== loadSeq) return; // 用户已切到别的分区
      root.replaceChildren(el('div', { class: 'banner err' }, el('span', { text: '读取 AI 配置失败：' + (err.message || '') })));
      return;
    }
    if (seq !== loadSeq) return;
    ui.addingProvider = false;
    ui.showCustomForm = false;
    ui.selectedId = ui.cfg.selected_provider || ui.cfg.active_provider || activeListProviders()[0]?.id || null;
    ui.drafts.clear();
    renderAiPane({ resetScroll: true });
  }

  // 设置 › 助手权限：改动即保存
  async function mountPerm(root) {
    if (!ui.cfg) { try { await loadConfig(); } catch (_) { /* 读不到时按默认值渲染 */ } }
    const modes = [
      ['read', '只读模式', '只能查询商品、库存、单据与流水，不能改账'],
      ['preview', '预演模式', '模拟试算开单结果，不真正写入账本'],
      ['write', '记账模式', '允许真实开单与改库存，建议配合「写前确认」使用'],
    ];
    const status = el('p', { class: 'save-status', id: 'mcPermStatus' });
    const confirmSwitch = el('label', { class: 'switch' },
      el('input', { type: 'checkbox', id: 'aiConfirmWritesCheck' }), el('span', { class: 'switch-track' }));
    root.replaceChildren(
      el('section', { class: 'panel settings-card' },
        el('h3', { text: 'AI 权限模式' }),
        el('p', { text: '控制 AI 助手在对话中对库存账本的操作范围，修改后立即生效，无需重启。' }),
        el('div', { class: 'mode-cards' }, modes.map(([v, title, sub]) => el('label', { class: 'mode-card' },
          el('input', { type: 'radio', name: 'mcAiMode', value: v }),
          el('strong', { text: title }),
          el('small', { text: sub }))))),
      el('section', { class: 'panel settings-card' },
        el('div', { class: 'setting-row' },
          el('div', null,
            el('h4', { text: '写操作执行确认' }),
            el('p', { text: '开启后，AI 准备写账前先列出执行计划，经你点击确认才落库（仅记账模式生效）。' })),
          confirmSwitch)),
      status);
    syncPermInputs();
    root.querySelectorAll('input[name="mcAiMode"]').forEach((r) => r.addEventListener('change', async () => {
      if (!r.checked) return;
      try {
        await postConfig({ mode: r.value });
        status.textContent = '✓ 权限模式已保存并立即生效';
        host().toast('AI 权限模式已更新');
      } catch (err) { host().toast('保存失败：' + err.message, true); }
    }));
    $('aiConfirmWritesCheck').addEventListener('change', async (e) => {
      try {
        await postConfig({ confirm_writes: e.target.checked });
        status.textContent = '✓ 写操作确认设置已保存';
      } catch (err) { host().toast('保存失败：' + err.message, true); }
    });
  }

  // 兼容旧入口：dajuAiModels.open() 现在直接跳到 设置 › AI 模型
  function open(section) {
    if (window.dajuHost && typeof window.dajuHost.openView === 'function') {
      window.dajuHost.openView('settings', { section: section || 'ai' });
    }
  }

  window.dajuAiModels = { open, mountAi, mountPerm };
})();
