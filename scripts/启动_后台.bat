@echo off
rem RAFT 助手 - 后台启动（无控制台窗口，状态看悬浮窗）
setlocal
set "RAFT_LAUNCH_EXE=%~dp0..\RAFT助手.exe"
if exist "%RAFT_LAUNCH_EXE%" (
  powershell.exe -NoProfile -Command "Start-Process -FilePath $env:RAFT_LAUNCH_EXE -WindowStyle Hidden"
  exit /b
)
cd /d "%~dp0..\main\code"
set "PYEXE="
if exist "D:\Anaconda\envs\python37\pythonw.exe" set "PYEXE=D:\Anaconda\envs\python37\pythonw.exe"
if not defined PYEXE if exist "D:\Anaconda\pythonw.exe" set "PYEXE=D:\Anaconda\pythonw.exe"
if not defined PYEXE set "PYEXE=pythonw"
start "" "%PYEXE%" main.py
