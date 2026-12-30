# Karaoke IA (versión 0.20.0 – interfaz rediseñada)

Karaoke para Windows que separa las pistas de tus canciones con IA en tu propia GPU.
El plan completo está en [PLAN.md](PLAN.md).

![Ventana principal](docs/captura_interfaz.png)

## La ventana (rediseñada en la 0.20)
Un solo menú a la izquierda con cuatro sitios, y cada cosa en un único lugar:
- **Biblioteca** (Ctrl+1): dos partes, **Para cantar** y **Por preparar** (y **Con error** solo si hay alguna), con cuántas hay en cada una y un buscador. **Añadir música** arriba a la derecha (carpetas o archivos sueltos). Al elegir una canción se abre un **panel a la derecha** sin perder la lista: qué le falta, **Añadir a la cola de preparación**, **Preparar ya (pasa delante)**, **Quitar de la cola**, **Cantar ahora**, **Añadir a turnos**, **Borrar** y la **letra** (pegarla, buscarla en internet, idioma, sincronizar). Con varias marcadas, el panel actúa sobre todas. Intro o doble clic abre la **página de la canción** (0.21).
- **Página de la canción**: título y estado arriba con **Cantar ahora** (o **Añadir a la cola de preparación** si aún no está preparada) y **Añadir a turnos**, y tres pestañas: **Letra**, **Mezcla, tono y velocidad** y **Vídeo y detalles**. «← Biblioteca» (o Alt+←) vuelve.
- **Turnos** (Ctrl+2): la noche de karaoke. Quién canta ahora y quién va después (arrastrando se cambia el orden) y, a la derecha, **Pedir canciones desde el móvil** (con el QR), **Música entre turnos** y **Cantantes**.
- **Preparación** (Ctrl+3): lo que la IA está separando y sincronizando, con el tiempo que falta, **Pausar/Seguir**, **Preparar todo lo pendiente** y las canciones **con error** para **Reintentar**. Mientras hay trabajo, un aviso al pie del menú dice qué canción va y cuánto falta.
- **Ajustes** (Ctrl+,): ahora dentro de la misma ventana, con sus secciones.
- **Barra de abajo**, siempre visible: qué suena, reproducir/pausa (barra espaciadora), saltar, posición, **Voz guía**, **Micro** (el botón lo enciende; la flecha ▴ abre el menú rápido con volumen y efecto) y **Pantalla karaoke**.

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

### Audio profesional y micrófono (fase 4)
- **Ajustes > Audio**: elige el **sistema de audio** (ASIO, WASAPI, DirectSound, MME), la **salida** (altavoces), la **entrada** (micrófono), el **tamaño de búfer** (64 a 2048 muestras; con ASIO, 128 o 256 suele ir bien) y la **frecuencia** (la de cada canción, o fija a 44,1/48/96 kHz: las pistas se convierten al cargarlas).
- **Micrófono** en el menú lateral (apartado Cantar): **Activar micrófono** mezcla tu voz con la música en tiempo real. Con ASIO, entrada y salida van en el mismo stream para la menor latencia; si eliges dispositivos de sistemas distintos, se abre la entrada aparte. Si la tarjeta tiene varias entradas, elige el **canal**. La app recuerda si lo dejaste activado.
- **Efectos del micro**: puerta de ruido, ecualizador de 3 bandas (graves, medios, agudos), compresor, eco y reverb, cada uno con su interruptor y sus mandos. **Presets** de serie (Natural, Sin efectos, Estudio, Sala de conciertos, Eco de bar, Estadio, Radio) y **presets propios** con **Guardar como…**.
- **Oírme por los altavoces**: desmárcalo si ya te oyes por una mesa de mezclas; el micro se sigue analizando para la puntuación.
- **Guía de tono** en la pantalla de karaoke: las notas de la voz original pasan de derecha a izquierda y tu voz se dibuja encima, **en verde cuando afinas**. Se calcula sola de la pista de voz separada la primera vez que cantas la canción (unos segundos) y se guarda.
- **Puntuación** de 0 a 10.000 con **estrellas**, en directo abajo a la izquierda y en grande al terminar, con el **récord** de la canción. Cantar una octava más grave o más aguda vale igual. **Dificultad** (Fácil, Normal, Difícil) y **ajuste de retardo** por si la puntuación va desfasada.
- **Dos salidas (0.8.2)**: en **Ajustes > Audio > Cascos** elige otra tarjeta o «la misma tarjeta que la sala, otros canales» (por ejemplo sala en 1-2 y cascos en 3-4). En el **Mezclador**, cada pista se manda a **Ambas**, **Sala** o **Cascos** (por ejemplo la voz guía solo en los cascos) y hay un volumen propio para los cascos.
- **Varios micros a la vez (0.8.2)**: de 1 a 4, cada uno en un canal de la entrada, con su nombre, su volumen, su rastro de color en la guía de tono y su puntuación. Al terminar sale la tabla del **duelo** con el ganador.
- **Auto-tune (0.8.2)**: lleva tu voz a la nota más cercana de la escala, con **fuerza** y **velocidad** (rápido = efecto robot). La tonalidad puede ser una fija o **la de la canción**, que la app detecta sola en la voz original. Presets «Auto-tune suave» y «Auto-tune robot».
- Atajos nuevos en la pantalla de karaoke: **Ctrl+M** micrófono sí/no, **E** siguiente efecto del micro, **T** guía de tono sí/no.

![Micrófono](docs/captura_microfonos.png)

![Guía de tono](docs/captura_guia_tono.png)

![Puntuación](docs/captura_puntuacion.png)

![Duelo de dos micros](docs/captura_duelo.png)

![Pistas a los cascos](docs/captura_mezclador_cascos.png)

### Vídeos, tono y velocidad (fase 5)
- **Vídeo de la canción**: si junto al audio hay un vídeo con el mismo nombre (`Canción.mp3` y `Canción.mp4`), la app lo encuentra sola. También puedes elegirlo a mano en la ficha de la canción con **Vídeo… > Elegir vídeo…** (MP4, MKV, WEBM, AVI, MOV…). El vídeo va siempre al ritmo de la canción: si saltas, pausas o cambias la velocidad, te sigue. Su sonido no se usa (suenan las pistas separadas).
- Si el vídeo va desfasado: **Vídeo… > Sincronizar el vídeo…**, o en la pantalla de karaoke las teclas **[** y **]** (0,1 s cada vez). Se guarda para esa canción.
- **Vídeos de fondo**: en **Ajustes > Pantalla de karaoke** elige una carpeta con vídeos; las canciones sin vídeo propio ponen uno al azar en bucle. **B** cambia a otro. Sin carpeta, un **fondo animado** que late con la música. **V** quita o pone el vídeo. También puedes elegir cuánto se oscurece el vídeo para que la letra se lea bien.
- **Tono y velocidad**: debajo del mezclador (y en el de la pantalla de karaoke) hay **Tono − / +** (de −6 a +6 semitonos) y **Velocidad − / +** (del 70 al 130 %, de 5 en 5), y **Original** para volver. Cambiar el tono no cambia la velocidad y al revés (Rubber Band, pista por pista, así el mezclador sigue igual). En la pantalla de karaoke: **Ctrl+↑/↓** tono, **Ctrl+←/→** velocidad, **Ctrl+0** original.
- La primera vez que pides un ajuste tarda unos segundos (se ve «Preparando…» y la canción sigue sonando como estaba); luego cambia sin cortes en el mismo punto. Cada ajuste se guarda en una caché (hasta 3 GB) y **se recuerda por canción**: la próxima vez empieza ya con su tono.
- La letra, la guía de tono y la puntuación siguen al cambio: con +2 semitonos la guía sube 2 semitonos y se puntúa contra la nueva altura.

![Vídeo de la canción](docs/captura_video.png)

![Tono y velocidad](docs/captura_tono_velocidad.png)

### Micro y sonido (0.10)
- **Cadena del micro en el orden correcto**: **ganancia de entrada** (de −12 a **+24 dB**) → **filtro de graves** (80 Hz, ajustable de 40 a 200) → puerta → auto-tune → ecualizador → **compresor con compensación automática** → eco y reverb → volumen (hasta **200 %**) → **limitador** con techo a −1 dB. Con un micro dinámico como el SM57, la ganancia de entrada hace que la puerta y el compresor reciban la voz a buen nivel.
- **Limitador también en la salida general** (música y micros), en lugar del recorte de antes: puedes subir el micro o la música sin que distorsione.
- **Medidor en dB** de −60 a 0 con zonas verde (hasta −18), ámbar (hasta −6) y roja, **pico retenido** 1,5 s y piloto **SATURA** que se queda 2 s. Debajo, si la puerta está abierta, cuánto comprimen el compresor y los limitadores, y un aviso si **la entrada de la tarjeta satura** («baja el mando de la Scarlett») o si **llega poca voz** («súbelo»).
- **Ajustar mi micro…**: calla 3 s y canta fuerte 8 s; la app pone la ganancia de entrada para que los picos queden en −12 dB y la puerta 6 dB por encima del ruido, y te dice si debes tocar el mando de la tarjeta.
- **Perfil Scarlett Solo + SM57** (botón en la página del micro cuando hay una Focusrite conectada, y preset de efectos): ASIO, 48 kHz, búfer 128, canal 1, filtro de graves a 80 Hz, ganancia +12 dB, medios +1 y agudos +3, y los consejos para la tarjeta (48V e INST apagados, AIR encendido, **Direct Monitor apagado**, aro de ganancia ámbar y nunca rojo).
- Al cambiar de preset de efectos se conservan **la ganancia, la puerta y el volumen** del micro: son de tu micro, no del efecto.
- **Volumen del micro y de la música en la pantalla de karaoke**: **Re Pág / Av Pág** micro, **↑ / ↓** (o **Mayús+↑/↓**) música, **rueda del ratón** micro y **Mayús+rueda** música. Sale un indicador grande «Micro · Música» 2 s, y con el micro encendido hay un **medidor pequeño** en la esquina que se pone rojo y dice SATURA si te pasas. En el mezclador, la tira de volumen general se llama ahora **Música** (no afecta a los micros).
- **Igualar el volumen de las canciones** (Ajustes > Audio, activado): cada canción se mide en LUFS al analizarla y al reproducirla se sube o se baja hasta −14 LUFS (como mucho +6 / −12 dB). Las ya analizadas se miden solas en segundo plano al abrir la app. Los archivos no se tocan.
- **Probar latencia…**: suenan cuatro pitidos por la salida y se graban por el micro (acércalo al altavoz o a los cascos). Muestra el retraso de ida y vuelta y avisa si pasa de **15 ms**, con lo que hay que cambiar (ASIO, búfer 128 o 64, 48 kHz; o Direct Monitor sin efectos).

![Ganancia, medidor y asistente del micro](docs/captura_micro_ganancia.png)

![Volumen del micro y de la música en la tele](docs/captura_volumen_micro_musica.png)

### Sincronización más fiable (0.11)
- **Comodín para lo que no está en la letra**: los «uh, yeah», los coros repetidos que no se escribieron y las improvisaciones ya no estiran las palabras de al lado; la IA los deja aparte.
- **Líneas que se buscan otra vez**: si una línea de un LRC sale con poca confianza, se busca en una ventana más ancha (2,5 s a cada lado) y se queda la mejor. Y si todas las líneas de un LRC de internet llegan desplazadas lo mismo (otra edición de la canción, intro más larga…), la app lo nota comparando con lo que oye Whisper y las mueve antes de sincronizar.
- **Modelo MMS de Meta** para colocar las palabras en los idiomas con letras latinas que no tienen modelo propio (antes se repartían a ojo; hasta la 0.20.3 también en inglés). Se descarga la primera vez (1,2 GB). En **Ajustes > Letra > Colocar las palabras con** puedes usarlo también para español, o volver al modelo propio de cada idioma. Si no se puede descargar, se usa el de antes.
- **Los números se leen en palabras** al sincronizar («24» se busca como «veinticuatro»); en pantalla sigue saliendo «24».
- **Corregir tiempos** avisa de **qué líneas revisar** (en naranja, con el motivo al pasar el ratón: confianza baja, palabras sin encontrar, que duran demasiado, aplastadas o puestas en un silencio). **R** salta a la siguiente y **A** (**Colocar con IA**) vuelve a colocar las palabras de las líneas elegidas cerca de donde están; lo normal es marcar con **K** dónde empieza la línea y pulsar **A**.

### Modo fiesta (0.12)
- **Apuntarse desde el móvil**: en **Turnos**, pulsa **Activar modo fiesta**. La pantalla de karaoke muestra un **código QR**; los invitados lo escanean con la cámara (en la misma wifi), buscan en la biblioteca (sin tildes ni mayúsculas, por título o artista) y se apuntan con su nombre. No hay que instalar nada en el móvil.
- Desde el móvil se ve **quién canta ahora** y **la cola**, y cada uno puede **quitar sus propios turnos**. En la app, los turnos que llegan del móvil llevan 📱 y se pueden reordenar o quitar como siempre.
- **Ver el QR…** (Ajustes > Modo fiesta): el código en grande, la dirección (si el equipo tiene varias redes, elige la de la wifi), **cerrar la cola** a turnos nuevos y **cuántos turnos puede tener esperando cada móvil** (2 de serie).
- **Firewall de Windows**: la primera vez la app ofrece crear una regla para que los móviles puedan entrar (Windows pide permiso de administrador una sola vez). La regla solo abre el puerto de la app (8765) a tu red local. Si alguna vez pulsaste «Cancelar» en el aviso de Windows y el móvil no carga la página, usa **Permitir en el firewall** en **Ajustes > Modo fiesta**.
- **Música entre turnos**: con la pantalla de karaoke abierta y sin nadie cantando, suena música de fondo con **fundido** (canciones de tu biblioteca al azar, o una carpeta que elijas), y baja sola al empezar la siguiente canción. La tele muestra **«Siguiente: nombre»** junto al QR. **Ctrl+B** quita o pone la música, **Mayús+B** pasa de tema y **Q** enseña el QR pequeño también mientras se canta.

![La tele entre turnos: siguiente cantante y QR](docs/captura_fiesta_tele.png)

![Opciones del modo fiesta](docs/captura_fiesta_opciones.png)

<img src="docs/captura_fiesta_movil.png" alt="La cola vista desde el móvil" width="300">

### Personalización (0.13)
- **Perfiles de cantante**: cada nombre que se apunta a un turno (desde la app o desde el móvil) tiene su perfil, con **avatar** (un dibujo o una foto) y color. Da igual cómo se escriba: «lucia» es «Lucía». En **Turnos > Cantantes…** se ve **cuántas veces ha cantado**, su **mejor nota y su media**, y sus **récords por canción**; ahí se cambia el nombre, se **unen** dos perfiles de la misma persona o se borra uno. La primera vez se crean solos con los nombres y las notas que ya tenías.
- **Tono preferido**: cada perfil tiene un tono para todas sus canciones (p. ej. −2), y si alguien cambia el tono durante una canción (**Ctrl+↑/↓**), se le recuerda solo a esa persona y solo para esa canción. Al empezar su turno se pone solo. La velocidad sigue siendo de la canción.
- En la tele sale el **avatar de quien canta** (al empezar, arriba a la derecha y en «Siguiente»), y al acabar, además del récord de la canción, **tu récord personal** («¡Tu mejor nota en esta canción!»).
- **Móvil**: debajo de «Tu nombre» salen los cantantes que ya existen para elegirse con un toque (primero los que ya usó ese móvil), y la cola lleva el avatar de cada uno.
- **Aspecto de la letra** (tecla **A** en la pantalla de karaoke, o **Ajustes > Pantalla de karaoke > Aspecto de la letra…**), con vista previa en directo: **tipo de letra**, negrita, MAYÚSCULAS, **tamaño**, **colores** de la letra por cantar y ya cantada, **contorno** (grosor y color) y sombra, **posición** (arriba, centro o abajo; centrada, a la izquierda o a la derecha) y **alto de la guía de tono**. Trae estilos hechos: Clásico, Contorno negro, Alto contraste, Neón, Tele lejos y Sobre la imagen.
- **Para ensayar** (ideas de Nightingale): **R** pone o quita **oírte por los altavoces** (se sigue puntuando), **S** **salta la intro**, una **parte instrumental larga** o **el final** (la tele avisa cuando se puede: «S · Saltar la intro»), **L** **vuelve a cantar la línea** que suena o la que acabas de cantar, y **Mayús+←/→** va a la **línea anterior o siguiente**.

![Quien canta, con su avatar, y aviso para saltar la intro](docs/captura_intro_avatar.png)

![Cantantes: tono preferido, resumen y récords por canción](docs/captura_cantantes.png)

![Aspecto de la letra con vista previa](docs/captura_aspecto_letra.png)

![Letra con contorno y alto contraste](docs/captura_letra_contraste.png)

### Más rápida sin perder calidad (0.14)
- Demucs pasa varios trozos de la canción a la vez por la GPU: el resultado es el mismo que trozo a trozo (comprobado en las pruebas) y separar dos veces la misma canción da exactamente las mismas pistas.
- RoFormer trabaja en memoria (sin copias en FLAC intermedias) y en media precisión en la GPU, como lo ejecutan los autores del modelo.
- Las pistas se guardan en paralelo; el volumen y la guía de tono se calculan en segundo plano mientras la GPU sigue con la cola.
- Letra: la voz se lee una sola vez, el alineado palabra a palabra es más rápido con idéntico resultado y Whisper escucha 8 trozos a la vez.
- Biblioteca: con 1000 canciones, refrescar la lista pasa de 51 s a 0,2 s (antes se congelaba en cada cambio de estado).
- Pantalla de karaoke: cada fotograma a 1080p pasa de 30-64 ms a unos 4 ms (la letra se dibuja una vez y se reutiliza).
- La ventana sale sin esperar a cargar el motor de IA.
- `herramientas/medir_velocidad.py` mide antes/después en la GPU real y la diferencia de sonido en dB.

### Ajustes ordenados (0.15)
- **Una ventana de Ajustes con secciones**, como los ajustes de Windows: a la izquierda la lista y a la derecha solo lo de ese tema. No bloquea la app (puedes dejarla abierta mientras suena una canción) y **todo se guarda solo**, sin botón «Guardar». Los cambios de tarjeta esperan medio segundo antes de reabrir el audio.
  - **Sonido**: *Audio y tarjeta* (ASIO/WASAPI, altavoces, cascos, búfer, frecuencia, igualar volumen), *Micrófono* (entradas, varios micros, ganancia, volumen, asistente, prueba de latencia, perfil Scarlett), *Efectos de voz* (presets y cada efecto) y *Tono y puntuación*.
  - **Fiesta**: *Modo fiesta (móviles)* con el QR grande y una explicación de cómo se apuntan tus amigos, *Música entre turnos* y *Cantantes*.
  - **Pantalla**: *Pantalla de karaoke* (fondo, vídeos, oscurecer, aspecto de la letra).
  - **Análisis con IA**: *Separación de pistas* (y descargar el motor) y *Letra*.
  - **Aplicación**: *Biblioteca* (carpetas de música) y *Actualizaciones*.
- Cada botón de la app lleva a su sección: **Micrófono y efectos** y **Cola desde el móvil** en el menú lateral (apartado Cantar), **Ver el QR…** en Turnos y **Ajustes de audio…** en el micro.
- **Botón Micro** en la barra de abajo para encenderlo o apagarlo sin abrir los ajustes (en verde cuando está encendido).
- El **mezclador** sigue en la canción (pestaña Mezclador o botón de abajo), porque es de cada canción.

![Ajustes: audio y tarjeta](docs/captura_ajustes_audio.png)

![Ajustes: efectos de voz](docs/captura_ajustes_efectos.png)

![Ajustes: modo fiesta, para poner canciones en la cola desde el móvil](docs/captura_ajustes_fiesta.png)

### Pistas en .stem.mp4 (0.16)
- Las canciones que analizas a partir de ahora guardan sus pistas en **un solo archivo `stems/pistas.stem.mp4`** (formato Stems de Native Instruments, AAC 256 kbit/s), en vez de 5 FLAC. Ocupa **unas 4 veces menos** (una canción de 4 minutos pasa de ~170 MB a ~45 MB).
- El formato admite 4 pistas y el master, así que quedan **Voz, Coros, Ritmo (batería + bajo) y Otros**. La voz y los coros se siguen regulando por separado. Traktor, Mixxx y similares lo abren y ven esos mismos nombres.
- **La separación y la letra salen igual**: se calculan con el audio sin comprimir y el .stem.mp4 se escribe al final. Comprimir añade unos segundos al análisis (las 4 pistas a la vez). Abrir la canción tarda un segundo más.
- **Sin desfase**: el AAC mete 1024 muestras de silencio al principio. El archivo lleva la lista de edición que las descuenta, así que la voz empieza en la misma muestra que antes.
- Las canciones que ya tenías en FLAC **se quedan como estaban** y se siguen abriendo (con batería y bajo por separado). Si vuelves a separar una, pasa a .stem.mp4.
- En **Ajustes > Separación de pistas > Guardar pistas en** puedes volver a FLAC sin pérdida.

### Saltar y latencia más cómodos (0.16.1)
- **Botón «Saltar ⏭»** en la barra de abajo, junto a Reproducir: se activa cuando hay algo que saltar (la **intro**, una **parte instrumental larga** o **el final**) y hace lo mismo que la tecla **S**. Al pasar el ratón dice qué va a saltar.
- En la pantalla de karaoke, el aviso de abajo «⏭ Saltar la intro · S» **se puede pulsar** con el ratón (o tocar en una pantalla táctil).
- La **prueba de latencia ajusta sola el retardo de la puntuación**: la puntuación ya descontaba lo que dice el controlador, y ahora suma lo que el controlador no cuenta (la diferencia entre lo medido y lo dicho). El resultado dice a cuánto queda el mando **Retardo** (Ajustes > Tono y puntuación) y cuánto tenía antes; si no se oye el pitido, no se toca.

### Letra mejor sincronizada y más rápida (0.17)
- **Elegir la letra sin Whisper**: el modelo de alineado escucha la voz una sola vez y coloca encima cada letra encontrada (archivo, LRCLIB…); se queda la que mejor encaja y ya sale sincronizada. Whisper solo se usa si ninguna encaja lo suficiente (`alignment.AUDIO_MATCH_MIN`) o no hay letra en ningún sitio. «Coincide con la voz» pasa a medir cuánto de lo cantado explica la letra.
- **El LRC guía, no encierra**: con tiempos por línea, toda la canción se alinea de una pasada y en orden; la hora de cada línea solo desempata (por ejemplo, entre dos estribillos iguales). Una línea con la hora mal puesta hasta 8 s se encuentra igual, y si todo el LRC va desplazado (otra edición de la canción) se corrige solo. Además es unas 4,5 veces más rápido, porque cada instante solo mira las líneas cercanas.
- **La palabra sigue a la voz**: en las notas largas el relleno sigue hasta que la voz calla.
- **Coros**: las palabras entre paréntesis se buscan en la pista de Coros (si el modo de separación la saca aparte); si ahí no se oyen, en la voz principal.
- La letra pegada a mano también se coloca directamente sobre la voz; Whisper solo ayuda si encaja poco.
- **Si la letra rápida queda dudosa (0.17.1)**: si encaja con la voz menos del 60 % (`alignment.AUDIO_MATCH_SURE`), se repasa con Whisper, que es más lento; la app avisa en la barra de abajo de cuánto tardará de más, y al final se queda la versión que mejor encaje de las dos.
- `herramientas/medir_letra.py`: banco de pruebas que compara la 0.16 con la 0.17 en el PC, con canciones de JamendoLyrics (tiempos medidos a mano) y con una carpeta de canciones propias.

### Informes de errores con Sentry (0.18)
- Si la app falla (un error en la ventana, en un hilo o al separar/sincronizar una canción) se manda un informe a Sentry con el punto exacto del código donde falló, la versión, Windows y la tarjeta gráfica.
- Los cierres de golpe (fallos dentro de CUDA, del audio o de Qt) se detectan al volver a abrir la app: el registro guarda la marca «Karaoke IA cerrada» al salir bien; si falta y hay volcado de faulthandler, se manda ese volcado como «Cierre inesperado».
- Privacidad: antes de salir del ordenador se cambian la carpeta del usuario, su nombre, el nombre del equipo y las carpetas de música por marcadores («<usuario>», «<equipo>», «<carpeta de música>»…). No se mandan variables del programa ni la IP.
- Se apaga en **Ajustes → Actualizaciones y errores**, donde también hay un botón para enviar un informe de prueba. Para desarrollar sin enviar nada: variable de entorno `KARAOKE_SENTRY_DSN` vacía.

### Modo fiesta sin wifi y privado (0.19)
- Los invitados se apuntan desde el móvil **sin conectarse a la wifi de casa**: con datos o con cualquier wifi. **Ajustes → Modo fiesta → «Entrar por internet»** (encendido por defecto).
- Cómo: la app lanza `cloudflared` (va dentro del instalador, carpeta `herramientas`) y abre un túnel gratuito de Cloudflare (trycloudflare.com), sin cuenta, sin dominio y sin abrir puertos del router. La conexión es https y la dirección es nueva y al azar en cada fiesta. Si el túnel se cae, se vuelve a abrir solo y el QR se actualiza. Si no hay internet, el QR sigue llevando la dirección de la wifi.
- Privacidad: la página solo responde en `/<código-secreto>/`, un código de 128 bits al azar que va dentro del QR, es nuevo cada vez que se enciende la fiesta y caduca a las 12 h (se cambia en Ajustes; al caducar sale otro en la tele). Sin el código, cualquier dirección contesta «este enlace no vale» y no se sabe ni que hay un karaoke. El código no se escribe en ningún texto de la pantalla, solo va en el QR. Botón **«Cambiar el código ahora»** si el enlace se ha compartido fuera de la fiesta.
- Además: se pide a los buscadores que no indexen nada (`robots.txt`, `X-Robots-Tag`, `noindex`), la página no se puede meter en otras webs, no se guarda registro de quién entra, y cada móvil tiene un límite de peticiones por minuto. No se pide ningún dato: solo el nombre con el que se apunta cada uno. Cloudflare transporta la conexión (como cualquier proveedor de internet).
- Por internet no hace falta tocar el firewall de Windows (la conexión sale del equipo); el aviso del firewall solo aparece si se usa solo la wifi.

### Accesible con teclado y lector de pantalla (0.19.1)
- **Foco visible**: al moverte con Tab, el botón, la lista o el control que tiene el foco se marca con un borde rosa (antes no se veía dónde estabas).
- **Nombres para el lector de pantalla** (NVDA, Narrador): los deslizadores de volumen, los botones −/+ de tono y velocidad, M/S del mezclador, los colores y las listas desplegables que no tenían etiqueta ahora dicen qué son («Volumen de Voz», «Subir medio tono», «Silenciar Voz»…).
- **Barra de posición con teclado**: con las flechas, RePág/AvPág, Inicio y Fin también salta la canción (antes solo con el ratón).
- **Contraste**: el rosa de los botones principales (Reproducir, Añadir a la cola…) es un poco más oscuro para que el texto blanco se lea bien (4,8:1).
- **Página del móvil**: pestañas Buscar/Cola con flechas, la cola ya no le quita el foco a «Quitar» cada 4 segundos, se anuncia cuántas canciones encuentra la búsqueda, y los campos y el rosa de los botones tienen más contraste.

### Pendientes de la auditoría (0.19.2)
- **Memoria de la GPU**: antes de cada trabajo se mira cuánta memoria queda en la tarjeta. Si no llega, se sueltan los modelos del otro paso (los de la letra antes de separar, y al revés), para que Windows no los pase a la RAM y todo vaya lento. `herramientas/medir_vram.py` mide en el portátil si hace falta.
- **Pausa mientras se canta** (Ajustes > Separación, activado): con la pantalla de karaoke abierta la cola espera; una letra a medias se para y vuelve la primera a la cola. Así analizar no provoca cortes en el sonido.
- **Correcciones a mano**: las palabras que corriges en el editor de tiempos se respetan al «Volver a sincronizar la letra» (si el texto no ha cambiado).
- **Una sola ventana**: abrir la app otra vez trae al frente la que ya está abierta.
- **Más fluida**: un cambio de estado de una canción actualiza solo su fila de la tabla; el alineado de la letra pasa la voz a la GPU en grupos de 4 trozos.
- **Instalador con versiones fijas** (`packaging/constraints.txt`): un instalador nuevo no puede traer otra versión de una librería sin cambiarla a mano.

### Interfaz rediseñada (0.20)
- Un solo menú (Biblioteca, Turnos, Preparación, Ajustes) en lugar de tres a la vez; desaparece el panel de la derecha y «Cola» ya no significa dos cosas.
- La biblioteca es una sola lista con filtro, en vez de las páginas «Por analizar» y «Analizadas». «Analizar» pasa a llamarse **Preparar**.
- El QR de los móviles, la música entre turnos y los cantantes están en **Turnos**, a la vista mientras se canta. Sus opciones finas siguen en Ajustes > Opciones de la fiesta.
- Menú rápido del **Micro** en la barra de abajo. Se mantiene todo lo de accesibilidad de la 0.19.1 (foco visible, nombres para el lector de pantalla, contraste).

### La letra ya no se sale de la GPU (0.20.1)
- Medido en la RTX 5060 de 8 GB: el repaso de la letra con Whisper large-v3 llenaba la GPU y Windows lo pasaba a la RAM; una letra tardaba más de 20 min. Ahora PyTorch tiene un límite (88 % de la GPU): si algo no cabe, se sueltan los modelos de separar y Whisper trabaja con menos trozos a la vez. Esa letra baja a 2 min; 3 canciones completas en 10,6 min sin tocar la RAM.
- La cola se guarda de una en una (en Windows dos guardados a la vez daban «WinError 32»).

### Reintento sin memoria que funciona también al separar (0.20.2)
- Si Demucs se queda sin memoria en la GPU, ahora sí se sueltan los modelos y se repite la separación (antes la canción quedaba con error).
- Tras un fallo de memoria, la siguiente canción vuelve a usar el tamaño de lote normal en Whisper y en el alineado (antes se quedaba lento toda la sesión).

### Separar más rápido (0.20.3)
- **RoFormer** (la voz) pasa cada trozo de audio 2 veces en vez de 8: unas **3,6 veces más rápido**. Medido el 03-12 en la RTX 5060 con 12 canciones de JamendoLyrics: la letra se sincroniza igual o algo mejor (93,5 % de palabras a menos de 0,3 s, antes 92,6 %), y a oído la voz suena igual o mejor.
- **Demucs** (coros, batería, bajo y otros) trabaja en media precisión: 1,26 veces más rápido y 1-2 GB menos de memoria de la GPU, con el mismo resultado.
- En una canción de 4 minutos, separar pasa de unos 2,5 min a menos de 1 min. Herramientas para repetir las medidas: `herramientas/medir_roformer.py`, `medir_demucs.py` y `medir_letra.py --rapida 2`.

### Letra sin tiempos más precisa (0.20.4)
- **Whisper por frases**: escucha cada trozo de voz (menos de 28 s) por separado. Antes juntaba la canción en frases de hasta 3 minutos y sus tiempos se desviaban hasta 75 s; ahora quedan a menos de 1 s. Afecta a todo lo que usa Whisper: comprobar la letra, corregir un LRC desplazado y transcribir.
- **Letra sin tiempos por línea** (pegada o encontrada sin LRC): aunque ya encaje con la voz, Whisper dice más o menos dónde va cada línea para que un estribillo o un «ooh» no salte a otra repetición. Las líneas que Whisper no reconoce bien van libres entre sus vecinas, y si Whisper entiende menos del 30 % de la letra no se usa. Tarda unos segundos más.
- La guía de Whisper solo se queda si la letra encaja mejor con la voz; si no, se queda la colocada sin guía.
- **Inglés con su propio modelo de alineado** (antes MMS): menos palabras muy lejos de su sitio y la letra correcta destaca más al elegir entre varias. MMS sigue para los idiomas con letras latinas sin modelo propio, y en Ajustes se puede elegir.
- Medido el 04-12 (`herramientas/probar_texto.py` y `medir_letra.py`): con 16 canciones UltraStar, palabras a menos de 0,3 s 81,5 % → 83,2 % y a más de 2 s 15,0 % → 12,4 % (Villancico 76 → 96 %, Let It Be 86 → 98 %, Sweet Child 63 → 81 %). JamendoLyrics, solo texto: 93,1 % → 92,9 % con la mitad de error medio (0,70 → 0,38 s); con LRC 93,5 % → 93,8 %. Otras 4 canciones de examen siguen al 98,8 %.

### Pedir canciones que no están (0.22)
- Se enciende en **Ajustes > Modo fiesta > «Los invitados pueden pedir canciones que no están en la biblioteca»** (apagado de serie). En el móvil aparece un formulario con título y artista, y cada invitado ve cómo van las suyas. Hasta 3 a la vez por móvil y 50 en total.
- Las peticiones salen en **Turnos > Canciones pedidas que no están**. **No se busca ni se descarga nada hasta que marcas una o varias y pulsas «Descargar»**. También se pueden rechazar, corregir (si el título está mal escrito) o añadir una a mano.
- La descarga la hace [slskd](https://github.com/slskd/slskd) 0.26.2 (AGPL-3.0, sin modificar, en `herramientas/slskd`), un cliente de Soulseek que la app abre como programa aparte solo cuando hace falta y cierra a los 5 minutos sin trabajo. Solo escucha en este equipo, con una clave nueva cada vez. Solo comparte la carpeta que elijas en Ajustes > Modo fiesta (de serie, ninguna; nunca la biblioteca), con 2 envíos a la vez y 500 KB/s como mucho; si compartes, sigue abierto hasta que cierres la app. La app elige un MP3 o FLAC con ese título y artista, evita directos y versiones, y si alguien no lo envía prueba con otra persona (hasta 5).
- Necesita **una cuenta de Soulseek solo para el karaoke**: con la misma que uses en otro programa se desconectan entre sí. Se guarda cifrada por Windows, fuera de los ajustes. Las [normas de Soulseek](https://www.slsknet.org/news/node/681) no admiten programas automáticos (pueden cerrar la cuenta) y piden compartir y descargar solo lo que tengas permiso para usar.
- Al bajar, la canción se importa, se prepara la primera de la cola y el invitado entra solo en los turnos. Con la pantalla de karaoke abierta se prepara **en los descansos entre turnos**, sin quitar la pausa mientras se canta.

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
