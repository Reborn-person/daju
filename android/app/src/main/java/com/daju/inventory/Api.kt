package com.daju.inventory

import android.content.Context
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class ApiException(val code: String, message: String, val httpStatus: Int = 0) : Exception(message)
class UnauthorizedException(message: String = "登录已失效，请重新登录") : Exception(message)

data class Session(
    val serverUrl: String,
    val token: String,
    val user: User,
    val caps: Caps,
    val shopTitle: String,
    val shopTel: String,
    val warehouses: List<Warehouse>,
    val defaultWarehouseId: String,
)

class SessionStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("daju_session", Context.MODE_PRIVATE)

    fun load(): Session? {
        val raw = prefs.getString("session", null) ?: return null
        return try { sessionFromJson(JSONObject(raw)) } catch (_: Exception) { null }
    }

    fun save(session: Session) {
        prefs.edit()
            .putString("session", sessionToJson(session).toString())
            .putString("server_url", session.serverUrl)
            .apply()
    }

    fun clear() {
        prefs.edit().remove("session").apply()
    }

    fun savedServer(default: String): String =
        prefs.getString("server_url", null)?.takeIf { it.isNotBlank() } ?: default
}

private fun sessionToJson(s: Session): JSONObject = JSONObject()
    .put("serverUrl", s.serverUrl)
    .put("token", s.token)
    .put("user", JSONObject()
        .put("id", s.user.id).put("username", s.user.username)
        .put("display_name", s.user.displayName).put("role", s.user.role)
        .put("role_label", s.user.roleLabel))
    .put("caps", JSONObject()
        .put("view_prices", s.caps.viewPrices).put("manage_drafts", s.caps.manageDrafts)
        .put("approve", s.caps.approve).put("scan_price", s.caps.scanPrice))
    .put("shopTitle", s.shopTitle)
    .put("shopTel", s.shopTel)
    .put("warehouses", JSONArray().apply {
        s.warehouses.forEach { put(JSONObject().put("id", it.id).put("name", it.name)) }
    })
    .put("defaultWarehouseId", s.defaultWarehouseId)

private fun sessionFromJson(o: JSONObject): Session {
    val whs = mutableListOf<Warehouse>()
    o.optJSONArray("warehouses")?.let { arr ->
        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { whs.add(Warehouse(it.str("id"), it.str("name"))) }
    }
    return Session(
        serverUrl = o.str("serverUrl"),
        token = o.str("token"),
        user = parseUser(o.optJSONObject("user") ?: JSONObject()),
        caps = parseCaps(o.optJSONObject("caps")),
        shopTitle = o.str("shopTitle", "大橘进销存"),
        shopTel = o.str("shopTel"),
        warehouses = whs,
        defaultWarehouseId = o.str("defaultWarehouseId"),
    )
}

class ApiClient {
    private val http = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .build()
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    fun normalizeServer(input: String): String {
        var s = input.trim().trimEnd('/')
        if (s.isEmpty()) return ""
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "https://$s"
        return s
    }

    fun call(serverUrl: String, method: String, path: String, token: String? = null, body: JSONObject? = null): JSONObject {
        val builder = Request.Builder().url(serverUrl.trimEnd('/') + path)
        if (!token.isNullOrBlank()) builder.header("Authorization", "Bearer $token")
        if (method == "POST") {
            builder.post((body?.toString() ?: "{}").toRequestBody(jsonType))
        } else {
            builder.get()
        }
        try {
            http.newCall(builder.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                val obj = try {
                    JSONObject(text)
                } catch (_: Exception) {
                    JSONObject().put("ok", false).put("error",
                        JSONObject().put("code", "BAD_RESPONSE").put("message", "服务器返回格式异常（HTTP ${resp.code}）"))
                }
                val ok = obj.optBoolean("ok", false)
                if (resp.code == 401 && !token.isNullOrBlank()) {
                    val msg = obj.optJSONObject("error")?.optString("message")?.ifBlank { null } ?: "登录已失效，请重新登录"
                    throw UnauthorizedException(msg)
                }
                if (!ok) {
                    val err = obj.optJSONObject("error")
                    val code = err?.optString("code")?.ifBlank { null } ?: "ERROR"
                    val msg = err?.optString("message")?.ifBlank { null } ?: "请求失败（HTTP ${resp.code}）"
                    throw ApiException(code, msg, resp.code)
                }
                return obj.optJSONObject("data") ?: JSONObject()
            }
        } catch (e: ApiException) {
            throw e
        } catch (e: UnauthorizedException) {
            throw e
        } catch (e: IOException) {
            throw ApiException("NETWORK", "无法连接服务器：${e.message ?: "网络错误"}", 0)
        }
    }
}

class Api {
    private val client = ApiClient()

    private fun enc(v: String): String = URLEncoder.encode(v, "UTF-8")

    fun normalizeServer(input: String): String = client.normalizeServer(input)

    fun login(serverInput: String, username: String, password: String): Session {
        val server = client.normalizeServer(serverInput)
        if (server.isBlank()) throw ApiException("INVALID_SERVER", "请填写服务器地址", 0)
        val data = client.call(server, "POST", "/api/auth/login", null,
            JSONObject().put("username", username).put("password", password))
        val token = data.optString("token")
        if (token.isBlank()) throw ApiException("NO_TOKEN", "服务器未返回登录令牌，请确认服务端程序已升级", 0)
        val user = parseUser(data.optJSONObject("user") ?: JSONObject())
        val boot = client.call(server, "GET", "/api/m/bootstrap", token)
        val shop = boot.optJSONObject("shop") ?: JSONObject()
        val whs = mutableListOf<Warehouse>()
        boot.optJSONArray("warehouses")?.let { arr ->
            for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { whs.add(Warehouse(it.str("id"), it.str("name"))) }
        }
        return Session(
            serverUrl = server, token = token, user = user,
            caps = parseCaps(boot.optJSONObject("caps")),
            shopTitle = shop.str("title", "大橘进销存"), shopTel = shop.str("tel"),
            warehouses = whs, defaultWarehouseId = boot.str("default_warehouse_id"),
        )
    }

    fun logout(session: Session) {
        try { client.call(session.serverUrl, "POST", "/api/auth/logout", session.token, JSONObject()) } catch (_: Exception) { }
    }

    fun products(session: Session, q: String, page: Int, limit: Int = 30): ProductsPage {
        val sb = StringBuilder("/api/m/products?page=$page&limit=$limit")
        if (q.isNotBlank()) sb.append("&q=").append(enc(q.trim()))
        return parseProductsPage(client.call(session.serverUrl, "GET", sb.toString(), session.token))
    }

    fun product(session: Session, sku: String): Product {
        val data = client.call(session.serverUrl, "GET", "/api/m/product?sku=${enc(sku)}", session.token)
        return parseProduct(data.optJSONObject("product") ?: JSONObject())
    }

    fun scan(session: Session, code: String): ScanResult {
        val data = client.call(session.serverUrl, "GET", "/api/m/scan?code=${enc(code)}", session.token)
        return parseScanResult(data)
    }

    fun options(session: Session, kind: String, sku: String, warehouseId: String): OptionsResult {
        val sb = StringBuilder("/api/m/options?kind=${enc(kind)}")
        if (sku.isNotBlank()) sb.append("&sku=").append(enc(sku))
        if (warehouseId.isNotBlank()) sb.append("&warehouse_id=").append(enc(warehouseId))
        return parseOptions(client.call(session.serverUrl, "GET", sb.toString(), session.token))
    }

    fun partners(session: Session, kind: String, q: String): List<Partner> {
        val sb = StringBuilder("/api/m/partners?kind=${enc(kind)}")
        if (q.isNotBlank()) sb.append("&q=").append(enc(q.trim()))
        val data = client.call(session.serverUrl, "GET", sb.toString(), session.token)
        val out = mutableListOf<Partner>()
        data.optJSONArray("items")?.let { arr ->
            for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { out.add(parsePartner(it)) }
        }
        return out
    }

    fun quote(session: Session, sku: String, unit: String, quantity: Int, partnerId: String?): QuoteResult {
        val body = JSONObject().put("sku", sku).put("unit", unit).put("quantity", quantity)
        if (!partnerId.isNullOrBlank()) body.put("partner_id", partnerId)
        val data = client.call(session.serverUrl, "POST", "/api/m/quote", session.token, body)
        return parseQuote(data)
    }

    fun drafts(session: Session, status: String, q: String = "", dateFrom: String = "", dateTo: String = ""): DraftsPage {
        val sb = StringBuilder("/api/m/drafts")
        val params = mutableListOf<String>()
        if (status.isNotBlank()) params.add("status=" + enc(status))
        if (q.isNotBlank()) params.add("q=" + enc(q.trim()))
        if (dateFrom.isNotBlank()) params.add("date_from=" + enc(dateFrom.trim()))
        if (dateTo.isNotBlank()) params.add("date_to=" + enc(dateTo.trim()))
        if (params.isNotEmpty()) sb.append("?").append(params.joinToString("&"))
        val data = client.call(session.serverUrl, "GET", sb.toString(), session.token)
        val items = mutableListOf<DraftSummary>()
        data.optJSONArray("items")?.let { arr ->
            for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { items.add(parseDraftSummary(it)) }
        }
        val counts = data.optJSONObject("counts") ?: JSONObject()
        return DraftsPage(items, counts.optInt("pending", 0), counts.optInt("posted", 0), counts.optInt("void", 0))
    }

    fun draft(session: Session, id: String): DraftDetail {
        val data = client.call(session.serverUrl, "GET", "/api/m/draft?id=${enc(id)}", session.token)
        return parseDraftDetail(data.optJSONObject("draft") ?: JSONObject())
    }

    fun saveDraft(session: Session, body: JSONObject): DraftDetail {
        val data = client.call(session.serverUrl, "POST", "/api/m/drafts/save", session.token, body)
        return parseDraftDetail(data.optJSONObject("draft") ?: JSONObject())
    }

    fun approve(session: Session, id: String, expectedRevision: Int?, requestId: String): String {
        val body = JSONObject().put("id", id).put("request_id", requestId)
        if (expectedRevision != null) body.put("expected_revision", expectedRevision)
        val data = client.call(session.serverUrl, "POST", "/api/m/drafts/approve", session.token, body)
        return data.str("document_id")
    }
}
