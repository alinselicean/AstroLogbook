from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import sys
import shutil

from io import BytesIO
from PIL import Image

from fastapi import (File, UploadFile, APIRouter, HTTPException, Query)
from fastapi.responses import (FileResponse, Response, RedirectResponse, JSONResponse)
from pydantic import BaseModel
import webview

from fs_utils import safe_recycle
from config import detect_system_coordinates
from database import LogbookDatabase, FILTER_BAND_GROUPS

from fits_inspector import (
    analyze_sensor_tilt,
    compute_fits_stats_and_histogram,
    read_full_fits_header,
    render_stretched_fits_jpeg,
    scan_fits_folder,
    set_reject_state_batch,
    toggle_reference_fits_file,
    toggle_reject_fits_file,
)
from fits_scanner import (get_drive_volume_label, scan_folder_for_new_sessions, scan_calibration_libraries)

from logger import get_logger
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
    build_new_moon_recommendations,
    export_recommendations_to_ics,
    export_recommendations_to_nina_sequence,
    fetch_night_weather_forecast,
    fetch_online_simbad_catalog,
    get_night_summary,
    load_openngc_catalog,
)

log = get_logger("api")
router = APIRouter()

# Global variables injected once from modern_app.py at startup
APP_DIR: Path = Path(".")
BUNDLE_DIR: Path = Path(".")
DB_PATH: Path = Path(".")
CATALOG_PATH: Path = Path(".")
THUMB_CACHE_DIR: Path = Path(".")
LOGS_DIR: Path = Path(".")
UI_INDEX_PATH: Path = Path(".")
APP_VERSION: str = "dev"
config_mgr = None
dedupe_engine = None

def init_routes(
    *,
    app_dir: Path,
    bundle_dir: Path,
    db_path: Path,
    catalog_path: Path,
    thumb_cache_dir: Path,
    logs_dir: Path,
    ui_index_path: Path,
    app_version: str,
    config_manager,
    dedupe,
):
    global APP_DIR, BUNDLE_DIR, DB_PATH, CATALOG_PATH, THUMB_CACHE_DIR
    global LOGS_DIR, UI_INDEX_PATH, APP_VERSION, config_mgr, dedupe_engine
    APP_DIR = app_dir
    BUNDLE_DIR = bundle_dir
    DB_PATH = db_path
    CATALOG_PATH = catalog_path
    THUMB_CACHE_DIR = thumb_cache_dir
    LOGS_DIR = logs_dir
    UI_INDEX_PATH = ui_index_path
    APP_VERSION = app_version
    config_mgr = config_manager
    dedupe_engine = dedupe


def get_db() -> LogbookDatabase:
    return LogbookDatabase(DB_PATH)


def _custom_thumb_path(target_id: int) -> Path:
    THUMB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return THUMB_CACHE_DIR / f"custom_{target_id}.jpg"


@router.post("/api/targets/{target_id}/thumbnail")
async def api_upload_target_thumbnail(target_id: int, file: UploadFile = File(...)):
    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="Only image files are allowed.")

    raw = await file.read()
    try:
        img = Image.open(BytesIO(raw)).convert("RGB")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid or unsupported image file.")

    img.thumbnail((512, 512))
    dest = _custom_thumb_path(target_id)
    img.save(dest, format="JPEG", quality=88, optimize=True)
    return {"ok": True, "url": f"/api/targets/{target_id}/thumbnail"}

@router.post("/api/targets/{target_id}/thumbnail/pick")
def api_pick_target_thumbnail(target_id: int):
    if not webview.windows:
        raise HTTPException(status_code=500, detail="Desktop window not initialized.")

    # Find the most recent session folder for this target
    db = get_db()
    try:
        row = db.conn.execute(
            """
            SELECT folder_path FROM sessions
            WHERE target_id = ? AND folder_path IS NOT NULL AND TRIM(folder_path) != ''
            ORDER BY session_date DESC, id DESC
            LIMIT 1
            """,
            (target_id,),
        ).fetchone()
    finally:
        db.close()

    start_dir = ""
    if row and row["folder_path"]:
        p = Path(row["folder_path"].strip())
        # Step up one level if it points directly to a 'lights' subfolder
        if p.name.lower().startswith("light") and p.parent.is_dir():
            start_dir = str(p.parent)
        elif p.is_dir():
            start_dir = str(p)
        elif p.parent.is_dir():
            start_dir = str(p.parent)

    dialog_type = (
        webview.FileDialog.OPEN
        if hasattr(webview, "FileDialog")
        else webview.OPEN_DIALOG
    )
    selected = webview.windows[0].create_file_dialog(
        dialog_type,
        directory=start_dir,
        allow_multiple=False,
        file_types=("Image Files (*.jpg;*.jpeg;*.png;*.webp;*.bmp)", "All Files (*.*)"),
    )
    if not selected:
        return {"ok": False, "cancelled": True}

    chosen_path = Path(selected if isinstance(selected, str) else selected[0])
    try:
        img = Image.open(chosen_path).convert("RGB")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid or unsupported image file.")

    img.thumbnail((512, 512))
    dest = _custom_thumb_path(target_id)
    img.save(dest, format="JPEG", quality=88, optimize=True)
    return {"ok": True, "url": f"/api/targets/{target_id}/thumbnail"}

@router.get("/api/targets/{target_id}/thumbnail")
def api_get_target_thumbnail(target_id: int, ra: float | None = None, dec: float | None = None, fov: float = 0.75, size: int = 160):
    custom_path = _custom_thumb_path(target_id)
    if custom_path.is_file():
        return Response(content=custom_path.read_bytes(), media_type="image/jpeg")
    if ra is not None and dec is not None:
        return RedirectResponse(url=f"/api/sky-thumbnail?ra={ra:.4f}&dec={dec:.4f}&fov={fov:.2f}&size={size}")
    raise HTTPException(status_code=404, detail="No thumbnail available.")

@router.delete("/api/targets/{target_id}/thumbnail")
def api_delete_target_thumbnail(target_id: int):
    dest = _custom_thumb_path(target_id)
    if dest.exists():
        dest.unlink()
    return {"ok": True}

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


def _compute_calib_kpi_summary(db: LogbookDatabase) -> dict:
    """Returns compact counts for KPI cards: non-duplicate sets by frame_type, duplicates, and old (>180d)."""
    rows = db.get_calib_libraries()
    sig_groups: dict[tuple, list[dict]] = {}
    for r in rows:
        age_days, age_status = _compute_calib_age_status(r.get("newest_date"))
        r["age_days"] = age_days
        r["age_status"] = age_status
        raw_temp = r.get("sensor_temp")
        norm_temp = round(float(raw_temp), 0) if raw_temp is not None else None
        sig = (
            r["frame_type"],
            (r.get("camera_name") or "").strip().lower(),
            (r.get("filter_name") or "").strip().lower(),
            r.get("exposure_sec"),
            r.get("gain"),
            r.get("offset"),
            norm_temp,
            int(r.get("binning") or 1),
        )
        sig_groups.setdefault(sig, []).append(r)

    active_by_type: dict[str, int] = {}
    dup_sets = 0
    dup_frames = 0
    old_sets = 0
    old_frames = 0

    for members in sig_groups.values():
        members.sort(key=lambda x: (x.get("newest_date") or "", x.get("id") or 0), reverse=True)
        for idx, m in enumerate(members):
            ft = str(m.get("frame_type") or "OTHER").strip().upper()
            fc = int(m.get("frame_count") or 0)
            if idx == 0:
                active_by_type[ft] = active_by_type.get(ft, 0) + 1
                if m.get("age_status") == "red":
                    old_sets += 1
                    old_frames += fc
            else:
                dup_sets += 1
                dup_frames += fc

    return {
        "total_sets": len(rows),
        "active_by_type": active_by_type,
        "dup_sets": dup_sets,
        "dup_frames": dup_frames,
        "old_sets": old_sets,
        "old_frames": old_frames,
    }

# =============================================================================
# PYDANTIC SCHEMAS
# =============================================================================
class OpenFolderReq(BaseModel):
    path: str
    expected_label: str = ""
    select_file: bool = False


class FilterGoalItem(BaseModel):
    filter_band: str
    goal_hours: float


class TargetCreateReq(BaseModel):
    canonical_name: str
    common_name: str = ""
    target_type: str = "Unknown"
    ra_deg: float
    dec_deg: float
    mag: float | None = None
    major_arcmin: float | None = None
    status: str = "Wish List"
    notes: str = ""
    goal_camera_mode: str = "OSC"
    total_goal_hours: float | None = None
    goal_optic_id: int | None = None
    filter_goals: list[FilterGoalItem] = []


class TargetUpdateReq(BaseModel):
    canonical_name: str
    common_name: str = ""
    target_type: str = "Unknown"
    ra_deg: float | None = None
    dec_deg: float | None = None
    mag: float | None = None
    major_arcmin: float | None = None
    status: str = "In Progress"
    notes: str = ""
    force_merge: bool = False
    goal_camera_mode: str | None = None
    total_goal_hours: float | None = None
    goal_optic_id: int | None = None
    filter_goals: list[FilterGoalItem] | None = None


class BulkTargetUpdateReq(BaseModel):
    target_ids: list[int]
    target_type: str | None = None
    status: str | None = None
    notes: str | None = None
    total_goal_hours: float | None = None
    clear_goal_hours: bool = False
    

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
    folder_path: str | None = None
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
    band_group: str = ""


class RigReq(BaseModel):
    name: str
    optic_id: int
    camera_id: int
    filter_id: int
    is_active: bool = True


class SettingsReq(BaseModel):
    obs_lat: float
    obs_lon: float
    min_altitude_deg: float
    min_total_exposure_min: float
    exclude_keywords: list[str]
    language: str = "en"


class PlanRequest(BaseModel):
    night_date: str
    lat: float
    lon: float
    min_alt: float = 25.0
    top_n: int = 5
    source: str = "local"
    rig_ids: list[int] = []
    horizon_profile: dict[str, float | None] | None = None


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
@router.post("/api/open-url")
def api_open_url(req: OpenUrlReq):
    import webbrowser
    target_url = (req.url or "").strip()
    if not target_url.startswith(("https://", "http://")):
        raise HTTPException(status_code=400, detail="Invalid URL")
    webbrowser.open(target_url)
    return {"status": "ok"}

@router.get("/")
def serve_index():
    if not UI_INDEX_PATH.exists():
        raise HTTPException(status_code=404, detail="modern_ui/index.html not found")
    return FileResponse(UI_INDEX_PATH)

@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    for base in (BUNDLE_DIR, APP_DIR):
        for name in ("icon.ico", "favicon.ico", "astrologbook.ico"):
            ico_path = base / name
            if ico_path.is_file():
                return FileResponse(str(ico_path), media_type="image/x-icon")
    return Response(status_code=204)

@router.get("/api/bootstrap")
def api_bootstrap():
    db = get_db()
    try:
        local_entries = load_openngc_catalog(CATALOG_PATH)
        db.enrich_targets_from_catalog(local_entries)
        portfolio = db.get_portfolio_summary()
        # Flag targets that have a custom thumbnail saved on disk
        for p in portfolio:
            p["has_custom_thumb"] = _custom_thumb_path(p["id"]).is_file()
        rigs_raw = db.get_rigs_full_specs(include_inactive=True)
        profiles = [
            {**compute_rig_optical_profile(r).__dict__, "is_active": bool(r.get("is_active", 1))}
            for r in rigs_raw
        ]

        optics = [dict(r) for r in db.conn.execute("SELECT * FROM optics ORDER BY name").fetchall()]
        cameras = [dict(r) for r in db.conn.execute("SELECT * FROM cameras ORDER BY name").fetchall()]
        filters = [dict(r) for r in db.conn.execute("SELECT * FROM filters ORDER BY name").fetchall()]
        active_sessions_count = db.conn.execute("""
            SELECT COUNT(*) FROM sessions
            WHERE UPPER(COALESCE(source_type, '')) NOT IN ('ARCHIVED','PLANNED')
        """).fetchone()[0]
        unique_overrides_count = db.conn.execute(
            "SELECT COUNT(*) FROM dedupe_unique_paths"
        ).fetchone()[0]
        total_hours = round(sum(p["total_hours"] for p in portfolio), 2)
        total_frames = sum(p["total_frames"] for p in portfolio)
        arch_row = db.conn.execute("""
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(total_integration_sec), 0) / 3600.0 AS hours
            FROM sessions
            WHERE UPPER(COALESCE(source_type, '')) = 'ARCHIVED'
        """).fetchone()

        archived_sessions_count = int(arch_row["cnt"] or 0)
        archived_sessions_hours = round(float(arch_row["hours"] or 0.0), 1)
        return {
            "app_version": APP_VERSION,
            "config": config_mgr.data,
            "stats": {
                "targets_count": len(portfolio),
                "total_hours": total_hours,
                "total_frames": total_frames,
                "rigs_count": sum(1 for p in profiles if p["is_active"]),
                "rigs_total": len(profiles),  # Active + hidden rigs
                "local_catalog_count": len(local_entries),
                "unique_overrides_count": int(unique_overrides_count or 0),
                "archived_sessions_count": archived_sessions_count,
                "archived_sessions_hours": archived_sessions_hours,
                "active_sessions_count": int(active_sessions_count or 0),
            },
            "portfolio": portfolio,
            "rigs": profiles,
            "target_types": db.get_target_types(),
            "filter_band_groups": FILTER_BAND_GROUPS,
            "equipment": {
                "optics": optics,
                "cameras": cameras,
                "filters": filters,
            },
            "calib_summary": _compute_calib_kpi_summary(db),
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


@router.post("/api/open-folder")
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

@router.get("/api/sky-thumbnail")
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

@router.get("/api/cache-stats")
def api_cache_stats():
    files = list(THUMB_CACHE_DIR.glob("*.jpg"))
    total_bytes = sum(f.stat().st_size for f in files if f.is_file())
    return {
        "file_count": len(files),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
    }


@router.post("/api/cache-clear")
def api_cache_clear():
    deleted = 0
    for f in THUMB_CACHE_DIR.glob("*.jpg"):
        try:
            f.unlink()
            deleted += 1
        except Exception:
            pass
    return {"status": "ok", "deleted": deleted}

@router.post("/api/open-logs")
def api_open_logs():
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    _launch_explorer(str(LOGS_DIR))
    return {"status": "ok", "path": str(LOGS_DIR)}

# =============================================================================
# LOGBOOK & TARGETS CRUD
# =============================================================================
@router.put("/api/targets/bulk")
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

        if req.clear_goal_hours:
            updates.append("total_goal_hours = NULL")
        elif req.total_goal_hours is not None:
            updates.append("total_goal_hours = ?")
            params.append(round(float(req.total_goal_hours), 2) if req.total_goal_hours > 0 else None)
            
        updates.append("last_mod_datetime = ?")
        params.append(datetime.now().isoformat(timespec="seconds"))
        placeholders = ",".join("?" for _ in ids)
        sql = f"UPDATE targets SET {', '.join(updates)} WHERE id IN ({placeholders})"
        db.conn.execute(sql, (*params, *ids))
        db.conn.commit()
        return {"status": "ok", "updated": len(ids)}
    finally:
        db.close()


@router.put("/api/sessions/bulk")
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
        now_iso = datetime.now().isoformat(timespec="seconds")
        updates.append("last_mod_datetime = ?")
        params.append(now_iso)
        sql = f"UPDATE sessions SET {', '.join(updates)} WHERE id IN ({placeholders})"
        db.conn.execute(sql, (*params, *ids))

        if req.frame_count is not None or req.exposure_sec is not None:
            db.conn.execute(
                f"UPDATE sessions SET total_integration_sec = ROUND(frame_count * exposure_sec, 2) WHERE id IN ({placeholders})",
                ids,
            )

        t_rows = db.conn.execute(
            f"SELECT DISTINCT target_id FROM sessions WHERE id IN ({placeholders})",
            ids,
        ).fetchall()
        for tr in t_rows:
            db.touch_target_mod(int(tr["target_id"]), now_iso, auto_commit=False)
        db.conn.commit()
        return {"status": "ok", "updated": len(ids)}
    finally:
        db.close()

@router.put("/api/sessions/move-target")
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
        now_iso = datetime.now().isoformat(timespec="seconds")
        db.touch_target_mod(int(req.dest_target_id), now_iso, auto_commit=False)
        db.conn.commit()
        return {
            "status": "ok",
            "moved": len(ids),
            "dest_target_id": int(dest["id"]),
            "dest_canonical_name": dest["canonical_name"],
        }
    finally:
        db.close()
        
@router.post("/api/targets/enrich")
def api_enrich_targets():
    db = get_db()
    try:
        local_entries = load_openngc_catalog(CATALOG_PATH)
        updated = db.enrich_targets_from_catalog(local_entries)
        return {"status": "ok", "updated": updated}
    finally:
        db.close()

@router.get("/api/targets/{target_id}/tonight-preview")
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
                "visible_sectors": rec.visible_sectors or [],
                "fov_fill_pct": rec.fov_fill_pct,
                "reason_summary": rec.reason_summary,
                "recommended_binning": rec.recommended_binning,
            },
        }
    finally:
        db.close()

@router.get("/api/targets/{target_id}/sessions")
def api_target_sessions(target_id: int):
    db = get_db()
    try:
        return {
            "sessions": db.get_sessions_for_target(target_id),
            "filter_breakdown": db.get_target_filter_breakdown(target_id),
        }
    finally:
        db.close()


@router.put("/api/targets/{target_id}")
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
        now_iso = datetime.now().isoformat(timespec="seconds")

        maj_val = round(float(req.major_arcmin), 2) if req.major_arcmin is not None else None
        cam_mode = req.goal_camera_mode.strip().upper() if req.goal_camera_mode else None
        if cam_mode and cam_mode not in ("OSC", "MONO"):
            raise HTTPException(status_code=400, detail="Camera mode must be 'OSC' or 'MONO'.")

        total_goal_val = round(float(req.total_goal_hours), 2) if req.total_goal_hours and req.total_goal_hours > 0 else None

        if req.filter_goals is not None:
            sum_hrs = db.set_target_filter_goals(
                target_id,
                [g.dict() for g in req.filter_goals],
                auto_commit=False,
            )
            if sum_hrs is not None:
                total_goal_val = sum_hrs

        db.conn.execute(
            """
            UPDATE targets
            SET canonical_name = ?, common_name = ?, target_type = ?, ra_deg = ?, dec_deg = ?,
                mag = ?, major_arcmin = COALESCE(?, major_arcmin), status = ?, notes = ?,
                goal_camera_mode = ?, total_goal_hours = ?, goal_optic_id = ?, last_mod_datetime = ?
            WHERE id = ?
            """,
            (
                new_name,
                req.common_name.strip(),
                canonical_type,
                ra_val,
                dec_val,
                mag_val,
                maj_val,
                req.status.strip(),
                req.notes.strip(),
                cam_mode,
                total_goal_val,
                req.goal_optic_id,
                now_iso,
                target_id,
            ),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

@router.delete("/api/targets/{target_id}")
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

        db.conn.execute("DELETE FROM target_filter_goals WHERE target_id = ?", (target_id,))
        db.conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@router.put("/api/sessions/{session_id}")
def api_update_session(session_id: int, req: SessionUpdateReq):
    db = get_db()
    try:
        total_sec = round(max(0, req.frame_count) * max(0.0, req.exposure_sec), 2)
        rot_val = round(float(req.rotation_angle), 2) if req.rotation_angle is not None else None
        now_iso = datetime.now().isoformat(timespec="seconds")

        folder_val = req.folder_path.strip() if req.folder_path is not None else None
        drive_label_val = req.drive_label.strip()
        if folder_val and not drive_label_val:
            drive_label_val = get_drive_volume_label(folder_val)

        if folder_val is not None:
            db.conn.execute(
                """
                UPDATE sessions
                SET session_date = ?, rig_id = ?, camera_id = ?, filter_name = ?, calib_mask = ?,
                    frame_count = ?, exposure_sec = ?, total_integration_sec = ?, gain = ?, binning = ?,
                    rotation_angle = ?, folder_path = ?, drive_label = ?, notes = ?, last_mod_datetime = ?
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
                    folder_val,
                    drive_label_val,
                    req.notes.strip(),
                    now_iso,
                    session_id,
                ),
            )
        else:
            db.conn.execute(
                """
                UPDATE sessions
                SET session_date = ?, rig_id = ?, camera_id = ?, filter_name = ?, calib_mask = ?,
                    frame_count = ?, exposure_sec = ?, total_integration_sec = ?, gain = ?, binning = ?,
                    rotation_angle = ?, notes = ?, last_mod_datetime = ?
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
                    now_iso,
                    session_id,
                ),
            )

        row = db.conn.execute("SELECT target_id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if row:
            db.touch_target_mod(int(row["target_id"]), now_iso, auto_commit=False)
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@router.delete("/api/sessions/{session_id}")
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
@router.post("/api/equipment/optics")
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


@router.put("/api/equipment/optics/{item_id}")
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


@router.put("/api/equipment/cameras/{item_id}")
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


@router.put("/api/equipment/filters/{item_id}")
def api_edit_filter(item_id: int, req: FilterReq):
    new_name = req.name.strip()
    db = get_db()
    try:
        old_row = db.conn.execute("SELECT name FROM filters WHERE id = ?", (item_id,)).fetchone()
        old_name = (old_row["name"] or "").strip() if old_row else ""

        db.conn.execute(
            "UPDATE filters SET name = ?, band_type = ?, band_group = ? WHERE id = ?",
            (new_name, req.band_type.strip(), req.band_group.strip(), item_id),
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


@router.put("/api/equipment/rigs/{rig_id}")
def api_edit_rig(rig_id: int, req: RigReq):
    db = get_db()
    try:
        db.conn.execute(
            "UPDATE rigs SET name = ?, optic_id = ?, camera_id = ?, filter_id = ?, is_active = ? WHERE id = ?",
            (req.name.strip(), req.optic_id, req.camera_id, req.filter_id, 1 if req.is_active else 0, rig_id),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()

@router.patch("/api/equipment/rigs/{rig_id}/active")
def api_toggle_rig_active(rig_id: int, body: dict):
    is_active = 1 if bool((body or {}).get("is_active", True)) else 0
    db = get_db()
    try:
        db.conn.execute("UPDATE rigs SET is_active = ? WHERE id = ?", (is_active, rig_id))
        db.conn.commit()
        return {"status": "ok", "rig_id": rig_id, "is_active": bool(is_active)}
    finally:
        db.close()

@router.patch("/api/equipment/optics/{item_id}/preferred")
def api_toggle_optic_preferred(item_id: int, body: dict):
    is_preferred = 1 if bool((body or {}).get("is_preferred", True)) else 0
    db = get_db()
    try:
        exists = db.conn.execute("SELECT id FROM optics WHERE id = ?", (item_id,)).fetchone()
        if not exists:
            raise HTTPException(status_code=404, detail="Optic not found.")
        db.conn.execute("UPDATE optics SET is_preferred = 0")
        if is_preferred:
            db.conn.execute("UPDATE optics SET is_preferred = 1 WHERE id = ?", (item_id,))
        db.conn.commit()
        return {"status": "ok", "optic_id": item_id, "is_preferred": bool(is_preferred)}
    finally:
        db.close()

@router.delete("/api/equipment/optics/{item_id}")
def api_del_optic(item_id: int):
    db = get_db()
    try:
        cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM rigs WHERE optic_id = ?", (item_id,)).fetchone()["cnt"]
        if cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete optic: used by {cnt} configured rig(s).")

        goal_cnt = db.conn.execute("SELECT COUNT(*) AS cnt FROM targets WHERE goal_optic_id = ?", (item_id,)).fetchone()["cnt"]
        if goal_cnt > 0:
            raise HTTPException(status_code=409, detail=f"Cannot delete optic: referenced as goal optic by {goal_cnt} target(s).")

        db.conn.execute("DELETE FROM optics WHERE id = ?", (item_id,))
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@router.post("/api/equipment/cameras")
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


@router.delete("/api/equipment/cameras/{item_id}")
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


@router.post("/api/equipment/filters")
def api_add_filter(req: FilterReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO filters (name, band_type, band_group) VALUES (?, ?, ?)",
            (req.name.strip(), req.band_type.strip(), req.band_group.strip()),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@router.delete("/api/equipment/filters/{item_id}")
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


@router.post("/api/equipment/rigs")
def api_add_rig(req: RigReq):
    db = get_db()
    try:
        db.conn.execute(
            "INSERT INTO rigs (name, optic_id, camera_id, filter_id, is_active) VALUES (?, ?, ?, ?, ?)",
            (req.name.strip(), req.optic_id, req.camera_id, req.filter_id, 1 if req.is_active else 0),
        )
        db.conn.commit()
        return {"status": "ok"}
    finally:
        db.close()


@router.delete("/api/equipment/rigs/{rig_id}")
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
class UiPrefsReq(BaseModel):
    split_widths: dict[str, float] | None = None


@router.post("/api/ui-prefs")
def api_save_ui_prefs(req: UiPrefsReq):
    if req.split_widths is not None:
        current = dict(config_mgr.data.get("split_widths") or {})
        for k, v in req.split_widths.items():
            try:
                current[str(k)] = round(max(24.0, min(76.0, float(v))), 1)
            except (TypeError, ValueError):
                continue
        config_mgr.save({"split_widths": current})
    return {"status": "ok", "split_widths": config_mgr.data.get("split_widths") or {}}

@router.post("/api/settings")
def api_save_settings(req: SettingsReq):
    config_mgr.save({
        "obs_lat": req.obs_lat,
        "obs_lon": req.obs_lon,
        "min_altitude_deg": req.min_altitude_deg,
        "min_total_exposure_min": req.min_total_exposure_min,
        "exclude_keywords": [k.strip() for k in req.exclude_keywords if k.strip()],
        "language": (req.language or "en").strip().lower(),
    })
    return {"status": "ok", "config": config_mgr.data}


@router.get("/api/location/detect")
def api_detect_location():
    try:
        lat, lon, source = detect_system_coordinates()
        config_mgr.save({"obs_lat": lat, "obs_lon": lon})
        return {"lat": lat, "lon": lon, "source": source}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/scan/pick-and-run")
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

@router.post("/api/sessions/resync-disk")
def api_resync_sessions_with_disk():
    """Verify mounted drive labels and soft-delete missing FITS files in scanned_files."""
    db = get_db()
    try:
        res = db.resync_sessions_with_disk(get_drive_volume_label)
        log.info(
            "Disk resync finished: checked=%d skipped=%d marked_missing=%d restored=%d",
            res["checked_sessions"],
            res["skipped_offline_or_mismatch"],
            res["marked_missing"],
            res["restored_found"],
        )
        return {"ok": True, **res}
    finally:
        db.close()

class ArchiveSessionReq(BaseModel):
    remove_empty_folder: bool = False


@router.get("/api/sessions/{session_id}/archive-preview")
def api_session_archive_preview(session_id: int):
    db = get_db()
    try:
        return db.get_session_archive_preview(session_id, get_drive_volume_label)
    finally:
        db.close()


@router.post("/api/sessions/{session_id}/archive")
def api_archive_session(session_id: int, req: ArchiveSessionReq):
    db = get_db()
    try:
        res = db.archive_session(
            session_id,
            get_drive_volume_label,
            remove_empty_folder=bool(req.remove_empty_folder),
        )
        if res.get("ok"):
            log.info(
                "Archived session id=%d at %s | deleted=%d files (%.2f GB) | folder_removed=%s | errors=%d",
                session_id,
                res.get("archived_date", "-"),
                res["deleted_files"],
                res["freed_gb"],
                res["folder_removed"],
                len(res.get("errors") or []),
            )
        return res
    finally:
        db.close()

@router.post("/api/sessions/{session_id}/restore")
def api_restore_session(session_id: int):
    """Restore an archived session by moving files back from its local _Archive folder."""
    db=get_db()
    return db.restore_session(session_id)

# =============================================================================
# PLANNER, CATALOG & EXPORTS (N.I.N.A. .JSON & iCALENDAR .ICS)
# =============================================================================
@router.post("/api/catalog/download")
def api_download_catalog():
    try:
        count = download_openngc_catalog(CATALOG_PATH)
        return {"status": "ok", "count": count}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/api/planner/evaluate")
def api_evaluate_night(req: PlanRequest):
    db = get_db()
    try:
        cfg_updates = {
            "obs_lat": req.lat,
            "obs_lon": req.lon,
            "min_altitude_deg": req.min_alt,
        }
        if req.horizon_profile is not None:
            cfg_updates["horizon_profile"] = req.horizon_profile
        config_mgr.save(cfg_updates)

        # config_mgr.save({"obs_lat": req.lat, "obs_lon": req.lon, "min_altitude_deg": req.min_alt})
        all_rigs = [compute_rig_optical_profile(r) for r in db.get_rigs_full_specs()]
        selected_rigs = [r for r in all_rigs if not req.rig_ids or r.rig_id in req.rig_ids]

        night_info = get_night_summary(req.night_date, req.lat, req.lon)
        moon_details = _compute_moon_phase_details(req.night_date, req.lon)
        weather_details = fetch_night_weather_forecast(req.night_date, req.lat, req.lon)

        if not selected_rigs:
            log.info(
                "Planner evaluated night=%s with no active rigs (returning sidebar ephemeris/weather only)",
                req.night_date,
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
                "total_candidates": 0,
                "targets": [],
                "lookup": {},
            }

        if req.source == "local":
            base_catalog = load_openngc_catalog(CATALOG_PATH)
        elif req.source == "online":
            base_catalog = fetch_online_simbad_catalog(min_size_arcmin=2.0)
        else:
            base_catalog = []

        portfolio = db.get_portfolio_summary()
        candidates = build_candidate_pool(base_catalog, portfolio)

        unified, lookup = evaluate_all_visible_targets(
            rigs=selected_rigs,
            candidates=candidates,
            night_info=night_info,
            lat_deg=req.lat,
            lon_deg=req.lon,
            min_alt_deg=req.min_alt,
            top_n_per_rig=req.top_n,
            hourly_cloud_map=weather_details.get("hourly_clouds"),
            horizon_profile=req.horizon_profile if req.horizon_profile is not None else config_mgr.data.get("horizon_profile"),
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
                "visible_sectors": rec.visible_sectors or [],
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


@router.post("/api/planner/save-logbook")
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
            if (t_obj.status or "").strip().lower() == "wish list":
                t_obj.status = "Planned"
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


@router.post("/api/planner/export-nina")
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


@router.post("/api/planner/export-ics")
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


@router.get("/api/fits/browse")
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

@router.post("/api/fits/scan")
def api_fits_scan(body: dict):
    folder = (body.get("folder") or "").strip()
    if not folder:
        return {"error": "No folder specified", "frames": []}
    return scan_fits_folder(folder)


@router.get("/api/fits/header")
def api_fits_header(path: str):
    return {"cards": read_full_fits_header(path)}


@router.get("/api/fits/preview")
def api_fits_preview(path: str, zoom: str = "fit", w: int = 1100, stretch: float = 0.22, clip: bool = False):
    from fastapi.responses import Response
    safe_w = max(400, min(3200, int(w or 1100)))
    jpg_bytes = render_stretched_fits_jpeg(path, safe_w, zoom, stretch, show_clip=clip)
    return Response(content=jpg_bytes, media_type="image/jpeg")


@router.get("/api/fits/stats")
def api_fits_stats(path: str):
    return compute_fits_stats_and_histogram(path)


@router.post("/api/fits/reject")
def api_fits_reject(body: dict):
    return toggle_reject_fits_file(body.get("path", ""), body.get("base_folder", ""))

@router.post("/api/fits/delete")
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
        # Move file to OS Recycle Bin instead of permanently deleting it
        safe_recycle(p)
        db = get_db()
        try:
            db.conn.execute("DELETE FROM scanned_files WHERE file_path = ?", (str(p),))
            db.conn.commit()
        finally:
            db.close()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

@router.post("/api/fits/reject-batch")
def api_fits_reject_batch(body: dict):
    return set_reject_state_batch(
        body.get("paths") or [],
        body.get("base_folder", ""),
        reject=bool(body.get("reject", True)),
    )


@router.post("/api/fits/delete-batch")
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
                # Move file to OS Recycle Bin instead of permanently deleting it
                safe_recycle(p)
                deleted_paths.append(str(p))
                db.conn.execute("DELETE FROM scanned_files WHERE file_path = ?", (str(p),))
            except Exception as exc:
                log.warning("Failed to delete FITS file %s: %s", p, exc)
        db.conn.commit()
    finally:
        db.close()
    return {"ok": True, "deleted": deleted_paths}

@router.post("/api/fits/set-ref")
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

@router.get("/api/fits/tilt")
def api_fits_tilt(path: str):
    return analyze_sensor_tilt(path)

# ==============================================================================
# GOODIES: ANNUAL MOON CALENDAR & NIGHT WINDOW ENGINE
# ==============================================================================

def _goodies_get_observer() -> tuple[float, float, str]:
    """Return (lat, lon, location_name) from the active ConfigManager instance."""
    try:
        cfg = config_mgr.data or {}
        lat = float(cfg.get("obs_lat", 46.57) or 46.57)
        lon = float(cfg.get("obs_lon", 23.79) or 23.79)
        name = str(cfg.get("obs_name", "Observatory") or "Observatory")
        return lat, lon, name
    except Exception:
        return 46.57, 23.79, "Observatory"
    
def _goodies_moon_state(jd_utc: float) -> dict:
    """Compute Moon phase, illumination percentage, lunar age (days), and phase fraction."""
    m_ra, _, illum = _moon_ra_dec_and_illum(jd_utc)
    s_ra, _ = _sun_ra_dec_deg(jd_utc)
    _, _, illum_next = _moon_ra_dec_and_illum(jd_utc + 0.25)

    waxing = illum_next >= illum
    elong = (m_ra - s_ra) % 360.0
    phase_frac = round((elong / 360.0) % 1.0, 4)
    age_days = round(phase_frac * 29.530588853, 1)

    if illum < 3.0:
        phase_name = "New Moon"
    elif illum < 45.0:
        phase_name = "Waxing Crescent" if waxing else "Waning Crescent"
    elif illum <= 55.0:
        phase_name = "First Quarter" if waxing else "Last Quarter"
    elif illum < 97.0:
        phase_name = "Waxing Gibbous" if waxing else "Waning Gibbous"
    else:
        phase_name = "Full Moon"

    return {
        "illum": round(illum, 1),
        "phase_frac": phase_frac,
        "age_days": age_days,
        "phase_name": phase_name,
        "waxing": waxing,
    }


def _goodies_sun_moon_alt(jd_utc: float, lat_deg: float, lon_deg: float) -> tuple[float, float]:
    """Compute topocentric/geocentric altitude (degrees) for the Sun and Moon at jd_utc."""
    import math
    d = jd_utc - 2451545.0
    lat = math.radians(lat_deg)

    # Greenwich Mean Sidereal Time (GMST) and Local Sidereal Time (LST)
    gmst = (280.46061837 + 360.98564736629 * d) % 360.0
    lst = math.radians((gmst + lon_deg) % 360.0)

    # Low-precision Solar coordinates (~0.01 deg accuracy)
    g_sun = math.radians((357.529 + 0.98560028 * d) % 360.0)
    q_sun = (280.459 + 0.98564736 * d) % 360.0
    L_sun = math.radians((q_sun + 1.915 * math.sin(g_sun) + 0.020 * math.sin(2 * g_sun)) % 360.0)
    eps = math.radians(23.439 - 0.00000036 * d)
    ra_sun = math.atan2(math.cos(eps) * math.sin(L_sun), math.cos(L_sun))
    dec_sun = math.asin(math.sin(eps) * math.sin(L_sun))
    ha_sun = lst - ra_sun
    sin_alt_sun = math.sin(lat) * math.sin(dec_sun) + math.cos(lat) * math.cos(dec_sun) * math.cos(ha_sun)
    alt_sun = math.degrees(math.asin(max(-1.0, min(1.0, sin_alt_sun))))

    # Low-precision Lunar coordinates (~0.3 deg accuracy, sufficient for rise/set windows)
    L_m = math.radians((218.316 + 13.176396 * d) % 360.0)
    M_m = math.radians((134.963 + 13.064993 * d) % 360.0)
    F_m = math.radians((93.272 + 13.229350 * d) % 360.0)
    lon_m = L_m + math.radians(6.289 * math.sin(M_m))
    lat_m = math.radians(5.128 * math.sin(F_m))
    ra_m = math.atan2(
        math.sin(lon_m) * math.cos(eps) - math.tan(lat_m) * math.sin(eps),
        math.cos(lon_m),
    )
    dec_m = math.asin(
        math.sin(lat_m) * math.cos(eps) + math.cos(lat_m) * math.sin(eps) * math.sin(lon_m)
    )
    ha_m = lst - ra_m
    sin_alt_m = math.sin(lat) * math.sin(dec_m) + math.cos(lat) * math.cos(dec_m) * math.cos(ha_m)
    alt_moon = math.degrees(math.asin(max(-1.0, min(1.0, sin_alt_m))))

    return alt_sun, alt_moon


def _goodies_dt_to_jd(dt_utc) -> float:
    """Convert a timezone-aware UTC datetime object to Julian Date."""
    return dt_utc.timestamp() / 86400.0 + 2440587.5


@router.get("/api/goodies/moon-calendar")
def api_goodies_moon_calendar(year: int = Query(default=2026, ge=1990, le=2100)):
    """Generate annual lunar calendar data (12 months x 31 days) for the poster grid."""
    import calendar
    from datetime import datetime, timezone

    lat, lon, loc_name = _goodies_get_observer()
    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo or timezone.utc

    months = []

    for m in range(1, 13):
        days_in_month = calendar.monthrange(year, m)[1]
        days_list = []
        for d in range(1, days_in_month + 1):
            # Evaluate lunar state near local midnight (23:30 local time for that observing evening)
            dt_local = datetime(year, m, d, 23, 30, 0, tzinfo=tz)
            dt_utc = dt_local.astimezone(timezone.utc)
            jd = _goodies_dt_to_jd(dt_utc)
            st = _goodies_moon_state(jd)
            wd = dt_local.weekday()  # 0=Mon .. 6=Sun
            is_dark_sky = st["illum"] <= 15.0
            days_list.append({
                "day": d,
                "date": f"{year:04d}-{m:02d}-{d:02d}",
                "weekday": wd,
                "weekday_short": ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"][wd],
                "is_weekend": wd in (4, 5),  # Friday / Saturday observing nights
                "illum": st["illum"],
                "phase_frac": st["phase_frac"],
                "age_days": st["age_days"],
                "phase_name": st["phase_name"],
                "waxing": st["waxing"],
                "is_dark_sky": is_dark_sky,
            })
        months.append({
            "month": m,
            "name": calendar.month_name[m],
            "short_name": calendar.month_abbr[m].upper(),
            "days_count": days_in_month,
            "days": days_list,
        })

    return {
        "ok": True,
        "year": year,
        "observer": {"lat": lat, "lon": lon, "name": loc_name},
        "months": months,
    }


@router.get("/api/goodies/moon-day-details")
def api_goodies_moon_day_details(date_str: str = Query(...)):
    """Compute detailed night sky windows and astrophotography recommendations for date_str (YYYY-MM-DD)."""
    from datetime import datetime, timezone, timedelta

    lat, lon, loc_name = _goodies_get_observer()
    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo or timezone.utc

    base_date = datetime.strptime(date_str, "%Y-%m-%d")
    # Night window spans from 16:00 on the selected date to 08:00 the next morning
    start_local = datetime(base_date.year, base_date.month, base_date.day, 16, 0, 0, tzinfo=tz)

    # Lunar state near local midnight
    mid_local = datetime(base_date.year, base_date.month, base_date.day, 23, 59, 0, tzinfo=tz)
    state = _goodies_moon_state(_goodies_dt_to_jd(mid_local.astimezone(timezone.utc)))

    # Step through the night in 10-minute increments (96 steps = 16 hours)
    astro_dusk = None
    astro_dawn = None
    moonrise = None
    moonset = None
    astro_dark_mins = 0
    moonless_dark_mins = 0

    prev_sun = None
    prev_moon = None

    for step in range(97):
        cur_local = start_local + timedelta(minutes=step * 10)
        alt_sun, alt_moon = _goodies_sun_moon_alt(_goodies_dt_to_jd(cur_local.astimezone(timezone.utc)), lat, lon)

        if prev_sun is not None:
            if prev_sun >= -18.0 and alt_sun < -18.0 and astro_dusk is None:
                astro_dusk = cur_local.strftime("%H:%M")
            if prev_sun < -18.0 and alt_sun >= -18.0:
                astro_dawn = cur_local.strftime("%H:%M")

        if prev_moon is not None:
            if prev_moon < 0.0 and alt_moon >= 0.0 and moonrise is None:
                moonrise = cur_local.strftime("%H:%M")
            if prev_moon >= 0.0 and alt_moon < 0.0 and moonset is None:
                moonset = cur_local.strftime("%H:%M")

        if step < 96 and alt_sun < -18.0:
            astro_dark_mins += 10
            if alt_moon < 0.0 or state["illum"] <= 12.0:
                moonless_dark_mins += 10

        prev_sun = alt_sun
        prev_moon = alt_moon

    illum = state["illum"]
    moonless_hours = round(moonless_dark_mins / 60.0, 1)
    astro_dark_hours = round(astro_dark_mins / 60.0, 1)

    if illum <= 15.0:
        sky_grade = "Optimal Dark Sky (New Moon Window)"
        grade_badge = "emerald"
        filters_rec = ["Broadband LRGB", "OSC Color (No Filter / UV-IR Cut)", "Dual-Band / SHO"]
        targets_rec = [
            "Faint Galaxies & Galaxy Clusters",
            "Reflection Nebulae & Integrated Flux Nebulae (IFN)",
            "Dark Nebulae (LDN / Barnard objects)",
        ]
        strategy = "Prime deep-sky window. Prioritize broadband LRGB or faint reflection/dark nebulae that suffer heavily under moonlight."
    elif illum <= 45.0:
        sky_grade = "Good Partial Dark Window"
        grade_badge = "sky"
        filters_rec = ["LRGB (during moonless hours)", "Dual-Band (Ha/OIII)", "Narrowband Ha / SII"]
        targets_rec = [
            "Bright Emission Nebulae & Supernova Remnants",
            "Open & Globular Star Clusters",
            "Broadband targets before moonrise / after moonset",
        ]
        strategy = f"You still get ~{moonless_hours}h of moonless astronomical darkness. Shoot RGB/broadband while the Moon is below the horizon, then switch to narrowband."
    elif illum <= 75.0:
        sky_grade = "Moderate Moonlight — Narrowband Favored"
        grade_badge = "amber"
        filters_rec = ["Narrowband 3nm–7nm (Ha, SII)", "Dual-Band (Ha/OIII)"]
        targets_rec = [
            "H-alpha Emission Regions & Wolf-Rayet Shells",
            "High Surface-Brightness Planetary Nebulae",
            "Star Clusters (short exposures)",
        ]
        strategy = "Avoid faint broadband galaxies and reflection nebulae. Focus on Hydrogen-alpha (Ha) and Sulfur-II (SII) channels, keeping >30° angular separation from the Moon."
    else:
        sky_grade = "Bright Moon — Narrowband / Lunar Only"
        grade_badge = "rose"
        filters_rec = ["Narrowband 3nm–5nm Ha", "IR Pass / Planetary", "Calibration Frames"]
        targets_rec = [
            "Bright H-alpha Nebulae (far from Moon)",
            "Lunar Craters & Terminator Mosaics",
            "Darks / Bias / Flats Library Refresh",
        ]
        strategy = "Full/Gibbous Moon washes out broadband and OIII contrast. Stick strictly to 3nm–5nm Ha narrowband (>45° from Moon) or planetary/lunar imaging."

    return {
        "ok": True,
        "date": date_str,
        "observer": {"lat": lat, "lon": lon, "name": loc_name},
        "moon": state,
        "night": {
            "astro_dusk": astro_dusk or "N/A",
            "astro_dawn": astro_dawn or "N/A",
            "moonrise": moonrise or "Below horizon",
            "moonset": moonset or "Stays up",
            "astro_dark_hours": astro_dark_hours,
            "moonless_hours": moonless_hours,
        },
        "recommendations": {
            "sky_grade": sky_grade,
            "badge": grade_badge,
            "filters": filters_rec,
            "targets": targets_rec,
            "strategy": strategy,
        },
        "timeanddate_url": f"https://www.timeanddate.com/moon/phases/?year={base_date.year}",
    }

@router.post("/api/goodies/export-moon-poster")
def api_goodies_export_moon_poster(body: dict):
    """Save the rendered Hi-Res Moon Calendar PNG via PyWebView native Save As dialog."""
    import base64

    body = body or {}
    year = body.get("year", 2026)
    data_url = str(body.get("image_data") or "")
    if not data_url.startswith("data:image/png;base64,"):
        return {"ok": False, "error": "Invalid PNG payload."}

    if not webview.windows:
        return {"ok": False, "error": "Desktop window not initialized."}

    save_dialog = (
        webview.FileDialog.SAVE
        if hasattr(webview, "FileDialog")
        else webview.SAVE_DIALOG
    )
    default_name = f"Moon_Phases_{year}_HiRes_3600x2400.png"
    selected = webview.windows[0].create_file_dialog(
        save_dialog,
        save_filename=default_name,
        file_types=("PNG Image (*.png)", "All Files (*.*)"),
    )
    if not selected:
        return {"ok": False, "cancelled": True}

    out_path = Path(selected if isinstance(selected, str) else selected[0])
    if out_path.suffix.lower() != ".png":
        out_path = out_path.with_suffix(".png")

    raw_bytes = base64.b64decode(data_url.split(",", 1)[1])
    out_path.write_bytes(raw_bytes)
    return {"ok": True, "path": str(out_path)}

@router.get("/api/goodies/new-moon-recommendations")
def api_goodies_new_moon_recommendations(
    date_str: str = Query(...),
    rig_ids: str = Query(default=""),
    top_n: int = Query(default=5, ge=1, le=25),
    max_items: int = Query(default=12, ge=1, le=30),
):
    """Return prioritized New Moon recommendations, night summary, moon state, and weather."""
    db = get_db()
    try:
        lat, lon, loc_name = _goodies_get_observer()
        cfg = config_mgr.data or {}
        min_alt = float(cfg.get("min_altitude_deg", 25.0) or 25.0)
        horizon_profile = cfg.get("horizon_profile")

        parsed_rig_ids: set[int] = set()
        if rig_ids.strip():
            for part in rig_ids.split(","):
                part = part.strip()
                if part.isdigit():
                    parsed_rig_ids.add(int(part))

        all_rigs = [compute_rig_optical_profile(r) for r in db.get_rigs_full_specs()]
        selected_rigs = [
            r for r in all_rigs
            if (not parsed_rig_ids and r.rig_id is not None) or (r.rig_id in parsed_rig_ids)
        ]

        local_entries = load_openngc_catalog(CATALOG_PATH)
        portfolio = db.get_portfolio_summary()

        # Attach per-filter logged hours map onto portfolio rows when available
        hours_by_target_key: dict[str, dict[str, float]] = {}
        try:
            from database import _normalize_lookup_key
            flt_rows = db.conn.execute(
                """
                SELECT t.canonical_name, o.filter_name, COALESCE(SUM(o.duration_min), 0) / 60.0 AS hrs
                FROM observations o
                JOIN targets t ON t.id = o.target_id
                GROUP BY t.id, o.filter_name
                """
            ).fetchall()
            for fr in flt_rows:
                k = _normalize_lookup_key(fr["canonical_name"] or "").lower()
                fname = (fr["filter_name"] or "").strip()
                if k and fname:
                    hours_by_target_key.setdefault(k, {})[fname] = round(float(fr["hrs"] or 0.0), 2)
            for p_row in portfolio:
                pk = _normalize_lookup_key(p_row.get("canonical_name") or "").lower()
                if pk and pk in hours_by_target_key:
                    p_row["hours_by_filter"] = hours_by_target_key[pk]
        except Exception:
            pass

        # Load explicit integration goals and per-filter goal rows per target
        goals_by_key: dict[str, dict] = {}
        try:
            from database import _normalize_lookup_key
            goal_rows = db.conn.execute(
                """
                SELECT t.id, t.canonical_name, t.total_goal_hours,
                       COALESCE(SUM(g.goal_hours), 0) AS filter_goal_sum
                FROM targets t
                LEFT JOIN target_filter_goals g ON g.target_id = t.id
                WHERE t.total_goal_hours IS NOT NULL OR g.id IS NOT NULL
                GROUP BY t.id
                """
            ).fetchall()
            filter_goals_by_tid: dict[int, list[dict]] = {}
            try:
                fg_rows = db.conn.execute(
                    """
                    SELECT target_id, filter_name, goal_hours
                    FROM target_filter_goals
                    WHERE goal_hours > 0
                    ORDER BY id ASC
                    """
                ).fetchall()
                for fgr in fg_rows:
                    filter_goals_by_tid.setdefault(int(fgr["target_id"]), []).append({
                        "filter_name": fgr["filter_name"],
                        "goal_hours": float(fgr["goal_hours"] or 0.0),
                    })
            except Exception:
                filter_goals_by_tid = {}

            for gr in goal_rows:
                key = _normalize_lookup_key(gr["canonical_name"] or "").lower()
                if not key:
                    continue
                total_g = gr["total_goal_hours"]
                flt_sum = float(gr["filter_goal_sum"] or 0.0)
                eff_goal = float(total_g) if total_g is not None else flt_sum
                if eff_goal > 0:
                    goals_by_key[key] = {
                        "total_goal_hours": eff_goal,
                        "filter_goals": filter_goals_by_tid.get(int(gr["id"]), []),
                    }
        except Exception:
            goals_by_key = {}

        weather = fetch_night_weather_forecast(date_str, lat, lon, days=1)
        night_info = get_night_summary(date_str, lat, lon)

        local_tz = datetime.now().astimezone().tzinfo or timezone.utc
        base_dt = datetime.strptime(date_str, "%Y-%m-%d").replace(hour=23, minute=30, tzinfo=local_tz)
        moon_state = _goodies_moon_state(_goodies_dt_to_jd(base_dt.astimezone(timezone.utc)))

        recommendations = build_new_moon_recommendations(
            rigs=selected_rigs,
            catalog_entries=local_entries,
            portfolio_rows=portfolio,
            night_date_str=date_str,
            lat_deg=lat,
            lon_deg=lon,
            min_alt_deg=min_alt,
            top_n_per_rig=top_n,
            max_items=max_items,
            hourly_cloud_map=weather.get("hourly_clouds") if isinstance(weather, dict) else None,
            horizon_profile=horizon_profile,
            goals_by_target_key=goals_by_key,
        )

        # Compute a compact New Moon window span around the selected date
        sel_dt = datetime.strptime(date_str, "%Y-%m-%d").date()
        win_start = (sel_dt - timedelta(days=2)).isoformat()
        win_end = (sel_dt + timedelta(days=2)).isoformat()

        return {
            "ok": True,
            "date": date_str,
            "window": {"start": win_start, "end": win_end},
            "observer": {"lat": lat, "lon": lon, "name": loc_name},
            "moon": moon_state,
            "night": {
                "astro_dusk": night_info["dark_start_utc"],
                "astro_dawn": night_info["dark_end_utc"],
                "moonrise": weather.get("night_summary", {}).get("moonrise", "N/A") if isinstance(weather, dict) else "N/A",
                "moonset": weather.get("night_summary", {}).get("moonset", "N/A") if isinstance(weather, dict) else "N/A",
                "astro_dark_hours": night_info["dark_hours"],
                "moonless_hours": night_info["dark_hours"] if moon_state["illum"] <= 12.0 else 0.0,
            },
            "weather": weather,
            "recommendations": recommendations,
        }
    finally:
        db.close()

# ==============================================================================
# GOODIES SUB-TAB 2: DB EXPLORER & MAINTENANCE
# ==============================================================================

def _goodies_list_allowed_tables(conn) -> list[str]:
    """Return user tables in SQLite (excluding internal sqlite_* tables)."""
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows]


@router.get("/api/goodies/db/summary")
def api_goodies_db_summary():
    """Return SQLite database file stats, table row counts, and PRAGMA settings."""
    import sqlite3

    db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    wal_path = Path(str(DB_PATH) + "-wal")
    shm_path = Path(str(DB_PATH) + "-shm")
    wal_size = wal_path.stat().st_size if wal_path.exists() else 0
    shm_size = shm_path.stat().st_size if shm_path.exists() else 0
    modified_ts = datetime.fromtimestamp(DB_PATH.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S") if DB_PATH.exists() else "N/A"

    db = get_db()
    try:
        tables = _goodies_list_allowed_tables(db.conn)
        table_stats = []
        total_rows = 0
        for tbl in tables:
            cnt = int(db.conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
            total_rows += cnt
            table_stats.append({"name": tbl, "rows": cnt})

        journal_mode = str(db.conn.execute("PRAGMA journal_mode").fetchone()[0])
        page_size = int(db.conn.execute("PRAGMA page_size").fetchone()[0])
        page_count = int(db.conn.execute("PRAGMA page_count").fetchone()[0])
        freelist_count = int(db.conn.execute("PRAGMA freelist_count").fetchone()[0])

        # Orphan diagnostics (read-only)
        orphan_scanned = int(
            db.conn.execute(
                "SELECT COUNT(*) FROM scanned_files WHERE session_id IS NOT NULL AND session_id NOT IN (SELECT id FROM sessions)"
            ).fetchone()[0]
        ) if "scanned_files" in tables and "sessions" in tables else 0

        empty_targets = int(
            db.conn.execute(
                "SELECT COUNT(*) FROM targets WHERE id NOT IN (SELECT DISTINCT target_id FROM sessions WHERE target_id IS NOT NULL)"
            ).fetchone()[0]
        ) if "targets" in tables and "sessions" in tables else 0

        return {
            "ok": True,
            "db_path": str(DB_PATH),
            "db_size_bytes": db_size,
            "wal_size_bytes": wal_size + shm_size,
            "modified_at": modified_ts,
            "sqlite_version": sqlite3.sqlite_version,
            "journal_mode": journal_mode,
            "page_size": page_size,
            "page_count": page_count,
            "freelist_count": freelist_count,
            "total_rows": total_rows,
            "tables": table_stats,
            "orphans": {
                "scanned_files": orphan_scanned,
                "empty_targets": empty_targets,
            },
        }
    finally:
        db.close()


@router.get("/api/goodies/db/table")
def api_goodies_db_table(
    table: str = Query(...),
    search: str = Query(default=""),
    sort_col: str = Query(default=""),
    sort_dir: str = Query(default="asc"),
    limit: int = Query(default=100, ge=10, le=500),
    offset: int = Query(default=0, ge=0),
):
    """Read-only paginated table browser with optional full-row text search."""
    db = get_db()
    try:
        allowed = _goodies_list_allowed_tables(db.conn)
        if table not in allowed:
            raise HTTPException(status_code=400, detail=f"Invalid table name: {table}")

        pragma_rows = db.conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        columns = [
            {
                "name": str(r[1]),
                "type": str(r[2] or "TEXT"),
                "pk": bool(r[5]),
            }
            for r in pragma_rows
        ]
        col_names = [c["name"] for c in columns]

        # Build safe ORDER BY clause validated against actual table columns
        order_sql = ""
        if sort_col and sort_col in col_names:
            direction = "DESC" if sort_dir.strip().lower() == "desc" else "ASC"
            order_sql = f' ORDER BY "{sort_col}" {direction}'

        q = search.strip()
        if q and col_names:
            like_clause = " OR ".join([f'CAST("{c}" AS TEXT) LIKE ?' for c in col_names])
            params = [f"%{q}%"] * len(col_names)
            total = int(
                db.conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE {like_clause}', params).fetchone()[0]
            )
            cursor = db.conn.execute(
                f'SELECT * FROM "{table}" WHERE {like_clause}{order_sql} LIMIT ? OFFSET ?',
                (*params, limit, offset),
            )
        else:
            total = int(db.conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
            cursor = db.conn.execute(
                f'SELECT * FROM "{table}"{order_sql} LIMIT ? OFFSET ?',
                (limit, offset),
            )

        rows = []
        for row in cursor.fetchall():
            rows.append([row[i] for i in range(len(col_names))])

        return {
            "ok": True,
            "table": table,
            "columns": columns,
            "total": total,
            "limit": limit,
            "offset": offset,
            "rows": rows,
        }
    finally:
        db.close()


@router.post("/api/goodies/db/maintenance")
def api_goodies_db_maintenance(body: dict):
    """Run SQLite maintenance tasks: integrity_check, vacuum, backup, or cleanup_orphans."""
    import sqlite3

    body = body or {}
    action = str(body.get("action") or "").strip()

    if action == "integrity_check":
        db = get_db()
        try:
            res = [str(r[0]) for r in db.conn.execute("PRAGMA integrity_check").fetchall()]
            is_ok = len(res) == 1 and res[0].lower() == "ok"
            return {"ok": True, "passed": is_ok, "messages": res}
        finally:
            db.close()

    if action == "vacuum":
        before_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        db = get_db()
        try:
            db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.conn.execute("VACUUM")
            db.conn.execute("ANALYZE")
        finally:
            db.close()
        after_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        saved_kb = round(max(0, before_bytes - after_bytes) / 1024.0, 1)
        return {
            "ok": True,
            "before_bytes": before_bytes,
            "after_bytes": after_bytes,
            "saved_kb": saved_kb,
        }

    if action == "backup":
        if not webview.windows:
            return {"ok": False, "error": "Desktop window not initialized."}

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"astro_logbook_backup_{ts}.db"
        save_dialog = (
            webview.FileDialog.SAVE
            if hasattr(webview, "FileDialog")
            else webview.SAVE_DIALOG
        )
        selected = webview.windows[0].create_file_dialog(
            save_dialog,
            save_filename=default_name,
            file_types=("SQLite Database (*.db)", "All Files (*.*)"),
        )
        if not selected:
            return {"ok": False, "cancelled": True}

        out_path = Path(selected if isinstance(selected, str) else selected[0])
        if out_path.suffix.lower() != ".db":
            out_path = out_path.with_suffix(".db")

        src_db = get_db()
        try:
            with sqlite3.connect(str(out_path)) as dst_conn:
                src_db.conn.backup(dst_conn)
        finally:
            src_db.close()

        log.info("Database backup created at: %s", out_path)
        return {"ok": True, "path": str(out_path)}

    if action == "cleanup_orphans":
        db = get_db()
        try:
            tables = _goodies_list_allowed_tables(db.conn)
            del_scanned = 0
            del_targets = 0
            if "scanned_files" in tables and "sessions" in tables:
                cur = db.conn.execute(
                    "DELETE FROM scanned_files WHERE session_id IS NOT NULL AND session_id NOT IN (SELECT id FROM sessions)"
                )
                del_scanned = cur.rowcount or 0
            if "targets" in tables and "sessions" in tables:
                cur2 = db.conn.execute(
                    "DELETE FROM targets WHERE id NOT IN (SELECT DISTINCT target_id FROM sessions WHERE target_id IS NOT NULL)"
                )
                del_targets = cur2.rowcount or 0
            db.conn.commit()
            return {
                "ok": True,
                "deleted_scanned_files": del_scanned,
                "deleted_empty_targets": del_targets,
            }
        finally:
            db.close()

    raise HTTPException(status_code=400, detail=f"Unknown maintenance action: {action}")

# ==============================================================================
# GOODIES SUB-TAB 3: PORTFOLIO ANALYTICS & ALL-SKY MAP
# ==============================================================================

def _goodies_filter_color(filter_name: str) -> str:
    """Return a consistent hex color for an astronomical filter channel."""
    fn = (filter_name or "").strip().lower()
    if any(k in fn for k in ("ha", "h-alpha", "halpha", "sii", "s2", "sulfur")):
        return "#f43f5e"  # rose-500
    if any(k in fn for k in ("oiii", "o3", "oxygen")):
        return "#06b6d4"  # cyan-500
    if any(k in fn for k in ("ultimate", "extreme", "enhance", "dual", "duo", "alp-t")):
        return "#a855f7"  # purple-500
    if fn in ("r", "red"):
        return "#ef4444"
    if fn in ("g", "green"):
        return "#22c55e"
    if fn in ("b", "blue"):
        return "#3b82f6"
    if fn in ("l", "lum", "luminance", "uv/ir", "uvir", "no filter", ""):
        return "#f59e0b"  # amber-500
    return "#38bdf8"      # sky-400


@router.get("/api/goodies/portfolio-stats")
def api_goodies_portfolio_stats(year: str = Query(default="ALL")):
    """Compute comprehensive portfolio analytics (KPIs, filters, DSO types, monthly trend, top targets, sky coords)."""
    db = get_db()
    try:
        year_clean = (year or "ALL").strip().upper()
        where_clauses = ["UPPER(COALESCE(s.source_type, 'FITS')) != 'PLANNED'"]
        params: list = []
        if year_clean != "ALL" and year_clean.isdigit():
            where_clauses.append("SUBSTR(s.session_date, 1, 4) = ?")
            params.append(year_clean)
        where_sql = " AND ".join(where_clauses)

        # Available distinct years for filter selector
        year_rows = db.conn.execute(
            """
            SELECT DISTINCT SUBSTR(session_date, 1, 4) AS yr
            FROM sessions
            WHERE UPPER(COALESCE(source_type, 'FITS')) != 'PLANNED'
              AND LENGTH(session_date) >= 4
            ORDER BY yr DESC
            """
        ).fetchall()
        available_years = [str(r[0]) for r in year_rows if r[0] and str(r[0]).isdigit()]

        # Core KPI totals
        kpi_row = db.conn.execute(
            f"""
            SELECT
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS total_hours,
                COALESCE(SUM(s.frame_count), 0) AS total_frames,
                COUNT(DISTINCT s.target_id) AS imaged_targets,
                COUNT(DISTINCT s.session_date) AS imaging_nights,
                COUNT(s.id) AS total_sessions
            FROM sessions s
            WHERE {where_sql}
            """,
            params,
        ).fetchone()

        total_hours = round(float(kpi_row["total_hours"] or 0.0), 2)
        total_frames = int(kpi_row["total_frames"] or 0)
        imaged_targets = int(kpi_row["imaged_targets"] or 0)
        imaging_nights = int(kpi_row["imaging_nights"] or 0)
        total_sessions = int(kpi_row["total_sessions"] or 0)

        arch_row = db.conn.execute(
            f"""
            SELECT
                COUNT(s.id) AS arch_cnt,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS arch_hrs
            FROM sessions s
            WHERE {where_sql} AND UPPER(COALESCE(s.source_type, '')) = 'ARCHIVED'
            """,
            params,
        ).fetchone()
        archived_sessions = int(arch_row["arch_cnt"] or 0)
        archived_hours = round(float(arch_row["arch_hrs"] or 0.0), 2)

        # Longest single night
        best_night_row = db.conn.execute(
            f"""
            SELECT s.session_date, COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs
            FROM sessions s
            WHERE {where_sql}
            GROUP BY s.session_date
            ORDER BY hrs DESC
            LIMIT 1
            """,
            params,
        ).fetchone()
        longest_night = {
            "date": str(best_night_row["session_date"]) if best_night_row else "N/A",
            "hours": round(float(best_night_row["hrs"] or 0.0), 2) if best_night_row else 0.0,
        }

        # Filter breakdown
        flt_rows = db.conn.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(s.filter_name), ''), 'No Filter') AS fname,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs,
                COALESCE(SUM(s.frame_count), 0) AS frames
            FROM sessions s
            WHERE {where_sql}
            GROUP BY LOWER(COALESCE(NULLIF(TRIM(s.filter_name), ''), 'No Filter'))
            ORDER BY hrs DESC
            """,
            params,
        ).fetchall()
        filters_breakdown = []
        for r in flt_rows:
            hrs = round(float(r["hrs"] or 0.0), 2)
            pct = round((hrs / total_hours) * 100.0, 1) if total_hours > 0 else 0.0
            filters_breakdown.append({
                "name": str(r["fname"]),
                "hours": hrs,
                "frames": int(r["frames"] or 0),
                "pct": pct,
                "color": _goodies_filter_color(str(r["fname"])),
            })

        # Object type breakdown
        type_rows = db.conn.execute(
            f"""
            SELECT
                COALESCE(NULLIF(TRIM(t.target_type), ''), 'Unknown') AS ttype,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs,
                COUNT(DISTINCT t.id) AS target_cnt
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            WHERE {where_sql}
            GROUP BY COALESCE(NULLIF(TRIM(t.target_type), ''), 'Unknown')
            ORDER BY hrs DESC
            """,
            params,
        ).fetchall()
        types_breakdown = []
        for r in type_rows:
            hrs = round(float(r["hrs"] or 0.0), 2)
            pct = round((hrs / total_hours) * 100.0, 1) if total_hours > 0 else 0.0
            types_breakdown.append({
                "type": str(r["ttype"]),
                "hours": hrs,
                "targets": int(r["target_cnt"] or 0),
                "pct": pct,
            })

        # Monthly integration trend (YYYY-MM)
        month_rows = db.conn.execute(
            f"""
            SELECT
                SUBSTR(s.session_date, 1, 7) AS ym,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs,
                COUNT(DISTINCT s.session_date) AS nights
            FROM sessions s
            WHERE {where_sql} AND LENGTH(s.session_date) >= 7
            GROUP BY ym
            ORDER BY ym ASC
            """,
            params,
        ).fetchall()
        monthly_trend = [
            {
                "ym": str(r["ym"]),
                "hours": round(float(r["hrs"] or 0.0), 2),
                "nights": int(r["nights"] or 0),
            }
            for r in month_rows
        ]

        # Rig usage breakdown
        rig_rows = db.conn.execute(
            f"""
            SELECT
                COALESCE(r.name, 'Unassigned Rig') AS rname,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs,
                COUNT(s.id) AS sess_cnt
            FROM sessions s
            LEFT JOIN rigs r ON r.id = s.rig_id
            WHERE {where_sql}
            GROUP BY rname
            ORDER BY hrs DESC
            """,
            params,
        ).fetchall()
        rigs_breakdown = [
            {
                "name": str(r["rname"]),
                "hours": round(float(r["hrs"] or 0.0), 2),
                "sessions": int(r["sess_cnt"] or 0),
                "pct": round((float(r["hrs"] or 0.0) / total_hours) * 100.0, 1) if total_hours > 0 else 0.0,
            }
            for r in rig_rows
        ]

        # Top 10 targets by integration hours
        top_rows = db.conn.execute(
            f"""
            SELECT
                t.id,
                t.canonical_name,
                COALESCE(t.common_name, '') AS common_name,
                COALESCE(t.target_type, 'Unknown') AS target_type,
                COALESCE(t.status, 'In Progress') AS status,
                COALESCE(SUM(s.total_integration_sec), 0) / 3600.0 AS hrs,
                COALESCE(SUM(s.frame_count), 0) AS frames,
                COUNT(DISTINCT s.session_date) AS nights
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            WHERE {where_sql}
            GROUP BY t.id
            ORDER BY hrs DESC
            LIMIT 10
            """,
            params,
        ).fetchall()
        top_targets = [
            {
                "id": int(r["id"]),
                "name": str(r["canonical_name"]),
                "common_name": str(r["common_name"]),
                "type": str(r["target_type"]),
                "status": str(r["status"]),
                "hours": round(float(r["hrs"] or 0.0), 2),
                "frames": int(r["frames"] or 0),
                "nights": int(r["nights"] or 0),
            }
            for r in top_rows
        ]

        # All portfolio targets with valid RA/DEC for the All-Sky Map
        sky_rows = db.conn.execute(
            """
            SELECT
                t.id,
                t.canonical_name,
                COALESCE(t.common_name, '') AS common_name,
                COALESCE(t.target_type, 'Unknown') AS target_type,
                COALESCE(t.status, 'In Progress') AS status,
                t.ra_deg,
                t.dec_deg,
                COALESCE(SUM(CASE WHEN UPPER(COALESCE(s.source_type, 'FITS')) != 'PLANNED' THEN s.total_integration_sec ELSE 0 END), 0) / 3600.0 AS hrs,
                MAX(CASE WHEN UPPER(COALESCE(s.source_type, '')) = 'ARCHIVED' THEN 1 ELSE 0 END) AS has_archived
            FROM targets t
            LEFT JOIN sessions s ON s.target_id = t.id
            WHERE t.ra_deg IS NOT NULL AND t.dec_deg IS NOT NULL
            GROUP BY t.id
            ORDER BY hrs DESC
            """
        ).fetchall()
        sky_targets = [
            {
                "id": int(r["id"]),
                "name": str(r["canonical_name"]),
                "common_name": str(r["common_name"]),
                "type": str(r["target_type"]),
                "status": str(r["status"]),
                "ra_deg": round(float(r["ra_deg"]), 4),
                "dec_deg": round(float(r["dec_deg"]), 4),
                "hours": round(float(r["hrs"] or 0.0), 2),
                "has_archived": bool(r["has_archived"]),
            }
            for r in sky_rows
        ]

        return {
            "ok": True,
            "year": year_clean,
            "available_years": available_years,
            "kpis": {
                "total_hours": total_hours,
                "total_frames": total_frames,
                "imaged_targets": imaged_targets,
                "imaging_nights": imaging_nights,
                "total_sessions": total_sessions,
                "avg_hours_per_night": round(total_hours / imaging_nights, 2) if imaging_nights > 0 else 0.0,
                "longest_night": longest_night,
                "archived_sessions": archived_sessions,
                "archived_hours": archived_hours,
            },
            "filters": filters_breakdown,
            "types": types_breakdown,
            "rigs": rigs_breakdown,
            "monthly": monthly_trend,
            "top_targets": top_targets,
            "sky_targets": sky_targets,
            "calib_summary": _compute_calib_kpi_summary(db),
        }
    finally:
        db.close()

# ==============================================================================
# GOODIES SUB-TAB 5: ANNUAL ASTRONOMICAL EVENTS & METEOR SHOWERS
# ==============================================================================

_METEOR_SHOWERS_CATALOG = [
    {
        "name": "Quadrantids",
        "month": 1,
        "day": 3,
        "active": "Dec 28 – Jan 12",
        "zhr": 110,
        "radiant": "Boötes (RA 15h 20m, Dec +49°)",
        "velocity_kms": 41,
        "parent": "2003 EH1 (Asteroid)",
        "notes": "Sharp peak lasting ~6 hours; best after midnight from Northern Hemisphere.",
    },
    {
        "name": "Lyrids",
        "month": 4,
        "day": 22,
        "active": "Apr 14 – Apr 30",
        "zhr": 18,
        "radiant": "Lyra (RA 18h 04m, Dec +34°)",
        "velocity_kms": 49,
        "parent": "C/1861 G1 (Thatcher)",
        "notes": "Known for occasional bright fireballs and persistent ionized trails.",
    },
    {
        "name": "Eta Aquariids",
        "month": 5,
        "day": 6,
        "active": "Apr 19 – May 28",
        "zhr": 50,
        "radiant": "Aquarius (RA 22h 32m, Dec -01°)",
        "velocity_kms": 66,
        "parent": "1P/Halley",
        "notes": "Very fast meteors; low radiant before dawn at mid-northern latitudes.",
    },
    {
        "name": "Southern Delta Aquariids",
        "month": 7,
        "day": 30,
        "active": "Jul 12 – Aug 23",
        "zhr": 25,
        "radiant": "Aquarius (RA 22h 40m, Dec -16°)",
        "velocity_kms": 41,
        "parent": "96P/Machholz",
        "notes": "Steady faint-to-medium meteors overlapping early Perseids.",
    },
    {
        "name": "Perseids",
        "month": 8,
        "day": 12,
        "active": "Jul 17 – Aug 24",
        "zhr": 100,
        "radiant": "Perseus (RA 03h 12m, Dec +58°)",
        "velocity_kms": 59,
        "parent": "109P/Swift-Tuttle",
        "notes": "Premier summer meteor shower; warm nights and frequent bright fireballs.",
    },
    {
        "name": "Draconids",
        "month": 10,
        "day": 8,
        "active": "Oct 6 – Oct 10",
        "zhr": 10,
        "radiant": "Draco (RA 17h 28m, Dec +54°)",
        "velocity_kms": 20,
        "parent": "21P/Giacobini-Zinner",
        "notes": "Best observed in the evening hours; slow-moving meteors.",
    },
    {
        "name": "Orionids",
        "month": 10,
        "day": 21,
        "active": "Oct 2 – Nov 7",
        "zhr": 20,
        "radiant": "Orion (RA 06h 20m, Dec +16°)",
        "velocity_kms": 66,
        "parent": "1P/Halley",
        "notes": "Second annual shower from Halley's Comet; broad multi-night plateau.",
    },
    {
        "name": "Southern Taurids",
        "month": 11,
        "day": 5,
        "active": "Sep 10 – Nov 20",
        "zhr": 5,
        "radiant": "Taurus (RA 03h 28m, Dec +15°)",
        "velocity_kms": 27,
        "parent": "2P/Encke",
        "notes": "Low rate but famous for slow, brilliant Halloween/November fireballs.",
    },
    {
        "name": "Northern Taurids",
        "month": 11,
        "day": 12,
        "active": "Oct 20 – Dec 10",
        "zhr": 5,
        "radiant": "Taurus (RA 03h 52m, Dec +22°)",
        "velocity_kms": 29,
        "parent": "2P/Encke",
        "notes": "Combines with Southern Taurids for fireball-rich widefield captures.",
    },
    {
        "name": "Leonids",
        "month": 11,
        "day": 17,
        "active": "Nov 6 – Nov 30",
        "zhr": 15,
        "radiant": "Leo (RA 10h 08m, Dec +22°)",
        "velocity_kms": 71,
        "parent": "55P/Tempel-Tuttle",
        "notes": "Fastest major meteor shower (71 km/s); best after midnight.",
    },
    {
        "name": "Geminids",
        "month": 12,
        "day": 14,
        "active": "Dec 4 – Dec 20",
        "zhr": 150,
        "radiant": "Gemini (RA 07h 28m, Dec +33°)",
        "velocity_kms": 35,
        "parent": "3200 Phaethon",
        "notes": "Strongest reliable annual shower; active all night from dusk to dawn.",
    },
    {
        "name": "Ursids",
        "month": 12,
        "day": 22,
        "active": "Dec 17 – Dec 26",
        "zhr": 10,
        "radiant": "Ursa Minor (RA 14h 28m, Dec +76°)",
        "velocity_kms": 33,
        "parent": "8P/Tuttle",
        "notes": "Circumpolar radiant near Polaris; coincides with winter solstice.",
    },
]


def _goodies_solstice_equinox_events(year: int) -> list[dict]:
    """Compute approximate local dates/times for Equinoxes and Solstices (Meeus Ch. 27)."""
    Y = (year - 2000.0) / 1000.0
    jde_bases = [
        ("Vernal Equinox (Spring)", 2451623.80984 + 365242.37404 * Y + 0.05169 * Y**2 - 0.00411 * Y**3),
        ("Summer Solstice", 2451716.56767 + 365241.62603 * Y + 0.00325 * Y**2 + 0.00888 * Y**3),
        ("Autumnal Equinox", 2451810.21715 + 365242.01767 * Y - 0.11575 * Y**2 + 0.00337 * Y**3),
        ("Winter Solstice", 2451900.05952 + 365242.74049 * Y - 0.06223 * Y**2 - 0.00823 * Y**3),
    ]
    terms = [
        (485, 324.96, 1934.136), (203, 337.23, 32964.467), (199, 342.08, 20.186),
        (182, 27.85, 445267.112), (156, 73.14, 45036.886), (136, 171.52, 22518.443),
        (77, 222.54, 65928.934), (74, 296.72, 3034.906), (70, 243.58, 9037.513),
        (58, 119.81, 33718.147), (52, 297.17, 150.678), (50, 21.02, 2281.226),
    ]

    local_tz = datetime.now().astimezone().tzinfo or timezone.utc

    out = []
    for title, jde0 in jde_bases:
        T = (jde0 - 2451545.0) / 36525.0
        W = 35999.373 * T - 2.47
        dL = 1.0 + 0.0334 * math.cos(math.radians(W)) + 0.0007 * math.cos(math.radians(2 * W))
        S = sum(A * math.cos(math.radians(B + C * T)) for A, B, C in terms)
        jde = jde0 + (0.00001 * S) / dL
        unix_ts = (jde - 2440587.5) * 86400.0
        dt_local = datetime.fromtimestamp(unix_ts, tz=timezone.utc).astimezone(local_tz)
        tz_abbr = dt_local.tzname() or "Local"
        out.append({
            "category": "season",
            "title": title,
            "date": dt_local.strftime("%Y-%m-%d"),
            "time_utc": dt_local.strftime(f"%H:%M {tz_abbr}"),
            "subtitle": "Astronomical Season Marker (Local Time)",
            "notes": (
                "Longest astronomical night of the year — peak deep-sky season."
                if "Winter" in title
                else ("Shortest astronomical night at mid-northern latitudes." if "Summer" in title else "Equal day and night (~12h); prime galaxy & Milky Way transition.")
            ),
        })
    return out


def _goodies_lunar_extremes(year: int) -> list[dict]:
    """Detect Supermoons (Full Moons near lunar perigee) and New Moon Dark-Sky weekends."""
    import math
    from datetime import timezone

    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo or timezone.utc
    start_dt = datetime(year, 1, 1, 23, 30, 0, tzinfo=tz)

    events = []
    prev_illum = None
    prev2_illum = None
    prev_date = None
    prev_jd = None

    for day_offset in range(367):
        cur_dt = start_dt + timedelta(days=day_offset)
        if cur_dt.year > year + 1:
            break
        jd = _goodies_dt_to_jd(cur_dt.astimezone(timezone.utc))
        st = _goodies_moon_state(jd)
        illum = st["illum"]

        if prev_illum is not None and prev2_illum is not None and prev_date and prev_date.startswith(f"{year:04d}-"):
            # Local maximum in illumination -> Full Moon
            if prev_illum >= prev2_illum and prev_illum > illum and prev_illum >= 98.0:
                T = (prev_jd - 2451545.0) / 36525.0
                # Moon mean anomaly Mp (0 deg = perigee, 180 deg = apogee)
                Mp = (134.9633964 + 477198.8675055 * T) % 360.0
                dist_from_perigee = min(Mp, 360.0 - Mp)
                if dist_from_perigee <= 32.0:
                    events.append({
                        "category": "lunar",
                        "title": "Supermoon (Full Moon at Perigee)",
                        "date": prev_date,
                        "time_utc": "All Night",
                        "subtitle": f"Illumination {prev_illum:.1f}% • Perigee proximity",
                        "notes": "Up to ~14% larger apparent diameter and ~30% brighter than an apogee Full Moon.",
                    })
                elif dist_from_perigee >= 152.0:
                    events.append({
                        "category": "lunar",
                        "title": "Micromoon (Full Moon at Apogee)",
                        "date": prev_date,
                        "time_utc": "All Night",
                        "subtitle": f"Illumination {prev_illum:.1f}% • Apogee proximity",
                        "notes": "Full Moon near farthest orbital point from Earth.",
                    })

        prev2_illum = prev_illum
        prev_illum = illum
        prev_date = cur_dt.strftime("%Y-%m-%d")
        prev_jd = jd

    return events


@router.get("/api/goodies/events")
def api_goodies_events(year: int = Query(default=2026, ge=1990, le=2100)):
    """Return annual meteor showers, equinoxes/solstices, and notable lunar events with Moon conditions."""
    from datetime import timezone

    lat, lon, loc_name = _goodies_get_observer()
    local_now = datetime.now().astimezone()
    tz = local_now.tzinfo or timezone.utc

    items = []

    # 1. Meteor showers with Moon illumination on peak night
    for sh in _METEOR_SHOWERS_CATALOG:
        dt_local = datetime(year, sh["month"], sh["day"], 23, 59, 0, tzinfo=tz)
        jd = _goodies_dt_to_jd(dt_local.astimezone(timezone.utc))
        mst = _goodies_moon_state(jd)
        illum = mst["illum"]
        if illum <= 20.0:
            moon_rating = "Favorable Dark Sky"
            rating_tone = "emerald"
        elif illum <= 55.0:
            moon_rating = "Partial Moon Interference"
            rating_tone = "amber"
        else:
            moon_rating = "Bright Moon Interference"
            rating_tone = "rose"

        items.append({
            "category": "meteor",
            "title": f"{sh['name']} Meteor Shower",
            "date": f"{year:04d}-{sh['month']:02d}-{sh['day']:02d}",
            "time_utc": f"ZHR ~{sh['zhr']}/hr",
            "subtitle": f"Active: {sh['active']} • Radiant: {sh['radiant']}",
            "zhr": sh["zhr"],
            "velocity_kms": sh["velocity_kms"],
            "parent": sh["parent"],
            "moon_illum": illum,
            "moon_phase": mst["phase_name"],
            "moon_rating": moon_rating,
            "rating_tone": rating_tone,
            "notes": sh["notes"],
        })

    # 2. Seasons (Equinoxes & Solstices)
    for ev in _goodies_solstice_equinox_events(year):
        dt_local = datetime.strptime(ev["date"], "%Y-%m-%d").replace(hour=23, minute=59, tzinfo=tz)
        mst = _goodies_moon_state(_goodies_dt_to_jd(dt_local.astimezone(timezone.utc)))
        ev["moon_illum"] = mst["illum"]
        ev["moon_phase"] = mst["phase_name"]
        ev["moon_rating"] = f"Moon {mst['illum']:.0f}%"
        ev["rating_tone"] = "sky"
        items.append(ev)

    # 3. Supermoons / Micromoons
    for lev in _goodies_lunar_extremes(year):
        lev["moon_illum"] = 99.5
        lev["moon_phase"] = "Full Moon"
        lev["moon_rating"] = "Full Moon"
        lev["rating_tone"] = "amber"
        items.append(lev)

    items.sort(key=lambda x: x["date"])

    return {
        "ok": True,
        "year": year,
        "observer": {"lat": lat, "lon": lon, "name": loc_name},
        "events": items,
    }

# ==============================================================================
# GOODIES SUB-TAB 6: MOSAIC FRAMING & N.I.N.A. EXPORT
# ==============================================================================

@router.post("/api/goodies/mosaic/export-nina")
def api_goodies_mosaic_export_nina(body: dict):
    """Export computed multi-panel mosaic coordinates to a N.I.N.A. Advanced Sequencer JSON file."""
    body = body or {}
    target_name = str(body.get("target_name") or "Mosaic_Target").strip()
    panels = body.get("panels") or []
    rotation = float(body.get("rotation_deg") or 0.0)

    if not panels:
        return {"ok": False, "error": "No mosaic panels provided."}

    if not webview.windows:
        return {"ok": False, "error": "Desktop window not initialized."}

    safe_slug = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in target_name).strip("_") or "Mosaic"
    default_name = f"NINA_Mosaic_{safe_slug}_{len(panels)}panels.json"

    save_dialog = (
        webview.FileDialog.SAVE
        if hasattr(webview, "FileDialog")
        else webview.SAVE_DIALOG
    )
    selected = webview.windows[0].create_file_dialog(
        save_dialog,
        save_filename=default_name,
        file_types=("N.I.N.A. Sequence (*.json)", "All Files (*.*)"),
    )
    if not selected:
        return {"ok": False, "cancelled": True}

    out_path = Path(selected if isinstance(selected, str) else selected[0])
    if out_path.suffix.lower() != ".json":
        out_path = out_path.with_suffix(".json")

    nina_targets = []
    for p in panels:
        ra_deg = float(p.get("ra_deg") or 0.0)
        dec_deg = float(p.get("dec_deg") or 0.0)
        ra_hours_total = (ra_deg % 360.0) / 15.0
        ra_h = int(ra_hours_total)
        ra_m = int((ra_hours_total - ra_h) * 60.0)
        ra_s = round(((ra_hours_total - ra_h) * 60.0 - ra_m) * 60.0, 2)

        dec_sign = -1 if dec_deg < 0 else 1
        dec_abs = abs(dec_deg)
        dec_d = int(dec_abs)
        dec_m = int((dec_abs - dec_d) * 60.0)
        dec_s = round(((dec_abs - dec_d) * 60.0 - dec_m) * 60.0, 2)

        nina_targets.append({
            "Name": f"{target_name} - {p.get('label', 'Panel')}",
            "Coordinates": {
                "RAHours": ra_h,
                "RAMinutes": ra_m,
                "RASeconds": ra_s,
                "NegativeDec": dec_sign < 0,
                "DecDegrees": dec_d,
                "DecMinutes": dec_m,
                "DecSeconds": dec_s,
                "Epoch": "J2000",
            },
            "Rotation": round(rotation, 1),
            "RADegrees": round(ra_deg, 6),
            "DecDegreesDecimal": round(dec_deg, 6),
        })

    nina_payload = {
        "Generator": "AstroLogbook Mosaic Framing Planner",
        "TargetBaseName": target_name,
        "PanelCount": len(nina_targets),
        "RotationDeg": round(rotation, 1),
        "Targets": nina_targets,
    }

    out_path.write_text(json.dumps(nina_payload, indent=2), encoding="utf-8")
    return {"ok": True, "path": str(out_path)}

# =============================================================================
# FITS DEDUPE & ORGANIZER ENDPOINTS (UNIFIED DB)
# =============================================================================
@router.get("/api/dedupe/status")
def api_dedupe_status():
    return {
        "config": dedupe_engine.config,
        "scan": dedupe_engine.scan_state,
        "quarantine": dedupe_engine.get_quarantine_summary(),
    }


@router.post("/api/dedupe/config")
def api_dedupe_save_config(body: dict):
    cfg = dedupe_engine.save_config(body or {})
    return {"ok": True, "config": cfg}


@router.post("/api/dedupe/scan/start")
def api_dedupe_scan_start(body: dict):
    body = body or {}
    mode = str(body.get("mode") or "folder").strip()
    folder = str(body.get("folder") or "").strip()
    force_rescan = bool(body.get("force_rescan", False))
    return dedupe_engine.start_scan(folder_str=folder, mode=mode, force_rescan=force_rescan)


@router.post("/api/dedupe/scan/stop")
def api_dedupe_scan_stop():
    return dedupe_engine.stop_scan()


@router.post("/api/dedupe/query")
def api_dedupe_query(body: dict):
    return dedupe_engine.query_items(body or {})


@router.post("/api/dedupe/make-original")
def api_dedupe_make_original(body: dict):
    return dedupe_engine.make_original(
        str(body.get("group_key") or ""),
        int(body.get("frame_id") or 0),
    )


@router.post("/api/dedupe/revert-group")
def api_dedupe_revert_group(body: dict):
    return dedupe_engine.revert_group(str(body.get("group_key") or ""))


@router.post("/api/dedupe/revert-all")
def api_dedupe_revert_all():
    return dedupe_engine.revert_all()


@router.post("/api/dedupe/unique/mark")
def api_dedupe_unique_mark(body: dict):
    paths = (body or {}).get("paths") or []
    return dedupe_engine.mark_unique(paths)


@router.post("/api/dedupe/unique/unmark")
def api_dedupe_unique_unmark(body: dict):
    paths = (body or {}).get("paths") or []
    return dedupe_engine.unmark_unique(paths)


@router.post("/api/dedupe/unique/clear")
def api_dedupe_unique_clear():
    return dedupe_engine.clear_unique_overrides()


@router.post("/api/dedupe/quarantine")
def api_dedupe_quarantine(body: dict):
    return dedupe_engine.move_to_quarantine(
        paths=body.get("paths"),
        all_duplicates_filters=body.get("all_duplicates_filters"),
    )


@router.post("/api/dedupe/delete")
def api_dedupe_delete(body: dict):
    return dedupe_engine.delete_permanent(
        paths=body.get("paths"),
        all_duplicates_filters=body.get("all_duplicates_filters"),
    )


@router.get("/api/dedupe/log")
def api_dedupe_get_log():
    return {"content": dedupe_engine.read_log(), "path": str(dedupe_engine.log_path)}

@router.post("/api/dedupe/export-csv")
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


@router.get("/api/dedupe/quarantine/list")
def api_dedupe_quarantine_list(sync: bool = True):
    return dedupe_engine.list_quarantine_items(sync_disk=sync)


@router.get("/api/dedupe/quarantine/folder-files")
def api_dedupe_quarantine_folder_files(item_id: int):
    return dedupe_engine.get_quarantine_folder_files(item_id)


@router.post("/api/dedupe/quarantine/restore")
def api_dedupe_quarantine_restore(body: dict):
    body = body or {}
    return dedupe_engine.restore_quarantine_items(body.get("item_ids") or [])


@router.post("/api/dedupe/quarantine/delete")
def api_dedupe_quarantine_delete(body: dict):
    body = body or {}
    return dedupe_engine.delete_quarantine_items(body.get("item_ids") or [])

# =============================================================================
# CALIBRATION LIBRARIES (v1.3.0)
# =============================================================================
class CalibDirsReq(BaseModel):
    library_dirs: list[str]

def _compute_calib_age_status(date_str: str | None) -> tuple[int | None, str]:
    """
    Returns (age_days, status) where status is:
    - 'green'   (< 90 days / < 3 months)
    - 'yellow'  (90 - 180 days / 3 - 6 months)
    - 'red'     (> 180 days / > 6 months)
    - 'unknown' (missing/invalid date)
    """
    if not date_str:
        return None, "unknown"
    try:
        dt = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
        age_days = (datetime.now().date() - dt).days
        if age_days < 0:
            age_days = 0
        if age_days < 90:
            return age_days, "green"
        if age_days <= 180:
            return age_days, "yellow"
        return age_days, "red"
    except Exception:
        return None, "unknown"


@router.get("/api/calib-libraries")
def api_get_calib_libraries():
    db = get_db()
    try:
        rows = db.get_calib_libraries()
        items = []
        for r in rows:
            age_days, age_status = _compute_calib_age_status(r.get("newest_date"))
            r["age_days"] = age_days
            r["age_status"] = age_status
            items.append(r)

        # Group by calibration signature tuple to detect duplicates
        sig_groups: dict[tuple, list[dict]] = {}
        for r in items:
            raw_temp = r.get("sensor_temp")
            norm_temp = round(float(raw_temp), 0) if raw_temp is not None else None
            sig = (
                r["frame_type"],
                (r.get("camera_name") or "").strip().lower(),
                (r.get("filter_name") or "").strip().lower(),
                r.get("exposure_sec"),
                r.get("gain"),
                r.get("offset"),
                norm_temp,
                int(r.get("binning") or 1),
            )
            sig_groups.setdefault(sig, []).append(r)

        # Mark the newest set in each tuple as latest (original), older ones as duplicates
        for members in sig_groups.values():
            members.sort(key=lambda x: (x.get("newest_date") or "", x.get("id") or 0), reverse=True)
            dup_count = len(members)
            for idx, m in enumerate(members):
                m["is_latest"] = (idx == 0)
                m["is_duplicate"] = (idx > 0)
                m["dup_count"] = dup_count
                m["latest_date"] = members[0].get("newest_date") or ""
                m["latest_folder"] = members[0].get("folder_path") or ""

        dedupe_cfg = (config_mgr.data.get("dedupe") or {}) if config_mgr else {}
        library_dirs = list(dedupe_cfg.get("library_dirs") or [])
        return {
            "ok": True,
            "library_dirs": library_dirs,
            "items": items,
            "count": len(items),
        }
    finally:
        db.close()


@router.put("/api/calib-libraries/dirs")
def api_update_calib_library_dirs(req: CalibDirsReq):
    cleaned = []
    seen = set()
    for d in req.library_dirs or []:
        p = str(d or "").strip()
        if p and os.path.normcase(os.path.normpath(p)) not in seen:
            seen.add(os.path.normcase(os.path.normpath(p)))
            cleaned.append(os.path.normpath(p))

    dedupe_cfg = dict(config_mgr.data.get("dedupe") or {})
    dedupe_cfg["library_dirs"] = cleaned
    config_mgr.save({"dedupe": dedupe_cfg})

    if dedupe_engine is not None:
        dedupe_engine.save_config({"library_dirs": cleaned})

    return {"ok": True, "library_dirs": cleaned}

@router.post("/api/calib-libraries/scan")
def api_scan_calib_libraries():
    dedupe_cfg = (config_mgr.data.get("dedupe") or {}) if config_mgr else {}
    library_dirs = list(dedupe_cfg.get("library_dirs") or [])
    if not library_dirs:
        return {
            "ok": False,
            "error": "No library_dirs configured in config.json (dedupe.library_dirs).",
        }

    db = get_db()
    try:
        rigs_detailed = db.get_rigs_detailed()
        all_filter_names = [
            r["name"] for r in db.conn.execute("SELECT name FROM filters").fetchall()
        ]
        records, skipped_dirs = scan_calibration_libraries(
            library_dirs=library_dirs,
            rigs_detailed=rigs_detailed,
            all_filter_names=all_filter_names,
        )
        saved_count = db.replace_calib_libraries(records)
        log.info(
            "Calibration library scan finished: %d group(s) saved, %d missing dir(s) skipped",
            saved_count,
            len(skipped_dirs),
        )
        return {
            "ok": True,
            "saved_count": saved_count,
            "total_frames": sum(r.get("frame_count", 0) for r in records),
            "skipped_dirs": skipped_dirs,
            "library_dirs": library_dirs,
        }
    finally:
        db.close()


@router.get("/api/calib-libraries/folder-files")
def api_calib_folder_files(path: str = Query("")):
    folder = path.strip()
    if not folder:
        return {"ok": False, "error": "Missing folder path", "files": []}

    p = Path(folder)
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": f"Folder not found: {folder}", "files": []}

    exts = {".fit", ".fits", ".fts"}
    files = sorted(
        [str(f) for f in p.iterdir() if f.is_file() and f.suffix.lower() in exts],
        key=lambda x: x.lower()
    )
    return {"ok": True, "folder": str(p), "files": files, "count": len(files)}

@router.delete("/api/calib-libraries/{lib_id}")
def api_delete_calib_library(lib_id: int, delete_files: bool = False):
    db = get_db()
    try:
        removed = db.delete_calib_library_by_id(lib_id)
        if not removed:
            return {"ok": False, "error": "Calibration library entry not found."}

        folder_path = removed.get("folder_path") or ""
        files_deleted = False
        if delete_files and folder_path:
            p = Path(folder_path)
            if p.exists() and p.is_dir():
                # Move library folder to OS Recycle Bin instead of permanently deleting it
                safe_recycle(p)
                files_deleted = True

        return {
            "ok": True,
            "id": lib_id,
            "folder_path": folder_path,
            "files_deleted": files_deleted,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        db.close()


@router.get("/api/calibration/folder-files")
def api_calibration_folder_files_alias(path: str = Query("")):
    # Legacy alias kept to avoid shadowing api_calib_folder_files above
    folder = path.strip()
    if not folder:
        return JSONResponse({"ok": False, "error": "Missing folder path", "files": []}, status_code=400)

    p = Path(folder)
    if not p.exists() or not p.is_dir():
        return JSONResponse({"ok": False, "error": f"Folder not found: {folder}", "files": []}, status_code=404)

    exts = {".fit", ".fits", ".fts"}
    files = sorted(
        [str(f) for f in p.iterdir() if f.is_file() and f.suffix.lower() in exts],
        key=lambda x: x.lower()
    )
    return {"ok": True, "folder": str(p), "files": files, "count": len(files)}

@router.get("/api/targets/resolve")
def api_resolve_target(q: str = Query(..., min_length=2)):
    query = q.strip()
    q_low = query.lower()
    q_compact = q_low.replace(" ", "").replace("-", "").replace("_", "")
    results: list[dict] = []
    seen_keys: set[str] = set()

    # 1. Local OpenNGC CSV catalog (normalized match)
    local_entries = load_openngc_catalog(CATALOG_PATH, min_size_arcmin=0.0)
    for item in local_entries:
        c_name = str(item.get("canonical_name") or "").strip()
        common = str(item.get("common_name") or "").strip()
        c_compact = c_name.lower().replace(" ", "").replace("-", "").replace("_", "")
        com_compact = common.lower().replace(" ", "").replace("-", "").replace("_", "")

        if (
            q_low in c_name.lower()
            or (common and q_low in common.lower())
            or (q_compact and (q_compact in c_compact or (com_compact and q_compact in com_compact)))
        ):
            key = c_name.lower()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            results.append({
                "canonical_name": c_name,
                "common_name": common,
                "target_type": item.get("target_type") or "Unknown",
                "ra_deg": item.get("ra_deg"),
                "dec_deg": item.get("dec_deg"),
                "mag": item.get("magnitude"),
                "major_arcmin": item.get("major_arcmin"),
                "source": "OpenNGC",
            })
            if len(results) >= 15:
                break

    # 2. Online fallback ONLY when local OpenNGC has 0 matches (avoids 9s lag on local hits)
    if not results:
        from planner_engine import _urlopen_with_ssl_fallback
        import xml.etree.ElementTree as ET

        # CDS Sesame name resolver (current host, fast timeout)
        try:
            sesame_url = f"https://cds.unistra.fr/cgi-bin/nph-sesame/-oxp/SNV?{urllib.parse.quote(query)}"
            req = urllib.request.Request(sesame_url, headers={"User-Agent": "AstroLogbook/1.0"})
            with _urlopen_with_ssl_fallback(req, timeout=5) as resp:
                xml_text = resp.read().decode("utf-8", errors="ignore")
            root = ET.fromstring(xml_text)
            for resolver in root.findall(".//Resolver"):
                jradeg = resolver.findtext("jradeg")
                jdedeg = resolver.findtext("jdedeg")
                oname = resolver.findtext("oname")
                if jradeg and jdedeg and oname:
                    c_name = " ".join(oname.split())
                    if c_name.startswith("NAME "):
                        c_name = c_name[5:].strip()
                    key = c_name.lower()
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    results.append({
                        "canonical_name": c_name,
                        "common_name": query if query.lower() != c_name.lower() else "",
                        "target_type": "Unknown",
                        "ra_deg": round(float(jradeg), 6),
                        "dec_deg": round(float(jdedeg), 6),
                        "mag": None,
                        "major_arcmin": None,
                        "source": "Sesame",
                    })
                    break
        except Exception as exc:
            print(f"[RESOLVE SESAME ERROR] query='{query}': {exc}")

    return {"ok": True, "query": query, "results": results}

@router.post("/api/targets")
def api_create_target(req: TargetCreateReq):
    new_name = req.canonical_name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Canonical name cannot be empty.")

    cam_mode = req.goal_camera_mode.strip().upper()
    if cam_mode not in ("OSC", "MONO"):
        raise HTTPException(status_code=400, detail="Camera mode must be 'OSC' or 'MONO'.")

    db = get_db()
    try:
        exists = db.conn.execute(
            "SELECT id FROM targets WHERE LOWER(canonical_name) = LOWER(?)",
            (new_name,),
        ).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail=f"Target '{new_name}' already exists.")

        canonical_type = db.ensure_target_type(req.target_type)
        now_iso = datetime.now().isoformat(timespec="seconds")
        mag_val = round(float(req.mag), 2) if req.mag is not None else None
        maj_val = round(float(req.major_arcmin), 2) if req.major_arcmin is not None else None
        goal_hrs = round(float(req.total_goal_hours), 2) if req.total_goal_hours and req.total_goal_hours > 0 else None

        cur = db.conn.execute(
            """
            INSERT INTO targets (
                canonical_name, common_name, target_type, ra_deg, dec_deg,
                mag, major_arcmin, status, notes, import_datetime, last_mod_datetime,
                goal_camera_mode, total_goal_hours, goal_optic_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_name,
                req.common_name.strip(),
                canonical_type,
                round(float(req.ra_deg), 6),
                round(float(req.dec_deg), 6),
                mag_val,
                maj_val,
                req.status.strip() or "Wish List",
                req.notes.strip(),
                now_iso,
                now_iso,
                cam_mode,
                goal_hrs,
                req.goal_optic_id,
            ),
        )
        new_id = int(cur.lastrowid)

        if req.filter_goals:
            sum_hrs = db.set_target_filter_goals(
                new_id,
                [g.dict() for g in req.filter_goals],
                auto_commit=False,
            )
            if sum_hrs is not None:
                db.conn.execute("UPDATE targets SET total_goal_hours = ? WHERE id = ?", (sum_hrs, new_id))

        db.conn.commit()
        return {"status": "ok", "target_id": new_id}
    finally:
        db.close()

@router.get("/api/i18n/languages")
def list_available_languages():
    is_frozen = getattr(sys, "frozen", False)
    if is_frozen:
        candidate_dirs = [
            APP_DIR / "locales",
            APP_DIR / "modern_ui" / "locales",
            BUNDLE_DIR / "modern_ui" / "locales",
        ]
    else:
        candidate_dirs = [
            APP_DIR / "modern_ui" / "locales",
            APP_DIR / "locales",
        ]

    langs = []
    seen_codes: set[str] = set()
    seen_dirs: set[str] = set()

    for locales_dir in candidate_dirs:
        dir_key = os.path.normcase(os.path.abspath(str(locales_dir)))
        if dir_key in seen_dirs:
            continue
        seen_dirs.add(dir_key)
        if not locales_dir.is_dir():
            continue

        for f in sorted(locales_dir.glob("*.json")):
            code = f.stem.lower()
            if code in seen_codes:
                continue
            label = code.upper()
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                meta = data.get("_meta") or {}
                if meta.get("hidden"):
                    continue
                if meta.get("name"):
                    label = meta["name"]
            except Exception:
                pass
            seen_codes.add(code)
            langs.append({"code": code, "name": label})

    if not langs:
        langs.append({"code": "en", "name": "English"})
    return {"languages": langs}
