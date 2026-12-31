# Changelog

All notable changes to this project are documented here.

## 0.2.0 - 2026-12-30

- Check documented local Python modules, `pyproject.toml` console commands, and `argparse` long options (DA004, DA009).
- Use local Git history to suggest and fix references to renamed files and directories.
- Upgrading may report DA011 for newly tracked Python CLI files. Run `doc-anchor accept . --all` after reviewing the documentation to update the lockfile.

## 0.1.0 - 2026-12-30

- Initial release: check Markdown documentation and AI agent instructions, fix moved paths, and track approved sources with a lockfile.
