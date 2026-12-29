package com.daju.inventory

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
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

@Composable
fun StockScreen(session: Session, api: Api, onSessionExpired: () -> Unit) {
    var query by rememberSaveable { mutableStateOf("") }
    var items by remember { mutableStateOf(listOf<Product>()) }
    var total by remember { mutableIntStateOf(0) }
    var page by remember { mutableIntStateOf(1) }
    var priceVisible by remember { mutableStateOf(session.caps.viewPrices) }
    var loading by remember { mutableStateOf(false) }
    var loadingMore by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var refreshTick by remember { mutableIntStateOf(0) }
    var selected by remember { mutableStateOf<Product?>(null) }
    val scope = rememberCoroutineScope()

    fun load(reset: Boolean) {
        if (loading || loadingMore) return
        val targetPage = if (reset) 1 else page + 1
        if (reset) loading = true else loadingMore = true
        scope.launch {
            try {
                val res = withContext(Dispatchers.IO) { api.products(session, query, targetPage, 30) }
                items = if (reset) res.items else items + res.items
                page = res.page
                total = res.total
                priceVisible = res.priceVisible
                error = ""
            } catch (e: UnauthorizedException) {
                onSessionExpired()
            } catch (e: Exception) {
                error = e.message ?: "加载失败"
            } finally {
                loading = false
                loadingMore = false
            }
        }
    }

    LaunchedEffect(query, refreshTick) {
        if (query.isNotBlank()) delay(300)
        load(reset = true)
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedTextField(
                value = query, onValueChange = { query = it },
                leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
                placeholder = { Text("搜索名称 / 编码 / 条码") },
                singleLine = true, modifier = Modifier.weight(1f),
            )
            IconButton(onClick = { refreshTick++ }) {
                Icon(Icons.Default.Refresh, contentDescription = "刷新")
            }
        }
        Text(
            "共 $total 种商品" + if (!priceVisible) " · 当前角色不显示售价（可扫码看价）" else "",
            fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 2.dp),
        )
        if (error.isNotBlank()) {
            ErrorCard(error, onRetry = { refreshTick++ })
        }
        if (loading && items.isEmpty()) {
            LoadingBox()
        } else if (items.isEmpty() && !loading) {
            EmptyHint(if (query.isBlank()) "还没有商品" else "没有找到匹配的商品")
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(items, key = { it.sku }) { p ->
                    ProductCard(p, priceVisible) { selected = p }
                }
                if (items.size < total) {
                    item {
                        TextButton(
                            onClick = { load(false) }, enabled = !loadingMore,
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text(if (loadingMore) "加载中…" else "加载更多") }
                    }
                }
            }
        }
    }

    selected?.let { p ->
        ProductDetailDialog(p, priceVisible, onDismiss = { selected = null })
    }
}

@Composable
private fun ProductCard(p: Product, priceVisible: Boolean, onClick: () -> Unit) {
    Card(
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
    ) {
        Row(Modifier.fillMaxWidth().padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(p.name.ifBlank { p.sku }, fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
                Spacer(Modifier.height(3.dp))
                val sub = buildList {
                    add("编码 ${p.sku}")
                    if (p.spec.isNotBlank()) add(p.spec)
                    if (p.brand.isNotBlank()) add(p.brand)
                }.joinToString(" · ")
                Text(sub, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (p.barcode.isNotBlank()) {
                    Text("条码 ${p.barcode}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            Column(horizontalAlignment = Alignment.End) {
                Text(
                    "库存 ${p.stock} ${p.unit}",
                    fontWeight = FontWeight.Bold, fontSize = 16.sp,
                    color = if (p.stock > 0) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                )
                if (priceVisible && p.salePriceCents != null) {
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "售价 ${formatUnitPriceYuan(p.salePriceCents)}",
                        fontSize = 14.sp, fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.secondary,
                    )
                }
            }
        }
    }
}

@Composable
private fun ProductDetailDialog(p: Product, priceVisible: Boolean, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = { TextButton(onClick = onDismiss) { Text("关闭") } },
        title = { Text(p.name.ifBlank { p.sku }) },
        text = {
            Column {
                LabelValue("编码", p.sku)
                LabelValue("规格", p.spec)
                LabelValue("品牌", p.brand)
                LabelValue("分类", p.category)
                LabelValue("条码", p.barcode)
                LabelValue("库存", "${p.stock} ${p.unit}")
                if (priceVisible && p.salePriceCents != null) {
                    LabelValue("售价", formatUnitPriceYuan(p.salePriceCents))
                } else if (!priceVisible) {
                    Text("当前角色不显示售价，可到「扫码」页扫商品码查看。", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        },
    )
}
