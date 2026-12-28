# Micrófonos y vMix

## Podcast con un micrófono por persona

Para conservar todas las cámaras y el audio previo al inicio de la imagen,
crea un proyecto con ⌘N e importa los originales juntos con ⌘I. En Fuente elige
la cámara de referencia y usa **Secuencia → Sincronizar pistas por audio**.
Comprueba inicio, mitad y final. Puedes corregir un desfase arrastrando la pista
o introduciendo un inicio en **Pistas**. Continúa en el paso 3.

Si necesitas **una copia física** con un único video o solo audio, sigue estos pasos.

1. Abre **Automático → Micrófonos → Sincronizar archivos…**. Selecciona juntos los audios originales y, si quieres imagen, un único video que tenga sonido de referencia. Elige un nombre de salida nuevo. La ubicación propuesta es `Exports/Render/` en el proyecto. La copia pasa a ser la fuente de la nueva secuencia.
2. Transcriptor compara el sonido común en distintas partes de la toma y corrige la diferencia de arranque y la deriva de reloj. Abre una copia multipista con audio FLAC a 48 kHz. El archivo es MKA para audio o MKV con la imagen del video sin recodificar. Si ya tienes una grabación multipista sincronizada, usa **Importar audio o video**.
3. Pon el nombre de la persona en cada pista y marca **VOZ** en los micros que participan. Deja fuera la mezcla general, la música y el retorno. Necesitas al menos dos pistas de voz. Cada archivo de micro debe tener su propia pista de audio. Dos voces mezcladas en un único stream estéreo requieren separarlas en pistas antes de este paso.
4. En **Micrófonos**, elige **Todas las VOZ**, **Ninguna** o marca pistas individuales. Al crear la copia sincronizada se activan todas. Con una importación normal el filtro es opcional. Cada pista activa toma su nombre como identidad. Las demás sirven como referencia y conservan su procesamiento habitual, incluida la diarización si está marcada.
5. Deja **Reconocer la voz por su huella** activo para usar 3D-Speaker. Pulsa **Listo** y procesa las pistas. Las huellas se calculan localmente. El análisis también funciona sin huellas mediante detección de habla, nivel y correlación entre canales.

Elige una toma continua con sonido común. Si hay cortes intermedios o no se confirma la sincronía, sincroniza cada toma aparte. Con video, el primer fotograma define el cero y el audio anterior queda fuera de la copia. Con audio solo, se conserva el comienzo más temprano. Mantén la misma referencia de tiempo en Premiere. El filtro afecta a la transcripción y conserva el sonido de los originales.

### Corregir la voz

Una interrupción puede durar menos que la ventana que usa la huella de voz.
El análisis de archivos conserva respuestas con habla independiente sostenida
durante un solape aunque en el resto de la ventana domine otra persona. Revisa
las respuestas cortas de oído. Si una falta, protege el tramo y procesa de nuevo.
El campo `rescued_s` de `voice-focus.json`, cuando aparece, mide el tiempo que
recuperó esta regla antes de añadir los márgenes para transcribir.

La selección automática busca fragmentos sostenidos de habla por encima del nivel medio de la propia voz en la pista. Prioriza fragmentos fuertes con poca filtración y agrupa los que suenan como la misma persona. Si faltan muestras fiables se conserva el análisis acústico.

- Para ver un fragmento de referencia, abre **Micrófonos → Ver muestra**. El botón **Revisar** recorre las posibles filtraciones descartadas.
- Arrastra con clic derecho sobre la regla del timeline. Usa de 3 a 8 segundos donde solo hable esa persona. Se admiten de 1 a 30 segundos. También puedes seleccionar una zona si no hay un rango de reproducción activo.
- En la fila correcta pulsa **Usar selección como voz**. La próxima pasada usará solo ese intervalo para identificar a esa persona. **Automática** borra la selección manual.
- Si una interjección legítima quedó fuera, selecciona su intervalo y pulsa **Conservar**. Así pasará al transcriptor aunque el detector la hubiera rechazado. Whisper todavía puede omitir palabras.
- Pulsa **Listo** y después el botón de transcribir de la pestaña **Audio**. Si dice **Volver a transcribir…**, elige **Solo lo que cambió**. El proyecto reutiliza los pasos válidos y recalcula los afectados. La configuración se recupera del proyecto procesado. Revisa el montaje si cambió el texto.

**[Revisar voces en el timeline](guia-automatico.md#revisar-voces-en-el-timeline)**.
Al abrir la fuente, los carriles de colores representan las intervenciones verificadas
de `tracks/<id>/utterances.focus.json` con sus palabras de `words.focus.json`, integradas
en el máster. Usa doble clic para corregir una atribución o clic derecho para marcar
un falso positivo. El detector guarda su actividad por ventanas en `focus.npz`. Puede
haber actividad sin palabras transcritas.

Los archivos de auditoría están en `editorial/voice-focus.json` y `editorial/voice-audit.json`. El primero incluye tiempos de muestras y posibles filtraciones. El segundo registra descartes tras la alineación. Las copias de análisis están en `editorial/tracks/<id>/`. Los vectores de voz permanecen en memoria. Las pistas, los tiempos y las palabras elegidas se integran en el master que usan el timeline, Codex y Premiere.

## Micrófonos y planos compartidos en vivo

Transcriptor funciona como controlador externo mediante la [API HTTP de vMix](https://www.vmix.com/help29/DeveloperAPI.html). No hace falta transcribir para dirigir cámaras.

1. Abre **Secuencia → vMix en vivo…** o el botón **vMix**. Para comunicarte con vMix, activa Web Controller en el PC en una red local de confianza y escribe la IP y puerto, por ejemplo `192.168.1.20:8088`. El panel admite HTTP sin credenciales. No expongas el puerto a internet.
2. Elige **Origen del audio**. Para usar el detector completo, el Mac debe recibir los micros por separado en una sola interfaz multicanal con reloj común. Selecciona los canales físicos desde 1. Si macOS pide permiso de micrófono, corresponde a esta captura. No se guarda la señal en directo.
3. Si solo tienes conexión de red al PC, usa **Medidores de vMix · XML** y escribe los números de entrada de audio de vMix. Se compara el nivel más alto de los dos canales de cada entrada. Necesitas una entrada por persona. Este modo no dispone de señal de voz, correlación ni huellas. Revisa siempre el origen y los números al cambiar entre XML y canales físicos.
4. En **Micrófonos**, usa **+ Micrófono** o **Quitar**. Cada persona necesita su canal de audio y una entrada de **Vídeo principal**. Se pueden repetir las cámaras principales. El panel empieza con cuatro filas y admite añadir más según los canales disponibles y el rendimiento del equipo. Los mapas antiguos mantienen sus asignaciones.
5. En **Planos compartidos**, pulsa **+ Plano compartido**, indica el número de entrada de vídeo y marca a todas las personas encuadradas. Una persona puede aparecer en varios planos. Las asignaciones siguen a la fila al cambiar nombre o canal. Desmarcar **Usar** conserva la asignación y excluye temporalmente ese micro. Los planos con menos de dos micros habilitados quedan fuera del control. Si quitas una fila, revisa los planos que la incluían y completa o elimina los que queden con menos de dos integrantes.
6. En **General opcional** indica una entrada que cubra toda la mesa o deja el campo vacío para mantener el último plano cuando no haya cobertura o haya silencio. El valor inicial es 3. Si V3 cubre solo una pareja, borra o cambia ese valor antes de asignarla como compartida. Escribe los números sin la letra V.
7. **Guardar mapa** valida y guarda las filas, los planos, los tiempos y la dirección localmente sin conectarse al PC. No comprueba las entradas reales. La selección del dispositivo se revisa al abrir el panel. Con audio multicanal puedes activar las huellas automáticas. Si hay muestras manuales en el proyecto procesado, abre el panel con ese proyecto cargado y marca la opción de muestras. Usa los mismos nombres. Las personas sin coincidencia siguen en automático.

### Ejemplo con cinco micrófonos

| Entrada de vídeo | Personas encuadradas | Asignación |
| --- | --- | --- |
| V1, V2, V4, V5 y V6 | Una por cámara | Principales de Mic 1, 2, 3, 4 y 5 respectivamente |
| V3 | Mic 1 y Mic 2 | Compartido |
| V7 | Mic 2 y Mic 5 | Compartido |
| V8, si existe | Toda la mesa | General opcional |

Si habla Mic 1 se propone V1. Si se suma Mic 2 y se mantiene el solape, se propone V3. Si queda Mic 2 solo se propone V2. Si hablan Mic 2 y Mic 5 se propone V7. Con Mic 1 y Mic 5 se usa V8 o se mantiene el plano si no hay general.

Si todos los hablantes tienen la misma cámara principal, se usa esa cámara. Cuando tienen principales distintas se elige el plano compartido más pequeño que los incluya a todos. En empate se conserva el plano actual si es candidato y después se respeta el orden de la lista. Cada compartido necesita un número diferente del general, las principales y los demás compartidos.

### Ensayo y control

Pulsa **Solo monitor**. Comprueba intervenciones individuales, interrupciones, solapes y pausas. La confirmación inicial es 0,48 s, el plano mínimo 2,4 s y el silencio 2,5 s. Para un cruce entre principales distintas se espera el mayor entre la confirmación configurada y 0,72 s. Se mantienen hasta 0,16 s de actividad reciente para unir pequeños huecos. Al proponer un plano de voz se comprueba de nuevo la actividad del bloque actual para evitar cortar a una intervención que ya terminó. La captura y la red añaden latencia. El panel muestra la propuesta, sin confirmar el fotograma en programa.

Pulsa **Detener**. Verifica el mapa de vídeo, los números de entrada y el ajuste de audio que sigue a los cambios de cámara. Para intervenir en programa, elige **Enviar cortes a vMix…** y confirma el mapa. Se usa [CutDirect](https://www.vmix.com/help29/ShortcutFunctionReference.html). Se comprueban las entradas de vídeo necesarias al armar y el plano activo y las entradas antes de cada orden. Si se detecta un cambio manual, un fallo de conexión o una pérdida de audio, se interrumpe el control. **Detener** o cerrar el panel cancela los siguientes cortes. Al reabrir, el envío siempre está desactivado.

## Reutilizar el detector sin la interfaz

`voice_focus.py` no importa el editor, Whisper, Codex ni vMix. Necesita NumPy, SciPy, SoundFile, ONNX Runtime y los pesos que incluye silero-vad. Para huellas usa sherpa-onnx y el archivo de 3D-Speaker que descarga `setup-macos.command`. La entrada son pistas mono sincronizadas a 16 kHz. Este ejemplo filtra solo A y usa B como referencia.

```python
from voice_focus import analyze, mask_audio

paths = {"A": "persona-a.flac", "B": "persona-b.flac"}
report, masks = analyze(paths, ["A"], "models/sherpa/embedding.onnx",
                        samples={"A": [12.5, 16.5]})
mask_audio(paths["A"], "voz-a.flac", masks["A"]["keep"])
```

Omite `samples` para selección automática. Para un flujo continuo, `LiveDetector(4, model)` acepta bloques de forma `(4, 512)` en float32 a 16 kHz con `step(block)`. Devuelve la actividad y el nivel de cada canal cada 32 ms. `voice_sync.py` estima relojes y compone archivos con FFmpeg. `vmix_director.py` contiene las reglas de cámara, la captura con sounddevice y el cliente HTTP. El modo monitor es el predeterminado de `run`.
