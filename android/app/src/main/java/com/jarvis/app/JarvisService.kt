package com.jarvis.app

import ai.picovoice.porcupine.Porcupine
import ai.picovoice.porcupine.PorcupineManager
import android.Manifest
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Keeps the link to the PC open in the background (approvals, reminders, replies) and,
 * if enabled, listens on-device for the wake word "Jarvis" (Picovoice Porcupine).
 */
class JarvisService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val prefs get() = JarvisApp.instance.prefs
    private var porcupine: PorcupineManager? = null
    private var listening = false
    private var micAllowed = true

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        goForeground()
        Hub.acquire()
        Voice.pauseWake = { pauseWake() }
        Voice.resumeWake = { resumeWake() }
        scope.launch { Hub.events.collect { onEvent(it) } }
        scope.launch {
            combine(Hub.conn, Hub.pcPresent, Hub.brainReady) { _, _, _ -> statusText() }
                .collect { Notifications.updateStatus(this@JarvisService, it) }
        }
        startWake()
        scope.launch {  // keep the PC's view of the phone calendar fresh
            while (true) {
                kotlinx.coroutines.delay(30 * 60 * 1000L)
                Hub.syncCalendarNow()
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_RELOAD) {
            stopWake()
            goForeground()
            startWake()
        }
        return START_STICKY
    }

    override fun onDestroy() {
        stopWake()
        Voice.pauseWake = null
        Voice.resumeWake = null
        scope.cancel()
        Hub.release()
        super.onDestroy()
    }

    private fun hasMic() = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
        PackageManager.PERMISSION_GRANTED

    private fun wakeWanted() = prefs.wakeEnabled && prefs.picovoiceKey.isNotBlank() && hasMic() && micAllowed

    private fun goForeground() {
        val n = Notifications.status(this, statusText())
        if (Build.VERSION.SDK_INT >= 34) {
            val base = ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE
            val withMic = base or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            micAllowed = true
            try {
                startForeground(Notifications.STATUS_ID, n, if (wakeWanted()) withMic else base)
            } catch (e: Exception) {
                // Android only lets the mic run in the background if the app was open when this started.
                micAllowed = false
                startForeground(Notifications.STATUS_ID, n, base)
            }
        } else {
            startForeground(Notifications.STATUS_ID, n)
        }
    }

    private fun statusText(): String {
        val name = prefs.pcName
        val wake = if (porcupine != null) " · say \"Jarvis\"" else ""
        return when (Hub.conn.value) {
            Hub.Conn.ONLINE -> when {
                !Hub.brainReady.value -> "Connected to $name · brain starting"
                Hub.pcLocked.value -> "Connected · PC locked$wake"
                Hub.pcPresent.value == false -> "Connected · you're away from the PC$wake"
                else -> "Connected to $name$wake"
            }
            Hub.Conn.CONNECTING -> "Connecting to $name…"
            Hub.Conn.REJECTED -> "Pairing rejected - open the app to pair again"
            Hub.Conn.UNPAIRED -> "Not paired"
            Hub.Conn.OFFLINE -> "PC offline - will keep trying"
        }
    }

    // ── wake word ──
    private fun startWake() {
        if (!wakeWanted() || porcupine != null) return
        try {
            porcupine = PorcupineManager.Builder()
                .setAccessKey(prefs.picovoiceKey)
                .setKeyword(Porcupine.BuiltInKeyword.JARVIS)
                .setSensitivity(prefs.wakeSensitivity)
                .build(applicationContext) { _ -> scope.launch { onWake() } }
            porcupine?.start()
            listening = true
        } catch (e: Exception) {
            porcupine = null
            listening = false
            Voice.lastError.value = "Wake word failed: ${e.message}"
            Notifications.message(this, "Jarvis wake word", "Couldn't start: ${e.message}. Check your Picovoice AccessKey in Settings.")
        }
        Notifications.updateStatus(this, statusText())
    }

    private fun stopWake() {
        runCatching { porcupine?.stop() }
        runCatching { porcupine?.delete() }
        porcupine = null
        listening = false
    }

    private fun pauseWake() {
        if (listening) {
            runCatching { porcupine?.stop() }
            listening = false
        }
    }

    private fun resumeWake() {
        if (!listening && porcupine != null && wakeWanted()) {
            runCatching { porcupine?.start() }
            listening = true
        }
    }

    private fun onWake() {
        if (Voice.state.value == Voice.State.IDLE) Voice.toggle()
    }

    // ── messages from the PC ──
    private fun onEvent(m: JSONObject) {
        val app = JarvisApp.instance
        when (m.optString("type")) {
            "notify" -> if (m.optBoolean("phone", true)) Notifications.message(this, m.optString("title", "Jarvis"), m.optString("text"))
            "confirm" -> Notifications.confirm(this, m.optString("id"), m.optString("question"), m.optLong("timeout", 30))
            "confirm_resolved" -> Notifications.cancelConfirm(this, m.optString("id"))
            "reply" -> if (!app.foreground) Notifications.message(this, "Jarvis", m.optString("text"))
        }
    }

    companion object {
        const val ACTION_RELOAD = "com.jarvis.app.RELOAD"

        fun start(ctx: Context, reload: Boolean = false) {
            val i = Intent(ctx, JarvisService::class.java)
            if (reload) i.action = ACTION_RELOAD
            runCatching { ContextCompat.startForegroundService(ctx, i) }
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, JarvisService::class.java))
        }
    }
}
