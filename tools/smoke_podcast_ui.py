"""Reapertura de V1 en dos procesos de Tk con proyecto multipista temporal y Codex simulado."""

from __future__ import annotations

import multiprocessing
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))


def prepare(w, root, ready):
    import numpy as np
    import soundfile as sf
    from test_podcast_conflicts import episode
    from test_projects import fixture

    import editorial_io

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
    assert not w.trims_path.exists()
    archive.create({
        "status": "invalid", "basis": w.codex.basis(), "chat": "ensayo.json", "chat_stamp": None,
        "turn": {"model": "simulado", "effort": "medio", "feedback": "Montaje original",
                 "options": {"editorial_pass": "General", "target_seconds": 600}},
        "note": "Error antiguo sin localizar.", "result": result,
    })
    assert w.projects.save()


def recover(w, root, ready, ask):
    from test_podcast_conflicts import change, reply

    import editorial_io
    import project_store

    studio, ed = w.codex, w.editor
    review = studio.review
    original, = (root / "Ensayo/AI/drafts").glob("*/podcast/*.json")
    data = original.read_bytes()
    w.projects.open(root / "Ensayo" / project_store.NAME)
    ready(studio.ready)
    assert review.current == studio.archive().load(original.stem)
    assert review.pending and review.report.affected == {6, 7}
    w.inspector.select("IA")
    next(b for b in w.direct_buttons if b.cget("text") == "Podcast").invoke()
    ready(lambda: studio.catalog)
    studio.win.geometry("570x620")
    studio.versions.invoke()
    ready(lambda: review.frame.winfo_ismapped())
    parent = review.current
    assert review.accept_btn is None and "V1" in review.versions.get()
    assert review.repair_btn.winfo_ismapped() and not w.trims["cuts"]
    for control in (review.versions, review.feedback, review.repair_btn):
        assert control.winfo_rootx() + control.winfo_width() <= studio.win.winfo_rootx() + studio.win.winfo_width()
        assert control.winfo_rooty() + control.winfo_height() <= studio.win.winfo_rooty() + studio.win.winfo_height()
    body = review.body.get("1.0", "end")
    for text in ("#6 ", "#7 ", "08:23.954", "08:42.901", "Cierre 1015", "simultáneas", "la primera entrevista"):
        assert text in body, text
    ask.assert_not_called()
    review.jump()
    ready(lambda: ed.tl.find_withtag("codex-draft-issue"))
    assert ed.t_play == 503.954
    panel_timer = review.body.after(60000, lambda: None)
    editor_timer = ed.tl.after(60000, lambda: None)
    studio.close()
    timers = ed.tl.tk.call("after", "info")
    assert panel_timer not in timers and editor_timer in timers
    ed.tl.after_cancel(editor_timer)
    marker, = ed.tl.find_withtag("codex-draft-issue")
    x, y, right, bottom = ed.tl.coords(marker)
    click = SimpleNamespace(x=(x + right) / 2, y=(y + bottom) / 2, state=0)
    ed._tl_press(click)
    ed._tl_release(click)
    ready(lambda: studio.win and review.frame and review.frame.winfo_ismapped())
    assert review.current == parent and ask.call_count == 0
    review.feedback.insert(0, "Arregla lo que sale mal")
    ask.side_effect = [
        reply(change(1)), reply({**change(6, "merge"), "reason": "Se conserva la unión de los dos intervalos."}),
        {"approved": False, "note": "Comprobar", "issues": [{"join": 6, "note": "Revisar esta unión."}]},
    ]
    review.repair_btn.invoke()
    ready(lambda: not studio.busy)
    assert review.current == parent and ask.call_count == 1
    assert "conflicto elegido" in review.hint.cget("text")
    assert review.feedback.get() == "Arregla lo que sale mal"
    review.repair_btn.invoke()
    ready(lambda: not studio.busy)
    assert ask.call_count == 2 and review.current["status"] == "pending"
    assert "Arregla lo que sale mal" in ask.call_args.args[1] and "Cierre 960" not in ask.call_args.args[1]
    assert review.accept_btn is None and not w.trims["cuts"]
    assert "Cambios respecto a V1" in review.body.get("1.0", "end")
    child = review.current
    review.show(version=parent["id"])
    assert review.current == parent
    review.show(version=child["id"])
    review.recheck_btn.invoke()
    ready(lambda: not studio.busy)
    assert ask.call_count == 3 and review.current["status"] == "warning"
    assert "issues" in ask.call_args.args[2]["required"]
    assert "palabra1080" in ask.call_args.args[1] and "palabra881" not in ask.call_args.args[1]
    assert not w.trims["cuts"]
    with patch("codex_review_ui.messagebox.askyesno", side_effect=[False, True]) as confirm:
        review.accept_btn.invoke()
        assert not w.trims["cuts"]
        review.accept_btn.invoke()
        assert confirm.call_count == 2 and len(w.trims["cuts"]) == 62
    output = root / "prueba.cuts.json"
    with patch("codex_ui.filedialog.asksaveasfilename", return_value=str(output)):
        studio.export_btn.invoke()
    plan = editorial_io.read_json(output)
    assert plan["schema"] == "podcast-cuts/1" and len(plan["cuts"]) == 62
    assert (plan["cuts"][5]["start"], plan["cuts"][5]["end"]) == (503.954, 522.901)
    w.layers.undo()
    assert not w.trims["cuts"]
    review.show(version=parent["id"])
    assert not review.pending and review.accept_btn is review.repair_btn is None
    assert "ha cambiado" in review.hint.cget("text")
    assert original.read_bytes() == data
    mixed_conflicts(studio, parent, ready, ask)
    studio.close()


def mixed_conflicts(studio, parent, ready, ask):
    from copy import deepcopy

    from test_podcast_conflicts import change, reply

    review = studio.review
    result = deepcopy(parent["result"])
    result["items"][0]["first"] = -1
    mixed = studio.archive().create({
        "basis": studio.basis(), "turn": parent["turn"], "chat": "ensayo.json", "chat_stamp": None,
        "status": "invalid", "result": result,
    })
    review.show(version=mixed["id"])
    ready(lambda: review.frame.winfo_ismapped())
    assert review.selected == 0 and len(review.issues) == 2
    assert "Sin ubicación exacta" in review.body.get("1.0", "end")
    assert review.manual and not review.manual.get()
    assert studio.w.editor.tl.find_withtag("codex-draft-notice")
    assert studio.w.editor.tl.find_withtag("codex-draft-issue")
    first = review.body.tag_ranges("issue-1")[0]
    review.body.see(first)
    ready(lambda: review.body.bbox(first))
    x, y, width, height = review.body.bbox(first)
    box = review.body._textbox
    box.event_generate("<Motion>", x=x + width // 2, y=y + height // 2)
    box.event_generate("<Button-1>", x=x + width // 2, y=y + height // 2)
    ready(lambda: review.selected == 1)
    assert review.issues[1]["numbers"] == [6, 7]
    review.manual.select()
    ask.side_effect = [reply(change(1), change(6, "merge"))]
    review.repair_btn.invoke()
    ready(lambda: not studio.busy)
    assert review.current["status"] == "pending" and len(review.current["changes"]) == 2
    assert not studio.w.trims["cuts"]
    # Un documento no reproducible no debe bloquear el selector de versiones.
    with patch("codex_podcast.inspect_draft", side_effect=ValueError("Documento incompatible")):
        review.show()
        assert not review.pending and review.versions and review.accept_btn is None
        assert not review.lane.lanes() and "Documento incompatible" in review.body.get("1.0", "end")
    review.show(version=mixed["id"])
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
    print("PODCAST OK · V1 tras reinicio, corrección, continuidad, aplicación, Premiere JSON y deshacer")
