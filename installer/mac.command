#!/bin/bash
# Double-click on a Mac. Makes the HEC app for this Mac's chip, tries it out, and adds it to the release of the same version.
# Needs Python 3.12 or newer (python.org). Uploading needs GitHub's own tool, signed in once: brew install gh && gh auth login
set -e
cd "$(dirname "$0")/.."
trap 'echo; echo "Stopped: see the message above."; read -r -p "Press Return to close."' ERR
git pull --ff-only
py=""
for p in python3.14 python3.13 python3.12 python3; do if command -v $p >/dev/null && $p -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then py=$p; break; fi; done
if [ -z "$py" ]; then echo "Install Python from https://www.python.org/downloads/ first, then open this again."; false; fi
[ -d build/venv ] || "$py" -m venv build/venv
source build/venv/bin/activate
python -m pip install -q pyinstaller==6.22.3 -r requirements.txt
python -m unittest test_review
bash installer/build.sh
python installer/smoke.py dist/HEC.app/Contents/MacOS/HEC
file=Home-Entertainment-Center-Mac-Intel.dmg; [ "$(uname -m)" = arm64 ] && file=Home-Entertainment-Center-Mac-Apple-chip.dmg
rm -rf out image; mkdir -p out image; cp -R dist/HEC.app "image/Home Entertainment Center.app"; ln -s /Applications image/Applications
hdiutil create -volname "Home Entertainment Center" -srcfolder image -ov -format UDZO "out/$file"
python installer/update_smoke.py "out/$file"
tag=v$(python -c 'import shelf; print(shelf.APP_VERSION)')
echo; echo "Made out/$file for $tag."
if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
  read -r -p "Add it to the public download page? Type yes: " ok
  if [ "$ok" = yes ]; then
    gh release upload "$tag" "out/$file" --clobber -R infernalzeus/Home-Entertainment-Center
    n=$(gh release view "$tag" -R infernalzeus/Home-Entertainment-Center --json assets --jq '.assets | length')
    if [ "$n" = 4 ]; then gh release edit "$tag" --latest -R infernalzeus/Home-Entertainment-Center; echo "$tag is now the download on the web page."; else echo "Added. $n of 4 files are there, so the web page keeps the version before."; fi
  fi
else
  echo "GitHub's tool is not signed in here, so nothing was uploaded. Drag the file from the folder that opens onto the web page that opens, then press Update release."; open out; open "https://github.com/infernalzeus/Home-Entertainment-Center/releases/edit/$tag"
fi
read -r -p "Done. Press Return to close."
