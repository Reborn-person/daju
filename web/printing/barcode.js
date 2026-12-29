/* 离线 Code 128 与 QR Code 编码器（零外部依赖，供本模块和隔离打印文档使用）
 * Code 128B 支持可打印 ASCII (32..126)，全数字偶数位自动切 Code128C 压缩；
 * QR 支持 UTF-8 字节模式、ECC Level L、版本 1–10，掩码按 ISO 罚分自动选择。
 * 不支持的字符抛出带 code 的 Error，绝不生成假条纹。
 */
(function (global) {
  'use strict';

  // Code 128 patterns: 107 symbols * 11 modules + stop(13 modules)
  const CODE128_PATTERNS = [
    '212222', '222122', '222221', '121223', '121322', '131222', '122213', '122312', '132212', '221213',
    '221312', '231212', '112232', '122132', '122231', '113222', '123122', '123221', '223211', '221132',
    '221231', '213212', '223112', '312131', '311222', '321122', '321221', '312212', '322112', '322211',
    '212123', '212321', '232121', '111323', '131123', '131321', '112313', '132113', '132311', '211313',
    '231113', '231311', '112133', '112331', '132131', '113123', '113321', '133121', '313121', '211331',
    '231131', '213113', '213311', '213131', '311123', '311321', '331121', '312113', '312311', '332111',
    '314111', '221411', '431111', '111224', '111422', '121124', '121421', '141122', '141221', '112214',
    '112412', '122114', '122411', '142112', '142211', '241211', '221114', '413111', '241112', '134111',
    '111242', '121142', '121241', '114212', '124112', '124211', '411212', '421112', '421211', '212141',
    '214121', '412121', '111143', '111341', '131141', '114113', '114311', '411113', '411311', '113141',
    '114131', '311141', '411131', '211412', '211214', '211232', '2331112',
  ];

  function code128(text) {
    const s = String(text == null ? '' : text).trim();
    if (!s) throw new Error('条码内容为空');
    if (s.length > 48) throw new Error('条码内容超过 48 字符，请改用二维码');
    for (let i = 0; i < s.length; i++) {
      const c = s.charCodeAt(i);
      if (c < 32 || c > 126) {
        throw new Error('Code 128 条码仅支持英文、数字和常规半角符号，不支持字符「' + s[i] + '」。请改用二维码或缩短编号。');
      }
    }
    const codes = [];
    let i = 0;
    // Start with C if starts with >=4 digits; otherwise B, switching into C for digit runs >= 6 (or >=4 at end).
    const startsWithPairRun = /^\d{4}/.test(s);
    let mode = startsWithPairRun ? 'C' : 'B';
    codes.push(mode === 'C' ? 105 : 104);
    while (i < s.length) {
      if (mode === 'B') {
        let run = 0;
        while (i + run < s.length && s.charCodeAt(i + run) >= 48 && s.charCodeAt(i + run) <= 57) run++;
        const needSwitch = run >= 6 || (run >= 4 && i + run === s.length);
        if (needSwitch) {
          codes.push(99); // Code C
          mode = 'C';
          continue;
        }
        codes.push(s.charCodeAt(i) - 32);
        i++;
      } else {
        if (i + 1 < s.length && s[i] >= '0' && s[i] <= '9' && s[i + 1] >= '0' && s[i + 1] <= '9') {
          codes.push(Number(s.slice(i, i + 2)));
          i += 2;
        } else {
          codes.push(100); // Code B
          mode = 'B';
        }
      }
    }
    let sum = codes[0];
    for (let k = 1; k < codes.length; k++) sum += codes[k] * k;
    codes.push(sum % 103);
    codes.push(106); // stop
    let pattern = '';
    for (const c of codes) pattern += CODE128_PATTERNS[c];
    let moduleCount = 0;
    for (let k = 0; k < pattern.length; k++) moduleCount += Number(pattern[k]);
    return { format: 'CODE128', pattern, text: s, modules: moduleCount };
  }

  function drawCode128(container, text, opts) {
    opts = opts || {};
    const enc = code128(text);
    const quiet = 10; // 10 quiet modules each side per spec
    const totalModules = enc.modules + quiet * 2;
    const doc = container.ownerDocument;
    const NS = 'http://www.w3.org/2000/svg';
    const svg = doc.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + totalModules + ' 44');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.style.display = 'block';
    svg.style.width = '100%';
    svg.style.height = '100%';
    svg.setAttribute('data-barcode-format', 'CODE128');
    let rects = '';
    let x = quiet;
    let bar = true;
    for (let i = 0; i < enc.pattern.length; i++) {
      const w = Number(enc.pattern[i]);
      if (bar) rects += 'M' + x + ' 0h' + w + 'v34h-' + w + 'z';
      x += w;
      bar = !bar;
    }
    const path = doc.createElementNS(NS, 'path');
    path.setAttribute('d', rects);
    path.setAttribute('fill', '#000');
    svg.appendChild(path);
    if (opts.show_text !== false) {
      const t = doc.createElementNS(NS, 'text');
      t.setAttribute('x', String(totalModules / 2));
      t.setAttribute('y', '43');
      t.setAttribute('text-anchor', 'middle');
      t.setAttribute('font-family', 'monospace');
      t.setAttribute('font-size', '8.5');
      t.textContent = enc.text;
      svg.appendChild(t);
    }
    container.appendChild(svg);
    return enc;
  }

  // ---------------- QR Code (Byte mode, ECC-L, versions 1-10) ----------------
  const QR_EC_L = [
    // ver: [ecCodewordsPerBlock, numBlocks] for Level L
    null, [7, 1], [10, 1], [15, 1], [20, 1], [26, 1], [18, 2], [20, 2], [24, 2], [30, 2], [18, 4],
  ];
  const QR_TOTAL_CODEWORDS = [
    0, 26, 44, 70, 100, 134, 172, 196, 242, 292, 346,
  ];
  const QR_ALIGN_POS = [
    null, [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50],
  ];

  const EXP = new Uint8Array(512);
  const LOG = new Uint8Array(256);
  (function initGF() {
    let x = 1;
    for (let i = 0; i < 255; i++) {
      EXP[i] = x; LOG[x] = i;
      x <<= 1;
      if (x & 0x100) x ^= 0x11d;
    }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
  })();

  function gfMul(a, b) { return a === 0 || b === 0 ? 0 : EXP[LOG[a] + LOG[b]]; }

  function rsDivisor(degree) {
    // Build in ascending order then return coefficients in DESCENDING degree order
    // [coef of x^(degree-1), ..., coef of x^0] (monic x^degree coefficient omitted).
    let poly = [1];
    for (let i = 0; i < degree; i++) {
      const next = new Array(poly.length + 1).fill(0);
      for (let j = 0; j < poly.length; j++) {
        next[j] ^= gfMul(poly[j], EXP[i]);
        next[j + 1] ^= poly[j];
      }
      poly = next;
    }
    const desc = [];
    for (let k = degree - 1; k >= 0; k--) desc.push(poly[k]);
    return desc;
  }

  function rsRemainder(data, degree) {
    const div = rsDivisor(degree);
    const rem = new Array(degree).fill(0);
    for (const b of data) {
      const factor = b ^ rem.shift();
      rem.push(0);
      for (let i = 0; i < degree; i++) rem[i] ^= gfMul(div[i], factor);
    }
    return rem;
  }

  function utf8Bytes(str) {
    const out = [];
    for (let i = 0; i < str.length; i++) {
      let cp = str.codePointAt(i);
      if (cp > 0xffff) i++;
      if (cp < 0x80) out.push(cp);
      else if (cp < 0x800) out.push(0xc0 | (cp >> 6), 0x80 | (cp & 0x3f));
      else if (cp < 0x10000) out.push(0xe0 | (cp >> 12), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
      else out.push(0xf0 | (cp >> 18), 0x80 | ((cp >> 12) & 0x3f), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
    }
    return out;
  }

  function qrMatrix(text) {
    const s = String(text == null ? '' : text).trim();
    if (!s) throw new Error('二维码内容为空');
    if (s.length > 200) throw new Error('二维码内容过长（最多 200 字符）');
    const bytes = utf8Bytes(s);
    let ver = 0;
    for (let v = 1; v <= 10; v++) {
      const totalData = QR_TOTAL_CODEWORDS[v] - QR_EC_L[v][0] * QR_EC_L[v][1];
      const cap = Math.floor((totalData * 8 - 4 - (v <= 9 ? 8 : 16)) / 8);
      if (bytes.length <= cap) { ver = v; break; }
    }
    if (!ver) throw new Error('二维码内容超出本地编码器容量（版本 ≤10，Level L）');

    const [ecPerBlock, numBlocks] = QR_EC_L[ver];
    const totalData = QR_TOTAL_CODEWORDS[ver] - ecPerBlock * numBlocks;
    const bits = [];
    const pushBits = (val, len) => { for (let b = len - 1; b >= 0; b--) bits.push((val >>> b) & 1); };
    pushBits(4, 4); // byte mode
    pushBits(bytes.length, ver <= 9 ? 8 : 16);
    for (const b of bytes) pushBits(b, 8);
    for (let i = 0; i < 4 && bits.length < totalData * 8; i++) bits.push(0);
    while (bits.length % 8) bits.push(0);
    const data = [];
    for (let i = 0; i < bits.length; i += 8) {
      let v = 0;
      for (let j = 0; j < 8; j++) v = (v << 1) | bits[i + j];
      data.push(v);
    }
    for (let pad = 0xec; data.length < totalData; pad ^= 0xec ^ 0xfd) data.push(pad);

    // Split into blocks (short blocks first per QR spec)
    const blocks = [];
    const rawPerBlock = Math.floor(QR_TOTAL_CODEWORDS[ver] / numBlocks) - ecPerBlock;
    const numShort = numBlocks - (QR_TOTAL_CODEWORDS[ver] % numBlocks);
    let pos = 0;
    for (let b = 0; b < numBlocks; b++) {
      const len = rawPerBlock + (b < numShort ? 0 : 1);
      const slice = data.slice(pos, pos + len);
      pos += len;
      blocks.push({ data: slice, ec: rsRemainder(slice, ecPerBlock) });
    }
    const finalBytes = [];
    const maxDataLen = Math.max(...blocks.map(b => b.data.length));
    for (let i = 0; i < maxDataLen; i++) {
      for (const bl of blocks) if (i < bl.data.length) finalBytes.push(bl.data[i]);
    }
    for (let i = 0; i < ecPerBlock; i++) {
      for (const bl of blocks) finalBytes.push(bl.ec[i]);
    }

    const size = 17 + 4 * ver;
    const grid = Array.from({ length: size }, () => new Int8Array(size).fill(-1));
    const isFunc = Array.from({ length: size }, () => new Uint8Array(size));

    const setFunc = (r, c, val) => {
      if (r >= 0 && r < size && c >= 0 && c < size) {
        grid[r][c] = val ? 1 : 0;
        isFunc[r][c] = 1;
      }
    };
    const finder = (r0, c0) => {
      for (let dr = -1; dr <= 7; dr++) {
        for (let dc = -1; dc <= 7; dc++) {
          const dist = Math.max(Math.abs(dr - 3), Math.abs(dc - 3));
          setFunc(r0 + dr, c0 + dc, dist !== 2 && dist !== 4 ? 1 : 0);
        }
      }
    };
    finder(0, 0);
    finder(0, size - 7);
    finder(size - 7, 0);

    for (let i = 8; i < size - 8; i++) {
      setFunc(6, i, i % 2 === 0 ? 1 : 0);
      setFunc(i, 6, i % 2 === 0 ? 1 : 0);
    }
    for (const r of QR_ALIGN_POS[ver]) {
      for (const c of QR_ALIGN_POS[ver]) {
        if ((r === 6 && c === 6) || (r === 6 && c === size - 7) || (r === size - 7 && c === 6)) continue;
        for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++) {
          setFunc(r + dr, c + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1 ? 1 : 0);
        }
      }
    }
    // Reserve format info cells + dark module
    const drawFormat = (mask) => {
      const data5 = (1 << 3) | mask; // ECC L = 01 -> 0b01 << 3 = 8
      let rem = data5;
      for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >> 9) * 0x537);
      const bits15 = ((data5 << 10) | rem) ^ 0x5412;
      const bit = (i) => ((bits15 >>> i) & 1) ? 1 : 0; // i=0 is LSB
      // Standard ISO 18004 positions; setFunc(row, col, val) -> (row = y, col = x).
      // First copy: column 8 (rows 0..5, 7, 8) then row 8 (cols 7, 5..0)
      for (let i = 0; i <= 5; i++) setFunc(i, 8, bit(i));
      setFunc(7, 8, bit(6));
      setFunc(8, 8, bit(7));
      setFunc(8, 7, bit(8));
      for (let i = 9; i < 15; i++) setFunc(8, 14 - i, bit(i));
      // Second copy: row 8 (cols size-1 down to size-8) then column 8 (rows size-7 up to size-1)
      for (let i = 0; i < 8; i++) setFunc(8, size - 1 - i, bit(i));
      for (let i = 8; i < 15; i++) setFunc(size - 15 + i, 8, bit(i));
      setFunc(size - 8, 8, 1); // Always-dark module at row size-8 (4*ver+9), col 8
    };
    const drawVersion = () => {
      if (ver < 7) return;
      let rem = ver;
      for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >> 11) * 0x1F25);
      const bits18 = (ver << 12) | rem;
      for (let i = 0; i < 18; i++) {
        const b = (bits18 >>> i) & 1;
        const a = size - 11 + (i % 3);
        const c = Math.floor(i / 3);
        setFunc(a, c, b);
        setFunc(c, a, b);
      }
    };
    drawFormat(0);
    drawVersion();

    // Place codewords
    const allBits = [];
    for (const b of finalBytes) for (let j = 7; j >= 0; j--) allBits.push((b >>> j) & 1);
    let bitIdx = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < size; vert++) {
        for (let j = 0; j < 2; j++) {
          const c = right - j;
          const upward = ((right + 1) & 2) === 0;
          const r = upward ? size - 1 - vert : vert;
          if (!isFunc[r][c]) {
            grid[r][c] = bitIdx < allBits.length ? allBits[bitIdx++] : 0;
          }
        }
      }
    }

    const maskFns = [
      (r, c) => (r + c) % 2 === 0,
      (r) => r % 2 === 0,
      (r, c) => c % 3 === 0,
      (r, c) => (r + c) % 3 === 0,
      (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
      (r, c) => ((r * c) % 2) + ((r * c) % 3) === 0,
      (r, c) => (((r * c) % 2) + ((r * c) % 3)) % 2 === 0,
      (r, c) => (((r + c) % 2) + ((r * c) % 3)) % 2 === 0,
    ];

    const applyMask = (m) => {
      for (let r = 0; r < size; r++) for (let c = 0; c < size; c++) {
        if (!isFunc[r][c] && maskFns[m](r, c)) grid[r][c] ^= 1;
      }
    };
    const penalty = () => {
      let score = 0;
      // Runs in rows & cols
      for (let r = 0; r < size; r++) {
        let run = 1, last = grid[r][0];
        for (let c = 1; c < size; c++) {
          if (grid[r][c] === last) { run++; if (run === 5) score += 3; else if (run > 5) score++; }
          else { run = 1; last = grid[r][c]; }
        }
      }
      for (let c = 0; c < size; c++) {
        let run = 1, last = grid[0][c];
        for (let r = 1; r < size; r++) {
          if (grid[r][c] === last) { run++; if (run === 5) score += 3; else if (run > 5) score++; }
          else { run = 1; last = grid[r][c]; }
        }
      }
      // 2x2 blocks
      for (let r = 0; r < size - 1; r++) for (let c = 0; c < size - 1; c++) {
        const v = grid[r][c];
        if (v === grid[r][c + 1] && v === grid[r + 1][c] && v === grid[r + 1][c + 1]) score += 3;
      }
      // Finder-like patterns 1:1:3:1:1 with 4-module light area
      const p1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0];
      const p2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1];
      for (let r = 0; r < size; r++) for (let c = 0; c <= size - 11; c++) {
        let m1 = true, m2 = true;
        for (let k = 0; k < 11; k++) {
          if (grid[r][c + k] !== p1[k]) m1 = false;
          if (grid[r][c + k] !== p2[k]) m2 = false;
        }
        if (m1) score += 40;
        if (m2) score += 40;
      }
      // Balance dark modules
      let dark = 0;
      for (let r = 0; r < size; r++) for (let c = 0; c < size; c++) dark += grid[r][c];
      const pct = (dark * 100) / (size * size);
      score += Math.floor(Math.abs(pct - 50) / 5) * 10;
      return score;
    };

    let bestMask = 0, bestScore = Infinity;
    for (let m = 0; m < 8; m++) {
      applyMask(m);
      drawFormat(m);
      const sc = penalty();
      if (sc < bestScore) { bestScore = sc; bestMask = m; }
      applyMask(m); // XOR undo
    }
    applyMask(bestMask);
    drawFormat(bestMask);
    return { size, grid, version: ver, mask: bestMask, text: s };
  }

  function drawQr(container, text) {
    const qr = qrMatrix(text);
    const quiet = 4; // 4 modules quiet zone
    const dim = qr.size + quiet * 2;
    const doc = container.ownerDocument;
    const NS = 'http://www.w3.org/2000/svg';
    const svg = doc.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + dim + ' ' + dim);
    svg.setAttribute('preserveAspectRatio', 'xMidYMid meet');
    svg.setAttribute('shape-rendering', 'crispEdges');
    svg.style.display = 'block';
    svg.style.width = '100%';
    svg.style.height = '100%';
    svg.setAttribute('data-qr-version', String(qr.version));
    svg.setAttribute('data-qr-mask', String(qr.mask));
    const bg = doc.createElementNS(NS, 'rect');
    bg.setAttribute('width', String(dim)); bg.setAttribute('height', String(dim)); bg.setAttribute('fill', '#fff');
    svg.appendChild(bg);
    let d = '';
    for (let r = 0; r < qr.size; r++) {
      let runStart = -1;
      for (let c = 0; c <= qr.size; c++) {
        const dark = c < qr.size && qr.grid[r][c] === 1;
        if (dark && runStart < 0) runStart = c;
        if (!dark && runStart >= 0) {
          d += 'M' + (runStart + quiet) + ' ' + (r + quiet) + 'h' + (c - runStart) + 'v1h-' + (c - runStart) + 'z';
          runStart = -1;
        }
      }
    }
    const p = doc.createElementNS(NS, 'path');
    p.setAttribute('d', d);
    p.setAttribute('fill', '#000');
    svg.appendChild(p);
    container.appendChild(svg);
    return qr;
  }

  const api = { code128, drawCode128, qrMatrix, drawQr };
  global.DajuPrintBarcode = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
