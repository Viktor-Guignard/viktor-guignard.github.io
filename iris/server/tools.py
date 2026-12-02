"""Outils d'IRIS : ce qu'elle peut afficher à l'écran, aller chercher, ou faire sur le Mac."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from .reminders import REPEATS, Reminders, describe, next_occurrence, parse_when
from .store import Store

log = logging.getLogger("iris.tools")

USER_AGENT = "IrisAssistant/0.1 (assistant personnel local)"


@dataclass
class ToolContext:
    http: httpx.AsyncClient
    language: str
    # Envoie une carte à l'écran : (type, titre, données).
    card: Callable[[str, str, dict], Awaitable[None]]
    # Envoie une commande d'interface : (action, paramètres).
    ui: Callable[..., Awaitable[None]]
    # Mémoire et rappels, gardés sur le disque du Mac.
    store: Store | None = None
    reminders: Reminders | None = None


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": required or []},
        },
    }


_S = {"type": "string"}

TOOL_SPECS: list[dict] = [
    _fn(
        "show_note",
        "Affiche une carte de texte à l'écran : résumé, liste courte, consigne ou idée à garder sous les yeux.",
        {"title": {**_S, "description": "Titre court."}, "text": {**_S, "description": "Contenu en texte brut, une ligne par élément pour une liste."}},
        ["title", "text"],
    ),
    _fn(
        "show_stat",
        "Affiche une carte avec un grand chiffre clé, son unité et une légende.",
        {
            "label": {**_S, "description": "Ce que mesure le chiffre."},
            "value": {**_S, "description": "La valeur à afficher en grand, par exemple 199."},
            "unit": {**_S, "description": "Unité courte : euros, km, %. Vide s'il n'y en a pas."},
            "caption": {**_S, "description": "Une phrase courte de contexte. Vide s'il n'y en a pas."},
        },
        ["label", "value"],
    ),
    _fn(
        "show_chart",
        "Affiche un graphique en barres pour comparer de deux à huit valeurs.",
        {
            "title": {**_S, "description": "Titre court du graphique."},
            "bars": {
                "type": "array",
                "description": "Les barres à afficher.",
                "items": {
                    "type": "object",
                    "properties": {"label": _S, "value": {"type": "number"}},
                    "required": ["label", "value"],
                },
            },
            "unit": {**_S, "description": "Unité des valeurs. Vide s'il n'y en a pas."},
        },
        ["title", "bars"],
    ),
    _fn(
        "show_image",
        "Affiche une image d'illustration d'un sujet : personne connue, lieu, objet, animal, œuvre.",
        {"query": {**_S, "description": "Le sujet à illustrer, sous forme de nom précis."}},
        ["query"],
    ),
    _fn(
        "search_wikipedia",
        "Cherche un sujet sur Wikipédia, affiche une carte avec le résumé et renvoie ce résumé. À utiliser pour tout fait précis.",
        {"query": {**_S, "description": "Le sujet à chercher, nom ou mots-clés précis."}},
        ["query"],
    ),
    _fn(
        "show_weather",
        "Récupère la météo actuelle et les prévisions sur trois jours pour une ville, affiche la carte et renvoie les données.",
        {"city": {**_S, "description": "Nom de la ville."}},
        ["city"],
    ),
    _fn("show_clock", "Affiche une carte horloge avec l'heure et la date."),
    _fn(
        "start_timer",
        "Lance un minuteur à l'écran. Une sonnerie retentit à la fin.",
        {
            "seconds": {"type": "integer", "description": "Durée totale en secondes."},
            "label": {**_S, "description": "À quoi sert le minuteur. Vide si non précisé."},
        },
        ["seconds"],
    ),
    _fn(
        "toggle_camera",
        "Affiche ou masque la carte du flux caméra. Tu ne vois pas l'image toi-même.",
        {"on": {"type": "boolean", "description": "true pour afficher, false pour masquer."}},
        ["on"],
    ),
    _fn("tidy_workspace", "Range toutes les cartes de l'écran en grille."),
    _fn("clear_workspace", "Retire toutes les cartes de l'écran."),
    _fn("disk_space", "Renvoie l'espace libre et l'espace total du disque du Mac, et affiche la carte."),
    _fn("battery", "Renvoie le niveau de batterie du Mac et s'il est en charge."),
    _fn(
        "open_app",
        "Ouvre une application installée sur le Mac.",
        {"name": {**_S, "description": "Nom de l'application, par exemple Safari, Notes, Musique."}},
        ["name"],
    ),
    _fn(
        "set_volume",
        "Règle le volume sonore du Mac.",
        {"percent": {"type": "integer", "description": "Volume de 0 à 100."}},
        ["percent"],
    ),
    _fn(
        "remember",
        "Retient durablement une information sur l'utilisateur (prénom, goût, habitude, proche, projet), pour les conversations futures.",
        {"fact": {**_S, "description": "Une phrase courte et autonome, par exemple : Son frère s'appelle Malo."}},
        ["fact"],
    ),
    _fn(
        "forget",
        "Efface de ta mémoire les informations qui contiennent un mot ou une expression.",
        {"about": {**_S, "description": "Le mot ou l'expression à retrouver dans les informations à effacer."}},
        ["about"],
    ),
    _fn("show_memory", "Affiche une carte avec tout ce que tu as retenu sur l'utilisateur."),
    _fn(
        "add_reminder",
        "Programme un rappel : à l'heure dite, tu l'annonces à voix haute et une notification apparaît. Donne soit at, soit in_minutes.",
        {
            "text": {**_S, "description": "Ce qu'il faut rappeler, en quelques mots."},
            "at": {**_S, "description": "Date et heure locales au format AAAA-MM-JJTHH:MM, calculées à partir de la date du jour."},
            "in_minutes": {"type": "integer", "description": "Délai en minutes à partir de maintenant, pour « dans vingt minutes »."},
            "repeat": {**_S, "enum": list(REPEATS), "description": "none (une fois), daily (tous les jours), weekdays (du lundi au vendredi), weekly (toutes les semaines)."},
        },
        ["text"],
    ),
    _fn("list_reminders", "Affiche une carte avec les rappels programmés et les renvoie."),
    _fn(
        "cancel_reminder",
        "Annule les rappels dont le texte contient un mot ou une expression. « tout » les annule tous.",
        {"about": {**_S, "description": "Le mot ou l'expression à retrouver dans le rappel, ou « tout »."}},
        ["about"],
    ),
    _fn("hang_up", "Termine la conversation. À appeler après avoir dit au revoir."),
]

TOOL_NAMES = {t["function"]["name"] for t in TOOL_SPECS}


# ---------- Recherche et météo ----------


async def wiki_lookup(http: httpx.AsyncClient, query: str, lang: str = "fr") -> dict | None:
    params = {
        "action": "query",
        "format": "json",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": 1,
        "prop": "extracts|pageimages|info",
        "exintro": 1,
        "explaintext": 1,
        "exsentences": 4,
        "piprop": "thumbnail",
        "pithumbsize": 640,
        "inprop": "url",
    }
    r = await http.get(f"https://{lang}.wikipedia.org/w/api.php", params=params, headers={"User-Agent": USER_AGENT}, timeout=10)
    r.raise_for_status()
    pages = (r.json().get("query") or {}).get("pages") or {}
    if not pages:
        return None
    page = next(iter(pages.values()))
    return {
        "title": page.get("title", query),
        "extract": (page.get("extract") or "").strip(),
        "url": page.get("fullurl", ""),
        "thumb": (page.get("thumbnail") or {}).get("source", ""),
    }


_WMO = {
    0: "ciel dégagé", 1: "plutôt dégagé", 2: "partiellement nuageux", 3: "couvert",
    45: "brouillard", 48: "brouillard givrant",
    51: "bruine légère", 53: "bruine", 55: "bruine forte", 56: "bruine verglaçante", 57: "bruine verglaçante",
    61: "pluie faible", 63: "pluie", 65: "forte pluie", 66: "pluie verglaçante", 67: "pluie verglaçante",
    71: "neige faible", 73: "neige", 75: "forte neige", 77: "grains de neige",
    80: "averses", 81: "averses", 82: "fortes averses", 85: "averses de neige", 86: "averses de neige",
    95: "orage", 96: "orage avec grêle", 99: "orage avec grêle",
}  # fmt: skip

_DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


async def weather_lookup(http: httpx.AsyncClient, city: str) -> dict | None:
    g = await http.get(
        "https://geocoding-api.open-meteo.com/v1/search",
        params={"name": city, "count": 1, "language": "fr"},
        timeout=10,
    )
    g.raise_for_status()
    places = g.json().get("results") or []
    if not places:
        return None
    place = places[0]
    f = await http.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min",
            "timezone": "auto",
            "forecast_days": 3,
        },
        timeout=10,
    )
    f.raise_for_status()
    data = f.json()
    cur, daily = data.get("current") or {}, data.get("daily") or {}
    days = []
    for i, date in enumerate(daily.get("time") or []):
        weekday = datetime.fromisoformat(date).weekday()
        days.append(
            {
                "day": "aujourd'hui" if i == 0 else _DAYS[weekday],
                "desc": _WMO.get(daily["weather_code"][i], "temps variable"),
                "min": round(daily["temperature_2m_min"][i]),
                "max": round(daily["temperature_2m_max"][i]),
            }
        )
    return {
        "city": place.get("name", city),
        "country": place.get("country", ""),
        "temp": round(cur.get("temperature_2m", 0)),
        "feels": round(cur.get("apparent_temperature", 0)),
        "desc": _WMO.get(cur.get("weather_code"), "temps variable"),
        "wind": round(cur.get("wind_speed_10m", 0)),
        "days": days,
    }


# ---------- Mac ----------


async def _run(*cmd: str, timeout: float = 5) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        return 1, "délai dépassé"
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


def _mac_only() -> str | None:
    return None if sys.platform == "darwin" else "Erreur : cette action n'est disponible que sur un Mac."


_APP_NAME = re.compile(r"^[\w .+&'-]{1,60}$", re.UNICODE)


def parse_battery(text: str) -> str | None:
    """Lit la sortie de `pmset -g batt`."""
    m = re.search(r"(\d{1,3})%;\s*([^;]+);", text)
    if not m:
        return None
    states = {"charging": "en charge", "discharging": "sur batterie", "charged": "chargée", "finishing charge": "en fin de charge"}
    return f"Batterie à {m[1]} %, {states.get(m[2].strip().lower(), m[2].strip())}."


def parse_bars(args: dict) -> list[dict]:
    """Accepte une liste d'objets {label, value} ou un texte « A=1; B=2 »."""
    raw = args.get("bars")
    if raw is None:
        raw = args.get("data", "")
    bars: list[dict] = []
    if isinstance(raw, str):
        for part in raw.split(";"):
            label, sep, value = part.rpartition("=")
            if not sep:
                label, sep, value = part.rpartition(":")
            try:
                bars.append({"label": label.strip(), "value": float(value.strip().replace(",", "."))})
            except ValueError:
                continue
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                bars.append({"label": str(item.get("label", "")).strip(), "value": float(item.get("value"))})
            except (TypeError, ValueError):
                continue
    return [b for b in bars if b["label"]][:8]


# ---------- Exécution ----------


async def run_tool(name: str, args: dict, ctx: ToolContext) -> str:
    """Exécute un outil et renvoie un texte court pour le modèle. Ne lève jamais d'exception."""
    try:
        return await _dispatch(name, args if isinstance(args, dict) else {}, ctx)
    except httpx.HTTPError:
        return "Erreur : pas de réponse du service en ligne. Vérifie la connexion Internet."
    except Exception:
        log.exception("Outil %s en échec", name)
        return "Erreur : l'outil a échoué."


async def _dispatch(name: str, a: dict, ctx: ToolContext) -> str:
    text = lambda key: str(a.get(key) or "").strip()  # noqa: E731

    if name == "show_note":
        await ctx.card("note", text("title") or "Note", {"text": text("text")})
        return "Note affichée."

    if name == "show_stat":
        await ctx.card("stat", text("label") or "Chiffre", {"value": text("value"), "unit": text("unit"), "caption": text("caption")})
        return "Chiffre affiché."

    if name == "show_chart":
        bars = parse_bars(a)
        if len(bars) < 2:
            return "Erreur : il faut au moins deux barres avec un libellé et une valeur numérique."
        await ctx.card("chart", text("title") or "Graphique", {"bars": bars, "unit": text("unit")})
        return "Graphique affiché."

    if name == "show_image":
        query = text("query")
        lang = "fr" if ctx.language in ("fr", "auto") else ctx.language
        for wiki in dict.fromkeys([lang, "en"]):
            page = await wiki_lookup(ctx.http, query, wiki)
            if page and page["thumb"]:
                await ctx.card("image", page["title"], {"src": page["thumb"], "caption": page["title"], "url": page["url"]})
                return f"Image affichée : {page['title']}."
        return f"Aucune image trouvée pour « {query} »."

    if name == "search_wikipedia":
        query = text("query")
        lang = "fr" if ctx.language in ("fr", "auto") else ctx.language
        page = await wiki_lookup(ctx.http, query, lang)
        if not page or not page["extract"]:
            return f"Aucun résultat pour « {query} »."
        await ctx.card("wiki", page["title"], {"extract": page["extract"], "thumb": page["thumb"], "url": page["url"]})
        return f"{page['title']} : {page['extract']}"

    if name == "show_weather":
        city = text("city")
        if not city:
            return "Erreur : il manque le nom de la ville."
        w = await weather_lookup(ctx.http, city)
        if not w:
            return f"Ville introuvable : {city}."
        await ctx.card("weather", w["city"], w)
        days = " ; ".join(f"{d['day']} {d['desc']}, de {d['min']} à {d['max']} degrés" for d in w["days"])
        return f"{w['city']} : {w['temp']} degrés, ressenti {w['feels']}, {w['desc']}, vent {w['wind']} km/h. Prévisions : {days}."

    if name == "show_clock":
        await ctx.card("clock", "Horloge", {})
        return "Horloge affichée. Il est " + datetime.now().strftime("%H:%M") + "."

    if name == "start_timer":
        try:
            seconds = int(float(a.get("seconds")))
        except (TypeError, ValueError):
            return "Erreur : durée invalide."
        if not 1 <= seconds <= 24 * 3600:
            return "Erreur : la durée doit être comprise entre une seconde et vingt-quatre heures."
        await ctx.card("timer", text("label") or "Minuteur", {"seconds": seconds})
        return f"Minuteur de {seconds} secondes lancé."

    if name == "toggle_camera":
        on = a.get("on")
        on = on if isinstance(on, bool) else str(on).lower() not in ("false", "0", "non", "off")
        await ctx.ui("camera", on=on)
        return "Caméra affichée." if on else "Caméra masquée."

    if name == "tidy_workspace":
        await ctx.ui("tidy")
        return "Cartes rangées."

    if name == "clear_workspace":
        await ctx.ui("clear")
        return "Écran vidé."

    if name == "disk_space":
        usage = shutil.disk_usage(Path.home())
        free, total = usage.free / 1e9, usage.total / 1e9
        used_pct = round(100 * (1 - usage.free / usage.total))
        await ctx.card("stat", "Espace disque libre", {"value": f"{free:.0f}", "unit": "Go", "caption": f"Sur {total:.0f} Go, disque plein à {used_pct} %."})
        return f"Il reste {free:.0f} Go libres sur {total:.0f} Go, le disque est plein à {used_pct} %."

    if name == "battery":
        if err := _mac_only():
            return err
        _, out = await _run("pmset", "-g", "batt")
        return parse_battery(out) or "Ce Mac n'a pas de batterie ou son niveau est illisible."

    if name == "open_app":
        app = text("name")
        if not _APP_NAME.match(app):
            return "Erreur : nom d'application invalide."
        if err := _mac_only():
            return err
        code, out = await _run("open", "-a", app)
        return f"{app} est ouvert." if code == 0 else f"Impossible d'ouvrir {app} : application introuvable."

    if name == "set_volume":
        try:
            percent = max(0, min(100, int(float(a.get("percent")))))
        except (TypeError, ValueError):
            return "Erreur : volume invalide."
        if err := _mac_only():
            return err
        code, _ = await _run("osascript", "-e", f"set volume output volume {percent}")
        return f"Volume réglé à {percent} %." if code == 0 else "Erreur : impossible de régler le volume."

    if name in ("remember", "forget", "show_memory"):
        if ctx.store is None:
            return "Erreur : la mémoire n'est pas disponible."
        if name == "remember":
            fact = text("fact")
            if not fact:
                return "Erreur : il manque l'information à retenir."
            status = ctx.store.remember(fact)
            return {"ok": "C'est retenu.", "known": "Tu le savais déjà.", "full": "Erreur : la mémoire est pleine, il faut d'abord effacer des informations."}[status]
        if name == "forget":
            gone = ctx.store.forget(text("about"))
            return ("Effacé : " + " ; ".join(gone)) if gone else "Rien à effacer : aucune information ne contient ce texte."
        facts = ctx.store.facts()
        if not facts:
            return "Ta mémoire est vide."
        await ctx.card("note", "Mémoire", {"text": "\n".join(facts)})
        return "Mémoire affichée : " + " ; ".join(facts)

    if name in ("add_reminder", "list_reminders", "cancel_reminder"):
        if ctx.reminders is None:
            return "Erreur : les rappels ne sont pas disponibles."
        now = datetime.now()
        if name == "add_reminder":
            what = text("text")
            if not what:
                return "Erreur : il manque le texte du rappel."
            repeat = text("repeat").lower() or "none"
            if repeat not in REPEATS:
                repeat = "none"
            at = parse_when(a, now)
            if at is None:
                return "Erreur : date illisible. Donne at au format AAAA-MM-JJTHH:MM, ou in_minutes."
            if at <= now:
                if repeat == "none":
                    return f"Erreur : cette date est déjà passée. Il est {now.isoformat(timespec='minutes')}."
                # Rappel répété dont la première heure est passée : il commence à la prochaine échéance.
                at = next_occurrence(at, repeat, now) or at
            if at - now > timedelta(days=366):
                return "Erreur : un rappel ne peut pas être programmé à plus d'un an."
            if ctx.reminders.add(what, at, repeat) is None:
                return "Erreur : trop de rappels programmés, il faut d'abord en annuler."
            return f"Rappel programmé {describe(at, now, repeat)} : {what}."
        if name == "cancel_reminder":
            gone = ctx.reminders.cancel(text("about"))
            return ("Rappel annulé : " + " ; ".join(r["text"] for r in gone)) if gone else "Aucun rappel ne correspond."
        items = ctx.reminders.list()
        if not items:
            return "Aucun rappel programmé."
        lines = [f"{describe(datetime.fromisoformat(r['at']), now, r.get('repeat', 'none'))} : {r['text']}" for r in items]
        await ctx.card("note", "Rappels", {"text": "\n".join(lines)})
        return "Rappels affichés : " + " ; ".join(lines)

    if name == "hang_up":
        return "Conversation terminée."

    return f"Erreur : l'outil {name} n'existe pas."
