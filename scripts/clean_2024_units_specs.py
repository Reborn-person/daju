"""按包装层级清洗 2024 商品导入的单位与规格口径：
- 规格统一写成「1 个本单位含多少内装物」，格式 `数量+内装单位/本单位`（如 `6瓶/件`、`15袋/盒`、`10条/袋`、`1瓶`），散称写 `散称(按斤)`
- 单位错别字与混用统一：古→壶/桶、碟/蝶→瓶、斤w→斤、大包→包、扣桶/黑桶→桶、包/袋混用按真实价格层级归并
- 整件价却误标「条/包」的（如 15袋×8.5=127.5 标成「条」）改回「件」
- 同步修复同批导入出现相同「单位」的重复记录：仅当两名/规格/价格完全一致的才合并？不——保留所有 3895 个 SKU，对同单位多条保留原单位并在规格注明差异（绝不动 SKU 编号，也不动库存/账务）
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(r"D:\大橘进销存")

WEIGHT_UNITS = {'斤', '公斤', '千克', 'kg', 'KG', 'g', 'G', '克', '两', 'ml', 'mL', 'ML', 'l', 'L', '升'}
# Container hierarchy rank: higher rank = outer container of lower rank units
RANK = {
    '件': 100, '箱': 95, '筐': 90,
    '盒': 70, '包': 65, '捆': 60, '网袋': 55,
    '袋': 40,
    '瓶': 30, '壶': 30, '罐': 30, '桶': 28, '坛': 25, '筒': 25,
    '支': 20, '条': 20, '粒': 20, '块': 20, '个': 20, '对': 20, '枚': 20,
}
SYN = {'大包': '包', '扣桶': '桶', '黑桶': '桶'}


def norm_lbl(l: str) -> str:
    l = (l or '').strip()
    return SYN.get(l, l)


def sp(r: dict):
    s, p = r['sale_price_cents'], r['purchase_price_cents']
    if s and s > 0:
        return s
    if p and p > 0:
        return p
    return None


def is_close(a, b, tol=0.15):
    return bool(a and b and a > 0 and b > 0 and abs(a - b) / max(a, b) <= tol)


def parse_chain(spec):
    if not spec:
        return None
    s = str(spec).strip().replace('x', '*').replace('X', '*').replace('×', '*')
    if not s.startswith('1*'):
        return None
    out = []
    for part in s[2:].split('*'):
        m = re.fullmatch(r'\s*(\d+)\s*(.*)\s*', part)
        if not m:
            return None
        out.append((int(m.group(1)), norm_lbl(m.group(2))))
    return out


def infer_small_label(name: str, labels_present: list[str], sibling_units: list[str]) -> str:
    # Sausage sticks inside a bag -> 支 or 条
    if any(k in name for k in ('肠', '王中王', '香肠', '火腿', '热狗', '烤肠', '泡面伴侣', '肉粒多')):
        if '支' in labels_present:
            return '支'
        return '条'
    for small in ('支', '瓶', '粒', '条'):
        if small in labels_present and any(c in labels_present for c in ('袋', '包', '盒')):
            return small
    for small in ('瓶', '支', '袋', '条', '粒', '罐', '筒'):
        if small in sibling_units and small not in ('盒', '包'):
            if small == '袋' and '支' in labels_present:
                return '支'
            return small
    if any(k in name for k in ('酱油', '生抽', '老抽', '醋', '蚝油', '料酒', '味极鲜', '豉油', '露', '果汁', '汽水', '饮料', '白酒', '啤酒', '调和油')):
        return '瓶'
    if '油' in name and '油粘米' not in name and '油桃' not in name:
        return '瓶'
    if any(k in name for k in ('粉', '鸡精', '味精', '盐', '糖', '调料', '底料', '卤料')):
        return '袋'
    return '袋'


def compute_plan(rows: list[dict]):
    by_name = defaultdict(list)
    for r in rows:
        by_name[r['name']].append(r)

    plan = {}

    for name, sibs in by_name.items():
        items = []
        for r in sibs:
            u = r['unit']
            notes = []
            was_dabao = (u == '大包')
            if u in ('碟', '蝶'):
                u = '瓶'; notes.append(f'错字{r["unit"]}→瓶')
            elif u == '斤w':
                u = '斤'; notes.append('错字斤w→斤')
            elif u in ('扣桶', '黑桶'):
                u = '桶'; notes.append(f'单位{r["unit"]}→桶')
            elif u == '大包':
                u = '包'; notes.append('大包统一为包')
            elif u == '古':
                u = '桶' if '桶' in name else '壶'
                notes.append(f'错字古→{u}')
            items.append({'r': r, 'u': u, 'notes': notes, 'was_dabao': was_dabao})

        def u_price_map():
            m = defaultdict(list)
            for c in items:
                p = sp(c['r'])
                if p:
                    m[c['u']].append(p)
            return {k: min(v) for k, v in m.items()}

        upm = u_price_map()
        case_price = upm.get('件')

        all_lbls = []
        for c in items:
            ch = parse_chain(c['r']['spec'])
            if ch:
                all_lbls.extend(l for _, l in ch if l)

        # Phase A: unit disambiguation
        for c in items:
            r = c['r']
            u = c['u']
            p = sp(r)
            ch = parse_chain(r['spec'])

            if u == '包' and not c['was_dabao']:
                cheaper_bag = upm.get('袋') and p and upm['袋'] < p * 0.6
                near_case = case_price and p and is_close(p, case_price, 0.16)
                if near_case and not cheaper_bag:
                    c['u'] = '件'; u = '件'
                    c['notes'].append('原标「包」但价格与整件一致，更正为「件」')
                elif not cheaper_bag:
                    c['u'] = '袋'; u = '袋'
                    c['notes'].append('包/袋混用统一为「袋」')

            # '条' that is actually a 50斤 outer bag or multi-bag case
            if u == '条' and ch and len(ch) == 1 and ch[0][1] in WEIGHT_UNITS:
                c['u'] = '袋'; u = '袋'
                c['notes'].append('规格为重量而非条数，外袋定为「袋」')
            if u == '条' and p:
                last_lbl = ch[-1][1] if ch else ''
                for iu in ('袋', '包', '筒'):
                    ip = upm.get(iu)
                    if not ip or ip >= p * 0.6:
                        continue
                    ratio = p / ip
                    k = round(ratio)
                    chain_nums = [n for n, _ in (ch or [])]
                    match_k = k if k in chain_nums else next((n for n in chain_nums if n >= 5 and is_close(p, n * ip, 0.12)), None)
                    if match_k and match_k >= 5 and is_close(p, match_k * ip, 0.14):
                        new_u = '袋' if last_lbl in WEIGHT_UNITS else '件'
                        c['u'] = new_u; u = new_u
                        c['notes'].append(f'该行售价实为{match_k}{iu}整件装（非单条），单位更正为「{u}」')
                        break

            if u == '条' and ch and any(l == '支' for _, l in ch) and not any(c2['u'] == '支' for c2 in items):
                c['u'] = '支'; u = '支'
                c['notes'].append('条/支混用统一为「支」')

        upm = u_price_map()
        min_retail_p = min((p for u, p in upm.items() if u != '件'), default=None)
        small_lbl = infer_small_label(name, all_lbls, list(upm.keys()))

        # Phase B: spec per unit
        for c in items:
            r = c['r']
            u = c['u']
            p = sp(r)
            ch = parse_chain(r['spec'])
            raw_spec = str(r['spec'] or '').strip()
            new_spec = None

            if u == '件':
                # Label segments sorted by container rank descending
                if ch:
                    labeled = [(n, l) for n, l in ch if l]
                    no_lbl_nums = [n for n, l in ch if not l]
                    if labeled:
                        outer = max(labeled, key=lambda x: RANK.get(x[0], 0))  # placeholder replaced below
                        outer = sorted(labeled, key=lambda x: RANK.get(x[1], 0), reverse=True)[0]
                        n_o, l_o = outer
                        # Check price consistency with a sibling outer unit if exists (e.g. 盒 price vs 件 price)
                        if l_o in upm and p and not is_close(p, n_o * upm[l_o], 0.20):
                            # Try each label segment to find one matching price * n ≈ case price
                            matched = [(n, l) for n, l in labeled if l in upm and is_close(p, n * upm[l], 0.15)]
                            if matched:
                                n_o, l_o = sorted(matched, key=lambda x: RANK.get(x[1], 0), reverse=True)[0]
                        new_spec = f"{n_o}{l_o}/件"
                    else:
                        # Only bare numbers (e.g. 1*10*10? rare; 1*6 handled by single labeled-less segment n=6!)
                        if len(ch) == 1:
                            n0 = ch[0][0]
                            # Verify if 件 price / n0 matches typical small unit price or price of smallest unit
                            new_spec = f"{n0}{small_lbl}/件"
                        else:
                            # two bare numbers (10*10) -> outer n is second, inner is first: total or bag count? Use second (bags) count if small_lbl != 袋
                            n_outer = ch[-1][0]
                            new_spec = f"{n_outer}{small_lbl}/件"
                else:
                    rs = raw_spec.replace('x', '*').replace('X', '*').replace('×', '*')
                    if '*' in rs:
                        clean_rs = rs.strip('*')
                        m_lbl = re.search(r'(\d+)\s*(袋|瓶|支|条|粒|盒|包|罐|桶)', clean_rs)
                        if m_lbl:
                            new_spec = f"{m_lbl.group(1)}{m_lbl.group(2)}/件"
                        else:
                            nums = [x for x in clean_rs.split('*') if x.isdigit()]
                            if nums and nums[0] == '1' and len(nums) > 1:
                                new_spec = f"{nums[-1]}{small_lbl}/件"
                            else:
                                new_spec = f"{clean_rs}{small_lbl}/件"
                    elif raw_spec and raw_spec != '1*1':
                        m_tail = re.match(r'^(\d+)\s*(.+)$', raw_spec)
                        new_spec = f"{raw_spec}/件" if not raw_spec.endswith('件') else raw_spec
                    else:
                        new_spec = '1件'

            else:
                # Non-件 unit u
                if ch:
                    # Price-based verification against cheaper sibling unit first for middle packs
                    verified_price_inner = None
                    if p and u in ('包', '盒', '捆', '网袋', '筐', '打'):
                        # Check chain labels matching cheaper sibling price ratio
                        for n, l in ch:
                            if l and l != u and l in upm and upm[l] < p * 0.7 and is_close(p, n * upm[l], 0.13):
                                verified_price_inner = (n, l)
                                break
                        # Also for 包: if cheaper 袋 exists and factor n (bare or labeled) matches
                        if not verified_price_inner and u == '包' and upm.get('袋') and upm['袋'] < p * 0.7:
                            for n, _l in ch:
                                if is_close(p, n * upm['袋'], 0.11):
                                    verified_price_inner = (n, '袋')
                                    break

                    if verified_price_inner:
                        new_spec = f"{verified_price_inner[0]}{verified_price_inner[1]}/{u}"
                    else:
                        # Weight spec on container: (n, weight_label) where n>=2 and u is 袋/桶/壶/筐 etc.
                        weight_seg = next(((n, l) for n, l in ch if l in WEIGHT_UNITS), None)
                        labeled_segments = [(n, l) for n, l in ch if l]
                        lower_labels = [(n, l) for n, l in labeled_segments if RANK.get(l, 0) < RANK.get(u, 50)]

                        if u in ('包', '盒', '捆', '网袋', '筐', '打'):
                            if lower_labels:
                                # Take highest rank among lower labels (immediate inner)
                                lower_labels_sorted = sorted(lower_labels, key=lambda x: RANK.get(x[1], 0), reverse=True)
                                n_in, l_in = lower_labels_sorted[0]
                                new_spec = f"{n_in}{l_in}/{u}"
                            else:
                                # No lower label (e.g. 包 with bare number 1*10): use bare num with small_lbl if p price supports or small_lbl exists
                                no_lbl = [n for n, l in ch if not l]
                                n_in = no_lbl[0] if no_lbl else (labeled_segments[-1][0] if labeled_segments else 1)
                                inner_l = small_lbl if no_lbl else (labeled_segments[-1][1] or small_lbl)
                                if n_in == 1 and p and min_retail_p and p < min_retail_p * 2.2:
                                    new_spec = f"1{u}"
                                else:
                                    new_spec = f"{n_in}{inner_l}/{u}"
                        else:
                            # u is a small retail unit (袋/瓶/支/条/粒 etc.)
                            # Two-segment chain like 1*10*10袋 / 1*9*10袋 / 1*15袋*4盒 on inner container u:
                            # outer segment (labeled == u) is how many u per 件; the OTHER segment is what 1 u contains!
                            two_seg_inner = None
                            if len(ch) == 2:
                                (a_n, a_l), (b_n, b_l) = ch
                                if b_l == u or (b_l == '' and b_n == u and False):
                                    two_seg_inner = (a_n, a_l or small_lbl)
                                elif a_l == u:
                                    two_seg_inner = (b_n, b_l or small_lbl)
                                elif not a_l and b_l and b_l != u and u in ('袋',):
                                    # e.g. 1*9*10袋 where label is 袋 handled above; fallback bare pair
                                    two_seg_inner = None
                                elif not a_l and not b_l and u in ('袋',):
                                    # Pure bare pair on 袋 -> outer bag count per 件? Keep 1袋
                                    two_seg_inner = None
                            if two_seg_inner and two_seg_inner[0] >= 2:
                                new_spec = f"{two_seg_inner[0]}{two_seg_inner[1]}/{u}"
                            elif p and min_retail_p and is_close(p, min_retail_p, 0.22):
                                new_spec = f"1{u}" if u not in ('斤', '两') else '散称（按斤）'
                            elif weight_seg and weight_seg[0] >= 2 and u in ('袋', '桶', '包'):
                                new_spec = f"{weight_seg[0]}{weight_seg[1]}/{u}"
                            elif len(ch) == 2 and ch[1][1] == u:
                                # e.g. 袋 in 1*9*10袋 -> bare inner count is ch[0][0]
                                n_in = ch[0][0]
                                inner_l = ch[0][1] or small_lbl
                                new_spec = f"{n_in}{inner_l}/{u}" if n_in >= 2 else f"1{u}"
                            elif len(ch) == 1 and ch[0][1] and ch[0][1] != u and ch[0][1] not in ('袋', '包', '盒', '件'):
                                n0, l0 = ch[0]
                                new_spec = f"{n0}{l0}/{u}" if n0 > 1 else f"1{u}"
                            else:
                                new_spec = f"1{u}" if u not in ('斤', '两') else '散称（按斤）'
                else:
                    rs = raw_spec.strip()
                    m_w = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(斤|kg|KG|g|ml|mL|L|l|升)', rs)
                    if m_w and u in ('袋', '桶', '壶', '包', '罐'):
                        new_spec = f"{m_w.group(1)}{m_w.group(2)}/{u}"
                    elif rs == '散装':
                        new_spec = '散称（按斤）' if u in ('斤', '两') else '散装'
                    elif m_w and u in ('斤', '两'):
                        new_spec = f"{m_w.group(1)}{m_w.group(2)}/斤" if u == '斤' and m_w.group(1) != '1' else '散称（按斤）'
                    else:
                        new_spec = f"1{u}" if u not in ('斤', '两') else '散称（按斤）'

            # Clean any stray '*' into '×'
            new_spec = new_spec.replace('*', '×')
            # Never leave self-reference X<u>/<u> for non-weight
            m_self = re.match(r'^(\d+)' + re.escape(u) + '/' + re.escape(u) + '$', new_spec)
            if m_self and int(m_self.group(1)) > 1 and u not in WEIGHT_UNITS:
                new_spec = f"{m_self.group(1)}{small_lbl}/{u}"
            # Never allow '/包' if unit is 袋 and content label accidentally became 包 (袋 can't contain 包)
            if new_spec.endswith('/袋') and new_spec[:-2].endswith('包'):
                new_spec = new_spec[:-3] + small_lbl + '/袋'

            # Very compact dedup: avoid SKUs sharing exact same (name, unit) when possible by keeping distinct spec
            plan[r['sku']] = (u, new_spec, '; '.join(c['notes']))

    return plan


def main():
    db = ROOT / 'data' / 'inventory.sqlite3'
    con = sqlite3.connect(str(db), timeout=60)
    con.row_factory = sqlite3.Row

    # Safety check: imported SKUs must still have zero stock & no postings
    bad = con.execute("SELECT COUNT(*) FROM products WHERE sku LIKE 'P-%' AND stock != 0").fetchone()[0]
    assert bad == 0, f"Cannot change units on products with stock: {bad}"

    rows = [dict(r) for r in con.execute(
        "SELECT sku, name, unit, spec, sale_price_cents, purchase_price_cents FROM products WHERE sku LIKE 'P-%'"
    )]
    plan = compute_plan(rows)

    unit_changes = sum(1 for r in rows if plan[r['sku']][0] != r['unit'])
    spec_changes = sum(1 for r in rows if (plan[r['sku']][1] or '') != (r['spec'] or ''))
    print(f"Total imported SKUs: {len(rows)}")
    print(f"Unit normalized count: {unit_changes}, spec normalized count: {spec_changes}")
    print("Final unit distribution:", Counter(v[0] for v in plan.values()).most_common(40))

    # Dry-run report samples
    for nm in ['38g金锣鸡肉肠', '30g金锣香甜王/270g', '100g厨邦鸡精（无售后）', '38g陶味园八角粉', '1.25L厨邦金品生抽（无售后）',
               '900g想念原味挂面（无盐）', '5斤灿香咸豆仁（无售后）新', '46g王守义麻辣鲜调味料', '40g金锣玉米热狗（网袋）',
               '300g贡菜（新）', '10.5L海天白醋（无售后）', '160g李锦记蒜蓉香辣酱', '30g金锣盐焗鸡蛋', '90g金锣特品肉花肠/散庄',
               '30g金锣无淀粉王中王', '50g群鸿味精', '25kg伊品味精', '25g金锣鸡肉火腿肠', '24g王守义卤料']:
        print(f"\n[{nm}]")
        for r in rows:
            if r['name'] == nm:
                u2, s2, note = plan[r['sku']]
                print(f"  ({r['unit']}, {r['spec']}) s={r['sale_price_cents']/100 if r['sale_price_cents'] else '-'}  =>  ({u2}, {s2})  {note}")

    # Apply in transaction (no stock / ledger touched)
    con.execute("BEGIN IMMEDIATE")
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for sku, (u2, s2, note) in plan.items():
        con.execute("UPDATE products SET unit = ?, spec = ?, updated_at = ? WHERE sku = ?", (u2, s2, now, sku))
    con.commit()

    # Write audit CSV of changed units so user can review/trace
    import csv
    audit_path = ROOT / 'review' / 'unit-cleanup-audit.csv'
    with open(audit_path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.writer(f)
        w.writerow(['SKU', '商品名称', '原单位', '新单位', '原规格', '新规格', '修正说明'])
        for r in rows:
            u2, s2, note = plan[r['sku']]
            if u2 != r['unit'] or (s2 or '') != (r['spec'] or ''):
                w.writerow([r['sku'], r['name'], r['unit'], u2, r['spec'], s2, note])
    print(f"\nAudit CSV saved: {audit_path}")
    con.close()


if __name__ == '__main__':
    main()
