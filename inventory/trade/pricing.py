"""Quote resolution (standard/customer/group/discount/special) and prepare_trade contract."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from inventory.warehouse.common import (
    MAX_PARTNER_LEN,
    MAX_PRICE_CENTS,
    MAX_QUANTITY,
    MAX_UNIT_LEN,
    BizError,
    _check_keys,
    _clean_text,
    _int_in_range,
    _lookup_product,
    _opt_text,
    _product_selector,
)

from .core import (
    AI_SOURCES,
    MAX_SAFE_INTEGER,
    clean_date,
    now_iso,
    unit_factor,
)

PRICE_SOURCES = ("standard", "group", "customer", "discount", "special", "manual")


def _price_rows(conn: sqlite3.Connection, kind: str, sku: str, unit: str) -> list[tuple[sqlite3.Row, list[sqlite3.Row]]]:
    lists = conn.execute("SELECT * FROM trade_price_lists WHERE kind = ?", (kind,)).fetchall()
    out = []
    for pl in lists:
        rules = conn.execute(
            "SELECT * FROM trade_price_rules WHERE list_id = ? AND sku = ? AND unit = ? ORDER BY min_base_quantity ASC, rowid ASC",
            (pl["id"], sku, unit),
        ).fetchall()
        out.append((pl, rules))
    return out


def _all_tier_rules_for_list(conn: sqlite3.Connection, list_id: str, sku: str, factor: int) -> list[sqlite3.Row]:
    """All active unit tiers of a list for this SKU (used to find base-unit fallback)."""
    return conn.execute(
        "SELECT * FROM trade_price_rules WHERE list_id = ? AND sku = ?",
        (list_id, sku),
    ).fetchall()


def _valid_pl(pl: sqlite3.Row, as_of: str) -> bool:
    if not pl["active"]:
        return False
    if pl["kind"] == "special" and pl["status"] != "approved":
        return False
    if pl["valid_from"] > as_of:
        return False
    if pl["valid_to"] is not None and pl["valid_to"] < as_of:
        return False
    return True


def _pick_best_rule(
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """From priority-sorted candidates pick highest min_base_quantity; raise PRICE_CONFLICT on tie.

    candidates items: {rule, list_row, tier_scope_label, unit_price_cents, priority}
    """
    excluded: list[dict[str, Any]] = []
    if not candidates:
        return None, excluded
    if any(c.get('resolved_via') == 'exact' for c in candidates):
        excluded.extend({'code': c['list_row']['code'], 'reason': '优先使用精确交易单位的价格'}
                        for c in candidates if c.get('resolved_via') == 'base_times_factor')
        candidates = [c for c in candidates if c.get('resolved_via') != 'base_times_factor']
    max_q = max(c["rule"]["min_base_quantity"] for c in candidates)
    top = [c for c in candidates if c["rule"]["min_base_quantity"] == max_q]
    losers = [c for c in candidates if c["rule"]["min_base_quantity"] < max_q]
    for c in losers:
        excluded.append({
            "code": c["list_row"]["code"],
            "reason": f"数量门槛 {c['rule']['min_base_quantity']} 低于已满足的最高门槛 {max_q}",
        })
    if len(top) > 1:
        ids = sorted({str(c["list_row"]["id"]) for c in top})
        codes = sorted({str(c["list_row"]["code"]) for c in top})
        raise BizError(
            "PRICE_CONFLICT",
            f"存在多条同优先级、同数量门槛（≥{max_q}）的有效价格规则，无法唯一取价",
            {"list_ids": ids, "codes": codes, "min_base_quantity": max_q},
        )
    return top[0], excluded


def _find_special(
    conn: sqlite3.Connection, partner_id: str | None, sku: str, unit: str, base_qty: int, as_of: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
    excluded: list[dict[str, Any]] = []
    candidates = []
    if partner_id is None:
        return None, excluded, None

    for pl, rules in _price_rows(conn, "special", sku, unit):
        pl_rules = rules if rules else None
        # Also consider special rules for this SKU at other units for exclusion reporting.
        sku_rules = conn.execute("SELECT * FROM trade_price_rules WHERE list_id = ? AND sku = ?", (pl["id"], sku)).fetchall()
        related = pl_rules or sku_rules
        if not related:
            continue
        if pl["partner_id"] != partner_id:
            excluded.append({"code": pl["code"], "reason": f"特批价格表仅适用于其他客户（{pl['partner_id']}）"})
            continue
        if not pl["active"]:
            excluded.append({"code": pl["code"], "reason": "特批价格表已停用"})
            continue
        if pl["status"] != "approved":
            excluded.append({"code": pl["code"], "reason": f"特批尚未批准生效（当前状态：{pl['status']}）"})
            continue
        if pl["valid_from"] > as_of:
            excluded.append({"code": pl["code"], "reason": f"特批尚未到生效日（{pl['valid_from']} 起）"})
            continue
        if pl["valid_to"] is not None and pl["valid_to"] < as_of:
            excluded.append({"code": pl["code"], "reason": f"特批已过期（有效期至 {pl['valid_to']}）"})
            continue
        unit_rules = [r for r in related if r["unit"] == unit]
        if not unit_rules:
            excluded.append({"code": pl["code"], "reason": f"特批只匹配指定交易单位（未配置 {unit}）"})
            continue
        qualified = [r for r in unit_rules if r["min_base_quantity"] <= base_qty]
        if not qualified:
            min_need = min(r["min_base_quantity"] for r in unit_rules)
            excluded.append({"code": pl["code"], "reason": f"数量门槛未达标（需 ≥{min_need} 基础单位，当前 {base_qty}）"})
            continue
        candidates.extend({'rule': r, 'list_row': pl} for r in qualified)
    # Compare across all approved lists. The last list in SQLite is not a priority.
    best, skipped = _pick_best_rule(candidates)
    excluded.extend(skipped)
    return None, excluded, _candidate_info(best) if best else None


def _candidate_info(c: dict[str, Any]) -> dict[str, Any]:
    r, pl = c["rule"], c["list_row"]
    return {
        "list_id": pl["id"],
        "list_code": pl["code"],
        "list_name": pl["name"],
        "list_revision": pl["revision"],
        "rule_id": r["id"],
        "sku": r["sku"],
        "unit": r["unit"],
        "min_base_quantity": r["min_base_quantity"],
        "unit_price_cents": r["unit_price_cents"],
        "discount_bps": r["discount_bps"],
        "valid_from": pl["valid_from"],
        "valid_to": pl["valid_to"],
        "status": pl["status"],
        "approver": pl["approver"],
        "approved_at": pl["approved_at"],
    }


def compute_quote(
    conn: sqlite3.Connection,
    *,
    partner_id: str | None,
    partner: str | None,
    sku: str,
    unit: str,
    quantity: int,
    as_of: str | None = None,
) -> dict[str, Any]:
    if as_of is None:
        as_of = conn.execute("SELECT date('now', 'localtime') AS d").fetchone()["d"]
    clean_date(as_of, "as_of")
    quantity = _int_in_range(quantity, "quantity", 1, MAX_QUANTITY)

    prod = _lookup_product(conn, "sku", sku)
    base_unit = prod["unit"]
    uf_info = unit_factor(conn, sku, unit)
    factor = uf_info["unit_factor"]
    base_qty = quantity * factor
    if base_qty > MAX_SAFE_INTEGER:
        raise BizError('INVALID_ARGUMENT', '换算基础数量超出安全整数范围')

    excluded: list[dict[str, Any]] = []

    partner_row = None
    if partner_id is not None:
        partner_row = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (partner_id,)).fetchone()
        if partner_row is None:
            raise BizError("PARTNER_NOT_FOUND", f"未找到客户档案：{partner_id}", {"partner_id": partner_id})
        if partner_row["kind"] != "customer":
            raise BizError("PARTNER_KIND_MISMATCH", f"往来单位 {partner_id} 是供应商，不能按客户销售取价", {"partner_id": partner_id})
        if not partner_row["active"]:
            raise BizError("PARTNER_INACTIVE", f"客户档案 {partner_row['code']}（{partner_row['name']}）已停用，不能开新销售单", {"partner_id": partner_id})

    # 1. Special approved price first (no discount stacking).
    _, ex_special, best_special = _find_special(conn, partner_id, sku, unit, base_qty, as_of)
    excluded.extend(ex_special)
    if best_special is not None:
        unit_price = int(best_special["unit_price_cents"])
        if unit_price < 1:
            raise BizError("PRICE_NOT_FOUND", "特批成交单价不足 1 分")
        total_cents = unit_price * quantity
        if total_cents > MAX_SAFE_INTEGER or unit_price > MAX_PRICE_CENTS:
            raise BizError("INVALID_ARGUMENT", "成交金额超出可精确处理范围")
        quote = {
            "sku": sku, "unit": unit, "quantity": quantity, "unit_factor": factor,
            "base_unit": base_unit, "base_quantity": base_qty,
            "price_source": "special", "price_rule_id": best_special["rule_id"],
            "unit_price_cents": unit_price, "total_cents": total_cents,
            "explanation": f"命中客户已批准特批 {best_special['list_code']}（{unit}，门槛 ≥{best_special['min_base_quantity']}），特批价不叠加折扣",
            "excluded": excluded,
            "base_price_cents": unit_price,
            "discount_bps": 10000,
            "base_rule": None,
            "discount_rule": None,
            "special": best_special,
        }
        for row in conn.execute(
            "SELECT DISTINCT l.code,l.kind FROM trade_price_lists l JOIN trade_price_rules r ON l.id=r.list_id "
            "WHERE l.kind!='special' AND l.active AND l.valid_from<=? AND (l.valid_to IS NULL OR l.valid_to>=?) "
            "AND r.sku=? AND r.unit IN (?,?) AND r.min_base_quantity<=? "
            "AND (l.partner_id=? OR (l.partner_id IS NULL AND (l.price_group IS NULL OR l.price_group=?)))",
            (as_of, as_of, sku, unit, base_unit, base_qty, partner_id, partner_row['price_group']),
        ):
            excluded.append({'code': row['code'], 'reason': '有效特批已命中，不叠加折扣' if row['kind'] == 'discount' else '优先采用已批准的特批价'})
        quote["quote_ref"] = _compute_quote_ref(quote, partner_id, as_of, partner, partner_row)
        return quote

    # 2. Base price tier: customer-specific -> group -> standard.
    customer_tier: list[dict[str, Any]] = []
    group_tier: list[dict[str, Any]] = []
    standard_tier: list[dict[str, Any]] = []
    standard_base_fallback: list[dict[str, Any]] = []

    for pl, exact_rules in _price_rows(conn, "standard", sku, unit):
        all_sku_rules = _all_tier_rules_for_list(conn, pl["id"], sku, factor)
        related = exact_rules or all_sku_rules
        if not related:
            continue
        if not _valid_pl(pl, as_of):
            reason = "价格表已停用" if not pl["active"] else f"价格表不在有效期内（{pl['valid_from']} ~ {pl['valid_to'] or '长期'}）"
            excluded.append({"code": pl["code"], "reason": reason})
            continue
        for r in exact_rules:
            if r["min_base_quantity"] <= base_qty:
                standard_tier.append({"rule": r, "list_row": pl, "resolved_via": "exact"})
            else:
                excluded.append({"code": pl["code"], "reason": f"标准价门槛未满足（需 ≥{r['min_base_quantity']} 基础单位，当前 {base_qty}）"})
        if not any(r['min_base_quantity'] <= base_qty for r in exact_rules):
            # Only eligible exact tiers suppress a base-unit fallback.
            base_rows = [r for r in all_sku_rules if r["unit"] == base_unit]
            fallback_ok = False
            for r in base_rows:
                if r["min_base_quantity"] <= base_qty:
                    standard_base_fallback.append({
                        "rule": r, "list_row": pl, "resolved_via": "base_times_factor",
                        "converted_price_cents": int(r["unit_price_cents"]) * factor,
                    })
                    fallback_ok = True
            if not fallback_ok:
                excluded.append({"code": pl["code"], "reason": f"标准价未配置交易单位 {unit} 或基础单位 {base_unit} 的有效规则"})
        else:
            # exact_rules exist for this unit, no need to fallback on this list
            pass

    if partner_id is not None and partner_row is not None:
        pgroup = partner_row["price_group"]
        for pl, exact_rules in _price_rows(conn, "customer", sku, unit):
            if pl["partner_id"] != partner_id:
                if pl['partner_id'] and exact_rules:
                    excluded.append({"code": pl["code"], "reason": "客户专价属于其他客户"})
                continue
            all_sku_rules = _all_tier_rules_for_list(conn, pl["id"], sku, factor)
            if not _valid_pl(pl, as_of):
                excluded.append({"code": pl["code"], "reason": "客户专价已停用或不在有效期内"})
                continue
            for r in exact_rules:
                if r["min_base_quantity"] <= base_qty:
                    customer_tier.append({"rule": r, "list_row": pl, "resolved_via": "exact"})
                else:
                    excluded.append({"code": pl["code"], "reason": f"客户专价门槛未满足（需 ≥{r['min_base_quantity']}）"})
            if not any(r['min_base_quantity'] <= base_qty for r in exact_rules):
                matched_base = False
                for r in all_sku_rules:
                    if r["unit"] == base_unit and r["min_base_quantity"] <= base_qty:
                        customer_tier.append({"rule": r, "list_row": pl, "resolved_via": "base_times_factor", "converted_price_cents": int(r["unit_price_cents"]) * factor})
                        matched_base = True
                if not matched_base and all_sku_rules:
                    excluded.append({"code": pl["code"], "reason": f"客户专价无匹配单位 {unit} 且未配置可用的基础单位价"})

        if pgroup:
            for pl, exact_rules in _price_rows(conn, "customer", sku, unit):
                if pl["partner_id"] is not None or (pl["price_group"] or None) != pgroup:
                    continue
                all_sku_rules = _all_tier_rules_for_list(conn, pl["id"], sku, factor)
                if not _valid_pl(pl, as_of):
                    excluded.append({"code": pl["code"], "reason": "客户组价已停用或不在有效期内"})
                    continue
                for r in exact_rules:
                    if r["min_base_quantity"] <= base_qty:
                        group_tier.append({"rule": r, "list_row": pl, "resolved_via": "exact"})
                    else:
                        excluded.append({"code": pl["code"], "reason": f"客户组价门槛未满足（需 ≥{r['min_base_quantity']}）"})
                if not any(r['min_base_quantity'] <= base_qty for r in exact_rules):
                    for r in all_sku_rules:
                        if r["unit"] == base_unit and r["min_base_quantity"] <= base_qty:
                            group_tier.append({"rule": r, "list_row": pl, "resolved_via": "base_times_factor", "converted_price_cents": int(r["unit_price_cents"]) * factor})
            # Also report active group prices that didn't match if partner has no group
        else:
            for pl, exact_rules in _price_rows(conn, "customer", sku, unit):
                if pl["partner_id"] is None and pl["price_group"] and exact_rules and _valid_pl(pl, as_of):
                    excluded.append({"code": pl["code"], "reason": f"客户未设置价格组 {pl['price_group']}"})

    base_best = None
    base_price_cents = 0
    price_source = None
    tier_label = ""
    for label, tier, src in (("客户专价", customer_tier, "customer"), ("客户组价", group_tier, "group")):
        best, ex = _pick_best_rule(tier)
        excluded.extend(ex)
        if best is not None:
            base_best = best
            price_source = src
            tier_label = label
            base_price_cents = best.get('converted_price_cents', int(best['rule']['unit_price_cents']))
            lower = standard_tier + standard_base_fallback + (group_tier if src == 'customer' else [])
            excluded.extend({'code': c['list_row']['code'], 'reason': f'优先采用{label}'} for c in lower)
            break

    if base_best is None:
        best_std, ex_std = _pick_best_rule(standard_tier)
        excluded.extend(ex_std)
        if best_std is None:
            best_std, ex_std_fb = _pick_best_rule(standard_base_fallback)
            excluded.extend(ex_std_fb)
        if best_std is not None:
            base_best = best_std
            price_source = "standard"
            tier_label = "标准售价"
            base_price_cents = best_std.get("converted_price_cents", int(best_std["rule"]["unit_price_cents"]))

    if base_best is None:
        raise BizError(
            "PRICE_NOT_FOUND",
            f"未找到商品 {sku}（单位 {unit}，基础数量 {base_qty}）的可用销售基准价，且无有效特批",
            {"sku": sku, "unit": unit, "base_quantity": base_qty, "partner_id": partner_id, "excluded": excluded},
        )

    # 3. Discount tier: customer-specific discount -> group discount -> general discount.
    discount_best = None
    cust_disc, grp_disc, gen_disc = [], [], []
    for pl, exact_rules in _price_rows(conn, "discount", sku, unit):
        is_cust = partner_id is not None and pl["partner_id"] == partner_id
        is_grp = (
            partner_row is not None and partner_row["price_group"] is not None
            and pl["partner_id"] is None and pl["price_group"] == partner_row["price_group"]
        )
        is_gen = pl["partner_id"] is None and not pl["price_group"]
        if not (is_cust or is_grp or is_gen):
            continue
        if not exact_rules:
            excluded.append({"code": pl["code"], "reason": f"折扣只匹配指定交易单位（未配置 {unit}）"})
            continue
        if not _valid_pl(pl, as_of):
            if is_cust or is_grp or is_gen:
                excluded.append({"code": pl["code"], "reason": "折扣表已停用或不在有效期内"})
            continue
        if not (is_cust or is_grp or is_gen):
            continue
        for r in exact_rules:
            if r["min_base_quantity"] <= base_qty:
                item = {"rule": r, "list_row": pl}
                if is_cust:
                    cust_disc.append(item)
                elif is_grp:
                    grp_disc.append(item)
                else:
                    gen_disc.append(item)
            elif is_cust or is_grp or is_gen:
                excluded.append({"code": pl["code"], "reason": f"折扣门槛未满足（需 ≥{r['min_base_quantity']} 基础单位，当前 {base_qty}）"})

    for label, t in (("customer", cust_disc), ("group", grp_disc), ("standard", gen_disc)):
        best, ex = _pick_best_rule(t)
        excluded.extend(ex)
        if best is not None:
            discount_best = best
            lower = (grp_disc + gen_disc) if label == 'customer' else (gen_disc if label == 'group' else [])
            excluded.extend({'code': c['list_row']['code'], 'reason': '已采用更具体的折扣，不能叠加'} for c in lower)
            break

    bps = 10000
    final_price = base_price_cents
    discount_info = None
    if discount_best is not None:
        bps = int(discount_best["rule"]["discount_bps"])
        final_price = (base_price_cents * bps + 5000) // 10000
        discount_info = _candidate_info(discount_best)

    if final_price < 1:
        raise BizError(
            "PRICE_NOT_FOUND",
            f"折扣后单价不足 1 分（基准 {base_price_cents} 分 × {bps}/10000 = {final_price} 分），拒绝静默赠送",
            {"base_price_cents": base_price_cents, "discount_bps": bps},
        )
    total_cents = final_price * quantity
    if total_cents > MAX_SAFE_INTEGER or final_price > MAX_PRICE_CENTS:
        raise BizError("INVALID_ARGUMENT", "成交金额超出可精确处理范围")

    # The line references the last rule; its snapshot also retains the base tier.
    final_source = "discount" if discount_best is not None else price_source
    rule_id = discount_best["rule"]["id"] if discount_best is not None else base_best["rule"]["id"]

    base_info = _candidate_info(base_best)
    base_desc = f"{tier_label} {base_best['list_row']['code']}（基准 {base_price_cents} 分/{unit}）"
    if base_best.get("resolved_via") == "base_times_factor":
        base_desc += f"[由基础单位 {base_unit} 价 {base_best['rule']['unit_price_cents']} 分×{factor}]"
    disc_desc = f"叠加折扣 {discount_best['list_row']['code']}（{bps} bps = {bps / 1000:.2f} 折）" if discount_best is not None else "未命中折扣"

    quote = {
        "sku": sku, "unit": unit, "quantity": quantity, "unit_factor": factor,
        "base_unit": base_unit, "base_quantity": base_qty,
        "price_source": final_source, "price_rule_id": rule_id,
        "unit_price_cents": final_price, "total_cents": total_cents,
        "explanation": f"{base_desc}；{disc_desc}；最终单价 {final_price} 分/{unit} × {quantity} = {total_cents} 分",
        "excluded": excluded,
        "base_price_cents": base_price_cents,
        "discount_bps": bps,
        "base_price_source": price_source,
        "base_rule": base_info,
        "discount_rule": discount_info,
        "special": None,
    }
    quote["quote_ref"] = _compute_quote_ref(quote, partner_id, as_of, partner, partner_row)
    return quote


def _compute_quote_ref(quote: dict[str, Any], partner_id: str | None, as_of: str,
                       partner: str | None, customer: sqlite3.Row | None) -> str:
    payload = {
        'v': 2,
        'customer_revision': customer['revision'] if customer is not None else None,
        'partner_text': partner,
        "as_of": as_of,
        "partner_id": partner_id,
        "sku": quote["sku"],
        "unit": quote["unit"],
        "quantity": quote["quantity"],
        "unit_factor": quote["unit_factor"],
        "base_unit": quote["base_unit"],
        "base_quantity": quote["base_quantity"],
        "price_source": quote["price_source"],
        "price_rule_id": quote["price_rule_id"],
        "unit_price_cents": quote["unit_price_cents"],
        "total_cents": quote["total_cents"],
        "base_price_cents": quote["base_price_cents"],
        "discount_bps": quote["discount_bps"],
        "base_rule_id": (quote.get("base_rule") or {}).get("rule_id"),
        "base_list_rev": (quote.get("base_rule") or {}).get("list_revision"),
        "discount_rule_id": (quote.get("discount_rule") or {}).get("rule_id"),
        "discount_list_rev": (quote.get("discount_rule") or {}).get("list_revision"),
        "special_rule_id": (quote.get("special") or {}).get("rule_id"),
        "special_list_rev": (quote.get("special") or {}).get("list_revision"),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    return f"Q-{digest[:32]}"


def _quote_public(quote: dict[str, Any], source: str | None = None) -> dict[str, Any]:
    out = dict(quote)
    if source in AI_SOURCES:
        # Models receive the minimum needed to bind an automatic sale to a quote.
        keep = {
            "sku", "unit", "quantity", "unit_factor", "base_unit", "base_quantity",
            "price_source", "unit_price_cents", "total_cents", "quote_ref", "as_of",
        }
        out = {k: v for k, v in out.items() if k in keep}
    return out


def resolve_price_data(conn: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    _check_keys(args, {"sku", "unit", "quantity"}, {"partner_id", "partner", "as_of", "price_mode", "unit_price_cents"})
    partner_id = _opt_text(args, "partner_id", 64)
    partner = _opt_text(args, "partner", 200)
    if partner_id is not None and partner is not None:
        raise BizError("INVALID_ARGUMENT", "partner_id 与 partner 互斥，不能同时传")
    sku = _clean_text(args["sku"], "sku", 64)
    unit = _clean_text(args["unit"], "unit", 32)
    quantity = _int_in_range(args["quantity"], "quantity", 1, MAX_QUANTITY)
    as_of = clean_date(args["as_of"], "as_of") if args.get("as_of") is not None else conn.execute("SELECT date('now', 'localtime') AS d").fetchone()["d"]
    try:
        quote = compute_quote(conn, partner_id=partner_id, partner=partner, sku=sku, unit=unit, quantity=quantity, as_of=as_of)
    except BizError as exc:
        if source not in AI_SOURCES:
            raise
        raise BizError(exc.code, exc.message, {'sku': sku, 'unit': unit}) from exc
    out = _quote_public(quote, source)
    out["as_of"] = as_of
    return out


def prepare_trade(
    conn: sqlite3.Connection,
    kind: str,
    partner_id: str | None,
    partner: str | None,
    lines: list[dict[str, Any]],
    *,
    as_of: str,
    source: str,
) -> dict[str, Any]:
    """Contract v1 for warehouse posting (called inside the stock write transaction).

    Never commits, never opens a connection, never writes stock. Raises BizError on failure.
    """
    if kind not in ("purchase", "sale"):
        raise BizError("INVALID_ARGUMENT", "kind 仅支持 purchase 或 sale", {"kind": kind})
    clean_date(as_of, "as_of")
    if partner_id is not None and partner is not None:
        raise BizError("INVALID_ARGUMENT", "partner_id 与 partner 互斥，不能同时传")
    if not isinstance(lines, list) or not lines:
        raise BizError("INVALID_ARGUMENT", "明细 lines 必须是非空数组")

    partner_snapshot = None
    resolved_partner_name = partner
    prow = None
    if partner_id is not None:
        prow = _get_partner_for_trade(conn, partner_id)
        expected_kind = "customer" if kind == "sale" else "supplier"
        if prow["kind"] != expected_kind:
            raise BizError(
                "PARTNER_KIND_MISMATCH",
                f"{'销售' if kind == 'sale' else '采购'}单只能选择{'客户' if expected_kind == 'customer' else '供应商'}档案（{partner_id} 为 {prow['kind']}）",
                {"partner_id": partner_id},
            )
        if not prow["active"]:
            raise BizError(
                "PARTNER_INACTIVE",
                f"往来单位 {prow['code']}（{prow['name']}）已停用，不能办理新开单（原单退货除外）",
                {"partner_id": partner_id},
            )
        resolved_partner_name = prow["name"]
        partner_snapshot = {
            "id": prow["id"], "kind": prow["kind"], "code": prow["code"], "name": prow["name"],
            "contact": prow["contact"], "phone": prow["phone"], "address": prow["address"],
        }
    else:
        # 旧文本往来保持原文，不自动挂同名账户，不命中客户专价。
        if partner is not None:
            partner = _clean_text(partner, "partner", MAX_PARTNER_LEN)
            resolved_partner_name = partner
            partner_snapshot = None

    # Precompute whether any active sale strategy exists for policy bypass check (computed lazily once).
    out_lines: list[dict[str, Any]] = []
    for idx, raw in enumerate(lines):
        if not isinstance(raw, dict):
            raise BizError("INVALID_ARGUMENT", f"第 {idx + 1} 行明细必须是对象")
        line_no = idx + 1
        try:
            sel_key, sel_val = _product_selector(raw)
            prod = _lookup_product(conn, sel_key, sel_val)
            sku = prod["sku"]
            unit = raw.get("unit") or prod["unit"]
            unit = _clean_text(unit, "unit", MAX_UNIT_LEN)
            qty = _int_in_range(raw.get("quantity"), "quantity", 1, MAX_QUANTITY)
            uf = unit_factor(conn, sku, unit)
            factor = uf["unit_factor"]
            base_unit = uf["base_unit"]
            base_qty = qty * factor
            if base_qty > MAX_SAFE_INTEGER:
                raise BizError("INVALID_ARGUMENT", "换算基础数量超出安全整数范围")

            price_mode = raw.get("price_mode") or ("manual" if raw.get("unit_price_cents") is not None else "auto")
            if price_mode not in ("manual", "auto"):
                raise BizError("INVALID_ARGUMENT", "price_mode 只能是 manual 或 auto")

            if kind == "purchase":
                if price_mode == "auto" and raw.get("unit_price_cents") is None:
                    # Purchase uses confirmed purchase price (manual). Auto is not used for purchase discounts.
                    raise BizError("INVALID_ARGUMENT", "采购只使用确认的进货价，请提供正整数 unit_price_cents（price_mode=manual）")
                price = raw.get("unit_price_cents")
                if price is None:
                    # Legacy purchase without explicit price cannot guess a price
                    raise BizError("INVALID_ARGUMENT", "采购必须明确提供正整数进货单价 unit_price_cents")
                price = _int_in_range(price, "unit_price_cents", 1, MAX_PRICE_CENTS)
                total = qty * price
                if total > MAX_SAFE_INTEGER:
                    raise BizError("INVALID_ARGUMENT", "行金额超出可精确处理范围")
                prepared = {
                    **raw,
                    "sku": sku, "name": prod["name"], "unit": unit, "quantity": qty,
                    "unit_factor": factor, "base_unit": base_unit, "base_quantity": base_qty,
                    "unit_price_cents": price, "total_cents": total,
                    "price_source": "manual", "price_rule_id": None,
                    "price_snapshot": {"mode": "manual", "unit_price_cents": price, "total_cents": total, "as_of": as_of},
                }
                prepared.pop("name_key", None)
                if "name" in raw and sel_key == "sku":
                    pass
                out_lines.append(prepared)
                continue

            # sale
            if price_mode == "manual":
                price = raw.get("unit_price_cents")
                if price is None:
                    raise BizError("INVALID_ARGUMENT", "手工价模式必须提供正整数 unit_price_cents")
                price = _int_in_range(price, "unit_price_cents", 1, MAX_PRICE_CENTS)
                # 有策略的客户销售不允许通过手工价绕过特批。
                if partner_id is not None:
                    special = conn.execute(
                        "SELECT id FROM trade_price_lists WHERE kind='special' AND status='approved' AND active=1 "
                        "AND partner_id=? AND valid_from<=? AND (valid_to IS NULL OR valid_to>=?) "
                        "AND EXISTS (SELECT 1 FROM trade_price_rules r WHERE r.list_id=trade_price_lists.id AND r.sku=? AND r.unit=? AND r.min_base_quantity<=?) LIMIT 1",
                        (partner_id, as_of, as_of, sku, unit, base_qty),
                    ).fetchone()
                    if special is not None:
                        raise BizError(
                            "SPECIAL_PRICE_POLICY",
                            f"客户 {partner_id} 对该商品存在已批准特批价策略，不允许通过手工价绕过特批（请使用 price_mode=auto）",
                            {"partner_id": partner_id, "sku": sku},
                        )
                total = qty * price
                if total > MAX_SAFE_INTEGER:
                    raise BizError("INVALID_ARGUMENT", "行金额超出可精确处理范围")
                prepared = {
                    **raw,
                    "sku": sku, "name": prod["name"], "unit": unit, "quantity": qty,
                    "unit_factor": factor, "base_unit": base_unit, "base_quantity": base_qty,
                    "unit_price_cents": price, "total_cents": total,
                    "price_source": "manual", "price_rule_id": None,
                    "price_snapshot": {"mode": "manual", "unit_price_cents": price, "total_cents": total, "as_of": as_of},
                }
                out_lines.append(prepared)
                continue

            # price_mode == "auto"
            quote_ref = raw.get("quote_ref")
            if not quote_ref or not isinstance(quote_ref, str) or not quote_ref.strip():
                raise BizError("PRICE_CHANGED", "自动取价（price_mode=auto）必须提供 resolve_price 返回的 quote_ref", {"field": "quote_ref"})
            if raw.get("unit_price_cents") is not None:
                raise BizError("INVALID_ARGUMENT", "自动取价模式不能同时传入 unit_price_cents")

            try:
                quote = compute_quote(conn, partner_id=partner_id, partner=partner, sku=sku, unit=unit, quantity=qty, as_of=as_of)
            except BizError as exc:
                if exc.code != 'PRICE_NOT_FOUND':
                    raise
                raise BizError('PRICE_CHANGED', '原报价已失效，请重新试算并确认。') from exc
            if quote["quote_ref"] != quote_ref:
                raise BizError(
                    "PRICE_CHANGED",
                    "报价已变化（客户、单位、数量、报价版本或价格规则已改变），请重新获取报价确认后再提交",
                    {
                        "expected_quote_ref": quote_ref,
                        "current_quote_ref": quote["quote_ref"],
                        "current_unit_price_cents": quote["unit_price_cents"],
                        "current_total_cents": quote["total_cents"],
                        "explanation": quote["explanation"],
                    },
                )

            price = int(quote["unit_price_cents"])
            total = int(quote["total_cents"])
            special_info = quote.get("special")
            price_snapshot = {
                "mode": "auto",
                "as_of": as_of,
                "quote_ref": quote["quote_ref"],
                "base_price_source": quote.get("base_price_source", quote["price_source"]),
                "base_price_cents": quote["base_price_cents"],
                "discount_bps": quote["discount_bps"],
                "base_rule": quote.get("base_rule"),
                "discount_rule": quote.get("discount_rule"),
                "special_ref": {
                    "list_id": special_info["list_id"], "list_code": special_info["list_code"],
                    "rule_id": special_info["rule_id"], "approver": special_info.get("approver"),
                    "approved_at": special_info.get("approved_at"),
                } if special_info else None,
            }
            prepared = {
                "sku": sku, "name": prod["name"], "unit": unit, "quantity": qty,
                "unit_factor": factor, "base_unit": base_unit, "base_quantity": base_qty,
                "unit_price_cents": price, "total_cents": total,
                "price_source": quote["price_source"], "price_rule_id": quote["price_rule_id"],
                "price_snapshot": price_snapshot,
            }
            for wkey in ("warehouse_id", "location_id"):
                if raw.get(wkey) is not None:
                    prepared[wkey] = raw[wkey]
            out_lines.append(prepared)
        except BizError as exc:
            details = dict(exc.details) if isinstance(exc.details, dict) else {}
            details["line_no"] = line_no
            raise BizError(exc.code, f"第 {line_no} 行：{exc.message}", details) from exc

    return {
        "partner_id": partner_id,
        "partner": resolved_partner_name,
        "partner_snapshot": partner_snapshot,
        "lines": out_lines,
    }


def _get_partner_for_trade(conn: sqlite3.Connection, partner_id: str):
    row = conn.execute("SELECT * FROM trade_partners WHERE id = ?", (partner_id,)).fetchone()
    if row is None:
        raise BizError("PARTNER_NOT_FOUND", f"未找到往来单位：{partner_id}", {"partner_id": partner_id})
    return row
