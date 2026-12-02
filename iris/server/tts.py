"""Voix : transforme le texte en audio avec les voix intégrées à macOS (commande `say`)."""

from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import struct
import sys
import tempfile
import wave
from pathlib import Path

from .config import Config

log = logging.getLogger("iris.tts")

_VOICE_LINE = re.compile(r"^(?P<name>.+?)\s+(?P<locale>[a-z]{2}[_-][A-Z][A-Za-z0-9]+)\s+#")
# Voix « fantaisie » de macOS, peu agréables pour une assistante.
_NOVELTY = ("eddy", "flo", "grandma", "grandpa", "reed", "rocko", "sandy", "shelley")


def parse_voices(listing: str) -> list[tuple[str, str]]:
    """Lit la sortie de `say -v '?'` et renvoie des couples (nom, langue)."""
    voices = []
    for line in listing.splitlines():
        m = _VOICE_LINE.match(line)
        if m:
            voices.append((m["name"].strip(), m["locale"].replace("-", "_")))
    return voices


def pick_voice(listing: str, language: str = "fr") -> str | None:
    """Choisit la meilleure voix installée pour la langue : Premium, puis Améliorée, puis standard."""
    lang = "fr" if language == "auto" else language

    def score(voice: tuple[str, str]) -> tuple[int, int]:
        name, locale = voice
        low = name.lower()
        if "premium" in low:
            quality = 3
        elif "enhanced" in low or "amélior" in low:
            quality = 2
        elif low.split(" ")[0] in _NOVELTY:
            quality = 0
        else:
            quality = 1
        home = 1 if locale.lower() == f"{lang}_{lang}" else 0  # fr_FR avant fr_CA
        return (quality, home)

    candidates = [v for v in parse_voices(listing) if v[1].lower().startswith(lang + "_")]
    if not candidates:
        return None
    return max(candidates, key=score)[0]


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D]")


def clean_for_speech(text: str) -> str:
    """Retire ce qui se lit mal à voix haute : markdown, emojis, liens."""
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"[*_`#>|~]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = _EMOJI.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


class SayTTS:
    backend = "macos-say"

    def __init__(self, cfg: Config):
        self.rate = cfg.tts_rate
        self.language = cfg.language
        self.voice: str | None = cfg.tts_voice or None
        self._looked_up = bool(self.voice)

    async def _ensure_voice(self) -> None:
        if self._looked_up:
            return
        self._looked_up = True
        proc = await asyncio.create_subprocess_exec(
            "say", "-v", "?", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        out, _ = await proc.communicate()
        self.voice = pick_voice(out.decode("utf-8", "replace"), self.language)
        log.info("Voix choisie : %s", self.voice or "voix par défaut du système")

    async def synth(self, text: str) -> bytes:
        await self._ensure_voice()
        with tempfile.TemporaryDirectory(prefix="iris-") as tmp:
            out = Path(tmp) / "voix.wav"
            cmd = ["say", "-r", str(self.rate), "--file-format=WAVE", "--data-format=LEI16@22050", "-o", str(out)]
            if self.voice:
                cmd += ["-v", self.voice]
            # Le texte passe par l'entrée standard : il ne peut pas être pris pour une option.
            cmd += ["-f", "-"]
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            _, err = await proc.communicate(text.encode("utf-8"))
            if proc.returncode != 0 or not out.exists():
                raise RuntimeError(f"say a échoué : {err.decode('utf-8', 'replace').strip()}")
            return out.read_bytes()


class MockTTS:
    """Doublure pour les tests : un court bip dont la durée dépend de la longueur du texte."""

    backend = "mock"
    voice = "bip de test"

    async def synth(self, text: str) -> bytes:
        rate = 22_050
        n = int(rate * min(1.2, 0.25 + len(text) * 0.01))
        frames = b"".join(
            struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / rate) * min(1, i / 400, (n - i) / 400)))
            for i in range(n)
        )
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(frames)
        return buf.getvalue()


class NoTTS:
    """Hors Mac : pas de voix côté serveur, le navigateur lit le texte lui-même."""

    backend = "navigateur"
    voice = None

    async def synth(self, text: str) -> bytes:
        raise RuntimeError("La voix macOS n'est disponible que sur un Mac.")


def make_tts(cfg: Config):
    if cfg.mock:
        return MockTTS()
    return SayTTS(cfg) if sys.platform == "darwin" else NoTTS()
