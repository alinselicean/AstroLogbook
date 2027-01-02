from pathlib import Path
import re
import sqlite3
import shutil
from models import Session, Target
import os
from datetime import datetime, timezone, timedelta

ARCHIVE_DIR_NAME = "_Archive"

WELL_KNOWN_FRIENDLY_TARGETS: dict[str, tuple[str, str]] = {
    "AE AURIGAE": ("AE Aurigae Star", "Star"),
    "AE-AURIGAE": ("AE Aurigae Star", "Star"),
    "IC 1396": ("Elephant's Trunk Nebula", "Emission Nebula"),
    "IC1396": ("Elephant's Trunk Nebula", "Emission Nebula"),
    "IC 405": ("Flaming Star Nebula", "Emission Nebula"),
    "IC405": ("Flaming Star Nebula", "Emission Nebula"),
    "IC 410": ("Tadpoles Nebula", "Emission Nebula"),
    "IC410": ("Tadpoles Nebula", "Emission Nebula"),
    "IC 1805": ("Heart Nebula", "Emission Nebula"),
    "IC1805": ("Heart Nebula", "Emission Nebula"),
    "IC 1848": ("Soul Nebula", "Emission Nebula"),
    "IC1848": ("Soul Nebula", "Emission Nebula"),
    "IC 434": ("Horsehead Nebula", "Emission Nebula"),
    "IC434": ("Horsehead Nebula", "Emission Nebula"),
    "NGC 7000": ("North America Nebula", "Emission Nebula"),
    "NGC7000": ("North America Nebula", "Emission Nebula"),
    "NGC 6960": ("Western Veil Nebula", "Supernova Remnant"),
    "NGC6960": ("Western Veil Nebula", "Supernova Remnant"),
    "NGC 6992": ("Eastern Veil Nebula", "Supernova Remnant"),
    "NGC6992": ("Eastern Veil Nebula", "Supernova Remnant"),
    "NGC 281": ("Pacman Nebula", "Emission Nebula"),
    "NGC281": ("Pacman Nebula", "Emission Nebula"),
    "NGC 1491": ("Fossil Footprint Nebula", "Emission Nebula"),
    "NGC1491": ("Fossil Footprint Nebula", "Emission Nebula"),
    "NGC 7635": ("Bubble Nebula", "Emission Nebula"),
    "NGC7635": ("Bubble Nebula", "Emission Nebula"),
    "NGC 2244": ("Rosette Nebula", "Emission Nebula"),
    "NGC2244": ("Rosette Nebula", "Emission Nebula"),
    "M 31": ("Andromeda Galaxy", "Galaxy"),
    "M31": ("Andromeda Galaxy", "Galaxy"),
    "M 33": ("Triangulum Galaxy", "Galaxy"),
    "M33": ("Triangulum Galaxy", "Galaxy"),
    "M 42": ("Orion Nebula", "Emission Nebula"),
    "M42": ("Orion Nebula", "Emission Nebula"),
    "M 45": ("Pleiades", "Open Cluster"),
    "M45": ("Pleiades", "Open Cluster"),
    "M 51": ("Whirlpool Galaxy", "Galaxy"),
    "M51": ("Whirlpool Galaxy", "Galaxy"),
    "M 81": ("Bode's Galaxy", "Galaxy"),
    "M81": ("Bode's Galaxy", "Galaxy"),
    "M 82": ("Cigar Galaxy", "Galaxy"),
    "M82": ("Cigar Galaxy", "Galaxy"),
    "M 101": ("Pinwheel Galaxy", "Galaxy"),
    "M101": ("Pinwheel Galaxy", "Galaxy"),
    "M 104": ("Sombrero Galaxy", "Galaxy"),
    "M104": ("Sombrero Galaxy", "Galaxy"),
    "M 27": ("Dumbbell Nebula", "Planetary Nebula"),
    "M27": ("Dumbbell Nebula", "Planetary Nebula"),
    "M 57": ("Ring Nebula", "Planetary Nebula"),
    "M57": ("Ring Nebula", "Planetary Nebula"),
    "M 1": ("Crab Nebula", "Supernova Remnant"),
    "M1": ("Crab Nebula", "Supernova Remnant"),
    "M 13": ("Hercules Globular Cluster", "Globular Cluster"),
    "M13": ("Hercules Globular Cluster", "Globular Cluster"),
}

FILTER_BAND_GROUPS: list[str] = [
    "OSC",
    "L",
    "R",
    "G",
    "B",
    "Ha",
    "OIII",
    "SII",
    "Ha/OIII",
    "SII/OIII",
]

# Matches standard exoplanet host designations (e.g. TOI-3905, TOI-3905b, WASP-12 b, HD 189733 b)
EXOPLANET_RE = re.compile(
    r"^(?:(?:WASP|HAT-P|TOI|KEPLER|K2|TRES|XO|QATAR|COROT|KELT|MASCARA|NGTS|HATS|TRAPPIST)\s*[-_ ]?\d+[A-Z]?(?:\s*[B-H])?|(?:GJ|HD|HIP|HR|51\s+PEG)\s*[-_ ]?\d+[A-Z]?\s*[B-H])$",
    re.IGNORECASE,
)


def connect_db(db_path: Path, check_same_thread: bool = False) -> sqlite3.Connection:
    """
    Single centralized SQLite connection factory used by all modules.
    Ensures consistent WAL mode, timeout, row_factory, and foreign_keys settings.
    """
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def get_filter_badge_color(filter_name: str) -> str:
    """Returns a wavelength-accurate badge color for common astronomical filters."""
    key = (filter_name or "").strip().upper()
    if not key or key == "NO FILTER":
        return "#94a3b8"  # Slate gray for bare sensor / no filter

    # Narrowband emission lines
    if re.search(r"\b(HA|H-ALPHA|HALPHA)\b", key):
        return "#f43f5e"  # 656nm Crimson Red
    if re.search(r"\b(SII|S2|S)\b", key) or "SULFUR" in key:
        return "#f97316"  # 672nm Deep Orange
    if re.search(r"\b(OIII|O3|O)\b", key) or "OXYGEN" in key:
        return "#06b6d4"  # 501nm Cyan-Teal

    # Dual-Band filters (Ha + OIII -> distinct magenta/rose shades)
    if "ULTIMATE" in key:
        return "#be123c"  # Deep Ruby
    if "EXTREME" in key or "ALP-T" in key:
        return "#e11d48"  # Rose Red
    if "ENHANCE" in key or "DUO" in key or "DUAL" in key:
        return "#ec4899"  # Magenta

    # Broadband LRGB & light-pollution filters
    if re.search(r"\b(L|LUM|LUMINANCE)\b", key):
        return "#e2e8f0"  # White-Silver
    if re.search(r"\b(R|RED)\b", key):
        return "#ef4444"  # Red
    if re.search(r"\b(G|GREEN)\b", key):
        return "#22c55e"  # Green
    if re.search(r"\b(B|BLUE)\b", key):
        return "#3b82f6"  # Blue
    if "UV" in key or "IR" in key or "CLS" in key or "L-PRO" in key:
        return "#38bdf8"  # Sky Blue

    return "#a855f7"  # Purple fallback for custom specialty filters


def get_target_type_acronym(target_type: str) -> str:
    """Maps a full astronomical object type string to a standard 3-letter acronym."""
    t = (target_type or "").strip().lower()
    if not t or t == "unknown":
        return "DSO"
    if "exoplanet" in t or t == "exo":
        return "Exo"
    if "planetary" in t or t == "pln":
        return "PlN"
    if "supernova" in t or "remnant" in t or t == "snr":
        return "SNR"
    if "nebula" in t or "hii" in t or t == "nbl":
        return "Nbl"
    if "galaxy" in t or t == "glx":
        return "Glx"
    if "globular" in t or t == "gcl":
        return "GCl"
    if "open" in t or "cluster" in t or t == "ocl":
        return "OCl"
    if "star" in t or "double" in t or "variable" in t or t == "str":
        return "Str"
    if "comet" in t or t == "cmt":
        return "Cmt"
    if "planet" in t or "moon" in t or "solar" in t or t == "sol":
        return "Sol"
    return t[:3].capitalize()


def _normalize_lookup_key(name: str) -> str:
    """Normalizes catalog IDs (e.g., 'NGC0281', 'NGC 281-20240714', 'IC1396') to a clean lookup key."""
    s = (name or "").strip().upper()
    s = re.sub(r"[-_]\d{6,8}$", "", s)
    m = re.match(r"^(M|NGC|IC|SH2|LDN|LBN|HIP|B)\s*[-_ ]*0*(\d+.*)$", s)
    if m:
        prefix = "SH2-" if m.group(1) == "SH2" else f"{m.group(1)} "
        return f"{prefix}{m.group(2)}".strip()
    return s


class LogbookDatabase:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.conn = connect_db(db_path, check_same_thread=False)
        self._init_schema()

    def _init_schema(self):
        """
        Single source of truth for ALL SQLite tables, migrations, and indexes
        (both Logbook core tables and FITS Dedupe / Quarantine tables).
        """
        self.conn.executescript(
            """
            -- ================================================================
            -- LOGBOOK CORE TABLES
            -- ================================================================
            CREATE TABLE IF NOT EXISTS optics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                focal_length_mm REAL NOT NULL,
                aperture_mm REAL NOT NULL,
                reducer_factor REAL DEFAULT 1.0,
                is_preferred INTEGER DEFAULT 0,
                color_hex TEXT
            );

            CREATE TABLE IF NOT EXISTS cameras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                sensor_width_px INTEGER NOT NULL,
                sensor_height_px INTEGER NOT NULL,
                pixel_size_um REAL NOT NULL,
                is_mono INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                band_type TEXT DEFAULT 'Broadband',
                band_group TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS rigs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                optic_id INTEGER NOT NULL,
                camera_id INTEGER NOT NULL,
                filter_id INTEGER NULL,
                is_active integer default 1,
                FOREIGN KEY (optic_id) REFERENCES optics(id) ON DELETE RESTRICT,
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE RESTRICT,
                FOREIGN KEY (filter_id) REFERENCES filters(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS targets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_name TEXT NOT NULL UNIQUE,
                common_name TEXT DEFAULT '',
                target_type TEXT DEFAULT 'Unknown',
                ra_deg REAL,
                dec_deg REAL,
                mag REAL,
                major_arcmin REAL,
                status TEXT DEFAULT 'In Progress',
                notes TEXT DEFAULT '',
                import_datetime TEXT,
                last_mod_datetime TEXT,
                goal_camera_mode TEXT DEFAULT NULL,
                total_goal_hours REAL DEFAULT NULL,
                goal_optic_id INTEGER DEFAULT NULL,
                FOREIGN KEY (goal_optic_id) REFERENCES optics(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS target_filter_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_id INTEGER NOT NULL,
                filter_band TEXT NOT NULL,
                goal_hours REAL NOT NULL,
                UNIQUE(target_id, filter_band),
                FOREIGN KEY (target_id) REFERENCES targets(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_id INTEGER NOT NULL,
                rig_id INTEGER,
                camera_id INTEGER,
                session_date TEXT NOT NULL,
                filter_name TEXT DEFAULT '',
                calib_mask TEXT DEFAULT '',
                frame_count INTEGER NOT NULL,
                exposure_sec REAL NOT NULL,
                total_integration_sec REAL NOT NULL,
                rotation_angle REAL,
                gain INTEGER,
                binning INTEGER DEFAULT 1,
                sensor_temp REAL,
                source_type TEXT DEFAULT 'FITS',
                folder_path TEXT DEFAULT '',
                drive_label TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                import_datetime TEXT,
                last_mod_datetime TEXT,
                min_date_obs TEXT DEFAULT '',
                FOREIGN KEY (target_id) REFERENCES targets(id) ON DELETE RESTRICT,
                FOREIGN KEY (rig_id) REFERENCES rigs(id) ON DELETE RESTRICT,
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS scanned_files (
                file_path TEXT PRIMARY KEY,
                file_size INTEGER,
                mtime REAL,
                session_id INTEGER,
                date_obs TEXT DEFAULT '',
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE RESTRICT
            );

            CREATE TABLE IF NOT EXISTS target_types (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                acronym TEXT NOT NULL,
                filter_group_label TEXT NOT NULL,
                sort_order INTEGER DEFAULT 100
            );

            -- ================================================================
            -- FITS DEDUPE & QUARANTINE TABLES
            -- ================================================================
            CREATE TABLE IF NOT EXISTS dedupe_unique_paths (
                path TEXT PRIMARY KEY,
                marked_at TEXT NOT NULL
            );

            DROP TABLE IF EXISTS dedupe_hash_cache;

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
            );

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
            );

            CREATE TABLE IF NOT EXISTS dedupe_folders (
                id INTEGER PRIMARY KEY,
                path TEXT,
                folder_name TEXT,
                mod_date TEXT,
                file_count INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS dedupe_group_overrides (
                group_key TEXT PRIMARY KEY,
                original_frame_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS dedupe_meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS quarantine_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                is_folder INTEGER NOT NULL DEFAULT 0,
                source_path TEXT NOT NULL,
                quarantine_path TEXT NOT NULL UNIQUE,
                quarantined_at TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                file_count INTEGER NOT NULL DEFAULT 1
            );

            -- ================================================================
            -- CALIBRATION FRAME LIBRARIES (v1.3.0)
            -- ================================================================
            CREATE TABLE IF NOT EXISTS calib_libraries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                frame_type TEXT NOT NULL,          -- 'DARK', 'FLAT', 'BIAS', 'DARKFLAT'
                folder_path TEXT NOT NULL,
                drive_label TEXT DEFAULT '',
                camera_name TEXT DEFAULT '',
                filter_name TEXT DEFAULT '',
                exposure_sec REAL,
                gain INTEGER,
                offset INTEGER,
                sensor_temp REAL,
                binning INTEGER DEFAULT 1,
                frame_count INTEGER NOT NULL DEFAULT 0,
                oldest_date TEXT,
                newest_date TEXT,
                source TEXT DEFAULT 'fits',        -- 'fits' | 'hybrid' | 'naming'
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(frame_type, folder_path, camera_name, filter_name, exposure_sec, gain, offset, sensor_temp, binning)
            );

            CREATE INDEX IF NOT EXISTS idx_calib_lib_type ON calib_libraries(frame_type);
            """
        )

        # ----------------------------------------------------------------
        # INCREMENTAL COLUMN MIGRATIONS (LOGBOOK)
        # ----------------------------------------------------------------
        flt_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(filters)").fetchall()
        }
        if "band_group" not in flt_cols:
            self.conn.execute("ALTER TABLE filters ADD COLUMN band_group TEXT DEFAULT ''")
            # Auto-populate band_group for existing filters based on common naming
            for frow in self.conn.execute("SELECT id, name, band_type FROM filters").fetchall():
                fn = (frow["name"] or "").strip().upper()
                bt = (frow["band_type"] or "Broadband").strip()
                if bt == "Dual-Band" or any(k in fn for k in ("EXTREME", "ENHANCE", "ULTIMATE", "ALP-T", "DUO", "DUAL")):
                    bg = "SII/OIII" if any(k in fn for k in ("D2", "SII", "S2")) else "Ha/OIII"
                elif re.search(r"\b(HA|H-ALPHA|HALPHA)\b", fn):
                    bg = "Ha"
                elif re.search(r"\b(OIII|O3)\b", fn):
                    bg = "OIII"
                elif re.search(r"\b(SII|S2)\b", fn):
                    bg = "SII"
                elif fn in ("L", "LUM", "LUMINANCE"):
                    bg = "L"
                elif fn in ("R", "RED"):
                    bg = "R"
                elif fn in ("G", "GREEN"):
                    bg = "G"
                elif fn in ("B", "BLUE"):
                    bg = "B"
                elif any(k in fn for k in ("UV", "IR", "NO FILTER")):
                    bg = "OSC"
                else:
                    bg = ""
                if bg:
                    self.conn.execute("UPDATE filters SET band_group = ? WHERE id = ?", (bg, frow["id"]))
                    
        opt_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(optics)").fetchall()
        }
        if "is_preferred" not in opt_cols:
            self.conn.execute("ALTER TABLE optics ADD COLUMN is_preferred INTEGER DEFAULT 0")

        if "color_hex" not in opt_cols:
            self.conn.execute("ALTER TABLE optics ADD COLUMN color_hex TEXT")
            palette = [
                "#38bdf8", "#34d399", "#f59e0b", "#c084fc",
                "#fb7185", "#2dd4bf", "#60a5fa", "#a3e635",
            ]
            rows = self.conn.execute("SELECT id FROM optics ORDER BY id ASC").fetchall()
            for idx, r in enumerate(rows):
                self.conn.execute(
                    "UPDATE optics SET color_hex = ? WHERE id = ?",
                    (palette[idx % len(palette)], r[0]),
                )
        
        rig_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(rigs)").fetchall()
        }
        if "is_active" not in rig_cols:
            self.conn.execute("ALTER TABLE rigs ADD COLUMN is_active INTEGER DEFAULT 1")

        tgt_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(targets)").fetchall()
        }
        if "mag" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN mag REAL")
        if "major_arcmin" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN major_arcmin REAL")
        if "import_datetime" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN import_datetime TEXT")
        if "last_mod_datetime" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN last_mod_datetime TEXT")
        if "goal_camera_mode" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN goal_camera_mode TEXT DEFAULT NULL")
        if "total_goal_hours" not in tgt_cols:
            self.conn.execute("ALTER TABLE targets ADD COLUMN total_goal_hours REAL DEFAULT NULL")
        if "goal_optic_id" not in tgt_cols:
            self.conn.execute(
                "ALTER TABLE targets ADD COLUMN goal_optic_id INTEGER DEFAULT NULL REFERENCES optics(id) ON DELETE RESTRICT")

        sess_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "drive_label" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN drive_label TEXT DEFAULT ''")
        if "binning" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN binning INTEGER DEFAULT 1")
        if "camera_id" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN camera_id INTEGER REFERENCES cameras(id) ON DELETE RESTRICT")
        if "import_datetime" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN import_datetime TEXT")
        if "last_mod_datetime" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN last_mod_datetime TEXT")
        if "min_date_obs" not in sess_cols:
            self.conn.execute("ALTER TABLE sessions ADD COLUMN min_date_obs TEXT DEFAULT ''")

        sf_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(scanned_files)").fetchall()
        }
        if "file_size" not in sf_cols:
            self.conn.execute("ALTER TABLE scanned_files ADD COLUMN file_size INTEGER")
        if "mtime" not in sf_cols:
            self.conn.execute("ALTER TABLE scanned_files ADD COLUMN mtime REAL")
        if "session_id" not in sf_cols:
            self.conn.execute("ALTER TABLE scanned_files ADD COLUMN session_id INTEGER")
        if "is_missing" not in sf_cols:
            self.conn.execute("ALTER TABLE scanned_files ADD COLUMN is_missing INTEGER DEFAULT 0")
        if "size_bytes" in sf_cols:
            self.conn.execute("UPDATE scanned_files SET file_size = size_bytes WHERE file_size IS NULL")
        if "date_obs" not in sf_cols:
            self.conn.execute("ALTER TABLE scanned_files ADD COLUMN date_obs TEXT DEFAULT ''")

        # ----------------------------------------------------------------
        # INCREMENTAL COLUMN MIGRATIONS (DEDUPE & QUARANTINE)
        # ----------------------------------------------------------------
        cache_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(dedupe_file_cache)").fetchall()
        }
        if "last_seen_at" not in cache_cols:
            self.conn.execute("ALTER TABLE dedupe_file_cache ADD COLUMN last_seen_at REAL NOT NULL DEFAULT 0")

        for idx_row in self.conn.execute("PRAGMA index_list(dedupe_frames)").fetchall():
            idx_name = idx_row["name"]
            idx_cols = [c["name"] for c in self.conn.execute(f"PRAGMA index_info('{idx_name}')").fetchall()]
            if "file_hash" in idx_cols:
                self.conn.execute(f"DROP INDEX IF EXISTS '{idx_name}'")

        df_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(dedupe_frames)").fetchall()
        }
        if "file_hash" in df_cols:
            self.conn.execute("ALTER TABLE dedupe_frames DROP COLUMN file_hash")

        q_cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(quarantine_items)").fetchall()
        }
        if "file_hash" in q_cols:
            self.conn.execute("ALTER TABLE quarantine_items DROP COLUMN file_hash")

        # ----------------------------------------------------------------
        # INDEXES (ALWAYS AFTER ALL TABLES & COLUMNS EXIST)
        # ----------------------------------------------------------------
        self.conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_sf_filepath_nocase ON scanned_files(file_path COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_dedupe_cache_seen ON dedupe_file_cache(last_seen_at);
            CREATE INDEX IF NOT EXISTS idx_dd_frames_path ON dedupe_frames(path);
            CREATE INDEX IF NOT EXISTS idx_dd_frames_date ON dedupe_frames(date_obs);
            CREATE INDEX IF NOT EXISTS idx_dd_frames_size ON dedupe_frames(size_bytes);
            CREATE INDEX IF NOT EXISTS idx_dd_folders_path ON dedupe_folders(path);
            CREATE INDEX IF NOT EXISTS idx_q_items_qpath ON quarantine_items(quarantine_path);
            CREATE INDEX IF NOT EXISTS idx_tfg_target_id ON target_filter_goals(target_id);
            """
        )

        # Purge orphaned scan entries (skipped files or files whose session was deleted)
        self.conn.execute(
            "DELETE FROM scanned_files WHERE session_id IS NULL OR session_id NOT IN (SELECT id FROM sessions)"
        )
        self.conn.commit()

        # Backfills section
        # Backfill target freshness from existing sessions (keeps reads simple, no JOIN needed)
        self.conn.execute(
            """
            UPDATE targets
            SET
                import_datetime = (
                    SELECT MAX(s.import_datetime)
                    FROM sessions s
                    WHERE s.target_id = targets.id AND s.import_datetime IS NOT NULL
                ),
                last_mod_datetime = (
                    SELECT MAX(s.last_mod_datetime)
                    FROM sessions s
                    WHERE s.target_id = targets.id AND s.last_mod_datetime IS NOT NULL
                )
            WHERE
                import_datetime IS NULL
                OR last_mod_datetime IS NULL
                OR import_datetime < COALESCE(
                    (SELECT MAX(s.import_datetime) FROM sessions s WHERE s.target_id = targets.id),
                    ''
                )
                OR last_mod_datetime < COALESCE(
                    (SELECT MAX(s.last_mod_datetime) FROM sessions s WHERE s.target_id = targets.id),
                    ''
                )
            """
        )

        # Run one-time DB schema upgrade to enforce ON DELETE RESTRICT on existing databases
        self._migrate_fk_restrict_schema()
        self._ensure_default_placeholders()

    def _migrate_fk_restrict_schema(self):
        """
        Upgrades existing SQLite databases so all foreign keys enforce ON DELETE RESTRICT.
        Creates a one-time backup file before rebuilding rigs, sessions, and scanned_files.
        """
        user_ver = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if user_ver >= 3:
            return

        if user_ver == 2:
            if self.db_path.exists():
                backup_path = self.db_path.with_suffix(".db.bak_v3_camera_override")
                if not backup_path.exists():
                    shutil.copy2(self.db_path, backup_path)

            self.conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                self.conn.execute("BEGIN IMMEDIATE TRANSACTION;")
                self.conn.execute(
                    "UPDATE sessions SET camera_id = NULL WHERE camera_id IS NOT NULL AND camera_id NOT IN (SELECT id FROM cameras)"
                )
                self.conn.execute("DROP TABLE IF EXISTS sessions_new;")
                self.conn.execute(
                    """
                    CREATE TABLE sessions_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        target_id INTEGER NOT NULL,
                        rig_id INTEGER,
                        camera_id INTEGER,
                        session_date TEXT NOT NULL,
                        filter_name TEXT DEFAULT '',
                        calib_mask TEXT DEFAULT '',
                        frame_count INTEGER NOT NULL,
                        exposure_sec REAL NOT NULL,
                        total_integration_sec REAL NOT NULL,
                        rotation_angle REAL,
                        gain INTEGER,
                        binning INTEGER DEFAULT 1,
                        sensor_temp REAL,
                        source_type TEXT DEFAULT 'FITS',
                        folder_path TEXT DEFAULT '',
                        drive_label TEXT DEFAULT '',
                        notes TEXT DEFAULT '',
                        FOREIGN KEY (target_id) REFERENCES targets(id) ON DELETE RESTRICT,
                        FOREIGN KEY (rig_id) REFERENCES rigs(id) ON DELETE RESTRICT,
                        FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE RESTRICT
                    );
                    """
                )
                self.conn.execute(
                    """
                    INSERT INTO sessions_new (
                        id, target_id, rig_id, camera_id, session_date, filter_name, calib_mask,
                        frame_count, exposure_sec, total_integration_sec, rotation_angle,
                        gain, binning, sensor_temp, source_type, folder_path, drive_label, notes
                    )
                    SELECT
                        id, target_id, rig_id, camera_id, session_date, filter_name, calib_mask,
                        frame_count, exposure_sec, total_integration_sec, rotation_angle,
                        gain, COALESCE(binning, 1), sensor_temp, source_type, folder_path,
                        COALESCE(drive_label, ''), COALESCE(notes, '')
                    FROM sessions
                    WHERE target_id IN (SELECT id FROM targets);
                    """
                )
                self.conn.execute("DROP TABLE sessions;")
                self.conn.execute("ALTER TABLE sessions_new RENAME TO sessions;")
                self.conn.execute("PRAGMA user_version = 3;")
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            finally:
                self.conn.execute("PRAGMA foreign_keys = ON;")
            return

    def _generate_unique_acronym(self, clean_name: str, existing_acronyms: set[str]) -> str:
        """
        Generates a 3-character acronym for a novel target type, avoiding
        collisions with existing acronyms in target_types.
        """
        base = get_target_type_acronym(clean_name)
        existing_lower = {a.lower() for a in existing_acronyms}

        # Standard astronomical families are allowed to share group acronyms (e.g., Nbl, Glx)
        known_family_acronyms = {"nbl", "pln", "snr", "glx", "ocl", "gcl", "str", "exo", "cmt", "sol", "dso"}
        if base.lower() in known_family_acronyms or base.lower() not in existing_lower:
            return base

        # 1. Try multi-word initials + consonant (e.g., "Molecular Cloud" -> "MCl")
        words = [w for w in re.split(r"[^A-Za-z0-9]+", clean_name) if w]
        if len(words) >= 2:
            cand = (words[0][0] + words[1][:2]).capitalize()
            if len(cand) == 3 and cand.lower() not in existing_lower:
                return cand

        # 2. Try first 2 letters + subsequent characters from the primary word
        letters = re.sub(r"[^A-Za-z]", "", clean_name)
        if len(letters) >= 3:
            prefix = letters[:2].capitalize()
            for ch in letters[2:]:
                cand = f"{prefix}{ch.lower()}"
                if cand.lower() not in existing_lower:
                    return cand

        # 3. Numeric suffix fallback (e.g., "As2", "As3")
        prefix2 = (letters[:2] or "Ty").capitalize()
        for idx in range(2, 100):
            cand = f"{prefix2}{idx}"
            if cand.lower() not in existing_lower:
                return cand

        return base

    def ensure_target_type(self, type_name: str, auto_commit: bool = True) -> str:
        """
        Resolves a target_type against existing rows in target_types (exact or
        token-subset match) without hardcoded alias dictionaries. Registers truly
        novel types with a collision-free 3-letter acronym and incremental sort_order
        (placing unknown/unclassified variants above 9000).
        """
        clean = (type_name or "").strip() or "Unknown"
        clean_low = clean.lower()

        rows = self.conn.execute(
            "SELECT name, acronym, filter_group_label, sort_order FROM target_types ORDER BY sort_order ASC, id ASC"
        ).fetchall()

        # 1. Exact case-insensitive match
        for r in rows:
            if r["name"].lower() == clean_low:
                return r["name"]

        # 2. Dynamic token match against existing DB types (e.g., "Cluster" -> "Open Cluster")
        clean_tokens = {tok for tok in re.findall(r"[a-z0-9]+", clean_low) if len(tok) >= 4}
        if clean_tokens:
            for r in rows:
                if r["name"].lower() == "unknown":
                    continue
                row_tokens = set(re.findall(r"[a-z0-9]+", r["name"].lower()))
                if clean_tokens.issubset(row_tokens):
                    return r["name"]

        # 3. Novel category: generate collision-free acronym
        existing_acronyms = {r["acronym"] for r in rows}
        acronym = self._generate_unique_acronym(clean, existing_acronyms)

        group_row = next((r for r in rows if r["acronym"].lower() == acronym.lower()), None)
        group_label = group_row["filter_group_label"] if group_row else f"{clean} ({acronym})"

        # 4. Place unknown/unclassified types at the tail (>= 9000); normal types stay below 9000
        is_unknown_variant = (
            acronym.upper() == "DSO"
            or any(k in clean_low for k in ("unknown", "unclassified", "other", "misc"))
        )
        if is_unknown_variant:
            max_tail = max(
                (int(r["sort_order"] or 9000) for r in rows if int(r["sort_order"] or 0) >= 9000),
                default=9000,
            )
            next_sort_order = max_tail + 10
        else:
            max_regular = max(
                (int(r["sort_order"] or 0) for r in rows if int(r["sort_order"] or 0) < 9000),
                default=0,
            )
            next_sort_order = max_regular + 10

        self.conn.execute(
            """
            INSERT OR IGNORE INTO target_types (name, acronym, filter_group_label, sort_order)
            VALUES (?, ?, ?, ?)
            """,
            (clean, acronym, group_label, next_sort_order),
        )
        if auto_commit:
            self.conn.commit()
        return clean

    def _ensure_default_placeholders(self):
        cur = self.conn.cursor()
        cur.execute("SELECT COUNT(*) FROM filters")
        if cur.fetchone()[0] == 0:
            default_filters = [
                ("No Filter", "Broadband"),
                ("UV/IR Cut", "Broadband"),
                ("L", "Broadband"),
                ("R", "Broadband"),
                ("G", "Broadband"),
                ("B", "Broadband"),
                ("Ha", "Narrowband"),
                ("OIII", "Narrowband"),
                ("SII", "Narrowband"),
                ("L-Enhance", "Dual-Band"),
                ("L-Extreme", "Dual-Band"),
                ("L-Ultimate", "Dual-Band"),
            ]
            cur.executemany("INSERT OR IGNORE INTO filters (name, band_type) VALUES (?, ?)", default_filters)
            self.conn.commit()

        cur.execute("SELECT COUNT(*) FROM target_types")
        if cur.fetchone()[0] == 0:
            default_target_types = [
                ("Emission Nebula", "Nbl", "Nebulae (Nbl)", 10),
                ("Reflection Nebula", "Nbl", "Nebulae (Nbl)", 20),
                ("Planetary Nebula", "PlN", "Planetary Nebula (PlN)", 30),
                ("Supernova Remnant", "SNR", "Supernova Remnant (SNR)", 40),
                ("Galaxy", "Glx", "Galaxies (Glx)", 50),
                ("Open Cluster", "OCl", "Open Cluster (OCl)", 60),
                ("Globular Cluster", "GCl", "Globular Cluster (GCl)", 70),
                ("Star", "Str", "Stars (Str)", 80),
                ("Exoplanet", "Exo", "Exoplanets (Exo)", 90),
                ("Comet", "Cmt", "Comets (Cmt)", 100),
                ("Solar System", "Sol", "Solar System (Sol)", 110),
                ("Unknown", "DSO", "Unknown / DSO", 9000),
            ]
            cur.executemany(
                "INSERT OR IGNORE INTO target_types (name, acronym, filter_group_label, sort_order) VALUES (?, ?, ?, ?)",
                default_target_types,
            )

        # Keep Unknown pinned at the very bottom even on existing databases
        cur.execute("UPDATE target_types SET sort_order = 9000 WHERE LOWER(name) = 'unknown'")

        # Self-heal: register any custom target_type already stored in targets
        distinct_types = self.conn.execute(
            "SELECT DISTINCT TRIM(target_type) AS tt FROM targets WHERE target_type IS NOT NULL AND TRIM(target_type) != ''"
        ).fetchall()
        for row in distinct_types:
            self.ensure_target_type(row["tt"], auto_commit=False)
        self.conn.commit()

    def get_target_types(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, name, acronym, filter_group_label, sort_order FROM target_types ORDER BY sort_order ASC, name ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    # =========================================================================
    # SCANNED FILES INDEX
    # =========================================================================
    def get_scanned_files_index(self) -> dict[str, tuple[int, float]]:
        rows = self.conn.execute("SELECT file_path, file_size, mtime FROM scanned_files").fetchall()
        return {r["file_path"]: (r["file_size"], r["mtime"]) for r in rows}

    def mark_files_scanned(self, records: list[tuple[str, int, float, int]]):
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(scanned_files)").fetchall()
        }
        if "size_bytes" in cols:
            self.conn.executemany(
                """
                INSERT OR REPLACE INTO scanned_files (file_path, file_size, size_bytes, mtime, session_id)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(p, sz, sz, mt, sid) for (p, sz, mt, sid) in records],
            )
        else:
            self.conn.executemany(
                """
                INSERT OR REPLACE INTO scanned_files (file_path, file_size, mtime, session_id)
                VALUES (?, ?, ?, ?)
                """,
                records,
            )
        self.conn.commit()

    def resync_sessions_with_disk(self, get_label_fn, logs_dir: Path | None = None) -> dict:
        """
        Checks every session's folder_path against disk, verifying the OS drive_label first.
        Performs a soft-delete (is_missing = 1) in scanned_files for files removed from Explorer,
        and restores is_missing = 0 if previously missing files reappear.
        Never deletes sessions or targets.
        """
        sessions = self.conn.execute(
            """
            SELECT s.id, t.canonical_name AS target_name, s.session_date,
                   s.folder_path, s.drive_label, s.frame_count
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            WHERE UPPER(COALESCE(s.source_type, 'FITS')) NOT IN ('PLANNED', 'ARCHIVED')
              AND s.folder_path IS NOT NULL AND TRIM(s.folder_path) != ''
            """
        ).fetchall()

        stats = {
            "checked_sessions": 0,
            "skipped_offline_or_mismatch": 0,
            "marked_missing": 0,
            "restored_found": 0,
            "details": [],
            "skipped_details": [],
            "report_path": "",
        }

        for s in sessions:
            sid = int(s["id"])
            target_name = str(s["target_name"] or "")
            session_date = str(s["session_date"] or "")
            folder = str(s["folder_path"]).strip()
            expected_label = str(s["drive_label"] or "").strip()

            drive_root = os.path.splitdrive(folder)[0] + "\\"
            if not os.path.exists(drive_root):
                stats["skipped_offline_or_mismatch"] += 1
                stats["skipped_details"].append({
                    "session_id": sid,
                    "target": target_name,
                    "session_date": session_date,
                    "folder": folder,
                    "expected_label": expected_label,
                    "current_label": "",
                    "reason": "drive_offline",
                })
                continue

            if not os.path.isdir(folder):
                stats["skipped_offline_or_mismatch"] += 1
                current_label = get_label_fn(folder) if get_label_fn else ""
                stats["skipped_details"].append({
                    "session_id": sid,
                    "target": target_name,
                    "session_date": session_date,
                    "folder": folder,
                    "expected_label": expected_label,
                    "current_label": current_label or "",
                    "reason": "missing_folder",
                })
                continue

            # Safety guard: verify mounted drive_label matches the one stored in the session
            if expected_label:
                current_label = get_label_fn(folder)
                if not current_label or current_label.lower() != expected_label.lower():
                    stats["skipped_offline_or_mismatch"] += 1
                    stats["skipped_details"].append({
                        "session_id": sid,
                        "target": target_name,
                        "session_date": session_date,
                        "folder": folder,
                        "expected_label": expected_label,
                        "current_label": current_label or "",
                        "reason": "drive_label_mismatch",
                    })
                    continue

            stats["checked_sessions"] += 1
            rows = self.conn.execute(
                "SELECT file_path, COALESCE(is_missing, 0) AS is_missing FROM scanned_files WHERE session_id = ?",
                (sid,),
            ).fetchall()

            s_missing = 0
            s_restored = 0
            for r in rows:
                fp = r["file_path"]
                was_missing = int(r["is_missing"]) == 1
                exists_now = Path(fp).is_file()

                if not exists_now and not was_missing:
                    self.conn.execute(
                        "UPDATE scanned_files SET is_missing = 1 WHERE file_path = ?",
                        (fp,),
                    )
                    stats["marked_missing"] += 1
                    s_missing += 1
                elif exists_now and was_missing:
                    self.conn.execute(
                        "UPDATE scanned_files SET is_missing = 0 WHERE file_path = ?",
                        (fp,),
                    )
                    stats["restored_found"] += 1
                    s_restored += 1

            if s_missing > 0 or s_restored > 0:
                stats["details"].append({
                    "session_id": sid,
                    "target": target_name,
                    "session_date": session_date,
                    "folder": folder,
                    "marked_missing": s_missing,
                    "restored": s_restored,
                })

        self.conn.commit()

        # Write report if logs_dir is provided and there were skipped sessions or file changes
        if logs_dir and (stats["skipped_details"] or stats["details"]):
            logs_dir.mkdir(parents=True, exist_ok=True)
            ts_file = datetime.now().strftime("%Y%m%d_%H%M%S")
            report_path = logs_dir / f"SyncWithDisk_{ts_file}.txt"
            lines = [
                "Sync with Disk Report",
                f"Timestamp: {datetime.now().isoformat(timespec='seconds')}",
                f"Checked: {stats['checked_sessions']} | Skipped: {stats['skipped_offline_or_mismatch']} | "
                f"MarkedMissing: {stats['marked_missing']} | Restored: {stats['restored_found']}",
                "=" * 80,
            ]
            if stats["skipped_details"]:
                lines.append(f"[SKIPPED SESSIONS: {len(stats['skipped_details'])}]")
                for item in stats["skipped_details"]:
                    lbl_info = f" (expected=[{item['expected_label']}], current=[{item['current_label']}])"
                    lines.append(
                        f"  - session_id={item['session_id']} target={item['target']} date={item['session_date']} "
                        f"reason={item['reason']}{lbl_info} folder={item['folder']}"
                    )
                lines.append("-" * 80)
            if stats["details"]:
                lines.append(f"[UPDATED SESSIONS: {len(stats['details'])}]")
                for d in stats["details"]:
                    lines.append(
                        f"  - session_id={d['session_id']} target={d['target']} date={d['session_date']} "
                        f"missing={d['marked_missing']} restored={d['restored']} folder={d['folder']}"
                    )
            report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            stats["report_path"] = str(report_path)

        return stats

    def bulk_delete_sessions(self, session_ids: list[int]) -> dict:
        """Permanently delete specified sessions and their scanned_files rows."""
        clean_ids = [int(sid) for sid in session_ids if int(sid) > 0]
        if not clean_ids:
            return {"deleted_sessions": 0, "deleted_files": 0}

        placeholders = ",".join("?" for _ in clean_ids)
        cur_files = self.conn.execute(
            f"DELETE FROM scanned_files WHERE session_id IN ({placeholders})",
            clean_ids,
        )
        cur_sess = self.conn.execute(
            f"DELETE FROM sessions WHERE id IN ({placeholders})",
            clean_ids,
        )
        self.conn.commit()
        return {
            "deleted_sessions": cur_sess.rowcount,
            "deleted_files": cur_files.rowcount,
        }

    def relocate_session_folder(
        self, session_id: int, new_folder_path: str, get_label_fn=None
    ) -> dict:
        """Update a session's folder_path (and drive_label) and rebase scanned_files paths."""
        sid = int(session_id)
        new_folder = str(new_folder_path).strip().rstrip("\\/")
        if not os.path.isdir(new_folder):
            raise ValueError(f"Folder not found on disk: {new_folder}")

        row = self.conn.execute(
            "SELECT folder_path FROM sessions WHERE id = ?", (sid,)
        ).fetchone()
        if not row:
            raise ValueError(f"Session #{sid} not found.")

        old_folder = str(row["folder_path"] or "").strip().rstrip("\\/")
        new_label = get_label_fn(new_folder) if get_label_fn else None

        self.conn.execute(
            "UPDATE sessions SET folder_path = ?, drive_label = COALESCE(?, drive_label) WHERE id = ?",
            (new_folder, new_label, sid),
        )

        rebased = 0
        if old_folder:
            file_rows = self.conn.execute(
                "SELECT file_path FROM scanned_files WHERE session_id = ?", (sid,)
            ).fetchall()
            old_prefix = old_folder.lower()
            for r in file_rows:
                fp = str(r["file_path"] or "")
                if fp.lower().startswith(old_prefix):
                    rel = fp[len(old_folder):].lstrip("\\/")
                    new_fp = os.path.join(new_folder, rel)
                    is_missing = 0 if Path(new_fp).is_file() else 1
                    self.conn.execute(
                        "UPDATE scanned_files SET file_path = ?, is_missing = ? WHERE file_path = ? AND session_id = ?",
                        (new_fp, is_missing, fp, sid),
                    )
                    rebased += 1

        self.conn.commit()
        return {
            "session_id": sid,
            "new_folder_path": new_folder,
            "drive_label": new_label or "",
            "rebased_files": rebased,
        }

    # =========================================================================
    # RIGS & EQUIPMENT QUERIES
    # =========================================================================
    def get_rigs_detailed(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT r.id, r.name, COALESCE(r.is_active, 1) AS is_active,
                   c.id AS camera_id, c.name AS camera_name, c.is_mono,
                   o.focal_length_mm, o.reducer_factor, f.name AS filter_name, coalesce(o.color_hex,'#38bdf8') as color_hex
            FROM rigs r
            JOIN cameras c ON r.camera_id = c.id
            JOIN optics o ON r.optic_id = o.id
            JOIN filters f ON r.filter_id = f.id
            WHERE COALESCE(r.is_active, 1) = 1
            ORDER BY r.name
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_rigs_full_specs(self, include_inactive: bool = False) -> list[dict]:
        where_sql = "" if include_inactive else "WHERE COALESCE(r.is_active, 1) = 1"
        rows = self.conn.execute(
            f"""
            SELECT
                r.id,
                r.name,
                COALESCE(r.is_active, 1) AS is_active,
                c.id AS camera_id,
                COALESCE(c.name, 'Unknown Camera') AS camera_name,
                COALESCE(c.sensor_width_px, 3000) AS sensor_width_px,
                COALESCE(c.sensor_height_px, 3000) AS sensor_height_px,
                COALESCE(c.pixel_size_um, 3.76) AS pixel_size_um,
                COALESCE(c.is_mono, 0) AS is_mono,
                o.id AS optic_id,
                COALESCE(o.name, 'Unknown Optic') AS optic_name,
                COALESCE(o.focal_length_mm, 500.0) AS focal_length_mm,
                COALESCE(o.aperture_mm, 80.0) AS aperture_mm,
                COALESCE(o.reducer_factor, 1.0) AS reducer_factor,
                COALESCE(o.is_preferred, 0) AS is_optic_preferred,
                COALESCE(o.color_hex,'#38bdf8') AS color_hex,
                f.id AS filter_id,
                COALESCE(f.name, 'No Filter') AS filter_name,
                COALESCE(f.band_type, 'Broadband') AS band_type
            FROM rigs r
            LEFT JOIN cameras c ON r.camera_id = c.id
            LEFT JOIN optics o ON r.optic_id = o.id
            LEFT JOIN filters f ON r.filter_id = f.id
            {where_sql}
            ORDER BY COALESCE(r.is_active, 1) DESC, r.name
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def get_session_history_month(self, year: int, month: int) -> dict:
        prefix = f"{int(year):04d}-{int(month):02d}-"
        rows = self.conn.execute(
            """
            SELECT
                s.id AS session_id,
                s.target_id,
                t.canonical_name,
                s.session_date AS session_date,
                CASE WHEN UPPER(COALESCE(s.source_type, '')) = 'PLANNED' THEN 'PLANNED' ELSE 'LOGGED' END AS status,
                COALESCE(s.source_type, '') AS source_type,
                COALESCE(s.frame_count, 0) AS frames,
                COALESCE(s.total_integration_sec, 0.0) / 3600.0 AS hours,
                r.name AS rig_name,
                c.name AS camera_name,
                o.name AS optic_name,
                COALESCE(o.color_hex, '#38bdf8') AS optic_color,
                s.filter_name AS filter_name
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            LEFT JOIN rigs r ON r.id = s.rig_id
            LEFT JOIN cameras c ON c.id = r.camera_id
            LEFT JOIN optics o ON o.id = r.optic_id
            WHERE s.session_date LIKE ?
            ORDER BY s.session_date ASC, s.id ASC
            """,
            (prefix + "%",),
        ).fetchall()

        days_map: dict[str, dict] = {}
        for row in rows:
            item = dict(row)
            d = item.get("session_date")
            if not d:
                continue
            bucket = days_map.setdefault(d, {"date": d, "logged": [], "planned": []})
            is_planned = str(item.get("source_type", "")).upper() == "PLANNED"
            item["source_type"] = "PLANNED" if is_planned else "LOGGED"
            if is_planned:
                bucket["planned"].append(item)
            else:
                bucket["logged"].append(item)
        year_prefix = f"{int(year):04d}-"
        ytd_row = self.conn.execute(
            """
            SELECT
                SUM(CASE WHEN UPPER(COALESCE(source_type, '')) = 'PLANNED' THEN 1 ELSE 0 END) AS ytd_planned,
                SUM(CASE WHEN UPPER(COALESCE(source_type, '')) != 'PLANNED' THEN 1 ELSE 0 END) AS ytd_logged
            FROM sessions
            WHERE session_date LIKE ?
            """,
            (year_prefix + "%",),
        ).fetchone()
        ytd_logged = int((ytd_row["ytd_logged"] if ytd_row else 0) or 0)
        ytd_planned = int((ytd_row["ytd_planned"] if ytd_row else 0) or 0)

        return {
            "month": f"{int(year):04d}-{int(month):02d}",
            "days": [days_map[k] for k in sorted(days_map.keys())],
            "ytd_logged": ytd_logged,
            "ytd_planned": ytd_planned,
            "ytd_total": ytd_logged + ytd_planned,
        }

    # =========================================================================
    # TARGETS, METADATA ENRICHMENT & SESSIONS CRUD
    # =========================================================================
    def enrich_targets_from_catalog(self, catalog_entries: list[dict]) -> int:
        """
        Matches portfolio targets against OpenNGC/SIMBAD entries and well-known DSO/Exoplanet aliases
        to populate friendly names, object types, magnitude, major axis size, and canonical J2000 coordinates.
        """
        cat_lookup: dict[str, dict] = {}
        for item in catalog_entries:
            norm = _normalize_lookup_key(item.get("canonical_name") or "")
            if norm:
                cat_lookup[norm] = item
            raw_up = (item.get("canonical_name") or "").strip().upper()
            if raw_up:
                cat_lookup[raw_up] = item

        rows = self.conn.execute("SELECT * FROM targets").fetchall()
        updated_count = 0

        for r in rows:
            canon = r["canonical_name"] or ""
            norm_key = _normalize_lookup_key(canon)
            raw_key = canon.strip().upper()

            cur_common = (r["common_name"] or "").strip()
            cur_type = (r["target_type"] or "Unknown").strip()
            cur_ra = r["ra_deg"]
            cur_dec = r["dec_deg"]
            cur_mag = r["mag"]
            cur_major = r["major_arcmin"]

            new_common = cur_common
            new_type = cur_type
            new_ra = cur_ra
            new_dec = cur_dec
            new_mag = cur_mag
            new_major = cur_major

            # 1. Check built-in friendly names first
            known = WELL_KNOWN_FRIENDLY_TARGETS.get(norm_key) or WELL_KNOWN_FRIENDLY_TARGETS.get(raw_key)
            if known:
                if not new_common:
                    new_common = known[0]
                if not new_type or new_type == "Unknown":
                    new_type = known[1]

            # 2. Check OpenNGC / external catalog entries (also centers RA/DEC on catalog object center)
            cat_match = cat_lookup.get(norm_key) or cat_lookup.get(raw_key)
            if cat_match:
                if new_mag is None and cat_match.get("mag") is not None:
                    try:
                        new_mag = float(cat_match["mag"])
                    except (TypeError, ValueError):
                        pass
                if cat_match.get("major_arcmin") is not None:
                    try:
                        maj_val = float(cat_match["major_arcmin"])
                        if maj_val > 0 and (new_major is None or abs(new_major - maj_val) > 0.01):
                            new_major = maj_val
                    except (TypeError, ValueError):
                        pass
                if not new_common and cat_match.get("common_name"):
                    new_common = cat_match["common_name"]
                if (not new_type or new_type == "Unknown") and cat_match.get("target_type") not in (None, "", "Unknown"):
                    new_type = cat_match["target_type"]
                if cat_match.get("ra_deg") is not None:
                    new_ra = float(cat_match["ra_deg"])
                if cat_match.get("dec_deg") is not None:
                    new_dec = float(cat_match["dec_deg"])

            # 3. Infer Exoplanet type for standard host-star / transit designations
            if (not new_type or new_type == "Unknown") and EXOPLANET_RE.match(canon.strip()):
                new_type = "Exoplanet"

            # 4. Infer Star type for HIP/HD/HR/named stars if still Unknown
            if (not new_type or new_type == "Unknown") and re.match(r"^(HIP|HD|HR|SAO|TYC)\s*\d+", norm_key):
                new_type = "Star"

            ra_changed = (new_ra != cur_ra) and (
                new_ra is None or cur_ra is None or abs(float(new_ra) - float(cur_ra)) > 1e-4
            )
            dec_changed = (new_dec != cur_dec) and (
                new_dec is None or cur_dec is None or abs(float(new_dec) - float(cur_dec)) > 1e-4
            )

            if (
                new_common != cur_common
                or new_type != cur_type
                or ra_changed
                or dec_changed
                or new_mag != cur_mag
                or new_major != cur_major
            ):
                new_type = self.ensure_target_type(new_type, auto_commit=False)
                self.conn.execute(
                    """
                    UPDATE targets
                       SET common_name = ?, target_type = ?, ra_deg = ?, dec_deg = ?, mag = ?, major_arcmin = ?
                     WHERE id = ?
                    """,
                    (new_common, new_type, new_ra, new_dec, new_mag, new_major, r["id"]),
                )
                updated_count += 1

        if updated_count > 0:
            self.conn.commit()
        return updated_count

    def get_or_create_target(
        self,
        canonical_name: str,
        ra_deg: float | None = None,
        dec_deg: float | None = None,
        mag: float | None = None,
        major_arcmin: float | None = None,
        default_status: str = "In Progress",
    ) -> Target:
        clean = canonical_name.strip()
        norm_key = _normalize_lookup_key(clean)
        row = self.conn.execute(
            "SELECT * FROM targets WHERE LOWER(canonical_name) = LOWER(?)", (clean,)
        ).fetchone()
        if not row:
            all_rows = self.conn.execute("SELECT * FROM targets").fetchall()
            row = next((r for r in all_rows if _normalize_lookup_key(r["canonical_name"]) == norm_key), None)
        if row:
            return Target(
                id=row["id"],
                canonical_name=row["canonical_name"],
                common_name=row["common_name"],
                target_type=row["target_type"],
                ra_deg=row["ra_deg"],
                dec_deg=row["dec_deg"],
                mag=row["mag"],
                major_arcmin=row["major_arcmin"],
                status=row["status"],
                notes=row["notes"],
            )

        known = WELL_KNOWN_FRIENDLY_TARGETS.get(norm_key) or WELL_KNOWN_FRIENDLY_TARGETS.get(clean.upper())
        if known:
            init_common, init_type = known[0], known[1]
        elif EXOPLANET_RE.match(clean):
            init_common, init_type = "", "Exoplanet"
        elif re.match(r"^(HIP|HD|HR|SAO)\s*\d+", norm_key):
            init_common, init_type = "", "Star"
        else:
            init_common, init_type = "", "Unknown"

        now_iso = datetime.now().isoformat(timespec="seconds")
        cur = self.conn.execute(
            """
            INSERT INTO targets (
                canonical_name, common_name, target_type, ra_deg, dec_deg,
                mag, major_arcmin, status, import_datetime, last_mod_datetime
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (clean, init_common, init_type, ra_deg, dec_deg, mag, major_arcmin, default_status, now_iso, now_iso),
        )

        self.conn.commit()
        return Target(
            id=cur.lastrowid,
            canonical_name=clean,
            common_name=init_common,
            target_type=init_type,
            ra_deg=ra_deg,
            dec_deg=dec_deg,
            status=default_status,
        )

    def touch_target_mod(self, target_id: int, now_iso: str | None = None, auto_commit: bool = False):
        """Stamp last_mod_datetime directly on a target record using local time."""
        if not target_id:
            return
        if now_iso is None:
            now_iso = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            "UPDATE targets SET last_mod_datetime = ? WHERE id = ?",
            (now_iso, int(target_id)),
        )
        if auto_commit:
            self.conn.commit()

    def save_target(self, t: Target):
        now_iso = datetime.now().isoformat(timespec="seconds")
        t.target_type = self.ensure_target_type(t.target_type, auto_commit=False)
        self.conn.execute(
            """
            UPDATE targets
            SET canonical_name = ?, common_name = ?, target_type = ?, ra_deg = ?, dec_deg = ?,
                mag = ?, major_arcmin = ?, status = ?, notes = ?, last_mod_datetime = ?
            WHERE id = ?
            """,
            (
                t.canonical_name,
                t.common_name,
                t.target_type,
                t.ra_deg,
                t.dec_deg,
                t.mag,
                t.major_arcmin,
                t.status,
                t.notes,
                now_iso,
                t.id,
            ),
        )
        self.conn.commit()

    def find_existing_session(
        self,
        target_id: int,
        session_date: str,
        filter_name: str,
        exposure_sec: float,
        rig_id: int | None,
        gain: int | None = None,
        binning: int = 1,
    ) -> dict | None:
        safe_bin = max(1, int(binning or 1))
        row = self.conn.execute(
            """
            SELECT * FROM sessions
            WHERE target_id = ? AND session_date = ? AND LOWER(filter_name) = LOWER(?)
              AND ABS(exposure_sec - ?) < 0.01
              AND (rig_id IS ? OR rig_id = ?)
              AND (gain IS ? OR gain = ?)
              AND COALESCE(binning, 1) = ?
            """,
            (target_id, session_date, filter_name, exposure_sec, rig_id, rig_id, gain, gain, safe_bin),
        ).fetchone()
        return dict(row) if row else None

    def save_session(self, s: Session) -> int:
        from datetime import datetime, timezone
        now_iso = datetime.now().isoformat(timespec="seconds")
        safe_bin = max(1, int(getattr(s, "binning", 1) or 1))
        cam_id = getattr(s, "camera_id", None)
        if s.id is not None:
            self.touch_target_mod(s.target_id, now_iso, auto_commit=False)
            self.conn.execute(
                """
                UPDATE sessions
                SET target_id = ?, rig_id = ?, camera_id = ?, session_date = ?, filter_name = ?, calib_mask = ?,
                    frame_count = ?, exposure_sec = ?, total_integration_sec = ?, rotation_angle = ?,
                    gain = ?, binning = ?, sensor_temp = ?, source_type = ?, folder_path = ?, drive_label = ?,
                    notes = ?, last_mod_datetime = ?
                WHERE id = ?
                """,
                (
                    s.target_id,
                    s.rig_id,
                    cam_id,
                    s.session_date,
                    s.filter_name,
                    s.calib_mask,
                    s.frame_count,
                    s.exposure_sec,
                    s.total_integration_sec,
                    s.rotation_angle,
                    s.gain,
                    safe_bin,
                    s.sensor_temp,
                    s.source_type,
                    s.folder_path,
                    s.drive_label,
                    s.notes,
                    now_iso,
                    s.id,
                ),
            )
            self.conn.commit()
            return s.id

        self.touch_target_mod(s.target_id, now_iso, auto_commit=False)
        cur = self.conn.execute(
            """
            INSERT INTO sessions (
                target_id, rig_id, camera_id, session_date, filter_name, calib_mask,
                frame_count, exposure_sec, total_integration_sec, rotation_angle,
                gain, binning, sensor_temp, source_type, folder_path, drive_label,
                notes, import_datetime, last_mod_datetime
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s.target_id,
                s.rig_id,
                cam_id,
                s.session_date,
                s.filter_name,
                s.calib_mask,
                s.frame_count,
                s.exposure_sec,
                s.total_integration_sec,
                s.rotation_angle,
                s.gain,
                safe_bin,
                s.sensor_temp,
                s.source_type,
                s.folder_path,
                s.drive_label,
                s.notes,
                now_iso,
                now_iso,
            ),
        )
        # Preserve original import_datetime on existing targets; only refresh last_mod_datetime
        self.conn.execute(
            "UPDATE targets SET import_datetime = COALESCE(import_datetime, ?), last_mod_datetime = ? WHERE id = ?",
            (now_iso, now_iso, int(s.target_id)),
        )
        self.conn.commit()
        return cur.lastrowid

    def get_sessions_for_target(self, target_id: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT
                s.*,
                COALESCE(r.name, 'Unassigned Rig') AS rig_name,
                c.name AS effective_camera_name,
                c.is_mono AS is_mono,
                (SELECT COUNT(*) FROM scanned_files sf WHERE sf.session_id = s.id AND COALESCE(sf.is_missing, 0) = 1) AS missing_files_count,
                (SELECT COUNT(*) FROM scanned_files sf WHERE sf.session_id = s.id) AS tracked_files_count
            FROM sessions s
            LEFT JOIN rigs r ON s.rig_id = r.id
            LEFT JOIN cameras c ON COALESCE(s.camera_id, r.camera_id) = c.id
            WHERE s.target_id = ?
            ORDER BY s.session_date DESC, s.id DESC
            """,
            (target_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_target_filter_goals(self, target_id: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT id, target_id, filter_band, goal_hours
            FROM target_filter_goals
            WHERE target_id = ?
            ORDER BY id ASC
            """,
            (int(target_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_target_filter_goals(
        self,
        target_id: int,
        goals: list[dict],
        auto_commit: bool = True,
    ) -> float | None:
        """
        Replaces per-filter goals for a target.
        If any valid rows exist, returns their sum (to keep total_goal_hours in sync);
        otherwise returns None.
        """
        tid = int(target_id)
        self.conn.execute("DELETE FROM target_filter_goals WHERE target_id = ?", (tid,))

        cleaned: list[tuple[int, str, float]] = []
        seen_bands: set[str] = set()
        for g in goals or []:
            band = str(g.get("filter_band") or "").strip()
            try:
                hrs = round(float(g.get("goal_hours") or 0.0), 2)
            except (TypeError, ValueError):
                hrs = 0.0
            if not band or hrs <= 0:
                continue
            key = band.lower()
            if key in seen_bands:
                continue
            seen_bands.add(key)
            cleaned.append((tid, band, hrs))

        if cleaned:
            self.conn.executemany(
                "INSERT INTO target_filter_goals (target_id, filter_band, goal_hours) VALUES (?, ?, ?)",
                cleaned,
            )

        if auto_commit:
            self.conn.commit()

        return round(sum(x[2] for x in cleaned), 2) if cleaned else None

    def get_target_filter_breakdown(self, target_id: int) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT
                COALESCE(NULLIF(TRIM(s.filter_name), ''), 'No Filter') AS filter_name,
                COALESCE(NULLIF(TRIM(f.band_group), ''), '') AS band_group,
                SUM(s.frame_count) AS frames,
                SUM(s.total_integration_sec) AS total_sec
            FROM sessions s
            LEFT JOIN filters f ON LOWER(TRIM(s.filter_name)) = LOWER(TRIM(f.name))
            WHERE s.target_id = ?
            GROUP BY LOWER(COALESCE(NULLIF(TRIM(s.filter_name), ''), 'No Filter'))
            ORDER BY total_sec DESC
            """,
            (target_id,),
        ).fetchall()

        total_all_sec = sum(float(r["total_sec"] or 0.0) for r in rows) or 1.0
        breakdown = []
        for r in rows:
            sec = float(r["total_sec"] or 0.0)
            fname = r["filter_name"]
            breakdown.append({
                "filter_name": fname,
                "band_group": r["band_group"],
                "frames": int(r["frames"] or 0),
                "hours": round(sec / 3600.0, 2),
                "pct": round((sec / total_all_sec) * 100.0, 1),
                "color": get_filter_badge_color(fname),
            })
        return breakdown

    def get_portfolio_summary(self) -> list[dict]:
        targets = self.conn.execute("SELECT * FROM targets ORDER BY canonical_name").fetchall()
        results: list[dict] = []
        type_map = {
            row["name"].lower(): row["acronym"]
            for row in self.conn.execute("SELECT name, acronym FROM target_types").fetchall()
        }

        for t in targets:
            tid = t["id"]
            sess_rows = self.conn.execute(
                """
                SELECT
                    COUNT(id) AS session_count,
                    COALESCE(SUM(frame_count), 0) AS total_frames,
                    COALESCE(SUM(total_integration_sec), 0.0) AS total_sec,
                    MAX(session_date) AS last_date,
                    SUM(CASE WHEN UPPER(COALESCE(source_type, '')) = 'PLANNED' THEN 1 ELSE 0 END) AS planned_count
                FROM sessions
                WHERE target_id = ?
                """,
                (tid,),
            ).fetchone()
            bin_rows = self.conn.execute(
                "SELECT DISTINCT COALESCE(binning, 1) AS b FROM sessions WHERE target_id = ? ORDER BY b",
                (tid,),
            ).fetchall()
            binnings = [int(r["b"]) for r in bin_rows]

            eq_rows = self.conn.execute(
                """
                SELECT
                    r.optic_id AS optic_id,
                    COALESCE(s.camera_id, r.camera_id) AS camera_id,
                    s.folder_path AS folder_path,
                    s.source_type as source_type
                FROM sessions s
                LEFT JOIN rigs r ON r.id = s.rig_id
                WHERE s.target_id = ?
                """,
                (tid,),
            ).fetchall()
            optic_ids = sorted({int(r["optic_id"]) for r in eq_rows if r["optic_id"] is not None})
            camera_ids = sorted({int(r["camera_id"]) for r in eq_rows if r["camera_id"] is not None})
            folder_paths = sorted({str(r["folder_path"]).strip() for r in eq_rows if (r["folder_path"] or "").strip()})
            has_archived_sessions = any(str(r["source_type"] or "").upper() == "ARCHIVED" for r in eq_rows)

            breakdown = self.get_target_filter_breakdown(tid)
            total_sec = float(sess_rows["total_sec"] or 0.0)
            total_hours = round(total_sec / 3600.0, 2)

            if breakdown:
                filters_summary = " • ".join(f"{b['filter_name']}: {b['hours']:.1f}h" for b in breakdown)
                hours_by_filter = {b["filter_name"].upper(): b["hours"] for b in breakdown}
            else:
                filters_summary = "No sessions yet"
                hours_by_filter = {}

            t_type = t["target_type"] or "Unknown"
            acronym = type_map.get(t_type.lower()) or get_target_type_acronym(t_type)

            filter_goals = self.get_target_filter_goals(tid)
            results.append({
                "id": tid,
                "canonical_name": t["canonical_name"],
                "common_name": t["common_name"],
                "target_type": t_type,
                "type_acronym": acronym,
                "ra_deg": t["ra_deg"],
                "dec_deg": t["dec_deg"],
                "mag": t["mag"],
                "major_arcmin": t["major_arcmin"],
                "status": t["status"],
                "notes": t["notes"],
                "session_count": int(sess_rows["session_count"] or 0),
                "total_frames": int(sess_rows["total_frames"] or 0),
                "total_hours": total_hours,
                "last_date": sess_rows["last_date"] or "-",
                "filters_summary": filters_summary,
                "filter_breakdown": breakdown,
                "hours_by_filter": hours_by_filter,
                "binnings": binnings,
                "has_planned_sessions": int(sess_rows["planned_count"] or 0) > 0,
                "optic_ids": optic_ids,
                "camera_ids": camera_ids,
                "folder_paths": folder_paths,
                "has_archived_sessions": has_archived_sessions,
                "import_datetime": t["import_datetime"],
                "last_mod_datetime": t["last_mod_datetime"],
                "goal_camera_mode": t["goal_camera_mode"],
                "total_goal_hours": t["total_goal_hours"],
                "goal_optic_id": t["goal_optic_id"],
                "filter_goals": filter_goals,
            })

        return results

    # =========================================================================
    # ARCHIVE SESSION (KEEP HISTORY, DELETE RAW FITS)
    # =========================================================================
    def get_session_archive_preview(self, session_id: int, get_label_fn) -> dict:
        s = self.conn.execute(
            """
            SELECT s.*, t.canonical_name, COALESCE(r.name, 'Unassigned Rig') AS rig_name
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            LEFT JOIN rigs r ON r.id = s.rig_id
            WHERE s.id = ?
            """,
            (int(session_id),),
        ).fetchone()
        if not s:
            return {"ok": False, "error": "Session not found."}

        src_type = str(s["source_type"] or "FITS").upper()
        if src_type == "PLANNED":
            return {"ok": False, "error": "Planned sessions have no raw files to archive."}
        if src_type == "ARCHIVED":
            return {"ok": False, "error": "This session is already archived."}

        folder = str(s["folder_path"] or "").strip()
        expected_label = str(s["drive_label"] or "").strip()

        rows = self.conn.execute(
            "SELECT file_path FROM scanned_files WHERE session_id = ?",
            (int(session_id),),
        ).fetchall()

        if folder:
            drive_root = os.path.splitdrive(folder)[0] + "\\"
            if not os.path.exists(drive_root):
                return {"ok": False, "error": f"Drive {drive_root} is offline."}
            if expected_label:
                current_label = get_label_fn(folder)
                if not current_label or current_label.lower() != expected_label.lower():
                    return {
                        "ok": False,
                        "error": f"Drive label mismatch: expected [{expected_label}], found [{current_label or 'unknown'}].",
                    }

        existing_files = 0
        total_bytes = 0
        for r in rows:
            p = Path(r["file_path"])
            if p.is_file():
                existing_files += 1
                try:
                    total_bytes += p.stat().st_size
                except Exception:
                    pass

        return {
            "ok": True,
            "session_id": int(s["id"]),
            "canonical_name": s["canonical_name"],
            "session_date": s["session_date"],
            "rig_name": s["rig_name"],
            "filter_name": s["filter_name"] or "No Filter",
            "frame_count": int(s["frame_count"] or 0),
            "exposure_sec": float(s["exposure_sec"] or 0.0),
            "total_hours": round(float(s["total_integration_sec"] or 0.0) / 3600.0, 2),
            "folder_path": folder,
            "tracked_count": len(rows),
            "existing_files": existing_files,
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 1),
            "total_gb": round(total_bytes / (1024 ** 3), 2),
        }

    def archive_session(self, session_id: int, get_label_fn, remove_empty_folder: bool = False) -> dict:

        preview = self.get_session_archive_preview(session_id, get_label_fn)
        if not preview.get("ok"):
            return preview

        rows = self.conn.execute(
            "SELECT file_path FROM scanned_files WHERE session_id = ?",
            (int(session_id),),
        ).fetchall()

        deleted_files = 0
        freed_bytes = 0
        errors = []
        for r in rows:
            p = Path(r["file_path"])
            if not p.is_file():
                continue
            try:
                sz = p.stat().st_size
                # Move file into local _Archive subfolder instead of deleting it
                archive_dir = p.parent / ARCHIVE_DIR_NAME
                archive_dir.mkdir(parents=True, exist_ok=True)
                dest = archive_dir / p.name
                if dest.exists():
                    ts_suffix = datetime.now().strftime("%Y%m%d_%H%M%S")
                    dest = archive_dir / f"{p.stem}_{ts_suffix}{p.suffix}"
                shutil.move(str(p), str(dest))
                deleted_files += 1
                freed_bytes += sz
            except Exception as exc:
                errors.append(f"{p.name}: {exc}")

        folder_removed = False
        folder = preview.get("folder_path") or ""
        if remove_empty_folder and folder:
            fp = Path(folder)
            if fp.is_dir():
                try:
                    if not any(fp.iterdir()):
                        fp.rmdir()
                        folder_removed = True
                except Exception:
                    pass

        # Append archive date to notes
        today_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        archive_tag = f"[Archived on {today_str}]"
        cur_row = self.conn.execute(
            "SELECT COALESCE(notes, '') AS notes FROM sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        old_notes = (cur_row["notes"] or "").strip() if cur_row else ""
        new_notes = f"{old_notes}\n{archive_tag}".strip() if old_notes else archive_tag

        # Freeze session as ARCHIVED and clear scanned_files rows
        self.conn.execute(
            "UPDATE sessions SET source_type = 'ARCHIVED', notes = ? WHERE id = ?",
            (new_notes, int(session_id)),
        )
        self.conn.execute(
            "DELETE FROM scanned_files WHERE session_id = ?",
            (int(session_id),),
        )
        self.conn.commit()

        return {
            "ok": True,
            "session_id": int(session_id),
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "freed_gb": round(freed_bytes / (1024 ** 3), 2),
            "freed_mb": round(freed_bytes / (1024 * 1024), 1),
            "folder_removed": folder_removed,
            "archived_date": today_str,
            "errors": errors,
        }

    def restore_session(self, session_id: int) -> dict:
        """
        Restore an ARCHIVED session by moving files back from folder_path/_Archive,
        setting source_type='FITS', and re-indexing the restored files in scanned_files.
        """
        conn = self.conn
        cur = conn.cursor()
        row = cur.execute(
            "SELECT id, folder_path, source_type, exposure_sec, notes FROM sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "Session not found."}
        if str(row["source_type"] or "").upper() != "ARCHIVED":
            return {"ok": False, "error": "Session is not archived."}

        folder_raw = (row["folder_path"] or "").strip()
        if not folder_raw:
            return {"ok": False, "error": "Session has no folder path recorded."}

        session_dir = Path(folder_raw)
        if not session_dir.exists() or not session_dir.is_dir():
            return {"ok": False, "error": f"Session folder is offline or missing: {session_dir}"}

        # Locate _Archive case-insensitively
        archive_dir = None
        for entry in session_dir.iterdir():
            if entry.is_dir() and entry.name.lower() == ARCHIVE_DIR_NAME.lower():
                archive_dir = entry
                break

        if archive_dir is None or not archive_dir.exists():
            return {"ok": False, "error": f"No {ARCHIVE_DIR_NAME} folder found in {session_dir}"}

        archived_files = [p for p in sorted(archive_dir.iterdir()) if p.is_file()]
        if not archived_files:
            return {"ok": False, "error": f"{ARCHIVE_DIR_NAME} folder is empty."}

        restored_paths: list[Path] = []
        errors: list[str] = []
        for src in archived_files:
            dest = session_dir / src.name
            if dest.exists():
                errors.append(f"{src.name}: destination already exists.")
                continue
            try:
                shutil.move(str(src), str(dest))
                restored_paths.append(dest)
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")

        if not restored_paths:
            return {"ok": False, "error": "No files could be restored.", "errors": errors}

        # Re-index restored files into scanned_files
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cur.executemany(
            "INSERT OR IGNORE INTO scanned_files (session_id, file_path) VALUES (?, ?)",
            [(int(session_id), str(p)) for p in restored_paths],
        )

        # Update session status and frame count
        exp_sec = float(row["exposure_sec"] or 0.0)
        total_int = round(len(restored_paths) * exp_sec, 2)
        existing_notes = (row["notes"] or "").strip()
        restore_note = f"[Restored on {now_str}: {len(restored_paths)} file(s)]"
        new_notes = f"{existing_notes}\n{restore_note}".strip() if existing_notes else restore_note

        cur.execute(
            """
            UPDATE sessions
            SET source_type = 'FITS',
                frame_count = ?,
                total_integration_sec = ?,
                notes = ?
            WHERE id = ?
            """,
            (len(restored_paths), total_int, new_notes, int(session_id)),
        )
        conn.commit()

        # Remove _Archive folder if now empty
        try:
            if not any(archive_dir.iterdir()):
                archive_dir.rmdir()
        except Exception:
            pass

        return {
            "ok": True,
            "restored_count": len(restored_paths),
            "errors": errors,
        }

    # =========================================================================
    # CALIBRATION LIBRARIES (v1.3.0)
    # =========================================================================
    def delete_calib_library_by_id(self, lib_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT id, folder_path FROM calib_libraries WHERE id = ?",
            (int(lib_id),),
        ).fetchone()
        if not row:
            return None
        self.conn.execute("DELETE FROM calib_libraries WHERE id = ?", (int(lib_id),))
        self.conn.commit()
        return dict(row)

    def replace_calib_libraries(self, records: list[dict]) -> int:
        now_iso = datetime.now().isoformat(timespec="seconds")
        self.conn.execute("DELETE FROM calib_libraries")
        if records:
            self.conn.executemany(
                """
                INSERT OR REPLACE INTO calib_libraries (
                    frame_type, folder_path, drive_label, camera_name, filter_name,
                    exposure_sec, gain, offset, sensor_temp, binning,
                    frame_count, oldest_date, newest_date, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        r["frame_type"],
                        r["folder_path"],
                        r.get("drive_label", ""),
                        r.get("camera_name", ""),
                        r.get("filter_name", ""),
                        r.get("exposure_sec"),
                        r.get("gain"),
                        r.get("offset"),
                        r.get("sensor_temp"),
                        int(r.get("binning") or 1),
                        int(r.get("frame_count") or 0),
                        r.get("oldest_date"),
                        r.get("newest_date"),
                        r.get("source", "fits"),
                        now_iso,
                    )
                    for r in records
                ],
            )
        self.conn.commit()
        return len(records)

    def get_calib_libraries(self) -> list[dict]:
        rows = self.conn.execute(
            """
            SELECT * FROM calib_libraries
            ORDER BY frame_type ASC, camera_name ASC, filter_name ASC,
                     exposure_sec ASC, sensor_temp ASC, folder_path ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _matches_exclude_pattern(text: str, patterns: list[str]) -> str | None:
        import fnmatch
        low = (text or "").strip().lower()
        if not low:
            return None
        for raw in patterns or []:
            pat = (raw or "").strip().lower()
            if not pat:
                continue
            if any(ch in pat for ch in ("*", "?", "[")):
                if fnmatch.fnmatch(low, pat) or fnmatch.fnmatch(os.path.basename(low), pat):
                    return raw
            elif pat in low:
                return raw
        return None

    @staticmethod
    def _night_from_date_obs(date_obs: str | None, fallback_mtime: float | None) -> str | None:
        from fits_scanner import compute_astronomical_night
        if date_obs and str(date_obs).strip():
            return compute_astronomical_night(str(date_obs).strip(), fallback_mtime or 0.0)
        if fallback_mtime and fallback_mtime > 0:
            return compute_astronomical_night(None, fallback_mtime)
        return None

    def run_fix_min_session_date(
        self,
        *,
        logs_dir: Path,
        exclude_keywords: list[str],
        excluded_action: str = "ignore",   # "ignore" | "cleanup" | "cancel"
        cleanup_mode: str = "log_only",     # "log_only" (safe default for testing)
        dry_run: bool = False,
        get_label_fn=None,
    ) -> dict:
        from fits_scanner import read_fits_header_fast

        logs_dir.mkdir(parents=True, exist_ok=True)
        ts_file = datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = logs_dir / f"FIX_MinSessionDate_{ts_file}.txt"

        report_lines = [
            f"FIX_MinSessionDate Report",
            f"Timestamp: {datetime.now().isoformat(timespec='seconds')}",
            f"DryRun: {dry_run} | ExcludedAction: {excluded_action} | CleanupMode: {cleanup_mode}",
            f"ExcludeKeywords: {', '.join(exclude_keywords) if exclude_keywords else '(none)'}",
            "=" * 80,
        ]

        sessions = self.conn.execute(
            """
            SELECT s.id, s.target_id, t.canonical_name, s.session_date, s.source_type,
                   s.folder_path, s.drive_label, s.frame_count, s.total_integration_sec,
                   COALESCE(s.min_date_obs, '') AS min_date_obs
            FROM sessions s
            JOIN targets t ON t.id = s.target_id
            WHERE UPPER(COALESCE(s.source_type, 'FITS')) != 'PLANNED'
            ORDER BY s.id ASC
            """
        ).fetchall()

        # Informational only: track multi-night folders (same folder shared by multiple sessions)
        folder_counts: dict[str, list[int]] = {}
        for s in sessions:
            fp = os.path.normcase(os.path.normpath((s["folder_path"] or "").strip()))
            if fp:
                folder_counts.setdefault(fp, []).append(int(s["id"]))

        excluded_matches: list[dict] = []
        excluded_ids: set[int] = set()
        for s in sessions:
            sid = int(s["id"])
            fp = (s["folder_path"] or "").strip()
            sf_rows = self.conn.execute(
                "SELECT file_path, COALESCE(date_obs, '') AS date_obs FROM scanned_files WHERE session_id = ?",
                (sid,),
            ).fetchall()
            matched_kw = self._matches_exclude_pattern(fp, exclude_keywords)
            matched_file = ""
            if not matched_kw:
                for r in sf_rows:
                    kw = self._matches_exclude_pattern(r["file_path"], exclude_keywords)
                    if kw:
                        matched_kw = kw
                        matched_file = r["file_path"]
                        break
            if matched_kw:
                excluded_ids.add(sid)
                excluded_matches.append({
                    "session_id": sid,
                    "target": s["canonical_name"],
                    "session_date": s["session_date"],
                    "source_type": s["source_type"],
                    "folder_path": fp,
                    "keyword": matched_kw,
                    "matched_file": matched_file,
                })

        if excluded_matches:
            report_lines.append(f"[EXCLUDED MATCHES FOUND: {len(excluded_matches)}]")
            for m in excluded_matches:
                report_lines.append(
                    f"  - session_id={m['session_id']} target={m['target']} date={m['session_date']} "
                    f"type={m['source_type']} kw={m['keyword']} folder={m['folder_path']}"
                )
            report_lines.append("-" * 80)

        if excluded_matches and excluded_action == "cancel":
            report_lines.append("[CANCELLED] Run aborted at excluded-matches prompt. No DB changes made.")
            report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
            return {
                "ok": False,
                "cancelled": True,
                "report_path": str(report_path),
                "excluded_matches": excluded_matches,
                "summary": {"checked": 0, "updated": 0, "unchanged": 0, "conflicts": 0, "logged_deletes": 0},
            }

        logged_deletes = 0
        if excluded_matches and excluded_action == "cleanup":
            for m in excluded_matches:
                logged_deletes += 1
                if not dry_run and cleanup_mode == "delete":
                    self.conn.execute(
                        "DELETE FROM scanned_files WHERE session_id = ?",
                        (m["session_id"],),
                    )
                    self.conn.execute(
                        "DELETE FROM sessions WHERE id = ?",
                        (m["session_id"],),
                    )
                    report_lines.append(
                        f"[DELETED_DB] session_id={m['session_id']} target={m['target']} "
                        f"date={m['session_date']} folder={m['folder_path']}"
                    )
                else:
                    report_lines.append(
                        f"[WOULD_DELETE_DB:{cleanup_mode}] session_id={m['session_id']} target={m['target']} "
                        f"date={m['session_date']} folder={m['folder_path']}"
                    )
            report_lines.append("-" * 80)

        summary = {
            "checked": 0,
            "updated": 0,
            "unchanged": 0,
            "conflicts": 0,
            "logged_deletes": logged_deletes,
            "sources": {"fits_files": 0, "archive_fits": 0, "db_date_obs": 0, "parent_folder": 0, "db_fallback": 0},
        }
        conflicts: list[dict] = []
        now_iso = datetime.now().isoformat(timespec="seconds")

        for s in sessions:
            sid = int(s["id"])
            if sid in excluded_ids and excluded_action == "cleanup":
                continue

            summary["checked"] += 1
            src_type = str(s["source_type"] or "FITS").upper()
            old_date = (s["session_date"] or "").strip()
            folder = (s["folder_path"] or "").strip()
            expected_label = (s["drive_label"] or "").strip()

            norm_fp = os.path.normcase(os.path.normpath(folder)) if folder else ""
            is_multi_night = bool(norm_fp and len(folder_counts.get(norm_fp, [])) > 1)
            if is_multi_night:
                report_lines.append(
                    f"[MULTI_NIGHT_FOLDER] session_id={sid} peers={folder_counts[norm_fp]} "
                    f"target={s['canonical_name']} folder={folder}"
                )

            drive_ok = True
            if folder and get_label_fn and expected_label:
                drive_root = os.path.splitdrive(folder)[0] + "\\"
                if os.path.exists(drive_root):
                    cur_label = get_label_fn(folder)
                    if cur_label and cur_label.lower() != expected_label.lower():
                        drive_ok = False

            nights: list[str] = []
            min_obs_candidates: list[str] = []
            source_used = "db_fallback"

            # 1. Physical FITS files tracked in scanned_files (filtered per session_id + exclude_keywords)
            if drive_ok:
                sf_rows = self.conn.execute(
                    "SELECT file_path, mtime, COALESCE(date_obs, '') AS date_obs FROM scanned_files WHERE session_id = ?",
                    (sid,),
                ).fetchall()
                for r in sf_rows:
                    fp_str = r["file_path"]
                    if self._matches_exclude_pattern(fp_str, exclude_keywords):
                        continue
                    p = Path(fp_str)
                    obs = (r["date_obs"] or "").strip()
                    if p.is_file():
                        if not obs:
                            try:
                                hdr = read_fits_header_fast(p)
                                obs = str(hdr.get("DATE-OBS") or "").strip()
                                if obs and not dry_run:
                                    self.conn.execute(
                                        "UPDATE scanned_files SET date_obs = ? WHERE file_path = ?",
                                        (obs, fp_str),
                                    )
                            except Exception:
                                obs = ""
                        nd = self._night_from_date_obs(obs, r["mtime"])
                        if nd:
                            nights.append(nd)
                            if obs:
                                min_obs_candidates.append(obs)
                            source_used = "fits_files"
                    elif obs:
                        # Offline file, but date_obs is already cached in DB
                        nd = self._night_from_date_obs(obs, r["mtime"])
                        if nd:
                            nights.append(nd)
                            min_obs_candidates.append(obs)
                            if source_used == "db_fallback":
                                source_used = "db_date_obs"

            # 2. For ARCHIVED sessions, check _Archive subfolder
            if not nights and src_type == "ARCHIVED" and folder and drive_ok:
                arch_dir = Path(folder) / ARCHIVE_DIR_NAME
                if arch_dir.is_dir():
                    for p in sorted(arch_dir.iterdir()):
                        if p.is_file() and p.suffix.lower() in (".fit", ".fits", ".fts"):
                            if self._matches_exclude_pattern(str(p), exclude_keywords):
                                continue
                            try:
                                hdr = read_fits_header_fast(p)
                                obs = str(hdr.get("DATE-OBS") or "").strip()
                                nd = self._night_from_date_obs(obs, p.stat().st_mtime)
                                if nd:
                                    nights.append(nd)
                                    if obs:
                                        min_obs_candidates.append(obs)
                                    source_used = "archive_fits"
                            except Exception:
                                continue

            # 3. Persisted min_date_obs on session
            if not nights and (s["min_date_obs"] or "").strip():
                obs = s["min_date_obs"].strip()
                nd = self._night_from_date_obs(obs, None)
                if nd:
                    nights.append(nd)
                    min_obs_candidates.append(obs)
                    source_used = "db_date_obs"

            # 4. Parent folder date fallback (skip for multi-night folders to avoid wrong shared mtime)
            #if not nights and not is_multi_night and folder and drive_ok:
            #    parent_dir = Path(folder).parent
            #    if parent_dir.is_dir():
            #        try:
            #            nd = self._night_from_date_obs(None, parent_dir.stat().st_mtime)
            #            if nd:
            #                nights.append(nd)
            #                source_used = "parent_folder"
            #        except Exception:
            #             pass

            # 5. Existing DB session_date fallback
            new_date = min(nights) if nights else old_date
            summary["sources"][source_used] = summary["sources"].get(source_used, 0) + 1
            best_obs = min(min_obs_candidates) if min_obs_candidates else (s["min_date_obs"] or "")

            if new_date and new_date != old_date:
                summary["updated"] += 1
                report_lines.append(
                    f"[UPDATE] session_id={sid} target={s['canonical_name']} "
                    f"{old_date} -> {new_date} (source={source_used})"
                )
                if not dry_run:
                    self.conn.execute(
                        """
                        UPDATE sessions
                        SET session_date = ?,
                            min_date_obs = COALESCE(NULLIF(?, ''), min_date_obs),
                            last_mod_datetime = ?
                        WHERE id = ?
                        """,
                        (new_date, best_obs, now_iso, sid),
                    )
            else:
                summary["unchanged"] += 1
                if not dry_run and best_obs and not s["min_date_obs"]:
                    self.conn.execute(
                        "UPDATE sessions SET min_date_obs = ? WHERE id = ?",
                        (best_obs, sid),
                    )

        if not dry_run:
            self.conn.commit()

        report_lines.append("=" * 80)
        report_lines.append(f"Summary: {summary}")

        # Avoid generating a duplicate .txt report during the pre-check dry_run
        written_report_path = ""
        if not dry_run:
            report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
            written_report_path = str(report_path)

        return {
            "ok": True,
            "dry_run": dry_run,
            "cleanup_mode": cleanup_mode,
            "report_path": written_report_path,
            "excluded_matches": excluded_matches,
            "conflicts": conflicts,
            "summary": summary,
        }

    def close(self):
        self.conn.close()

