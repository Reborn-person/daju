package com.daju.inventory

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.List
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val store = SessionStore(this)
        setContent {
            DajuTheme {
                Box(
                    Modifier.fillMaxSize()
                        .background(MaterialTheme.colorScheme.background)
                        .systemBarsPadding()
                        .imePadding(),
                ) {
                    AppRoot(store)
                }
            }
        }
    }
}

@Composable
fun AppRoot(store: SessionStore) {
    val api = remember { Api() }
    var session by remember { mutableStateOf(store.load()) }
    val current = session
    if (current == null) {
        LoginScreen(store, api) { s -> session = s }
    } else {
        RoleHome(
            session = current,
            api = api,
            onLogout = {
                api.logout(current)
                store.clear()
                session = null
            },
            onSessionExpired = {
                store.clear()
                session = null
            },
        )
    }
}

sealed interface OverlayScreen {
    data class OrderEditor(val draftId: String?) : OverlayScreen
    data class DraftViewer(val draftId: String, val allowApprove: Boolean) : OverlayScreen
}

private data class TabDef(val key: String, val label: String, val icon: ImageVector)

@Composable
fun RoleHome(
    session: Session,
    api: Api,
    onLogout: () -> Unit,
    onSessionExpired: () -> Unit,
) {
    val tabs = remember(session.caps) {
        buildList {
            add(TabDef("stock", "库存", Icons.Default.Home))
            add(TabDef("scan", "扫码", Icons.Default.Search))
            if (session.caps.manageDrafts) {
                add(TabDef("order", "开单", Icons.Default.Add))
                add(TabDef("drafts", "单据", Icons.Default.List))
            }
            if (session.caps.approve) {
                add(TabDef("audit", "审核", Icons.Default.CheckCircle))
            }
            add(TabDef("me", "我的", Icons.Default.Person))
        }
    }
    var selectedTab by rememberSaveable { mutableStateOf("stock") }
    var overlay by remember { mutableStateOf<OverlayScreen?>(null) }
    var dataVersion by remember { mutableIntStateOf(0) }

    val currentOverlay = overlay
    if (currentOverlay != null) {
        BackHandler {
            overlay = null
            dataVersion++
        }
        when (currentOverlay) {
            is OverlayScreen.OrderEditor -> OrderEditorScreen(
                session = session,
                api = api,
                existingDraftId = currentOverlay.draftId,
                onBack = { overlay = null; dataVersion++ },
                onSaved = { overlay = null; dataVersion++; selectedTab = "drafts" },
                onSessionExpired = onSessionExpired,
            )
            is OverlayScreen.DraftViewer -> DraftViewerScreen(
                session = session,
                api = api,
                draftId = currentOverlay.draftId,
                allowApprove = currentOverlay.allowApprove,
                onBack = { overlay = null; dataVersion++ },
                onEdit = { id -> overlay = OverlayScreen.OrderEditor(id) },
                onSessionExpired = onSessionExpired,
            )
        }
        return
    }

    Scaffold(
        bottomBar = {
            NavigationBar {
                tabs.forEach { tab ->
                    NavigationBarItem(
                        selected = selectedTab == tab.key,
                        onClick = { selectedTab = tab.key },
                        icon = { Icon(tab.icon, contentDescription = tab.label) },
                        label = { Text(tab.label) },
                        alwaysShowLabel = true,
                    )
                }
            }
        },
    ) { padding ->
        Box(Modifier.padding(padding)) {
            when (selectedTab) {
                "stock" -> StockScreen(session, api, onSessionExpired)
                "scan" -> ScanScreen(session, api, onSessionExpired)
                "order" -> if (tabs.any { it.key == "order" }) {
                    OrderEditorScreen(
                        session = session, api = api, existingDraftId = null,
                        onBack = null,
                        onSaved = { selectedTab = "drafts"; dataVersion++ },
                        onSessionExpired = onSessionExpired,
                    )
                } else StockScreen(session, api, onSessionExpired)
                "drafts" -> if (tabs.any { it.key == "drafts" }) {
                    DraftsScreen(
                        session = session, api = api, refreshKey = dataVersion,
                        onOpen = { d ->
                            if (d.editable) overlay = OverlayScreen.OrderEditor(d.id)
                            else overlay = OverlayScreen.DraftViewer(d.id, allowApprove = false)
                        },
                        onNew = { overlay = OverlayScreen.OrderEditor(null) },
                        onSessionExpired = onSessionExpired,
                    )
                } else StockScreen(session, api, onSessionExpired)
                "audit" -> if (tabs.any { it.key == "audit" }) {
                    AuditScreen(
                        session = session, api = api, refreshKey = dataVersion,
                        onOpen = { d -> overlay = OverlayScreen.DraftViewer(d.id, allowApprove = true) },
                        onSessionExpired = onSessionExpired,
                    )
                } else StockScreen(session, api, onSessionExpired)
                "me" -> MeScreen(session, onLogout)
                else -> StockScreen(session, api, onSessionExpired)
            }
        }
    }
}
