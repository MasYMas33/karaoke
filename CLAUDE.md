# Karaoke IA

App de Windows (Python + PySide6) que separa pistas y sincroniza letras con IA local.
Se habla con el dueño del proyecto en español.

## Pruebas

- En el PC: `.venv\Scripts\python -m pytest -q tests`
- En Linux: `QT_QPA_PLATFORM=offscreen python -m pytest -q tests` (dependencias como en `.github/workflows/windows.yml`)

## Publicar (cuidado)

- Cualquier push a `publicar` o `main` (también al fusionar un PR) crea o sobrescribe la Release de `karaoke_app.__version__` y la marca como la última. Los usuarios se actualizan solos.
- La rama al día es `publicar`. `main` está muy atrasada: no fusionar nada en ella sin ponerla antes al día.
- Los cambios salen de `publicar` y vuelven por PR. Fusionar solo con el OK del dueño. Para publicar, usar `/publicar-version`.

## Reglas del proyecto

- Prioridades: buena separación, letra bien sincronizada y rapidez.
- Versionado `0.Y.Z`: Y para un módulo nuevo completo, Z para ajustes y correcciones.
- Nada que el usuario tenga que instalar aparte: todo va en el instalador o lo descarga la app.
- No medir rendimiento en el portátil si no está enchufado a máxima potencia.
