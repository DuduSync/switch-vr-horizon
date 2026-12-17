package com.dudusync.swvrcamera

import androidx.camera.core.ImageProxy

/** Copia só o Y plane (luminância) para decodificação do QR Code com ZXing. */
fun ImageProxy.luminanceBytes(): ByteArray {
    val w = width
    val h = height
    val yPlane = planes[0]
    val yBuf = yPlane.buffer
    val rowStride = yPlane.rowStride
    val pixelStride = yPlane.pixelStride
    val out = ByteArray(w * h)
    var pos = 0
    for (row in 0 until h) {
        val base = row * rowStride
        if (pixelStride == 1) {
            yBuf.position(base)
            yBuf.get(out, pos, w)
            pos += w
        } else {
            for (col in 0 until w) out[pos++] = yBuf.get(base + col * pixelStride)
        }
    }
    return out
}
