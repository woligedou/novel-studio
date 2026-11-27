@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "STUDIO_PYTHON=%NOVEL_STUDIO_PYTHON%"
if not defined STUDIO_PYTHON if exist "%USERPROFILE%\py312\python.exe" set "STUDIO_PYTHON=%USERPROFILE%\py312\python.exe"
if not defined STUDIO_PYTHON if exist "%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" set "STUDIO_PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if not defined STUDIO_PYTHON set "STUDIO_PYTHON=python"
"%STUDIO_PYTHON%" -c "import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
if errorlevel 1 goto :nopython
"%STUDIO_PYTHON%" "%~dp0launch_studio.py" %*
set "STUDIO_EXIT=%ERRORLEVEL%"
if not "%STUDIO_EXIT%"=="0" pause
exit /b %STUDIO_EXIT%
:nopython
echo Python 3.11+ was not found. Set NOVEL_STUDIO_PYTHON to your python.exe path.
pause
exit /b 2
