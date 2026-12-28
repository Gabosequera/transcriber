"""Live camera preferences. Keep speaker IDs stable when channels or labels change."""

from __future__ import annotations

from vmix_director import Director, Route, SharedShot


def microphones(cfg, names):
    """Also accept the original four mic0…mic3 fields."""
    if cfg.get("mics"):
        return cfg["mics"]
    rows = {}
    for i in range(4):
        key = f"mic{i}"
        name = names[i] if i < len(names) else ""
        rows[key] = dict(enabled=True, label=name or f"Mic {i + 1}", channel=str(i + 1),
                         camera=str(1 + i // 2))
        rows[key].update(cfg.get(key, {}))
    return rows


def add_mic(mics):
    i = max((int(k[3:]) for k in mics), default=-1) + 1
    used = {str(m["channel"]) for m in mics.values()}
    channel = next(n for n in range(1, len(used) + 2) if str(n) not in used)
    # Never guess a video input for a new microphone.
    mics[f"mic{i}"] = dict(enabled=True, label=f"Mic {i + 1}", channel=str(channel), camera="")


def remove_mic(mics, shared, key):
    del mics[key]
    for shot in shared:
        if key in shot["members"]:
            shot["members"].remove(key)


def _number(value, field):
    try:
        n = int(str(value).strip())
        if n > 0:
            return n
    except ValueError:
        pass
    raise ValueError(f"{field} · Usa un número de entrada desde 1.")


def decimal(value, field):
    try:
        return float(value)
    except ValueError:
        raise ValueError(f"{field} · Escribe un número.") from None


def make_director(cfg):
    mics = cfg["mics"]
    selected = {}
    for key, mic in mics.items():
        if mic["enabled"]:
            label = mic["label"]
            selected[key] = Route(
                _number(mic["channel"], f"{label} · Canal o entrada"),
                _number(mic["camera"], f"{label} · Cámara principal"),
                label,
            )
    if not selected:
        raise ValueError("Activa algún micrófono.")
    wide = _number(cfg["wide"], "Plano general") if cfg["wide"] else None
    shared = []
    for i, shot in enumerate(cfg["shared"], 1):
        camera = _number(shot["camera"], f"Plano compartido {i}")
        members = set(shot["members"])
        if len(members) < 2 or not members <= mics.keys():
            raise ValueError(f"Plano compartido V{camera} · Marca al menos dos personas.")
        # Disabling a mic is temporary. Keep the original members in preferences.
        enabled = members & selected.keys()
        if len(enabled) >= 2:
            shared.append(SharedShot(camera, frozenset(selected[k].channel for k in enabled)))
    director = Director(
        list(selected.values()), wide, decimal(cfg["confirm"], "Confirmar"), decimal(cfg["hold"], "Plano mín."),
        decimal(cfg["quiet"], "Silencio"), shared=shared,
    )
    return director, list(selected)


def summary(director):
    lines = [f"{r.label} · audio {r.channel} → V{r.camera}" for r in director.routes]
    for shot in director.shared:
        names = " + ".join(r.label for r in director.routes if r.channel in shot.channels)
        lines.append(f"{names} → V{shot.camera}")
    lines.append(f"General → V{director.wide}" if director.wide else "Sin general · mantener plano")
    return "\n".join(lines)
