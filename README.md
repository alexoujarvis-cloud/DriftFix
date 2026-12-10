# DriftFix

Corrige le **stick drift** d'une manette Xbox sous Windows, en temps reel, sans
ouvrir la manette.

Le stick drift, c'est quand le stick revient au centre mais que la manette lit
une position legerement decalee. Le personnage marche tout seul, la camera
tourne, les menus sautent d'une ligne. La cause est mecanique (potentiometre ou
capteur use), mais on peut la corriger en logiciel.

DriftFix lit la manette, decale la position pour la ramener au vrai centre, puis
envoie le resultat a Windows sous forme de manette Xbox 360 virtuelle. Les jeux
voient une manette propre. Ce n'est pas une reparation : la manette garde son
usure, le filtre compense.

## Ce qu'il fait

- Mesure le drift avec une methode qui ne peut pas se tromper (voir plus bas).
- Recentre le stick et applique une zone morte juste de la taille mesuree, puis
  redonne la course complete au stick (pas de zone morte geante qui mange la
  precision).
- Suit lentement le drift, pour que la correction tienne dans le temps.
- Presente la manette corrigee a Windows par un pad virtuel, pour que les jeux
  en profitent.

## Ce qu'il faut

- Windows 10 ou 11 (x64).
- Une manette vue par XInput : Xbox 360, Xbox One, Xbox Series, ou compatible.
- Python 3 pour lancer les sources, ou l'executable pret a l'emploi (voir
  [Releases](../../releases)).
- Le pilote **ViGEmBus** seulement pour le pad virtuel. Il est gratuit et
  signe par Microsoft. Il n'est plus maintenu par son auteur, mais il continue
  de fonctionner : [telecharger ViGEmBus 1.22.0](https://github.com/nefarius/ViGEmBus/releases/latest).

## Demarrage rapide

```
python driftfix.py             fenetre
python driftfix.py --mesure    mesure du drift dans le terminal
python driftfix.py --cli       valeurs brutes en direct (ne mesure rien)
python driftfix.py --slot 1    si la manette n'est pas sur le port 0
python driftfix.py --selftest  teste le calcul, sans manette
```

Sous Windows, un double-clic sur `lancer.cmd` ouvre la fenetre.

Aucune dependance a installer : uniquement la bibliotheque standard de Python.
Le dossier `vendor` contient `ViGEmClient.dll`, necessaire au pad virtuel.

## La mesure du drift

Le probleme de fond : la manette ne transmet que la position du stick. Elle ne
dit jamais « le doigt est pose ». Un stick qui drift ressemble donc a un stick
tenu, et aucun seuil ne peut trancher.

La solution : on ne devine pas. Le programme donne le top, et c'est le chrono
qui decide quand mesurer.

1. Clique sur **Mesurer le drift** (ou `python driftfix.py --mesure`).
2. Le programme affiche **BOUGE le stick en rond** pendant 3 secondes.
3. Il affiche **LACHE LE STICK MAINTENANT**.
4. Il attend 1,2 s que la main parte, puis mesure pendant 1,2 s.
5. Trois tours, puis la moyenne.

La valeur mesuree juste apres le lacher, c'est le drift. Rien d'autre.

### Lire le resultat

| Resultat | Conclusion |
|----------|------------|
| drift moyen sous 4 % | Pas de drift en XInput. La manette va bien. |
| drift moyen au-dessus de 4 %, stable d'un tour a l'autre | Vrai drift. DriftFix l'enregistre et le corrige. |
| valeurs tres differentes d'un tour a l'autre | Mesure ratee ou manette instable. Refais la mesure. |
| exactement `0` sur les 3 tours, alors qu'un jeu bouge tout seul | La manette n'envoie rien, ou le jeu lit la manette par un autre chemin que XInput. |

Si le resultat est 0 mais qu'un jeu bouge tout seul, la cause n'est pas dans la
manette vue par XInput. Deux pistes : le jeu lit la manette en DirectInput, ou
le jeu applique une zone morte plus petite que les quelques compteurs que la
manette envoie au repos.

En cas de doute sur ce que la manette envoie vraiment, `python driftfix.py --cli`
affiche les valeurs brutes en direct, et un appui sur un bouton doit faire
changer la ligne `boutons`.

## Corriger le drift dans les jeux

1. Mesure le drift (voir plus haut).
2. Clique sur **Pad virtuel : ON**. Windows fait apparaitre une manette Xbox
   360 virtuelle.
3. Dans le jeu, choisis cette manette.
4. `Correction : ON/OFF` coupe la correction pour comparer.
5. Les curseurs **Zone morte** et **Lissage** ajustent le ressenti. La zone
   morte mesuree s'applique toujours ; le curseur ne peut que l'agrandir.

Si le jeu prend toujours la manette physique, masque-la avec
[HidHide](https://github.com/nefarius/HidHide) (outil Nefarius) en laissant
visible le pad virtuel. C'est le seul moyen d'empecher un jeu de lire la manette
qui drift.

## Executable

Les versions pretes a l'emploi sont dans
[Releases](../../releases) : un seul fichier `DriftFix.exe`, sans Python a
installer. Windows SmartScreen peut afficher un avertissement au premier
lancement (fichier non signe) : clique sur **Informations complementaires**,
puis **Executer quand meme**.

Pour le construire soi-meme :

```
pip install pyinstaller
python -m PyInstaller --noconfirm --onefile --name DriftFix ^
  --add-binary "vendor/ViGEmClient.dll;." driftfix.py
```

## Fichiers

- `driftfix.py` : le programme (lecture XInput, correction, pad virtuel, fenetre).
- `mesure_drift.py` : la mesure du drift en mode terminal.
- `lancer.cmd` : lancement par double-clic.
- `vendor/ViGEmClient.dll` : acces au pad virtuel, extrait du paquet officiel
  [vgamepad](https://pypi.org/project/vgamepad/) (licence BSD-3-Clause, voir
  `vendor/LISEZ-MOI.txt`).
- `profil.json` : derniere mesure, cree par le programme (non versionne).

## Limites

- Un drift mecanique tres fort (plus de 50 % de la course) ne se corrige pas
  completement : le capteur sature et il manque de la course dans ce sens.
- Dans le sens du drift, le stick perd un peu de course. C'est le capteur.
- Le programme ne modifie rien dans la manette : il filtre les valeurs lues.
- Teste sur Windows 11 avec une manette Xbox One. Les autres manettes XInput
  devraient marcher, mais ne sont pas verifiees.
- La correction ne s'applique pas aux jeux qui lisent la manette en DirectInput
  sans passer par XInput.

## Licence

MIT. Voir [LICENSE](LICENSE).
