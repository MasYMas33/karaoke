# Afinado del alineador de letras: resultados (04-05/12/2026)

Medida: % de palabras cuyo inicio cae a menos de 0,3 s del UltraStar original, con el mismo
proceso que la app (voz separada con RoFormer + Demucs, `karaoke_app.alignment`), cambiando solo
el modelo wav2vec2. Las canciones de examen nunca se usan para entrenar.

## Inglés (15 canciones de examen, 5140 palabras)

| Modelo | Cambio | < 0,3 s |
|---|---|---|
| base | facebook/wav2vec2-base-960h | 89,4 % |
| ft | mezcla, trozos de 12 s | 91,1 % |
| exp1 | LR 1e-5, 5 épocas | 90,7 % |
| exp2 | 6 primeras capas congeladas | 89,9 % |
| exp3 | trozos de 8 s, PAD 0,15 | 91,4 % |
| exp5 | umbral de desfase 0,15 s | 90,9 % |
| **exp4** | **voz separada + trozos de 8 s** | **92,4 %** |
| exp6 | exp4 con LR 5e-5 | 91,5 % |
| exp7 | exp4 con 5 épocas | 91,8 % |
| exp8 | exp4 con trozos de 6 s | 91,6 % |
| **exp4b** | **repetición exacta de exp4** | **93,0 %** |

- Receta ganadora: entrenar sobre la **voz separada** (como la usa la app), trozos de 8 s, PAD 0,15 s,
  LR 3e-5, 3 épocas, codificador de rasgos congelado, fp16.
- Entre dos entrenamientos iguales hay ~0,6 puntos de ruido: con 15 canciones de examen no se
  distinguen ajustes más finos. exp7 y exp8 reducen los errores grandes (error medio ~265 ms frente a 299).
- Mejor modelo: `modelo_letra_exp4b` (mediana 53 ms; Lady Gaga - Just Dance 51,9 → 69,1 %).

## Español (14 canciones de examen, 3968 palabras)

Base: `jonatasgrosman/wav2vec2-large-xlsr-53-spanish` (cabe en 8 GB), etiquetas con su propio
vocabulario (tildes y ñ).

| Modelo | Datos | < 0,3 s | Mediana | Error medio |
|---|---|---|---|---|
| base | – | 69,4 % | 119 ms | 4,6 s |
| **es1** | 51 canciones | **77,1 %** | 96 ms | 1,2 s |
| es2 | 107 canciones | 76,9 % | 98 ms | 1,85 s |

- Doblar los datos no mejoró el total (empate dentro del ruido); se recomienda `modelo_letra_es1`.
- El filtro de desfase por correlación de onsets sobre la mezcla descartaba mal. Medir el desfase
  alineando la voz separada con el modelo base y exigir que los tres tercios de la canción coincidan
  (±60 ms) recuperó 56 de 83 canciones (25 de ellas ya tenían menos de 0,1 s de desfase).
- Examen con problemas: Aserejé no tiene audio, y el UltraStar de Corazón partío va ~2,3 s desfasado
  (y en menor medida Bamboléo y Cannabis). Por eso el número real es algo mejor.

## Pendiente (semana del 7-12)

- Listas 7 (60 canciones de examen en español, 38 descargadas) y 8 (150 para entrenar, 140 con audio):
  filtrarlas con el alineador, entrenar es3 y medir en el examen ampliado.
- Integrar `modelo_letra_exp4b` (inglés) y `modelo_letra_es1` (español) en la app: versión nueva,
  con OK de Mario antes de publicar.
- Los modelos (~0,4-1,2 GB) y las canciones están solo en el PC (`canciones_entrenar_IA`), no en git.
