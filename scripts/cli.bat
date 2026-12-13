@echo off
cd /d "%~dp0.."
if exist runtime\Scripts\python.exe (
    runtime\Scripts\python.exe -m app.cli %*
) else (
    python -m app.cli %*
)
