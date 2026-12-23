#!/usr/bin/env python3
"""Builds the Linux packages of yandexdisk-engine: .deb, .rpm and .pkg.tar.zst.

One package per family fits every architecture, because the engine is plain Python and needs
nothing but the standard library. Needs dpkg-deb, rpmbuild, bsdtar and zstd (on Ubuntu:
apt install rpm libarchive-tools zstd).

    python3 build.py OUTDIR
"""
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parent
SRC = ENGINE / "src" / "yandexdisk_engine"
NAME = "yandexdisk-engine"
VERSION = re.search(r'__version__ = "(.+?)"', (SRC / "__init__.py").read_text()).group(1)
SUMMARY = "Two-way folder sync for Yandex Disk over its REST API"
TEXT = ("Keeps a folder on this computer and a folder on Yandex Disk the same. Needs neither the "
        "yandex-disk daemon nor a desktop.")
URL = "https://github.com/bayramkotan/yandexdisk"
MAIL = "Bayram Kotan <bayramkotan@users.noreply.github.com>"
EPOCH = int(os.environ.get("SOURCE_DATE_EPOCH") or subprocess.run(
    ["git", "log", "-1", "--format=%ct"], cwd=ENGINE, capture_output=True, text=True).stdout.strip() or 1766500000)

LAUNCHER = """#!/usr/bin/python3
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, "/usr/lib/yandexdisk-engine")
from yandexdisk_engine.cli import main
sys.exit(main())
"""


def run(*cmd, **kw):
    subprocess.run([str(c) for c in cmd], check=True, env=dict(os.environ, SOURCE_DATE_EPOCH=str(EPOCH)), **kw)


def tree(root: Path) -> None:
    """The files as they end up on the computer; the same for every family."""
    lib = root / "usr/lib/yandexdisk-engine/yandexdisk_engine"
    lib.mkdir(parents=True)
    for f in sorted(SRC.glob("*.py")):
        shutil.copyfile(f, lib / f.name)
    sys.path.insert(0, str(ENGINE / "src"))
    from yandexdisk_engine import service
    files = {"usr/bin/yandexdisk-engine": LAUNCHER,
             "usr/lib/systemd/user/" + service.UNIT: service.render(["/usr/bin/yandexdisk-engine", "run"]),
             f"usr/share/doc/{NAME}/README.md": (ENGINE / "README.md").read_text(encoding="utf-8"),
             f"usr/share/licenses/{NAME}/LICENSE": (ENGINE / "LICENSE").read_text(encoding="utf-8")}
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    for p in root.rglob("*"):
        p.chmod(0o755 if p.is_dir() or p.parent.name == "bin" else 0o644)
        os.utime(p, (EPOCH, EPOCH))
    root.chmod(0o755)


def files_in(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def deb(work: Path, out: Path) -> None:
    root = work / "deb"
    tree(root)
    lic = root / f"usr/share/licenses/{NAME}/LICENSE"           # Debian keeps it with the documentation
    (root / f"usr/share/doc/{NAME}/copyright").write_bytes(lic.read_bytes())
    shutil.rmtree(root / "usr/share/licenses")
    size = sum(p.stat().st_size for p in files_in(root)) // 1024 + 1
    meta = root / "DEBIAN"
    meta.mkdir()
    (meta / "control").write_text(
        f"Package: {NAME}\nVersion: {VERSION}\nArchitecture: all\nMaintainer: {MAIL}\n"
        f"Installed-Size: {size}\nDepends: python3 (>= 3.10), ca-certificates\nSection: net\nPriority: optional\n"
        f"Homepage: {URL}\nDescription: {SUMMARY}\n {TEXT}\n")
    (meta / "md5sums").write_text("".join(
        f"{hashlib.md5(p.read_bytes()).hexdigest()}  {p.relative_to(root)}\n"
        for p in files_in(root) if meta not in p.parents))
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", root, out / f"{NAME}.deb", stdout=subprocess.DEVNULL)


def rpm(work: Path, out: Path) -> None:
    root, top = work / "rpm", work / "rpmbuild"
    tree(root)
    spec = work / "engine.spec"
    listed = "\n".join(f'"/{p.relative_to(root)}"' for p in files_in(root))
    spec.write_text(f"""Name: {NAME}
Version: {VERSION}
Release: 1
Summary: {SUMMARY}
License: MIT
URL: {URL}
BuildArch: noarch
Requires: python3 >= 3.10
Requires: ca-certificates
AutoReqProv: no
%define __os_install_post %{{nil}}
%define _build_id_links none
%define _binary_payload w9.gzdio
%define use_source_date_epoch_as_buildtime 1

%description
{TEXT}

%install
cp -a "{root}/." "%{{buildroot}}/"

%files
%defattr(-,root,root,-)
%dir /usr/lib/yandexdisk-engine
%dir /usr/lib/yandexdisk-engine/yandexdisk_engine
{listed}
""")
    run("rpmbuild", "-bb", "--quiet", "--target", "noarch", "--define", f"_topdir {top}", spec)
    built, = top.rglob("*.rpm")
    shutil.copyfile(built, out / f"{NAME}.rpm")


def arch(work: Path, out: Path) -> None:
    root = work / "arch"
    tree(root)
    size = sum(p.stat().st_size for p in files_in(root))
    (root / ".PKGINFO").write_text(
        f"pkgname = {NAME}\npkgbase = {NAME}\nxdata = pkgtype=pkg\npkgver = {VERSION}-1\npkgdesc = {SUMMARY}\n"
        f"url = {URL}\nbuilddate = {EPOCH}\npackager = {MAIL}\nsize = {size}\narch = any\nlicense = MIT\n"
        "depend = python>=3.10\ndepend = ca-certificates\n")
    os.utime(root / ".PKGINFO", (EPOCH, EPOCH))
    own = ["--uid", "0", "--gid", "0", "--uname", "root", "--gname", "root"]
    names = sorted(p.name for p in root.iterdir())
    mtree = subprocess.run(["bsdtar", "-cf", "-", "--format=mtree",
                            "--options=!all,use-set,type,uid,gid,mode,time,size,md5,sha256,link", *own, *names],
                           cwd=root, check=True, capture_output=True).stdout
    (root / ".MTREE").write_bytes(gzip.compress(mtree, mtime=EPOCH))
    os.utime(root / ".MTREE", (EPOCH, EPOCH))
    tar = work / "arch.tar"
    run("bsdtar", "-cf", tar, *own, ".MTREE", *names, cwd=root)
    run("zstd", "-q", "-19", "-f", tar, "-o", out / f"{NAME}.pkg.tar.zst")


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "packages").resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        for make in (deb, rpm, arch):
            make(Path(t), out)
    names = [f"{NAME}{ext}" for ext in (".deb", ".rpm", ".pkg.tar.zst")]
    (out / f"{NAME}.sha256").write_text("".join(
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in names))
    print("\n".join(f"{(out / n).stat().st_size:8} {n}" for n in names))
    return 0


if __name__ == "__main__":
    sys.exit(main())
