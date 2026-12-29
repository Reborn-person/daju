/* AI 面板模型选择器（参照 moling agentModelOptions + ProviderIcon + SelectMenu）
 * - 触发器：实际生效通路的供应商品牌图标 + 模型友好名称 + 通路数徽标
 * - 弹出层：按标准模型分组，列出有 Key 可用的供应商通路；
 *          点击模型行 = 该模型多通路自动互备；点击某条供应商「首选」= 指定该通路优先、同模型其它通路兜底
 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const ui = { open: false, slot: 'chat', query: '', chatSnapshot: null, busy: false };

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
        else if (k === 'html') node.innerHTML = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k in node && typeof v !== 'object') { try { node[k] = v; } catch (_) { node.setAttribute(k, String(v)); } }
        else node.setAttribute(k, String(v));
      }
    }
    for (const c of children.flat(Infinity)) {
      if (c == null || c === false) continue;
      node.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    }
    return node;
  }

  function fmtTokens(n) {
    if (!n || typeof n !== 'number') return '';
    if (n >= 1000000) return (n / 1000000).toFixed(n % 1000000 === 0 ? 0 : 1) + 'M';
    if (n >= 1000) return Math.round(n / 1024) + 'K';
    return String(n);
  }

  function shortProto(p) {
    if (p === 'anthropic-messages') return 'Messages';
    if (p === 'openai-responses') return 'Responses';
    return '对话';
  }

  function brandSvgHtml(providerId, baseUrl, size) {
    return window.dajuBrandIcon ? window.dajuBrandIcon(providerId, { baseUrl, size: size || 16 }) : '';
  }

  function render(chatState) {
    if (chatState) ui.chatSnapshot = chatState;
    const bar = $('cmpModelBar');
    if (!bar || !ui.chatSnapshot) return;
    const cs = ui.chatSnapshot;
    const opts = cs.model_options || { models: [], policies: {}, resolved: {} };
    const pol = (opts.policies && opts.policies[ui.slot]) || {};
    const effSlot = ui.slot === 'planning' && pol.follow_chat !== false ? (opts.policies?.chat || {}) : pol;
    const res = (opts.resolved && opts.resolved[ui.slot]) || (opts.resolved?.chat) || null;

    const labelName = (ui.slot === 'chat' && cs.model_label) || (res ? res.name : '') || cs.model || '未选择模型';
    const providerId = res?.provider_id || cs.model_provider_id || '';
    const firstOffer = (() => {
      const cid = effSlot.canonical_model_id || '';
      const grp = (opts.models || []).find((m) => m.canonical_id === cid) || (opts.models || [])[0];
      return grp ? (grp.offerings.find((o) => o.provider_id === providerId) || grp.offerings[0]) : null;
    })();

    bar.replaceChildren();
    const iconNode = el('span', {
      class: 'cmp-trigger-ico',
      html: firstOffer ? brandSvgHtml(firstOffer.provider_id, firstOffer.base_url, 15) : brandSvgHtml(providerId, '', 15),
    });
    const btn = el(
      'button',
      {
        type: 'button', class: `cmp-trigger${ui.open ? ' is-open' : ''}`,
        title: res ? `当前走 ${res.provider_name}（${res.model_id}）` : '切换对话模型',
        onclick: (e) => { e.preventDefault(); e.stopPropagation(); togglePopover(); },
      },
      iconNode,
      el('span', { class: 'cmp-current-label', text: labelName }),
      res && res.offering_count > 1 ? el('span', { class: 'cmp-route-count', text: `${res.offering_count} 路互备` }) : null,
      el('span', { class: 'cmp-caret', html: window.dajuUiIcon ? window.dajuUiIcon.chevronDown(13) : '▾' }),
    );
    bar.appendChild(btn);

    if (ui.open) bar.appendChild(buildPopover(opts, pol, res));
  }

  async function togglePopover() {
    ui.open = !ui.open;
    render();
    if (ui.open) {
      try {
        const bridge = window.dajuAiHostBridge;
        const res = await bridge.fetchJson('/api/ai/config', { timeout: 8000 });
        if (!ui.open) return;
        const d = res.data || {};
        const picker = d.picker || { models: [], policies: {}, resolved: {} };
        const rchat = picker.resolved?.chat || {};
        ui.chatSnapshot = Object.assign({}, ui.chatSnapshot || {}, {
          model_options: picker,
          model_label: rchat.name || ui.chatSnapshot?.model_label,
          model_provider_name: rchat.provider_name || ui.chatSnapshot?.model_provider_name,
          model: rchat.model_id || ui.chatSnapshot?.model,
        });
        render();
      } catch (_) { /* keep snapshot */ }
    }
  }

  function buildPopover(opts, pol, res) {
    const pop = el('div', { class: 'cmp-popover', onclick: (e) => e.stopPropagation() });
    pop.appendChild(el('div', { class: 'cmp-pop-head' },
      el('span', { class: 'cmp-pop-title', text: '选择对话模型' }),
      el('button', {
        type: 'button', class: 'cmp-pop-link',
        onclick: () => { ui.open = false; render(); window.dajuAiModels?.open(); },
      }, '模型设置…'),
    ));

    const tabs = el('div', { class: 'cmp-slot-tabs' },
      el('button', { type: 'button', class: `cmp-slot-tab${ui.slot === 'chat' ? ' is-on' : ''}`, onclick: () => { ui.slot = 'chat'; render(); } }, '日常对话'),
      el('button', { type: 'button', class: `cmp-slot-tab${ui.slot === 'planning' ? ' is-on' : ''}`, onclick: () => { ui.slot = 'planning'; render(); } }, '复杂执行/规划'),
    );
    pop.appendChild(tabs);

    if (ui.slot === 'planning') {
      const follow = el('input', { type: 'checkbox', checked: pol.follow_chat !== false });
      follow.addEventListener('change', () => { bindPolicy({ slot: 'planning', follow_chat: follow.checked }); });
      pop.appendChild(el('label', { class: 'cmp-follow-row' }, follow, '跟随日常对话模型（默认）'));
    }

    const qIn = el('input', { class: 'cmp-search', type: 'search', placeholder: '搜索模型或供应商…', value: ui.query });
    qIn.addEventListener('input', () => { ui.query = qIn.value; renderModelList(); });
    pop.appendChild(qIn);

    const listWrap = el('div', { class: 'cmp-list' });
    pop.appendChild(listWrap);

    function renderModelList() {
      listWrap.replaceChildren();
      const q = ui.query.trim().toLowerCase();
      const models = (opts.models || []).filter((m) => {
        if (!q) return true;
        return m.name.toLowerCase().includes(q) || m.offerings.some((o) => o.provider_name.toLowerCase().includes(q) || o.model_id.toLowerCase().includes(q));
      });
      if (!models.length) {
        listWrap.appendChild(el('p', { class: 'cmp-empty', text: '还没有可用通路。去「模型设置」为供应商填入 API Key 并启用至少一个文本模型。' }));
        return;
      }
      const targetSlot = ui.slot;
      const curPol = (opts.policies && opts.policies[targetSlot]) || {};
      const effSlot = targetSlot === 'planning' && curPol.follow_chat !== false ? (opts.policies?.chat || {}) : curPol;
      const activeCid = effSlot.canonical_model_id || '';
      const activePref0 = (effSlot.preferred_offering_ids || [])[0] || '';

      for (const m of models) {
        const box = el('div', { class: 'cmp-model-group' });
        const isGroupCurrent = activeCid === m.canonical_id;
        const headBtn = el('button', {
          type: 'button', class: 'cmp-model-pick', title: '按优先级选择该模型可用通路，故障自动切换',
          disabled: ui.busy,
          onclick: () => bindPolicy({
            slot: targetSlot, canonical_model_id: m.canonical_id,
            model: (m.offerings.find((o) => o.id === activePref0) || m.offerings[0]).model_id,
            follow_chat: false, preferred_offering_ids: m.offerings.map((o) => o.id),
          }),
        },
          el('span', { class: 'cmp-model-brand', html: window.dajuModelBrandIcon ? window.dajuModelBrandIcon(m.offerings[0].model_id, m.offerings[0].provider_id, { size: 16 }) : '' }),
          el('span', { class: 'cmp-model-name', text: m.name }),
          m.context_window ? el('span', { class: 'cmp-chip', text: fmtTokens(m.context_window) }) : null,
          m.reasoning ? el('span', { class: 'cmp-chip accent', text: '推理' }) : null,
          isGroupCurrent ? el('span', { class: 'cmp-chip green', text: '当前' }) : null,
        );
        box.appendChild(el('div', { class: `cmp-model-head${isGroupCurrent ? ' is-current' : ''}` }, headBtn));

        for (const o of m.offerings) {
          const isFirstPref = activePref0 === o.id || (!activePref0 && m.offerings[0] === o && isGroupCurrent);
          box.appendChild(el('div', { class: `cmp-offer-row${isFirstPref ? ' is-preferred' : ''}` },
            el('span', { class: 'cmp-offer-brand', html: brandSvgHtml(o.provider_id, o.base_url, 15) }),
            el('span', { class: 'cmp-offer-prov', text: o.provider_name }),
            el('span', { class: 'cmp-offer-proto', text: shortProto(o.protocol) }),
            el('button', {
              type: 'button', class: 'cmp-offer-use', disabled: ui.busy,
              title: o.key_available ? '优先走这家；若失败会自动切到同模型的其它通路' : '该供应商尚未配置 API Key',
              onclick: () => bindPolicy({
                slot: targetSlot, follow_chat: false,
                canonical_model_id: m.canonical_id, model: o.model_id,
                preferred_offering_ids: [o.id, ...m.offerings.filter((x) => x.id !== o.id && x.key_available).map((x) => x.id)],
              }),
            }, isFirstPref ? '✓ 首选' : '首选'),
          ));
        }
        listWrap.appendChild(box);
      }
    }
    renderModelList();
    return pop;
  }

  async function bindPolicy(payload) {
    if (ui.busy) return;
    ui.busy = true;
    try {
      const bridge = window.dajuAiHostBridge;
      await bridge.fetchJson('/api/ai/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ slot_policy: payload }), timeout: 10000,
      });
      await bridge.refreshState({ force: true });
      bridge.toast('对话模型已切换');
      ui.open = false;
      render(bridge.getState().chat);
    } catch (err) {
      window.dajuAiHostBridge?.toast('切换模型失败：' + err.message, true);
    } finally {
      ui.busy = false;
    }
  }

  document.addEventListener('click', (e) => {
    if (!ui.open) return;
    const bar = $('cmpModelBar');
    if (bar && !bar.contains(e.target)) { ui.open = false; render(); }
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && ui.open) { ui.open = false; render(); e.stopPropagation(); }
  }, true);

  window.dajuComposerModelPicker = { render };
})();
