@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo === Instalando Karaoke IA ===

rem La app necesita Python 3.12: PyTorch y Demucs aun no funcionan con versiones mas nuevas.
py -3.12 -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo.
  echo No encuentro Python 3.12 en este ordenador.
  echo Puedes tener otras versiones instaladas, como la 3.15, pero esta app necesita la 3.12.
  echo Descargala aqui: https://www.python.org/downloads/release/python-31210/
  echo Elige "Windows installer (64-bit)". No hace falta desinstalar la otra version.
  echo Cuando termine, vuelve a ejecutar este archivo.
  pause
  exit /b 1
)

rem Si ya habia un entorno creado con otra version de Python, se rehace
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 12) else 1)" >nul 2>nul
  if errorlevel 1 (
    echo El entorno existente usa otra version de Python. Lo vuelvo a crear con la 3.12...
    rmdir /s /q .venv
  )
)

if not exist .venv\Scripts\python.exe (
  echo Creando entorno con Python 3.12...
  py -3.12 -m venv .venv
  if errorlevel 1 goto :error
)

set "PY=.venv\Scripts\python.exe"
%PY% -m pip install --upgrade pip

echo Instalando PyTorch con soporte para tu GPU NVIDIA (unos 3 GB, tarda un rato)...
%PY% -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 goto :error

echo Instalando el resto de dependencias...
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
%PY% -c "import torch; print(\"GPU detectada:\", torch.cuda.get_device_name(0) if torch.cuda.is_available() else \"NINGUNA (se usara la CPU)\")"
echo.
echo Instalacion terminada. Abre la app con ejecutar.bat
pause
exit /b 0

:error
echo.
echo Algo fallo durante la instalacion. Copia el texto de arriba y pasamelo.
pause
exit /b 1
