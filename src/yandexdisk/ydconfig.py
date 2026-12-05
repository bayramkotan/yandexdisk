"""Read and write the yandex-disk daemon config (config.cfg).

Unknown keys and comment lines are kept untouched on save.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "yandex-disk"
DEFAULT_CONFIG = DEFAULT_CONFIG_DIR / "config.cfg"
DEFAULT_AUTH = DEFAULT_CONFIG_DIR / "passwd"
DEFAULT_SYNC_DIR = Path.home() / "Yandex.Disk"

PROXY_PROTOCOLS = ("http", "https", "socks4", "socks5")
_FLAGS = ("read-only", "overwrite")


@dataclass
class Proxy:
    mode: str = "auto"          # auto | no | manual
    protocol: str = "https"
    host: str = ""
    port: int = 0
    login: str = ""
    password: str = ""

    def to_value(self) -> str:
        if self.mode in ("auto", "no"):
            return self.mode
        parts = [self.protocol, self.host, str(self.port or "")]
        if self.login:
            parts += [self.login, self.password]
        return ",".join(parts)

    @classmethod
    def from_value(cls, value: str) -> "Proxy":
        v = (value or "auto").strip()
        if v.lower() in ("auto", ""):
            return cls("auto")
        if v.lower() in ("no", "none", "off"):
            return cls("no")
        parts = v.split(",")
        p = cls("manual")
        p.protocol = parts[0].strip().lower() if parts else "https"
        p.host = parts[1].strip() if len(parts) > 1 else ""
        try:
            p.port = int(parts[2]) if len(parts) > 2 and parts[2].strip() else 0
        except ValueError:
            p.port = 0
        p.login = parts[3] if len(parts) > 3 else ""
        p.password = ",".join(parts[4:]) if len(parts) > 4 else ""
        return p


@dataclass
class YDConfig:
    path: Path = DEFAULT_CONFIG
    auth: str = str(DEFAULT_AUTH)
    dir: str = str(DEFAULT_SYNC_DIR)
    exclude_dirs: list[str] = field(default_factory=list)
    proxy: Proxy = field(default_factory=Proxy)
    read_only: bool = False
    overwrite: bool = False
    extra: dict[str, str] = field(default_factory=dict)
    _lines: list[str] = field(default_factory=list, repr=False)

    @property
    def exists(self) -> bool:
        return Path(self.path).is_file()


def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _flag_value(v: str) -> bool:
    return _unquote(v).strip().lower() not in ("false", "no", "0", "off")


def load(path: str | os.PathLike | None = None) -> YDConfig:
    p = Path(path) if path else DEFAULT_CONFIG
    cfg = YDConfig(path=p)
    if not p.is_file():
        return cfg
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    cfg._lines = lines
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key, _, value = s.partition("=")
        key = key.strip()
        if key == "auth":
            cfg.auth = _unquote(value)
        elif key == "dir":
            cfg.dir = _unquote(value)
        elif key == "exclude-dirs":
            cfg.exclude_dirs = [d.strip() for d in _unquote(value).split(",") if d.strip()]
        elif key == "proxy":
            cfg.proxy = Proxy.from_value(_unquote(value))
        elif key == "read-only":
            cfg.read_only = _flag_value(value)
        elif key == "overwrite":
            cfg.overwrite = _flag_value(value)
        else:
            cfg.extra[key] = _unquote(value)
    return cfg


def _render_value(key: str, cfg: YDConfig) -> str | None:
    if key == "auth":
        return f'auth="{cfg.auth}"'
    if key == "dir":
        return f'dir="{cfg.dir}"'
    if key == "exclude-dirs":
        return f'exclude-dirs="{",".join(cfg.exclude_dirs)}"' if cfg.exclude_dirs else None
    if key == "proxy":
        return f'proxy="{cfg.proxy.to_value()}"'
    if key == "read-only":
        return 'read-only=""' if cfg.read_only else None
    if key == "overwrite":
        return 'overwrite=""' if cfg.overwrite else None
    return None


MANAGED = ("auth", "dir", "exclude-dirs", "proxy", "read-only", "overwrite")


def render(cfg: YDConfig) -> str:
    out: list[str] = []
    seen: set[str] = set()
    for line in cfg._lines:
        s = line.strip()
        key = s.partition("=")[0].strip() if "=" in s and not s.startswith("#") else None
        if key in MANAGED:
            if key in seen:
                continue
            seen.add(key)
            new = _render_value(key, cfg)
            if new is not None:
                out.append(new)
        elif key and key in cfg.extra:
            out.append(f'{key}="{cfg.extra[key]}"')
            seen.add(key)
        else:
            out.append(line)
    for key in MANAGED:
        if key not in seen:
            new = _render_value(key, cfg)
            if new is not None:
                out.append(new)
    for key, value in cfg.extra.items():
        if key not in seen:
            out.append(f'{key}="{value}"')
    return "\n".join(out).rstrip("\n") + "\n"


def save(cfg: YDConfig) -> Path:
    p = Path(cfg.path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        backup = p.with_suffix(p.suffix + ".bak")
        backup.write_text(p.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(render(cfg), encoding="utf-8")
    tmp.replace(p)
    cfg._lines = p.read_text(encoding="utf-8").splitlines()
    return p
