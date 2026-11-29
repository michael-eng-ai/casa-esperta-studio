#!/usr/bin/env bash
# Instalador sem Docker (macOS / Linux). Uso: ./install.sh
set -euo pipefail
cd "$(dirname "$0")"

say() { printf "\033[1;32m==>\033[0m %s\n" "$*"; }

if ! command -v uv >/dev/null 2>&1; then
  say "Instalando uv (gerenciador Python da Astral)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    say "Instalando ffmpeg com Homebrew..."
    brew install ffmpeg
  elif command -v apt-get >/dev/null 2>&1; then
    say "Instalando ffmpeg com apt..."
    sudo apt-get update && sudo apt-get install -y ffmpeg
  else
    echo "Instale o ffmpeg (https://ffmpeg.org/download.html) e rode de novo."; exit 1
  fi
fi

say "Instalando dependencias Python (uv sync)..."
uv sync

if [ ! -f .env ]; then
  cp .env.example .env
  say "Criei o .env a partir do .env.example. Coloque suas chaves nele (nunca commite o .env)."
fi

say "Checando a configuracao em modo mock..."
uv run studio --mock check-config

cat <<'MSG'

Pronto. Proximos passos:
  uv run studio --mock demo          # teste completo sem chaves (gera videos de exemplo)
  uv run studio --mock dashboard     # painel em http://localhost:8501
  # depois de colocar as chaves no .env:
  uv run studio check-config
  uv run studio plan --n 1
  uv run studio produce --dry-run
MSG
