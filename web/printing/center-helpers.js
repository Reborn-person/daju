/* 打印中心共享辅助函数：样张构造、纸张分组、隔离打印触发与工具方法 */

export function buildSamplePayload(kind, variant = 'multi') {
  return window.DajuPrintEngine.makeSamplePayload(kind || 'sale', variant || 'multi');
}

export function paperGroupInfo(templateOrItem) {
  const tpl = templateOrItem.template || templateOrItem;
  const p = tpl.paper || {};
  const key = window.DajuPrintEngine.paperGroupKey(tpl);
  return {
    key,
    width_mm: Number(p.width_mm) || 210,
    height_mm: Number(p.height_mm) || 297,
    paper_type: p.paper_type || (Number(p.width_mm) + '×' + Number(p.height_mm) + 'mm'),
    orientation: p.orientation || 'portrait',
  };
}

export function groupByPaper(items) {
  const groups = new Map();
  for (const it of items) {
    const info = paperGroupInfo(it);
    if (!groups.has(info.key)) groups.set(info.key, { key: info.key, info, items: [] });
    groups.get(info.key).items.push(it);
  }
  return Array.from(groups.values());
}

/**
 * Print layout result set in an isolated hidden iframe using @page size (width, height) mm.
 * Caller explicitly invokes this ONLY on button click — never on open/save/model calls.
 * Returns {ok, reason?} and does NOT claim paper came out.
 */
export function printLayoutsViaIframe(layouts, opts) {
  opts = opts || {};
  return new Promise((resolve) => {
    const firstPaper = layouts[0] ? layouts[0].paper : { width_mm: 210, height_mm: 297 };
    const html = window.DajuPrintEngine.buildPrintHtml(layouts, {
      template: opts.template,
      offsetXmm: opts.offsetXmm || 0,
      offsetYmm: opts.offsetYmm || 0,
      copy_label: opts.copy_label,
      background: opts.background,
      pageWidthMm: opts.pageWidthMm || firstPaper.width_mm,
      pageHeightMm: opts.pageHeightMm || firstPaper.height_mm,
      title: opts.title || '大橘进销存 · 单据打印',
      barcodeApi: window.DajuPrintBarcode,
    });
    // Remove old hidden print frames
    document.querySelectorAll('iframe[data-dpr-print-frame="1"]').forEach((f) => f.remove());
    const iframe = document.createElement('iframe');
    iframe.setAttribute('data-dpr-print-frame', '1');
    iframe.setAttribute('aria-hidden', 'true');
    iframe.style.cssText = 'position:fixed;left:-10000px;top:0;width:' + firstPaper.width_mm + 'mm;height:' + firstPaper.height_mm + 'mm;border:0;opacity:0;pointer-events:none;';
    document.body.appendChild(iframe);
    const doc = iframe.contentDocument || iframe.contentWindow.document;
    doc.open();
    doc.write(html);
    doc.close();

    let settled = false;
    const finish = (info) => {
      if (settled) return;
      settled = true;
      resolve(info);
    };
    const trigger = () => {
      setTimeout(() => {
        try {
          iframe.contentWindow.focus();
          iframe.contentWindow.print();
          // afterprint or timeout: clean up later; NEVER report "printed to paper", only "dialog opened/closed"
          iframe.contentWindow.addEventListener('afterprint', () => {
            setTimeout(() => iframe.remove(), 800);
          }, { once: true });
          setTimeout(() => { finish({ ok: true, dialogTriggered: true }); }, 500);
          setTimeout(() => { if (iframe.parentNode) iframe.remove(); }, 60000);
        } catch (err) {
          finish({ ok: false, reason: '浏览器内置打印接口不可用：' + (err.message || err) });
        }
      }, 60);
    };

    window.DajuPrintEngine.waitAssetsReady(doc).then(() => {
      // Allow layout settle
      setTimeout(trigger, 80);
    });
  });
}

export function openPreviewInSystemBrowser(layouts, opts) {
  opts = opts || {};
  const firstPaper = layouts[0] ? layouts[0].paper : { width_mm: 210, height_mm: 297 };
  const html = window.DajuPrintEngine.buildPrintHtml(layouts, {
    template: opts.template,
    offsetXmm: opts.offsetXmm || 0,
    offsetYmm: opts.offsetYmm || 0,
    copy_label: opts.copy_label,
    pageWidthMm: opts.pageWidthMm || firstPaper.width_mm,
    pageHeightMm: opts.pageHeightMm || firstPaper.height_mm,
    title: opts.title || '大橘进销存 · 单据预览',
    barcodeApi: window.DajuPrintBarcode,
  });
  const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const win = window.open(url, '_blank', 'noopener');
  setTimeout(() => URL.revokeObjectURL(url), 120000);
  return !!win;
}

export function downloadJson(filename, obj) {
  const text = JSON.stringify(obj, null, 2);
  const blob = new Blob([text], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

export function fmtKind(kind) {
  const map = { sale: '销售出库', purchase: '采购入库', sale_return: '销售退货', purchase_return: '采购退货', transfer: '库存调拨', stocktake: '库存盘点' };
  return map[kind] || kind || '全部';
}

export function fmtCents(cents) {
  if (typeof cents !== 'number') return '—';
  return '¥' + (cents / 100).toFixed(2);
}
