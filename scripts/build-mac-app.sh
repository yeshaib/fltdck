#!/bin/zsh
# Build fltdck.app (the native macOS client). Universal (Apple Silicon + Intel).
#
#   ./scripts/build-mac-app.sh             build/fltdck.app + build/fltdck-<version>-macos.zip
#   ./scripts/build-mac-app.sh --install   also copy to ~/Applications
#
# Signing (optional; otherwise ad-hoc, fine for your own Mac):
#   DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)"
# Notarization (optional; needs DEVELOPER_ID), either a stored notarytool profile:
#   NOTARY_PROFILE=fltdck       (xcrun notarytool store-credentials fltdck ...)
# or App Store Connect credentials:
#   APPLE_ID=you@example.com APPLE_TEAM_ID=TEAMID APPLE_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
set -euo pipefail

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
MAC="$PROJECT/mac"
OUT="$PROJECT/build"
APP="$OUT/fltdck.app"
VERSION=$(python3 "$PROJECT/scripts/project_version.py")   # e.g. 0.1.14: major.minor + commit count
ARCHS=(--arch arm64 --arch x86_64)
# The commit this build comes from (".dirty" when it includes uncommitted changes), shown in the app.
COMMIT=$(git -C "$PROJECT" rev-parse --short=7 HEAD 2>/dev/null || true)
[[ -n "$COMMIT" && -n "$(git -C "$PROJECT" status --porcelain --untracked-files=no 2>/dev/null)" ]] && COMMIT="$COMMIT.dirty"

echo "==> Compiling fltdck $VERSION (universal, commit ${COMMIT:-unknown})"
# Hide progress lines like "[3 / 7] Fltdck" (swift pads the slash with thin spaces).
swift build --package-path "$MAC" -c release $ARCHS 2>&1 | grep -vE '^\[([0-9]|Planning)' || true
BIN="$(swift build --package-path "$MAC" -c release $ARCHS --show-bin-path)/Fltdck"
[[ -x "$BIN" ]] || { echo "build failed" >&2; exit 1; }

echo "==> Assembling $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/Fltdck"
cp "$PROJECT/brand/out/fltdck.icns" "$APP/Contents/Resources/AppIcon.icns"   # from brand/build.py

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>fltdck</string>
  <key>CFBundleDisplayName</key><string>fltdck</string>
  <key>CFBundleIdentifier</key><string>dev.fltdck.app</string>
  <key>CFBundleExecutable</key><string>Fltdck</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$(date -u +%Y%m%d%H%M)</string>
  <key>FltdckCommit</key><string>$COMMIT</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>MIT License</string>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/><key>NSAllowsArbitraryLoads</key><true/></dict>
</dict>
</plist>
PLIST

if [[ -n "${DEVELOPER_ID:-}" ]]; then
  echo "==> Signing with $DEVELOPER_ID (hardened runtime)"
  codesign --force --options runtime --timestamp --sign "$DEVELOPER_ID" "$APP"
else
  echo "==> Signing ad-hoc (set DEVELOPER_ID for a distributable build)"
  codesign --force --sign - "$APP" >/dev/null
fi
codesign --verify --strict "$APP"

ZIP="$OUT/fltdck-$VERSION-macos.zip"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"

if [[ -n "${DEVELOPER_ID:-}" && ( -n "${NOTARY_PROFILE:-}" || -n "${APPLE_ID:-}" ) ]]; then
  echo "==> Notarizing (this takes a few minutes)"
  if [[ -n "${NOTARY_PROFILE:-}" ]]; then
    xcrun notarytool submit "$ZIP" --keychain-profile "$NOTARY_PROFILE" --wait
  else
    xcrun notarytool submit "$ZIP" --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" --password "$APPLE_APP_PASSWORD" --wait
  fi
  xcrun stapler staple "$APP"
  rm -f "$ZIP" && ditto -c -k --keepParent "$APP" "$ZIP"   # re-zip with the stapled ticket
  spctl --assess --type execute --verbose "$APP"
fi
echo "==> $ZIP"

if [[ "${1:-}" == "--install" ]]; then
  mkdir -p "$HOME/Applications"
  rm -rf "$HOME/Applications/fltdck.app"
  ditto "$APP" "$HOME/Applications/fltdck.app"
  # Drop the build copy (the zip is kept) so Spotlight and Launchpad only know the installed app.
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$APP" 2>/dev/null || true
  rm -rf "$APP"
  echo "==> Installed to ~/Applications/fltdck.app"
  # A running copy keeps the old code in memory until it restarts.
  if pgrep -f "fltdck.app/Contents/MacOS/" >/dev/null; then
    osascript -e 'quit app id "dev.fltdck.app"' 2>/dev/null || true
    for _ in {1..20}; do pgrep -f "fltdck.app/Contents/MacOS/" >/dev/null || break; sleep 0.25; done
    pkill -f "fltdck.app/Contents/MacOS/" 2>/dev/null || true
    open "$HOME/Applications/fltdck.app"
    echo "==> Relaunched fltdck"
  fi
fi
