/* 大橘进销存 — 01 客户、包装与价格体系模块入口
 * 宿主动态 import 本模块并调用 register(host)。
 * 注册 partners / units / prices 三个原生视图；样式以模块级 <link> 独立加载并限定在 .trd 作用域。
 */
import { createPartnersView } from './partners.js';
import { createUnitsView } from './units.js';
import { createPricesView } from './prices.js';
import { forceCloseAllModals } from './common.js';

const STYLE_HREF = new URL('./trade.css', import.meta.url).href;

function ensureStylesheet(doc = document) {
  const existing = doc.querySelector('link[data-daju-trade-style="1"]');
  if (existing) return existing;
  const link = doc.createElement('link');
  link.rel = 'stylesheet';
  link.href = STYLE_HREF;
  link.setAttribute('data-daju-trade-style', '1');
  (doc.head || doc.documentElement).appendChild(link);
  return link;
}

const NAMES = { partners: '往来单位', units: '包装单位', prices: '价格体系' };

let registered = false;

export function register(host) {
  if (!host || typeof host.addView !== 'function') {
    throw new Error('trade.register 需要有效的 host（缺少 addView）');
  }
  if (registered) return;
  registered = true;

  ensureStylesheet(document);

  const dirtyFlags = { partners: false, units: false, prices: false };
  const setDirty = (id) => (dirty) => { dirtyFlags[id] = Boolean(dirty); };
  // 弹窗挂在 body 上的 .trd 容器里，宿主切换页面时只隐藏视图、不会关闭它们：
  // 用户确认离开后，这里负责把未保存的弹窗全部关掉。
  // 切换菜单时视图只是被隐藏，编辑弹窗原样保留在内存里，不做原生 confirm 拦截。
  const canLeave = (id) => () => true;

  host.addView({
    id: 'partners',
    title: '往来单位',
    icon: 'inbox',
    canLeave: canLeave('partners'),
    mount: (root, params) => {
      ensureStylesheet(root.ownerDocument || document);
      const view = createPartnersView(host, { onDirtyChange: setDirty('partners') });
      const cleanup = view.mount(root, params);
      if (params && params.openNew) view.openNew(params.kind || 'customer');
      return () => {
        dirtyFlags.partners = false;
        if (typeof cleanup === 'function') cleanup();
      };
    },
  });

  host.addView({
    id: 'units',
    title: '包装单位',
    icon: 'box',
    canLeave: canLeave('units'),
    mount: (root, params) => {
      ensureStylesheet(root.ownerDocument || document);
      const view = createUnitsView(host, { onDirtyChange: setDirty('units') });
      const cleanup = view.mount(root, params);
      return () => {
        dirtyFlags.units = false;
        if (typeof cleanup === 'function') cleanup();
      };
    },
  });

  host.addView({
    id: 'prices',
    title: '价格体系',
    icon: 'cart',
    canLeave: canLeave('prices'),
    mount: (root, params) => {
      ensureStylesheet(root.ownerDocument || document);
      const view = createPricesView(host, { onDirtyChange: setDirty('prices') });
      const cleanup = view.mount(root, params);
      if (params && params.openNew) view.openNew(params.kind || (params.tab && params.tab !== 'quote' ? params.tab : 'standard'));
      return () => {
        dirtyFlags.prices = false;
        if (typeof cleanup === 'function') cleanup();
      };
    },
  });
}

if (typeof window !== 'undefined') {
  window.DajuTrade = { register };
}
export default { register };
