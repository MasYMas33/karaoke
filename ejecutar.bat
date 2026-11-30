@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Primero ejecuta instalar.bat
  pause
  exit /b 1
)
.venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>nul
if errorlevel 1 (
  echo El entorno no usa Python 3.12. Ejecuta instalar.bat otra vez para rehacerlo.
  pause
  exit /b 1
)
start "" .venv\Scripts\pythonw.exe -m karaoke_app
