# Crédits et licences tierces

Terrain3D (`Terrainviewer_opendata_qc`) est distribué sous licence MIT (voir
`LICENSE`). Il s'appuie sur les données ouvertes et les logiciels listés ici.
L'exécutable Windows publié dans les *Releases* **embarque** ces bibliothèques :
les mentions ci-dessous s'appliquent donc aussi au binaire.

---

## Données

### LiDAR — Gouvernement du Québec
Jeu de données [LiDAR du Québec](https://www.donneesquebec.ca/recherche/dataset/donnees-lidar-du-quebec),
ministère des Ressources naturelles et des Forêts.

- Licence : **Creative Commons Attribution 4.0 International (CC BY 4.0)** —
  <https://www.donneesquebec.ca/licence>
- Droits : **© Gouvernement du Québec**, et **© Gouvernement du Canada** pour
  certaines tuiles (le champ `DROIT_AUTEUR` de l'index précise le détenteur
  tuile par tuile).
- Mention obligatoire : la licence CC BY 4.0 **exige l'attribution**. Chaque
  visualiseur généré affiche « Contient des données ouvertes du gouvernement du
  Québec », le nom du projet LiDAR et les dates d'acquisition.

### Cadastre du Québec
Lots du cadastre rénové, diffusés par le ministère des Ressources naturelles et
des Forêts (service `Cadastre_allege`).

- Les lignes de lot sont affichées **à titre indicatif seulement, sans valeur
  légale**. Le cadastre officiel fait foi.

### Imagerie aérienne — ESRI World Imagery
Tuiles obtenues de `server.arcgisonline.com` (World Imagery).

- Utilisées ici **à des fins de démonstration**. Elles restent soumises aux
  conditions d'utilisation d'ESRI et de ses fournisseurs.
- ⚠️ Pour un usage commercial ou une rediffusion, il faut une source sous
  licence explicite — par exemple les orthophotos ouvertes du Québec.

### Fonds de carte de l'interface
- **OpenStreetMap** — © les contributeurs OpenStreetMap, données sous
  [ODbL](https://www.openstreetmap.org/copyright). L'attribution est obligatoire
  lorsque ce fond est affiché.
- **Google Satellite / Hybride** — ⚠️ ces entrées interrogent directement les
  serveurs de tuiles de Google, ce qui **n'est pas couvert par les conditions
  d'utilisation de Google Maps**. À retirer avant tout usage public ou
  commercial (voir `BASEMAPS` dans `app.py`).

---

## Bibliothèques

### Rendu 3D
| Composant | Version | Licence |
|---|---|---|
| [Three.js](https://threejs.org/) | r128 | MIT — © 2010-2021 Three.js Authors |

Three.js est inséré intégralement, avec son en-tête de licence, dans chaque
visualiseur HTML généré, afin que le fichier fonctionne hors ligne.

### Géospatial
| Composant | Version | Licence |
|---|---|---|
| [GeoPandas](https://geopandas.org/) | 1.1.4 | BSD 3-Clause |
| [pyogrio](https://pyogrio.readthedocs.io/) | 0.13.0 | MIT |
| [Shapely](https://shapely.readthedocs.io/) | 2.1.2 | BSD 3-Clause |
| [pyproj](https://pyproj4.github.io/pyproj/) | 3.7.2 | MIT |
| [GDAL/OGR](https://gdal.org/) | embarqué via pyogrio | MIT/X11 |
| [PROJ](https://proj.org/) | embarqué via pyproj | MIT |
| **[GEOS](https://libgeos.org/)** | embarqué via Shapely | **LGPL-2.1** |

> **GEOS est sous LGPL-2.1.** Sa redistribution dans un binaire impose de le
> mentionner et de permettre le remplacement de la bibliothèque. Le code source
> complet et le script de construction (`packaging/build_exe.bat`) sont publiés
> dans ce dépôt : quiconque peut reconstruire l'exécutable avec sa propre
> version de GEOS.

### LiDAR
| Composant | Version | Licence |
|---|---|---|
| [laspy](https://laspy.readthedocs.io/) | 2.7.0 | BSD 3-Clause |
| [lazrs](https://github.com/tmontaigu/laz-rs) | 0.8.1 | Apache-2.0 / MIT |

### Calcul scientifique
| Composant | Version | Licence |
|---|---|---|
| [NumPy](https://numpy.org/) | 2.5.1 | BSD 3-Clause |
| [SciPy](https://scipy.org/) | 1.18.0 | BSD 3-Clause |
| [Qhull](http://www.qhull.org/) | embarqué via SciPy | licence Qhull (type BSD) |

Qhull assure la triangulation de Delaunay du terrain (`scipy.spatial.Delaunay`).

### Interface et réseau
| Composant | Version | Licence |
|---|---|---|
| [tkintermapview](https://github.com/TomSchimansky/TkinterMapView) | 1.30 | CC0 1.0 (domaine public) |
| [Pillow](https://python-pillow.org/) | 12.3.0 | MIT-CMU (HPND) |
| [Requests](https://requests.readthedocs.io/) | 2.34.2 | Apache-2.0 |
| Tkinter / CPython | 3.13 | PSF License |

### Construction de l'exécutable
| Composant | Version | Licence |
|---|---|---|
| [PyInstaller](https://pyinstaller.org/) | 6.21.0 | GPL-2.0-or-later **avec exception** |

> L'exception de PyInstaller autorise explicitement la distribution
> d'applications empaquetées sous la licence de votre choix : empaqueter
> Terrain3D avec PyInstaller ne rend pas ce logiciel GPL.

---

## Méthodes

La reconstruction LOD2 s'inspire d'approches classiques et documentées de la
littérature (croissance de régions planaires sur les points de toit, puis
intersection des plans pour obtenir les arêtes de faîte). Aucun code tiers de
reconstruction de bâtiments n'a été copié : `roofseg.py`, `buildings3d.py` et
`buildingdetect.py` sont des implémentations originales.
