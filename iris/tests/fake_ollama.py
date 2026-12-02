"""Faux serveur Ollama pour les tests : répond selon des mots-clés, dans le vrai format de flux."""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

MODEL = "qwen3:14b"


def create_fake_ollama(reject_think: bool = False) -> FastAPI:
    app = FastAPI()
    app.state.requests = []

    @app.get("/api/tags")
    async def tags():
        return {"models": [{"name": MODEL}]}

    @app.post("/api/chat")
    async def chat(request: Request):
        payload = await request.json()
        app.state.requests.append(payload)
        if reject_think and "think" in payload:
            return JSONResponse({"error": f'"{payload["model"]}" does not support thinking'}, status_code=400)
        if payload["model"] != MODEL:
            return JSONResponse({"error": "model not found"}, status_code=404)

        last = payload["messages"][-1]
        chunks: list[dict] = []

        def say(*parts: str) -> None:
            chunks.extend({"content": p} for p in parts)

        def call(name: str, **arguments) -> None:
            chunks.append({"content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]})

        if last["role"] == "tool":
            say("Voilà, c'est ", "à l'écran. ", "Autre chose ?")
        else:
            text = last["content"].lower()
            if "heure" in text:
                call("show_clock")
            elif "disque" in text:
                call("disk_space")
            elif "graphique" in text:
                call("show_chart", title="Villes", bars=[{"label": "Paris", "value": 2.1}, {"label": "Lyon", "value": 0.5}], unit="millions")
            elif "minuteur" in text:
                call("start_timer", seconds=2, label="Test")
            elif "revoir" in text:
                say("À plus ", "tard.")
                call("hang_up")
            elif "réfléchis" in text:
                say("<thi", "nk>Je dois répondre brièvement.</th", "ink>Quarante-deux, ", "évidemment.")
            elif "inconnu" in text:
                call("outil_qui_n_existe_pas")
            else:
                say("Bonjour. Je suis là, ", "et tout fonctionne. ", "Que puis-je faire pour toi ?")

        async def body():
            for chunk in chunks:
                yield json.dumps({"model": MODEL, "message": {"role": "assistant", **chunk}, "done": False}) + "\n"
            yield json.dumps({"model": MODEL, "message": {"role": "assistant", "content": ""}, "done": True}) + "\n"

        return StreamingResponse(body(), media_type="application/x-ndjson")

    return app
