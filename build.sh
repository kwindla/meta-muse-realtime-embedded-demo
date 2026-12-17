#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
case "${1:-}" in
 sim) sdk=watchsimulator; dir=$sdk; dest='generic/platform=watchOS Simulator'; flags=(CODE_SIGNING_ALLOWED=NO) ;;
 unsigned) sdk=watchos; dir=unsigned; dest='generic/platform=watchOS'; flags=(CODE_SIGNING_ALLOWED=NO MUSE_WATCH_BUNDLE_ID=org.example.MuseWatch) ;;
 device) sdk=watchos; dir=$sdk; dest='generic/platform=watchOS'
   : "${MUSE_WATCH_BUNDLE_ID:?Choose a unique Watch identifier}"
   flags=("MUSE_WATCH_BUNDLE_ID=$MUSE_WATCH_BUNDLE_ID" "DEVELOPMENT_TEAM=${DEVELOPMENT_TEAM:?Set Apple development team}" -allowProvisioningUpdates) ;;
 *) echo "usage: $0 sim|unsigned|device" >&2; exit 2;;
esac
tool=${XCODEGEN:-xcodegen}
if [[ -x .build/xcodegen/bin/xcodegen && -z ${XCODEGEN:-} ]]; then tool=.build/xcodegen/bin/xcodegen; fi
"$tool" generate --spec pushpull/project.yml >/dev/null
xcodebuild -quiet -project pushpull/MuseWatch.xcodeproj -scheme MuseWatch -configuration Release \
 -derivedDataPath ".build/$dir" -destination "$dest" "${flags[@]}" build
app=".build/$dir/Build/Products/Release-$sdk/MuseWatch.app"
if [[ $dir == watchos ]]; then codesign --verify --strict --deep "$app"; fi
echo "$app"
