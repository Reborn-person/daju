"""Field registry, document-kind labels, builtin templates and sample payloads."""

from __future__ import annotations

from typing import Any

KINDS = ("sale", "purchase", "sale_return", "purchase_return", "transfer", "stocktake")

KIND_LABELS = {
    "sale": "销售出库单",
    "purchase": "采购入库单",
    "sale_return": "销售退货入库单",
    "purchase_return": "采购退货出库单",
    "transfer": "调拨单",
    "stocktake": "盘点单",
}

PAPER_PRESETS = {
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "CONT-241x140": (241.0, 140.0),
    # Dot-matrix "二等分": printable form of 241x140 paper (tractor strips on both sides cannot be printed).
    "CONT-220x140": (220.0, 140.0),
    "RECEIPT-80": (80.0, 200.0),
    "RECEIPT-58": (58.0, 180.0),
}

# Registered bindings. money=True formats integer cents as yuan; qty=True formats integer quantities.
# internal=True fields are never offered to customer-facing copies unless explicitly enabled by the user.
FIELDS: dict[str, dict[str, Any]] = {
    "id": {"label": "单号", "group": "单头", "kinds": None},
    "kind": {"label": "单据类型", "group": "单头", "kinds": None},
    "kind_label": {"label": "单据类型名称", "group": "单头", "kinds": None},
    "created_at": {"label": "开单时间", "group": "单头", "date": True, "kinds": None},
    "partner": {"label": "客户/供应商", "group": "往来与仓库", "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "partner_id": {"label": "客户/供应商编码", "group": "往来与仓库", "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "partner_contact": {"label": "联系人（默认关闭）", "group": "往来与仓库", "sensitive": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "partner_phone": {"label": "联系电话（默认关闭）", "group": "往来与仓库", "sensitive": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "partner_address": {"label": "地址（默认关闭）", "group": "往来与仓库", "sensitive": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "warehouse_name": {"label": "仓库", "group": "往来与仓库", "kinds": None},
    "warehouse_id": {"label": "仓库编码", "group": "往来与仓库", "kinds": None},
    "location_code": {"label": "库位", "group": "往来与仓库", "kinds": None},
    "note": {"label": "单据备注", "group": "单头", "kinds": None},
    "maker": {"label": "制单人", "group": "单头", "kinds": None},
    "shop_title": {"label": "单据标题（公司抬头）", "group": "抬头设置", "kinds": None},
    "shop_tel": {"label": "订货电话/传真/手机行", "group": "抬头设置", "kinds": None},
    "shop_foot_note": {"label": "底部注脚说明", "group": "抬头设置", "kinds": None},
    "shop_return_note": {"label": "底部退换说明", "group": "抬头设置", "kinds": None},
    "shop_simple_title": {"label": "简版单据标题（默认“销售单”）", "group": "抬头设置", "kinds": None},
    "shop_simple_tel": {"label": "简版订货电话行", "group": "抬头设置", "kinds": None},
    "shop_normal_title": {"label": "普通销售单标题（默认“销售单”）", "group": "抬头设置", "kinds": None},
    "shop_normal_tel": {"label": "普通销售单订货电话", "group": "抬头设置", "kinds": None},
    "debt": {"label": "累计欠款", "group": "金额与数量", "money": True, "kinds": ["sale"]},
    "qr_url": {"label": "扫码查看单据链接（二维码）", "group": "抬头设置", "kinds": None},
    "total_cents": {"label": "合计金额", "group": "金额与数量", "money": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "total_upper": {"label": "人民币大写合计", "group": "金额与数量", "upper": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "qty_summary": {"label": "数量合计（按单位分组）", "group": "金额与数量", "kinds": None},
    "qty_total": {"label": "总数量（纯数值合计）", "group": "金额与数量", "kinds": None},
    "base_qty_summary": {"label": "基础数量合计（按单位分组）", "group": "金额与数量", "kinds": None},
    "ref_document_id": {"label": "原单号", "group": "退货与原单", "kinds": ["sale_return", "purchase_return"]},
    "direction_label": {"label": "业务方向说明", "group": "退货与原单", "kinds": None},
    "from_warehouse_name": {"label": "源仓库", "group": "调拨", "kinds": ["transfer"]},
    "from_location_code": {"label": "源库位", "group": "调拨", "kinds": ["transfer"]},
    "to_warehouse_name": {"label": "目标仓库", "group": "调拨", "kinds": ["transfer"]},
    "to_location_code": {"label": "目标库位", "group": "调拨", "kinds": ["transfer"]},
    "copy_label": {"label": "联次", "group": "模板环境", "env": True, "kinds": None},
    "printed_at": {"label": "打印时间", "group": "模板环境", "env": True, "kinds": None},
    "page_no": {"label": "当前页", "group": "模板环境", "env": True, "kinds": None},
    "page_count": {"label": "总页数", "group": "模板环境", "env": True, "kinds": None},
    "page_label": {"label": "页码（第 X / Y 页）", "group": "模板环境", "env": True, "kinds": None},
}

LINE_FIELDS: dict[str, dict[str, Any]] = {
    "line_no": {"label": "序号", "kinds": None},
    "sku": {"label": "SKU", "kinds": None},
    "name": {"label": "商品名称", "kinds": None},
    "unit": {"label": "交易单位", "kinds": None},
    "quantity": {"label": "交易数量", "qty": True, "kinds": None},
    "unit_factor": {"label": "包装倍率", "qty": True, "kinds": None},
    "base_quantity": {"label": "基础数量", "qty": True, "kinds": None},
    "base_unit": {"label": "基础单位", "kinds": None},
    "unit_price_cents": {"label": "成交单价", "money": True, "price": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "total_cents": {"label": "金额/小计", "money": True, "price": True, "kinds": ["sale", "purchase", "sale_return", "purchase_return"]},
    "location_code": {"label": "库位", "kinds": ["purchase", "sale", "sale_return", "purchase_return", "stocktake"]},
    "from_warehouse_name": {"label": "源仓库", "kinds": ["transfer"]},
    "from_location_code": {"label": "源库位", "kinds": ["transfer"]},
    "to_warehouse_name": {"label": "目标仓库", "kinds": ["transfer"]},
    "to_location_code": {"label": "目标库位", "kinds": ["transfer"]},
    "book_quantity": {"label": "账面数量", "qty": True, "kinds": ["stocktake"]},
    "counted_quantity": {"label": "实盘数量", "qty": True, "kinds": ["stocktake"]},
    "counted_input": {"label": "实盘数量（工作纸留空）", "qty": True, "blank_workpaper": True, "kinds": ["stocktake"]},
    "delta": {"label": "差异（带正负号）", "delta": True, "kinds": ["stocktake"]},
    "reason": {"label": "盘点原因", "kinds": ["stocktake"]},
    "ref_document_id": {"label": "原单号", "kinds": ["sale_return", "purchase_return"]},
    "ref_line_no": {"label": "原单行号", "kinds": ["sale_return", "purchase_return"]},
    "barcode": {"label": "商品条码", "kinds": ["sale", "purchase", "sale_return", "purchase_return", "transfer"]},
    "spec": {"label": "规格型号", "kinds": ["sale", "purchase", "sale_return", "purchase_return", "transfer"]},
    "line_note": {"label": "行备注", "kinds": None},
}

COPY_OPTIONS = ["客户联", "仓库联", "财务联", "存根联", "供应商联", "库管联", "验收联", "司机联", "拣货联", "送货联", ""]


def field_meta(bind: str) -> dict[str, Any] | None:
    if bind.startswith("line.") and bind[5:] in LINE_FIELDS:
        return LINE_FIELDS[bind[5:]]
    return FIELDS.get(bind)


def all_field_definitions() -> dict[str, Any]:
    return {
        "fields": {k: {"key": k, **v} for k, v in FIELDS.items()},
        "line_fields": {k: {"key": k, **v} for k, v in LINE_FIELDS.items()},
        "kinds": list(KINDS),
        "kind_labels": dict(KIND_LABELS),
        "papers": {k: list(v) for k, v in PAPER_PRESETS.items()},
        "copy_options": list(COPY_OPTIONS),
    }


def _cols(items: list[tuple[str, str, float, str | None]]) -> list[dict[str, Any]]:
    out = []
    for bind, label, width, align in items:
        col: dict[str, Any] = {"bind": bind, "label": label, "width_mm": width}
        if align:
            col["align"] = align
        out.append(col)
    return out


def _el(eid: str, etype: str, band: str, x: float, y: float, w: float, h: float, **extra: Any) -> dict[str, Any]:
    return {"id": eid, "type": etype, "band": band, "x_mm": x, "y_mm": y, "width_mm": w, "height_mm": h, **extra}


def build_builtin_templates() -> list[dict[str, Any]]:
    """Return builtin template definitions (readonly). Covers A4/A5, receipt and special templates."""
    templates: list[dict[str, Any]] = []

    def add(tid: str, name: str, kind: str, paper_type: str, copy_label: str, width: float, height: float,
            elements: list[dict[str, Any]], **paper_extra: Any) -> None:
        margin = paper_extra.pop("margin_mm", [10, 10, 10, 10] if width >= 120 else [3, 4, 3, 4])
        templates.append({
            "id": tid,
            "name": name,
            "kind": kind,
            "paper_type": paper_type,
            "copy_label": copy_label,
            "schema_version": 1,
            "paper": {
                "width_mm": width, "height_mm": height, "paper_type": paper_type,
                "orientation": "portrait", "margin_mm": margin,
                "font_family": '"Microsoft YaHei", "PingFang SC", sans-serif',
                "font_pt": 9 if width < 100 else 10,
                "line_height": 1.35, "header_mm": 28 if width >= 120 else 0,
                "footer_mm": 14 if width >= 120 else 0,
                "fixed_rows": None, "first_page_diff": False,
                **paper_extra,
            },
            "elements": elements,
            "builtin": True,
        })

    # Sale A4 standard
    sale_cols = _cols([
        ("line_no", "序号", 10, "center"), ("sku", "商品编码", 26, None),
        ("name", "商品名称", 48, None), ("unit", "单位", 14, "center"),
        ("quantity", "数量", 18, "right"), ("unit_price_cents", "单价", 24, "right"),
        ("total_cents", "金额", 30, "right"),
    ])
    add("bt-sale-a4-customer", "销售出库单 · A4 客户联", "sale", "A4", "客户联", 210, 297, [
        _el("title", "text", "header", 0, 0, 190, 12, text="销售出库单", font_pt=18, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
        _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
        _el("partner", "field", "header", 0, 20, 110, 7, bind="partner", prefix="客户：", empty_text="散客"),
        _el("wh", "field", "header", 120, 20, 70, 7, bind="warehouse_name", prefix="仓库：", align="right"),
        _el("rows", "table", "detail", 0, 0, 190, 12, bind="lines", columns=sale_cols, row_height_mm=7.5, page_subtotal=True, grand_total=True),
        _el("sum_text", "field", "footer", 0, 0, 92, 7, bind="total_upper", prefix="合计大写："),
        _el("sum_num", "field", "footer", 93, 0, 57, 7, bind="total_cents", prefix="合计金额：¥", align="right", font_weight="bold"),
        _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["制单", "复核", "客户签收"], pages="last"),
        _el("page", "field", "footer", 153, 1, 37, 6, bind="page_label", align="right", font_pt=8.5),
    ])
    # Sale A4 internal/warehouse (includes location, no customer-facing hiding concern)
    sale_wh_cols = _cols([
        ("line_no", "序号", 10, "center"), ("sku", "编码", 28, None),
        ("name", "品名", 52, None), ("location_code", "库位", 24, None),
        ("quantity", "数量", 20, "right"), ("unit", "单位", 16, "center"),
    ])
    add("bt-sale-a4-warehouse", "销售出库单 · A4 拣货送货（无价）", "sale", "A4", "送货联", 210, 297, [
        _el("title", "text", "header", 0, 0, 190, 12, text="销售送货单（拣货 / 送货联）", font_pt=18, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
        _el("partner", "field", "header", 0, 20, 110, 7, bind="partner", prefix="客户："),
        _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
        _el("rows", "table", "detail", 0, 0, 190, 12, bind="lines", columns=sale_wh_cols, row_height_mm=8, page_subtotal=False, grand_total=False),
        _el("qsum", "field", "footer", 0, 0, 120, 7, bind="qty_summary", prefix="数量合计："),
        _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["拣货人", "复核人", "收货人签字"], pages="last"),
    ])
    # Sale A5
    add("bt-sale-a5-customer", "销售出库单 · A5 客户联", "sale", "A5", "客户联", 148, 210, [
        _el("title", "text", "header", 0, 0, 128, 10, text="销售出库单", font_pt=15, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 11, 128, 6, bind="id", prefix="单号："),
        _el("partner", "field", "header", 0, 17, 128, 6, bind="partner", prefix="客户："),
        _el("date", "field", "header", 0, 23, 128, 6, bind="created_at"),
        _el("rows", "table", "detail", 0, 0, 128, 10, bind="lines", columns=[
            {"bind": "name", "label": "品名", "width_mm": 54}, {"bind": "quantity", "label": "数量", "width_mm": 16, "align": "right"},
            {"bind": "unit", "label": "单位", "width_mm": 12, "align": "center"},
            {"bind": "unit_price_cents", "label": "单价", "width_mm": 21, "align": "right"},
            {"bind": "total_cents", "label": "金额", "width_mm": 25, "align": "right"},
        ], row_height_mm=7, page_subtotal=True, grand_total=True),
        _el("sum", "field", "footer", 0, 0, 128, 7, bind="total_cents", prefix="合计：¥", align="right", font_weight="bold"),
        _el("sign", "sign", "footer", 0, 8, 128, 6, labels=["制单", "签收"], pages="last"),
    ], margin_mm=[8, 10, 8, 10])
    # Continuous 241x140 (margins leave 221mm width)
    add("bt-sale-cont", "销售出库单 · 连续纸 241×140", "sale", "CONT-241x140", "客户联", 241, 140, [
        _el("title", "text", "header", 0, 0, 221, 9, text="销售出库单（连续纸）", font_pt=14, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 10, 110, 6, bind="id", prefix="单号："),
        _el("partner", "field", "header", 0, 16, 110, 6, bind="partner", prefix="客户："),
        _el("date", "field", "header", 140, 10, 81, 6, bind="created_at", align="right"),
        _el("rows", "table", "detail", 0, 0, 221, 10, bind="lines", columns=[
            {"bind": "line_no", "label": "序号", "width_mm": 12, "align": "center"},
            {"bind": "sku", "label": "编码", "width_mm": 36},
            {"bind": "name", "label": "品名", "width_mm": 75},
            {"bind": "quantity", "label": "数量", "width_mm": 24, "align": "right"},
            {"bind": "unit", "label": "单位", "width_mm": 18, "align": "center"},
            {"bind": "unit_price_cents", "label": "单价", "width_mm": 26, "align": "right"},
            {"bind": "total_cents", "label": "金额", "width_mm": 30, "align": "right"},
        ], row_height_mm=6.5, fixed_rows=4, page_subtotal=False, grand_total=True),
        _el("sum", "field", "footer", 120, 0, 101, 7, bind="total_cents", prefix="合计：¥", align="right", font_weight="bold"),
        _el("sign", "sign", "footer", 0, 0, 110, 7, labels=["制单", "签收"], pages="last"),
    ], margin_mm=[6, 10, 6, 10], header_mm=23, footer_mm=9)
    # Continuous 二等分 220x140 for dot-matrix printers: wholesale delivery sales slip.
    # 1:1 geometry from the reference slip: 220x140mm, 10mm side margins (200mm table),
    # 9 columns incl. remark, page/total summary rows with uppercase amounts, footer notes.
    slip_font = '"SimSun", "Songti SC", "Noto Serif CJK SC", "Microsoft YaHei", serif'
    add("bt-sale-cont-220", "销售单 · 公司抬头版 220×140（针式）", "sale", "CONT-220x140", "", 220, 140, [
        _el("page", "field", "header", 5.5, 1.9, 32, 5, bind="page_label", font_pt=9, padding_mm=0, wrap=False),
        _el("title", "field", "header", 21.4, 0.4, 140, 7.8, bind="shop_title", empty_text="惠来县佳津调味食品商行销售单", font_pt=15, font_weight="bold", align="center", padding_mm=0, wrap=False),
        _el("tel", "field", "header", 50.8, 8.8, 80, 4.4, bind="shop_tel", empty_text="订货电话：6516898 6516358 传真6513635 手机：13500164089", font_pt=8, align="left", padding_mm=0, wrap=False),
        _el("date", "field", "header", 140.8, 8.8, 34, 4.4, bind="created_at", prefix="单据日期：", format="YYYY-MM-DD", align="left", font_pt=8, padding_mm=0, wrap=False),
        _el("qr", "qrcode", "header", 185, 0.2, 15, 15, bind="qr_url", padding_mm=0),
        _el("qr_cap", "text", "header", 179, 15.4, 21, 3.8, text="扫码查看单据", font_pt=7.5, align="right", padding_mm=0, line_height=1.0, wrap=False),
        _el("partner", "field", "header", 0, 14.8, 58, 4.6, bind="partner", prefix="收货单位：", font_pt=9, padding_mm=0, wrap=False),
        _el("phone", "field", "header", 62, 14.8, 46, 4.6, bind="partner_phone", allow_sensitive=True, prefix_on_empty=True, prefix="客户电话：", font_pt=9, padding_mm=0, wrap=False),
        _el("id", "field", "header", 61, 14.8, 105, 4.6, bind="id", prefix="单据编号：", align="right", font_pt=9, padding_mm=0, wrap=False),
        _el("rows", "table", "detail", 0, 0, 200, 10, bind="lines", columns=_cols([
            ("line_no", "序号", 12, "center"), ("barcode", "条形码", 26.5, "center"), ("name", "商品名称", 65.2, "center"),
            ("spec", "规格型号", 22.4, "center"), ("unit", "单位", 9.1, "center"), ("quantity", "数量", 17.1, "center"),
            ("unit_price_cents", "单价", 11, "center"), ("total_cents", "金额", 19.4, "center"), ("line_note", "备注", 17.3, "center"),
        ]), font_pt=10, row_height_mm=6.15, summary_row_height_mm=6.2, page_subtotal=True, grand_total=True, summary_mode="sales_slip", border_width_mm=0.3),
        _el("note1", "field", "detail", 6.8, 0, 165, 4.6, bind="shop_foot_note", empty_text="注：货物当面点清，过后概不退补。单据说明（白色：存根联 红色：结算联）", font_pt=9, flow_mode="follow", flow_row="note_row", padding_mm=0, wrap=False),
        _el("allgoods", "field", "detail", 2.1, 0, 62, 4.8, bind="shop_return_note", empty_text="所有货物：非我方原因，概不退换", font_pt=9.5, flow_mode="follow", flow_row="foot_note", pages="last", padding_mm=0, wrap=False),
        _el("maker", "field", "detail", 66.2, 0, 80, 4.8, bind="maker", prefix="制单人：", font_pt=9.5, flow_mode="follow", flow_row="foot_note", pages="last", padding_mm=0, wrap=False),
    ], margin_mm=[2.2, 10, 2, 10], header_mm=21.4, footer_mm=0, font_family=slip_font, font_pt=10, line_height=1.1)

    # 普通销售单 220x140（无条形码列，8 列 + 三行底部落款），1:1 按样板图测量坐标。
    add("bt-sale-cont-220-simple", "普通销售单 · 220×140（针式）", "sale", "CONT-220x140", "", 220, 140, [
        _el("page", "field", "header", 4.6, 2.2, 38, 4.2, bind="page_label", format="cn", font_pt=9, align="left", padding_mm=0, wrap=False),
        _el("title", "field", "header", 25.1, 1.5, 140, 6.8, bind="shop_normal_title", empty_text="销售单", font_pt=15, font_weight="bold", align="center", padding_mm=0, line_height=1.05, wrap=False),
        _el("tel", "field", "header", 61.16, 6.0, 60, 4.4, bind="shop_normal_tel", empty_text="13500164089", prefix="订货电话：", font_pt=9, align="center", padding_mm=0, wrap=False),
        _el("date", "field", "header", 139.24, 6.17, 42, 4.4, bind="created_at", prefix="单据日期：", format="YYYY-MM-DD", align="left", font_pt=9, padding_mm=0, wrap=False),
        _el("qr", "qrcode", "header", 188.2, 0.2, 14, 14, bind="qr_url", padding_mm=0),
        _el("qr_cap", "text", "header", 181.2, 14.4, 21, 3.6, text="扫码查看单据", font_pt=6.5, align="right", padding_mm=0, line_height=1.0, wrap=False),
        _el("partner", "field", "header", 0, 12.2, 60, 4.6, bind="partner", prefix="收货单位：", font_pt=9.5, padding_mm=0, wrap=False),
        _el("phone", "field", "header", 66.78, 12.2, 52, 4.6, bind="partner_phone", allow_sensitive=True, prefix_on_empty=True, prefix="客户电话：", font_pt=9.5, padding_mm=0, wrap=False),
        _el("id", "field", "header", 130.63, 12.2, 45, 4.6, bind="id", prefix="单据编号：", font_pt=9.5, align="left", padding_mm=0, wrap=False),
        _el("rows", "table", "detail", 0, 0, 202.2, 10, bind="lines", columns=_cols([
            ("line_no", "序号", 13.8, "center"), ("name", "商品名称", 81.1, "center"), ("spec", "规格型号", 26.3, "center"),
            ("unit", "单位", 10.4, "center"), ("quantity", "数量", 17.3, "center"), ("unit_price_cents", "单价", 11.2, "center"),
            ("total_cents", "金额", 22.1, "center"), ("line_note", "备注", 20.0, "center"),
        ]), font_pt=10, row_height_mm=6.12, summary_row_height_mm=6.25, page_subtotal=True, grand_total=True, summary_mode="normal_slip", border_width_mm=0.3),
        _el("debt", "field", "detail", 0, 0, 62, 4.2, bind="debt", prefix="累计欠款：", font_pt=10, flow_mode="follow", flow_row="f1", pages="last", padding_mm=0, line_height=1.0, wrap=False),
        _el("maker", "field", "detail", 67.06, 0, 62, 4.2, bind="maker", prefix="制单人：", font_pt=10, flow_mode="follow", flow_row="f1", pages="last", padding_mm=0, line_height=1.0, wrap=False),
        _el("recv", "field", "detail", 137.01, 0, 65.19, 4.2, bind="total_cents", prefix="应收金额：", font_pt=10, flow_mode="follow", flow_row="f1", pages="last", padding_mm=0, line_height=1.0, wrap=False),
        _el("note1", "field", "detail", 0.3, 5.05, 201, 3.8, bind="shop_foot_note", empty_text="注：货物当面点清，过后概不退补。单据说明（白色：存根联 红色：结算联）", font_pt=9, flow_mode="follow", flow_row="f1", padding_mm=0, line_height=1.0, wrap=False),
        _el("allgoods", "field", "detail", 0.3, 9.57, 120, 4.0, bind="shop_return_note", empty_text="所有货物：非我方原因，概不退换", font_pt=9, flow_mode="follow", flow_row="f1", pages="last", padding_mm=0, line_height=1.0, wrap=False),
    ], margin_mm=[1, 8.5, 2, 9.3], header_mm=18.95, footer_mm=0, font_family=slip_font, font_pt=10, line_height=1.15)

    # Receipt 80mm & 58mm
    for w, pt in ((80, "RECEIPT-80"), (58, "RECEIPT-58")):
        cw = round(w - 8, 2)
        add(f"bt-sale-receipt-{w}", f"销售小票 · {w}mm", "sale", pt, "客户联", float(w), 200.0 if w == 80 else 180.0, [
            _el("title", "text", "header", 0, 0, cw, 8, text="销售小票", font_pt=13 if w == 80 else 12, font_weight="bold", align="center"),
            _el("id", "field", "header", 0, 8, cw, 5, bind="id", font_pt=8),
            _el("date", "field", "header", 0, 13, cw, 5, bind="created_at", font_pt=8),
            _el("rows", "table", "detail", 0, 0, cw, 8, bind="lines", receipt_mode=True, columns=[
                {"bind": "name", "label": "商品", "width_mm": cw},
                {"bind": "quantity", "label": "数量", "width_mm": round(cw * 0.45, 2)},
                {"bind": "unit_price_cents", "label": "单价", "width_mm": round(cw * 0.25, 2)},
                {"bind": "total_cents", "label": "金额", "width_mm": round(cw * 0.3, 2)},
            ], row_height_mm=5.2, page_subtotal=False, grand_total=True),
            _el("qsum", "field", "footer", 0, 0, cw, 5, bind="qty_summary", font_pt=8),
            _el("sum", "field", "footer", 0, 5, cw, 7, bind="total_cents", prefix="应收 ¥", align="right", font_pt=11, font_weight="bold"),
            _el("thanks", "text", "footer", 0, 12, cw, 5, text="谢谢惠顾", align="center", font_pt=8),
        ], margin_mm=[3, 4, 3, 4], font_pt=9, footer_mm=18)

    # Purchase A4 (warehouse copy without prices)
    add("bt-purchase-a4", "采购入库单 · A4 验收联", "purchase", "A4", "验收联", 210, 297, [
        _el("title", "text", "header", 0, 0, 190, 12, text="采购入库单", font_pt=18, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
        _el("partner", "field", "header", 0, 20, 110, 7, bind="partner", prefix="供应商："),
        _el("wh", "field", "header", 120, 20, 70, 7, bind="warehouse_name", prefix="仓库：", align="right"),
        _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
        _el("rows", "table", "detail", 0, 0, 190, 10, bind="lines", columns=[
            {"bind": "line_no", "label": "序号", "width_mm": 10, "align": "center"},
            {"bind": "sku", "label": "编码", "width_mm": 26},
            {"bind": "name", "label": "品名", "width_mm": 44},
            {"bind": "location_code", "label": "库位", "width_mm": 20},
            {"bind": "quantity", "label": "实收包装", "width_mm": 20, "align": "right"},
            {"bind": "unit", "label": "单位", "width_mm": 14, "align": "center"},
            {"bind": "base_quantity", "label": "基础数量", "width_mm": 20, "align": "right"},
            {"bind": "base_unit", "label": "基础单位", "width_mm": 16, "align": "center"},
            {"bind": "total_cents", "label": "金额", "width_mm": 20, "align": "right"},
        ], row_height_mm=7.5, page_subtotal=True, grand_total=True),
        _el("sum", "field", "footer", 110, 0, 80, 7, bind="total_cents", prefix="合计：¥", align="right", font_weight="bold"),
        _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["采购", "库管验收", "供应商"], pages="last"),
    ])
    add("bt-purchase-a4-warehouse", "采购入库单 · A4 库管联（无金额）", "purchase", "A4", "库管联", 210, 297, [
        _el("title", "text", "header", 0, 0, 190, 12, text="采购入库验收单（库管联）", font_pt=17, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
        _el("partner", "field", "header", 0, 20, 110, 7, bind="partner", prefix="供应商："),
        _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
        _el("rows", "table", "detail", 0, 0, 190, 10, bind="lines", columns=[
            {"bind": "line_no", "label": "序号", "width_mm": 12, "align": "center"},
            {"bind": "sku", "label": "编码", "width_mm": 30},
            {"bind": "name", "label": "品名", "width_mm": 68},
            {"bind": "location_code", "label": "库位", "width_mm": 30},
            {"bind": "quantity", "label": "数量", "width_mm": 25, "align": "right"},
            {"bind": "unit", "label": "单位", "width_mm": 25, "align": "center"},
        ], row_height_mm=8, page_subtotal=False, grand_total=False),
        _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["送货人", "库管验收"], pages="last"),
    ])

    # Returns
    for kind, title in (("sale_return", "销售退货入库单"), ("purchase_return", "采购退货出库单")):
        add(f"bt-{kind}-a4", f"{title} · A4", kind, "A4", "客户联" if kind == "sale_return" else "供应商联", 210, 297, [
            _el("title", "text", "header", 0, 0, 190, 12, text=title, font_pt=18, font_weight="bold", align="center"),
            _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
            _el("ref", "field", "header", 0, 20, 110, 7, bind="ref_document_id", prefix="原单号："),
            _el("dir", "field", "header", 120, 20, 70, 7, bind="direction_label", align="right"),
            _el("partner", "field", "header", 120, 13, 70, 7, bind="partner", align="right"),
            _el("rows", "table", "detail", 0, 0, 190, 10, bind="lines", columns=[
                {"bind": "line_no", "label": "序号", "width_mm": 12, "align": "center"},
                {"bind": "sku", "label": "编码", "width_mm": 32},
                {"bind": "name", "label": "品名", "width_mm": 60},
                {"bind": "quantity", "label": "退货数量", "width_mm": 24, "align": "right"},
                {"bind": "unit", "label": "单位", "width_mm": 18, "align": "center"},
                {"bind": "unit_price_cents", "label": "原成交价", "width_mm": 22, "align": "right"},
                {"bind": "total_cents", "label": "退货金额", "width_mm": 22, "align": "right"},
            ], row_height_mm=7.5, page_subtotal=True, grand_total=True),
            _el("sum", "field", "footer", 110, 0, 80, 7, bind="total_cents", prefix="退货金额：¥", align="right", font_weight="bold"),
            _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["经办", "复核", "对方签收"], pages="last"),
        ])

    # Transfer (no prices)
    add("bt-transfer-a4", "调拨单 · A4", "transfer", "A4", "", 210, 297, [
        _el("title", "text", "header", 0, 0, 190, 12, text="库存调拨单", font_pt=18, font_weight="bold", align="center"),
        _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
        _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
        _el("from", "field", "header", 0, 20, 95, 7, bind="from_warehouse_name", prefix="调出仓："),
        _el("to", "field", "header", 95, 20, 95, 7, bind="to_warehouse_name", prefix="调入仓：", align="right"),
        _el("rows", "table", "detail", 0, 0, 190, 10, bind="lines", columns=[
            {"bind": "line_no", "label": "序号", "width_mm": 12, "align": "center"},
            {"bind": "sku", "label": "编码", "width_mm": 28},
            {"bind": "name", "label": "品名", "width_mm": 46},
            {"bind": "from_location_code", "label": "源库位", "width_mm": 24},
            {"bind": "to_location_code", "label": "目标库位", "width_mm": 24},
            {"bind": "quantity", "label": "调拨数量", "width_mm": 28, "align": "right"},
            {"bind": "unit", "label": "单位", "width_mm": 14, "align": "center"},
            {"bind": "base_quantity", "label": "基础数", "width_mm": 14, "align": "right"},
        ], row_height_mm=8, page_subtotal=False, grand_total=False),
        _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["交出方", "接收方", "复核"], pages="last"),
    ])

    # Stocktake result & workpaper (no amounts)
    for mode, label, cbind in (("result", "盘点结果单", "counted_quantity"), ("workpaper", "盘点工作纸（实盘留空）", "counted_input")):
        add(f"bt-stocktake-{mode}", f"{label} · A4", "stocktake", "A4", "", 210, 297, [
            _el("title", "text", "header", 0, 0, 190, 12, text=label, font_pt=18, font_weight="bold", align="center"),
            _el("id", "field", "header", 0, 13, 110, 7, bind="id", prefix="单号："),
            _el("wh", "field", "header", 0, 20, 110, 7, bind="warehouse_name", prefix="仓库："),
            _el("date", "field", "header", 120, 13, 70, 7, bind="created_at", align="right"),
            _el("rows", "table", "detail", 0, 0, 190, 10, bind="lines", columns=[
                {"bind": "line_no", "label": "序号", "width_mm": 10, "align": "center"},
                {"bind": "location_code", "label": "仓位", "width_mm": 26},
                {"bind": "sku", "label": "SKU", "width_mm": 28},
                {"bind": "name", "label": "品名", "width_mm": 50 if mode == "workpaper" else 46},
                {"bind": "base_unit", "label": "单位", "width_mm": 16, "align": "center"},
                {"bind": "book_quantity", "label": "账面", "width_mm": 24, "align": "right"},
                {"bind": cbind, "label": "实盘", "width_mm": 36 if mode == "workpaper" else 24, "align": "right" if mode != "workpaper" else "center"},
            ] + ([{"bind": "delta", "label": "差异", "width_mm": 16, "align": "right"}] if mode != "workpaper" else []), row_height_mm=8, page_subtotal=False, grand_total=False),
            _el("sign", "sign", "footer", 0, 8, 190, 6, labels=["盘点人", "复核人"], pages="last"),
        ])

    return templates


def sample_payload(kind: str, variant: str = "multi") -> dict[str, Any]:
    """Local sample payload for empty ledgers or workpaper preview. Never persisted as a document."""
    n = {"one": 1, "multi": 6, "page": 24, "51": 51, "long": 3}.get(variant, 6)
    long_name = "超长商品名称示例：大橘优选非转基因物理压榨一级花生油家庭装礼盒（含手提袋与防震泡沫）500mL×24 瓶整箱装"
    lines = []
    for i in range(1, n + 1):
        name = long_name if variant == "long" or (variant == "multi" and i == 3) else f"瓶装水 500mL（示例第 {i} 行）"
        base = {
            "line_no": i, "sku": f"W{i:03d}", "name": name, "unit": "瓶" if i % 2 else "箱",
            "quantity": i * 2, "unit_factor": 24 if i % 2 == 0 else 1,
            "base_quantity": i * 2 * (24 if i % 2 == 0 else 1), "base_unit": "瓶",
            "unit_price_cents": 240, "total_cents": i * 2 * 240, "location_code": f"A-{i:02d}",
            "warehouse_name": "主仓", "barcode": "6901234567892",
            "book_quantity": 100 + i, "counted_quantity": 100 if i % 3 else 98, "delta": -2 if i % 3 else 0,
            "counted_input": "" if variant != "result" else (100 if i % 3 else 98),
            "reason": "日常盘点差异",
            "from_warehouse_name": "主仓", "from_location_code": "A-01",
            "to_warehouse_name": "门店仓", "to_location_code": "B-02",
            "ref_document_id": "SAL-ORIGINAL-001", "ref_line_no": i,
        }
        lines.append(base)
    total = sum(x["total_cents"] for x in lines)
    p = {
        "id": f"SAMPLE-{kind.upper()}-001",
        "kind": kind,
        "kind_label": KIND_LABELS.get(kind, "单据"),
        "created_at": "2026-12-25T10:30:00+08:00",
        "partner_id": "C001" if kind in ("sale", "sale_return") else "S001",
        "partner": "青禾便利店（样张）" if kind in ("sale", "sale_return") else "S001 供应（样张）",
        "warehouse_name": "主仓", "warehouse_id": "WH-A",
        "note": "样张，不入账", "total_cents": total,
        "ref_document_id": "SAL-ORIGINAL-001", "ref_line_no": 1,
        "from_warehouse_id": "WH-A", "from_location_id": "A-01",
        "from_warehouse_name": "主仓", "from_location_code": "A-01",
        "to_warehouse_id": "WH-B", "to_location_id": "B-01",
        "to_warehouse_name": "门店仓", "to_location_code": "B-01",
        "lines": lines, "_sample": True, "_sample_label": "样张，不入账",
    }
    return p
