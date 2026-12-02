#!/bin/bash
# Lance IRIS. Double-clique sur ce fichier dans le Finder, ou ./start.command dans le Terminal.
cd "$(dirname "$0")" || exit 1

if ! command -v uv >/dev/null 2>&1; then
  echo "IRIS n'est pas encore installée. Lance d'abord : ./install.sh"
  exit 1
fi

# Si le cerveau local est installé, démarre Ollama s'il ne tourne pas déjà.
if command -v ollama >/dev/null 2>&1 && ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  if [[ -d "/Applications/Ollama.app" ]]; then open -a Ollama; else brew services start ollama >/dev/null 2>&1 || (ollama serve >/dev/null 2>&1 &); fi
  for _ in $(seq 1 20); do
    curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
    sleep 1
  done
fi

PORT="$(uv run --no-dev python -c 'from server.config import load_config; print(load_config().port)')"

# Ouvre l'interface dès que le serveur répond.
(
  for _ in $(seq 1 60); do
    curl -sf "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1 && { open "http://localhost:${PORT}"; break; }
    sleep 1
  done
) &

exec uv run --no-dev python -m server
