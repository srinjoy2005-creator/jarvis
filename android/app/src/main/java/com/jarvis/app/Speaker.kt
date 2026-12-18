package com.jarvis.app

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import kotlinx.coroutines.suspendCancellableCoroutine
import java.io.File
import java.util.Locale
import java.util.UUID
import kotlin.coroutines.resume

/** Speaks replies with the PC's voice (Kokoro via the hub), or the phone's own voice as a fallback. */
class Speaker(private val ctx: Context) {
    @Volatile private var ready = false
    private lateinit var tts: TextToSpeech

    init {
        tts = TextToSpeech(ctx.applicationContext) { status ->
            if (status == TextToSpeech.SUCCESS) {
                tts.language = Locale.UK
                ready = true
            }
        }
    }
    private var player: MediaPlayer? = null

    suspend fun say(text: String, usePcVoice: Boolean) {
        val clean = clean(text)
        if (clean.isBlank()) return
        if (usePcVoice) {
            val wav = Hub.tts(clean.take(1500))
            if (wav != null && playWav(wav)) return
        }
        sayLocal(clean)
    }

    fun stop() {
        runCatching { player?.stop() }
        runCatching { player?.release() }
        player = null
        if (ready) tts.stop()
    }

    private suspend fun playWav(bytes: ByteArray): Boolean = suspendCancellableCoroutine { cont ->
        val f = File(ctx.cacheDir, "reply.wav")
        if (runCatching { f.writeBytes(bytes) }.isFailure) {
            cont.resume(false)
            return@suspendCancellableCoroutine
        }
        val mp = MediaPlayer()
        player = mp
        fun done(ok: Boolean) {
            runCatching { mp.release() }
            if (player === mp) player = null
            if (cont.isActive) cont.resume(ok)
        }
        try {
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
            )
            mp.setDataSource(f.path)
            mp.setOnCompletionListener { done(true) }
            mp.setOnErrorListener { _, _, _ -> done(false); true }
            mp.prepare()
            mp.start()
        } catch (e: Exception) {
            done(false)
        }
        cont.invokeOnCancellation { runCatching { mp.stop(); mp.release() } }
    }

    private suspend fun sayLocal(text: String) = suspendCancellableCoroutine<Unit> { cont ->
        if (!ready) { cont.resume(Unit); return@suspendCancellableCoroutine }
        val id = UUID.randomUUID().toString()
        tts.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {}
            override fun onDone(utteranceId: String?) { if (cont.isActive) cont.resume(Unit) }
            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String?) { if (cont.isActive) cont.resume(Unit) }
        })
        tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, id)
        cont.invokeOnCancellation { tts.stop() }
    }

    companion object {
        fun clean(t: String): String = t
            .replace(Regex("```.*?```", RegexOption.DOT_MATCHES_ALL), " ")
            .replace(Regex("\\[([^\\]]+)\\]\\([^)]+\\)"), "$1")
            .replace(Regex("https?://\\S+"), "the link")
            .replace(Regex("[*_#`>|~]"), "")
            .replace(Regex("\\s+"), " ")
            .trim()
            .take(1500)
    }
}
