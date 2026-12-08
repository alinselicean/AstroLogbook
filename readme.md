\# Astro Session Logbook \& Multi-Rig Planner



A fast, local desktop application built with Python and Tkinter to manage astrophotography projects, automate FITS archive indexing, track multi-rig equipment setups, and plan multi-rig imaging sessions.



\## Key Features



\### 1. Fast Header-Only FITS Scanner

\- \*\*Zero-Pixel Overhead:\*\* Reads only the 2880-byte ASCII FITS header blocks up to `END` without loading image pixel arrays.

\- \*\*Siril-Aware Directory Traversal:\*\* Scans `lights` folders recursively while ignoring post-processed derivatives and short test sequences below a configurable minimum exposure threshold.

\- \*\*Incremental Indexing:\*\* Tracks scanned file paths, sizes, and modification timestamps in SQLite (`scanned\_files`) alongside logical session matching (`Target + Astronomical Night + Filter + Exposure + Rig`) to prevent duplicates even when archiving files across drives.

\- \*\*Calibration Bitmask Tracking:\*\* Automatically detects sibling calibration sets (`D` = Darks, `F` = Flats, `B` = Bias, `DF` = Dark-Flats) per astronomical night.



\### 2. Master-Detail Target Portfolio

\- \*\*Persistent SQLite Storage:\*\* Aggregates total integration time, frame counts, per-filter breakdowns, and CAA/rotator angles per target.

\- \*\*Portfolio Curation:\*\* Supports target merging (`Merge Into...`), session splitting (`Split Selected...`), inline preview renaming, batch rig assignment, double-click editing, and context menus.



\### 3. Modular Equipment \& Rig Manager

\- Configure \*\*Cameras\*\* (sensor resolution, pixel size, mono/color), \*\*Optics\*\* (focal length, aperture, reducer/barlow factor), and \*\*Filters\*\* (Broadband, Narrowband, Dual-Band).

\- Assemble reusable \*\*Rigs\*\* with automatic effective focal length calculation.



\### 4. Multi-Rig Smart Target Planner \*(In Development)\*

\- Simultaneous multi-rig target recommendations with altitude/horizon curves, moon phase separation, and FOV matching.



\## Requirements \& Running



\- \*\*Python 3.10+\*\* (uses Python standard library `tkinter` and `sqlite3` — no external packages required).



```bash

python main.py

