@echo off
rem cmd.exe compatible acceptance entry.
rem Usage: run_tests.cmd
rem Optional: set NOVEL_STUDIO_PYTHON to a Python 3.11+ executable path.
setlocal EnableExtensions
set "ROOT=%~dp0"
set "PY=%NOVEL_STUDIO_PYTHON%"
if not defined PY if exist "C:\Users\lenovo\py312\python.exe" set "PY=C:\Users\lenovo\py312\python.exe"
if not defined PY set "PY=python"
pushd "%ROOT%"

"%PY%" -c "import sys; print(sys.version)" >nul 2>nul
if errorlevel 1 goto :nopython

echo [1/2] novel-studio backend tests
echo.
"%PY%" -m unittest discover -s tests -t . -v
if errorlevel 1 goto :failed

echo.
echo [2/2] vendor memory_vault original tests
echo.
"%PY%" -m unittest discover -s vendor\memory_vault\tests -t vendor -v
if errorlevel 1 goto :failed

popd
echo.
echo ALL TESTS PASSED
exit /b 0

:failed
popd
echo.
echo TESTS FAILED
exit /b 1

:nopython
popd
echo Python not found. Set NOVEL_STUDIO_PYTHON to a Python 3.11+ executable.
exit /b 2