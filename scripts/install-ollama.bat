@echo off
title Install Ollama Runtime
echo ============================================
echo  Install Ollama to D:\Ollama
echo  Models will be stored in D:\Chunxiao-flash\models
echo ============================================
echo.

if exist D:\Ollama\ollama.exe (
    echo [INFO] Ollama already installed.
    goto :done
)

if exist "%~dp0..\bin\OllamaSetup.exe" (
    echo [INFO] Running installer...
    "%~dp0..\bin\OllamaSetup.exe" /VERYSILENT /NORESTART /DIR=D:\Ollama
) else (
    echo [INFO] Installer not found. Downloading from GitHub...
    curl -L --http1.1 -o "%~dp0..\bin\OllamaSetup.exe" https://github.com/ollama/ollama/releases/download/v0.40.22/OllamaSetup.exe
    "%~dp0..\bin\OllamaSetup.exe" /VERYSILENT /NORESTART /DIR=D:\Ollama
)

setx OLLAMA_MODELS "D:\Chunxiao-flash\models" >nul
setx OLLAMA_IGPU_ENABLE "0" >nul
setx OLLAMA_NUM_GPU "0" >nul
setx OLLAMA_CONTEXT_LENGTH "4096" >nul
setx OLLAMA_FLASH_ATTENTION "0" >nul
setx OLLAMA_NUM_PARALLEL "1" >nul
echo [INFO] Ollama environment configured (CPU mode, D: drive models).

:done
echo.
echo [INFO] Done. Run scripts\start-ollama.bat to start the runtime.
pause
