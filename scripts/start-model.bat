@echo off
title Chunxiao-flash Model Runtime
cd /d "%~dp0.."
echo Starting local model runtime (llama.cpp, CPU mode)...

if exist runtime\Scripts\python.exe (
    runtime\Scripts\python.exe -m app.core.llamacpp start --wait 120
) else (
    python -m app.core.llamacpp start --wait 120
)

if errorlevel 1 (
    echo [WARN] Model runtime failed to start.
    echo        Rule engine still works without the model.
    echo        See logs\llama-server.log for details.
)
pause
