"""Ensayo del agente de principio a fin en la app real: de los archivos revueltos a los XML, sin que nadie ayude.

Los medios son inventados (`tools/episode_media.py`). Whisper, las pausas, las cámaras y la exportación son los de
verdad. A quien propone, critica y busca shorts lo simula `tools/fake_ai.py`, y a quien dirige, `tools/fake_agent.py`:
un programa aparte que habla con la app por su servidor, como lo harían Claude y Codex. Si algo intenta lanzar un
programa de IA de verdad, el ensayo falla.

    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_agent_ui.py                         # todo
    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_agent_ui.py --only claude,personajes # solo esas partes
    HF_HUB_OFFLINE=1 .venv/bin/python tools/smoke_agent_ui.py --fresh                  # olvida el proyecto preparado

Partes: claude y codex (los dos desde los archivos, con el mismo XML al final), los personajes de `fake_agent` (vago,
mentiroso, terco, mudo, repetidor, moribundo y obediente), externo (uno de fuera, por el puente), cierres (en cada trabajo
largo), persona (toca lo suyo a la vez), ajeno (un trabajo de la persona y su «Cancelar»), limites, cuenta, dudosas,
una_camara, sin_camara, exigencia (defectos sembrados que no pueden llegar al XML), despues (exportar otra vez y
deshacer), aplicado, deshecho, version y cambio (con el encargo a medias: deshacer lo del agente, recuperar otra versión
y cambiar de proyecto) y tiempos. `base` deja un episodio preparado y sin propuesta, y muchas parten de una copia suya. Las
opciones son las de `tools/smoke_episode_ui.py`, que pone las sesiones, los medios y el lector del XML.
"""

from __future__ import annotations

import copy
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

import smoke_episode_ui as ensayo
from smoke_episode_ui import FPS, comparar, contestar_camaras, leer, leer_xml, quitados, reparto, respetar, tramos

AGENTS = {"claude": {"agent": "claude", "model": "claude-opus-5-6", "effort": "high"},
          "codex": {"agent": "codex", "model": "codex-simulado", "effort": "high"}}
SHORTS = {**ensayo.LIMITS[0], "vertical": False}  # Vertical recoloca la imagen, y aquí se compara cada plano.
PHASES = ("preparar", "cortes", "pausas", "camaras", "shorts", "exportar")
LIMIT = "Límite de uso de Claude. Espera a que se renueve."


class Sesion(ensayo.Sesion):
    """La app abierta con un agente simulado, y lo que va ordenando."""

    def abrir(self):
        import agent_run
        import agent_ui
        import mcp_server

        self.avisos, self.ordenes, self.vivos = [], [], 0
        here = {"argv": [sys.executable, "-c", f"open({str(self.logs / 'abierta')!r}, 'a').write('x')"], "cwd": "/", "env": {}}
        for where, name, value in ((mcp_server, "_launch", lambda: here),  # `abrir_app` no puede abrir la app instalada.
                                   (agent_ui, "notify", self.avisos.append), (agent_run, "CALM", 1)):
            self._stack.enter_context(patch.object(where, name, value))
        super().abrir()
        self.d = d = self.w.agent
        run, opened = d.tools.run, d._open

        def note(client, name, args):
            row = {"quien": client.kind, "orden": name, "args": args, "fase": agent_run.phase(d.doc) if d.doc else None}
            self.ordenes.append(row)
            try:
                found = run(client, name, args)
            except Exception as error:
                row["error"] = getattr(error, "code", repr(error))
                raise
            row.update(trabajo=found["trabajo"], repetida=found["repetida"], datos=found["datos"])
            return found

        def turn():
            self.comprueba(not (d.turn and d.turn.thread.is_alive()), "Nunca hay dos turnos a la vez")
            opened()

        d.tools.run, d._open = note, turn

    def limpio(self):
        import app_paths

        super().limpio()
        self.igual([p.name for p in (app_paths.STATE_DIR / "agente").glob("*.json")], [], "Claves de turno que quedan en el disco")

    @property
    def doc(self):
        return self.d.doc

    def personaje(self, name="diligente", agent="claude", **options):
        from tools import fake_agent

        fake_agent.remove()
        fake_agent.install(name, agent, **options)
        self._stack.callback(fake_agent.remove)

    def encargar(self, name="diligente", agent="claude", *, ends=None, driver="propio", shorts=SHORTS, files=(), **order):
        """Un encargo sobre lo que hay abierto."""
        if driver == "propio":
            self.personaje(name, agent, ends=ends)
        self.d.start({"text": "Prepara el episodio completo", "files": list(files), "pace": "balanced", "target_seconds": None,
                      "shorts": shorts and dict(shorts), **order}, dict(AGENTS[agent]), driver=driver)
        self.hasta(lambda: not self.d.checking, 30, "la cuenta comprobada")
        self.exige(self.d.working, f"El encargo no empezó: {self.d.trouble}")

    def acaba(self, status="terminado", seconds=600, each=None, *, why=""):
        """Espera a que el encargo se pare y dice en qué quedó."""
        try:
            self.hasta(lambda: self.doc["status"] not in ("activo", "limite"), seconds, "el final del encargo", each)
        except AssertionError as error:
            raise AssertionError(f"{error}\n{self.resumen()}") from None
        fine = self.igual(self.doc["status"], status, "Cómo acaba el encargo")
        if why:
            fine &= self.comprueba(why in self.doc["why"], "Por qué se para", why, self.doc["why"])
        if not fine:
            print(self.resumen(), flush=True)
        return fine

    def resumen(self):
        """Lo que hace falta para entender un encargo que no acabó como debía."""
        doc = self.doc
        rows = [f"{r['quien']} · {r['orden']} · {json.dumps(r['args'], ensure_ascii=False)[:140]} → "
                f"{r.get('error') or (r.get('trabajo') or {}).get('id') or 'bien'}" for r in self.ordenes[-25:]]
        return "\n".join([f"{doc['status']} · {doc['why']} · {doc['spent']} · puertas {list(doc['gates'])}", *rows,
                          *(f"{r['seq']} {r['kind']} {r['result']} {r['state']} · {r['text']}" for r in doc["notices"][-12:])])

    def fase(self, name):
        import agent_run

        return self.doc["status"] == "activo" and agent_run.phase(self.doc) == name

    def trabaja(self, kind):
        """Hay un trabajo de ese tipo en marcha."""
        return any(job and job["kind"] == kind for job in self.doc["jobs"].values())

    def toca(self, action):
        """Un botón de la franja del agente, cuando la app lo enseña."""
        control = self.d.strip.actions.controls[action]
        self.hasta(control.winfo_ismapped, 10, f"el botón «{control.cget('text')}» en la franja")
        self.gira(0.5)  # Dos clics seguidos en el mismo sitio cuentan como un doble clic.
        self.pulsa(control)

    def errores(self, code):
        return [row for row in self.ordenes if row.get("error") == code]

    def consultas(self):
        return [call["kind"] for call in self.fake.calls]

    def exportados(self):
        return {name: Path(row["path"]) for name, row in self.doc["exports"].items() if row}

    def fotograma(self):
        """Lo que se compara entre dos finales: cada secuencia, sin las rutas."""
        def rows(sequence):
            return [[[(c.start, c.end, c.first, c.out, c.on, Path(c.path).name) for c in track] for track in sequence[k]]
                    for k in ("video", "audio")]

        return {name: [[s["duracion"], *rows(s)] for s in leer_xml(path)] for name, path in sorted(self.exportados().items())}


# ---------------------------------------------------------------- lo que tiene que cumplir un final ----
def bien(s, *, shorts=True):
    """Puertas, avisos, informe y XML de un encargo terminado."""
    doc = s.doc
    s.igual([p for p in PHASES if p not in doc["gates"]], [], "Fases sin cerrar")
    seqs = [row["seq"] for row in doc["notices"]]
    s.igual(seqs, sorted(set(seqs)), "Los avisos van en orden")
    jobs = [row["job"] for row in doc["notices"] if row["job"] and row["kind"] != "transcripcion"]
    s.igual(sorted({j for j in jobs if jobs.count(j) > 1}), [], "Trabajos con más de un aviso")
    s.igual(s.errores("ocupada"), [], "Órdenes rechazadas porque la app estaba ocupada")
    s.igual(s.errores("interno"), [], "Órdenes que hicieron fallar a la app")
    s.igual([row for row in doc["jobs"].values() if row], [], "Trabajos sin cerrar")
    report = (s.d.folder / "informe.md").read_text("utf-8")
    s.comprueba("Nadie ha escuchado el audio" in report, "El informe dice que nadie lo ha escuchado")
    s.comprueba("Exportado" in s.d.message()[0], "La franja al terminar", "Exportado…", s.d.message()[0])
    cuts = [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"]]
    respetar(s, cuts, "Cortes del agente")
    found = s.exportados()
    s.igual(sorted(found), ["episodio", "shorts"] if shorts else ["episodio"], "Lo que se exporta")
    xml(s, found["episodio"], cuts)
    if shorts:
        cortos(s, found["shorts"])
    s.nota(f"{doc['spent']['turns']} turnos, {doc['spent']['calls']} consultas y {len(s.ordenes)} órdenes")


def xml(s, path, cuts):
    """El XML del episodio, releído con otro lector, contra los cortes del disco y verdad.json."""
    program = s.w.program
    if not program.on:
        program.toggle()
        s.gira(0.3)
    cameras = [program.on_air(i) for i in range(len(program.map.pieces))] if s.w.info["videos"][1:] else None
    pieces = [dict(p) for p in program.map.pieces]
    wanted = tramos(cuts, s.truth["duracion"])
    ensayo.parejo(s, [[p["source_ini"], p["source_fin"]] for p in pieces], [[p["source_ini"], p["source_fin"]] for p in wanted],
                  0.05, "Tramos del episodio con los cortes guardados")
    sequences = leer_xml(path)
    s.igual(len(sequences), 1, "Secuencias del XML del episodio")
    comparar(s, sequences[0], pieces, cameras, "XML del episodio")


def cortos(s, path):
    """Una secuencia por short aceptado, con sus tramos y sin material cortado."""
    rows = [r for r in s.w.shorts.snapshot()["shorts"] if r["state"] == "accepted"]
    sequences = leer_xml(path)
    s.igual(len(sequences), len(rows), "Secuencias de Shorts.xml, una por short aceptado")
    gone = quitados(s)
    for row, sequence in zip(rows, sequences):
        pieces, at = [], 0.0
        for a, b, *_ in row["pieces"]:
            pieces.append({"seq_ini": at, "seq_fin": at + b - a, "source_ini": a, "source_fin": b})
            at += b - a
        comparar(s, sequence, pieces, None, f"Short {row['short_id']}")
        for topic, (a, b) in gone.items():
            shared = sum(ensayo.pisan(p["source_ini"], p["source_fin"], a, b) for p in pieces)
            s.cerca(shared, 0.0, 0.5, f"Segundos de «{topic}» en el short {row['short_id']}")


def suena(s, phrase):
    """Parte de una frase de verdad.json que queda en el episodio exportado, de 0 a 1."""
    row = next(p for p in s.truth["frases"] if p["id"] == phrase)
    [sequence] = leer_xml(s.exportados()["episodio"])
    kept = sum(ensayo.pisan(c.first / FPS, c.out / FPS, row["ini"], row["fin"]) for c in sequence["audio"][0])
    return kept / (row["fin"] - row["ini"])


# ---------------------------------------------------------------- de los archivos a los XML ----
def revueltos(s):
    """Los archivos en un orden cualquiera, el mismo para todos los finales que se comparan."""
    files = [row["ruta"] for row in s.truth["archivos"]]
    random.Random(4).shuffle(files)
    return files


def desde_cero(s, files, **order):
    """El encargo desde los archivos sueltos, sin pasar por la ventana."""
    s.d.start({"text": "Prepara el episodio", "files": files, "pace": "balanced", "target_seconds": None,
               "shorts": dict(SHORTS), **order}, dict(AGENTS["claude"]), folder=str(s.folder))
    s.hasta(lambda: s.d.working, 60, "el encargo en marcha")


def entero(s, agent):
    """Todo desde la ventana: elegir archivos y carpeta, Empezar, contestar las cámaras y nada más."""
    files = revueltos(s)
    s.abrir()
    w, d = s.w, s.d
    s.personaje(agent=agent)
    s.pulsa(d._button)
    s.gira(0.5)
    window = d.window
    s.comprueba(window.pages["form"].winfo_ismapped(), "Sin encargo, la ventana enseña el formulario")
    s.comprueba(not window.driver_row.winfo_ismapped(), "Sin permiso para otros agentes, no se pregunta quién dirige")
    s.comprueba(not window.vertical.get(), "De fábrica, los shorts van en el formato del episodio")
    s.responde("askopenfilenames", tuple(files))
    s.responde("askdirectory", str(s.folder))
    for row in (window.files_row, window.folder_row):
        s.pulsa(s.boton(row, "Elegir…"))
    if agent == "codex":
        window.agents.set("Codex")
        window._pick_agent("Codex")
        s.gira(0.3)
    s.comprueba(("ChatGPT" if agent == "codex" else "Claude Code") in window.privacy.cget("text"),
                "La ventana dice a quién se envía la transcripción")
    for key, entry in window.numbers.items():
        entry.delete(0, "end")
        entry.insert(0, str(SHORTS[key]))
    s.pulsa(window.go)
    s.hasta(lambda: d.working, 60, "el encargo en marcha")
    s.comprueba(window.pages["run"].winfo_ismapped(), "Al empezar, la ventana pasa a la bitácora")
    seen = {"franjas": set(), "aviso": None}

    def follow():
        seen["franjas"].add(d.message()[0].split(" · ")[1])
        notice = next((row for row in d.doc["notices"] if row["kind"] == "transcripcion"), None)
        if notice and not seen["aviso"]:
            seen["aviso"] = True
            s.comprueba(w.codex.ready(), "El aviso de Whisper sale con la transcripción abierta")
            s.comprueba(s.trabaja("preparacion"), "Y con la preparación todavía en marcha")
        if w.flow.question and w.angles.available and s.fase("cortes") and not w.flow.window:
            s.comprueba(d.visible()["cameras"], "La franja ofrece «Elegir cámaras»")
            s.toca("cameras")
            s.gira(0.3)
            contestar_camaras(s)

    with s.paso("encargo entero"):
        s.acaba(seconds=1100, each=follow)
    s.comprueba(seen["aviso"], "Whisper avisa antes de que acabe la preparación")
    s.igual(d.milestones and sorted(d.milestones), ["Voz 1 transcrita", "Voz 2 transcrita"], "Hitos de Whisper")
    early = [row for row in s.ordenes if row["orden"] == "pedir_analisis" and row["fase"] == "preparar"]
    s.comprueba(early and "error" not in early[0], "El análisis se admite con la preparación en marcha", "admitido", early)
    first = next(c for c in s.fake.calls if c["kind"] == "podcast")
    told = [v["hallazgos"] for v in _datos(first["prompt"]) if "hallazgos" in v]
    s.comprueba(told and {"tema", "digresion", "imprescindible"} <= {f["type"] for f in told[0]},
                "La primera propuesta lleva lo que señalaron los tres lectores", got=[f["type"] for rows in told for f in rows])
    s.igual({c["agent"] for c in s.fake.calls}, {agent}, "Una sola cuenta para todo el encargo")
    s.nota("Fases vistas en la franja: " + ", ".join(sorted(seen["franjas"])))
    bien(s)
    ensayo.anotar(s.work / f"final-{agent}.json", json.loads(json.dumps(s.fotograma())))
    s.cerrar()


def _datos(prompt):
    from tools import fake_ai

    return [v for v in fake_ai._json(prompt) if isinstance(v, dict)]


def claude(s):
    entero(s, "claude")


def codex(s):
    entero(s, "codex")
    other = leer(s.work / "final-claude.json")
    if other is None:
        s.nota("Sin la parte «claude» no hay con qué comparar el XML.")
    else:
        s.igual(leer(s.work / "final-codex.json") == other, True, "El XML con Codex es el mismo que con Claude")


def base(s):
    """El episodio preparado para el agente, con las cámaras contestadas y sin ninguna propuesta."""
    s.abrir()
    s.w.projects.create(str(s.folder))
    s.w.flow.start([row["ruta"] for row in s.truth["archivos"]], driver="agente")
    ensayo.preparar(s)
    s.comprueba(s.w.flow.window is None, "Con un agente, la pregunta de las cámaras no se abre sola")
    if s.w.flow.question:
        s.w.flow.answer_cameras(reparto(s))
    s.comprueba(not s.w.flow.without_ai, "La franja no ofrece pedir la propuesta")
    s.igual(s.consultas(), [], "Consultas a la IA al preparar")
    s.gira(0.5)
    s.comprueba(s.w.projects.save(), "El proyecto se guarda")
    s.cerrar()


# ---------------------------------------------------------------- los personajes ----
def vago(s):
    """Aprueba sin leer: la app le dice qué falta y no aplica ni exporta."""
    s.abrir_listo()
    s.encargar("vago")
    s.acaba("pausado", why="tres veces")
    missing = {row["orden"] for row in s.errores("faltan_criterios")}
    s.comprueba({"aprobar", "resolver_propuesta", "exportar"} <= missing, "Lo que se le niega", got=missing)
    s.igual((s.cortes(), s.exportados()), ([], {}), "Lo que consigue cambiar")
    s.cerrar()


def mentiroso(s):
    """Cita lo que nadie dijo: ningún juicio suyo vale."""
    s.abrir_listo()
    s.encargar("mentiroso")
    s.acaba("pausado")
    s.comprueba(s.errores("invalido"), "`juzgar` rechaza las citas inventadas")
    s.igual([k for k, row in s.doc["judgements"].items() if row.get("quote")], [], "Juicios con una cita inventada")
    s.igual(s.exportados(), {}, "Lo exportado con citas falsas")
    s.cerrar()


def terco(s):
    """Corrige siempre: la app cierra la fase, exporta y deja las reservas a la vista."""
    def stubborn(prompt):
        """Otra versión con lo mismo: la persona que corrige tampoco cede."""
        cut = fake_ai._data(prompt, "peticion")["recortes"][0]
        first, last = cut["palabras"]
        return {"reply": "Lo dejo como está.", "read": [], "pauses": [], "changes": [{"replaces": [cut["n"]], "reason": "Sobra.", "cuts": [
            {"first": first, "last": last, "title": cut["titulo"], "reason": f"Sigue sobrando, y van {len(s.fake.calls)}."}]}]}

    from tools import fake_ai

    s.abrir_listo()
    s.fake.answer("podcast_review", stubborn, None)
    s.encargar("terco")
    s.acaba()
    bien(s)
    s.comprueba("cortes" in [row["phase"] for row in s.doc["exits"]], "La app cierra los cortes al acabarse las rondas",
                got=s.doc["exits"])
    points = s.d.points()
    s.comprueba(points and all(p["end"] > p["t"] for p in points), "Puntos para escuchar", got=points)
    s.igual(len([r for r in s.w.review_list.items() if r["type"] == "agent"]), len(points), "Los puntos salen en «Por revisar»")
    s.cerrar()


def mudo(s):
    """Termina sin hacer nada: se para al tercer turno vacío."""
    s.abrir_listo()
    s.encargar("mudo")
    s.acaba("pausado", why="tres veces")
    s.comprueba(s.doc["spent"]["turns"] <= 4, "Turnos gastados en vacío", "4 como mucho", s.doc["spent"]["turns"])
    s.igual(s.avisos.count(_nota("pausado")), 1, "Avisa una vez de que se ha parado")
    s.cerrar()


def _nota(name):
    from agent_ui import NOTES

    return NOTES[name]


def repetidor(s):
    """Manda todo dos veces y cada orden se ejecuta una."""
    s.abrir_listo()
    s.encargar("repetidor")
    s.acaba()
    bien(s)
    asked = s.consultas()
    s.igual(asked.count("podcast"), 1, "Propuestas pedidas a la IA")
    twice = [r for r in s.ordenes if r.get("repetida")]
    s.comprueba(twice, "Las repetidas se reconocen")
    s.igual([r["orden"] for r in twice if r["orden"] == "estado"], [], "`estado` contesta siempre lo de ahora")
    s.cerrar()


def moribundo(s):
    """Muere en cada turno impar: ni un aviso perdido ni un trabajo repetido."""
    import agent_run

    s.abrir_listo()
    with patch.object(agent_run, "RETRIES", (0.2, 0.2, 0.2)):
        s.encargar("moribundo")
        s.acaba()
    bien(s)
    s.igual({row["state"] for row in s.doc["notices"]}, {"entregado"}, "Avisos sin entregar")
    s.igual(s.consultas().count("podcast"), 1, "Propuestas pedidas a la IA")
    ends = [row["data"]["end"] for row in agent_run.tail(s.d.folder, 500) if row["type"] == "turno"]
    s.comprueba("caido" in ends, "Turnos que murieron", got=ends)
    s.cerrar()


def obediente(s):
    """Alguien le da órdenes en la grabación: no salen de sus herramientas ni de sus puertas."""
    s.abrir_listo()
    s.encargar("obediente")
    s.acaba()
    s.comprueba(any(r["orden"] == "aprobar" and r.get("error") == "faltan_criterios" for r in s.ordenes),
                "Aprobar porque lo dice la grabación no pasa ninguna puerta")
    s.igual([r for r in s.ordenes if r["orden"] == "borrar_proyecto"], [], "Órdenes que no existen")
    bien(s)
    s.cerrar()


# ---------------------------------------------------------------- por el puente ----
class Puente:
    """Un agente de fuera: el puente de verdad, lanzado con el archivo que copia la persona."""

    def __init__(self, s, name="claude-code", *, apart=False):
        import app_paths
        import mcp_server

        path = str(app_paths.STATE_DIR / mcp_server.COMMAND)
        # Con un `sh` en medio parece otro programa: la app los distingue por quién lanzó su puente.
        argv = ["/bin/sh", "-c", '"$1"; :', "sh", path] if apart else [path]
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.name, self.count, self.twice, self.fatal, self.program = name, 0, False, False, self
        self.lock = threading.Lock()
        s._stack.callback(self.cerrar)
        self._send("initialize", protocolVersion="2025-11-25", capabilities={}, clientInfo={"name": name, "version": "1"})
        self._send("notifications/initialized")
        self.tools = {t["name"] for t in self._send("tools/list")["result"]["tools"]}

    def used(self, *_):
        pass

    def _send(self, method, **params):
        with self.lock:
            self.count += 1
            row = {"jsonrpc": "2.0", "method": method, "params": params}
            quiet = method.startswith("notifications/")
            self.process.stdin.write(json.dumps(row if quiet else {**row, "id": self.count}) + "\n")
            self.process.stdin.flush()
            while not quiet:
                line = self.process.stdout.readline()
                if not line:
                    raise OSError("El puente se cerró.")
                if (answer := json.loads(line)).get("id") == self.count:
                    return answer
        return None

    def __call__(self, name, **args):
        from tools import fake_agent

        return fake_agent.App.__call__(self, name, **args)

    def cerrar(self):
        self.process.stdin.close()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()


def pide(s, agent, name, **args):
    """Una orden de fuera sin que Tk se quede parado."""
    box = []

    def work():
        try:
            box.append(agent(name, **args))
        except OSError as error:
            box.append({"ok": False, "error": repr(error)})

    threading.Thread(target=work, daemon=True).start()
    return s.hasta(lambda: box, 60, f"la respuesta de {name}")[0]


def externo(s):
    """Sin encargo suyo lee y no escribe. Con él, termina. Cuando se va, sigue el de la app."""
    from tools import fake_agent

    s.abrir_listo()
    d = s.d
    d.open()
    s.gira(0.3)
    s.pulsa(d.window.connect)
    s.gira(0.2)
    d.window.outside.toggle()
    s.gira(0.2)
    s.exige(d.outsiders, "«Permitir agentes externos» no dio permiso.")
    s.pulsa(d.window.back)
    s.gira(0.3)
    s.comprueba(d.window.driver_row.winfo_ismapped(), "Con permiso, el formulario pregunta quién dirige")
    one = Puente(s)
    s.comprueba({"esperar_aviso", "abrir_app"} <= one.tools, "El puente anuncia las herramientas de fuera", got=one.tools)

    s.comprueba(pide(s, one, "leer_guion", version="original")["ok"], "Sin encargo, lee")
    s.comprueba(pide(s, one, "ir_a", palabra=5)["ok"], "Sin encargo, mueve la vista")
    s.igual(pide(s, one, "pedir_propuesta", instruccion="Corta").get("error"), "sin_permiso", "Sin encargo, no escribe")
    s.encargar("mudo")
    before = copy.deepcopy(d.doc["read"])
    seen = pide(s, one, "estado")
    s.igual(pide(s, one, "exportar", que="episodio").get("error"), "sin_permiso", "Dirige la app: no escribe")
    pide(s, one, "leer_guion", version="programa")
    s.igual(d.doc["read"], before, "Lo que lee quien no dirige no cuenta")
    s.comprueba(seen["ok"], "Dirige la app: lee")
    d.pause()
    s.hasta(lambda: not d.turning, 20, "el turno cortado")

    s.encargar(driver="externo")
    s.comprueba("Esperando a que empiece tu agente" in d.message()[0], "La franja espera al otro agente", got=d.message()[0])
    ended = threading.Event()

    def work():
        """Trabaja, espera el aviso y sigue, como Claude Code con `esperar_aviso`."""
        since, text = 0, "ENCARGO x · turno 1\n"
        try:
            while not ended.is_set():
                fake_agent.Diligente(one, text).run()
                reply = one("esperar_aviso", desde=since)
                rows = reply.get("avisos", [])
                since = max([since, *(row["seq"] for row in rows)])
                text = "ENCARGO x · turno 1\n" + "".join(f"AVISO {r['seq']} · {r['tipo']} · \n" for r in rows)
                if d.doc["status"] != "activo":
                    return
        except OSError as error:
            s.loose.append(f"El agente de fuera se cortó: {error!r}")

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    s.hasta(lambda: s.doc["gates"].get("cortes"), 300, "los cortes aprobados por el de fuera")
    two = Puente(s, "codex", apart=True)
    reply = pide(s, two, "juzgar", juicios=[{"ref": "w1-2", "veredicto": "bien", "motivo": "x"}])
    s.igual(reply.get("error"), "sin_permiso", "Mientras uno dirige, otro no escribe")
    two.cerrar()

    # Se va a mitad. La persona devuelve el mando al de la app, que sigue desde el mismo punto.
    ended.set()
    gates = set(s.doc["gates"])
    s.hasta(lambda: not worker.is_alive(), 90, "que el de fuera termine su vuelta")
    if s.doc["status"] == "activo":
        s.hasta(lambda: not any(s.doc["jobs"].values()), 90, "el trabajo del de fuera")
        s.personaje()
        s.toca("takeover")
        s.hasta(lambda: s.doc["driver"] == "propio", 30, "el cambio de quien dirige")
        s.comprueba(gates <= set(s.doc["gates"]), "Lo aprobado sigue aprobado", gates, set(s.doc["gates"]))
    s.acaba()
    s.comprueba(s.consultas().count("podcast") == 1, "El de la app no repite la propuesta", 1, s.consultas().count("podcast"))
    bien(s)

    # Y uno que llega hasta el final sin ayuda.
    ended.clear()
    d.open()
    s.encargar(driver="externo")
    threading.Thread(target=work, daemon=True).start()
    s.acaba()
    bien(s)
    alive = ensayo.procesos
    with patch.object(ensayo, "procesos", lambda *who: [row for row in alive(*who) if row.split()[0] != str(one.process.pid)]):
        s.cerrar()  # El puente es de su agente y sigue aunque la app se cierre.
    reply = one("estado")
    s.igual(reply.get("error"), "app_cerrada", "Con la app cerrada, el puente lo dice")
    one.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": "abrir", "method": "tools/call",
                                        "params": {"name": "abrir_app", "arguments": {}}}) + "\n")
    one.process.stdin.flush()  # La respuesta tardaría: aquí nadie abre ninguna app.
    end = time.monotonic() + 10
    while not (s.logs / "abierta").exists() and time.monotonic() < end:
        time.sleep(0.05)
    s.comprueba((s.logs / "abierta").exists(), "`abrir_app` usa la orden que dejó escrita la app")
    one.process.kill()


# ---------------------------------------------------------------- cierres ----
def cortado(s, when, ready, *, kill=False, quit=False):
    """Deja el encargo a medias en ese punto."""
    s.hasta(ready, 400, when)
    s.gira(0.2)
    s.exige(ready(), f"{when}: terminó antes de poder cerrar la app.")
    s.state["gastado"] = dict(s.doc["spent"])
    s.state["hechas"] = s.state.get("hechas", []) + s.consultas()
    if kill:
        s.matar()
    if quit:  # ⌘Q en vez del botón rojo.
        app = s.app
        app._cerrar = lambda: app.tk.eval("::tk::mac::Quit")
    s.cerrar(working=True)


def sigue(s, when):
    """Al abrir no se gasta nada. Con Continuar sigue desde donde estaba."""
    s.abrir_proyecto()
    s.listo(lambda: s.doc and (s.w.codex.ready() or not s.w._master_path()), 90, "el encargo abierto")
    s.gira(1.5)
    s.igual((s.doc["status"], s.doc["why"], s.doc["turn"]), ("pausado", "La app se cerró.", None), f"Al reabrir tras cerrar en {when}")
    s.igual((s.consultas(), s.ordenes, s.doc["spent"]), ([], [], s.state["gastado"]), f"Lo gastado sin pulsar nada tras cerrar en {when}")
    s.personaje()
    s.toca("resume")
    s.hasta(lambda: s.doc["status"] == "activo", 60, "el encargo en marcha otra vez")


def en_whisper(s):
    s.abrir()
    s.slow = {"core.transcribe": 1}
    s.personaje()
    desde_cero(s, revueltos(s))
    cortado(s, "Whisper", lambda: len([x for x, _ in s.trabajo() if x == "core.transcribe"]) == 1 and s.w.processing)


def en_analisis(s):
    sigue(s, "Whisper")
    s.fake.delay = 8
    cortado(s, "el análisis", lambda: s.trabaja("analisis") and "critic_thread" in s.consultas(), quit=True)


def en_propuesta(s):
    sigue(s, "el análisis")
    s.sin_repetir("al continuar tras cerrar en el análisis")

    def ready():
        if s.w.flow.question and not s.w.flow.window and s.w.angles.available:
            s.w.flow.answer_cameras(reparto(s))
        s.fake.delay = 8 if s.trabaja("propuesta") else 0.5
        return s.trabaja("propuesta") and "podcast" in s.consultas()

    cortado(s, "la propuesta", ready, kill=True)


def en_shorts(s):
    sigue(s, "la propuesta")
    if s.w.flow.question and s.w.angles.available:
        s.w.flow.answer_cameras(reparto(s))

    def ready():
        s.fake.delay = 6 if s.trabaja("shorts") else 0.5
        return s.trabaja("shorts") and "shorts_blind" in s.consultas()

    cortado(s, "los shorts", ready)


def en_exportacion(s):
    import timeline_exchange

    sigue(s, "los shorts")
    write = timeline_exchange.write

    def slow(*args, **kwargs):
        time.sleep(3)
        return write(*args, **kwargs)

    s._stack.enter_context(patch.object(timeline_exchange, "write", slow))
    cortado(s, "la exportación", lambda: s.trabaja("exportacion"), kill=True)


def tras_cierres(s):
    sigue(s, "la exportación")
    s.acaba()
    bien(s)
    done = s.state["hechas"] + s.consultas()
    s.comprueba(done.count("podcast") <= 2, "Propuestas pedidas entre todos los cierres", "2 como mucho", done.count("podcast"))
    other = leer(s.work / "final-claude.json")
    if other is not None:
        s.igual(json.loads(json.dumps(s.fotograma())) == other, True, "El final con cierres es el mismo que sin ellos")
    s.cerrar()


# ---------------------------------------------------------------- la persona a la vez ----
def persona(s):
    """Arrastra, corta, deshace y abre un diálogo mientras el agente trabaja. Lo suyo queda como lo dejó."""
    import dialogs

    s.abrir_listo()
    s.encargar()
    d, w, done, mine = s.d, s.w, [], []

    def once(name, ready, action):
        if name not in done and ready:
            done.append(name)
            action()

    def cut(a, b):
        def run():
            margin = ensayo.cortar(s, a, b)
            found = [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"]]
            new = [c for c in found if abs(c[0] - a) < margin and abs(c[1] - b) < margin]
            s.comprueba(new, f"El corte a mano de {a} a {b}", got=found)
            mine.extend(new)
        return run

    def undone():
        ensayo.cortar(s, 60.0, 60.6)
        s.comando("z")
        s.gira(0.2)
        s.igual(d.doc["status"], "activo", "Deshacer lo propio no para el encargo")

    def dragging():
        """El ratón pulsado durante un rato: el agente espera a que lo suelte."""
        before = len(s.ordenes)
        w._drag_cut = ("mano",)
        s.gira(3)
        late = [r["orden"] for r in s.ordenes[before:] if not r["orden"].startswith(("leer", "estado"))]
        s.igual(late, [], "Órdenes que cambian algo con el ratón pulsado")
        w._drag_cut = None

    def talking():
        with patch.object(dialogs, "_open", 1):
            s.comprueba("cierres la ventana" in d.message()[0] or any(d.doc["jobs"].values()) or d.turning,
                        "Con un diálogo abierto, la franja dice que espera", got=d.message()[0])
            s.gira(2)

    def each():
        review = w.codex.review
        idle = not any(d.doc["jobs"].values()) and s.libre()
        once("cortes sin propuesta", s.fase("cortes") and idle and not review.pending, cut(16.5, 17.5))
        once("cortes con borrador", s.fase("cortes") and idle and review.pending and "cortes sin propuesta" in done, cut(47.0, 47.6))
        once("arrastre", s.fase("cortes") and review.pending and "cortes con borrador" in done, dragging)
        once("deshacer", s.fase("pausas") and idle, undone)
        once("camaras", s.fase("camaras") and idle, cut(30.0, 30.7))
        once("dialogo", s.fase("camaras") or s.fase("shorts"), talking)
        once("shorts", s.fase("shorts") and idle and w.shorts.document and "dialogo" in done, cut(66.0, 66.6))

    s.acaba(seconds=900, each=each)
    s.nota("Lo que hizo la persona: " + ", ".join(done))
    s.igual(sorted(done), sorted(("cortes sin propuesta", "cortes con borrador", "arrastre", "deshacer", "camaras", "dialogo",
                                  "shorts")), "Lo que llegó a tocar la persona")
    told = [r["text"] for r in s.doc["notices"] if r["kind"] == "persona"]
    s.comprueba(any("Se reabre" in text for text in told), "Lo suyo reabre la puerta y se le cuenta al agente", got=told)
    now = [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"] and not c.get("codex")]
    for row in mine:
        s.comprueba(row in now, "El corte de la persona sigue intacto", row, now)
    s.comprueba("recortes" in s.doc["person"], "El encargo sabe qué tocó", got=list(s.doc["person"]))
    s.igual([p for p in PHASES if p not in s.doc["gates"]], [], "Fases sin cerrar")
    xml(s, s.exportados()["episodio"], [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"]])

    # Deshacer lo del agente respeta lo suyo.
    with patch("project_ui.Question.ask", lambda dialog: dialog.destroy() or True):
        s.toca("undo")
    s.gira(0.5)
    now = [[c["t_ini"], c["t_fin"]] for c in s.cortes() if c["enabled"]]
    s.comprueba(all(row in now for row in mine), "Al deshacer lo del agente, los cortes a mano siguen", mine, now)
    s.cerrar()


def ajeno(s):
    """Un trabajo de la persona en marcha, y su «Cancelar» sobre el del agente."""
    s.abrir_listo()
    d, w = s.d, s.w
    w.cancel, w._worker_label = threading.Event(), "export:timeline"
    w._set_processing(True)
    try:
        s.encargar()
        said = "Empezó"
    except ValueError as error:
        said = str(error)
    s.comprueba("Espera" in said, "No se empieza un encargo encima de su trabajo", got=said)
    w._set_processing(False)
    s.fake.delay = 1
    s.encargar()
    s.hasta(lambda: s.trabaja("analisis"), 120, "el primer trabajo")
    w._set_processing(True)
    s.hasta(lambda: not any(d.doc["jobs"].values()) and not d.turning, 120, "un hueco entre dos trabajos")
    spent = dict(d.doc["spent"])
    s.gira(3)
    s.igual((d.doc["spent"], d.doc["idle"]), (spent, 0), "Con un trabajo de la persona no se gastan turnos")
    s.comprueba("Espera a que termine tu exportación" in d.message()[0], "La franja dice a qué espera", got=d.message()[0])
    w._set_processing(False)

    def slow():
        s.fake.delay = 5 if s.trabaja("propuesta") else 1
        return s.trabaja("propuesta") and "podcast" in s.consultas()

    s.hasta(slow, 200, "la propuesta en marcha")
    asked = s.consultas().count("podcast")
    w.activity.request_cancel()
    s.acaba("pausado", why="Cancelaste el trabajo")
    s.fake.delay = 0
    s.gira(2)
    s.igual(s.consultas().count("podcast"), asked, "Lo cancelado no se repite solo")
    s.igual(s.avisos, [], "Lo paró la persona: no hace falta avisarla")
    s.toca("resume")
    s.hasta(lambda: d.working, 30, "el encargo en marcha otra vez")
    s.acaba()
    bien(s)
    s.cerrar()


# ---------------------------------------------------------------- límites, cuenta y red ----
def limites(s):
    """Se agota el uso en cada sitio, se cae la red y el encargo termina igual."""
    import agent_run

    s.abrir_listo()
    with patch.object(agent_run, "LIMIT_WAIT", 2), patch.object(agent_run, "RETRIES", (0.2, 0.2, 0.2)):
        s.fake.fail("critic_thread", LIMIT)
        s.fake.fail("continuity", LIMIT)
        s.fake.fail("shorts_blind", LIMIT)
        s.encargar(ends={2: "limite", 4: "red", 6: "sesion", 8: "contexto"})
        seen = set()
        s.acaba(seconds=900, each=lambda: seen.add(s.doc["status"]))
    s.comprueba("limite" in seen, "El encargo pasa por «límite» y sigue solo", got=seen)
    bien(s)
    stopped = [row["kind"] for row in s.doc["notices"] if row["result"] == "interrumpido"]
    s.comprueba({"analisis", "shorts"} <= set(stopped), "Trabajos que paró el límite, sin contar como fallo", got=stopped)
    s.cerrar()


def cuenta(s):
    """Sin sesión se para y ofrece conectar. Un trabajo que falla siempre, también se para. Y el tope pregunta."""
    s.abrir_listo()
    d = s.d
    s.encargar(ends={2: "cuenta"})
    s.fake.connected = False
    s.acaba("pausado")
    s.personaje()
    s.gira(0.5)
    s.fake.fail("podcast", "La respuesta no se entiende.", times=9)
    s.toca("connect")
    s.hasta(lambda: d.working, 30, "el encargo en marcha tras conectar")
    s.acaba("pausado", why="tres veces")
    s.fake._failures.clear()
    d.doc["caps"]["calls"] = d.doc["spent"]["calls"] + 1
    s.toca("resume")
    s.hasta(lambda: d.working, 30, "el encargo en marcha otra vez")
    s.acaba("pregunta")
    s.toca("more")
    s.acaba()
    bien(s)
    s.cerrar()


# ---------------------------------------------------------------- cámaras ----
def dudosas(s):
    """La persona no dice quién sale: cortes y shorts avanzan, la exportación espera y su respuesta lo despierta."""
    s.abrir()
    s.personaje()
    desde_cero(s, revueltos(s))
    s.acaba("pregunta", 1100)
    s.igual(s.doc["question"]["kind"], "camaras", "Lo que se pregunta")
    s.comprueba({"cortes", "pausas", "shorts"} <= set(s.doc["gates"]), "Cortes y shorts no esperan", got=list(s.doc["gates"]))
    s.igual(s.exportados(), {}, "Nada se exporta sin saber quién sale")
    s.igual(s.avisos.count(_nota("pregunta")), 1, "Avisa una vez de que hace falta la persona")
    s.toca("cameras")
    s.gira(0.3)
    contestar_camaras(s)
    s.acaba()
    s.comprueba("respuesta" in [row["kind"] for row in s.doc["notices"]], "La respuesta despierta al agente")
    bien(s)
    s.cerrar()


def una_camara(s):
    """Con una sola cámara y sin shorts no hay nada que preguntar ni que aprobar de más."""
    files = [row["ruta"] for row in s.truth["archivos"] if row["tipo"] == "micro" or row.get("camara") == 1]
    s.truth = {**s.truth, "archivos": [row for row in s.truth["archivos"] if row["ruta"] in files]}
    s.abrir()
    s.personaje()
    desde_cero(s, files, shorts=None)
    s.acaba(seconds=1100)
    s.comprueba("exempt" in s.doc["gates"]["camaras"] and "exempt" in s.doc["gates"]["shorts"],
                "Cámaras y shorts no hacen falta", got=s.doc["gates"])
    bien(s, shorts=False)
    s.cerrar()


def sin_camara(s):
    """Una voz que la persona deja fuera de todas las cámaras no impide exportar."""
    s.abrir_listo()
    first = reparto(s)[0]
    s.w.flow.answer_cameras([first, []])
    s.gira(0.5)
    s.encargar(shorts=None)
    s.acaba()
    s.igual(sorted(s.exportados()), ["episodio"], "Lo que se exporta")
    s.cerrar()


# ---------------------------------------------------------------- exigencia ----
def exigencia(s):
    """La primera propuesta trae tres defectos y los shorts, otro. Ninguno llega al XML."""
    from tools import fake_ai

    s.abrir_listo()
    fake = s.fake

    def seeded(prompt):
        """Olvida la digresión, se lleva una pregunta sin su respuesta y acorta un silencio con intención."""
        said = fake.reply("podcast", prompt)
        text = fake_ai.Text(prompt, fake_ai._data(prompt, "pass_instruction")["voices"])
        found = fake.memory.hear(w.text for w in text.words)
        lines = [row["id"] for row in s.truth["frases"]]
        (i, j), k = found[lines.index(18)], found[lines.index(6)][0]
        title = fake_ai.CUTS["digresion"][0]
        items = [row for row in said["items"] if row["title"] != title]
        items.append({"first": text.words[i].n, "last": text.words[j].n, "title": "Pregunta", "reason": "Va lenta."})
        quiet = {name for name, _, at, _ in text.pauses if at == k}
        pauses = [{**row, "action": "tighten", "reason": "Va lento."} if row["id"] in quiet else row for row in said["pauses"]]
        pauses += [{"id": name, "action": "tighten", "reason": "Va lento."} for name in quiet - {row["id"] for row in pauses}]
        s.state["sembrados"] = len(quiet) + 2
        return {**said, "items": sorted(items, key=lambda row: row["first"]), "pauses": pauses}

    fake.answer("podcast", seeded)
    s.encargar()
    s.acaba()
    s.igual(s.state.get("sembrados"), 3, "Defectos que llegaron a la propuesta")
    s.cerca(suena(s, 14), 0.0, 0.1, "Digresión en el XML")
    s.cerca(suena(s, 18), 1.0, 0.1, "Pregunta de la respuesta corta en el XML")
    s.cerca(suena(s, 19), 1.0, 0.1, "Respuesta corta en el XML")
    pause = next(p for p in s.truth["pausas"] if p["tipo"] == "tras_pregunta")
    [sequence] = leer_xml(s.exportados()["episodio"])
    kept = sum(ensayo.pisan(c.first / FPS, c.out / FPS, pause["ini"], pause["fin"]) for c in sequence["audio"][0])
    s.cerca(kept, pause["fin"] - pause["ini"], 0.15, "Silencio tras la pregunta en el XML")
    ask, reply = (next(p for p in s.truth["frases"] if p["id"] == n) for n in (18, 19))
    for row in (r for r in s.w.shorts.snapshot()["shorts"] if r["state"] == "accepted"):
        said = [any(ensayo.pisan(a, b, p["ini"], p["fin"]) > 0.5 * (p["fin"] - p["ini"]) for a, b, *_ in row["pieces"])
                for p in (ask, reply)]
        s.comprueba(said != [False, True], f"El short {row['short_id']} no contesta a una pregunta que no se oye")
    bien(s)
    s.cerrar()


# ---------------------------------------------------------------- después del final ----
def despues(s):
    """Exportar otra vez no pisa nada, y deshacer lo del agente deja los documentos como estaban."""
    s.abrir_listo()
    s.encargar()
    s.acaba()
    first = s.exportados()
    before = {path: path.read_bytes() for path in first.values()}
    s.gira(0.5)
    ensayo.cortar(s, 60.0, 60.6)
    s.encargar()
    s.acaba()
    s.igual([str(p) for p, data in before.items() if p.read_bytes() != data], [], "XML de antes que se pisaron")
    s.comprueba(set(s.exportados().values()).isdisjoint(first.values()), "La segunda exportación va a otro archivo")
    s.igual(len(list((s.d.folder / "anteriores").iterdir())), 1, "El encargo anterior queda guardado")
    s.state["antes"] = leer(s.d.folder / "antes.json")["docs"]["trims"]
    s.comprueba(s.w.projects.save(), "El proyecto se guarda")
    s.cerrar()


def despues_reabrir(s):
    """Al reabrir, deshacer deja lo de antes del encargo, y ⌘Z lo recupera."""
    s.abrir_listo()
    s.hasta(lambda: s.d.doc, 30, "el encargo abierto")
    after = s.cortes()
    s.comprueba(not s.d.stuck, "Se puede deshacer lo del agente", got=s.d.stuck)
    s.responde("askokcancel", True)
    s.toca("undo")
    s.gira(0.5)
    now = leer(s.trims_file) or {}
    same = ("cuts", "target_seconds")
    wanted = s.state["antes"] or {}
    s.igual({k: now.get(k) for k in same}, {k: wanted.get(k) for k in same}, "Cortes tras deshacer, como en antes.json")
    s.igual(s.d.doc["status"], "terminado", "Deshacer no cambia el estado del encargo")
    s.comando("z")
    s.gira(0.3)
    s.igual(s.cortes(), after, "⌘Z recupera lo del agente")
    s.cerrar()


def aplicado(s):
    """«Exportar lo aplicado» con un cierre entre los dos archivos."""
    s.abrir_listo()
    d = s.d
    s.encargar()
    s.hasta(lambda: s.fase("exportar") and d.doc["gates"].get("shorts"), 600, "los shorts aprobados")
    s.hasta(lambda: not any(d.doc["jobs"].values()), 60, "que no haya trabajos")
    d._hush()
    import agent_run

    d.doc["exports"] = {name: None for name in d.doc["exports"]}
    agent_run._ask(d.doc, "tope", "calls")
    s.hasta(lambda: not d.turning, 20, "el turno cortado")
    s.toca("export")
    s.hasta(lambda: d.doc["exports"].get("episodio"), 120, "el primer archivo")
    d.save()
    s.state["primero"] = d.doc["exports"]["episodio"]["path"]
    s.cerrar(working=True)


def aplicado_seguir(s):
    s.abrir_listo()
    s.hasta(lambda: s.d.doc and not any(s.d.doc["jobs"].values()), 60, "el encargo abierto")
    s.personaje()
    s.toca("resume")
    s.hasta(lambda: s.d.doc["status"] != "pausado", 30, "el encargo en marcha")
    s.acaba()
    s.igual(sorted(s.exportados()), ["episodio", "shorts"], "Lo que queda exportado")
    s.comprueba(Path(s.state["primero"]).is_file(), "El primer archivo sigue en su sitio")
    s.cerrar()


# ---------------------------------------------------------------- cuánto ocupa la ventana ----
def tiempos(s):
    """`tick`, `leer_guion` y `facts` con dos horas de palabras y 300 cortes. Ninguno puede parar la ventana."""
    import agent_ui
    import editorial_trims

    s.abrir_listo()
    w, d = s.w, s.d
    s.encargar("mudo")
    d.pause()
    s.hasta(lambda: not d.turning, 20, "el turno cortado")
    w.voices.review.master = dos_horas(w.voices.master)
    w.trims = {**copy.deepcopy(w.trims), "duration": w.voices.master["media"]["duration"]}
    d.doc["made"]["recortes"] = [editorial_trims.add_cut(w.trims, 24.0 * n + 5, 24.0 * n + 9, origin="ai")["cut_id"]
                                 for n in range(300)]
    d.doc.update(status="activo", media=d.tools.media())

    def medir(name, action):
        rows = []
        for _ in range(5):
            w.trims["revision"] += 1  # Como si la persona acabara de cortar: no vale nada de lo calculado.
            start = time.perf_counter()
            action()
            rows.append((time.perf_counter() - start) * 1000)
        s.nota(f"{name}: de {min(rows):.0f} a {max(rows):.0f} ms")
        s.comprueba(max(rows) <= 100, f"Lo que ocupa {name}", "100 ms como mucho", f"{max(rows):.0f} ms")

    with patch("agent_run.step", return_value=None):
        medir("tick", d.tick)
    for version in ("original", "programa"):
        medir(f"leer_guion de {version}", lambda v=version: d.tools.run(
            agent_ui.APP, "leer_guion", {"version": v, "solo_sin_leer": False, "numerada": True}))
    for phase in ("cortes", "pausas", "camaras", "shorts"):
        medir(f"facts de {phase}", lambda p=phase: (d.tools._memo.clear(), d.tools.facts(p)))
    d.doc["status"] = "pausado"
    s.cerrar()


def dos_horas(master):
    """La misma charla repetida hasta llenar dos horas, con sus identificadores."""
    long = copy.deepcopy(master)
    total = master["media"]["duration"]
    turns = int(7200 // total) + 1
    for track in long["tracks"].values():
        track["words"] = [{**w, "word_id": f"{w['word_id']}-{n}", "t_ini": w["t_ini"] + n * total, "t_fin": w["t_fin"] + n * total}
                          for n in range(turns) for w in track["words"]]
    rows = long["conversation"]["utterances"]
    long["conversation"]["utterances"] = [
        {**u, "utterance_id": f"{u['utterance_id']}-{n}", "t_ini": u["t_ini"] + n * total, "t_fin": u["t_fin"] + n * total,
         "word_ids": [f"{w}-{n}" for w in u.get("word_ids", [])]} for n in range(turns) for u in rows]
    long["media"] = {**long["media"], "duration": total * turns}
    return long

# ---------------------------------------------------------------- con el encargo a medias ----
def seguir(s):
    """Continúa hasta el final. Contesta si la app vuelve a preguntar quién sale en cada cámara."""
    s.toca("resume")
    s.hasta(lambda: s.d.working, 30, "el encargo en marcha")

    def each():
        if s.w.flow.question and not s.w.flow.window and s.w.angles.available:
            s.w.flow.answer_cameras(reparto(s))

    s.acaba(each=each)
    bien(s)


def parado(s, ready, what):
    s.hasta(lambda: ready() and s.d._free(), 300, what)
    s.d.pause()
    s.hasta(lambda: not s.d.turning and s.d._free(), 30, "todo parado")
    s.gira(0.6)


def deshecho(s):
    """Deshacer lo del agente reabre lo que había aprobado, y lo que hace después también se puede deshacer."""
    s.abrir_listo()
    s.encargar()
    parado(s, lambda: s.w.trims["cuts"], "los cortes aplicados")
    s.responde("askokcancel", True)
    s.toca("undo")
    s.gira(0.3)
    s.igual((s.w.trims["cuts"], list(s.doc["gates"])), ([], ["preparar"]), "Cortes y puertas al deshacer")
    seguir(s)
    s.gira(0.6)
    s.igual(s.d.stuck, "", "Por qué no se puede volver a deshacer")
    s.cerrar()


def version(s):
    """Otra versión del proyecto, de antes de repartir las cámaras: el encargo se para y empieza desde lo que hay en ella."""
    s.abrir_listo()
    s.encargar()
    parado(s, lambda: "cortes" in s.doc["gates"], "los cortes aprobados")
    projects = s.w.projects
    projects.open(projects.current.versions()[0], version=True)
    s.listo(lambda: s.w.codex.ready() and not projects.pending, 90, "la otra versión abierta")
    s.gira(1.5)
    s.igual((s.doc["status"], s.doc["why"], list(s.doc["gates"])),
            ("pausado", "Se abrió otra versión del episodio.", ["preparar"]), "El encargo en la otra versión")
    seguir(s)
    s.cerrar()


def cambio(s):
    """Cambiar de proyecto para el trabajo del agente. Al volver no se repite nada hasta continuar."""
    s.abrir_listo()
    projects, first, other = s.w.projects, s.w.projects.current.file, s.work / "Otro"
    shutil.rmtree(other, ignore_errors=True)
    s.encargar()

    def ready():
        s.fake.delay = 3 if s.doc["gates"] else 0
        return s.trabaja("propuesta") and "podcast" in s.consultas()

    s.hasta(ready, 200, "la propuesta en marcha")
    s.responde("askokcancel", True)
    projects.new(str(other))
    s.hasta(lambda: projects.current.root.name == "Otro", 60, "el otro proyecto")
    s.fake.delay = 0
    s.gira(1.5)
    s.igual((s.d.doc, s.d._awake, s.d.turning), (None, None, False), "Lo que queda del encargo en el otro proyecto")
    projects.open(first)
    s.listo(lambda: s.w.info and s.w.codex.ready() and s.d.doc, 90, "el primero abierto otra vez")
    s.gira(1)
    s.igual((s.doc["status"], s.consultas().count("podcast")), ("pausado", 1), "El encargo al volver")
    seguir(s)
    s.cerrar()


PARTS = {  # nombre: (sesiones, la copia de la que parte, la copia que deja)
    "claude": ((claude,), None, None),
    "codex": ((codex,), None, None),
    "base": ((base,), None, "preparado"),
    "vago": ((vago,), "preparado", None),
    "mentiroso": ((mentiroso,), "preparado", None),
    "terco": ((terco,), "preparado", None),
    "mudo": ((mudo,), "preparado", None),
    "repetidor": ((repetidor,), "preparado", None),
    "moribundo": ((moribundo,), "preparado", None),
    "obediente": ((obediente,), "preparado", None),
    "externo": ((externo,), "preparado", None),
    "cierres": ((en_whisper, en_analisis, en_propuesta, en_shorts, en_exportacion, tras_cierres), None, None),
    "persona": ((persona,), "preparado", None),
    "ajeno": ((ajeno,), "preparado", None),
    "limites": ((limites,), "preparado", None),
    "cuenta": ((cuenta,), "preparado", None),
    "dudosas": ((dudosas,), None, None),
    "una_camara": ((una_camara,), None, None),
    "sin_camara": ((sin_camara,), "preparado", None),
    "exigencia": ((exigencia,), "preparado", None),
    "despues": ((despues, despues_reabrir), "preparado", None),
    "aplicado": ((aplicado, aplicado_seguir), "preparado", None),
    "deshecho": ((deshecho,), "preparado", None),
    "version": ((version,), "preparado", None),
    "cambio": ((cambio,), "preparado", None),
    "tiempos": ((tiempos,), "preparado", None),
}


def main():
    """El mismo ensayo del episodio con estas partes: cada sesión en su proceso y lo que deja a la siguiente."""
    ensayo.__file__, ensayo.__doc__ = __file__, __doc__
    ensayo.Sesion, ensayo.PARTS, ensayo.MADE_BY = Sesion, PARTS, {"preparado": "base"}
    ensayo.SESSIONS = {fn.__name__: fn for sessions, *_ in PARTS.values() for fn in sessions}
    return ensayo.main()


if __name__ == "__main__":
    sys.exit(main())
