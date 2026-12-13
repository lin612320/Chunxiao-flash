@echo off
cd /d "%~dp0.."
title Chunxiao-flash API Server

echo Ensuring local model runtime...
if exist runtime\Scripts\python.exe (
    runtime\Scripts\python.exe -m app.core.llamacpp start --wait 120
) else (
    python -m app.core.llamacpp start --wait 120
)

echo Starting OpenAI-compatible API on http://127.0.0.1:8000/v1 ...
if exist runtime\Scripts\python.exe (
    runtime\Scripts\python.exe -m app.api.server --host 127.0.0.1 --port 8000
) else (
    python -m app.api.server --host 127.0.0.1 --port 8000
)
