"""Cerveau local : dialogue avec le modèle servi par Ollama, en flux, avec appels d'outils."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator

import httpx

from .config import Config

log = logging.getLogger("iris.llm")


class LLMError(RuntimeError):
    """Erreur à montrer telle quelle à l'utilisateur."""


class ThinkFilter:
    """Retire du flux les blocs <think>…</think> que certains modèles écrivent avant de répondre."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self) -> None:
        self.buf = ""
        self.inside = False

    def feed(self, chunk: str) -> str:
        self.buf += chunk
        out: list[str] = []
        while self.buf:
            if self.inside:
                i = self.buf.find(self.CLOSE)
                if i < 0:
                    self.buf = self.buf[-len(self.CLOSE) :]
                    break
                self.buf = self.buf[i + len(self.CLOSE) :]
                self.inside = False
                continue
            i = self.buf.find(self.OPEN)
            if i >= 0:
                out.append(self.buf[:i])
                self.buf = self.buf[i + len(self.OPEN) :]
                self.inside = True
                continue
            # Garde en réserve un début de balise coupé entre deux morceaux.
            keep = 0
            for n in range(min(len(self.OPEN) - 1, len(self.buf)), 0, -1):
                if self.OPEN.startswith(self.buf[-n:]):
                    keep = n
                    break
            out.append(self.buf[: len(self.buf) - keep])
            self.buf = self.buf[len(self.buf) - keep :]
            break
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest


_SENTENCE_END = re.compile(r"[.!?…]+[\"»)\]]*(?=\s)|\n+")


class SentenceSplitter:
    """Découpe le flux en phrases, pour commencer à parler avant la fin de la réponse."""

    def __init__(self, min_len: int = 24) -> None:
        self.buf = ""
        self.min_len = min_len

    def feed(self, chunk: str) -> list[str]:
        self.buf += chunk
        out, pos = [], 0
        for m in _SENTENCE_END.finditer(self.buf):
            if m.end() - pos >= self.min_len:
                sentence = self.buf[pos : m.end()].strip()
                if sentence:
                    out.append(sentence)
                pos = m.end()
        self.buf = self.buf[pos:]
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


class OllamaLLM:
    def __init__(self, cfg: Config, http: httpx.AsyncClient):
        self.url = cfg.llm_url
        self.model = cfg.llm_model
        self.http = http
        # Demande au modèle de répondre sans phase de réflexion (plus rapide à l'oral).
        # Désactivé tout seul si le modèle ou la version d'Ollama ne connaît pas l'option.
        self._send_think = True

    async def health(self) -> dict:
        try:
            r = await self.http.get(f"{self.url}/api/tags", timeout=3)
            r.raise_for_status()
        except Exception:
            return {"ok": False, "model": self.model, "error": "Le cerveau local (Ollama) ne répond pas. Lance start.command."}
        names = [m.get("name", "") for m in r.json().get("models", [])]
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if wanted not in names and self.model not in names:
            return {
                "ok": False,
                "model": self.model,
                "error": f"Le modèle {self.model} n'est pas téléchargé. Lance : ollama pull {self.model}",
            }
        return {"ok": True, "model": self.model}

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, object]]:
        """Produit ("text", morceau) et ("tool", (nom, arguments))."""
        try:
            async for item in self._stream_once(messages, tools):
                yield item
        except _ThinkUnsupported:
            self._send_think = False
            async for item in self._stream_once(messages, tools):
                yield item

    async def _stream_once(self, messages, tools):
        payload = {
            "model": self.model,
            # Les champs qui commencent par « _ » sont des notes internes à IRIS.
            "messages": [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages],
            "tools": tools,
            "stream": True,
            "keep_alive": "30m",
            "options": {"temperature": 0.4, "num_ctx": 8192},
        }
        if self._send_think:
            payload["think"] = False
        think = ThinkFilter()
        try:
            async with self.http.stream("POST", f"{self.url}/api/chat", json=payload, timeout=httpx.Timeout(120, connect=5)) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode("utf-8", "replace")
                    if self._send_think and "think" in body.lower():
                        raise _ThinkUnsupported()
                    if r.status_code == 404:
                        raise LLMError(f"Le modèle {self.model} n'est pas téléchargé. Lance : ollama pull {self.model}")
                    raise LLMError(f"Ollama a répondu une erreur {r.status_code} : {body[:200]}")
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    obj = json.loads(line)
                    if obj.get("error"):
                        raise LLMError(f"Ollama : {obj['error']}")
                    msg = obj.get("message") or {}
                    if msg.get("content"):
                        visible = think.feed(msg["content"])
                        if visible:
                            yield ("text", visible)
                    for call in msg.get("tool_calls") or []:
                        fn = call.get("function") or {}
                        args = fn.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        yield ("tool", (fn.get("name", ""), args))
                    if obj.get("done"):
                        break
        except httpx.ConnectError as e:
            raise LLMError("Le cerveau local (Ollama) ne répond pas. Lance start.command.") from e
        except httpx.TimeoutException as e:
            raise LLMError("Le modèle met trop de temps à répondre.") from e
        rest = think.flush()
        if rest:
            yield ("text", rest)


class _ThinkUnsupported(Exception):
    pass
