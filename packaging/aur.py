#!/usr/bin/env python3
"""Writes the PKGBUILD and .SRCINFO of both programs for the Arch User Repository.

    python3 packaging/aur.py OUTDIR SDIST_DIR...

The checksums come from the source archives that go to PyPI, so build those first."""
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.search(r'__version__ = "(.+?)"', (ROOT / "src/yandexdisk/__init__.py").read_text()).group(1)
URL = "https://github.com/bayramkotan/yandexdisk"
PACKAGES = {
    "yandexdisk": {
        "desc": "System tray control center and sync for Yandex Disk", "deps": ["python>=3.10", "pyside6", "python-jeepney"],
        "opt": ["yandexdisk-engine: the app's own sync engine", "yandex-disk: Yandex's sync daemon",
                "polkit: install and remove engines from the app"]},
    "yandexdisk-engine": {
        "desc": "Two-way folder sync for Yandex Disk over its REST API", "deps": ["python>=3.10", "ca-certificates"],
        "opt": []},
}
MAKE = ["python-build", "python-installer", "python-setuptools", "python-wheel"]


def quoted(items):
    return " ".join("'" + i.replace("'", "'\\''") + "'" for i in items)


def main() -> int:
    out, sdists = Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]]
    for name, p in PACKAGES.items():
        file = f"{name.replace('-', '_')}-{VERSION}.tar.gz"
        sdist = next((d / file for d in sdists if (d / file).is_file()), None)
        if sdist is None:
            print(f"{file} is not there", file=sys.stderr)
            return 1
        sha = hashlib.sha256(sdist.read_bytes()).hexdigest()
        src = f"https://files.pythonhosted.org/packages/source/{name[0]}/{name}/{file}"
        extra = ""
        if name == "yandexdisk":
            extra = """
  export PYTHONPATH="$pkgdir$(python -c 'import site; print(site.getsitepackages()[0])')" PYTHONDONTWRITEBYTECODE=1
  python -c 'from yandexdisk.icons import app_icon_svg; print(app_icon_svg())' \\
    | install -Dm644 /dev/stdin "$pkgdir/usr/share/icons/hicolor/scalable/apps/yandexdisk.svg"
  printf '%s\\n' '[Desktop Entry]' 'Type=Application' 'Name=Yandex Disk' \\
    'Comment=Tray control center for Yandex Disk' 'Exec=yandexdisk' 'Icon=yandexdisk' 'Terminal=false' \\
    'Categories=Network;FileTransfer;' | install -Dm644 /dev/stdin "$pkgdir/usr/share/applications/yandexdisk.desktop\""""
        d = out / name
        d.mkdir(parents=True, exist_ok=True)
        opt = f"optdepends=({quoted(p['opt'])})\n" if p["opt"] else ""
        (d / "PKGBUILD").write_text(f"""# Maintainer: Bayram Kotan <bayramkotan@users.noreply.github.com>
pkgname={name}
pkgver={VERSION}
pkgrel=1
pkgdesc="{p['desc']}"
arch=('any')
url="{URL}"
license=('MIT')
depends=({quoted(p['deps'])})
makedepends=({quoted(MAKE)})
{opt}source=("{src}")
sha256sums=('{sha}')

build() {{
  cd "{file[:-7]}"
  python -m build --wheel --no-isolation
}}

package() {{
  cd "{file[:-7]}"
  python -m installer --destdir="$pkgdir" dist/*.whl
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"{extra}
}}
""", encoding="utf-8")
        info = [f"pkgbase = {name}", f"\tpkgdesc = {p['desc']}", f"\tpkgver = {VERSION}", "\tpkgrel = 1", f"\turl = {URL}",
                "\tarch = any", "\tlicense = MIT", *[f"\tmakedepends = {m}" for m in MAKE],
                *[f"\tdepends = {x}" for x in p["deps"]], *[f"\toptdepends = {x}" for x in p["opt"]],
                f"\tsource = {src}", f"\tsha256sums = {sha}", "", f"pkgname = {name}", ""]
        (d / ".SRCINFO").write_text("\n".join(info), encoding="utf-8")
        print(f"{d}/PKGBUILD {VERSION}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
