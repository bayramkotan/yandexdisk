# yandexdisk-js

A system tray control center for the official Yandex Disk console client (`yandex-disk`) on Linux.

```bash
npm install -g yandexdisk-js
yandexdisk          # or: yd
```

This npm package is a launcher; the commands it installs are `yandexdisk` and `yd`. On first run it installs the Python package
[yandexdisk](https://pypi.org/project/yandexdisk/) with pip (Python 3.10 or newer is required) and then
starts it. Every command and option is the same as the Python version; see the
[full documentation](https://github.com/bayramkotan/yandexdisk#readme).

Set `YANDEXDISK_PYTHON` to use a specific Python interpreter.

yandexdisk is an independent project. It is not made or endorsed by Yandex.

MIT license.
