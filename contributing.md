# Contributing to AstroLogbook

Thank you for checking out **AstroLogbook** and helping make it better for the astrophotography community! Whether you're reporting a bug, testing N.I.N.A. sequence exports on real hardware, or submitting code, your help is very welcome.

## Reporting Bugs & Suggesting Features

* **Bugs:** Please open a [GitHub Issue](../../issues) with steps to reproduce, your OS, Python version, and any relevant terminal output or screenshots.
* **Feature Ideas:** Before starting work on a large feature, open an Issue or Discussion first so we can coordinate and make sure it doesn't overlap with items already in progress.

## Development Workflow

1. **Fork & Clone** the repository locally.
2. **Create a branch** from `main` for your changes:
   ```bash
   git checkout -b fix/short-description
   # or
   git checkout -b feat/short-description

   Keep changes focused: One pull request per bug fix or feature makes reviewing and testing much easier.

## Database & File Safety:

AstroLogbook enforces strict SQLite foreign key constraints (PRAGMA foreign_keys = ON with ON DELETE RESTRICT). Any schema changes must include a safe migration path with automatic .bak backup creation. For any database changes, I would suggest to open a discussion to agree on all details before commiting to a solution.

Never introduce destructive operations on FITS folders without explicit user confirmation.

Submit a Pull Request targeting main with a clear description of what changed and how you tested it.

## Especially Helpful Areas Right Now
Real-world testing and refinement of the N.I.N.A. Advanced Sequencer (.json) export format.

FITS header compatibility edge cases across different capture software (ASIAIR, N.I.N.A., APT, Ekos/KStars, SharpCap).

UI/UX feedback across different screen resolutions and themes.

Clear skies! 🔭