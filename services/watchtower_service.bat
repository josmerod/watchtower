@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"
uv run python "%~dp0..\src\launcher\main.py" --mode production

endlocal
