"""Medios inventados de un episodio entero, con la verdad de todo lo que contienen.

Dos personas ficticias, dos micros, dos cámaras y un clip de otro día. Todo se genera aquí con las voces
de macOS, numpy y FFmpeg. `verdad.json` dice dónde está cada cosa, para que un ensayo compare lo que
decide la app con lo que se puso a propósito.

    python tools/episode_media.py CARPETA [--quick]

Los tiempos están en segundos del primer micro: `tiempo = offset + tiempo_del_archivo * escala`."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
from typing import NamedTuple

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from editorial_io import atomic_write_json, read_json

SCHEMA = "episodio-inventado/1"
VERSION = 1  # Al cambiar el guion o el sonido, los medios guardados se repiten.
TRUTH = "verdad.json"
RATE = 48000
TICK = RATE // 1000  # Todo empieza y acaba en un milisegundo entero, así que la verdad no se redondea.
MARGIN = 6.0  # s. La escena existe antes y después de los micros, para las cámaras.

# Por orden de preferencia. Entre paréntesis macOS añade el idioma, que cambia con el del sistema.
VOICES = {"A": ("Mónica", "Paulina", "Marisol", "Soledad", "Angélica", "Sandy", "Shelley", "Flo"),
          "B": ("Reed", "Rocko", "Eddy", "Jorge", "Juan", "Diego", "Carlos", "Grandpa")}
SPEED = {"A": 172, "B": 178}  # Palabras por minuto.
# Cruzadas a propósito: quien suponga que la primera cámara es la primera voz se equivoca.
SHOWS = {1: "B", 2: "A"}
DRIFT = 1.00012  # La segunda cámara cuenta despacio. En cinco minutos son 36 ms.
FILES = ["Micro A.wav", "Micro B.wav", "Camara 1.mov", *(f"Camara 2 parte {n}.mov" for n in (1, 2, 3)), "Otro dia.mov"]

# ---- guion ----
LAUGH = "(risa)"
WHY = {
    "principio": "Aire antes de la primera palabra.",
    "aire_muerto": "Se queda en blanco a mitad de la idea. La frase sigue abierta y nadie reacciona.",
    "tras_pregunta": "Piensa la respuesta a una pregunta de verdad.",
    "respuesta_con_peso": "Da peso a la respuesta corta que viene después.",
    "con_golpe": "Silencio entre dos frases, con un golpe en la mesa en medio.",
    "antes_de_risa": "Prepara la risa que viene después.",
    "tras_risa": "Deja respirar la risa.",
    "final": "Aire después de la última palabra.",
}


class Line(NamedTuple):
    voice: str
    text: str
    pause: str = ""  # Tipo del silencio que la precede. Vacío, un hueco natural.
    seconds: float = 0.0
    over: float = 0.0  # s. Empieza antes de que acabe la anterior.
    quick: bool = False  # También en la versión corta.


def _q(voice, text, pause="", seconds=0.0, over=0.0):
    return Line(voice, text, pause, seconds, over, True)


SCRIPT = {
    "apertura": [
        _q("A", "Bienvenidos a otra sobremesa. Hoy hablamos de trabajar mientras los demás duermen.", "principio", 1.8),
        Line("A", "Me acompaña una persona que pasó doce años haciendo pan de madrugada en un pueblo de la costa."),
        Line("B", "Gracias por la invitación. Doce años, sí, y todavía me despierto a las tres."),
        Line("A", "Eso te iba a preguntar, porque yo a las tres solo estoy despierta cuando me sienta mal la cena."),
        Line("B", "Pues para mí era la mejor hora, cuando el pueblo entero está callado y solo se oye el horno."),
    ],
    "rutina": [
        Line("A", "Cuéntame cómo empezaba una noche normal."),
        _q("B", "Lo primero era encender el horno, que tarda casi una hora en calentarse,"),
        _q("B", "y mientras tanto iba pesando la harina para todas las masas.", "aire_muerto", 2.6),
        Line("B", "Después venía la parte bonita, que es amasar, y ahí ya no piensas en nada."),
        Line("A", "¿Y trabajabas con música o en silencio?"),
        Line("B", "Con la radio muy bajita, porque la vecina de arriba"),
        Line("B", "tenía el sueño ligero y una escoba siempre a mano.", "aire_muerto", 2.1),
        Line("A", "Una escoba para dar golpes en el suelo, supongo.", over=0.5),
        Line("B", "Tres golpes cortos. Ya sabíamos todos lo que quería decir."),
    ],
    "idea_repetida": [
        _q("B", "Lo importante es el tiempo. La masa necesita tiempo y no se le puede meter prisa."),
        Line("A", "Claro, claro.", over=2.0),
        Line("B", "Si la fuerzas con calor sube antes, pero luego el pan no sabe a nada."),
    ],
    "anecdota": [
        _q("A", "¿Es verdad que una noche te quedaste encerrado en el almacén?"),
        _q("B", "Es verdad. Se cerró la puerta y el teléfono estaba al otro lado.", "tras_pregunta", 1.7),
        Line("B", "Era una puerta antigua, de las que solo se abren desde fuera, y yo estaba solo hasta las seis."),
        Line("B", "Primero grité un rato, luego intenté empujarla con un saco, y al final me senté a pensar."),
        _q("B", "Pasé cuatro horas con doscientos cruasanes recién hechos y ni una gota de agua."),
        _q("A", "¡No me digas!", over=1.3),
        _q("B", "Cuando llegó el encargado me encontró dormido encima de la harina, con un cruasán en cada mano."),
        _q("A", LAUGH, "antes_de_risa", 1.4),
        _q("A", "Perdona, es que me lo estoy imaginando.", "tras_risa", 1.5),
        Line("B", "Ríete, ríete, que yo también me reí, pero una semana más tarde."),
        Line("B", "Lo peor es que me cobró los cruasanes. Once, según sus cuentas. Yo recuerdo quince."),
        Line("A", "O sea, que todavía saliste ganando cuatro."),
        Line("B", LAUGH),
        Line("B", "Nunca lo había visto así."),
    ],
    "opinion": [
        _q("A", "Dime algo que pienses y que no le guste a casi nadie."),
        _q("B", "El pan barato de supermercado no es pan. Es una esponja con forma de pan."),
        _q("A", "Eso es muy fuerte, hay gente que no puede pagar otra cosa.", over=0.9),
        Line("B", "Y precisamente por eso me enfada. Nos han acostumbrado a pagar por aire."),
        Line("B", "Una barra decente lleva cuatro ingredientes. Si la etiqueta parece una receta de laboratorio, "
                  "déjala donde estaba."),
        Line("A", "¿Aunque una barra buena cueste el triple?"),
        Line("B", "Aunque cueste el triple. Come la mitad y disfrútala el doble.", "tras_pregunta", 2.0),
        Line("A", "Yo no lo tengo tan claro. Con prisa y con tres niños en casa, la esponja también alimenta."),
        Line("B", "Alimenta poco. Pero te acepto lo de la prisa.", over=0.4),
    ],
    "digresion": [
        _q("A", "Por cierto, esto no viene a cuento, pero ayer cambié la bombilla del pasillo."),
        Line("A", "Compré una de luz fría y ahora parece que vivo en la consulta de un dentista."),
        Line("B", "A mí me pasó con la de la cocina."),
        Line("A", "Luego fui a cambiarla y la tienda cerraba los jueves por la tarde, así que me volví a casa con la "
                  "misma bombilla."),
        Line("B", "Los jueves, qué raro."),
        Line("A", "Ya, y encima llovía, y el paraguas se me había quedado en el trabajo."),
        Line("A", "Nada, que me voy por las ramas. Volvamos al pan."),
    ],
    "recuerdo": [
        _q("B", "Lo que más echo de menos es el olor de la calle a esas horas."),
        _q("B", "Abrías la puerta y olía a pan en toda la plaza.", "con_golpe", 2.8),
    ],
    "repeticion": [
        _q("B", "Como decía antes, lo importante es el tiempo. La masa necesita tiempo, no se le puede meter prisa."),
        Line("A", "Eso ya lo has dicho, pero me gusta."),
        Line("B", "Es que lo repito hasta en sueños."),
    ],
    "consejo": [
        Line("A", "¿Qué le dirías a alguien que quiere empezar en el oficio?"),
        Line("B", "Que pruebe un mes entero antes de decidir nada, porque la primera semana engaña.", "tras_pregunta", 1.8),
        Line("B", "La primera semana todo es nuevo. La segunda te duelen los brazos. En la tercera te preguntas quién "
                  "te mandó meterte ahí."),
        Line("A", "¿Y en la cuarta?", over=0.3),
        Line("B", "En la cuarta sale una hornada perfecta, sin saber por qué, y ya no quieres irte."),
        Line("A", "A mí me pasa algo parecido con las plantas. Se me mueren todas menos una, y esa me da esperanza."),
        Line("B", "¿Cuál es la que aguanta?"),
        Line("A", "Un cactus. Bueno, yo creo que es un cactus,"),
        Line("A", "porque nunca le he visto hacer nada distinto.", "aire_muerto", 3.2),
        Line("B", "Igual es de plástico."),
        Line("A", LAUGH, "antes_de_risa", 1.2),
        Line("A", "No lo descarto.", "tras_risa", 1.3),
    ],
    "casa": [
        Line("A", "Hablemos de dormir. ¿Cómo se organiza una casa cuando uno vive al revés?"),
        Line("B", "Con notas en la nevera. Durante años mi familia y yo nos comunicábamos por papelitos."),
        Line("B", "Había uno que decía: queda sopa, no hagas ruido. Ese lo guardo todavía."),
        Line("A", "Qué bonito.", over=0.5),
        Line("B", "Bonito ahora. Entonces era cansancio puro, y muchas cenas a las ocho de la mañana."),
        Line("A", "Yo no aguantaría ni dos días.", over=0.7),
        Line("B", "Se aguanta si alguien te espera despierto de vez en cuando."),
        Line("B", "Con eso basta.", "con_golpe", 2.4),
    ],
    "respuesta_corta": [
        _q("A", "¿Volverías a trabajar de noche después de todo aquello?"),
        _q("B", "No. Nunca.", "respuesta_con_peso", 2.3),
        Line("A", "Lo has pensado bastante para decir tan poco."),
        Line("B", "Es que me habría gustado decir que sí."),
    ],
    "cierre": [
        _q("A", "Pues nos quedamos con eso. Gracias por venir y por traer pan."),
        Line("B", "Gracias a ti. La próxima vez traigo cruasanes."),
        Line("A", "Pero solo once."),
    ],
}
ENDING = 2.4  # s. Aire al final.


# ---- herramientas ----
def _run(command, what):
    done = subprocess.run([str(c) for c in command], stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if done.returncode:
        raise RuntimeError(f"{what}: {done.stderr.decode(errors='replace').strip()[-600:] or 'sin detalles'}")
    return done.stdout.decode(errors="replace")


def voices():
    """{"A": nombre, "B": nombre} de dos voces en español instaladas. Falla si no las hay."""
    if sys.platform != "darwin" or not shutil.which("say"):
        raise RuntimeError("Este generador usa las voces de macOS y aquí no está el comando «say».")
    installed = {}
    for row in _run(["say", "-v", "?"], "No se pueden leer las voces").splitlines():
        found = re.match(r"(.+?)\s+es[_-]\w+\s+#", row)
        if found:
            installed.setdefault(found[1].split(" (")[0], found[1])  # España va antes que México en la lista.
    chosen = {who: next((installed[name] for name in names if name in installed), None)
              for who, names in VOICES.items()}
    if not all(chosen.values()):
        raise RuntimeError(
            "Faltan voces en español que se distingan bien. Hace falta una de cada grupo: "
            + "; ".join(", ".join(VOICES[who]) for who, name in chosen.items() if not name)
            + ". Se añaden en Ajustes del Sistema, Accesibilidad, Contenido leído, Voz del sistema.")
    return chosen


def _rng(seed, name):
    """Azar propio de cada parte: cambiar una no mueve las demás."""
    return np.random.default_rng([seed, zlib.crc32(name.encode())])


def _db(value):
    return 10 ** (value / 20)


def _level(sound, dbfs):
    """Lleva la parte que suena a ese nivel medio."""
    loud = sound[np.abs(sound) > 0.05 * np.abs(sound).max()]
    return (sound * (_db(dbfs) / np.sqrt(np.mean(loud ** 2)))).astype(np.float32)


def _whole(sound):
    return np.pad(sound, (0, -len(sound) % TICK))


def _ticks(seconds):
    return round(seconds * 1000) * TICK


# ---- sonidos ----
def _speak(line, name, path):
    """Una frase a 48 kHz, sin el silencio que `say` deja al final."""
    import soundfile as sf
    from scipy.signal import resample_poly

    _run(["say", "-v", name, "-r", SPEED[line.voice], "--data-format=LEI16@22050", "-o", path, line.text],
         f"No se puede leer con la voz «{name}»")
    sound, rate = sf.read(path, dtype="float32")
    if rate != 22050 or not len(sound) or not np.abs(sound).max():
        raise RuntimeError(f"La voz «{name}» no ha dejado sonido. Ábrela una vez en Ajustes y repite.")
    sound = resample_poly(sound, 320, 147)
    heard = np.flatnonzero(np.abs(sound) > _db(-46) * np.abs(sound).max())
    sound = sound[heard[0]:heard[-1] + 1].copy()
    fade = np.linspace(0, 1, 240, dtype=np.float32)
    sound[:240] *= fade
    sound[-240:] *= fade[::-1]
    return _whole(_level(sound, -20))


def _laugh(rng, voice):
    """«Ja, ja, ja»: en cada sílaba, aire y luego voz con el timbre de una «a». El detector de la app la reconoce."""
    from scipy.signal import lfilter

    pitch, count, step = (330, 9, _ticks(0.17)) if voice == "A" else (150, 7, _ticks(0.2))
    t = np.arange(step) / RATE
    u = t * RATE / step
    air = np.where(u < 0.45, np.sin(np.pi * u / 0.45), 0.15) * 0.6 + 0.05
    voiced = np.sqrt(np.sin(np.pi * np.clip((u - 0.3) / 0.55, 0, 1)))
    syllables = []
    for i in range(count):
        tone = pitch * (1.25 - 0.05 * i) * (1.15 - 0.35 * u) * rng.uniform(0.97, 1.03)
        pulses = np.diff(np.floor(np.cumsum(tone) / RATE), prepend=0)
        source = 3 * voiced * lfilter([1], [1, -0.97], pulses) + air * rng.standard_normal(step)
        syllables.append(0.9 ** i * sum(
            gain * lfilter([1 - r], [1, -2 * r * np.cos(2 * np.pi * tuned / RATE), r * r], source)
            for tuned, width, gain in ((850, 90, 1), (1400, 110, 0.7), (2800, 160, 0.4), (4000, 250, 0.2))
            for r in [np.exp(-np.pi * width / RATE)]))
    sound = np.concatenate(syllables)
    heard = np.flatnonzero(np.abs(sound) > _db(-46) * np.abs(sound).max())
    return _whole(_level(sound[heard[0]:heard[-1] + 1], -20))


def _knock(rng):
    """Un golpe en la mesa de 45 ms."""
    t = np.arange(_ticks(0.045)) / RATE
    sound = (np.sin(2 * np.pi * 140 * t) + 0.4 * rng.standard_normal(len(t))) * np.exp(-t / 0.009)
    return (sound * np.linspace(1, 0, len(t)) * _db(-12)).astype(np.float32)


def _noise(rng, count, dbfs, dark=0.9):
    from scipy.signal import lfilter

    sound = lfilter(np.float32([1]), np.float32([1, -dark]), rng.standard_normal(count, dtype=np.float32))
    return sound * np.float32(_db(dbfs) / np.sqrt(np.mean(sound ** 2)))


def _room(rng, seconds, decay, level):
    """Respuesta de una sala: el sonido directo y su cola."""
    n = round(seconds * RATE)
    tail = rng.standard_normal(n) * np.exp(-np.arange(n) / (decay * RATE)) * np.linspace(1, 0, n)
    tail[:round(0.003 * RATE)] = 0
    tail *= level / np.sqrt(np.sum(tail ** 2))
    tail[0] = 1
    return tail


# ---- escena ----
def _perform(quick, seed, names, tmp):
    """Coloca cada frase, silencio, risa y golpe. Devuelve los sonidos limpios y su verdad."""
    script = [(topic, line) for topic, lines in SCRIPT.items() for line in lines if line.quick or not quick]
    with ThreadPoolExecutor(8) as pool:
        sounds = list(pool.map(
            lambda row: _laugh(_rng(seed, f"risa {row[0]}"), row[1][1].voice) if row[1][1].text == LAUGH
            else _speak(row[1][1], names[row[1][1].voice], tmp / f"{row[0]}.wav"), enumerate(script)))
    rng = _rng(seed, "ritmo")
    cursor, placed, knocks = 0, [], []
    truth = {"frases": [], "risas": [], "pausas": [], "pisadas": []}

    def sec(samples):
        return round(samples / RATE, 3)

    def pause(kind, a, b):
        row = {"id": len(truth["pausas"]) + 1, "tipo": kind, "ini": sec(a), "fin": sec(b), "por_que": WHY[kind]}
        if kind == "con_golpe":
            sound = _knock(_rng(seed, f"golpe {a}"))
            start = a + _ticks((b - a) / RATE * rng.uniform(0.42, 0.58))
            knocks.append((start, sound))
            row["golpe"] = {"ini": sec(start), "fin": sec(start + len(sound))}
        truth["pausas"].append(row)

    for (topic, line), sound in zip(script, sounds):
        natural = rng.uniform(0.2, 0.45)
        start = cursor + _ticks(line.seconds or (-line.over if line.over else natural))
        end = start + len(sound)
        if line.pause:
            pause(line.pause, cursor, start)
        if line.text == LAUGH:
            truth["risas"].append({"voz": line.voice, "ini": sec(start), "fin": sec(end), "tema": topic})
        else:
            truth["frases"].append({"id": len(truth["frases"]) + 1, "voz": line.voice, "texto": line.text,
                                    "ini": sec(start), "fin": sec(end), "tema": topic})
        for a, b, other in placed:
            if other != line.voice and min(b, end) > max(a, start):
                truth["pisadas"].append({"ini": sec(max(a, start)), "fin": sec(min(b, end))})
        placed.append((start, end, line.voice))
        cursor = max(cursor, end)
    total = cursor + _ticks(ENDING)
    pause("final", cursor, total)

    margin = round(MARGIN * RATE)
    stems = {who: np.zeros(total + 2 * margin, np.float32) for who in ("A", "B", "golpe")}
    for (start, end, who), sound in zip(placed, sounds):
        stems[who][margin + start:margin + end] += sound
    for start, sound in knocks:
        stems["golpe"][margin + start:margin + start + len(sound)] += sound
    return stems, total, truth


def _microphone(stems, own, total, seed):
    """Su voz cerca, la otra colada desde un metro y pico, y el ruido de su previo."""
    from scipy.signal import oaconvolve

    rng = _rng(seed, f"micro {own}")
    margin, delay = round(MARGIN * RATE), round(0.004 * RATE)
    window = slice(margin, margin + total)
    other = "B" if own == "A" else "A"
    leak = stems[other][margin - delay:margin - delay + total]
    leak = oaconvolve(leak, _room(rng, 0.05, 0.012, 0.6).astype(np.float32))[:total]
    sound = stems[own][window] + leak * _db(-26) + stems["golpe"][window] * _db(-4 if own == "B" else -12)
    if own == "A":
        return sound + _noise(rng, total, -69)
    hum = np.sin(2 * np.pi * np.arange(RATE // 50) / (RATE // 50)).astype(np.float32) * _db(-72)  # 50 Hz.
    return sound + _noise(rng, total, -66, dark=0.3) + np.resize(hum, total)


def _ambience(stems, camera, seed):
    """La escena desde la cámara: lejos, con eco, sin graves ni agudos y con mucho ruido."""
    from scipy.signal import firwin, oaconvolve

    rng = _rng(seed, f"camara {camera}")
    near = SHOWS[camera]
    far = "B" if near == "A" else "A"
    # Un filtro simétrico no retrasa: lo que se mide después es el reloj, no el filtro.
    band = firwin(1025, (280, 3200), pass_zero=False, fs=RATE)
    kernel = np.convolve(_room(rng, 0.5, 0.11, 0.9), band).astype(np.float32)
    dry = stems[near] + 0.5 * stems[far] + 0.6 * stems["golpe"]
    sound = oaconvolve(dry, kernel)[512:512 + len(dry)].astype(np.float32) * _db(-14)
    return sound + _noise(rng, len(sound), -52, dark=0.6)


# ---- imagen ----
class Look(NamedTuple):
    size: tuple
    center: tuple  # De la cara, en partes del ancho y del alto.
    head: float  # Alto de la cara, en partes del alto.
    wall: tuple
    decor: tuple
    skin: tuple
    hair: tuple
    shirt: tuple
    long_hair: bool


LOOKS = {
    1: Look((320, 180), (0.60, 0.45), 0.52, (36, 58, 92), (96, 128, 160), (214, 168, 132), (50, 40, 36),
            (214, 120, 40), False),
    2: Look((384, 216), (0.40, 0.47), 0.48, (196, 158, 112), (236, 214, 176), (240, 200, 170), (110, 44, 30),
            (36, 120, 92), True),
}
MOUTHS = 10  # Aperturas distintas.
NOD, FINE = 7, 4  # Lo que baja la cabeza, en píxeles, y sus pasos por píxel: a saltos enteros parecería parada.
GRAIN = 9  # Lo más que el ruido del sensor aparta un píxel.


def _portrait(look, mouth, nod):
    """Una persona de frente. `mouth` va de 0 a 1 y `nod` son píxeles que baja la cabeza."""
    width, height = look.size
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    picture = np.empty((height, width, 3), np.float32)
    picture[:] = look.wall
    picture *= (1.1 - 0.35 * y / height)[..., None]

    def paint(where, color):
        picture[where] = color

    def oval(cx, cy, rx, ry):
        return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1

    if look.long_hair:  # Una ventana a un lado, o una estantería al otro.
        paint((abs(x - 0.80 * width) < 0.12 * width) & (abs(y - 0.34 * height) < 0.22 * height), look.decor)
    else:
        paint((x < 0.30 * width) & (y % (height // 4) < 5), look.decor)
    cx, cy, r = look.center[0] * width, look.center[1] * height + nod, look.head * height / 2
    paint(oval(cx, height * 1.08 + nod * 0.5, r * 1.9, r * 1.35), look.shirt)
    if look.long_hair:
        paint(oval(cx, cy + 0.25 * r, r * 1.05, r * 1.35), look.hair)
    paint(oval(cx, cy - 0.12 * r, r * 0.90, r * 1.02), look.hair)
    paint(oval(cx, cy + 0.08 * r, r * 0.76, r * 0.94), look.skin)
    for side in (-1, 1):
        paint(oval(cx + side * 0.32 * r, cy - 0.12 * r, r * 0.13, r * 0.08), (250, 250, 250))
        paint(oval(cx + side * 0.32 * r, cy - 0.12 * r, r * 0.06, r * 0.08), (20, 20, 20))
    paint(oval(cx, cy + 0.55 * r, r * 0.34, r * (0.04 + 0.26 * mouth)), (120, 24, 30))
    return np.clip(picture, GRAIN, 255 - GRAIN).astype(np.uint8)


def _grain(rng, size):
    """Ruido de sensor. Una imagen limpia del todo no existe, y en ella cualquier cambio mínimo parece un gesto."""
    noise = np.round(rng.normal(0, 3, (16, size[1], size[0], 1))).clip(-GRAIN, GRAIN)
    return np.repeat(noise, 3, axis=3).astype(np.int8).view(np.uint8)  # Al sumar da la vuelta, y así resta.


def _gestures(voice, times, seed, camera):
    """(boca, cabeza) de cada fotograma: siguen a la voz y, al callar, se mueven muy poco."""
    power = np.square(voice.reshape(-1, TICK)).mean(1)
    power = np.convolve(power, np.ones(40) / 40, mode="same")  # 40 ms: una sílaba, no la vibración de la voz.
    at = np.round((times + MARGIN) * 1000).astype(int)
    level = np.sqrt(np.maximum(power[np.clip(at, 0, len(power) - 1)], 0))
    level = np.clip(level / _db(-17), 0, 1) ** 0.7
    talking = np.convolve(level, np.ones(15) / 15, mode="same")
    phase = _rng(seed, f"gestos {camera}").uniform(0, 6.28)
    nod = 1.5 + 1.5 * np.sin(2 * np.pi * 0.4 * times + phase)  # Quien escucha también se mueve un poco.
    nod += np.clip(talking * 1.6, 0, 1) * (NOD - 3) * (0.5 + 0.5 * np.sin(2 * np.pi * 1.7 * times))
    return np.round(level * (MOUTHS - 1)).astype(int).tolist(), np.round(nod * FINE).astype(int).tolist()


def _movie(path, size, fps, frames, sound):
    """Codifica fotogramas RGB y su sonido. Sin fechas ni versiones, para que se repita igual."""
    import soundfile as sf

    guide = path.with_suffix(".guia.wav")
    sf.write(guide, sound, RATE, subtype="PCM_16")
    command = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
               "-framerate", str(fps), "-i", "pipe:0", "-i", str(guide), "-map", "0:v", "-map", "1:a",
               "-c:v", "libx264", "-preset", "ultrafast", "-qp", "25", "-g", str(round(fps)), "-pix_fmt",
               "yuv420p", "-c:a", "copy", "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact",
               str(path)]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)
        try:
            with process:
                for frame in frames:
                    process.stdin.write(frame)
        except BrokenPipeError:
            pass  # FFmpeg se ha parado antes y ya ha dicho por qué.
        except BaseException:
            process.kill()
            raise
        if process.returncode:
            errors.seek(0)
            raise RuntimeError(f"FFmpeg no pudo crear «{path.name}»: {errors.read(600).decode(errors='replace')}")


def _recorded(ambience, a, b, offset, scale):
    """Las muestras `a` a `b` del reloj de una cámara, por tramos para no llenar la memoria."""
    result = np.empty(b - a, np.float32)
    for start in range(a, b, 30 * RATE):
        at = (offset + np.arange(start, min(b, start + 30 * RATE)) / RATE * scale + MARGIN) * RATE
        first = int(at[0])
        near = ambience[first:int(at[-1]) + 2]
        result[start - a:start - a + len(at)] = np.interp(at - first, np.arange(len(near)), near)
    return result


def _shoot(folder, camera, voice, ambience, clock, cuts, fps, seed):
    """Una cámara entera, en un archivo o en varios seguidos. `cuts` son los fotogramas donde se parte."""
    look, (offset, scale) = LOOKS[camera], clock
    portraits, rng = {}, _rng(seed, f"imagen {camera}")
    grain, turn = _grain(rng, look.size), rng.integers(0, 16, cuts[-1]).tolist()
    times = offset + np.arange(cuts[-1]) / float(fps) * scale
    mouths, nods = _gestures(voice, times, seed, camera)
    rows = []
    for part, (first, last) in enumerate(zip(cuts, cuts[1:]), 1):
        path = folder / (f"Camara {camera} parte {part}.mov" if len(cuts) > 2 else f"Camara {camera}.mov")
        a, b = (round(n * RATE / fps) for n in (first, last))
        sound = _recorded(ambience, a, b, offset, scale)

        def frames():
            for i in range(first, last):
                pose = mouths[i], nods[i]
                if pose not in portraits:
                    portraits[pose] = _portrait(look, pose[0] / (MOUTHS - 1), pose[1] / FINE)
                yield portraits[pose] + grain[turn[i]]

        _movie(path, look.size, fps, frames(), sound)
        rows.append(_file(path, "camara", SHOWS[camera], float((last - first) / fps),
                          offset + float(first / fps) * scale, scale, camara=camera, parte=part))
    return rows


def _stranger(folder, seconds, fps, seed):
    """Un clip de otro día: una melodía y una luz que se pasea, sin nadie hablando."""
    rng = _rng(seed, "ajeno")
    count = round(seconds * fps)
    total = round(count * RATE / fps)
    t, sound = np.arange(total) / RATE, _noise(rng, total, -45)
    start = 0
    while start < total:
        n = min(total - start, round(rng.uniform(0.15, 0.5) * RATE))
        tone = 220 * 2 ** (rng.choice([0, 3, 5, 7, 10, 12]) / 12)
        note = np.sin(2 * np.pi * tone * t[:n]) + 0.4 * np.sin(6 * np.pi * tone * t[:n])
        sound[start:start + n] += (0.12 * note * np.exp(-t[:n] / 0.2)).astype(np.float32)
        start += n
    height, width = 180, 320
    y, x = np.mgrid[0:height, 0:width]

    def frames():
        for i in range(count):
            light = np.exp(-((x - (i * 3) % width) ** 2 + (y - 90) ** 2) / 1800)
            yield (np.stack([light * 90 + 20, light * 200 + 10, light * 120 + 40], axis=2)).astype(np.uint8).tobytes()

    path = folder / "Otro dia.mov"
    _movie(path, (width, height), fps, frames(), sound)
    return _file(path, "ajeno", None, float(count / fps), None, None)


# ---- verdad ----
def _file(path, kind, voice, seconds, offset, scale, **more):
    return {"ruta": str(path), "tipo": kind, "voz": voice, **more,
            "offset": None if offset is None else round(offset, 6), "escala": scale,
            "duracion": round(seconds, 6), "bytes": path.stat().st_size}


def _ours(folder):
    try:
        return read_json(folder / TRUTH)["schema"] == SCHEMA
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _saved(folder, settings):
    """La verdad guardada, si corresponde a estos parámetros y no falta ni ha cambiado ningún archivo."""
    try:
        truth = read_json(folder / TRUTH)
        if truth["schema"] != SCHEMA or truth["parametros"] != settings:
            return None
        for row in truth["archivos"]:
            row["ruta"] = str(folder / Path(row["ruta"]).name)  # La carpeta puede haberse copiado a otro sitio.
            if Path(row["ruta"]).stat().st_size != row["bytes"]:
                return None
        return truth
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def build(folder, *, seed=7, fps=25, quick=False):
    """Genera los medios en `folder` y devuelve su verdad, que también queda en `verdad.json`.

    Con los mismos parámetros salen los mismos medios, y si ya están ahí se reutilizan."""
    import soundfile as sf

    folder = Path(folder).expanduser().resolve()
    names, fps = voices(), Fraction(str(fps))
    settings = {"version": VERSION, "seed": int(seed), "fps": str(fps), "quick": bool(quick), "voces": names}
    if truth := _saved(folder, settings):
        return truth
    if not shutil.which("ffmpeg"):
        raise RuntimeError("Falta FFmpeg. Instálalo con «brew install ffmpeg».")
    folder.mkdir(parents=True, exist_ok=True)
    if not _ours(folder) and any((folder / name).exists() for name in (TRUTH, *FILES)):
        raise RuntimeError(f"«{folder}» ya tiene archivos con esos nombres que no son de este generador. "
                           "Elige una carpeta vacía.")

    with tempfile.TemporaryDirectory(prefix=".generando-", dir=folder) as tmp:
        tmp = Path(tmp)
        stems, total, script = _perform(quick, seed, names, tmp)
        length = total / RATE
        rows = []
        for who in "AB":
            path = tmp / f"Micro {who}.wav"
            sf.write(path, _microphone(stems, who, total, seed), RATE, subtype="PCM_24")
            rows.append(_file(path, "micro", who, length, 0.0, 1.0))
        rng = _rng(seed, "relojes")
        early, late = -round(rng.uniform(2.5, 4.5), 3), round(rng.uniform(1.2, 2.8), 3)
        whole = round((length + rng.uniform(1.5, 3.0) - early) * fps)
        split = round((length + rng.uniform(0.4, 1.0) - late) * fps)
        parts = 2 if quick else 3
        middle = [round(split * (n + rng.uniform(-0.08, 0.08)) / parts) for n in range(1, parts)]
        heard = {camera: (stems[who], _ambience(stems, camera, seed)) for camera, who in SHOWS.items()}
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(_shoot, tmp, 1, *heard[1], (early, 1.0), [0, whole], fps, seed),
                    pool.submit(_shoot, tmp, 2, *heard[2], (late, DRIFT), [0, *middle, split], fps, seed),
                    pool.submit(_stranger, tmp, 12 if quick else 20, fps, seed)]
            rows += [*jobs[0].result(), *jobs[1].result(), jobs[2].result()]
        for name in (TRUTH, *FILES):  # La verdad se va primero y vuelve la última: nunca describe otros medios.
            (folder / name).unlink(missing_ok=True)
        for row in rows:
            row["ruta"] = str(Path(row["ruta"]).replace(folder / Path(row["ruta"]).name))
    truth = {"schema": SCHEMA, "parametros": settings, "duracion": round(length, 3), "archivos": rows, **script}
    atomic_write_json(folder / TRUTH, truth)
    return truth


# ---- los mismos medios, como llegan otras veces ----
def _excerpt(source, path, a, b, fps):
    """Un rato de un micro o el principio de una cámara, sin recodificar. Devuelve lo que dura."""
    import soundfile as sf

    if source.suffix == ".wav":
        sound, rate = sf.read(source, start=round(a * RATE), stop=round(b * RATE), dtype="int32")
        sf.write(path, sound, rate, subtype="PCM_24")
        return len(sound) / rate
    seconds = float(round(b * fps) / fps)
    _run(["ffmpeg", "-v", "error", "-y", "-i", source, "-t", f"{seconds:.6f}", "-c", "copy", "-map_metadata", "-1",
          "-fflags", "+bitexact", path], f"No se puede recortar «{source.name}»")
    return seconds


def cases(folder, truth):
    """Trozos de los medios cortos con lo que ellos no tienen: {caso: la ruta de su verdad}.

    «partidos» trae cada micro en dos archivos y una cámara que los cubre. «anadido», un micro, otro que no recogió
    ninguna voz, la cámara y el micro que faltaba, que empezó a grabar después. En «antes», el que faltaba es el que
    empezó primero."""
    import soundfile as sf

    folder, files = Path(folder).resolve(), {Path(row["ruta"]).name: row for row in truth["archivos"]}
    fps = Fraction(truth["parametros"]["fps"])
    middle = {p["tipo"]: round((p["ini"] + p["fin"]) / 2, 3) for p in truth["pausas"]}
    phrases = truth["frases"]
    end = round(next(p["ini"] for p in phrases if p["tema"] == "opinion" and p["voz"] == "B") - 0.2, 3)
    half, late = middle["tras_pregunta"], middle["aire_muerto"]
    camera = "Camara 1.mov"
    wanted = {
        "partidos": [(f"Micro {who} {n}.wav", f"Micro {who}.wav", a, b)
                     for who in "AB" for n, (a, b) in enumerate(((0.0, half), (half, end)), 1)] + [(camera, camera, 0.0, end)],
        "anadido": [("Micro B.wav", "Micro B.wav", 0.0, half), ("Micro C.wav", None, 0.0, half),
                    (camera, camera, 0.0, half), ("Micro A.wav", "Micro A.wav", late, half)],
        "antes": [("Micro B.wav", "Micro B.wav", late, half), (camera, camera, 0.0, half),
                  ("Micro A.wav", "Micro A.wav", 0.0, half)],
    }
    result = {}
    for name, rows in wanted.items():
        place = folder / name
        result[name], settings = place / TRUTH, {**truth["parametros"], "trozos": [list(row) for row in rows]}
        if _saved(place, settings):
            continue
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir(parents=True)
        made = []
        for new, source, a, b in rows:
            path = place / new
            if source is None:  # Solo el ruido de su previo.
                noise = _noise(_rng(truth["parametros"]["seed"], new), round((b - a) * RATE), -72)
                sf.write(path, noise, RATE, subtype="PCM_24")
                made.append(_file(path, "micro", "C", b - a, a, 1.0))
                continue
            old = files[source]
            if old["tipo"] == "camara":
                seconds = _excerpt(Path(old["ruta"]), path, 0.0, (b - old["offset"]) / old["escala"], fps)
                made.append(_file(path, "camara", old["voz"], seconds, old["offset"], old["escala"], camara=1, parte=1))
            else:
                seconds = _excerpt(Path(old["ruta"]), path, a, b, fps)
                made.append(_file(path, "micro", old["voz"], seconds, a, 1.0))
        last = max(row[3] for row in rows)
        # Solo cuenta lo que se dice entero delante de un micro de quien lo dice.
        heard = {who: min(r["offset"] for r in made if r["voz"] == who and r["tipo"] == "micro") for who in "AB"}

        def inside(row):
            return row["fin"] <= last and row["ini"] >= heard[row["voz"]]

        atomic_write_json(place / TRUTH, {
            "schema": SCHEMA, "parametros": settings, "duracion": last, "archivos": made,
            "frases": [p for p in phrases if inside(p)], "risas": [r for r in truth["risas"] if inside(r)],
            "pausas": [p for p in truth["pausas"] if p["fin"] <= last],
            "pisadas": [p for p in truth["pisadas"] if p["fin"] <= last]})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Genera los medios inventados de un episodio y su verdad.")
    parser.add_argument("carpeta", type=Path)
    parser.add_argument("--quick", action="store_true", help="versión corta, de algo más de un minuto")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--fps", default="25", help="por ejemplo 25 o 30000/1001")
    args = parser.parse_args(argv)
    started = time.monotonic()
    try:
        truth = build(args.carpeta, seed=args.seed, fps=args.fps, quick=args.quick)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        return 1
    size = sum(row["bytes"] for row in truth["archivos"]) / 1e6
    print(f"{truth['duracion']:.1f} s de episodio, {len(truth['frases'])} frases, {len(truth['pausas'])} pausas. "
          f"{size:.0f} MB en {time.monotonic() - started:.1f} s.")
    for row in truth["archivos"]:
        place = "ajeno" if row["offset"] is None else f"{row['offset']:+.3f} s × {row['escala']}"
        print(f"  {Path(row['ruta']).name} · {row['duracion']:.2f} s · {place}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
