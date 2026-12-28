"""Contratos de los paneles CEP Recortes de podcast y Shorts, en segundos de fuente."""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from pathlib import Path

from editorial_io import digest_json, finite_time
import editorial_trims as trims


# MMS puede estirar una palabra sobre el silencio de su micro, por ejemplo un «sí» de 17 s
# mientras habla la otra voz. Su inicio ordena la conversación, pero su final no es fiable.
MAX_WORD_SECONDS = 1.5
VOICED = 0.8  # s. Lo que dura como mucho la voz de una palabra. El resto suele ser pausa.
MIN_WORD = 0.04  # s. El alineador deja palabras sin duración y un subtítulo ocupa al menos un fotograma.

LAP = 0.084  # s. Dos fotogramas a 23,976 por segundo, los más largos de los habituales. Ahí dentro siempre hay uno entero.

LINE = 36  # Letras de un bloque de subtítulos.
READ, PACE = 0.5, 30  # Un bloque se ve al menos medio segundo y no obliga a leer más de 30 letras por segundo.
STOPS = (".", "?", "!", "…")


def words(master):
    """Palabras en orden temporal. Los índices no dependen del final corregido."""
    from editorial_master import excluded_words
    excluded = excluded_words(master)
    refs = {
        wid: u["utterance_id"] for u in master["conversation"]["utterances"] for wid in u.get("word_ids", [])
    }
    rows = sorted(
        (
            {**w, "ref": refs.get(w["word_id"])}
            for t in master["tracks"].values()
            for w in t["words"]
            if w["text"].strip() and w["word_id"] not in excluded
        ),
        key=lambda w: (w["t_ini"], w["t_fin"]),
    )
    for w in rows:
        if w["t_fin"] - w["t_ini"] > MAX_WORD_SECONDS:
            w.update(t_fin=round(w["t_ini"] + MAX_WORD_SECONDS, 3), aligned_end=w["t_fin"])
    return rows


def _base(master, mode):
    path = Path(master["media"]["path"])
    if path.suffix.lower() == ".tseq":
        import media_sequence
        # Solo hace falta el nombre. Sin el disco de los originales, una propuesta de la IA vale igual.
        doc = media_sequence.read(path, offline=True)
        angles = media_sequence.cameras(doc["tracks"])
        path = Path(doc["tracks"][angles[doc["camera"]][0] if angles else 0]["path"])
    name = path.name
    duration = finite_time(master["media"]["duration"], name="Duración")
    if not name.strip() or len(name) > 500 or duration <= 0:
        raise ValueError("Identidad de medio inválida.")
    return dict(schema=f"podcast-{mode}/1", source_name=name, source_duration_seconds=duration)


def _finish(plan):
    plan["proposal_id"] = "transcriptor-" + digest_json(plan)[:18]
    return plan


def _text(value, limit=6000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Se necesita texto de 1 a {limit} caracteres.")
    return value.strip()


def _check(a, b, duration):
    if not 0 <= finite_time(a, name="Inicio") < finite_time(b, name="Fin") <= duration:
        raise ValueError("Rango fuera de la fuente.")


class WordIndex:
    """Look up words and simultaneous speech in temporal order, without full scans per cut."""

    def __init__(self, source):
        self.rows = source
        self.starts = [w["t_ini"] for w in source]
        self.groups = []
        current = None
        for row in source:
            if current is None or row["t_ini"] >= current[1]:
                current = [row["t_ini"], row["t_fin"]]
            else:
                current[1] = max(current[1], row["t_fin"])
            self.groups.append(current)

    def inside(self, a, b):
        lo = bisect_left(self.starts, a)
        hi = bisect_left(self.starts, b)
        return [w for w in self.rows[lo:hi] if w["t_fin"] <= b]

    def crosses(self, t):
        i = bisect_left(self.starts, t)
        return i > 0 and self.groups[i - 1][1] > t

    def borders(self, a, b):
        left = bisect_left(self.starts, a)
        right = bisect_left(self.starts, b)
        return self.rows[max(0, left - 10):left], self.rows[right:right + 10]


def inside(source, a, b):
    return [w for w in source if a <= w["t_ini"] and w["t_fin"] <= b]


def heard(index, pieces):
    """[palabras] de cada tramo (a, b, …), recortadas a lo que suena. Una partida cuenta si se oye la mayor parte."""
    groups, said = [], set()
    for a, b, *_ in pieces:
        rows = []
        for w in index.rows[bisect_left(index.starts, a - MAX_WORD_SECONDS):bisect_left(index.starts, b)]:
            text = " ".join(w["text"].translate({60: None, 62: None}).split())
            end = max(w["t_fin"], w["t_ini"] + MIN_WORD)
            start, stop, length = max(a, w["t_ini"]), min(b, end), end - w["t_ini"]
            # Con el arranque basta oír media palabra. Su final puede estar estirado sobre una pausa.
            enough = (stop - start >= min(length, VOICED) / 2 - 1e-9 if w["t_ini"] >= a
                      else stop - start > length / 2 and w.get("word_id") not in said)
            if text and stop > start and enough:
                rows.append({**w, "text": text, "t_ini": start, "t_fin": stop})
        said.update(w.get("word_id") for w in rows)
        groups.append(rows)
    return groups


def spoken(master):
    """`WordIndex` para subtitular: las palabras de cada micro en el orden en que se dijeron.

    El alineador pone alguna palabra antes que la anterior y deja otras estiradas desde mucho antes de sonar.
    Aquí se corrige su tiempo. `words` no cambia, porque sus índices son los de la IA y los borradores."""
    known, rows = {w["word_id"]: w for w in words(master)}, []
    for track in master["tracks"].values():
        said = [known[w["word_id"]] for w in track["words"] if w["word_id"] in known]
        for i, (w, after) in enumerate(zip(said, said[1:])):
            opens = (not i or said[i - 1]["text"].endswith(STOPS)) and not w["text"].endswith(STOPS)
            if opens and "aligned_end" in w and abs(after["t_ini"] - w["aligned_end"]) < 0.5:
                # Abre la frase que viene. Suena junto a ella y no al empezar el silencio.
                w.update(t_ini=round(w["aligned_end"] - VOICED / 2, 3), t_fin=w["aligned_end"])
        for i, (w, after) in enumerate(zip(said, said[1:])):
            if after["t_ini"] < w["t_ini"]:
                # Una de las dos está fuera de sitio: la que no encaja con la palabra de antes.
                if not i or said[i - 1]["t_ini"] <= after["t_ini"]:
                    w["t_ini"] = after["t_ini"]
                else:
                    after["t_ini"] = max(w["t_ini"], min(w["t_fin"], after["t_fin"]))
        for w, after in zip(said, said[1:]):
            w["t_fin"] = max(min(w["t_fin"], after["t_ini"]), round(w["t_ini"] + MIN_WORD, 3))
        rows += said
    return WordIndex(sorted(rows, key=lambda w: w["t_ini"]))


def whole(rows):
    """Las palabras como se escriben. Whisper da en varios trozos «2.400», «3,5 %» o una web, y aquí van juntos.

    Son para leer. Los cortes y la IA siguen usando `words`, donde cada trozo tiene su número y sus tiempos."""
    result, last = [], {}  # La última palabra de cada voz.
    for w in rows:
        voice, text = w.get("speaker_id") or w.get("track_id"), w["text"].strip()
        before = last.get(voice)
        # Las transcripciones de antes no dicen qué va pegado, pero tras una cifra no hay duda.
        if before and (w.get("glued") or before["text"][-1:].isdigit() and re.match(r"[.,:]\d|%", text)):
            before.update(text=before["text"] + text, t_fin=max(before["t_fin"], w["t_fin"]))
        else:
            last[voice] = dict(w, text=text)
            result.append(last[voice])
    return result


def phrase(rows):
    return " ".join(w["text"] for w in whole(rows))


def podcast(master, document, target, *, allow_empty=False):
    """Los recortes activos. Los de menos de dos fotogramas quedan fuera, porque por uno solo el panel rechaza el archivo."""
    plan = _base(master, "cuts")
    total = plan["source_duration_seconds"]
    target = finite_time(target, name="Objetivo")
    if not 0 < target <= total:
        raise ValueError("Indica una duración mínima mayor que cero y dentro del episodio.")
    spans = trims.enabled_intervals(document)
    if total - math.fsum(b - a for a, b in spans) < target - 1e-7:
        raise ValueError("Los recortes activos dejan el episodio por debajo del mínimo.")
    active = [c for c in document["cuts"] if c["enabled"]]
    if not active and not allow_empty:
        raise ValueError("No hay recortes activos para Premiere.")
    if len(active) > 1000:
        raise ValueError("El panel de Premiere admite hasta 1000 recortes.")
    source = WordIndex(words(master))
    starts = [a for a, _ in spans]

    def removed(w):
        i = bisect_left(starts, w["t_fin"])
        return i > 0 and spans[i - 1][1] > w["t_ini"]

    kept = WordIndex([w for w in source.rows if not removed(w)])
    cuts = []
    for c in active:
        a, b = c["t_ini"], c["t_fin"]
        _check(a, b, total)
        rows = source.inside(a, b)
        left_rows, right_rows = kept.borders(a, b)
        left = phrase(left_rows) or "Inicio"
        right = phrase(right_rows) or "Final"
        cuts.append(
            dict(
                id=c["cut_id"],
                start=a,
                end=b,
                title=_text(c.get("title") or c["cut_id"], 300),
                reason=_text(c["reason"] or "Recorte del timeline"),
                first_utterance_id=rows[0]["ref"] if rows else None,
                last_utterance_id=rows[-1]["ref"] if rows else None,
                junction_note=f"{left} → {right}",
                confidence=c.get("confidence"),
            )
        )
    _lap(cuts)
    # A uno corto pegado a otro ya lo cubre su vecino. Solo se pierde lo que quitaría uno suelto.
    cuts = [c for c in cuts if c["end"] - c["start"] >= LAP - 1e-9]
    if active and not cuts and not allow_empty:
        raise ValueError("Los recortes activos duran menos de dos fotogramas y el panel de Premiere no los admite.")
    return _finish(dict(plan, target_seconds=target, cuts=cuts))


def _lap(cuts):
    """Dos cortes pegados se pisan un poco. El panel los ajusta a fotogramas hacia dentro y entre ellos dejaría uno suelto."""
    last = None
    for cut in sorted(cuts, key=lambda c: (c["start"], c["end"])):
        if last and cut["start"] <= last["end"]:
            last["end"] = max(last["end"], min(cut["end"], round(cut["start"] + LAP, 3)))
        if last is None or cut["end"] > last["end"]:
            last = cut


def captions(groups):
    """Genera bloques literales, cada uno de una sola voz. El inicio del bloque siguiente retira el anterior."""
    cursor, blocks, limits = 0.0, [], []
    for i, (part, rows) in enumerate(groups, 1):
        own = {}  # El bloque abierto de cada voz. Si se pisan, cada una sigue en el suyo.
        mine = []
        for row in whole(rows):
            a, b, text = row["t_ini"], row["t_fin"], row["text"]
            if b <= a or any(ch in text for ch in "<>\n\r") or not row.get("word_id"):
                raise ValueError("Palabra inválida para subtítulos. Revisa la alineación.")
            voice = row.get("speaker_id") or row.get("track_id")
            block = own.get(voice)
            crossed = block is not None and block is not mine[-1]  # Otra voz ha entrado después.
            if block is None or (
                a >= block["source_end"]
                and (
                    a - block["source_end"] > (0.2 if crossed else 0.5)
                    or block["text"].endswith((*STOPS, ","))
                    or len(block["text"]) + len(text) > LINE
                    or len(block["words"]) >= 6 and not crossed
                )
            ):
                block = own[voice] = dict(segment_index=i, source_start=a, source_end=b, start=0.0, words=[], text="")
                mine.append(block)
            block["words"].append(
                dict(
                    word_id=row["word_id"],
                    speaker_id=row.get("speaker_id"),
                    track_id=row.get("track_id"),
                    start=a,
                    end=b,
                    text=text,
                )
            )
            block["text"] = (block["text"] + " " + text).strip()
            block["source_end"] = max(block["source_end"], b)
        blocks += _joined(mine, part["end"])
        limits.append((cursor, part))
        cursor += part["end"] - part["start"]
    if not blocks:
        raise ValueError("El short no contiene palabras alineadas.")
    times = _schedule(blocks, limits, cursor)
    for block, start, end in zip(blocks, times, times[1:]):
        origin, part = limits[block["segment_index"] - 1]
        _fit(block, round(part["start"] + start - origin, 3), min(part["end"], part["start"] + end - origin))
        block["start"] = origin + block["source_start"] - part["start"]
        block["speech_end"] = origin + block["source_end"] - part["start"]
    for i, block in enumerate(blocks):
        block["end"] = blocks[i + 1]["start"] if i + 1 < len(blocks) else cursor
    return dict(
        schema="shorts-captions/1",
        time_unit="seconds",
        timing="editorial",
        end_policy="next-block-start",
        style={"id": "vertical-center-white/1"},
        blocks=blocks,
    )


def _joined(blocks, end):
    """Un resto que se vería en un destello va con el bloque vecino de su voz, si cabe."""
    i = 0
    while i < len(blocks):
        block, until = blocks[i], blocks[i + 1]["source_start"] if i + 1 < len(blocks) else end
        if until - block["source_start"] < READ:
            voice = [b for b in blocks if b["words"][0]["track_id"] == block["words"][0]["track_id"]
                     and b["words"][0]["speaker_id"] == block["words"][0]["speaker_id"]]
            k = voice.index(block)
            pair = next((p for p in (voice[max(0, k - 1):k + 1], voice[k:k + 2]) if len(p) == 2
                         and p[1]["source_start"] - p[0]["source_end"] <= 0.5
                         and not any(p[0]["source_end"] <= (b["source_start"] + b["source_end"]) / 2 <= p[1]["source_start"]
                                     for b in blocks)  # Otra voz contestó en medio.
                         and len(p[0]["text"]) + len(p[1]["text"]) < LINE), None)
            if pair:
                first, second = pair
                first.update(words=first["words"] + second["words"], text=f"{first['text']} {second['text']}",
                             source_end=max(first["source_end"], second["source_end"]))
                blocks = [b for b in blocks if b is not second]
                i = 0
                continue
        i += 1
    return blocks


def _schedule(blocks, limits, total):
    """Cuándo aparece cada bloque en el short. Lo que se dice a la vez se lee seguido, sin salir de su tramo."""
    needs = [max(READ, len(b["text"]) / PACE) for b in blocks]
    bounds = [(origin, origin + part["end"] - part["start"] - MIN_WORD) for origin, part in
              (limits[b["segment_index"] - 1] for b in blocks)]
    voiced = [first + b["source_start"] - limits[b["segment_index"] - 1][1]["start"] for b, (first, _) in zip(blocks, bounds)]
    while True:
        times, free = [], 0.0
        for at, need, (_, last) in zip(voiced, needs, bounds):
            times.append(min(last, max(free, at)))
            free = times[-1] + need
        times.append(total)
        for i in reversed(range(len(blocks))):
            times[i] = max(bounds[i][0], min(times[i], times[i + 1] - needs[i]))
        short = next((i for i, need in enumerate(needs) if times[i + 1] - times[i] < need - 1e-6), None)
        if short is None or needs[short] < 0.01:
            return times
        # No caben con holgura. Ese bloque y los que van pegados a él se reparten lo que hay.
        while short < len(blocks) and times[short + 1] - times[short] < needs[short] + 1e-6:
            needs[short] *= 0.8
            short += 1


def _fit(block, start, end):
    """Las palabras de un bloque, dentro del rato en que se ve. Si sale tarde, todas se retrasan lo mismo."""
    count, low, late = len(block["words"]), start, max(0.0, start - block["words"][0]["start"])
    step = min(MIN_WORD, (end - start) / count)
    for i, word in enumerate(block["words"]):
        low = min(max(word["start"] + late, low), end - step * (count - i)) if i else start
        word.update(start=round(low, 3), end=round(min(end, max(word["end"] + late, low + step)), 3))
    block.update(source_start=start, source_end=max(w["end"] for w in block["words"]))


def ordered(item):
    # Los rangos del timeline están ordenados por fuente. 'order' viaja con cada borde.
    ranges = item["ranges"]
    return sorted(ranges, key=lambda r: r.get("order", 0))


def shorts(master, layer, limits, *, allow_empty=False):
    base = _base(master, "shorts")
    lo, hi, count = (limits[k] for k in ("min_clip_seconds", "max_clip_seconds", "minimum_clips"))
    if not (0 < lo <= hi and math.isfinite(hi) and type(count) is int and 1 <= count <= 100):
        raise ValueError("Comprueba la cantidad de shorts y sus duraciones.")
    clips, seen = [], set()
    source, said = WordIndex(words(master)), spoken(master)
    for item in layer["items"]:
        if item["state"] == "disabled":
            continue
        title = _text(item["label"], 300)
        parts, groups, normalized = [], [], []
        if not 1 <= len(item["ranges"]) <= 200:
            raise ValueError("Cada short requiere entre 1 y 200 fragmentos.")
        prev = 0
        for r in sorted(item["ranges"], key=lambda r: r["t_ini"]):
            a, b = r["t_ini"], r["t_fin"]
            _check(a, b, base["source_duration_seconds"])
            if a < prev:
                raise ValueError(f"Hay solapamientos en {title}.")
            prev = b
        for r in ordered(item):
            a, b = r["t_ini"], r["t_fin"]
            if source.crosses(a) or source.crosses(b):
                raise ValueError(f"Un borde de «{title}» corta una palabra. Ajusta el tramo.")
            rows = source.inside(a, b)
            if not rows:
                raise ValueError(f"Un tramo de «{title}» no contiene palabras.")
            part = dict(
                start=a,
                end=b,
                role=r.get("role", "Fragmento"),
                first_utterance_id=rows[0]["ref"],
                last_utterance_id=rows[-1]["ref"],
                speaker_ids=sorted({w["speaker_id"] for w in rows if w.get("speaker_id")}),
            )
            parts.append(part)
            groups.append((part, rows))
            if normalized and normalized[-1][1] == a:
                normalized[-1] = (normalized[-1][0], b)
            else:
                normalized.append((a, b))
        key = tuple(normalized)
        if key in seen:
            raise ValueError("Hay dos shorts con el mismo montaje.")
        seen.add(key)
        length = math.fsum(b - a for a, b in key)
        if not lo - 1e-7 <= length <= hi + 1e-7:
            raise ValueError(f"«{title}» dura {length:.2f} s. El intervalo es {lo}–{hi} s.")
        reorder = item.get("reorder_reason") or None
        if key != tuple(sorted(key)):
            _text(reorder)
        clips.append(
            dict(
                id=item["item_id"],
                revision="v" + str(layer.get("revision", 1)),
                title=title,
                reason=item.get("comment", ""),
                reorder_reason=reorder,
                hook_quote=phrase(groups[0][1][:14]),
                segments=parts,
                captions=captions([(part, rows) for part, rows in zip(parts, heard(said, [
                    (p["start"], p["end"]) for p in parts]))]),
            )
        )
    if len(clips) > 100 or not clips and not allow_empty:
        raise ValueError("Selecciona entre 1 y 100 shorts activos.")
    return _finish(dict(base, source_version="fuente", clips=clips, **limits))


def short_captions(master, short, program, *, index=None):
    """Subtítulos de un short sobre lo que suena de verdad, con cada palabra también en segundos del short.

    `index` es `spoken(master)`, para no repetirlo en cada short."""
    import editorial_shorts

    pieces = editorial_shorts.resolve(short, program)
    if not pieces:
        raise ValueError(f"«{short['title']}» ya no está en el episodio. Desactívalo o deshaz el corte.")
    segments, cursor = [], 0.0
    for a, b, role in pieces:
        segments.append(dict(start=round(cursor, 3), end=round(cursor + b - a, 3),
                             source_start=a, source_end=b, role=role))
        cursor += b - a
    groups = heard(index or spoken(master), pieces)
    if any(groups):
        result = captions([(dict(start=a, end=b), rows) for (a, b, _), rows in zip(pieces, groups)])
    else:
        # Un short puede quedarse en una risa. No hay nada que subtitular y el resto se exporta igual.
        result = dict(schema="shorts-captions/1", time_unit="seconds", timing="editorial",
                      end_policy="next-block-start", style={"id": "vertical-center-white/1"}, blocks=[])
    for block in result["blocks"]:
        segment = segments[block["segment_index"] - 1]
        for word in block["words"]:
            for key in ("start", "end"):
                word["short_" + key] = round(segment["start"] + word[key] - segment["source_start"], 3)
    return dict(result, short_id=short["short_id"], title=short["title"],
                duration_seconds=round(cursor, 3), segments=segments)


def shorts_from(master, document):
    """Los shorts activos para el panel. Lo ajustado a mano manda sobre los límites con los que se buscaron."""
    base = _base(master, "shorts")
    index, clips, seen, lengths = spoken(master), [], {}, []
    for short in document["shorts"]:
        if short["state"] == "disabled":
            continue
        title = _text(short["title"], 300)
        caption = short_captions(master, short, document["program"], index=index)
        parts = []
        for segment, rows in zip(caption["segments"], heard(index, [
                (s["source_start"], s["source_end"]) for s in caption["segments"]])):
            _check(segment["source_start"], segment["source_end"], base["source_duration_seconds"])
            parts.append(dict(
                start=segment["source_start"], end=segment["source_end"], role=segment["role"],
                first_utterance_id=rows[0].get("ref") if rows else None,
                last_utterance_id=rows[-1].get("ref") if rows else None,
                speaker_ids=sorted({w["speaker_id"] for w in rows if w.get("speaker_id")})))
        spans = [(p["start"], p["end"]) for p in parts]
        if len(spans) > 200:
            raise ValueError(f"«{title}» tiene {len(spans)} tramos y el panel admite 200.")
        if any(b > c for (_, b), (c, _) in zip(sorted(spans), sorted(spans)[1:])):
            raise ValueError(f"«{title}» repite un fragmento y el panel no lo admite. Quita la repetición o usa el XML.")
        key = tuple(trims.merge_intervals(spans)) if spans == sorted(spans) else tuple(spans)
        if key in seen:
            raise ValueError(f"«{title}» y «{seen[key]}» son el mismo montaje. Desactiva uno.")
        seen[key] = title
        lengths.append(caption["duration_seconds"])
        clips.append(dict(
            id=short["short_id"], revision="v" + str(document.get("revision") or 1), title=title,
            reason=short.get("reason") or "",
            reorder_reason=(short.get("reorder_reason") or "Orden elegido en el timeline.") if spans != sorted(spans) else None,
            hook_quote=" ".join([w["text"] for b in caption["blocks"] for w in b["words"]][:14]),
            segments=parts, captions=caption if caption["blocks"] else None))
    if not 1 <= len(clips) <= 100:
        raise ValueError("Selecciona entre 1 y 100 shorts activos.")
    limits = document["limits"]
    return _finish(dict(base, source_version="fuente", clips=clips, minimum_clips=limits["minimum"],
                        min_clip_seconds=min(limits["min_seconds"], *lengths),
                        max_clip_seconds=max(limits["max_seconds"], *lengths)))
