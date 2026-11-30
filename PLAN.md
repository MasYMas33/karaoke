# Karaoke IA local – Plan de trabajo

App de escritorio para Windows que importa canciones (MP3 y FLAC), separa las pistas con IA,
sincroniza la letra palabra a palabra y ofrece un modo karaoke con mezclador, efectos de
micrófono y soporte ASIO. Toda la IA corre en local en la GPU (NVIDIA RTX 4060, 8 GB).

## Tecnología elegida (y por qué)

| Pieza | Elección | Motivo |
|---|---|---|
| Lenguaje | Python 3.11 | Todas las IAs de audio (Demucs, WhisperX) son de Python; así no hay puentes raros. |
| Interfaz | PySide6 (Qt 6) | Interfaz nativa de escritorio, rápida, con tema oscuro, arrastrar y soltar y vídeo (QtMultimedia). |
| Separación de pistas | Demucs v4 (`htdemucs`, opcional `htdemucs_ft`) | La mejor calidad abierta: voz, batería, bajo y otros. Unos 20–40 s por canción en una 4060. |
| Transcripción y alineado | Whisper large-v3-turbo + wav2vec2 por idioma (técnica de WhisperX, vía `transformers`) | Tiempos por palabra; multidioma (es, en y ~90 más). Se ejecuta sobre la pista de voz ya separada, que da mucha más precisión. |
| Búsqueda de letra | LRCLIB (API libre), con más fuentes opcionales | Gratis, sin clave, devuelve letra plana y LRC sincronizado por línea. |
| Audio en tiempo real | `sounddevice` (PortAudio) con ASIO activado, WASAPI y MME | Permite elegir entrada y salida, incluido ASIO, con baja latencia. |
| Efectos de micrófono | `pedalboard` (Spotify) | Reverb, eco/delay, ecualizador, compresor, chorus y pitch, en tiempo real. |
| Lectura de audio | `soundfile` (libsndfile ≥1.1, lee MP3 y FLAC) + `mutagen` para etiquetas | Sin depender de ffmpeg para lo básico. |
| Biblioteca | SQLite + carpeta por canción | Un único archivo de base de datos, fácil de copiar y respaldar. |
| Empaquetado | PyInstaller (fase 5) | Un `.exe` para no tener que abrir consola. |

## Estructura de la biblioteca

```
biblioteca/
  karaoke.db                 ← SQLite: canciones, estado, letra, tiempos
  canciones/
    0001_artista-titulo/
      original.flac|mp3      ← copia del archivo importado
      stems/
        vocals.flac  drums.flac  bass.flac  other.flac
      lyrics.json            ← (fase 2) palabras con inicio y fin en segundos
      video.mp4              ← (fase 5, opcional)
```

## Fases

### Fase 1 – Base y biblioteca ✅
- Importar MP3 y FLAC con el botón o arrastrando archivos a la ventana.
- Leer etiquetas (título, artista, álbum, duración) y copiar el original a la biblioteca.
- Cola de trabajos en segundo plano: separación con Demucs en GPU (CUDA), con barra de progreso.
- Guardar las 4 pistas en FLAC y marcar la canción como “Separada”.
- Biblioteca con búsqueda, estado de cada canción, reintentar y borrar.
- Reproductor de prueba con volumen y silencio por pista y selector de salida de audio (incluye ASIO).

### Fase 2 – Letra ✅
Hecho con la misma técnica que WhisperX (Whisper + alineado forzado con wav2vec2), pero con código
propio sobre `transformers`, para no arrastrar las versiones fijas de PyTorch que pide WhisperX y
poder empaquetarlo. Los modelos se descargan desde la app la primera vez, con barra de progreso.
- Editor de letra: pegarla a mano.
- Si no hay letra: buscar en LRCLIB por artista, título y duración.
- Si tampoco aparece: transcribir la pista de voz con WhisperX (sirve de letra base para corregir).
- Alineado palabra a palabra con WhisperX (modelo de alineado según idioma; detección automática).
- Español e inglés como prioridad; otros idiomas con el modelo de alineado que corresponda.
- Editor de tiempos para corregir a mano palabras mal colocadas.

### Fase 3 – Modo karaoke ✅ (0.7.0)
- Pantalla completa: dos líneas de letra con relleno progresivo palabra a palabra.
- Cuenta atrás antes de cada estrofa e indicador de pausas instrumentales.
- Mezclador: volumen, silencio y solo por pista (voz guía al 10–20 %, por ejemplo).
- Lista de reproducción / cola de cantantes.

### Fase 4 – Audio profesional ✅ (versión 0.8.0)
- Hecho: selector de API (ASIO, WASAPI, DirectSound, MME), entrada y salida, canal de entrada, tamaño de búfer y frecuencia.
- Hecho: micrófono en tiempo real mezclado con la música (stream dúplex con ASIO; entrada aparte si no se puede).
- Hecho: efectos (puerta de ruido, ecualizador de 3 bandas, compresor, eco, reverb) con presets de serie y propios.
- Hecho: guía de tono en la pantalla de karaoke y puntuación por afinación con estrellas y récords.
- Hecho (0.8.2): dos salidas separadas (sala y cascos) con ruta por pista, varios micrófonos a la vez (hasta 4, duelo con ganador), auto-tune con tonalidad y escala, y detección de tonalidad de la canción.
- Pendiente: prueba de latencia con pitido.

### Fase 5 – Extras (en marcha, versión 0.9.0)
- ✅ Vídeo de fondo (carpeta de vídeos en bucle, o fondo animado) o vídeo propio de la canción sincronizado (PyAV).
- ✅ Cambio de tono (transposición) y de velocidad sin cambiar el tono (Rubber Band vía pedalboard, con caché).
- Grabar la actuación (voz + música) a WAV/MP3.
- Instalador / `.exe` con PyInstaller.

## Ideas tomadas de Nightingale (nightingale.cafe)

Nightingale es un karaoke libre (GPL-3.0) con el mismo planteamiento: separar voz con IA,
alinear la letra con WhisperX y cantar con puntuación. Nos inspiramos en sus ideas, sin copiar
su código, marca ni diseño. Lo que incorporamos al plan:

| Idea | Dónde entra |
|---|---|
| Modelo **UVR Karaoke** (audio-separator, ONNX en GPU) como alternativa a Demucs: deja los coros en la base instrumental, que suena más a karaoke real | Fase 1.5 (segunda opción de separación) |
| Caché del análisis por **huella del archivo** (hash): si el archivo no cambia no se vuelve a separar, aunque lo muevas de carpeta | Fase 1 ✅ |
| **Escanear una carpeta** de música entera y “Analizar todo” en cola | Fase 1 ✅ (arrastrar carpetas) |
| Importar **LRC / LRC mejorado** si ya lo tienes; si no, LRCLIB; si no, transcripción | Fase 2 ✅ |
| **Editor de letra** dentro de la app | Fase 2 ✅ |
| **Guía de tono** en pantalla (gráfica de notas que se desplaza) y **puntuación con estrellas** | Fase 4 (necesita el micrófono) |
| **Perfiles** de cantantes con historial y récords; varios micrófonos a la vez (2–4 cantantes) | Fase 4 |
| Monitorización del micro con **calibración de latencia** (prueba de pitido) y prueba de grabación | Fase 4 |
| **Cambio de tono y tempo** con versiones guardadas en caché | Fase 5 |
| **Fondos animados** reactivos a la música y bucles de vídeo; vídeo propio si la canción lo trae | Fase 5 |
| Atajos de teclado (G voz guía, +/- volumen guía, Espacio pausa, F11 pantalla completa) y mando | Fase 3 ✅ |
| **Cola de canciones** y **mando desde el móvil** con código QR en la misma red wifi | Fase 5 |
| Exportar una canción ya procesada como **paquete** (pistas + letra + portada + vídeo) | Fase 5 |
| Ventana de karaoke separada de la biblioteca (útil con una tele o segundo monitor) | Fase 3 ✅ |

## Ideas tomadas de Loukai (loukai.com)

Loukai es otro karaoke libre, hecho con Electron y JavaScript, con licencia **AGPL-3.0**.
**No copiamos su código**: está en otro lenguaje (no encaja en nuestra app de Python) y la
AGPL obligaría a publicar toda nuestra app con esa misma licencia. Sí tomamos ideas y, para
ser compatibles, podemos leer y escribir su formato de archivo (un formato no es código).

| Idea | Dónde entra |
|---|---|
| **Dos salidas de audio separadas**: “PA” (altavoces de la sala) e “IEM” (cascos o monitor del cantante), y elegir qué pistas van a cada una. Por ejemplo, la voz guía solo en los cascos | Fase 4 (encaja muy bien con ASIO y tarjetas de varias salidas) |
| **Auto-tune** en tiempo real con tonalidad y escala, intensidad ajustable | Fase 4 (efecto de micro) |
| **Detección de tonalidad** de la canción (para el auto-tune y el cambio de tono) | Fase 4 |
| Exportar/importar en formato **.stem.mp4** (NI Stems + letra por palabra), compatible con Loukai y con programas de DJ | Fase 5 |
| **Pantalla de karaoke en segundo monitor** con “Siguiente cantante” (✅ fase 3) y código QR (fase 5) | Fase 3 |
| **Peticiones desde el móvil**: los invitados piden canciones por QR y tú las apruebas | Fase 5 |
| Visualizaciones tipo MilkDrop como fondo | Fase 5 (junto a los fondos animados) |
| Soporte de archivos **CDG + MP3** (karaokes clásicos) | Fase 5 |
| Presets de mezcla por pista | Fase 3 ✅ |

## Requisitos en tu PC
- Windows 10/11, Python 3.11 (64 bits), driver NVIDIA actualizado.
- ~6 GB de disco para PyTorch con CUDA y los modelos.
- Internet solo para instalar, descargar los modelos la primera vez y buscar letras.
