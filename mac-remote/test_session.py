#!/usr/bin/env python3
"""Tests de la session « à part » (rfb.py, SessionSource, SessionInput, écran virtuel).

    .venv/bin/python test_session.py          sans réseau : fausses connexions, rien ne touche le Mac
    .venv/bin/python test_session.py --live   en plus, vraie connexion au Partage d'écran : coupure
                                              puis reconnexion. À lancer quand quelqu'un d'autre est
                                              devant l'écran et que la page mac-remote est fermée.
"""
import socket
import subprocess
import sys
import threading
import time

import numpy as np

import rfb
import server

ok = True


def check(label, cond):
    global ok
    ok &= bool(cond)
    print("OK   " if cond else "ÉCHEC", label)


def offline():
    console = [(False, "")]
    real = (server.console_state, rfb.RFBClient, rfb.keychain_password, server.VirtualDisplay)
    server.console_state = lambda: console[0]
    made, modes = [], ["console", "own", "console"]

    class Fake:
        def __init__(self):
            self.mode = modes.pop(0)
            self.width, self.height, self.closed, self.error = 64, 48, False, ""
            self.can_control, self.serial, self.lock = True, 1, threading.Lock()
            self.fb = np.zeros((48, 64, 4), np.uint8)
            made.append(self)

        def connect(self, user, password, choice):
            pass

        def close(self):
            self.closed = True

        def nudge(self, after=1.0):
            pass

    rfb.RFBClient = Fake
    rfb.keychain_password = lambda user: "x"
    try:
        # Fenêtre de connexion du Mac : la connexion « console » est acceptée.
        src = server.SessionSource(1280)
        inp = server.SessionInput.__new__(server.SessionInput)
        inp.source = src
        src._grab()
        check("fenêtre de connexion : état « login »", src.state == "login" and not made[0].closed)
        check("fenêtre de connexion : clavier autorisé", inp._client() is made[0])
        # Nicolas ouvre sa session : cette connexion suivrait son écran.
        console[0] = (False, "Nicolas")
        check("Nicolas arrive : clavier coupé tout de suite", inp._client() is None)
        src._grab()
        check("Nicolas arrive : ancienne connexion fermée", made[0].closed)
        check("Nicolas arrive : reconnexion à part",
              len(made) == 2 and made[1].mode == "own" and src.client is made[1])
        src._grab()
        check("à part : état « ok », clavier autorisé", src.state == "ok" and inp._client() is made[1])
        # Le Mac ne propose pas la session à part alors que Nicolas est devant : refus.
        src._idle()
        src._grab()
        check("console imposée avec Nicolas devant : refusée",
              made[2].closed and src.client is None and "à part" in (src.state or ""))
        check("... et aucun clavier", inp._client() is None)

        # Écran virtuel du serveur : jamais créé depuis une session en arrière-plan.
        created = []

        class FakeVD:
            def __init__(self, w, h):
                self.id, self.size = 99, (w, h)
                created.append(self)

            def close(self):
                pass

        server.VirtualDisplay = FakeVD
        k = server.VirtualDisplayKeeper("auto", (1280, 800))
        k._others, k._wait_active = (lambda: []), (lambda *a, **kw: None)
        k.check()
        check("écran virtuel : pas créé en arrière-plan", not created)
        console[0] = (True, "")
        k.check()
        check("écran virtuel : créé devant l'écran, sans écran branché", len(created) == 1)
        k._others = lambda: [2]
        console[0] = (False, "Nicolas")
        k.check()
        check("écran virtuel : retiré quand un écran revient", k.vd is None)
    finally:
        server.console_state, rfb.RFBClient, rfb.keychain_password, server.VirtualDisplay = real


def live():
    if server.console_state()[0]:
        return print("--live ignoré : la session du serveur est devant l'écran.")
    for pid in subprocess.run(["pgrep", "-f", "python -u server.py"],
                              capture_output=True, text=True).stdout.split():
        if subprocess.run(["lsof", "-nP", "-a", "-p", pid, "-iTCP:5900"],
                          capture_output=True, text=True).stdout.strip():
            return print("--live ignoré : mac-remote montre la session (ferme la page).")
    src = server.SessionSource(1280)

    def pump(seconds):
        states, end = [], time.time() + seconds
        while time.time() < end:
            src._grab()
            if not states or states[-1] != src.state:
                states.append(src.state)
            time.sleep(0.03)
        return states

    states = pump(4)
    first = src.client
    check("vraie connexion : %s, mode %s" % (states, first and first.mode),
          first is not None and states[-1] == "ok")
    if first is None:
        return
    first.sock.shutdown(socket.SHUT_RDWR)  # coupure franche
    states = pump(9)
    second = src.client
    check("reconnexion seule après coupure : %s" % states,
          second is not None and second is not first and not second.closed and states[-1] == "ok")
    src._idle()
    check("fermeture propre", src.client is None and src.state is None)


if __name__ == "__main__":
    offline()
    if "--live" in sys.argv:
        live()
    print("RÉSULTAT :", "tout passe" if ok else "ÉCHEC")
    sys.exit(0 if ok else 1)
