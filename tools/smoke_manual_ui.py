"""La ventana de Manual con la app de verdad y un video inventado. Sin modelos ni datos de nadie."""

import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def smoke(root):
    import customtkinter as ctk

    import dialogs
    import guion
    from app import App

    videos = [root / "uno.mkv", root / "dos.mkv"]
    for i, video in enumerate(videos):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=4",
                        *(x for n in (300, 500) for x in ("-f", "lavfi", "-i", f"sine={n + i}:d=4")),
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
                        "-pix_fmt", "yuv420p", "-c:a", "flac", str(video)], check=True)
    app = App()
    failures = []
    app.report_callback_exception = lambda *args: failures.append("".join(traceback.format_exception(*args)))
    wizard, marcar = app.wizard, app.marcar

    def update(until=lambda: True, seconds=.3):
        """Espera a que se cumpla, y luego un poco para que la ventana se asiente."""
        for condition, limit in ((until, 15), (None, seconds)):
            deadline = time.monotonic() + limit
            while not (condition and condition()):
                app.update()
                assert not failures, failures
                if time.monotonic() > deadline:
                    assert condition is None, "Tiempo agotado"
                    break
                time.sleep(.02)

    def show(tab):
        app.mode_switch._buttons_dict["Manual"].invoke()
        app.tabs.set(tab)
        app._al_cambiar_tab()
        update()

    def load(editor, pick, video):
        with patch.object(dialogs, "open_file", side_effect=[str(video), ""]):
            pick()
            update(lambda: editor.info and editor.info["path"] == str(video) and len(editor._envs) == 2, 1)

    def frames(widget):
        for child in widget.winfo_children():
            if isinstance(child, ctk.CTkFrame) and child.winfo_viewable():
                yield child
            yield from frames(child)

    def room():
        """En la ventana más pequeña, el video se ve y las pistas tienen sus botones enteros."""
        app.geometry("1020x670")
        for tab, editor, pick in (("Extraer metadata", wizard.ed, wizard._pick_video),
                                  ("Marcar", marcar.ed, marcar._pick_video)):
            show(tab)
            load(editor, pick, videos[0])
            assert editor.fr_transporte.winfo_height() < 60, (tab, editor.fr_transporte.winfo_height())
            assert editor.canvas.winfo_height() > 120, (tab, editor.canvas.winfo_height())
            empty = [w for w in frames(app) if not w.winfo_children() and min(w.winfo_width(), w.winfo_height()) > 150]
            assert not empty, (tab, empty)
            bottom = editor.f_ctl.winfo_rooty() + editor.f_ctl.winfo_height()
            for track in editor._pista_ui:
                for name in ("mute", "solo"):
                    button = track[name]
                    assert button.winfo_rooty() + button.winfo_height() <= bottom, (tab, name)

    def script():
        """El guion se guarda aunque se cambie de video o se cierre la app sin esperar a la pausa."""
        for video in videos[1], videos[0]:
            update(lambda: marcar.doc)
            before = marcar.doc.video
            marcar._tk_text.insert("end", f"\nÚltima frase de {before.stem}")
            app.update()
            assert marcar._autosave_after
            load(marcar.ed, marcar._pick_video, video)
            assert f"Última frase de {before.stem}" in guion.sidecar_path(before).read_text(encoding="utf-8")
        update(lambda: marcar.doc)

        broken = root / "dañado.mkv"
        broken.write_bytes(b"nada" * 999)
        with patch.object(dialogs, "open_file", return_value=str(broken)):
            marcar._pick_video()
        update(lambda: marcar.lbl_master.cget("text") == "No se pudo abrir el video")
        assert not marcar.lbl_aviso.cget("text") and not marcar._texto_widget() and not marcar._autosave_after
        load(marcar.ed, marcar._pick_video, videos[0])
        update(lambda: marcar.doc and "Última frase de uno" in marcar._texto_widget())

        marcar._tk_text.insert("end", "\nY adiós")
        app.update()

    try:
        update()
        room()
        script()
    finally:
        app._cerrar()
    assert "Y adiós" in guion.sidecar_path(videos[0]).read_text(encoding="utf-8")
    assert not failures, failures
    print("MANUAL OK · sitio para el video y guion guardado")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="transcriptor-manual-") as scratch:
        os.environ["TRANSCRIPTOR_ROOT"] = scratch
        os.environ.pop("TRANSCRIPTOR_SHARED_DIR", None)
        smoke(Path(scratch).resolve())
