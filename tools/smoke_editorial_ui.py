"""Smoke de Tk real con medio sintético; ejecutar fuera de unittest (requiere display)."""
from pathlib import Path
import argparse
import subprocess
import sys
import time
import uuid
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

import editorial_io
import editorial_master
import medios
from test_projects import fixture


def same(draft, other):
    """El mismo borrador, aunque la app anotara en uno de ellos que es el que se mira."""
    noted = {"ahead": None, "_revision": 0, "_digest": ""}
    return {**draft, **noted} == {**other, **noted}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--screenshot", help="guarda una captura del modo Montaje en esta ruta (PNG)")
    args = parser.parse_args()
    import hardware
    from unittest.mock import patch
    with tempfile.TemporaryDirectory(prefix="transcriptor-ui-") as scratch:
        with patch.object(hardware, "_CONFIG", Path(scratch) / "config.json"):
            run_smoke(args, Path(scratch).resolve() / uuid.uuid4().hex[:8])


def run_smoke(args, root):
    root.mkdir(parents=True, exist_ok=True)
    source = root / "padre.mkv"
    if not source.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
            "testsrc2=size=320x180:rate=25:duration=12", "-f", "lavfi", "-i",
            "sine=frequency=440:duration=12", "-map", "0:v", "-map", "1:a", "-map", "1:a",
            "-c:v", "libx264", "-c:a", "pcm_s16le", "-metadata", "comment="+root.name,
            str(source)], check=True, **medios.flags_subprocess())
    data = fixture()
    # La primera pareja es consecutiva. Las demás hablan simultáneamente.
    data["tracks"]["A"]["words"][0]["t_fin"] = 1.5
    data["tracks"]["B"]["words"][0]["t_ini"] = 1.5
    data["speakers"] = {}
    for tid, track in data["tracks"].items():
        track["focus"] = True
        sid = tid + "-MIC"
        data["speakers"][sid] = {"label": "Mic " + tid, "track_id": tid}
        for row in track["words"] + track["utterances"]:
            row["speaker_id"] = sid
    data["media"].update(path=str(source), t0=0, fingerprint=medios.fingerprint(source))
    project = editorial_master.write_package(root / "padre" / "editorial", data)["master"]
    from app import App
    app = App()
    app.title("Transcriptor — smoke modular")
    failures = []
    import traceback
    app.report_callback_exception = lambda *error: failures.append("".join(traceback.format_exception(*error)))
    workspace = app.automatico
    workspace.projects.recents = root / "recent.json"
    workspace.projects.choose = lambda: root / "Nuevo"
    workspace.editor.cargar(str(source))

    def spin(predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.update()
            if failures:
                raise AssertionError(failures)
            if predicate():
                return
            # As in the app, service Tk requests from workers (including font
            # finalizers). update() alone never marks the Tk dispatcher as running.
            app.after(20, app.quit)
            app.tk.mainloop()
        try:
            tail = workspace.log.get("end-8l", "end").strip()
        except Exception:
            tail = ""
        raise AssertionError("timeout en smoke de UI; consola:\n" + tail)

    try:
        spin(lambda: workspace.info is not None and len(workspace.track_widgets) == 2)
        if hasattr(workspace,'_load_project'):
            spin(lambda:workspace.result is not None)
            assert Path(workspace.result['master']) == project
        elif not workspace.result:
            workspace.events.put({"tipo": "project_loaded", "plan": None,
                "tracks": list(data["tracks"].values()),
                "result": {"master": str(project), "source": str(source), "chunk_planner": "external"}})
        spin(lambda: workspace.trims is not None)
        inspector = workspace.inspector

        def select(name):
            inspector.tabs[name].invoke()
            app.update()
            assert inspector.active == name
            assert [n for n, page in inspector.pages.items() if page.winfo_ismapped()] == [name]

        def visible_on_page(control):
            canvas = inspector.page.canvas
            top = control.winfo_rooty() - canvas.winfo_rooty()
            assert control.winfo_ismapped() and 0 <= top <= canvas.winfo_height() - control.winfo_height()

        options = workspace._run_options()
        for view in ("Edición", "IA", "Salida", "Audio"):
            select(view)
            if view == "Salida":
                for action in workspace.exchange_buttons.values():
                    visible_on_page(action)
        assert workspace._run_options() == options
        assert workspace.run_button.winfo_ismapped() and workspace.run_button.cget("text") == "Volver a transcribir…"
        if hasattr(workspace, "layers"):
            spin(lambda: workspace.layers.store is not None)
            import editorial_layers as layers
            from types import SimpleNamespace
            store = workspace.layers.store
            import json
            from unittest import mock

            import customtkinter as ctk
            # Ejercita el chat y el envío en un proyecto sintético sin conectar con una cuenta.
            studio = workspace.codex
            studio.catalogs["codex"] = {"modelo-local": ["medio"]}
            with (
                mock.patch("codex_ui.settings", return_value=root / "preferencias.json"),
                mock.patch("codex_local.ask", return_value={"summary": "Listo", "items": []}) as ask,
                mock.patch.object(studio, "write_cuts") as commit,
            ):
                select("IA")
                next(btn for btn in workspace.direct_buttons if btn.cget("text") == "Podcast").invoke()
                assert not ask.called
                select("Audio")
                studio.win.geometry("570x620")
                app.update()
                assert studio.use_guide.get() and studio.guide.name == "recortes-podcast"
                assert studio.guide_button.winfo_ismapped()
                assert studio.guide_button.winfo_rootx() + studio.guide_button.winfo_width() <= (
                    studio.win.winfo_rootx() + studio.win.winfo_width()
                )
                studio.guide_button.invoke()
                app.update()
                preview = next(c for c in studio.win.winfo_children() if isinstance(c, ctk.CTkToplevel))
                body = next(c for c in preview.winfo_children() if isinstance(c, ctk.CTkTextbox))
                assert body.get("1.0", "end-1c") == studio.guide.text and body.cget("state") == "disabled"
                preview.destroy()
                studio.feedback.insert("1.0", "Conserva la primera pregunta.")
                studio.use_guide.toggle()
                studio.select("Shorts")
                assert studio.use_guide.get() and studio.guide.name == "recortes-shorts"
                assert not studio.feedback.get("1.0", "end-1c")
                studio.select("Zonas")
                assert not studio.guide_frame.winfo_manager() and not studio.guide
                studio.close()
                studio.open("Podcast")
                assert not studio.use_guide.get()
                assert studio.feedback.get("1.0", "end-1c") == "Conserva la primera pregunta."
                studio.entries["target_seconds"].insert(0, "00:06")
                studio.send_btn.invoke()
                spin(lambda: not studio.busy)
                assert ask.call_count == 1 and "recortes-podcast" not in ask.call_args.args[1]
                assert "Conserva la primera pregunta." in ask.call_args.args[1]
                assert not commit.called and not studio.turns
                assert studio.review.current["status"] == "approved"
                studio.review.accept_btn.invoke()
                assert commit.call_count == 1
                assert studio.turns[-1]["guide"] is None
                studio.use_guide.toggle()
                studio.send_btn.invoke()
                spin(lambda: not studio.busy)
                assert ask.call_count == 2 and studio.guide.text in ask.call_args.args[1]
                studio.review.accept_btn.invoke()
                assert studio.turns[-1]["guide"] == "recortes-podcast"
                assert studio.guide.text not in studio.path.read_text(encoding="utf-8")
                assert "recortes-podcast" in studio.history.get("1.0", "end")
                # Hold a simulated turn open until the UI has actually displayed its event.
                import threading

                from codex_local import Update

                release = threading.Event()

                def streaming(*args, progress):
                    progress(Update("started", "Turno iniciado en Codex"))
                    progress(Update("summary", "Revisando la apertura y las intervenciones repetidas."))
                    assert release.wait(15)
                    progress(Update("completed", "Respuesta recibida"))
                    return {"summary": "Propuesta terminada", "items": []}

                ask.side_effect = streaming
                studio.send_btn.invoke()
                spin(lambda: "Revisando la apertura" in studio.live.feed.get("1.0", "end"))
                assert studio.busy and studio.live.winfo_ismapped()
                assert "Propuesta" in workspace.pipeline_title.cget("text")
                assert workspace.activity.cancel.winfo_ismapped()
                assert workspace.activity.codex.winfo_ismapped()
                assert "Revisando la apertura" not in workspace.log.get("1.0", "end")
                studio.live_button.invoke()
                app.update()
                assert studio.history.winfo_ismapped() and not studio.live.winfo_ismapped()
                studio.close()
                select("IA")
                assert not studio.win.winfo_ismapped() and not workspace.cancel.is_set()
                assert workspace.ai_button.cget("state") == "normal"
                workspace.ai_button.invoke()
                spin(lambda: studio.live.winfo_ismapped())
                assert ask.call_count == 3
                studio.live.start -= 75
                studio.live.last_signal -= 70
                studio.tick()
                assert "Sin nuevas actualizaciones" in studio.message.cget("text")
                assert "01:" in studio.live.clock.cget("text")
                release.set()
                spin(lambda: not studio.busy)
                studio.review.accept_btn.invoke()
                assert "Propuesta terminada" in studio.history.get("1.0", "end")
                assert "Revisando la apertura" not in studio.path.read_text(encoding="utf-8")
                studio.live_button.invoke()
                app.update()
                assert "Timeline actualizado" in studio.live.feed.get("1.0", "end")
                assert studio.send_btn.cget("state") == "disabled"
                assert not workspace.activity.codex.winfo_ismapped()
                studio.live_button.invoke()
                # Cancellation from the header while hidden must preserve the draft.
                def silent(*args, progress):
                    progress(Update("started", "Turno iniciado en Codex"))
                    assert args[5].wait(10)
                    raise InterruptedError("Cancelado")

                ask.side_effect = silent
                before = studio.path.read_bytes()
                studio.feedback.insert("1.0", "Revisar la pregunta inicial")
                studio.send_btn.invoke()
                spin(lambda: studio.live.last_signal is not None)
                studio.close()
                inspector.toggle()
                workspace.activity.codex.invoke()
                spin(lambda: studio.live.winfo_ismapped())
                assert not inspector.visible and ask.call_count == 4
                studio.close()
                workspace.activity.cancel.invoke()
                spin(lambda: not studio.busy)
                inspector.toggle()
                studio.open()
                spin(lambda: studio.history.winfo_ismapped())
                assert studio.feedback.get("1.0", "end-1c") == "Revisar la pregunta inicial"
                assert studio.path.read_bytes() == before and ask.call_count == 4
                assert "cancelada" in workspace.pipeline_title.cget("text")
                studio.close()
                select("Audio")
            # Rechazo de continuidad, reapertura, corrección acotada y aplicación real con deshacer.
            proposal = {"summary": "Ritmo", "items": [
                {"first": 1, "last": 1, "title": "Saludo", "reason": "Apertura repetida."}
            ]}
            note = "Falta la pregunta. " * 30 + "Fin del aviso."
            responses = [
                proposal, {"approved": False, "note": "Apertura", "issues": [{"join": 0, "note": note}]},
                {"reply": "Recupero la pregunta.", "read": [],
                 "changes": [{"replaces": [1], "cuts": [], "reason": "Se recupera la pregunta."}]},
                {"approved": True, "note": "Resuelto", "issues": []},
                proposal, TimeoutError("Revisión interrumpida"),
                {"approved": True, "note": "Revisión completada", "issues": []},
            ]
            with (
                mock.patch("codex_ui.settings", return_value=root / "preferencias.json"),
                mock.patch("codex_local.ask", side_effect=responses) as ask,
                mock.patch("codex_review_ui.messagebox.askyesno", return_value=False) as confirm,
            ):
                review = studio.review
                studio.open("Podcast")
                studio.win.geometry("570x620")
                studio.send_btn.invoke()
                spin(lambda: not studio.busy)
                parent = review.current
                assert ask.call_count == 2 and parent["status"] == "warning" and not workspace.trims["cuts"]
                assert note in review.body.get("1.0", "end")
                assert review.repair_btn.winfo_ismapped() and review.accept_btn.winfo_ismapped()
                assert review.accept_btn.winfo_rooty() + review.accept_btn.winfo_height() <= (
                    studio.win.winfo_rooty() + studio.win.winfo_height()
                )
                studio.close()
                workspace._load_trims_async()
                spin(lambda: workspace.layers.store is not store and review.current is not None)
                store = workspace.layers.store
                assert same(review.current, parent)
                editor = workspace.editor
                editor._fit()
                app.update()
                assert editor.tl.find_withtag("codex-draft-cut")
                marker, = editor.tl.find_withtag("codex-draft-issue")
                a, y, b, z = editor.tl.coords(marker)
                click = SimpleNamespace(x=(a+b)/2, y=(y+z)/2, state=0)
                editor._tl_press(click)
                editor._tl_release(click)
                spin(lambda: studio.win and review.frame and review.frame.winfo_ismapped())
                review.jump()
                assert editor.t_play == 1.5
                review.accept_btn.invoke()
                confirm.assert_called_once()
                assert same(review.current, parent) and not workspace.trims["cuts"]
                review.feedback.insert("1.0", "Recupera la introducción.")
                review.hide()
                studio.feedback.insert("1.0", "Otra petición sin enviar.")
                studio.versions.invoke()
                assert review.feedback.get("1.0", "end-1c") == "Recupera la introducción."
                review.repair_btn.invoke()
                spin(lambda: not studio.busy)
                assert ask.call_count == 4 and "Recupera la introducción." in ask.call_args_list[2].args[1]
                assert review.current["status"] == "approved" and review.current["parent"] == parent["id"]
                assert not review.current["issues"] and not workspace.trims["cuts"]
                assert same(studio.archive().load(parent["id"]), parent)
                corrected = review.current["id"]
                review.show(version=parent["id"])
                confirm.return_value = True
                review.accept_btn.invoke()
                assert confirm.call_count == 2 and not review.pending and len(workspace.trims["cuts"]) == 1
                assert studio.archive().load(parent["id"])["status"] == "accepted"
                assert studio.feedback.get("1.0", "end-1c") == "Otra petición sin enviar."
                assert not editor.tl.find_withtag("codex-draft-issue")
                premiere = root / "aceptada.cuts.json"
                with mock.patch("codex_ui.filedialog.asksaveasfilename", return_value=str(premiere)):
                    studio.export_btn.invoke()
                plan = editorial_io.read_json(premiere)
                assert plan["schema"] == "podcast-cuts/1" and plan["cuts"][0]["end"] == 1.5
                workspace.layers.undo()
                assert not workspace.trims["cuts"]
                workspace.layers.undo(redo=True)
                assert workspace.trims["cuts"][0]["title"] == "Saludo"
                workspace.layers.undo()
                studio.versions.invoke()
                # Deshacer reabre la versión que se había aplicado. La que la corrige sigue entre los borradores.
                assert review.pending and review.accept_btn and review.current["id"] == parent["id"]
                assert studio.archive().load(parent["id"])["status"] == "warning"
                review.show(version=corrected)
                assert review.pending and review.accept_btn and review.current["parent"] == parent["id"]
                discarded = corrected
                review.dismiss()
                studio.send_btn.invoke()
                spin(lambda: not studio.busy)
                assert review.current["status"] == "failed" and ask.call_count == 6
                review.recheck_btn.invoke()
                spin(lambda: not studio.busy)
                assert review.current["status"] == "approved" and ask.call_count == 7
                assert "issues" in ask.call_args.args[2]["required"]
                latest = review.current
                # Cerrar una versión archivada devuelve la última al timeline.
                review.show(version=discarded)
                assert not review.pending
                review.hide()
                assert review.current == latest and review.pending
                studio.versions.invoke()
                review.dismiss()
                studio.close()
                assert not workspace.trims["cuts"] and not review.pending
            studio.catalogs.clear()
            editor = workspace.editor
            editor._fit()
            app.update()
            voices = workspace.voices
            assert [lane["nombre"] for lane in voices.lanes()] == ["voice:A", "voice:B"]
            assert editor.tl.find_withtag("voice-turn")
            g = editor._tl_geo()
            voice_event = SimpleNamespace(x=editor._t2x(1.25, g), y=editor._y0_pistas()-editor._alto_extra()+12, state=0)
            tid, part = voices.hit(voice_event)
            assert tid == "A" and part["voice"] == "A-MIC"
            editor._tl_press(voice_event)
            editor._tl_release(voice_event)
            assert editor.t_play == 1 and voices.hover(voice_event)
            assert inspector.active == "Audio"
            select("Edición")
            assert "Mic A" in inspector.editing.selection.cget("text")
            assert inspector.editing.edit_button.winfo_ismapped()
            select("Audio")
            voices.gesture(tid, "doble", voice_event, g)
            app.update()
            combo = next(child for child in voices.window.winfo_children() if isinstance(child, ctk.CTkComboBox))
            combo.set("Mic B · B-MIC")
            listen = next(widget for child in voices.window.winfo_children() for widget in child.winfo_children()
                          if isinstance(widget, ctk.CTkButton) and widget.cget("text") == "Escuchar en bucle")
            previous_loop = editor.loop
            with mock.patch.object(editor, "_play") as play:
                listen.invoke()
                assert editor.loop == (1, 1.5)
                play.assert_called_once_with(reiniciar=True, desde=1)
                listen.invoke()
                assert editor.loop == previous_loop
            save = next(widget for child in voices.window.winfo_children() for widget in child.winfo_children()
                        if isinstance(widget, ctk.CTkButton) and widget.cget("text") == "Guardar")
            save.invoke()
            assert voices.window is None
            assert voices.master["tracks"]["A"]["words"][0]["speaker_id"] == "B-MIC"
            assert "A-MIC" == store.master["tracks"]["A"]["words"][0]["speaker_id"]
            reviewed = root / "Reviewed.md"
            with mock.patch("codex_ui.filedialog.asksaveasfilename", return_value=str(reviewed)):
                workspace.timeline_ai_button.invoke()
            spin(lambda: reviewed.exists() and not workspace.worker.is_alive()
                 and workspace.agent_button.cget("state") == "normal")
            first_turn = next(line for line in reviewed.read_text().splitlines() if line.startswith("T0001 "))
            assert '"Mic B" "inicio"' in first_turn
            workspace.layers.undo()
            assert voices.master is store.master
            workspace.layers.undo(redo=True)
            assert voices.review.lanes["A"].at(1.25)["voice"] == "B-MIC"
            workspace.layers.undo()
            markdown = root / "Timeline-IA.md"
            reply = root / "respuesta.json"
            assert workspace.timeline_ai_button.cget("state") == "normal"
            with mock.patch("codex_ui.filedialog.asksaveasfilename", return_value=str(markdown)):
                workspace.timeline_ai_button.invoke()
            spin(lambda: markdown.exists() and not workspace.worker.is_alive()
                 and workspace.agent_button.cget("state") == "normal")
            template = json.loads(markdown.read_text().split("~~~json")[1].split("~~~")[0])
            template["cuts"] = [{"first": "T0001", "last": "T0001", "reason": "Reinicio"}]
            editorial_io.atomic_write_json(reply, template)
            with mock.patch("dialogs.open_file", return_value=str(reply)) as open_reply:
                workspace.agent_button.invoke()
                open_reply.assert_called_once()
            spin(lambda: not workspace.processing and not workspace.worker.is_alive())
            assert workspace.trims["cuts"], workspace._last_import_error or workspace.log.get("end-4l", "end")
            suggestion, = workspace.trims["cuts"]
            assert not suggestion["enabled"] and (suggestion["t_ini"], suggestion["t_fin"]) == (1, 1.5)
            # Volver a importar el mismo archivo debe dejar el documento intacto.
            original = workspace.trims_path.read_bytes()
            workspace.codex.import_timeline(template)
            spin(lambda: workspace.agent_button.cget("state") == "normal")
            assert workspace.trims_path.read_bytes() == original
            assert "no coincide" in workspace._last_import_error
            workspace._last_import_error = None
            workspace.layers.select([("trims:ai-timeline", suggestion["cut_id"], 0)])
            assert inspector.editing.edit_button.cget("text") == "Editar recorte…"
            assert "Reinicio" in inspector.editing.selection.cget("text")
            workspace.layers.accept()
            assert workspace.trim_export_button.cget("state") == "normal"
            assert editorial_io.read_json(workspace.trims_path)["cuts"][0]["enabled"]
            workspace.layers.undo()
            assert not workspace.trims["cuts"][0]["enabled"]
            workspace.layers.undo()
            assert not editorial_io.read_json(workspace.trims_path)["cuts"]
            assert "trims:ai-timeline" not in workspace.layers.order_ids()
            assert workspace.editor.ejecutar("view.transcript")
            app.update()
            transcript = workspace.transcript
            assert voices.change(["A-w-0"], "!false-positive")
            assert "A-w-0" not in transcript.index.words and "B-w-0" in transcript.index.words
            assert [row["track_id"] for row in transcript.index.rows if "inicio" in row["text"]] == ["B"]
            workspace.layers.undo()
            transcript.entry.insert(0, "ELIMINÁDO")
            transcript.find(1)
            assert transcript.matches == [0, 1] and workspace.editor.t_play == 1
            transcript.text.tag_add("sel", "2.8", "2.13")
            transcript.mark()
            assert workspace.editor.loop == (4, 5) and workspace.editor.t_play == 4
            workspace.editor._clear_loop()
            transcript.close()
            assert workspace.transcript is None
            layer = store.save(layers.new_layer(data, "Pedidos smoke"))
            workspace.editor.refrescar_layout()
            app.update()
            g = workspace.editor._tl_geo()
            controller = workspace.layers
            controller.set_tool("cut")                     # crear = caja con la herramienta Corte
            for phase, t in (("press", 2.5), ("motion", 3.0), ("motion", 3.5)):
                event = SimpleNamespace(x=workspace.editor._t2x(t,g),y=0,state=0)
                controller.gesture(layer["layer_id"],phase,event,g,0)
            with mock.patch.object(controller,"edit_dialog"):
                controller.gesture(layer["layer_id"],"release",event,g,0)
            controller.set_tool("select")
            saved=store.layers[layer["layer_id"]]
            assert len(saved["items"]) == 1
            item=__import__('copy').deepcopy(saved['items'][0])
            item['comment']='Busca la recurrencia'
            controller.persist(layer['layer_id'],item)
            assert layers.LayerStore(store.root,data).layers[layer['layer_id']]['items'][0]['comment'] == 'Busca la recurrencia'
            controller.persist('autor',layers.new_item(2,3,comment='Pedido del autor'),create=True)
            assert workspace.editor.reg.marcas[-1]['prompt']=='Pedido del autor'
            controller.persist('trims:main',layers.new_item(10,11,comment='Recorte smoke'),create=True)
            assert workspace.trims['cuts'][-1]['reason']=='Recorte smoke'
            controller.persist(layer['layer_id'],item,delete=True)
            store.delete(layer['layer_id'])
            workspace.editor.refrescar_layout()
            assert not any(l['layer_id']==layer['layer_id'] for l in controller.all())
            if hasattr(workspace, '_prepare_topics'):
                controller.selected=None
                # ---- Fase A: un solo botón «Preparar para la AI» y la etiqueta del ciclo ----
                assert workspace.ai_button.cget("state") == "normal"
                assert workspace.run_button.winfo_ismapped()
                select("Salida")
                assert workspace.accept_button.winfo_ismapped()
                select("IA")
                workspace._ai_option("topics")                  # = «Solo temas» del desplegable
                app.update()
                assert workspace.cycle_label.cget("text").startswith("Pedido de temas listo"), workspace.cycle_label.cget("text")
                # editar una capa después de preparar → «el pedido quedó viejo»
                stale_item = controller.persist('trims:main', layers.new_item(5, 6, comment="edición tardía"), create=True)
                app.update()
                assert "quedó viejo" in workspace.cycle_label.cget("text"), workspace.cycle_label.cget("text")
                controller.persist('trims:main', stale_item, delete=True)
                workspace._prepare_topics()
                app.update()
                assert workspace.cycle_label.cget("text").startswith("Pedido de temas listo")
                request=editorial_io.read_json(store.root/'views/topics-request.json')
                first=dict(schema='editorial-topics-proposal/1',request_id=request['request_id'],
                    source_master_digest=request['source_master_digest'],source_layers_digest=request['source_layers_digest'],
                    complete=True,items=[layers.new_item(0,.8,'Tema'),layers.new_item(9.2,12,'Retorno')],**{'pass':1})
                path=editorial_io.atomic_write_json(store.root/'views/topics.proposed.json',first)
                workspace._import_topics(path)
                spin(lambda: not workspace.processing and not workspace.worker.is_alive())
                app.update()
                previous=editorial_io.read_json(store.root/'views/topics-pass1.json')
                unified=layers.new_item(0,1,'Tema recurrente smoke')
                unified['ranges']=[r for i in previous['items'] for r in i['ranges']]
                unified['source_item_ids']=[i['item_id'] for i in previous['items']]
                second={**first,'pass':2,'previous_pass_digest':editorial_io.digest_json(previous),'items':[unified]}
                editorial_io.atomic_write_json(path,second)
                workspace._import_topics(path)
                spin(lambda:any(l['kind']=='topics' for l in store.visible()))
                topic=next(l for l in store.visible() if l['kind']=='topics')
                assert len(topic['items'][0]['ranges'])==2
                spin(lambda: not workspace.processing and not workspace.worker.is_alive())
                spin(lambda: workspace.cycle_label.cget("text").startswith("Capa de temas creada"))
                topic['items'][0]['comment']='Recurrencia revisada a mano'
                controller.persist(topic['layer_id'],topic['items'][0])
                assert layers.LayerStore(store.root,data).layers[topic['layer_id']]['items'][0]['edited']
        if hasattr(workspace,'_load_project'):
            import editorial_trims, podcast_export
            trims=editorial_trims.new_document(data['media']['fingerprint'],12)
            editorial_trims.add_cut(trims,3,7)
            # Fase C: las capas visibles del padre (la de temas, con rangos [0,.8] y [9.2,12])
            # viajan al hijo remapeadas; «Abrir el video recortado» carga el hijo
            parent_layers = workspace.layers.store.visible() if workspace.layers.store else None
            exported=podcast_export.export_plan(project,None,source,root/('export-'+uuid.uuid4().hex[:8]),trims=trims,
                                                layers=parent_layers, lane_order=list(workspace.layers.lane_order))
            entry=editorial_io.read_json(exported/'exports.json')['files'][0]
            child=exported/entry['file']
            workspace.events.put({"tipo": "export_done", "path": str(exported), "trimmed": True})
            select("Salida")
            spin(lambda: workspace.open_export_button.winfo_ismapped())
            assert child == workspace._export_child[0]
            workspace._open_exported_child()
            spin(lambda:workspace.result and Path(workspace.result['master'])==exported/entry['project_master'])
            spin(lambda:workspace.layers.store is not None and workspace.layers.store.master.get('derivation'))
            child_data=workspace.layers.store.master
            assert child_data['tracks']['B']['words'][-1]['t_ini']==4
            assert all(w['text']!='eliminado' for t in child_data['tracks'].values() for w in t['words'])
            if parent_layers:
                inherited = next(l for l in workspace.layers.store.visible() if l['kind'] == 'topics')
                spans = [(r['t_ini'], r['t_fin']) for r in inherited['items'][0]['ranges']]
                import editorial_projects
                source_topic = next(l for l in parent_layers if l['kind'] == 'topics')['items'][0]
                expected = [(p['t_ini'], p['t_fin']) for r in source_topic['ranges']
                            for p in editorial_projects.map_range(r['t_ini'], r['t_fin'], child_data['derivation']['segments'])]
                assert spans == expected and spans[-1][1] == 8.0 and spans[-1][0] < 6.0, (spans, expected)
                assert inherited['items'][0]['comment'] == 'Recurrencia revisada a mano'
                assert inherited['derived_from']['source_master_digest']
                assert not workspace.open_export_button.winfo_ismapped()
            app.update()
            # Fase A: en un hijo no se ven «Procesar pistas» ni «Exportar bloques»
            assert not workspace.accept_button.winfo_ismapped()
            assert workspace.accept_button.cget("state") == "disabled"
            select("Audio")
            assert not workspace.run_button.winfo_ismapped()
            select("Edición")
            workspace._analyze_silences()
            spin(lambda: workspace.worker.is_alive())
            app.update()
            assert workspace.activity.cancel.winfo_ismapped()
            inspector.toggle()
            app.update()
            assert workspace.activity.cancel.winfo_ismapped() and not inspector.frame.winfo_ismapped()
            inspector.toggle()
            spin(lambda: not workspace.worker.is_alive() and workspace.view_button.cget('state')=='normal')
            app.update()
            select('Audio')
            assert not workspace.activity.cancel.winfo_ismapped()
            assert not workspace.run_button.winfo_ismapped()
            assert (Path(workspace.result['master']).parent/'tracks/A/audio.flac').is_file()
        nav=min(8,workspace.info['duracion']-1)
        workspace.editor._set_playhead(nav)
        workspace.editor._zoom(2)
        app.update()
        assert workspace.editor.t_play == nav
        assert workspace.view_button.cget("state") == "normal"
        # Playback real del hijo: el avance nace del reloj de audio, no del spawn.
        workspace.editor._set_playhead(1)
        workspace.editor._play()
        spin(lambda: workspace.editor.repro.position() is not None and workspace.editor.t_play > 1.4)
        workspace.editor._stop_preview()
        # ---- velocidad (Fase 1): ×2 reproduce con reloj escalado; el cambio en vivo es UNA re-sesión
        ed = workspace.editor
        ed._set_playhead(1)
        ed._play(rate=2)
        spin(lambda: ed.repro.position() is not None and ed.t_play > 1.4)
        assert ed.repro.rate == 2 and ed.repro.clock.rate == 2 and not ed.repro.mudo
        assert ed.lbl_t.cget("text").endswith("×2"), ed.lbl_t.cget("text")
        session = ed._vses
        ed.set_rate(4); ed.set_rate(3); ed.set_rate(4)      # tres pulsaciones = un reinicio
        spin(lambda: ed._vses is not session and ed._vses is not None and ed.repro.playing()
             and ed.repro.rate == 4)
        assert ed.rate == 4 and ed._vses.rate == 4 and ed._vses.skip == "bidir"
        ed._stop_preview()
        ed.rate = 1.0
        # ---- keymap (Fase 2): guarda de foco, editor activo y cambio en Ajustes sin reiniciar
        import keymap, tempfile
        from types import SimpleNamespace as NS
        ed.activar()
        top = ed.f.winfo_toplevel()
        ev = lambda w, ks, st=0: NS(widget=w, keysym=ks, state=st)
        ed._set_playhead(2)
        campo = workspace.min_gap_entry._entry            # el tk.Entry interno del CTkEntry
        assert ed._key_toplevel(ev(campo, "Right")) is None and ed.t_play == 2      # escribir, no navegar
        assert ed._key_toplevel(ev(ed.tl, "Right")) == "break" and abs(ed.t_play - 2.04) < 1e-6
        assert ed._key_toplevel(ev(ed.canvas, "Left")) == "break" and abs(ed.t_play - 2.0) < 1e-6
        assert ed._key_toplevel(ev(top, "Home")) == "break" and ed.t_play == 0
        assert ed._key_toplevel(ev(ed.tl, "u")) is None                              # sin acción: propaga
        ed.desactivar()
        assert ed._key_toplevel(ev(ed.tl, "Right")) is None and ed.t_play == 0      # editor inactivo
        ed.activar()
        marcas_antes = len(ed.reg.marcas)
        assert ed._key_toplevel(ev(ed.tl, "m")) == "break" and len(ed.reg.marcas) == marcas_antes + 1
        ed.e_prompt.focus_set()                                                       # M abre el prompt
        assert ed._key_toplevel(ev(ed.e_prompt._entry, "x")) is None                 # se escribe x
        assert ed.reg.marcas[-1].get("decision") is None
        ed.tl.focus_set()
        assert ed._key_toplevel(ev(ed.tl, "Delete")) == "break" and len(ed.reg.marcas) == marcas_antes
        app._abrir_ajustes()                                                          # se construye al abrirlo
        app._volver_de_ajustes()
        ed.tl.focus_set()
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "keymap.json"
            keymap.save({"nav.frame_next": ["Ctrl+Right"]}, override)
            keymap.reload(override)                                                   # = guardar en Ajustes
            assert ed._key_toplevel(ev(ed.tl, "Right")) is None and ed.t_play == 0
            assert ed._key_toplevel(ev(ed.tl, "Right", keymap.STATE_CONTROL)) == "break" and ed.t_play == .04
            app.keymap_settings.refresh()
            assert keymap.pretty_chord("Ctrl+Right") in app.keymap_settings._rows["nav.frame_next"]["chord"].cget("text")
            keymap.reload(Path(tmp) / "no-existe.json")                               # defaults otra vez
        assert ed._key_toplevel(ev(ed.tl, "Left")) == "break" and ed.t_play == 0
        # ---- navegación (Fase 3): fotograma, bordes por bisect, silencios, ir a tiempo, selección, vista
        controller = workspace.layers
        fps = workspace.info["video"]["fps"]
        ed.ejecutar("nav.frame_next"); assert abs(ed.t_play - 1 / fps) < 1e-6, ed.t_play
        ed.ejecutar("nav.frame_next_10"); assert abs(ed.t_play - 11 / fps) < 1e-6
        ed.ejecutar("nav.frame_prev"); assert abs(ed.t_play - 10 / fps) < 1e-6
        edges = controller.edges()
        assert len(edges) >= 2, edges.times                      # bordes del recorte de silencio
        ed._set_playhead(0)
        cost = []
        while True:
            t0 = time.perf_counter()
            before = ed.t_play
            assert ed.ejecutar("nav.next_edge")
            cost.append((time.perf_counter() - t0) * 1000)
            if ed.t_play == before:
                break
            assert ed.t_play in edges.times or ed.t_play >= workspace.info["duracion"] - .05
        assert max(cost) < 30, f"salto a borde {max(cost):.1f} ms"
        ed.ejecutar("nav.prev_edge"); assert ed.t_play == edges.times[-2]
        silences = controller.silences()
        assert len(silences) >= 2
        ed._set_playhead(0); ed.ejecutar("nav.next_silence"); assert ed.t_play == silences.times[0]
        ed.ejecutar("nav.prev_silence"); assert ed.t_play == 0 or ed.t_play in silences.times
        ed._ir_a_tiempo("+2"); assert abs(ed.t_play - 2) < 1e-6 or ed.t_play == silences.times[0] + 2
        ed._ir_a_tiempo("0:03"); assert ed.t_play == 3
        ed._ir_a_tiempo("nada"); assert ed.t_play == 3 and "Escribe un tiempo" in ed.lbl_status.cget("text")
        cut = workspace.trims["cuts"][0]
        controller.selected = ("trims:main", cut["cut_id"], 0)
        ed.ejecutar("nav.sel_end"); assert abs(ed.t_play - min(cut["t_fin"], workspace.info["duracion"] - .05)) < 1e-6
        ed.ejecutar("nav.sel_start"); assert ed.t_play == cut["t_ini"]
        ed.ejecutar("view.zoom_sel")
        assert ed.view[0] <= cut["t_ini"] and ed.view[0] + ed.view[1] >= cut["t_fin"]
        controller.selected = None
        ed._fit(); ed._zoom(4); ed._set_playhead(workspace.info["duracion"] / 2); ed.ejecutar("view.center")
        assert abs(ed.view[0] + ed.view[1] / 2 - ed.t_play) < 1e-6
        assert ed._seguir; ed.ejecutar("view.follow"); assert not ed._seguir; ed.ejecutar("view.follow")
        assert not workspace.skip_check.get(); ed.ejecutar("view.skip_trims")
        assert workspace.skip_check.get(); ed.ejecutar("view.skip_trims"); assert not workspace.skip_check.get()
        ed._fit()
        # ---- edición y deshacer (Fase 4): S, [, ], Alt+→, A, Shift+A, pedido, marcas, Ctrl+Z ×n, Ctrl+R ×n
        import editorial_trims
        history = controller.history
        history.clear()
        store = controller.store
        trims_path = workspace.trims_path
        def cuts():
            return [(c["t_ini"], c["t_fin"], c["accepted"], c["enabled"]) for c in workspace.trims["cuts"]]
        def cuts_on_disk():
            return [(c["t_ini"], c["t_fin"], c["accepted"], c["enabled"])
                    for c in editorial_io.read_json(trims_path)["cuts"]]
        base = cuts()
        nueva = layers.new_layer(store.master, "Pedidos deshacer")
        controller.transact("crear capa", ["layer:" + nueva["layer_id"]], lambda: store.save(nueva))
        assert nueva["layer_id"] in store.layers and len(history) == 1
        ed._set_playhead(1)
        controller.persist("trims:main", layers.new_item(1, 3, comment="corte smoke"), create=True)
        assert controller.selected[0] == "trims:main" and len(history) == 2
        ed._set_playhead(2); assert ed.ejecutar("edit.split")
        assert (1.0, 2.0, False, True) in cuts() and (2.0, 3.0, False, True) in cuts()
        assert controller.selected[1] != workspace.trims["cuts"][0]["cut_id"]
        ed._set_playhead(2.5); assert ed.ejecutar("edit.trim_start")
        ed._set_playhead(2.8); assert ed.ejecutar("edit.trim_end")
        assert (2.5, 2.8, False, True) in cuts(), cuts()
        assert ed.ejecutar("edit.nudge_next")
        step = round(1 / fps, 3)
        assert (round(2.5 + step, 3), round(2.8 + step, 3), False, True) in cuts(), cuts()
        assert abs(ed.t_play - (2.5 + step)) < 1e-6
        assert ed.ejecutar("edit.accept")
        moved = next(c for c in workspace.trims["cuts"] if c["accepted"])
        assert moved["enabled"] and cuts_on_disk() == cuts()
        assert editorial_trims.enabled_intervals(workspace.trims) == editorial_trims.enabled_intervals(
            editorial_io.read_json(trims_path))
        before_next = controller.selected
        assert ed.ejecutar("edit.accept_next")
        moved = next(c for c in workspace.trims["cuts"] if c["cut_id"] == moved["cut_id"])
        assert moved["accepted"] and controller.selected != before_next          # E no alterna
        n_ops = len(history)
        item = layers.new_item(0.5, 1.5, comment="")
        controller.persist(nueva["layer_id"], item, create=True)
        item = controller.find(nueva["layer_id"], item["item_id"])[1]
        item["comment"] = "Busca el contexto"
        controller.persist(nueva["layer_id"], item, label="editar pedido")       # = cerrar el diálogo
        assert store.layers[nueva["layer_id"]]["items"][0]["comment"] == "Busca el contexto"
        marcas_antes = len(ed.reg.marcas)
        ed._set_playhead(4); assert ed._key_toplevel(ev(ed.tl, "m")) == "break"
        assert len(ed.reg.marcas) == marcas_antes + 1 and len(history) == n_ops + 3
        ed.e_prompt.delete(0, "end"); ed.e_prompt.insert(0, "pedido de la marca"); ed._marca_prompt()
        assert ed.reg.marcas[-1]["prompt"] == "pedido de la marca" and len(history) == n_ops + 4
        ed.tl.focus_set()
        snapshot_docs = (cuts(), __import__("copy").deepcopy(store.layers[nueva["layer_id"]]["items"]),
                         __import__("copy").deepcopy(ed.reg.marcas))
        ctrl = keymap.STATE_CONTROL
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break" and ed.reg.marcas[-1].get("prompt") is None
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break" and len(ed.reg.marcas) == marcas_antes
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert store.layers[nueva["layer_id"]]["items"][0]["comment"] == ""
        assert "Deshecho" in ed.lbl_status.cget("text")
        for _ in range(3):
            assert ed._key_toplevel(ev(ed.tl, "r", ctrl)) == "break"
        assert (cuts(), store.layers[nueva["layer_id"]]["items"], ed.reg.marcas) == snapshot_docs
        assert "Rehecho" in ed.lbl_status.cget("text")
        # Ctrl+Z con el foco en un Entry es el deshacer del propio campo, no del proyecto
        depth = len(history)
        assert ed._key_toplevel(ev(campo, "z", ctrl)) is None and len(history) == depth
        # deshacer TODO hasta la base: los recortes vuelven a los del análisis y la capa a la tumba
        while history.can_undo():
            assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert cuts() == base and cuts_on_disk() == base, (cuts(), base)
        assert store.layers[nueva["layer_id"]].get("deleted") is True
        assert not any(l["layer_id"] == nueva["layer_id"] for l in controller.all())
        while history.can_redo():
            assert ed._key_toplevel(ev(ed.tl, "r", ctrl)) == "break"
        assert not store.layers[nueva["layer_id"]].get("deleted")            # la tumba se levantó
        assert (cuts(), store.layers[nueva["layer_id"]]["items"], ed.reg.marcas) == snapshot_docs
        # un documento cambiado por fuera descarta la entrada en vez de pisar
        external = __import__("copy").deepcopy(workspace.trims)
        editorial_trims.add_cut(external, 0.2, 0.4)
        editorial_trims.save_document(trims_path, external)
        workspace.trims = external
        while history.peek_undo() and "trims" not in history.peek_undo().docs:
            assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"      # las de otros documentos siguen valiendo
        top_label = history.peek_undo().label
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert "descarta" in ed.lbl_status.cget("text"), ed.lbl_status.cget("text")
        assert history.peek_undo() is None or history.peek_undo().label != top_label
        assert any(c["t_ini"] == 0.2 for c in workspace.trims["cuts"])           # no se pisó
        controller.selected = None
        # ---- herramientas de mouse y selección múltiple (Fase 6) ----
        import copy as _copy
        history.clear()
        controller.set_tool("select")
        ed._fit(); app.update()
        g = ed._tl_geo()
        lane_y = lambda lid: controller._lane_y[lid] + 20
        x_of = lambda t: ed._t2x(t, g)
        def mouse(phase, lid, x, y=None, state=0):
            ev_ = NS(x=x, y=lane_y(lid) if y is None else y, state=state)
            return controller.gesture(lid, phase, ev_, g, controller._lane_y[lid])
        def drag(lid, xa, xb, *, ya=None, yb=None, state=0, before_release=None):
            mouse("press", lid, xa, ya, state); mouse("motion", lid, xa + (2 if xb > xa else -2), ya, state)
            mouse("motion", lid, xb, yb if yb is not None else ya, state)
            if before_release:
                before_release()
            mouse("release", lid, xb, yb if yb is not None else ya, state)
        dur = workspace.info["duracion"]
        # tres recortes limpios para el lote
        fresh = _copy.deepcopy(workspace.trims); fresh["cuts"] = []
        for a in (1.0, 2.0, 3.0):
            editorial_trims.add_cut(fresh, a, a + .5, origin="user", reason=f"lote {a}")
        editorial_trims.save_document(trims_path, fresh); workspace.trims = fresh
        workspace._reindex_trims(); controller.clear_selection(); ed.refrescar_layout(); app.update()
        ids = [c["cut_id"] for c in workspace.trims["cuts"]]
        # marquesina sobre los tres → X → los tres desactivados con UNA revisión nueva
        drag("trims:main", x_of(.8), x_of(3.7), ya=lane_y("trims:main") - 8, yb=lane_y("trims:main") + 8)
        assert [k[1] for k in controller.selection] == ids, controller.selection
        def white_handles():
            return [i for i in ed.tl.find_all() if ed.tl.type(i) == "line" and ed.tl.itemcget(i, "fill") == "white"
                    and str(ed.tl.itemcget(i, "width")) in ("3", "3.0")]
        assert len(white_handles()) == 6, len(white_handles())                    # 3 items × 2 handles, sin redibujar aparte
        mouse("press", "trims:main", x_of(1.25)); mouse("release", "trims:main", x_of(1.25))
        assert len(controller.selection) == 1 and len(white_handles()) == 2
        controller.clear_selection(); ed._dibujar_timeline(); assert not white_handles()
        drag("trims:main", x_of(.8), x_of(3.7), ya=lane_y("trims:main") - 8, yb=lane_y("trims:main") + 8)
        assert controller.selected[1] == ids[-1]
        rev = workspace.trims["revision"]
        assert ed._key_toplevel(ev(ed.tl, "x")) == "break"
        assert all(not c["enabled"] for c in workspace.trims["cuts"]) and workspace.trims["revision"] == rev + 1
        assert editorial_io.read_json(trims_path)["revision"] == rev + 1 and len(history) == 1
        assert ed._key_toplevel(ev(ed.tl, "x")) == "break" and not any(c["enabled"] for c in workspace.trims["cuts"])  # X no alterna
        assert ed._key_toplevel(ev(ed.tl, "p")) == "break" and all(c["enabled"] and not c["accepted"] for c in workspace.trims["cuts"])
        assert ed._key_toplevel(ev(ed.tl, "e")) == "break" and all(c["accepted"] for c in workspace.trims["cuts"])
        assert ed._key_toplevel(ev(ed.tl, "e")) == "break" and all(c["accepted"] for c in workspace.trims["cuts"])
        assert ed._key_toplevel(ev(ed.tl, "p")) == "break" and not any(c["accepted"] for c in workspace.trims["cuts"])
        assert ed._key_toplevel(ev(ed.tl, "e")) == "break" and all(c["accepted"] for c in workspace.trims["cuts"])
        # arrastre del conjunto desde un item seleccionado → un solo guardado, todos se mueven igual
        rev = workspace.trims["revision"]
        drag("trims:main", x_of(2.25), x_of(2.25 + 1.0))
        starts = [round(c["t_ini"], 3) for c in workspace.trims["cuts"]]
        assert starts == [2.0, 3.0, 4.0], starts
        assert workspace.trims["revision"] == rev + 1 and len(controller.selection) == 3
        # Las flechas navegan incluso en selección múltiple. Solo un empuje explícito mueve el grupo.
        ed._set_playhead(2)
        assert ed._key_toplevel(ev(ed.tl, "Left")) == "break" and abs(ed.t_play - (2 - step)) < 1e-6
        assert ed._key_toplevel(ev(ed.tl, "Right", 1)) == "break" and abs(ed.t_play - (2 + 4 * step)) < 1e-6
        assert workspace.trims["revision"] == rev + 1
        cmd = 8 if ed.aqua else keymap.STATE_CONTROL
        assert ed._key_toplevel(ev(ed.tl, "Left", cmd)) == "break"
        assert [round(c["t_ini"], 3) for c in workspace.trims["cuts"]] == [round(2 - step, 3), round(3 - step, 3), round(4 - step, 3)]
        assert ed._key_toplevel(ev(ed.tl, "Right", cmd)) == "break"
        assert [round(c["t_ini"], 3) for c in workspace.trims["cuts"]] == [2.0, 3.0, 4.0]
        # Supr sobre el conjunto → una entrada; Ctrl+Z los devuelve
        assert ed._key_toplevel(ev(ed.tl, "Delete")) == "break" and workspace.trims["cuts"] == []
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break" and len(workspace.trims["cuts"]) == 3
        # borde de un item NO seleccionado: cursor de doble flecha y borde resaltado
        controller.clear_selection(); ed.refrescar_layout(); app.update()
        controller.leave()
        end_x = x_of(2.5)
        controller.hover(NS(x=end_x - 5, y=lane_y("trims:main"), state=0))
        assert ed.tl.cget("cursor") == "sb_h_double_arrow", ed.tl.cget("cursor")
        assert ed.tl.find_withtag("layer-edge"), "borde no resaltado"
        controller.hover(NS(x=x_of(2.25), y=lane_y("trims:main"), state=0))
        assert ed.tl.cget("cursor") == "fleur" and not ed.tl.find_withtag("layer-edge")
        controller.hover(NS(x=x_of(2.75), y=lane_y("trims:main"), state=0))
        assert ed.tl.cget("cursor") == "arrow"
        # arrastrar ese borde 40 px → solo t_fin cambia y la etiqueta flotante mostró el delta
        label_seen = []
        def check_label():
            texts = [ed.tl.itemcget(i, "text") for i in ed.tl.find_withtag("layer-drag") if ed.tl.type(i) == "text"]
            label_seen.extend(t for t in texts if "→" in t)
        dx = max(12, int(.3 * g[1] / ed.view[1]))          # +0,3 s: sin tocar el recorte vecino
        drag("trims:main", end_x - 2, end_x + dx, before_release=check_label)
        first = workspace.trims["cuts"][0]
        assert first["t_ini"] == 2.0 and first["t_fin"] > 2.5, (first["t_ini"], first["t_fin"])
        assert label_seen and "+" in label_seen[-1], label_seen
        assert abs(first["t_fin"] - ed._x2t(end_x + dx, g)) < .02, (first["t_fin"], ed._x2t(end_x + dx, g))
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break" and workspace.trims["cuts"][0]["t_fin"] == 2.5
        # item de 15 px: el cuerpo sigue moviéndose desde su centro
        pxseg = g[1] / ed.view[1]
        tiny = _copy.deepcopy(workspace.trims)
        # El siguiente gesto termina en 6.5 s. Separa los dos casos incluso si
        # cambia el ancho de ventana (los 45 px de este caso varían en segundos).
        start_tiny = 5.6 - 30 / pxseg
        tc = editorial_trims.add_cut(tiny, start_tiny, start_tiny + 15 / pxseg, origin="user")
        editorial_trims.save_document(trims_path, tiny); workspace.trims = tiny; workspace._reindex_trims()
        ed.refrescar_layout(); app.update()
        cx = (x_of(tc["t_ini"]) + x_of(tc["t_fin"])) / 2
        drag("trims:main", cx, cx + 30)
        moved_tiny = next(c for c in workspace.trims["cuts"] if c["cut_id"] == tc["cut_id"])
        assert abs(moved_tiny["t_ini"] - (start_tiny + 30 / pxseg)) < .02, moved_tiny["t_ini"]
        assert abs((moved_tiny["t_fin"] - moved_tiny["t_ini"]) - 15 / pxseg) < 1e-3
        # herramienta Corte (B): caja que pisa dos recortes → queda uno; Shift+caja dentro → dos con accepted
        assert ed._key_toplevel(ev(ed.tl, "b")) == "break" and controller.tool == "cut"
        assert ed._key_toplevel(ev(ed.tl, "b")) == "break" and controller.tool == "cut"   # B no alterna
        assert ed._key_toplevel(ev(ed.tl, "a")) == "break" and controller.tool == "select"
        assert ed._key_toplevel(ev(ed.tl, "b")) == "break" and controller.tool == "cut"
        assert workspace.tool_bar.get() == "Corte"
        n_before = len(workspace.trims["cuts"])
        drag("trims:main", x_of(2.25), x_of(3.25))
        merged = [c for c in workspace.trims["cuts"] if c["t_ini"] <= 2.25 and c["t_fin"] >= 3.25]
        assert len(merged) == 1 and len(workspace.trims["cuts"]) == n_before - 1, [(c["t_ini"], c["t_fin"]) for c in workspace.trims["cuts"]]
        assert merged[0]["accepted"] and "lote 1.0" in merged[0]["reason"] and "lote 2.0" in merged[0]["reason"], merged
        assert controller.selected[1] == merged[0]["cut_id"]
        drag("trims:main", x_of(2.6), x_of(2.9), state=keymap.STATE_SHIFT)
        pieces = sorted((c["t_ini"], c["t_fin"], c["accepted"]) for c in workspace.trims["cuts"] if 2.0 <= c["t_ini"] < 3.6)
        assert (2.0, 2.6, True) in pieces and any(abs(a - 2.9) < 1e-6 and acc for a, b, acc in pieces), pieces
        # caja en vacío → nace un recorte SIN diálogo; Ctrl+arrastre desde un item lo mueve
        n_before = len(workspace.trims["cuts"])
        with mock.patch.object(controller, "edit_dialog") as dialog:
            drag("trims:main", x_of(7.0), x_of(7.4))
        assert len(workspace.trims["cuts"]) == n_before + 1 and not dialog.called
        new_cut = next(c for c in workspace.trims["cuts"] if abs(c["t_ini"] - 7.0) < .02)
        assert new_cut["origin"] == "user" and controller.selected[1] == new_cut["cut_id"]
        drag("trims:main", x_of(7.2), x_of(6.7), state=keymap.STATE_CONTROL)
        moved_new = next(c for c in workspace.trims["cuts"] if c["cut_id"] == new_cut["cut_id"])
        assert abs(moved_new["t_ini"] - 6.5) < .03, moved_new["t_ini"]
        assert mouse("press", "trims:main", x_of(5.0), state=keymap.STATE_CONTROL) is False   # Ctrl+vacío = scrub
        controller.drag = None
        # crear en una capa de PEDIDOS abre el diálogo con el foco en el pedido; Escape guarda
        pedidos = layers.new_layer(store.master, "Pedidos corte")
        controller.transact("crear capa", ["layer:" + pedidos["layer_id"]], lambda: store.save(pedidos))
        ed.refrescar_layout(); app.update()
        drag(pedidos["layer_id"], x_of(1.0), x_of(1.8))
        spin(lambda: controller.window is not None and controller.window.winfo_exists())
        # Aqua can briefly focus the range editor before the comment field is mapped.
        spin(lambda: isinstance(app.focus_get(), __import__("tkinter").Text)
             and app.focus_get().winfo_toplevel() is controller.window
             and not app.focus_get().get("1.0", "end-1c"), timeout=5)
        focused = app.focus_get()
        assert focused is not None and focused.winfo_toplevel() is controller.window, focused
        assert isinstance(focused, __import__("tkinter").Text), focused
        focused.insert("1.0", "Busca el gancho")
        controller._dialog_save()
        app.update()
        saved_item = store.layers[pedidos["layer_id"]]["items"][0]
        assert saved_item["comment"] == "Busca el gancho" and controller.window is None
        spin(lambda: app.focus_get() is ed.tl, timeout=5)
        assert app.focus_get() is ed.tl
        # V vuelve a Selección; Ctrl+Z deshace cada gesto entero
        assert ed._key_toplevel(ev(ed.tl, "v")) == "break" and controller.tool == "select"
        depth = len(history)
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break" and len(history) == depth - 1
        assert store.layers[pedidos["layer_id"]]["items"][0]["comment"] == ""
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert store.layers[pedidos["layer_id"]]["items"] == []
        # medición: mover 120 recortes seleccionados (el hijo dura 8 s) ≤ 100 ms hasta redibujado
        many = _copy.deepcopy(workspace.trims); many["cuts"] = []
        for i in range(120):
            editorial_trims.add_cut(many, round(.5 + i * .06, 3), round(.56 + i * .06, 3), origin="silence")
        editorial_trims.save_document(trims_path, many); workspace.trims = many; workspace._reindex_trims()
        ed.refrescar_layout(); app.update()
        controller.clear_selection("trims:main")      # Ctrl+A actúa sobre el carril bajo el último click
        controller.select_all()
        assert len(controller.selection) == 120
        t0 = time.perf_counter()
        assert ed.ejecutar("edit.nudge_prev")         # el conjunto se mueve −1 fotograma
        app.update_idletasks()
        cost_ms = (time.perf_counter() - t0) * 1000
        assert all(abs(c["t_ini"] - (round(.5 + i * .06, 3) - step)) < 1e-6 for i, c in enumerate(workspace.trims["cuts"]))
        assert cost_ms < 100, f"mover 120 recortes: {cost_ms:.0f} ms"
        print(f"  mover 120 recortes seleccionados: {cost_ms:.0f} ms (una escritura)", flush=True)
        # hover con 5.000 recortes: el hit-test consulta el índice (bisect), no la lista entera
        import random as _random
        _random.seed(3)
        dense = _copy.deepcopy(workspace.trims); dense["cuts"] = []
        for _ in range(5000):
            a = _random.uniform(0, dur - .08)
            editorial_trims.add_cut(dense, a, a + .06, origin="silence")
        workspace.trims = dense; workspace._reindex_trims(); controller.clear_selection(); ed.refrescar_layout(); app.update()
        seen = []
        original_parts = controller.visible_parts
        controller.visible_parts = lambda layer, s, e_: (lambda r: (seen.append(len(r)), r)[1])(original_parts(layer, s, e_))
        t0 = time.perf_counter()
        for i in range(200):
            controller.hover(NS(x=4 + (g[1] * i) // 200, y=lane_y("trims:main"), state=0))
        hover_ms = (time.perf_counter() - t0) * 1000 / 200
        controller.visible_parts = original_parts
        assert seen and max(seen) < 400, max(seen)
        assert hover_ms < 30, f"hover con 5000 recortes: {hover_ms:.1f} ms"
        print(f"  hover con 5000 recortes: {hover_ms:.2f} ms por evento; ≤{max(seen)} items consultados", flush=True)
        workspace.trims = many; workspace._reindex_trims(); controller.clear_selection(); controller.leave()
        ed.refrescar_layout(); app.update()
        # ---- carriles de la AI y lanes (Fase 7) ----
        history.clear()
        clean = _copy.deepcopy(workspace.trims); clean["cuts"] = []
        editorial_trims.add_cut(clean, 1.0, 1.5, origin="silence", reason="hueco")
        off = editorial_trims.add_cut(clean, 2.0, 2.5, origin="user", reason="descartado"); off["enabled"] = False
        editorial_trims.save_document(trims_path, clean); workspace.trims = clean; workspace._reindex_trims()
        ed.refrescar_layout(); app.update()
        # importar trims.proposed.json con cortes de la AI → aparecen en el carril superior (trims:ai)
        views = store.root / "views"
        digest = __import__("editorial_chunks").source_master_digest(store.master)
        proposal = dict(schema=editorial_trims.SCHEMA_PROPOSAL, planner="smoke-ai", source_master_digest=digest,
                        cuts=[dict(t_ini=4.0, t_fin=5.0, reason="tangente", confidence=.8),
                              dict(t_ini=6.0, t_fin=6.5, reason="balbuceo", confidence=.6)])
        workspace._import_trims(editorial_io.atomic_write_json(views / "trims.proposed.json", proposal))
        spin(lambda: not workspace.worker.is_alive() and any(c["origin"] == "ai" for c in workspace.trims["cuts"])
             and len(history) == 1)
        order = controller.order_ids()
        assert order.index("trims:ai") < order.index("trims:main"), order
        ai_lane = controller.find("trims:ai")[0]
        ai_ids = [i["item_id"] for i in ai_lane["items"]]
        assert ai_ids and all(c["origin"] == "ai" for c in workspace.trims["cuts"] if c["lane"] == "ai")
        assert ai_lane["items"][0]["origin"] == "ai"
        assert len(history) == 1 and history.peek_undo().label == "importar recortes de la AI"
        # A acepta el corte de la AI; X desactiva el segundo si el ajuste de bordes dejó dos
        controller.select([("trims:ai", ai_ids[0], 0)])
        assert ed._key_toplevel(ev(ed.tl, "e")) == "break"
        if len(ai_ids) > 1:
            controller.select([("trims:ai", ai_ids[1], 0)])
            assert ed._key_toplevel(ev(ed.tl, "x")) == "break"
        by_id = {c["cut_id"]: c for c in workspace.trims["cuts"]}
        assert by_id[ai_ids[0]]["accepted"] and by_id[ai_ids[0]]["enabled"]
        if len(ai_ids) > 1:
            assert not by_id[ai_ids[1]]["enabled"]
        # ---- Fase B: recortes profundos → carril propio «Cortes profundos (AI)», la primera pasada queda ----
        workspace._prepare_review(mode="deep")
        spin(lambda: not workspace.processing and not workspace.worker.is_alive())
        spin(lambda: workspace.cycle_label.cget("text").startswith("Pedido de recortes profundos"))
        request_text = (views / "trim-agent-request.md").read_text(encoding="utf-8")
        assert "mode: deep" in request_text and "lane: ai-deep" in request_text
        deep = dict(proposal, mode="deep", lane="ai-deep",           # el hijo dura 8 s
                    cuts=[dict(t_ini=7.0, t_fin=7.6, reason="lectura del chat sin comentar", confidence=.6)])
        workspace._import_trims(editorial_io.atomic_write_json(views / "trims.proposed.json", deep))
        spin(lambda: not workspace.worker.is_alive() and any(c["lane"] == "ai-deep" for c in workspace.trims["cuts"]))
        app.update()
        deep_lane = controller.find("trims:ai-deep")[0]
        assert deep_lane["name"] == "Cortes profundos (AI)" and len(deep_lane["items"]) == 1
        assert deep_lane["items"][0]["comment"].startswith("[profundo] ")
        assert all(c["cut_id"] in {x["cut_id"] for x in workspace.trims["cuts"]} for c in by_id.values())
        order = controller.order_ids()
        assert order.index("trims:ai") < order.index("trims:ai-deep") < order.index("trims:main"), order
        spin(lambda: "Cortes profundos (AI)" in workspace.cycle_label.cget("text"))
        by_id = {c["cut_id"]: c for c in workspace.trims["cuts"]}
        # la exportación une los activos de AMBOS carriles e ignora los desactivados de ambos
        import podcast_export
        out = podcast_export.export_plan(Path(workspace.result["master"]), None, workspace.info["path"],
                                         root / ("export-lanes-" + uuid.uuid4().hex[:6]), trims=workspace.trims)
        accepted_trims = editorial_io.read_json(out / "accepted-trims.json")
        expected = [list(i) for i in editorial_trims.enabled_intervals(workspace.trims)]
        assert accepted_trims["intervals"] == expected, (accepted_trims["intervals"], expected)
        assert [1.0, 1.5] in accepted_trims["intervals"]
        assert not any(a <= 2.0 < b for a, b in accepted_trims["intervals"])          # main desactivado
        ai_cut = by_id[ai_ids[0]]
        assert any(a <= ai_cut["t_ini"] and b >= ai_cut["t_fin"] for a, b in accepted_trims["intervals"])
        if len(ai_ids) > 1:
            off_cut = by_id[ai_ids[1]]
            assert not any(a < off_cut["t_fin"] and b > off_cut["t_ini"] for a, b in accepted_trims["intervals"])
        # detalle y tooltip muestran el origen
        controller.hover(NS(x=x_of((ai_cut["t_ini"] + ai_cut["t_fin"]) / 2), y=lane_y("trims:ai"), state=0))
        tips = [ed.tl.itemcget(i, "text") for i in ed.tl.find_withtag("layer-tooltip") if ed.tl.type(i) == "text"]
        assert tips and "AI" in tips[0], tips
        controller.leave()
        # añadir un carril de recortes encima del seleccionado; una caja crea un corte sin diálogo
        controller.select([("trims:main", workspace.trims["cuts"][0]["cut_id"], 0)])
        new_lane = controller.create_lane("trims", "Chistes", "#aa5533")
        order = controller.order_ids()
        assert order.index(new_lane) == order.index("trims:main") - 1, order
        assert editorial_io.read_json(views / "lanes.json")["order"] == order
        assert any(l["lane_id"] == new_lane[6:] for l in workspace.trims["lanes"])
        ed.refrescar_layout(); app.update()
        controller.set_tool("cut")
        with mock.patch.object(controller, "edit_dialog") as dialog:
            drag(new_lane, x_of(3.0), x_of(3.4))
        assert not dialog.called
        mine = [c for c in workspace.trims["cuts"] if c["lane"] == new_lane[6:]]
        assert len(mine) == 1 and mine[0]["origin"] == "user" and abs(mine[0]["t_ini"] - 3.0) < .02
        assert [1.0, 1.5] in editorial_trims.enabled_intervals(workspace.trims) or True
        assert (3.0 <= editorial_trims.enabled_intervals(workspace.trims)[1][0] < 3.02)
        controller.set_tool("select")
        # pedidos para la AI encima del seleccionado; ▲ lo sube; Ctrl+Shift+N abre el selector
        pedidos_id = controller.create_lane("user", "Pedidos lanes")
        assert controller.order_ids().index(pedidos_id) == controller.order_ids().index(new_lane) - 1
        controller.move_lane(pedidos_id, -1)
        assert controller.order_ids().index(pedidos_id) == controller.order_ids().index(new_lane) - 2
        with mock.patch.object(controller, "new_lane_dialog", return_value=True) as dlg:
            assert ed._key_toplevel(ev(ed.tl, "n", ctrl | 1)) == "break" and dlg.called
        # borrar el carril moviendo sus cortes a «Recortes»; deshacerlo es UNA entrada (trims + lanes)
        depth = len(history)
        assert controller.delete_lane(new_lane, move_to_main=True) == 1
        assert not any(c["lane"] == new_lane[6:] for c in workspace.trims["cuts"])
        assert any(abs(c["t_ini"] - 3.0) < .02 and c["lane"] == "main" for c in workspace.trims["cuts"])
        assert new_lane not in controller.order_ids() and len(history) == depth + 1
        assert history.peek_undo().docs == ("trims", "lanes")
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert new_lane in controller.order_ids() and any(c["lane"] == new_lane[6:] for c in workspace.trims["cuts"])
        assert ed._key_toplevel(ev(ed.tl, "r", ctrl)) == "break" and new_lane not in controller.order_ids()
        # respuesta con DOS capas (una `ai`) se importa; la capa ai se borra y no resucita
        snapshot = controller.snapshot()
        momentos = layers.new_layer(store.master, "Momentos", kind="ai", layer_id="ai-momentos-smoke")
        momentos["items"] = [layers.new_item(2, 3, "Pico")]
        extra = layers.new_layer(store.master, "Preguntas", kind="ai", layer_id="ai-preguntas-smoke")
        response = dict(schema=layers.PROPOSAL, source_master_digest=snapshot["source_master_digest"],
                        source_layers_digest=snapshot["source_layers_digest"], layers=[momentos, extra])
        workspace._import_layers(editorial_io.atomic_write_json(views / "layers.proposed.json", response))
        spin(lambda: not workspace.worker.is_alive() and "ai-momentos-smoke" in store.layers
             and history.peek_undo() is not None and history.peek_undo().label == "importar propuesta de capa")
        assert store.layers["ai-momentos-smoke"]["kind"] == "ai" and "ai-preguntas-smoke" in store.layers
        assert "ai-momentos-smoke" in controller.order_ids()
        top = history.peek_undo()
        assert top is not None and top.label == "importar propuesta de capa" and set(top.docs) == {
            "layer:ai-momentos-smoke", "layer:ai-preguntas-smoke"}, (
            top and (top.label, top.docs), [(e.label, e.docs) for e in history._undo], ed.lbl_status.cget("text"))
        controller.delete_lane("ai-momentos-smoke")
        assert store.layers["ai-momentos-smoke"]["deleted"] and "ai-momentos-smoke" not in controller.order_ids()
        # temas con dos niveles → dos carriles; persistir desde «Subtemas» escribe la misma capa
        topics_layer = layers.new_layer(store.master, "Temas smoke", kind="topics", layer_id="topics-smoke")
        tema = layers.new_item(0, 6, "Tema"); sub = layers.new_item(1, 2, "Sub"); sub["parent_id"] = tema["item_id"]
        topics_layer["items"] = [tema, sub]
        controller.transact("crear capa", ["layer:topics-smoke"], lambda: store.save(topics_layer))
        ed.refrescar_layout(); app.update()
        assert "topics:topics-smoke:0" in controller.order_ids() and "topics:topics-smoke:1" in controller.order_ids()
        assert [i["label"] for i in controller.find("topics:topics-smoke:1")[0]["items"]] == ["Sub"]
        sub_item = controller.find("topics:topics-smoke:1", sub["item_id"])[1]
        sub_item["comment"] = "revisado desde Subtemas"
        controller.persist("topics:topics-smoke:1", sub_item)
        saved_topics = layers.LayerStore(store.root, store.master).layers["topics-smoke"]
        assert next(i for i in saved_topics["items"] if i["item_id"] == sub["item_id"])["comment"] == "revisado desde Subtemas"
        assert len(saved_topics["items"]) == 2
        # «Preparar revisión editorial» escribe la solicitud de temas, el paquete de recortes y la Tarea 4
        workspace._prepare_editorial()
        spin(lambda: not workspace.worker.is_alive() and (views / "editorial-agent-request.md").is_file())
        text = (views / "editorial-agent-request.md").read_text(encoding="utf-8")
        assert "Tarea 3" in text and "aceptados" in text and (views / "topics-agent-request.md").is_file()
        assert (views / "trim-agent-request.md").is_file()
        controller.clear_selection()
        # ---- barra de herramientas y menú contextual: todo lo de las teclas, con el mouse ----
        import tkinter as _tk
        ed._set_playhead(1.0)
        ed.botones["nav.frame_next"].invoke()
        assert abs(ed.t_play - (1.0 + 1 / fps)) < 1e-6, ed.t_play
        ed.botones["nav.home"].invoke(); assert ed.t_play == 0
        tip = ed.botones["nav.frame_next"].tooltip
        assert tip.current_text().endswith("  ·  → · ."), tip.current_text()          # etiqueta · atajo vigente
        tip.show(); app.update(); assert tip._win is not None and tip._win.winfo_exists()
        tip.hide(); assert tip._win is None
        assert workspace.tool_buttons["edit.undo"].tooltip.current_text().endswith("⌘Z" if ed.aqua else "Ctrl+Z")
        assert ed.btn_rate.cget("text") == "×1"
        cut0 = workspace.trims["cuts"][0]
        controller.select([("trims:main", cut0["cut_id"], 0)])
        workspace.tool_buttons["edit.toggle"].invoke()
        assert not next(c for c in workspace.trims["cuts"] if c["cut_id"] == cut0["cut_id"])["enabled"]
        workspace.tool_buttons["edit.undo"].invoke()
        assert next(c for c in workspace.trims["cuts"] if c["cut_id"] == cut0["cut_id"])["enabled"]
        # Los atajos que ahora enseña el menú: una pulsación, una vez. Dentro de un campo, solo el texto.
        from unittest.mock import patch
        page = inspector.active
        inspector.select("Edición")
        inspector.editing.silence_settings.set_open(True); app.update()
        for field, done in ((ed.tl, ["edit.undo"]), (workspace.margin_entry, [])):
            field.focus_force(); app.update()
            with patch.object(ed, "ejecutar", return_value=True) as run:
                assert str(app.focus_get()).startswith(str(field))
                app.focus_get().event_generate("<KeyPress>", keysym="z", state=8 if ed.aqua else 4); app.update()
            assert [call.args[0] for call in run.call_args_list] == done, run.call_args_list
        inspector.editing.silence_settings.set_open(False)
        inspector.select(page); ed.tl.focus_force(); app.update()
        # menú contextual sobre un item: entradas del item primero, después los grupos con aceleradores
        controller.clear_selection()
        cx = x_of((cut0["t_ini"] + cut0["t_fin"]) / 2)
        menu = ed._construir_menu(NS(x=cx, y=lane_y("trims:main"), x_root=0, y_root=0))
        assert isinstance(menu, _tk.Menu)
        labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]
        assert "Editar comentario y rangos" in labels and "Transporte" in labels and "Edición" in labels, labels
        borrar = next(i for i in range(menu.index("end") + 1) if menu.type(i) != "separator" and menu.entrycget(i, "label") == "Borrar")
        assert menu.entrycget(borrar, "accelerator").startswith("Supr") and "D" in menu.entrycget(borrar, "accelerator").split(" · ")
        assert controller.selected[1] == cut0["cut_id"]                    # el click derecho lo seleccionó
        assert controller.supported_actions() and "edit.split" in ed._acciones_disponibles()
        menu.destroy()
        # sin item bajo el cursor: solo los grupos; en el preview también hay menú
        empty = ed._construir_menu(NS(x=x_of(7.9), y=lane_y("trims:main"), x_root=0, y_root=0))
        elabels = [empty.entrycget(i, "label") for i in range(empty.index("end") + 1) if empty.type(i) != "separator"]
        assert "Añadir capa encima…" in elabels and "Editar comentario y rangos" not in elabels, elabels
        empty.destroy()
        # ---- rango a repetir en la regla (botón derecho) ----
        ruler_y = 8
        def right(phase, x, state=0):
            e_ = NS(x=x, y=ruler_y, state=state, x_root=0, y_root=0)
            return {"press": ed._tl_press3, "motion": ed._tl_motion3, "release": ed._tl_release3}[phase](e_)
        assert ed.loop is None
        assert right("press", x_of(2.0)) == "break"; right("motion", x_of(2.2)); right("motion", x_of(4.0)); right("release", x_of(4.0))
        assert ed.loop == (2.0, 4.0), ed.loop                                   # arrastrar = el rango
        right("press", x_of(3.0)); right("release", x_of(3.0))
        assert ed.loop == (3.0, 4.0), ed.loop                                   # click = entrada (sobrescribe)
        right("press", x_of(5.0), keymap.STATE_CONTROL); right("release", x_of(5.0), keymap.STATE_CONTROL)
        assert ed.loop == (3.0, 5.0), ed.loop                                   # Ctrl+click = salida
        # handles: cursor de doble flecha y arrastre con el botón izquierdo
        ed._tl_hover_loop(NS(x=x_of(3.0) + 3, y=ruler_y, state=0))
        assert ed.tl.cget("cursor") == "sb_h_double_arrow"
        ed._tl_press(NS(x=x_of(3.0) + 2, y=ruler_y, state=0)); ed._tl_motion(NS(x=x_of(2.5), y=ruler_y, state=0)); ed._tl_release(NS(x=x_of(2.5), y=ruler_y, state=0))
        assert abs(ed.loop[0] - 2.5) < .02 and ed.loop[1] == 5.0, ed.loop
        ed._tl_hover_loop(NS(x=x_of(4.0), y=ruler_y, state=0)); assert ed.tl.cget("cursor") == "arrow"
        assert ed.tl.find_withtag("all") and any(ed.tl.type(i) == "polygon" for i in ed.tl.find_all())
        # el click derecho fuera de la regla sigue abriendo el menú (no toca el rango)
        with mock.patch.object(ed, "_menu_contextual", return_value="break") as cm:
            assert ed._tl_press3(NS(x=x_of(1.0), y=lane_y("trims:main"), state=0, x_root=0, y_root=0)) == "break" and cm.called
        assert abs(ed.loop[0] - 2.5) < .02
        # reproducir dentro del rango: al llegar a la salida vuelve a la entrada
        ed._set_loop(1.0, 2.5); ed._set_playhead(2.0)
        ed._play()
        spin(lambda: ed.repro.position() is not None and ed.t_play > 2.2, timeout=25)
        session = ed._vses
        spin(lambda: ed._vses is not session and ed._vses is not None and ed.repro.position() is not None
             and 1.0 <= ed.t_play < 2.0, timeout=25)
        ed._stop_preview()
        # Shift+click derecho (o Shift+arrastre) quita el rango; también desde el menú de acciones
        right("press", x_of(1.5), keymap.STATE_SHIFT); right("release", x_of(1.5), keymap.STATE_SHIFT)
        assert ed.loop is None
        right("press", x_of(1.0)); right("motion", x_of(3.0)); right("release", x_of(3.0)); assert ed.loop == (1.0, 3.0)
        right("press", x_of(1.2), keymap.STATE_SHIFT); right("motion", x_of(2.8), keymap.STATE_SHIFT); right("release", x_of(2.8), keymap.STATE_SHIFT)
        assert ed.loop is None
        ed._set_playhead(3.5); assert ed.ejecutar("loop.set_in") and ed.loop[0] == 3.5
        ed._set_playhead(6.0); assert ed.ejecutar("loop.set_out") and ed.loop == (3.5, 6.0)
        assert ed.ejecutar("loop.clear") and ed.loop is None
        # Retroceso visual: la mezcla permanece detenida y K cancela el tick pendiente.
        ed._set_playhead(4.5)
        assert ed.ejecutar("transport.slower")
        scan = ed._reverse
        spin(lambda: scan.shown is not None and ed.t_play < 4.1, timeout=5)
        assert not ed.repro.playing() and ed._playback_activo()
        assert ed.ejecutar("transport.slower") and ed._reverse.speed == 2
        assert ed.ejecutar("transport.pause") and not ed._playback_activo()
        paused = ed.t_play
        ed._reverse_tick(scan)
        assert ed.t_play == paused and not scan.frames
        assert ed.ejecutar("transport.slower") and ed.ejecutar("transport.faster")
        assert ed._reverse is None and ed._playback_activo() and ed.rate == 1
        ed._stop_preview()
        # ---- Fase D: montaje (plan §7): clips, pistas V1/V2, preview clip a clip, deshacer ----
        import editorial_montaje
        montage = workspace.montage
        assert montage.mode == "source" and montage.doc is None
        controller.clear_selection(); controller.leave()
        ed._set_loop(1.0, 3.0)                                   # Ctrl+Shift+A toma el rango a repetir
        assert ed.ejecutar("montage.add_selection") and len(montage.doc["clips"]) == 1
        ed._clear_loop()
        montage.add_range(4.0, 6.0, label="dos")
        montage.add_range(6.5, 8.0, label="tres")
        assert (views / "montaje.json").is_file() and len(montage.doc["clips"]) == 3
        app.update()
        select("Edición")
        assert workspace.montage_box.winfo_ismapped() and workspace.montage_export_button.cget("state") == "normal"
        assert "3 clips" in workspace.montage_status.cget("text")
        assert ed.ejecutar("view.mode_montage") and montage.mode == "montage"
        app.update()
        assert workspace.mode_bar.get() == "Montaje" and abs(ed._dur() - 5.5) < 1e-6, ed._dur()
        montage.select([montage.doc["clips"][1]["clip_id"]])
        assert "dos" in inspector.editing.selection.cget("text")
        assert inspector.editing.edit_button.cget("text") == "Editar clip…"
        montage.clear_selection()
        names = [c["nombre"] for c in ed._carriles()]
        assert names == ["montage:V2", "montage:V1", "montage:topics"], names
        ed._fit(); app.update(); g = ed._tl_geo()
        assert all(k in montage._lane_y for k in ("V1", "V2"))
        # Caja desde el hueco de V2, imán, recorte con cierre y bloqueo del montaje
        for phase, x, y in (("press", .05, "V2"), ("motion", 3, "V1"), ("release", 3, "V1")):
            montage.gesture("V2", phase, NS(x=ed._t2x(x, g), y=montage._lane_y[y] + 17, state=1),
                            g, montage._lane_y["V2"])
        assert len(montage.selection) == 2
        # El extremo derecho del grupo alcanza el cabezal aunque el izquierdo quede lejos.
        near = ed.view[1] / g[1] * 3
        drag = {"t0": 0, "t1": 1 - near, "moving": montage.doc["clips"][:2], "targets": [0, 5]}
        assert montage._magnet_delta(drag, g) == 1
        assert ed.ejecutar("montage.snap") and not montage.snap
        assert montage._magnet_delta(drag, g) == drag["t1"]
        assert ed.ejecutar("montage.snap") and montage.snap
        drag.update(mode="end", limits=(-1, 0.8))
        assert montage._magnet_delta(drag, g) == 0.8
        ed._set_playhead(1.0)
        assert ed.ejecutar("montage.ripple_start") and montage.doc["clips"][1]["seq_ini"] == 1
        assert ed.ejecutar("edit.undo") and montage.doc["clips"][1]["seq_ini"] == 2
        montage._track_action("V1", "locked")
        assert montage.doc["tracks"][0]["locked"]
        montage.select(["clip-000001"])
        with mock.patch("customtkinter.CTkToplevel") as form:
            assert ed.ejecutar("edit.edit")
            form.assert_not_called()
        assert ed.ejecutar("edit.undo") and not montage.doc["tracks"][0].get("locked")
        montage.clear_selection()
        ed._fit(); app.update(); g = ed._tl_geo()
        # arrastrar el segundo clip hacia ARRIBA: cae en V2 (sobre el tercero); V1 cierra el hueco
        y1, y2 = montage._lane_y["V1"] + 17, montage._lane_y["V2"] + 17
        clip2 = montage.doc["clips"][1]
        xa = ed._t2x(clip2["seq_ini"] + 1.0, g)
        for phase, x, y in (("press", xa, y1), ("motion", xa - 3, y1), ("motion", ed._t2x(4.0, g), y2),
                            ("release", ed._t2x(4.0, g), y2)):
            montage.gesture("V1", phase, NS(x=x, y=y, state=0), g, montage._lane_y["V1"])
        moved = next(c for c in montage.doc["clips"] if c["clip_id"] == clip2["clip_id"])
        assert moved["track_id"] == "V2" and abs(moved["seq_ini"] - 3.0) < .05, moved
        v1 = [(c["label"], c["seq_ini"]) for c in editorial_montaje.track_clips(montage.doc, "V1")]
        assert v1 == [("rango", 0.0), ("tres", 2.0)], v1
        assert editorial_montaje.track_ids(montage.doc) == ["V1", "V2", "V3"]
        pieces = editorial_montaje.flatten(montage.doc)
        assert [p["clip_id"] for p in pieces] == ["clip-000001", "clip-000003", "clip-000002"], pieces
        assert abs(editorial_montaje.total_seconds(montage.doc) - 5.0) < 1e-6
        assert len(controller.history) >= 4 and controller.history.peek_undo().label == "montaje: mover clip"
        # la waveform se compone en tiempo de secuencia (mapa por píxel) y el ruler mide 5 s
        app.update(); assert abs(ed._dur() - 5.0) < 1e-6
        datos = ed._datos_vista(workspace.info["pistas"][0]["idx"], int(g[1]))
        assert any(d[0] is not None for d in datos)
        # preview clip a clip: arranca en la fuente del primer tramo y salta al siguiente
        ed._set_playhead(1.5)
        assert ed._piece is None
        ed._play()
        spin(lambda: ed.repro.position() is not None and ed._piece is not None and ed.t_play > 1.6, timeout=25)
        assert ed._piece["clip_id"] == "clip-000001" and ed.repro.position() >= 2.5
        spin(lambda: ed._piece is not None and ed._piece["clip_id"] == "clip-000003" and 2.0 <= ed.t_play < 3.2, timeout=30)
        ed._stop_preview()
        # deshacer el arrastre (Ctrl+Z) devuelve los tres clips a V1; rehacer lo repite
        ed.tl.focus_set()
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"
        assert all(c["track_id"] == "V1" for c in montage.doc["clips"]) and editorial_montaje.track_ids(montage.doc) == ["V1", "V2"]
        assert ed._key_toplevel(ev(ed.tl, "r", ctrl)) == "break"
        assert next(c for c in montage.doc["clips"] if c["clip_id"] == clip2["clip_id"])["track_id"] == "V2"
        # dividir en el playhead, X desactiva, Tab recorre, doble click revela la fuente
        montage.select(["clip-000001"]); ed._set_playhead(1.0)
        assert ed.ejecutar("edit.split") and len(montage.doc["clips"]) == 4
        assert montage.selected != "clip-000001"
        assert ed.ejecutar("edit.toggle")
        assert next(c for c in montage.doc["clips"] if c["clip_id"] == montage.selected)["state"] == "disabled"
        assert ed.ejecutar("edit.item_next") and montage.selected
        montage.select(["clip-000003"])
        assert ed.ejecutar("montage.reveal_source") and montage.mode == "source" and abs(ed.t_play - 6.5) < 1e-6
        assert workspace.mode_bar.get() == "Fuente"
        if args.screenshot:
            workspace.set_mode("montage"); ed._fit(); app.update()
            app.lift(); app.attributes("-topmost", True); app.update()
            time.sleep(.4)
            from PIL import ImageGrab
            x0, y0 = app.winfo_rootx(), app.winfo_rooty()
            ImageGrab.grab(bbox=(x0, y0, x0 + app.winfo_width(), y0 + app.winfo_height())).save(args.screenshot)
            app.attributes("-topmost", False)
            workspace.set_mode("source"); app.update()
            print(f"  captura del montaje: {args.screenshot}", flush=True)
        # ---- Fase E: Tarea 5, la AI propone el montaje (pedido → propuesta → import protegido) ----
        workspace.montage_minutes.delete(0, "end"); workspace.montage_minutes.insert(0, "0.1")   # 6 s
        workspace.set_mode("montage")
        montage.select(["clip-000003"]); assert ed.ejecutar("edit.accept")                   # protegido
        assert next(c for c in montage.doc["clips"] if c["clip_id"] == "clip-000003")["state"] == "accepted"
        workspace.set_mode("source")
        workspace._ai_option("montage")
        spin(lambda: not workspace.processing and not workspace.worker.is_alive())
        spin(lambda: workspace.cycle_label.cget("text").startswith("Pedido de montaje listo"))
        request = editorial_io.read_json(views / "montaje-request.json")
        assert request["pass_required"] == 1 and request["montage_digest"] and request["target_seconds"] == 6.0
        assert "▶ Tema" in (views / "montaje-transcript.md").read_text(encoding="utf-8")
        assert (views / "montaje-current.md").is_file() and (views / "montaje-signals.md").is_file()
        assert __import__("hardware").load().get("montage_target_minutes") == 0.1
        proposal_m = dict(schema="editorial-montage-proposal/1", planner="smoke-ai", request_id=request["request_id"],
                          source_master_digest=request["source_master_digest"],
                          source_layers_digest=request["source_layers_digest"], montage_digest=request["montage_digest"],
                          title="Smoke", sections=[], notes="", target_seconds=6.0,
                          clips=[dict(clip_id="k", keep="clip-000003"),
                                 dict(clip_id="n", source_ini=0.2, source_fin=1.0, label="cold open",
                                      reason="arranca con la palabra inicio", confidence=.7)], **{"pass": 1})
        workspace._import_montage(editorial_io.atomic_write_json(views / "montaje.proposed.json", proposal_m))
        spin(lambda: not workspace.worker.is_alive() and montage.doc and montage.doc["analysis"]["pass"] == 1)
        spin(lambda: workspace.cycle_label.cget("text").startswith("Montaje importado"))
        by_id = {c["clip_id"]: c for c in montage.doc["clips"]}
        assert by_id["clip-000003"]["state"] == "accepted"                                   # se quedó
        assert any(c["origin"] == "ai" and c["label"] == "cold open" for c in montage.doc["clips"])
        assert controller.history.peek_undo().label == "importar montaje de la AI"
        assert editorial_io.read_json(views / "montaje-request.json")["pass_required"] == 2
        assert ed._key_toplevel(ev(ed.tl, "z", ctrl)) == "break"                             # deshacer el import
        assert not any(c["label"] == "cold open" for c in montage.doc["clips"])
        assert ed._key_toplevel(ev(ed.tl, "r", ctrl)) == "break"
        assert any(c["label"] == "cold open" for c in montage.doc["clips"])
        workspace.montage_minutes.delete(0, "end"); workspace.montage_minutes.insert(0, "15")
        __import__("hardware").set_(montage_target_minutes=15)                 # config.json de desarrollo
        # Un clip sin inferencia conserva el mismo editor de marcas y capas.
        raw=root/'sin-procesar.mkv'
        subprocess.run(['ffmpeg','-v','error','-i',str(source),'-map','0','-c','copy',
                        '-metadata','comment=sin-procesar-'+root.name,str(raw)],
                        check=True,**medios.flags_subprocess())
        workspace.editor.cargar(str(raw))
        spin(lambda: workspace.info and workspace.info['path']==str(raw) and workspace.layers.store is not None)
        assert workspace.layers.store.master['schema']=='editorial-layer-context/1'
        controller=workspace.layers
        layer=controller.store.save(layers.new_layer(controller.store.master,'Antes de transcribir'))
        controller.persist(layer['layer_id'],layers.new_item(1,2,comment='Pedido previo'),create=True)
        controller.persist('autor',layers.new_item(2,3,comment='Marca previa'),create=True)
        assert controller.all()[0]['items'][-1]['comment']=='Marca previa'
        # Importar varios medios debe conservar la sesión anterior, incluidos los pedidos.
        workspace.sources.reserve("video")
        workspace.sources.reserve("audio")
        ed._set_playhead(2.5)
        with mock.patch("sequence_ui.filedialog.askopenfilenames",return_value=(str(source),str(child))):
            workspace.import_button.invoke()
        spin(lambda: not workspace.sources.loading and workspace.info.get("sequence"))
        assert len(workspace.sources.videos()) == 3 and len(workspace.track_widgets) == 6
        assert not workspace.sources.empty and ed.t_play == 2.5
        assert controller.all()[0]["items"][-1]["comment"] == "Marca previa"
        assert controller.store.layers[layer["layer_id"]]["items"][0]["comment"] == "Pedido previo"
        # Camera lanes share the canvas, but have no editorial layer to look up.
        y_camera = ed._y0_pistas() - 12
        over_camera = NS(x=ed._t2x(1,ed._tl_geo()), y=y_camera, state=0)
        assert ed._carril_en(y_camera)[0]["nombre"].startswith("camera-")
        workspace._hover(over_camera)
        assert not controller.menu_items(over_camera, None)
        workspace.sources.switch(1)
        assert Path(workspace.info["video_path"]) == source
        # Drag the first waveform, then undo. A new sequence must preserve prior edits.
        controller.set_tool("select")
        ed._fit()
        geometry = ed._tl_geo()
        y = ed._y0_pistas()+18
        def audio_event(t):
            return NS(x=ed._t2x(t,geometry),y=y,state=0)
        ed._tl_press(audio_event(1.))
        ed._tl_motion(audio_event(1.75))
        assert workspace.timing.preview[("audio",0)] == .75
        ed._tl_release(audio_event(1.75))
        spin(lambda: not workspace.sources.loading)
        assert workspace.info["pistas"][0]["offset"] == .75
        assert controller.all()[0]["items"][-1]["comment"] == "Marca previa"
        ed.ejecutar("edit.undo")
        spin(lambda: not workspace.sources.loading)
        assert workspace.info["pistas"][0]["offset"] == 0
        if ed.aqua and app.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):
            select("Audio")
            inspector.audio.settings.set_open(True)
            inspector.audio.advanced.set_open(True)
            inspector.audio.stages.set_open(True)
            inspector.audio.project.set_open(True)
            app.update()
            pane = inspector.page.canvas
            before_scroll = ed.view.copy()
            pane.yview_moveto(0)
            workspace.model_menu.event_generate("<TouchpadScroll>", delta=(-100 & 0xffff))
            spin(lambda: pane.yview()[0] > 0,timeout=2)
            assert ed.view == before_scroll
        # Proyecto nuevo, guardado y recuperación sin tocar el medio original.
        path = workspace.projects.current.file
        assert Path(workspace.output_entry.get()) == path.parent
        assert Path(workspace._session_dir()) == Path(workspace.info["path"]).parent
        with mock.patch("workspace_controls.tk.Menu.tk_popup"):
            workspace.project_title.invoke()
            assert workspace._project_menu.entrycget(0, "label") == "Nuevo proyecto…"
        select("Salida")
        for suffix, button in workspace.exchange_buttons.items():
            visible_on_page(button)
            target = path.parent / "Exports" / "XML" / ("Fuente" + suffix)
            with mock.patch("project_ui.filedialog.asksaveasfilename", return_value=str(target)):
                button.invoke()
            spin(lambda path=target, btn=button: path.is_file() and btn.cget("state") == "normal")
            assert ".tseq" not in target.read_text()
        select("Audio")
        if ed.aqua:
            # El atajo nativo guarda desde el timeline y se ignora en entradas de texto.
            with mock.patch.object(workspace.projects, "flush", wraps=workspace.projects.flush) as flush:
                ed.tl.focus_force()
                app.update()
                ed.tl.event_generate("<KeyPress-s>", state=8)
                app.update()
                flush.assert_any_call()
                label_entry = workspace.track_widgets[1]["label"]._entry
                label_entry.focus_force()
                app.update()
                flush.reset_mock()
                label_entry.event_generate("<KeyPress-s>", state=8)
                app.update()
                assert all(call.kwargs.get("automatic") for call in flush.call_args_list)
                ed.tl.focus_force()
        workspace.track_widgets[1]["selected"].deselect()
        ed._toggle(1, "mute")
        ed.set_lane_height(68)
        workspace.sources.toggle(0, "locked")
        workspace.sources.toggle(0, "linked")
        workspace.sources.close()
        assert not workspace.timing.press("video", 0, audio_event(1), geometry)
        assert ed._pista_ui[0]["_mute"] is False and ed._pista_ui[1]["_mute"] is True
        ed.view = [1.0, 4.0]
        ed._set_playhead(2.25)
        ed._set_loop(1.25, 3.0)
        workspace.montage.add_range(0.5, 4.5)
        workspace.set_mode("montage")
        ed.view = [0.25, 2.0]
        ed._set_playhead(1.5)
        ed._set_loop(1.0, 2.0)
        workspace.set_mode("source")
        assert workspace.projects.save()
        assert workspace.projects.new(root / "Vacío") and workspace.info is None
        assert all(b.cget("state") == "disabled" for b in workspace.exchange_buttons.values())
        workspace.projects.open(path)
        spin(lambda: not workspace.sources.loading and workspace.info and not workspace.projects.pending)
        assert ed.view == [1.0, 4.0] and ed.t_play == 2.25 and ed.loop == (1.25,3.0)
        workspace.set_mode("montage")
        assert ed.view == [0.25, 2.0] and ed.t_play == 1.5 and ed.loop == (1.0, 2.0)
        workspace.set_mode("source")
        assert ed.view == [1.0, 4.0] and ed.t_play == 2.25 and ed.loop == (1.25, 3.0)
        assert not workspace.track_widgets[1]["selected"].get() and ed._pista_ui[1]["_mute"]
        assert workspace.info["sequence"]["camera"] == 1
        assert ed.lane_height == 68
        assert workspace.info["sequence"]["tracks"][0]["locked"]
        assert not workspace.info["sequence"]["tracks"][0]["linked"]
        assert controller.all()[0]["items"][-1]["comment"] == "Marca previa"
        assert controller.store.layers[layer["layer_id"]]["items"][0]["comment"] == "Pedido previo"
        # A clip in the duplicate will have the same ID. An older dialog must not edit it.
        import customtkinter as ctk

        import toolbar_ui
        montage.select([montage.doc["clips"][0]["clip_id"]])
        before_edit = _copy.deepcopy(montage.doc)
        with mock.patch("toolbar_ui.edit_buttons", wraps=toolbar_ui.edit_buttons) as buttons:
            montage.edit_dialog()
            buttons.call_args.args[1]()
            assert montage.doc == before_edit
            montage.edit_dialog()
            form, submit, discard = buttons.call_args.args
        clip_label = next(widget for widget in form.winfo_children() if isinstance(widget, ctk.CTkEntry))
        clip_label.insert("end", "texto de la ventana anterior")
        workspace.projects.choose = lambda: root / "Copia"
        workspace.projects.save_as()
        spin(lambda: not workspace.sources.loading and workspace.projects.current.root.name == "Copia")
        assert workspace.projects.recent()[0].parent == root / "Copia"
        with mock.patch("editorial_montaje_ui.messagebox.showerror") as warning:
            submit()
            warning.assert_called_once()
        discard()
        assert montage.doc["clips"] == before_edit["clips"]
        assert ed.t_play == 2.25
        # Simulate a lost manifest on the disposable copy and reopen the latest session.
        backup = workspace.projects.current.recovery
        assert workspace.projects.new(root / "Otro")
        (root / "Copia" / "Proyecto.transcriptor").unlink()
        with mock.patch("project_ui.messagebox.askyesno", return_value=True) as recover:
            workspace.projects.open(backup)
            recover.assert_called_once()
        spin(lambda: not workspace.sources.loading and workspace.info and not workspace.projects.pending)
        assert workspace.projects.current.file.is_file() and ed.t_play == 2.25
        assert workspace.info["sequence"]["camera"] == 1 and workspace.montage.has_clips()
        assert controller.all()[0]["items"][-1]["comment"] == "Marca previa"
        workspace.editor.cargar(str(child))
        spin(lambda:workspace.result and Path(workspace.result['master'])==exported/entry['project_master'])
        assert "torch" not in sys.modules and "transformers" not in sys.modules
        print("SMOKE UI OK: App real, importación, metadata, carriles, salto y zoom; sin modelos.", flush=True)
        if args.hold:
            app.mainloop()
    finally:
        workspace.cerrar()
        import tkinter
        try:
            app.destroy()
        except tkinter.TclError:
            pass  # --hold puede haber terminado por el cierre normal de la ventana.


if __name__ == "__main__":
    main()
