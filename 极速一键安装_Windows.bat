@echo off
chcp 65001 >nul
powershell.exe -NoProfile -File "%~dp0scripts\bootstrap.ps1"
if errorlevel 1 (
  echo 安装未完成，请查看上方错误。
  pause
  exit /b 1
)
pause
