#!/bin/bash
# Double-click this on a Mac to build "Saad Last z.app" into this folder.
cd "$(dirname "$0")"

echo "============================================="
echo "   Building  Saad Last z   (macOS app)"
echo "============================================="
echo

if ! command -v swift >/dev/null 2>&1; then
    echo "Xcode / Swift is not installed."
    echo "Install the Xcode Command Line Tools first:  xcode-select --install"
    read -n 1 -s -r -p "Press any key to close…"; exit 1
fi

# Full self-contained build (bundles its own Python) if pyinstaller can be installed, else quick build.
if python3 -m pip install --quiet --upgrade pyinstaller pillow >/dev/null 2>&1; then
    bash build.sh --frozen
else
    echo "(could not install PyInstaller — building the lighter version that uses the Mac's python3)"
    bash build.sh
fi

echo
echo "Done. Opening the folder…"
open .
read -n 1 -s -r -p "Press any key to close…"
