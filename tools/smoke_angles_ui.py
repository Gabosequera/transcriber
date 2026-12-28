"""Real Tk patchbay of voices and cameras, with generated clips and without user data.

    python tools/smoke_angles_ui.py [folder for window captures]"""

import copy
import ctypes
import ctypes.util
import random
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import customtkinter as ctk

import editorial_angles as angles
from editor_medios import EditorMedios
from editorial_angles import Shot

FP = {"size": 1, "hash_muestreado": "a", "inventario_sha256": "b"}
LENGTH = 240.0


def stand_ins():
    """Modules of the same feature that the window does not need to be tested."""
    try:
        import angles_lane  # noqa: F401
    except ImportError:
        sys.modules["angles_lane"] = types.SimpleNamespace(AnglesLane=lambda controller: None)
    try:
        import angle_director  # noqa: F401
    except ImportError:
        def direct(activity, seen, kept, length, **_):
            used = [i for i, s in enumerate(seen) if s]
            return [Shot(t, min(length, t + 10.0), used[int(t // 10) % len(used)], "voice")
                    for t in range(0, int(length), 10)]

        sys.modules["angle_director"] = types.SimpleNamespace(direct=direct)


def conversation(people):
    """{track: {label, words}} where people take turns and sometimes overlap."""
    rng, tracks, t, turn = random.Random(4), {}, 1.0, 0
    everyone = [(track, who) for track, (_, ids) in people.items() for who in ids]
    for track, (label, ids) in people.items():
        tracks[track] = {"label": label, "words": [], "diarization": len(ids) > 1,
                         "speakers": {who: {"label": name} for who, name in ids.items()}}
    while t < LENGTH - 12:
        length = rng.uniform(2, 11)
        speakers = [everyone[turn % len(everyone)]]
        if turn % 5 == 4:
            speakers.append(everyone[(turn + 1) % len(everyone)])
        for track, who in speakers:
            for n in range(int(length / 0.4)):
                a = t + n * 0.4
                tracks[track]["words"].append({"word_id": f"{track}-{who}-{a:.1f}", "speaker_id": who, "text": "x",
                                               "t_ini": round(a, 2), "t_fin": round(a + 0.35, 2)})
        t += length + rng.uniform(0.1, 1.2)
        turn += 1
    for track in tracks.values():
        track["words"].sort(key=lambda w: w["t_ini"])
    return {"tracks": tracks, "speakers": {}}


def clips(folder, count):
    """Cameras that look different. In the largest set, one starts late and is split in two files."""
    videos = []
    for n in range(count):
        path = Path(folder) / f"camara-{n}.mp4"
        if not path.exists():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            f"testsrc2=s=480x270:r=5:d=20,hue=h={n * 47}:s={0.5 + n % 3 * 0.3}", "-c:v", "mpeg4",
                            str(path)], check=True)
        parts = [{"path": str(path), "label": f"Cámara {n + 1}", "duration": LENGTH, "offset": 0.0,
                  "scale": LENGTH / 20.0}]
        if (count, n) == (8, 3):
            parts = [dict(parts[0], offset=60.0, duration=60.0, scale=3.0),
                     dict(parts[0], offset=130.0, duration=100.0, scale=5.0)]
        videos.append({"label": ("Gabe", "Mami", "General de la mesa con un nombre muy largo.mp4", "Sala",
                                 "C0045.MP4")[n % 5], "parts": parts})
    return videos


class Layers:
    """The undo of the application, reduced to the camera document."""

    def __init__(self, w):
        self.w, self.past, self.future, self.labels = w, [], [], []
        self.store = types.SimpleNamespace(source_digest="ensayo")

    def transact(self, label, docs, fn):
        assert docs == ["angles"]
        before = copy.deepcopy(self.w.angles.doc)
        fn()
        self.past.append((before, copy.deepcopy(self.w.angles.doc)))
        self.labels.append(label)
        self.future.clear()

    def undo(self, *, redo=False):
        source, target = (self.future, self.past) if redo else (self.past, self.future)
        if source:
            entry = source.pop()
            target.append(entry)
            self.w.angles.restore(entry[redo])
            self.w.angles.edited()


class Editor:
    line_time = EditorMedios.line_time

    def __init__(self, w):
        self.w, self.mapa_tiempo, self.t_play, self.said = w, None, 30.0, []

    def status(self, text):
        self.said.append(text)

    def angles_changed(self):
        pass

    refrescar_layout = angles_changed

    def _src_of(self, t):
        return t, None

    def _set_playhead(self, t):
        self.t_play = t
        self.w.angles.on_playhead(t)


class Workspace:
    def __init__(self, root, folder, people, cameras):
        from angles_control import Angles

        self.f = root
        self.info = {"duracion": LENGTH, "sequence_fp": FP, "sequence": {"camera": 0}, "pistas": [],
                     "videos": clips(folder, cameras)}
        self.montage = types.SimpleNamespace(mode="source", doc=None)
        self.inspector = types.SimpleNamespace(export=types.SimpleNamespace(show_view=lambda: None))
        self._skip_intervals = [(50.0, 62.0), (120.0, 141.5)]
        self.voices = types.SimpleNamespace(master=conversation(people))
        self.codex = types.SimpleNamespace(review=types.SimpleNamespace(follow=lambda: None))
        self.review_list = types.SimpleNamespace(refresh=lambda: None)
        self.editor, self.layers = Editor(self), Layers(self)
        self.exported = []
        self.projects = types.SimpleNamespace(export_timeline=lambda suffix, parent: self.exported.append(suffix))
        self.angles_button = ctk.CTkButton(root)
        self.angles = Angles(self)
        self.angles.load(tempfile.mkdtemp(dir=folder), self.info)


def window_number(title):
    """System number of a visible window of this process, asked to Cocoa without extra packages."""
    objc = ctypes.CDLL(ctypes.util.find_library("objc"))
    objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p

    def send(target, name, *args, result=ctypes.c_void_p):
        kinds = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_ulong] * len(args)
        call = ctypes.CFUNCTYPE(result, *kinds)(("objc_msgSend", objc))
        return call(target, objc.sel_registerName(name.encode()), *args)

    windows = send(send(objc.objc_getClass(b"NSApplication"), "sharedApplication"), "windows")
    for n in range(send(windows, "count", result=ctypes.c_ulong)):
        window = send(windows, "objectAtIndex:", n)
        text = send(send(window, "title"), "UTF8String", result=ctypes.c_char_p)
        if text and text.decode() == title and send(window, "isVisible", result=ctypes.c_bool):
            return send(window, "windowNumber", result=ctypes.c_long)
    return None


class Hand:
    """Drives one window with real events."""

    def __init__(self, root, failures, captures):
        self.root, self.failures, self.captures = root, failures, captures

    def open(self, workspace):
        self.w = workspace
        workspace.angles.open()
        self.win = workspace.angles.window
        self.settle()
        self.until(lambda: len(self.win._frames) == len(workspace.info["videos"]))
        return self.win

    def settle(self, seconds=0.15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.005)
        assert not self.failures, "\n".join(self.failures)

    def until(self, test, seconds=20):
        end = time.monotonic() + seconds
        while not test():
            assert time.monotonic() < end, "Tiempo agotado"
            self.settle(0.05)

    def at(self, key):
        """Pointer position over a card, or over the middle of a cable (voice, camera)."""
        c = self.win.patch
        if key in self.win._nodes:
            x0, y0, x1, y1 = self.win._nodes[key].box
            x, y = (x0 + x1) / 2, (y0 + y1) / 2
        else:
            x, y = self.win._cables[key].path[8]
        return round(x - c.canvasx(0)), round(y - c.canvasy(0))

    def send(self, event, where, **options):
        x, y = self.at(where) if isinstance(where, tuple) and not isinstance(where[0], int) else where
        self.win.patch.event_generate(event, x=x, y=y, **options)
        self.settle(0.03)

    def click(self, where):
        self.send("<Motion>", where)
        self.send("<ButtonPress-1>", where)
        self.send("<ButtonRelease-1>", where, state=0x100)

    def drag(self, start, end, capture=None):
        (x0, y0), (x1, y1) = self.at(start), self.at(end)
        self.send("<Motion>", (x0, y0))
        self.send("<ButtonPress-1>", (x0, y0))
        for n in range(1, 9):
            self.send("<B1-Motion>", (round(x0 + (x1 - x0) * n / 8), round(y0 + (y1 - y0) * n / 8)), state=0x100)
        assert self.win._dragging and self.win.patch.itemcget("wire", "state") == "normal"
        assert self.win._target == end, self.win._target
        if capture:
            self.shot(capture)
        self.send("<ButtonRelease-1>", (x1, y1), state=0x100)
        assert self.win._link is None and self.win.patch.itemcget("wire", "state") == "hidden"

    def key(self, sequence):
        self.win.focus_force()
        self.settle(0.05)
        self.win.event_generate(sequence)
        self.settle(0.05)

    def shot(self, name):
        """Picture of this window by its number. An area of the screen could include other applications."""
        if not self.captures or sys.platform != "darwin":
            return
        self.settle(0.25)
        number = window_number("Cámaras y voces")
        assert number, "No se encuentra la ventana de la prueba"
        for _ in range(4):  # The system refuses one now and then. That says nothing about the window.
            if not subprocess.run(["screencapture", "-x", "-o", f"-l{number}",
                                   str(Path(self.captures) / f"{name}.png")], check=False).returncode:
                return
            self.settle(0.3)
        print("No se pudo capturar", name)


def words():
    """The sentences follow the same choice as the director. No Tk needed."""
    from angles_window import Program, join, role, rules, tightest

    def rows(ids):
        return [{"id": i, "label": i.upper()} for i in ids]

    def told(seen, ids):
        return ["".join(text for text, _ in line).replace("  →  ", ">") for line in rules(seen, rows(ids))]

    a, b, ab, abc = (frozenset(s) for s in ("a", "b", "ab", "abc"))
    none = frozenset()
    assert tightest([abc, ab, a], "ab") == [1] and tightest([a, b], "ab") == [] and tightest([a, a], "a") == [0]
    assert told([a, b, ab], "ab") == ["A habla>V1", "B habla>V2", "A + B a la vez>V3", "Pausa larga>V3"]
    assert told([a, b], "ab")[-1] == "A + B a la vez>se queda en una de esas personas"
    assert told([a, b, abc], "abc") == ["A habla>V1", "B habla>V2", "C habla>V3", "Dos o más a la vez>V3",
                                        "Pausa larga>V3"]
    assert told([a, none], "ab") == ["A habla>V1", "B habla>se mantiene el plano"]
    assert told([a, b, ab], "abc")[2] == "C habla>cuenta como pausa"
    assert told([ab, frozenset("cd")], "abcd")[-1] == "Pausa larga>V1 o V2"
    many = told([a, b, ab, frozenset("cde"), frozenset("abcde")], "abcde")
    assert many[5:] == ["A + B a la vez>V3", "Dos o más de C, D y E>V4", "Otras combinaciones>V5", "Pausa larga>V5"]
    assert role([a, b, ab, none, a], 2, rows("ab")) == "Entra cuando A y B hablan a la vez"
    assert role([a, b, ab, none, a], 3, rows("ab")) == "Sin conectar: no se usa"
    assert role([a, b, ab, none, a], 4, rows("ab")) == "Se alterna con V1 en los planos largos"
    assert join(["Gabe", "Irene"]) == "Gabe e Irene" and join(["Gabe", "Óscar"], "o") == "Gabe u Óscar"
    program = Program([(10, 20), (30, 35)], 50.0)
    assert program.total == 35 and [program.at(t) for t in (0, 15, 25, 32, 50)] == [0, 10, 15, 20, 35]
    assert [program.source(p) for p in (0, 12, 21, 35)] == [0, 22, 36, 50]
    shots = [Shot(0, 15, 0, "voice"), Shot(15, 33, 1, "voice"), Shot(33, 50, 1, "voice")]
    assert program.runs(shots) == [[0, 10, 0], [10, 35, 1]]


def two_people(hand, folder):
    w = Workspace(hand.root, folder, {
        "A1": ("Micro Gabe", {"gabe": "Gabe"}), "A2": ("Micro Mami", {"mami": "Mami"})}, 3)
    win = hand.open(w)

    def cameras():
        return [sorted(v) for v in w.angles.doc["cameras"]]

    # Nothing is saved until the proposal is accepted or changed.
    assert win.proposal and win.banner.winfo_ismapped() and w.angles.doc is None
    assert win.track.shots and str(win.export_button.cget("state")) == "disabled"
    assert win.winfo_width() == 940 and win.winfo_height() == 660
    hand.shot("1-propuesta")
    win._accept()
    hand.settle()
    assert cameras() == [["gabe"], ["mami"], ["gabe", "mami"]] and not win.banner.winfo_ismapped()
    assert len(win._cables) == 4

    # A cable is removed with a click and comes back by dragging, in both directions.
    hand.send("<Motion>", ("gabe", 2))
    assert win._over == ("cable", ("gabe", 2)) and "quitar a Gabe de V3" in win.hint.cget("text")
    assert win.patch.itemcget("cross", "state") == "normal"
    hand.shot("2-quitar-cable")
    hand.click(("gabe", 2))
    assert cameras()[2] == ["mami"] and ("gabe", 2) not in win._cables
    hand.drag(("voice", "gabe"), ("camera", 2), "3-arrastrar")
    assert cameras()[2] == ["gabe", "mami"]
    hand.click(("mami", 1))
    assert cameras()[1] == []
    hand.drag(("camera", 1), ("voice", "mami"))
    assert cameras()[1] == ["mami"]
    revision = w.angles.doc["revision"]
    hand.drag(("camera", 1), ("voice", "mami"))
    assert w.angles.doc["revision"] == revision, "Repetir una conexión no debe guardar nada"

    # The same without dragging.
    hand.click(("voice", "gabe"))
    assert win._link == ("voice", "gabe")
    hand.send("<Motion>", ("camera", 1))
    assert "conectar Gabe a V2" in win.hint.cget("text")
    hand.click(("camera", 1))
    assert cameras()[1] == ["gabe", "mami"] and win._link is None
    hand.click(("camera", 1))
    hand.click(("voice", "gabe"))
    assert cameras()[1] == ["mami"]
    assert w.layers.labels[-1] == "cámaras: quitar Gabe de V2"
    hand.click(("voice", "gabe"))
    hand.click((round(win.patch.winfo_width() * 0.4), 3))
    assert win._link is None
    hand.click(("voice", "gabe"))
    hand.key("<Escape>")
    assert win._link is None and not win.closed

    # A refresh or Escape in the middle of a drag cancels it, and the rest of the gesture does nothing.
    revision = w.angles.doc["revision"]
    for stop in (w.angles.refresh, win._escape):
        x, y = hand.at(("voice", "gabe"))
        hand.send("<ButtonPress-1>", (x, y))
        hand.send("<B1-Motion>", (x + 200, y), state=0x100)
        assert win._dragging
        stop()
        hand.send("<B1-Motion>", hand.at(("camera", 1)), state=0x100)
        hand.send("<ButtonRelease-1>", hand.at(("camera", 1)), state=0x100)
        assert win._link is None and w.angles.doc["revision"] == revision

    # Undo and redo of the application.
    key = "Command" if win.aqua else "Control"
    before = cameras()
    hand.key(f"<{key}-z>")
    assert cameras()[1] == ["gabe", "mami"]
    hand.key(f"<{key}-Shift-Z>")
    assert cameras() == before

    # Options.
    for control, field, value in ((win.switch, "active", False), (win.switch, "active", True),
                                  (win.variety, "variety", False), (win.variety, "variety", True)):
        control.toggle()
        hand.settle(0.05)
        assert w.angles.doc[field] is value and bool(control.get()) is value
        if field == "active" and not value:
            assert not win.track.shots
            hand.shot("4-apagado")
    win._pace("Ágil")
    assert w.angles.doc["pace"] == "lively" and win.pace.get() == "Ágil"
    w.angles.fix([(20, 30, 1)], "V2 a mano")
    hand.settle()
    assert win.unfix_button.winfo_ismapped() and "(1)" in win.unfix_button.cget("text")
    size = win.geometry()
    win.geometry("760x540")
    hand.settle(0.4)
    row = [win.pace, win.variety, win.unfix_button, win.spread_button]  # Con la ventana al mínimo caben todos.
    assert all(a.winfo_rootx() + a.winfo_width() <= b.winfo_rootx() for a, b in zip(row, row[1:], strict=False))
    assert all(control.winfo_width() >= control.winfo_reqwidth() for control in row)
    hand.shot("5-minima")
    win.geometry(size)
    hand.settle(0.4)
    win.unfix_button.invoke()
    hand.settle()
    assert w.angles.doc["fixes"] == [] and not win.unfix_button.winfo_ismapped()
    hand.click(("mami", 1))
    hand.click(("mami", 2))
    assert "Mami no sale" in win.problem.cget("text")
    hand.shot("5-problema")
    win.spread_button.invoke()
    assert cameras() == [["gabe"], ["mami"], ["gabe", "mami"]] and not win.problem.cget("text")
    win.export_button.invoke()
    assert w.exported == [".xml"]

    # A failed save leaves the window as it was.
    path, w.angles.path = w.angles.path, None
    hand.click(("gabe", 0))
    assert cameras()[0] == ["gabe"] and ("gabe", 0) in win._cables and "Abre o crea" in win.hint.cget("text")
    w.angles.path = path

    # Playback: what speaks and what is on air, and nothing else, changes.
    for t in (3.0, 55.0, 200.0):
        win.tally(t)
        assert win._talking == set(w.angles.speaking(t)) and win._air == w.angles.track.at(t).camera
        for camera in range(3):
            assert win.patch.itemcget(f"air{camera}", "state") == ("normal" if camera == win._air else "hidden")
        head = win.strip.coords("head")[0]
        assert abs(head - win.program.at(t) / win.program.total * win.strip.winfo_width()) <= 1
    assert win.program.at(55.0) == win.program.at(62.0) == 50.0
    start = time.perf_counter()
    for n in range(2000):
        win.tally(n * LENGTH / 2000)
    cost = (time.perf_counter() - start) / 2000 * 1000
    assert cost < 2, cost
    win.tally(None)
    assert win._air is None and win.strip.itemcget("head", "state") == "hidden"

    # The strip moves the editor in Fuente, and in the sequence while Montaje is open.
    middle = win.strip.winfo_width() // 2
    win.strip.event_generate("<Button-1>", x=middle, y=30)
    hand.settle(0.05)
    assert abs(win.program.at(w.editor.t_play) - win.program.total / 2) < 0.5
    w.editor.mapa_tiempo = types.SimpleNamespace(
        pieces=[{"source_ini": 0.0, "source_fin": 10.0, "seq_ini": 100.0, "seq_fin": 110.0}],
        from_source=lambda t, piece: piece["seq_ini"] + t - piece["source_ini"])
    win.strip.event_generate("<Button-1>", x=2, y=30)
    assert 100 <= w.editor.t_play < 102
    win.strip.event_generate("<Button-1>", x=middle, y=30)
    assert "no está en el montaje" in win.hint.cget("text")
    w.editor.mapa_tiempo = None

    # Once the playhead rests, the thumbnails follow it.
    frames = dict(win._frames)
    w.editor._set_playhead(190.0)
    hand.until(lambda: win._shown == 190.0 and all(win._frames[k] is not frames[k] for k in frames))
    hand.shot("6-dos-personas")
    frames = dict(win._frames)
    w.angles.refresh()
    assert win._frames == frames, "Un cambio de decisiones conserva las miniaturas"

    for size in ("760x540", "1300x820"):
        win.geometry(size)
        hand.settle(0.4)
        x0, _, x1, _ = win._nodes["camera", 2].box
        assert 0 < x0 < x1 <= win.patch.winfo_width() and win.scroll.winfo_ismapped() == 0
        low = win.export_button.winfo_rooty() + win.export_button.winfo_height()
        assert low <= win.winfo_rooty() + win.winfo_height()
        hand.shot("7-" + size)
    print(f"Dos personas y tres cámaras · tally {cost:.3f} ms", flush=True)
    return w


def shared_microphones(hand, folder):
    w = Workspace(hand.root, folder, {
        "A1": ("Mesa", {"gabe": "Gabe", "mami": "Mami", "ana": "Ana"}),
        "A2": ("Invitada con un micrófono de solapa", {"irene": "Irene de los Ángeles Montenegro"})}, 5)
    win = hand.open(w)
    hand.drag(("mic", "A1"), ("camera", 0))
    assert w.angles.doc["cameras"][0] == ["gabe", "mami", "ana"] and not win.proposal
    hand.click(("camera", 3))
    hand.click(("mic", "A1"))
    assert set(w.angles.doc["cameras"][3]) == {"gabe", "mami", "ana", "irene"}
    hand.click(("mic", "A1"))
    hand.click(("camera", 3))
    assert w.angles.doc["cameras"][3] == ["irene"], "Pulsar un micrófono ya conectado lo quita"
    win.spread_button.invoke()
    win.tally(30.0)
    red = [n for n in range(5) if win.patch.itemcget(win._nodes["camera", n].card[0], "fill") == "#e5534b"]
    assert red == [win._air]
    hand.shot("8-cuatro-personas")
    hand.send("<Motion>", ("camera", 4))
    hand.shot("9-foco")
    hand.click(("mic", "A1"))
    hand.send("<Motion>", (round(win.patch.winfo_width() * 0.5), 60))
    hand.shot("10-elegir")
    hand.key("<Escape>")
    # A file that cannot be read leaves its placeholder and the rest keep their thumbnail.
    broken = copy.deepcopy(w.info["videos"])
    broken[0]["parts"][0]["path"] = str(Path(folder) / "no-existe.mp4")
    w.info = dict(w.info, videos=broken)
    w.angles.edited()
    hand.until(lambda: "frames" not in win._timers)
    assert win._photo(0) == "" and all(win._photo(n) for n in range(1, 5))
    print("Cuatro personas en dos micrófonos y cinco cámaras", flush=True)
    return w


def crowd(hand, folder):
    names = ("Gabe", "Mami", "Irene", "Óscar", "Ana", "Hilario", "Luis", "Noa")
    w = Workspace(hand.root, folder, {f"A{n}": (f"Micro {n + 1}", {name: name}) for n, name in enumerate(names)}, 8)
    win = hand.open(w)
    win._accept()
    doc = w.angles.ensure()
    doc["cameras"][7] = list(names)
    doc["cameras"][6] = ["Gabe", "Mami"]
    w.angles.change("general", doc)
    win.geometry("760x540")
    hand.settle(0.4)
    assert win.scroll.winfo_ismapped() and win.patch.yview() != (0.0, 1.0)
    hand.shot("11-ocho-minima")
    top = win.patch.yview()[0]
    win.patch.event_generate("<MouseWheel>", x=50, y=50, delta=-20)
    hand.settle(0.05)
    assert win.patch.yview()[0] > top
    win.patch.yview_moveto(1)
    hand.settle(0.05)
    hand.click(("camera", 7))
    hand.click(("voice", "Noa"))
    assert "Noa" not in w.angles.doc["cameras"][7]
    win.geometry("940x660")
    hand.settle(0.4)
    hand.shot("12-ocho")
    # Voices or cameras that disappear close the window: there is nothing left to connect.
    w.info = dict(w.info, videos=w.info["videos"][:1])
    w.angles.edited()
    hand.settle(0.05)
    assert w.angles.window is None and win.closed and not win.winfo_exists()
    print("Ocho personas y ocho cámaras", flush=True)
    return w


def smoke(folder, captures):
    stand_ins()
    words()
    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    root.withdraw()
    failures = []
    root.report_callback_exception = lambda *args: failures.append("".join(traceback.format_exception(*args)))
    hand = Hand(root, failures, captures)
    try:
        for run in (two_people, shared_microphones, crowd):
            w = run(hand, folder)
            if w.angles.window:
                win = w.angles.window
                if run is two_people:
                    hand.key("<Escape>")
                else:
                    # Closing in the middle of a request drops what is still pending.
                    win._shoot()
                    root.tk.call(*root.tk.splitlist(win.protocol("WM_DELETE_WINDOW")))
                assert w.angles.window is None and win.closed and not win._timers and not win.winfo_exists()
                win.tally(1.0)
                win.refresh()
            hand.settle(0.6)
        deadline = time.monotonic() + 10
        while any(t.name == "miniaturas" for t in threading.enumerate()):
            assert time.monotonic() < deadline, "Quedan hilos"
            hand.settle(0.05)
    finally:
        root.destroy()
    print("CÁMARAS Y VOCES OK · conectar, quitar, micrófonos, deshacer, reproducción, tamaños y cierre")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="transcriptor-camaras-") as scratch:
        smoke(scratch, sys.argv[1] if len(sys.argv) > 1 else None)
