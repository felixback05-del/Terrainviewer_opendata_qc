# -*- coding: utf-8 -*-
"""
Terrain3D — selection UI.
Polygon-first AOI selection (left-click vertices, right-click to finish),
circle mode as alternative, dataset/epoch chooser with full details,
satellite basemaps. Generates a self-contained 3D viewer and opens it.
"""
import math
import queue
import sys
import threading
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk

import pipeline

try:
    import tkintermapview
    HAS_MAP = True
except ImportError:
    HAS_MAP = False

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).parent
else:
    APP_DIR = Path(__file__).parent
OUT_DIR = APP_DIR / "out"


def _speed_up_map_tiles():
    """tkintermapview opens a new TLS connection per tile and never caches.
    Give it per-thread keep-alive sessions plus a disk cache."""
    import hashlib
    import io
    import threading

    import requests as _rq
    from tkintermapview import map_widget as _mw

    cache = OUT_DIR / "cache" / "basemap"
    cache.mkdir(parents=True, exist_ok=True)
    tls = threading.local()

    class _Resp:
        def __init__(self, raw):
            self.raw = raw

    class _Fetcher:
        @staticmethod
        def get(url, **kw):
            fp = cache / (hashlib.md5(url.encode("utf-8")).hexdigest() + ".tile")
            if fp.exists():
                try:
                    return _Resp(io.BytesIO(fp.read_bytes()))
                except OSError:
                    pass
            s = getattr(tls, "session", None)
            if s is None:
                s = _rq.Session()
                ad = _rq.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4,
                                              max_retries=1)
                s.mount("https://", ad)
                s.mount("http://", ad)
                tls.session = s
            r = s.get(url, timeout=20, headers=kw.get("headers"))
            data = r.content
            if r.status_code == 200 and data:
                try:
                    fp.write_bytes(data)
                except OSError:
                    pass
            return _Resp(io.BytesIO(data))

    _mw.requests = _Fetcher

BASEMAPS = {
    "ESRI Satellite": ("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", 19),
    "Google Satellite": ("https://mt0.google.com/vt/lyrs=s&hl=fr&x={x}&y={y}&z={z}&s=Ga", 21),
    "Google Hybride": ("https://mt0.google.com/vt/lyrs=y&hl=fr&x={x}&y={y}&z={z}&s=Ga", 21),
    "OpenStreetMap": ("https://a.tile.openstreetmap.org/{z}/{x}/{y}.png", 19),
}

AUTO_DATASET = "Auto — plus récent classifié"

BG = "#10151c"
FG = "#e8ecf1"
MUT = "#9fb0c3"
FIELD = "#1b2430"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Terrain3D — Générateur de vue 3D (LiDAR Québec)")
        self.geometry("1420x820")
        self.configure(bg=BG)

        self.center = None
        self.marker = None
        self.circle = None
        self.poly_pts = []
        self.poly_path = None
        self.poly_shape = None
        self.vertex_markers = []
        self.aoi_polygon = None
        self.datasets = []
        self.tile_polys = []
        self.log_q = queue.Queue()
        self.running = False

        left = tk.Frame(self, bg=BG)
        left.pack(side="left", fill="y", padx=12, pady=12)

        tk.Label(left, text="Terrain3D", bg=BG, fg=FG,
                 font=("Segoe UI", 16, "bold")).pack(anchor="w")
        tk.Label(left, text="Clic gauche : ajouter un sommet du polygone.\n"
                            "Clic droit : terminer / options.",
                 bg=BG, fg=MUT, justify="left", font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 10))

        self._label(left, "Fond de carte")
        self.basemap_var = tk.StringVar(value="ESRI Satellite")
        bm = ttk.Combobox(left, textvariable=self.basemap_var, state="readonly",
                          values=list(BASEMAPS.keys()), width=52)
        bm.pack(anchor="w", pady=(2, 8))
        bm.bind("<<ComboboxSelected>>", self._set_basemap)

        self._label(left, "Mode de sélection")
        mrow = tk.Frame(left, bg=BG); mrow.pack(anchor="w", pady=(2, 4))
        self.mode_var = tk.StringVar(value="poly")
        for txt, val in (("Polygone", "poly"), ("Centre + rayon", "circle")):
            tk.Radiobutton(mrow, text=txt, variable=self.mode_var, value=val,
                           command=self._mode_changed, bg=BG, fg=FG, selectcolor=FIELD,
                           activebackground=BG, activeforeground=FG,
                           font=("Segoe UI", 9)).pack(side="left", padx=(0, 10))

        arow = tk.Frame(left, bg=BG); arow.pack(anchor="w", pady=(0, 6))
        self._button(arow, "Terminer polygone", self.finish_poly, side="left")
        self._button(arow, "Effacer", self.clear_aoi, side="left", padx=(6, 0))
        self._button(arow, "Charger...", self.load_aoi_file, side="left", padx=(6, 0))

        self._sublabel(left, "Rayon (m) — mode cercle")
        self.radius_var = tk.IntVar(value=150)
        tk.Scale(left, from_=50, to=500, orient="horizontal", variable=self.radius_var,
                 resolution=10, length=270, bg=BG, fg=FG, highlightthickness=0,
                 troughcolor=FIELD, command=lambda _v: self._draw_circle()).pack(anchor="w", pady=(0, 8))

        self._label(left, "Jeu de données LiDAR")
        self.dataset_var = tk.StringVar(value=AUTO_DATASET)
        self.dataset_cb = ttk.Combobox(left, textvariable=self.dataset_var, state="readonly",
                                       values=[AUTO_DATASET], width=52)
        self.dataset_cb.pack(anchor="w", pady=(2, 2))
        self.dataset_cb.bind("<<ComboboxSelected>>", self._show_dataset_details)

        drow = tk.Frame(left, bg=BG); drow.pack(anchor="w", fill="x", pady=(0, 6))
        self.dataset_lbl = tk.Label(drow, text="", bg=BG, fg=MUT, justify="left",
                                    wraplength=300, font=("Segoe UI", 9))
        self.dataset_lbl.pack(side="left", anchor="n")
        self.limits_btn = tk.Button(drow, text="Limites\ndes tuiles", command=self.toggle_tile_limits,
                                    bg=FIELD, fg=FG, relief="flat", font=("Segoe UI", 9),
                                    padx=8, pady=4, activebackground="#26364a",
                                    activeforeground=FG, cursor="hand2")

        self.detect_var = tk.BooleanVar(value=True)
        self.detect_chk = tk.Checkbutton(
            left, text="Détecter les bâtiments (classe 6 absente)",
            variable=self.detect_var, bg=BG, fg="#f0b74a", selectcolor=FIELD,
            activebackground=BG, activeforeground="#f0b74a", font=("Segoe UI", 9))

        self.ortho_var = tk.BooleanVar(value=True)
        tk.Checkbutton(left, text="Inclure l'orthophoto drapée",
                       variable=self.ortho_var, bg=BG, fg="#c7d2de", selectcolor=FIELD,
                       activebackground=BG, activeforeground="#c7d2de",
                       font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 2))

        self._sublabel(left, "Détail du terrain (sommets du TIN)")
        self.detail_var = tk.StringVar(value="Standard — 130 k")
        ttk.Combobox(left, textvariable=self.detail_var, state="readonly", width=34,
                     values=["Standard — 130 k", "Élevé — 300 k", "Maximum — 600 k",
                             "Intégral — tous les points sol"]).pack(anchor="w", pady=(2, 6))

        self.epochs_var = tk.BooleanVar(value=False)
        tk.Checkbutton(left, text="Générer toutes les époques (sélecteur de date)",
                       variable=self.epochs_var, bg=BG, fg="#c7d2de", selectcolor=FIELD,
                       activebackground=BG, activeforeground="#c7d2de",
                       font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 4))

        self.coord_lbl = tk.Label(left, text="AOI : cliquez sur la carte",
                                  bg=BG, fg="#f0b74a", font=("Segoe UI", 10))
        self.coord_lbl.pack(anchor="w", pady=(0, 8))

        self.btn = tk.Button(left, text="Générer la vue 3D", command=self.on_generate,
                             bg="#1565c0", fg="white", relief="flat",
                             font=("Segoe UI", 11, "bold"), padx=16, pady=8,
                             activebackground="#1e78d8", activeforeground="white", cursor="hand2")
        self.btn.pack(anchor="w", pady=(0, 8))

        self.pbar = ttk.Progressbar(left, mode="determinate", maximum=100, length=340)
        self.pbar.pack(anchor="w", pady=(0, 2))
        self.stage_lbl = tk.Label(left, text="", bg=BG, fg=MUT, font=("Segoe UI", 9))
        self.stage_lbl.pack(anchor="w", pady=(0, 6))

        self._label(left, "Journal")
        self.log = tk.Text(left, width=48, height=11, bg="#0c1117", fg="#9fd49f",
                           relief="flat", font=("Consolas", 9), state="disabled", wrap="word")
        self.log.pack(anchor="w", fill="both", expand=True, pady=(2, 0))

        self.dot_icon = self._make_dot_icon()

        if HAS_MAP:
            try:
                _speed_up_map_tiles()
            except Exception as e:
                print("tile speedup indisponible:", e)
            self.map = tkintermapview.TkinterMapView(self, corner_radius=0)
            self.map.fading_possible = False      # pas d'inertie au relachement
            self.map.pack(side="right", fill="both", expand=True)
            self.map.set_position(46.813, -71.225)
            self.map.set_zoom(13)
            self.map.add_left_click_map_command(self.on_map_click)
            self.map.add_right_click_menu_command("Terminer le polygone",
                                                  self.finish_poly, pass_coords=False)
            self.map.add_right_click_menu_command("Annuler le polygone",
                                                  self.clear_aoi, pass_coords=False)
            self.map.add_right_click_menu_command("Placer le centre ici (mode cercle)",
                                                  self._center_here, pass_coords=True)
            self._set_basemap()
        else:
            frm = tk.Frame(self, bg=FIELD)
            frm.pack(side="right", fill="both", expand=True)
            tk.Label(frm, text="tkintermapview non installé", bg=FIELD, fg=MUT,
                     font=("Segoe UI", 12)).pack(expand=True)

        self.after(120, self._pump_log)

    # --- small widget helpers -------------------------------------------
    def _make_dot_icon(self, size=12):
        try:
            from PIL import Image, ImageDraw, ImageTk
            s = size * 4
            img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            d.ellipse([2, 2, s - 3, s - 3], fill="#f0b74a", outline="#5a4210", width=4)
            return ImageTk.PhotoImage(img.resize((size, size), Image.LANCZOS))
        except Exception:
            return None

    def _label(self, parent, text):
        tk.Label(parent, text=text, bg=BG, fg=FG,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(6, 0))

    def _sublabel(self, parent, text):
        tk.Label(parent, text=text, bg=BG, fg="#c7d2de",
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

    def _effective_radius(self):
        """Radius actually covering the AOI: the polygon's bounding radius when
        one is drawn, otherwise the circle slider."""
        if self.aoi_polygon and self.center:
            lat, lon = self.center
            return max(
                math.hypot((p[0] - lat) * 111_320.0,
                           (p[1] - lon) * 111_320.0 * math.cos(math.radians(lat)))
                for p in self.aoi_polygon)
        return float(self.radius_var.get())

    def _site_name(self):
        proj = self._selected_project()
        if proj:
            return proj
        if self.datasets:
            return self.datasets[0]["projet"]
        if self.center:
            return f"terrain_{self.center[0]:.4f}_{self.center[1]:.4f}"
        return "terrain"

    def _button(self, parent, text, cmd, side=None, padx=0):
        b = tk.Button(parent, text=text, command=cmd, bg=FIELD, fg=FG, relief="flat",
                      font=("Segoe UI", 9), padx=10, pady=4,
                      activebackground="#26364a", activeforeground=FG, cursor="hand2")
        b.pack(side=side, padx=padx) if side else b.pack(anchor="w")
        return b

    def _set_basemap(self, _e=None):
        if not HAS_MAP:
            return
        url, mz = BASEMAPS[self.basemap_var.get()]
        self.map.set_tile_server(url, max_zoom=mz)

    def _mode_changed(self):
        self.clear_aoi()

    # --- AOI ----------------------------------------------------------------
    def on_map_click(self, coords):
        if self.mode_var.get() == "poly":
            if self.aoi_polygon:
                self.clear_aoi()
            self.poly_pts.append((coords[0], coords[1]))
            if self.dot_icon is not None:
                self.vertex_markers.append(self.map.set_marker(
                    coords[0], coords[1], text=None,
                    icon=self.dot_icon, icon_anchor="center"))
            else:
                self.vertex_markers.append(self.map.set_marker(
                    coords[0], coords[1], text=None,
                    marker_color_circle="#f0b74a", marker_color_outside="#7a5a16"))
            if self.poly_path:
                self.poly_path.delete()
                self.poly_path = None
            if len(self.poly_pts) >= 2:
                self.poly_path = self.map.set_path(self.poly_pts, color="#f0b74a", width=2)
            self.coord_lbl.config(
                text=f"Polygone : {len(self.poly_pts)} sommet(s) — clic droit pour terminer")
        else:
            self._center_here(coords)

    def _center_here(self, coords):
        self.mode_var.set("circle")
        self.center = (coords[0], coords[1])
        self.coord_lbl.config(text=f"Centre : {coords[0]:.5f}, {coords[1]:.5f}")
        if self.marker:
            self.marker.delete()
        self.marker = self.map.set_marker(coords[0], coords[1], text="Site")
        self._draw_circle()
        self._refresh_datasets()

    def finish_poly(self):
        if len(self.poly_pts) < 3:
            self._log("Il faut au moins 3 sommets pour terminer le polygone.")
            return
        self._finish_polygon(self.poly_pts)

    def _finish_polygon(self, pts):
        self.aoi_polygon = list(pts)
        self.poly_pts = []
        for m in self.vertex_markers:
            m.delete()
        self.vertex_markers = []
        if self.poly_path:
            self.poly_path.delete()
            self.poly_path = None
        if self.poly_shape:
            self.poly_shape.delete()
        self.poly_shape = self.map.set_polygon(self.aoi_polygon, outline_color="#f0b74a",
                                               fill_color=None, border_width=2)
        lats = [p[0] for p in self.aoi_polygon]
        lons = [p[1] for p in self.aoi_polygon]
        self.center = (sum(lats) / len(lats), sum(lons) / len(lons))
        self.coord_lbl.config(text=f"AOI polygone : {len(self.aoi_polygon)} sommets")
        self._refresh_datasets()

    def clear_aoi(self):
        self.poly_pts = []
        self.aoi_polygon = None
        for m in self.vertex_markers:
            m.delete()
        self.vertex_markers = []
        for attr in ("poly_path", "poly_shape", "circle", "marker"):
            obj = getattr(self, attr)
            if obj:
                obj.delete()
                setattr(self, attr, None)
        self.coord_lbl.config(text="AOI : cliquez sur la carte")

    def load_aoi_file(self):
        path = filedialog.askopenfilename(
            title="Charger une zone d'intérêt",
            filetypes=[("Vecteur", "*.shp *.gpkg *.geojson *.json *.kml"), ("Tous", "*.*")])
        if not path:
            return
        try:
            import geopandas as gpd
            g = gpd.read_file(path).to_crs(4326)
            geom = g.geometry.union_all() if hasattr(g.geometry, "union_all") else g.geometry.unary_union
            if geom.geom_type == "MultiPolygon":
                geom = max(geom.geoms, key=lambda p: p.area)
            pts = [(lat, lon) for lon, lat in geom.exterior.coords[:-1]]
            if len(pts) > 200:
                step = len(pts) // 200 + 1
                pts = pts[::step]
            self.clear_aoi()
            self.mode_var.set("poly")
            self._finish_polygon(pts)
            if HAS_MAP:
                self.map.set_position(self.center[0], self.center[1])
                self.map.set_zoom(15)
            self._log(f"AOI chargée : {Path(path).name} ({len(pts)} sommets)")
        except Exception as e:
            self._log(f"ERREUR chargement AOI : {e}")

    def _draw_circle(self):
        if not (HAS_MAP and self.center) or self.aoi_polygon:
            return
        if self.circle:
            self.circle.delete()
            self.circle = None
        lat, lon = self.center
        r = self.radius_var.get()
        pts = []
        for i in range(36):
            a = 2 * math.pi * i / 36
            dlat = (r * math.cos(a)) / 111_320.0
            dlon = (r * math.sin(a)) / (111_320.0 * math.cos(math.radians(lat)))
            pts.append((lat + dlat, lon + dlon))
        self.circle = self.map.set_polygon(pts, outline_color="#f0b74a",
                                           fill_color=None, border_width=2)

    # --- datasets --------------------------------------------------------------
    def _refresh_datasets(self):
        if not self.center:
            return
        lat, lon = self.center
        radius = self._effective_radius()

        def worker():
            # Au premier lancement, l'index MERN (~159 Mo) se telecharge ici :
            # sans retour visuel l'application parait figee plusieurs minutes.
            def idx_prog(f):
                if not self.running:      # ne pas ecraser la barre d'une generation
                    self.log_q.put(("__prog__", (f, "Index des tuiles LiDAR")))

            try:
                ds = pipeline.list_datasets(lat, lon, radius, log=self._log,
                                            progress=idx_prog)
            except Exception as e:
                self._log(f"ERREUR liste des jeux de données : {e}")
                self.log_q.put(("__idxdone__", None))
                return
            self.log_q.put(("__idxdone__", None))
            n_brut = sum(1 for d in ds if not d["classifie"])
            ds = [d for d in ds if d["classifie"]]
            self.datasets = ds
            values = [AUTO_DATASET]
            for d in ds:
                values.append(f"{d['annees']} — {d['densite']} — {d['projet']}")
            if not ds:
                self._log("Aucune donnée CLASSIFIÉE à cet endroit"
                          + (f" ({n_brut} jeu(x) brut(s) exclus)." if n_brut else "."))
            elif n_brut:
                self._log(f"{n_brut} jeu(x) brut(s) exclus (classifié seulement).")
            self.log_q.put(("__datasets__", values))

        threading.Thread(target=worker, daemon=True).start()

    def _show_dataset_details(self, _e=None):
        sel = self.dataset_var.get()
        if sel == AUTO_DATASET or not self.datasets:
            self.dataset_lbl.config(text="")
            self.detect_chk.pack_forget()
            self.limits_btn.pack_forget()
            return
        try:
            idx = list(self.dataset_cb["values"]).index(sel) - 1
            d = self.datasets[idx]
        except (ValueError, IndexError):
            self.dataset_lbl.config(text="")
            self.detect_chk.pack_forget()
            self.limits_btn.pack_forget()
            return
        self.dataset_lbl.config(
            text=f"{d['projet']}\nAnnées : {d['annees']} — Densité : {d['densite']}\n"
                 f"Types : {' / '.join(d['types'])}\n"
                 f"Classes ASPRS : {d['classes'] or 'n/d'} — {d['n_tuiles']} tuile(s)")
        self.limits_btn.pack(side="right", anchor="n", padx=(8, 0))
        has_bat = "6" in [c.strip() for c in (d["classes"] or "").split(",")]
        if has_bat:
            self.detect_chk.pack_forget()
        else:
            self.detect_chk.pack(anchor="w", pady=(0, 6), before=self.coord_lbl)

    # --- tile limits overlay -------------------------------------------------
    def toggle_tile_limits(self):
        if self.tile_polys:
            for p in self.tile_polys:
                p.delete()
            self.tile_polys = []
            self.limits_btn.config(text="Limites\ndes tuiles")
            return
        if not (HAS_MAP and self.center):
            return
        lat, lon = self.center
        radius = self._effective_radius()
        aoi = list(self.aoi_polygon) if self.aoi_polygon else None
        project = self._selected_project()

        def worker():
            try:
                tiles = pipeline.list_tiles(lat, lon, radius, aoi=aoi, project=project,
                                            log=self._log)
            except Exception as e:
                self._log(f"ERREUR limites des tuiles : {e}")
                return
            self.log_q.put(("__tiles__", tiles))

        self._log("Recherche des tuiles couvrant la zone...")
        threading.Thread(target=worker, daemon=True).start()

    def _draw_tile_limits(self, tiles):
        for p in self.tile_polys:
            p.delete()
        self.tile_polys = []
        n_cl = 0
        n_failed = 0
        last_err = None
        # classifiees en bleu fin ; non classifiees en jaune epais (pas de
        # detection de batiments possible dans ces secteurs)
        for t in sorted(tiles, key=lambda x: x["classifie"], reverse=True):
            classified = t["classifie"]
            n_cl += 1 if classified else 0
            try:
                self.tile_polys.append(self.map.set_polygon(
                    t["ring"],
                    outline_color="#4fc3f7" if classified else "#ffd400",
                    fill_color=None,
                    border_width=2 if classified else 5,
                    name=f"{t['nom']} — {t['type']}"))
            except Exception as e:
                n_failed += 1
                last_err = e
        if n_failed:
            self._log(f"{n_failed} tuile(s) non affichable(s) sur la carte "
                      f"(derniere erreur : {last_err}).")
        if self.tile_polys:
            self.limits_btn.config(text="Masquer\nles limites")
            n_raw = len(tiles) - n_cl
            self._log(f"Limites affichées : {n_cl} classifiée(s) en bleu, "
                      f"{n_raw} non classifiée(s) en jaune épais.")
            if n_raw:
                self._log("Secteurs jaunes : données brutes seulement — "
                          "aucune classification de bâtiments possible.")
        else:
            self._log("Aucune tuile à afficher pour cette zone.")

    def _selected_project(self):
        sel = self.dataset_var.get()
        if sel == AUTO_DATASET:
            return None
        try:
            idx = list(self.dataset_cb["values"]).index(sel) - 1
            return self.datasets[idx]["projet"]
        except (ValueError, IndexError):
            return None

    # --- pipeline ----------------------------------------------------------------
    def on_generate(self):
        if self.running:
            return
        if self.mode_var.get() == "poly" and not self.aoi_polygon and len(self.poly_pts) >= 3:
            self._finish_polygon(self.poly_pts)
        if not self.center:
            self._log("Dessinez d'abord un polygone (ou placez un centre) sur la carte.")
            return
        self.running = True
        self.btn.config(state="disabled", text="Génération en cours...")
        self.pbar.config(value=0)
        self.stage_lbl.config(text="Démarrage...")
        lat, lon = self.center
        args = (lat, lon, self._effective_radius(),
                self._site_name(),
                self._selected_project(),
                list(self.aoi_polygon) if self.aoi_polygon else None,
                bool(self.detect_var.get()), bool(self.ortho_var.get()),
                bool(self.epochs_var.get()),
                {"Standard — 130 k": 130_000, "Élevé — 300 k": 300_000,
                 "Maximum — 600 k": 600_000,
                 "Intégral — tous les points sol": 0}.get(self.detail_var.get(), 130_000))
        threading.Thread(target=self._worker, args=args, daemon=True).start()

    def _worker(self, lat, lon, radius, name, project, aoi, detect_bat, ortho, epochs,
                tin_detail=None):
        def prog(frac, label):
            self.log_q.put(("__prog__", (frac, label)))
        try:
            if epochs:
                paths = pipeline.generate_epochs(lat, lon, radius, name, OUT_DIR,
                                                 log=self._log, aoi=aoi,
                                                 detect_bat=detect_bat, ortho=ortho,
                                                 progress=prog)
                path = paths[0]
            else:
                path = pipeline.generate(lat, lon, radius, name, OUT_DIR,
                                         log=self._log, project=project, aoi=aoi,
                                         detect_bat=detect_bat, ortho=ortho,
                                         progress=prog, tin_detail=tin_detail)
            self._log("Ouverture du viewer dans le navigateur...")
            webbrowser.open(path.as_uri())
            self._log("Terminé.")
        except Exception as e:
            self._log(f"ERREUR : {e}")
            # La trace complete reste dans le journal : sans elle, un echec en
            # cours de traitement est impossible a diagnostiquer a distance.
            self._log(traceback.format_exc().rstrip())
        finally:
            self.log_q.put(("__done__", None))

    # --- logging ---------------------------------------------------------------
    def _log(self, msg):
        self.log_q.put(("msg", str(msg)))

    def _pump_log(self):
        try:
            while True:
                kind, msg = self.log_q.get_nowait()
                if kind == "__done__":
                    self.running = False
                    self.btn.config(state="normal", text="Générer la vue 3D")
                    self.pbar.config(value=0)
                    self.stage_lbl.config(text="")
                elif kind == "__idxdone__":
                    # Fin d'une tache de fond (index/tuiles) : on nettoie
                    # l'indicateur sans toucher a l'etat d'une generation.
                    if not self.running:
                        self.pbar.config(value=0)
                        self.stage_lbl.config(text="")
                elif kind == "__prog__":
                    frac, label = msg
                    self.pbar.config(value=round(frac * 100))
                    self.stage_lbl.config(text=f"{round(frac * 100)}% — {label}")
                elif kind == "__tiles__":
                    self._draw_tile_limits(msg)
                elif kind == "__datasets__":
                    self.dataset_cb["values"] = msg
                    if len(self.datasets) == 1 and len(msg) > 1:
                        self.dataset_var.set(msg[1])
                        self._show_dataset_details()
                    else:
                        if self.dataset_var.get() not in msg:
                            self.dataset_var.set(AUTO_DATASET)
                            self.dataset_lbl.config(text="")
                        any6 = any(
                            "6" in [c.strip() for c in (d["classes"] or "").split(",")]
                            for d in self.datasets)
                        if not any6 and self.datasets:
                            self.detect_chk.pack(anchor="w", pady=(0, 6),
                                                 before=self.coord_lbl)
                        elif self.dataset_var.get() == AUTO_DATASET:
                            self.detect_chk.pack_forget()
                    self._log(f"{len(msg) - 1} jeu(x) de données disponible(s) ici.")
                else:
                    self.log.config(state="normal")
                    self.log.insert("end", msg + "\n")
                    self.log.see("end")
                    self.log.config(state="disabled")
        except queue.Empty:
            pass
        self.after(120, self._pump_log)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    App().mainloop()
