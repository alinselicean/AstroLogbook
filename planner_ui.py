import calendar
from datetime import datetime, timedelta
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from config import ConfigManager, apply_windows_titlebar_theme, detect_system_coordinates, get_theme_palette
from database import LogbookDatabase
from models import Session
from planner_engine import (
    RigOpticalProfile,
    TargetRecommendation,
    build_candidate_pool,
    compute_rig_optical_profile,
    download_openngc_catalog,
    evaluate_all_visible_targets,
    export_recommendations_to_ics,
    export_recommendations_to_nina_sequence,
    fetch_online_simbad_catalog,
    get_night_summary,
    load_openngc_catalog,
)

CATALOG_SOURCES = (
    "Local CSV (OpenNGC) + Logbook",
    "Online (SIMBAD TAP) + Logbook",
    "Logbook Targets Only",
)


class DatePickerPopup(tk.Toplevel):
    """Modal, theme-aware calendar dialog for selecting YYYY-MM-DD dates safely on Windows/macOS/Linux."""

    def __init__(self, parent: tk.Misc, anchor_widget: tk.Widget, theme_name: str, initial_date_str: str, on_select):
        super().__init__(parent)
        self.on_select = on_select
        self.palette = get_theme_palette(theme_name)

        self.title("Select Night Date")
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.configure(bg=self.palette["panel_bg"])
        apply_windows_titlebar_theme(self, self.palette["mode"] == "Dark")

        try:
            dt = datetime.strptime(initial_date_str.strip(), "%Y-%m-%d")
        except ValueError:
            dt = datetime.now()

        self.selected_date = dt.date()
        self.view_year = dt.year
        self.view_month = dt.month

        self._build_ui()
        self._render_calendar()

        self.update_idletasks()
        x = anchor_widget.winfo_rootx()
        y = anchor_widget.winfo_rooty() + anchor_widget.winfo_height() + 4
        self.geometry(f"+{x}+{y}")

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _e: self.destroy())
        self.grab_set()
        self.focus_force()

    def _build_ui(self):
        p = self.palette
        container = tk.Frame(self, bg=p["panel_bg"], padx=10, pady=10)
        container.pack(fill=tk.BOTH, expand=True)

        header = tk.Frame(container, bg=p["panel_bg"])
        header.pack(fill=tk.X, pady=(0, 6))

        tk.Button(
            header,
            text="◀",
            command=self._prev_month,
            bg=p["btn_bg"],
            fg=p["fg"],
            activebackground=p["btn_active"],
            activeforeground=p["fg"],
            relief=tk.FLAT,
            padx=8,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        self.month_label = tk.Label(
            header,
            text="",
            bg=p["panel_bg"],
            fg=p["fg"],
            font=("Segoe UI", 9, "bold"),
        )
        self.month_label.pack(side=tk.LEFT, expand=True)

        tk.Button(
            header,
            text="▶",
            command=self._next_month,
            bg=p["btn_bg"],
            fg=p["fg"],
            activebackground=p["btn_active"],
            activeforeground=p["fg"],
            relief=tk.FLAT,
            padx=8,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        days_header = tk.Frame(container, bg=p["panel_bg"])
        days_header.pack(fill=tk.X)
        for col_idx, day_name in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")):
            tk.Label(
                days_header,
                text=day_name,
                width=4,
                bg=p["panel_bg"],
                fg=p["muted_fg"],
                font=("Segoe UI", 8, "bold"),
            ).grid(row=0, column=col_idx, padx=1, pady=1)

        self.grid_frame = tk.Frame(container, bg=p["panel_bg"])
        self.grid_frame.pack(fill=tk.BOTH, expand=True, pady=(2, 8))

        footer = tk.Frame(container, bg=p["panel_bg"])
        footer.pack(fill=tk.X)

        tk.Button(
            footer,
            text="Tonight",
            command=self._pick_today,
            bg=p["btn_bg"],
            fg=p["fg"],
            activebackground=p["btn_active"],
            activeforeground=p["fg"],
            relief=tk.FLAT,
            font=("Segoe UI", 8),
            padx=10,
            cursor="hand2",
        ).pack(side=tk.LEFT)

        tk.Button(
            footer,
            text="Cancel",
            command=self.destroy,
            bg=p["btn_bg"],
            fg=p["fg"],
            activebackground=p["btn_active"],
            activeforeground=p["fg"],
            relief=tk.FLAT,
            font=("Segoe UI", 8),
            padx=10,
            cursor="hand2",
        ).pack(side=tk.RIGHT)

    def _prev_month(self):
        if self.view_month == 1:
            self.view_month = 12
            self.view_year -= 1
        else:
            self.view_month -= 1
        self._render_calendar()

    def _next_month(self):
        if self.view_month == 12:
            self.view_month = 1
            self.view_year += 1
        else:
            self.view_month += 1
        self._render_calendar()

    def _pick_today(self):
        chosen = datetime.now().date().strftime("%Y-%m-%d")
        self.destroy()
        self.on_select(chosen)

    def _pick_day(self, day_num: int):
        chosen = f"{self.view_year:04d}-{self.view_month:02d}-{day_num:02d}"
        self.destroy()
        self.on_select(chosen)

    def _render_calendar(self):
        for child in self.grid_frame.winfo_children():
            child.destroy()

        p = self.palette
        self.month_label.configure(text=f"{calendar.month_name[self.view_month]} {self.view_year}")
        today = datetime.now().date()

        cal = calendar.Calendar(firstweekday=0)
        for row_idx, week in enumerate(cal.monthdayscalendar(self.view_year, self.view_month)):
            for col_idx, day_num in enumerate(week):
                if day_num == 0:
                    tk.Label(self.grid_frame, text="", width=4, bg=p["panel_bg"]).grid(
                        row=row_idx, column=col_idx, padx=1, pady=1
                    )
                    continue

                is_selected = (
                    self.view_year == self.selected_date.year
                    and self.view_month == self.selected_date.month
                    and day_num == self.selected_date.day
                )
                is_today = (
                    self.view_year == today.year
                    and self.view_month == today.month
                    and day_num == today.day
                )

                bg_col = p["select_bg"] if is_selected else (p["btn_bg"] if is_today else p["field_bg"])
                fg_col = p["select_fg"] if is_selected else p["fg"]
                font_spec = ("Segoe UI", 8, "bold") if (is_selected or is_today) else ("Segoe UI", 8)

                btn = tk.Button(
                    self.grid_frame,
                    text=str(day_num),
                    width=3,
                    bg=bg_col,
                    fg=fg_col,
                    activebackground=p["select_bg"],
                    activeforeground=p["select_fg"],
                    relief=tk.FLAT,
                    font=font_spec,
                    cursor="hand2",
                    command=lambda d=day_num: self._pick_day(d),
                )
                btn.grid(row=row_idx, column=col_idx, padx=1, pady=1)


class SmartTargetPlannerFrame(ttk.Frame):
    """
    Two-Pane Side-by-Side Night Planner:
    - Left Pane: Suggested Top targets + all remaining visible targets from the selected catalog source.
    - Right Pane: Tonight's Acquisition Plan with in-place Rig assignment, FOV preview, and N.I.N.A. / .ics export.
    """

    def __init__(self, parent, db: LogbookDatabase, config_manager: ConfigManager, on_session_planned=None):
        super().__init__(parent, padding=10)
        self.db = db
        self.config_manager = config_manager
        self.on_session_planned = on_session_planned

        self.catalog_path = Path(self.db.db_path).resolve().parent / "openngc.csv"
        self.local_catalog_entries: list[dict] = load_openngc_catalog(self.catalog_path)
        self.online_catalog_cache: list[dict] | None = None

        self.rig_profiles: list[RigOpticalProfile] = []
        self.rig_check_vars: dict[int, tk.BooleanVar] = {}
        self.rig_by_name: dict[str, RigOpticalProfile] = {}

        # Left pane data (all visible targets for the night, suggested ones flagged)
        self.all_visible_pool: list[TargetRecommendation] = []
        self.filtered_left_pool: list[TargetRecommendation] = []
        self.lookup_by_rig_and_target: dict[tuple[int, str], TargetRecommendation] = {}

        # Right pane data (user's curated plan for tonight)
        self.planned_items: list[TargetRecommendation] = []

        today_str = datetime.now().strftime("%Y-%m-%d")
        self.date_var = tk.StringVar(value=today_str)
        self.lat_var = tk.StringVar(value=str(self.config_manager.data.get("obs_lat", 0.0)))
        self.lon_var = tk.StringVar(value=str(self.config_manager.data.get("obs_lon", 0.0)))
        self.min_alt_var = tk.StringVar(value=str(self.config_manager.data.get("min_altitude_deg", 25.0)))
        self.top_n_var = tk.StringVar(value="5")
        self.source_var = tk.StringVar(value=CATALOG_SOURCES[0])

        # Left pane filter variables
        self.left_search_var = tk.StringVar()
        self.only_suggested_var = tk.BooleanVar(value=False)

        # Right pane in-place rig assignment variable
        self.assign_rig_var = tk.StringVar()

        self.catalog_status_var = tk.StringVar(value="")
        self.night_summary_var = tk.StringVar(value="Select rigs, catalog source, and click 'Load Targets & Suggestions'.")

        self._build_ui()
        self._update_catalog_status_label()
        self.reload_rigs()

    def _current_theme(self) -> str:
        return self.config_manager.data.get("theme", "System")

    def _build_styled_menu(self) -> tk.Menu:
        palette = get_theme_palette(self._current_theme())
        return tk.Menu(
            self,
            tearoff=0,
            bg=palette["panel_bg"],
            fg=palette["fg"],
            activebackground=palette["select_bg"],
            activeforeground=palette["select_fg"],
        )

    def _update_catalog_status_label(self, total_candidates: int | None = None):
        src = self.source_var.get()
        suffix = f" — {total_candidates:,} total candidates" if total_candidates is not None else ""

        if src.startswith("Local CSV"):
            if self.local_catalog_entries:
                self.catalog_status_var.set(f"Active: Local CSV ({len(self.local_catalog_entries):,} DSOs){suffix}")
            else:
                self.catalog_status_var.set(f"Active: Local CSV (Not downloaded){suffix}")
        elif src.startswith("Online"):
            if self.online_catalog_cache is not None:
                self.catalog_status_var.set(f"Active: Online Catalog ({len(self.online_catalog_cache):,} DSOs){suffix}")
            else:
                self.catalog_status_var.set("Active: Online Catalog (will fetch on load)")
        else:
            self.catalog_status_var.set(f"Active: Logbook Targets Only{suffix}")

    def _build_ui(self):
        # --- TOP CONFIGURATION BAR ---
        cfg_frame = ttk.LabelFrame(self, text="Observation Night, Site & Catalog Source", padding=8)
        cfg_frame.pack(fill=tk.X, pady=(0, 8))

        row1 = ttk.Frame(cfg_frame)
        row1.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(row1, text="Night Date:").pack(side=tk.LEFT)
        date_box = ttk.Frame(row1)
        date_box.pack(side=tk.LEFT, padx=(4, 10))

        ttk.Button(date_box, text="◄", width=2, command=lambda: self._shift_night_date(-1)).pack(side=tk.LEFT)
        self.date_entry = ttk.Entry(date_box, textvariable=self.date_var, width=11, justify=tk.CENTER)
        self.date_entry.pack(side=tk.LEFT, padx=2)
        self.btn_date_picker = ttk.Button(date_box, text="📅", width=3, command=self._open_date_picker)
        self.btn_date_picker.pack(side=tk.LEFT)
        ttk.Button(date_box, text="►", width=2, command=lambda: self._shift_night_date(1)).pack(side=tk.LEFT, padx=(2, 0))

        ttk.Label(row1, text="Lat (°):").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.lat_var, width=8).pack(side=tk.LEFT, padx=(3, 8))

        ttk.Label(row1, text="Lon (°):").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.lon_var, width=8).pack(side=tk.LEFT, padx=(3, 6))

        ttk.Button(row1, text="Detect Location...", command=self._detect_location).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Label(row1, text="Min Alt (°):").pack(side=tk.LEFT)
        ttk.Entry(row1, textvariable=self.min_alt_var, width=5).pack(side=tk.LEFT, padx=(3, 10))

        plan_box = ttk.Frame(row1)
        plan_box.pack(side=tk.RIGHT)

        ttk.Label(plan_box, text="Highlight Top N / Rig:").pack(side=tk.LEFT)
        ttk.Spinbox(
            plan_box,
            from_=1,
            to=25,
            textvariable=self.top_n_var,
            width=4,
        ).pack(side=tk.LEFT, padx=(4, 8))

        self.btn_plan = ttk.Button(plan_box, text="Load Targets & Suggestions", command=self._run_planner)
        self.btn_plan.pack(side=tk.LEFT)

        # Row 2: Active Rigs Strip
        self.rigs_strip = ttk.Frame(cfg_frame)
        self.rigs_strip.pack(fill=tk.X, pady=(2, 4))

        # Row 3: Catalog Source & Night Summary
        row3 = ttk.Frame(cfg_frame)
        row3.pack(fill=tk.X, pady=(4, 0))

        ttk.Label(row3, text="Catalog Source:").pack(side=tk.LEFT)
        src_combo = ttk.Combobox(
            row3,
            textvariable=self.source_var,
            values=list(CATALOG_SOURCES),
            state="readonly",
            width=28,
        )
        src_combo.pack(side=tk.LEFT, padx=(4, 8))
        src_combo.bind("<<ComboboxSelected>>", lambda _e: self._update_catalog_status_label())

        self.btn_download_cat = ttk.Button(
            row3,
            text="Download Local CSV",
            command=self._download_catalog,
        )
        self.btn_download_cat.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Label(row3, textvariable=self.catalog_status_var, font=("Segoe UI", 8)).pack(side=tk.LEFT)
        ttk.Label(row3, textvariable=self.night_summary_var, font=("Segoe UI", 9, "bold")).pack(side=tk.RIGHT)

        # --- MAIN WORKSPACE: LEFT (CATALOG + SUGGESTIONS) | CENTER TRANSFER | RIGHT (TONIGHT'S PLAN + FOV) ---
        workspace = ttk.Frame(self)
        workspace.pack(fill=tk.BOTH, expand=True)

        # 1. LEFT PANE: AVAILABLE & SUGGESTED TARGETS
        left_panel = ttk.LabelFrame(workspace, text="1. Available & Suggested Targets (Right-click or 2x click to Add)", padding=8)
        left_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        l_filter = ttk.Frame(left_panel)
        l_filter.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(l_filter, text="Filter:").pack(side=tk.LEFT)
        s_entry = ttk.Entry(l_filter, textvariable=self.left_search_var, width=20)
        s_entry.pack(side=tk.LEFT, padx=(4, 10))
        s_entry.bind("<KeyRelease>", lambda _e: self._render_left_table())

        ttk.Checkbutton(
            l_filter,
            text="Only Top Suggestions (★)",
            variable=self.only_suggested_var,
            command=self._render_left_table,
        ).pack(side=tk.LEFT)

        self.left_count_var = tk.StringVar(value="0 targets")
        ttk.Label(l_filter, textvariable=self.left_count_var, font=("Segoe UI", 8)).pack(side=tk.RIGHT)

        l_table_frame = ttk.Frame(left_panel)
        l_table_frame.pack(fill=tk.BOTH, expand=True)

        l_cols = ("tag", "target", "type", "best_rig", "hours", "max_alt", "moon", "score")
        self.left_tree = ttk.Treeview(l_table_frame, columns=l_cols, show="headings", selectmode="extended")
        l_headers = {
            "tag": ("Pick", 58),
            "target": ("Target", 150),
            "type": ("Type", 105),
            "best_rig": ("Best Fit Rig", 115),
            "hours": ("Vis (h)", 54),
            "max_alt": ("Alt", 46),
            "moon": ("Moon", 50),
            "score": ("Score", 48),
        }
        for col, (title, width) in l_headers.items():
            self.left_tree.heading(col, text=title)
            self.left_tree.column(
                col,
                width=width,
                anchor=tk.CENTER if col in ("tag", "hours", "max_alt", "moon", "score") else tk.W,
            )

        l_vsb = ttk.Scrollbar(l_table_frame, orient="vertical", command=self.left_tree.yview)
        self.left_tree.configure(yscrollcommand=l_vsb.set)
        self.left_tree.grid(row=0, column=0, sticky=tk.NSEW)
        l_vsb.grid(row=0, column=1, sticky=tk.NS)
        l_table_frame.rowconfigure(0, weight=1)
        l_table_frame.columnconfigure(0, weight=1)

        rclick_event = "<Button-2>" if sys.platform == "darwin" else "<Button-3>"
        self.left_tree.bind("<<TreeviewSelect>>", self._on_left_select)
        self.left_tree.bind("<Double-1>", self._on_left_double_click)
        self.left_tree.bind(rclick_event, self._on_left_right_click)
        self.left_tree.bind("<Control-a>", self._select_all_left)
        self.left_tree.bind("<Control-A>", self._select_all_left)

        # 2. CENTER TRANSFER STRIP
        mid_strip = ttk.Frame(workspace, padding=(6, 0))
        mid_strip.pack(side=tk.LEFT, fill=tk.Y)

        ttk.Frame(mid_strip).pack(expand=True)
        ttk.Button(mid_strip, text="Add →", width=11, command=self._move_selected_left_to_right).pack(pady=4)
        ttk.Button(mid_strip, text="Add All ★ →", width=11, command=self._move_all_suggested_to_right).pack(pady=4)
        ttk.Button(mid_strip, text="← Remove", width=11, command=self._remove_selected_from_right).pack(pady=(16, 4))
        ttk.Frame(mid_strip).pack(expand=True)

        # 3. RIGHT PANE: TONIGHT'S PLAN (IN-PLACE RIG ASSIGNMENT) + FOV PREVIEW + EXPORTS
        right_panel = ttk.LabelFrame(workspace, text="2. Tonight's Acquisition Plan (Right-click for Rig / Remove)", padding=8)
        right_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        r_toolbar = ttk.Frame(right_panel)
        r_toolbar.pack(fill=tk.X, pady=(0, 6))

        ttk.Label(r_toolbar, text="Assign Rig:").pack(side=tk.LEFT)
        self.rig_assign_combo = ttk.Combobox(
            r_toolbar,
            textvariable=self.assign_rig_var,
            state="readonly",
            width=22,
        )
        self.rig_assign_combo.pack(side=tk.LEFT, padx=(4, 6))
        self.rig_assign_combo.bind("<<ComboboxSelected>>", self._on_assign_rig_changed)

        ttk.Button(r_toolbar, text="▲", width=3, command=lambda: self._move_plan_item(-1)).pack(side=tk.LEFT, padx=(4, 2))
        ttk.Button(r_toolbar, text="▼", width=3, command=lambda: self._move_plan_item(1)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(r_toolbar, text="Clear Plan", command=self._clear_right_plan).pack(side=tk.RIGHT)

        r_table_frame = ttk.Frame(right_panel)
        r_table_frame.pack(fill=tk.BOTH, expand=True)

        r_cols = ("order", "target", "rig", "filter", "window", "fov_pct", "score")
        self.right_tree = ttk.Treeview(r_table_frame, columns=r_cols, show="headings", selectmode="extended")
        r_headers = {
            "order": ("#", 30),
            "target": ("Target", 145),
            "rig": ("Assigned Rig (2x click)", 150),
            "filter": ("Filter", 75),
            "window": ("Window (UTC)", 100),
            "fov_pct": ("FOV %", 54),
            "score": ("Score", 48),
        }
        for col, (title, width) in r_headers.items():
            self.right_tree.heading(col, text=title)
            self.right_tree.column(
                col,
                width=width,
                anchor=tk.CENTER if col in ("order", "window", "fov_pct", "score") else tk.W,
            )

        r_vsb = ttk.Scrollbar(r_table_frame, orient="vertical", command=self.right_tree.yview)
        self.right_tree.configure(yscrollcommand=r_vsb.set)
        self.right_tree.grid(row=0, column=0, sticky=tk.NSEW)
        r_vsb.grid(row=0, column=1, sticky=tk.NS)
        r_table_frame.rowconfigure(0, weight=1)
        r_table_frame.columnconfigure(0, weight=1)

        self.right_tree.bind("<<TreeviewSelect>>", self._on_right_select)
        self.right_tree.bind("<Double-1>", self._on_right_double_click)
        self.right_tree.bind(rclick_event, self._on_right_right_click)
        self.right_tree.bind("<Delete>", lambda _e: self._remove_selected_from_right())
        self.right_tree.bind("<Control-a>", self._select_all_right)
        self.right_tree.bind("<Control-A>", self._select_all_right)

        # Bottom of Right Pane: Compact FOV Preview + Export / Save Buttons
        preview_box = ttk.Frame(right_panel, padding=(0, 8, 0, 0))
        preview_box.pack(fill=tk.X)

        self.fov_canvas = tk.Canvas(
            preview_box, width=210, height=145, bg="#141820", highlightthickness=1, highlightbackground="#3f3f46"
        )
        self.fov_canvas.pack(side=tk.LEFT, padx=(0, 10))

        info_and_actions = ttk.Frame(preview_box)
        info_and_actions.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.sel_title_var = tk.StringVar(value="Select a target to inspect FOV")
        ttk.Label(info_and_actions, textvariable=self.sel_title_var, font=("Segoe UI", 9, "bold")).pack(anchor=tk.W)

        self.sel_specs_var = tk.StringVar(value="")
        ttk.Label(info_and_actions, textvariable=self.sel_specs_var, wraplength=320, justify=tk.LEFT, font=("Segoe UI", 8)).pack(
            anchor=tk.W, pady=(2, 8)
        )

        export_row = ttk.Frame(info_and_actions)
        export_row.pack(fill=tk.X, side=tk.BOTTOM)

        ttk.Button(
            export_row,
            text="+ Save Plan to Logbook",
            command=self._save_plan_to_logbook,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            export_row,
            text="Export N.I.N.A. (.json)...",
            command=self._export_nina_sequence,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(
            export_row,
            text="Export Calendar (.ics)...",
            command=self._export_calendar_ics,
        ).pack(side=tk.LEFT)

    # =========================================================================
    # DATE PICKER & DATE STEPPING HELPERS
    # =========================================================================
    def _open_date_picker(self):
        DatePickerPopup(
            self,
            self.date_entry,
            self._current_theme(),
            self.date_var.get(),
            on_select=self._on_date_picked,
        )

    def _on_date_picked(self, new_date_str: str):
        self.date_var.set(new_date_str)
        if self.all_visible_pool:
            self._run_planner()

    def _shift_night_date(self, delta_days: int):
        try:
            dt = datetime.strptime(self.date_var.get().strip(), "%Y-%m-%d")
        except ValueError:
            dt = datetime.now()
        new_dt = dt + timedelta(days=delta_days)
        self.date_var.set(new_dt.strftime("%Y-%m-%d"))
        if self.all_visible_pool:
            self._run_planner()

    # =========================================================================
    # LEFT PANE RENDERING, CONTEXT MENU & TRANSFER TO RIGHT PANE
    # =========================================================================
    def _select_all_left(self, _event=None):
        items = self.left_tree.get_children()
        if items:
            self.left_tree.selection_set(items)
        return "break"

    def _render_left_table(self):
        for item in self.left_tree.get_children():
            self.left_tree.delete(item)

        query = self.left_search_var.get().strip().lower()
        only_sug = self.only_suggested_var.get()
        self.filtered_left_pool = []

        for rec in self.all_visible_pool:
            if only_sug and not rec.is_suggested:
                continue
            haystack = f"{rec.canonical_name} {rec.common_name} {rec.target_type} {rec.rig.rig_name}".lower()
            if query and query not in haystack:
                continue
            self.filtered_left_pool.append(rec)

        for idx, rec in enumerate(self.filtered_left_pool):
            tag_str = "★ Top" if rec.is_suggested else "Catalog"
            display_target = f"{rec.canonical_name} ({rec.common_name})" if rec.common_name else rec.canonical_name
            self.left_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    tag_str,
                    display_target,
                    rec.target_type,
                    rec.rig.rig_name,
                    f"{rec.useful_hours:.1f}h",
                    f"{rec.max_alt_deg:.0f}°",
                    f"{rec.moon_sep_deg:.0f}°",
                    f"{rec.score:.0f}",
                ),
            )

        self.left_count_var.set(f"{len(self.filtered_left_pool):,} visible")

    def _on_left_select(self, _event=None):
        sel = self.left_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.filtered_left_pool):
            self._show_target_preview(self.filtered_left_pool[idx])

    def _on_left_double_click(self, event):
        if self.left_tree.identify_region(event.x, event.y) == "cell":
            self._move_selected_left_to_right()

    def _on_left_right_click(self, event):
        row_id = self.left_tree.identify_row(event.y)
        if row_id and row_id not in self.left_tree.selection():
            self.left_tree.selection_set(row_id)
            self._on_left_select()

        sel = self.left_tree.selection()
        all_items = self.left_tree.get_children()
        if not all_items:
            return

        menu = self._build_styled_menu()

        if sel:
            count_suffix = f" ({len(sel)})" if len(sel) > 1 else ""
            menu.add_command(
                label=f"Add to Plan{count_suffix} →",
                command=self._move_selected_left_to_right,
            )

            active_rigs = [p for p in self.rig_profiles if self.rig_check_vars.get(p.rig_id) and self.rig_check_vars[p.rig_id].get()]
            if active_rigs:
                rig_sub = self._build_styled_menu()
                for prof in active_rigs:
                    rig_sub.add_command(
                        label=f"{prof.rig_name} ({prof.filter_name})",
                        command=lambda r_id=prof.rig_id: self._move_selected_left_to_right(override_rig_id=r_id),
                    )
                menu.add_cascade(label=f"Add to Plan with Rig{count_suffix}", menu=rig_sub)

            menu.add_separator()

        menu.add_command(label="Add All ★ Top Suggestions to Plan", command=self._move_all_suggested_to_right)
        menu.add_command(label="Select All", command=self._select_all_left)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _move_selected_left_to_right(self, override_rig_id: int | None = None):
        sel = self.left_tree.selection()
        if not sel:
            return
        added = 0
        for item_id in sel:
            idx = int(item_id)
            if 0 <= idx < len(self.filtered_left_pool):
                rec = self.filtered_left_pool[idx]
                if override_rig_id is not None:
                    alt_rec = self.lookup_by_rig_and_target.get((override_rig_id, rec.canonical_name.lower()))
                    if alt_rec:
                        rec = alt_rec
                self.planned_items.append(rec)
                added += 1
        if added:
            self._render_right_table(select_idx=len(self.planned_items) - 1)

    def _move_all_suggested_to_right(self):
        existing_keys = {(r.rig.rig_id, r.canonical_name.lower()) for r in self.planned_items}
        added = 0
        for rec in self.all_visible_pool:
            if not rec.is_suggested:
                continue
            key = (rec.rig.rig_id, rec.canonical_name.lower())
            if key not in existing_keys:
                self.planned_items.append(rec)
                existing_keys.add(key)
                added += 1
        if added:
            self._render_right_table(select_idx=0)

    # =========================================================================
    # RIGHT PANE: IN-PLACE RIG ASSIGNMENT, REORDERING & CONTEXT MENU
    # =========================================================================
    def _select_all_right(self, _event=None):
        items = self.right_tree.get_children()
        if items:
            self.right_tree.selection_set(items)
        return "break"

    def _render_right_table(self, select_idx: int = 0):
        for item in self.right_tree.get_children():
            self.right_tree.delete(item)

        for idx, rec in enumerate(self.planned_items):
            display_target = f"{rec.canonical_name} ({rec.common_name})" if rec.common_name else rec.canonical_name
            win_str = f"{rec.window_start_dt.strftime('%H:%M')}–{rec.window_end_dt.strftime('%H:%M')}"
            self.right_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    idx + 1,
                    display_target,
                    rec.rig.rig_name,
                    rec.rig.filter_name,
                    win_str,
                    f"{int(rec.fov_fill_pct)}%",
                    f"{rec.score:.0f}",
                ),
            )

        if self.planned_items and 0 <= select_idx < len(self.planned_items):
            self.right_tree.selection_set(str(select_idx))
            self._on_right_select()
        elif not self.planned_items:
            self.assign_rig_var.set("")

    def _on_right_select(self, _event=None):
        sel = self.right_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.planned_items):
            rec = self.planned_items[idx]
            self.assign_rig_var.set(rec.rig.rig_name)
            self._show_target_preview(rec)

    def _on_assign_rig_changed(self, _event=None):
        """Re-assigns the chosen rig in-place for all selected rows in Tonight's Plan and updates FOV/Score."""
        sel = self.right_tree.selection()
        new_rig = self.rig_by_name.get(self.assign_rig_var.get())
        if not sel or not new_rig:
            return

        for item_id in sel:
            idx = int(item_id)
            if not (0 <= idx < len(self.planned_items)):
                continue
            old_rec = self.planned_items[idx]
            updated_rec = self.lookup_by_rig_and_target.get((new_rig.rig_id, old_rec.canonical_name.lower()))
            if updated_rec:
                self.planned_items[idx] = updated_rec

        self._render_right_table(select_idx=int(sel[0]))
        self.right_tree.selection_set(sel)

    def _on_right_double_click(self, event):
        """Cycles to the next active rig when double-clicking a row in Tonight's Plan."""
        if self.right_tree.identify_region(event.x, event.y) != "cell":
            return
        row_id = self.right_tree.identify_row(event.y)
        if not row_id or len(self.rig_profiles) < 2:
            return
        idx = int(row_id)
        if not (0 <= idx < len(self.planned_items)):
            return

        cur_rig_id = self.planned_items[idx].rig.rig_id
        rig_ids = [r.rig_id for r in self.rig_profiles]
        if cur_rig_id in rig_ids:
            next_rig_id = rig_ids[(rig_ids.index(cur_rig_id) + 1) % len(rig_ids)]
            updated_rec = self.lookup_by_rig_and_target.get(
                (next_rig_id, self.planned_items[idx].canonical_name.lower())
            )
            if updated_rec:
                self.planned_items[idx] = updated_rec
                self._render_right_table(select_idx=idx)

    def _on_right_right_click(self, event):
        row_id = self.right_tree.identify_row(event.y)
        if row_id and row_id not in self.right_tree.selection():
            self.right_tree.selection_set(row_id)
            self._on_right_select()

        sel = self.right_tree.selection()
        all_items = self.right_tree.get_children()
        if not all_items:
            return

        menu = self._build_styled_menu()

        if sel:
            count_suffix = f" ({len(sel)})" if len(sel) > 1 else ""

            rig_submenu = self._build_styled_menu()
            for prof in self.rig_profiles:
                rig_submenu.add_command(
                    label=f"{prof.rig_name} ({prof.filter_name})",
                    command=lambda r_name=prof.rig_name: self._assign_rig_via_menu(r_name),
                )

            menu.add_cascade(label=f"Assign Rig{count_suffix}", menu=rig_submenu)
            if len(sel) == 1:
                menu.add_separator()
                menu.add_command(label="Move Up", command=lambda: self._move_plan_item(-1))
                menu.add_command(label="Move Down", command=lambda: self._move_plan_item(1))
            menu.add_separator()
            menu.add_command(label=f"Remove from Plan{count_suffix}", command=self._remove_selected_from_right)
            menu.add_separator()

        menu.add_command(label="Select All", command=self._select_all_right)
        menu.add_command(label="Clear Entire Plan", command=self._clear_right_plan)

        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _assign_rig_via_menu(self, rig_name: str):
        self.assign_rig_var.set(rig_name)
        self._on_assign_rig_changed()

    def _move_plan_item(self, direction: int):
        sel = self.right_tree.selection()
        if len(sel) != 1:
            return
        idx = int(sel[0])
        new_idx = idx + direction
        if 0 <= new_idx < len(self.planned_items):
            self.planned_items[idx], self.planned_items[new_idx] = (
                self.planned_items[new_idx],
                self.planned_items[idx],
            )
            self._render_right_table(select_idx=new_idx)

    def _remove_selected_from_right(self):
        sel = self.right_tree.selection()
        if not sel:
            return
        indices = sorted((int(item_id) for item_id in sel), reverse=True)
        for idx in indices:
            if 0 <= idx < len(self.planned_items):
                self.planned_items.pop(idx)
        next_idx = min(indices[-1], len(self.planned_items) - 1) if self.planned_items else -1
        self._render_right_table(select_idx=next_idx)

    def _clear_right_plan(self):
        self.planned_items.clear()
        self._render_right_table(select_idx=-1)

    # =========================================================================
    # FOV PREVIEW RENDERER
    # =========================================================================
    def _show_target_preview(self, rec: TargetRecommendation):
        title = f"{rec.canonical_name} ({rec.common_name})" if rec.common_name else rec.canonical_name
        self.sel_title_var.set(title)
        self.sel_specs_var.set(
            f"Rig: {rec.rig.rig_name} ({rec.rig.fov_w_arcmin:.0f}'×{rec.rig.fov_h_arcmin:.0f}', {rec.rig.pixel_scale_arcsec}\"/px)\n"
            f"Size: {rec.major_arcmin:.1f}'×{rec.minor_arcmin:.1f}' | RA {rec.ra_deg:.2f}°, DEC {rec.dec_deg:.2f}°\n"
            f"{rec.reason_summary}"
        )

        c = self.fov_canvas
        c.delete("all")
        cw, ch = 210, 145
        margin = 18
        scale = min((cw - 2 * margin) / max(1.0, rec.rig.fov_w_arcmin), (ch - 2 * margin) / max(1.0, rec.rig.fov_h_arcmin))

        rect_w = rec.rig.fov_w_arcmin * scale
        rect_h = rec.rig.fov_h_arcmin * scale
        cx, cy = cw / 2.0, ch / 2.0

        c.create_rectangle(
            cx - rect_w / 2.0,
            cy - rect_h / 2.0,
            cx + rect_w / 2.0,
            cy + rect_h / 2.0,
            outline="#4ea1ff",
            width=2,
        )
        obj_rx = max(3.0, (rec.major_arcmin * scale) / 2.0)
        obj_ry = max(3.0, (rec.minor_arcmin * scale) / 2.0)
        c.create_oval(
            cx - obj_rx,
            cy - obj_ry,
            cx + obj_rx,
            cy + obj_ry,
            outline="#ff9f43",
            fill="#3a2818",
            width=2,
        )

    # =========================================================================
    # LOCATION, CATALOG & PLANNER EXECUTION
    # =========================================================================
    def _detect_location(self):
        try:
            lat, lon, source = detect_system_coordinates()
            self.lat_var.set(str(lat))
            self.lon_var.set(str(lon))
            self.config_manager.save({"obs_lat": lat, "obs_lon": lon})
            messagebox.showinfo(
                "Location Detected",
                f"Coordinates acquired via {source}:\n\nLatitude: {lat}°\nLongitude: {lon}°",
                parent=self,
            )
        except Exception as exc:
            messagebox.showwarning("Location Unavailable", str(exc), parent=self)

    def _download_catalog(self):
        if not messagebox.askyesno(
            "Download DSO Catalog",
            "Download the OpenNGC deep-sky catalog (~13,000 Messier/NGC/IC objects) from GitHub?",
            parent=self,
        ):
            return

        self.btn_download_cat.configure(state="disabled")
        self.catalog_status_var.set("Downloading OpenNGC CSV...")

        def worker():
            try:
                count = download_openngc_catalog(self.catalog_path)
                self.after(0, lambda: self._on_catalog_downloaded(count, None))
            except Exception as exc:
                err_msg = str(exc)
                self.after(0, lambda err=err_msg: self._on_catalog_downloaded(0, err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_catalog_downloaded(self, count: int, error_msg: str | None):
        self.btn_download_cat.configure(state="normal")
        if error_msg:
            self.catalog_status_var.set("CSV download failed.")
            messagebox.showerror("Download Error", f"Could not download OpenNGC catalog:\n{error_msg}", parent=self)
            return

        self.local_catalog_entries = load_openngc_catalog(self.catalog_path)
        self._update_catalog_status_label()
        messagebox.showinfo(
            "Catalog Ready",
            f"Successfully downloaded and indexed {len(self.local_catalog_entries):,} deep-sky objects.",
            parent=self,
        )

    def reload_rigs(self):
        """Refreshes the selectable rigs list and in-place rig assignment dropdown."""
        for child in self.rigs_strip.winfo_children():
            child.destroy()

        raw_rigs = self.db.get_rigs_full_specs()
        self.rig_profiles = [compute_rig_optical_profile(r) for r in raw_rigs]
        self.rig_by_name = {p.rig_name: p for p in self.rig_profiles}
        self.rig_assign_combo["values"] = [p.rig_name for p in self.rig_profiles]

        if not self.rig_profiles:
            ttk.Label(
                self.rigs_strip,
                text="No rigs configured yet. Create rigs in the 'Equipment & Rigs' tab first.",
            ).pack(side=tk.LEFT)
            return

        ttk.Label(self.rigs_strip, text="Active Rigs:", font=("Segoe UI", 9, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        for prof in self.rig_profiles:
            prev_state = self.rig_check_vars[prof.rig_id].get() if prof.rig_id in self.rig_check_vars else True
            var = tk.BooleanVar(value=prev_state)
            self.rig_check_vars[prof.rig_id] = var
            label = f"{prof.rig_name} ({prof.fov_w_arcmin:.0f}'×{prof.fov_h_arcmin:.0f}' | {prof.filter_name})"
            ttk.Checkbutton(self.rigs_strip, text=label, variable=var).pack(side=tk.LEFT, padx=(0, 12))

    def _run_planner(self):
        self.reload_rigs()
        selected_rigs = [p for p in self.rig_profiles if self.rig_check_vars.get(p.rig_id) and self.rig_check_vars[p.rig_id].get()]
        if not selected_rigs:
            messagebox.showwarning("No Rig Selected", "Select at least one active rig to load targets.", parent=self)
            return

        date_str = self.date_var.get().strip()
        try:
            datetime.strptime(date_str, "%Y-%m-%d")
            lat = float(self.lat_var.get().strip())
            lon = float(self.lon_var.get().strip())
            min_alt = float(self.min_alt_var.get().strip())
            top_n = int(self.top_n_var.get().strip())
            if top_n < 1 or top_n > 50:
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                "Invalid Parameters",
                "Check Night Date (YYYY-MM-DD), Lat, Lon, Min Alt, and Top N (1..50).",
                parent=self,
            )
            return

        self.config_manager.save({
            "obs_lat": lat,
            "obs_lon": lon,
            "min_altitude_deg": min_alt,
        })

        source_choice = self.source_var.get()

        if source_choice.startswith("Online") and self.online_catalog_cache is None:
            self.btn_plan.configure(state="disabled")
            self.catalog_status_var.set("Fetching online astronomical catalog...")
            self.night_summary_var.set("Querying online astronomical database...")

            def fetch_worker():
                try:
                    entries = fetch_online_simbad_catalog(min_size_arcmin=2.0)
                    self.after(
                        0,
                        lambda data=entries: self._on_simbad_loaded(
                            data, None, selected_rigs, date_str, lat, lon, min_alt, top_n
                        ),
                    )
                except Exception as exc:
                    err_msg = str(exc)
                    self.after(
                        0,
                        lambda err=err_msg: self._on_simbad_loaded(
                            [], err, selected_rigs, date_str, lat, lon, min_alt, top_n
                        ),
                    )

            threading.Thread(target=fetch_worker, daemon=True).start()
            return

        if source_choice.startswith("Local CSV"):
            base_catalog = self.local_catalog_entries
        elif source_choice.startswith("Online"):
            base_catalog = self.online_catalog_cache or []
        else:
            base_catalog = []

        self._compute_and_display(base_catalog, selected_rigs, date_str, lat, lon, min_alt, top_n)

    def _on_simbad_loaded(
        self,
        entries: list[dict],
        error_msg: str | None,
        selected_rigs: list[RigOpticalProfile],
        date_str: str,
        lat: float,
        lon: float,
        min_alt: float,
        top_n: int,
    ):
        self.btn_plan.configure(state="normal")
        if error_msg:
            self.catalog_status_var.set("Active: Online Catalog (fetch failed)")
            self.night_summary_var.set("Online catalog query failed.")
            messagebox.showerror("Online Catalog Error", f"Could not query online catalog:\n{error_msg}", parent=self)
            return

        self.online_catalog_cache = entries
        self._compute_and_display(entries, selected_rigs, date_str, lat, lon, min_alt, top_n)

    def _compute_and_display(
        self,
        base_catalog: list[dict],
        selected_rigs: list[RigOpticalProfile],
        date_str: str,
        lat: float,
        lon: float,
        min_alt: float,
        top_n: int,
    ):
        portfolio_rows = self.db.get_portfolio_summary()
        candidates = build_candidate_pool(base_catalog, portfolio_rows)
        self._update_catalog_status_label(len(candidates))

        if not candidates:
            if self.source_var.get().startswith("Local CSV"):
                if messagebox.askyesno(
                    "Local CSV Not Downloaded",
                    "Local OpenNGC CSV is not downloaded yet and no logbook targets have RA/DEC.\n\n"
                    "Download OpenNGC CSV now?",
                    parent=self,
                ):
                    self._download_catalog()
            else:
                messagebox.showinfo(
                    "No Targets",
                    "No targets with RA/DEC coordinates found in the selected source.",
                    parent=self,
                )
            return

        night_info = get_night_summary(date_str, lat, lon)
        self.night_summary_var.set(
            f"Darkness: {night_info['dark_start_utc']} → {night_info['dark_end_utc']} "
            f"({night_info['dark_hours']:.1f}h) | Moon: {night_info['moon_illum_pct']:.0f}%"
        )

        unified_list, lookup_map = evaluate_all_visible_targets(
            rigs=selected_rigs,
            candidates=candidates,
            night_info=night_info,
            lat_deg=lat,
            lon_deg=lon,
            min_alt_deg=min_alt,
            top_n_per_rig=top_n,
        )

        self.all_visible_pool = unified_list
        self.lookup_by_rig_and_target = lookup_map
        self._render_left_table()

        if self.filtered_left_pool:
            self.left_tree.selection_set("0")
            self._on_left_select()

    # =========================================================================
    # EXPORTS & LOGBOOK PERSISTENCE FOR TONIGHT'S PLAN (RIGHT PANE)
    # =========================================================================
    def _export_nina_sequence(self):
        if not self.planned_items:
            messagebox.showinfo("Empty Plan", "Add at least one target to Tonight's Plan first.", parent=self)
            return

        date_str = self.date_var.get().strip()
        chosen_file = filedialog.asksaveasfilename(
            title="Export N.I.N.A. Target Sequence (.json)",
            defaultextension=".json",
            initialfile=f"NINA_AstroPlan_{date_str}.json",
            filetypes=[("N.I.N.A. Sequence (*.json)", "*.json"), ("All Files", "*.*")],
            parent=self,
        )
        if not chosen_file:
            return

        try:
            export_recommendations_to_nina_sequence(self.planned_items, Path(chosen_file))
            messagebox.showinfo(
                "N.I.N.A. Sequence Exported",
                f"Exported {len(self.planned_items)} target(s) with J2000 coordinates to:\n{chosen_file}\n\n"
                "Load this file in N.I.N.A. Sequencer to configure exposures and start imaging.",
                parent=self,
            )
        except Exception as exc:
            messagebox.showerror("Export Error", f"Could not export N.I.N.A. file:\n{exc}", parent=self)

    def _export_calendar_ics(self):
        if not self.planned_items:
            messagebox.showinfo("Empty Plan", "Add at least one target to Tonight's Plan first.", parent=self)
            return

        date_str = self.date_var.get().strip()
        chosen_file = filedialog.asksaveasfilename(
            title="Export Night Plan to iCalendar (.ics)",
            defaultextension=".ics",
            initialfile=f"AstroPlan_{date_str}.ics",
            filetypes=[("iCalendar File (*.ics)", "*.ics"), ("All Files", "*.*")],
            parent=self,
        )
        if not chosen_file:
            return

        try:
            lat = float(self.lat_var.get().strip() or "0")
            lon = float(self.lon_var.get().strip() or "0")
            export_recommendations_to_ics(self.planned_items, Path(chosen_file), lat, lon)
            messagebox.showinfo(
                "Calendar Exported",
                f"Saved {len(self.planned_items)} planned target event(s) to:\n{chosen_file}",
                parent=self,
            )
        except Exception as exc:
            messagebox.showerror("Export Error", f"Could not export calendar file:\n{exc}", parent=self)

    def _save_plan_to_logbook(self):
        if not self.planned_items:
            messagebox.showinfo("Empty Plan", "Add at least one target to Tonight's Plan first.", parent=self)
            return

        added_names: list[str] = []
        last_target_id: int | None = None
        session_date = self.date_var.get().strip()

        for rec in self.planned_items:
            target_obj = self.db.get_or_create_target(
                rec.canonical_name,
                ra_deg=rec.ra_deg,
                dec_deg=rec.dec_deg,
                default_status="Planned",
            )
            if not target_obj.common_name and rec.common_name:
                target_obj.common_name = rec.common_name
            if target_obj.target_type == "Unknown" and rec.target_type:
                target_obj.target_type = rec.target_type
            self.db.save_target(target_obj)
            last_target_id = target_obj.id

            planned_frames = max(1, int((rec.useful_hours * 3600) // 300))
            planned_session = Session(
                target_id=target_obj.id,
                rig_id=rec.rig.rig_id,
                session_date=session_date,
                filter_name=rec.rig.filter_name,
                frame_count=planned_frames,
                exposure_sec=300.0,
                total_integration_sec=round(planned_frames * 300.0, 2),
                source_type="PLANNED",
                notes=f"Planned via Smart Planner ({rec.reason_summary})",
            )
            self.db.save_session(planned_session)
            added_names.append(f"{rec.canonical_name} [{rec.rig.rig_name}]")

        if self.on_session_planned:
            self.on_session_planned(last_target_id)

        summary_list = "\n".join(f"• {line}" for line in added_names)
        messagebox.showinfo(
            "Plan Saved to Logbook",
            f"Saved {len(added_names)} planned session(s) for {session_date}:\n\n{summary_list}",
            parent=self,
        )