"""Whisper en la GPU del Mac, con PyTorch y Metal, detrás de faster-whisper.

`MetalWhisper` hace lo que faster-whisper le pide a CTranslate2: encode, generate, align y detect_language. Las
ventanas, la repetición por temperatura, las marcas y los tiempos de palabra siguen siendo de faster-whisper.
Lee el mismo model.bin que usa la CPU: no hay otro modelo que descargar.

Se carga solo en el proceso aparte de torch_worker. Si Metal falla o devuelve valores no válidos, lanza un error y
la pista se repite entera en la CPU.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import torch
import torch.nn.functional as F
from faster_whisper.audio import decode_audio
from faster_whisper.feature_extractor import FeatureExtractor
from faster_whisper.transcribe import WhisperModel
from faster_whisper.utils import download_model, get_logger
from tokenizers import Tokenizer

import hardware
import whisper_weights

INF = float("-inf")
CONTEXT = 448                                      # tokens que admite el decodificador
# Metal recompila con cada longitud nueva. La caché crece por tramos para que haya pocas.
BLOCK = 64


class MetalModel(WhisperModel):
    """El WhisperModel de faster-whisper 1.2.1 con Metal en el sitio de CTranslate2."""

    def __init__(self, name):
        label = f"«{name}» de Whisper"
        with hardware.reading_model(label):
            folder = Path(download_model(name))
        with hardware.reading_model(label, folder.parents[1]):     # la descarga entera, no solo esta versión
            self.hf_tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            raw = whisper_weights.read(folder / "model.bin")
            config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        self.logger = get_logger()
        self.model = MetalWhisper(raw, config, self.hf_tokenizer)
        self.feat_kwargs = self._get_feature_kwargs(str(folder))
        self.feature_extractor = FeatureExtractor(**self.feat_kwargs)
        self.input_stride = 2
        self.num_samples_per_token = self.feature_extractor.hop_length * self.input_stride
        self.frames_per_second = self.feature_extractor.sampling_rate // self.feature_extractor.hop_length
        self.tokens_per_second = self.feature_extractor.sampling_rate // self.num_samples_per_token
        self.time_precision = 0.02
        self.max_length = CONTEXT

    def _read(self, audio):
        with hardware.reading_audio(audio):
            return decode_audio(audio)

    def transcribe(self, audio, **options):
        return super().transcribe(audio if isinstance(audio, np.ndarray) else self._read(audio), **options)

    def encode(self, features):
        return self.model.encode(features if features.ndim == 3 else features[None])


class MetalWhisper:
    def __init__(self, raw, config, tokenizer, *, device="mps"):
        self.device, self.dtype, self.tokenizer = device, torch.float16, tokenizer
        self.w = {name: torch.from_numpy(np.array(value)).to(device, self.dtype)
                  for name, value in whisper_weights.named(raw).items()}
        self.n_heads = int(raw["encoder/num_heads"])
        self.n_encoder, self.n_decoder = (whisper_weights.layers(raw, side) for side in ("encoder", "decoder"))
        self.n_mels = raw["encoder/conv1/weight"].shape[1]
        self.n_vocab, self.n_state = raw["decoder/embeddings/weight"].shape
        self.is_multilingual = self.n_vocab >= 51865
        if not self.is_multilingual:
            raise ValueError("El motor de Metal solo admite modelos multilingües")
        self.eot, self.sot = 50257, 50258
        self.first_mark = self.n_vocab - 1501      # <|0.00|>
        self.no_marks, self.no_speech = self.first_mark - 1, self.first_mark - 2
        self.languages = config.get("lang_ids") or list(range(self.sot + 1, self.sot + 101))
        self.alignment_heads = config["alignment_heads"]
        self.blank = config.get("suppress_ids_begin", [220, self.eot])
        self.ids = torch.arange(self.n_vocab, device=device)
        self.causal = torch.full((CONTEXT, CONTEXT), INF, device=device).triu(1)
        self.random = torch.Generator(device).manual_seed(0)
        self.suppressed = {}

    # ---- piezas de la red
    def _linear(self, x, name):
        return F.linear(x, self.w[name + ".weight"], self.w[name + ".bias"])

    def _norm(self, x, name):
        return F.layer_norm(x, x.shape[-1:], self.w[name + ".weight"], self.w[name + ".bias"])

    def _mlp(self, x, block):
        h = self._linear(self._norm(x, block + ".mlp_ln"), block + ".mlp1")
        return x + self._linear(F.gelu(h), block + ".mlp2")

    def _split(self, x):
        return x.unflatten(-1, (self.n_heads, -1)).transpose(1, 2)

    def _cross(self, encoded):
        return [tuple(self._split(self._linear(encoded, f"decoder.blocks.{n}.cross_attn.{part}"))
                      for part in ("key", "value")) for n in range(self.n_decoder)]

    def _cache(self, beams, length):
        shape = beams, self.n_heads, length, self.n_state // self.n_heads
        return [tuple(torch.zeros(shape, device=self.device, dtype=self.dtype) for _ in range(2))
                for _ in range(self.n_decoder)]

    def _decode(self, tokens, cross, cache, pos, attention=None):
        """Estados de `tokens` [haces, n]. `cache` está ocupada hasta `pos`. `attention` recoge la atención al audio."""
        end = pos + tokens.shape[1]
        size = min(cache[0][0].shape[2], -(-end // BLOCK) * BLOCK)
        # Máscara explícita: con is_causal en float16, torch 2.8 deja ver tokens futuros en Metal o devuelve NaN.
        mask = self.causal[pos:end, :size]
        x = self.w["decoder.token_embedding.weight"][tokens] + self.w["decoder.positional_embedding"][pos:end]
        for n in range(self.n_decoder):
            block = f"decoder.blocks.{n}"
            h = self._norm(x, block + ".attn_ln")
            q, k, v = (self._split(self._linear(h, f"{block}.attn.{part}")) for part in ("query", "key", "value"))
            keys, values = cache[n]
            keys[:, :, pos:end], values[:, :, pos:end] = k, v
            scores = (q @ keys[:, :, :size].transpose(-1, -2) / q.shape[-1] ** 0.5).float()
            h = (scores + mask).softmax(-1).to(self.dtype) @ values[:, :, :size]
            x = x + self._linear(h.transpose(1, 2).flatten(2), block + ".attn.out")
            # Los haces comparten audio: se tratan como posiciones de una sola consulta.
            h = self._norm(x, block + ".cross_attn_ln")
            q = self._split(self._linear(h, block + ".cross_attn.query").reshape(1, -1, h.shape[-1]))
            keys, values = cross[n]
            weights = (q @ keys.transpose(-1, -2) / q.shape[-1] ** 0.5).float().softmax(-1)
            if attention is not None:
                attention.append(weights)
            h = (weights.to(self.dtype) @ values).transpose(1, 2).flatten(2).reshape(h.shape)
            x = self._mlp(x + self._linear(h, block + ".cross_attn.out"), block)
        return self._norm(x, "decoder.ln")

    def _logits(self, x):
        return F.linear(x, self.w["decoder.token_embedding.weight"]).float()

    # ---- lo que faster-whisper pide a CTranslate2
    @torch.inference_mode()
    def encode(self, features):
        x = torch.from_numpy(np.array(features)).to(self.device, self.dtype)
        x = F.gelu(F.conv1d(x, self.w["encoder.conv1.weight"], self.w["encoder.conv1.bias"], padding=1))
        x = F.gelu(F.conv1d(x, self.w["encoder.conv2.weight"], self.w["encoder.conv2.bias"], stride=2, padding=1))
        x = x.transpose(1, 2) + self.w["encoder.positional_embedding"]
        for n in range(self.n_encoder):
            block = f"encoder.blocks.{n}"
            h = self._norm(x, block + ".attn_ln")
            q, k, v = (self._split(self._linear(h, f"{block}.attn.{part}")) for part in ("query", "key", "value"))
            h = F.scaled_dot_product_attention(q, k, v)
            x = self._mlp(x + self._linear(h.transpose(1, 2).flatten(2), block + ".attn.out"), block)
        x = self._norm(x, "encoder.ln_post")
        check(x.sum(dtype=torch.float32).item())
        return x

    @torch.inference_mode()
    def detect_language(self, encoded):
        start = torch.tensor([[self.sot]], device=self.device)
        logits = self._logits(self._decode(start, self._cross(encoded), self._cache(1, 1), 0))[0, 0]
        found = logits[torch.tensor(self.languages, device=self.device)].softmax(-1).tolist()
        check(*found)
        # El nombre sale del vocabulario: la lista de faster-whisper va en orden alfabético, no por token.
        return [sorted(zip(map(self.tokenizer.id_to_token, self.languages), found), key=lambda row: -row[1])]

    def _limits(self, history, timestamps, max_initial):
        """Reglas de Whisper para las marcas, por haz: primer token permitido y rango de marcas permitido."""
        rows = []
        for tokens in history:
            floor, low, high = 0, self.first_mark, self.n_vocab
            if timestamps and not tokens:
                floor, high = self.first_mark, self.first_mark + max_initial
            elif timestamps:
                last = tokens[-1] >= self.first_mark
                before = len(tokens) < 2 or tokens[-2] >= self.first_mark
                marks = [token for token in tokens if token >= self.first_mark]
                if last and before:
                    low, high = 1, 0                # después de dos marcas, texto
                elif marks:
                    low = marks[-1] if last else marks[-1] + 1
                    if last:
                        floor = self.eot           # una marca suelta pide su pareja o el final
            rows.append((floor, low, high))
        return rows

    def _bias(self, suppress, timestamps):
        """Tokens prohibidos en todos los pasos y en el primero."""
        key = tuple(suppress or ()), timestamps
        if key not in self.suppressed:
            bias = torch.zeros(self.n_vocab, device=self.device)
            bias[[t for t in key[0] if t >= 0] + ([self.no_marks] if timestamps else [])] = INF
            first = bias.clone()
            first[self.blank] = INF
            self.suppressed[key] = bias, first
        return self.suppressed[key]

    @torch.inference_mode()
    def generate(self, encoded, prompts, *, beam_size=5, patience=1, num_hypotheses=1, length_penalty=1,
                 repetition_penalty=1, no_repeat_ngram_size=0, max_length=CONTEXT, return_scores=True,
                 return_no_speech_prob=True, suppress_blank=True, suppress_tokens=(-1,),
                 max_initial_timestamp_index=50, sampling_topk=1, sampling_temperature=1):
        if repetition_penalty != 1 or no_repeat_ngram_size:
            raise NotImplementedError("El motor de Metal no penaliza repeticiones")
        prompt, = prompts
        sample = beam_size == 1 and sampling_topk == 0
        beams = num_hypotheses if sample else beam_size
        wanted = beams if sample else max(1, round(beam_size * patience))
        timestamps = self.no_marks not in prompt
        bias, first_bias = self._bias(suppress_tokens, timestamps)
        cross, cache = self._cross(encoded), self._cache(beams, CONTEXT)

        # El texto previo es igual en todos los haces: se calcula una vez y se copia.
        start = [tuple(part[:1] for part in layer) for layer in cache]
        x = self._decode(torch.tensor([prompt], device=self.device), cross, start, 0)
        silence, logits = self._logits(x[0, [prompt.index(self.sot), -1]]).split(1)
        silence = silence[0].softmax(-1)[self.no_speech]
        logits, pos = logits.expand(beams, -1), len(prompt)
        for layer in cache:
            for part in layer:
                part[:, :, :pos] = part[:1, :, :pos].clone()

        history, totals, active = [[] for _ in range(beams)], [0.0] * beams, beams
        done, kept = [], None
        steps = min(max_length // 2, max_length - len(prompt))
        for step in range(steps):
            last = step == steps - 1
            # Una sola subida a la GPU por paso: límites, puntuación acumulada, haz de origen y último token.
            limits = self._limits(history, timestamps, max_initial_timestamp_index)
            origins = [(b, t) for b, t, _ in kept] if kept else [(0, 0)] * len(history)
            sent = torch.tensor([(*rule, total, *origin) for rule, total, origin in zip(limits, totals, origins)],
                                dtype=torch.float32).to(self.device)
            floor, low, high, carried, source, token = sent.unsqueeze(-1).unbind(1)
            if kept:
                if [b for b, *_ in kept] != list(range(active)):
                    index, size = source[:, 0].long(), min(CONTEXT, -(-pos // BLOCK) * BLOCK)
                    for layer in cache:
                        for part in layer:
                            part[:len(kept), :, :size] = part[:, :, :size].index_select(0, index)
                if len(kept) != active:
                    active = len(kept)
                    cache = [tuple(part[:active] for part in layer) for layer in cache]
                logits, pos = self._logits(self._decode(token.long(), cross, cache, pos)[:, -1]), pos + 1

            is_mark = self.ids >= self.first_mark
            banned = (self.ids < floor) | (is_mark & ((self.ids < low) | (self.ids > high)))
            scores = logits + (first_bias if step == 0 and suppress_blank else bias)
            scores = scores.masked_fill(banned, INF).log_softmax(-1)
            if timestamps:                         # si las marcas suman más que cualquier texto, toca marca
                marks = scores[:, self.first_mark:].logsumexp(-1) > scores[:, :self.first_mark].amax(-1)
                scores = scores.masked_fill(marks[:, None] & ~is_mark, INF).log_softmax(-1)

            if sample:
                noise = -torch.empty_like(scores).exponential_(generator=self.random).log()
                choice = (scores / sampling_temperature + noise).argmax(-1, keepdim=True)
                picked = torch.cat((choice.float(), scores.gather(1, choice) + carried), 1).tolist()
                picked, spare = [(b, int(t), s) for b, (t, s) in enumerate(picked)], iter(())
            else:
                scores = scores + carried
                values, indices = (scores[:1] if step == 0 else scores).flatten().topk(2 * beam_size)
                values, indices = torch.stack((values, indices.float())).tolist()
                picked = [(int(i) // self.n_vocab, int(i) % self.n_vocab, s) for s, i in zip(values, indices)]
                spare = iter([row for row in picked[beam_size:] if row[1] != self.eot])
                picked = picked[:beam_size]
            kept = []
            for beam, token, score in picked:
                check(score, infinite=True)
                if token == self.eot or last:
                    done.append((score, history[beam] + ([] if token == self.eot else [token])))
                    beam, token, score = next(spare, (beam, token, INF))
                if score > INF:
                    kept.append((beam, token, score))
            if last or not kept or (not sample and len(done) >= wanted):
                break
            history = [history[beam] + [token] for beam, token, _ in kept]
            totals = [score for *_, score in kept]

        ranked = sorted(((score / max(1, len(tokens)) ** length_penalty, tokens) for score, tokens in done),
                        key=lambda row: -row[0])[:num_hypotheses]
        return [SimpleNamespace(sequences_ids=[tokens for _, tokens in ranked],
                                scores=[score for score, _ in ranked], no_speech_prob=silence.item())]

    @torch.inference_mode()
    def align(self, encoded, start_sequence, text_tokens, num_frames, median_filter_width=7):
        cross, out, first = self._cross(encoded), [], len(start_sequence)
        for text in text_tokens:
            if not text:
                out.append(SimpleNamespace(alignments=[], text_token_probs=[]))
                continue
            tokens, attention = [*start_sequence, self.no_marks, *text, self.eot], []
            size = min(CONTEXT, -(-len(tokens) // BLOCK) * BLOCK)      # el relleno va detrás y no cambia lo anterior
            padded = torch.tensor([tokens + [self.eot] * (size - len(tokens))], device=self.device)
            x = self._decode(padded, cross, self._cache(1, size), 0, attention)
            following = padded[0].roll(-1).clamp(max=self.eot - 1)
            probs = self._logits(x[0])[:, :self.eot].softmax(-1).gather(1, following[:, None])[:, 0]
            probs = probs.tolist()[first:first + len(text)]
            check(*probs)
            weights = torch.stack([attention[layer][0, head] for layer, head in self.alignment_heads])
            weights = median(weights[:, :, :num_frames // 2], median_filter_width).cpu().numpy()[:, :len(tokens)]
            weights = (weights - weights.mean(-2, keepdims=True)) / weights.std(-2, keepdims=True)
            out.append(SimpleNamespace(alignments=dtw(-weights.mean(0)[first:-1]), text_token_probs=probs))
        return out


def check(*values, infinite=False):
    """Un NaN en la GPU daría texto inventado sin avisar. Mejor un error, que repite la pista en la CPU."""
    if any(math.isnan(v) if infinite else not math.isfinite(v) for v in values):
        raise FloatingPointError("Metal devolvió valores no válidos")


def median(x, width):
    """Mediana deslizante con mínimos y máximos: ordenar en Metal es cientos de veces más lento."""
    pad = width // 2
    x = F.pad(x, (pad, pad), mode="replicate" if x.shape[-1] <= pad else "reflect")
    rows = [x[..., i:x.shape[-1] - width + 1 + i] for i in range(width)]
    for start in range(width):                     # ordenación par-impar
        for i in range(start % 2, width - 1, 2):
            rows[i], rows[i + 1] = torch.minimum(rows[i], rows[i + 1]), torch.maximum(rows[i], rows[i + 1])
    return rows[pad]


def dtw(cost):
    """El recorrido de openai-whisper entre tokens y audio, por antidiagonales."""
    n, m = cost.shape
    total, step = np.full((n + 1, m + 1), np.inf), np.full((n + 1, m + 1), -1, np.int8)
    total[0, 0] = 0
    for d in range(2, n + m + 1):
        i = np.arange(max(1, d - m), min(n, d - 1) + 1)
        j = d - i
        a, b, c = total[i - 1, j - 1], total[i - 1, j], total[i, j - 1]
        move = np.where((a < b) & (a < c), 0, np.where((b < a) & (b < c), 1, 2))
        total[i, j], step[i, j] = cost[i - 1, j - 1] + np.choose(move, (a, b, c)), move
    step[0, :], step[:, 0] = 2, 1
    i, j, path = n, m, []
    while i > 0 or j > 0:
        path.append((i - 1, j - 1))
        i, j = i - (step[i, j] != 2), j - (step[i, j] != 1)
    return [pair for pair in path[::-1] if min(pair) >= 0]
