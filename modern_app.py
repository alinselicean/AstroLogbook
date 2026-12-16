from datetime import datetime, timedelta
import json
import os
import subprocess
from pathlib import Path
import socket
import ssl
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from fastapi.responses import Response

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
import uvicorn
import webview

from fits_inspector import (
    analyze_sensor_tilt,
    read_full_fits_header,
    render_stretched_fits_jpeg,
    scan_fits_folder,
    set_reject_state_batch,
    toggle_reject_fits_file,
    toggle_reference_fits_file,
)
from fits_dedupe import FitsDedupeEngine

from config import ConfigManager, detect_system_coordinates
from database import LogbookDatabase
from fits_scanner import get_drive_volume_label, scan_folder_for_new_sessions
from models import Session
from planner_engine import (
    TargetRecommendation,
    _julian_date,
    _moon_ra_dec_and_illum,
    _sun_ra_dec_deg,
    build_candidate_pool,
    compute_rig_optical_profile,
    download_openngc_catalog,
    evaluate_all_visible_targets,
    export_recommendations_to_ics,
    export_recommendations_to_nina_sequence,
    fetch_night_weather_forecast,
    fetch_online_simbad_catalog,
    get_night_summary,
    load_openngc_catalog,
)

from PIL import Image

img = Image.open("astrologbook.ico")
img.save("app_icon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = APP_DIR

import time
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from logger import get_logger, setup_logging

DB_PATH = APP_DIR / "astro_logbook.db"
CONFIG_PATH = APP_DIR / "config.json"
THUMB_CACHE_DIR = APP_DIR / "thumbnails_cache"
THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR = APP_DIR / "logs"
setup_logging(APP_DIR)
log = get_logger("app")

CATALOG_PATH = APP_DIR / "openngc.csv"
UI_INDEX_PATH = BUNDLE_DIR / "modern_ui" / "index.html"
ICON_PATH = BUNDLE_DIR / "app_icon.ico"

app = FastAPI(title="AstroLogbook 1:1 Modern Engine")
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
config_mgr = ConfigManager(CONFIG_PATH)
dedupe_engine = FitsDedupeEngine(APP_DIR, DB_PATH)

def get_db() -> LogbookDatabase:
    return LogbookDatabase(DB_PATH)

def _compute_moon_phase_details(night_date_str: str, lon_deg: float) -> dict:
    base_dt = datetime.strptime(night_date_str, "%Y-%m-%d").replace(hour=12, minute=0)
    solar_midnight = base_dt + timedelta(hours=12.0 - lon_deg / 15.0)
    jd_mid = _julian_date(solar_midnight)
    jd_next = jd_mid + 0.25

    m_ra, m_dec, illum = _moon_ra_dec_and_illum(jd_mid)
    s_ra, _ = _sun_ra_dec_deg(jd_mid)
    _, _, illum_next = _moon_ra_dec_and_illum(jd_next)

    is_waxing = illum_next >= illum
    elong = (m_ra - s_ra) % 360.0
    age_days = round((elong / 360.0) * 29.53, 1)

    if illum < 3.0:
        phase_name = "New Moon"
    elif illum < 45.0:
        phase_name = "Waxing Crescent" if is_waxing else "Waning Crescent"
    elif illum <= 55.0:
        phase_name = "First Quarter" if is_waxing else "Last Quarter"
    elif illum < 97.0:
        phase_name = "Waxing Gibbous" if is_waxing else "Waning Gibbous"
    else:
        phase_name = "Full Moon"

    return {
        "illum_pct": illum,
        "is_waxing": is_waxing,
        "age_days": age_days,
        "phase_name": phase_name,
    }



# =============================================================================
# PYDANTIC SCHEMAS
# =============================================================================
class OpenFolderReq(BaseModel):
    path: str
    expected_label: str = ""
    select_file: bool = False


class TargetUpdateReq(BaseModel):
    canonical_name: str
    common_name: str = ""
    target_type: str = "Unknown"
    ra_deg: float | None = None
    dec_deg: float | None = None
    mag: float | None = None
    status: str = "In Progress"
    notes: str = ""
    force_merge: bool = False

class BulkTargetUpdateReq(BaseModel):
    target_ids: list[int]
    target_type: str | None = None
    status: str | None = None
    notes: str | None = None


class BulkSessionUpdateReq(BaseModel):
    session_ids: list[int]
    session_date: str | None = None
    rig_id: int | None = None
    clear_rig: bool = False
    camera_id: int | None = None
    clear_camera: bool = False
    filter_name: str | None = None
    calib_mask: int | None = None
    frame_count: int | None = None
    exposure_sec: float | None = None
    gain: int | None = None
    clear_gain: bool = False
    binning: int | None = None
    rotation_angle: float | None = None
    clear_rotation: bool = False
    notes: str | None = None

class MoveSessionsReq(BaseModel):
    session_ids: list[int]
    dest_target_id: int
    
class SessionUpdateReq(BaseModel):
    session_date: str
    rig_id: int | None = None
    camera_id: int | None = None
    filter_name: str = ""
    calib_mask: int = 0
    frame_count: int
    exposure_sec: float
    gain: int | None = None
    binning: int = 1
    rotation_angle: float | None = None
    drive_label: str = ""
    notes: str = ""

class OpticReq(BaseModel):
    name: str
    focal_length_mm: float
    aperture_mm: float
    reducer_factor: float = 1.0


class CameraReq(BaseModel):
    name: str
    sensor_width_px: int
    sensor_height_px: int
    pixel_size_um: float
    is_mono: bool = False


class FilterReq(BaseModel):
    name: str
    band_type: str = "Broadband"


class RigReq(BaseModel):
    name: str
    optic_id: int
    camera_id: int
    filter_id: int


class SettingsReq(BaseModel):
    obs_lat: float
    obs_lon: float
    min_altitude_deg: float
    min_total_exposure_min: float
    exclude_keywords: list[str]


class PlanRequest(BaseModel):
    night_date: str
    lat: float
    lon: float
    min_alt: float = 25.0
    top_n: int = 5
    source: str = "local"
    rig_ids: list[int] = []


class ExportPlanItem(BaseModel):
    rig_id: int
    filter_name: str = ""
    canonical_name: str
    common_name: str = ""
    target_type: str = "Unknown"
    ra_deg: float
    dec_deg: float
    major_arcmin: float = 10.0
    minor_arcmin: float = 10.0
    useful_hours: float = 2.0
    max_alt_deg: float = 60.0
    transit_utc_str: str = "00:00 UTC"
    window_start_iso: str = ""
    window_end_iso: str = ""
    moon_sep_deg: float = 90.0
    fov_fill_pct: float = 50.0
    rotation_angle: float | None = 0.0
    binning: int = 1
    reason_summary: str = ""


class ExportPlanRequest(BaseModel):
    night_date: str
    lat: float
    lon: float
    items: list[ExportPlanItem]


class OpenUrlReq(BaseModel):
    url: str

# =============================================================================
# STATIC UI & BOOTSTRAP
# =============================================================================
@app.post("/api/open-url")
def api_open_url(req: OpenUrlReq):
    import webbrowser
    target_url = (req.url or "").strip()
    if not target_url.startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="Invalid URL")
    webbrowser.open(target_url)
    return {"status": "ok"}

@app.get("/")
def serve_index():
    if not UI_INDEX_PATH.exists():
        raise HTTPException(status_code=404, detail="modern_ui/index.html not found")
    return FileResponse(UI_INDEX_PATH)

@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    for base in (BUNDLE_DIR, APP_DIR):
        for name in ("icon.ico", "favicon.ico", "astrologbook.ico"):
            ico_path = base / name
            if ico_path.is_file():
                return FileResponse(str(ico_path), media_type="image/x-icon")
    return Response(status_code=204)

@app.get("/api/bootstrap")
def api_bootstrap():
    db = get_db()
    try:
        local_entries = load_openngc_catalog(CATALOG_PATH)
        db.enrich_targets_from_catalog(local_entries)
        portfolio = db.get_portfolio_summary()
        rigs_raw = db.get_rigs_full_specs()
        profiles = [compute_rig_optical_profile(r).__dict__ for r in rigs_raw]

        optics = [dict(r) for r in db.conn.execute("SELECT * FROM optics ORDER BY name").fetchall()]
        cameras = [dict(r) for r in db.conn.execute("SELECT * FROM cameras ORDER BY name").fetchall()]
        filters = [dict(r) for r in db.conn.execute("SELECT * FROM filters ORDER BY name").fetchall()]
        unique_overrides_count = db.conn.execute(
            "SELECT COUNT(*) FROM dedupe_unique_paths"
        ).fetchone()[0]
        total_hours = round(sum(p["total_hours"] for p in portfolio), 2)
        total_frames = sum(p["total_frames"] for p in portfolio)

        return {
            "config": config_mgr.data,
            "stats": {
                "targets_count": len(portfolio),
                "total_hours": total_hours,
                "total_frames": total_frames,
                "rigs_count": len(profiles),
                "local_catalog_count": len(local_entries),
                "unique_overrides_count": int(unique_overrides_count or 0),
            },
            "portfolio": portfolio,
            "rigs": profiles,
            "target_types": db.get_target_types(),
            "equipment": {
                "optics": optics,
                "cameras": cameras,
                "filters": filters,
            },
        }
    finally:
        db.close()


def _find_relocated_folder(orig_path: str, expected_label: str) -> str | None:
    """Searches mounted Windows drives A-Z for a matching volume label and relative path."""
    if os.name != "nt" or not expected_label:
        return None
    _, tail = os.path.splitdrive(orig_path)
    if not tail:
        return None
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        candidate_root = f"{letter}:\\"
        if not os.path.exists(candidate_root):
            continue
        if get_drive_volume_label(candidate_root).lower() == expected_label.lower():
            candidate_path = f"{letter}:{tail}"
            if os.path.isdir(candidate_path):
                return candidate_path
    return None


def _launch_explorer(target_path: str, select_file: bool = False):
    norm = os.path.normpath(target_path)
    if os.name == "nt":
        if select_file and os.path.isfile(norm):
            subprocess.Popen(["explorer", "/select,", norm])
        else:
            os.startfile(norm if os.path.isdir(norm) else os.path.dirname(norm))
    else:
        os.startfile(norm if os.path.isdir(norm) else os.path.dirname(norm))


@app.post("/api/open-folder")
def api_open_folder(req: OpenFolderReq):
    target_path = (req.path or "").strip()
    expected = (req.expected_label or "").strip()
    if not target_path:
        raise HTTPException(status_code=400, detail="Empty path.")

    drive_root = os.path.splitdrive(target_path)[0] + "\\"
    current_label = get_drive_volume_label(target_path) if os.path.exists(drive_root) else ""

    # Case 1: Path exists on disk (either file or folder)
    if os.path.exists(target_path):
        if expected and current_label and expected.lower() != current_label.lower():
            relocated = _find_relocated_folder(target_path, expected)
            if relocated:
                _launch_explorer(relocated, req.select_file)
                return {
                    "status": "relocated",
                    "opened_path": relocated,
                    "warning": f"Drive letter changed! Found [{expected}] on {relocated}.",
                }
            _launch_explorer(target_path, req.select_file)
            return {
                "status": "label_mismatch",
                "opened_path": target_path,
                "warning": f"Drive label mismatch: expected [{expected}], current drive is [{current_label}].",
            }
        _launch_explorer(target_path, req.select_file)
        return {"status": "ok", "opened_path": target_path}

    # Case 2: Original path missing -> try locating the disk by expected_label
    relocated = _find_relocated_folder(target_path, expected)
    if relocated:
        _launch_explorer(relocated, req.select_file)
        return {
            "status": "relocated",
            "opened_path": relocated,
            "warning": f"Drive letter changed! Opened [{expected}] at {relocated}.",
        }

    label_hint = f" (expected disk [{expected}], current drive is [{current_label or 'offline'}])" if expected else ""
    raise HTTPException(status_code=404, detail=f"Path not found: {target_path}{label_hint}")

@app.get("/api/sky-thumbnail")
def api_sky_thumbnail(ra: float, dec: float, fov: float = 0.85, size: int = 160):
    """
    Returns a DSS2 sky survey JPEG thumbnail for the given J2000 coordinates,
    caching it locally on disk so subsequent loads work instantaneously and offline.
    """
    safe_size = max(64, min(512, int(size or 160)))
    safe_fov = max(0.08, min(5.0, float(fov or 0.85)))
    cache_key = f"dss2_ra{ra:.4f}_dec{dec:.4f}_fov{safe_fov:.2f}_s{safe_size}.jpg"
    cache_file = THUMB_CACHE_DIR / cache_key

    if cache_file.is_file() and cache_file.stat().st_size > 256:
        return FileResponse(
            cache_file,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=2592000"},
        )

    hips_url = (
        "https://alasky.cds.unistra.fr/hips-image-services/hips2fits?"
        + urllib.parse.urlencode({
            "hips": "CDS/P/DSS2/color",
            "width": safe_size,
            "height": safe_size,
            "fov": round(safe_fov, 3),
            "projection": "TAN",
            "coordsys": "icrs",
            "ra": round(float(ra), 5),
            "dec": round(float(dec), 5),
            "rotation_angle": 0,
            "format": "jpg",
        })
    )

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "image/jpeg,image/*,*/*;q=0.8",
    }

    def _download(ssl_ctx):
        req = urllib.request.Request(hips_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15.0, context=ssl_ctx) as resp:
            return (resp.headers.get("Content-Type") or "").lower(), resp.read()

    try:
        try:
            import certifi
            verified_ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            verified_ctx = ssl.create_default_context()

        try:
            ctype, img_bytes = _download(verified_ctx)
        except urllib.error.URLError as url_err:
            if isinstance(getattr(url_err, "reason", None), ssl.SSLCertVerificationError):
                unverified_ctx = ssl._create_unverified_context()
                ctype, img_bytes = _download(unverified_ctx)
            else:
                raise

        if "image" in ctype and len(img_bytes) > 256:
            cache_file.write_bytes(img_bytes)
            return Response(
                content=img_bytes,
                media_type="image/jpeg",
                headers={"Cache-Control": "public, max-age=2592000"},
            )
        log.warning("DSS2 thumbnail unexpected response (%s, %dB) for RA=%.4f DEC=%.4f", ctype, len(img_bytes), ra, dec)
    except Exception as exc:
        log.warning("DSS2 thumbnail fetch failed for RA=%.4f DEC=%.4f: %s", ra, dec, exc)

    raise HTTPException(status_code=404, detail="Sky thumbnail unavailable")

@app.get("/api/cache-stats")
def api_cache_stats():
    files = list(THUMB_CACHE_DIR.glob("*.jpg"))
    total_bytes = sum(f.stat().st_size for f in files if f.is_file())
    return {
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
    }


@app.post("/api/cache-clear")
def api_cache_clear():
    deleted = 0
    for f in THUMB_CACHE_DIR.glob("*.jpg"):
        try:
            f.unlink()
            deleted += 1
        except Exception:
            pass
    return {"status": "ok", "deleted": deleted}

@app.post("/api/open-logs")
def api_open_logs():
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    _launch_explorer(str(LOGS_DIR))
    return {"status": "ok", "path": str(LOGS_DIR)}

# =============================================================================
# LOGBOOK & TARGETS CRUD
# =============================================================================
@app.put("/api/targets/bulk")
def api_bulk_update_targets(req: BulkTargetUpdateReq):
    ids = [int(x) for x in req.target_ids if x]
    if not ids:
        raise HTTPException(status_code=400, detail="No targets selected.")

    updates = []
    params = []
    db = get_db()
    try:
        if req.target_type is not None:
            canonical_type = db.ensure_target_type(req.target_type)
            updates.append("target_type = ?")
            params.append(canonical_type)
        if req.status is not None:
            updates.append("status = ?")
            params.append(req.status.strip())
        if req.notes is not None:
            updates.append("notes = ?")
            params.append(req.notes.strip())

        if not updates:
            return {"status": "ok", "updated": 0}

        placeholders = ",".join("?" for _ in ids)
        sql = f"UPDATE targets SET {', '.join(updates)} WHERE id IN ({placeholders})"
        db.conn.execute(sql, (*params, *ids))
        db.conn.commit()
        return {"status": "ok", "updated": len(ids)}
    finally:
        db.close()


@app.put("/api/sessions/bulk")
def api_bulk_update_sessions(req: BulkSessionUpdateReq):
    ids = [int(x) for x in req.session_ids if x]
    if not ids:
        raise HTTPException(status_code=400, detail="No sessions selected.")

    updates = []
    params = []

    if req.session_date is not None:
        updates.append("session_date = ?")
        params.append(req.session_date.strip())
    if req.clear_rig:
        updates.append("rig_id = NULL")
    elif req.rig_id is not None:
        updates.append("rig_id = ?")
        params.append(int(req.rig_id))

    if req.clear_camera:
        updates.append("camera_id = NULL")
    elif req.camera_id is not None:
        updates.append("camera_id = ?")
        params.append(int(req.camera_id))

    if req.filter_name is not None:
        updates.append("filter_name = ?")
        params.append(req.filter_name.strip() or "No Filter")
    if req.calib_mask is not None:
        updates.append("calib_mask = ?")
        params.append(int(req.calib_mask))
    if req.frame_count is not None:
        updates.append("frame_count = ?")
        params.append(max(0, int(req.frame_count)))
    if req.exposure_sec is not None:
        updates.append("exposure_sec = ?")
        params.append(max(0.0, float(req.exposure_sec)))

    if req.clear_gain:
        updates.append("gain = NULL")
    elif req.gain is not None:
        updates.append("gain = ?")
        params.append(int(req.gain))

    if req.binning is not None:
        updates.append("binning = ?")
        params.append(max(1, int(req.binning)))

    if req.clear_rotation:
        updates.append("rotation_angle = NULL")
    elif req.rotation_angle is not None:
        updates.append("rotation_angle = ?")
        params.append(round(float(req.rotation_angle), 2))

    if req.notes is not None:
        updates.append("notes = ?")
        params.append(req.notes.strip())

    if not updates:
        return {"status": "ok", "updated": 0}

    db = get_db()
    try:
        placeholders = ",".join("?" for _ in ids)
        sql = f"UPDATE sessions SET {', '.join(updates)} WHERE id IN ({placeholders})"
        db.conn.execute(sql, (*params, *ids))

        if req.frame_count is not None or req.exposure_sec is not None:
            db.conn.execute(
                f"UPDATE sessions SET total_integration_sec = ROUND(frame_count * exposure_sec, 2) WHERE id IN ({placeholders})",
                ids,
            )

        db.conn.commit()
        return {"status": "ok", "updated": len(ids)}
    finally:
        db.close()

@app.put("/api/sessions/move-target")
def api_move_sessions(req: MoveSessionsReq):
    ids = [int(x) for x in req.session_ids if x]
    if not ids:
        raise HTTPException(status_code=400, detail="No sessions selected.")

    db = get_db()
    try:
        dest = db.conn.execute(
            "SELECT id, canonical_name FROM targets WHERE id = ?",
            (int(req.dest_target_id),),
        ).fetchone()
        if not dest:
            raise HTTPException(status_code=404, detail="Destination target not found.")

        placeholders = ",".join("?" for _ in ids)
        db.conn.execute(
            f"UPDATE sessions SET target_id = ? WHERE id IN ({placeholders})",
            (int(req.dest_target_id), *ids),
        )
        db.conn.commit()
        return {
            "status": "ok",
            "moved": len(ids),
            "dest_target_id": int(dest["id"]),
            "dest_canonical_name": dest["canonical_name"],
        }
    finally:
        db.close()
        
@app.post("/api/targets/enrich")
def api_enrich_targets():
    db = get_db()
    try:
        local_entries = load_openngc_catalog(CATALOG_PATH)
        updated = db.enrich_targets_from_catalog(local_entries)
        return {"status": "ok", "updated": updated}
    finally:
        db.close()

@app.get("/api/targets/{target_id}/tonight-preview")
def api_target_tonight_preview(target_id: int, rig_id: int | None = None, filter_name: str = ""):
    db = get_db()
    try:
        t_row = db.conn.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
        if not t_row:
            raise HTTPException(status_code=404, detail="Target not found")
        t_dict = dict(t_row)

        if t_dict.get("ra_deg") is None or t_dict.get("dec_deg") is None:
            local_entries = load_openngc_catalog(CATALOG_PATH)
            db.enrich_targets_from_catalog(local_entries)
            t_dict = dict(db.conn.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone())

        if t_dict.get("ra_deg") is None or t_dict.get("dec_deg") is None:
            return {"available": False, "reason": "No J2000 coordinates stored for this target."}

        all_rigs = [compute_rig_optical_profile(r) for r in db.get_rigs_full_specs()]
        if not all_rigs:
            return {"available": False, "reason": "No optical rigs configured."}

        chosen_rig = next((r for r in all_rigs if rig_id and r.rig_id == rig_id), all_rigs[0])
        if filter_name.strip():
            chosen_rig.filter_name = filter_name.strip()

        local_entries = load_openngc_catalog(CATALOG_PATH)
        portfolio = db.get_portfolio_summary()
        pool = build_candidate_pool(local_entries, portfolio)
        cand = next((c for c in pool if c["canonical_name"].lower() == t_dict["canonical_name"].lower()), None)
        if not cand:
            cand = {
                "canonical_name": t_dict["canonical_name"],
                "common_name": t_dict.get("common_name") or "",
                "target_type": t_dict.get("target_type") or "Unknown",
                "ra_deg": float(t_dict["ra_deg"]),
                "dec_deg": float(t_dict["dec_deg"]),
                "major_arcmin": float(t_dict.get("major_arcmin") or 15.0),
                "minor_arcmin": 10.0,
                "preferred_band": "Broadband",
                "portfolio_status": t_dict.get("status"),
                "logged_hours": 0.0,
                "hours_by_filter": {},
            }

        today_str = datetime.now().strftime("%Y-%m-%d")
        lat = float(config_mgr.data.get("obs_lat", 46.57))
        lon = float(config_mgr.data.get("obs_lon", 23.79))
        min_alt = float(config_mgr.data.get("min_altitude_deg", 25.0))

        night_info = get_night_summary(today_str, lat, lon)
        weather = fetch_night_weather_forecast(today_str, lat, lon, days=1)
        unified, lookup = evaluate_all_visible_targets(
            rigs=[chosen_rig],
            candidates=[cand],
            night_info=night_info,
            lat_deg=lat,
            lon_deg=lon,
            min_alt_deg=min_alt,
            top_n_per_rig=1,
            hourly_cloud_map=weather.get("hourly_clouds"),
        )

        rec = lookup.get((chosen_rig.rig_id, cand["canonical_name"].lower())) or (unified[0] if unified else None)
        if not rec:
            return {
                "available": False,
                "reason": f"{t_dict['canonical_name']} stays below {int(min_alt)}° during tonight's dark window ({today_str}).",
            }

        return {
            "available": True,
            "night_date": today_str,
            "rec": {
                "rig": rec.rig.__dict__,
                "canonical_name": rec.canonical_name,
                "common_name": rec.common_name,
                "target_type": rec.target_type,
                "type_acronym": rec.type_acronym,
                "ra_deg": rec.ra_deg,
                "dec_deg": rec.dec_deg,
                "major_arcmin": rec.major_arcmin,
                "minor_arcmin": rec.minor_arcmin,
                "preferred_band": rec.preferred_band,
                "portfolio_status": rec.portfolio_status,
                "logged_hours": rec.logged_hours,
                "channel_logged_hours": rec.channel_logged_hours,
                "score": rec.score,
                "useful_hours": rec.useful_hours,
                "max_alt_deg": rec.max_alt_deg,
                "current_alt_deg": rec.current_alt_deg,
                "current_az_deg": rec.current_az_deg,
                "current_dir": rec.current_dir,
                "transit_utc_str": rec.transit_utc_str,
                "window_start": rec.window_start_dt.astimezone().strftime("%H:%M"),
                "window_end": rec.window_end_dt.astimezone().strftime("%H:%M"),
                "moon_sep_deg": rec.moon_sep_deg,
                "moon_warning": rec.moon_warning,
                "moon_risk_level": rec.moon_risk_level,
                "magnitude": rec.magnitude,
                "constellation": rec.constellation,
                "meridian_flip_needed": rec.meridian_flip_needed,
                "meridian_flip_note": rec.meridian_flip_note,
                "alt_curve": rec.alt_curve or [],
                "fov_fill_pct": rec.fov_fill_pct,
                "reason_summary": rec.reason_summary,
                "recommended_binning": rec.recommended_binning,
            },
        }
    finally:
        db.close()

@app.get("/api/targets/{target_id}/sessions")
def api_target_sessions(target_id: int):
    db = get_db()
    try:
        return {
            "sessions": db.get_sessions_for_target(target_id),
            "filter_breakdown": db.get_target_filter_breakdown(target_id),
        }
    finally:
        db.close()


@app.put("/api/targets/{target_id}")
def api_update_target(target_id: int, req: TargetUpdateReq):
    new_name = req.canonical_name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Canonical name cannot be empty.")

    db = get_db()
    try:
        src_row = db.conn.execute(
            "SELECT canonical_name FROM targets WHERE id = ?",
            (target_id,),
        ).fetchone()
        if not src_row:
            raise HTTPException(status_code=404, detail="Source target not found.")

        dup = db.conn.execute(
            """
            SELECT t.id, t.canonical_name, t.common_name, t.target_type, t.status,
                   COUNT(s.id) AS session_count,
                   COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS total_hours
            FROM targets t
            LEFT JOIN sessions s ON s.target_id = t.id
            WHERE LOWER(t.canonical_name) = LOWER(?) AND t.id != ?
            GROUP BY t.id
            """,
            (new_name, target_id),
        ).fetchone()

        if dup:
            existing_id = int(dup["id"])
            if not req.force_merge:
                src_cnt = db.conn.execute(
                    "SELECT COUNT(*) AS cnt FROM sessions WHERE target_id = ?",
                    (target_id,),
                ).fetchone()["cnt"]
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "DUPLICATE_TARGET",
                        "src_name": src_row["canonical_name"],
                        "src_sessions": int(src_cnt),
                        "existing_id": existing_id,
                        "existing_name": dup["canonical_name"],
                        "existing_common": dup["common_name"] or "",
                        "existing_type": dup["target_type"] or "Unknown",
                        "existing_status": dup["status"] or "In Progress",
                        "existing_sessions": int(dup["session_count"] or 0),
                        "existing_hours": round(float(dup["total_hours"] or 0.0), 2),
                    },
                )

            db.conn.execute(
                "UPDATE sessions SET target_id = ? WHERE target_id = ?",
                (existing_id, target_id),
            )
            db.conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
            db.conn.commit()
            return {"status": "merged", "merged_into_id": existing_id}

        canonical_type = db.ensure_target_type(req.target_type)
        mag_val = round(float(req.mag), 2) if req.mag is not None else None
        ra_val = round(float(req.ra_deg), 6) if req.ra_deg is not None else None
        dec_val = round(float(req.dec_deg), 6) if req.dec_deg is not None else None
        db.conn.execute(
            """
            UPDATE targets
            SET canonical_name = ?, common_name = ?, target_type = ?, ra_deg = ?, dec_deg = ?, mag = ?, status = ?, notes = ?
            WHERE id = ?
            """,
            (
                new_name,
                req.common_name.strip(),
                canonical_type,
                ra_val,
                dec_val,
                mag_val,
                req.status.strip(),
                req.notes.strip(),
                target_id,
            ),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

@app.delete("/api/targets/{target_id}")
def api_delete_target(target_id: int):
    db = get_db()
    try:
        row = db.conn.execute(
            "SELECT COUNT(*) AS cnt FROM sessions WHERE target_id = ?",
            (target_id,),
        ).fetchone()
        sess_count = int(row["cnt"]) if row else 0
        if sess_count > 0:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot delete target: it still has {sess_count} associated session(s). Delete all sessions first.",
            )

        db.conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.put("/api/sessions/{session_id}")
def api_update_session(session_id: int, req: SessionUpdateReq):
    db = get_db()
    try:
        total_sec = round(max(0, req.frame_count) * max(0.0, req.exposure_sec), 2)
        rot_val = round(float(req.rotation_angle), 2) if req.rotation_angle is not None else None
        db.conn.execute(
            """
            UPDATE sessions
            SET session_date = ?, rig_id = ?, camera_id = ?, filter_name = ?, calib_mask = ?,
                frame_count = ?, exposure_sec = ?, total_integration_sec = ?, gain = ?, binning = ?, rotation_angle = ?, notes = ?
            WHERE id = ?
            """,
            (
                req.session_date.strip(),
                req.rig_id,
                req.camera_id,
                req.filter_name.strip() or "No Filter",
                int(req.calib_mask),
                int(req.frame_count),
                float(req.exposure_sec),
                total_sec,
                req.gain,
                max(1, int(req.binning or 1)),
                rot_val,
                req.notes.strip(),
                session_id,
            ),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.delete("/api/sessions/{session_id}")
def api_delete_session(session_id: int):
    db = get_db()
    try:
        db.conn.execute("DELETE FROM scanned_files WHERE session_id = ?", (session_id,))
        db.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

# =============================================================================
# EQUIPMENT & RIGS CRUD
# =============================================================================
@app.post("/api/equipment/optics")
def api_add_optic(req: OpticReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO optics (name, focal_length_mm, aperture_mm, reducer_factor) VALUES (?, ?, ?, ?)",
            (req.name.strip(), req.focal_length_mm, req.aperture_mm, req.reducer_factor),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.put("/api/equipment/optics/{item_id}")
def api_edit_optic(item_id: int, req: OpticReq):
    db = get_db()
    try:
        db.conn.execute(
            "UPDATE optics SET name = ?, focal_length_mm = ?, aperture_mm = ?, reducer_factor = ? WHERE id = ?",
            (req.name.strip(), req.focal_length_mm, req.aperture_mm, req.reducer_factor, item_id),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.put("/api/equipment/cameras/{item_id}")
def api_edit_camera(item_id: int, req: CameraReq):
    db = get_db()
    try:
        db.conn.execute(
            "UPDATE cameras SET name = ?, sensor_width_px = ?, sensor_height_px = ?, pixel_size_um = ?, is_mono = ? WHERE id = ?",
            (req.name.strip(), req.sensor_width_px, req.sensor_height_px, req.pixel_size_um, 1 if req.is_mono else 0, item_id),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.put("/api/equipment/filters/{item_id}")
def api_edit_filter(item_id: int, req: FilterReq):
    new_name = req.name.strip()
    db = get_db()
    try:
        old_row = db.conn.execute("SELECT name FROM filters WHERE id = ?", (item_id,)).fetchone()
        old_name = (old_row["name"] or "").strip() if old_row else ""

        db.conn.execute(
            "UPDATE filters SET name = ?, band_type = ? WHERE id = ?",
            (new_name, req.band_type.strip(), item_id),
        )
        if old_name and new_name and old_name != new_name:
            db.conn.execute(
                "UPDATE sessions SET filter_name = ? WHERE LOWER(TRIM(filter_name)) = LOWER(?)",
                (new_name, old_name),
            )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

@app.put("/api/equipment/rigs/{rig_id}")
def api_edit_rig(rig_id: int, req: RigReq):
    db = get_db()
    try:
        db.conn.execute(
            "UPDATE rigs SET name = ?, optic_id = ?, camera_id = ?, filter_id = ? WHERE id = ?",
            (req.name.strip(), req.optic_id, req.camera_id, req.filter_id, rig_id),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.delete("/api/equipment/optics/{item_id}")
def api_del_optic(item_id: int):
    db = get_db()
    try:
        cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM rigs WHERE optic_id = ?", (item_id,)).fetchone()["cnt"]
        if cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete optic: used by {cnt} configured rig(s).")
        db.conn.execute("DELETE FROM optics WHERE id = ?", (item_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.post("/api/equipment/cameras")
def api_add_camera(req: CameraReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO cameras (name, sensor_width_px, sensor_height_px, pixel_size_um, is_mono) VALUES (?, ?, ?, ?, ?)",
            (req.name.strip(), req.sensor_width_px, req.sensor_height_px, req.pixel_size_um, 1 if req.is_mono else 0),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.delete("/api/equipment/cameras/{item_id}")
def api_del_camera(item_id: int):
    db = get_db()
    try:
        rig_cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM rigs WHERE camera_id = ?", (item_id,)).fetchone()["cnt"]
        if rig_cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete camera: used by {rig_cnt} configured rig(s).")
        sess_cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM sessions WHERE camera_id = ?", (item_id,)).fetchone()["cnt"]
        if sess_cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete camera: assigned as override on {sess_cnt} session(s).")
        db.conn.execute("DELETE FROM cameras WHERE id = ?", (item_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

@app.post("/api/equipment/filters")
def api_add_filter(req: FilterReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO filters (name, band_type) VALUES (?, ?)",
            (req.name.strip(), req.band_type.strip()),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.delete("/api/equipment/filters/{item_id}")
def api_del_filter(item_id: int):
    db = get_db()
    try:
        cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM rigs WHERE filter_id = ?", (item_id,)).fetchone()["cnt"]
        if cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete filter: used by {cnt} configured rig(s).")
        db.conn.execute("DELETE FROM filters WHERE id = ?", (item_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.post("/api/equipment/rigs")
def api_add_rig(req: RigReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO rigs (name, optic_id, camera_id, filter_id) VALUES (?, ?, ?, ?)",
            (req.name.strip(), req.optic_id, req.camera_id, req.filter_id),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@app.delete("/api/equipment/rigs/{rig_id}")
def api_del_rig(rig_id: int):
    db = get_db()
    try:
        cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM sessions WHERE rig_id = ?", (rig_id,)).fetchone()["cnt"]
        if cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete rig: referenced by {cnt} logged session(s).")
        db.conn.execute("DELETE FROM rigs WHERE id = ?", (rig_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


# =============================================================================
# SETTINGS, LOCATION & FITS SCANNER
# =============================================================================
@app.post("/api/settings")
def api_save_settings(req: SettingsReq):
    config_mgr.save({
        "obs_lat": req.obs_lat,
        "obs_lon": req.obs_lon,
        "min_altitude_deg": req.min_altitude_deg,
        "min_total_exposure_min": req.min_total_exposure_min,
        "exclude_keywords": [k.strip() for k in req.exclude_keywords if k.strip()],
    })
    return {"status": "ok", "config": config_mgr.data}


@app.get("/api/location/detect")
def api_detect_location():
    try:
        lat, lon, source = detect_system_coordinates()
        config_mgr.save({"obs_lat": lat, "obs_lon": lon})
        return {"lat": lat, "lon": lon, "source": source}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/scan/pick-and-run")
def api_scan_fits():
    if not webview.windows:
        raise HTTPException(status_code=500, detail="Desktop window not initialized.")

    dialog_type = (
        webview.FileDialog.FOLDER
        if hasattr(webview, "FileDialog")
        else webview.FOLDER_DIALOG
    )
    selected = webview.windows[0].create_file_dialog(dialog_type)
    if not selected:
        return {"status": "cancelled"}

    folder = selected if isinstance(selected, str) else selected[0]

    db = get_db()
    try:
        already_scanned = db.get_scanned_files_index()
        rigs_detailed = db.get_rigs_detailed()
        drafts, auto_skipped = scan_folder_for_new_sessions(
            root_dir=folder,
            already_scanned=already_scanned,
            rigs_detailed=rigs_detailed,
            exclude_keywords=config_mgr.get_exclude_keywords(),
            min_total_exposure_sec=config_mgr.get_min_total_exposure_min() * 60.0,
        )

        imported = 0
        for d in drafts:
            t_obj = db.get_or_create_target(d.target_name, ra_deg=d.ra_deg, dec_deg=d.dec_deg)
            existing = db.find_existing_session(
                t_obj.id, d.session_date, d.filter_name, d.exposure_sec, d.matched_rig_id, d.gain, d.binning
            )
            if existing and existing["frame_count"] == d.frame_count:
                db.mark_files_scanned([(p, sz, mt, existing["id"]) for (p, sz, mt) in d.files])
                continue

            sess = Session(
                id=existing["id"] if existing else None,
                target_id=t_obj.id,
                rig_id=d.matched_rig_id,
                camera_id=d.matched_camera_id,
                session_date=d.session_date,
                filter_name=d.filter_name,
                calib_mask=d.calib_mask,
                frame_count=d.frame_count,
                exposure_sec=d.exposure_sec,
                total_integration_sec=round(d.total_integration_sec, 2),
                rotation_angle=d.rotation_angle,
                gain=d.gain,
                binning=d.binning,
                sensor_temp=d.sensor_temp,
                source_type="FITS",
                folder_path=d.folder_path,
                drive_label=d.drive_label,
            )
            sid = db.save_session(sess)
            db.mark_files_scanned([(p, sz, mt, sid) for (p, sz, mt) in d.files])
            imported += 1

            log.info(
                "FITS scan finished on '%s': imported=%d sessions, skipped=%d files",
                folder,
                imported,
                len(auto_skipped),
)
            return {
                "status": "ok",
                "imported_sessions": imported,
                "skipped_files": len(auto_skipped),
                "scanned_folder": folder,
            }
    finally:
        db.close()


# =============================================================================
# PLANNER, CATALOG & EXPORTS (N.I.N.A. .JSON & iCALENDAR .ICS)
# =============================================================================
@app.post("/api/catalog/download")
def api_download_catalog():
    try:
        count = download_openngc_catalog(CATALOG_PATH)
        return {"status": "ok", "count": count}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/planner/evaluate")
def api_evaluate_night(req: PlanRequest):
    db = get_db()
    try:
        config_mgr.save({"obs_lat": req.lat, "obs_lon": req.lon, "min_altitude_deg": req.min_alt})
        all_rigs = [compute_rig_optical_profile(r) for r in db.get_rigs_full_specs()]
        selected_rigs = [r for r in all_rigs if not req.rig_ids or r.rig_id in req.rig_ids]
        if not selected_rigs:
            raise HTTPException(status_code=400, detail="No active rigs selected.")

        if req.source == "local":
            base_catalog = load_openngc_catalog(CATALOG_PATH)
        elif req.source == "online":
            base_catalog = fetch_online_simbad_catalog(min_size_arcmin=2.0)
        else:
            base_catalog = []

        portfolio = db.get_portfolio_summary()
        candidates = build_candidate_pool(base_catalog, portfolio)
        night_info = get_night_summary(req.night_date, req.lat, req.lon)
        moon_details = _compute_moon_phase_details(req.night_date, req.lon)
        weather_details = fetch_night_weather_forecast(req.night_date, req.lat, req.lon)

        unified, lookup = evaluate_all_visible_targets(
            rigs=selected_rigs,
            candidates=candidates,
            night_info=night_info,
            lat_deg=req.lat,
            lon_deg=req.lon,
            min_alt_deg=req.min_alt,
            top_n_per_rig=req.top_n,
            hourly_cloud_map=weather_details.get("hourly_clouds"),
        )

        def serialize_rec(rec):
            return {
                "rig": rec.rig.__dict__,
                "canonical_name": rec.canonical_name,
                "common_name": rec.common_name,
                "target_type": rec.target_type,
                "type_acronym": rec.type_acronym,
                "ra_deg": rec.ra_deg,
                "dec_deg": rec.dec_deg,
                "major_arcmin": rec.major_arcmin,
                "minor_arcmin": rec.minor_arcmin,
                "preferred_band": rec.preferred_band,
                "portfolio_status": rec.portfolio_status,
                "logged_hours": rec.logged_hours,
                "channel_logged_hours": rec.channel_logged_hours,
                "score": rec.score,
                "useful_hours": rec.useful_hours,
                "max_alt_deg": rec.max_alt_deg,
                "current_alt_deg": rec.current_alt_deg,
                "current_az_deg": rec.current_az_deg,
                "current_dir": rec.current_dir,
                "transit_utc_str": rec.transit_utc_str,
                "window_start": rec.window_start_dt.astimezone().strftime("%H:%M"),
                "window_end": rec.window_end_dt.astimezone().strftime("%H:%M"),
                "window_start_iso": rec.window_start_dt.isoformat(),
                "window_end_iso": rec.window_end_dt.isoformat(),
                "moon_sep_deg": rec.moon_sep_deg,
                "moon_warning": rec.moon_warning,
                "moon_risk_level": rec.moon_risk_level,
                "magnitude": rec.magnitude,
                "constellation": rec.constellation,
                "meridian_flip_needed": rec.meridian_flip_needed,
                "meridian_flip_note": rec.meridian_flip_note,
                "alt_curve": rec.alt_curve or [],
                "fov_fill_pct": rec.fov_fill_pct,
                "reason_summary": rec.reason_summary,
                "is_suggested": rec.is_suggested,
                "recommended_binning": rec.recommended_binning,
            }

        lookup_serialized = {
            f"{rid}:{t_key}": serialize_rec(rec) for (rid, t_key), rec in lookup.items()
            }

        log.info(
                "Planner evaluated night=%s source=%s rigs=%d -> %d visible targets",
                req.night_date,
                req.source,
                len(selected_rigs),
                len(unified),
            )

        return {
            "night_summary": {
                "dark_start_utc": night_info["dark_start_utc"],
                "dark_end_utc": night_info["dark_end_utc"],
                "dark_hours": night_info["dark_hours"],
                "moon_illum_pct": night_info["moon_illum_pct"],
            },
            "moon": moon_details,
            "weather": weather_details,
            "total_candidates": len(candidates),
            "targets": [serialize_rec(r) for r in unified],
            "lookup": lookup_serialized,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        db.close()


def _reconstruct_recs(db: LogbookDatabase, items: list[ExportPlanItem]) -> list[TargetRecommendation]:
    rigs_map = {r["id"]: compute_rig_optical_profile(r) for r in db.get_rigs_full_specs()}
    recs: list[TargetRecommendation] = []
    now_dt = datetime.now()
    for item in items:
        rig_prof = rigs_map.get(item.rig_id)
        if not rig_prof:
            continue
        if item.filter_name.strip():
            rig_prof.filter_name = item.filter_name.strip()
        w_start = datetime.fromisoformat(item.window_start_iso) if item.window_start_iso else now_dt
        w_end = datetime.fromisoformat(item.window_end_iso) if item.window_end_iso else now_dt
        rot_angle = round(float(item.rotation_angle or 0.0), 2)
        recs.append(
            TargetRecommendation(
                rig=rig_prof,
                canonical_name=item.canonical_name,
                common_name=item.common_name,
                target_type=item.target_type,
                ra_deg=item.ra_deg,
                dec_deg=item.dec_deg,
                major_arcmin=item.major_arcmin,
                minor_arcmin=item.minor_arcmin,
                preferred_band="Broadband",
                portfolio_status=None,
                logged_hours=0.0,
                score=100.0,
                useful_hours=item.useful_hours,
                max_alt_deg=item.max_alt_deg,
                transit_utc_str=item.transit_utc_str,
                window_start_dt=w_start,
                window_end_dt=w_end,
                moon_sep_deg=item.moon_sep_deg,
                fov_fill_pct=item.fov_fill_pct,
                reason_summary=item.reason_summary,
                recommended_binning=max(1, int(item.recommended_binning or 1)),
                rotation_angle=rot_angle,
            )
        )
    return recs


@app.post("/api/planner/save-logbook")
def api_save_plan_logbook(req: ExportPlanRequest):
    db = get_db()
    try:
        rigs_map = {r["id"]: r for r in db.get_rigs_full_specs()}
        saved = 0
        for item in req.items:
            t_obj = db.get_or_create_target(
                item.canonical_name,
                ra_deg=item.ra_deg,
                dec_deg=item.dec_deg,
                default_status="Planned",
            )
            if not t_obj.common_name and item.common_name:
                t_obj.common_name = item.common_name
            if t_obj.target_type == "Unknown" and item.target_type:
                t_obj.target_type = item.target_type
            if not t_obj.major_arcmin and item.major_arcmin: 
                t_obj.major_arcmin = item.major_arcmin
            db.save_target(t_obj)

            rig_row = rigs_map.get(item.rig_id)
            flt_name = item.filter_name.strip() or (rig_row["filter_name"] if rig_row else "No Filter")
            rot_angle = round(float(item.rotation_angle), 2) if item.rotation_angle is not None else 0.0

            sess = Session(
                target_id=t_obj.id,
                rig_id=item.rig_id,
                session_date=req.night_date,
                filter_name=flt_name,
                frame_count=0,
                exposure_sec=0.0,
                total_integration_sec=0.0,
                rotation_angle=rot_angle,
                source_type="PLANNED",
                notes=f"Planned ({item.useful_hours:.1f}h window: {item.window_start_iso} -> {item.window_end_iso} | Rot: {rot_angle}°) | {item.reason_summary}",
                binning=max(1, int(item.binning or 1)),
            )
            db.save_session(sess)
            saved += 1
        return {"status": "ok", "saved": saved}
    finally:
        db.close()


@app.post("/api/planner/export-nina")
def api_export_nina(req: ExportPlanRequest):
    db = get_db()
    try:
        recs = _reconstruct_recs(db, req.items)
        tmp_path = APP_DIR / f"_tmp_nina_{req.night_date}.json"
        export_recommendations_to_nina_sequence(recs, tmp_path)
        content = tmp_path.read_text(encoding="utf-8")
        tmp_path.unlink(missing_ok=True)
        return Response(
            content=content,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="NINA_AstroPlan_{req.night_date}.json"'},
        )
    finally:
        db.close()


@app.post("/api/planner/export-ics")
def api_export_ics(req: ExportPlanRequest):
    db = get_db()
    try:
        recs = _reconstruct_recs(db, req.items)
        tmp_path = APP_DIR / f"_tmp_ics_{req.night_date}.ics"
        export_recommendations_to_ics(recs, tmp_path, req.lat, req.lon)
        content = tmp_path.read_text(encoding="utf-8")
        tmp_path.unlink(missing_ok=True)
        return Response(
            content=content,
            media_type="text/calendar",
            headers={"Content-Disposition": f'attachment; filename="AstroPlan_{req.night_date}.ics"'},
        )
    finally:
        db.close()


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_api_server(port: int):
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")

@app.get("/api/fits/browse")
def api_fits_browse(initial_dir: str = ""):
    from pathlib import Path
    import tkinter as tk
    from tkinter import filedialog

    start_dir = ""
    if initial_dir:
        p = Path(initial_dir.strip())
        if p.exists() and p.is_dir():
            start_dir = str(p)
        elif p.parent.exists() and p.parent.is_dir():
            start_dir = str(p.parent)

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(
        title="Select FITS Subframes Folder",
        initialdir=start_dir or None,
    )
    root.destroy()
    return {"folder": folder or ""}

@app.post("/api/fits/scan")
def api_fits_scan(body: dict):
    folder = (body.get("folder") or "").strip()
    if not folder:
        return {"error": "No folder specified", "frames": []}
    return scan_fits_folder(folder)


@app.get("/api/fits/header")
def api_fits_header(path: str):
    return {"cards": read_full_fits_header(path)}


@app.get("/api/fits/preview")
def api_fits_preview(path: str, zoom: str = "fit", w: int = 1100, stretch: float = 0.22):
    from fastapi.responses import Response
    safe_w = max(400, min(3200, int(w or 1100)))
    jpg_bytes = render_stretched_fits_jpeg(path, safe_w, zoom, stretch)
    return Response(content=jpg_bytes, media_type="image/jpeg")


@app.post("/api/fits/reject")
def api_fits_reject(body: dict):
    return toggle_reject_fits_file(body.get("path", ""), body.get("base_folder", ""))

@app.post("/api/fits/delete")
def api_fits_delete(body: dict):
    file_path = (body.get("path") or "").strip()
    if not file_path:
        return {"ok": False, "error": "No file path provided."}
    p = Path(file_path)
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {file_path}"}
    if p.suffix.lower() not in {".fit", ".fits", ".fts"}:
        return {"ok": False, "error": "Safety check: only FITS files (.fit/.fits/.fts) can be deleted."}
    try:
        p.unlink()
        db = get_db()
        try:
            db.conn.execute("DELETE FROM scanned_files WHERE file_path = ?", (str(p),))
            db.conn.commit()
        finally:
            db.close()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

@app.post("/api/fits/reject-batch")
def api_fits_reject_batch(body: dict):
    return set_reject_state_batch(
        body.get("paths") or [],
        body.get("base_folder", ""),
        reject=bool(body.get("reject", True)),
    )


@app.post("/api/fits/delete-batch")
def api_fits_delete_batch(body: dict):
    paths = body.get("paths") or []
    deleted_paths: list[str] = []
    db = get_db()
    try:
        for raw_p in paths:
            p = Path(str(raw_p).strip())
            if not p.is_file() or p.suffix.lower() not in {".fit", ".fits", ".fts"}:
                continue
            try:
                p.unlink()
                deleted_paths.append(str(p))
                db.conn.execute("DELETE FROM scanned_files WHERE file_path = ?", (str(p),))
            except Exception as exc:
                log.warning("Failed to delete FITS file %s: %s", p, exc)
        db.conn.commit()
    finally:
        db.close()
    return {"ok": True, "deleted": deleted_paths}

@app.post("/api/fits/set-ref")
def api_fits_set_ref(body: dict):
    path = str(body.get("path") or "").strip()
    res = toggle_reference_fits_file(path)
    if res.get("ok") and res.get("renames"):
        db = get_db()
        try:
            for item in res["renames"]:
                db.conn.execute(
                    "UPDATE scanned_files SET file_path = ? WHERE file_path = ?",
                    (item["new_path"], item["old_path"]),
                )
            db.conn.commit()
        finally:
            db.close()
    return res

@app.get("/api/fits/tilt")
def api_fits_tilt(path: str):
    return analyze_sensor_tilt(path)

# =============================================================================
# FITS DEDUPE & ORGANIZER ENDPOINTS (UNIFIED DB)
# =============================================================================
@app.get("/api/dedupe/status")
def api_dedupe_status():
    return {
        "config": dedupe_engine.config,
        "scan": dedupe_engine.scan_state,
        "quarantine": dedupe_engine.get_quarantine_summary(),
    }


@app.post("/api/dedupe/config")
def api_dedupe_save_config(body: dict):
    cfg = dedupe_engine.save_config(body or {})
    return {"ok": True, "config": cfg}


@app.post("/api/dedupe/scan/start")
def api_dedupe_scan_start(body: dict):
    body = body or {}
    mode = str(body.get("mode") or "folder").strip()
    folder = str(body.get("folder") or "").strip()
    force_rescan = bool(body.get("force_rescan", False))
    return dedupe_engine.start_scan(folder_str=folder, mode=mode, force_rescan=force_rescan)


@app.post("/api/dedupe/scan/stop")
def api_dedupe_scan_stop():
    return dedupe_engine.stop_scan()


@app.post("/api/dedupe/query")
def api_dedupe_query(body: dict):
    return dedupe_engine.query_items(body or {})


@app.post("/api/dedupe/make-original")
def api_dedupe_make_original(body: dict):
    return dedupe_engine.make_original(
        str(body.get("group_key") or ""),
        int(body.get("frame_id") or 0),
    )


@app.post("/api/dedupe/revert-group")
def api_dedupe_revert_group(body: dict):
    return dedupe_engine.revert_group(str(body.get("group_key") or ""))


@app.post("/api/dedupe/revert-all")
def api_dedupe_revert_all():
    return dedupe_engine.revert_all()


@app.post("/api/dedupe/unique/mark")
def api_dedupe_unique_mark(body: dict):
    paths = (body or {}).get("paths") or []
    return dedupe_engine.mark_unique(paths)


@app.post("/api/dedupe/unique/unmark")
def api_dedupe_unique_unmark(body: dict):
    paths = (body or {}).get("paths") or []
    return dedupe_engine.unmark_unique(paths)


@app.post("/api/dedupe/unique/clear")
def api_dedupe_unique_clear():
    return dedupe_engine.clear_unique_overrides()


@app.post("/api/dedupe/quarantine")
def api_dedupe_quarantine(body: dict):
    return dedupe_engine.move_to_quarantine(
        paths=body.get("paths"),
        all_duplicates_filters=body.get("all_duplicates_filters"),
    )


@app.post("/api/dedupe/delete")
def api_dedupe_delete(body: dict):
    return dedupe_engine.delete_permanent(
        paths=body.get("paths"),
        all_duplicates_filters=body.get("all_duplicates_filters"),
    )


@app.get("/api/dedupe/log")
def api_dedupe_get_log():
    return {"content": dedupe_engine.read_log(), "path": str(dedupe_engine.log_path)}

@app.post("/api/dedupe/export-csv")
def api_dedupe_export_csv(body: dict):
    body = body or {}
    only_mm = bool(body.get("only_multi_master", False))
    csv_text = dedupe_engine.export_duplicates_csv(body, only_multi_master=only_mm)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    default_name = f"{'FITS_MultiMaster' if only_mm else 'FITS_Duplicates'}_{ts}.csv"

    if not webview.windows:
        return {"ok": False, "error": "Desktop window not initialized."}

    save_dialog = (
        webview.FileDialog.SAVE
        if hasattr(webview, "FileDialog")
        else webview.SAVE_DIALOG
    )
    selected = webview.windows[0].create_file_dialog(
        save_dialog,
        save_filename=default_name,
        file_types=("CSV Files (*.csv)", "All Files (*.*)"),
    )
    if not selected:
        return {"ok": False, "cancelled": True}

    out_path = Path(selected if isinstance(selected, str) else selected[0])
    if out_path.suffix.lower() != ".csv":
        out_path = out_path.with_suffix(".csv")

    out_path.write_bytes(("\ufeff" + csv_text).encode("utf-8"))
    dedupe_engine.log_event("EXPORT", f"Exported duplicates CSV to \"{out_path}\" (only_multi_master={only_mm})")
    return {"ok": True, "path": str(out_path)}

@app.get("/api/dedupe/status")
def api_dedupe_status():
    return {
        "config": dedupe_engine.config,
        "scan": dedupe_engine.scan_state,
        "quarantine": dedupe_engine.get_quarantine_summary(),
    }


@app.get("/api/dedupe/quarantine/list")
def api_dedupe_quarantine_list(sync: bool = True):
    return dedupe_engine.list_quarantine_items(sync_disk=sync)


@app.get("/api/dedupe/quarantine/folder-files")
def api_dedupe_quarantine_folder_files(item_id: int):
    return dedupe_engine.get_quarantine_folder_files(item_id)


@app.post("/api/dedupe/quarantine/restore")
def api_dedupe_quarantine_restore(body: dict):
    body = body or {}
    return dedupe_engine.restore_quarantine_items(body.get("item_ids") or [])


@app.post("/api/dedupe/quarantine/delete")
def api_dedupe_quarantine_delete(body: dict):
    body = body or {}
    return dedupe_engine.delete_quarantine_items(body.get("item_ids") or [])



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
webview.start(icon=str(ICON_PATH) if ICON_PATH.exists() else None)
os._exit(0)