@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo O programa ainda nao foi instalado. Rode primeiro o instalar.bat.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m ppsecurity
if errorlevel 1 pause
