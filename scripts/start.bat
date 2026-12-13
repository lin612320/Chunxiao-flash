@echo off
chcp 65001 >nul
cd /d "%~dp0.."
if exist runtime\Scripts\python.exe (
    start "" runtime\Scripts\pythonw.exe -m app.main
) else (
    python -m app.main
)
