@echo off
cd /d "%~dp0.."
title Chunxiao-flash API Server
if exist runtime\Scripts\python.exe (
    runtime\Scripts\python.exe -m app.api.server --host 127.0.0.1 --port 8000
) else (
    python -m app.api.server --host 127.0.0.1 --port 8000
)
