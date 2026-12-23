@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not defined TAB_PYTHON if exist "poc\.venv\Scripts\python.exe" set "TAB_PYTHON=%CD%\poc\.venv\Scripts\python.exe"
if not defined TAB_PYTHON set "TAB_PYTHON=python"
"%TAB_PYTHON%" -u app\server.py --port 8771
