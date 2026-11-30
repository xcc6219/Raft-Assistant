@echo off
rem RAFT 助手 - 带控制台启动（可看日志；调试/校准建议用这个）
setlocal
chcp 65001 >nul
if exist "%~dp0..\RAFT助手.exe" (
  "%~dp0..\RAFT助手.exe" %*
  pause
  exit /b
)

cd /d "%~dp0..\main\code"
set "PYEXE="
if exist "D:\Anaconda\python.exe" set "PYEXE=D:\Anaconda\python.exe"
if not defined PYEXE if exist "D:\Anaconda\envs\python37\python.exe" set "PYEXE=D:\Anaconda\envs\python37\python.exe"
if not defined PYEXE set "PYEXE=python"
"%PYEXE%" main.py
pause
