@echo off
cd /d "%~dp0.."
if /I "%~1"=="gpu" goto gpu
if not exist ".venv\Scripts\python.exe" py -3.11 -m venv .venv
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt" -r "%~dp0requirements-desktop.txt"
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" "%~dp0build_exe.py"
exit /b %errorlevel%
:gpu
if not exist ".venv-gpu\Scripts\python.exe" py -3.11 -m venv .venv-gpu
if errorlevel 1 exit /b 1
".venv-gpu\Scripts\python.exe" -m pip install -r "%~dp0requirements-gpu.txt" -r "%~dp0requirements-desktop.txt"
if errorlevel 1 exit /b 1
".venv-gpu\Scripts\python.exe" "%~dp0build_exe.py" --gpu
