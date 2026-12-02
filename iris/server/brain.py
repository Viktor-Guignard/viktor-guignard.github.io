"""Choisit le cerveau : Gemini (en ligne) si une clé est enregistrée, sinon le modèle local."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import httpx

from .config import Config
from .gemini import GeminiLLM
from .llm import LLMError, OllamaLLM
from .store import Store

log = logging.getLogger("iris.brain")

NOTHING_READY = "Aucun cerveau n'est prêt. Colle une clé Gemini ci-dessous, ou installe le cerveau local avec ./install.sh --local"


class Brain:
    def __init__(self, cfg: Config, http: httpx.AsyncClient, store: Store):
        self.mode = cfg.llm_provider if cfg.llm_provider in ("auto", "gemini", "ollama") else "auto"
        self.gemini = GeminiLLM(cfg, http, store)
        self.ollama = OllamaLLM(cfg, http)

    def provider(self) -> str:
        if self.mode != "auto":
            return self.mode
        return "gemini" if self.gemini.key() else "ollama"

    async def health(self) -> dict:
        provider = self.provider()
        health = {**await (self.gemini if provider == "gemini" else self.ollama).health(), "provider": provider}
        if self.mode == "auto" and provider == "ollama" and not health["ok"]:
            health["error"] = NOTHING_READY
        return health

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, object]]:
        if self.provider() == "ollama":
            async for item in self.ollama.stream(messages, tools):
                yield item
            return
        started = False
        try:
            async for item in self.gemini.stream(messages, tools):
                started = True
                yield item
            return
        except LLMError as e:
            # En mode automatique, le cerveau local prend le relais s'il est installé.
            if started or self.mode != "auto" or not (await self.ollama.health())["ok"]:
                raise
            log.warning("Gemini indisponible (%s) : le cerveau local prend le relais.", e)
        async for item in self.ollama.stream(messages, tools):
            yield item
