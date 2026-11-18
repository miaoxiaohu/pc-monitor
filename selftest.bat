@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PY=D:\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=python.exe"
set "PYW=D:\Programs\Python\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=python.exe"

rem 摄像头与人脸检测自检
"%PY%" "%~dp0pc_monitor.py" --selftest
pause
