#!/usr/bin/env python3
"""
config-finder · v1.0 ULTIMATE
=============================

A modern, safe and scriptable developer-environment configuration manager.

Built for Windows 11 + PowerShell 7 + Windows Terminal, with sensible
macOS/Linux fallbacks.

Design principles
-----------------
• One registry of configuration targets.
• One subprocess abstraction with full diagnostics.
• Exact-byte backups with SHA-256 verification.
• Atomic generated files.
• Safe restore with automatic pre-restore rollback.
• Clean machine-readable JSON/CSV output.
• Rich UI when available; plain-text fallback otherwise.
• CLI first: every important workflow is scriptable.
• No hidden writes, network refreshes, or destructive actions.

Examples
--------
    config-finder
    config-finder --dashboard
    config-finder --existing
    config-finder --detail starship
    config-finder --edit starship
    config-finder --backup
    config-finder --backup --zip
    config-finder --list-backups
    config-finder --restore latest --force
    config-finder --compare starship --snapshot latest
    config-finder --diff starship --snapshot latest
    config-finder --prune --keep 5
    config-finder --export-all
    config-finder --bundle
    config-finder --doctor
    config-finder --validate
    config-finder --status --json
"""

from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import uuid
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# Optional Rich
# ---------------------------------------------------------------------------

try:
    from rich import box
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.table import Table
    from rich.text import Text

    RICH = True
    console = Console()
except ImportError:  # pragma: no cover
    RICH = False
    console = None  # type: ignore[assignment]


__version__ = "1.0.0"
APP_NAME = "config-finder"
APP_TITLE = "Config Finder"
APP_TAGLINE = "Ultimate developer configuration command center"
APP_AUTHOR = "Sina Alibabaei"
APP_GITHUB = "https://github.com/sinaalibabaei"
BACKUP_DIR_NAME = "config-finder-backups"
EXPORT_DIR_NAME = "config-finder-export"
MAX_DIAGNOSTIC = 3500

ACTION_HELP = {
    "1": ("Dashboard", "Show configuration coverage, health, warnings, and file metadata."),
    "2": ("Inspect", "Inspect one configuration: path, permissions, size, timestamp, checksum, and issues."),
    "3": ("Edit / Open", "Open a configuration in your preferred editor (VS Code, $EDITOR/$VISUAL, or OS default)."),
    "4": ("Backup", "Create an exact-byte, checksum-verified snapshot of all existing configurations."),
    "5": ("Snapshots", "List existing backup snapshots and their sizes, dates, and file counts."),
    "6": ("Restore", "Restore a snapshot safely; a pre-restore safety backup is created first."),
    "7": ("Exports", "Export Scoop, WinGet, and installed-app inventories when available."),
    "8": ("Doctor", "Diagnose tools, executable paths, config health, and Windows-specific environment issues."),
    "9": ("Create", "Create a missing configuration file and its parent directory."),
    "10": ("Copy path", "Copy the selected configuration's absolute path to the clipboard."),
}

COMMAND_GROUPS = {
    "Discovery": [
        ("--dashboard", "Open the interactive dashboard explicitly."),
        ("--existing", "Show only configuration files that already exist."),
        ("--key NAME", "Show one configuration by key or alias."),
        ("--detail NAME", "Show detailed metadata and health for one configuration."),
        ("--status", "Show a compact health summary suitable for quick checks."),
        ("--doctor", "Run environment/tool/config diagnostics."),
        ("--validate", "Validate discovered config paths plus JSON/JSONC/TOML content."),
    ],
    "Open / manage": [
        ("--edit NAME", "Open in $VISUAL/$EDITOR, VS Code, or the OS default editor."),
        ("--open NAME", "Open with the operating system default application."),
        ("--reveal NAME", "Reveal the file in Explorer/file manager."),
        ("--copy NAME", "Copy the absolute path to the clipboard."),
        ("--create NAME", "Create a missing config file."),
    ],
    "Backup / restore": [
        ("--backup", "Create an exact-byte backup snapshot."),
        ("--backup --zip", "Create a backup and a ZIP archive."),
        ("--list-backups", "List backup snapshots."),
        ("--restore latest --force", "Restore the newest snapshot; required confirmation flag."),
        ("--compare KEY --snapshot latest", "Compare current checksum with a snapshot."),
        ("--diff KEY --snapshot latest", "Show a unified text diff."),
        ("--prune --keep 5", "Keep the five newest snapshots."),
    ],
    "Exports": [
        ("--export-scoop", "Export Scoop's native inventory."),
        ("--export-winget", "Export WinGet's native inventory."),
        ("--export-apps", "Export installed Windows applications to CSV."),
        ("--export-all", "Run all available inventory exports."),
        ("--bundle", "Create a portable bundle containing configs and exports."),
        ("--all", "Compatibility workflow: backup + exports."),
    ],
    "Meta": [
        ("--about", "Show project, developer, version, and environment information."),
        ("--self-test", "Run local non-destructive integrity tests."),
        ("--json", "Emit machine-readable JSON where supported."),
        ("--refresh", "Re-resolve configuration paths before the operation."),
        ("--help", "Show full command help."),
        ("--version", "Show version."),
    ],
}

# Exit status contract.
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_DIFFERENT = 3

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CommandResult:
    command: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_ms: int
    timed_out: bool = False
    not_found: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.not_found

    @property
    def output(self) -> str:
        return "\n".join(part.strip() for part in (self.stdout, self.stderr) if part.strip()).strip()

    @property
    def command_text(self) -> str:
        return shell_join(self.command)

    def summary(self) -> str:
        if self.not_found:
            return f"command not found: {self.command[0]}"
        if self.timed_out:
            return f"command timed out after {self.elapsed_ms / 1000:.1f}s"
        details = self.output
        if len(details) > MAX_DIAGNOSTIC:
            details = f"…{details[-MAX_DIAGNOSTIC:]}"
        if details:
            return f"exit code {self.returncode}: {details}"
        return f"exit code {self.returncode}"


@dataclass(frozen=True, slots=True)
class ConfigSpec:
    key: str
    name: str
    category: str
    path_factory: Callable[[], Path]
    description: str
    source: str


@dataclass(frozen=True, slots=True)
class ConfigInfo:
    spec: ConfigSpec
    path: Path
    exists: bool
    is_file: bool
    is_symlink: bool
    readable: bool
    writable: bool
    size: int | None
    mtime: datetime | None
    sha256: str | None
    issues: tuple[str, ...]

    @property
    def status(self) -> str:
        if not self.exists:
            return "missing"
        if self.issues:
            return "warning"
        return "ok"

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.spec.key,
            "name": self.spec.name,
            "category": self.spec.category,
            "path": str(self.path),
            "exists": self.exists,
            "is_file": self.is_file,
            "is_symlink": self.is_symlink,
            "readable": self.readable,
            "writable": self.writable,
            "size": self.size,
            "mtime": self.mtime.isoformat(timespec="seconds") if self.mtime else None,
            "sha256": self.sha256,
            "status": self.status,
            "issues": list(self.issues),
            "source": self.spec.source,
            "description": self.spec.description,
        }


@dataclass(frozen=True, slots=True)
class BackupItem:
    key: str
    source: Path
    destination: Path
    status: str
    sha256: str | None
    size: int | None


@dataclass(frozen=True, slots=True)
class ExportItem:
    name: str
    path: Path
    status: str
    warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# General helpers
# ---------------------------------------------------------------------------


def now_utc() -> datetime:
    return datetime.now(UTC)


def utc_stamp() -> str:
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def snapshot_stamp() -> str:
    return now_utc().strftime("%Y-%m-%d_%H-%M-%S-%f")[:-3]


def env_path(name: str, fallback: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser() if value else fallback


def home() -> Path:
    return Path.home()


def local_appdata() -> Path:
    return env_path("LOCALAPPDATA", home() / "AppData" / "Local")


def roaming_appdata() -> Path:
    return env_path("APPDATA", home() / "AppData" / "Roaming")


def config_home() -> Path:
    return env_path("XDG_CONFIG_HOME", home() / ".config")


def documents() -> Path:
    return env_path("USERPROFILE", home()) / "Documents"


def normalize(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except OSError:
        return path.expanduser()


def first_existing(candidates: Iterable[Path]) -> Path | None:
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def first_existing_or_first(candidates: Sequence[Path]) -> Path:
    return first_existing(candidates) or candidates[0]


def sha256_file(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def shell_join(parts: Sequence[str]) -> str:
    if platform.system() == "Windows":
        return subprocess.list2cmdline(list(parts))
    import shlex

    return shlex.join(parts)


def _scoop_candidates() -> list[Path]:
    if platform.system() != "Windows":
        return []

    roots: list[Path] = []
    configured = os.environ.get("SCOOP")
    if configured:
        roots.append(Path(configured).expanduser())

    roots.extend(
        [
            home() / "scoop",
            Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "scoop",
        ]
    )

    # Recover from a stale Python PATH by checking the PATH values persisted
    # in the Windows user/machine environment as well.
    try:
        import winreg

        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, r"Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    raw_path, _ = winreg.QueryValueEx(key, "Path")
                for entry in str(raw_path).split(";"):
                    entry = os.path.expandvars(entry).strip().strip('"')
                    if entry and "scoop" in entry.casefold() and entry.casefold().endswith("\\shims"):
                        roots.append(Path(entry).parent)
            except OSError:
                continue
    except ImportError:
        pass

    candidates: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        shim_dir = root / "shims" if root.name.casefold() != "shims" else root
        for candidate in (
            shim_dir / "scoop.cmd",
            shim_dir / "scoop.ps1",
            shim_dir / "scoop.exe",
        ):
            key = str(candidate).casefold()
            if key not in seen:
                seen.add(key)
                candidates.append(candidate)
    return candidates


def command_path(name: str) -> str | None:
    direct = shutil.which(name)
    if direct:
        return direct

    if name.casefold() == "scoop":
        for candidate in _scoop_candidates():
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue

    return None


def command_exists(name: str) -> bool:
    return command_path(name) is not None


def atomic_write_text(path: Path, content: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_temp = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    temp = Path(raw_temp)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copy2(source, temp)
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


def remove_tree(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Process execution
# ---------------------------------------------------------------------------


def run_command(
    command: Sequence[str],
    *,
    timeout: float = 30.0,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> CommandResult:
    start = time.perf_counter()
    cmd = tuple(str(part) for part in command)
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)

    try:
        result = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            env=merged_env,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return CommandResult(
            cmd,
            result.returncode,
            result.stdout.strip(),
            result.stderr.strip(),
            int((time.perf_counter() - start) * 1000),
        )
    except FileNotFoundError:
        return CommandResult(cmd, None, "", "", int((time.perf_counter() - start) * 1000), not_found=True)
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        return CommandResult(
            cmd,
            None,
            stdout.strip(),
            stderr.strip(),
            int((time.perf_counter() - start) * 1000),
            timed_out=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CommandResult(
            cmd,
            None,
            "",
            str(exc),
            int((time.perf_counter() - start) * 1000),
        )


def run_powershell(script: str, *, timeout: float = 30.0) -> CommandResult:
    shell = next((name for name in ("pwsh", "powershell") if command_exists(name)), None)
    if not shell:
        return CommandResult(("pwsh",), None, "", "PowerShell was not found.", 0, not_found=True)
    return run_command(
        [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=timeout,
    )


def run_tool(name: str, args: Sequence[str] = (), *, timeout: float = 30.0) -> CommandResult:
    """Run a tool using PATH first, then known Windows fallback locations."""
    resolved = command_path(name)
    if not resolved:
        return CommandResult((name, *args), None, "", "", 0, not_found=True)

    suffix = Path(resolved).suffix.casefold()
    if platform.system() == "Windows" and suffix == ".ps1":
        escaped = str(Path(resolved)).replace("'", "''")
        arg_text = " ".join("'" + str(arg).replace("'", "''") + "'" for arg in args)
        script = f"& '{escaped}' {arg_text}".strip()
        return run_powershell(script, timeout=timeout)

    if platform.system() == "Windows" and suffix in {".cmd", ".bat"}:
        # .cmd/.bat files are shell commands, not native executables. Running
        # them through cmd.exe is more reliable across Python/Windows setups.
        return run_command(["cmd.exe", "/d", "/s", "/c", resolved, *args], timeout=timeout)

    return run_command([resolved, *args], timeout=timeout)


def run_shell_command(command: str, *, timeout: float = 30.0) -> CommandResult:
    if platform.system() == "Windows":
        if command_exists("pwsh"):
            return run_powershell(command, timeout=timeout)
        if command_exists("powershell"):
            return run_powershell(command, timeout=timeout)
        return run_command(["cmd.exe", "/d", "/s", "/c", command], timeout=timeout)
    return run_command(["sh", "-lc", command], timeout=timeout)


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------


def info(message: str) -> None:
    if RICH:
        console.print(f"[bold cyan]→[/] {message}")
    else:
        print(f"→ {message}")


def success(message: str) -> None:
    if RICH:
        console.print(f"[bold green]✓[/] {message}")
    else:
        print(f"✓ {message}")


def warning(message: str) -> None:
    if RICH:
        console.print(f"[bold yellow]![/] {message}")
    else:
        print(f"! {message}")


def failure(message: str) -> None:
    if RICH:
        console.print(f"[bold red]✗[/] {message}")
    else:
        print(f"✗ {message}", file=sys.stderr)


def heading(title: str, subtitle: str | None = None) -> None:
    if RICH:
        body = f"[bold white]{title}[/]"
        if subtitle:
            body += f"\n[dim]{subtitle}[/]"
        console.print(Panel.fit(body, border_style="cyan"))
    else:
        print(f"\n=== {title} ===")
        if subtitle:
            print(subtitle)


def ask(message: str, default: str | None = None) -> str:
    if RICH:
        value = Prompt.ask(message, default=default)
        return "" if value is None else str(value).strip()
    suffix = f" [{default}]" if default else ""
    value = input(f"{message}{suffix}: ").strip()
    return value or (default or "")


def ask_yes_no(message: str, default: bool = False) -> bool:
    if RICH:
        return Confirm.ask(message, default=default)
    suffix = " [Y/n]" if default else " [y/N]"
    answer = input(f"{message}{suffix} ").strip().lower()
    return default if not answer else answer in {"y", "yes"}


def pause() -> None:
    if not RICH:
        input("\nPress Enter to continue…")


def print_result_error(result: CommandResult) -> None:
    failure(result.summary())
    info(f"Command: {result.command_text}")


# ---------------------------------------------------------------------------
# Config registry
# ---------------------------------------------------------------------------


def powershell_path() -> Path:
    probe = run_powershell("$PROFILE", timeout=8)
    if probe.ok and probe.stdout:
        return Path(probe.stdout.splitlines()[-1].strip()).expanduser()
    candidates = [
        documents() / "PowerShell" / "Microsoft.PowerShell_profile.ps1",
        documents() / "WindowsPowerShell" / "Microsoft.PowerShell_profile.ps1",
    ]
    return first_existing_or_first(candidates)


def gitconfig_path() -> Path:
    configured = os.environ.get("GIT_CONFIG_GLOBAL")
    if configured:
        return Path(configured).expanduser()
    candidates = [home() / ".gitconfig", config_home() / "git" / "config"]
    return first_existing_or_first(candidates)


def starship_path() -> Path:
    configured = os.environ.get("STARSHIP_CONFIG")
    if configured:
        return Path(configured).expanduser()
    return first_existing_or_first([config_home() / "starship.toml", home() / ".config" / "starship.toml"])


def gitbash_path() -> Path:
    return first_existing_or_first([home() / ".bashrc", home() / ".bash_profile", home() / ".profile"])


def litecli_path() -> Path:
    if platform.system() == "Windows":
        return first_existing_or_first(
            [
                local_appdata() / "dbcli" / "litecli" / "config",
                roaming_appdata() / "dbcli" / "litecli" / "config",
            ]
        )
    return first_existing_or_first([config_home() / "litecli" / "config", home() / ".config" / "litecli" / "config"])


def mycli_path() -> Path:
    if platform.system() == "Windows":
        return first_existing_or_first([home() / ".myclirc", roaming_appdata() / "mycli" / "myclirc"])
    return first_existing_or_first([home() / ".myclirc", config_home() / "mycli" / "myclirc"])


def terminal_path() -> Path:
    local = local_appdata()
    candidates = [
        local / "Packages" / "Microsoft.WindowsTerminal_8wekyb3d8bbwe" / "LocalState" / "settings.json",
        local / "Packages" / "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe" / "LocalState" / "settings.json",
        local / "Microsoft" / "Windows Terminal" / "settings.json",
    ]
    return first_existing_or_first(candidates)


def vscode_path() -> Path:
    candidates = [
        roaming_appdata() / "Code" / "User" / "settings.json",
        roaming_appdata() / "Code - Insiders" / "User" / "settings.json",
        roaming_appdata() / "VSCodium" / "User" / "settings.json",
    ]
    return first_existing_or_first(candidates)


def sqlite_path() -> Path:
    return home() / ".sqliterc"


CONFIGS: tuple[ConfigSpec, ...] = (
    ConfigSpec(
        "powershell",
        "PowerShell profile",
        "Shell",
        powershell_path,
        "PowerShell startup profile.",
        "$PROFILE / fallback",
    ),
    ConfigSpec(
        "gitbash", "Git Bash profile", "Shell", gitbash_path, "Git Bash / Bash startup configuration.", "home dotfiles"
    ),
    ConfigSpec(
        "gitconfig",
        "Git global config",
        "Tool",
        gitconfig_path,
        "Global Git configuration.",
        "GIT_CONFIG_GLOBAL / standard path",
    ),
    ConfigSpec(
        "starship",
        "Starship config",
        "Prompt",
        starship_path,
        "Starship prompt configuration.",
        "STARSHIP_CONFIG / standard path",
    ),
    ConfigSpec("sqlite", "SQLite CLI config", "Database", sqlite_path, "SQLite CLI configuration.", "~/.sqliterc"),
    ConfigSpec(
        "litecli", "litecli config", "Database", litecli_path, "litecli configuration.", "litecli standard paths"
    ),
    ConfigSpec("mycli", "mycli config", "Database", mycli_path, "mycli configuration.", "mycli standard paths"),
    ConfigSpec(
        "terminal",
        "Windows Terminal settings",
        "Terminal",
        terminal_path,
        "Windows Terminal settings.json.",
        "Windows Terminal paths",
    ),
    ConfigSpec(
        "vscode", "VS Code settings", "Editor", vscode_path, "VS Code / VSCodium user settings.", "VS Code family paths"
    ),
)

ALIASES = {
    "ps": "powershell",
    "pwsh": "powershell",
    "bash": "gitbash",
    "git-bash": "gitbash",
    "wt": "terminal",
    "windows-terminal": "terminal",
    "code": "vscode",
    "vs-code": "vscode",
    "sqlite3": "sqlite",
    "my-cli": "mycli",
}


class ConfigRegistry:
    """Resolve config paths once, but always refresh live file metadata."""

    def __init__(self, specs: Sequence[ConfigSpec] | None = None) -> None:
        self.specs: tuple[ConfigSpec, ...] = tuple(CONFIGS if specs is None else specs)
        self._path_cache: list[tuple[ConfigSpec, Path]] | None = None

    def clear(self) -> None:
        self._path_cache = None

    def _paths(self) -> list[tuple[ConfigSpec, Path]]:
        if self._path_cache is not None:
            return list(self._path_cache)

        resolved: list[tuple[ConfigSpec, Path]] = []
        seen: set[str] = set()
        for spec in self.specs:
            try:
                path = normalize(spec.path_factory())
            except Exception:
                path = Path("<unavailable>")
            identity = str(path).casefold()
            if identity in seen:
                continue
            seen.add(identity)
            resolved.append((spec, path))
        resolved.sort(key=lambda item: (item[0].category.casefold(), item[0].name.casefold()))
        self._path_cache = resolved
        return list(resolved)

    def discover(
        self,
        *,
        existing_only: bool = False,
        include_digest: bool = False,
        validate: bool = False,
    ) -> list[ConfigInfo]:
        found = [
            build_config_info(spec, path, include_digest=include_digest, validate=validate)
            for spec, path in self._paths()
        ]
        return [item for item in found if item.exists] if existing_only else found

    def get(
        self,
        key: str,
        *,
        include_digest: bool = False,
        validate: bool = False,
    ) -> ConfigInfo | None:
        normalized = ALIASES.get(key.strip().lower(), key.strip().lower())
        for spec, path in self._paths():
            if spec.key == normalized:
                return build_config_info(spec, path, include_digest=include_digest, validate=validate)
        return None


REGISTRY = ConfigRegistry()


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _strip_jsonc(text: str) -> str:
    """Convert JSONC to strict JSON without modifying quoted string content."""
    out: list[str] = []
    i = 0
    in_string = False
    escape = False

    # Pass 1: remove comments while preserving strings exactly.
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            i += 2
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue

        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text) and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2 if i + 1 <= len(text) else 0
            continue

        out.append(ch)
        i += 1

    # Pass 2: remove trailing commas outside strings only.
    source = "".join(out)
    result: list[str] = []
    i = 0
    in_string = False
    escape = False
    while i < len(source):
        ch = source[i]
        if in_string:
            result.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            result.append(ch)
            i += 1
            continue

        if ch == ",":
            j = i + 1
            while j < len(source) and source[j] in " \t\r\n":
                j += 1
            if j < len(source) and source[j] in "}]":
                i += 1
                continue

        result.append(ch)
        i += 1

    return "".join(result)


def validate_json(path: Path) -> str | None:
    try:
        raw = path.read_text(encoding="utf-8-sig")
        json.loads(_strip_jsonc(raw))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return f"invalid JSON/JSONC: {exc}"
    return None


def validate_toml(path: Path) -> str | None:
    try:
        import tomllib
    except ImportError:
        return "TOML validation requires Python 3.11+"
    try:
        with path.open("rb") as handle:
            tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return f"invalid TOML: {exc}"
    return None


def content_issues(path: Path) -> list[str]:
    if not path.is_file():
        return []
    suffix = path.suffix.casefold()
    if suffix == ".json":
        issue = validate_json(path)
        return [issue] if issue else []
    if suffix == ".toml":
        issue = validate_toml(path)
        return [issue] if issue else []
    return []


def build_config_info(
    spec: ConfigSpec,
    path: Path,
    *,
    include_digest: bool = False,
    validate: bool = False,
) -> ConfigInfo:
    try:
        exists = path.exists()
        is_file = path.is_file()
        is_symlink = path.is_symlink()
        readable = exists and os.access(path, os.R_OK)
        writable = exists and os.access(path, os.W_OK)
        size = path.stat().st_size if is_file else None
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC) if is_file else None
        digest = sha256_file(path) if include_digest and readable and is_file else None
    except OSError:
        exists = is_file = readable = writable = False
        is_symlink = False
        size = None
        mtime = None
        digest = None

    issues: list[str] = []
    if not exists:
        if not path.parent.exists():
            issues.append("parent directory does not exist")
        return ConfigInfo(spec, path, False, False, is_symlink, False, False, None, None, None, tuple(issues))
    if not is_file:
        issues.append("path exists but is not a file")
    if not readable:
        issues.append("not readable")
    if not writable:
        issues.append("not writable")
    if is_symlink:
        issues.append("symbolic link")
    if validate:
        issues.extend(content_issues(path))
    return ConfigInfo(spec, path, True, is_file, is_symlink, readable, writable, size, mtime, digest, tuple(issues))


# ---------------------------------------------------------------------------
# Backup / restore / snapshots
# ---------------------------------------------------------------------------


def backup_root(root: Path | None = None) -> Path:
    return (root or Path.cwd() / BACKUP_DIR_NAME).expanduser()


def snapshot_dirs(root: Path | None = None) -> list[Path]:
    folder = backup_root(root)
    if not folder.is_dir():
        return []
    return sorted(
        [path for path in folder.iterdir() if path.is_dir() and (path / "manifest.json").is_file()],
        key=lambda path: path.name,
        reverse=True,
    )


def load_manifest(snapshot: Path) -> dict[str, object]:
    path = snapshot / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid snapshot manifest: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        raise ValueError("invalid snapshot manifest schema")
    return data


def unique_snapshot_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = root / snapshot_stamp()
    candidate = base
    counter = 2
    while candidate.exists():
        candidate = root / f"{base.name}-{counter:02d}"
        counter += 1
    candidate.mkdir(parents=True)
    return candidate


def create_backup(
    infos: Sequence[ConfigInfo],
    *,
    root: Path | None = None,
    dry_run: bool = False,
    label: str = "backup",
) -> tuple[Path | None, list[BackupItem]]:
    existing = [item for item in infos if item.exists and item.is_file]
    if not existing:
        return None, []

    session = None if dry_run else unique_snapshot_dir(backup_root(root))
    results: list[BackupItem] = []
    manifest_files: list[dict[str, object]] = []

    for index, info_item in enumerate(existing, start=1):
        filename = f"{index:02d}_{info_item.spec.key}_{info_item.path.name}"
        destination = (session / filename) if session else (backup_root(root) / "<dry-run>" / filename)
        if dry_run:
            results.append(
                BackupItem(
                    info_item.spec.key, info_item.path, destination, "would_backup", info_item.sha256, info_item.size
                )
            )
            continue

        try:
            atomic_copy(info_item.path, destination)
            actual = sha256_file(destination)
            status = "backed_up" if actual == info_item.sha256 else "verification_failed"
            if status != "backed_up":
                destination.unlink(missing_ok=True)
            results.append(BackupItem(info_item.spec.key, info_item.path, destination, status, actual, info_item.size))
            if status == "backed_up":
                manifest_files.append(
                    {
                        "key": info_item.spec.key,
                        "source": str(info_item.path),
                        "backup": filename,
                        "sha256": actual,
                        "size": info_item.size,
                        "mtime": info_item.mtime.isoformat() if info_item.mtime else None,
                    }
                )
        except OSError as exc:
            results.append(
                BackupItem(
                    info_item.spec.key, info_item.path, destination, f"failed: {exc}", info_item.sha256, info_item.size
                )
            )

    if session:
        manifest = {
            "schema": "config-finder/snapshot-v3",
            "tool": APP_NAME,
            "version": __version__,
            "created_at": utc_stamp(),
            "host": platform.node(),
            "label": label,
            "files": manifest_files,
        }
        atomic_write_text(session / "manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
        atomic_write_text(
            session / "README.txt",
            "config-finder snapshot\n"
            f"Created: {utc_stamp()}\n"
            "Restore: config_finder_v1.py --restore latest --force\n"
            "Files are exact-byte copies; metadata is stored in manifest.json.\n",
        )

    return session, results


def snapshot_summary(snapshot: Path) -> dict[str, object]:
    manifest = load_manifest(snapshot)
    files = [entry for entry in manifest["files"] if isinstance(entry, dict)]
    return {
        "name": snapshot.name,
        "path": str(snapshot),
        "created_at": manifest.get("created_at"),
        "label": manifest.get("label"),
        "files": len(files),
        "size": sum(int(item.get("size") or 0) for item in files),
    }


def resolve_snapshot(value: str, root: Path | None = None) -> Path:
    if value.strip().casefold() in {"latest", "last"}:
        snapshots = snapshot_dirs(root)
        if not snapshots:
            raise ValueError("no snapshots found")
        return snapshots[0]
    candidate = Path(value).expanduser()
    if not candidate.is_absolute() and root:
        rooted = backup_root(root) / candidate
        if rooted.exists():
            candidate = rooted
    if not candidate.exists():
        raise ValueError(f"snapshot not found: {candidate}")
    return candidate


def create_pre_restore_backup(info_item: ConfigInfo, root: Path | None) -> Path | None:
    if not info_item.exists:
        return None
    session, results = create_backup([info_item], root=root, label="pre-restore")
    if session and results and results[0].status == "backed_up":
        return session
    return None


def restore_snapshot(
    snapshot: Path,
    *,
    key: str | None = None,
    force: bool = False,
    allow_external_paths: bool = False,
    root: Path | None = None,
) -> int:
    try:
        manifest = load_manifest(snapshot)
    except ValueError as exc:
        failure(str(exc))
        return EXIT_ERROR

    entries = [entry for entry in manifest["files"] if isinstance(entry, dict)]
    if key:
        wanted = ALIASES.get(key.strip().lower(), key.strip().lower())
        entries = [entry for entry in entries if entry.get("key") == wanted]
    if not entries:
        failure("No matching file exists in this snapshot.")
        return EXIT_ERROR
    if not force:
        failure("Restore is destructive. Add --force to confirm in CLI mode.")
        return EXIT_USAGE

    failures = 0
    for entry in entries:
        key_name = str(entry.get("key", ""))
        backup_name = str(entry.get("backup", ""))
        source = (snapshot / backup_name).resolve()
        try:
            source.relative_to(snapshot.resolve())
        except ValueError:
            failure(f"Unsafe snapshot path rejected: {backup_name}")
            failures += 1
            continue

        expected_hash = str(entry.get("sha256", "")) or None
        if not source.is_file():
            failure(f"Missing snapshot file: {backup_name}")
            failures += 1
            continue
        actual_hash = sha256_file(source)
        if expected_hash and actual_hash != expected_hash:
            failure(f"Checksum mismatch for {key_name}; restore aborted for this file.")
            failures += 1
            continue

        current = REGISTRY.get(key_name, include_digest=True)
        if current:
            destination = current.path
        elif allow_external_paths and entry.get("source"):
            destination = Path(str(entry["source"])).expanduser()
        else:
            failure(f"No safe current target is known for '{key_name}'.")
            failures += 1
            continue

        if destination.is_symlink():
            failure(f"Refusing to replace symlink during restore: {destination}")
            failures += 1
            continue

        pre_restore = create_pre_restore_backup(current, root) if current else None
        if pre_restore:
            info(f"Safety backup: {pre_restore}")

        try:
            atomic_copy(source, destination)
            verified = sha256_file(destination)
            if expected_hash and verified != expected_hash:
                destination.unlink(missing_ok=True)
                failure(f"Restore verification failed for {key_name}.")
                failures += 1
                continue
            REGISTRY.clear()
            success(f"Restored {key_name} → {destination}")
        except OSError as exc:
            failure(f"Restore failed for {destination}: {exc}")
            failures += 1

    return EXIT_ERROR if failures else EXIT_OK


def prune_snapshots(root: Path | None, keep: int, dry_run: bool = False) -> list[Path]:
    snapshots = snapshot_dirs(root)
    stale = snapshots[keep:]
    if not dry_run:
        for snapshot in stale:
            remove_tree(snapshot)
            snapshot.with_suffix(".zip").unlink(missing_ok=True)
    return stale


def zip_snapshot(snapshot: Path) -> Path:
    archive = snapshot.with_suffix(".zip")
    temp = archive.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in snapshot.rglob("*"):
                if path.is_file():
                    zf.write(path, path.relative_to(snapshot))
        os.replace(temp, archive)
    finally:
        temp.unlink(missing_ok=True)
    return archive


# ---------------------------------------------------------------------------
# Snapshot compare/diff
# ---------------------------------------------------------------------------


def compare_snapshot(snapshot: Path, key: str) -> dict[str, object]:
    manifest = load_manifest(snapshot)
    wanted = ALIASES.get(key.strip().lower(), key.strip().lower())
    entry = next((item for item in manifest["files"] if isinstance(item, dict) and item.get("key") == wanted), None)
    if not entry:
        raise ValueError(f"'{wanted}' is not present in {snapshot.name}")
    current = REGISTRY.get(wanted, include_digest=True)
    if not current:
        raise ValueError(f"No current configuration path is known for '{wanted}'")
    backup = snapshot / str(entry["backup"])
    current_hash = current.sha256
    backup_hash = sha256_file(backup)
    return {
        "key": wanted,
        "path": str(current.path),
        "current_sha256": current_hash,
        "backup_sha256": backup_hash,
        "same": bool(current_hash and backup_hash and current_hash == backup_hash),
    }


def unified_diff(snapshot: Path, key: str) -> str:
    manifest = load_manifest(snapshot)
    wanted = ALIASES.get(key.strip().lower(), key.strip().lower())
    entry = next((item for item in manifest["files"] if isinstance(item, dict) and item.get("key") == wanted), None)
    if not entry:
        raise ValueError(f"'{wanted}' is not present in {snapshot.name}")
    current = REGISTRY.get(wanted)
    if not current or not current.exists:
        raise ValueError(f"Current config '{wanted}' does not exist")
    backup = snapshot / str(entry["backup"])
    try:
        before = backup.read_text(encoding="utf-8").splitlines(keepends=True)
        after = current.path.read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"text diff unavailable: {exc}") from exc
    return "".join(
        difflib.unified_diff(
            before,
            after,
            fromfile=f"snapshot/{wanted}",
            tofile=f"current/{wanted}",
        )
    )


# ---------------------------------------------------------------------------
# Editors / files
# ---------------------------------------------------------------------------


def open_path(path: Path) -> None:
    try:
        if platform.system() == "Windows":
            os.startfile(path)  # type: ignore[attr-defined]
            return
        command = "open" if platform.system() == "Darwin" else "xdg-open"
        subprocess.Popen([command, str(path)])
    except OSError as exc:
        raise RuntimeError(f"could not open {path}: {exc}") from exc


def reveal_path(path: Path) -> None:
    if platform.system() != "Windows":
        open_path(path.parent if path.is_file() else path)
        return
    target = str(path if path.exists() else path.parent)
    result = run_command(["explorer.exe", "/select," + target])
    if not result.ok:
        raise RuntimeError(result.summary())


def edit_path(path: Path) -> None:
    if not path.exists():
        raise RuntimeError(f"file does not exist: {path}")
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        command = [editor, str(path)] if len(editor.split()) == 1 else editor.split() + [str(path)]
        result = run_command(command, timeout=10)
        if result.not_found:
            raise RuntimeError(result.summary())
        return
    for candidate in ("code", "code-insiders"):
        if command_exists(candidate):
            result = run_command([candidate, "--reuse-window", str(path)], timeout=10)
            if result.ok or result.returncode == 0:
                return
    open_path(path)


def copy_to_clipboard(value: str) -> bool:
    try:
        if platform.system() == "Windows":
            return (
                subprocess.run(
                    ["clip"],
                    input=value,
                    text=True,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).returncode
                == 0
            )
        if platform.system() == "Darwin":
            return subprocess.run(["pbcopy"], input=value, text=True, check=False).returncode == 0
        if command_exists("wl-copy"):
            return subprocess.run(["wl-copy"], input=value, text=True, check=False).returncode == 0
        if command_exists("xclip"):
            return (
                subprocess.run(["xclip", "-selection", "clipboard"], input=value, text=True, check=False).returncode
                == 0
            )
    except OSError:
        return False
    return False


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------


def parse_json_payload(text: str) -> object:
    text = text.strip()
    if not text:
        raise ValueError("empty output")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        starts = sorted(index for index in (text.find("{"), text.find("[")) if index >= 0)
        for index in starts:
            try:
                return json.loads(text[index:])
            except json.JSONDecodeError:
                continue
    raise ValueError("no valid JSON payload found")


def json_valid(path: Path) -> bool:
    try:
        json.loads(path.read_text(encoding="utf-8-sig"))
        return True
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False


def export_scoop(output: Path | None = None) -> ExportItem:
    if not command_exists("scoop"):
        raise RuntimeError("Scoop is not available on PATH.")
    output = output or Path.cwd() / "scoop-export.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)

    attempts = [
        run_tool("scoop", ["export"], timeout=60),
        run_powershell("scoop export", timeout=60),
    ]
    for result in attempts:
        if result.ok and result.stdout:
            try:
                payload = parse_json_payload(result.stdout)
            except ValueError:
                continue
            atomic_write_text(output, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            return ExportItem("Scoop", output, "success")

    fallback = run_tool("scoop", ["list"], timeout=60)
    if fallback.ok and fallback.stdout:
        apps: list[dict[str, str]] = []
        for line in fallback.stdout.splitlines():
            stripped = line.strip()
            if not stripped or stripped.lower().startswith(("name", "----", "installed")):
                continue
            fields = stripped.split()
            if fields:
                apps.append({"name": fields[0], "version": fields[1] if len(fields) > 1 else ""})
        if apps:
            payload = {
                "schema": "config-finder/scoop-fallback-v1",
                "generated_at": utc_stamp(),
                "source": "scoop list",
                "apps": apps,
            }
            atomic_write_text(output, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            return ExportItem(
                "Scoop",
                output,
                "fallback",
                ("Native Scoop export was unavailable; exported installed app list instead.",),
            )

    detail = next((item.summary() for item in attempts if not item.ok), "no usable Scoop output")
    raise RuntimeError(f"Scoop export failed: {detail}")


def export_winget(output: Path | None = None) -> ExportItem:
    if platform.system() != "Windows":
        raise RuntimeError("WinGet export is only available on Windows.")
    if not command_exists("winget"):
        raise RuntimeError("WinGet is not available on PATH.")

    output = output or Path.cwd() / "winget-export.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    args = [
        "winget",
        "export",
        "--output",
        str(output),
        "--include-versions",
        "--accept-source-agreements",
        "--disable-interactivity",
    ]
    result = run_command(args, timeout=120)

    if not output.is_file():
        refresh = run_command(
            ["winget", "source", "update", "--accept-source-agreements", "--disable-interactivity"],
            timeout=120,
        )
        if refresh.ok:
            result = run_command(args, timeout=120)

    if not output.is_file():
        raise RuntimeError(f"WinGet export failed: {result.summary()}")
    if not json_valid(output):
        raise RuntimeError(f"WinGet produced invalid JSON: {output}")

    warnings = tuple(
        line.strip()
        for line in result.output.splitlines()
        if any(token in line.casefold() for token in ("warning", "could not", "no applicable"))
    )
    return ExportItem("WinGet", output, "success", warnings[:20])


def export_installed_apps(output: Path | None = None) -> ExportItem:
    if platform.system() != "Windows":
        raise RuntimeError("Installed-app inventory is only available on Windows.")
    output = output or Path.cwd() / "installed-apps.csv"
    output.parent.mkdir(parents=True, exist_ok=True)

    script = textwrap.dedent(
        r"""
        $paths = @(
            'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKLM:\Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
            'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*'
        )
        Get-ItemProperty $paths -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName } |
            Select-Object DisplayName, DisplayVersion, Publisher, InstallDate, UninstallString |
            Sort-Object DisplayName |
            ConvertTo-Csv -NoTypeInformation
        """
    )
    result = run_powershell(script, timeout=60)
    if not result.ok or not result.stdout:
        raise RuntimeError(f"Installed-app query failed: {result.summary()}")

    try:
        rows = list(csv.reader(result.stdout.splitlines()))
    except csv.Error as exc:
        raise RuntimeError(f"PowerShell returned invalid CSV: {exc}") from exc

    fd, raw_temp = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent), text=True)
    temp = Path(raw_temp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerows(rows)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)

    atomic_write_text(
        output.with_suffix(".meta.json"),
        json.dumps(
            {
                "tool": APP_NAME,
                "version": __version__,
                "generated_at": utc_stamp(),
                "source": "Windows Uninstall registry keys",
                "file": output.name,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
    )
    return ExportItem("Installed apps", output, "success")


def export_all(directory: Path | None = None) -> int:
    directory = directory or Path.cwd() / EXPORT_DIR_NAME
    directory.mkdir(parents=True, exist_ok=True)
    outputs: list[dict[str, object]] = []
    failures = 0
    jobs = (
        ("Scoop", lambda: export_scoop(directory / "scoop-export.json")),
        ("WinGet", lambda: export_winget(directory / "winget-export.json")),
        ("Installed apps", lambda: export_installed_apps(directory / "installed-apps.csv")),
    )
    for name, function in jobs:
        try:
            result = function()
            outputs.append(
                {"name": name, "path": str(result.path), "status": result.status, "warnings": list(result.warnings)}
            )
            show_export_result(result)
        except Exception as exc:
            failures += 1
            outputs.append({"name": name, "status": "failed", "error": str(exc)})
            failure(f"{name}: {exc}")
    atomic_write_text(
        directory / "export-manifest.json",
        json.dumps(
            {
                "schema": "config-finder/export-v2",
                "tool": APP_NAME,
                "name": APP_TITLE,
                "version": __version__,
                "developer": APP_AUTHOR,
                "github": APP_GITHUB,
                "created_at": utc_stamp(),
                "exports": outputs,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
    )
    return EXIT_ERROR if failures else EXIT_OK


def show_export_result(result: ExportItem) -> None:
    if result.status == "fallback":
        warning(f"{result.name} fallback → {result.path}")
    else:
        success(f"{result.name} → {result.path}")
    for warning_text in result.warnings:
        warning(warning_text)


# ---------------------------------------------------------------------------
# Diagnostics / status / bundle
# ---------------------------------------------------------------------------


def tool_versions() -> dict[str, str | None]:
    commands = {
        "git": ["git", "--version"],
        "pwsh": ["pwsh", "--version"],
        "powershell": ["powershell", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"],
        "starship": ["starship", "--version"],
        "sqlite3": ["sqlite3", "--version"],
        "litecli": ["litecli", "--version"],
        "mycli": ["mycli", "--version"],
        "scoop": ["scoop", "--version"],
        "winget": ["winget", "--version"],
    }
    result: dict[str, str | None] = {}
    for name, command in commands.items():
        if not command_exists(command[0]):
            result[name] = None
            continue
        probe = run_tool(command[0], command[1:], timeout=12)
        result[name] = probe.stdout.splitlines()[0] if probe.ok and probe.stdout else None
    return result


def doctor_payload() -> dict[str, object]:
    configs = REGISTRY.discover(validate=True)
    return {
        "tool": APP_NAME,
        "name": APP_TITLE,
        "version": __version__,
        "developer": APP_AUTHOR,
        "github": APP_GITHUB,
        "platform": platform.platform(),
        "python": platform.python_version(),
        "executable": sys.executable,
        "working_directory": str(Path.cwd()),
        "rich": RICH,
        "tools": {name: {"version": version, "path": command_path(name)} for name, version in tool_versions().items()},
        "config_issues": {item.spec.key: list(item.issues) for item in configs if item.issues and item.exists},
    }


def build_status() -> dict[str, object]:
    configs = REGISTRY.discover()
    counts = {
        "total": len(configs),
        "existing": sum(item.exists for item in configs),
        "missing": sum(not item.exists for item in configs),
        "warnings": sum(item.status == "warning" for item in configs),
        "healthy": sum(item.status == "ok" for item in configs),
    }
    return {
        "tool": APP_NAME,
        "name": APP_TITLE,
        "version": __version__,
        "developer": APP_AUTHOR,
        "github": APP_GITHUB,
        "counts": counts,
        "tools_available": {
            name: bool(command_path(name))
            for name in ("git", "pwsh", "starship", "sqlite3", "litecli", "mycli", "scoop", "winget")
        },
    }


def bundle(output_root: Path | None = None, *, zip_after: bool = True) -> int:
    base = output_root or Path.cwd() / EXPORT_DIR_NAME
    session = unique_snapshot_dir(base)
    config_dir = session / "configs"
    config_dir.mkdir(parents=True, exist_ok=True)

    configs = REGISTRY.discover(existing_only=True)
    manifest_files: list[dict[str, object]] = []
    failures = 0
    for index, item in enumerate(configs, 1):
        destination = config_dir / f"{index:02d}_{item.spec.key}_{item.path.name}"
        try:
            atomic_copy(item.path, destination)
            copied_hash = sha256_file(destination)
            if copied_hash != item.sha256:
                destination.unlink(missing_ok=True)
                failure(f"Bundle verification failed: {item.spec.key}")
                failures += 1
                continue
            manifest_files.append(
                {
                    "key": item.spec.key,
                    "source": str(item.path),
                    "file": destination.name,
                    "sha256": copied_hash,
                    "size": item.size,
                }
            )
        except OSError as exc:
            failure(f"Bundle backup failed for {item.spec.key}: {exc}")
            failures += 1

    atomic_write_text(
        config_dir / "manifest.json",
        json.dumps(
            {
                "schema": "config-finder/bundle-configs-v1",
                "tool": APP_NAME,
                "name": APP_TITLE,
                "version": __version__,
                "developer": APP_AUTHOR,
                "github": APP_GITHUB,
                "created_at": utc_stamp(),
                "files": manifest_files,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
    )

    export_code = export_all(session / "exports")
    bundle_manifest = {
        "schema": "config-finder/bundle-v2",
        "tool": APP_NAME,
        "name": APP_TITLE,
        "version": __version__,
        "developer": APP_AUTHOR,
        "github": APP_GITHUB,
        "created_at": utc_stamp(),
        "status": build_status(),
        "backup_failures": failures,
        "configs": manifest_files,
    }
    atomic_write_text(
        session / "bundle.json", json.dumps(bundle_manifest, indent=2, ensure_ascii=False, default=str) + "\n"
    )

    if zip_after:
        try:
            archive = zip_snapshot(session)
            success(f"Bundle → {archive}")
        except OSError as exc:
            failure(f"Bundle archive failed: {exc}")
            failures += 1
    else:
        success(f"Bundle → {session}")

    return EXIT_ERROR if failures or export_code else EXIT_OK


# ---------------------------------------------------------------------------
# Presentation
# ---------------------------------------------------------------------------


def status_mark(status: str) -> Text | str:
    if not RICH:
        return {"ok": "✓", "warning": "!", "missing": "·"}.get(status, "✗")
    if status == "ok":
        return Text("✓", style="bold green")
    if status == "warning":
        return Text("!", style="bold yellow")
    if status == "missing":
        return Text("·", style="dim")
    return Text("✗", style="bold red")


def print_dashboard(*, compact: bool = False, items: Sequence[ConfigInfo] | None = None) -> None:
    configs = list(items) if items is not None else REGISTRY.discover()
    counts = {
        "total": len(configs),
        "existing": sum(item.exists for item in configs),
        "missing": sum(not item.exists for item in configs),
        "warnings": sum(item.status == "warning" for item in configs),
        "healthy": sum(item.status == "ok" for item in configs),
    }

    if RICH:
        header = Table.grid(padding=(0, 3))
        header.add_column(style="bold cyan")
        header.add_column(justify="right")
        header.add_column(style="bold cyan")
        header.add_column(justify="right")
        header.add_row("Healthy", str(counts["healthy"]), "Existing", str(counts["existing"]))
        header.add_row("Warnings", str(counts["warnings"]), "Missing", str(counts["missing"]))
        header.add_row("Coverage", f"{counts['existing']}/{counts['total']}", "Version", __version__)
        header.add_row("Developer", APP_AUTHOR, "GitHub", APP_GITHUB)
        console.print(Panel(header, title=f"[bold cyan]{APP_NAME}[/]", border_style="cyan", expand=False))

        categories: dict[str, list[ConfigInfo]] = {}
        for item in configs:
            categories.setdefault(item.spec.category, []).append(item)
        for category, category_items in categories.items():
            table = Table(title=category, box=box.ROUNDED, header_style="bold cyan", show_lines=False)
            table.add_column("", width=3, justify="center")
            table.add_column("Key", style="bold cyan", no_wrap=True)
            table.add_column("Name", no_wrap=True)
            table.add_column("Path", overflow="fold")
            if not compact:
                table.add_column("Health", justify="center")
                table.add_column("Size", justify="right")
            for item in category_items:
                row = [status_mark(item.status), item.spec.key, item.spec.name, str(item.path)]
                if not compact:
                    row.extend([item.status, f"{item.size:,} B" if item.size is not None else "—"])
                table.add_row(*row)
            console.print(table)
        return

    print(f"\n{APP_NAME} v{__version__}")
    print(
        f"Healthy: {counts['healthy']} | Existing: {counts['existing']}/{counts['total']} "
        f"| Warnings: {counts['warnings']} | Missing: {counts['missing']}\n"
    )
    for item in configs:
        print(f"{status_mark(item.status)} {item.spec.key:<12} {item.path}")


def print_detail(item: ConfigInfo) -> None:
    data = item.to_dict()
    if RICH:
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold cyan")
        table.add_column()
        for key in (
            "key",
            "name",
            "category",
            "path",
            "exists",
            "readable",
            "writable",
            "size",
            "mtime",
            "sha256",
            "status",
        ):
            table.add_row(key, str(data[key]))
        table.add_row("issues", "; ".join(item.issues) if item.issues else "none")
        table.add_row("source", item.spec.source)
        table.add_row("description", item.spec.description)
        console.print(Panel(table, title=f"[bold]{item.spec.name}[/]", border_style="magenta"))
    else:
        for key, value in data.items():
            print(f"{key:<12}: {value}")


def print_snapshot_list(root: Path | None = None) -> None:
    snapshots = snapshot_dirs(root)
    if not snapshots:
        warning("No backup snapshots found.")
        return
    if not RICH:
        for index, snapshot in enumerate(snapshots, 1):
            summary = snapshot_summary(snapshot)
            print(f"{index:2}  {summary['name']}  {summary['files']} files  {summary['size']:,} B")
        return
    table = Table(title="Backup snapshots", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("#", justify="right", width=4)
    table.add_column("Snapshot")
    table.add_column("Label")
    table.add_column("Files", justify="right")
    table.add_column("Size", justify="right")
    for index, snapshot in enumerate(snapshots, 1):
        summary = snapshot_summary(snapshot)
        table.add_row(
            str(index), snapshot.name, str(summary["label"] or "—"), str(summary["files"]), f"{summary['size']:,} B"
        )
    console.print(table)


def json_dump(value: object) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False, default=str))


# ---------------------------------------------------------------------------
# Interactive dashboard
# ---------------------------------------------------------------------------


def choose_config() -> ConfigInfo | None:
    items = REGISTRY.discover()
    if not items:
        warning("No configurations discovered.")
        return None
    if RICH:
        table = Table(title="Configurations", box=box.SIMPLE)
        table.add_column("#", width=4)
        table.add_column("Key", style="bold cyan")
        table.add_column("Status", justify="center")
        table.add_column("Path")
        for index, item in enumerate(items, 1):
            table.add_row(str(index), item.spec.key, status_mark(item.status), str(item.path))
        console.print(table)
    else:
        for index, item in enumerate(items, 1):
            print(f"{index:2} {item.spec.key:<12} {item.path}")

    value = ask("Choose key or number (Enter = cancel)").strip()
    if not value:
        info("Selection cancelled.")
        return None
    if value.isdigit():
        index = int(value) - 1
        if 0 <= index < len(items):
            return items[index]
        warning("Invalid configuration number.")
        return None
    item = REGISTRY.get(value)
    if not item:
        warning(f"Unknown configuration: {value}")
    return item


def print_action_help() -> None:
    if not RICH:
        print("\nAction help")
        for key, (title, description) in ACTION_HELP.items():
            print(f"{key:>2}  {title:<16} {description}")
        return

    table = Table(title="Action help", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("Action", style="bold cyan", width=8)
    table.add_column("What it does", style="bold")
    table.add_column("Usage")
    for key, (title, description) in ACTION_HELP.items():
        table.add_row(key, title, description)
    console.print(table)


def print_command_help() -> None:
    if not RICH:
        for group, commands in COMMAND_GROUPS.items():
            print(f"\n{group}")
            for command, description in commands:
                print(f"  {command:<34} {description}")
        return

    console.print(
        Panel.fit(
            "[bold cyan]Command usage[/]\n"
            "Use commands from PowerShell/CMD, or run without arguments for the interactive menu.\n"
            "Use [bold]--help[/] for the full argparse reference and [bold]h[/] in the menu for action help.",
            border_style="cyan",
        )
    )
    for group, commands in COMMAND_GROUPS.items():
        table = Table(title=group, box=box.SIMPLE, header_style="bold cyan")
        table.add_column("Command", style="bold")
        table.add_column("Purpose")
        for command, description in commands:
            table.add_row(command, description)
        console.print(table)


def interactive() -> int:
    while True:
        if RICH:
            heading(f"{APP_NAME} v{__version__}", "Developer configuration command center")
            actions = Table(title="Actions", box=box.ROUNDED, show_header=False, padding=(0, 1), expand=False)
            actions.add_column("", style="bold cyan", no_wrap=True)
            actions.add_column("", style="bold cyan", no_wrap=True)
            actions.add_column("", style="bold cyan", no_wrap=True)
            actions.add_row("1 Dashboard", "2 Inspect", "3 Edit/Open")
            actions.add_row("4 Backup", "5 Snapshots", "6 Restore")
            actions.add_row("7 Exports", "8 Doctor", "9 Create")
            actions.add_row("10 Copy path", "0 Exit", "h Help")
            console.print(Panel(actions, border_style="magenta", expand=False))
            choice = Prompt.ask(
                "Action", choices=["0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "h"], default="0"
            )
        else:
            print("\nActions")
            print("1 Dashboard   2 Inspect    3 Edit/Open")
            print("4 Backup      5 Snapshots  6 Restore")
            print("7 Exports     8 Doctor     9 Create")
            print("10 Copy path  0 Exit")
            choice = input("Action [0/1/2/3/4/5/6/7/8/9/10/h] (0): ").strip() or "0"

        if choice == "h":
            print_action_help()
            print_command_help()
            pause()
            continue
        if choice == "0":
            success("Bye!")
            return EXIT_OK
        if choice == "1":
            print_dashboard()
        elif choice == "2":
            item = choose_config()
            if item:
                print_detail(item)
        elif choice == "3":
            item = choose_config()
            if item and item.exists:
                try:
                    edit_path(item.path)
                    success(f"Opened {item.path}")
                except RuntimeError as exc:
                    failure(str(exc))
            elif item:
                failure(f"File does not exist: {item.path}")
        elif choice == "4":
            code = action_backup(zip_after=ask_yes_no("Create ZIP archive too?"))
            if code:
                warning("Backup finished with errors.")
        elif choice == "5":
            print_snapshot_list()
        elif choice == "6":
            snapshots = snapshot_dirs()
            if not snapshots:
                warning("No snapshots found.")
            else:
                print_snapshot_list()
                selected = ask("Snapshot number (Enter = cancel)")
                if not selected:
                    info("Selection cancelled.")
                    pause()
                    continue
                if selected.isdigit() and 0 < int(selected) <= len(snapshots):
                    target = snapshots[int(selected) - 1]
                    if ask_yes_no(f"Restore {target.name}? A safety backup will be created first."):
                        restore_snapshot(target, force=True)
        elif choice == "7":
            export_all()
        elif choice == "8":
            print_doctor()
        elif choice == "9":
            item = choose_config()
            if item:
                action_create(item, force=False)
        elif choice == "10":
            item = choose_config()
            if item:
                if copy_to_clipboard(str(item.path)):
                    success(f"Copied {item.path}")
                else:
                    warning(f"Clipboard unavailable.\n{item.path}")
        else:
            warning("Invalid choice.")
        pause()


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def action_backup(*, root: Path | None = None, dry_run: bool = False, zip_after: bool = False) -> int:
    info(f"{'Previewing' if dry_run else 'Backing up'} existing configurations…")
    session, results = create_backup(
        REGISTRY.discover(existing_only=True, include_digest=True), root=root, dry_run=dry_run
    )
    if not results:
        warning("No existing configuration files found.")
        return EXIT_OK
    failures = 0
    for result in results:
        if result.status in {"backed_up", "would_backup"}:
            print(f"  {result.key:<12} → {result.destination}")
        else:
            failures += 1
            failure(f"{result.key}: {result.status}")
    if dry_run:
        info("Dry run complete; no files were written.")
    elif session and failures == 0:
        success(f"Backup complete → {session}")
        if zip_after:
            try:
                success(f"Archive → {zip_snapshot(session)}")
            except OSError as exc:
                failure(f"ZIP creation failed: {exc}")
                failures += 1
    return EXIT_ERROR if failures else EXIT_OK


def action_create(item: ConfigInfo, *, force: bool) -> int:
    if item.exists:
        info(f"Already exists: {item.path}")
        return EXIT_OK
    try:
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.touch(exist_ok=False)
    except OSError as exc:
        failure(f"Could not create {item.path}: {exc}")
        return EXIT_ERROR
    REGISTRY.clear()
    success(f"Created {item.path}")
    return EXIT_OK


def print_doctor() -> None:
    data = doctor_payload()
    if not RICH:
        json_dump(data)
        return

    table = Table(title="Environment health", box=box.ROUNDED, header_style="bold cyan")
    table.add_column("Tool", style="bold")
    table.add_column("Status", justify="center")
    table.add_column("Version")
    table.add_column("Path", overflow="fold")

    for name, details in data["tools"].items():
        # `doctor_payload()` intentionally exposes structured records so JSON
        # consumers can use both the version and resolved executable path.
        # Rich needs scalar renderables, so format those records here.
        version = details.get("version") if isinstance(details, dict) else None
        path = details.get("path") if isinstance(details, dict) else None
        available = bool(path or version)
        table.add_row(
            str(name),
            "✓" if available else "·",
            str(version or "—"),
            str(path or "not found"),
        )

    console.print(table)

    issues = data["config_issues"]
    if issues:
        issue_table = Table(title="Configuration warnings", box=box.ROUNDED)
        issue_table.add_column("Key", style="bold yellow")
        issue_table.add_column("Issue")
        for key, values in issues.items():
            issue_table.add_row(str(key), "; ".join(str(value) for value in values))
        console.print(issue_table)
    else:
        success("No configuration health issues detected.")


# ---------------------------------------------------------------------------
# Project identity / self-test
# ---------------------------------------------------------------------------


def print_about() -> None:
    if not RICH:
        print(f"{APP_TITLE} v{__version__}")
        print(APP_TAGLINE)
        print(f"Developer : {APP_AUTHOR}")
        print(f"GitHub    : {APP_GITHUB}")
        print(f"Python    : {platform.python_version()}")
        print(f"Platform  : {platform.platform()}")
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan")
    grid.add_column()
    grid.add_row("Project", f"[bold white]{APP_TITLE}[/] v{__version__}")
    grid.add_row("Purpose", APP_TAGLINE)
    grid.add_row("Developer", f"[bold]{APP_AUTHOR}[/]")
    grid.add_row("GitHub", f"[underline]{APP_GITHUB}[/]")
    grid.add_row("Python", platform.python_version())
    grid.add_row("Platform", platform.platform())
    grid.add_row("UI", "Rich" if RICH else "Plain text")
    console.print(Panel(grid, title="[bold cyan]About[/]", border_style="cyan"))


def self_test() -> int:
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, condition: bool, detail: str = "ok") -> None:
        checks.append((name, condition, detail))

    try:
        with tempfile.TemporaryDirectory(prefix="config-finder-self-test-") as raw:
            root = Path(raw)
            source = root / "sample.json"
            destination = root / "nested" / "sample.json"
            payload = {"tool": APP_NAME, "author": APP_AUTHOR, "version": __version__}

            atomic_write_text(source, json.dumps(payload, indent=2) + "\n")
            check("atomic write", source.is_file())
            check("JSON round-trip", json.loads(source.read_text(encoding="utf-8")) == payload)

            atomic_copy(source, destination)
            check("atomic copy", destination.is_file())
            check("checksum match", sha256_file(source) == sha256_file(destination))

            jsonc = '{\n  // comment\n  "value": 1,\n  "literal": "text,} remains unchanged",\n}\n'
            jsonc_path = root / "settings.json"
            jsonc_path.write_text(jsonc, encoding="utf-8")
            check("JSONC validation", validate_json(jsonc_path) is None)

            backup_dir = root / "backups"
            spec = ConfigSpec("test", "Test", "Test", lambda: source, "test", "self-test")
            info_item = build_config_info(spec, source, include_digest=True, validate=True)
            session, backups = create_backup([info_item], root=backup_dir)
            check("backup creation", bool(session and backups and backups[0].status == "backed_up"))
            if session and backups:
                check("backup verification", sha256_file(backups[0].destination) == info_item.sha256)

    except Exception as exc:
        check("self-test execution", False, str(exc))

    failed = [item for item in checks if not item[1]]
    if RICH:
        table = Table(title="Self-test", box=box.ROUNDED, header_style="bold cyan")
        table.add_column("Check")
        table.add_column("Status", justify="center")
        table.add_column("Detail")
        for name, ok, detail in checks:
            table.add_row(name, "✓" if ok else "✗", detail)
        console.print(table)
    else:
        for name, ok, detail in checks:
            print(f"{'✓' if ok else '✗'} {name}: {detail}")

    if failed:
        failure(f"{len(failed)} self-test(s) failed.")
        return EXIT_ERROR
    success(f"All {len(checks)} self-tests passed.")
    return EXIT_OK


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description=f"{APP_TITLE} v{__version__} — {APP_TAGLINE}.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            f"""
            QUICK START
            -----------
              python {APP_NAME}.py                    # interactive menu
              python {APP_NAME}.py --dashboard        # explicit menu
              python {APP_NAME}.py --status           # quick health summary
              python {APP_NAME}.py --doctor           # diagnostics
              python {APP_NAME}.py --backup --zip     # verified backup + ZIP
              python {APP_NAME}.py --export-all       # package/app exports

            CONFIG KEYS / ALIASES
            ---------------------
              powershell / ps / pwsh
              gitbash / bash
              gitconfig
              starship
              sqlite / sqlite3
              litecli
              mycli / my-cli
              terminal / wt / windows-terminal
              vscode / code / vs-code

            SAFE RESTORE
            ------------
              Restore is intentionally gated:
              python {APP_NAME}.py --restore latest --force

            MACHINE OUTPUT
            --------------
              Add --json to commands that support structured output.

            PROJECT
            -------
              Developer : {APP_AUTHOR}
              GitHub    : {APP_GITHUB}

            Interactive menu: press Enter at Action to choose 0 (Exit).
            Press `h` for action + command help.
            """
        ),
    )
    configure_parser(parser)
    return parser


def configure_parser(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--dashboard", action="store_true", help="Open the dashboard explicitly")
    parser.add_argument("--about", action="store_true", help="Show project and developer information")
    parser.add_argument("--self-test", action="store_true", help="Run built-in non-destructive integrity tests")
    parser.add_argument("-e", "--existing", action="store_true", help="Show only existing configs")
    parser.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    parser.add_argument("--status", action="store_true", help="Compact system/config status")
    parser.add_argument("--refresh", action="store_true", help="Refresh discovered paths before the operation")
    parser.add_argument("-k", "--key", metavar="NAME", help="Show one config")
    parser.add_argument("--detail", metavar="NAME", help="Inspect a config")
    parser.add_argument("--edit", metavar="NAME", help="Edit/open a config")
    parser.add_argument("--open", metavar="NAME", help="Open a config with the OS default")
    parser.add_argument("--reveal", metavar="NAME", help="Reveal a config in Explorer/file manager")
    parser.add_argument("--copy", metavar="NAME", help="Copy the config path")
    parser.add_argument("--create", metavar="NAME", help="Create a missing config")
    parser.add_argument("--backup", action="store_true", help="Create an exact-byte backup snapshot")
    parser.add_argument("--backup-dir", metavar="DIR", type=Path, help="Backup root")
    parser.add_argument("--zip", action="store_true", help="Create a ZIP archive after backup")
    parser.add_argument("--dry-run", action="store_true", help="Preview a backup/prune without writing")
    parser.add_argument("--list-backups", action="store_true", help="List backup snapshots")
    parser.add_argument("--restore", metavar="SNAPSHOT", help="Restore a snapshot path or 'latest'")
    parser.add_argument("--restore-key", metavar="NAME", help="Restore only one config key")
    parser.add_argument(
        "--allow-external-paths", action="store_true", help="Allow trusted snapshots to use recorded external paths"
    )
    parser.add_argument("--compare", metavar="KEY", help="Compare current config with a snapshot")
    parser.add_argument("--diff", metavar="KEY", help="Show unified text diff with a snapshot")
    parser.add_argument("--snapshot", metavar="PATH", help="Snapshot path/name used by compare/diff")
    parser.add_argument("--prune", action="store_true", help="Remove old snapshots")
    parser.add_argument("--keep", type=int, default=5, help="Number of snapshots to keep with --prune")
    parser.add_argument("--export-scoop", action="store_true", help="Export Scoop")
    parser.add_argument("--export-winget", action="store_true", help="Export WinGet")
    parser.add_argument("--export-apps", action="store_true", help="Export installed Windows applications")
    parser.add_argument("--export-all", action="store_true", help="Export all available inventories")
    parser.add_argument("--output-dir", metavar="DIR", type=Path, help="Export output directory")
    parser.add_argument("--bundle", action="store_true", help="Create one portable bundle of configs + exports")
    parser.add_argument("--all", action="store_true", help="Compatibility alias for backup + all exports")
    parser.add_argument("--doctor", action="store_true", help="Run environment diagnostics")
    parser.add_argument("--validate", action="store_true", help="Validate config paths and JSON/TOML content")
    parser.add_argument("--force", action="store_true", help="Confirm destructive command-line operations")
    parser.add_argument("--menu", action="store_true", help="Force interactive mode")
    parser.add_argument("--usage", action="store_true", help="Show practical command examples")
    parser.add_argument("--help-actions", action="store_true", help="Show interactive action and command help")


def require(key: str) -> ConfigInfo:
    item = REGISTRY.get(key)
    if item:
        return item
    available = ", ".join(spec.key for spec in CONFIGS)
    failure(f"Unknown config '{key}'. Available: {available}")
    raise SystemExit(EXIT_USAGE)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.usage or args.help_actions:
        print_command_help()
        if args.help_actions and not args.usage:
            print_action_help()
        return EXIT_OK

    if args.refresh:
        REGISTRY.clear()

    interactive_requested = args.dashboard or args.menu or (argv is None and len(sys.argv) == 1)
    if interactive_requested:
        return interactive()

    if args.about:
        if args.json:
            json_dump(
                {
                    "name": APP_TITLE,
                    "app": APP_NAME,
                    "version": __version__,
                    "tagline": APP_TAGLINE,
                    "developer": APP_AUTHOR,
                    "github": APP_GITHUB,
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                }
            )
        else:
            print_about()
        return EXIT_OK

    if args.self_test:
        return self_test()

    if args.status:
        payload = build_status()
        if args.json:
            json_dump(payload)
        else:
            counts = payload["counts"]
            print(
                f"{APP_NAME} v{__version__}: {counts['healthy']} healthy | {counts['warnings']} warnings | {counts['missing']} missing"
            )
        return EXIT_OK

    if args.doctor:
        if args.json:
            json_dump(doctor_payload())
        else:
            print_doctor()
        return EXIT_OK

    if args.validate:
        issues = {item.spec.key: list(item.issues) for item in REGISTRY.discover(validate=True) if item.issues}
        if args.json:
            json_dump(issues)
        elif issues:
            for key, values in issues.items():
                failure(f"{key}: {'; '.join(values)}")
        else:
            success("All discovered configs passed validation.")
        return EXIT_ERROR if issues else EXIT_OK

    if args.list_backups:
        snapshots = snapshot_dirs(args.backup_dir)
        if args.json:
            json_dump([snapshot_summary(path) for path in snapshots])
        else:
            print_snapshot_list(args.backup_dir)
        return EXIT_OK

    if args.prune:
        if args.keep < 1:
            failure("--keep must be at least 1")
            return EXIT_USAGE
        stale = prune_snapshots(args.backup_dir, args.keep, dry_run=args.dry_run)
        info(f"{'Would remove' if args.dry_run else 'Removed'} {len(stale)} snapshot(s).")
        return EXIT_OK

    if args.all:
        backup_code = action_backup(root=args.backup_dir, dry_run=args.dry_run, zip_after=args.zip)
        if args.dry_run:
            info("Skipping package exports because --dry-run was requested.")
            return backup_code
        export_code = export_all(args.output_dir)
        return EXIT_ERROR if backup_code or export_code else EXIT_OK

    if args.bundle:
        return bundle(args.output_dir, zip_after=True)

    if args.export_all:
        return export_all(args.output_dir)

    if args.export_scoop or args.export_winget or args.export_apps:
        actions = []
        if args.export_scoop:
            actions.append(lambda: export_scoop((args.output_dir / "scoop-export.json") if args.output_dir else None))
        if args.export_winget:
            actions.append(lambda: export_winget((args.output_dir / "winget-export.json") if args.output_dir else None))
        if args.export_apps:
            actions.append(
                lambda: export_installed_apps((args.output_dir / "installed-apps.csv") if args.output_dir else None)
            )
        failures = 0
        for action in actions:
            try:
                show_export_result(action())
            except Exception as exc:
                failure(str(exc))
                failures += 1
        return EXIT_ERROR if failures else EXIT_OK

    if args.backup:
        return action_backup(root=args.backup_dir, dry_run=args.dry_run, zip_after=args.zip)

    if args.restore:
        if not args.force:
            failure("Restore is destructive. Add --force.")
            return EXIT_USAGE
        try:
            snapshot = resolve_snapshot(args.restore, args.backup_dir)
        except ValueError as exc:
            failure(str(exc))
            return EXIT_ERROR
        return restore_snapshot(
            snapshot,
            key=args.restore_key,
            force=True,
            allow_external_paths=args.allow_external_paths,
            root=args.backup_dir,
        )

    if args.compare or args.diff:
        if not args.snapshot:
            failure("--compare/--diff requires --snapshot")
            return EXIT_USAGE
        key = args.compare or args.diff
        try:
            snapshot = resolve_snapshot(args.snapshot, args.backup_dir)
        except ValueError as exc:
            failure(str(exc))
            return EXIT_ERROR
        try:
            if args.compare:
                result = compare_snapshot(snapshot, key)
                if args.json:
                    json_dump(result)
                elif result["same"]:
                    success(f"{key}: current file matches snapshot")
                else:
                    warning(f"{key}: current file differs from snapshot")
                    print(f"Current : {result['current_sha256']}")
                    print(f"Backup  : {result['backup_sha256']}")
                return EXIT_OK if result["same"] else EXIT_DIFFERENT
            diff = unified_diff(snapshot, key)
            print(diff or "No text differences.")
            return EXIT_OK
        except ValueError as exc:
            failure(str(exc))
            return EXIT_ERROR

    if args.detail:
        item = REGISTRY.get(args.detail, include_digest=True, validate=True)
        if not item:
            return require(args.detail)
        if args.json:
            json_dump(item.to_dict())
        else:
            print_detail(item)
        return EXIT_OK

    if args.edit:
        item = require(args.edit)
        if not item.exists:
            failure(f"File does not exist: {item.path}")
            return EXIT_ERROR
        try:
            edit_path(item.path)
            success(f"Opened {item.path}")
        except RuntimeError as exc:
            failure(str(exc))
            return EXIT_ERROR
        return EXIT_OK

    if args.open:
        item = require(args.open)
        if not item.exists:
            failure(f"File does not exist: {item.path}")
            return EXIT_ERROR
        try:
            open_path(item.path)
            success(f"Opened {item.path}")
        except RuntimeError as exc:
            failure(str(exc))
            return EXIT_ERROR
        return EXIT_OK

    if args.reveal:
        item = require(args.reveal)
        try:
            reveal_path(item.path)
            success(f"Revealed {item.path}")
        except RuntimeError as exc:
            failure(str(exc))
            return EXIT_ERROR
        return EXIT_OK

    if args.copy:
        item = require(args.copy)
        if copy_to_clipboard(str(item.path)):
            success(f"Copied {item.path}")
            return EXIT_OK
        warning(f"Clipboard unavailable. Path: {item.path}")
        return EXIT_ERROR

    if args.create:
        return action_create(require(args.create), force=args.force)

    results = REGISTRY.discover(existing_only=args.existing)
    if args.key:
        item = require(args.key)
        results = [item] if (not args.existing or item.exists) else []

    if args.json:
        json_dump([item.to_dict() for item in results])
    else:
        print_dashboard(compact=False, items=results)
        if args.key and results:
            print_detail(results[0])
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
