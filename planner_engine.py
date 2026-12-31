import csv
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid

from database import WELL_KNOWN_FRIENDLY_TARGETS, _normalize_lookup_key, get_target_type_acronym

OPENNGC_RAW_URL = "https://raw.githubusercontent.com/mattiaverga/OpenNGC/master/database_files/NGC.csv"
OPENNGC_ADDENDUM_URL = "https://raw.githubusercontent.com/mattiaverga/OpenNGC/master/database_files/addendum.csv"
SIMBAD_TAP_ENDPOINTS = (
    "https://simbad.cds.unistra.fr/simbad/sim-tap/sync",
    "https://simbad.u-strasbg.fr/simbad/sim-tap/sync",
)

SEVENTIMER_SEEING_ARCSEC = {
    1: '<0.5"',
    2: '0.5–0.75"',
    3: '0.75–1.0"',
    4: '1.0–1.5"',
    5: '1.5–2.0"',
    6: '2.0–2.5"',
    7: '2.5–3.0"',
    8: '>3.0"',
}

CARDINAL_POINTS_8 = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")

def _az_to_cardinal(az_deg: float) -> str:
    idx = int(((az_deg % 360.0) + 22.5) // 45.0) % 8
    return CARDINAL_POINTS_8[idx]

def _urlopen_with_ssl_fallback(req: urllib.request.Request, timeout: int = 25):
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as err:
        if isinstance(err.reason, ssl.SSLCertVerificationError):
            unverified_ctx = ssl._create_unverified_context()
            return urllib.request.urlopen(req, timeout=timeout, context=unverified_ctx)
        raise


@dataclass
class RigOpticalProfile:
    rig_id: int
    rig_name: str
    camera_name: str
    optic_name: str
    filter_name: str
    band_type: str
    is_mono: bool
    effective_focal_mm: float
    fov_w_arcmin: float
    fov_h_arcmin: float
    pixel_scale_arcsec: float
    is_optic_preferred: bool = False


@dataclass
class TargetRecommendation:
    rig: RigOpticalProfile
    canonical_name: str
    common_name: str
    target_type: str
    ra_deg: float
    dec_deg: float
    major_arcmin: float
    minor_arcmin: float
    preferred_band: str
    portfolio_status: str | None
    logged_hours: float
    score: float
    useful_hours: float
    max_alt_deg: float
    transit_utc_str: str 
    window_start_dt: datetime
    window_end_dt: datetime
    moon_sep_deg: float
    fov_fill_pct: float
    reason_summary: str
    is_suggested: bool = False
    channel_logged_hours: float = 0.0
    type_acronym: str = "DSO"
    rotation_angle: float = 0.0
    moon_warning: str = ""
    moon_risk_level: str = "safe"  # "safe", "watch", "high"
    current_alt_deg: float = 0.0
    current_az_deg: float = 0.0
    current_dir: str = ""
    recommended_binning: int = 1
    magnitude: float | None = None
    constellation: str = ""
    meridian_flip_needed: bool = False
    meridian_flip_note: str = ""
    alt_curve: list[dict] = None
    visible_sectors: list[str] = None  # Cardinal sectors where target spends >= 30 min above min_alt

def compute_rig_optical_profile(rig_row: dict) -> RigOpticalProfile:
    eff_focal = max(1.0, float(rig_row["focal_length_mm"]) * float(rig_row.get("reducer_factor", 1.0)))
    w_px = int(rig_row["sensor_width_px"])
    h_px = int(rig_row["sensor_height_px"])
    px_um = float(rig_row["pixel_size_um"])

    scale_arcsec = 206.2648 * px_um / eff_focal
    fov_w_arcmin = (w_px * scale_arcsec) / 60.0
    fov_h_arcmin = (h_px * scale_arcsec) / 60.0

    return RigOpticalProfile(
        rig_id=rig_row["id"],
        rig_name=rig_row["name"],
        camera_name=rig_row["camera_name"],
        optic_name=rig_row["optic_name"],
        filter_name=rig_row["filter_name"],
        band_type=rig_row["band_type"],
        is_mono=bool(rig_row["is_mono"]),
        effective_focal_mm=round(eff_focal, 1),
        fov_w_arcmin=round(fov_w_arcmin, 1),
        fov_h_arcmin=round(fov_h_arcmin, 1),
        pixel_scale_arcsec=round(scale_arcsec, 2),
        is_optic_preferred=bool(rig_row.get("is_optic_preferred", 0)),
    )


# =============================================================================
# CATALOG LOADERS
# =============================================================================
def download_openngc_catalog(dest_csv_path: Path) -> int:
    req = urllib.request.Request(OPENNGC_RAW_URL, headers={"User-Agent": "AstroLogbook/1.0"})
    with _urlopen_with_ssl_fallback(req, timeout=25) as resp:
        raw_bytes = resp.read()
    dest_csv_path.parent.mkdir(parents=True, exist_ok=True)
    dest_csv_path.write_bytes(raw_bytes)
    entries = load_openngc_catalog(dest_csv_path)
    return len(entries)


def _parse_hms_to_deg(hms: str) -> float | None:
    parts = hms.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        h = float(parts[0])
        m = float(parts[1])
        s = float(parts[2]) if len(parts) >= 3 else 0.0
        return round((abs(h) + m / 60.0 + s / 3600.0) * 15.0, 6)
    except ValueError:
        return None


def _parse_dms_to_deg(dms: str) -> float | None:
    txt = dms.strip()
    if not txt:
        return None
    sign = -1.0 if txt.startswith("-") else 1.0
    parts = txt.lstrip("+-").split(":")
    if len(parts) < 2:
        return None
    try:
        d = float(parts[0])
        m = float(parts[1])
        s = float(parts[2]) if len(parts) >= 3 else 0.0
        return round(sign * (d + m / 60.0 + s / 3600.0), 6)
    except ValueError:
        return None


def _map_openngc_type(code: str) -> tuple[str, str]:
    c = code.strip().upper()
    if c in ("G", "GPAIR", "GTRPL", "GGROUP"):
        return "Galaxy", "Broadband"
    if c in ("HII", "EMN", "NEB"):
        return "Emission Nebula", "Narrowband"
    if c == "PN":
        return "Planetary Nebula", "Dual-Band"
    if c == "SNR":
        return "Supernova Remnant", "Dual-Band"
    if c == "RFN":
        return "Reflection Nebula", "Broadband"
    if c in ("OCL", "GCL", "CL+N"):
        return "Cluster", "Broadband"
    return "Unknown", "Broadband"


def _parse_openngc_csv_text(csv_text: str, min_size_arcmin: float = 2.0) -> list[dict]:
    results: list[dict] = []
    reader = csv.DictReader(csv_text.splitlines(), delimiter=";")
    for row in reader:
        name_raw = (row.get("Name") or "").strip()
        if not name_raw:
            continue

        ra_deg = _parse_hms_to_deg(row.get("RA") or "")
        dec_deg = _parse_dms_to_deg(row.get("Dec") or "")
        if ra_deg is None or dec_deg is None:
            continue

        try:
            maj = float(row["MajAx"]) if (row.get("MajAx") or "").strip() else 0.0
            min_ax = float(row["MinAx"]) if (row.get("MinAx") or "").strip() else maj
        except ValueError:
            maj, min_ax = 0.0, 0.0

        if maj < min_size_arcmin:
            continue

        messier = (row.get("M") or "").strip()
        canonical = f"M {int(messier)}" if messier.isdigit() else name_raw
        common = (row.get("Common names") or "").split(",")[0].strip()
        if messier.isdigit() and not common:
            common = name_raw

        t_type, pref_band = _map_openngc_type(row.get("Type") or "")
        if t_type == "Unknown":
            continue

        mag_val = None
        for m_col in ("V-Mag", "B-Mag"):
            raw_m = (row.get(m_col) or "").strip()
            if raw_m:
                try:
                    mag_val = round(float(raw_m), 1)
                    break
                except ValueError:
                    pass
        const_str = (row.get("Const") or "").strip()

        results.append({
            "canonical_name": canonical,
            "common_name": common,
            "target_type": t_type,
            "ra_deg": ra_deg,
            "dec_deg": dec_deg,
            "major_arcmin": round(maj, 1),
            "minor_arcmin": round(max(1.0, min_ax), 1),
            "preferred_band": pref_band,
            "portfolio_status": None,
            "logged_hours": 0.0,
            "hours_by_filter": {},
            "magnitude": mag_val,
            "constellation": const_str,
            "meridian_flip_needed": False,
            "meridian_flip_note": "",
            "alt_curve": None
        })
    return results


def load_openngc_catalog(csv_path: Path, min_size_arcmin: float = 2.0) -> list[dict]:
    if not csv_path.exists():
        return []
    csv_text = csv_path.read_text(encoding="utf-8", errors="ignore")
    return _parse_openngc_csv_text(csv_text, min_size_arcmin=min_size_arcmin)


def _map_simbad_otype(otype: str) -> tuple[str, str]:
    ot = otype.strip()
    if ot in ("G", "GiG", "GiP", "BiC", "IG", "PaG", "Sy1", "Sy2", "LIN", "SBG", "H2G"):
        return "Galaxy", "Broadband"
    if ot in ("HII", "EmN", "Neb", "MoC", "Cld", "SFR"):
        return "Emission Nebula", "Narrowband"
    if ot == "PN":
        return "Planetary Nebula", "Dual-Band"
    if ot == "SNR":
        return "Supernova Remnant", "Dual-Band"
    if ot in ("RfN", "DNe"):
        return "Reflection Nebula", "Broadband"
    if ot in ("OpC", "GlC", "Cl*"):
        return "Cluster", "Broadband"
    return "Unknown", "Broadband"


def fetch_online_simbad_catalog(min_size_arcmin: float = 2.0, max_rows: int = 4500) -> list[dict]:
    adql = (
        f"SELECT TOP {int(max_rows)} main_id, otype, ra, dec, galdim_majaxis, galdim_minaxis "
        f"FROM basic "
        f"WHERE galdim_majaxis >= {float(min_size_arcmin)} "
        f"AND otype IN ('G','GiG','GiP','HII','EmN','Neb','PN','SNR','RfN','OpC','GlC')"
    )
    query_qs = urllib.parse.urlencode({
        "REQUEST": "doQuery",
        "LANG": "ADQL",
        "FORMAT": "json",
        "QUERY": adql,
    })

    for base_url in SIMBAD_TAP_ENDPOINTS:
        try:
            req = urllib.request.Request(
                f"{base_url}?{query_qs}",
                headers={"User-Agent": "AstroLogbook/1.0", "Accept": "application/json"},
            )
            with _urlopen_with_ssl_fallback(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            rows = payload.get("data", [])
            if rows:
                results: list[dict] = []
                for r in rows:
                    if len(r) < 6 or r[0] is None or r[2] is None or r[3] is None or r[4] is None:
                        continue
                    clean_name = " ".join(str(r[0]).split())
                    if clean_name.startswith("NAME "):
                        clean_name = clean_name[5:].strip()
                    t_type, pref_band = _map_simbad_otype(str(r[1] or ""))
                    if t_type == "Unknown":
                        continue
                    maj_val = float(r[4])
                    min_val = float(r[5]) if r[5] is not None else maj_val
                    results.append({
                        "canonical_name": clean_name,
                        "common_name": "",
                        "target_type": t_type,
                        "ra_deg": round(float(r[2]), 6),
                        "dec_deg": round(float(r[3]), 6),
                        "major_arcmin": round(maj_val, 1),
                        "minor_arcmin": round(max(1.0, min_val), 1),
                        "preferred_band": pref_band,
                        "portfolio_status": None,
                        "logged_hours": 0.0,
                        "hours_by_filter": {},
                    })
                if results:
                    return results
        except Exception:
            continue

    combined: list[dict] = []
    for url in (OPENNGC_RAW_URL, OPENNGC_ADDENDUM_URL):
        req = urllib.request.Request(url, headers={"User-Agent": "AstroLogbook/1.0"})
        with _urlopen_with_ssl_fallback(req, timeout=15) as resp:
            txt = resp.read().decode("utf-8", errors="ignore")
        combined.extend(_parse_openngc_csv_text(txt, min_size_arcmin=min_size_arcmin))

    return combined


# =============================================================================
# SPHERICAL ASTRONOMY, MOON PHASE, WEATHER, 7TIMER SEEING & DSS2 SKY CUTOUT
# =============================================================================
def _julian_date(dt_utc: datetime) -> float:
    y = dt_utc.year
    m = dt_utc.month
    d = dt_utc.day + (dt_utc.hour + (dt_utc.minute + dt_utc.second / 60.0) / 60.0) / 24.0
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + (a // 4)
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5


def _gmst_deg(jd: float) -> float:
    t = (jd - 2451545.0) / 36525.0
    gmst = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * (t ** 2)
        - (t ** 3) / 38710000.0
    )
    return gmst % 360.0


def _alt_az_deg(ra_deg: float, dec_deg: float, lat_deg: float, lon_deg: float, jd: float) -> tuple[float, float]:
    lst = (_gmst_deg(jd) + lon_deg) % 360.0
    ha = math.radians((lst - ra_deg) % 360.0)
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)

    sin_alt = math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(ha)
    sin_alt = max(-1.0, min(1.0, sin_alt))
    alt = math.asin(sin_alt)

    cos_az = (math.sin(dec) - math.sin(alt) * math.sin(lat)) / max(1e-9, math.cos(alt) * math.cos(lat))
    cos_az = max(-1.0, min(1.0, cos_az))
    az = math.acos(cos_az)
    if math.sin(ha) > 0:
        az = 2.0 * math.pi - az

    return math.degrees(alt), math.degrees(az)


def _sun_ra_dec_deg(jd: float) -> tuple[float, float]:
    n = jd - 2451545.0
    l = (280.460 + 0.9856474 * n) % 360.0
    g = math.radians((357.528 + 0.9856003 * n) % 360.0)
    lam = math.radians((l + 1.915 * math.sin(g) + 0.020 * math.sin(2.0 * g)) % 360.0)
    eps = math.radians(23.439 - 0.0000004 * n)

    ra = math.degrees(math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))) % 360.0
    dec = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
    return ra, dec


def _moon_ra_dec_and_illum(jd: float) -> tuple[float, float, float]:
    d = jd - 2451543.5
    n = math.radians((125.1228 - 0.0529538083 * d) % 360.0)
    i = math.radians(5.1454)
    w = math.radians((318.0634 + 0.1643573223 * d) % 360.0)
    a = 60.2666
    e = 0.054900
    m = math.radians((115.3654 + 13.0649929509 * d) % 360.0)

    e_anom = m + e * math.sin(m) * (1.0 + e * math.cos(m))
    xv = a * (math.cos(e_anom) - e)
    yv = a * (math.sqrt(1.0 - e * e) * math.sin(e_anom))
    v = math.atan2(yv, xv)
    r = math.sqrt(xv * xv + yv * yv)

    xh = r * (math.cos(n) * math.cos(v + w) - math.sin(n) * math.sin(v + w) * math.cos(i))
    yh = r * (math.sin(n) * math.cos(v + w) + math.cos(n) * math.sin(v + w) * math.cos(i))
    zh = r * (math.sin(v + w) * math.sin(i))

    lon_ecl = math.atan2(yh, xh)
    lat_ecl = math.atan2(zh, math.sqrt(xh * xh + yh * yh))

    eps = math.radians(23.4393 - 3.563e-7 * d)
    xe = math.cos(lon_ecl) * math.cos(lat_ecl)
    ye = math.sin(lon_ecl) * math.cos(lat_ecl) * math.cos(eps) - math.sin(lat_ecl) * math.sin(eps)
    ze = math.sin(lon_ecl) * math.cos(lat_ecl) * math.sin(eps) + math.sin(lat_ecl) * math.cos(eps)

    ra = math.degrees(math.atan2(ye, xe)) % 360.0
    dec = math.degrees(math.asin(max(-1.0, min(1.0, ze))))

    sun_ra, sun_dec = _sun_ra_dec_deg(jd)
    elong = _angular_separation_deg(ra, dec, sun_ra, sun_dec)
    illum_pct = round(50.0 * (1.0 - math.cos(math.radians(elong))), 1)
    return ra, dec, illum_pct


def _angular_separation_deg(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    r1, d1 = math.radians(ra1), math.radians(dec1)
    r2, d2 = math.radians(ra2), math.radians(dec2)
    cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(r1 - r2)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def _fetch_7timer_series(lat: float, lon: float) -> tuple[datetime | None, list[dict]]:
    """Fetches raw 7Timer! ASTRO dataseries once so all 3 covered nights reuse it."""
    try:
        params = urllib.parse.urlencode({
            "lon": round(lon, 4),
            "lat": round(lat, 4),
            "ac": 0,
            "unit": "metric",
            "output": "json",
            "tzshift": 0,
        })
        url = f"https://www.7timer.info/bin/astro.php?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "AstroLogbook/1.0"})
        with _urlopen_with_ssl_fallback(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        init_str = str(payload.get("init") or "").strip()
        series = payload.get("dataseries") or []
        if len(init_str) < 10 or not series:
            return None, []
        init_dt = datetime.strptime(init_str[:10], "%Y%m%d%H").replace(tzinfo=timezone.utc)
        return init_dt, series
    except Exception:
        return None, []


def _extract_seeing_for_night(night_date_str: str, init_dt: datetime | None, series: list[dict]) -> dict:
    if not init_dt or not series:
        return {"available": False, "summary": "Offline / Unavailable"}

    dt_target_start = datetime.strptime(night_date_str, "%Y-%m-%d").replace(hour=18, tzinfo=timezone.utc)
    dt_target_end = dt_target_start + timedelta(hours=12)

    seeing_vals: list[int] = []
    transp_vals: list[int] = []
    for pt in series:
        tp = int(pt.get("timepoint", 0))
        pt_dt = init_dt + timedelta(hours=tp)
        if dt_target_start <= pt_dt <= dt_target_end:
            s_val = pt.get("seeing")
            t_val = pt.get("transparency")
            if isinstance(s_val, (int, float)) and 1 <= int(s_val) <= 8:
                seeing_vals.append(int(s_val))
            if isinstance(t_val, (int, float)) and 1 <= int(t_val) <= 8:
                transp_vals.append(int(t_val))

    if not seeing_vals:
        return {"available": False, "summary": "Out of 3-day range"}

    avg_seeing_idx = max(1, min(8, round(sum(seeing_vals) / len(seeing_vals))))
    seeing_arcsec = SEVENTIMER_SEEING_ARCSEC.get(avg_seeing_idx, '1.0–1.5"')
    seeing_quality = "Sharp" if avg_seeing_idx <= 3 else ("Average" if avg_seeing_idx <= 5 else "Soft")

    avg_transp_idx = max(1, min(8, round(sum(transp_vals) / len(transp_vals)))) if transp_vals else 5
    if avg_transp_idx >= 7:
        transp_label = "Excellent"
    elif avg_transp_idx >= 5:
        transp_label = "Good"
    elif avg_transp_idx >= 3:
        transp_label = "Moderate"
    else:
        transp_label = "Poor"

    return {
        "available": True,
        "seeing_index": avg_seeing_idx,
        "seeing_arcsec": seeing_arcsec,
        "seeing_quality": seeing_quality,
        "transparency_index": avg_transp_idx,
        "transparency_label": transp_label,
    }


def fetch_astro_seeing_forecast(night_date_str: str, lat: float, lon: float) -> dict:
    init_dt, series = _fetch_7timer_series(lat, lon)
    return _extract_seeing_for_night(night_date_str, init_dt, series)


def _deg_to_compass(deg: float | None) -> str | None:
    if deg is None:
        return None
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) // 45) % 8]


def _summarize_single_night_weather(
    night_dt: datetime,
    times: list,
    clouds: list,
    temps: list,
    winds: list,
    hums: list,
    dews: list,
    seeing_info: dict,
    lat: float,
    lon: float,
    gusts: list | None = None,
    wind_dirs: list | None = None,
    precip_probs: list | None = None,
    precips: list | None = None,
) -> dict:
    d_str = night_dt.strftime("%Y-%m-%d")
    next_d_str = (night_dt + timedelta(days=1)).strftime("%Y-%m-%d")

    gusts = gusts or []
    wind_dirs = wind_dirs or []
    precip_probs = precip_probs or []
    precips = precips or []

    night_clouds, night_temps, night_winds, night_hums, dew_spreads = [], [], [], [], []
    night_gusts, night_dirs, night_p_probs, night_precips = [], [], [], []
    hourly_cloud_map: dict[str, int] = {}

    for idx, t_str in enumerate(times):
        if (t_str.startswith(d_str) and int(t_str[11:13]) >= 18) or (
            t_str.startswith(next_d_str) and int(t_str[11:13]) <= 5
        ):
            c_val = clouds[idx] if idx < len(clouds) else None
            tmp_val = temps[idx] if idx < len(temps) else None
            w_val = winds[idx] if idx < len(winds) else None
            h_val = hums[idx] if idx < len(hums) else None
            d_val = dews[idx] if idx < len(dews) else None
            g_val = gusts[idx] if idx < len(gusts) else None
            wd_val = wind_dirs[idx] if idx < len(wind_dirs) else None
            pp_val = precip_probs[idx] if idx < len(precip_probs) else None
            pr_val = precips[idx] if idx < len(precips) else None

            if c_val is not None:
                night_clouds.append(float(c_val))
                hourly_cloud_map[t_str[11:16]] = int(round(float(c_val)))
            if tmp_val is not None:
                night_temps.append(float(tmp_val))
            if w_val is not None:
                night_winds.append(float(w_val))
            if h_val is not None:
                night_hums.append(float(h_val))
            if tmp_val is not None and d_val is not None:
                dew_spreads.append(float(tmp_val) - float(d_val))
            if g_val is not None:
                night_gusts.append(float(g_val))
            if wd_val is not None:
                night_dirs.append(float(wd_val))
            if pp_val is not None:
                night_p_probs.append(float(pp_val))
            if pr_val is not None:
                night_precips.append(float(pr_val))

    ns = get_night_summary(d_str, lat, lon)
    moon_obj = {
        "illum_pct": ns["moon_illum_pct"],
        "is_waxing": ns["moon_is_waxing"],
        "age_days": ns["moon_age_days"],
        "phase_name": ns["moon_phase_name"],
    }
    dark_obj = {
        "dark_start_utc": ns["dark_start_utc"],
        "dark_end_utc": ns["dark_end_utc"],
        "dark_hours": ns["dark_hours"],
    }

    if not night_clouds:
        return {
            "date": d_str,
            "day_short": night_dt.strftime("%a %d %b"),
            "available": False,
            "summary": "Out of forecast range",
            "seeing": seeing_info,
            "moon": moon_obj,
            "night_summary": dark_obj,
            "hourly_cloud_map": hourly_cloud_map,
        }

    avg_cloud = round(sum(night_clouds) / len(night_clouds))
    min_temp = round(min(night_temps), 1) if night_temps else None
    max_wind = round(max(night_winds)) if night_winds else None
    max_gust = round(max(night_gusts)) if night_gusts else None
    max_hum = round(max(night_hums)) if night_hums else None
    min_dew_margin = round(min(dew_spreads), 1) if dew_spreads else None
    max_precip_prob = round(max(night_p_probs)) if night_p_probs else None
    total_precip_mm = round(sum(night_precips), 1) if night_precips else None

    # Direcția dominantă (cea mai frecventă din cele 8 sectoare de busolă)
    compass_list = [_deg_to_compass(d) for d in night_dirs if d is not None]
    wind_dir_label = max(set(compass_list), key=compass_list.count) if compass_list else None

    if min_dew_margin is None:
        dew_risk = "Unknown"
    elif min_dew_margin <= 2.0:
        dew_risk = "High Risk"
    elif min_dew_margin <= 3.5:
        dew_risk = "Watch"
    else:
        dew_risk = "Safe"

    if avg_cloud <= 15:
        sky_label = "Clear Sky"
    elif avg_cloud <= 35:
        sky_label = "Mostly Clear"
    elif avg_cloud <= 65:
        sky_label = "Partly Cloudy"
    else:
        sky_label = "Overcast"

    return {
        "date": d_str,
        "day_short": night_dt.strftime("%a %d %b"),
        "available": True,
        "sky_label": sky_label,
        "cloud_pct": avg_cloud,
        "min_temp_c": min_temp,
        "max_wind_kmh": max_wind,
        "max_gust_kmh": max_gust,
        "wind_dir_label": wind_dir_label,
        "max_humidity_pct": max_hum,
        "dew_margin_c": min_dew_margin,
        "dew_risk": dew_risk,
        "max_precip_prob": max_precip_prob,
        "total_precip_mm": total_precip_mm,
        "seeing": seeing_info,
        "moon": moon_obj,
        "night_summary": dark_obj,
        "hourly_clouds": hourly_cloud_map,
    }

def fetch_night_weather_forecast(night_date_str: str, lat: float, lon: float, days: int = 7) -> dict:
    try:
        dt_start = datetime.strptime(night_date_str, "%Y-%m-%d")
        dt_end = dt_start + timedelta(days=days)
        params = urllib.parse.urlencode({
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "hourly": "cloud_cover,temperature_2m,wind_speed_10m,wind_gusts_10m,wind_direction_10m,relative_humidity_2m,dew_point_2m,precipitation_probability,precipitation",
            "start_date": dt_start.strftime("%Y-%m-%d"),
            "end_date": dt_end.strftime("%Y-%m-%d"),
            "timezone": "auto",
        })
        url = f"https://api.open-meteo.com/v1/forecast?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "AstroLogbook/1.0"})
        with _urlopen_with_ssl_fallback(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        hourly = data.get("hourly", {})
        times = hourly.get("time", [])
        clouds = hourly.get("cloud_cover", [])
        temps = hourly.get("temperature_2m", [])
        winds = hourly.get("wind_speed_10m", [])
        hums = hourly.get("relative_humidity_2m", [])
        dews = hourly.get("dew_point_2m", [])
        gusts = hourly.get("wind_gusts_10m", [])
        wind_dirs = hourly.get("wind_direction_10m", [])
        precip_probs = hourly.get("precipitation_probability", [])
        precips = hourly.get("precipitation", [])

        st_init, st_series = _fetch_7timer_series(lat, lon)

        outlook_7d: list[dict] = []
        for offset in range(days):
            cur_dt = dt_start + timedelta(days=offset)
            cur_str = cur_dt.strftime("%Y-%m-%d")
            seeing_obj = _extract_seeing_for_night(cur_str, st_init, st_series)
            day_report = _summarize_single_night_weather(
                cur_dt, times, clouds, temps, winds, hums, dews, seeing_obj, lat, lon,
                gusts=gusts,
                wind_dirs=wind_dirs,
                precip_probs=precip_probs,
                precips=precips,
            )
            outlook_7d.append(day_report)

        if not outlook_7d or not outlook_7d[0].get("available"):
            return {"available": False, "summary": "Out of forecast range", "outlook_7d": outlook_7d}

        primary = dict(outlook_7d[0])
        primary["outlook_7d"] = outlook_7d
        return primary
    except Exception:
        return {"available": False, "summary": "Offline / Unavailable", "outlook_7d": []}

def fetch_dss2_sky_cutout_bytes(ra_deg: float, dec_deg: float, fov_deg: float, width: int = 320, height: int = 220) -> bytes | None:
    try:
        params = urllib.parse.urlencode({
            "hips": "CDS/P/DSS2/color",
            "ra": round(ra_deg, 5),
            "dec": round(dec_deg, 5),
            "fov": round(fov_deg, 4),
            "width": width,
            "height": height,
            "format": "png",
        })
        url = f"https://alasky.cds.unistra.fr/hips-image-services/hips2fits?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": "AstroLogbook/1.0"})
        with _urlopen_with_ssl_fallback(req, timeout=6) as resp:
            return resp.read()
    except Exception:
        return None

def _local_tz():
    return datetime.now().astimezone().tzinfo or timezone.utc

def _infer_target_size_and_band(target_type: str) -> tuple[float, float, str]:
    t = target_type.lower()
    if "exoplanet" in t or "star" in t:
        return 1.0, 1.0, "Broadband"
    if "galaxy" in t:
        return 14.0, 7.0, "Broadband"
    if "planetary" in t:
        return 4.0, 4.0, "Dual-Band"
    if "reflection" in t:
        return 25.0, 18.0, "Broadband"
    if "supernova" in t:
        return 45.0, 20.0, "Dual-Band"
    if "cluster" in t:
        return 22.0, 22.0, "Broadband"
    return 45.0, 30.0, "Narrowband"


def build_candidate_pool(catalog_entries: list[dict], portfolio_rows: list[dict]) -> list[dict]:
    pool: dict[str, dict] = {}

    for item in catalog_entries:
        entry = dict(item)
        entry.setdefault("hours_by_filter", {})
        norm_key = _normalize_lookup_key(item["canonical_name"]).lower()
        known = WELL_KNOWN_FRIENDLY_TARGETS.get(norm_key.upper())
        if known and not entry.get("common_name"):
            entry["common_name"] = known[0]
        pool[norm_key] = entry

    for p in portfolio_rows:
        norm_key = _normalize_lookup_key(p["canonical_name"]).lower()
        status = p.get("status", "In Progress")
        logged_h = float(p.get("total_hours", 0.0))
        hours_by_flt = dict(p.get("hours_by_filter") or {})
        known = WELL_KNOWN_FRIENDLY_TARGETS.get(norm_key.upper())

        if norm_key in pool:
            pool[norm_key]["portfolio_status"] = status
            pool[norm_key]["logged_hours"] = logged_h
            pool[norm_key]["hours_by_filter"] = hours_by_flt
            if p.get("common_name"):
                pool[norm_key]["common_name"] = p["common_name"]
            elif known and not pool[norm_key].get("common_name"):
                pool[norm_key]["common_name"] = known[0]
            if p.get("target_type") and p["target_type"] != "Unknown":
                pool[norm_key]["target_type"] = p["target_type"]
            if p.get("ra_deg") is not None:
                pool[norm_key]["ra_deg"] = float(p["ra_deg"])
            if p.get("dec_deg") is not None:
                pool[norm_key]["dec_deg"] = float(p["dec_deg"])
        else:
            if p.get("ra_deg") is None or p.get("dec_deg") is None:
                continue
            t_type = p.get("target_type") or (known[1] if known else "Unknown")
            c_name = p.get("common_name") or (known[0] if known else "")
            maj, min_ax, band = _infer_target_size_and_band(t_type)
            pool[norm_key] = {
                "canonical_name": p["canonical_name"].strip(),
                "common_name": c_name,
                "target_type": t_type,
                "ra_deg": float(p["ra_deg"]),
                "dec_deg": float(p["dec_deg"]),
                "major_arcmin": maj,
                "minor_arcmin": min_ax,
                "preferred_band": band,
                "portfolio_status": status,
                "logged_hours": logged_h,
                "hours_by_filter": hours_by_flt,
            }

    return list(pool.values())


def _evaluate_moon_proximity_warning(
    moon_sep: float,
    moon_illum: float,
    is_nb_rig: bool,
    flt_upper: str,
) -> tuple[str, str]:
    """
    Evaluates lunar glare risk based on Moon illumination %, angular separation, and filter bandpass.
    Returns (risk_level, warning_message) where risk_level is 'safe', 'watch', or 'high'.
    """
    if moon_illum < 35.0:
        return "safe", ""

    # Very close to any illuminated Moon (< 30 deg) causes internal reflections and strong gradients
    if moon_sep < 30.0 and moon_illum >= 45.0:
        return (
            "high",
            f"Moon proximity alert: only {moon_sep:.0f}° from a {moon_illum:.0f}% Moon (heavy sky background & reflections).",
        )

    # Bright Moon (> 65%)
    if moon_illum >= 65.0:
        if not is_nb_rig:
            if moon_sep < 65.0:
                return (
                    "high",
                    f"Bright Moon glare: {moon_sep:.0f}° from a {moon_illum:.0f}% Moon on Broadband — strong gradients & low contrast.",
                )
            if moon_sep < 90.0:
                return (
                    "watch",
                    f"Bright Moon ({moon_illum:.0f}%) at {moon_sep:.0f}°: expect moderate skyglow on Broadband.",
                )
        else:
            if flt_upper in ("OIII", "O3") and moon_sep < 60.0:
                return (
                    "high",
                    f"OIII Moon warning: {moon_sep:.0f}° from a {moon_illum:.0f}% Moon — OIII continuum is heavily affected by moonlight.",
                )
            if moon_sep < 45.0:
                return (
                    "watch",
                    f"Close to bright Moon ({moon_illum:.0f}% @ {moon_sep:.0f}°): Narrowband helps, but watch for gradients.",
                )
    elif moon_illum >= 45.0 and not is_nb_rig and moon_sep < 50.0:
        return (
            "watch",
            f"Moderate Moon ({moon_illum:.0f}%) at {moon_sep:.0f}°: Broadband contrast may be reduced.",
        )

    return "safe", ""

def get_night_summary(night_date_str: str, lat_deg: float, lon_deg: float) -> dict:
    local_tz = _local_tz()
    base_dt = datetime.strptime(night_date_str, "%Y-%m-%d").replace(hour=12, minute=0, tzinfo=timezone.utc)
    solar_midnight = base_dt + timedelta(hours=12.0 - lon_deg / 15.0)
    start_dt = solar_midnight - timedelta(hours=6.5)

    dark_timestamps: list[datetime] = []
    for step in range(53):
        dt = start_dt + timedelta(minutes=15 * step)
        jd = _julian_date(dt)
        s_ra, s_dec = _sun_ra_dec_deg(jd)
        s_alt, _ = _alt_az_deg(s_ra, s_dec, lat_deg, lon_deg, jd)
        if s_alt <= -18.0:
            dark_timestamps.append(dt)

    mid_jd = _julian_date(solar_midnight)
    moon_ra, moon_dec, moon_illum = _moon_ra_dec_and_illum(mid_jd)
    _, _, moon_illum_next = _moon_ra_dec_and_illum(mid_jd + 0.25)
    sun_ra_mid, _ = _sun_ra_dec_deg(mid_jd)

    is_waxing = moon_illum_next >= moon_illum
    elong = (moon_ra - sun_ra_mid) % 360.0
    moon_age_days = round((elong / 360.0) * 29.53, 1)

    if moon_illum < 3.0:
        phase_name = "New Moon"
    elif moon_illum < 45.0:
        phase_name = "Waxing Crescent" if is_waxing else "Waning Crescent"
    elif moon_illum <= 55.0:
        phase_name = "First Quarter" if is_waxing else "Last Quarter"
    elif moon_illum < 97.0:
        phase_name = "Waxing Gibbous" if is_waxing else "Waning Gibbous"
    else:
        phase_name = "Full Moon"

    if dark_timestamps:
        dark_start = dark_timestamps[0].astimezone(local_tz).strftime("%H:%M")
        dark_end = dark_timestamps[-1].astimezone(local_tz).strftime("%H:%M")
        dark_hours = round(len(dark_timestamps) * 0.25, 2)
    else:
        dark_start = "None"
        dark_end = "None"
        dark_hours = 0.0

    return {
        "night_date": night_date_str,
        "dark_timestamps": dark_timestamps,
        "dark_start_utc": dark_start,
        "dark_end_utc": dark_end,
        "dark_hours": dark_hours,
        "moon_ra": moon_ra,
        "moon_dec": moon_dec,
        "moon_illum_pct": moon_illum,
        "moon_is_waxing": is_waxing,
        "moon_age_days": moon_age_days,
        "moon_phase_name": phase_name,
    }

def _compute_meridian_transit_dt(ra_deg: float, lon_deg: float, ref_start_dt: datetime) -> datetime:
    """Computes the exact UTC datetime (to the minute) when the target crosses the local meridian (LST == RA)."""
    jd0 = _julian_date(ref_start_dt)
    lst0 = (_gmst_deg(jd0) + lon_deg) % 360.0
    delta_deg = (ra_deg - lst0) % 360.0
    hours_to_transit = delta_deg / (360.985647 / 24.0)
    return ref_start_dt + timedelta(hours=hours_to_transit)


def score_candidate_for_rig(
    rig: RigOpticalProfile,
    c: dict,
    useful_hours: float,
    max_alt: float,
    transit_str: str,
    win_start: datetime,
    win_end: datetime,
    moon_sep: float,
    moon_illum: float,
    min_alt_deg: float,
    is_suggested: bool = False,
    current_alt: float = 0.0,
    current_az: float = 0.0,
    current_dir: str = "",
    meridian_flip_needed: bool = False,
    meridian_flip_note: str = "",
    alt_curve: list[dict] = None,
    visible_sectors: list[str] = None,
) -> TargetRecommendation:
    fov_diag = math.hypot(rig.fov_w_arcmin, rig.fov_h_arcmin)
    fov_min_side = min(rig.fov_w_arcmin, rig.fov_h_arcmin)
    rig_band = rig.band_type.lower()
    flt_upper = (rig.filter_name or "").strip().upper()
    reasons: list[str] = []

    dur_score = min(28.0, useful_hours * 4.5)
    alt_score = min(12.0, max(0.0, (max_alt - min_alt_deg) / 5.0))
    score = dur_score + alt_score

    rec_bin = 1
    obj_maj = max(0.5, float(c["major_arcmin"]))
    t_type_low = (c.get("target_type") or "").lower()
    if rig.pixel_scale_arcsec < 0.85 and "planetary" not in t_type_low and "star" not in t_type_low and obj_maj >= 6.0:
        rec_bin = 2
    eff_scale = round(rig.pixel_scale_arcsec * rec_bin, 2)
    if rec_bin > 1:
        reasons.append(f"Rec Bin {rec_bin}×{rec_bin} ({eff_scale}\"/px)")

    fill_ratio = obj_maj / max(1.0, fov_min_side)
    fill_pct = round(min(200.0, fill_ratio * 100.0), 0)

    if 0.25 <= fill_ratio <= 1.15:
        fov_score = 40.0
        reasons.append(f"Ideal framing ({int(fill_pct)}% FOV)")
    elif 0.12 <= fill_ratio < 0.25 or 1.15 < fill_ratio <= 1.65:
        fov_score = 26.0
        reasons.append(f"Good framing ({int(fill_pct)}% FOV)")
    elif obj_maj < fov_diag * 0.06:
        fov_score = 6.0
        reasons.append("Small target for wide FOV")
    else:
        fov_score = 12.0
        reasons.append("Mosaic / cropped framing")
    score += fov_score

    pref_band = c["preferred_band"].lower()
    is_nb_rig = ("narrow" in rig_band) or ("dual" in rig_band) or flt_upper in ("HA", "OIII", "SII")
    is_nb_target = ("narrow" in pref_band) or ("dual" in pref_band)

    if is_nb_rig and is_nb_target:
        if flt_upper in ("OIII", "O3") and moon_illum > 65.0 and moon_sep < 65.0:
            band_score = 6.0
            reasons.append(f"OIII near Moon ({moon_illum:.0f}%)")
        else:
            band_score = 20.0
            reasons.append(f"{rig.filter_name} matches emission")
    elif (not is_nb_rig) and (not is_nb_target):
        if moon_illum > 60.0 and moon_sep < 65.0:
            band_score = -15.0
            reasons.append(f"Moon glare ({moon_illum:.0f}% @ {moon_sep:.0f}°)")
        elif moon_illum > 75.0:
            band_score = 2.0
            reasons.append("Bright Moon for broadband")
        else:
            band_score = 18.0
            reasons.append("Dark sky broadband")
    elif is_nb_rig and (not is_nb_target):
        band_score = 4.0
    else:
        band_score = 10.0
    score += band_score

    moon_risk_level, moon_warning = _evaluate_moon_proximity_warning(
        moon_sep=moon_sep,
        moon_illum=moon_illum,
        is_nb_rig=is_nb_rig,
        flt_upper=flt_upper,
    )

    status = c.get("portfolio_status")
    logged_h = float(c.get("logged_hours", 0.0))
    hours_by_flt: dict[str, float] = c.get("hours_by_filter") or {}
    ch_hours = float(hours_by_flt.get(flt_upper, 0.0))

    if status and rig.is_mono and flt_upper and flt_upper != "NO FILTER":
        if logged_h > 0 and ch_hours < (logged_h / max(1, len(hours_by_flt))):
            score += 6.0
            reasons.append(f"Needs {rig.filter_name} ({ch_hours:.1f}h / {logged_h:.1f}h total)")
        else:
            reasons.append(f"{rig.filter_name}: {ch_hours:.1f}h logged")
    elif status:
        reasons.append(f"Portfolio: {logged_h:.1f}h")

    return TargetRecommendation(
        rig=rig,
        canonical_name=c["canonical_name"],
        common_name=c["common_name"],
        target_type=c["target_type"],
        ra_deg=c["ra_deg"],
        dec_deg=c["dec_deg"],
        major_arcmin=c["major_arcmin"],
        minor_arcmin=c["minor_arcmin"],
        preferred_band=c["preferred_band"],
        portfolio_status=status,
        logged_hours=logged_h,
        score=round(score, 1),
        useful_hours=round(useful_hours, 2),
        max_alt_deg=max_alt,
        current_alt_deg=current_alt,
        current_az_deg=current_az,
        current_dir=current_dir,
        transit_utc_str=transit_str,
        window_start_dt=win_start,
        window_end_dt=win_end,
        moon_sep_deg=moon_sep,
        fov_fill_pct=fill_pct,
        recommended_binning=rec_bin,
        reason_summary=" • ".join(reasons),
        is_suggested=is_suggested,
        channel_logged_hours=ch_hours,
        type_acronym=get_target_type_acronym(c["target_type"]),
        moon_warning=moon_warning,
        moon_risk_level=moon_risk_level,
        magnitude=c.get("magnitude"),
        constellation=c.get("constellation", ""),
        meridian_flip_needed=meridian_flip_needed,
        meridian_flip_note=meridian_flip_note,
        alt_curve=alt_curve or [],
        visible_sectors=visible_sectors or [],
    )


def evaluate_all_visible_targets(
    rigs: list[RigOpticalProfile],
    candidates: list[dict],
    night_info: dict,
    lat_deg: float,
    lon_deg: float,
    min_alt_deg: float = 25.0,
    top_n_per_rig: int = 5,
    hourly_cloud_map: dict[str, int] | None = None,
    horizon_profile: dict[str, float | None] | None = None,
) -> tuple[list[TargetRecommendation], dict[tuple[int, str], TargetRecommendation]]:
    dark_ts: list[datetime] = night_info["dark_timestamps"]
    if not dark_ts or not candidates or not rigs:
        return [], {}

    local_tz = _local_tz()
    moon_ra = night_info["moon_ra"]
    moon_dec = night_info["moon_dec"]
    moon_illum = night_info["moon_illum_pct"]
    cloud_map = hourly_cloud_map or {}

    has_custom_horizon = bool(
        isinstance(horizon_profile, dict)
        and any(v is not None and v != "" for v in horizon_profile.values())
    )

    now_utc = datetime.now(timezone.utc)
    now_jd = _julian_date(now_utc)

    night_date_str = night_info.get("night_date") or dark_ts[0].astimezone(local_tz).strftime("%Y-%m-%d")
    base_night_local = datetime.strptime(night_date_str, "%Y-%m-%d").replace(hour=18, minute=0, tzinfo=local_tz)
    hourly_grid: list[tuple[str, float, float, int | None]] = []
    for h_off in range(13):
        h_dt_local = base_night_local + timedelta(hours=h_off)
        h_lbl = h_dt_local.strftime("%H:%M")
        h_jd = _julian_date(h_dt_local.astimezone(timezone.utc))
        m_ra_h, m_dec_h, _ = _moon_ra_dec_and_illum(h_jd)
        m_alt_h, _ = _alt_az_deg(m_ra_h, m_dec_h, lat_deg, lon_deg, h_jd)
        hourly_grid.append((h_lbl, h_jd, round(m_alt_h, 1), cloud_map.get(h_lbl)))

    vis_cache = []
    for c in candidates:
        ra = c["ra_deg"]
        dec = c["dec_deg"]
        above_timestamps: list[datetime] = []
        sector_counts: dict[str, int] = {}
        max_alt = -90.0

        for dt in dark_ts:
            jd = _julian_date(dt)
            alt, az = _alt_az_deg(ra, dec, lat_deg, lon_deg, jd)
            sec = _az_to_cardinal(az)
            # If horizon_profile is provided, use per-sector min_alt (None = blocked sector)
            if has_custom_horizon:
                sec_min = horizon_profile.get(sec, min_alt_deg)
                is_visible = (sec_min is not None) and (alt >= float(sec_min))
            else:
                is_visible = alt >= min_alt_deg

            if is_visible:
                above_timestamps.append(dt)
                sector_counts[sec] = sector_counts.get(sec, 0) + 1
            if alt > max_alt:
                max_alt = alt

        # Keep sectors where the target stays above min_alt for at least 30 min (2 steps of 15 min)
        visible_sectors = [sec for sec in CARDINAL_POINTS_8 if sector_counts.get(sec, 0) >= 2]
        if not visible_sectors and sector_counts:
            # Fallback for fast/short passes: include the dominant sector
            visible_sectors = [max(sector_counts, key=sector_counts.get)]

        useful_hours = len(above_timestamps) * 0.25
        if useful_hours < 1.0:
            continue

        cur_alt, cur_az = _alt_az_deg(ra, dec, lat_deg, lon_deg, now_jd)
        cur_dir = _az_to_cardinal(cur_az)
        win_start = above_timestamps[0]
        win_end = above_timestamps[-1] + timedelta(minutes=15)
        moon_sep = _angular_separation_deg(ra, dec, moon_ra, moon_dec)

        ref_utc = (base_night_local - timedelta(hours=4)).astimezone(timezone.utc)
        transit_dt = _compute_meridian_transit_dt(ra, lon_deg, ref_utc)
        if transit_dt < win_start - timedelta(hours=12):
            transit_dt += timedelta(hours=23, minutes=56)

        transit_local = transit_dt.astimezone(local_tz)
        transit_str = transit_local.strftime("%H:%M")

        flip_needed = (win_start <= transit_dt <= win_end)
        if flip_needed:
            delta_min = int((transit_dt - now_utc).total_seconds() // 60)
            if 0 <= delta_min <= 720:
                flip_note = f"Flip at {transit_str} (in {delta_min // 60}h {delta_min % 60:02d}m)"
            else:
                flip_note = f"Flip at {transit_str} (during window)"
        elif transit_dt < win_start:
            flip_note = f"West of Meridian (Transited {transit_str} • No Flip)"
        else:
            flip_note = f"East of Meridian (Transits {transit_str} • No Flip)"

        curve_pts = []
        for h_lbl, h_jd, m_alt_h, c_pct_h in hourly_grid:
            t_alt_h, t_az_h = _alt_az_deg(ra, dec, lat_deg, lon_deg, h_jd)
            curve_pts.append({
                "t": h_lbl,
                "alt": round(t_alt_h, 1),
                "dir": _az_to_cardinal(t_az_h),
                "moon": m_alt_h,
                "cloud": c_pct_h,
            })

        vis_cache.append((
            c,
            useful_hours,
            round(max_alt, 1),
            round(cur_alt, 1),
            round(cur_az, 1),
            cur_dir,
            transit_str,
            win_start,
            win_end,
            round(moon_sep, 1),
            flip_needed,
            flip_note,
            curve_pts,
            visible_sectors,
        ))

    lookup_map: dict[tuple[int, str], TargetRecommendation] = {}
    by_rig: dict[int, list[TargetRecommendation]] = {r.rig_id: [] for r in rigs}
    best_per_target: dict[str, TargetRecommendation] = {}

    for rig in rigs:
        for (
            c, useful_hours, max_alt, current_alt, current_az, current_dir,
            transit_str, win_start, win_end, moon_sep, flip_needed, flip_note, curve_pts, visible_sectors
        ) in vis_cache:
            rec = score_candidate_for_rig(
                rig=rig,
                c=c,
                useful_hours=useful_hours,
                max_alt=max_alt,
                current_alt=current_alt,
                current_az=current_az,
                current_dir=current_dir,
                transit_str=transit_str,
                win_start=win_start,
                win_end=win_end,
                moon_sep=moon_sep,
                moon_illum=moon_illum,
                min_alt_deg=min_alt_deg,
                is_suggested=False,
                meridian_flip_needed=flip_needed,
                meridian_flip_note=flip_note,
                alt_curve=curve_pts,
                visible_sectors=visible_sectors,
            )
            t_key = c["canonical_name"].lower()
            lookup_map[(rig.rig_id, t_key)] = rec
            by_rig[rig.rig_id].append(rec)

            if t_key not in best_per_target or rec.score > best_per_target[t_key].score:
                best_per_target[t_key] = rec

    for rig in rigs:
        by_rig[rig.rig_id].sort(key=lambda r: r.score, reverse=True)
        for rec in by_rig[rig.rig_id][:top_n_per_rig]:
            t_key = rec.canonical_name.lower()
            rec.is_suggested = True
            best_per_target[t_key].is_suggested = True

    unified_list = list(best_per_target.values())
    unified_list.sort(key=lambda r: (0 if r.is_suggested else 1, -r.score, r.canonical_name.lower()))
    return unified_list, lookup_map

# =============================================================================
# EXPORTS: PORTABLE iCALENDAR (.ICS) & N.I.N.A. SEQUENCE (.JSON)
# =============================================================================
def _escape_ics_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def export_recommendations_to_ics(
    recommendations: list[TargetRecommendation],
    dest_path: Path,
    lat_deg: float,
    lon_deg: float,
):
    now_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//AstroLogbook//Multi-Rig Target Planner//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]

    for rec in recommendations:
        dt_start = rec.window_start_dt.strftime("%Y%m%dT%H%M%SZ")
        dt_end = rec.window_end_dt.strftime("%Y%m%dT%H%M%SZ")
        title = f"[{rec.rig.rig_name} • {rec.rig.filter_name}] {rec.canonical_name}"
        if rec.common_name:
            title += f" ({rec.common_name})"

        rot_val = round(float(rec.rotation_angle or 0.0), 1)
        desc = (
            f"Target: {rec.canonical_name} ({rec.target_type})\\n"
            f"Coordinates (J2000): RA {rec.ra_deg:.4f} deg, DEC {rec.dec_deg:.4f} deg | Camera Rotation: {rot_val} deg\\n"
            f"Rig: {rec.rig.rig_name} ({rec.rig.optic_name} + {rec.rig.camera_name})\\n"
            f"Filter: {rec.rig.filter_name} | Binning: {rec.recommended_binning}x{rec.recommended_binning} | FOV: {rec.rig.fov_w_arcmin:.1f}' x {rec.rig.fov_h_arcmin:.1f}' ({rec.rig.pixel_scale_arcsec}\"/px)\\n"
            f"Visibility: {rec.useful_hours:.1f}h above horizon | Max Alt: {rec.max_alt_deg:.0f} deg at {rec.transit_utc_str}\\n"
            f"Moon Separation: {rec.moon_sep_deg:.0f} deg | FOV Fill: {int(rec.fov_fill_pct)}%\\n"
            f"Notes: {rec.reason_summary}"
        )

        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{uuid.uuid4()}@astrologbook",
            f"DTSTAMP:{now_stamp}",
            f"DTSTART:{dt_start}",
            f"DTEND:{dt_end}",
            f"SUMMARY:{_escape_ics_text(title)}",
            f"LOCATION:{lat_deg:.4f}, {lon_deg:.4f}",
            f"DESCRIPTION:{desc}",
            "END:VEVENT",
        ])

    lines.append("END:VCALENDAR")
    dest_path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def _deg_to_hms_parts(ra_deg: float) -> tuple[int, int, float]:
    total_h = (ra_deg % 360.0) / 15.0
    h = int(total_h)
    rem_m = (total_h - h) * 60.0
    m = int(rem_m)
    s = round((rem_m - m) * 60.0, 2)
    return h, m, s


def _deg_to_dms_parts(dec_deg: float) -> tuple[int, int, float]:
    sign = -1 if dec_deg < 0 else 1
    abs_d = abs(dec_deg)
    d = int(abs_d)
    rem_m = (abs_d - d) * 60.0
    m = int(rem_m)
    s = round((rem_m - m) * 60.0, 2)
    return sign * d, m, s


def export_recommendations_to_nina_sequence(
    recommendations: list[TargetRecommendation],
    dest_path: Path,
):
    target_containers = []
    for idx, rec in enumerate(recommendations, start=1):
        ra_h, ra_m, ra_s = _deg_to_hms_parts(rec.ra_deg)
        dec_d, dec_m, dec_s = _deg_to_dms_parts(rec.dec_deg)
        target_name = f"{rec.canonical_name} ({rec.common_name})" if rec.common_name else rec.canonical_name
        pos_angle = round(float(rec.rotation_angle or 0.0), 2)

        target_containers.append({
            "$id": str(idx + 1),
            "$type": "NINA.Sequencer.Container.DeepSkyObjectContainer, NINA.Sequencer",
            "Name": f"[{rec.rig.rig_name} • {rec.rig.filter_name}] {target_name}",
            "Target": {
                "TargetName": rec.canonical_name,
                "Coordinates": {
                    "RAHours": ra_h,
                    "RAMinutes": ra_m,
                    "RASeconds": ra_s,
                    "DecDegrees": dec_d,
                    "DecMinutes": dec_m,
                    "DecSeconds": dec_s,
                    "Epoch": 2,
                },
            "PositionAngle": pos_angle,
            "Binning": {"X": rec.recommended_binning, "Y": rec.recommended_binning},
            },
            "Items": {
                "$type": "System.Collections.ObjectModel.ObservableCollection`1[[NINA.Sequencer.SequenceItem.ISequenceItem, NINA.Sequencer]], System.ObjectModel",
                "$values": [],
            },
        })

    nina_payload = {
        "$id": "1",
        "$type": "NINA.Sequencer.Container.SequentialContainer, NINA.Sequencer",
        "Name": f"AstroLogbook Night Plan ({datetime.now().strftime('%Y-%m-%d')})",
        "Items": {
            "$type": "System.Collections.ObjectModel.ObservableCollection`1[[NINA.Sequencer.SequenceItem.ISequenceItem, NINA.Sequencer]], System.ObjectModel",
            "$values": target_containers,
        },
    }
    dest_path.write_text(json.dumps(nina_payload, indent=2), encoding="utf-8")

def build_new_moon_recommendations(
    rigs: list[RigOpticalProfile],
    catalog_entries: list[dict],
    portfolio_rows: list[dict],
    night_date_str: str,
    lat_deg: float,
    lon_deg: float,
    min_alt_deg: float = 25.0,
    top_n_per_rig: int = 5,
    max_items: int = 12,
    hourly_cloud_map: dict[str, int] | None = None,
    horizon_profile: dict[str, float | None] | None = None,
    goals_by_target_key: dict[str, dict] | None = None,
) -> list[dict]:
    """
    Returns prioritized New Moon recommendations using existing planner scoring:
      Tier 1: Targets with integration goals (incomplete first)
      Tier 2: Active / In-progress portfolio targets (without explicit goal)
      Tier 3: Planner engine score (suggested first)
    """
    night_info = get_night_summary(night_date_str, lat_deg, lon_deg)
    candidates = build_candidate_pool(catalog_entries, portfolio_rows)
    if not candidates or not rigs:
        return []

    goals_map = goals_by_target_key or {}
    portfolio_by_key = {
        _normalize_lookup_key(p.get("canonical_name") or "").lower(): p
        for p in (portfolio_rows or [])
        if p.get("canonical_name")
    }

    unified, _ = evaluate_all_visible_targets(
        rigs=rigs,
        candidates=candidates,
        night_info=night_info,
        lat_deg=lat_deg,
        lon_deg=lon_deg,
        min_alt_deg=min_alt_deg,
        top_n_per_rig=top_n_per_rig,
        hourly_cloud_map=hourly_cloud_map,
        horizon_profile=horizon_profile,
    )

    local_tz = _local_tz()
    scored_items: list[tuple[tuple, dict]] = []

    for rec in unified:
        norm_key = _normalize_lookup_key(rec.canonical_name).lower()
        p_row = portfolio_by_key.get(norm_key) or {}
        goal_meta = goals_map.get(norm_key) or {}

        goal_hours = float(goal_meta.get("total_goal_hours") or p_row.get("total_goal_hours") or 0.0)
        filter_goals = goal_meta.get("filter_goals") or p_row.get("filter_goals") or []
        if goal_hours <= 0.0 and filter_goals:
            goal_hours = round(sum(float(g.get("goal_hours") or 0.0) for g in filter_goals), 2)

        logged_h = float(rec.logged_hours or p_row.get("total_hours") or 0.0)
        status_low = str(rec.portfolio_status or p_row.get("status") or "").strip().lower()

        has_goal = goal_hours > 0.0
        remaining_h = max(0.0, round(goal_hours - logged_h, 2)) if has_goal else 0.0
        progress_pct = min(100, round((logged_h / goal_hours) * 100)) if has_goal else 0
        
        if has_goal:
            priority_tier = 1
            priority_reason = (
                f"Goal: {logged_h:.1f}h / {goal_hours:.1f}h ({remaining_h:.1f}h left)"
                if remaining_h > 0
                else f"Goal met ({logged_h:.1f}h / {goal_hours:.1f}h)"
            )
            sort_key = (
                1,
                0 if remaining_h > 0 else 1,
                -remaining_h,
                -rec.score,
                rec.canonical_name.lower(),
            )
        elif status_low in ("in progress", "planned", "wish list"):
            priority_tier = 2
            priority_reason = f"In Progress ({rec.portfolio_status or p_row.get('status')}, {logged_h:.1f}h)"
            sort_key = (
                2,
                0 if status_low == "in progress" else 1,
                -rec.score,
                rec.canonical_name.lower(),
            )
        else:
            priority_tier = 3
            priority_reason = "Planner top pick" if rec.is_suggested else "Planner match"
            sort_key = (
                3,
                0 if rec.is_suggested else 1,
                -rec.score,
                rec.canonical_name.lower(),
            )

        item = {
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
            "logged_hours": round(logged_h, 2),
            "channel_logged_hours": rec.channel_logged_hours,
            "goal_hours": round(goal_hours, 2) if has_goal else None,
            "remaining_hours": remaining_h if has_goal else None,
            "progress_pct": progress_pct if has_goal else None,
            "filter_goals": goal_meta.get("filter_goals") or p_row.get("filter_goals") or [],
            "hours_by_filter": p_row.get("hours_by_filter") or {},
            "priority_tier": priority_tier,
            "priority_reason": priority_reason,
            "score": rec.score,
            "useful_hours": rec.useful_hours,
            "max_alt_deg": rec.max_alt_deg,
            "current_alt_deg": rec.current_alt_deg,
            "current_az_deg": rec.current_az_deg,
            "current_dir": rec.current_dir,
            "transit_utc_str": rec.transit_utc_str,
            "window_start": rec.window_start_dt.astimezone(local_tz).strftime("%H:%M"),
            "window_end": rec.window_end_dt.astimezone(local_tz).strftime("%H:%M"),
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
        scored_items.append((sort_key, item))

    scored_items.sort(key=lambda pair: pair[0])
    return [item for _, item in scored_items[:max(1, int(max_items))]]
