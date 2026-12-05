#!/usr/bin/env node
// npm launcher for yandexdisk. The app itself is the Python package of the same
// name on PyPI: this script makes sure it is installed at least at this
// version, then runs `python -m yandexdisk` with the same arguments.
"use strict";

const { spawnSync, spawn } = require("child_process");
const VERSION = require("../package.json").version;

function run(cmd, args, opts = {}) {
  return spawnSync(cmd, args, { encoding: "utf8", ...opts });
}

function findPython() {
  const candidates = [process.env.YANDEXDISK_PYTHON, "python3", "python"].filter(Boolean);
  for (const c of candidates) {
    const r = run(c, ["-c", "import sys; print(sys.version_info[:2] >= (3, 10))"]);
    if (r.status === 0 && r.stdout.trim() === "True") return c;
  }
  return null;
}

function installedVersion(py) {
  const r = run(py, ["-c", "import yandexdisk; print(yandexdisk.__version__)"]);
  return r.status === 0 ? r.stdout.trim() : null;
}

function older(a, b) {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const x = pa[i] || 0;
    const y = pb[i] || 0;
    if (x !== y) return x < y;
  }
  return false;
}

function install(py) {
  const spec = `yandexdisk>=${VERSION}`;
  console.error(`yandexdisk: installing the Python package (${spec}) with pip…`);
  const attempts = [
    ["-m", "pip", "install", "--user", "--upgrade", spec],
    ["-m", "pip", "install", "--user", "--upgrade", "--break-system-packages", spec],
    ["-m", "pip", "install", "--upgrade", "--break-system-packages", spec],
  ];
  for (const args of attempts) {
    const r = run(py, args, { stdio: ["ignore", "pipe", "pipe"] });
    if (r.status === 0) return true;
    const out = (r.stdout || "") + (r.stderr || "");
    if (!/externally-managed-environment|--user|Permission denied/i.test(out)) {
      process.stderr.write(out);
      return false;
    }
  }
  return false;
}

function main() {
  const py = findPython();
  if (!py) {
    console.error("yandexdisk needs Python 3.10 or newer. Install it (for example `sudo pacman -S python` " +
      "or `sudo apt install python3 python3-pip`) and run this again.");
    process.exit(1);
  }
  const have = installedVersion(py);
  if (!have || older(have, VERSION)) {
    if (!install(py) || !installedVersion(py)) {
      console.error(`yandexdisk: pip could not install the package. Try: ${py} -m pip install --user yandexdisk`);
      process.exit(1);
    }
  }
  const child = spawn(py, ["-m", "yandexdisk", ...process.argv.slice(2)], { stdio: "inherit" });
  child.on("exit", (code, signal) => {
    if (signal) process.kill(process.pid, signal);
    process.exit(code === null ? 1 : code);
  });
  for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, () => child.kill(sig));
}

main();
