"""Optional vMix companion. Monitor by default. No writes except an explicitly armed CutDirect."""

from __future__ import annotations

from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlencode, urlparse
import math
import queue
import threading
import time
import xml.etree.ElementTree as ET


@dataclass(frozen=True)
class Route:
    channel: int
    camera: int
    label: str


@dataclass(frozen=True)
class SharedShot:
    """Additional view of two or more microphones, identified by source channel."""

    camera: int
    channels: frozenset[int]


class Director:
    def __init__(self, routes, wide, confirm=0.48, hold=2.4, quiet=2.5, *, shared=()):
        if (
            not routes
            or any(min(r.channel, r.camera) < 1 for r in routes)
            or (wide is not None and wide < 1)
        ):
            raise ValueError("Usa números de entrada desde 1.")
        self.primary = {r.channel: r.camera for r in routes}
        if len(self.primary) != len(routes):
            raise ValueError("No repitas canales de micrófono.")
        if not (0.15 <= confirm <= 5 and 0.4 <= hold <= 30 and 0.5 <= quiet <= 30):
            raise ValueError("Comprueba los tiempos de confirmación, plano mínimo y silencio.")
        self.cameras = set(self.primary.values())
        if wide is not None:
            self.cameras.add(wide)
        self.shared = tuple(shared)
        for shot in self.shared:
            if shot.camera == wide:
                raise ValueError(
                    f"V{wide} también figura como general. Usa otra entrada para el general o déjalo vacío."
                )
            if shot.camera < 1 or shot.camera in self.cameras:
                raise ValueError(f"Revisa V{shot.camera}. Cada plano compartido necesita una entrada propia.")
            if len(shot.channels) < 2 or not shot.channels <= self.primary.keys():
                raise ValueError(f"Selecciona al menos dos micros válidos para V{shot.camera}.")
            self.cameras.add(shot.camera)
        self.routes, self.wide = routes, wide
        self.confirm, self.hold, self.quiet = confirm, hold, quiet
        self.live = self.pending = None
        self.since = 0.0
        self.last = -math.inf
        self.spoke = [-math.inf] * len(routes)
        self.started = False

    def _target(self, channels):
        """Prefer the tightest view covering everyone. Break ties by continuity, then list order."""
        if not channels:
            return self.wide, False
        cameras = {self.primary[ch] for ch in channels}
        if len(cameras) == 1:
            return next(iter(cameras)), False
        best = min(
            (s for s in self.shared if channels <= s.channels),
            key=lambda s: (len(s.channels), s.camera != self.live),
            default=None,
        )
        return (best.camera if best else self.wide), True

    def step(self, now, active):
        if len(active) != len(self.routes):
            raise ValueError("Faltan canales.")
        for i, on in enumerate(active):
            if on:
                self.spoke[i] = now
        recent = {r.channel for i, r in enumerate(self.routes) if now - self.spoke[i] < 0.16}
        if recent:
            self.started = True
        target, overlap = self._target(recent)
        delay = self.confirm if recent else self.quiet
        if overlap:
            delay = max(0.72, self.confirm)
        state = (target, overlap, bool(recent))
        if state != self.pending:
            self.pending, self.since = state, now
        if (
            self.started
            and target is not None
            and target != self.live
            and now - self.since >= delay
            and now - self.last >= self.hold
        ):
            # Persistence bridges word gaps, but a finished reply must not trigger a new shot.
            if recent:
                current = {r.channel for r, on in zip(self.routes, active) if on}
                if not current or self._target(current) != (target, overlap):
                    return None
            self.live, self.last = target, now
            return target
        return None


class VMix:
    def __init__(self, address):
        url = urlparse(address if "://" in address else "http://" + address)
        if (
            url.scheme != "http"
            or not url.hostname
            or url.username
            or url.password
            or url.path not in ("", "/", "/api", "/api/")
            or url.query
            or url.fragment
        ):
            raise ValueError("Usa el host de vMix y su puerto web, por ejemplo 127.0.0.1:8088.")
        self.host, self.port = url.hostname, url.port or 8088
        self.keys = {}
        self.expected = None

    def _request(self, query=None):
        conn = HTTPConnection(self.host, self.port, timeout=0.7)
        try:
            conn.request("GET", "/api/" + ("?" + urlencode(query) if query else ""))
            res = conn.getresponse()
            if res.status != 200:
                raise ValueError(f"vMix respondió HTTP {res.status}.")
            body = res.read(4 * 1024 * 1024)
            if len(body) >= 4 * 1024 * 1024:
                raise ValueError("Respuesta de vMix demasiado grande.")
            return body
        except (OSError, HTTPException) as error:
            raise ValueError("Sin conexión con vMix. Revisa la dirección, el puerto y que Web Controller esté "
                             "activado en ese PC.") from error
        finally:
            conn.close()

    def read(self):
        try:
            xml = ET.fromstring(self._request())
        except ET.ParseError:
            xml = None
        if xml is None or xml.tag != "vmix":
            raise ValueError("No se recibió el estado XML de vMix.")
        return {int(i.attrib["number"]): i.attrib for i in xml.findall("./inputs/input")}, int(
            xml.findtext("active", "0")
        )

    def arm(self, numbers):
        inputs, active = self.read()
        if not set(numbers) <= inputs.keys():
            raise ValueError("Falta una de las cámaras configuradas en vMix.")
        self.keys = {i: inputs[i].get("key") or str(i) for i in numbers}
        self.expected = active

    def cut(self, number, stop):
        if number not in self.keys:
            raise ValueError("Cámara no autorizada.")
        inputs, active = self.read()
        if self.expected != active or any(
            (inputs.get(n, {}).get("key") or str(n)) != k or n not in inputs for n, k in self.keys.items()
        ):
            raise ValueError("Cambio manual o de entradas en vMix. Control automático detenido.")
        if active != number and not stop.is_set():
            self._request({"Function": "CutDirect", "Input": self.keys[number]})
            self.expected = number


def meters(api, routes, stop, threshold=-38):
    """Fallback for a vMix PC that exposes per-input XML meters but no PCM device."""
    previous = None
    while not stop.is_set():
        data, _ = api.read()
        keys = [data.get(r.channel, {}).get("key") for r in routes]
        if previous and keys != previous:
            raise ValueError("Han cambiado los canales de vMix.")
        previous = keys
        levels = []
        for r in routes:
            raw = data.get(r.channel, {})
            if "meterF1" not in raw:
                raise ValueError(f"Sin medidor en la entrada {r.channel}. Elige una interfaz multicanal.")
            amp = max(float(raw["meterF1"]), float(raw.get("meterF2", 0)))
            if not math.isfinite(amp):
                raise ValueError("Medidor de vMix inválido.")
            levels.append(20 * math.log10(max(amp, 1e-6)))
        yield [v >= max(threshold, max(levels) - 7) for v in levels], levels
        stop.wait(0.08)


def device_frames(device, channels, stop):
    """One physical or aggregate device with a shared clock. No recorded audio is saved."""
    import numpy as np
    import sounddevice as sd
    from scipy.signal import butter, sosfilt
    from voice_focus import RATE, HOP

    info = sd.query_devices(device, kind="input")
    if max(channels) > info["max_input_channels"]:
        raise ValueError("Faltan canales en la interfaz. Revisa el dispositivo y la columna Canal.")
    rate = int(info["default_samplerate"])
    if rate not in (16000, 44100, 48000, 88200, 96000, 192000):
        raise ValueError("Configura la interfaz a 48 kHz para el análisis en directo.")
    blocksize = round(rate * HOP / RATE)
    # At 44.1 and 88.2 kHz the ratio is fractional. Carry the sample clock and
    # the filter state forward instead of rounding and drifting once per block.
    position = 0
    total = 0
    pending = np.empty((0, len(channels)), np.float32)
    previous = np.zeros((1, len(channels)), np.float32)
    sos = butter(8, 7200, fs=rate, output="sos")
    state = np.zeros((len(sos), 2, len(channels)))
    blocks = queue.Queue(maxsize=10)
    dropped = threading.Event()

    def capture(indata, frames, timing, status):
        if status or blocks.full():
            dropped.set()
            return
        blocks.put_nowait(indata[:, [c - 1 for c in channels]].copy())

    with sd.InputStream(
        device=device,
        samplerate=rate,
        channels=max(channels),
        dtype="float32",
        blocksize=blocksize,
        callback=capture,
    ):
        while not stop.is_set():
            if dropped.is_set():
                raise ValueError("La interfaz perdió audio. Control detenido para evitar cortes tardíos.")
            try:
                x = blocks.get(timeout=0.5)
            except queue.Empty:
                raise ValueError("No llegan muestras de audio.")
            if rate != RATE:
                x, state = sosfilt(sos, x, axis=0, zi=state)
            if rate % RATE:
                end = total + len(x)
                grid = np.arange(position, (end - 1) * RATE, rate, dtype=np.int64)
                position += len(grid) * rate
                ix, frac = np.divmod(grid - total * RATE, RATE)
                joined = np.concatenate((previous, x))
                previous = x[-1:].copy()
                x = joined[ix + 1] + (joined[ix + 2] - joined[ix + 1]) * (frac[:, None] / RATE)
                total = end
            else:
                x = x[:: rate // RATE]
            pending = np.concatenate((pending, x))
            while len(pending) >= HOP:
                yield np.ascontiguousarray(pending[:HOP].T, dtype=np.float32)
                pending = pending[HOP:]


def run(
    director, address, stop, notify, *, device=None, armed=False, model=None, examples=None, threshold=-38
):
    """device=None selects XML meters. Network traffic is isolated from PCM callbacks."""
    api = VMix(address)
    if stop.is_set():
        return
    if armed:
        api.arm(director.cameras)
        director.live = api.expected
    commands = queue.Queue(maxsize=1)
    errors = []

    def output():
        while not stop.is_set():
            try:
                cam = commands.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                api.cut(cam, stop)
            except Exception as err:
                errors.append(err)
                stop.set()

    sender = threading.Thread(target=output, daemon=True) if armed else None
    if device is None:
        stream = meters(api, director.routes, stop, threshold)
    else:
        from voice_focus import LiveDetector

        detector = LiveDetector(len(director.routes), model, examples)
        stream = (
            detector.step(frame)
            for frame in device_frames(device, [r.channel for r in director.routes], stop)
        )
    if sender:
        sender.start()
    try:
        last = 0.0
        for active, level in stream:
            if stop.is_set():
                break
            now = time.monotonic()
            switch = director.step(now, active)
            if switch and armed:
                if commands.full():
                    raise ValueError("vMix tarda demasiado en responder. Control detenido.")
                commands.put_nowait(switch)
            if switch or now - last > 0.12:
                last = now
                notify(director.live, active, level, switch)
    finally:
        stop.set()
        stream.close()
        if sender:
            sender.join(timeout=1.6)
    if errors:
        raise errors[0]
