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
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

import ai_agents
import app_paths
import cameras_ui
import dialogs
import editorial_pipeline
import episode_flow as flow
import hardware
import media_sequence as seq
from agent_process import LoginRequired
from codex_ui import DOUBLE_CLICK
from editorial_io import atomic_write_json, digest_json, explain, read_json, track_id
from editorial_layers import clock
from editorial_trims import enabled_intervals, identity, removed_seconds
from inspector.components import button, enabled, grid_when, menu, note
from inspector.theme import ACCENT, ACCENT_HOVER, ERROR, MUTED, SUCCESS, SURFACE, TEXT, WARNING
from toolbar_ui import Tooltip

DOING = {
    "import": "Importando y sincronizando los archivos", "sync": "Sincronizando micros y cámaras",
    "voices": "Preparando las voces", "transcript": "Transcribiendo", "pauses": "Midiendo las pausas",
    "cameras": "Mirando quién sale en cada cámara", "review": "Preparando la revisión",
}
WORKS = {  # Lo que hace el pipeline, por el principio de su identificador. Sus nombres internos siguen en el Registro.
    "extract_": "Preparando el sonido de {}", "focus": "Separando las voces", "whisper_": "Transcribiendo {}",
    "transcribe_": "Transcribiendo {}", "align_": "Ajustando las palabras de {}", "verify": "Repasando las palabras",
    "diarize_": "Distinguiendo quién habla en {}", "prosody_": "Midiendo la intensidad de {}",
    "laughter_": "Buscando risas en {}", "master": "Guardando la transcripción", "chunk": "Guardando la transcripción",
}
SHORT = 24  # letras. El nombre de un micro que cabe entero en la franja.
SETTLE = 60.0  # s. Lo que se espera a que se abra la sesión cuando ya no hay nada trabajando.
READ = ("pending", "warning", "approved")  # Los estados de un borrador con la continuidad leída.
LOST = ("unplaced", "failed")  # Cómo cuenta la sincronía que no sabe dónde va un archivo.
ECHO = 0.1  # s. Con dos micros separados menos que esto, la misma voz aún no se oye dos veces.
NOTICE = 6.0  # s. Lo que dura en la franja la respuesta a un botón que no pudo hacer su trabajo.
APPROVE = "Aprueba el acceso en el navegador y vuelve aquí"


def lasting(seconds):
    minutes = int(seconds) // 60
    if not minutes:
        return f"{int(seconds)} s"
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def count(n, one, many):
    return f"{n} {one if n == 1 else many}"


def apart(outsiders):
    return count(len(outsiders), "archivo apartado", "archivos apartados") if outsiders else ""


def named(names):
    """«A», «B» y «C»."""
    *rest, last = [f"«{name}»" for name in names]
    return f"{', '.join(rest)} y {last}" if rest else last


def unplaced(names):
    """La sincronía no ha podido colocar esos micros. Qué puede hacer la persona."""
    one = len(names) == 1
    return (f"No se sabe dónde va{'' if one else 'n'} {named(names)}. Muéve{'lo' if one else 'los'} a su sitio en el "
            f"timeline o añade una cámara que {'lo' if one else 'los'} cubra. "
            f"Cuando {'esté' if one else 'estén'} bien, pulsa «Continuar».")


def drifted(entry):
    return f"El reloj de {entry['label']} se separa {f'{entry["drift"]:.2f}'.replace('.', ',')} s"


def silenced(entry):
    return f"{entry['label']} deja de oírse en {clock(round(entry['offset'] + entry['stops']))[:-2]}"


def misplaced(entry):
    return f"{entry['label']} está {f'{abs(entry["offset"]):.1f}'.replace('.', ',')} s fuera de su sitio"


def blended(entries):
    """Esos archivos parecen sumar los de otros micros. Solo la persona sabe si son otra voz."""
    seem = [f"«{e['label']}» " + (f"parece la mezcla de {named(names)}" if len(names) > 1 else
                                  f"suena casi igual que {named(names)}")
            for e in entries for names in [[part["label"] for part in e["parts"]]]]
    return ". ".join(seem) + (". Quítala en «Pistas», o pulsa «Continuar» si es otra voz." if len(seem) == 1 else
                              ". Quítalas en «Pistas», o pulsa «Continuar» si son otras voces.")


class Flow:
    def __init__(self, workspace):
        self.w = workspace
        self.doc = self.path = None
        self.running = self.stopping = False
        self.job = None  # Identificador del trabajo en marcha. Lo que llega con otro es de antes.
        self.account = None  # Lo mismo para la consulta a la cuenta, que no ocupa la app: puede haber otro trabajo.
        self.ahead = None  # (agente, identificador, cómo pararla) de la que se hace al empezar. No detiene ningún paso.
        self.lacking = None  # El agente que, según ella, no tiene la sesión iniciada.
        self.picked = None  # El agente elegido en la franja antes de que hubiera transcripción donde guardarlo.
        self.ended = set()  # Pasos terminados en esta marcha.
        self.keys = {}  # Con qué se lanzó el trabajo, por si algo cambia mientras tanto.
        self.fraction, self.detail, self.since = None, "", 0.0
        self.fetching = ""  # El modelo que se está descargando, hasta que el trabajo dice algo más.
        self.base = self.width = 0.0  # Lo que llevan los pasos ya hechos del trabajo y lo que pesa cada uno.
        self.analysis = None  # (transcripción, medición de pausas)
        self.window = None  # Pregunta de las cámaras.
        self.signing = None  # Acceso a la cuenta pendiente de aprobar en el navegador.
        self.then = None  # Lo que espera a que el flujo se detenga.
        self.opening = False  # Hay una transcripción nueva y la app aún enseña la anterior.
        self.covered = False  # La franja del agente ocupa el sitio de esta.
        self.dismissed = False  # La persona descartó la última propuesta.
        self.sure = None  # La secuencia que la persona quiso procesar sin sincronizar.
        self.measured = None  # (las pistas, lo que midió la sincronía) antes de la primera marcha del proyecto.
        self._timer = self._clock = self._idle = None
        self._speech = self._pauses = (None, None)
        self._edition = None  # Cómo estaban el borrador, los cortes y las cámaras al mirarlos por última vez.
        self.exported = None  # (el archivo del episodio, cómo estaba todo eso al exportarlo)
        self.strip = Strip(self, workspace.f)
        workspace.sources.on_ready = self.imported
        workspace.run_button.configure(command=self.process)
        workspace.listeners["flow"] = self.event
        workspace.listeners["progress"] = self.observe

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
        self.doc = self.path = self.analysis = self.then = self.exported = self.picked = self.measured = None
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
        before, self._edition = copy.deepcopy(self.doc), self._signature()
        self._answered_apart()
        self._synced()
        if self.w.codex.ready():
            self._solved()
            self._outdated()
        flow.compare(self.doc, self._fact)
        if self.w.codex.ready():
            self._decided()
        if self.doc != before:
            self._save()
        self._tick()

    def _solved(self):
        """Una propuesta pedida en Podcast vale igual y trae su ritmo, aunque la de aquí hubiera fallado."""
        doc, row = self.doc, self.doc["steps"]["proposal"]
        if row["key"] is None and self.cuts == "read":
            doc["options"]["pace"] = self.used or doc["options"]["pace"]
            row["key"] = self._proposal_key()
        if doc["error"] and doc["error"]["step"] == "proposal" and self._fact("proposal").valid:
            flow.forget_error(doc)

    def _outdated(self):
        """La pregunta pendiente era sobre otras cámaras u otras voces. Hay que mirarlas otra vez."""
        doc, question = self.doc, self.question
        if question and question["key"] != self._cameras_key():
            self._close_question()
            doc["steps"]["cameras"].update(state="pending", note="")
            doc.update(question=None, finished_at=None, seen=False)

    def _answered_apart(self):
        """Quitar un archivo o desmarcar VOZ también contesta lo que preguntó la sincronía. Lo demás sigue en pie."""
        if not self._outworn():
            return
        doc, media = self.doc, self._media_key()
        if asked := self._asked:
            doc["error"]["message"] = asked
            return
        flow.forget_error(doc)
        if doc["steps"]["sync"]["key"] == media:  # Con otros archivos hay que sincronizar otra vez.
            flow.close(doc, "sync", "done", key=media, note="\n".join(self._remarks()))

    def _outworn(self):
        """La franja pregunta por la sincronía y ya no es eso lo que falta."""
        error = self.doc["error"] or {}
        if (error.get("step"), error.get("state")) != ("sync", "waiting") or not self.w.info:
            return False
        asked, said = self._asked, error["message"]  # Cada pregunta nombra el botón una vez. Delante puede ir el motivo.
        return not asked or asked not in said or asked.count("«Continuar»") != said.count("«Continuar»")

    def _follow(self):
        """El borrador, los cortes, las cámaras y las voces también cambian fuera de aquí, al pedir, aplicar o deshacer."""
        w = self.w
        if (not self.running and not w.timing.busy() and not w.codex.busy
                and (self._outworn() or w.codex.ready() and self._edition != self._signature())):
            self.look()

    def _signature(self):
        """Cómo están el borrador, los cortes y las cámaras."""
        review, trims, cameras = self.w.codex.review, self.w.trims or {}, self.w.angles.doc or {}
        return (id(review.current), review.pending, id(trims), trims.get("revision"), id(cameras),
                cameras.get("revision"))

    def _save(self):
        try:
            flow.save(self.path, self.doc)
        except OSError as error:
            self.w._append_log(f"No se pudo guardar el estado de «Preparar episodio» · {error}")

    def _emit(self, result):
        """El único final de un paso: hecho, detenido o fallido."""
        self._save()
        self._edition = self._signature()
        if result["state"] == "done":
            self.ended.add(result["step"])
        project = self.w.projects.current
        self.w.events.put({"tipo": "flow:finished", **result, "project": str(project.root) if project else None})
        self.strip.refresh()

    # ---- acciones, sin diálogos ----
    def start(self, files=None, options=None, *, driver=None):
        """Prepara el episodio desde lo que falte. `options`: `pace`, `ai` y `target_seconds`.

        Sin `files` trabaja con las pistas que ya hay. Los archivos de un intento a medias los retoma `resume`. Quien
        eligió seguir sin IA continúa sin ella hasta que lo cambie aquí o con `use_ai`. Con `driver` lo prepara para un
        agente, que pide la propuesta por su cuenta."""
        files = [str(Path(f).expanduser().resolve()) for f in files or ()]
        lost = next((f for f in files if not Path(f).is_file()), None)
        if lost:
            raise ValueError(f"No se encuentra {Path(lost).name}. Elige los archivos otra vez.")
        if not files and not self.w.info and not (self.doc and self.doc["files"]):
            raise ValueError("Elige los micros y las cámaras del episodio.")
        return self._go(files if files or self.w.info else None, options, driver=driver)

    def resume(self):
        """Continúa un flujo que se quedó a medias, también tras cerrar la app."""
        if self.doc is None:
            raise ValueError("Este proyecto no tiene nada a medias. Pulsa «Preparar episodio».")
        return self._go(placed=True)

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
        if self.stopping:
            raise ValueError("Espera a que termine de detenerse.")
        self.doc["options"]["ai"] = False
        if not self.running:
            return self._go()
        self._save()
        if flow.running(self.doc) == "proposal":
            if self.job and self.w.codex.busy:
                self.w.activity.request_cancel()
            else:
                self._again()
        else:
            self._hang_up()  # La cuenta ya no hace falta.
        self.strip.refresh()
        return self.snapshot()

    def use_ai(self):
        """Pide la propuesta que se dejó sin hacer o que se descartó. La transcripción se envía a la cuenta elegida en
        Podcast."""
        if self.without_ai and self.dismissed:
            return self._go([], {"ai": True}, anew=True)
        return self.start(options={"ai": True})

    def connect(self):
        """Abre el acceso a la cuenta en el navegador y, al aprobarlo, repite la propuesta. Si aún se transcribe, sigue."""
        if self.running and self.coming:
            self._foresee(sign_in=True)
            return self.snapshot()
        state = self._go()
        if self.account:
            self._account(self._chosen()[0], sign_in=True)
            state = self.snapshot()
        return state

    def use(self, agent=None):
        """Pide los cortes a ese agente, o al otro, y repite el paso. Si aún se transcribe, sigue y solo mira su cuenta."""
        agent = agent or self.other
        if agent not in ai_agents.TRANSPORTS:
            raise ValueError("Elige Codex o Claude.")
        if self.running and not self.coming:
            raise ValueError("Espera a que termine la propuesta o cancélala.")
        if self.w.codex.ready():
            self.w.codex.use(agent)
        else:  # Antes de transcribir no hay dónde guardar lo del proyecto. Lo guarda `_settle`.
            self.picked = agent
        self._remember(agent=agent)
        if not self.running:
            return self._go()
        self._foresee()
        return self.snapshot()

    def set_pace(self, name):
        """Ritmo de las pausas: `calm`, `balanced`, `lively` o `none`. Se recuerda para el próximo episodio."""
        name = next((key for key, label in flow.PACES.items() if name in (key, label)), name)
        flow.options({"pace": name})
        if self.paced:
            raise ValueError("Espera a que el episodio esté listo para cambiar el ritmo.")
        self._remember(pace=name)
        if self.doc:
            self.doc["options"]["pace"] = name
            if name != "none" and self.analysis and self.analysis[0] is self.w.voices.master:
                import pause_analysis

                analysis = pause_analysis.retime(self.analysis[1], name)
                pause_analysis.save(self._pauses_file(), analysis)
                self.analysis = self.analysis[0], analysis
            if self.w.codex.ready():
                self._solved()
                flow.compare(self.doc, self._fact, ["proposal"])
            self._save()
        self._tick()
        return self.snapshot()

    def sent(self, options):
        """Una propuesta enviada desde IA → Podcast con otro ritmo también lo elige para este episodio.

        La de una zona no dice el ritmo de lo demás. La que no toca las pausas deja las ya cortadas con el suyo."""
        pace, applied = options.get("pauses") or "none", ((self.w.trims or {}).get("pauses") or {}).get("pace", "none")
        if (self.doc is None or self.running or "pauses" not in options or options.get("region")
                or pace == self.doc["options"]["pace"] or pace == "none" != applied):
            return
        self.doc["options"]["pace"] = pace
        self._save()
        self.look()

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
        return {**found, "run": self.doc and self.doc["run"], "opening": self.opening,
                "progress": self.fraction if self.running else None,
                "seconds": round(time.monotonic() - self.since) if self.running else None,
                "detail": self.fetching or self.detail if self.running else "",
                "pending": {"cameras": bool(self.question),
                            "account": bool(error and error["state"] == "waiting" and error["step"] == "proposal"),
                            "microphones": list(self.adrift.values()) if error and error["step"] == "sync" else [],
                            "mixes": [entry["label"] for entry in self.mixed],
                            "review": self.count, "cuts": self.unapplied},
                "outsiders": copy.deepcopy(self.outsiders)}

    @property
    def outsiders(self):
        return ((self.doc or {}).get("import") or {}).get("outsiders") or []

    @property
    def reviewing(self):
        """El episodio está listo y abierto. Con otro ritmo elegido, lo que ya hay se puede seguir revisando."""
        return bool(self.doc and not self.running and self.w.codex.ready()
                    and (self.doc["finished_at"] or self.outpaced))

    @property
    def count(self):
        """Cuántas cosas hay por revisar."""
        return self.w.review_list.count if self.reviewing else 0

    @property
    def unapplied(self):
        """Cuántos cortes del borrador vigente faltan por llevar al timeline."""
        report = self.w.codex.review.report if self.reviewing and self.w.codex.review.pending else None
        if not report or not report.document:
            return 0
        import codex_editor

        tally = codex_editor.tally(report)
        return tally["content"] + tally["pauses"]

    @property
    def concluded(self):
        """Todo está visto y aplicado, y hay cortes: queda exportar el episodio y sacar los shorts."""
        return bool(self.reviewing and self.doc["finished_at"] and not self.count and not self.unapplied
                    and (self.cuts or any(cut.get("enabled", True) for cut in self.w.trims.get("cuts", ()))))

    @property
    def delivered(self):
        """El archivo exportado, mientras los cortes, las cámaras y el borrador sigan como al exportarlo."""
        path, edition = self.exported or (None, None)
        return path if path and self.concluded and edition == self._signature() else None

    @property
    def assigned(self):
        """Ya se sabe quién sale en cada cámara. Lo decidido a mano manda sobre lo que se deduzca."""
        document = self.w.angles.doc
        return bool(document and any(document["cameras"]) and not self.unseen)

    @property
    def unseen(self):
        """Las cámaras sin nadie que llegaron después de decidir las demás. No están las vacías a propósito."""
        document, looked = self.w.angles.doc, self.doc and self.doc["looked"]
        if not document or looked is None:
            return []
        seen = document["cameras"]
        return [i for i, camera in enumerate(self.w.angles.cameras)
                if not any(seen[i:i + 1]) and not set(looked) & set(self._marks(camera))]

    @property
    def question(self):
        """La pregunta de las cámaras, mientras nadie las haya asignado y haya voces entre las que elegir."""
        return self.doc["question"] if self.doc and self.w.angles.available and not self.assigned else None

    @property
    def draft(self):
        """El borrador vigente, si tiene cortes que enseñar."""
        review = self.w.codex.review
        if not review.pending:
            return None
        status = review.current["status"]
        usable = status in READ or status in ("failed", "checking") and review.current.get("document")
        return review.current if usable else None

    @property
    def cuts(self):
        """Los cortes de la IA que hay en el proyecto: `read`, `unread` si nadie leyó su continuidad, o None."""
        if draft := self.draft:
            return "read" if draft["status"] in READ else "unread"
        trims = self.w.trims or {}
        return "read" if trims.get("pauses") or any(cut.get("codex") for cut in trims.get("cuts", ())) else None

    @property
    def whole(self):
        """El borrador vigente, si es de todo el episodio. El de una zona no dice el ritmo de lo demás."""
        draft = self.draft
        return draft if draft and not draft["turn"]["options"].get("region") else None

    @property
    def used(self):
        """El ritmo con el que se pidieron los cortes que hay, estén aplicados o no. None si no lo dicen."""
        applied = ((self.w.trims or {}).get("pauses") or {}).get("pace")
        if draft := self.whole:  # Si no dice nada de las pausas, deja las ya cortadas con el suyo.
            return draft["turn"]["options"].get("pauses") or applied or "none"
        return applied

    @property
    def without_ai(self):
        """Se terminó sin la IA, o sin lo que propuso, y todavía le queda algo que hacer."""
        doc = self.doc
        if not doc or not doc["finished_at"] or doc.get("driver") or not self.w.codex.ready():
            return False
        if doc["steps"]["proposal"]["state"] == "skipped":
            return self.cuts != "read" or self.outpaced
        return self.dismissed and not self.cuts

    @property
    def coming(self):
        """La marcha pedirá los cortes y aún no ha llegado. Otra transcripción pide otros, aunque ya los hubiera."""
        doc, order = self.doc, list(flow.STEPS)
        step = flow.running(doc) or flow.missing(doc)
        return bool(doc["options"]["ai"] and order.index(step) < order.index("proposal")
                    and (step in ("voices", "transcript") or doc["steps"]["proposal"]["state"] != "done"))

    @property
    def unsigned(self):
        """El agente al que le faltará la sesión al pedir los cortes, mientras se hace lo de antes. O None."""
        lacking = self.lacking if self.running and not self.stopping else None
        if not lacking or self.w.codex.catalogs.get(lacking):  # Podcast también abre la sesión.
            return None
        return lacking if self.coming and lacking == self.agent else None

    @property
    def signing_ahead(self):
        """La persona está aprobando el acceso en el navegador sin que el flujo se haya parado."""
        return bool(self.running and not self.stopping and self.ahead and self.ahead[2])

    @property
    def refused(self):
        """El agente sin sesión por el que se pararon los cortes, o None. El aviso empieza por su nombre."""
        error = self.doc["error"] or {}
        if (error.get("step"), error.get("state")) != ("proposal", "waiting"):
            return None
        return next((agent for agent, name in ai_agents.NAMES.items() if error["message"].startswith(name)), None)

    @property
    def switched(self):
        """Los cortes se pararon por la cuenta de un agente y la persona ya ha elegido otro."""
        return (refused := self.refused) is not None and refused != self.agent

    @property
    def paced(self):
        """La propuesta de esta marcha ya se pidió con un ritmo. Otro la pediría de nuevo sin que nadie lo decida."""
        return bool(self.doc) and flow.running(self.doc) in ("proposal", "cameras", "review")

    @property
    def outpaced(self):
        """Los cortes que hay se pidieron con otro ritmo."""
        doc = self.doc
        if not doc or self.running or not self.w.codex.ready():
            return False
        if not doc["finished_at"] and flow.missing(doc) != "proposal":
            return False
        return self._made() not in (None, self._proposal_key())

    @property
    def again(self):
        """Ya hubo una propuesta y hace falta otra."""
        doc = self.doc
        return bool(doc and doc["options"]["ai"] and flow.missing(doc) == "proposal"
                    and (doc["steps"]["proposal"]["note"] not in ("", flow.ABSENT) or self.outpaced))

    @property
    def drifting(self):
        """Micros con un reloj que se separa del de los demás. Se oyen antes o después al principio y al final."""
        return self._noticed("drift")

    @property
    def silent(self):
        """Micros que se quedaron sin batería o sin cable mientras los demás seguían."""
        return self._noticed("stops")

    @property
    def apart(self):
        """Micros transcritos donde cayeron, que suenan en otro momento que los demás y nadie ha movido desde entonces.

        También se arregla moviendo la pista con la que se midió. Si se corren las dos con todo el episodio, no."""
        here = {row["path"]: seq.timing(row)[0] for row in seq.tracks(self.w.info)} if self.w.info else {}

        def moved(entry):
            beside = entry.get("beside") or {}
            other = here[beside["path"]] - beside["at"] if beside.get("path") in here else 0.0
            return abs(here[entry["path"]] - entry.get("at", 0.0) - other) >= 0.001

        return [e for e in ((self.doc or {}).get("import") or {}).get("sync") or () if e["status"] == "mismatch"
                and abs(e["offset"]) >= ECHO and e["path"] in here and not moved(e)]

    def _noticed(self, what):
        here = {row["path"] for row in seq.tracks(self.w.info)} if self.w.info else ()
        return [e for e in ((self.doc or {}).get("import") or {}).get("sync") or () if what in e and e["path"] in here]

    @property
    def adrift(self):
        """{ruta: nombre} de los micros que nadie ha colocado: su sonido no dice dónde van y siguen donde cayeron."""
        return self._lost()

    def _lost(self, *, moved=False):
        """Con `moved`, también los que la persona ha movido desde entonces. Falta que diga que están bien."""
        w = self.w
        if "sequence" not in (w.info or {}):
            return {}
        spoken = self._transcribed_files()
        report = {entry["path"]: entry for entry in (self.doc["import"] or {}).get("sync") or ()}
        names = {}
        for track in w._selected_tracks():
            sound = w.info["pistas"][track["stream_index"]]
            entry, here = report.get(sound["source_path"]), seq.timing(sound)
            if sound["source_path"] in (spoken or ()):
                continue  # Sus palabras ya están en el episodio. Moverlo es cosa de la persona.
            if entry is None:  # Llegó después de transcribir. Antes, la sincronía mira siempre todo lo que hay.
                lost = spoken is not None and here == (0, 1)
            else:
                lost = entry["status"] in LOST and (moved or abs(here[0] - (entry.get("offset") or 0.0)) < 0.001)
            if lost:
                names[sound["source_path"]] = track.get("label") or Path(sound["source_path"]).stem
        return names

    @property
    def late(self):
        return list(self.arrived.values())

    @property
    def unsynced(self):
        """Los micros de un episodio que nadie ha sincronizado, antes de transcribirlo.

        Las pistas de una misma grabadora duran igual y no hace falta preguntar por ellas."""
        w = self.w
        if (self.doc or {}).get("synced") is not None or not w.info or w.sources.cameras.available or not w.sources.loose():
            return []
        sounds = {}
        for track in w._selected_tracks():
            sound = w.info["pistas"][track["stream_index"]]
            sounds[sound["source_path"]] = track.get("label") or Path(sound["source_path"]).stem, sound["duracion"]
        lengths = [length for _, length in sounds.values()]
        return [name for name, _ in sounds.values()] if lengths and max(lengths) - min(lengths) >= ECHO else []

    @property
    def arrived(self):
        """{archivo: nombre} de los que llegaron después de la última sincronía y siguen al principio, donde caen todos:
        nadie los ha colocado.

        En un episodio ya transcrito no hay ninguno: allí lo que se añade se sincroniza solo."""
        w, known, here = self.w, self.doc and self.doc["synced"], {}
        if known is None or "sequence" not in (w.info or {}) or w.sources.cameras.available:
            return {}
        for row in seq.tracks(w.info):
            here.setdefault(row["path"], []).append(row)
        return {path: rows[0].get("label") or Path(path).stem for path, rows in here.items() if len(here) > 1
                and self._mark(path) not in known and all(seq.timing(row) == (0, 1) for row in rows)}

    @property
    def mixed(self):
        """Los micros que parecen la mezcla de otros y nadie ha dicho que sean otra voz. Se pregunta una vez por archivo."""
        w, seem = self.w, [e for e in ((self.doc or {}).get("import") or {}).get("sync") or () if "parts" in e]
        if not seem or "sequence" not in (w.info or {}):
            return []
        voices = {w.info["pistas"][track["stream_index"]]["source_path"] for track in w._selected_tracks()}
        fresh, kept = voices - (self._transcribed_files() or set()), self.doc["kept"] or ()
        return [e for e in seem if e["path"] in fresh and voices.issuperset(part["path"] for part in e["parts"])
                and self._mark(e["path"]) not in kept]

    @property
    def _asked(self):
        """Lo que la persona tiene que contestar de la sincronía, o vacío si no queda nada."""
        lost, mixed = self._lost(moved=True), self.mixed
        return " ".join(([unplaced(lost.values())] if lost else []) + ([blended(mixed)] if mixed else []))

    def _transcribed_files(self):
        """Los archivos con sus palabras ya en el episodio, o None si aún no hay transcripción."""
        import sequence_retime

        master = self._master()
        return sequence_retime.transcribed(master, self.w.info) if master.get("tracks") else None

    # ---- marcha ----
    def _go(self, files=None, options=None, *, placed=False, driver=None, anew=False):
        w = self.w
        if self.running:
            raise ValueError("El episodio ya se está preparando.")
        if w.projects.current is None:
            raise ValueError("Crea o abre un proyecto antes de preparar el episodio.")
        if w.timing.busy() or w.codex.busy or w.projects.pending:
            raise ValueError("Espera a que termine la operación actual.")
        if self.doc and w.codex.ready():
            self._solved()
        doc = copy.deepcopy(self.doc) if self.doc else flow.new(self.used or self.pace)
        media = self._media_key() if w.info else None
        if not self.doc and self.measured and self.measured[0] == media:
            doc["import"] = self.measured[1]  # «Sincronizar» a mano ya sabe qué micro está fuera de su sitio.
        if placed:
            self._place(doc, media)
        if anew:  # La descartada cuenta como hecha, y solo por eso no se pediría otra.
            doc["steps"]["proposal"].update(state="pending", key=None)
        flow.begin(doc, files, options, media=media, driver=driver)
        try:
            flow.save(self.path, doc)
        except OSError as error:
            raise ValueError(f"No se puede escribir en la carpeta del proyecto · {explain(error)}") from error
        w.cancel.clear()  # El aviso de una cancelación anterior no vale para lo que empieza ahora.
        self.doc, self.running, self.stopping, self.opening = doc, True, False, False
        self.fraction, self.detail, self.since, self._idle = None, "", time.monotonic(), None
        self.fetching = ""
        self.ended = set()
        self._foresee()
        self._tick()
        self._next()
        return self.snapshot()

    def _place(self, doc, media):
        """«Continuar» tras avisar de un micro sin sitio: la persona ya lo ha colocado o dice que está bien ahí.

        Con otros archivos, como una cámara que lo cubra, no hace falta creerlo: se sincroniza otra vez."""
        error = doc["error"] or {}
        waiting = (error.get("step"), error.get("state")) == ("sync", "waiting")
        if waiting or not error and flow.missing(doc) == "sync":  # La franja estaba preguntando por ellos.
            doc["kept"] = sorted({*(doc["kept"] or ()), *(self._mark(entry["path"]) for entry in self.mixed)})
        if not waiting or doc["steps"]["import"]["key"] != media:
            return
        report = {entry["path"]: entry for entry in (doc["import"] or {}).get("sync") or ()}
        lost = self.adrift
        if not self.w.sources.cameras.available and any(
                entry["status"] in LOST and entry.get("role") == "mic" and path not in lost
                for path, entry in report.items()):
            doc["steps"]["sync"]["key"] = ""  # Se repite: una cámara que solo oye ese micro tiene que ir con él.
            return
        for path, name in lost.items():
            report[path] = {"path": path, "label": name, "role": "mic", **report.get(path, {}), "status": "placed"}
        doc["import"] = {**(doc["import"] or {}), "sync": list(report.values())}
        notes = (["Colocado a mano"] if lost else []) + self._remarks()
        flow.close(doc, "sync", "done", key=media, note="\n".join(notes))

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
            raise ValueError("No se pudo abrir la transcripción. Pulsa «Procesar pistas» en Audio. Lo hecho no se repite.")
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
        fact = self._fact(step) if step in self.ended else flow.Fact()
        self._begin(step)
        if fact.gone or fact.why:  # Repetirlo daría lo mismo, sin fin y quizá gastando uso de la IA.
            raise ValueError(fact.why or "Su resultado no aparece en el proyecto. Mira el Registro.")
        getattr(self, "_do_" + step)()

    def _begin(self, step):
        self._synced()
        flow.start(self.doc, step)
        self.fraction, self.detail, self.since = None, "", time.monotonic()
        self._save()
        self.strip.refresh()

    def _guard(self, action, *args):
        """El bucle de eventos de la app no sobrevive a una excepción. Aquí es un paso fallido."""
        try:
            action(*args)
        except Exception as error:
            message = explain(error)
            if not isinstance(error, (OSError, ValueError)):
                self.w.f._root().report_callback_exception(*sys.exc_info())
                message = f"Error inesperado de la app ({type(error).__name__}: {error})"
            if self.running:
                self._stop("failed", message or type(error).__name__)

    def _launched(self):
        self.job = uuid.uuid4().hex
        self.fraction, self.base, self.width = None, 0.0, 0.0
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
        if self.stopping or self.w.cancel.is_set():
            self._stop("cancelled")
        elif flow.running(self.doc) == "sync" and self.w.sources.cameras.available and self.adrift:
            self._stop("waiting", f"{message.rstrip('.')}. {self._asked}")  # Quizá ya esté en su sitio.
        else:
            self._stop("failed", message)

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
        placed = not w.sources.loose()
        # Transcribir no coloca nada: si todo sigue donde cayó y nadie lo ha comparado, falta sincronizar.
        valid = w.sources.cameras.available and (placed or self.doc["synced"] is not None)
        lost = list(self.adrift.values())
        why = [f"{named(lost)} no {'tiene' if len(lost) == 1 else 'tienen'} su sitio"] if lost else []
        if mixed := self.mixed:
            why.append(blended(mixed).rstrip("."))
        if late := self.late:  # No los colocó nadie, aunque lo de antes tenga su sitio y sean los mismos archivos.
            why.append(f"{named(late)} {'llegó' if len(late) == 1 else 'llegaron'} después de la última sincronía")
        return flow.Fact(self._media_key(), valid=valid, found=placed, gone=not (valid or placed), why=". ".join(why))

    def _fact_voices(self):
        fact = self._spoken(self._voices_key())
        # Preparadas y a falta de transcribir, solo están en el trabajo guardado de la sesión.
        return fact._replace(gone=fact.gone and not editorial_pipeline.completed_work(self.w._session_dir()))

    def _fact_transcript(self):
        return self._spoken(self._transcript_key())

    def _master(self):
        """La transcripción de la sesión abierta, o {}."""
        return self.w.layers.store.master if self.w._master_path() and self.w.layers.store else {}

    def _spoken(self, key):
        w, master = self.w, self._master()
        ready = {track["stream_index"] for track in master.get("tracks", {}).values()}
        wanted = {track["stream_index"] for track in w._selected_tracks()}
        valid, found = bool(master.get("derivation")), bool(ready) and wanted <= ready
        return flow.Fact(key, valid=valid, found=found, gone=not (valid or found))

    def _fact_pauses(self):
        if self.doc["options"]["pace"] == "none":
            return flow.Fact(skip=flow.PACES["none"])
        return flow.Fact(self._pauses_key())  # Si la medición no está en la sesión, la hace la propuesta.

    def _fact_proposal(self):
        self.dismissed = False
        if self.doc.get("driver"):
            return flow.Fact(skip="La pide el agente")
        if not self.doc["options"]["ai"]:
            return flow.Fact(skip="Sin IA")
        key, made, cuts = self._proposal_key(), self._made(), self.cuts
        gone = not cuts and not self.w.codex.archive().list_recent()
        return flow.Fact(key, made, valid=cuts == "read" and made == key, found=cuts == "read", gone=gone,
                         why="" if cuts or gone else self._misfit())

    def _made(self):
        """La huella de los cortes que hay, los pidiera quien los pidiera. None si no se sabe con qué se hicieron."""
        known, used = self.doc["steps"]["proposal"]["key"], self.used
        keys = {pace: self._proposal_key(pace) for pace in flow.PACES}
        # El borrador vigente habla de estas palabras. De los cortes ya aplicados lo dice el registro.
        if used and (self.whole or known is None or known in keys.values()):
            return keys[used]
        return known if known in keys.values() else None

    def _misfit(self):
        """Por qué no vale la última propuesta. Si la persona la descartó no falta nada, y no se vuelve a pedir."""
        w = self.w
        try:
            archive = w.codex.archive()
            draft = archive.load(archive.list_recent()[0]["id"])
        except (OSError, ValueError):
            return "No se puede leer la última propuesta"
        cuts = (draft.get("document") or {}).get("cuts", ())
        if draft["status"] == "accepted":
            if (draft.get("applied") or {}).get("revision", float("inf")) <= w.trims.get("revision", 0):
                return ""  # Los quitó la persona después de aplicarlos.
            return "Los cortes que aplicaste no están en esta versión" if any(c.get("codex") for c in cuts) else ""
        if draft["status"] == "dismissed":
            self.dismissed = True
            return ""
        if not draft.get("document"):
            return "La última propuesta no terminó"
        return "" if w.codex.compatible(draft) else "La última propuesta ya no encaja con el episodio"

    def _fact_cameras(self):
        angles, question = self.w.angles, self.doc["question"]
        if not angles.available:
            return flow.Fact(skip="Una sola cámara")
        key = self._cameras_key()
        if self.assigned:
            self.doc["question"] = None
            self._decided()
            return flow.Fact(key, valid=True)
        if question and question["key"] == key:
            return flow.Fact(skip="Falta decir quién sale en cada una", state="waiting")
        self.doc["question"] = None  # Era sobre otras cámaras u otras voces.
        new = len(self.unseen)
        return flow.Fact(key, gone=angles.doc is None, why="" if not new else
                         "Hay una cámara nueva sin nadie asignado" if new == 1 else
                         f"Hay {new} cámaras nuevas sin nadie asignado")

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

    def _proposal_key(self, pace=None):
        import codex_podcast

        store = self.w.layers.store
        if self._speech[0] is not store:
            self._speech = store, codex_podcast.speech(store.master)
        return digest_json([self._speech[1], pace or self.doc["options"]["pace"]])

    def _cameras_key(self):
        w = self.w
        files = [[self._print(part["path"]) for part in camera["parts"]] for camera in w.angles.cameras]
        return digest_json([files, [row["id"] for row in w.angles.voices]])

    def _mark(self, path):
        return digest_json(self._print(path))

    def _marks(self, camera):
        return [self._mark(part["path"]) for part in camera["parts"]]

    def _synced(self):
        """Si la sincronía hecha es de los archivos que hay, los anota. Un archivo solo no tiene con qué compararse.

        Uno que se quita se olvida: si vuelve, cae al principio y hay que sincronizarlo otra vez."""
        if not self.w.info:
            return
        here = {row["path"] for row in seq.tracks(self.w.info)}
        if self.doc["synced"]:
            self.doc["synced"] = sorted(set(self.doc["synced"]).intersection(map(self._mark, here)))
        sync, alone = self.doc["steps"]["sync"], len(here) == 1
        if sync["state"] == "skipped" and alone or (
                sync["state"] == "done" and sync["key"] == self._media_key() and not self.late):
            self._compared()

    def _compared(self, paths=None, skipped=()):
        """Anota que esos archivos, o todos, ya se han sincronizado o están donde la persona quiere.

        «Sincronizar» desde el timeline puede dejar alguno sin colocar: de ese se sigue avisando."""
        known = self.doc["synced"]  # La primera vez, los demás son aquellos con los que se han comparado.
        marks = {self._mark(row["path"]) for row in seq.tracks(self.w.info)
                 if (paths is None or known is None or row["path"] in paths)
                 and (row.get("label") or Path(row["path"]).stem) not in skipped}
        self.doc["synced"] = sorted(marks.union(known or ()))

    def _decided(self, *, asked=False):
        """Anota las cámaras ya decididas. Una sin nadie queda así a propósito y una nueva se pregunta."""
        if asked or self.assigned:
            marks = {mark for camera in self.w.angles.cameras for mark in self._marks(camera)}
            self.doc["looked"] = sorted(marks.union(self.doc["looked"] or ()))

    # ---- importar y sincronizar ----
    def _do_import(self):
        if not self.doc["files"]:
            raise ValueError("Elige los micros y las cámaras del episodio.")
        lost = next((f for f in self.doc["files"] if not Path(f).is_file()), None)
        if lost:
            raise ValueError(f"No se encuentra {Path(lost).name}. Conecta su disco o elige los archivos otra vez.")
        self._gather(self.doc["files"])

    def _do_sync(self):
        # Con el episodio transcrito, lo añadido ya se comparó: puede que solo falte la respuesta.
        if not self.w.sources.cameras.available or self.adrift or not self._held():
            self._gather(())

    def _gather(self, files):
        w = self.w
        w.projects.keep()
        self._launched()
        if w.sources.import_episode(files):
            return
        raise ValueError(w.editor.lbl_status.cget("text") or "No se pudo empezar la importación.")

    def imported(self, state):
        """Final de cualquier importación, también al abrir un proyecto o una versión."""
        if state.get("lost"):
            self.w._append_log("No se pudo leer y se queda en la versión anterior: " + ", ".join(state["lost"]) + ".")
        if self.job and state.get("operation") in ("episode", "cameras", "sync"):
            self._guard(self._gathered, state)
            return
        if self.doc and ("sync" in state or "gone" in state):  # «＋ Audio», «＋ Video», «Sincronizar» o «Quitar».
            self._note(state)
            if "gone" in state and self.doc["steps"]["sync"]["state"] == "done":
                self.doc["steps"]["sync"]["note"] = "\n".join(self._remarks())
            self._save()
        elif "sync" in state and self.w._master_path():  # Sin transcribir, «Sincronizar» mueve los micros que hagan falta.
            self.measured = self._media_key(), copy.deepcopy({k: state[k] for k in flow.SUMMARY if k in state})
        if not self.w._master_path():  # Con transcripción se mira cuando haya terminado de abrirse.
            self._guard(self.look)

    def _note(self, state):
        """Guarda cómo ha quedado cada archivo. Lo que se añade después se suma a lo que ya se sabía."""
        found = {k: copy.deepcopy(state[k]) for k in flow.SUMMARY if k in state}
        known = self.doc["import"]
        if "sync" in state:  # «Añadir cámaras a este episodio» solo mide lo que llega.
            self._compared({entry["path"] for entry in state["sync"]} if state.get("operation") == "cameras" else None,
                           state.get("skipped", ()) if state.get("operation") == "sync" else ())
        # Lo que ya estaba no se vuelve a medir, así que sigue pareciendo una mezcla.
        parts = {entry["path"]: entry["parts"] for entry in (known or {}).get("sync") or () if "parts" in entry}
        for entry in found.get("sync", ()):
            if entry["path"] in parts:
                entry.setdefault("parts", parts[entry["path"]])
        whole = state.get("operation") == "episode"
        if known and not (whole and not state.get("before")):
            here = {row["path"] for row in seq.tracks(self.w.info)}
            sync, outsiders = ({entry["path"]: entry for entry in (*known.get(name, ()), *found.get(name, ()))}
                               for name in ("sync", "outsiders"))
            apart = [entry for path, entry in outsiders.items() if path not in here]
            if whole:  # Lo que está en el timeline se ha medido entero otra vez. Lo que se apartó antes, no.
                left = {entry["path"] for entry in apart}
                fresh = {entry["path"] for entry in found.get("sync", ())}
                found["sync"] = [entry for path, entry in sync.items() if path in fresh or path in left]
                found["outsiders"] = apart
            else:
                found = {**known, "gone": found.get("gone", ""), "sync": list(sync.values()), "outsiders": apart}
        self.doc["import"] = found

    def _gathered(self, state):
        self.doc["files"] = []
        self._note(state)
        if flow.running(self.doc) == "import":
            self._emit(flow.close(self.doc, "import", "done", key=self._media_key()))
        for late in map(drifted, self.drifting):
            self.w._append_log(f"{late} a lo largo de la toma. {cameras_ui.DRIFTED}")
        for lost in map(silenced, self.silent):
            self.w._append_log(f"{lost} y no vuelve. {cameras_ui.STOPPED}")
        for lost in map(misplaced, self.apart):
            self.w._append_log(f"{lost}. {cameras_ui.DISPLACED}")
        if not self._held():
            self._finished("sync", self._media_key(), "\n".join(self._remarks()))

    def _held(self):
        """Se para si falta que la persona diga dónde va un micro o si una mezcla es otra voz."""
        asking = bool(self.adrift or self.mixed)
        if asking:  # Seguir dejaría dos momentos distintos, o dos veces lo mismo, sonando a la vez.
            flow.start(self.doc, "sync")
            self.doc["steps"]["sync"]["key"] = self._media_key()  # Con otros archivos hay que sincronizar otra vez.
            self._stop("waiting", self._asked)
        return asking

    def _remarks(self):
        """Lo que conviene saber de la sincronía aunque haya terminado bien."""
        gone = (self.doc["import"] or {}).get("gone")
        return ([apart(self.outsiders)] if self.outsiders else []) + [
            *map(misplaced, self.apart), *map(drifted, self.drifting), *map(silenced, self.silent),
            *([gone] if gone else [])]

    def _unmoved(self, event):
        """«Sincronizar» no ha movido nada. Un micro que no está entre los dudosos ya estaba en su sitio.

        Lo que ha medido se cuenta igual: uno transcrito fuera de su sitio tampoco se mueve."""
        self._gathered({"operation": "sync", "sync": [*event["sync"], *(
            {"path": path, "label": name, "role": "mic", "status": "same", "offset": 0.0}
            for path, name in self.adrift.items() if name not in event["skipped"])]})

    # ---- transcribir ----
    def _listen(self, row):
        """«＋ Importar» solo marca la primera pista de un video. Mira si en las demás habla alguien más."""
        w, job = self.w, self._launched()

        def work():
            w.events.put({"tipo": "flow:voices", "id": job, "row": row, "found": w.sources.hear(row)})

        gc.collect()
        w._background(work, label="voices")
        w.pipeline_title.configure(text="Escuchando las pistas del video…")

    def _listened(self, event):
        self.w.sources.heard(event["row"], *event["found"])
        self._again()

    def _do_transcript(self):
        if row := self.w.sources.unheard():
            self._listen(row)
            return
        self.keys = {"voices": self._voices_key(), "transcript": self._transcript_key()}
        self._launched()
        self.w.process()

    _do_voices = _do_transcript

    def _worked(self, event):
        """El pipeline dice qué hace. Las voces terminan cuando empieza la primera transcripción."""
        if flow.running(self.doc) == "voices" and flow.stage(event.get("step", "")) == "transcript":
            self._emit(flow.close(self.doc, "voices", "done", key=self.keys["voices"]))
            fraction = self.fraction
            self._begin("transcript")
            self.fraction = fraction  # Es el mismo trabajo.
        if event.get("status") == "running":
            self.detail = self._told(event.get("step") or "") or event.get("label") or ""
            self.strip.refresh()

    def _told(self, step):
        """El trabajo del pipeline, contado con el nombre del micro. Vacío si no se conoce."""
        kind = next((kind for kind in WORKS if step.startswith(kind)), None)
        if not kind:
            return ""
        place, names = step.removeprefix(kind), {track_id(i): t for i, t in enumerate(self.w._selected_tracks())}
        name = (names.get(place) or {}).get("label") or f"la voz {place}"
        return WORKS[kind].format(name if len(name) <= SHORT else name[:SHORT - 1].rstrip() + "…")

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
        if self.doc["error"] and self.doc["error"]["step"] in (*keys, "review"):  # La revisión falla si no se abre.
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
            prefs = codex_ui.preferences(store, w.projects.current)[1]
            agent = codex_ui.elected(prefs, self.remembered)
        saved = prefs if agent == ai_agents.DEFAULT else prefs.get("agents", {}).get(agent, {})
        return agent, saved.get("model"), saved.get("effort"), prefs

    @property
    def agent(self):
        """Quién recibirá la transcripción: el elegido en el proyecto o el último que se usó en este Mac."""
        if self.picked:  # Aún no está guardado en el proyecto, y es lo último que dijo la persona.
            return self.picked
        try:
            return self._chosen()[0] if self.w.layers.store and self.w.projects.current else self.remembered
        except (OSError, ValueError):
            return self.remembered

    @property
    def other(self):
        return next(agent for agent in ai_agents.TRANSPORTS if agent != self.agent)

    def _settle(self):
        """Con la transcripción abierta ya se puede guardar en el proyecto a quién se pedirán los cortes.

        Sin esto, abrir Podcast mientras se miden las pausas los pediría al agente de fábrica."""
        agent, self.picked = self.picked, None
        if not agent and self.running and self.coming and not self.doc.get("driver") and self.agent != ai_agents.DEFAULT:
            agent = self.agent
        if agent and self.w.codex.ready():
            try:
                self.w.codex.use(agent)
            except (OSError, ValueError) as error:
                self.w._append_log(f"No se pudo guardar el agente elegido · {explain(error)}")

    def _do_proposal(self):
        w, pace = self.w, self.doc["options"]["pace"]
        if w.codex.win:
            w.codex.keep_minimum()  # Lo escrito en la ventana cuenta aunque siga abierta.
        agent, model, effort, prefs = self._chosen()
        catalog = w.codex.catalogs.get(agent)
        if not catalog:
            self._account(agent)
            return
        model, effort = flow.choice(catalog, model, effort)
        if pace != "none" and not (self.analysis and self.analysis[0] is w.voices.master
                                   and self.analysis[1]["pace"] == pace):
            self._measure()
            return
        self.keys = {"proposal": self._proposal_key(), "agent": agent}
        job = self._launched()

        def done(draft, error):
            self._guard(self._proposed, job, draft, error)

        draft = w.codex.review.current
        if self.cuts == "unread" and draft["turn"]["options"].get("pauses", "none") == pace:
            # Los cortes ya están pagados. Solo falta leer la continuidad.
            w.codex.recheck(draft, done, choice={"agent": agent, "model": model, "effort": effort})
            return
        options = {"editorial_pass": "General", "pauses": pace}
        options["target_seconds"] = self._minimum(options, prefs)
        self._remember(agent=agent)
        w.codex.propose(options, agent=agent, model=model, effort=effort,
                        pauses=self.analysis[1] if pace != "none" else None, on_done=done)

    def _minimum(self, options, prefs):
        """La duración mínima elegida o la de la app, que se mide sobre lo que dejan los cortes de la persona.

        Si no, quien ya ha quitado mucho pagaría una propuesta tras otra sin poder aplicar ninguna."""
        from codex_editor import preserve

        cuts, total = self.w.trims, float(self.w.layers.store.master["media"]["duration"])
        minimum = flow.chosen(total, self.doc["least"], self.doc["options"]["target_seconds"],
                              prefs.get("target_seconds"), cuts.get("target_seconds"))
        if not minimum:
            own = enabled_intervals({**cuts, "cuts": [cut for cut in cuts["cuts"] if preserve(cut, options)]})
            minimum = self.doc["least"] = flow.least(total - removed_seconds(own, 0, total))
        return minimum

    def _account(self, agent, *, sign_in=False):
        """El paso espera a la cuenta. Si ya se le estaba preguntando, o aprobando el acceso, vale esa respuesta."""
        if not self.ahead or self.ahead[0] != agent or sign_in:
            self._hang_up()
            self.ahead = agent, *self._ask(agent, sign_in)
        _, self.account, self.signing = self.ahead
        self.ahead = self.lacking = None
        self.detail = APPROVE if self.signing else ""
        self.strip.refresh()

    def _foresee(self, *, sign_in=False):
        """Mira la cuenta desde el principio: si le falta la sesión, se arregla mientras se transcribe, sin parar nada."""
        self._hang_up()
        agent = self.agent
        if self.coming and not self.doc.get("driver") and not self.w.codex.catalogs.get(agent):
            self.ahead = agent, *self._ask(agent, sign_in)
        self.strip.refresh()

    def _foreseen(self, event):
        """Lo que no sea la sesión se dirá al pedir los cortes, si para entonces sigue fallando."""
        self.ahead, self.lacking = None, event["agent"] if event.get("signed_out") else None
        self._listed(event)
        self.strip.refresh()

    def _ask(self, agent, sign_in):
        """Pregunta a la cuenta qué modelos tiene. No gasta uso. Devuelve el identificador de la respuesta y cómo pararla."""
        w, job, cancel = self.w, uuid.uuid4().hex, threading.Event() if sign_in else None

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
        return job, cancel

    def _hang_up(self):
        """Lo que responda la cuenta a partir de ahora ya no cuenta."""
        for cancel in (self.signing, self.ahead and self.ahead[2]):
            if cancel:
                cancel.set()
        self.signing = self.account = self.ahead = self.lacking = None

    def _listed(self, event):
        """La cuenta ha dicho sus modelos. Podcast los usa también."""
        if event.get("catalog"):
            self.w.codex.catalogs[event["agent"]] = event["catalog"]
            self.w.codex.signed_out.discard(event["agent"])

    def _connected(self, event):
        self._listed(event)
        if event.get("catalog"):
            self._again()
        elif event.get("signed_out"):
            self._stop("waiting", self._signed_out(event["agent"]))
        else:  # Si algo se canceló mientras tanto, fue otro trabajo.
            self._stop("failed", event.get("error") or "La cuenta no ofrece ningún modelo.")

    @staticmethod
    def _signed_out(agent):
        other = next(name for key, name in ai_agents.NAMES.items() if key != agent)
        return (f"{ai_agents.NAMES[agent]} no tiene la sesión iniciada. Conecta tu cuenta de "
                f"{ai_agents.ACCOUNTS[agent]}, usa {other} o sigue sin IA.")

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
        assigned = self.assigned
        guess = dict(event["guess"], cameras=self._merged(event["guess"]["cameras"]))
        known = assigned or guess["sure"]
        self.w.pipeline_title.configure(text="Cámaras asignadas" if known else "Falta asignar las cámaras")
        if known:
            if not assigned:
                with self.w.layers.history.by("app"):  # `answer_cameras` guarda por el mismo sitio, y ahí decide la persona.
                    self._assign(guess["cameras"])
            self._finished("cameras", self.keys["cameras"], "Asignadas a mano" if assigned else guess["why"])
        else:
            self.stopping = self.stopping or self.w.cancel.is_set()
            self.doc["question"] = {"guess": guess, "key": self.keys["cameras"], "asked": False}
            self._again()

    def _assign(self, cameras):
        """Guarda quién sale en cada cámara y, la primera vez, enciende el director. Se puede deshacer."""
        angles, pace = self.w.angles, (self.doc or {}).get("options", {}).get("pace")
        document, first = angles.ensure(), not (angles.doc and any(angles.doc["cameras"]))
        document["cameras"] = cameras
        if first:
            document["active"] = True
            if pace and pace != "none":
                document["pace"] = pace
        angles.change("quién sale en cada una", document)
        if self.doc:
            self._decided(asked=True)

    def _merged(self, cameras):
        """Lo deducido, sin tocar lo que ya estaba decidido: solo rellena las cámaras nuevas."""
        document, new = self.w.angles.doc, self.unseen
        if not new or not any(document["cameras"]):
            return cameras
        known = document["cameras"] + [[]] * len(cameras)
        return [row if i in new else list(known[i]) for i, row in enumerate(cameras)]

    def ask(self):
        """Abre la pregunta pendiente de las cámaras."""
        question = self.question
        if not question:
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
        said = "Episodio preparado" if self.doc.get("driver") else "Episodio listo para revisar"
        self.w.editor.status(said + ".")
        if self.doc["steps"]["proposal"]["state"] == "skipped":  # El fallo o la cancelación de la IA ya no cuentan.
            self.w.pipeline_title.configure(text=said, text_color=SUCCESS)
        if self.doc.get("driver"):  # Al agente no lo frena nada, y el panel es de quien mira.
            return
        self._show_list()
        if self.question and not self.question["asked"]:
            self.press(self.ask)

    def _show_list(self):
        """El panel pasa de Audio, donde ya no toca nada, a lo que hay que mirar. Quien esté en otra cosa sigue en ella."""
        inspector = self.w.inspector
        try:
            writing = isinstance(self.w.f.focus_get(), (tk.Entry, tk.Text))
        except KeyError:  # Un menú abierto: Tk no sabe decir de quién es.
            writing = True
        if self.count and inspector.visible and inspector.active == "Audio" and not writing:
            self.w.review_list.open()

    # ---- eventos ----
    def event(self, event):
        """Los eventos `flow:`. Los de un trabajo anterior solo liberan la app."""
        kind = event["tipo"]
        done = {"flow:voices": self._listened, "flow:pauses": self._measured, "flow:cameras": self._deduced}.get(kind)
        if done:
            self.w._background_done()
        if kind == "flow:models":
            if event["id"] == self.account:
                self._guard(self._connected, event)
            elif self.ahead and event["id"] == self.ahead[1]:
                self._guard(self._foreseen, event)
        elif done and event["id"] == self.job:
            self._guard(done, event)

    def observe(self, event):
        """Lo que la app anuncia de sus trabajos. Sirve para seguir los que lanzó el flujo."""
        kind = event["tipo"]
        if kind == "ui_done":
            self._guard(self._transcribed)
        elif kind == "trims_loaded":
            self.opening = False
            self._settle()
            self._guard(self.look)
        elif kind == "timeline_done":  # Se puede exportar mientras se espera a la cuenta, así que da igual el trabajo.
            if event.get("program"):
                self.exported = Path(event["path"]), event.get("edition") or self._signature()
                self.strip.refresh()
        elif kind == "edits_load_failed":
            self.opening = False  # La transcripción nueva no se abrirá.
            if self.running:
                self._guard(self._stop, "failed", event["error"])
        elif not self.job:
            if kind == "ui_error" and self.doc and self.doc["finished_at"] and not self.w.codex.ready():
                self.doc["finished_at"] = None  # Sin la transcripción no hay nada que revisar.
                self._emit(flow.close(self.doc, "review", "failed", message=event["error"]))
            elif kind == "already_synced" and self.doc:  # «Sincronizar» desde el timeline.
                self._compared(skipped=event["skipped"])
                self._save()
        elif kind == "log":
            said = event.get("message", "")
            if (fetching := said if said.startswith(hardware.DOWNLOADING) else "") != self.fetching:
                self.fetching = fetching
                self.strip.refresh()
        elif kind == "overall":
            done = event.get("fraction") or 0.0
            self.base, self.width = done, done - self.base
            self.fraction = max(self.fraction or 0.0, done)
        elif kind == "progress":  # Lo que lleva el paso en curso. Todos pesan lo mismo en el total.
            if self.width:
                self.fraction = max(self.fraction or 0.0, self.base + self.width * event["fraction"])
                self.w.activity.update_progress(self.fraction)
        elif kind == "step":
            self._guard(self._worked, event)
        elif kind == "already_synced":
            self._guard(self._unmoved, event)
        elif kind == "ui_error":
            self._guard(self._failed, event["error"])

    # ---- botones ----
    def press(self, action):
        """Un botón hace la acción y enseña lo que haya que corregir."""
        try:
            return action()
        except (OSError, ValueError) as error:
            self.w.editor.status(explain(error))
            self.strip.say(explain(error))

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

    def process(self):
        """El botón «Procesar pistas». Si hay archivos sin sincronizar, lo dice antes de empezar."""
        busy = self.running or self.w.timing.busy()
        if not busy and ((late := self.late) or self.sure != (self.w.info or {}).get("path") and (late := self.unsynced)):
            from project_ui import Question

            one = len(late) == 1
            text = (f"{named(late)} {'llegó' if one else 'llegaron'} después de la última sincronía y "
                    f"{'sigue' if one else 'siguen'} al principio del timeline. Si no {'empezó' if one else 'empezaron'} a "
                    "grabar a la vez que lo demás, el episodio saldrá descuadrado.\n\n" if self.late else
                    f"{named(late)} siguen al principio del timeline y no duran lo mismo. Si no empezaron a grabar a la "
                    "vez, el episodio saldrá descuadrado y habrá que transcribirlo otra vez.\n\n") + (
                    f"«Sincronizar antes» {'lo' if one else 'los'} coloca por su sonido y sigue con «Preparar episodio» "
                    "hasta dejarlo listo para revisar.")
            if not self.doc or self.doc["options"]["ai"]:
                text += f" {self._privacy()}"
            answer = Question(self.w.f.winfo_toplevel(), "Procesar pistas",
                              f"Falta sincronizar {count(len(late), 'archivo', 'archivos')}", text,
                              [("Sincronizar antes", "sync"), ("Procesar así", "process")]).ask()
            if answer == "sync":
                self.press(self.go_on) if self.doc else self.prepare()
            if answer != "process":
                return
            self.sure = self.w.info["path"]  # No se vuelve a preguntar por ellos.
            if self.doc:
                self._compared()
                self._save()
        self.w._process_tracks()

    def apply(self):
        """El botón «Aplicar cortes». Si quedan avisos, pregunta antes."""
        if self.w.timing.busy() or self.w.codex.busy:
            raise ValueError("Espera a que termine la operación actual.")
        self.w.codex.review.accept()
        self.look()

    def export(self):
        """El botón «Exportar…»: enseña Salida, donde se elige el formato."""
        inspector = self.w.inspector
        if self.w.montage.mode == "montage":  # Salida exporta lo que se ve, y aquí toca el episodio.
            self.w.set_mode("source")
        if not inspector.visible:
            inspector.toggle()
        inspector.select("Salida")

    def reveal(self):
        """El botón «Mostrar en Finder». Si el archivo ya no está, vuelve a ofrecer exportarlo."""
        try:
            dialogs.reveal(self.exported[0])
        except ValueError:
            self.exported = None
            raise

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
        name = self._recalled().get("pace")
        return name if name in flow.PACES else "balanced"

    @property
    def chosen_minimum(self):
        """La duración mínima que la persona eligió para este episodio, aquí o en IA → Podcast. None si no eligió."""
        least, target = (self.doc["least"], self.doc["options"]["target_seconds"]) if self.doc else (None, None)
        if target or not self.w.codex.ready():
            return target
        try:
            prefs = self._chosen()[3]
        except (OSError, ValueError):
            return None
        return flow.chosen(float(self.w.layers.store.master["media"]["duration"]), least, prefs.get("target_seconds"))

    @property
    def remembered(self):
        """El último agente que se usó en este Mac. `ai_agents.DEFAULT` no se toca: dice de quién son los chats antiguos."""
        return ai_agents.known(self._recalled().get("agent"))

    def _recalled(self):
        """Lo que se recuerda para el próximo episodio: el ritmo y el agente."""
        try:
            found = read_json(self._memory)
            return found if isinstance(found, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remember(self, **what):
        try:
            atomic_write_json(self._memory, {**self._recalled(), **what})
        except OSError as error:
            self.w._append_log(f"No se pudo recordar para el próximo episodio · {error}")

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
        self._guard(self._follow)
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
            parts = [self.fetching or self.detail or text]
            if self.fraction is not None and not self.fetching:  # Ese avance no es el de la descarga.
                parts.append(f"{self.fraction:.0%}".replace("%", " %"))
            parts.append(f"lleva {lasting(time.monotonic() - self.since)}")
            if self.signing_ahead or self.unsigned:  # Sin cuenta aún no se envía nada. Se dice cuando la haya.
                return " · ".join(parts) + ". " + (APPROVE if self.signing_ahead else (
                    f"{ai_agents.NAMES[self.unsigned]} no tiene la sesión iniciada: conéctala o usa "
                    f"{ai_agents.NAMES[self.other]} mientras se transcribe")), WARNING
            if self.coming:
                sends = f" {self._privacy()}"
            return " · ".join(parts) + ("." + sends if sends else ""), TEXT
        if error and error["state"] == "cancelled":
            return " ".join(f"Detenido en «{title}». {error['message']}{kept}{sends}".split()), WARNING
        if error and error["state"] == "waiting":
            if self.switched:
                return f"Ahora está elegido {ai_agents.NAMES[self.agent]}. Pulsa Continuar.{sends}", WARNING
            return error["message"] + sends, WARNING
        if error:
            return f"«{title}» no ha terminado · {error['message'].rstrip('.')}.{kept}{sends}", ERROR
        paced = f"El ritmo ahora es {flow.PACES[self.pace]}. Pide otra propuesta para usarlo"
        if not doc["finished_at"]:
            why = doc["steps"][step]["note"]
            if why and why != flow.ABSENT:
                return f"Falta «{title}». {why}.{kept}{sends}", WARNING
            if self.outpaced:
                return f"{paced}.{sends}", WARNING
            return f"Falta «{title}».{kept}{sends}", MUTED
        left, cuts = self.count, self.unapplied
        if left or not self.w.codex.ready():
            parts = ["Listo para revisar" + (f" · {count(left, 'cosa', 'cosas')}" if left else "")]
            if cuts and not any(cut.get("enabled", True) for cut in self.w.trims.get("cuts", ())):
                parts.append("Aún no se ha cortado nada")
        elif file := self.delivered:
            parts = [f"Exportado · {file.name}"]
            if file.suffix.lower() == ".xml":
                parts.append("En Premiere: Archivo → Importar")
        else:
            parts = ["Todo revisado"]
            if cuts:
                parts.append(f"Falta{'' if cuts == 1 else 'n'} por aplicar {count(cuts, 'corte', 'cortes')}")
            elif self.concluded:
                parts.append("Ya puedes exportar el episodio y sacar los shorts")
        if self.question:
            parts.append("Falta decir quién sale en cada cámara")
        if lost := self.apart:
            parts.append(misplaced(lost[0]) if len(lost) == 1 else f"{len(lost)} micros están fuera de su sitio")
        if late := self.drifting:
            parts.append(f"{late[0]['label']} no va a la vez toda la toma" if len(late) == 1 else
                         f"{len(late)} micros no van a la vez toda la toma")
        if lost := self.silent:
            parts.append(silenced(lost[0]) if len(lost) == 1 else f"{len(lost)} micros dejan de oírse antes del final")
        if self.without_ai:
            said = self._privacy()
            parts.append("Sin propuesta de cortes de la IA" if not self.cuts else paced if self.outpaced else
                         "La IA no ha revisado la continuidad de los cortes propuestos")
            parts.append(f"Si la pides, {said[0].lower()}{said[1:-1]}")
        return ". ".join(parts), WARNING if self.question or self.apart else SUCCESS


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
            ("outsiders", "Ver apartados", owner.show_outsiders, False, "Cómo encaja cada archivo, cuáles se apartaron y por qué."),
            ("cameras", "Elegir cámaras", owner.ask, False, "Di quién sale en cada cámara."),
            ("skip", "Seguir sin IA", owner.skip_ai, False,
             "La transcripción no sale del Mac. No habrá propuesta de cortes."),
            ("connect", "Conectar y reintentar", owner.connect, True, "Abre el acceso a tu cuenta en el navegador."),
            ("use", "Usar otro", owner.use, False, "Pide los cortes a ese agente, con tu cuenta. Se recuerda para el próximo episodio."),
            ("retry", "Reintentar", owner.retry, True, "Repite solo este paso."),
            ("resume", "Continuar", owner.go_on, True, "Sigue desde el primer paso que falta."),
            ("ai", "Pedir a la IA", owner.use_ai, False, "Pide la propuesta de cortes, o termina de revisarla."),
            ("review", "Revisar", lambda: owner.w.review_list.open(), True, "Abre la lista «Por revisar»."),
            ("apply", "Aplicar cortes", owner.apply, True, "Lleva al timeline los cortes propuestos. ⌘Z lo deshace."),
            ("export", "Exportar…", owner.export, True, "Abre Salida para elegir Premiere, Final Cut o un video ya cortado."),
            ("finder", "Mostrar en Finder", owner.reveal, False, "Enseña el archivo exportado en su carpeta."),
            ("shorts", "Shorts…", lambda: owner.w.shorts.open(), False, "Busca los mejores momentos del episodio ya cortado."),
            ("cancel", "Cancelar", owner.cancel, False, "Detiene el paso. Lo terminado se conserva."),
            ("hide", "✕", owner.dismiss, False, "Quitar esta franja. No borra nada."),
        )):
            control = self.actions[name] = button(frame, title, lambda a=action: self._click(a), tip=tip)
            if primary:
                control.configure(fg_color=ACCENT, hover_color=ACCENT_HOVER)
            control.place_at = dict(row=0, column=3 + i, padx=(6, 0), pady=4)
        self.last = 3 + len(self.actions)  # La columna que deja aire tras el último botón.
        ctk.CTkFrame(frame, width=6, height=1, fg_color="transparent").grid(row=0, column=self.last)
        self._clicked = -1.0
        self._drawn = None  # Lo último que se pintó. Cada segundo se mira y casi nunca cambia.
        self._alone = False  # La franja, o la del agente, es la única que enseña el avance y «Cancelar».
        self._said = None  # (aviso, cómo estaba el flujo al darlo, hasta cuándo se ve)
        frame.bind("<Configure>", lambda _e: self._fit())
        for change in ("<Map>", "<Unmap>"):  # Al ir a Manual o a Ajustes, y al volver.
            tk.Frame.bind(parent, change, lambda _e: self.refresh(), add=True)

    def _click(self, action):
        """El segundo clic de un doble clic cae en el botón que ha ocupado ese sitio, y nadie lo ha pedido."""
        if time.monotonic() - self._clicked > DOUBLE_CLICK:
            self.flow.press(action)
            self._clicked = time.monotonic()

    def _about(self, step):
        doc = self.flow.doc
        row = doc["steps"][step] if doc else {"state": "pending", "note": ""}
        state = self._drawn[1][step] if self._drawn else row["state"]  # Lo mismo que dice su color.
        said = {"pending": "pendiente", "running": "en marcha", "waiting": "esperando", "done": "hecho",
                "skipped": "no hace falta", "failed": "no ha terminado", "cancelled": "detenido"}[state]
        return f"{flow.STEPS[step]} · {said}" + (f"\n{row['note']}" if row["note"] else "")

    def _paced(self, label):
        owner = self.flow
        owner.press(lambda: owner.set_pace(label.removeprefix("Ritmo · ")))
        self.pace.set("Ritmo · " + flow.PACES[owner.pace])

    def visible(self):
        """Qué botones tocan ahora."""
        owner, doc = self.flow, self.flow.doc
        error = doc["error"] or {}
        stopped, step = error.get("state"), error.get("step")
        ended = bool(doc["finished_at"])
        # Lo siguiente es pedir la propuesta. Con cortes de otro ritmo no hay nada que saltarse: siguen ahí.
        asking = flow.missing(doc) == "proposal" and bool(error or not owner.cuts or not owner.outpaced)
        switched, unsigned = owner.switched, bool(owner.unsigned)
        signed_out = stopped == "waiting" and step == "proposal" and not switched
        # Quien solo tiene uno de los dos puede no tener ni el programa del otro. Eso es un fallo y no una sesión que falta.
        unreachable = stopped == "failed" and step == "proposal" and not owner.w.codex.catalogs.get(owner.agent)
        return {
            "outsiders": bool(owner.outsiders or owner.apart or owner.drifting or owner.silent),
            "cameras": bool(owner.question) and not owner.running and not error,
            "skip": doc["options"]["ai"] and not owner.stopping and not ended
            and doc["steps"]["proposal"]["state"] not in flow.SETTLED and (owner.running or asking),
            "connect": signed_out or unsigned,
            "use": signed_out or unsigned or unreachable or owner.signing_ahead,
            "retry": stopped == "failed",
            "resume": not owner.running and not ended
            and (stopped in (None, "cancelled") or stopped == "waiting" and (step != "proposal" or switched)),
            "ai": owner.without_ai,
            "review": owner.count > 0,
            "apply": not owner.count and owner.unapplied > 0,
            "export": owner.concluded and not owner.delivered,
            "finder": bool(owner.delivered),
            # A 1020 px no caben con «Mostrar en Finder», y sin saber quién sale en cada cámara los shorts pueden esperar.
            "shorts": owner.concluded and not (owner.delivered and owner.question),
            "cancel": owner.running,
            "hide": not owner.running,
        }

    def refresh(self):
        owner, doc = self.flow, self.flow.doc
        shown = bool(doc and (owner.running or not doc["seen"])) and not owner.covered
        look = None
        if shown:
            states = {step: row["state"] for step, row in doc["steps"].items()}
            if not owner.running:  # El flujo ya hizo su parte, pero a la persona le queda la suya.
                states["review"] = ("pending" if not doc["finished_at"] else
                                    "running" if owner.count or not owner.w.codex.ready() else states["review"])
            if self._said and (self._said[1] != self._now() or time.monotonic() > self._said[2]):
                self._said = None
            message = (self._said[0], WARNING) if self._said else owner.message()
            visible = self.visible()
            look = message, states, owner.pace, visible, self.titles(visible), owner.stopping
        fresh = look and look != self._drawn
        if fresh:
            self._draw(*look)
        self._drawn = look
        grid_when(self.frame, shown, row=1, column=0, sticky="ew", padx=12, pady=(0, 6))
        if fresh:
            self._fit()
        # Mientras se espera a la cuenta puede haber otro trabajo, como exportar. Ese se sigue y se cancela arriba.
        # En Manual y en Ajustes no hay franja, y la cabecera es lo único que cuenta cómo va.
        alone = bool(owner.running and (shown or owner.covered) and owner.w.f.winfo_ismapped()
                     and not (owner.account and owner.w.processing))
        if alone != self._alone:
            self._alone = alone
            owner.w.activity.hush(alone)

    def titles(self, visible):
        """Los nombres que dependen de lo que hay."""
        owner = self.flow
        found = {"outsiders": apart(owner.outsiders) or "Ver sincronía",
                 "resume": "Pedir otra propuesta" if owner.again and not owner.switched else "Continuar",
                 "connect": "Conectar" if owner.running else "Conectar y reintentar"}
        if visible["use"]:
            found["use"] = f"Usar {ai_agents.NAMES[owner.other]}"
        return found

    def _draw(self, message, states, pace, visible, titles, stopping):
        self.text.configure(text=message[0], text_color=message[1])
        for step, label in self.steps.items():
            label.configure(text_color=self.COLORS.get(states[step], MUTED), font=self.fonts[states[step] == "running"])
        self.pace.set("Ritmo · " + flow.PACES[pace])
        enabled(self.pace, not self.flow.paced)
        for name, on in visible.items():
            grid_when(self.actions[name], on, **self.actions[name].place_at)
        for name, title in titles.items():
            self.actions[name].configure(text=title)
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
            self.text.grid(row=1, column=0, columnspan=self.last + 1, padx=(10, 188), pady=(0, 4))
            self.pace.grid(row=1, column=1, columnspan=self.last, padx=(0, 6), pady=(0, 4), sticky="e")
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
