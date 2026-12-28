#!/bin/bash
set -Eeuo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ $(uname -sm) != "Darwin arm64" ]]; then
    echo "Este instalador requiere un Mac con Apple Silicon y Terminal nativo."
    exit 1
fi
for tool in python3 ffmpeg ffprobe ffplay; do
    command -v "$tool" >/dev/null || { echo "Falta $tool. Instala Python y FFmpeg con Homebrew (brew install python ffmpeg)."; exit 1; }
done
trap 'echo "La instalación no ha terminado. Comprueba la conexión a internet y vuelve a abrir Transcriptor.command para seguir."' ERR
mkdir -p .bootstrap models/sherpa
touch .bootstrap/a-medias  # Mientras exista, Transcriptor.command vuelve a este instalador.
if [[ ! -x .bootstrap/bin/uv ]]; then
    python3 -m venv .bootstrap
    .bootstrap/bin/python -m pip install uv
fi
if [[ ! -x .venv/bin/python ]]; then
    rm -rf .venv  # Si está, su Python ya no existe (carpeta traída de otro Mac), y uv no lo reemplaza.
    .bootstrap/bin/uv venv --python 3.12 .venv
fi
.venv/bin/python -c 'import tkinter, sys; assert sys.version_info[:2] == (3,12), "Se necesita un .venv de Python 3.12 con Tk"'
.bootstrap/bin/uv pip install --python .venv/bin/python -r requirements-macos.txt
.bootstrap/bin/uv pip install --python .venv/bin/python --no-deps emotiefflib==1.1.1

fetch() {
    local url="$1" target="$2" sha="$3"
    if [[ -f "$target" ]] && echo "$sha  $target" | shasum -a 256 -c - >/dev/null; then return; fi
    curl --fail --location --retry 3 "$url" -o "$target.part"
    echo "$sha  $target.part" | shasum -a 256 -c -
    mv "$target.part" "$target"
}

base=https://github.com/k2-fsa/sherpa-onnx/releases/download
seg=sherpa-onnx-pyannote-segmentation-3-0
fetch "$base/speaker-segmentation-models/$seg.tar.bz2" .bootstrap/seg.tar.bz2 24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488
tar -xOf .bootstrap/seg.tar.bz2 "$seg/model.onnx" > models/sherpa/seg.onnx.part
mv models/sherpa/seg.onnx.part models/sherpa/seg.onnx
fetch "$base/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx" models/sherpa/embedding.onnx f1ee61be04000b50392a63442e5dd9feaea7e81dddd494d3647cf1c3d88a1498

component() {
    local repo="$1" name="${1##*/}" rev="$2" sha="$3" marker="$4"
    if [[ -f "$name/$marker" ]]; then return; fi
    if [[ -e "$name" ]]; then echo "Revisa la carpeta incompleta $name"; return 1; fi
    fetch "https://github.com/$repo/archive/$rev.zip" ".bootstrap/$name.zip" "$sha"
    .venv/bin/python tools/install_repo_component.py ".bootstrap/$name.zip" "$name" "$name/$marker"
}
component omine-me/LaughterSegmentation a525292d26f744e14624e3a2f1fb5e3c7858d7b3 7edd1485499968e16d0603763309a7f63d2b6d2e4734c44a8cd4c6ce2be3f248 train/model.py
component ydqmkkx/Respiro-en 70e01c60c2f582c41092730680f2894ab24d6467 6dccbdb32feb8b8fa2b07d71904eedbe7267dbec951c958ef79df066a2658116 modules.py
.venv/bin/python -c 'import customtkinter, faster_whisper, sherpa_onnx; from torchaudio.pipelines import MMS_FA; from torchaudio.functional import forced_align'
rm .bootstrap/a-medias
echo "Listo. Abre Transcriptor.command."
