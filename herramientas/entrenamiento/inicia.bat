@echo off
REM Prepara los datos y entrena. Usa el Python que trae la app Karaoke IA y el ffmpeg del PC.
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Karaoke IA\runtime\python.exe"
set "KARAOKE_MOTOR=%LOCALAPPDATA%\Karaoke IA\motor-py312"
set "KARAOKE_BASE=%LOCALAPPDATA%\Karaoke IA\modelos\huggingface\facebook--wav2vec2-base-960h"
if not exist "%PY%" (echo ERROR: no encuentro el Python de la app en %PY% & exit /b 1)
"%PY%" preparar_datos.py entrenar manifest_entrenar.jsonl English || (echo ERROR en preparar_datos & exit /b 1)
"%PY%" entrenar.py manifest_entrenar.jsonl modelo_letra_ft > entrenamiento.log 2>&1 || (echo ERROR en entrenar, mira entrenamiento.log & exit /b 1)
echo TERMINADO. Modelo en modelo_letra_ft
