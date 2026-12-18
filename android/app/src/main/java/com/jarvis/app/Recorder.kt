package com.jarvis.app

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.max
import kotlin.math.sqrt

/** Records one spoken request: waits for speech, stops after a pause. Same logic as the PC hub. */
object Recorder {
    private const val RATE = 16000
    private const val BLOCK = 512

    @SuppressLint("MissingPermission")
    suspend fun record(maxSeconds: Int = 15, startTimeoutMs: Long = 6000, silenceMs: Int = 900): ByteArray? =
        withContext(Dispatchers.IO) {
            val minBuf = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            val rec = AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, max(minBuf, RATE)
            )
            if (rec.state != AudioRecord.STATE_INITIALIZED) {
                rec.release()
                return@withContext null
            }
            val block = ShortArray(BLOCK)
            val pre = ArrayDeque<ShortArray>()
            val out = ByteArrayOutputStream()
            val blockMs = BLOCK * 1000.0 / RATE
            var noise = -1.0
            var started = false
            var silent = 0.0
            var samples = 0
            val t0 = System.currentTimeMillis()
            rec.startRecording()
            try {
                while (isActive) {
                    val n = rec.read(block, 0, BLOCK)
                    if (n <= 0) continue
                    var sum = 0.0
                    for (i in 0 until n) sum += block[i].toDouble() * block[i]
                    val rms = sqrt(sum / n)
                    if (noise < 0) noise = rms
                    val thresh = max(noise * 3.0, 250.0)
                    val copy = block.copyOf(n)
                    if (!started) {
                        if (rms < thresh) noise = 0.9 * noise + 0.1 * rms
                        pre.addLast(copy)
                        if (pre.size > 8) pre.removeFirst()
                        if (rms >= thresh) {
                            started = true
                            pre.forEach { samples += it.size; out.write(pcm(it)) }
                        } else if (System.currentTimeMillis() - t0 > startTimeoutMs) {
                            return@withContext null
                        }
                    } else {
                        samples += n
                        out.write(pcm(copy))
                        silent = if (rms < thresh) silent + blockMs else 0.0
                        if (silent >= silenceMs || samples > RATE * maxSeconds) break
                    }
                }
            } finally {
                runCatching { rec.stop() }
                rec.release()
            }
            if (!started || samples < RATE * 0.35) null else wav(out.toByteArray())
        }

    private fun pcm(s: ShortArray): ByteArray {
        val bb = ByteBuffer.allocate(s.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        bb.asShortBuffer().put(s)
        return bb.array()
    }

    private fun wav(pcm: ByteArray): ByteArray {
        val h = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        h.put("RIFF".toByteArray()).putInt(36 + pcm.size).put("WAVE".toByteArray())
        h.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1)
            .putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16)
        h.put("data".toByteArray()).putInt(pcm.size)
        return h.array() + pcm
    }
}
