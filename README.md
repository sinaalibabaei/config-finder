# Config Finder

A fast, safe, and simple developer configuration command center.

Config Finder helps you discover, inspect, open, validate, back up, compare, restore, and export the configuration that matters to your development environment.

Designed primarily for **Windows developer environments**, with sensible cross-platform fallbacks where practical.

**Developer:** [Sina Alibabaei](https://github.com/sinaalibabaei)
**GitHub:** [github.com/sinaalibabaei/config-finder](https://github.com/sinaalibabaei/config-finder)
**LinkedIn:** [linkedin.com/in/sina-alibabaei](https://www.linkedin.com/in/sina-alibabaei/)

---

## ✨ Why Config Finder?

- **Fast startup** — the interactive menu stays lightweight and does not perform expensive environment checks until an action needs them.
- **Safe backups** — configuration files are copied byte-for-byte and verified with SHA-256 checksums.
- **Safe restore** — snapshots are validated before restore, unsafe paths are rejected, and destructive CLI restores require `--force`.
- **Simple UI** — one compact action menu with no hidden automatic actions.
- **Scriptable CLI** — important workflows are available as normal command-line options.
- **`uv` native** — works as a normal Python application and can also be installed as a standalone `uv` tool.

## 🖥️ What it manages

Config Finder can discover common developer configuration files such as:

- PowerShell
- Git Bash
- Git
- Starship
- SQLite
- litecli
- mycli
- Windows Terminal
- VS Code / compatible editors

The exact paths are discovered for the current environment rather than hard-coded to one machine.

## Requirements

- Python **3.11+**
- [`uv`](https://docs.astral.sh/uv/)
- Windows is the primary target; macOS/Linux have limited cross-platform fallbacks.

## 🚀 Quick start

Clone the repository and run:

```powershell
git clone https://github.com/sinaalibabaei/config-finder.git
cd config-finder
uv sync
uv run config-finder
```

You can also install it as a standalone `uv` application:

```powershell
uv tool install .
config-finder
```

## Interactive mode

Running `config-finder` without arguments opens the action menu:

```text
╭────────────────────────────────── Actions ───────────────────────────────────╮
│ 1 Dashboard               2 Inspect                3 Edit/Open               │
│ 4 Backup                  5 Snapshots              6 Restore                 │
│ 7 Exports                 8 Doctor                 9 Create                  │
│ 10 Copy path              0 Exit                   h Help                    │
╰──────────────────────────────────────────────────────────────────────────────╯
```

Press **Enter** at the action prompt to select `0` and exit.

Press **`h`** for action help.

## Useful commands

```powershell
# Quick health summary
config-finder --status

# Full environment diagnostics
config-finder --doctor

# Inspect one configuration
config-finder --detail starship

# Create a verified backup and ZIP archive
config-finder --backup --zip

# List available snapshots
config-finder --list-backups

# Restore the latest snapshot
config-finder --restore latest --force

# Compare a live config with a snapshot
config-finder --compare starship --snapshot latest

# Show the actual text diff
config-finder --diff starship --snapshot latest

# Export package/application inventories
config-finder --export-all

# Create a portable bundle
config-finder --bundle

# Run built-in integrity checks
config-finder --self-test

# Full command reference
config-finder --help
```

Use **`config-finder --help`** for the complete CLI reference and **`h`** inside the interactive menu for action help.

## 🔐 Safety model

Config Finder is designed to avoid unexpected configuration changes.

- Read-only operations do not modify configuration files.
- Backups preserve the original file bytes.
- Backup files are verified with SHA-256 checksums.
- Restore operations verify the backup before writing it.
- Restore destinations are validated and unsafe snapshot paths are rejected.
- CLI restores require `--force` because they overwrite configuration files.
- A safety backup can be created before restore operations.

## Development

Install the development environment:

```powershell
uv sync
```

Run the quality checks:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run config-finder --self-test
uv build
```

For a reproducible environment, keep `uv.lock` committed to the repository.

## Project layout

```text
config-finder/
├── src/
│   └── config_finder/
│       ├── __init__.py
│       ├── __main__.py
│       └── app.py
├── tests/
│   ├── conftest.py
│   └── test_app.py
├── .gitattributes
├── .gitignore
├── .python-version
├── CHANGELOG.md
├── LICENSE
├── README.md
├── pyproject.toml
└── uv.lock
```

## License

Config Finder is released under the [MIT License](LICENSE).

## Author

**Sina Alibabaei**

- GitHub: https://github.com/sinaalibabaei
- LinkedIn: https://www.linkedin.com/in/sina-alibabaei/
- Project: https://github.com/sinaalibabaei/config-finder
