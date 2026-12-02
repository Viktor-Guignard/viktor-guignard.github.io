"""Faux serveur Gemini pour les tests : même format de flux que l'API de Google."""

from __future__ import annotations

import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

KEY = "AIzaTestKey_0123456789abcdefghij"


def create_fake_gemini(
    busy: tuple[str, ...] = (), missing: tuple[str, ...] = (), reject_thinking: bool = False, all_quota: bool = False
) -> FastAPI:
    app = FastAPI()
    app.state.requests = []

    def refuse(status: int, message: str, code: str) -> JSONResponse:
        return JSONResponse({"error": {"code": status, "message": message, "status": code}}, status_code=status)

    def key_error(request: Request) -> JSONResponse | None:
        if request.headers.get("x-goog-api-key") != KEY:
            return refuse(400, "API key not valid. Please pass a valid API key.", "INVALID_ARGUMENT")
        return None

    @app.get("/v1beta/models")
    async def models(request: Request):
        return key_error(request) or {"models": [{"name": "models/gemini-test"}]}

    @app.post("/v1beta/models/{name}")
    async def generate(name: str, request: Request):
        model, _, method = name.partition(":")
        body = await request.json()
        app.state.requests.append({"model": model, "body": body})
        if err := key_error(request):
            return err
        if method != "streamGenerateContent" or request.query_params.get("alt") != "sse":
            return refuse(404, "unknown method", "NOT_FOUND")
        if all_quota or model in busy:
            return refuse(429, "Quota exceeded for this model.", "RESOURCE_EXHAUSTED")
        if model in missing:
            return refuse(404, f"models/{model} is not found.", "NOT_FOUND")
        if reject_thinking and "thinkingConfig" in body.get("generationConfig", {}):
            return refuse(400, "Thinking level is not supported for this model.", "INVALID_ARGUMENT")

        # Comme la vraie API : les tours alternent, et chaque appel d'outil reçoit son résultat.
        contents = body["contents"]
        for prev, cur in zip(contents, contents[1:]):
            if prev["role"] == cur["role"]:
                return refuse(400, "Please ensure that roles alternate.", "INVALID_ARGUMENT")
            calls = [p for p in prev["parts"] if "functionCall" in p]
            if calls:
                answers = [p for p in cur["parts"] if "functionResponse" in p]
                if len(answers) != len(calls) or not prev["parts"][[("functionCall" in p) for p in prev["parts"]].index(True)].get("thoughtSignature"):
                    return refuse(400, "Function call is missing its response or its thought signature.", "INVALID_ARGUMENT")

        last = contents[-1]["parts"]
        parts: list[dict] = []

        def say(*chunks: str) -> None:
            parts.extend({"text": c} for c in chunks)

        def call(tool: str, **args) -> None:
            first = not any("functionCall" in p for p in parts)
            parts.append({"functionCall": {"name": tool, "args": args, "id": f"call-{len(parts)}"}, **({"thoughtSignature": "sig-123"} if first else {})})

        if any("functionResponse" in p for p in last):
            result = last[-1]["functionResponse"]["response"]["result"]
            say("C'est fait. ", result)
        else:
            text = last[-1].get("text", "").lower()
            system = body.get("systemInstruction", {}).get("parts", [{}])[0].get("text", "")
            if "graphique" in text:
                call("show_chart", title="Villes", bars=[{"label": "Paris", "value": 2.1}, {"label": "Lyon", "value": 0.5}], unit="millions")
            elif "retiens" in text:
                call("remember", fact="Son frère s'appelle Malo.")
            elif "mon frère" in text:
                say("Ton frère s'appelle Malo." if "Malo" in system else "Je ne sais pas.")
            elif "oublie" in text:
                call("forget", about="frère")
            elif "rappelle" in text:
                call("add_reminder", text="Sortir le linge", in_minutes=20)
            elif "quels rappels" in text:
                call("list_reminders")
            elif "annule" in text:
                call("cancel_reminder", about="linge")
            elif "deux choses" in text:
                call("show_clock")
                call("disk_space")
            elif "revoir" in text:
                say("À plus ", "tard.")
                call("hang_up")
            else:
                parts.append({"text": "réflexion interne", "thought": True})
                say("Bonjour. Ici le cerveau ", "en ligne, tout fonctionne.")

        async def stream():
            for part in parts:
                chunk = {"candidates": [{"content": {"role": "model", "parts": [part]}}]}
                yield "data: " + json.dumps(chunk) + "\r\n\r\n"
            yield "data: " + json.dumps({"candidates": [{"content": {"role": "model", "parts": [{"text": ""}]}, "finishReason": "STOP"}]}) + "\r\n\r\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app
