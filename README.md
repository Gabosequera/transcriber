# Transcriptor

> **Licencia:** uso no comercial bajo PolyForm Noncommercial 1.0.0. Vender, monetizar o
> incorporar este software a un producto o servicio comercial requiere una licencia
> escrita separada. Ver [LICENSE.md](LICENSE.md) y [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md).

App de escritorio (CustomTkinter para macOS con Apple Silicon, Windows y Linux) que convierte grabaciones
largas —podcasts y VODs de varias horas, multipista de OBS— en metadata precisa (palabras
con timestamps de ~50 ms, risas, intensidad y emoción acústica) y en propuestas de edición
que una persona revisa sobre un timeline antes de que se corte nada.

## macOS · Proyectos, edición y exportación

1. Abre **Transcriptor.app** o **Transcriptor.command** y pulsa **Preparar episodio**. Elige juntos
   todos los micrófonos y cámaras, y una carpeta vacía para el proyecto. La app importa, sincroniza,
   transcribe, mide las pausas, pide los cortes a la IA y asigna las cámaras.
2. Pulsa **Revisar** y recorre la lista, con el ratón o con el teclado. Conserva lo que no quieras
   perder y mira el resultado con **Original | Con cortes**.
3. Pulsa **Aplicar cortes**. Hasta ese momento no se corta nada, y ⌘Z lo deshace.
4. Pulsa **Exportar…** y, en **Salida**, **Premiere / Resolve · XML…** para seguir en tu editor sin
   render.
5. Pulsa **Shorts…**, busca shorts en el episodio ya cortado, revísalos y expórtalos con sus subtítulos.

También puede hacerlo todo un agente. Pulsa **Agente**, elige Claude o Codex y di qué quieres: prepara el
episodio, juzga y aplica los cortes, saca los shorts y lo exporta para Premiere. Puedes pausarlo y deshacer
lo suyo. Mira [Encargar el episodio a un agente](docs/guia-automatico.md#encargar-el-episodio-a-un-agente).

El [recorrido en dos minutos](docs/guia-automatico.md#el-recorrido-en-dos-minutos) lo cuenta paso a paso.
Solo el texto de la transcripción sale del Mac, hacia tu cuenta de Codex o de Claude. Con **Seguir sin
IA**, la preparación no envía nada. En los Mac con Apple Silicon, Whisper usa [la GPU](docs/guia-automatico.md#gpu).
Guarda con ⌘S y vuelve a abrir `Proyecto.transcriptor` con ⌘O.

También puedes hacerlo a mano: importar con ⌘I, sincronizar, procesar las pistas **VOZ**, trabajar por
rangos con **IA → Abrir conversación** o reordenar tramos en **Montaje**.

El [inspector](docs/guia-automatico.md#el-panel-derecho) reúne **Audio**, **Edición**, **IA**, **Salida** y **Revisar**.
Usa ⌘4 para ocultarlo o recuperarlo. El progreso y la cancelación siguen a la vista, en la cabecera o en la
franja de **Preparar episodio**.

En **IA → Abrir conversación** eliges **Codex** o **Claude**, el modelo y el razonamiento.
[Conecta tu cuenta](docs/guia-automatico.md#conectar-tu-cuenta) la primera vez. En **Podcast**, cada propuesta queda como [borrador guardado](docs/guia-automatico.md#revisar-un-borrador-de-podcast).
En **Borradores** puedes recuperar una propuesta que antes decía «No aplicable».
Escribe «Arregla lo que está mal», pregunta por un recorte o pide otro cambio, y compara
las versiones antes de aplicar y exportar.

Para pedirle cortes a otra IA, elige **Archivo → Exportar timeline para IA…**.
[Timeline-IA.md](docs/ejemplo-timeline-ia.md) reúne las voces, tiempos y decisiones
en un solo archivo. [Importa y revisa la respuesta](docs/guia-automatico.md#un-archivo-para-otra-ia)
sin volver a transcribir.

Consulta [proyectos y recuperación](docs/guia-automatico.md#crear-guardar-y-recuperar-un-proyecto)
y [exportación de timelines](docs/guia-automatico.md#exportar-timeline).

Consulta la [instalación en Mac](INSTALL-MACOS.md) y la
[guía de modelos, chats y exportación](docs/guia-automatico.md#codex-claude-y-premiere).

## Dos modos de trabajo

- **Automático** (predeterminado): el pipeline editorial para podcasts. Prepara el episodio desde
  los archivos en bruto, propone cortes de silencios y de contenido, elige las cámaras, busca shorts
  y exporta el timeline o los videos ya cortados. También deja que una AI proponga bloques por tema.
  Guía completa: [docs/guia-automatico.md](docs/guia-automatico.md).
- **Manual**: las herramientas por separado — Transcribir, Limpiar audio (respiraciones),
  Extraer metadata (wizard multimodal para auto-clipping) y Marcar (revisión + guion para
  la IA que corta clips). Guía: [docs/guia-manual.md](docs/guia-manual.md).

La cabecera permite cambiar de modo y abrir **Ajustes**. Para pedir una revisión por
tramos, consulta [Zonas IA](docs/guia-automatico.md#zonas-ia).

## Instalar y ejecutar

- **Mac con Apple Silicon** · Abre **Transcriptor.command**. El primer inicio prepara el entorno.
  Si macOS lo bloquea, [ábrelo desde Ajustes del Sistema](INSTALL-MACOS.md#si-macos-no-la-abre).
  Consulta la [guía de macOS](INSTALL-MACOS.md) para ver requisitos y pruebas.
- **Windows**: descarga `transcriptor-installer-vX.Y.Z.zip` de la última release, extrae en
  una carpeta permanente, ejecuta `setup-windows.bat` una vez y abre la app con `run.bat`.
  No hace falta instalar Python ni ffmpeg. La app se actualiza sola desde GitHub y vuelve
  a la versión anterior si una actualización no arranca. Detalle: [INSTALL-WINDOWS.md](https://github.com/Gabosequera/transcriber/blob/main/INSTALL-WINDOWS.md).
- **Linux** (desarrollo): crea el entorno y lanza con `run.sh`.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

## Flujo opcional por archivos y exportación de video

1. **Importar** el video y marcar como VOZ las pistas con voces (pueden compartir pista).
2. **Procesar pistas**: Whisper + alineación MMS + risa + intensidad/emoción, por
   pista, con reanudación (no repite lo ya hecho).
3. **Bloques por tema**: la AI lee `views/conversation.md` con la skill incluida y escribe
   `views/cuts.proposed.json`; la app lo valida, ajusta bordes y lo pinta en colores.
4. **Revisar bloques**: títulos y límites, sin repetir análisis.
5. **Analizar silencios**: quita del programa los huecos sin voz de ninguna pista. Se ven en el
   carril «recortes», se ajustan con el mouse y ⌘Z los deshace.
6. **IA → Pasar archivos a otra IA → Preparar pedido… → Revisión completa**: temas y subtemas, recortes de
   contenido que no aporta (nunca por humor fuerte ni lisuras), recortes profundos o el
   montaje por temas. Todo aparece en el timeline para revisar.
7. **Exportar con recortes**: crea los videos sin los recortes activos, con todas las pistas de
   audio y precisión de fotograma. El original no se toca.
8. **Volver a un proyecto**: ábrelo con ⌘O. Si trabajaste con un video suelto, sin proyecto, elígelo en
   **Archivo → Abrir medio antiguo…**: la app encuentra su master por el contenido, no por la ruta.

## Documentación

| Documento | Para qué |
|---|---|
| [docs/README.md](docs/README.md) | Índice y convenciones de la documentación |
| [docs/guia-automatico.md](docs/guia-automatico.md) | Modo Automático: el recorrido en dos minutos y, después, cortes, shorts, cámaras, exportación, archivos y CLI |
| [docs/contrato-agente.md](docs/contrato-agente.md) | La ventana **Agente** por dentro: herramientas, puertas y permisos |
| [docs/guia-manual.md](docs/guia-manual.md) | Modo Manual: Transcribir, Limpiar audio, Extraer metadata, Marcar, presets |
| [docs/especificacion-editorial.md](docs/especificacion-editorial.md) | Decisiones vigentes del perfil editorial (Fase 1, releases, recortes) |
| [docs/referencia-tecnica.md](docs/referencia-tecnica.md) | Referencia técnica del estado actual: módulos, invariantes, entornos, pendientes |
| [docs/historial.md](docs/historial.md) | Cronología de cómo se construyó el proyecto |
| [INSTALL-WINDOWS.md](https://github.com/Gabosequera/transcriber/blob/main/INSTALL-WINDOWS.md) | Instalación administrada, actualizaciones y publicación de releases |
| [recortes-podcast](skills/recortes-podcast/SKILL.md) y [recortes-shorts](skills/recortes-shorts/SKILL.md) | Guías opcionales de los modos Podcast y Shorts del chat integrado |
| [skills/transcriptor/SKILL.md](skills/transcriptor/SKILL.md) | La skill que usa la AI externa (bloques y recortes de contenido) |

## Estructura del código

| Módulo | Qué hace |
|---|---|
| `app.py` | Interfaz: cabecera, menú ⋮, modo Automático y pestañas del modo Manual |
| `inspector/` | Vistas del inspector, geometría, disponibilidad y registro de actividad |
| `codex_ui.py`, `codex_activity.py` | Ventana de edición con IA, contexto del proyecto y actividad del pedido |
| `ai_agents.py`, `agent_process.py`, `codex_local.py`, `claude_local.py` | Agentes disponibles y conexión con la sesión de Codex y de Claude Code |
| `episode_flow.py`, `episode_flow_ui.py` | «Preparar episodio»: pasos, estado para retomarlo y franja bajo la barra |
| `agent_ui.py`, `agent_run.py`, `agent_tools.py`, `agent_gates.py`, `mcp_server.py` | Ventana **Agente**: el encargo, lo que el agente puede hacer, lo que debe cumplir cada fase y su conexión |
| `review_list.py`, `program_view.py` | Lista **Por revisar** · vista **Con cortes** |
| `pause_analysis.py`, `draft_edits.py` | Medición y ritmo de las pausas · ajustes de la persona sobre el borrador |
| `codex_editor.py`, `premiere_json.py` | Selección de palabras, revisión de continuidad y JSON de podcast y shorts |
| `codex_drafts.py`, `codex_podcast.py`, `codex_revision.py`, `codex_continuity.py` | Versiones locales de Podcast, conversación con el agente sobre el montaje y revisión de continuidad |
| `codex_review_ui.py`, `codex_lane.py` | Revisión del borrador y marcadores de conflictos y avisos en Fuente |
| `shorts_ui.py`, `shorts_director.py`, `editorial_shorts.py` | Ventana de shorts, búsqueda con la IA y documento de los shorts |
| `project_store.py` · `project_ui.py` | Manifiesto, versiones, recuperación, duplicación y relocalización |
| `media_sequence.py` · `voice_sync.py` · `sequence_retime.py` | Referencias multipista, sincronía por sonido, relojes y proyección de la transcripción |
| `cameras_ui.py` | Cámaras añadidas a un episodio ya transcrito y resumen de su sincronía |
| `camera_people.py`, `camera_people_ui.py` | Quién sale en cada cámara: deducción en el equipo y pregunta |
| `timeline_exchange.py` | Intercambio multipista en XML clásico y FCPXML |
| `automatico_ui.py` | Workspace Automático: pistas, progreso, carriles de bloques y recortes, exportación |
| `editorial_pipeline.py` | Orquestador transaccional del perfil editorial (reanudable, CLI) |
| `editorial_master.py` · `editorial_chunks.py` · `editorial_trims.py` | Master y vistas · bloques · recortes |
| `podcast_export.py` | Exportación de bloques con o sin recortes (FFmpeg, frame-accurate) |
| `editor_medios.py` · `medios.py` | Mini-editor de timeline y reproductor · ffprobe, extracción, waveform |
| `core.py` · `whisper_metal.py` · `align.py` · `laughter.py` · `prosodia.py` | Whisper · Whisper en la GPU del Mac · alineación MMS · risa · arousal e intensidad |
| `wizard_extraer.py` · `marcar.py` · `pipeline.py` · `marcas.py` · `guion.py` | Modo Manual: wizard multimodal, revisión, pipeline DAG, marcas, guion |
| `bootstrap.py` · `launcher.py` · `updater.py` · `app_paths.py` | Instalación administrada de Windows y actualizaciones |

El mapa completo de módulos está en [docs/referencia-tecnica.md](docs/referencia-tecnica.md) §3.

## Desarrollo

En una copia del repositorio, porque los ZIP de cada versión no traen las pruebas:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Las pruebas usan metadata simulada y medios sintéticos generados con FFmpeg; no certifican
la exactitud de Whisper ni la calidad editorial de una AI sobre un podcast real. Los tests
de exportación se saltan si `ffmpeg` no está en el PATH (en la instalación administrada de
Windows está en `shared\tools\ffmpeg`). El workflow de GitHub corre la suite en Linux y
Windows y prueba una instalación Windows completa antes de publicar.
