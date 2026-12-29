package com.daju.inventory

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun MeScreen(session: Session, onLogout: () -> Unit) {
    var confirmLogout by remember { mutableStateOf(false) }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
    ) {
        Text(
            session.shopTitle.ifBlank { "大橘进销存" },
            fontWeight = FontWeight.Bold, fontSize = 20.sp, color = MaterialTheme.colorScheme.primary,
        )
        if (session.shopTel.isNotBlank()) {
            Text(session.shopTel, fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Spacer(Modifier.height(14.dp))
        Card(
            modifier = Modifier.fillMaxWidth(),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            elevation = CardDefaults.cardElevation(defaultElevation = 1.dp),
        ) {
            Column(Modifier.fillMaxWidth().padding(16.dp)) {
                Text(session.user.displayName.ifBlank { session.user.username }, fontWeight = FontWeight.Bold, fontSize = 18.sp)
                Text("${session.user.roleLabel.ifBlank { session.user.role }} · ${session.user.username}", fontSize = 13.sp, color = MaterialTheme.colorScheme.primary)
                Spacer(Modifier.height(10.dp))
                LabelValue("角色", session.user.roleLabel)
                LabelValue("用户名", session.user.username)
                LabelValue("服务器", session.serverUrl)
                LabelValue("查看售价", if (session.caps.viewPrices) "可以" else "不显示（可扫码看价）")
                LabelValue("开单提交", if (session.caps.manageDrafts) "可以" else "不可以")
                LabelValue("审核过账", if (session.caps.approve) "可以" else "不可以")
            }
        }
        Spacer(Modifier.height(14.dp))
        Text(
            "说明：开单时会使用当前账号的姓名作为制单人；审核过账只能由管理员完成，单据打印请在电脑端审核页进行。",
            fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, lineHeight = 18.sp,
        )
        Spacer(Modifier.height(20.dp))
        OutlinedButton(
            onClick = { confirmLogout = true },
            modifier = Modifier.fillMaxWidth().height(48.dp),
        ) { Text("退出登录", color = MaterialTheme.colorScheme.error) }
    }

    if (confirmLogout) {
        AlertDialog(
            onDismissRequest = { confirmLogout = false },
            title = { Text("退出登录？") },
            text = { Text("退出后需要重新输入账号密码登录。") },
            confirmButton = {
                TextButton(onClick = { confirmLogout = false; onLogout() }) { Text("退出登录") }
            },
            dismissButton = {
                TextButton(onClick = { confirmLogout = false }) { Text("取消") }
            },
        )
    }
}
