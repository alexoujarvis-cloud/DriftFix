#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DriftFix - detecte et corrige le stick drift d'une manette en temps reel.

Principe :
  1. On lit la manette physique avec l'API XInput de Windows.
  2. On mesure le drift au repos (calibration) : position moyenne du stick
     quand personne n'y touche, et bruit autour de cette position.
  3. On corrige en direct : recentrage + zone morte radiale + rescaling,
     pour que le stick reste precis sans perdre de course.
  4. Optionnel : on envoie la manette corrigee a Windows via un pad virtuel
     Xbox 360 (pilote ViGEmBus), pour que les jeux utilisent la version
     corrigee.

Usage :
  python driftfix.py                # interface graphique
  python driftfix.py --mesure       # mesure guidee du drift, puis profil
  python driftfix.py --cli          # valeurs en direct dans le terminal
  python driftfix.py --selftest     # test de l'algorithme (sans manette)
  python driftfix.py --seconds 10    # quitter automatiquement apres 10 s

Aucune dependance : uniquement la bibliotheque standard de Python.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import sys
import threading
import time
from ctypes import wintypes

PROFIL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "profil.json")
RATE_HZ = 125                       # frequence de lecture / envoi
PERIOD = 1.0 / RATE_HZ
STICK_MAX = 32767.0
DEADZONE_MIN = 0.04                 # zone morte plancher (4 %)
DEADZONE_MAX = 0.60
TRACK_RATE = 0.003                  # vitesse du suivi lent du drift
TRACK_STEP = 0.02                   # variation max entre 2 lectures pour dire "le stick ne bouge plus"
TRACK_LIMIT = 0.12                  # on n'apprend jamais un decalage plus grand (sinon c'est le pouce)
ZERO_ALERTE = 3.0                   # secondes de zeros absolus avant d'avertir

# Protocole de mesure guidee : le programme donne le top, le chrono decide
# quand mesurer. Aucune detection de lacher, donc aucun drift ne peut etre
# pris pour un doigt pose.
MESURE_MOUVEMENT = 3.0              # secondes pour bouger le stick
MESURE_LACHER = 1.2                 # secondes apres le top, pour retirer la main
MESURE_DUREE = 1.2                  # duree de la mesure


# ---------------------------------------------------------------------------
# XInput : lecture de la manette physique
# ---------------------------------------------------------------------------

class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167


def load_xinput():
    for name in ("XInput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(name)
        except OSError:
            continue
        lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
        lib.XInputGetState.restype = wintypes.DWORD
        return lib
    raise RuntimeError("XInput introuvable (Windows requis).")


def read_slot(lib, slot):
    """Renvoie le XINPUT_GAMEPAD du port donne, ou None si vide."""
    st = XINPUT_STATE()
    if lib.XInputGetState(slot, ctypes.byref(st)) != ERROR_SUCCESS:
        return None
    return st.Gamepad


def connected_slots(lib):
    return [s for s in range(4) if read_slot(lib, s) is not None]


# ---------------------------------------------------------------------------
# Pad virtuel Xbox 360 (ViGEmClient.dll + pilote ViGEmBus)
# ---------------------------------------------------------------------------

VIGEM_ERROR_NONE = 0x20000000

# Meme disposition que XINPUT_GAMEPAD : on peut reutiliser la structure.
XUSB_REPORT = XINPUT_GAMEPAD


class VirtualPadError(RuntimeError):
    pass


def find_vigem_dll():
    """Cherche ViGEmClient.dll a cote du script, puis dans le systeme."""
    if getattr(sys, "frozen", False):          # version .exe
        ici = os.path.dirname(os.path.abspath(sys.executable))
        dossier_secours = getattr(sys, "_MEIPASS", ici)
    else:
        ici = os.path.dirname(os.path.abspath(__file__))
        dossier_secours = ici
    candidats = [
        os.path.join(ici, "ViGEmClient.dll"),
        os.path.join(ici, "vendor", "ViGEmClient.dll"),
        os.path.join(dossier_secours, "ViGEmClient.dll"),
        os.path.join(dossier_secours, "vendor", "ViGEmClient.dll"),
    ]
    for chemin in candidats:
        if os.path.isfile(chemin):
            return chemin
    return None


class VirtualPad:
    """Pad Xbox 360 virtuel : ce que les jeux voient."""

    def __init__(self, dll_path):
        self.dll = ctypes.WinDLL(dll_path)
        d = self.dll
        d.vigem_alloc.restype = ctypes.c_void_p
        d.vigem_free.argtypes = [ctypes.c_void_p]
        d.vigem_connect.argtypes = [ctypes.c_void_p]
        d.vigem_connect.restype = ctypes.c_uint
        d.vigem_disconnect.argtypes = [ctypes.c_void_p]
        d.vigem_target_x360_alloc.restype = ctypes.c_void_p
        d.vigem_target_free.argtypes = [ctypes.c_void_p]
        d.vigem_target_add.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        d.vigem_target_add.restype = ctypes.c_uint
        d.vigem_target_remove.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        d.vigem_target_x360_update.argtypes = [ctypes.c_void_p, ctypes.c_void_p, XUSB_REPORT]
        d.vigem_target_x360_update.restype = ctypes.c_uint

        self.client = None
        self.target = None
        self.client = d.vigem_alloc()
        if not self.client:
            raise VirtualPadError("vigem_alloc a echoue.")
        err = d.vigem_connect(self.client)
        if err != VIGEM_ERROR_NONE:
            d.vigem_free(self.client)
            self.client = None
            raise VirtualPadError(
                f"impossible de joindre le pilote ViGEmBus (code 0x{err:08X}). "
                "Installe ViGEmBus, ou lance le programme en administrateur."
            )
        self.target = d.vigem_target_x360_alloc()
        err = d.vigem_target_add(self.client, self.target)
        if err != VIGEM_ERROR_NONE:
            self.close()
            raise VirtualPadError(f"ajout du pad virtuel refuse (code 0x{err:08X}).")

    def update(self, report):
        return self.dll.vigem_target_x360_update(self.client, self.target, report)

    def close(self):
        if self.client and self.target:
            self.dll.vigem_target_remove(self.client, self.target)
            self.dll.vigem_target_free(self.target)
            self.target = None
        if self.client:
            self.dll.vigem_disconnect(self.client)
            self.dll.vigem_free(self.client)
            self.client = None


# ---------------------------------------------------------------------------
# Correction du drift
# ---------------------------------------------------------------------------

def to_unit(v):
    """int16 XInput -> [-1, 1]."""
    return max(-1.0, min(1.0, v / STICK_MAX))


def to_int16(v):
    """[-1, 1] -> int16 XInput."""
    return int(round(max(-1.0, min(1.0, v)) * STICK_MAX))


def percentile(values, q):
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(q * (len(s) - 1))))]


def calibrate(samples):
    """Analyse des echantillons au repos -> (cx, cy, rayon de drift)."""
    if not samples:
        return 0.0, 0.0, 0.0
    cx = sum(p[0] for p in samples) / len(samples)
    cy = sum(p[1] for p in samples) / len(samples)
    radii = [math.hypot(p[0] - cx, p[1] - cy) for p in samples]
    return cx, cy, percentile(radii, 0.99)


class StickCorrector:
    """Recentrage + zone morte radiale pour un stick."""

    def __init__(self, deadzone=DEADZONE_MIN, smoothing=0.0, track=True):
        self.center = [0.0, 0.0]
        self.origin = [0.0, 0.0]
        self.drift = 0.0            # decalage du point de repos (le "drift", 0..1)
        self.noise = 0.0            # tremblement autour du point de repos (0..1)
        self.deadzone = deadzone    # zone morte manuelle minimale
        self.smoothing = smoothing  # 0 = aucun lissage
        self.track = track          # suivre la derive lente du capteur
        self._out = [0.0, 0.0]
        self._prev = None
        self.rest_samples = []

    # -- configuration ------------------------------------------------
    def learn(self, samples):
        cx, cy, bruit = calibrate(samples)
        self.center = [cx, cy]
        self.origin = [cx, cy]
        self.drift = math.hypot(cx, cy)
        self.noise = bruit
        self._prev = None
        return self.recommended_deadzone()

    def recommended_deadzone(self):
        return min(DEADZONE_MAX, max(DEADZONE_MIN, self.noise * 1.25))

    def effective_deadzone(self):
        return min(DEADZONE_MAX, max(self.deadzone, self.noise * 1.25))

    def reset(self):
        self.center = [0.0, 0.0]
        self.drift = 0.0
        self.noise = 0.0
        self._out = [0.0, 0.0]

    # -- correction ---------------------------------------------------
    def _stable(self, x, y):
        """Vrai si le stick n'a presque pas bouge depuis la lecture d'avant."""
        avant = self._prev
        self._prev = (x, y)
        if avant is None:
            return False
        return abs(x - avant[0]) < TRACK_STEP and abs(y - avant[1]) < TRACK_STEP

    def correct(self, x, y):
        dz = self.effective_deadzone()
        dx = x - self.center[0]
        dy = y - self.center[1]
        r = math.hypot(dx, dy)

        # Suivi lent : si le stick ne bouge plus (bruit seul) et qu'il reste
        # pres du centre calibre, on considere que c'est le nouveau repos et
        # le centre suit la derive mecanique. Un pouce qui pousse bouge trop
        # vite, ou reste trop loin, pour etre confondu avec du drift.
        if self.track and self._stable(x, y):
            if math.hypot(x - self.origin[0], y - self.origin[1]) < TRACK_LIMIT:
                self.center[0] += TRACK_RATE * (x - self.center[0])
                self.center[1] += TRACK_RATE * (y - self.center[1])

        if r <= dz:
            ox = oy = 0.0
        else:
            # On retire la zone morte puis on re-etale la course sur 0..1,
            # sinon le stick perdrait de la vitesse en butee.
            k = ((r - dz) / (1.0 - dz)) / r
            ox, oy = dx * k, dy * k
            n = math.hypot(ox, oy)
            if n > 1.0:
                ox, oy = ox / n, oy / n

        if self.smoothing > 0.0:
            a = 1.0 - min(0.95, self.smoothing)
            self._out[0] += a * (ox - self._out[0])
            self._out[1] += a * (oy - self._out[1])
            ox, oy = self._out[0], self._out[1]
        else:
            self._out = [ox, oy]
        return ox, oy


# ---------------------------------------------------------------------------
# Moteur temps reel
# ---------------------------------------------------------------------------

class Engine(threading.Thread):
    """Lit la manette, corrige, renvoie vers le pad virtuel."""

    def __init__(self, slot=0, use_virtual_pad=False):
        super().__init__(daemon=True)
        self.xinput = load_xinput()
        self.slot = slot
        self.left = StickCorrector()
        self.right = StickCorrector()
        self.enabled = True
        self.use_virtual_pad = use_virtual_pad
        self.pad = None
        self.pad_status = "inactif"
        self.status = "pret"
        self.mesure = None             # mesure guidee en cours
        self.mesure_resultats = []     # valeurs brutes mesurees, par tour
        self.phase = ""                # texte affiche pendant la mesure
        self.snapshot = {}
        self.running = False
        self.muette = False            # la manette renvoie zero sur tout
        self._zero_depuis = None
        self._stop = threading.Event()

    # -- actions ------------------------------------------------------
    def demarrer_mesure(self, tours=3):
        """Lance la mesure guidee : bouge, lache au top, mesure chronometree."""
        self.mesure = {"tour": 1, "tours": tours, "t0": time.perf_counter(),
                       "etape": "mouvement", "ech": []}
        self.mesure_resultats = []
        self.phase = f"Tour 1/{tours} - BOUGE le stick en rond"

    def _etape_mesure(self, lx, ly, maintenant, pad):
        m = self.mesure
        ecoule = maintenant - m["t0"]
        if m["etape"] == "mouvement":
            if ecoule >= MESURE_MOUVEMENT:
                m["etape"], m["t0"] = "lacher", maintenant
                self.phase = f"Tour {m['tour']}/{m['tours']} - LACHE LE STICK MAINTENANT"
        elif m["etape"] == "lacher":
            if ecoule >= MESURE_LACHER:
                m["etape"], m["t0"], m["ech"] = "mesure", maintenant, []
                self.phase = f"Tour {m['tour']}/{m['tours']} - mesure, ne touche plus"
        else:
            m["ech"].append((pad.sThumbLX, pad.sThumbLY))
            if ecoule >= MESURE_DUREE:
                if m["ech"]:
                    sx = sum(e[0] for e in m["ech"]) / len(m["ech"])
                    sy = sum(e[1] for e in m["ech"]) / len(m["ech"])
                    self.mesure_resultats.append((sx, sy))
                m["tour"] += 1
                if m["tour"] > m["tours"]:
                    self._fin_mesure()
                else:
                    m["etape"], m["t0"] = "mouvement", maintenant
                    self.phase = f"Tour {m['tour']}/{m['tours']} - BOUGE le stick en rond"

    def _fin_mesure(self):
        resultats = list(self.mesure_resultats)
        self.mesure = None
        if not resultats:
            self.phase = "aucune valeur mesuree"
            return
        zeros = all(r[0] == 0 and r[1] == 0 for r in resultats)
        cx = sum(r[0] for r in resultats) / len(resultats) / STICK_MAX
        cy = sum(r[1] for r in resultats) / len(resultats) / STICK_MAX
        drifts = [math.hypot(r[0] / STICK_MAX, r[1] / STICK_MAX) for r in resultats]
        ecart = max(drifts) - min(drifts)
        drift = math.hypot(cx, cy)

        if zeros:
            self.phase = ("la manette renvoie exactement zero pendant la mesure : "
                          "pas de drift visible (ou aucune valeur recue)")
            self.status = self.phase
            return
        if ecart > 0.08:
            self.phase = (f"valeurs instables d'un tour a l'autre (ecart {ecart * 100:.0f} %) : "
                          "refais la mesure")
            return
        self.left.center = [cx, cy]
        self.left.origin = [cx, cy]
        self.left.drift = drift
        self.left.noise = max(0.004, ecart)
        self.left._prev = None
        self.left._out = [0.0, 0.0]
        if drift < 0.04:
            self.phase = "pas de drift mesurable : le stick revient au centre"
        else:
            self.phase = (f"drift mesure {drift * 100:.1f} % : le stick est recentre, "
                          f"correction activee")
        self.status = self.phase

    def enable_virtual_pad(self, on):
        if on and self.pad is None:
            dll = find_vigem_dll()
            if not dll:
                self.pad_status = "ViGEmClient.dll introuvable"
                self.use_virtual_pad = False
                return False
            try:
                self.pad = VirtualPad(dll)
                self.pad_status = "pad virtuel actif"
                self.use_virtual_pad = True
            except VirtualPadError as exc:
                self.pad_status = f"erreur : {exc}"
                self.use_virtual_pad = False
                return False
        elif not on and self.pad is not None:
            self.pad.close()
            self.pad = None
            self.pad_status = "inactif"
            self.use_virtual_pad = False
        return True

    def stop(self):
        self._stop.set()

    # -- boucle -------------------------------------------------------
    def run(self):
        self.running = True
        tab = self.xinput
        while not self._stop.is_set():
            t0 = time.perf_counter()
            pad = read_slot(tab, self.slot)
            if pad is None:
                self.status = f"manette absente du port {self.slot}"
                self.snapshot = {"connected": False}
                time.sleep(0.2)
                continue

            lx, ly = to_unit(pad.sThumbLX), to_unit(pad.sThumbLY)
            rx, ry = to_unit(pad.sThumbRX), to_unit(pad.sThumbRY)

            # Une manette qui marche bouge toujours un peu. Si tout reste
            # exactement a zero (sticks, gachettes, boutons), elle n'envoie
            # rien : on le dit au lieu de calibrer dans le vide.
            vide = (pad.sThumbLX == 0 and pad.sThumbLY == 0 and pad.sThumbRX == 0
                    and pad.sThumbRY == 0 and pad.wButtons == 0
                    and pad.bLeftTrigger == 0 and pad.bRightTrigger == 0)
            horloge = time.perf_counter()
            if vide:
                if self._zero_depuis is None:
                    self._zero_depuis = horloge
                self.muette = (horloge - self._zero_depuis) >= ZERO_ALERTE
            else:
                self._zero_depuis = None
                self.muette = False
            if not vide:
                self._calib_zero = False

            if self.mesure is not None:
                self._etape_mesure(lx, ly, horloge, pad)

            if self.enabled:
                ox, oy = self.left.correct(lx, ly)
                ox2, oy2 = self.right.correct(rx, ry)
            else:
                ox, oy, ox2, oy2 = lx, ly, rx, ry

            if self.pad is not None:
                rep = XUSB_REPORT()
                rep.wButtons = pad.wButtons
                rep.bLeftTrigger = pad.bLeftTrigger
                rep.bRightTrigger = pad.bRightTrigger
                rep.sThumbLX = to_int16(ox)
                rep.sThumbLY = to_int16(oy)
                rep.sThumbRX = to_int16(ox2)
                rep.sThumbRY = to_int16(oy2)
                err = self.pad.update(rep)
                if err != VIGEM_ERROR_NONE:
                    self.pad_status = f"erreur d'envoi (0x{err:08X})"

            self.snapshot = {
                "connected": True,
                "raw": (lx, ly, rx, ry),
                "out": (ox, oy, ox2, oy2),
                "buttons": pad.wButtons,
                "left": self.left,
                "right": self.right,
                "deadzone": self.left.effective_deadzone(),
                "muette": self.muette,
            }

            ecart = PERIOD - (time.perf_counter() - t0)
            if ecart > 0:
                time.sleep(ecart)
        if self.pad is not None:
            self.pad.close()
            self.pad = None
        self.running = False


# ---------------------------------------------------------------------------
# Profil
# ---------------------------------------------------------------------------

def save_profil(engine):
    data = {
        "slot": engine.slot,
        "left": {"center": engine.left.center, "drift": engine.left.drift,
                 "noise": engine.left.noise},
        "right": {"center": engine.right.center, "drift": engine.right.drift,
                  "noise": engine.right.noise},
    }
    with open(PROFIL, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    return PROFIL


def load_profil():
    try:
        with open(PROFIL, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Interface graphique (tkinter)
# ---------------------------------------------------------------------------

S = 200          # cote d'un stick en pixels
C = S // 2
MARGE = 8


def run_gui(engine, seconds=0.0):
    import tkinter as tk

    root = tk.Tk()
    root.title("DriftFix - correction du stick drift")
    root.configure(bg="#1b1f27")
    root.resizable(False, False)

    def make_stick(parent, titre):
        cadre = tk.Frame(parent, bg="#1b1f27")
        tk.Label(cadre, text=titre, bg="#1b1f27", fg="#c7d0dd",
                 font=("Segoe UI", 10, "bold")).pack()
        can = tk.Canvas(cadre, width=S, height=S, bg="#11151b",
                        highlightthickness=1, highlightbackground="#2c3441")
        can.pack()
        can.create_oval(4, 4, S - 4, S - 4, outline="#2c3441")
        can.create_line(C, 6, C, S - 6, fill="#232b36")
        can.create_line(6, C, S - 6, C, fill="#232b36")
        ids = {
            "can": can,
            "dz": can.create_oval(1, 1, 1, 1, outline="#3a4657", dash=(3, 3)),
            "raw": can.create_oval(1, 1, 1, 1, fill="#5a6472", outline=""),
            "out": can.create_oval(1, 1, 1, 1, fill="#4cc2ff", outline=""),
        }
        return cadre, ids

    haut = tk.Frame(root, bg="#1b1f27")
    haut.pack(padx=12, pady=(12, 6))
    fg, g = make_stick(haut, "Stick gauche")
    fg.grid(row=0, column=0, padx=8)
    fr, d = make_stick(haut, "Stick droit")
    fr.grid(row=0, column=1, padx=8)

    info = tk.Label(root, text="", bg="#1b1f27", fg="#9fb0c4", justify="left",
                    font=("Consolas", 9), anchor="w")
    info.pack(padx=14, fill="x")

    etat = tk.Label(root, text="", bg="#1b1f27", fg="#ffd479", justify="left",
                    anchor="w", wraplength=430, font=("Segoe UI", 9))
    etat.pack(padx=14, pady=(4, 0), fill="x")

    barre = tk.Frame(root, bg="#1b1f27")
    barre.pack(padx=12, pady=8, fill="x")
    btn_cal = tk.Button(barre, text="Mesurer le drift", width=15,
                        command=lambda: engine.demarrer_mesure(3))
    btn_cal.grid(row=0, column=0, padx=3)
    btn_on = tk.Button(barre, text="Correction : ON", width=15)
    btn_on.grid(row=0, column=1, padx=3)
    btn_pad = tk.Button(barre, text="Pad virtuel : OFF", width=17)
    btn_pad.grid(row=0, column=2, padx=3)

    reglages = tk.Frame(root, bg="#1b1f27")
    reglages.pack(padx=14, pady=(0, 10), fill="x")
    tk.Label(reglages, text="Zone morte", bg="#1b1f27", fg="#9fb0c4").grid(row=0, column=0, sticky="w")
    dz_var = tk.DoubleVar(value=engine.left.deadzone * 100)
    tk.Scale(reglages, variable=dz_var, from_=0, to=40, orient="horizontal", length=150,
             bg="#1b1f27", fg="#c7d0dd", highlightthickness=0,
             troughcolor="#2c3441").grid(row=0, column=1, padx=4)
    tk.Label(reglages, text="Lissage", bg="#1b1f27", fg="#9fb0c4").grid(row=0, column=2, sticky="w")
    sm_var = tk.DoubleVar(value=0)
    tk.Scale(reglages, variable=sm_var, from_=0, to=90, orient="horizontal", length=150,
             bg="#1b1f27", fg="#c7d0dd", highlightthickness=0,
             troughcolor="#2c3441").grid(row=0, column=3, padx=4)

    def placer(item, can, x, y):
        px = C + x * (C - MARGE)
        py = C - y * (C - MARGE)
        can.coords(item, px - 6, py - 6, px + 6, py + 6)

    def toggle_correction():
        engine.enabled = not engine.enabled
        btn_on.config(text=f"Correction : {'ON' if engine.enabled else 'OFF'}")

    def toggle_pad():
        engine.enable_virtual_pad(engine.pad is None)
        btn_pad.config(text=f"Pad virtuel : {'ON' if engine.pad else 'OFF'}")

    btn_on.config(command=toggle_correction)
    btn_pad.config(command=toggle_pad)

    def refresh():
        snap = engine.snapshot
        for c in (engine.left, engine.right):
            c.deadzone = min(DEADZONE_MAX, dz_var.get() / 100.0)
            c.smoothing = min(0.95, sm_var.get() / 100.0)
        if snap.get("connected"):
            lx, ly, rx, ry = snap["raw"]
            ox, oy, ox2, oy2 = snap["out"]
            rayon = snap["deadzone"] * (C - MARGE)
            for ids in (g, d):
                ids["can"].coords(ids["dz"], C - rayon, C - rayon, C + rayon, C + rayon)
            placer(g["raw"], g["can"], lx, ly)
            placer(g["out"], g["can"], ox, oy)
            placer(d["raw"], d["can"], rx, ry)
            placer(d["out"], d["can"], ox2, oy2)
            info.config(text=(f"gauche  brut {lx:+.3f} {ly:+.3f}  ->  corrige {ox:+.3f} {oy:+.3f}\n"
                              f"droite  brut {rx:+.3f} {ry:+.3f}  ->  corrige {ox2:+.3f} {oy2:+.3f}\n"
                              f"drift gauche {engine.left.drift * 100:5.1f} %   "
                              f"drift droite {engine.right.drift * 100:5.1f} %\n"
                              f"bruit {engine.left.noise * 100:.1f} %   "
                              f"zone morte {snap['deadzone'] * 100:.0f} %"))
        else:
            info.config(text=f"Aucune manette sur le port {engine.slot}.")
        if engine.muette:
            texte = ("ATTENTION : la manette renvoie zero sur tout. Elle n'envoie pas ses "
                     "valeurs. Verifie le cable et le port USB, puis appuie sur un bouton.")
        else:
            texte = engine.phase or engine.status
        etat.config(text=f"{texte}   |   {engine.pad_status}",
                    fg="#ff6b6b" if engine.muette else "#ffd479")
        root.after(33, refresh)

    if seconds:
        root.after(int(seconds * 1000), root.destroy)

    refresh()
    root.mainloop()
    engine.stop()


# ---------------------------------------------------------------------------
# Modes en ligne de commande
# ---------------------------------------------------------------------------

def run_cli(engine, seconds=0.0):
    fin = time.perf_counter() + seconds if seconds else None
    try:
        while True:
            snap = engine.snapshot
            if snap.get("connected"):
                lx, ly, rx, ry = snap["raw"]
                ox, oy, ox2, oy2 = snap["out"]
                gaz = snap["buttons"]
                avert = "  << ZERO PARTOUT : la manette n'envoie rien" if snap.get("muette") else ""
                sys.stdout.write(
                    f"\rbrut G {lx:+.3f} {ly:+.3f} -> {ox:+.3f} {oy:+.3f} | "
                    f"brut D {rx:+.3f} {ry:+.3f} -> {ox2:+.3f} {oy2:+.3f} | "
                    f"drift {engine.left.drift * 100:4.1f}% | dz {snap['deadzone'] * 100:2.0f}% "
                    f"| btn 0x{gaz:04x}{avert}"
                )
                sys.stdout.flush()
            elif engine.status:
                sys.stdout.write(f"\r{engine.status}                                        ")
                sys.stdout.flush()
            if fin and time.perf_counter() >= fin:
                break
            time.sleep(0.08)
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        print()


def run_selftest():
    """Verifie les maths sur un drift simule, sans manette."""
    echecs = 0

    def check(nom, condition, detail=""):
        nonlocal echecs
        if condition:
            print(f"  OK   {nom} {detail}")
        else:
            echecs += 1
            print(f"  ECHEC {nom} {detail}")

    print("DriftFix - autotest de l'algorithme")

    # Manette simulee : centre decale de (+0.18, -0.10), bruit de 0.015.
    cx, cy = 0.18, -0.10
    import random
    random.seed(7)
    repos = [(cx + random.uniform(-0.015, 0.015), cy + random.uniform(-0.015, 0.015))
             for _ in range(1250)]

    st = StickCorrector()
    dz = st.learn(repos)
    print(f"  centre appris ({st.center[0]:+.3f}, {st.center[1]:+.3f}), "
          f"drift {st.drift * 100:.1f} %, bruit {st.noise * 100:.1f} %, "
          f"zone morte {dz * 100:.0f} %")
    check("centre appris proche du drift reel",
          abs(st.center[0] - cx) < 0.02 and abs(st.center[1] - cy) < 0.02)
    check("drift mesure = decalage reel", abs(st.drift - math.hypot(cx, cy)) < 0.02,
          f"({st.drift:.3f})")
    check("zone morte superieure au bruit", dz >= st.noise, f"({dz:.3f} >= {st.noise:.3f})")

    # Au repos : la sortie doit rester exactement a zero.
    restes = [st.correct(x, y) for x, y in repos]
    pire = max(math.hypot(*v) for v in restes)
    check("sortie nulle au repos", pire == 0.0, f"(max {pire:.4f})")

    # Drift lent : le centre doit suivre sans jamais faire bouger la sortie.
    for _ in range(3000):
        seule = st.correct(cx + 0.03, cy - 0.03)
    check("pas de mouvement parasite", math.hypot(*seule) == 0.0, f"(sortie {seule})")

    # Inclinaison franche : la sortie doit suivre, sans saut ni depassement.
    vals = [math.hypot(*st.correct(cx + t, cy)) for t in (dz * 0.5, 0.1, 0.2, 0.35, 0.6, 0.9)]
    check("sortie croissante avec l'inclinaison",
          all(b >= a - 1e-9 for a, b in zip(vals, vals[1:])), f"({['%.2f' % v for v in vals]})")
    check("sortie nulle sous la zone morte", vals[0] == 0.0)
    check("pas de depassement", max(vals) <= 1.0, f"(max {max(vals):.3f})")

    # Butee : la correction ne doit pas faire perdre de course.
    normal = StickCorrector()
    normal.learn([(0.0, 0.0)] * 200)
    cles = (0, 45, 90, 135, 180, 225, 270, 315)
    magnitudes = []
    for ang in cles:
        a = math.radians(ang)
        for _ in range(30):      # laisser le lissage se stabiliser
            ox, oy = normal.correct(math.cos(a), math.sin(a))
        magnitudes.append(math.hypot(ox, oy))
    check("course complete en butee", min(magnitudes) > 0.98,
          f"(min {min(magnitudes):.3f}, max {max(magnitudes):.3f})")

    # Stick use : dans le sens du drift le capteur sature plus tot, donc la
    # course y est forcement reduite (c'est de la mecanique, pas du code).
    # On exige au moins 75 % partout, et 98 % hors de ce sens.
    use = []
    for ang in cles:
        a = math.radians(ang)
        nx = max(-1.0, min(1.0, cx + math.cos(a)))
        ny = max(-1.0, min(1.0, cy + math.sin(a)))
        for _ in range(60):
            ox, oy = st.correct(nx, ny)
        use.append(math.hypot(ox, oy))
    check("course preservee avec drift", min(use) > 0.75 and max(use) <= 1.0,
          f"(min {min(use):.3f}, max {max(use):.3f} - le sens du drift perd de la course)")

    # Un stick sain (centre a zero) ne doit pas etre degrade.
    sain = StickCorrector()
    sain.learn([(random.uniform(-0.01, 0.01), random.uniform(-0.01, 0.01)) for _ in range(1250)])
    ox, oy = sain.correct(0.5, 0.0)
    check("stick sain conserve par la correction", 0.45 < ox <= 1.0 and abs(oy) < 0.01,
          f"(sortie {ox:.3f})")

    print("Autotest : " + ("tout est OK" if echecs == 0 else f"{echecs} echec(s)"))
    return 0 if echecs == 0 else 1


# ---------------------------------------------------------------------------
# Point d'entree
# ---------------------------------------------------------------------------

def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    p = argparse.ArgumentParser(
        description="Detecte et corrige le stick drift d'une manette en temps reel.")
    p.add_argument("--slot", type=int, default=0, help="port XInput de la manette (0 a 3)")
    p.add_argument("--cli", action="store_true", help="affichage dans le terminal, sans fenetre")
    p.add_argument("--selftest", action="store_true", help="tester l'algorithme sans manette")
    p.add_argument("--mesure", action="store_true",
                   help="mesure guidee du drift : le programme donne le top et mesure")
    p.add_argument("--virtual-pad", action="store_true",
                   help="activer le pad virtuel des le demarrage (pilote ViGEmBus requis)")
    p.add_argument("--seconds", type=float, default=0.0,
                   help="quitter automatiquement apres N secondes (0 = jamais)")
    args = p.parse_args(argv)

    if args.selftest:
        return run_selftest()

    if args.mesure:
        from mesure_drift import run_mesure
        return run_mesure(3, args.slot if args.slot else None)

    if os.name != "nt":
        print("Ce programme utilise l'API XInput de Windows.")
        return 2

    engine = Engine(slot=args.slot, use_virtual_pad=args.virtual_pad)
    engine.start()

    # On recharge le dernier profil pour demarrer deja corrige.
    prof = load_profil()
    if prof:
        try:
            engine.left.center = list(prof["left"]["center"])
            engine.left.drift = float(prof["left"]["drift"])
            engine.left.noise = float(prof["left"].get("noise", 0.0))
            engine.right.center = list(prof["right"]["center"])
            engine.right.drift = float(prof["right"]["drift"])
            engine.right.noise = float(prof["right"].get("noise", 0.0))
            engine.status = "profil charge - clique sur Mesurer le drift pour refaire"
        except (KeyError, TypeError, ValueError):
            pass

    if args.virtual_pad:
        engine.enable_virtual_pad(True)

    if args.cli:
        run_cli(engine, args.seconds)
        return 0

    try:
        run_gui(engine, args.seconds)
    except Exception as exc:                      # pas d'affichage : mode terminal
        print(f"Fenetre indisponible ({exc}) - passage en mode terminal.")
        run_cli(engine, args.seconds)
    return 0


if __name__ == "__main__":
    sys.exit(main())
