# Karaoke IA – notas para Claude

App de karaoke para Windows (Python + PySide6) que separa pistas y sincroniza la letra con IA local.
Código en `karaoke_app/`, pruebas en `tests/` (`python -m pytest -q tests`), instalador en `packaging/`.
Textos, comentarios y mensajes a Mario en español.

## Reparto del trabajo entre modelos

- **Opus (el hilo principal)**: hace el plan, divide el trabajo en tareas pequeñas, revisa todo el
  código al terminar, arregla él mismo lo que falle, ejecuta la batería de pruebas completa, sube la
  versión, hace commit/PR y habla con Mario.
- **Sonnet → subagente `programador`** (`.claude/agents/programador.md`): escribe el código y las
  pruebas de cada tarea del plan, una tarea por llamada. No hace commit ni cambia la versión.
- **Haiku → subagente `buscador`** (`.claude/agents/buscador.md`): busca archivos y código, lee
  páginas web y consulta documentación. Solo lectura.

Flujo de cada cambio: Opus planifica → `buscador` reúne lo que haga falta → `programador` implementa
cada tarea → Opus revisa el diff, corrige y prueba → Opus entrega.
Si el `programador` falla dos veces en la misma tarea, Opus la hace él mismo.
