# Plan · Del material en bruto al episodio y los shorts

Documento de trabajo. Si se corta la sesión, otra puede seguir desde aquí: primero la tabla de estado,
después los contratos. Los contratos mandan. Quien necesite cambiar uno lo anota en «Cambios de contrato».

## Estado

| Fase | Parte | Estado |
|---|---|---|
| 0 | Puntos de extensión: historial, eventos y archivos del proyecto | Hecho |
| 1 | A · Importación y sincronía | Hecho |
| 1 | B · Pausas | Hecho |
| 1 | C · IA de Podcast | Hecho |
| 1 | D · Motor de shorts | Hecho |
| 1 | E · Vista con cortes y exportación | Hecho |
| 1 | H · Quién sale en cada cámara | Hecho |
| 1 | Cierre: 701 pruebas y seis ensayos de la app, en una copia limpia | Hecho |
| 2 | F · Flujo automático | Hecho |
| 2 | G · Revisión | Hecho |
| 2 | S · Ventana de shorts | Hecho |
| 2 | Cierre: 773 pruebas y seis ensayos de la app con todo unido | Hecho |
| 3 | Ensayo de principio a fin (`tools/smoke_episode_ui.py`, `tools/fake_ai.py`) | Hecho |
| 4 | Revisores independientes, ronda 1: tiempos, shorts, datos y uso real | Hecha: más de 40 fallos |
| 4 | Correcciones de la ronda 1, en ocho áreas con dueño único por archivo y otro agente que repite cada fallo. Cierre sobre 5ca994d: 951 pruebas, seis ensayos y el episodio entero con 1231 comprobaciones | Hecho |
| 4 | Ronda 2 sobre el resultado, y las que hagan falta hasta que una salga limpia | Hecha: 29 fallos, 5 graves, todos corregidos, y 17 más que salieron al comprobarlos |
| 4 | Ronda 3, sobre el resultado | Hecha: 16 fallos, 2 graves. Todos corregidos, y 10 más que salieron al comprobarlos. Cierre sobre 6e030a5 con 1069 pruebas |
| 4 | Ronda 4, sobre lo cambiado desde la 3 | Hecha: 15 fallos, 3 graves. Todos corregidos. Con todo unido: 1086 pruebas, seis ensayos y el episodio con 1435 comprobaciones |
| 4 | Importación en Premiere 2027, con medios inventados: cortes, cámaras, tamaños y shorts en 9:16, exactos al fotograma. Salió que se perdía el canal derecho de un micro estéreo y la segunda voz de un video de OBS | Hecha y corregida |
| 4 | Ronda 5: lo cambiado desde la 4, proyectos de la 0.6.0, otros materiales y cierres bruscos | Hecha: 15 fallos, 1 grave (un video con una persona en cada pista solo transcribía a la primera). Todos corregidos, y 3 más que salieron al comprobarlos |
| 4 | Ronda 6, sobre el resultado: lo cambiado, tiempos y audio, datos y deshacer, y uso real | Hecha: 18 fallos, 4 graves, todos en recorridos poco comunes (un video con voces por pista importado antes, un video recortado sin recodificar, volver a transcribir con Claude y añadir los micros después de transcribir con las cámaras). Todos corregidos, y 5 más que salieron al comprobarlos |
| 4 | Ronda 7: el recorrido normal entero, lo cambiado en la 6 y los datos | Hecha: 7 fallos, ninguno grave, y 2 más que salieron al comprobarlos. Todos corregidos. El recorrido normal salió limpio en los tres ritmos, así que se cierra la fase |
| 5 | Episodio real en copia aislada, con la IA simulada: de importar a los shorts sin errores, cerrando a mitad sin repetir nada, y la vista, el XML y el video coinciden. Guía y README | Hecho |
| 6 | Primera versión: commit, push y release | Hecha: `macos-v0.7.0`. Cierre con 1138 pruebas, seis ensayos y el episodio con 1466 comprobaciones |
| 7 | MCP, avisos y agente orquestador | Escrito entero en la rama `mcp-agente`, con IA simulada. Unido en `version-final` |
| 8 | Whisper en la GPU del Mac y optimización, en un clon aparte | Unido en `version-final` |
| 9 | Interfaz ordenada y auditoría de toda la app | Hecha por áreas: 73 fallos corregidos. La revisión de cierre encontró 21 más, 3 graves, y 6 al comprobarlos, 2 graves. Todos corregidos y unidos. Falta repetir sobre esta unión la batería, los siete ensayos, el episodio completo y el del agente |
| 10 | Versión final: commit, push y release | Pendiente. Será la 0.8.0: unir `version-final` a `macos`, subir la versión, empaquetar, probar desde el ZIP y publicar |

## Límites conocidos de la primera versión

- La primera palabra tras una pausa larga puede quedar antes de ella, donde la puso Whisper.
- Donde dos voces se pisan, el corte cede y puede quedar un resto de la palabra quitada.
- Un micro cuyo reloj se separa se avisa y no se corrige. Una mezcla de la grabadora con niveles muy cambiantes, o retrasada
  una fracción de muestra, no se detecta.
- La app no sabe a cuántos fotogramas va la secuencia de Premiere: fuera del JSON quedan los recortes de menos de dos a la
  velocidad más lenta que admite el panel, unos 83 ms.
- Silenciar una pista (M/S) no afecta a las exportaciones.
- La copia exacta por bloques falla con un MKV con fotogramas B. No publica nada y pide elegir otro formato.
- Al mezclar una cámara HDR (HLG) con una normal, el vídeo no convierte el color de ninguna.
- Un clip con cámara elegida a mano que solo cubre una parte se ve en negro ahí en el monitor. El XML pone la otra cámara.
- Quien solo se oye por una cámara, con micros sueltos, no suena en «para compartir» hasta marcar VOZ y procesar.
- Con dos cámaras y sin micros, el XML lleva activo el sonido de las dos. Con un video de OBS, también el de la mezcla y el de las
  pistas que ya lleva.
- Quién habla en cada pista de un video se decide con umbrales medidos con voces sintéticas. Con un juego bastante más alto que la
  voz dentro de la mezcla, esa voz puede transcribirse dos veces: se quita **VOZ** a una de las pistas.
- Un micro que se apaga y vuelve, o que acaba en un siseo fuerte, no se avisa.
- Al copiar los originales a un disco exFAT cambia su fecha, y «Solo lo que cambió» transcribe otra vez.
- Con las corbatas en las pistas 3 y 4 de una cámara y su micro interno en la 1 y la 2, se transcribe el interno.
- Un video recortado sin recodificar, cuya imagen empieza después que su sonido, sale a su hora en la app y en el video. En Premiere no
  está comprobado.
- Tras volver a transcribir, los borradores de antes siguen en el disco, pero no salen en Borradores.
- En un short, un clip desactivado se quita al cerrarlo. La app lo avisa.
- Un borrador hecho el 27-12 con una versión de desarrollo puede pedir una propuesta nueva. La 0.6.0 no se ve afectada.

## Reglas para todos

- **Tiempos en segundos de Fuente**, salvo que el nombre diga «programa». El programa es lo que queda
  al quitar los cortes, pegado.
- `views/trims.json` es la única lista de cortes aplicados. La vista con cortes, las cámaras, el XML y los
  shorts se calculan desde ahí. Nada automático lo escribe: solo una acción del usuario.
- Un borrador pendiente es una propuesta. El **programa en revisión** es `trims.json` con el borrador y los
  ajustes del usuario encima. Es lo que muestran «Con cortes» y las cámaras mientras hay borrador.
- La IA nunca escribe segundos. Señala palabras, pausas (`P014`) o tramos, y la app calcula.
- Mandan siempre las zonas protegidas, los cortes a mano y los desactivados.
- Los índices de palabra son la posición, desde 1, en `premiere_json.words(master)`. Ese orden no cambia.
- Los proyectos y borradores anteriores se abren y se aplican igual que antes.
- Sin nombres, textos ni datos de ningún episodio real en código, pruebas, documentos o commits.
- La interfaz y sus mensajes van en español, breves, y dicen qué hacer. No se rediseña nada de lo que hay.
- Ritmo: `calm`, `balanced`, `lively` (Tranquilo, Normal, Ágil), los mismos nombres que en las cámaras.
- Cada agente escribe solo en sus archivos. Si necesita algo de otro, lo dice en su informe.
- Los agentes no hacen commits, ni `git stash`, `checkout` o `reset`. Los commits los hace la orquestadora.

## Puntos de extensión (fase 0)

- `LayersController.register(doc_id, read, restore)`: un documento propio entra en deshacer y rehacer.
  `transact(label, [doc_id], fn)` registra el cambio. Documentos nuevos: `draft`, `shorts`.
- `workspace.listeners[prefijo] = función`: atiende en Tk los eventos cuyo `tipo` empieza por `prefijo:`.
  Prefijos nuevos: `flow`, `shorts`, `cameras`.
- `project_store.EDIT_FILES` incluye `views/draft-edits.json` y `views/shorts.json`.
- `editorial_io.make_folder(path, mode=0o777)`: quien cree una carpeta del proyecto la usa en vez de `mkdir`. Si el proyecto
  abierto ya no está en su sitio, lanza `FileNotFoundError` en vez de recrearlo a medias. `atomic_write_*` ya pasan por ella.
- `editorial_io.keep_aside(path)`: copia un archivo ilegible como `<nombre>-dañado-<fecha>` antes de escribir otro en su sitio.
- Atributos nuevos del workspace (los crea F): `w.program` (E), `w.shorts` (S), `w.flow` (F).

## Contratos de la fase 1

### A · Importación y sincronía
Archivos: `sequence_ui.py`, `cameras_ui.py`, `media_sequence.py`, `voice_sync.py`, y sus pruebas.

- `media_sequence.collect(paths, existing=(), kind=None, cancel=None, *, guides=True)`. Si hay audio en un
  archivo sin video, el sonido de los archivos con video es solo guía: no se añade como pista. Sin audios
  sueltos se comporta como antes. Los micros quedan con `voice=True`, y con `focus=True` si hay dos o más.
- `voice_sync.align_episode(rows, *, keep=(), report=None, cancel=None, log=...) -> (rows, outsiders)`. Ancla en los
  micros antes de transcribir. El micro que empieza antes queda en 0 y todos con escala 1. Otro micro del mismo
  reloj no se mueve respecto a él. Uno de otra grabadora, con un desfase medido y seguro, se coloca con su offset y
  sin cambiar de velocidad. El que no comparte sonido con los demás, como la segunda mitad de una grabación, se
  coloca con una cámara que lo oiga. Las cámaras se ajustan a los micros y pueden empezar en negativo. `outsiders`
  son `{path, label, reason}` y no vuelven en `rows`. De los micros solo se apartan las copias idénticas y la mezcla
  de la grabadora, salvo los de `keep`, que son los que alguien añadió a mano. Una mezcla que la grabadora comprimió o
  ecualizó no se aparta: su fila de `report` lleva `parts`, `[{path, label}]`, las pistas que parece sumar.
- `Sources.import_episode(files)`: una sola operación que recoge, sincroniza, une las cámaras partidas,
  aparta lo ajeno y publica la secuencia, con `program` igual a la duración de los micros.
  `state["operation"] == "episode"`, `state["sync"]`, `state["outsiders"]`. Sirve en un proyecto vacío y
  también con pistas ya importadas y sin transcribir.
- `Sources.on_ready = None | función(state)`, llamada al terminar `finish()`.
- `media_sequence` y `Sources` no abren diálogos en esta operación, salvo elegir la carpeta del proyecto.

### B · Pausas
Archivos: `pause_analysis.py` (nuevo), `editorial_trims.py`, y sus pruebas.

- `measure(master, audio, *, pace="balanced", cancel=None, progress=None, log=None) -> dict`.
  `audio` es `{track_id: ruta}` de `tracks/<id>/audio.flac`, el original de cada micro.
- Devuelve JSON puro:

```
{"schema": "editorial-pauses/1", "pace": "balanced", "measured_at": …,
 "tracks": {"A": {"floor_dbfs": …, "threshold_dbfs": …}},
 "pauses": [{
   "id": "P014", "after": 120, "before": 121,      # palabras vecinas. after=0 al inicio, before=n+1 al final
   "t_ini": …, "t_fin": …, "seconds": 2.8,          # silencio comprobado, sin la cola de la voz
   "kind": "dead" | "doubtful" | "protected",       # aire muerto, dudosa, protegida
   "why": "…",                                      # por qué se clasifica así, en español
   "suggest": "remove" | "tighten" | "keep",
   "cut": {"remove": [a, b] | null, "tighten": [a, b] | null},   # lo que se quitaría en Fuente
   "context": {"previous_voice", "next_voice", "same_voice", "after_question", "after_laugh",
               "before_laugh", "typical_gap", "words_per_second"},
   "sound": {…}}],                                  # picos medidos por micro
 "stats": {"dead": n, "doubtful": n, "protected": n, "seconds": {"dead": …}, "gain": {"calm": …, "balanced": …, "lively": …}}}
```
- `retime(analysis, pace) -> dict`: la misma medición con otro ritmo, sin volver a leer el audio.
- `decide(analysis, answers) -> {id: {"action", "reason", "by": "ai" | "app"}}`. Si la IA no menciona una,
  el aire muerto sigue `suggest` y el resto se conserva. Ignora con aviso los ids desconocidos o repetidos.
- `resolve(pause, action) -> [a, b] | None`. Nunca toca una palabra, una risa ni un sonido medido.
- `key(pause) -> "p120-121"`: identidad estable entre mediciones.
- `load(path, master)` y `save(path, analysis)` en `editorial/views/pauses.json`. Se reutiliza si no han
  cambiado las palabras, las risas ni los audios.
- `editorial_trims.analyze_silences` usa la misma medición de picos y finales de palabra corregidos, sin
  cambiar su contrato.

### C · IA de Podcast
Archivos: `codex_editor.py`, `codex_podcast.py`, `codex_revision.py`, `codex_continuity.py`,
`draft_edits.py` (nuevo), `skills/recortes-podcast/`, y sus pruebas.

- `Request(..., pauses=analysis | None)`. Con pausas, la transcripción las intercala como
  `[P014 2,8 s · dudosa]` y la respuesta añade `pauses: [{id, action, reason}]`. El borrador guarda la
  medición en `draft["pauses"]` y la respuesta en `draft["result"]["pauses"]`. Sin pausas, todo sigue igual.
- `podcast_plan(…, items, *, pauses=None, answers=None, edits=None) -> PodcastPlan`, con dos campos nuevos:
  - `pieces`: los cortes propuestos, uno por uno, ordenados.
    `{"key", "type": "content" | "pause", "numbers", "pause", "title", "reason", "action", "kind", "by",
    "t_ini", "t_fin", "enabled", "edited", "limits": [mín, máx]}`.
    `key` es `w<first>-<last>` o el de la pausa. `limits` es hasta dónde puede arrastrarse sin pisar una
    zona protegida o un corte desactivado.
  - `pauses`: todas, también las conservadas:
    `{"id", "key", "t_ini", "t_fin", "kind", "action", "reason", "by", "seconds", "left"}`.
- `inspect_draft(master, timeline, cuts, draft, edits=None, *, material=None, basis=None)`. Calcula el borrador sobre los
  cortes y zonas de ahora. `basis` es la huella actual: el montaje guardado solo se comprueba si el borrador partió de
  ella. Con `None` se comprueba siempre.
- `draft_edits.py`: ajustes del usuario sobre la propuesta, en `editorial/views/draft-edits.json`.
  `{"schema": "editorial-draft-edits/1", "speech": huella, "revision", "scope"?, "edits": {key: {"t_ini"?, "t_fin"?, "keep"?}},
  "at"?: {key: {"t_ini", "t_fin"}}, "others"?: {scope: edits}, "away"?: {huella: {"scope"?, "edits"?, "at"?, "others"?}}}`. `away` guarda los de otras posiciones
  de los micros, cada uno en su propio reloj y 12 como máximo, y `load` los devuelve cuando vuelve esa huella.
  Funciones: `new(speech)`, `load(path, speech)`, `save(path, doc)`, `with_range(doc, key, a, b)`,
  `with_keep(doc, key, keep)`, `without(doc, key)`. Valen para toda propuesta con esa misma clave. `scope` dice qué
  señalan las claves: cambia al descartar palabras y en la pasada «Silencios» (acaba en `-gaps`). Los ajustes de otro
  ámbito esperan en `others`. `at` son los segundos que señala cada clave: al descartar palabras o volver a transcribir,
  una propuesta nueva recibe los últimos ajustes que señalan lo mismo aunque su número sea otro. Un borde movido a mano no se valida contra risas o palabras, solo contra `limits`.
- Al aplicar: un corte ajustado queda `edited=True`. Uno que el usuario quiso conservar queda como corte
  desactivado, y así protege ese tramo de propuestas futuras. Los cortes de pausa llevan
  `pause={"id", "kind", "action"}` y `editorial_pass` igual que el resto.
- La revisión de continuidad solo recibe empalmes de contenido. Las pausas no se envían como cortes.
- Límite de 1000 recortes activos: primero contenido y decisiones anteriores, después las pausas que más
  tiempo ganan. Lo que no cabe se conserva y se avisa.
- Mínimo de duración: primero contenido. Las pausas que lo romperían se conservan y se avisa.

### D · Motor de shorts
Archivos: `editorial_shorts.py` y `shorts_director.py` (nuevos), `premiere_json.py`, `claude_local.py`,
`skills/recortes-shorts/`, y sus pruebas.

- `editorial_shorts.py`, documento `editorial/views/shorts.json`:

```
{"schema": "editorial-shorts/1", "media": identidad, "duration": …, "revision": n, "next_id": n,
 "program": {"digest", "created_at", "cuts": [[a, b]…], "seconds"},   # copia fija del episodio cortado
 "limits": {"min_seconds", "max_seconds", "minimum", "maximum"}, "vertical": false,
 "request": {"agent", "model", "effort", "instruction"}, "summary": "…", "shortfall": "…",
 "shorts": [{"short_id", "title", "reason", "hook", "tone": "gracioso" | "interesante" | "picante",
             "critique": "…", "score": 0-100, "state": "proposed" | "accepted" | "disabled", "edited",
             "segments": [{"t_ini", "t_fin", "role"}]}]}       # en orden de reproducción
```
- `new_document`, `validate`, `load`, `save` (revisión +1, atómico), `freeze(cuts, duration) -> program`,
  `stale(doc, cuts) -> bool`, `refresh(doc, cuts)` (los shorts tocados quedan avisados, no perdidos).
- `resolve(short, program) -> [(a, b, role)]`: divide en tramos y nunca recupera lo eliminado.
- `montage(short, doc, fingerprint) -> documento editorial-montaje/1` con los tramos seguidos desde cero, y
  `from_montage(short, montage_doc, program) -> short` para guardar lo ajustado en el timeline.
- `shorts_director.DEFAULTS = {"agent": "claude", "model": "claude-opus-5-6", "effort": "high"}`.
- `shorts_director.Request(master, program, zones, limits, instruction, choice).run(ask, cancel, progress)
  -> documento`. Recibe la transcripción del **programa cortado**, numerada de nuevo desde 1, sin nada de lo
  eliminado. Pasadas: explorar muchos candidatos, criticar cada uno a ciegas leyendo solo su texto, corregir
  o descartar, volver a criticar lo corregido, y elegir entre 10 y 15 distintos. Si no hay 10, menos y
  `shortfall` lo explica. `ask(prompt, schema) -> dict` se inyecta, y las pruebas lo simulan.
- `shorts_director.check_choice(catalog, choice) -> (ok, mensaje)`. Si la cuenta no tiene el modelo, lo dice.
- `premiere_json.spoken(master)`: las palabras para subtitular, por micro y en el orden en que se dijeron, con los tiempos
  corregidos. Los índices de `words(master)` no cambian.
- `premiere_json.whole(rows)`: las palabras como se escriben. Whisper da en varios trozos una cifra con punto o coma, una web
  o una palabra con guion. `core.run_whisper` marca con `glued` el que va pegado al anterior y cada uno conserva su número y
  sus tiempos en `words(master)`, porque los cortes dependen de ellos. Solo se juntan en los subtítulos y en lo que se lee.
- `premiere_json.short_captions(master, short, program, *, index=None) -> dict`, esquema `shorts-captions/1`. `index` es
  `spoken(master)`, para no repetirlo en cada short. Cada bloque es de una sola voz. `start` y `end` de cada palabra son
  el segundo de Fuente que suena mientras se ve, y no la hora en que se dijo: en un solape puede salir algo más tarde.
  `short_start` y `short_end` son lo mismo en segundos del short final.
- `premiere_json.shorts_from(master, document) -> podcast-shorts/1`, válido para el panel actual.

### E · Vista con cortes y exportación
Archivos: `program_view.py` (nuevo), `editor_medios.py`, `editorial_montaje.py`, `editorial_montaje_ui.py`,
`timeline_exchange.py`, `podcast_export.py`, y sus pruebas.

- `program_view.ProgramView(workspace)`:
  - `document`: `w.codex.review.proposal` si hay borrador en revisión, o `w.trims`.
  - `cuts`: tupla de intervalos activos unidos de ese documento. La misma tupla mientras no cambie.
  - `on`, `set(on)`, `toggle()`: alterna al instante y sin perder el punto del episodio.
  - `to_program(t)`, `to_source(t)`, `changed()` (rehace el mapa si está activa), `lanes()`, `gesture`.
  - `build(parent)`: el conmutador **Original | Con cortes**.
  - `w.montage.mode` sigue en `source` mientras está activa. Se proyecta con `editor.mapa_tiempo`. Las piezas
    llevan `"program": True`, y el monitor usa en ellas los planos del director igual que el XML.
  - No escribe `montaje.json` ni toca el Montaje del usuario.
- `EditorMedios.source_time(t=None)`: segundo de Fuente de la posición, en cualquier vista.
- `MontageController.open_document(doc, *, key, title, save, history)` y `close_document()`: edita otro
  documento de montaje (un short) con las mismas herramientas, sin tocar el del usuario. `save(doc)` lo
  guarda su dueño e `history` es el documento del historial. `external` es la clave abierta o `None`.
- `timeline_exchange.write_many(path, info, sequences, *, vertical=False, cancel=None)`, con
  `sequences = [{"name", "document", "shots", "marks"}]`: un XML con una secuencia por entrada. Con
  `vertical`, la secuencia es 9:16 y cada clip de video se escala para llenar el alto, centrado.
- `timeline_exchange.write(..., cuts=…)` no cambia para lo que ya existe.
- `timeline_exchange.visible(angles, recorded, fps, default) -> [(inicio, fin, cámara)]`, en fotogramas: qué cámara se ve en
  cada momento. La usan el XML, el render y «Con cortes», así que los tres enseñan lo mismo. Una cámara sin imagen cede
  primero a los planos vecinos y una que acaba de volver espera un segundo, para que no haya destellos.
- **Exportar con recortes** omite un bloque si no le queda ningún tramo de 0,1 s, y lo dice en el registro.

### H · Quién sale en cada cámara
Archivos: `camera_people.py` y `camera_people_ui.py` (nuevos), y sus pruebas.

- `deduce(info, master, *, cancel=None, progress=None, log=None) -> dict`:
  `{"cameras": [[id de voz…]…], "sure": bool, "why": "…", "evidence": [{"camera", "scores": {voz: …}, "margin"}]}`.
  Compara en el Mac el movimiento de la imagen con quién habla, en ratos donde habla una sola persona.
  Usa la boca con `cara.py` si su modelo ya está en el equipo y, si no, el movimiento por zonas. No descarga
  nada. `sure` exige un margen claro y repetido. En la duda, `sure=False`.
- `CameraQuestion(parent, info, voices, guess, on_answer)`: una sola pregunta con una imagen de cada cámara.
  Devuelve `[[id de voz…]…]` o `None` si se cierra.
- Las imágenes se leen en segundo plano y no salen del Mac.

## Contratos de la fase 2

### F · Flujo automático
Archivos: `episode_flow.py` y `episode_flow_ui.py` (nuevos), `automatico_ui.py`, `project_ui.py`,
`project_store.py`, `sequence_retime.py`, `workspace_controls.py`, `keymap.py`, `voice_ui.py`, y sus pruebas.

- `w.flow = Flow(w)`. Botón «Preparar episodio» en la barra del proyecto. Con el proyecto vacío, primero
  pide los archivos. Con pistas ya importadas o ya transcritas, sigue desde lo que falte.
- Pasos: `import`, `sync`, `voices` (quién habla), `transcript`, `pauses`, `proposal`, `cameras`, `review`.
  `voices` y `transcript` son la misma corrida de `editorial_pipeline.run`, y se distinguen por sus eventos.
- Estado en `<proyecto>/AI/flujo.json` (`episode-flow/1`): qué pasos terminaron, con qué huella, opciones,
  archivos apartados, la pregunta pendiente, `looked`, las huellas de las cámaras ya decididas, `kept`, las de los
  archivos que parecían una mezcla y la persona dijo que son otra voz, y `least`, el último mínimo de duración que puso la
  app. Al reabrir el proyecto, ofrece «Continuar».
- `Flow.start(files=None, options=None)`, `cancel()`, `resume()`, `retry()`, `skip_ai()`, `apply()`, `state`,
  `event(event)`, `reset()` y `load()` al cambiar de proyecto.
- Una franja fina bajo la barra del proyecto enseña los pasos, el actual y qué hacer si algo falla.
- Conecta `w.program` (E), `w.shorts` (S), el conmutador Original / Con cortes y la exportación.
- `project_ui.export_timeline`: con un borrador en revisión, ofrece aplicarlo y exportar lo que se ve.
- `sequence_retime.publish_edits` lleva también `draft-edits.json` y `shorts.json` a la sesión nueva.

### G · Revisión
Archivos: `codex_ui.py`, `codex_review_ui.py`, `codex_lane.py`, `voice_review_ui.py`, `angles_control.py`,
`angles_window.py`, `angles_lane.py`, `editorial_layers_ui.py`, `inspector/`, `review_list.py` (nuevo), y sus
pruebas.

- `w.codex.propose(options, *, agent, model, effort, pauses=None, instruction="", on_done)`: pide una propuesta
  sin abrir la ventana, por el mismo camino que `send`. `on_done(draft | None, error | None)` en Tk.
  `w.codex.recheck(draft, on_done, agent=, model=, effort=)` repite solo la revisión de continuidad.
- `w.codex.review.proposal`: el documento de cortes con el borrador y los ajustes, o `None`.
  `w.codex.review.report`: el `PodcastPlan` vigente. `set_range(key, a, b)`, `set_keep(key, keep)`,
  `restore_piece(key)`: ajustan una pieza, con historial (`draft`). `accept(ask=True) -> bool`.
- El carril del borrador pinta cada pieza por separado. Se arrastran sus bordes y se conservan o se quitan.
  Las pausas conservadas se ven y dicen su motivo.
- `review_list.py`: lista **Por revisar** (voces que se pisan o dudosas, cortes propuestos, pausas, cambios de
  cámara). Un clic lleva al punto. Se puede marcar como visto y recorrer con anterior y siguiente.
- Los planos usan `w.program.cuts`. Cada cambio de cortes, borrador, ajustes, voces o cámaras llama a
  `w.program.changed()`.

### S · Ventana de shorts
Archivos: `shorts_ui.py` (nuevo) y sus pruebas.

- `w.shorts = Shorts(w)`: `open()`, `close()`, `reset()`, `load()`, `event(event)`, `available`, `document`.
- Pide los shorts sobre el programa aplicado (`trims.json`). Si hay un borrador sin aplicar, lo dice.
- Elegir agente, modelo y razonamiento, con Opus 5.6 `high` por defecto solo aquí.
- Lista de shorts con título, tono, duración y motivo. Abrir uno lo arma en el timeline con
  `w.montage.open_document`. Aceptar, descartar y ajustar, con historial (`shorts`).
- Avisa si el episodio cambió y ofrece actualizar.
- Exporta a `Exports/Shorts/`: un `.xml` con una secuencia por short, un `.json` de subtítulos por short y el
  `podcast-shorts/1`. `shorts_ui.write_export(folder, document, master, info, cameras=None, *, cancel=None)` devuelve
  `(archivos, avisos, shorts del XML)`, y los archivos aparecen todos a la vez.

## Segunda parte del encargo: la app dirigida por un agente

Empieza cuando la primera parte esté terminada y publicada. El diseño se adelanta mientras tanto.

Qué debe quedar:

1. **Servidor MCP de la app.** Herramientas propias para moverse por todo el timeline y usar los botones
   importantes. Al abrir la app se le puede pedir el trabajo completo a un agente de IA.
2. **Agente orquestador.** Dirige el flujo entero: importa, transcribe, manda a otros agentes a analizar el
   timeline y proponer cortes, revisa lo que entregan, pide correcciones y no sigue hasta estar satisfecho.
   Después pide los shorts, los lee y los audita. Termina al exportar a Premiere los timelines correctos.
3. **Avisos.** El orquestador no espera ocupado. Lanza un trabajo largo y termina su turno. Cuando Whisper, el
   análisis, la propuesta, la revisión o los shorts acaban, fallan o se cancelan, la app lo despierta con un
   aviso y él continúa, hasta el final del flujo.
4. **Silencios.** El corte de partes en silencio también es una tarea de agente: decide, revisa y corrige.
5. **Exigencia.** El orquestador trabaja con criterios de aceptación escritos y deja constancia de por qué
   aceptó o devolvió cada entrega. Las rondas tienen un máximo, y si no llega al nivel lo dice.
6. **Whisper en la GPU.** CTranslate2 no usa la GPU de Apple, así que en el Mac hace falta otro motor. Mismos
   archivos de salida y mismos índices de palabra. La CPU queda como respaldo y la app dice cuál usa.
7. **Cierre.** Interfaz, botones y flujo ordenados, y auditoría de toda la app de principio a fin.

## Decisiones tomadas

1. Los ajustes sobre un corte propuesto van en un documento aparte (`draft-edits.json`). El borrador de la IA
   no se reescribe y las versiones anteriores siguen siendo válidas.
2. Un corte propuesto que el usuario conserva se guarda, al aplicar, como corte desactivado. Es la forma que
   ya tenía la app de recordar «esto no se toca».
3. La deducción de cámaras no descarga modelos. Con el movimiento basta en muchos casos y, si no, pregunta.
4. Un short abierto se edita con el Montaje de siempre sobre un documento prestado.
5. Whisper en la GPU del Mac, sin MLX ni descargas. Un motor Metal con el PyTorch ya instalado carga el modelo que ya hay
   y ocupa el lugar de CTranslate2 dentro de faster-whisper. En el prototipo, 626 s de audio tardan 28 s, frente a 181 s
   con la CPU limitada a 4 hilos. `mlx-whisper` no tiene búsqueda por haces y cambiaría el texto. El motor nunca entra en la
   huella de un paso, para no repetir lo ya transcrito.
6. Con «Preparar episodio» decide siempre la persona. Si le pide el episodio completo a un agente, él aplica los
   cortes para poder exportar, y todo lo que haga se puede deshacer.

## Cambios de contrato

**F · Flujo automático**
- `Flow` añade `connect`, `use_ai`, `ask`, `dismiss`, `leave(then)`, `look`, `go_on`, `prepare`, `apply`, `snapshot`, y de lectura:
  - `question`, `assigned` y `unseen`: la pregunta de las cámaras, si ya se contestó y qué cámaras nuevas no tienen a nadie.
  - `cuts` (`read`, `unread` o `None`), `reviewing`, `count` y `unapplied`: los cortes que hay, si se pueden revisar, cuántas
    cosas quedan por ver y cuántos cortes faltan por aplicar.
  - `used`, `paced`, `outpaced` y `again`: el ritmo de los cortes que hay, si ya no se puede cambiar, si no es el elegido y si
    hace falta otra propuesta.
  - `without_ai`, `adrift`: `{ruta: nombre}` de los micros sin sitio, `drifting`: los que tienen un reloj que se separa, y
    `mixed`: los que parecen la mezcla de otros y nadie ha contestado.
- `snapshot()` es JSON puro: `state`, `step`, `steps`, `options`, `error`, `running`, `progress`, `seconds`, `detail`, `outsiders` y
  `pending`, con `cameras` y `account` (sí o no), `microphones` y `mixes` (nombres), `review` y `cuts` (cuántos).
- `episode_flow.compare(doc, fact, steps)` sustituye a `changed`: mira si lo hecho sigue valiendo, y `True` es que algo cambió.
- `start()` respeta «Seguir sin IA» salvo con `options={"ai": True}`. Con pistas en el proyecto olvida los archivos de un intento
  a medias. Para retomarlos, `resume()`.
- `flow:finished` trae `state` = `done`, `failed`, `cancelled` o `waiting`, además de `id`, `run`, `step`, `message` y `project`. Si las
  cámaras se asignan a mano, llega con el flujo ya terminado. `waiting` es de `proposal` (falta la cuenta) o de `sync` (un
  micro sin sitio o una posible mezcla). En `sync`, `resume()` da por bueno el sitio donde está y que es otra voz.
- Un paso hecho vuelve a `pending`, sin evento, si la sesión abierta no tiene su resultado.
- El ritmo no se cambia desde que se pide la propuesta hasta el final de esa marcha.
- Sin diálogos: `w.process(rebuild=False)`, `w.projects.create(folder)`, `w.projects.keep()` y
  `w.projects.write_timeline(filename, draft=None | "apply" | "ignore")`. `projects.open()` y `save_as()` todavía preguntan.
- Al importar, `state["lost"]` dice qué ediciones dañadas se quedaron en la versión anterior.
- `timeline_done` trae `program`: sí si se exportó el episodio, no si fue un Montaje o un short. `Flow.observe(event)` lo recibe al
  final de esa rama de `_drain`, después de guardar. Con él la franja sabe qué archivo enseñar en Finder. No se guarda en
  `flujo.json`, y deja de valer si cambian los cortes, las cámaras o el borrador.
- `w.activity.hush(on)` esconde o repone el título, el avance y «Cancelar» de la cabecera. La franja lo llama mientras ella misma
  o la del agente los enseña. **Registro** no se mueve.
- `w.codex.use(agente)` elige el agente del proyecto, con la conversación abierta o cerrada, y lo guarda. Lanza `ValueError` si no se
  puede. El último usado se recuerda en el Mac junto al ritmo. Manda lo elegido en el proyecto, después lo recordado y después Codex.

**G · Revisión**
- `codex`: `propose`, `recheck`, `revise(draft, feedback, on_done)`, `marked()`. Cancelado con el borrador ya guardado, `on_done` recibe los dos:
  borrador y error.
- `codex.review`: `proposal`, `report`, `current`, `pending`, `find`, `touched`, `set_range`, `set_keep`, `restore_piece`,
  `accept(ask=True)`, `discard(ask=True)`. `accept(ask=False)` aplica aunque haya avisos: antes se mira `current["status"]`.
- `review_list`: `items`, `count`, `open`, `go`, `next`, `previous`, `mark`, `mark_shown` (da por vistas las que se enseñan), `show`, `refresh`, `decide(id, "keep"|"remove"|"restore")`.
- Lo que decide la persona queda visto siempre, también si «ya estaba así», con el botón, con una tecla, con el clic derecho o moviendo
  un borde. Lo hace `review_list.stay_seen`, que mete la marca en la misma entrada del historial con `layers.join(entry, doc, fn)`:
  ⌘Z devuelve la decisión y deja la fila sin ver si no lo estaba antes.
- `review_list.approve(*, then_next=False)` es `E` y `⇧E` sobre el borrador: da por visto lo elegido sin cambiarlo y, con `then_next`,
  va a lo siguiente sin ver. Devuelve `False` si no le toca, y entonces `edit.accept` sigue su camino en los demás carriles y en
  Montaje. Solo actúa si lo elegido en la lista sigue elegido en el timeline. Como **Visto**, no entra en el historial.
- Quien cambie cortes, voces o cámaras termina en `w.angles.edited()`.
- El borrador guarda `said`, la huella de lo que se dice y de las palabras descartadas. Solo se esconde si cambia. Corregir una voz,
  cortar o proteger una zona no lo invalida. En los borradores sin `said`, la equivalencia se anota en `draft-bases.json`.
- Al aplicar, el borrador guarda `applied = {"revision", "status", "cuts": [[a, b]…], "over"}`. Como los borradores no entran en las
  versiones del proyecto, `codex.review.recover()` los pone de acuerdo con los cortes al abrir una.
- Al aplicar un borrador se vacían los ajustes de su ámbito. Al descartarlo, solo los que ninguna otra versión abierta usa.
- Archivo nuevo: `AI/drafts/<origen>/revisado.json`, con lo ya visto. Los cortes y pausas se guardan como `id:estado`, así que
  vuelven a la lista si cambia lo que se propone para ellos. Lo que decide la persona sigue visto.

**S · Ventana de shorts**
- `Shorts` añade `resume`, `set_vertical`, `next`, `previous`, `choose`, `connect`, `problem` y `dismiss`. `vertical` es de solo lectura.
- `snapshot()["last"]` = `{"job": "search"|"export", "result": "done"|"failed"|"cancelled", "text"}`. Una cancelación no es un error.
  `failed` puede traer shorts: es una búsqueda que se detuvo a medias y entregó lo que tenía.
- `request()` con shorts ya encontrados exige `again=True`. `export()` se niega si el episodio cambió.
- Un `short_id` señala siempre el mismo short, también al repetir la búsqueda.
- Archivos: `AI/shorts/<origen>.json` (búsqueda a medias) y `AI/shorts/exportaciones.json`.

**E · Vista con cortes y exportación**
- Fuera del contrato inicial: `EditorMedios.vista` y `line_time(src)` (de Fuente a la línea que se ve),
  `ProgramView.captured()`, `set(on, *, at=None)`, `camera(t)` y `next_change(t)`, `MontageController.own` (siempre el Montaje
  del usuario, mientras que `doc` es el que se ve), `captured()` y `refresh_document(doc)`, y `editorial_montaje.stamp`.
- El dueño de un documento prestado llama a `refresh_document(doc)` desde su `restore`.
- «Saltar recortes» no actúa en Montaje ni si `editor.mapa_tiempo is not None`. Si actuara, la vista saltaría y reiniciaría el
  audio.
- Al preparar e importar un montaje se usa `self.montage.own`, no `self.montage.doc`. Si no, un short abierto se mezclaría con
  el Montaje del usuario.
- `t_play` y `loop` están en el reloj que se ve. Para segundos de Fuente se usa `editor.source_time()`, y para ir a un punto de
  Fuente, `editor.line_time(t)`.
- Con la vista activa, las órdenes de edición responden «Vuelve a Original para editar».
- Con un short abierto, pasar a Fuente lo deja en espera. Solo `close_document()` devuelve el Montaje del usuario.

**C · IA de Podcast**
- `codex_editor.Material(master)`: palabras, índice y risas reutilizables. Con el mismo `material`, soltar un borde
  cuesta unos 45 ms. Se crea otro cuando cambian la transcripción o las voces.
- `codex_editor.tally(report) -> {"content", "pauses", "kept", "pause_seconds"}`, con lo decidido. `report.intervals`
  ahora incluye pausas y ya no sirve para contar recortes.
- `pieces[i]["kept"]`: con `enabled=False`, `True` es que lo conservó el usuario y `False` que está apartado por un
  conflicto. `pauses[i]["covered"]`: otro corte ya se lleva esa pausa y no se cuenta.
- `trims.json` puede llevar `document["pauses"] = {"pace", "kept": [...]}` con el motivo de cada pausa conservada. Incluye
  las breves naturales, que «Por revisar» debe filtrar.
- Contenido conservado: corte desactivado con `kept="content"`. Pausa conservada: corte desactivado con
  `pause.action="keep"`.
- `Request(..., pauses=None, edits=None)`: `pauses` solo en una propuesta nueva y `edits` solo con `parent`. El ritmo va en
  `options["pauses"]`: se ponen los dos o ninguno. `"none"` va solo: es «Sin tocar pausas» y devuelve las que quitó otra
  propuesta, salvo las que ajustó la persona. Sin nada, las pausas ya quitadas siguen como están.
- El borrador añade `pauses`, `edits`, `pause_changes: [{"id","key","t_ini","t_fin","previous","action","reason"}]` y, si hace falta,
  `unread: [[a, b]…]`: los tramos de Fuente que cambió la persona y que ninguna revisión ha leído. La siguiente petición los
  suma, y desaparecen con su revisión.
- `Request(..., bases=frozenset())`: acepta corregir un borrador hecho sobre otros cortes si su huella está en `bases`.
- `inspect_draft(..., edits=None)` usa los ajustes guardados en el borrador. `{}` significa ninguno.
- `with_range` con `None` deja ese borde donde lo puso la propuesta. `with_keep`: `True` conserva, `False` quita, `None` borra
  la decisión.
- Una pausa protegida no se quita, solo se acorta. Sus bordes sí se pueden arrastrar.
- Nombrar `P014` en una petición la pone en juego en cualquier alcance.
- `editorial_trims.apply_silence_analysis(document, analysis, protected=())`: `protected` son las zonas protegidas. Tampoco
  propone quitar lo que alguien dejó desactivado.

**D · Motor de shorts**
- Campos nuevos: `angle`, `reorder_reason` y `notice` en cada short, `camera` opcional en cada tramo y `notice`
  en el documento. De fábrica, 20–75 s y entre 10 y 15 shorts.
- `Request(..., resume=None, previous=None, runs=None).run(ask, cancel, progress, checkpoint=None)`. Se guarda cada
  `checkpoint` dentro del proyecto, porque lleva texto del episodio, y se pasa como `resume`. `previous=doc` conserva
  lo aceptado, editado o desactivado. Como mucho 20 consultas. `runs` es `{pista: [(inicio, fin)…]}`, los ratos en que
  suena cada micro en segundos de Fuente, para que ningún borde deje voz fuera. Tras `run`, `request.halted` es `True` si
  la IA dejó de responder antes de la última pasada.
- Antes de empezar: `check_choice(catalog, choice)` y `resolve_choice(catalog, choice)`, que da el nombre exacto del
  modelo en la cuenta.
- `freeze`, `stale` y `refresh` aceptan los intervalos activos o el documento de recortes.
- Ayudas: `by_id`, `with_short`, `with_state`, `decided`, `seconds`, `check_limits`.
- `from_montage` devuelve el mismo short si nada cambió. El montaje de un short lleva `short_id` y `keep_gaps=False`.
- Si cambian las pistas, hay que actualizar `media` y `duration` del documento, como en `trims`.
- El panel de Premiere no admite repetir un fragmento dentro de un short. `shorts_from` lo explica y propone el XML.

**H · Quién sale en cada cámara**
- `evidence[i]["moments"] = [[segundo de Fuente, id de voz], …]`: los usa la pregunta para elegir imágenes.
- `deduce` va en un hilo y `CameraQuestion` en Tk. `guess` es el dict completo de `deduce`.
- Con `sure=False` no se aplica `cameras` sin preguntar: puede incluir una pista o un descarte.
- `deduce` no toma `jobs.heavy`. Quien lo llame lo toma fuera si quiere turno.
- La respuesta se guarda en `document["cameras"]` con `Angles.change`. Con `None`, las cámaras quedan sin decidir.
- Con una sola cámara devuelve `sure=True` con todas las voces.
- Los umbrales salen de medios generados. Con personas reales hay que mirar `scores` y `margin`.

**A · Importación y sincronía**
- `collect(..., rejected=None)`: con una lista, los archivos inservibles van ahí en vez de parar el lote.
- `import_episode(files=()) -> bool`: `True` si el trabajo arrancó. Sin archivos, sincroniza lo que ya hay. En un episodio
  transcrito las voces no se mueven: con archivos nuevos la operación es `cameras`, y sin ellos, `sync`, que solo coloca los
  micros sin transcribir.
- `on_ready(state)` se llama tras cualquier `finish()`, también al abrir un proyecto (con `{}`). Hay que mirar
  `state.get("operation")`: `episode`, `cameras` o `sync`. Un fallo o una cancelación llega por `ui_error`.
- `state` añade `ignored`, `program`, `cameras` y `voices`, todo en JSON. No se guarda en disco: quien quiera el
  resumen tras reabrir la app debe guardarlo.
- `state["sync"]` tiene la misma forma en las tres operaciones: `{"path", "label", "status", "offset", "reason"}`. Los micros llevan
  `role="mic"` y `status` `reference`, `same`, `moved`, `kept` (lo colocó alguien antes), `unplaced`, `silent` o `mix`. El flujo
  anota además `placed`, el sitio que la persona dio por bueno. Las cámaras, `ok`, `failed`, `mismatch` o `reference`. Una copia
  lleva `copy`, sin `role`. `camera: True` es que lo colocó una cámara. Mezclas y copias también están en `outsiders`.
- Si un micro añadido empezó antes, todo el episodio se desplaza con `sequence_retime.shift(state, seconds)`: marcas, zonas,
  cortes, montaje, cámaras y shorts. Con el episodio transcrito, también palabras, voces y bloques, y el borrador abierto se
  copia como otra versión con los tiempos nuevos. ⌘Z sobre un cambio de pistas puede preguntar antes si quitaría trabajo posterior.
  Si se quita sin haberlo transcrito, `take_room` y `bring_forward` hacen el camino contrario. `state["gone"]` cuenta en
  palabras los shorts y los planos corregidos que se quedan fuera, y el flujo lo añade a la nota de «Sincronizar».
- Al volver a transcribir, `voice_review.follow(root, master_path, master, info)` lleva las correcciones de voz a las mismas
  palabras de la misma grabación, antes de publicar la transcripción nueva. Las que no encajan quedan en `lost`, dentro de
  `voice-review.json`, `voice_review.lost_text(lost)` las cuenta y «Por revisar» las enseña.
- `core.transcribe(..., allow_silence=False)`: con `True`, una pista sin voz deja las salidas vacías. Así la llama la
  canalización.
- La ventana de cámaras no se abre sola en `episode`. Se abre con `w.sources.cameras.show(state)`.
- «＋ Audio» sobre un video sigue trayendo su sonido, porque es una petición explícita.
- Límite conocido: una sola cámara partida y sin micros no tiene con qué compararse. Se conserva un archivo y el
  resto se aparta con aviso.

**B · Pausas**
- Un sonido en medio de un hueco lo divide en varias pausas. La segunda lleva `part: 2` y clave
  `p120-121-2`. Para indexar se usa `key()` o `id`, nunca `after`.
- `analysis["brief"]` guarda las pausas por debajo del ritmo elegido. `retime` las necesita. Los `id` no cambian
  con el ritmo, así que la numeración visible puede saltarse números.
- `decide(analysis, answers, *, log=None)`: una pausa protegida se puede acortar, pero no quitar. Si el corte no
  cabe, se conserva. Los avisos llegan por `log`.
- `stats.gain` cuenta todas las sugerencias, también las dudosas. Sin respuesta de la IA solo se aplica el aire
  muerto, y la ganancia real es menor.
- `measure` exige el audio de todos los micros. En proyectos derivados hay que llamar antes a
  `ensure_track_audio`.
- `speech_intervals(..., corrected=False)` conserva los finales originales, porque los borradores guardados se
  resolvieron con ellos.

**Ronda 1 de revisión · reglas que cambian**
- **Un corte de contenido quita solo lo que señaló la IA.** Nunca se lleva voz de una frase que se queda, sea de la pista que sea. Donde
  las voces se pisan, el borde cede. Si así quedara menos de la mitad de lo pedido, no se corta y se avisa. `codex_podcast.RESOLVER` pasa a 3, y los
  borradores hechos con 1 y 2 se calculan como antes.
- **Un corte de contenido llega hasta donde calla lo que quita.** El alineador da por acabadas muchas palabras que aún suenan. Con una pausa medida a
  menos de 0,3 s, el borde llega justo hasta ella y la deja entera. Si no, avanza 80 ms. Antes de una palabra que se queda deja libres 80 ms, y después de
  ella 400. No entra en risas, zonas, otros cortes ni fuera del rango, no mueve un borde que puso la persona y cede ante el mínimo de duración.
- **Las palabras y las pausas que la persona conserva quedan enteras** ante otro corte superpuesto y ante una pausa estirada a mano por encima.
  Lo conservado en una propuesta ya aplicada también frena esa pausa, en los bordes que quedaron anotados.
  Una pausa dentro de un contenido conservado se sigue ajustando, y una dentro de un corte de contenido se va con él.
- **Dos cortes de contenido seguidos se unen** si entre ellos solo queda un silencio más corto que el que mide el ritmo.
- **El borrador ya no se esconde cuando la persona corta, protege una zona o deja una nota.** Se vuelve a calcular sobre lo que hay ahora, y lo suyo
  manda. Solo deja de valer si cambia lo que se dice.
- **Lo que la persona ajusta vale para toda propuesta que tenga ese mismo corte**, no solo para la versión en la que lo hizo.
- **El micro que empieza antes queda en 0**, no el primero de la lista. Un micro partido en varios archivos se coloca con ayuda de la cámara. Si no
  se puede, el flujo se para y lo dice: nunca deja dos momentos sonando a la vez.
- **Un canal sin voz no detiene el episodio.** Las copias idénticas y la mezcla de la grabadora se apartan con aviso.
- **La ventana de shorts es la única entrada** desde el inspector y el menú. El modo antiguo sigue dentro de la conversación.

**Ronda 5 de revisión · reglas que cambian**
- **La versión que la persona elige en Borradores es la que vuelve al abrir el proyecto**, esté abierta, descartada o aplicada la más reciente.
  Queda anotada en el borrador (`ahead`: cuál era entonces la más reciente). Solo manda sobre ella una propuesta posterior, otra elección o ⌘Z.
- **Un video con una persona en cada pista se transcribe entero.** `voice_sync.own_voices(path, stream)` devuelve las pistas que traen a alguien y las
  que solo repiten: una mezcla, o un micro que oye lo mismo desde lejos. `lead_voice(rows, path, *streams, repeats=())` marca **VOZ** en las
  primeras y guarda `repeats` en las demás, que «para compartir» usa para no sumar la mezcla y sus pistas. Lo que entró por «＋ Importar» se
  compara al empezar «Voces», sin mover nada (`Sources.unheard`, `hear` y `heard`), salvo que alguien ya eligiera otras pistas.
- **El nombre de un micro y la carpeta de los originales no cuentan para repetir un paso.** Lo hecho con la 0.6.0 se reconoce.
- **Dos micros con el mismo nombre** se distinguen al importarlos por la carpeta (`tell_apart`).
- **Un micro que se apaga más de un minuto antes que los demás** lleva `stops` en su entrada de la sincronía. Se avisa y no detiene el episodio.
- **Un candado de otra marcha** solo vale si su proceso arrancó antes que él, o si lo tiene tomado esta misma app.
- Al abrir un proyecto reservado, `Project.clear_unfinished` borra las carpetas de exportación a medias y para su FFmpeg.
- La propuesta de la IA y su revisión no necesitan el disco de los originales: `media_sequence.read(path, offline=True)`.
- En los atajos sigue ganando el primero registrado, así que una acción nueva con atajo se registra al final.

**Ronda 6 de revisión · reglas que cambian**
- **El segundo 0 de un video es su primer fotograma**, también al exportar y al reproducir. `medios.previo(path)` dice cuánto sonido graba antes, y
  `medios.desde(path, t)` busca con margen en `.mts`, `.m2ts` y `.ts`, que entran por el fotograma clave siguiente.
- **`own_voices` da por repetida** también la pista que oye las mismas sílabas con un retardo fijo, y no toma por mezcla la que lleva a la otra persona
  más de 20 dB por debajo. Si falta sitio en el disco para comparar, se para y lo dice.
- **Dibujar un corte no toca los desactivados**: los rodea al fundir y quedan como estaban.
- **Una transcripción nueva sigue con el agente, la duración mínima y la conversación** del proyecto (`codex_ui.preferences`).
- **Los ajustes de un borrador guardan `at`**, los segundos que señala cada uno. Si cambian los números de palabra, pasan al corte que empieza y acaba en
  el mismo sitio, con 0,05 s de margen (`draft_edits.renumbered`). Los guardados antes no lo llevan.
- **Añadir micros a un episodio transcrito por una cámara** no le quita la voz: la ventana de sincronía lo dice y ofrece «Usar solo los micros».
- Tras descartar la propuesta, la franja ofrece **Pedir a la IA**. «Preparar episodio» sigue sin gastar otra consulta.
- «Abrir archivo exportado» abre el video fuera de la app si no tiene proyecto hijo.

**Ronda 7 de revisión · reglas que cambian**
- **Transcribir no coloca nada.** Si todo sigue donde cayó y nadie lo ha comparado (`Sources.loose`), «Preparar episodio» sincroniza, aunque ya esté
  transcrito, y aparta las cámaras que no puede comparar, como al importar. «Procesar pistas» pregunta antes si hay varios micros así y no
  duran lo mismo. Los de una misma grabadora duran igual.
- Un micro ya transcrito que suena en otro momento sale como `mismatch`, con `offset`, `at`, su sitio al medirlo, y `beside`, la pista con la que se
  comparó y el suyo. La franja lo dice hasta que alguien mueva una de las dos, y la forma de arreglarlo es quitarlo y añadirlo otra vez.
- **«Sin tocar pausas» devuelve las que ya se habían quitado** al pedir otra propuesta y aplicarla. Lo ajustado a mano se queda.
- El ritmo, el agente, el modelo, el razonamiento y la duración mínima que se eligen en IA → Podcast son los del episodio, también si se cierra la ventana
  sin enviar o si solo se repite la revisión de continuidad.
- «＋ Importar» y la copia sincronizada vuelven a pedir solo la carpeta si la elegida no está vacía (`Projects.fresh`).
