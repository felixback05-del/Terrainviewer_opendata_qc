# Terrainviewer_opendata_qc

Génère, à partir des données LiDAR ouvertes du Québec, un **visualiseur 3D autonome
en HTML** pour n'importe quel emplacement : surface du terrain, bâtiments LOD2
reconstruits, nuages de points par classe, lignes de lot cadastrales et
orthophoto drapée — dans un seul fichier qui s'ouvre dans un navigateur, sans
serveur ni plugiciel.

Vous choisissez une zone sur une carte, l'outil trouve les tuiles LiDAR
disponibles, les télécharge, les traite et produit le visualiseur.

---

## Télécharger

| | |
|---|---|
| **Exécutable Windows** | voir la section *Releases* du dépôt — décompresser et lancer `Terrain3D.exe` |
| **Code source** | ce dépôt (voir *Structure* plus bas) |

Aucune installation de Python n'est requise pour l'exécutable. Au premier
démarrage, l'index des tuiles LiDAR (~159 Mo compressé) est téléchargé
automatiquement dans `%LOCALAPPDATA%\Terrain3D`.

> L'exécutable n'est pas signé : Windows SmartScreen affichera un avertissement
> au premier lancement (*Informations complémentaires → Exécuter quand même*).

---

## Ce que fait l'outil

**Sélection** — polygone dessiné à la main, cercle centre + rayon, ou import d'un
fichier vectoriel (`.shp`, `.gpkg`, `.geojson`, `.kml`). Fonds de carte satellite
(ESRI, Google) ou OpenStreetMap.

**Choix des données** — liste des projets LiDAR classifiés couvrant la zone, avec
année, densité, types et classes ASPRS présentes. Un bouton affiche les limites
des tuiles sur la carte : bleu = classifié, jaune épais = brut (aucune
classification de bâtiments possible).

**Traitement**
- extraction multi-cœurs des points dans la zone (décodage LAZ parallèle) ;
- surface du terrain par triangulation de Delaunay des points sol, du mode
  standard (~130 k sommets) au mode intégral (tous les points sol) ;
- **reconstruction LOD2 des bâtiments** : croissance de régions planaires sur les
  points de toit, fusion des plans coplanaires, partition sans trous, arêtes de
  faîte obtenues par intersection exacte des plans, redressement des contours
  selon l'orientation dominante du bâtiment, murs drapés jusqu'au terrain ;
- **détection des bâtiments** quand la classe 6 est absente d'un jeu classifié
  (plans porteurs + rattachement des petits détails ; ~94 % précision / ~96 %
  rappel sur le jeu de validation) ;
- lignes de lot du cadastre du Québec drapées sur le terrain ;
- orthophoto aérienne drapée sur la surface.

**Visualiseur** — orbite / zoom / déplacement, couches activables, taille des
points par classe, coloration par classe / hauteur au-dessus du sol / intensité,
seuil de hauteur, exagération verticale, position du soleil. Un sélecteur
d'époque permet de basculer entre les millésimes lorsqu'ils sont générés.

---

## Structure

```
app.py                  Interface de sélection (Tkinter + carte)
pipeline.py             Chaîne de traitement complète, aussi utilisable en CLI
roofseg.py              Segmentation des plans de toit (PCA + croissance de régions)
buildings3d.py          Assemblage des modèles LOD2 (fusion, faîtes, murs)
buildingdetect.py       Détection des bâtiments sans classe 6
viewer_template.html    Gabarit du visualiseur 3D (Three.js embarqué)
vendor/three.min.js     Three.js r128 (inséré dans chaque visualiseur généré)
packaging/              requirements et script de construction de l'exécutable
Terrain3D.spec          Configuration PyInstaller (source unique de la construction)
tests/                  Tests unitaires — hors ligne, aucun téléchargement
validation/             Scripts de validation sur données réelles (réseau requis)
```

## Construire depuis les sources

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r packaging\requirements.txt
.venv\Scripts\python app.py
```

Pour produire l'exécutable :

```bat
packaging\build_exe.bat
```

Utilisation en ligne de commande, sans interface :

```bat
.venv\Scripts\python pipeline.py --lat 46.9459 --lon -71.2823 --radius 180 --name demo --open
```

## Index des tuiles et cache

L'index MERN (~159 Mo compressé, ~845 Mo décompressé) est téléchargé une seule
fois vers `%LOCALAPPDATA%\Terrain3D`. Le téléchargement et la décompression sont
atomiques : une exécution interrompue ne laisse jamais de fichier partiel qu'une
exécution suivante prendrait pour un index complet. Un index qui échoue au
contrôle d'intégrité est écarté et repris automatiquement.

Si vous possédez déjà une copie de l'index, pointez-la et évitez le
téléchargement :

```bat
set TERRAIN3D_INDEX=D:\donnees\Index_Lidar.gpkg
```

Les tuiles LAZ sont mises en cache dans `out\cache`. Une tuile dont la taille ne
correspond pas à celle annoncée par l'index est retéléchargée plutôt que
réutilisée. Les échecs réseau sont réessayés, et une tuile définitivement
indisponible est signalée sans faire échouer les autres.

```bat
.venv\Scripts\python pipeline.py --cache-info      REM état de l'index et du cache
.venv\Scripts\python pipeline.py --clear-index     REM forcer la reprise de l'index
.venv\Scripts\python pipeline.py --clear-cache     REM vider les tuiles LAZ
```

## Tests

```bat
.venv\Scripts\python -m pip install -r packaging\requirements-dev.txt
.venv\Scripts\python -m pytest
```

La suite s'exécute hors ligne en quelques secondes : géométrie (TIN,
quantification, plans de toit, assemblage LOD2), rendu du visualiseur, et
robustesse du téléchargement de l'index et du cache de tuiles.

Les scripts de `validation/` mesurent la qualité sur des données réelles et
téléchargent donc des tuiles :

```bat
.venv\Scripts\python validation\validate_bdetect.py    REM précision / rappel de la détection
.venv\Scripts\python validation\validate_roofseg.py    REM LAZ coloré par plan de toit
.venv\Scripts\python validation\segviewer.py           REM visualiseur de la segmentation
```

---

## Données et licences

- **LiDAR** : [Données LiDAR du Québec](https://www.donneesquebec.ca/recherche/dataset/donnees-lidar-du-quebec),
  ministère des Ressources naturelles et des Forêts — **CC BY 4.0**,
  © Gouvernement du Québec (© Gouvernement du Canada pour certaines tuiles).
- **Cadastre** : Cadastre du Québec. Les lignes de lot sont fournies **à titre
  indicatif seulement, sans valeur légale**.
- **Imagerie** : ESRI World Imagery, à des fins de démonstration. Une source
  sous licence explicite est requise pour un usage commercial.
- **Fonds de carte** : OpenStreetMap (© contributeurs OpenStreetMap, ODbL).

Chaque visualiseur généré affiche les dates d'acquisition du LiDAR utilisé, la
mention des données ouvertes du gouvernement du Québec, et un avertissement
indiquant que l'état actuel du terrain peut différer.

Le code de ce dépôt est publié sous licence MIT (voir `LICENSE`).
**La liste complète des dépendances et de leurs licences — y compris celles
embarquées dans l'exécutable (GDAL, PROJ, GEOS, Qhull, Three.js…) — se trouve
dans [`CREDITS.md`](CREDITS.md).**
