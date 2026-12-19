#!/usr/bin/env bash
# Lanza la app con FFmpeg en macOS o con las bibliotecas CUDA en Linux.
set -e
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  if [[ $(uname -s) == Darwin ]]; then
    echo "Falta el entorno de macOS. Ejecuta ./setup-macos.command"
    exit 1
  fi
  echo "No hay venv. Crealo con:  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi

if [[ $(uname -s) == Darwin ]]; then
  export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
  exec .venv/bin/python app.py "$@"
fi

SITE="$(.venv/bin/python -c 'import site; print(site.getsitepackages()[0])')"
export LD_LIBRARY_PATH="$SITE/nvidia/cublas/lib:$SITE/nvidia/cudnn/lib:${LD_LIBRARY_PATH:-}"
exec .venv/bin/python app.py "$@"
