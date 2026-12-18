@echo off
title JARVIS installer
echo Starting the JARVIS installer...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
if errorlevel 1 pause
