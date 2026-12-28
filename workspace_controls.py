"""Native editor commands and wheel handling shared by the macOS workspace."""

import tkinter as tk
from types import SimpleNamespace

import customtkinter as ctk

import app_paths
import keymap

# Ya las atiende la ventana o el editor. El menú solo las enseña: registrarlas otra vez las haría dos veces.
SHOWN = {"view.inspector", "view.program", "view.transcript", "edit.undo", "edit.redo", "edit.split"}


def project_commands(file, projects, command):
    command(file, "Nuevo proyecto…", projects.new, "project.new")
    command(file, "Abrir proyecto…", projects.open, "project.open")
    recent = tk.Menu(file, tearoff=False)

    def populate():
        recent.delete(0, "end")
        for path in projects.recent():
            recent.add_command(label=str(path.parent), command=lambda p=path: projects.open(p))
        if recent.index("end") is None:
            recent.add_command(label="Aún no hay proyectos", state="disabled")

    recent.configure(postcommand=populate)
    file.add_cascade(label="Abrir recientes", menu=recent)
    command(file, "Guardar proyecto", projects.save, "project.save")
    command(file, "Guardar como…", projects.save_as, "project.save_as")
    command(file, "Recuperar versión…", lambda: projects.open(version=True))


def popup_project_menu(w):
    button = w.project_title
    if getattr(w, "_project_menu", None):
        w._project_menu.destroy()
    menu = w._project_menu = tk.Menu(button, tearoff=False)

    def command(parent, title, action, key=None):
        parent.add_command(label=title, command=action,
                           accelerator=keymap.pretty_chords(key) if key else "")

    project_commands(menu, w.projects, command)
    if not w.projects.current:
        menu.entryconfigure("end", state="disabled")
    try:
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
    finally:
        menu.grab_release()


def _heard(w, event, top):
    """La tecla es un atajo: no se está escribiendo, o va con ⌘, que en un campo no escribe nada."""
    return w.editor._foco_permite_teclas(event.widget, top) or (
        w.editor.aqua and bool(event.state & 0x8) and w.f.winfo_ismapped())


def install_inspector_shortcut(w):
    """The inspector must work before media loads, outside the timeline dispatcher."""
    top = w.f.winfo_toplevel()

    def handle(event):
        if not (w.f.winfo_ismapped() and _heard(w, event, top)):
            return
        action, typing = keymap.resolve_event(event.keysym, event.state), not w.editor._foco_permite_teclas(event.widget, top)
        if action == "view.inspector" and not typing:
            w.inspector.toggle()
            return "break"
        if action == "view.transcript" and typing:  # Fuera de un campo la atiende el editor.
            w.view_button.invoke()
            return "break"

    top.bind("<KeyPress>", handle, add=True)


def install_window_keys(w):
    """⌘W cierra la ventana de delante igual que su botón rojo. La que ya atiende esa tecla lo hace antes."""
    top = w.f.winfo_toplevel()

    def close(event):
        try:
            win, busy = event.widget.winfo_toplevel(), top.grab_current()
            if win is top or not win.winfo_viewable() or (busy and busy.winfo_toplevel() is not win):
                return
            command = win.protocol("WM_DELETE_WINDOW")
        except (AttributeError, KeyError, tk.TclError):  # Ya la cerró su propia tecla.
            return
        if command:
            win.tk.call(command)
        else:
            win.destroy()
        return "break"

    for keys in ("<Command-w>", "<Command-W>") if w.editor.aqua else ("<Control-w>",):
        top.bind_all(keys, close, add=True)


def install_menus(app, w):
    bar = tk.Menu(app, tearoff=False)

    def submenu(title):
        sub = tk.Menu(bar, tearoff=False)
        bar.add_cascade(label=title, menu=sub)
        return sub

    shortcuts = {}
    mirrors = {}

    def command(menu, title, action=None, key=None, *, control=None):
        def run(*_):
            if app._vista_actual != "automatico":
                app.mode_switch.set("Automático")
                app._cambiar_modo("Automático")
            action()
            return "break"

        if control is not None and action is None:
            action = control.invoke
        menu.add_command(label=title, command=run)
        if control is not None:
            mirrors[menu, menu.index("end")] = control
        if key:
            if key not in SHOWN:
                shortcuts[key] = run
            accelerators[menu, menu.index("end")] = key

    accelerators = {}

    def refresh_shortcuts():
        for (menu, index), control in mirrors.items():
            menu.entryconfigure(index, state=control.cget("state"))
        for (menu, index), action in accelerators.items():
            chords = [c for c in keymap.current().chords(action) if "Ctrl+" in c]  # Una tecla suelta no va en el menú.
            first = "Ctrl+Shift+Z" if "Ctrl+Shift+Z" in chords else chords[0] if chords else ""
            menu.entryconfigure(index, accelerator=first.replace("Ctrl+", "Command+").replace("Alt+", "Option+"))

    def project_command(event):
        settings = getattr(app, "keymap_settings", None)  # Ajustes se construye al abrirlo.
        if settings and settings.recording or not _heard(w, event, app):
            return
        command = shortcuts.get(keymap.resolve_event(event.keysym, event.state))
        if command:
            return command()

    app.bind("<KeyPress>", project_command, add=True)

    file = submenu("Archivo")
    project_commands(file, w.projects, command)
    mirrors[file, file.index("end")] = SimpleNamespace(  # Sin proyecto no hay versiones.
        cget=lambda _: "normal" if w.projects.current else "disabled")
    file.add_separator()
    command(file, "Preparar episodio…", control=w.prepare_button)
    command(file, "Importar y añadir…", key="project.import", control=w.import_button)
    command(file, "Abrir otra secuencia…", lambda: w.sources.pick(replace=True), control=w.import_button)
    command(file, "Abrir medio antiguo…", w.sources.open_legacy, control=w.import_button)
    command(file, "Abrir proyecto editorial…", control=w.open_project_button)
    command(file, "Guardar secuencia antigua", w.sources.save)
    file.add_separator()
    command(file, "Carpeta del proyecto…", control=w.output_button)
    mirrors[file, file.index("end")] = SimpleNamespace(  # Con un proyecto abierto ese botón es «Guardar como…», que ya está.
        cget=lambda _: "disabled" if w.projects.current else w.output_button.cget("state"))
    command(file, "Exportar timeline para IA…", control=w.timeline_ai_button)
    command(file, "Importar respuesta de IA…", control=w.agent_button)
    file.add_separator()
    command(file, "Exportar timeline · Premiere / Resolve (.xml)…", control=w.exchange_buttons[".xml"])
    command(file, "Exportar timeline · Final Cut (.fcpxml)…", control=w.exchange_buttons[".fcpxml"])
    command(file, "Exportar con recortes…", control=w.trim_export_button)
    command(file, "Exportar bloques…", control=w.accept_button)
    command(file, "Exportar montaje…", control=w.montage_export_button)
    edit = submenu("Edición")
    for title, action in [
        ("Deshacer", "edit.undo"),
        ("Rehacer", "edit.redo"),
        ("Dividir", "edit.split"),
        ("Eliminar selección", "edit.delete"),
        ("Borrar y cerrar hueco", "montage.ripple_delete"),
        ("Cerrar huecos de pista", "montage.close_gaps"),
        ("Imán de montaje", "montage.snap"),
        ("Añadir capa…", "layers.new_lane"),
    ]:
        command(edit, title, lambda a=action: w.editor.ejecutar(a), action if action in SHOWN else None)
    edit.add_separator()
    for label, event in [
        ("Cortar", "Cut"),
        ("Copiar", "Copy"),
        ("Pegar", "Paste"),
        ("Seleccionar todo", "SelectAll"),
    ]:

        def send(e=event):
            target = app.focus_get()
            if target:
                target.event_generate("<<" + e + ">>")

        edit.add_command(label=label, command=send)
    tracks = submenu("Secuencia")
    import episode_flow
    pace = tk.StringVar(master=app, value=w.flow.pace)
    paces = tk.Menu(tracks, tearoff=False, postcommand=lambda: pace.set(w.flow.pace))
    for name, label in episode_flow.PACES.items():
        paces.add_radiobutton(label=label, value=name, variable=pace,
                              command=lambda n=name: w.flow.press(lambda: w.flow.set_pace(n)))
    tracks.add_cascade(label="Ritmo de las pausas", menu=paces)
    tracks.add_separator()
    command(tracks, "Añadir cámaras a este episodio…", w.sources.cameras.pick, control=w.import_button)
    command(tracks, "Cámaras y voces…", w.angles.open)
    tracks.add_separator()
    command(tracks, "Añadir pistas de audio…", lambda: w.sources.pick("audio"), control=w.import_button)
    command(tracks, "Añadir pistas de video…", lambda: w.sources.pick("video"), control=w.import_button)
    command(tracks, "Crear pista de audio vacía", lambda: w.sources.reserve("audio"), control=w.import_button)
    command(tracks, "Crear pista de video vacía", lambda: w.sources.reserve("video"), control=w.import_button)
    command(tracks, "Gestionar pistas…", control=w.tracks_button)
    tracks.add_separator()

    def sync():
        w.mics.launcher.invoke()
        if w.mics.win:
            w.mics.sync()

    command(tracks, "Sincronizar pistas por audio", control=w.sync_button)
    command(tracks, "Crear copia sincronizada…", sync, control=w.mics.launcher)
    command(tracks, "Micrófonos…", control=w.mics.launcher)
    command(tracks, "Organizar carriles…", control=w.layers_button)
    command(tracks, "Crear montaje con recortes activos…", w.montage.build_from_cuts)
    command(tracks, "vMix en vivo…", w.mics.open_live)
    view = submenu("Vista")
    command(view, "Original / Con cortes", w.program.toggle, "view.program")
    command(view, "Por revisar…", lambda: w.review_list.open())
    command(view, "Mostrar u ocultar inspector", w.inspector.toggle, "view.inspector")
    command(view, "Registro de actividad…", w.activity.show)
    command(view, "Buscar en la transcripción…", key="view.transcript", control=w.view_button)
    for label, action in [
        ("Fuente", lambda: w.set_mode("source")),
        ("Montaje", lambda: w.set_mode("montage")),
        ("Gestos y atajos del timeline…", w.editor.nav.show_help),
        ("Ajustar timeline", w.editor._fit),
        ("Acercar", lambda: w.editor._zoom(1.5)),
        ("Alejar", lambda: w.editor._zoom(1 / 1.5)),
        ("Restaurar ancho del inspector", w.inspector.reset),
    ]:
        command(view, label, action)
    heights = tk.Menu(view, tearoff=False)
    for label, pixels in (("Compacta", 36), ("Normal", 46), ("Grande", 68), ("Muy grande", 92)):
        command(heights, label, lambda n=pixels: w.editor.set_lane_height(n))
    view.add_cascade(label="Altura de pistas", menu=heights)
    import hardware
    horizontal = tk.BooleanVar(master=app, value=hardware.load()["horizontal_wheel"])
    view.add_checkbutton(
        label="Rueda del ratón en horizontal", variable=horizontal,
        command=lambda: hardware.save({**hardware.load(), "horizontal_wheel": horizontal.get()}),
    )
    view.add_separator()
    view.add_command(label="Ajustes…", command=app._abrir_ajustes)
    if app_paths.MANAGED_INSTALL:  # Las demás se actualizan descargando la versión nueva.
        view.add_command(label="Buscar actualización…", command=app._buscar_actualizacion)
    ai = submenu("IA")
    command(ai, "Agente…", w.agent.open)
    command(ai, "Enviar zonas…", control=w.zone_button)
    command(ai, "Abrir conversación…", control=w.ai_button)
    for btn in w.direct_buttons:
        command(ai, btn.cget("text") + "…", control=btn)
    for target in (file, edit, view, ai, tracks):
        target.configure(postcommand=refresh_shortcuts)
    refresh_shortcuts()
    tk.Tk.configure(app, menu=bar)
    app.editor_menu = bar


def scroll_pixels(canvas, dy):
    lo, hi = canvas.yview()
    if hi - lo >= 0.99999:
        return
    canvas.yview_moveto(lo - dy * (hi - lo) / max(1, canvas.winfo_height()))


def install_scroll(w):
    """Tk 9 Aqua sends TouchpadScroll separately from MouseWheel. Keep it local to the hovered pane."""
    top = w.f.winfo_toplevel()
    inspector = w.inspector

    def canvas_at(widget):
        node = widget
        while node:
            if node is inspector.frame:
                if inspector.visible and w.f.winfo_ismapped():
                    return inspector.page.canvas
                return None
            if isinstance(node, ctk.CTkScrollableFrame):
                # Other CTk dialogs have no public API for precise scrolling.
                return node._parent_canvas
            node = getattr(node, "master", None)
        return None

    def wheel(event):
        if not w.f.winfo_ismapped():
            return
        pane = canvas_at(event.widget)
        if pane is not inspector.page.canvas:
            return
        delta = {4: 42, 5: -42}.get(event.num, event.delta)
        if abs(delta) >= 120:
            delta = delta / 120 * 42
        elif w.editor.aqua:
            delta *= 6
        scroll_pixels(pane, delta)
        return "break"

    top.bind("<MouseWheel>", wheel, add=True)
    if top.tk.call("tk", "windowingsystem") == "x11":
        for sequence in ("<Button-4>", "<Button-5>"):
            top.bind(sequence, wheel, add=True)
    if not w.editor.aqua or not top.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):
        return

    def precise(path, packed):
        try:
            widget = top.nametowidget(path)
            if isinstance(widget, tk.Text) and widget.yview() != (0.0, 1.0):
                return 0
            canvas = canvas_at(widget)
            if canvas is None:
                return 0
            _, dy = top.tk.call("::tk::PreciseScrollDeltas", packed)
            scroll_pixels(canvas, int(dy))
            return 1
        except (tk.TclError, KeyError, ValueError):
            return 0

    name = top.register(precise)
    top.tk.call("bind", "all", "<TouchpadScroll>", "+if {[" + name + " %W %D]} {break}")
