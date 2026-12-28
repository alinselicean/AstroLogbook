from dataclasses import dataclass, field
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import threading
from typing import Callable
import ctypes

IGNORED_DIR_NAMES = {
    "process",
    "calibrated",
    "registered",
    "masters",
    "master",
    "reject",
    "rejected",
    "trash",
    "_rejected",
    "_quarantine",
    "_archive",
}


POSTPROC_KEYWORDS = (
    "starless",
    "starmask",
    "mixed",
    "graxpert",
    "stretched",
    "drizzle",
    "autocrop",
    "result_",
    "stacked",
)

# Matches Siril-style light folders: "light", "lights", "lights1", "lights_2", "lights-ha", etc.
LIGHTS_DIR_RE = re.compile(r"^lights?(?:[_\-\s]?\w+)?$", re.IGNORECASE)

# Matches date/session folders when walking up to find the target name
DATE_SESSION_DIR_RE = re.compile(
    r"^(?:session[_\-\s]?\d*|night[_\-\s]?\d*|\d{4}[-_]?\d{2}[-_]?\d{2}(?:[-_a-z0-9]*)?)$",
    re.IGNORECASE,
)


def get_drive_volume_label(path_str: str) -> str:
    """Returns the OS volume label (e.g. 'ASTRO_SSD') for the drive containing path_str."""
    if not path_str:
        return ""
    try:
        drive, _ = os.path.splitdrive(os.path.abspath(path_str))
        if not drive:
            return ""
        root_path = drive + os.sep
        if os.name == "nt":
            vol_buf = ctypes.create_unicode_buffer(1024)
            fs_buf = ctypes.create_unicode_buffer(1024)
            res = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root_path),
                vol_buf,
                ctypes.sizeof(vol_buf),
                None,
                None,
                None,
                fs_buf,
                ctypes.sizeof(fs_buf),
            )
            return vol_buf.value.strip() if res else ""
        return Path(root_path).name
    except Exception:
        return ""


@dataclass
class DetectedSessionDraft:
    """Represents a group of newly discovered FITS light frames ready for user review/import."""
    session_date: str
    target_name: str
    filter_name: str
    exposure_sec: float
    frame_count: int
    total_integration_sec: float
    calib_mask: int = 0
    camera_name: str = ""
    optic_name: str = ""
    matched_rig_id: int | None = None
    matched_camera_id: int | None = None
    rotation_angle: float | None = None
    gain: int | None = None
    binning: int = 1
    sensor_temp: float | None = None
    ra_deg: float | None = None
    dec_deg: float | None = None
    folder_path: str = ""
    drive_label: str = ""
    files: list[tuple[str, int, float]] = field(default_factory=list)

    @property
    def total_hours(self) -> float:
        return round(self.total_integration_sec / 3600.0, 2)


def _parse_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        cleaned = str(val).strip().rstrip("mMsSdD").strip()
        return float(cleaned)
    except ValueError:
        return None


def _parse_int(val) -> int | None:
    f_val = _parse_float(val)
    return int(round(f_val)) if f_val is not None else None


def _parse_ra_to_deg(val) -> float | None:
    """Converts FITS RA (degrees float or 'HH MM SS.s' string) into decimal degrees."""
    if val is None:
        return None
    num = _parse_float(val)
    if num is not None:
        return round(num, 6) if 0.0 <= num <= 360.0 else None

    text = str(val).strip().replace(":", " ")
    parts = [p for p in text.split() if p]
    if len(parts) >= 2:
        try:
            hours = float(parts[0])
            minutes = float(parts[1])
            seconds = float(parts[2]) if len(parts) >= 3 else 0.0
            deg = (abs(hours) + minutes / 60.0 + seconds / 3600.0) * 15.0
            return round(-deg if hours < 0 else deg, 6)
        except ValueError:
            return None
    return None


def _parse_dec_to_deg(val) -> float | None:
    """Converts FITS DEC (degrees float or '+DD MM SS.s' string) into decimal degrees."""
    if val is None:
        return None
    num = _parse_float(val)
    if num is not None:
        return round(num, 6) if -90.0 <= num <= 90.0 else None

    text = str(val).strip().replace(":", " ")
    parts = [p for p in text.split() if p]
    if len(parts) >= 2:
        try:
            sign = -1.0 if parts[0].startswith("-") else 1.0
            deg_part = abs(float(parts[0]))
            minutes = float(parts[1])
            seconds = float(parts[2]) if len(parts) >= 3 else 0.0
            deg = sign * (deg_part + minutes / 60.0 + seconds / 3600.0)
            return round(deg, 6)
        except ValueError:
            return None
    return None


def compute_astronomical_night(date_obs_str: str | None, fallback_mtime: float) -> str:
    """Shifts timestamp back by 12 hours so frames before and after midnight share one night date."""
    dt: datetime | None = None
    if date_obs_str:
        clean = date_obs_str.strip().rstrip("Z")
        for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(clean[:26], fmt)
                break
            except ValueError:
                continue

    if dt is None:
        dt = datetime.fromtimestamp(fallback_mtime)

    return (dt - timedelta(hours=12)).strftime("%Y-%m-%d")


def read_fits_header_fast(file_path: Path) -> dict:
    """Reads only the 2880-byte ASCII FITS header blocks up to the END keyword."""
    header = {}
    with open(file_path, "rb") as f:
        while True:
            block = f.read(2880)
            if not block or len(block) < 80:
                break
            for i in range(0, len(block), 80):
                card = block[i:i + 80].decode("ascii", errors="ignore")
                key = card[:8].strip()
                if key == "END":
                    return header
                if card[8:10] != "= ":
                    continue
                rest = card[10:]
                if rest.lstrip().startswith("'"):
                    s = rest.lstrip()[1:]
                    idx = 0
                    chars = []
                    while idx < len(s):
                        if s[idx] == "'":
                            if idx + 1 < len(s) and s[idx + 1] == "'":
                                chars.append("'")
                                idx += 2
                                continue
                            break
                        chars.append(s[idx])
                        idx += 1
                    header[key] = "".join(chars).strip()
                else:
                    val_str = rest.split("/", 1)[0].strip()
                    if val_str == "T":
                        header[key] = True
                    elif val_str == "F":
                        header[key] = False
                    else:
                        try:
                            header[key] = (
                                float(val_str)
                                if ("." in val_str or "E" in val_str.upper())
                                else int(val_str)
                            )
                        except ValueError:
                            header[key] = val_str
    return header


def match_rig_id(camera_name: str, optic_name: str, rigs_detailed: list[dict]) -> int | None:
    """Attempts to match FITS INSTRUME/TELESCOP strings against user-defined rigs."""
    if not rigs_detailed:
        return None
    cam_low = camera_name.strip().lower()
    opt_low = optic_name.strip().lower()

    best_id = None
    best_score = 0

    for rig in rigs_detailed:
        score = 0
        r_cam = (rig.get("camera_name") or "").strip().lower()
        r_opt = (rig.get("optic_name") or rig.get("name") or "").strip().lower()

        if cam_low and (cam_low in r_cam or r_cam in cam_low):
            score += 2
        if opt_low and (opt_low in r_opt or r_opt in opt_low):
            score += 2

        if score > best_score:
            best_score = score
            best_id = rig["id"]

    if best_id is None and len(rigs_detailed) == 1:
        return rigs_detailed[0]["id"]

    return best_id


def match_camera_id(camera_name: str, rigs_detailed: list[dict]) -> int | None:
    """Matches FITS INSTRUME string against configured cameras via rigs_detailed."""
    cam_low = camera_name.strip().lower()
    if not cam_low or not rigs_detailed:
        return None
    for rig in rigs_detailed:
        r_cam = (rig.get("camera_name") or "").strip().lower()
        if r_cam and (cam_low in r_cam or r_cam in cam_low):
            return rig.get("camera_id")
    return None


def _detect_sibling_calib_mask(lights_dir: str) -> int:
    """
    Checks sibling folders next to a 'lights' folder (e.g. darks, flats, biases, darkflats)
    without opening any files inside them, returning a calibration bitmask (1=D, 2=F, 4=B, 8=DF).
    """
    parent = Path(lights_dir).parent
    mask = 0
    try:
        with os.scandir(parent) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                norm = entry.name.upper().replace("-", "").replace("_", "")
                if "DARKFLAT" in norm or "FLATDARK" in norm:
                    mask |= 8
                elif norm.startswith("DARK"):
                    mask |= 1
                elif norm.startswith("FLAT"):
                    mask |= 2
                elif norm.startswith("BIAS") or norm.startswith("OFFSET"):
                    mask |= 4
    except Exception:
        pass
    return mask


def _infer_target_from_lights_folder(lights_dir: str, scan_root: str) -> str:
    """
    Given a 'lights' folder (e.g. .../IC 1805/lights or .../IC 1805/2024-09-08/lights),
    returns the parent target folder name ('IC 1805').
    """
    curr = Path(lights_dir).resolve().parent
    root = Path(scan_root).resolve()

    for _ in range(3):
        name = curr.name.strip()
        if name and not LIGHTS_DIR_RE.match(name) and not DATE_SESSION_DIR_RE.match(name):
            return name
        if curr == root or curr.parent == curr:
            break
        curr = curr.parent

    return Path(lights_dir).parent.name

def resolve_canonical_filter_name(raw_filter: str, rigs_detailed: list[dict], all_filter_names: list[str] | None = None) -> str:
    """Maps raw FITS FILTER string to the canonical filter name configured in DB (ignoring quotes/case)."""
    clean = (raw_filter or "").strip()
    if not clean:
        return "No Filter"

    def _norm(s: str) -> str:
        return " ".join(s.replace('"', "").replace("'", "").strip().lower().split())

    target_norm = _norm(clean)
    candidates: list[str] = list(all_filter_names or [])
    for r in rigs_detailed or []:
        fn = (r.get("filter_name") or "").strip()
        if fn:
            candidates.append(fn)

    for cand in candidates:
        if _norm(cand) == target_norm:
            return cand
    return clean

def scan_folder_for_new_sessions(
    root_dir: str | Path,
    already_scanned: dict[str, tuple[int, float]],
    rigs_detailed: list[dict],
    exclude_keywords: list[str] | tuple[str, ...] | None = None,
    min_total_exposure_sec: float = 0.0,
    stop_event: threading.Event | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> tuple[list[DetectedSessionDraft], list[tuple[str, int, float]]]:
    """
    Recursively traverses root_dir looking ONLY inside folders named 'lights' (Siril convention),
    skipping all root-level post-processed or calibration files for maximum disk speed.
    """
    active_excludes = tuple(
        k.strip().lower() for k in (exclude_keywords if exclude_keywords is not None else POSTPROC_KEYWORDS) if k.strip()
    )
    resolved_root = str(Path(root_dir).resolve())

    groups: dict[tuple, DetectedSessionDraft] = {}
    scanned_count = 0
    new_lights_count = 0

    dir_stack = [resolved_root]

    while dir_stack:
        if stop_event and stop_event.is_set():
            break

        current_dir = dir_stack.pop()
        dir_name = Path(current_dir).name
        dir_name_low = dir_name.lower()

        if dir_name_low in IGNORED_DIR_NAMES or dir_name_low.startswith("_quarantine"):
            continue

        is_lights_folder = bool(LIGHTS_DIR_RE.match(dir_name))
        sibling_calib_mask = _detect_sibling_calib_mask(current_dir) if is_lights_folder else 0

        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    if stop_event and stop_event.is_set():
                        break

                    try:
                        if entry.is_dir(follow_symlinks=False):
                            sub_low = entry.name.lower()
                            if sub_low not in IGNORED_DIR_NAMES and not sub_low.startswith("_quarantine"):
                                dir_stack.append(entry.path)

                        elif entry.is_file(follow_symlinks=False):
                            # Paradigm shift: ONLY inspect FITS files inside 'lights' folders
                            if not is_lights_folder:
                                continue

                            lower_name = entry.name.lower()
                            if not (lower_name.endswith(".fit") or lower_name.endswith(".fits")):
                                continue

                            if active_excludes and any(kw in lower_name for kw in active_excludes):
                                continue

                            scanned_count += 1
                            if progress_callback and scanned_count % 100 == 0:
                                progress_callback(scanned_count, new_lights_count)

                            norm_path = os.path.normpath(entry.path)
                            st = entry.stat(follow_symlinks=False)
                            size_bytes = st.st_size
                            mtime = st.st_mtime

                            prev = already_scanned.get(norm_path)
                            if prev is not None and prev[0] == size_bytes and abs(prev[1] - mtime) < 0.01:
                                continue

                            hdr = read_fits_header_fast(Path(norm_path))
                            imagetyp = str(hdr.get("IMAGETYP", "")).strip().upper()
                            if imagetyp and "LIGHT" not in imagetyp:
                                continue

                            raw_filter = str(hdr.get("FILTER", "")).strip()
                            filter_name = resolve_canonical_filter_name(raw_filter, rigs_detailed)
                            if active_excludes and any(kw in filter_name.lower() for kw in active_excludes):
                                continue

                            exptime = _parse_float(hdr.get("EXPTIME"))
                            if exptime is None or exptime <= 0:
                                continue

                            session_date = compute_astronomical_night(
                                str(hdr["DATE-OBS"]) if "DATE-OBS" in hdr else None,
                                mtime,
                            )

                            target_raw = str(hdr.get("OBJECT", "")).strip()
                            if not target_raw or target_raw.upper() in ("UNKNOWN", "NO_OBJECT", "TEST"):
                                target_raw = _infer_target_from_lights_folder(current_dir, resolved_root)

                            camera_name = str(hdr.get("INSTRUME", "")).strip()
                            optic_name = str(hdr.get("TELESCOP", "")).strip()

                            rot_angle = None
                            for rot_key in ("ROTATANG", "POSANGLE", "CROTA2"):
                                if rot_key in hdr:
                                    rot_angle = _parse_float(hdr.get(rot_key))
                                    if rot_angle is not None:
                                        break

                            gain = _parse_int(hdr.get("GAIN"))
                            raw_bin = _parse_int(
                                hdr.get("XBINNING") if "XBINNING" in hdr else (hdr.get("YBINNING") if "YBINNING" in hdr else hdr.get("BINNING"))
                            )
                            binning = max(1, raw_bin) if raw_bin is not None else 1
                            temp = _parse_float(hdr.get("CCD-TEMP") if "CCD-TEMP" in hdr else hdr.get("SET-TEMP"))
                            ra_deg = _parse_ra_to_deg(hdr.get("RA") if "RA" in hdr else hdr.get("OBJCTRA"))
                            dec_deg = _parse_dec_to_deg(hdr.get("DEC") if "DEC" in hdr else hdr.get("OBJCTDEC"))

                            # Group by lights folder path instead of session_date to avoid splitting overnight sessions
                            group_key = (
                                os.path.normcase(os.path.normpath(current_dir)),
                                target_raw.lower(),
                                filter_name.lower(),
                                round(exptime, 2),
                                gain,
                                binning,
                                camera_name.lower(),
                                optic_name.lower(),
                            )

                            if group_key not in groups:
                                matched_rig = match_rig_id(camera_name, optic_name, rigs_detailed)
                                matched_cam = match_camera_id(camera_name, rigs_detailed)
                                rig_default_cam = next(
                                    (r.get("camera_id") for r in rigs_detailed if r["id"] == matched_rig),
                                    None,
                                )
                                override_cam_id = (
                                    matched_cam if (matched_cam and matched_cam != rig_default_cam) else None
                                )

                                groups[group_key] = DetectedSessionDraft(
                                    session_date=session_date,
                                    target_name=target_raw,
                                    filter_name=filter_name,
                                    exposure_sec=round(exptime, 2),
                                    frame_count=0,
                                    total_integration_sec=0.0,
                                    calib_mask=sibling_calib_mask,
                                    camera_name=camera_name,
                                    optic_name=optic_name,
                                    matched_rig_id=matched_rig,
                                    matched_camera_id=override_cam_id,
                                    rotation_angle=round(rot_angle, 2) if rot_angle is not None else None,
                                    gain=gain,
                                    binning=binning,
                                    sensor_temp=round(temp, 1) if temp is not None else None,
                                    ra_deg=ra_deg,
                                    dec_deg=dec_deg,
                                    folder_path=current_dir,
                                    drive_label=get_drive_volume_label(current_dir),
                                )

                            draft = groups[group_key]
                            draft.frame_count += 1
                            draft.total_integration_sec += exptime
                            draft.files.append((norm_path, size_bytes, mtime))

                            # Keep the earliest astronomical night date in the folder as the session date
                            if session_date and session_date < draft.session_date:
                                draft.session_date = session_date

                            if draft.rotation_angle is None and rot_angle is not None:
                                draft.rotation_angle = round(rot_angle, 2)
                            if draft.ra_deg is None and ra_deg is not None:
                                draft.ra_deg = ra_deg
                            if draft.dec_deg is None and dec_deg is not None:
                                draft.dec_deg = dec_deg

                            new_lights_count += 1
                    except Exception:
                        pass
        except Exception:
            pass

    if progress_callback:
        progress_callback(scanned_count, new_lights_count)

    valid_drafts: list[DetectedSessionDraft] = []
    auto_skipped_files: list[tuple[str, int, float]] = []

    for draft in groups.values():
        if min_total_exposure_sec > 0 and draft.total_integration_sec < min_total_exposure_sec:
            auto_skipped_files.extend(draft.files)
            continue
        valid_drafts.append(draft)

    valid_drafts.sort(key=lambda d: (d.session_date, d.target_name), reverse=True)
    return valid_drafts, auto_skipped_files

def _infer_calib_type_from_name(text: str) -> str | None:
    """Fallback naming convention detector for calibration frame types."""
    norm = re.sub(r"[\s_\-]+", "", (text or "").upper())
    if "DARKFLAT" in norm or "FLATDARK" in norm:
        return "DARKFLAT"
    if "BIAS" in norm or "OFFSET" in norm:
        return "BIAS"
    if "DARK" in norm:
        return "DARK"
    if "FLAT" in norm:
        return "FLAT"
    return None


def _normalize_calib_imagetyp(raw_imagetyp: str) -> str | None:
    """Maps FITS IMAGETYP header value to DARK / FLAT / BIAS / DARKFLAT."""
    t = re.sub(r"[\s_\-]+", "", (raw_imagetyp or "").upper())
    if not t:
        return None
    if "DARKFLAT" in t or "FLATDARK" in t:
        return "DARKFLAT"
    if "BIAS" in t or "OFFSET" in t:
        return "BIAS"
    if "DARK" in t:
        return "DARK"
    if "FLAT" in t:
        return "FLAT"
    return None


def scan_calibration_libraries(
    library_dirs: list[str] | tuple[str, ...],
    rigs_detailed: list[dict],
    all_filter_names: list[str] | None = None,
    stop_event: threading.Event | None = None,
) -> tuple[list[dict], list[str]]:
    """
    Recursively scans all configured library_dirs for calibration FITS files
    (DARK / FLAT / BIAS / DARKFLAT) without requiring a 'lights' subfolder name.
    Uses hybrid detection: FITS header metadata primary, filename/folder naming fallback.
    Returns (grouped_library_records, skipped_missing_dirs).
    """
    groups: dict[tuple, dict] = {}
    skipped_dirs: list[str] = []

    for raw_dir in library_dirs or []:
        if stop_event and stop_event.is_set():
            break
        dir_str = str(raw_dir or "").strip()
        if not dir_str:
            continue
        root_path = Path(dir_str)
        if not root_path.exists() or not root_path.is_dir():
            skipped_dirs.append(dir_str)
            continue

        resolved_root = str(root_path.resolve())
        dir_stack = [resolved_root]

        while dir_stack:
            if stop_event and stop_event.is_set():
                break
            current_dir = dir_stack.pop()
            if Path(current_dir).name.lower().startswith("_quarantine"):
                continue

            try:
                with os.scandir(current_dir) as it:
                    for entry in it:
                        if stop_event and stop_event.is_set():
                            break
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if not entry.name.lower().startswith("_quarantine"):
                                    dir_stack.append(entry.path)
                                continue

                            if not entry.is_file(follow_symlinks=False):
                                continue

                            lower_name = entry.name.lower()
                            if not lower_name.endswith((".fit", ".fits", ".fts")):
                                continue

                            norm_path = os.path.normpath(entry.path)
                            st = entry.stat(follow_symlinks=False)
                            mtime = st.st_mtime

                            hdr = read_fits_header_fast(Path(norm_path))
                            hdr_type = _normalize_calib_imagetyp(str(hdr.get("IMAGETYP", "")))
                            name_type = _infer_calib_type_from_name(f"{Path(current_dir).name} {entry.name}")

                            if hdr_type:
                                frame_type = hdr_type
                                source = "fits"
                            elif name_type:
                                frame_type = name_type
                                source = "naming"
                            else:
                                continue

                            exptime = _parse_float(hdr.get("EXPTIME") if "EXPTIME" in hdr else hdr.get("EXPOSURE"))
                            if exptime is not None:
                                exptime = round(exptime, 3)

                            raw_filter = str(hdr.get("FILTER", "")).strip()
                            filter_name = (
                                resolve_canonical_filter_name(raw_filter, rigs_detailed, all_filter_names)
                                if raw_filter
                                else ""
                            )

                            camera_name = str(hdr.get("INSTRUME", "")).strip()
                            # Read Gain (dedicated astro cameras) or fallback to ISO (DSLR)
                            gain = _parse_int(hdr.get("GAIN"))
                            if gain is None:
                                gain = _parse_int(
                                    hdr.get("ISOSPEED") if "ISOSPEED" in hdr else hdr.get("ISO")
                                )
                            offset = _parse_int(hdr.get("OFFSET"))

                            # Use SET-TEMP rounded to integer for cooled cameras;
                            # omit temperature from grouping key for uncooled/DSLR cameras
                            set_temp = _parse_float(hdr.get("SET-TEMP")) if "SET-TEMP" in hdr else None
                            ccd_temp = _parse_float(hdr.get("CCD-TEMP")) if "CCD-TEMP" in hdr else None

                            if set_temp is not None:
                                group_temp = round(set_temp, 0)
                                display_temp = group_temp
                            else:
                                # Uncooled/DSLR: keep None in grouping key so drifting temps stay in one set
                                group_temp = None
                                display_temp = round(ccd_temp, 1) if ccd_temp is not None else None
                            
                            raw_bin = _parse_int(
                                hdr.get("XBINNING") if "XBINNING" in hdr else (hdr.get("YBINNING") if "YBINNING" in hdr else hdr.get("BINNING"))
                            )
                            binning = max(1, raw_bin) if raw_bin is not None else 1

                            date_obs = compute_astronomical_night(
                                str(hdr["DATE-OBS"]) if "DATE-OBS" in hdr else None,
                                mtime,
                            )

                            # Mark hybrid if header type existed but key metadata was missing
                            if source == "fits" and (not camera_name or exptime is None):
                                source = "hybrid"

                            gkey = (
                                frame_type,
                                current_dir,
                                (camera_name or "").strip().lower(),
                                (filter_name or "").strip().lower(),
                                exptime,
                                gain,
                                offset,
                                group_temp,
                                binning,
                            )

                            if gkey not in groups:
                                groups[gkey] = {
                                    "frame_type": frame_type,
                                    "folder_path": current_dir,
                                    "drive_label": get_drive_volume_label(current_dir),
                                    "camera_name": camera_name,
                                    "filter_name": filter_name,
                                    "exposure_sec": exptime,
                                    "gain": gain,
                                    "offset": offset,
                                    "sensor_temp": group_temp,
                                    "temp_samples": [],
                                    "binning": binning,
                                    "frame_count": 0,
                                    "oldest_date": date_obs,
                                    "newest_date": date_obs,
                                    "source": source,
                                }

                            grp = groups[gkey]
                            grp["frame_count"] += 1
                            if display_temp is not None:
                                grp["temp_samples"].append(display_temp)
                            if date_obs < grp["oldest_date"]:
                                grp["oldest_date"] = date_obs
                            if date_obs > grp["newest_date"]:
                                grp["newest_date"] = date_obs
                        except Exception:
                            continue
            except Exception:
                continue

    # First compute average temperature for groups where group_temp is None (uncooled/DSLR)
    raw_results = list(groups.values())
    for grp in raw_results:
        samples = grp.pop("temp_samples", [])
        if grp["sensor_temp"] is None and samples:
            grp["sensor_temp"] = round(sum(samples) / len(samples), 0)

    # Merge cooled groups in the same folder with identical signature within +/- 1.0°C
    raw_results.sort(
        key=lambda r: (
            r["frame_type"],
            r["folder_path"],
            (r["camera_name"] or "").strip().lower(),
            (r["filter_name"] or "").strip().lower(),
            r["exposure_sec"] if r["exposure_sec"] is not None else -1.0,
            r["gain"] if r["gain"] is not None else -1,
            r["offset"] if r["offset"] is not None else -1,
            r["binning"] or 1,
            r["sensor_temp"] if r["sensor_temp"] is not None else 999.0,
        )
    )

    results: list[dict] = []
    for grp in raw_results:
        if results:
            prev = results[-1]
            same_base = (
                prev["frame_type"] == grp["frame_type"]
                and prev["folder_path"] == grp["folder_path"]
                and (prev["camera_name"] or "").strip().lower() == (grp["camera_name"] or "").strip().lower()
                and (prev["filter_name"] or "").strip().lower() == (grp["filter_name"] or "").strip().lower()
                and prev["exposure_sec"] == grp["exposure_sec"]
                and prev["gain"] == grp["gain"]
                and prev["offset"] == grp["offset"]
                and (prev["binning"] or 1) == (grp["binning"] or 1)
            )
            t1, t2 = prev["sensor_temp"], grp["sensor_temp"]
            within_1c = (t1 is not None and t2 is not None and abs(t1 - t2) <= 1.0)

            if same_base and within_1c:
                # Merge into previous group using weighted average temperature
                total_f = prev["frame_count"] + grp["frame_count"]
                prev["sensor_temp"] = round(
                    (t1 * prev["frame_count"] + t2 * grp["frame_count"]) / total_f, 0
                )
                prev["frame_count"] = total_f
                if grp["oldest_date"] < prev["oldest_date"]:
                    prev["oldest_date"] = grp["oldest_date"]
                if grp["newest_date"] > prev["newest_date"]:
                    prev["newest_date"] = grp["newest_date"]
                continue

        results.append(grp)

    results.sort(
        key=lambda r: (
            r["frame_type"],
            r["camera_name"],
            r["filter_name"],
            r["exposure_sec"] or 0.0,
            r["folder_path"],
        )
    )
    return results, skipped_dirs
