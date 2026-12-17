package com.dudusync.swvrcamera

import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Protocolo AWB-like (18 bytes header big-endian + payload), porta TCP 29770.
 * Baseado em vorlie/Android-Webcam-Bridge (MIT, android-app/.../net/Protocol.kt).
 */
object AwbProtocol {
    const val MAGIC = 0x4157
    const val VERSION = 1
    const val HEADER_LEN = 18
    const val MAX_PAYLOAD_LEN = 8 * 1024 * 1024

    const val FLAG_KEYFRAME = 0x0001
    const val FLAG_CODEC_CONFIG = 0x0002

    const val MSG_AUTH = 0x02
    const val MSG_VIDEO_CONFIG = 0x06
    const val MSG_VIDEO_FRAME = 0x07

    const val STREAM_PORT = 29770

    fun buildHeader(msgType: Int, flags: Int, timestampUs: Long, payloadLen: Int): ByteArray {
        val buf = ByteBuffer.allocate(HEADER_LEN).order(ByteOrder.BIG_ENDIAN)
        buf.putShort(MAGIC.toShort())
        buf.put(VERSION.toByte())
        buf.put(msgType.toByte())
        buf.putShort(flags.toShort())
        buf.putLong(timestampUs)
        buf.putInt(payloadLen)
        return buf.array()
    }

    fun writePacket(out: OutputStream, msgType: Int, flags: Int, timestampUs: Long, payload: ByteArray) {
        require(payload.size <= MAX_PAYLOAD_LEN) { "payload grande demais: ${payload.size}" }
        out.write(buildHeader(msgType, flags, timestampUs, payload.size))
        out.write(payload)
    }
}
