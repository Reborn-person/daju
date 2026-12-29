/* 统一分页测量与渲染引擎（设计预览 / 正式预览 / 系统打印 / 另存 PDF 共用）
 * 坐标单位 mm（相对各 band 左上角），字号 pt，缩放只作用屏幕显示不修改纸面尺寸。
 * 所有业务文本一律通过 textContent 写入 DOM，绝不使用 innerHTML 拼接数据。
 */
(function (global) {
  'use strict';

  const MM_TO_PX = 96 / 25.4;
  const EPS = 0.06; // mm tolerance for subpixel rounding

  const KIND_LABELS = {
    sale: '销售出库单', purchase: '采购入库单',
    sale_return: '销售退货入库单', purchase_return: '采购退货出库单',
    transfer: '调拨单', stocktake: '盘点单',
  };

  const CN_DIGITS = '零壹贰叁肆伍陆柒捌玖';
  const CN_SMALL = ['', '拾', '佰', '仟'];
  const CN_SEC = ['', '万', '亿', '万亿'];

  function rmbUpper(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    let neg = cents < 0;
    cents = Math.abs(Math.round(cents));
    if (cents === 0) return '零元整';
    const integerPart = Math.floor(cents / 100);
    const jiao = Math.floor(cents / 10) % 10;
    const fen = cents % 10;
    const secToCn = (sec) => {
      let s = '', zero = false;
      for (let pos = 3; pos >= 0; pos--) {
        const d = Math.floor(sec / Math.pow(10, pos)) % 10;
        if (d === 0) { if (s) zero = true; }
        else { if (zero) { s += '零'; zero = false; } s += CN_DIGITS[d] + CN_SMALL[pos]; }
      }
      return s;
    };
    const sections = [];
    let v = integerPart;
    while (v > 0) { sections.push(v % 10000); v = Math.floor(v / 10000); }
    let intCn = '', prevIdx = null;
    for (let i = sections.length - 1; i >= 0; i--) {
      const sec = sections[i];
      if (sec === 0) continue;
      if (prevIdx !== null && (i !== prevIdx - 1 || sec < 1000) && !intCn.endsWith('零')) intCn += '零';
      intCn += secToCn(sec) + (i < CN_SEC.length ? CN_SEC[i] : '');
      prevIdx = i;
    }
    let out = intCn ? intCn + '元' : '';
    if (jiao === 0 && fen === 0) out += '整';
    else {
      if (jiao) out += CN_DIGITS[jiao] + '角';
      else if (integerPart > 0 && fen > 0) out += '零';
      if (fen) out += CN_DIGITS[fen] + '分';
    }
    return (neg ? '负' : '') + out;
  }

  function plainNum(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    const neg = cents < 0 ? '-' : '';
    const abs = Math.abs(Math.round(cents));
    const yuan = Math.floor(abs / 100);
    const rem = abs % 100;
    return rem === 0 ? (neg + yuan) : (neg + yuan + '.' + String(rem).padStart(2, '0'));
  }

  function fmtMoneyNoComma(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    const neg = cents < 0 ? '-' : '';
    const abs = Math.abs(Math.round(cents));
    return neg + Math.floor(abs / 100) + '.' + String(abs % 100).padStart(2, '0');
  }

  function fmtMoney(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    const neg = cents < 0 ? '-' : '';
    const abs = Math.abs(Math.round(cents));
    const yuan = Math.floor(abs / 100);
    const rem = String(abs % 100).padStart(2, '0');
    return neg + yuan.toLocaleString('zh-CN') + '.' + rem;
  }

  // 单价去掉多余的小数尾零：18.85 → 18.85，18.80 → 18.8，18.00 → 18
  function trimTrailingZeros(text) {
    if (typeof text !== 'string' || text.indexOf('.') < 0) return text;
    return text.replace(/0+$/, '').replace(/\.$/, '');
  }

  function fmtUnitPrice(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    return trimTrailingZeros(fmtMoney(cents));
  }

  function plainUnitPrice(cents) {
    if (typeof cents !== 'number' || !isFinite(cents)) return '';
    const neg = cents < 0 ? '-' : '';
    const abs = Math.abs(Math.round(cents));
    const yuan = Math.floor(abs / 100);
    const rem = String(abs % 100).padStart(2, '0').replace(/0+$/, '');
    return rem ? (neg + yuan + '.' + rem) : (neg + yuan);
  }

  function isEmptyVal(v) {
    return v === null || v === undefined || v === '';
  }

  function localNowStr() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function getLineBind(line, bind) {
    const key = bind.slice(5);
    if (key === 'counted_input') {
      if (line.counted_input !== undefined) return line.counted_input;
      return line.counted_quantity === null || line.counted_quantity === undefined ? '' : line.counted_quantity;
    }
    return line[key];
  }

  function resolveRawValue(data, bind, ctx, el) {
    if (!bind) return '';
    ctx = ctx || {};
    if (bind === 'page_no') return ctx.page_no;
    if (bind === 'page_count') return ctx.page_count;
    if (bind === 'page_label') return (el && el.format === 'cn') ? ('第' + ctx.page_no + '页 / 共' + ctx.page_count + '页') : ('第 ' + ctx.page_no + ' / ' + ctx.page_count + ' 页');
    if (bind === 'copy_label') return ctx.copy_label !== undefined && ctx.copy_label !== '' ? ctx.copy_label : (data.copy_label || '');
    if (bind === 'printed_at') return ctx.printed_at || localNowStr();
    if (bind === 'total_upper') return data.total_upper || rmbUpper(data.total_cents);
    if (bind === 'qty_total') return data.qty_total !== undefined && data.qty_total !== null ? data.qty_total : (data.lines || []).reduce((a, l) => a + (Number(l.quantity) || 0), 0);
    if (bind === 'debt') return data.debt !== undefined && data.debt !== null ? data.debt : 0;
    if (bind === 'partner_phone' || bind === 'partner_address' || bind === 'partner_contact') {
      if (!el || el.allow_sensitive !== true) return '';
      const key = bind.slice(8);
      return (data.partner_snapshot && data.partner_snapshot[key]) || '';
    }
    if (Object.prototype.hasOwnProperty.call(data, bind)) return data[bind];
    return '';
  }

  function formatValue(raw, bind, el, col) {
    el = el || {};
    if (isEmptyVal(raw)) return '';
    if (el.format && (bind === 'created_at' || bind === 'printed_at')) {
      // Apply YYYY-MM-DD / HH:mm style formatting on local date string
      const m = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/);
      if (m) {
        return String(el.format).replace('YYYY', m[1]).replace('MM', m[2]).replace('DD', m[3]).replace('HH', m[4] || '00').replace('mm', m[5] || '00');
      }
    }
    if (el.format === 'qty-2' && typeof raw === 'number') return raw.toFixed(2);
    if (bind.endsWith('unit_price_cents')) return fmtUnitPrice(Number(raw));
    if (bind.endsWith('total_cents') || bind === 'debt') return fmtMoney(Number(raw));
    if (typeof raw === 'number' && (bind === 'delta') && col !== false) return (raw > 0 ? '+' : '') + String(raw);
    return String(raw);
  }

  function boundText(data, el, ctx, line) {
    let raw;
    if (el.type === 'text') raw = el.text || '';
    else if (line && el.bind && el.bind.indexOf('line.') === 0) raw = getLineBind(line, el.bind);
    else if (el.bind && el.bind.indexOf('line.') === 0 && ctx && ctx.firstLine) raw = getLineBind(ctx.firstLine, el.bind);
    else raw = resolveRawValue(data, el.bind, ctx, el);

    let text = formatValue(raw, el.bind || '', el, true);
    if (isEmptyVal(text)) {
      if (el.empty_text) return (el.prefix || '') + el.empty_text + (el.suffix || '');
      if (el.prefix_on_empty && el.prefix) return el.prefix + (el.suffix || '');
      return '';
    }
    return (el.prefix || '') + text + (el.suffix || '');
  }

  // ---------------- Local sample payloads (never written to DB) ----------------
  function makeSamplePayload(kind, variant) {
    kind = kind || 'sale';
    variant = variant || 'multi';
    const counts = { one: 1, multi: 6, page: 18, over: 19, '51': 51, long: 3, exact: 16 };
    const n = counts[variant] || 6;
    const longName = '超长商品名称压力测试：大橘优选非转基因物理压榨一级花生油家庭礼盒装（附防震内衬与定制手提袋）500mL×24 瓶整箱规格超长名称样张';
    const lines = [];
    for (let i = 1; i <= n; i++) {
      const isBox = i % 3 === 0;
      const qty = (variant === '51' ? 1 : i * 2);
      const price = 240;
      lines.push({
        line_no: i,
        sku: 'W5' + String(i).padStart(2, '0'),
        name: (variant === 'long' || i % 4 === 2) ? longName + '（第' + i + '行）' : '瓶装饮用水 500mL 饮用天然水（样张品名 ' + i + '）',
        unit: isBox ? '箱' : '瓶', quantity: qty, unit_factor: isBox ? 24 : 1,
        base_quantity: qty * (isBox ? 24 : 1), base_unit: '瓶',
        unit_price_cents: variant === '51' ? 240 : price,
        total_cents: qty * (variant === '51' ? 240 : price),
        location_code: 'A-' + String(i).padStart(2, '0'),
        from_warehouse_name: '华东主仓', from_location_code: 'A-01',
        to_warehouse_name: '青禾门店仓', to_location_code: 'B-01',
        book_quantity: 120 - i, counted_quantity: variant === 'workpaper' ? null : (100 - i),
        counted_input: variant === 'workpaper' ? '' : (100 - i),
        delta: variant === 'workpaper' ? null : (-20),
        reason: variant === 'workpaper' ? '' : '库存抽检盘盈盘亏差异说明',
        ref_document_id: 'SAL-20261220-001', ref_line_no: i,
        warehouse_name: '华东主仓', warehouse_id: 'WH-A',
        barcode: '6901234567892',
      });
    }
    const total = lines.reduce((s, l) => s + (l.total_cents || 0), 0);
    const data = {
      id: 'SAMPLE-' + kind.toUpperCase() + '-' + variant.toUpperCase(),
      kind, kind_label: KIND_LABELS[kind] || '单据',
      created_at: '2026-12-25 10:30',
      partner_id: kind === 'sale' || kind === 'sale_return' ? 'C001' : 'S001',
      partner: (kind === 'sale' || kind === 'sale_return') ? '青禾便利店（本地样张）' : 'S001 供应有限公司（本地样张）',
      warehouse_name: '华东主仓', warehouse_id: 'WH-A', location_code: 'A-01',
      note: '本地样张数据，不入账、不生成库存流水',
      total_cents: ['transfer', 'stocktake'].includes(kind) ? null : total,
      total_upper: ['transfer', 'stocktake'].includes(kind) ? '' : rmbUpper(total),
      ref_document_id: 'SAL-20261220-001',
      direction_label: KIND_LABELS[kind] || '',
      from_warehouse_id: 'WH-A', from_location_id: 'A-01', from_warehouse_name: '华东主仓', from_location_code: 'A-01',
      to_warehouse_id: 'WH-B', to_location_id: 'B-01', to_warehouse_name: '青禾门店仓', to_location_code: 'B-01',
      qty_summary: '按单位分组数量合计样例',
      qty_total: 12,
      base_qty_summary: '基础单位汇总样例',
      lines,
      partner_snapshot: { code: 'C001', contact: '张店长（样张）', phone: '13800000000', address: '样张路 100 号' },
      _sample: true,
    };
    const uMap = new Map(), bMap = new Map();
    for (const l of lines) {
      uMap.set(l.unit, (uMap.get(l.unit) || 0) + l.quantity);
      bMap.set(l.base_unit, (bMap.get(l.base_unit) || 0) + l.base_quantity);
    }
    data.qty_summary = Array.from(uMap.entries()).map(([u, q]) => q + u).join(' / ');
    data.base_qty_summary = Array.from(bMap.entries()).map(([u, q]) => q + u).join(' / ');
    return data;
  }

  // ---------------- Measurement & Layout ----------------

  function waitAssetsReady(root) {
    const jobs = [];
    if (typeof document !== 'undefined' && document.fonts && document.fonts.ready) jobs.push(document.fonts.ready);
    if (root && root.querySelectorAll) {
      root.querySelectorAll('img').forEach((img) => {
        if (!img.complete) {
          jobs.push(new Promise((resolve) => { img.onload = resolve; img.onerror = resolve; }));
        }
      });
    }
    return Promise.all(jobs).catch(() => {});
  }

  function paperMargins(paper) {
    const m = paper.margin_mm || [10, 10, 10, 10];
    return [Number(m[0]) || 0, Number(m[1]) || 0, Number(m[2]) || 0, Number(m[3]) || 0];
  }

  function effectiveBandSizes(template) {
    const p = template.paper;
    const els = template.elements || [];
    let hm = Number(p.header_mm) || 0;
    let fm = Number(p.footer_mm) || 0;
    for (const e of els) {
      if (e.band === 'header') hm = Math.max(hm, (Number(e.y_mm) || 0) + (Number(e.height_mm) || 0));
      if (e.band === 'footer') fm = Math.max(fm, (Number(e.y_mm) || 0) + (Number(e.height_mm) || 0));
    }
    return { hm, fm };
  }

  function pageFilterMatch(el, pageNo, pageCount) {
    const p = el.pages || 'all';
    if (p === 'all') return true;
    if (p === 'first') return pageNo === 1;
    if (p === 'last') return pageNo === pageCount;
    if (p === 'not_first') return pageNo > 1;
    if (p === 'not_last') return pageNo < pageCount;
    return true;
  }

  function applyPaperStyles(el, paper, elOverride) {
    const fpt = (elOverride && elOverride.font_pt) || el.font_pt || paper.font_pt || 10;
    const family = paper.font_family || '"Microsoft YaHei", "PingFang SC", sans-serif';
    el.style.fontFamily = family;
    el.style.fontSize = fpt + 'pt';
    el.style.lineHeight = String(el.line_height || paper.line_height || 1.35);
    if (elOverride && elOverride.color) el.style.color = elOverride.color;
    if (elOverride && elOverride.align) el.style.textAlign = elOverride.align;
    if (elOverride && elOverride.font_weight) el.style.fontWeight = elOverride.font_weight;
    if (el && el.bold) el.style.fontWeight = 'bold';
    if (elOverride && elOverride.background) el.style.background = elOverride.background;
  }

  function styleTextEl(node, model, paper) {
    applyPaperStyles(node, paper, model);
    node.style.fontSize = (model.font_pt || paper.font_pt || 10) + 'pt';
    node.style.lineHeight = String(model.line_height || paper.line_height || 1.35);
    if (model.align) node.style.textAlign = model.align;
    if (model.font_weight) node.style.fontWeight = model.font_weight;
    if (model.bold) node.style.fontWeight = 'bold';
    if (model.color) node.style.color = model.color;
    if (model.background) node.style.background = model.background;
    node.style.padding = (model.padding_mm !== undefined ? model.padding_mm : 0.5) + 'mm';
    node.style.overflowWrap = 'anywhere';
    node.style.wordBreak = model.wrap === false ? 'normal' : 'break-word';
    node.style.whiteSpace = model.wrap === false ? 'nowrap' : 'pre-wrap';
    node.style.overflow = 'hidden';
    if (model.border_style && model.border_style !== 'none') {
      node.style.border = (model.border_width_mm || 0.25) + 'mm ' + model.border_style + ' ' + (model.border_color || '#333');
    }
  }

  function createTableNode(model, paper, opts) {
    opts = opts || {};
    const table = document.createElement('table');
    table.style.width = model.width_mm + 'mm';
    table.style.tableLayout = 'fixed';
    table.style.borderCollapse = 'collapse';
    table.style.margin = '0';
    table.style.padding = '0';
    table.className = 'dpr-table';

    const rawCols = model.columns || [];
    const isReceipt = !!model.receipt_mode;
    const cols = isReceipt ? [
      { bind: 'name', label: '商品', width_mm: round3(model.width_mm * 0.68), align: 'left' },
      { bind: 'total_cents', label: '金额', width_mm: round3(model.width_mm * 0.32), align: 'right' },
    ] : rawCols;
    const colgroup = document.createElement('colgroup');
    for (const c of cols) {
      const cg = document.createElement('col');
      cg.style.width = c.width_mm + 'mm';
      colgroup.appendChild(cg);
    }
    table.appendChild(colgroup);

    const bStyle = (model.border_style === 'none' ? 'none' : ((model.border_width_mm || 0.2) + 'mm ' + (model.border_style || 'solid') + ' ' + (model.border_color || '#333')));
    const cellBase = (td, isHead) => {
      applyPaperStyles(td, paper, model);
      td.style.fontSize = (model.font_pt || paper.font_pt || 10) + 'pt';
      td.style.padding = (model.summary_mode === 'sales_slip' || model.summary_mode === 'sales_slip_simple' || model.summary_mode === 'normal_slip') ? (isHead ? '0.4mm 0.3mm' : '0.8mm 0.3mm') : '0.8mm 1mm';
      td.style.border = bStyle;
      td.style.overflowWrap = 'anywhere';
      td.style.wordBreak = 'break-word';
      td.style.whiteSpace = isHead && (model.summary_mode === 'sales_slip') ? 'nowrap' : (model.wrap === false ? 'nowrap' : 'pre-wrap');
      td.style.verticalAlign = 'middle';
      td.style.textAlign = td.dataset.align || 'left';
      if (isHead && model.header_bg) td.style.background = model.header_bg;
      if (isHead) td.style.fontWeight = (model.summary_mode === 'sales_slip' || model.summary_mode === 'sales_slip_simple' || model.summary_mode === 'normal_slip') ? 'normal' : 'bold';
    };

    if (opts.showHeader !== false && model.show_header !== false) {
      const thead = document.createElement('thead');
      const tr = document.createElement('tr');
      cols.forEach((c) => {
        const th = document.createElement('th');
        th.dataset.align = c.align || defaultColAlign(c.bind);
        cellBase(th, true);
        th.style.textAlign = th.dataset.align;
        th.textContent = colLabel(c);
        tr.appendChild(th);
      });
      thead.appendChild(tr);
      table.appendChild(thead);
    }

    if (Array.isArray(opts.rows)) {
      const tbody = document.createElement('tbody');
      for (const r of opts.rows) {
        tbody.appendChild(buildTableRow(model, paper, r, cellBase, cols));
      }
      table.appendChild(tbody);
    }
    return table;
  }

  function defaultColAlign(bind) {
    if (['quantity', 'base_quantity', 'unit_price_cents', 'total_cents', 'book_quantity', 'counted_quantity', 'counted_input', 'delta'].includes(bind)) return 'right';
    if (['line_no', 'unit', 'base_unit'].includes(bind)) return 'center';
    return 'left';
  }

  function colLabel(c) {
    if (c.label !== undefined && c.label !== null && c.label !== '') return c.label;
    return BIND_LABELS[c.bind] || c.bind;
  }

  const BIND_LABELS = {
    line_no: '序号', sku: '编码', name: '商品名称', unit: '单位', quantity: '数量',
    unit_price_cents: '单价', total_cents: '金额', location_code: '库位', base_quantity: '基础数量',
    base_unit: '基础单位', from_location_code: '源库位', to_location_code: '目标库位',
    book_quantity: '账面', counted_quantity: '实盘', counted_input: '实盘', delta: '差异', reason: '原因',
    ref_document_id: '原单号', ref_line_no: '原行号', barcode: '条形码', spec: '规格型号',
  };

  function buildTableRow(model, paper, r, cellBase, cols) {
    const tr = document.createElement('tr');
    tr.style.height = (model.row_height_mm || 7) + 'mm';
    if (r._filler) {
      for (let i = 0; i < cols.length; i++) {
        const td = document.createElement('td');
        cellBase(td, false);
        td.textContent = '';
        tr.appendChild(td);
      }
      tr.dataset.filler = '1';
      return tr;
    }
    if (r._summary && (model.summary_mode === 'sales_slip' || model.summary_mode === 'sales_slip_simple' || model.summary_mode === 'normal_slip')) {
      const n = cols.length;
      const qtyIdx = cols.findIndex((c) => c.bind === 'quantity');
      const spanUpper = (qtyIdx > 1 ? qtyIdx : 2) - 1;
      const makeTd = (colSpan, text, align, extraCss) => {
        const td = document.createElement('td');
        cellBase(td, false);
        if (colSpan > 1) td.colSpan = colSpan;
        td.style.textAlign = align || 'center';
        if (extraCss) td.style.cssText += extraCss;
        td.textContent = text === undefined || text === null ? '' : text;
        tr.appendChild(td);
        return td;
      };
      const upper = rmbUpper(r._amount);
      const isSimple = model.summary_mode === 'sales_slip_simple';
      const isNormal = model.summary_mode === 'normal_slip';
      if (r._summary === 'page') {
        makeTd(1, '本页', 'center');
        makeTd(spanUpper, '大写金额：' + upper, 'left', 'padding-left:' + (isNormal ? '0.73mm' : (isSimple ? '1.8mm' : '1.2mm')) + ';');
        for (let ci = 1 + spanUpper; ci < n; ci++) {
          const b = cols[ci] ? cols[ci].bind : '';
          const isSimpleMode = model.summary_mode === 'sales_slip_simple';
          const txt = b === 'quantity' ? (Number(r._qty || 0).toFixed(2)) : (b === 'total_cents' ? ('¥' + (isSimpleMode ? fmtMoneyNoComma(r._amount) : fmtMoney(r._amount))) : '');
          makeTd(1, txt, 'center');
        }
      } else {
        makeTd(1, '合计', 'center');
        const tdAll = makeTd(n - 1, '', 'left', 'position:relative;padding:0;');
        const put = (leftMm, text) => {
          const sp = document.createElement('span');
          sp.style.cssText = 'position:absolute;top:50%;transform:translateY(-50%);left:' + leftMm + 'mm;white-space:nowrap;';
          sp.textContent = text;
          tdAll.appendChild(sp);
        };
        const putRight = (rightMm, text) => {
          const sp = document.createElement('span');
          sp.style.cssText = 'position:absolute;top:50%;transform:translateY(-50%);right:' + rightMm + 'mm;white-space:nowrap;';
          sp.textContent = text;
          tdAll.appendChild(sp);
        };
        const totalQtyTxt = String(r._totalQty !== undefined && r._totalQty !== null ? r._totalQty : '');
        put(isNormal ? 0.73 : (isSimple ? 1.8 : 1.2), '大写金额：' + upper);
        if (isSimple) {
          putRight(41.4, '总数量：' + totalQtyTxt);
          putRight(0.6, '总金额：¥' + fmtMoneyNoComma(r._amount));
        } else if (isNormal) {
          putRight(53.8, '总数量：' + totalQtyTxt);
          putRight(4.61, '总金额：¥' + fmtMoney(r._amount));
        } else {
          putRight(50, '总数量：' + totalQtyTxt);
          putRight(4.6, '总金额：¥' + fmtMoney(r._amount));
        }
      }
      tr.dataset.summary = r._summary;
      tr.style.height = (model.summary_row_height_mm || model.row_height_mm || 6) + 'mm';
      return tr;
    }
    if (r._summary) {
      const n = cols.length;
      const labelTd = document.createElement('td');
      cellBase(labelTd, true);
      let amountIdx = cols ? cols.findIndex((c) => c.bind === 'total_cents') : -1;
      if (amountIdx < 1) amountIdx = n - 1;
      labelTd.colSpan = amountIdx;
      labelTd.dataset.align = 'right';
      labelTd.style.textAlign = 'right';
      labelTd.textContent = r._label;
      tr.appendChild(labelTd);
      const valTd = document.createElement('td');
      cellBase(valTd, true);
      valTd.dataset.align = 'right';
      valTd.style.textAlign = 'right';
      valTd.textContent = fmtMoney(r._amount);
      tr.appendChild(valTd);
      const totalColsInRow = amountIdx + 1;
      for (let fillIdx = totalColsInRow; fillIdx < n; fillIdx++) {
        const ft = document.createElement('td');
        cellBase(ft, false);
        ft.textContent = '';
        tr.appendChild(ft);
      }
      tr.dataset.summary = r._summary;
      return tr;
    }
    if (model.receipt_mode) {
      // Receipt: 2 fixed columns (68% left, 32% right).
      // Row A: product name spanning both columns (wraps cleanly if needed).
      // Row B (companion): left = qty×unit×unit_price, right = line amount (never overflows off-page).
      const rowH = Number(model.row_height_mm) || 5.5;
      tr.style.height = rowH + 'mm';
      const td1 = document.createElement('td');
      cellBase(td1, false);
      td1.colSpan = 2;
      td1.style.textAlign = 'left';
      td1.textContent = String(r.name || r.sku || '');
      tr.appendChild(td1);

      const trB = document.createElement('tr');
      trB.style.height = rowH + 'mm';
      trB.dataset.receiptCompanion = '1';
      const tdQty = document.createElement('td');
      cellBase(tdQty, false);
      tdQty.style.textAlign = 'left';
      tdQty.style.whiteSpace = 'nowrap';
      tdQty.textContent = String(r.quantity ?? '') + (r.unit || '') + (r.unit_price_cents !== null && r.unit_price_cents !== undefined && r.unit_price_cents !== '' ? ' × ' + fmtUnitPrice(Number(r.unit_price_cents)) : '');
      const tdAmt = document.createElement('td');
      cellBase(tdAmt, false);
      tdAmt.style.textAlign = 'right';
      tdAmt.style.whiteSpace = 'nowrap';
      tdAmt.textContent = formatValue(r.total_cents, 'total_cents', model, true);
      trB.append(tdQty, tdAmt);
      tr.dataset.receiptFirst = '1';
      tr._companion = trB;
      return tr;
    }
    for (const c of cols) {
      const td = document.createElement('td');
      cellBase(td, false);
      td.dataset.align = c.align || defaultColAlign(c.bind);
      td.style.textAlign = td.dataset.align;
      // 条码、序号、数量、单价、金额、单位等编码/数字列强制单行不换行，避免 13 位条码折行
      if (['barcode', 'line_no', 'quantity', 'base_quantity', 'unit_price_cents', 'total_cents', 'unit'].includes(c.bind)) {
        td.style.whiteSpace = 'nowrap';
        td.style.overflowWrap = 'normal';
        td.style.wordBreak = 'normal';
        td.style.paddingLeft = '0.2mm';
        td.style.paddingRight = '0.2mm';
        if (c.bind === 'barcode') {
          const availMm = Math.max(10, Number(c.width_mm) - 0.6);
          const baseFs = Number(model.font_pt || paper.font_pt || 10);
          // 宋体数字字宽约为字号的 0.5 倍：1pt = 0.3528mm，13 位数字宽 ≈ 13 * fs * 0.3528 * 0.5 = fs * 2.29mm? 更精确按实测 0.5 比例保守取 0.56
          const fitPt = (availMm / (13 * 0.52)) * 2.83465;
          td.style.fontSize = Math.max(6.5, Math.min(baseFs, fitPt)).toFixed(1) + 'pt';
        }
      }
      const v = c.bind === 'counted_input' ? (r.counted_input !== undefined && r.counted_input !== '' ? r.counted_input : '') : r[c.bind];
      if (model.summary_mode === 'sales_slip_simple' && c.bind === 'unit_price_cents' && typeof v === 'number') {
        td.textContent = plainUnitPrice(v);
      } else if (model.summary_mode === 'sales_slip_simple' && c.bind === 'total_cents' && typeof v === 'number') {
        td.textContent = plainNum(v);
      } else {
        td.textContent = formatValue(v, c.bind, model, true);
      }
      tr.appendChild(td);
    }
    return tr;
  }

  function mmOf(el) {
    return el.getBoundingClientRect().height * 25.4 / 96;
  }

  function renderBarcodeOrQrInto(box, elModel, text, barcodeApi) {
    box.textContent = '';
    if (elModel.type === 'barcode') {
      try {
        barcodeApi.drawCode128(box, text || '0', { show_text: elModel.show_text !== false });
        box._barcodeError = null;
      } catch (err) {
        box._barcodeError = err.message || String(err);
        const msg = document.createElement('div');
        msg.className = 'dpr-barcode-err';
        msg.style.cssText = 'font-size:8pt;color:#B91C1C;border:0.3mm dashed #B91C1C;padding:1mm;line-height:1.25;word-break:break-all;';
        msg.textContent = '条码生成失败：' + box._barcodeError;
        box.appendChild(msg);
      }
    } else {
      try {
        barcodeApi.drawQr(box, text || '0');
        box._barcodeError = null;
      } catch (err) {
        box._barcodeError = err.message || String(err);
        const msg = document.createElement('div');
        msg.style.cssText = 'font-size:8pt;color:#B91C1C;border:0.3mm dashed #B91C1C;padding:1mm;';
        msg.textContent = '二维码生成失败：' + box._barcodeError;
        box.appendChild(msg);
      }
    }
  }

  function buildElementDom(elModel, template, data, ctx, line, opts) {
    opts = opts || {};
    const paper = template.paper;
    const doc = document;
    const box = doc.createElement('div');
    box.className = 'dpr-el dpr-type-' + elModel.type;
    box.dataset.elId = elModel.id;
    if (elModel.locked) box.dataset.locked = '1';

    if (elModel.type === 'text' || elModel.type === 'field') {
      styleTextEl(box, elModel, paper);
      box.textContent = boundText(data, elModel, ctx, line);
      return box;
    }
    if (elModel.type === 'sign') {
      styleTextEl(box, { ...elModel, align: elModel.align || 'left' }, paper);
      const labels = elModel.labels || ['经办', '复核', '签收'];
      box.style.display = 'flex';
      box.style.justifyContent = 'space-between';
      box.style.alignItems = 'flex-end';
      box.style.gap = '3mm';
      for (const lb of labels) {
        const span = doc.createElement('span');
        span.style.flex = '1';
        span.textContent = lb + '：________';
        box.appendChild(span);
      }
      return box;
    }
    if (elModel.type === 'line') {
      box.style.position = 'relative';
      box.style.background = 'transparent';
      const ln = doc.createElement('div');
      const w = elModel.border_width_mm || 0.3;
      const style = elModel.border_style === 'dashed' ? 'dashed' : elModel.border_style === 'dotted' ? 'dotted' : 'solid';
      const color = elModel.border_color || elModel.color || '#333';
      if (elModel.orientation === 'vertical') {
        ln.style.cssText = 'position:absolute;left:0;top:0;width:0;height:100%;border-left:' + w + 'mm ' + style + ' ' + color + ';';
      } else {
        ln.style.cssText = 'position:absolute;left:0;top:0;height:0;width:100%;border-top:' + w + 'mm ' + style + ' ' + color + ';';
      }
      box.appendChild(ln);
      return box;
    }
    if (elModel.type === 'rect') {
      box.style.border = (elModel.border_width_mm || 0.3) + 'mm ' + (elModel.border_style || 'solid') + ' ' + (elModel.border_color || '#333');
      box.style.borderRadius = (elModel.radius_mm || 0) + 'mm';
      if (elModel.background && elModel.background !== 'none') box.style.background = elModel.background;
      return box;
    }
    if (elModel.type === 'image') {
      box.style.display = 'flex';
      box.style.alignItems = 'center';
      box.style.justifyContent = elModel.align === 'left' ? 'flex-start' : (elModel.align === 'right' ? 'flex-end' : 'center');
      if (elModel.src) {
        const img = doc.createElement('img');
        img.src = elModel.src;
        img.alt = '企业标识';
        if (elModel.keep_aspect !== false) { img.style.maxWidth = '100%'; img.style.maxHeight = '100%'; img.style.width = 'auto'; img.style.height = 'auto'; }
        else { img.style.width = '100%'; img.style.height = '100%'; }
        box.appendChild(img);
      } else if (opts.interactive) {
        box.style.cssText += ';border:0.3mm dashed #999;color:#888;font-size:8pt;display:flex;align-items:center;justify-content:center;';
        box.textContent = '[图片：在右侧属性栏上传 PNG/JPG]';
      }
      return box;
    }
    if (elModel.type === 'barcode' || elModel.type === 'qrcode') {
      const api = opts.barcodeApi || global.DajuPrintBarcode;
      let raw = data.id || '';
      if (elModel.bind === 'sku' || elModel.bind === 'line.sku') raw = (data.lines && data.lines[0] && (data.lines[0].sku || data.lines[0].barcode)) || data.sku || data.id || '';
      else if (elModel.bind === 'barcode') raw = (data.lines && data.lines[0] && data.lines[0].barcode) || data.id || '';
      else if (elModel.bind) raw = resolveRawValue(data, elModel.bind, ctx) || data.id || '';
      box.style.padding = '0.5mm';
      renderBarcodeOrQrInto(box, elModel, String(raw || data.id || '0'), api);
      return box;
    }
    return box;
  }

  function buildElementAtAbsPos(elModel, template, data, ctx, line, leftMm, topMm, opts) {
    const node = buildElementDom(elModel, template, data, ctx, line, opts);
    node.style.position = 'absolute';
    node.style.left = leftMm + 'mm';
    node.style.top = topMm + 'mm';
    node.style.width = elModel.width_mm + 'mm';
    node.style.height = (elModel.type === 'line' && elModel.orientation !== 'vertical' ? Math.max(0.5, elModel.height_mm || 0.3) : elModel.height_mm) + 'mm';
    if (elModel.opacity !== undefined) node.style.opacity = String(elModel.opacity);
    return node;
  }

  function layoutDocument(template, data, options) {
    options = options || {};
    const paper = template.paper;
    const els = template.elements || [];
    const warnings = [];
    const errors = [];
    const m = paperMargins(paper);
    const W = Number(paper.width_mm), H = Number(paper.height_mm);
    const contentW = round3(W - m[1] - m[3]);
    const contentH = round3(H - m[0] - m[2]);
    const { hm, fm } = effectiveBandSizes(template);
    const detailH = round3(contentH - hm - fm);

    if (detailH <= 5) {
      return Promise.resolve({
        pages: [], paper, width_mm: W, height_mm: H, warnings,
        errors: ['页眉/页脚高度过大或边距不合理，明细可用高度不足 5 mm（可用 ' + detailH + ' mm）'],
        meta: { data, options, contentW, hm, fm, detailH, m },
      });
    }

    // Offscreen measure sandbox at exact paper content width (mm units).
    const sandbox = document.createElement('div');
    sandbox.style.cssText = 'position:absolute;left:-10000mm;top:0;width:' + contentW + 'mm;visibility:hidden;pointer-events:none;z-index:-1;background:#fff;';
    document.body.appendChild(sandbox);

    const tables = els.filter((e) => e.type === 'table');
    const mainTable = tables[0] || null;
    const lineData = Array.isArray(data.lines) ? data.lines : [];
    const fixedRows = paper.fixed_rows ? Number(paper.fixed_rows) : (mainTable && mainTable.fixed_rows ? Number(mainTable.fixed_rows) : 0);

    // Barcode validation warnings
    const barcodeApi = options.barcodeApi || global.DajuPrintBarcode;
    els.forEach((e) => {
      if (e.type === 'barcode') {
        try {
          const val = String(resolveRawValue(data, e.bind, { page_no: 1, page_count: 1 }) || data.id || '');
          if (barcodeApi && barcodeApi.code128) barcodeApi.code128(val);
        } catch (err) {
          warnings.push('组件「' + e.id + '」条码提示：' + (err.message || err));
        }
      }
    });

    // Measure header/footer static elements
    const headerDom = els.filter((e) => e.band === 'header').map((e) => ({
      model: e, dom: buildElementAtAbsPos(e, template, data, { page_no: 1, page_count: 1, firstLine: lineData[0], copy_label: options.copy_label }, null, m[3] + e.x_mm, m[0] + e.y_mm, { barcodeApi, interactive: false }),
    }));

    // Measure table header height & each row natural height
    let theadH = 0, fillerRowH = rowHDefaultFallback(mainTable);
    const rowHeights = [];
    const rowHeightsMainOnly = [];
    const rowHeightsCompOnly = [];
    const tblY = mainTable ? (Number(mainTable.y_mm) || 0) : 0;
    if (mainTable) {
      const tHeadOnly = createTableNode(mainTable, paper, { showHeader: true, rows: [] });
      sandbox.appendChild(tHeadOnly);
      theadH = mainTable.show_header === false ? 0 : mmOf(tHeadOnly);
      sandbox.removeChild(tHeadOnly);

      const fullTable = createTableNode(mainTable, paper, { showHeader: false, rows: [] });
      const tb = document.createElement('tbody');
      fullTable.appendChild(tb);
      sandbox.appendChild(fullTable);
      const measureTr = (tr, includeCompanion) => {
        tb.appendChild(tr);
        let h = mmOf(tr);
        if (includeCompanion && tr._companion) {
          tb.appendChild(tr._companion);
          h += mmOf(tr._companion);
          tb.removeChild(tr._companion);
        }
        tb.removeChild(tr);
        return h;
      };
      const cellFn = (td, isHead) => {
        applyPaperStyles(td, paper, mainTable);
        td.style.fontSize = (mainTable.font_pt || paper.font_pt || 10) + 'pt';
        td.style.padding = (mainTable.summary_mode === 'sales_slip' || mainTable.summary_mode === 'sales_slip_simple' || mainTable.summary_mode === 'normal_slip') ? '0.8mm 0.3mm' : '0.8mm 1mm';
        td.style.border = (mainTable.border_width_mm || 0.2) + 'mm ' + (mainTable.border_style || 'solid') + ' ' + (mainTable.border_color || '#333');
        td.style.overflowWrap = 'anywhere';
        td.style.wordBreak = 'break-word';
        td.style.whiteSpace = mainTable.wrap === false ? 'nowrap' : 'pre-wrap';
        td.style.verticalAlign = 'middle';
        if (mainTable.header_bg && isHead) td.style.background = mainTable.header_bg;
      };
      for (let i = 0; i < lineData.length; i++) {
        const tr = buildTableRow(mainTable, paper, lineData[i], cellFn, mainTable.columns || []);
        const minH = Number(mainTable.row_height_mm) || 5;
        if (mainTable.receipt_mode) {
          tb.appendChild(tr);
          const hMain = round3(Math.max(minH, mmOf(tr)));
          tb.removeChild(tr);
          let hComp = minH;
          if (tr._companion) { tb.appendChild(tr._companion); hComp = round3(Math.max(minH, mmOf(tr._companion))); tb.removeChild(tr._companion); }
          rowHeightsMainOnly.push(hMain);
          rowHeightsCompOnly.push(hComp);
          rowHeights.push(round3(hMain + hComp));
        } else {
          const h = measureTr(tr, true);
          rowHeights.push(Math.max(minH, round3(h)));
          rowHeightsMainOnly.push(Math.max(minH, round3(h)));
          rowHeightsCompOnly.push(0);
        }
      }
      fillerRowH = measureTr(buildTableRow(mainTable, paper, { _filler: true }, cellFn, mainTable.columns || []), false);
      sandbox.removeChild(fullTable);
    }

    const rowHDefault = mainTable ? (Number(mainTable.row_height_mm) || 7) : 7;
    const sumRowH = Number(mainTable && mainTable.summary_row_height_mm) || (rowHDefault + 1.4);

    const followLastEls = els.filter((e) => e.printable !== false && e.band === 'detail' && e.type !== 'table' && e.flow_mode === 'follow' && (e.pages || 'all') !== 'all' && pageFilterMatch(e, 1, 1));
    const followAllEls = els.filter((e) => e.printable !== false && e.band === 'detail' && e.type !== 'table' && e.flow_mode === 'follow' && (e.pages || 'all') === 'all');
    const hasPageSubtotal = !!(mainTable && mainTable.page_subtotal);
    const hasGrandTotal = !!(mainTable && mainTable.grand_total && data.total_cents !== null && data.total_cents !== undefined);
    const pageSubH = hasPageSubtotal ? sumRowH : 0;
    const grandSubH = hasGrandTotal ? sumRowH : 0;

    const neededDetailHExact = (count, rowSumH, isLastPage) => {
      if (!mainTable) return 0;
      const fillerCount = fixedRows > count ? (fixedRows - count) : 0;
      let h = theadH + rowSumH + fillerCount * fillerRowH;
      if (hasPageSubtotal && count > 0) h += pageSubH;
      if (isLastPage && hasGrandTotal) h += grandSubH;
      const tableBottomInDetail = tblY + h;
      const measureFollowGroups = (list) => {
        if (!list.length) return 0;
        const gs = [];
        for (const e of list) {
          const last = gs[gs.length - 1];
          if (e.flow_row && last && last.row === e.flow_row) last.items.push(e);
          else gs.push({ row: e.flow_row || null, items: [e] });
        }
                const gap0 = mainTable.summary_mode === 'normal_slip' ? 1.7 : 2.2;
                let sum = 0;
                for (let gi = 0; gi < gs.length; gi++) { const g = gs[gi]; const gh = Math.max.apply(null, g.items.map((e) => (g.row ? (Number(e.y_mm) || 0) : 0) + (Number(e.height_mm) || 5))); sum += gi < gs.length - 1 ? Math.max(gh + 0.8, 5.2) : gh; }
                return gap0 + sum;
      };
      const fAll = measureFollowGroups(followAllEls);
      const fLast = (isLastPage && followLastEls.length) ? (fAll + (fAll ? 0.6 : measureFollowGroups(followLastEls))) : 0;
      return round3(tableBottomInDetail + fAll + fLast);
    };

    // Single row capacity guard (never infinite loop, never clip)
    let maxRowFail = null;
    const singleRowAvail = detailH - (mainTable ? (tblY + theadH + pageSubH) : 0) - 1;
    for (let i = 0; i < rowHeights.length; i++) {
      if (rowHeights[i] > singleRowAvail || rowHeights[i] > detailH - neededDetailHExact(0, 0, false)) {
        maxRowFail = { index: i, line_no: lineData[i].line_no || (i + 1), name: lineData[i].name || '', height_mm: rowHeights[i], avail_mm: round3(Math.min(singleRowAvail, detailH - neededDetailHExact(0, 0, false))) };
        break;
      }
    }
    if (maxRowFail) {
      errors.push('第 ' + maxRowFail.line_no + ' 行商品「' + String(maxRowFail.name).slice(0, 30) + '」高度 ' + maxRowFail.height_mm + ' mm 超过单页明细可用高度 ' + maxRowFail.avail_mm + ' mm，无法在不截断商品的前提下分页。请增大纸张高度、减小页眉页脚或调整列宽。');
      document.body.removeChild(sandbox);
      return Promise.resolve({ pages: [], paper, width_mm: W, height_mm: H, warnings, errors, meta: { data, options, contentW, hm, fm, detailH, m } });
    }

    // Greedy bin packing with look-ahead for final page fit
    const total = lineData.length;
    const buckets = [];
    let idx = 0;
    while (idx < total) {
      let tryIdx = idx, sumH = 0, count = 0;
      const maxCount = fixedRows > 0 ? fixedRows : total;
      while (tryIdx < total && count < maxCount) {
        sumH += rowHeights[tryIdx]; count++; tryIdx++;
      }
      if (tryIdx === total && neededDetailHExact(count, sumH, true) <= detailH - 0.4) {
        buckets.push({ rows: lineData.slice(idx, tryIdx), sumH });
        idx = tryIdx;
        break;
      }
      let j = idx, sH = 0, c = 0;
      while (j < total && c < maxCount && neededDetailHExact(c + 1, sH + rowHeights[j], false) <= detailH - 0.4) {
        sH += rowHeights[j]; c++; j++;
      }
      if (j === idx) { j = idx + 1; sH = rowHeights[idx]; }
      buckets.push({ rows: lineData.slice(idx, j), sumH: sH });
      idx = j;
    }
    if (!buckets.length) buckets.push({ rows: [], sumH: 0 });

    // Anti-orphan: avoid a last page containing ONLY totals/signatures (or 0 real rows) when previous page has rows.
    if (buckets.length >= 2 && mainTable && fixedRows === 0) {
      const last = buckets[buckets.length - 1];
      if (last.rows.length <= 1) {
        for (let b = buckets.length - 2; b >= 0; b--) {
          const prev = buckets[b];
          while (prev.rows.length > 1 && last.rows.length < 2) {
            const candRow = prev.rows[prev.rows.length - 1];
            const candIdx = lineData.indexOf(candRow);
            const newSum = last.sumH + rowHeights[candIdx];
            const newCount = last.rows.length + 1;
            if (neededDetailHExact(newCount, newSum, true) > detailH - 0.4) break;
            last.rows.unshift(prev.rows.pop());
            last.sumH = newSum;
          }
          if (last.rows.length >= 2) break;
        }
      }
      while (buckets.length > 1 && buckets[0].rows.length === 0) buckets.shift();
    }

    const pageCount = buckets.length;
    const pageLayouts = [];
    for (let p = 1; p <= pageCount; p++) {
      const realRows = buckets[p - 1].rows;
      const rowHeightsExact = realRows.map((r) => rowHeights[Math.max(0, lineData.indexOf(r))] || rowHDefault);
      const pageRowSum = realRows.reduce((s, r) => s + (Number(r.total_cents) || 0), 0);
      const pageQtySum = realRows.reduce((s, r) => s + (Number(r.quantity) || 0), 0);
      const fillerCount = fixedRows > realRows.length ? (fixedRows - realRows.length) : 0;
      pageLayouts.push({
        page_no: p, page_count: pageCount, realRows, fillerCount,
        page_subtotal_cents: pageRowSum, page_subtotal_qty: pageQtySum, grand_total_cents: data.total_cents, rowHeightsExact,
        rowHeightsMainOnly: realRows.map((r) => rowHeightsMainOnly[Math.max(0, lineData.indexOf(r))] || rowHDefault),
        rowHeightsCompOnly: realRows.map((r) => rowHeightsCompOnly[Math.max(0, lineData.indexOf(r))] || 0),
        rowHDefault, sumRowH,
      });
    }

    document.body.removeChild(sandbox);
    return Promise.resolve({
      pages: pageLayouts, paper, width_mm: W, height_mm: H, warnings, errors,
      meta: { data, options, contentW, hm, fm, detailH, m, theadH, headerDom },
    });
  }

  function rowHDefaultFallback(tbl) { return tbl ? (Number(tbl.row_height_mm) || 7) : 7; }

  function round3(n) { return Math.round(n * 1000) / 1000; }

  function paperGroupKey(templateOrPaper) {
    const p = templateOrPaper.paper || templateOrPaper;
    const m = paperMargins(p);
    const w = round3(Number(p.width_mm) - m[1] - m[3]);
    return [
      p.paper_type || (p.width_mm + 'x' + p.height_mm),
      p.orientation || 'portrait',
      Number(p.width_mm), Number(p.height_mm),
      (p.margin_mm || [10, 10, 10, 10]).join(','),
    ].join('|');
  }

  // Render a single laid-out page into a DOM element (used for preview & print identically).
  function renderPageNode(layoutResult, pageLayout, options) {
    options = options || {};
    const template = layoutResult.template || options.template;
    const paper = layoutResult.paper;
    const meta = layoutResult.meta;
    const data = meta.data;
    const m = meta.m;
    const page = document.createElement('div');
    page.className = 'dpr-page';
    page.dataset.pageNo = String(pageLayout.page_no);
    page.dataset.pageCount = String(pageLayout.page_count);
    page.style.cssText = 'position:relative;width:' + paper.width_mm + 'mm;height:' + paper.height_mm + 'mm;overflow:hidden;background:#fff;box-sizing:border-box;margin:0 auto 6mm auto;break-after:page;page-break-after:always;';

    const inner = document.createElement('div');
    inner.className = 'dpr-page-inner';
    inner.style.cssText = 'position:absolute;left:0;top:0;width:' + paper.width_mm + 'mm;height:' + paper.height_mm + 'mm;transform:translate(' + (Number(options.offsetXmm) || 0) + 'mm,' + (Number(options.offsetYmm) || 0) + 'mm);';

    const ctx = {
      page_no: pageLayout.page_no,
      page_count: pageLayout.page_count,
      firstLine: (data.lines && data.lines[0]) || null,
      copy_label: options.copy_label !== undefined ? options.copy_label : (paper.copy_label || data.copy_label || ''),
      printed_at: meta.options.printed_at,
    };

    // Background scan (calibration/overlay): default NEVER printed
    const bg = options.background;
    if (bg && bg.src) {
      const bgEl = document.createElement('img');
      bgEl.className = 'dpr-scan-bg';
      if (!bg.print_background) bgEl.setAttribute('data-screen-only', '1');
      bgEl.src = bg.src;
      bgEl.alt = '';
      const bw = bg.width_mm || paper.width_mm, bh = bg.height_mm || paper.height_mm;
      bgEl.style.cssText = 'position:absolute;left:' + (bg.x_mm || 0) + 'mm;top:' + (bg.y_mm || 0) + 'mm;width:' + bw + 'mm;height:' + bh + 'mm;opacity:' + (bg.opacity !== undefined ? bg.opacity : 0.35) + ';pointer-events:none;z-index:0;';
      inner.appendChild(bgEl);
    }

    // Sample stamp on local sample payloads (never affects business totals)
    if (data._sample) {
      const stamp = document.createElement('div');
      stamp.className = 'dpr-sample-stamp';
      stamp.textContent = '样张 · 不入账';
      stamp.style.cssText = 'position:absolute;right:' + (m[1] + 1) + 'mm;top:' + Math.max(1, m[0] * 0.2) + 'mm;font-size:8pt;color:rgba(234,88,12,0.55);border:0.3mm solid rgba(234,88,12,0.35);padding:0.5mm 2mm;z-index:3;pointer-events:none;';
      inner.appendChild(stamp);
    }

    // Header band elements
    for (const el of template.elements) {
      if (el.band !== 'header' || (el.printable === false || el.design_only === true) || !pageFilterMatch(el, ctx.page_no, ctx.page_count)) continue;
      const node = buildElementAtAbsPos(el, template, data, ctx, null, m[3] + el.x_mm, m[0] + el.y_mm, { barcodeApi: options.barcodeApi, interactive: options.interactive });
      inner.appendChild(node);
    }

    // Footer band elements (anchored to bottom of content area, F_h tall)
    for (const el of template.elements) {
      if (el.band !== 'footer' || (el.printable === false || el.design_only === true) || !pageFilterMatch(el, ctx.page_no, ctx.page_count)) continue;
      const node = buildElementAtAbsPos(el, template, data, ctx, null, m[3] + el.x_mm, paper.height_mm - m[2] - meta.fm + el.y_mm, { barcodeApi: options.barcodeApi, interactive: options.interactive });
      inner.appendChild(node);
    }

    // Detail band: tables + fixed/follow non-table elements
    const detailTop = m[0] + meta.hm;
    const detailBottom = paper.height_mm - m[2] - meta.fm;
    let cursorY = detailTop;

    const detailNonTableFixed = template.elements.filter((e) => e.band === 'detail' && e.type !== 'table' && e.printable !== false && e.flow_mode !== 'follow' && pageFilterMatch(e, ctx.page_no, ctx.page_count));
    for (const el of detailNonTableFixed) {
      inner.appendChild(buildElementAtAbsPos(el, template, data, ctx, null, m[3] + el.x_mm, detailTop + el.y_mm, { barcodeApi: options.barcodeApi, interactive: options.interactive }));
    }

    const tables = template.elements.filter((e) => e.type === 'table');
    let maxTableBottom = detailTop;
    for (const tbl of tables) {
      const tblLeft = m[3] + tbl.x_mm;
      // Position first page at its y_mm, subsequent pages at detailTop (or same y_mm offset)
      const baseY = detailTop + (Number(tbl.y_mm) || 0);
      const rowModels = pageLayout.realRows.map((r) => r);
      const fillers = [];
      for (let f = 0; f < pageLayout.fillerCount; f++) fillers.push({ _filler: true });
      const displayRows = rowModels.concat(fillers);

      // Build main rows and summary rows in ONE single table with a shared tbody so borders align and no overlap is possible.
      const tableNode = createTableNode(tbl, paper, { showHeader: true, rows: [] });
      const tbody = document.createElement('tbody');
      const cellStyler = (td, isHead) => {
        applyPaperStyles(td, paper, tbl);
        td.style.fontSize = (tbl.font_pt || paper.font_pt || 10) + 'pt';
        td.style.padding = (tbl.summary_mode === 'sales_slip' || tbl.summary_mode === 'sales_slip_simple' || tbl.summary_mode === 'normal_slip') ? '0.8mm 0.3mm' : '0.8mm 1mm';
        if (isHead && (tbl.summary_mode === 'sales_slip' || tbl.summary_mode === 'sales_slip_simple' || tbl.summary_mode === 'normal_slip')) td.style.fontWeight = 'normal';
        td.style.border = (tbl.border_width_mm || 0.2) + 'mm ' + (tbl.border_style || 'solid') + ' ' + (tbl.border_color || '#333');
        td.style.overflowWrap = 'anywhere';
        td.style.wordBreak = 'break-word';
        td.style.whiteSpace = tbl.wrap === false ? 'nowrap' : 'pre-wrap';
        td.style.verticalAlign = 'middle';
        if (tbl.header_bg && isHead) td.style.background = tbl.header_bg;
      };
      const colsForRow = tbl.columns || [];
      const rowHD = pageLayout.rowHDefault || Number(tbl.row_height_mm) || 7;
      const mainOnly = pageLayout.rowHeightsMainOnly || [];
      const compOnly = pageLayout.rowHeightsCompOnly || [];
      let bodyH = 0;
      pageLayout.realRows.forEach((r, ri) => {
        const tr = buildTableRow(tbl, paper, r, cellStyler, colsForRow);
        const hm = mainOnly[ri] || rowHD;
        tr.style.height = hm + 'mm';
        tbody.appendChild(tr);
        bodyH += hm;
        if (tr._companion) {
          tr._companion.style.height = (compOnly[ri] || rowHD) + 'mm';
          tbody.appendChild(tr._companion);
          bodyH += (compOnly[ri] || rowHD);
        }
      });
      for (let f = 0; f < pageLayout.fillerCount; f++) {
        const tr = buildTableRow(tbl, paper, { _filler: true }, cellStyler, tbl.receipt_mode ? [{ bind: 'name', label: '商品' }, { bind: 'total_cents', label: '金额' }] : colsForRow);
        tr.style.height = rowHD + 'mm';
        tbody.appendChild(tr);
        if (tr._companion) { tbody.appendChild(tr._companion); }
        bodyH += rowHD;
      }
      const sumH = pageLayout.sumRowH || (rowHD + 1.4);
      const summaryRows = [];
      if (tbl.page_subtotal && pageLayout.realRows.length > 0) {
        summaryRows.push({ _summary: 'page', _label: '本页小计（' + pageLayout.realRows.length + ' 行）', _amount: pageLayout.page_subtotal_cents, _qty: pageLayout.page_subtotal_qty });
      }
      if (tbl.grand_total && pageLayout.page_no === pageLayout.page_count && data.total_cents !== null && data.total_cents !== undefined) {
        summaryRows.push({ _summary: 'grand', _label: '合计（' + (data.total_upper || rmbUpper(data.total_cents)) + '）', _amount: Number(data.total_cents), _totalQty: (data.qty_total !== undefined && data.qty_total !== null) ? data.qty_total : ((data.lines || []).reduce((a, l) => a + (Number(l.quantity) || 0), 0)) });
      }
      for (const sr of summaryRows) {
        const tr = buildTableRow(tbl, paper, sr, cellStyler, colsForRow);
        tr.style.height = sumH + 'mm';
        tbody.appendChild(tr);
        bodyH += sumH;
      }
      tableNode.appendChild(tbody);
      const theadHLocal = (tbl.show_header !== false) ? (layoutResult.meta && layoutResult.meta.theadH ? layoutResult.meta.theadH : 7) : 0;
      const estTableH = theadHLocal + bodyH;
      tableNode.style.position = 'absolute';
      tableNode.style.left = tblLeft + 'mm';
      tableNode.style.top = baseY + 'mm';
      tableNode.dataset.elId = tbl.id;
      inner.appendChild(tableNode);
      // After inner is appended to page (caller appends immediately after renderPageNode returns, or call updatePagePositions), measure real DOM height
      maxTableBottom = baseY + estTableH;
      const bottomForCheck = maxTableBottom;
      if (bottomForCheck > detailBottom + 1.0) {
        layoutResult.warnings.push('第 ' + ctx.page_no + ' 页明细表格底部 (' + round3(bottomForCheck) + ' mm) 超出页脚安全线 (' + round3(detailBottom) + ' mm)，请减小行高或调整边距。');
      }
    }
    if (!tables.length) maxTableBottom = detailTop + 2;

    // Follow-mode detail elements (stacked below table, never overlapping footer)
    const followItems = template.elements.filter((e) => e.band === 'detail' && e.type !== 'table' && e.printable !== false && e.flow_mode === 'follow' && pageFilterMatch(e, ctx.page_no, ctx.page_count));
    const followGroups = [];
    for (const el of followItems) {
      const last = followGroups[followGroups.length - 1];
      if (el.flow_row && last && last.row === el.flow_row) last.items.push(el);
      else followGroups.push({ row: el.flow_row || null, items: [el] });
    }
    const followGapMm = (template.summary_mode === 'normal_slip' || (tables[0] && tables[0].summary_mode === 'normal_slip')) ? 1.7 : 2.2;
    let fy = round3(maxTableBottom + followGapMm);
    for (const g of followGroups) {
      let groupH = 0;
      for (const el of g.items) {
        if (fy + el.height_mm > detailBottom + 0.5) {
          layoutResult.warnings.push('第 ' + ctx.page_no + ' 页组件「' + el.id + '」（跟随明细）高度超出明细区，可能靠近页脚，请调整行数或缩小组件。');
        }
        inner.appendChild(buildElementAtAbsPos(el, template, data, ctx, null, m[3] + el.x_mm, fy + (g.row ? (Number(el.y_mm) || 0) : 0), { barcodeApi: options.barcodeApi, interactive: options.interactive }));
        groupH = Math.max(groupH, (g.row ? (Number(el.y_mm) || 0) : 0) + (Number(el.height_mm) || 5));
      }
      fy = round3(fy + Math.max(groupH + 0.8, 5.2));
    }

    page.appendChild(inner);
    return page;
  }

  function renderLayoutToContainer(layoutResult, container, options) {
    options = options || {};
    layoutResult.template = options.template || layoutResult.template;
    container.replaceChildren();
    for (const pl of layoutResult.pages) {
      container.appendChild(renderPageNode(layoutResult, pl, Object.assign({}, options, { template: layoutResult.template })));
    }
    return container;
  }

  // Build isolated standalone HTML document for window.print() / Save as PDF / system browser preview.
  function buildPrintHtml(layoutResults, options) {
    options = options || {};
    const titles = [];
    const bodyParts = [];
    const allCss = getPrintBaseCss() + '\n@media print { [data-screen-only="1"] { display: none !important; } }\n@page { size: ' + options.pageWidthMm + 'mm ' + options.pageHeightMm + 'mm; margin: 0; }';
    layoutResults.forEach((lr, idx) => {
      lr.template = options.template || lr.template;
      const temp = document.createElement('div');
      temp.style.cssText = 'position:absolute;left:-10000mm;top:0;visibility:hidden;pointer-events:none;';
      document.body.appendChild(temp);
      renderLayoutToContainer(lr, temp, { template: lr.template, offsetXmm: options.offsetXmm, offsetYmm: options.offsetYmm, copy_label: options.copy_label, barcodeApi: options.barcodeApi, background: options.background });
      const nodes = Array.from(temp.children);
      if (idx < layoutResults.length - 1 && nodes.length) {
        nodes[nodes.length - 1].style.breakAfter = 'auto';
        nodes[nodes.length - 1].style.pageBreakAfter = 'auto';
        nodes[nodes.length - 1].style.marginBottom = '0';
      }
      nodes.forEach((n) => {
        if (idx < layoutResults.length - 1 || nodes.indexOf(n) < nodes.length - 1) {
          if (nodes.indexOf(n) < nodes.length - 1) { n.style.breakAfter = 'auto'; }
        }
      });
      // Keep page breaks strictly one page = one .dpr-page (margin-bottom 0 in print so no phantom blank pages)
      nodes.forEach((n, i) => {
        n.style.marginBottom = '0';
        const isLastOverall = (idx === layoutResults.length - 1 && i === nodes.length - 1);
        n.style.breakAfter = isLastOverall ? 'auto' : 'page';
        n.style.pageBreakAfter = isLastOverall ? 'auto' : 'always';
      });
      bodyParts.push(temp.innerHTML); // safe: DOM constructed via textContent/createElement only, contains no executable input
      document.body.removeChild(temp);
    });
    const title = (options.title || '大橘进销存 · 单据打印').replace(/[<>&"]/g, '');
    return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + title + '</title><style>' + allCss + '</style></head><body>' + bodyParts.join('\n') + '</body></html>';
  }

  function getPrintBaseCss() {
    return [
      '* { box-sizing: border-box; -webkit-print-color-adjust: exact; print-color-adjust: exact; }',
      'html, body { margin: 0; padding: 0; background: #fff; color: #111; }',
      '.dpr-page { box-shadow: none !important; }',
      '@media screen { body { background: #eceae5; padding: 12px 0; } .dpr-page { box-shadow: 0 2px 10px rgba(0,0,0,.12); margin-bottom: 6mm; } }',
      '@media print { html, body { background: #fff !important; padding: 0 !important; margin: 0 !important; width: auto !important; } }',
    ].join('\n');
  }

  // Calibration ruler sheet: 100mm ruler + crosshair registration marks + border frame
  function buildCalibrationLayout(paper, offsetX, offsetY) {
    const m = paperMargins(paper);
    const cw = round3(paper.width_mm - m[1] - m[3]);
    const ch = round3(paper.height_mm - m[0] - m[2]);
    const elems = [
      { id: 'cal-title', type: 'text', band: 'header', x_mm: 0, y_mm: 0, width_mm: cw, height_mm: 8, text: '打印套打校准页（100 mm 标尺 + 十字定位）', font_pt: 12, align: 'center', font_weight: 'bold' },
      { id: 'cal-info', type: 'text', band: 'header', x_mm: 0, y_mm: 8, width_mm: cw, height_mm: 7, text: '纸张 ' + paper.width_mm + '×' + paper.height_mm + ' mm · 当前偏移 X=' + (offsetX || 0) + ' mm, Y=' + (offsetY || 0) + ' mm', font_pt: 9, align: 'center' },
      { id: 'cal-frame', type: 'rect', band: 'detail', x_mm: 0, y_mm: 0, width_mm: cw, height_mm: Math.max(40, ch - 20), border_width_mm: 0.3, border_style: 'solid', border_color: '#333' },
    ];
    // Horizontal 100mm ruler segments (or smaller if paper narrow)
    const rulerLen = Math.min(100, cw - 20);
    elems.push({ id: 'cal-ruler-h', type: 'line', band: 'detail', x_mm: 5, y_mm: 15, width_mm: rulerLen, height_mm: 0.5, border_width_mm: 0.4, border_color: '#000' });
    for (let i = 0; i <= rulerLen; i += 5) {
      const th = (i % 10 === 0) ? 4 : 2;
      elems.push({ id: 'cal-tick-' + i, type: 'line', band: 'detail', x_mm: 5 + i, y_mm: 15 - th / 2, width_mm: 0.4, height_mm: th, orientation: 'vertical', border_width_mm: (i % 10 === 0 ? 0.35 : 0.2), border_color: '#000' });
      if (i % 10 === 0) elems.push({ id: 'cal-lbl-' + i, type: 'text', band: 'detail', x_mm: Math.max(0, 5 + i - 4), y_mm: 19, width_mm: 8, height_mm: 5, text: String(i), font_pt: 7, align: 'center' });
    }
    elems.push({ id: 'cal-ruler-note', type: 'text', band: 'detail', x_mm: 5, y_mm: 25, width_mm: Math.min(100, cw), height_mm: 6, text: '用实体尺测量 0 到 ' + rulerLen + ' mm 刻度，非整数毫米即驱动缩放/纸型不匹配', font_pt: 8, color: '#B91C1C' });

    // Vertical 100mm ruler on left
    const vrLen = Math.min(100, ch - 60);
    if (vrLen >= 30) {
      elems.push({ id: 'cal-rulerv', type: 'line', band: 'detail', x_mm: 10, y_mm: 35, width_mm: 0.4, height_mm: vrLen, orientation: 'vertical', border_width_mm: 0.4, border_color: '#000' });
      for (let i = 0; i <= vrLen; i += 10) {
        elems.push({ id: 'cal-vtick-' + i, type: 'line', band: 'detail', x_mm: 8, y_mm: 35 + i, width_mm: 4, height_mm: 0.4, border_width_mm: 0.3, border_color: '#000' });
        elems.push({ id: 'cal-vlbl-' + i, type: 'text', band: 'detail', x_mm: 14, y_mm: 33 + i, width_mm: 14, height_mm: 5, text: String(i), font_pt: 7 });
      }
    }
    // Crosshair marks at 4 corners & center
    const pts = [
      [5, 5, '左上'], [cw - 5, 5, '右上'], [5, ch - 25, '左下'], [cw - 5, ch - 25, '右下'], [cw / 2, (ch - 10) / 2, '中心'],
    ];
    pts.forEach(([px, py, tag], idx) => {
      elems.push({ id: 'cal-ch-h' + idx, type: 'line', band: 'detail', x_mm: px - 6, y_mm: py, width_mm: 12, height_mm: 0.4, border_width_mm: 0.3, border_color: '#D32F2F' });
      elems.push({ id: 'cal-ch-v' + idx, type: 'line', band: 'detail', x_mm: px, y_mm: py - 6, width_mm: 0.4, height_mm: 12, orientation: 'vertical', border_width_mm: 0.3, border_color: '#D32F2F' });
    });
    const tpl = {
      schema_version: 1, name: '套打校准页', kind: 'sale',
      paper: Object.assign({}, paper, { header_mm: 18, footer_mm: 5, fixed_rows: null }),
      elements: elems,
    };
    const data = { id: 'CALIBRATION', kind: 'sale', lines: [], total_cents: null, _sample: false };
    return layoutDocument(tpl, data, {}).then((lr) => { lr.template = tpl; return lr; });
  }

  const api = {
    MM_TO_PX, rmbUpper, fmtMoney, resolveRawValue, boundText, makeSamplePayload, KIND_LABELS, BIND_LABELS,
    layoutDocument, renderLayoutToContainer, renderPageNode, buildPrintHtml, getPrintBaseCss,
    paperGroupKey, waitAssetsReady, buildCalibrationLayout, effectiveBandSizes,
  };
  global.DajuPrintEngine = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
