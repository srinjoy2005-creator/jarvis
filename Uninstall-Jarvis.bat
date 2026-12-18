@echo off
title Uninstall JARVIS
echo.
echo   This removes JARVIS from this PC: it stops Jarvis, removes its shortcuts, firewall rules and
echo   its Python environment. You'll be asked whether to also delete your data (settings, keys,
echo   what Jarvis learned about you, reports).
echo.
pause
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'jarvis_hub' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
del "%USERPROFILE%\Desktop\JARVIS.lnk" 2>nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\JARVIS.lnk" 2>nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\JARVIS.lnk" 2>nul
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -WindowStyle Hidden -Wait -ArgumentList '-NoProfile -Command Remove-NetFirewallRule -DisplayName ''Jarvis (phone app)'' -ErrorAction SilentlyContinue; Remove-NetFirewallRule -DisplayName ''Jarvis (Tailscale)'' -ErrorAction SilentlyContinue'" >nul 2>&1
rmdir /s /q "%~dp0hub\.venv" 2>nul
echo.
set /p WIPE="  Also delete your Jarvis data (settings, keys, profile, reports)? [y/N] "
if /i "%WIPE%"=="y" (
  rmdir /s /q "%~dp0hub\runtime" 2>nul
  echo   Data deleted.
) else (
  echo   Your data is kept in %~dp0hub\runtime ^(a reinstall picks it up again^).
)
echo.
echo   JARVIS is uninstalled. You can now delete this folder: %~dp0
echo   (Claude Code and Codex, if installed, are separate apps and stay installed.)
pause
