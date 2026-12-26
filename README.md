# yandexdisk

A system tray control center for the official Yandex Disk console client (`yandex-disk`) on Linux.

The console client syncs well but has no interface. yandexdisk puts every daemon command and every
setting behind a tray icon and one window: start and stop sync, watch progress, open recently synced
files, share public links, edit excluded folders and the proxy, sign in, and find out why sync stopped.

> yandexdisk is an independent project. It is not made or endorsed by Yandex.

## Install

1. Install the Yandex Disk console client.

   | Distribution | Command |
   |---|---|
   | Arch, CachyOS, Manjaro | `paru -S yandex-disk` |
   | Debian, Ubuntu, Mint | `wget https://repo.yandex.ru/yandex-disk/yandex-disk_latest_amd64.deb && sudo apt install ./yandex-disk_latest_amd64.deb` |
   | Fedora, openSUSE | `sudo dnf install https://repo.yandex.ru/yandex-disk/yandex-disk-latest.x86_64.rpm` |

2. Install yandexdisk.

   ```bash
   pip install yandexdisk
   # on distributions that protect the system Python (Arch, CachyOS, Debian 12+):
   pip install --break-system-packages yandexdisk
   # or through npm (installs the Python package on first run):
   npm install -g yandexdisk-js
   ```

### Choose your sync engine

The interface and the program that moves the files are separate. Install what you need:

| You want | Install |
|---|---|
| Tray app with Yandex's own daemon | `yandex-disk` + `pip install yandexdisk` |
| Tray app with the app's own engine as well | `pip install "yandexdisk[engine]"`, or Settings, Sync engine, Install |
| Only the engine, no interface (a server, a script) | the .deb, .rpm or Arch package below, or `pip install yandexdisk-engine` |

`yandexdisk-engine` works over the Yandex Disk REST API and always sends changed files whole. It syncs one folder,
or everything: Settings, Sync engine, "Everything, in my Yandex Disk folder" lets it take the place of Yandex's
daemon in the folder you have already. The daemon is stopped and kept off, files that are there are not downloaded
again, and the folders the daemon leaves out stay left out. "Show what the next sync does" lists every file before
anything happens. It is new: try it on a test folder first. See [engine/README.md](engine/README.md) for the
packages of each distribution.

Without installing Python packages: `yandexdisk-x86_64.AppImage` on the
[releases page](https://github.com/bayramkotan/yandexdisk/releases/latest) holds the app and its engine in one file.

Settings, Sync engine has the same controls for both engines: start, stop, keep off (stops it and switches off
everything that would start it again), start at login as a background service, start with the app, install and
uninstall. Uninstalling never touches your files. In a terminal:

```bash
yandexdisk daemon off          # Yandex's daemon: off, on, install, uninstall, status
yandexdisk engine install      # the app's engine: install [package|pip], uninstall
yandexdisk engine service enable
```

3. Start it.

   ```bash
   yandexdisk            # or the short name: yd
   ```

   To have it in the application menu and start it at login:

   ```bash
   yandexdisk install-desktop
   yandexdisk autostart on
   ```

GNOME needs the *AppIndicator and KStatusNotifierItem Support* extension to show tray icons.
KDE Plasma, XFCE, Cinnamon, MATE, Budgie and most tiling bar setups work out of the box.

### More than one account

Account, "Accounts on this computer" (or the tray menu, Accounts) adds another Yandex account. Every account has its
own folder, sign-in, settings and sync. All of them keep syncing; the tray icon and the window show one at a time.

```bash
yandexdisk accounts add work           # files go to ~/Yandex.Disk-work
yandexdisk --account work login
yandexdisk accounts use work
```

### Languages

English and Turkish; Settings, Appearance, Language. To add one, copy
[src/yandexdisk/locale/tr.json](src/yandexdisk/locale/tr.json) to `~/.config/yandexdisk/locale/<code>.json` and
translate the right-hand side.

## The tray menu

| Item | What it does |
|---|---|
| Status, storage, transfer lines | Live state of the daemon, space used and current transfer |
| Error line | Shown only when the daemon reports an error; opens Diagnostics |
| Start sync / Stop sync | Starts or stops the daemon |
| Sync now | Asks the daemon to sync immediately |
| Restart daemon | Stop, then start, to pick up new settings |
| Open Yandex Disk folder / Open on the web | Local folder or disk.yandex.com |
| Recently synced | Last synced items; each opens, shows in folder, copies a public link or the path |
| Public links | Share a file or folder, copy recent links, manage links |
| Stuck files (N) | Shown when the server refuses files; opens Stuck files |
| Check for problems | Runs Diagnostics |
| Commands and log | Every daemon command plus the full log |
| Settings | Jumps straight to any settings page |
| Do not disturb | Holds all notifications |
| Quit | Quit and keep syncing, or quit and stop sync |

Left click opens the control center, middle click syncs now. Both are configurable.

## The control center

A menu bar (File, Sync, Service, Tools, Settings, Help) holds every command with a keyboard shortcut,
and **Ctrl+K** opens a search box that finds any command or setting by a few letters — type
"linger", "shortcut" or "clear log" and press Enter.

| Shortcut | Command |
|---|---|
| Ctrl+K | Search actions and settings |
| F5 | Sync now |
| Ctrl+Shift+P | Start or stop sync |
| Ctrl+R | Repair stuck files |
| Ctrl+D | Check for problems |
| Ctrl+L / Ctrl+E | Commands and log / run a daemon command |
| Ctrl+Shift+Del | Clear the log |
| Ctrl+1 … Ctrl+8 | Settings pages |
| Ctrl+O / Ctrl+Shift+O | Open the folder / open the web disk |
| Ctrl+W / Ctrl+Q | Close the window / quit |

- **Overview** — storage ring with live sync progress, numbers for used, free, trash and file size
  limit, start/stop, sync now, and the latest synced items.
- **Activity** — every synced item the daemon reported, kept locally, with search and filters.
- **Stuck files** — when a file that is already on Yandex Disk changes, the daemon sends only the
  difference (a delta). For some files the server answers that with HTTP 500 every time, and the daemon
  retries the same delta every two minutes for ever. The app reads the daemon's own log, shows which
  files are refused and why, and repairs them by making the daemon upload the whole file again: the file
  is moved out of the folder until the daemon has finished a sync pass without it, then moved back. If
  the server still gets a delta, the file is uploaded under a temporary name and renamed back. A file
  counts as repaired only when the log shows the server accepting the upload. The repair runs on its own
  by default, backs off on a file that keeps failing, and remembers which of the two ways works with
  your daemon. Every move is journaled: after a crash or a power cut the files go back to their places
  at the next start. Nothing is ever deleted.
- **Storage** — what takes space in the Yandex Disk folder: folders by size with drill-down, the largest
  files, and leftover copies (numbered copies such as "name (2)", conflict copies, temporary names from
  repairs), each compared with its original. Identical copies can be moved out in one click. With the engine signed
  in it also measures the folders that are not synced and empties the trash on Yandex Disk.
- **Public links** — share files and folders, copy, open or remove links.
- **General** — start at login, run sync as a system service, desktop shortcuts (Yandex Disk folder,
  control center, service page), the right-click menu in the file manager (Dolphin, Files, Nemo, Caja, Thunar),
  keyboard shortcuts that work in every program (through the desktop portal), automatic repair, restarting the daemon when it dies
  without being stopped, tray click actions, check intervals, custom path to the daemon program.
- **Background service** — runs the daemon as the systemd user service `yandexdisk-daemon.service`
  (every daemon option is passed on the command line, the command is test-run before the service is
  enabled, and if the service keeps failing it is switched off and sync starts the normal way): starts
  with the system, restarts on failure, optional start at boot before login (linger), start/stop/restart,
  service log, and "one Yandex Disk at a time": shows other daemons and tray apps such as
  yandex-disk-indicator, quits them or stops them starting at login, and hands everything to the service.
- **Account** — your Yandex profile (photo, name, login, e-mail, plan) through a separate read-only
  connection, sync sign-in for the daemon (device code flow driven from the window), sign out, storage.
- **Folders and sync mode** — sync folder, two-way or download-only modes, config and token files.
- **Excluded folders** — pick or type folders the daemon must skip.
- **Network** — system proxy, no proxy, or manual HTTP/HTTPS/SOCKS4/SOCKS5 proxy with login.
- **Notifications** — sync finished, new files, errors, start/stop, link copied, do not disturb.
- **Appearance** — light, dark or system theme; colored or monochrome tray icon.
- **Files the daemon can't read** (on Stuck files) — `DIGEST … read error` lines from the daemon's log,
  each file test-read here too, with "make the daemon read it again", fix permission, exclude its folder.
- **Daemon log** — the daemon's own core.log, live: every request to the server and the answer it got,
  refusals in red, filter by file name, only problems, follow and pause.
- **Diagnostics** — checks the daemon, config, token, folder, exclusions, duplicate daemons, refused
  delta uploads, whether sync comes back after a reboot, network, inotify watch limit and free space,
  with a copyable fix for each problem. "Save support report" writes checks, daemon status, recent logs
  and settings into one text file, without passwords or keys.
- **Commands and log** — buttons for every daemon command, a free command line, and a filterable log.

Settings that belong to the daemon are written to its own `~/.config/yandex-disk/config.cfg`
(a `.bak` copy is kept). App settings live in `~/.config/yandexdisk/settings.json`; activity, links
and the log live in `~/.local/state/yandexdisk/`.

## Command line

```text
yandexdisk                    start the tray app
yandexdisk --hidden           start in the tray without the window
yandexdisk --page network     open the control center on a page
yandexdisk status [--json]    daemon status
yandexdisk start | stop | restart | sync
yandexdisk publish PATH       share and print the public link
yandexdisk unpublish PATH
yandexdisk toggle             start sync when it is stopped, stop it when it runs
yandexdisk repair             list files the server keeps refusing
yandexdisk repair --all       upload all of them again (or name the files)
yandexdisk repair --strategy fresh PATH   force one of the two ways: same | fresh
yandexdisk repair --log PATH  what the daemon sent and got back for one file
yandexdisk repair --restore   put back files an interrupted repair left out of place
yandexdisk filemanager add    right-click menu in Dolphin, Files, Nemo, Caja, Thunar (status, remove)
yandexdisk fm link PATH       what that menu runs: link | unlink | web | repair | exclude
yandexdisk service install    run the daemon as a systemd user service (status, start, stop,
                              restart, disable, remove, logs, linger on|off)
yandexdisk shortcuts create   desktop shortcuts: folder, app, service (or remove)
yandexdisk login              sign in from the terminal
yandexdisk doctor             diagnostics report
yandexdisk doctor --report FILE   full support report (checks, status, logs, settings; no passwords)
yandexdisk accounts [add|use|remove NAME]   more than one Yandex account
yandexdisk --account NAME …   any command for that account
yandexdisk open | web         open the folder or the web disk
yandexdisk settings [PAGE]    open a settings page in the running app
yandexdisk quit [--stop]      quit the running tray app
yandexdisk autostart on|off|status
yandexdisk install-desktop
yandexdisk update             upgrade from PyPI
yandexdisk --version          also -v, -V, --Version
```

`yd` works everywhere `yandexdisk` does.

## Updates

The app checks PyPI once a day (can be switched off on About). When a new version is out it says so
in a notification and in the tray menu; **Update now** installs it with pip in the background, showing
pip's output, and **Restart now** starts the new version.

## License

MIT
