# Changelog

All notable changes to **AstroLogbook** will be documented in this file.

## [1.6.1] - 2026-12-31

### Changed
- **Externalized Locale Assets:** Excluded `modern_ui/locales/*.json` from the PyInstaller binary while keeping `modern_ui/js/i18n.js` bundled, and packaged locale files in `AstroLogbook-i18n-assets.zip` targeting `modern_ui/locales/`.
- **Live Locale Loading:** Added priority-based locale resolution (standardized on `modern_ui/locales/` for both `.exe` and DEV), served `/static/locales/{lang}.json` with `Cache-Control: no-store`, and updated `/api/i18n/languages` to scan candidate directories dynamically.
- **Settings Language Refresh:** Updated `openSettingsModal()` to refresh available languages on open without requiring a restart or `Save Settings`, keeping fallback behavior when locale files are missing or removed.

## [1.6.0] - 2026-12-30

### Added
Full internationalization (i18n) support to AstroLogbook, allowing the UI and dynamic messages to be displayed in multiple languages with proper Unicode/diacritic handling.

- **Localization Engine Integration:** Replaced hardcoded strings across `index.html` with `_tr(key, fallback, vars)` calls powered by `window.i18n.t()`.
- **Locale Files Tested:**
  - `en.json` — English (default fallback for fresh installs)
  - `ro.json` — Romanian (`ă, â, î, ș, ț`)
  - `fr.json` — French (`é, è, ê, ç, à, « »`)
  - `de.json` — German (`ä, ö, ü, ß, „ “`)
- **Dynamic Night Verdict Localization:** Implemented `_getVerdictArray()` and converted `headlines` / `quips` in `VERDICT_CATALOG` to getters so localized text updates seamlessly without hardcoded overrides.

## [1.5.4] - 2026-12-27

### Fixed
- **FITS Dedupe**: Restored missing `FitsDedupeEngine._is_in_library()` helper checking `self.config["library_dirs"]` to prevent `AttributeError` on query after scan (`#69`).

## [1.5.3] - 2026-12-26

### Added
Custom horizon profile & enlarged inspector modal:
- Renders the custom **Horizon Profile** as a hatched area silhouette on the Target Planner's **Tonight Visibility** chart, tracking the target's azimuth (`dir`) hour by hour.
- Adds an enlarged Framing & Visibility inspector modal triggered via **double-click** on the docked inspector panel.
- Dynamically updates the chart legend between the hatched **Horizon** indicator and the generic **Min Alt** threshold.

### Credits
Idea for rendering the custom horizon profile on the **Tonight Visibility** chart and opening the framing/visibility inspector in an enlarged modal via double-click suggested by **Fabio Silvi**.

## [1.5.2] - 2026-12-26
Add canonical band_group mapping for filter goals

### Added
- Add band_group column and backfill migration to filters table in database.py
- Expose FILTER_BAND_GROUPS via /api/bootstrap and save band_group on add/edit filter endpoints
- Join filters in get_target_filter_breakdown to return canonical band_group
- Replace hardcoded datalists/inputs with shared selects in Equipment & Rigs and Filter Goals UI

### Fixed
- Fix edit filter modal bug where item.band_group was referenced instead of f.band_group

## [1.5.1] - 2026-12-26

### Fixed
- Fixed GitHub Release workflow (`release.yml`) glob pattern so packaged binaries from `dist/` (`AstroLogbook.exe`, `AstroLogbook-linux`, `AstroLogbook-macos`) are uploaded alongside `VERSION`.

## [1.5.0] - 2026-12-26

### Added
- **Custom Horizon Profile:**
  - Persist per-sector minimum altitude thresholds (`horizon_profile`) across 8 cardinal/intercardinal directions in `config.json` (`null` marks a blocked sector).
  - Evaluate target visibility against sector-specific minimum altitude thresholds in `planner_engine.py`.
  - Add interactive 380px Custom Horizon SVG popover with clickable slices (block/unblock), inline per-slice min altitude inputs, and a generic `ALL (°)` reset.
  - Replace the main `Min Alt` input with a compact compass trigger featuring a dynamic hover tooltip and an `HRZ` badge when custom thresholds are active.

### Fixed
- Fixed `vis_cache` tuple unpacking (`visible_sectors`) in `evaluate_all_visible_targets`.

## [1.4.7] - 2026-12-25

### Added
- **Wish List Targets:** Added support for adding planned targets directly to the portfolio with status `Wish List` (no dummy sessions required), keeping KPIs, sorting, and yearly stats clean.
- **Target & Per-Filter Goals:** Added total integration goal tracking in the target header and per-filter progress bars under *Integration by Filter Channel* (including `0.0h / Y.Yh` rows for bands with no logged sessions yet).
- **DSS2 Framing Preview:** Added an automated *Framing Preview (DSS2)* panel with an FOV rectangle overlay (using the target's goal optic or preferred optic) for `Wish List` and `Planned` targets that have coordinates and no logged sessions.
- **Planner `WISH` Badge & Priority:** `Wish List` targets are pinned to the top of the Target Planner candidate list with an amber `WISH` badge and subtle left accent border.
- **`Wish List only` Filter:** Added a compact `Wish List only` checkbox in the Target Planner controls to filter exclusively for wish list targets.
- **Help Topics:** Added `target_resolve` and `target_goals` entries to `HELP_TOPICS`.

### Changed
- **Auto-Transition to `Planned`:** Saving a `Wish List` target into a real night via **Target Planner → Save to Logbook** now automatically transitions its status from `Wish List` to `Planned`.
- **Target Resolver (`GET /api/targets/resolve`):** Improved local OpenNGC matching with normalized comparisons (handling spacing/hyphens, e.g., `M31` / `M 31`, `NGC7000` / `NGC 7000`) and switched the online fallback to CDS Sesame only when no local matches are found.

## [1.4.6] - 2026-12-25

### Added
- **Folder-Based Session Grouping:** Added grouping of sessions based on disk folder structure.
- **Native Thumbnail Picker:** Added a native picker for selecting custom target thumbnails.
- **Missing Files Badge:** Added a badge indicator when linked session files are missing from disk.

### Changed
- **DB Xplorer Improvements:** (Renamed DB Explorer & Maintenance to DB Xplorer) - General enhancements and usability improvements in DB Xplorer.

## [1.4.5] - 2026-12-24
- CI/CD: Added automated builds for Linux (`AstroLogbook-linux`) and macOS (`AstroLogbook-macos`) alongside Windows (`AstroLogbook.exe`)
- No functional changes from v1.4.4

## [1.4.4] - 2026-12-24
UI/UX improvements, custom thumbnail support & cleanup

- Calibration Libraries: filter "Duplicates Only" strictly to duplicate rows (exclude LATEST)
- Custom Thumbnails: add "C" watermark badge on portfolio cards and detail header, support custom images in the lightbox preview, and fix tooltip/zoom cursor logic (including targets without coordinates)
- KPI Cards: unify Light Frames color (`text-emerald-300`) and display `targets / active_sessions` in Portfolio Targets KPI
- Search UX: sync target selection and sessions table automatically when filtering targets by name
- CI: clean up `release.yml` syntax
- Cleanup: translate remaining Romanian code comments to English

## [1.4.3] - 2026-12-24
### Fixed
- ** GDK-PIXBUF crash under linux due to compressed ICO file. Fallback to regular PNG file

## [1.4.2] - 2026-12-23
### Fixed
- **Sidebar cursor & tooltips:** Updated the cursor on sidebar panels to avoid confusion with clickable links and added double-click tooltips.

## [1.4.1] - 2026-12-23

### Added
- **Calibration Libraries KPI Card (Logbook & Portfolio Stats):** Added a compact 2-row KPI card in both the Session Logbook (`grid-cols-7`) and Goodies → Portfolio Stats (`lg:grid-cols-7`) featuring:
  - Active (non-duplicate) calibration set counts by frame type (`D`, `F`, `B`, `DF`, plus dynamic badges for any other frame type).
  - Issue badges for duplicate sets (**Dup**) and outdated sets older than 180 days (**Old**), with direct click navigation to Calibration Libraries pre-filtered by status.
- **Backend Summary Helper:** Added `_compute_calib_kpi_summary()` in `api_routes.py` and exposed `calib_summary` in both `/api/bootstrap` and `/api/goodies/portfolio-stats`.

### Fixed
- **Calibration Libraries Tab Badge on Startup:** Called `loadCalibLibraries()` during `init()` so `#lb-calib-tab-badge` displays the actual set count on initial load instead of `0`.

## [1.4.0] - 2026-12-23

### Added
- **Calibration Libraries — STF Preview Modal:** Added an interactive STF auto-stretch preview modal (`#calib-stf-modal`) for quick quality control of calibration frames (Darks, Flats, Bias, Dark-Flats), featuring:
  - Folder file navigation (`|<`, `<`, `>`, `>|`) and keyboard shortcuts (`ArrowLeft`, `ArrowRight`, `Home`, `End`, `Escape`).
  - Adjustable STF auto-stretch intensity slider (`6%`–`50%`).
  - Pixel clipping highlight toggle (**Clip**): highlights black-clipped pixels (`<= 0` ADU) in blue and saturated pixels (`>= 65000` ADU) in red.
  - Draggable **ADU Histogram** overlay with a median marker line and live clipping percentages (`0:` / `Hi:`).
  - Real-time ADU statistics readout (`Med`, `Min`, `Max`, `σ` / StdDev) in the navigation bar.
  - Automatic frame **QC Status Badge** (Green / Yellow / Red) with detailed tooltips tailored to Flats vs. Darks/Bias.
- **Backend API & Inspector:**
  - Added `compute_fits_stats_and_histogram()` in `fits_inspector.py` and exposed `GET /api/fits/stats`.
  - Added optional `show_clip` / `clip` parameter to `render_stretched_fits_jpeg()` and `GET /api/fits/preview`.

### Fixed
- **STF Preview Modal Visibility:** Moved `#calib-stf-modal` outside `#modal-backdrop` so it opens properly without being trapped inside a hidden parent container, and ensured `closeCalibStfModal()` resets the preview image on close.
- **Calibration Folder Endpoint Mismatch:** Aligned the frontend fetch URL with the `/api/calibration/folder-files` route in `api_routes.py`.

## [1.3.0] - 2026-12-23
### Added
- **Calibration Libraries:**
  - Active row selection highlight (amber vertical bar) matching the Session Logbook style.
  - Delete button for duplicate (`DUP`) library entries.
  - Consistent Logbook-style icons for row actions (`Open` folder and `Delete` trash icon).

### Changed
- **Calibration Libraries:**
  - Fixed FITS grouping and deduplication across cooled/uncooled sensors (`SET-TEMP` / `CCD-TEMP` ±1°C tolerance and ISO fallback).
  - Clear and rebuild `calib_libraries` entries cleanly on each scan.
- **Session Logbook:**
  - Wrapped session row action buttons in a `flex-wrap` container so icons remain visible when resizing panels.

### Fixed
- Fixed `ReferenceError: renderCalibLibraries is not defined` in `init()` that blocked sidebar loading.

## [1.2.0] - 2026-12-22
### Added
- Support for custom thumbnails (own post-processed images, JPEG only).

## [1.1.4] - 2026-12-22
### Changed
- Unified configuration files (`config` and `fits_dedupe_config`) with automatic migration of existing values into the new config file.

## [1.1.3] - 2026-12-21
### Added
- Target freshness tracking (`NEW` / `UPD` badges).

### Fixed
- Fixed sidebar refresh when toggling rigs.

## [1.1.2] - 2026-12-21
### Added
- Persisted split panel widths in `config.json`.
- Added `ESC` key support to close modals.
- Added `sensor_temp` column.
- Added 7-day Moon preview.

## [1.1.1] - 2026-12-21
### Fixed
- Fixed sidebar rendering when no rigs exist.

### Docs
- Updated Releases link in `README.md`.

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
