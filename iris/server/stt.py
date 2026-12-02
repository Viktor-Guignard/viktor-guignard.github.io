"""Écoute : transforme l'audio du micro en texte avec Whisper (MLX, sur le Mac)."""

from __future__ import annotations

import logging
import os
import re

import numpy as np

from .config import Config

log = logging.getLogger("iris.stt")

SAMPLE_RATE = 16_000

# Phrases que Whisper invente sur du silence ou du bruit (restes de sous-titres vidéo).
_PHANTOMS = {
    "merci",
    "merci beaucoup",
    "merci d'avoir regarde cette video",
    "merci d'avoir regarde",
    "sous-titres realises par la communaute d'amara.org",
    "sous-titres realises para la communaute d'amara.org",
    "sous-titrage st' 501",
    "sous-titrage societe radio-canada",
    "a bientot",
    "thank you",
    "thanks for watching",
    "you",
}


def _normalise(text: str) -> str:
    import unicodedata

    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[\s.!?…,]+$", "", re.sub(r"\s+", " ", t)).strip()


def is_phantom(text: str) -> bool:
    return _normalise(text) in _PHANTOMS


class WhisperSTT:
    backend = "whisper-mlx"

    def __init__(self, cfg: Config):
        self.model = cfg.stt_model
        self.language = None if cfg.language == "auto" else cfg.language
        self.ready = False

    def warmup(self) -> None:
        """Charge le modèle (et le télécharge au premier lancement) avant la première phrase."""
        self.transcribe(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
        self.ready = True

    def transcribe(self, pcm: np.ndarray) -> str:
        import mlx_whisper

        result = mlx_whisper.transcribe(
            pcm,
            path_or_hf_repo=self.model,
            language=self.language,
            condition_on_previous_text=False,
            verbose=None,
        )
        self.ready = True
        segments = result.get("segments") or []
        if segments and all(s.get("no_speech_prob", 0.0) > 0.6 for s in segments):
            return ""
        text = (result.get("text") or "").strip()
        return "" if is_phantom(text) else text


class MockSTT:
    """Doublure pour les tests : renvoie toujours la même phrase."""

    backend = "mock"
    ready = True

    def warmup(self) -> None:
        pass

    def transcribe(self, pcm: np.ndarray) -> str:
        return os.environ.get("IRIS_MOCK_TEXT", "Quelle heure est-il ?")


def make_stt(cfg: Config):
    return MockSTT() if cfg.mock else WhisperSTT(cfg)
