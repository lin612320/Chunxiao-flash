@echo off
chcp 65001 >nul
title Chunxiao-flash 首次部署
echo ============================================
echo  Chunxiao-flash 首次部署（此步骤需联网一次）
echo ============================================
echo.

cd /d "%~dp0.."

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未找到 Python，请先安装 Python 3.10+ 并勾选 Add to PATH
    pause
    exit /b 1
)

echo [1/4] 创建虚拟环境...
python -m venv runtime
if errorlevel 1 (
    echo [错误] 创建虚拟环境失败
    pause
    exit /b 1
)

echo [2/4] 安装 Python 依赖...
call runtime\Scripts\pip.exe install -r requirements.txt
if errorlevel 1 (
    echo [警告] 部分依赖安装失败，核心规则引擎仍可使用
)

echo [3/4] 检查 Ollama...
where ollama >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 Ollama。规则引擎可独立工作。
    echo        如需模型增强，请从 https://ollama.com 下载安装 Windows 版。
) else (
    echo [提示] 检测到 Ollama，正在拉取本地小模型（约 3GB）...
    ollama pull qwen2.5:3b
    ollama pull qwen2.5:0.5b
    echo [提示] 模型拉取完成。请在 config.json 中把 model.primary 设为 qwen2.5:3b
)

echo [4/4] 注册开机自启计划任务...
echo [提示] 如需无人值守，请右键本脚本"以管理员身份运行"后选择注册。

echo.
echo ============================================
echo  部署完成。
echo  启动桌面端: start.bat
echo  启动守护:   start-daemon.bat
echo ============================================
pause
