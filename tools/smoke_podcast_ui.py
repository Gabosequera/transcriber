"""Reapertura de V1 en dos procesos de Tk con proyecto multipista temporal. Codex y Claude simulados."""

from __future__ import annotations

import copy
import json
import multiprocessing
import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))


def same(draft, other):
    """El mismo borrador, aunque la app anotara en uno de ellos que es el que se mira."""
    noted = {"ahead": None, "_revision": 0, "_digest": ""}
    return {**draft, **noted} == {**other, **noted}


def prepare(w, root, ready):
    import numpy as np
    import soundfile as sf
    from test_podcast_conflicts import episode
    from test_projects import fixture

    import editorial_io
    import editorial_trims

    paths = [root / "A.wav", root / "B.wav"]
    for i, path in enumerate(paths):
        with sf.SoundFile(path, "w", samplerate=8000, channels=1) as stream:
            tone = np.sin(np.arange(8000) * (0.1 + i)) * 0.05
            for _ in range(730):
                stream.write(tone)
    assert w.projects.new(root / "Ensayo")
    w.sources.add(paths)
    ready(lambda: w.info and w.projects.save())
    store, _, result = episode()
    master = fixture(duration=730)
    master["media"].update(path=str(w.info["path"]), fingerprint=w.fingerprint, t0=0)
    master["project"]["name"] = "Secuencia"
    dialogue = dict(enumerate(["Cuando", "empezamos", "a", "grabar", "el", "programa"], 869))
    dialogue.update(enumerate(["la", "primera", "entrevista", "duró", "tres", "horas."], 910))
    for tid, track in master["tracks"].items():
        words = store.master["tracks"][tid]["words"]
        for word in words:
            word["text"] = dialogue.get(int(word["word_id"]), word["text"])
        track.update(words=words, laughter=[], focus=True)
        track["utterances"][0].update(word_ids=[word["word_id"] for word in words],
                                      t_ini=words[0]["t_ini"], t_fin=words[-1]["t_fin"])
    path = Path(w.info["path"]).parent / "editorial" / "Secuencia.editorial.master.json"
    editorial_io.atomic_write_json(path, master)
    w._load_project(path)
    ready(w.codex.ready)
    archive = w.codex.archive()
    assert archive.directory.parent.parent == root / "Ensayo/AI/drafts"
    # El editor ya había rechazado un corte que ahora pisan los recortes 6 y 7.
    trims = copy.deepcopy(w.trims)
    editorial_trims.add_cut(trims, 504.2, 505, enabled=False, reason="Conservar la prueba")
    w.codex._commit_cuts(trims, "Decisión previa")
    archive.create({
        "status": "invalid", "basis": w.codex.basis(), "chat": "ensayo.json", "chat_stamp": None,
        "turn": {"model": "simulado", "effort": "medio", "feedback": "Montaje original",
                 "options": {"editorial_pass": "General", "target_seconds": 600}},
        "note": "Error antiguo sin localizar.", "result": result,
    })
    assert w.projects.save()
    windows_close(w, ready)
    shorts_follow(w, ready)


def windows_close(w, ready):
    """Micrófonos y Pistas van delante de la principal y se cierran con el teclado."""
    top = w.f.winfo_toplevel()
    for part, attribute, show in ((w.mics, "win", w.mics.open), (w.sources, "dialog", w.sources.manage)):
        for keys in ("<Escape>", "<Command-w>" if w.editor.aqua else "<Control-w>"):
            show()
            win = getattr(part, attribute)
            ready(win.winfo_ismapped)
            assert win.wm_transient() == str(top)
            win.focus_force()
            win.update()
            win.event_generate(keys)
            assert getattr(part, attribute) is None and not win.winfo_exists(), keys


def shorts_follow(w, ready):
    """Con la ventana baja no caben todos los shorts. Al decidir con el teclado, el siguiente se ve entero."""
    from test_editorial_shorts import document, short

    import editorial_shorts

    length = w.info["duracion"]
    found = dict(document(*(short((40 * i + 1, 40 * i + 26, "Gancho")) for i in range(15)), duration=length),
                 media=copy.deepcopy(w.voices.master["media"]["fingerprint"]),
                 program=editorial_shorts.freeze(list(w._skip_intervals), length))
    w.shorts.open()
    win = w.shorts.window
    w.shorts._commit("buscar", found)
    win.geometry("820x520")
    canvas, ids = win.scroll._parent_canvas, [s["short_id"] for s in found["shorts"]]
    ready(lambda: len(win.rows) == 15 and canvas.winfo_height() < win.scroll.winfo_height())

    def seen():
        row = next(row for row in win.rows if row.short_id == win.selected)
        top = canvas.winfo_rooty()
        return top <= row.winfo_rooty() and row.winfo_rooty() + row.winfo_height() <= top + canvas.winfo_height()

    def press(keys):
        win.focus_force()
        win.update()
        win.event_generate(keys)
        win.update()

    win._pick(ids[0])
    for following in (*ids[1:], ids[-1]):
        press("e")
        assert win.selected == following and seen(), following
    for following in ids[-2::-1]:
        press("<Up>")
        assert win.selected == following and seen(), following
    win._pick(ids[-1])
    win.update()
    assert not seen()  # Al elegir con el ratón la lista no se mueve: se iría la fila a mitad de un doble clic.
    for _ in range(16):
        w.layers.undo()
    assert w.shorts.document is None
    w.shorts.close()


def fits(win, *controls):
    for control in controls:
        assert control.winfo_ismapped(), control
        assert control.winfo_rootx() + control.winfo_width() <= win.winfo_rootx() + win.winfo_width(), control
        assert control.winfo_rooty() + control.winfo_height() <= win.winfo_rooty() + win.winfo_height(), control


def change_agent(studio, name):
    studio.agents._buttons_dict[name].invoke()


def claude_answers(studio, ready, ask):
    """Claude retoma el borrador de Codex. Sin cuenta, el acceso se ofrece en la misma ventana."""
    from test_codex_revision import reply

    from agent_process import LoginRequired

    review, approved, account = studio.review, threading.Event(), []

    def models():
        if not account:
            raise LoginRequired("Inicia sesión en Claude para usar tu cuenta desde Transcriptor.")
        return {"claude-opus-5-6": ["medium", "low", "high"], "claude-haiku-5-5": ["medium", "low"]}

    def login(cancel):
        while not approved.wait(0.02):
            if cancel.is_set():
                raise LoginRequired("Inicio de sesión cancelado.")
        account.append(True)

    draft, calls = review.current, ask.call_count
    review.feedback.insert("1.0", "¿Falta contexto?")
    with (
        patch("claude_local.models", side_effect=models), patch("claude_local.login", side_effect=login),
        patch("claude_local.ask", return_value=reply(text="Se entiende sin la prueba.")) as claude,
    ):
        change_agent(studio, "Claude")
        ready(lambda: studio.access_btn.winfo_ismapped())
        assert studio.access_btn.cget("text") == "Iniciar sesión en Claude" and not studio.models.winfo_ismapped()
        assert studio.connection.cget("text") == "Sin sesión"
        assert review.repair_btn.cget("text").startswith("Enviar a Claude")
        fits(studio.win, studio.agents, studio.connection, studio.access_btn, review.repair_btn)
        review.repair_btn.invoke()
        assert "Conecta Claude" in review.hint.cget("text") and not studio.busy
        studio.access_btn.invoke()
        ready(lambda: "navegador" in studio.access_text.cget("text"))
        studio.access_btn.invoke()
        ready(lambda: "claude" in studio.signed_out and studio.access_btn.cget("text") != "Cancelar")
        studio.access_btn.invoke()
        approved.set()
        ready(lambda: studio.catalog)
        assert studio.connection.cget("text") == "●  Claude conectado" and studio.models.winfo_ismapped()
        assert (studio.model.get(), studio.effort.get()) == ("claude-opus-5-6", "medium")
        studio.effort.set("high")
        # Cambiar de agente conserva lo escrito y el borrador abierto.
        assert review.current == draft and review.feedback.get("1.0", "end-1c") == "¿Falta contexto?"
        review.repair_btn.invoke()
        ready(lambda: not studio.busy)
        assert claude.call_args.args[3:5] == ("claude-opus-5-6", "high") and ask.call_count == calls
        assert '"agente":"Codex"' in claude.call_args.args[1]
        turn = review.current["turn"]
        assert (turn["agent"], review.current["parent"]) == ("claude", draft["id"])
        body = review.body.get("1.0", "end")
        for text in ("Claude\nSe entiende sin la prueba.", "Codex · Repite la despedida", "Propuesta original de Codex"):
            assert text in body, text
        # Si la sesión caduca durante un pedido, se conserva el texto y se vuelve a ofrecer el acceso.
        current = review.current
        claude.side_effect = LoginRequired("La sesión de Claude ya no es válida.")
        review.feedback.insert("1.0", "¿Y el final?")
        review.repair_btn.invoke()
        ready(lambda: not studio.busy and studio.access_btn.winfo_ismapped())
        assert review.current == current and review.feedback.get("1.0", "end-1c") == "¿Y el final?"
        assert "ya no es válida" in review.hint.cget("text")
        studio.access_btn.invoke()
        ready(lambda: studio.catalog)
        review.feedback.delete("1.0", "end")
        # Cada agente recuerda su modelo, también al cerrar la ventana.
        studio.close()
        studio.review_issue()
        ready(lambda: studio.catalog and review.frame)
        assert (studio.agents.get(), studio.model.get(), studio.effort.get()) == ("Claude", "claude-opus-5-6", "high")
        change_agent(studio, "Codex")
        assert (studio.model.get(), studio.effort.get()) == ("simulado", "medio")
        assert review.repair_btn.cget("text").startswith("Enviar a Codex")


def recover(w, root, ready, ask):
    from test_codex_revision import change, reply

    import codex_podcast
    import codex_review_ui as ui
    import editorial_io
    import editorial_layers
    import editorial_trims
    import project_store
    import voice_review

    studio, ed = w.codex, w.editor
    review = studio.review
    original, = (root / "Ensayo/AI/drafts").glob("*/podcast/*.json")
    saved = json.loads(original.read_bytes())["draft"]
    w.projects.open(root / "Ensayo" / project_store.NAME)
    ready(studio.ready)

    def active():
        return [c for c in w.trims["cuts"] if c["enabled"]]

    def send(text, *responses, target=None):
        ask.side_effect = responses
        calls = ask.call_count
        review.feedback.delete("1.0", "end")
        review.feedback.insert("1.0", text)
        if target:
            review.target.set(target)
        review.repair_btn.invoke()
        ready(lambda: not studio.busy)
        assert not active()
        return ask.call_count - calls

    # 0. Lo que la persona corta va encima del borrador, que sigue ahí también al reabrir. Solo lo esconde que cambie
    # lo que se dice.
    plain, proposed, words = copy.deepcopy(w.trims), len(review.report.intervals), list(w.voices.review.words)
    cuts = copy.deepcopy(plain)
    editorial_trims.add_cut(cuts, 20, 22)

    def stays():
        assert review.pending and review.lane.lanes(), ed.lbl_status.cget("text")
        assert any(a <= 20 and 22 <= b for a, b in editorial_trims.enabled_intervals(review.report.document))
        assert [(c["t_ini"], c["t_fin"]) for c in active()] == [(20, 22)]

    assert review.lane.lanes()
    studio._commit_cuts(cuts, "Corte de prueba")
    stays()
    assert w.projects.save()
    w.projects.open(root / "Ensayo" / project_store.NAME)
    ready(lambda: studio.ready() and review.lane.lanes())
    stays()
    w.voices.change(words[:3], voice_review.REJECT)
    ready(lambda: "ha cambiado lo que se dice" in ed.lbl_status.cget("text"))
    assert not review.pending and not review.lane.lanes()
    w.layers.undo()
    stays()
    studio._commit_cuts(plain, "Quitar la prueba")
    assert review.pending and len(review.report.intervals) == proposed
    assert w.projects.save()
    w.projects.open(root / "Ensayo" / project_store.NAME)
    ready(lambda: studio.ready() and review.lane.lanes())

    # 1. La V1 se recupera, explica sus problemas y conserva los 61 recortes válidos.
    assert review.current == studio.archive().load(original.stem)
    assert review.pending and review.report.affected == {6, 7}
    w.inspector.select("IA")
    next(b for b in w.direct_buttons if b.cget("text") == "Podcast").invoke()
    ready(lambda: studio.catalog)
    studio.win.geometry("570x620")
    studio.versions.invoke()
    ready(lambda: review.frame.winfo_ismapped())
    parent = review.current
    assert "V1" in review.versions.get() and "Sin revisar" in review.versions.get()
    fits(studio.win, review.versions, review.feedback, review.target, review.repair_btn,
         review.recheck_btn, review.accept_btn)
    body = review.body.get("1.0", "end")
    for text in ("#6 ", "#7 ", "08:23.954", "recorte que desactivaste «Conservar la prueba», 08:24.200–08:25", "Los demás sí", "Cierre 1015"):
        assert text in body, text
    assert len(review.report.intervals) == 61
    ask.assert_not_called()

    # 2. Los marcadores de Fuente abren el problema y cerrar la ventana no deja temporizadores.
    review.jump()
    ready(lambda: ed.tl.find_withtag("codex-draft-issue"))
    assert ed.t_play == 503.954
    panel_timer = review.body.after(60000, lambda: None)
    editor_timer = ed.tl.after(60000, lambda: None)
    studio.close()
    timers = ed.tl.tk.call("after", "info")
    assert panel_timer not in timers and editor_timer in timers
    ed.tl.after_cancel(editor_timer)
    marker = ed.tl.find_withtag("codex-draft-issue")[0]
    x, y, right, bottom = ed.tl.coords(marker)
    click = SimpleNamespace(x=(x + right) / 2, y=(y + bottom) / 2, state=0)
    ed._tl_press(click)
    ed._tl_release(click)
    ready(lambda: studio.win and review.frame and review.frame.winfo_ismapped())
    assert same(review.current, parent) and ask.call_count == 0

    # 3. Un fallo del servicio se muestra como tal y conserva lo escrito.
    assert send("Arregla lo que sale mal", TimeoutError("Codex no respondió")) == 1
    assert same(review.current, parent) and "no respondió" in review.hint.cget("text")
    assert review.feedback.get("1.0", "end-1c") == "Arregla lo que sale mal"

    # 4. El primer intento sale del alcance. La app explica el motivo y Codex lo corrige.
    assert send("Arregla lo que sale mal", reply(change([1])),
                reply(change([6], (875, 880)), change([7]), text="Conservo la prueba que pediste.")) == 2
    assert "Arregla lo que sale mal" in ask.call_args_list[-2].args[1]
    assert "fuera del alcance" in ask.call_args.args[1]
    child = review.current
    assert child["status"] == "pending" and not review.issues and len(child["result"]["items"]) == 62
    body = review.body.get("1.0", "end")
    for text in ("Tú\nArregla lo que sale mal", "Codex\nConservo la prueba", "Cambios respecto a V1", "Se recupera #7"):
        assert text in body, text
    review.show(version=parent["id"])
    assert same(review.current, parent)
    review.show(version=child["id"])

    # 5. Una pregunta se contesta sin tocar el montaje.
    assert review.target.get() == ui.WHOLE
    assert send("¿Por qué quitas el cierre?", reply(text="Repite la despedida anterior.")) == 1
    assert review.current["result"] == child["result"] and "changes" not in review.current
    body = review.body.get("1.0", "end")
    assert "Repite la despedida anterior." in body and "Conversación anterior" in body

    claude_answers(studio, ready, ask)

    # 6. Continuidad, corrección de un aviso y nueva revisión solo de ese empalme.
    ask.side_effect = [{"approved": False, "note": "Comprobar", "issues": [
        {"join": 3, "note": "Falta la pregunta."}, {"join": 9, "note": "Falta la despedida."}]}]
    review.recheck_btn.invoke()
    ready(lambda: not studio.busy)
    assert review.current["status"] == "warning" and len(review.issues) == 2
    assert "issues" in ask.call_args.args[2]["required"] and not active()
    fits(studio.win, review.feedback, review.target, review.repair_btn, review.accept_btn)
    assert send("Recupera la pregunta", reply(change([3])),
                {"approved": True, "note": "Resuelto", "issues": []}, target=ui.ONE) == 2
    assert [p["note"] for p in review.issues] == ["Falta la despedida."]
    assert len(review.current["intervals"]) == 61

    # 7. Aplicar con confirmación, exportar y deshacer.
    with patch("codex_review_ui.messagebox.askyesno", side_effect=[False, True]) as confirm:
        review.accept_btn.invoke()
        assert not active()
        review.accept_btn.invoke()
        assert confirm.call_count == 2 and len(active()) == 61
    lasts = editorial_layers.clock(int(codex_podcast.duration(w.trims)))[:-2]
    assert w.pipeline_title.cget("text") == f"Cortes aplicados · {lasts}"
    assert f"el episodio dura {lasts}. Míralo en Con cortes. ⌘Z lo deshace." in studio.message.cget("text")
    output = root / "prueba.cuts.json"
    with patch("codex_ui.filedialog.asksaveasfilename", return_value=str(output)):
        studio.export_btn.invoke()
    plan = editorial_io.read_json(output)
    assert plan["schema"] == "podcast-cuts/1" and len(plan["cuts"]) == 61
    assert (plan["cuts"][4]["start"], plan["cuts"][4]["end"]) == (503.954, 504.129)
    w.layers.undo()
    assert not active()
    # Deshacer devuelve las demás versiones. Otro corte no las cierra y quitar palabras las deja en solo lectura.
    review.show(version=parent["id"])
    assert review.pending and review.lane.lanes() and review.repair_btn
    studio._commit_cuts(cuts, "Corte de prueba")
    review.show(version=parent["id"])
    assert review.pending and review.lane.lanes() and review.repair_btn and review.accept_btn
    w.layers.undo()
    w.voices.change(words[:3], voice_review.REJECT)
    review.show(version=parent["id"])
    assert not review.pending and review.accept_btn is review.repair_btn is None
    assert "han cambiado" in review.hint.cget("text")
    w.layers.undo()
    assert same(json.loads(original.read_bytes())["draft"], saved)
    blocked_by_duration(studio, parent, ready, ask, send)
    studio.close()


def blocked_by_duration(studio, parent, ready, ask, send):
    """Si falta duración, Codex puede decidir qué recuperar entre todos los recortes."""
    from test_codex_revision import change, reply

    review = studio.review
    turn = copy.deepcopy(parent["turn"])
    turn["options"]["target_seconds"] = 710
    result = copy.deepcopy(parent["result"])
    result["items"][5:7] = []
    short = studio.archive().create({
        "basis": studio.basis(), "turn": turn, "chat": "ensayo.json", "chat_stamp": None,
        "status": "invalid", "result": result,
    })
    review.show(version=short["id"])
    ready(lambda: review.frame.winfo_ismapped())
    if review.report.document:
        raise AssertionError("El ensayo debía quedar por debajo del mínimo.")
    assert review.accept_btn is None and review.recheck_btn is None and "Con conflictos" in review.versions.get()
    fits(studio.win, review.feedback, review.target, review.repair_btn)
    assert send("", reply(*[change([n]) for n in range(6, 50)], text="Recupero los cierres.")) == 1
    assert review.current["status"] == "pending" and review.report.document and not review.issues
    # Un documento no reproducible no debe bloquear el selector de versiones.
    with patch("codex_podcast.inspect_draft", side_effect=ValueError("Documento incompatible")):
        review.show()
        assert not review.pending and review.versions and review.accept_btn is None
        assert not review.lane.lanes() and "Documento incompatible" in review.body.get("1.0", "end")
    review.show(version=short["id"])
    assert review.pending and review.repair_btn


def session(root, new):
    os.environ.update(TRANSCRIPTOR_ROOT=str(root / "app"), CODEX_HOME=str(root / "codex"), HF_HUB_OFFLINE="1")
    os.environ.pop("TRANSCRIPTOR_SHARED_DIR", None)
    from app import App

    app = App()
    w = app.automatico
    failures = []
    app.report_callback_exception = lambda *error: failures.append("".join(traceback.format_exception(*error)))

    def ready(predicate):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            app.update()
            assert not failures, failures
            if (not w.processing and not w.sources.loading and not w.projects.pending
                    and not (w.worker and w.worker.is_alive()) and predicate()):
                return
            app.after(20, app.quit)
            app.tk.mainloop()
        raise AssertionError(w.log.get("end-12l", "end"))

    try:
        with (
            patch("codex_local.models", return_value={"simulado": ["medio"]}),
            patch("codex_local.ask", side_effect=AssertionError("Consulta inesperada")) as ask,
            patch("claude_local.binary", side_effect=AssertionError("Claude inesperado")),
        ):
            if new:
                prepare(w, root, ready)
                ask.assert_not_called()
            else:
                recover(w, root, ready, ask)
            assert not failures, failures
    finally:
        w.cerrar()
        app.destroy()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="transcriptor-podcast-") as directory:
        for create in (True, False):
            task = multiprocessing.get_context("spawn").Process(
                target=session, args=(Path(directory).resolve(), create)
            )
            task.start()
            task.join()
            assert task.exitcode == 0
    print("PODCAST OK · V1 tras reinicio, corrección, cambio a Claude, continuidad, aplicación, Premiere JSON y deshacer")
