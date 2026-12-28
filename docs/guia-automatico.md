# Guía del modo Automático (podcasts)

Automático convierte la grabación en bruto en un episodio cortado y en shorts, listos para
seguir en Premiere. La app hace el trabajo repetitivo y tú decides qué se corta. Los archivos
originales nunca se modifican.

## El recorrido en dos minutos

1. **Prepara.** Pulsa **Preparar episodio**, el botón azul de la barra de arriba. Elige de una vez
   todos los micros y todas las cámaras, y después una carpeta vacía para el proyecto.
2. **Espera.** Una franja bajo la barra dice qué está haciendo y cuánto lleva. La app importa,
   sincroniza, transcribe, mide las pausas, pide los cortes a la IA y asigna las cámaras.
3. **Contesta si pregunta.** Solo lo hace cuando no puede saberlo por su cuenta: dónde va un
   micro, quién sale en una cámara o el acceso a tu cuenta de IA.
4. **Revisa.** Cuando diga «Listo para revisar», el panel derecho enseña la lista. Si no la ves, pulsa
   **Revisar**. Cada fila te lleva a su punto del episodio. Conserva lo que no quieras perder y da lo
   demás por visto, con el ratón o con el teclado.
5. **Mira cómo queda.** Sobre el timeline, cambia **Original** por **Con cortes** y reproduce.
6. **Aplica.** Con todo visto, la franja enseña **Aplicar cortes**. Hasta ese momento no se corta
   nada. Al aplicar, la app dice cuánto dura el episodio, y **⌘Z** lo deshace.
7. **Exporta.** En la franja, pulsa **Exportar…**. Se abre **Salida**: pulsa **Premiere / Resolve ·
   XML…**. **Mostrar en Finder** enseña el archivo, que se importa desde el menú Archivo de Premiere.
8. **Saca los shorts.** En la franja, pulsa **Shorts…** y después **Buscar shorts**. Acepta o descarta
   cada uno y expórtalos juntos.

Si prefieres que lo haga todo un agente de IA, pulsa **Agente**. Mira
[Encargar el episodio a un agente](#encargar-el-episodio-a-un-agente).

**Qué sale de tu Mac.** Solo texto. La transcripción se envía a la cuenta de Codex o de Claude que
elijas, para pedir los cortes y los shorts. El audio, el video y las imágenes no salen. Si pulsas
**Seguir sin IA**, la preparación no envía nada.

### Dónde está lo demás

| Quiero… | Sección |
|---|---|
| Saber qué hace cada paso, qué se aparta y qué hacer si falla | [Preparar el episodio](#preparar-el-episodio) |
| Cambiar un corte, una pausa o el ritmo | [Revisar los cortes](#revisar-los-cortes) |
| Buscar, ajustar y exportar shorts, con sus subtítulos | [Shorts](#shorts) |
| Que un agente lleve el episodio entero, de los archivos a Premiere | [Encargar el episodio a un agente](#encargar-el-episodio-a-un-agente) |
| Guardar, abrir, mover o recuperar un proyecto | [Crear, guardar y recuperar un proyecto](#crear-guardar-y-recuperar-un-proyecto) |
| Añadir cámaras a un episodio ya cortado | [Añadir cámaras](#añadir-cámaras-a-un-episodio-ya-recortado) |
| Elegir quién sale en cada cámara o corregir un plano | [Cambiar de cámara según quién habla](#cambiar-de-cámara-según-quién-habla) |
| Corregir quién habla | [Revisar voces](#revisar-voces-en-el-timeline) |
| Conectar Codex o Claude | [Conectar tu cuenta](#conectar-tu-cuenta) |
| Pedir cambios a la IA sobre su propuesta | [Revisar un borrador de Podcast](#revisar-un-borrador-de-podcast) |
| Llevar el resultado a Premiere, Resolve o Final Cut | [Exportar timeline](#exportar-timeline) |
| Sacar un video ya cortado | [Exportar con recortes](#5-exportar-con-recortes) |
| Reordenar tramos a mano | [Montaje](#7-montaje-clips-reordenables-y-pistas-de-video) |
| Consultar teclas y gestos | [Atajos del timeline](#atajos-del-timeline) |

## Preparar el episodio

El botón **Preparar episodio** sirve siempre. Con un proyecto vacío pide los archivos. Si ya
importaste o transcribiste, sigue desde lo que falte y solo repite lo que haya cambiado. También
está en **Archivo → Preparar episodio…**.

### Qué hace cada paso

| Paso | Qué hace | Qué conviene saber |
|---|---|---|
| **Importar** | Lee los archivos y aparta los que sobran | Los originales se quedan donde están |
| **Sincronizar** | Coloca micros y cámaras por su sonido | El micro que empezó antes marca el segundo 0 |
| **Voces** | Prepara cada micro y descarta la voz que se cuela de los demás | Un micro en el que nadie habla no detiene nada |
| **Transcribir** | Pasa las voces a texto en tu Mac, [con su GPU](#gpu) | Suele ser el paso más largo |
| **Pausas** | Mide los silencios de todos los micros a la vez | Solo mide. No quita nada |
| **Cortes** | Envía el texto a la IA, que propone qué quitar y relee las uniones | Queda como borrador, sin aplicar |
| **Cámaras** | Deduce quién sale en cada una y elige los planos | Si no lo ve claro, te lo pregunta al final |
| **Revisar** | Reúne lo que conviene mirar | Aquí termina la app y empiezas tú |

Mientras trabaja, la franja lo cuenta con el nombre del micro: «Transcribiendo Micro A · 26 % · lleva
7 s». La primera vez descarga los modelos de Whisper, alineación, emoción y risa, unos 6 GB en total, y la
franja dice cuál y cuánto ocupa. Pasa el ratón por el nombre de un paso para ver cómo ha ido. Los cortes se piden con el agente y el
modelo elegidos en **IA → Podcast**, y gastan uso de esa cuenta. Un proyecto nuevo empieza con el último
agente que usaste. Si allí no pusiste una duración
mínima, la app usa el 60 % de lo que dejan tus propios cortes. Es un límite para no quitar de más, no
una meta.

### Qué entra y qué se aparta

| Archivo | Qué hace la app |
|---|---|
| **Micros sueltos** | Entran todos y son las voces del episodio |
| **Cámaras** | Entra su imagen. Con micros sueltos, su sonido solo sirve para sincronizar. Sin ellos, la voz sale de la cámara que mejor se oye |
| **Video con varias pistas de sonido**, como los de OBS, y sin micros sueltos | Si trae a una persona en cada pista, se transcriben todas. Si una ya las lleva juntas, como la mezcla, solo esa |
| **Cámara partida en varios archivos** | Se une en una sola pista |
| **Micro partido en varios archivos** | Cada parte se coloca con una cámara que grabara a la vez. Sigue siendo una pista aparte |
| **Copia exacta de otro archivo** | Se aparta |
| **Mezcla de la grabadora**, con todos los micros juntos | Se aparta para no oír dos veces cada voz. Si la quieres, usa **Secuencia → Añadir pistas de audio** |
| **Mezcla que la grabadora retocó**, por ejemplo con un compresor | Entra, porque la app no puede estar segura. Te pregunta si es otra voz |
| **Cámara sin sonido en común con los micros** | Se aparta. Para colocarla a mano, usa **Secuencia → Añadir pistas de video** |
| **Archivo que no se puede leer** | Se aparta. Comprueba que se abre en otro programa |

Si se ha apartado algo, la franja lo cuenta: **1 archivo apartado**, **2 archivos apartados**… Pulsa ahí
para ver cuáles son y por qué.

**Si añades los micros después de transcribir solo con cámaras.** La cámara que daba la voz sigue contando como
una voz más. Si los micros graban a las mismas personas, pulsa **Usar solo los micros** en la ventana **Sincronía
del episodio**, que se abre al añadirlos, y después **Continuar**. Si no, cada frase saldrá dos veces.

**Si el reloj de un micro se separa.** Dos grabadoras no cuentan el tiempo exactamente igual, y en una
toma larga una acaba antes que la otra. Si se nota, la franja dice «… no va a la vez toda la toma» y
**Ver sincronía** cuenta cuánto. Escucha el principio y el final. Si oyes eco, ajusta la velocidad de esa
pista en Premiere: la app la coloca, pero no cambia su velocidad.

**Si un micro se queda sin batería.** Si uno se apaga más de un minuto antes que los demás, la franja dice
«… deja de oírse en…» y el momento. Desde ahí faltan sus palabras y su voz solo suena por los otros micros.
Si tienes otra grabación de esa persona, añádela.

**Si quitas el micro que empezaba antes.** El episodio pasa a empezar con el siguiente micro: al pulsar
**Continuar** o, si acababas de añadirlo a un episodio ya transcrito, al quitarlo. Los cortes, las marcas, las
zonas y los shorts se mueven con las voces que quedan. Los cortes, los shorts y los planos corregidos que
estaban solo en el rato que desaparece se van con él. El **Registro** dice cuántos shorts y planos se quedan
fuera. Para recuperarlos, usa **Archivo → Recuperar versión**. Si en ese rato hay marcas o zonas, o
empieza un clip de Montaje, la app se para y te pide que los quites antes. Al clip le basta con que
recortes su inicio: con el cabezal donde deba empezar, **Q** lo recorta y cierra el hueco.

**Si quitas un micro añadido que acababa después.** El episodio ya transcrito vuelve a durar lo que duraba
antes de añadirlo, o hasta donde llegue otro micro. Con el rato del final pasa lo mismo que con el del
principio: los cortes que estaban solo en él se van, y si hay marcas, zonas o clips de Montaje que lleguen
a él, la app se para y te pide que los quites antes.

### Qué pregunta y cuándo

| Cuándo | Qué pregunta | Qué haces |
|---|---|---|
| Al empezar, si no hay nada importado | Los archivos y, si aún no hay proyecto, la carpeta | Elige todos los archivos a la vez. La carpeta debe estar vacía |
| Al sincronizar, si no sabe dónde va un micro | «No se sabe dónde va…» | Arrastra esa pista a su sitio o añade una cámara que grabara a la vez. Después pulsa **Continuar** |
| Al sincronizar, si un archivo parece la suma de otros | «… parece la mezcla de…» | Quítalo en **Pistas**. Si es otra voz, pulsa **Continuar** y no vuelve a preguntar por él |
| Al pulsar **Procesar pistas**, si has añadido archivos después de sincronizar, o si nadie ha sincronizado los micros y no duran lo mismo | «Falta sincronizar 2 archivos» | Pulsa **Sincronizar antes**, que hace lo mismo que **Continuar**. **Procesar así** los deja donde están |
| Mientras transcribe, si va a faltar la sesión | «… no tiene la sesión iniciada: conéctala o usa… mientras se transcribe» | Pulsa **Conectar** o usa el otro agente. El trabajo sigue mientras tanto |
| Al pedir los cortes, si falta la sesión | «… no tiene la sesión iniciada» | Pulsa **Conectar y reintentar** y aprueba el acceso en el navegador. Si solo tienes el otro agente, pulsa **Usar Claude** o **Usar Codex**. Con **Seguir sin IA** no se pide nada |
| Al final, si no está claro | «¿Quién sale en cada cámara?» | Marca quién aparece en cada imagen y pulsa **Usar estas cámaras** |

La pregunta de las cámaras no bloquea la revisión. Con **Ahora no** queda pendiente en el botón
**Elegir cámaras** de la franja. **Otro momento** cambia la imagen si no se ve bien a nadie.

### Cancelar, cerrar y seguir

- **Cancelar**, en la franja, detiene el paso en marcha. Lo terminado se conserva.
- Puedes cerrar la app o abrir otro proyecto. Si hay algo en marcha, al cambiar de proyecto te
  avisa y lo detiene.
- Al volver a abrir el proyecto, nada arranca solo. Pulsa **Continuar** y sigue donde quedó.
- **Seguir sin IA** termina la preparación sin propuesta de cortes. Más tarde puedes pulsar
  **Pedir a la IA**. El botón también sale si descartas la propuesta.
- **✕** quita la franja y no borra nada. **Preparar episodio** la vuelve a mostrar.

### Si algo falla

La franja dice qué ha pasado. Lo anterior se conserva siempre.

| Qué ves | Qué hacer |
|---|---|
| «… no ha terminado» | Lee el motivo y pulsa **Reintentar**. Solo se repite ese paso |
| «Detenido en…» | Pulsa **Continuar** |
| «No se encuentra…» un archivo, también al reproducir | Conecta su disco o elige los archivos otra vez |
| «FFmpeg falta o no funciona» | Escribe en Terminal la orden que da el mensaje y pulsa **Reintentar** |
| «No se pudo abrir la transcripción» | Pulsa **Procesar pistas** en la pestaña **Audio**. Lo hecho no se repite |
| «La última propuesta ya no encaja con el episodio» | Ha cambiado lo que se dice. Pulsa **Pedir otra propuesta** |
| «No se pudo guardar el proyecto» o «No se encuentra la carpeta del proyecto» | Mira [Si no se puede guardar](#si-no-se-puede-guardar) |
| Nada de lo anterior | Pulsa **Registro**, arriba. Ahí está el detalle de cada error |

## Revisar los cortes

Los cortes que propone la IA quedan en un **borrador**. Se ven en el timeline y los puedes cambiar
uno por uno. El episodio no se corta hasta que lo aplicas.

### La lista «Por revisar»

Está en la pestaña **Revisar** del panel derecho y en **Vista → Por revisar…**. Arriba dice cuántas cosas
quedan. Reúne cuatro:

- **Voces.** Dos personas a la vez, o un tramo en el que no está claro quién habla.
- **Cortes.** Lo que la IA quiere quitar, con su motivo.
- **Pausas.** Las que se acortan y las que se dejan a propósito.
- **Cámaras.** Planos muy cortos, sin imagen, o en los que nadie enfoca a quien habla.

Pulsa una fila para ir a ese punto. Los botones de abajo cambian según lo que sea:

| Botón | Qué hace |
|---|---|
| **Conservar** | Ese tramo no se corta |
| **Quitar** | Ese tramo se corta al aplicar |
| **Restaurar** | Vuelve a lo que propuso la IA |
| **Corregir voz…** | Cambia quién habla |
| **Usar otra cámara…** | Elige otra cámara para ese plano |
| **Visto** | Lo da por bueno y pasa a lo siguiente |
| **Anterior** / **Siguiente** | Recorren la lista |

Tras **Conservar** o **Quitar**, la fila ya cuenta como vista y **Visto** pasa a la siguiente. Cuenta igual si
lo decides en el timeline, con una tecla, con el clic derecho o moviendo un borde. Para volver a dejarla sin
ver, púlsala otra vez y usa **Sin ver**.

El menú de arriba enseña solo un tipo. **Dar … por vistas** marca de una vez todas las que enseña la lista,
por ejemplo las pausas. No cambia ningún corte y **⌘Z** lo deshace. No hace falta verlo todo para aplicar
los cortes.

### Ajustar un corte o una pausa

En **Original**, el borrador ocupa una fila sobre las voces:

| Aspecto | Significado |
|---|---|
| Violeta | Un corte de contenido |
| Azul | Una pausa que se acorta o se quita |
| Contorno verde con ✓ | Lo conservas tú |
| Contorno ámbar discontinuo | Apartado. Choca con algo que protegiste y no se corta hasta que decidas |
| Línea azul fina abajo | Una pausa que se queda |

Pulsa un corte para ver su motivo bajo el timeline. Después puedes usar el ratón, el clic derecho o el
teclado:

| Para… | Con el ratón | Con el teclado |
|---|---|---|
| Quitar más o menos | Arrastra un borde. **Esc** cancela | `[` y `]` llevan el inicio y el fin al cabezal |
| Conservarlo | Clic derecho → **Conservar (no se corta)** | `X` |
| Quitarlo | Clic derecho → **Quitar al aplicar** | `P` |
| Darlo por bueno | **Visto** | `E`, o `⇧E` para pasar al siguiente |
| Volver a la propuesta | Clic derecho → **Restaurar la propuesta** | `Supr` |
| Ir al siguiente o al anterior | | `Tab` / `⇧Tab` |

`E` no cambia el corte: dice que está bien como está, tanto si se quita como si se queda. Con `E`, `⇧E`, `X`
y `P` puedes recorrer la lista entera sin soltar el teclado, también las voces y las cámaras. Estas teclas
valen en **Original**. En [Con cortes](#original-y-con-cortes) se usan los botones de la lista.

**⌘Z** deshace cualquiera de estos ajustes, y la fila vuelve a quedar sin ver si aún no la habías visto. Lo que
das por visto con `E` o con **Visto** no se deshace con **⌘Z**: usa **Sin ver**.

Si la app no deja mover un borde más allá de un punto, es porque ahí empieza algo protegido. Las pausas que
cumplen una función, como las que siguen a una pregunta o preparan una risa, se pueden acortar pero no quitar
del todo.

También puedes cortar, proteger una zona o dejar una nota con las herramientas de siempre. El
borrador se calcula otra vez y lo tuyo manda.

### El ritmo de las pausas

Elige el ritmo en la franja o en **Secuencia → Ritmo de las pausas**. La app lo recuerda para el
próximo episodio.

| Ritmo | Pausas que no toca | Lo que suele dejar al acortar |
|---|---|---|
| **Tranquilo** | Hasta 1,5 s | De 0,7 a 1,3 s |
| **Normal** | Hasta 1,1 s | De 0,5 a 0,9 s |
| **Ágil** | Hasta 0,8 s | De 0,35 a 0,6 s |
| **Sin tocar pausas** | Todas | |

Son medidas aproximadas, porque también cuenta cómo se habla alrededor. El ritmo se elige antes de
pedir los cortes. Si lo cambias después, pulsa **Pedir otra propuesta**. Lo que ajustaste a mano
vale también en la nueva, si propone ese mismo corte.

### Original y Con cortes

El conmutador **Original | Con cortes** está en la barra sobre el timeline. También puedes pulsar **⇧⌘M**.

- **Original** enseña el episodio entero. Aquí se edita.
- **Con cortes** enseña el programa como quedará, con sus cámaras y sin los tramos que se quitan.
  Sirve para ver y escuchar.

Al cambiar de vista sigues en el mismo punto. En **Con cortes**, pulsa una unión para seleccionarla y
**⇧ + Espacio** para escucharla. Con doble clic la ves en **Original**, donde puedes ajustarla.

### Aplicar y deshacer

**Aplicar cortes** aparece en la franja cuando ya lo has visto todo. Para aplicar antes, usa **IA →
Revisar borrador de Podcast → Aplicar al timeline**. Si quedan avisos, la app te lo pregunta.

Al aplicar, los cortes pasan a los carriles de recortes del timeline y la app dice cuánto dura el episodio.
Lo que conservaste queda anotado y una propuesta futura no lo quitará. **⌘Z** devuelve el borrador con
todos tus ajustes.

Con todo revisado, la franja enseña **Exportar…**, que abre [Salida](#exportar-timeline), y **Shorts…**. Al
exportar el episodio dice el nombre del archivo y ofrece **Mostrar en Finder**. Si después cambias los cortes
o las cámaras, vuelve **Exportar…**, porque ese archivo ya no es el episodio de ahora.

Si prefieres que la IA cambie su propuesta, [háblale sobre el montaje](#hablar-sobre-el-montaje).

## Shorts

La ventana **Shorts** busca en el episodio **ya cortado** los momentos que se entienden solos. Ábrela
desde **IA → Shorts**, en el panel derecho o en el menú, o con **Shorts…** en la franja.

### Buscar shorts

1. En **Buscar con**, elige **Claude** o **Codex**, el modelo y el razonamiento. De inicio usa Claude
   con Opus 5.6.
2. Indica cuántos quieres y cuánto deben durar. De inicio pide entre 10 y 15, de 20 a 75 segundos.
   En **Qué buscas (opcional)** puedes contar qué te interesa.
3. Pulsa **Buscar shorts**. Si hay cortes sin aplicar, la app pregunta si los aplicas antes.

La IA busca candidatos, los lee a ciegas como si no conociera el episodio, corrige los flojos y elige
los mejores. Puede entregar menos de los que pediste si no hay suficientes buenos, y lo explica.
Puedes cerrar la ventana mientras trabaja. Si la detienes o falla, **Continuar** sigue sin repetir lo
ya respondido.

### Revisar y ajustar un short

La lista enseña la nota, el título, el tono y la duración. Al lado verás por qué funciona, su gancho y
su punto débil.

- **Ver en el timeline**, o doble clic, abre el short. Ajústalo como cualquier
  [montaje](#7-montaje-clips-reordenables-y-pistas-de-video): mueve bordes, corta o reordena. Los
  cambios se guardan solo en ese short.
- **Aceptar** y **Descartar** deciden, y la lista pasa al siguiente por decidir. En la lista también
  valen `E` y `X`, y las flechas ↑ ↓ pasan de uno a otro.
- **‹** y **›** cambian de short sin salir del timeline. **Lista** los enseña todos y **Volver** deja
  el timeline como estaba.
- **⌘Z** deshace una decisión o un ajuste. Si llegas a deshacer la búsqueda entera, **⇧⌘Z** la recupera.

**Buscar otra vez…** conserva los aceptados, los ajustados y los descartados. Solo sustituye los que
estaban por decidir. Si cambias los cortes del episodio después de buscar, la ventana lo avisa. Pulsa
**Actualizar** para pasar los shorts a los cortes de ahora.

### Exportar los shorts

1. En **Formato**, elige **Del episodio** o **Vertical 9:16**. El vertical amplía cada cámara hasta
   llenar la pantalla del móvil. En Premiere puedes recolocar la imagen. La app recuerda el último que
   elegiste en este Mac. La primera vez usa el del episodio. Vale para esta ventana: lo que exportes
   desde **Salida** con un short abierto sale en el formato del episodio.
2. Pulsa **Exportar … shorts a Premiere**. Salen todos menos los descartados, también los que siguen
   por decidir.

Los archivos quedan en `Exports/Shorts/`, dentro del proyecto. Si ya había otra exportación distinta,
la nueva va a una carpeta `Versión 2` y la anterior no se toca.

| Archivo | Para qué |
|---|---|
| `Shorts.xml` | Impórtalo en Premiere. Trae una secuencia por short |
| `Shorts.podcast-shorts.json` | Todos los shorts con sus subtítulos, para el panel **Shorts** de Premiere |
| `01 Título.json`, `02 Título.json`… | Los subtítulos de cada short por separado |

### Los subtítulos

- El XML no lleva los subtítulos dentro. Van en los archivos `.json`, palabra por palabra y con los
  tiempos del short ya montado. Una cifra como «2.400», una web o «Coca-Cola» cuentan como una sola palabra. En los
  episodios transcritos con una versión anterior solo se juntan las cifras.
- Cada bloque es de una sola voz. Si dos personas hablan a la vez o se contestan con palabras sueltas muy
  seguidas, un bloque puede salir algo más tarde para que dé tiempo a leerlo y no se mezclen las frases.
  También puede salir antes de que acabe la frase en curso: un «claro» o un «sí» de otra persona se enseña
  mientras aún suena el final de esa frase, que ya se ha podido leer.
- Se hacen al exportar. Si cambias un short, exporta otra vez.
- El texto es el de la transcripción. Si una palabra está mal escrita, corrígela en Premiere.

## Encargar el episodio a un agente

Con **Agente**, arriba, un agente de IA lleva el episodio entero: lo prepara, pide los cortes y los juzga, los
aplica, repasa las cámaras, saca los shorts y lo exporta todo para Premiere. Tú dices qué quieres y miras el
resultado. El agente solo usa las herramientas de la app: no toca tus archivos ni abre otros programas. También
está en el menú **IA → Agente…**.

Se diferencia de **Preparar episodio** en quién decide. Allí nada se corta hasta que tú lo aplicas. Aquí el
agente aplica los cortes para poder exportar, y después puedes deshacerlo todo junto.

### Qué te pide

| Dato | Qué poner |
|---|---|
| **Micros y cámaras** y **Carpeta del proyecto** | Todos los archivos a la vez y una carpeta vacía. Si el proyecto ya tiene pistas, no lo pregunta |
| **Qué quieres que haga** | Ya viene escrito. Añade lo que deba respetar, por ejemplo «No quites la historia de la mudanza» |
| **Ritmo** y **Duración mínima** | El [ritmo de las pausas](#el-ritmo-de-las-pausas) y, si quieres, un mínimo como `45:00`. Salen los que ya elegiste para este episodio |
| **Shorts** | Si los quieres, cuántos, de qué duración y si van en vertical |
| **Con** | Claude o Codex, el modelo y el razonamiento |

Pulsa **Empezar**, o **Conectar y empezar** si falta la sesión. La transcripción se envía a la cuenta que
elijas y la conversación queda guardada en Claude Code o en Codex. El audio y el video no salen del Mac. El
agente lee el episodio varias veces, así que gasta más uso que pedir una sola propuesta.

### Mientras trabaja

La franja dice en qué fase está. **Ver** abre la ventana **Agente**, con una bitácora de lo que hace y por qué.
Puedes ver y escuchar el episodio, y también corregirlo: lo que decides tú, el agente no lo cambia. Mientras
trabaja, el Mac no se duerme solo. Si te necesita, se para o acaba, te avisa con una notificación.

| Qué ves | Qué hacer |
|---|---|
| «Falta decir quién sale en cada cámara» | Pulsa **Elegir cámaras**. Mientras tanto, sigue con lo que puede |
| «quedan 15 consultas» | Nada. Cada encargo tiene un tope, para que no gaste sin medida |
| «El encargo ha usado 90 de 90 consultas» | **Ampliar** le deja seguir, **Exportar lo aplicado** termina con lo que hay y **Parar** lo detiene |
| «Límite de uso de… Sigue solo a las…» | Espera, o pulsa **Seguir con** el otro agente |
| «Límite de uso de… Podrá seguir a las…» | Lo dirige un agente externo. A esa hora el Mac te avisa para que vuelvas a él |
| «El trabajo lleva 30 min sin dar señales» | Pulsa **Cancelar trabajo** si crees que se ha quedado colgado |

### Pausar y seguir

- **Pausar** detiene al agente. Si hay un trabajo en marcha, como la transcripción, termina.
- **Cancelar trabajo** detiene también ese trabajo.
- Si cierras la app o abres otro proyecto, el encargo queda en pausa.
- **Continuar** sigue desde lo que hay ahora. Hasta que lo pulses no se gasta nada. Si falta la sesión, el botón
  es **Conectar y continuar**.
- **Nuevo encargo…** guarda el anterior y empieza otro desde lo que hay.

### Al terminar

- **Revisar** abre la lista [Por revisar](#la-lista-por-revisar) con los puntos que el agente cree que conviene
  escuchar. Sale solo si hay alguno.
- **Mostrar en Finder** enseña lo exportado.
- **Informe** cuenta lo que hizo y con qué motivos.
- **Deshacer lo del agente** deja los cortes, las voces, las cámaras y los shorts como estaban antes del
  encargo. Si durante el encargo cambiaste tú algo de uno de esos grupos, por ejemplo un corte, ese grupo se queda
  entero como está, también con lo que hizo ahí el agente. La app te lo dice antes. La transcripción y lo exportado
  no se borran. **⌘Z** lo recupera.

El episodio y los shorts quedan en `Exports/`, como cuando los exportas tú. El informe, la bitácora y los
encargos anteriores están en [`AI/agente/`](#archivos-del-proyecto).

### Que lo dirija un agente externo

Si ya usas Claude Code, Codex o la app de Claude, pueden leer el episodio abierto y moverse por él. También
pueden llevar un encargo entero.

1. En la ventana **Agente**, pulsa **Conectar un agente externo…** y marca **Permitir agentes externos**.
2. Copia la orden de tu programa y pégala donde dice su fila. La app no la ejecuta. Solo hace falta una vez.
   Lo de la app de Claude es un archivo entero: si el tuyo ya tiene otros servidores en `mcpServers`, no lo
   sustituyas y añade solo «transcriptor» entre ellos.
3. Para que lleve el episodio, crea el encargo con **Otro agente** en **Dirige**. Después vuelve a tu agente y
   escribe «continúa».
4. Cada vez que acabe un trabajo largo, se renueve el uso o contestes una pregunta, el Mac te avisa. Haz lo mismo.

Manda uno solo a la vez. Si cierras su programa y lo abres de nuevo, escribe «continúa» y sigue. Para que mande
otro con el primero abierto, pulsa **Pausar** y **Continuar**.

**Que siga el agente de la app** le quita el mando y continúa el mismo encargo. Al desmarcar el permiso se corta
el acceso en el acto. El detalle de las herramientas está en el [contrato del agente](contrato-agente.md).

## Crear, guardar y recuperar un proyecto

1. **Preparar episodio** e **Importar** (⌘I) piden la carpeta la primera vez. También puedes crear el
   proyecto antes con **Archivo → Nuevo proyecto** (⌘N) o con el menú ▾ junto a su nombre. Elige una
   carpeta vacía o créala en el selector.
2. Añade los videos y audios. Tras sincronizar, revisa una frase o palmada al principio, hacia la
   mitad y cerca del final.
3. **⌘S** guarda el proyecto. El guardado automático revisa los cambios cada 15 s
   cuando el editor está libre. También se guarda al cerrar. Usa **⌘O** y selecciona
   `Proyecto.transcriptor` o elige **Archivo → Abrir recientes**.
4. **Guardar como** (⇧⌘S) copia la secuencia activa, sus datos editoriales y la
   carpeta AI a otra carpeta vacía. Las cachés, el historial anterior y las exportaciones
   se quedan en el proyecto de origen. Ambos proyectos comparten los archivos de medios.
5. Si al abrir falta un original o ya no es el mismo archivo, la app dice cuál y te lo pide. No abre
   el proyecto con otro distinto, aunque se llame igual. Un proyecto antiguo puede nombrar varios,
   porque no guardaba los datos de cada uno.
   Para mover el proyecto, conserva la carpeta completa y lleva por separado los originales.

En macOS, abre cada proyecto en una sola instancia de Transcriptor. Para cambiar
de ventana, cierra primero el proyecto en la otra. El bloqueo de la carpeta se
libera también si la aplicación termina de forma inesperada. Este mecanismo es
local y no coordina la edición simultánea de copias en la nube.

### Si no se puede guardar

La app no cierra ni cambia de proyecto sin avisar. Dice el motivo y te deja elegir:

| Qué ha pasado | Qué puedes hacer |
|---|---|
| La carpeta del proyecto ya no está en su sitio | **Usar esa carpeta**, si la app sabe adónde se movió, o **Buscar la carpeta…** |
| El disco está desconectado | Conéctalo y pulsa **Volver a intentar** |
| No queda espacio o no hay permiso | Resuélvelo y pulsa **Volver a intentar**, o cancela y usa **Guardar como** en otro disco |
| Quieres salir de todos modos | **Cerrar sin guardar**. Se pierde lo que cambió desde el último guardado |

Si falla al deshacer, todo sigue como estaba y puedes repetir **⌘Z** cuando se pueda guardar.

Si no se pueden leer las cámaras, el montaje, los shorts, las zonas y sus notas o tus ajustes guardados, la app
lo avisa. Antes de guardar otros, deja a su lado una copia con «dañado» en el nombre.

### Recuperar una versión anterior

**Archivo → Recuperar versión** ofrece hasta doce estados anteriores en `Autosave/`.
La reproducción, la navegación y el zoom se guardan sin gastar versiones automáticas.
La copia adicional `Autosave/Actual.transcriptor` guarda también el texto de las
marcas, capas, recortes, montaje, shorts y ajustes del borrador. Al abrir el proyecto, si falta un archivo de
edición de esa copia o el JSON está dañado, el editor ofrece recuperarlo. Si solo falta un archivo y respondes
**No**, el proyecto se abre como está y esa copia queda como una versión más de **Recuperar versión**.
También puedes elegir directamente esa copia con ⌘O y confirmar la restauración.
Las copias anteriores a esta mejora solo contienen el manifiesto. Conserva la
carpeta completa para mantener las transcripciones y los chats.
Al elegir una versión histórica, se abre otra secuencia y se conserva la sesión anterior.
Incluye marcas, capas, recortes, montaje, shorts y ajustes del borrador. Conserva el chat y la
transcripción disponibles en esa sesión. Un borrador que aplicaste después de guardar esa versión
vuelve a estar pendiente. El historial de deshacer es local a la sesión abierta.
Para guardar una versión duradera antes de un cambio importante, usa **Guardar como**.

**Proyectos anteriores.** Abre el medio o `.tseq` desde **Archivo → Abrir medio antiguo**.
También puedes elegir **Abrir proyecto editorial** para localizar un master anterior.
Se conserva su sistema de carpetas. Para iniciar un proyecto nuevo con esos originales,
crea una carpeta vacía e importa los archivos audiovisuales. Las ediciones antiguas
se mantienen en el proyecto anterior.

## Conceptos

- **Tiempo de Fuente.** Cada original tiene su propio cero. En la secuencia sincronizada,
  un instante se coloca según `inicio + tiempo original × escala del reloj`. El audio
  incluye su desfase interno. Cada clip de Montaje añade su propia entrada y posición.
  Una palabra puede aparecer varias veces si reutilizas un tramo.
- **Pista de voz.** Cada pista marcada como VOZ se procesa por separado: Whisper, alineación
  MMS (timestamps de palabra de ~50 ms), risa, intensidad y emoción acústica. Una pista
  puede contener varias personas. Con un micrófono por persona puedes atribuir la voz por pista.
- **Master editorial.** `<nombre>.editorial.master.json`: todas las palabras y eventos una
  sola vez, más la conversación global con todas las pistas intercaladas por tiempo.
- **Conversación para lectura y AI.** `views/conversation.md` agrupa fragmentos consecutivos
  de un hablante en párrafos, conservando texto, tiempos y referencias originales. No mezcla
  cambios de hablante, solapes ni pausas largas. `conversation.readable.json` incluye el texto
  agrupado y todos los IDs originales de cada bloque; `conversation-signals.md` conserva el
  detalle fragmento por fragmento con señales acústicas. Para elegir contenido, empieza por
  la conversación legible y devuelve referencias originales o tiempos de los cortes.
- **Bloques (chunks).** División del podcast en partes de hasta 50 minutos por cambio de
  tema. Los propone una AI externa y se revisan en la app.
- **Recortes.** Tramos «de aquí a aquí» que se quitarían del video: los propone la
  heurística de silencios (azul), la AI (violeta) o los dibuja la persona (naranja). Lo que
  se quita es la unión de los recortes activos.
- **Identidad por contenido.** Los proyectos se reconocen por fingerprint del medio, no por
  ruta: mover o copiar el video no rompe nada.

## Importar y organizar pistas en Mac

**Preparar episodio** ya importa, aparta lo que sobra y sincroniza. Esta sección es para hacerlo por
partes o corregir algo.

- Pulsa **⌘I** para añadir archivos. En el selector usa **⌘** para elegir varios o **Mayús**
  para seleccionar un grupo. Si ya tienes A en el timeline, importar B conserva A.
- **+ Audio** carga el sonido, incluso desde un video. **+ Video** carga solo la imagen.
  **Importar** incluye ambos, salvo que haya micros sueltos: entonces el sonido de cámara solo sirve
  para sincronizar. Volver a elegir el mismo archivo omite las pistas ya presentes. Una copia con otro
  nombre también se aparta.
- En un episodio ya transcrito, lo que añades busca su sitio por el sonido. Las voces transcritas no se
  mueven. Un micro nuevo entra sin palabras hasta que pulses **Reanudar** en **Audio**.
- Desde **Pistas** o el menú **Secuencia** puedes crear pistas vacías. Haz clic en una
  para elegir el archivo, o en la × para quitarla. En **Pistas** también puedes reordenar
  y quitar pistas sin modificar los originales. La ventana se queda delante y se cierra con Esc o ⌘W.
  Los controles **M** y **S** afectan la escucha.
  Marca **VOZ** solo en las pistas que quieras transcribir.
- Selecciona **V1**, **V2** u otra cámara para cambiar el monitor de Fuente.
  En Montaje, el menú contextual **Cámara de la selección** fija el ángulo por clip.
  Los clips sin ángulo explícito siguen al monitor. En **Pistas** puedes bloquear
  medios o desvincular la cámara de su audio. En **Vista → Altura de pistas**
  hay cuatro tamaños.
- En **Fuente → Selección**, arrastra una onda o un clip horizontalmente para ajustar su
  inicio. El video lleva consigo el audio del mismo archivo que ya esté alineado con él.
  Mantén **⌥** al empezar el arrastre para mover solo la imagen. Pulsa **Esc** para
  cancelar el gesto o **⌘Z** para deshacerlo. En **Pistas** puedes pulsar el tiempo de
  inicio e introducir los segundos exactos.
- **Sincronizar** compara el sonido de las grabaciones con la cámara en monitor, incluso
  si la añadiste con **+ Video**. Si falta sonido prueba con otra cámara disponible.
  Cuando ya hay transcripción, la referencia son las voces transcritas y solo se mueven
  las cámaras y los micros nuevos. Mira [Añadir cámaras a un episodio ya recortado](#añadir-cámaras-a-un-episodio-ya-recortado).
  En proyectos de solo audio usa la primera pista con señal. La app conserva el audio
  previo al inicio de cámara y señala las pistas sin coincidencia fiable para revisarlas.
- Antes de transcribir, un ajuste sencillo de tiempo reutiliza las formas de onda.
  Si ya hay edición o transcripción, la app prepara otra sesión dentro del proyecto.
  Al cambiar un reloj, traslada los tiempos del habla de la pista correspondiente.
  Los cortes y las marcas manuales quedan en su tiempo de Fuente. Revisa las uniones.
  Si añades un micro que empezó antes, todo el episodio se desplaza con sus cortes, marcas, montaje y
  shorts, para no perder lo que grabó. Si lo quitas sin haberlo transcrito, todo vuelve a su sitio.
  También se conserva la transcripción al reordenar pistas o añadir cámaras.
  Si quitas una cámara, los planos que habías corregido con ella solo quedan en la versión anterior.
  El **Registro** dice cuántos son.
  Procesa de nuevo para incorporar voces nuevas o recalcular el aislamiento.
  Quitar una voz transcrita deja la transcripción en la versión anterior. Para volver a ella, usa
  **Archivo → Recuperar versión**.
  Si **⌘Z** sobre un cambio de pistas fuera a quitar trabajo hecho después, antes te pregunta.
- Desliza dos dedos sobre el inspector derecho para recorrerlo. En el timeline, desliza
  verticalmente para ver más pistas y horizontalmente para moverte por el tiempo al ampliar.

Cada sesión guarda su `Secuencia.tseq` en `Sequences/<id>/`. El archivo contiene
referencias. Para proteger las ediciones, abre `Proyecto.transcriptor` con **⌘O**.
La aplicación impide abrir una secuencia interna como medio antiguo.
Las sesiones con ediciones y los derivados pueden ocupar espacio aunque
el número de versiones de guardado sea limitado. No borres subcarpetas a mano.

## Micrófonos y vMix

Para dos o más voces en pistas separadas abre **Micrófonos**. Puedes sincronizar los archivos,
filtrar voces que se cuelan y usar una selección del timeline como muestra de una persona. La ventana
se queda delante mientras eliges en el timeline, y se cierra con Esc o ⌘W.
**vMix en vivo** propone planos sin transcribir y permite controlar las cámaras tras confirmar.
Consulta la [guía de micrófonos y vMix](microfonos-y-vmix.md).

## Transcribir pistas largas

En las pistas mono WAV o FLAC a 16 kHz de al menos diez minutos, el detector de
voz mantiene su estado entre lecturas. Whisper procesa hasta tres minutos de voz
por lote y devuelve los tiempos de la grabación original. MMS lee solo el tramo
que alinea. Estas optimizaciones se activan automáticamente en los audios
normalizados del proyecto. El audio original permanece intacto.

Una transcripción nueva puede variar cerca de un cambio de lote, en especial
durante un monólogo sin pausas. Revisa los empalmes de oído. Para corregir solo
la sincronización, mueve la pista sin volver a transcribir.

## Buscar y seleccionar texto

Después de procesar las voces, pulsa **⌘F** en el timeline o elige **Vista → Buscar en la
transcripción**. También está el botón **Buscar en la transcripción** en la pestaña **Edición** del panel de la
derecha. Busca una frase o el nombre de un hablante, con o sin tildes. **Intro** y **⇧ Intro** recorren las intervenciones
que coinciden y llevan el cabezal a Fuente. Pulsa un tiempo para saltar a otra
intervención. **Ir al cabezal** vuelve a la página de la posición actual.

Selecciona texto con el ratón y pulsa **Marcar rango**. Los extremos se ajustan a
palabras completas. Si la frase carece de tiempos por palabra o difiere de la
alineación, se toma la intervención completa. El rango incluye las voces simultáneas
y las pausas entre los extremos. Cada página muestra hasta 60 intervenciones.
Para seleccionar más, marca el intervalo en la regla del timeline.

**Preparar en IA** marca el rango y abre **Podcast** con **Solo rango de Fuente**
activado. Revisa los límites, el mínimo de duración, la pasada y tu instrucción
antes de enviarla. **Ver Markdown** conserva la vista completa
con los identificadores de las intervenciones.

## Zonas IA

1. En **Automático → Fuente**, importa audio o video. Con **Selección**, arrastra en un
   espacio vacío del carril ámbar **Zonas IA**, bajo la regla. Puedes hacerlo antes de
   transcribir. Mientras se procesa el proyecto, los gestos se bloquean.
2. Escribe el comentario. Por ejemplo, «Encuentra el inicio de la respuesta y conserva
   la pregunta que le da contexto». Puedes añadir un título o ajustar los tiempos.
   **Nota**, **Incluir** y **Excluir** expresan intención editorial. **Guardar zona**
   o **⌘ + Intro** confirma y **Esc** cancela el borrador.
3. Haz doble clic para editar. Arrastra el cuerpo para mover la zona o los extremos
   para ajustar sus límites. **Shift + arrastre** en espacio vacío conserva la selección
   múltiple. En Mac usa **⌘ + Z** para deshacer y **⌘ + Shift + Z** para rehacer.
4. Procesa las pistas de voz. Abre **IA** y pulsa **Enviar zonas**. La primera vez,
   elige el agente, el modelo y el razonamiento y confirma con **Enviar**. En las siguientes
   rondas, **Enviar zonas** puede enviar directamente con los ajustes guardados.
5. Mira el carril **Respuestas**, que lleva el nombre del agente. Cambia el comentario de origen y vuelve a
   pedir otra ronda. Para recibir cortes que afecten a la exportación usa **Podcast**
   o la ventana de [shorts](#shorts). Las respuestas de zonas que aceptes se incluyen como indicaciones.

## Codex, Claude y Premiere

**Preparar episodio** pide la propuesta por ti. Esta ventana sirve para pedirla a tu manera, hablar con
el agente y comparar versiones. Entra en **IA → Abrir conversación** y elige arriba **Codex** o
**Claude**. Los dos trabajan igual. Después elige el modelo y
el razonamiento. La lista viene de tu cuenta y **Reconectar** la renueva. La transcripción
local y la exportación de JSON no requieren enviar una petición al modelo.

Transcriptor recuerda en cada proyecto el último agente y el modelo de cada uno. Puedes
cambiar de agente en mitad de un chat o de un borrador. El nuevo recibe lo hablado hasta
entonces y sabe qué respondió el otro. El historial indica quién contestó cada vez.

### Conectar tu cuenta

| Agente | Qué necesita | Cómo se inicia sesión |
|---|---|---|
| **Codex** | Codex CLI o la app de ChatGPT | Pulsa **Iniciar sesión en ChatGPT** en la ventana |
| **Claude** | La app de Claude o Claude Code | Pulsa **Iniciar sesión en Claude** en la ventana |

Se abre el navegador. Aprueba el acceso y vuelve a la ventana, que carga tus modelos. La sesión la
guarda el programa de cada agente y Transcriptor no ve tu contraseña. Estar dentro de la app de Claude
no basta, porque Claude Code usa una sesión propia. Si el navegador no confirma el acceso, ejecuta
`codex login` o `claude auth login` en Terminal.

### Qué lee el agente

El agente integrado lee la conversación del máster y recibe las etiquetas de las voces y
pistas del rango que analiza. No hace falta buscar los JSON ni adjuntarlos.

### Usar tus guías de recorte

Al elegir **Podcast** se activa **Usar recortes-podcast**. En el modo **Shorts** de la conversación se
activa **Usar recortes-shorts**. Pulsa **Ver guía** para leer el texto antes de enviarlo.
Puedes desmarcar la casilla en cualquier momento antes del envío. Transcriptor
recuerda cada elección por separado en el proyecto. **Zonas** sigue funcionando
sin guía.

En **Prompt extra (opcional)** puedes añadir indicaciones para esa ronda, por ejemplo,
«Conserva la historia de cómo empezamos y las risas del final. Acorta la introducción».
También puedes dejarlo vacío. Tu indicación tiene prioridad sobre las preferencias
de la guía dentro del rango, la pasada, las decisiones protegidas y los límites elegidos.
Al desmarcar la casilla se conserva tu texto y se omite la guía en ambas lecturas.
El historial indica qué guía usaste en cada envío.

Las guías incluidas adaptan los criterios de los dos archivos de Premiere al editor.
Transcriptor reconstruye el montaje y envía los criterios de revisión junto con
el texto que queda. Activar una guía añade texto a las consultas existentes.
No requiere instalar nada, ejecutar scripts ni volver a procesar las voces.

### Elegir el resultado

- **Zonas** responde con sugerencias sobre tus marcas. Puedes editar, mover, aceptar
  o desactivar cada respuesta. Las notas del autor se guardan en `Secuencia.marcas.json`.
- **Podcast** pide el mínimo de duración del episodio completo. Escribe `45:00` para
  45 minutos. El cálculo considera la unión de todos los recortes activos. Una zona
  de autor con **Incluir** protege ese tramo. Escucha el resultado con **Saltar recortes
  al reproducir**. Elige **General**, **Silencios**, **Muletillas**, **Ritmo**,
  **Desvíos**, **Duración**, **Continuidad** o **Empalmes**. Si las pausas ya están medidas, en
  **Pausas medidas** eliges su [ritmo](#el-ritmo-de-las-pausas) o **Sin tocar pausas**. Al enviar, pasa a
  ser el ritmo de este episodio. Si ya aplicaste cortes con otro ritmo, **Sin tocar pausas** deja aquí sus
  pausas como están. Para recuperarlas, elígelo en la franja y pulsa **Pedir otra propuesta**.
  El agente recibe los intervalos de risa detectados. Un recorte de Podcast que parta
  una risa queda apartado hasta que decidas. En **Silencios** se comprueban todas las
  pistas transcritas y se dejan 250 ms de margen alrededor de cada risa detectada.
  Para trabajar en un fragmento, en Fuente arrastra con el botón derecho sobre
  la regla y marca **Solo rango de Fuente**. La transcripción de la propuesta y
  de su revisión se limita a las palabras completas del rango. Los comentarios
  que lo cruzan y el historial elegido pueden contener información externa al rango.
  La siguiente ronda solo puede sustituir propuestas pendientes de la misma pasada
  dentro de la selección. Quedan protegidas las demás pasadas y las decisiones
  manuales, aceptadas o desactivadas. Para recuperar una pregunta ya aceptada,
  desactiva primero el recorte correspondiente.
- **Shorts**, dentro de la conversación, es la búsqueda anterior y no se mezcla con la ventana de
  [shorts](#shorts), que es la recomendada. Busca piezas independientes, inicialmente de 40 a 120
  segundos. Puedes ajustar cantidad y límites. Cada elemento del carril azul es un short
  con uno o varios fragmentos. El número del fragmento indica el orden de montaje.
  Haz doble clic para cambiar los rangos en orden de reproducción. La posición
  horizontal siempre representa tiempo de fuente. Una zona **Excluir** impide
  proponer fragmentos que la atraviesen.

Para pedir una ronda nueva, escribe tus indicaciones y pulsa **Enviar** o
**⌘ + Intro**. Al aplicar una ronda, se reemplazan las propuestas pendientes dentro
de su alcance y se mantienen las decisiones editadas, aceptadas y desactivadas.
Para descartar una sugerencia de forma persistente,
desactívala. Borrarla deja libre el tramo para futuras propuestas. **⌘ + Z**
deshace una ronda en el timeline. Los mensajes del chat permanecen disponibles.

### Revisar un borrador de Podcast

Transcriptor guarda la propuesta en cuanto la recibe. Para retomar una pasada, abre
**IA → Podcast → Borradores** y elige su versión, por ejemplo **V1**. También puedes
usar **IA → Revisar borrador de Podcast**. Abrirla reconstruye los diagnósticos
localmente y conserva el archivo original, incluso si antes decía «No aplicable».
Si ya aplicaste una versión, abrir otra solo la enseña mientras la ventana está abierta. Si la
ajustas, se queda como borrador.

#### Qué resuelve la app y qué necesita una decisión

Transcriptor resuelve por su cuenta lo que tiene una sola respuesta y lo cuenta en
**Ajustes automáticos de Transcriptor**. Un recorte quita solo lo que señaló el agente. Si dos voces
se pisan, el borde cede para no cortar la que se queda. Dos recortes seguidos se unen cuando entre
ellos solo queda un silencio muy corto. También descuenta lo que ya quita una decisión anterior.

Un recorte queda **apartado** si choca con algo que solo tú o el agente podéis decidir,
como una zona protegida, un recorte que desactivaste o una risa partida. El resto del
montaje sigue siendo válido y se puede revisar y aplicar. Solo unos pocos problemas
afectan al conjunto e impiden calcularlo. El más habitual es quedarse por debajo de la
duración mínima.

En **Fuente**, los problemas aparecen en ámbar. Pulsa una marca, elige una entrada de la lista o usa
las flechas. **Ir a Fuente** acerca la vista al tramo. Para cambiar tú un corte, mira
[Ajustar un corte o una pausa](#ajustar-un-corte-o-una-pausa).

#### Hablar sobre el montaje

Escribe con tus palabras en cualquier versión y pulsa **Enviar** o **⌘ + Intro**:

- «Arregla lo que está mal». Es también lo que se envía si dejas el texto vacío y hay problemas.
- «¿Por qué quitaste ese fragmento?». El agente responde y los recortes siguen igual.
- «Eso era importante para entender la respuesta posterior, recupéralo».

El agente puede recuperar un recorte, mover sus límites, unirlo, dividirlo, sustituirlo o
añadir otro. Lo que tú ajustaste no lo toca. El menú **puede cambiar** marca hasta dónde llega. Lo que
queda fuera se conserva idéntico. Para pedir otra opinión, cambia de agente arriba y escribe sobre la
misma versión.

| Alcance | Recortes que puede cambiar |
|---|---|
| **Todos los problemas** | Los señalados y los que están pegados a ellos. Si falta duración, todos |
| **Este problema** | Los del problema que tienes en pantalla |
| **Rango de Fuente** | Los que toca el rango que arrastras con el botón derecho en la regla |
| **Todo el montaje** | Cualquiera |

Con cada petición viajan la lista de recortes con sus motivos, tu encargo original, lo
hablado hasta esa versión y la transcripción de los pasajes implicados. Si el agente
necesita leer otro pasaje, lo pide. Cada envío usa como máximo tres consultas, sumando
lecturas y reintentos. Si la petición cambia una versión cuya continuidad ya estaba
revisada, una más comprueba los empalmes nuevos.

Transcriptor comprueba cada cambio por separado. Si uno no se puede aplicar, le explica
el motivo al agente para que lo corrija y, si sigue sin poder, conserva los demás y lo
muestra en **Transcriptor no aplicó una parte**. La respuesta se guarda siempre como otra
versión, también cuando no cambia nada. Usa **Ver V1** o el selector para comparar.

#### Revisar los empalmes y aplicar

**Revisar la continuidad** lee el texto que quedaría y señala preguntas
perdidas o respuestas sin premisa. No propone otros recortes. Cada aviso se puede
corregir desde el mismo cuadro de texto. Después solo se vuelven a revisar los empalmes
que han cambiado, también por tus ajustes, y se conservan los demás avisos.

**Aplicar al timeline** pasa la versión al editor. **Aplicar con avisos** y **Aplicar sin
revisión** piden confirmación. Si se interrumpe la revisión, **Reintentar solo la
revisión** comprueba los mismos cortes. **⌘Z** deshace la aplicación. **Volver al chat**
conserva la propuesta y **Descartar versión** la archiva.

El borrador se ve sobre las voces, en modo **Fuente**, hasta que lo aplicas o lo descartas. Si después
cortas, proteges una zona o dejas una nota, se calcula otra vez y lo tuyo manda. Solo se oculta y queda
en **Solo lectura** si cambia lo que se dice, por ejemplo al descartar palabras. Deshaz ese cambio con
**⌘Z** o elige otra versión compatible. Lo que ajustas en un corte vale para todas las versiones que lo
tengan. Si el agente no llegó a devolver una propuesta, no hay un borrador nuevo que recuperar.

Los borradores se guardan en `AI/drafts/<huella>/podcast/` dentro del proyecto.
En proyectos antiguos se guardan en `.transcriptor/codex/drafts/<huella>/podcast/`
dentro de la carpeta editorial. Pueden contener texto sensible. Para llevar los
cortes a Premiere, aplica la versión elegida y pulsa **Premiere · JSON…**.

### Seguir un pedido

Al enviar, se abre **Actividad** en la misma ventana. Arriba verás el modo, la
pasada de Podcast y el tiempo total. Cada línea indica cuándo ocurrió ese evento
desde el inicio del pedido.

- **Preparación** indica el número de palabras y zonas del episodio o del rango elegido.
- **Propuesta** identifica cada llamada al agente. Cuando el modelo publica un resumen
  de actividad, aparece en cuanto lo recibe la app. La frecuencia depende del modelo.
- **Validación** comprueba la propuesta con los tiempos y las decisiones del proyecto.
  En Podcast, el borrador muestra el resumen y los motivos de hasta tres recortes.
- **Continuidad** revisa cómo quedaría la conversación. En Podcast, los avisos se
  guardan en el borrador y tú eliges si quieres pedir una corrección.

El tiempo junto a **Última señal** se cuenta desde el evento más reciente del agente.
Si pasa un minuto sin novedades, el aviso cambia a amarillo. Puede haber periodos
largos sin mensajes. El reloj por sí solo no permite saber si el modelo está avanzando.

**Ver chat** y **Actividad** alternan entre la conversación y el seguimiento.
Puedes cerrar la ventana durante el trabajo y recuperarla desde **Ver actividad** en
la cabecera o en el panel **IA**. Esto conserva el pedido en curso.
Para detenerlo, pulsa **Cancelar**. Si cancelas, el texto que escribiste queda disponible.

Al terminar, se muestra el borrador de Podcast o la conversación de Zonas o Shorts.
**Actividad** permite consultar
la última ronda hasta que cierres la ventana, cambies de chat o hagas otro envío.
Los resúmenes intermedios se mantienen en memoria y quedan fuera del historial
que se envía en peticiones posteriores. **Registro** conserva los cambios de fase.

### Carpeta, contexto y cuenta

La app envía al agente elegido el texto de la grabación con índices de palabras, tiempos,
identificadores de voz, marcas, comentarios, recortes y propuestas del modo actual.
El audio y el video quedan en el equipo. Un modelo puede equivocarse sobre un
empalme. Revisa sonido e imagen antes de dar el montaje por terminado.

Cada proyecto y modo tiene sus propios chats. **+ Nuevo** abre una conversación
vacía. El selector **Chat** recupera las anteriores. **Contexto** elige las últimas
4 o 12 rondas, todas o ninguna. Se incluyen las instrucciones y los resúmenes
guardados. La transcripción, las zonas y las decisiones visibles se vuelven a
enviar incluso sin historial. Cambiar de chat no restaura una versión del timeline.

Los chats del proyecto se guardan en `AI/chats/<huella>/<modo>/`. **Carpeta**
permite elegir otro directorio dentro de `AI/`. Los proyectos antiguos mantienen
su ruta propia. En Podcast, el turno se añade al chat cuando aplicas la versión.
Los ajustes generales y
la cuenta del CLI permanecen fuera del proyecto.
Si cambias la ubicación, tus chats anteriores permanecen en la carpeta original.
El historial contiene texto sensible. Evita carpetas públicas o compartidas.

La app usa turnos efímeros de `codex exec` con el sandbox de solo lectura o de
`claude -p` sin herramientas, con entrada por stdin y salida JSON. No reanuda otros
chats del CLI ni carga tus instrucciones, skills o conectores. Las reglas de edición
están integradas en Transcriptor. Cada envío consume uso de la cuenta del agente
elegido. Con una suscripción de Claude, cuenta en los límites de tu plan. Podcast hace una llamada para la propuesta y otra
para revisar el montaje textual si hay recortes válidos. Hablar sobre un
borrador hace entre una y tres, más otra para verificar los empalmes si esa versión ya
estaba revisada. Ninguna corrección encadena otra sin que la pidas. Revisar la
continuidad hace una llamada. Consultar versiones, aplicar o descartar son operaciones
locales. Shorts puede pedir una corrección automática y utilizar hasta
cuatro llamadas por envío. Si se supera el límite de contexto, acorta el historial y
trabaja por rangos en Podcast.

### Llevar el resultado a Premiere

Para trasladar una secuencia con sus fuentes independientes, usa el
[intercambio XML](#exportar-timeline). La vía JSON sigue disponible para los paneles CEP.

En **Podcast** o **Shorts**, revisa los elementos activos y pulsa **Premiere · JSON**.
Se exportan las propuestas activas y las aceptadas. Desactiva lo que no quieras
incluir. La app vuelve a calcular el archivo desde el timeline actual.

| Modo | Archivo | Contenido |
|---|---|---|
| Podcast | `*.cuts.json` · `podcast-cuts/1` | Recortes activos, tiempos, motivos y uniones. Los de menos de dos fotogramas quedan fuera, y la app dice cuántos |
| Shorts | `*.shorts.json` · `podcast-shorts/1` | Piezas y segmentos en orden, subtítulos por palabra con final visible hasta el siguiente bloque |

Abre el panel CEP correspondiente a Recortes de podcast o Shorts y carga ese
único archivo. Comprueba que la fuente de Premiere corresponde al medio analizado,
con sus tiempos originales. Una secuencia ya recortada, desplazada o reordenada
puede necesitar un mapa de tiempos. El panel se encarga de la operación en Premiere.
Transcriptor conserva el medio intacto y no ejecuta el plugin.

### Un archivo para otra IA

1. Con la voz ya procesada, abre **Archivo → Exportar timeline para IA…** o pulsa
   el mismo botón en **IA → Pasar archivos a otra IA**. Guarda `Timeline-IA.md` en la carpeta sugerida
   `Exports/IA/` del proyecto o elige otro destino. La exportación usa la **fuente
   completa**, incluso si estás viendo Montaje o tienes un rango seleccionado.
2. Revisa el [ejemplo con voces ficticias](ejemplo-timeline-ia.md). Las líneas
   `T0001`, `T0002`… identifican frases en orden de inicio, con su intervalo, voz y
   texto. El encabezado vincula las voces con sus pistas. Dos etiquetas «Hablante 1»
   en pistas distintas pueden corresponder a personas distintas. Comprueba las
   atribuciones antes de editar. El archivo conserva las que tiene la transcripción.
3. Comparte solo el Markdown con la IA que elijas. Contiene el diálogo, las etiquetas
   y las notas del autor. La app lo genera localmente sin adjuntar medios, enviar
   mensajes ni volver a ejecutar modelos. Puedes pedirle «Quita falsos inicios y
   repeticiones. Conserva las preguntas, los chistes y las respuestas. Devuélveme
   un archivo respuesta.json siguiendo la plantilla del documento».
4. Pulsa **Importar respuesta JSON…** y abre `respuesta.json`. Cada sugerencia
   identifica la primera y última frase a quitar, ambas incluidas, y explica el motivo.
   En el ejemplo, `first` y `last` iguales a `T0002` señalan solo «Yo empecé…».
   Transcriptor busca los tiempos originales. El recorte abarca todas las pistas.
5. En **Fuente**, revisa el carril **Timeline IA · Revisar**. Los recortes llegan
   desactivados. Selecciona uno y pulsa **P** para probarlo con **Saltar recortes
   al reproducir**, **E** para aceptarlo o **X** para desactivarlo. Puedes deshacer la
   importación completa con **⌘Z** justo después de importarla.

Las marcas de risa solo aparecen si se detectaron. La app rechaza toda la propuesta si
un corte atraviesa una zona **Incluir**, toca recortes existentes, parte una risa o
incluye frases marcadas **SOLAPE** o **REVISAR**. Revisa esos tramos a mano. Si cambias
la transcripción, las zonas o los recortes, vuelve a exportar antes de pedir otra ronda.
Para afinar por palabras o trabajar por rangos, usa **IA → Podcast**.

Los JSON de `editorial/tracks/` permiten reanudar etapas y revisar cada micrófono.
Conserva la carpeta del proyecto. Para leer la conversación sin pedir cortes puedes
abrir directamente `editorial/views/conversation.md`.

### Alternativa por archivos

Abre **IA → Pasar archivos a otra IA** para intercambiar archivos.
**Copiar zonas** prepara `views/zonas-pedido.md`,
`zonas-pedido.json` y `layers.json`. Se vigila `layers.proposed.json` para importar
la respuesta. Las secciones siguientes sobre agentes externos describen este flujo.

## El panel derecho

En **Automático**, pulsa **Inspector** o **⌘4** para ocultar el panel y ampliar
el monitor y el timeline. Vuelve a pulsarlo para recuperar la vista anterior.
En Mac también tienes **Vista → Mostrar u ocultar inspector**. Puedes cambiar
el atajo en Ajustes. Arrastra el divisor para ajustar el ancho o haz doble
clic para volver al inicial. El ancho y la visibilidad se guardan en el equipo.

Cada pestaña conserva sus valores, las secciones desplegadas y el desplazamiento.
La rueda y los gestos se aplican al área bajo el puntero. Seleccionar un elemento
en el timeline mantiene la pestaña actual.

| Pestaña | Para qué sirve | Dónde empezar |
|---|---|---|
| **Audio** | Preparar pistas y revisar análisis | Marca VOZ en el timeline. Revisa Whisper y las casillas de **Opciones de análisis**. Pulsa **Procesar pistas** al pie del panel. Si la transcripción quedó a medias, el botón dice **Reanudar**. Con todo hecho, **Volver a transcribir…**. |
| **Edición** | Revisar y corregir el contenido | Selecciona un recorte, una intervención o un clip para ver sus tiempos y editarlo. Aquí también puedes buscar en la transcripción, organizar carriles, ajustar silencios y huecos y, si hay un plan, revisar bloques. |
| **IA** | Trabajar con Codex, con Claude o por archivos | **Shorts** abre [su ventana](#shorts). **Abrir conversación** retoma el chat, y **Zonas** y **Podcast** lo abren en ese modo. **Enviar zonas** puede iniciar una solicitud de inmediato con la configuración guardada. |
| **Salida** | Crear una secuencia editable o renderizar | Arriba, comprueba si exportarás Fuente, Montaje o un short y elige XML o FCPXML. Abajo, elige el formato y la acción de render. |
| **Revisar** | Recorrer lo que conviene mirar | Pulsa una fila para ir a ese punto. Mira [La lista «Por revisar»](#la-lista-por-revisar). |

**Actividad.** La cabecera muestra la tarea actual y el porcentaje cuando está
disponible. **Cancelar** aparece durante los trabajos que lo admiten, también
en proyectos derivados y con el inspector oculto. Si la franja de la preparación
o la del agente ya cuenta el avance, solo sale en ella. Abre **Registro** para
consultar los detalles de un error o seguir el trabajo desde otra pestaña.

**Audio.** Despliega **Identificación de voces** para indicar los hablantes
por pista. En **Etapas del proceso** verás las fases completadas, reutilizadas
u omitidas. **Proyecto y ubicación** permite consultar la carpeta o abrir un
máster editorial. Si ya tienes una transcripción, las opciones iniciales se
pliegan. Un proyecto derivado hereda los análisis del original y oculta
**Procesar pistas** y **Exportar bloques**.

**IA.** En **Pasar archivos a otra IA** puedes guardar el timeline en Markdown,
importar una respuesta JSON, copiar zonas o usar **Preparar pedido** para elegir
revisión completa, temas, recortes, recortes profundos o montaje por temas.
El campo de minutos solo afecta al montaje por temas. La línea de estado indica la
pasada actual y avisa si un cambio de capas invalida un pedido. En ese caso,
vuelve a prepararlo antes de importar la respuesta.

**Salida.** La secuencia editable mantiene los vínculos a los originales.
Los renders de un proyecto se guardan en `Exports/Render`. Con medios antiguos
eliges la carpeta al exportar. **Exportar con recortes** aplica los recortes
activos de Fuente, aunque esté desmarcada la opción de saltarlos al reproducir.
Con un plan genera un archivo por bloque que conserve contenido. **Exportar
bloques** usa el plan sin aplicar recortes. **Exportar montaje** usa los clips
activos y la política de huecos, incluso antes de transcribir.

## 1. Importar y procesar las pistas de voz

**Preparar episodio** hace estos pasos por ti. Síguelos si quieres elegir el modelo o los análisis.

1. Crea o abre el proyecto y pulsa **Importar**. Aparece una forma de onda por pista de audio.
2. Marca **VOZ** en cada pista que quieras transcribir y ponle nombre. Si tienes archivos
   separados de cada micrófono, desmarca las pistas que repiten el sonido de las cámaras.
3. En **Audio → Opciones de análisis** elige el **modelo Whisper** (por defecto el de Ajustes,
   `large-v3-turbo`) y desmarca los pasos que no quieras en esta corrida: alineación MMS,
   separación de hablantes, intensidad y emoción, detección de risas. Un paso desmarcado se omite y el master lo tolera.
4. Pulsa **Procesar pistas**. La salida se organiza dentro de la sesión activa.
   Con medios antiguos sin proyecto, confirma la carpeta antes de procesar.

Cada etapa publica sus archivos al terminar y guarda un manifest: si se cancela o se corta
la corriente, **Reanudar** retoma desde lo ya hecho. Whisper y MMS son pasos separados, así
que un fallo de MMS no repite la transcripción.

| Cómo está la transcripción | Botón | Qué pregunta |
|---|---|---|
| Sin hacer | **Procesar pistas** | Nada |
| A medias, o con un micro nuevo sin palabras | **Reanudar** | **Seguir** donde se quedó o **Empezar de cero** |
| Completa | **Volver a transcribir…** | **Solo lo que cambió** o **Todo otra vez** |

Al acabar, la app dice «Transcripción lista». Para sincronizar y cortar, pulsa **Preparar episodio**.
Un micro en el que nadie habla no detiene el proceso: sigue en el episodio, sin palabras.

Cuando se completa la alineación, `words.aligned.json` y `utterances.json` quedan como
referencia. Si desactivaste MMS, contienen los tiempos de Whisper. Los dos archivos
temporales `*.whisper.json` sirven para retomar una alineación interrumpida. La app
los retira tras publicar o verificar el resultado de la pista.

### Revisar voces en el timeline

Al terminar el análisis o abrir un proyecto procesado, selecciona **Fuente**.
Verás un carril **Voz** por pista con intervenciones de micrófono o diarización.
Cada bloque representa palabras transcritas en el reloj de Fuente. El color identifica
la voz y la fila identifica el micrófono de origen. Las filas pueden coincidir en el tiempo.

- Un clic lleva el cabezal al inicio. Con clic derecho puedes **Escuchar en bucle**.
  La reproducción respeta los controles de silencio y solo. Activa **S** en el micro
  si quieres oír esa pista por separado. **Shift + clic derecho** en la regla quita el bucle.
- Haz doble clic para corregir la intervención. Selecciona parte del texto para limitar
  el cambio a esas palabras. Elige otra voz, escribe un nombre o marca **Sin identificar**.
  **Guardar** actualiza el texto de la transcripción. El micrófono original conserva su sitio.
- El borde amarillo señala una atribución dudosa o riesgo de filtración. Un borde
  verde indica una corrección. **Marcar falso positivo** tacha el bloque y omite esas
  palabras en la transcripción revisada. El audio se conserva en todas las pistas.
- Con clic derecho puedes **Restaurar detección** o **Nombrar esta voz en toda la pista…**.
  Esta última opción respeta los tramos ya corregidos. Usa **⌘Z** para deshacer.

Las correcciones quedan en `editorial/views/voice-review.json` desde la primera edición.
Se aplican a la transcripción en pantalla, a los nuevos envíos al agente, al archivo
`Timeline-IA.md` que exportes y a nuevos proyectos derivados. Exporta otra vez si cambias
una voz. El máster y `views/conversation.md` conservan la detección original.
Si vuelves a transcribir, las correcciones pasan a las mismas palabras de la transcripción nueva. Las
que ya no encajan no se aplican. La app te avisa y las deja en [Por revisar](#la-lista-por-revisar) como
«Corregir otra vez».
Para recuperar voz que se descartó antes de transcribir, consulta
[la opción Conservar](microfonos-y-vmix.md).

### Varias personas en una pista: diarización local

Whisper transcribe, MMS ajusta las palabras y la diarización asigna las voces.
En Mac, **Sherpa ONNX** funciona localmente sin cuenta. Activa **Separar hablantes** y
deja el recuento en **Auto** o selecciona el número de personas de cada pista.

Para usar **pyannote Community-1**, selecciónalo en **Ajustes → Diarización local** si
ves el selector de motor. Después sigue estos pasos.

1. Acepta las condiciones de [Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
   con tu cuenta de Hugging Face y crea un [token de lectura](https://huggingface.co/settings/tokens).
2. En **Ajustes → Diarización local**, pega el token y pulsa **Guardar token**.
3. Marca **Separar hablantes** en el pipeline. En **Hablantes por pista**,
   deja **Auto** para detectar el número o elige **2** si sabes que son dos personas.
4. Pulsa **Procesar pistas**. Si ya estaba transcrito, el botón es **Volver a transcribir…**: elige
   **Solo lo que cambió** y se reutilizan Whisper y MMS.

La primera vez se descargan los modelos al caché persistente; la inferencia del audio
es local. El token no se escribe en masters ni manifests del proyecto.
El master añade un catálogo `speakers`, identifica cada palabra e intervención con
`speaker_id` (por ejemplo `A-SPEAKER_00`) y divide una frase al cambiar el hablante.
`tracks.A.diarization` conserva los turnos, incluidos solapes. Community-1 añade turnos
exclusivos. Sherpa usa la coincidencia temporal con cada palabra. Las vistas de conversación y `map.json`
también identifican a los hablantes. Se mantienen al exportar proyectos derivados.

Las etiquetas son identidades acústicas dentro de cada pista, no nombres reales ni
identidades compartidas entre pistas. Una palabra sin evidencia cercana queda con
`speaker_id: null`. La diarización no separa las voces en archivos de audio, y Whisper
puede omitir palabras si dos personas hablan simultáneamente.

## 2. Bloques por tema con la AI

La app no ejecuta ninguna AI: prepara el paquete y espera su respuesta.

1. Fuera de la app, dale a tu AI la skill [`skills/transcriptor/SKILL.md`](../skills/transcriptor/SKILL.md)
   y la carpeta del proyecto. Por ejemplo: «Usa la skill transcriptor para proponer cortes
   del podcast en esta carpeta». La solicitud con el contrato y el `source_master_digest`
   está en `views/chunk-agent-request.md`.
2. La AI lee la conversación completa y escribe `views/cuts.proposed.json` con bloques por
   cambio de tema: objetivo hasta 45 minutos, máximo 50, número de bloques variable,
   cobertura continua de 0 al final. Puede añadir `topics` y `subtopics` por bloque; la
   segunda pasada de recortes los usa.
3. Con el proyecto abierto la app detecta ese archivo cada dos segundos (también con
   **Importar respuesta JSON…**). Valida identidad y cobertura, rechaza huecos, solapes y
   bloques de más de 3000 s, y ajusta cada límite hasta 15 s para no partir palabras ni
   risas de ninguna pista. El timeline pinta cada bloque de un color con su título.
4. **Revisar bloques**, que sale en **Edición** cuando hay un plan, permite editar títulos y límites y
   ver confianza y advertencias.
   Guardar vuelve a ajustar los bordes y regenera `chunks/<id>/` sin repetir análisis.
5. **Exportar bloques** crea un video por bloque (sin recortes; ver §5 para la
   exportación con recortes).

Existen dos modos internos de planificación (`--chunker codex` con Codex CLI y
`--chunker local` con un borrador léxico) para uso desde la línea de comandos; el modo
por defecto de la app es `external` (la AI que tú elijas).

## 3. Recortes: silencios propuestos, revisados en el timeline

Es la herramienta manual. **Preparar episodio** ya mide las pausas y propone qué hacer con cada una.

Sección **Edición → Recortes** y carril «recortes» del timeline (debajo del carril
de bloques). Está disponible con o sin bloques.

**Analizar silencios** busca huecos sin palabras ni risas en ninguna pista, con colchones
alrededor de cada palabra (0,10 s antes, 0,20 s después) y de cada risa (0,25 s):

- `mín` = duración mínima del hueco para considerarlo (1,0 s por defecto);
- `margen` = silencio que se conserva a cada lado del recorte (0,3 s por defecto), para
  que el habla no quede pegada;
- además mide la **actividad acústica** de cada hueco sobre `tracks/<id>/audio.flac`
  (RMS en ventanas de 50 ms contra el piso de la pista). Un hueco con más de 12 dB sobre
  el piso —golpes, ruido, una risa que el detector no vio— se propone **desactivado**
  (contorno punteado) para que decidas.

Los recortes activos salen del programa en cuanto termina el análisis, sin pasar por un borrador. **⌘Z**
los deshace. No tocan las zonas que protegiste ni las pausas que conservaste. Aparecen en el carril y
en el resumen del panel («9 de 12 en uso · 03:12.000 a quitar»). Volver a analizar con otros parámetros conserva lo que
editaste, lo que creaste y los que desactivaste.

### Trabajar en el carril

Usa **Selección** (`V` o `A`) o **Corte** (`C` o `B`) en la barra del transporte.
El cursor cambia al pasar por un carril. Aparece una flecha en vacío, una mano
sobre el cuerpo y una doble flecha
a menos de 8 px de un borde. La cruz indica la herramienta Corte.

| Acción | Cómo |
|---|---|
| Seleccionar | Click sobre el item (borde blanco y handles); `Shift` + click añade o quita del conjunto; un click sin arrastre sobre un conjunto deja solo ese item |
| Seleccionar varios | Arrastrar desde vacío: marquesina (si cubre varios carriles se elige el que tiene más items); `Ctrl` + `A` selecciona todo el carril |
| Mover | Arrastrar el cuerpo: se mueve todo el conjunto seleccionado el mismo tiempo, con previsualización, en un solo guardado |
| Estirar o encoger | Arrastrar un borde de cualquier item (seleccionado o no): el otro borde no se mueve y una etiqueta muestra el nuevo tiempo y el delta |
| Crear uno tuyo | Herramienta Corte: arrastrar una caja en el carril. En «recortes» queda creado (naranja) sin diálogo; en una capa de pedidos se abre el diálogo con el cursor ya en el pedido (`Esc` guarda y cierra) |
| Estirar o fundir con una caja | Herramienta Corte: una caja que pisa uno o varios items los estira a la unión o los funde en uno (los motivos se juntan con « · ») |
| Restar | Herramienta Corte + `Shift`: la caja borra lo que cubre entero, recorta el borde que toca o divide en dos lo que atraviesa |
| Mover con Corte | `Ctrl` + arrastrar desde un item; `Ctrl` + arrastrar en vacío mueve el cabezal |
| Desactivar / activar | `X` / `P` (sobre varios: todos a la vez) o menú contextual |
| Aceptar | `E` (borde verde y ✓; sobre varios: todos a la vez) |
| Mover el conjunto con el teclado | Con dos o más seleccionados, ⌘← / ⌘→ mueven un fotograma y ⇧⌘← / ⇧⌘→ mueven cinco |
| Editar comentario y rangos | Doble click o `Enter` |
| Borrar | `Supr`, `Retroceso` o `D` (sobre varios: todos, una sola entrada de deshacer) |
| Deseleccionar | `Esc` |
| Ver el motivo | Pasar el mouse por encima (tooltip y barra de detalle) |
| Menú contextual | Click derecho: editar, aceptar, activar, desactivar, dividir, recortar, borrar, ir al inicio, reproducir desde aquí, y todas las demás acciones por grupo |

Los recortes que se solapan dentro del mismo carril y con el mismo estado (activo o
desactivado) se funden en uno solo al guardar; los que solo se tocan por el borde siguen
separados. Un solape entre un activo y uno desactivado se deja como está, porque
fundirlos cambiaría lo que se exporta.

**Tres estados, dos que se cortan.** *Propuesto* (relleno rayado) y *aceptado* (relleno sólido, borde
verde y ✓) se cortan igual al exportar: aceptar es solo tu marca de «ya lo revisé», y sirve para que
la AI no vuelva a proponer sobre ese tramo. *Desactivado* (vacío y punteado) no se corta. Las
teclas son explícitas, no alternan: `E` acepta, `X` desactiva, `P` activa (deja el item en
propuesto; sobre un aceptado, le quita la marca). En el borrador de la IA, `E` lo
[da por visto](#ajustar-un-corte-o-una-pausa) sin cambiarlo.

Ayudas visuales: color por origen, borde blanco en la selección y contorno punteado
para items desactivados. Con muchos recortes se agrupan marcas indistinguibles por
píxel. **Saltar recortes al
reproducir** hace que la reproducción salte los tramos activos (re-arranca la sesión al
final de cada recorte; es una ayuda de revisión, no el render).

Todo se guarda solo en `views/trims.json` tras cada cambio. Los recortes se atan al medio
(fingerprint), así que sobreviven a un nuevo análisis de las pistas.

## 4. Segunda pasada: recortes de contenido con la AI

La heurística solo ve dónde hay y dónde no hay palabras. La pasada editorial es de la AI,
sobre el bloque ya acortado:

1. **Preparar pedido → Solo recortes** escribe `views/trim-agent-request.md`
   (contrato y lista de bloques) y, por bloque, `chunks/<id>/trim-review.md` (o
   `views/trim-review.md` si no hay bloques): la conversación con los recortes activos
   marcados como `⟂ RECORTE`, más el tema, resumen, temas y subtemas del bloque. Si editas
   recortes después, el panel **Edición** avisa de que el pedido es anterior; vuelve a prepararlo.
   (La opción *Revisión completa* hace esto mismo después de pedir
   los temas; ver «Carriles de recortes, temas y capas de la AI».)
2. Pídele a la AI la **Tarea 2** de la skill. Su criterio: quitar lo que no aporta a la
   conversación del bloque (tangentes que no llevan a nada, balbuceo, arranques en falso,
   charla técnica) y conservar diversión, continuidad y setups de un payoff posterior.
   **Nunca propone recortes por humor subido de tono, lisuras ni comentarios ofensivos**:
   eso lo quita el editor humano en post. Ante la duda, no recorta.
3. La AI escribe `views/trims.proposed.json`. La app lo importa sola (o con **Importar respuesta JSON…**), exige el `source_master_digest` vigente, valida IDs y bloques, ajusta cada
   borde hasta 1,5 s para no partir palabras ni risas y pinta los recortes en violeta con
   su motivo. Una nueva propuesta reemplaza los recortes de la AI que no hayas tocado;
   los que moviste o desactivaste se conservan.

### Recortes profundos (segunda pasada, más agresiva)

Si la primera pasada de la AI fue tímida (tres recortes en 40 minutos), **Preparar pedido → Recortes profundos** escribe el mismo paquete con `mode: deep` y `lane: ai-deep`
en `views/trim-agent-request.md`, y le pide a la AI la sección «Tarea 2 · modo profundo»
de la skill: leer las dos pistas como una sola conversación y proponer quitar tangentes
sin retorno, lecturas en voz alta que nadie comenta, explicaciones que se alargan, tramos
sin dirección y la parte meta o técnica, con recortes de 5 s a 3 min. La regla dura no
cambia: **jamás por lisuras, insultos, humor negro ni contenido «funable»**; eso lo
decide la persona en post. La respuesta (`trims.proposed.json` con `"mode": "deep"`) se
importa sola y aparece en un carril aparte, **Cortes profundos de la IA** (rosa), encima de
**Cortes de la IA**, con el motivo precedido por «[profundo]»: así aceptas o descartas
esa pasada en bloque (marquesina + `E` o `X`) sin mezclarla con la primera. Una pasada
profunda nueva reemplaza solo los cortes profundos que no tocaste; una pasada normal
posterior no toca los profundos. Lo que se exporta sigue siendo la unión de los activos
de todos los carriles.

## 5. Exportar con recortes

**Exportar con recortes** publica el resultado en `Exports/Render/podcast-<id>/`.
En proyectos antiguos puedes elegir la carpeta de salida. Si hay cortes propuestos sin aplicar,
[pregunta antes](#si-hay-cortes-sin-aplicar).

- `001.mp4`, `002.mp4`… un archivo por bloque (o uno solo si no hay bloques), con la
  unión de los recortes activos quitada, las voces en una sola pista o cada micro en la suya
  según el formato, video H.264 (CRF 20) y audio AAC 192 kb/s. Fuentes de solo audio salen como `.m4a`.
- `accepted-plan.json`, `accepted-trims.json` (recortes y segmentos conservados) y
  `exports.json` (archivos, duración conservada y quitada por bloque).

El corte es preciso al fotograma: cada bloque se recodifica una sola vez con los segmentos
conservados concatenados, sin deriva entre audio y video aunque haya cientos de recortes.
El original nunca se modifica; una exportación terminada no se sobrescribe (cada
combinación de plan y recortes va a una carpeta distinta) y se puede cancelar sin dejar
carpetas a medias. Si vuelves a exportar lo mismo, la app avisa de que ya estaba exportado y ofrece abrir ese archivo. La velocidad depende de la resolución, la duración y la CPU.

**Salida → Exportar bloques** (solo en el padre) hace lo mismo sin aplicar recortes.

En **Salida → Renderizar archivos** se elige el formato. Con dos o más micros viene elegido **H.264 (para
compartir)**, también al exportar un short abierto en el timeline. Si eliges otro, se recuerda entre sesiones y se
aplica a los tres renders. **Exportar bloques** es para seguir editando: mientras no elijas un formato, sale en
**H.264 (compatible)**, con un proyecto hijo por bloque.
La copia exacta solo está disponible para bloques sin ajustes de sincronía.

| Salida | Qué hace | Cuándo usarla |
|---|---|---|
| H.264 (compatible) | Recodifica (x264 CRF 20, AAC 192 kb/s), corte exacto | Seguir editando aquí. Conserva la pista de cada micro y crea un proyecto hijo. Por defecto con un solo micro |
| H.264 (para compartir) | Lo mismo, con todas las voces juntas en una sola pista | Por defecto con dos o más micros. Subir, compartir. No crea un proyecto hijo, salvo con un solo micro |
| HEVC (más pequeño) | Recodifica (x265 CRF 22), corte exacto | Mitad de tamaño; varias veces más lento en CPU |
| ProRes 422 HQ (edición) | Recodifica a 10 bits en `.mov`, audio PCM 24 bits | Seguir editando en Premiere/Resolve; archivos muy grandes |
| Copia exacta (sin recodificar) | Copia los streams tal cual, muy rápido | Footage raw/intra o cuando la calidad debe ser la del original |

Salvo en **H.264 (para compartir)**, cada micro sale en su propia pista. El reproductor del sistema, como casi todos,
solo hace sonar la primera, así que fuera de la app se oiría a una sola persona.

En **H.264 (para compartir)**, el sonido de una cámara solo entra si de él sale una voz transcrita, para que no se repita
con eco la de los micros o la de otra cámara. Si en una cámara habla alguien más, marca **VOZ** en su pista y vuelve a
procesar. Un audio suelto entra aunque no tenga **VOZ**, como una música. Si un archivo trae varias pistas con **VOZ**, las
demás, como la mezcla de todas o el micro interno de la cámara, quedan fuera. Solo entran las que traen otro sonido, como
una música, si la app lo vio al preparar el episodio. Sin transcribir suenan todas las pistas.

La copia exacta conserva el códec, el contenedor y la calidad byte a byte, pero solo puede
empezar en un fotograma clave: cada límite entre bloques se mueve al clave anterior y lo
comparten los dos bloques (ni hueco ni solape); el log dice cuánto se movió y los proyectos
hijos heredan el tiempo real. Con originales intra (ProRes, DNxHR, raw, MJPEG) todo fotograma
es clave y el corte es exacto; con OBS (clave cada 2 s por defecto) se mueve como mucho 2 s.
No puede aplicar recortes: unir segmentos exige recodificar. Sin video, todos los formatos
producen `.m4a` AAC salvo la copia, que conserva el original. La copia de un episodio con varios
archivos, o de un FLAC, sale en Matroska (`.mkv` o `.mka`).

## 6. Volver a un proyecto

Abre `Proyecto.transcriptor` con **⌘O**. Fuente y Montaje recuerdan por separado la
posición del cabezal, el zoom y el rango de repetición. También se recuperan los
ajustes de voz, la cámara, las selecciones y los controles de escucha de las pistas.

### Videos derivados y proyectos antiguos

Las exportaciones nuevas incluyen `projects/001/editorial/001.editorial.master.json`
(y uno por cada video). Importar ese hijo y abrir su master recupera solo su
transcripción y señales, en tiempos de su propio video. `derivation.segments`
permite volver a cada tramo del padre, incluso con recortes. Analizar silencios
extrae audio del hijo una vez para medir RMS; no ejecuta modelos de nuevo.

**El hijo hereda las capas.** Salvo en **H.264 (para compartir)**, «Exportar con recortes» copia al proyecto hijo la capa
«Temas y subtemas», tus capas de pedidos y las capas de la AI, con cada rango
intersectado con lo que se conservó y trasladado al reloj del video corto: un tema que
caía entero dentro de un recorte desaparece (y sus subtemas con él); uno que cruzaba un
recorte queda en dos tramos contiguos; los `item_id` se conservan y cada item guarda
`source_item_id` y cada tramo `source_range` para volver al padre. Estados y ediciones
se conservan; el orden de carriles también. Los recortes (`trims.json`) no viajan: ya
están aplicados. Las marcas del autor tampoco, por ahora.

Al terminar «Exportar con recortes» con un solo archivo, pulsa **Salida → Abrir archivo
exportado** para importar el video y cargar su proyecto
hijo (por huella del contenido; si el catálogo aún no lo conoce, por la ruta que escribió
la exportación). Es el paso natural antes de pedir a la AI temas, recortes profundos o el
montaje por temas sobre el video corto. En **H.264 (para compartir)** con varios micros no hay proyecto hijo:
el botón abre el video en el reproductor del sistema y tu proyecto sigue abierto.

En **Abrir medio antiguo**, la app busca el master por huella
en la carpeta del medio y el conjunto vecino, y carga el plan y los recortes sin repetir
análisis. Si hay metadata distinta para el mismo contenido, ofrece las versiones.
**Audio → Proyecto y ubicación → Abrir proyecto editorial** sigue disponible para metadata guardada fuera del conjunto.
Las rutas guardadas no se usan para exportar: se usa el video cargado.
El índice `.transcriptor/catalog.json` es una caché reconstruible con rutas relativas;
mover o copiar el conjunto conserva el descubrimiento. Copiar solo el video a otro
equipo requiere copiar también su proyecto: el video no contiene el transcript.

## 7. Montaje: clips reordenables y pistas de video

El conmutador **Fuente | Montaje** de la barra del transporte (`Ctrl` + `M`) cambia lo que
muestra el timeline. En **Fuente** ves el medio con sus capas y recortes, como siempre.
En **Montaje** ves la **secuencia**: una regla que mide el montaje desde 0, las pistas de
video apiladas (**V1** abajo, **V2** encima, y siempre una vacía arriba del todo), una
franja fina con los temas de cada clip y, debajo, las waveforms de las pistas de audio
compuestas en tiempo de secuencia. Cada clip reproduce un tramo de Fuente con
todos sus audios. La pista activa superior cubre las inferiores durante su intervalo.

Montaje sirve para reordenar tramos a mano y empieza vacío. Para ver el episodio cortado no hace
falta: vuelve a **Fuente** y pulsa **Con cortes**.

Para pasar del trabajo con la IA a la edición manual, desactiva los recortes
que quieras descartar y usa **Secuencia → Crear montaje con recortes activos**.
Las propuestas pendientes también cuentan si están activas. La acción coloca lo
conservado en V1 y mantiene los recortes de Fuente. Pide confirmación antes de
reemplazar clips y se puede deshacer. Los cambios posteriores en Fuente no
modifican automáticamente los clips. También puedes añadir rangos sueltos.

| Acción | Cómo |
|---|---|
| Añadir la selección | Selecciona un elemento de Fuente o define un rango de repetición y pulsa ⇧⌘A. Los tramos entran al final de la pista de destino |
| Añadir un tema | Con un tema o subtema seleccionado, `Ctrl` + `Shift` + `T` |
| Pedirle el montaje a la AI | **Preparar pedido → Montaje por temas** (§8) |

En modo Montaje valen las mismas herramientas y teclas que en los carriles:

| Acción | Cómo |
|---|---|
| Seleccionar | Clic en un clip, ⇧ + clic para sumar o quitar, ⇧ + arrastre desde vacío para dibujar un rectángulo |
| Mover | Arrastra el cuerpo para insertar un clip. Con ⌥ al comenzar, sobrescribe. Un grupo mantiene sus distancias y rechaza solapamientos en destino |
| Ajustar | `S` alterna el imán. Acerca el inicio o el final al cabezal o a otro borde |
| Cambiar la cámara | Clic derecho sobre los clips → **Cámara de la selección**. Puedes elegir un ángulo o seguir al monitor de Fuente |
| Configurar una pista | Clic derecho → **Usar como destino**, **Bloquear** u **Ocultar del programa** |
| Subir a otra pista | Arrastrar **hacia arriba** hasta la pista vacía: se crea una nueva encima. `Ctrl` + `Shift` + `↑` / `↓` cambian de pista sin mover el tiempo |
| Estirar o encoger | Arrastrar un borde (8 px): el inicio mueve juntos el tiempo de fuente y el de secuencia; el fin solo alarga o acorta; ninguno pisa al vecino. En un short, al alargar o acortar por cualquiera de los dos bordes, los tramos de después se apartan o se acercan. Lo que cortaste en el episodio no vuelve por alargarlo |
| Cortar | `C` y clic sobre el clip, o ⌘K en el cabezal |
| Recortar al cabezal | `[` / `]` ajustan el borde. `Q` / `W` recortan el inicio o final y cierran el hueco de esa pista |
| Empujar | ⌘← / ⌘→ mueven la selección un fotograma. Añade ⇧ para mover cinco. También funcionan ⌥← / ⌥→ y ⇧⌥← / ⇧⌥→ para uno y diez |
| Deslizar contenido | ⌥⌘← / ⌥⌘→ desplazan el contenido dentro del clip un fotograma. Añade ⇧ para cinco. Los bordes quedan fijos. Hacia la izquierda se ve material posterior del original. Si falta material o hay una pista bloqueada, se conserva toda la selección |
| Estados | `E` acepta, `X` desactiva (no se reproduce ni exporta, pero se conserva), `P` vuelve a propuesto. En un short, lo que desactivas se quita al cerrarlo, y **⌘Z** lo recupera |
| Borrar | `Supr` o retroceso deja hueco. ⌥ + Retroceso o ⇧ + `Supr` cierra el hueco. **Edición → Cerrar huecos de pista** compacta la pista de destino |
| Recorrer | `Tab` / `Shift` + `Tab` (siguiente/anterior por tiempo de secuencia); `↑` / `↓` van a los bordes de clip |
| Ver el clip en la fuente | Doble click o `Ctrl` + `Shift` + `R`: vuelve a modo Fuente con el cabezal en el inicio del tramo |
| Editar etiqueta y motivo | `Enter` o doble click en el menú contextual |
| Deshacer / rehacer | ⌘Z / ⇧⌘Z |

La reproducción puede tardar al cambiar de clip porque abre el siguiente tramo.
**Exportar montaje** genera un video con los segmentos en orden. Elige un formato
con recodificación. Puedes hacerlo antes de transcribir. Si procesaste las voces,
también obtendrás un proyecto hijo con palabras y capas remapeadas, salvo en **H.264 (para compartir)**.

En **Edición → Montaje**, **Conservar huecos** respeta la posición de los clips
al reproducir y exportar. Los intervalos vacíos antes del primer clip activo y
entre clips se ven en negro y se oyen en silencio. La salida termina en el último
clip visible. Desmarca la opción para saltar esos intervalos y unir los tramos en
el video, el XML y el proyecto hijo. Los clips siguen en su lugar en el editor.
Puedes deshacer el cambio. La opción está activada por defecto, también al abrir
montajes antiguos que se exportaban compactados.

## Añadir cámaras a un episodio ya recortado

Si transcribiste y recortaste el episodio solo con los micrófonos, puedes añadir el video
después sin repetir nada:

1. Pulsa **+ Cámaras** en la barra del timeline o **Secuencia → Añadir cámaras a este episodio**.
   El botón se llama **+ Video** hasta que el episodio tiene transcripción.
2. Elige todos los archivos a la vez, también los trozos en que la cámara partió la grabación.
3. La app los sincroniza por sonido con las voces transcritas y abre un resumen: cuándo empieza
   cada cámara, qué parte del episodio cubre y el error medido.
4. Pulsa **Elegir quién sale en cada una…** para conectar cada cámara con sus personas.
5. Pulsa **Listo**. Puedes exportar desde ese mismo resumen o más tarde, desde **Salida**.

Las palabras, los recortes, las zonas, las marcas y los borradores de Podcast no se mueven,
y el episodio conserva su duración. Si lo que añades es un micro que empezó antes, el episodio
empieza con él y todo lo demás se desplaza a la vez. Una cámara que empezó a grabar antes aparece con un
inicio negativo, y lo que grabó antes o después de los micrófonos no se exporta. El audio de
cámara solo sirve para sincronizar. **⌘Z** quita lo añadido y la sesión anterior queda intacta.
Mientras dura puedes ver y escuchar el episodio. Las notas, los cortes y Montaje esperan a que termine.

- **Cámara partida en varios archivos.** Si un archivo empieza donde acaba el anterior y tiene
  el mismo formato, se tratan como una sola cámara, con una pista en la app y en el XML. En
  **Pistas** puedes **Separar** los archivos o volver a **Unir** los que son consecutivos.
- **Archivos sin sonido en común.** No se añaden, para que no lleguen descolocados a Premiere.
  Si los necesitas, usa **Secuencia → Añadir pistas de video** y colócalos a mano.
- **Borrador sin aplicar.** Puedes aplicarlo antes o después de añadir las cámaras. Al exportar,
  la app [pregunta qué hacer con él](#si-hay-cortes-sin-aplicar).

## Cambiar de cámara según quién habla

Con dos cámaras o más y las voces procesadas, la app elige el plano de cada momento. **Preparar
episodio** ya conecta a cada persona con sus cámaras, o te lo pregunta. Para cambiarlo, abre
**Cámaras** en la barra superior o **Secuencia → Cámaras y voces**.

1. Une cada persona con las cámaras en las que sale. Arrastra de la persona a la cámara, o
   pulsa una y después la otra. Si varias personas comparten micrófono, el micrófono las
   conecta a todas a la vez.
2. Une varias personas a la misma cámara si es un plano compartido o general.
3. En **Cambios de plano**, elige **Tranquilo**, **Normal** o **Ágil**.
4. Reproduce con la barra espaciadora. El monitor cambia de plano y la ventana marca quién habla
   y qué cámara está en uso.

Pulsa un cable para quitar esa conexión. La primera vez, la app propone una cámara por persona
y conecta a todos con las que sobren. Nada se guarda hasta que la aceptas o la cambias. Si
después cambias el nombre de una voz o vuelves a procesar el episodio, cada persona conserva
sus cámaras.

**Cómo decide.** Busca el plano más cerrado en el que salgan todos los que hablan:

| Situación | Plano |
|---|---|
| Habla una persona | Su cámara |
| Varias hablan a la vez | La cámara conectada a todas ellas o, si no hay, la que reúna a más |
| Varias a la vez, solo con cámaras individuales | Se queda en una de ellas. Si se alarga, puede pasar a la última que empezó a hablar |
| Habla alguien sin cámara | Cuenta como una pausa |
| Se responden muy rápido | La cámara compartida, en vez de saltar de una a otra |
| Alguien dice solo «sí» o «ajá», o se pisan un instante | No cambia |
| Pausa larga | El plano más general, si lo hay |
| Un plano dura demasiado | Con **Variar los planos largos**, unos segundos de otra cámara en la que también salga quien habla |
| La cámara elegida no tiene imagen | La siguiente que sirva |

Los planos duran al menos unos 4 s en **Tranquilo**, 2,5 s en **Normal** y 1,6 s en **Ágil**. El
tiempo se mide sobre el episodio ya recortado. Si cambias un recorte o corriges una voz, los
planos se calculan de nuevo. En **Con cortes** se ven los mismos planos que salen en el XML. Todo ocurre en tu equipo, sin consultar a Codex ni a Claude.

**Corregir un plano.** El carril **PLANOS** muestra cada cambio en el timeline. Arrastra el borde
entre dos planos para mover el cambio, que queda fijo donde lo sueltes, o usa el clic derecho
para elegir otra cámara en ese plano o en el rango marcado. Tus correcciones se conservan aunque
cambies las conexiones o los cambios de plano. **Volver al automático** quita la del plano elegido y **⌘Z**
deshace cualquier cambio.

**Ver una sola cámara.** Pulsa su pista para dejarla fija en el monitor. Los planos y lo que se
exporta no cambian. Pulsa la cabecera de **PLANOS** para volver a seguirlos.

El tamaño y los fps de la exportación son los de la cámara que tenía el monitor antes de encender
los cambios automáticos. Para usar los de otra, apágalos, pulsa la pista de esa cámara y vuelve
a encenderlos.

**Exportar.** En el XML cada cámara conserva su pista entera, cortada en los cambios y activada
solo en sus planos. Los micrófonos no se cortan en los cambios de plano. Para corregir un plano
en Premiere, activa el clip de una cámara y desactiva el de la otra. Los videos renderizados
llevan los mismos cambios. En **Montaje**, los clips sin cámara propia siguen los planos, que se
calculan solo con lo que usan esos clips.

Para dirigir cámaras en directo usa [vMix](microfonos-y-vmix.md), que tiene su propio mapa.

## Exportar timeline

Abre **Salida** y elige **Premiere / Resolve · XML** o **Final Cut Pro · FCPXML** en **Secuencia editable**.
También puedes usar **Archivo → Exportar timeline** antes o después de transcribir. Desde **Fuente**
se aplican los recortes activos. En **Montaje** se toma el tramo superior visible
en cada intervalo. Con un short abierto sale solo ese short, con su título como nombre. Las cámaras y los canales físicos se exportan por separado,
con las rutas a los originales, sus entradas y salidas, los cambios de ángulo y
las marcas de autor que caen dentro del material conservado. Los ángulos alternativos
quedan desactivados. Mute y solo son ajustes de escucha. Las capas editoriales,
el historial y los diálogos con la IA se conservan en Transcriptor.

### Si hay cortes sin aplicar

Cuando exportas con un borrador pendiente, la app pregunta. Vale para el timeline y para **Exportar con
recortes**.

- **Aplicar y exportar** aplica el borrador y exporta lo que ves en **Con cortes**. **⌘Z** lo deshace.
- **Exportar solo lo aplicado** deja el borrador como está. En **Exportar con recortes** no aparece si
  todavía no has aplicado ninguno.

### Formatos

- **Premiere / Resolve (.xml)** genera Final Cut Pro 7 XML (`xmeml`). Para Premiere,
  importa el archivo desde el menú Archivo. En Resolve usa la opción para importar
  una línea de tiempo. La guía de Adobe explica la diferencia entre
  [XML clásico y FCPXML](https://helpx.adobe.com/premiere/desktop/organize-media/import-files/migrate-from-final-cut-pro-x.html).
  Si una cámara tiene otra resolución, sus clips llevan en **Movimiento → Escala** el ajuste al cuadro,
  igual que en el monitor. Si en Resolve salen pequeños, elige **Center crop with no resizing** en
  los ajustes del proyecto, dentro de **Image Scaling**, y vuelve a importar.
  Cada voz va en su pista. Un micro estéreo o una pista de OBS llega a Premiere con sus dos canales, y una
  grabadora con más de dos canales en la misma pista, con uno por carril. Si no hay micros sueltos, suena
  el audio de todas las cámaras: silencia en tu editor las que sobren.
- **Final Cut (.fcpxml)** genera FCPXML 1.9 con tiempos racionales. Es una vía
  experimental para Final Cut. Consulta la [referencia de Apple](https://developer.apple.com/documentation/professional-video-applications/creating-fcpxml-documents).
- **CMX3600** se entrega junto al video de montaje. Es una lista básica de cortes
  con una sola referencia y código no drop. Para varias fuentes usa XML.

Al importar, verifica los enlaces, el orden de los canales, los ángulos habilitados
y una unión al principio, en medio y al final. Cada clip empieza en sincronía con las voces.
El XML solo cambia la velocidad de un clip si dentro de él la deriva de reloj llega a un
fotograma. En ese caso compruébala, porque cada editor puede interpretar el ajuste
de manera distinta. Los cortes de intercambio se cuantizan a fotogramas. Las tasas
23,976, 29,97 y 59,94 se expresan como 24000/1001, 30000/1001 y 60000/1001.
En el render revisa `exports.json` si falta un formato de intercambio.

## 8. Montaje por temas con la AI (Tarea 5)

Sobre el video recortado con su capa de temas, **Preparar pedido → Montaje por
temas** le pide a la AI que edite de verdad: elegir los mejores tramos, agruparlos por
tema aunque en la grabación estén separados, ordenarlos (cold open incluido) y unirlos
con una nota por junta, hasta la **duración objetivo** de **IA → Pasar archivos a otra IA → Montaje por temas (min)**
(el valor inicial es 15, con una tolerancia del 15 %). La AI **no censura**: conserva las
uniones graciosas, lo funable, lo desubicado y el humor negro; el criterio para dejar
fuera un tramo es aporte, no contenido. La censura la haces tú después en Resolve.

1. La app escribe `views/montaje-request.json` (identificadores, objetivo, tolerancia,
   pasada, límites de clip), `montaje-agent-request.md`, `montaje-transcript.md` (el
   transcript con IDs y timecodes **y los temas y subtemas intercalados como
   encabezados ▶/◀**), `montaje-signals.md` (risa, arousal y énfasis por intervención
   más la lista de picos) y, si ya hay montaje, `montaje-current.md`: la secuencia
   actual con lo que aceptaste o editaste y una **tarjeta por junta** (últimas y
   primeras palabras, salto temporal, temas de cada lado, riesgo mecánico).
2. La AI responde `views/montaje.proposed.json` (clips en orden de secuencia con tema,
   motivo, confianza y nota de junta; `keep` para conservar un clip existente; `repeat`
   solo para un callback deliberado). La app la importa sola: valida identidad y
   digests, ajusta bordes hasta 1,5 s, avisa si la duración se sale de la tolerancia o
   un clip es muy corto o largo (se importa igual: tú decides), **reemplaza solo los
   clips de la AI que no aceptaste ni editaste**, conserva los tuyos y los aceptados
   donde están, coloca los nuevos en V1 en el orden propuesto y guarda
   `montaje-pass<n>.json`. La línea de estado dice «Montaje importado (pasada n)».
3. Revisa en modo Montaje: reproduce, acepta (`E`), mueve, sube a V2, borra. Pulsa otra
   vez **Montaje por temas** para la pasada siguiente con tus correcciones protegidas,
   y al final **Exportar montaje**: ese video es el que va a Resolve. Para que lleve cada
   micro en su pista y un proyecto hijo, elige antes **H.264 (compatible)** o **ProRes 422 HQ (edición)**.

## Archivos del proyecto

**Preparar pedido → Solo temas** prepara la Tarea 3 de la skill. Con un bloque
seleccionado analiza ese bloque; sin selección analiza todo el medio. Entrega a tu
AI `views/topics-agent-request.md`: su primera respuesta produce `topics-pass1.json`
y una solicitud actualizada; su segunda respuesta unifica recurrencias en una capa
de temas/subtemas con varios rangos por tema. Ambos JSON se importan automáticamente.
Doble click en el item permite corregir rangos y `parent_id`. Para repetir el bucle
con tus correcciones, pulsa otra vez Solo temas. Las respuestas antiguas se rechazan.

En un proyecto nuevo, `Proyecto.transcriptor` conserva la secuencia activa, las
referencias y el estado de edición. `Cache/waveforms/` contiene ondas regenerables.
Los destinos predeterminados son `Exports/XML/`, `Exports/Premiere/`, `Exports/Render/` y
`Exports/Shorts/`. Lo que la app necesita para retomar el trabajo está en `AI/`:

```text
<proyecto>/AI/
  flujo.json                       # hasta dónde llegó «Preparar episodio»
  chats/                           # conversaciones con cada agente
  drafts/<huella>/podcast/         # versiones del borrador
  drafts/<huella>/revisado.json    # lo que ya marcaste como visto
  shorts/<huella>.json             # búsqueda de shorts a medias
  shorts/exportaciones.json        # qué se exportó y dónde
  agente/                          # el encargo al agente
    informe.md                     # lo que hizo y por qué
    diario.jsonl                   # la bitácora
    antes.json                     # cómo estaba todo, para poder deshacerlo
    anteriores/                    # los encargos que ya sustituiste
```

Las preferencias generales y los modelos siguen siendo comunes a la instalación.

El procesamiento de voz genera la siguiente estructura en la sesión. Al ajustar
relojes se conserva el master con tiempos trasladados. Los archivos intermedios de
inferencia no se duplican y pueden faltar en esa nueva sesión.

```text
<proyecto>/Sequences/<id>/editorial/
  Secuencia.editorial.master.json   # metadata combinada, tiempos de Fuente
  run.json                         # resultado de la última corrida
  views/angles.json                # voces de cada cámara, ritmo y planos corregidos
  voice-focus.json                 # resumen del análisis de micrófonos
  voice-audit.json                 # palabras descartadas al verificar
  tracks/A/                        # una carpeta por pista de voz
    audio.flac                     # mono 16 kHz, normalizada a T0
    words.aligned.json             # tiempos finales de MMS o Whisper
    utterances.json
    words.focus.json               # palabras verificadas por micrófono
    utterances.focus.json          # tramos por micrófono
    focus.npz                      # decisiones del detector por ventana
    focus.flac                     # copia filtrada para transcribir
    diarization.json               # turnos si se usó diarización
    words.diarized.json
    utterances.diarized.json
    words.json                     # enriquecido con intensidad y arousal
    laughter.json
    arousal.json
    intensity.json
    emotions.json
  views/
    conversation.md                # todas las pistas intercaladas
    voice-review.json              # correcciones manuales de voz
    conversation-signals.md        # lo mismo con niveles de risa/arousal/énfasis
    map.json                       # índices de IDs a tiempos
    chunk-agent-request.md         # contrato de la Tarea 1 (bloques)
    cuts.proposed.json             # salida de la AI (bloques)
    chunks.json / chunks.md        # plan de bloques validado
    trims.json                     # recortes revisables (silencio / AI / tuyos)
    pauses.json                    # pausas medidas
    draft-edits.json               # tus ajustes sobre el borrador
    shorts.json                    # shorts encontrados y tus decisiones
    trim-agent-request.md          # contrato de la Tarea 2 (recortes de contenido)
    trims.proposed.json            # salida de la AI (recortes)
    trim-review.md                 # revisión cuando no hay bloques
  chunks/chunk-001/                # por bloque, tras importar el plan
    transcript.md
    signals-summary.json
    laughter.json / arousal.json / intensity.json
    analysis-request.md
    moments.md                     # lo escribe la AI o el editor; nunca se pisa
    trim-review.md                 # conversación del bloque con los recortes marcados
  .work/                           # manifests de reanudación y selección de plan
```

## Contratos JSON para la AI

`cuts.proposed.json` (bloques):

```json
{
  "schema": "editorial-chunks/1",
  "planner": "<nombre de la AI>",
  "source_master_digest": "<de chunk-agent-request.md>",
  "chunks": [
    {"chunk_id": "chunk-001", "t_ini": 0.0, "t_fin": 2612.4, "title": "…", "summary": "…",
     "start_reason": "…", "end_reason": "…", "first_utterance_id": "A-u-000001",
     "last_utterance_id": "B-u-000412", "confidence": 0.8, "warnings": [],
     "topics": ["…"], "subtopics": ["…"]}
  ]
}
```

`trims.proposed.json` (recortes de contenido):

```json
{
  "schema": "editorial-trims-proposal/1",
  "planner": "<nombre de la AI>",
  "source_master_digest": "<de trim-agent-request.md>",
  "cuts": [
    {"chunk_id": "chunk-001", "t_ini": 1834.2, "t_fin": 1871.9,
     "first_utterance_id": "A-u-000412", "last_utterance_id": "B-u-000380",
     "reason": "tangente que no vuelve al tema", "confidence": 0.7}
  ]
}
```

`trims.json` (lo mantiene la app; no se edita a mano) usa `schema: "editorial-trims/1"`.
Cada recorte lleva `cut_id`, `t_ini`, `t_fin`, `origin` (`silence`, `ai`, `user`),
`lane` (carril), `enabled`, `accepted`, `edited`, `reason`, `confidence`, `chunk_id`,
`evidence` y `warnings`; el documento declara sus carriles en `lanes`. Los archivos
anteriores cargan igual: un corte sin `lane` va al carril de su origen.

## Carriles de recortes, temas y capas de la AI

Los recortes se ven en **carriles** del timeline que son vistas del mismo `trims.json`:
**Recortes** (silencios de la heurística y cortes tuyos) y, encima, **Cortes de la IA**
(violeta). Puedes añadir más carriles de recortes tuyos; lo que se exporta sigue
siendo la unión de todos los activos, estén en el carril que estén. Los temas de la AI
se muestran como **Temas** y **Subtemas** (carriles por nivel de la misma capa).

- **Añadir capa** (⇧⌘N) ofrece dos tipos. *Recortes*
  (dibujar una caja crea un corte que cuenta para la exportación, sin diálogo) o
  *Pedidos para la IA* (cada caja abre el pedido con el cursor ya en el texto). La capa
  nueva se coloca encima del carril seleccionado (sin selección, arriba de los recortes).
- **Organizar carriles** también renombra, recolorea, sube o baja (▲ ▼) y borra
  carriles. La ventana se cierra con Esc o ⌘W. Al borrar un carril de recortes tuyo la app pregunta si mover sus cortes a
  «Recortes» o borrarlos. Una capa de la AI borrada no vuelve a aparecer aunque la AI la
  proponga otra vez. El orden vive en `views/lanes.json` y se reconstruye solo.
- **Revisión completa** (la opción por defecto, *Revisión completa*) escribe en un
  solo pedido la solicitud de temas (dos pasadas), el paquete de revisión de recortes y
  `views/editorial-agent-request.md` (Tarea 4 de la skill): la AI hace primero los temas
  y después los recortes de contenido usando ese mapa, sin volver a proponer sobre lo que
  ya aceptaste con `E`. Puede responder con varias capas a la vez (`layers: [...]`,
  `kind: "ai"`) y la app las importa solas al aparecer, respetando lo que editaste o
  borraste. Todas las variantes escriben antes `views/layers.json` (la foto de capas que
  lee la AI); esa foto también se reescribe sola tras cada cambio en el timeline.
- La barra de detalle y el tooltip muestran el origen (silencio, AI, tuyo) junto al
  estado; un recorte aceptado lleva borde verde.

Se rechazan planes de otra metadata, tiempos no finitos, huecos o solapes entre bloques,
bloques de más de 3000 s, IDs de intervención inexistentes y recortes fuera de rango. La AI
debe escribir cada JSON completo de forma atómica (temporal + renombrado).

## Línea de comandos

El pipeline funciona sin interfaz, con los mismos manifests y la misma reanudación. Escribe las órdenes en
Terminal, desde la carpeta de la app:

```bash
.venv/bin/python editorial_pipeline.py run video.mkv --project-dir proyecto --track "0=Voces" --track "1=Amigo"
```

```bash
.venv/bin/python editorial_pipeline.py apply-chunks proyecto/editorial/video.editorial.master.json proyecto/editorial/views/cuts.proposed.json
```

Opciones de `run`: `--model` (Whisper), `--language`, `--device auto|cpu|cuda`,
`--no-align`, `--no-laughter`, `--no-prosody`, `--chunker external|codex|local`,
`--chunks N`, `--codex-model`, `--codex-timeout`, `--no-chunk-fallback`, `--rebuild`.

## Atajos del timeline

### Gestos en Mac

Pulsa **Gestos ?** junto a la barra inferior o abre **Vista → Gestos y atajos del timeline**.
Ahí están también las teclas para revisar cortes.
Los gestos actúan en el panel bajo el puntero. Prueba primero a ampliar un tramo,
porque al ver toda la grabación no queda tiempo fuera de la pantalla para recorrer.

| En Fuente y Montaje | Resultado |
|---|---|
| Dos dedos a la izquierda o derecha | Recorrer el tiempo con el zoom actual |
| Dos dedos arriba o abajo | Recorrer pistas. Si caben todas, recorrer el tiempo |
| Pellizco o ⌥ con la rueda o el trackpad | Ajustar el zoom bajo el puntero. Control físico también permite el zoom |
| ⌥⌘ con la rueda o el trackpad | Ajustar el zoom con más precisión |
| ⌘ o ⇧ con la rueda o el trackpad | Desplazar la vista en el tiempo |
| ⇧⌥ con la rueda o el trackpad | Avanzar o retroceder el cabezal, incluso al ver toda la secuencia |
| `H` y arrastrar, o arrastrar con el botón central | Mover la vista en ambos ejes. `V` vuelve a Selección |
| Barra inferior | Arrastrar el centro para recorrer, los extremos para cambiar el zoom o hacer doble clic para alternar entre vista completa y zoom anterior |
| `Page Up` / `Page Down` | Pantalla anterior o siguiente. En MacBook, fn↑ / fn↓ |
| ⌥ con `=` o `-` | Aumentar o reducir la altura del audio |
| ⌘ con `=` o `-` | Aumentar o reducir la altura del video |
| ⌥⌘ con `=` o `-` | Ampliar o reducir el tiempo visible desde el teclado |

La rueda del ratón recorre las pistas por defecto cuando hay desplazamiento vertical.
En **Vista → Rueda del ratón en horizontal** puedes invertir la prioridad y usar ⇧ para
recorrer las pistas. El trackpad conserva sus dos ejes. Si al reproducir apartas
la vista del cabezal, ⇧C vuelve a centrarlo. Los originales permanecen intactos.

Las [teclas de Premiere](https://helpx.adobe.com/premiere/desktop/get-started/keyboard-shortcuts/default-keyboard-shortcuts.html)
y su [navegación de secuencias](https://helpx.adobe.com/premiere/desktop/edit-projects/change-clip-sequence/navigate-sequences-in-the-timeline.html)
sirven de referencia. El zoom fino y el avance con ⇧⌥ son combinaciones de Transcriptor.

**Organizar carriles** crea, renombra, cambia el color o elimina capas propias.
Puedes dejar marcas y pedidos antes de transcribir. Las capas se guardan en
`Sequences/<id>/editorial/layers/` y se conservan al generar la metadata allí.
Para analizar temas hace falta el transcript del proyecto.
En cada carril arrastra en vacío para crear un rango, arrastra cuerpo/bordes para
moverlo/estirarlo y usa doble click para editar etiqueta, comentario, estado y lista
de tramos. Un item con varios rangos se selecciona como unidad; cada tramo se puede
ajustar por separado. `X` cambia estado, `Supr` borra, `Esc` deselecciona.
El menú derecho y el tooltip son comunes. Los bloques mantienen cobertura continua
y ajustan sus vecinos al cambiar un borde; dividir el plan usa **Revisar bloques**.
Las marcas envuelven el Registro compartido y los recortes mantienen `trims.json`:
no hay dos copias editables. `views/layers.json` (la foto que lee la AI) se escribe
sola tras cada cambio y en cada «Revisión completa».

Todo lo que hace una tecla también se hace con el mouse. La barra sobre el timeline tiene,
a la izquierda, las herramientas (Selección / Corte / Mano, deshacer, rehacer, dividir, recortar
inicio y fin, aceptar, activar/desactivar, borrar, añadir capa); en el centro, el
transporte (inicio, −0,5 s, −1 fotograma, play, +1 fotograma, +0,5 s, fin y la velocidad:
click sube, click derecho baja); a la derecha, **Original | Con cortes**, **Fuente | Montaje**, el
reloj y el botón ⋮ con todas las acciones. En una ventana estrecha los botones de medio segundo se
esconden y siguen en ⋮. Al dejar el mouse sobre un botón aparece su descripción con el atajo actual.
Click derecho en el timeline o en el preview abre el mismo menú: sobre un item lo
selecciona y muestra primero sus acciones (editar, aceptar, activar, dividir, recortar,
borrar, ir al inicio, reproducir desde aquí); sobre un carril vacío, «Añadir capa
encima…». Cada entrada muestra su atajo.

Las teclas funcionan con el foco en el timeline o en el preview (un click en cualquier
parte no interactiva del editor lo da); dentro de un campo de texto se escribe normal. En
Mac, los atajos del menú Archivo y ⌘F valen también mientras escribes. Al nombrar una
pista, Intro y Esc devuelven las teclas al timeline.
Todos los atajos se cambian en **Ajustes → Atajos**, que en Mac se abre con ⌘, (Grabar captura la siguiente tecla,
× deja la acción sin atajo, Restaurar vuelve a los predeterminados; un conflicto se
muestra en rojo con el nombre de la otra acción) y aplican al instante. Se guardan por
máquina en `keymap.json`. En un teclado en español, `[`, `]` y `\` se escriben con ⌥ en
Mac y con AltGr en Windows, y se reconocen igual.

En Mac usa ⌘ para los atajos de teclado indicados con Ctrl y ⌥ para Alt.
Los gestos de ratón que especifican Control usan esa tecla física. Estos valores
siguen parte de las [convenciones de Premiere](https://helpx.adobe.com/premiere/desktop/get-started/keyboard-shortcuts/default-keyboard-shortcuts.html).
Durante el avance, J reduce la velocidad hasta pausar. Desde pausa, J recorre
la imagen hacia atrás sin sonido. Vuelve a pulsarla para acelerar el retroceso.
La vista previa usa hasta 12 imágenes por segundo y 640 píxeles en el lado mayor.
Pulsa K para consultar el fotograma preciso o L para avanzar de nuevo.

| Tecla / gesto | Acción |
|---|---|
| Clic o arrastre en la regla | Mover el cabezal |
| `←` / `→`, con `Shift` | Mover el cabezal un fotograma / cinco fotogramas, incluso con varios elementos seleccionados |
| ⇧J / ⇧K | Retroceder / avanzar cinco segundos |
| `Inicio` / `Fin` | Ir al principio / al final |
| Espacio | Reproducir o pausar la mezcla (con mute `M` y solo `S` por pista) |
| `K` | Pausa |
| `L` / `J` | Más rápido ×1→×2→×3→×4→×8 (pausado: reproduce a ×1) / más lento (a ×1 pausa, desde pausa retrocede) |
| `1` `2` `3` `4` | Velocidad exacta (arranca si estaba pausado) |
| `Shift` + `L` | Skim a ×8: solo fotogramas clave, audio mudo |
| `Shift` + Espacio | Reproducir desde el inicio del item seleccionado (o del IN) |
| `,` / `.`, con `Shift` | ±1 fotograma / ±10 fotogramas (según la tasa del medio) |
| `↑` / `↓` | Borde anterior / siguiente de cualquier carril (bloques, recortes, capas, marcas) |
| `Ctrl` + `↑` / `↓` | Silencio anterior / siguiente (solo recortes de la heurística) |
| `Ctrl` + `G` | Ir a tiempo: `1:23:45.6`, `5025`, `+30`, `-10` |
| `Shift` + `I` / `O` | Inicio / fin del item seleccionado (o del IN/OUT) |
| `+` / `−`, `Ctrl` + rueda | Zoom (la rueda centra en el cursor) |
| `Z` | Zoom al item seleccionado (10 % de margen) |
| `Shift` + `C` | Centrar el cabezal |
| `F` | Seguir al cabezal durante la reproducción (sí/no) |
| ⌘4 | Mostrar u ocultar el inspector |
| ⌘W | Cerrar la ventana que está delante de la principal |
| ⇧⌘M | Cambiar entre Original y Con cortes |
| `Shift` + `T` | Saltar recortes al reproducir en Fuente |
| Botón derecho en la regla (arriba) | Rango a repetir: arrastrar lo define; click = entrada; `Ctrl` + click = salida (sobrescriben la que había); `Shift` + click o `Shift` + arrastre lo quita. Los dos puntos se arrastran con el mouse; al llegar a la salida la reproducción vuelve a la entrada (reinicia la sesión, ≈1 s en un VOD HEVC). También en el menú ⋮: «Repetir: entrada / salida / quitar», sin tecla asignada por defecto |
| Rueda, arrastre con botón central | Desplazarse |
| `Shift` + `Z` | Ver todo |
| `\` | Alternar vista completa y zoom anterior |
| `M`, `I`/`O`, `X`, `Supr` en el carril **Zonas IA** | Marcas sueltas y zonas (ver «Marcas del autor» en la guía del modo Manual) |
| Carril «recortes» | Ver la tabla de §3 |

Edición sobre el item seleccionado (todo se guarda al momento y se puede deshacer):

| Tecla | Acción |
|---|---|
| ⌘K | Dividir en el cabezal. Funciona en recortes, bloques, marcas de región, capas y clips de Montaje |
| `[` / `]` | Recortar el inicio / el fin del tramo al cabezal |
| ⌘← / ⌘→, con ⇧ | Mover la selección uno / cinco fotogramas |
| ⌥← / ⌥→, con ⇧ | Mover la selección uno / diez fotogramas |
| `Tab` / `Shift` + `Tab` | Item siguiente / anterior del carril (el cabezal va a su inicio) |
| `E` | Aceptar: marca de «ya lo revisé» (borde verde y ✓). Se corta igual que un propuesto; la AI no vuelve a proponer sobre él. En el borrador de la IA, dar por visto: el corte no cambia |
| `Shift` + `E` | Aceptar y pasar al siguiente: revisar una lista de silencios sin soltar el teclado. En el borrador, dar por visto y pasar a lo siguiente sin ver |
| `X` | Desactivar: no se corta (vacío y punteado). Pulsarlo otra vez no lo reactiva |
| `P` | Activar: vuelve a propuesto (relleno rayado; se corta). Sobre un aceptado le quita la marca |
| `Supr` / `D`, `Enter`/`F2`, `Esc` | Borrar, editar, deseleccionar |
| `Ctrl` + `Z` / `Ctrl` + `R` (o `Ctrl` + `Shift` + `Z`, `Ctrl` + `Y`) | Deshacer / rehacer cualquier cambio del timeline: items, pedidos, marcas, capas, análisis de silencios, ajustes del borrador, shorts e importaciones de la AI. Si un archivo cambió por fuera (la AI escribió mientras tanto) esa entrada se descarta con aviso en vez de pisar. Si no se puede guardar, todo sigue como estaba y la puedes repetir. Dentro de un campo de texto, `Ctrl+Z` deshace solo el texto |

**Velocidad.** Hasta ×4 se oye lo que dicen, solo más rápido y con el tono conservado
(el mismo estiramiento que hace DaVinci), para juzgar un recorte sin bajar la
velocidad; a ×8 el audio va mudo. El reloj muestra «0:12.3 ×2». Cambiar de velocidad
durante la reproducción reinicia la sesión desde el cabezal (≈1 s en un VOD HEVC).
`preview_audio_max_rate` en `config.json` (4.0) baja el tope si en otra máquina el
estiramiento no llega a tiempo real.

## Límites y notas

- El video sigue el reloj de salida del audio. Ya no hace falta calibrar
  `av_offset_s`. El primer frame y la preparación del dispositivo pueden tardar;
  la barra informa ambas latencias. Si el video o su reloj fallan, se detiene.
- Volver a posiciones visitadas y recuperar waveforms usa cachés por contenido.
  Los saltos nuevos todavía requieren decodificar. Ver las
  [mediciones del VOD real](mediciones-reproductor.md).

- Las emociones son estimaciones acústicas de activación, dominancia y valencia; no son
  diagnósticos ni identifican hablantes.
- El análisis de cara, gameplay y visión no participa en este modo (es del modo Manual).
- El detector de risa puede dar falsos positivos con contenido real; la heurística de
  silencios los trata como voz (no los recorta), así que el resultado es conservador.
- Los parámetros de silencio (`mín`, `margen`) y el umbral de actividad de 12 dB están
  pensados para ajustarse con material real; revisa el carril antes de cortar.

## GPU

**En un Mac con Apple Silicon,** Whisper usa la GPU, igual que la alineación, la emoción y la risa. El modelo es
el mismo que en la CPU. Si un paso falla en la GPU, se repite entero en la CPU y el **Registro** lo dice. Para
hacerlo todo en la CPU, desmarca **Ajustes → GPU → Usar la GPU del Mac**. Separar hablantes usa siempre la CPU.

**En Windows,** con «Preferir GPU» activado, Whisper usa CUDA y la alineación MMS, diarización,
arousal y risa ejecutan su inferencia en procesos separados. Esto evita mezclar
las DLLs cuDNN de Whisper con las de Torch y libera la memoria de cada modelo
al terminar su etapa. Los lotes de Torch en GPU son conservadores para equipos
con poca VRAM. Si una etapa falla por memoria o runtime CUDA, se reintenta completa
en CPU y el registro lo indica. Cancelar también detiene el proceso de inferencia.
