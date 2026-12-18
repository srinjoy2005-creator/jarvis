package com.jarvis.app

import android.media.AudioManager
import android.media.ToneGenerator
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

/** One spoken exchange: beep -> record -> PC transcribes and answers -> speak the reply. */
object Voice {
    enum class State { IDLE, LISTENING, SENDING, SPEAKING }

    val state = MutableStateFlow(State.IDLE)
    val lastError = MutableStateFlow<String?>(null)

    /** Set by the service so the wake word engine releases the microphone while we record. */
    var pauseWake: (() -> Unit)? = null
    var resumeWake: (() -> Unit)? = null

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var job: Job? = null

    /** Start talking, or stop if already listening/speaking. */
    fun toggle() {
        val app = JarvisApp.instance
        if (job?.isActive == true) {
            job?.cancel()
            app.speaker.stop()
            return
        }
        job = scope.launch {
            pauseWake?.invoke()
            try {
                if (Hub.conn.value != Hub.Conn.ONLINE) {
                    lastError.value = "Not connected to your PC"
                    return@launch
                }
                beep()
                delay(200)
                state.value = State.LISTENING
                val wav = Recorder.record() ?: return@launch
                state.value = State.SENDING
                val res = Hub.voice(wav)
                if (res == null) {
                    lastError.value = "Couldn't reach your PC"
                    return@launch
                }
                val reply = res.optString("reply")
                if (res.optString("transcript").isBlank()) {
                    lastError.value = "I didn't catch that"
                } else if (reply.isNotBlank() && app.prefs.speakReplies) {
                    state.value = State.SPEAKING
                    app.speaker.say(reply, app.prefs.pcVoice)
                }
            } finally {
                state.value = State.IDLE
                resumeWake?.invoke()
            }
        }
    }

    private fun beep() {
        runCatching {
            val tg = ToneGenerator(AudioManager.STREAM_MUSIC, 70)
            tg.startTone(ToneGenerator.TONE_PROP_ACK, 150)
            scope.launch { delay(400); tg.release() }
        }
    }
}
