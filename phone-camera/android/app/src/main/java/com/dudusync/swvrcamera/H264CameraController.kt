package com.dudusync.swvrcamera

import android.annotation.SuppressLint
import android.content.Context
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import android.util.Range
import android.view.Surface
import java.util.concurrent.Executors

/**
 * Opcao de camera para o seletor da UI (id interno + rotulo amigavel por FOV).
 */
data class CameraOption(
    val id: String,
    val label: String,
    val facingBack: Boolean,
    val fovDeg: Double,
    val focalMm: Double,
)

/**
 * Camera2 (selecionavel: wide/ultra-wide/telefoto/frontal) + Surface do encoder H.264 +
 * preview opcional (TextureView) na mesma sessao.
 * Baseado em vorlie/Android-Webcam-Bridge (MIT, camera/CameraController.kt).
 */
class H264CameraController(
    private val context: Context,
    val width: Int = 1280,
    val height: Int = 720,
    val targetFps: Int = 60,
    private val requestedCameraId: String? = null,
    private val onEncodedFrame: (data: ByteArray, flags: Int, timestampUs: Long) -> Unit,
    private val onConfigured: (H264Streamer.VideoConfig) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val cameraManager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private var thread: HandlerThread? = null
    private var handler: Handler? = null

    private var cameraDevice: CameraDevice? = null
    private var captureSession: CameraCaptureSession? = null
    private var encoder: H264Encoder? = null
    private var sessionExecutor: java.util.concurrent.ExecutorService? = null

    private var previewSurface: Surface? = null
    private var activeCameraId: String = "0"
    private var sensorOrientation: Int = 90
        private set

    /** FPS efetivo escolhido a partir dos ranges AE suportados (pode ser menor que targetFps). */
    var actualFps: Int = targetFps
        private set
    var bitrateBps: Int = bitrateForFps(targetFps)
        private set

    /** Graus para deixar a imagem em pe no PC: camera traseira menos a rotacao atual da tela. */
    private fun computeRotation(): Int = ((sensorOrientation - displayRotationDegrees()) % 360 + 360) % 360

    @Suppress("DEPRECATION")
    private fun displayRotationDegrees(): Int {
        val wm = context.getSystemService(Context.WINDOW_SERVICE) as android.view.WindowManager
        val rotation = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            context.display?.rotation ?: android.view.Surface.ROTATION_0
        } else {
            wm.defaultDisplay.rotation
        }
        return when (rotation) {
            android.view.Surface.ROTATION_90 -> 90
            android.view.Surface.ROTATION_180 -> 180
            android.view.Surface.ROTATION_270 -> 270
            else -> 0
        }
    }
    private var selectedFpsRange: Range<Int>? = null

    fun currentConfig(): H264Streamer.VideoConfig? {
        if (cameraDevice == null) return null
        return H264Streamer.VideoConfig(
            width = width,
            height = height,
            fps = actualFps,
            captureFps = actualFps,
            bitrateBps = bitrateBps,
            sensorOrientation = sensorOrientation,
            rotation = computeRotation(),
        )
    }

    fun setPreviewSurface(surface: Surface?) {
        val old = previewSurface
        previewSurface = surface
        if (old != null && old !== surface) {
            runCatching { old.release() }
        }
        if (cameraDevice != null) {
            handler?.post { recreateSession() }
        }
    }

    @SuppressLint("MissingPermission")
    fun start() {
        stop()
        val t = HandlerThread("h264-camera").apply { start() }
        thread = t
        handler = Handler(t.looper)

        val requested = requestedCameraId?.takeIf { it in cameraManager.cameraIdList }
        val rearId = requested ?: findRearCameraId()
        activeCameraId = rearId
        val chars = cameraManager.getCameraCharacteristics(rearId)
        sensorOrientation = chars.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 90
        val availableRanges = chars.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.toList()
        selectedFpsRange = pickFpsRange(chars, targetFps)
        actualFps = selectedFpsRange?.upper ?: targetFps
        bitrateBps = bitrateForFps(actualFps)
        Log.i(TAG, "AE ranges disponiveis: $availableRanges -> alvo=${targetFps}fps efetivo=${actualFps}fps range=$selectedFpsRange bitrate=$bitrateBps")

        try {
            cameraManager.openCamera(rearId, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    cameraDevice = camera
                    recreateSession()
                }

                override fun onDisconnected(camera: CameraDevice) {
                    camera.close()
                    if (cameraDevice === camera) cameraDevice = null
                }

                override fun onError(camera: CameraDevice, error: Int) {
                    Log.e(TAG, "Camera $rearId erro $error")
                    camera.close()
                    if (cameraDevice === camera) cameraDevice = null
                    onError("Câmera desconectada (erro $error)")
                }
            }, handler)
        } catch (e: Exception) {
            Log.e(TAG, "openCamera falhou", e)
            onError("Não foi possível abrir a câmera: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun findRearCameraId(): String {
        val ids = cameraManager.cameraIdList
        if (ids.isEmpty()) throw IllegalStateException("Nenhuma câmera encontrada")
        for (id in ids) {
            val facing = cameraManager.getCameraCharacteristics(id)
                .get(CameraCharacteristics.LENS_FACING)
            if (facing == CameraCharacteristics.LENS_FACING_BACK) return id
        }
        return ids[0]
    }

    private fun bitrateForFps(fps: Int): Int = when {
        fps >= 100 -> 14_000_000
        fps >= 50 -> 10_000_000
        else -> 5_000_000
    }

    private fun pickFpsRange(chars: CameraCharacteristics, wanted: Int): Range<Int> {
        val ranges = chars.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)
            ?.filter { it.upper >= 15 } ?: return Range(wanted, wanted)
        if (ranges.isEmpty()) return Range(wanted, wanted)
        // 1) range fixo (wanted,wanted); 2) range variavel com upper wanted;
        // 3) range fixo acima do pedido; 4) range variavel acima; 5) fallback: maior range fixo
        // suportado (ex.: pediu 120 e o aparelho so oferece ate (60,60)).
        return ranges.firstOrNull { it.lower == wanted && it.upper == wanted }
            ?: ranges.filter { it.upper == wanted && it.lower >= 15 }.maxByOrNull { it.lower }
            ?: ranges.filter { it.lower == it.upper && it.upper > wanted }
                .minByOrNull { it.upper }
            ?: ranges.filter { it.upper > wanted && it.lower >= 15 }
                .minByOrNull { it.upper }
            ?: ranges.filter { it.lower == it.upper }.maxByOrNull { it.upper }
            ?: ranges.maxByOrNull { it.upper }
            ?: Range(wanted, wanted)
    }

    private fun recreateSession() {
        val device = cameraDevice ?: return
        val h = handler ?: return
        try {
            captureSession?.stopRepeating()
        } catch (_: Exception) {
        }
        try {
            captureSession?.close()
        } catch (_: Exception) {
        }
        captureSession = null
        encoder?.stop()
        encoder = null

        try {
            val enc = H264Encoder(width, height, actualFps, bitrateBps, onEncodedFrame)
            val encSurface = enc.start()
            encoder = enc

            val surfaces = mutableListOf(encSurface)
            val preview = previewSurface?.takeIf { it.isValid }
            if (preview != null) surfaces.add(preview)

            val callback = object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(session: CameraCaptureSession) {
                    captureSession = session
                    applyRepeatingRequest()
                    val cfg = H264Streamer.VideoConfig(
                        width = width,
                        height = height,
                        fps = actualFps,
                        captureFps = actualFps,
                        bitrateBps = bitrateBps,
                        sensorOrientation = sensorOrientation,
                        rotation = computeRotation(),
                    )
                    onConfigured(cfg)
                    Log.i(TAG, "sessao H264 configurada ${width}x$height@${actualFps} " +
                        "fpsRange=$selectedFpsRange sensorRot=$sensorOrientation preview=${preview != null}")
                }

                override fun onConfigureFailed(session: CameraCaptureSession) {
                    Log.e(TAG, "Falha ao configurar sessao ${width}x$height")
                    onError("Falha ao configurar a sessão de câmera ${width}x$height")
                }
            }

            val executor = Executors.newSingleThreadExecutor()
            sessionExecutor?.shutdown()
            sessionExecutor = executor
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                val configs = surfaces.map { OutputConfiguration(it) }
                val sessionConfig = SessionConfiguration(
                    SessionConfiguration.SESSION_REGULAR,
                    configs,
                    executor,
                    callback,
                )
                device.createCaptureSession(sessionConfig)
            } else {
                @Suppress("DEPRECATION")
                device.createCaptureSession(surfaces, callback, h)
            }
        } catch (e: Exception) {
            Log.e(TAG, "recreateSession falhou", e)
            onError("Não foi possível iniciar o encoder H.264: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    private fun applyRepeatingRequest() {
        val device = cameraDevice ?: return
        val session = captureSession ?: return
        val encSurface = encoder?.inputSurface ?: return

        val builder = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
            addTarget(encSurface)
            previewSurface?.takeIf { it.isValid }?.let { addTarget(it) }
            set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
            set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
            selectedFpsRange?.let { set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, it) }
        }
        try {
            session.setRepeatingRequest(builder.build(), null, handler)
        } catch (e: Exception) {
            Log.w(TAG, "setRepeatingRequest falhou", e)
        }
    }

    fun requestKeyframe() {
        encoder?.requestSyncFrame()
    }

    fun stop() {
        try {
            captureSession?.stopRepeating()
        } catch (_: Exception) {
        }
        try {
            captureSession?.close()
        } catch (_: Exception) {
        }
        captureSession = null
        try {
            cameraDevice?.close()
        } catch (_: Exception) {
        }
        cameraDevice = null
        encoder?.stop()
        encoder = null
        sessionExecutor?.shutdown()
        sessionExecutor = null
        thread?.quitSafely()
        thread = null
        handler = null
        val oldPreview = previewSurface
        previewSurface = null
        runCatching { oldPreview?.release() }
    }

    companion object {
        private const val TAG = "SwvrH264Cam"
    }
}

/** Lista as cameras do aparelho com rotulo por campo de visao (Ultra-wide/Wide/Telefoto/Frontal). */
fun listCameras(context: Context): List<CameraOption> {
    val mgr = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    val out = mutableListOf<CameraOption>()
    for (id in mgr.cameraIdList) {
        try {
            val ch = mgr.getCameraCharacteristics(id)
            val back = ch.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
            val focal = ch.get(CameraCharacteristics.LENS_INFO_AVAILABLE_FOCAL_LENGTHS)
                ?.firstOrNull()?.toDouble() ?: 0.0
            val size = ch.get(CameraCharacteristics.SENSOR_INFO_PHYSICAL_SIZE)
            val fov = if (focal > 0.0 && size != null) {
                val diag = Math.hypot(size.width.toDouble(), size.height.toDouble())
                Math.toDegrees(2.0 * Math.atan(diag / (2.0 * focal)))
            } else 0.0
            val kind = when {
                !back -> "Frontal"
                fov >= 95.0 -> "Ultra-wide"
                fov >= 60.0 -> "Wide"
                fov > 0.0 -> "Telefoto"
                else -> "Câmera"
            }
            val mm = if (focal > 0) " ${Math.round(focal)}mm" else ""
            out.add(CameraOption(id = id, label = "$kind$mm", facingBack = back, fovDeg = fov, focalMm = focal))
        } catch (_: Exception) {
        }
    }
    // Traseiras primeiro, da mais aberta (ultra-wide) para a mais fechada; frontais depois.
    return out.sortedWith(compareBy<CameraOption> { if (it.facingBack) 0 else 1 }.thenByDescending { it.fovDeg })
}
