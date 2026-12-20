import json
import os
import shutil
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from logger import get_logger

log = get_logger("dedupe")
FITS_EXTENSIONS = (".fit", ".fits", ".fts")


def _strip_ref_prefix(filename: str) -> str:
    """Strips AstroLogbook / Siril reference prefixes (!REF_, _REF_, REF_) for clean duplicate matching."""
    name = (filename or "").strip()
    lower = name.lower()
    for prefix in ("!ref_", "_ref_", "ref_"):
        if lower.startswith(prefix):
            return name[len(prefix):]
    return name

def _build_group_key(row: dict) -> str:
    """
    Builds a fast, deterministic metadata grouping key without disk hashing:
    - When DATE-OBS is present (raw lights/calibrations): filename + size_bytes + DATE-OBS[:19] + filter
    - When DATE-OBS is missing (stacked/processed files like B.fit, result.fit):
      filename + size_bytes + object + filter + exptime + gain + temp
    """
    clean_name = _strip_ref_prefix(row.get("filename") or "").lower()
    size_bytes = int(row.get("size_bytes") or 0)
    flt = str(row.get("filter_name") or "").strip().lower()
    d_obs = str(row.get("date_obs") or "").strip()[:19]

    if d_obs:
        return f"{clean_name}|{size_bytes}|{d_obs}|{flt}"

    obj = str(row.get("object_name") or "").strip().lower()
    exp_key = f"{float(row['exptime']):.3f}" if row.get("exptime") is not None else ""
    gain_key = f"{float(row['gain']):.1f}" if row.get("gain") is not None else ""
    temp_key = str(row["ccd_temp"]) if row.get("ccd_temp") is not None else ""
    return f"{clean_name}|{size_bytes}|nodate|{obj}|{flt}|{exp_key}|{gain_key}|{temp_key}"

def normalize_path(path_str: str) -> str:
    cleaned = (path_str or "").strip()
    return os.path.normpath(cleaned) if cleaned else ""


def parse_float_header(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        cleaned = str(val).strip().rstrip("mMsScC").strip()
        return float(cleaned)
    except ValueError:
        return None


def format_object_label(raw_object: str, raw_imagetyp: str) -> str:
    obj = (raw_object or "").strip()
    img_type = (raw_imagetyp or "").strip()
    upper_type = img_type.upper().replace("_", "-")

    calib_label = None
    if "DARK" in upper_type and "FLAT" in upper_type:
        calib_label = "DARK-FLAT"
    elif "BIAS" in upper_type:
        calib_label = "BIAS"
    elif "DARK" in upper_type:
        calib_label = "DARK"
    elif "FLAT" in upper_type:
        calib_label = "FLAT"

    if calib_label and (not obj or obj.upper() in ("NO_OBJECT", "NONE", "UNKNOWN")):
        return f"Calibration frame ({calib_label})"
    return obj if obj else "NO_OBJECT"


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


def get_path_size_and_count(target: Path) -> tuple[int, int]:
    if not target.exists():
        return 0, 0
    if target.is_file():
        try:
            return target.stat().st_size, 1
        except Exception:
            return 0, 1
    total_bytes = 0
    total_files = 0
    stack = [str(target)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total_files += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except Exception:
                        pass
        except Exception:
            pass
    return total_bytes, total_files


def format_size(size_bytes: int) -> str:
    mb = size_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB ({mb:,.1f} MB)"
    return f"{mb:,.1f} MB"


class FitsDedupeEngine:
    """
    Unified FITS Deduplicator & Organizer integrated directly into astro_logbook.db.
    - Resets working tables on every scan (no stale hash cache across scans).
    - Supports multiple immutable Library folders (frames inside are tagged MASTER and protected).
    - Synchronizes scanned_files and session frame_count/total_integration_sec on cleanup.
    """

    def __init__(self, app_dir: Path, db_path: Path):
        self.app_dir = app_dir
        self.db_path = db_path
        self.cfg_path = app_dir / "fits_dedupe_config.json"
        self.log_path = app_dir / "logs" / "astrologbook.log"

        self.config = {
            "last_scan_dir": "",
            "quarantine_dir": normalize_path(str(app_dir / "_Quarantine_Duplicates")),
            "library_dirs": [],
            "cache_retention_days": 90,
        }
        self._load_config()
        self._init_db()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.scan_state = {
            "is_scanning": False,
            "fits_count": 0,
            "folders_count": 0,
            "checked_count": 0,
            "total_count": 0,
            "elapsed_sec": 0.0,
            "last_scan_root": self.config.get("last_scan_dir", ""),
            "last_scan_time": "",
            "message": "Ready.",
        }
        self._load_meta_state()

    def _load_config(self):
        if self.cfg_path.exists():
            try:
                data = json.loads(self.cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self.config.update(data)
            except Exception:
                pass
        for k in ("last_scan_dir", "quarantine_dir"):
            if self.config.get(k):
                self.config[k] = normalize_path(self.config[k])
        raw_libs = self.config.get("library_dirs") or []
        if isinstance(raw_libs, list):
            cleaned = []
            seen = set()
            for item in raw_libs:
                np = normalize_path(str(item))
                if np and os.path.normcase(np) not in seen:
                    seen.add(os.path.normcase(np))
                    cleaned.append(np)
            self.config["library_dirs"] = cleaned
        else:
            self.config["library_dirs"] = []

    def save_config(self, updates: dict) -> dict:
        if "last_scan_dir" in updates:
            self.config["last_scan_dir"] = normalize_path(updates["last_scan_dir"])
        if "quarantine_dir" in updates and str(updates["quarantine_dir"]).strip():
            self.config["quarantine_dir"] = normalize_path(updates["quarantine_dir"])
        if "library_dirs" in updates and isinstance(updates["library_dirs"], list):
            cleaned = []
            seen = set()
            for item in updates["library_dirs"]:
                np = normalize_path(str(item))
                if np and os.path.normcase(np) not in seen:
                    seen.add(os.path.normcase(np))
                    cleaned.append(np)
            self.config["library_dirs"] = cleaned
        if "cache_retention_days" in updates:
            try:
                self.config["cache_retention_days"] = max(0, int(updates["cache_retention_days"]))
            except (TypeError, ValueError):
                pass

        self.cfg_path.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        return self.config

    def _is_in_library(self, file_path: str) -> bool:
        libs = self.config.get("library_dirs") or []
        if not libs or not file_path:
            return False
        norm_file = os.path.normcase(os.path.abspath(normalize_path(file_path)))
        for lib in libs:
            norm_lib = os.path.normcase(os.path.abspath(normalize_path(lib)))
            if norm_file == norm_lib or norm_file.startswith(norm_lib + os.sep):
                return True
        return False

    def log_event(self, action: str, summary: str, details: list[str] | None = None):
        if action == "ERROR":
            log.error("%s", summary)
        else:
            log.info("[%s] %s", action, summary)
        if details:
            for item in details:
                log.info("    %s", item)

    def read_log(self) -> str:
        if not self.log_path.exists():
            return "No log entries recorded yet."
        try:
            lines = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(lines[-300:]) if lines else "Log file is empty."
        except Exception as exc:
            return f"Failed to read log: {exc}"

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self):
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_unique_paths (
                    path TEXT PRIMARY KEY,
                    marked_at TEXT NOT NULL
                )
            """)
            cur.execute("DROP TABLE IF EXISTS dedupe_hash_cache")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_file_cache (
                    path TEXT PRIMARY KEY,
                    size_bytes INTEGER NOT NULL,
                    mtime REAL NOT NULL,
                    imagetyp TEXT,
                    object_name TEXT,
                    date_obs TEXT,
                    exptime REAL,
                    focal_len REAL,
                    filter_name TEXT,
                    gain REAL,
                    ccd_temp INTEGER,
                    last_seen_at REAL NOT NULL DEFAULT 0
                )
            """)
            cache_cols = {
                row["name"]
                for row in cur.execute("PRAGMA table_info(dedupe_file_cache)").fetchall()
            }
            if "last_seen_at" not in cache_cols:
                cur.execute("ALTER TABLE dedupe_file_cache ADD COLUMN last_seen_at REAL NOT NULL DEFAULT 0")

            cur.execute("CREATE INDEX IF NOT EXISTS idx_dedupe_cache_seen ON dedupe_file_cache(last_seen_at)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_frames (
                    id INTEGER PRIMARY KEY,
                    path TEXT,
                    filename TEXT,
                    size_bytes INTEGER,
                    mtime REAL,
                    size_mb REAL,
                    imagetyp TEXT,
                    object_name TEXT,
                    date_obs TEXT,
                    exptime REAL,
                    focal_len REAL,
                    filter_name TEXT,
                    gain REAL,
                    ccd_temp INTEGER
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_folders (
                    id INTEGER PRIMARY KEY,
                    path TEXT,
                    folder_name TEXT,
                    mod_date TEXT,
                    file_count INTEGER DEFAULT 0
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_group_overrides (
                    group_key TEXT PRIMARY KEY,
                    original_frame_id INTEGER
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dedupe_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dd_frames_path ON dedupe_frames(path)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dd_frames_date ON dedupe_frames(date_obs)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dd_frames_size ON dedupe_frames(size_bytes)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dd_folders_path ON dedupe_folders(path)")
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='scanned_files'")
            if cur.fetchone():
                cur.execute("CREATE INDEX IF NOT EXISTS idx_sf_filepath_nocase ON scanned_files(file_path COLLATE NOCASE)")

            cur.execute("""
                CREATE TABLE IF NOT EXISTS quarantine_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    is_folder INTEGER NOT NULL DEFAULT 0,
                    source_path TEXT NOT NULL,
                    quarantine_path TEXT NOT NULL UNIQUE,
                    quarantined_at TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    file_count INTEGER NOT NULL DEFAULT 1
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_q_items_qpath ON quarantine_items(quarantine_path)")

            for idx_row in cur.execute("PRAGMA index_list(dedupe_frames)").fetchall():
                idx_name = idx_row["name"]
                idx_cols = [c["name"] for c in cur.execute(f"PRAGMA index_info('{idx_name}')").fetchall()]
                if "file_hash" in idx_cols:
                    cur.execute(f"DROP INDEX IF EXISTS '{idx_name}'")

            df_cols = {
                row["name"]
                for row in cur.execute("PRAGMA table_info(dedupe_frames)").fetchall()
            }
            if "file_hash" in df_cols:
                cur.execute("ALTER TABLE dedupe_frames DROP COLUMN file_hash")

            q_cols = {
                row["name"]
                for row in cur.execute("PRAGMA table_info(quarantine_items)").fetchall()
            }
            if "file_hash" in q_cols:
                cur.execute("ALTER TABLE quarantine_items DROP COLUMN file_hash")

            conn.commit()
        finally:
            conn.close()

    def _load_meta_state(self):
        conn = self._connect()
        try:
            cur = conn.cursor()
            f_cnt = cur.execute("SELECT COUNT(*) FROM dedupe_frames").fetchone()[0]
            d_cnt = cur.execute("SELECT COUNT(*) FROM dedupe_folders").fetchone()[0]
            r_root = cur.execute("SELECT value FROM dedupe_meta WHERE key = 'last_scan_root'").fetchone()
            r_time = cur.execute("SELECT value FROM dedupe_meta WHERE key = 'last_scan_time'").fetchone()
            self.scan_state["fits_count"] = f_cnt
            self.scan_state["folders_count"] = d_cnt
            if r_root and r_root[0]:
                self.scan_state["last_scan_root"] = r_root[0]
            if r_time and r_time[0]:
                self.scan_state["last_scan_time"] = r_time[0]
            if f_cnt or d_cnt:
                self.scan_state["message"] = f"Index ready: {f_cnt:,} FITS • {d_cnt:,} folders"
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # BACKGROUND SCANNER (FOLDER MODE OR LOGBOOK SCANNED_FILES MODE)
    # -------------------------------------------------------------------------
    def start_scan(self, folder_str: str = "", mode: str = "folder", force_rescan: bool = False) -> dict:
        with self._lock:
            if self.scan_state["is_scanning"]:
                return {"ok": False, "error": "A scan is already running."}

            norm_dir = normalize_path(folder_str)
            if mode == "folder":
                p = Path(norm_dir)
                if not norm_dir or not p.exists() or not p.is_dir():
                    return {"ok": False, "error": "The specified scan folder does not exist."}
                self.save_config({"last_scan_dir": norm_dir})
                active_label = norm_dir
            else:
                active_label = "[Logbook Imported Files]"

            self._stop_event.clear()
            self.scan_state.update({
                "is_scanning": True,
                "fits_count": 0,
                "folders_count": 0,
                "checked_count": 0,
                "total_count": 0,
                "elapsed_sec": 0.0,
                "last_scan_root": active_label,
                "message": "Indexing FITS headers...",
            })

        conn = self._connect()
        try:
            conn.execute("DELETE FROM dedupe_frames")
            conn.execute("DELETE FROM dedupe_folders")
            conn.execute("DELETE FROM dedupe_group_overrides")
            conn.commit()
        finally:
            conn.close()

        quarantine_norm = os.path.normcase(os.path.abspath(self.config["quarantine_dir"]))
        target_fn = self._scan_logbook_worker if mode == "logbook" else self._scan_folder_worker
        args = (bool(force_rescan),) if mode == "logbook" else (norm_dir, quarantine_norm, bool(force_rescan))
        t = threading.Thread(target=target_fn, args=args, daemon=True)
        t.start()
        return {"ok": True, "scan_dir": active_label}

    def stop_scan(self) -> dict:
        if self.scan_state["is_scanning"]:
            self._stop_event.set()
            self.scan_state["message"] = "Stopping scan..."
        return {"ok": True}

    def _extract_fits_tuple(self, entry_path: str, filename: str, size_bytes: int, mtime: float) -> tuple:
        size_mb = round(size_bytes / (1024 * 1024), 1)
        hdr = read_fits_header_fast(Path(entry_path))

        raw_imagetyp = str(hdr.get("IMAGETYP", "UNKNOWN")).strip()
        raw_object = str(hdr.get("OBJECT", "")).strip()
        object_label = format_object_label(raw_object, raw_imagetyp)

        exp_val = parse_float_header(hdr.get("EXPTIME"))
        if exp_val is None:
            exp_val = parse_float_header(hdr.get("EXPOSURE"))
        if exp_val is not None:
            exp_val = round(exp_val, 4)

        gain_val = parse_float_header(hdr.get("GAIN"))
        if gain_val is None:
            gain_val = parse_float_header(hdr.get("EGAIN"))
        if gain_val is not None:
            gain_val = round(gain_val, 1)

        temp_val = parse_float_header(hdr.get("CCD-TEMP"))
        if temp_val is None:
            temp_val = parse_float_header(hdr.get("SET-TEMP"))
        temp_int = int(round(temp_val)) if temp_val is not None else None

        return (
            entry_path,
            filename,
            size_bytes,
            mtime,
            size_mb,
            raw_imagetyp or "UNKNOWN",
            object_label,
            str(hdr["DATE-OBS"]) if "DATE-OBS" in hdr else None,
            exp_val,
            parse_float_header(hdr.get("FOCALLEN")),
            str(hdr.get("FILTER", "NoFilter")),
            gain_val,
            temp_int,
        )

    def _finalize_scan(self, conn: sqlite3.Connection, root_label: str, fits_count: int, folders_count: int, t0: float):
        cur = conn.cursor()
        scan_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.execute("INSERT OR REPLACE INTO dedupe_meta (key, value) VALUES ('last_scan_root', ?)", (root_label,))
        cur.execute("INSERT OR REPLACE INTO dedupe_meta (key, value) VALUES ('last_scan_time', ?)", (scan_ts,))
        conn.commit()

        elapsed = round(time.perf_counter() - t0, 2)
        stopped = self._stop_event.is_set()
        status_lbl = "STOPPED" if stopped else "COMPLETED"
        self.log_event(
            "SCAN",
            f"Status={status_lbl} | Source=\"{root_label}\" | FITS={fits_count:,} | Folders={folders_count:,} | Duration={elapsed:.2f}s",
        )
        self.scan_state.update({
            "is_scanning": False,
            "fits_count": fits_count,
            "folders_count": folders_count,
            "elapsed_sec": elapsed,
            "last_scan_time": scan_ts,
            "message": f"{'Scan stopped' if stopped else 'Scan complete'}: {fits_count:,} FITS • {folders_count:,} folders ({elapsed:.1f}s)",
        })

    def _load_file_cache(self, cur: sqlite3.Cursor) -> dict[str, tuple]:
        cache: dict[str, tuple] = {}
        try:
            for r in cur.execute(
                """
                SELECT path, size_bytes, mtime, imagetyp, object_name, date_obs,
                       exptime, focal_len, filter_name, gain, ccd_temp
                FROM dedupe_file_cache
                """
            ).fetchall():
                cache[r["path"]] = (
                    int(r["size_bytes"]),
                    float(r["mtime"]),
                    r["imagetyp"],
                    r["object_name"],
                    r["date_obs"],
                    r["exptime"],
                    r["focal_len"],
                    r["filter_name"],
                    r["gain"],
                    r["ccd_temp"],
                )
        except Exception:
            pass
        return cache

    def _upsert_file_cache(self, cur: sqlite3.Cursor, rows_13: list[tuple], now_ts: float | None = None):
        if not rows_13:
            return
        ts = now_ts if now_ts is not None else time.time()
        cur.executemany(
            """
            INSERT OR REPLACE INTO dedupe_file_cache (
                path, size_bytes, mtime, imagetyp, object_name, date_obs,
                exptime, focal_len, filter_name, gain, ccd_temp, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (r[0], r[2], r[3], r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], ts)
                for r in rows_13
            ],
        )

    def _prune_stale_cache(self, conn: sqlite3.Connection):
        try:
            days = int(self.config.get("cache_retention_days", 90) or 0)
            if days > 0:
                cutoff = time.time() - (days * 86400)
                conn.execute("DELETE FROM dedupe_file_cache WHERE last_seen_at > 0 AND last_seen_at < ?", (cutoff,))
                conn.commit()
        except Exception:
            pass

    def _scan_logbook_worker(self, force_rescan: bool = False):
        """Indexes all FITS files currently tracked in the Logbook's scanned_files table."""
        t0 = time.perf_counter()
        conn = self._connect()
        cur = conn.cursor()
        file_cache = {} if force_rescan else self._load_file_cache(cur)
        fits_batch = []
        cache_hits = 0
        fits_count = 0
        checked_count = 0
        folder_set = set()
        offline_drives: set[str] = set()

        try:
            rows = cur.execute("SELECT file_path FROM scanned_files").fetchall()
            total_rows = len(rows)

            for r in rows:
                if self._stop_event.is_set():
                    break
                checked_count += 1
                raw_path = normalize_path(r["file_path"])
                if not raw_path:
                    continue

                drive = os.path.splitdrive(raw_path)[0].upper()
                if drive:
                    if drive in offline_drives:
                        continue
                    if not os.path.exists(drive + os.sep):
                        offline_drives.add(drive)
                        continue

                p = Path(raw_path)
                if p.suffix.lower() not in FITS_EXTENSIONS or not p.is_file():
                    if checked_count % 200 == 0:
                        self.scan_state.update({
                            "checked_count": checked_count,
                            "total_count": total_rows,
                            "elapsed_sec": round(time.perf_counter() - t0, 1),
                            "message": f"Checking Logbook index... {checked_count:,}/{total_rows:,} ({fits_count:,} found)",
                        })
                    continue

                try:
                    st = p.stat()
                    norm_p = str(p)
                    folder_set.add(str(p.parent))
                    cached = file_cache.get(norm_p)
                    if cached and cached[0] == st.st_size and abs(cached[1] - st.st_mtime) < 0.01:
                        size_mb = round(st.st_size / (1024 * 1024), 1)
                        fits_batch.append((
                            norm_p, p.name, st.st_size, st.st_mtime, size_mb,
                            cached[2], cached[3], cached[4], cached[5], cached[6],
                            cached[7], cached[8], cached[9], 
                        ))
                        cache_hits += 1
                    else:
                        f_tup = self._extract_fits_tuple(norm_p, p.name, st.st_size, st.st_mtime)
                        fits_batch.append((f_tup))
                    fits_count += 1
                except Exception:
                    pass

                if len(fits_batch) >= 300:
                    cur.executemany("""
                        INSERT INTO dedupe_frames (
                            path, filename, size_bytes, mtime, size_mb,
                            imagetyp, object_name, date_obs, exptime, focal_len,
                            filter_name, gain, ccd_temp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, fits_batch)
                    self._upsert_file_cache(cur, fits_batch)
                    conn.commit()
                    fits_batch = []
                    self.scan_state.update({
                        "fits_count": fits_count,
                        "folders_count": len(folder_set),
                        "checked_count": checked_count,
                        "total_count": total_rows,
                        "elapsed_sec": round(time.perf_counter() - t0, 1),
                        "message": f"Indexing Logbook... {fits_count:,} FITS ({cache_hits:,} cached)",
                    })

            if fits_batch:
                cur.executemany("""
                    INSERT INTO dedupe_frames (
                        path, filename, size_bytes, mtime, size_mb,
                        imagetyp, object_name, date_obs, exptime, focal_len,
                        filter_name, gain, ccd_temp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, fits_batch)
                self._upsert_file_cache(cur, fits_batch)
                conn.commit()

            if not self._stop_event.is_set():
              self._prune_stale_cache(conn)

            self._finalize_scan(conn, "[Logbook Imported Files]", fits_count, len(folder_set), t0)
        except Exception as exc:
            self.log_event("ERROR", f"Logbook scan failed: {exc}")
            self.scan_state.update({
                "is_scanning": False,
                "elapsed_sec": round(time.perf_counter() - t0, 1),
                "message": f"Scan error: {exc}",
            })
        finally:
            self.scan_state["is_scanning"] = False
            conn.close()

    def _scan_folder_worker(self, root_str: str, quarantine_norm: str, force_rescan: bool = False):
        t0 = time.perf_counter()
        conn = self._connect()
        cur = conn.cursor()
        file_cache = {} if force_rescan else self._load_file_cache(cur)

        fits_batch = []
        folder_records = []
        direct_counts: dict[str, int] = {}
        cache_hits = 0
        fits_count = 0
        folders_count = 0

        dir_stack = [root_str]
        try:
            while dir_stack and not self._stop_event.is_set():
                current_dir = dir_stack.pop()
                local_files = 0
                try:
                    with os.scandir(current_dir) as it:
                        for entry in it:
                            if self._stop_event.is_set():
                                break

                            entry_path = normalize_path(entry.path)
                            entry_norm = os.path.normcase(os.path.abspath(entry_path))
                            if entry_norm == quarantine_norm or entry.name in ("_Quarantine_Duplicates", "_rejected"):
                                continue

                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    dir_stack.append(entry_path)
                                    st = entry.stat(follow_symlinks=False)
                                    mod_date = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                                    folder_records.append((entry_path, entry.name, mod_date))
                                    direct_counts[entry_path] = 0
                                    folders_count += 1

                                elif entry.is_file(follow_symlinks=False):
                                    local_files += 1
                                    if entry.name.lower().endswith(FITS_EXTENSIONS):
                                        st = entry.stat(follow_symlinks=False)
                                        cached = file_cache.get(entry_path)
                                        if cached and cached[0] == st.st_size and abs(cached[1] - st.st_mtime) < 0.01:
                                            size_mb = round(st.st_size / (1024 * 1024), 1)
                                            fits_batch.append((
                                                entry_path, entry.name, st.st_size, st.st_mtime, size_mb,
                                                cached[2], cached[3], cached[4], cached[5], cached[6],
                                                cached[7], cached[8], cached[9], 
                                            ))
                                            cache_hits += 1
                                        else:
                                            f_tup = self._extract_fits_tuple(entry_path, entry.name, st.st_size, st.st_mtime)
                                            fits_batch.append((f_tup))
                                        fits_count += 1
                            except Exception:
                                pass

                            if len(fits_batch) >= 350:
                                cur.executemany("""
                                    INSERT INTO dedupe_frames (
                                        path, filename, size_bytes, mtime, size_mb,
                                        imagetyp, object_name, date_obs, exptime, focal_len,
                                        filter_name, gain, ccd_temp
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """, fits_batch)
                                self._upsert_file_cache(cur, fits_batch)
                                conn.commit()
                                fits_batch = []
                                self.scan_state.update({
                                    "fits_count": fits_count,
                                    "folders_count": folders_count,
                                    "elapsed_sec": round(time.perf_counter() - t0, 1),
                                    "message": f"Indexing... {fits_count:,} FITS ({cache_hits:,} cached) • {folders_count:,} folders",
                                })
                except Exception:
                    pass

                if current_dir in direct_counts:
                    direct_counts[current_dir] += local_files

            if fits_batch:
                cur.executemany("""
                    INSERT INTO dedupe_frames (
                        path, filename, size_bytes, mtime, size_mb,
                        imagetyp, object_name, date_obs, exptime, focal_len,
                        filter_name, gain, ccd_temp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, fits_batch)
                self._upsert_file_cache(cur, fits_batch)
                conn.commit()

            for d_path in sorted(direct_counts.keys(), key=len, reverse=True):
                parent = os.path.dirname(d_path)
                if parent in direct_counts:
                    direct_counts[parent] += direct_counts[d_path]

            all_folders = [
                (p, name, mdate, direct_counts.get(p, 0))
                for (p, name, mdate) in folder_records
            ]
            if all_folders:
                cur.executemany(
                    "INSERT INTO dedupe_folders (path, folder_name, mod_date, file_count) VALUES (?, ?, ?, ?)",
                    all_folders,
                )
                conn.commit()

            if not self._stop_event.is_set():
              self._prune_stale_cache(conn)

            self._finalize_scan(conn, root_str, fits_count, folders_count, t0)
        except Exception as exc:
            self.log_event("ERROR", f"Folder scan failed: {exc}")
            self.scan_state.update({
                "is_scanning": False,
                "elapsed_sec": round(time.perf_counter() - t0, 1),
                "message": f"Scan error: {exc}",
            })
        finally:
            self.scan_state["is_scanning"] = False
            conn.close()

    # -------------------------------------------------------------------------
    # FILTERING, CANDIDATE HASHING & DUAL-PANE QUERY (WITH LIBRARY MASTER LOCK)
    # -------------------------------------------------------------------------
    def _build_where_clause(self, filters: dict) -> tuple[str, list]:
        where_clause = ""
        params: list = []

        if bool(filters.get("hide_calibrations", False)):
            where_clause += (
                " AND UPPER(COALESCE(f.imagetyp, '')) NOT LIKE '%DARK%'"
                " AND UPPER(COALESCE(f.imagetyp, '')) NOT LIKE '%FLAT%'"
                " AND UPPER(COALESCE(f.imagetyp, '')) NOT LIKE '%BIAS%'"
            )

        frame_type = str(filters.get("frame_type") or "").strip()
        if frame_type:
            norm_type = frame_type.replace("-", "").replace(" ", "")
            where_clause += " AND REPLACE(REPLACE(f.imagetyp, '-', ''), ' ', '') LIKE ?"
            params.append(f"%{norm_type}%")

        obj = str(filters.get("object_name") or "").strip()
        if obj:
            where_clause += " AND f.object_name LIKE ?"
            params.append(f"%{obj}%")

        flt = str(filters.get("filter_name") or "").strip()
        if flt:
            where_clause += " AND f.filter_name LIKE ?"
            params.append(f"%{flt}%")

        exp_raw = str(filters.get("exptime") or "").strip().rstrip("sS")
        if exp_raw:
            exp_val = float(exp_raw)
            where_clause += " AND f.exptime IS NOT NULL AND ABS(f.exptime - ?) < 0.01"
            params.append(exp_val)

        focal_raw = str(filters.get("focal_len") or "").strip().lower().rstrip("m").strip()
        if focal_raw:
            focal_val = float(focal_raw)
            where_clause += " AND f.focal_len IS NOT NULL AND ABS(f.focal_len - ?) <= 5.0"
            params.append(focal_val)

        gain_raw = str(filters.get("gain") or "").strip()
        if gain_raw:
            gain_val = float(gain_raw)
            where_clause += " AND f.gain IS NOT NULL AND ABS(f.gain - ?) < 0.01"
            params.append(gain_val)

        temp_raw = str(filters.get("ccd_temp") or "").strip().rstrip("cC°")
        if temp_raw:
            temp_val = float(temp_raw)
            where_clause += " AND f.ccd_temp IS NOT NULL AND ABS(f.ccd_temp - ?) <= 1.0"
            params.append(temp_val)

        year = str(filters.get("year") or "").strip()
        if year:
            where_clause += " AND f.date_obs IS NOT NULL AND SUBSTR(f.date_obs, 1, 4) = ?"
            params.append(year)

        date_start = str(filters.get("date_start") or "").strip()
        date_end = str(filters.get("date_end") or "").strip()
        if date_start and not date_end:
            date_end = datetime.now().strftime("%Y-%m-%d")
        if date_start:
            where_clause += " AND f.date_obs IS NOT NULL AND SUBSTR(f.date_obs, 1, 10) >= ?"
            params.append(date_start)
        if date_end:
            where_clause += " AND f.date_obs IS NOT NULL AND SUBSTR(f.date_obs, 1, 10) <= ?"
            params.append(date_end)

        pattern = str(filters.get("pattern") or "").strip()
        if pattern:
            where_clause += " AND LOWER(f.filename) GLOB LOWER(?)"
            params.append(pattern)

        return where_clause, params

    def _compute_grouped_rows(self, conn: sqlite3.Connection, where_clause: str, params: list) -> list[dict]:
        cur = conn.cursor()
        overrides = {
            r["group_key"]: r["original_frame_id"]
            for r in cur.execute("SELECT group_key, original_frame_id FROM dedupe_group_overrides").fetchall()
        }
        unique_paths = {
            os.path.normcase(normalize_path(r["path"]))
            for r in cur.execute("SELECT path FROM dedupe_unique_paths").fetchall()
        }
        sql = f"""
            SELECT f.id, f.path, f.filename, f.size_bytes, f.mtime, f.size_mb, f.imagetyp, f.object_name,
                   f.date_obs, f.exptime, f.focal_len, f.filter_name, f.gain, f.ccd_temp, 
                   (
                       SELECT t.canonical_name
                       FROM scanned_files sf
                       JOIN sessions s ON s.id = sf.session_id
                       JOIN targets t ON t.id = s.target_id
                       WHERE sf.file_path = f.path COLLATE NOCASE
                       LIMIT 1
                   ) AS logbook_target_name
            FROM dedupe_frames f
            WHERE 1=1 {where_clause}
            ORDER BY f.date_obs DESC, f.path ASC
        """
        raw_rows = [dict(r) for r in cur.execute(sql, params).fetchall()]

        groups: dict[str, list[dict]] = {}
        for r in raw_rows:
            is_uniq = os.path.normcase(normalize_path(r["path"])) in unique_paths
            gkey = f"uniq:{r['id']}" if is_uniq else _build_group_key(r)
            r["group_key"] = gkey
            r["is_unique_override"] = is_uniq
            r["in_logbook"] = r.get("logbook_target_name") is not None
            r["is_master"] = self._is_in_library(r["path"])
            r["is_ref"] = r["filename"].startswith(("!REF_", "_REF_"))
            groups.setdefault(gkey, []).append(r)

        annotated: list[dict] = []
        for gkey, members in groups.items():
            # Sort priority: 0 = Library MASTER, 1 = !REF_ / _REF_ reference frame, 2 = Regular frame
            members.sort(
                key=lambda x: (
                    0 if x["is_master"] else (1 if x["is_ref"] else 2),
                    x["path"].lower(),
                )
            )
            masters = [m for m in members if m["is_master"]]
            refs = [m for m in members if m["is_ref"]]
            master_count = len(masters)
            has_master_lock = master_count > 0

            initial_id = members[0]["id"]
            if has_master_lock:
                # Immutable Library MASTER always remains the active Original
                current_orig_id = masters[0]["id"]
            else:
                override_id = overrides.get(gkey)
                if any(m["id"] == override_id for m in members):
                    current_orig_id = override_id
                elif refs:
                    current_orig_id = refs[0]["id"]
                else:
                    current_orig_id = initial_id

            orig_item = next(m for m in members if m["id"] == current_orig_id)
            dup_items = [m for m in members if m["id"] != current_orig_id]
            ordered = [orig_item] + dup_items

            for idx, item in enumerate(ordered):
                item["group_size"] = len(ordered)
                item["copy_num"] = idx + 1
                item["is_current_original"] = (idx == 0)
                item["is_initial_original"] = (item["id"] == initial_id)
                item["is_swapped"] = (not has_master_lock) and (current_orig_id != initial_id)
                item["has_master_lock"] = has_master_lock
                item["multi_master"] = (master_count > 1)
                item["master_count"] = master_count
                item["initial_original_id"] = initial_id
                annotated.append(item)

        annotated.sort(key=lambda x: (x.get("date_obs") or "", x["path"].lower()), reverse=True)
        return annotated

    def query_items(self, filters: dict) -> dict:
        conn = self._connect()
        try:
            is_folder = bool(filters.get("is_folder", False))
            page = max(1, int(filters.get("page", 1)))
            page_size = max(10, int(filters.get("page_size", 100)))

            if is_folder:
                cur = conn.cursor()
                query = "SELECT id, folder_name, mod_date, file_count, path FROM dedupe_folders WHERE 1=1"
                params = []
                pattern = str(filters.get("pattern") or "").strip()
                if pattern:
                    query += " AND LOWER(folder_name) GLOB LOWER(?)"
                    params.append(pattern)
                query += " ORDER BY path ASC"
                rows = [dict(r) for r in cur.execute(query, params).fetchall()]
                for r in rows:
                    r["is_master"] = self._is_in_library(r["path"])
                total_items = len(rows)
                start = (page - 1) * page_size
                return {
                    "ok": True,
                    "mode": "folders",
                    "total_items": total_items,
                    "total_dup_groups": 0,
                    "total_dup_files": 0,
                    "has_swaps": False,
                    "page": page,
                    "page_size": page_size,
                    "items": rows[start:start + page_size],
                    "excess_bytes": 0,
                    "excess_gb": 0.00,
                }

            try:
                where_clause, params = self._build_where_clause(filters)
            except ValueError as ve:
                return {"ok": False, "error": f"Invalid numeric filter value: {ve}"}

            annotated = self._compute_grouped_rows(conn, where_clause, params)

            only_unique_overrides = bool(filters.get("only_unique_overrides", False))
            only_dups = bool(filters.get("only_duplicates", False))
            originals_all = [r for r in annotated if r["is_current_original"]]
            if only_unique_overrides:
                originals_all = [r for r in originals_all if r.get("is_unique_override")]
            elif only_dups:
                originals_all = [r for r in originals_all if r["group_size"] > 1]

            total_dup_groups = sum(1 for r in annotated if r["is_current_original"] and r["group_size"] > 1)
            actionable_dups = [
                r for r in annotated
                if (not r["is_current_original"]) and (not r["is_master"]) and (not r["is_ref"])
            ]
            # total_dup_files = len(actionable_dups)
            excess_bytes = sum(int(r.get("size_bytes") or 0) for r in actionable_dups)
            excess_gb = round(excess_bytes / (1024 ** 3), 2)
            # Only non-master extra copies are actionable duplicates
            total_dup_files = sum(
                1 for r in annotated if (not r["is_current_original"]) and (not r["is_master"])
            )
            has_swaps = any(r["is_swapped"] for r in annotated if r["is_current_original"])

            by_group: dict[str, list[dict]] = {}
            for r in annotated:
                by_group.setdefault(r["group_key"], []).append(r)

            total_items = len(originals_all)
            start = (page - 1) * page_size
            page_originals = originals_all[start:start + page_size]

            for orig in page_originals:
                members = by_group.get(orig["group_key"], [])
                orig["duplicates"] = [m for m in members if not m["is_current_original"]]

            return {
                "ok": True,
                "mode": "files",
                "total_items": total_items,
                "total_dup_groups": total_dup_groups,
                "total_dup_files": total_dup_files,
                "has_swaps": has_swaps,
                "page": page,
                "page_size": page_size,
                "items": page_originals,
                "excess_bytes": excess_bytes,
                "excess_gb": excess_gb,
            }
        finally:
            conn.close()

    # -------------------------------------------------------------------------
    # SWAP ORIGINAL / REVERT / QUARANTINE / DELETE (WITH MASTER & LOGBOOK SYNC)
    # -------------------------------------------------------------------------
    def make_original(self, group_key: str, frame_id: int) -> dict:
        conn = self._connect()
        try:
            cur = conn.cursor()
            # Refuse swapping if any member in this group resides in an immutable Library folder
            target = cur.execute(
                "SELECT path, filename, size_bytes, object_name, date_obs, exptime, filter_name, gain, ccd_temp FROM dedupe_frames WHERE id = ?",
                (int(frame_id),),
            ).fetchone()
            if target:
                t_gkey = _build_group_key(dict(target))
                peers = cur.execute(
                    "SELECT path, filename, size_bytes, object_name, date_obs, exptime, filter_name, gain, ccd_temp FROM dedupe_frames WHERE size_bytes = ?",
                    (target["size_bytes"],),
                ).fetchall()
                for p in peers:
                    if _build_group_key(dict(p)) == t_gkey and self._is_in_library(p["path"]):
                        return {"ok": False, "error": "This group is locked by an immutable Library MASTER file."}

            cur.execute(
                "INSERT OR REPLACE INTO dedupe_group_overrides (group_key, original_frame_id) VALUES (?, ?)",
                (group_key, int(frame_id)),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    def revert_group(self, group_key: str) -> dict:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM dedupe_group_overrides WHERE group_key = ?", (group_key,))
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    def revert_all(self) -> dict:
        conn = self._connect()
        try:
            conn.execute("DELETE FROM dedupe_group_overrides")
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    def mark_unique(self, paths: list[str]) -> dict:
        clean_paths = [normalize_path(p) for p in (paths or []) if normalize_path(p)]
        if not clean_paths:
            return {"ok": False, "error": "No file paths provided."}
        conn = self._connect()
        try:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            conn.executemany(
                "INSERT OR REPLACE INTO dedupe_unique_paths (path, marked_at) VALUES (?, ?)",
                [(p, now_str) for p in clean_paths],
            )
            conn.commit()
            self.log_event("MARK_UNIQUE", f"Marked {len(clean_paths)} file(s) as unique.", clean_paths)
            return {"ok": True, "count": len(clean_paths)}
        finally:
            conn.close()

    def unmark_unique(self, paths: list[str]) -> dict:
        clean_paths = [normalize_path(p) for p in (paths or []) if normalize_path(p)]
        if not clean_paths:
            return {"ok": False, "error": "No file paths provided."}
        conn = self._connect()
        try:
            conn.executemany(
                "DELETE FROM dedupe_unique_paths WHERE path = ? COLLATE NOCASE",
                [(p,) for p in clean_paths],
            )
            conn.commit()
            self.log_event("UNMARK_UNIQUE", f"Removed unique flag from {len(clean_paths)} file(s).", clean_paths)
            return {"ok": True, "count": len(clean_paths)}
        finally:
            conn.close()

    def clear_unique_overrides(self) -> dict:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cnt = cur.execute("SELECT COUNT(*) FROM dedupe_unique_paths").fetchone()[0]
            cur.execute("DELETE FROM dedupe_unique_paths")
            conn.commit()
            self.log_event("CLEAR_UNIQUE", f"Cleared {cnt} unique override(s).")
            return {"ok": True, "cleared": cnt}
        finally:
            conn.close()
            
    def _remove_path_and_sync_logbook(
        self,
        cur: sqlite3.Cursor,
        target_path: Path,
        removed_files: int = 0,
        affected_sessions: set[int] | None = None,
    ):
        norm_str = normalize_path(str(target_path))
        sub_prefix = norm_str + os.sep
        prefix_len = len(sub_prefix)

        if affected_sessions is not None:
            rows = cur.execute(
                "SELECT DISTINCT session_id FROM scanned_files WHERE file_path = ? OR SUBSTR(file_path, 1, ?) = ?",
                (norm_str, prefix_len, sub_prefix),
            ).fetchall()
            for r in rows:
                if r["session_id"]:
                    affected_sessions.add(int(r["session_id"]))

        cur.execute(
            "DELETE FROM scanned_files WHERE file_path = ? OR SUBSTR(file_path, 1, ?) = ?",
            (norm_str, prefix_len, sub_prefix),
        )

        for table in ("dedupe_frames", "dedupe_folders"):
            cur.execute(
                f"DELETE FROM {table} WHERE path = ? OR SUBSTR(path, 1, ?) = ?",
                (norm_str, prefix_len, sub_prefix),
            )
        if removed_files > 0:
            cur.execute(
                """
                UPDATE dedupe_folders
                SET file_count = MAX(0, file_count - ?)
                WHERE LENGTH(?) > LENGTH(path) + 1
                  AND LOWER(SUBSTR(?, 1, LENGTH(path) + 1)) = LOWER(path || ?)
                """,
                (removed_files, norm_str, norm_str, os.sep),
            )

    def _reconcile_affected_logbook_sessions(self, cur: sqlite3.Cursor, affected_sessions: set[int]) -> int:
        updated_sessions = 0
        for sid in affected_sessions:
            sess = cur.execute(
                "SELECT id, exposure_sec, source_type FROM sessions WHERE id = ?",
                (sid,),
            ).fetchone()
            if not sess or str(sess["source_type"] or "").upper() == "PLANNED":
                continue

            rem_cnt = cur.execute(
                "SELECT COUNT(*) AS cnt FROM scanned_files WHERE session_id = ?",
                (sid,),
            ).fetchone()["cnt"]

            if rem_cnt <= 0:
                cur.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            else:
                exp_sec = float(sess["exposure_sec"] or 0.0)
                cur.execute(
                    "UPDATE sessions SET frame_count = ?, total_integration_sec = ROUND(? * ?, 2) WHERE id = ?",
                    (int(rem_cnt), int(rem_cnt), exp_sec, sid),
                )
            updated_sessions += 1
        return updated_sessions

    def _collect_all_duplicate_paths(self, conn: sqlite3.Connection, filters: dict) -> list[str]:
        where_clause, params = self._build_where_clause(filters)
        annotated = self._compute_grouped_rows(conn, where_clause, params)
        # Never touch active Originals or any immutable Library MASTER file
        return [
                r["path"]
                for r in annotated
                if (not r["is_current_original"]) and (not r["is_master"]) and (not r["is_ref"])
            ]

    def move_to_quarantine(self, paths: list[str] | None = None, all_duplicates_filters: dict | None = None) -> dict:
        quarantine_dir = Path(normalize_path(self.config["quarantine_dir"]))
        quarantine_dir.mkdir(parents=True, exist_ok=True)

        conn = self._connect()
        try:
            target_paths = list(paths or [])
            if all_duplicates_filters is not None:
                target_paths = self._collect_all_duplicate_paths(conn, all_duplicates_filters)

            if not target_paths:
                return {"ok": True, "moved_count": 0, "moved_bytes": 0, "size_label": "0.0 MB", "synced_sessions": 0}

            cur = conn.cursor()
            moved_count = 0
            moved_bytes = 0
            skipped_masters = 0
            affected_sessions: set[int] = set()
            log_details = []
            errors = []

            for raw_p in target_paths:
                old_path = Path(normalize_path(raw_p))
                if old_path.is_file() and old_path.name.startswith(("!REF_", "_REF_")):
                    skipped_masters += 1
                    continue
                if self._is_in_library(str(old_path)):
                    skipped_masters += 1
                    continue
                if not old_path.exists() or old_path == quarantine_dir:
                    continue
                try:
                    item_size, item_files = get_path_size_and_count(old_path)

                    new_path = quarantine_dir / old_path.name
                    if new_path.exists():
                        ts_suffix = datetime.now().strftime("%Y%m%d_%H%M%S")
                        new_path = quarantine_dir / f"{old_path.stem}_{ts_suffix}{old_path.suffix}"

                    shutil.move(str(old_path), str(new_path))
                    is_dir_flag = 1 if new_path.is_dir() else 0
                    q_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    cur.execute(
                        """
                        INSERT OR REPLACE INTO quarantine_items (
                            is_folder, source_path, quarantine_path, quarantined_at, size_bytes, file_count
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (is_dir_flag, str(old_path), str(new_path), q_ts, int(item_size), int(max(1, item_files))),
                    )
                    self._remove_path_and_sync_logbook(
                        cur, old_path, removed_files=item_files, affected_sessions=affected_sessions
                    )
                    moved_count += 1
                    moved_bytes += item_size
                    log_details.append(f"MOVED ({format_size(item_size)}): {old_path}  ==>  {new_path}")
                except Exception as exc:
                    errors.append(f"{old_path.name}: {exc}")
                    log_details.append(f"ERROR moving {old_path}: {exc}")

            synced_sessions = self._reconcile_affected_logbook_sessions(cur, affected_sessions)
            conn.commit()
            size_label = format_size(moved_bytes)
            self.log_event(
                "QUARANTINE",
                f"Moved {moved_count} item(s) ({size_label}) to \"{quarantine_dir}\" | SyncedSessions={synced_sessions} | SkippedMasters={skipped_masters} | Errors={len(errors)}",
                log_details,
            )
            return {
                "ok": True,
                "moved_count": moved_count,
                "moved_bytes": moved_bytes,
                "size_label": size_label,
                "synced_sessions": synced_sessions,
                "skipped_masters": skipped_masters,
                "quarantine_dir": str(quarantine_dir),
                "errors": errors,
            }
        finally:
            conn.close()

    def delete_permanent(self, paths: list[str] | None = None, all_duplicates_filters: dict | None = None) -> dict:
        conn = self._connect()
        try:
            target_paths = list(paths or [])
            if all_duplicates_filters is not None:
                target_paths = self._collect_all_duplicate_paths(conn, all_duplicates_filters)

            if not target_paths:
                return {"ok": True, "deleted_count": 0, "freed_bytes": 0, "size_label": "0.0 MB", "synced_sessions": 0}

            cur = conn.cursor()
            deleted_count = 0
            freed_bytes = 0
            skipped_masters = 0
            affected_sessions: set[int] = set()
            log_details = []
            errors = []

            for raw_p in target_paths:
                target_path = Path(normalize_path(raw_p))
                if target_path.is_file() and target_path.name.startswith(("!REF_", "_REF_")):
                  skipped_masters += 1
                  continue
                if self._is_in_library(str(target_path)):
                    skipped_masters += 1
                    continue
                if not target_path.exists():
                    continue
                is_dir = target_path.is_dir()
                kind = "FOLDER" if is_dir else "FILE"
                try:
                    sz, f_cnt = get_path_size_and_count(target_path)
                    if is_dir:
                        shutil.rmtree(target_path)
                    else:
                        target_path.unlink()

                    self._remove_path_and_sync_logbook(
                        cur, target_path, removed_files=f_cnt, affected_sessions=affected_sessions
                    )
                    deleted_count += 1
                    freed_bytes += sz
                    log_details.append(f"DELETED [{kind}] ({format_size(sz)}): {target_path}")
                except Exception as exc:
                    errors.append(f"{target_path.name}: {exc}")
                    log_details.append(f"ERROR deleting [{kind}] {target_path}: {exc}")

            synced_sessions = self._reconcile_affected_logbook_sessions(cur, affected_sessions)
            conn.commit()
            size_label = format_size(freed_bytes)
            self.log_event(
                "DELETE",
                f"Permanently deleted {deleted_count} item(s) | Space freed: {size_label} | SyncedSessions={synced_sessions} | SkippedMasters={skipped_masters} | Errors={len(errors)}",
                log_details,
            )
            return {
                "ok": True,
                "deleted_count": deleted_count,
                "freed_bytes": freed_bytes,
                "size_label": size_label,
                "synced_sessions": synced_sessions,
                "skipped_masters": skipped_masters,
                "errors": errors,
            }
        finally:
            conn.close()

    def export_duplicates_csv(self, filters: dict, only_multi_master: bool = False) -> str:
        import csv
        import io

        conn = self._connect()
        try:
            where_clause, params = self._build_where_clause(filters)
            annotated = self._compute_grouped_rows(conn, where_clause, params)

            by_group: dict[str, list[dict]] = {}
            for r in annotated:
                if r["group_size"] > 1:
                    by_group.setdefault(r["group_key"], []).append(r)

            rows_data = []
            max_copies = 0
            for gkey, members in by_group.items():
                members.sort(key=lambda x: (0 if x["is_current_original"] else 1, x["copy_num"]))
                orig = members[0]
                if only_multi_master and not orig.get("multi_master"):
                    continue
                copies = members[1:]
                max_copies = max(max_copies, len(copies))
                rows_data.append((orig, copies))

            buf = io.StringIO()
            writer = csv.writer(buf, lineterminator="\n")
            header = [
                "Group_Status",
                "Total_Files",
                "Master_Count",
                "Object",
                "Filter",
                "Exp_s",
                "Gain",
                "Temp_C",
                "Size_MB",
                "Original_Path",
                *[f"Copy_{i}" for i in range(1, max_copies + 1)],
            ]
            writer.writerow(header)

            for orig, copies in rows_data:
                status = f"MULTI-MASTER ({orig['master_count']})" if orig.get("multi_master") else ("MASTER-LOCKED" if orig.get("has_master_lock") else "DUPLICATE")
                orig_label = f"[MASTER] {orig['path']}" if orig.get("is_master") else orig["path"]
                copy_cells = [
                    (f"[MASTER] {c['path']}" if c.get("is_master") else c["path"])
                    for c in copies
                ]
                copy_cells.extend([""] * (max_copies - len(copy_cells)))
                writer.writerow([
                    status,
                    orig["group_size"],
                    orig.get("master_count", 0),
                    orig.get("object_name") or "",
                    orig.get("filter_name") or "",
                    orig.get("exptime") if orig.get("exptime") is not None else "",
                    orig.get("gain") if orig.get("gain") is not None else "",
                    orig.get("ccd_temp") if orig.get("ccd_temp") is not None else "",
                    orig.get("size_mb") or "",
                    orig_label,
                    *copy_cells,
                ])

            return buf.getvalue()
        finally:
            conn.close()
    # -------------------------------------------------------------------------
    # QUARANTINE CONTENT MANAGER (SYNC DISK, LIST, PREVIEW, RESTORE & DELETE)
    # -------------------------------------------------------------------------
    def get_quarantine_summary(self) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS total_bytes FROM quarantine_items"
            ).fetchone()
            cnt = int(row["cnt"] or 0) if row else 0
            total_bytes = int(row["total_bytes"] or 0) if row else 0
            return {
                "count": cnt,
                "total_bytes": total_bytes,
                "total_gb": round(total_bytes / (1024 ** 3), 2),
                "quarantine_dir": self.config["quarantine_dir"],
            }
        finally:
            conn.close()

    def sync_quarantine_with_disk(self) -> dict:
        """
        Reconciles quarantine_items in SQLite with the actual files/folders on disk:
        - Removes DB records whose quarantine_path no longer exists on disk.
        - Registers untracked items found directly inside the quarantine directory.
        """
        quarantine_dir = Path(normalize_path(self.config["quarantine_dir"]))
        quarantine_dir.mkdir(parents=True, exist_ok=True)

        conn = self._connect()
        try:
            cur = conn.cursor()
            rows = cur.execute("SELECT id, quarantine_path FROM quarantine_items").fetchall()
            removed_stale = 0
            known_norm_paths: set[str] = set()

            for r in rows:
                qp = Path(normalize_path(r["quarantine_path"]))
                if not qp.exists():
                    cur.execute("DELETE FROM quarantine_items WHERE id = ?", (r["id"],))
                    removed_stale += 1
                else:
                    known_norm_paths.add(os.path.normcase(os.path.abspath(str(qp))))

            added_untracked = 0
            try:
                with os.scandir(quarantine_dir) as it:
                    for entry in it:
                        ep = Path(normalize_path(entry.path))
                        norm_ep = os.path.normcase(os.path.abspath(str(ep)))
                        if norm_ep in known_norm_paths:
                            continue
                        is_dir_flag = 1 if entry.is_dir(follow_symlinks=False) else 0
                        sz, f_cnt = get_path_size_and_count(ep)
                        try:
                            mtime = entry.stat(follow_symlinks=False).st_mtime
                            q_ts = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S")
                        except Exception:
                            q_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        cur.execute(
                            """
                            INSERT OR IGNORE INTO quarantine_items (
                                is_folder, source_path, quarantine_path, quarantined_at, size_bytes, file_count
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (is_dir_flag, "", str(ep), q_ts, int(sz), int(max(1, f_cnt))),
                        )
                        added_untracked += 1
            except Exception:
                pass

            conn.commit()
            summary = self.get_quarantine_summary()
            summary["removed_stale"] = removed_stale
            summary["added_untracked"] = added_untracked
            return summary
        finally:
            conn.close()

    def list_quarantine_items(self, sync_disk: bool = True) -> dict:
        sync_info = self.sync_quarantine_with_disk() if sync_disk else self.get_quarantine_summary()
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT id, is_folder, source_path, quarantine_path, quarantined_at, size_bytes, file_count
                FROM quarantine_items
                ORDER BY quarantined_at DESC, id DESC
                """
            ).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                qp = Path(d["quarantine_path"])
                d["name"] = qp.name
                d["size_label"] = format_size(int(d["size_bytes"] or 0))
                d["is_fits"] = (not bool(d["is_folder"])) and (qp.suffix.lower() in FITS_EXTENSIONS)
                items.append(d)
            return {
                "ok": True,
                "items": items,
                "summary": sync_info,
            }
        finally:
            conn.close()

    def get_quarantine_folder_files(self, item_id: int) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT quarantine_path, is_folder FROM quarantine_items WHERE id = ?",
                (int(item_id),),
            ).fetchone()
            if not row:
                return {"ok": False, "error": "Quarantine item not found."}
            qp = Path(normalize_path(row["quarantine_path"]))
            if not qp.exists() or not qp.is_dir():
                return {"ok": True, "files": []}

            fits_files = []
            for root_dir, _, files in os.walk(qp):
                for fn in sorted(files):
                    fp = Path(root_dir) / fn
                    if fp.suffix.lower() in FITS_EXTENSIONS:
                        try:
                            sz = fp.stat().st_size
                        except Exception:
                            sz = 0
                        fits_files.append({
                            "name": fp.name,
                            "rel_path": str(fp.relative_to(qp)),
                            "path": str(fp),
                            "size_label": format_size(sz),
                        })
                        if len(fits_files) >= 250:
                            break
                if len(fits_files) >= 250:
                    break
            return {"ok": True, "files": fits_files}
        finally:
            conn.close()

    def restore_quarantine_items(self, item_ids: list[int]) -> dict:
        ids = [int(x) for x in (item_ids or []) if x]
        if not ids:
            return {"ok": True, "restored_count": 0, "errors": []}

        conn = self._connect()
        try:
            cur = conn.cursor()
            placeholders = ",".join("?" for _ in ids)
            rows = cur.execute(
                f"SELECT id, is_folder, source_path, quarantine_path, size_bytes FROM quarantine_items WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            restored_count = 0
            restored_bytes = 0
            errors = []
            log_details = []
            now_ts = time.time()

            for r in rows:
                q_path = Path(normalize_path(r["quarantine_path"]))
                src_raw = normalize_path(r["source_path"])
                if not src_raw:
                    errors.append(f"{q_path.name}: Unknown original source path (untracked item).")
                    continue
                dest_path = Path(src_raw)
                if not q_path.exists():
                    cur.execute("DELETE FROM quarantine_items WHERE id = ?", (r["id"],))
                    errors.append(f"{q_path.name}: Missing from quarantine folder on disk.")
                    continue
                if dest_path.exists():
                    errors.append(f"{dest_path.name}: Destination already exists at {dest_path}.")
                    continue

                try:
                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(q_path), str(dest_path))
                    cur.execute("DELETE FROM quarantine_items WHERE id = ?", (r["id"],))

                    # Re-index restored FITS files into dedupe_frames and dedupe_file_cache
                    if dest_path.is_file() and dest_path.suffix.lower() in FITS_EXTENSIONS:
                        scan_root = normalize_path(
                            self.scan_state.get("last_scan_root") or self.config.get("last_scan_dir") or ""
                        )
                        norm_dest = normalize_path(str(dest_path))
                        in_scan_root = True
                        if scan_root and scan_root != "[Logbook Imported Files]":
                            c_dest = os.path.normcase(os.path.normpath(norm_dest))
                            c_root = os.path.normcase(os.path.normpath(scan_root)).rstrip(os.sep)
                            in_scan_root = (c_dest == c_root or c_dest.startswith(c_root + os.sep))

                        if in_scan_root:
                            st = dest_path.stat()
                            f_tuple = self._extract_fits_tuple(norm_dest, dest_path.name, st.st_size, st.st_mtime)
                            cur.execute(
                                """
                                INSERT INTO dedupe_frames (
                                    path, filename, size_bytes, mtime, size_mb,
                                    imagetyp, object_name, date_obs, exptime, focal_len,
                                    filter_name, gain, ccd_temp
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                f_tuple,
                            )
                            self._upsert_file_cache(cur, [f_tuple], now_ts)

                    restored_count += 1
                    restored_bytes += int(r["size_bytes"] or 0)
                    log_details.append(f"RESTORED: {q_path}  ==>  {dest_path}")
                except Exception as exc:
                    errors.append(f"{q_path.name}: {exc}")

            conn.commit()
            self.log_event(
                "RESTORE",
                f"Restored {restored_count} item(s) ({format_size(restored_bytes)}) from quarantine | Errors={len(errors)}",
                log_details,
            )
            return {
                "ok": True,
                "restored_count": restored_count,
                "size_label": format_size(restored_bytes),
                "errors": errors,
                "summary": self.get_quarantine_summary(),
            }
        finally:
            conn.close()

    def delete_quarantine_items(self, item_ids: list[int]) -> dict:
        ids = [int(x) for x in (item_ids or []) if x]
        if not ids:
            return {"ok": True, "deleted_count": 0, "errors": []}

        conn = self._connect()
        try:
            cur = conn.cursor()
            placeholders = ",".join("?" for _ in ids)
            rows = cur.execute(
                f"SELECT id, is_folder, quarantine_path, size_bytes FROM quarantine_items WHERE id IN ({placeholders})",
                ids,
            ).fetchall()

            deleted_count = 0
            freed_bytes = 0
            errors = []
            log_details = []

            for r in rows:
                q_path = Path(normalize_path(r["quarantine_path"]))
                try:
                    if q_path.exists():
                        if q_path.is_dir():
                            shutil.rmtree(q_path)
                        else:
                            q_path.unlink()
                    cur.execute("DELETE FROM quarantine_items WHERE id = ?", (r["id"],))
                    deleted_count += 1
                    freed_bytes += int(r["size_bytes"] or 0)
                    log_details.append(f"PURGED FROM QUARANTINE: {q_path}")
                except Exception as exc:
                    errors.append(f"{q_path.name}: {exc}")

            conn.commit()
            self.log_event(
                "QUARANTINE_DELETE",
                f"Permanently purged {deleted_count} item(s) ({format_size(freed_bytes)}) from quarantine | Errors={len(errors)}",
                log_details,
            )
            return {
                "ok": True,
                "deleted_count": deleted_count,
                "size_label": format_size(freed_bytes),
                "errors": errors,
                "summary": self.get_quarantine_summary(),
            }
        finally:
            conn.close()