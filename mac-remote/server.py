#!/usr/bin/env python3
"""mac-remote : pilote un Mac depuis le navigateur d'un iPhone / iPad.

Le Mac lance ce script ; le téléphone ouvre l'URL affichée dans Safari.
- vidéo  : capture d'écran -> WebRTC (aiortc)
- entrée : WebSocket -> événements souris/clavier injectés via Quartz

    python3 server.py              # sur le Mac
    python3 server.py --dry-run    # test sans Mac : mire + entrées journalisées
"""
import argparse
import asyncio
import base64
import ctypes
import fractions
import getpass
import hashlib
import hmac
import html
import json
import logging
import os
import pwd
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, urlsplit

import av
import numpy as np
from aiohttp import WSMsgType, web
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc import rtcrtpsender as _rtcrtpsender
from aiortc.codecs import h264 as _h264, vpx as _vpx
from aiortc.mediastreams import VideoStreamTrack
from aiortc.rtcrtpsender import RTCRtpSender
from av import VideoFrame

log = logging.getLogger("mac-remote")
STATIC = Path(__file__).parent / "static"
TOKEN_FILE = Path.home() / ".mac-remote-token"
PASSWORD_FILE = Path.home() / ".mac-remote-password"
TOTP_FILE = Path.home() / ".mac-remote-totp"
SESSION_COOKIE = "mac_remote"
SESSION_DAYS = 30
MIN_PASSWORD = 8

# ---------------------------------------------------------------- entrées

SPECIAL_KEYS = {
    "Enter": 36, "Tab": 48, "Space": 49, "Backspace": 51, "Escape": 53,
    "ArrowLeft": 123, "ArrowRight": 124, "ArrowDown": 125, "ArrowUp": 126,
    "Delete": 117, "Home": 115, "End": 119, "PageUp": 116, "PageDown": 121,
    "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97,
    "F7": 98, "F8": 100, "F9": 101, "F10": 109, "F11": 103, "F12": 111,
}
# Position physique (KeyboardEvent.code du navigateur) -> code de touche du Mac. Sert aux
# raccourcis tapés sur le clavier d'un autre Mac quand le caractère ne suffit pas
# (⌘⌥ + lettre donne « ∂ », ⌘ + touche morte donne « Dead ») : même position, même touche.
PHYSICAL_KEYS = {
    "KeyA": 0, "KeyS": 1, "KeyD": 2, "KeyF": 3, "KeyH": 4, "KeyG": 5, "KeyZ": 6, "KeyX": 7,
    "KeyC": 8, "KeyV": 9, "IntlBackslash": 10, "KeyB": 11, "KeyQ": 12, "KeyW": 13,
    "KeyE": 14, "KeyR": 15, "KeyY": 16, "KeyT": 17, "Digit1": 18, "Digit2": 19, "Digit3": 20,
    "Digit4": 21, "Digit6": 22, "Digit5": 23, "Equal": 24, "Digit9": 25, "Digit7": 26,
    "Minus": 27, "Digit8": 28, "Digit0": 29, "BracketRight": 30, "KeyO": 31, "KeyU": 32,
    "BracketLeft": 33, "KeyI": 34, "KeyP": 35, "KeyL": 37, "KeyJ": 38, "Quote": 39,
    "KeyK": 40, "Semicolon": 41, "Backslash": 42, "Comma": 43, "Slash": 44, "KeyN": 45,
    "KeyM": 46, "Period": 47, "Backquote": 50,
}
MOUSE_BUTTONS = ("left", "right", "middle")
# Touches « caractère » d'un clavier Apple (ANSI + ISO), hors touches spéciales.
CHAR_KEYCODES = [k for k in range(0, 51) if k not in SPECIAL_KEYS.values()]
DOUBLE_CLICK_S = 0.4
DOUBLE_CLICK_PX = 6


class DummyInput:
    """Remplace Quartz hors macOS : journalise et simule un curseur et deux écrans."""

    def __init__(self):
        self.w, self.h = 1440.0, 900.0
        self.x, self.y = self.w / 2, self.h / 2
        self.events = []
        self.display, self.n_displays = 0, 2

    def _log(self, *a):
        self.events.append(a)
        log.info("entrée %s", a)

    def cursor(self):
        return self.x / self.w, self.y / self.h, self.display, self.n_displays

    def next_display(self):
        self.display = (self.display + 1) % self.n_displays
        self._log("display", self.display + 1)

    def move(self, dx, dy):
        self.x = min(max(self.x + dx, 0), self.w - 1)
        self.y = min(max(self.y + dy, 0), self.h - 1)

    def move_to(self, nx, ny, mods=()):
        self.x, self.y = nx * self.w, ny * self.h

    def button(self, button, down, drag=False, mods=()):
        self._log("button", button, "down" if down else "up", *(["drag"] if drag else []),
                  *sorted(mods))

    def scroll(self, dx, dy, mods=()):
        self._log("scroll", round(dx), round(dy), *sorted(mods))

    def key(self, key, mods, phys=None):
        self._log("key", key, sorted(mods), *([phys] if phys is not None else []))


def _keyboard_layout():
    """(nom, traduire(code, mods)) pour la disposition clavier active (macOS).

    `mods` suit UCKeyTranslate : 0x01 ⌘, 0x02 ⇧, 0x08 ⌥.
    """
    vp = ctypes.c_void_p
    carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
    cf = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    carbon.TISCopyCurrentKeyboardLayoutInputSource.restype = vp
    carbon.TISGetInputSourceProperty.restype = vp
    carbon.TISGetInputSourceProperty.argtypes = [vp, vp]
    carbon.LMGetKbdType.restype = ctypes.c_uint8
    carbon.UCKeyTranslate.restype = ctypes.c_int32
    carbon.UCKeyTranslate.argtypes = [
        vp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_uint16)]
    cf.CFDataGetBytePtr.restype = vp
    cf.CFDataGetBytePtr.argtypes = [vp]

    src = carbon.TISCopyCurrentKeyboardLayoutInputSource()
    if not src:
        raise OSError("aucune source clavier active")
    prop = lambda key: carbon.TISGetInputSourceProperty(  # noqa: E731
        src, vp.in_dll(carbon, key).value)
    data = prop("kTISPropertyUnicodeKeyLayoutData")
    if not data:
        raise OSError("la source active n'a pas de table Unicode")
    layout = cf.CFDataGetBytePtr(data)
    import objc
    name = str(objc.objc_object(c_void_p=prop("kTISPropertyInputSourceID")))
    kbd = carbon.LMGetKbdType()
    # `src` n'est jamais libérée : la table `layout` lui appartient.

    def translate(code, mods):
        dead, n = ctypes.c_uint32(0), ctypes.c_ulong(0)
        buf = (ctypes.c_uint16 * 4)()
        # 1 = kUCKeyTranslateNoDeadKeysMask ; 0 = kUCKeyActionDown
        st = carbon.UCKeyTranslate(layout, code, 0, mods, kbd, 1,
                                   ctypes.byref(dead), 4, ctypes.byref(n), buf)
        return bytes(buf)[: n.value * 2].decode("utf-16-le") if st == 0 else None

    return name, translate


def check_permissions():
    """Signale (et demande) les permissions macOS manquantes au démarrage."""
    import Quartz as Q
    from Foundation import NSDictionary
    import objc

    hi = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    hi.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
    hi.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
    opts = NSDictionary.dictionaryWithDictionary_({"AXTrustedCheckOptionPrompt": True})
    ok = True
    if not Q.CGPreflightScreenCaptureAccess():
        Q.CGRequestScreenCaptureAccess()
        log.error("permission « Enregistrement de l'écran » manquante : image noire "
                  "ou fond d'écran seul")
        ok = False
    if not hi.AXIsProcessTrustedWithOptions(objc.pyobjc_id(opts)):
        log.error("permission « Accessibilité » manquante : clics et frappes ignorés")
        ok = False
    if not ok:
        log.error("accorde-les à l'app qui lance ce script (Réglages Système › "
                  "Confidentialité et sécurité), puis relance-le")


class QuartzInput:
    """Injection souris/clavier sur macOS (permission Accessibilité requise)."""

    def __init__(self):
        import Quartz as Q

        self.Q = Q
        self.down = set()
        self.last_click = (0.0, 0.0, 0.0, None)  # t, x, y, bouton
        self.click_state = 1
        self.flags = {
            "cmd": Q.kCGEventFlagMaskCommand, "ctrl": Q.kCGEventFlagMaskControl,
            "alt": Q.kCGEventFlagMaskAlternate, "shift": Q.kCGEventFlagMaskShift,
        }
        self.mouse_flags = 0  # ⌘, ⇧… tenus pendant un clic ou un glisser (souris d'un Mac)
        # bouton -> (appui, relâché, glisser, numéro)
        self.buttons = {
            "left": (Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp,
                     Q.kCGEventLeftMouseDragged, Q.kCGMouseButtonLeft),
            "right": (Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp,
                      Q.kCGEventRightMouseDragged, Q.kCGMouseButtonRight),
            "middle": (Q.kCGEventOtherMouseDown, Q.kCGEventOtherMouseUp,
                       Q.kCGEventOtherMouseDragged, Q.kCGMouseButtonCenter),
        }
        self.keycodes = self._read_layout()
        self.display = Q.CGMainDisplayID()
        self._displays_cache, self._displays_t = [], -1.0

    def _read_layout(self):
        """Caractère -> code de touche pour la disposition active (AZERTY, etc.).

        Lit la disposition avec UCKeyTranslate, sans touches mortes. (Traduire des
        CGEvent synthétiques ne convient pas : l'état des touches mortes fuit d'un
        appel à l'autre, et ⇧ est ignoré.) Sans disposition lisible, les raccourcis
        sont refusés : un repli QWERTY ferait de ⌘A un ⌘Q sur un Mac AZERTY.
        """
        try:
            name, translate = _keyboard_layout()
        except Exception as e:  # noqa: BLE001
            log.error("disposition clavier illisible (%s) : raccourcis ⌘/⌃/⌥ désactivés", e)
            return {}
        table = {}
        # ⌘ d'abord (dispositions « … – QWERTY ⌘ »), puis sans modificateur, puis ⇧ :
        # sur AZERTY, ⌘1 vise ainsi la touche « & / 1 ».
        for mods in (0x01, 0x00, 0x02):
            for code in CHAR_KEYCODES:
                s = translate(code, mods)
                if s and len(s) == 1 and s.isprintable() and not s.isspace():
                    table.setdefault(s.lower(), code)
        top = "".join(translate(k, 0) or "?" for k in (12, 13, 14, 15, 17, 16))
        log.info("disposition clavier détectée : %s, %d caractères (rangée du haut : %s)",
                 name, len(table), top)
        if len(table) < 20:
            log.error("disposition clavier incomplète : raccourcis ⌘/⌃/⌥ désactivés")
            return {}
        return table

    # -- écrans : l'image montre l'écran où se trouve le curseur.

    def _displays(self):
        """[(id, x, y, w, h)] des écrans actifs (hors recopies), principal en premier ;
        relu au plus 4 fois par seconde (écran branché ou débranché)."""
        now = time.monotonic()
        if now - self._displays_t > 0.25:
            Q = self.Q
            err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
            main = Q.CGMainDisplayID()
            found = []
            for d in (ids[:n] if not err else [main]):
                if Q.CGDisplayMirrorsDisplay(d):
                    continue
                b = Q.CGDisplayBounds(d)
                found.append((d, b.origin.x, b.origin.y, b.size.width, b.size.height))
            found.sort(key=lambda e: (e[0] != main, e[1], e[2]))
            self._displays_cache, self._displays_t = found or self._displays_cache, now
        return self._displays_cache

    def displays_changed(self):
        """Écran retaillé, ajouté ou retiré : relire les écrans au prochain événement
        (sinon les clics suivants seraient placés avec l'ancienne taille)."""
        self._displays_t = -1.0

    def _display_at(self, x, y):
        for e in self._displays():
            if e[1] <= x < e[1] + e[3] and e[2] <= y < e[2] + e[4]:
                return e
        return None

    def _current(self):
        ds = self._displays()
        cur = next((e for e in ds if e[0] == self.display), None)
        if cur is None:  # écran débranché : retour au principal
            cur = ds[0]
            self.display = cur[0]
        return cur

    def _bounds(self):
        return self._current()[1:]

    def _pos(self):
        p = self.Q.CGEventGetLocation(self.Q.CGEventCreate(None))
        return p.x, p.y

    def cursor(self):
        """(x, y) relatifs à l'écran affiché, numéro de cet écran, nombre d'écrans.

        Si le curseur est passé sur un autre écran (trackpad, souris du Mac), l'image suit."""
        x, y = self._pos()
        here = self._display_at(x, y)
        if here and here[0] != self.display:
            self.display = here[0]
        ds = self._displays()
        _, ox, oy, w, h = cur = self._current()
        return (x - ox) / w, (y - oy) / h, ds.index(cur), len(ds)

    def next_display(self):
        """Affiche l'écran suivant : le curseur part au centre de celui-ci."""
        ds = self._displays()
        if len(ds) < 2:
            return
        i = (ds.index(self._current()) + 1) % len(ds)
        d, ox, oy, w, h = ds[i]
        self.display = d
        self._goto(ox + w / 2, oy + h / 2)

    def _flags(self, mods):
        flags = 0
        for m in mods:
            flags |= self.flags.get(m, 0)
        return flags

    def _post_mouse(self, kind, x, y, button=0, delta=None):
        Q = self.Q
        ev = Q.CGEventCreateMouseEvent(None, kind, (x, y), button)
        Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, self.click_state)
        if self.mouse_flags:  # ⌘-clic, ⇧-clic, ⌥-glisser…
            Q.CGEventSetFlags(ev, self.mouse_flags)
        if delta:  # certaines apps lisent le déplacement relatif d'un glisser
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventDeltaX, int(round(delta[0])))
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventDeltaY, int(round(delta[1])))
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def _goto(self, x, y):
        Q = self.Q
        here = self._display_at(x, y)
        if here is None:  # hors de tout écran : on reste au bord de l'écran affiché
            ox, oy, w, h = self._bounds()
            x = min(max(x, ox), ox + w - 1)
            y = min(max(y, oy), oy + h - 1)
        else:  # passage sur un écran voisin : l'image suit
            self.display = here[0]
        px, py = self._pos()
        delta = (x - px, y - py)
        held = next((b for b in MOUSE_BUTTONS if b in self.down), None)
        if held:
            _, _, dragged, number = self.buttons[held]
            self._post_mouse(dragged, x, y, number, delta)
        else:
            self._post_mouse(Q.kCGEventMouseMoved, x, y, delta=delta)

    def move(self, dx, dy):
        self.mouse_flags = 0
        x, y = self._pos()
        self._goto(x + dx, y + dy)

    def move_to(self, nx, ny, mods=()):
        # Une position sur l'image reste sur l'écran affiché (le bord droit, x = 1,
        # appartiendrait sinon à l'écran voisin).
        self.mouse_flags = self._flags(mods)
        ox, oy, w, h = self._bounds()
        self._goto(ox + min(nx * w, w - 1), oy + min(ny * h, h - 1))

    def button(self, button, down, drag=False, mods=()):
        """`drag` : appui qui commence un glisser-déposer, jamais compté comme double-clic
        (sinon « tape puis glisser » ouvrirait le fichier dans le Finder).
        `mods` : touches tenues sur le clavier d'un autre Mac (⌘-clic, ⌃-clic…)."""
        x, y = self._pos()
        pressed, released, _, number = self.buttons[button]
        self.mouse_flags = self._flags(mods)
        if down:
            t, lx, ly, lb = self.last_click
            near = abs(x - lx) <= DOUBLE_CLICK_PX and abs(y - ly) <= DOUBLE_CLICK_PX
            if drag:
                self.click_state = 1
            elif lb == button and near and time.monotonic() - t < DOUBLE_CLICK_S:
                self.click_state = min(self.click_state + 1, 3)
            else:
                self.click_state = 1
            self.last_click = (time.monotonic(), x, y, button)
            self.down.add(button)
        else:
            self.down.discard(button)
        self._post_mouse(pressed if down else released, x, y, number)

    def scroll(self, dx, dy, mods=()):
        Q = self.Q
        ev = Q.CGEventCreateScrollWheelEvent(
            None, Q.kCGScrollEventUnitPixel, 2, int(round(dy)), int(round(dx)))
        flags = self._flags(mods)
        if flags:  # ⌘ ou ⌥ + molette (zoom dans certaines apps)
            Q.CGEventSetFlags(ev, flags)
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def key(self, key, mods, phys=None):
        """`phys` : code de position (PHYSICAL_KEYS), repli des raccourcis dont le caractère
        n'existe pas dans la disposition du Mac."""
        Q = self.Q
        flags = self._flags(mods)
        code = SPECIAL_KEYS.get(key)
        shortcut = bool(set(mods) & {"cmd", "ctrl", "alt"})
        if code is None and shortcut:
            code = self.keycodes.get(key.lower()) if key else None
            if code is None:
                code = phys
            if code is None:
                log.warning("pas de touche pour %r dans la disposition active", key)
                return
        elif code is None and not key:
            return
        for is_down in (True, False):
            if code is not None:
                ev = Q.CGEventCreateKeyboardEvent(None, code, is_down)
                Q.CGEventSetFlags(ev, flags)
            else:  # texte : indépendant de la disposition du Mac
                ev = Q.CGEventCreateKeyboardEvent(None, 0, is_down)
                Q.CGEventSetFlags(ev, 0)
                Q.CGEventKeyboardSetUnicodeString(ev, len(key.encode("utf-16-le")) // 2, key)
            Q.CGEventPost(Q.kCGHIDEventTap, ev)


# Touches spéciales et de modification en « keysyms » X11, la langue du Partage d'écran.
# Vérifié sur macOS 27 : Alt_L (0xFFE9) vaut ⌘ et Meta_L (0xFFE7) vaut ⌥.
KEYSYMS = {
    "Enter": 0xFF0D, "Tab": 0xFF09, "Space": 0x20, "Backspace": 0xFF08, "Escape": 0xFF1B,
    "ArrowLeft": 0xFF51, "ArrowUp": 0xFF52, "ArrowRight": 0xFF53, "ArrowDown": 0xFF54,
    "Delete": 0xFFFF, "Home": 0xFF50, "End": 0xFF57, "PageUp": 0xFF55, "PageDown": 0xFF56,
    **{"F%d" % i: 0xFFBD + i for i in range(1, 13)},
}
MOD_KEYSYMS = {"shift": 0xFFE1, "ctrl": 0xFFE3, "alt": 0xFFE7, "cmd": 0xFFE9}
BUTTON_MASKS = {"left": 1, "right": 2, "middle": 4}


def _keysym(char):
    cp = ord(char)
    if cp in (10, 13):
        return KEYSYMS["Enter"]
    if cp == 9:
        return KEYSYMS["Tab"]
    if cp < 0x20 or cp == 0x7F:
        return None
    return cp if cp <= 0xFF else 0x01000000 + cp


class SessionInput:
    """Clavier et souris vers la session « à part », par la connexion de SessionSource.

    Même interface que QuartzInput. Le Partage d'écran traduit lui-même chaque caractère en
    touche de la disposition de la session (AZERTY, ⇧ et ⌥ compris). Un caractère qu'aucune
    touche ne produit (emoji, flèche, symbole) serait ignoré par le Mac : ce texte-là passe
    par le presse-papiers de la session, collé avec ⌘V, puis le presse-papiers est remis."""

    def __init__(self, source, keycodes=None):
        self.source = source
        self.keycodes = keycodes or {}  # caractère -> code de touche (raccourcis)
        self.base = {}  # code de touche -> caractère sans modificateur
        try:
            _, translate = _keyboard_layout()
            self.base = {c: translate(c, 0) for c in CHAR_KEYCODES}
        except Exception as e:  # noqa: BLE001
            log.warning("disposition clavier illisible pour la session à part (%s)", e)
        self.down = set()
        self.x = self.y = None
        self.last_click = (0.0, 0.0, 0.0, None)
        self.click_state = 1
        self.held = []  # touches de modification tenues pendant un clic
        self._clip_lock = threading.Lock()
        self._clip = None  # (presse-papiers d'avant le collage, minuterie qui le remet)
        self._pasted_at = 0.0

    def _client(self):
        c = self.source.client
        if c is None or c.closed or not c.can_control or not c.serial:
            return None
        if c.mode != "own" and console_state()[1]:
            return None  # ce serait l'écran de la personne devant le Mac : jamais
        return c

    def ready(self):
        return self._client() is not None

    def _pos(self, c):
        if self.x is None or not (0 <= self.x < c.width and 0 <= self.y < c.height):
            self.x, self.y = c.width / 2, c.height / 2
        return self.x, self.y

    def _mask(self):
        return sum(BUTTON_MASKS[b] for b in self.down)

    def _paste(self, c, text):
        """Colle `text` dans la session : le serveur tourne dans cette session, c'est donc le
        même presse-papiers. Ce qu'il contenait est remis une demi-seconde plus tard."""
        from AppKit import NSPasteboard, NSPasteboardItem, NSPasteboardTypeString

        pb = NSPasteboard.generalPasteboard()
        # Laisser à l'application le temps de lire le collage précédent avant de le remplacer.
        time.sleep(max(0.0, self._pasted_at + 0.2 - time.monotonic()))
        with self._clip_lock:
            if self._clip is None:
                saved = []
                for item in pb.pasteboardItems() or ():
                    data = [(t, item.dataForType_(t)) for t in item.types()]
                    saved.append([(t, d) for t, d in data if d is not None])
            else:  # un collage vient d'avoir lieu : garder ce qui était là avant lui
                saved, timer = self._clip
                timer.cancel()
            pb.clearContents()
            pb.setString_forType_(text, NSPasteboardTypeString)
            mine = pb.changeCount()

            def restore():
                with self._clip_lock:
                    if self._clip is None or self._clip[1] is not timer:
                        return
                    self._clip = None
                    if pb.changeCount() != mine:
                        return  # autre chose a été copié entre-temps : ne pas l'écraser
                    pb.clearContents()
                    items = []
                    for types in saved:
                        item = NSPasteboardItem.alloc().init()
                        for t, d in types:
                            item.setData_forType_(d, t)
                        items.append(item)
                    if items:
                        pb.writeObjects_(items)

            timer = threading.Timer(0.6, restore)
            timer.daemon = True
            self._clip = (saved, timer)
            timer.start()
        c.key_event(MOD_KEYSYMS["cmd"], True)
        time.sleep(0.03)
        c.key_event(0x76, True)  # v
        c.key_event(0x76, False)
        c.key_event(MOD_KEYSYMS["cmd"], False)
        self._pasted_at = time.monotonic()

    def _mods(self, c, mods, down):
        for m in (mods if down else reversed(mods)):
            c.key_event(MOD_KEYSYMS[m], down)

    def cursor(self):
        c = self._client()
        if c is None:
            return None
        x, y = self._pos(c)
        return x / c.width, y / c.height, 0, 1

    def next_display(self):
        pass

    def _goto(self, c, x, y):
        self.x, self.y = min(max(x, 0), c.width - 1), min(max(y, 0), c.height - 1)
        c.pointer_event(self.x, self.y, self._mask(), self.click_state)

    def move(self, dx, dy):
        c = self._client()
        if c:
            x, y = self._pos(c)
            self._goto(c, x + dx, y + dy)

    def move_to(self, nx, ny, mods=()):
        c = self._client()
        if c:
            self._goto(c, nx * c.width, ny * c.height)

    def button(self, button, down, drag=False, mods=()):
        c = self._client()
        if c is None:
            self.down.clear()
            return
        x, y = self._pos(c)
        if down:
            t, lx, ly, lb = self.last_click
            near = abs(x - lx) <= DOUBLE_CLICK_PX and abs(y - ly) <= DOUBLE_CLICK_PX
            if not drag and lb == button and near and time.monotonic() - t < DOUBLE_CLICK_S:
                self.click_state = min(self.click_state + 1, 3)
            else:
                self.click_state = 1
            self.last_click = (time.monotonic(), x, y, button)
            self.held = list(mods)
            if self.held:  # ⌘-clic, ⇧-clic… : le Mac met un instant à tenir compte de la touche
                self._mods(c, self.held, True)
                time.sleep(0.03)
            self.down.add(button)
        else:
            self.down.discard(button)
        c.pointer_event(x, y, self._mask(), self.click_state)
        if not down and not self.down:
            self._mods(c, self.held, False)
            self.held = []

    def scroll(self, dx, dy, mods=()):
        c = self._client()
        if c:
            x, y = self._pos(c)
            self._mods(c, mods, True)
            c.scroll_event(dx, dy, x, y)
            self._mods(c, mods, False)

    def key(self, key, mods, phys=None):
        c = self._client()
        if c is None:
            return
        special = KEYSYMS.get(key)
        if special is None and not set(mods) & {"cmd", "ctrl", "alt"}:
            if any(ord(ch) >= 0x2190 for ch in key):  # flèches, symboles, emoji : aucune touche
                try:
                    self._paste(c, key)
                except Exception as e:  # noqa: BLE001
                    log.warning("collage du texte impossible dans la session à part (%s)", e)
                return
            for char in key:  # texte : le Mac choisit la touche, ⇧ et ⌥ compris
                sym = _keysym(char)
                if sym:
                    c.key_event(sym, True)
                    c.key_event(sym, False)
            return
        if special is None:  # raccourci : la touche à cette position, sans ⇧ ni ⌥ ajoutés
            code = self.keycodes.get(key.lower()) if key else None
            if code is None:
                code = phys
            char = self.base.get(code) if code is not None else None
            special = _keysym(char or key[:1]) if (char or key) else None
            if special is None:
                log.warning("pas de touche pour %r dans la disposition active", key)
                return
        self._mods(c, mods, True)
        c.key_event(special, True)
        c.key_event(special, False)
        self._mods(c, mods, False)


class AutoInput:
    """Clavier et souris vers l'écran du Mac tant que la session du serveur est devant
    l'écran ; sinon vers cette session « à part » dès que son image arrive ; sinon nulle part."""

    def __init__(self, local, session):
        self.local, self.session = local, session

    def _target(self):
        if console_state()[0]:
            return self.local
        return self.session if self.session.ready() else None

    def ready(self):
        return self._target() is not None

    @property
    def down(self):
        t = self._target()
        return t.down if t else set()

    def displays_changed(self):
        self.local.displays_changed()

    def cursor(self):
        t = self._target()
        return t.cursor() if t else None

    def _call(self, name, *a, **kw):
        t = self._target()
        if t:
            getattr(t, name)(*a, **kw)

    def next_display(self):
        self._call("next_display")

    def move(self, dx, dy):
        self._call("move", dx, dy)

    def move_to(self, nx, ny, mods=()):
        self._call("move_to", nx, ny, mods)

    def button(self, button, down, drag=False, mods=()):
        self._call("button", button, down, drag=drag, mods=mods)

    def scroll(self, dx, dy, mods=()):
        self._call("scroll", dx, dy, mods)

    def key(self, key, mods, phys=None):
        self._call("key", key, mods, phys)


_console = {"at": 0.0, "on": True, "user": ""}


def console_state():
    """(la session de ce serveur est-elle celle devant l'écran ?, nom de la personne devant).

    Avec le changement rapide d'utilisateur, une session passée en arrière-plan continue de
    tourner, mais sa capture se fige et CGEventPost(kCGHIDEventTap) envoie le clavier et la
    souris à la session affichée, donc à quelqu'un d'autre : il ne faut alors rien injecter.
    Le nom est vide si personne n'est connecté devant l'écran (fenêtre de connexion)."""
    now = time.monotonic()
    if sys.platform != "darwin" or now - _console["at"] < 0.5:
        return _console["on"], _console["user"]
    import Quartz as Q
    session = Q.CGSessionCopyCurrentDictionary()
    on = bool(session and session.get("kCGSSessionOnConsoleKey"))
    user = ""
    if not on:
        try:
            owner = pwd.getpwuid(os.stat("/dev/console").st_uid)
            if owner.pw_uid >= 500:
                user = owner.pw_gecos.split(",")[0] or owner.pw_name
        except (OSError, KeyError):
            pass
    if on != _console["on"]:
        log.info("écran du Mac : %s", "de retour sur cette session" if on else
                 "utilisé par %s, entrées locales bloquées" % (user or "la fenêtre de connexion"))
    _console.update(at=now, on=on, user=user)
    return on, user


def _mods(msg):
    return [m for m in msg.get("mods", []) if m in ("cmd", "ctrl", "alt", "shift")]


def handle_input(inp, msg):
    t = msg.get("t")
    if t == "move":
        inp.move(float(msg["dx"]), float(msg["dy"]))
    elif t == "moveto":
        inp.move_to(min(max(float(msg["x"]), 0), 1), min(max(float(msg["y"]), 0), 1),
                    _mods(msg))
    elif t in ("down", "up"):
        b = msg.get("b") if msg.get("b") in MOUSE_BUTTONS else "left"
        inp.button(b, t == "down", drag=bool(msg.get("drag")), mods=_mods(msg))
    elif t == "display":
        inp.next_display()
    elif t == "scroll":
        inp.scroll(float(msg.get("dx", 0)), float(msg.get("dy", 0)), _mods(msg))
    elif t == "key":
        key = str(msg["key"])
        mods = _mods(msg)
        phys = PHYSICAL_KEYS.get(msg.get("code"))
        if key not in SPECIAL_KEYS:
            # Un nom de touche inconnu ne doit pas être tapé en toutes lettres ; seul un
            # caractère (ou un emoji composé) passe comme texte. Exception : un raccourci
            # sur une touche morte (⌘ + ^ donne « Dead ») part par sa position.
            if len(key) > 1 and key.isascii():
                if phys is None or not set(mods) & {"cmd", "ctrl", "alt"}:
                    log.warning("touche inconnue ignorée : %r", key)
                    return
                key = ""
            key = key[:8]
        if key or phys is not None:
            inp.key(key, mods, phys)

# ------------------------------------------------------------------ vidéo


def _even_size(w, h, max_width):
    scale = min(1.0, max_width / w)
    return max(2, int(w * scale) // 2 * 2), max(2, int(h * scale) // 2 * 2)


class ScreenSource:
    """Capture de l'écran affiché (`inp.display`, celui du curseur), convertie en yuv420p
    dans un fil dédié.

    ScreenCaptureKit (macOS 12.3+) livre des images déjà réduites, à la cadence
    voulue ; mss (CGWindowListCreateImage) sert de repli : ~100 ms par image sur
    un écran Retina, soit moins de 10 images/s quelle que soit --max-width.
    """

    def __init__(self, max_width, fps=30, inp=None):
        self.max_width, self.fps, self.inp = max_width, fps, inp
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.sct = None
        self.sck = None  # démarré à la première image demandée, pas au lancement
        self.sck_failed = False
        self._resume = False

    def _wanted(self):
        import Quartz as Q
        return getattr(self.inp, "display", None) or Q.CGMainDisplayID()

    def _start_sck(self, display):
        try:
            self.sck = _SCKCapture(self.max_width, self.fps, display)
            log.info("capture : ScreenCaptureKit, écran %s, %dx%d",
                     display, self.sck.width, self.sck.height)
        except Exception as e:  # noqa: BLE001
            self.sck_failed = True
            log.warning("ScreenCaptureKit indisponible (%s) : repli sur mss, plus lent", e)

    def _grab_mss(self, display):
        if self.sct is None:
            import mss
            self.sct = (getattr(mss, "MSS", None) or mss.mss)()
        import Quartz as Q
        err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
        ids = list(ids[:n]) if not err else []
        i = ids.index(display) + 1 if display in ids else 1  # mss suit le même ordre
        shot = self.sct.grab(self.sct.monitors[min(i, len(self.sct.monitors) - 1)])
        return np.frombuffer(shot.raw, dtype=np.uint8).reshape(shot.height, shot.width, 4)

    def resume(self):
        """Nouvelle connexion : relance la capture si macOS l'avait arrêtée."""
        self._resume = True

    def _grab(self):
        resume, self._resume = self._resume, False
        display = self._wanted()
        if self.sck is not None and self.sck.stopped and resume:
            self.sck = None
        if self.sck is not None and (
                self.sck.display != display  # autre écran affiché
                or self.sck.points != display_points(display) != (0, 0)):  # écran retaillé
            self.sck.stop()
            self.sck = None
        if self.sck is None and not self.sck_failed:
            self._start_sck(display)
        sck = self.sck
        arr = sck.latest(timeout=1.0) if sck else self._grab_mss(display)
        if arr is None:  # pas encore d'image, ou capture arrêtée depuis macOS : noir
            arr = np.zeros((sck.height, sck.width, 4), np.uint8)
        w, h = _even_size(arr.shape[1], arr.shape[0], self.max_width)
        return VideoFrame.from_ndarray(arr, format="bgra").reformat(
            width=w, height=h, format="yuv420p")

    async def frame(self):
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._grab)

    def close(self):
        if self.sck:
            self.sck.stop()
            self.sck = None

    def _idle(self):
        if self.sck is not None:
            self.close()
            log.info("capture arrêtée : plus personne ne regarde")

    async def idle(self):
        """Plus personne ne regarde : arrête la capture (la prochaine image la relance).

        Sinon macOS continue d'enregistrer l'écran entre deux connexions, ce qui peut
        bloquer les vidéos protégées (Netflix…) sur l'écran du Mac lui-même. Passe par
        le fil de capture pour ne pas croiser une image en cours.
        """
        await asyncio.get_running_loop().run_in_executor(self.pool, self._idle)


def _session_displays():
    try:
        import Quartz as Q
        _, ids, n = Q.CGGetOnlineDisplayList(8, None, None)
        return ", ".join("n° %d (%dx%d)" % (d, Q.CGDisplayPixelsWide(d), Q.CGDisplayPixelsHigh(d))
                         for d in ids[:n]) or "aucun"
    except Exception as e:  # noqa: BLE001
        return "illisible (%s)" % e


class SessionSource:
    """La session de l'utilisateur du serveur, prise par le Partage d'écran du Mac (rfb.py).

    Sert quand quelqu'un d'autre est devant l'écran (changement rapide d'utilisateur) : la
    capture locale est alors figée, mais le Partage d'écran sait ouvrir la session « à part »,
    sur un écran virtuel, sans toucher à l'écran de l'autre personne.

    `state` dit à la page où on en est : None (pas en service), « wait », « ok », ou la raison
    de l'échec."""

    def __init__(self, max_width, choice="own"):
        self.max_width, self.choice = max_width, choice
        self.user = getpass.getuser()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.client = None
        self.retry_at = 0.0
        self.state = None
        self._frame, self._serial, self._blank = None, -1, None

    @property
    def remote(self):
        return self.state

    def _black(self):
        if self._blank is None:
            self._blank = VideoFrame.from_ndarray(
                np.zeros((720, 1280, 3), np.uint8), format="rgb24").reformat(format="yuv420p")
        return self._blank

    def _connect(self):
        import rfb
        self.retry_at = time.monotonic() + 5
        password = rfb.keychain_password(self.user)
        if not password:
            self.state = "le mot de passe du compte n'est pas dans le Trousseau"
            return None
        client = rfb.RFBClient()
        try:
            client.connect(self.user, password, self.choice)
        except (OSError, rfb.RFBError) as e:
            self.state = str(e) or type(e).__name__
            if "mot de passe" in self.state:  # ne pas marteler le compte avec un mauvais mot de passe
                self.retry_at = time.monotonic() + 300
            log.warning("Partage d'écran : %s", self.state)
            return None
        finally:
            del password
        on, other = console_state()
        if client.mode != "own" and not on and other:
            # Le Mac n'a pas demandé quelle session ouvrir : cette connexion montrerait, et
            # piloterait, l'écran de la personne assise devant le Mac.
            client.close()
            self.state = "le Mac n'a pas proposé d'ouvrir ta session à part"
            log.warning("Partage d'écran : %s", self.state)
            return None
        log.info("capture : Partage d'écran, session %s (%s), %dx%d",
                 self.user, client.mode, client.width, client.height)
        self._serial = -1
        return client

    def _grab(self):
        c = self.client
        if c is not None and c.closed:
            self.state, self.client, c = c.error or "connexion perdue", None, None
        on, other = console_state()
        if c is not None and c.mode != "own" and not on and other:
            # Connexion ouverte sur la fenêtre de connexion du Mac, où quelqu'un d'autre vient
            # d'ouvrir sa session : elle suit l'écran du Mac, donc le sien. La refaire « à part ».
            c.close()
            self.state, self.client, c, self._frame = "wait", None, None, None
            self.retry_at = 0.0
            log.info("Partage d'écran : %s est devant l'écran, reconnexion à part", other)
        if c is None:
            if time.monotonic() < self.retry_at:
                time.sleep(0.03)
                return self._frame or self._black()
            if self.state is None:
                self.state = "wait"
            c = self.client = self._connect()
            if c is None:
                return self._black()
        if c.serial == 0:  # connecté, première image pas encore arrivée
            time.sleep(0.03)
            return self._frame or self._black()
        if c.serial == self._serial:
            c.nudge()
        else:
            if self._serial == -1:
                # Pour le diagnostic : en session « à part », ce doit être un écran d'appoint du
                # Partage d'écran, pas l'écran branché au Mac (vu le 18/12/2026 : les deux
                # sessions mélangées sur l'écran réel après un essai de changement de taille).
                log.info("Partage d'écran : écran vu par la session, %s", _session_displays())
            with c.lock:
                serial = c.serial
                frame = VideoFrame.from_ndarray(c.fb, format="bgra")
            w, h = _even_size(frame.width, frame.height, self.max_width)
            self._frame, self._serial = frame.reformat(width=w, height=h, format="yuv420p"), serial
            # Sans session devant l'écran, le Mac montre sa fenêtre de connexion (« login »).
            self.state = "ok" if c.mode == "own" or console_state()[0] else "login"
        return self._frame

    async def frame(self):
        return await asyncio.get_running_loop().run_in_executor(self.pool, self._grab)

    def resume(self):
        self.retry_at = 0.0

    def _idle(self):
        if self.client is not None:
            self.client.close()
            self.client = None
            log.info("Partage d'écran : session refermée, plus personne ne regarde")
        self.state, self._frame, self.retry_at = None, None, 0.0

    async def idle(self):
        await asyncio.get_running_loop().run_in_executor(self.pool, self._idle)


class AutoSource:
    """L'écran du Mac tant que la session du serveur est devant l'écran ; sinon cette session
    « à part », par le Partage d'écran."""

    def __init__(self, local, session):
        self.local, self.session, self.current = local, session, local

    @property
    def remote(self):
        return self.session.state if self.current is self.session else None

    def resume(self):
        self.local.resume()
        self.session.resume()

    async def frame(self):
        src = self.local if console_state()[0] else self.session
        if src is not self.current:
            await self.current.idle()
            self.current = src
            src.resume()
        return await src.frame()

    async def idle(self):
        await self.local.idle()
        await self.session.idle()


_SCK = {}


def display_points(display):
    import Quartz as Q
    b = Q.CGDisplayBounds(display)
    return int(b.size.width), int(b.size.height)


def _sck_runtime():
    """Charge ScreenCaptureKit et déclare, une seule fois, la classe qui reçoit les images."""
    if _SCK:
        return _SCK
    import objc
    import ScreenCaptureKit as SCK
    from Foundation import NSObject

    # Le module CoreMedia de PyObjC ne se charge pas avec tous les Python
    # (libswiftCoreMedia introuvable) : on passe par ctypes.
    vp = ctypes.c_void_p
    cm = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreMedia.framework/CoreMedia")
    cv = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreVideo.framework/CoreVideo")
    cm.CMSampleBufferGetImageBuffer.restype = vp
    cm.CMSampleBufferGetImageBuffer.argtypes = [vp]
    for n in ("Width", "Height", "BytesPerRow"):
        f = getattr(cv, "CVPixelBufferGet" + n)
        f.restype, f.argtypes = ctypes.c_size_t, [vp]
    cv.CVPixelBufferGetBaseAddress.restype = vp
    cv.CVPixelBufferGetBaseAddress.argtypes = [vp]
    for n in ("Lock", "Unlock"):
        f = getattr(cv, f"CVPixelBuffer{n}BaseAddress")
        f.restype, f.argtypes = ctypes.c_int32, [vp, ctypes.c_uint64]
    objc.createOpaquePointerType("CMSampleBufferRef", b"^{opaqueCMSampleBuffer=}")

    class MacRemoteStreamOutput(NSObject, protocols=[
            objc.protocolNamed("SCStreamOutput"), objc.protocolNamed("SCStreamDelegate")]):
        def stream_didStopWithError_(self, stream, error):
            try:
                self.owner._stopped(error)
            except Exception as e:  # noqa: BLE001
                log.warning("arrêt de capture mal géré : %s", e)

        def stream_didOutputSampleBuffer_ofType_(self, stream, sbuf, kind):
            if kind != SCK.SCStreamOutputTypeScreen:
                return
            try:
                img = cm.CMSampleBufferGetImageBuffer(sbuf.__pointer__)
                if not img:  # image « inchangée » : rien à copier
                    return
                cv.CVPixelBufferLockBaseAddress(img, 1)
                try:
                    h, w = cv.CVPixelBufferGetHeight(img), cv.CVPixelBufferGetWidth(img)
                    bpr = cv.CVPixelBufferGetBytesPerRow(img)
                    raw = (ctypes.c_uint8 * (bpr * h)).from_address(
                        cv.CVPixelBufferGetBaseAddress(img))
                    arr = np.frombuffer(raw, np.uint8).reshape(h, bpr // 4, 4)[:, :w].copy()
                finally:
                    cv.CVPixelBufferUnlockBaseAddress(img, 1)
                self.owner._deliver(arr)
            except Exception as e:  # noqa: BLE001 — une exception ici tuerait le processus
                log.warning("image ignorée : %s", e)

    _SCK.update(SCK=SCK, Output=MacRemoteStreamOutput)
    return _SCK


class _SCKCapture:
    """Flux ScreenCaptureKit d'un écran ; garde la dernière image BGRA."""

    def __init__(self, max_width, fps, display_id):
        import Quartz as Q

        rt = _sck_runtime()
        SCK = rt["SCK"]
        self._cond = threading.Condition()
        self._arr = None
        self._stream = None
        self.stopped = False
        self.display = display_id

        content, err = self._wait(SCK.SCShareableContent.getShareableContentWithCompletionHandler_)
        if err is not None or content is None:
            raise OSError(err)
        displays = {d.displayID(): d for d in content.displays()}
        display = displays.get(display_id) or displays[Q.CGMainDisplayID()]
        flt = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(display, [])
        # Taille en points lue par CoreGraphics (à jour juste après un changement de taille,
        # contrairement à ScreenCaptureKit) : ScreenSource la compare pour relancer la capture.
        self.points = display_points(display_id)
        mode = Q.CGDisplayCopyDisplayMode(display.displayID())
        if mode:
            px_w, px_h = Q.CGDisplayModeGetPixelWidth(mode), Q.CGDisplayModeGetPixelHeight(mode)
        else:  # écran virtuel : pas de mode lisible, l'échelle Retina vient de ScreenCaptureKit
            try:
                scale = SCK.SCShareableContent.infoForFilter_(flt).pointPixelScale()
            except Exception:  # noqa: BLE001 — avant macOS 14
                scale = 1
            pts = self.points if self.points != (0, 0) else (display.width(), display.height())
            px_w, px_h = int(pts[0] * scale), int(pts[1] * scale)
        self.width, self.height = _even_size(px_w, px_h, max_width)

        cfg = SCK.SCStreamConfiguration.alloc().init()
        cfg.setWidth_(self.width)
        cfg.setHeight_(self.height)
        cfg.setMinimumFrameInterval_((1, fps, 1, 0))  # CMTime 1/fps
        cfg.setPixelFormat_(int.from_bytes(b"BGRA", "big"))
        cfg.setShowsCursor_(False)  # la page dessine son propre curseur
        cfg.setQueueDepth_(3)
        self._output = rt["Output"].alloc().init()  # reçoit les images et l'arrêt
        self._output.owner = self
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(
            flt, cfg, self._output)
        ok, err = stream.addStreamOutput_type_sampleHandlerQueue_error_(
            self._output, SCK.SCStreamOutputTypeScreen, None, None)
        if not ok:
            raise OSError(err)
        (err,) = self._wait(stream.startCaptureWithCompletionHandler_)
        if err is not None:
            raise OSError(err)
        self._stream = stream

    @staticmethod
    def _wait(start):
        done, box = threading.Event(), {}

        def handler(*a):  # bloc ObjC : ne doit rien renvoyer
            box["r"] = a
            done.set()
        start(handler)
        if not done.wait(10):
            raise TimeoutError("ScreenCaptureKit ne répond pas")
        return box["r"]

    def _deliver(self, arr):
        with self._cond:
            self._arr = arr
            self._cond.notify_all()

    def _stopped(self, error):
        """macOS a coupé le flux (« Arrêter le partage » dans la barre des menus, veille…).

        Sans cela, la dernière image resterait figée sur le téléphone.
        """
        why = error.localizedDescription() if error is not None else "sans erreur"
        log.warning("capture arrêtée par macOS (%s) : image noire ; recharge la page du "
                    "téléphone pour la relancer", why)
        with self._cond:
            self.stopped, self._stream, self._arr = True, None, None
            self._cond.notify_all()

    def latest(self, timeout):
        with self._cond:
            if self._arr is None and not self.stopped:
                self._cond.wait(timeout)
            return self._arr

    def stop(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                self._wait(stream.stopCaptureWithCompletionHandler_)
            except Exception:  # noqa: BLE001
                pass


# Taille maximale de l'écran virtuel, en points (rendu Retina : pixels ×2). Couvre l'écran
# d'un MacBook (1512x982, 1728x1117) ; au-delà, la taille est réduite en gardant le format.
FIT_MAX = (1920, 1200)
# Écran de secours que macOS crée quand aucun écran n'est branché : 1920x1080, sans Retina.
# Fabricant « unkn », modèle « virt ». L'écran virtuel Retina le remplace.
MACOS_PLACEHOLDER = (0x756E6B6E, 0x76697274)


def fit_size(w, h, default):
    """Taille d'écran virtuel (points) demandée par la page : w x h, à l'horizontale, réduite
    au besoin à FIT_MAX en gardant le format. Sans taille (ancienne page) : `default`."""
    try:
        w, h = float(w), float(h)
    except (TypeError, ValueError):
        return default
    w, h = max(w, h), min(w, h)
    if h < 360:
        return default
    k = min(1.0, FIT_MAX[0] / w, FIT_MAX[1] / h)
    return int(w * k) // 2 * 2, int(h * k) // 2 * 2


class VirtualDisplay:
    """Écran virtuel, par l'API privée CGVirtualDisplay de CoreGraphics (celle de BetterDisplay
    ou DeskPad). Il existe tant que l'objet vit dans ce processus : l'arrêt du serveur le retire.

    `width` × `height` en points, rendus en Retina (pixels ×2). `resize` en change la taille
    sans le recréer : les fenêtres restent dessus.
    """

    _queue = None

    def __init__(self, width, height):
        import objc

        C = objc.lookUpClass  # objc.nosuchclass_error si macOS ne la fournit pas
        if VirtualDisplay._queue is None:  # file GCD exigée par l'API, créée une fois
            libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            libc.dispatch_queue_create.restype = ctypes.c_void_p
            libc.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
            VirtualDisplay._queue = objc.objc_object(
                c_void_p=libc.dispatch_queue_create(b"mac-remote.virtual-display", None))
        with objc.autorelease_pool():
            desc = C("CGVirtualDisplayDescriptor").alloc().init()
            desc.setQueue_(VirtualDisplay._queue)
            desc.setName_("mac-remote")
            max_w, max_h = max(width, FIT_MAX[0]), max(height, FIT_MAX[1])
            desc.setMaxPixelsWide_(max_w * 2)
            desc.setMaxPixelsHigh_(max_h * 2)
            # Taille physique d'un écran Retina (~220 pixels par pouce).
            desc.setSizeInMillimeters_((width * 2 / 220 * 25.4, height * 2 / 220 * 25.4))
            desc.setVendorID_(0x6D72)
            desc.setProductID_(1)
            desc.setSerialNum_(1)
            vd = C("CGVirtualDisplay").alloc().initWithDescriptor_(desc)
            if vd is None:
                raise OSError("macOS refuse de créer l'écran virtuel")
            if not self._apply(vd, width, height):
                raise OSError("macOS refuse la définition de l'écran virtuel")
        self._vd, self.id = vd, vd.displayID()
        self.size = (width, height)

    @staticmethod
    def _apply(vd, width, height):
        import objc
        C = objc.lookUpClass
        settings = C("CGVirtualDisplaySettings").alloc().init()
        settings.setHiDPI_(1)
        settings.setModes_([C("CGVirtualDisplayMode").alloc()
                            .initWithWidth_height_refreshRate_(width, height, 60.0)])
        return bool(vd.applySettings_(settings))

    def resize(self, width, height):
        import objc
        with objc.autorelease_pool():
            ok = self._apply(self._vd, width, height)
        if ok:
            self.size = (width, height)
        return ok

    def close(self):
        import objc
        with objc.autorelease_pool():
            self._vd = None


class VirtualDisplayKeeper:
    """Garde un écran à capturer. Mode « auto » : un écran virtuel apparaît quand aucun vrai
    écran n'est branché (Mac mini sans moniteur) et s'efface quand un écran revient.
    Mode « always » : l'écran virtuel reste, en plus des autres (pastille « Écran 1/2 »)."""

    def __init__(self, mode, size):
        self.mode, self.default = mode, size
        self.size = size  # taille voulue : celle de l'appareil qui pilote, sinon `default`
        self.vd = None
        self.failed = False
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def _others(self):
        """Vrais écrans branchés (ni le nôtre, ni l'écran de secours de macOS)."""
        import Quartz as Q
        err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
        own = self.vd.id if self.vd else None
        return [] if err else [
            d for d in ids[:n] if d != own and
            (Q.CGDisplayVendorNumber(d), Q.CGDisplayModelNumber(d)) != MACOS_PLACEHOLDER]

    def check(self):
        """Crée ou retire l'écran virtuel selon les écrans branchés."""
        with self._lock:
            self._check()

    def _check(self):
        if self.failed:
            return
        want = self.mode == "always" or not self._others()
        if want and self.vd is None:
            if not console_state()[0]:
                # Session en arrière-plan (quelqu'un d'autre est devant l'écran) : la liste des
                # écrans n'y est pas fiable, et un écran virtuel créé d'ici touche l'affichage
                # de tout le Mac, donc l'écran de l'autre personne. Vu le 18/12/2026 à 20:58.
                return
            try:
                self.vd = VirtualDisplay(*self.size)
            except Exception as e:  # noqa: BLE001 — sans écran virtuel, le serveur continue
                self.failed = True
                log.error("écran virtuel impossible (%s) : sans écran branché, image indisponible", e)
                return
            log.info("écran virtuel %s ajouté (%dx%d points, Retina)%s", self.vd.id, *self.size,
                     "" if self.mode == "always" else " : aucun écran branché")
            self._wait_active(self.vd.id)
        elif not want and self.vd is not None:
            self.vd.close()
            self.vd = None
            log.info("écran branché : écran virtuel retiré")

    def fit(self, w=None, h=None):
        """Donne à l'écran virtuel la taille demandée par la page (w x h points, à la forme de
        l'écran de l'appareil qui pilote), ou la taille par défaut sans w ni h."""
        size = fit_size(w, h, self.default) if w and h else self.default
        with self._lock:
            self.size = size
            if self.vd is None or self.vd.size == size:
                return
            if self.vd.resize(*size):
                log.info("écran virtuel : %dx%d points (Retina)", *size)
            else:
                log.warning("écran virtuel : macOS refuse la taille %dx%d", *size)

    @staticmethod
    def _wait_active(display, timeout=3.0):
        import Quartz as Q
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            err, ids, n = Q.CGGetActiveDisplayList(16, None, None)
            if not err and display in ids[:n]:
                return
            time.sleep(0.1)

    def start(self):
        def loop():
            while not self._stop.wait(2.0):
                try:
                    self.check()
                except Exception as e:  # noqa: BLE001
                    log.warning("surveillance des écrans : %s", e)
        threading.Thread(target=loop, name="ecran-virtuel", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self.vd is not None:
            self.vd.close()
            self.vd = None


class TestSource:
    """Mire animée pour --dry-run."""

    def __init__(self, inp):
        self.inp, self.n = inp, 0
        yy, xx = np.mgrid[0:450, 0:720]
        self.base = np.stack([xx * 255 // 720, yy * 255 // 450, 0 * xx + 90], -1).astype(np.uint8)

    async def frame(self):
        img = self.base.copy()
        self.n += 1
        x = (self.n * 6) % 680
        img[200:240, x:x + 40] = 255
        return VideoFrame.from_ndarray(img, format="rgb24").reformat(format="yuv420p")


class ScreenH264Encoder(_h264.H264Encoder):
    """L'encodeur H.264 d'aiortc, réglé pour un écran Retina : préréglage « veryfast » (moins
    de 10 ms par image en 3024x1964 sur Apple Silicon), niveau 5.1 annoncé dans le flux (le
    niveau 3.1 d'aiortc vaut pour du 720p). Mêmes paquets RTP, même profil Baseline.

    Pour un flux régulier, une seule image clé au départ, puis seulement à la demande du
    navigateur (perte) ou quand la taille change : aiortc relance l'encodeur, donc envoie une
    image clé de plusieurs centaines de Ko, chaque fois que le débit estimé bouge de 10 %, et
    x264 en ajoute toutes les 250 images et à chaque changement de scène. Sur le Wi-Fi ou via
    Tailscale, ces rafales se perdent, le navigateur réclame une image clé, et l'image saccade.
    Ici le débit change à chaud, et un tampon VBV d'un dixième de seconde borne la taille de
    chaque image."""

    def _encode_frame(self, frame, force_keyframe):
        c = self.codec
        if c and (frame.width != c.width or frame.height != c.height):
            self.reset()
        frame.pict_type = (av.video.frame.PictureType.I if force_keyframe
                           else av.video.frame.PictureType.NONE)
        rate = self.target_bitrate
        if self.codec is None:
            c = self.codec = av.CodecContext.create("libx264", "w")
            c.width, c.height = frame.width, frame.height
            c.pix_fmt = "yuv420p"
            c.framerate = fractions.Fraction(_h264.MAX_FRAME_RATE, 1)
            c.time_base = fractions.Fraction(1, _h264.MAX_FRAME_RATE)
            c.gop_size = 1 << 30
            c.options = {"preset": "veryfast", "tune": "zerolatency", "level": "51",
                         "sc_threshold": "0"}
            c.profile = "Baseline"
        if rate != c.bit_rate:
            c.bit_rate = c.max_bit_rate = rate
            c.rc_buffer_size = rate // 10
        data = b"".join(bytes(p) for p in c.encode(frame))
        if data:
            yield from self._split_bitstream(data)


def _get_encoder(codec, _original=_rtcrtpsender.get_encoder):
    if codec.mimeType.lower() == "video/h264":
        return ScreenH264Encoder()
    return _original(codec)


_rtcrtpsender.get_encoder = _get_encoder


class ScreenTrack(VideoStreamTrack):
    def __init__(self, source, fps):
        super().__init__()
        self.source, self.period = source, 1.0 / fps
        self._t0, self._n = None, 0

    async def recv(self):
        if self._t0 is None:
            self._t0 = time.monotonic()
        else:
            self._n += 1
            wait = self._t0 + self._n * self.period - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            else:  # capture plus lente que la cadence : on ne rattrape pas
                self._t0, self._n = time.monotonic(), 0
        frame = await self.source.frame()
        frame.pts = int(time.monotonic() * 90000)
        frame.time_base = fractions.Fraction(1, 90000)
        return frame

# ---------------------------------------------------------------- serveur


def _scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def load_password():
    """(sel, empreinte) du mot de passe, ou None s'il n'y en a pas."""
    try:
        d = json.loads(PASSWORD_FILE.read_text())
        return bytes.fromhex(d["salt"]), bytes.fromhex(d["hash"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_password(password):
    """Enregistre l'empreinte scrypt du mot de passe (jamais le mot de passe lui-même)."""
    salt = secrets.token_bytes(16)
    rec = (salt, _scrypt(password, salt))
    _write_secret(PASSWORD_FILE, json.dumps({"salt": salt.hex(), "hash": rec[1].hex()}))
    return rec


def _write_secret(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    path.chmod(0o600)


def load_totp():
    """Clé (octets) du code à usage unique, ou None."""
    try:
        key = base64.b32decode(TOTP_FILE.read_text().strip())
        return key if len(key) >= 10 else None
    except (OSError, ValueError):
        return None


def totp_code(key, counter):
    """Code à 6 chiffres de la RFC 6238 (celui de Google Authenticator) pour ce pas de 30 s."""
    mac = hmac.new(key, struct.pack(">Q", counter), "sha1").digest()
    off = mac[-1] & 15
    return "%06d" % ((struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000)


def totp_match(key, code, after=-1):
    """Pas de temps du code s'il est bon (à 30 s près) et pas déjà utilisé, sinon None."""
    code = "".join(c for c in code if c.isdigit())
    now = int(time.time()) // 30
    for counter in (now, now - 1, now + 1):
        if counter > after and hmac.compare_digest(code.encode(), totp_code(key, counter).encode()):
            return counter
    return None


def protected(app):
    """Vrai si une connexion (mot de passe et/ou code) remplace le lien à jeton."""
    return bool(app["password"] or app["totp"])


def _session_sig(app, exp):
    # Changer de mot de passe, de clé de code ou de jeton invalide les sessions ouvertes.
    key = hashlib.sha256(app["token"].encode() + (app["password"] or (b"", b""))[1]
                         + (app["totp"] or b"")).digest()
    return hmac.new(key, str(exp).encode(), "sha256").hexdigest()


def new_session(app):
    exp = int(time.time()) + SESSION_DAYS * 86400
    return f"{exp}.{_session_sig(app, exp)}"


def valid_session(app, value):
    exp, _, sig = value.partition(".")
    if not exp.isdigit() or int(exp) < time.time():
        return False
    return hmac.compare_digest(sig.encode(), _session_sig(app, int(exp)).encode())


def authorized(request):
    """Avec un mot de passe ou un code : session ouverte par la page de connexion.
    Sinon : jeton dans l'adresse."""
    app = request.app
    if protected(app):
        return valid_session(app, request.cookies.get(SESSION_COOKIE, ""))
    return hmac.compare_digest(request.query.get("t", "").encode(), app["token"].encode())


def same_origin(request):
    """Refuse les requêtes lancées par une autre page web (le navigateur envoie Origin)."""
    origin = request.headers.get("Origin")
    if not origin:
        return True
    return urlsplit(origin).netloc in (request.host, request.headers.get("X-Forwarded-Host"))


class LoginGuard:
    """Freine les essais de mot de passe : 5 erreurs, puis blocage de 30 s qui double."""

    def __init__(self):
        self.fails = {}  # adresse -> (erreurs, bloqué jusqu'à)

    def locked(self, ip):
        return max(0, self.fails.get(ip, (0, 0))[1] - time.monotonic())

    def fail(self, ip):
        n = self.fails.get(ip, (0, 0))[0] + 1
        lock = min(30 * 2 ** (n - 5), 3600) if n >= 5 else 0
        self.fails[ip] = (n, time.monotonic() + lock)

    def ok(self, ip):
        self.fails.pop(ip, None)


def _form_page(status=200, error="", **parts):
    page = (STATIC / "login.html").read_text(encoding="utf-8")
    for key, value in parts.items():  # fragments écrits ici, jamais saisis par l'utilisateur
        page = page.replace("{{%s}}" % key, value)
    page = page.replace("{{error}}", html.escape(error))
    return web.Response(status=status, text=page, content_type="text/html",
                        headers={"Cache-Control": "no-store"})


PASSWORD_FIELD = ('<input type="password" name="password" placeholder="Mot de passe" '
                  'autocomplete="current-password" required autofocus>')
CODE_FIELD = ('<input type="text" name="code" placeholder="Code à 6 chiffres" inputmode="numeric" '
              'pattern="[0-9 ]*" maxlength="7" autocomplete="one-time-code" required%s>')


def login_page(app, status=200, error=""):
    fields = PASSWORD_FIELD if app["password"] else ""
    if app["totp"]:
        fields += CODE_FIELD % ("" if app["password"] else " autofocus")
    hint = ("Mot de passe et code Google Authenticator." if app["password"] and app["totp"]
            else "Code de Google Authenticator." if app["totp"] else "Mot de passe.")
    return _form_page(status, error, title="Mac", hint=hint + " Pour piloter ce Mac.",
                      fields=fields, button="Se connecter", footer="")


def _back(request):
    return html.escape("/" + (f"?{request.query_string}" if request.query_string else ""))


def _query(request):
    return html.escape(f"?{request.query_string}" if request.query_string else "")


def password_page(request, status=200, error=""):
    also = " Il s'ajoute au code Google Authenticator." if request.app["totp"] else ""
    return _form_page(
        status, error, title="Mot de passe",
        hint=f"Au moins {MIN_PASSWORD} caractères. Il remplace le lien à jeton et "
             f"déconnecte les autres appareils.{also}",
        fields='<input type="password" name="password" placeholder="Nouveau mot de passe" '
               f'autocomplete="new-password" minlength="{MIN_PASSWORD}" required autofocus>'
               '<input type="password" name="confirm" placeholder="Encore une fois" '
               f'autocomplete="new-password" minlength="{MIN_PASSWORD}" required>',
        button="Enregistrer",
        footer=f'<a href="/totp{_query(request)}">Utiliser Google Authenticator</a>'
               f'<a href="{_back(request)}">Annuler</a>')


def totp_page(request, key, status=200, error=""):
    secret = base64.b32encode(key).decode().rstrip("=")
    name = (local_name() or "Mac").removesuffix(".local")
    uri = (f"otpauth://totp/{quote('Mac Remote')}:{quote(name)}?secret={secret}"
           f"&issuer={quote('Mac Remote')}&digits=6&period=30")
    spaced = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))
    return _form_page(
        status, error, title="Google Authenticator",
        hint="1. Ajoute ce Mac à l'application. 2. Saisis le code à 6 chiffres qu'elle affiche. "
             "Il remplace le lien à jeton et déconnecte les autres appareils.",
        fields=f'<a class="btn" href="{html.escape(uri)}">Ajouter à l’application</a>'
               f'<p>ou saisis cette clé à la main :</p><code>{spaced}</code>'
               + CODE_FIELD % " autofocus",
        button="Activer",
        footer=f'<a href="/password{_query(request)}">Utiliser un mot de passe</a>'
               f'<a href="{_back(request)}">Annuler</a>')


def _open_session(request):
    """Redirige vers la télécommande avec le cookie de session."""
    resp = web.Response(status=303, headers={"Location": "/"})
    https = request.secure or request.headers.get("X-Forwarded-Proto") == "https"
    resp.set_cookie(SESSION_COOKIE, new_session(request.app), max_age=SESSION_DAYS * 86400,
                    httponly=True, samesite="Strict", secure=https, path="/")
    return resp


async def index(request):
    if authorized(request):
        return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
    if protected(request.app):
        return login_page(request.app, 401)  # 401 : la télécommande voit sa session expirée
    return web.Response(status=403, text="Jeton manquant ou invalide.")


async def login(request):
    app = request.app
    if not protected(app):
        return web.Response(status=303, headers={"Location": "/"})
    if not same_origin(request):
        return web.Response(status=403)
    ip, guard = request.remote, app["guard"]
    wait = guard.locked(ip)
    if wait:
        return login_page(app, 429, f"Trop d'essais. Réessaie dans {int(wait) + 1} s.")
    data = await request.post()
    good, step = True, None
    if app["password"]:
        salt, digest = app["password"]
        password = str(data.get("password", ""))[:256]
        good = hmac.compare_digest(await asyncio.to_thread(_scrypt, password, salt), digest)
    if app["totp"]:  # un code ne sert qu'une fois
        step = totp_match(app["totp"], str(data.get("code", ""))[:16], app["state"].get("step", -1))
        good = good and step is not None
    if not good:
        guard.fail(ip)
        log.warning("connexion refusée depuis %s", ip)
        await asyncio.sleep(1)
        what = ("Mot de passe ou code incorrect." if app["password"] and app["totp"]
                else "Code incorrect." if app["totp"] else "Mot de passe incorrect.")
        return login_page(app, 401, what)
    if step is not None:
        app["state"]["step"] = step
    guard.ok(ip)
    log.info("connexion acceptée depuis %s", ip)
    return _open_session(request)


async def set_totp(request):
    """Associer Google Authenticator (ou une autre application de codes), depuis un appareil
    déjà autorisé. La clé n'est enregistrée qu'une fois un premier code vérifié."""
    app = request.app
    if not authorized(request):
        return web.Response(status=303, headers={"Location": "/"})
    pending = app["state"].get("totp_pending")
    if not pending or pending[1] < time.monotonic():
        pending = app["state"]["totp_pending"] = (secrets.token_bytes(20), time.monotonic() + 900)
    key = pending[0]
    if request.method != "POST":
        return totp_page(request, key)
    if not same_origin(request):
        return web.Response(status=403)
    step = totp_match(key, str((await request.post()).get("code", ""))[:16])
    if step is None:
        return totp_page(request, key, 400, "Code incorrect : vérifie l'heure du téléphone "
                                            "et réessaie avec le code affiché.")
    _write_secret(TOTP_FILE, base64.b32encode(key).decode())
    app["totp"] = key
    app["state"]["step"] = step
    del app["state"]["totp_pending"]
    log.info("code Google Authenticator activé depuis %s : le lien à jeton ne marche plus",
             request.remote)
    return _open_session(request)


async def set_password(request):
    """Choisir ou changer le mot de passe, depuis un appareil déjà autorisé."""
    if not authorized(request):
        return web.Response(status=303, headers={"Location": "/"})
    if request.method != "POST":
        return password_page(request)
    if not same_origin(request):
        return web.Response(status=403)
    data = await request.post()
    password = str(data.get("password", ""))
    if len(password) < MIN_PASSWORD or len(password) > 256:
        return password_page(request, 400, f"Il faut au moins {MIN_PASSWORD} caractères.")
    if password != str(data.get("confirm", "")):
        return password_page(request, 400, "Les deux saisies ne sont pas identiques.")
    request.app["password"] = await asyncio.to_thread(save_password, password)
    log.info("mot de passe enregistré depuis %s : le lien à jeton ne marche plus", request.remote)
    return _open_session(request)


async def offer(request):
    if not authorized(request) or not same_origin(request):
        return web.Response(status=403)
    app = request.app
    params = await request.json()
    state = app["state"]
    old = state.get("pc")
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    state["pc"] = pc  # avant de fermer l'ancienne : elle n'arrête pas la capture
    if old:
        await old.close()
    if hasattr(app["source"], "resume"):
        app["source"].resume()
    sender = pc.addTrack(ScreenTrack(app["source"], app["fps"]))
    caps = RTCRtpSender.getCapabilities("video").codecs
    h264 = [c for c in caps if c.mimeType == "video/H264"]
    rest = [c for c in caps if c.mimeType != "video/H264"]
    next(t for t in pc.getTransceivers() if t.sender is sender) \
        .setCodecPreferences(h264 + rest)

    @pc.on("connectionstatechange")
    async def _state():
        log.info("WebRTC : %s", pc.connectionState)
        if pc.connectionState in ("failed", "closed"):
            await pc.close()
            idle = getattr(app["source"], "idle", None)
            if state.get("pc") is pc and idle:  # dernière connexion : plus de capture
                state.pop("pc", None)
                await idle()

    await pc.setRemoteDescription(RTCSessionDescription(params["sdp"], params["type"]))
    await pc.setLocalDescription(await pc.createAnswer())
    return web.json_response(
        {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type})


async def ws_handler(request):
    if not authorized(request) or not same_origin(request):
        return web.Response(status=403)
    ws = web.WebSocketResponse(heartbeat=15)
    await ws.prepare(request)
    inp = request.app["input"]
    # Entrées acceptées : toujours devant l'écran ; sinon seulement vers la session à part.
    can_input = getattr(inp, "ready", None) or (lambda: console_state()[0])
    sockets = request.app["state"].setdefault("sockets", set())
    sockets.add(ws)
    log.info("télécommande connectée depuis %s", request.remote)

    async def push_cursor():
        last, console = None, (True, "", None)
        while not ws.closed:
            state = (*console_state(), getattr(request.app["source"], "remote", None))
            if state != console:  # quelqu'un d'autre devant l'écran : la page le dit
                console = state
                await ws.send_json({"t": "console", "on": state[0], "user": state[1],
                                    "remote": state[2]})
            try:
                pos = inp.cursor()
            except Exception:  # noqa: BLE001
                pos = None
            if pos and pos != last:
                last = pos
                await ws.send_json({"t": "cursor", "x": round(pos[0], 4), "y": round(pos[1], 4),
                                    "d": pos[2], "n": pos[3]})
            await asyncio.sleep(1 / 60)

    task = asyncio.create_task(push_cursor())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
                if data.get("t") == "screen":  # taille voulue pour l'écran du Mac
                    keeper = request.app["keeper"]
                    if not console_state()[0]:
                        pass  # l'écran du Mac est à quelqu'un d'autre : on n'y touche pas
                    elif keeper:
                        await asyncio.to_thread(keeper.fit, data.get("w"), data.get("h"))
                        if hasattr(inp, "displays_changed"):
                            inp.displays_changed()
                    elif data.get("w"):
                        log.info("écran demandé : %sx%s points", data.get("w"), data.get("h"))
                    else:
                        log.info("écran demandé : taille par défaut")
                elif can_input():  # sinon ces entrées iraient à la personne devant l'écran
                    handle_input(inp, data)
            except Exception as e:  # noqa: BLE001
                log.warning("message ignoré (%s) : %.80s", e, msg.data)
    finally:
        sockets.discard(ws)
        task.cancel()
        if not can_input():
            getattr(inp, "down", set()).clear()
        for b in MOUSE_BUTTONS:  # ne jamais laisser un bouton enfoncé
            if b in getattr(inp, "down", ()):
                inp.button(b, False)
        log.info("télécommande déconnectée")
    return ws


async def on_shutdown(app):
    # Sans cela, l'arrêt (Ctrl-C) attend jusqu'à 60 s qu'un téléphone connecté se déconnecte.
    for ws in list(app["state"].get("sockets", ())):
        await ws.close(code=1001, message=b"arret du serveur")
    if app["state"].get("pc"):
        await app["state"]["pc"].close()
    close = getattr(app["source"], "close", None)
    if close:
        close()
    if app["keeper"]:
        app["keeper"].stop()


def load_token(renew):
    if TOKEN_FILE.exists() and not renew:
        tok = TOKEN_FILE.read_text().strip()
        if len(tok) >= 16:
            return tok
    tok = secrets.token_urlsafe(18)
    TOKEN_FILE.write_text(tok)
    TOKEN_FILE.chmod(0o600)
    return tok


def local_addresses():
    addrs = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addrs.add(info[4][0])
    except OSError:
        pass
    for target in ("192.168.0.1", "100.100.100.100"):  # LAN, Tailscale
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 9))
            addrs.add(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    return sorted(a for a in addrs if not a.startswith("127."))


def local_name():
    """Nom Bonjour du Mac (« MacBook-de-X.local ») : il ne change pas avec le réseau."""
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True,
                              text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return f"{name}.local" if name else None


def ask_password():
    first = getpass.getpass(f"Nouveau mot de passe ({MIN_PASSWORD} caractères au moins) : ")
    if len(first) < MIN_PASSWORD:
        sys.exit("Trop court : rien n'a été changé.")
    if getpass.getpass("Encore une fois : ") != first:
        sys.exit("Les deux saisies diffèrent : rien n'a été changé.")
    save_password(first)
    print("Mot de passe enregistré. Relance le serveur s'il tourne déjà.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--max-width", type=int, default=3840,
                    help="largeur maximale de l'image envoyée, en pixels (défaut 3840)")
    ap.add_argument("--bitrate", type=float, default=25.0,
                    help="débit vidéo max en Mbit/s (défaut 25)")
    ap.add_argument("--new-token", action="store_true", help="génère un nouveau jeton")
    ap.add_argument("--set-password", action="store_true",
                    help="choisit le mot de passe de la page de connexion, puis quitte")
    ap.add_argument("--clear-password", action="store_true",
                    help="supprime le mot de passe (retour au lien à jeton), puis quitte")
    ap.add_argument("--clear-totp", action="store_true",
                    help="supprime le code Google Authenticator, puis quitte")
    ap.add_argument("--virtual-display", choices=("auto", "always", "off"), default="auto",
                    help="écran virtuel : auto (si aucun écran n'est branché, défaut), "
                         "always (toujours, en plus des autres) ou off")
    ap.add_argument("--virtual-size", default="1746x806", metavar="LxH",
                    help="taille de l'écran virtuel en points, rendu Retina, avant qu'un "
                         "appareil se connecte (la page la règle ensuite à la forme de son "
                         "écran) ; défaut 1746x806, la taille qu'un iPhone à l'horizontale "
                         "demande par défaut")
    ap.add_argument("--source", choices=("auto", "local", "session"), default="auto",
                    help="image envoyée : auto (l'écran du Mac ; si quelqu'un d'autre est devant "
                         "l'écran, la session de ce compte à part, par le Partage d'écran ; "
                         "défaut), local (toujours l'écran du Mac) ou session (toujours par le "
                         "Partage d'écran)")
    ap.add_argument("--dry-run", action="store_true",
                    help="mire + entrées journalisées (test sans Mac)")
    args = ap.parse_args()
    try:
        vsize = tuple(int(v) for v in args.virtual_size.lower().split("x"))
        if len(vsize) != 2 or not all(200 <= v <= 4096 for v in vsize):
            raise ValueError
    except ValueError:
        ap.error("--virtual-size attend une taille comme 1746x806 (200 à 4096 points)")
    if args.clear_totp:
        TOTP_FILE.unlink(missing_ok=True)
        return print("Code Google Authenticator supprimé. Relance le serveur s'il tourne déjà.")
    if args.set_password:
        return ask_password()
    if args.clear_password:
        PASSWORD_FILE.unlink(missing_ok=True)
        return print("Mot de passe supprimé. Relance le serveur s'il tourne déjà.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("aioice").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    # aiortc plafonne le débit trop bas pour du texte lisible : on relève les bornes.
    bps = int(args.bitrate * 1_000_000)
    for mod in (_h264, _vpx):
        mod.MAX_BITRATE = bps
        mod.DEFAULT_BITRATE = max(mod.MIN_BITRATE, bps // 2)

    keeper = None
    if args.dry_run:
        inp = DummyInput()
        source = TestSource(inp)
    elif sys.platform != "darwin":
        sys.exit("Ce serveur pilote un Mac. Hors macOS, utilisez --dry-run.")
    else:
        check_permissions()
        if args.virtual_display != "off":
            keeper = VirtualDisplayKeeper(args.virtual_display, vsize)
            keeper.check()  # avant QuartzInput : il lui faut au moins un écran
            keeper.start()
        inp = QuartzInput()
        source = ScreenSource(args.max_width, args.fps, inp)
        if args.source == "auto":
            session = SessionSource(args.max_width)
            source = AutoSource(source, session)
            inp = AutoInput(inp, SessionInput(session, inp.keycodes))
        elif args.source == "session":
            source = SessionSource(args.max_width)

    app = web.Application()
    app.update(token=load_token(args.new_token), password=load_password(), totp=load_totp(),
               guard=LoginGuard(), keeper=keeper,
               input=inp, source=source, fps=args.fps, state={})
    app.router.add_get("/", index)
    app.router.add_post("/", login)
    app.router.add_route("*", "/password", set_password)
    app.router.add_route("*", "/totp", set_totp)
    app.router.add_post("/offer", offer)
    app.router.add_get("/ws", ws_handler)
    app.on_shutdown.append(on_shutdown)

    hosts = [h for h in [local_name(), *local_addresses()] if h] or ["<adresse-du-mac>"]
    print("\nOuvre l'une de ces adresses dans Safari sur l'iPhone :")
    if protected(app):
        for h in hosts:
            print(f"  http://{h}:{args.port}/")
        print("La page demande %s. La première adresse ne change jamais.\n" % " et ".join(
            w for w, on in (("le mot de passe", app["password"]),
                            ("le code Google Authenticator", app["totp"])) if on), flush=True)
    else:
        for h in hosts:
            print(f"  http://{h}:{args.port}/?t={app['token']}")
        print("Ce lien donne le contrôle total du Mac : ne le partage pas.\n"
              "Pour une adresse sans jeton : bouton « Sécurité » de la page (mot de passe ou "
              "Google Authenticator).\n", flush=True)
    web.run_app(app, host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
