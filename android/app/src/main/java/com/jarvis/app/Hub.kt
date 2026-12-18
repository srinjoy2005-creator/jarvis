package com.jarvis.app

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.TimeUnit

/** The live link to Jarvis Hub on the PC. Shared by the screen and the background service. */
object Hub {
    enum class Conn { UNPAIRED, CONNECTING, ONLINE, OFFLINE, REJECTED }
    data class Msg(val role: String, val text: String, val source: String)
    data class Confirm(val id: String, val question: String, val expiresAt: Long)

    val conn = MutableStateFlow(Conn.UNPAIRED)
    val brainReady = MutableStateFlow(false)
    val pcPresent = MutableStateFlow<Boolean?>(null)
    val pcLocked = MutableStateFlow(false)
    val messages = MutableStateFlow<List<Msg>>(emptyList())
    val activity = MutableStateFlow("")
    val busy = MutableStateFlow(false)
    val confirm = MutableStateFlow<Confirm?>(null)
    val events = MutableSharedFlow<JSONObject>(extraBufferCapacity = 64)

    private lateinit var prefs: Prefs
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val client = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(240, TimeUnit.SECONDS)
        .pingInterval(25, TimeUnit.SECONDS)
        .build()
    private val json = "application/json".toMediaType()

    @Volatile private var socket: WebSocket? = null
    @Volatile private var base: String? = null
    private var hostIndex = 0
    private var failures = 0
    private var users = 0
    private var reconnect: Job? = null

    fun init(ctx: Context) {
        if (!::prefs.isInitialized) prefs = Prefs(ctx.applicationContext)
        if (!prefs.paired) conn.value = Conn.UNPAIRED
    }

    /** Screen and service each "acquire" the link; it closes when nobody needs it. */
    @Synchronized
    fun acquire() { users++; connectIfNeeded() }
    @Synchronized
    fun release() { users = maxOf(0, users - 1); if (users == 0) disconnect() }

    @Synchronized
    fun retryNow() {
        failures = 0
        reconnect?.cancel()
        if (socket == null) connectIfNeeded()
    }

    @Synchronized
    private fun connectIfNeeded() {
        if (!prefs.paired) { conn.value = Conn.UNPAIRED; return }
        if (socket != null || reconnect?.isActive == true) { return }
        openSocket()
    }

    private fun openSocket() {
        val hosts = prefs.hosts
        if (hosts.isEmpty() || prefs.token.isEmpty()) { conn.value = Conn.UNPAIRED; return }
        val host = hosts[hostIndex % hosts.size]
        val b = "http://$host:${prefs.port}"
        if (conn.value != Conn.ONLINE) conn.value = Conn.CONNECTING
        val req = Request.Builder()
            .url("ws://$host:${prefs.port}/ws?client=phone")
            .header("Authorization", "Bearer ${prefs.token}")
            .build()
        socket = client.newWebSocket(req, Listener(b))
    }

    @Synchronized
    private fun disconnect() {
        reconnect?.cancel()
        socket?.close(1000, "bye")
        socket = null
        base = null
        busy.value = false
        conn.value = if (prefs.paired) Conn.OFFLINE else Conn.UNPAIRED
    }

    @Synchronized
    private fun dropped(ws: WebSocket, rejected: Boolean) {
        if (socket !== ws) { return }
        socket = null
        base = null
        busy.value = false
        if (rejected) { conn.value = Conn.REJECTED; return }
        if (users == 0) { conn.value = Conn.OFFLINE; return }
        val n = maxOf(1, prefs.hosts.size)
        hostIndex++
        failures++
        val endOfRound = failures % n == 0
        conn.value = if (failures >= n) Conn.OFFLINE else Conn.CONNECTING
        val wait = if (!endOfRound) 300L else minOf(30_000L, 2_000L * (failures / n))
        reconnect = scope.launch {
            delay(wait)
            synchronized(Hub) { if (users > 0 && socket == null) openSocket() }
        }
    }

    private class Listener(val b: String) : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            base = b
            failures = 0
            conn.value = Conn.ONLINE
            flushPending(webSocket)
            scope.launch { syncCalendarNow() }
        }
        override fun onMessage(webSocket: WebSocket, text: String) {
            runCatching { handle(JSONObject(text)) }
        }
        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(1000, null)
        }
        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            dropped(webSocket, rejected = code == 1008)
        }
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            val code = response?.code ?: 0
            dropped(webSocket, rejected = code == 401 || code == 403)
        }
    }

    private fun toMsg(m: JSONObject) = Msg(m.optString("role"), m.optString("text"), m.optString("source"))

    private fun handle(m: JSONObject) {
        when (m.optString("type")) {
            "status" -> {
                brainReady.value = m.optBoolean("ready")
                if (m.has("present")) pcPresent.value = m.optBoolean("present")
                pcLocked.value = m.optBoolean("locked")
            }
            "presence" -> {
                pcPresent.value = m.optBoolean("present")
                pcLocked.value = m.optBoolean("locked")
            }
            "history" -> {
                val arr = m.optJSONArray("items") ?: JSONArray()
                messages.value = (0 until arr.length()).map { toMsg(arr.getJSONObject(it)) }
            }
            "transcript" -> {
                messages.update { (it + toMsg(m)).takeLast(200) }
                if (m.optString("role") == "assistant") activity.value = ""
            }
            "thinking" -> busy.value = true
            "reply" -> { busy.value = false; events.tryEmit(m) }
            "activity" -> activity.value = m.optString("text")
            "confirm" -> {
                confirm.value = Confirm(
                    m.getString("id"), m.optString("question"),
                    System.currentTimeMillis() + m.optLong("timeout", 30) * 1000
                )
                events.tryEmit(m)
            }
            "confirm_resolved" -> {
                if (confirm.value?.id == m.optString("id")) confirm.value = null
                events.tryEmit(m)
            }
            "notify" -> events.tryEmit(m)
            "calendar_insert" -> scope.launch {
                val e = m.optJSONObject("event") ?: return@launch
                if (prefs.syncCalendar) CalendarSync.insert(JarvisApp.instance, e)
            }
        }
    }

    // ── phone data → PC ──
    private val pending = ArrayDeque<JSONObject>()

    /** Called by the notification listener; queued (up to 50) while the PC is unreachable. */
    fun sendPhoneNotification(item: JSONObject) {
        val msg = JSONObject().put("type", "phone_notification").put("item", item)
        val s = socket
        if (s == null || !s.send(msg.toString())) {
            synchronized(pending) {
                pending.addLast(msg)
                while (pending.size > 50) pending.removeFirst()
            }
        }
    }

    private fun flushPending(ws: WebSocket) {
        synchronized(pending) {
            while (pending.isNotEmpty()) {
                if (!ws.send(pending.first().toString())) break
                pending.removeFirst()
            }
        }
    }

    fun syncCalendarNow() {
        if (!prefs.syncCalendar) return
        val ctx = JarvisApp.instance
        if (!CalendarSync.canRead(ctx)) return
        socket?.send(JSONObject().put("type", "phone_calendar").put("events", CalendarSync.upcoming(ctx)).toString())
    }

    // ── REST helpers for the Today / You screens ──
    suspend fun get(path: String): String? = withContext(Dispatchers.IO) {
        val b = base ?: return@withContext null
        runCatching {
            client.newCall(Request.Builder().url("$b$path").header("Authorization", "Bearer ${prefs.token}").build())
                .execute().use { if (it.isSuccessful) it.body?.string() else null }
        }.getOrNull()
    }

    suspend fun send(method: String, path: String, body: JSONObject = JSONObject()): String? = withContext(Dispatchers.IO) {
        val b = base ?: return@withContext null
        runCatching {
            val rb = body.toString().toRequestBody(json)
            val req = Request.Builder().url("$b$path").header("Authorization", "Bearer ${prefs.token}")
                .method(method, if (method == "DELETE") null else rb).build()
            client.newCall(req).execute().use { if (it.isSuccessful) it.body?.string() else null }
        }.getOrNull()
    }

    // ── sending ──
    fun ask(text: String): Boolean {
        val s = socket ?: return false
        busy.value = true
        val ok = s.send(JSONObject().put("type", "ask").put("id", UUID.randomUUID().toString()).put("text", text).toString())
        if (!ok) busy.value = false
        return ok
    }

    fun answer(id: String, approve: Boolean) {
        socket?.send(JSONObject().put("type", "confirm_reply").put("id", id).put("approve", approve).toString())
        if (confirm.value?.id == id) confirm.value = null
    }

    suspend fun tts(text: String): ByteArray? = withContext(Dispatchers.IO) {
        val b = base ?: return@withContext null
        runCatching {
            val req = Request.Builder().url("$b/api/tts")
                .header("Authorization", "Bearer ${prefs.token}")
                .post(JSONObject().put("text", text).toString().toRequestBody(json)).build()
            client.newCall(req).execute().use { if (it.isSuccessful) it.body?.bytes() else null }
        }.getOrNull()
    }

    /** Send a recording; the PC transcribes it and answers. Returns {"transcript","reply"} or null. */
    suspend fun voice(wav: ByteArray): JSONObject? = withContext(Dispatchers.IO) {
        val b = base ?: return@withContext null
        runCatching {
            val req = Request.Builder().url("$b/api/voice")
                .header("Authorization", "Bearer ${prefs.token}")
                .post(wav.toRequestBody("audio/wav".toMediaType())).build()
            client.newCall(req).execute().use { r ->
                val body = r.body?.string() ?: ""
                if (r.isSuccessful) JSONObject(body) else null
            }
        }.getOrNull()
    }

    // ── pairing ──
    /** Accepts the JSON from the PC's pairing QR code. */
    fun pair(payload: String): Boolean {
        val j = runCatching { JSONObject(payload.trim()) }.getOrNull() ?: return false
        val arr = j.optJSONArray("hosts") ?: return false
        val token = j.optString("token")
        if (arr.length() == 0 || token.isBlank()) return false
        return pairManual((0 until arr.length()).map { arr.getString(it) }, j.optInt("port", 8765), token,
            j.optString("name", "JARVIS"))
    }

    @Synchronized
    fun pairManual(hosts: List<String>, port: Int, token: String, name: String = "JARVIS"): Boolean {
        if (hosts.isEmpty() || token.isBlank()) return false
        disconnect()
        prefs.hosts = hosts
        prefs.port = port
        prefs.token = token.trim()
        prefs.pcName = name
        hostIndex = 0
        failures = 0
        messages.value = emptyList()
        if (users > 0) connectIfNeeded() else conn.value = Conn.OFFLINE
        return true
    }

    @Synchronized
    fun forget() {
        disconnect()
        prefs.token = ""
        prefs.hosts = emptyList()
        messages.value = emptyList()
        conn.value = Conn.UNPAIRED
    }
}
