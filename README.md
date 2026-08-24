# Config Finder

A fast, safe, and simple developer configuration command center.

Config Finder helps you discover, inspect, open, validate, back up, compare,
restore, and export the configuration that matters to your development setup.
It is designed primarily for Windows developer environments, with sensible
cross-platform fallbacks.

**Developer:** Sina Alibabaei  
**GitHub:** https://github.com/sinaalibabaei/config-finder  
**LinkedIn:** https://www.linkedin.com/in/sina-alibabaei/

## Why Config Finder?

- Fast startup: the interactive menu does not scan your environment until an action needs it.
- Safe backups: exact-byte copies with SHA-256 verification.
- Safe restore: checksum verification, path validation, and a pre-restore safety backup.
- Practical UI: one compact action menu with no hidden actions.
- Scriptable: important workflows are available as CLI commands.
- `uv` native: install and run it as a normal Python command-line application.

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Windows is the primary target; macOS/Linux have limited cross-platform fallbacks.

## Run from source

```powershell
uv sync
uv run config-finder
```

Install as a standalone uv tool:

```powershell
uv tool install .
config-finder
```

## Interactive actions

```text
1  Dashboard
2  Inspect
3  Edit/Open
4  Backup
5  Snapshots
6  Restore
7  Exports
8  Doctor
9  Create
10 Copy path
0  Exit
h  Help
```

Press `Enter` at the action prompt to select `0` and exit.

## Useful commands

```powershell
config-finder --status
config-finder --doctor
config-finder --detail starship
config-finder --backup --zip
config-finder --list-backups
config-finder --restore latest --force
config-finder --compare starship --snapshot latest
config-finder --diff starship --snapshot latest
config-finder --export-all
config-finder --bundle
config-finder --self-test
```

Use `config-finder --help` for the complete CLI reference and `h` inside the
interactive menu for action help.

## Safety model

Config Finder avoids modifying configuration unless you explicitly request a
write operation. Backups preserve original bytes. Backup and restore operations
verify SHA-256 hashes, restore rejects unsafe snapshot paths, and destructive
CLI restore requires `--force`.

## Development

```powershell
uv sync
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run config-finder --self-test
uv build
```

## Project layout

```text
src/config_finder/   application package
tests/               automated tests
pyproject.toml       packaging and tooling configuration
uv.lock              reproducible dependency resolution
```

## License

MIT License. See `LICENSE`.
