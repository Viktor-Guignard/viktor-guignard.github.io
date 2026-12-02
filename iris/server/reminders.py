"""Rappels : « rappelle-moi à 18 h », « tous les jours à 8 h ».

Les rappels sonnent tant qu'IRIS est lancée. Ceux qui tombent pendant qu'elle est
éteinte sont annoncés en retard au lancement suivant.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from .store import Store, fold

log = logging.getLogger("iris.reminders")

REPEATS = {"none": "", "daily": "tous les jours", "weekdays": "du lundi au vendredi", "weekly": "toutes les semaines"}
MAX_REMINDERS = 60
LATE_AFTER = timedelta(minutes=2)

_DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def parse_when(args: dict, now: datetime) -> datetime | None:
    """Lit « in_minutes » ou « at » (date et heure locales, AAAA-MM-JJTHH:MM)."""
    minutes = args.get("in_minutes")
    if minutes not in (None, "", 0):
        try:
            return (now + timedelta(minutes=float(minutes))).replace(microsecond=0)
        except (TypeError, ValueError, OverflowError):
            return None
    try:
        at = datetime.fromisoformat(str(args.get("at") or "").strip())
    except ValueError:
        return None
    return at.replace(tzinfo=None, microsecond=0)


def next_occurrence(at: datetime, repeat: str, now: datetime) -> datetime | None:
    """Prochaine échéance après maintenant, ou None si le rappel ne se répète pas."""
    if repeat not in REPEATS or repeat == "none":
        return None
    step = timedelta(days=7 if repeat == "weekly" else 1)
    nxt = at
    while nxt <= now or (repeat == "weekdays" and nxt.weekday() >= 5):
        nxt += step
    return nxt


def spoken_time(at: datetime) -> str:
    return f"{at.hour} h" + (f" {at.minute:02d}" if at.minute else "")


def describe(at: datetime, now: datetime, repeat: str = "none") -> str:
    """Date dite comme à l'oral : « demain à 8 h 30 », « lundi 7 décembre à 9 h »."""
    if repeat in ("daily", "weekdays"):
        return f"{REPEATS[repeat]} à {spoken_time(at)}"
    if repeat == "weekly":
        return f"tous les {_DAYS[at.weekday()]}s à {spoken_time(at)}"
    days = (at.date() - now.date()).days
    if days == 0:
        day = "aujourd'hui"
    elif days == 1:
        day = "demain"
    else:
        number = "1er" if at.day == 1 else str(at.day)
        day = f"{_DAYS[at.weekday()]} {number} {_MONTHS[at.month - 1]}"
    return f"{day} à {spoken_time(at)}"


class Reminders:
    def __init__(self, store: Store, deliver: Callable[[dict, bool], Awaitable[None]]):
        self.store = store
        self.deliver = deliver

    def list(self) -> list[dict]:
        return sorted(self.store.reminders(), key=lambda r: r["at"])

    def add(self, text: str, at: datetime, repeat: str = "none") -> dict | None:
        items = self.store.reminders()
        if len(items) >= MAX_REMINDERS:
            return None
        item = {"id": secrets.token_hex(4), "text": " ".join(text.split())[:200], "at": at.isoformat(timespec="minutes"), "repeat": repeat}
        self.store.save_reminders([*items, item])
        return item

    def cancel(self, query: str) -> list[dict]:
        needle = fold(query)
        items = self.store.reminders()
        gone = items if needle in ("tout", "tous", "all") else [r for r in items if needle and needle in fold(r["text"])]
        if gone:
            self.store.save_reminders([r for r in items if r not in gone])
        return gone

    async def tick(self, now: datetime | None = None) -> list[dict]:
        """Annonce les rappels arrivés à échéance. Renvoie ceux qui viennent de sonner."""
        now = now or datetime.now()
        fired: list[dict] = []
        kept: list[dict] = []
        for item in self.store.reminders():
            try:
                at = datetime.fromisoformat(item["at"])
            except ValueError:
                continue
            if at > now:
                kept.append(item)
                continue
            fired.append({**item, "late": now - at > LATE_AFTER})
            nxt = next_occurrence(at, item.get("repeat", "none"), now)
            if nxt:
                kept.append({**item, "at": nxt.isoformat(timespec="minutes")})
        if fired:
            # Enregistré avant l'annonce : un rappel ne sonne jamais deux fois.
            self.store.save_reminders(kept)
            for item in fired:
                try:
                    await self.deliver(item, item["late"])
                except Exception:
                    log.exception("Rappel non annoncé : %s", item["text"])
        return fired

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("Vérification des rappels en échec")
            await asyncio.sleep(10)
