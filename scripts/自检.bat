@echo off
rem 自检：检查 Python 环境、配置与屏幕抓取（不发送任何按键/鼠标事件）
setlocal
chcp 65001 >nul
if exist "%~dp0..\RAFT助手.exe" (
  "%~dp0..\RAFT助手.exe" --selftest
  if errorlevel 1 (
    pause
    exit /b 1
  )
  "%~dp0..\RAFT助手.exe" --check-startup
  pause
  exit /b
)

cd /d "%~dp0..\main\code"
set "PYEXE="
if exist "D:\Anaconda\python.exe" set "PYEXE=D:\Anaconda\python.exe"
if not defined PYEXE if exist "D:\Anaconda\envs\python37\python.exe" set "PYEXE=D:\Anaconda\envs\python37\python.exe"
if not defined PYEXE set "PYEXE=python"
"%PYEXE%" main.py --selftest
if not errorlevel 1 "%PYEXE%" main.py --check-startup
pause
