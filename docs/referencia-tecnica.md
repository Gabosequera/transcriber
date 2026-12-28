# Referencia técnica — Transcriptor (pipeline de metadata y perfil editorial)

> Antes `HANDOFF.md`. Es la referencia del ESTADO ACTUAL para que otra persona u otro
> agente continúe. La cronología está en [historial.md](historial.md); las decisiones
> vigentes del perfil editorial, en [especificacion-editorial.md](especificacion-editorial.md);
> el uso desde la app, en [guia-automatico.md](guia-automatico.md) y
> [guia-manual.md](guia-manual.md).

> **Actualización 2026-09-06 (2ª sesión):** RECORTES en Automático: heurística de huecos
> sin voz + carril interactivo en el timeline (mover/estirar/crear/borrar/activar con el
> mouse) + segunda pasada de la AI (recortes de contenido, skill Tarea 2) + «Cortar y
> exportar» con `trim`/`concat` de FFmpeg. Nada se corta hasta ese botón. §7.0b.
>
> **Actualización 2026-09-06:** primer uso real de la instalación administrada en la PC
> Windows (release 0.2.0). Arreglados el arranque (bytecode en la release) y la alineación
> MMS bajo `pythonw`; Whisper y MMS son pasos separados y reanudables; `large-v3-turbo` es
> el modelo por defecto (Ajustes); pasos opcionales marcables en Automático; aviso
> retomar/reescribir al reanudar. Detalle en §7 y en `historial.md`.
>
> **Actualización 2026-08-29:** el modo Automático ahora implementa el pipeline
> editorial multipista de Fase 1 en `editorial_pipeline.py`. Este documento describe
> principalmente el pipeline multimodal Manual heredado. La especificación vigente del
> flujo nuevo está en `especificacion-editorial.md`. El chunking automático usa
> `codex_chunker.py` + `codex exec` para leer la conversación completa; no se rige por
> los comandos históricos de Codex documentados más abajo para reviews de desarrollo.

Última reescritura completa: 2026-07-20; última actualización: 2026-09-06 (recortes en
Automático; instalación Windows real). El historial cronológico (qué se hizo, cuándo y por
qué) vive en `historial.md`. Los diseños y reviews (`three-brain-out/<fecha-tema>/`) y los originales pre-reescritura (`docs-archivo/`) viven en el checkout Linux de desarrollo; están en `.gitignore` y no forman parte del repositorio ni de la release.

---

## 1. Qué es

App de escritorio (Python 3.13 + customtkinter) que Gabriel (canal "El Grafo") usa para
convertir sus grabaciones largas (gameplay/reacción, OBS multitrack) en metadata rica
que una IA ("Ava", vía la skill /clipear) usa para cortar clips de TikTok/Shorts sola.

Desarrollada en Linux (`/mnt/data/transcriber`), corre también en Windows como instalación
administrada (§4). La app abre en modo **Automático** (perfil editorial de
`especificacion-editorial.md`, implementado en `editorial_pipeline.py` + `automatico_ui.py`);
el modo **Manual**, que describe el resto de esta sección, tiene cuatro pestañas y Ajustes
en el menú ⋮:

1. **Transcribir** — faster-whisper (GPU/CPU) + alineador forzado MMS (timestamps de
   palabra ~50 ms, la base de TODO el pipeline). Salidas: words/segments/srt/cues.
2. **Limpiar audio** — atenúa respiraciones SIN cambiar la duración. 3 modos: Avanzado
   (heurístico), VAD (Silero), Quirúrgico (red Respiro-en + escudo de palabras + red de
   seguridad espectral).
3. **Extraer metadata** — wizard de 3 pasos sobre el video multitrack:
   - Paso 1: mini-editor compartido (`editor_medios.py`, ver §3.1/§3.2): timeline con
     zoom/pan estilo DaVinci, waveform por pista, playhead compartido audio/video,
     reproductor STREAMING con prefetch de scrub, rects juego/cámara, roles por
     pista, MARCAS DEL AUTOR con prompts y decisiones incluir/excluir.
   - Paso 2: configuración de todos los análisis con presets globales.
   - Paso 3: corre el pipeline completo con resume transaccional.
4. **Marcar** — revisión POST-extracción (ver §3.2): importa un video ya procesado,
   encuentra su master.json por fingerprint, pinta la metadata como carriles
   read-only sobre el timeline, permite marcar viendo esa metadata y edita el GUION
   (`<video>.guion.md`) que junto al master es el paquete para la IA que edita.
5. **Ajustes** — hardware (CPU/hilos/GPU) + memoria.

## 2. El pipeline de metadata (paso 3 del wizard)

DAG de pasos en `pipeline.py`, cada uno con manifest (params_hash + entradas_hash +
version) que permite REUSE exacto y resume tras crash/cancelación:

```
extraer_voz / extraer_juego      pistas FLAC normalizadas a la timeline canonica T0
transcribir_voz                  whisper + MMS
emocion_voz / risa / pausas / ava   analisis de la voz
publicar_metadata_voz            junta el metadata.json de voz
fondo                            audio del juego: dialogo (whisper) + sonidos/
                                 transitorios/escenas (AST) + descripcion (LALM
                                 local llama.cpp u ONLINE: OpenRouter o Alibaba)
cara                             facecam: MediaPipe (reaccion/mirada/presencia) +
                                 EmotiEffLib (emociones valence/arousal)
motion                           escaneo local de cambio de pixeles (para vision)
vision_juego / vision_camara     VLM online (OpenRouter qwen3-vl): descripciones
                                 por chunk con muestreo adaptativo por movimiento
consolidar                       master.json v2 (todos los streams, IDs estables)
vistas                           superficies de lectura para la IA
```

Estados de paso: ok / reused / partial (consumible; reintenta lo fallado al re-correr)
/ failed / skipped_unavailable / skipped_not_requested / cancelled.

Cada run persiste su spec resuelto SIN claves de API en `work/spec.resuelto.json`;
`pipeline.actualizar_derivados(outdir, fuente=)` re-corre SOLO consolidar+vistas con
una snapshot NUEVA de marcas (botón «Preparar paquete» de la tab Marcar) validando
upstream en orden topológico con sha SIEMPRE — jamás un master degradado en silencio.
`fuente=` es la ruta ACTUAL del video (los paths son localizadores; la identidad la
valida el fingerprint — el video puede haberse movido tras extraer).

### El master.json (schema v2, consolidar.py 2.3)

Un JSON por video con header global (hashes de fuentes, duración ffprobe, baselines,
media_layout con rects/roles/offsets, y desde 2.3 `fuentes.media` = fingerprint del
medio, con el que la tab Marcar matchea video↔master) + streams namespaced con IDs
estables:

- `voz.transcript/emocion/risa/pausas/instrucciones` (S/E/R/P/AVA)
- `fondo.dialogo/sonidos/transitorios/escenas/descripciones`
- `video.cara.reaccion/mirada/presencia/emocion` (CR/CM/CP/CE)
- `video.juego.vlm` / `video.camara.vlm` (VJ/VC — IDs derivados, sin renumerar)
- `autor.marcas` (MK — ídem)

`IDS_EXTERNOS` = streams cuyos IDs vienen de una identidad canónica externa y NO se
renumeran (autor.marcas, video.*.vlm).

### Vistas (vistas.py 1.2) y EDL (edl.py)

- `vistas/`: inventario.json, transcript.md (limpio), transcript_anotado.md (tiers),
  indice_senales.md (semillas con cuotas), directivas.md (ledger marcas+Ava, solo si
  hay), dossier por demanda (con "Contexto visual VLM").
- `edl.py`: EDL versionada en ms + gate mecánico de bordes sobre words.json + render
  (con cortar_clip.py, que no está en el repositorio) + cut_view con junction cards y riesgo_base.

### La skill /clipear

`~/.claude/skills/clipear/` (SKILL.md + formatos/cortos|largo.md) — protocolo por
capas para la IA que corta. En `~/.codex/skills/clipear/` es un SYMLINK a la de
.claude (2026-07-22, como el resto de las skills) — ya no hay que espejar nada.

## 3. Módulos (un renglón cada uno)

| Módulo | Qué hace |
|---|---|
| app.py | GUI 5 tabs, threading por cola msgs, reflow responsivo |
| core.py | faster-whisper GPU/CPU + fallback OOM + preload CUDA (sin nvblas) |
| whisper_metal.py | Whisper en la GPU del Mac (PyTorch + Metal) en el sitio de CTranslate2, detrás de faster-whisper |
| whisper_weights.py | lee el model.bin de CTranslate2 y nombra sus pesos |
| torch_worker.py | proceso aparte para la GPU: Torch en Windows; Whisper, MMS, emoción y risa en el Mac. Si falla, repite entero en CPU |
| align.py | alineación forzada MMS (torchaudio) |
| gate.py | limpieza de respiraciones (3 motores, duración inmutable) |
| detect_breaths.py | Respiro-en por trozos 15s/2s |
| metadata.py | arousal audio (audeering) + valence texto (pysentimiento) |
| laughter.py | risa (omine/LaughterSegmentation, timeline global) |
| extraer_pausas.py | pausas desde words.json (hechos crudos) |
| ava.py | instrucciones habladas "hey Ava" (heurística sobre words.json) |
| escena_audio.py | AST tags + transitorios + escenas del audio del juego |
| describir.py | descripción LALM por escena: llama.cpp local U OpenRouter online |
| fondo.py | orquestador del bloque audio-del-juego (guardado por capa) |
| cara.py | facecam: MediaPipe + EmotiEffLib + calibración mirada en vivo |
| vision.py | visión VLM: motion scan + chunks adaptativos + OpenRouter |
| marcas.py | marcas del autor: sidecar+store con revisión, cuarentena, Registro COMPARTIDO (transaccional) |
| guion.py | el guion `<video>.guion.md`: vista del sidecar + texto libre (JSON manda) |
| consolidar.py | master.json v2 (2.3: + fuentes.media) |
| vistas.py | superficies de lectura para la IA |
| edl.py | EDL + gate + render + cut_view |
| editor_medios.py | el MINI-EDITOR reutilizable (preview+playback+timeline+marcas) |
| wizard_extraer.py | pestaña Extraer metadata (wizard de 3 pasos sobre EditorMedios) |
| marcar.py | pestaña Marcar: master por fingerprint + carriles + guion + paquete |
| pipeline.py | orquestador DAG transaccional con resume |
| editorial_trims.py | RECORTES: heurística de huecos sin voz (+ actividad RMS por pista), documento `views/trims.json`, validación/merge de `trims.proposed.json` de la AI, paquete de revisión por bloque, unión de intervalos y segmentos conservados |
| podcast_export.py | exportación de bloques (plan) y de bloques recortados (`trim`/`atrim` + `concat` por script de filtros; sondea `-/filter_complex` vs `-filter_complex_script`) |
| editorial_cycle.py | estado del ciclo con la AI leído de `views/` (pedido vigente, pasadas validadas, propuesta importada, «pedido viejo» por digest de capas, último error); puro, alimenta la etiqueta del panel |
| editorial_montaje.py | MONTAJE: documento `views/montaje.json` (clips con `source_*`/`seq_ini` en pistas `V1`, `V2`…), `flatten` (la de arriba tapa; con o sin huecos), operaciones puras (add/split/move insert·overwrite/trim/remove ripple/shift/set_state), `SequenceMap` secuencia↔fuente para el reproductor |
| editorial_montaje_ui.py | `MontageController`: modo Fuente/Montaje, carriles de pistas + franja de temas, gestos (mover con imán y cambio de pista, bordes, Corte), teclas, menú, diálogo; escribe por `save()` dentro de `transact` (documento `montaje`) |
| episode_flow.py / episode_flow_ui.py | «Preparar episodio»: pasos, huellas y `AI/flujo.json`, sin Tk · `Flow`, que los ejecuta, y `Strip`, la franja. Contratos en [plan-flujo-autonomo.md](plan-flujo-autonomo.md) |
| voice_sync.py / media_sequence.py | sincronía por sonido y apartado de copias y mezclas · recogida de archivos, pistas y secuencia `.tseq` |
| sequence_ui.py / cameras_ui.py | importar, sincronizar y publicar la secuencia (`Sources`) · cámaras añadidas y resumen de su sincronía |
| sequence_retime.py | lleva transcripción, capas, cortes, borrador, cámaras y shorts a una sesión nueva cuando cambian las pistas |
| pause_analysis.py | pausas medidas en el audio de cada micro, su clase, su motivo y el ritmo (`views/pauses.json`) |
| codex_podcast.py / codex_editor.py | borrador de Podcast: petición, plan calculado sobre los cortes de ahora, versiones y huellas |
| draft_edits.py | ajustes de la persona sobre un borrador (`views/draft-edits.json`), sin reescribirlo |
| codex_review_ui.py / codex_lane.py | borrador en revisión: aplicar, descartar, comparar · su carril sobre las voces |
| review_list.py | lista **Por revisar** y lo ya visto (`AI/drafts/<origen>/revisado.json`) |
| program_view.py | vista **Con cortes**: proyecta el programa sin tocar el Montaje del usuario |
| camera_people.py / camera_people_ui.py | deduce en el equipo quién sale en cada cámara · la pregunta si no está claro |
| editorial_shorts.py / shorts_director.py / shorts_ui.py | documento `views/shorts.json` · búsqueda por pasadas con la IA · ventana y exportación |
| project_store.py / project_ui.py | proyecto: manifiesto, versiones, bloqueo y recuperación · sus diálogos |
| editorial_io.py | escritura atómica, huellas, errores en español y carpetas del proyecto que no se recrean a medias (`make_folder`) |
| medios.py | ffprobe/fingerprint/FLAC/waveform/frames/Job Object + reproductor del preview (§3.1) |
| hardware.py | config global (config.json) + detección CPU/GPU/hilos |
| audiocache.py / jobs.py / models.py | caché de audio, lock de jobs, unload de modelos |
| dialogs.py / presets.py | selectores nativos, presets |

### 3.1 El reproductor del preview (2026-07-20, diseño en three-brain-out/2026-07-20-reproductor-optimizacion/)

- **Playback = streaming**: `medios.VideoStream` — UN ffmpeg persistente por sesión de
  play (rawvideo RGB a dims exactas del letterbox, fps 30, deque acotada de 8 con
  backpressure). Warm-up A/V exige primer frame (tope 10 s; si falla se detiene).
  `playback_clock.AudioClock` sigue la salida de FFplay; `av_offset_s` ya no se usa.
  `SesionVideo` maneja atraso por reloj de arribo, respawn (cooldown 3 s, máx 4), degradación
  10fps/−25 %. El audio sigue aparte (`Reproductor`: mezcla ffmpeg → pipe → ffplay).
- **Scrub**: `FrameWorker` (frame exacto last-wins, max_w del letterbox, MJPEG q4,
  LANCZOS en pausa) + `Prefetcher` (UN ffmpeg a 0.5 fps por ventana [t−10, t+60] →
  caché LRU por bytes, 64 MB, hit instantáneo durante el drag).
- **Velocidad ×1–×8** (2026-09-06, diseño `diseno-navegacion-editor.md` §1, Fase 1): el
  factor `rate` se aplica en los DOS extremos del mismo reloj. Audio:
  `medios.comando_mezcla(..., rate)` termina la mezcla en `rubberband=tempo=R`
  (tono conservado; `atempo` si el ffmpeg de la máquina no lo trae, sondeo único
  `rubberband_disponible()`), FFplay consume el audio estirado y sigue siendo el reloj
  maestro; `AudioClock(start, rate)` devuelve `start + rate·(valor + transcurrido)` y
  el umbral de reloj perdido (0,5 s) sigue en segundos de pared. Por encima de
  `preview_audio_max_rate` (config.json, 4.0) se añade `volume=0` (skim ×8: mudo pero
  con reloj). Video: `SesionVideo(rate)` → `VideoStream(fps=VS_FPS/rate, skip)`: 30
  frames por segundo de PARED a cualquier velocidad, `ts = t0 + n/fps` intacto;
  `-skip_frame bidir` desde ×2 y `nokey` desde ×6 (opciones de entrada). Editor:
  `rate`/`SPEEDS`, `set_rate` = UNA re-sesión desde `t_play` con debounce de 150 ms
  (mismo token que `_remezclar_debounced`); `lbl_t` muestra «×2»; el status añade
  «· ×2» y «(audio mudo)». Sin timers nuevos: `_anim_tick` no cambia.
- **Teclado** (Fase 2): `keymap.py` puro (`ACTIONS` id → etiqueta/grupo/acordes,
  `parse_chord`/`format_chord`, `chord_from_event` con Alt `0x20000` en Windows y `0x8`
  en Linux, AltGr = tecla sin modificadores en Windows, `Keymap.load/save/reload`,
  conflictos «gana el primero registrado», `keymap.json` en `CONFIG_DIR` con solo las
  diferencias). `EditorMedios` liga UN `<Key>` en el toplevel (`add=True`, nunca
  `bind_all`) con guarda de foco (`_foco_permite_teclas`: Canvas/Frame/Label/toplevel
  sí; Entry/Text/Button/Checkbox/Scale no) y despacha solo el editor ACTIVO
  (`activar()/desactivar()` → `_keys_activos`). `_dispatch` → `acciones_extra(action,
  e)` del dueño primero (Automático: `LayersController.action`) → `self._handlers[id]`;
  `"break"` solo si se consumió. Click izquierdo en algo no interactivo del editor →
  `tl.focus_set()`. Ajustes → Atajos (`keymap_ui.KeymapSettings`): Grabar / × /
  Restaurar; guardar = `keymap.save()` + `reload()` y aplica al instante.
- **Barra y menú contextual** (2026-09-07, 0.3.4): `toolbar_ui.py` (`Tooltip` con
  retardo de 450 ms y texto evaluado al mostrarse; `tool_button`; `build_menu`) sobre el
  modelo puro `keymap.menu_groups/tooltip_text`. `EditorMedios.fr_transporte` =
  `fr_tools` del dueño (col. 0) · transporte centrado (`self.botones[id]`, `btn_play`,
  `btn_rate`) · col. 4 libre para el dueño · `lbl_t` · `btn_menu`. `_menu_contextual`
  (Button-3 en `tl` y `canvas`, y ⋮) construye el menú con `_acciones_disponibles()` =
  handlers propios ∪ `acciones_soportadas()` del dueño, con `menu_extra(e, menu)` primero
  (`LayersController.menu_items`: selecciona el item bajo el cursor y añade sus
  entradas; `SUPPORTED_ACTIONS`). `editor.menu_contextual = False` lo apaga (Marcar
  conserva `_meta_menu`). Todo botón y entrada llama a `editor.ejecutar(id)`: el mismo
  despacho que la tecla, así que el historial y las guardas son idénticos.
- **Rango a repetir** (2026-09-07): `EditorMedios.loop = (a, b)` (estado de sesión, no
  se persiste). Botón derecho en la REGLA (`y < RULER_H`): `_tl_press3/_tl_motion3/
  _tl_release3` (arrastrar = rango; click = entrada; Ctrl = salida; Shift = quitar);
  fuera de la regla el botón derecho sigue abriendo el menú. Handles arrastrables con el
  botón izquierdo (`_loop_handle_en`, ±6 px; cursor solo al cambiar de estado en
  `_tl_hover_loop`). `_dibujar_loop` pinta la banda en la regla, triángulos y líneas
  punteadas. En `_anim_tick`, al alcanzar la salida dentro del rango se re-arma la
  sesión desde la entrada (`_play(reiniciar=True, desde=a)`: mismo coste que un seek).
  Acciones `loop.set_in/set_out/clear` sin tecla por defecto (menú y Ajustes).
- **Estados explícitos** (2026-09-07, decisión de Gabriel): E = aceptado, X = desactivado,
  P = propuesto (`editorial_edits.STATE_ACTIONS`/`state_for`); ninguna alterna y sobre
  varios items todos reciben el mismo estado. Dibujo: propuesto con `stipple="gray50"`,
  aceptado sólido con borde verde y ✓, desactivado vacío y punteado. A = herramienta
  Selección (también V), B = Corte, sin toggle (`tools.select`, `tools.cut`).
- **Navegación** (Fase 3): `editorial_nav.py` puro — `EdgeIndex` (tiempos únicos
  ordenados; `prev/next` = bisect, `nearest` = imán), `edge_times(layers)`,
  `silence_times(trims)`, `parse_goto`, `frame_step`. `LayersController.edges()` y
  `silences()` cachean el índice con la misma clave que `all()` (se reconstruye solo al
  cambiar los documentos) y atienden `nav.*`, `view.zoom_sel`, `view.skip_trims` y
  `transport.play_from_item` en `action()`; sin carriles, `EditorMedios` cae a las
  marcas del Registro (`_indice_marcas`) y al IN/OUT. Paso de fotograma por
  `_set_playhead` (caché exacta); `zoom_a`, `_centrar`, `_seguir` (F, solo afecta al
  auto-scroll del tick). Medido en el smoke: salto a borde < 30 ms de hilo de UI.
- **Edición y deshacer** (Fase 4): `editorial_edits.py` puro (dividir/recortar/empujar
  rangos, `split_layer_item`, `split_cut`, `split_chunk`, `next_item`, `toggle_accept`,
  `batch_accept/toggle`) y `editorial_history.py` puro (`HistoryStack`: pila de
  operaciones, profundidad 50, `record/undo/redo/settle/give_back/discard`, `Stale`). En
  `LayersController`: `transact(label, doc_ids, fn)` toma snapshots antes/después de
  los documentos (`autor` = lista de marcas, `trims`, `plan`, `layer:<id>`, `montaje`, y los que
  entran con `register`: `angles`, `draft`, `shorts`) y registra;
  `persist` (único punto de escritura de items, ahora con `label`), `split`,
  `trim_edge`, `nudge`, `step_item`, `accept` y el diálogo de capas pasan por ahí;
  las marcas que escribe el editor (M, I/O, X, prompt, arrastre) entran por el hook
  `editor.transaccion`. Las importaciones (silencios, propuesta de recortes, bloques,
  capas, temas pasada 2) registran en el hilo de UI con el `before` tomado antes del
  worker. `undo()/redo()` restauran POR LOS CAMINOS DE GUARDADO (`Registro.reemplazar`,
  `save_document`, `apply_plan`, `store.save`; una capa creada se deshace con la tumba
  `deleted: true` y un borrado con `deleted: false`), reseleccionan si el item sigue
  existiendo y dicen «Deshecho: …» en el status. La «revisión» que valida una entrada
  es el digest del CONTENIDO sin `revision`/`updated_at` (un número de revisión
  invalidaría la entrada N−1 al deshacer la N); si el contenido cambió por fuera, la
  entrada se descarta con aviso. Si una acción falla a mitad, `transact` devuelve lo escrito a como
  estaba (`_go_back`) y, si tampoco puede, registra la entrada para recuperarlo después. Deshacer
  restaura los documentos en orden inverso al de la acción y rehacer, en el mismo. Si deshacer falla con
  `OSError`, los documentos vuelven atrás y la entrada se conserva (`give_back` + `settle`) para
  repetirla. Con otro error se descarta (`discard`). Las cámaras se restauran tal cual
  (`Angles.restore`), sin volver a traducir las letras de las voces. `accepted` es un campo aditivo de cada corte
  (`_normalize_cut`, `add_cut`, `apply_silence_analysis` lo conservan; el adaptador
  lo muestra como ACEPTADO con borde verde; la exportación sigue mirando solo
  `enabled`; `trim-review.md` lo expone como «aceptado por el editor»).
- **Herramientas de mouse y selección múltiple** (Fase 6, §7/§8): `LayersController.tool`
  (`select`/`cut`; barra segmentada en la columna 4 del transporte de Automático; B
  alterna, V vuelve a Selección). `hit()` consulta `visible_parts` (bisect) con
  zonas de borde de 8 px (un tercio del ancho en items < 24 px); `hover()` cambia el
  cursor (`arrow`/`fleur`/`sb_h_double_arrow`/`crosshair`) y el borde resaltado SOLO
  cuando cambia el estado. `selection` (lista ordenada, un carril) + `selected`
  primario (punto en el borde superior); `select/clear_selection/select_all`.
  Gestos de Selección: click, Shift+click, marquesina (`marquee_select`: el carril
  con más items), arrastre del conjunto con previsualización y `persist_many`, borde
  con etiqueta flotante. Corte: caja → `box_add` (crear/estirar/fundir), Shift →
  `box_subtract` (borrar/recortar/dividir), Ctrl+item mueve, Ctrl+vacío scrub;
  `apply_box` aplica las operaciones en UNA escritura por documento y abre
  `edit_dialog(focus="comment")` solo en capas de pedidos. `persist_many` valida todo,
  escribe una vez y registra una entrada; X/A/Supr con varios usan `batch_toggle/
  batch_accept`; con ≥ 2 seleccionados las flechas mueven el conjunto ±1 fotograma
  (Shift ±10). `editorial_trims.coalesce(document, lane, actor_id)` funde solapes
  estrictos del mismo carril (`cut_lane`: campo `lane` o derivado del origen) y del
  mismo `enabled` — fundir un activo con uno desactivado cambiaría la unión que
  exporta, así que no se hace; el actor impone origen y `accepted`, el motivo se
  concatena con « · ». `edit_dialog`: Escape y Ctrl+Enter guardan, la X también, el
  foco vuelve al timeline.
- **Carriles de la AI y lanes** (Fase 7, §9/§10): `trims.json` gana dos campos
  aditivos, `lanes: [{lane_id, name, color}]` (de fábrica `main` «Recortes» y `ai`
  «Cortes sugeridos (AI)», `DEFAULT_LANES`; en pantalla, `lane_title` los enseña como «Cortes de la IA») y `lane` en cada corte (ausente → derivado
  del origen; `_normalize_lanes` declara sola las lanes que usan los cortes). `add_lane`,
  `remove_lane(move_to="main"|None)`, `lanes()`; `merge_proposal` escribe en `ai` y
  `apply_silence_analysis` en `main` por el origen. `editorial_layers.adapters` produce
  un carril de UI por lane (`trims:<lane>`, `kind: "recortes"`); `split_by_depth`
  presenta una capa `topics` como `topics:<id>:<profundidad>` («Temas», «Subtemas»,
  «Subtemas 2»…) con `source_layer_id`; `source_layer_id()`/`lane_of()` mapean ids de UI
  a documentos. Orden en `views/lanes.json` (`order_layers`: los ids guardados mandan,
  los desconocidos se descartan, los nuevos van detrás de su vecino natural en el orden
  por defecto Marcas · Bloques · Temas · Subtemas · AI · Recortes · capas;
  `insert_above` = encima del seleccionado o arriba de los `trims:*`; `move_in_order`).
  `validate_layer` admite `kind: "ai"`; `merge_responses` funde `layer` y/o
  `layers: [...]` con las mismas protecciones (tumba incluida). Controlador:
  `create_lane("trims"|"user")`, `delete_lane` (lane del usuario: mover a `main` o
  borrar; capas: tumba), `rename_lane`, `move_lane` (▲▼), `new_lane_dialog` (Ctrl+N),
  documento de historial `lanes`; `persist`/`persist_many`/`apply_box` resuelven la
  lane por el id y fusionan solapes solo dentro de ella. `_prepare_editorial` escribe
  la solicitud de temas, el paquete de recortes y `views/editorial-agent-request.md`
  (Tarea 4: temas en dos pasadas y después recortes sin duplicar los aceptados). La
  exportación no cambia: unión de `enabled` de todo el documento.
- **hwaccel (Fase 5): probado, sin ganancia.** `-hwaccel d3d11va` sobre el VOD de
  referencia (30 s desde 1800 s, 1280×410): ×1 2,69 s de pared frente a 2,24 s por
  software; ×4 1,90 s frente a 2,00 s; primer frame ~1,00 s frente a ~0,85 s.
  `auto` es peor aún. La decodificación por software ya va a 13× tiempo real; el
  cuello es otro. No hay clave `preview_hwaccel`: se deja documentado.
- **Apagado**: TODO pasa por `wizard._stop_preview()` (epoch de sesión `_preview_epoch`
  invalida callbacks tardíos; mata stream+prefetch+timers+audio). Lo llaman play/stop,
  cambio de video, nav fuera del paso 1 y cierre.
- **Consola paso 1**: «✓ preview listo en Xs» (play/scrub NO esperan waveforms) ·
  «⏳ waveforms k/n · pista i: %» con barra por carril · «▶ … 1er frame Nms · audio
  spawn Nms» · avisos de respawn/degradación/fallo.
- **Arranque**: 6.0 s → 2.5 s en Linux. Los `available()` de análisis usan
  `find_spec` (NO importan torch/transformers/mediapipe); GPU de la GUI por
  `hardware._gpu_nvidia_smi()` (el chequeo real sigue en `resolve_device` al
  transcribir). Timings en stderr + `logs/arranque.log`.

### 3.2 La pestaña «Marcar» (2026-07-21/22, diseño en three-brain-out/2026-07-21-tab-marcar/)

Diseñada con Codex (5 rondas → READY) e implementada con review de 4 rondas → READY
(22 hallazgos aplicados). Piezas:

- **`editor_medios.py`** — el mini-editor del wizard EXTRAÍDO como componente (refactor
  A1 en dos etapas): `cargar/activar/desactivar/cerrar` + hooks (`controles_pista_extra`
  para nombre/rol del wizard, `overlay_preview` para los rects, `carriles_extra` para
  la metadata de Marcar, `on_video_cargado`, `on_playhead`). Cola+pump propios. Los
  cambios de MARCAS se observan por suscripción al Registro (sin hook propio).
- **Registro compartido** (`marcas.registro_compartido`) — UNA instancia por identidad
  de contenido `(size, hash_muestreado, inventario_sha256)`; wizard y Marcar abiertas a
  la vez jamás se pisan. Mutaciones TRANSACCIONALES (snapshot+rollback; `next_id` nunca
  retrocede), `notificar()` solo tras persistir. Segunda ruta del mismo contenido →
  `adjuntar_ruta` (rev mayor se ADOPTA persistido antes de notificar; misma rev con
  bytes distintos → conflicto VISIBLE con botón «Adoptar el de esta copia»).
- **`guion.py`** — `<video>.guion.md`: **JSON manda, el .md es vista** (decisión de
  Gabriel re-confirmada 2×). Slices con orden documental del usuario (nunca se
  reordena solo); bloques gestionados por sentinelas `<!-- g<ns>:marca:mNNNN sha=… -->`
  regenerados in situ; huérfanos → texto libre con nota (nunca se pierde texto);
  índice cronológico regenerado; gramática ESTRICTA (sentinela raro → SentinelasRotos
  + backup + «Reparar», jamás reparación silenciosa); persistencia dual
  sidecar/store con `guion_revision`; cambio externo por sha de AMBOS candidatos —
  el guard vive en `Documento.guardar()` (CambioExterno).
- **`marcar.py`** — descubrimiento del master: fingerprint fuerte (`fuentes.media`) →
  legacy (nombre+duración ±0.5 s) → picker; empates → selector modal. Saneo del
  master (copia ordenada, eventos inválidos descartados con conteo). Carriles con
  índice `starts`+`prefix_max_end` (bisect) y LOD (≤400 vectorial / coalescing por
  píxel); carril fantasma con los MK del master sin equivalente vivo; tooltips;
  click derecho «Crear marca desde este evento». El Text del guion protege los
  bloques con un PROXY Tcl (insert/delete/replace que tocan un rango gestionado se
  rechazan enteros; fail closed). Staleness por sha
  (`fuentes.marcas.sha256` vs sha del sidecar resuelto). «Preparar paquete» =
  guardar guion → `actualizar_derivados` en thread (bloqueado si marcas/guion en
  error); proyectos pre-2026-07-21 sin `spec.resuelto.json` → `SpecNoDisponible` y
  el guion queda declarado `paquete=stale_legacy` en su header (manda guion+sidecar;
  se limpia al lograr un derivados ok). Re-correr el wizard una vez lo moderniza.
- **El paquete para la IA** = `master.json` + `<video>.guion.md` (+ sidecar de
  marcas y `vistas/`).

## 4. Entornos

### Linux (desarrollo)
- `/mnt/data/transcriber`, venv `.venv/` (python 3.13). GPU RTX 3050 4GB + iGPU AMD.
- llama.cpp Vulkan en `/data/llama-vulkan/` (describir lo prefiere); build CPU en
  `/data/llama.cpp`.
- Correr: `./run.sh` o menú KDE. Crashes en `crash.log`.

### Windows (instalación administrada)
- Instalador: `setup-windows.bat` -> `setup-windows.ps1`. Separa `.bootstrap`,
  `releases/<semver>`, `runtimes/<hash>` y `shared/{models,cache,config,components,tools}`.
  Correr: `run.bat`; debug: `diagnostico.bat`.
- `launcher.py` consulta la última release estable de GitHub, y `updater.py` valida
  manifiesto, tamaño, SHA-256 y cada archivo antes de activar. La release nueva debe
  confirmar su arranque con un nonce; si falla, vuelve a la anterior.
- Un cambio de código reutiliza el runtime. Un cambio de dependencias crea otro runtime,
  pero jamás vuelve a descargar pesos presentes en `shared/cache` o `shared/models`.
- El runtime Windows usa torch/torchaudio 2.8.0 con CUDA 12.8 (índice cu128; se fijan
  juntos y el alineador saca su modelo de `torchaudio.pipelines.MMS_FA` — `tools/build_release.py` es la fuente de verdad): soporta las RTX
  3050/4070 y Blackwell (RTX 5080).
- REGLA WINDOWS: los modelos torch corren en CPU (`hardware.use_gpu_torch()` = False
  en nt) — torch y CTranslate2 chocan por cuDNN si comparten GPU (crash nativo
  diagnosticado). Whisper sí usa GPU (carril CTranslate2 independiente). Flag
  experimental `gpu_torch_windows` en config.json.
- Todos los subprocess van con CREATE_NO_WINDOW + Job Object (`medios._popen` /
  `flags_subprocess` / `popen_gestionado`); os.replace con retry de PermissionError
  (locks de antivirus).
- Los antiguos ZIP manuales fueron retirados. El workflow vigente está en
  `.github/workflows/release.yml` y prueba una instalación Windows completa antes de publicar.

### Servicios online (OpenRouter + Alibaba)
- Keys en `config.json` (POR MÁQUINA — jamás en presets/spec/manifests/zip):
  `openrouter_api_key` (GUI: sección Visión) y `dashscope_api_key` (GUI: fila del
  modelo online, visible al elegir un modelo qwen). `describir.key_para(modelo)`
  resuelve la key según el proveedor (`prov` en MODELS_ONLINE); el pipeline la usa.
- Visión: `qwen/qwen3-vl-30b-a3b-instruct` vía OpenRouter. Determinismo bit-idéntico
  SOLO con provider pinning (deepinfra, allow_fallbacks=false) — toggle en la GUI.
  Caché VLM por chunk en `work/cache/vision/` — re-correr no re-paga.
- Audio (descripción online), DOS proveedores en `describir.MODELS_ONLINE`:
  · **OpenRouter**: Qwen-Omni NO existe ahí (verificado contra /api/v1/models
    2026-07-21: 47 modelos qwen, ninguno con input de audio). Equivalentes: nemotron
    free / gemini-2.5-flash-lite (default, ~$0.11 por 2 h) / gemini-2.5-flash
    (~$0.46) / gpt-audio-mini. Exige saldo ≥ $0.50 para audio.
  · **Alibaba Model Studio (dashscope)**: la familia Qwen-Omni POR API —
    qwen2.5-omni-7b (el mismo del carril local), qwen-omni-turbo, qwen3-omni-flash,
    qwen3.5-omni-flash/plus. Endpoint intl compatible-OpenAI; los omni EXIGEN
    stream=true → rama SSE de `_clip_online`: finish_reason=stop obligatorio
    (truncada/filtrada se RECHAZA), retry solo de streams incompletos, vigilante
    que hace shutdown del socket al cancelar (urllib3 v2: `raw._fp.fp.raw._sock`).
    Precios no publicados de forma estable → la GUI no estima USD.

## 5. Invariantes y gotchas (no romper)

- **Entorno pinneado**: transformers <5 (5.x rompe audeering), numpy 2.4.6,
  ctranslate2 4.8.1. El core whisper NO usa torch/transformers. emotiefflib se
  instala `--no-deps` (su opencv-python pisa el cv2 de mediapipe) + `pip install onnx`.
- **Duración inmutable** en gate.py: atenuar, nunca cortar.
- **Timestamps = autoridad**: los pone el pipeline (MMS / ventanas / offsets
  validados), nunca un modelo. Los eventos VLM devuelven offset_s RELATIVO validado.
- **Medir, no interpretar**: los módulos guardan hechos crudos; la interpretación es
  del orquestador (IA).
- **Codex CLI**: SIEMPRE por stdin y con modelo explícito:
  `cat prompt.md | codex exec --skip-git-repo-check -m gpt-5.6-sol` (sin -m cae a
  5.5; como argumento se cuelga). Reviews/diseños van a `three-brain-out/<fecha-tema>/`
  y el veredicto a `three-brain-out/log.md`.
- **Flujo de trabajo del proyecto**: features grandes se diseñan con Codex hasta
  READY, se implementan, y la implementación se re-revisa hasta READY. Los fixes se
  verifican con los repros exactos del reviewer.
- **Skill /clipear**: `~/.codex/skills/clipear` es un symlink a la de `.claude` —
  editar SOLO la de `.claude`; no volver a convertirla en copia.
- **Guion «JSON manda»**: el sidecar de marcas es la ÚNICA fuente de verdad; el
  .md es vista regenerada; los prompts se editan solo desde la UI del timeline.
  No proponer sincronización bidireccional .md→JSON (decisión de Gabriel, 2×).
- **Registro de marcas COMPARTIDO**: siempre `marcas.registro_compartido()` —
  jamás instanciar `Registro` directo desde una vista nueva.
- **Paths = localizadores**: la identidad de un medio SIEMPRE es el fingerprint
  (size+hash_muestreado+inventario). Los videos de Gabriel se MUEVEN de carpeta
  después de extraer (Windows/OneDrive) — toda feature nueva debe tolerar eso.
- **config.json es por máquina** (hardware, calibración de mirada, API keys) — no se
  copia entre PCs ni va en el ship zip. `av_offset_s` antiguo se ignora.
- **Reproductor del preview** (§3.1): NO volver al esquema de un ffmpeg por frame;
  todo apagado pasa por `wizard._stop_preview()`; los `available()` de análisis usan
  find_spec y NO deben importar torch/transformers (arranque de la GUI).
- **Código vivo**: la GUI no recarga .py — reiniciar la app tras editar.
- **Velocidad = el mismo reloj en los dos extremos**: el audio se estira (rubberband/
  atempo) para que FFplay siga siendo el maestro; el video decodifica a `VS_FPS/rate`.
  Nunca silenciar por debajo de `preview_audio_max_rate` (el usuario debe oír lo que
  dicen a ×2–×4); a ×1 la línea de ffmpeg es EXACTAMENTE la de siempre (sin filtro).
  `AudioClock.position()` sigue devolviendo None con muestra vieja (> 0,5 s de pared).
  El cambio de velocidad es una re-sesión con debounce, sin hilos ni timers nuevos.
- **`trims.json` es el único documento de recortes**: los carriles de recortes, de
  fábrica o del usuario, son `lanes` del mismo archivo; la capa `topics` es una sola
  (los carriles por profundidad son presentación); `views/lanes.json` es solo orden y
  se reconstruye. Los cambios de esquema son aditivos (`accepted`, `lane`, `lanes`,
  `kind: "ai"`, `layers: [...]`) y todo archivo antiguo carga sin migración. La fusión
  de solapes nunca cruza carriles ni estados `enabled`.
- **Modo Montaje = mismo editor, otro reloj**: `EditorMedios.mapa_tiempo` es la única
  frontera entre tiempo de secuencia (timeline, playhead, reloj, loop) y tiempo fuente
  (sesión de video, audio, frames, prefetch). Todo lo que pida un frame o arranque
  audio pasa por `_src_of`; todo lo que mida la línea pasa por `_dur()`. Nunca mezclar
  los dos relojes en un mismo cálculo, y nunca escribir el montaje fuera de
  `MontageController.save` dentro de `transact`.
- **Todo cambio escrito desde el timeline queda en el historial**: si añades un punto
  de escritura, envuélvelo en `LayersController.transact` (o registra en el hilo de UI
  con el `before` tomado antes del worker) y prueba su undo/redo. Restaurar siempre por
  los caminos de guardado, nunca escribiendo archivos a mano. En `doc_ids`, primero lo
  principal (`trims`) y después lo que lo acompaña. Deshacer va al revés: si falla a mitad, lo
  principal aún no se ha tocado.
- **Un borrador no se reescribe**: los ajustes van en `views/draft-edits.json` y valen por clave para toda
  propuesta del mismo ámbito (`scope`). Los de otro ámbito esperan en `others` y no se pierden. El
  borrador solo deja de valer si cambia `said`, la huella de lo que se dice. Los que no la llevan se
  reconocen por su base, y `views/draft-bases.json` guarda qué bases equivalen al cambiar de sesión.
  `applied` dice qué cortes puso. Los borradores no entran en las versiones del proyecto, así que
  `DraftReview.recover()` los pone de acuerdo con los cortes al abrir una. `unread` son los tramos que
  la persona cambió y ninguna revisión ha leído.
- **Un archivo ilegible no se pisa**: antes de escribir otro, `editorial_io.keep_aside` deja a su lado una
  copia `<nombre>-dañado-<fecha>.json`, y la app lo dice. Vale para cámaras, ajustes del borrador,
  montaje, shorts y marcas.
- **La carpeta del proyecto no se recrea**: `project_ui` la vigila (`watch_project`, `forget_project`) y
  lo que se guarda dentro crea sus carpetas con `editorial_io.make_folder`, no con `mkdir`. Si la carpeta
  se movió o su disco se desconectó, lanza `FileNotFoundError` en vez de crear otra vacía en el mismo sitio.
  `Project.gone` y `Project.moved` dicen si falta y adónde fue. `reserve` comprueba el bloqueo en cada
  guardado, porque el disco pudo desconectarse y volver.
- **Cada original se comprueba por su huella**: el manifiesto guarda `sources`, `{ruta: huella}`. Es
  opcional: un proyecto antiguo lo recibe en el siguiente cambio real. Si al abrir no coincide,
  `Project.prepare` lanza `ChangedMedia(paths)` con los que han cambiado. Los errores del disco se
  enseñan con `editorial_io.explain(error)`, en español.
- **Teclas**: ningún `bind_all`; un solo `<Key>` en el toplevel con guarda de foco
  (jamás despachar con el foco en un Entry/Text) y solo el editor activo. Toda tecla
  se resuelve por `keymap.current()` (lookup O(1)); las acciones se identifican por id
  estable (`keymap.ACTIONS`), nunca por keysym en los handlers.
- **El layout del editor no se mueve con texto**: el pie de `EditorMedios` tiene
  altura FIJA (dos renglones; lo que no entra se recorta) y el detalle del item
  de capa bajo el mouse va a `LayerDetailBar` (canvas de altura constante en la
  fila 4 de `editor.f`, libre para el dueño). Nunca escribir texto de hover en
  `editor.status()`: el wrap cambiaba la altura del pie y el timeline y el preview
  (filas elásticas) saltaban con cada movimiento del mouse.

## 6. Cómo verificar (headless)

En Windows (instalación administrada): `runtimes\win-py313-*\Scripts\python.exe -B -m unittest discover -s tests`, con
`shared\tools\ffmpeg` en el PATH para que corran los tests de exportación (54 tests el
2026-09-06). En Linux:

```bash
cd /mnt/data/transcriber
.venv/bin/python -m py_compile app.py pipeline.py vision.py marcas.py medios.py \
    consolidar.py vistas.py wizard_extraer.py describir.py \
    editor_medios.py marcar.py guion.py
# smoke del pipeline con video sintético: ver los tests de las sesiones en el
# historial; espeak-ng genera voz para whisper, ffmpeg lavfi genera video.
# GUI: hay display en esta máquina — instanciar App() y update() funciona.
```

CLIs útiles: `python vision.py motion <video>` (scan+plan sin red),
`python describir.py <wav> --smoke --online [MODELO]` (valida la API de audio del
proveedor del modelo: OpenRouter o Alibaba), `python marcas.py <video>` (inspección
de marcas), `python vistas.py generar|dossier <master>`,
`python edl.py validar|render|cutview`.

## 7. Estado actual y pendientes

La especificación antigua decía 3–4 bloques de hasta 70 minutos. Se corrigió a
la regla que ya ejecutaban el validador y la skill: número variable, máximo 50
minutos, objetivo hasta 45. No se cambió el algoritmo para esa corrección documental.

Las capas manuales están disponibles antes de inferir mediante un contexto de
medio que nunca se publica como master. Al aparecer la metadata real se adoptan
por fingerprint. Las eliminaciones de items y descendientes quedan protegidas
frente a respuestas AI posteriores, además de las correcciones y capas borradas.

### Navegación tipo editor — diseño 2026-09-06, en implementación por fases

Diseño y prompt por fases en [diseno-navegacion-editor.md](diseno-navegacion-editor.md).

- **Fase 1 (hecha)** — velocidad ×1/×2/×3/×4/×8 (§3.1). Medido en el VOD de referencia
  con `tools/benchmark_preview.py --rates 1,2,3,4,8 --seconds 20` (ver
  `mediciones-reproductor.md`): ×2–×4 sin respawns y 29,9 frames/s de pared; ×1 sin
  regresión frente al código anterior medido con el mismo script (mediana −25 ms, P95
  ~41 ms en ambos; los 34 ms de P95 de la tabla histórica salen del muestreo de 3 s).
  **Puerta no cumplida:** el cambio de velocidad en vivo tarda ~1,0 s hasta el primer
  frame nuevo (150 ms de debounce + ~850 ms de primer frame de una sesión nueva sobre
  HEVC 3360×1080), contra los ≤ 400 ms del diseño §5. No se aflojó la puerta: es el
  coste de la re-sesión que el diseño exige, igual que un seek; reducirlo pide otro
  diseño (solapar la sesión vieja con la nueva).
- **Fase 2 (hecha)** — keymap configurable y Ajustes → Atajos (§3.1). Migración 1:1
  de las teclas anteriores; las acciones de las fases 3–7 ya tienen id y acorde por
  defecto en `keymap.ACTIONS`, sin handler todavía (la tecla no hace nada hasta que
  llegue su fase).
- **Fase 3 (hecha)** — navegación: fotograma, bordes y silencios por bisect, ir a
  tiempo, inicio/fin y zoom de la selección, seguir/centrar, saltar recortes.
- **Fase 4 (hecha)** — edición sobre el item seleccionado (dividir, recortar
  inicio/fin, empujar, item anterior/siguiente, aceptar y aceptar-y-seguir) y
  deshacer/rehacer de todo lo que escribe el timeline, incluidas las importaciones.
- **Fase 5 (probada, sin ganancia)** — hwaccel d3d11va: peor a ×1, igual a ×4, primer
  frame más lento; queda `off` sin código (§3.1).
- **Fase 6 (hecha)** — selección múltiple, herramientas Selección/Corte, marquesina,
  arrastre del conjunto, recorte por bordes con afordancia, `persist_many`,
  `coalesce`. Medido en el smoke (medio sintético de 8 s): mover 120 recortes
  seleccionados en una escritura, 43 ms hasta redibujar; hover con 5.000 recortes
  solapados, 2,2 ms por evento consultando ≤ 334 items del índice, nunca la lista entera.
- **Fase 7 (hecha)** — lanes de `trims.json` con carga de archivos antiguos, carriles
  por profundidad de `topics`, `views/lanes.json`, «Añadir capa» de dos tipos (Ctrl+N),
  `kind: "ai"`, respuestas con varias capas, «Preparar revisión editorial» (Tarea 4).
- **Cerrado:** las siete fases del diseño están implementadas; 0.3.3 preparada.

### Tarea 4 sobre un bloque real — 2026-09-07 (0.3.5)

Primera pasada 1 real (28 temas, 39 subtemas): `editorial_topics.validate` ajusta el
padre primero y en un mapa real casi todos los bordes se mueven, así que el subtema
que comparte borde con el padre debe seguirlo (se localiza el rango padre por sus
bordes `proposed` y el borde huérfano apunta al borde ajustado del padre). Pendiente:
completar el ciclo (pasada 2 y recortes) con la app reinstalada en 0.3.5.

### Montaje por temas con la AI — plan en [plan-montaje-ai.md](plan-montaje-ai.md)

Seis fases: A panel derecho con un solo «Preparar para la AI ▾» y estado del ciclo
visible; B Tarea 2 «modo profundo» con lane `ai-deep`; C el hijo exportado hereda
temas y capas por `map_range` y «Abrir el video recortado»; D timeline de montaje
(`views/montaje.json`, clips, pistas de video V1/V2…, preview por re-sesión,
`export_montage`); E Tarea 5 «Montaje por temas» (pedido, transcript con temas
intercalados, propuesta, bucle con junction cards); F EDL/FCPXML para Resolve.

- **Fase A (hecha, 0.3.6)** — panel reordenado en el orden del flujo; `Preparar para
  la AI` + flecha (`tk.Menu` con las variantes; click = «Revisión completa» =
  `_prepare_editorial`); «Preparar capas para AI» eliminado (`views/layers.json` se
  escribe en `_after_write` y en cada Preparar); «Preparar revisión AI» pasa al
  desplegable como «Solo recortes»; `Exportar con recortes`, `Exportar bloques`,
  `Revisar bloques`, `Capas…`, `Reanudar`. `_refresh_child_mode()` OCULTA
  (`grid_remove`) «Procesar pistas» y «Exportar bloques» en un hijo y muestra el
  primero como «Cancelar» solo mientras hay worker vivo. Etiqueta `cycle_label` =
  `editorial_cycle.status(views, layers_digest, last_error)`: `layers_digest` sale de
  `editorial_layers.snapshot_value` (la foto sin escribirla) y el pedido de recortes
  lleva ahora `source_layers_digest:` en `trim-agent-request.md`; el último error de
  importación (`_worker_label` que empieza por `import`) se muestra hasta el import
  válido siguiente; se refresca en `_refresh_plan_buttons` (= tras cada escritura del
  timeline), tras cada import y en el sondeo de 2 s. Tooltips en todos los botones.
  Dos arreglos de paso: una importación a mano sella el stamp del archivo
  (`_mark_imported`) para que el sondeo no lo reimporte (antes producía un «pasada
  fuera de orden» espurio), y `_on_trims_loaded` descarta un documento con revisión
  menor que el vivo (el worker lo había leído antes de una edición del timeline);
  `podcast_export` reintenta el `os.rename` final ante un `PermissionError`
  transitorio de Windows.
- **Fase B (hecha, 0.3.7)** — Tarea 2 «modo profundo». `editorial_trims`: `MODES`,
  `DEEP_LANE` (`ai-deep`, «Cortes profundos (AI)», `#b5638a`, declarado con
  `ensure_lane` al importar: esquema aditivo), `agent_request_markdown(mode=)` escribe
  `mode: deep` / `lane: ai-deep` y el objetivo del modo profundo (incluida la lista de
  lo que NUNCA es motivo); `validate_proposal` acepta `mode` (`content|deep`) y `lane`
  en la cabecera y rechaza cualquier lane que no empiece por `ai` (la AI jamás escribe
  en «main» ni en carriles del usuario), prefija `reason` con «[profundo] »;
  `merge_proposal` reemplaza SOLO los cortes de la AI del carril de la propuesta (una
  pasada normal no toca los profundos y viceversa) y guarda `mode`/`lane` en
  `document["ai"]`; `_cut_marker` marca «propuesto por la AI (profundo)» en
  `trim-review.md`. UI: «Recortes profundos» en el desplegable (`_prepare_review(mode=
  "deep")`); el carril nuevo se ordena entre `trims:ai` y `trims:main`.
  `editorial_cycle` lee `mode: deep` del pedido y el nombre del carril del import; una
  propuesta solo cuenta para un pedido si es estrictamente posterior a él (`_after`).
  `tests/test_deep_trims.py` (4 tests) y bloque nuevo en el smoke.
- **Fase C (hecha, 0.3.8)** — el hijo hereda temas y capas. `editorial_projects.
  derive_layers(parent_layers, mapping, child_fingerprint, child_digest, parent_digest)`
  (puro): por rango `map_range` → intersección con los segmentos conservados y
  traslado (un rango que cruza un recorte queda en dos contiguos, `source_range`
  por tramo), items sin rangos se omiten con sus descendientes
  (`derived_from.dropped_item_ids`), `item_id`/`layer_id`/estado/`edited`/
  `deleted_item_ids` se conservan, `media_fingerprint` y `source_master_digest` son
  los del hijo, `revision` 0. `publish_child(..., layers=, lane_order=)` valida cada
  capa contra el master del hijo y escribe `layers/<id>.json` + `views/lanes.json`;
  `export_plan(..., layers=, lane_order=)` las entrega (Automático pasa
  `store.visible()`). `trims.json` y el sidecar de marcas NO se propagan. UI: tras
  «Exportar con recortes» con un solo archivo, `_offer_open_export` muestra «Abrir el
  video recortado» en la caja RECORTES → `editor.cargar(video)` y el descubrimiento
  por huella carga el hijo; sin candidatos, `_pending_child_master` carga el master
  que escribió la exportación. Tests en `test_projects.py` (capa con rango dentro de
  un recorte, rango que cruza, jerarquía, ffmpeg real: el hijo contiene `layers/` y
  `lanes.json`); el smoke exporta con capas, pulsa el botón y comprueba los rangos
  remapeados de la capa de temas.
- **Fase D (hecha, 0.3.9)** — timeline de montaje. D1 `editorial_montaje.py` (puro):
  `editorial-montaje/1` con `media` (identidad), `duration_source`, `target_seconds`,
  `tracks` (`V<n>`; un documento sin `tracks` los deriva de sus clips + `V1`), `clips`
  (`clip-NNNNNN`, `track_id`, `source_ini/fin`, `seq_ini`, `label`, `topic_ids`,
  `origin` ai|user, `state`, `edited`, `reason`, `confidence`, `junction_note`),
  `analysis`; `validate_document` (identidad, finitos, ids, sin solapes en la misma
  pista, `next_id`), `save_document` (revisión +1, identidad de dicts), `flatten`
  (por intervalos elementales manda la pista más alta; tramos contiguos del mismo clip
  se funden; `gaps=True` conserva los huecos con sus `seq_*` colocados, sin él se
  recompactan: es lo que exporta), `total_seconds`/`extent`, `seq_to_source`/
  `source_to_seq` (lista), `SequenceMap` (bisect), `add_clip` (`at=None` al final),
  `split`, `move` (`insert`: sale de su pista con ripple, entra en el borde más cercano
  y desplaza los de después; `overwrite`: recorta/parte/borra lo que tapa), `trim_edge`
  acotado por `edge_limits`, `remove(ripple)`, `ripple_close_gaps`, `shift_clips`
  (conjunto sin ripple, valida solapes), `ensure_track`/`ensure_spare_track` (siempre
  una vacía encima), `set_state`, `update_clip`, `clip_edges`, `ordered_clips`,
  `content_digest`. D4 `podcast_export.export_montage`: un archivo con `-ss origin -t
  duration` y `filter_script(kept=tramos en orden de secuencia)`; tolerancia 2 frames +
  1 por junta; `exports.json` `editorial-montage-export/1` con `pieces`; hijo con
  `publish_child(..., chronological=False)` (`time_map(chronological=False)` admite
  orden libre y repetidos). D2/D3: `EditorMedios.mapa_tiempo` (None = Fuente):
  `_dur()` reemplaza `info["duracion"]` en regla/zoom/loop/nav, `_src_of(t)` traduce
  el playhead a fuente para frames, prefetch y mute/solo; `_play` arranca la sesión en
  `source_t` del tramo y guarda `_piece`; `_anim_tick` convierte el reloj de audio
  (fuente) a secuencia y al fin del tramo re-arma desde `siguiente()` (o para);
  `_datos_vista` mapea cada píxel a su tramo fuente (waveform en tiempo de secuencia
  con la envolvente global; sin tiles en este modo). `MontageController` (ver §3),
  `LayersController` gana el documento `montaje` (`_doc_snapshot/_doc_restore` →
  `montage.restore`, None = borrar el archivo) y `_after_write` refresca el montaje.
  Workspace: `mode_bar` Fuente|Montaje en la col. 4 del transporte, `_action`/`_hover`/
  `_menu_items`/`_supported_actions` despachan por modo, caja MONTAJE con estado y
  «Exportar montaje», `montage.load` en `layers_loaded`. Keymap: grupo «Montaje»
  (`view.mode_montage` Ctrl+M, `montage.add_selection` Ctrl+Shift+A, `add_topic`
  Ctrl+Shift+T, `reveal_source` Ctrl+Shift+R, `move_up/down` Ctrl+Shift+↑/↓, `export`).
  Tests `tests/test_montaje.py` (11: modelo, undo/redo con `HistoryStack`, export real
  no cronológico con hijo) y bloque del smoke (tres clips, arrastre a V2, waveform,
  preview con salto de tramo, Ctrl+Z/R, split, X, Tab, revelar; `--screenshot`).
  Pendiente conocido: el preview acepta ~1 s por junta (re-sesión); el proxy
  pre-renderizado queda como mejora.
- **Fase E (hecha, 0.4.0)** — Tarea 5 «Montaje por temas». En `editorial_montaje`:
  `prepare(root, master, snapshot, document, target_seconds, tolerance, min/max_clip,
  topics_layer)` escribe `montaje-request.json` (`editorial-montage-request/1`:
  `request_id`, digests de master/capas/montaje, `pass_required` = pasada actual + 1,
  límites), `montaje-agent-request.md` (`request_markdown`), `montaje-transcript.md`
  (`montage_transcript`: intervenciones con IDs + encabezados `## ▶ Tema/Subtema: …
  (id)` y `## ◀ fin`, ordenados por tiempo), `montaje-signals.md` (`signals_markdown`:
  picos de risa > 2 s con conf ≥ 0,9 y arousal z > 1,5 + niveles por intervención) y,
  con clips, `montaje-current.md` (`current_markdown` + `junction_cards`: últimas/
  primeras 12 palabras, salto firmado, temas a cada lado, borde dentro de palabra o
  risa, pregunta sin respuesta). `validate_proposal` (`editorial-montage-proposal/1`):
  identidad y digests incluido `montage_digest` = `content_digest` del montaje vivo,
  `pass` = `pass_required`, clips no vacíos, `keep` → clip existente, bordes ajustados
  con `snap_boundary`, IDs de intervención, límites de clip (avisos), tramos fuente
  repetidos solo con `repeat` + motivo, total fuera de tolerancia = aviso global.
  `merge_proposal`: protegidos = `origin != ai` o `edited` o `accepted` (se quedan
  donde están), los demás de la AI se van, `keep` de un clip no protegido lo reubica,
  los nuevos van a `V1` en orden saltando los tramos ocupados por protegidos;
  `analysis` guarda `request_id`, `pass`, `title`, `sections`, `notes`,
  `ai_clip_ids`. `import_proposal` persiste, escribe `montaje-pass<n>.json`, sube
  `pass_required`, actualiza `montage_digest` y regenera `current`/`agent-request`.
  UI: opción «Montaje por temas» (`_prepare_montage`, campo de minutos en la caja
  MONTAJE persistido como `montage_target_minutes`), sondeo de `montaje.proposed.json`
  → `_import_montage` (historial «importar montaje de la AI» con `before` del doc
  `montaje`), `Importar JSON` enruta por schema; `editorial_cycle` ya conocía los
  estados. `SKILL.md`: Tarea 5 completa (§8.3 del plan). Tests `TaskFiveTests` (3) y
  bloque del smoke (pedido → propuesta con `keep` + clip nuevo → import protegido →
  Ctrl+Z/R).
- **Fase F (hecha, 0.4.0)** — `editorial_montaje.to_cmx3600(doc, fps, reel)` (un
  evento V + AA por tramo aplanado, timecodes NDF por fps redondeado) y
  `to_fcpxml(doc, media_path, fps)` (FCPXML 1.9: un `asset` = el video fuente, una
  `sequence` con un `asset-clip` por tramo). `export_montage` los escribe siempre
  junto al video (`montaje.edl`, `montaje.fcpxml`) referenciando el video FUENTE, no
  el renderizado; sin opción en «Salida» (coste cero, decisión por defecto). Test con
  golden mínimo y XML parseado.
- **Probado con el proyecto real (solo lectura, 2026-09-07):** `projects/001/editorial`
  es un HIJO (42:34, dos pistas, 30 temas en una capa, 100 recortes, 3 de la AI);
  `editorial_cycle.status` en 15 ms dice «Recortes de la AI importados: 3»;
  `montage_transcript` genera 7.807 líneas con 34 encabezados ▶ y `signals_markdown`
  2.697 líneas en 0,01 s; `derive_layers` con 96 segmentos conserva los 30 temas.
  Falta el ciclo completo con la AI y la exportación real del montaje en la app
  instalada (Gabriel).

### Timeline estable y panel ajustable — 2026-09-06 (0.3.2)

El pie de estado del editor tiene altura fija y su wrap sigue al ancho real de la
ventana. El detalle del item de capa (color de origen/capa, capa, etiqueta, estado,
tramos y comentario recortado con «…») vive en `LayerDetailBar`, una barra de altura
constante entre el timeline y el status; sin mouse encima muestra el item
seleccionado o la ayuda. El panel derecho de Automático se redimensiona arrastrando
el divisor (mínimo 292 = ancho inicial, el editor conserva 620 px; doble click
restaura; el ancho se guarda en `config.json` como `automatico_panel_width`).
Los helpers de texto (`clock`, `ranges_summary`, `elide`) son puros y viven en
`editorial_layers.py` para que los tests no necesiten Tk ni CustomTkinter.

**Formatos de salida** (`podcast_export.FORMATS`, selector «Salida» del panel, clave
persistida en `config.json` como `export_format`): `share` (H.264 con todas las voces en una
pista, sin proyecto hijo; viene elegido si suenan varias pistas y no se exporta por bloques),
`h264` (una pista por micro; viene elegido en los demás casos, y si lo elige la persona se
guarda como `h264-elegido`, porque `h264` a secas es el valor inicial de la configuración),
`hevc` (x265 CRF 22, `hvc1`), `prores` (prores_ks 422 HQ 10 bits + PCM 24 en `.mov`) y
`copy` (`-c copy`). La copia mueve cada límite entre bloques al fotograma clave anterior
(`keyframe_before` = seek por índice con `ffprobe -read_intervals T%+#1`, en el reloj
del contenedor: `t0 + t_proyecto`), compartido por ambos bloques; los hijos y
`exports.json` (`t_ini`, `requested_t_ini`, `shift_seconds`, `format`) llevan el corte
REAL. Rechaza recortes (unir segmentos exige recodificar). El id de carpeta incluye el
formato salvo para `h264`, así una exportación previa conserva su nombre.

### Canales en el XML para Premiere

Comprobado importando en Premiere 2027. `sourcetrack/trackindex` de un clip de audio cuenta **canales** del
archivo, no pistas: la segunda pista estéreo de un MP4 de OBS empieza en el 3. Cada canal es una `<track>`.
Las dos de una pista estéreo llevan `premiereTrackType="Stereo"`, `totalExplodedTrackCount="2"` y su
`currentExplodedTrackIndex`, y Premiere las une. De una pista con más de dos canales solo encuentra el primero,
salvo que `file/media` tenga un `<audio>` con `channelcount` 1 por canal.

### Reproductor — objetivo E

Reloj de salida de FFplay, warm-up sin audio prematuro, preview 30 fps/tick 16 ms,
cachés exactas acotadas y waveform persistente por contenido. VOD real de casi tres
horas en Windows, arranques 0/30/90 min: error mediano 1,19–1,44 s → 20–24 ms,
P95 absoluto ≤35 ms. Saltos repetidos ~1.780 → 10–11 ms; zoom 25,8 → 3,9 ms.
Medición, límites y comandos: [mediciones-reproductor.md](mediciones-reproductor.md).
73 unittest y smoke App/Tk; FFplay real en prueba de protocolo, dispositivo real
en benchmark. No se promete latencia constante para seeks HEVC nuevos.

### Descubrimiento — objetivo D

`editorial_catalog.py` escanea masters (omite runtimes, releases, tracks y enlaces),
cachea fingerprint/digest por tamaño+mtime y revalida el candidato antes de abrir.
Catálogo relativo en `.transcriptor/catalog.json`; reconstrucción tras borrado o
corrupción, deduplicación de copias equivalentes, selector ante versiones distintas.
No migra ni reescribe masters, marcas o recortes existentes. Los hijos nuevos se
descubren en `podcast-*/projects/`. La UI descarta resultados de otro medio mediante
generación y evita ejecutar inferencia sobre un master derivado. 69 tests y smoke
de importación automática con App/Tk en Windows.

### Temas — objetivo C

`editorial_topics.py`: petición con ámbito, ID de ciclo y digests de master/capas.
Primera pasada ajustada ≤1,5 s contra palabras y risas; segunda ligada al digest del
mapa y con cobertura exacta de sus IDs fuente. Recurrencias en un item multirrango,
jerarquía validada, publicación como capa; correcciones humanas preservadas.
`topics.proposed.json` detectado por el poll de la UI. 66 tests, incluidos orden de
pasadas, recurrencia, respuestas incompletas/obsoletas y tiempos no finitos.

### Capas — objetivo B

`editorial_layers.py` define `editorial-layer/1`, almacenamiento con revisión,
conflicto externo y tumbas para borrados. Adaptadores derivados para marcas,
bloques y recortes. `editorial_layers_ui.py` centraliza gestos, menús, tooltip,
editor de rangos/comentarios y administrador de capas. Se retiraron los gestos
duplicados del antiguo carril de recortes de Automático. El editor Manual mantiene
su carril de marcas usando el mismo Registro. Panel de Automático desplazable.
Validación: 62 tests y smoke App/Tk con gestos, persistencia y eliminación de capa,
pedidos del autor y creación de recorte mediante el adaptador.

### Proyectos modulares — 2026-09-06, objetivo A

`editorial_projects.py` deriva sub-masters por intersección con segmentos conservados,
divide eventos y reconstruye texto/referencias sin palabras eliminadas. Conserva
arousal, valencia/dominancia y valores de intensidad con baselines del padre.
Exportación atómica del video junto a `projects/<ordinal>/editorial/`. Audio para RMS
del hijo extraído con manifest y hash, sin inferencia. Ver diseño modular.
Validación: 57 tests (FFmpeg real, dos pistas, recortes, nieto, checkpoint) y App/Tk
real en Windows: importación, metadata, salto y zoom, inspección visual del preview.
El smoke detectó que el arranque sí importaba modelos: `gate.vad_available` importaba
Silero y las sondas de Ajustes cargaban torch/CT2. Ahora se comprueba presencia sin
importarlos; el chequeo del backend ocurre al procesar o redetectar explícitamente.

### 7.0b Sesión 2026-09-06 (2ª) — Recortes: silencios, carril interactivo, AI y corte

Pedido de Gabriel: que el análisis de «dónde no hay voz» NO edite nada de inmediato, sino
que proponga tramos «de aquí a aquí» visibles en el timeline (sistema de capas/selección
existente), ajustables con el mouse; que la AI haga una segunda pasada editorial sobre el
bloque ya acortado; y que solo un botón «cortar» aplique todo. Implementado y verificado
con tests (54 OK, incluida exportación real con FFmpeg) y smoke de la UI real con gestos
simulados:

- **`editorial_trims.py`** (nuevo): `analyze_silences(master, audio_paths, params)` une
  palabras (colchón 0.10/0.20 s) y risas (0.25 s) de TODAS las pistas, saca huecos ≥
  `min_gap` (default 1.0 s, incluidos aire inicial/final), conserva `keep_before/after`
  (0.3 s) y mide la ACTIVIDAD RMS del hueco por pista (`medios.envolvente` sobre
  `tracks/<id>/audio.flac`, buckets de 50 ms, piso = percentil 20): huecos con más de 12 dB
  sobre el piso quedan propuestos pero DESACTIVADOS (confianza 0.4). Documento
  `views/trims.json` (`editorial-trims/1`, identidad = fingerprint del medio, no digest del
  master): recortes con `origin` silence/ai/user, `enabled`, `edited`, `reason`,
  `evidence`. `apply_silence_analysis` reemplaza solo los de silencio NO editados y
  conserva ids + estado activado de los huecos idénticos. `enabled_intervals` = UNIÓN de
  los activos (se permiten solapes); `kept_segments` = complemento dentro de un bloque
  (restos < 0.1 s se funden). `BoundaryIndex` (bisect) avisa bordes dentro de
  palabra/risa. Propuesta de la AI `views/trims.proposed.json`
  (`editorial-trims-proposal/1`, exige `source_master_digest`): `validate_proposal` ajusta
  cada borde hasta 1.5 s con `editorial_chunks.snap_boundary` (público, con intervalos
  precalculados), valida `chunk_id`/utterances, avisa sin motivo; `merge_proposal`
  reemplaza los recortes de la AI no editados (idempotente por digest). Paquete de revisión:
  `views/trim-agent-request.md` + `chunks/<id>/trim-review.md` (o `views/trim-review.md`
  sin plan) = conversación del bloque con `⟂ RECORTE` intercalados + tema/resumen/
  topics/subtopics del chunk.
- **`podcast_export.export_plan(..., trims=)`**: por bloque calcula los segmentos
  conservados y arma un script `split`/`trim`/`setpts=PTS-S/TB` (NO `STARTPTS`: una pista
  con offset OBS conserva su desfase en el primer segmento) + `concat` (rellena con
  silencio el redondeo A/V por segmento → sin deriva). Script por archivo (límite de
  32k de la línea de comandos en Windows); `filter_script_option()` sondea
  `-/filter_complex` (FFmpeg ≥ 7; el build 2026 ya no tiene `-filter_complex_script`).
  `-t` de ENTRADA limita la lectura al bloque. `document=None` → un bloque con todo el
  medio (`editorial_trims.whole_plan`). Carpeta `podcast-<digest(plan+recortes)>` con
  `accepted-trims.json`; tolerancia de duración = 2 frames + 1 frame por segmento.
- **`editor_medios.py`**: hooks nuevos y genéricos — un carril extra puede declarar
  `gesto(fase, e, g, y0)` (press/motion/release/doble; si `press` devuelve True captura el
  botón izquierdo y no mueve el playhead) y el dueño `teclas_extra(e)` se consulta antes
  que las marcas; `_carril_en(y)`; tecla Escape bindeada.
- **`automatico_ui.py`**: carril «recortes» (26 px, debajo del de bloques): azul =
  silencio, violeta = AI, naranja = usuario; desactivado = contorno punteado; seleccionado
  = borde blanco + handles; borde rojo = cae dentro de palabra/risa; proyección rayada
  sobre las pistas; LOD por píxel a partir de 400 recortes visibles. Gestos: click
  selecciona, arrastrar mueve, bordes del seleccionado estiran, arrastre en vacío crea
  (naranja), doble click y `X` activan/desactivan, `Supr` borra, `Esc` deselecciona,
  hover = tooltip, click derecho = menú (activar, borrar, ir al inicio/final, escuchar
  desde 2 s antes, crear 1 s). Cada mutación persiste `trims.json` (atómico). Panel
  RECORTES: «Analizar silencios» (mín/margen), estado, «Preparar revisión AI» (desde
  0.3.6 vive en «Preparar para la AI ▾ → Solo recortes»), «✂ Cortar y exportar» (hoy
  «Exportar con recortes»), «Saltar recortes al reproducir» (re-arranca la sesión al
  final del recorte activo; ayuda de revisión, no el render). `Importar JSON de la AI` enruta por `schema`;
  el poll de 2 s también detecta `trims.proposed.json`. Los recortes se cargan al terminar
  la corrida o al abrir proyecto (hilo silencioso: valida identidad + arma el índice).
- **Skill `skills/transcriptor/SKILL.md`**: Tarea 1 (bloques; ahora pide `topics`/
  `subtopics`) y Tarea 2 (recortes de contenido): NO proponer recortes por humor subido de
  tono, lisuras, términos discriminatorios ni comentarios ofensivos (post lo quita);
  criterio = aporte a la conversación (tangentes, balbuceo, arranques en falso, charla
  técnica); conservar diversión, continuidad y setups; ante la duda no recortar.
- Tests nuevos `tests/test_trims.py` (13): heurística, actividad, reanálisis, documento,
  unión/segmentos, propuesta (snap, rechazos, merge idempotente), paquete de revisión,
  script de filtros y exportación real (recortes frame-accurate, 2 pistas con offset,
  recorte que cruza la frontera de bloques). Para correrlos en esta PC hay que poner
  `shared\tools\ffmpeg` en el PATH (fuera de la release, `app_paths.TOOLS_DIR` apunta a
  `tools/`; sin ffmpeg esos tests se saltan).

Pendiente: probar con el VOD real (calibrar `min_gap`/margen y el umbral de actividad de
12 dB con audio de verdad); Linux con ffmpeg < 7 usa `-filter_complex_script` (sondeo, no
verificado allí todavía).

### 7.0 Sesión 2026-09-06 — instalación Windows real (release 0.2.0)

Hecho en la PC de Gabriel (RTX 4070 Laptop 8 GB, 32 hilos, 63 GB RAM), verificado con la
app instalada (`run.bat`) y con `tests/` (41 OK):

- **Arranque roto** («la release instalada no coincide con su manifiesto (sobran:
  `__pycache__/...`)»): el launcher importaba `release_state`/`updater` y Python escribía
  bytecode dentro de `releases/0.2.0`, y la verificación exacta lo rechazaba. Fix doble:
  `bootstrap.py` lanza el launcher con `-B` + `PYTHONDONTWRITEBYTECODE`, y
  `updater.verify_installed_release` ignora `__pycache__`/`.pyc` al arrancar
  (`strict=False`); al instalar sigue estricto (`strict=True`) → repara y deja la release limpia.
- **MMS fallaba** («'NoneType' object has no attribute 'write'»): con `pythonw` no hay
  consola y `sys.stdout/stderr` son `None`; tqdm (descarga de torch.hub) muere al escribir.
  `app._ensure_std_streams()` redirige ambos a `shared/logs/salida.log` (rota a 5 MB,
  `TQDM_MININTERVAL=5`). El modelo MMS ya quedó en `shared/cache/torch`.
- **Reanudar repetía Whisper**: el paso `transcribe_X` (Whisper+MMS) era atómico; si MMS
  fallaba se descartaba todo. Ahora `whisper_X` publica `tracks/X/words.whisper.json` +
  `utterances.whisper.json` en cuanto termina y `align_X` (MMS o copia si está desmarcado)
  produce `words.aligned.json` + `utterances.json`. Tras validar los archivos finales,
  `finish_whisper` retira los dos temporales si coinciden con el manifest. Si se activa
  MMS después de una pasada sin alineación, se reutiliza la pareja final anterior.
  `core.align_transcription()` alinea
  in place (recién transcrito o cargado de JSON). Los manifests viejos `transcribe_X` se
  adoptan como `align_X` (`_StepStore.peek(legacy_ids=…)`, misma clave) sin repetir nada.
- **Aviso al reanudar** (`automatico_ui.ResumeDialog`): si la carpeta tiene manifests
  (`editorial_pipeline.completed_work`), pregunta «Retomar con lo ya hecho» /
  «Empezar de cero (reescribir)» (`spec.rebuild=True`) / Cancelar.
- **Modelo por defecto `large-v3-turbo`**: `config.whisper_model` (Ajustes → bloque
  Whisper; `hardware.whisper_model()`), lo siguen Transcribir, Automático y el wizard.
  `hardware_whisper_suggestion()` conserva la heurística por hardware solo como sugerencia.
- **Pasos marcables en Automático** (`spec.steps`: `align`, `laughter`, `prosody`; todos
  activos por defecto): casillas en el panel «Pipeline editorial» + selector de modelo.
  Un paso desmarcado se emite como `skipped` («OMITIDO»); el master tolera pistas sin
  risa/arousal/intensidad (`editorial_master._optional_json`) y usa `words.aligned.json`
  cuando no hay prosodia. CLI: `--no-align/--no-laughter/--no-prosody`, `--model` opcional.
- `actualizar-release.bat`: reconstruye + reinstala la release desde el código fuente sin
  descargar nada (mismos pasos 3-4 de `setup-windows.ps1`). Cerrar la app antes.
- `.gitignore`: `state/` (instalación administrada).

Pendiente de esta sesión: primera corrida editorial completa con el VOD real (Whisper
correrá una vez más porque las corridas fallidas no alcanzaron a publicar; después todo se
reutiliza); publicar tag `v0.2.1` para que el auto-update lo distribuya.

### 7.1 Estado previo (2026-07-22)

FUNCIONA de punta a punta: wizard -> pipeline (voz+fondo+cara+marcas+visión) ->
master v2 -> vistas -> tab Marcar (metadata visible + marcas + guion + paquete) ->
skill /clipear -> EDL -> render. Verificado headless + GUI + API real. Reviews de
Codex: READY en todos los frentes (último: tab Marcar, 4 rondas, 2026-07-22).

Pendientes:
- **Detector de risas**: DEMASIADOS falsos positivos con contenido real (reporte de
  Gabriel 2026-07-22). Plan acordado a proponer: filtro por `conf` mínima
  configurable (carril + vistas + clipear) antes de tocar el modelo.
- Proyectos extraídos ANTES del 2026-07-21 no tienen `spec.resuelto.json`:
  «Preparar paquete» los declara `stale_legacy` (guion+sidecar mandan). Re-correr
  el wizard UNA vez (mismo outdir `metadata/` — viaja con el video) los moderniza
  reusando lo pesado.
- Primer VOD REAL con visión activada (prompts v2 listos; iterar con contenido real).
- Saldo OpenRouter >= $0.50 para validar el audio online (`--smoke --online`); para
  los qwen por API, crear la key de Alibaba Model Studio y smoke con
  `--smoke --online qwen2.5-omni-7b` (la lista dashscope de MODELS_ONLINE no está
  validada contra la cuenta real — IDs del catálogo intl 2026-07).
- /clipear real de punta a punta con el protocolo por capas + marcas + visión.
- Smoke en la PC Windows real:
  · Requisito previo: instalar pillow (paso 1 del SHIP-README — la PC no lo tenía;
    síntoma: todo negro + ModuleNotFoundError 'PIL').
  · Reproductor con el video de 2 h: primer frame <2 s, desfase A/V (calibrar
    `av_offset_s`), scrub con prefetch, sin ffmpeg huérfanos tras stop/cierre,
    timings en logs/arranque.log.
  · Tab Marcar con el proyecto real (Gabriel ya la usó el 2026-07-22: carga,
    carriles y guion OK; «Preparar paquete» en proyecto legacy → stale_legacy
    esperado).
  · Lo ya pendiente: rueda del mouse, DPI del carril de marcas, ffplay BtbN,
    Job Object.
- Diseño "operación por agentes + despacho editorial" (three-brain-out/
  2026-07-16-agente-app/DISENO-final.md): aprobado, NO implementado.
- Diferidos declarados: batching AST/emoción/respiros (HALLAZGOS-futuros.md),
  semillas del índice desde eventos VLM, torch-GPU en Windows junto a whisper.
