"""Client RFB minimal pour le Partage d'écran de macOS (dialecte d'Apple, RFB 003.889).

Sert à mac-remote quand sa session n'est plus devant l'écran (changement rapide
d'utilisateur) : il se connecte au Partage d'écran du Mac lui-même avec le compte de
l'utilisateur et demande sa session « à part ». Le Mac lui donne alors un écran virtuel
et en envoie l'image, sans toucher à l'écran de la personne assise devant.

Rien d'officiel chez Apple : le protocole vient de la rétro-ingénierie d'autres projets
(si-mods/MyVNC, andrewtheguy/remotex, noVNC) et de l'essai `rfb_probe.py`.

Le mot de passe du compte vient du Trousseau (service « mac-remote-rfb »). Il n'est jamais
journalisé ni gardé après la connexion.
"""
import hashlib
import logging
import os
import socket
import struct
import subprocess
import threading
import time
import zlib

import numpy as np
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

log = logging.getLogger("mac-remote")
KEYCHAIN_SERVICE = "mac-remote-rfb"
ENC_RAW, ENC_ZLIB, ENC_DESKTOP_SIZE = 0, 6, -223


class RFBError(Exception):
    """Refus ou réponse inattendue du Partage d'écran ; le texte peut être montré sur la page."""


def keychain_password(user):
    """Mot de passe du compte, rangé par l'utilisateur dans son Trousseau ; None s'il manque."""
    try:
        r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
                            "-a", user, "-w"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.rstrip("\n") or None if r.returncode == 0 else None


def _aes_ecb(key, data):
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(bytes(data)) + enc.finalize()


class RFBClient:
    """Une connexion au Partage d'écran ; garde la dernière image en BGRA dans `fb`.

    `mode` après connect() : « own » (session à part), « share » (écran de la personne
    devant le Mac) ou « console » (le compte est déjà celui de l'écran, pas de choix)."""

    def __init__(self, host="127.0.0.1", port=5900, name="mac-remote", timeout=15):
        self.host, self.port, self.name, self.timeout = host, port, name, timeout
        self.sock = None
        self.lock = threading.Lock()  # protège fb pendant qu'une image est copiée
        self._send_lock = threading.Lock()  # entrées et demandes d'image partent de deux fils
        self._key = None  # clé de session de l'authentification : chiffre les entrées
        self.can_control = False
        self.fb = None
        self.width = self.height = 0
        self.serial = 0  # augmente à chaque mise à jour reçue
        self.closed, self.error = False, None
        self.mode, self.console_user = "console", ""
        self.encodings = (ENC_ZLIB, ENC_RAW, ENC_DESKTOP_SIZE)
        # push : le Mac envoie l'image dès qu'elle change (message 0x09 d'Apple). Sans lui, sur
        # un écran calme, une touche ou un mouvement n'apparaît qu'au bout d'une à deux secondes.
        # poll : redemander quand même une mise à jour après chacune.
        self.push, self.poll = True, False
        self._asked = time.monotonic()  # dernière demande d'image, ou dernière image reçue

    # ------------------------------------------------------------ connexion

    def _recv(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(min(n - len(buf), 1 << 20))
            if not chunk:
                raise RFBError("le Mac a fermé la connexion")
            buf += chunk
        return bytes(buf)

    def connect(self, user, password, choice="own", start=True):
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            self._handshake(user, password, choice)
        except Exception:
            self.close()
            raise
        if start:  # sinon l'appelant lit lui-même la suite (essais)
            self.sock.settimeout(None)
            threading.Thread(target=self._run, name="rfb", daemon=True).start()

    def _handshake(self, user, password, choice):
        send, recv = self._send, self._recv
        version = recv(12)
        if not version.startswith(b"RFB 003.889"):
            raise RFBError("ce n'est pas le Partage d'écran d'un Mac (%r)" % version[:11])
        send(version)
        n = recv(1)[0]
        if n == 0:
            raise RFBError("connexion refusée par le Mac")
        if 30 not in recv(n):
            raise RFBError("le Mac ne propose pas la connexion par nom et mot de passe")
        send(bytes([30]))

        # Diffie-Hellman d'Apple : identifiants chiffrés en AES-128-ECB, clé MD5(secret partagé)
        g, keylen = struct.unpack(">HH", recv(4))
        p = int.from_bytes(recv(keylen), "big")
        a_pub = int.from_bytes(recv(keylen), "big")
        b = int.from_bytes(os.urandom(keylen), "big") % (p - 2) + 1
        key = hashlib.md5(pow(a_pub, b, p).to_bytes(keylen, "big")).digest()
        u, pw = user.encode(), password.encode()
        if len(u) > 63 or len(pw) > 63:
            raise RFBError("nom ou mot de passe trop long pour le Partage d'écran")
        self._key = key
        cred = bytearray(os.urandom(128))
        cred[0:len(u) + 1], cred[64:64 + len(pw) + 1] = u + b"\0", pw + b"\0"
        send(_aes_ecb(key, cred) + pow(g, b, p).to_bytes(keylen, "big"))
        if struct.unpack(">I", recv(4))[0] != 0:
            raise RFBError("le Mac a refusé le mot de passe (ou ce compte n'a pas accès au "
                           "Partage d'écran)")

        # ClientInit : 0x01 partagé, 0x80 ServerInit étendu, 0x40 choix de la session
        send(bytes([0xC1]))
        self.width, self.height = struct.unpack(">HH", recv(4))
        recv(16)
        name = recv(struct.unpack(">I", recv(4))[0])
        flags = 0
        if len(name) >= 22 and name[:2] == b"\0\0":
            flags = struct.unpack(">I", name[2:6])[0]
        if flags & 0x08:
            raise RFBError("le Mac interdit la capture de cet écran")
        self.can_control = bool(flags & 0x02) and not flags & 0x01

        if flags & 0x04:  # quelqu'un d'autre est devant l'écran : le Mac demande quelle session
            payload = recv(struct.unpack(">H", recv(2))[0])
            sflags = struct.unpack(">I", payload[2:6])[0] if len(payload) >= 6 else 0
            self.console_user = payload[10:].split(b"\0")[0].decode("utf-8", "replace")
            if choice == "own" and sflags & 0xC != 4:
                raise RFBError("le Mac ne propose pas d'ouvrir la session à part")
            if choice == "share" and not sflags & 3:
                raise RFBError("le Mac ne propose pas de partager l'écran")
            body = bytearray(200 if choice == "own" else 72)
            struct.pack_into(">H", body, 0, 2 if choice == "own" else 1)
            body[6] = 2 if choice == "own" else (1 if sflags & 2 else 0)
            cname = self.name.encode()[:63]
            body[8:8 + len(cname)] = cname
            if choice == "own":
                block = bytearray(128)
                block[0:len(u)], block[64:64 + len(pw)] = u, pw
                body[72:200] = _aes_ecb(key, block)
            else:  # la personne devant l'écran doit accepter : on lui laisse le temps
                self.sock.settimeout(90)
            send(struct.pack(">H", len(body)) + bytes(body))
            res = recv(struct.unpack(">H", recv(2))[0])
            self.sock.settimeout(self.timeout)
            if len(res) < 3 or res[2] != 0:
                raise RFBError("le Mac a refusé d'ouvrir la session (statut %s)"
                               % (res[2] if len(res) >= 3 else "?"))
            self.mode = choice

        # Annonce d'Apple (comme son propre client), mode contrôle, écran principal
        info = bytearray(66)
        info[0] = 0x21
        struct.pack_into(">HH7I", info, 2, 62, 1, 2, 6, 1, 0, 15, 0, 0)
        for i, v in {0: 0xB0, 2: 0x0C, 3: 0x03, 4: 0x90, 10: 0x40}.items():
            info[34 + i] = v
        send(bytes(info) + bytes([0x0A, 0, 0, 1]) + bytes([0x0D, 1, 0, 0, 0, 0, 0, 0]))
        # Pixels sur 4 octets B, G, R, X : le « bgra » de la vidéo
        send(struct.pack(">B3xBBBBHHHBBB3x", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        encs = self.encodings
        send(struct.pack(">BxH", 2, len(encs)) + b"".join(struct.pack(">i", e) for e in encs))
        self.fb = np.zeros((self.height, self.width, 4), np.uint8)
        self._request(False)
        self._auto_update()

    def _send(self, data):
        with self._send_lock:
            sock = self.sock
            if sock is None:
                raise RFBError("connexion fermée")
            sock.sendall(data)

    def _request(self, incremental):
        self._asked = time.monotonic()
        self._send(struct.pack(">BBHHHH", 3, incremental, 0, 0, self.width, self.height))

    def nudge(self, after=1.0):
        """Filet de sécurité de l'envoi automatique : sans image depuis `after` secondes,
        redemander ce qui a changé (sans effet si l'écran est simplement immobile)."""
        if not self.closed and time.monotonic() - self._asked > after:
            try:
                self._request(True)
            except (OSError, RFBError):
                pass

    def _auto_update(self):
        """AutoFrameBufferUpdate d'Apple : pousser l'image de toute la surface, sans délai."""
        if self.push:
            self._send(struct.pack(">BxHI4xHH", 0x09, 1, 0, self.width, self.height))

    # -------------------------------------------------------------- entrées
    # Après l'authentification d'Apple, le Mac ignore les événements RFB ordinaires (types 4
    # et 5) : il attend le message 0x10, un bloc AES de 16 octets chiffré avec la clé de session.

    def _event(self, head, block):
        struct.pack_into(">I", block, 6, int(time.monotonic() * 1e6) & 0xFFFFFFFF | 1)
        self._send(bytes([0x10, head]) + _aes_ecb(self._key, block))

    def key_event(self, keysym, down):
        block = bytearray(16)
        block[0], block[1] = 0xFF, bool(down)
        struct.pack_into(">I", block, 2, keysym)
        self._event(0x00, block)

    def pointer_event(self, x, y, mask, clicks=1):
        """`mask` : bit 0 gauche, bit 1 droit, bit 2 milieu (numéros de boutons de macOS),
        8 et 16 pour un cran de molette vers le haut ou le bas."""
        block = bytearray(16)
        block[10], block[11] = 0xFF, mask
        struct.pack_into(">HH", block, 12, min(max(int(x), 0), self.width - 1),
                         min(max(int(y), 0), self.height - 1))
        self._event(0x01 | min(max(clicks, 1), 7) << 1, block)

    def scroll_event(self, dx, dy, x, y):
        """Défilement au point près (message 0x17 d'Apple, molette « continue », en clair).
        Positif : vers le haut ou vers la gauche, comme un événement de défilement de macOS."""
        m = bytearray(58)
        struct.pack_into(">BxHHH", m, 0, 0x17, 54, 1, 11)
        struct.pack_into(">hhh", m, 8, round(dx / 10), round(dy / 10), 0)  # en lignes
        struct.pack_into(">iii", m, 0x0E, int(dx / 10 * 65536), int(dy / 10 * 65536), 0)
        struct.pack_into(">iii", m, 0x1A, int(dx), int(dy), 0)  # en points
        struct.pack_into(">IIII", m, 0x26, 0, 0, 0, 2)  # sans phase, 2 = continu
        struct.pack_into(">HH", m, 0x36, min(max(int(x), 0), self.width - 1),
                         min(max(int(y), 0), self.height - 1))
        self._send(bytes(m))

    # -------------------------------------------------------------- lecture

    def _run(self):
        try:
            self._read_loop()
        except Exception as e:  # noqa: BLE001
            if not self.closed:
                self.error = str(e) or type(e).__name__
                log.warning("Partage d'écran : connexion perdue (%s)", self.error)
        finally:
            self.close()

    def _read_loop(self):
        recv, z = self._recv, zlib.decompressobj()
        while not self.closed:
            kind = recv(1)[0]
            if kind == 0:  # FramebufferUpdate
                full = False
                for _ in range(struct.unpack(">xH", recv(3))[0]):
                    x, y, w, h, enc = struct.unpack(">HHHHi", recv(12))
                    if enc == ENC_DESKTOP_SIZE:
                        with self.lock:
                            self.width, self.height = w, h
                            self.fb = np.zeros((h, w, 4), np.uint8)
                        full = True
                        continue
                    if enc == ENC_RAW:
                        pix = recv(w * h * 4)
                    elif enc == ENC_ZLIB:
                        pix = z.decompress(recv(struct.unpack(">I", recv(4))[0]))
                    else:
                        raise RFBError("encodage d'image inconnu (%d)" % enc)
                    if len(pix) != w * h * 4 or x + w > self.width or y + h > self.height:
                        raise RFBError("rectangle incohérent %dx%d en %d,%d" % (w, h, x, y))
                    with self.lock:
                        self.fb[y:y + h, x:x + w] = np.frombuffer(pix, np.uint8).reshape(h, w, 4)
                self.serial += 1
                self._asked = time.monotonic()
                if full:  # nouvelle taille : tout redemander, et réarmer l'envoi automatique
                    self._request(False)
                    self._auto_update()
                elif self.poll or not self.push:
                    self._request(True)
            elif kind == 1:  # palette : jamais en 32 bits, on la saute
                recv(struct.unpack(">xHH", recv(5))[1] * 6)
            elif kind == 2:  # sonnerie
                pass
            elif kind == 3:  # presse-papiers du Mac : ignoré
                recv(struct.unpack(">3xI", recv(7))[0])
            else:  # messages d'Apple : type, bourrage, longueur sur 2 octets, corps
                recv(struct.unpack(">xH", recv(3))[0])

    def close(self):
        self.closed = True
        sock, self.sock = self.sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()
