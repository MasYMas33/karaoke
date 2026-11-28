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

## Instalación
No hace falta instalar Python ni nada más: el instalador lo trae todo.

1. Descarga **`KaraokeIA-Setup.exe`** desde la pestaña *Actions* del repositorio (o desde *Releases* cuando publiquemos versiones).
2. Ábrelo. Se instala solo para tu usuario, sin pedir permisos de administrador, y crea el acceso directo **Karaoke IA**.
3. La primera vez que abras la app te ofrece **descargar el motor de IA** (PyTorch con CUDA, unos 3 GB) con barra de progreso. Se guarda dentro de la carpeta de la app. Si dices “Más tarde”, puedes hacerlo luego en **Ajustes…**.
4. La primera separación descarga además el modelo de Demucs (unos 80 MB; `htdemucs_ft` son unos 320 MB).

Solo necesitas el driver de NVIDIA actualizado. Tu biblioteca se guarda en `Música\Karaoke IA` y no se borra al desinstalar.

## Uso
- Importa canciones con **Importar canciones…** o arrastrándolas a la ventana.
- En **Ajustes…** puedes elegir el modelo de máxima calidad (`htdemucs_ft`), unas 4 veces más lento.

## Para desarrollar (desde el código)
- Con Python 3.12: `instalar.bat` crea el entorno y `ejecutar.bat` abre la app (la biblioteca queda en `biblioteca\`).
- El instalador se genera solo en GitHub Actions con `packaging/build_windows.ps1` + `packaging/installer.iss`.

## Pruebas
```
.venv\Scripts\python -m pytest tests
```
