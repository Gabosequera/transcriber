"""Native editor commands and wheel handling shared by the macOS workspace."""

import tkinter as tk

import customtkinter as ctk

import keymap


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


def install_menus(app, w):
    bar = tk.Menu(app, tearoff=False)

    def submenu(title):
        sub = tk.Menu(bar, tearoff=False)
        bar.add_cascade(label=title, menu=sub)
        return sub

    shortcuts = {}

    def command(menu, title, action, key=None):
        def run(*_):
            if app._vista_actual != "automatico":
                app.mode_switch.set("Automático")
                app._cambiar_modo("Automático")
            action()
            return "break"

        menu.add_command(label=title, command=run)
        if key:
            shortcuts[key] = run
            accelerators[menu.index("end")] = key

    accelerators = {}

    def refresh_shortcuts():
        for index, action in accelerators.items():
            chords = keymap.current().chords(action)
            first = chords[0] if chords else ""
            file.entryconfigure(index, accelerator=first.replace("Ctrl+", "Command+").replace("Alt+", "Option+"))

    def project_command(event):
        if not w.editor._foco_permite_teclas(event.widget, app):
            return
        command = shortcuts.get(keymap.resolve_event(event.keysym, event.state))
        if command:
            return command()

    app.bind("<KeyPress>", project_command, add=True)

    file = submenu("Archivo")
    project_commands(file, w.projects, command)
    file.add_separator()
    command(file, "Importar y añadir…", w._pick_media, "project.import")
    command(file, "Abrir otra secuencia…", lambda: w.sources.pick(replace=True))
    command(file, "Abrir medio antiguo…", w.sources.open_legacy)
    command(file, "Abrir proyecto editorial…", w.open_project_button.invoke)
    command(file, "Guardar secuencia antigua", w.sources.save)
    file.add_separator()
    command(file, "Carpeta de salida…", w._pick_output)
    command(file, "Exportar timeline para IA…", w.timeline_ai_button.invoke)
    command(file, "Importar respuesta de IA…", w.agent_button.invoke)
    file.add_separator()
    command(file, "Exportar timeline · Premiere / Resolve (.xml)…", w.projects.export_timeline)
    command(file, "Exportar timeline · Final Cut (.fcpxml)…", lambda: w.projects.export_timeline(".fcpxml"))
    command(file, "Exportar con recortes…", w.trim_export_button.invoke)
    command(file, "Exportar bloques…", w.accept_button.invoke)
    command(file, "Exportar montaje…", w.montage_export_button.invoke)
    file.configure(postcommand=refresh_shortcuts)
    refresh_shortcuts()
    edit = submenu("Edición")
    for title, action in [
        ("Deshacer", "edit.undo"),
        ("Rehacer", "edit.redo"),
        ("Dividir", "edit.split"),
        ("Eliminar selección", "edit.delete"),
        ("Borrar y cerrar hueco", "montage.ripple_delete"),
        ("Cerrar huecos de pista", "montage.close_gaps"),
        ("Imán de montaje", "montage.snap"),
        ("Añadir carril de notas", "layers.new_lane"),
    ]:
        command(edit, title, lambda a=action: w.editor.ejecutar(a))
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
    command(tracks, "Añadir pistas de audio…", lambda: w.sources.pick("audio"))
    command(tracks, "Añadir pistas de video…", lambda: w.sources.pick("video"))
    command(tracks, "Crear pista de audio vacía", lambda: w.sources.reserve("audio"))
    command(tracks, "Crear pista de video vacía", lambda: w.sources.reserve("video"))
    command(tracks, "Gestionar pistas…", w.tracks_button.invoke)
    tracks.add_separator()

    def sync():
        w.mics.launcher.invoke()
        if w.mics.win:
            w.mics.sync()

    command(tracks, "Sincronizar pistas por audio", w.sync_button.invoke)
    command(tracks, "Crear copia sincronizada…", sync)
    command(tracks, "Micrófonos…", w.mics.launcher.invoke)
    command(tracks, "Organizar carriles…", w.layers.manage)
    command(tracks, "Crear montaje con recortes activos…", w.montage.build_from_cuts)
    command(tracks, "vMix en vivo…", w.mics.open_live)
    view = submenu("Vista")
    for label, action in [
        ("Fuente", lambda: w.set_mode("source")),
        ("Montaje", lambda: w.set_mode("montage")),
        ("Buscar en la transcripción…", w._show_conversation),
        ("Gestos y atajos del timeline…", w.editor.nav.show_help),
        ("Ajustar timeline", w.editor._fit),
        ("Acercar", lambda: w.editor._zoom(1.5)),
        ("Alejar", lambda: w.editor._zoom(1 / 1.5)),
        ("Restaurar ancho del inspector", w._sash_reset),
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
    view.add_command(label="Buscar actualización…", command=app._buscar_actualizacion)
    ai = submenu("Codex")
    command(ai, "Enviar zonas…", w.zone_button.invoke)
    command(ai, "Edición y Premiere…", w.ai_button.invoke)
    for btn in w.direct_buttons:
        command(ai, btn.cget("text") + "…", btn.invoke)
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
    pane = w.panel._parent_canvas
    pane.configure(yscrollincrement=1)

    def route(widget, dx, dy):
        node = widget
        while node:
            if node is w.panel._parent_frame or node is w.panel or node is pane:
                scroll_pixels(pane, dy)
                return True
            if isinstance(node, ctk.CTkScrollableFrame):
                scroll_pixels(node._parent_canvas, dy)
                return True
            node = getattr(node, "master", None)
        return False

    def wheel(event):
        if not w.f.winfo_ismapped() or not event.delta:
            return
        if (
            str(event.widget).startswith(str(w.panel._parent_frame) + ".")
            or event.widget is w.panel._parent_frame
        ):
            if isinstance(event.widget, tk.Text) and event.widget.yview() != (0.0, 1.0):
                return "break"
            delta = event.delta
            if abs(delta) >= 120:
                delta = delta / 120 * 42
            elif w.editor.aqua:
                delta *= 6
            route(event.widget, 0, delta)
            return "break"

    top.bind("<MouseWheel>", wheel, add=True)
    if not w.editor.aqua or not top.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):
        return

    def precise(path, packed):
        try:
            widget = top.nametowidget(path)
            if isinstance(widget, tk.Text) and widget.yview() != (0.0, 1.0):
                return 0
            dx, dy = top.tk.call("::tk::PreciseScrollDeltas", packed)
            return int(route(widget, int(dx), int(dy)))
        except (tk.TclError, KeyError, ValueError):
            return 0

    name = top.register(precise)
    top.tk.call("bind", "all", "<TouchpadScroll>", "+if {[" + name + " %W %D]} {break}")
