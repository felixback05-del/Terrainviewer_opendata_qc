# -*- coding: utf-8 -*-
"""
Terrain3D pipeline: AOI (center + radius) -> MERN tiles -> clipped LAZ ->
ground TIN + class point buffers -> self-contained HTML viewer.

Reuses the MERN tile index already on disk from TELECHARGEMENT_LIDAR_MERN.
"""
import argparse
import base64
import json
import math
import os
import re
import shutil
import time
from pathlib import Path

import numpy as np
import requests

import sys

INDEX_LAYER = "Index_Tuiles_LiDAR"
INDEX_URL = ("https://diffusion.mern.gouv.qc.ca/diffusion/RGQ/Lidar/_Index/"
             "Index_Lidar_GPKG.zip")
INDEX_NAME = "Index_Lidar.gpkg"
INDEX_STAMP_NAME = "Index_Lidar.stamp.json"
# L'index decompresse fait ~845 Mo : on refuse de commencer sans la place pour
# le zip (~159 Mo) plus le gpkg, sinon on remplit le disque de l'utilisateur.
INDEX_MIN_BYTES = 50 << 20            # en deca, le fichier est forcement tronque
INDEX_FREE_BYTES_NEEDED = 1_200 << 20

DOWNLOAD_RETRIES = 3
DOWNLOAD_BACKOFF_S = 2.0
# Une reponse HTTP tronquee sans erreur reseau donne un fichier plus court que
# annonce : on tolere cet ecart relatif avant de rejeter le telechargement.
SIZE_TOLERANCE = 0.02

_index_cache = {}


def index_dir():
    """Directory holding the downloaded MERN index and its stamp."""
    base = os.environ.get("LOCALAPPDATA") or ""
    return (Path(base) if base else Path.home()) / "Terrain3D"


def index_candidates():
    """Where an index may already sit, most explicit first.

    Resolved on each call so tests and users can point TERRAIN3D_INDEX at a
    local copy without reimporting the module.
    """
    cands = []
    env = os.environ.get("TERRAIN3D_INDEX")
    if env:
        cands.append(Path(env))
    cands.append(index_dir() / INDEX_NAME)
    return cands


# Conserve pour compatibilite : la liste vivante est index_candidates().
INDEX_CANDIDATES = index_candidates()


def _looks_like_gpkg(path):
    """Cheap structural check: a GeoPackage is a SQLite 3 file tagged 'GPKG'.

    Catches the case that used to brick the app — a download or extraction
    killed part-way leaving a truncated file that every later run accepted.
    """
    try:
        if path.stat().st_size < INDEX_MIN_BYTES:
            return False
        with open(path, "rb") as f:
            head = f.read(72)
    except OSError:
        return False
    if not head.startswith(b"SQLite format 3\x00"):
        return False
    # application_id lives at byte 68 ('GPKG'); older writers leave it empty.
    app_id = head[68:72]
    return app_id in (b"GPKG", b"\x00\x00\x00\x00")


def _read_stamp(stamp_path):
    try:
        return json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def index_is_valid(path, stamp_path=None):
    """True when `path` is a usable index. When a stamp written by a previous
    successful download is present, the recorded size must match exactly."""
    path = Path(path)
    if not path.is_file() or not _looks_like_gpkg(path):
        return False
    if stamp_path is not None:
        stamp = _read_stamp(Path(stamp_path))
        if stamp and "size" in stamp and stamp["size"] != path.stat().st_size:
            return False
    return True


def _free_bytes(path):
    try:
        return shutil.disk_usage(str(path)).free
    except OSError:
        return None


def _download_to(url, dest, log, progress=None, label="", timeout=600,
                 expected_bytes=None):
    """Stream a URL to `dest` atomically via a .part file.

    The partial file is only promoted once the body is complete, so an
    interrupted run never leaves something a later run mistakes for a finished
    download. Returns the number of bytes written.
    """
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    done = 0
    try:
        with requests.get(url, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            total = float(r.headers.get("Content-Length") or expected_bytes or 0)
            nxt = 10
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    if not chunk:
                        continue
                    f.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(min(done / total, 1.0))
                    if total and done / total * 100 >= nxt:
                        log(f"  {label}{done / total * 100:.0f} %")
                        nxt += 10
        if total and done < total * (1.0 - SIZE_TOLERANCE):
            raise RuntimeError(
                f"reponse tronquee : {done:,} octets recus sur {int(total):,} annonces")
        os.replace(tmp, dest)
        return done
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ensure_index(log=None, progress=None, force=False):
    """Return the path to the MERN tile index, downloading it once if needed.

    Looked up in order: $TERRAIN3D_INDEX, then %LOCALAPPDATA%\\Terrain3D,
    otherwise downloaded from Donnees Quebec (~159 Mo zip -> ~845 Mo gpkg).

    Download and extraction are both atomic: a run killed part-way leaves no
    file that a later run could mistake for a complete index. A cached index
    that fails the structural check is discarded and fetched again.
    """
    import zipfile

    log = log or log_default
    if not force and "path" in _index_cache:
        cached = _index_cache["path"]
        if index_is_valid(cached, Path(cached).with_name(INDEX_STAMP_NAME)):
            return cached
        _index_cache.pop("path", None)

    dest_dir = index_dir()
    stamp_path = dest_dir / INDEX_STAMP_NAME

    if not force:
        for cand in index_candidates():
            if not cand or not cand.is_file():
                continue
            sp = stamp_path if cand == dest_dir / INDEX_NAME else None
            if index_is_valid(cand, sp):
                _index_cache["path"] = cand
                return cand
            log(f"Index existant inutilisable (tronque ou corrompu) : {cand} — "
                "il sera retelecharge.")
            if cand == dest_dir / INDEX_NAME:
                cand.unlink(missing_ok=True)
                stamp_path.unlink(missing_ok=True)

    dest_dir.mkdir(parents=True, exist_ok=True)
    free = _free_bytes(dest_dir)
    if free is not None and free < INDEX_FREE_BYTES_NEEDED:
        raise RuntimeError(
            f"Espace disque insuffisant pour l'index LiDAR : {free / 1e9:.1f} Go "
            f"libres dans {dest_dir}, ~{INDEX_FREE_BYTES_NEEDED / 1e9:.1f} Go requis.")

    zip_path = dest_dir / "Index_Lidar_GPKG.zip"
    out = dest_dir / INDEX_NAME
    log("Index des tuiles LiDAR absent — telechargement unique (~159 Mo)...")
    t0 = time.time()
    _download_to(INDEX_URL, zip_path, log,
                 progress=(lambda f: progress(0.9 * f)) if progress else None,
                 label="index: ")
    log(f"  telecharge en {time.time() - t0:.0f}s, decompression...")

    # Extraction atomique : on ecrit a cote puis on renomme, pour ne jamais
    # laisser un gpkg partiel a l'emplacement definitif.
    tmp_out = out.with_name(out.name + ".part")
    tmp_out.unlink(missing_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            member = next((m for m in z.namelist() if m.lower().endswith(".gpkg")), None)
            if member is None:
                raise RuntimeError("Archive de l'index invalide (aucun .gpkg).")
            with z.open(member) as src, open(tmp_out, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1 << 20)
        if not _looks_like_gpkg(tmp_out):
            raise RuntimeError("Le fichier extrait n'est pas un GeoPackage valide.")
        os.replace(tmp_out, out)
    except BaseException:
        tmp_out.unlink(missing_ok=True)
        raise
    finally:
        zip_path.unlink(missing_ok=True)

    size = out.stat().st_size
    try:
        stamp_path.write_text(json.dumps(
            {"size": size, "url": INDEX_URL, "downloaded": int(time.time())}),
            encoding="utf-8")
    except OSError as e:
        log(f"  (empreinte de l'index non ecrite : {e})")
    if progress:
        progress(1.0)
    log(f"Index pret: {out} ({size / 1e6:.0f} Mo)")
    _index_cache["path"] = out
    return out


def clear_index(log=None):
    """Delete the downloaded index so the next run fetches a fresh copy."""
    log = log or log_default
    d = index_dir()
    removed = 0
    for name in (INDEX_NAME, INDEX_NAME + ".part", INDEX_STAMP_NAME,
                 "Index_Lidar_GPKG.zip", "Index_Lidar_GPKG.zip.part"):
        p = d / name
        if p.exists():
            p.unlink(missing_ok=True)
            removed += 1
    _index_cache.pop("path", None)
    log(f"Index supprime ({removed} fichier(s)) dans {d}.")
    return removed
_BASE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
TEMPLATE = _BASE / "viewer_template.html"

CLASS_GROUND = (2, 8)
# Classes 0/1 (jamais classe / non classe) hold everything in raw deliveries
# and the vegetation in partially classified projects; noise 7/18 excluded.
CLASS_VEG = (0, 1, 3, 4, 5)
CLASS_BUILDING = (6,)
CLASS_WATER = (9,)

TIN_TARGET_VERTS = 130_000
CAP_GROUND_PTS = 200_000
CAP_VEG = 300_000
CAP_BUILDING = 150_000
CAP_WATER = 50_000


def log_default(msg):
    print(msg, flush=True)


def _aoi_bbox(lat, lon, radius_m):
    dlat = radius_m / 111_320.0
    dlon = radius_m / (111_320.0 * math.cos(math.radians(lat)))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def _aoi_geom(lat, lon, radius_m, aoi=None):
    """Shapely geometry of the AOI in lon/lat (polygon if given, else circle)."""
    from shapely.geometry import Polygon

    if aoi and len(aoi) >= 3:
        return Polygon([(p[1], p[0]) for p in aoi])
    dlat = radius_m / 111_320.0
    dlon = radius_m / (111_320.0 * math.cos(math.radians(lat)))
    ring = []
    for i in range(48):
        a = 2 * math.pi * i / 48
        ring.append((lon + dlon * math.cos(a), lat + dlat * math.sin(a)))
    return Polygon(ring)


def list_tiles(lat, lon, radius_m, aoi=None, project=None, log=log_default,
               progress=None):
    """Tile footprints intersecting the AOI, for drawing limits on the map.
    Returns list of dicts: nom, type, classifie, projet, ring [(lat, lon), ...]."""
    import geopandas as gpd

    gdf = gpd.read_file(ensure_index(log, progress=progress), layer=INDEX_LAYER,
                        bbox=_aoi_bbox(lat, lon, radius_m), engine="pyogrio")
    if gdf.empty:
        return []
    if project:
        gdf = gdf[gdf["PROJET"].astype(str) == str(project)]
    geom = _aoi_geom(lat, lon, radius_m, aoi)
    gdf = gdf[gdf.geometry.intersects(geom)]
    out = []
    for _, row in gdf.drop_duplicates(subset="NOM_TUILE").iterrows():
        g = row.geometry
        polys = g.geoms if g.geom_type == "MultiPolygon" else [g]
        for p in polys:
            out.append({
                "nom": str(row["NOM_TUILE"]),
                "type": str(row["TYPE_DONNEES"]),
                "classifie": "classifi" in str(row["TYPE_DONNEES"]).lower(),
                "projet": str(row["PROJET"]),
                "ring": [(c[1], c[0]) for c in p.exterior.coords],
            })
    return out


def list_datasets(lat, lon, radius_m, log=log_default, progress=None):
    """List LiDAR projects available at this location (all epochs), newest first."""
    import geopandas as gpd

    gdf = gpd.read_file(ensure_index(log, progress=progress), layer=INDEX_LAYER,
                        bbox=_aoi_bbox(lat, lon, radius_m), engine="pyogrio")
    out = []
    if gdf.empty:
        return out
    for proj, grp in gdf.groupby("PROJET"):
        types = sorted({str(t).strip() for t in grp["TYPE_DONNEES"].dropna()})
        dates = sorted({d for v in grp["DATES_ACQUISITION"].dropna()
                        for d in str(v).split(",")})
        cls = sorted({c.strip() for v in grp["CLASSIFICATION"].dropna()
                      for c in str(v).split(",") if c.strip()},
                     key=lambda s: int(s) if s.isdigit() else 99)
        out.append({
            "projet": str(proj),
            "types": types,
            "densite": ", ".join(sorted({str(d).strip() for d in grp["DENSITE"].dropna()})),
            "annees": ", ".join(sorted({d[:4] for d in dates})),
            "classes": ", ".join(cls),
            "classifie": any("classifi" in t.lower() for t in types),
            "n_tuiles": int(grp["NOM_TUILE"].nunique()),
        })
    out.sort(key=lambda d: d["annees"], reverse=True)
    return out


def query_tiles(lat, lon, radius_m, log=log_default, project=None, aoi=None,
                progress=None):
    """Return index rows intersecting the AOI. If project is given, use that
    dataset (classified variant preferred); otherwise most-recent classified."""
    import geopandas as gpd

    bbox = _aoi_bbox(lat, lon, radius_m)
    log(f"Requete de l'index MERN (bbox {bbox[0]:.4f},{bbox[1]:.4f} -> {bbox[2]:.4f},{bbox[3]:.4f})...")
    gdf = gpd.read_file(ensure_index(log, progress=progress), layer=INDEX_LAYER,
                        bbox=bbox, engine="pyogrio")
    if gdf.empty:
        raise RuntimeError("Aucune tuile LiDAR dans l'index pour cette zone.")

    # keep only tiles the AOI really touches (the bbox is larger than the AOI)
    n_bbox = len(gdf)
    gdf = gdf[gdf.geometry.intersects(_aoi_geom(lat, lon, radius_m, aoi))]
    if gdf.empty:
        raise RuntimeError("Aucune tuile ne recoupe la zone demandee.")
    if len(gdf) < n_bbox:
        log(f"Filtre AOI: {n_bbox} -> {len(gdf)} tuile(s) (tuiles hors zone ecartees).")

    if project:
        gdf = gdf[gdf["PROJET"].astype(str) == str(project)]
        if gdf.empty:
            raise RuntimeError(f"Aucune tuile du projet '{project}' dans cette zone.")
        log(f"Jeu de donnees choisi: {project}")
    else:
        recent = gdf[gdf["PLUS_RECENTE"].astype(str).str.strip().str.lower() == "oui"]
        if not recent.empty:
            gdf = recent
    classified = gdf[gdf["TYPE_DONNEES"].astype(str).str.contains("classifi", case=False, na=False)]
    if not classified.empty:
        gdf = classified
    elif project:
        log("ATTENTION: pas de tuiles classifiees dans ce projet, donnees disponibles utilisees.")
    else:
        raise RuntimeError("Aucune donnee classifiee dans cette zone "
                           "(les donnees brutes ne sont pas offertes).")
    gdf = gdf.drop_duplicates(subset="NOM_TUILE")
    log(f"{len(gdf)} tuile(s) retenue(s): " + ", ".join(gdf["NOM_TUILE"].astype(str).tolist()))
    return gdf


def _safe_tile_name(url, row):
    """Filename for a cached tile, derived from the URL but never able to
    escape the cache directory (the index is remote data, not a trusted path)."""
    raw = url.rsplit("/", 1)[-1].split("?", 1)[0]
    name = Path(raw).name.strip()
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    safe = safe.lstrip(".")[:120]          # pas de nom cache ni de ".."
    if not safe:
        safe = f"{row['NOM_TUILE']}.laz"
    return safe


def _expected_tile_bytes(row):
    try:
        return float(row.get("TAILLE_MO", 0) or 0) * 1e6
    except (TypeError, ValueError):
        return 0.0


def _cached_tile_ok(dest, expected_bytes):
    """A cached tile counts as complete only if its size is plausible.

    Previously any non-empty file was accepted, so a truncated download stayed
    in the cache forever and every later run reused the broken LAZ.
    """
    try:
        size = dest.stat().st_size
    except OSError:
        return False
    if size == 0:
        return False
    if expected_bytes and size < expected_bytes * (1.0 - SIZE_TOLERANCE):
        return False
    return True


def download_tiles(gdf, cache_dir, log=log_default, progress=None):
    """Download the AOI's LAZ tiles into `cache_dir`, reusing complete ones.

    progress: callable(fraction 0..1) reporting bytes received across tiles.
    Each tile is fetched atomically and retried on transient failures; a tile
    that still fails is reported and skipped rather than sinking the batch.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed

    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # Restes d'une execution interrompue : ils ne servent a rien et occupent
    # le disque (les telechargements ne reprennent pas en cours de route).
    for stale in cache_dir.glob("*.part"):
        stale.unlink(missing_ok=True)

    rows = [row for _, row in gdf.iterrows()]
    total_bytes = sum(_expected_tile_bytes(r) for r in rows)
    got = {"n": 0.0}
    lock = threading.Lock()

    def bump(n):
        if progress and total_bytes > 0:
            with lock:
                got["n"] += n
                progress(min(got["n"] / total_bytes, 1.0))

    def fetch(row):
        url = str(row["TELECHARGEMENT_TUILE"]).strip()
        name = _safe_tile_name(url, row)
        dest = cache_dir / name
        size_b = _expected_tile_bytes(row)

        if dest.exists():
            if _cached_tile_ok(dest, size_b):
                log(f"Cache: {name} deja telecharge.")
                bump(size_b)
                return dest, row
            log(f"Cache: {name} incomplet ({dest.stat().st_size / 1e6:.1f} Mo pour "
                f"~{size_b / 1e6:.1f} Mo attendus) — retelechargement.")
            dest.unlink(missing_ok=True)

        last_err = None
        for attempt in range(1, DOWNLOAD_RETRIES + 1):
            before = got["n"]
            try:
                log(f"Telechargement {name} (~{row.get('TAILLE_MO', '?')} Mo)"
                    + (f" [essai {attempt}/{DOWNLOAD_RETRIES}]" if attempt > 1 else "")
                    + "...")
                t0 = time.time()
                written = _download_to(url, dest, log, timeout=300,
                                       expected_bytes=size_b or None,
                                       progress=None)
                bump(written)
                log(f"  {name} termine en {time.time() - t0:.0f}s")
                return dest, row
            except Exception as e:
                last_err = e
                # ne pas compter deux fois les octets d'un essai avorte
                with lock:
                    got["n"] = before
                if attempt < DOWNLOAD_RETRIES:
                    wait = DOWNLOAD_BACKOFF_S * attempt
                    log(f"  {name} echoue ({e}) — nouvelle tentative dans {wait:.0f}s")
                    time.sleep(wait)
        log(f"ERREUR: {name} abandonne apres {DOWNLOAD_RETRIES} tentatives ({last_err}).")
        return None

    out = []
    failed = 0
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(rows)))) as ex:
        futs = [ex.submit(fetch, r) for r in rows]
        for fut in as_completed(futs):
            res = fut.result()
            if res is None:
                failed += 1
            else:
                out.append(res)
    if not out:
        raise RuntimeError(
            f"Aucune tuile n'a pu etre telechargee ({failed} echec(s)). "
            "Verifiez la connexion reseau ou la disponibilite du service MERN.")
    if failed:
        log(f"ATTENTION: {failed} tuile(s) manquante(s) — la zone sera incomplete.")
    return out


def cache_size_bytes(cache_dir):
    """Total size of the downloaded LAZ tile cache."""
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir():
        return 0
    return sum(p.stat().st_size for p in cache_dir.rglob("*") if p.is_file())


def clear_tile_cache(cache_dir, log=log_default, keep_bytes=0):
    """Delete cached tiles, oldest first, until the cache fits in keep_bytes.

    keep_bytes=0 empties it. Returns the number of bytes reclaimed.
    """
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir():
        return 0
    files = sorted((p for p in cache_dir.glob("*.laz") if p.is_file()),
                   key=lambda p: p.stat().st_mtime)
    total = cache_size_bytes(cache_dir)
    freed = 0
    for p in files:
        if total - freed <= keep_bytes:
            break
        size = p.stat().st_size
        p.unlink(missing_ok=True)
        freed += size
    log(f"Cache des tuiles: {freed / 1e6:.0f} Mo liberes, "
        f"{(total - freed) / 1e6:.0f} Mo conserves.")
    return freed


def _extract_tile_worker(job):
    """Runs in a separate process: decode one LAZ tile with the multi-core
    LazrsParallel backend, clip to the AOI, split by class."""
    import laspy
    from pyproj import Transformer

    path = Path(job["path"])
    epsg, ref_epsg = job["epsg"], job["ref_epsg"]
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    cx, cy = tr.transform(job["lon"], job["lat"])
    r2 = float(job["radius_m"]) ** 2
    poly_proj = pb = None
    if job["poly_wgs"] is not None:
        from shapely.geometry import Polygon
        px, py = tr.transform([p[1] for p in job["poly_wgs"]],
                              [p[0] for p in job["poly_wgs"]])
        poly_proj = Polygon(zip(px, py))
        pb = poly_proj.bounds

    try:
        backend = laspy.LazBackend.LazrsParallel
        src = laspy.open(path, laz_backend=backend)
    except Exception:
        src = laspy.open(path)

    wanted = list(job["wanted"])
    buckets = {"ground": [], "veg": [], "building": [], "water": []}
    kept = 0
    with src as f:
        for pts in f.chunk_iterator(5_000_000):
            x = np.asarray(pts.x)
            y = np.asarray(pts.y)
            if poly_proj is not None:
                m = (x >= pb[0]) & (x <= pb[2]) & (y >= pb[1]) & (y <= pb[3])
                if m.any():
                    from shapely import contains_xy
                    sub = np.flatnonzero(m)
                    m[sub[~contains_xy(poly_proj, x[sub], y[sub])]] = False
            else:
                m = ((x - cx) ** 2 + (y - cy) ** 2) <= r2
            if not m.any():
                continue
            cls = np.asarray(pts.classification)[m]
            keep = np.isin(cls, wanted)
            if not keep.any():
                continue
            x = x[m][keep]
            y = y[m][keep]
            z = np.asarray(pts.z)[m][keep]
            inten = np.asarray(pts.intensity)[m][keep].astype(np.float64)
            nret = np.asarray(pts.number_of_returns)[m][keep].astype(np.float64)
            cls = cls[keep]
            if epsg != ref_epsg:
                rp = Transformer.from_crs(f"EPSG:{epsg}", f"EPSG:{ref_epsg}", always_xy=True)
                x, y = rp.transform(x, y)
            for name, codes in (("ground", CLASS_GROUND), ("veg", CLASS_VEG),
                                ("building", CLASS_BUILDING), ("water", CLASS_WATER)):
                sel = np.isin(cls, list(codes))
                if sel.any():
                    buckets[name].append(np.column_stack(
                        (x[sel], y[sel], z[sel], inten[sel], nret[sel])))
            kept += int(keep.sum())
    out = {k: np.vstack(v) for k, v in buckets.items() if v}
    return path.name, kept, out


def extract_points(tile_paths, lat, lon, radius_m, log=log_default, poly_wgs=None,
                   wanted_override=None):
    """Clip each tile to the AOI (circle, or polygon if poly_wgs is a list of
    (lat, lon) vertices), split by class. Multi-core: one process per tile,
    each decoding LAZ with the parallel lazrs backend."""
    import os
    from concurrent.futures import ProcessPoolExecutor, as_completed

    ref_epsg = int(str(tile_paths[0][1]["CODE_EPSG"]).strip())
    wanted = sorted(wanted_override) if wanted_override else sorted(
        set(CLASS_GROUND) | set(CLASS_VEG) | set(CLASS_BUILDING) | set(CLASS_WATER))
    jobs = [{
        "path": str(path), "epsg": int(str(row["CODE_EPSG"]).strip()),
        "ref_epsg": ref_epsg, "lat": lat, "lon": lon, "radius_m": radius_m,
        "poly_wgs": poly_wgs, "wanted": wanted,
    } for path, row in tile_paths]

    cores = os.cpu_count() or 4
    workers = min(len(jobs), max(1, cores - 1))
    log(f"Extraction de {len(jobs)} tuile(s) sur {workers} processus "
        f"(decodage LAZ multi-coeurs)...")
    t0 = time.time()
    buckets = {"ground": [], "veg": [], "building": [], "water": []}
    if len(jobs) == 1:
        results = [_extract_tile_worker(jobs[0])]
    else:
        results = []
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_extract_tile_worker, j) for j in jobs]
            for fut in as_completed(futs):
                results.append(fut.result())
    for name, kept, out in results:
        log(f"  {name}: {kept:,} points dans la zone")
        for k, v in out.items():
            buckets[k].append(v)
    log(f"Extraction terminee en {time.time() - t0:.1f}s")

    out = {k: (np.vstack(v) if v else np.empty((0, 5))) for k, v in buckets.items()}
    if sum(len(v) for v in out.values()) == 0:
        raise RuntimeError("Aucun point dans la zone demandee (zone hors couverture ?).")
    log("Points par classe: " + ", ".join(f"{k}={len(v):,}" for k, v in out.items()))
    return out, ref_epsg


THIN_START_CELL = 0.4


def thin_lowest(pts, target):
    """Grid-thin keeping lowest Z per cell, growing the cell until <= target.

    Always returns (kept_points, cell_size_m) so callers never have to guess
    which shape came back.
    """
    cell = THIN_START_CELL
    if len(pts) <= target:
        return pts, cell
    sel = None
    for _ in range(20):
        ix = np.floor(pts[:, 0] / cell).astype(np.int64)
        iy = np.floor(pts[:, 1] / cell).astype(np.int64)
        key = ix * 10_000_019 + iy
        order = np.lexsort((pts[:, 2], key))
        ks = key[order]
        first = np.ones(len(ks), dtype=bool)
        first[1:] = ks[1:] != ks[:-1]
        sel = order[first]
        if len(sel) <= target:
            return pts[sel], cell
        cell *= 1.4
    # 20 doublings were not enough: return the coarsest result with the cell
    # size that actually produced it.
    return pts[sel], cell / 1.4


def subsample(pts, cap):
    if len(pts) <= cap:
        return pts
    idx = np.random.default_rng(42).choice(len(pts), cap, replace=False)
    return pts[idx]


def build_tin(ground, log=log_default, target=None):
    """target=0 -> integral TIN over every ground point (no thinning)."""
    from scipy.spatial import Delaunay

    if target == 0:
        # dedupe on a 1 cm grid only (Qhull cannot take coincident XY)
        key = (np.round(ground[:, 0] / 0.01).astype(np.int64) * 100_000_003
               + np.round(ground[:, 1] / 0.01).astype(np.int64))
        order = np.lexsort((ground[:, 2], key))
        ks = key[order]
        first = np.ones(len(ks), dtype=bool)
        first[1:] = ks[1:] != ks[:-1]
        verts = ground[order[first]]
        dropped = len(ground) - len(verts)
        area = max((verts[:, 0].max() - verts[:, 0].min())
                   * (verts[:, 1].max() - verts[:, 1].min()), 1.0)
        cell = float(np.clip(math.sqrt(area / max(len(verts), 1)), 0.05, 2.0))
        log(f"TIN integral: {len(verts):,} points sol conserves"
            + (f" ({dropped:,} doublons XY retires)" if dropped else "")
            + f", espacement ~{cell:.2f} m")
    else:
        verts, cell = thin_lowest(ground, target or TIN_TARGET_VERTS)
    log(f"TIN: {len(verts):,} sommets sur {len(ground):,} points sol "
        f"(maille {cell:.2f} m), triangulation...")
    # Qhull fusionne des points si on lui donne des coordonnees MTM brutes
    # (X~250 000, Y~5 200 000) : on triangule dans un repere local.
    p = verts[:, :2] - verts[:, :2].mean(axis=0)
    tri = Delaunay(p)
    simplices = tri.simplices
    a, b, c = p[simplices[:, 0]], p[simplices[:, 1]], p[simplices[:, 2]]
    emax = np.maximum(np.maximum(((a - b) ** 2).sum(1), ((b - c) ** 2).sum(1)), ((c - a) ** 2).sum(1))
    limit = max(6.0 * cell, 8.0)
    keep = emax <= limit ** 2
    simplices = simplices[keep]
    log(f"TIN: {len(simplices):,} triangles apres filtrage des aretes > {limit:.0f} m")
    return verts, simplices


CADASTRE_URL = ("https://geo.environnement.gouv.qc.ca/donnees/rest/services/"
                "Reference/Cadastre_allege/MapServer/0/query")


def fetch_lots(lat, lon, radius_m, log=log_default):
    """Query the public Cadastre du Quebec service for lot polygons in the AOI.
    Returns list of (no_lot, ring) with ring = [[lon, lat], ...]."""
    bbox = _aoi_bbox(lat, lon, radius_m + 20)
    params = {
        "geometry": f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]}",
        "geometryType": "esriGeometryEnvelope", "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects", "outFields": "NO_LOT",
        "outSR": "4326", "f": "json", "where": "1=1",
    }
    r = requests.get(CADASTRE_URL, params=params, timeout=60)
    r.raise_for_status()
    d = r.json()
    if d.get("exceededTransferLimit"):
        log("Cadastre: limite de transfert atteinte, lots possiblement incomplets.")
    rings = []
    for f in d.get("features", []):
        no = str(f.get("attributes", {}).get("NO_LOT", "")).strip()
        for ring in f.get("geometry", {}).get("rings", []):
            rings.append((no, ring))
    log(f"Cadastre: {len({r0[0] for r0 in rings})} lot(s) recu(s) du service MERN.")
    return rings


def fetch_ortho(lat, lon, radius_m, cache_dir, log=log_default):
    """Download and mosaic aerial imagery tiles (Esri World Imagery) covering
    the AOI. Returns (PIL image, mercator bounds) or (None, None)."""
    import math as m
    from PIL import Image

    R = 6378137.0

    def merc(lat_, lon_):
        return (m.radians(lon_) * R, m.log(m.tan(m.pi / 4 + m.radians(lat_) / 2)) * R)

    dlat = radius_m * 1.08 / 111_320.0
    dlon = dlat / m.cos(m.radians(lat))
    mx0, my0 = merc(lat - dlat, lon - dlon)
    mx1, my1 = merc(lat + dlat, lon + dlon)
    origin = m.pi * R
    cache = cache_dir / "ortho"
    cache.mkdir(parents=True, exist_ok=True)

    def usable(fp):
        # Esri returns a near-uniform "Map Data Not Available Yet" tile with
        # HTTP 200 where a zoom level does not exist — detect it by variance.
        try:
            a = np.asarray(Image.open(fp).convert("L"), dtype=np.float32)
            return float(a.std()) > 6.0
        except Exception:
            return False

    for zoom in (19, 18, 17, 16, 15):
        try:
            size = 2 * m.pi * R / (256 * 2 ** zoom)
            tx0 = int((mx0 + origin) / (256 * size))
            tx1 = int((mx1 + origin) / (256 * size))
            ty0 = int((origin - my1) / (256 * size))
            ty1 = int((origin - my0) / (256 * size))
            nxt, nyt = tx1 - tx0 + 1, ty1 - ty0 + 1
            if nxt * nyt > 80:
                continue
            img = Image.new("RGB", (256 * nxt, 256 * nyt))
            bad = 0
            for ty in range(ty0, ty1 + 1):
                for tx in range(tx0, tx1 + 1):
                    fp = cache / f"esri_{zoom}_{ty}_{tx}.jpg"
                    if not fp.exists():
                        url = (f"https://server.arcgisonline.com/ArcGIS/rest/services/"
                               f"World_Imagery/MapServer/tile/{zoom}/{ty}/{tx}")
                        r = requests.get(url, timeout=30)
                        r.raise_for_status()
                        fp.write_bytes(r.content)
                    if not usable(fp):
                        bad += 1
                    img.paste(Image.open(fp), ((tx - tx0) * 256, (ty - ty0) * 256))
            if bad > 0.2 * nxt * nyt:
                raise RuntimeError(f"{bad}/{nxt * nyt} tuiles vides")
            bounds = (-origin + tx0 * 256 * size, origin - (ty1 + 1) * 256 * size,
                      -origin + (tx1 + 1) * 256 * size, origin - ty0 * 256 * size)
            log(f"Orthophoto: Esri World Imagery z{zoom}, {nxt}x{nyt} tuiles "
                f"({size:.2f} m/px)")
            return img, bounds
        except Exception as e:
            log(f"Ortho z{zoom} indisponible ({e}), zoom inferieur...")
    return None, None


def q16(arr, lo, span):
    span = np.where(span == 0, 1, span)
    q = np.clip((arr - lo) / span, 0, 1) * 65535.0
    return q.astype("<u2")


def encode_payload(tin_verts, tin_tris, classes, center_xy, log=log_default,
                   lod2_data=None, hags=None):
    all_pts = [tin_verts] + [v[:, :3] for v in classes.values() if len(v)]
    if lod2_data is not None:
        all_pts.append(lod2_data["verts"])
    stack = np.vstack(all_pts)
    lo = stack.min(axis=0)
    hi = stack.max(axis=0)
    span = hi - lo

    def enc_pts(pts):
        if len(pts) == 0:
            return None
        return base64.b64encode(q16(pts[:, :3], lo, span).tobytes()).decode("ascii")

    payload = {
        "lo": [float(v) for v in lo],
        "span": [float(max(s, 1e-6)) for s in span],
        "center": [float(center_xy[0]), float(center_xy[1])],
        "tin": {
            "pos": enc_pts(tin_verts),
            "nverts": int(len(tin_verts)),
            "idx": base64.b64encode(tin_tris.astype("<u4").tobytes()).decode("ascii"),
            "ntris": int(len(tin_tris)),
        },
        "classes": {},
    }
    for k, v in classes.items():
        ent = {"pos": enc_pts(v), "n": int(len(v))}
        if hags and k in hags and len(v):
            h = np.asarray(hags[k])
            hm = float(max(h.max(), 0.01))
            q = np.clip(h / hm, 0, 1) * 65535.0
            ent["hag"] = base64.b64encode(q.astype("<u2").tobytes()).decode("ascii")
            ent["hagMax"] = hm
        if len(v) and v.shape[1] >= 4:
            it = v[:, 3]
            imax = float(max(np.percentile(it, 98), 1.0))
            qi = np.clip(it / imax, 0, 1) * 65535.0
            ent["inten"] = base64.b64encode(qi.astype("<u2").tobytes()).decode("ascii")
            ent["intenMax"] = imax
        payload["classes"][k] = ent
    if lod2_data is not None:
        payload["lod2"] = {
            "pos": enc_pts(lod2_data["verts"]),
            "roofIdx": base64.b64encode(lod2_data["roof_tris"].astype("<u4").tobytes()).decode("ascii"),
            "wallIdx": base64.b64encode(lod2_data["wall_tris"].astype("<u4").tobytes()).decode("ascii"),
            "nPlanes": lod2_data["n_planes"],
            "nBuildings": lod2_data["n_buildings"],
        }
    size_mo = sum(len(v) for v in [payload["tin"]["pos"] or "", payload["tin"]["idx"]] +
                  [c["pos"] or "" for c in payload["classes"].values()]) / 1e6
    log(f"Charge utile viewer: {size_mo:.1f} Mo (base64)")
    return payload


THREE_JS = _BASE / "vendor" / "three.min.js"


# Balise <script> distante de Three.js dans le gabarit ; elle DOIT etre
# remplacee par la copie locale, sinon le viewer n'est plus autonome.
_THREE_TAG_RE = re.compile(
    r'<script\s+src="https?://[^"]*three(?:\.min)?\.js"\s*></script>', re.I)


def _js_escape(text):
    """Make a JSON blob safe to embed inside an inline <script> element."""
    return text.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _html_escape(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _substitute(html, placeholder, value, what):
    """Replace a template placeholder, failing loudly if it is not there."""
    if placeholder not in html:
        raise RuntimeError(
            f"Gabarit du viewer invalide : marqueur {what} ({placeholder!r}) introuvable "
            f"dans {TEMPLATE}. Le gabarit et pipeline.py ne sont plus synchronises.")
    return html.replace(placeholder, value)


def write_viewer(payload, meta, out_path, log=log_default):
    """Render the self-contained viewer. Raises if the template no longer
    carries the placeholders or the remote Three.js tag this code expects."""
    html = TEMPLATE.read_text(encoding="utf-8")

    html, n_three = _THREE_TAG_RE.subn(
        lambda _m: "<script>\n" + THREE_JS.read_text(encoding="utf-8") + "\n</script>",
        html, count=1)
    if n_three != 1:
        raise RuntimeError(
            f"Gabarit du viewer invalide : balise <script> Three.js distante introuvable "
            f"dans {TEMPLATE}. Le viewer genere ne serait pas autonome.")

    html = _substitute(html, "/*__PAYLOAD__*/null",
                       _js_escape(json.dumps(payload)), "PAYLOAD")
    html = _substitute(html, "/*__META__*/null",
                       _js_escape(json.dumps(meta, ensure_ascii=False)), "META")
    html = _substitute(html, "__TITLE__", _html_escape(meta["title"]), "TITLE")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    log(f"Viewer ecrit: {out_path} ({out_path.stat().st_size / 1e6:.1f} Mo)")
    return out_path


def borrow_ground(lat, lon, radius_m, out_dir, ref_epsg, log=log_default, aoi=None):
    """Fetch ground points from another epoch when the chosen dataset has none.

    Returns (ground_array_in_ref_epsg, source_label) or (None, None) when no
    other epoch at this location carries a ground class.
    """
    import geopandas as gpd
    from pyproj import Transformer

    log("Aucun point sol dans ce jeu de donnees — recherche du sol dans une autre epoque...")
    g2 = gpd.read_file(ensure_index(log), layer=INDEX_LAYER,
                       bbox=_aoi_bbox(lat, lon, radius_m), engine="pyogrio")
    if g2.empty:
        return None, None
    g2 = g2[g2["TYPE_DONNEES"].astype(str).str.contains("sol|classifi", case=False, na=False)]
    g2 = g2[g2.geometry.intersects(_aoi_geom(lat, lon, radius_m, aoi))]
    recent = g2[g2["PLUS_RECENTE"].astype(str).str.strip().str.lower() == "oui"]
    if not recent.empty:
        g2 = recent
    g2 = g2.drop_duplicates(subset="NOM_TUILE")
    if g2.empty:
        return None, None

    sol_source = ", ".join(sorted({str(p) for p in g2["PROJET"].dropna().astype(str)}))
    log(f"Sol emprunte a: {sol_source}")
    tiles_sol = download_tiles(g2, Path(out_dir) / "cache", log)
    cls_sol, sol_epsg = extract_points(tiles_sol, lat, lon, radius_m, log,
                                       poly_wgs=aoi, wanted_override=set(CLASS_GROUND))
    ground4 = cls_sol["ground"]
    if sol_epsg != ref_epsg and len(ground4):
        rp = Transformer.from_crs(f"EPSG:{sol_epsg}", f"EPSG:{ref_epsg}", always_xy=True)
        gx, gy = rp.transform(ground4[:, 0], ground4[:, 1])
        ground4 = np.column_stack((gx, gy, ground4[:, 2:]))
    return ground4, sol_source


def drape_lots(payload, tin_verts, lat, lon, radius_m, ref_epsg, log=log_default, aoi=None):
    """Query the cadastre and drape lot lines onto the TIN, in place in payload."""
    from scipy.spatial import cKDTree
    from pyproj import Transformer
    from shapely import contains_xy

    try:
        rings = fetch_lots(lat, lon, radius_m, log)
    except Exception as e:
        log(f"Cadastre indisponible ({e}), lignes de lot omises.")
        return
    if not rings:
        return

    gt = cKDTree(tin_verts[:, :2])
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{ref_epsg}", always_xy=True)
    cx0, cy0 = tr.transform(lon, lat)
    clip_poly = None
    if aoi is not None:
        from shapely.geometry import Polygon

        px, py = tr.transform([p[1] for p in aoi], [p[0] for p in aoi])
        clip_poly = Polygon(zip(px, py)).buffer(5.0)

    segs = []
    n_lots = len({r0[0] for r0 in rings})
    for _no, ring in rings:
        xs, ys = tr.transform([p[0] for p in ring], [p[1] for p in ring])
        pr = np.column_stack((xs, ys))
        for i in range(len(pr) - 1):
            a, b = pr[i], pr[i + 1]
            dlen = float(np.hypot(*(b - a)))
            if dlen < 1e-6:
                continue
            nsub = max(1, int(dlen // 2.0))
            for k in range(nsub):
                p0 = a + (b - a) * (k / nsub)
                p1 = a + (b - a) * ((k + 1) / nsub)
                mid = (p0 + p1) / 2
                if clip_poly is not None:
                    if not contains_xy(clip_poly, mid[0], mid[1]):
                        continue
                elif (mid[0] - cx0) ** 2 + (mid[1] - cy0) ** 2 > (radius_m + 3) ** 2:
                    continue
                segs.append((p0, p1))
    if not segs:
        return
    arr = np.array(segs).reshape(-1, 2)
    _, gi = gt.query(arr, k=1)
    pts3 = np.column_stack((arr, tin_verts[gi, 2] + 0.25))
    payload["lots"] = {
        "pos": base64.b64encode(q16(pts3, np.array(payload["lo"]),
                                    np.array(payload["span"])).tobytes()).decode("ascii"),
        "nLots": n_lots,
    }
    log(f"Lignes de lot drapees: {n_lots} lots, {len(segs):,} segments.")


def embed_ortho(payload, tin_verts, lat, lon, radius_m, ref_epsg, cache_dir, log=log_default):
    """Fetch aerial imagery and store it plus per-vertex UVs in payload, in place."""
    from io import BytesIO
    from pyproj import Transformer

    try:
        img, bounds = fetch_ortho(lat, lon, radius_m, cache_dir, log)
        if img is None:
            return
        tr = Transformer.from_crs(f"EPSG:{ref_epsg}", "EPSG:3857", always_xy=True)
        mxs, mys = tr.transform(tin_verts[:, 0], tin_verts[:, 1])
        u = (np.asarray(mxs) - bounds[0]) / (bounds[2] - bounds[0])
        v = (np.asarray(mys) - bounds[1]) / (bounds[3] - bounds[1])
        uvq = (np.clip(np.column_stack((u, v)), 0, 1) * 65535.0).astype("<u2")
        buf = BytesIO()
        img.save(buf, "JPEG", quality=82)
        payload["ortho"] = {
            "img": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
            "uv": base64.b64encode(uvq.tobytes()).decode("ascii"),
        }
        log(f"Orthophoto integree ({len(buf.getvalue()) / 1e6:.1f} Mo JPEG)")
    except Exception as e:
        log(f"Orthophoto ignoree (erreur: {e})")


def generate(lat, lon, radius_m, name, out_dir, log=log_default, project=None, aoi=None,
             detect_bat=True, ortho=True, out_name=None, progress=None,
             tin_detail=None):
    """aoi: optional polygon as list of (lat, lon) vertices; overrides the circle."""
    out_dir = Path(out_dir)
    if aoi is not None and len(aoi) >= 3:
        lats = [p[0] for p in aoi]
        lons = [p[1] for p in aoi]
        lat, lon = sum(lats) / len(lats), sum(lons) / len(lons)
        radius_m = max(
            math.hypot((p[0] - lat) * 111_320.0,
                       (p[1] - lon) * 111_320.0 * math.cos(math.radians(lat)))
            for p in aoi)
        log(f"AOI polygone: {len(aoi)} sommets, centre {lat:.5f},{lon:.5f}, rayon englobant {radius_m:.0f} m")
    else:
        aoi = None
    def prog(f, label=""):
        if progress:
            progress(max(0.0, min(1.0, f)), label)

    prog(0.02, "Index MERN")
    gdf = query_tiles(lat, lon, radius_m, log, project=project, aoi=aoi,
                      progress=lambda f: prog(0.02 + 0.03 * f, "Index MERN"))
    prog(0.05, "Telechargement des tuiles")
    tiles = download_tiles(gdf, out_dir / "cache", log,
                           progress=lambda f: prog(0.05 + 0.40 * f, "Telechargement des tuiles"))
    prog(0.46, "Extraction des points")
    classes, ref_epsg = extract_points(tiles, lat, lon, radius_m, log, poly_wgs=aoi)
    prog(0.60, "Surface du terrain")

    ground4 = classes.pop("ground")
    sol_source = None
    if len(ground4) < 100:
        borrowed, sol_source = borrow_ground(lat, lon, radius_m, out_dir, ref_epsg,
                                             log=log, aoi=aoi)
        if borrowed is not None:
            ground4 = borrowed
    if len(ground4) < 100:
        raise RuntimeError("Trop peu de points sol pour construire un TIN "
                           "(aucune epoque avec classe sol ici).")
    tin_verts, tin_tris = build_tin(ground4[:, :3], log, target=tin_detail)
    prog(0.68, "Batiments")

    # Detection automatique des batiments si la classe 6 est absente (brutes).
    bat_detected = False
    if detect_bat and len(classes["building"]) < 50 and len(classes["veg"]) > 5000:
        try:
            from buildingdetect import detect_buildings
            bm = detect_buildings(classes["veg"], tin_verts, log)
            if bm.any():
                classes["building"] = classes["veg"][bm]
                classes["veg"] = classes["veg"][~bm]
                bat_detected = True
        except Exception as e:
            log(f"Detection batiments ignoree (erreur: {e})")

    # LOD2 v2: segmentation de plans + fusion + partition + drapage au TIN.
    lod2_data = None
    if len(classes["building"]) >= 50:
        try:
            from buildings3d import build_models
            lod2_data = build_models(classes["building"][:, :3], tin_verts, log=log)
        except Exception as e:
            log(f"Modeles 3D ignores (erreur: {e})")

    prog(0.82, "Nuages de points")
    display = {
        "sol": subsample(ground4, CAP_GROUND_PTS),
        "vegetation": subsample(classes["veg"], CAP_VEG),
        "batiments": subsample(classes["building"], CAP_BUILDING),
        "eau": subsample(classes["water"], CAP_WATER),
    }

    from pyproj import Transformer
    tr = Transformer.from_crs("EPSG:4326", f"EPSG:{ref_epsg}", always_xy=True)
    center_xy = tr.transform(lon, lat)

    from scipy.spatial import cKDTree
    gt = cKDTree(tin_verts[:, :2])
    hags = {}
    for k in ("vegetation", "batiments"):
        v = display[k]
        if len(v):
            _, gi = gt.query(v[:, :2], k=1)
            hags[k] = np.maximum(v[:, 2] - tin_verts[gi, 2], 0.0)

    payload = encode_payload(tin_verts, tin_tris, display, center_xy, log,
                             lod2_data=lod2_data, hags=hags)

    prog(0.90, "Cadastre et imagerie")
    drape_lots(payload, tin_verts, lat, lon, radius_m, ref_epsg, log=log, aoi=aoi)
    if ortho:
        embed_ortho(payload, tin_verts, lat, lon, radius_m, ref_epsg,
                    out_dir / "cache", log=log)

    def uniq(col):
        vals = sorted({str(v).strip() for v in gdf[col].dropna().astype(str)})
        return ", ".join(vals)

    meta = {
        "title": name or f"Terrain {lat:.5f}, {lon:.5f}",
        "lat": lat, "lon": lon, "radius": radius_m,
        "dates": uniq("DATES_ACQUISITION"),
        "projet": uniq("PROJET"),
        "licence": uniq("LICENCE"),
        "densite": uniq("DENSITE"),
        "tuiles": ", ".join(gdf["NOM_TUILE"].astype(str)),
        "epsg": ref_epsg,
        "npts": {k: int(len(v)) for k, v in display.items()},
        "ntris": int(len(tin_tris)),
        "bat_detect": bat_detected,
        "sol_epoque": sol_source,
    }
    prog(0.97, "Ecriture du viewer")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (name or "terrain"))[:40]
    out_path = out_dir / (out_name or f"viewer_{safe}_{int(time.time())}.html")
    res = write_viewer(payload, meta, out_path, log)
    prog(1.0, "Termine")
    return res


def generate_epochs(lat, lon, radius_m, name, out_dir, log=log_default, aoi=None,
                    detect_bat=True, ortho=True, max_epochs=3, progress=None):
    """Generate one viewer per available LiDAR epoch at this location and link
    them together with a date selector in the HTML. Returns list of paths,
    newest epoch first."""
    ds = list_datasets(lat, lon, radius_m)
    chosen = [d for d in ds if d["classifie"]][:max_epochs]
    if not chosen:
        raise RuntimeError("Aucune donnee classifiee dans cette zone.")
    if len(chosen) <= 1:
        log("Une seule epoque disponible ici.")
        return [generate(lat, lon, radius_m, name, out_dir, log, aoi=aoi,
                         detect_bat=detect_bat, ortho=ortho, progress=progress)]
    stamp = int(time.time())
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in (name or "terrain"))[:40]
    entries = []
    for i_ep, d in enumerate(chosen):
        year = (d["annees"].split(",")[-1].strip() or "x")
        fname = f"viewer_{safe}_{stamp}_{year}.html"
        log(f"=== Epoque {year} — {d['projet']} ===")
        base_f, span_f = i_ep / len(chosen), 1.0 / len(chosen)
        sub_prog = (lambda f, lbl, b=base_f, s=span_f, y=year:
                    progress(b + s * f, f"{y} — {lbl}")) if progress else None
        try:
            p = generate(lat, lon, radius_m, f"{name} ({year})", out_dir, log,
                         project=d["projet"], aoi=aoi, detect_bat=detect_bat,
                         ortho=ortho, out_name=fname, progress=sub_prog)
            entries.append({"label": f"{year} — {d['densite']}", "file": fname, "path": p})
        except Exception as e:
            log(f"Epoque {year} echouee: {e}")
    if not entries:
        raise RuntimeError("Aucune epoque n'a pu etre generee.")
    ep_json = _js_escape(json.dumps([{"label": e["label"], "file": e["file"]}
                                     for e in entries], ensure_ascii=False))
    for e in entries:
        txt = Path(e["path"]).read_text(encoding="utf-8")
        if "/*__EPOCHS__*/null" not in txt:
            raise RuntimeError(f"Marqueur EPOCHS introuvable dans {e['path']} : "
                               "le selecteur d'epoques ne peut pas etre insere.")
        Path(e["path"]).write_text(txt.replace("/*__EPOCHS__*/null", ep_json, 1),
                                   encoding="utf-8")
    log(f"{len(entries)} epoques generees et reliees.")
    return [e["path"] for e in entries]


def main():
    ap = argparse.ArgumentParser(description="Genere un viewer 3D de terrain depuis les donnees LiDAR MERN")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--radius", type=float, default=150.0)
    ap.add_argument("--name", default="")
    ap.add_argument("--out", default=str(Path(__file__).parent / "out"))
    ap.add_argument("--project", default=None, help="nom exact du PROJET MERN a utiliser")
    ap.add_argument("--no-detect", action="store_true", help="pas de detection auto des batiments")
    ap.add_argument("--no-ortho", action="store_true", help="pas d'orthophoto drapee")
    ap.add_argument("--epochs", type=int, default=1, help="nombre d'epoques a generer (relie dans le HTML)")
    ap.add_argument("--open", action="store_true", help="ouvrir le viewer dans le navigateur")
    ap.add_argument("--cache-info", action="store_true",
                    help="afficher l'etat de l'index et du cache de tuiles, puis quitter")
    ap.add_argument("--clear-index", action="store_true",
                    help="supprimer l'index MERN telecharge (il sera repris au prochain lancement)")
    ap.add_argument("--clear-cache", action="store_true",
                    help="vider le cache des tuiles LAZ telechargees")
    args = ap.parse_args()

    cache_dir = Path(args.out) / "cache"
    if args.cache_info:
        idx = index_dir() / INDEX_NAME
        if idx.is_file():
            ok = index_is_valid(idx, index_dir() / INDEX_STAMP_NAME)
            print(f"Index   : {idx} ({idx.stat().st_size / 1e6:.0f} Mo) "
                  f"— {'valide' if ok else 'CORROMPU, sera retelecharge'}")
        else:
            print(f"Index   : absent ({idx})")
        print(f"Tuiles  : {cache_size_bytes(cache_dir) / 1e6:.0f} Mo dans {cache_dir}")
        return
    if args.clear_index:
        clear_index()
    if args.clear_cache:
        clear_tile_cache(cache_dir)
    if args.clear_index or args.clear_cache:
        return

    if args.lat is None or args.lon is None:
        ap.error("--lat et --lon sont requis (ou utilisez --cache-info / "
                 "--clear-index / --clear-cache)")

    if args.epochs > 1:
        paths = generate_epochs(args.lat, args.lon, args.radius, args.name, args.out,
                                detect_bat=not args.no_detect, ortho=not args.no_ortho,
                                max_epochs=args.epochs)
        path = paths[0]
    else:
        path = generate(args.lat, args.lon, args.radius, args.name, args.out, project=args.project,
                        detect_bat=not args.no_detect, ortho=not args.no_ortho)
    if args.open:
        import webbrowser
        webbrowser.open(path.as_uri())
    print(f"RESULT: {path}")


if __name__ == "__main__":
    main()
