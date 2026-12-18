#!/usr/bin/env python3
"""Essai : le Partage d'écran de ce Mac ouvre-t-il une session séparée pour un client RFB tiers ?

Client RFB minimal pour le dialecte d'Apple (RFB 003.889) : poignée de main, authentification
type 30 (Diffie-Hellman d'Apple, identifiant + mot de passe macOS), sélection de session
(« se connecter en tant que soi-même »), puis récupération d'une image.

Le mot de passe est demandé au clavier (rien ne s'affiche) et n'est jamais écrit nulle part :
ni dans le journal, ni sur le disque. Le journal note tout ce que le Mac envoie après
l'authentification, et seulement la taille de ce que le script envoie de secret.

Sources (rétro-ingénierie, rien d'officiel chez Apple) : si-mods/MyVNC (rfb/client.go,
rfb/writer.go, rfb/ard/ard.go), andrewtheguy/remotex docs/apple-vnc-889.md, noVNC (type 30).

Exemples :
  python rfb_probe.py --dry          # s'arrête avant d'envoyer le mot de passe
  python rfb_probe.py                # essai tout de suite (Viktor à l'écran)
  python rfb_probe.py --then-wait    # essai tout de suite, puis attend qu'un autre compte
                                     # soit devant l'écran et refait l'essai
"""
import argparse
import datetime
import getpass
import hashlib
import os
import socket
import struct
import subprocess
import sys
import time
import zlib

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:  # pragma: no cover
    sys.exit("Il manque le module cryptography : lance ce script avec le Python de mac-remote/.venv.")

ENC_RAW, ENC_ZLIB, ENC_DESKTOP_SIZE = 0, 6, -223
CHOICES = {"own": 2, "share": 1}


def aes_ecb(key, data):
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(bytes(data)) + enc.finalize()


def hexdump(data, limit=256):
    data = bytes(data)
    out = data[:limit].hex(" ")
    return out + (f" … (+{len(data) - limit} o)" if len(data) > limit else "")


def console_user():
    try:
        return subprocess.run(["stat", "-f%Su", "/dev/console"], capture_output=True,
                              text=True, timeout=5).stdout.strip()
    except Exception:
        return "?"


class Log:
    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        self.f = open(os.path.join(folder, "probe.log"), "a", buffering=1)

    def __call__(self, msg):
        line = f"{datetime.datetime.now():%H:%M:%S.%f}"[:-3] + " " + msg
        print(line, flush=True)
        self.f.write(line + "\n")


class Conn:
    def __init__(self, sock, log):
        self.s, self.log = sock, log

    def recv(self, n, what):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise EOFError(f"le Mac a fermé la connexion pendant « {what} » "
                               f"({len(buf)}/{n} octets reçus : {hexdump(buf)})")
            buf += chunk
        return bytes(buf)

    def got(self, n, what, show=True):
        data = self.recv(n, what)
        if show:
            self.log(f"← {what} ({n} o) : {hexdump(data)}")
        return data

    def send(self, data, what, secret=False):
        self.s.sendall(data)
        self.log(f"→ {what} ({len(data)} o)" + ("" if secret else f" : {hexdump(data)}"))

    def drain(self, seconds=2.0):
        """Lit ce qui arrive encore pendant quelques secondes, pour le journal."""
        self.s.settimeout(seconds)
        try:
            data = self.s.recv(65536)
            self.log(f"← reste ({len(data)} o) : {hexdump(data, 1024)}" if data
                     else "← le Mac a fermé la connexion")
        except socket.timeout:
            self.log("← rien de plus")
        except OSError as e:
            self.log(f"← erreur en lisant la suite : {e}")


def save_png(path, fb, w, h):
    """Le tampon est en B,G,R,X (format demandé au Mac) ; écrit un PNG RVB sans dépendance."""
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = fb[2::4], fb[1::4], fb[0::4]
    stride = w * 3
    raw = b"".join(b"\0" + bytes(rgb[y * stride:(y + 1) * stride]) for y in range(h))

    def chunk(tag, body):
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    lit = sum(1 for i in range(0, len(fb), 4 * 97) if fb[i] | fb[i + 1] | fb[i + 2])
    return lit / max(1, len(range(0, len(fb), 4 * 97)))


def probe(args, user, password, log, tag):
    log(f"===== essai « {tag} » : {args.host}:{args.port}, compte {user}, "
        f"à l'écran : {console_user()}, choix {args.choice} =====")
    sock = socket.create_connection((args.host, args.port), timeout=args.timeout)
    sock.settimeout(args.timeout)
    c = Conn(sock, log)
    try:
        return _probe(c, args, user, password, log, tag)
    except (EOFError, socket.timeout, OSError) as e:
        log(f"ARRÊT : {e}")
        return False
    finally:
        sock.close()


def _probe(c, args, user, password, log, tag):
    # 1. Version
    version = c.got(12, "version")
    if not version.startswith(b"RFB 003.889"):
        log(f"Le Mac n'annonce pas 003.889 : {version!r}")
    c.send(version, "version")

    # 2. Types de sécurité
    n = c.got(1, "nombre de types")[0]
    if n == 0:
        ln = struct.unpack(">I", c.got(4, "longueur raison"))[0]
        log(f"Refus : {c.got(ln, 'raison')!r}")
        return False
    types = list(c.got(n, "types de sécurité"))
    log(f"Types proposés : {types}")
    if 30 not in types:
        log("Le type 30 n'est pas proposé.")
        return False
    c.send(bytes([30]), "choix du type 30")

    # 3. Diffie-Hellman d'Apple
    g, keylen = struct.unpack(">HH", c.got(4, "générateur, longueur de clé"))
    p = int.from_bytes(c.got(keylen, "module p", show=False), "big")
    a_pub = int.from_bytes(c.got(keylen, "clé publique du Mac", show=False), "big")
    log(f"DH : g={g}, clé de {keylen * 8} bits")
    if args.dry:
        log("--dry : arrêt avant d'envoyer les identifiants. La poignée de main est bonne.")
        return True
    b = int.from_bytes(os.urandom(keylen), "big") % (p - 2) + 1
    shared = pow(a_pub, b, p).to_bytes(keylen, "big")
    key = hashlib.md5(shared).digest()
    u, pw = user.encode() + b"\0", password.encode() + b"\0"
    if len(u) > 64 or len(pw) > 64:
        log("Identifiant ou mot de passe trop long (63 caractères au plus).")
        return False
    cred = bytearray(os.urandom(128))
    cred[0:len(u)], cred[64:64 + len(pw)] = u, pw
    c.send(aes_ecb(key, cred) + pow(g, b, p).to_bytes(keylen, "big"),
           "identifiants chiffrés + clé publique", secret=True)
    cred[:] = bytes(128)
    del pw

    # 4. Résultat
    result = struct.unpack(">I", c.got(4, "résultat de l'authentification"))[0]
    if result != 0:
        log(f"Authentification refusée (code {result}). Mot de passe faux, ou le compte "
            "n'a pas accès au Partage d'écran.")
        c.drain()
        return False
    log("Authentification acceptée.")

    # 5. ClientInit : 0x01 partagé, 0x80 ServerInit étendu, 0x40 sélection de session
    c.send(bytes([args.client_init]), "ClientInit")

    # 6. ServerInit
    w, h = struct.unpack(">HH", c.got(4, "taille de l'écran"))
    pf = c.got(16, "format de pixel")
    nlen = struct.unpack(">I", c.got(4, "longueur du nom"))[0]
    name = c.got(nlen, "nom (avec extension Apple)")
    flags = 0
    if len(name) >= 22 and name[0] == 0 and name[1] == 0:
        flags = struct.unpack(">I", name[2:6])[0]
        bitmap = name[6:22]
        cmds = [t for t in range(128) if bitmap[t // 8] & (0x80 >> (t % 8))]
        shown = name[22:].split(b"\0")[-1].decode("utf-8", "replace")
        log(f"ServerInit : {w}x{h}, nom « {shown} », drapeaux 0x{flags:08x}, "
            f"commandes {[hex(t) for t in cmds]}")
        for bit, label in [(0x01, "observation seule"), (0x02, "droit de contrôle"),
                           (0x04, "sélection de session à suivre"), (0x08, "capture interdite"),
                           (0x10, "ServerInit étendu")]:
            if flags & bit:
                log(f"   drapeau 0x{bit:02x} : {label}")
        log(f"   écrans virtuels max : {flags >> 5}")
    else:
        log(f"ServerInit classique : {w}x{h}, nom {name!r}")
    log(f"Format de pixel du Mac : {pf.hex(' ')}")

    # 7. Sélection de session
    if flags & 0x04:
        size = struct.unpack(">H", c.got(2, "taille du bloc de session"))[0]
        payload = c.got(size, "bloc de session")
        sflags = struct.unpack(">I", payload[2:6])[0] if size >= 6 else 0
        cuser = payload[10:].split(b"\0")[0].decode("utf-8", "replace") if size > 10 else ""
        can_share, can_own = bool(sflags & 3), (sflags & 0xC) == 4
        log(f"Sélection de session : drapeaux 0x{sflags:08x}, à l'écran « {cuser} », "
            f"partager l'écran : {'oui' if can_share else 'non'}"
            f"{' (sans demander)' if sflags & 2 else ' (avec accord)' if sflags & 1 else ''}, "
            f"session séparée : {'OUI' if can_own else 'non'}")
        choice = args.choice
        if choice == "own" and not can_own:
            log("La session séparée n'est pas proposée par le Mac.")
            if not args.fallback_share:
                c.drain()
                return False
            choice = "share"
        body = bytearray(200 if choice == "own" else 72)
        struct.pack_into(">H", body, 0, CHOICES[choice])
        body[6] = 2 if choice == "own" else (1 if sflags & 2 else 0)
        cname = args.client_name.encode()[:63]
        body[8:8 + len(cname)] = cname
        if choice == "own":
            block = bytearray(128)
            up = password.encode()
            block[0:len(u) - 1], block[64:64 + len(up)] = u[:-1], up
            body[72:200] = aes_ecb(key, block)
            block[:] = bytes(128)
            del up
        c.send(struct.pack(">H", len(body)) + bytes(body),
               f"choix de session « {choice} »", secret=(choice == "own"))
        if choice == "share" and not sflags & 2:
            log("En attente de l'accord de la personne devant l'écran…")
            c.s.settimeout(max(args.timeout, 60))
        rsize = struct.unpack(">H", c.got(2, "taille du résultat de session"))[0]
        res = c.got(rsize, "résultat de session")
        c.s.settimeout(args.timeout)
        status = res[2] if rsize >= 3 else -1
        if status != 0:
            log(f"Sélection de session REFUSÉE (statut {status}).")
            c.drain()
            return False
        log(f"Sélection de session acceptée (« {choice} »).")
    elif args.client_init & 0x40:
        log("Pas de sélection de session : le compte est déjà celui de l'écran, "
            "ou le Mac ne la propose pas.")

    # 8. Messages d'Apple après l'init (comme MyVNC), sans presse-papiers ni chiffrement
    if args.apple_init:
        vi = bytearray(66)
        vi[0], vi[1] = 0x21, 0
        struct.pack_into(">HH7I", vi, 2, 62, 1, 2, 6, 1, 0, 15, 0, 0)
        for i, v in {0: 0xB0, 2: 0x0C, 3: 0x03, 4: 0x90, 10: 0x40}.items():
            vi[34 + i] = v
        c.send(bytes(vi), "ViewerInfo")
        c.send(bytes([0x0A, 0, 0, 0 if args.observe else 1]), "SetMode")
        c.send(bytes([0x0D, 1, 0, 0, 0, 0, 0, 0]), "SetDisplay")

    # 9. Format, encodages, demande d'image
    c.send(struct.pack(">B3xBBBBHHHBBB3x", 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0),
           "SetPixelFormat")
    encs = [ENC_ZLIB, ENC_RAW, ENC_DESKTOP_SIZE]
    c.send(struct.pack(">BxH", 2, len(encs)) + b"".join(struct.pack(">i", e) for e in encs),
           "SetEncodings")
    c.send(struct.pack(">BBHHHH", 3, 0, 0, 0, w, h), "FramebufferUpdateRequest")

    return read_updates(c, args, log, tag, w, h)


def read_updates(c, args, log, tag, w, h):
    fb = bytearray(w * h * 4)
    z = zlib.decompressobj()
    updates, saved, end = 0, None, time.time() + args.seconds
    while time.time() < end:
        c.s.settimeout(max(0.2, end - time.time()))
        try:
            mtype = c.recv(1, "type de message")[0]
        except socket.timeout:
            break
        c.s.settimeout(args.timeout)
        if mtype == 0:
            _, nrects = struct.unpack(">BH", c.recv(3, "en-tête FramebufferUpdate"))
            for _ in range(nrects):
                x, y, rw, rh, enc = struct.unpack(">HHHHi", c.recv(12, "rectangle"))
                if enc in (ENC_RAW, ENC_ZLIB):
                    if enc == ENC_RAW:
                        pix = c.recv(rw * rh * 4, "pixels bruts")
                    else:
                        ln = struct.unpack(">I", c.recv(4, "longueur zlib"))[0]
                        pix = z.decompress(c.recv(ln, "pixels zlib"))
                    if len(pix) != rw * rh * 4:
                        log(f"Rectangle {rw}x{rh} : {len(pix)} o au lieu de {rw * rh * 4}")
                        return False
                    if x + rw <= w and y + rh <= h:
                        for row in range(rh):
                            o = ((y + row) * w + x) * 4
                            fb[o:o + rw * 4] = pix[row * rw * 4:(row + 1) * rw * 4]
                    if updates < 3:
                        log(f"← rectangle {x},{y} {rw}x{rh} encodage {enc}")
                elif enc == ENC_DESKTOP_SIZE:
                    log(f"← nouvelle taille d'écran {rw}x{rh}")
                    w, h, fb = rw, rh, bytearray(rw * rh * 4)
                else:
                    log(f"← rectangle {x},{y} {rw}x{rh} encodage inconnu {enc} : arrêt de la lecture")
                    c.drain()
                    return finish(args, log, tag, fb, w, h, updates)
            updates += 1
            if updates == 1:
                saved = os.path.join(args.out, f"{tag}-1.png")
                lit = save_png(saved, fb, w, h)
                log(f"PREMIÈRE IMAGE {w}x{h} enregistrée : {saved} (pixels non noirs : {lit:.0%})")
            c.send(struct.pack(">BBHHHH", 3, 1, 0, 0, w, h), "demande incrémentale") \
                if updates < 3 else c.s.sendall(struct.pack(">BBHHHH", 3, 1, 0, 0, w, h))
        elif mtype == 1:
            _, first, n = struct.unpack(">BHH", c.recv(5, "palette"))
            c.recv(n * 6, "palette")
            log("← palette (ignorée)")
        elif mtype == 2:
            log("← sonnerie")
        elif mtype == 3:
            ln = struct.unpack(">3xI", c.recv(7, "presse-papiers"))[0]
            c.recv(ln, "presse-papiers")
            log(f"← presse-papiers du Mac ({ln} o, contenu non journalisé)")
        else:
            # Messages d'Apple : type, bourrage, u16 longueur, corps (cadrage supposé)
            head = c.recv(3, f"message {mtype}")
            ln = struct.unpack(">H", head[1:3])[0]
            body = c.recv(ln, f"message {mtype}")
            log(f"← message Apple 0x{mtype:02x} (cadrage supposé) : "
                f"{hexdump(bytes([mtype]) + head + body)}")
    return finish(args, log, tag, fb, w, h, updates)


def finish(args, log, tag, fb, w, h, updates):
    if updates == 0:
        log("Aucune image reçue.")
        return False
    path = os.path.join(args.out, f"{tag}-fin.png")
    lit = save_png(path, fb, w, h)
    log(f"{updates} mises à jour reçues. Dernière image : {path} (pixels non noirs : {lit:.0%})")
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5900)
    ap.add_argument("--user", default=getpass.getuser(), help="compte macOS (nom court)")
    ap.add_argument("--choice", choices=["own", "share"], default="own",
                    help="own : session séparée à son nom ; share : l'écran de la personne devant")
    ap.add_argument("--fallback-share", action="store_true",
                    help="si la session séparée n'est pas proposée, partager l'écran à la place")
    ap.add_argument("--client-init", type=lambda s: int(s, 0), default=0xC1)
    ap.add_argument("--no-apple-init", dest="apple_init", action="store_false")
    ap.add_argument("--observe", action="store_true", help="mode observation (pas de contrôle)")
    ap.add_argument("--client-name", default="rfb-probe")
    ap.add_argument("--seconds", type=float, default=8, help="durée de lecture des images")
    ap.add_argument("--timeout", type=float, default=15)
    ap.add_argument("--dry", action="store_true", help="s'arrêter avant d'envoyer le mot de passe")
    ap.add_argument("--then-wait", action="store_true",
                    help="après le premier essai, attendre qu'un autre compte soit devant l'écran")
    ap.add_argument("--max-wait", type=float, default=1800, help="attente maximale (s)")
    ap.add_argument("--out", default=os.path.expanduser(
        f"~/Library/Logs/rfb-probe/{datetime.datetime.now():%Y%m%d-%H%M%S}"))
    args = ap.parse_args()

    log = Log(args.out)
    log(f"Journal et images : {args.out}")
    password = ""
    if not args.dry:
        password = getpass.getpass(f"Mot de passe macOS du compte « {args.user} » "
                                   "(rien ne s'affiche pendant la frappe, puis Entrée) : ")
        if not password:
            sys.exit("Pas de mot de passe : rien n'est tenté.")
    me = console_user()
    ok = probe(args, args.user, password, log, "maintenant")
    log(f"Résultat « maintenant » : {'RÉUSSI' if ok else 'ÉCHEC'}")
    if args.then_wait and not args.dry:
        log(f"J'attends qu'un autre compte que « {me} » soit devant l'écran "
            f"(au plus {args.max_wait / 60:.0f} min)…")
        deadline = time.time() + args.max_wait
        while time.time() < deadline and console_user() == me:
            time.sleep(2)
        if console_user() == me:
            log("Personne d'autre n'est passé devant l'écran : fin.")
        else:
            log(f"À l'écran maintenant : « {console_user()} ». Essai dans 15 s.")
            time.sleep(15)
            ok2 = probe(args, args.user, password, log, "autre-a-l-ecran")
            log(f"Résultat « autre à l'écran » : {'RÉUSSI' if ok2 else 'ÉCHEC'}")
    password = ""
    log("Fin de l'essai.")


if __name__ == "__main__":
    main()
