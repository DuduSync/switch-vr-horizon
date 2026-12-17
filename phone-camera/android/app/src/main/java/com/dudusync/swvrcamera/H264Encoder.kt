package com.dudusync.swvrcamera

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.Surface
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Encoder H.264 em hardware (MediaCodec AVC, Surface de entrada, Baseline, CBR, low latency).
 * Baseado em vorlie/Android-Webcam-Bridge (MIT, camera/H264Encoder.kt).
 */
class H264Encoder(
    val width: Int,
    val height: Int,
    val fps: Int,
    val bitrateBps: Int,
    private val onEncodedFrame: (data: ByteArray, flags: Int, timestampUs: Long) -> Unit,
) {
    private var codec: MediaCodec? = null
    var inputSurface: Surface? = null
        private set

    private val running = AtomicBoolean(false)
    private var drainThread: Thread? = null
    @Volatile
    private var cachedConfig: ByteArray? = null

    fun start(): Surface {
        val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(
                MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface
            )
            setInteger(MediaFormat.KEY_BIT_RATE, bitrateBps)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                setInteger(MediaFormat.KEY_LATENCY, 1)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
            }
        }

        val mc = tryConfigureWithProfile(format)
        val surface = mc.createInputSurface()
        mc.start()
        codec = mc
        inputSurface = surface
        running.set(true)
        cachedConfig = null

        drainThread = Thread({ drainLoop(mc) }, "h264-drain").apply { start() }
        return surface
    }

    private fun tryConfigureWithProfile(baseFormat: MediaFormat): MediaCodec {
        // High profile comprime bem melhor (menos blocos/borrado) que Baseline; cai
        // para Main/Baseline se o encoder da fabricante recusar.
        val profiles = listOf(
            MediaCodecInfo.CodecProfileLevel.AVCProfileHigh,
            MediaCodecInfo.CodecProfileLevel.AVCProfileMain,
            MediaCodecInfo.CodecProfileLevel.AVCProfileBaseline,
        )
        for (profile in profiles) {
            try {
                val mc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
                val fmt = MediaFormat(baseFormat).apply {
                    setInteger(MediaFormat.KEY_PROFILE, profile)
                    try {
                        setInteger(MediaFormat.KEY_LEVEL, MediaCodecInfo.CodecProfileLevel.AVCLevel42)
                    } catch (_: Exception) {
                    }
                }
                mc.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                Log.i(TAG, "MediaCodec AVC profile=$profile level=42 bitrate=${baseFormat.getInteger(MediaFormat.KEY_BIT_RATE)} fps=${baseFormat.getInteger(MediaFormat.KEY_FRAME_RATE)}")
                return mc
            } catch (e: Exception) {
                Log.w(TAG, "profile $profile recusado, tentando proximo", e)
            }
        }
        val mc = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        mc.configure(baseFormat, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
        return mc
    }

    fun requestSyncFrame() {
        val mc = codec ?: return
        try {
            val params = Bundle().apply {
                putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0)
            }
            mc.setParameters(params)
        } catch (e: Exception) {
            Log.w(TAG, "requestSyncFrame falhou", e)
        }
    }

    fun stop() {
        running.set(false)
        try {
            codec?.signalEndOfInputStream()
        } catch (_: Exception) {
        }
        drainThread?.join(1000)
        drainThread = null
        try {
            codec?.stop()
        } catch (_: Exception) {
        }
        try {
            codec?.release()
        } catch (_: Exception) {
        }
        codec = null
        inputSurface?.release()
        inputSurface = null
        cachedConfig = null
    }

    private fun drainLoop(mc: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (running.get()) {
            val outIdx = try {
                mc.dequeueOutputBuffer(info, 10_000)
            } catch (_: IllegalStateException) {
                break
            }
            if (outIdx < 0) continue

            try {
                val buf = mc.getOutputBuffer(outIdx) ?: continue
                if (info.size > 0) {
                    buf.position(info.offset)
                    buf.limit(info.offset + info.size)
                    val raw = ByteArray(info.size)
                    buf.get(raw)

                    val isConfig = (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0
                    val isKey = (info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0

                    if (isConfig) {
                        cachedConfig = raw
                        onEncodedFrame(raw, AwbProtocol.FLAG_CODEC_CONFIG, info.presentationTimeUs)
                    } else if (isKey) {
                        val cfg = cachedConfig
                        val combined = if (cfg != null) {
                            ByteArray(cfg.size + raw.size).also {
                                System.arraycopy(cfg, 0, it, 0, cfg.size)
                                System.arraycopy(raw, 0, it, cfg.size, raw.size)
                            }
                        } else {
                            raw
                        }
                        val flags = AwbProtocol.FLAG_KEYFRAME or
                            if (cfg != null) AwbProtocol.FLAG_CODEC_CONFIG else 0
                        onEncodedFrame(combined, flags, info.presentationTimeUs)
                    } else {
                        onEncodedFrame(raw, 0, info.presentationTimeUs)
                    }
                }
            } catch (e: Exception) {
                Log.w(TAG, "falha ao ler buffer de saida", e)
            } finally {
                try {
                    mc.releaseOutputBuffer(outIdx, false)
                } catch (_: Exception) {
                }
            }
        }
    }

    companion object {
        private const val TAG = "SwvrH264Encoder"
    }
}
