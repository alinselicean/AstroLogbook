# Astro Session Logbook & Multi-Rig Planner

A fast, **100% local & privacy-first** desktop application for astrophotographers to index FITS archives, track multi-rig integration time across external drives, and plan multi-rig imaging sessions.

> **100% Local & Offline-First:** All your session logs, equipment profiles, and FITS metadata stay strictly on your machine in a local SQLite database (`astro_logbook.db`). Nothing is ever uploaded to the cloud — internet access is used only when you explicitly download public star catalogs (OpenNGC / SIMBAD), fetch night weather forecasts, or preview DSS2 sky cutouts.

---

## Quick Start (Recommended for Users)

No Python setup or command line required:

1. Go to the **[Releases](../../releases)** page and download the latest Windows executable (`AstroLogbook.exe`).
2. Place `AstroLogbook.exe` in a dedicated folder (e.g., `C:\Astro\AstroLogbook\`) — the app automatically creates `astro_logbook.db` and `config.json` alongside it.
3. Launch `AstroLogbook.exe`, set your observatory coordinates in **Settings...**, configure your gear in **Equipment & Rigs**, and click **+ Scan FITS Folder** to index your archive.

*(For developers running from source, see [Running from Source](#running-from-source-developers) below.)*

---

## Key Features

### 1. Fast Header-Only FITS Scanner & Drive Volume Tracking
- **Zero-Pixel Overhead:** Reads only the 2880-byte ASCII FITS header blocks up to `END` without loading image pixel arrays.
- **Siril-Aware Directory Traversal:** Recursively scans `lights` folders while automatically ignoring post-processed derivatives (`starless`, `drizzle`, `stacked`, `result_`, etc.) and short test sequences below your configurable minimum exposure threshold.
- **Incremental Indexing:** Tracks scanned file paths, sizes, and modification timestamps in SQLite (`scanned_files`) alongside logical session matching (`Target + Astronomical Night + Filter + Exposure + Rig`) to prevent duplicates.
- **External Drive Volume Label Awareness:** Captures both the folder path and the OS **Drive Volume Label** (e.g., `One Touch`) during indexing. When clicking a session's folder icon (`📁`), the app opens it directly in Windows Explorer — and automatically locates the drive or warns you if Windows reassigned drive letters (`D:` → `E:`).
- **Calibration Bitmask Tracking:** Automatically detects sibling calibration folders (`D` = Darks, `F` = Flats, `B` = Bias, `DF` = Dark-Flats) per astronomical night.

### 2. Master-Detail Target Portfolio & Session Micro-Management
- **Per-Channel Integration Breakdown:** Aggregates total integration hours, sub-frame counts, and wavelength-accurate filter channel bars (`Ha`, `OIII`, `SII`, `L-Extreme`, `LRGB`, `No Filter`).
- **Catalog Enrichment (`✨ Enrich`):** Automatically resolves catalog IDs (`IC 1396`, `NGC 7000`, `M 31`, `TOI-3905`) to friendly common names and 3-letter object type badges (`Nbl`, `Glx`, `SNR`, `PlN`, `OCl`, `GCl`, `Exo`).
- **Full Session Control:** Double-click or right-click any target or session row to edit dates, reassign rigs/filters, update calibration flags, or jump straight to the raw FITS folder on disk.

### 3. Modular Equipment & Rig Manager
- Configure **Optics** (focal length, aperture, reducer/barlow factor), **Cameras** (sensor resolution, pixel size, **Mono** vs. **OSC** sensor badges), and **Filters** (`Broadband`, `Dual-Band`, `Narrowband`).
- Assemble reusable **Rigs** with automatic effective focal length, image scale (`"/px`), and field-of-view (`arcmin`) calculations.

### 4. Multi-Rig Smart Target Planner & Framing Assistant
- **Simultaneous Multi-Rig Scoring:** Evaluates thousands of OpenNGC, SIMBAD, and portfolio targets for your exact date, coordinates, horizon limit, Moon phase/separation, and per-rig FOV framing.
- **DSS2 Optical Sky Framing Preview:** Interactive field-of-view overlay on real DSS2 sky survey imagery with live camera rotation slider (`0°–359°`).
- **Live Night Sidebar:** Real-time lunar phase renderer, astronomical darkness window (`Dusk End` → `Dawn Start`), and night cloud/temperature/wind forecast (Open-Meteo).
- **One-Click Exports:** Export tonight's acquisition plan directly to **N.I.N.A. Sequencer (`.json`)**, **iCalendar (`.ics`)**, or save planned sessions into your logbook.

---

## Screenshots

### Theme Support — Default Cockpit Theme
<img width="1908" height="995" alt="Default Theme" src="https://github.com/user-attachments/assets/46717b68-906d-4b42-b6ca-20c75ae8775c" />

### Theme Support — Night Vision (Red Mode)
<img width="1911" height="997" alt="Night Vision Theme" src="https://github.com/user-attachments/assets/10aad23c-32dd-4980-a71c-6f503e2ecbcd" />

### Equipment & Rig Management
<img width="1902" height="984" alt="Rig Management" src="https://github.com/user-attachments/assets/768f0bf9-1796-43b6-a0d8-59a818811372" />

### Portfolio & Session Management
<img width="1451" height="882" alt="Portfolio and Session Management" src="https://github.com/user-attachments/assets/a32ff1d0-91ec-4cc6-91ec-fd460df618b9" />

### Multi-Rig Night Target Planner
<img width="1908" height="993" alt="Target Planner" src="https://github.com/user-attachments/assets/831cc3ab-dfdf-4ad9-8618-154979a6004d" />
<img width="1455" height="880" alt="Acquisition Plan" src="https://github.com/user-attachments/assets/b56d0738-e011-44b4-a383-2ef31ea4da9e" />

### Framing Preview & Night Forecast Sidebar
<img width="603" height="603" alt="Framing Preview" src="https://github.com/user-attachments/assets/54dbc4c8-472e-41c2-b090-4e58fdac621c" />
<img width="272" height="769" alt="Night Forecast" src="https://github.com/user-attachments/assets/d955a575-e411-41a3-abd0-9bff19476468" />

---

## Running from Source (Developers)

If you want to run or modify the Python source directly:

1. **Requirements:** Python **3.10+** and the following packages:
   ```bash
   pip install fastapi uvicorn pydantic pywebview