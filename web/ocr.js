/* 大橘进销存 — 图片/拍照识别开单
 * 选择或拍摄单据图片 → 调用已配置的视觉模型识别商品明细 → 人工核对匹配商品 → 带入全屏开单页。
 */
(function () {
  'use strict';

  if (window.DajuOcr && window.DajuOcr.open) return;

  function el(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'text') node.textContent = v;
        else if (k === 'htmlFor') node.htmlFor = v;
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else if (k === 'value') node.value = v;
        else if (k === 'disabled') node.disabled = !!v;
        else if (k === 'checked') node.checked = !!v;
        else if (k === 'selected') node.selected = !!v;
        else node.setAttribute(k, String(v));
      }
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      node.appendChild(typeof kid === 'string' || typeof kid === 'number' ? document.createTextNode(String(kid)) : kid);
    }
    return node;
  }

  function centsToYuan(cents) {
    const n = Number(cents);
    if (!Number.isFinite(n) || n < 0) return '';
    return (Math.round(n) / 100).toFixed(2);
  }

  async function apiPost(path, payload, timeoutMs) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs || 90000);
    let res;
    try {
      res = await fetch(path, {
        method: 'POST', credentials: 'same-origin', signal: controller.signal,
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload || {}),
      });
    } catch (err) {
      clearTimeout(timer);
      if (err && err.name === 'AbortError') throw Object.assign(new Error('请求超时，请稍后重试'), { code: 'TIMEOUT' });
      throw Object.assign(new Error('无法连接本地服务，请确认服务已启动'), { code: 'NETWORK' });
    }
    clearTimeout(timer);
    let body = null;
    try { body = await res.json(); } catch (_) { /* ignore */ }
    if (!res.ok || !body || body.ok === false) {
      const info = (body && body.error) || {};
      const e = new Error(info.message || ('请求失败（HTTP ' + res.status + '）'));
      e.code = info.code || String(res.status);
      if (res.status === 401 && window.DajuAuth && typeof window.DajuAuth.onUnauthorized === 'function') window.DajuAuth.onUnauthorized();
      throw e;
    }
    return body.data || {};
  }

  function compressImage(file) {
    return new Promise((resolve, reject) => {
      if (!file) { reject(new Error('请选择图片')); return; }
      if (file.size > 20 * 1024 * 1024) { reject(new Error('图片超过 20 MB，请压缩后再试')); return; }
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        try {
          let w = img.naturalWidth || img.width;
          let h = img.naturalHeight || img.height;
          if (!w || !h) { URL.revokeObjectURL(url); reject(new Error('无法读取图片尺寸，请更换图片')); return; }
          const maxSide = 1600;
          if (w > maxSide || h > maxSide) {
            const s = maxSide / Math.max(w, h);
            w = Math.max(1, Math.round(w * s));
            h = Math.max(1, Math.round(h * s));
          }
          const canvas = document.createElement('canvas');
          canvas.width = w; canvas.height = h;
          const ctx = canvas.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          URL.revokeObjectURL(url);
          const dataUrl = canvas.toDataURL('image/jpeg', 0.82);
          resolve({ mime: 'image/jpeg', dataUrl, base64: dataUrl.split(',')[1] });
        } catch (err) {
          URL.revokeObjectURL(url);
          reject(new Error('图片处理失败：' + ((err && err.message) || err)));
        }
      };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('图片读取失败，请更换图片（支持 JPG / PNG / WebP）')); };
      img.src = url;
    });
  }

  function open() {
    const host = window.dajuHost;
    if (!host) return;

    const st = {
      image: null, previewUrl: '', fileName: '',
      hint: '', loading: false, error: '',
      result: null, kind: 'sale', partner: '', note: '', items: [],
      applying: false,
    };
    let backdrop = null;
    const onKey = (ev) => { if (ev.key === 'Escape') { ev.preventDefault(); close(); } };

    function close() {
      document.removeEventListener('keydown', onKey, true);
      if (st.previewUrl) { try { URL.revokeObjectURL(st.previewUrl); } catch (_) { /* ignore */ } }
      if (backdrop) { backdrop.remove(); backdrop = null; }
    }

    function normalizeItems(result, kind) {
      const out = [];
      const items = Array.isArray(result.items) ? result.items : [];
      for (const it of items) {
        const candidates = Array.isArray(it.candidates) ? it.candidates.slice(0, 12) : [];
        let sku = it.matched_sku || '';
        if (!sku && candidates.length === 1) sku = candidates[0].sku;
        const cand = candidates.find((c) => c.sku === sku) || null;
        let unit = cand ? String(cand.unit || '') : String(it.raw_unit || it.matched_unit || '');
        if (!unit && cand) unit = String(cand.unit || '');
        let price = it.unit_price_yuan != null ? String(it.unit_price_yuan) : '';
        if (price === '' && cand) {
          const p = kind === 'purchase' ? cand.purchase_price_cents : cand.sale_price_cents;
          if (p != null) price = centsToYuan(p);
        }
        out.push({
          raw_name: it.raw_name || (cand && cand.name) || '',
          raw_unit: it.raw_unit || '',
          quantity: it.quantity != null ? String(it.quantity) : '1',
          unit,
          price,
          sku,
          candidates,
          match_type: it.match_type || '',
        });
      }
      return out;
    }

    function setKind(kind, repriceEmpty) {
      st.kind = kind === 'purchase' ? 'purchase' : 'sale';
      if (!repriceEmpty) return;
      for (const item of st.items) {
        const cand = item.candidates.find((c) => c.sku === item.sku);
        if (!cand || item.price !== '') continue;
        const p = st.kind === 'purchase' ? cand.purchase_price_cents : cand.sale_price_cents;
        if (p != null) item.price = centsToYuan(p);
      }
    }

    function setError(msg) { st.error = msg || ''; }

    async function chooseFile(file) {
      if (!file) return;
      setError('');
      try {
        const img = await compressImage(file);
        if (st.previewUrl) { try { URL.revokeObjectURL(st.previewUrl); } catch (_) { /* ignore */ } }
        st.image = img;
        st.previewUrl = img.dataUrl;
        st.fileName = file.name || '图片';
        st.result = null;
        st.items = [];
        render();
      } catch (err) {
        setError((err && err.message) || String(err));
        render();
      }
    }

    async function recognize() {
      if (!st.image || st.loading) return;
      st.loading = true;
      setError('');
      render();
      try {
        const data = await apiPost('/api/ai/ocr_order', {
          image_base64: st.image.base64, mime_type: st.image.mime, hint: st.hint || undefined,
        });
        st.result = data;
        st.kind = data.kind === 'purchase' ? 'purchase' : 'sale';
        st.partner = data.partner || '';
        st.note = data.note || '';
        st.items = normalizeItems(data, st.kind);
      } catch (err) {
        setError((err && err.message) || String(err));
      } finally {
        st.loading = false;
        render();
      }
    }

    function apply() {
      if (st.applying) return;
      setError('');
      const valid = [];
      let skipped = 0;
      for (const item of st.items) {
        if (!item.sku) { skipped += 1; continue; }
        const qtyStr = String(item.quantity || '').trim();
        if (!/^\d+$/.test(qtyStr) || Number(qtyStr) < 1) {
          setError('数量必须是正整数：' + (item.raw_name || item.sku));
          render();
          return;
        }
        const unit = String(item.unit || '').trim();
        if (!unit) {
          setError('请填写单位：' + (item.raw_name || item.sku));
          render();
          return;
        }
        const priceStr = String(item.price == null ? '' : item.price).trim();
        if (priceStr && !/^\d+(\.\d{1,2})?$/.test(priceStr)) {
          setError('单价格式不正确（最多两位小数）：' + (item.raw_name || item.sku));
          render();
          return;
        }
        const line = { sku: item.sku, unit, quantity: qtyStr };
        if (priceStr) line.price = priceStr;
        valid.push(line);
      }
      if (!valid.length) {
        setError('没有可带入的商品行，请为识别出的商品选择匹配商品档案，或手动开单。');
        render();
        return;
      }
      if (skipped > 0 && !window.confirm(`有 ${skipped} 行未匹配商品档案，将跳过这些行，只带入已匹配的 ${valid.length} 行。继续？`)) return;
      st.applying = true;
      const prefill = { kind: st.kind, lines: valid };
      if (st.partner.trim()) prefill.partner = st.partner.trim();
      if (st.note.trim()) prefill.note = st.note.trim();
      close();
      host.openView('doc-workspace', prefill);
    }

    function render() {
      if (!backdrop) return;
      const body = backdrop.querySelector('.ocr-body');
      body.replaceChildren();

      const fileInput = el('input', {
        type: 'file', accept: 'image/*', id: 'ocrFileInput', style: 'display:none',
        onchange: (e) => { const f = e.target.files && e.target.files[0]; if (f) chooseFile(f); e.target.value = ''; },
      });
      const upload = el('div', { class: 'ocr-upload' },
        el('button', { type: 'button', class: 'btn btn-secondary', text: st.image ? '更换图片' : '选择图片 / 拍照', disabled: st.loading, onclick: () => fileInput.click() }),
        fileInput,
        st.previewUrl ? el('img', { class: 'ocr-preview', src: st.previewUrl, alt: '待识别单据预览' }) : null,
        el('span', { class: 'ocr-file-name', text: st.image ? `${st.fileName} · 已压缩到最长边 1600px` : '支持 JPG / PNG / WebP，手机可直接拍照；单张图片自动压缩后上传' }),
      );
      body.appendChild(upload);
      body.appendChild(el('input', {
        type: 'text', class: 'ocr-hint-input', maxlength: '300', placeholder: '补充说明（可选）：例如「这是采购送货单」「客户是青禾便利店」',
        value: st.hint, oninput: (e) => { st.hint = e.target.value; },
      }));

      if (st.loading) body.appendChild(el('div', { class: 'ocr-status is-loading', text: 'AI 正在识别图片中的商品与金额，请稍候（通常需要几秒到半分钟）…' }));
      if (st.error) body.appendChild(el('div', { class: 'ocr-error', role: 'alert', text: st.error }));

      if (st.result) {
        const kindSel = el('select', { onchange: (e) => { setKind(e.target.value, true); render(); } },
          el('option', { value: 'sale', text: '销售出库单', selected: st.kind === 'sale' }),
          el('option', { value: 'purchase', text: '采购入库单', selected: st.kind === 'purchase' }));
        kindSel.value = st.kind;
        body.appendChild(el('div', { class: 'ocr-boundary' },
          el('div', { class: 'ocr-field' }, el('label', { text: '单据类型' }), kindSel),
          el('div', { class: 'ocr-field' }, el('label', { text: '往来方（可留空）' }),
            el('input', { type: 'text', maxlength: '200', value: st.partner, placeholder: '客户 / 供应商名称', oninput: (e) => { st.partner = e.target.value; } })),
          el('div', { class: 'ocr-field' }, el('label', { text: '备注 / 单号（可留空）' }),
            el('input', { type: 'text', maxlength: '500', value: st.note, oninput: (e) => { st.note = e.target.value; } })),
        ));
        const warnings = Array.isArray(st.result.warnings) ? st.result.warnings : [];
        if (warnings.length) body.appendChild(el('p', { class: 'ocr-warnings', text: warnings.join('；') }));

        if (!st.items.length) {
          body.appendChild(el('p', { class: 'ocr-status', text: '没有识别到商品行，可以换一张更清晰的图片或直接手动开单。' }));
        } else {
          const table = el('table', { class: 'ocr-table' });
          table.appendChild(el('thead', null, el('tr', null,
            ['匹配商品', '数量', '单位', '单价（元）', ''].map((h, i) => el('th', { class: i === 1 || i === 3 ? 'num' : '', text: h })))));
          const tbody = el('tbody');
          st.items.forEach((item, idx) => {
            const options = [el('option', { value: '', text: item.candidates.length ? '请选择商品…' : '未匹配（跳过该行）' })];
            for (const c of item.candidates) {
              options.push(el('option', { value: c.sku, text: `${c.name || c.sku}（${c.sku}）`, selected: c.sku === item.sku }));
            }
            const sel = el('select', {
              onchange: (e) => {
                item.sku = e.target.value;
                const c = item.candidates.find((x) => x.sku === item.sku);
                if (c) {
                  item.unit = String(c.unit || '');
                  const p = st.kind === 'purchase' ? c.purchase_price_cents : c.sale_price_cents;
                  if (p != null && !String(item.price || '').trim()) item.price = centsToYuan(p);
                }
                render();
              },
            }, options);
            sel.value = item.sku;
            const tr = el('tr', { class: item.sku ? '' : 'ocr-row-unmatched' },
              el('td', null,
                sel,
                el('div', { class: 'ocr-raw', text: '识别：' + (item.raw_name || '—') + (item.raw_sku ? ' · 货号 ' + item.raw_sku : '') + (item.match_type === 'exact_name' ? ' · 名称完全匹配' : item.match_type === 'exact_sku' ? ' · 货号完全匹配' : '') })),
              el('td', null, el('input', { class: 'ocr-qty', type: 'text', inputmode: 'numeric', value: item.quantity,
                oninput: (e) => { item.quantity = e.target.value; } })),
              el('td', null, el('input', { class: 'ocr-unit', type: 'text', maxlength: '16', value: item.unit,
                oninput: (e) => { item.unit = e.target.value; } })),
              el('td', null, el('input', { class: 'ocr-price', type: 'text', inputmode: 'decimal', placeholder: '留空可开单页补填', value: item.price,
                oninput: (e) => { item.price = e.target.value; } })),
              el('td', null, el('button', { type: 'button', class: 'ocr-remove', text: '移除',
                onclick: () => { st.items.splice(idx, 1); render(); } })),
            );
            tbody.appendChild(tr);
          });
          table.appendChild(tbody);
          body.appendChild(el('div', { class: 'ocr-table-wrap' }, table));
          body.appendChild(el('p', { class: 'ocr-status', text: '核对商品、数量、单位和单价后点「带入开单」，进入开单页仍可继续修改；未匹配的行可移除或跳过。' }));
        }
      }

      const foot = backdrop.querySelector('.ocr-foot');
      foot.replaceChildren();
      foot.appendChild(el('span', { class: 'ocr-foot-hint', text: st.result ? `共识别 ${st.items.length} 行 · 模型 ${st.result.model || ''}` : '识别由已配置的 AI 模型完成，请核对后再保存' }));
      foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: '关闭', disabled: st.loading, onclick: close }));
      if (!st.result) {
        foot.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: st.loading ? '识别中…' : '开始识别', disabled: !st.image || st.loading, onclick: recognize }));
      } else {
        foot.appendChild(el('button', { type: 'button', class: 'btn btn-secondary', text: st.loading ? '识别中…' : '重新识别', disabled: !st.image || st.loading, onclick: recognize }));
        const hasMatched = st.items.some((it) => !!it.sku);
        foot.appendChild(el('button', { type: 'button', class: 'btn btn-primary', text: '带入开单', disabled: !hasMatched || st.loading || st.applying, onclick: apply }));
      }
    }

    const head = el('div', { class: 'ocr-head' },
      el('div', null,
        el('h2', { id: 'ocrTitle', text: '图片 / 拍照识别开单' }),
        el('p', { text: '上传或拍摄进货单、送货单、手写清单，AI 识别商品明细，确认后带入开单页；需要先在「设置 › AI 模型」配置支持视觉的模型。' })),
      el('button', { type: 'button', class: 'ocr-close', 'aria-label': '关闭', text: '×', onclick: close }));
    const body = el('div', { class: 'ocr-body' });
    const foot = el('div', { class: 'ocr-foot' });
    const box = el('div', { class: 'ocr-modal', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': 'ocrTitle' }, head, body, foot);
    backdrop = el('div', { class: 'ocr-backdrop', id: 'ocrModal', onclick: (e) => { if (e.target === backdrop) close(); } }, box);
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(backdrop);
    render();
  }

  window.DajuOcr = { open };
})();
