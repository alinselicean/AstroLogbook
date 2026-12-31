# Astro Session Logbook & Multi-Rig Planner

A fast, **100% local & privacy-first** desktop application for astrophotographers to index FITS archives, inspect raw sub-frames & sensor tilt, track multi-rig integration time across external drives, and plan multi-rig imaging sessions.

> **100% Local & Offline-First:** All your session logs, equipment profiles, and FITS metadata stay strictly on your machine in a local SQLite database (`astro_logbook.db`). Nothing is ever uploaded to the cloud — internet access is used only when you explicitly download public star catalogs (OpenNGC / SIMBAD), fetch night weather forecasts, or preview DSS2 sky cutouts.
---
> Important Note for Apple / macOS Users: AstroLogbook is open-source and not signed with an Apple Developer ID or notarized by Apple, and it is not available on the App Store (iOS/iPadOS and macOS are separate platforms). On macOS, Gatekeeper may block or warn when opening downloaded builds.

> Easiest / safest option: Run from source or use the Linux/Windows builds if available.

> If you still open the macOS build: Right-click → Open (or System Settings → Privacy & Security → Open Anyway). If quarantined, you can inspect and remove the flag manually with `xattr -dr com.apple.quarantine /path/to/AstroLogbook.app`.

> Community / unofficial build — use at your own risk.
---

## Quick Start (Recommended for Users)

No Python setup or command line required:

1. Go to the **[Releases](https://github.com/alinselicean/AstroLogbook/releases)** page and download the latest Windows executable (`AstroLogbook.exe`).
2. Place `AstroLogbook.exe` in a dedicated folder (e.g., `C:\Astro\AstroLogbook\`) — the app automatically creates `astro_logbook.db` and `config.json` alongside it.
3. Launch `AstroLogbook.exe`, set your observatory coordinates in **Settings...**, configure your gear in **Equipment & Rigs**, and click **+ Scan FITS Folder** to index your archive.
4. Click **Help** in the top-right bar at any time to open the full **[User Manual (GitHub Wiki)](../../wiki)**.

*(For developers running from source, see [Running from Source](#running-from-source-developers) below.)*


## ⚠️ Important — Updating / Fresh Install (i18n files)
Locale JSON files (`*.json`) are excluded from the packaged executable so you can add, edit, or remove translations without rebuilding; `modern_ui/js/i18n.js` remains embedded in the bundle.

- **Where to place locale files:** Extract `AstroLogbook-i18n-assets.zip` (or copy your `*.json` files) into **`modern_ui/locales/`** next to the app — this works for both packaged builds (`.exe`) and running from source (`DEV`).
- **Live updates & fallback:** `/static/locales/{lang}.json` is served with `Cache-Control: no-store`, and opening **Settings...** refreshes the language list dynamically (including after adding or removing a locale file). If a file or key is missing, the UI falls back to built-in English strings.

> **Note:** On a fresh install, the app defaults to English (`en.json`). If these files are missing, it will still work normally by falling back to built-in English strings.
---

## Key Features

### 1. Fast Header-Only FITS Scanner & Drive Volume Tracking
- **Zero-Pixel Overhead:** Reads only the 2880-byte ASCII FITS header blocks up to `END` without loading image pixel arrays.
- **Siril-Aware Directory Traversal:** Recursively scans `lights` folders while automatically ignoring post-processed derivatives (`starless`, `drizzle`, `stacked`, `result_`, `rejected`, etc.) and short test sequences below your configurable minimum exposure threshold.
- **Incremental Indexing & Binning Detection:** Tracks scanned file paths, sizes, modification timestamps, gain, sensor temperature, and sensor binning (`1×1`, `2×2`, `3×3`, `4×4`) in SQLite (`scanned_files`) alongside logical session matching (`Target + Astronomical Night + Filter + Exposure + Rig + Gain + Binning`) to prevent duplicates.
- **External Drive Volume Label Awareness:** Captures both the folder path and the OS **Drive Volume Label** (e.g., `One Touch`) during indexing. When clicking a session's folder icon, the app opens it directly in Windows Explorer — and automatically locates the drive or warns you if Windows reassigned drive letters (`D:` → `E:`).
- **Calibration Bitmask Tracking:** Automatically detects sibling calibration folders (`D` = Darks, `F` = Flats, `B` = Bias, `DF` = Dark-Flats) per astronomical night.

### 2. Master-Detail Target Portfolio & Session Micro-Management
- **Smart E-Commerce Sorting & Planned Session Priority:** Sort your target portfolio by *Newest* (default), *Oldest*, *Integration ↓/↑*, or *Name A–Z / Z–A*, with targets containing **Planned** sessions automatically pinned to the top and highlighted with an amber left indicator and hourglass badge.
- **Per-Channel Integration Breakdown:** Aggregates total integration hours, sub-frame counts, sensor binning badges, and wavelength-accurate filter channel bars (`Ha`, `OIII`, `SII`, `L-Extreme`, `LRGB`, `No Filter`).
- **Catalog Enrichment (`✨ Enrich`):** Automatically resolves catalog IDs (`IC 1396`, `NGC 7000`, `M 31`, `TOI-3905`) to friendly common names and 3-letter object type badges (`Nbl`, `Glx`, `SNR`, `PlN`, `OCl`, `GCl`, `Exo`).
- **Full Session Control & Resizable Workspace:** Drag panel splitters to customize your layout (persisted in `localStorage`), or double-click / right-click any target or session row to edit dates, binning, rigs/filters, calibration flags, open the folder on disk, or inspect sub-frames directly in the **FITS Inspector**.

### 3. Built-In FITS Inspector & 3×3 Sensor Tilt Analyzer
- **Live Auto-STF Preview:** Inspect raw `.fits` / `.fit` sub-frames with adjustable Screen Transfer Function (STF) shadow/midtone stretch, `Fit` / `1:1` / `2:1` zoom modes, and complete FITS header inspection.
- **3×3 Sensor Tilt & Field Flatness Diagnostics:** Measures star FWHM across a 3×3 sensor grid (corners, edges, and center) to quantify optical tilt percentage, off-axis aberration, and corner-to-corner focus uniformity.
- **Non-Destructive Sub-Frame Culling:** Flag or unflag bad frames (`Reject` / `Restore`) directly during inspection without deleting raw files from disk.

### 4. Modular Equipment & Rig Manager
- Configure **Optics** (focal length, aperture, reducer/barlow factor), **Cameras** (sensor resolution, pixel size, **Mono** vs. **OSC** sensor badges), and **Filters** (`Broadband`, `Dual-Band`, `Narrowband`).
- Assemble reusable **Rigs** with automatic effective focal length, image scale (`"/px`), and field-of-view (`arcmin`) calculations.

### 5. Multi-Rig Smart Target Planner & Framing Assistant
- **Simultaneous Multi-Rig Scoring:** Evaluates thousands of OpenNGC, SIMBAD, and portfolio targets for your exact date, coordinates, horizon limit, Moon phase/separation, optimal binning recommendation, and per-rig FOV framing.
- **DSS2 Optical Sky Framing Preview:** Interactive field-of-view overlay on real DSS2 sky survey imagery with live camera rotation slider (`0°–180°`).
- **Live Night Sidebar:** Real-time lunar phase renderer, astronomical darkness window (`Dusk End` → `Dawn Start`), and night cloud/temperature/wind forecast (Open-Meteo).
- **One-Click Exports:** Export tonight's acquisition plan directly to **N.I.N.A. Sequencer (`.json`)**, **iCalendar (`.ics`)**, or save planned sessions into your logbook.

### 6. Observatory-Friendly UI Themes
Switch seamlessly from the top-bar theme selector between **Default Theme**, **Night Vision Theme** (red-light dark adaptation), and **CRT Green Theme** (classic phosphor monochrome).

---

## Screenshots

### Theme Support — Default Cockpit Theme
<img width="1920" height="1080" alt="Default Theme" src="https://github.com/user-attachments/assets/71ff851c-d914-45e3-9e4b-213923f8a6f1" />

### Theme Support — Night Vision (Red Mode)
<img width="1920" height="1080" alt="Night Vision Theme" src="https://github.com/user-attachments/assets/ce7fcb28-f2b4-4d7f-ad75-ac4d8ff97404" />

### Theme Support — CRT Green (Monochrome Phosphor)
<img width="1920" height="1080" alt="CRT Green Theme" src="https://github.com/user-attachments/assets/4c2cc40f-7668-4ce1-a102-0370e9c85f5b" />

### Equipment & Rig Management
<img width="1920" height="1080" alt="Equipment & Rig Management" src="https://github.com/user-attachments/assets/ff384cc5-a439-4d7d-9b81-c463d838cf8a" />

### Portfolio & Session Management
<img width="1920" height="1080" alt="Portfolio & Session Management" src="https://github.com/user-attachments/assets/71ff851c-d914-45e3-9e4b-213923f8a6f1" />

### Multi-Rig Night Target Planner
<img width="1915" height="1032" alt="Target Planner" src="https://github.com/user-attachments/assets/8e7ef2cf-702a-4d85-b9a6-5d902d542bfe" />

### Framing Preview & Night Forecast Sidebar
<img width="603" height="603" alt="Framing Preview" src="https://github.com/user-attachments/assets/54dbc4c8-472e-41c2-b090-4e58fdac621c" />
<img width="272" height="769" alt="Night Forecast" src="https://github.com/user-attachments/assets/d955a575-e411-41a3-abd0-9bff19476468" />

### FITS Inspector & 3×3 Sensor Tilt Analysis
<img width="1920" height="1080" alt="image" src="https://github.com/user-attachments/assets/b5274665-8ef6-451a-8e25-e033a19807bd" />
<img width="650" height="474" alt="image" src="https://github.com/user-attachments/assets/a4c2f3b8-300e-4a14-b7fd-58de076c02c0" />

---

## Running from Source (Developers)

If you want to run or modify the Python source directly:

1. **Requirements:** Python **3.10+** and the following packages:
   ```bash
   pip install fastapi uvicorn pydantic pywebview astropy numpy pillow scipy
