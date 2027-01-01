---
name: publicar-version
description: Publicar una versión nueva de Karaoke IA (subir número, probar, pedir OK, fusionar y comprobar)
disable-model-invocation: true
---

1. Comprueba que la rama sale de `origin/publicar` (`git fetch origin publicar`) y lleva sus últimos cambios.
2. Sube `__version__` en `karaoke_app/__init__.py`, por encima de la última Release (`0.Y.Z`: Y módulo nuevo, Z ajuste o corrección). Actualiza el título y el apartado del README.
3. Pasa las pruebas (`python -m pytest -q tests`). Si fallan, para.
4. Abre o actualiza el PR hacia `publicar` y espera a que pase en GitHub (pruebas e instalador).
5. Pide el OK al dueño, diciendo versión y cambios. **No sigas sin un sí explícito.**
6. Fusiona el PR. Espera al workflow y comprueba que la Release `vX.Y.Z` existe y lleva el `.exe`.
7. Si estás en su PC o conectado a él, copia el código e instalador a su carpeta de la app.
8. Anuncia: `Versión vX.Y.Z · Módulo/Parte · Nuevo módulo | Mejora | Corrección`, y un resumen de 2 o 3 puntos.
