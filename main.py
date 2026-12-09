from pathlib import Path
import sys
import tkinter as tk
from tkinter import ttk
from config import ConfigManager, SettingsDialog, apply_ttk_theme
from database import LogbookDatabase
from planner_ui import SmartTargetPlannerFrame
from portfolio_ui import PortfolioLogbookFrame
from rig_manager_ui import RigManagerFrame

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent

DB_PATH = APP_DIR / "astro_logbook.db"
CONFIG_PATH = APP_DIR / "config.json"


class AstroLogbookApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Astro Session Logbook & Planner")
        self.root.geometry("1260x730")

        self.config_manager = ConfigManager(CONFIG_PATH)
        self.palette = apply_ttk_theme(self.root, self.config_manager.data.get("theme", "System"))

        self.db = LogbookDatabase(DB_PATH)
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        top_bar = ttk.Frame(self.root, padding=(8, 6, 8, 0))
        top_bar.pack(fill=tk.X)

        ttk.Label(
            top_bar,
            text="Astro Session Logbook & Multi-Rig Planner",
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        ttk.Button(top_bar, text="Settings...", command=self._open_settings).pack(side=tk.RIGHT)

        self.main_notebook = ttk.Notebook(self.root)
        self.main_notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        # Tab 1: Session Logbook
        self.logbook_frame = PortfolioLogbookFrame(self.main_notebook, self.db, self.config_manager)
        self.main_notebook.add(self.logbook_frame, text="Session Logbook")

        # Tab 2: Equipment & Rig Manager
        self.rig_manager = RigManagerFrame(self.main_notebook, self.db)
        self.main_notebook.add(self.rig_manager, text="Equipment & Rigs")

        # Tab 3: Smart Multi-Rig Target Planner
        self.planner_frame = SmartTargetPlannerFrame(
            self.main_notebook,
            self.db,
            self.config_manager,
            on_session_planned=self.logbook_frame.refresh_portfolio,
        )
        self.main_notebook.add(self.planner_frame, text="Target Planner")

        self.main_notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _on_tab_changed(self, _event=None):
        selected_tab = self.main_notebook.select()
        if selected_tab == str(self.planner_frame):
            self.planner_frame.reload_rigs()
        elif selected_tab == str(self.logbook_frame):
            self.logbook_frame.refresh_portfolio()

    def _open_settings(self):
        def on_saved():
            theme_setting = self.config_manager.data.get("theme", "System")
            self.palette = apply_ttk_theme(self.root, theme_setting)

        SettingsDialog(self.root, self.config_manager, on_saved)

    def _on_close(self):
        self.db.close()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = AstroLogbookApp(root)
    root.mainloop()