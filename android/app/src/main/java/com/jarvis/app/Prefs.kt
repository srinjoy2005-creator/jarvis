package com.jarvis.app

import android.content.Context

/** Pairing + preferences. Stored privately on the phone (backup disabled in the manifest). */
class Prefs(ctx: Context) {
    private val p = ctx.getSharedPreferences("jarvis", Context.MODE_PRIVATE)

    var hosts: List<String>
        get() = (p.getString("hosts", "") ?: "").split(",").map { it.trim() }.filter { it.isNotEmpty() }
        set(v) = p.edit().putString("hosts", v.joinToString(",")).apply()
    var port: Int
        get() = p.getInt("port", 8765)
        set(v) = p.edit().putInt("port", v).apply()
    var token: String
        get() = p.getString("token", "") ?: ""
        set(v) = p.edit().putString("token", v).apply()
    var pcName: String
        get() = p.getString("pcName", "JARVIS") ?: "JARVIS"
        set(v) = p.edit().putString("pcName", v).apply()
    var picovoiceKey: String
        get() = p.getString("picovoiceKey", "") ?: ""
        set(v) = p.edit().putString("picovoiceKey", v.trim()).apply()
    var wakeEnabled: Boolean
        get() = p.getBoolean("wakeEnabled", false)
        set(v) = p.edit().putBoolean("wakeEnabled", v).apply()
    var wakeSensitivity: Float
        get() = p.getFloat("wakeSensitivity", 0.6f)
        set(v) = p.edit().putFloat("wakeSensitivity", v).apply()
    var pcVoice: Boolean
        get() = p.getBoolean("pcVoice", true)
        set(v) = p.edit().putBoolean("pcVoice", v).apply()
    var speakReplies: Boolean
        get() = p.getBoolean("speakReplies", true)
        set(v) = p.edit().putBoolean("speakReplies", v).apply()
    var backgroundLink: Boolean
        get() = p.getBoolean("backgroundLink", true)
        set(v) = p.edit().putBoolean("backgroundLink", v).apply()

    var forwardNotifications: Boolean
        get() = p.getBoolean("forwardNotifications", true)
        set(v) = p.edit().putBoolean("forwardNotifications", v).apply()
    var syncCalendar: Boolean
        get() = p.getBoolean("syncCalendar", true)
        set(v) = p.edit().putBoolean("syncCalendar", v).apply()

    val paired: Boolean get() = hosts.isNotEmpty() && token.isNotEmpty()
}
