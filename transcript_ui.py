"""Search the recording transcript and map text selections to its original clock."""

from __future__ import annotations

import tkinter as tk
import unicodedata
from bisect import bisect_left

import customtkinter as ctk

from editorial_io import format_time


def normalize(text):
    decomposed = unicodedata.normalize("NFD", text.casefold())
    return " ".join(
        "".join(c for c in decomposed if not unicodedata.combining(c)).split()
    )


def display(text):
    return " ".join((text or "").split())


class TranscriptIndex:
    """Index search strings once. Expand character offsets only for the visible page."""

    def __init__(self, master, rows):
        self.rows = rows
        self.words = {
            w["word_id"]: w
            for track in master["tracks"].values()
            for w in track["words"]
        }
        self.names = []
        self.search = []
        for row in rows:
            track = master["tracks"][row["track_id"]]["label"]
            speaker = (
                master.get("speakers", {}).get(row.get("speaker_id"), {}).get("label")
            )
            if row.get("unidentified"):
                speaker = "Sin identificar"
            name = display(
                f"{track} · {speaker}" if speaker and speaker != track else track
            )
            self.names.append(name)
            self.search.append(normalize(name + " " + self.sentence(row)))

    def tokens(self, row):
        return [self.words.get(wid) for wid in row.get("word_ids") or []]

    def sentence(self, row):
        return display(row.get("text")) or " ".join(
            display(w["text"]) for w in self.tokens(row) if w
        )

    def matches(self, text):
        query = normalize(text)
        return (
            [i for i, line in enumerate(self.search) if query in line] if query else []
        )

    def parts(self, index):
        """Retain verbatim punctuation. Fall back to the full turn for unaligned text."""
        row = self.rows[index]
        line = self.sentence(row)
        cursor = 0
        parts = []
        for word in self.tokens(row):
            token = display(word["text"]) if word else ""
            start = line.find(token, cursor) if token else -1
            if start < 0 or any(c.isalnum() for c in line[cursor:start]):
                break
            cursor = start + len(token)
            parts.append((start, cursor, word["t_ini"], word["t_fin"]))
        else:
            if parts and not any(c.isalnum() for c in line[cursor:]):
                return line, parts
        return line, [(0, len(line), row["t_ini"], row["t_fin"])]

    def selection(self, begin, end):
        """Half-open (turn, character) bounds. Nested speech can end after the last row."""
        spans = []
        for i in range(max(0, begin[0]), min(len(self.rows), end[0] + 1)):
            for left, right, a, b in self.parts(i)[1]:
                if (i, left) < end and (i, right) > begin:
                    spans.append((a, b))
        if spans:
            return min(a for a, _ in spans), max(b for _, b in spans)
        return None


class Transcript:
    PAGE = 60

    def __init__(self, workspace):
        self.w = workspace
        self.index = TranscriptIndex(workspace.voices.master, workspace._lines)
        self.page = -1
        self.highlight = None
        self.query = None
        self.matches = []
        self.match = None
        self.win = win = ctk.CTkToplevel(workspace.f)
        win.title("Transcripción · Fuente")
        win.geometry("760x590")
        win.minsize(610, 360)
        win.transient(workspace.f.winfo_toplevel())
        win.configure(fg_color="#161b22")
        win.grid_columnconfigure(0, weight=1)
        win.grid_rowconfigure(1, weight=1)

        def bar(row):
            frame = ctk.CTkFrame(win, fg_color="transparent")
            frame.grid(row=row, column=0, sticky="ew", padx=14, pady=10)
            return frame

        def button(frame, title, callback, color="#303c4b"):
            btn = ctk.CTkButton(
                frame,
                text=title,
                width=34,
                height=29,
                fg_color=color,
                hover_color="#3d566d",
                command=callback,
            )
            btn.pack(side="left", padx=3)
            return btn

        top = bar(0)
        self.entry = ctk.CTkEntry(top, placeholder_text="Buscar texto o hablante")
        self.entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.entry.bind("<Return>", lambda e: self.find(1))
        self.entry.bind("<Shift-Return>", lambda e: self.find(-1))
        self.count = ctk.CTkLabel(top, text="", width=92)
        self.count.pack(side="left")
        button(top, "Anterior", lambda: self.find(-1))
        button(top, "Siguiente", lambda: self.find(1))
        button(top, "Ir al cabezal", self.locate)

        frame = ctk.CTkFrame(win, fg_color="#101419", corner_radius=6)
        frame.grid(row=1, column=0, sticky="nsew", padx=14)
        self.text = text = tk.Text(
            frame,
            bg="#101419",
            fg="#e2e8f0",
            font=("TkDefaultFont", 14),
            padx=18,
            pady=12,
            wrap="word",
            spacing2=3,
            highlightthickness=0,
            bd=0,
            selectbackground="#35618a",
            inactiveselectbackground="#35618a",
            exportselection=False,
            state="disabled",
        )
        scroll = ctk.CTkScrollbar(frame, command=text.yview)
        scroll.pack(side="right", fill="y")
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", expand=True, fill="both")
        text.tag_configure(
            "clock",
            foreground="#7cdcc5",
            spacing1=12,
            spacing3=4,
            font=("TkDefaultFont", 12, "bold"),
        )
        text.tag_bind("clock", "<Button-1>", self.click)
        text.tag_bind("clock", "<Enter>", lambda e: text.configure(cursor="hand2"))
        text.tag_bind("clock", "<Leave>", lambda e: text.configure(cursor="xterm"))
        text.tag_configure("hit", background="#594822", foreground="#fff2bf")
        text.tag_configure("head", background="#25433f")
        text.tag_raise("sel")
        bottom = bar(2)
        self.prev = button(bottom, "‹", lambda: self.show(self.page - 1))
        self.status = ctk.CTkLabel(bottom, text="", width=92, text_color="#bdcad9")
        self.status.pack(side="left")
        self.next = button(bottom, "›", lambda: self.show(self.page + 1))
        button(bottom, "Ver Markdown", workspace._conversation_file)
        button(bottom, "Marcar rango", self.mark)
        button(bottom, "Preparar en IA", lambda: self.mark(codex=True), "#24534f")
        self.hint = ctk.CTkLabel(
            win,
            text="Pulsa un tiempo para ir a Fuente o selecciona texto para marcar un rango.",
            text_color="#a8bacb",
            anchor="w",
            font=ctk.CTkFont(size=12),
        )
        self.hint.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 8))
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self.close)
        win.bind("<Command-f>" if workspace.editor.aqua else "<Control-f>", self.focus)
        self.locate()
        win.after(90, self.focus)

    def reload(self):
        if not self.w._lines:
            self.close()
            return
        self.index = TranscriptIndex(self.w.voices.master, self.w._lines)
        self.query = self.highlight = self.match = None
        self.matches = []
        self.page = -1
        self.locate()
        self.count.configure(text="")

    def close(self, _event=None):
        self.w.transcript = None
        self.win.destroy()
        self.w.editor.tl.focus_set()
        return "break"

    def focus(self, _event=None):
        self.win.deiconify()
        self.win.lift()
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        return "break"

    def show(self, page):
        start = page * self.PAGE
        if not 0 <= start < len(self.index.rows):
            return
        self.page = page
        stop = min(start + self.PAGE, len(self.index.rows))
        self.prev.configure(state="normal" if page else "disabled")
        self.next.configure(
            state="normal" if stop < len(self.index.rows) else "disabled"
        )
        self.status.configure(
            text=f"{page + 1} / {(len(self.index.rows) - 1) // self.PAGE + 1}"
        )
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        for i in range(start, stop):
            row = self.index.rows[i]
            title = f"{format_time(row['t_ini'])}    {self.index.names[i]}"
            self.text.insert("end", title + "\n", "clock")
            self.text.insert("end", self.index.sentence(row) + "\n", ())
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)
        self.highlight = None
        self.update(self.w.editor.t_play)

    def line(self, index):
        return (index % self.PAGE) * 2 + 1

    def update(self, time):
        index = self.w._audio_index(time)
        if index == self.highlight:
            return
        self.highlight = index
        self.text.tag_remove("head", "1.0", "end")
        if index is not None and index // self.PAGE == self.page:
            line = self.line(index)
            self.text.tag_add("head", f"{line}.0", f"{line}.end")

    def locate(self):
        index = self.w._audio_index(self.w.editor.t_play)
        self.reveal(index if index is not None else 0)

    def reveal(self, index):
        if index // self.PAGE != self.page:
            self.show(index // self.PAGE)
        self.text.see(f"{self.line(index)}.0")

    def find(self, direction):
        query = self.entry.get()
        self.text.tag_remove("hit", "1.0", "end")
        if not normalize(query):
            self.query = None
            self.count.configure(text="")
            return "break"
        if query != self.query:
            self.query = query
            self.matches = self.index.matches(query)
            current = self.w._audio_index(self.w.editor.t_play) or 0
            self.match = bisect_left(self.matches, current) - int(direction < 0)
        else:
            self.match += direction
        if not self.matches:
            self.count.configure(text="Sin resultados")
            return "break"
        self.match %= len(self.matches)
        i = self.matches[self.match]
        self.count.configure(text=f"{self.match + 1} / {len(self.matches)}")
        self.text.tag_remove("sel", "1.0", "end")
        self.reveal(i)
        line = self.line(i)
        self.text.tag_add("hit", f"{line + 1}.0", f"{line + 1}.end")
        self.jump(self.index.rows[i]["t_ini"])
        return "break"

    def click(self, event):
        line = int(self.text.index(f"@{event.x},{event.y}").split(".")[0])
        i = self.page * self.PAGE + (line - 1) // 2
        self.jump(self.index.rows[i]["t_ini"])

    def jump(self, start):
        if self.w.sources.loading:
            return
        if self.w.montage.mode != "source":
            self.w.set_mode("source")
        editor = self.w.editor
        editor._mover_playhead(editor.line_time(start))

    def mark(self, codex=False):
        def position(pos):
            line, char = map(int, self.text.index(pos).split("."))
            return self.page * self.PAGE + (line - 1) // 2, (
                char if line % 2 == 0 else 0
            )

        if not self.w.projects.ready():
            self.hint.configure(text="Espera a que termine la operación en curso.")
            return
        selection = self.text.tag_ranges("sel")
        span = self.index.selection(*map(position, selection)) if selection else None
        if not span or span[1] - span[0] < 0.05:
            self.hint.configure(
                text="Selecciona palabras de la transcripción para marcar el rango."
            )
            return
        self.w.program.set(False)  # The range is in seconds of Fuente, also what a cut takes away.
        self.jump(span[0])
        self.w.editor._set_loop(*span)
        self.hint.configure(
            text=f"Rango de Fuente    {format_time(span[0])} – {format_time(span[1])}"
        )
        if codex:
            studio = self.w.codex
            studio.auto = False
            studio.open("Podcast")
            if studio.win and studio.mode.get() == "Podcast":
                studio.region_only.select()
                studio.feedback.focus_set()
