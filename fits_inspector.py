import io
from logging import root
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
from PIL import Image
import sep

FITS_EXTENSIONS = {".fits", ".fit", ".fts"}


def _to_2d_luminance(data: np.ndarray) -> np.ndarray:
    """Converts 2D mono/CFA or 3D RGB FITS arrays into a clean 2D float64 luminance plane."""
    arr = np.asarray(data, dtype=np.float64)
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
        hdu = next((h for h in hdul if h.data is not None), hdul[0])
        hdr = hdu.header
        img2d = _to_2d_luminance(hdu.data)

    star_count, hfr_px, ecc = _measure_stars_sep(img2d)
    sample = img2d[::4, ::4] if min(img2d.shape) > 600 else img2d
    sky_adu = round(float(np.median(sample)), 1)

    # Prefer header HFR if N.I.N.A. wrote it, otherwise use our SEP measurement
    hdr_hfr = hdr.get("HFR") or hdr.get("FWHM")
    final_hfr = round(float(hdr_hfr), 2) if isinstance(hdr_hfr, (int, float)) and hdr_hfr > 0 else hfr_px

    date_obs = str(hdr.get("DATE-OBS") or "")
    time_short = date_obs[11:19] if len(date_obs) >= 19 else date_obs

    return {
        "filename": file_path.name,
        "path": str(file_path),
        "is_rejected": is_rejected,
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
    }


def scan_fits_folder(folder_path: str) -> dict:
    root = Path(folder_path)
    if not root.exists() or not root.is_dir():
        return {"error": f"Folder not found: {folder_path}", "frames": []}

    frames: list[dict] = []
    # Scan active folder (and any Light/ filter subfolders, skipping calibration & _rejected)
    skip_dirs = {"dark", "darks", "bias", "biases", "flat", "flats", "master", "masters", "_rejected"}

    errors = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in FITS_EXTENSIONS:
            continue
        rel_parts = {part.lower() for part in p.relative_to(root).parts[:-1]}
        if rel_parts & skip_dirs:
            continue
        try:
            frames.append(inspect_single_fits_file(p, is_rejected=False))
        except Exception as exc:
            if len(errors) < 3:
                errors.append(f"{p.name}: {exc}")

    # Also list frames inside _rejected if present so user can inspect or restore them
    rej_dir = root / "_rejected"
    if rej_dir.exists() and rej_dir.is_dir():
        for p in sorted(rej_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in FITS_EXTENSIONS:
                try:
                    frames.append(inspect_single_fits_file(p, is_rejected=True))
                except Exception:
                    continue

    frames.sort(key=lambda f: (f["date_obs"] or f["filename"]))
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
) -> bytes:
    p = Path(file_path)
    with fits.open(p, memmap=False) as hdul:
        hdu = next((h for h in hdul if h.data is not None), hdul[0])
        img2d = _to_2d_luminance(hdu.data)

    safe_bg = float(np.clip(target_bg, 0.04, 0.60))
    h, w = img2d.shape
    if zoom_mode == "center100" and w > 700 and h > 500:
        cw, ch = min(w, 700), min(h, 500)
        y0, x0 = (h - ch) // 2, (w - cw) // 2
        crop = img2d[y0 : y0 + ch, x0 : x0 + cw]
        u8 = _compute_stf_stretch(crop, target_bg=safe_bg)
        pil_img = Image.fromarray(u8, mode="L")
    else:
        u8 = _compute_stf_stretch(img2d, target_bg=safe_bg)
        pil_img = Image.fromarray(u8, mode="L")
        if w > max_width:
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

    rej_dir = root / "_rejected"
    if p.parent.name == "_rejected":
        dest = root / p.name
        shutil.move(str(p), str(dest))
        return {"ok": True, "new_path": str(dest), "is_rejected": False}
    else:
        rej_dir.mkdir(parents=True, exist_ok=True)
        dest = rej_dir / p.name
        shutil.move(str(p), str(dest))
        return {"ok": True, "new_path": str(dest), "is_rejected": True}

def analyze_sensor_tilt(file_path: str) -> dict:
    """
    ASTAP / PixInsight AberrationInspector-style 3x3 sensor tilt & backfocus analysis.
    Measures HFR, eccentricity, and star count across 9 sensor regions.
    """
    p = Path(file_path)
    if not p.exists():
        return {"error": "FITS file not found"}

    with fits.open(p, memmap=False) as hdul:
        hdu = next((h for h in hdul if h.data is not None), hdul[0])
        img2d = _to_2d_luminance(hdu.data)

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