package com.dudusync.swvrcamera

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Matrix
import android.graphics.SurfaceTexture
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.util.Size
import android.view.Surface
import android.view.TextureView
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.suspendCancellableCoroutine
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

private val Bg = Color(0xFF070A14)
private val CardBg = Color(0xFF0D1529)
private val BorderColor = Color(0xFF22304F)
private val Accent = Color(0xFF2F7BFF)
private val TextMain = Color(0xFFE8EDF7)
private val TextMuted = Color(0xFF8DA2C8)
private val OkGreen = Color(0xFF6FF0A8)
private val BadRed = Color(0xFFFF8A9A)
private val StopRed = Color(0xFFD93D55)

private const val STREAM_WIDTH = 1280
private const val STREAM_HEIGHT = 720

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContent {
            MaterialTheme(colorScheme = appColors) {
                CameraApp()
            }
        }
    }
}

private val appColors = darkColorScheme(
    primary = Accent,
    onPrimary = Color.White,
    background = Bg,
    onBackground = TextMain,
    surface = CardBg,
    onSurface = TextMain,
    surfaceVariant = Color(0xFF142038),
    onSurfaceVariant = TextMuted,
    outline = BorderColor,
    error = BadRed,
)

@Composable
private fun CameraApp() {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("swvr_camera", Context.MODE_PRIVATE) }
    val mainHandler = remember { Handler(Looper.getMainLooper()) }

    var pairedUrl by remember { mutableStateOf(prefs.getString("paired_url", null)) }
    val target = remember(pairedUrl) { pairedUrl?.let { PairUrl.parse(it) } }

    var scanning by remember { mutableStateOf(false) }
    var showManual by remember { mutableStateOf(false) }
    var manualText by remember { mutableStateOf("") }
    var message by remember { mutableStateOf<String?>(null) }

    var hasPermission by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED
        )
    }
    var pendingAction by remember { mutableStateOf<String?>(null) }
    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        hasPermission = granted
        if (!granted) message = "Permissão de câmera negada. Libere a câmera nas configurações do app."
        val action = pendingAction
        pendingAction = null
        if (granted && action == "scan") scanning = true
    }

    LaunchedEffect(Unit) {
        if (!hasPermission) permissionLauncher.launch(Manifest.permission.CAMERA)
    }

    // estado do streaming H.264
    var streaming by remember { mutableStateOf(false) }
    var connected by remember { mutableStateOf(false) }
    var connStatus by remember { mutableStateOf<String?>(null) }
    var fps by remember { mutableFloatStateOf(0f) }
    var bitrateKbps by remember { mutableIntStateOf(0) }
    var framesSent by remember { mutableLongStateOf(0L) }
    var dropped by remember { mutableLongStateOf(0L) }
    var encoderInfo by remember { mutableStateOf("1280x720") }
    var selectedFps by remember { mutableIntStateOf(60) }
    var actualFps by remember { mutableIntStateOf(0) }
    var cameraOptions by remember { mutableStateOf<List<CameraOption>>(emptyList()) }
    var selectedCameraId by remember { mutableStateOf<String?>(null) }
    var cameraError by remember { mutableStateOf<String?>(null) }
    var previewRotation by remember { mutableIntStateOf(90) }

    val controllerRef = remember { mutableStateOf<H264CameraController?>(null) }
    val streamerRef = remember { mutableStateOf<H264Streamer?>(null) }
    val textureView = remember {
        TextureView(context).apply { isOpaque = true }
    }

    fun applyPreviewTransform() {
        val vw = textureView.width.toFloat()
        val vh = textureView.height.toFloat()
        if (vw <= 0f || vh <= 0f) return
        val rot = previewRotation
        val swapped = rot == 90 || rot == 270
        val dispW = if (swapped) STREAM_HEIGHT.toFloat() else STREAM_WIDTH.toFloat()
        val dispH = if (swapped) STREAM_WIDTH.toFloat() else STREAM_HEIGHT.toFloat()
        val k = maxOf(vw / dispW, vh / dispH)
        val cx = vw / 2f
        val cy = vh / 2f
        val m = Matrix()
        m.setScale(k * STREAM_WIDTH / vw, k * STREAM_HEIGHT / vh, cx, cy)
        m.postRotate(rot.toFloat(), cx, cy)
        textureView.setTransform(m)
    }

    fun stopStreaming() {
        streaming = false
        val s = streamerRef.value
        streamerRef.value = null
        s?.stop()
        val c = controllerRef.value
        controllerRef.value = null
        c?.stop()
        connected = false
        fps = 0f
        bitrateKbps = 0
        connStatus = null
    }

    LaunchedEffect(hasPermission) {
        if (hasPermission && cameraOptions.isEmpty()) {
            val opts = listCameras(context)
            cameraOptions = opts
            if (selectedCameraId == null) {
                // Default: camera traseira principal ("Wide"), senao a primeira traseira
                selectedCameraId = opts.firstOrNull { it.facingBack && it.label.startsWith("Wide") }?.id
                    ?: opts.firstOrNull { it.facingBack }?.id
                    ?: opts.firstOrNull()?.id
            }
        }
    }

    fun startStreaming(t: PairTarget, camId: String? = selectedCameraId) {
        stopStreaming()
        cameraError = null
        connStatus = "Conectando…"
        framesSent = 0L
        dropped = 0L
        fps = 0f
        bitrateKbps = 0
        encoderInfo = "1280x720@$selectedFps"

        val streamer = H264Streamer(
            host = t.host,
            token = t.token,
            configProvider = { controllerRef.value?.currentConfig() },
            onConnected = { c -> mainHandler.post { connected = c } },
            onStats = { st ->
                mainHandler.post {
                    fps = st.fps
                    bitrateKbps = st.bitrateKbps
                    framesSent = st.framesSent
                    dropped = st.dropped
                }
            },
            onError = { msg -> mainHandler.post { connStatus = msg } },
            onNeedKeyframe = { controllerRef.value?.requestKeyframe() },
        )
        val controller = H264CameraController(
            context = context,
            width = STREAM_WIDTH,
            height = STREAM_HEIGHT,
            targetFps = selectedFps,
            requestedCameraId = camId,
            onEncodedFrame = { data, flags, tsUs -> streamer.enqueueFrame(data, flags, tsUs) },
            onConfigured = { cfg ->
                mainHandler.post {
                    encoderInfo = "${cfg.width}x${cfg.height} · ${cfg.fps} fps"
                    actualFps = cfg.fps
                    previewRotation = cfg.rotation
                    applyPreviewTransform()
                }
            },
            onError = { msg ->
                mainHandler.post {
                    cameraError = msg
                }
            },
        )
        controllerRef.value = controller
        streamerRef.value = streamer
        streaming = true
        streamer.start()
        controller.start()
        // depois do start() (que zera o previewSurface), anexa o SurfaceTexture do preview
        textureView.surfaceTexture?.let { st ->
            st.setDefaultBufferSize(STREAM_WIDTH, STREAM_HEIGHT)
            controller.setPreviewSurface(Surface(st))
        }
    }

    val latestStop by rememberUpdatedState(::stopStreaming)
    DisposableEffect(Unit) {
        onDispose { latestStop() }
    }

    fun pairWith(text: String): Boolean {
        val parsed = PairUrl.parse(text) ?: return false
        stopStreaming()
        prefs.edit().putString("paired_url", parsed.wsUrl).apply()
        pairedUrl = parsed.wsUrl
        scanning = false
        message = null
        return true
    }

    fun requestCamera(pending: String) {
        if (hasPermission) {
            if (pending == "scan") {
                stopStreaming()
                scanning = true
            }
        } else {
            pendingAction = pending
            permissionLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Bg)
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(horizontal = 16.dp, vertical = 12.dp)
    ) {
        Text(
            text = "SwitchVR Camera",
            color = TextMain,
            fontSize = 24.sp,
            fontWeight = FontWeight.Bold,
        )
        Text(
            text = "Streaming H.264 do celular para o PC · pareamento por QR Code",
            color = TextMuted,
            fontSize = 13.sp,
        )
        Spacer(Modifier.height(12.dp))

        StatusCard(
            connected = connected,
            streaming = streaming,
            fps = fps,
            bitrateKbps = bitrateKbps,
            frames = framesSent,
            dropped = dropped,
            encoderInfo = encoderInfo,
            actualFps = actualFps,
            selectedFps = selectedFps,
            detail = connStatus,
        )
        Spacer(Modifier.height(12.dp))

        val currentTarget = target
        when {
            scanning && hasPermission -> {
                QrScannerScreen(
                    modifier = Modifier.weight(1f),
                    onScanned = { text -> pairWith(text) },
                )
                Spacer(Modifier.height(10.dp))
                OutlinedButton(
                    onClick = { scanning = false },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Cancelar") }
            }

            currentTarget != null && hasPermission -> {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text("PC pareado · H.264 TCP ${AwbProtocol.STREAM_PORT}", color = TextMuted, fontSize = 12.sp)
                        Text(
                            currentTarget.displayHost,
                            color = TextMain,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 15.sp,
                        )
                    }
                    TextButton(onClick = {
                        stopStreaming()
                        prefs.edit().remove("paired_url").apply()
                        pairedUrl = null
                    }) { Text("Trocar") }
                }
                Spacer(Modifier.height(8.dp))

                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(16.dp))
                        .border(1.dp, BorderColor, RoundedCornerShape(16.dp))
                        .background(Color.Black)
                ) {
                    AndroidView(
                        modifier = Modifier.fillMaxSize(),
                        factory = { textureView },
                    )
                    // listener aplicado a cada composicao (barato) para capturar estado mais recente
                    DisposableEffect(textureView) {
                        textureView.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
                            override fun onSurfaceTextureAvailable(st: SurfaceTexture, w: Int, h: Int) {
                                st.setDefaultBufferSize(STREAM_WIDTH, STREAM_HEIGHT)
                                applyPreviewTransform()
                                controllerRef.value?.let { c ->
                                    c.setPreviewSurface(Surface(st))
                                }
                            }

                            override fun onSurfaceTextureSizeChanged(st: SurfaceTexture, w: Int, h: Int) {
                                applyPreviewTransform()
                            }

                            override fun onSurfaceTextureDestroyed(st: SurfaceTexture): Boolean {
                                controllerRef.value?.setPreviewSurface(null)
                                return true
                            }

                            override fun onSurfaceTextureUpdated(st: SurfaceTexture) {}
                        }
                        onDispose {
                            textureView.surfaceTextureListener = null
                        }
                    }

                    if (!streaming) {
                        Text(
                            text = "Preview da câmera traseira aparece ao iniciar o streaming H.264",
                            color = TextMuted,
                            fontSize = 12.sp,
                            textAlign = TextAlign.Center,
                            modifier = Modifier
                                .align(Alignment.Center)
                                .padding(16.dp),
                        )
                    }
                    val err = cameraError
                    if (err != null) {
                        Text(
                            text = err,
                            color = BadRed,
                            fontSize = 13.sp,
                            modifier = Modifier
                                .align(Alignment.BottomCenter)
                                .padding(12.dp)
                                .background(Color(0xCC3A0D18), RoundedCornerShape(8.dp))
                                .padding(8.dp),
                        )
                    }
                }
                Spacer(Modifier.height(10.dp))

                if (cameraOptions.isNotEmpty()) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(bottom = 8.dp)
                            .horizontalScroll(rememberScrollState()),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text("Câmera:", color = TextMuted, fontSize = 12.sp)
                        cameraOptions.forEach { opt ->
                            val selected = selectedCameraId == opt.id
                            OutlinedButton(
                                onClick = {
                                    if (selectedCameraId != opt.id) {
                                        selectedCameraId = opt.id
                                        if (streaming) startStreaming(currentTarget, opt.id)
                                    }
                                },
                                modifier = Modifier.height(36.dp),
                                shape = RoundedCornerShape(10.dp),
                                colors = ButtonDefaults.outlinedButtonColors(
                                    containerColor = if (selected) Accent else Color.Transparent,
                                    contentColor = if (selected) Color.White else TextMain,
                                ),
                            ) {
                                Text(opt.label, fontSize = 13.sp,
                                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal)
                            }
                        }
                    }
                }

                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(bottom = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text("FPS alvo:", color = TextMuted, fontSize = 12.sp)
                    listOf(30, 60, 120).forEach { fpsOption ->
                        val selected = selectedFps == fpsOption
                        OutlinedButton(
                            onClick = {
                                if (selectedFps != fpsOption) {
                                    selectedFps = fpsOption
                                    if (streaming) startStreaming(currentTarget)
                                    else actualFps = 0
                                }
                            },
                            modifier = Modifier.height(36.dp),
                            shape = RoundedCornerShape(10.dp),
                            colors = ButtonDefaults.outlinedButtonColors(
                                containerColor = if (selected) Accent else Color.Transparent,
                                contentColor = if (selected) Color.White else TextMain,
                            ),
                        ) {
                            Text("$fpsOption", fontSize = 13.sp, fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal)
                        }
                    }
                }

                val msg = connStatus
                if (msg != null) {
                    Text(
                        text = msg,
                        color = if (connected) OkGreen else TextMuted,
                        fontSize = 13.sp,
                        modifier = Modifier.padding(bottom = 6.dp),
                    )
                }

                Button(
                    onClick = {
                        if (streaming) stopStreaming() else startStreaming(currentTarget)
                    },
                    modifier = Modifier
                        .fillMaxWidth()
                        .height(58.dp),
                    shape = RoundedCornerShape(16.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = if (streaming) StopRed else Accent,
                        contentColor = Color.White,
                    ),
                ) {
                    Text(
                        text = if (streaming) "Parar" else "Iniciar streaming H264",
                        fontSize = 17.sp,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }

            else -> {
                Column(modifier = Modifier.weight(1f)) {
                    if (!hasPermission) {
                        InfoCard("Permissão de câmera necessária para escanear o QR e transmitir vídeo.")
                        Spacer(Modifier.height(12.dp))
                    }
                    Button(
                        onClick = { requestCamera("scan") },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(58.dp),
                        shape = RoundedCornerShape(16.dp),
                        colors = ButtonDefaults.buttonColors(
                            containerColor = Accent,
                            contentColor = Color.White,
                        ),
                    ) {
                        Text("Escanear QR do PC", fontSize = 17.sp, fontWeight = FontWeight.Bold)
                    }
                    Spacer(Modifier.height(10.dp))
                    OutlinedButton(
                        onClick = { showManual = !showManual },
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(52.dp),
                        shape = RoundedCornerShape(16.dp),
                    ) {
                        Text("Colar URL manualmente", fontSize = 15.sp)
                    }
                    if (showManual) {
                        Spacer(Modifier.height(10.dp))
                        OutlinedTextField(
                            value = manualText,
                            onValueChange = { manualText = it },
                            modifier = Modifier.fillMaxWidth(),
                            label = { Text("URL do pareamento") },
                            placeholder = { Text("https://192.168.x.x:8443/cam?t=...") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                        )
                        Spacer(Modifier.height(8.dp))
                        Button(
                            onClick = {
                                if (!pairWith(manualText)) {
                                    message = "URL inválida. Use a URL do QR (https://ip:porta/cam?t=token) ou wss://.../ws?t=token."
                                }
                            },
                            modifier = Modifier.fillMaxWidth().height(48.dp),
                            shape = RoundedCornerShape(14.dp),
                        ) {
                            Text("Parear com esta URL")
                        }
                    }
                    Spacer(Modifier.height(16.dp))
                    val msg = message
                    if (msg != null) {
                        InfoCard(msg, bad = true)
                        Spacer(Modifier.height(8.dp))
                    }
                    if (currentTarget != null && !hasPermission) {
                        Spacer(Modifier.height(8.dp))
                        OutlinedButton(
                            onClick = { requestCamera("preview") },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text("Pareado com ${currentTarget.displayHost} · Liberar câmera")
                        }
                    }
                    Spacer(Modifier.weight(1f))
                    Text(
                        text = "No PC, rode phone-camera/server.py e escaneie o QR Code exibido no terminal ou em pair.png.",
                        color = TextMuted,
                        fontSize = 12.sp,
                        lineHeight = 17.sp,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
    }
}

@Composable
private fun StatusCard(
    connected: Boolean,
    streaming: Boolean,
    fps: Float,
    bitrateKbps: Int,
    frames: Long,
    dropped: Long,
    encoderInfo: String,
    actualFps: Int,
    selectedFps: Int,
    detail: String?,
) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .border(1.dp, BorderColor, RoundedCornerShape(16.dp)),
        shape = RoundedCornerShape(16.dp),
        colors = CardDefaults.cardColors(containerColor = CardBg),
    ) {
        Column(Modifier.padding(14.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(
                        modifier = Modifier
                            .size(10.dp)
                            .clip(CircleShape)
                            .background(if (connected) OkGreen else BadRed)
                    )
                    Spacer(Modifier.size(8.dp))
                    Text(
                        text = if (connected) "TCP Conectado" else "TCP Desconectado",
                        color = if (connected) OkGreen else BadRed,
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 14.sp,
                    )
                }
                Text(
                    text = if (streaming) "Enviando H.264" else "Parado",
                    color = TextMuted,
                    fontSize = 12.sp,
                )
            }
            Spacer(Modifier.height(12.dp))
            Row(modifier = Modifier.fillMaxWidth()) {
                Stat("FPS", String.format("%.1f", fps), Modifier.weight(1f))
                Stat("Bitrate", "$bitrateKbps kbps", Modifier.weight(1.2f))
                Stat("Frames", frames.toString(), Modifier.weight(1f))
                Stat("Quedas", dropped.toString(), Modifier.weight(1f))
            }
            Spacer(Modifier.height(8.dp))
            Text(
                text = "Encoder: H.264 hardware · $encoderInfo · " +
                    if (actualFps > 0 && actualFps == selectedFps) "alvo $selectedFps fps"
                    else if (actualFps > 0) "alvo $selectedFps fps (aparelho limitou a $actualFps)"
                    else "alvo $selectedFps fps",
                color = TextMuted,
                fontSize = 11.sp,
            )
            if (detail != null) {
                Spacer(Modifier.height(4.dp))
                Text(
                    text = detail,
                    color = if (connected) OkGreen else TextMuted,
                    fontSize = 12.sp,
                )
            }
        }
    }
}

@Composable
private fun Stat(label: String, value: String, modifier: Modifier = Modifier) {
    Column(modifier = modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        Text(label.uppercase(), color = TextMuted, fontSize = 10.sp, letterSpacing = 0.5.sp)
        Spacer(Modifier.height(2.dp))
        Text(value, color = TextMain, fontSize = 15.sp, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

@Composable
private fun InfoCard(text: String, bad: Boolean = false) {
    val bg = if (bad) Color(0xFF3A0D18) else CardBg
    val fg = if (bad) Color(0xFFFFD7DE) else TextMain
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(bg)
            .border(1.dp, if (bad) Color(0xFFB04A5C) else BorderColor, RoundedCornerShape(12.dp))
            .padding(12.dp)
    ) {
        Text(text, color = fg, fontSize = 13.sp, lineHeight = 18.sp)
    }
}

@Composable
private fun QrScannerScreen(
    modifier: Modifier,
    onScanned: (String) -> Boolean,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    val previewView = remember {
        PreviewView(context).apply {
            scaleType = PreviewView.ScaleType.FIT_CENTER
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
        }
    }
    val analysisExecutor = remember { Executors.newSingleThreadExecutor() }
    val found = remember { AtomicBoolean(false) }
    val onScannedState by rememberUpdatedState(onScanned)
    var hint by remember { mutableStateOf("Aponte a câmera para o QR Code de pareamento exibido no PC.") }

    DisposableEffect(Unit) {
        onDispose { analysisExecutor.shutdown() }
    }

    Box(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(16.dp))
            .border(1.dp, Accent, RoundedCornerShape(16.dp))
            .background(Color.Black)
    ) {
        AndroidView(
            modifier = Modifier.fillMaxSize(),
            factory = { previewView },
        )
        Text(
            text = hint,
            color = TextMain,
            fontSize = 13.sp,
            textAlign = TextAlign.Center,
            modifier = Modifier
                .align(Alignment.BottomCenter)
                .padding(12.dp)
                .background(Color(0xCC0D1529), RoundedCornerShape(10.dp))
                .padding(horizontal = 12.dp, vertical = 8.dp),
        )
    }

    LaunchedEffect(lifecycleOwner) {
        try {
            val provider = context.cameraProvider()
            val preview = Preview.Builder().build().also {
                it.setSurfaceProvider(previewView.surfaceProvider)
            }
            val analysis = ImageAnalysis.Builder()
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .setTargetResolution(Size(1280, 720))
                .build()
            val reader = MultiFormatReader().apply {
                setHints(
                    mapOf(
                        DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
                        DecodeHintType.TRY_HARDER to true,
                    )
                )
            }

            analysis.setAnalyzer(analysisExecutor) { image ->
                try {
                    if (!found.get()) {
                        val lum = image.luminanceBytes()
                        val source = PlanarYUVLuminanceSource(
                            lum, image.width, image.height, 0, 0, image.width, image.height, false
                        )
                        val bitmap = BinaryBitmap(HybridBinarizer(source))
                        try {
                            val result = reader.decodeWithState(bitmap)
                            if (found.compareAndSet(false, true)) {
                                val text = result.text
                                mainHandler.post {
                                    val accepted = onScannedState(text)
                                    if (!accepted) {
                                        hint = "QR Code lido, mas não é um pareamento do SwitchVR. Tente outro."
                                        found.set(false)
                                    }
                                }
                            }
                        } catch (_: Exception) {
                            // ainda sem QR legível neste frame
                        } finally {
                            reader.reset()
                        }
                    }
                } catch (e: Exception) {
                    Log.w("SwvrCamera", "falha ao ler QR", e)
                } finally {
                    image.close()
                }
            }

            provider.unbindAll()
            provider.bindToLifecycle(
                lifecycleOwner,
                CameraSelector.DEFAULT_BACK_CAMERA,
                preview,
                analysis,
            )
            try {
                awaitCancellation()
            } finally {
                provider.unbindAll()
            }
        } catch (e: Exception) {
            Log.e("SwvrCamera", "erro scanner", e)
            hint = "Não foi possível abrir a câmera: ${e.message ?: e.javaClass.simpleName}"
        }
    }
}

private suspend fun Context.cameraProvider(): ProcessCameraProvider =
    suspendCancellableCoroutine { cont ->
        val future = ProcessCameraProvider.getInstance(this)
        future.addListener(
            {
                try {
                    cont.resume(future.get())
                } catch (e: Exception) {
                    cont.resumeWithException(e)
                }
            },
            ContextCompat.getMainExecutor(this)
        )
    }
