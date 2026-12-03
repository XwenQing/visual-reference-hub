@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
py -3.12 "%~dp0scripts\windows_launcher.py" dependencies
if errorlevel 1 pause
