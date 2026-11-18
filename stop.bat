@echo off
chcp 936 >nul
cd /d "%~dp0"
set "PY=D:\Programs\Python\Python314\python.exe"
if not exist "%PY%" set "PY=python.exe"
set "PYW=D:\Programs\Python\Python314\pythonw.exe"
if not exist "%PYW%" set "PYW=python.exe"

rem Í£Ö¹ PC Àë¿ª×Ô¶¯ËøÆÁ
"%PY%" "%~dp0pc_monitor.py" --stop
pause
