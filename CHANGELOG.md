# Changelog

All notable changes to **AstroLogbook** will be documented in this file.

## [1.0.4] - 2026-12-20
Fixed fresh installl sqlite init bug (scanned_files table missing).

## [1.0.1 - 1.0.3] - 2026-12-18
Minor glitches with the v1 release pipeline.

## [1.0.0] - 2026-12-18

### 🎉 Highlights
First official stable release of **AstroLogbook** — a unified desktop cockpit for deep-sky astrophotography session logging, multi-rig planning, subframe inspection, duplicate cleanup, and portfolio analytics.

### Added
- **Enhanced Night Weather & 7-Night Outlook**
  - Integrated Open-Meteo wind gusts, dominant wind direction (8-point compass labels), precipitation probability & totals, and dew-point margin (ΔT) risk indicators alongside 7Timer! Astro seeing and transparency.
  - Added full **7-Night Astronomical & Weather Outlook** modal (double-click any sidebar weather card) with per-night verdict pills and one-click *Plan This Night*.
- **Global Metric / Imperial Unit System**
  - Added a persistent Unit System selector in **Settings** (`°C / km/h / mm` ↔ `°F / mph / in`) backed by `localStorage` with instant real-time conversion across the sidebar and 7-Night Outlook.
- **Dynamic Versioning & Automated Releases**
  - App version is now resolved dynamically from a bundled `VERSION` file (or the latest local Git tag in dev mode) and displayed in the top navigation bar.
  - Added GitHub Actions workflow (`.github/workflows/release.yml`) to generate `VERSION`, build the Windows executable with PyInstaller, and upload it automatically to GitHub Releases on `v*` tags.
- **Core Modules Included in v1.0.0**
  - **Session Logbook:** Multi-target portfolio with DSS2 thumbnails, filter-channel breakdown charts, bulk edit/merge, disk resync, and session archiving.
  - **Equipment & Rigs:** Full CRUD for optics, cameras (OSC/Mono), filters, and optical rig profiles with live pixel scale and FOV calculation.
  - **Smart Target Planner:** Online (SIMBAD) / local (OpenNGC) / portfolio evaluation, framing & rotation preview, Moon separation warnings, visibility curves, and **N.I.N.A. (`.json`)** / **iCalendar (`.ics`)** exports.
  - **FITS Inspector:** SEP-based star detection (HFR, eccentricity, star count, sky ADU), PixInsight-style STF auto-stretch preview, 3×3 sensor tilt & backfocus analyzer, batch reject/restore, and `!REF_` framing marker.
  - **FITS Dedupe & Quarantine:** Metadata-based duplicate detection with Library Master Lock, Unique Overrides, side-by-side STF compare, quarantine manager with disk sync/restore, and CSV export.
  - **Goodies Hub:** Annual Moon Phase Calendar (with Hi-Res PNG export), SQLite DB Explorer & Maintenance (backup, vacuum, integrity check), Portfolio Analytics & All-Sky Map, Astro Calculators, Annual Events & Meteor Showers, and Multi-Panel Mosaic Framing.

### Fixed
- **Multi-Session FITS Scan (`modern_app.py`):** Fixed an indentation bug in `api_scan_fits()` that caused scanning to return after importing only the first detected session.
- **Weather Forecast Data Flow (`planner_engine.py`):** Passed `gusts`, `wind_dirs`, `precip_probs`, and `precips` through to `_summarize_single_night_weather()` so both the sidebar and 7-Night Outlook display live values.
- **Sidebar Weather Rendering (`modern_ui/index.html`):** Restored the `Min Temp` and `Max Wind` tiles alongside `Gusts / Dir` and `Precip`, fixing the JS null-reference error that halted sidebar updates.
- **API Cleanup (`modern_app.py`):** Removed duplicate `/api/dedupe/status` route definition.

### Changed
- **Local Time Alignment:** Standardized `Nocturnal Sky Window` and astronomical darkness displays to local observer time instead of raw UTC placeholders.
- **Logbook Layout:** Updated default Session Logbook split-panel ratio to a more balanced `55 / 45` layout.
