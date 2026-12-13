# rotom-desktop-pet — una mascota de escritorio para Claude Code

Una ventanita siempre visible en Windows con una mascota animada (un Rotom) que **reacciona a lo que
hace Claude Code**: trabaja mientras Claude trabaja, se pone amarilla cuando termina, pregunta cuando
Claude necesita algo, enseña el último mensaje en un bocadillo y muestra una **barra de progreso** de
las tareas largas.

Todo es local: sin red, sin llamadas a modelos, **sin gastar tokens**.

> Proyecto de fans sin relación con Nintendo, Game Freak ni The Pokémon Company. Rotom y Pokémon
> son marcas de sus dueños. **Este repositorio no incluye ningún sprite**: pon los tuyos (ver
> «Sprites»).

## Qué hace

- **Estados**, uno por animación:
  - `idle`: en reposo.
  - `working`: chispas mientras Claude trabaja (al enviar un mensaje).
  - `done`: contento y **teñido de amarillo** al terminar; sigue amarillo hasta tu siguiente mensaje
    en esa sesión. El tinte se calcula en código, los GIF no se tocan. Si hay tareas en segundo plano,
    no se tiñe.
  - `ask`: interrogante cuando Claude te pregunta algo o necesita permiso; hasta que haces clic.
- **Bocadillo** encima: el último mensaje de Claude (o la pregunta). Los avances intermedios llevan
  un `●`. Se oculta a los 15 s sin novedades, con un fundido de 1,5 s; un clic lo cierra.
- **Número en la pantalla de Rotom**: tareas en segundo plano de Claude Code (estimación).
- **Barra de progreso** bajo la mascota: la lista de pasos de la sesión que sigue (`3/5 · 50%`, en
  verde al terminar) o, si no hay, el trabajo en segundo plano más reciente. Ver «Barra de progreso».
- **Varias sesiones**: sigue la más reciente; un clic en Rotom pasa a la siguiente.
- **Poké Ball**: sale de una al arrancar y vuelve a ella al cerrarse (dibujada en código).
- Arranca sola con Claude Code y se cierra ~10 s después de que Claude se cierre. Solo puede haber
  una copia.

Controles: arrastrar para moverla (recuerda la posición) · clic en Rotom: siguiente sesión ·
clic en el bocadillo: ocultarlo · clic derecho: menú para cambiar de mascota o cerrar · Esc: cerrar.

## Instalar

Requisitos: Windows, Python 3.12+ con Tk, y `pip install pillow` (`numpy` e `imageio-ffmpeg` solo
para convertir sprites).

1. Copia los ficheros a `~/.claude/rotom/` (`%USERPROFILE%\.claude\rotom`).
2. Pon tus sprites en `~/Pictures/Rotom/` (ver «Sprites»).
3. Añade los hooks de [`examples/settings.hooks.json`](examples/settings.hooks.json) a
   `~/.claude/settings.json` **mezclándolos** con lo que ya tengas (no lo sobrescribas) y cambia
   `~` por la ruta completa de tu carpeta de usuario.
4. Abre una sesión nueva de Claude Code: `SessionStart` arranca la mascota.

Arrancarla a mano (también sirve para reiniciarla: cierra la copia anterior):

```powershell
Start-Process -FilePath 'pythonw.exe' -ArgumentList "`"$env:USERPROFILE/.claude/rotom/rotom_pet.py`"" -WindowStyle Hidden
```

## Cómo funciona

| Fichero | Qué hace |
|---|---|
| `rotom_pet.py` | La mascota (ventana Tk transparente). |
| `rotom_event.py` | Lo llaman los hooks de Claude Code; escribe `state.json` con el estado de cada sesión. No imprime nada nunca (la salida de un hook entra en el contexto de Claude) y siempre devuelve 0. |
| `rotom_ensure.pyw` | Hook `SessionStart`: arranca la mascota si no hay ninguna escuchando en el puerto 47613. Nunca reinicia una que ya corre. |
| `webm_to_gif.py` | Convierte `rotom_<estado>.webm` en GIF transparentes (quita el fondo negro, el halo y las motas). |
| `prototype_v2/` | Sprites 2.0: bucles suaves a 36 fps y transiciones entre estados ([README](prototype_v2/README.md)). |

- **Hooks**: `UserPromptSubmit` → `working`, `Stop` → `done`, `Notification` y `PreToolUse` de
  `AskUserQuestion` → `ask`, `PostToolUse` → `update` (lee del transcript el último texto de Claude
  para el bocadillo), `SessionStart` → arrancar.
- **`state.json`**: `{"sessions": {"<id>": {"state", "message", "project", "ts"}}, "ts"}`. Guarda
  las 20 sesiones más recientes; mensajes en una línea y cortados a 150 caracteres; escrito de forma
  atómica (`.tmp` + `os.replace`).
- **Una sola copia**: al arrancar cierra cualquier otro `rotom_pet.py` y ocupa el puerto
  `127.0.0.1:47613` como cerrojo; un hilo atiende las sondas para que el puerto no se sature.
- **Cierre con Claude**: un hilo mira la tabla de procesos cada 5 s (ctypes, ~8 ms); tras dos
  comprobaciones sin `claude.exe`, la mascota se despide con la Poké Ball.
- **Número de tareas**: procesos hijos de `claude.exe` menos los servidores MCP. Es una estimación
  (incluye las consolas que Claude deja abiertas).
- **Transparencia real**: en Windows la ventana es *layered* con alfa por píxel
  (`UpdateLayeredWindow`): sprite, bocadillo, número y barra se componen con Pillow, así los bordes
  suaves se funden con el escritorio y los clics atraviesan las zonas transparentes. Si no se puede
  (o con `ROTOM_LAYERED=0`) usa el modo antiguo de color clave `#010101`, en el que los bordes
  semitransparentes salen oscuros.
- Errores en `pet.log` (con `pythonw` no hay consola). Cerrar desde fuera: crear `close.request`.

## Barra de progreso

Se alimenta de `~/.claude/progreso/`, la misma carpeta que usa el mod de Claude Code
[claude-progress-bar](https://github.com/eroslily/claude-progress-bar):

- `plan-<session_id>.json`: lo escribe el mod con la lista de pasos de cada sesión
  (`{paso, total, pct, done, …}`). Rotom enseña el de la sesión que está siguiendo: `3/5 · 50%`
  en amarillo, y `Terminado · 5 pasos` en verde hasta tu siguiente mensaje.
- Cualquier otro `*.json` (`{label, pct, detail, done, at}`): trabajos en segundo plano. Si la sesión
  no tiene tarea, Rotom enseña el trabajo en marcha más reciente; uno terminado se ve 2 min y uno sin
  cambios en 30 min se ignora.
- Se lee cada segundo y solo se redibuja cuando cambia; se oculta durante la animación de la Poké Ball
  y cuando no hay nada que mostrar. Constantes `PROGRESS_*` al principio de `rotom_pet.py`.

Sin el mod, la barra solo aparece con trabajos en segundo plano.

## Sprites

No se incluyen.

**Elegir mascota:** clic derecho sobre ella abre un menú con Rotom y cada paquete instalado en
`~/.claude/rotom/packs/<nombre>/`; al elegir uno, la actual se mete en la Poké Ball y sale la
nueva. La elección se guarda en `~/.claude/rotom/pet.json` y se mantiene al reiniciar. Para añadir
una mascota, copia su carpeta `pack` ahí:

```powershell
Copy-Item -Recurse "ruta\a\output\nexo\pack" "$env:USERPROFILE\.claude\rotom\packs\nexo"
```

La mascota lee:

- **Paquete de sprites** en `~/.claude/rotom/packs/<nombre>/`, o en la carpeta antigua
  `~/.claude/rotom/pack/` (o la de la variable `ROTOM_PACK`, que manda al arrancar): un
  `pack.json` con un bucle por estado (`idle`, `working`, `done`, `ask`), transiciones `a>b` y
  `frame_ms`. Admite WebP animado con transparencia suave. Lo genera
  [comfy-pet-animator](https://github.com/eroslily/comfy-pet-animator) con tu ComfyUI. Opciones en
  `"pet"`: `tint_done` (teñir de amarillo al terminar), `show_count` (enseñar el número de tareas),
  `screen_x` y `screen_y_below_head` (dónde va ese número). Si el paquete está roto se anota en `pet.log` y se usan los de abajo.
- `~/Pictures/Rotom/rotom_idle.gif`, `rotom_working.gif`, `rotom_happy.gif`, `rotom_asking.gif`
  (256×256, fondo transparente). Los de la versión 1.
- `prototype_v2/out/rotom_<idle|working|happy|asking>_v2.gif` y `prototype_v2/out/transitions/<a>_to_<b>.gif`:
  los de la versión 2, que se usan si están todos; si falta alguno vuelve a los de la versión 1.

Se generan a partir de clips `~/Pictures/Rotom/rotom_<estado>.webm` con fondo negro:
`python webm_to_gif.py` (versión 1) y `python prototype_v2/make_v2.py` (versión 2). Cualquier
personaje sirve: la mascota mide la cabeza en cada fotograma para colocar el bocadillo.

## Historial

- **Primera versión**: ventana Tk siempre encima con fondo transparente, cuatro estados con sus GIF,
  hooks de Claude Code y `state.json`.
- **Bocadillo**: último mensaje de Claude, tema oscuro, se mueve con la cabeza, fundido al ocultarse,
  avances intermedios con `●` (`PostToolUse`).
- **Varias sesiones**: sigue la más reciente; clic para cambiar.
- **Amarillo al terminar**: tinte calculado en código con una rampa de tres colores; no se tiñe
  mientras haya tareas en segundo plano.
- **Poké Ball** de entrada y salida con energía y destello, todo dibujado en código.
- **Número de tareas** en la pantalla de Rotom; **cierre automático** cuando se cierra Claude;
  **una sola copia** con cerrojo de puerto.
- **Sprites 2.0**: bucles interpolados a 36 fps y transiciones con puente de movimiento entre estados.
- **Barra de progreso** (diciembre de 2026): integrada con el mod `progreso-tareas`; prefiere los
  trabajos en marcha a los terminados.

## Licencia

Código: MIT ([LICENSE](LICENSE)). No incluye ni licencia ningún sprite ni personaje.
