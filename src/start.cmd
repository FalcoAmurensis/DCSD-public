@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
set "DCSD_ENV=.venv"
set "DCSD_REQUIREMENTS=requirements.txt"
if /I "%~1"=="gpu" (
    set "DCSD_ENV=.venv-gpu"
    set "DCSD_REQUIREMENTS=requirements-gpu.txt"
)
set "DCSD_PYTHON=%DCSD_ENV%\Scripts\python.exe"
if exist "%DCSD_PYTHON%" (
    "%DCSD_PYTHON%" -B "%~dp0launch.py" --check-policy
) else (
    py -3.11 -B "%~dp0launch.py" --check-policy
)
if errorlevel 1 exit /b 1
if not exist "%DCSD_PYTHON%" py -3.11 -m venv "%DCSD_ENV%"
if errorlevel 1 exit /b 1
"%DCSD_PYTHON%" -m pip install -r "%~dp0%DCSD_REQUIREMENTS%"
if errorlevel 1 exit /b 1
"%DCSD_PYTHON%" "%~dp0launch.py"
exit /b %errorlevel%
