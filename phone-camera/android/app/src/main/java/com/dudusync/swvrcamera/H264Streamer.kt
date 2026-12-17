package com.dudusync.swvrcamera

import android.util.Log
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.util.ArrayDeque

/**
 * Cliente TCP do stream H.264 (porta 29770): handshake AUTH + VIDEO_CONFIG e envio de
 * frames com fila capacidade 2 drop-oldest e reconexao automatica.
 * Baseado em vorlie/Android-Webcam-Bridge (MIT).
 */
class H264Streamer(
    private val host: String,
    private val token: String,
    private val port: Int = AwbProtocol.STREAM_PORT,
    private val configProvider: () -> VideoConfig?,
    private val onConnected: (Boolean) -> Unit,
    private val onStats: (StreamStats) -> Unit,
    private val onError: (String?) -> Unit,
    private val onNeedKeyframe: () -> Unit,
) {
    data class VideoConfig(
        val width: Int,
        val height: Int,
        val fps: Int,
        val captureFps: Int,
        val bitrateBps: Int,
        val sensorOrientation: Int,
        val rotation: Int,
    )

    data class StreamStats(
        val fps: Float,
        val bitrateKbps: Int,
        val framesSent: Long,
        val dropped: Long,
    )

    private class Frame(val data: ByteArray, val flags: Int, val timestampUs: Long)

    private val lock = Object()
    private val queue = ArrayDeque<Frame>(2)
    @Volatile
    private var running = false
    private var worker: Thread? = null
    @Volatile
    private var socket: Socket? = null
    @Volatile
    private var out: OutputStream? = null
    @Volatile
    private var reader: Thread? = null

    private var awaitingKeyframe = false
    private var framesSent = 0L
    private var dropped = 0L
    private var windowFrames = 0
    private var windowBytes = 0L
    private var windowStartNs = 0L
    private var lastConfigSent: VideoConfig? = null

    fun start() {
        if (running) return
        running = true
        synchronized(lock) {
            queue.clear()
            awaitingKeyframe = true
            framesSent = 0L
            dropped = 0L
            windowFrames = 0
            windowBytes = 0L
            windowStartNs = 0L
        }
        worker = Thread({ runLoop() }, "h264-stream").apply { start() }
    }

    fun stop() {
        running = false
        synchronized(lock) { lock.notifyAll() }
        closeSocket()
        worker?.join(1500)
        worker = null
        val s = synchronized(lock) {
            queue.clear()
            awaitingKeyframe = false
            StreamStats(0f, 0, framesSent, dropped)
        }
        onConnected(false)
        onStats(s)
    }

    fun updateConfig() {
        // se a config mudar com o socket ativo, reenvia VIDEO_CONFIG
        val cfg = configProvider() ?: return
        val sock = socket
        if (sock != null && sock.isConnected && cfg != lastConfigSent) {
            synchronized(lock) { lastConfigSent = cfg }
            // o writer reenvia no proximo ciclo? simples: fecha e reconecta para refazer o handshake
            runCatching { sock.close() }
        }
    }

    fun enqueueFrame(data: ByteArray, flags: Int, timestampUs: Long) {
        if (!running) return
        val isKey = (flags and AwbProtocol.FLAG_KEYFRAME) != 0
        val isConfigOnly = !isKey && (flags and AwbProtocol.FLAG_CODEC_CONFIG) != 0
        synchronized(lock) {
            if (!running) return
            if (socket == null) {
                // desconectado: descarta tudo
                return
            }
            if (awaitingKeyframe && !isConfigOnly) {
                if (isKey) {
                    awaitingKeyframe = false
                } else {
                    dropped++
                    return
                }
            }
            if (queue.size >= 2) {
                // Nunca descartar um P-frame solto (quebra a cadeia de referencia e
                // causa "derretida" ate o proximo keyframe). Limpa a fila, pede um
                // keyframe novo e volta a esperar por ele.
                queue.clear()
                dropped++
                awaitingKeyframe = true
                onNeedKeyframe()
                if (isKey) {
                    awaitingKeyframe = false
                } else if (!isConfigOnly) {
                    dropped++
                    return
                }
            }
            queue.addLast(Frame(data, flags, timestampUs))
            lock.notifyAll()
        }
    }

    private fun closeSocket() {
        val s = socket
        socket = null
        out = null
        runCatching { s?.close() }
    }

    private fun runLoop() {
        var lastErrMsg: String? = null
        while (running) {
            if (socket == null) {
                val cfg = configProvider()
                if (cfg == null) {
                    sleepQuiet(100)
                    continue
                }
                try {
                    val sock = Socket()
                    sock.tcpNoDelay = true
                    sock.connect(InetSocketAddress(host, port), 3000)
                    val o = BufferedOutputStream(sock.getOutputStream(), 64 * 1024)
                    val nowUs = System.nanoTime() / 1000
                    val auth = JSONObject().put("t", token).toString().toByteArray(Charsets.UTF_8)
                    AwbProtocol.writePacket(o, AwbProtocol.MSG_AUTH, 0, nowUs, auth)
                    val configJson = JSONObject()
                        .put("codec", "h264")
                        .put("width", cfg.width)
                        .put("height", cfg.height)
                        .put("fps", cfg.fps)
                        .put("capture_fps", cfg.captureFps)
                        .put("bitrate", cfg.bitrateBps)
                        .put("sensor_orientation", cfg.sensorOrientation)
                        .put("rotation", cfg.rotation)
                        .toString().toByteArray(Charsets.UTF_8)
                    AwbProtocol.writePacket(o, AwbProtocol.MSG_VIDEO_CONFIG, 0, nowUs, configJson)
                    o.flush()
                    synchronized(lock) {
                        socket = sock
                        out = o
                        queue.clear()
                        awaitingKeyframe = true
                        windowStartNs = System.nanoTime()
                        windowFrames = 0
                        windowBytes = 0L
                        lock.notifyAll()
                    }
                    lastConfigSent = cfg
                    lastErrMsg = null
                    Log.i(TAG, "TCP conectado $host:$port AUTH+VIDEO_CONFIG rot=${cfg.rotation}")
                    onError(null)
                    onConnected(true)
                    onNeedKeyframe()
                    // canal reverso: servidor manda 'K' quando precisa de keyframe (fila cheia/erro)
                    val sockRef = socket
                    if (sockRef != null) {
                        reader?.let { runCatching { it.interrupt() } }
                        reader = Thread({
                            try {
                                val inp = sockRef.getInputStream()
                                val buf = ByteArray(16)
                                while (running && socket === sockRef && !sockRef.isClosed) {
                                    val n = inp.read(buf)
                                    if (n <= 0) break
                                    for (i in 0 until n) {
                                        if (buf[i] == 'K'.code.toByte()) {
                                            Log.i(TAG, "keyframe remoto solicitado")
                                            onNeedKeyframe()
                                        }
                                    }
                                }
                            } catch (_: Exception) {
                            }
                        }, "h264-reverse").apply { isDaemon = true; start() }
                    }
                } catch (e: Exception) {
                    val msg = "Sem conexão TCP com $host:$port (${e.javaClass.simpleName}). Reconectando…"
                    if (msg != lastErrMsg) {
                        lastErrMsg = msg
                        Log.w(TAG, msg)
                        onError(msg)
                    }
                    sleepQuiet(1500)
                    continue
                }
            }

            val frame: Frame? = synchronized(lock) {
                if (running && socket != null && queue.isEmpty()) {
                    try {
                        // espera curto para tambem atualizar stats a 1Hz
                        lock.wait(200)
                    } catch (_: InterruptedException) {
                    }
                }
                if (!running || socket == null) null else queue.pollFirst()
            }

            val o = currentOut()
            if (frame != null && o != null) {
                try {
                    val hdr = AwbProtocol.buildHeader(
                        AwbProtocol.MSG_VIDEO_FRAME,
                        frame.flags,
                        frame.timestampUs,
                        frame.data.size,
                    )
                    o.write(hdr)
                    o.write(frame.data)
                    o.flush()
                    synchronized(lock) {
                        framesSent++
                        windowFrames++
                        windowBytes += hdr.size + frame.data.size
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "escrita TCP falhou: ${e.message}")
                    closeSocket()
                    synchronized(lock) {
                        queue.clear()
                        awaitingKeyframe = true
                    }
                    onConnected(false)
                    onNeedKeyframe()
                    sleepQuiet(1000)
                    continue
                }
            }
            emitStatsIfDue()
        }
    }

    private fun currentOut(): OutputStream? = out

    private fun emitStatsIfDue() {
        val now = System.nanoTime()
        var stats: StreamStats? = null
        synchronized(lock) {
            if (windowStartNs == 0L) windowStartNs = now
            val elapsed = (now - windowStartNs) / 1_000_000_000.0
            if (elapsed >= 1.0) {
                val fps = (windowFrames / elapsed).toFloat()
                val kbps = ((windowBytes * 8.0 / elapsed) / 1000.0).toInt()
                stats = StreamStats(fps, kbps, framesSent, dropped)
                windowStartNs = now
                windowFrames = 0
                windowBytes = 0L
            }
        }
        stats?.let { onStats(it) }
    }

    private fun sleepQuiet(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
        }
    }

    companion object {
        private const val TAG = "SwvrH264Stream"
    }
}
