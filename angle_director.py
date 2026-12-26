"""Automatic camera director: one camera for every instant, chosen with the whole episode in view.

Rhythm is what the viewer perceives, so everything is measured on the program: the kept stretches
end to end. The episode is divided into steps where nothing changes (who speaks, what has picture,
what was fixed by hand). Hard rules say which cameras may appear in each step. Among those, dynamic
programming finds the sequence of shots with the lowest total cost. Costs are in seconds of one
speaker off screen, so a change is worth it when it shows more than it interrupts."""

from __future__ import annotations

from math import inf
from typing import NamedTuple

from editorial_angles import Shot


class Pace(NamedTuple):
    change: float  # Cost of changing camera.
    shortest: float  # s. Shots below this are a last resort.
    stale: float  # s. A shot this long asks for some variety.
    aside: float  # s. Usual length of a variety shot.


PACES = {
    "calm": Pace(2.0, 4.0, 60.0, 6.0),
    "balanced": Pace(1.2, 2.5, 40.0, 5.0),
    "lively": Pace(0.8, 1.6, 25.0, 4.0),
}
LOOSE = 0.8  # Limit of the cost per second of framing people who are not speaking. One of them costs half.
NEAR, TURN = 4.0, 2.0  # s. Whoever speaks `TURN` seconds within `NEAR` of now belongs to the conversation...
ENGAGED = 0.3  # ...and being in frame costs only this part. That is how an exchange finds the shared camera.
OVER = 1.4  # Weight of a voice left out of an overlap. One left out alone weighs 1.
FRESH = 0.05  # In an overlap, the voice that has just come in weighs a little more.
LINGER = 0.04  # In a pause, stay with who has spoken. The change then falls on the next voice.
PAUSE = 2.5  # s. From here on a silence is a rest and the widest camera suits it better.
REST = 0.3  # Cost per second of a narrower camera during a rest.
HIDDEN = 0.75  # A change on a cut costs less, because it hides the jump...
FLASH, DOUBLE = 0.3, 1.5  # ...and more this close to one (s), where the eye would see two jumps in a row.
BRIEF = 6.0  # Cost of a shot below the shortest.
LEAD = 0.2  # s. The picture arrives slightly before the voice.
CALM = 8.0  # s. With longer turns on average, a shared shot is not called an exchange.
TINY = 1e-6


def direct(activity, seen, kept, length, *, pace="balanced", variety=True, available=None, fixes=(), base=0):
    """[Shot] covering [0, length] without gaps. Two shots in a row never share the camera.

    activity: {voice: [(start, end)]}. seen: voices in frame, per camera. kept: what survives the cuts.
    available: [(start, end)] with picture, per camera. fixes: [(start, end, camera)] forced by hand.
    base: camera on screen when nobody is connected and there are only corrections."""
    if not seen or length <= 0:
        return []
    pace = PACES[pace]
    available = [[(0.0, length)]] * len(seen) if available is None else available
    program = _Program(activity, seen, kept, length, available, fixes, pace.shortest, base)
    if not program.steps:
        order = sorted(range(len(seen)), key=lambda c: (not available[c], not seen[c]))
        return [Shot(0.0, length, order[0], "hold")]
    runs = _plan(program, pace)
    if variety:
        runs = _vary(program, runs, pace)
    result, begin = [], 0.0
    for i, j, camera, aside in runs:
        source = 0.0
        if i:
            begin, source = _anticipate(program, i, camera, begin + pace.shortest)
            result[-1] = result[-1]._replace(t_fin=source)
        result.append(Shot(source, length, camera, "variety" if aside else _reason(program, i, j, camera)))
    return result


# ---- program ----
def _clean(rows, length, digits=None):
    """Sorted, inside the episode and joined when they touch."""
    result = []
    for a, b in sorted(rows):
        if digits is not None:
            a, b = round(a, digits), round(b, digits)
        a, b = max(0.0, a), min(length, b)
        if b <= a:
            continue
        if result and a <= result[-1][1]:
            result[-1] = (result[-1][0], max(b, result[-1][1]))
        else:
            result.append((a, b))
    return result


def _where(marks, rows):
    """Index of the row that contains each mark, or None. Both sorted, rows without overlaps."""
    result, k = [], 0
    for mark in marks:
        while k < len(rows) and rows[k][1] <= mark:
            k += 1
        result.append(k if k < len(rows) and rows[k][0] <= mark else None)
    return result


class _Program:
    """Parallel lists with one entry per step. Voices are bits, so a set of people is an integer."""

    def __init__(self, activity, seen, kept, length, available, fixes, shortest, base):
        self.base = base
        # A voice that no camera shows cannot favour any of them, so it is ignored.
        bits = {voice: 1 << i for i, voice in enumerate(sorted({v for view in seen for v in view}))}
        self.views = [sum(bits[v] for v in view) for view in seen]
        self.everyone = (1 << len(bits)) - 1
        self.widest = max(v.bit_count() for v in self.views)
        self.voiced = sum(1 << c for c, view in enumerate(self.views) if view)
        kept = _clean(kept, length)
        # Milliseconds, like cuts and fixes: otherwise two equal times would leave a sliver between them.
        voices = {bits[v]: _clean(rows, length, 3) for v, rows in activity.items() if v in bits}
        pictures = [_clean(rows, length, 3) for rows in available]
        fixes = [(max(0.0, a), min(length, b), c) for a, b, c in fixes if min(length, b) > max(0.0, a)]
        marks = {x for rows in (kept, *voices.values(), *pictures, fixes) for row in rows for x in row[:2]}
        # Inside a long phrase there is no other place to end the shot that covers a hole without a flash.
        marks |= {round(x + d, 3) for rows in pictures for row in rows for x in row for d in (-shortest, shortest)}
        marks = sorted(marks)
        stretch = _where(marks, kept)
        keep = [k for k, j in enumerate(stretch) if j is not None]
        self.steps = len(keep)

        def pick(rows):
            where = _where(marks, rows)
            return [where[k] for k in keep]

        self.source = [marks[k] for k in keep]
        self.time = [0.0]  # Program time where each step starts, and the end.
        for k in keep:
            self.time.append(self.time[-1] + marks[k + 1] - marks[k])
        self.cut = [a != b for a, b in zip([None, *(stretch[k] for k in keep)], (stretch[k] for k in keep))]
        self.fix = pick(fixes)
        self.talk, picture = [0] * self.steps, [0] * self.steps
        for bit, rows in voices.items():
            self.talk = [talk | bit if on is not None else talk for talk, on in zip(self.talk, pick(rows))]
        for c, rows in enumerate(pictures):
            picture = [mask | 1 << c if on is not None else mask for mask, on in zip(picture, pick(rows))]
        self._cameras(picture, [c for _, _, c in fixes])
        self._prices()
        self._costs()

    def _cameras(self, picture, fixed):
        """Who may appear: the fixed camera, or those with picture and voices, or any with picture."""
        everyone = (1 << len(self.views)) - 1
        # Without any picture there is nothing to change to: the camera on screen stays.
        self.blank = [not mask and fix is None for mask, fix in zip(picture, self.fix)]
        self.allowed = [1 << fixed[fix] if fix is not None else mask & self.voiced or mask or everyone
                        for mask, fix in zip(picture, self.fix)]
        self.picture = picture

    def _prices(self):
        """What a change is worth on each step, depending on the cut it falls on or next to."""
        self.price = [HIDDEN if cut else 1.0 for cut in self.cut]
        for i in range(1, self.steps):
            for near in (range(i - 1, 0, -1), range(i + 1, self.steps)) if self.cut[i] else ():
                for k in near:
                    if self.cut[k] or abs(self.time[k] - self.time[i]) >= FLASH:
                        break
                    self.price[k] = DOUBLE

    def _costs(self):
        """`total[i][c]`: cost of having shown camera `c` from the start to step `i`."""
        last = next((talk for talk in self.talk if talk), 0)
        since, known, total = {}, {}, [0.0] * len(self.views)
        idle = self._idle()
        self.total, i = [total], 0
        while i < self.steps:
            talk, j = self.talk[i], i + 1
            if talk:
                before = self.talk[i - 1] if i else 0
                since = {b: since.get(b, i) if before & b else i for b in _bits(talk)}
                last = talk
                key = talk, max(since, key=since.get)
                key += tuple(calm[i] for calm in idle)
            else:
                while j < self.steps and not self.talk[j]:
                    j += 1
                key = 0, last, self.time[j] - self.time[i] > PAUSE
            if key not in known:
                known[key] = self._rates(*key)
            for k in range(i, j):
                seconds = self.time[k + 1] - self.time[k]
                total = [t + rate * seconds for t, rate in zip(total, known[key])]
                self.total.append(total)
            i = j

    def _idle(self):
        """How far each voice is from the conversation at each step, from 1 to `ENGAGED` in quarters."""
        middle = [(a + b) / 2 for a, b in zip(self.time, self.time[1:])]
        first = _before(self.time, [t - NEAR for t in middle])
        after = _before(self.time, [t + NEAR for t in middle])
        result = []
        for bit in _bits(self.everyone):
            spoken = [0.0]
            for k, talk in enumerate(self.talk):
                spoken.append(spoken[-1] + (self.time[k + 1] - self.time[k] if talk & bit else 0.0))
            result.append([1 - (1 - ENGAGED) * round(4 * min(1.0, (spoken[b] - spoken[a]) / TURN)) / 4
                           for a, b in zip(first, after)])
        return result

    def _rates(self, talk, who, *more):
        """Cost per second of each camera. `who` is the newest voice, or the last ones in a silence.

        `more`: whether the silence is long, or how idle each voice is while others speak."""
        if not self.voiced:
            return [float(c != self.base) for c in range(len(self.views))]
        if not talk:
            return [LINGER * (not view & who) + REST * (more[0] and view.bit_count() < self.widest)
                    for view in self.views]
        rates, weight = [], OVER if talk & talk - 1 else 1.0
        for view in self.views:
            rate = weight * (talk & ~view).bit_count() + FRESH * (not view & who)
            if view & talk:
                others = sum(idle for idle, bit in zip(more, _bits(self.everyone)) if view & ~talk & bit)
                rate += LOOSE * others / (others + 1)
            rates.append(rate)
        return rates


def _before(times, marks):
    """For each mark, how many times are not later (minus one). Both sorted, so one pass is enough."""
    result, k = [], 0
    for mark in marks:
        while k + 1 < len(times) and times[k + 1] <= mark:
            k += 1
        result.append(k)
    return result


def _bits(mask):
    while mask:
        yield mask & -mask
        mask &= mask - 1


# ---- plan ----
def _plan(p, pace):
    """[(first step, last step, camera, False)] with the lowest cost.

    For each camera it keeps the best start among the shots that are already long enough (`old`) and
    among all of them (`new`), so the work grows with the steps and not with the pairs of steps."""
    cameras = range(len(p.views))
    old, old_at = [inf] * len(cameras), [0] * len(cameras)
    new, new_at = [inf] * len(cameras), [0] * len(cameras)
    since = [0] * len(cameras)  # First step from which the camera has always been allowed.
    opened, back, best = [], [None], []
    ripe = fix_start = 0
    for i in range(p.steps + 1):
        while p.time[ripe] <= p.time[i] - pace.shortest + TINY:
            for c in cameras:
                if ripe >= since[c] and opened[ripe][c] < old[c]:
                    old[c], old_at[c] = opened[ripe][c], ripe
            ripe += 1
        total, first, second = p.total[i], (0.0, None), (0.0, None)
        if i:
            first, second, starts = (inf, None), (inf, None), []
            fix_ends = p.fix[i - 1] is not None and (i == p.steps or p.fix[i] != p.fix[i - 1])
            for c in cameras:
                cost, at = old[c], old_at[c]
                if new[c] + BRIEF < cost:
                    cost, at = new[c] + BRIEF, new_at[c]
                # A correction by hand lasts what the user wants.
                if fix_ends and opened[fix_start][c] < cost and since[c] <= fix_start:
                    cost, at = opened[fix_start][c], fix_start
                starts.append(at)
                cost += total[c]
                if cost < first[0]:
                    first, second = (cost, c), first
                elif cost < second[0]:
                    second = cost, c
            back.append(starts)
        best.append((first[1], second[1]))
        if i == p.steps:
            break
        if p.fix[i] is not None and (not i or p.fix[i] != p.fix[i - 1]):
            fix_start = i
        price = 0.0 if not i else inf if p.blank[i] else pace.change * p.price[i]
        row = []
        for c in cameras:
            if not p.allowed[i] >> c & 1:
                old[c] = new[c] = inf
                since[c] = i + 1
                row.append(inf)
                continue
            row.append((second if first[1] == c else first)[0] + price - total[c])
            if row[c] < new[c]:
                new[c], new_at[c] = row[c], i
        opened.append(row)
    runs, j, camera = [], p.steps, best[-1][0]
    while j:
        i = back[j][camera]
        runs.append((i, j, camera, False))
        j, camera = i, best[i][best[i][0] == camera]
    return runs[::-1]


# ---- finish ----
def _vary(p, runs, pace):
    """Break up very long shots with a few seconds of another camera that also shows who is speaking."""
    def edge(k):
        """A cut, a pause or a complete change of voices: never in the middle of a phrase or next to a cut."""
        return p.cut[k] or (not p.talk[k - 1] & p.talk[k] and p.price[k] < DOUBLE)

    result, used = [], {}
    for i, j, camera, _ in runs:
        begin = i
        while p.time[j] - p.time[begin] >= pace.stale:
            found = _aside(p, begin, j, camera, pace, edge, used)
            if not found:
                break
            a, b, other = found
            result += [(begin, a, camera, False), (a, b, other, True)]
            used[camera], used[other] = p.time[a], p.time[b]
            begin = b
        result.append((begin, j, camera, False))
        used[camera] = p.time[j]
    return result


def _aside(p, i, j, camera, pace, edge, used):
    """(start, end, camera) of the best variety shot inside a long one, or None."""
    # In the middle, or at a regular distance when the shot is long enough for several.
    ideal = p.time[i] + min(pace.stale * 0.8, (p.time[j] - p.time[i] - pace.aside) / 2)
    least, most = max(pace.shortest, pace.aside * 0.6), pace.aside * 1.6
    margin = max(pace.shortest, pace.stale * 0.2)
    best, found = inf, None
    for a in range(i + 1, j):
        start = p.time[a]
        if start - ideal >= best or p.time[j] - start < least + margin:
            break
        if start - p.time[i] < pace.stale * 0.4 or not edge(a) or not (p.talk[a] or p.cut[a]):
            continue
        talk, free = 0, ~(1 << camera)
        for b in range(a + 1, j):
            free &= p.allowed[b - 1] if p.fix[b - 1] is None and not p.blank[b - 1] else 0
            talk |= p.talk[b - 1]
            seconds = p.time[b] - start
            if not free or seconds > most or p.time[j] - p.time[b] < margin:
                break
            if seconds < least or not talk or not edge(b):
                continue
            others = [c for c, view in enumerate(p.views) if free >> c & 1 and not talk & ~view]
            score = abs(start - ideal) + 2 * abs(seconds - pace.aside) + (0 if p.cut[a] else 4) + (not p.talk[b])
            if others and score < best:
                best = score
                found = a, b, min(others, key=lambda c: (used.get(c, -1.0), p.views[c].bit_count(), c))
    return found


def _anticipate(p, i, camera, earliest):
    """(program time, source time) of the change on step `i`, brought forward into the pause before a voice."""
    now = p.time[i]
    if p.cut[i] or p.talk[i - 1] or not p.talk[i] or p.fix[i] is not None:
        return now, p.source[i]
    limit = i  # As far back as the camera can go without crossing a cut, a fix or a hole.
    while (limit and not p.talk[limit - 1] and not p.cut[limit] and p.fix[limit - 1] is None
           and p.picture[limit - 1] >> camera & 1):
        limit -= 1
    quiet = i
    while quiet and not p.talk[quiet - 1]:
        quiet -= 1
    moved = max(p.time[limit] + FLASH * p.cut[limit], now - LEAD, (now + p.time[quiet]) / 2, earliest)
    if moved >= now:
        return now, p.source[i]
    return moved, max(p.source[limit], round(p.source[i] - (now - moved), 3))


def _reason(p, i, j, camera):
    """What weighed most in the shot, for the interface to explain."""
    seconds = [b - a for a, b in zip(p.time[i:j], p.time[i + 1:j + 1])]

    def during(test):
        return sum(s for k, s in enumerate(seconds, i) if test(k))

    whole, view = p.time[j] - p.time[i], p.views[camera]
    if during(lambda k: p.fix[k] is not None) >= whole / 2:
        return "manual"
    if p.voiced.bit_count() < 2 and (view or not p.voiced):
        return "hold"
    speech = during(lambda k: p.talk[k])
    cost = [b - a if p.views[c] else inf for c, (a, b) in enumerate(zip(p.total[i], p.total[j]))]
    wanted = min(range(len(cost)), key=lambda c: (cost[c], c != camera))
    if not view or (cost[camera] - cost[wanted] > 0.05 * speech
                    and during(lambda k: not p.picture[k] >> wanted & 1) >= whole / 2):
        return "picture"
    if speech < 0.2 * whole and view.bit_count() == p.widest and any(0 < v.bit_count() < p.widest for v in p.views):
        return "quiet"
    voices = [during(lambda k, b=b: p.talk[k] & b) for b in _bits(view)]
    voices = [s for s in voices if s > max(0.4, 0.1 * speech)]
    if not voices:
        return "hold"
    if len(voices) == 1:
        return "voice"
    if during(lambda k: (p.talk[k] & view).bit_count() > 1) >= 0.35 * speech:
        return "together"
    alone = [talk for talk in (p.talk[k] & view for k in range(i, j)) if talk.bit_count() == 1]
    turns = 1 + sum(a != b for a, b in zip(alone, alone[1:]))
    return "exchange" if speech < CALM * turns else "turns"
