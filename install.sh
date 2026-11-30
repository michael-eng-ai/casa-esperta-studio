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

# Legenda e selo de IA usam o filtro drawtext. A formula padrao `ffmpeg` do Homebrew nao traz mais
# o libfreetype, entao no Mac o build certo e o `ffmpeg-full` (keg-only: fica ao lado do seu ffmpeg).
# O brew pode atualizar bibliotecas compartilhadas (x265 etc.); se o ffmpeg antigo parar de abrir
# depois disso, rode `brew upgrade ffmpeg`.
has_drawtext() {
  local filters
  filters="$("$1" -hide_banner -filters 2>/dev/null || true)"
  case "$filters" in *" drawtext "*) return 0 ;; *) return 1 ;; esac
}

ffmpeg_ok=0
for candidate in "${STUDIO_FFMPEG:-}" "$(command -v ffmpeg || true)" \
                 /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg /usr/local/opt/ffmpeg-full/bin/ffmpeg; do
  if [ -n "$candidate" ] && [ -x "$candidate" ] && has_drawtext "$candidate"; then ffmpeg_ok=1; break; fi
done

if [ "$ffmpeg_ok" -eq 0 ]; then
  if command -v brew >/dev/null 2>&1; then
    say "Instalando ffmpeg-full com Homebrew (build com drawtext)..."
    brew install ffmpeg-full
  elif command -v apt-get >/dev/null 2>&1; then
    say "Instalando ffmpeg com apt..."
    sudo apt-get update && sudo apt-get install -y ffmpeg
  else
    echo "Instale um ffmpeg com o filtro drawtext (https://ffmpeg.org/download.html) e rode de novo."; exit 1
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
