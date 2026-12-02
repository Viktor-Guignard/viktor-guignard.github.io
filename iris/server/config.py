"""Chargement de config.toml avec des valeurs par défaut."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    name: str = "IRIS"
    user_name: str = ""
    language: str = "fr"
    # "auto" : Gemini si une clé est enregistrée, sinon le cerveau local.
    llm_provider: str = "auto"
    gemini_url: str = "https://generativelanguage.googleapis.com"
    gemini_models: tuple[str, ...] = ("gemini-3.5-flash", "gemini-flash-latest", "gemini-3.5-flash-lite", "gemini-flash-lite-latest")
    llm_url: str = "http://127.0.0.1:11434"
    llm_model: str = "qwen3:14b"
    stt_model: str = "mlx-community/whisper-large-v3-turbo"
    tts_voice: str = ""
    tts_rate: int = 185
    host: str = "127.0.0.1"
    port: int = 8765
    # Dossier où sont gardés la clé Gemini, la mémoire et les rappels.
    data_dir: str = "~/.iris"
    # Remplace l'écoute et la voix par des doublures, pour les tests hors Mac.
    mock: bool = False


def load_config(path: Path | None = None) -> Config:
    path = path or Path(os.environ.get("IRIS_CONFIG", ROOT / "config.toml"))
    data: dict = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)

    a, llm, stt, tts, srv = (data.get(k, {}) for k in ("assistant", "llm", "stt", "tts", "server"))
    d = Config()
    cfg = Config(
        name=str(a.get("name", d.name)) or d.name,
        user_name=str(a.get("user_name", d.user_name)),
        language=str(a.get("language", d.language)) or d.language,
        llm_provider=str(llm.get("provider", d.llm_provider)).lower() or d.llm_provider,
        gemini_models=tuple(str(m) for m in llm.get("gemini_models", d.gemini_models) if str(m).strip()) or d.gemini_models,
        llm_url=str(llm.get("url", d.llm_url)).rstrip("/"),
        llm_model=str(llm.get("model", d.llm_model)),
        stt_model=str(stt.get("model", d.stt_model)),
        tts_voice=str(tts.get("voice", d.tts_voice)),
        tts_rate=int(tts.get("rate", d.tts_rate)),
        host=str(srv.get("host", d.host)),
        port=int(srv.get("port", d.port)),
        data_dir=str(srv.get("data_dir", d.data_dir)) or d.data_dir,
    )
    cfg.mock = os.environ.get("IRIS_MOCK") == "1"
    if os.environ.get("IRIS_LLM_URL"):
        cfg.llm_url = os.environ["IRIS_LLM_URL"].rstrip("/")
    if os.environ.get("IRIS_GEMINI_URL"):
        cfg.gemini_url = os.environ["IRIS_GEMINI_URL"].rstrip("/")
    if os.environ.get("IRIS_DATA"):
        cfg.data_dir = os.environ["IRIS_DATA"]
    if os.environ.get("IRIS_PORT"):
        cfg.port = int(os.environ["IRIS_PORT"])
    return cfg
