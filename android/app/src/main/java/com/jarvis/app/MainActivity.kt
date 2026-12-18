package com.jarvis.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.HourglassTop
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Today
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.delay
import kotlin.math.cos
import kotlin.math.sin

private val Bg = Color(0xFF05080D)
private val Panel = Color(0xFF0D1620)
private val Cyan = Color(0xFF38D6FF)
private val Amber = Color(0xFFFFB547)
private val Green = Color(0xFF5DFFB0)
private val Red = Color(0xFFFF5D6C)
private val Muted = Color(0xFF8FB8CC)
private val Ink = Color(0xFFD8F1FF)

class MainActivity : ComponentActivity() {
    private val autoTalk = mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        handle(intent)
        setContent {
            MaterialTheme(
                colorScheme = darkColorScheme(
                    primary = Cyan, onPrimary = Color.Black, background = Bg, surface = Panel,
                    onSurface = Ink, onBackground = Ink, secondary = Amber, error = Red
                )
            ) { Root(autoTalk) }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    /** Opened as the phone's assist app (long-press home/power): start listening right away. */
    private fun handle(i: Intent?) {
        if (i?.action == Intent.ACTION_ASSIST) autoTalk.value = true
    }

    override fun onStart() {
        super.onStart()
        val app = JarvisApp.instance
        app.foreground = true
        Hub.acquire()
        if (app.prefs.paired && (app.prefs.backgroundLink || app.prefs.wakeEnabled)) JarvisService.start(this)
    }

    override fun onStop() {
        JarvisApp.instance.foreground = false
        Hub.release()
        super.onStop()
    }
}

@Composable
private fun Root(autoTalk: MutableState<Boolean>) {
    val ctx = LocalContext.current
    val conn by Hub.conn.collectAsState()
    val perms = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        val p = JarvisApp.instance.prefs
        if (p.paired && p.wakeEnabled) JarvisService.start(ctx, reload = true)
    }
    LaunchedEffect(Unit) {
        val wanted = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) wanted += Manifest.permission.POST_NOTIFICATIONS
        val missing = wanted.filter {
            ContextCompat.checkSelfPermission(ctx, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing.isNotEmpty()) perms.launch(missing.toTypedArray())
    }
    LaunchedEffect(conn) {
        val p = JarvisApp.instance.prefs
        if (conn != Hub.Conn.UNPAIRED && p.paired && (p.backgroundLink || p.wakeEnabled)) JarvisService.start(ctx)
    }
    if (conn == Hub.Conn.UNPAIRED) PairScreen() else MainTabs(autoTalk)
}

@Composable
private fun MainTabs(autoTalk: MutableState<Boolean>) {
    var tab by remember { mutableIntStateOf(0) }
    var showSettings by remember { mutableStateOf(false) }
    LaunchedEffect(autoTalk.value) { if (autoTalk.value) tab = 0 }
    Column(Modifier.fillMaxSize().background(Bg)) {
        Box(Modifier.weight(1f)) {
            when (tab) {
                0 -> ChatScreen(autoTalk)
                1 -> TodayScreen()
                else -> YouScreen { showSettings = true }
            }
        }
        NavigationBar(containerColor = Panel) {
            listOf(Triple("Jarvis", Icons.Filled.Mic, 0), Triple("Today", Icons.Filled.Today, 1),
                   Triple("You", Icons.Filled.Person, 2)).forEach { (label, ic, i) ->
                NavigationBarItem(selected = tab == i, onClick = { tab = i },
                    icon = { Icon(ic, contentDescription = label) }, label = { Text(label) },
                    colors = NavigationBarItemDefaults.colors(selectedIconColor = Cyan, selectedTextColor = Cyan,
                        indicatorColor = Cyan.copy(alpha = 0.15f), unselectedIconColor = Muted, unselectedTextColor = Muted))
            }
        }
    }
    if (showSettings) SettingsDialog { showSettings = false }
}

// ───────────────────────────── pairing ─────────────────────────────

@Composable
private fun PairScreen() {
    val ctx = LocalContext.current
    var manual by remember { mutableStateOf(false) }
    var host by remember { mutableStateOf("") }
    var port by remember { mutableStateOf("8765") }
    var token by remember { mutableStateOf("") }
    val scan = rememberLauncherForActivityResult(ScanContract()) { r ->
        val c = r.contents
        if (c != null && !Hub.pair(c)) {
            Toast.makeText(ctx, "That isn't a Jarvis pairing code.", Toast.LENGTH_LONG).show()
        }
    }
    Column(
        Modifier.fillMaxSize().background(Bg).systemBarsPadding().imePadding()
            .verticalScroll(rememberScrollState()).padding(28.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center
    ) {
        Spacer(Modifier.height(24.dp))
        Reactor("idle", 140.dp)
        Spacer(Modifier.height(24.dp))
        Text("J.A.R.V.I.S.", color = Cyan, fontSize = 28.sp, letterSpacing = 6.sp, fontWeight = FontWeight.Light)
        Spacer(Modifier.height(8.dp))
        Text("Pair with your PC", color = Ink, fontSize = 18.sp)
        Spacer(Modifier.height(12.dp))
        Text(
            "On your PC, start Jarvis, click the ✕ on the Jarvis panel and choose \"Pair a phone\". " +
                "Keep your phone on the same Wi-Fi as the PC (or use Tailscale when you're out).",
            color = Muted, textAlign = TextAlign.Center, fontSize = 14.sp
        )
        Spacer(Modifier.height(24.dp))
        Button(onClick = {
            scan.launch(
                ScanOptions().setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    .setPrompt("Scan the code on your PC screen")
                    .setBeepEnabled(false)
                    .setOrientationLocked(false)
            )
        }) {
            Icon(Icons.Filled.QrCodeScanner, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("Scan pairing code")
        }
        TextButton(onClick = { manual = !manual }) { Text("Enter details manually", color = Muted) }
        if (manual) {
            OutlinedTextField(host, { host = it }, label = { Text("PC address, e.g. 192.168.1.20") }, singleLine = true,
                modifier = Modifier.fillMaxWidth())
            OutlinedTextField(port, { port = it }, label = { Text("Port") }, singleLine = true,
                modifier = Modifier.fillMaxWidth())
            OutlinedTextField(token, { token = it }, label = { Text("Pairing token (from the pairing page)") },
                singleLine = true, modifier = Modifier.fillMaxWidth())
            Spacer(Modifier.height(12.dp))
            Button(onClick = {
                val hosts = host.split(",", " ").map { it.trim() }.filter { it.isNotEmpty() }
                if (!Hub.pairManual(hosts, port.toIntOrNull() ?: 8765, token)) {
                    Toast.makeText(ctx, "Fill in the address and token.", Toast.LENGTH_SHORT).show()
                }
            }) { Text("Connect") }
        }
    }
}

// ───────────────────────────── chat ─────────────────────────────

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ChatScreen(autoTalk: MutableState<Boolean>) {
    val ctx = LocalContext.current
    val conn by Hub.conn.collectAsState()
    val ready by Hub.brainReady.collectAsState()
    val present by Hub.pcPresent.collectAsState()
    val locked by Hub.pcLocked.collectAsState()
    val messages by Hub.messages.collectAsState()
    val activity by Hub.activity.collectAsState()
    val busy by Hub.busy.collectAsState()
    val confirm by Hub.confirm.collectAsState()
    val vstate by Voice.state.collectAsState()
    val verr by Voice.lastError.collectAsState()
    var input by remember { mutableStateOf("") }
    var showSettings by remember { mutableStateOf(false) }
    val list = rememberLazyListState()

    LaunchedEffect(messages.size) { if (messages.isNotEmpty()) list.animateScrollToItem(messages.size - 1) }
    LaunchedEffect(verr) {
        verr?.let {
            Toast.makeText(ctx, it, Toast.LENGTH_SHORT).show()
            Voice.lastError.value = null
        }
    }
    LaunchedEffect(autoTalk.value, conn) {
        if (autoTalk.value && conn == Hub.Conn.ONLINE) {
            autoTalk.value = false
            Voice.toggle()
        }
    }
    val reactorState = when {
        vstate == Voice.State.LISTENING -> "listening"
        vstate == Voice.State.SPEAKING -> "speaking"
        confirm != null -> "confirm"
        busy || vstate == Voice.State.SENDING -> "thinking"
        conn != Hub.Conn.ONLINE -> "offline"
        else -> "idle"
    }

    Scaffold(
        containerColor = Bg,
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("J.A.R.V.I.S.", color = Cyan, letterSpacing = 4.sp, fontWeight = FontWeight.SemiBold)
                        Text(statusLine(conn, ready, present, locked), color = Muted, fontSize = 12.sp)
                    }
                },
                actions = {
                    if (conn == Hub.Conn.OFFLINE) {
                        IconButton(onClick = { Hub.retryNow() }) {
                            Icon(Icons.Filled.Refresh, contentDescription = "Reconnect", tint = Muted)
                        }
                    }
                    IconButton(onClick = { showSettings = true }) {
                        Icon(Icons.Filled.Settings, contentDescription = "Settings", tint = Muted)
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = Bg)
            )
        },
        bottomBar = {
            Column(Modifier.background(Bg).imePadding().padding(12.dp)) {
                val doing = when {
                    vstate == Voice.State.LISTENING -> "Listening…"
                    vstate == Voice.State.SENDING -> "Working on it…"
                    activity.isNotBlank() -> activity
                    busy -> "Thinking…"
                    else -> ""
                }
                if (doing.isNotEmpty()) {
                    Text(doing, color = Amber, fontSize = 13.sp, modifier = Modifier.padding(start = 8.dp, bottom = 6.dp))
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(
                        value = input, onValueChange = { input = it },
                        modifier = Modifier.weight(1f),
                        placeholder = { Text("Ask Jarvis…", color = Muted) },
                        maxLines = 4, shape = RoundedCornerShape(24.dp)
                    )
                    Spacer(Modifier.width(8.dp))
                    if (input.isNotBlank()) {
                        IconButton(onClick = {
                            if (Hub.ask(input.trim())) input = ""
                            else Toast.makeText(ctx, "Not connected to your PC", Toast.LENGTH_SHORT).show()
                        }) { Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send", tint = Cyan) }
                    } else {
                        MicButton(vstate) { Voice.toggle() }
                    }
                }
            }
        }
    ) { pad ->
        if (messages.isEmpty()) {
            Box(Modifier.padding(pad).fillMaxSize(), contentAlignment = Alignment.Center) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Reactor(reactorState, 150.dp)
                    Spacer(Modifier.height(20.dp))
                    Text(
                        if (JarvisApp.instance.prefs.wakeEnabled) "Say \"Jarvis\" or tap the mic" else "Tap the mic and speak",
                        color = Muted
                    )
                }
            }
        } else {
            Box(Modifier.padding(pad).fillMaxSize()) {
                LazyColumn(
                    state = list, modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)
                ) { items(messages) { Bubble(it) } }
                Box(Modifier.align(Alignment.TopEnd).padding(8.dp)) { Reactor(reactorState, 36.dp) }
            }
        }
    }
    confirm?.let { ConfirmDialog(it) }
    if (showSettings) SettingsDialog { showSettings = false }
}

private fun statusLine(conn: Hub.Conn, ready: Boolean, present: Boolean?, locked: Boolean): String = when (conn) {
    Hub.Conn.UNPAIRED -> "Not paired"
    Hub.Conn.CONNECTING -> "Connecting to your PC…"
    Hub.Conn.OFFLINE -> "PC offline · tap ↻ to retry"
    Hub.Conn.REJECTED -> "Pairing rejected · pair again in Settings"
    Hub.Conn.ONLINE -> when {
        !ready -> "Connected · brain starting up"
        locked -> "Online · PC locked"
        present == true -> "Online · you're at your PC"
        present == false -> "Online · you're away from your PC"
        else -> "Online"
    }
}

@Composable
private fun Bubble(m: Hub.Msg) {
    val mine = m.role == "user"
    Row(Modifier.fillMaxWidth(), horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start) {
        Column(
            Modifier.widthIn(max = 310.dp)
                .background(if (mine) Color(0xFF123247) else Panel, RoundedCornerShape(16.dp))
                .padding(horizontal = 12.dp, vertical = 9.dp)
        ) {
            Text(m.text, color = Ink, fontSize = 15.sp)
            if (mine && m.source == "pc") Text("spoken at the PC", color = Muted, fontSize = 11.sp)
        }
    }
}

@Composable
private fun MicButton(state: Voice.State, onClick: () -> Unit) {
    val color = when (state) {
        Voice.State.IDLE -> Cyan
        Voice.State.LISTENING -> Green
        Voice.State.SENDING -> Amber
        Voice.State.SPEAKING -> Green
    }
    val pulse by rememberInfiniteTransition(label = "pulse").animateFloat(
        1f, 1.15f, infiniteRepeatable(tween(600), RepeatMode.Reverse), label = "scale"
    )
    Box(
        Modifier.size(56.dp).scale(if (state == Voice.State.LISTENING) pulse else 1f)
            .clip(CircleShape).background(color.copy(alpha = 0.16f))
            .border(2.dp, color, CircleShape).clickable(onClick = onClick),
        contentAlignment = Alignment.Center
    ) {
        val icon = when (state) {
            Voice.State.IDLE -> Icons.Filled.Mic
            Voice.State.LISTENING -> Icons.Filled.GraphicEq
            Voice.State.SENDING -> Icons.Filled.HourglassTop
            Voice.State.SPEAKING -> Icons.Filled.Stop
        }
        Icon(icon, contentDescription = "Talk to Jarvis", tint = color)
    }
}

@Composable
private fun Reactor(state: String, diameter: Dp) {
    val col = when (state) {
        "listening" -> Cyan
        "thinking" -> Amber
        "speaking" -> Green
        "confirm" -> Red
        "offline" -> Color(0xFF5A6470)
        else -> Color(0xFF1C9CC4)
    }
    val angle by rememberInfiniteTransition(label = "reactor").animateFloat(
        0f, 360f, infiniteRepeatable(tween(if (state == "thinking") 1500 else 6000, easing = LinearEasing)),
        label = "angle"
    )
    Canvas(Modifier.size(diameter)) {
        val c = center
        val r = this.size.minDimension / 2f
        drawCircle(col.copy(alpha = 0.35f), radius = r * 0.95f, style = Stroke(width = r * 0.03f))
        drawCircle(col, radius = r * 0.75f, style = Stroke(width = r * 0.07f))
        for (i in 0 until 6) {
            val a = Math.toRadians((angle + i * 60).toDouble())
            drawLine(
                col,
                start = Offset(c.x + r * 0.40f * cos(a).toFloat(), c.y + r * 0.40f * sin(a).toFloat()),
                end = Offset(c.x + r * 0.62f * cos(a).toFloat(), c.y + r * 0.62f * sin(a).toFloat()),
                strokeWidth = r * 0.05f, cap = StrokeCap.Round
            )
        }
        drawCircle(col.copy(alpha = 0.85f), radius = r * 0.28f)
    }
}

// ───────────────────────────── dialogs ─────────────────────────────

@Composable
private fun ConfirmDialog(c: Hub.Confirm) {
    var left by remember(c.id) { mutableStateOf(((c.expiresAt - System.currentTimeMillis()) / 1000).toInt()) }
    LaunchedEffect(c.id) {
        while (left > 0) {
            delay(1000)
            left = ((c.expiresAt - System.currentTimeMillis()) / 1000).toInt().coerceAtLeast(0)
        }
    }
    AlertDialog(
        onDismissRequest = {},
        containerColor = Panel,
        title = { Text("Approval needed", color = Red) },
        text = {
            Column {
                Text("May I ${c.question}?", color = Ink)
                Spacer(Modifier.height(8.dp))
                Text("Answer within ${left}s, or Jarvis won't do it.", color = Muted, fontSize = 12.sp)
            }
        },
        confirmButton = {
            Button(onClick = { Hub.answer(c.id, true) }, colors = ButtonDefaults.buttonColors(containerColor = Green)) {
                Text("Approve", color = Color.Black)
            }
        },
        dismissButton = { OutlinedButton(onClick = { Hub.answer(c.id, false) }) { Text("Deny") } }
    )
}

@Composable
private fun SettingsDialog(onClose: () -> Unit) {
    val ctx = LocalContext.current
    val p = JarvisApp.instance.prefs
    var wake by remember { mutableStateOf(p.wakeEnabled) }
    var key by remember { mutableStateOf(p.picovoiceKey) }
    var sens by remember { mutableFloatStateOf(p.wakeSensitivity) }
    var speak by remember { mutableStateOf(p.speakReplies) }
    var pcVoice by remember { mutableStateOf(p.pcVoice) }
    var bg by remember { mutableStateOf(p.backgroundLink) }
    AlertDialog(
        onDismissRequest = onClose,
        containerColor = Panel,
        title = { Text("Settings", color = Cyan) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Toggle("Hands-free: say \"Jarvis\"", wake) { wake = it }
                if (wake) {
                    OutlinedTextField(key, { key = it }, label = { Text("Picovoice AccessKey") }, singleLine = true)
                    Text("Free at console.picovoice.ai. The wake word runs entirely on your phone.",
                        color = Muted, fontSize = 12.sp)
                    Text("Sensitivity ${"%.1f".format(sens)}", color = Ink, fontSize = 13.sp)
                    Slider(sens, { sens = it }, valueRange = 0.3f..0.9f)
                }
                Toggle("Speak replies", speak) { speak = it }
                Toggle("Use the PC's voice", pcVoice) { pcVoice = it }
                Toggle("Stay connected in the background (approvals, reminders)", bg) { bg = it }
                Spacer(Modifier.height(12.dp))
                Text("Paired with ${p.pcName} at ${p.hosts.joinToString()}:${p.port}", color = Muted, fontSize = 12.sp)
                TextButton(onClick = {
                    JarvisService.stop(ctx)
                    Hub.forget()
                    onClose()
                }) { Text("Forget this PC", color = Red) }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (wake && key.isBlank()) {
                    Toast.makeText(ctx, "Add a Picovoice AccessKey for hands-free mode.", Toast.LENGTH_LONG).show()
                    return@TextButton
                }
                p.wakeEnabled = wake
                p.picovoiceKey = key
                p.wakeSensitivity = sens
                p.speakReplies = speak
                p.pcVoice = pcVoice
                p.backgroundLink = bg
                if (bg || wake) JarvisService.start(ctx, reload = true) else JarvisService.stop(ctx)
                onClose()
            }) { Text("Save") }
        },
        dismissButton = { TextButton(onClick = onClose) { Text("Cancel") } }
    )
}

@Composable
private fun Toggle(label: String, value: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = Ink, modifier = Modifier.weight(1f), fontSize = 14.sp)
        Switch(value, onChange)
    }
}
