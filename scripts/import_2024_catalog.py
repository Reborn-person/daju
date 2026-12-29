"""一次性导入 资料2024-商品整理与复核.xlsx 商品总表：
- 库存全部为 0，不生成任何进货单据或库存流水
- 225 个正式品牌写入品牌档案（brand_brands + brand_aliases）并关联 brand_id
- 「待确认」品牌不建品牌档案，保持 brand_id = NULL（未分配品牌）
- 大类 / 子类 / 规格 / 条码 / 参考价完整导入，参考价 0 视为未填（存 NULL）
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import openpyxl

ROOT = Path(r"D:\大橘进销存")
sys.path.insert(0, str(ROOT))
from inventory.brands.integration import brand_key  # noqa: E402

EXCEL_PATH = ROOT / "资料2024-商品整理与复核.xlsx"
CURRENT_LIVE_DB = Path(r"C:\Users\Admin\AppData\Local\Temp\daju-manual-test-20261226-212159.sqlite3")
FIXED_DB = ROOT / "data" / "demo.sqlite3"
BACKUP_DIR = ROOT / "data" / "backups" / f"before-2024-import-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

BRAND_BLACKLIST = {"", "待确认", "未识别", "其它类", "其他类", "其他", "其它", "未分类", "无品牌", "无", "未知", "none", "null", "-"}


def cents_or_none(v):
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
        if not d.is_finite() or d <= 0:
            return None
        return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except Exception:
        return None


def clean_barcode(v):
    s = "" if v is None else str(v).strip()
    s = re.sub(r"\.0$", "", s)
    return s if re.fullmatch(r"[0-9]{8,14}", s) else ""


def infer_spec_if_missing(name: str) -> str:
    """Only extract an explicit weight/volume token already present in the product name."""
    m = re.search(r"(\d+(?:\.\d+)?\s*(?:kg|KG|Kg|g|G|ml|mL|ML|l|L|升|公斤|千克|克|斤|两))", name)
    if m:
        return m.group(1).replace(" ", "")
    return ""


def main():
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    print("1. Backing up databases to", BACKUP_DIR)
    # Backup current live DB (sqlite online backup to handle WAL cleanly)
    if CURRENT_LIVE_DB.exists():
        src = sqlite3.connect(str(CURRENT_LIVE_DB), timeout=30)
        dst = sqlite3.connect(str(BACKUP_DIR / "live-8765-before-import.sqlite3"))
        src.backup(dst)
        dst.close()
        src.close()
    if FIXED_DB.exists():
        src = sqlite3.connect(str(FIXED_DB), timeout=30)
        dst = sqlite3.connect(str(BACKUP_DIR / "data-demo-before-import.sqlite3"))
        src.backup(dst)
        dst.close()
        src.close()

    # 2. Use current live DB as base (keeps user's accounts, documents, settings, drafts) -> copy to FIXED_DB
    base_db = CURRENT_LIVE_DB if CURRENT_LIVE_DB.exists() else FIXED_DB
    print("2. Building fixed ledger from", base_db, "->", FIXED_DB)
    src = sqlite3.connect(str(base_db), timeout=30)
    dst = sqlite3.connect(str(FIXED_DB), timeout=30)
    src.backup(dst)
    dst.close()
    src.close()

    # 3. Read Excel 商品总表
    print("3. Reading Excel 商品总表...")
    wb = openpyxl.load_workbook(EXCEL_PATH, data_only=True, read_only=True)
    ws = wb["商品总表"]
    it = ws.iter_rows(values_only=True)
    next(it); next(it); next(it)
    hdr_row = next(it)[1:]
    items = []
    seen_sku = set()
    for r in it:
        vals = r[1:1 + len(hdr_row)]
        d = dict(zip(hdr_row, vals))
        if not d.get("商品名称") or not d.get("稳定 SKU"):
            continue
        sku = str(d["稳定 SKU"]).strip()
        if sku in seen_sku:
            continue
        seen_sku.add(sku)
        items.append(d)
    print(f"   Loaded {len(items)} unique SKUs from Excel")

    con = sqlite3.connect(str(FIXED_DB), timeout=60)
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("BEGIN IMMEDIATE")

    now = datetime.now(timezone.utc).isoformat()

    # 4. Create brand records for the 225 real brands (non-blacklisted)
    existing_brands = {r[0]: (r[1], r[2]) for r in con.execute("SELECT name_key, id, name FROM brand_brands")}
    brand_groups: dict[str, list[dict]] = defaultdict(list)
    for d in items:
        b = str(d.get("品牌归属") or "").strip()
        if brand_key(b) and b not in BRAND_BLACKLIST and brand_key(b) not in BRAND_BLACKLIST:
            brand_groups[b].append(d)

    max_seq_row = con.execute("SELECT value FROM brand_meta WHERE key='code_seq'").fetchone()
    code_seq = int(max_seq_row[0]) if max_seq_row else 1

    brand_id_by_name: dict[str, str] = {}
    brands_created = 0
    for bname in sorted(brand_groups.keys(), key=lambda k: (-len(brand_groups[k]), k)):
        nk = brand_key(bname)
        if nk in existing_brands:
            bid = existing_brands[nk][0]
        else:
            bid = "brand_" + uuid.uuid4().hex[:16]
            code = f"B{code_seq:04d}"
            code_seq += 1
            cats = sorted({str(x.get("大类") or "").strip() for x in brand_groups[bname] if x.get("大类")})
            note = "主营品类：" + "、".join(cats[:6])
            con.execute(
                "INSERT INTO brand_brands (id, code, name, name_key, note, active, merged_into, revision, created_at, updated_at) "
                "VALUES (?,?,?,?,?,1,NULL,1,?,?)",
                (bid, code, bname, nk, note, now, now),
            )
            con.execute("INSERT OR IGNORE INTO brand_aliases (alias_key, brand_id, alias) VALUES (?,?,?)", (nk, bid, bname))
            brands_created += 1
        brand_id_by_name[bname] = bid

    con.execute(
        "INSERT INTO brand_meta (key, value) VALUES ('code_seq', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(code_seq),),
    )

    # 5. Insert products (stock = 0, skip SKU collision with existing non-P SKUs gracefully)
    inserted = 0
    updated = 0
    brand_linked = 0
    spec_filled = 0
    existing_skus = {r[0] for r in con.execute("SELECT sku FROM products")}

    for d in items:
        sku = str(d["稳定 SKU"]).strip()
        name = str(d["商品名称"]).strip()[:200]
        unit = str(d.get("单位") or "件").strip()[:20]
        bname_raw = str(d.get("品牌归属") or "").strip()
        bid = brand_id_by_name.get(bname_raw) if bname_raw not in BRAND_BLACKLIST else None
        brand_name = bname_raw if (bid is not None) else ("待确认" if bname_raw == "待确认" else (bname_raw or None))
        cat = str(d.get("大类") or "").strip()[:80] or "其他食品"
        subcat = str(d.get("子类") or "").strip()[:80] or None
        spec = str(d.get("规格") or "").strip()[:80]
        if not spec:
            spec = infer_spec_if_missing(name) or None
            if spec:
                spec_filled += 1
        barcode = clean_barcode(d.get("条码"))
        p_price = cents_or_none(d.get("基本进价"))
        min_price = cents_or_none(d.get("最低售价"))
        s1_price = cents_or_none(d.get("销售一价"))
        s2_price = cents_or_none(d.get("销售二价"))
        source_brand = str(d.get("原商品类别") or "").strip()[:80] or None
        source_func = str(d.get("原功能类别") or "").strip()[:80] or None
        source_row_raw = str(d.get("原表行") or "")
        m_row = re.match(r"^(\d+)", source_row_raw)
        source_row = int(m_row.group(1)) if m_row else None
        hints = str(d.get("复核提示") or "").strip()
        warnings = json.dumps({"note": hints} if hints and hints != "—" else {}, ensure_ascii=False)
        if bid:
            brand_linked += 1

        vals = (
            name, unit, 0, 0,  # stock = 0, low_stock = 0 (never invent stock!)
            cat, subcat, spec, barcode,
            p_price, s1_price, s2_price, "excel2024整理表", str(EXCEL_PATH.name), now,
            warnings, bid, "excel_2024" if bid else None,
            min_price, source_brand, source_func, source_row, now,
        )
        if sku in existing_skus:
            # Update catalog attributes but NEVER touch stock of an existing product
            con.execute(
                "UPDATE products SET name=?, unit=?, brand=?, category=?, subcategory=?, spec=?, barcode=?, "
                "purchase_price_cents=?, sale_price_cents=?, sale_price2_cents=?, classification_source=?, source_file=?, "
                "imported_at=?, catalog_warnings=?, brand_id=?, brand_source=?, min_sale_price_cents=?, source_brand=?, source_function=?, "
                "source_row=?, updated_at=? WHERE sku=?",
                (name, unit, brand_name, cat, subcat, spec, barcode, p_price, s1_price, s2_price,
                 "excel2024整理表", str(EXCEL_PATH.name), now, warnings, bid, "excel_2024" if bid else None,
                 min_price, source_brand, source_func, source_row, now, sku),
            )
            updated += 1
        else:
            con.execute(
                "INSERT INTO products (sku, name, unit, stock, low_stock, created_at, updated_at, brand, category, subcategory, spec, barcode, "
                "purchase_price_cents, sale_price_cents, sale_price2_cents, classification_source, source_file, imported_at, catalog_warnings, "
                "brand_id, brand_source, catalog_revision, manual_fields, min_sale_price_cents, source_brand, source_function, source_row) "
                "VALUES (?,?,?,0,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,'[]',?,?,?,?)",
                (sku, name, unit, now, now, brand_name, cat, subcat, spec, barcode,
                 p_price, s1_price, s2_price, "excel2024整理表", str(EXCEL_PATH.name), now, warnings,
                 bid, "excel_2024" if bid else None, min_price, source_brand, source_func, source_row),
            )
            existing_skus.add(sku)
            inserted += 1

    # Verify no stock was invented by this import: all imported SKUs have stock = 0
    bad_stock = con.execute("SELECT COUNT(*) FROM products WHERE sku LIKE 'P-%' AND stock != 0").fetchone()[0]
    total_stock_rows = con.execute("SELECT COUNT(*) FROM wh_balances WHERE sku LIKE 'P-%' AND qty_base != 0").fetchone()[0]
    assert bad_stock == 0 and total_stock_rows == 0, (bad_stock, total_stock_rows)

    con.commit()

    # Summary checks
    total_products = con.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    total_brands = con.execute("SELECT COUNT(*) FROM brand_brands WHERE active=1 AND merged_into IS NULL").fetchone()[0]
    assigned_products = con.execute("SELECT COUNT(*) FROM products WHERE brand_id IS NOT NULL").fetchone()[0]
    unassigned_products = con.execute("SELECT COUNT(*) FROM products WHERE brand_id IS NULL").fetchone()[0]
    imported_stock_sum = con.execute("SELECT COALESCE(SUM(stock),0) FROM products WHERE sku LIKE 'P-%'").fetchone()[0]
    cats = con.execute("SELECT category, COUNT(*) FROM products WHERE sku LIKE 'P-%' GROUP BY category ORDER BY COUNT(*) DESC").fetchall()
    subcat_cnt = con.execute("SELECT COUNT(DISTINCT subcategory) FROM products WHERE sku LIKE 'P-%' AND subcategory IS NOT NULL").fetchone()[0]

    con.close()
    print("\n=== IMPORT SUMMARY ===")
    print(f"Inserted new products: {inserted}, updated existing P-SKU: {updated}")
    print(f"Total products in ledger: {total_products}")
    print(f"Brand archives active: {total_brands} (created {brands_created} new brand rows)")
    print(f"Products linked to brand archive (brand_id): {assigned_products}, unassigned (待确认): {unassigned_products}")
    print(f"Total stock across ALL imported 2024 SKUs: {imported_stock_sum} (must be 0)")
    print(f"Spec auto-extracted from name for {spec_filled} rows")
    print("Categories:", cats)
    print("Distinct subcategories:", subcat_cnt)
    print(f"Backups saved in: {BACKUP_DIR}")


if __name__ == "__main__":
    main()
