# Astro Session Logbook \& Multi-Rig Planner



A fast, local desktop application built with Python and Tkinter to manage astrophotography projects, automate FITS archive indexing, track multi-rig equipment setups, and plan multi-rig imaging sessions.



## Key Features



### 1. Fast Header-Only FITS Scanner

- **Zero-Pixel Overhead:** Reads only the 2880-byte ASCII FITS header blocks up to `END` without loading image pixel arrays.

- **Siril-Aware Directory Traversal:** Scans `lights` folders recursively while ignoring post-processed derivatives and short test sequences below a configurable minimum exposure threshold.

- **Incremental Indexing:** Tracks scanned file paths, sizes, and modification timestamps in SQLite (`scanned\_files`) alongside logical session matching (`Target + Astronomical Night + Filter + Exposure + Rig`) to prevent duplicates even when archiving files across drives.

- **Calibration Bitmask Tracking:** Automatically detects sibling calibration sets (`D` = Darks, `F` = Flats, `B` = Bias, `DF` = Dark-Flats) per astronomical night.



### 2. Master-Detail Target Portfolio

- **Persistent SQLite Storage:** Aggregates total integration time, frame counts, per-filter breakdowns, and CAA/rotator angles per target.

- **Portfolio Curation:** Supports target merging (`Merge Into...`), session splitting (`Split Selected...`), inline preview renaming, batch rig assignment, double-click editing, and context menus.



### 3. Modular Equipment \& Rig Manager

- Configure **Cameras** (sensor resolution, pixel size, mono/color), **Optics** (focal length, aperture, reducer/barlow factor), and **Filters** (Broadband, Narrowband, Dual-Band).

- Assemble reusable **Rigs** with automatic effective focal length calculation.



### 4. Multi-Rig Smart Target Planner *(In Development)*

- Simultaneous multi-rig target recommendations with altitude/horizon curves, moon phase separation, and FOV matching.



## Requirements \& Running



- **Python 3.10+** (uses Python standard library `tkinter` and `sqlite3` — no external packages required).


## Screenshots
Theme support:
<img width="1225" height="733" alt="image" src="https://github.com/user-attachments/assets/90ff70a4-ad89-48ef-bab1-2222d75e40b3" />
<img width="1455" height="727" alt="image" src="https://github.com/user-attachments/assets/eb94f06e-38ac-4efa-a2ae-8c668063485b" />

Rig Management:
<img width="1468" height="738" alt="image" src="https://github.com/user-attachments/assets/ddae73e8-c64b-4b53-a2b0-9938ffeeb084" />

Portfolio & Session Management:
<img width="1478" height="740" alt="image" src="https://github.com/user-attachments/assets/01415c0c-7adc-4065-8b32-dfe0a2404d2c" />
<img width="1460" height="736" alt="image" src="https://github.com/user-attachments/assets/465cf356-b2dd-4ab3-9060-07321948ef95" />

Session / Night Planner:
<img width="1908" height="988" alt="image" src="https://github.com/user-attachments/assets/e96e8574-3c7b-4d26-b056-c0e24ceee1ee" />

