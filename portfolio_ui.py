import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from config import ConfigManager, apply_windows_titlebar_theme, get_theme_palette
from database import LogbookDatabase
from fits_scanner import DetectedSessionDraft, scan_folder_for_new_sessions
from models import CALIB_FLAGS, Session, Target, format_calib_mask

OBJECT_TYPES = [
    "Cluster",
    "Comet",
    "Emission Nebula",
    "Exoplanet",
    "Galaxy",
    "Planet",
    "Planetary Nebula",
    "Reflection Nebula",
    "Sun",
    "Supernova Remnant",
    "Unknown",
]

PORTFOLIO_STATUSES = ("Planned", "In Progress", "Completed")


class BulkStatusDialog(tk.Toplevel):
    """Modal dialog asking which status to apply to one or more selected targets."""

    def __init__(self, parent: tk.Misc, theme_name: str, count: int, on_selected):
        super().__init__(parent)
        self.count = count
        self.on_selected = on_selected

        self.title("Mark Selected Targets As...")
        self.geometry("360x165")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        self.status_var = tk.StringVar(value="Completed")
        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frame,
            text=f"Set status for {self.count} selected target(s) to:",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        combo = ttk.Combobox(
            frame,
            textvariable=self.status_var,
            values=list(PORTFOLIO_STATUSES),
            state="readonly",
            width=26,
        )
        combo.pack(anchor=tk.W, pady=(0, 16))
        combo.focus_set()

        btns = ttk.Frame(frame)
        btns.pack(anchor=tk.E)
        ttk.Button(btns, text="Apply Status", command=self._apply).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _apply(self):
        chosen = self.status_var.get().strip()
        if chosen:
            self.on_selected(chosen)
        self.destroy()


class TargetDialog(tk.Toplevel):
    """Modal dialog for creating or editing a target in the portfolio."""

    def __init__(self, parent: tk.Misc, db: LogbookDatabase, theme_name: str, target: Target | None, on_saved):
        super().__init__(parent)
        self.db = db
        self.target = target
        self.on_saved = on_saved

        self.title("Edit Target" if target else "New Target")
        self.geometry("460x360")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        self.name_var = tk.StringVar(value=target.canonical_name if target else "")
        self.common_var = tk.StringVar(value=target.common_name if target else "")
        self.type_var = tk.StringVar(value=target.target_type if target else "Emission Nebula")
        self.status_var = tk.StringVar(value=target.status if target else "In Progress")
        self.ra_var = tk.StringVar(value=str(target.ra_deg) if (target and target.ra_deg is not None) else "")
        self.dec_var = tk.StringVar(value=str(target.dec_deg) if (target and target.dec_deg is not None) else "")
        self.notes_var = tk.StringVar(value=target.notes if target else "")

        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=15)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Catalog / Canonical Name*:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.name_var, width=30).grid(row=0, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Common Name:").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.common_var, width=30).grid(row=1, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Object Type:").grid(row=2, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(
            frame,
            textvariable=self.type_var,
            values=OBJECT_TYPES,
            width=27,
        ).grid(row=2, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Portfolio Status:").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(
            frame,
            textvariable=self.status_var,
            values=list(PORTFOLIO_STATUSES),
            state="readonly",
            width=27,
        ).grid(row=3, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="RA (deg, optional):").grid(row=4, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.ra_var, width=18).grid(row=4, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="DEC (deg, optional):").grid(row=5, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.dec_var, width=18).grid(row=5, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Project Notes:").grid(row=6, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.notes_var, width=30).grid(row=6, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        btns = ttk.Frame(frame)
        btns.grid(row=7, column=0, columnspan=2, sticky=tk.E, pady=(16, 0))
        ttk.Button(btns, text="Save Target", command=self._save).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showwarning("Missing Name", "Catalog / Canonical Name is required.", parent=self)
            return

        try:
            ra_val = float(self.ra_var.get().strip()) if self.ra_var.get().strip() else None
            dec_val = float(self.dec_var.get().strip()) if self.dec_var.get().strip() else None
        except ValueError:
            messagebox.showwarning("Invalid Coordinates", "RA and DEC must be numeric values in decimal degrees.", parent=self)
            return

        obj = Target(
            id=self.target.id if self.target else None,
            canonical_name=name,
            common_name=self.common_var.get().strip(),
            target_type=self.type_var.get().strip() or "Unknown",
            ra_deg=ra_val,
            dec_deg=dec_val,
            status=self.status_var.get().strip() or "In Progress",
            notes=self.notes_var.get().strip(),
        )
        try:
            saved_id = self.db.save_target(obj)
            self.on_saved(saved_id)
            self.destroy()
        except Exception as exc:
            messagebox.showerror("Database Error", f"Could not save target: {exc}", parent=self)


class MergeTargetDialog(tk.Toplevel):
    """Modal dialog to merge the currently selected target's sessions into another existing target."""

    def __init__(self, parent: tk.Misc, db: LogbookDatabase, theme_name: str, source_target: Target, on_merged):
        super().__init__(parent)
        self.db = db
        self.source_target = source_target
        self.on_merged = on_merged

        self.title("Merge Target Into...")
        self.geometry("460x210")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        all_targets = self.db.get_portfolio_summary()
        self.choices_map: dict[str, int] = {}
        for t in all_targets:
            if t["id"] == source_target.id:
                continue
            label = f"{t['canonical_name']} ({t['common_name']})" if t["common_name"] else t["canonical_name"]
            self.choices_map[label] = t["id"]

        self.dest_var = tk.StringVar()
        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frame,
            text=f"Move all sessions from '{self.source_target.canonical_name}' into:",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        combo = ttk.Combobox(
            frame,
            textvariable=self.dest_var,
            values=sorted(self.choices_map.keys(), key=str.lower),
            state="readonly",
            width=44,
        )
        combo.pack(anchor=tk.W, pady=(0, 8))

        ttk.Label(
            frame,
            text="The source target will be removed after transferring its sessions and coordinates.",
            font=("Segoe UI", 8),
        ).pack(anchor=tk.W, pady=(0, 14))

        btns = ttk.Frame(frame)
        btns.pack(anchor=tk.E)
        ttk.Button(btns, text="Merge Targets", command=self._confirm_merge).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _confirm_merge(self):
        dest_label = self.dest_var.get().strip()
        dest_id = self.choices_map.get(dest_label)
        if not dest_id:
            messagebox.showwarning("Select Target", "Please choose a destination target from the list.", parent=self)
            return

        if messagebox.askyesno(
            "Confirm Merge",
            f"Merge '{self.source_target.canonical_name}' into '{dest_label}'?\nThis cannot be undone.",
            parent=self,
        ):
            self.db.merge_targets(self.source_target.id, dest_id)
            if self.on_merged:
                self.on_merged(dest_id)
            self.destroy()


class SplitTargetDialog(tk.Toplevel):
    """Modal dialog to move selected sessions from the current target into a new or existing target."""

    def __init__(
        self,
        parent: tk.Misc,
        db: LogbookDatabase,
        theme_name: str,
        source_target: Target,
        session_ids: list[int],
        total_source_sessions: int,
        on_split,
    ):
        super().__init__(parent)
        self.db = db
        self.source_target = source_target
        self.session_ids = session_ids
        self.total_source_sessions = total_source_sessions
        self.on_split = on_split

        self.title("Split Selected Sessions to Target...")
        self.geometry("470x235")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        existing_names = sorted(
            [
                t["canonical_name"]
                for t in self.db.get_portfolio_summary()
                if t["id"] != source_target.id
            ],
            key=str.lower,
        )

        self.dest_name_var = tk.StringVar()
        self.delete_empty_var = tk.BooleanVar(value=(len(session_ids) >= total_source_sessions))
        self.choices = existing_names
        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            frame,
            text=f"Move {len(self.session_ids)} selected session(s) from '{self.source_target.canonical_name}' to:",
            font=("Segoe UI", 9, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        combo = ttk.Combobox(
            frame,
            textvariable=self.dest_name_var,
            values=self.choices,
            width=44,
        )
        combo.pack(anchor=tk.W, pady=(0, 6))
        combo.focus_set()

        ttk.Label(
            frame,
            text="Type a new catalog/target name or pick an existing one from the list.",
            font=("Segoe UI", 8),
        ).pack(anchor=tk.W, pady=(0, 10))

        ttk.Checkbutton(
            frame,
            text=f"Delete '{self.source_target.canonical_name}' if no sessions remain",
            variable=self.delete_empty_var,
        ).pack(anchor=tk.W, pady=(0, 12))

        btns = ttk.Frame(frame)
        btns.pack(anchor=tk.E)
        ttk.Button(btns, text="Split Sessions", command=self._confirm_split).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _confirm_split(self):
        dest_name = self.dest_name_var.get().strip()
        if not dest_name:
            messagebox.showwarning("Missing Target Name", "Enter or select a destination target name.", parent=self)
            return
        if dest_name.lower() == self.source_target.canonical_name.lower():
            messagebox.showwarning("Same Target", "Destination target must differ from the source target.", parent=self)
            return

        delete_src_id = self.source_target.id if self.delete_empty_var.get() else None
        dest_id = self.db.split_sessions_to_target(self.session_ids, dest_name, delete_empty_source_id=delete_src_id)
        if self.on_split:
            self.on_split(dest_id)
        self.destroy()


class ManualSessionDialog(tk.Toplevel):
    """Modal dialog for manually adding or editing an observation session (with per-session filter tracking)."""

    def __init__(
        self,
        parent: tk.Misc,
        db: LogbookDatabase,
        theme_name: str,
        default_target_name: str = "",
        session_row: dict | None = None,
        on_saved=None,
    ):
        super().__init__(parent)
        self.db = db
        self.session_row = session_row
        self.on_saved = on_saved

        initial_mask = int(session_row.get("calib_mask", 0)) if session_row else 0
        self.calib_vars: dict[int, tk.BooleanVar] = {
            bit: tk.BooleanVar(value=bool(initial_mask & bit)) for bit, _ in CALIB_FLAGS
        }

        self.title("Edit Session" if session_row else "Add Manual Session")
        self.geometry("490x475")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        self.rigs = self.db.get_rigs_detailed()
        self.rig_map = {r["name"]: r["id"] for r in self.rigs}
        self.rig_default_filter = {r["name"]: r["filter_name"] for r in self.rigs}

        saved_filters = [f.name for f in self.db.get_filters()]
        self.filter_choices = list(dict.fromkeys(["No Filter", *saved_filters]))

        self.targets = self.db.get_portfolio_summary()
        target_names = [t["canonical_name"] for t in self.targets]

        initial_rig = "Unassigned Rig"
        if session_row and session_row.get("rig_id"):
            for r in self.rigs:
                if r["id"] == session_row["rig_id"]:
                    initial_rig = r["name"]
                    break

        initial_filter = session_row["filter_name"] if (session_row and session_row.get("filter_name")) else ""

        self.target_var = tk.StringVar(value=default_target_name)
        self.date_var = tk.StringVar(value=session_row["session_date"] if session_row else "")
        self.rig_var = tk.StringVar(value=initial_rig)
        self.filter_var = tk.StringVar(value=initial_filter)
        self.frames_var = tk.StringVar(value=str(session_row["frame_count"]) if session_row else "30")
        self.exp_var = tk.StringVar(value=str(session_row["exposure_sec"]) if session_row else "300")
        self.rot_var = tk.StringVar(
            value=str(session_row["rotation_angle"]) if (session_row and session_row.get("rotation_angle") is not None) else ""
        )
        self.gain_var = tk.StringVar(
            value=str(session_row["gain"]) if (session_row and session_row.get("gain") is not None) else ""
        )
        self.temp_var = tk.StringVar(
            value=str(session_row["sensor_temp"]) if (session_row and session_row.get("sensor_temp") is not None) else ""
        )
        self.source_var = tk.StringVar(value=session_row["source_type"] if session_row else "MANUAL")
        self.notes_var = tk.StringVar(value=session_row["notes"] if session_row else "")
        self.target_choices = target_names

        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=15)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Target Name*:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(frame, textvariable=self.target_var, values=self.target_choices, width=29).grid(
            row=0, column=1, sticky=tk.W, padx=(8, 0), pady=4
        )

        ttk.Label(frame, text="Session Date (YYYY-MM-DD)*:").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.date_var, width=18).grid(row=1, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Rig Setup:").grid(row=2, column=0, sticky=tk.W, pady=4)
        rig_combo = ttk.Combobox(
            frame,
            textvariable=self.rig_var,
            values=["Unassigned Rig"] + list(self.rig_map.keys()),
            state="readonly",
            width=29,
        )
        rig_combo.grid(row=2, column=1, sticky=tk.W, padx=(8, 0), pady=4)
        rig_combo.bind("<<ComboboxSelected>>", self._on_rig_selected)

        ttk.Label(frame, text="Session Filter:").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(
            frame,
            textvariable=self.filter_var,
            values=self.filter_choices,
            width=29,
        ).grid(row=3, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Calibration Frames:").grid(row=4, column=0, sticky=tk.W, pady=4)
        calib_box = ttk.Frame(frame)
        calib_box.grid(row=4, column=1, sticky=tk.W, padx=(8, 0), pady=4)
        for bit, label in CALIB_FLAGS:
            ttk.Checkbutton(calib_box, text=label, variable=self.calib_vars[bit]).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(frame, text="Sub-Frames Count*:").grid(row=5, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.frames_var, width=14).grid(row=5, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Single Exposure (s)*:").grid(row=6, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.exp_var, width=14).grid(row=6, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="CAA / Rotation Angle (deg):").grid(row=7, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.rot_var, width=14).grid(row=7, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Gain / Sensor Temp (°C):").grid(row=8, column=0, sticky=tk.W, pady=4)
        gt_box = ttk.Frame(frame)
        gt_box.grid(row=8, column=1, sticky=tk.W, padx=(8, 0), pady=4)
        ttk.Entry(gt_box, textvariable=self.gain_var, width=8).pack(side=tk.LEFT)
        ttk.Label(gt_box, text="  Temp: ").pack(side=tk.LEFT)
        ttk.Entry(gt_box, textvariable=self.temp_var, width=8).pack(side=tk.LEFT)

        ttk.Label(frame, text="Entry Type:").grid(row=9, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(
            frame,
            textvariable=self.source_var,
            values=["MANUAL", "FITS", "PLANNED"],
            state="readonly",
            width=16,
        ).grid(row=9, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        ttk.Label(frame, text="Session Notes:").grid(row=10, column=0, sticky=tk.W, pady=4)
        ttk.Entry(frame, textvariable=self.notes_var, width=32).grid(row=10, column=1, sticky=tk.W, padx=(8, 0), pady=4)

        btns = ttk.Frame(frame)
        btns.grid(row=11, column=0, columnspan=2, sticky=tk.E, pady=(14, 0))
        ttk.Button(btns, text="Save Session", command=self._save).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _on_rig_selected(self, _event=None):
        """Auto-fills filter from the selected rig when creating a new session (still editable per session)."""
        if self.session_row is not None:
            return
        rig_name = self.rig_var.get()
        if rig_name in self.rig_default_filter:
            self.filter_var.set(self.rig_default_filter[rig_name])

    def _save(self):
        target_name = self.target_var.get().strip()
        session_date = self.date_var.get().strip()
        if not target_name or not session_date:
            messagebox.showwarning("Missing Fields", "Target Name and Session Date are required.", parent=self)
            return

        try:
            frames = int(self.frames_var.get().strip())
            exp_sec = float(self.exp_var.get().strip())
            if frames < 0 or exp_sec < 0:
                raise ValueError
            rot = float(self.rot_var.get().strip()) if self.rot_var.get().strip() else None
            gain = int(self.gain_var.get().strip()) if self.gain_var.get().strip() else None
            temp = float(self.temp_var.get().strip()) if self.temp_var.get().strip() else None
        except ValueError:
            messagebox.showwarning("Invalid Numbers", "Frames, Exposure, Angle, Gain, and Temp must be numeric.", parent=self)
            return

        calib_mask = sum(bit for bit, var in self.calib_vars.items() if var.get())
        source_type = self.source_var.get().strip() or "MANUAL"
        default_status = "Planned" if source_type == "PLANNED" else "In Progress"
        target_obj = self.db.get_or_create_target(target_name, default_status=default_status)

        rig_name = self.rig_var.get()
        rig_id = self.rig_map.get(rig_name)
        chosen_filter = self.filter_var.get().strip()
        if not chosen_filter:
            chosen_filter = self.rig_default_filter.get(rig_name, "No Filter")

        total_sec = round(frames * exp_sec, 2)

        session = Session(
            id=self.session_row["id"] if self.session_row else None,
            target_id=target_obj.id,
            rig_id=rig_id,
            session_date=session_date,
            filter_name=chosen_filter,
            calib_mask=calib_mask,
            frame_count=frames,
            exposure_sec=exp_sec,
            total_integration_sec=total_sec,
            rotation_angle=rot,
            gain=gain,
            sensor_temp=temp,
            source_type=source_type,
            folder_path=self.session_row["folder_path"] if self.session_row else "",
            notes=self.notes_var.get().strip(),
        )
        self.db.save_session(session)
        if self.on_saved:
            self.on_saved(target_obj.id)
        self.destroy()


class ScanImportPreviewDialog(tk.Toplevel):
    """Displays discovered FITS sessions, shows full folder paths, and lets the user rename targets, assign rigs, or remove rows."""

    def __init__(
        self,
        parent: tk.Misc,
        db: LogbookDatabase,
        theme_name: str,
        drafts: list[DetectedSessionDraft],
        on_imported,
    ):
        super().__init__(parent)
        self.db = db
        self.drafts = drafts
        self.on_imported = on_imported
        self._sort_col: str = "date"
        self._sort_reverse: bool = True

        self.dismissed_files: list[tuple[str, int, float]] = []

        self.title(f"FITS Scan Results — {len(drafts)} Session Group(s) Found")
        self.geometry("1280x560")
        self.transient(parent)
        self.grab_set()

        palette = get_theme_palette(theme_name)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        self.rigs = self.db.get_rigs_detailed()
        self.rig_id_to_name = {r["id"]: r["name"] for r in self.rigs}
        self.rig_id_to_filter = {r["id"]: r["filter_name"] for r in self.rigs}
        self.rig_name_to_id = {r["name"]: r["id"] for r in self.rigs}

        self.analysis: list[dict] = []
        for d in self.drafts:
            entry = {
                "draft": d,
                "rig_id": d.matched_rig_id,
                "action": "NEW",
                "existing_session": None,
            }
            self._recompute_entry_status(entry)
            self.analysis.append(entry)

        self.assign_rig_var = tk.StringVar(value="Unassigned Rig")
        self.edit_target_var = tk.StringVar(value="")
        self.selected_path_var = tk.StringVar(value="Folder: (select a row to inspect full path)")

        self._build_ui()
        self._populate_tree()

    def _recompute_entry_status(self, entry: dict):
        """Re-evaluates NEW / UPDATE / DUPLICATE status after a target name or rig change."""
        d: DetectedSessionDraft = entry["draft"]
        rig_id = entry["rig_id"]

        existing_target = self.db.conn.execute(
            "SELECT id FROM targets WHERE LOWER(canonical_name) = LOWER(?)",
            (d.target_name.strip(),),
        ).fetchone()

        existing_sess = None
        if existing_target:
            existing_sess = self.db.find_existing_session(
                existing_target["id"], d.session_date, d.filter_name, d.exposure_sec, rig_id
            )

        if existing_sess is None:
            entry["action"] = "NEW"
        elif existing_sess["frame_count"] == d.frame_count:
            entry["action"] = "DUPLICATE (Skip)"
        else:
            entry["action"] = f"UPDATE ({existing_sess['frame_count']} -> {d.frame_count} frames)"
        entry["existing_session"] = existing_sess

    def _build_ui(self):
        top = ttk.Frame(self, padding=(12, 10, 12, 6))
        top.pack(fill=tk.X)

        target_box = ttk.Frame(top)
        target_box.pack(side=tk.LEFT)
        ttk.Label(target_box, text="Target Name:").pack(side=tk.LEFT, padx=(0, 6))
        self.target_entry = ttk.Entry(target_box, textvariable=self.edit_target_var, width=26)
        self.target_entry.pack(side=tk.LEFT, padx=(0, 6))
        self.target_entry.bind("<Return>", self._apply_target_name)
        ttk.Button(target_box, text="Apply to Selected", command=self._apply_target_name).pack(side=tk.LEFT)

        rig_box = ttk.Frame(top)
        rig_box.pack(side=tk.RIGHT)
        ttk.Label(rig_box, text="Assign Rig to Selected:").pack(side=tk.LEFT, padx=(0, 6))
        self.rig_combo = ttk.Combobox(
            rig_box,
            textvariable=self.assign_rig_var,
            values=["Unassigned Rig"] + list(self.rig_name_to_id.keys()),
            state="readonly",
            width=24,
        )
        self.rig_combo.pack(side=tk.LEFT)
        self.rig_combo.bind("<<ComboboxSelected>>", self._on_rig_changed)

        table_frame = ttk.Frame(self, padding=(12, 4, 12, 4))
        table_frame.pack(fill=tk.BOTH, expand=True)

        cols = ("action", "date", "target", "filter", "calib", "frames", "exp", "hours", "rig", "caa", "folder")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="extended")
        headers = {
            "action": ("Import Action", 145),
            "date": ("Night Date", 86),
            "target": ("Target", 135),
            "filter": ("Filter", 80),
            "calib": ("Calib", 65),
            "frames": ("Frames", 52),
            "exp": ("Exp (s)", 54),
            "hours": ("Hours", 54),
            "rig": ("Assigned Rig", 140),
            "caa": ("CAA (°)", 56),
            "folder": ("Folder Location", 360),
        }
        for col, (title, width) in headers.items():
            self.tree.heading(col, text=title, command=lambda c=col: self._sort_by_column(c))
            self.tree.column(
                col,
                width=width,
                anchor=tk.CENTER if col in ("date", "calib", "frames", "exp", "hours", "caa") else tk.W,
            )

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky=tk.NSEW)
        vsb.grid(row=0, column=1, sticky=tk.NS)
        hsb.grid(row=1, column=0, sticky=tk.EW)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        self.tree.bind("<<TreeviewSelect>>", self._on_row_select)
        self.tree.bind("<Delete>", self._remove_selected)
        self.tree.bind("<Double-1>", self._on_double_click)

        path_bar = ttk.Frame(self, padding=(12, 2, 12, 4))
        path_bar.pack(fill=tk.X)
        ttk.Label(path_bar, textvariable=self.selected_path_var, font=("Segoe UI", 8)).pack(side=tk.LEFT)

        bottom = ttk.Frame(self, padding=(12, 4, 12, 12))
        bottom.pack(fill=tk.X)

        ttk.Button(bottom, text="Remove Selected (Del)", command=self._remove_selected).pack(side=tk.LEFT)

        ttk.Button(bottom, text="Import New & Updates", command=self._import_all).pack(side=tk.RIGHT, padx=(8, 0))
        ttk.Button(bottom, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)

    def _on_double_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        self.target_entry.focus_set()
        self.target_entry.select_range(0, tk.END)

    def _sort_by_column(self, col: str):
        if self._sort_col == col:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col
            self._sort_reverse = False

        def sort_key(entry: dict):
            d: DetectedSessionDraft = entry["draft"]
            if col == "action":
                return entry["action"].lower()
            if col == "date":
                return d.session_date
            if col == "target":
                return d.target_name.lower()
            if col == "filter":
                return d.filter_name.lower()
            if col == "calib":
                return d.calib_mask
            if col == "frames":
                return d.frame_count
            if col == "exp":
                return d.exposure_sec
            if col == "hours":
                return d.total_integration_sec
            if col == "rig":
                return self.rig_id_to_name.get(entry["rig_id"], "Unassigned Rig").lower()
            if col == "caa":
                return d.rotation_angle if d.rotation_angle is not None else -9999.0
            if col == "folder":
                return d.folder_path.lower()
            return ""

        self.analysis.sort(key=sort_key, reverse=self._sort_reverse)
        self._populate_tree()

    def _populate_tree(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

        for idx, entry in enumerate(self.analysis):
            d: DetectedSessionDraft = entry["draft"]
            rig_name = self.rig_id_to_name.get(entry["rig_id"], "Unassigned Rig")
            caa_str = f"{d.rotation_angle:.1f}" if d.rotation_angle is not None else "-"

            self.tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    entry["action"],
                    d.session_date,
                    d.target_name,
                    d.filter_name,
                    format_calib_mask(d.calib_mask),
                    d.frame_count,
                    d.exposure_sec,
                    f"{d.total_hours:.2f}",
                    rig_name,
                    caa_str,
                    d.folder_path,
                ),
            )

    def _on_row_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        entry = self.analysis[idx]
        d: DetectedSessionDraft = entry["draft"]
        self.assign_rig_var.set(self.rig_id_to_name.get(entry["rig_id"], "Unassigned Rig"))
        self.edit_target_var.set(d.target_name)
        self.selected_path_var.set(f"Folder: {d.folder_path}")

    def _apply_target_name(self, _event=None):
        sel = self.tree.selection()
        new_name = self.edit_target_var.get().strip()
        if not sel or not new_name:
            return
        for item_id in sel:
            idx = int(item_id)
            entry = self.analysis[idx]
            entry["draft"].target_name = new_name
            self._recompute_entry_status(entry)
        self._populate_tree()
        self.tree.selection_set(sel)

    def _on_rig_changed(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        new_rig_id = self.rig_name_to_id.get(self.assign_rig_var.get())
        rig_filter = self.rig_id_to_filter.get(new_rig_id, "No Filter") if new_rig_id else "No Filter"
        for item_id in sel:
            idx = int(item_id)
            entry = self.analysis[idx]
            entry["rig_id"] = new_rig_id
            cur_flt = (entry["draft"].filter_name or "").strip()
            if (not cur_flt or cur_flt.lower() == "no filter") and rig_filter != "No Filter":
                entry["draft"].filter_name = rig_filter
            self._recompute_entry_status(entry)
        self._populate_tree()
        self.tree.selection_set(sel)

    def _remove_selected(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        indices_to_remove = sorted((int(item_id) for item_id in sel), reverse=True)
        for idx in indices_to_remove:
            removed_entry = self.analysis.pop(idx)
            d: DetectedSessionDraft = removed_entry["draft"]
            self.dismissed_files.extend((p, sz, mt) for (p, sz, mt) in d.files)
        self._populate_tree()
        self.title(f"FITS Scan Results — {len(self.analysis)} Session Group(s) Remaining")

    def _import_all(self):
        imported_count = 0
        updated_count = 0
        skipped_count = 0
        last_target_id = None

        if self.dismissed_files:
            self.db.mark_files_scanned([(p, sz, mt, None) for (p, sz, mt) in self.dismissed_files])

        for entry in self.analysis:
            d: DetectedSessionDraft = entry["draft"]
            rig_id = entry["rig_id"]
            action = entry["action"]

            if action.startswith("DUPLICATE"):
                self.db.mark_files_scanned([(p, sz, mt, None) for (p, sz, mt) in d.files])
                skipped_count += 1
                continue

            target_obj = self.db.get_or_create_target(
                d.target_name,
                ra_deg=d.ra_deg,
                dec_deg=d.dec_deg,
                default_status="In Progress",
            )
            last_target_id = target_obj.id

            existing_sess = entry["existing_session"]
            session = Session(
                id=existing_sess["id"] if existing_sess else None,
                target_id=target_obj.id,
                rig_id=rig_id,
                session_date=d.session_date,
                filter_name=d.filter_name,
                calib_mask=d.calib_mask,
                frame_count=d.frame_count,
                exposure_sec=d.exposure_sec,
                total_integration_sec=round(d.total_integration_sec, 2),
                rotation_angle=d.rotation_angle,
                gain=d.gain,
                sensor_temp=d.sensor_temp,
                source_type="FITS",
                folder_path=d.folder_path,
                notes=existing_sess["notes"] if existing_sess else "",
            )
            sess_id = self.db.save_session(session)
            self.db.mark_files_scanned([(p, sz, mt, sess_id) for (p, sz, mt) in d.files])

            if existing_sess:
                updated_count += 1
            else:
                imported_count += 1

        messagebox.showinfo(
            "Import Complete",
            f"Import Summary:\n\n"
            f"• New sessions added: {imported_count}\n"
            f"• Existing sessions updated: {updated_count}\n"
            f"• Duplicates skipped: {skipped_count}\n"
            f"• Dismissed groups ignored: {len(self.dismissed_files)} file(s)",
            parent=self,
        )
        if self.on_imported:
            self.on_imported(last_target_id)
        self.destroy()


class PortfolioLogbookFrame(ttk.Frame):
    """Master-Detail view: Target Portfolio on the left, Target Details & Sessions on the right."""

    def __init__(self, parent, db: LogbookDatabase, config_manager: ConfigManager):
        super().__init__(parent, padding=10)
        self.db = db
        self.config_manager = config_manager

        self.selected_target_id: int | None = None
        self.scan_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.is_scanning = False

        # Portfolio sorting state (sortable columns: name, hours, last_date)
        self._portfolio_sort_col: str = "last_date"
        self._portfolio_sort_reverse: bool = True

        self._build_ui()
        self.refresh_portfolio()

    def _current_theme(self) -> str:
        return self.config_manager.data.get("theme", "System")

    def _build_ui(self):
        # --- TOP ACTION BAR ---
        top_bar = ttk.Frame(self)
        top_bar.pack(fill=tk.X, pady=(0, 8))

        self.btn_scan = ttk.Button(top_bar, text="Scan FITS Folder...", command=self._start_fits_scan)
        self.btn_scan.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_stop = ttk.Button(top_bar, text="Stop Scan", command=self._stop_fits_scan, state="disabled")
        self.btn_stop.pack(side=tk.LEFT, padx=(0, 12))

        ttk.Button(top_bar, text="+ New Target", command=self._add_target).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(top_bar, text="+ Add Manual Session", command=self._add_manual_session).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(top_bar, text="Refresh", command=self._manual_refresh).pack(side=tk.LEFT, padx=(0, 12))

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(top_bar, textvariable=self.status_var).pack(side=tk.RIGHT)

        # --- SPLIT PANED WINDOW (LEFT: TARGETS | RIGHT: SESSIONS) ---
        paned = ttk.PanedWindow(self, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)

        # LEFT PANEL: TARGET PORTFOLIO
        left_frame = ttk.LabelFrame(paned, text="Target Portfolio", padding=8)
        paned.add(left_frame, weight=1)

        filter_bar = ttk.Frame(left_frame)
        filter_bar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(filter_bar, text="Search:").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(filter_bar, textvariable=self.search_var, width=18)
        search_entry.pack(side=tk.LEFT, padx=(4, 10))
        search_entry.bind("<KeyRelease>", lambda _e: self.refresh_portfolio())

        ttk.Label(filter_bar, text="Status:").pack(side=tk.LEFT)
        self.status_filter_var = tk.StringVar(value="All")
        status_combo = ttk.Combobox(
            filter_bar,
            textvariable=self.status_filter_var,
            values=["All", *PORTFOLIO_STATUSES],
            state="readonly",
            width=12,
        )
        status_combo.pack(side=tk.LEFT, padx=(4, 0))
        status_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_portfolio())

        t_cols = ("name", "status", "hours", "filters", "last_date")
        sortable_portfolio_cols = {"name", "hours", "last_date"}
        self.target_tree = ttk.Treeview(left_frame, columns=t_cols, show="headings", selectmode="extended")
        t_headers = {
            "name": ("Target", 125),
            "status": ("Status", 85),
            "hours": ("Total (h)", 65),
            "filters": ("Filter Breakdown", 160),
            "last_date": ("Last Night", 85),
        }
        for col, (title, width) in t_headers.items():
            if col in sortable_portfolio_cols:
                self.target_tree.heading(col, text=title, command=lambda c=col: self._sort_portfolio_by(c))
            else:
                self.target_tree.heading(col, text=title)
            self.target_tree.column(col, width=width, anchor=tk.CENTER if col in ("hours", "last_date") else tk.W)

        t_vsb = ttk.Scrollbar(left_frame, orient="vertical", command=self.target_tree.yview)
        self.target_tree.configure(yscrollcommand=t_vsb.set)
        self.target_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        t_vsb.pack(side=tk.RIGHT, fill=tk.Y)

        rclick_event = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
        self.target_tree.bind("<<TreeviewSelect>>", self._on_target_select)
        self.target_tree.bind("<Double-1>", self._on_target_double_click)
        self.target_tree.bind(rclick_event, self._on_target_right_click)
        self.target_tree.bind("<Control-a>", self._select_all_targets)
        self.target_tree.bind("<Control-A>", self._select_all_targets)

        # RIGHT PANEL: SELECTED TARGET DETAILS & SESSIONS
        right_frame = ttk.LabelFrame(paned, text="Target Details & Acquisition Sessions", padding=8)
        paned.add(right_frame, weight=2)

        header_card = ttk.Frame(right_frame)
        header_card.pack(fill=tk.X, pady=(0, 8))

        self.detail_title_var = tk.StringVar(value="Select a target from the left list")
        ttk.Label(header_card, textvariable=self.detail_title_var, font=("Segoe UI", 11, "bold")).pack(anchor=tk.W)

        self.detail_meta_var = tk.StringVar(value="")
        ttk.Label(header_card, textvariable=self.detail_meta_var).pack(anchor=tk.W, pady=(2, 4))

        target_btns = ttk.Frame(header_card)
        target_btns.pack(anchor=tk.W)
        ttk.Button(target_btns, text="Edit Target", command=self._edit_selected_target).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(target_btns, text="Merge Into...", command=self._merge_selected_target).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(target_btns, text="Delete Target", command=self._delete_selected_target).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(target_btns, text="+ Add Session Here", command=self._add_session_to_selected).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(target_btns, text="Edit Session", command=self._edit_selected_session).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(target_btns, text="Split Selected...", command=self._split_selected_sessions).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(target_btns, text="Delete Session", command=self._delete_selected_session).pack(side=tk.LEFT)

        s_frame = ttk.Frame(right_frame)
        s_frame.pack(fill=tk.BOTH, expand=True)

        s_cols = ("date", "rig", "filter", "calib", "frames", "exp", "hours", "caa", "gain_temp", "source")
        self.session_tree = ttk.Treeview(s_frame, columns=s_cols, show="headings", selectmode="extended")
        s_headers = {
            "date": ("Night Date", 88),
            "rig": ("Rig Setup", 145),
            "filter": ("Filter", 80),
            "calib": ("Calib", 70),
            "frames": ("Frames", 55),
            "exp": ("Exp (s)", 55),
            "hours": ("Hours", 55),
            "caa": ("CAA (°)", 58),
            "gain_temp": ("Gain / Temp", 85),
            "source": ("Source", 68),
        }
        for col, (title, width) in s_headers.items():
            self.session_tree.heading(col, text=title)
            self.session_tree.column(
                col,
                width=width,
                anchor=tk.CENTER if col in ("date", "calib", "frames", "exp", "hours", "caa", "gain_temp", "source") else tk.W,
            )

        s_vsb = ttk.Scrollbar(s_frame, orient="vertical", command=self.session_tree.yview)
        self.session_tree.configure(yscrollcommand=s_vsb.set)
        self.session_tree.grid(row=0, column=0, sticky=tk.NSEW)
        s_vsb.grid(row=0, column=1, sticky=tk.NS)
        s_frame.rowconfigure(0, weight=1)
        s_frame.columnconfigure(0, weight=1)

        self.session_tree.bind("<Double-1>", self._on_session_double_click)
        self.session_tree.bind(rclick_event, self._on_session_right_click)

    # =========================================================================
    # DOUBLE-CLICK & CONTEXT MENUS (RIGHT-CLICK)
    # =========================================================================
    def _build_styled_context_menu(self) -> tk.Menu:
        palette = get_theme_palette(self._current_theme())
        return tk.Menu(
            self,
            tearoff=0,
            bg=palette["panel_bg"],
            fg=palette["fg"],
            activebackground=palette["select_bg"],
            activeforeground=palette["select_fg"],
        )

    def _select_all_targets(self, _event=None):
        all_items = self.target_tree.get_children()
        if all_items:
            self.target_tree.selection_set(all_items)
        return "break"

    def _on_target_double_click(self, event):
        if self.target_tree.identify_region(event.x, event.y) != "cell":
            return
        row_id = self.target_tree.identify_row(event.y)
        if row_id:
            self.target_tree.selection_set(row_id)
            self._load_target_details(int(row_id))
            self._edit_selected_target()

    def _on_target_right_click(self, event):
        row_id = self.target_tree.identify_row(event.y)
        if row_id and row_id not in self.target_tree.selection():
            self.target_tree.selection_set(row_id)
            self._load_target_details(int(row_id))

        sel = self.target_tree.selection()
        all_items = self.target_tree.get_children()
        menu = self._build_styled_context_menu()

        if all_items:
            menu.add_command(label="Select All", command=self._select_all_targets)

        if sel:
            count_suffix = f" ({len(sel)})" if len(sel) > 1 else ""
            menu.add_command(
                label=f"Mark Selected As...{count_suffix}",
                command=self._mark_selected_targets_as,
            )
            if len(sel) == 1:
                menu.add_separator()
                menu.add_command(label="Edit Target...", command=self._edit_selected_target)
                menu.add_command(label="Merge Into...", command=self._merge_selected_target)
                menu.add_command(label="+ Add Session Here...", command=self._add_session_to_selected)
            menu.add_separator()
            menu.add_command(
                label=f"Delete Target{count_suffix}",
                command=self._delete_selected_target,
            )
        else:
            if all_items:
                menu.add_separator()
            menu.add_command(label="+ New Target...", command=self._add_target)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_session_double_click(self, event):
        if self.session_tree.identify_region(event.x, event.y) != "cell":
            return
        row_id = self.session_tree.identify_row(event.y)
        if row_id:
            self.session_tree.selection_set(row_id)
            self._edit_selected_session()

    def _on_session_right_click(self, event):
        row_id = self.session_tree.identify_row(event.y)
        if row_id and row_id not in self.session_tree.selection():
            self.session_tree.selection_set(row_id)

        sel = self.session_tree.selection()
        menu = self._build_styled_context_menu()
        if sel:
            if len(sel) == 1:
                menu.add_command(label="Edit Session...", command=self._edit_selected_session)
            menu.add_command(label=f"Split Selected ({len(sel)}) to Target...", command=self._split_selected_sessions)
            menu.add_separator()
            menu.add_command(label=f"Delete Session(s) ({len(sel)})", command=self._delete_selected_session)
        elif self.selected_target_id is not None:
            menu.add_command(label="+ Add Session Here...", command=self._add_session_to_selected)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # =========================================================================
    # REFRESH, SORTING & SELECTION LOGIC
    # =========================================================================
    def _manual_refresh(self):
        self.refresh_portfolio(self.selected_target_id)
        self.status_var.set("Portfolio refreshed.")

    def _sort_portfolio_by(self, col: str):
        if self._portfolio_sort_col == col:
            self._portfolio_sort_reverse = not self._portfolio_sort_reverse
        else:
            self._portfolio_sort_col = col
            self._portfolio_sort_reverse = col in ("hours", "last_date")
        self.refresh_portfolio()

    def refresh_portfolio(self, select_target_id: int | None = None):
        target_to_select = select_target_id if select_target_id is not None else self.selected_target_id

        # If a specific target was just added/updated (e.g. from Target Planner) and is hidden by active filters,
        # reset the filter so the target becomes immediately visible and selected.
        if select_target_id is not None:
            target_obj = self.db.get_target_by_id(select_target_id)
            active_status = self.status_filter_var.get()
            if target_obj and active_status != "All" and target_obj.status != active_status:
                self.status_filter_var.set("All")
            if self.search_var.get().strip():
                self.search_var.set("")

        for item in self.target_tree.get_children():
            self.target_tree.delete(item)

        rows = self.db.get_portfolio_summary(
            search_text=self.search_var.get(),
            status_filter=self.status_filter_var.get(),
        )

        col = self._portfolio_sort_col
        if col == "name":
            rows.sort(key=lambda r: r["canonical_name"].lower(), reverse=self._portfolio_sort_reverse)
        elif col == "hours":
            rows.sort(key=lambda r: float(r["total_sec"]), reverse=self._portfolio_sort_reverse)
        elif col == "last_date":
            rows.sort(key=lambda r: r["last_session_date"] or "", reverse=self._portfolio_sort_reverse)

        for r in rows:
            display_name = r["canonical_name"]
            if r["common_name"]:
                display_name = f"{r['canonical_name']} ({r['common_name']})"
            self.target_tree.insert(
                "",
                tk.END,
                iid=str(r["id"]),
                values=(
                    display_name,
                    r["status"],
                    f"{r['total_hours']:.2f}",
                    r["filters_summary"],
                    r["last_session_date"] or "-",
                ),
            )

        if target_to_select is not None and self.target_tree.exists(str(target_to_select)):
            self.target_tree.selection_set(str(target_to_select))
            self.target_tree.see(str(target_to_select))
            self._load_target_details(target_to_select)
        elif rows:
            first_id = rows[0]["id"]
            self.target_tree.selection_set(str(first_id))
            self._load_target_details(first_id)
        else:
            self.selected_target_id = None
            self.detail_title_var.set("No targets in portfolio yet")
            self.detail_meta_var.set("Click 'Scan FITS Folder...' or '+ New Target' to get started.")
            for item in self.session_tree.get_children():
                self.session_tree.delete(item)

        self.update_idletasks()

    def _on_target_select(self, _event=None):
        sel = self.target_tree.selection()
        if not sel:
            return
        focus_id = self.target_tree.focus()
        active_id = int(focus_id) if (focus_id and focus_id in sel) else int(sel[-1])
        self._load_target_details(active_id)

    def _load_target_details(self, target_id: int):
        self.selected_target_id = target_id
        target = self.db.get_target_by_id(target_id)
        if not target:
            return

        sessions = self.db.get_sessions_for_target(target_id)
        total_hours = sum(s["total_integration_sec"] for s in sessions if s["source_type"] != "PLANNED") / 3600.0
        caa_angles = sorted({f"{s['rotation_angle']:.1f}°" for s in sessions if s["rotation_angle"] is not None})

        title = target.canonical_name
        if target.common_name:
            title += f" — {target.common_name}"
        self.detail_title_var.set(f"{title}  [{target.status}]")

        coords = (
            f"RA: {target.ra_deg:.4f}°, DEC: {target.dec_deg:.4f}°"
            if (target.ra_deg is not None and target.dec_deg is not None)
            else "Coordinates: Not set"
        )
        caa_info = f" | CAA Angles: {', '.join(caa_angles)}" if caa_angles else ""
        self.detail_meta_var.set(
            f"Type: {target.target_type} | Total Integration: {total_hours:.2f}h ({len(sessions)} session(s)) | {coords}{caa_info}"
        )

        for item in self.session_tree.get_children():
            self.session_tree.delete(item)

        for s in sessions:
            hours = s["total_integration_sec"] / 3600.0
            caa_str = f"{s['rotation_angle']:.1f}" if s["rotation_angle"] is not None else "-"
            g_str = str(s["gain"]) if s["gain"] is not None else "-"
            t_str = f"{s['sensor_temp']:.0f}°C" if s["sensor_temp"] is not None else "-"
            self.session_tree.insert(
                "",
                tk.END,
                iid=str(s["id"]),
                values=(
                    s["session_date"],
                    s["rig_name"],
                    s["filter_name"] or "-",
                    format_calib_mask(s.get("calib_mask", 0)),
                    s["frame_count"],
                    s["exposure_sec"],
                    f"{hours:.2f}",
                    caa_str,
                    f"{g_str} / {t_str}",
                    s["source_type"],
                ),
            )

    # =========================================================================
    # TARGET & SESSION CRUD ACTIONS
    # =========================================================================
    def _add_target(self):
        TargetDialog(self, self.db, self._current_theme(), None, self.refresh_portfolio)

    def _edit_selected_target(self):
        if self.selected_target_id is None:
            return
        target = self.db.get_target_by_id(self.selected_target_id)
        if target:
            TargetDialog(self, self.db, self._current_theme(), target, self.refresh_portfolio)

    def _mark_selected_targets_as(self):
        sel = self.target_tree.selection()
        if not sel:
            return
        target_ids = [int(item_id) for item_id in sel]

        def on_status_chosen(new_status: str):
            updated = self.db.update_targets_status(target_ids, new_status)
            self.refresh_portfolio(self.selected_target_id)
            self.status_var.set(f"Updated {updated} target(s) to '{new_status}'.")

        BulkStatusDialog(self, self._current_theme(), len(target_ids), on_status_chosen)

    def _merge_selected_target(self):
        if self.selected_target_id is None:
            return
        target = self.db.get_target_by_id(self.selected_target_id)
        if target:
            MergeTargetDialog(self, self.db, self._current_theme(), target, self.refresh_portfolio)

    def _delete_selected_target(self):
        sel = self.target_tree.selection()
        if not sel:
            return
        target_ids = [int(item_id) for item_id in sel]

        if len(target_ids) == 1:
            target = self.db.get_target_by_id(target_ids[0])
            if not target:
                return
            prompt = f"Delete '{target.canonical_name}' and ALL its recorded sessions?"
        else:
            prompt = f"Delete {len(target_ids)} selected targets and ALL their recorded sessions?"

        if messagebox.askyesno("Delete Target(s)", prompt, parent=self):
            for tid in target_ids:
                self.db.delete_target(tid)
            self.selected_target_id = None
            self.refresh_portfolio()

    def _add_manual_session(self):
        ManualSessionDialog(self, self.db, self._current_theme(), "", None, self.refresh_portfolio)

    def _add_session_to_selected(self):
        default_name = ""
        if self.selected_target_id is not None:
            target = self.db.get_target_by_id(self.selected_target_id)
            if target:
                default_name = target.canonical_name
        ManualSessionDialog(self, self.db, self._current_theme(), default_name, None, self.refresh_portfolio)

    def _edit_selected_session(self):
        sel = self.session_tree.selection()
        if not sel or self.selected_target_id is None:
            messagebox.showinfo("Select Session", "Please select a session from the right table first.", parent=self)
            return
        sess_id = int(sel[0])
        sessions = self.db.get_sessions_for_target(self.selected_target_id)
        row = next((s for s in sessions if s["id"] == sess_id), None)
        target = self.db.get_target_by_id(self.selected_target_id)
        if row and target:
            ManualSessionDialog(
                self,
                self.db,
                self._current_theme(),
                target.canonical_name,
                row,
                self.refresh_portfolio,
            )

    def _split_selected_sessions(self):
        sel = self.session_tree.selection()
        if not sel or self.selected_target_id is None:
            messagebox.showinfo(
                "Select Sessions",
                "Select one or more sessions from the right table to split into another target.",
                parent=self,
            )
            return
        target = self.db.get_target_by_id(self.selected_target_id)
        if not target:
            return
        session_ids = [int(item_id) for item_id in sel]
        total_count = len(self.session_tree.get_children())
        SplitTargetDialog(
            self,
            self.db,
            self._current_theme(),
            target,
            session_ids,
            total_count,
            self.refresh_portfolio,
        )

    def _delete_selected_session(self):
        sel = self.session_tree.selection()
        if not sel or self.selected_target_id is None:
            return
        sess_ids = [int(item_id) for item_id in sel]
        if messagebox.askyesno(
            "Delete Session(s)",
            f"Delete {len(sess_ids)} selected session entry(ies)?",
            parent=self,
        ):
            for sid in sess_ids:
                self.db.delete_session(sid)
            self.refresh_portfolio(self.selected_target_id)

    # =========================================================================
    # BACKGROUND FITS SCANNER
    # =========================================================================
    def _start_fits_scan(self):
        if self.is_scanning:
            return

        default_dir = self.config_manager.data.get("default_fits_dir", "")
        last_dir = self.config_manager.data.get("last_scan_dir", "")

        if default_dir and os.path.isdir(default_dir):
            initial_dir = default_dir
        elif last_dir and os.path.isdir(last_dir):
            initial_dir = last_dir
        else:
            initial_dir = str(Path.home())

        chosen_dir = filedialog.askdirectory(
            title="Select Folder Containing FITS Light Frames",
            initialdir=initial_dir,
            parent=self,
        )
        if not chosen_dir:
            return

        chosen_dir = os.path.normpath(chosen_dir)
        self.config_manager.save({"last_scan_dir": chosen_dir})

        already_scanned = self.db.get_scanned_files_index()
        rigs_detailed = self.db.get_rigs_detailed()
        exclude_keywords = self.config_manager.get_exclude_keywords()
        min_exp_sec = self.config_manager.get_min_total_exposure_min() * 60.0

        self.is_scanning = True
        self.stop_event.clear()
        self.btn_scan.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.status_var.set("Scanning FITS headers...")

        def worker():
            try:
                drafts, auto_skipped = scan_folder_for_new_sessions(
                    root_dir=chosen_dir,
                    already_scanned=already_scanned,
                    rigs_detailed=rigs_detailed,
                    exclude_keywords=exclude_keywords,
                    min_total_exposure_sec=min_exp_sec,
                    stop_event=self.stop_event,
                    progress_callback=lambda total, new_cnt: self.scan_queue.put(("PROGRESS", total, new_cnt)),
                )
                self.scan_queue.put(("DONE", drafts, auto_skipped))
            except Exception as exc:
                self.scan_queue.put(("ERROR", str(exc)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, self._poll_scan_queue)

    def _stop_fits_scan(self):
        if self.is_scanning:
            self.stop_event.set()
            self.status_var.set("Stopping scan...")

    def _poll_scan_queue(self):
        finished = False
        try:
            while True:
                msg = self.scan_queue.get_nowait()
                kind = msg[0]
                if kind == "PROGRESS":
                    _, total, new_cnt = msg
                    self.status_var.set(f"Scanned {total:,} FITS | Found {new_cnt:,} new Light frames...")
                elif kind == "ERROR":
                    _, err_text = msg
                    self.is_scanning = False
                    self.btn_scan.configure(state="normal")
                    self.btn_stop.configure(state="disabled")
                    self.status_var.set("Scan error.")
                    messagebox.showerror("Scan Error", err_text, parent=self)
                    finished = True
                    break
                elif kind == "DONE":
                    _, drafts, auto_skipped = msg
                    if auto_skipped:
                        self.db.mark_files_scanned([(p, sz, mt, None) for (p, sz, mt) in auto_skipped])
                    self.is_scanning = False
                    self.btn_scan.configure(state="normal")
                    self.btn_stop.configure(state="disabled")
                    finished = True

                    if not drafts:
                        self.status_var.set("Scan complete: No new FITS Light frames found.")
                        messagebox.showinfo(
                            "Scan Complete",
                            "No new FITS Light frames were found in the selected folder.",
                            parent=self,
                        )
                    else:
                        self.status_var.set(f"Scan complete: {len(drafts)} session group(s) ready to review.")
                        ScanImportPreviewDialog(
                            self,
                            self.db,
                            self._current_theme(),
                            drafts,
                            self.refresh_portfolio,
                        )
                    break
        except queue.Empty:
            pass

        if not finished:
            self.after(100, self._poll_scan_queue)