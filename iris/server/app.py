"""Serveur local d'IRIS : sert l'interface et relie le micro, le modèle, les outils et la voix."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlparse

import httpx
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from .config import ROOT, Config, load_config
from .llm import LLMError, OllamaLLM, SentenceSplitter
from .prompt import build_system_prompt
from .stt import SAMPLE_RATE, make_stt
from .tools import TOOL_SPECS, ToolContext, run_tool
from .tts import clean_for_speech, make_tts

log = logging.getLogger("iris")

MAX_TOOL_ROUNDS = 6
HISTORY_LIMIT = 40
# Refuse les enregistrements de plus de 60 secondes (16 kHz, 16 bits).
MAX_AUDIO_BYTES = 60 * SAMPLE_RATE * 2

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def origin_allowed(origin: str | None) -> bool:
    """N'accepte que l'interface servie par ce serveur : aucun autre site ne peut piloter IRIS."""
    if not origin:
        return True
    return (urlparse(origin).hostname or "") in _LOCAL_HOSTS


def trim_history(history: list[dict]) -> list[dict]:
    """Garde les derniers échanges, en commençant toujours par un message de l'utilisateur."""
    recent = history[-HISTORY_LIMIT:]
    for i, msg in enumerate(recent):
        if msg["role"] == "user":
            return recent[i:]
    return recent[-1:] if recent else []


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.cfg = cfg
        app.state.http = httpx.AsyncClient()
        app.state.llm = OllamaLLM(cfg, app.state.http)
        app.state.stt = make_stt(cfg)
        app.state.tts = make_tts(cfg)

        def warm() -> None:
            try:
                app.state.stt.warmup()
                log.info("Écoute prête.")
            except Exception:
                log.exception("Impossible de charger le modèle d'écoute")

        threading.Thread(target=warm, daemon=True).start()
        yield
        await app.state.http.aclose()

    app = FastAPI(title="IRIS", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/api/health")
    async def health():
        s = app.state
        return {
            "name": cfg.name,
            "llm": await s.llm.health(),
            "stt": {"backend": s.stt.backend, "ready": bool(getattr(s.stt, "ready", False))},
            "tts": {"backend": s.tts.backend, "voice": getattr(s.tts, "voice", None)},
        }

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if not origin_allowed(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept()
        session = Session(ws, app)
        try:
            await session.loop()
        except WebSocketDisconnect:
            pass
        finally:
            await session.cancel_turn()

    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
    return app


class Session:
    """Une conversation : un navigateur connecté, son historique et le tour de parole en cours."""

    def __init__(self, ws: WebSocket, app: FastAPI):
        self.ws = ws
        self.cfg: Config = app.state.cfg
        self.llm: OllamaLLM = app.state.llm
        self.stt = app.state.stt
        self.tts = app.state.tts
        self.history: list[dict] = []
        self.turn: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self.tools = ToolContext(http=app.state.http, language=self.cfg.language, card=self._card, ui=self._ui)

    # ----- envoi vers le navigateur -----

    async def send(self, **msg) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(msg, ensure_ascii=False))

    async def send_audio(self, text: str, wav: bytes) -> None:
        # L'annonce et le son partent ensemble, sans autre message entre les deux.
        async with self._send_lock:
            await self.ws.send_text(json.dumps({"type": "audio", "text": text}, ensure_ascii=False))
            await self.ws.send_bytes(wav)

    async def _card(self, kind: str, title: str, data: dict) -> None:
        await self.send(type="card", kind=kind, title=title, data=data)

    async def _ui(self, action: str, **params) -> None:
        await self.send(type="ui", action=action, **params)

    # ----- réception -----

    async def loop(self) -> None:
        await self.send(type="hello", name=self.cfg.name)
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                raise WebSocketDisconnect()
            if msg.get("bytes") is not None:
                self._start(self._audio_turn(msg["bytes"]))
                continue
            try:
                data = json.loads(msg.get("text") or "{}")
            except json.JSONDecodeError:
                continue
            kind = data.get("type")
            if kind == "text":
                text = str(data.get("text") or "").strip()[:2000]
                if text:
                    self._start(self._text_turn(text, echo=False))
            elif kind == "event":
                text = str(data.get("text") or "").strip()[:300]
                if text:
                    self._start(self._text_turn(f"[événement] {text}", echo=False))
            elif kind == "interrupt":
                await self.cancel_turn()
                await self.send(type="interrupted")
            elif kind == "reset":
                await self.cancel_turn()
                self.history.clear()
                await self.send(type="interrupted")

    def _start(self, coro) -> None:
        """Lance un tour de parole, sauf si un autre est déjà en cours."""
        if self.turn and not self.turn.done():
            coro.close()
            return
        self.turn = asyncio.create_task(self._guard(coro))

    async def cancel_turn(self) -> None:
        if self.turn and not self.turn.done():
            self.turn.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self.turn
        self.turn = None

    async def _guard(self, coro) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except LLMError as e:
            await self._fail(str(e))
        except WebSocketDisconnect:
            pass
        except Exception:
            log.exception("Tour de parole en échec")
            await self._fail("Une erreur est survenue. Le détail est dans le terminal.")

    async def _fail(self, message: str) -> None:
        with suppress(Exception):
            await self.send(type="error", message=message)
            await self.send(type="turn_end", hangup=False)

    # ----- tours de parole -----

    async def _audio_turn(self, data: bytes) -> None:
        if len(data) < SAMPLE_RATE // 2 or len(data) > MAX_AUDIO_BYTES:
            await self.send(type="turn_end", hangup=False, empty=True)
            return
        await self.send(type="state", state="transcribing")
        pcm = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        text = await asyncio.to_thread(self.stt.transcribe, pcm)
        if not text:
            await self.send(type="turn_end", hangup=False, empty=True)
            return
        await self._text_turn(text, echo=True)

    async def _text_turn(self, text: str, echo: bool) -> None:
        if echo:
            await self.send(type="user", text=text)
        self.history.append({"role": "user", "content": text})
        await self.send(type="state", state="thinking")

        sentences: asyncio.Queue[str | None] = asyncio.Queue()
        speaker = asyncio.create_task(self._speak(sentences))
        hangup = False
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                messages = [{"role": "system", "content": build_system_prompt(self.cfg)}, *trim_history(self.history)]
                parts: list[str] = []
                calls: list[tuple[str, dict]] = []
                splitter = SentenceSplitter()
                async for kind, payload in self.llm.stream(messages, TOOL_SPECS):
                    if kind == "text":
                        parts.append(payload)
                        for sentence in splitter.feed(payload):
                            sentences.put_nowait(sentence)
                    else:
                        calls.append(payload)
                for sentence in splitter.flush():
                    sentences.put_nowait(sentence)

                full = "".join(parts).strip()
                reply: dict = {"role": "assistant", "content": full}
                if calls:
                    reply["tool_calls"] = [{"function": {"name": n, "arguments": a}} for n, a in calls]
                self.history.append(reply)
                if full:
                    await self.send(type="agent", text=full)
                if not calls:
                    break

                for name, args in calls:
                    await self.send(type="tool", name=name)
                    result = await run_tool(name, args, self.tools)
                    hangup = hangup or name == "hang_up"
                    self.history.append({"role": "tool", "tool_name": name, "content": result})
                if hangup:
                    break
        except BaseException:
            speaker.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await speaker
            raise
        sentences.put_nowait(None)
        await speaker
        await self.send(type="turn_end", hangup=hangup)

    async def _speak(self, sentences: asyncio.Queue) -> None:
        """Synthétise les phrases une à une, dans l'ordre, pendant que le modèle continue d'écrire."""
        while (sentence := await sentences.get()) is not None:
            spoken = clean_for_speech(sentence)
            if not spoken:
                continue
            try:
                wav = await self.tts.synth(spoken)
            except Exception as e:
                log.warning("Voix indisponible (%s) : le navigateur lira le texte.", e)
                await self.send(type="say", text=spoken)
                continue
            await self.send_audio(spoken, wav)
