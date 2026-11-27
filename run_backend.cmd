@echo off
rem cmd.exe compatible launcher for novel-studio backend.
rem Usage: run_backend.cmd [--port 8765] [--data-dir PATH]
rem Optional: set NOVEL_STUDIO_PYTHON to a Python 3.11+ executable path.
setlocal EnableExtensions
set "ROOT=%~dp0"
set "PY=%NOVEL_STUDIO_PYTHON%"
if not defined PY if exist "C:\Users\lenovo\py312\python.exe" set "PY=C:\Users\lenovo\py312\python.exe"
if not defined PY set "PY=python"
pushd "%ROOT%"

"%PY%" -c "import sys; print(sys.version)" >nul 2>nul
if errorlevel 1 goto :nopython

"%PY%" run_backend.py %*
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%

:nopython
popd
echo Python not found. Set NOVEL_STUDIO_PYTHON to a Python 3.11+ executable.
exit /b 2