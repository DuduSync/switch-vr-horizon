package com.dudusync.swvrcamera

import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder

data class PairTarget(
    /** Mantido por compatibilidade com o parser/testes antigos (WebSocket nao e' mais usado). */
    val wsUrl: String,
    val displayHost: String,
    /** IP/hostname sem porta, usado no TCP H.264 (porta fixa 29770). */
    val host: String,
    /** Token do pareamento (URL-decoded). */
    val token: String,
)

/** Converte a URL do QR (`https://ip:port/cam?t=token`) ou uma URL `ws(s)://.../ws?t=` em alvo de pareamento. */
object PairUrl {
    private val tokenRegex = Regex("(?:^|&)t=([^&]+)")

    fun parse(input: String): PairTarget? {
        val raw = input.trim()
        val normalized = when {
            raw.startsWith("wss://", ignoreCase = true) -> "wss://" + raw.substring(6)
            raw.startsWith("ws://", ignoreCase = true) -> "ws://" + raw.substring(5)
            raw.startsWith("https://", ignoreCase = true) -> "wss://" + raw.substring(8)
            raw.startsWith("http://", ignoreCase = true) -> "ws://" + raw.substring(7)
            else -> return null
        }
        val uri = try {
            URI(normalized)
        } catch (e: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        val rawHost = uri.host?.trim().orEmpty()
        if (rawHost.isEmpty()) return null
        val port = if (uri.port > 0) uri.port else if (scheme == "wss") 443 else 80
        val path = (uri.path ?: "").trimEnd('/')
        if (path != "/cam" && path != "/ws") return null
        val token = tokenRegex.find(uri.query ?: "")?.groupValues?.get(1)?.trim().orEmpty()
        if (token.isEmpty()) return null
        val decodedToken = try {
            URLDecoder.decode(token, "UTF-8")
        } catch (e: Exception) {
            token
        }
        val host = if (rawHost.contains(":") && !rawHost.startsWith("[")) "[$rawHost]" else rawHost
        val hostPort = "$host:$port"
        val encodedToken = URLEncoder.encode(token, "UTF-8").replace("+", "%20")
        return PairTarget("$scheme://$hostPort/ws?t=$encodedToken", hostPort, rawHost, decodedToken)
    }
}
