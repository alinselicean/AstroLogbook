import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

if sys.platform == "win32":
    import winreg

VALID_THEMES = ("System", "Dark", "Light")

DEFAULT_EXCLUDE_KEYWORDS = [
    "starless",
    "starmask",
    "mixed",
    "graxpert",
    "stretched",
    "drizzle",
    "autocrop",
    "result_",
    "stacked",
]

DEFAULT_CONFIG = {
    "theme": "System",
    "default_fits_dir": "",
    "last_scan_dir": "",
    "exclude_keywords": list(DEFAULT_EXCLUDE_KEYWORDS),
    "min_total_exposure_min": 30.0,
}


def normalize_path(path_str: str) -> str:
    """Normalizes path separators to match the host OS."""
    cleaned = path_str.strip()
    return os.path.normpath(cleaned) if cleaned else ""


def parse_keywords_csv(raw_text: str) -> list[str]:
    """Splits a comma-separated string into unique, lowercase, non-empty keywords."""
    seen: set[str] = set()
    result: list[str] = []
    for part in raw_text.split(","):
        kw = part.strip().lower()
        if kw and kw not in seen:
            seen.add(kw)
            result.append(kw)
    return result


def detect_system_theme() -> str:
    """Detects the operating system theme preference ('Dark' or 'Light')."""
    if sys.platform == "win32":
        try:
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return "Light" if int(val) == 1 else "Dark"
        except Exception:
            return "Light"
    elif sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True,
                text=True,
                timeout=1,
            )
            if "Dark" in res.stdout:
                return "Dark"
        except Exception:
            pass
    return "Light"


def apply_windows_titlebar_theme(window: tk.Misc, is_dark: bool):
    """Applies immersive dark or light title bar styling on Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        value = ctypes.c_int(1 if is_dark else 0)
        for attr in (20, 19):
            res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
            )
            if res == 0:
                break
    except Exception:
        pass


def get_theme_palette(theme_setting: str) -> dict[str, str]:
    """Resolves 'System', 'Dark', or 'Light' into a concrete UI color dictionary."""
    resolved = detect_system_theme() if theme_setting == "System" else theme_setting
    if resolved == "Dark":
        return {
            "mode": "Dark",
            "bg": "#1e1e1e",
            "panel_bg": "#252526",
            "field_bg": "#2d2d30",
            "btn_bg": "#333337",
            "btn_active": "#3e3e42",
            "fg": "#e6e6e6",
            "muted_fg": "#9aa0a6",
            "border": "#3f3f46",
            "select_bg": "#264f78",
            "select_fg": "#ffffff",
            "tree_bg": "#1b1b1c",
            "heading_bg": "#2d2d30",
        }
    return {
        "mode": "Light",
        "bg": "#f0f0f0",
        "panel_bg": "#f0f0f0",
        "field_bg": "#ffffff",
        "btn_bg": "#e1e1e1",
        "btn_active": "#e5f1fb",
        "fg": "#000000",
        "muted_fg": "#555555",
        "border": "#adadad",
        "select_bg": "#0078d7",
        "select_fg": "#ffffff",
        "tree_bg": "#ffffff",
        "heading_bg": "#f0f0f0",
    }


def apply_ttk_theme(root: tk.Tk, theme_setting: str) -> dict[str, str]:
    """Configures ttk widget styles and root colors for Light or Dark mode."""
    palette = get_theme_palette(theme_setting)
    is_dark = palette["mode"] == "Dark"
    style = ttk.Style(root)

    if is_dark:
        if "clam" in style.theme_names():
            style.theme_use("clam")
    else:
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")

    root.configure(bg=palette["bg"])
    root.option_add("*TCombobox*Listbox.background", palette["field_bg"])
    root.option_add("*TCombobox*Listbox.foreground", palette["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", palette["select_bg"])
    root.option_add("*TCombobox*Listbox.selectForeground", palette["select_fg"])

    if is_dark:
        style.configure(".", background=palette["bg"], foreground=palette["fg"], bordercolor=palette["border"])
        style.configure("TFrame", background=palette["bg"])
        style.configure("TLabelframe", background=palette["bg"], bordercolor=palette["border"])
        style.configure("TLabelframe.Label", background=palette["bg"], foreground=palette["fg"])
        style.configure("TLabel", background=palette["bg"], foreground=palette["fg"])
        style.configure(
            "TNotebook",
            background=palette["bg"],
            bordercolor=palette["border"],
        )
        style.configure(
            "TNotebook.Tab",
            background=palette["panel_bg"],
            foreground=palette["muted_fg"],
            padding=(12, 5),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", palette["field_bg"]), ("active", palette["btn_active"])],
            foreground=[("selected", palette["fg"]), ("active", palette["fg"])],
        )
        style.configure(
            "TButton",
            background=palette["btn_bg"],
            foreground=palette["fg"],
            bordercolor=palette["border"],
            lightcolor=palette["btn_bg"],
            darkcolor=palette["btn_bg"],
            padding=(8, 3),
        )
        style.map(
            "TButton",
            background=[("disabled", "#252526"), ("pressed", "#007acc"), ("active", palette["btn_active"])],
            foreground=[("disabled", "#6e6e6e"), ("active", "#ffffff")],
        )
        style.configure(
            "TEntry",
            fieldbackground=palette["field_bg"],
            foreground=palette["fg"],
            insertcolor=palette["fg"],
            bordercolor=palette["border"],
        )
        style.configure(
            "TCombobox",
            fieldbackground=palette["field_bg"],
            background=palette["btn_bg"],
            foreground=palette["fg"],
            arrowcolor=palette["fg"],
            bordercolor=palette["border"],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", palette["field_bg"])],
            foreground=[("readonly", palette["fg"])],
            background=[("active", palette["btn_active"])],
        )
        style.configure(
            "TCheckbutton",
            background=palette["bg"],
            foreground=palette["fg"],
            indicatorcolor=palette["field_bg"],
            indicatorrelief="flat",
        )
        style.map(
            "TCheckbutton",
            background=[("active", palette["bg"])],
            indicatorcolor=[("selected", "#007acc"), ("active", palette["btn_active"])],
        )
        style.configure(
            "Treeview",
            background=palette["tree_bg"],
            fieldbackground=palette["tree_bg"],
            foreground=palette["fg"],
            bordercolor=palette["border"],
            rowheight=22,
        )
        style.map(
            "Treeview",
            background=[("selected", palette["select_bg"])],
            foreground=[("selected", palette["select_fg"])],
        )
        style.configure(
            "Treeview.Heading",
            background=palette["heading_bg"],
            foreground=palette["fg"],
            bordercolor=palette["border"],
            relief="flat",
        )
        style.map("Treeview.Heading", background=[("active", palette["btn_active"])])
    else:
        style.configure(
            "Treeview",
            background=palette["tree_bg"],
            fieldbackground=palette["tree_bg"],
            foreground=palette["fg"],
            rowheight=22,
        )
        style.map(
            "Treeview",
            background=[("selected", palette["select_bg"])],
            foreground=[("selected", palette["select_fg"])],
        )

    apply_windows_titlebar_theme(root, is_dark)
    return palette


class ConfigManager:
    """Loads and saves application settings in a local JSON file."""

    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.data = {
            "theme": "System",
            "default_fits_dir": "",
            "last_scan_dir": "",
            "exclude_keywords": list(DEFAULT_EXCLUDE_KEYWORDS),
            "min_total_exposure_min": 30.0,
        }
        self.load()

    def load(self) -> dict:
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except Exception:
                pass

        for key in ("default_fits_dir", "last_scan_dir"):
            if isinstance(self.data.get(key), str):
                self.data[key] = normalize_path(self.data[key])

        if self.data.get("theme") not in VALID_THEMES:
            self.data["theme"] = "System"

        raw_kw = self.data.get("exclude_keywords")
        if isinstance(raw_kw, list):
            self.data["exclude_keywords"] = [str(k).strip().lower() for k in raw_kw if str(k).strip()]
        elif isinstance(raw_kw, str):
            self.data["exclude_keywords"] = parse_keywords_csv(raw_kw)
        else:
            self.data["exclude_keywords"] = list(DEFAULT_EXCLUDE_KEYWORDS)

        try:
            min_exp = float(self.data.get("min_total_exposure_min", 30.0))
            self.data["min_total_exposure_min"] = max(0.0, min_exp)
        except (TypeError, ValueError):
            self.data["min_total_exposure_min"] = 30.0

        if not self.config_path.exists():
            self.save()
        return self.data

    def get_exclude_keywords(self) -> list[str]:
        kws = self.data.get("exclude_keywords")
        return list(kws) if isinstance(kws, list) else list(DEFAULT_EXCLUDE_KEYWORDS)

    def get_min_total_exposure_min(self) -> float:
        try:
            return max(0.0, float(self.data.get("min_total_exposure_min", 30.0)))
        except (TypeError, ValueError):
            return 30.0

    def save(self, new_data: dict | None = None):
        if new_data is not None:
            self.data.update(new_data)
        for key in ("default_fits_dir", "last_scan_dir"):
            if isinstance(self.data.get(key), str):
                self.data[key] = normalize_path(self.data[key])
        if self.data.get("theme") not in VALID_THEMES:
            self.data["theme"] = "System"
        if isinstance(self.data.get("exclude_keywords"), list):
            self.data["exclude_keywords"] = [
                str(k).strip().lower() for k in self.data["exclude_keywords"] if str(k).strip()
            ]
        try:
            self.data["min_total_exposure_min"] = max(0.0, float(self.data.get("min_total_exposure_min", 30.0)))
        except (TypeError, ValueError):
            self.data["min_total_exposure_min"] = 30.0
        self.config_path.write_text(json.dumps(self.data, indent=4), encoding="utf-8")


class SettingsDialog(tk.Toplevel):
    """Modal dialog for configuring application preferences."""

    def __init__(self, parent: tk.Tk, config_manager: ConfigManager, on_save_callback):
        super().__init__(parent)
        self.title("Settings")
        self.geometry("620x325")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.config_manager = config_manager
        self.on_save_callback = on_save_callback

        current_theme = self.config_manager.data.get("theme", "System")
        palette = get_theme_palette(current_theme)
        self.configure(bg=palette["bg"])
        apply_windows_titlebar_theme(self, palette["mode"] == "Dark")

        self.theme_var = tk.StringVar(value=current_theme)
        self.default_fits_var = tk.StringVar(value=self.config_manager.data.get("default_fits_dir", ""))
        self.exclude_kw_var = tk.StringVar(value=", ".join(self.config_manager.get_exclude_keywords()))
        self.min_exp_var = tk.StringVar(value=str(self.config_manager.get_min_total_exposure_min()))
        self._build_ui()

    def _build_ui(self):
        frame = ttk.Frame(self, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(frame, text="Default FITS Location:").grid(row=0, column=0, sticky=tk.W, pady=8)
        ttk.Entry(frame, textvariable=self.default_fits_var, width=46).grid(
            row=0, column=1, sticky=tk.W, padx=(10, 6), pady=8
        )
        ttk.Button(frame, text="Browse...", command=self._browse_fits_dir).grid(row=0, column=2, pady=8)

        ttk.Label(frame, text="Keywords to Exclude:").grid(row=1, column=0, sticky=tk.W, pady=(8, 2))
        ttk.Entry(frame, textvariable=self.exclude_kw_var, width=46).grid(
            row=1, column=1, sticky=tk.W, padx=(10, 6), pady=(8, 2)
        )
        ttk.Button(frame, text="Reset", command=self._reset_keywords).grid(row=1, column=2, pady=(8, 2))

        ttk.Label(
            frame,
            text="Comma-separated substrings ignored in FITS filenames or FILTER tags (e.g. starless, mixed).",
            font=("Segoe UI", 8),
        ).grid(row=2, column=1, columnspan=2, sticky=tk.W, padx=(10, 0), pady=(0, 8))

        ttk.Label(frame, text="Min Total Exposure (min):").grid(row=3, column=0, sticky=tk.W, pady=8)
        min_box = ttk.Frame(frame)
        min_box.grid(row=3, column=1, columnspan=2, sticky=tk.W, padx=(10, 0), pady=8)
        ttk.Entry(min_box, textvariable=self.min_exp_var, width=10).pack(side=tk.LEFT)
        ttk.Label(
            min_box,
            text="  Session groups shorter than this (e.g. 1-frame test shots) are auto-skipped.",
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)

        ttk.Label(frame, text="Appearance Theme:").grid(row=4, column=0, sticky=tk.W, pady=8)
        theme_combo = ttk.Combobox(
            frame,
            textvariable=self.theme_var,
            values=list(VALID_THEMES),
            state="readonly",
            width=18,
        )
        theme_combo.grid(row=4, column=1, sticky=tk.W, padx=(10, 0), pady=8)

        btn_frame = ttk.Frame(frame)
        btn_frame.grid(row=5, column=0, columnspan=3, sticky=tk.E, pady=(18, 0))

        ttk.Button(btn_frame, text="Save", command=self._save).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btn_frame, text="Cancel", command=self.destroy).pack(side=tk.LEFT)

    def _browse_fits_dir(self):
        current = self.default_fits_var.get().strip()
        initial = current if (current and os.path.isdir(current)) else str(Path.home())
        folder = filedialog.askdirectory(
            title="Select Default FITS Root Folder",
            initialdir=initial,
            parent=self,
        )
        if folder:
            self.default_fits_var.set(normalize_path(folder))

    def _reset_keywords(self):
        self.exclude_kw_var.set(", ".join(DEFAULT_EXCLUDE_KEYWORDS))

    def _save(self):
        selected_theme = self.theme_var.get().strip()
        if selected_theme not in VALID_THEMES:
            selected_theme = "System"

        try:
            min_exp = float(self.min_exp_var.get().strip() or "0")
            if min_exp < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Invalid Value", "Min Total Exposure must be 0 or a positive number.", parent=self)
            return

        keywords = parse_keywords_csv(self.exclude_kw_var.get())
        self.config_manager.save({
            "theme": selected_theme,
            "default_fits_dir": normalize_path(self.default_fits_var.get()),
            "exclude_keywords": keywords,
            "min_total_exposure_min": min_exp,
        })
        self.on_save_callback()
        self.destroy()