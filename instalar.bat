@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo === Instalando Karaoke IA ===

where py >nul 2>nul
if errorlevel 1 (
  echo No encuentro Python. Instala Python 3.12 de 64 bits desde https://www.python.org/downloads/
  echo y marca la casilla "Add python.exe to PATH". Luego vuelve a ejecutar este archivo.
  pause
  exit /b 1
)

if not exist .venv (
  echo Creando entorno de Python...
  py -3.12 -m venv .venv 2>nul || py -3.11 -m venv .venv
  if errorlevel 1 (
    echo Necesito Python 3.11 o 3.12. Instalalo desde https://www.python.org/downloads/
    pause
    exit /b 1
  )
)

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip

echo Instalando PyTorch con soporte para tu GPU NVIDIA (unos 3 GB, tarda un rato)...
python -m pip install torch --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 goto :error

echo Instalando el resto de dependencias...
python -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
python -c "import torch; print(\"GPU detectada:\", torch.cuda.get_device_name(0) if torch.cuda.is_available() else \"NINGUNA (se usara la CPU)\")"
echo.
echo Instalacion terminada. Abre la app con ejecutar.bat
pause
exit /b 0

:error
echo.
echo Algo fallo durante la instalacion. Copia el texto de arriba y pasamelo.
pause
exit /b 1
