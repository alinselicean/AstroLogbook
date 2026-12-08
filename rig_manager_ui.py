import sqlite3
import tkinter as tk
from tkinter import ttk, messagebox
from database import LogbookDatabase
from models import Camera, Optic, Filter, Rig


class RigManagerFrame(ttk.Frame):
    """UI module for managing cameras, optics, filters, and assembling configurable rigs."""

    def __init__(self, parent, db: LogbookDatabase):
        super().__init__(parent, padding=10)
        self.db = db

        # Track currently selected record IDs for edit/update operations
        self.selected_cam_id: int | None = None
        self.selected_opt_id: int | None = None
        self.selected_flt_id: int | None = None
        self.selected_rig_id: int | None = None

        # Lookup maps between display names and database records
        self._cam_map: dict[str, Camera] = {}
        self._opt_map: dict[str, Optic] = {}
        self._flt_map: dict[str, Filter] = {}

        self._build_ui()
        self.refresh_all()

    def _build_ui(self):
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True)

        self.tab_rigs = ttk.Frame(notebook, padding=10)
        self.tab_cameras = ttk.Frame(notebook, padding=10)
        self.tab_optics = ttk.Frame(notebook, padding=10)
        self.tab_filters = ttk.Frame(notebook, padding=10)

        notebook.add(self.tab_rigs, text="Rigs (Setups)")
        notebook.add(self.tab_cameras, text="Cameras")
        notebook.add(self.tab_optics, text="Optics")
        notebook.add(self.tab_filters, text="Filters")

        self._build_rigs_tab()
        self._build_cameras_tab()
        self._build_optics_tab()
        self._build_filters_tab()

    # =========================================================================
    # TAB 1: RIGS (ASSEMBLING & MODIFYING SETUPS)
    # =========================================================================
    def _build_rigs_tab(self):
        form = ttk.LabelFrame(self.tab_rigs, text="Rig Configuration", padding=10)
        form.pack(fill=tk.X, pady=(0, 10))

        self.rig_name_var = tk.StringVar()
        self.rig_cam_var = tk.StringVar()
        self.rig_opt_var = tk.StringVar()
        self.rig_flt_var = tk.StringVar()
        self.rig_notes_var = tk.StringVar()

        ttk.Label(form, text="Rig Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.rig_name_var, width=28).grid(row=0, column=1, padx=(5, 15), pady=4)

        ttk.Label(form, text="Camera:").grid(row=0, column=2, sticky=tk.W, pady=4)
        self.rig_cam_combo = ttk.Combobox(form, textvariable=self.rig_cam_var, state="readonly", width=26)
        self.rig_cam_combo.grid(row=0, column=3, padx=(5, 15), pady=4)

        ttk.Label(form, text="Optic:").grid(row=1, column=0, sticky=tk.W, pady=4)
        self.rig_opt_combo = ttk.Combobox(form, textvariable=self.rig_opt_var, state="readonly", width=26)
        self.rig_opt_combo.grid(row=1, column=1, padx=(5, 15), pady=4)

        ttk.Label(form, text="Mounted Filter:").grid(row=1, column=2, sticky=tk.W, pady=4)
        self.rig_flt_combo = ttk.Combobox(form, textvariable=self.rig_flt_var, state="readonly", width=26)
        self.rig_flt_combo.grid(row=1, column=3, padx=(5, 15), pady=4)

        ttk.Label(form, text="Notes:").grid(row=2, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.rig_notes_var, width=68).grid(
            row=2, column=1, columnspan=3, sticky=tk.EW, padx=(5, 15), pady=4
        )

        btns = ttk.Frame(form)
        btns.grid(row=3, column=0, columnspan=4, sticky=tk.W, pady=(8, 0))
        ttk.Button(btns, text="Save Rig", command=self._save_rig).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="New / Clear", command=self._clear_rig_form).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Delete Selected", command=self._delete_rig).pack(side=tk.LEFT)

        cols = ("id", "name", "camera", "optic", "focal", "filter", "notes")
        self.rig_tree = ttk.Treeview(self.tab_rigs, columns=cols, show="headings", height=10)
        headers = {
            "id": ("ID", 40),
            "name": ("Rig Name", 180),
            "camera": ("Camera", 150),
            "optic": ("Optic", 150),
            "focal": ("Eff. Focal (mm)", 105),
            "filter": ("Current Filter", 130),
            "notes": ("Notes", 220),
        }
        for col, (title, width) in headers.items():
            self.rig_tree.heading(col, text=title)
            self.rig_tree.column(col, width=width, anchor=tk.CENTER if col in ("id", "focal") else tk.W)

        self.rig_tree.pack(fill=tk.BOTH, expand=True)
        self.rig_tree.bind("<<TreeviewSelect>>", self._on_rig_select)

    def _save_rig(self):
        name = self.rig_name_var.get().strip()
        cam = self._cam_map.get(self.rig_cam_var.get())
        opt = self._opt_map.get(self.rig_opt_var.get())
        flt = self._flt_map.get(self.rig_flt_var.get())

        if not name or not cam or not opt:
            messagebox.showwarning("Missing Fields", "Rig Name, Camera, and Optic are required.", parent=self)
            return

        rig = Rig(
            id=self.selected_rig_id,
            name=name,
            camera_id=cam.id,
            optic_id=opt.id,
            filter_id=flt.id if flt else None,
            notes=self.rig_notes_var.get().strip(),
        )
        try:
            self.db.save_rig(rig)
            self._clear_rig_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("Duplicate Name", f"A rig named '{name}' already exists.", parent=self)

    def _on_rig_select(self, _event=None):
        sel = self.rig_tree.selection()
        if not sel:
            return
        vals = self.rig_tree.item(sel[0], "values")
        self.selected_rig_id = int(vals[0])
        self.rig_name_var.set(vals[1])
        self.rig_cam_var.set(vals[2])
        self.rig_opt_var.set(vals[3])
        self.rig_flt_var.set(vals[5] if vals[5] in self._flt_map else "No Filter")
        self.rig_notes_var.set(vals[6])

    def _clear_rig_form(self):
        self.selected_rig_id = None
        self.rig_name_var.set("")
        self.rig_cam_var.set("")
        self.rig_opt_var.set("")
        self.rig_flt_var.set("No Filter")
        self.rig_notes_var.set("")
        self.rig_tree.selection_remove(self.rig_tree.selection())

    def _delete_rig(self):
        if self.selected_rig_id is None:
            return
        if messagebox.askyesno("Confirm Delete", "Delete the selected rig?", parent=self):
            self.db.delete_rig(self.selected_rig_id)
            self._clear_rig_form()
            self.refresh_all()

    # =========================================================================
    # TAB 2: CAMERAS
    # =========================================================================
    def _build_cameras_tab(self):
        form = ttk.LabelFrame(self.tab_cameras, text="Camera Details", padding=10)
        form.pack(fill=tk.X, pady=(0, 10))

        self.cam_name_var = tk.StringVar()
        self.cam_w_var = tk.StringVar()
        self.cam_h_var = tk.StringVar()
        self.cam_px_var = tk.StringVar()
        self.cam_mono_var = tk.BooleanVar(value=False)

        ttk.Label(form, text="Camera Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.cam_name_var, width=26).grid(row=0, column=1, padx=(5, 15), pady=4)

        ttk.Label(form, text="Pixel Size (um):").grid(row=0, column=2, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.cam_px_var, width=12).grid(row=0, column=3, padx=(5, 15), pady=4)

        ttk.Checkbutton(form, text="Monochrome Sensor", variable=self.cam_mono_var).grid(
            row=0, column=4, sticky=tk.W, pady=4
        )

        ttk.Label(form, text="Resolution Width (px):").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.cam_w_var, width=14).grid(row=1, column=1, sticky=tk.W, padx=(5, 15), pady=4)

        ttk.Label(form, text="Resolution Height (px):").grid(row=1, column=2, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.cam_h_var, width=14).grid(row=1, column=3, sticky=tk.W, padx=(5, 15), pady=4)

        btns = ttk.Frame(form)
        btns.grid(row=2, column=0, columnspan=5, sticky=tk.W, pady=(8, 0))
        ttk.Button(btns, text="Save Camera", command=self._save_camera).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="New / Clear", command=self._clear_cam_form).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Delete Selected", command=self._delete_camera).pack(side=tk.LEFT)

        cols = ("id", "name", "width", "height", "pixel", "sensor")
        self.cam_tree = ttk.Treeview(self.tab_cameras, columns=cols, show="headings", height=10)
        for col, title, w in (
            ("id", "ID", 40),
            ("name", "Camera Name", 220),
            ("width", "Width (px)", 100),
            ("height", "Height (px)", 100),
            ("pixel", "Pixel (um)", 100),
            ("sensor", "Type", 100),
        ):
            self.cam_tree.heading(col, text=title)
            self.cam_tree.column(col, width=w, anchor=tk.W if col == "name" else tk.CENTER)

        self.cam_tree.pack(fill=tk.BOTH, expand=True)
        self.cam_tree.bind("<<TreeviewSelect>>", self._on_cam_select)

    def _save_camera(self):
        name = self.cam_name_var.get().strip()
        try:
            w = int(self.cam_w_var.get().strip())
            h = int(self.cam_h_var.get().strip())
            px = float(self.cam_px_var.get().strip())
            if not name or w <= 0 or h <= 0 or px <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Invalid Input", "Provide a valid name and positive numeric dimensions.", parent=self)
            return

        cam = Camera(
            id=self.selected_cam_id,
            name=name,
            sensor_width_px=w,
            sensor_height_px=h,
            pixel_size_um=px,
            is_mono=self.cam_mono_var.get(),
        )
        try:
            self.db.save_camera(cam)
            self._clear_cam_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("Duplicate Name", f"A camera named '{name}' already exists.", parent=self)

    def _on_cam_select(self, _event=None):
        sel = self.cam_tree.selection()
        if not sel:
            return
        vals = self.cam_tree.item(sel[0], "values")
        self.selected_cam_id = int(vals[0])
        self.cam_name_var.set(vals[1])
        self.cam_w_var.set(vals[2])
        self.cam_h_var.set(vals[3])
        self.cam_px_var.set(vals[4])
        self.cam_mono_var.set(vals[5] == "Mono")

    def _clear_cam_form(self):
        self.selected_cam_id = None
        self.cam_name_var.set("")
        self.cam_w_var.set("")
        self.cam_h_var.set("")
        self.cam_px_var.set("")
        self.cam_mono_var.set(False)
        self.cam_tree.selection_remove(self.cam_tree.selection())

    def _delete_camera(self):
        if self.selected_cam_id is None:
            return
        try:
            self.db.delete_camera(self.selected_cam_id)
            self._clear_cam_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("In Use", "Cannot delete this camera because it is assigned to a rig.", parent=self)

    # =========================================================================
    # TAB 3: OPTICS
    # =========================================================================
    def _build_optics_tab(self):
        form = ttk.LabelFrame(self.tab_optics, text="Optic Details", padding=10)
        form.pack(fill=tk.X, pady=(0, 10))

        self.opt_name_var = tk.StringVar()
        self.opt_focal_var = tk.StringVar()
        self.opt_aper_var = tk.StringVar()
        self.opt_red_var = tk.StringVar(value="1.0")

        ttk.Label(form, text="Optic Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.opt_name_var, width=28).grid(row=0, column=1, padx=(5, 15), pady=4)

        ttk.Label(form, text="Native Focal Length (mm):").grid(row=0, column=2, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.opt_focal_var, width=12).grid(row=0, column=3, padx=(5, 15), pady=4)

        ttk.Label(form, text="Aperture (mm):").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.opt_aper_var, width=12).grid(row=1, column=1, sticky=tk.W, padx=(5, 15), pady=4)

        ttk.Label(form, text="Reducer / Barlow Factor:").grid(row=1, column=2, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.opt_red_var, width=12).grid(row=1, column=3, sticky=tk.W, padx=(5, 15), pady=4)

        btns = ttk.Frame(form)
        btns.grid(row=2, column=0, columnspan=4, sticky=tk.W, pady=(8, 0))
        ttk.Button(btns, text="Save Optic", command=self._save_optic).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="New / Clear", command=self._clear_opt_form).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Delete Selected", command=self._delete_optic).pack(side=tk.LEFT)

        cols = ("id", "name", "focal", "aperture", "reducer", "effective")
        self.opt_tree = ttk.Treeview(self.tab_optics, columns=cols, show="headings", height=10)
        for col, title, w in (
            ("id", "ID", 40),
            ("name", "Optic Name", 220),
            ("focal", "Native Focal (mm)", 120),
            ("aperture", "Aperture (mm)", 110),
            ("reducer", "Reducer Factor", 105),
            ("effective", "Effective Focal (mm)", 130),
        ):
            self.opt_tree.heading(col, text=title)
            self.opt_tree.column(col, width=w, anchor=tk.W if col == "name" else tk.CENTER)

        self.opt_tree.pack(fill=tk.BOTH, expand=True)
        self.opt_tree.bind("<<TreeviewSelect>>", self._on_opt_select)

    def _save_optic(self):
        name = self.opt_name_var.get().strip()
        try:
            focal = float(self.opt_focal_var.get().strip())
            aper = float(self.opt_aper_var.get().strip())
            red = float(self.opt_red_var.get().strip() or "1.0")
            if not name or focal <= 0 or aper <= 0 or red <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Invalid Input", "Provide valid positive numbers for focal, aperture, and reducer.", parent=self)
            return

        opt = Optic(
            id=self.selected_opt_id,
            name=name,
            focal_length_mm=focal,
            aperture_mm=aper,
            reducer_factor=red,
        )
        try:
            self.db.save_optic(opt)
            self._clear_opt_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("Duplicate Name", f"An optic named '{name}' already exists.", parent=self)

    def _on_opt_select(self, _event=None):
        sel = self.opt_tree.selection()
        if not sel:
            return
        vals = self.opt_tree.item(sel[0], "values")
        self.selected_opt_id = int(vals[0])
        self.opt_name_var.set(vals[1])
        self.opt_focal_var.set(vals[2])
        self.opt_aper_var.set(vals[3])
        self.opt_red_var.set(vals[4])

    def _clear_opt_form(self):
        self.selected_opt_id = None
        self.opt_name_var.set("")
        self.opt_focal_var.set("")
        self.opt_aper_var.set("")
        self.opt_red_var.set("1.0")
        self.opt_tree.selection_remove(self.opt_tree.selection())

    def _delete_optic(self):
        if self.selected_opt_id is None:
            return
        try:
            self.db.delete_optic(self.selected_opt_id)
            self._clear_opt_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("In Use", "Cannot delete this optic because it is assigned to a rig.", parent=self)

    # =========================================================================
    # TAB 4: FILTERS
    # =========================================================================
    def _build_filters_tab(self):
        form = ttk.LabelFrame(self.tab_filters, text="Filter Details", padding=10)
        form.pack(fill=tk.X, pady=(0, 10))

        self.flt_name_var = tk.StringVar()
        self.flt_band_var = tk.StringVar(value="Broadband")

        ttk.Label(form, text="Filter Name:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.flt_name_var, width=26).grid(row=0, column=1, padx=(5, 15), pady=4)

        ttk.Label(form, text="Band Type:").grid(row=0, column=2, sticky=tk.W, pady=4)
        ttk.Combobox(
            form,
            textvariable=self.flt_band_var,
            values=["Broadband", "Narrowband", "Dual-Band"],
            state="readonly",
            width=18,
        ).grid(row=0, column=3, padx=(5, 15), pady=4)

        btns = ttk.Frame(form)
        btns.grid(row=1, column=0, columnspan=4, sticky=tk.W, pady=(8, 0))
        ttk.Button(btns, text="Save Filter", command=self._save_filter).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="New / Clear", command=self._clear_flt_form).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Delete Selected", command=self._delete_filter).pack(side=tk.LEFT)

        cols = ("id", "name", "band")
        self.flt_tree = ttk.Treeview(self.tab_filters, columns=cols, show="headings", height=10)
        for col, title, w in (
            ("id", "ID", 40),
            ("name", "Filter Name", 220),
            ("band", "Band Type", 150),
        ):
            self.flt_tree.heading(col, text=title)
            self.flt_tree.column(col, width=w, anchor=tk.CENTER if col == "id" else tk.W)

        self.flt_tree.pack(fill=tk.BOTH, expand=True)
        self.flt_tree.bind("<<TreeviewSelect>>", self._on_flt_select)

    def _save_filter(self):
        name = self.flt_name_var.get().strip()
        band = self.flt_band_var.get().strip()
        if not name or not band:
            messagebox.showwarning("Missing Fields", "Filter Name and Band Type are required.", parent=self)
            return

        flt = Filter(id=self.selected_flt_id, name=name, band_type=band)
        try:
            self.db.save_filter(flt)
            self._clear_flt_form()
            self.refresh_all()
        except sqlite3.IntegrityError:
            messagebox.showerror("Duplicate Name", f"A filter named '{name}' already exists.", parent=self)

    def _on_flt_select(self, _event=None):
        sel = self.flt_tree.selection()
        if not sel:
            return
        vals = self.flt_tree.item(sel[0], "values")
        self.selected_flt_id = int(vals[0])
        self.flt_name_var.set(vals[1])
        self.flt_band_var.set(vals[2])

    def _clear_flt_form(self):
        self.selected_flt_id = None
        self.flt_name_var.set("")
        self.flt_band_var.set("Broadband")
        self.flt_tree.selection_remove(self.flt_tree.selection())

    def _delete_filter(self):
        if self.selected_flt_id is None:
            return
        self.db.delete_filter(self.selected_flt_id)
        self._clear_flt_form()
        self.refresh_all()

    # =========================================================================
    # REFRESH ALL TABLES & DROPDOWN LISTS
    # =========================================================================
    def refresh_all(self):
        # 1. Refresh Cameras
        for item in self.cam_tree.get_children():
            self.cam_tree.delete(item)
        cameras = self.db.get_cameras()
        self._cam_map = {c.name: c for c in cameras}
        for c in cameras:
            self.cam_tree.insert(
                "", tk.END, values=(c.id, c.name, c.sensor_width_px, c.sensor_height_px, c.pixel_size_um, "Mono" if c.is_mono else "Color")
            )

        # 2. Refresh Optics
        for item in self.opt_tree.get_children():
            self.opt_tree.delete(item)
        optics = self.db.get_optics()
        self._opt_map = {o.name: o for o in optics}
        for o in optics:
            self.opt_tree.insert(
                "", tk.END, values=(o.id, o.name, o.focal_length_mm, o.aperture_mm, o.reducer_factor, o.effective_focal_length)
            )

        # 3. Refresh Filters
        for item in self.flt_tree.get_children():
            self.flt_tree.delete(item)
        filters = self.db.get_filters()
        self._flt_map = {f.name: f for f in filters}
        for f in filters:
            self.flt_tree.insert("", tk.END, values=(f.id, f.name, f.band_type))

        # 4. Update Rig Comboboxes dynamically
        self.rig_cam_combo["values"] = list(self._cam_map.keys())
        self.rig_opt_combo["values"] = list(self._opt_map.keys())
        self.rig_flt_combo["values"] = ["No Filter"] + list(self._flt_map.keys())
        if not self.rig_flt_var.get():
            self.rig_flt_var.set("No Filter")

        # 5. Refresh Rigs Table
        for item in self.rig_tree.get_children():
            self.rig_tree.delete(item)
        for r in self.db.get_rigs_detailed():
            self.rig_tree.insert(
                "",
                tk.END,
                values=(
                    r["id"],
                    r["name"],
                    r["camera_name"],
                    r["optic_name"],
                    r["effective_focal_mm"],
                    r["filter_name"],
                    r["notes"],
                ),
            )