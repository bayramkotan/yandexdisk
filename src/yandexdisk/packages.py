"""Installs and removes the two sync engines on every Linux family. No Qt in here: the window runs
these functions in a thread, the command line runs them directly."""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from . import __version__, diagnostics, engine_link

REPO = "https://github.com/bayramkotan/yandexdisk"
ENGINE = engine_link.PACKAGE
YANDEX = "https://repo.yandex.ru/yandex-disk/"
FAMILIES = {"arch": ("arch", "cachyos", "manjaro", "endeavouros", "garuda", "artix"),
            "deb": ("debian", "ubuntu", "mint", "pop", "neon", "elementary", "zorin", "kali", "raspbian"),
            "suse": ("suse", "opensuse", "sles"),
            "rpm": ("fedora", "rhel", "centos", "rocky", "alma", "nobara", "ol")}
TOOL = {"arch": "pacman", "deb": "apt-get", "suse": "zypper", "rpm": "dnf"}
ASSET = {"arch": f"{ENGINE}.pkg.tar.zst", "deb": f"{ENGINE}.deb", "suse": f"{ENGINE}.rpm", "rpm": f"{ENGINE}.rpm"}
LABEL = {"arch": "Arch", "deb": ".deb", "suse": ".rpm", "rpm": ".rpm"}


class Failed(Exception):
    def __init__(self, message: str, output: str = ""):
        super().__init__(message)
        self.output = output


def os_words() -> list[str]:
    words: list[str] = []
    try:
        for ln in Path("/etc/os-release").read_text().splitlines():
            if ln.startswith(("ID=", "ID_LIKE=")):
                words += ln.split("=", 1)[1].strip().strip('"').lower().split()
    except OSError:
        pass
    return words


def family() -> str:
    """arch, deb, rpm, suse, or '' where only pip fits."""
    for w in os_words():                         # ID comes first and is the most exact
        for fam, names in FAMILIES.items():
            if any(w == n or w.startswith(n + "-") for n in names):
                return fam if shutil.which(TOOL[fam]) else ""
    return ""


def root(gui: bool) -> list[str]:
    """What asks for the administrator's password. The app itself never sees it."""
    if os.geteuid() == 0:
        return []
    for tool in (("pkexec",) if gui else ("sudo", "doas", "pkexec")):
        if shutil.which(tool):
            return [tool]
    raise Failed("pkexec is not installed, so the desktop cannot ask for your password. Install polkit, or use "
                 "the same command in a terminal." if gui else "Neither sudo nor doas is installed.")


def run(cmd: list[str], say, ok=(0,)) -> str:
    say("$ " + " ".join(cmd))
    env = dict(os.environ, LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
    quiet = subprocess.DEVNULL if cmd[0] in ("pkexec", sys.executable) else None
    try:
        p = subprocess.Popen(cmd, stdin=quiet, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                             errors="replace")
    except OSError as e:
        raise Failed(f"Could not run {cmd[0]}: {e.strerror or e}") from e
    lines = []
    for ln in p.stdout:
        if ln.strip():
            lines.append(ln.strip())
            say(ln.strip())
    code = p.wait()
    if code in ok:
        return "\n".join(lines)
    if cmd[0] == "pkexec" and code in (126, 127):
        raise Failed("The password was not given, so nothing was changed.")
    bad = [ln for ln in lines if ln.lower().startswith(("e:", "error", "problem"))]
    raise Failed((bad or lines or [f"{cmd[0]} ended with code {code}"])[-1], "\n".join(lines))


def fetch(url: str, folder: Path, say) -> Path:
    if not url.startswith("https://"):
        raise Failed("Refusing a download that is not https")
    say(f"Downloading {url}")
    dst = folder / url.rsplit("/", 1)[1]
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(dst, "wb") as fh:
            shutil.copyfileobj(r, fh)
    except urllib.error.HTTPError as e:
        raise Failed(f"{url} answered HTTP {e.code}") from e
    except OSError as e:
        raise Failed(f"The download failed: {getattr(e, 'reason', e)}") from e
    return dst


def install_file(fam: str, file: str) -> list[str]:
    return {"arch": ["pacman", "-U", "--noconfirm", file],
            "deb": ["apt-get", "install", "-y", file],
            "rpm": ["dnf", "install", "-y", file],
            "suse": ["zypper", "--non-interactive", "install", "--allow-unsigned-rpm", file]}[fam]


def remove_package(fam: str, name: str) -> list[str]:
    return {"arch": ["pacman", "-R", "--noconfirm", name],
            "deb": ["apt-get", "remove", "-y", name],
            "rpm": ["dnf", "remove", "-y", name],
            "suse": ["zypper", "--non-interactive", "remove", name]}[fam]


def owner(path: str) -> str:
    """Name of the system package a file belongs to, or ''."""
    fam = family()
    cmd = {"arch": ["pacman", "-Qqo", path], "deb": ["dpkg", "-S", path]}.get(
        fam, ["rpm", "-qf", "--qf", "%{NAME}\n", path])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=20, env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if p.returncode or not p.stdout.strip():
        return ""
    return p.stdout.strip().splitlines()[0].split(":")[0].strip()


# ------------------------------------------------------------- our own engine
def engine_ways() -> list[tuple[str, str]]:
    """(way, what to call it), the best one first."""
    ways = [("pip", "With pip, only for my account")]
    if family():
        ways.insert(0, ("package", f"As a system package ({LABEL[family()]})"))
    return ways


def engine_install(way: str, say=print, gui: bool = False) -> None:
    if way == "pip":
        for n, args in enumerate(engine_link.pip_attempts([ENGINE])):
            try:
                run([sys.executable, *args], say)
                break
            except Failed as e:
                if not engine_link.pip_retry(e.output, n):
                    raise
        engine_link.forget_modules()
        return
    fam = family()
    if not fam:
        raise Failed("There is no system package for this distribution. Install the engine with pip.")
    ask = root(gui)
    base = f"{REPO}/releases/download/v{__version__}/"
    with tempfile.TemporaryDirectory(prefix="yandexdisk-") as t:
        os.chmod(t, 0o755)                       # apt reads the file as a user of its own
        file = fetch(base + ASSET[fam], Path(t), say)
        sums = fetch(f"{base}{ENGINE}.sha256", Path(t), say).read_text()
        want = {ln.split()[1]: ln.split()[0] for ln in sums.splitlines() if len(ln.split()) == 2}
        if hashlib.sha256(file.read_bytes()).hexdigest() != want.get(file.name):
            raise Failed("The download does not match its checksum. Nothing was installed.")
        run([*ask, *install_file(fam, str(file))], say)
    engine_link.forget_modules()


def engine_uninstall(say=print, gui: bool = False) -> None:
    """Removes the program. Your files, the sign-in and the settings stay."""
    ways = engine_link.installed()
    if not ways:
        raise Failed(f"{ENGINE} is not installed.")
    if "package" in ways and not family():
        raise Failed("This distribution's package manager is not known; remove the package by hand.")
    ask = root(gui) if "package" in ways else []
    say("Stopping the engine")
    if not engine_link.mod("cli").stop():
        raise Failed("The engine did not stop, so it was not removed.")
    engine_link.mod("service").remove()
    if "pip" in ways:
        cmd = [sys.executable, "-m", "pip", "uninstall", "-y", "--disable-pip-version-check", ENGINE]
        try:
            run(cmd, say)
        except Failed:
            run(cmd + ["--break-system-packages"], say)
    if "package" in ways:
        run([*ask, *remove_package(family(), ENGINE)], say)
    engine_link.forget_modules()


# ------------------------------------------------------------- Yandex's daemon
def daemon_possible() -> str:
    """'' when Yandex's daemon can be installed here, or the reason why not."""
    if platform.machine() not in ("x86_64", "amd64", "AMD64"):
        return f"Yandex offers its daemon for x86_64 computers only, not for {platform.machine()}."
    if not family():
        return "Yandex offers its daemon as .deb and .rpm; there is no package for this distribution."
    return ""


def _terminal(command: str) -> list[str] | None:
    line = f"{command}; echo; printf 'Press Enter to close '; read _"
    for exe, opt in (("konsole", ["-e"]), ("ptyxis", ["--"]), ("gnome-terminal", ["--"]), ("kgx", ["-e"]),
                     ("xfce4-terminal", ["-x"]), ("alacritty", ["-e"]), ("kitty", []), ("foot", []),
                     ("xterm", ["-e"])):
        if shutil.which(exe):
            return [exe, *opt, "sh", "-c", line]
    return None


def daemon_install(say=print, gui: bool = False) -> str:
    """Returns a note for the user when the installation goes on somewhere else."""
    why = daemon_possible()
    if why:
        raise Failed(why)
    fam = family()
    if fam == "arch":
        known = subprocess.run(["pacman", "-Si", "yandex-disk"], capture_output=True).returncode == 0
        if known:                                # some distributions carry it in a repository of theirs
            run([*root(gui), "pacman", "-S", "--noconfirm", "yandex-disk"], say)
            return ""
        helper = next((h for h in ("paru", "yay", "pikaur") if shutil.which(h)), None)
        if not helper:
            raise Failed("On Arch, yandex-disk comes from the AUR. Install an AUR helper such as paru first.")
        cmd = [helper, "-S", "yandex-disk"]      # builds as you, shows the PKGBUILD, asks for sudo itself
        if not gui:
            if subprocess.call(cmd) != 0:
                raise Failed(f"{helper} did not install it.")
            return ""
        term = _terminal(" ".join(cmd))
        if not term:
            raise Failed(f"No terminal window found. Run this in a terminal: {' '.join(cmd)}")
        subprocess.Popen(term, start_new_session=True)
        return f"{helper} asks its questions in the terminal window that just opened."
    ask = root(gui)
    if fam == "deb":
        with tempfile.TemporaryDirectory(prefix="yandexdisk-") as t:
            os.chmod(t, 0o755)
            file = fetch(YANDEX + "yandex-disk_latest_amd64.deb", Path(t), say)
            run([*ask, *install_file(fam, str(file))], say)
    else:
        run([*ask, *install_file(fam, YANDEX + "yandex-disk-latest.x86_64.rpm")], say)
    return ""


def daemon_uninstall(binary: str, say=print, gui: bool = False) -> None:
    """Removes the program. The Yandex Disk folder, the sign-in and the configuration stay."""
    real = str(Path(binary).resolve())
    name = owner(binary) or owner(real)
    if not name:
        raise Failed(f"{binary} does not belong to a system package. Remove it the way it was installed.")
    ask = root(gui)
    say("Stopping the daemon")
    subprocess.run([binary, "stop"], capture_output=True, timeout=60, env=dict(os.environ, LC_ALL="C"))
    from . import service
    if service.UNIT_FILE.exists():
        service.uninstall()
    run([*ask, *remove_package(family(), name)], say)
    if diagnostics.find_binary(""):
        say(f"Another copy is still there: {diagnostics.find_binary('')}")
