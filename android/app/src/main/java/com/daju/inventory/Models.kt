package com.daju.inventory

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

data class User(
    val id: String, val username: String, val displayName: String,
    val role: String, val roleLabel: String,
)

data class Caps(
    val viewPrices: Boolean, val manageDrafts: Boolean,
    val approve: Boolean, val scanPrice: Boolean = true,
)

data class Warehouse(val id: String, val name: String)

data class Product(
    val sku: String, val name: String, val spec: String, val barcode: String,
    val unit: String, val brand: String, val category: String,
    val stock: Int, val salePriceCents: Int?,
)

data class ProductsPage(
    val items: List<Product>, val total: Int, val page: Int, val limit: Int, val priceVisible: Boolean,
)

data class ScanInfo(
    val code: String, val matchedBy: String, val matchedBarcode: String?,
    val matchedUnit: String, val unitFactor: Int, val baseUnit: String,
    val unitPriceCents: Int?, val unitPriceEstimated: Boolean,
)

data class ScanResult(val product: Product, val scan: ScanInfo)

data class Partner(val id: String, val code: String, val name: String, val phone: String)

data class UnitOption(val unit: String, val unitFactor: Int)
data class LocationOption(val id: String, val code: String, val name: String)

data class OptionsResult(
    val units: List<UnitOption>, val baseUnit: String, val defaultUnit: String,
    val locations: List<LocationOption>,
)

data class QuoteResult(
    val unitPriceCents: Int?, val totalCents: Long?, val quoteRef: String, val priceSource: String,
)

data class DraftSummary(
    val id: String, val docNo: String, val kind: String, val status: String, val rawStatus: String,
    val partner: String, val maker: String, val totalCents: Long, val note: String,
    val createdAt: String, val updatedAt: String, val revision: Int, val lineCount: Int, val editable: Boolean,
    val postedDocumentId: String,
)

data class DraftLine(
    val sku: String, val name: String, val unit: String, val quantity: Int,
    val unitPriceCents: Int?, val priceMode: String, val quoteRef: String,
    val warehouseId: String, val locationId: String,
)

data class DraftDetail(
    val id: String, val docNo: String, val kind: String, val status: String, val rawStatus: String,
    val partnerId: String, val partner: String, val warehouseId: String, val maker: String,
    val reviewer: String, val totalCents: Long, val note: String,
    val createdAt: String, val updatedAt: String, val revision: Int,
    val editable: Boolean, val mobileEditable: Boolean, val lines: List<DraftLine>,
)

data class DraftsPage(
    val items: List<DraftSummary>,
    val pending: Int, val posted: Int, val void: Int,
)

// ---------------- JSON helpers ----------------
fun JSONObject.str(key: String, def: String = ""): String {
    if (!has(key) || isNull(key)) return def
    return optString(key, def)
}

fun JSONObject.intOrNull(key: String): Int? {
    if (!has(key) || isNull(key)) return null
    return try { optInt(key) } catch (_: Exception) { null }
}

fun JSONObject.longOrNull(key: String): Long? {
    if (!has(key) || isNull(key)) return null
    return try { optLong(key) } catch (_: Exception) { null }
}

fun JSONObject.bool(key: String, def: Boolean = false): Boolean {
    if (!has(key) || isNull(key)) return def
    return optBoolean(key, def)
}

fun parseUser(o: JSONObject) = User(
    id = o.str("id"), username = o.str("username"), displayName = o.str("display_name"),
    role = o.str("role"), roleLabel = o.str("role_label"),
)

fun parseCaps(o: JSONObject?) = Caps(
    viewPrices = o?.bool("view_prices") ?: false,
    manageDrafts = o?.bool("manage_drafts") ?: false,
    approve = o?.bool("approve") ?: false,
    scanPrice = o?.bool("scan_price", true) ?: true,
)

fun parseProduct(o: JSONObject) = Product(
    sku = o.str("sku"), name = o.str("name"), spec = o.str("spec"), barcode = o.str("barcode"),
    unit = o.str("unit"), brand = o.str("brand"), category = o.str("category"),
    stock = o.optInt("stock", 0), salePriceCents = o.intOrNull("sale_price_cents"),
)

fun parseScanResult(data: JSONObject): ScanResult {
    val product = parseProduct(data.optJSONObject("product") ?: JSONObject())
    val s = data.optJSONObject("scan") ?: JSONObject()
    val matchedUnit = s.str("matched_unit").ifBlank { product.unit }
    return ScanResult(
        product = product,
        scan = ScanInfo(
            code = s.str("code"),
            matchedBy = s.str("matched_by"),
            matchedBarcode = if (s.has("matched_barcode") && !s.isNull("matched_barcode")) s.str("matched_barcode").ifBlank { null } else null,
            matchedUnit = matchedUnit,
            unitFactor = s.optInt("unit_factor", 1).coerceAtLeast(1),
            baseUnit = s.str("base_unit").ifBlank { product.unit },
            unitPriceCents = s.intOrNull("unit_price_cents"),
            unitPriceEstimated = s.bool("unit_price_estimated"),
        ),
    )
}

fun parseProductsPage(data: JSONObject): ProductsPage {
    val items = mutableListOf<Product>()
    data.optJSONArray("items")?.let { arr ->
        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { items.add(parseProduct(it)) }
    }
    return ProductsPage(
        items = items, total = data.optInt("total", items.size),
        page = data.optInt("page", 1), limit = data.optInt("limit", 30),
        priceVisible = data.bool("price_visible"),
    )
}

fun parseOptions(data: JSONObject): OptionsResult {
    val units = mutableListOf<UnitOption>()
    data.optJSONArray("units")?.let { arr ->
        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let {
            units.add(UnitOption(it.str("unit"), it.optInt("unit_factor", 1)))
        }
    }
    val locs = mutableListOf<LocationOption>()
    data.optJSONArray("locations")?.let { arr ->
        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let {
            locs.add(LocationOption(it.str("id"), it.str("code"), it.str("name")))
        }
    }
    return OptionsResult(units, data.str("base_unit"), data.str("default_unit"), locs)
}

fun parseQuote(data: JSONObject) = QuoteResult(
    unitPriceCents = data.intOrNull("unit_price_cents"),
    totalCents = data.longOrNull("total_cents"),
    quoteRef = data.str("quote_ref"),
    priceSource = data.str("price_source"),
)

fun parsePartner(o: JSONObject) = Partner(
    id = o.str("id"), code = o.str("code"), name = o.str("name"), phone = o.str("phone"),
)

fun parseDraftSummary(o: JSONObject) = DraftSummary(
    id = o.str("id"), docNo = o.str("doc_no"), kind = o.str("kind"),
    status = o.str("status"), rawStatus = o.str("raw_status"),
    partner = o.str("partner"), maker = o.str("maker"),
    totalCents = o.optLong("total_cents", 0), note = o.str("note"),
    createdAt = o.str("created_at"), updatedAt = o.str("updated_at"), revision = o.optInt("revision", 1),
    lineCount = o.optInt("line_count", 0), editable = o.bool("editable"),
    postedDocumentId = o.str("posted_document_id"),
)

fun parseDraftDetail(o: JSONObject): DraftDetail {
    val lines = mutableListOf<DraftLine>()
    o.optJSONArray("lines")?.let { arr ->
        for (i in 0 until arr.length()) {
            val l = arr.optJSONObject(i) ?: continue
            lines.add(DraftLine(
                sku = l.str("sku"), name = l.str("name"), unit = l.str("unit"),
                quantity = l.optInt("quantity", 1), unitPriceCents = l.intOrNull("unit_price_cents"),
                priceMode = l.str("price_mode", "manual"), quoteRef = l.str("quote_ref"),
                warehouseId = l.str("warehouse_id"), locationId = l.str("location_id"),
            ))
        }
    }
    return DraftDetail(
        id = o.str("id"), docNo = o.str("doc_no"), kind = o.str("kind"),
        status = o.str("status"), rawStatus = o.str("raw_status"),
        partnerId = o.str("partner_id"), partner = o.str("partner"),
        warehouseId = o.str("warehouse_id"), maker = o.str("maker"), reviewer = o.str("reviewer"),
        totalCents = o.optLong("total_cents", 0), note = o.str("note"),
        createdAt = o.str("created_at"), updatedAt = o.str("updated_at"),
        revision = o.optInt("revision", 1), editable = o.bool("editable"),
        mobileEditable = o.bool("mobile_editable"), lines = lines,
    )
}

// ---------------- formatting ----------------
fun kindLabel(kind: String): String = when (kind) {
    "sale" -> "销售出库"
    "purchase" -> "采购入库"
    "sale_return" -> "销售退货"
    "purchase_return" -> "采购退货"
    "transfer" -> "库存调拨"
    "stocktake" -> "库存盘点"
    else -> kind
}

fun statusLabel(status: String): String = when (status) {
    "pending", "draft", "posting" -> "待审核"
    "posted" -> "已过账"
    "void" -> "已作废"
    else -> status
}

/** 去掉小数尾零：18.85 → 18.85，18.80 → 18.8，18.00 → 18 */
fun trimYuan(text: String): String {
    if (!text.contains('.')) return text
    return text.trimEnd('0').trimEnd('.')
}

fun formatUnitPrice(cents: Int?): String {
    if (cents == null) return "—"
    return trimYuan(String.format(Locale.US, "%.2f", cents / 100.0))
}

fun formatUnitPriceYuan(cents: Int?): String = "¥" + formatUnitPrice(cents)

fun formatTotal(cents: Long?): String {
    if (cents == null) return "—"
    return String.format(Locale.US, "¥%.2f", cents / 100.0)
}

/** 解析输入的元金额为分；非法返回 null（最多两位小数，非负） */
fun parseYuanToCents(text: String): Int? {
    val s = text.trim()
    if (s.isEmpty() || !Regex("^\\d{1,9}(\\.\\d{1,2})?$").matches(s)) return null
    val parts = s.split('.')
    val yuan = parts[0].toLongOrNull() ?: return null
    val frac = if (parts.size > 1) (parts[1] + "00").substring(0, 2).toLongOrNull() ?: return null else 0L
    val cents = yuan * 100 + frac
    if (cents > Int.MAX_VALUE) return null
    return cents.toInt()
}

fun prettyTime(raw: String): String {
    if (raw.length >= 19) return raw.substring(0, 10) + " " + raw.substring(11, 16)
    if (raw.length >= 16) return raw.substring(0, 16).replace('T', ' ')
    return raw
}
