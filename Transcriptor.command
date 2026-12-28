#!/bin/bash
set -e
cd "$(dirname "$0")"
if [[ ! -w . ]]; then
    echo "Transcriptor no puede escribir en su carpeta. Muévela a otra, por ejemplo Documentos, y vuelve a abrirlo."
    exit 1
fi
# Una instalación que se cortó se retoma. Lo último que instala es Respiro-en.
if [[ ! -x .venv/bin/python || ! -f Respiro-en/modules.py || -e .bootstrap/a-medias ]]; then ./setup-macos.command; fi
exec ./run.sh "$@"
