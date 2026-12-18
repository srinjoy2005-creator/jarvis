package com.jarvis.app

import android.content.Intent
import android.provider.Settings
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Bluetooth
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.VolumeDown
import androidx.compose.material.icons.filled.VolumeOff
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

private val CBg = Color(0xFF05080D)
private val CPanel = Color(0xFF0D1620)
private val CCyan = Color(0xFF38D6FF)
private val CAmber = Color(0xFFFFB547)
private val CRed = Color(0xFFFF5D6C)
private val CMuted = Color(0xFF8FB8CC)
private val CInk = Color(0xFFD8F1FF)

@Composable
private fun Card(title: String, content: @Composable () -> Unit) {
    Column(
        Modifier.fillMaxWidth().background(CPanel, RoundedCornerShape(16.dp)).padding(14.dp)
    ) {
        Text(title.uppercase(), color = CCyan, fontSize = 11.sp, letterSpacing = 2.sp, fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(8.dp))
        content()
    }
}

private fun JSONArray?.objects(): List<JSONObject> =
    if (this == null) emptyList() else (0 until length()).mapNotNull { optJSONObject(it) }

// ───────────────────────────── Today ─────────────────────────────

@Composable
fun TodayScreen() {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val conn by Hub.conn.collectAsState()
    var data by remember { mutableStateOf<JSONObject?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    suspend fun load() { data = Hub.get("/api/today")?.let { runCatching { JSONObject(it) }.getOrNull() } }
    LaunchedEffect(conn, reload) { if (conn == Hub.Conn.ONLINE) load() }
    fun control(action: String, value: Any?) = scope.launch {
        val r = Hub.send("POST", "/api/controls", JSONObject().put("action", action).put("value", value))
        val msg = r?.let { runCatching { JSONObject(it).optString("message") }.getOrNull() } ?: "PC not reachable"
        Toast.makeText(ctx, msg, Toast.LENGTH_SHORT).show()
    }

    LazyColumn(
        Modifier.fillMaxSize().background(CBg).statusBarsPadding(),
        contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Today", color = CInk, fontSize = 24.sp, fontWeight = FontWeight.Light, modifier = Modifier.weight(1f))
                IconButton(onClick = { reload++ }) { Icon(Icons.Filled.Refresh, "Refresh", tint = CMuted) }
            }
            if (conn != Hub.Conn.ONLINE) Text("Not connected to your PC.", color = CAmber)
        }
        val d = data
        if (d != null) {
            item {
                val w = d.optJSONObject("weather")
                Card("Right now") {
                    if (w != null && !w.has("error")) {
                        Text("${w.optDouble("temp").toInt()}° · ${w.optString("text")}", color = CInk, fontSize = 20.sp)
                        Text(w.optString("place"), color = CMuted, fontSize = 12.sp)
                    }
                    Text(d.optString("presence").let { "At the PC: $it" }, color = CMuted, fontSize = 12.sp)
                }
            }
            item {
                Card("Laptop remote") {
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        IconButton(onClick = { control("volume", 20) }) { Icon(Icons.Filled.VolumeDown, "Volume 20", tint = CCyan) }
                        IconButton(onClick = { control("volume", 60) }) { Icon(Icons.Filled.VolumeUp, "Volume 60", tint = CCyan) }
                        IconButton(onClick = { control("mute", true) }) { Icon(Icons.Filled.VolumeOff, "Mute", tint = CCyan) }
                        IconButton(onClick = { control("media", "play_pause") }) { Text("⏯", color = CCyan, fontSize = 20.sp) }
                        IconButton(onClick = { control("bluetooth", true) }) { Icon(Icons.Filled.Bluetooth, "Bluetooth on", tint = CCyan) }
                        IconButton(onClick = { control("lock", null) }) { Icon(Icons.Filled.Lock, "Lock PC", tint = CRed) }
                    }
                }
            }
            item {
                Card("Agenda") {
                    val evs = d.optJSONArray("agenda").objects()
                    if (evs.isEmpty()) Text("Nothing scheduled.", color = CMuted)
                    evs.forEach { e ->
                        Column(Modifier.padding(vertical = 4.dp)) {
                            Text(e.optString("title"), color = CInk)
                            Text(e.optString("when") + (e.optString("location").takeIf { it.isNotBlank() }?.let { " · $it" } ?: ""),
                                color = CMuted, fontSize = 12.sp)
                        }
                    }
                }
            }
            item {
                Card("Important") {
                    val items = d.optJSONArray("important").objects()
                    if (items.isEmpty()) Text("Nothing urgent.", color = CMuted)
                    items.forEach { i -> Text("• " + i.optString("summary"), color = CInk, modifier = Modifier.padding(vertical = 3.dp)) }
                }
            }
            val sugs = d.optJSONArray("suggestions").objects()
            if (sugs.isNotEmpty()) item { Text("FOR YOU", color = CCyan, fontSize = 11.sp, letterSpacing = 2.sp) }
            items(sugs) { s ->
                var gone by remember { mutableStateOf(false) }
                if (!gone) Card(s.optString("category")) {
                    Text(s.optString("title"), color = CInk, fontWeight = FontWeight.SemiBold)
                    Text(s.optString("body"), color = CInk, fontSize = 14.sp)
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        fun fb(a: String) = scope.launch {
                            Hub.send("POST", "/api/suggestions/${s.optString("id")}", JSONObject().put("action", a))
                            gone = true
                        }
                        if (s.optString("action").isNotBlank()) Button(onClick = { fb("do") }) { Text("Do it") }
                        OutlinedButton(onClick = { fb("like") }) { Text("👍") }
                        OutlinedButton(onClick = { fb("dislike") }) { Text("👎") }
                    }
                }
            }
        }
    }
}

// ───────────────────────────── You ─────────────────────────────

@Composable
fun YouScreen(onOpenSettings: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val conn by Hub.conn.collectAsState()
    val prefs = JarvisApp.instance.prefs
    var facts by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var newFact by remember { mutableStateOf("") }
    var notifAccess by remember { mutableStateOf(PhoneNotifications.hasAccess(ctx)) }
    var calAccess by remember { mutableStateOf(CalendarSync.canRead(ctx)) }
    var forward by remember { mutableStateOf(prefs.forwardNotifications) }
    var syncCal by remember { mutableStateOf(prefs.syncCalendar) }
    var reload by remember { mutableIntStateOf(0) }
    val calPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        calAccess = CalendarSync.canRead(ctx)
        if (calAccess) Hub.syncCalendarNow()
    }
    LaunchedEffect(conn, reload) {
        notifAccess = PhoneNotifications.hasAccess(ctx)
        if (conn == Hub.Conn.ONLINE) {
            facts = Hub.get("/api/profile")?.let { runCatching { JSONObject(it).optJSONArray("facts").objects() }.getOrNull() }
                ?: facts
        }
    }

    LazyColumn(
        Modifier.fillMaxSize().background(CBg).statusBarsPadding(),
        contentPadding = PaddingValues(14.dp), verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        item { Text("You", color = CInk, fontSize = 24.sp, fontWeight = FontWeight.Light) }
        item {
            Card("Connect your phone to Jarvis") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("Notifications & chats", color = CInk)
                        Text(if (notifAccess) "Allowed: WhatsApp, SMS, calls, Gmail go to your PC inbox (codes are never sent)"
                             else "Lets Jarvis spot important messages", color = CMuted, fontSize = 12.sp)
                    }
                    if (notifAccess) Switch(forward, { forward = it; prefs.forwardNotifications = it })
                    else TextButton(onClick = {
                        ctx.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }) { Text("Allow") }
                }
                Spacer(Modifier.height(8.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text("Calendar", color = CInk)
                        Text(if (calAccess) "Your phone calendar syncs to Jarvis" else "Share Google Calendar & others",
                            color = CMuted, fontSize = 12.sp)
                    }
                    if (calAccess) Switch(syncCal, { syncCal = it; prefs.syncCalendar = it; if (it) Hub.syncCalendarNow() })
                    else TextButton(onClick = {
                        calPerm.launch(arrayOf(android.Manifest.permission.READ_CALENDAR,
                            android.Manifest.permission.WRITE_CALENDAR))
                    }) { Text("Allow") }
                }
                TextButton(onClick = { reload++ }) { Text("Refresh status", color = CMuted) }
            }
        }
        item {
            Card("What Jarvis knows about you") {
                if (facts.isEmpty()) Text("Nothing yet. Tell Jarvis about yourself, or add something below.", color = CMuted)
                facts.forEach { f ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(f.optString("text"), color = CInk, modifier = Modifier.weight(1f).padding(vertical = 3.dp))
                        TextButton(onClick = {
                            scope.launch { Hub.send("DELETE", "/api/profile/facts/${f.optString("id")}"); reload++ }
                        }) { Text("✕", color = CMuted) }
                    }
                }
                Spacer(Modifier.height(6.dp))
                OutlinedTextField(newFact, { newFact = it }, modifier = Modifier.fillMaxWidth(),
                    placeholder = { Text("e.g. I like Arijit Singh while studying") })
                Spacer(Modifier.height(6.dp))
                Button(onClick = {
                    val t = newFact.trim()
                    if (t.isNotEmpty()) scope.launch {
                        Hub.send("POST", "/api/profile/facts", JSONObject().put("category", "other").put("text", t))
                        newFact = ""; reload++
                    }
                }) { Text("Save") }
            }
        }
        item {
            Card("Settings") {
                Text("Hands-free wake word, voice, background link, pairing.", color = CMuted, fontSize = 12.sp)
                Spacer(Modifier.width(4.dp))
                Box { TextButton(onClick = onOpenSettings) { Text("Open settings") } }
            }
        }
    }
}
