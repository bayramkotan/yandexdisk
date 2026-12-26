#!/bin/sh
# Builds yandexdisk-x86_64.AppImage: the app, its engine, Qt and a Python of its own in one file.
#   packaging/appimage.sh OUTDIR        (needs uv, curl and file)
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
out=$(mkdir -p "${1:-dist-appimage}" && cd "${1:-dist-appimage}" && pwd)
arch=$(uname -m)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
app="$work/AppDir"
mkdir -p "$app/usr"

uv python install --install-dir "$work/python" --no-bin 3.12
mv "$(find "$work/python" -maxdepth 1 -type d -name 'cpython-3.12*' | head -n 1)" "$app/usr/python"
py="$app/usr/python/bin/python3"
rm -f "$app"/usr/python/lib/python3.12/EXTERNALLY-MANAGED
uv pip install --python "$py" --no-cache "$here" "$here/engine"

# what the app never uses
lib="$app/usr/python/lib/python3.12"
rm -rf "$lib/test" "$lib/idlelib" "$lib/tkinter" "$lib/turtledemo" "$lib/ensurepip" "$lib/lib2to3" \
    "$lib/site-packages/pip" "$app/usr/python/share" "$app/usr/python/include" "$app"/usr/python/lib/libtcl* \
    "$app"/usr/python/lib/libtk* "$app"/usr/python/lib/tcl* "$app"/usr/python/lib/tk*
qt="$lib/site-packages/PySide6"
rm -rf "$qt/Qt/qml" "$qt"/Qt/lib/libQt6Qml* "$qt"/Qt/lib/libQt6Quick* "$qt"/QtQml* "$qt"/QtQuick* \
    "$qt"/designer "$qt"/linguist "$qt"/lupdate "$qt"/lrelease "$qt"/assistant "$qt"/qmllint "$qt"/qmlformat "$qt"/qmlls
find "$app" -name __pycache__ -type d -prune -exec rm -rf {} +

"$py" -B -c "from yandexdisk.icons import app_icon_svg; print(app_icon_svg())" > "$app/yandexdisk.svg"
cat > "$app/yandexdisk.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Yandex Disk
Comment=Tray control center and sync engine for Yandex Disk
Exec=yandexdisk
Icon=yandexdisk
Terminal=false
Categories=Network;FileTransfer;
EOF
cat > "$app/AppRun" <<'EOF'
#!/bin/sh
dir=$(dirname "$(readlink -f "$0")")
export APPDIR="${APPDIR:-$dir}" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
unset PYTHONHOME PYTHONPATH
exec "$dir/usr/python/bin/python3" -m yandexdisk "$@"
EOF
chmod 755 "$app/AppRun"

tool="$work/appimagetool"
curl -fsSL -o "$tool" "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-$arch.AppImage"
chmod 755 "$tool"
ARCH=$arch APPIMAGE_EXTRACT_AND_RUN=1 "$tool" --no-appstream "$app" "$out/yandexdisk-$arch.AppImage"
"$out/yandexdisk-$arch.AppImage" --appimage-extract-and-run --version
