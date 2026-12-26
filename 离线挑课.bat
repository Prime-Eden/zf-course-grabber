@echo off
cd /d "%~dp0"
python -B run.py --offline
if errorlevel 1 pause
