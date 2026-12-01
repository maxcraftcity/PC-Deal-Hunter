#!/bin/bash
# Builds "PC Deal Hunter.app" into build.noindex/. No keys are put in the app.
# ./build_app.sh --install also puts it in place of the installed copy, moves any other copies to the Trash, and opens it (see install_app.py).
# ./build_app.sh --tidy only does the cleanup: one installed copy stays, the rest go to the Trash.
# build.noindex: Spotlight and Launchpad skip folders ending in .noindex, so builds never show up as extra apps.
set -euo pipefail
cd "$(dirname "$0")"
INSTALL=0
for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=1 ;;
    --tidy) TIDY=1 ;;
    *) echo "Unknown option \"$arg\". Use ./build_app.sh, ./build_app.sh --install, or ./build_app.sh --tidy." >&2; exit 2 ;;
  esac
done
if [ "${TIDY:-0}" = 1 ]; then
  PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
  exec "$PY" install_app.py --tidy
fi
VERSION=$(tr -d '[:space:]' < VERSION)
if ! [[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "The VERSION file should hold a version like 3.0.0, so nothing was built." >&2; exit 1
fi
STEP="setting up Python"
if [ "$INSTALL" = 1 ]; then
  set -E      # the message below also covers failures inside icon()
  trap 'echo "The build failed while $STEP, so the installed app was not changed." >&2' ERR
fi
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -q -r requirements.txt pyinstaller==6.22.3 pywebview==6.2.1 pyobjc-framework-UserNotifications==13.1
STEP="running the tests"
.venv/bin/python -m pytest -q
STEP="drawing the icon"
rm -rf build/icon.iconset && mkdir -p build/icon.iconset
swiftc -o build/mkicon app/icon.swift
# each size is drawn at its own pixel size (shrinking a big image would blur the small ones)
for entry in 16:16x16 32:16x16@2x 32:32x32 64:32x32@2x 128:128x128 256:128x128@2x 256:256x256 512:256x256@2x 512:512x512 1024:512x512@2x; do
  build/mkicon "build/icon.iconset/icon_${entry#*:}.png" "${entry%%:*}"
done
iconutil -c icns build/icon.iconset -o build/icon.icns
# the iPhone app's icons (the tile fills the square; iOS rounds the corners) and launch screens, one per iPhone screen size
rm -rf build/mobile && mkdir -p build/mobile
for n in 180 192 512; do build/mkicon "build/mobile/icon-$n.png" "$n" bleed; done
for s in 1320x2868 1260x2736 1206x2622 1290x2796 1179x2556 1284x2778 1170x2532 1125x2436 1242x2688 828x1792 750x1334; do
  build/mkicon "build/mobile/launch-$s.png" "${s%x*}" "${s#*x}" launch
done
STEP="packaging the app"
.venv/bin/python -m PyInstaller --noconfirm --clean --windowed --name "PC Deal Hunter" --icon "$PWD/build/icon.icns" \
  --osx-bundle-identifier local.pcdealhunter --paths . --specpath build --distpath build.noindex --workpath build.noindex/work \
  --add-data "$PWD/config.yaml:." --add-data "$PWD/VERSION:." --add-data "$PWD/app/ui.html:app" \
  --add-data "$PWD/app/mobile.html:app" --add-data "$PWD/app/mobile:app/mobile" --add-data "$PWD/build/mobile:app/mobile" app/main.py
PLIST="build.noindex/PC Deal Hunter.app/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$PLIST"
plutil -replace LSMinimumSystemVersion -string 13.0 "$PLIST"
plutil -replace LSApplicationCategoryType -string public.app-category.utilities "$PLIST"
STEP="signing the app"
codesign --force --deep --sign - "build.noindex/PC Deal Hunter.app"
if [ "$INSTALL" = 1 ]; then
  trap - ERR
  exec .venv/bin/python install_app.py
fi
