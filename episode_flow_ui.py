"""«Preparar episodio»: la franja bajo la barra del proyecto y lo que une cada paso con la app.

`Flow` hace cada acción en el hilo de Tk, sin abrir diálogos: devuelve el estado o lanza ValueError con lo
que hay que hacer. `prepare` y los botones son los que preguntan y avisan. Los trabajos son los de siempre
y van por `w._background`. Todos los pasos acaban en `_emit`, que guarda y anuncia un solo `flow:finished`.
"""

from __future__ import annotations

import copy
import gc
import sys
import threading
import time
import uuid
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

import ai_agents
import app_paths
import editorial_pipeline
import episode_flow as flow
import media_sequence as seq
from agent_process import LoginRequired
from editorial_io import atomic_write_json, digest_json, read_json
from editorial_trims import identity
from inspector.components import button, enabled, grid_when, menu, note
from inspector.theme import ACCENT, ACCENT_HOVER, ERROR, MUTED, SUCCESS, SURFACE, TEXT, WARNING
from toolbar_ui import Tooltip

DOING = {
    "import": "Importando y sincronizando los archivos", "sync": "Sincronizando micros y cámaras",
    "voices": "Preparando las voces", "transcript": "Transcribiendo", "pauses": "Midiendo las pausas",
    "cameras": "Mirando quién sale en cada cámara", "review": "Preparando la revisión",
}
SETTLE = 60.0  # s. Lo que se espera a que se abra la sesión cuando ya no hay nada trabajando.
NOTICE = 6.0  # s. Lo que dura en la franja la respuesta a un botón que no pudo hacer su trabajo.


def lasting(seconds):
    minutes = int(seconds) // 60
    if not minutes:
        return f"{int(seconds)} s"
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def count(n, one, many):
    return f"{n} {one if n == 1 else many}"


class Flow:
    def __init__(self, workspace):
        self.w = workspace
        self.doc = self.path = None
        self.running = self.stopping = False
        self.job = None  # Identificador del trabajo en marcha. Lo que llega con otro es de antes.
        self.account = None  # Lo mismo para la consulta a la cuenta, que no ocupa la app: puede haber otro trabajo.
        self.ended = set()  # Pasos terminados en esta marcha.
        self.keys = {}  # Con qué se lanzó el trabajo, por si algo cambia mientras tanto.
        self.fraction, self.detail, self.since = None, "", 0.0
        self.analysis = None  # (transcripción, medición de pausas)
        self.window = None  # Pregunta de las cámaras.
        self.signing = None  # Acceso a la cuenta pendiente de aprobar en el navegador.
        self.then = None  # Lo que espera a que el flujo se detenga.
        self.opening = False  # Hay una transcripción nueva y la app aún enseña la anterior.
        self._timer = self._clock = self._idle = None
        self._speech = self._pauses = (None, None)
        self.strip = Strip(self, workspace.f)
        workspace.sources.on_ready = self.imported
        workspace.listeners["flow"] = self.event

    # ---- proyecto ----
    def load(self):
        """Lee hasta dónde se llegó en el proyecto abierto. No continúa solo."""
        project = self.w.projects.current
        if project is None:
            return
        self.path = project.root / "AI" / flow.FILE
        try:
            self.doc = flow.load(self.path)
        except (OSError, ValueError) as error:
            self.doc = None  # Lo hecho se reconoce por sus resultados, no por este archivo.
            self.w._append_log(f"Preparar episodio · {error}")
        self._tick()

    def reset(self):
        """Otro proyecto. Lo que estuviera en marcha queda anotado en el suyo para continuarlo."""
        self._interrupt()
        self.doc = self.path = self.analysis = self.then = None
        self.strip.refresh()

    def close(self):
        """La app se cierra. El paso a medias queda guardado como detenido."""
        self._interrupt()

    def _interrupt(self):
        for timer in (self._timer, self._clock):
            if timer:
                self.w.f.after_cancel(timer)
        self._timer = self._clock = None
        self._hang_up()
        if self.running:
            self.running = self.stopping = False
            self._emit(flow.close(self.doc, flow.running(self.doc) or flow.missing(self.doc), "cancelled"))
        self.job = None
        self._close_question()

    def look(self):
        """El proyecto puede enseñar otra sesión: otra versión, otras pistas. Lo que no está en ella vuelve a faltar."""
        if self.doc is None or self.running:
            return
        if flow.compare(self.doc, self._fact):
            self._save()
        self._tick()

    def _save(self):
        try:
            flow.save(self.path, self.doc)
        except OSError as error:
            self.w._append_log(f"No se pudo guardar el estado de «Preparar episodio» · {error}")

    def _emit(self, result):
        """El único final de un paso: hecho, detenido o fallido."""
        self._save()
        if result["state"] == "done":
            self.ended.add(result["step"])
        project = self.w.projects.current
        self.w.events.put({"tipo": "flow:finished", **result, "project": str(project.root) if project else None})
        self.strip.refresh()

    # ---- acciones, sin diálogos ----
    def start(self, files=None, options=None):
        """Prepara el episodio desde lo que falte. `options`: `pace`, `ai` y `target_seconds`.

        Sin `files` trabaja con las pistas que ya hay. Los archivos de un intento a medias los retoma `resume`. Quien
        eligió seguir sin IA continúa sin ella hasta que lo cambie aquí o con `use_ai`."""
        files = [str(Path(f).expanduser().resolve()) for f in files or ()]
        lost = next((f for f in files if not Path(f).is_file()), None)
        if lost:
            raise ValueError(f"No se encuentra {Path(lost).name}. Elige los archivos otra vez.")
        if not files and not self.w.info and not (self.doc and self.doc["files"]):
            raise ValueError("Elige los micros y las cámaras del episodio.")
        return self._go(files if files or self.w.info else None, options)

    def resume(self):
        """Continúa un flujo que se quedó a medias, también tras cerrar la app."""
        if self.doc is None:
            raise ValueError("Este proyecto no tiene nada a medias. Pulsa «Preparar episodio».")
        return self._go()

    def retry(self):
        """Repite el paso que falló. Los anteriores se conservan."""
        if self.doc is None or not self.doc["error"]:
            raise ValueError("No hay ningún paso que repetir.")
        return self._go()

    def cancel(self):
        """Detiene el paso en marcha. Lo terminado se conserva y se puede continuar."""
        if not self.running:
            raise ValueError("No hay nada en marcha.")
        self.stopping = True
        if self.job and self.w.processing:
            self.w.activity.request_cancel()  # El trabajo avisa cuando ha parado de verdad.
            self.strip.refresh()
        else:
            self._stop("cancelled")
        return self.snapshot()

    def skip_ai(self):
        """Sigue sin pedir la propuesta de cortes. La transcripción no sale del Mac."""
        if self.doc is None or self.doc["finished_at"]:
            raise ValueError("No hay ninguna propuesta pendiente.")
        self.doc["options"]["ai"] = False
        if not self.running:
            return self._go()
        self._save()
        if flow.running(self.doc) == "proposal":
            if self.job and self.w.codex.busy:
                self.w.activity.request_cancel()
            else:
                self._again()
        self.strip.refresh()
        return self.snapshot()

    def use_ai(self):
        """Pide la propuesta que se dejó sin hacer. La transcripción se envía a la cuenta elegida en Podcast."""
        return self.start(options={"ai": True})

    def connect(self):
        """Abre el acceso a la cuenta en el navegador y, al aprobarlo, repite la propuesta."""
        state = self._go()
        if self.account:
            self._account(self._chosen()[0], sign_in=True)
            state = self.snapshot()
        return state

    def set_pace(self, name):
        """Ritmo de las pausas: `calm`, `balanced`, `lively` o `none`. Se recuerda para el próximo episodio."""
        name = next((key for key, label in flow.PACES.items() if name in (key, label)), name)
        flow.options({"pace": name})
        if self.paced:
            raise ValueError("Espera a que el episodio esté listo para cambiar el ritmo.")
        try:
            atomic_write_json(self._memory, {"pace": name})
        except OSError as error:
            self.w._append_log(f"No se pudo recordar el ritmo · {error}")
        if self.doc:
            self.doc["options"]["pace"] = name
            if name != "none" and self.analysis and self.analysis[0] is self.w.voices.master:
                import pause_analysis

                analysis = pause_analysis.retime(self.analysis[1], name)
                pause_analysis.save(self._pauses_file(), analysis)
                self.analysis = self.analysis[0], analysis
            if self.doc["steps"]["proposal"]["key"] and self.w.codex.ready():
                flow.changed(self.doc, "proposal", self._proposal_key())
            self._save()
        self._tick()
        return self.snapshot()

    def answer_cameras(self, answer):
        """[[id de voz…]…], una lista por cámara. None deja la pregunta para más tarde."""
        w = self.w
        if answer is not None:
            if not w.angles.available:
                raise ValueError("Hacen falta dos cámaras y las voces ya transcritas.")
            known = {row["id"] for row in w.angles.voices}
            if (not isinstance(answer, (list, tuple)) or len(answer) != len(w.angles.cameras)
                    or not all(isinstance(row, (list, tuple)) and known.issuperset(row) for row in answer)):
                raise ValueError("Indica qué voces salen en cada cámara, en el orden de las cámaras.")
            if not any(answer):
                raise ValueError("Marca al menos una persona.")
            self._assign([list(row) for row in answer])
            w.pipeline_title.configure(text="Cámaras asignadas")
            if self.doc:
                self.doc["question"] = None
                if flow.running(self.doc) != "cameras":
                    self._emit(flow.close(self.doc, "cameras", "done", key=self._cameras_key()))
        self.strip.refresh()
        return self.snapshot()

    def dismiss(self):
        """Quita la franja. No borra nada."""
        if self.running:
            raise ValueError("Cancela antes de ocultar la franja.")
        if self.doc:
            self.doc["seen"] = True
            self._save()
        self.strip.refresh()

    def leave(self, then):
        """Detiene el flujo y llama a `then` cuando ya no queda ningún trabajo con este proyecto."""
        if not self.running:  # Terminó mientras se preguntaba.
            then()
            return
        self.then = then
        self.cancel()

    # ---- lectura ----
    @property
    def state(self):
        """Un dict simple: en qué está el flujo y cómo va cada paso."""
        return dict(flow.summary(self.doc), running=self.running)

    def snapshot(self):
        """Todo lo que hace falta para seguir el flujo desde fuera, en JSON puro."""
        found = self.state
        error = found["error"]
        return {**found, "progress": self.fraction if self.running else None,
                "seconds": round(time.monotonic() - self.since) if self.running else None,
                "detail": self.detail if self.running else "",
                "pending": {"cameras": bool(self.question),
                            "account": bool(error and error["state"] == "waiting"), "review": self.count},
                "outsiders": copy.deepcopy(self.outsiders)}

    @property
    def outsiders(self):
        return ((self.doc or {}).get("import") or {}).get("outsiders") or []

    @property
    def count(self):
        """Cuántas cosas hay por revisar, cuando el episodio ya está listo y abierto."""
        return self.w.review_list.count if self.doc and self.doc["finished_at"] and self.w.codex.ready() else 0

    @property
    def assigned(self):
        """Ya se sabe quién sale en alguna cámara. Lo decidido a mano manda sobre lo que se deduzca."""
        document = self.w.angles.doc
        return bool(document and any(document["cameras"]))

    @property
    def question(self):
        """La pregunta de las cámaras, mientras nadie las haya asignado."""
        return self.doc["question"] if self.doc and not self.assigned else None

    @property
    def cuts(self):
        """Los cortes de la IA que hay en el proyecto: `read`, `unread` si nadie leyó su continuidad, o None."""
        review = self.w.codex.review
        if review.pending and review.current["status"] in ("pending", "warning", "approved"):
            return "read"
        if review.pending and review.current["status"] in ("failed", "checking") and review.current.get("document"):
            return "unread"
        return "read" if any(cut.get("codex") for cut in (self.w.trims or {}).get("cuts", ())) else None

    @property
    def without_ai(self):
        """Se terminó sin la IA y todavía le queda algo que hacer."""
        doc = self.doc
        return bool(doc and doc["finished_at"] and doc["steps"]["proposal"]["state"] == "skipped"
                    and self.w.codex.ready() and self.cuts != "read")

    @property
    def paced(self):
        """La propuesta de esta marcha ya se pidió con un ritmo. Otro la pediría de nuevo sin que nadie lo decida."""
        return bool(self.doc) and flow.running(self.doc) in ("proposal", "cameras", "review")

    @property
    def outpaced(self):
        """La propuesta se pidió con otro ritmo o con otras palabras."""
        key = self.doc["steps"]["proposal"]["key"]
        return bool(key and flow.missing(self.doc) == "proposal" and self.w.codex.ready()
                    and key != self._proposal_key())

    # ---- marcha ----
    def _go(self, files=None, options=None):
        w = self.w
        if self.running:
            raise ValueError("El episodio ya se está preparando.")
        if w.projects.current is None:
            raise ValueError("Crea o abre un proyecto antes de preparar el episodio.")
        if w.timing.busy() or w.codex.busy or w.projects.pending:
            raise ValueError("Espera a que termine la operación actual.")
        doc = flow.begin(copy.deepcopy(self.doc) if self.doc else flow.new(self.pace), files, options,
                         media=self._media_key() if w.info else None)
        try:
            flow.save(self.path, doc)
        except OSError as error:
            raise ValueError(f"No se puede escribir en la carpeta del proyecto · {error}") from error
        w.cancel.clear()  # El aviso de una cancelación anterior no vale para lo que empieza ahora.
        self.doc, self.running, self.stopping, self.opening = doc, True, False, False
        self.fraction, self.detail, self.since, self._idle = None, "", time.monotonic(), None
        self.ended = set()
        self._tick()
        self._next()
        return self.snapshot()

    def _busy(self):
        """Hay un trabajo en marcha o la sesión todavía se está abriendo."""
        w = self.w
        if w.timing.busy() or w.codex.busy or w.projects.pending:
            self._idle = None
            return True
        if not self.opening and (w._master_path() is None or w.codex.ready()):
            return False
        self._idle = self._idle or time.monotonic()
        if time.monotonic() - self._idle > SETTLE:
            raise ValueError("No se pudo abrir la transcripción. Mira el Registro y vuelve a abrir el proyecto.")
        return True

    def _next(self):
        """Espera a que no quede nada en marcha y sigue por el primer paso que falte."""
        self._timer = None
        if self.stopping:
            self._stop("cancelled")
        elif self.running:
            self._guard(self._advance)

    def _advance(self):
        if self._busy():
            self._timer = self.w.f.after(100, self._next)
            return
        self._idle = None
        step = flow.following(self.doc, self._fact)
        gone = step in self.ended and self._fact(step).gone
        self._begin(step)
        if gone:  # Repetirlo daría lo mismo, sin fin y quizá gastando uso de la IA.
            raise ValueError("Su resultado no aparece en el proyecto. Mira el Registro.")
        getattr(self, "_do_" + step)()

    def _begin(self, step):
        flow.start(self.doc, step)
        self.fraction, self.detail, self.since = None, "", time.monotonic()
        self._save()
        self.strip.refresh()

    def _guard(self, action, *args):
        """El bucle de eventos de la app no sobrevive a una excepción. Aquí es un paso fallido."""
        try:
            action(*args)
        except Exception as error:
            message = str(error)
            if not isinstance(error, (OSError, ValueError)):
                self.w.f._root().report_callback_exception(*sys.exc_info())
                message = f"Error inesperado de la app ({type(error).__name__}: {error})"
            if self.running:
                self._stop("failed", message or type(error).__name__)

    def _launched(self):
        self.job = uuid.uuid4().hex
        return self.job

    def _finished(self, step, key, text=""):
        """Un trabajo ha terminado bien. Si alguien pulsó Cancelar mientras tanto, no se empieza otro."""
        self.stopping = self.stopping or self.w.cancel.is_set()
        self.job = self.fraction = None
        self._emit(flow.close(self.doc, step, "done", key=key, note=text))
        self._next()

    def _again(self):
        """Vuelve a mirar qué falta sin dar este paso por terminado."""
        self.job = self.fraction = None
        self._hang_up()
        self.doc["steps"][flow.running(self.doc)]["state"] = "pending"
        self._next()

    def _failed(self, message):
        cancelled = self.stopping or self.w.cancel.is_set()
        self._stop("cancelled" if cancelled else "failed", "" if cancelled else message)

    def _stop(self, state, message=""):
        self.running = self.stopping = False
        self.job = None
        self._hang_up()
        self._emit(flow.close(self.doc, flow.running(self.doc) or flow.missing(self.doc), state, message=message))
        if self.then:
            self._leave()

    def _leave(self):
        self._timer = None
        if self.w.timing.busy() or self.w.codex.busy:
            self._timer = self.w.f.after(50, self._leave)
            return
        then, self.then = self.then, None
        then()

    # ---- qué hay en el proyecto ----
    def _fact(self, step):
        return getattr(self, "_fact_" + step)()

    def _fact_import(self):
        w, doc = self.w, self.doc
        here = self._media_key() if w.info else None
        if doc["files"] and here != doc["media"]:
            doc["files"] = []
            w._append_log("Las pistas han cambiado desde que elegiste los archivos. Se sigue con las que hay.")
        if w.sources.cameras.available:  # Con el episodio transcrito, lo que ya está no se importa otra vez.
            known = {row["path"] for row in seq.tracks(w.info)}
            doc["files"] = [f for f in doc["files"] if f not in known]
        if doc["files"] or not w.info:
            return flow.Fact(gone=not w.info)
        return flow.Fact(here, valid=True)

    def _fact_sync(self):
        w = self.w
        rows = seq.tracks(w.info)
        if len({row["path"] for row in rows}) < 2:
            return flow.Fact(skip="Un solo archivo")
        # Una pista movida a mano o por «Sincronizar» ya tiene quien decidió su sitio.
        valid = w.sources.cameras.available
        placed = "program" in w.info.get("sequence", {}) or any(seq.timing(row) != (0, 1) for row in rows)
        return flow.Fact(self._media_key(), valid=valid, found=placed, gone=not (valid or placed))

    def _fact_voices(self):
        fact = self._spoken(self._voices_key())
        # Preparadas y a falta de transcribir, solo están en el trabajo guardado de la sesión.
        return fact._replace(gone=fact.gone and not editorial_pipeline.completed_work(self.w._session_dir()))

    def _fact_transcript(self):
        return self._spoken(self._transcript_key())

    def _spoken(self, key):
        w = self.w
        master = w.layers.store.master if w._master_path() and w.layers.store else {}
        ready = {track["stream_index"] for track in master.get("tracks", {}).values()}
        wanted = {track["stream_index"] for track in w._selected_tracks()}
        valid, found = bool(master.get("derivation")), bool(ready) and wanted <= ready
        return flow.Fact(key, valid=valid, found=found, gone=not (valid or found))

    def _fact_pauses(self):
        if self.doc["options"]["pace"] == "none":
            return flow.Fact(skip=flow.PACES["none"])
        return flow.Fact(self._pauses_key())  # Si la medición no está en la sesión, la hace la propuesta.

    def _fact_proposal(self):
        if not self.doc["options"]["ai"]:
            return flow.Fact(skip="Sin IA")
        # Una propuesta descartada sigue en el archivo de la sesión y no se vuelve a pedir.
        gone = not self.cuts and not self.w.codex.archive().list_recent()
        return flow.Fact(self._proposal_key(), found=self.cuts == "read", gone=gone)

    def _fact_cameras(self):
        angles, question = self.w.angles, self.doc["question"]
        if not angles.available:
            return flow.Fact(skip="Una sola cámara")
        key = self._cameras_key()
        if self.assigned:
            self.doc["question"] = None
            return flow.Fact(key, valid=True)
        if question and question["key"] == key:
            return flow.Fact(skip="Falta decir quién sale en cada una", state="waiting")
        self.doc["question"] = None  # Era sobre otras cámaras u otras voces.
        return flow.Fact(key, gone=angles.doc is None)

    def _fact_review(self):
        return flow.Fact()

    def _print(self, path):
        return identity(self.w.info["_sources"][path][1]) if "_sources" in self.w.info else identity(self.w.fingerprint)

    def _media_key(self):
        return flow.media_key([self._print(path), stream] for path, stream in {
            (row["path"], row["stream"] if row["kind"] == "audio" else -1) for row in seq.tracks(self.w.info)})

    def _voices_key(self):
        w, rows = self.w, []
        for track in w._selected_tracks():
            sound = w.info["pistas"][track["stream_index"]]
            path = sound.get("source_path") or w.info["path"]
            rows.append((self._print(path), sound.get("source_index", sound["idx"]), *seq.timing(sound), track))
        return flow.voices_key(rows, w.mics.embeddings)

    def _transcript_key(self):
        return digest_json([self._voices_key(), self.w._run_options()])

    def _pauses_key(self):
        import pause_analysis

        master = self.w.voices.master
        if self._pauses[0] is not master:
            self._pauses = master, pause_analysis.fingerprint(master)
        return self._pauses[1]

    def _proposal_key(self):
        import codex_podcast

        store = self.w.layers.store
        if self._speech[0] is not store:
            self._speech = store, codex_podcast.speech(store.master)
        return digest_json([self._speech[1], self.doc["options"]["pace"]])

    def _cameras_key(self):
        w = self.w
        files = [[self._print(part["path"]) for part in camera["parts"]] for camera in w.angles.cameras]
        return digest_json([files, [row["id"] for row in w.angles.voices]])

    # ---- importar y sincronizar ----
    def _do_import(self):
        if not self.doc["files"]:
            raise ValueError("Elige los micros y las cámaras del episodio.")
        lost = next((f for f in self.doc["files"] if not Path(f).is_file()), None)
        if lost:
            raise ValueError(f"No se encuentra {Path(lost).name}. Conecta su disco o elige los archivos otra vez.")
        self._gather(self.doc["files"])

    def _do_sync(self):
        self._gather(())

    def _gather(self, files):
        self.w.projects.keep()
        self._launched()
        if not self.w.sources.import_episode(files):
            raise ValueError(self.w.editor.lbl_status.cget("text") or "No se pudo empezar la importación.")

    def imported(self, state):
        """Final de cualquier importación, también al abrir un proyecto o una versión."""
        if state.get("lost"):
            self.w._append_log("No se pudo leer y se queda en la versión anterior: " + ", ".join(state["lost"]) + ".")
        if self.job and state.get("operation") in ("episode", "cameras"):
            self._guard(self._gathered, state)
        elif not self.w._master_path():  # Con transcripción se mira cuando haya terminado de abrirse.
            self._guard(self.look)

    def _gathered(self, state):
        self.doc.update({"files": [], "import": {k: copy.deepcopy(state[k]) for k in flow.SUMMARY if k in state}})
        key, apart = self._media_key(), len(self.outsiders)
        if flow.running(self.doc) == "import":
            self._emit(flow.close(self.doc, "import", "done", key=key))
        self._finished("sync", key, count(apart, "archivo apartado", "archivos apartados") if apart else "")

    # ---- transcribir ----
    def _do_transcript(self):
        self.keys = {"voices": self._voices_key(), "transcript": self._transcript_key()}
        self._launched()
        self.w.process()

    _do_voices = _do_transcript

    def _worked(self, event):
        """El pipeline dice qué hace. Las voces terminan cuando empieza la primera transcripción."""
        if flow.running(self.doc) == "voices" and flow.stage(event.get("step", "")) == "transcript":
            self._emit(flow.close(self.doc, "voices", "done", key=self.keys["voices"]))
            self._begin("transcript")
        if event.get("status") == "running":
            self.detail = event.get("label") or ""
            self.strip.refresh()

    def _transcribed(self):
        if self.doc is None:
            return
        self.opening = True
        if self.job:
            if flow.running(self.doc) == "voices":
                self._emit(flow.close(self.doc, "voices", "done", key=self.keys["voices"]))
            self._finished("transcript", self.keys["transcript"])
            return
        # «Procesar pistas» también cuenta como hecho, y da por buenas las pistas y su sitio.
        media = self._media_key()
        keys = {"import": media, "sync": media, "voices": self._voices_key(), "transcript": self._transcript_key()}
        if self.doc["error"] and self.doc["error"]["step"] in keys:
            flow.forget_error(self.doc)
        for step, key in keys.items():
            self.doc["steps"][step].update(state="done", key=key, note="")
        self._save()
        self.strip.refresh()

    # ---- pausas ----
    def _pauses_file(self):
        return self.w.layers.store.root / "views" / "pauses.json"

    def _do_pauses(self):
        self.keys = {"pauses": self._pauses_key()}
        self._measure()

    def _measure(self):
        w, job, path = self.w, self._launched(), self._pauses_file()
        master, pace = w.voices.master, self.doc["options"]["pace"]
        source, master_path = w.info["path"], w._master_path()

        def log(text):
            w.events.put({"tipo": "log", "message": text})

        def work():
            import jobs
            import pause_analysis

            cancel, analysis = w.cancel, pause_analysis.load(path, master)
            if analysis is None:
                audio = {tid: path.parent.parent / "tracks" / tid / "audio.flac" for tid in master["tracks"]}
                if master.get("derivation") or master.get("retimed_from"):
                    from editorial_projects import ensure_track_audio

                    audio = ensure_track_audio(master_path, source, cancel=cancel)
                with jobs.heavy(log, cancel):
                    analysis = pause_analysis.measure(
                        master, audio, pace=pace, cancel=cancel, log=log,
                        progress=lambda part: w.events.put({"tipo": "overall", "fraction": part}))
            elif analysis["pace"] != pace:
                analysis = pause_analysis.retime(analysis, pace)
            if cancel.is_set():
                raise InterruptedError("Medición cancelada.")
            pause_analysis.save(path, analysis)
            w.events.put({"tipo": "flow:pauses", "id": job, "master": master, "analysis": analysis})

        gc.collect()  # Los tipos de letra de Tk se liberan aquí y no en el trabajador.
        w._background(work, label="silence")
        w.pipeline_title.configure(text="Midiendo pausas…")

    def _measured(self, event):
        analysis, pace = event["analysis"], self.doc["options"]["pace"]
        if pace not in ("none", analysis["pace"]):  # Se cambió mientras se medía.
            import pause_analysis

            analysis = pause_analysis.retime(analysis, pace)
            pause_analysis.save(self._pauses_file(), analysis)
        self.analysis = event["master"], analysis
        if flow.running(self.doc) == "pauses":
            self._finished("pauses", self.keys["pauses"], count(len(analysis["pauses"]), "pausa", "pausas"))
        else:  # La propuesta necesitaba la medición guardada y ya la tiene.
            self._again()

    # ---- propuesta ----
    def _chosen(self):
        """(agente, modelo, razonamiento, preferencias) de Podcast, esté su ventana abierta o no."""
        import codex_ui

        w, studio = self.w, self.w.codex
        store = w.layers.store
        if studio.win and studio.store is store:
            agent, prefs = studio.agent, studio.prefs
            if studio.catalog:
                return agent, studio.model.get(), studio.effort.get(), prefs
        else:
            prefs = codex_ui.load(codex_ui.settings(store), {})
            prefs = codex_ui.load(w.projects.current.root / "AI" / (codex_ui.chat_origin(store) + ".json"), prefs)
            agent = ai_agents.known(prefs.get("agent"))
        saved = prefs if agent == ai_agents.DEFAULT else prefs.get("agents", {}).get(agent, {})
        return agent, saved.get("model"), saved.get("effort"), prefs

    @property
    def agent(self):
        """Quién recibirá la transcripción. Antes de transcribir, el agente de siempre."""
        try:
            return self._chosen()[0] if self.w.codex.ready() else ai_agents.DEFAULT
        except (OSError, ValueError):
            return ai_agents.DEFAULT

    def _do_proposal(self):
        w, pace = self.w, self.doc["options"]["pace"]
        agent, model, effort, prefs = self._chosen()
        catalog = w.codex.catalogs.get(agent)
        if not catalog:
            self._account(agent)
            return
        model, effort = flow.choice(catalog, model, effort)
        if pace != "none" and not (self.analysis and self.analysis[0] is w.voices.master):
            self._measure()
            return
        self.keys = {"proposal": self._proposal_key(), "agent": agent}
        job = self._launched()

        def done(draft, error):
            self._guard(self._proposed, job, draft, error)

        draft = w.codex.review.current
        if self.cuts == "unread" and draft["turn"]["options"].get("pauses", "none") == pace:
            w.codex.recheck(draft, done)  # Los cortes ya están pagados. Solo falta leer la continuidad.
            return
        options = {"editorial_pass": "General", "target_seconds": flow.target(
            float(w.layers.store.master["media"]["duration"]), self.doc["options"]["target_seconds"],
            w.trims.get("target_seconds"), prefs.get("target_seconds"))}
        if pace != "none":
            options["pauses"] = pace
        w.codex.propose(options, agent=agent, model=model, effort=effort,
                        pauses=self.analysis[1] if pace != "none" else None, on_done=done)

    def _account(self, agent, *, sign_in=False):
        """Pregunta a la cuenta qué modelos tiene. No gasta uso."""
        w = self.w
        job = self.account = uuid.uuid4().hex
        cancel = self.signing = threading.Event() if sign_in else None
        self.detail = "Aprueba el acceso en el navegador y vuelve aquí" if sign_in else ""

        def work():
            transport = ai_agents.TRANSPORTS[agent]
            try:
                if cancel:
                    transport.login(cancel)
                result = {"catalog": transport.models()}
            except Exception as error:
                result = {"error": str(error), "signed_out": isinstance(error, LoginRequired)}
            w.events.put({"tipo": "flow:models", "id": job, "agent": agent, **result})

        gc.collect()
        threading.Thread(target=work, daemon=True, name="flow-account").start()
        self.strip.refresh()

    def _hang_up(self):
        """Lo que responda la cuenta a partir de ahora ya no cuenta."""
        if self.signing:
            self.signing.set()
        self.signing = self.account = None

    def _connected(self, event):
        if event.get("catalog"):
            self.w.codex.catalogs[event["agent"]] = event["catalog"]
            self.w.codex.signed_out.discard(event["agent"])
            self._again()
        elif event.get("signed_out"):
            self._stop("waiting", self._signed_out(event["agent"]))
        else:  # Si algo se canceló mientras tanto, fue otro trabajo.
            self._stop("failed", event.get("error") or "La cuenta no ofrece ningún modelo.")

    @staticmethod
    def _signed_out(agent):
        return (f"{ai_agents.NAMES[agent]} no tiene la sesión iniciada. Conecta tu cuenta de "
                f"{ai_agents.ACCOUNTS[agent]} o sigue sin IA.")

    def _proposed(self, job, draft, error):
        if job != self.job:
            return
        agent = self.keys["agent"]
        if not self.doc["options"]["ai"] and not self.stopping:
            self._again()
        elif draft is not None and not error and draft["status"] not in ("invalid", "failed"):
            self._finished("proposal", self.keys["proposal"], draft.get("note") or "")
        elif draft is None and agent in self.w.codex.signed_out:
            self.w.codex.catalogs.pop(agent, None)
            self._stop("waiting", self._signed_out(agent))
        else:
            self._failed(error or (draft or {}).get("note") or "La IA no devolvió una propuesta.")

    # ---- cámaras ----
    def _do_cameras(self):
        w, job = self.w, self._launched()
        info, master = w.info, w.voices.master
        self.keys = {"cameras": self._cameras_key()}

        def log(text):
            w.events.put({"tipo": "log", "message": text})

        def work():
            import camera_people
            import jobs

            cancel = w.cancel
            with jobs.heavy(log, cancel):
                guess = camera_people.deduce(
                    info, master, cancel=cancel, log=log,
                    progress=lambda part: w.events.put({"tipo": "overall", "fraction": part}))
            w.events.put({"tipo": "flow:cameras", "id": job, "guess": guess})

        gc.collect()
        w._background(work, label="sync")  # Una etiqueta que se cancela arriba y deja poner el título.
        w.pipeline_title.configure(text="Mirando quién sale en cada cámara…")

    def _deduced(self, event):
        guess, assigned = event["guess"], self.assigned
        known = assigned or guess["sure"]
        self.w.pipeline_title.configure(text="Cámaras asignadas" if known else "Falta asignar las cámaras")
        if known:
            if not assigned:
                self._assign(guess["cameras"])
            self._finished("cameras", self.keys["cameras"], "Asignadas a mano" if assigned else guess["why"])
        else:
            self.stopping = self.stopping or self.w.cancel.is_set()
            self.doc["question"] = {"guess": guess, "key": self.keys["cameras"], "asked": False}
            self._again()

    def _assign(self, cameras):
        """Guarda quién sale en cada cámara y enciende el director. Se puede deshacer."""
        angles, pace = self.w.angles, (self.doc or {}).get("options", {}).get("pace")
        document = angles.ensure()
        document.update(cameras=cameras, active=True)
        if pace and pace != "none":
            document["pace"] = pace
        angles.change("quién sale en cada una", document)

    def ask(self):
        """Abre la pregunta pendiente de las cámaras."""
        question = self.question
        if not question or not self.w.angles.available:
            raise ValueError("No hay ninguna pregunta pendiente sobre las cámaras.")
        if question["key"] != self._cameras_key():
            raise ValueError("Han cambiado las cámaras o las voces. Pulsa «Preparar episodio» para mirarlas otra vez.")
        if self.window:
            self.window.lift()
            return
        from camera_people_ui import CameraQuestion

        question["asked"] = True
        self._save()
        self.window = CameraQuestion(self.w.f.winfo_toplevel(), self.w.info, self.w.angles.voices, question["guess"],
                                     self._answered)

    def _answered(self, answer):
        self.window = None
        self.press(lambda: self.answer_cameras(answer))

    def _close_question(self):
        if self.window:
            window, self.window = self.window, None
            window.destroy()

    def _answered_elsewhere(self):
        """Asignarlas en «Cámaras y voces» también responde la pregunta."""
        w = self.w
        if self.running or not self.doc["question"] or not self.assigned or w.timing.busy() or not w.codex.ready():
            return
        self._close_question()
        self.doc["question"] = None
        self._emit(flow.close(self.doc, "cameras", "done", key=self._cameras_key(), note="Asignadas a mano"))

    # ---- final ----
    def _do_review(self):
        self.w.review_list.refresh()
        self.running = False
        self._emit(flow.close(self.doc, "review", "done"))
        self.w.editor.status("Episodio listo para revisar.")
        if self.question and not self.question["asked"]:
            self.press(self.ask)

    # ---- eventos ----
    def event(self, event):
        """Los eventos `flow:`. Los de un trabajo anterior solo liberan la app."""
        kind = event["tipo"]
        if kind in ("flow:pauses", "flow:cameras"):
            self.w._background_done()
        if kind == "flow:models" and event["id"] == self.account:
            self._guard(self._connected, event)
        elif kind in ("flow:pauses", "flow:cameras") and event["id"] == self.job:
            self._guard(self._measured if kind == "flow:pauses" else self._deduced, event)

    def observe(self, event):
        """Lo que la app anuncia de sus trabajos. Sirve para seguir los que lanzó el flujo."""
        kind = event["tipo"]
        if kind == "ui_done":
            self._guard(self._transcribed)
        elif kind == "trims_loaded":
            self.opening = False
            self._guard(self.look)
        elif self.running and kind == "edits_load_failed":
            self._guard(self._stop, "failed", event["error"])
        elif not self.job:
            return
        elif kind == "overall":
            self.fraction = event.get("fraction")
        elif kind == "step":
            self._guard(self._worked, event)
        elif kind == "ui_error":
            self._guard(self._failed, event["error"])

    # ---- botones ----
    def press(self, action):
        """Un botón hace la acción y enseña lo que haya que corregir."""
        try:
            return action()
        except (OSError, ValueError) as error:
            self.w.editor.status(str(error))
            self.strip.say(str(error))

    def prepare(self):
        """El botón «Preparar episodio»: elige los archivos si hacen falta y empieza."""
        w, files = self.w, None
        if self.running:
            w.editor.status("El episodio ya se está preparando.")
            return
        if not w.info:
            if not w.projects.ready():
                return
            files = filedialog.askopenfilenames(
                parent=w.f.winfo_toplevel(), title="Elige todos los micros y las cámaras del episodio",
                filetypes=[("Medios", " ".join("*" + s for s in seq.SOUND + seq.PICTURE)), ("Todos", "*")])
            if not files or not w.projects.current and not w.projects.new():
                return
        self.press(lambda: self.start(files))

    def go_on(self):
        """El botón «Continuar». En una versión vacía no hay con qué seguir y pide los archivos."""
        if self.w.info or self.doc["files"]:
            self.resume()
        else:
            self.prepare()

    def show_outsiders(self):
        if not self.w.info:
            raise ValueError("Espera a que se abra el episodio.")
        self.w.sources.cameras.show({"sync": (), "outsiders": (), **self.doc["import"]})

    def explain(self):
        """Lo que hace el botón y quién recibe la transcripción, antes de pulsarlo."""
        if self.doc and not self.doc["options"]["ai"]:
            return ("Importa, sincroniza, transcribe y asigna las cámaras. Elegiste seguir sin IA, así que nada sale "
                    "del Mac.")
        return ("Importa, sincroniza, transcribe, propone los cortes y asigna las cámaras. "
                f"{self._privacy()} El audio y el video no salen del Mac. Nada se corta hasta que lo aceptes.")

    def _privacy(self):
        agent = self.agent
        return f"La transcripción se envía a {ai_agents.NAMES[agent]} con tu cuenta de {ai_agents.ACCOUNTS[agent]}."

    @property
    def _memory(self):
        return app_paths.STATE_DIR / "episode-flow.json"

    @property
    def pace(self):
        """El ritmo de este episodio o, si no tiene, el último que se eligió."""
        if self.doc:
            return self.doc["options"]["pace"]
        try:
            name = read_json(self._memory)["pace"]
            return name if name in flow.PACES else "balanced"
        except (OSError, ValueError, KeyError, TypeError):
            return "balanced"

    def _tick(self):
        """Mientras la franja se ve, el tiempo del paso y lo que queda por revisar se mantienen al día."""
        if self._clock:
            self.w.f.after_cancel(self._clock)
        self._clock = None
        self.strip.refresh()
        if self.doc and (self.running or not self.doc["seen"]):
            self._clock = self.w.f.after(1000, self._beat)

    def _beat(self):
        self._clock = None
        self._guard(self._answered_elsewhere)
        self._tick()

    def message(self):
        """(texto, color) de la franja: en qué está, qué ha pasado y qué se puede hacer."""
        doc, found = self.doc, flow.summary(self.doc)
        step, title, error = found["step"], flow.STEPS[found["step"] or "import"], found["error"]
        kept = "" if step == "import" else " Lo anterior se conserva."
        sends = f" {self._privacy()}" if step == "proposal" and doc["options"]["ai"] else ""
        if self.stopping:
            return "Deteniendo…", WARNING
        if self.running:
            if step == "proposal":
                text = f"{ai_agents.NAMES[self.agent]} propone los cortes"
            else:
                text = DOING[step]
            parts = [self.detail or text]
            if self.fraction is not None:
                parts.append(f"{self.fraction:.0%}".replace("%", " %"))
            parts.append(lasting(time.monotonic() - self.since))
            ahead = list(flow.STEPS).index(step) < list(flow.STEPS).index("proposal")
            # Otra transcripción pide otros cortes, aunque ya los hubiera.
            due = step in ("voices", "transcript") or doc["steps"]["proposal"]["state"] != "done"
            if ahead and due and doc["options"]["ai"]:
                sends = f" {self._privacy()}"
            return " · ".join(parts) + ("." + sends if sends else ""), TEXT
        if error and error["state"] == "cancelled":
            return " ".join(f"Detenido en «{title}». {error['message']}{kept}{sends}".split()), WARNING
        if error and error["state"] == "waiting":
            return error["message"] + sends, WARNING
        if error:
            return f"«{title}» no ha terminado · {error['message'].rstrip('.')}.{kept}{sends}", ERROR
        if not doc["finished_at"]:
            if self.outpaced:
                return f"El ritmo ahora es {flow.PACES[self.pace]}. Pide otra propuesta para usarlo.{sends}", WARNING
            return f"Falta «{title}».{kept}{sends}", MUTED
        left = self.count
        parts = [f"Listo para revisar · {count(left, 'cosa', 'cosas')}" if left else
                 "Todo revisado" if self.w.codex.ready() else "Listo para revisar"]
        if self.question:
            parts.append("Falta decir quién sale en cada cámara")
        if self.without_ai:
            said = self._privacy()
            parts.append("La IA no ha revisado la continuidad de los cortes propuestos" if self.cuts else
                         "Sin propuesta de cortes de la IA")
            parts.append(f"Si la pides, {said[0].lower()}{said[1:-1]}")
        return ". ".join(parts), WARNING if self.question else SUCCESS


class Strip:
    """Una línea bajo la barra del proyecto, o dos si no cabe. Sin nada que contar no ocupa sitio."""

    COLORS = {"done": SUCCESS, "running": TEXT, "waiting": WARNING, "failed": ERROR, "cancelled": WARNING}

    def __init__(self, owner, parent):
        self.flow = owner
        self.frame = frame = ctk.CTkFrame(parent, fg_color=SURFACE, corner_radius=6)
        frame.grid_columnconfigure(1, weight=1)
        steps = self.steps_row = ctk.CTkFrame(frame, fg_color="transparent")
        steps.grid(row=0, column=0, padx=(10, 12), pady=4)
        self.below = False  # El texto y el ritmo están en la segunda línea.
        self.steps, self.fonts = {}, [ctk.CTkFont(size=11, weight=w) for w in ("normal", "bold")]
        for i, (step, title) in enumerate(flow.STEPS.items()):
            label = self.steps[step] = ctk.CTkLabel(steps, text=title, height=20, text_color=MUTED, font=self.fonts[0])
            label.grid(row=0, column=i, padx=(0, 9))
            Tooltip(label, lambda s=step: self._about(s))
        self.text = note(frame, "")
        self.text.grid(row=0, column=1, sticky="ew", pady=4)
        self.pace = menu(frame, [f"Ritmo · {label}" for label in flow.PACES.values()], self._paced, width=172)
        self.pace.grid(row=0, column=2, padx=(8, 0), pady=4)
        Tooltip(self.pace, "Cuánto se acortan las pausas de la propuesta.")
        self.actions = {}
        for i, (name, title, action, primary, tip) in enumerate((
            ("outsiders", "Ver apartados", owner.show_outsiders, False, "Archivos que no se pudieron colocar y por qué."),
            ("cameras", "Elegir cámaras", owner.ask, False, "Di quién sale en cada cámara."),
            ("skip", "Seguir sin IA", owner.skip_ai, False,
             "La transcripción no sale del Mac. No habrá propuesta de cortes."),
            ("connect", "Conectar y reintentar", owner.connect, True, "Abre el acceso a tu cuenta en el navegador."),
            ("retry", "Reintentar", owner.retry, True, "Repite solo este paso."),
            ("resume", "Continuar", owner.go_on, True, "Sigue desde el primer paso que falta."),
            ("ai", "Pedir a la IA", owner.use_ai, False, "Pide la propuesta de cortes, o termina de revisarla."),
            ("review", "Revisar", lambda: owner.w.review_list.open(), True, "Abre la lista «Por revisar»."),
            ("cancel", "Cancelar", owner.cancel, False, "Detiene el paso. Lo terminado se conserva."),
            ("hide", "✕", owner.dismiss, False, "Quitar esta franja. No borra nada."),
        )):
            control = self.actions[name] = button(frame, title, lambda a=action: owner.press(a), tip=tip)
            if primary:
                control.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER)
            control.place_at = dict(row=0, column=3 + i, padx=(6, 0), pady=4)
        ctk.CTkFrame(frame, width=6, height=1, fg_color="transparent").grid(row=0, column=14)
        self._drawn = None  # Lo último que se pintó. Cada segundo se mira y casi nunca cambia.
        self._said = None  # (aviso, cómo estaba el flujo al darlo, hasta cuándo se ve)
        frame.bind("<Configure>", lambda _e: self._fit())

    def _about(self, step):
        doc = self.flow.doc
        row = doc["steps"][step] if doc else {"state": "pending", "note": ""}
        said = {"pending": "pendiente", "running": "en marcha", "waiting": "esperando", "done": "hecho",
                "skipped": "no hace falta", "failed": "no ha terminado", "cancelled": "detenido"}[row["state"]]
        return f"{flow.STEPS[step]} · {said}" + (f"\n{row['note']}" if row["note"] else "")

    def _paced(self, label):
        owner = self.flow
        owner.press(lambda: owner.set_pace(label.removeprefix("Ritmo · ")))
        self.pace.set("Ritmo · " + flow.PACES[owner.pace])

    def visible(self):
        """Qué botones tocan ahora."""
        owner, doc = self.flow, self.flow.doc
        error = doc["error"] or {}
        proposal = doc["steps"]["proposal"]["state"]
        ended = bool(doc["finished_at"])
        return {
            "outsiders": bool(owner.outsiders),
            "cameras": bool(owner.question) and not owner.running and not error,
            "skip": doc["options"]["ai"] and not ended and proposal not in flow.SETTLED
            and (owner.running or error.get("step") == "proposal"),
            "connect": error.get("state") == "waiting",
            "retry": error.get("state") == "failed",
            "resume": not owner.running and not ended and error.get("state") in (None, "cancelled"),
            "ai": owner.without_ai,
            "review": ended and owner.count > 0,
            "cancel": owner.running,
            "hide": not owner.running,
        }

    def refresh(self):
        owner, doc = self.flow, self.flow.doc
        shown = bool(doc and (owner.running or not doc["seen"]))
        look = None
        if shown:
            states = {step: row["state"] for step, row in doc["steps"].items()}
            if not owner.running and not doc["finished_at"]:
                states["review"] = "pending"
            if self._said and (self._said[1] != self._now() or time.monotonic() > self._said[2]):
                self._said = None
            message = (self._said[0], WARNING) if self._said else owner.message()
            look = message, states, owner.pace, self.visible(), owner.outpaced, owner.stopping
        fresh = look and look != self._drawn
        if fresh:
            self._draw(*look)
        self._drawn = look
        grid_when(self.frame, shown, row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        if fresh:
            self._fit()

    def _draw(self, message, states, pace, visible, again, stopping):
        self.text.configure(text=message[0], text_color=message[1])
        for step, label in self.steps.items():
            label.configure(text_color=self.COLORS.get(states[step], MUTED), font=self.fonts[states[step] == "running"])
        self.pace.set("Ritmo · " + flow.PACES[pace])
        enabled(self.pace, not self.flow.paced)
        for name, on in visible.items():
            grid_when(self.actions[name], on, **self.actions[name].place_at)
        self.actions["resume"].configure(text="Pedir otra propuesta" if again else "Continuar")
        enabled(self.actions["cancel"], not stopping)

    def _fit(self):
        """Si junto a los pasos y los botones el texto no cabe en dos renglones, baja a otra línea con el ritmo."""
        if self.frame.winfo_width() <= 1:  # Aún no se ha colocado.
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.frame)
        shown = [control for control in self.actions.values() if control.winfo_manager()]
        taken = self.steps_row.winfo_reqwidth() + self.pace.winfo_reqwidth() + (36 + 6 * len(shown)) * scale
        room = self.frame.winfo_width() - taken - sum(control.winfo_reqwidth() for control in shown)
        below = self.text.cget("font").measure(self.text.cget("text")) * scale > 1.7 * room
        if below == self.below:
            return
        self.below = below
        if below:
            self.text.grid(row=1, column=0, columnspan=15, padx=(10, 188), pady=(0, 4))
            self.pace.grid(row=1, column=1, columnspan=14, padx=(0, 6), pady=(0, 4), sticky="e")
        else:
            self.text.grid(row=0, column=1, columnspan=1, padx=0, pady=4)
            self.pace.grid(row=0, column=2, columnspan=1, padx=(8, 0), pady=4, sticky="")

    def _now(self):
        owner = self.flow
        return owner.running, owner.stopping, flow.summary(owner.doc)

    def say(self, text):
        """Un aviso de lo que se acaba de pulsar. Dura unos segundos o hasta que cambie el estado."""
        self._said = text, self._now(), time.monotonic() + NOTICE
        self.refresh()
