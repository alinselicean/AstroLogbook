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
Theme support -- Default theme:
<img width="1908" height="995" alt="image" src="https://github.com/user-attachments/assets/46717b68-906d-4b42-b6ca-20c75ae8775c" />
Theme support -- Night Vision:
<img width="1911" height="997" alt="image" src="https://github.com/user-attachments/assets/10aad23c-32dd-4980-a71c-6f503e2ecbcd" />

Rig Management:
<img width="1902" height="984" alt="image" src="https://github.com/user-attachments/assets/768f0bf9-1796-43b6-a0d8-59a818811372" />

Portfolio & Session Management:
<img width="1451" height="882" alt="image" src="https://github.com/user-attachments/assets/a32ff1d0-7671-4cc6-91ec-fd460df618b9" />

Session / Night Planner:
<img width="1908" height="993" alt="image" src="https://github.com/user-attachments/assets/831cc3ab-dfdf-4ad9-8618-154979a6004d" />
<img width="1455" height="880" alt="image" src="https://github.com/user-attachments/assets/b56d0738-e011-44b4-a383-2ef31ea4da9e" />

Framing preview:
<img width="1455" height="880" alt="image" src="https://github.com/user-attachments/assets/7a1210f2-0b20-4abd-ba42-abc2b7ae188b" />

Night forecast:

<img width="272" height="769" alt="image" src="https://github.com/user-attachments/assets/d955a575-e411-41a3-abd0-9bff19476468" />
