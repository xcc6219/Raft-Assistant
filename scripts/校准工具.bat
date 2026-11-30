@echo off
rem 校准工具：显示物品模板定位用的游戏窗口内鼠标坐标
setlocal
chcp 65001 >nul
if exist "%~dp0..\RAFT助手.exe" (
  "%~dp0..\RAFT助手.exe" --tool coords
  pause
  exit /b
)
cd /d "%~dp0..\main\code"
set "PYEXE="
if exist "D:\Anaconda\python.exe" set "PYEXE=D:\Anaconda\python.exe"
if not defined PYEXE if exist "D:\Anaconda\envs\python37\python.exe" set "PYEXE=D:\Anaconda\envs\python37\python.exe"
if not defined PYEXE set "PYEXE=python"
"%PYEXE%" debug_coords.py %*
pause
