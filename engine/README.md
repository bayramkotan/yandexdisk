# yandexdisk-engine

Keeps a folder on this computer and a folder on Yandex Disk the same, over the Yandex Disk REST API. It needs
neither the `yandex-disk` daemon nor a desktop, and nothing but Python 3.10 or newer. The
[yandexdisk](https://github.com/bayramkotan/yandexdisk) tray app can install, set up and watch it.

> An independent project, not made or endorsed by Yandex. This is an early version: try it on a folder of its
> own before you trust it with anything important.

## Install

| Distribution | Command |
|---|---|
| Debian, Ubuntu, Mint | `wget https://github.com/bayramkotan/yandexdisk/releases/latest/download/yandexdisk-engine.deb && sudo apt install ./yandexdisk-engine.deb` |
| Fedora, RHEL 10 | `sudo dnf install https://github.com/bayramkotan/yandexdisk/releases/latest/download/yandexdisk-engine.rpm` |
| openSUSE Tumbleweed | `sudo zypper install --allow-unsigned-rpm https://github.com/bayramkotan/yandexdisk/releases/latest/download/yandexdisk-engine.rpm` |
| Arch, CachyOS, Manjaro | `wget https://github.com/bayramkotan/yandexdisk/releases/latest/download/yandexdisk-engine.pkg.tar.zst && sudo pacman -U yandexdisk-engine.pkg.tar.zst` |
| Any other with Python 3.10 or newer | `pip install yandexdisk-engine` |

Signed repositories, so that updates come with the rest of the system:
<https://bayramkotan.github.io/yandexdisk/>

The packages are plain Python and fit every processor. They come with a systemd user service.

## Use

```bash
yandexdisk-engine login                                # sign in with your own app, see below
yandexdisk-engine setup ~/YandexTest /yandexdisk-engine-test
yandexdisk-engine sync                                 # once
yandexdisk-engine start                                # and keep going in the background
yandexdisk-engine service enable                       # or: start at every login
yandexdisk-engine status
```

**Signing in.** Register an app at <https://oauth.yandex.com/client/new> with the permissions
`cloud_api:disk.info`, `cloud_api:disk.read` and `cloud_api:disk.write`, then enter its client ID and secret.
The token is kept in `~/.config/yandexdisk-engine/token.json`, readable only by you.

**The whole disk.** `/` is all of Yandex Disk:

```bash
yandexdisk-engine setup ~/YandexDisk /
yandexdisk-engine exclude add Books Photos/Raw         # left alone on both sides
yandexdisk-engine preview                              # what the first sync would do; changes nothing
```

The folder of Yandex's own daemon can be used too, but only together with its own place on Yandex Disk and only while
the daemon is off. The folders that the daemon leaves out are taken over. When a file differs on both sides at that
first sync, the version that was changed last is used and the other one goes to the local trash.

## What it does with your files

- Changed files are always sent whole. Every upload and download is checked against its md5.
- When both sides changed a file, both versions stay: the one from Yandex Disk keeps the name, yours gets
  `(conflict <computer> <date>)` added.
- A change always beats a deletion.
- Nothing is deleted for good. Files deleted here go to the trash on Yandex Disk. Files deleted or replaced there
  go to `.yandexdisk-engine/trash` in the local folder, for 30 days.
- When more than 10 files and more than a quarter of all would be deleted at once, it stops and asks:
  `confirm-deletes` or `keep-files`.
- An unmounted drive, a missing remote folder, an unreadable folder or an incomplete listing is never taken for
  a deletion.
- It never works next to Yandex's daemon on the same files: when the daemon starts, the engine stops touching
  anything and says so. It refuses your whole home folder.
- When the downloads would not fit on the drive, nothing is downloaded.

## Good to know

- Changes here are noticed within seconds. Changes on Yandex Disk are looked for every 30 seconds
  with one small request; the folders are listed only when something changed, and at least every 10 minutes.
- Yandex's API is known to take archives, databases and videos much more slowly than other files.
- `config proxy http://user:password@host:port` sends everything through a proxy (`auto`: the system's, `no`: none).
- Links and special files are not synced.

## Commands

```
--account NAME …          another account, with everything of its own
login, logout             sign in, remove the token
setup LOCAL [REMOTE]      choose the two folders
preview [--json]          what the next sync would do, without doing it
exclude [add|remove PATH…]  folders left out; exclude import takes the list of Yandex's daemon
sync                      sync once
run, start, stop          keep syncing here, in the background, stop
service enable|disable    start at every login (systemd user service)
config [KEY [VALUE]]      show or change a setting
pause, resume             hold the running sync
status [--json], log      what is going on, what was done
confirm-deletes           allow the deletions that are waiting
keep-files                bring those files back instead
reset                     forget the last known state; the next sync deletes nothing
```

To remove it, use your package manager or `pip uninstall yandexdisk-engine`. Your files stay.

MIT license.
