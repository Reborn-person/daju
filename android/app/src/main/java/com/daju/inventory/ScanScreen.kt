package com.daju.inventory

import android.Manifest
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.background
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
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.concurrent.Executors

@Composable
fun ScanScreen(session: Session, api: Api, onSessionExpired: () -> Unit) {
    val context = LocalContext.current
    var result by remember { mutableStateOf<ScanResult?>(null) }
    var error by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(false) }
    var scanEnabled by remember { mutableStateOf(true) }
    var manualCode by remember { mutableStateOf("") }
    var permissionGranted by remember {
        mutableStateOf(ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED)
    }
    val scope = rememberCoroutineScope()
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        permissionGranted = granted
    }

    LaunchedEffect(Unit) {
        if (!permissionGranted) permissionLauncher.launch(Manifest.permission.CAMERA)
    }

    fun lookup(code: String) {
        val trimmed = code.trim()
        if (trimmed.isEmpty() || loading) return
        loading = true
        error = ""
        result = null
        scope.launch {
            try {
                val p = withContext(Dispatchers.IO) { api.scan(session, trimmed) }
                result = p
                scanEnabled = false
            } catch (e: UnauthorizedException) {
                onSessionExpired()
            } catch (e: Exception) {
                error = e.message ?: "查询失败"
                scanEnabled = true
            } finally {
                loading = false
            }
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Box(
            Modifier.fillMaxWidth().height(260.dp).background(Color.Black),
            contentAlignment = Alignment.Center,
        ) {
            if (permissionGranted) {
                CameraPreview { code -> if (scanEnabled && !loading) lookup(code) }
            } else {
                Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.padding(20.dp)) {
                    Text("需要相机权限才能扫码", color = Color.White, fontSize = 14.sp)
                    Spacer(Modifier.height(8.dp))
                    Button(onClick = { permissionLauncher.launch(Manifest.permission.CAMERA) }) { Text("授权相机") }
                }
            }
            if (loading) {
                CircularProgressIndicator(color = Color.White)
            } else if (permissionGranted && result == null && error.isBlank()) {
                Text(
                    "将商品条码 / 二维码放入取景框",
                    color = Color.White.copy(alpha = 0.85f), fontSize = 12.sp,
                    modifier = Modifier.align(Alignment.BottomCenter).padding(10.dp),
                )
            }
        }

        Column(Modifier.padding(14.dp)) {
            if (error.isNotBlank()) {
                ErrorCard(error, onRetry = { error = ""; scanEnabled = true })
                Spacer(Modifier.height(8.dp))
            }
            val r = result
            if (r != null) {
                ScanResultCard(r)
                Spacer(Modifier.height(10.dp))
                Button(
                    onClick = { result = null; error = ""; scanEnabled = true },
                    modifier = Modifier.fillMaxWidth().height(46.dp),
                ) { Text("继续扫码") }
                Spacer(Modifier.height(12.dp))
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = manualCode, onValueChange = { manualCode = it },
                    label = { Text("手动输入条码 / 商品编码") },
                    singleLine = true, modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { lookup(manualCode) },
                    enabled = manualCode.isNotBlank() && !loading,
                    modifier = Modifier.height(52.dp),
                ) { Text("查询") }
            }
            Spacer(Modifier.height(10.dp))
            Text(
                "扫任意包装条码（箱码、瓶码等）、商品条码或二维码标签，都会识别到同一个商品并带出对应包装单位；顾客账号也可以扫码看价。",
                fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, lineHeight = 18.sp,
            )
        }
    }
}

@Composable
private fun ScanResultCard(result: ScanResult) {
    val p = result.product
    val scan = result.scan
    val matchNote = when (scan.matchedBy) {
        "unit_barcode" -> "扫到包装条码 · " + scan.matchedUnit +
            if (scan.unitFactor > 1) "（1 ${scan.matchedUnit} = ${scan.unitFactor} ${scan.baseUnit}）" else ""
        "product_barcode" -> "扫到商品条码"
        "sku" -> "扫到商品编码（二维码）"
        else -> ""
    }
    val displayUnit = scan.matchedUnit.ifBlank { p.unit }
    val displayPrice = scan.unitPriceCents ?: p.salePriceCents
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 2.dp),
        shape = RoundedCornerShape(12.dp),
    ) {
        Column(Modifier.fillMaxWidth().padding(16.dp)) {
            Text(p.name.ifBlank { p.sku }, fontWeight = FontWeight.Bold, fontSize = 18.sp)
            Spacer(Modifier.height(4.dp))
            Text(
                listOfNotNull(
                    "编码 ${p.sku}",
                    p.spec.takeIf { it.isNotBlank() },
                    p.brand.takeIf { it.isNotBlank() },
                ).joinToString(" · "),
                fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (p.barcode.isNotBlank()) {
                Text("条码 ${p.barcode}", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (matchNote.isNotBlank()) {
                Spacer(Modifier.height(4.dp))
                Text(matchNote, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MaterialTheme.colorScheme.primary)
            }
            Spacer(Modifier.height(10.dp))
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("库存", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text("${p.stock} ${p.unit}", fontSize = 20.sp, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                }
                Column(horizontalAlignment = Alignment.End) {
                    Text("售价（$displayUnit）", fontSize = 12.sp, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(
                        formatUnitPriceYuan(displayPrice),
                        fontSize = 26.sp, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.secondary,
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
            Text(
                if (scan.unitPriceEstimated) "扫码查看价格（按基础单位标准售价 × 倍率估算）" else "扫码查看价格（标准售价）",
                fontSize = 11.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun CameraPreview(onCode: (String) -> Unit) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val previewView = remember {
        PreviewView(context).apply {
            scaleType = PreviewView.ScaleType.FILL_CENTER
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
        }
    }
    val currentOnCode by rememberUpdatedState(onCode)

    DisposableEffect(lifecycleOwner) {
        val providerFuture = ProcessCameraProvider.getInstance(context)
        val executor = Executors.newSingleThreadExecutor()
        var provider: ProcessCameraProvider? = null
        val listener = Runnable {
            try {
                provider = providerFuture.get()
                val preview = Preview.Builder().build().also { it.setSurfaceProvider(previewView.surfaceProvider) }
                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .build()
                analysis.setAnalyzer(executor, QrCodeAnalyzer { code -> currentOnCode(code) })
                provider?.unbindAll()
                provider?.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
            } catch (_: Exception) {
                // 相机不可用时保留手动输入
            }
        }
        providerFuture.addListener(listener, ContextCompat.getMainExecutor(context))
        onDispose {
            try { provider?.unbindAll() } catch (_: Exception) { }
            try { executor.shutdown() } catch (_: Exception) { }
        }
    }
    AndroidView(factory = { previewView }, modifier = Modifier.fillMaxSize())
}

private class QrCodeAnalyzer(private val onResult: (String) -> Unit) : ImageAnalysis.Analyzer {
    private val reader = MultiFormatReader().apply {
        val hints = mapOf(
            DecodeHintType.POSSIBLE_FORMATS to listOf(
                BarcodeFormat.QR_CODE, BarcodeFormat.EAN_13, BarcodeFormat.EAN_8,
                BarcodeFormat.CODE_128, BarcodeFormat.CODE_39,
                BarcodeFormat.UPC_A, BarcodeFormat.UPC_E,
            ),
            DecodeHintType.TRY_HARDER to true,
        )
        setHints(hints)
    }
    private val mainHandler = Handler(Looper.getMainLooper())
    private var lastText = ""
    private var lastTime = 0L

    override fun analyze(image: ImageProxy) {
        try {
            val plane = image.planes[0]
            val width = image.width
            val height = image.height
            val data = ByteArray(width * height)
            val buffer = plane.buffer
            val rowStride = plane.rowStride
            if (rowStride == width) {
                buffer.get(data)
            } else {
                val row = ByteArray(rowStride)
                for (r in 0 until height) {
                    buffer.position(r * rowStride)
                    val len = minOf(rowStride, buffer.remaining())
                    buffer.get(row, 0, len)
                    System.arraycopy(row, 0, data, r * width, minOf(width, len))
                }
            }
            val rotation = image.imageInfo.rotationDegrees
            val text = decodeWithRotation(data, width, height, rotation)
            if (!text.isNullOrBlank()) {
                val now = SystemClock.elapsedRealtime()
                if (text != lastText || now - lastTime > 1500) {
                    lastText = text
                    lastTime = now
                    mainHandler.post { onResult(text) }
                }
            }
        } catch (_: Exception) {
            // 忽略单帧解析错误
        } finally {
            image.close()
        }
    }

    private fun decodeWithRotation(data: ByteArray, w: Int, h: Int, rotation: Int): String? {
        val direct = decodeBytes(data, w, h)
        if (direct != null) return direct
        if (rotation != 0) {
            val rotated = rotateLuma(data, w, h, rotation)
            val (nw, nh) = if (rotation == 90 || rotation == 270) (h to w) else (w to h)
            return decodeBytes(rotated, nw, nh)
        }
        return null
    }

    private fun decodeBytes(bytes: ByteArray, width: Int, height: Int): String? {
        return try {
            val source = PlanarYUVLuminanceSource(bytes, width, height, 0, 0, width, height, false)
            val bitmap = BinaryBitmap(HybridBinarizer(source))
            val result = reader.decodeWithState(bitmap)
            result.text.takeIf { it.isNotBlank() }
        } catch (_: ReaderException) {
            null
        } catch (_: Exception) {
            null
        } finally {
            reader.reset()
        }
    }

    private fun rotateLuma(data: ByteArray, w: Int, h: Int, degrees: Int): ByteArray {
        val out = ByteArray(w * h)
        when (degrees) {
            90 -> for (y in 0 until h) for (x in 0 until w) {
                val nx = h - 1 - y
                val ny = x
                out[ny * h + nx] = data[y * w + x]
            }
            180 -> for (y in 0 until h) for (x in 0 until w) {
                out[(h - 1 - y) * w + (w - 1 - x)] = data[y * w + x]
            }
            270 -> for (y in 0 until h) for (x in 0 until w) {
                val nx = y
                val ny = w - 1 - x
                out[ny * h + nx] = data[y * w + x]
            }
            else -> return data
        }
        return out
    }
}
