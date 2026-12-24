import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn
import webview

from api_routes import init_routes, router
from config import ConfigManager
from database import LogbookDatabase
from fits_dedupe import FitsDedupeEngine
from logger import get_logger, setup_logging

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = APP_DIR

DB_PATH = APP_DIR / "astro_logbook.db"
CONFIG_PATH = APP_DIR / "config.json"
THUMB_CACHE_DIR = APP_DIR / "thumbnails_cache"
THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR = APP_DIR / "logs"

setup_logging(APP_DIR)
log = get_logger("app")

CATALOG_PATH = APP_DIR / "openngc.csv"
UI_INDEX_PATH = BUNDLE_DIR / "modern_ui" / "index.html"
ICON_PATH = BUNDLE_DIR / "astrologbook.ico"


import re


def _resolve_app_version() -> str:
    # 1. Fișierul VERSION (generat de GitHub Actions în bundle-ul PyInstaller)
    version_file = BUNDLE_DIR / "VERSION"
    if version_file.exists():
        txt = version_file.read_text(encoding="utf-8").strip()
        if txt:
            return txt.lstrip("v")

    # 2. Fallback: primul header ## [x.y.z] din CHANGELOG.md (pentru rulare din sursă / ZIP / fork)
    if not getattr(sys, "frozen", False):
        changelog_file = APP_DIR / "CHANGELOG.md"
        if changelog_file.exists():
            try:
                content = changelog_file.read_text(encoding="utf-8")
                m = re.search(r"^##\s*\[?v?(\d+\.\d+\.\d+[^\s\]]*)\]?", content, re.MULTILINE)
                if m:
                    return m.group(1)
            except Exception:
                pass

        # 3. Fallback: ultimul tag Git local
        try:
            tag = subprocess.check_output(
                ["git", "describe", "--tags", "--abbrev=0"],
                cwd=str(APP_DIR),
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=2,
            ).strip()
            if tag:
                return tag.lstrip("v")
        except Exception:
            pass

    return "dev"


APP_VERSION = _resolve_app_version()

# 1. Initialize database schema (tables + migrations + indexes) once, guaranteed first
_boot_db = LogbookDatabase(DB_PATH)
_boot_db.close()

# 2. Initialize application managers
config_mgr = ConfigManager(CONFIG_PATH)
dedupe_engine = FitsDedupeEngine(APP_DIR, DB_PATH, config_mgr=config_mgr)

# 3. Configure FastAPI and register routes from api_routes.py
app = FastAPI(title="AstroLogbook 1:1 Modern Engine", version=APP_VERSION)


@app.middleware("http")
async def log_requests_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    path = request.url.path
    if response.status_code >= 400:
        log.warning("%s %s -> %d (%.1f ms)", request.method, path, response.status_code, elapsed_ms)
    elif elapsed_ms > 750.0 and not path.startswith("/api/fits/preview"):
        log.info("SLOW %s %s -> %d (%.1f ms)", request.method, path, response.status_code, elapsed_ms)
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log.exception("Unhandled server error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": str(exc)})


init_routes(
    app_dir=APP_DIR,
    bundle_dir=BUNDLE_DIR,
    db_path=DB_PATH,
    catalog_path=CATALOG_PATH,
    thumb_cache_dir=THUMB_CACHE_DIR,
    logs_dir=LOGS_DIR,
    ui_index_path=UI_INDEX_PATH,
    app_version=APP_VERSION,
    config_manager=config_mgr,
    dedupe=dedupe_engine,
)
app.include_router(router)


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_api_server(port: int):
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    port = find_free_port()
    t = threading.Thread(target=start_api_server, args=(port,), daemon=True)
    t.start()

    log.info(
        "Starting AstroLogbook (frozen=%s, db=%s, port=%d)",
        getattr(sys, "frozen", False),
        DB_PATH,
        port,
    )

    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("astrologbook.desktop.app.1")

    def _on_window_closed():
        try:
            dedupe_engine.stop_scan()
        except Exception:
            pass
        log.info("AstroLogbook window closed.")

    win = webview.create_window(
        title="AstroLogbook — Deep-Sky Session & Multi-Rig Planner",
        url=f"http://127.0.0.1:{port}/",
        width=1460,
        height=880,
        background_color="#070b14",
    )
    win.events.closed += _on_window_closed
    if os.name == "nt":
        icon_file = ICON_PATH
    else:
        png_path = ICON_PATH.with_suffix(".png")
        icon_file = png_path if png_path.exists() else None
    webview.start(icon=str(icon_file) if icon_file and icon_file.exists() else None)
    os._exit(0)
