# Transcriptor

> **Licencia:** uso no comercial bajo PolyForm Noncommercial 1.0.0. Vender, monetizar o
> incorporar este software a un producto o servicio comercial requiere una licencia
> escrita separada. Ver [LICENSE.md](LICENSE.md) y [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md).

App de escritorio (CustomTkinter para macOS con Apple Silicon, Windows y Linux) que convierte grabaciones
largas —podcasts y VODs de varias horas, multipista de OBS— en metadata precisa (palabras
con timestamps de ~50 ms, risas, intensidad y emoción acústica) y en propuestas de edición
que una persona revisa sobre un timeline antes de que se corte nada.

## macOS · Proyectos, edición y exportación

1. Abre **Transcriptor.app** o **Transcriptor.command**. En **Automático**, crea
   un proyecto con ⌘N y elige una carpeta vacía. Con ⌘I añade cámaras y micrófonos.
2. Sincroniza, selecciona las pistas **VOZ** y procesa el episodio. Puedes editar
   manualmente o trabajar por rangos con **IA → Abrir conversación**.
3. Revisa las sugerencias y desactiva los recortes que quieras descartar.
   **Secuencia → Crear montaje con recortes activos** convierte lo conservado en clips.
   Elige la cámara de cada clip con el menú contextual.
   En **Cámaras**, une cada persona con sus cámaras y la app cambia de plano según quién habla.
4. **Archivo → Exportar timeline** genera XML para continuar editando sin render.
   El formato JSON para paneles CEP sigue disponible. Guarda con ⌘S y vuelve a abrir
   `Proyecto.transcriptor` con ⌘O.

El [inspector](docs/guia-automatico.md#el-panel-derecho) reúne **Audio**, **Edición**, **IA** y **Salida**.
Usa ⌘4 para ocultarlo o recuperarlo. El progreso y la cancelación siguen en la cabecera.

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

- **Automático** (predeterminado): el pipeline editorial para podcasts. Procesa las pistas
  de voz, arma la conversación global, deja que una AI proponga bloques por tema, propone
  recortes de silencios y de contenido, y exporta los videos ya cortados.
  Guía completa: [docs/guia-automatico.md](docs/guia-automatico.md).
- **Manual**: las herramientas por separado — Transcribir, Limpiar audio (respiraciones),
  Extraer metadata (wizard multimodal para auto-clipping) y Marcar (revisión + guion para
  la IA que corta clips). Guía: [docs/guia-manual.md](docs/guia-manual.md).

La cabecera permite cambiar de modo y abrir **Ajustes**. Para pedir una revisión por
tramos, consulta [Zonas IA](docs/guia-automatico.md#zonas-ia).

## Instalar y ejecutar

- **Mac con Apple Silicon** · Abre **Transcriptor.command**. El primer inicio prepara el entorno.
  Consulta la [guía de macOS](INSTALL-MACOS.md) para ver requisitos y pruebas.
- **Windows**: descarga `transcriptor-installer-vX.Y.Z.zip` de la última release, extrae en
  una carpeta permanente, ejecuta `setup-windows.bat` una vez y abre la app con `run.bat`.
  No hace falta instalar Python ni ffmpeg. La app se actualiza sola desde GitHub y vuelve
  a la versión anterior si una actualización no arranca. Detalle: [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md).
- **Linux** (desarrollo): crea el entorno y lanza con `run.sh`.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

## Flujo opcional por archivos y exportación de video

1. **Importar** el video y marcar como VOZ las pistas con voces (pueden compartir pista).
2. **Procesar pistas de voz**: Whisper + alineación MMS + risa + intensidad/emoción, por
   pista, con reanudación (no repite lo ya hecho).
3. **Bloques por tema**: la AI lee `views/conversation.md` con la skill incluida y escribe
   `views/cuts.proposed.json`; la app lo valida, ajusta bordes y lo pinta en colores.
4. **Revisar bloques**: títulos y límites, sin repetir análisis.
5. **Analizar silencios**: propone recortes en los huecos sin voz de ninguna pista. Nada se
   corta: se ven en el carril «recortes» y se ajustan con el mouse.
6. **▾ → Revisión completa**: temas y subtemas, recortes de
   contenido que no aporta (nunca por humor fuerte ni lisuras), recortes profundos o el
   montaje por temas. Todo aparece en el timeline para revisar.
7. **Exportar con recortes**: recién aquí se cortan los videos, con todas las pistas de
   audio y precisión de fotograma. El original no se toca.
8. **Volver a un proyecto**: importa el mismo video y abre su master; la identidad es por
   contenido, no por ruta.

## Documentación

| Documento | Para qué |
|---|---|
| [docs/README.md](docs/README.md) | Índice y convenciones de la documentación |
| [docs/guia-automatico.md](docs/guia-automatico.md) | Modo Automático paso a paso: pistas, bloques, recortes, AI, exportación, archivos y CLI |
| [docs/guia-manual.md](docs/guia-manual.md) | Modo Manual: Transcribir, Limpiar audio, Extraer metadata, Marcar, presets |
| [docs/especificacion-editorial.md](docs/especificacion-editorial.md) | Decisiones vigentes del perfil editorial (Fase 1, releases, recortes) |
| [docs/referencia-tecnica.md](docs/referencia-tecnica.md) | Referencia técnica del estado actual: módulos, invariantes, entornos, pendientes |
| [docs/historial.md](docs/historial.md) | Cronología de cómo se construyó el proyecto |
| [INSTALL-WINDOWS.md](INSTALL-WINDOWS.md) | Instalación administrada, actualizaciones y publicación de releases |
| [recortes-podcast](skills/recortes-podcast/SKILL.md) y [recortes-shorts](skills/recortes-shorts/SKILL.md) | Guías opcionales de los modos Podcast y Shorts del chat integrado |
| [skills/transcriptor/SKILL.md](skills/transcriptor/SKILL.md) | La skill que usa la AI externa (bloques y recortes de contenido) |

## Estructura del código

| Módulo | Qué hace |
|---|---|
| `app.py` | Interfaz: cabecera, menú ⋮, modo Automático y pestañas del modo Manual |
| `inspector/` | Vistas del inspector, geometría, disponibilidad y registro de actividad |
| `codex_ui.py`, `codex_activity.py` | Ventana de edición con IA, contexto del proyecto y actividad del pedido |
| `ai_agents.py`, `agent_process.py`, `codex_local.py`, `claude_local.py` | Agentes disponibles y conexión con la sesión de Codex y de Claude Code |
| `codex_editor.py`, `premiere_json.py` | Selección de palabras, revisión de continuidad y JSON de podcast y shorts |
| `codex_drafts.py`, `codex_podcast.py`, `codex_revision.py`, `codex_continuity.py` | Versiones locales de Podcast, conversación con el agente sobre el montaje y revisión de continuidad |
| `codex_review_ui.py`, `codex_lane.py` | Revisión del borrador y marcadores de conflictos y avisos en Fuente |
| `project_store.py` · `project_ui.py` | Manifiesto, versiones, recuperación, duplicación y relocalización |
| `media_sequence.py` · `sequence_retime.py` | Referencias multipista, relojes y proyección de la transcripción |
| `cameras_ui.py` | Cámaras añadidas a un episodio ya transcrito y resumen de su sincronía |
| `timeline_exchange.py` | Intercambio multipista en XML clásico y FCPXML |
| `automatico_ui.py` | Workspace Automático: pistas, progreso, carriles de bloques y recortes, exportación |
| `editorial_pipeline.py` | Orquestador transaccional del perfil editorial (reanudable, CLI) |
| `editorial_master.py` · `editorial_chunks.py` · `editorial_trims.py` | Master y vistas · bloques · recortes |
| `podcast_export.py` | Exportación de bloques con o sin recortes (FFmpeg, frame-accurate) |
| `editor_medios.py` · `medios.py` | Mini-editor de timeline y reproductor · ffprobe, extracción, waveform |
| `core.py` · `align.py` · `laughter.py` · `prosodia.py` | Whisper · alineación MMS · risa · arousal e intensidad |
| `wizard_extraer.py` · `marcar.py` · `pipeline.py` · `marcas.py` · `guion.py` | Modo Manual: wizard multimodal, revisión, pipeline DAG, marcas, guion |
| `bootstrap.py` · `launcher.py` · `updater.py` · `app_paths.py` | Instalación administrada de Windows y actualizaciones |

El mapa completo de módulos está en [docs/referencia-tecnica.md](docs/referencia-tecnica.md) §3.

## Desarrollo

```bash
python -m unittest discover -s tests -v
```

Las pruebas usan metadata simulada y medios sintéticos generados con FFmpeg; no certifican
la exactitud de Whisper ni la calidad editorial de una AI sobre un podcast real. Los tests
de exportación se saltan si `ffmpeg` no está en el PATH (en la instalación administrada de
Windows está en `shared\tools\ffmpeg`). El workflow de GitHub corre la suite en Linux y
Windows y prueba una instalación Windows completa antes de publicar.
