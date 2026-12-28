"""Ejercicio multipista de Tk y FFmpeg con tres lanzamientos independientes, sin modelos."""

from __future__ import annotations

import hashlib
import multiprocessing
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app_paths
import editorial_layers
import editorial_montaje
import hardware
import media_sequence
import medios
import project_store

OFFSETS = [0.7, 1.1, 0.0, 0.4, 0.8, 1.3]


def sources(root):
    rate = 16_000
    rng = np.random.default_rng(34)
    count = rate * 36
    shared = rng.normal(0, 0.06, count) * np.repeat(
        rng.uniform(0.1, 1, count // 1600), 1600
    )
    paths = []
    for i, offset in enumerate(OFFSETS):
        path = root / f"Toma {i}.wav"
        sf.write(
            path, (shared + rng.normal(0, 0.003, count))[int(rate * offset) :], rate
        )
        if i < 2:
            movie = root / f"Cámara {i + 1}.mov"
            color = "red" if i == 0 else "blue"
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"color={color}:size=320x180:rate=30000/1001",
                    "-i",
                    str(path),
                    "-shortest",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "pcm_s16le",
                    str(movie),
                ],
                timeout=40,
                check=True,
                **medios.flags_subprocess(),
            )
            path.unlink()
            path = movie
        paths.append(path)
    return paths


def pinch(ed):
    """Send synthetic magnification through NSApplication and its real local monitor."""
    import AppKit

    ns = AppKit.NSApplication.sharedApplication()
    window = next(w for w in ns.windows() if w.isVisible() and w.title() == ed.tl.winfo_toplevel().title())
    screen = AppKit.NSScreen.screens()[0].frame().size.height
    x = ed.tl.winfo_width() // 2
    location = window.convertPointFromScreen_(
        (ed.tl.winfo_rootx() + x, screen - ed.tl.winfo_rooty() - 8)
    )
    amount = .22

    class TranscriptorTestPinch(AppKit.NSEvent):
        def type(self):
            return AppKit.NSEventTypeMagnify

        def window(self):
            return window

        def windowNumber(self):
            return window.windowNumber()

        def locationInWindow(self):
            return location

        def magnification(self):
            return amount

    event = TranscriptorTestPinch.alloc().init()
    before = ed.view.copy()
    anchor = ed._x2t(x, ed._tl_geo())
    ns.sendEvent_(event)
    assert ed.view[1] < before[1] and abs(ed._x2t(x, ed._tl_geo()) - anchor) < 1e-6
    amount = -amount
    ns.sendEvent_(event)
    assert np.allclose(before, ed.view)


def navigation(app, ed):
    """Route generated Tk events through the actual bindtags, including track headers."""
    ed._fit()
    app.update()
    ed.timeline_view.yview_moveto(0)
    if ed.aqua and ed.mapa_tiempo is None:
        ed.tl.focus_force()
        app.update()
        pinch(ed)
    tl = ed.tl
    if ed.mapa_tiempo is None:
        ed.nav.help_link.event_generate("<Button-1>", x=12, y=9)
        app.update()
        help_window = ed.nav.help_window
        assert help_window.winfo_viewable() and help_window.winfo_reqheight() < 700
        help_window.focus_force()
        app.update()
        help_window.event_generate("<KeyPress>", keysym="Escape")
        app.update()
        assert not help_window.winfo_exists()
    x = tl.winfo_width() // 3
    total = ed._dur()
    current = ed.t_play
    geo = ed._tl_geo()
    anchor = ed._x2t(x, geo)
    option, command = (16, 8) if ed.aqua else (8, 1)

    def wheel(delta, state, widget=tl):
        widget.event_generate("<MouseWheel>", x=x, y=5, delta=delta, state=state)

    step = 1001 / 30000
    wheel(-120, option | 1)
    assert abs(ed.t_play - current - step) < 1e-6
    wheel(120, option | 1)
    assert abs(ed.t_play - current) < 1e-6
    wheel(120, option)
    assert abs(ed.view[1] - total / 1.3) < 1e-6, ed.view
    assert abs(ed._x2t(x, geo) - anchor) < 1e-6
    when = ed.view[0]
    wheel(-120, command)
    assert ed.view[0] > when
    wheel(120, 1)
    assert abs(ed.view[0] - when) < 1e-6
    if ed.aqua:
        wheel(120, option | command)
        assert total / 1.3 ** 2 < ed.view[1] < total / 1.3
    if app.tk.call("info", "commands", "::tk::PreciseScrollDeltas"):
        def scroll(dx, dy, state=0, widget=tl):
            widget.event_generate("<TouchpadScroll>", x=x, y=5, state=state, delta=(dx << 16) | (dy & 65535))

        when, span = ed.view
        scroll(-23, 1)
        assert abs(ed.view[0] - when - span * 23 / geo[1]) < 1e-6, ed.view
        scroll(23, -1)
        assert abs(ed.view[0] - when) < 1e-6
        anchor = ed._x2t(x, geo)
        scroll(0, 21, option)
        assert ed.view[1] < span and abs(ed._x2t(x, geo) - anchor) < 1e-6
        scroll(0, -21, option)
        assert abs(ed.view[1] - span) < 1e-6
        scroll(0, -21, command)
        assert ed.view[0] > when
        if ed.timeline_view.yview()[1] < 1:
            before = ed.view.copy()
            scroll(0, -45, widget=ed._esp.rail)
            assert ed.timeline_view.yview()[0] > 0 and ed.view == before
            scroll(0, 45)
            assert ed.timeline_view.yview()[0] == 0

    bar = ed.nav.bar
    _, b, _, _ = bar.geometry_bar()
    start, span = ed.view
    bar.event_generate("<Button-1>", x=round(b), y=9, time=1000 if ed.mapa_tiempo else 2000)
    bar.event_generate("<B1-Motion>", x=round(b) - 40, y=9)
    bar.event_generate("<ButtonRelease-1>", x=round(b) - 40, y=9)
    assert ed.view[1] < span and ed.view[0] == start, ed.view
    ed.nav.toggle_fit()
    assert ed.view == [0., total]
    ed.nav.toggle_fit()
    assert ed.view[1] < span
    assert ed.ejecutar("tools.hand") and ed.nav.hand
    before = ed.view[0]
    tl.event_generate("<Button-1>", x=x, y=5, time=3000 if ed.mapa_tiempo else 4000)
    tl.event_generate("<B1-Motion>", x=x - 25, y=5)
    tl.event_generate("<ButtonRelease-1>", x=x - 25, y=5)
    assert ed.view[0] > before and ed.nav.drag is None
    assert ed.ejecutar("tools.select") and not ed.nav.hand
    assert abs(ed.t_play - current) < 1e-6
    ed._fit()
    tl.focus_force()
    app.update()

    def key(symbol, state=0):
        tl.event_generate("<KeyPress>", keysym=symbol, state=state)

    key("equal")
    assert ed.view[1] < total
    start = ed.view[0]
    key("Next")
    assert ed.view[0] > start
    key("Prior")
    assert ed.view[0] == 0 and abs(ed.t_play - current) < 1e-6
    key("backslash")
    assert ed.view == [0., total]
    if ed.aqua:
        key("equal", 24)
        assert ed.view[1] < total
        key("minus", 24)
        assert abs(ed.view[1] - total) < 1e-6
        key("equal", option)
        assert (ed.lane_height, ed.video_height) == (68, 46)
        key("minus", option)
        key("equal", command)
        assert (ed.lane_height, ed.video_height) == (46, 68)
        key("minus", command)
        assert (ed.lane_height, ed.video_height) == (46, 46)
    ed._fit()


def session(root, paths, phase):
    app_paths.STATE_DIR = root / "state"
    hardware._CONFIG = root / "config.json"
    from app import App

    project = root / "Sesión"
    app = App()
    w = app.automatico
    ed = w.editor
    failures = []
    app.report_callback_exception = lambda *args: failures.append(
        "".join(traceback.format_exception(*args))
    )

    def ready(condition=lambda: True):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            app.update()
            if failures:
                raise AssertionError(failures)
            if (
                not w.sources.loading
                and not w.projects.pending
                and not w.processing
                and not (w.worker and w.worker.is_alive())
                and condition()
            ):
                return
            time.sleep(0.02)
        raise AssertionError(w.log.get("end-12l", "end"))

    try:
        if phase == "new":
            assert w.projects.new(project)
            w.sources.add(paths)
            ready(lambda: len(ed._envs) == 4)
            assert w.run_button.cget("state") == "normal" and not w.result
            assert w.ai_button.cget("state") == "disabled"
            assert w.trim_export_button.cget("state") == "disabled"
            w.inspector.select("Salida")
            ready()
            assert all(b.winfo_ismapped() and b.cget("state") == "normal" for b in w.exchange_buttons.values())
            w.inspector.select("Audio")
            navigation(app, ed)
            rows = w.sources.snapshot()
            generation = ed._gen
            media_sequence.retime(rows[-1], 2, 1)
            w.sources.add([], rows=rows, operation="move")
            ready()
            assert ed._gen == generation and ed.info["pistas"][-1]["offset"] == 2
            w.timing.auto()
            ready()
            assert len(list(project.rglob("*.tseq"))) == 1
            w.layers.persist(
                "autor",
                editorial_layers.new_item(2, 4, comment="Conservar"),
                create=True,
            )
            w.montage.add_range(1, 31, label="Entrevista")
            w.set_mode("montage")
            ed._set_playhead(12)
            for command, count in [
                ("edit.split", 2),
                ("edit.undo", 1),
                ("edit.redo", 2),
            ]:
                assert ed.ejecutar(command)
                assert len(w.montage.doc["clips"]) == count
            navigation(app, ed)
            w.montage.select([w.montage.doc["clips"][1]["clip_id"]])
            w.montage.assign_camera(1)
            if ed.aqua:
                clip = w.montage.doc["clips"][1].copy()
                ed.tl.event_generate("<KeyPress>", keysym="Left", state=25)
                slipped = w.montage.doc["clips"][1]
                assert slipped["seq_ini"] == clip["seq_ini"]
                assert editorial_montaje.seq_fin(slipped) == editorial_montaje.seq_fin(clip)
                assert abs(slipped["source_ini"] - clip["source_ini"] - 5 * 1001 / 30000) < .001
                assert ed.ejecutar("edit.undo") and w.montage.doc["clips"][1] == clip
                assert ed.ejecutar("edit.redo") and w.montage.doc["clips"][1] == slipped
                assert ed.ejecutar("edit.undo")
                ed.tl.event_generate("<KeyPress>", keysym="equal", state=8)
            ed.view = [5, 15]
            ed._set_playhead(13)
            assert w.projects.save()
            w.inspector.toggle()
            assert not w.inspector.visible
        else:
            if phase == "reopen":
                assert not w.inspector.visible
                w.inspector.toggle()
                assert w.inspector.visible
            if phase == "recover":
                active = project_store.Project(project).load()["active"]
                original = project / "Sequences" / active
                (original / "Secuencia.marcas.json").unlink()
                damaged = original / "editorial/views/montaje.json"
                damaged.write_text("{")
                with patch(
                    "project_ui.messagebox.askyesno", return_value=True
                ) as confirm:
                    w.projects.open(project / project_store.NAME)
                    confirm.assert_called_once()
            else:
                owner = project_store.Project(project)
                internal = owner.folder(owner.load()["active"]) / "Secuencia.tseq"
                owner.reserve()
                try:
                    with patch("sequence_ui.messagebox.showwarning") as warning:
                        w.sources.add([internal], replace=True, legacy=True)
                        warning.assert_called_once()
                        assert not w.sources.loading and not w.info
                    legacy = root / "Anterior" / "Secuencia.tseq"
                    legacy.parent.mkdir()
                    legacy.write_bytes(internal.read_bytes())
                    w.sources.add([legacy], replace=True, legacy=True)
                    ready(lambda: w.info is not None and len(ed._envs) == 4)
                    assert w.projects.current is None and Path(w.info["path"]) == legacy
                finally:
                    owner.release()
                w.projects.open(project / project_store.NAME)
            ready(lambda: w.projects.current is not None and w.info is not None and len(ed._envs) == 4)
            if ed.aqua:
                assert (ed.lane_height, ed.video_height) == (46, 68)
            if phase == "recover":
                assert (
                    Path(w.info["path"]).parent != original
                    and damaged.read_text() == "{"
                )
                assert w.projects.save()
            assert (
                w.montage.mode == "montage" and ed.t_play == 13 and ed.view == [5, 15]
            )
            assert len(ed.reg.marcas) == 1 and w.montage.doc["clips"][1]["camera"] == 1
            if phase == "reopen":
                assert (
                    not w.result and w.montage_export_button.cget("state") == "normal"
                )
                w.inspector.select("Salida")
                ready()
                assert w.montage_export_button.winfo_ismapped()
                w._format_changed("H.264 (compatible)")
                w.montage_export_button.invoke()
                ready(lambda: w._export_child is not None)
                assert w.run_button.cget("text") == "Procesar pistas"
                movie, master = w._export_child
                assert master is None
                rendered = medios.inspeccionar(movie)
                assert len(rendered["pistas"]) == 4
                assert abs(rendered["duracion"] - 30) < 0.05
                for t, channel in [(4, 0), (15, 2)]:
                    pixel = subprocess.check_output(
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-ss",
                            str(t),
                            "-i",
                            str(movie),
                            "-frames:v",
                            "1",
                            "-vf",
                            "scale=1:1",
                            "-pix_fmt",
                            "rgb24",
                            "-f",
                            "rawvideo",
                            "-",
                        ],
                        timeout=15,
                        **medios.flags_subprocess(),
                    )
                    assert pixel[channel] > 200, pixel
            for suffix in (".xml", ".fcpxml"):
                target = project / "Exports/XML" / (phase + suffix)
                with patch(
                    "project_ui.filedialog.asksaveasfilename", return_value=str(target)
                ):
                    w.exchange_buttons[suffix].invoke()
                ready(
                    lambda target=target, suffix=suffix: (
                        target.is_file()
                        and w.exchange_buttons[suffix].cget("state") == "normal"
                    )
                )
                assert ".tseq" not in target.read_text()
                tree = ET.parse(target)
                assert tree.findall(".//marker")
                if suffix == ".xml":
                    assert len(tree.findall("./sequence/media/video/track")) == 2
                    assert len(tree.findall("./sequence/media/audio/track")) == 4
        if phase == "recover":
            second = w.montage.doc["clips"][1]["clip_id"]
            placed, _ = editorial_montaje.move(w.montage.doc, second, 14, mode="overwrite")
            w.montage.transact("mover", lambda: w.montage.save(placed))
            absent = paths[3].with_suffix(".fuera")
            paths[3].rename(absent)  # Se desconecta el disco de un original.
            ed._play(desde=0)
            assert not ed._playback_activo() and f"No se encuentra «{paths[3].name}»" in ed.lbl_status.cget("text")
            absent.rename(paths[3])
            for i in range(4):
                ed._toggle(i, "mute")
            ed._play(desde=13.5)
            ready(lambda: ed.t_play > 13.6)
            assert ed._gap_until == 14 and ed._frame_pil is None
            ed._pan(20)
            browsed = ed.view.copy()
            assert ed.nav.browsing and browsed[0] > 14
            ready(lambda: ed.t_play > 14 and ed._frame_pil is not None)
            assert ed.view == browsed
            assert ed.ejecutar("view.center") and not ed.nav.browsing
            assert ed._frame_pil.getpixel((4, 4))[2] > 200
            ed._stop_preview()
            w.keep_gaps.toggle()
            assert not ed.mapa_tiempo.keep_gaps
            ed._play(desde=12.5)
            assert ed._gap_until is None and ed.t_play == 14
            ed._stop_preview()
            assert ed.ejecutar("edit.undo") and ed.mapa_tiempo.keep_gaps
            assert ed.ejecutar("edit.redo") and not ed.mapa_tiempo.keep_gaps
        for row in w.sources.snapshot():
            start, scale = media_sequence.timing(row)
            offset = OFFSETS[paths.index(Path(row["path"]))]
            for t in (2, 17, 33):
                assert abs(start + t * scale - offset - t) < 0.003, row
        assert not failures, failures
    finally:
        w.cerrar()
        app.destroy()


def main():
    with tempfile.TemporaryDirectory(prefix="transcriptor-multi-") as tmp:
        root = Path(tmp).resolve()
        paths = sources(root)

        def digest():
            return [hashlib.sha256(path.read_bytes()).digest() for path in paths]

        before = digest()
        for phase in ("new", "reopen", "recover"):
            child = multiprocessing.get_context("spawn").Process(
                target=session, args=(root, paths, phase)
            )
            child.start()
            child.join(120)
            if child.is_alive():
                child.terminate()
                child.join()
                raise TimeoutError("La ventana de prueba no terminó a tiempo.")
            assert child.exitcode == 0 and digest() == before
    print(
        "PROYECTO OK · dos cámaras, cuatro micros, sincronía, montaje, reapertura, recuperación, XML y FCPXML"
    )


if __name__ == "__main__":
    main()
