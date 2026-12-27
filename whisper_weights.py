"""Lee el model.bin de CTranslate2 (el que ya descarga faster-whisper) y da a cada peso su nombre de OpenAI."""
from __future__ import annotations

import struct

import numpy as np

DTYPES = {0: np.float32, 1: np.int8, 2: np.int16, 3: np.int32, 4: np.float16}


def read(path) -> dict[str, np.ndarray]:
    """Variables del archivo, sin copiarlas a memoria."""
    data = np.memmap(path, np.uint8, "r")
    pos = 0

    def take(fmt):
        nonlocal pos
        value, = struct.unpack_from(fmt, data, pos)
        pos += struct.calcsize(fmt)
        return value

    def text():
        nonlocal pos
        size = take("<H")
        value = bytes(data[pos:pos + size]).rstrip(b"\0").decode()
        pos += size
        return value

    version, spec = take("<I"), text()
    if version < 5 or spec != "WhisperSpec":
        raise ValueError(f"model.bin no es un Whisper conocido ({spec}, versión {version})")
    take("<I")                                     # revisión de la especificación
    out = {}
    for _ in range(take("<I")):
        name = text()
        shape = [take("<I") for _ in range(take("<B"))]
        kind, size = take("<B"), take("<I")
        if kind not in DTYPES:
            raise ValueError(f"model.bin usa un tipo de dato desconocido ({kind})")
        dtype = np.dtype(DTYPES[kind])
        out[name] = np.frombuffer(data, dtype, size // dtype.itemsize, pos).reshape(shape)
        pos += size
    for _ in range(take("<I")):
        alias = text()
        out[alias] = out[text()]
    if pos != len(data):
        raise ValueError("model.bin tiene datos sin leer")
    if out["decoder/embeddings/weight"].dtype.kind != "f":
        raise ValueError("model.bin está cuantizado")
    return out


def named(raw: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Los mismos pesos con los nombres de OpenAI y las formas de PyTorch."""
    out = {}

    def norm(source, target):
        out[target + ".weight"], out[target + ".bias"] = raw[source + "/gamma"], raw[source + "/beta"]

    def linear(source, target):
        out[target + ".weight"], out[target + ".bias"] = raw[source + "/weight"], raw[source + "/bias"]

    def stacked(source, target, names):
        """CTranslate2 apila consulta, clave y valor en una sola matriz."""
        weights = np.split(raw[source + "/weight"], len(names))
        for name, weight, bias in zip(names, weights, np.split(raw[source + "/bias"], len(names))):
            out[f"{target}.{name}.weight"], out[f"{target}.{name}.bias"] = weight, bias

    for side in ("encoder", "decoder"):
        for layer in range(layers(raw, side)):
            source, target = f"{side}/layer_{layer}", f"{side}.blocks.{layer}"
            stacked(source + "/self_attention/linear_0", target + ".attn", ("query", "key", "value"))
            linear(source + "/self_attention/linear_1", target + ".attn.out")
            norm(source + "/self_attention/layer_norm", target + ".attn_ln")
            if side == "decoder":
                linear(source + "/attention/linear_0", target + ".cross_attn.query")
                stacked(source + "/attention/linear_1", target + ".cross_attn", ("key", "value"))
                linear(source + "/attention/linear_2", target + ".cross_attn.out")
                norm(source + "/attention/layer_norm", target + ".cross_attn_ln")
            linear(source + "/ffn/linear_0", target + ".mlp1")
            linear(source + "/ffn/linear_1", target + ".mlp2")
            norm(source + "/ffn/layer_norm", target + ".mlp_ln")
        out[f"{side}.positional_embedding"] = raw[f"{side}/position_encodings/encodings"]
    linear("encoder/conv1", "encoder.conv1")
    linear("encoder/conv2", "encoder.conv2")
    norm("encoder/layer_norm", "encoder.ln_post")
    norm("decoder/layer_norm", "decoder.ln")
    out["decoder.token_embedding.weight"] = raw["decoder/embeddings/weight"]
    return out


def layers(raw, side) -> int:
    return sum(name.startswith(f"{side}/layer_") and name.endswith("/ffn/linear_0/weight") for name in raw)
