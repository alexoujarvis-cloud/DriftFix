# -*- coding: utf-8 -*-
"""Mesure du drift - la seule methode du programme.

Le programme ne devine jamais quand tu laches. Il te donne le top, il compte,
puis il mesure toujours au meme moment. Un stick qui drift ne peut donc pas
etre pris pour un doigt encore pose.

La meme sequence existe dans la fenetre, avec le bouton \"Mesurer le drift\".
"""

import json
import math
import os
import time

import driftfix


def run_mesure(tours=3, slot=None):
    lib = driftfix.load_xinput()
    ports = driftfix.connected_slots(lib)
    if not ports:
        print("Aucune manette detectee sur les ports 0 a 3.")
        return 1
    if slot is None or slot not in ports:
        slot = ports[0]

    print(f"Mesure du drift - manette sur le port XInput {slot}.")
    print(f"{tours} tours. Le programme donne le top, tu suis, c'est tout.")
    try:
        input("\nAppuie sur Entree pour commencer...")
    except (EOFError, KeyboardInterrupt):
        pass

    engine = driftfix.Engine(slot=slot)
    engine.start()
    time.sleep(0.3)
    engine.demarrer_mesure(tours)

    dernier = ""
    vus = 0
    while engine.mesure is not None:
        if engine.phase != dernier:
            dernier = engine.phase
            print(f"\n>>> {dernier}", flush=True)
        if len(engine.mesure_resultats) > vus:
            vus = len(engine.mesure_resultats)
            sx, sy = engine.mesure_resultats[-1]
            d = math.hypot(sx, sy) / driftfix.STICK_MAX
            print(f"    tour {vus} : x={sx:+7.0f}  y={sy:+7.0f}  (compteurs)  ->  "
                  f"{d * 100:.2f} %")
        time.sleep(0.03)

    resultats = list(engine.mesure_resultats)
    verdict = engine.phase
    engine.stop()
    time.sleep(0.2)

    print("\n=== Resultat ===")
    if not resultats:
        print("  aucune mesure")
        return 1
    for i, (sx, sy) in enumerate(resultats, 1):
        d = math.hypot(sx, sy) / driftfix.STICK_MAX
        print(f"  tour {i} : x={sx:+7.0f} y={sy:+7.0f}  ->  {d * 100:5.2f} %")

    drifts = [math.hypot(x, y) / driftfix.STICK_MAX for x, y in resultats]
    moy = sum(drifts) / len(drifts)
    print(f"\n  drift moyen : {moy * 100:.2f} %")
    print(f"  verdict : {verdict}")

    if moy < 0.04:
        print("\n  Ta manette n'a pas de drift visible en XInput.")
        print("  Si un jeu la fait bouger toute seule, la cause est ailleurs :")
        print("  ce jeu lit peut-etre la manette par un autre chemin, ou il utilise")
        print("  une zone morte plus petite que ces valeurs.")
        return 0

    profil = os.path.join(os.path.dirname(os.path.abspath(__file__)), "profil.json")
    ancien = {}
    try:
        with open(profil, encoding="utf-8") as f:
            ancien = json.load(f)
    except (OSError, ValueError):
        pass
    droite = ancien.get("right", {"center": [0.0, 0.0], "drift": 0.0, "noise": 0.0})
    cx = sum(r[0] for r in resultats) / len(resultats) / driftfix.STICK_MAX
    cy = sum(r[1] for r in resultats) / len(resultats) / driftfix.STICK_MAX
    donnees = {
        "slot": slot,
        "left": {"center": [cx, cy], "drift": moy, "noise": 0.004},
        "right": droite,
    }
    with open(profil, "w", encoding="utf-8") as f:
        json.dump(donnees, f, indent=2)
    print(f"\n  Calibration enregistree : {profil}")
    print("  Relance lancer.cmd : le profil se charge tout seul.")
    return 0
