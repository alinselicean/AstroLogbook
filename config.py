import json
from pathlib import Path
import ssl
import urllib.request


DEFAULT_CONFIG = {
    "obs_lat": 46.57,
    "obs_lon": 23.79,
    "min_altitude_deg": 25.0,
    "language": "en",           # default UI langauge
    "horizon_profile": {
        "N": 25, "NE": 25, "E": 25, "SE": 25,
        "S": 25, "SW": 25, "W": 25, "NW": 25,
    },
    "min_total_exposure_min": 0.0,
    "exclude_keywords": ["dark", "flat", "bias", "calib", "master", "reject", "bad", "trash", "test"],
    "dedupe": {
        "last_scan_dir": "",
        "library_dirs": [],
        "cache_retention_days": 90,
    },
    "show_advanced_tools": False,
}


class ConfigManager:
    """Manages persistent observatory and scanner settings in config.json."""

    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.data = dict(DEFAULT_CONFIG)
        self.load()

    def load(self):
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update(loaded)
            except Exception:
                pass
        else:
            self.save(self.data)

    def save(self, updates: dict):
        self.data.update(updates)
        self.config_path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def get_exclude_keywords(self) -> list[str]:
        raw = self.data.get("exclude_keywords", DEFAULT_CONFIG["exclude_keywords"])
        return [str(k).strip().lower() for k in raw if str(k).strip()]

    def get_min_total_exposure_min(self) -> float:
        try:
            return float(self.data.get("min_total_exposure_min", 0.0))
        except (TypeError, ValueError):
            return 0.0

    def has_fix_record(self, fix_name: str) -> bool:
            fixes = self.data.get("fixes")
            return isinstance(fixes, dict) and fix_name in fixes

    def get_fix_record(self, fix_name: str) -> dict | None:
        fixes = self.data.get("fixes")
        if isinstance(fixes, dict):
            rec = fixes.get(fix_name)
            return dict(rec) if isinstance(rec, dict) else None
        return None

    def record_fix_run(self, fix_name: str, *, applied: bool, applied_at: str, mode: str, report_path: str = ""):
        fixes = dict(self.data.get("fixes") or {})
        fixes[fix_name] = {
            "applied": bool(applied),
            "applied_at": applied_at,
            "mode": mode,
            "report_path": report_path,
        }
        self.save({"fixes": fixes})

def detect_system_coordinates() -> tuple[float, float, str]:
    """Detects approximate observer latitude/longitude via IP geolocation."""
    ctx = ssl.create_default_context()
    endpoints = [
        ("https://ipapi.co/json/", "latitude", "longitude", "ipapi.co"),
        ("http://ip-api.com/json/", "lat", "lon", "ip-api.com"),
    ]
    last_err = "Unable to detect coordinates."
    for url, lat_key, lon_key, label in endpoints:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AstroLogbook/1.0"})
            with urllib.request.urlopen(req, timeout=6, context=ctx) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                if lat_key in payload and lon_key in payload:
                    lat = round(float(payload[lat_key]), 4)
                    lon = round(float(payload[lon_key]), 4)
                    return lat, lon, label
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(f"Location detection failed: {last_err}")

