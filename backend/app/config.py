"""Environment configuration for the API service."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

KEY_ALIASES = {
    "GEMINI_API_KEY": ("GOOGLE_API_KEY",),
}

LOCAL_HOSTS = ("localhost", "127.0.0.1", "testserver")
LOCAL_FRONTEND_ORIGINS = ("http://localhost:5173",)
RENDER_FRONTEND_ORIGINS = ("https://free-api-coding-agent.onrender.com",)
_FILE_MANAGED_VALUES: dict[str, str] = {}
_LAST_SIGNATURE: tuple[tuple[str, int | None], ...] | None = None


def allowed_hosts() -> list[str]:
    configured = os.getenv("ALLOWED_HOSTS", "").strip()
    if configured:
        return [host.strip() for host in configured.split(",") if host.strip()]
    if render_host := os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip():
        return [render_host]
    return list(LOCAL_HOSTS)


def frontend_origins() -> list[str]:
    configured = os.getenv("FRONTEND_ORIGINS", "").strip()
    if configured:
        return [origin.strip().rstrip("/") for origin in configured.split(",") if origin.strip()]
    if os.getenv("RENDER"):
        return list(RENDER_FRONTEND_ORIGINS)
    return list(LOCAL_FRONTEND_ORIGINS)


def environment_files(backend_root: Path, explicit_path: str | None = None) -> list[Path]:
    """Return env files in precedence order, excluding duplicate locations.

    Existing non-empty process environment variables always win.
    """
    project_root = backend_root.parent
    paths: list[Path] = []
    if explicit_path:
        selected = Path(explicit_path).expanduser()
        paths.append(selected if selected.is_absolute() else project_root / selected)
    paths.extend((backend_root / ".env", project_root / ".env"))

    unique: list[Path] = []
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved not in seen:
            unique.append(resolved)
            seen.add(resolved)
    return unique


def _apply_aliases() -> None:
    for target, aliases in KEY_ALIASES.items():
        if os.getenv(target, "").strip():
            continue
        for alias in aliases:
            if value := os.getenv(alias, "").strip():
                os.environ[target] = value
                _FILE_MANAGED_VALUES[target] = value
                break


def _signature(paths: list[Path]) -> tuple[tuple[str, int | None], ...]:
    sig = []
    for path in paths:
        try:
            sig.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            sig.append((str(path), None))
    return tuple(sig)


def load_environment(backend_root: Path, explicit_path: str | None = None) -> list[Path]:
    """Load local env files without overriding non-empty deployment variables."""
    global _LAST_SIGNATURE
    paths = environment_files(backend_root, explicit_path)
    loaded: list[Path] = []
    merged: dict[str, str] = {}
    for path in paths:
        if path.is_file():
            loaded.append(path)
            for key, value in dotenv_values(path).items():
                if value is None:
                    continue
                cleaned = value.strip()
                if key not in merged or (not merged[key] and cleaned):
                    merged[key] = cleaned

    for key, value in merged.items():
        current = os.environ.get(key, "").strip()
        managed = key in _FILE_MANAGED_VALUES and current == _FILE_MANAGED_VALUES[key]
        if not current or managed:
            if value:
                os.environ[key] = value
                _FILE_MANAGED_VALUES[key] = value
            elif managed:
                os.environ.pop(key, None)
                _FILE_MANAGED_VALUES.pop(key, None)
        else:
            _FILE_MANAGED_VALUES.pop(key, None)

    _LAST_SIGNATURE = _signature(paths)
    return loaded


def configure_environment(backend_root: Path) -> list[Path]:
    """Load the configured files, honoring an optional ENV_FILE variable."""
    loaded = load_environment(backend_root, os.getenv("ENV_FILE"))
    _apply_aliases()
    return loaded


def refresh_environment(backend_root: Path) -> bool:
    """Reload .env files if any configured file was created, removed, or modified."""
    paths = environment_files(backend_root, os.getenv("ENV_FILE"))
    if _signature(paths) == _LAST_SIGNATURE:
        _apply_aliases()
        return False
    configure_environment(backend_root)
    return True
