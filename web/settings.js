/* 设置页：按分区渲染。「AI 模型」「助手权限」委托给 ai-models.js；「MCP 接入」「账本与关于」在这里实现。 */
(function () {
  'use strict';

  const host = () => window.dajuAiHostBridge;

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = String(v);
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

  function icon(name, cls) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'icon ' + (cls || 'icon-16'));
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS(ns, 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      host().toast('已复制到剪贴板');
    } catch (_) {
      host().toast('复制失败，请手动选中复制', true);
    }
  }

  function card(title, desc, ...body) {
    const box = el('section', { class: 'panel settings-card' });
    if (title) box.appendChild(el('h3', { text: title }));
    if (desc) box.appendChild(el('p', { text: desc }));
    body.forEach((node) => box.appendChild(node));
    return box;
  }

  // ---------------- MCP 接入 ----------------
  const MCP_CONFIG = [
    '{',
    '  "mcpServers": {',
    '    "daju-inventory": {',
    '      "command": "py",',
    '      "args": ["-3", "-X", "utf8", "<项目目录>\\\\mcp_entry.py",',
    '               "--db", "<项目目录>\\\\data\\\\inventory.sqlite3",',
    '               "--mode", "read"],',
    '      "env": {}',
    '    }',
    '  }',
    '}',
  ].join('\n');

  function renderMcp(body) {
    const code = el('pre', { class: 'code-block', id: 'mcpConfigCode', text: MCP_CONFIG });
    code.appendChild(el('button', {
      type: 'button', class: 'btn btn-sm copy-btn', style: 'background:#4A4540;color:#fff;border-color:#4A4540',
      onclick: () => copyText(MCP_CONFIG),
    }, icon('copy', 'icon-14'), el('span', { text: '复制' })));

    const modes = [
      ['read', '只读（默认）', '只能查账：商品、库存、单据、流水。'],
      ['preview', '预演', '每一张写单都真实校验，但只做单笔预演，不落库、不相互累积。'],
      ['write', '可写', '可以真实开单、改库存。连续工具步骤不会逐步确认，只连接可信客户端。'],
    ];
    const modeTable = el('table', { class: 'data-table' },
      el('thead', null, el('tr', null, el('th', { text: '模式' }), el('th', { text: '说明' }))),
      el('tbody', null, modes.map(([code2, name, desc]) => el('tr', null,
        el('td', null, el('span', { class: 'tag tag-neutral', text: code2 }), ' ', el('strong', { text: name })),
        el('td', { class: 'wrap-cell', text: desc })))));

    const tools = [
      ['基础', 'list_products、get_stock、create_product、purchase、sale、list_documents、get_document、list_movements'],
      ['仓库', 'list_warehouses、save_warehouse、get_warehouse_map、get_location_stock、list_warehouse_movements、transfer_stock、stocktake、return_goods'],
      ['品牌', 'list_brands（只读；资料导入与品牌管理写入不开放给模型）'],
    ];
    const toolList = el('dl', { class: 'about-list' }, tools.map(([group, names]) => el('div', null,
      el('dt', { text: group }),
      el('dd', { class: 'mono', style: 'white-space:normal;overflow-wrap:anywhere', text: names }))));

    const envs = [['DAJU_MODEL', '模型名称，如 qwen-plus / deepseek-chat'], ['DAJU_BASE_URL', 'OpenAI 兼容接口地址'],
      ['DAJU_API_KEY', '服务端模型密钥'], ['DAJU_AI_MODE', 'read / preview / write']];
    const envList = el('dl', { class: 'about-list' }, envs.map(([k, v]) => el('div', null, el('dt', { text: k }), el('dd', { text: v }))));

    body.replaceChildren(
      el('div', { class: 'banner' }, icon('info', 'icon-16'), el('span', { text: '支持 MCP 的客户端（如 Claude Desktop、Cursor）可以通过本接口直接查询或操作同一账本。MCP 直接读写账本文件，不依赖网页服务是否启动。' })),
      card('客户端配置', '把下面这一段合并进客户端的 MCP 配置。项目目录下的 mcp-config.example.json 已按本机路径填好，换电脑后按实际路径调整；客户端重新连接后生效。', code),
      card('权限模式', '把配置最后的 "read" 改成 "preview" 或 "write" 即可切换。', modeTable),
      card('可用工具', null, toolList),
      card('说明', null,
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: '与网页同步' }),
          el('p', { text: '窗口重新激活或点击「刷新」时，网页会自动同步 MCP 产生的最新变动，且不会清空正在填写的表单。' }))),
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: '共享账本' }),
          el('p', { text: '避免同时启动配置了不同账本路径的客户端；不要让新旧版本同时操作同一文件。' }))),
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: 'AI 环境变量兜底' }),
          el('p', { text: '网页「AI 模型」里保存的配置优先级更高；环境变量只在网页未保存配置时生效。' })), envList)));
  }

  // ---------------- 当前账号（制单人取登录账号的姓名；改密码 / 退出在顶栏账号菜单里也有） ----------------
  function accountCard() {
    const s = host().getState();
    const u = s.user || {};
    const box = card('当前账号', '开单的制单人与过账记录自动取当前登录账号的姓名；换人请退出登录后再用另一个账号登录。');
    const rows = [
      ['姓名', (u.display_name || '—') + '（' + (u.username || '—') + '）'],
      ['角色', u.role_label || (u.role === 'admin' ? '管理员' : '普通成员')],
      ['最近登录', u.last_login_at ? String(u.last_login_at).replace('T', ' ').replace('Z', ' UTC') : '—'],
    ];
    box.appendChild(el('dl', { class: 'about-list' }, rows.map(([k, v]) => el('div', null, el('dt', { text: k }), el('dd', { text: v })))));
    box.appendChild(el('div', { class: 'setting-row setting-row-inline' },
      el('button', { type: 'button', class: 'btn btn-secondary', text: '修改密码', onclick: () => { if (window.DajuAuth) window.DajuAuth.openChangePassword(); } }),
      el('button', { type: 'button', class: 'btn btn-ghost', text: '退出登录', onclick: () => { if (window.DajuAuth) window.DajuAuth.logout(); } })));
    return box;
  }

  // ---------------- 账本与关于 ----------------
  function renderAbout(body) {
    const s = host().getState();
    const ledger = s.demo ? '演示账本' : s.catalogReview ? '资料复核副本' : '本地账本';
    const ledgerHint = s.demo
      ? '演示账本与正式账本分开，手工与 AI 修改不会动到正式账本。不要向真实账本写入演示数据。'
      : s.catalogReview ? '资料复核副本是独立账本，不会自动向正式账本同步修改。'
        : '正式账本。大规模记账前请先备份。';
    const sync = !s.loaded ? '正在连接…' : s.connected
      ? '已连接' + (s.lastSyncedAt ? ' · 最近同步 ' + fmtTime(s.lastSyncedAt) : '')
      : '未连接服务';
    const chat = s.chat || {};
    const aiText = chat.configured
      ? (chat.model_label || chat.model || '已配置模型') + ' · ' + (chat.mode === 'write' ? '记账模式' : chat.mode === 'preview' ? '预演模式' : '只读模式')
      : '未配置模型（手动开单不受影响）';

    const rows = [
      ['账本', ledger + ' · ' + ledgerHint],
      ['连接状态', sync],
      ['数据规模', (s.products || []).length + ' 种商品 · ' + (s.documents || []).length + ' 张单据 · ' + (s.movements || []).length + ' 条流水'],
      ['AI 助手', aiText],
      ['版本', '本机单机版：有登录账号（管理员 / 普通成员）；没有细分业务权限、财务付款、税费计算或远程同步。'],
    ];
    const list = el('dl', { class: 'about-list' }, rows.map(([k, v]) => el('div', null, el('dt', { text: k }), el('dd', { text: v }))));

    body.replaceChildren(
      list,
      accountCard(),
      card('数据安全', null,
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: '只在本机使用' }),
          el('p', { text: '服务只绑定 127.0.0.1，网页与接口都需要登录（首次打开创建管理员）。不要改成监听局域网，也不要部署到公网。' }))),
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: '备份' }),
          el('p', { text: '账本是 data 目录下的一个 SQLite 文件。备份或升级前先关闭服务和 MCP 客户端，再复制文件；具体命令见项目目录的 README。' }))),
        el('div', { class: 'setting-row' }, el('div', null, el('h4', { text: '使用外部模型' }),
          el('p', { text: 'AI 助手会把对话内容发送给你配置的模型服务商；未配置时所有功能仍可手工使用。' })))));
  }

  function fmtTime(d) {
    const pad = (n) => String(n).padStart(2, '0');
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }

  function render(section, body) {
    if (!body) return;
    if (section === 'ai' && window.dajuAiModels) return window.dajuAiModels.mountAi(body);
    if (section === 'perm' && window.dajuAiModels) return window.dajuAiModels.mountPerm(body);
    if (section === 'mcp') return renderMcp(body);
    return renderAbout(body);
  }

  window.dajuSettings = { render };
})();
