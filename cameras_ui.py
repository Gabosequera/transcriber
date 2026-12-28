"""Add recordings to an episode that is already transcribed, and explain how each one fits."""

from __future__ import annotations

import customtkinter as ctk

from editorial_layers import clock

WARNING, MUTED = "#e6bc6a", "#a6b3c5"
DRIFTED = "Revisa el principio y el final. Si se nota, ajusta la velocidad de esa pista en Premiere."
DISPLACED = "Ya está transcrito y no se mueve solo. Quítalo y añádelo otra vez para que la app lo coloque."
STOPPED = "Desde ahí faltan sus palabras. Si tienes otra grabación de esa voz, añádela."


def coverage(camera, end):
    """Stretches of the episode without picture, ignoring joins too short to be seen."""
    import media_sequence as seq

    gaps, at = [], 0.0
    for _, start, stop in seq.spans(camera["parts"]):
        if start - at > seq.HOLD:
            gaps.append((at, min(start, end)))
        at = max(at, stop)
    if end - at > seq.HOLD:
        gaps.append((at, end))
    return [(a, b) for a, b in gaps if b > a]


def describe(info, state):
    """One entry per camera, then the microphones to check and the files that could not be placed."""
    report = {entry["path"]: entry for entry in state.get("sync", ())}
    outsiders = state.get("outsiders", ())
    outside = {entry["path"] for entry in outsiders}
    entries = []
    for n, camera in enumerate(info["videos"], 1):
        parts = camera["parts"]
        measured = [report[p["path"]] for p in parts if report.get(p["path"], {}).get("status") == "ok"]
        leads = any(report.get(p["path"], {}).get("status") == "reference" for p in parts)
        if not measured and not leads:
            continue
        start = parts[0]["offset"]
        lines = [f"Empieza {abs(start):.3f} s {'antes' if start < 0 else 'después'} del episodio"
                 if abs(start) >= 0.001 else "Empieza con el episodio"]
        if len(parts) > 1:
            lines[0] += f"  ·  {len(parts)} archivos en una sola pista"
        gaps = coverage(camera, info["duracion"])
        lines.append("Cubre todo el episodio" if not gaps else
                     "Sin imagen en " + ", ".join(f"{clock(a)} – {clock(b)}" for a, b in gaps[:3])
                     + (f" y {len(gaps) - 3} tramos más" if len(gaps) > 3 else ""))
        if leads:
            lines.append("Su sonido es la voz del episodio")
        if measured:
            lines.append(f"Sincronía por sonido  ·  {min(m['matches'] for m in measured)} coincidencias"
                         f"{' o más' if len(measured) > 1 else ''}"
                         f"  ·  error máximo {max(m['error_ms'] for m in measured):.1f} ms")
        entries.append({"title": f"V{n}   " + "  +  ".join(p["label"] for p in parts), "lines": lines,
                        "warning": bool(gaps)})
    by_hand = "Si quieres usarlo, añádelo desde el menú Secuencia, en la barra del Mac, y colócalo a mano."
    for entry in report.values():
        if entry.get("role") == "mic":
            lines = _microphone(entry)
            if lines:
                entries.append({"title": entry["label"], "lines": lines, "warning": entry["status"] != "moved"
                                or not entry.keys().isdisjoint(("drift", "stops", "parts"))})
        elif entry["status"] == "failed" and entry["path"] not in outside:
            entries.append({"title": entry["label"], "warning": True, "lines": [
                "No se ha añadido. " + entry["reason"], by_hand]})
        elif entry["status"] == "mismatch":
            entries.append({"title": entry["label"], "warning": True, "lines": [
                f"El sonido sitúa este micrófono a {entry['offset']:+.3f} s de su posición actual.",
                DISPLACED, *_drift(entry)]})
    for entry in outsiders:
        # A file that was never compared is unreadable, and placing it by hand would not help.
        status = report.get(entry["path"], {}).get("status")
        advice = {None: "Comprueba que se abre en otro programa y vuelve a importarlo.", "copy": None,
                  "mix": "Si la quieres como otra voz, añádela desde el menú Secuencia, en la barra del Mac."}.get(status, by_hand)
        entries.append({"title": entry["label"], "warning": status not in ("copy", "mix"),
                        "lines": ["Apartado del episodio. " + entry["reason"], *filter(None, [advice])]})
    return entries


def _drift(entry):
    return [f"Su reloj se separa {entry['drift']:.2f} s a lo largo de la toma. {DRIFTED}"] if "drift" in entry else []


def _microphone(entry):
    """What to say about a microphone. Nothing when it simply shares the clock of the others."""
    lines = {"moved": [f"Colocado a {entry['offset']:+.3f} s por el sonido de otra grabación." if entry.get("camera") else
                       f"Micrófono de otra grabadora. Colocado a {entry['offset']:+.3f} s por su sonido."],
             "unplaced": ["No se sabe dónde va. " + entry.get("reason", ""),
                          "Arrástralo a su sitio en el timeline o añade una cámara que grabara a la vez."],
             "silent": ["Sigue en el episodio sin comparar. " + entry.get("reason", ""),
                        "Comprueba que es la grabación correcta."]}.get(entry["status"], [])
    if entry["offset"] <= -0.04:
        lines.append(f"Sus primeros {-entry['offset']:.1f} s son anteriores al episodio y no se transcriben.")
    lines += _drift(entry)
    if "stops" in entry:
        lines.append(f"Deja de oírse en {clock(entry['offset'] + entry['stops'])} y no vuelve. {STOPPED}")
    if parts := entry.get("parts"):
        *names, last = [part["label"] for part in parts]
        lines.append((f"Parece la mezcla de {', '.join(names)} y {last}." if names else f"Suena casi igual que {last}.")
                     + " Si no es otra voz, quítala en «Pistas» para no oírla dos veces.")
    return lines


def heard(info):
    """The names of the camera tracks that are voices of the episode."""
    import media_sequence as seq

    rows = seq.tracks(info)
    mics = seq.microphones(rows)
    return [r["label"] for r in rows if r["kind"] == "audio" and r.get("voice", True) and r["path"] not in mics]


def _explain(state, cameras=()):
    """Where the sound comes from, and whether earlier work moved. `cameras` are the ones that are voices."""
    if state.get("operation") == "episode":
        leads = any(e["status"] == "reference" and e.get("role") != "mic" for e in state.get("sync", ()))
        return ("No hay micros sueltos, así que la voz sale de la cámara con mejor sonido." if leads else
                "Se usa el audio de los micrófonos; el de cámara solo ha servido para sincronizar.")
    kept = state.get("reused") and not state.get("speech_moved")
    start, place = "", "siguen en su sitio"
    if state.get("early"):
        from sequence_retime import tell

        start = f"El episodio empieza ahora {tell(state['lead'])} antes, con {state['early']}. "
        place = "se han movido con las voces"
    voices = any(e.get("role") == "mic" and e["status"] != "mix" for e in state.get("sync", ()))
    return (start + (f"La transcripción, los recortes, las zonas y las marcas {place}. " if kept else "")
            + ("Pulsa Reanudar en Audio para incluir las voces nuevas. " if voices else "")
            + (f"El sonido de {_and(cameras)} es voz del episodio." if cameras else
               "Se usa el audio de los micrófonos; el de cámara solo ha servido para sincronizar.") + " ⌘Z quita lo añadido.")


def _and(names):
    *rest, last = names
    return f"{', '.join(rest)} y {last}" if rest else last


class Cameras:
    def __init__(self, sources):
        self.sources = sources
        self.w = sources.w
        self.win = None

    @property
    def available(self):
        """Cameras adapt to an episode once its voices are transcribed."""
        return bool(self.w.result and self.w.info and self.w.info.get("sequence"))

    def pick(self):
        if not self.available:
            self.w.editor.status("Primero procesa las pistas de voz. Hasta entonces, usa ＋ Video y Sincronizar.")
            return
        self.sources.pick("video", cameras=True)

    def close(self):
        if self.win:
            self.win.destroy()
            self.win = None

    def show(self, state):
        w = self.w
        self.close()
        win = self.win = ctk.CTkToplevel(w.f, fg_color="#16191e")
        win.title("Sincronía del episodio")
        win.geometry("760x480")
        win.minsize(640, 340)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.transient(w.f.winfo_toplevel())  # Un clic en la app no la esconde detrás.
        for keys in ("<Escape>", "<Command-w>" if w.editor.aqua else "<Control-w>"):
            win.bind(keys, lambda _e: self.close())
        entries, cameras = describe(w.info, state), heard(w.info)
        ctk.CTkLabel(win, text="Sincronía del episodio", font=ctk.CTkFont(size=17, weight="bold")).pack(
            anchor="w", padx=16, pady=(14, 2))
        ctk.CTkLabel(win, text=_explain(state, cameras), text_color=MUTED, anchor="w", justify="left", wraplength=715).pack(
            fill="x", padx=16, pady=(0, 8))
        foot = ctk.CTkFrame(win, fg_color="transparent")
        foot.pack(side="bottom", fill="x", padx=16, pady=12)
        # En verde, lo que toca aquí: mirar y cerrar. Exportar casi siempre es para después de revisar.
        ctk.CTkButton(foot, text="Listo", width=90, command=self.close).pack(side="right")
        self.export_button = ctk.CTkButton(foot, text="Exportar a Premiere (.xml)…", width=210, fg_color="#343d49",
                                           command=self.export)
        self.export_button.pack(side="right", padx=8)
        if w.angles.available:
            ctk.CTkButton(foot, text="Elegir quién sale en cada una…", width=210, fg_color="#343d49",
                          command=self.assign).pack(side="right")
        if state.get("draft"):
            ctk.CTkButton(foot, text="Revisar borrador…", width=150, fg_color="#343d49",
                          command=self.review).pack(side="left")
            ctk.CTkLabel(win, text="Hay un borrador de Podcast sin aplicar. Aplícalo antes de exportar si quieres "
                         "que el timeline salga con sus recortes.", text_color=WARNING, anchor="w", justify="left",
                         wraplength=715).pack(side="bottom", fill="x", padx=16)
        if cameras and any(e.get("role") == "mic" and e["status"] in ("moved", "same") for e in state.get("sync", ())):
            line = ctk.CTkFrame(win, fg_color="transparent")
            line.pack(side="bottom", fill="x", padx=16, pady=(8, 0))
            ctk.CTkButton(line, text="Usar solo los micros", width=160, command=self.only_microphones).pack(side="right")
            ctk.CTkLabel(line, text=f"Si los micros graban a las mismas personas que {_and(cameras)}, cada frase saldrá dos "
                         "veces en el texto y en lo que exportes.", text_color=WARNING, anchor="w", justify="left",
                         wraplength=540).pack(side="left", fill="x", expand=True)
        body = ctk.CTkScrollableFrame(win, fg_color="#111317")
        body.pack(fill="both", expand=True, padx=14)
        for entry in entries:
            card = ctk.CTkFrame(body, fg_color="#22272f")
            card.pack(fill="x", padx=3, pady=3)
            ctk.CTkLabel(card, text=entry["title"], anchor="w", justify="left", wraplength=670,
                         text_color=WARNING if entry["warning"] else "#80b7ff",
                         font=ctk.CTkFont(size=13, weight="bold")).pack(fill="x", padx=11, pady=(7, 0))
            ctk.CTkLabel(card, text="\n".join(entry["lines"]), anchor="w", justify="left", wraplength=670,
                         text_color="#d5dde7").pack(fill="x", padx=11, pady=(1, 8))
        win.after(120, lambda: self.win is win and win.lift())

    def only_microphones(self):
        """Take away the sound of the cameras, as when the microphones are there from the beginning."""
        import media_sequence as seq

        if not self.w.projects.ready():
            return
        rows = self.sources.snapshot()
        kept = seq.without_guides(rows)
        if any(row.get("locked") for row in rows if row not in kept):
            self.w.editor.status("Desbloquea la pista antes de modificarla.")
            return
        self.close()
        self.sources.add([], rows=kept)

    def export(self):
        self.close()
        self.w.projects.export_timeline(".xml")

    def assign(self):
        self.close()
        self.w.angles.open()

    def review(self):
        self.close()
        self.w.codex.review_issue()
