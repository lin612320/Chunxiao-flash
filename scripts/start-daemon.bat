@echo off
cd /d "%~dp0.."
if exist runtime\Scripts\pythonw.exe (
    runtime\Scripts\pythonw.exe -m app.cli daemon
) else (
    python -m app.cli daemon
)
