# Transcriptor en Mac con Apple Silicon

Si ya tienes **Transcriptor.app** en Aplicaciones, ábrela desde allí. Para una
instalación desde el repositorio, abre **Transcriptor.command** desde Finder. La primera vez, el lanzador ejecuta
**setup-macos.command**. Si se corta, por ejemplo al perder la conexión, abre otra vez
**Transcriptor.command** y seguirá con lo que falte. También puedes ejecutar ese instalador
para revisar la instalación. Usa Terminal nativo y deja la ventana abierta durante el uso.

## Requisitos

- Mac con Apple Silicon, Python 3, FFmpeg, FFprobe y FFplay. Si faltan, con Homebrew
  puedes usar `brew install python ffmpeg`.
- Conexión para instalar y descargar los modelos que uses por primera vez. Reserva
  varios GB para las cachés, más el espacio de tus medios y exportaciones.
- El instalador usa uv en `.bootstrap` y crea `.venv` con Python 3.12 y Tk.
  No sustituye el Python del sistema. Torch y torchaudio se fijan en 2.8 para MMS.
  No uses el archivo Linux de dependencias con CUDA en este entorno.

## Si macOS no la abre

**Transcriptor.command** no lleva la firma de Apple. Si bajaste el ZIP con el navegador, la primera vez macOS avisa de
que no ha podido verificarlo y no lo abre.

1. Cierra el aviso sin mover nada a la papelera.
2. Abre **Ajustes del Sistema → Privacidad y seguridad**, baja hasta **Seguridad** y pulsa **Abrir igualmente**. En
   el español de Latinoamérica es **Abrir de todos modos**.
3. Confírmalo con tu contraseña o con Touch ID.

macOS puede volver a pedirlo con cada ZIP que descargues.

## Actualizar

1. Cierra la app y descomprime el ZIP nuevo.
2. Copia **todo lo que hay dentro** de la carpeta nueva en la que ya usas y elige **Reemplazar**. No sustituyas la
   carpeta entera: en ella están tus ajustes, presets, atajos, proyectos recientes y modelos.
3. Abre **Transcriptor.command** como siempre. Si vienes de una versión anterior a la 0.6.0, ejecuta antes
   **setup-macos.command**, que instala lo que haya cambiado.

Si prefieres usar la carpeta nueva, la app empieza con los ajustes de fábrica y se instala entera. Tus proyectos no
cambian, porque están en sus propias carpetas: ábrelos con ⌘O. Si habías conectado un
[agente externo](docs/guia-automatico.md#que-lo-dirija-un-agente-externo), conéctalo otra vez, porque su orden
lleva la ruta de la carpeta anterior.

## Trackpad y ratón

El pellizco usa AppKit mediante PyObjC. En un entorno anterior puedes añadir solo
esa dependencia desde la raíz del repositorio y volver a abrir la app.

```sh
.bootstrap/bin/uv pip install --python .venv/bin/python pyobjc-framework-Cocoa==13.1
```

Abre **Vista → Gestos y atajos del timeline**. El pellizco y ⌥ + rueda amplían
bajo el puntero. Consulta los [gestos en Mac](docs/guia-automatico.md#gestos-en-mac).

## Micrófonos y vMix

Para sincronizar grabaciones separadas, reconocer una persona por pista o dirigir cámaras
desde el Mac, consulta la [guía de micrófonos y vMix](docs/microfonos-y-vmix.md).
En una instalación anterior, vuelve a ejecutar `setup-macos.command` para actualizar
las dependencias. La captura en directo requiere permiso de micrófono en macOS.

## Edición con Codex o Claude

Es opcional. Transcribir y revisar el timeline sigue funcionando sin ellos.
Para usar Codex necesitas conexión a internet, la app de ChatGPT o Codex CLI, y una cuenta de
ChatGPT. La app busca el ejecutable en el PATH y en los paquetes de ChatGPT
y Codex en Aplicaciones. En **IA → Abrir conversación → Codex**, pulsa **Iniciar sesión en
ChatGPT** y aprueba el acceso en el navegador. Si no funciona, usa `codex login` en Terminal y
comprueba la sesión con `codex login status`.

Para usar Claude necesitas la app de Claude o Claude Code y una suscripción. La app
busca `claude` en el PATH, en las rutas habituales de instalación y dentro de la app
de Claude. En **IA → Abrir conversación → Claude**, pulsa **Iniciar sesión en Claude**
y aprueba el acceso en el navegador. Hazlo aunque ya uses la app de Claude.
Transcriptor no solicita ni guarda la contraseña o el token de ninguno de los dos.

La primera vez, abre **IA → Abrir conversación** y comprueba agente, modelo,
razonamiento y contexto antes de enviar. Consulta la [guía de uso](docs/guia-automatico.md#codex-claude-y-premiere).
Los paneles CEP se instalan aparte para importar JSON. Para enviar un montaje
sin renderizar usa **Archivo → Exportar timeline · Premiere / Resolve (.xml)**.
Los modelos locales, los chats, los plugins de Adobe y las cuentas
de Codex y Claude no forman parte del ZIP de la aplicación.

## Uso

En **Automático**, pulsa **Preparar episodio** y elige juntos todos los micrófonos y cámaras, y una
carpeta vacía para el proyecto. Sigue el
[recorrido en dos minutos](docs/guia-automatico.md#el-recorrido-en-dos-minutos). También puedes ir por
partes: ⌘N, ⌘I, sincronizar y procesar las pistas **VOZ**. Guarda con ⌘S y abre
`Proyecto.transcriptor` con ⌘O. Las revisiones se guardan en `Autosave/`.
Para señalar a la IA partes concretas, comenta las regiones de interés. Sigue la [guía de Zonas IA](docs/guia-automatico.md#zonas-ia).
Con audio, el visor muestra la conversación al mover el cursor o reproducir.
**Manual → Transcribir** exporta los JSON, subtítulos y notas sin crear un proyecto.

Whisper, la alineación MMS, la emoción y la risa usan la GPU del Mac (Metal), cada paso
en un proceso aparte. Si un paso falla en la GPU, se repite entero en la CPU y el registro
lo dice. Puedes desactivarla en **Ajustes**. El motor de voces predeterminado
es [Sherpa ONNX](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/offline-speaker-diarization.py)
con segmentación pyannote 3.0 y vectores 3D-Speaker. Sus dos modelos se instalan
en `models/sherpa/`. Community-1 sigue disponible con acceso de Hugging Face.

En cada sesión de `Sequences/<id>/`, la primera voz procesada se guarda en `editorial/tracks/A/`.
`words.aligned.json` guarda los tiempos MMS y `words.diarized.json` añade el
hablante. `diarization.json` contiene los turnos. Las vistas de todas las pistas
están en `editorial/views/`. Cambiar de motor o de recuento de personas permite
reutilizar la transcripción y la alineación al reanudar.

## Terminal

Desde la carpeta del proyecto se puede abrir un medio directamente o procesar una
pista de voz desde la línea de comandos. Sustituye las rutas por las tuyas.

```bash
./Transcriptor.command "/ruta/episodio.wav"
.venv/bin/python editorial_pipeline.py run "/ruta/episodio.wav" \
  --project-dir "/ruta/episodio" --track 0=Estudio --diarize
```

Usa `--speakers 2` si la pista contiene dos voces conocidas. Para omitir los análisis
opcionales en una prueba rápida, añade `--no-prosody --no-laughter`.

## Verificación y diagnóstico

Las pruebas están en el repositorio. El ZIP de cada versión no las trae.

```bash
.venv/bin/python -m unittest discover -s tests
.venv/bin/python tools/smoke_editorial_ui.py
.venv/bin/python tools/smoke_project_ui.py
.venv/bin/python tools/smoke_podcast_ui.py
.venv/bin/python tools/smoke_episode_ui.py
```

Todos usan medios temporales y no gastan uso de Codex ni de Claude. El de proyectos abre tres veces
la app y comprueba sincronía, edición, reapertura, recuperación de archivos dañados y exportación XML
con dos cámaras y cuatro micrófonos. El de podcast cierra y reabre un borrador. El de episodio recorre
«Preparar episodio» de principio a fin con los modelos ya instalados y una IA simulada, y es el más largo.

- Si pyannote avisa de incompatibilidad entre TorchCodec y FFmpeg, la app entrega
  el audio ya decodificado en memoria. El decodificador integrado de TorchCodec no
  interviene en ese flujo.
- EmotiEffLib se instala sin dependencias adicionales, igual que en Windows. El
  paquete `opencv-contrib-python` de MediaPipe ya proporciona `cv2`. Por eso
  `uv pip check` puede indicar que falta `opencv-python`. Evita instalar ambos.
