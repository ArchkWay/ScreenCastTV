@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 -c "import soundcard, numpy, tkinterdnd2" 2>nul
if errorlevel 1 py -3 -m pip install -q soundcard numpy tkinterdnd2
py -3 sender.py
if errorlevel 1 python sender.py
if errorlevel 1 pause
