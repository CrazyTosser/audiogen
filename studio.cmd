@echo off
cd /d "%~dp0"
set "PYTHONPATH=%CD%\.deps"
echo http://127.0.0.1:8765
python -B studio.py
pause
