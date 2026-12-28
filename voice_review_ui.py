"""Carriles de voz en Fuente. Las correcciones se aplican al texto, nunca al medio."""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from editorial_io import explain, format_time
from voice_review import REJECT, UNKNOWN, lost_text, voice_name

COLORS = ("#206c62", "#365a99", "#84487d", "#88612e", "#59549d", "#2f677e", "#854c4c")
HEIGHT = 32


class VoiceLanes:
    def __init__(self, workspace):
        self.w = workspace
        self.review = None
        self.selection = None
        self.selected_track = None
        self.window = None
        self.preview = None
        self.looped = None  # El rango que puso «Escuchar en bucle», en segundos de Fuente.

    def load(self, review):
        self.close()
        self.review = review
        self.selection = None
        if review:
            if review.error:
                self.w._append_log(review.error)
                self.w.f.after(1, self.w.editor.status, review.error)  # Al terminar de abrir, que si no lo taparía.
            elif review.unsolved():
                self.w.f.after(1, self._tell_lost)
            self.w.angles.follow_voices()
            self.refresh()

    def waiting(self):
        """Las correcciones perdidas que faltan por repetir, sin las que la persona ya marcó como vistas."""
        lost = self.review.unsolved()
        seen = self.w.review_list._read() if lost else ()  # Aún no hay lista si los recortes no han cargado.
        return [row for row, tid, _ in lost if f"voice:lost-{tid}-{round(row['t'] * 1000)}" not in seen]

    def _tell_lost(self):
        if self.review and (lost := self.waiting()):
            self.w.editor.status(lost_text(lost))

    @property
    def master(self):
        return self.review.master if self.review else self.w.layers.store.master

    def refresh(self):
        w = self.w
        self.selection = None
        w.inspector.editing.refresh_selection()
        self.colors = {
            key: COLORS[i % len(COLORS)]
            for i, key in enumerate(k for k in self.review.labels if k not in (UNKNOWN, REJECT))
        }
        self.colors.update({REJECT: "#4c353a", UNKNOWN: "#62656c"})
        rows = self.master["conversation"]["utterances"]
        w._lines = sorted(
            (u for u in rows if not u.get("duplicate_secondary")), key=lambda u: u["t_ini"]
        )
        w._line_starts = [u["t_ini"] for u in w._lines]
        w._line_index = None
        if w.transcript:
            w.transcript.reload()
        w.angles.edited()
        w.editor._redibujar()

    def lanes(self):
        if not self.review:
            return []
        return [
            {
                "nombre": "voice:" + tid,
                "alto": HEIGHT,
                "title": f"Voz {tid} · {self.master['tracks'][tid]['label']}",
                "swatch": self.colors.get(self.review.lanes[tid].rows[0]["voice"], "#54667c"),
                "dibujar": lambda c, g, y, t=tid: self.draw(t, c, g, y),
                "gesto": lambda phase, e, g, y, t=tid: self.gesture(t, phase, e, g),
            }
            for tid in self.review.lanes
        ]

    def draw(self, tid, canvas, g, y):
        editor = self.w.editor
        start, span = editor.view
        canvas.create_rectangle(g[0], y, sum(g), y + HEIGHT, fill="#151c24", outline="#2a3440")
        right = g[0] - 1
        for row in self.review.lanes[tid].visible(start, start + span):
            a = max(g[0], editor._t2x(row["t_ini"], g))
            b = min(sum(g), max(a + 2, editor._t2x(row["t_fin"], g)))
            selected = row is self.selection
            if not selected and b <= right:
                continue
            right = b
            who = row["voice"]
            color = self.colors.get(who, "#525b6a")
            edge = (
                "#f4faff"
                if selected
                else "#ffbe5b"
                if row["risk"]
                else "#62e7ac"
                if row["edited"]
                else "#121a22"
            )
            canvas.create_rectangle(
                a,
                y + 3,
                b,
                y + HEIGHT - 3,
                fill=color,
                outline=edge,
                width=2 if selected or row["risk"] else 1,
                tags="voice-turn",
            )
            if who == REJECT:
                canvas.create_line(a, y + HEIGHT / 2, b, y + HEIGHT / 2, fill="#ff8490")
            if b - a >= 34:
                prefix = (
                    "× " if who == REJECT else "✓ " if row["edited"] else "⚠ " if row["risk"] else ""
                )
                label = prefix + self.review.labels.get(who, who) + " · " + row["text"]
                n = int((b - a - 8) / 8)
                canvas.create_text(
                    a + 5,
                    y + HEIGHT / 2,
                    anchor="w",
                    text=label if len(label) <= n else label[: n - 1] + "…",
                    fill="#f3fbff",
                    font=("TkDefaultFont", 10, "bold"),
                )

    def hit(self, e):
        if not self.review:
            return None
        editor = self.w.editor
        lane = editor._carril_en(e.y)
        g = editor._tl_geo()
        if not lane or not g or not lane[0]["nombre"].startswith("voice:"):
            return None
        tid = lane[0]["nombre"].split(":", 1)[1]
        row = self.review.lanes[tid].at(editor._x2t(e.x, g))
        return (tid, row) if row else None

    def hover(self, e):
        found = self.hit(e)
        if not found:
            return False
        tid, row = found
        who = row["voice"]
        self.w.layers.draft.leave()  # Ese carril no se entera de que el puntero salió hacia aquí.
        badge = (
            "descartado"
            if who == REJECT
            else "corregido"
            if row["edited"]
            else "revisar"
            if row["risk"]
            else "voz"
        )
        self.w.layers.detail.show(
            {"name": f"Voz {tid}", "layer_id": "voice:" + tid, "color": self.colors.get(who)},
            {
                "item_id": row["word_ids"][0],
                "state": badge,
                "label": self.review.labels.get(who, who),
                "comment": row["text"],
                "ranges": [row],
                "voice": True,
            },
            selected=row is self.selection,
        )
        self.w.editor.tl.configure(cursor="hand2")
        return True

    def select(self, tid, row):
        if self.w.layers.selected or self.w.layers.draft.selected:
            self.w.layers.clear_selection()
        self.selection = row
        self.selected_track = tid
        self.w.layers.sync_detail()
        self.w.inspector.editing.refresh_selection()

    def gesture(self, tid, phase, event, g):
        if phase not in ("press", "doble"):
            return True
        editor = self.w.editor
        t = editor._x2t(event.x, g)
        row = self.review.lanes[tid].at(t)
        self.select(tid, row)
        if phase == "doble" and row:
            self.dialog(tid, row)
        else:
            editor._mover_playhead(row["t_ini"] if row else t)
            editor._dibujar_timeline()
            if row:
                self.hover(event)
                editor.status(
                    "Doble clic para corregir la voz · Clic derecho para escuchar o marcar un falso positivo."
                )
        return True

    def menu(self, event, menu):
        found = self.hit(event) if event else None
        if not found:
            return False
        tid, row = found
        self.select(tid, row)
        self.w.editor._dibujar_timeline()
        menu.add_command(label="Corregir voz…", command=lambda: self.dialog(tid, row))
        menu.add_command(label="Escuchar en bucle", command=lambda: self.listen(row))
        if row["voice"] in self.review.names and not row["edited"]:
            menu.add_command(
                label="Nombrar esta voz en toda la pista…", command=lambda: self.rename(row["voice"])
            )
        if row["voice"] != REJECT:
            menu.add_command(
                label="Marcar falso positivo", command=lambda: self.change(row["word_ids"], REJECT)
            )
        if row["edited"]:
            menu.add_command(
                label="Restaurar detección", command=lambda: self.change(row["word_ids"], None)
            )
        return True

    def listen(self, row):
        editor = self.w.editor
        start, end = editor.line_time(row["t_ini"]), editor.line_time(row["t_fin"])
        if end - start < 0.05:
            editor.status("Este tramo está recortado. Vuelve a Original para escucharlo.")
            return False
        editor._set_loop(start, end)
        self.looped = self.w.program.loop()
        editor._play(reiniciar=True, desde=start)
        return True

    def unloop(self):
        """Quita el rango de «Escuchar en bucle». El que alguien fijó en la regla se queda."""
        editor, looped, self.looped = self.w.editor, self.looped, None
        if looped and self.w.program.loop() == looped:
            editor.loop = None
            editor._dibujar_timeline()

    def restore(self, edits, named=None):
        self.review.save(edits)
        self.w.angles.follow_voices(save=True, named=named)
        self.refresh()

    def rename(self, speaker):
        review = self.review
        from project_ui import Prompt

        name = Prompt(self.w.f.winfo_toplevel(), "Nombrar voz", "Nombrar voz",
                      "Se aplicará a todos los tramos de esta voz sin corregir.", review.names[speaker],
                      read=lambda text: voice_name(text)[1:]).ask()
        if name is not None and self.review is review:
            try:
                self.commit(review.change_name(speaker, name), (speaker, review.speaker_id(voice_name(name))))
            except ValueError as error:
                self.w.editor.status(str(error))

    def change(self, ids, target):
        return self.commit(self.review.changed(ids, target))

    def commit(self, edits, named=None):
        w = self.w
        if not w.projects.ready():
            return False
        if not self.review or self.review.error:
            w.editor.status("Revisa el archivo de correcciones de voz antes de editar.")
            return False
        try:
            if edits == self.review.edits:
                return True
            w.layers.transact("corregir voz", ["voices"] + ["angles"] * (w.angles.doc is not None),
                              lambda: self.restore(edits, named))
            w.layers._after_write()
            w.editor.status(
                "Corrección de voz guardada · El audio se conserva. Deshacer revierte el cambio."
            )
            return True
        except (OSError, ValueError) as error:
            w.editor.status("No se pudo guardar la corrección de voz · " + explain(error))
            return False

    def stop_preview(self):
        if self.preview is None:
            return
        editor = self.w.editor
        previous, self.preview = self.preview, None
        if editor.info is not previous[0]:
            return
        if editor._playback_activo():
            editor._play()
        editor.loop = previous[1]
        editor._dibujar_timeline()

    def close(self):
        self.stop_preview()
        if self.window:
            self.window.destroy()
            self.window = None

    def dialog(self, tid, row):
        if not self.w.projects.ready():
            return
        self.close()
        review = self.review
        win = self.window = ctk.CTkToplevel(self.w.f)
        win.title("Corregir voz · Transcriptor")
        win.transient(self.w.f.winfo_toplevel())
        win.geometry("620x400")
        win.minsize(560, 395)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        track = self.master["tracks"][tid]["label"]
        head = f"{track}   ·   {format_time(row['t_ini'])} – {format_time(row['t_fin'])}"
        ctk.CTkLabel(win, text=head, font=ctk.CTkFont(size=14, weight="bold")).pack(
            anchor="w", padx=18, pady=(12, 2)
        )
        ctk.CTkLabel(
            win,
            text="Selecciona palabras para corregir solo esa parte o deja el texto sin seleccionar para todo el tramo.",
            wraplength=520,
            justify="left",
        ).pack(anchor="w", padx=18)
        box = tk.Text(
            win,
            wrap="word",
            bg="#1c242d",
            fg="#edf4ff",
            selectbackground="#316eb9",
            inactiveselectbackground="#316eb9",
            selectforeground="white",
            padx=10,
            pady=8,
            exportselection=False,
            highlightthickness=0,
            height=4,
            font=("TkDefaultFont", 14),
        )
        box.pack(fill="both", expand=True, padx=18, pady=8)
        bounds = []
        for wid in row["word_ids"]:
            if bounds:
                box.insert("end", " ")
            start = box.index("end-1c")
            box.insert("end", review.words[wid]["text"].strip())
            bounds.append((wid, start, box.index("end-1c")))
        box.configure(state="disabled")
        choices = {
            f"{value} · {key}": key
            for key, value in review.labels.items()
            if key not in (UNKNOWN, REJECT) and not key.startswith("@")
        }
        choices.update({v: k for k, v in review.labels.items() if k.startswith("@")})
        choices.update(
            {"Sin identificar": UNKNOWN, "Falso positivo": REJECT, "Restaurar detección": None}
        )
        combo = ctk.CTkComboBox(win, values=list(choices), height=32)
        combo.pack(fill="x", padx=18)
        combo.set(
            next((name for name, key in choices.items() if key == row["voice"]), "Sin identificar")
        )
        ctk.CTkLabel(
            win,
            text="Elige una voz o escribe otro nombre. Falso positivo omite el texto sin cortar audio.",
            text_color="#a9bbc9",
            wraplength=510,
            justify="left",
        ).pack(anchor="w", padx=18, pady=4)
        actions = ctk.CTkFrame(win, fg_color="transparent")
        actions.pack(fill="x", padx=18, pady=(6, 16))

        def save():
            if review is not self.review or self.w.montage.mode == "montage":
                self.close()
                return
            limits = box.tag_ranges("sel")
            ids = [
                wid
                for wid, a, b in bounds
                if not limits or (box.compare(a, "<", limits[1]) and box.compare(b, ">", limits[0]))
            ]
            name = combo.get().strip()
            try:
                if not ids:
                    raise ValueError("Selecciona al menos una palabra.")
                target = choices[name] if name in choices else voice_name(name)
                if self.change(ids, target):
                    self.close()
            except ValueError as error:
                self.w.editor.status(str(error))

        def listen():
            if self.preview is None:
                before = self.w.editor.info, self.w.editor.loop
                if self.listen(row):
                    self.preview = before
                    play.configure(text="Detener")
            else:
                self.stop_preview()
                play.configure(text="Escuchar en bucle")

        play = ctk.CTkButton(actions, text="Escuchar en bucle", command=listen)
        play.pack(side="left")
        ctk.CTkButton(actions, text="Guardar", fg_color="#237b61", command=save).pack(side="right")
        ctk.CTkButton(actions, text="Cancelar", width=90, fg_color="#374453", command=self.close).pack(
            side="right", padx=8
        )
        win.bind("<Command-Return>", lambda _: save())
        win.grab_set()
