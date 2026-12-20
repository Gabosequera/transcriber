"""Silent reverse shuttle. Decode short forward windows, then read them backwards."""

from __future__ import annotations

from collections import deque

import medios

FPS = 12
MAX_SIDE = 640


class ReversePreview:
    def __init__(self, start, now, speed):
        self.start = start
        self.now = now
        self.speed = speed
        self.frames = deque(maxlen=2 * FPS)
        self.stream = None
        self.path = None
        self.previous = None
        self.low = None
        self.shown = None

    def position(self, now, loop):
        t = self.start - (now - self.now) * self.speed
        if loop and loop[0] <= self.start <= loop[1] and t < loop[0]:
            t = loop[0] + (t - loop[0]) % (loop[1] - loop[0])
        return max(0.0, t)

    def close(self):
        if self.stream:
            self.stream.parar()
            self.stream = None
        self.frames.clear()
        self.low = self.previous = self.shown = None

    def _request(self, path, end, width, height):
        factor = min(1.0, MAX_SIDE / max(width, height))
        w, h = (max(2, int(side * factor) // 2 * 2) for side in (width, height))
        self.low = max(0, end - self.speed)
        self.stream = medios.VideoStream(
            path,
            self.low,
            w,
            h,
            fps=FPS / self.speed,
            dur=end - self.low,
            skip=medios.skip_para_rate(min(self.speed, 4)),
        )

    def frame(self, path, t, width, height):
        # An angle switch, source discontinuity or loop wrap invalidates both windows.
        period = self.speed / FPS
        if self.previous is not None and (
            path != self.path or t > self.previous + 0.001 or t < self.low
        ):
            self.close()
        self.previous, self.path = t, path
        if self.stream:
            while sample := self.stream.sacar():
                self.frames.append(sample)
            if self.stream.estado() in (
                medios.VideoStream.EOF,
                medios.VideoStream.FAILED,
            ):
                # The decoder may have published its last frame between the two checks.
                while sample := self.stream.sacar():
                    self.frames.append(sample)
                self.stream = None
        if self.low is None:
            self._request(path, t + period * 0.5, width, height)
        elif not self.stream and self.low > 0 and t - self.low < self.speed * 0.65:
            self._request(path, self.low, width, height)
        if self.frames:
            timestamp, image = min(self.frames, key=lambda frame: abs(frame[0] - t))
            if timestamp != self.shown and abs(timestamp - t) <= period * 1.5:
                self.shown = timestamp
                return image
        return None
