@echo off
cd /d "%~dp0"
rem Abre la app mostrando la consola, para ver errores
.venv\Scripts\python.exe -m karaoke_app
pause
