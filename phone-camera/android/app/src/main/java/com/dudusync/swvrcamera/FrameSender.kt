package com.dudusync.swvrcamera

import android.os.Handler
import android.os.Looper
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import java.security.SecureRandom
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/**
 * Mantém o WebSocket wss:// do servidor local e reconecta sozinho.
 * O servidor usa certificado self-signed; por ser LAN local, aceitamos qualquer certificado.
 */
class FrameSender(
    private val wsUrl: String,
    private val onConnected: (Boolean) -> Unit,
    private val onStatus: (String?) -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())

    @Volatile
    private var stopped = false

    @Volatile
    private var ws: WebSocket? = null

    private val reconnectTask = Runnable { connect() }

    fun start() {
        stopped = false
        connect()
    }

    fun stop() {
        stopped = true
        handler.removeCallbacks(reconnectTask)
        ws?.close(1000, "app parado")
        ws = null
        onConnected(false)
    }

    private fun connect() {
        if (stopped) return
        emitStatus("Conectando…")
        val request = Request.Builder().url(wsUrl).build()
        val socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (stopped) {
                    webSocket.close(1000, null)
                    return
                }
                ws = webSocket
                emitConnected(true)
                emitStatus(null)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (ws === webSocket) ws = null
                emitConnected(false)
                scheduleReconnect()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (ws === webSocket) ws = null
                emitConnected(false)
                if (stopped) return
                if (response?.code == 403) {
                    emitStatus("Token inválido. Escaneie o QR Code de novo no PC.")
                } else {
                    emitStatus("Conexão caiu. Reconectando…")
                    scheduleReconnect()
                }
            }
        })
        if (ws == null) ws = socket
    }

    private fun scheduleReconnect() {
        if (stopped) return
        handler.removeCallbacks(reconnectTask)
        handler.postDelayed(reconnectTask, 2000)
    }

    private fun emitConnected(value: Boolean) = handler.post { if (!stopped || !value) onConnected(value) }

    private fun emitStatus(value: String?) = handler.post { if (!stopped) onStatus(value) }

    fun canSend(): Boolean {
        val socket = ws ?: return false
        return socket.queueSize() < MAX_QUEUED_BYTES
    }

    fun send(jpeg: ByteArray): Boolean {
        val socket = ws ?: return false
        if (socket.queueSize() >= MAX_QUEUED_BYTES) return false
        return socket.send(jpeg.toByteString())
    }

    companion object {
        private const val MAX_QUEUED_BYTES = 1024L * 1024L

        private val client: OkHttpClient by lazy {
            val trustAll = object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
                override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {}
                override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            }
            val sslContext = SSLContext.getInstance("TLS").apply {
                init(null, arrayOf(trustAll), SecureRandom())
            }
            OkHttpClient.Builder()
                .sslSocketFactory(sslContext.socketFactory, trustAll)
                .hostnameVerifier { _, _ -> true }
                .connectTimeout(5, TimeUnit.SECONDS)
                .readTimeout(0, TimeUnit.MILLISECONDS)
                .build()
        }
    }
}
