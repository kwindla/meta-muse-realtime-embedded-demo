#!/usr/bin/env bash
# Build in isolation. Never flash or modify a connected board.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
unset META_API_KEY DG_VARIANT SDKCONFIG SDKCONFIG_DEFAULTS
command -v idf.py >/dev/null || { echo "Activate ESP-IDF 6.1 with its export.sh first." >&2; exit 1; }
mkdir -p .build
tree=$(mktemp -d "$PWD/.build/echoear.XXXXXXXX")
cp -R esp32/firmware/. "$tree/"
# The console requires a nonempty boot URL. USB supplies the live LAN URL
# before connect. Blank SSIDs cause the linker to discard the media pipeline.
defaults='sdkconfig.defaults;sdkconfig.local'
if [[ -f esp32/sdkconfig.local ]]; then
    install -m 600 esp32/sdkconfig.local "$tree/sdkconfig.local"
    grep -Eq '^CONFIG_DG_WIFI_SSID=".+"$' "$tree/sdkconfig.local" || { echo 'Set a Wi-Fi SSID in esp32/sdkconfig.local' >&2; exit 1; }
else
    echo "Compile check only, using dummy Wi-Fi settings. Configure esp32/sdkconfig.local before flashing."
    cp esp32/sdkconfig.example "$tree/sdkconfig.local"
fi
defaults+=';sdkconfig.defaults.echoear;sdkconfig.defaults.echoear-aec'
cd "$tree"
export IDF_TARGET=esp32s3
idf.py -D "SDKCONFIG_DEFAULTS=$defaults" build
grep -qx 'CONFIG_DG_ECHOEAR_AEC=y' sdkconfig
grep -qx 'CONFIG_DG_BOARD_ECHOEAR=y' sdkconfig
if grep -qx 'CONFIG_DG_DEMO_AUTOSTART=y' sdkconfig; then exit 1; fi
echo "EchoEar manual AEC image built in $tree/build"
