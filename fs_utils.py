from pathlib import Path
from send2trash import send2trash


def safe_recycle(path: str | Path) -> bool:
    """Send a file or folder to the OS Recycle Bin / Trash instead of hard deleting it.

    Returns True if the path existed and was moved to Recycle Bin, False if it did not exist.
    """
    target = Path(path)
    if not target.exists():
        return False
    send2trash(str(target))
    return True