#!/bin/bash
# Makes dist/HEC.app (Mac) or dist/HEC/HEC (Linux). Needs: pip install pyinstaller openpyxl
set -e
cd "$(dirname "$0")/.."
extra=()
if [ "$(uname)" = Darwin ]; then extra=(--icon "$PWD/installer/HEC.icns" --osx-bundle-identifier io.github.infernalzeus.hec); python installer/icns.py; fi
python -m PyInstaller --noconfirm --clean --windowed --name HEC --workpath build --specpath build "${extra[@]}" \
  --add-data "$PWD/index.html:." --add-data "$PWD/icon.svg:." --add-data "$PWD/fonts:fonts" shelf.py
if [ "$(uname)" = Darwin ]; then
  plist=dist/HEC.app/Contents/Info.plist
  set_key() { plutil -replace "$1" "-$2" "$3" "$plist"; }
  set_key LSUIElement bool true   # it shows itself in the browser, so no icon in the Dock
  set_key CFBundleName string "Home Entertainment Center"
  set_key CFBundleDisplayName string "Home Entertainment Center"
  for k in NSRemovableVolumesUsageDescription NSDocumentsFolderUsageDescription NSDownloadsFolderUsageDescription NSDesktopFolderUsageDescription; do
    set_key $k string "Home Entertainment Center lists the films in the folders you choose."
  done
  codesign --force --deep --sign - dist/HEC.app   # the list of settings changed, so the seal has to be made again
fi
