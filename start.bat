@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PY=D:\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=python.exe"
set "PYW=D:\Programs\Python\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw.exe"

rem 启动 PC 离开自动锁屏(无控制台窗口)
start "" "%PYW%" "%~dp0pc_monitor.py"
exit
