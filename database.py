import sqlite3
from pathlib import Path
from models import Camera, Optic, Filter, Rig, Target, Session


class LogbookDatabase:
    """Manages SQLite persistence for equipment, rigs, target portfolio, and sessions."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self._create_tables()

    def _create_tables(self):
        cur = self.conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS cameras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                sensor_width_px INTEGER NOT NULL,
                sensor_height_px INTEGER NOT NULL,
                pixel_size_um REAL NOT NULL,
                is_mono INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS optics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                focal_length_mm REAL NOT NULL,
                aperture_mm REAL NOT NULL,
                reducer_factor REAL NOT NULL DEFAULT 1.0
            );

            CREATE TABLE IF NOT EXISTS filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                band_type TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rigs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                camera_id INTEGER NOT NULL,
                optic_id INTEGER NOT NULL,
                filter_id INTEGER,
                notes TEXT DEFAULT '',
                FOREIGN KEY (camera_id) REFERENCES cameras(id) ON DELETE RESTRICT,
                FOREIGN KEY (optic_id) REFERENCES optics(id) ON DELETE RESTRICT,
                FOREIGN KEY (filter_id) REFERENCES filters(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS targets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_name TEXT NOT NULL UNIQUE,
                common_name TEXT DEFAULT '',
                target_type TEXT DEFAULT 'Unknown',
                ra_deg REAL,
                dec_deg REAL,
                status TEXT NOT NULL DEFAULT 'In Progress',
                notes TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                target_id INTEGER NOT NULL,
                rig_id INTEGER,
                session_date TEXT NOT NULL,
                filter_name TEXT DEFAULT '',
                calib_mask INTEGER NOT NULL DEFAULT 0,
                frame_count INTEGER NOT NULL DEFAULT 0,
                exposure_sec REAL NOT NULL DEFAULT 0,
                total_integration_sec REAL NOT NULL DEFAULT 0,
                rotation_angle REAL,
                gain INTEGER,
                sensor_temp REAL,
                source_type TEXT NOT NULL DEFAULT 'FITS',
                folder_path TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                FOREIGN KEY (target_id) REFERENCES targets(id) ON DELETE CASCADE,
                FOREIGN KEY (rig_id) REFERENCES rigs(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS scanned_files (
                file_path TEXT PRIMARY KEY,
                size_bytes INTEGER NOT NULL,
                mtime REAL NOT NULL,
                session_id INTEGER,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
            );

            CREATE INDEX IF NOT EXISTS idx_sessions_target ON sessions(target_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_date ON sessions(session_date);
        """)
        existing_cols = {row[1] for row in cur.execute("PRAGMA table_info(sessions)").fetchall()}
        if "calib_mask" not in existing_cols:
            cur.execute("ALTER TABLE sessions ADD COLUMN calib_mask INTEGER NOT NULL DEFAULT 0")
        self.conn.commit()

    # =========================================================================
    # CAMERA OPERATIONS
    # =========================================================================
    def save_camera(self, cam: Camera) -> int:
        cur = self.conn.cursor()
        if cam.id is None:
            cur.execute(
                """INSERT INTO cameras (name, sensor_width_px, sensor_height_px, pixel_size_um, is_mono)
                   VALUES (?, ?, ?, ?, ?)""",
                (cam.name, cam.sensor_width_px, cam.sensor_height_px, cam.pixel_size_um, int(cam.is_mono)),
            )
            cam.id = cur.lastrowid
        else:
            cur.execute(
                """UPDATE cameras
                   SET name=?, sensor_width_px=?, sensor_height_px=?, pixel_size_um=?, is_mono=?
                   WHERE id=?""",
                (cam.name, cam.sensor_width_px, cam.sensor_height_px, cam.pixel_size_um, int(cam.is_mono), cam.id),
            )
        self.conn.commit()
        return cam.id

    def get_cameras(self) -> list[Camera]:
        rows = self.conn.execute("SELECT * FROM cameras ORDER BY name").fetchall()
        return [
            Camera(
                id=r["id"],
                name=r["name"],
                sensor_width_px=r["sensor_width_px"],
                sensor_height_px=r["sensor_height_px"],
                pixel_size_um=r["pixel_size_um"],
                is_mono=bool(r["is_mono"]),
            )
            for r in rows
        ]

    def delete_camera(self, camera_id: int):
        self.conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
        self.conn.commit()

    # =========================================================================
    # OPTIC OPERATIONS
    # =========================================================================
    def save_optic(self, opt: Optic) -> int:
        cur = self.conn.cursor()
        if opt.id is None:
            cur.execute(
                """INSERT INTO optics (name, focal_length_mm, aperture_mm, reducer_factor)
                   VALUES (?, ?, ?, ?)""",
                (opt.name, opt.focal_length_mm, opt.aperture_mm, opt.reducer_factor),
            )
            opt.id = cur.lastrowid
        else:
            cur.execute(
                """UPDATE optics
                   SET name=?, focal_length_mm=?, aperture_mm=?, reducer_factor=?
                   WHERE id=?""",
                (opt.name, opt.focal_length_mm, opt.aperture_mm, opt.reducer_factor, opt.id),
            )
        self.conn.commit()
        return opt.id

    def get_optics(self) -> list[Optic]:
        rows = self.conn.execute("SELECT * FROM optics ORDER BY name").fetchall()
        return [
            Optic(
                id=r["id"],
                name=r["name"],
                focal_length_mm=r["focal_length_mm"],
                aperture_mm=r["aperture_mm"],
                reducer_factor=r["reducer_factor"],
            )
            for r in rows
        ]

    def delete_optic(self, optic_id: int):
        self.conn.execute("DELETE FROM optics WHERE id = ?", (optic_id,))
        self.conn.commit()

    # =========================================================================
    # FILTER OPERATIONS
    # =========================================================================
    def save_filter(self, flt: Filter) -> int:
        cur = self.conn.cursor()
        if flt.id is None:
            cur.execute(
                "INSERT INTO filters (name, band_type) VALUES (?, ?)",
                (flt.name, flt.band_type),
            )
            flt.id = cur.lastrowid
        else:
            cur.execute(
                "UPDATE filters SET name=?, band_type=? WHERE id=?",
                (flt.name, flt.band_type, flt.id),
            )
        self.conn.commit()
        return flt.id

    def get_filters(self) -> list[Filter]:
        rows = self.conn.execute("SELECT * FROM filters ORDER BY name").fetchall()
        return [Filter(id=r["id"], name=r["name"], band_type=r["band_type"]) for r in rows]

    def delete_filter(self, filter_id: int):
        self.conn.execute("DELETE FROM filters WHERE id = ?", (filter_id,))
        self.conn.commit()

    # =========================================================================
    # RIG OPERATIONS
    # =========================================================================
    def save_rig(self, rig: Rig) -> int:
        cur = self.conn.cursor()
        if rig.id is None:
            cur.execute(
                """INSERT INTO rigs (name, camera_id, optic_id, filter_id, notes)
                   VALUES (?, ?, ?, ?, ?)""",
                (rig.name, rig.camera_id, rig.optic_id, rig.filter_id, rig.notes),
            )
            rig.id = cur.lastrowid
        else:
            cur.execute(
                """UPDATE rigs
                   SET name=?, camera_id=?, optic_id=?, filter_id=?, notes=?
                   WHERE id=?""",
                (rig.name, rig.camera_id, rig.optic_id, rig.filter_id, rig.notes, rig.id),
            )
        self.conn.commit()
        return rig.id

    def get_rigs_detailed(self) -> list[dict]:
        """Returns all rigs joined with component names and calculated effective focal length."""
        query = """
            SELECT 
                r.id, r.name, r.camera_id, r.optic_id, r.filter_id, r.notes,
                c.name AS camera_name, c.is_mono,
                o.name AS optic_name,
                ROUND(o.focal_length_mm * o.reducer_factor, 1) AS effective_focal_mm,
                COALESCE(f.name, 'No Filter') AS filter_name,
                COALESCE(f.band_type, 'Broadband') AS band_type
            FROM rigs r
            JOIN cameras c ON r.camera_id = c.id
            JOIN optics o ON r.optic_id = o.id
            LEFT JOIN filters f ON r.filter_id = f.id
            ORDER BY r.name
        """
        rows = self.conn.execute(query).fetchall()
        return [dict(r) for r in rows]

    def get_rigs_full_specs(self) -> list[dict]:
        """Returns all rigs with full sensor and optical specifications for FOV and sampling calculations."""
        query = """
            SELECT
                r.id, r.name, r.camera_id, r.optic_id, r.filter_id, r.notes,
                c.name AS camera_name,
                c.sensor_width_px,
                c.sensor_height_px,
                c.pixel_size_um,
                c.is_mono,
                o.name AS optic_name,
                o.focal_length_mm,
                o.aperture_mm,
                o.reducer_factor,
                ROUND(o.focal_length_mm * o.reducer_factor, 1) AS effective_focal_mm,
                COALESCE(f.name, 'No Filter') AS filter_name,
                COALESCE(f.band_type, 'Broadband') AS band_type
            FROM rigs r
            JOIN cameras c ON r.camera_id = c.id
            JOIN optics o ON r.optic_id = o.id
            LEFT JOIN filters f ON r.filter_id = f.id
            ORDER BY r.name
        """
        rows = self.conn.execute(query).fetchall()
        return [dict(r) for r in rows]

    def delete_rig(self, rig_id: int):
        self.conn.execute("DELETE FROM rigs WHERE id = ?", (rig_id,))
        self.conn.commit()

    # =========================================================================
    # TARGET & PORTFOLIO OPERATIONS
    # =========================================================================
    def save_target(self, target: Target) -> int:
        cur = self.conn.cursor()
        if target.id is None:
            cur.execute(
                """INSERT INTO targets (canonical_name, common_name, target_type, ra_deg, dec_deg, status, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    target.canonical_name,
                    target.common_name,
                    target.target_type,
                    target.ra_deg,
                    target.dec_deg,
                    target.status,
                    target.notes,
                ),
            )
            target.id = cur.lastrowid
        else:
            cur.execute(
                """UPDATE targets
                   SET canonical_name=?, common_name=?, target_type=?, ra_deg=?, dec_deg=?, status=?, notes=?
                   WHERE id=?""",
                (
                    target.canonical_name,
                    target.common_name,
                    target.target_type,
                    target.ra_deg,
                    target.dec_deg,
                    target.status,
                    target.notes,
                    target.id,
                ),
            )
        self.conn.commit()
        return target.id

    def get_or_create_target(
        self,
        canonical_name: str,
        ra_deg: float | None = None,
        dec_deg: float | None = None,
        default_status: str = "In Progress",
    ) -> Target:
        """Finds a target by case-insensitive canonical name or creates a new one."""
        row = self.conn.execute(
            "SELECT * FROM targets WHERE LOWER(canonical_name) = LOWER(?)",
            (canonical_name.strip(),),
        ).fetchone()

        if row:
            target = Target(
                id=row["id"],
                canonical_name=row["canonical_name"],
                common_name=row["common_name"],
                target_type=row["target_type"],
                ra_deg=row["ra_deg"],
                dec_deg=row["dec_deg"],
                status=row["status"],
                notes=row["notes"],
            )
            if (target.ra_deg is None and ra_deg is not None) or (target.dec_deg is None and dec_deg is not None):
                target.ra_deg = target.ra_deg if target.ra_deg is not None else ra_deg
                target.dec_deg = target.dec_deg if target.dec_deg is not None else dec_deg
                self.save_target(target)
            return target

        new_target = Target(
            canonical_name=canonical_name.strip(),
            ra_deg=ra_deg,
            dec_deg=dec_deg,
            status=default_status,
        )
        self.save_target(new_target)
        return new_target

    def get_target_by_id(self, target_id: int) -> Target | None:
        row = self.conn.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
        if not row:
            return None
        return Target(
            id=row["id"],
            canonical_name=row["canonical_name"],
            common_name=row["common_name"],
            target_type=row["target_type"],
            ra_deg=row["ra_deg"],
            dec_deg=row["dec_deg"],
            status=row["status"],
            notes=row["notes"],
        )

    def get_portfolio_summary(self, search_text: str = "", status_filter: str = "All") -> list[dict]:
        """Returns all targets with aggregated integration time, filter breakdown, and last session date."""
        where_clauses = ["1=1"]
        params = []

        if search_text.strip():
            where_clauses.append("(LOWER(t.canonical_name) LIKE ? OR LOWER(t.common_name) LIKE ?)")
            pattern = f"%{search_text.strip().lower()}%"
            params.extend([pattern, pattern])

        if status_filter and status_filter != "All":
            where_clauses.append("t.status = ?")
            params.append(status_filter)

        query = f"""
            SELECT
                t.id,
                t.canonical_name,
                t.common_name,
                t.target_type,
                t.ra_deg,
                t.dec_deg,
                t.status,
                t.notes,
                COALESCE(SUM(CASE WHEN s.source_type <> 'PLANNED' THEN s.total_integration_sec ELSE 0 END), 0) AS total_sec,
                COALESCE(SUM(CASE WHEN s.source_type <> 'PLANNED' THEN s.frame_count ELSE 0 END), 0) AS total_frames,
                MAX(s.session_date) AS last_session_date
            FROM targets t
            LEFT JOIN sessions s ON s.target_id = t.id
            WHERE {' AND '.join(where_clauses)}
            GROUP BY t.id
            ORDER BY last_session_date DESC NULLS LAST, t.canonical_name ASC
        """
        targets = [dict(r) for r in self.conn.execute(query, params).fetchall()]

        filter_rows = self.conn.execute("""
            SELECT
                target_id,
                COALESCE(NULLIF(TRIM(filter_name), ''), 'NoFilter') AS flt,
                SUM(total_integration_sec) AS sec
            FROM sessions
            WHERE source_type <> 'PLANNED'
            GROUP BY target_id, flt
            ORDER BY sec DESC
        """).fetchall()

        breakdown_map: dict[int, list[str]] = {}
        for fr in filter_rows:
            hours = fr["sec"] / 3600.0
            if hours > 0:
                breakdown_map.setdefault(fr["target_id"], []).append(f"{fr['flt']}: {hours:.1f}h")

        for t in targets:
            t["total_hours"] = round(t["total_sec"] / 3600.0, 2)
            t["filters_summary"] = " | ".join(breakdown_map.get(t["id"], [])) or "-"

        return targets

    def delete_target(self, target_id: int):
        self.conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        self.conn.commit()

    def update_targets_status(self, target_ids: list[int], new_status: str) -> int:
        """Updates status for all specified target IDs. Returns number of updated rows."""
        if not target_ids:
            return 0
        placeholders = ",".join("?" for _ in target_ids)
        cur = self.conn.execute(
            f"UPDATE targets SET status = ? WHERE id IN ({placeholders})",
            [new_status, *target_ids],
        )
        self.conn.commit()
        return cur.rowcount
        
    def merge_targets(self, source_target_id: int, dest_target_id: int):
        """Moves all sessions from source_target_id to dest_target_id, backfills missing metadata, and deletes source."""
        if source_target_id == dest_target_id:
            return

        src = self.get_target_by_id(source_target_id)
        dst = self.get_target_by_id(dest_target_id)
        if not src or not dst:
            return

        self.conn.execute(
            "UPDATE sessions SET target_id = ? WHERE target_id = ?",
            (dest_target_id, source_target_id),
        )

        if dst.ra_deg is None and src.ra_deg is not None:
            dst.ra_deg = src.ra_deg
        if dst.dec_deg is None and src.dec_deg is not None:
            dst.dec_deg = src.dec_deg
        if not dst.common_name and src.common_name:
            dst.common_name = src.common_name
        if src.notes:
            dst.notes = f"{dst.notes} | {src.notes}".strip(" |")

        self.save_target(dst)
        self.conn.execute("DELETE FROM targets WHERE id = ?", (source_target_id,))
        self.conn.commit()

    def split_sessions_to_target(
        self,
        session_ids: list[int],
        dest_target_name: str,
        delete_empty_source_id: int | None = None,
    ) -> int:
        """
        Moves the specified sessions to a new or existing target identified by dest_target_name.
        Optionally deletes delete_empty_source_id if it has no remaining sessions.
        Returns the destination target ID.
        """
        if not session_ids or not dest_target_name.strip():
            raise ValueError("Sessions and destination target name are required.")

        dest_target = self.get_or_create_target(dest_target_name.strip(), default_status="In Progress")

        placeholders = ",".join("?" for _ in session_ids)
        self.conn.execute(
            f"UPDATE sessions SET target_id = ? WHERE id IN ({placeholders})",
            [dest_target.id, *session_ids],
        )

        if delete_empty_source_id is not None and delete_empty_source_id != dest_target.id:
            rem = self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM sessions WHERE target_id = ?",
                (delete_empty_source_id,),
            ).fetchone()
            if rem and rem["cnt"] == 0:
                self.conn.execute("DELETE FROM targets WHERE id = ?", (delete_empty_source_id,))

        self.conn.commit()
        return dest_target.id

    # =========================================================================
    # SESSION & INCREMENTAL SCAN OPERATIONS
    # =========================================================================
    def save_session(self, session: Session) -> int:
        cur = self.conn.cursor()
        if session.id is None:
            cur.execute(
                """INSERT INTO sessions (
                       target_id, rig_id, session_date, filter_name, calib_mask, frame_count,
                       exposure_sec, total_integration_sec, rotation_angle, gain,
                       sensor_temp, source_type, folder_path, notes
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    session.target_id,
                    session.rig_id,
                    session.session_date,
                    session.filter_name,
                    session.calib_mask,
                    session.frame_count,
                    session.exposure_sec,
                    session.total_integration_sec,
                    session.rotation_angle,
                    session.gain,
                    session.sensor_temp,
                    session.source_type,
                    session.folder_path,
                    session.notes,
                ),
            )
            session.id = cur.lastrowid
        else:
            cur.execute(
                """UPDATE sessions
                   SET target_id=?, rig_id=?, session_date=?, filter_name=?, calib_mask=?, frame_count=?,
                       exposure_sec=?, total_integration_sec=?, rotation_angle=?, gain=?,
                       sensor_temp=?, source_type=?, folder_path=?, notes=?
                   WHERE id=?""",
                (
                    session.target_id,
                    session.rig_id,
                    session.session_date,
                    session.filter_name,
                    session.calib_mask,
                    session.frame_count,
                    session.exposure_sec,
                    session.total_integration_sec,
                    session.rotation_angle,
                    session.gain,
                    session.sensor_temp,
                    session.source_type,
                    session.folder_path,
                    session.notes,
                    session.id,
                ),
            )
        self.conn.commit()
        return session.id

    def get_sessions_for_target(self, target_id: int) -> list[dict]:
        """Returns all sessions for a specific target, joined with the rig name."""
        query = """
            SELECT
                s.*,
                COALESCE(r.name, 'Unassigned Rig') AS rig_name
            FROM sessions s
            LEFT JOIN rigs r ON s.rig_id = r.id
            WHERE s.target_id = ?
            ORDER BY s.session_date DESC, s.id DESC
        """
        rows = self.conn.execute(query, (target_id,)).fetchall()
        return [dict(r) for r in rows]

    def find_existing_session(
        self,
        target_id: int,
        session_date: str,
        filter_name: str,
        exposure_sec: float,
        rig_id: int | None,
    ) -> dict | None:
        """Checks if a matching non-planned session already exists for the same target, night, filter, and exposure."""
        query = """
            SELECT * FROM sessions
            WHERE target_id = ?
              AND session_date = ?
              AND LOWER(TRIM(filter_name)) = LOWER(TRIM(?))
              AND ABS(exposure_sec - ?) < 0.05
              AND source_type <> 'PLANNED'
              AND (rig_id IS ? OR rig_id = ?)
            LIMIT 1
        """
        row = self.conn.execute(
            query,
            (target_id, session_date, filter_name, exposure_sec, rig_id, rig_id),
        ).fetchone()
        return dict(row) if row else None

    def delete_session(self, session_id: int):
        self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.conn.commit()

    def get_scanned_files_index(self) -> dict[str, tuple[int, float]]:
        """Returns {file_path: (size_bytes, mtime)} for fast incremental scan filtering."""
        rows = self.conn.execute("SELECT file_path, size_bytes, mtime FROM scanned_files").fetchall()
        return {r["file_path"]: (r["size_bytes"], r["mtime"]) for r in rows}

    def mark_files_scanned(self, file_records: list[tuple[str, int, float, int | None]]):
        """Records processed FITS files so subsequent scans ignore already imported frames."""
        if not file_records:
            return
        self.conn.executemany(
            """INSERT OR REPLACE INTO scanned_files (file_path, size_bytes, mtime, session_id)
               VALUES (?, ?, ?, ?)""",
            file_records,
        )
        self.conn.commit()

    def close(self):
        self.conn.close()