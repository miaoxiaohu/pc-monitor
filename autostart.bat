@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PY=D:\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=python.exe"
set "PYW=D:\Programs\Python\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=python.exe"

rem 注册 / 取消 登录后自动运行
if /i "%1"=="off" (
  "%PY%" "%~dp0pc_monitor.py" --uninstall-autostart
) else (
  "%PY%" "%~dp0pc_monitor.py" --install-autostart
)
pause
