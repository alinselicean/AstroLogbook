import ctypes
import os
from pathlib import Path
import sqlite3

DB_PATH = Path(__file__).resolve().parent / "astro_logbook.db"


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


def backfill_drive_labels(db_path: Path):
    if not db_path.exists():
        print(f"Database not found at: {db_path}")
        return

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    # 1. Ensure column exists
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    if "drive_label" not in cols:
        print("Adding 'drive_label' column to 'sessions' table...")
        conn.execute("ALTER TABLE sessions ADD COLUMN drive_label TEXT DEFAULT ''")
        conn.commit()

    # 2. Fetch sessions with a folder_path
    rows = conn.execute(
        "SELECT id, session_date, folder_path, drive_label FROM sessions WHERE folder_path IS NOT NULL AND TRIM(folder_path) != ''"
    ).fetchall()

    drive_cache: dict[str, str] = {}
    updated = 0
    offline_drives: set[str] = set()
    unlabeled_drives: set[str] = set()

    for r in rows:
        folder = r["folder_path"].strip()
        drive, _ = os.path.splitdrive(folder)
        drive_key = drive.upper()

        if drive_key not in drive_cache:
            root = drive_key + os.sep
            if drive_key and os.path.exists(root):
                drive_cache[drive_key] = get_drive_volume_label(root)
            else:
                drive_cache[drive_key] = ""
                if drive_key:
                    offline_drives.add(drive_key)

        label = drive_cache[drive_key]
        if drive_key and drive_key not in offline_drives and not label:
            unlabeled_drives.add(drive_key)

        if label and label != (r["drive_label"] or "").strip():
            conn.execute("UPDATE sessions SET drive_label = ? WHERE id = ?", (label, r["id"]))
            updated += 1

    conn.commit()
    conn.close()

    print("\n--- Backfill Summary ---")
    print(f"Total sessions with folder paths : {len(rows)}")
    print(f"Sessions updated with drive label: {updated}")
    print(f"Detected mounted drives          : { {k: v for k, v in drive_cache.items() if k not in offline_drives} }")
    if offline_drives:
        print(f"Offline / disconnected drives    : {sorted(offline_drives)} (connect them and re-run to label)")
    if unlabeled_drives:
        print(f"Mounted drives with NO label     : {sorted(unlabeled_drives)} (set a volume name in Windows Explorer)")


if __name__ == "__main__":
    backfill_drive_labels(DB_PATH)