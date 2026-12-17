package com.dudusync.swvrcamera

import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import androidx.camera.core.ImageProxy
import java.io.ByteArrayOutputStream

/** Converte YUV_420_888 (Y + UV intercalado) para NV21 (Y + VU). */
fun ImageProxy.yuv420ToNv21(): ByteArray {
    val w = width
    val h = height
    val out = ByteArray(w * h * 3 / 2)
    val yPlane = planes[0]
    val uPlane = planes[1]
    val vPlane = planes[2]

    val yBuf = yPlane.buffer
    val yRowStride = yPlane.rowStride
    val yPixelStride = yPlane.pixelStride
    var pos = 0
    for (row in 0 until h) {
        val base = row * yRowStride
        if (yPixelStride == 1) {
            yBuf.position(base)
            yBuf.get(out, pos, w)
            pos += w
        } else {
            for (col in 0 until w) out[pos++] = yBuf.get(base + col * yPixelStride)
        }
    }

    val uvRowStride = vPlane.rowStride
    val uvPixelStride = vPlane.pixelStride
    val vBuf = vPlane.buffer
    val uBuf = uPlane.buffer
    val chromaHeight = h / 2
    val chromaWidth = w / 2
    for (row in 0 until chromaHeight) {
        val base = row * uvRowStride
        for (col in 0 until chromaWidth) {
            out[pos++] = vBuf.get(base + col * uvPixelStride)
            out[pos++] = uBuf.get(base + col * uvPixelStride)
        }
    }
    return out
}

/** JPEG quality 75 a partir do ImageProxy YUV (Y plane já com a rotação de saída aplicada). */
fun ImageProxy.toJpeg(quality: Int = 75): ByteArray {
    val nv21 = yuv420ToNv21()
    val out = ByteArrayOutputStream(nv21.size / 4)
    YuvImage(nv21, ImageFormat.NV21, width, height, null)
        .compressToJpeg(Rect(0, 0, width, height), quality, out)
    return out.toByteArray()
}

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
