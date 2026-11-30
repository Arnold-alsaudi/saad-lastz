#!/bin/bash
# Assemble "Saad Last z.app". Pass --frozen to embed a standalone Python engine (needs pyinstaller).
# Without --frozen the app runs the bundled source with the Mac's own python3 (quick, for testing).
set -euo pipefail
cd "$(dirname "$0")"

APP="Saad Last z.app"
EXE_NAME="SaadLastZ"
FROZEN=0
[[ "${1:-}" == "--frozen" ]] && FROZEN=1

echo "==> swift build (release)"
swift build -c release

echo "==> assembling $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp ".build/release/$EXE_NAME" "$APP/Contents/MacOS/$EXE_NAME"
cp Info.plist "$APP/Contents/Info.plist"
cp -R tool "$APP/Contents/Resources/tool"
[[ -f AppIcon.icns ]] && cp AppIcon.icns "$APP/Contents/Resources/AppIcon.icns" || true

if [[ $FROZEN == 1 ]]; then
    echo "==> freezing python engine with PyInstaller"
    python3 -m pip install --quiet --upgrade pyinstaller pillow
    rm -rf build dist
    # login.bin and gamebot.db are delivered to the client separately (not public), so they
    # are not bundled here. The app reads them from ~/Library/Application Support/Saad Last z/.
    python3 -m PyInstaller --noconfirm --onedir --name SaadLastZEngine \
        --add-data "tool/ocr_server.ps1:." \
        --add-data "tool/killswitch_url.txt:." \
        --add-data "tool/client_id.txt:." \
        tool/run.py
    mkdir -p "$APP/Contents/Resources/engine"
    cp -R dist/SaadLastZEngine/. "$APP/Contents/Resources/engine/"
    chmod +x "$APP/Contents/Resources/engine/SaadLastZEngine"
fi

echo "==> ad-hoc codesign"
codesign --force --deep --sign - "$APP" || echo "(codesign skipped)"

echo "Done: $APP"
