"""Contratos de los paneles CEP Recortes de podcast y Shorts, en segundos de fuente."""

from __future__ import annotations

import math
from bisect import bisect_left
from pathlib import Path

from editorial_io import digest_json, finite_time
import editorial_trims as trims


# MMS puede estirar una palabra sobre el silencio de su micro, por ejemplo un «sí» de 17 s
# mientras habla la otra voz. Su inicio ordena la conversación, pero su final no es fiable.
MAX_WORD_SECONDS = 1.5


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
        doc = media_sequence.read(path)
        videos = [r for r in doc["tracks"] if r["kind"] == "video"]
        path = Path((videos[doc["camera"]] if videos else doc["tracks"][0])["path"])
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


def _phrase(rows):
    return " ".join(w["text"].strip() for w in rows)


def podcast(master, document, target, *, allow_empty=False):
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
        left = _phrase(left_rows) or "Inicio"
        right = _phrase(right_rows) or "Final"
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
    return _finish(dict(plan, target_seconds=target, cuts=cuts))


def captions(groups):
    """Genera bloques literales. El inicio del bloque siguiente retira el anterior."""
    cursor, blocks = 0.0, []
    for i, (part, rows) in enumerate(groups, 1):
        start = part["start"]
        block = None
        for row in rows:
            a, b, text = row["t_ini"], row["t_fin"], row["text"].strip()
            if b <= a or any(ch in text for ch in "<>\n\r") or not row.get("word_id"):
                raise ValueError("Palabra inválida para subtítulos. Revisa la alineación.")
            if block is None or (
                a >= block["source_end"]
                and (
                    len(block["words"]) >= 6
                    or a - block["source_end"] > 0.5
                    or block["text"].endswith((".", "?", "!", ","))
                    or len(block["text"]) + len(text) > 36
                    or row.get("speaker_id") != block["words"][-1]["speaker_id"]
                )
            ):
                block = dict(
                    segment_index=i,
                    source_start=a,
                    source_end=b,
                    start=cursor + (a - start),
                    words=[],
                    text="",
                )
                blocks.append(block)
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
            block["speech_end"] = cursor + (block["source_end"] - start)
        cursor += part["end"] - start
    if not blocks:
        raise ValueError("El short no contiene palabras alineadas.")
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
    source = WordIndex(words(master))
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
                hook_quote=_phrase(groups[0][1][:14]),
                segments=parts,
                captions=captions(groups),
            )
        )
    if len(clips) > 100 or not clips and not allow_empty:
        raise ValueError("Selecciona entre 1 y 100 shorts activos.")
    return _finish(dict(base, source_version="fuente", clips=clips, **limits))
