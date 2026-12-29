package com.daju.inventory

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.FilterChip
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
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.UUID

@Composable
fun DraftsScreen(
    session: Session,
    api: Api,
    refreshKey: Int,
    onOpen: (DraftSummary) -> Unit,
    onNew: () -> Unit,
    onSessionExpired: () -> Unit,
) {
    var status by rememberSaveable { mutableStateOf("pending") }
    var items by remember { mutableStateOf(listOf<DraftSummary>()) }
    var counts by remember { mutableStateOf(Triple(0, 0, 0)) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var q by rememberSaveable { mutableStateOf("") }
    var dateFrom by rememberSaveable { mutableStateOf("") }
    var dateTo by rememberSaveable { mutableStateOf("") }
    val filterActive = q.isNotBlank() || dateFrom.isNotBlank() || dateTo.isNotBlank()

    LaunchedEffect(status, refreshKey, tick, q, dateFrom, dateTo) {
        if (filterActive) delay(300)
        loading = true
        error = ""
        try {
            val page = withContext(Dispatchers.IO) { api.drafts(session, status, q, dateFrom, dateTo) }
            items = page.items
            counts = Triple(page.pending, page.posted, page.void)
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            error = e.message ?: "读取单据失败"
        } finally {
            loading = false
        }
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val tabs = listOf("pending" to "待审核 ${counts.first}", "posted" to "已过账 ${counts.second}", "void" to "已作废 ${counts.third}")
            tabs.forEach { (key, label) ->
                FilterChip(selected = status == key, onClick = { status = key }, label = { Text(label, fontSize = 12.sp) })
            }
        }
        DocumentQueryBar(
            q = q, onQ = { q = it }, from = dateFrom, onFrom = { dateFrom = it },
            to = dateTo, onTo = { dateTo = it },
            onClear = { q = ""; dateFrom = ""; dateTo = "" },
        )
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("手机端可新建/编辑销售出库、采购入库；其他类型请在电脑端处理。", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.weight(1f))
            TextButton(onClick = onNew) { Icon(Icons.Default.Add, contentDescription = null); Text("新建单据") }
        }
        if (error.isNotBlank()) ErrorCard(error) { tick++ }
        when {
            loading && items.isEmpty() -> LoadingBox()
            items.isEmpty() && !loading -> EmptyHint(
                if (filterActive) "没有符合条件的单据，换个关键词或日期范围试试"
                else when (status) {
                    "pending" -> "没有待审核的单据"
                    "posted" -> "没有已过账的单据"
                    else -> "没有已作废的单据"
                }
            )
            else -> LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(items, key = { it.id }) { d -> DraftCard(d, showStatus = true) { onOpen(d) } }
            }
        }
    }
}

@Composable
fun AuditScreen(
    session: Session,
    api: Api,
    refreshKey: Int,
    onOpen: (DraftSummary) -> Unit,
    onSessionExpired: () -> Unit,
) {
    var items by remember { mutableStateOf(listOf<DraftSummary>()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    var tick by remember { mutableIntStateOf(0) }
    var q by rememberSaveable { mutableStateOf("") }
    var dateFrom by rememberSaveable { mutableStateOf("") }
    var dateTo by rememberSaveable { mutableStateOf("") }
    val filterActive = q.isNotBlank() || dateFrom.isNotBlank() || dateTo.isNotBlank()

    LaunchedEffect(refreshKey, tick, q, dateFrom, dateTo) {
        if (filterActive) delay(300)
        loading = true
        error = ""
        try {
            items = withContext(Dispatchers.IO) { api.drafts(session, "pending", q, dateFrom, dateTo) }.items
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            error = e.message ?: "读取待审核单据失败"
        } finally {
            loading = false
        }
    }

    Column(Modifier.fillMaxSize()) {
        DocumentQueryBar(
            q = q, onQ = { q = it }, from = dateFrom, onFrom = { dateFrom = it },
            to = dateTo, onTo = { dateTo = it },
            onClear = { q = ""; dateFrom = ""; dateTo = "" },
        )
        Text(
            "待审核单据（${items.size} 张）· 管理员审核通过后写入库存并生成正式单据，打印请在电脑端进行。",
            fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 4.dp),
        )
        if (error.isNotBlank()) ErrorCard(error) { tick++ }
        when {
            loading && items.isEmpty() -> LoadingBox()
            items.isEmpty() && !loading -> EmptyHint(if (filterActive) "没有符合条件的待审核单据" else "没有待审核的单据")
            else -> LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(items, key = { it.id }) { d -> DraftCard(d, showStatus = false, actionHint = "点击查看并审核") { onOpen(d) } }
            }
        }
    }
}

@Composable
private fun DocumentQueryBar(
    q: String, onQ: (String) -> Unit,
    from: String, onFrom: (String) -> Unit,
    to: String, onTo: (String) -> Unit,
    onClear: () -> Unit,
) {
    Column(Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp)) {
        OutlinedTextField(
            value = q, onValueChange = onQ,
            label = { Text("搜索单名 / 客户 / 商品 / 备注") },
            leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
            singleLine = true, modifier = Modifier.fillMaxWidth(),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = from, onValueChange = onFrom,
                label = { Text("开始日期") }, placeholder = { Text("2026-12-28") },
                singleLine = true, modifier = Modifier.weight(1f),
            )
            OutlinedTextField(
                value = to, onValueChange = onTo,
                label = { Text("结束日期") }, placeholder = { Text("2026-12-28") },
                singleLine = true, modifier = Modifier.weight(1f),
            )
        }
        if (q.isNotBlank() || from.isNotBlank() || to.isNotBlank()) {
            TextButton(onClick = onClear) { Text("清空筛选") }
        }
    }
}

@Composable
private fun DraftCard(d: DraftSummary, showStatus: Boolean, actionHint: String = "", onClick: () -> Unit) {
    Card(
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
    ) {
        Column(Modifier.fillMaxWidth().padding(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(kindLabel(d.kind), fontWeight = FontWeight.SemiBold, fontSize = 15.sp, modifier = Modifier.weight(1f))
                if (showStatus) {
                    Text(
                        statusLabel(d.status),
                        fontSize = 12.sp,
                        color = when (d.status) {
                            "pending" -> MaterialTheme.colorScheme.primary
                            "posted" -> MaterialTheme.colorScheme.secondary
                            else -> MaterialTheme.colorScheme.onSurfaceVariant
                        },
                        fontWeight = FontWeight.Medium,
                    )
                }
            }
            Spacer(Modifier.height(4.dp))
            Text(prettyTime(d.createdAt), fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(3.dp))
            Text(
                listOf(
                    d.partner.takeIf { it.isNotBlank() } ?: "散客 / 无往来方",
                    "制单 ${d.maker.takeIf { it.isNotBlank() } ?: "—"}",
                    "${d.lineCount} 行",
                    formatTotal(d.totalCents),
                ).joinToString(" · "),
                fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (d.note.isNotBlank()) {
                Text("备注：${d.note}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Spacer(Modifier.weight(1f))
                if (actionHint.isNotBlank()) {
                    Text(actionHint, fontSize = 12.sp, color = MaterialTheme.colorScheme.primary)
                } else if (d.editable) {
                    Text("可继续编辑", fontSize = 12.sp, color = MaterialTheme.colorScheme.primary)
                }
            }
        }
    }
}

@Composable
fun DraftViewerScreen(
    session: Session,
    api: Api,
    draftId: String,
    allowApprove: Boolean,
    onBack: () -> Unit,
    onEdit: (String) -> Unit,
    onSessionExpired: () -> Unit,
) {
    var detail by remember { mutableStateOf<DraftDetail?>(null) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var showConfirm by remember { mutableStateOf(false) }
    var approved by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(draftId, tick) {
        loading = true
        error = ""
        try {
            detail = withContext(Dispatchers.IO) { api.draft(session, draftId) }
        } catch (e: UnauthorizedException) {
            onSessionExpired()
        } catch (e: Exception) {
            error = e.message ?: "读取单据失败"
        } finally {
            loading = false
        }
    }

    BackHandler(enabled = !busy) { onBack() }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            IconButton(onClick = { if (!busy) onBack() }) { Icon(Icons.Default.ArrowBack, contentDescription = "返回") }
            Text("单据详情", fontWeight = FontWeight.Bold, fontSize = 18.sp, modifier = Modifier.weight(1f))
            TextButton(onClick = { tick++ }, enabled = !loading) { Text("刷新") }
        }
        HorizontalDivider()
        when {
            loading && detail == null -> LoadingBox("正在读取单据…")
            error.isNotBlank() && detail == null -> ErrorCard(error) { tick++ }
            else -> {
                val d = detail
                if (d != null) {
                    Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(14.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(kindLabel(d.kind), fontWeight = FontWeight.Bold, fontSize = 17.sp, modifier = Modifier.weight(1f))
                            Text(statusLabel(d.status), color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.Medium)
                        }
                        Text("日期 ${prettyTime(d.createdAt)}", fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.height(8.dp))
                        LabelValue("往来方", d.partner)
                        LabelValue("仓库", session.warehouses.firstOrNull { it.id == d.warehouseId }?.name ?: d.warehouseId)
                        LabelValue("制单人", d.maker)
                        if (d.reviewer.isNotBlank()) LabelValue("审核人", d.reviewer)
                        LabelValue("备注", d.note)
                        SectionTitle("商品明细（${d.lines.size} 行）")
                        d.lines.forEachIndexed { idx, ln ->
                            val qty = ln.quantity
                            val cents = ln.unitPriceCents ?: 0
                            Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
                                Row {
                                    Text("${idx + 1}. ${ln.name.ifBlank { ln.sku }}", fontWeight = FontWeight.Medium, fontSize = 14.sp, modifier = Modifier.weight(1f))
                                    Text(formatTotal(qty.toLong() * cents), fontSize = 14.sp, fontWeight = FontWeight.Medium)
                                }
                                Text(
                                    "编码 ${ln.sku} · $qty ${ln.unit} × ${formatUnitPriceYuan(ln.unitPriceCents)}",
                                    fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                HorizontalDivider(Modifier.padding(top = 6.dp))
                            }
                        }
                        Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text("合计", fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                            Text(formatTotal(d.totalCents), fontWeight = FontWeight.Bold, fontSize = 18.sp, color = MaterialTheme.colorScheme.primary)
                        }
                        if (error.isNotBlank()) { Spacer(Modifier.height(6.dp)); ErrorCard(error) { tick++ } }
                        Spacer(Modifier.height(10.dp))
                        if (d.editable && d.mobileEditable && session.caps.manageDrafts) {
                            OutlinedButton(onClick = { onEdit(d.id) }, enabled = !busy, modifier = Modifier.fillMaxWidth().height(46.dp)) {
                                Text("继续编辑")
                            }
                            Spacer(Modifier.height(8.dp))
                        } else if (d.status == "pending" && !d.mobileEditable) {
                            Text("该类型单据请在电脑端编辑和审核。", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            Spacer(Modifier.height(6.dp))
                        }
                        if (allowApprove && session.caps.approve && d.status == "pending") {
                            PrimaryButton(
                                text = "审核通过（过账）",
                                loading = busy,
                                onClick = { showConfirm = true },
                                modifier = Modifier.fillMaxWidth(),
                            )
                            Spacer(Modifier.height(6.dp))
                            Text("审核通过后库存立即更新并生成正式单据；打印单据请在电脑端「审核」页进行。", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Spacer(Modifier.height(16.dp))
                    }
                }
            }
        }
    }

    if (showConfirm && detail != null) {
        val d = detail!!
        AlertDialog(
            onDismissRequest = { if (!busy) showConfirm = false },
            title = { Text("确认审核通过？") },
            text = { Text("${kindLabel(d.kind)}（${prettyTime(d.createdAt)}，合计 ${formatTotal(d.totalCents)}）将通过审核：写入库存并生成正式单据，此操作不可撤销。") },
            confirmButton = {
                TextButton(
                    enabled = !busy,
                    onClick = {
                        showConfirm = false
                        busy = true
                        error = ""
                        scope.launch {
                            try {
                                val docId = withContext(Dispatchers.IO) {
                                    api.approve(session, d.id, d.revision, UUID.randomUUID().toString())
                                }
                                if (docId.isNotBlank()) approved = true
                            } catch (e: UnauthorizedException) {
                                onSessionExpired()
                            } catch (e: Exception) {
                                error = e.message ?: "审核未通过"
                            } finally {
                                busy = false
                            }
                        }
                    },
                ) { Text("确认审核通过") }
            },
            dismissButton = { TextButton(enabled = !busy, onClick = { showConfirm = false }) { Text("取消") } },
        )
    }

    if (approved) {
        AlertDialog(
            onDismissRequest = { },
            title = { Text("已审核通过") },
            text = { Text("库存与流水已更新。\n\n请在电脑端「审核」页打印这张单据。") },
            confirmButton = {
                TextButton(onClick = { approved = false; onBack() }) { Text("好的") }
            },
        )
    }
}
