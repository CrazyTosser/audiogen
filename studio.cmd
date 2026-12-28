@echo off
cd /d "%~dp0"
set "PYTHONPATH="
echo http://127.0.0.1:8765
where uv >nul 2>&1
if errorlevel 1 (
    python -m uv run python -B studio.py
) else (
    uv run python -B studio.py
)
pause
