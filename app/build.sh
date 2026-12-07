#!/bin/zsh
# Build Consilium.app from app/Desk.swift. Needs only the Xcode Command Line Tools.
# The app remembers where this repo's server/server.py is, so build it from the folder you will keep the repo in.
set -e
cd "$(dirname "$0")"
APP=../Consilium.app
SERVER="$(cd .. && pwd)/server/server.py"
mkdir -p $APP/Contents/MacOS $APP/Contents/Resources
cat > $APP/Contents/Info.plist <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Consilium</string>
  <key>CFBundleDisplayName</key><string>Consilium</string>
  <key>CFBundleIdentifier</key><string>${CONSILIUM_BUNDLE_ID:-local.consilium.desk}</string>
  <key>CFBundleExecutable</key><string>Desk</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleIconFile</key><string>Desk</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>14.4</string>
  <key>ConsiliumServer</key><string>$SERVER</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
P
# Some Command Line Tools installs ship a duplicate Swift module map ("redefinition of module 'SwiftBridging'"),
# which breaks every Swift build. This overlay hides the duplicate; it is harmless where the bug is absent.
mkdir -p .clt-fix
: > .clt-fix/empty.modulemap
cat > .clt-fix/overlay.yaml <<OVERLAY
{ "version": 0, "case-sensitive": "false", "roots": [
  { "name": "/Library/Developer/CommandLineTools/usr/include/swift", "type": "directory", "contents": [
    { "name": "module.modulemap", "type": "file", "external-contents": "$PWD/.clt-fix/empty.modulemap" } ] } ] }
OVERLAY
swiftc -vfsoverlay "$PWD/.clt-fix/overlay.yaml" -Xcc -ivfsoverlay -Xcc "$PWD/.clt-fix/overlay.yaml" -O -swift-version 5 \
  -o $APP/Contents/MacOS/Desk Desk.swift -framework AppKit -framework SwiftUI -framework PDFKit -framework WebKit -framework Quartz -framework UserNotifications
[ -f Desk.icns ] && cp Desk.icns $APP/Contents/Resources/
codesign --force -s - $APP
echo "built $(cd .. && pwd)/Consilium.app"
