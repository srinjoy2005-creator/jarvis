@echo off
rem Start JARVIS with a visible log (for troubleshooting). Extras: start-jarvis.bat doctor | pair | dashboard | reset-token
cd /d "%~dp0hub"
if not exist ".venv\Scripts\python.exe" (
  echo JARVIS isn't installed yet. Double-click Install-Jarvis.bat first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m jarvis_hub %*
if errorlevel 1 pause
