@echo off
title Chunxiao-flash Ollama Runtime
echo Starting local model runtime (CPU mode)...

set OLLAMA_MODELS=D:\Chunxiao-flash\models
set OLLAMA_IGPU_ENABLE=0
set OLLAMA_NUM_GPU=0
set OLLAMA_CONTEXT_LENGTH=4096
set OLLAMA_FLASH_ATTENTION=0
set OLLAMA_NUM_PARALLEL=1

if exist D:\Ollama\ollama.exe (
    start "" D:\Ollama\ollama.exe serve
    echo Ollama started. Models stored in D:\Chunxiao-flash\models
) else (
    echo [ERROR] Ollama not found at D:\Ollama
    echo Install Ollama first or edit this script with the correct path.
    pause
)
