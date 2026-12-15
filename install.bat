@echo off
setlocal
cd /d %~dp0
where python >nul 2>nul
if errorlevel 1 goto :no_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto :no_python
set "TARGET=-e ."
if "%~1"=="--voice" set "TARGET=-e .[voice]"
rem --voice-gpu adds the CUDA 12 libraries so Whisper runs on an NVIDIA GPU.
if "%~1"=="--voice-gpu" set "TARGET=-e .[voice-gpu]"
where uv >nul 2>nul
if not errorlevel 1 goto :use_uv
python -m venv .venv
if errorlevel 1 exit /b 1
.venv\Scripts\python.exe -m pip install %TARGET%
if errorlevel 1 exit /b 1
goto :config
:use_uv
echo CD Lite uses its own .venv folder in this directory.
uv venv --allow-existing
if errorlevel 1 exit /b 1
uv pip install --python .venv\Scripts\python.exe %TARGET%
if errorlevel 1 exit /b 1
:config
if not exist config.yaml copy config.example.yaml config.yaml >nul
.venv\Scripts\cd-lite.exe doctor
goto :eof
:no_python
echo Python 3.10 or newer was not found on PATH.
echo Install it from https://www.python.org/downloads/ then run install.bat again.
exit /b 1
