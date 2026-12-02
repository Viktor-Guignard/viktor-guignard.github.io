#!/bin/bash
# Installe tout ce qu'il faut pour IRIS sur un Mac Apple Silicon.
# À lancer une seule fois :
#   ./install.sh           installation normale (cerveau Gemini, avec ta clé gratuite)
#   ./install.sh --local   installe en plus le cerveau local (environ 9 Go à télécharger)
set -euo pipefail
cd "$(dirname "$0")"

LOCAL=0
[[ "${1:-}" == "--local" ]] && LOCAL=1

say_step() { printf '\n\033[1;33m▸ %s\033[0m\n' "$1"; }

if [[ "$(uname)" != "Darwin" || "$(uname -m)" != "arm64" ]]; then
  echo "IRIS s'installe sur un Mac avec une puce Apple (M1 ou plus récent)."
  exit 1
fi

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew n'est pas installé. Installe-le depuis https://brew.sh puis relance ./install.sh"
  exit 1
fi

say_step "Outil : uv (Python)"
command -v uv >/dev/null 2>&1 || brew install uv

say_step "Programme d'IRIS"
uv sync --no-dev

if [[ "$LOCAL" == 1 ]]; then
  say_step "Cerveau local : Ollama"
  command -v ollama >/dev/null 2>&1 || brew install ollama
  MODEL="$(uv run --no-dev python -c 'from server.config import load_config; print(load_config().llm_model)')"

  if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    if [[ -d "/Applications/Ollama.app" ]]; then open -a Ollama; else brew services start ollama; fi
    for _ in $(seq 1 30); do
      curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
      sleep 1
    done
  fi
  if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    echo "Ollama ne démarre pas. Lance « ollama serve » dans une autre fenêtre du Terminal, puis relance ./install.sh --local"
    exit 1
  fi

  say_step "Téléchargement du cerveau local : $MODEL (plusieurs Go, une seule fois)"
  ollama pull "$MODEL"
fi

printf '\n\033[1;32m✓ Installation terminée.\033[0m Double-clique sur start.command pour lancer IRIS.\n'
printf 'Au premier lancement, le modèle d'"'"'écoute (environ 1,6 Go) se télécharge tout seul.\n'
if [[ "$LOCAL" == 0 ]]; then
  printf 'Ensuite, ouvre Réglages dans IRIS et colle ta clé Gemini.\n'
fi
printf '\n'
