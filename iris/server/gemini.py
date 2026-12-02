"""Cerveau en ligne : Gemini, par l'API de Google, avec la clé de l'utilisateur.

Seul le texte de la conversation part chez Google. Le son du micro reste sur le Mac.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator

import httpx

from .config import Config
from .llm import LLMError
from .store import Store

log = logging.getLogger("iris.gemini")

# Accepté par Gemini à la place d'une signature de réflexion, pour un appel d'outil
# qui ne vient pas de lui (conversation commencée avec le cerveau local).
_NO_SIGNATURE = "context_engineering_is_the_way_to_go"

NO_KEY = "Aucune clé Gemini. Colle la tienne dans Réglages."
BAD_KEY = "Google refuse la clé Gemini. Vérifie-la dans Réglages."
QUOTA = "Le quota gratuit de Gemini est épuisé pour le moment. Réessaie dans quelques minutes."
DOWN = "Gemini ne répond pas. Vérifie la connexion Internet."


class _TryNext(Exception):
    """Ce modèle ne peut pas répondre maintenant : on essaie le suivant de la liste."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _schema(spec: dict) -> dict:
    """Traduit un schéma d'arguments au format attendu par Gemini."""
    out: dict = {}
    for key, value in spec.items():
        if key == "type":
            out[key] = str(value).upper()
        elif key == "properties":
            out[key] = {name: _schema(sub) for name, sub in value.items()}
        elif key == "items":
            out[key] = _schema(value)
        elif key in ("description", "enum") or (key == "required" and value):
            out[key] = value
    return out


def to_declarations(tools: list[dict]) -> list[dict]:
    out = []
    for tool in tools:
        fn = tool["function"]
        decl = {"name": fn["name"], "description": fn["description"]}
        params = fn.get("parameters") or {}
        if params.get("properties"):
            decl["parameters"] = _schema(params)
        out.append(decl)
    return out


def to_contents(messages: list[dict]) -> tuple[str, list[dict]]:
    """Sépare les consignes et traduit l'historique en tours « user » / « model »."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system" and m.get("content"))
    contents: list[dict] = []
    # Appels d'outils du modèle qui attendent encore leur résultat : (nom, identifiant).
    pending: list[tuple[str, str | None]] = []

    def add(role: str, parts: list[dict]) -> None:
        if not parts:
            return
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": list(parts)})

    def answer(name: str, call_id: str | None, result: str) -> None:
        response: dict = {"name": name, "response": {"result": result}}
        if call_id:
            response["id"] = call_id
        add("user", [{"functionResponse": response}])

    def close_pending() -> None:
        # Tour coupé en route : Gemini exige quand même un résultat pour chaque appel.
        while pending:
            answer(*pending.pop(0), "Interrompu avant la fin.")

    for m in messages:
        role = m["role"]
        if role == "user":
            close_pending()
            if m.get("content"):
                add("user", [{"text": m["content"]}])
        elif role == "assistant":
            close_pending()
            parts = m.get("_gemini_parts")
            if not parts:
                parts = [{"text": m["content"]}] if m.get("content") else []
                for i, call in enumerate(m.get("tool_calls") or []):
                    fn = call.get("function") or {}
                    part: dict = {"functionCall": {"name": fn.get("name", ""), "args": fn.get("arguments") or {}}}
                    if i == 0:
                        part["thoughtSignature"] = _NO_SIGNATURE
                    parts.append(part)
            pending = [(p["functionCall"].get("name", ""), p["functionCall"].get("id")) for p in parts if "functionCall" in p]
            add("model", parts)
        elif role == "tool":
            name, call_id = pending.pop(0) if pending else (m.get("tool_name", ""), None)
            answer(name or m.get("tool_name", ""), call_id, m.get("content", ""))
    close_pending()
    return system, contents


def _merge_parts(parts: list[dict]) -> list[dict]:
    """Recolle les morceaux de texte reçus au fil de l'eau, sans toucher aux parties signées."""
    out: list[dict] = []
    for part in parts:
        plain = set(part) == {"text"}
        if plain and out and set(out[-1]) == {"text"}:
            out[-1] = {"text": out[-1]["text"] + part["text"]}
        elif not (plain and not part["text"]):
            out.append(part)
    return out


def _error_message(body: str) -> str:
    try:
        return str(json.loads(body)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return body[:200]


class GeminiLLM:
    def __init__(self, cfg: Config, http: httpx.AsyncClient, store: Store):
        self.url = cfg.gemini_url
        self.models = list(cfg.gemini_models) or ["gemini-flash-latest"]
        self.http = http
        self.store = store
        # Modèle qui a répondu en dernier : on recommence par lui pendant dix minutes.
        self._current = 0
        self._current_until = 0.0
        self._send_thinking = True
        self._health: tuple[float, str, dict] | None = None

    def key(self) -> str:
        return self.store.gemini_key()

    @property
    def model(self) -> str:
        return self.models[self._start_index()]

    def _start_index(self) -> int:
        return self._current if time.monotonic() < self._current_until else 0

    async def check_key(self, key: str) -> str | None:
        """Interroge Google sans consommer de quota. Renvoie None si la clé est acceptée, sinon l'erreur."""
        try:
            r = await self.http.get(f"{self.url}/v1beta/models", params={"pageSize": 1}, headers={"x-goog-api-key": key}, timeout=8)
        except httpx.HTTPError:
            return DOWN
        if r.status_code in (400, 401, 403):
            return BAD_KEY
        if r.status_code >= 400 and r.status_code != 429:
            return f"Gemini a répondu une erreur {r.status_code}."
        return None

    async def health(self) -> dict:
        key = self.key()
        if not key:
            return {"ok": False, "model": self.model, "error": NO_KEY}
        now = time.monotonic()
        if self._health and self._health[1] == key and now < self._health[0]:
            return {**self._health[2], "model": self.model}
        error = await self.check_key(key)
        result = {"ok": error is None, "model": self.model, **({"error": error} if error else {})}
        self._health = (now + (120 if error is None else 15), key, result)
        return result

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[tuple[str, object]]:
        """Produit ("text", morceau), ("tool", (nom, arguments)) puis ("meta", {…}) à garder dans l'historique."""
        key = self.key()
        if not key:
            raise LLMError(NO_KEY)
        system, contents = to_contents(messages)
        body: dict = {"contents": contents, "generationConfig": {"temperature": 0.4}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        declarations = to_declarations(tools)
        if declarations:
            body["tools"] = [{"functionDeclarations": declarations}]

        start = self._start_index()
        order = list(range(start, len(self.models))) + list(range(start))
        reasons: list[str] = []
        for index in order:
            try:
                async for item in self._stream_model(self.models[index], key, body):
                    yield item
            except _TryNext as e:
                log.warning("Gemini %s indisponible (%s), essai du modèle suivant.", self.models[index], e.reason)
                reasons.append(e.reason)
                continue
            self._current, self._current_until = index, time.monotonic() + 600
            return
        raise LLMError(QUOTA if reasons and all(r == "quota" for r in reasons) else DOWN)

    async def _stream_model(self, model: str, key: str, body: dict):
        try:
            async for item in self._request(model, key, body, self._send_thinking):
                yield item
        except _ThinkingRefused:
            self._send_thinking = False
            async for item in self._request(model, key, body, False):
                yield item

    async def _request(self, model: str, key: str, body: dict, thinking: bool):
        if thinking:
            # Réflexion courte : à l'oral, la rapidité compte plus qu'un long raisonnement.
            body = {**body, "generationConfig": {**body["generationConfig"], "thinkingConfig": {"thinkingLevel": "low"}}}
        url = f"{self.url}/v1beta/models/{model}:streamGenerateContent"
        parts: list[dict] = []
        started = False
        try:
            async with self.http.stream(
                "POST", url, params={"alt": "sse"}, json=body, headers={"x-goog-api-key": key}, timeout=httpx.Timeout(40, connect=6)
            ) as r:
                if r.status_code >= 400:
                    message = _error_message((await r.aread()).decode("utf-8", "replace"))
                    if r.status_code == 429:
                        raise _TryNext("quota")
                    if r.status_code in (401, 403) or "api key" in message.lower():
                        raise LLMError(BAD_KEY)
                    if r.status_code == 400 and thinking:
                        raise _ThinkingRefused()
                    if r.status_code == 404 or r.status_code >= 500:
                        raise _TryNext(f"erreur {r.status_code}")
                    raise LLMError(f"Gemini a répondu une erreur {r.status_code} : {message[:200]}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    obj = json.loads(data)
                    if obj.get("error"):
                        raise LLMError(f"Gemini : {str(obj['error'].get('message', ''))[:200]}")
                    if (obj.get("promptFeedback") or {}).get("blockReason"):
                        raise LLMError("Gemini a refusé de répondre à cette demande.")
                    for candidate in obj.get("candidates") or []:
                        for part in (candidate.get("content") or {}).get("parts") or []:
                            if part.get("thought"):
                                continue
                            parts.append(part)
                            if part.get("text"):
                                started = True
                                yield ("text", part["text"])
                            call = part.get("functionCall")
                            if call:
                                started = True
                                args = call.get("args")
                                yield ("tool", (call.get("name", ""), args if isinstance(args, dict) else {}))
        except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as e:
            if started:
                raise LLMError("La réponse de Gemini a été coupée en route.") from e
            raise _TryNext("pas de réponse") from e
        yield ("meta", {"_gemini_parts": _merge_parts(parts)})


class _ThinkingRefused(Exception):
    pass
