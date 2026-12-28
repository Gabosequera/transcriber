"""Real Tk navigation, layout, cancellation and teardown without user data or models."""

import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def smoke():
    import customtkinter as ctk

    import hardware
    from app import App
    from inspector.state import EDITOR_MIN, MIN_WIDTH
    from inspector.theme import ACCENT, SURFACE_RAISED

    hardware._CONFIG.parent.mkdir(exist_ok=True, parents=True)
    hardware.set_(automatico_panel_visible=False, automatico_panel_width=398)
    app = App()
    failures = []
    app.report_callback_exception = lambda *args: failures.append(
        "".join(traceback.format_exception(*args))
    )
    w = app.automatico
    ed, panel = w.editor, w.inspector

    def update(until=lambda: True):
        deadline = time.monotonic() + 5
        while True:
            app.update()
            assert not failures, failures
            if until():
                return
            assert time.monotonic() < deadline, "Tiempo agotado"
            time.sleep(0.02)

    def check_menus(state):
        if sys.platform != "darwin":
            return
        bar = app.editor_menu
        for title, label in (("Archivo", "Importar y añadir…"), ("Secuencia", "Añadir pistas de audio…")):
            menu = bar.nametowidget(bar.entrycget(title, "menu"))
            menu.tk.call(menu.cget("postcommand"))
            assert menu.entrycget(label, "state") == state == w.import_button.cget("state")

    def command():
        ed.tl.focus_force()
        update()
        ed.tl.event_generate("<KeyPress>", keysym="4", state=8 if ed.aqua else 4)
        update()

    def wait_cancel():
        if not w.cancel.wait(10):
            raise TimeoutError("Falta la cancelación")
        raise InterruptedError("Prueba cancelada")

    def start():
        """Sin nada abierto: el paso siguiente en azul, y el monitor lo cuenta sin recortar una palabra."""
        app.geometry("1020x700")
        app.focus_force()
        blue, gray = ACCENT, SURFACE_RAISED
        update(lambda: w.prepare_button.cget("fg_color") == blue and app.winfo_height() == 700)
        assert w.import_button.cget("fg_color") == gray and "Preparar episodio" in ed.lbl_status.cget("text")
        ed._redibujar()
        left, top, right, bottom = ed.canvas.bbox("notice")
        assert left > 0 and top > 0 and right < ed.canvas.winfo_width() and bottom < ed.canvas.winfo_height()
        assert not w.chunks_button.winfo_manager(), "Sin bloques no se ofrece revisarlos"
        w.pipeline_title.configure(text="Abriendo proyecto…")
        w._background(wait_cancel, label="media")  # Con algo en marcha, ni el monitor ni el botón dicen «Empieza».
        update(lambda: heading() == "Abriendo proyecto…" == ed.lbl_status.cget("text"))
        assert w.prepare_button.cget("fg_color") == gray
        w.activity.cancel.invoke()
        update(lambda: heading().startswith("Empieza") and w.prepare_button.cget("fg_color") == blue)

    def heading():
        return next(ed.canvas.itemcget(i, "text") for i in ed.canvas.find_withtag("notice") if ed.canvas.type(i) == "text")

    def title():
        """El nombre del proyecto se recorta a lo que deja la barra, conserva su ▾ y no la mueve."""
        name = "Episodio 12 · Entrevista larga con un nombre que no cabe en la barra"
        w._display_project(name, "")
        lengths = []
        for width in (1020, 1440, 1020):
            app.geometry(f"{width}x700")
            update(lambda: app.winfo_width() == width)
            for _ in range(5):
                update()
            shown, button = w.project_title.cget("text"), w.project_title
            assert shown.endswith("▾") and button.winfo_reqwidth() <= button.winfo_width(), shown
            assert button.winfo_rootx() + button.winfo_width() <= w.prepare_button.winfo_rootx()
            lengths.append(len(shown))
        assert lengths[0] == lengths[2] < lengths[1], lengths
        w._display_project("Nuevo proyecto", "")

    def settings():
        """Ajustes se construye al abrirlo, no marca ninguna vista y se sale por cualquiera de las dos o por «Volver»."""
        assert app.settings_page is None
        saved = hardware._CONFIG.read_text(encoding="utf-8")
        app.tk.eval("::tk::mac::ShowPreferences") if sys.platform == "darwin" else app._abrir_ajustes()
        update(lambda: app.settings_page and app.settings_page.winfo_ismapped())
        assert app.mode_switch.get() == ""
        update(lambda: len(app._hw_rows.winfo_children()) > 1)  # Ya se sabe qué equipo es.
        assert hardware._CONFIG.read_text(encoding="utf-8") == saved and not app.settings_status.cget("text")
        assert app.llama_note.winfo_manager() == app.llama_row.winfo_manager(), "Se explica un selector que no está"
        # El aviso de cualquier botón se ve sin bajar al final, y en el Mac la tarjeta GPU no lleva un hueco vacío.
        app._free_memory()
        update()
        top, status = app.winfo_rooty(), app.settings_status
        assert status.cget("text") and top <= status.winfo_rooty() < top + app.winfo_height()
        assert app._gpu_list.winfo_children() or app._gpu_list.winfo_height() < 20
        for mode, page in (("Automático", w.f), ("Manual", app.tabs)):
            app.mode_switch._buttons_dict[mode].invoke()
            update(page.winfo_ismapped)
            assert app.mode_switch.get() == mode and not app.settings_page.winfo_ismapped()
            app._abrir_ajustes()
            update()
        app._volver_de_ajustes()
        update(app.tabs.winfo_ismapped)
        assert app.mode_switch.get() == "Manual"
        app.mode_switch._buttons_dict["Automático"].invoke()
        update(w.f.winfo_ismapped)

    def shortcuts():
        """El menú enseña los atajos de Edición. Que la tecla actúe una vez lo mira `smoke_editorial_ui.py`."""
        if sys.platform != "darwin":
            return
        menu = app.editor_menu.nametowidget(app.editor_menu.entrycget("Edición", "menu"))
        menu.tk.call(menu.cget("postcommand"))
        assert [menu.entrycget(n, "accelerator") for n in ("Deshacer", "Rehacer", "Dividir", "Eliminar selección")] == [
            "Command+Z", "Command+Shift+Z", "Command+K", ""]

    try:
        update()
        assert not panel.visible and not panel.frame.winfo_ismapped()
        start()
        title()
        settings()
        app.geometry("1180x780")
        update()
        empty_width = ed.f.winfo_width()
        command()
        assert panel.visible and panel.width == 398
        shortcuts()
        assert ed.f.winfo_width() < empty_width
        assert w.run_button.cget("state") == "disabled"
        assert all(ctrl.cget("state") == "disabled" for ctrl in w.exchange_buttons.values())
        # The thread has exited but Tk has not consumed its final event yet.
        w._background(lambda: None, label="media")
        w.worker.join(timeout=2)
        assert w.processing and not w.worker.is_alive()
        check_menus("disabled")
        with patch.object(w.projects, "flush", return_value=False) as flush:
            w.sources.add(["pendiente.wav"])
            flush.assert_not_called()
        w.sources.reserve("audio")
        assert not w.sources.empty and not w.sources.loading
        w._background_done()
        check_menus("normal")
        app.maxsize(2400, 1400)
        for width, height in [(1020, 670), (1180, 780), (1280, 800), (1440, 900), (1920, 1080)]:
            if height > app.winfo_screenheight():
                app.overrideredirect(True)
            app.geometry(f"{width}x{height}")
            update()
            assert ed.f.winfo_width() >= EDITOR_MIN - 1
            for name in panel.tabs:
                panel.tabs[name].invoke()
                update()
                assert panel.active == name and panel.page.winfo_ismapped()
                assert panel.page.content.winfo_viewable()
                assert [p for p in panel.pages.values() if p.winfo_ismapped()] == [panel.page]
                assert panel.page.canvas.xview() == (0.0, 1.0)
                if name == "Audio":
                    assert w.run_button.winfo_ismapped()
                    bottom = w.run_button.winfo_rooty() + w.run_button.winfo_height()
                    assert bottom <= panel.frame.winfo_rooty() + panel.frame.winfo_height()
            print(
                f"Ventana {app.winfo_width()} × {app.winfo_height()} · inspector {panel.width}", flush=True
            )
        assert panel.width == 398
        app.overrideredirect(False)
        app.geometry("1020x670")
        title = w.pipeline_title._label
        for text, fits in (("Shorts · " + "12 shorts exportados, " * 6, False), ("Operación terminada", True)):
            w.pipeline_title.configure(text=text)
            update()
            assert (title.winfo_width() >= title.winfo_reqwidth()) == fits
            assert fits or title.cget("anchor") == "w", "Un resultado que no cabe pierde el principio"
        assert title.winfo_x() > 0, "Lo que cabe sigue a la derecha, junto a Registro"
        panel.select("Audio")
        panel.audio.project.set_open(True)
        panel.audio.advanced.set_open(True)
        panel.audio.stages.set_open(True)
        update()
        grip = app.winfo_containing(panel.grip.winfo_rootx() + 1, panel.grip.winfo_rooty() + 10)
        for event, x in [("<Button-1>", 1), ("<B1-Motion>", 150), ("<ButtonRelease-1>", 1)]:
            grip.event_generate(event, x=x, y=12)
            update()
        assert panel.width == MIN_WIDTH and hardware.load()["automatico_panel_width"] == MIN_WIDTH
        canvas = panel.page.canvas
        canvas.yview_moveto(0)
        w.model_menu.set("medium")
        w.model_menu.event_generate("<MouseWheel>", delta=-120)
        update()
        position = canvas.yview()
        assert position[0] > 0
        panel.select("Edición")
        panel.editing.silence_settings.set_open(True)
        update()
        assert panel.page.canvas.yview()[0] == 0
        entry = w.margin_entry
        entry.focus_force()
        update()
        field = app.focus_get()
        field.event_generate("<KeyPress>", keysym="4", state=8 if ed.aqua else 4)
        entry.delete(0, "end")
        field.event_generate("<KeyPress>", keysym="9")
        update()
        assert entry.get() == "9" and panel.visible
        panel.select("Audio")
        update()
        assert app.focus_get() is ed.tl and canvas.yview() == position
        assert w.model_menu.get() == "medium"
        panel.select("Edición")
        update()
        assert entry.get() == "9" and panel.editing.silence_settings.expanded
        command()
        assert not panel.visible and not hardware.load()["automatico_panel_visible"]
        command()
        assert panel.visible and panel.width == MIN_WIDTH
        panel.reset()
        update()
        w._background(wait_cancel, label="pipeline")
        w.events.put({"tipo": "overall", "fraction": 0.68})
        panel.select("Salida")
        panel.toggle()
        update(lambda: w.activity.percent.cget("text") == "68%")
        assert w.activity.cancel.winfo_ismapped() and not panel.frame.winfo_ismapped()
        place = w.activity.details.winfo_rootx()
        for quiet in (True, False):  # Mientras una franja cuenta lo mismo. «Registro» se queda donde está.
            w.activity.hush(quiet)
            update()
            assert all(bool(c.winfo_ismapped()) != quiet for c in (w.activity.cancel, w.activity.percent, w.progress,
                                                                   w.pipeline_title))
            assert w.activity.details.winfo_rootx() == place
        app.mode_switch.set("Manual")
        app._cambiar_modo("Manual")
        update()
        assert app.tabs.winfo_ismapped() and not w.f.winfo_ismapped()
        assert w.activity.cancel.winfo_ismapped() and not w.cancel.is_set()
        app.mode_switch.set("Automático")
        app._cambiar_modo("Automático")
        update()
        assert w.f.winfo_ismapped() and panel.active == "Salida" and not panel.visible
        w.activity.cancel.invoke()
        assert w.cancel.is_set()
        update(lambda: not w.processing)
        assert "Cancelado" in w.pipeline_title.cget("text")
        w.activity.details.invoke()
        update()
        assert w.log.winfo_ismapped() and "Prueba cancelada" in w.log.get("1.0", "end")
        w.activity.window.withdraw()
        panel.toggle()
        app.geometry("1440x900")
        ctk.set_widget_scaling(1.15)
        update()
        assert panel.frame.winfo_width() >= panel.width
        assert not w.activity.cancel.winfo_ismapped()
        for name in panel.tabs:
            panel.select(name)
            update()
            assert panel.page.content.winfo_viewable() and panel.page.canvas.winfo_ismapped()
        assert not ed.btn_reasociar.winfo_ismapped() and not ed.btn_adoptar.winfo_ismapped()
        assert [p for p in panel.pages.values() if p.winfo_ismapped()] == [panel.page]
        ctk.set_widget_scaling(1.0)
        update()
        w._background(wait_cancel, label="codex")
        update()
    finally:
        app.tk.eval("::tk::mac::Quit") if sys.platform == "darwin" else app._cerrar()  # ⌘Q tiene que cerrar igual que el botón.
    w.worker.join(timeout=2)
    assert w.cancel.is_set() and not w.worker.is_alive()
    assert not failures, failures
    print("INSPECTOR OK · navegación, foco, desplazamiento, preferencias, cancelación y cierre")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="transcriptor-inspector-") as scratch:
        os.environ["TRANSCRIPTOR_ROOT"] = scratch
        os.environ.pop("TRANSCRIPTOR_SHARED_DIR", None)
        smoke()
