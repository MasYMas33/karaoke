# Karaoke IA (versión 0.7 – fases 1, 2 y 3)

Karaoke para Windows que separa las pistas de tus canciones con IA en tu propia GPU.
El plan completo está en [PLAN.md](PLAN.md).

![Ventana principal](docs/captura_interfaz.png)

## La ventana
Organizada como las apps de karaoke conocidas (KaraFun, Singa):
- **Menú lateral** a la izquierda: la biblioteca en dos partes, **Por analizar** y **Analizadas** (pistas separadas y letra terminada, listas para cantar), con cuántas hay en cada una; **Canción** (letra y mezclador de la canción elegida), **Añadir música** (carpetas o archivos sueltos), el estado del motor de IA, **Ajustes** y **Buscar actualizaciones**.
- **Biblioteca** en el centro: buscador, filtro (sin analizar, en cola, listas, con errores) y los botones **Añadir a la cola**, **Analizar primero**, **Analizar todo lo pendiente** y **Más acciones**. Los estados van en color: verde listo, rosa en cola o en marcha, rojo error.
- **Marcar varias canciones** con las casillas (o **Marcar todas**; con Mayúsculas + clic marcas un tramo entero) y añadirlas de golpe con **Añadir N a la cola** o **Analizarlas primero**.
- **Cola de análisis** a la derecha, con una **barra de progreso de toda la cola**, el **tiempo que falta** y la hora a la que terminará. La estimación sale de lo que duran las canciones y se ajusta sola con lo que tarda tu ordenador.
- **Ficha de la canción** en el mismo panel derecho: con los botones **Cola** y **Canción** de arriba cambias entre la cola y la información de la canción elegida (duración, archivo y carpeta, pistas separadas, modelo, origen e idioma de la letra y cuánto coincide con la voz). Al elegir una canción ya analizada se abre su ficha sola; las demás muestran la cola.
- **Reproductor** siempre abajo: canción que suena, reproducir/pausa (barra espaciadora), posición, **Voz guía** y acceso al **Mezclador**.
- **Ajustes** agrupados en Audio (salida, también ASIO), Separación de pistas y Letra.

## Qué hace ya
- Importa MP3 y FLAC (**Importar canciones…** en el menú lateral o arrastrando archivos o carpetas a la ventana).
- Separa cada canción con IA en tu GPU, en segundo plano y con barra de progreso:
  - **RoFormer Karaoke** (becruily) saca la voz principal con la mejor calidad abierta disponible.
  - **Demucs** (htdemucs_ft) reparte el resto en **coros, batería, bajo y otros**.
  - En **Ajustes…** puedes elegir RoFormer de voz completa o solo Demucs (más rápido).
- Guarda todo en la **biblioteca** (`biblioteca/` dentro de esta carpeta). Si importas la misma canción dos veces, no la repite.
- Reproductor de prueba con **volumen, silencio y solo por pista** (la voz arranca al 15 %, como voz guía).
- Elegir la **salida de audio**, incluidos los dispositivos **ASIO**.

### Carpetas de música y cola de análisis
- **Carpetas de música…**: elige las carpetas donde tienes tus canciones. Todos los MP3 y FLAC (también en subcarpetas) aparecen en la biblioteca **sin copiarse**: la app los lee desde donde están. Se revisan al abrir la app y con **Revisar ahora**. Soltar una carpeta en la ventana la añade también.
- Las canciones nuevas **no se analizan solas**. Selecciónalas y pulsa **Analizar** (separa las pistas y sincroniza la letra) o **Analizar todo lo pendiente**. Con el botón derecho también puedes **Analizar a continuación**.
- **Cola de análisis** bajo la biblioteca: muestra qué se está haciendo y qué viene después. Cambia el orden arrastrando o con **Poner la primera**, **Subir**, **Bajar** y **Quitar de la cola**. Cada canción queda lista (pistas y letra) antes de pasar a la siguiente. La cola **se guarda**: si cierras la app, al abrirla sigue por donde iba y en el mismo orden (la canción que estaba a medias empieza de nuevo).
- El filtro junto al buscador muestra **Sin analizar**, **En cola**, **Listas para cantar** o **Con errores**.
- Si borras de la biblioteca una canción de una carpeta de música, tu archivo no se toca y no vuelve a aparecer al revisar (impórtala a mano si la quieres de nuevo).

### Letra (fase 2)
- Al terminar de separar una canción, la app **busca la letra sola** en LRCLIB (y en lyrics.ovh si no está) y la **sincroniza palabra a palabra** escuchando la pista de voz, con IA en tu GPU.
- Si no aparece en internet, la **transcribe de la voz** con Whisper (revísala, puede tener fallos).
- Pestaña **Letra**: pegar o editar la letra, abrir un archivo **LRC** o TXT, buscarla en internet eligiendo entre resultados, elegir el **idioma** (español e inglés y ~25 más), volver a sincronizar y **exportar LRC** con tiempos por palabra.
- **Corregir tiempos…**: tabla con cada palabra; escuchar desde una palabra, escribir el tiempo, moverla ±50 ms o pulsar **K** al ritmo de la canción para marcar dónde empieza. Las palabras dudosas salen en naranja.
- Mientras suena la canción, la vista previa resalta la palabra que toca.

![Editor de tiempos](docs/captura_editor_tiempos.png)

### Modo karaoke (fase 3)
- **Pantalla de karaoke** (botón **Pantalla karaoke** abajo, **Cantar ahora** en la ficha de la canción o Ctrl+K): una ventana aparte con la letra en grande. Se ven **dos líneas**, la que se canta y la siguiente, y la que toca se **rellena de color palabra a palabra**, avanzando dentro de cada palabra al ritmo de la voz.
- **Cuenta atrás** con tres puntos antes de volver a cantar tras un silencio, aviso de **parte instrumental** con barra y segundos que faltan, portada con título y cantante al empezar.
- Pensada para la **tele o un segundo monitor**: si hay dos pantallas se abre a pantalla completa en la que no tiene la app; **P** la lleva a la otra pantalla y **F11** (o doble clic) cambia a pantalla completa.
- Atajos: **Espacio** pausa, **G** voz guía sí/no, **+ / −** volumen de la voz guía, **↑ / ↓** volumen general, **← / →** 5 s, **Inicio** volver a empezar, **M** mezclador, **N** siguiente turno, **Ctrl + / Ctrl −** tamaño de la letra, **Esc** salir. Con el botón derecho tienes el mismo menú.
- **Mezclador** (pestaña Mezclador y, en pequeño, con **M** en la pantalla de karaoke): volumen, **silenciar** y **solo** por pista, **volumen general**, **medidores** de nivel, **mezclas de serie** (Karaoke con voz guía baja, Sin voz, Sin voz ni coros, Ensayo, Original) y **mezclas propias** con **Guardar mezcla…**. Los volúmenes se recuerdan para la siguiente canción.
- **Turnos**: en el panel derecho, **Añadir a turnos** apunta quién canta cada canción (recuerda los nombres). Se reordena arrastrando y se guarda aunque cierres la app. **Cantar el siguiente** empieza el primero; al acabar una canción la pantalla anuncia **«Siguiente turno: Laura»** y arranca sola a los 10 s (N para ya, Esc para esperar). En los últimos 30 s de letra se avisa de quién canta después.
- Mientras suena una canción puedes mirar la biblioteca y elegir otras sin que se corte la música.

![Pantalla de karaoke](docs/captura_karaoke.png)

![Mezclador y turnos](docs/captura_mezclador_turnos.png)

## Instalación
No hace falta instalar Python ni nada más: el instalador lo trae todo.

1. Descarga **`KaraokeIA-Setup-x.y.z.exe`** desde [Releases](https://github.com/MasYMas33/karaoke/releases/latest).
2. Ábrelo. Se instala solo para tu usuario, sin pedir permisos de administrador, y crea el acceso directo **Karaoke IA**.
3. La primera vez que abras la app te ofrece **descargar el motor de IA** (PyTorch con CUDA, unos 3 GB) con barra de progreso. Se guarda dentro de la carpeta de la app. Si dices “Más tarde”, puedes hacerlo luego en **Ajustes…**.
4. La primera separación descarga además los modelos (RoFormer Karaoke 1,7 GB y Demucs unos 320 MB).
5. La primera vez que se sincroniza una letra se descarga el modelo de voz de ese idioma (español 1,3 GB, inglés 360 MB) y, solo si hay que transcribir, Whisper (1,6 GB). Se guardan junto a los demás modelos y se conservan al actualizar.

Solo necesitas el driver de NVIDIA actualizado.

## Actualizaciones
- La app busca versiones nuevas al abrirse (y con **Buscar actualizaciones**). Si hay una, la descarga y la instala **encima**, sin desinstalar, y vuelve a abrirse sola.
- También puedes ejecutar un instalador nuevo a mano: se instala sobre el anterior.
- Se conservan siempre: la biblioteca y los ajustes (`Música\Karaoke IA`), el motor de IA y los modelos (`%LOCALAPPDATA%\Karaoke IA`). Nada de eso se vuelve a descargar.

## Uso
- Elige tus **Carpetas de música…** o importa canciones sueltas con **Importar canciones…** (se copian a la biblioteca y se analizan solas).
- En **Ajustes…** puedes elegir el modelo de máxima calidad (`htdemucs_ft`), unas 4 veces más lento, y si la letra se busca, se sincroniza o se transcribe sola.
- **Más acciones > Volver a sincronizar la letra** (o botón derecho): lo hace para todas las canciones seleccionadas.

## Para desarrollar (desde el código)
- Con Python 3.12: `instalar.bat` crea el entorno y `ejecutar.bat` abre la app (la biblioteca queda en `biblioteca\`).
- El instalador se genera solo en GitHub Actions con `packaging/build_windows.ps1` + `packaging/installer.iss`.

## Pruebas
```
.venv\Scripts\python -m pytest tests
```
