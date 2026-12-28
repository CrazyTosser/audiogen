@echo off
cd /d "%~dp0"
where uv >nul 2>&1
if errorlevel 1 (
    python -m uv run python audiogen.py
) else (
    uv run python audiogen.py
)
pause
