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

echo [3/4] Checking local model...
if exist models\chunxiao-main.gguf (
    echo [INFO] Model found: models\chunxiao-main.gguf
) else (
    echo [INFO] Model not found. Rule engine works without it, but chat needs a model.
    echo        Download a GGUF model, for example:
    echo          Qwen2.5-3B-Instruct-Q4_K_M.gguf  to  models\chunxiao-main.gguf
    echo        Source: https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF
    echo        Skip this to use the rule engine only.
)

echo [3/4] Checking llama.cpp runtime...
if exist bin\llamacpp\llama-server.exe (
    echo [INFO] llama-server found in bin\llamacpp
) else (
    echo [WARN] bin\llamacpp\llama-server.exe missing.
    echo        Get it from https://github.com/ggml-org/llama.cpp/releases
    echo        (Windows CPU build), then unzip into bin\llamacpp
)

echo [4/4] Done.
echo.
echo ============================================
echo  Next steps
echo  Start model      : scripts\start-model.bat
echo  Desktop UI       : scripts\start.bat
echo  OpenAI-like API  : scripts\start-api.bat
echo  Unattended daemon: scripts\start-daemon.bat
echo ============================================
pause
