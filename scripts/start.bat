@echo off
cd /d "%~dp0.."
if exist runtime\Scripts\pythonw.exe (
    start "" runtime\Scripts\pythonw.exe -m app.main
) else (
    python -m app.main
)
