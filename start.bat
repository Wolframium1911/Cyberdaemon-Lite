@echo off
setlocal
cd /d %~dp0
if not exist .venv\Scripts\cd-lite.exe (
  echo CD Lite is not installed yet. Run install.bat first.
  exit /b 1
)
start "CD Lite" .venv\Scripts\cd-lite.exe serve --open
