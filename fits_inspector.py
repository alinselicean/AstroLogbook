import io
import math
from pathlib import Path
import shutil
import subprocess
import sys


def _ensure_astro_packages():
    """Auto-installs standard astronomical Python dependencies if missing when running from source."""
    required = {
        "numpy": "numpy",
        "astropy": "astropy",
        "PIL": "Pillow",
        "sep": "sep",
    }
    missing = []
    for mod_name, pip_name in required.items():
        try:
            __import__(mod_name)
        except ImportError:
            missing.append(pip_name)

    if missing and not getattr(sys, "frozen", False):
        print(f"[FITS Inspector] Installing astronomical dependencies: {', '.join(missing)}...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", *missing])


_ensure_astro_packages()

from astropy.io import fits
import numpy as np
from PIL import Image, ImageDraw
import sep

FITS_EXTENSIONS = {".fits", ".fit", ".fts"}
REJECTED_DIR_NAME = "_Rejected"

def _get_first_image_hdu(hdul):
    for h in hdul:
        if h.data is not None and getattr(getattr(h.data, "dtype", None), "names", None) is None and getattr(h.data, "ndim", 0) >= 2:
            return h
    return hdul[0]


def _to_2d_luminance(data: np.ndarray) -> np.ndarray | None:
    """Converts 2D mono/CFA or 3D RGB FITS arrays into a clean 2D float64 luminance plane."""
    if data is None or getattr(getattr(data, "dtype", None), "names", None) is not None:
        return None
    try:
        arr = np.asarray(data, dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if arr.ndim < 2 or arr.size == 0:
        return None
    while arr.ndim > 3:
        arr = arr[0]
    if arr.ndim == 3:
        if arr.shape[0] in (3, 4) and arr.shape[0] < arr.shape[1]:
            arr = np.mean(arr[:3], axis=0)
        else:
            arr = np.mean(arr[:, :, :3], axis=2)
    return np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)


def _compute_stf_stretch(img2d: np.ndarray, target_bg: float = 0.22, shadows_clip: float = -2.8) -> np.ndarray:
    """
    PixInsight-style Screen Transfer Function (STF) Midtones Transfer Function (MTF) auto-stretch.
    Turns a linear 16-bit astronomical frame into a crisp 8-bit preview image.
    """
    sample = img2d[::4, ::4] if min(img2d.shape) > 600 else img2d
    med = float(np.median(sample))
    mad = float(np.median(np.abs(sample - med))) * 1.4826

    p_low = float(np.percentile(sample, 0.1))
    p_high = float(np.percentile(sample, 99.95))
    dyn_range = max(1e-6, p_high - p_low)

    norm_med = (med - p_low) / dyn_range
    norm_mad = mad / dyn_range

    c0 = max(0.0, norm_med + shadows_clip * norm_mad)
    med_shifted = max(1e-6, norm_med - c0)

    # Solve MTF(m, med_shifted) = target_bg
    m = (med_shifted * (target_bg - 1.0)) / (med_shifted * (2.0 * target_bg - 1.0) - target_bg)
    m = float(np.clip(m, 0.0005, 0.9995))

    x = (img2d - p_low) / dyn_range
    x = np.clip((x - c0) / max(1e-6, 1.0 - c0), 0.0, 1.0)

    stretched = ((m - 1.0) * x) / (((2.0 * m - 1.0) * x) - m)
    return np.clip(stretched * 255.0, 0, 255).astype(np.uint8)


def _measure_stars_sep(img2d: np.ndarray) -> tuple[int, float, float]:
    """
    Uses Source Extractor (sep) to measure star count, median HFR (px), and median star eccentricity.
    Returns (star_count, median_hfr_px, median_eccentricity).
    """
    try:
        # Downsample 2x for ultra-fast extraction on 26MP-60MP sensors while preserving HFR ratio
        scale = 2 if min(img2d.shape) > 2200 else 1
        work = np.ascontiguousarray(img2d[::scale, ::scale], dtype=np.float64)

        bkg = sep.Background(work, bw=64, bh=64, fw=3, fh=3)
        sub = work - bkg.back()
        thresh = 6.0 * bkg.globalrms

        objects = sep.extract(sub, thresh, minarea=5)
        if len(objects) == 0:
            return 0, 0.0, 0.0

        # Filter out cosmic rays / hot pixels (a & b must be reasonable)
        valid = (objects["b"] > 0.4) & (objects["a"] < 25.0) & (objects["flag"] == 0)
        objs = objects[valid]
        if len(objs) == 0:
            return 0, 0.0, 0.0

        # Keep brightest 150 unsaturated stars for stable HFR & eccentricity
        order = np.argsort(objs["flux"])[::-1][:150]
        objs = objs[order]

        flux_r, flag = sep.flux_radius(
            sub,
            objs["x"],
            objs["y"],
            6.0 * objs["a"],
            0.5,
            normflux=objs["flux"],
            subpix=5,
        )
        good_r = flux_r[(flag == 0) & (flux_r > 0.3) & (flux_r < 20.0)]
        med_hfr = float(np.median(good_r)) * scale if len(good_r) > 0 else 0.0

        a = objs["a"]
        b = np.minimum(objs["b"], a)
        ecc = np.sqrt(np.maximum(0.0, 1.0 - (b / np.maximum(1e-6, a)) ** 2))
        med_ecc = float(np.median(ecc))

        return int(len(objs)), round(med_hfr, 2), round(med_ecc, 2)
    except Exception:
        return 0, 0.0, 0.0


def inspect_single_fits_file(file_path: Path, is_rejected: bool = False) -> dict:
    with fits.open(file_path, memmap=False) as hdul:
        hdu = _get_first_image_hdu(hdul)
        hdr = hdu.header
        img2d = _to_2d_luminance(hdu.data)
    if img2d is None:
        raise ValueError("No 2D image data in FITS")

    star_count, hfr_px, ecc = _measure_stars_sep(img2d)
    sample = img2d[::4, ::4] if min(img2d.shape) > 600 else img2d
    sky_adu = round(float(np.median(sample)), 1)
    raw_bin = hdr.get("XBINNING") or hdr.get("BINNING") or 1
    binning = int(raw_bin) if isinstance(raw_bin, (int, float)) and raw_bin >= 1 else 1

    # Prefer header HFR if N.I.N.A. wrote it, otherwise use our SEP measurement
    hdr_hfr = hdr.get("HFR") or hdr.get("FWHM")
    final_hfr = round(float(hdr_hfr), 2) if isinstance(hdr_hfr, (int, float)) and hdr_hfr > 0 else hfr_px

    date_obs = str(hdr.get("DATE-OBS") or "")
    time_short = date_obs[11:19] if len(date_obs) >= 19 else date_obs

    return {
        "filename": file_path.name,
        "path": str(file_path),
        "is_rejected": is_rejected,
        "is_manual_ref": file_path.name.startswith(("!REF_", "_REF_")),
        "date_obs": date_obs,
        "time_short": time_short,
        "target": str(hdr.get("OBJECT") or ""),
        "filter": str(hdr.get("FILTER") or "No Filter"),
        "exptime": round(float(hdr.get("EXPTIME") or hdr.get("EXPOSURE") or 0.0), 1),
        "gain": hdr.get("GAIN", ""),
        "offset": hdr.get("OFFSET", ""),
        "ccd_temp": round(float(hdr["CCD-TEMP"]), 1) if isinstance(hdr.get("CCD-TEMP"), (int, float)) else None,
        "focpos": hdr.get("FOCPOS", hdr.get("FOCUSPOS", "")),
        "airmass": round(float(hdr["AIRMASS"]), 2) if isinstance(hdr.get("AIRMASS"), (int, float)) else None,
        "hfr": final_hfr,
        "eccentricity": ecc,
        "stars": star_count,
        "sky_adu": sky_adu,
        "width": int(img2d.shape[1]),
        "height": int(img2d.shape[0]),
        "binning": binning,
    }

def compute_subframe_scores(frames: list[dict]) -> list[dict]:
    """
    Computes a 0-100 quality score for each subframe relative to its peer group
    keyed by (filter, exptime, gain, binning, temp_bucket) using Median stats.
    """
    if not frames:
        return frames

    def _temp_bucket(t):
        return round(float(t) / 2.0) * 2 if t is not None else None

    def _norm_gain(g):
        if g is None or g == "":
            return None
        try:
            return int(round(float(g)))
        except (TypeError, ValueError):
            return str(g).strip()

    def _group_key(f: dict):
        return (
            (f.get("filter") or "No Filter").strip().lower(),
            round(float(f.get("exptime") or 0.0), 1),
            _norm_gain(f.get("gain")),
            int(f.get("binning") or 1),
            _temp_bucket(f.get("ccd_temp")),
        )

    def _mid_key(f: dict):
        return (
            (f.get("filter") or "No Filter").strip().lower(),
            round(float(f.get("exptime") or 0.0), 1),
            _norm_gain(f.get("gain")),
            int(f.get("binning") or 1),
        )

    def _fallback_key(f: dict):
        return (
            (f.get("filter") or "No Filter").strip().lower(),
            round(float(f.get("exptime") or 0.0), 1),
        )

    active_pool = [f for f in frames if not f.get("is_rejected")] or frames
    groups, mid_groups, fb_groups = {}, {}, {}
    for f in active_pool:
        groups.setdefault(_group_key(f), []).append(f)
        mid_groups.setdefault(_mid_key(f), []).append(f)
        fb_groups.setdefault(_fallback_key(f), []).append(f)

    def _medians(pool: list[dict]) -> tuple[float, float, float]:
        hfrs = sorted(f["hfr"] for f in pool if (f.get("hfr") or 0) > 0)
        stars = sorted(f["stars"] for f in pool if (f.get("stars") or 0) > 0)
        skys = sorted(f["sky_adu"] for f in pool if (f.get("sky_adu") or 0) > 0)
        return (
            hfrs[len(hfrs) // 2] if hfrs else 0.0,
            stars[len(stars) // 2] if stars else 0.0,
            skys[len(skys) // 2] if skys else 0.0,
        )

    best_by_mid: dict[tuple, tuple[int, int]] = {}

    for idx, f in enumerate(frames):
        mk = _mid_key(f)
        pool = groups.get(_group_key(f), [])
        if len(pool) < 3:
            pool = mid_groups.get(mk, [])
        if len(pool) < 3:
            pool = fb_groups.get(_fallback_key(f), [])
        if len(pool) < 2:
            pool = active_pool

        med_hfr, med_stars, med_sky = _medians(pool)

        # 1. HFR (40%)
        hfr = float(f.get("hfr") or 0.0)
        if hfr <= 0 or med_hfr <= 0:
            s_hfr = 50.0
        else:
            rel_hfr = (hfr - med_hfr) / med_hfr
            s_hfr = 100.0 if rel_hfr <= 0 else max(0.0, min(100.0, 100.0 - rel_hfr * 200.0))

        # 2. Eccentricity (25%)
        ecc = float(f.get("eccentricity") or 0.0)
        if ecc <= 0:
            s_ecc = 50.0
        elif ecc <= 0.45:
            s_ecc = 100.0
        else:
            s_ecc = max(0.0, min(100.0, 100.0 - ((ecc - 0.45) / 0.25) * 100.0))

        # 3. Star Count (20%)
        stars = float(f.get("stars") or 0.0)
        if med_stars <= 0:
            s_stars = 50.0
        elif stars <= 0:
            s_stars = 0.0
        else:
            ratio = stars / med_stars
            s_stars = 100.0 if ratio >= 0.90 else max(0.0, min(100.0, ((ratio - 0.40) / 0.50) * 100.0))

        # 4. Sky ADU (15%)
        sky = float(f.get("sky_adu") or 0.0)
        if med_sky <= 0 or sky <= 0:
            s_sky = 85.0
        else:
            rel_sky = (sky - med_sky) / med_sky
            s_sky = 100.0 if rel_sky <= 0.05 else max(0.0, min(100.0, 100.0 - ((rel_sky - 0.05) / 0.45) * 100.0))

        total_score = max(0, min(100, int(round(0.40 * s_hfr + 0.25 * s_ecc + 0.20 * s_stars + 0.15 * s_sky))))
        reasons: list[str] = []
        if hfr > 0 and med_hfr > 0 and (hfr - med_hfr) / med_hfr >= 0.15:
            reasons.append(f"High HFR (+{((hfr - med_hfr) / med_hfr) * 100:.0f}% vs med)")
        if ecc >= 0.58:
            reasons.append(f"Elongated stars (Ecc {ecc:.2f})")
        if med_stars > 0 and 0 < stars < med_stars * 0.78:
            reasons.append(f"Low stars (-{(1.0 - stars / med_stars) * 100:.0f}% vs med)")
        if med_sky > 0 and sky > 0 and (sky - med_sky) / med_sky >= 0.20:
            reasons.append(f"Bright sky (+{((sky - med_sky) / med_sky) * 100:.0f}% ADU)")

        f["quality_reasons"] = reasons
        f["score_breakdown"] = {
            "hfr": round(s_hfr),
            "ecc": round(s_ecc),
            "stars": round(s_stars),
            "sky": round(s_sky),
            "med_hfr": round(med_hfr, 2),
            "med_stars": int(round(med_stars)),
            "med_sky": round(med_sky, 1),
            "group_size": len(pool),
        }
        f["quality_score"] = total_score
        f["quality_grade"] = "keep" if total_score >= 80 else ("warn" if total_score >= 55 else "reject")
        f["is_best_ref"] = False

        if not f.get("is_rejected"):
            prev = best_by_mid.get(mk)
            if prev is None or total_score > prev[0]:
                best_by_mid[mk] = (total_score, idx)

    for _, best_idx in best_by_mid.values():
        frames[best_idx]["is_best_ref"] = True

    return frames

def scan_fits_folder(folder_path: str) -> dict:
    root = Path(folder_path)
    if not root.exists() or not root.is_dir():
        return {"error": f"Folder not found: {folder_path}", "frames": []}

    frames: list[dict] = []
    # Scan active folder (and any Light/ filter subfolders, skipping calibration & app-managed folders)
    skip_dirs = {"dark", "darks", "bias", "biases", "flat", "flats", "master", "masters"}
    skip_prefixes = ("_quarantine", "_archive", "_rejected")

    errors = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in FITS_EXTENSIONS:
            continue
        rel_parts = {part.lower() for part in p.relative_to(root).parts[:-1]}
        if (rel_parts & skip_dirs) or any(part.startswith(skip_prefixes) for part in rel_parts):
            continue
        try:
            frames.append(inspect_single_fits_file(p, is_rejected=False))
        except Exception as exc:
            if len(errors) < 3:
                errors.append(f"{p.name}: {exc}")

    # Also list frames inside _Rejected (case-insensitive) at any depth under root
    for rej_dir in sorted(d for d in root.rglob("*") if d.is_dir() and d.name.lower() == REJECTED_DIR_NAME.lower()):
        for p in sorted(rej_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in FITS_EXTENSIONS:
                try:
                    frames.append(inspect_single_fits_file(p, is_rejected=True))
                except Exception as exc:
                    continue

    frames.sort(key=lambda f: (f["date_obs"] or f["filename"]))
    compute_subframe_scores(frames)
    res = {"folder": str(root), "frames": frames}
    if not frames and errors:
        res["error"] = "Failed to read FITS files:\n" + "\n".join(errors)
    return res

def read_full_fits_header(file_path: str) -> list[dict]:
    p = Path(file_path)
    if not p.exists():
        return []
    with fits.open(p, memmap=False) as hdul:
        hdu = next((h for h in hdul if h.data is not None), hdul[0])
        cards = []
        for card in hdu.header.cards:
            if not card.keyword or card.keyword in ("COMMENT", "HISTORY", ""):
                continue
            cards.append({
                "key": str(card.keyword),
                "value": str(card.value),
                "comment": str(card.comment),
            })
        return cards


def render_stretched_fits_jpeg(
    file_path: str,
    max_width: int = 1100,
    zoom_mode: str = "fit",
    target_bg: float = 0.22,
    show_clip: bool = False,
) -> bytes:
    p = Path(file_path)
    with fits.open(p, memmap=False) as hdul:
        hdu = _get_first_image_hdu(hdul)
        img2d = _to_2d_luminance(hdu.data)

    if img2d is None or img2d.size == 0:
        placeholder = Image.new("RGB", (480, 260), (6, 10, 20))
        draw = ImageDraw.Draw(placeholder)
        draw.text((130, 122), "No 2D image data in this FITS file", fill=(148, 163, 184))
        buf = io.BytesIO()
        placeholder.save(buf, format="JPEG", quality=85)
        return buf.getvalue()

    safe_bg = float(np.clip(target_bg, 0.04, 0.60))
    h, w = img2d.shape
    if zoom_mode == "center100" and w > 700 and h > 500:
        cw, ch = min(w, 700), min(h, 500)
        y0, x0 = (h - ch) // 2, (w - cw) // 2
        work = img2d[y0 : y0 + ch, x0 : x0 + cw]
    else:
        work = img2d

    u8 = _compute_stf_stretch(work, target_bg=safe_bg)

    if show_clip:
        rgb = np.stack([u8, u8, u8], axis=-1)
        # Blue = black/zero clipped
        low_mask = work <= 0
        rgb[low_mask] = [30, 144, 255]
        # Red = saturated (16-bit >= 65000)
        if float(np.max(work)) > 100:
            high_mask = work >= 65000
            rgb[high_mask] = [255, 50, 50]
        pil_img = Image.fromarray(rgb, mode="RGB")
    else:
        pil_img = Image.fromarray(u8, mode="L")

    if zoom_mode != "center100" and w > max_width:
        new_h = max(1, int(h * (max_width / w)))
        pil_img = pil_img.resize((max_width, new_h), Image.Resampling.BILINEAR)

    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def toggle_reject_fits_file(file_path: str, base_folder: str) -> dict:
    p = Path(file_path)
    root = Path(base_folder)
    if not p.exists():
        return {"ok": False, "error": "File not found"}

    rej_dir = root / REJECTED_DIR_NAME
    if p.parent.name.lower() == REJECTED_DIR_NAME.lower():
        dest = root / p.name
        shutil.move(str(p), str(dest))
        return {"ok": True, "new_path": str(dest), "is_rejected": False}
    else:
        rej_dir.mkdir(parents=True, exist_ok=True)
        dest = rej_dir / p.name
        shutil.move(str(p), str(dest))
        return {"ok": True, "new_path": str(dest), "is_rejected": True}

def set_reject_state_batch(file_paths: list[str], base_folder: str, reject: bool = True) -> dict:
    root = Path(base_folder)
    rej_dir = root / REJECTED_DIR_NAME
    if reject:
        rej_dir.mkdir(parents=True, exist_ok=True)

    updated: list[dict] = []
    for raw_p in file_paths:
        p = Path(raw_p)
        if not p.exists() or not p.is_file():
            continue
        in_rej = p.parent.name.lower() == REJECTED_DIR_NAME.lower()
        if reject and not in_rej:
            dest = rej_dir / p.name
            shutil.move(str(p), str(dest))
            updated.append({"old_path": str(p), "new_path": str(dest), "is_rejected": True})
        elif not reject and in_rej:
            dest = root / p.name
            shutil.move(str(p), str(dest))
            updated.append({"old_path": str(p), "new_path": str(dest), "is_rejected": False})
    return {"ok": True, "updated": updated}

REF_PREFIXES = ("!REF_", "_REF_")

def _strip_ref_prefix(filename: str) -> str:
    for pref in REF_PREFIXES:
        if filename.startswith(pref):
            return filename[len(pref):]
    return filename

def toggle_reference_fits_file(file_path: str) -> dict:
    """
    Toggles the '!REF_' prefix on a FITS file so stacking tools (e.g. Siril)
    pick it first alphabetically as the alignment reference frame.
    Automatically strips any existing '!REF_' / '_REF_' prefix from peer files in the same folder.
    """
    p = Path(file_path)
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": "File not found"}

    parent = p.parent
    currently_ref = p.name.startswith(REF_PREFIXES)
    renames: list[dict] = []

    # 1. Strip any existing reference prefix from all files in the same directory
    for peer in sorted(parent.iterdir()):
        if not peer.is_file() or peer.suffix.lower() not in FITS_EXTENSIONS:
            continue
        if peer.name.startswith(REF_PREFIXES):
            clean_name = _strip_ref_prefix(peer.name)
            clean_dest = parent / clean_name
            if clean_dest.exists() and clean_dest != peer:
                return {"ok": False, "error": f"Cannot rename {peer.name}: {clean_name} already exists"}
            peer.rename(clean_dest)
            renames.append({
                "old_path": str(peer),
                "new_path": str(clean_dest),
                "new_filename": clean_dest.name,
                "is_manual_ref": False,
            })

    # 2. If the clicked file wasn't already the reference, apply '!REF_' to it now
    if not currently_ref:
        # Locate its current path (unchanged since it didn't have REF_PREFIXES)
        ref_dest = parent / f"!REF_{p.name}"
        if ref_dest.exists():
            return {"ok": False, "error": f"Target filename already exists: {ref_dest.name}"}
        p.rename(ref_dest)
        renames.append({
            "old_path": str(p),
            "new_path": str(ref_dest),
            "new_filename": ref_dest.name,
            "is_manual_ref": True,
        })

    return {"ok": True, "renames": renames}

def analyze_sensor_tilt(file_path: str) -> dict:
    """
    ASTAP / PixInsight AberrationInspector-style 3x3 sensor tilt & backfocus analysis.
    Measures HFR, eccentricity, and star count across 9 sensor regions.
    """
    p = Path(file_path)
    if not p.exists():
        return {"error": "FITS file not found"}

    with fits.open(p, memmap=False) as hdul:
        hdu = _get_first_image_hdu(hdul)
        img2d = _to_2d_luminance(hdu.data)
    if img2d is None:
        return {"error": "No 2D image data in this FITS file"}

    orig_h, orig_w = img2d.shape
    scale = 2 if min(orig_h, orig_w) > 2200 else 1
    work = np.ascontiguousarray(img2d[::scale, ::scale], dtype=np.float64)
    wh, ww = work.shape

    bkg = sep.Background(work, bw=64, bh=64, fw=3, fh=3)
    sub = work - bkg.back()
    thresh = 6.0 * bkg.globalrms

    objects = sep.extract(sub, thresh, minarea=5)
    if len(objects) == 0:
        return {"error": "No stars detected for tilt analysis"}

    valid = (objects["b"] > 0.4) & (objects["a"] < 25.0) & (objects["flag"] == 0)
    objs = objects[valid]
    if len(objs) < 15:
        return {"error": f"Too few valid stars detected ({len(objs)}) for reliable 3x3 tilt map"}

    # Keep top 800 unsaturated stars across the whole sensor
    order = np.argsort(objs["flux"])[::-1][:800]
    objs = objs[order]

    flux_r, flag = sep.flux_radius(
        sub,
        objs["x"],
        objs["y"],
        6.0 * objs["a"],
        0.5,
        normflux=objs["flux"],
        subpix=5,
    )
    good_mask = (flag == 0) & (flux_r > 0.3) & (flux_r < 20.0)
    objs = objs[good_mask]
    hfrs = flux_r[good_mask] * scale

    a = objs["a"]
    b = np.minimum(objs["b"], a)
    eccs = np.sqrt(np.maximum(0.0, 1.0 - (b / np.maximum(1e-6, a)) ** 2))

    region_names = [
        ["TL", "T", "TR"],
        ["L", "C", "R"],
        ["BL", "B", "BR"],
    ]
    regions = {}
    for r in range(3):
        y0, y1 = (r * wh) / 3.0, ((r + 1) * wh) / 3.0
        for c in range(3):
            x0, x1 = (c * ww) / 3.0, ((c + 1) * ww) / 3.0
            in_cell = (objs["x"] >= x0) & (objs["x"] < x1) & (objs["y"] >= y0) & (objs["y"] < y1)
            cnt = int(np.sum(in_cell))
            code = region_names[r][c]
            if cnt > 0:
                regions[code] = {
                    "code": code,
                    "stars": cnt,
                    "hfr": round(float(np.median(hfrs[in_cell])), 2),
                    "ecc": round(float(np.median(eccs[in_cell])), 2),
                }
            else:
                regions[code] = {"code": code, "stars": 0, "hfr": 0.0, "ecc": 0.0}

    corner_codes = ["TL", "TR", "BL", "BR"]
    corner_hfrs = [regions[k]["hfr"] for k in corner_codes if regions[k]["hfr"] > 0]
    center_hfr = regions["C"]["hfr"]

    if not corner_hfrs or center_hfr <= 0:
        return {"error": "Insufficient stars in center or corners to compute tilt"}

    min_corner = min(corner_hfrs)
    max_corner = max(corner_hfrs)
    mean_corner = sum(corner_hfrs) / len(corner_hfrs)

    # ASTAP-style corner-to-corner tilt percentage relative to center HFR
    tilt_pct = round(((max_corner - min_corner) / center_hfr) * 100.0, 1)
    # Field curvature / backfocus offset (corners average vs center)
    off_axis_pct = round(((mean_corner - center_hfr) / center_hfr) * 100.0, 1)

    if tilt_pct < 5.0:
        tilt_grade = "None / Negligible"
        tilt_level = "good"
    elif tilt_pct < 12.0:
        tilt_grade = "Mild Tilt"
        tilt_level = "watch"
    else:
        tilt_grade = "Severe Tilt"
        tilt_level = "high"

    worst_corner = max(corner_codes, key=lambda k: regions[k]["hfr"])
    best_corner = min(
        [k for k in corner_codes if regions[k]["hfr"] > 0],
        key=lambda k: regions[k]["hfr"],
    )

    advice = f"Best corner: {best_corner} ({regions[best_corner]['hfr']} px) • Worst corner: {worst_corner} ({regions[worst_corner]['hfr']} px)."
    if abs(off_axis_pct) > 15.0 and tilt_pct < 8.0:
        advice += f" Symmetric corner bloat ({off_axis_pct:+.1f}% vs center) suggests backfocus spacing adjustment."

    return {
        "filename": p.name,
        "width": orig_w,
        "height": orig_h,
        "regions": regions,
        "center_hfr": center_hfr,
        "min_corner_hfr": min_corner,
        "max_corner_hfr": max_corner,
        "tilt_pct": tilt_pct,
        "off_axis_pct": off_axis_pct,
        "tilt_grade": tilt_grade,
        "tilt_level": tilt_level,
        "worst_corner": worst_corner,
        "best_corner": best_corner,
        "advice": advice,
    }

def compute_fits_stats_and_histogram(file_path: str, bins: int = 64) -> dict:
    """Computes ADU statistics (min, max, median, std) and a normalized histogram for calibration QC."""
    p = Path(file_path)
    if not p.exists():
        return {"ok": False, "error": "File not found"}
    with fits.open(p, memmap=False) as hdul:
        hdu = _get_first_image_hdu(hdul)
        img2d = _to_2d_luminance(hdu.data)
    if img2d is None or img2d.size == 0:
        return {"ok": False, "error": "No 2D image data"}

    # Sample for fast response on large sensors
    sample = img2d[::4, ::4] if min(img2d.shape) > 800 else img2d
    v_min = float(np.min(sample))
    v_max = float(np.max(sample))
    v_med = float(np.median(sample))
    v_std = float(np.std(sample))

    # Detect bit depth range (assume 16-bit if values > 1.0, else normalized 0..1)
    hist_max = max(v_max, 1.0) if v_max > 1.0 else 1.0
    hist_min = min(v_min, 0.0)
    counts, _ = np.histogram(sample, bins=bins, range=(hist_min, hist_max))
    max_cnt = max(1, int(np.max(counts)))
    norm_counts = [round(int(c) / max_cnt, 4) for c in counts]

    # Clipping counts (16-bit typical thresholds)
    low_clip = int(np.sum(sample <= 0))
    high_clip = int(np.sum(sample >= 65000)) if v_max > 100 else 0
    total_px = int(sample.size)

    return {
        "ok": True,
        "min": round(v_min, 1),
        "max": round(v_max, 1),
        "median": round(v_med, 1),
        "std": round(v_std, 1),
        "hist_min": round(hist_min, 1),
        "hist_max": round(hist_max, 1),
        "bins": norm_counts,
        "low_clip_pct": round((low_clip / total_px) * 100.0, 2) if total_px else 0.0,
        "high_clip_pct": round((high_clip / total_px) * 100.0, 2) if total_px else 0.0,
    }