@echo off
title Chunxiao-flash Setup
echo ============================================
echo  Chunxiao-flash First-time Setup
echo  Internet required for this step only
echo ============================================
echo.

cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python 3.10+ and check "Add to PATH".
    pause
    exit /b 1
)

echo [1/4] Creating virtual environment...
python -m venv runtime
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment.
    pause
    exit /b 1
)

echo [2/4] Installing Python dependencies...
call runtime\Scripts\pip.exe install -r requirements.txt
if errorlevel 1 (
    echo [WARN] Some dependencies failed. Core rule engine still works.
)

echo [3/4] Checking Ollama...
set OLLAMA_MODELS=D:\Chunxiao-flash\models
set OLLAMA_IGPU_ENABLE=0
set OLLAMA_NUM_GPU=0
set OLLAMA_CONTEXT_LENGTH=4096
set OLLAMA_FLASH_ATTENTION=0
set OLLAMA_NUM_PARALLEL=1
where ollama >nul 2>nul
if errorlevel 1 (
    if exist D:\Ollama\ollama.exe (
        echo [INFO] Ollama found at D:\Ollama
        D:\Ollama\ollama.exe pull qwen2.5:3b
        D:\Ollama\ollama.exe pull qwen2.5:0.5b
    ) else (
        echo [INFO] Ollama not found. Rule engine works without it.
        echo        Run scripts\install-ollama.bat to install, or install from https://ollama.com
    )
) else (
    echo [INFO] Ollama found. Pulling local models...
    ollama pull qwen2.5:3b
    ollama pull qwen2.5:0.5b
)

echo.
echo ============================================
echo  Setup complete.
echo  Start desktop UI : start.bat
echo  Start daemon     : start-daemon.bat
echo ============================================
pause
