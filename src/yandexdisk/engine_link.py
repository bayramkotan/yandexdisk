"""The bridge to yandexdisk-engine, a separate program. The app works without it."""
from __future__ import annotations

import importlib
import importlib.metadata
import re
import sys
from pathlib import Path

PACKAGE = "yandexdisk-engine"
NEEDED = (0, 1, 5)
SYSTEM_LIB = Path("/usr/lib/yandexdisk-engine")       # where the .deb, .rpm and Arch packages put it


def pip_version() -> str:
    importlib.invalidate_caches()
    try:
        return importlib.metadata.version(PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return ""


def package_version() -> str:
    try:
        text = (SYSTEM_LIB / "yandexdisk_engine" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'__version__ = "(.+?)"', text)
    return m.group(1) if m else ""


def installed() -> dict[str, str]:
    """How the engine is installed: {"pip": version, "package": version}. pip's copy is used first."""
    return {k: v for k, v in (("pip", pip_version()), ("package", package_version())) if v}


def version() -> str:
    """The version in use, or '' when the engine is not installed."""
    ways = installed()
    return next(iter(ways.values()), "")


def ready() -> bool:
    """Installed, and new enough for this app. An older one can only be updated from here."""
    v = version()
    return bool(v) and tuple(int(x) if x.isdigit() else 0 for x in v.split(".")[:3]) >= NEEDED


def forget_modules() -> None:
    """After installing or removing: the next use loads what is on the disk now."""
    for name in [n for n in sys.modules if n.split(".")[0] == "yandexdisk_engine"]:
        del sys.modules[name]
    importlib.invalidate_caches()


def mod(name: str):
    lib = str(SYSTEM_LIB)
    if not pip_version() and package_version() and lib not in sys.path:
        sys.path.append(lib)
    return importlib.import_module(f"yandexdisk_engine.{name}")


def pip_attempts(spec: list[str]) -> list[list[str]]:
    base = ["-m", "pip", "install", "--upgrade", "--disable-pip-version-check", *spec]
    return [base, base + ["--break-system-packages"], base + ["--user", "--break-system-packages"]]


def pip_retry(out: str, attempt: int) -> bool:
    return ("externally-managed-environment" in out and attempt == 0) or \
        (("Permission denied" in out or "Errno 13" in out) and attempt < 2)
