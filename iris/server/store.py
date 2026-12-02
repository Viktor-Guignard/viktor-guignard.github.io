"""Ce qu'IRIS garde d'un lancement à l'autre : la clé Gemini, la mémoire et les rappels.

Tout est rangé dans un dossier du Mac (par défaut ~/.iris), en dehors du dossier du programme.
"""

from __future__ import annotations

import json
import os
import threading
import unicodedata
from pathlib import Path

MAX_FACTS = 80
MAX_FACT_LEN = 240


def fold(text: str) -> str:
    """Minuscules sans accents, pour comparer deux textes sans se soucier de la forme."""
    decomposed = unicodedata.normalize("NFD", text.lower())
    return " ".join("".join(c for c in decomposed if unicodedata.category(c) != "Mn").split())


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).expanduser()
        self._lock = threading.Lock()

    # ----- fichiers -----

    def _read(self, name: str, default):
        try:
            with (self.root / name).open(encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _write_text(self, name: str, text: str) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.root / (name + ".tmp")
        # Créé d'emblée lisible par le seul propriétaire : le fichier peut contenir la clé.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, self.root / name)

    def _write(self, name: str, data) -> None:
        self._write_text(name, json.dumps(data, ensure_ascii=False, indent=1))

    # ----- clé Gemini -----

    def gemini_key(self) -> str:
        try:
            key = (self.root / "gemini.key").read_text(encoding="utf-8").strip()
        except OSError:
            key = ""
        return key or os.environ.get("GEMINI_API_KEY", "").strip()

    def set_gemini_key(self, key: str) -> None:
        with self._lock:
            self._write_text("gemini.key", key.strip() + "\n")

    def clear_gemini_key(self) -> None:
        with self._lock:
            (self.root / "gemini.key").unlink(missing_ok=True)

    # ----- mémoire -----

    def facts(self) -> list[str]:
        data = self._read("memory.json", [])
        return [str(x) for x in data if isinstance(x, str) and x.strip()] if isinstance(data, list) else []

    def remember(self, fact: str) -> str:
        """Ajoute un fait. Renvoie "ok", "known" s'il y est déjà, "full" si la mémoire est pleine."""
        fact = " ".join(fact.split())[:MAX_FACT_LEN]
        with self._lock:
            facts = self.facts()
            if any(fold(f) == fold(fact) for f in facts):
                return "known"
            if len(facts) >= MAX_FACTS:
                return "full"
            self._write("memory.json", [*facts, fact])
        return "ok"

    def forget(self, query: str) -> list[str]:
        """Retire les faits qui contiennent le texte donné, et les renvoie."""
        needle = fold(query)
        if not needle:
            return []
        with self._lock:
            facts = self.facts()
            gone = [f for f in facts if needle in fold(f)]
            if gone:
                self._write("memory.json", [f for f in facts if f not in gone])
        return gone

    def clear_facts(self) -> None:
        with self._lock:
            self._write("memory.json", [])

    # ----- rappels -----

    def reminders(self) -> list[dict]:
        data = self._read("reminders.json", [])
        return [r for r in data if isinstance(r, dict) and r.get("text") and r.get("at")] if isinstance(data, list) else []

    def save_reminders(self, reminders: list[dict]) -> None:
        with self._lock:
            self._write("reminders.json", reminders)
