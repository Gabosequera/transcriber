"""La auditoría del XML, con archivos de verdad de `timeline_exchange`, buenos y dañados."""

import copy
import random
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

import editorial_montaje as montage
import exchange_audit as audit
import test_timeline_exchange as fixtures
import timeline_exchange as xml
from editorial_angles import Shot
from test_angles_export import RATES, disabled
from test_angles_export import episode as split_episode

CUTS = [(0, 192.2), (1900.013, 2100.4), (2500.0, 2501.3)]
SHOTS = [Shot(0, 300, 0, "voice"), Shot(300, 1700, 1, "voice"), Shot(1700, 2500, 0, "hold"), Shot(2500, 4000, 1, "voice")]
PIECES = {"01 El faro": [(1000.0, 1012.0, "Gancho"), (310.0, 325.5, "Cierre")], "02 La llave": [(2600.0, 2630.0, "Todo")]}


def tracks(root, kind, sequence=0):
    return list(root.iter("sequence"))[sequence].findall(f"media/{kind}/track")


def turn(clips, value):
    for clip in clips:
        clip.find("enabled").text = value


def nudge(clip, tags, frames):
    for tag in tags.split():
        clip.find(tag).text = str(int(clip.findtext(tag)) + frames)


def retime(clip, frames):
    """El clip empieza en su sitio y se va separando hasta esos fotogramas."""
    length = int(clip.findtext("end")) - int(clip.findtext("start"))
    parameter = ET.SubElement(clip, "parameter")
    ET.SubElement(parameter, "parameterid").text = "speed"
    ET.SubElement(parameter, "value").text = str(100 * (length + frames) / length)
    nudge(clip, "out", frames)


class AuditCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Episodio.xml"
        self.info = fixtures.Exchange().episode()

    def damage(self, change):
        root = ET.parse(self.path).getroot()
        change(root)
        ET.ElementTree(root).write(self.path, encoding="utf-8")


class EpisodeTests(AuditCase):
    def audit(self, info=None, *, cuts=CUTS, shots=SHOTS, written=None, damage=None):
        info = info or self.info
        xml.write(self.path, info, cuts=disabled(*(cuts if written is None else written)), shots=shots)
        if damage:
            self.damage(damage)
        return audit.episode(self.path, info, cuts, [s[:3] for s in shots])

    def test_the_five_exports_that_the_first_audit_rejected(self):
        late, single, blank = (copy.deepcopy(self.info) for _ in range(3))
        late["pistas"][1] = {"delta": 250.0, "duracion": 3000.0}
        late["sequence"]["tracks"][4]["offset"] = 250.0
        single["videos"] = single["videos"][1:]
        single["videos"][0]["parts"] = single["videos"][0]["parts"][:1]
        single["sequence"]["tracks"] = [t for t in single["sequence"]["tracks"] if t["label"] not in ("A", "B2")]
        blank["videos"][0]["parts"][0].update(offset=400.0, duration=1000.0)
        blank["sequence"]["tracks"][0]["offset"] = 400.0
        for name, info, shots in (("como siempre", self.info, SHOTS), ("un micro que empieza tarde", late, SHOTS),
                                  ("sin director", self.info, []), ("una cámara que acaba antes", single, []),
                                  ("un plano sin imagen", blank, SHOTS)):
            with self.subTest(name):
                self.assertEqual(self.audit(info, shots=shots), [])

    def test_random_exports_have_no_false_alarms(self):
        for seed in range(60):
            rng = random.Random(seed)
            info = split_episode(rng.choice((*RATES, "50", "60000/1001")), gap=rng.choice((.0002, .04, .3, 1.5)))
            info["sequence"]["camera"] = rng.randrange(3)
            cuts = [(a, round(a + rng.uniform(.2, 5), 3)) for a in (round(rng.uniform(0, 84), 3) for _ in range(rng.randrange(20)))]
            edges = [0.0, *sorted({round(rng.uniform(1, 89), 3) for _ in range(rng.randrange(30))}), 90.0]
            shots = [Shot(a, b, rng.randrange(3), "voice") for a, b in zip(edges, edges[1:])] if seed % 4 else []
            with self.subTest(seed=seed):
                self.assertEqual(self.audit(info, cuts=cuts, shots=shots), [])

    def test_a_cut_in_the_middle_of_a_frame(self):
        """A 50 fps cada borde cae justo entre dos fotogramas, y los clips se siguen sin pisarse."""
        info, cuts = split_episode("50"), [(15.501, 16.991), (57.86, 59.623), (61.852, 63.695)]
        self.assertEqual(self.audit(info, cuts=cuts, shots=[]), [])
        faults = self.audit(info, cuts=cuts, shots=[],
                            damage=lambda root: nudge(tracks(root, "audio")[0][1], "start in", -1))
        self.assertEqual(faults, ["La voz 1 no lleva lo que toca en 0:15."])

    def test_a_split_shorter_than_a_frame_holds_the_last_picture(self):
        """La cámara 2 cambia de archivo en 40,007 s con menos de un fotograma sin grabar y un corte que acaba ahí."""
        info = split_episode("25", gap=.0399)
        for cut in (39.9, 40.007, 40.02, 40.046):
            with self.subTest(cut):
                self.assertEqual(self.audit(info, cuts=[(30.0, cut)], shots=[]), [])

    def test_the_clock_of_the_sequence(self):
        """A 30 en vez de a 29,97 dura lo mismo en fotogramas, y a la hora se ha ido más de tres segundos."""
        def clock(root):
            for tag in root.iter("ntsc"):
                tag.text = "FALSE"

        info = split_episode("30000/1001")
        self.assertEqual(self.audit(info, cuts=[(10, 12)], shots=[]), [])
        self.assertEqual(self.audit(info, cuts=[(10, 12)], shots=[], damage=clock),
                         ["Va a 30,00 fotogramas por segundo y debía ir a 29,97."])
        info["video"]["fps"], info["frame_rate"] = 29.98, None  # Un reloj algo irregular es el de siempre.
        self.assertEqual(self.audit(info, cuts=[(10, 12)], shots=[]), [])

    def test_damaged_files(self):
        def missing(root):
            lane = tracks(root, "audio")[1]
            lane.remove(lane.findall("clipitem")[1])

        def shifted(root):
            clip = tracks(root, "audio")[0].findall("clipitem")[1]
            for tag in ("in", "out"):
                clip.find(tag).text = str(int(clip.findtext(tag)) - 4)

        def late(root):
            clip = tracks(root, "audio")[0].findall("clipitem")[1]
            for tag in ("start", "end"):
                clip.find(tag).text = str(int(clip.findtext(tag)) + 5)

        def swapped(root):
            first, second = (lane.findall("clipitem") for lane in tracks(root, "audio"))
            for a, b in zip(first, second):
                x, y = a.find("file"), b.find("file")
                a.remove(x), b.remove(y), a.append(y), b.append(x)

        def muted(root):
            turn(tracks(root, "audio")[0].findall("clipitem"), "FALSE")

        def muted_lane(root):
            tracks(root, "audio")[0].find("enabled").text = "FALSE"

        def lane_gone(root):
            root.find(".//sequence/media/audio").remove(tracks(root, "audio")[1])

        def shorter(root):
            root.find(".//sequence/duration").text = "100"

        def both(root):
            turn(tracks(root, "video")[1].findall("clipitem"), "TRUE")

        def none(root):
            for lane in tracks(root, "video"):
                turn(lane.findall("clipitem"), "FALSE")

        def other(root):
            for clips in (lane.findall("clipitem") for lane in tracks(root, "video")):
                for clip in clips:
                    turn([clip], "FALSE" if clip.findtext("enabled") == "TRUE" else "TRUE")

        for change, text in ((missing, "A la voz 2 le falta un trozo"), (shifted, "La voz 1 no lleva lo que toca"),
                             (late, "La voz 1 no lleva lo que toca"), (swapped, "La voz 1 no lleva lo que toca"),
                             (muted, "A la voz 1 le falta un trozo"), (muted_lane, "A la voz 1 le falta un trozo"),
                             (lane_gone, "Pistas de voz: hay 1 y debía haber 2"), (shorter, "y debía durar 3606,11 s"),
                             (both, "Se ven dos cámaras a la vez"), (none, "No se ve ninguna cámara"),
                             (other, "No se ve la cámara elegida")):
            with self.subTest(change.__name__):
                faults = self.audit(damage=change)
                self.assertTrue(any(text in f for f in faults), faults)

    def test_damage_just_over_each_margin(self):
        """Con cortes en fotogramas exactos no hay redondeo, así que cada daño es justo el que se escribe."""
        info, cuts = split_episode(), [(10, 12), (30, 33)]
        shots = [Shot(0, 20, 0, "voice"), Shot(20, 90, 1, "voice")]  # El cambio cae en 0:18 del programa.
        self.assertEqual(self.audit(info, cuts=cuts, shots=shots), [])
        wrong, hole = "La voz 1 no lleva lo que toca en 0:10.", "A la voz 1 le falta un trozo en "

        def lap(voice, camera, root):  # El clip está dentro de su margen y aun así pisa al anterior.
            nudge(voice[1], "start in", -1)

        def both(voice, camera, root):
            nudge(camera[1], "end out", 1)
            nudge(camera[2], "start in", 1)

        def dark(voice, camera, root):
            nudge(camera[1], "end out", -3)
            nudge(camera[2], "start in", -3)

        def twice(kind):
            return lambda voice, camera, root: root.find(f".//media/{kind}").append(copy.deepcopy(tracks(root, kind)[0]))

        for name, change, fault in (
                ("entrada", lambda voice, camera, root: nudge(voice[1], "in out", 2), wrong),
                ("salida", lambda voice, camera, root: nudge(voice[1], "out", 2), wrong),
                ("deriva", lambda voice, camera, root: retime(voice[1], 3), wrong),
                ("otra pista del archivo", lambda voice, camera, root: nudge(voice[1], "sourcetrack/trackindex", 1), wrong),
                ("solape", lap, "La voz 1 no lleva lo que toca en 0:09."),
                ("hueco", lambda voice, camera, root: nudge(voice[1], "start in", 2), hole + "0:10."),
                ("hueco al final", lambda voice, camera, root: nudge(voice[2], "end out", -2), hole + "1:24."),
                ("duración", lambda voice, camera, root: nudge(root.find("sequence"), "duration", 2),
                 "Dura 85,08 s y debía durar 85,00 s."),
                ("una voz de más", twice("audio"), "Pistas de voz: hay 3 y debía haber 2."),
                ("una cámara de más", twice("video"), "Pistas de cámara: hay 4 y debía haber 3."),
                ("dos cámaras", both, "Se ven dos cámaras a la vez en 0:18."),
                ("negro", dark, "No se ve ninguna cámara en 0:17.")):
            def damage(root, change=change):
                voice, camera = (tracks(root, kind)[0].findall("clipitem") for kind in ("audio", "video"))
                change(voice, camera, root)

            with self.subTest(name):
                self.assertEqual(self.audit(info, cuts=cuts, shots=shots, damage=damage), [fault])

    def test_a_camera_has_a_second_to_come_back_after_a_change_of_file(self):
        """La cámara 2 cambia de archivo en 0:40 y es la elegida. El XML enseña otra hasta que vuelve."""
        info, chosen = split_episode(), [Shot(0, 20, 0, "voice"), Shot(20, 90, 1, "voice")]
        for back, faults in ((41.0, []), (41.25, ["No se ve la cámara elegida en 0:41."])):
            drawn = [Shot(0, 20, 0, "voice"), Shot(20, 40, 1, "voice"), Shot(40, back, 0, "voice"), Shot(back, 90, 1, "voice")]
            xml.write(self.path, info, shots=drawn)
            self.assertEqual(audit.episode(self.path, info, [], chosen), faults, back)
        # Empezar a grabar no es cambiar de archivo: la cámara 3 lo hace en 0:05 y se tiene que ver ya.
        xml.write(self.path, info, shots=[Shot(0, 90, 0, "voice")])
        chosen = [Shot(0, 5.1, 0, "voice"), Shot(5.1, 5.9, 2, "voice"), Shot(5.9, 90, 0, "voice")]
        self.assertEqual(audit.episode(self.path, info, [], chosen), ["No se ve la cámara elegida en 0:05."])

    def test_black_is_a_fault_even_next_to_a_change_of_file(self):
        """La cámara 2 cambia de archivo en 0:40. Ese segundo perdona qué cámara se ve, no que no se vea ninguna."""
        info = split_episode()
        shots = [Shot(0, 40.3, 0, "voice"), Shot(40.3, 40.9, 1, "voice"), Shot(40.9, 90, 0, "voice")]
        self.assertEqual(self.audit(info, cuts=[], shots=shots), [])

        def dark(root):
            clips = [c for c in tracks(root, "video")[1].findall("clipitem") if c.findtext("enabled") == "TRUE"]
            self.assertEqual(len(clips), 1)
            turn(clips, "FALSE")

        self.assertEqual(self.audit(info, cuts=[], shots=shots, damage=dark), ["No se ve ninguna cámara en 0:40."])

    def test_cuts_and_shots_that_are_not_the_approved_ones(self):
        self.assertTrue(any(f.startswith("Dura ") for f in self.audit(written=CUTS[:2])))
        same_length = [(10, 202.2), *CUTS[1:]]  # Dura lo mismo y enseña otra cosa.
        faults = self.audit(written=same_length)
        self.assertFalse(any(f.startswith("Dura ") for f in faults))
        self.assertTrue(any("no lleva lo que toca" in f for f in faults), faults)
        xml.write(self.path, self.info, cuts=disabled(*CUTS))
        self.assertTrue(any("cámara elegida" in f for f in audit.episode(self.path, self.info, CUTS, SHOTS)))
        xml.write(self.path, self.info, cuts=disabled(*CUTS), shots=SHOTS)
        self.assertTrue(any("cámara elegida" in f for f in audit.episode(self.path, self.info, CUTS, [])))

    def test_a_file_that_cannot_be_read(self):
        self.assertEqual(len(audit.episode(self.path, self.info, CUTS, SHOTS)), 1)  # No existe.
        xml.write(self.path, self.info, cuts=disabled(*CUTS), shots=SHOTS)
        text = self.path.read_text(encoding="utf-8")
        for bad in ("", text[:len(text) // 2], "<xmeml/>", text.replace("<start>", "<start>x", 1),
                    re.sub(r"<timebase>\d+<", "<timebase>0<", text)):
            self.assertNotEqual(bad, text)
            self.path.write_text(bad, encoding="utf-8")
            self.assertEqual(len(audit.episode(self.path, self.info, CUTS, SHOTS)), 1)

    def test_faults_never_name_the_episode(self):
        def both(root):
            turn(tracks(root, "video")[1].findall("clipitem"), "TRUE")

        faults = " ".join(self.audit(damage=both, written=CUTS[:1]))
        for row in self.info["sequence"]["tracks"]:
            self.assertNotIn(Path(row["path"]).name, faults)
        self.assertNotIn(self.path.stem, faults)


class ShortsTests(AuditCase):
    def write(self, pieces=None, *, vertical=True, shots=SHOTS, info=None, cameras=None):
        info, sequences = info or self.info, []
        for name, spans in (pieces or PIECES).items():
            document = montage.new_document({}, info["duracion"])
            for (a, b, *_), own in zip(spans, cameras or [None] * len(spans)):
                document, _ = montage.add_clip(document, a, b, camera=own)
            sequences.append({"name": name, "document": document, "shots": shots, "marks": ()})
        xml.write_many(self.path, info, sequences, vertical=vertical)

    def audit(self, pieces=None, *, vertical=True, shots=SHOTS, info=None, cameras=None):
        rows = [{"name": name, "pieces": spans, "cameras": cameras or [None] * len(spans), "shots": [s[:3] for s in shots]}
                for name, spans in (pieces or PIECES).items()]
        return audit.shorts(self.path, info or self.info, rows, vertical)

    def test_good_exports(self):
        for vertical in (True, False):
            for shots in (SHOTS, ()):
                self.write(vertical=vertical, shots=shots)
                self.assertEqual(self.audit(vertical=vertical, shots=shots), [], (vertical, bool(shots)))

    def test_wrong_number_or_names(self):
        self.write({"01 El faro": PIECES["01 El faro"]})
        self.assertEqual(self.audit(), ["Shorts que faltan: 1."])
        self.write({**PIECES, "03 Otro": [(0.0, 9.0)]})
        self.assertEqual(self.audit(), ["Shorts que sobran: 1."])

    def test_pieces_in_another_order(self):
        self.write({**PIECES, "01 El faro": PIECES["01 El faro"][::-1]})
        faults = self.audit()
        self.assertTrue(faults and all(f.startswith("Secuencia 1: ") for f in faults), faults)
        self.assertTrue(any("no lleva lo que toca" in f for f in faults), faults)

    def test_wrong_format(self):
        self.write(vertical=False)
        self.assertEqual(self.audit(), [f"Secuencia {n}: El formato es de 1920 × 1080 y debía ser de 1080 × 1920."
                                        for n in (1, 2)])
        self.write(vertical=True)
        self.assertEqual(len(self.audit(vertical=False)), 2)

    def test_a_picture_that_does_not_fill_the_frame(self):
        def small(root):
            for value in root.findall(".//parameter[parameterid='scale']/value"):
                value.text = "100"

        self.write()
        self.damage(small)
        self.assertTrue(all("La imagen no llena el cuadro" in f for f in self.audit()))
        self.assertEqual(len(self.audit()), 2)

    def test_a_picture_out_of_the_centre(self):
        self.write()
        self.damage(lambda root: setattr(root.find(".//parameter[parameterid='center']/value/horiz"), "text", "0.4"))
        self.assertEqual(self.audit(), ["Secuencia 1: La imagen no está en el centro en 0:00."])

    def test_one_camera_and_only_one(self):
        for value, text in (("TRUE", "Se ven dos cámaras a la vez"), ("FALSE", "No se ve ninguna cámara")):
            self.write()
            self.damage(lambda root, value=value: [turn(lane.findall("clipitem"), value) for lane in tracks(root, "video", 1)])
            self.assertTrue(any(f.startswith("Secuencia 2: " + text) for f in self.audit()), self.audit())

    def test_the_camera_is_the_one_of_the_shots_or_the_one_of_the_piece(self):
        wrong = ["No se ve la cámara elegida en 0:00."]
        story = {"01": [(1000.0, 1012.0), (310.0, 325.5)]}  # Los planos dan aquí la cámara 2.
        for shots in (SHOTS, ()):
            usual = 1 if shots else 0
            for drawn, asked, faults in (((None, None), (None, None), []), ((1 - usual, None), (1 - usual, None), []),
                                         ((None, None), (1 - usual, None), wrong), ((1 - usual, None), (None, None), wrong)):
                with self.subTest(shots=bool(shots), drawn=drawn, asked=asked):
                    self.write(story, shots=shots, cameras=drawn)
                    self.assertEqual(self.audit(story, shots=shots, cameras=asked), ["Secuencia 1: " + f for f in faults])

    def test_what_is_left_of_a_shot_at_the_edge_of_a_piece(self):
        """Menos de 0,6 s sería un destello y se lo queda el plano de al lado. Con más, o si el tramo entero cabe en
        el plano, se tiene que ver. Los planos cambian de cámara en 300 y en 1700."""
        for piece, wrong in (((299.5, 310.0), None), ((299.3, 310.0), 0), ((1690.0, 1700.5), None), ((1690.0, 1700.7), 10),
                             ((100.0, 100.5), 0)):
            with self.subTest(piece):
                self.write({"01": [piece]})
                self.assertEqual(self.audit({"01": [piece]}), [])
                self.write({"01": [piece]}, shots=[Shot(0, 4000, 1, "voice")])
                self.assertEqual(self.audit({"01": [piece]}), [] if wrong is None else
                                 [f"Secuencia 1: No se ve la cámara elegida en 0:{wrong:02d}."])

    def test_black_with_another_camera_filming(self):
        """La cámara de la secuencia no grabó este trozo. Sin director se queda en negro; con él, nunca."""
        info, piece, black = split_episode(), {"01": [(26.0, 40.0)]}, "Secuencia 1: No se ve ninguna cámara en 0:00."
        info["sequence"]["camera"] = 2
        self.write(piece, info=info, shots=())
        self.assertEqual(self.audit(piece, info=info, shots=()), [])
        for camera in (0, 2):  # Una que grabó y la que no.
            self.assertEqual(self.audit(piece, info=info, shots=[Shot(0, 90, camera, "voice")]), [black])
        for camera in (0, 2):
            shots = [Shot(0, 90, camera, "voice")]
            self.write(piece, info=info, shots=shots)
            self.assertEqual(self.audit(piece, info=info, shots=shots), [])

    def test_a_short_is_judged_like_the_episode_next_to_a_change_of_file(self):
        """La cámara 1 cambia de archivo en 0:40 con dos fotogramas de hueco y la elegida no graba. En cuanto vuelve
        es la única que hay, así que esperar un segundo dejaría la pantalla en negro."""
        def dark(root):
            clip = next(c for c in tracks(root, "video")[0].findall("clipitem") if int(c.findtext("in")) == 0)
            self.assertEqual(clip.findtext("enabled"), "TRUE")
            clip.find("enabled").text = "FALSE"

        info, piece = split_episode(gap=.08), {"01": [(30.0, 40.8)]}
        del info["videos"][0], info["sequence"]["tracks"][0]
        shots = [Shot(0, 35, 0, "voice"), Shot(35, 45, 1, "voice"), Shot(45, 90, 0, "voice")]
        xml.write(self.path, info, cuts=disabled((40.8, 90)), shots=shots)
        self.assertEqual(audit.episode(self.path, info, [(40.8, 90)], shots), [])
        self.damage(dark)
        self.assertEqual(audit.episode(self.path, info, [(40.8, 90)], shots), ["No se ve ninguna cámara en 0:40."])
        self.write(piece, info=info, shots=shots)
        self.assertEqual(self.audit(piece, info=info, shots=shots), [])
        self.damage(dark)
        self.assertEqual(self.audit(piece, info=info, shots=shots), ["Secuencia 1: No se ve ninguna cámara en 0:10."])


if __name__ == "__main__":
    unittest.main()
