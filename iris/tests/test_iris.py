from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
from datetime import datetime, timedelta

import httpx
import numpy as np
import pytest
import uvicorn
from fastapi.testclient import TestClient

from server.app import create_app, origin_allowed, trim_history
from server.config import Config
from server.gemini import to_contents, to_declarations
from server.llm import SentenceSplitter, ThinkFilter
from server.prompt import build_system_prompt, french_now
from server.reminders import Reminders, describe, next_occurrence, parse_when
from server.stt import is_phantom
from server.store import Store
from server.tools import parse_bars, parse_battery, weather_lookup, wiki_lookup
from server.tts import clean_for_speech, parse_voices, pick_voice
from tests.fake_gemini import KEY, create_fake_gemini
from tests.fake_ollama import create_fake_ollama

# ---------- Morceaux isolés ----------


def test_think_filter_removes_block_split_across_chunks():
    f = ThinkFilter()
    out = "".join(f.feed(c) for c in ["Bon<thi", "nk>secret</th", "ink>jour", " !"]) + f.flush()
    assert out == "Bonjour !"


def test_think_filter_keeps_plain_text_and_stray_bracket():
    f = ThinkFilter()
    assert "".join(f.feed(c) for c in ["2 < 3 et ", "a<b"]) + f.flush() == "2 < 3 et a<b"


def test_think_filter_drops_unclosed_block():
    f = ThinkFilter()
    assert f.feed("Oui. <think>jamais fermé") + f.flush() == "Oui. "


def test_sentence_splitter_streams_whole_sentences():
    s = SentenceSplitter(min_len=10)
    out = []
    for chunk in ["Il fait 3.5 deg", "rés à Lyon. Demain", ", il pleut ! Fin"]:
        out += s.feed(chunk)
    out += s.flush()
    assert out == ["Il fait 3.5 degrés à Lyon.", "Demain, il pleut !", "Fin"]


def test_sentence_splitter_merges_very_short_sentences():
    s = SentenceSplitter(min_len=24)
    assert s.feed("Oui. Bien sûr, je m'en occupe. ") == ["Oui. Bien sûr, je m'en occupe."]


SAY_LISTING = """\
Albert              en_US    # Hello! My name is Albert.
Amélie              fr_CA    # Bonjour! Je m’appelle Amélie.
Eddy (français (France)) fr_FR    # Bonjour ! Je m’appelle Eddy.
Thomas              fr_FR    # Bonjour, je m’appelle Thomas.
Audrey (Enhanced)   fr_FR    # Bonjour, je m’appelle Audrey.
Samantha            en_US    # Hello! My name is Samantha.
"""


def test_parse_voices_handles_names_with_spaces():
    assert ("Audrey (Enhanced)", "fr_FR") in parse_voices(SAY_LISTING)
    assert ("Eddy (français (France))", "fr_FR") in parse_voices(SAY_LISTING)


def test_pick_voice_prefers_enhanced_then_france():
    assert pick_voice(SAY_LISTING, "fr") == "Audrey (Enhanced)"
    without_enhanced = "\n".join(line for line in SAY_LISTING.splitlines() if "Enhanced" not in line)
    assert pick_voice(without_enhanced, "fr") == "Thomas"
    assert pick_voice(SAY_LISTING, "de") is None


def test_pick_voice_prefers_premium():
    assert pick_voice(SAY_LISTING + "Aurélie (Premium)   fr_FR    # Bonjour.\n", "fr") == "Aurélie (Premium)"


def test_clean_for_speech_strips_markup():
    assert clean_for_speech("**Voilà** : voir [la page](https://x.fr) 🙂 `code`") == "Voilà : voir la page code"


def test_phantom_transcripts_are_dropped():
    assert is_phantom("Sous-titres réalisés par la communauté d'Amara.org")
    assert is_phantom(" Merci. ")
    assert not is_phantom("Merci de lancer un minuteur")


def test_parse_battery():
    out = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=123)\t83%; discharging; 5:12 remaining present: true"
    assert parse_battery(out) == "Batterie à 83 %, sur batterie."
    assert parse_battery("Now drawing from 'AC Power'") is None


def test_parse_bars_accepts_list_and_text():
    assert parse_bars({"bars": [{"label": "A", "value": "2"}, {"label": "", "value": 1}, "x"]}) == [{"label": "A", "value": 2.0}]
    assert parse_bars({"data": "Paris=2,1; Lyon=0.5; raté"}) == [{"label": "Paris", "value": 2.1}, {"label": "Lyon", "value": 0.5}]


def test_trim_history_starts_on_user_message():
    history = [{"role": "tool", "content": "x"}, {"role": "assistant", "content": "y"}, {"role": "user", "content": "z"}]
    assert trim_history(history) == history[2:]


def test_origin_check_blocks_other_sites():
    assert origin_allowed(None)
    assert origin_allowed("http://localhost:8765")
    assert origin_allowed("http://127.0.0.1:8765")
    assert not origin_allowed("https://exemple.com")
    assert not origin_allowed("http://localhost.exemple.com")


def test_prompt_contains_date_and_name():
    cfg = Config(name="IRIS", user_name="Sam")
    prompt = build_system_prompt(cfg, datetime(2026, 12, 1, 9, 5))
    assert "mardi 1er décembre 2026, 9 h 05" in prompt
    assert "Sam" in prompt
    assert french_now(datetime(2026, 12, 2, 17, 30)) == "mercredi 2 décembre 2026, 17 h 30"


async def test_wiki_lookup_parses_response():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "fr.wikipedia.org"
        assert request.url.params["gsrsearch"] == "Tour Eiffel"
        return httpx.Response(200, json={"query": {"pages": {"1": {"title": "Tour Eiffel", "extract": "Une tour. ", "fullurl": "https://fr.wikipedia.org/wiki/Tour_Eiffel", "thumbnail": {"source": "https://upload.wikimedia.org/t.jpg"}}}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        page = await wiki_lookup(http, "Tour Eiffel")
    assert page == {"title": "Tour Eiffel", "extract": "Une tour.", "url": "https://fr.wikipedia.org/wiki/Tour_Eiffel", "thumb": "https://upload.wikimedia.org/t.jpg"}


async def test_wiki_lookup_returns_none_without_result():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"batchcomplete": ""}))) as http:
        assert await wiki_lookup(http, "zzzz") is None


async def test_weather_lookup_parses_response():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("geocoding"):
            return httpx.Response(200, json={"results": [{"name": "Lyon", "country": "France", "latitude": 45.75, "longitude": 4.85}]})
        return httpx.Response(200, json={
            "current": {"temperature_2m": 6.6, "apparent_temperature": 3.2, "weather_code": 2, "wind_speed_10m": 13.7},
            "daily": {"time": ["2026-12-02", "2026-12-03"], "weather_code": [2, 61], "temperature_2m_max": [8.4, 9.1], "temperature_2m_min": [2.6, 4.0]},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        w = await weather_lookup(http, "Lyon")
    assert (w["temp"], w["feels"], w["desc"], w["wind"]) == (7, 3, "partiellement nuageux", 14)
    assert w["days"] == [
        {"day": "aujourd'hui", "desc": "partiellement nuageux", "min": 3, "max": 8},
        {"day": "jeudi", "desc": "pluie faible", "min": 4, "max": 9},
    ]


async def test_weather_lookup_unknown_city():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))) as http:
        assert await weather_lookup(http, "Nullepart") is None


# ---------- Bout en bout, avec un faux Ollama ----------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    return server, f"http://127.0.0.1:{port}"


@pytest.fixture
def ollama():
    app = create_fake_ollama()
    server, url = _serve(app)
    yield app, url
    server.should_exit = True


def _client(url: str, **overrides) -> TestClient:
    # Chaque test a son propre dossier de données : rien n'est écrit dans ~/.iris.
    overrides.setdefault("data_dir", tempfile.mkdtemp(prefix="iris-test-"))
    overrides.setdefault("llm_provider", "ollama")
    cfg = Config(llm_url=url, mock=True, **overrides)
    return TestClient(create_app(cfg))


def _collect(ws) -> list:
    """Lit les messages jusqu'à la fin du tour ; les sons deviennent ("wav", taille)."""
    out = []
    while True:
        msg = ws.receive()
        if msg.get("bytes") is not None:
            out.append(("wav", len(msg["bytes"])))
            continue
        data = json.loads(msg["text"])
        out.append(data)
        if data["type"] == "turn_end":
            return out


def _types(messages) -> list[str]:
    return [m[0] if isinstance(m, tuple) else m["type"] for m in messages]


def test_health_reports_model(ollama):
    _, url = ollama
    with _client(url) as client:
        health = client.get("/api/health").json()
        assert health["llm"] == {"ok": True, "model": "qwen3:14b", "provider": "ollama"}
        assert health["tts"]["backend"] == "mock"
    with _client(url, llm_model="absent:1b") as client:
        assert "ollama pull absent:1b" in client.get("/api/health").json()["llm"]["error"]


def test_health_when_ollama_is_down():
    with _client(f"http://127.0.0.1:{_free_port()}") as client:
        llm = client.get("/api/health").json()["llm"]
        assert llm["ok"] is False and "(Ollama) ne répond pas" in llm["error"]


def test_static_interface_is_served(ollama):
    _, url = ollama
    with _client(url) as client:
        assert "<title>IRIS</title>" in client.get("/").text
        assert client.get("/assets/iris.js").status_code == 200
        assert client.get("/assets/capture-worklet.js").status_code == 200


def test_text_turn_streams_sentences_as_audio(ollama):
    app, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        assert json.loads(ws.receive_text()) == {"type": "hello", "name": "IRIS"}
        ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
        messages = _collect(ws)

    spoken = [m["text"] for m in messages if isinstance(m, dict) and m["type"] == "audio"]
    assert spoken == ["Bonjour. Je suis là, et tout fonctionne.", "Que puis-je faire pour toi ?"]
    # Chaque annonce est immédiatement suivie de son fichier son.
    types = _types(messages)
    assert all(types[i + 1] == "wav" for i, t in enumerate(types) if t == "audio")
    assert types[0] == "state" and types[-1] == "turn_end"
    assert {"type": "agent", "text": "Bonjour. Je suis là, et tout fonctionne. Que puis-je faire pour toi ?"} in messages
    # Le modèle reçoit les consignes, les outils et la demande de ne pas « réfléchir ».
    sent = app.state.requests[0]
    assert sent["messages"][0]["role"] == "system" and sent["think"] is False
    assert {t["function"]["name"] for t in sent["tools"]} >= {"show_note", "show_weather", "hang_up"}


def test_voice_turn_transcribes_then_answers(ollama, monkeypatch):
    monkeypatch.setenv("IRIS_MOCK_TEXT", "Combien de place sur le disque ?")
    app, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_bytes((np.zeros(16000, dtype="<i2")).tobytes())
        messages = _collect(ws)

    dicts = [m for m in messages if isinstance(m, dict)]
    assert dicts[0] == {"type": "state", "state": "transcribing"}
    assert {"type": "user", "text": "Combien de place sur le disque ?"} in dicts
    assert {"type": "tool", "name": "disk_space"} in dicts
    card = next(m for m in dicts if m["type"] == "card")
    assert card["kind"] == "stat" and card["data"]["unit"] == "Go" and int(card["data"]["value"]) >= 0
    # Le résultat de l'outil est renvoyé au modèle, qui conclut à voix haute.
    second = app.state.requests[1]["messages"]
    assert second[-1]["role"] == "tool" and "Go libres" in second[-1]["content"]
    assert second[-2]["tool_calls"][0]["function"]["name"] == "disk_space"
    assert dicts[-1] == {"type": "turn_end", "hangup": False}
    assert "wav" in _types(messages)


def test_too_short_audio_is_ignored(ollama):
    _, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_bytes(b"\x00" * 100)
        assert _collect(ws) == [{"type": "turn_end", "hangup": False, "empty": True}]


def test_chart_and_timer_cards(ollama):
    _, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Fais un graphique"}))
        chart = next(m for m in _collect(ws) if isinstance(m, dict) and m["type"] == "card")
        assert chart["kind"] == "chart" and chart["data"]["bars"][0] == {"label": "Paris", "value": 2.1}
        ws.send_text(json.dumps({"type": "text", "text": "Lance un minuteur"}))
        timer = next(m for m in _collect(ws) if isinstance(m, dict) and m["type"] == "card")
        assert timer == {"type": "card", "kind": "timer", "title": "Test", "data": {"seconds": 2}}


def test_goodbye_hangs_up(ollama):
    _, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Au revoir"}))
        messages = _collect(ws)
    assert [m["text"] for m in messages if isinstance(m, dict) and m["type"] == "audio"] == ["À plus tard."]
    assert messages[-1] == {"type": "turn_end", "hangup": True}


def test_think_block_is_never_spoken(ollama):
    _, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Réfléchis bien"}))
        messages = _collect(ws)
    assert [m["text"] for m in messages if isinstance(m, dict) and m["type"] == "audio"] == ["Quarante-deux, évidemment."]
    assert {"type": "agent", "text": "Quarante-deux, évidemment."} in messages


def test_unknown_tool_does_not_break_the_turn(ollama):
    app, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Outil inconnu"}))
        messages = _collect(ws)
    assert "n'existe pas" in app.state.requests[1]["messages"][-1]["content"]
    assert messages[-1] == {"type": "turn_end", "hangup": False}


def test_missing_model_gives_clear_error(ollama):
    _, url = ollama
    with _client(url, llm_model="absent:1b") as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
        messages = _collect(ws)
    error = next(m for m in messages if isinstance(m, dict) and m["type"] == "error")
    assert "ollama pull absent:1b" in error["message"]


def test_ollama_down_gives_clear_error():
    with _client(f"http://127.0.0.1:{_free_port()}") as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
        messages = _collect(ws)
    assert any(isinstance(m, dict) and m["type"] == "error" and "(Ollama) ne répond pas" in m["message"] for m in messages)


def test_retries_without_think_option_when_model_rejects_it():
    app = create_fake_ollama(reject_think=True)
    server, url = _serve(app)
    try:
        with _client(url) as client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
            messages = _collect(ws)
            ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
            _collect(ws)
    finally:
        server.should_exit = True
    assert not any(isinstance(m, dict) and m["type"] == "error" for m in messages)
    assert ["think" in r for r in app.state.requests] == [True, False, False]


def test_interrupt_and_reset_are_acknowledged(ollama):
    app, url = ollama
    with _client(url) as client, client.websocket_connect("/ws") as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
        _collect(ws)
        ws.send_text(json.dumps({"type": "interrupt"}))
        assert json.loads(ws.receive_text()) == {"type": "interrupted"}
        ws.send_text(json.dumps({"type": "reset"}))
        assert json.loads(ws.receive_text()) == {"type": "interrupted"}
        ws.send_text(json.dumps({"type": "text", "text": "Bonjour"}))
        _collect(ws)
    # Après « oublier la conversation », le modèle ne revoit pas les anciens messages.
    assert [m["role"] for m in app.state.requests[-1]["messages"]] == ["system", "user"]


def test_websocket_from_another_site_is_refused(ollama):
    _, url = ollama
    with _client(url) as client:
        with pytest.raises(Exception):
            with client.websocket_connect("/ws", headers={"origin": "https://exemple.com"}) as ws:
                ws.receive_text()


# ---------- Mémoire et rappels, morceaux isolés ----------


def test_store_remembers_and_forgets(tmp_path):
    store = Store(tmp_path / "data")
    assert store.facts() == []
    assert store.remember("  Son frère   s'appelle Malo. ") == "ok"
    assert store.remember("son frere s'appelle malo.") == "known"
    assert store.remember("Il aime le thé.") == "ok"
    assert Store(tmp_path / "data").facts() == ["Son frère s'appelle Malo.", "Il aime le thé."]
    assert store.forget("FRERE") == ["Son frère s'appelle Malo."]
    assert store.forget("") == [] and store.facts() == ["Il aime le thé."]


def test_store_keeps_the_key_private(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store = Store(tmp_path / "data")
    assert store.gemini_key() == ""
    store.set_gemini_key(KEY)
    assert store.gemini_key() == KEY
    assert (tmp_path / "data" / "gemini.key").stat().st_mode & 0o077 == 0
    store.clear_gemini_key()
    assert store.gemini_key() == ""


def test_parse_when_and_describe():
    now = datetime(2026, 12, 2, 21, 30)
    assert parse_when({"in_minutes": 20}, now) == datetime(2026, 12, 2, 21, 50)
    assert parse_when({"at": "2026-12-03T08:30"}, now) == datetime(2026, 12, 3, 8, 30)
    assert parse_when({"at": "demain matin"}, now) is None
    assert describe(datetime(2026, 12, 2, 22, 0), now) == "aujourd'hui à 22 h"
    assert describe(datetime(2026, 12, 3, 8, 30), now) == "demain à 8 h 30"
    assert describe(datetime(2026, 12, 7, 9, 5), now) == "lundi 7 décembre à 9 h 05"
    assert describe(datetime(2026, 12, 3, 8, 0), now, "daily") == "tous les jours à 8 h"


def test_next_occurrence_skips_weekends():
    friday = datetime(2026, 12, 4, 8, 0)
    assert next_occurrence(friday, "none", friday) is None
    assert next_occurrence(friday, "daily", friday) == datetime(2026, 12, 5, 8, 0)
    assert next_occurrence(friday, "weekdays", friday) == datetime(2026, 12, 7, 8, 0)
    assert next_occurrence(friday, "weekly", friday + timedelta(days=20)) == datetime(2026, 12, 25, 8, 0)


async def test_reminders_fire_once_and_repeat(tmp_path):
    fired = []

    async def deliver(item, late):
        fired.append((item["text"], late))

    reminders = Reminders(Store(tmp_path), deliver)
    now = datetime(2026, 12, 2, 21, 30)
    reminders.add("Sortir le linge", now + timedelta(minutes=20))
    reminders.add("Vitamines", datetime(2026, 12, 3, 8, 0), "daily")
    assert await reminders.tick(now) == [] and fired == []

    await reminders.tick(now + timedelta(minutes=20, seconds=5))
    assert fired == [("Sortir le linge", False)]
    await reminders.tick(now + timedelta(minutes=21))
    assert len(fired) == 1

    # IRIS éteinte pendant deux jours : le rappel répété sonne une fois, en retard, puis reprend son rythme.
    await reminders.tick(datetime(2026, 12, 5, 10, 0))
    assert fired[-1] == ("Vitamines", True) and len(fired) == 2
    assert [r["at"] for r in reminders.list()] == ["2026-12-06T08:00"]
    assert [r["text"] for r in reminders.cancel("vitamine")] == ["Vitamines"] and reminders.list() == []


# ---------- Gemini, morceaux isolés ----------


def test_gemini_declarations_use_google_schema():
    from server.tools import TOOL_SPECS

    decls = {d["name"]: d for d in to_declarations(TOOL_SPECS)}
    assert "parameters" not in decls["show_clock"]
    chart = decls["show_chart"]["parameters"]
    assert chart["type"] == "OBJECT" and chart["properties"]["bars"]["items"]["properties"]["value"]["type"] == "NUMBER"
    assert decls["add_reminder"]["parameters"]["properties"]["repeat"]["enum"] == ["none", "daily", "weekdays", "weekly"]


def test_gemini_contents_alternate_and_close_interrupted_calls():
    system, contents = to_contents(
        [
            {"role": "system", "content": "Consignes."},
            {"role": "user", "content": "Deux choses"},
            # Tour coupé après le premier outil : le second appel n'a jamais reçu de résultat.
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "a", "arguments": {}}}, {"function": {"name": "b", "arguments": {"x": 1}}}]},
            {"role": "tool", "tool_name": "a", "content": "fait"},
            {"role": "user", "content": "Et ensuite ?"},
        ]
    )
    assert system == "Consignes."
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    calls = contents[1]["parts"]
    assert calls[0]["thoughtSignature"] and "thoughtSignature" not in calls[1]
    answers = contents[2]["parts"]
    assert [p["functionResponse"]["name"] for p in answers[:2]] == ["a", "b"]
    assert answers[1]["functionResponse"]["response"]["result"] == "Interrompu avant la fin."
    assert answers[2] == {"text": "Et ensuite ?"}


# ---------- Bout en bout, avec un faux Gemini ----------


def _gemini_client(fake_app, monkeypatch, key: str | None = KEY, **overrides):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    server, url = _serve(fake_app)
    data_dir = tempfile.mkdtemp(prefix="iris-test-")
    if key:
        Store(data_dir).set_gemini_key(key)
    overrides.setdefault("llm_provider", "auto")
    overrides.setdefault("gemini_models", ("gemini-a", "gemini-b"))
    cfg = Config(llm_url=f"http://127.0.0.1:{_free_port()}", gemini_url=url, mock=True, data_dir=data_dir, **overrides)
    return server, TestClient(create_app(cfg))


def _ask(ws, text: str) -> list:
    ws.send_text(json.dumps({"type": "text", "text": text}))
    return _collect(ws)


def _said(messages) -> str:
    return " ".join(m["text"] for m in messages if isinstance(m, dict) and m["type"] == "agent")


def test_gemini_answers_and_keeps_tool_signatures(monkeypatch):
    fake = create_fake_gemini()
    server, client = _gemini_client(fake, monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert client.get("/api/health").json()["llm"] == {"ok": True, "model": "gemini-a", "provider": "gemini"}
            first = _ask(ws, "Bonjour")
            assert _said(first) == "Bonjour. Ici le cerveau en ligne, tout fonctionne."
            chart = _ask(ws, "Fais un graphique")
            assert any(isinstance(m, dict) and m["type"] == "card" and m["kind"] == "chart" for m in chart)
            assert "Graphique affiché." in _said(chart)
            both = _ask(ws, "Fais deux choses")
            assert [m["kind"] for m in both if isinstance(m, dict) and m["type"] == "card"] == ["clock", "stat"]
            bye = _ask(ws, "Au revoir")
            assert bye[-1] == {"type": "turn_end", "hangup": True}
    finally:
        server.should_exit = True
    assert not any(isinstance(m, dict) and m["type"] == "error" for m in first + chart + both + bye)
    sent = fake.state.requests[0]["body"]
    assert sent["systemInstruction"]["parts"][0]["text"].startswith("Tu es IRIS")
    assert sent["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert {d["name"] for d in sent["tools"][0]["functionDeclarations"]} >= {"show_chart", "remember", "add_reminder"}
    # La signature et l'identifiant de l'appel d'outil repartent tels quels au tour suivant.
    follow_up = fake.state.requests[2]["body"]["contents"]
    assert follow_up[-2]["parts"][0]["thoughtSignature"] == "sig-123"
    assert follow_up[-1]["parts"][0]["functionResponse"]["id"] == follow_up[-2]["parts"][0]["functionCall"]["id"]


def test_gemini_falls_back_to_next_model_then_sticks_to_it(monkeypatch):
    fake = create_fake_gemini(busy=("gemini-a",))
    server, client = _gemini_client(fake, monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert "tout fonctionne" in _said(_ask(ws, "Bonjour"))
            assert "tout fonctionne" in _said(_ask(ws, "Bonjour"))
    finally:
        server.should_exit = True
    assert [r["model"] for r in fake.state.requests] == ["gemini-a", "gemini-b", "gemini-b"]


def test_gemini_quota_exhausted_gives_clear_error(monkeypatch):
    server, client = _gemini_client(create_fake_gemini(all_quota=True), monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            messages = _ask(ws, "Bonjour")
    finally:
        server.should_exit = True
    assert any(isinstance(m, dict) and m["type"] == "error" and "quota gratuit" in m["message"] for m in messages)


def test_gemini_retries_without_thinking_option(monkeypatch):
    fake = create_fake_gemini(reject_thinking=True)
    server, client = _gemini_client(fake, monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert "tout fonctionne" in _said(_ask(ws, "Bonjour"))
            assert "tout fonctionne" in _said(_ask(ws, "Bonjour"))
    finally:
        server.should_exit = True
    assert ["thinkingConfig" in r["body"]["generationConfig"] for r in fake.state.requests] == [True, False, False]


def test_gemini_falls_back_to_local_brain_when_ready(monkeypatch):
    ollama_server, ollama_url = _serve(create_fake_ollama())
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    gemini_server, gemini_url = _serve(create_fake_gemini(all_quota=True))
    data_dir = tempfile.mkdtemp(prefix="iris-test-")
    Store(data_dir).set_gemini_key(KEY)
    cfg = Config(llm_url=ollama_url, gemini_url=gemini_url, mock=True, data_dir=data_dir, gemini_models=("gemini-a",))
    try:
        with TestClient(create_app(cfg)) as client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert "Je suis là" in _said(_ask(ws, "Bonjour"))
    finally:
        ollama_server.should_exit = True
        gemini_server.should_exit = True


def test_key_is_saved_from_settings_only_when_google_accepts_it(monkeypatch):
    server, client = _gemini_client(create_fake_gemini(), monkeypatch, key=None)
    json_headers = {"content-type": "application/json"}
    try:
        with client:
            before = client.get("/api/health").json()["llm"]
            assert before["ok"] is False and "Colle une clé Gemini" in before["error"]
            assert client.post("/api/gemini-key", json={"key": "trop court"}).status_code == 400
            wrong = client.post("/api/gemini-key", json={"key": "AIzaMauvaiseCle_0123456789abcdefg"})
            assert wrong.status_code == 400 and "refuse" in wrong.json()["error"]
            # Un autre site ouvert dans le navigateur ne peut pas changer la clé.
            assert client.post("/api/gemini-key", json={"key": KEY}, headers={"origin": "https://exemple.com"}).status_code == 403
            assert client.post("/api/gemini-key", content=json.dumps({"key": KEY}), headers={"content-type": "text/plain"}).status_code == 403
            assert client.delete("/api/gemini-key", headers={"origin": "https://exemple.com"}).status_code == 403
            assert client.get("/api/health").json()["llm"]["provider"] == "ollama"

            assert client.post("/api/gemini-key", json={"key": KEY}, headers=json_headers).json() == {"ok": True}
            after = client.get("/api/health").json()
            assert after["llm"] == {"ok": True, "model": "gemini-a", "provider": "gemini"}
            assert KEY not in json.dumps(after)
            assert client.delete("/api/gemini-key").json() == {"ok": True}
            assert client.get("/api/health").json()["llm"]["provider"] == "ollama"
    finally:
        server.should_exit = True


def test_memory_survives_a_restart(monkeypatch):
    fake = create_fake_gemini()
    server, client = _gemini_client(fake, monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            cfg = client.app.state.cfg
            assert "Je ne sais pas" in _said(_ask(ws, "Comment s'appelle mon frère ?"))
            assert "C'est retenu." in _said(_ask(ws, "Retiens que mon frère s'appelle Malo"))
        # Nouveau lancement, nouvelle conversation : le fait est toujours là.
        with TestClient(create_app(cfg)) as again, again.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert "Ton frère s'appelle Malo." in _said(_ask(ws, "Comment s'appelle mon frère ?"))
            assert "Effacé" in _said(_ask(ws, "Oublie ça"))
            assert "Je ne sais pas" in _said(_ask(ws, "Comment s'appelle mon frère ?"))
    finally:
        server.should_exit = True


def test_reminder_is_announced_in_the_open_window(monkeypatch):
    server, client = _gemini_client(create_fake_gemini(), monkeypatch)
    try:
        with client, client.websocket_connect("/ws") as ws:
            ws.receive_text()
            assert "Rappel programmé" in _said(_ask(ws, "Rappelle-moi de sortir le linge"))
            listed = _ask(ws, "Quels rappels ?")
            assert any(isinstance(m, dict) and m["type"] == "card" and m["title"] == "Rappels" for m in listed)

            reminders = client.app.state.reminders
            assert client.portal.call(reminders.tick, datetime.now() + timedelta(minutes=5)) == []
            fired = client.portal.call(reminders.tick, datetime.now() + timedelta(minutes=21))
            assert [r["text"] for r in fired] == ["Sortir le linge"]
            card = json.loads(ws.receive_text())
            assert card == {"type": "card", "kind": "note", "title": "Rappel", "data": {"text": "Sortir le linge"}}
            assert json.loads(ws.receive_text())["text"].startswith("Rappel")
            assert json.loads(ws.receive_text())["type"] == "audio" and len(ws.receive_bytes()) > 1000
            assert "Aucun rappel" in _said(_ask(ws, "Quels rappels ?"))
    finally:
        server.should_exit = True
