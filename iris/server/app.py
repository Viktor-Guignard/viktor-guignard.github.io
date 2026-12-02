"""Serveur local d'IRIS : sert l'interface et relie le micro, le modèle, les outils et la voix."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlparse

import httpx
import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .brain import Brain
from .config import ROOT, Config, load_config
from .llm import LLMError, SentenceSplitter
from .prompt import build_system_prompt
from .reminders import Reminders
from .store import Store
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


_KEY_FORMAT = re.compile(r"^[A-Za-z0-9_\-.]{20,200}$")


async def notify_mac(title: str, message: str, speak: bool) -> None:
    """Notification macOS, et lecture à voix haute si aucune fenêtre d'IRIS n'est ouverte."""
    if sys.platform != "darwin":
        return
    # Le texte passe en argument, jamais dans le script : il ne peut pas être exécuté.
    script = ["-e", "on run argv", "-e", "display notification (item 1 of argv) with title (item 2 of argv) sound name \"Glass\"", "-e", "end run"]
    with suppress(Exception):
        proc = await asyncio.create_subprocess_exec("osascript", *script, message, title, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.wait(), 5)
    if speak:
        with suppress(Exception):
            proc = await asyncio.create_subprocess_exec("say", "-f", "-", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await asyncio.wait_for(proc.communicate(message.encode("utf-8")), 30)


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
        app.state.store = Store(cfg.data_dir)
        app.state.llm = Brain(cfg, app.state.http, app.state.store)
        app.state.sessions = set()

        async def deliver(item: dict, late: bool) -> None:
            spoken = f"Rappel{' en retard' if late else ''} : {item['text']}"
            sessions = list(app.state.sessions)
            await asyncio.gather(*(s.announce("Rappel", item["text"], spoken) for s in sessions), return_exceptions=True)
            await notify_mac(cfg.name, spoken, speak=not sessions)

        app.state.reminders = Reminders(app.state.store, deliver)
        ticker = asyncio.create_task(app.state.reminders.run())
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
        ticker.cancel()
        with suppress(asyncio.CancelledError):
            await ticker
        await app.state.http.aclose()

    app = FastAPI(title="IRIS", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/api/health")
    async def health():
        s = app.state
        return {
            "name": cfg.name,
            "llm": await s.llm.health(),
            "gemini_key": bool(s.store.gemini_key()),
            "stt": {"backend": s.stt.backend, "ready": bool(getattr(s.stt, "ready", False))},
            "tts": {"backend": s.tts.backend, "voice": getattr(s.tts, "voice", None)},
        }

    @app.post("/api/gemini-key")
    async def set_gemini_key(request: Request):
        """Enregistre la clé Gemini collée dans Réglages, après l'avoir fait vérifier par Google."""
        if not origin_allowed(request.headers.get("origin")) or "application/json" not in request.headers.get("content-type", ""):
            return JSONResponse({"ok": False, "error": "Demande refusée."}, status_code=403)
        try:
            key = str((await request.json()).get("key") or "").strip()
        except Exception:
            key = ""
        if not _KEY_FORMAT.match(key):
            return JSONResponse({"ok": False, "error": "Cette clé n'a pas la bonne forme. Copie-la en entier depuis Google AI Studio."}, status_code=400)
        error = await app.state.llm.gemini.check_key(key)
        if error:
            return JSONResponse({"ok": False, "error": error}, status_code=400)
        app.state.store.set_gemini_key(key)
        return {"ok": True}

    @app.delete("/api/gemini-key")
    async def delete_gemini_key(request: Request):
        if not origin_allowed(request.headers.get("origin")):
            return JSONResponse({"ok": False, "error": "Demande refusée."}, status_code=403)
        app.state.store.clear_gemini_key()
        return {"ok": True}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        if not origin_allowed(ws.headers.get("origin")):
            await ws.close(code=1008)
            return
        await ws.accept()
        session = Session(ws, app)
        app.state.sessions.add(session)
        try:
            await session.loop()
        except WebSocketDisconnect:
            pass
        finally:
            app.state.sessions.discard(session)
            await session.cancel_turn()

    app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
    return app


class Session:
    """Une conversation : un navigateur connecté, son historique et le tour de parole en cours."""

    def __init__(self, ws: WebSocket, app: FastAPI):
        self.ws = ws
        self.cfg: Config = app.state.cfg
        self.llm: Brain = app.state.llm
        self.store: Store = app.state.store
        self.stt = app.state.stt
        self.tts = app.state.tts
        self.history: list[dict] = []
        self.turn: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self.tools = ToolContext(
            http=app.state.http, language=self.cfg.language, card=self._card, ui=self._ui, store=self.store, reminders=app.state.reminders
        )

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

    async def announce(self, title: str, body: str, spoken: str) -> None:
        """Annonce venue du serveur (rappel) : une carte et une phrase dite, hors de tout tour de parole."""
        for _ in range(600):
            if not (self.turn and not self.turn.done()):
                break
            await asyncio.sleep(0.1)
        await self._card("note", title, {"text": body})
        await self.send(type="agent", text=spoken)
        try:
            wav = await self.tts.synth(clean_for_speech(spoken))
        except Exception:
            await self.send(type="say", text=spoken)
            return
        await self.send_audio(spoken, wav)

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
                system = build_system_prompt(self.cfg, facts=self.store.facts())
                messages = [{"role": "system", "content": system}, *trim_history(self.history)]
                parts: list[str] = []
                calls: list[tuple[str, dict]] = []
                extra: dict = {}
                splitter = SentenceSplitter()
                async for kind, payload in self.llm.stream(messages, TOOL_SPECS):
                    if kind == "text":
                        parts.append(payload)
                        for sentence in splitter.feed(payload):
                            sentences.put_nowait(sentence)
                    elif kind == "tool":
                        calls.append(payload)
                    elif kind == "meta":
                        # Notes propres au cerveau utilisé, à lui renvoyer telles quelles au tour suivant.
                        extra = payload
                for sentence in splitter.flush():
                    sentences.put_nowait(sentence)

                full = "".join(parts).strip()
                reply: dict = {"role": "assistant", "content": full, **extra}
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
