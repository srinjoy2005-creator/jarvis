<#
  JARVIS installer / upgrader for Windows 10/11.  Start it by double-clicking  Install-Jarvis.bat
  - Installs (or upgrades) Jarvis into  %USERPROFILE%\JARVIS  and keeps your data from an older copy
    (settings, keys, what Jarvis learned about you, calendar, reminders).
  - Safe to run again at any time: it repairs and updates.
  Options:  -NonInteractive   -LocalSpeech   -Here (install in this folder instead)
#>
param(
    [switch]$NonInteractive,
    [switch]$LocalSpeech,
    [switch]$Here
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Src    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Target = if ($Here) { $Src } else { Join-Path $env:USERPROFILE "JARVIS" }
$Hub    = Join-Path $Target "hub"
$Venv   = Join-Path $Hub ".venv"
$Py     = Join-Path $Venv "Scripts\python.exe"
$Pyw    = Join-Path $Venv "Scripts\pythonw.exe"
New-Item -ItemType Directory -Force -Path $Target | Out-Null
$Log    = Join-Path $Target "install.log"
try { Start-Transcript -Path $Log -Force | Out-Null } catch {}

function Say($m)  { Write-Host "  $m" -ForegroundColor Cyan }
function Ok($m)   { Write-Host "  [ok] $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  [!]  $m" -ForegroundColor Yellow }
function Fail($m) {
    Write-Host ""
    Write-Host "  [x]  $m" -ForegroundColor Red
    Write-Host "       Full log: $Log" -ForegroundColor Red
    try { Stop-Transcript | Out-Null } catch {}
    if (-not $NonInteractive) { Read-Host "  Press Enter to close" | Out-Null }
    exit 1
}
function Ask($q, $default = "") {
    if ($NonInteractive) { return $default }
    $a = Read-Host "  $q"
    if ([string]::IsNullOrWhiteSpace($a)) { return $default }
    return $a.Trim()
}
function Yes($q, $default = "y") { return ((Ask $q $default) -match '^[Yy]') }
function AskSecret($q) {
    if ($NonInteractive) { return "" }
    $s = Read-Host "  $q" -AsSecureString
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b).Trim() }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [Environment]::GetEnvironmentVariable("Path", "User") + ";" +
                (Join-Path $env:USERPROFILE ".local\bin") + ";" + (Join-Path $env:APPDATA "npm")
}
function Find-Exe($name, [string[]]$extra) {
    Refresh-Path
    $c = Get-Command $name -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in $extra) { if ($p -and (Test-Path $p)) { return $p } }
    return $null
}
function Run($exe, [string[]]$argv, $what) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { Fail "$what failed (exit code $LASTEXITCODE)." }
}
function Set-Jarvis([string[]]$pairs) {
    $a = @("-m", "jarvis_hub", "configure")
    foreach ($p in $pairs) { $a += @("--set", $p) }
    Push-Location $Hub
    try { & $Py @a | Out-Null } finally { Pop-Location }
}
function Save-Secret($name, $value) {
    Push-Location $Hub
    try { $value | & $Py -m jarvis_hub set-secret $name | Out-Null } finally { Pop-Location }
}
function Has-Secret($name) {
    if ([Environment]::GetEnvironmentVariable($name, "User")) { return $true }
    $f = Join-Path $Hub "runtime\secrets.json"
    if (-not (Test-Path $f)) { return $false }
    try { $j = Get-Content $f -Raw | ConvertFrom-Json; return [bool]($j.$name) } catch { return $false }
}
function Copy-Tree($from, $to, [string[]]$excludeDirs, [string[]]$excludeFiles) {
    $argv = @($from, $to, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:1", "/W:1")
    if ($excludeDirs)  { $argv += "/XD"; $argv += $excludeDirs }
    if ($excludeFiles) { $argv += "/XF"; $argv += $excludeFiles }
    & robocopy @argv | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "Copying files to $to failed (robocopy code $LASTEXITCODE)." }
    $global:LASTEXITCODE = 0
}

Write-Host ""
Write-Host "     J . A . R . V . I . S .    installer  (v3)" -ForegroundColor Cyan
Write-Host ""

# 0. Checks, stop a running Jarvis ─────────────────────────────────────────────
if ([Environment]::OSVersion.Version.Major -lt 10) { Fail "Windows 10 or 11 is required." }
if (-not [Environment]::Is64BitOperatingSystem) { Fail "64-bit Windows is required." }
try { Get-ChildItem -Path $Src -Recurse -File | Unblock-File -ErrorAction SilentlyContinue } catch {}
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "jarvis_hub" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 800
Ok "Ready (any running Jarvis was stopped)."

# 1. Find an older Jarvis to upgrade ───────────────────────────────────────────
$shell = New-Object -ComObject WScript.Shell
$candidates = @()
foreach ($lnk in @((Join-Path ([Environment]::GetFolderPath("Startup")) "JARVIS.lnk"),
                   (Join-Path ([Environment]::GetFolderPath("Desktop")) "JARVIS.lnk"))) {
    if (Test-Path $lnk) { $wd = $shell.CreateShortcut($lnk).WorkingDirectory; if ($wd) { $candidates += (Split-Path -Parent $wd) } }
}
$candidates += @((Join-Path $env:USERPROFILE "Downloads\JARVIS\JARVIS"), (Join-Path $env:USERPROFILE "Downloads\JARVIS"),
                 "C:\JARVIS", (Join-Path $env:USERPROFILE "Desktop\JARVIS"), $Src)
$Old = $null
foreach ($c in ($candidates | Select-Object -Unique)) {
    if ($c -and (Test-Path (Join-Path $c "hub\runtime\secrets.json")) -and ((Resolve-Path $c).Path -ne (Resolve-Path $Target).Path)) { $Old = (Resolve-Path $c).Path; break }
}
$targetHasData = Test-Path (Join-Path $Hub "runtime\secrets.json")

# 2. Put the program files in place ────────────────────────────────────────────
if ((Resolve-Path $Src).Path -ne (Resolve-Path $Target).Path) {
    Say "Installing Jarvis into $Target ..."
    Copy-Tree $Src $Target @((Join-Path $Src "hub\.venv"), (Join-Path $Src "hub\runtime"), (Join-Path $Src ".git"), (Join-Path $Src "android\build"), (Join-Path $Src "android\app\build")) @("install.log", "jarvis.toml")
    if (-not (Test-Path (Join-Path $Hub "jarvis.toml"))) {
        $oldToml = if ($Old) { Join-Path $Old "hub\jarvis.toml" } else { $null }
        if ($oldToml -and (Test-Path $oldToml)) { Copy-Item $oldToml (Join-Path $Hub "jarvis.toml") }
        else { Copy-Item (Join-Path $Src "hub\jarvis.toml") (Join-Path $Hub "jarvis.toml") }
    }
}
if ($Old -and -not $targetHasData) {
    Say "Bringing over your data from $Old ..."
    Copy-Tree (Join-Path $Old "hub\runtime") (Join-Path $Hub "runtime") @() @("hub.log", "hub.log.1", "hub.log.2", "stderr.log", ".opened_once")
    $apk = Join-Path $Old "hub\downloads\jarvis.apk"
    if ((Test-Path $apk) -and -not (Test-Path (Join-Path $Hub "downloads\jarvis.apk"))) { Copy-Item $apk (Join-Path $Hub "downloads\jarvis.apk") }
    Ok "Your settings, keys, profile, calendar and reminders were kept."
}
Ok "Program files in place."

# 3. Python 3.12 environment + packages (uv brings its own Python) ─────────────
$uv = Find-Exe "uv" @((Join-Path $env:USERPROFILE ".local\bin\uv.exe"))
if (-not $uv) {
    Say "Installing uv (the fast Python manager from Astral)..."
    try { & powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" }
    catch { Fail "Couldn't download uv. Check your internet connection and try again." }
    $uv = Find-Exe "uv" @((Join-Path $env:USERPROFILE ".local\bin\uv.exe"))
    if (-not $uv) { Fail "uv didn't install correctly." }
}
if (-not (Test-Path $Py)) {
    Say "Creating the Jarvis environment (downloads Python 3.12 the first time)..."
    Run $uv @("venv", "--python", "3.12", "--seed", $Venv) "Creating the Python environment"
}
Say "Installing Jarvis's packages (a few minutes the first time)..."
Run $uv @("pip", "install", "--python", $Py, "-r", (Join-Path $Hub "requirements.txt")) "Installing packages"
Ok "Packages installed."

# 4. AI brains ─────────────────────────────────────────────────────────────────
Write-Host ""
Say "AI BRAINS. Jarvis uses free Google Gemini as its main brain, Groq for fast speech recognition (and as a"
Say "backup brain), and your Claude Pro / ChatGPT plans for deep research. If one is busy, the next answers."
if (-not (Has-Secret "GEMINI_API_KEY")) {
    Say "Get a free Gemini key: sign in, click 'Create API key', copy it.  (opening aistudio.google.com)"
    if (-not $NonInteractive) { Start-Process "https://aistudio.google.com/apikey" }
    $k = AskSecret "Paste your Gemini API key (hidden; Enter to skip)"
    if ($k) { Save-Secret "GEMINI_API_KEY" $k; Ok "Gemini key saved on this PC." }
}
if (-not (Has-Secret "GROQ_API_KEY")) {
    Say "A free Groq key gives fast, accurate speech recognition.  (opening console.groq.com/keys)"
    if (-not $NonInteractive) { Start-Process "https://console.groq.com/keys" }
    $k = AskSecret "Paste your Groq API key (hidden; Enter to skip)"
    if ($k) { Save-Secret "GROQ_API_KEY" $k; Ok "Groq key saved on this PC." }
} else { Ok "Groq key found (speech recognition + backup brain)." }
if (Has-Secret "GEMINI_API_KEY") { Set-Jarvis @("brain.mode=lite", "brain.provider=gemini", "brain.model=") ; Ok "Main brain: Gemini (automatic model)." }
elseif (Has-Secret "GROQ_API_KEY") { Set-Jarvis @("brain.mode=lite", "brain.provider=groq", "brain.model="); Warn "Main brain: Groq only. Its free tier is small; add a Gemini key later in Command Center > Connect." }
elseif (Has-Secret "ANTHROPIC_API_KEY") { Set-Jarvis @("brain.mode=lite", "brain.provider=anthropic", "brain.model=") }
else { Warn "No AI key yet: add one later in Command Center > Connect > AI brains." }

$cloudSpeech = (Has-Secret "GROQ_API_KEY") -or (Has-Secret "OPENAI_API_KEY")
if ($LocalSpeech -or (-not $cloudSpeech)) {
    Say "Installing offline speech recognition (small Whisper model)..."
    Run $uv @("pip", "install", "--python", $Py, "-r", (Join-Path $Hub "requirements-local-speech.txt")) "Installing local speech recognition"
    Set-Jarvis @("voice.stt=local")
} else { Set-Jarvis @("voice.stt=auto") }

# 5. Claude (your Pro plan) and ChatGPT (Codex) for research ───────────────────
Write-Host ""
$claudeExe = Find-Exe "claude" @((Join-Path $env:USERPROFILE ".local\bin\claude.exe"))
if (-not $claudeExe) {
    Say "CLAUDE. With Claude Code installed, Jarvis can hand big questions and long PC tasks to Claude"
    Say "using your Claude Pro plan (no extra cost). It's Anthropic's official app, about 100 MB."
    if (Yes "Install Claude Code now? [Y/n]") {
        try { & powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://claude.ai/install.ps1 | iex" } catch { Warn "Claude Code didn't install: $_" }
        $claudeExe = Find-Exe "claude" @((Join-Path $env:USERPROFILE ".local\bin\claude.exe"))
        if ($claudeExe) {
            Ok "Claude Code installed."
            Say "Now sign in once: a window opens. Choose your Claude account (subscription), log in in the browser,"
            Say "then type /exit and close that window to continue here."
            if (-not $NonInteractive) { Start-Process powershell -Wait -ArgumentList "-NoExit", "-Command", "& '$claudeExe'" }
        }
    }
} else { Ok "Claude Code found: deep research will use your Claude plan." }
$codexExe = Find-Exe "codex" @((Join-Path $env:APPDATA "npm\codex.cmd"))
if (-not $codexExe) {
    $npm = Find-Exe "npm" @()
    if ($npm) {
        if (Yes "Optional: install Codex so Jarvis can also use your ChatGPT plan for research? [y/N]" "n") {
            & $npm install -g "@openai/codex"
            $codexExe = Find-Exe "codex" @((Join-Path $env:APPDATA "npm\codex.cmd"))
            if ($codexExe) {
                Say "Sign in with ChatGPT in the window that opens, then close it."
                if (-not $NonInteractive) { Start-Process powershell -Wait -ArgumentList "-NoExit", "-Command", "& '$codexExe' login" }
            }
        }
    } else { Say "(Optional) ChatGPT research needs Codex, which needs Node.js. Skipping; Claude covers research." }
} else { Ok "Codex found: ChatGPT is available as a second researcher." }

# 6. Personal touches & voice ──────────────────────────────────────────────────
Write-Host ""
$cur = ""
try { Push-Location $Hub; $cur = (& $Py -c "from jarvis_hub.settings import load_settings; print(load_settings()['persona']['address'])").Trim() } catch {} finally { Pop-Location }
$addr = Ask "How should Jarvis address you? [$(if ($cur) { $cur } else { 'sir' })]" $(if ($cur) { $cur } else { "sir" })
Set-Jarvis @("persona.address=$addr", "voice.follow_up=smart")
$pvSet = $false
try { Push-Location $Hub; $pvSet = [bool]((& $Py -c "from jarvis_hub.settings import load_settings; print(load_settings()['voice']['picovoice_access_key'])").Trim()) } catch {} finally { Pop-Location }
if (-not $pvSet) {
    Say "WAKE WORD. 'Hey Jarvis' works now. For plain 'Jarvis', fewer false wake-ups and less CPU, add a free"
    Say "Picovoice AccessKey (console.picovoice.ai > sign up > copy AccessKey)."
    $pv = Ask "Picovoice AccessKey (Enter to skip)" ""
    if ($pv) { Set-Jarvis @("voice.picovoice_access_key=$pv") }
}
Say "Preparing the wake word..."
Push-Location $Hub
try { & $Py -c "from jarvis_hub.voice import WakeWord; from jarvis_hub.settings import load_settings; w=WakeWord(load_settings()['voice']); print('  wake word ready:', w.phrase)" }
catch { Warn "The wake word model will download on first start." } finally { Pop-Location }

# 7. Phone access (Wi-Fi, and Tailscale for anywhere) ──────────────────────────
Write-Host ""
$rule = Get-NetFirewallRule -DisplayName "Jarvis (phone app)" -ErrorAction SilentlyContinue
$ruleTs = Get-NetFirewallRule -DisplayName "Jarvis (Tailscale)" -ErrorAction SilentlyContinue
if (-not $rule -or -not $ruleTs) {
    if (Yes "Allow your phone to reach Jarvis (home Wi-Fi + Tailscale only)? Windows will ask permission. [Y/n]") {
        $cmd = "New-NetFirewallRule -DisplayName 'Jarvis (phone app)' -Direction Inbound -Protocol TCP -LocalPort 8765 -Profile Private -Action Allow -ErrorAction SilentlyContinue; " +
               "New-NetFirewallRule -DisplayName 'Jarvis (Tailscale)' -Direction Inbound -Protocol TCP -LocalPort 8765 -RemoteAddress 100.64.0.0/10 -Action Allow -ErrorAction SilentlyContinue"
        try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile -Command $cmd"; Ok "Firewall rules added." }
        catch { Warn "Skipped. Re-run the installer later to add them." }
    }
}
if (-not (Find-Exe "tailscale" @("C:\Program Files\Tailscale\tailscale.exe"))) {
    Say "ANYWHERE ACCESS. To reach Jarvis from your phone on mobile data, install Tailscale (free) on this PC and"
    Say "your phone and sign in with the same account. Jarvis then works from anywhere, privately."
    if (Yes "Open the Tailscale download page now? [y/N]" "n") { Start-Process "https://tailscale.com/download/windows" }
} else { Ok "Tailscale found: your phone can reach Jarvis from anywhere." }

# 8. Shortcuts (old ones are replaced) ─────────────────────────────────────────
function New-Shortcut($path, $arguments, $desc) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $Pyw; $s.Arguments = $arguments; $s.WorkingDirectory = $Hub; $s.Description = $desc
    $ico = Join-Path $Hub "jarvis_hub\web\jarvis.ico"
    if (Test-Path $ico) { $s.IconLocation = $ico }
    $s.Save()
}
New-Shortcut (Join-Path ([Environment]::GetFolderPath("Desktop")) "JARVIS.lnk") "-m jarvis_hub --dashboard" "Start JARVIS / open the Command Center"
New-Shortcut (Join-Path ([Environment]::GetFolderPath("Programs")) "JARVIS.lnk") "-m jarvis_hub --dashboard" "Start JARVIS / open the Command Center"
$startup = Join-Path ([Environment]::GetFolderPath("Startup")) "JARVIS.lnk"
if ((Test-Path $startup) -or (Yes "Start Jarvis automatically when you sign in? [Y/n]")) {
    New-Shortcut $startup "-m jarvis_hub --background" "JARVIS (starts quietly with Windows)"
    Ok "Jarvis starts quietly when you sign in (the orb appears; the Command Center opens when you want it)."
}
Ok "Shortcuts updated (Desktop and Start menu)."

# 9. Remove the old copy ───────────────────────────────────────────────────────
if ($Old -and ($Old -ne (Resolve-Path $Src).Path)) {
    if (Yes "Delete the old copy at $Old? Your data is already in $Target. [Y/n]") {
        try { Remove-Item -Recurse -Force $Old; Ok "Old copy removed." } catch { Warn "Couldn't remove it all (close any open files there); you can delete it yourself." }
    }
}

# 10. Health check & start ─────────────────────────────────────────────────────
Write-Host ""
Say "Running a health check..."
Push-Location $Hub
try { & $Py -m jarvis_hub doctor } finally { Pop-Location }
try { Stop-Transcript | Out-Null } catch {}
Write-Host ""
Write-Host "  All set. Starting JARVIS..." -ForegroundColor Green
Start-Process -FilePath $Pyw -ArgumentList "-m jarvis_hub --dashboard" -WorkingDirectory $Hub
Write-Host "  Jarvis now lives in $Target. Use the JARVIS shortcut on your desktop."
if ((Resolve-Path $Src).Path -ne (Resolve-Path $Target).Path) {
    Write-Host "  You can delete the folder you ran this installer from: $Src"
}
if (-not $NonInteractive) { Read-Host "  Press Enter to close this window" | Out-Null }
