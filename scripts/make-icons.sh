#!/usr/bin/env bash
# Makes the PNG files of the integration from docs/brand/icon.svg. Needs rsvg-convert (librsvg).
set -euo pipefail
cd "$(dirname "$0")/.."

brand=custom_components/lumicore/brand
mkdir -p "$brand"
rsvg-convert -w 256 -h 256 docs/brand/icon.svg -o "$brand/icon.png"
rsvg-convert -w 512 -h 512 docs/brand/icon.svg -o "$brand/icon@2x.png"
