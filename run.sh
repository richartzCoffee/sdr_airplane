#!/usr/bin/env bash
# Prepara o ambiente e inicia o radar. Opções: ./run.sh --help
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

if [ ! -x .venv/bin/python ]; then
  echo "Preparando o ambiente Python..."
  python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import aiohttp' 2>/dev/null; then
  .venv/bin/pip install --quiet 'aiohttp>=3.14,<4'
fi
PYTHONPATH=src exec .venv/bin/python -m sdr_airplane "$@"
