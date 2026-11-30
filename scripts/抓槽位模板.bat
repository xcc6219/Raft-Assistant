@echo off
rem 抓快捷栏槽位模板（物品识别用，无需 Python）
rem 用法：把目标物品放进快捷栏某个槽位 → 输入该槽位号 → 模板存到 items\ 目录
setlocal
set /p SLOT=输入物品所在的槽位号(1-8):
start "" "%~dp0..\RAFT助手.exe" --tool slot %SLOT% "%~dp0..\items\slot%SLOT%.bmp"
echo 已启动抓取，结果看根目录 运行日志.log（按 F1 退出）。
