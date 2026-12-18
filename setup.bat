@echo off
chcp 65001 >nul
title Voyager 环境安装
cd /d "%~dp0"

echo ============================================
echo   Voyager 首次安装：创建环境并安装依赖
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 没有找到 Python。
    echo 请先安装 Python 3.11 或更高版本，安装时务必勾选 "Add Python to PATH"
    echo 下载地址：https://www.python.org/downloads/
    echo.
    pause
    exit /b 1
)

echo [1/3] 当前 Python 版本：
python --version
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [2/3] 创建虚拟环境 .venv ...
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
) else (
    echo [2/3] 已存在 .venv，跳过创建。
)

echo.
echo [3/3] 安装依赖（需要联网，约 3-8 分钟）...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败，请检查网络后重新运行本脚本。
    pause
    exit /b 1
)

echo.
echo ============================================
echo   安装完成，正在启动 Voyager ...
echo ============================================
timeout /t 2 >nul
call "%~dp0启动.bat"
