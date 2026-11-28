# Karaoke IA (versión 0.1 – fase 1)

Karaoke para Windows que separa las pistas de tus canciones con IA en tu propia GPU.
El plan completo está en [PLAN.md](PLAN.md).

![Ventana principal](docs/captura_fase1.png)

## Qué hace ya
- Importa MP3 y FLAC (botón **Importar canciones…** o arrastrando archivos o carpetas a la ventana).
- Separa cada canción en **voz, batería, bajo y otros** con Demucs, en segundo plano y con barra de progreso.
- Guarda todo en la **biblioteca** (`biblioteca/` dentro de esta carpeta). Si importas la misma canción dos veces, no la repite.
- Reproductor de prueba con **volumen, silencio y solo por pista** (la voz arranca al 15 %, como voz guía).
- Elegir la **salida de audio**, incluidos los dispositivos **ASIO**.

## Instalación (una sola vez)
1. Instala **Python 3.12 (64 bits)** desde https://www.python.org/downloads/release/python-31210/ ("Windows installer (64-bit)"). Puede convivir con otras versiones como la 3.15: los scripts usan siempre la 3.12 (`py -3.12`), porque PyTorch y Demucs aún no funcionan con versiones más nuevas.
2. Ten el driver de NVIDIA actualizado.
3. Doble clic en **`instalar.bat`**. Descarga PyTorch con CUDA (unos 3 GB) y el resto. Al final dice si detecta tu RTX 4060.

## Uso
- Doble clic en **`ejecutar.bat`**.
- Si algo falla, abre **`ejecutar_con_consola.bat`** para ver el error y pásamelo.
- La primera separación descarga el modelo de Demucs (unos 80 MB; `htdemucs_ft` son unos 320 MB).
- En **Ajustes…** puedes elegir el modelo de máxima calidad (`htdemucs_ft`), unas 4 veces más lento.

## Pruebas
```
.venv\Scripts\python -m pytest tests
```
