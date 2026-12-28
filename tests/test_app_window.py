"""La ventana de verdad, recién abierta y sin proyecto, en otro proceso y con otra carpeta personal."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import medios

OPEN = """
import os, sys
def audit(event, args):
    if event == "subprocess.Popen" and str(args[1][0]).rsplit("/")[-1] in ("claude", "codex"):
        raise PermissionError("Las pruebas no abren ningún agente.")
sys.addaudithook(audit)
from app import App
app = App()
app.geometry("1180x760+20+40")
app.update()
errors = []
app.report_callback_exception = lambda *error: errors.append(repr(error[1]))
def send(widget, *events, **options):
    widget.focus_force()
    app.update()
    for event in events:
        widget.event_generate(event, **options)
    app.update()
"""


@unittest.skipUnless(sys.platform == "darwin", "solo macOS")
class AppWindowTests(unittest.TestCase):
    def run_app(self, code):
        """Las líneas que imprime `code`, que se ejecuta con la app abierta."""
        with tempfile.TemporaryDirectory() as folder:
            env = {**os.environ, "HOME": folder, "TRANSCRIPTOR_ROOT": folder, "PYTHONDONTWRITEBYTECODE": "1"}
            run = subprocess.run([sys.executable, "-c", OPEN + code + "\nprint(errors, flush=True)\nos._exit(0)"], env=env,
                                 cwd=Path(medios.__file__).parent, capture_output=True, text=True, timeout=40)
        *said, errors = run.stdout.splitlines() or [""]
        self.assertEqual(errors, "[]", run.stderr[-2000:])
        return said

    def test_the_menu_of_the_header_closes_with_escape_and_outside_it(self):
        said = self.run_app("""
button, timeline, click = app.menu_btn._canvas, app.automatico.editor.tl, ("<Enter>", "<ButtonPress-1>", "<ButtonRelease-1>")
app.automatico.agent.open = lambda: None
agent = app.header.grid_slaves(row=0, column=3)[0]._canvas
for widget, events in ((button, click), (timeline, ["<Escape>"]), (timeline, click), (app.automatico.editor.canvas, click),
                       (agent, click), (app.version_label._label, click)):
    if not app.menu_panel.winfo_ismapped():
        send(button, *click, x=9, y=9)
    assert app.menu_panel.winfo_ismapped()
    send(widget, *events, x=9, y=9)
    print(app.menu_panel.winfo_ismapped())
""")
        self.assertEqual(said, ["0", "0", "0", "0", "0", "1"])  # Dentro de él sigue abierto.

    def test_escape_still_reaches_the_timeline_and_the_settings(self):
        said = self.run_app("""
editor = app.automatico.editor
editor.info = {"duracion": 1.0}
editor.ejecutar = lambda action, event=None: print(action) or True
for _ in range(2):  # Antes y después de abrir y cerrar el menú ⋮.
    send(editor.tl, "<Escape>")
    app._toggle_menu()
    send(editor.tl, "<Escape>")
    print(app.menu_panel.winfo_ismapped())
app._abrir_ajustes()
app.keymap_settings.record("view.fit")
send(app, "<Escape>")
print(app.keymap_settings.recording)
""")
        self.assertEqual(said, ["edit.deselect", "0", "edit.deselect", "0", "False"])

    def test_the_help_of_every_setting_fits_in_the_smallest_window(self):
        said = self.run_app("""
app.mode_switch.set("Manual")
app._cambiar_modo("Manual")
app.tabs.set("Limpiar audio")
app.geometry("1020x670")
app.update()
for slider in (app.g_pre, app.g_post, app.g_mingap, app.g_attack, app.g_release, app.g_floor, app.g_short):
    hint = slider._row[-1]._label
    assert hint.winfo_ismapped() and hint.winfo_width() > 50
    if hint.winfo_reqwidth() > hint.winfo_width():
        print(hint.cget("text"))
""")
        self.assertEqual(said, [])

    def test_a_shortcut_of_the_menus_can_be_recorded_for_another_action(self):
        said = self.run_app("""
import keymap
from tkinter import filedialog
filedialog.askopenfilename = lambda **options: print(options["title"])
app._abrir_ajustes()
app.update()
settings = app.keymap_settings
settings.record("view.fit")
app.focus_force()
app.update()
app.event_generate("<Command-o>")
app.update()
print(settings.recording, *keymap.current().chords("view.fit"))
""")
        self.assertEqual(said, ["False Ctrl+O"])

    def test_leaving_the_settings_stops_waiting_for_the_key(self):
        said = self.run_app("""
import keymap
app._abrir_ajustes()
app.keymap_settings.record("view.fit")
app._volver_de_ajustes()
send(app, "<Key-m>")
print(app.keymap_settings.recording, *keymap.current().chords("view.fit"))
""")
        self.assertEqual(said, ["False Shift+Z"])

    def test_without_media_a_button_says_what_is_missing(self):
        said = self.run_app("""
w = app.automatico
for bar, label in ((w.mode_bar, "Montaje"), (w.program.button, "Con cortes")):
    bar.set(label)
    bar.cget("command")(label)
    app.update()
    print(w.editor.lbl_status.cget("text"), "·", bar.get())
file = app.nametowidget(app.editor_menu.entrycget("Archivo", "menu"))
for project in (None, object()):
    w.projects.current = project
    app.tk.call(file.cget("postcommand"))
    print(*(file.entrycget(entry, "state") for entry in ("Recuperar versión…", "Carpeta del proyecto…", "Guardar como…")))
""")
        self.assertEqual(said, ["Importa medios para usar Montaje. · Fuente",
                                "Importa medios para ver el episodio con cortes. · Original",
                                "disabled normal normal", "normal disabled normal"])


if __name__ == "__main__":
    unittest.main()
