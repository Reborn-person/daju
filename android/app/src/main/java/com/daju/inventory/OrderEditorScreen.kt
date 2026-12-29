package com.daju.inventory

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

private data class EditLine(
    val key: Long,
    val sku: String,
    val name: String,
    val unit: String,
    val qty: String,
    val priceYuan: String,
    val priceMode: String,
    val quoteRef: String,
    val units: List<UnitOption>,
)

@Composable
fun OrderEditorScreen(
    session: Session,
    api: Api,
    existingDraftId: String?,
    onBack: (() -> Unit)?,
    onSaved: (String) -> Unit,
    onSessionExpired: () -> Unit,
) {
    var kind by rememberSaveable { mutableStateOf("sale") }
    var docDate by remember { mutableStateOf("") }
    var draftId by remember { mutableStateOf(existingDraftId) }
    var revision by remember { mutableStateOf<Int?>(null) }
    var partner by remember { mutableStateOf<Partner?>(null) }
    var warehouseId by remember {
        mutableStateOf(session.defaultWarehouseId.ifBlank { session.warehouses.firstOrNull()?.id ?: "" })
    }
    var locations by remember { mutableStateOf(listOf<LocationOption>()) }
    var locationId by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }
    val lines = remember { mutableStateListOf<EditLine>() }
    var nextKey by remember { mutableStateOf(1L) }
    var loading by remember { mutableStateOf(existingDraftId != null) }
    var loadError by remember { mutableStateOf("") }
    var blockedReason by remember { mutableStateOf("") }
    var error by remember { mutableStateOf("") }
    var saving by remember { mutableStateOf(false) }
    var showPartnerPicker by remember { mutableStateOf(false) }
    var showProductPicker by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val editing = draftId != null
    val partnerKind = if (kind == "sale") "customer" else "supplier"

    fun loadLocations(whId: String) {
        if (whId.isBlank()) { locations = emptyList(); locationId = ""; return }
        scope.launch {
            try {
                val o = withContext(Dispatchers.IO) { api.options(session, kind, "", whId) }
                locations = o.locations
                if (locations.none { it.id == locationId }) locationId = locations.firstOrNull()?.id ?: ""
            } catch (_: Exception) {
                locations = emptyList()
                locationId = ""
            }
        }
    }

    fun requoteByKey(key: Long, forPartner: Partner?) {
        if (kind != "sale") return
        val idx = lines.indexOfFirst { it.key == key }
        if (idx < 0) return
        val line = lines[idx]
        val qty = line.qty.trim().toIntOrNull()?.coerceAtLeast(1) ?: 1
        scope.launch {
            try {
                val q = withContext(Dispatchers.IO) { api.quote(session, line.sku, line.unit, qty, forPartner?.id) }
                val cents = q.unitPriceCents
                if (cents != null) {
                    val i = lines.indexOfFirst { it.key == key }
                    if (i >= 0) {
                        lines[i] = lines[i].copy(
                            priceYuan = formatUnitPrice(cents),
                            priceMode = if (q.quoteRef.isNotBlank()) "auto" else "manual",
                            quoteRef = q.quoteRef,
                        )
                    }
                }
            } catch (e: UnauthorizedException) {
                onSessionExpired()
            } catch (_: Exception) {
                // 取价失败保留当前价格，可手动填写
            }
        }
    }

    LaunchedEffect(existingDraftId) {
        if (existingDraftId == null) {
            loading = false
            loadLocations(warehouseId)
            return@LaunchedEffect
        }
        loading = true
        loadError = ""
        try {
            val d = withContext(Dispatchers.IO) { api.draft(session, existingDraftId) }
            if (!d.editable || !d.mobileEditable) {
                blockedReason = if (!d.mobileEditable) "手机端只支持编辑销售出库和采购入库单据，请到电脑端处理。"
                else "该单据当前状态不可编辑（已过账或已作废）。"
                loading = false
                return@LaunchedEffect
            }
            kind = d.kind
            docDate = d.createdAt
            draftId = d.id
            revision = d.revision
            partner = if (d.partnerId.isNotBlank()) Partner(d.partnerId, "", d.partner.ifBlank { d.partnerId }, "") else null
            if (d.warehouseId.isNotBlank()) warehouseId = d.warehouseId
            note = d.note
            lines.clear()
            for (ln in d.lines) {
                val opts = try {
                    withContext(Dispatchers.IO) { api.options(session, d.kind, ln.sku, d.warehouseId.ifBlank { warehouseId }) }
                } catch (_: Exception) {
                    OptionsResult(emptyList(), "", "", emptyList())
                }
                lines.add(EditLine(
                    key = nextKey++,
                    sku = ln.sku, name = ln.name, unit = ln.unit, qty = ln.quantity.toString(),
                    priceYuan = ln.unitPriceCents?.let { formatUnitPrice(it) } ?: "",
                    priceMode = ln.priceMode.ifBlank { "manual" }, quoteRef = ln.quoteRef,
                    units = opts.units,
                ))
            }
            val locOpts = try {
                withContext(Dispatchers.IO) { api.options(session, d.kind, "", warehouseId) }
            } catch (_: Exception) {
                OptionsResult(emptyList(), "", "", emptyList())
            }
            locations = locOpts.locations
            val existingLoc = d.lines.firstOrNull { it.locationId.isNotBlank() }?.locationId ?: ""
            locationId = existingLoc.ifBlank { locations.firstOrNull()?.id ?: "" }
            loading = false
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            loadError = e.message ?: "读取单据失败"
            loading = false
        }
    }

    fun selectPartner(p: Partner?) {
        partner = p
        if (kind == "sale") {
            // 只对原本使用自动报价的行重新取价，保留经理手输的临时价
            val keys = lines.filter { it.priceMode == "auto" }.map { it.key }
            keys.forEach { key ->
                val idx = lines.indexOfFirst { it.key == key }
                if (idx >= 0) lines[idx] = lines[idx].copy(priceMode = "manual", quoteRef = "")
                requoteByKey(key, p)
            }
        }
    }

    fun addProduct(p: Product) {
        val key = nextKey++
        scope.launch {
            var units: List<UnitOption> = emptyList()
            var unit = p.unit
            var priceYuan = ""
            var priceMode = "manual"
            var quoteRef = ""
            try {
                val opts = withContext(Dispatchers.IO) { api.options(session, kind, p.sku, warehouseId) }
                units = opts.units
                unit = opts.defaultUnit.ifBlank { opts.baseUnit.ifBlank { p.unit } }
                if (kind == "sale") {
                    try {
                        val q = withContext(Dispatchers.IO) { api.quote(session, p.sku, unit, 1, partner?.id) }
                        val cents = q.unitPriceCents
                        if (cents != null) {
                            priceYuan = formatUnitPrice(cents)
                            quoteRef = q.quoteRef
                            priceMode = if (quoteRef.isNotBlank()) "auto" else "manual"
                        }
                    } catch (e: UnauthorizedException) {
                        throw e
                    } catch (_: Exception) {
                        // 无匹配价：用商品档案售价作为手输价起点，可自行修改
                        if (priceYuan.isBlank() && p.salePriceCents != null) {
                            priceYuan = formatUnitPrice(p.salePriceCents)
                        }
                    }
                }
            } catch (e: UnauthorizedException) {
                onSessionExpired()
                return@launch
            } catch (_: Exception) {
            }
            lines.add(EditLine(key, p.sku, p.name.ifBlank { p.sku }, unit, "1", priceYuan, priceMode, quoteRef, units))
        }
    }

    fun save() {
        if (saving) return
        error = ""
        if (lines.isEmpty()) { error = "请至少添加一行商品"; return }
        val arr = JSONArray()
        for ((idx, ln) in lines.withIndex()) {
            val qty = ln.qty.trim().toIntOrNull()
            if (qty == null || qty < 1) { error = "第 ${idx + 1} 行数量必须是正整数"; return }
            val cents = parseYuanToCents(ln.priceYuan)
            if (cents == null || cents < 1) { error = "第 ${idx + 1} 行单价请填写大于 0 的金额（最多两位小数）"; return }
            val mode = if (kind == "sale" && ln.priceMode == "auto" && ln.quoteRef.isNotBlank()) "auto" else "manual"
            val o = JSONObject()
                .put("sku", ln.sku).put("unit", ln.unit).put("quantity", qty)
                .put("unit_price_cents", cents).put("price_mode", mode)
            if (ln.name.isNotBlank()) o.put("name", ln.name)
            if (mode == "auto") o.put("quote_ref", ln.quoteRef)
            if (warehouseId.isNotBlank()) o.put("warehouse_id", warehouseId)
            if (locationId.isNotBlank()) o.put("location_id", locationId)
            arr.put(o)
        }
        val body = JSONObject()
            .put("request_id", UUID.randomUUID().toString())
            .put("kind", kind)
            .put("note", note.trim())
            .put("lines", arr)
        if (warehouseId.isNotBlank()) body.put("warehouse_id", warehouseId)
        if (locationId.isNotBlank()) body.put("location_id", locationId)
        partner?.let { body.put("partner_id", it.id) }
        draftId?.let { id ->
            body.put("id", id)
            revision?.let { body.put("expected_revision", it) }
        }
        saving = true
        scope.launch {
            try {
                val saved = withContext(Dispatchers.IO) { api.saveDraft(session, body) }
                onSaved(saved.createdAt)
            } catch (e: UnauthorizedException) {
                onSessionExpired()
            } catch (e: Exception) {
                error = e.message ?: "保存失败"
                saving = false
            }
        }
    }

    if (onBack != null) {
        BackHandler { if (!saving) onBack() }
    }

    Column(Modifier.fillMaxSize()) {
        // 顶部栏
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (onBack != null) {
                IconButton(onClick = { if (!saving) onBack() }) {
                    Icon(Icons.Default.ArrowBack, contentDescription = "返回")
                }
            } else {
                Spacer(Modifier.width(8.dp))
            }
            Column(Modifier.weight(1f)) {
                Text(
                    (if (editing) "编辑" else "新建") + kindLabel(kind),
                    fontWeight = FontWeight.Bold, fontSize = 18.sp,
                )
                if (docDate.isNotBlank()) {
                    Text("日期 ${prettyTime(docDate)}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        HorizontalDivider()

        if (loading) {
            LoadingBox("正在读取单据…")
            return@Column
        }
        if (loadError.isNotBlank()) {
            Column(Modifier.padding(14.dp)) {
                ErrorCard(loadError) { onBack?.invoke() }
            }
            return@Column
        }
        if (blockedReason.isNotBlank()) {
            Column(Modifier.padding(14.dp)) {
                Text(blockedReason, color = MaterialTheme.colorScheme.error, fontSize = 14.sp)
                Spacer(Modifier.height(12.dp))
                if (onBack != null) Button(onClick = onBack) { Text("返回") }
            }
            return@Column
        }

        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 14.dp)) {
            // 单据类型（新建可选，编辑固定）
            if (!editing) {
                Spacer(Modifier.height(10.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    val kinds = listOf("sale" to "销售出库", "purchase" to "采购入库")
                    kinds.forEach { (k, label) ->
                        val selected = kind == k
                        if (selected) {
                            Button(onClick = { }, modifier = Modifier.weight(1f)) { Text(label) }
                        } else {
                            OutlinedButton(
                                onClick = {
                                    if (kind != k) {
                                        kind = k
                                        lines.clear()
                                        partner = null
                                        error = ""
                                    }
                                },
                                modifier = Modifier.weight(1f),
                            ) { Text(label) }
                        }
                    }
                }
            }

            Spacer(Modifier.height(10.dp))
            // 往来方
            Row(verticalAlignment = Alignment.CenterVertically) {
                OutlinedButton(
                    onClick = { showPartnerPicker = true },
                    modifier = Modifier.weight(1f),
                ) {
                    Text(
                        partner?.name?.takeIf { it.isNotBlank() } ?: "不选（散客 / 无往来方）",
                        maxLines = 1, modifier = Modifier.weight(1f),
                    )
                    Text("▾")
                }
                if (partner != null) {
                    TextButton(onClick = { selectPartner(null) }) { Text("清除") }
                }
            }
            Spacer(Modifier.height(8.dp))

            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                DropdownPicker(
                    label = "仓库",
                    selectedText = session.warehouses.firstOrNull { it.id == warehouseId }?.name ?: warehouseId,
                    options = session.warehouses.map { it.id to it.name },
                    onSelect = { id ->
                        if (id != warehouseId) {
                            warehouseId = id
                            locations = emptyList()
                            locationId = ""
                            loadLocations(id)
                        }
                    },
                    modifier = Modifier.weight(1f),
                )
                if (locations.isNotEmpty()) {
                    DropdownPicker(
                        label = "库位",
                        selectedText = locations.firstOrNull { it.id == locationId }?.let { it.name.ifBlank { it.code } } ?: locationId,
                        options = locations.map { it.id to (it.name.ifBlank { it.id }) },
                        onSelect = { locationId = it },
                        modifier = Modifier.weight(1f),
                    )
                }
            }

            SectionTitle("商品明细（${lines.size} 行）")
            lines.forEachIndexed { index, line ->
                Card(
                    modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
                    colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                    elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Column(Modifier.fillMaxWidth().padding(10.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Column(Modifier.weight(1f)) {
                                Text(line.name, fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
                                Text(
                                    "编码 ${line.sku}" + if (line.priceMode == "auto") " · 自动报价" else " · 手输价",
                                    fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            IconButton(onClick = { lines.removeAt(index) }) {
                                Icon(Icons.Default.Delete, contentDescription = "删除", tint = MaterialTheme.colorScheme.error)
                            }
                        }
                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.Bottom,
                        ) {
                            if (line.units.size > 1) {
                                DropdownPicker(
                                    label = "单位",
                                    selectedText = line.unit,
                                    options = line.units.map { it.unit to (it.unit + if (it.unitFactor > 1) " ×${it.unitFactor}" else "") },
                                    onSelect = { newUnit ->
                                        val i = lines.indexOfFirst { it.key == line.key }
                                        if (i >= 0 && newUnit != lines[i].unit) {
                                            // 换单位后原自动报价失效，先转手输价再尝试重新取价
                                            lines[i] = lines[i].copy(unit = newUnit, priceMode = "manual", quoteRef = "")
                                            requoteByKey(line.key, partner)
                                        }
                                    },
                                    modifier = Modifier.weight(1f),
                                )
                            } else {
                                Column(Modifier.weight(1f)) {
                                    Text("单位", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    Text(line.unit, fontSize = 14.sp, modifier = Modifier.padding(top = 10.dp, bottom = 8.dp))
                                }
                            }
                            OutlinedTextField(
                                value = line.qty,
                                onValueChange = { input ->
                                    val clean = input.filter { it.isDigit() }
                                    val i = lines.indexOfFirst { it.key == line.key }
                                    if (i >= 0) {
                                        val wasAuto = lines[i].priceMode == "auto"
                                        lines[i] = lines[i].copy(qty = clean)
                                        if (wasAuto) {
                                            lines[i] = lines[i].copy(priceMode = "manual", quoteRef = "")
                                            requoteByKey(line.key, partner)
                                        }
                                    }
                                },
                                label = { Text("数量") }, singleLine = true,
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                modifier = Modifier.width(82.dp),
                            )
                            OutlinedTextField(
                                value = line.priceYuan,
                                onValueChange = { input ->
                                    val i = lines.indexOfFirst { it.key == line.key }
                                    if (i >= 0) {
                                        lines[i] = lines[i].copy(
                                            priceYuan = input.filter { ch -> ch.isDigit() || ch == '.' },
                                            priceMode = "manual", quoteRef = "",
                                        )
                                    }
                                },
                                label = { Text("单价(元)") }, singleLine = true,
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                                modifier = Modifier.width(108.dp),
                            )
                        }
                        Spacer(Modifier.height(6.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            val qty = line.qty.toIntOrNull() ?: 0
                            val cents = parseYuanToCents(line.priceYuan)
                            val subtotal = if (qty > 0 && cents != null) formatTotal(qty.toLong() * cents) else "—"
                            Text("小计 $subtotal", fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
                            if (kind == "sale") {
                                TextButton(onClick = { requoteByKey(line.key, partner) }) { Text("重新取价") }
                            }
                        }
                    }
                }
            }

            OutlinedButton(
                onClick = { showProductPicker = true },
                modifier = Modifier.fillMaxWidth().height(46.dp),
            ) {
                Icon(Icons.Default.Add, contentDescription = null)
                Spacer(Modifier.width(6.dp))
                Text("添加商品")
            }

            Spacer(Modifier.height(12.dp))
            OutlinedTextField(
                value = note,
                onValueChange = { if (it.length <= 200) note = it },
                label = { Text("备注（会打印在单据上）") },
                modifier = Modifier.fillMaxWidth(),
                maxLines = 3,
            )

            if (error.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                ErrorCard(error)
            }
            Spacer(Modifier.height(16.dp))
        }

        // 底部保存栏
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (onBack != null) {
                OutlinedButton(onClick = { if (!saving) onBack() }, enabled = !saving, modifier = Modifier.height(48.dp)) {
                    Text("返回")
                }
            }
            PrimaryButton(
                text = if (editing) "保存修改并提交审核" else "保存并提交审核",
                loading = saving,
                onClick = { save() },
                modifier = Modifier.weight(1f),
            )
        }
    }

    if (showPartnerPicker) {
        PartnerPickerDialog(
            session = session, api = api, pkind = partnerKind,
            onSelect = { p ->
                showPartnerPicker = false
                selectPartner(p)
            },
            onDismiss = { showPartnerPicker = false },
            onSessionExpired = onSessionExpired,
        )
    }
    if (showProductPicker) {
        ProductPickerDialog(
            session = session, api = api,
            onSelect = { p ->
                showProductPicker = false
                addProduct(p)
            },
            onDismiss = { showProductPicker = false },
            onSessionExpired = onSessionExpired,
        )
    }
}

@Composable
private fun PartnerPickerDialog(
    session: Session, api: Api, pkind: String,
    onSelect: (Partner?) -> Unit, onDismiss: () -> Unit, onSessionExpired: () -> Unit,
) {
    var query by remember { mutableStateOf("") }
    var items by remember { mutableStateOf(listOf<Partner>()) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var refreshTick by remember { mutableStateOf(0) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(query, refreshTick) {
        if (query.isNotBlank()) delay(300)
        loading = true
        error = ""
        try {
            items = withContext(Dispatchers.IO) { api.partners(session, pkind, query) }
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            error = e.message ?: "读取往来单位失败"
        } finally {
            loading = false
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(if (pkind == "customer") "选择客户" else "选择供应商") },
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭") } },
        text = {
            Column(Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = query, onValueChange = { query = it },
                    label = { Text("搜索名称 / 编码 / 电话") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
                if (error.isNotBlank()) { Spacer(Modifier.height(6.dp)); ErrorCard(error) { refreshTick++ } }
                TextButton(onClick = { onSelect(null) }, modifier = Modifier.fillMaxWidth()) {
                    Text("不选（散客 / 无往来方）", modifier = Modifier.fillMaxWidth())
                }
                if (loading) {
                    LoadingBox()
                } else if (items.isEmpty()) {
                    EmptyHint("没有匹配的往来单位")
                } else {
                    LazyColumn(Modifier.fillMaxWidth().height(300.dp)) {
                        items(items, key = { it.id }) { p ->
                            Column(
                                Modifier.fillMaxWidth().clickable { onSelect(p) }.padding(vertical = 8.dp, horizontal = 4.dp),
                            ) {
                                Text(p.name, fontWeight = FontWeight.Medium, fontSize = 15.sp)
                                Text(
                                    listOfNotNull(p.code.takeIf { it.isNotBlank() }, p.phone.takeIf { it.isNotBlank() }).joinToString(" · "),
                                    fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            HorizontalDivider()
                        }
                    }
                }
            }
        },
    )
}

@Composable
private fun ProductPickerDialog(
    session: Session, api: Api,
    onSelect: (Product) -> Unit, onDismiss: () -> Unit, onSessionExpired: () -> Unit,
) {
    var query by remember { mutableStateOf("") }
    var items by remember { mutableStateOf(listOf<Product>()) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var refreshTick by remember { mutableStateOf(0) }
    LaunchedEffect(query, refreshTick) {
        if (query.isNotBlank()) delay(300)
        loading = true
        error = ""
        try {
            val res = withContext(Dispatchers.IO) { api.products(session, query, 1, 50) }
            items = res.items
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            error = e.message ?: "读取商品失败"
        } finally {
            loading = false
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("选择商品") },
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭") } },
        text = {
            Column(Modifier.fillMaxWidth()) {
                OutlinedTextField(
                    value = query, onValueChange = { query = it },
                    label = { Text("搜索名称 / 编码 / 条码") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
                if (error.isNotBlank()) { Spacer(Modifier.height(6.dp)); ErrorCard(error) { refreshTick++ } }
                if (loading && items.isEmpty()) {
                    LoadingBox()
                } else if (items.isEmpty()) {
                    EmptyHint("没有匹配的商品")
                } else {
                    LazyColumn(Modifier.fillMaxWidth().height(340.dp)) {
                        items(items, key = { it.sku }) { p ->
                            Column(
                                Modifier.fillMaxWidth().clickable { onSelect(p) }.padding(vertical = 8.dp, horizontal = 4.dp),
                            ) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text(p.name.ifBlank { p.sku }, fontWeight = FontWeight.Medium, fontSize = 15.sp, modifier = Modifier.weight(1f))
                                    Text("库存 ${p.stock} ${p.unit}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                }
                                Text(
                                    listOfNotNull("编码 ${p.sku}", p.spec.takeIf { it.isNotBlank() }, p.barcode.takeIf { it.isNotBlank() }?.let { "条码 $it" }).joinToString(" · "),
                                    fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            HorizontalDivider()
                        }
                    }
                }
            }
        },
    )
}
